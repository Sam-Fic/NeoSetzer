#!/usr/bin/env python3
# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''重启后源码滚动位置的恢复契约。

用户期望：关掉应用再打开，源码停在上次滚到的位置。本文件锁住这条契约的
两端：

- 落盘端：workspace.json 的 scroll_offset 必须真的被采集；
- 恢复端：偏移必须真的落回编辑器的 adjustment，且不被光标恢复触发的
  自动滚动（scroll_to_mark 是渐进式的，见 docs/dev/gtk-pitfalls.md 4.4）
  改写。

用真 GTK 控件（ScrolledWindow + GtkSourceView）而不是桩：这里要验的恰恰
是 GTK 的钳制、渐进式校准与分配时序，桩测不出来。需要显示环境，无显示
时整类跳过（与 test_command_palette_scroll.py 同一前提）。
'''

import ast
import json
import os
import shutil
import tempfile
import types
from pathlib import Path
import unittest

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
from gi.repository import GLib, Gtk, GtkSource


ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = ROOT / 'setzer' / 'workspace' / 'workspace.py'
WORKSPACE_CONTROLLER = ROOT / 'setzer' / 'workspace' / 'workspace_controller.py'

# 无显示环境下也要能跑 PDF 状态往返那一半：先装伪 gi，再 import 生产代码。
from tests.python import conftest_stub  # noqa: F401  必须先注入伪 gi

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.document_state_paths import state_paths


def _gtk_display_available():
    try:
        from gi.repository import Gdk
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


gtk_ready = _gtk_display_available()


def _pump(ms=150):
    '''推进主循环 ms 毫秒：滚动落位要等 frame clock 跑到布局相位。'''
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def _workspace_methods(*names):
    '''从生产源码提取 Workspace 方法（沿用仓库既有的 AST 提取手法）。'''
    tree = ast.parse(WORKSPACE.read_text(encoding='utf-8'))
    workspace = next(node for node in tree.body
                     if isinstance(node, ast.ClassDef) and node.name == 'Workspace')
    selected = [node for node in workspace.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('Workspace methods missing: ' + repr(sorted(missing)))
    from setzer.helpers.scroll_anchor import ScrollAnchor
    namespace = {'os': __import__('os'), 'sys': __import__('sys'),
                 'uuid': __import__('uuid'), 'ScrollAnchor': ScrollAnchor}
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(WORKSPACE), 'exec'),
         namespace)
    return {name: namespace[name] for name in names}


def _controller_methods(*names):
    '''从生产源码提取 WorkspaceController 的若干方法。

    一次提取多个：控制器的方法之间会互相调用（如 _restore_document_states
    调 _apply_anchor），只提取一个的话，被调用的那个在测试壳上不存在，
    AttributeError 又被 except 吞掉，测试就会「静默地什么都没做」。
    '''
    tree = ast.parse(WORKSPACE_CONTROLLER.read_text(encoding='utf-8'))
    controller = next(node for node in tree.body
                      if isinstance(node, ast.ClassDef)
                      and node.name == 'WorkspaceController')
    selected = [node for node in controller.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('WorkspaceController methods missing: '
                             + repr(sorted(missing)))
    namespace = {'GLib': GLib}
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(WORKSPACE_CONTROLLER), 'exec'),
         namespace)
    return {name: namespace[name] for name in names}


def _controller_method(name):
    '''从生产源码提取 WorkspaceController 的单个方法。'''
    return _controller_methods(name)[name]


class _FakeAdjustment:

    def __init__(self, value):
        self._value = value

    def get_value(self):
        return self._value


class _FakeScrolledWindow:

    def __init__(self, value):
        self._adjustment = _FakeAdjustment(value)

    def get_vadjustment(self):
        return self._adjustment


class _CollectableDocument:
    '''够 Workspace._collect_open_documents_data 采集 scroll_offset 的最小文档。'''

    def __init__(self, filename, scroll_offset):
        self.filename = filename
        self.view = type('View', (), {})()
        self.view.scrolled_window = _FakeScrolledWindow(scroll_offset)
        self.source_buffer = type('Buffer', (), {})()
        self.source_buffer.get_property = lambda key: 0
        self.source_buffer.get_has_selection = lambda: False
        self.code_folding = type('Folding', (), {})()
        self.code_folding.get_folded_regions = lambda: []
        self._pinned = False
        self._content_pending = False
        self._content_unavailable = False

    def get_filename(self):
        return self.filename

    def get_last_activated(self):
        return 1.0

    def is_latex_document(self):
        return True

    def is_typst_document(self):
        return False


class _RestorableDocument:
    '''恢复端用的文档：view 指向真实编辑器（恢复要落在真 adjustment 上）。'''

    def __init__(self, scrolled_window):
        self.view = type('View', (), {})()
        self.view.scrolled_window = scrolled_window
        self._restore_scroll_offset = None
        self._restore_scroll_anchor = None

    def apply_restored_cursor(self):
        pass


def _top_visible_line(view, y):
    '视口顶部（缓冲坐标 y）落在第几行；取不到返回 None。'
    buffer = view.get_buffer()
    for index in range(buffer.get_line_count()):
        found, iter_at = buffer.get_iter_at_line(index)
        if not found:
            break
        loc = view.get_iter_location(iter_at)
        if loc.y + loc.height > y:
            return index
    return None


def _make_document_view(view, scrolled_window):
    '''构造一个带真实会话锚点接口的 DocumentView 替身。

    生产实现的 DocumentView 需要整个 Document 对象（状态栏、构建工具链等），
    在单元测试里搭起来过重。这里取它的会话锚点方法本体，挂到一个只提供
    source_buffer / source_view / scrolled_window 的轻量外壳上——被测的是
    锚点算法与 GTK 的实际行为，不是有多少外围装配。
    '''
    from setzer.document.document_viewgtk import DocumentView

    shell = type('Shell', (), {})()
    shell.source_buffer = view.get_buffer()
    shell.source_view = view
    shell.scrolled_window = scrolled_window
    for name in ('capture_session_scroll_anchor',
                 'restore_session_scroll_anchor',
                 '_line_text', '_all_line_texts', '_top_visible_line'):
        setattr(shell, name, getattr(DocumentView, name).__get__(shell))
    return shell


@unittest.skipUnless(gtk_ready, 'GTK 不可用（无显示环境），跳过')
class SessionScrollRestoreTest(unittest.TestCase):

    TEXT = '\n'.join('line %d %s' % (i, 'x' * 50) for i in range(3000))

    def setUp(self):
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.destroy()
        self.windows = []

    def _make_editor(self, text):
        '''建一个真实编辑器（ScrolledWindow + GtkSourceView）并等它完成分配。'''
        window = Gtk.Window()
        window.set_default_size(900, 600)
        scrolled = Gtk.ScrolledWindow()
        buffer = GtkSource.Buffer()
        buffer.set_text(text)
        view = GtkSource.View.new_with_buffer(buffer)
        scrolled.set_child(view)
        window.set_child(scrolled)
        window.present()
        _pump(500)
        self.windows.append(window)
        return window, scrolled, buffer, view

    def test_editor_scroll_offset_survives_save_and_restore(self):
        '''源码滚动位置：采集 -> 恢复，数值必须原样回来。'''
        _window, scrolled, _buffer, _view = self._make_editor(self.TEXT)
        adjustment = scrolled.get_vadjustment()
        self.assertGreater(adjustment.get_upper(), 1000.0,
                          '编辑器未完成分配，滚动范围不可用')
        adjustment.set_value(30000.0)
        _pump(300)
        saved = adjustment.get_value()
        self.assertGreater(saved, 1000.0)

        # 落盘端：生产采集函数必须把 scroll_offset 写进 workspace.json 条目
        collect = _workspace_methods('_collect_open_documents_data')[
            '_collect_open_documents_data']
        document = _CollectableDocument('/tmp/session-scroll.tex', saved)
        workspace = type('Workspace', (), {})()
        workspace.open_documents = [document]
        open_documents, _untitled = collect(workspace)
        entry = open_documents['/tmp/session-scroll.tex']
        self.assertIn('scroll_offset', entry)
        self.assertAlmostEqual(entry['scroll_offset'], saved, places=3)

        # 恢复端：生产恢复函数必须把偏移落回真实编辑器的 adjustment
        restore = _controller_method('_restore_document_states')
        _window2, scrolled2, _buffer2, _view2 = self._make_editor(self.TEXT)
        restored = _RestorableDocument(scrolled2)
        restored._restore_scroll_offset = entry['scroll_offset']

        class _WorkspaceStub:

            def get_all_documents(self):
                return [restored]

        controller = type('Controller', (), {})()
        controller.workspace = _WorkspaceStub()
        restore(controller)
        _pump(500)
        self.assertAlmostEqual(
            scrolled2.get_vadjustment().get_value(), saved, places=1)

    def test_session_anchor_survives_width_change(self):
        '内容锚点在折行宽度变化后仍停在同一行（像素偏移做不到）。'
        from setzer.helpers.scroll_anchor import ScrollAnchor

        # 窄窗口采集锚点（折行很多），再用宽窗口恢复（折行变少）。
        _window, scrolled, _buffer, source_view = self._make_editor(self.TEXT)
        scrolled.set_size_request(400, -1)
        _pump(400)
        adjustment = scrolled.get_vadjustment()
        adjustment.set_value(adjustment.get_upper() * 0.5)
        _pump(300)
        top_line = _top_visible_line(source_view, adjustment.get_value())
        self.assertIsNotNone(top_line)

        # 用生产逻辑采集锚点（DocumentView 的公开接口）。
        shell = _make_document_view(source_view, scrolled)
        anchor = shell.capture_session_scroll_anchor()
        self.assertIsNotNone(anchor, '会话锚点采集失败')
        self.assertIsInstance(anchor, ScrollAnchor)
        self.assertEqual(anchor.line, top_line)

        # 宽窗口下按锚点恢复：目标行应当不变。
        scrolled.set_size_request(1200, -1)
        _pump(400)
        adjustment.set_value(0.0)
        _pump(150)
        restored = shell.restore_session_scroll_anchor(anchor)
        self.assertTrue(restored, '锚点恢复失败')
        _pump(300)
        after = _top_visible_line(source_view, adjustment.get_value())
        self.assertIsNotNone(after)
        self.assertEqual(after, top_line,
                         '折行宽度变化后锚点恢复停在了别的行')

    def test_top_line_is_the_same_as_when_searching_from_the_start(self):
        _window, scrolled, buffer, view = self._make_editor(self.TEXT)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        scrolled.set_size_request(300, -1)
        folded = buffer.create_tag('folded', invisible=True)
        buffer.apply_tag(folded, buffer.get_iter_at_line(1000)[1],
                         buffer.get_iter_at_line(1200)[1])
        _pump(600)
        shell = _make_document_view(view, scrolled)
        adjustment = scrolled.get_vadjustment()
        end = adjustment.get_upper() - adjustment.get_page_size()
        for part in (0, 0.1, 0.33, 0.34, 0.5, 0.77, 1):
            adjustment.set_value(part * end)
            _pump(150)
            value = adjustment.get_value()
            line, offset = shell._top_visible_line(value)
            self.assertEqual(line, _top_visible_line(view, value))
            top = view.get_iter_location(buffer.get_iter_at_line(line)[1]).y
            self.assertEqual(offset, value - top)

    def test_session_anchor_is_saved_and_restored_through_workspace(self):
        '锚点经 workspace.json 的采集与恢复两端往返。'
        from setzer.helpers.scroll_anchor import ScrollAnchor

        _window, scrolled, _buffer, source_view = self._make_editor(self.TEXT)
        adjustment = scrolled.get_vadjustment()
        adjustment.set_value(12000.0)
        _pump(300)
        shell = _make_document_view(source_view, scrolled)
        anchor = shell.capture_session_scroll_anchor()
        self.assertIsNotNone(anchor)

        # 采集端：生产采集函数必须把 scroll_anchor 写进 workspace.json 条目。
        collect = _workspace_methods('_collect_open_documents_data')[
            '_collect_open_documents_data']
        document = _CollectableDocument('/tmp/session-anchor.tex', 12000.0)
        document.view.capture_session_scroll_anchor = lambda: anchor
        workspace = type('Workspace', (), {})()
        workspace.open_documents = [document]
        open_documents, _untitled = collect(workspace)
        entry = open_documents['/tmp/session-anchor.tex']
        self.assertIn('scroll_anchor', entry)
        self.assertAlmostEqual(entry['scroll_anchor']['line'], anchor.line)
        # 像素偏移仍在，作为锚点失效时的兜底。
        self.assertIn('scroll_offset', entry)

        # 恢复端：条目读回后应还原成等价的锚点。
        restore_state = _workspace_methods('_restore_document_state')[
            '_restore_document_state']
        restored = _RestorableDocument(scrolled)
        restored.code_folding = type('Folding', (), {})()
        restored.code_folding.set_initial_folded_regions = lambda regions: None
        restored.set_last_activated = lambda value: None
        restored.is_typst_document = lambda: False
        controller = type('Controller', (), {})()
        controller.add_change_code = lambda *args, **kwargs: None
        restore_state(controller, restored, entry, set(), set())
        self.assertIsInstance(restored._restore_scroll_anchor, ScrollAnchor)
        self.assertEqual(restored._restore_scroll_anchor.line, anchor.line)

    def test_controller_applies_anchor_to_real_editor(self):
        '控制器路径：锚点经 _restore_document_states 落到真实编辑器。'
        methods = _controller_methods('_restore_document_states', '_apply_anchor')
        restore = methods['_restore_document_states']

        _window, scrolled, _buffer, source_view = self._make_editor(self.TEXT)
        adjustment = scrolled.get_vadjustment()
        adjustment.set_value(15000.0)
        _pump(300)
        shell = _make_document_view(source_view, scrolled)
        anchor = shell.capture_session_scroll_anchor()
        self.assertIsNotNone(anchor)

        # 模拟一次重启：新建编辑器（位置归零），只带锚点做恢复。
        _window2, scrolled2, _buffer2, source_view2 = self._make_editor(self.TEXT)
        shell2 = _make_document_view(source_view2, scrolled2)
        document = _RestorableDocument(scrolled2)
        document._restore_scroll_anchor = anchor
        # 控制器的 _apply_anchor 从 document.view 上取恢复方法：让 document 的
        # view 就是带真实锚点接口的那个外壳。
        document.view = shell2
        document.view.scrolled_window = scrolled2

        class _WorkspaceStub:

            def get_all_documents(self):
                return [document]

        controller = type('Controller', (), {})()
        controller.workspace = _WorkspaceStub()
        # _apply_anchor 是 _restore_document_states 的被调方，必须一起装到
        # 控制器实例上，否则它会被 except Exception 吞掉，锚点永不生效。
        controller._apply_anchor = types.MethodType(
            methods['_apply_anchor'], controller)
        restore(controller)
        _pump(400)
        got = scrolled2.get_vadjustment().get_value()
        self.assertAlmostEqual(got, 15000.0, places=1)

    def test_cursor_restore_does_not_override_scroll_restore(self):
        '''光标恢复触发的自动滚动不能盖掉滚动恢复。

        用户可能把视图滚到很远而把光标留在别处。恢复时先落光标会触发
        scroll_to_mark（渐进式校准，见 gtk-pitfalls 4.4），若它在校准期间
        把视图拖回光标处，用户看到的就不是「上次滚到的位置」。恢复必须在
        光标定位之后落回保存的偏移。
        '''
        _window, scrolled, buffer, _view = self._make_editor(self.TEXT)
        adjustment = scrolled.get_vadjustment()
        saved = 30000.0

        # 光标留在文档开头，视图被滚到深处（用户滚走的光标状态）
        buffer.place_cursor(buffer.get_iter_at_line(0)[1])
        adjustment.set_value(saved)
        _pump(300)
        self.assertAlmostEqual(adjustment.get_value(), saved, places=1)

        # 重启恢复：光标被重新定位到文档开头，触发一次自动滚动
        buffer.place_cursor(buffer.get_iter_at_offset(0))
        buffer.place_cursor(buffer.get_iter_at_line(0)[1])
        _pump(150)

        # 随后恢复端写入保存的滚动偏移；等 GTK 渐进式校准跑完也不该被改写
        def _apply_scroll(a=adjustment, v=saved):
            a.set_value(v)
            return False

        GLib.idle_add(_apply_scroll)
        _pump(900)
        self.assertAlmostEqual(adjustment.get_value(), saved, places=1)


class _FakePreviewContent:
    '''PDF 画布：ScrollingWidget 把滚动偏移同步到 scrolling_offset_* 属性。'''

    def __init__(self, x, y):
        self.scrolling_offset_x = x
        self.scrolling_offset_y = y


class _FakeZoomManager:

    zoom_level = 1.0
    zoom_mode = 'manual'

    def __init__(self):
        self._restore_pending = None
        self._restore_page_pending = None

    def set_zoom_level(self, level):
        self.zoom_level = level


class _FakePreview:

    def __init__(self, pdf_filename, x, y):
        self.pdf_filename = pdf_filename
        self.view = type('View', (), {})()
        self.view.content = _FakePreviewContent(x, y)
        self.zoom_manager = _FakeZoomManager()
        self.layout = None
        self.poppler_document = None
        self.single_page = False

    def set_pdf_filename(self, filename):
        self.pdf_filename = filename

    def load_pdf(self):
        pass

    def get_pdf_date(self):
        return os.path.getmtime(self.pdf_filename)


class _FakeLatexDocument:
    '''够 DocumentSettings.save/restore 走 PDF 预览状态分支的最小文档。'''

    def __init__(self, filename, pdf_filename, x, y):
        self.filename = filename
        self.preview = _FakePreview(pdf_filename, x, y)
        self.bookmarks = type('Bookmarks', (), {})()
        self.bookmarks.get_data_for_persistence = lambda: []
        self.code_folding = type('Folding', (), {})()
        self.code_folding.get_folded_regions = lambda: []
        self.recent_symbols = []
        self.ai_annotations = None
        self.collapsed_sections = set()
        self.save_date = None
        self.per_document_overrides = {}

    def is_latex_document(self):
        return True


class PreviewScrollStateRoundtripTest(unittest.TestCase):
    '''PDF 预览滚动偏移的落盘 -> 恢复往返（无需显示环境）。'''

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix='neosetzer-preview-scroll-')
        self.config_dir = os.path.join(self.work, 'config')
        os.makedirs(self.config_dir, exist_ok=True)
        self.pdf = os.path.join(self.work, 'doc.pdf')
        self.tex = os.path.join(self.work, 'doc.tex')
        with open(self.tex, 'w', encoding='utf-8') as handle:
            handle.write('\\documentclass{article}\n\\begin{document}\nX\\end{document}\n')
        with open(self.pdf, 'wb') as handle:
            handle.write(b'%PDF-1.4\n%%EOF\n')

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def test_preview_offset_roundtrip(self):
        '''保存的 xoffset/yoffset 必须被恢复成同一组待应用的偏移。'''
        from setzer.settings.document_settings import DocumentSettings

        document = _FakeLatexDocument(self.tex, self.pdf, 12.5, 3456.75)
        original_config = ServiceLocator.get_config_folder
        ServiceLocator.get_config_folder = lambda: self.config_dir
        try:
            DocumentSettings.save_document_state(document)
            json_path, _pickle_path = state_paths(
                document.filename, self.config_dir)
            self.assertTrue(os.path.exists(json_path),
                            'PDF 预览状态未落盘')
            with open(json_path, encoding='utf-8') as handle:
                data = json.load(handle)
        finally:
            ServiceLocator.get_config_folder = original_config

        self.assertAlmostEqual(data['xoffset'], 12.5, places=3)
        self.assertAlmostEqual(data['yoffset'], 3456.75, places=3)

        # 恢复端：同 mtime 的 PDF 才按精确偏移恢复（PDF 重建时退化为页码）
        restored = _FakeLatexDocument(self.tex, self.pdf, 0.0, 0.0)
        DocumentSettings._restore_preview_state(restored, data)
        manager = restored.preview.zoom_manager
        self.assertIsNotNone(manager._restore_pending,
                             '精确滚动位置未被恢复为待应用偏移')
        self.assertAlmostEqual(manager._restore_pending[0], 12.5, places=3)
        self.assertAlmostEqual(manager._restore_pending[1], 3456.75, places=3)


if __name__ == '__main__':
    unittest.main()
