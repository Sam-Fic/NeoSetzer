#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''对话框内列表的滚动容器契约。

契约：参考文献管理器条目列表、崩溃恢复文档列表、Add / Remove Packages 的
包列表都装在 ScrolledWindow 里，容器不做 overflow 圆角裁剪——裁剪会连
boxed-list 的卡片投影一起裁掉（见 docs/dev/gtk-pitfalls.md 3.2）。
Add / Remove Packages 的上下两段分组共用一个主滚动视口（不嵌套列表滚动），
卡片投影留白挂在视口内部的内容容器 margin 上。
'''

import builtins
import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s
builtins.ngettext = lambda singular, plural, n: singular if n == 1 else plural

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.dialogs.add_remove_packages.add_remove_packages_viewgtk import (
        AddRemovePackagesDialogView)
    from setzer.dialogs.autosave_recovery.autosave_recovery import (
        AutosaveRecoveryDialog)
    from setzer.dialogs.bibliography_manager.bibliography_manager import (
        BibliographyManagerDialog)
    from setzer.dialogs.document_properties.document_properties_viewgtk import (
        DocumentPropertiesView)
    from setzer.dialogs.document_wizard.document_wizard_viewgtk import (
        DocumentWizardView)
    from setzer.dialogs.insert_image.insert_image_viewgtk import InsertImageView
    from setzer.dialogs.save_session.save_session import SaveSessionDialog


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DialogListScrollTest(unittest.TestCase):

    def assert_scroller(self, scroller, label):
        self.assertIsInstance(scroller, Gtk.ScrolledWindow, label)
        # 不裁剪：overflow 会连 boxed-list 的卡片投影一起裁掉，卡片两侧
        # 只剩硬切直边。
        self.assertEqual(scroller.get_overflow(), Gtk.Overflow.VISIBLE, label)

    def test_add_remove_packages(self):
        view = AddRemovePackagesDialogView(None)
        scroller = view.scrolled_window
        self.assert_scroller(scroller, 'packages')
        self.assertTrue(scroller.get_vexpand())
        viewport = scroller.get_child()
        self.assertIsInstance(viewport, Gtk.Viewport)
        clamp = viewport.get_child()
        self.assertIsInstance(clamp, Adw.Clamp)
        self.assertEqual(clamp.get_maximum_size(), 600)
        self.assertEqual(clamp.get_tightening_threshold(), 400)
        self.assertIs(clamp.get_child(), view.content_box)
        # 两段列表直接挂在分组盒里，不再各自套滚动容器。
        self.assertIs(view.add_list.get_parent(), view.add_group)
        self.assertIs(view.remove_list.get_parent(), view.remove_group)
        # 卡片投影留白在视口内部的内容容器上，视口与弹窗边缘对齐。
        self.assertEqual(view.content_box.get_margin_top(), 12)
        self.assertEqual(view.content_box.get_margin_bottom(), 12)
        self.assertEqual(view.content_box.get_margin_start(), 12)
        self.assertEqual(view.content_box.get_margin_end(), 12)
        self.assertEqual(view.content_box.get_valign(), Gtk.Align.START)

    def test_autosave_recovery(self):
        from setzer.dialogs.autosave_recovery.recovery_service import (
            RecoveryService)
        dialog = AutosaveRecoveryDialog(None, None)
        service = RecoveryService(None, None, {
            '/tmp/setzer-recovery-%02d.tex' % index:
                {'displayname': 'doc_%02d.tex' % index,
                 'timestamp': 1700000000 + index}
            for index in range(20)
        })
        dialog.setup(service.entries())
        scroller = dialog.view.get_extra_child()
        self.assert_scroller(scroller, 'crash recovery')
        self.assertEqual(scroller.get_max_content_height(), 260)
        self.assertTrue(scroller.get_propagate_natural_height())

    @staticmethod
    def _descendants(widget):
        child = widget.get_first_child()
        while child is not None:
            yield child
            yield from DialogListScrollTest._descendants(child)
            child = child.get_next_sibling()

    @staticmethod
    def _is_owned_scroller(widget):
        # libadwaita 的 StatusPage、ComboRow / 菜单 Popover 自带内部滚动，
        # 不是本弹窗页面结构的滚动容器。
        parent = widget.get_parent()
        while parent is not None:
            if isinstance(parent, (Adw.StatusPage, Gtk.Popover)):
                return False
            parent = parent.get_parent()
        return True

    @staticmethod
    def _is_inside(widget, ancestor):
        parent = widget.get_parent()
        while parent is not None:
            if parent is ancestor:
                return True
            parent = parent.get_parent()
        return False

    def _assert_clamped_scroller(self, scroller, label):
        self.assert_scroller(scroller, label)
        self.assertTrue(scroller.get_vexpand(), label)
        self.assertEqual(
            scroller.get_policy(), (Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC),
            label)
        viewport = scroller.get_child()
        self.assertIsInstance(viewport, Gtk.Viewport, label)
        clamp = viewport.get_child()
        self.assertIsInstance(clamp, Adw.Clamp, label)
        content = clamp.get_child()
        self.assertIsInstance(content, Gtk.Box, label)
        # 卡片投影留白挂在视口内部的内容容器上，视口与弹窗边缘对齐。
        self.assertEqual(content.get_margin_top(), 12, label)
        self.assertEqual(content.get_margin_bottom(), 12, label)
        self.assertEqual(content.get_margin_start(), 12, label)
        self.assertEqual(content.get_margin_end(), 12, label)
        self.assertEqual(content.get_valign(), Gtk.Align.START, label)
        # 内容里不允许再出现嵌套滚动容器。
        nested = [inner for inner in self._descendants(content)
                  if isinstance(inner, Gtk.ScrolledWindow)
                  and self._is_owned_scroller(inner)]
        self.assertEqual(nested, [], label)
        return content

    def test_bibliography_manager_fixed_size_survives_long_entry(self):
        '''§6.5 固定设计尺寸：长标题/长 BibTeX 源码不得把弹窗撑宽或撑高。'''
        dialog = BibliographyManagerDialog(None, None)
        self.assertEqual(dialog.get_content_width(), 600)
        self.assertEqual(dialog.get_content_height(), 640)
        self.assertFalse(dialog.get_follows_content_size())
        long_key = 'k' * 200
        long_title = ' '.join(['Supercalifragilistic'] * 30)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'long.bib')
            with open(path, 'w', encoding='utf-8') as bib:
                bib.write(
                    '@article{%s,\n  title = {%s},\n  author = {Ada},\n'
                    '  year = {2024},\n}\n' % (long_key, long_title))
            source = {'path': path, 'label': 'long.bib', 'document': None}
            dialog.sources = [source]
            dialog._rebuild_source_model(0)
            dialog._select_source(source)
            self.assertIsNotNone(dialog.store)
            dialog.detail_key = long_key
            dialog._show_page('entry')
            self.assertEqual(dialog.page, 'entry')
            # 换行标签不能把整段自然宽度报成最小宽度（WORD_CHAR 陷阱）。
            self.assertEqual(
                dialog.entry_title_label.get_wrap_mode(), Gtk.WrapMode.WORD)
            self.assertEqual(
                dialog.entry_source_label.get_wrap_mode(), Gtk.WrapMode.CHAR)
            stack_min_width = dialog.navigation_view.measure(
                Gtk.Orientation.HORIZONTAL, -1)[0]
            self.assertLessEqual(
                stack_min_width, dialog.get_content_width(),
                '长条目内容撑宽了固定 600 弹窗')

    def test_bibliography_manager_single_column_pages(self):
        dialog = BibliographyManagerDialog(None, None)

        # 四个页面各自只有一个主滚动区，不再有并排双栏。
        self.assertIs(dialog.get_child(), dialog.navigation_view)
        self.assertIsInstance(dialog.navigation_view, Adw.NavigationView)
        self.assertEqual(
            [widget for widget in self._descendants(dialog.navigation_view)
             if isinstance(widget, Gtk.Paned)],
            [])
        scrollers = {
            'library': dialog.library_scroller,
            'entry': dialog.entry_scroller,
            'composer': dialog.composer_scroller,
            'form': dialog.form_scroller,
        }
        self.assertEqual(
            {id(widget) for widget in self._descendants(dialog.navigation_view)
             if isinstance(widget, Gtk.ScrolledWindow)
             and self._is_owned_scroller(widget)},
            {id(widget) for widget in scrollers.values()})

        library_content = self._assert_clamped_scroller(
            dialog.library_scroller, 'bibliography library')
        self.assertIs(library_content, dialog.library_content)
        self._assert_clamped_scroller(dialog.entry_scroller, 'bibliography entry')
        self._assert_clamped_scroller(dialog.composer_scroller, 'bibliography composer')
        self._assert_clamped_scroller(dialog.form_scroller, 'bibliography form')

        # 上下级跳转走原生 NavigationView push/pop（与设置页子页同款），
        # 状态页 Stack 不动画；Esc 不抢为仅出栈。
        self.assertEqual(
            dialog.navigation_view.get_visible_page_tag(),
            dialog.PAGE_LIBRARY)
        self.assertTrue(dialog.navigation_view.get_animate_transitions())
        self.assertFalse(dialog.navigation_view.get_pop_on_escape())
        self.assertEqual(
            set(dialog.navigation_pages),
            {'library', 'entry', 'cite', 'form'})
        for tag, nav_page in dialog.navigation_pages.items():
            self.assertEqual(nav_page.get_tag(), tag)
            self.assertIs(
                dialog.navigation_view.find_page(tag), nav_page)
        self.assertEqual(
            dialog.library_stack.get_transition_type(),
            Gtk.StackTransitionType.NONE)
        self.assertEqual(
            dialog.composer_stack.get_transition_type(),
            Gtk.StackTransitionType.NONE)

        # 搜索框、来源切换与底部操作条固定在滚动区之外。
        self.assertFalse(self._is_inside(dialog.search_entry, dialog.library_scroller))
        self.assertFalse(self._is_inside(dialog.source_button, dialog.library_scroller))
        self.assertFalse(self._is_inside(dialog.library_footer, dialog.library_scroller))
        # 搜索框按组件推荐宽度（NARROW 400/300）限宽居中，不随弹窗拉满。
        self.assertIs(dialog.search_clamp.get_child(), dialog.search_entry)
        self.assertEqual(dialog.search_clamp.get_maximum_size(), 400)
        self.assertEqual(dialog.search_clamp.get_tightening_threshold(), 300)
        self.assertFalse(self._is_inside(dialog.search_clamp, dialog.library_scroller))
        # 来源切换器与搜索框共用标题栏标题区（原生 PreferencesDialog
        # 同款模式）：搜索激活时替换来源标题，控件上下由标题栏固定内距
        # 各留 6px，不再单独占内容行。来源切换器是单行标题下拉按钮，
        # 标题与当前文件名同处一个水平 Box，标题栏保持官方单行高度。
        title_parent = dialog.source_title_label.get_parent()
        self.assertIsInstance(title_parent, Gtk.Box)
        self.assertEqual(title_parent.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.assertIs(dialog.source_name_label.get_parent(), title_parent)
        self.assertIs(dialog.source_arrow.get_parent(), title_parent)
        library_header = dialog.library_header
        title_stack = dialog.library_title_stack
        self.assertIs(library_header.get_title_widget(), title_stack)
        self.assertIs(dialog.source_button.get_parent(), title_stack)
        self.assertIs(dialog.search_clamp.get_parent(), title_stack)
        self.assertEqual(title_stack.get_visible_child_name(), 'title')
        self.assertEqual(
            title_stack.get_transition_type(), Gtk.StackTransitionType.CROSSFADE)
        self.assertEqual(dialog.source_button.get_halign(), Gtk.Align.CENTER)
        # 搜索切换按钮紧跟在标题栏最左的加号之后，保持加号最左约束。
        self.assertIs(dialog.search_button.get_prev_sibling(), dialog.add_button)
        self.assertTrue(library_header.get_show_end_title_buttons())
        self.assertFalse(library_header.get_show_start_title_buttons())
        # 二级页不重复显示窗口叉号：左上角统一用 Back 返回箭头，Esc 仍走
        # 弹窗关闭；Form 不再用 Cancel 文字按钮表示返回上级。
        for secondary_header in (
                dialog.entry_header, dialog.composer_header,
                dialog.form_header):
            self.assertFalse(secondary_header.get_show_start_title_buttons())
            self.assertFalse(secondary_header.get_show_end_title_buttons())
        form_buttons = [widget for widget in self._descendants(dialog.form_header)
                        if isinstance(widget, Gtk.Button)]
        self.assertTrue(any(
            widget.get_icon_name() == 'go-previous-symbolic'
            for widget in form_buttons))
        self.assertFalse(any(
            widget.get_label() == 'Cancel' for widget in form_buttons))
        # 状态页与列表是 Stack 的同级分支，不装在滚动视口里。
        self.assertEqual(dialog.library_stack.get_visible_child_name(), 'list')
        self.assertFalse(self._is_inside(dialog.library_status_page, dialog.library_scroller))
        self.assertIs(dialog.library_status_page.get_parent(), dialog.library_stack)
        self.assertFalse(self._is_inside(dialog.composer_empty_page, dialog.composer_scroller))
        self.assertIs(dialog.composer_empty_page.get_parent(), dialog.composer_stack)
        # 错误横幅固定在内容滚动区外，滚动表单时不会把报错卷出视野。
        self.assertFalse(self._is_inside(dialog.entry_banner, dialog.entry_scroller))
        self.assertFalse(self._is_inside(dialog.form_banner, dialog.form_scroller))
        self.assertFalse(self._is_inside(dialog.composer_banner, dialog.composer_scroller))

    def test_bibliography_manager_header_search_mode(self):
        '''标题栏搜索模式：激活替换标题，Esc 退出并清空过滤。'''
        dialog = BibliographyManagerDialog(None, None)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'search.bib')
            with open(path, 'w', encoding='utf-8') as bib:
                bib.write(
                    '@article{alpha,\n  title = {Alpha Paper},\n'
                    '  author = {Ada},\n  year = {2024},\n}\n'
                    '@article{beta,\n  title = {Beta Paper},\n'
                    '  author = {Grace},\n  year = {2023},\n}\n')
            source = {'path': path, 'label': 'search.bib', 'document': None}
            dialog.sources = [source]
            dialog._rebuild_source_model(0)
            dialog._select_source(source)
            stack = dialog.library_title_stack
            self.assertEqual(stack.get_visible_child_name(), 'title')
            self.assertEqual(len(dialog.entry_rows), 2)

            dialog.search_button.set_active(True)
            self.assertEqual(stack.get_visible_child_name(), 'search')
            self.assertTrue(dialog.search_button.get_active())
            dialog.search_entry.set_text('Alpha')
            # Gtk.SearchEntry 的 search-changed 有防抖；单测直接触发刷新。
            dialog._refresh_entry_rows()
            self.assertEqual(len(dialog.entry_rows), 1)

            # Esc（stop-search）只退出搜索并还原完整列表，不关闭弹窗。
            dialog._on_search_stop(dialog.search_entry)
            self.assertFalse(dialog.search_button.get_active())
            self.assertEqual(stack.get_visible_child_name(), 'title')
            self.assertEqual(dialog.search_entry.get_text(), '')
            self.assertEqual(len(dialog.entry_rows), 2)


def _walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    if child is None and isinstance(widget, Adw.Dialog):
        child = widget.get_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def _mnemonic_key(label):
    index = 0
    while index < len(label):
        if label[index] == '_':
            if index + 1 < len(label) and label[index + 1] == '_':
                index += 2
                continue
            return label[index + 1].lower() if index + 1 < len(label) else None
        index += 1
    return None


def _mnemonic_pairs(root):
    '''Return [(key_char, label)] for Gtk.Buttons with underlines enabled.'''
    pairs = []
    for widget in _walk_widgets(root):
        if (isinstance(widget, Gtk.Button) and widget.get_use_underline()
                and widget.get_visible()):
            label = widget.get_label() or ''
            key = _mnemonic_key(label)
            if key is not None:
                pairs.append((key, label))
    return pairs


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DialogMnemonicConflictTest(unittest.TestCase):
    '''同一窗口/页面状态下可见按钮的 Alt+字母 助记符不得重复。'''

    def assert_unique_keys(self, pairs, expected_keys):
        keys = [key for key, _label in pairs]
        self.assertEqual(len(keys), len(set(keys)), pairs)
        self.assertEqual(set(keys), set(expected_keys), pairs)

    def test_document_properties_buttons(self):
        view = DocumentPropertiesView(None)
        pairs = _mnemonic_pairs(view)
        self.assert_unique_keys(pairs, {'c', 'a', 'f'})
        self.assertEqual(view.close_button.get_label(), '_Cancel')
        self.assertEqual(view.apply_button.get_label(), '_Apply')
        self.assertEqual(view.project_configuration_button.get_label(), 'Con_figure')

    def test_insert_image_buttons_across_source_states(self):
        view = InsertImageView(None)
        pairs = _mnemonic_pairs(view)
        self.assert_unique_keys(pairs, {'c', 'i', 'h'})
        self.assertIn(('h', 'C_hoose…'), pairs)
        self.assertIn(('i', '_Insert'), pairs)

        view.set_source_file('/home/user/project/figure.png')
        self.assertEqual(view.choose_button.get_label(), 'Change…')
        self.assert_unique_keys(_mnemonic_pairs(view), {'c', 'i'})

        view.set_source_file(None)
        self.assert_unique_keys(_mnemonic_pairs(view), {'c', 'i', 'h'})

        controller_source = (
            os.path.join(REPO, 'setzer/dialogs/insert_image/insert_image_controller.py'))
        with open(controller_source, encoding='utf-8') as handle:
            source = handle.read()
        self.assertNotIn("'_Choose…'", source)
        self.assertEqual(source.count("set_label(_('C_hoose…'))"), 2)

    def test_document_wizard_buttons_across_pages(self):
        view = DocumentWizardView(None)
        self.assertEqual(view.cancel_button.get_label(), '_Cancel')
        self.assertEqual(view.next_button.get_label(), '_Next')
        self.assertEqual(view.create_button.get_label(), 'C_reate')
        self.assert_unique_keys(_mnemonic_pairs(view), {'c', 'n', 'r'})

        for show_next, show_create in ((True, False), (False, True)):
            view.next_button.set_visible(show_next)
            view.create_button.set_visible(show_create)
            visible_pairs = _mnemonic_pairs(view)
            self.assert_unique_keys(visible_pairs, {'c', 'n'} if show_next else {'c', 'r'})

    def test_save_session_untitled_alert_responses(self):
        recorded = []
        original_add = Adw.AlertDialog.add_response

        def record_response(alert, response_id, label):
            original_add(alert, response_id, label)
            recorded.append((response_id, label))

        with mock.patch.object(Adw.AlertDialog, 'add_response', record_response), \
                mock.patch.object(Adw.AlertDialog, 'choose', lambda *args, **kw: None):
            dialog = SaveSessionDialog(None, SimpleNamespace())
            dialog._ask_about_untitled_documents([object()])

        responses = dict(recorded)
        self.assertEqual(responses, {
            'cancel': '_Cancel',
            'continue': 'Continue _Without Them',
            'save_documents': '_Save Documents First',
        })
        keys = [_mnemonic_key(label) for _response_id, label in recorded]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(set(keys), {'c', 'w', 's'})


if __name__ == '__main__':
    unittest.main()
