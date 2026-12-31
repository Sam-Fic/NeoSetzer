#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""左侧栏第五档 Collaboration 页的 GTK 集成与 Workspace 互斥测试。"""

import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import builtins
if not getattr(builtins, '_', None):
    builtins._ = lambda s: s

gtk_ready = False
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    Gtk.init()
    Adw.init()
    # Without a display Gtk.init() does not raise.
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

from setzer.helpers.observable import Observable
from setzer.collab.history_timeline import build_timeline, group_file_versions


def find_alert_dialog():
    """找出当前呈现的 Adw.AlertDialog（确认框）。"""
    def search(node):
        if isinstance(node, Adw.AlertDialog):
            return node
        child = node.get_first_child()
        while child is not None:
            found = search(child)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    for toplevel in Gtk.Window.list_toplevels():
        found = search(toplevel)
        if found is not None:
            return found
    return None


def _pump(ms=120):
    ctx = GLib.MainContext.default()
    end = time.time() + ms / 1000.0
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)


@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class TestCollabSidebarPage(unittest.TestCase):

    def _make_workspace(self, root):
        doc = Gtk.TextView()  # placeholder, replaced with minimal document stub below
        del doc

        settings_obj_holder = []
        class DocStub(Observable):
            def __init__(self, path):
                super().__init__()
                self.filename = path
                self.settings = settings_obj_holder[0]
                buf = Gtk.TextBuffer()
                buf.set_text('alpha beta gamma\ndelta\n')
                self.source_buffer = buf
                self.ai_annotations = None

            def get_filename(self):
                return self.filename

            def get_dirname(self):
                return os.path.dirname(self.filename)

            def get_all_text(self):
                return 'alpha beta gamma\ndelta\n'

        class Settings(Observable):
            def __init__(self):
                super().__init__()
                self.data = {'window_state': {'sidebar_page': 'document_structure'},
                             'preferences': {'collab_enabled': True}}
            def get_value(self, section, key):
                return self.data.get(section, {}).get(key)
            def set_value(self, section, key, value):
                self.data.setdefault(section, {})[key] = value
                self.add_change_code('settings_changed', (section, key, value))
        settings_obj_holder.append(Settings())
        path = os.path.join(root, 'main.tex')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('alpha beta gamma\ndelta\n')
        doc = DocStub(path)
        from setzer.document.ai_annotations.ai_annotations import AiAnnotations
        doc.ai_annotations = AiAnnotations(doc)


        class FakeSession:
            def __init__(self):
                self.state = 'active'
                self.root_dir = root
                self.project_id = 'proj'
                self.base_url = 'http://127.0.0.1:5810'
                self.share_url = self.base_url + '/?project=proj'
                self.user_name = 'Host'
                self._stopping = False
                self.comment_threads = [{
                    'id': 't1', 'path': 'main.tex', 'line': 1, 'from': 0, 'to': 5,
                    'quote': 'alpha', 'author': 'Alice', 'createdAt': 1000, 'resolved': False,
                    'messages': [{'id': 'm1', 'author': 'Alice', 'text': 'Please check', 'ts': 1000}],
                }]
                self.chat_messages = [
                    {'id': 'c1', 'author': 'Alice', 'text': 'Hello @Host', 'ts': 1000},
                ]
                self.open_comment_count = 1
                self.unread_chat_count = 1
                self.unread_mention_count = 1
                self.peers = [{'name': 'Alice'}]
                self.shared_projects = []
                self._listeners = []

            def connect_listener(self, cb):
                self._listeners.append(cb)

            def disconnect_listener(self, cb):
                if cb in self._listeners:
                    self._listeners.remove(cb)

            def get_active_selection_anchor(self):
                return ('main.tex', 0, 5, 1, 'alpha', None)

            def mark_chat_read(self):
                self.unread_chat_count = 0
                self.unread_mention_count = 0

            def reply_comment(self, tid, text):
                self.last_reply = (tid, text)
                return True

            def set_comment_resolved(self, tid, resolved):
                self.last_resolve = (tid, resolved)
                return True

            def edit_comment_message(self, tid, mid, text, on_success=None):
                self.last_edit = (tid, mid, text)
                return True

            def delete_comment_message(self, tid, mid, on_success=None):
                self.last_delete = (tid, mid)
                return True

            def send_chat_message(self, text, ref=None, mentions=None):
                self.last_chat = (text, ref, mentions)
                return True

        class FakeWorkspace(Observable):
            def __init__(self):
                super().__init__()
                self.settings = settings_obj_holder[0]
                self._collab_session = FakeSession()
                self.active_document = doc
                self.open_documents = [doc]
                self.show_symbols = False
                self.show_document_structure = True
                self.show_ai_agent = False
                self.show_git = False
                self.show_collab = False
                self.sidebar_page = 'document_structure'
                self.preview_presentation = False
                self.preview_popped_out = False
                self._pane_state_transient = {'sidebar': False, 'preview': False}

            def get_collab_session(self):
                return self._collab_session

            def get_active_document(self):
                return self.active_document

        ws = FakeWorkspace()
        # 直接复用真实 Workspace 的方法测试互斥与持久化语义
        from setzer.workspace.workspace import Workspace
        for name in ('set_show_symbols_or_document_structure', 'set_show_ai_agent',
                     'set_show_git', 'set_show_collab', 'activate_sidebar_page',
                     'set_sidebar_page', 'set_show_sidebar', '_persist_pane_state'):
            setattr(ws, name, getattr(Workspace, name).__get__(ws, FakeWorkspace))
        return ws

    def test_collab_page_builds_four_subpanels_and_navigates(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.collab_page import CollabPage

        with tempfile.TemporaryDirectory() as root:
            ws = self._make_workspace(root)
            page = CollabPage(ws)
            page.set_active(True)
            for name in ('history', 'git', 'comments', 'chat'):
                page.show_tab(name)
                self.assertEqual(page.current_tab(), name)
                self.assertEqual(page.stack.get_visible_child_name(), name)
                self.assertIs(page.subview_switch_group.get_stack(), page.stack)
            self.assertNotIn('overview', page.views)
            # AI 批注由侧栏 AI Agent 页统一承载，Collaboration 不再重复设子页
            self.assertNotIn('ai', page.views)
            # 别名跳转（toast / 胶囊 / 原 discuss 窗口 tab）
            page.show_tab('comments')
            self.assertIn(('proj', 't1'), page.comments_view._cards)
            page.show_tab('chat')
            self.assertEqual(len(page.chat_view._chat_rows), 1)
            self.assertEqual(page.session.unread_chat_count, 0)
            # 提及补全 widget：沿用编辑器自动补全弹层外观，不再用 boxed-list
            page.chat_view._on_mention_button()
            self.assertTrue(page.chat_view.suggest_box.get_visible())
            self.assertIn('autocomplete-widget', page.chat_view.suggest_box.get_css_classes())
            self.assertNotIn('boxed-list', page.chat_view.suggest_box.get_css_classes())
            self.assertTrue(page.chat_view._accept_suggestion())

            page.history_view.set_active(False)
            for sub in (page.history_view, page.comments_view, page.chat_view):
                # git_widget 共用 history_view 的会话引用，不需要重复 set_session
                sub.set_active(False)

            # Git Remote 的 URL 输入行直接放在侧栏底色上，不再垫 boxed-list 卡片
            remote_row = page.history_view.remote_row_container
            remote_list = remote_row.get_parent()
            self.assertIsInstance(remote_list, Gtk.ListBox)
            self.assertNotIn('boxed-list', remote_list.get_css_classes())
            self.assertEqual(remote_row.get_child().get_margin_start(), 0)
            self.assertEqual(remote_row.get_child().get_margin_end(), 0)

    def test_workspace_fifth_page_mutual_exclusion_and_persistence(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            ws = self._make_workspace(root)
            ws.activate_sidebar_page('collaboration')
            self.assertTrue(ws.show_collab)
            self.assertFalse(ws.show_document_structure)
            self.assertEqual(ws.sidebar_page, 'collaboration')
            self.assertEqual(ws.settings.get_value('window_state', 'show_collab'), True)

            ws.set_show_symbols_or_document_structure(False, True)
            self.assertFalse(ws.show_collab)
            self.assertTrue(ws.show_document_structure)

            ws.set_show_collab(True)
            ws.set_show_git(True)
            # git_sidebar_panel 默认未设置，set_show_git(True) 会拒绝；用符号页互斥校验
            self.assertFalse(ws.show_git)
            ws.set_show_symbols_or_document_structure(True, False)
            self.assertFalse(ws.show_collab)
            self.assertTrue(ws.show_symbols)

    def test_switch_group_fifth_toggle_and_panel_sync(self):
        from setzer.workspace.sidebar.sidebar_viewgtk import Sidebar as SidebarView

        view = SidebarView()
        groups = []
        for name in ('document_structure', 'git', 'ai_agent', 'collaboration'):
            group = __import__('setzer.workspace.sidebar.sidebar_viewgtk', fromlist=['build_panel_switch_group']).build_panel_switch_group()
            label = Gtk.Box()
            label.switch_group = group
            view.add_named(label, name)
            view.register_switch_group(name, group)
            groups.append(group)
        child = view.stack.get_first_child()
        page_count = 0
        while child is not None:
            page_count += 1
            child = child.get_next_sibling()
        self.assertEqual(page_count, 4)
        for group in groups:
            self.assertIs(group.get_stack(), view.stack)
        view.set_visible_child_name('collaboration')
        self.assertEqual(view.stack.get_visible_child_name(), 'collaboration')
        # 动态显隐走 ViewStackPage.set_visible：页面与切换器档位同时隐藏
        from setzer.helpers.view_switcher import get_page_button
        view.set_switch_tooltip('collaboration', 'Collab tip')
        view.set_switch_option_visible('ai_agent', False)
        self.assertFalse(view.stack.get_page(view.stack.get_child_by_name('ai_agent')).get_visible())
        # 页面显隐会重建切换器内部按钮并清掉 tooltip，Sidebar 需按最新文本补回
        for group in groups:
            self.assertIsNone(get_page_button(group, view.stack, 'ai_agent'))
            button = get_page_button(group, view.stack, 'collaboration')
            self.assertIsNotNone(button)
            self.assertEqual(button.get_tooltip_text(), 'Collab tip')
        view.set_switch_option_visible('ai_agent', True)
        self.assertTrue(view.stack.get_page(view.stack.get_child_by_name('ai_agent')).get_visible())
        # 隐藏当前可见页时回落到 document_structure
        view.set_visible_child_name('collaboration')
        view.set_switch_option_visible('collaboration', False)
        self.assertEqual(view.stack.get_visible_child_name(), 'document_structure')

    def test_history_diff_and_session_comment_api_payloads(self):
        from setzer.collab.session import CollabSession

        ws = SimpleNamespace(open_documents=[], settings=SimpleNamespace(get_value=lambda *a: ''), get_active_document=lambda: None)
        session = CollabSession(ws, '/tmp/project', project_id='proj')
        session.base_url = 'http://127.0.0.1:9'
        session.state = 'active'
        posted = []
        def sync_thread(*args, **kwargs):
            target = kwargs.get('target')
            return SimpleNamespace(start=lambda: target())
        with mock.patch('setzer.collab.session.api_request', side_effect=lambda *a, **kw: posted.append((a, kw)) or {'ok': True}), \
             mock.patch('setzer.collab.session.threading.Thread', side_effect=sync_thread):
            self.assertTrue(session.edit_comment_message('t1', 'm1', 'new text'))
            self.assertTrue(session.delete_comment_message('t1', 'm1'))
            self.assertTrue(session.send_chat_message('@all ping', ref={'file': 'a.tex', 'line': 3}, mentions=['all']))
            self.assertTrue(session.recall_chat_message('c9'))
        self.assertEqual(posted[0][0][3], '/api/comments')
        self.assertEqual(posted[0][1]['body']['op'], 'edit')
        self.assertEqual(posted[1][1]['body']['op'], 'delete')
        self.assertEqual(posted[2][1]['body']['mentions'], ['all'])
        self.assertEqual(posted[2][1]['body']['ref'], {'file': 'a.tex', 'line': 3})
        self.assertEqual(posted[3][0][3], '/api/chat')
        self.assertEqual(posted[3][1]['body'], {'op': 'delete', 'id': 'c9'})

    def test_history_follows_active_document_project_across_shared_projects(self):
        """切换活动文档时，History 要跟着该文档所属的共享项目切换并刷新。"""
        import tempfile
        from types import SimpleNamespace
        from setzer.workspace.sidebar.collab_page.collab_page import CollabPage

        with tempfile.TemporaryDirectory() as tmp:
            root_a = os.path.join(tmp, 'proj_a')
            root_b = os.path.join(tmp, 'proj_b')
            os.makedirs(root_a)
            os.makedirs(root_b)
            with open(os.path.join(root_a, 'main.tex'), 'w', encoding='utf-8') as fh:
                fh.write('a\n')
            open_path = os.path.join(root_b, 'thesis.tex')
            with open(open_path, 'w', encoding='utf-8') as fh:
                fh.write('b\n')

            ws = self._make_workspace(root_a)
            session = ws._collab_session
            session.shared_projects = [('proj', root_a), ('proj_b', root_b)]
            doc_b = SimpleNamespace(
                filename=open_path, get_filename=lambda: open_path, ai_annotations=None)
            ws.open_documents = [ws.active_document, doc_b]

            calls = []

            def fake_api(_session, _method, _path, pid=None, timeout=30, **kwargs):
                calls.append(pid)
                path = 'main.tex' if pid == 'proj' else 'thesis.tex'
                return {'entries': [{'id': 1, 'path': path, 'ts': 1000, 'op': 'edit',
                                     'hash': 'h', 'authors': ['A']}], 'labels': []}

            with mock.patch('setzer.workspace.sidebar.collab_page.history_panel.api_call',
                            side_effect=fake_api):
                page = CollabPage(ws)
                page.set_active(True)
                hv = page.history_view
                try:
                    _pump(300)
                    self.assertTrue(hv.project_dropdown.get_visible())
                    self.assertEqual(hv._selected_project_id(), 'proj')
                    self.assertEqual(hv._items[0]['files'], ['main.tex'])

                    # 旧项目的请求还在路上（面板 busy）时切到另一项目的文档：
                    # 这次刷新不能被 _busy 吞掉，旧请求结束后要自动重拉新项目。
                    hv._busy = True
                    ws.active_document = doc_b
                    ws.add_change_code('new_active_document', doc_b)
                    self.assertEqual(hv._selected_project_id(), 'proj_b')
                    self.assertEqual(hv.project_dropdown.get_selected(), 1)
                    self.assertEqual(hv._items, [])
                    hv.set_busy(False)
                    _pump(400)
                    self.assertIn('proj_b', calls)
                    self.assertEqual(hv._items[0]['files'], ['thesis.tex'])

                    # 切回第一个项目的文档，同样自动跟随。
                    ws.active_document = ws.open_documents[0]
                    ws.add_change_code('new_active_document', ws.open_documents[0])
                    _pump(300)
                    self.assertEqual(hv._selected_project_id(), 'proj')
                    self.assertEqual(hv._items[0]['files'], ['main.tex'])
                finally:
                    # 清理可能挂起的主循环重试定时器
                    if hv._pending_refresh_id is not None:
                        GLib.source_remove(hv._pending_refresh_id)
                        hv._pending_refresh_id = None

    def test_git_panel_follows_active_document_project_and_clears_previous_remote(self):
        import tempfile
        from types import SimpleNamespace
        from setzer.workspace.sidebar.collab_page.collab_page import CollabPage

        with tempfile.TemporaryDirectory() as tmp:
            root_a = os.path.join(tmp, 'proj_a')
            root_b = os.path.join(tmp, 'proj_b')
            os.makedirs(root_a)
            os.makedirs(root_b)
            with open(os.path.join(root_a, 'main.tex'), 'w', encoding='utf-8') as fh:
                fh.write('a\n')
            open_path = os.path.join(root_b, 'thesis.tex')
            with open(open_path, 'w', encoding='utf-8') as fh:
                fh.write('b\n')

            ws = self._make_workspace(root_a)
            session = ws._collab_session
            session.shared_projects = [('proj', root_a), ('proj_b', root_b)]
            doc_b = SimpleNamespace(
                filename=open_path, get_filename=lambda: open_path, ai_annotations=None)
            ws.open_documents = [ws.active_document, doc_b]

            def fake_api(_session, _method, path, pid=None, timeout=30, **kwargs):
                if path == '/api/git':
                    return {
                        'status': {
                            'branch': 'main', 'hasCommits': True, 'dirty': False,
                            'remote': 'https://{}.example/repo'.format(pid),
                        },
                        'deployKey': None, 'host': 'github.com',
                    }
                return {'entries': [], 'labels': []}

            with mock.patch('setzer.workspace.sidebar.collab_page.history_panel.api_call',
                            side_effect=fake_api):
                page = CollabPage(ws)
                page.set_active(True)
                page.show_tab('git')
                hv = page.history_view
                try:
                    _pump(400)
                    self.assertEqual(hv._selected_project_id(), 'proj')
                    self.assertEqual(hv.git_remote_row.get_text(), 'https://proj.example/repo')

                    ws.active_document = doc_b
                    ws.add_change_code('new_active_document', doc_b)
                    _pump(400)
                    self.assertEqual(hv._selected_project_id(), 'proj_b')
                    # 旧项目远端地址不能被"只在空时才写入"的逻辑保留下来
                    self.assertEqual(hv.git_remote_row.get_text(), 'https://proj_b.example/repo')
                finally:
                    if hv._pending_refresh_id is not None:
                        GLib.source_remove(hv._pending_refresh_id)
                        hv._pending_refresh_id = None

    def test_history_session_switch_clears_busy_and_fetches_new_session(self):
        import tempfile
        from types import SimpleNamespace
        from setzer.workspace.sidebar.collab_page.history_panel import CollabHistoryView

        class FakeSession:
            def __init__(self, pid, root):
                self.state = 'active'
                self.project_id = pid
                self.root_dir = root
                self.base_url = 'http://127.0.0.1:5810'
                self.share_url = self.base_url + '/?project=' + pid
                self.user_name = 'Host'
                self._stopping = False
                self.shared_projects = []
                self._listeners = []

            def connect_listener(self, cb):
                self._listeners.append(cb)

            def disconnect_listener(self, cb):
                if cb in self._listeners:
                    self._listeners.remove(cb)

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'main.tex')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('a\n')
            doc = SimpleNamespace(filename=path, get_filename=lambda: path, ai_annotations=None)
            ws = SimpleNamespace(
                settings=SimpleNamespace(get_value=lambda *a: [], connect=lambda *a: None),
                open_documents=[doc], connect=lambda *a: None,
                get_active_document=lambda: doc)
            hv = CollabHistoryView(ws)
            calls = []

            def fake_api(_session, _method, _path, pid=None, timeout=30, **kwargs):
                calls.append(pid)
                return {'entries': [{'id': 1, 'path': pid + '.tex', 'ts': 1000,
                                     'op': 'edit', 'hash': 'h', 'authors': ['A']}],
                        'labels': []}

            with mock.patch('setzer.workspace.sidebar.collab_page.history_panel.api_call',
                            side_effect=fake_api):
                s1 = FakeSession('p1', root)
                hv.set_session(s1)
                _pump(300)
                self.assertEqual(hv._items[0]['files'], ['p1.tex'])
                # 模拟旧会话请求在途时切换会话（旧回调会因 session 不一致被丢弃）
                hv._busy = True
                s2 = FakeSession('p2', root)
                try:
                    hv.set_session(s2)
                    # set_session 不应被旧会话的 _busy 卡住：应立刻为 p2 发起新请求
                    self.assertIn('p2', calls)
                    _pump(300)
                    self.assertFalse(hv._busy)
                    self.assertEqual(hv._items[0]['files'], ['p2.tex'])
                finally:
                    if hv._pending_refresh_id is not None:
                        GLib.source_remove(hv._pending_refresh_id)
                        hv._pending_refresh_id = None

    def test_comments_view_subscribes_late_bound_session_and_refreshes_on_resolve(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView

        with tempfile.TemporaryDirectory() as root:
            ws = self._make_workspace(root)
            session = ws._collab_session
            # 面板先于协作会话创建：此时尚未开始协作
            ws._collab_session = None
            view = CollabCommentsView(ws)
            self.assertNotIn(view._on_session_changed, session._listeners)
            # 开始协作后 CollabPage 通过 set_session 绑定会话，必须订阅会话变化
            ws._collab_session = session
            view.set_session(session)
            self.assertEqual(session._listeners.count(view._on_session_changed), 1)
            view.refresh()
            self.assertEqual(session._listeners.count(view._on_session_changed), 1)
            self.assertIn(('proj', 't1'), view._cards)

            # 服务端 resolve 后 discuss 快照到达并通知 listener，Open 列表应立即移除该卡片
            session.comment_threads[0]['resolved'] = True
            session.open_comment_count = 0
            for callback in list(session._listeners):
                callback(session)
            _pump()
            self.assertNotIn(('proj', 't1'), view._cards)

    def test_comment_filter_all_keeps_resolved_threads(self):
        """All 档必须把 resolved 线程也渲染成卡片（只有默认的 Open 档隐藏它）。

        回归背景：面板 All 档显示的条数比服务端 /api/comments 少时，要先排除
        「过滤档位把 resolved 吃掉」。这里用同一份 discuss 数据（2 open +
        1 resolved）走过真实的刷新链路，锁死三档行为：Open 只有 2 张卡片，
        切到 All 必须建出第 3 张（resolved 排最后、已挂到列表上、可见），
        再切回 Open / 再切回 All 结果可重复。
        """
        import tempfile
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView

        with tempfile.TemporaryDirectory() as root:
            ws = self._make_workspace(root)
            session = ws._collab_session
            session.comment_threads = [
                {'id': 't1', 'path': 'main.tex', 'line': 1, 'from': 0, 'to': 5, 'quote': 'alpha',
                 'author': 'Alice', 'createdAt': 1000, 'resolved': False,
                 'messages': [{'id': 'm1', 'author': 'Alice', 'text': 'check this', 'ts': 1000}]},
                {'id': 't2', 'path': 'main.tex', 'line': 2, 'from': 12, 'to': 17, 'quote': 'delta',
                 'author': 'Bob', 'createdAt': 2000, 'resolved': False,
                 'messages': [{'id': 'm2', 'author': 'Bob', 'text': 'and this', 'ts': 2000}]},
                {'id': 't3', 'path': 'main.tex', 'line': 1, 'from': 6, 'to': 11, 'quote': 'beta',
                 'author': 'Alice', 'createdAt': 3000, 'resolved': True,
                 'resolvedBy': 'Alice', 'resolvedAt': 4000,
                 'messages': [{'id': 'm3', 'author': 'Alice', 'text': 'done', 'ts': 3000}]},
            ]
            session.open_comment_count = 2
            view = CollabCommentsView(ws)
            view.set_session(session)
            view.refresh()
            _pump()

            # 默认档位是 Open：resolved 线程不出现
            self.assertEqual(view.filter_group.get_active_name(), 'open')
            self.assertEqual(view._comment_filter, 'open')
            self.assertEqual(sorted(view._cards), [('proj', 't1'), ('proj', 't2')])

            # 切到 All：三张卡片都要出来，resolved 卡片排在最后
            view.filter_group.set_active_name('all')
            _pump()
            self.assertEqual(view.filter_group.get_active_name(), 'all')
            self.assertEqual(view._comment_filter, 'all')
            self.assertEqual(sorted(view._cards), [('proj', 't1'), ('proj', 't2'), ('proj', 't3')])
            rows = list(view.cards_box)
            self.assertEqual(
                rows,
                [view._cards[('proj', 't1')], view._cards[('proj', 't2')], view._cards[('proj', 't3')]])
            # 「建出来但没挂上 / 挂上却不可见」同样表现为少一条，一并锁住
            self.assertEqual([r.get_parent() for r in rows], [view.cards_box] * 3)
            self.assertTrue(all(r.get_visible() for r in rows))
            self.assertFalse(getattr(view, '_no_threads_label', None).get_visible())

            # 档位来回切换不应该丢卡片
            view.filter_group.set_active_name('open')
            _pump()
            self.assertEqual(sorted(view._cards), [('proj', 't1'), ('proj', 't2')])
            view.filter_group.set_active_name('all')
            _pump()
            self.assertEqual(sorted(view._cards), [('proj', 't1'), ('proj', 't2'), ('proj', 't3')])
            self.assertEqual(
                list(view.cards_box),
                [view._cards[('proj', 't1')], view._cards[('proj', 't2')], view._cards[('proj', 't3')]])


@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class TestCollabSidebarUiGuidelines(unittest.TestCase):
    """锁住侧栏最小宽度与纯图标按钮 34×34 方形规范（防止隐藏子页再撑大左栏）。"""

    def _build_page_and_sidebar(self):
        import tempfile
        from gi.repository import Gdk
        css = Gtk.CssProvider()
        css.load_from_path(os.path.join(REPO, 'data/resources/style_gtk.css'))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
            os.path.join(REPO, 'data/resources/icons'))

        with tempfile.TemporaryDirectory():
            from setzer.workspace.sidebar.sidebar_viewgtk import Sidebar as SidebarView
            from setzer.workspace.sidebar.collab_page.collab_page import CollabPage
            ws = self._make_minimal_workspace()
            view = SidebarView()
            page = CollabPage(ws)
            view.add_named(page, 'collaboration')
            view.register_switch_group('collaboration', page.switch_group)
            win = Gtk.Window()
            win.set_child(view)
            win.present()
            return win, view, page

    def _make_minimal_workspace(self):
        ws = SimpleNamespace()
        ws.settings = SimpleNamespace(
            get_value=lambda *a: None, connect=lambda *a: None)
        ws.open_documents = []
        ws.connect = lambda *a: None
        ws.get_collab_session = lambda: None
        ws.get_active_document = lambda: None
        return ws

    def test_minimum_width_not_inflated_by_hidden_subpages_or_detail(self):
        win, view, page = self._build_page_and_sidebar()
        try:
            # 侧栏左栏工具栏测量基线（面板切换器 + 子视图切换器工具栏），
            # 任何子页（含隐藏的 History 详情、Git 视图）都不能把它推高。
            self.assertLessEqual(view.measure_minimum_width(), 225)
            baseline = view.measure_minimum_width()

            # 模拟选中一个带长路径的分组与长标签详情页，并切入可见状态
            for item in (
                {'kind': 'group', 'first': {'id': 1, 'ts': 0}, 'last': {'id': 2, 'ts': 0},
                 'files': ['folder/very_long_filename_for_testing_min_width.tex'],
                 'authors': ['Alice'], 'entries': [{'id': 2, 'path': 'folder/very_long_filename_for_testing_min_width.tex', 'ts': 0, 'op': 'edit'}]},
                {'kind': 'label', 'label': {'message': 'v1.0', 'commit': 'abc123', 'ts': 1000}},
            ):
                hv = page.history_view
                hv._selected_item = item
                hv._render_detail()
                hv.history_stack.set_visible_child_name('detail')
            for name in ('history', 'git', 'comments', 'chat'):
                page.show_tab(name)
                self.assertLessEqual(view.measure_minimum_width(), max(225, baseline),
                                     'tab %s inflated sidebar minimum width' % name)
                page_min = page.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                # Comments 子页工具行有过滤组 + 三枚 34px 操作按钮（评论 / Prompt / 更多），
                # 最小宽 251px；其余子页仍应保持窄栏基线。
                limit = 260 if name == 'comments' else 230
                self.assertLessEqual(page_min, limit, 'page %s min width too wide: %s' % (name, page_min))
        finally:
            win.close()

    def test_standalone_icon_buttons_are_34x34_square_and_labelled(self):
        import time
        win, view, page = self._build_page_and_sidebar()
        try:
            win.set_default_size(360, 900)
            page.set_visible(True)
            # 填充一张评论卡，覆盖卡片内的行尾/菜单按钮
            cview = page.comments_view
            cview.cards_box.append(self._make_comment_card(cview))
            page.chat_view.stack.set_visible_child_name('active')
            hv = page.history_view
            hv._selected_item = {
                'kind': 'group', 'first': {'id': 1, 'ts': 0}, 'last': {'id': 2, 'ts': 0},
                'files': ['folder/long_filename_chapter01.tex'], 'authors': ['Alice'],
                'entries': [{'id': 2, 'path': 'folder/long_filename_chapter01.tex', 'ts': 0, 'op': 'edit'}],
            }
            hv._render_detail()
            hv.history_stack.set_visible_child_name('detail')

            ctx = GLib.MainContext.default()

            def pump():
                deadline = time.time() + 0.08
                while time.time() < deadline:
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.005)

            for tag in ('history', 'git', 'comments', 'chat'):
                page.show_tab(tag)
                if tag == 'comments':
                    cview.filter_group.set_active_name('all')
                    cview.composer_box.set_visible(True)
                pump()
                non_square = []

                def walk(w):
                    if not w.get_visible() or not w.get_mapped():
                        return
                    if isinstance(w, Gtk.MenuButton):
                        ww, hh = w.get_width(), w.get_height()
                        inner = next(iter(w), None)
                        iw, ih = (inner.get_width(), inner.get_height()) if inner else (0, 0)
                        if (ww, hh) != (34, 34) or (iw, ih) != (34, 34):
                            non_square.append(('MenuButton', ww, hh, iw, ih))
                        return
                    if isinstance(w, Gtk.Button) and w.get_label() is None and (
                            w.get_icon_name() or isinstance(w.get_child(), Gtk.Image)):
                        ww, hh = w.get_width(), w.get_height()
                        if (ww, hh) != (34, 34):
                            non_square.append((w.get_icon_name() or 'image-child', ww, hh, w.get_tooltip_text()))
                        self.assertTrue(w.get_tooltip_text(), 'icon button missing tooltip')
                    for child in w:
                        walk(child)

                walk(page.views[tag])
                self.assertEqual(non_square, [], 'tab %s non-square icon buttons (allocated size): %s' % (tag, non_square))
        finally:
            win.close()

    def test_hidden_wide_toolbar_of_other_panel_does_not_inflate_collab_min_width(self):
        win, view, page = self._build_page_and_sidebar()
        try:
            view.set_visible_child_name('collaboration')
            collab_min = view.measure_minimum_width()
            # 模拟 Git 一级页的工具栏（2 档内部切换 + 5 档主切换器，最小宽 > 260px）
            wide_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            wide_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            wide_toolbar.add_css_class('sidebar-toolbar')
            wide_toolbar.append(Gtk.Button(label=_('Changes')))
            wide_toolbar.append(Gtk.Button(label=_('Commits')))
            for name in ('a', 'b', 'c', 'd', 'e'):
                wide_toolbar.append(Gtk.Button(label=_('Panel {}'.format(name))))
            wide_page.append(wide_toolbar)
            wide_page.toolbar = wide_toolbar
            view.add_named(wide_page, 'wide_panel')

            view.set_visible_child_name('wide_panel')
            self.assertGreater(view.measure_minimum_width(), 250)
            view.set_visible_child_name('collaboration')
            self.assertEqual(view.measure_minimum_width(), collab_min)
        finally:
            win.close()

    def test_apply_history_and_git_status_tolerate_non_dict_response(self):
        win, view, page = self._build_page_and_sidebar()
        try:
            hv = page.history_view
            # 模拟 api_request 异常返回 bytes：不应抛出 AttributeError，而是走错误提示分支
            hv._apply_history(b'{"entries": []}', None)
            self.assertTrue(hv.status_label.get_visible())
            hv._apply_git_status(b'bad', None)
            self.assertIn('Unexpected response', hv.git_status_row.get_subtitle() or '')
            hv._apply_history({'entries': [], 'labels': []}, None)
            self.assertEqual(hv._entries, [])
        finally:
            win.close()

    def test_api_request_json_default_and_raw_bytes(self):
        from setzer.collab import server as server_mod

        class FakeResp:
            def __init__(self, payload, status=200):
                self.payload = payload
                self.status = status
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return self.payload

        class FakeOpener:
            def __init__(self, payload):
                self.payload = payload
            def open(self, req, timeout=None):
                return FakeResp(self.payload)

        with mock.patch.object(server_mod.urllib.request, 'build_opener', return_value=FakeOpener(b'{"entries": [1]}')):
            data = server_mod.api_request('http://127.0.0.1:9', 'p1', 'GET', '/api/history')
            self.assertEqual(data, {'entries': [1]})
        with mock.patch.object(server_mod.urllib.request, 'build_opener', return_value=FakeOpener(b'\x00\x01')):
            raw = server_mod.api_request('http://127.0.0.1:9', 'p1', 'GET', '/api/history/blob', raw=True)
            self.assertEqual(raw, b'\x00\x01')

    def test_format_api_error_unwraps_json_error_and_newlines(self):
        from setzer.collab.server import TexwerkError
        from setzer.workspace.sidebar.collab_page.panel_helpers import format_api_error

        detail = '{"error":"The remote needs a key.\\n\\nfatal: \'origin\' does not appear to be a git repository"}'
        err = TexwerkError('http_400:' + detail, status=400,
                           payload={'error': "The remote needs a key.\n\nfatal: 'origin' does not appear to be a git repository"})
        text = format_api_error(err)
        self.assertEqual(text, "The remote needs a key.\n\nfatal: 'origin' does not appear to be a git repository")
        self.assertNotIn('{"error"', text)
        self.assertNotIn('\\n', text)

        # payload 缺失（如响应体被截断）时仍尝试从 http_NNN:{...} 中解出 error
        truncated = TexwerkError('http_400:' + detail, status=400, payload=None)
        self.assertEqual(format_api_error(truncated), format_api_error(err))

        # 非 JSON 错误原样返回
        plain = TexwerkError('http_502:Bad Gateway', status=502, payload=None)
        self.assertEqual(format_api_error(plain), 'http_502:Bad Gateway')
        self.assertEqual(format_api_error('boom'), 'boom')

        # Git 面板输出区仍保持窄栏自动换行
        win, view, page = self._build_page_and_sidebar()
        try:
            self.assertEqual(page.history_view.git_output.get_wrap_mode(), Gtk.WrapMode.WORD_CHAR)
        finally:
            win.close()

    def test_comment_toolbar_actions_collapsed_into_menu_button(self):
        win, view, page = self._build_page_and_sidebar()
        try:
            from gi.repository import Adw
            cview = page.comments_view
            # 与兄弟页一致：过滤用 Adw.ToggleGroup，列表用 boxed-list，卡片是 ListBoxRow
            self.assertIsInstance(cview.filter_group, Adw.ToggleGroup)
            self.assertTrue(cview.filter_group.has_css_class('round'), '互斥过滤组应为胶囊式 ToggleGroup')
            self.assertIn('boxed-list', cview.cards_box.get_css_classes())
            self.assertIsInstance(self._make_comment_card(cview), Gtk.ListBoxRow)
            # Prompt 已从三点菜单移出为独立按钮；三点菜单只保留全选 / 清除选择
            self.assertIsInstance(cview.prompt_btn, Gtk.Button)
            self.assertNotIsInstance(cview.prompt_btn, Gtk.MenuButton)
            self.assertEqual(cview.prompt_btn.get_icon_name(), 'chat-bubble-arrow-symbolic')
            self.assertEqual((cview.prompt_btn.measure(Gtk.Orientation.HORIZONTAL, -1)[0],
                              cview.prompt_btn.measure(Gtk.Orientation.VERTICAL, -1)[0]), (34, 34))
            self.assertFalse(cview.prompt_btn.get_sensitive())
            self.assertIsInstance(cview.more_btn, Gtk.MenuButton)
            self.assertEqual((cview.more_btn.measure(Gtk.Orientation.HORIZONTAL, -1)[0],
                              cview.more_btn.measure(Gtk.Orientation.VERTICAL, -1)[0]), (34, 34))
            menu_labels = []
            model = cview.more_btn.get_menu_model()
            for i in range(model.get_n_items()):
                section = model.get_item_link(i, 'section')
                if section is None:
                    continue
                for j in range(section.get_n_items()):
                    value = section.get_item_attribute_value(j, 'label', GLib.VariantType('s'))
                    if value is not None:
                        menu_labels.append(value.get_string())
            self.assertEqual(menu_labels, ['Select All Shown', 'Clear Selection'])
            # 选中评论后 Prompt 按钮启用，tooltip 带计数，点击打开弹窗
            cview.session = SimpleNamespace(
                state='active', _stopping=False, base_url='http://127.0.0.1:5810',
                share_url='', comment_threads=[])
            cview._on_thread_selected('t1', True)
            self.assertTrue(cview.prompt_btn.get_sensitive())
            self.assertEqual(cview.prompt_btn.get_tooltip_text(),
                             'Build Prompt from Selected Comments (1)')
            with mock.patch.object(cview, 'open_prompt_dialog') as opened:
                cview.prompt_btn.emit('clicked')
            opened.assert_called_once()
            # 评论卡片的解决/重开与回复按钮也是 34×34 纯图标按钮
            card = self._make_comment_card(cview)
            for btn in (card.resolve_btn, card.send_btn):
                self.assertIsNone(btn.get_label())
                self.assertTrue(btn.get_tooltip_text())
                self.assertEqual((btn.measure(Gtk.Orientation.HORIZONTAL, -1)[0],
                                  btn.measure(Gtk.Orientation.VERTICAL, -1)[0]), (34, 34))
        finally:
            win.close()

    @staticmethod
    def _make_comment_card(cview):
        from setzer.workspace.sidebar.collab_page.comments_panel import CommentThreadCard
        return CommentThreadCard(
            {'id': 't1', 'path': 'a.tex', 'line': 1, 'from': 0, 'to': 3, 'resolved': False, 'messages': []},
            lambda *_: None, lambda *_: None, lambda *_: True, lambda *_: True, lambda *_: None, lambda *_: None)

    def test_comment_card_uses_standard_activatable_row(self):
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView, CommentThreadCard
        events = []
        card = CommentThreadCard(
            {'id': 't1', 'path': 'a.tex', 'line': 10, 'from': 0, 'to': 5, 'quote': 'quote text',
             'resolved': False, 'messages': [{'id': 'm1', 'author': 'Alice', 'text': 'hello', 'ts': 0}]},
            lambda t: events.append(('jump', t.get('id'))), lambda tid, r: events.append('resolve'),
            lambda tid, txt: events.append('reply') or True, lambda *a: True, lambda *a: None, lambda *a: None)
        # 标题是普通标签而非按钮
        self.assertIsInstance(card.loc_label, Gtk.Label)
        self.assertNotIsInstance(card.loc_label, Gtk.Button)
        # 组件库规范：可激活行带 .activatable 样式类，悬停/按下反馈由 libadwaita
        # boxed-list 原生规则提供，不再手挂指针光标和捕获手势（内部按钮/输入框由
        # GtkListBox 原生激活规则排除，不触发整行跳转）。
        self.assertTrue(card.get_activatable())
        self.assertTrue(card.has_css_class('activatable'))
        self.assertIsNone(card.get_cursor())
        self.assertFalse(any(isinstance(c, Gtk.GestureClick) for c in card.observe_controllers()),
                         '整行点击应走 GtkListBox 原生 row-activated，不应自挂捕获手势')

        ws = SimpleNamespace(settings=SimpleNamespace(get_value=lambda *a: [], connect=lambda *a: None),
                             open_documents=[], connect=lambda *a: None)
        cv = CollabCommentsView(ws)
        box_win = Gtk.Window()
        box_win.set_default_size(360, 500)
        box_win.set_child(cv)
        box_win.present()
        try:
            cv.cards_box.append(card)
            cv.cards_box.emit('row-activated', card)
            self.assertEqual(events, [('jump', 't1')])
        finally:
            box_win.close()

    def test_comment_card_reply_placeholder_follows_thread_state(self):
        from setzer.workspace.sidebar.collab_page.comments_panel import CommentThreadCard
        thread = {'id': 't1', 'path': 'a.tex', 'line': 1, 'from': 0, 'to': 3,
                  'resolved': False, 'messages': []}
        card = CommentThreadCard(
            thread, lambda *_: None, lambda *_: None, lambda *_: True, lambda *_: True,
            lambda *_: None, lambda *_: None)
        # 每张卡片各有自己的回复框：占位符跟着该线程的 resolved 状态走，
        # open 线程是普通回复提示（复用发送按钮同一条已译文案），resolved 线程
        # 才提示「会重开该线程」。
        self.assertEqual(card.reply_entry.get_placeholder_text(), _('Reply'))
        card.update_from(dict(thread, resolved=True))
        self.assertEqual(card.reply_entry.get_placeholder_text(),
                         _('Reply (reopens resolved thread)…'))
        # 重新打开线程后回到普通提示
        card.update_from(dict(thread, resolved=False))
        self.assertEqual(card.reply_entry.get_placeholder_text(), _('Reply'))

    def test_comment_card_editing_and_reply_input_do_not_trigger_jump(self):
        """编辑输入框/回复框获得焦点时，整行激活不得抢焦点触发跳转。"""
        from setzer.workspace.sidebar.collab_page.comments_panel import CommentThreadCard
        events = []
        thread = {'id': 't1', 'path': 'a.tex', 'line': 1, 'from': 0, 'to': 3,
                  'quote': 'quoted text', 'resolved': False,
                  'messages': [{'id': 'm1', 'author': 'Alice', 'text': 'first', 'ts': 0}]}
        card = CommentThreadCard(
            thread, lambda t: events.append(('jump', t.get('id'))), lambda *_: None,
            lambda *_: True, lambda *_: True, lambda *_: None, lambda *_: None)
        win = Gtk.Window()
        win.set_default_size(360, 600)
        win.set_child(card)
        win.present()
        try:
            _pump(80)
            card._start_edit(thread['messages'][0])
            _pump(80)
            self.assertFalse(card.get_activatable())
            card.activate_jump()
            self.assertEqual(events, [])
            card._force_render()
            _pump(80)
            self.assertTrue(card.get_activatable())
            # 回复框持有焦点时整行激活被让给输入框
            with mock.patch.object(win, 'get_focus', return_value=card.reply_entry):
                card.activate_jump()
            self.assertEqual(events, [])
            # 焦点回到卡片本身时正常跳转
            with mock.patch.object(win, 'get_focus', return_value=card):
                card.activate_jump()
            self.assertEqual(events, [('jump', 't1')])
        finally:
            win.close()

    def test_comment_card_tooltip_matches_activation_state(self):
        """编辑态整卡不再可跳转，tooltip 不得继续承诺「点击卡片跳转」。"""
        from setzer.workspace.sidebar.collab_page.comments_panel import CommentThreadCard
        thread = {'id': 't1', 'path': 'a.tex', 'line': 1, 'from': 0, 'to': 3,
                  'quote': 'quoted text', 'resolved': False,
                  'messages': [{'id': 'm1', 'author': 'Alice', 'text': 'first', 'ts': 0}]}
        card = CommentThreadCard(
            thread, lambda *_: None, lambda *_: None, lambda *_: True, lambda *_: True,
            lambda *_: None, lambda *_: None)
        jump_tip = _('Click anywhere in the card to jump to this comment in the editor')
        self.assertEqual(card.get_tooltip_text(), jump_tip)
        win = Gtk.Window()
        win.set_default_size(360, 600)
        win.set_child(card)
        win.present()
        try:
            _pump(80)
            card._start_edit(thread['messages'][0])
            _pump(80)
            # 编辑态：不可激活 → 跳转 tooltip 必须撤掉
            self.assertFalse(card.get_activatable())
            self.assertIsNone(card.get_tooltip_text())
            # 取消编辑：恢复可激活与 tooltip
            card._force_render()
            _pump(80)
            self.assertTrue(card.get_activatable())
            self.assertEqual(card.get_tooltip_text(), jump_tip)
            # 会话刷新重绘消息区时同样退出编辑态，tooltip 一并恢复
            card._start_edit(thread['messages'][0])
            _pump(80)
            self.assertIsNone(card.get_tooltip_text())
            card.update_from(dict(thread, messages=[
                {'id': 'm1', 'author': 'Alice', 'text': 'edited elsewhere', 'ts': 0}]))
            _pump(80)
            self.assertTrue(card.get_activatable())
            self.assertEqual(card.get_tooltip_text(), jump_tip)
        finally:
            win.close()

    def test_comment_card_right_click_covers_whole_card_and_targets_message(self):
        """右键热区覆盖整张卡片：标题/摘录/行距都能弹菜单，按纵坐标命中消息。"""
        from setzer.workspace.sidebar.collab_page.comments_panel import CommentThreadCard
        thread = {'id': 't1', 'path': 'a.tex', 'line': 1, 'from': 0, 'to': 3,
                  'quote': 'quoted text', 'resolved': False,
                  'messages': [
                      {'id': 'm1', 'author': 'Alice', 'text': 'first', 'ts': 0},
                      {'id': 'm2', 'author': 'Bob', 'text': 'second', 'ts': 0},
                  ]}
        card = CommentThreadCard(
            thread, lambda *_: None, lambda *_: None, lambda *_: True, lambda *_: True,
            lambda *_: None, lambda *_: None)
        win = Gtk.Window()
        win.set_default_size(360, 600)
        win.set_child(card)
        win.present()
        try:
            _pump(120)
            popped = []

            def fake_popup_at(widget, x, y, callbacks, sections=None):
                popped.append((x, y, sorted(callbacks), sections))

            card._msg_ctx.popup_at = fake_popup_at

            class _Gesture:
                def set_state(self, state):
                    self.state = state

            gesture = _Gesture()
            # 卡片左上角（内边距/标题区）也能右键，回退到第一条消息
            card._on_msg_right_press(gesture, 1, 2, 2)
            self.assertEqual(len(popped), 1)
            self.assertEqual(popped[0][3][-1][0][1], 'Delete the whole thread')
            # 第二条消息所在纵向位置命中第二条消息
            _ok, bounds = card._msg_slots[1][0].compute_bounds(card._outer)
            card._on_msg_right_press(gesture, 1, 20, bounds.origin.y + 1)
            self.assertEqual(len(popped), 2)
            self.assertEqual(popped[1][3][-1][0][1], 'Delete this reply')
            # 回复输入框上的右键不被抢走（交给 Entry 自己的粘贴菜单）
            _ok, entry_bounds = card.reply_entry.compute_bounds(card._outer)
            card._on_msg_right_press(
                gesture, 1, entry_bounds.origin.x + 2,
                entry_bounds.origin.y + entry_bounds.size.height / 2)
            self.assertEqual(len(popped), 2)
        finally:
            win.close()

    def test_dropdown_menus_use_hamburger_component_not_context_menu(self):
        from setzer.workspace.sidebar.collab_page.panel_helpers import make_menu_button, build_action_menu
        btn = make_menu_button('Test Menu')
        build_action_menu(btn, 'test-menu', [
            [('Open Something', 'open', 'tag-symbolic')],
            [('Delete Something', 'delete', 'user-trash-symbolic')],
        ])
        pop = btn.get_popover()
        # 与汉堡菜单一致：Gtk.MenuButton 自动生成的 Gtk.PopoverMenu，.menu 样式、保留箭头
        self.assertIsInstance(pop, Gtk.PopoverMenu)
        self.assertIs(btn.get_popover(), pop)
        self.assertIn('menu', pop.get_css_classes())
        self.assertTrue(pop.get_has_arrow(), '三点下拉菜单应与汉堡菜单一样保留指向箭头，而不是右键菜单的无箭头样式')
        # 与右键菜单区分：不设 288 最小宽、不设 halign=START 光标定位
        self.assertEqual(pop.get_size_request()[0], -1)
        # 菜单项与汉堡菜单一致为纯文字 Gio.MenuItem（不带 icon 前缀属性）
        model = btn.get_menu_model()
        self.assertEqual(model.get_n_items(), 2)
        # 通过遍历 GMenuModel 属性检查 icon 属性不存在
        submodel = model.get_item_link(0, 'section')
        icon_val = submodel.get_item_attribute_value(0, 'icon', GLib.VariantType('s'))
        self.assertIsNone(icon_val, '下拉菜单项不应带前缀 icon（与汉堡菜单一致）')
        label_val = submodel.get_item_attribute_value(0, 'label', GLib.VariantType('s'))
        self.assertEqual(label_val.get_string(), 'Open Something')

    def test_history_timeline_row_activation_opens_diff_window_for_groups_and_labels(self):
        from types import SimpleNamespace
        from setzer.workspace.sidebar.collab_page.history_panel import CollabHistoryView
        ws = SimpleNamespace(settings=SimpleNamespace(get_value=lambda *a: [], connect=lambda *a: None),
                             open_documents=[], connect=lambda *a: None)
        hv = CollabHistoryView(ws)
        presented = []

        def fake_present(group, item):
            from setzer.workspace.sidebar.git.diff_dialog import DiffWindow
            files = []
            for path in group['files']:
                _b, _l, _op, fhash = group_file_versions(hv._entries, group, path)
                files.append((path, 'old\n', f'new {fhash}\n'))
            win = DiffWindow(files[0][0], files[0][1], files[0][2])
            win.set_files(files, heading=hv._item_heading(item))
            presented.append(win)
            win.present()

        hv._present_diff_window_for_group = fake_present
        win_root = Gtk.Window()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_size_request(340, 600)
        box.append(hv)
        win_root.set_child(box)
        try:
            win_root.present()
            entries = [
                {'id': 1, 'path': 'a.tex', 'ts': 1000, 'op': 'edit', 'hash': 'h1', 'authors': ['A']},
                {'id': 2, 'path': 'b.tex', 'ts': 2000, 'op': 'add', 'hash': 'h2b', 'authors': ['A']},
            ]
            labels = [{'message': 'v1', 'commit': 'abc12345', 'author': 'A', 'historyId': 2, 'ts': 2000}]
            hv._entries = entries
            hv._labels = labels
            hv._items = build_timeline(entries, labels)
            hv._render_timeline()

            group_row = next(r for r in hv.list if r._collab_item['kind'] == 'group')
            hv.list.emit('row-activated', group_row)
            # 点击后打开独立 DiffWindow，侧栏仍停留在列表页
            self.assertEqual(hv.history_stack.get_visible_child_name(), 'timeline')
            self.assertEqual(len(presented), 1)
            self.assertTrue(presented[0].is_visible())
            self.assertTrue(hasattr(presented[0], '_file_dropdown'))
            # 切换到第二个文件时并排窗口内容更新且标题保留标签/分组上下文
            presented[0]._file_dropdown.set_selected(1)
            self.assertIn('b.tex', presented[0].get_title())
            self.assertEqual(presented[0].new_column.buffer.get_text(
                presented[0].new_column.buffer.get_start_iter(),
                presented[0].new_column.buffer.get_end_iter(), False).strip(), 'new h2b')
            presented[0].close()

            label_row = next(r for r in hv.list if r._collab_item['kind'] == 'label')
            label_row.activate()
            self.assertEqual(len(presented), 2)
            self.assertTrue(presented[1].is_visible())
            self.assertIn('v1', presented[1].get_title())
            presented[1].close()

            # 单文件 DiffWindow（如 Git 页）不显示文件切换下拉框
            from setzer.workspace.sidebar.git.diff_dialog import DiffWindow
            single = DiffWindow('only.tex', 'a', 'b')
            single.set_files([('only.tex', 'a', 'b')], heading='Changes')
            try:
                self.assertFalse(hasattr(single, '_file_dropdown'))
                self.assertIn('Changes — only.tex', single.get_title())
            finally:
                single.close()
        finally:
            win_root.close()

    def test_history_timeline_listbox_edges_align_with_toolbar(self):
        win, view, page = self._build_page_and_sidebar()
        try:
            win.set_default_size(360, 800)
            page.show_tab('history')
            hv = page.history_view
            hv.outer_stack.set_visible_child_name('history')
            hv.history_stack.set_visible_child_name('timeline')
            hv._items = [{'kind': 'group', 'first': {'id': 1, 'ts': 1700000000000},
                          'last': {'id': 2, 'ts': 1700000060000}, 'files': ['a.tex'],
                          'authors': ['Alice'], 'entries': []}]
            hv._render_timeline()
            ctx = GLib.MainContext.default()
            deadline = time.time() + 0.1
            while time.time() < deadline:
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.005)
            _ok, lb_bounds = hv.list.compute_bounds(win)
            label_bar = hv.label_entry.get_parent()
            _ok, bar_bounds = label_bar.compute_bounds(win)
            self.assertAlmostEqual(lb_bounds.origin.x, bar_bounds.origin.x, delta=0.5,
                                   msg='listbox left edge must align with 10px toolbar edge')
            self.assertAlmostEqual(
                lb_bounds.origin.x + lb_bounds.size.width,
                bar_bounds.origin.x + bar_bounds.size.width, delta=0.5,
                msg='listbox right edge must align with 10px toolbar edge')
            self.assertAlmostEqual(lb_bounds.origin.x, 10.0, delta=0.5)
            # 行内文字左右对齐 Adw.ActionRow 的 12px 内边距（加行自身 2px = 14px），
            # 与同页评论/AI 批注卡片同档。
            row_box = hv.list.get_row_at_index(0).get_child()
            self.assertEqual(row_box.get_margin_start(), 12)
            self.assertEqual(row_box.get_margin_end(), 12)
        finally:
            win.close()

    def test_history_label_bar_top_gap_is_6px(self):
        """标签栏与子视图切换器行之间只留工具栏自身的 6px 底距（§5.5），不叠加顶 margin。"""
        win, view, page = self._build_page_and_sidebar()
        try:
            win.set_default_size(360, 800)
            page.show_tab('history')
            hv = page.history_view
            hv.outer_stack.set_visible_child_name('history')
            hv.history_stack.set_visible_child_name('timeline')
            _pump(100)
            _ok, toolbar_bounds = page.subview_toolbar.compute_bounds(win)
            _ok, switch_bounds = page.subview_switch_group.compute_bounds(win)
            _ok, bar_bounds = hv.label_entry.get_parent().compute_bounds(win)
            # 第二行工具栏的 6px 底距落在 .sidebar-toolbar 自身的 padding-bottom
            # 里（padding-top 归零），盒下沿即标签栏顶边；视觉空隙要量到内容下沿。
            gap = bar_bounds.origin.y - (switch_bounds.origin.y + switch_bounds.size.height)
            self.assertAlmostEqual(gap, 6.0, delta=0.5)
            # 不叠加顶 margin：标签栏顶边贴住工具栏盒下沿，而不是再让出 6px。
            self.assertAlmostEqual(
                bar_bounds.origin.y,
                toolbar_bounds.origin.y + toolbar_bounds.size.height, delta=0.5)
        finally:
            win.close()

    def test_chat_project_filter_row_spacing_matches_sm_rhythm(self):
        """Chat 项目过滤行：上方只留工具栏 6px 底距，下方与输入行隔 sm 档 6px（§2.2 / §5.5）。"""
        win, view, page = self._build_page_and_sidebar()
        try:
            class _Session:
                state = 'active'
                _stopping = False
                base_url = 'https://collab.example.test'
                user_name = 'me'
                root_dir = '/home/user/proj_a'
                project_id = 'proj_a'
                shared_projects = [('proj_a', '/home/user/proj_a'),
                                   ('proj_b', '/home/user/proj_b')]
                chat_messages = []
                comment_threads = []
                peers = [{'name': 'Alice'}]

                def connect_listener(self, *_a):
                    pass

                def disconnect_listener(self, *_a):
                    pass

                def mark_chat_read(self):
                    pass

            session = _Session()
            page.chat_view.set_session(session)
            page.show_tab('chat')
            _pump(120)
            cv = page.chat_view
            self.assertTrue(cv._project_filter_row.get_visible())
            compose = cv.chat_entry.get_parent().get_parent()
            _ok, toolbar_bounds = page.subview_toolbar.compute_bounds(win)
            _ok, switch_bounds = page.subview_switch_group.compute_bounds(win)
            _ok, row_bounds = cv._project_filter_row.compute_bounds(win)
            _ok, compose_bounds = compose.compute_bounds(win)
            # 过滤行顶边贴住子视图工具栏盒下沿：视觉空隙只来自工具栏的 6px 底距。
            self.assertAlmostEqual(
                row_bounds.origin.y,
                toolbar_bounds.origin.y + toolbar_bounds.size.height, delta=0.5)
            self.assertAlmostEqual(
                row_bounds.origin.y - (switch_bounds.origin.y + switch_bounds.size.height),
                6.0, delta=0.5)
            # 过滤行与输入行之间隔 sm 档 6px，不贴在一起。
            self.assertAlmostEqual(
                compose_bounds.origin.y - (row_bounds.origin.y + row_bounds.size.height),
                6.0, delta=0.5)
        finally:
            win.close()

    def test_chat_input_uses_standard_entry_and_enter_sends(self):
        """Chat 输入框使用原生 Gtk.Entry（无自绘卡片类），回车发送，@ 补全回车先补全。"""
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        sent = []

        class _Session:
            state = 'active'
            _stopping = False
            base_url = 'https://collab.example.test'
            user_name = 'me'
            chat_messages = []
            peers = [{'name': 'alice'}]

            def connect_listener(self, *_a):
                pass

            def disconnect_listener(self, *_a):
                pass

            def mark_chat_read(self):
                pass

            def get_active_selection_anchor(self):
                return None

            def send_chat_message(self, text, ref=None, mentions=None):
                sent.append(text)
                return True

        view = CollabChatView(SimpleNamespace(_collab_session=None))
        session = _Session()
        win = Gtk.Window()
        win.set_default_size(360, 500)
        win.set_child(view)
        view.session = session
        view.stack.set_visible_child_name('active')
        win.present()
        try:
            _pump(80)
            entry = view.chat_entry
            self.assertIsInstance(entry, Gtk.Entry)
            self.assertFalse(hasattr(entry, 'set_wrap_mode'))
            self.assertNotIn('setzer-text-input', entry.get_css_classes())
            self.assertNotIn('setzer-text-input-scroll', entry.get_parent().get_css_classes())

            entry.set_text('hello')
            entry.emit('activate')
            self.assertEqual(sent, ['hello'])
            self.assertEqual(entry.get_text(), '')

            # @ 补全展开时回车先补全提及，不直接发送
            entry.set_text('@al')
            entry.set_position(3)
            view._update_suggestions()
            self.assertTrue(view.suggest_box.get_visible())
            view._on_chat_activate()
            self.assertEqual(sent, ['hello'])
            self.assertEqual(entry.get_text(), '@alice ')
        finally:
            win.close()

    def test_chat_mention_completion_keeps_caret_without_selecting_all(self):
        """@ 补全后不得整段选中，光标停在补全末尾，继续输入是追加而非替换。

        Gtk.Entry 覆写的 grab_focus vfunc 会全选内容，补全路径必须用
        grab_focus_without_selecting() 再收拢光标（Tab / 点击建议行 / 提及按钮）。
        """
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        class _Session:
            state = 'active'
            _stopping = False
            base_url = 'https://collab.example.test'
            user_name = 'me'
            chat_messages = []
            peers = [{'name': 'alice'}]

            def connect_listener(self, *_a):
                pass

            def disconnect_listener(self, *_a):
                pass

            def mark_chat_read(self):
                pass

            def get_active_selection_anchor(self):
                return None

            def send_chat_message(self, text, ref=None, mentions=None):
                return True

        view = CollabChatView(SimpleNamespace(_collab_session=None))
        session = _Session()
        win = Gtk.Window()
        win.set_default_size(360, 500)
        win.set_child(view)
        view.session = session
        view.stack.set_visible_child_name('active')
        win.present()
        try:
            _pump(80)
            from gi.repository import Gdk
            entry = view.chat_entry
            for accept in ('tab', 'click'):
                entry.set_text('@al')
                entry.set_position(3)
                view._update_suggestions()
                self.assertTrue(view.suggest_box.get_visible())
                if accept == 'tab':
                    self.assertTrue(view._on_chat_key_pressed(None, Gdk.KEY_Tab, 0, 0))
                else:
                    view._on_suggest_activated()
                self.assertEqual(entry.get_text(), '@alice ')
                # 全选区间为 (0, 5)；无选区时 get_selection_bounds() 为空元组
                self.assertEqual(entry.get_selection_bounds(), (),
                                 msg='accept=%s: 补全后不应全选内容' % accept)
                self.assertEqual(entry.get_position(), len('@alice '),
                                 msg='accept=%s: 光标应在补全末尾' % accept)

            # 提及按钮插入 '@' 后同样只留下光标，不选中已有文本
            entry.set_text('hi')
            entry.set_position(2)
            view._on_mention_button()
            self.assertEqual(entry.get_text(), 'hi @')
            self.assertEqual(entry.get_selection_bounds(), (), msg='提及按钮后不应全选内容')
            self.assertEqual(entry.get_position(), len('hi @'))
        finally:
            win.close()

    def test_own_chat_message_offers_recall_and_other_does_not(self):
        """只在自己的聊天消息上显示撤回按钮，点击调用 recall_chat_message。"""
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        recalled = []

        class _Session:
            state = 'active'
            _stopping = False
            base_url = 'https://collab.example.test'
            user_name = 'me'
            peers = [{'name': 'alice'}]

            def __init__(self):
                self.chat_messages = [
                    {'id': 'c1', 'author': 'Alice', 'text': 'hello', 'ts': 1000},
                    {'id': 'c2', 'author': 'Me', 'text': 'mine', 'ts': 2000},
                ]

            def connect_listener(self, *_a):
                pass

            def disconnect_listener(self, *_a):
                pass

            def mark_chat_read(self):
                pass

            def recall_chat_message(self, message_id):
                recalled.append(message_id)
                return True

        def find_recall(widget):
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button) and child.get_icon_name() == 'chat-bubble-x-symbolic':
                    return child
                found = find_recall(child)
                if found is not None:
                    return found
                child = child.get_next_sibling()
            return None

        session = _Session()
        view = CollabChatView(SimpleNamespace(_collab_session=session))
        win = Gtk.Window()
        win.set_size_request(360, 500)
        win.set_child(view)
        win.present()
        try:
            view.refresh()
            _pump(50)
            key1 = (view.get_project_filter(), 'c1')
            key2 = (view.get_project_filter(), 'c2')
            self.assertIsNone(find_recall(view._chat_rows[key1]))
            own_btn = find_recall(view._chat_rows[key2])
            self.assertIsNotNone(own_btn)
            # 撤回对所有参与方立即生效且不可撤销：单击只弹确认框，不直接撤回
            own_btn.emit('clicked')
            _pump(120)
            self.assertEqual(recalled, [])
            dialog = find_alert_dialog()
            self.assertIsNotNone(dialog, '撤回前应弹出确认对话框')
            # 取消：什么都不发生
            dialog.emit('response', 'cancel')
            self.assertEqual(recalled, [])
            # 确认：才真正撤回
            own_btn.emit('clicked')
            _pump(120)
            dialog = find_alert_dialog()
            self.assertIsNotNone(dialog)
            dialog.emit('response', 'recall')
            self.assertEqual(recalled, ['c2'])
        finally:
            win.close()

    def test_chat_input_above_list_and_newest_on_top(self):
        """Chat 输入区固定在消息列表上方，消息最新在最上，新消息置顶不移动旧行（§5.8）。"""
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        class _Session:
            state = 'active'
            _stopping = False
            base_url = 'https://collab.example.test'
            user_name = 'me'
            peers = [{'name': 'alice'}]

            def __init__(self):
                self.chat_messages = [
                    {'id': 'c1', 'author': 'Alice', 'text': 'first', 'ts': 1000},
                    {'id': 'c2', 'author': 'Bob', 'text': 'second', 'ts': 2000},
                    {'id': 'c3', 'author': 'Alice', 'text': 'third', 'ts': 3000},
                ]

            def connect_listener(self, *_a):
                pass

            def disconnect_listener(self, *_a):
                pass

            def mark_chat_read(self):
                pass

        session = _Session()
        view = CollabChatView(SimpleNamespace(_collab_session=session))
        win = Gtk.Window()
        win.set_default_size(360, 500)
        win.set_child(view)
        win.present()
        try:
            view.refresh()
            _pump(80)
            compose = view.chat_entry.get_parent().get_parent()
            chat_page = compose.get_parent()
            self.assertIs(chat_page.get_first_child(), compose)
            self.assertIs(chat_page.get_last_child(), view.chat_scroller)
            # 输入区与列表只隔父容器 sm(6px) 一档，compose 不再叠底距
            self.assertEqual(compose.get_margin_bottom(), 0)
            self.assertEqual(chat_page.get_spacing(), 6)
            self.assertEqual(
                list(compose),
                [view.chat_entry.get_parent(), view.suggest_box])
            self.assertFalse(view.project_dropdown.get_visible())

            box = view.chat_list_box
            r3 = (view.get_project_filter(), 'c3')
            r1 = (view.get_project_filter(), 'c1')
            self.assertIs(box.get_first_child(), view._chat_rows[r3])
            self.assertIs(box.get_last_child(), view._chat_rows[r1])
            old_c3 = view._chat_rows[r3]

            session.chat_messages.append({'id': 'c4', 'author': 'Alice', 'text': 'newest', 'ts': 4000})
            view.refresh()
            _pump(30)
            r4 = (view.get_project_filter(), 'c4')
            self.assertIs(box.get_first_child(), view._chat_rows[r4])
            self.assertIs(view._chat_rows[r4].get_next_sibling(), old_c3)
            self.assertIs(box.get_last_child(), view._chat_rows[r1])

            # 空态提示只出现在无消息时，收到首条消息后撤掉
            session.chat_messages = []
            view.refresh()
            _pump(30)
            self.assertIsNotNone(view._chat_empty_hint)
            self.assertIs(box.get_first_child(), view._chat_empty_hint)
            session.chat_messages.append({'id': 'c5', 'author': 'Alice', 'text': 'hello', 'ts': 5000})
            view.refresh()
            _pump(30)
            self.assertIsNone(view._chat_empty_hint)
            r5 = (view.get_project_filter(), 'c5')
            self.assertIs(box.get_first_child(), view._chat_rows[r5])
            self.assertIs(box.get_last_child(), view._chat_rows[r5])
        finally:
            win.close()

    def test_chat_view_subscribes_late_bound_session_and_refreshes_on_message(self):
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        class _Session:
            state = 'active'
            _stopping = False
            base_url = 'https://collab.example.test'
            user_name = 'me'
            peers = [{'name': 'alice'}]

            def __init__(self):
                self.chat_messages = []
                self.listeners = []

            def connect_listener(self, cb):
                self.listeners.append(cb)

            def disconnect_listener(self, cb):
                if cb in self.listeners:
                    self.listeners.remove(cb)

            def mark_chat_read(self):
                pass

        session = _Session()
        ws = SimpleNamespace(_collab_session=None)
        # 面板先于协作会话创建，之后才通过 set_session 绑定会话
        view = CollabChatView(ws)
        ws._collab_session = session
        view.set_session(session)
        self.assertEqual(session.listeners.count(view._on_session_changed), 1)
        win = Gtk.Window()
        win.set_default_size(360, 500)
        win.set_child(view)
        win.present()
        try:
            _pump(50)
            session.chat_messages.append({'id': 'c1', 'author': 'Alice', 'text': 'hi', 'ts': 1000})
            for callback in list(session.listeners):
                callback(session)
            _pump(80)
            self.assertIn((view.get_project_filter(), 'c1'), view._chat_rows)
        finally:
            win.close()

    def test_filter_row_to_list_vertical_gap_is_6px(self):
        from types import SimpleNamespace
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView, CommentThreadCard
        ws = SimpleNamespace(settings=SimpleNamespace(get_value=lambda *a: [], connect=lambda *a: None), open_documents=[], connect=lambda *a: None)
        cv = CollabCommentsView(ws)
        box_win = Gtk.Window()
        box_win.set_default_size(360, 800)
        box_win.set_child(cv)
        box_win.present()
        try:
            c = CommentThreadCard(
                {'id': 't1', 'path': 'a.tex', 'line': 1, 'from': 0, 'to': 1, 'resolved': False, 'messages': []},
                lambda *_: None, lambda *_: None, lambda *_: True, lambda *_: True, lambda *_: None, lambda *_: None)
            cv.cards_box.append(c)
            cv.cards_scroller.set_visible(True)
            cv.empty_status.set_visible(False)
            ctx = GLib.MainContext.default()
            deadline = time.time() + 0.1
            while time.time() < deadline:
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.005)
            _ok, row_bounds = cv.filter_group.get_parent().compute_bounds(box_win)
            _ok, lb_bounds = cv.cards_box.compute_bounds(box_win)
            gap = lb_bounds.origin.y - (row_bounds.origin.y + row_bounds.size.height)
            self.assertAlmostEqual(gap, 6.0, delta=0.5)
        finally:
            box_win.close()


class TestContextMenuHelperActions(unittest.TestCase):
    """右键菜单动作名必须带 ``win.`` 前缀，否则 Gtk.PopoverMenu 解析不到窗口动作组，
    菜单项被 GTK 直接置为 insensitive（灰显、点不动，见 docs/dev/gtk-pitfalls.md §1.3）。
    同时锁住注册侧仍用裸名字（窗口自己导出成 ``win.*``）。
    """

    AI_SPEC = [('jump', 'Jump'), ('send', 'Send'), ('edit', 'Edit'),
               ('delete', 'Delete'), ('new-ann', 'New')]
    AI_SECTIONS = [
        [('jump', 'Jump'), ('edit', 'Edit')],
        [('send', 'Send')],
        [('delete', 'Delete')],
        [('new-ann', 'New')],
    ]

    def _helper(self):
        from setzer.workspace.sidebar.collab_page.panel_helpers import ContextMenuHelper
        helper = ContextMenuHelper('collab-ai', self.AI_SPEC)
        helper.set_menu_sections(self.AI_SECTIONS)
        return helper

    @staticmethod
    def _collect_actions(model):
        actions = []
        for index in range(model.get_n_items()):
            value = model.get_item_attribute_value(index, Gio.MENU_ATTRIBUTE_ACTION, None)
            if value is not None:
                actions.append(value.get_string())
                continue
            for link in (Gio.MENU_LINK_SECTION, Gio.MENU_LINK_SUBMENU):
                submenu = model.get_item_link(index, link)
                if submenu is not None:
                    actions.extend(TestContextMenuHelperActions._collect_actions(submenu))
        return actions

    @unittest.skipUnless(gtk_ready, 'GTK display unavailable')
    def test_menu_items_carry_win_prefix(self):
        model = self._helper()._model
        actions = self._collect_actions(model)
        expected = [entry for section in self.AI_SECTIONS for entry in section]
        self.assertEqual(len(actions), len(expected))
        for action in actions:
            self.assertTrue(action.startswith('win.collab-ai-ctx-'), action)
        self.assertEqual(set(actions), {
            'win.collab-ai-ctx-jump', 'win.collab-ai-ctx-send', 'win.collab-ai-ctx-edit',
            'win.collab-ai-ctx-delete', 'win.collab-ai-ctx-new-ann'})

    @unittest.skipUnless(gtk_ready, 'GTK display unavailable')
    def test_dynamic_sections_carry_win_prefix(self):
        # comments_panel 走 sections_provider 动态换标签，动作名同样必须带前缀
        helper = self._helper()
        helper.set_menu_sections([[('delete', 'Delete the whole thread')]])
        self.assertEqual(self._collect_actions(helper._model),
                         ['win.collab-ai-ctx-delete'])

    @unittest.skipUnless(gtk_ready, 'GTK display unavailable')
    def test_registration_uses_bare_action_names(self):
        class StubWindow:
            """只实现 ContextMenuHelper 用到的两个方法，避免依赖真实窗口/display。"""

            def __init__(self):
                self.actions = {}

            def lookup_action(self, name):
                return self.actions.get(name)

            def add_action(self, action):
                self.actions[action.get_name()] = action

        helper = self._helper()
        window = StubWindow()
        helper._register_actions(window)
        names = sorted(window.actions)
        self.assertEqual(names, sorted('collab-ai-ctx-{}'.format(name)
                                       for name in ['jump', 'send', 'edit',
                                                    'delete', 'new-ann']))
        for name in names:
            self.assertFalse(name.startswith('win.'), name)
        # 幂等：重复调用不重复注册
        helper._register_actions(window)
        self.assertEqual(sorted(window.actions), names)

    @unittest.skipUnless(gtk_ready, 'GTK display unavailable')
    def test_menu_action_resolves_to_registered_window_action(self):
        """菜单模型里的名字与注册名只有 ``win.`` 前缀之差（GTK 导出窗口动作组时补上）。"""
        helper = self._helper()
        menu_actions = set(self._collect_actions(helper._model))
        self.assertEqual(menu_actions, {'win.' + helper._action_id(name)
                                        for name, _label in self.AI_SPEC})


@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class TestCollabMultiProjectSidebar(unittest.TestCase):
    """多共享项目下 Comments / Chat 子面板的合并展示、过滤与按项目路由。"""

    def _make_env(self, tmp):
        dir1 = os.path.join(tmp, 'proj-alpha')
        dir2 = os.path.join(tmp, 'proj-beta')
        os.makedirs(dir1)
        os.makedirs(dir2)
        path1 = os.path.join(dir1, 'main.tex')
        path2 = os.path.join(dir2, 'main.tex')
        for path in (path1, path2):
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('alpha beta gamma\ndelta\n')

        def make_doc(path):
            return SimpleNamespace(
                get_filename=lambda p=path: p,
                source_buffer=Gtk.TextBuffer(),
                settings=None)

        doc1 = make_doc(path1)
        doc2 = make_doc(path2)

        class FakeSession:
            state = 'active'
            _stopping = False
            base_url = 'http://127.0.0.1:5810'
            share_url = base_url + '/?project=p1'
            user_name = 'Host'
            peers = []

            def __init__(self):
                self.project_id = 'p1'
                self.root_dir = dir1
                self.shared_projects = [('p1', dir1), ('p2', dir2)]
                self._listeners = []
                self.comment_threads = [
                    {'id': 't1', '_project_id': 'p1', 'path': 'main.tex', 'line': 1,
                     'from': 0, 'to': 5, 'quote': 'alpha', 'author': 'Alice',
                     'createdAt': 1000, 'resolved': False,
                     'messages': [{'id': 'm1', 'author': 'Alice', 'text': 'one', 'ts': 1000}]},
                    {'id': 't1', '_project_id': 'p2', 'path': 'main.tex', 'line': 1,
                     'from': 0, 'to': 5, 'quote': 'alpha', 'author': 'Bob',
                     'createdAt': 2000, 'resolved': False,
                     'messages': [{'id': 'm1', 'author': 'Bob', 'text': 'two', 'ts': 2000}]},
                    {'id': 't2', '_project_id': 'p2', 'path': 'other.tex', 'line': 3,
                     'from': None, 'to': None, 'quote': '', 'author': 'Bob',
                     'createdAt': 3000, 'resolved': True,
                     'messages': []},
                ]
                self.chat_messages = [
                    {'id': 'c1', '_project_id': 'p1', 'author': 'Alice', 'text': 'in p1', 'ts': 1000},
                    {'id': 'c1', '_project_id': 'p2', 'author': 'Bob', 'text': 'in p2', 'ts': 2000},
                ]
                self.comment_prompt_presets = [
                    {'id': 'pr1', '_project_id': 'p1', 'name': 'Fix p1', 'template': 'fix {{project}}'},
                    {'id': 'pr1', '_project_id': 'p2', 'name': 'Fix p2', 'template': 'fix {{project}}'},
                ]
                self.open_comment_count = 2
                self.unread_chat_count = 1
                self.unread_mention_count = 0
                self.calls = []

            def connect_listener(self, cb):
                if cb not in self._listeners:
                    self._listeners.append(cb)

            def disconnect_listener(self, cb):
                if cb in self._listeners:
                    self._listeners.remove(cb)

            def get_project_root(self, pid):
                return dict(self.shared_projects).get(pid)

            def get_project_id_for_filename(self, filename):
                real = os.path.realpath(filename)
                for pid, root in self.shared_projects:
                    if real.startswith(os.path.realpath(root) + os.sep):
                        return pid
                return None

            def get_active_selection_anchor(self):
                doc = self.active_doc
                rel = os.path.relpath(doc.get_filename(), self.root_dir if doc is doc1 else dir2)
                return (rel, 0, 5, 1, 'alpha', doc)

            def mark_chat_read(self, project_id=None):
                self.calls.append(('mark_chat_read', project_id))

            def set_comment_resolved(self, tid, resolved, project_id=None):
                self.calls.append(('resolve', tid, resolved, project_id))
                for t in self.comment_threads:
                    if t['id'] == tid and t['_project_id'] == (project_id or self.project_id):
                        t['resolved'] = resolved
                return True

            def reply_comment(self, tid, text, project_id=None):
                self.calls.append(('reply', tid, text, project_id))
                return True

            def create_comment(self, rel, a, b, text, line=None, project_id=None):
                self.calls.append(('create', rel, a, b, text, line, project_id))
                return True

            def recall_chat_message(self, mid, project_id=None):
                self.calls.append(('recall', mid, project_id))

            def send_chat_message(self, text, ref=None, mentions=None, project_id=None):
                self.calls.append(('chat', text, ref, project_id))
                return True

        session = FakeSession()
        session.active_doc = doc1
        ws = SimpleNamespace(
            _collab_session=session,
            active_document=doc1,
            open_documents=[doc1, doc2],
            open_document_by_filename=mock.Mock(side_effect=lambda p: doc1 if p == path1 else (doc2 if p == path2 else None)),
            get_active_document=lambda: ws.active_document,
            open_collab_sidebar=mock.Mock(),
            open_collab_discuss_window=mock.Mock(),
            main_window=None,
            settings=None)
        return ws, session, dir1, dir2, path1, path2, doc1, doc2

    def test_comments_multi_project_filter_routing_and_jump(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView

        with tempfile.TemporaryDirectory() as tmp:
            ws, session, dir1, dir2, path1, path2, doc1, doc2 = self._make_env(tmp)
            view = CollabCommentsView(ws)
            view.set_session(session)
            win = Gtk.Window()
            win.set_default_size(420, 640)
            win.set_child(view)
            win.present()
            try:
                view.refresh()
                _pump()
                # 默认 all：两个项目同 id 的 t1 同时在列表里（键互不冲突）
                self.assertTrue(view.project_dropdown.get_visible())
                self.assertEqual(view.get_project_filter(), 'all')
                self.assertEqual(set(view._cards), {('p1', 't1'), ('p2', 't1')})
                self.assertIn('proj-beta', view._cards[('p2', 't1')]._loc_label.get_label())

                # 只过滤 p2：仅显示 p2 的卡片，且不显示前缀
                view.set_project_filter('p2')
                _pump()
                self.assertEqual(view.get_project_filter(), 'p2')
                self.assertEqual(set(view._cards), {('p2', 't1')})
                self.assertEqual(view._cards[('p2', 't1')]._loc_label.get_label(), 'main.tex:1')

                # 选中 p2 的 t1 构建 prompt：传给对话框的是 p2 的 thread，而非主项目同名 id
                captured = {}

                class FakeDialog:
                    def __init__(self, parent, sess, selected):
                        captured['threads'] = selected

                    def connect(self, *_a):
                        pass

                    def present(self, *_a):
                        pass

                view._selected_ids = {('p2', 't1')}
                with mock.patch(
                        'setzer.collab.comment_prompt_dialog.CommentPromptDialog', FakeDialog):
                    view.open_prompt_dialog()
                self.assertEqual(len(captured['threads']), 1)
                self.assertEqual(captured['threads'][0]['_project_id'], 'p2')
                self.assertEqual(captured['threads'][0]['messages'][0]['text'], 'two')

                # resolve / reply 路由到 p2（调用 session 时带上 project_id）
                card = view._cards[('p2', 't1')]
                view._resolve_thread(('p2', 't1'), True, project_id='p2')
                self.assertIn(('resolve', 't1', True, 'p2'), session.calls)
                self.assertIsNotNone(card)

                # 跳转：显式 project_id='p2' 时即使 p1 也有 main.tex 也只打开 p2 的
                ws.open_document_by_filename.reset_mock()
                view.open_project_location('main.tex', line_1=1, project_id='p2')
                opened = [c.args[0] for c in ws.open_document_by_filename.call_args_list]
                self.assertIn(path2, opened)
                self.assertNotIn(path1, opened)

                # 显式指定 p2 但文件只在 p1 存在时不回退去打开 p1 的文件
                ws.open_document_by_filename.reset_mock()
                view.open_project_location('only-in-p1.tex', line_1=1, project_id='p2')
                self.assertEqual(ws.open_document_by_filename.call_args_list, [])

                # focus_comment 带 project_id 时跨过滤定位到 p2 的同名 t1
                view.set_project_filter('p1')
                view.focus_comment('t1', project_id='p2')
                _pump()
                self.assertEqual(view.get_project_filter(), 'all')
                self.assertIn(('p2', 't1'), view._cards)

                # 选区新建评论：anchor 文档在 p2 目录下 → create_comment 带 project_id='p2'
                session.active_doc = doc2
                view.start_comment_composer()
                buf = view.composer_view.get_buffer()
                buf.set_text('p2 comment', -1)
                view._on_composer_post()
                creates = [c for c in session.calls if c[0] == 'create']
                self.assertEqual(creates[-1][1], 'main.tex')
                self.assertEqual(creates[-1][-1], 'p2')
            finally:
                win.close()

    def test_chat_multi_project_follow_filter_and_send_target(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        with tempfile.TemporaryDirectory() as tmp:
            ws, session, _d1, _d2, _p1, _p2, doc1, doc2 = self._make_env(tmp)
            # 活动文档在 p2 → Chat 首次刷新自动跟随到 p2
            ws.active_document = doc2
            view = CollabChatView(ws)
            view.set_session(session)
            win = Gtk.Window()
            win.set_default_size(420, 640)
            win.set_child(view)
            view.set_active(True)
            win.present()
            try:
                view.refresh()
                _pump()
                self.assertTrue(view.project_dropdown.get_visible())
                self.assertEqual(view.get_project_filter(), 'p2')
                self.assertEqual(set(view._chat_rows), {('p2', 'c1')})

                # 手动切到 p1 后，活动文档切回 p2 也不再强制跟随
                view.set_project_filter('p1')
                _pump()
                self.assertEqual(view.get_project_filter(), 'p1')
                self.assertEqual(set(view._chat_rows), {('p1', 'c1')})
                ws.active_document = doc2
                view.refresh()
                _pump()
                self.assertEqual(view.get_project_filter(), 'p1')

                # 发送消息投递到当前查看的 p1
                view.chat_entry.set_text('hello p1')
                view._send_chat()
                chats = [c for c in session.calls if c[0] == 'chat']
                self.assertEqual(chats[-1][1], 'hello p1')
                self.assertIsNone(chats[-1][2])  # 未开启 attach 不附 ref
                # 开启 attach：选区在 p2 而当前聊天在 p1 → 不附跨项目 ref
                session.active_doc = doc2
                view.attach_btn.set_active(True)
                view.chat_entry.set_text('no cross ref')
                view._send_chat()
                chats = [c for c in session.calls if c[0] == 'chat']
                self.assertIsNone(chats[-1][2])

                # 切到 p2 后 attach 才附 p2 相对路径 ref
                view.set_project_filter('p2')
                view.chat_entry.set_text('with p2 ref')
                view._send_chat()
                chats = [c for c in session.calls if c[0] == 'chat']
                self.assertEqual(chats[-1][2], {'file': 'main.tex', 'line': 1})
                self.assertEqual(chats[-1][3], 'p2')

                # 传 None 恢复跟随活动文档（当前活动文档在 dir1 → p1）
                session.active_doc = doc1
                ws.active_document = doc1
                view.set_project_filter(None)
                _pump()
                self.assertEqual(view.get_project_filter(), 'p1')
            finally:
                win.close()

    def test_single_project_hides_both_project_dropdowns(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        with tempfile.TemporaryDirectory() as tmp:
            ws, session, dir1, _dir2, _p1, _p2, doc1, _doc2 = self._make_env(tmp)
            session.shared_projects = [('p1', dir1)]
            for t in session.comment_threads:
                t['_project_id'] = 'p1'
            cv = CollabCommentsView(ws)
            cv.set_session(session)
            cv.refresh()
            chat = CollabChatView(ws)
            chat.set_session(session)
            chat.refresh()
            self.assertFalse(cv.project_dropdown.get_visible())
            self.assertFalse(chat.project_dropdown.get_visible())
            self.assertEqual(set(cv._cards), {('p1', 't1')})

    def test_prompt_dialog_scopes_presets_and_routes_writes_to_selected_project(self):
        import tempfile
        from setzer.collab.comment_prompt_dialog import CommentPromptDialog
        from setzer.collab.comment_prompts import render_comment_prompt

        with tempfile.TemporaryDirectory() as tmp:
            ws, session, dir1, dir2, path1, path2, doc1, doc2 = self._make_env(tmp)
            session.create_prompt_preset = mock.Mock(return_value=True)
            session.update_prompt_preset = mock.Mock(return_value=True)
            session.delete_prompt_preset = mock.Mock(return_value=True)
            p2_thread = session.comment_threads[1]

            win = Gtk.Window()
            dlg = CommentPromptDialog(win, session, [p2_thread])
            try:
                self.assertTrue(dlg.preset_project_row.get_visible())
                # 单项目线程初始选中其所属项目 p2
                self.assertEqual(dlg._preset_project_id, 'p2')
                self.assertEqual([p['template'] for p in dlg._presets], ['fix {{project}}'])
                self.assertEqual(dlg._presets[0]['_project_id'], 'p2')

                # 单个附加项目线程的 {{project}} 用该项目显示名而非主项目 id
                dlg.template_view.get_buffer().set_text(
                    'Project: {{project}}\n{{comments}}', -1)
                rendered = dlg._render_prompt()
                self.assertIn('Project: p2 (proj-beta)', rendered)
                # 跨项目多线程渲染时路径带项目标签消歧
                both = render_comment_prompt(
                    '{{files}}', 'p1', [session.comment_threads[0], p2_thread],
                    project_labels={'p1': 'proj-alpha', 'p2': 'proj-beta'})
                self.assertIn('proj-alpha', both)
                self.assertIn('proj-beta', both)

                # 发到 Chat（@agent）时路由到当前预设目标项目 p2
                dlg.template_view.get_buffer().set_text('fix {{comments}}', -1)
                dlg._on_chat_clicked()
                chat_calls = [c for c in session.calls if c[0] == 'chat']
                self.assertTrue(chat_calls)
                self.assertEqual(chat_calls[-1][3], 'p2')

                # 切换到 p1 预设项目后，新增预设落到 p1
                dlg._closed = False
                ids = list(dlg._preset_project_ids)
                idx_p1 = ids.index('p1')
                dlg.preset_project_row.set_selected(idx_p1)
                _pump(60)
                self.assertEqual(dlg._preset_project_id, 'p1')
                self.assertEqual([p['_project_id'] for p in dlg._presets], ['p1'])

                # 新建预设：清空当前选中，输入名字并保存
                dlg.preset_row.set_selected(0)
                _pump(30)
                dlg.name_row.set_text('My p1 preset')
                dlg.template_view.get_buffer().set_text('Do X on {{files}}', -1)
                dlg._on_save_preset()
                session.create_prompt_preset.assert_called_once()
                args, kwargs = session.create_prompt_preset.call_args
                self.assertEqual(args[0], 'My p1 preset')
                self.assertEqual(kwargs.get('project_id'), 'p1')
            finally:
                try:
                    dlg._closed = True
                    dlg.close()
                except Exception:
                    pass
                win.close()
                _pump()

    def test_comments_selection_pruned_by_filter_and_missing_root_jump_safe(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView

        with tempfile.TemporaryDirectory() as tmp:
            ws, session, dir1, dir2, path1, path2, doc1, doc2 = self._make_env(tmp)
            view = CollabCommentsView(ws)
            view.set_session(session)
            try:
                view.refresh()
                view._on_thread_selected(('p1', 't1'), True)
                view._on_thread_selected(('p2', 't1'), True)
                self.assertEqual(set(view._selected_ids), {('p1', 't1'), ('p2', 't1')})

                # 切到只看 p2：隐藏的 p1 选中项被裁剪
                view.set_project_filter('p2')
                self.assertEqual(set(view._selected_ids), {('p2', 't1')})

                # 目标项目根目录不存在时不抛 IndexError、不打开文件
                ws.open_document_by_filename.reset_mock()
                view.open_project_location('main.tex', project_id='gone-project')
                ws.open_document_by_filename.assert_not_called()
            finally:
                view.set_session(None)

    def test_session_switch_resets_manual_filter_and_chat_passes_explicit_primary_pid(self):
        import tempfile
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

        with tempfile.TemporaryDirectory() as tmp:
            ws, session, dir1, dir2, path1, path2, doc1, doc2 = self._make_env(tmp)
            view = CollabChatView(ws)
            view.set_session(session)
            view.set_active(True)
            win = Gtk.Window()
            win.set_child(view)
            win.present()
            try:
                view.refresh()
                # 手动选到 p2
                view.set_project_filter('p2')
                self.assertEqual(view.get_project_filter(), 'p2')

                # 选中主项目时 mark_chat_read 传显式 'p1' 而非 None（None 会清全部项目未读）
                session.calls.clear()
                view.set_project_filter('p1')
                view.refresh()
                mr = [c for c in session.calls if c[0] == 'mark_chat_read']
                self.assertTrue(mr)
                self.assertTrue(all(c[1] == 'p1' for c in mr), mr)

                # 手动选回 p2 后切换到新会话实例 → 恢复跟随活动文档（活动文档在 p1）
                view.set_project_filter('p2')
                self.assertEqual(view.get_project_filter(), 'p2')
                new_session = type(session)()
                ws._collab_session = new_session
                view.set_session(new_session)
                self.assertEqual(view.get_project_filter(), 'p1')
            finally:
                win.set_child(None)
                win.close()
                _pump()

    def test_call_with_project_id_signature_check_never_double_executes(self):
        from setzer.workspace.sidebar.collab_page.panel_helpers import call_with_project_id

        # 旧式无 project_id 参数函数只执行一次、不带 project_id
        seen = []
        self.assertTrue(call_with_project_id(lambda x: seen.append(x) or True, 'a', project_id='p2'))
        self.assertEqual(seen, ['a'])

        # 内部抛含 project_id 字样的 TypeError 时不重试
        def broken(project_id=None):
            seen.append('called')
            raise TypeError('project_id bad')
        with self.assertRaises(TypeError):
            call_with_project_id(broken, project_id='p2')
        self.assertEqual(seen.count('called'), 1)


if __name__ == '__main__':
    unittest.main()
