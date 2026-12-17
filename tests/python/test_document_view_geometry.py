#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''DocumentView 的编辑器几何观察者（无界面 AST 测试）。

GTK4 的 GtkWidget 没有 width/height 属性：`connect('notify::width', ...)`
不报错但永不触发（实测 TextView 从 300px 拉到 500px，do_size_allocate 各调
一次、notify 零次），GTK3 的 size-allocate 信号也已移除。gutter / sticky
scroll / multicursor 这些覆盖在编辑器上的 DrawingArea 只能靠
DocumentView.do_size_allocate 拿到「编辑器列宽这一帧变了」的通知——侧栏开合
动画期间每帧一次，正是行号需要与正文同帧重绘的时机。'''

import ast
from pathlib import Path
import re
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]
VIEW = 'setzer/document/document_viewgtk.py'
WORKSPACE_VIEW = 'setzer/workspace/workspace_viewgtk.py'
HEADERBAR_VIEW = 'setzer/workspace/headerbar/headerbar_viewgtk.py'


def make_view():
    source = ROOT / VIEW
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls_node = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == 'DocumentView')
    names = {'do_size_allocate', 'add_size_observer', 'remove_size_observer'}
    methods = [node for node in cls_node.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'Gtk': SimpleNamespace(Box=SimpleNamespace(
        do_size_allocate=lambda self, w, h, baseline: None))}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), 'exec'),
             namespace)
    cls = type('DocumentView', (),
               {node.name: namespace[node.name] for node in methods})

    view = cls()
    view._size_observers = []
    view._last_allocated_size = None
    view._bottom_margin_calls = []
    view._update_bottom_margin = lambda height: view._bottom_margin_calls.append(height)
    view.source_view = SimpleNamespace(get_allocated_height=lambda: 600)
    return view


class TestSizeObservers(unittest.TestCase):
    def test_observer_receives_new_size(self):
        view = make_view()
        seen = []
        view.add_size_observer(lambda w, h: seen.append((w, h)))
        view.do_size_allocate(800, 600, -1)
        self.assertEqual(seen, [(800, 600)])

    def test_same_size_does_not_notify_again(self):
        view = make_view()
        seen = []
        view.add_size_observer(lambda w, h: seen.append((w, h)))
        for _ in range(5):
            view.do_size_allocate(800, 600, -1)
        # do_size_allocate 会因 baseline 变化 / 父级重新分配被反复调用，
        # 尺寸没变就不该把每帧的无意义通知推给观察者。
        self.assertEqual(seen, [(800, 600)])

    def test_animation_frames_notify_every_width_change(self):
        view = make_view()
        seen = []
        view.add_size_observer(lambda w, h: seen.append((w, h)))
        for width in (800, 780, 760, 740):
            view.do_size_allocate(width, 600, -1)
        self.assertEqual(seen, [(800, 600), (780, 600), (760, 600), (740, 600)])

    def test_removed_observer_is_not_called(self):
        view = make_view()
        seen = []
        callback = lambda w, h: seen.append((w, h))
        view.add_size_observer(callback)
        view.remove_size_observer(callback)
        view.do_size_allocate(800, 600, -1)
        self.assertEqual(seen, [])

    def test_remove_unknown_observer_is_silent(self):
        view = make_view()
        view.remove_size_observer(lambda w, h: None)

    def test_bottom_margin_still_updated_on_every_allocate(self):
        view = make_view()
        view.do_size_allocate(800, 600, -1)
        view.do_size_allocate(800, 600, -1)
        self.assertEqual(view._bottom_margin_calls, [600, 600])


def load_class_methods(relative_path, class_name, method_names, global_namespace=None):
    '''从真实源码抽取方法执行，避免无显示环境导入 GTK。'''
    source_path = ROOT / relative_path
    source = source_path.read_text(encoding='utf-8')
    tree = ast.parse(source)
    class_node = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == class_name)
    methods = [node for node in class_node.body
               if isinstance(node, ast.FunctionDef) and node.name in method_names]
    namespace = dict(global_namespace or {})
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source_path), 'exec'),
         namespace)
    return type(class_name + 'TestSubject', (),
                {node.name: namespace[node.name] for node in methods})


class MarginWidget:
    def __init__(self, margin_top):
        self.margin_top = margin_top
        self.writes = []

    def get_margin_top(self):
        return self.margin_top

    def set_margin_top(self, value):
        self.writes.append(value)
        self.margin_top = value


def make_inset_view(headerbar_height=46, fullscreen=False, headerbar_shown=True):
    cls = load_class_methods(
        WORKSPACE_VIEW, 'MainWindow', {'_sync_headerbar_content_insets'},
        {'headerbar_view': SimpleNamespace(HEADERBAR_FALLBACK_HEIGHT=46),
         'UIZoomManager': SimpleNamespace(scale_px=lambda value: int(value))})
    view = cls()
    view.headerbar = SimpleNamespace(
        widget=SimpleNamespace(get_allocated_height=lambda: view._headerbar_height))
    view._headerbar_height = headerbar_height
    view._is_fullscreen = fullscreen
    view._headerbar_visible_in_fullscreen = headerbar_shown
    view.document_stack_wrapper = MarginWidget(46)
    view.welcome_screen = MarginWidget(46)
    return view


class TestHeaderbarContentInsets(unittest.TestCase):
    def test_tracks_actual_height_and_avoids_duplicate_writes(self):
        view = make_inset_view()
        for height in (52, 52, 46):
            view._headerbar_height = height
            view._sync_headerbar_content_insets()
        self.assertEqual(view.document_stack_wrapper.writes, [52, 46])
        self.assertEqual(view.welcome_screen.writes, [52, 46])

    def test_unallocated_headerbar_uses_46_not_zero(self):
        view = make_inset_view(headerbar_height=0)
        view.document_stack_wrapper.margin_top = 0
        view.welcome_screen.margin_top = 0
        view._sync_headerbar_content_insets()
        self.assertEqual(view.document_stack_wrapper.margin_top, 46)
        self.assertEqual(view.welcome_screen.margin_top, 46)

    def test_fullscreen_hidden_uses_zero_and_restores_height(self):
        view = make_inset_view(fullscreen=True, headerbar_shown=False)
        view._sync_headerbar_content_insets()
        self.assertEqual(view.document_stack_wrapper.margin_top, 0)
        self.assertEqual(view.welcome_screen.margin_top, 0)
        view._headerbar_visible_in_fullscreen = True
        view._headerbar_height = 51
        view._sync_headerbar_content_insets()
        self.assertEqual(view.document_stack_wrapper.margin_top, 51)

    def test_pre_initialization_is_safe(self):
        cls = load_class_methods(
            WORKSPACE_VIEW, 'MainWindow', {'_sync_headerbar_content_insets'})
        cls()._sync_headerbar_content_insets()


class FakeWindowTitle:
    def __init__(self):
        self.title = ''
        self.subtitle = ''
        self.tooltip = None

    def set_title(self, value):
        self.title = value

    def set_subtitle(self, value):
        self.subtitle = value

    def set_tooltip_text(self, value):
        self.tooltip = value


def load_title_compact_predicate():
    source_path = ROOT / HEADERBAR_VIEW
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    function_node = next(node for node in tree.body
                         if isinstance(node, ast.FunctionDef)
                         and node.name == 'title_needs_compact_mode')
    namespace = {'TOOLBAR_CONTENT_HEIGHT': 34}
    exec(compile(ast.Module(body=[function_node], type_ignores=[]),
                 str(source_path), 'exec'), namespace)
    return namespace['title_needs_compact_mode']


def make_title_view(measured_height):
    cls = load_class_methods(
        HEADERBAR_VIEW, 'HeaderBar',
        {'set_document_title', '_evaluate_document_title'},
        {'Gtk': SimpleNamespace(Orientation=SimpleNamespace(VERTICAL='vertical')),
         'TOOLBAR_CONTENT_HEIGHT': 34,
         'title_needs_compact_mode': load_title_compact_predicate(),
         'UIZoomManager': SimpleNamespace(scale_px=lambda value: int(value))})
    view = cls()
    view._document_title_text = ''
    view._document_subtitle_text = ''
    view._document_title_compact = False
    view._title_relayout_id = None
    view.document_title = FakeWindowTitle()
    view._schedule_title_relayout = lambda *args: None
    view.center_button = SimpleNamespace(
        get_visible=lambda: True,
        measure=lambda orientation, width: (measured_height, measured_height, -1, -1))
    return view


class TestDocumentTitleCompactMode(unittest.TestCase):
    def test_single_title_keeps_full_text(self):
        view = make_title_view(30)
        view.set_document_title('main.tex', '')
        view._schedule_title_relayout = lambda: None
        view._evaluate_document_title()
        self.assertEqual(view.document_title.title, 'main.tex')
        self.assertEqual(view.document_title.subtitle, '')
        self.assertEqual(view.document_title.tooltip, 'main.tex')

    def test_two_line_title_collapses_when_too_tall_and_restores(self):
        view = make_title_view(40)
        view.set_document_title = lambda title, subtitle: None
        view._document_title_text = 'main.tex'
        view._document_subtitle_text = '/home/user/project'
        view._evaluate_document_title()
        self.assertEqual(view.document_title.subtitle, '')
        self.assertIn('/home/user/project', view.document_title.tooltip)

        view.center_button.measure = lambda orientation, width: (32, 32, -1, -1)
        view._evaluate_document_title()
        self.assertEqual(view.document_title.subtitle, '/home/user/project')
        # 副标题中间省略后，展开态也靠 tooltip 提供完整路径。
        self.assertIn('/home/user/project', view.document_title.tooltip)


class TestHeaderbarHeightStyles(unittest.TestCase):
    def test_no_fixed_max_height_or_global_button_reset(self):
        css = (ROOT / 'data/resources/style_gtk.css').read_text(encoding='utf-8')
        self.assertNotIn('max-height', css)
        self.assertNotRegex(css, r'(?m)^button\s*\{')
        button_rules = css.split(
            'headerbar.setzer-headerbar button.headerbar-toolbar-button', 1)[1]
        button_rules = button_rules.split('/* 符号面板', 1)[0]
        self.assertNotIn('windowcontrols', button_rules)
        self.assertNotIn('preview-page-entry', button_rules)
        self.assertNotIn('Adw.ToggleGroup', button_rules)
        self.assertNotIn('SpinButton', button_rules)

    def test_preview_diff_navigation_is_explicitly_scoped(self):
        source = (ROOT / 'setzer/workspace/preview_panel/preview_panel_viewgtk.py').read_text(
            encoding='utf-8')
        self.assertIn("self.diff_nav.add_css_class('preview-diff-controls')", source)
        self.assertIn("add_css_class('preview-diff-nav-button')", source)
        css = (ROOT / 'data/resources/style_gtk.css').read_text(encoding='utf-8')
        self.assertIn('.preview-diff-controls > button.preview-diff-nav-button', css)
        # 旧的工具栏内联导航样式不再残留（否则会误伤其它按钮的盒模型）。
        self.assertNotIn('.pdf-preview-toolbar > box.preview-diff-nav > button', css)

    def test_overlays_use_post_allocate_inset_hook(self):
        source = (ROOT / WORKSPACE_VIEW).read_text(encoding='utf-8')
        self.assertIn('Gtk.Overlay.do_size_allocate(self, width, height, baseline)', source)
        self.assertIn('self.on_after_allocate()', source)
        self.assertIn('self.document_stack_overlay = HeaderbarHostOverlay()', source)
        self.assertIn('self.welcome_overlay = HeaderbarHostOverlay()', source)


class TestNoDeadResizeConnections(unittest.TestCase):
    '''notify::width / notify::height 在 GTK4 上永不触发：源码里不允许再出现。

    连接本身不报错，坏掉的是功能（重绘/重算静默不发生），所以用源码扫描把
    这个坑钉死，而不是依赖某次人工发现。'''

    def test_no_widget_size_notify_connections(self):
        pattern = re.compile(r"""connect\(\s*['"]notify::(width|height)['"]""")
        offenders = []
        for path in sorted((ROOT / 'setzer').rglob('*.py')):
            if '__pycache__' in path.parts:
                continue
            for lineno, line in enumerate(
                    path.read_text(encoding='utf-8').splitlines(), 1):
                if line.lstrip().startswith('#'):
                    continue
                if pattern.search(line):
                    offenders.append(f'{path.relative_to(ROOT)}:{lineno}')
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
