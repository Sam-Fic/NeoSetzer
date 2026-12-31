#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''PDF 批注 overlay 徽标的真实 GTK 冒烟测试（需要显示）。'''

import ast
import builtins
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

builtins._ = lambda text: text
builtins.ngettext = lambda singular, plural, n: singular if n == 1 else plural

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
from gi.repository import Adw, Gdk, GLib, Gtk

from setzer.app.service_locator import ServiceLocator
from setzer.document.ai_annotations.annotation_badge import (
    BADGE_HORIZONTAL_PADDING,
    BADGE_STYLE_CLASS,
)
from setzer.document.ai_annotations.annotation_popover import (
    AnnotationPopover,
    DirectSendPopover,
)
from setzer.helpers.observable import Observable
from setzer.widgets.scrolling_widget.scrolling_widget import ScrollingWidget


gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    from setzer.document.preview.preview_annotations import PreviewAnnotations
    from setzer.collab.ui import CollabHeaderController
    from setzer.dialogs.keyboard_shortcuts.keyboard_shortcuts import (
        KeyboardShortcutsDialog)
    from setzer.dialogs.preferences.pages.page_appearance import (
        AnnotationPresetDialog, AnnotationPresetsListGroup, PageGeneralView)
    from setzer.dialogs.preferences.pages.page_shortcuts import (
        PageShortcuts, PageShortcutsView, fixed_shortcut_subtitles,
        fixed_shortcut_titles)
    from setzer.keyboard_shortcuts.shortcut_accels import FIXED_SHORTCUTS
    from setzer.settings.settings import Settings


class FakeBuffer:

    def get_modified(self):
        return False


class FakeModel:

    def __init__(self, annotation):
        self.annotation = annotation

    def get_all(self):
        return [self.annotation]

    def get_iters(self, annotation):
        return SimpleNamespace(get_offset=lambda: 0,
                               get_line_offset=lambda: 0), \
               SimpleNamespace(get_offset=lambda: 5,
                               get_line_offset=lambda: 5)

    def get_line_range(self, annotation):
        return (1, 1)

    def get_number(self, annotation):
        return annotation['number']

    def get_tooltip_text(self, annotation):
        return 'AI Annotation 1'


class FakeDocument:

    def __init__(self):
        self.filename = '/tmp/main.tex'
        self.save_date = 100.0
        self.source_buffer = FakeBuffer()
        self.ai_annotations = FakeModel({
            'id': 1, 'number': 1,
            'pdf_anchor': {'filename': '/tmp/main.pdf', 'pdf_version': 1,
                           'page': 0, 'rect': (40, 50, 80, 70)},
        })

    def get_filename(self):
        return self.filename


class FakePreview(Observable):

    def __init__(self, content):
        super().__init__()
        self.document = FakeDocument()
        self.document.build_system = Observable()
        self.document.build_system.synctex_is_fresh = lambda: True
        self.view = SimpleNamespace(
            content=content, get_viewport_width=lambda: 800)
        self.layout = SimpleNamespace(
            scale_factor=1.0,
            get_horizontal_margin=lambda width: 100,
            get_page_top=lambda page: 10)
        self.page_sizes = [(300, 400)]
        self.rotation = 0
        self.pdf_filename = '/tmp/main.pdf'
        self.formal_pdf_version = 1
        self.pdf_version = 1
        self.poppler_document = object()
        self.showing_diff_pdf = False
        self.controller = SimpleNamespace(update_cursor=lambda: None)

    def get_pdf_date(self):
        return 200.0


class BadgeWiringTest(unittest.TestCase):

    def test_sidebar_uses_plain_number_and_shared_style_class(self):
        source = Path(__file__).resolve().parents[2] / (
            'setzer/workspace/sidebar/ai_page/ai_page.py')
        tree = ast.parse(source.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'AiPage')
        method = next(node for node in cls.body
                      if isinstance(node, ast.FunctionDef)
                      and node.name == '_build_row')
        label_calls = [node for node in ast.walk(method)
                       if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Attribute)
                       and node.func.attr == 'Label']
        label_arg = (label_calls[0].args[0] if label_calls[0].args
                     else next(keyword.value for keyword in label_calls[0].keywords
                               if keyword.arg == 'label'))
        self.assertEqual(ast.unparse(label_arg), 'str(number)')
        css_calls = [node for node in ast.walk(method)
                     if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Attribute)
                     and node.func.attr == 'add_css_class']
        self.assertTrue(any(ast.unparse(call.args[0]) == 'BADGE_STYLE_CLASS'
                            for call in css_calls))


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class AnnotationWidgetSmokeTest(unittest.TestCase):

    def test_overlay_label_layout_hit_and_shutdown(self):
        previous_workspace = ServiceLocator.workspace
        ServiceLocator.workspace = SimpleNamespace(
            open_documents=[], connect=lambda *args: None,
            disconnect=lambda *args: None)
        display = Gdk.Display.get_default()
        provider = Gtk.CssProvider()
        provider.load_from_path(os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            'data/resources/style_gtk.css'))
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window = Gtk.Window()
        content = ScrollingWidget()
        window.set_child(content.view)
        preview = FakePreview(content)
        ServiceLocator.workspace.open_documents = [preview.document]
        annotations = PreviewAnnotations(preview)
        try:
            window.present()
            annotations.activate()
            context = GLib.MainContext.default()
            for _ in range(20):
                if annotations.markers:
                    break
                context.iteration(False)
            self.assertEqual(len(annotations.markers), 1)
            marker = annotations.markers[0]
            label = next(iter(annotations._labels.values()))
            self.assertFalse(label.get_can_target())
            self.assertTrue(label.has_css_class(BADGE_STYLE_CLASS))
            self.assertTrue(label.get_visible())
            self.assertIsNotNone(label.get_parent())
            left, top, width, height = marker['canvas_rect']
            self.assertIs(annotations.hit_test(left + width / 2,
                                               top + height / 2), marker)
            preview.rotation = 90
            annotations.on_layout_changed(preview)
            self.assertEqual(len(annotations.markers), 1)

            preview.rotation = 0
            preview.page_sizes = [(300, 50000)]
            preview.layout = SimpleNamespace(
                scale_factor=4.0,
                get_horizontal_margin=lambda width: 100,
                get_page_top=lambda page: 40000)
            key = next(iter(annotations._visible_marker_data))
            annotations._visible_marker_data[key]['rect'] = (40, 45000, 80, 45010)
            annotations._visible_marker_data[key]['page_size'] = (300, 50000)
            annotations.on_layout_changed(preview)
            long_marker = annotations.markers[0]
            self.assertGreater(long_marker['canvas_rect'][1], 32767)
            label = next(iter(annotations._labels.values()))
            context = GLib.MainContext.default()
            deadline = time.monotonic() + 0.5
            while True:
                context.iteration(False)
                label_x, label_y = content.fixed.get_child_position(label)
                if label_y > 32767 or time.monotonic() >= deadline:
                    break
                time.sleep(0.005)
            # GtkFixed 返回的是 child content allocation；CSS 左 padding 会
            # 让该原点右移，但可见 border box 仍从 canvas_rect 左上角开始。
            self.assertAlmostEqual(
                label_x, long_marker['canvas_rect'][0] + BADGE_HORIZONTAL_PADDING)
            self.assertAlmostEqual(label_y, long_marker['canvas_rect'][1])

            annotations._visible_marker_data[key]['page'] = 3
            annotations.on_layout_changed(preview)
            self.assertEqual(annotations.markers, [])
            self.assertEqual(annotations._labels, {})
        finally:
            annotations.shutdown()
            window.destroy()
            ServiceLocator.workspace = previous_workspace
            Gtk.StyleContext.remove_provider_for_display(display, provider)
        self.assertEqual(annotations._labels, {})
        self.assertEqual(annotations.markers, [])


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DirectSendPopoverTest(unittest.TestCase):

    def test_direct_send_has_no_custom_entry_and_uses_send_button(self):
        popover = DirectSendPopover()
        try:
            popover.set_presets([
                {'name': 'Improve writing', 'instruction': 'improve'},
                {'name': 'Translate', 'instruction': 'translate'},
            ])
            menu = popover.preset_button.get_menu_model()
            self.assertEqual(menu.get_n_items(), 2)
            self.assertEqual(popover.save_button.get_icon_name(), 'mail-send-symbolic')
            self.assertEqual(popover.title_label.get_text(), 'Send Selection to Agent')
        finally:
            popover.unparent()

    def test_regular_annotation_keeps_custom_entry(self):
        popover = AnnotationPopover()
        try:
            popover.set_presets([
                {'name': 'Explain', 'instruction': 'explain'},
            ])
            menu = popover.preset_button.get_menu_model()
            self.assertEqual(menu.get_n_items(), 2)
            item = menu.get_item_attribute_value(0, 'label', GLib.VariantType('s'))
            self.assertEqual(item.get_string(), 'Custom (No Preset)')
        finally:
            popover.unparent()


class AnnotationPopoverLifecycleTest(unittest.TestCase):
    '''不依赖显示的回调归属测试：旧 closed 不能结算新请求。'''

    def load_method(self, name):
        import ast
        path = os.path.join(REPO, 'setzer', 'document', 'ai_annotations',
                            'annotation_popover.py')
        with open(path, encoding='utf-8') as handle:
            tree = ast.parse(handle.read())
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'AnnotationPopover')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
        namespace = {'Gtk': Gtk, 'GLib': GLib, '_': lambda text: text}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), path, 'exec'),
             namespace)
        return namespace[name]

    def test_reparent_closed_does_not_dismiss_new_request(self):
        present = self.load_method('present_for')
        popover = SimpleNamespace(
            _on_dismiss_cb=lambda: None,
            _on_save_cb=lambda: None,
            _allow_external_press_cb=None,
            _reparenting=False,
            text_view=SimpleNamespace(get_buffer=lambda: mock.Mock()),
            _preset_action=mock.Mock(),
            unparent=mock.Mock(), set_parent=mock.Mock(),
            set_pointing_to=mock.Mock(), set_position=mock.Mock(),
            _adaptive_position=lambda parent, rect: Gtk.PositionType.BOTTOM,
            popup=mock.Mock())

        def unparent():
            # 模拟 GTK 在 unparent 时同步发 closed。
            if popover._reparenting:
                closed = self.load_method('_on_closed')
                closed(popover, popover)

        popover.unparent.side_effect = unparent
        old_dismiss = mock.Mock()
        new_dismiss = mock.Mock()
        popover._on_dismiss_cb = old_dismiss
        present(popover, object(), None, on_dismiss_cb=new_dismiss)
        old_dismiss.assert_not_called()
        self.assertIs(popover._on_dismiss_cb, new_dismiss)

    def test_non_area_replacement_still_settles_old_dismiss(self):
        present = self.load_method('present_for')
        old_dismiss = mock.Mock()
        popover = SimpleNamespace(
            _on_dismiss_cb=old_dismiss,
            _on_save_cb=None,
            _allow_external_press_cb=None,
            _reparenting=False,
            text_view=SimpleNamespace(get_buffer=lambda: mock.Mock()),
            _preset_action=mock.Mock(),
            unparent=mock.Mock(), set_parent=mock.Mock(),
            set_pointing_to=mock.Mock(), set_position=mock.Mock(),
            _adaptive_position=lambda parent, rect: Gtk.PositionType.BOTTOM,
            popup=mock.Mock())
        present(popover, object(), None)
        old_dismiss.assert_called_once_with()

    def test_reused_popover_clears_stale_pointing_without_rect(self):
        # 上一条批注挂过选区矩形；编辑入口（rect=None）必须清掉旧
        # pointing，否则弹窗仍按上一条批注的位置定位。
        present = self.load_method('present_for')
        popover = SimpleNamespace(
            _on_dismiss_cb=None,
            _on_save_cb=None,
            _allow_external_press_cb=None,
            _reparenting=False,
            text_view=SimpleNamespace(get_buffer=lambda: mock.Mock()),
            _preset_action=mock.Mock(),
            unparent=mock.Mock(), set_parent=mock.Mock(),
            set_pointing_to=mock.Mock(), set_position=mock.Mock(),
            _adaptive_position=lambda parent, rect: Gtk.PositionType.BOTTOM,
            popup=mock.Mock())
        present(popover, object(), None)
        popover.set_pointing_to.assert_called_once_with(None)


class AnnotationPopoverPlacementTest(unittest.TestCase):
    '''弹出方向：下方空间宽裕时向下，而不是 GTK 翻转后贴窗口顶边。'''

    def load_method(self, name):
        import ast
        path = os.path.join(REPO, 'setzer', 'document', 'ai_annotations',
                            'annotation_popover.py')
        with open(path, encoding='utf-8') as handle:
            tree = ast.parse(handle.read())
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'AnnotationPopover')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
        namespace = {'Gtk': Gtk, 'GLib': GLib, '_': lambda text: text}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), path, 'exec'),
             namespace)
        return namespace[name]

    def make_popover(self, natural_height=180):
        popover = SimpleNamespace(
            measure=lambda orientation, for_size: (0, natural_height, 0, 0))
        return popover

    def make_parent(self, origin_y, height, window_height):
        root = mock.Mock()
        root.get_height.return_value = window_height
        parent = mock.Mock()
        parent.get_root.return_value = root
        # GTK4 PyGObject：成功返回 (x, y) 二元组，失败返回 None。
        parent.translate_coordinates.return_value = (0, origin_y)
        parent.get_height.return_value = height
        return parent

    def rect(self, y, height):
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = 10, y, 20, height
        return rect

    def test_anchor_near_top_prefers_bottom(self):
        position = self.load_method('_adaptive_position')
        result = position(self.make_popover(), self.make_parent(60, 20, 800),
                          self.rect(40, 20))
        self.assertEqual(result, Gtk.PositionType.BOTTOM)

    def test_anchor_near_bottom_prefers_top(self):
        position = self.load_method('_adaptive_position')
        result = position(self.make_popover(), self.make_parent(60, 20, 800),
                          self.rect(700, 20))
        self.assertEqual(result, Gtk.PositionType.TOP)

    def test_center_anchor_prefers_bottom_when_it_fits(self):
        position = self.load_method('_adaptive_position')
        result = position(self.make_popover(), self.make_parent(0, 0, 800),
                          self.rect(380, 20))
        self.assertEqual(result, Gtk.PositionType.BOTTOM)

    def test_whole_parent_anchor_uses_parent_edges(self):
        # rect=None（如锚定列表行）：按父控件上下边界比较。
        position = self.load_method('_adaptive_position')
        parent = self.make_parent(200, 600, 800)
        result = position(self.make_popover(), parent, None)
        self.assertEqual(result, Gtk.PositionType.TOP)

    def test_unrelated_widget_falls_back_to_bottom(self):
        # translate_coordinates 失败返回 None（未 realize / 不在同一树）。
        position = self.load_method('_adaptive_position')
        parent = self.make_parent(0, 0, 800)
        parent.translate_coordinates.return_value = None
        result = position(self.make_popover(), parent, self.rect(700, 20))
        self.assertEqual(result, Gtk.PositionType.BOTTOM)

    def test_neither_side_fits_uses_larger_side(self):
        position = self.load_method('_adaptive_position')
        result = position(self.make_popover(500), self.make_parent(0, 0, 800),
                          self.rect(400, 20))
        self.assertEqual(result, Gtk.PositionType.TOP)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class PreferencesHigLabelTest(unittest.TestCase):
    '''偏好页与快捷键弹窗的 HIG 控件类型大小写（真实 GTK 控件，不弹窗）。'''

    def setUp(self):
        settings_obj = Settings.__new__(Settings)
        settings_obj.defaults = {}
        settings_obj.set_defaults()
        prefs = settings_obj.defaults['preferences']
        shortcuts = settings_obj.defaults['keyboard_shortcuts']
        self.settings_stub = SimpleNamespace(
            get_value=lambda section, key: (
                prefs.get(key) if section == 'preferences' else shortcuts.get(key)),
            defaults=settings_obj.defaults)

    @staticmethod
    def _walk(widget):
        yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from PreferencesHigLabelTest._walk(child)
            child = child.get_next_sibling()

    @staticmethod
    def _model_strings(model):
        return [model.get_string(i) for i in range(model.get_n_items())]

    def test_general_page_labels_match_control_types(self):
        page = PageGeneralView()
        expected_titles = {
            'option_restore_last_session': 'Reopen Documents From Last Time',
            'pdf_annotation_images_row': 'PDF annotation images',
            'option_texwerk_directory': 'TeXWerk checkout folder',
            'option_texwerk_user_name': 'Collaboration display name',
            'option_texwerk_share_scope': 'Share link reachability',
            'option_texwerk_share_port': 'Fixed share port',
            'option_texwerk_web_compile': 'Web compile requests (fork)',
            'option_preview_zoom': 'Default zoom for new documents',
            'option_tool': 'Active agent tool',
            'option_terminal_cmd': 'Terminal command',
        }
        for attr, expected in expected_titles.items():
            self.assertEqual(getattr(page, attr).get_title(), expected, attr)
        self.assertEqual(
            self._model_strings(page.option_texwerk_share_scope.get_model()),
            ['LAN / same network', 'Tailscale network', 'This computer only'])

    def test_collab_popover_scope_items_use_sentence_case(self):
        ctrl = CollabHeaderController.__new__(CollabHeaderController)
        ctrl.settings = self.settings_stub
        ctrl._content = Gtk.Box()
        ctrl._build_ready_form()
        self.assertEqual(
            self._model_strings(ctrl._scope_row.get_model()),
            ['LAN (same network)', 'Tailscale network', 'This computer only'])

    def test_instruction_library_and_answer_in_chat_labels(self):
        group = AnnotationPresetsListGroup()
        self.assertEqual(group.get_title(), 'Instruction Library')
        dialog = AnnotationPresetDialog(None)
        self.assertEqual(dialog.read_only_row.get_title(), 'Answer in Chat Only')
        self.assertEqual(dialog.name_entry.get_title(), 'Preset name')

    def test_fixed_shortcut_action_rows_use_header_case_and_subtitles(self):
        page = PageShortcuts.__new__(PageShortcuts)
        page.settings = self.settings_stub
        page.view = PageShortcutsView()
        page._fixed_shortcut_rows = {}
        page._build_fixed_group()

        groups = [
            widget for widget in self._walk(page.view)
            if isinstance(widget, Adw.PreferencesGroup)
            and widget.get_title() == 'Fixed Shortcuts'
        ]
        self.assertEqual(len(groups), 1)
        rows = [widget for widget in self._walk(groups[0])
                if isinstance(widget, Adw.ActionRow)]
        self.assertEqual(len(rows), len(FIXED_SHORTCUTS))

        expected_titles = {
            'Find next match': 'Find Next Match',
            'Find previous match': 'Find Previous Match',
            'Zoom in': 'Zoom In',
            'Zoom out': 'Zoom Out',
            'Redo': 'Redo',
            'Commit': 'Commit',
            'Toggle insert / overwrite': 'Toggle Insert / Overwrite',
            'Previous section': 'Previous Section',
            'Next section': 'Next Section',
        }
        self.assertEqual(fixed_shortcut_titles(), expected_titles)
        self.assertEqual(
            [(row.get_title(), row.get_subtitle()) for row in rows],
            [(expected_titles[entry[1]], entry[2]) for entry in FIXED_SHORTCUTS])
        # 只读固定键用键帽展示（与命令面板 / 片段列表同款），不是可点击按钮。
        from setzer.helpers.accelerators import normalize_accelerator
        for row, (accelerator, _title, _subtitle) in zip(rows, FIXED_SHORTCUTS):
            descendants = list(self._walk(row))
            shortcut_labels = [
                widget for widget in descendants
                if isinstance(widget, Adw.ShortcutLabel)]
            self.assertEqual(len(shortcut_labels), 1)
            self.assertEqual(
                normalize_accelerator(shortcut_labels[0].get_accelerator()),
                normalize_accelerator(accelerator))
            self.assertFalse(any(isinstance(widget, Gtk.Button)
                                 for widget in descendants))
        self.assertEqual(
            set(fixed_shortcut_subtitles()),
            {entry[2] for entry in FIXED_SHORTCUTS if entry[2]})

    def test_shortcuts_dialog_items_use_sentence_case(self):
        dialog = KeyboardShortcutsDialog.__new__(KeyboardShortcutsDialog)
        dialog.settings = self.settings_stub
        sections = {
            section['title']: section['items']
            for section in dialog.build_shortcuts_data()
        }
        fixed_titles = [
            item['title'] for item in sections['Fixed Shortcuts']]
        self.assertEqual(fixed_titles, [entry[1] for entry in FIXED_SHORTCUTS])

        latex_titles = [
            item['title'] for item in sections['LaTeX Shortcuts']]
        self.assertIn('Comment or uncomment current lines', latex_titles)
        self.assertIn('New line', latex_titles)
        self.assertNotIn('Comment / Uncomment current line(s)', latex_titles)
        for title in latex_titles:
            self.assertNotIn('(\\)', title)


if __name__ == '__main__':
    unittest.main()
