#!/usr/bin/env python3
# coding: utf-8
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''多共享项目下 Comments / Chat / Prompt 预设 / Web AI 批注同步的会话层回归测试。

覆盖：
- ``discuss_merge`` 纯函数的分桶、聚合、未读基线与预设去重；
- ``CollabSession`` 主项目与附加共享项目 discuss 快照合并、按项目路由读写 API、
  未读与 toast 隔离、选区锚点定位所属项目、评论高亮按 ``(project_id, path)`` 区分；
- ``AiAnnotationSync`` 按 ``channel`` 隔离 sidecar 通道、发布范围与 Send All 范围。

路径与项目名均为合成值（AGENTS.md「测试夹具一律用合成值」）。
'''

import builtins
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from setzer.collab import (
    agent_mirror, ai_sync, discuss_merge, session as session_mod)


def _pump_glib(seconds=0.05):
    from gi.repository import GLib
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        time.sleep(0.005)


class FakeBridge(object):

    def __init__(self):
        self.sent = []
        self.running = True

    def is_running(self):
        return self.running

    def send(self, payload):
        self.sent.append(payload)
        return True


def _thread(tid, path='main.tex', author='Alice', resolved=False,
            frm=0, to=5, line=1, msgs=None):
    return {
        'id': tid, 'path': path, 'from': frm, 'to': to, 'line': line,
        'quote': 'alpha', 'author': author, 'resolved': resolved,
        'createdAt': 1000,
        'messages': msgs if msgs is not None else [
            {'id': tid + '-m1', 'author': author, 'text': 'body ' + tid, 'ts': 1000},
        ],
    }


def _chat(mid, text='hi', author='Alice', ts=1000, mentions=None):
    return {
        'id': mid, 'author': author, 'text': text, 'ts': ts,
        'mentions': mentions or [],
    }


def _doc(path, text='alpha beta\ngamma\n'):
    buf = Gtk.TextBuffer()
    buf.set_text(text, -1)
    model = SimpleNamespace(
        annotations=[],
        _listeners=[],
        connect=lambda *a: None,
        disconnect=lambda *a: None,
        get_all=lambda: list(model.annotations),
        add_at_range=lambda frm, to, comment='', preset=None, collab_key=None: None,
    )
    return SimpleNamespace(
        _filename=path,
        source_buffer=buf,
        ai_annotations=model,
        get_filename=lambda p=path: p,
        get_all_text=lambda: buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False),
        get_dirname=lambda p=os.path.dirname(path): p,
        _is_shutdown=False,
        _loading_from_disk=False,
    )


class _SessionFixture(unittest.TestCase):
    '''构造真实的 CollabSession 实例（不启动网络与 sidecar）。'''

    def setUp(self):
        self._had_gettext = hasattr(builtins, '_')
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text
        self._tmp = tempfile.TemporaryDirectory(prefix='ns-mp-discuss-')
        self.addCleanup(self._tmp.cleanup)
        base = self._tmp.name
        self.dir1 = os.path.join(base, 'proj-alpha')
        self.dir2 = os.path.join(base, 'proj-beta')
        os.makedirs(self.dir1)
        os.makedirs(self.dir2)
        self.path1 = os.path.join(self.dir1, 'main.tex')
        self.path2 = os.path.join(self.dir2, 'main.tex')
        for p in (self.path1, self.path2):
            with open(p, 'w', encoding='utf-8') as fh:
                fh.write('alpha beta\ngamma\n')
        self.doc1 = _doc(self.path1)
        self.doc2 = _doc(self.path2)

        ws = SimpleNamespace(
            open_documents=[self.doc1, self.doc2],
            get_active_document=lambda: self._active_doc,
            open_document_by_filename=lambda p: (
                self.doc1 if os.path.realpath(p) == os.path.realpath(self.path1)
                else self.doc2 if os.path.realpath(p) == os.path.realpath(self.path2)
                else None),
            get_document_by_filename=lambda p: (
                self.doc1 if os.path.realpath(p) == os.path.realpath(self.path1)
                else self.doc2 if os.path.realpath(p) == os.path.realpath(self.path2)
                else None),
            open_collab_discuss_window=lambda *a, **kw: None,
            is_collab_sidebar_tab_visible=lambda tab: False,
            is_collab_discuss_window_open=lambda: False,
            get_annotation_sender=lambda: None,
        )
        self.ws = ws
        self._active_doc = self.doc1

        s = object.__new__(session_mod.CollabSession)
        s.project_id = 'p1'
        s.root_dir = self.dir1
        s.shared_projects = [('p1', self.dir1), ('p2', self.dir2)]
        s.base_url = 'http://127.0.0.1:59999'
        s.share_url = s.base_url + '/?project=p1'
        s.user_name = 'Me'
        s.state = 'active'
        s._stopping = False
        s.workspace = ws
        s.settings = SimpleNamespace(get_value=lambda section, key: (
            True if key == 'ai_fix_enabled' else
            [self.dir1, self.dir2] if key == 'ai_fix_annotation_trusted_dirs' else None))
        s.bridge = FakeBridge()
        s._extra_channels = {}
        s.bindings = {}
        s.comment_threads = []
        s.chat_messages = []
        s.comment_prompt_presets = []
        s.open_comment_count = 0
        s.unread_chat_count = 0
        s.unread_mention_count = 0
        s._chat_initial_loaded = False
        s._chat_read_marker = None
        s._discuss_states = {}
        s._highlight_buffers = {}
        s._agent_chat_target = None
        s._listeners = []
        s._primary_peers = []
        s._primary_presence_active = False
        s.peers = []
        s.peers_stale = False
        s._stale_peers = []
        s._filename_watchers = {}
        s._ai_sync = ai_sync.AiAnnotationSync(s)
        self.session = s

        ch2 = session_mod._ProjectChannel('p2', self.dir2)
        ch2.bridge = FakeBridge()
        ch2.synced = True
        s._extra_channels['p2'] = ch2
        self.ch2 = ch2

        self.toasts = []
        toast_patch = mock.patch.object(
            session_mod.toast, 'show',
            side_effect=lambda msg, **kw: self.toasts.append((msg, kw)))
        toast_patch.start()
        self.addCleanup(toast_patch.stop)
        session_mod.toast.reset()

        # Passing a message to an agent would download a helper in a background
        # thread. Python crashes now and then if it exits while that runs.
        tw_patch = mock.patch.object(
            agent_mirror, '_ensure_tw_for_root', return_value=True)
        tw_patch.start()
        self.addCleanup(tw_patch.stop)


class DiscussMergePureTest(unittest.TestCase):

    def test_apply_snapshot_presync_does_not_set_baseline(self):
        st = discuss_merge.ProjectDiscussState('p2', '/home/user/proj-beta')
        raw_thread = _thread('t1')
        raw_chat = _chat('c1', ts=100)
        discuss_merge.apply_snapshot(
            st, {'comments': [raw_thread], 'chat': [raw_chat]}, synced=False, my_name='Me')
        self.assertFalse(st.initial_loaded)
        self.assertIsNone(st.read_marker)
        self.assertEqual(st.unread_chat, 0)
        # 原字典不被原地改写
        self.assertNotIn('_project_id', raw_thread)
        self.assertNotIn('_project_id', raw_chat)
        self.assertEqual(st.comments[0]['_project_id'], 'p2')

        discuss_merge.apply_snapshot(
            st, {'comments': [raw_thread], 'chat': [raw_chat]}, synced=True, my_name='Me')
        self.assertTrue(st.initial_loaded)
        self.assertEqual(st.read_marker, ('c1', 100))
        self.assertEqual(st.unread_chat, 0)

    def test_compute_unread_marker_and_mentions(self):
        chat = [
            _chat('c1', ts=10, author='Me'),
            _chat('c2', ts=20, author='Alice', mentions=['Me']),
            _chat('c3', ts=30, author='Me'),
            _chat('c4', ts=40, author='Bob', mentions=['all']),
        ]
        self.assertEqual(discuss_merge.compute_unread(chat, ('c1', 10), 'me'), (2, 2))
        # marker id 已不在列表（被清理）时退回按 ts 比较
        self.assertEqual(discuss_merge.compute_unread(chat, ('gone', 20), 'Me'), (1, 1))

    def test_merge_chat_order_and_cap(self):
        st1 = discuss_merge.ProjectDiscussState('p1')
        st2 = discuss_merge.ProjectDiscussState('p2')
        # 仅一个桶有消息时保持该项目原始顺序（同毫秒不重排）
        st1.chat = [_chat('b', ts=5), _chat('a', ts=5)]
        discuss_merge.tag_project_id(st1.chat[0], 'p1')
        st1.chat = [discuss_merge.tag_project_id(m, 'p1') for m in st1.chat]
        self.assertEqual([m['id'] for m in discuss_merge.merge_chat([st1, st2])], ['b', 'a'])

        st2.chat = [discuss_merge.tag_project_id(_chat('p2c', ts=6), 'p2')]
        merged = discuss_merge.merge_chat([st1, st2])
        self.assertEqual([m['id'] for m in merged], ['b', 'a', 'p2c'])
        # 同 id 跨项目不混淆
        self.assertEqual(discuss_merge.message_key(merged[0]),
                         discuss_merge.message_key(merged[0]))
        st1.chat = [discuss_merge.tag_project_id(_chat('same', ts=1), 'p1')]
        st2.chat = [discuss_merge.tag_project_id(_chat('same', ts=2), 'p2')]
        merged2 = discuss_merge.merge_chat([st1, st2])
        self.assertEqual(len({discuss_merge.message_key(m) for m in merged2}), 2)

        # 聚合上限 2000
        st1.chat = [discuss_merge.tag_project_id(_chat('x%d' % i, ts=i), 'p1')
                    for i in range(1500)]
        st2.chat = [discuss_merge.tag_project_id(_chat('y%d' % i, ts=i + 0.5), 'p2')
                    for i in range(1500)]
        merged_cap = discuss_merge.merge_chat([st1, st2])
        self.assertEqual(len(merged_cap), discuss_merge.MAX_CHAT_PER_PROJECT)

    def test_merge_presets_dedup_and_counts(self):
        st1 = discuss_merge.ProjectDiscussState('p1')
        st2 = discuss_merge.ProjectDiscussState('p2')
        st1.presets = [discuss_merge.tag_project_id({'id': 'pr1', 'name': 'A'}, 'p1')]
        st2.presets = [
            discuss_merge.tag_project_id({'id': 'pr1', 'name': 'B'}, 'p2'),
            discuss_merge.tag_project_id({'id': 'pr1', 'name': 'B-dup'}, 'p2'),
        ]
        st1.comments = [_thread('t1'), _thread('t2', resolved=True)]
        st2.comments = [_thread('t1')]
        presets = discuss_merge.merge_presets([st1, st2])
        self.assertEqual([p['name'] for p in presets], ['A', 'B'])
        self.assertEqual(discuss_merge.open_comment_count([st1, st2]), 2)


class MultiProjectDiscussSessionTest(_SessionFixture):

    def _snapshot(self, channel, comments=(), chat=(), presets=None, synced=None):
        msg = {'comments': list(comments), 'chat': list(chat)}
        if presets is not None:
            msg['promptPresets'] = list(presets)
        if channel is None:
            self.session.state = 'active' if (synced is None or synced) else 'connecting'
            return session_mod._handle_discuss_snapshot(self.session, None, msg)
        self.ch2.synced = synced if synced is not None else True
        return self.session._handle_extra_bridge_message(self.ch2, dict(msg, type='discuss'))

    def test_extra_discuss_snapshot_merges_and_tags_project_id(self):
        self._snapshot(None, comments=[_thread('same', path='main.tex')],
                       chat=[_chat('same', text='p1 msg', ts=10)], presets=[{'id': 'pr', 'name': 'P1'}])
        raw_t = _thread('same', path='other.tex')
        raw_c = _chat('same', text='p2 msg', ts=20)
        self._snapshot(self.ch2, comments=[raw_t], chat=[raw_c], presets=[{'id': 'pr', 'name': 'P2'}])

        self.assertNotIn('_project_id', raw_t)
        self.assertEqual(len(self.session.comment_threads), 2)
        pids = {t['_project_id'] for t in self.session.comment_threads}
        self.assertEqual(pids, {'p1', 'p2'})
        self.assertEqual(len(self.session.chat_messages), 2)
        self.assertEqual([m['_project_id'] for m in self.session.chat_messages], ['p1', 'p2'])
        self.assertEqual([p['_project_id'] for p in self.session.comment_prompt_presets], ['p1', 'p2'])
        self.assertEqual(self.session.open_comment_count, 2)

    def test_presync_extra_snapshot_does_not_mark_loaded_or_unread(self):
        self._snapshot(None, chat=[_chat('c0', ts=10)])
        self._snapshot(self.ch2, chat=[_chat('x1', text='early', ts=11)], synced=False)
        st2 = self.session._discuss_states['p2']
        self.assertFalse(st2.initial_loaded)
        self.assertEqual(st2.unread_chat, 0)
        self.assertEqual(self.session.unread_chat_count, 0)

        # sidecar 同步完成后到达的首份快照建立已读基线，也不计未读
        self._snapshot(self.ch2, chat=[_chat('x1', text='early', ts=11), _chat('x2', ts=12)], synced=True)
        self.assertTrue(st2.initial_loaded)
        self.assertEqual(self.session.unread_chat_count, 0)

        # 后续新消息才计入未读，且按项目独立
        self._snapshot(self.ch2, chat=[
            _chat('x1', ts=11), _chat('x2', ts=12),
            _chat('x3', text='ping @Me', ts=13, author='Bob', mentions=['Me']),
        ])
        self.assertEqual(st2.unread_chat, 1)
        self.assertEqual(st2.unread_mention, 1)
        self.assertEqual(self.session.unread_chat_count, 1)
        self.assertEqual(self.session.unread_mention_count, 1)

    def test_mark_chat_read_scoped_per_project_and_unknown_project_safe(self):
        self._snapshot(None, chat=[_chat('c0', ts=10)])
        self._snapshot(self.ch2, chat=[_chat('x1', ts=11)])
        # 制造两个项目的未读
        self._snapshot(None, chat=[_chat('c0', ts=10), _chat('c1', ts=12, author='Alice')])
        self._snapshot(self.ch2, chat=[_chat('x1', ts=11), _chat('x2', ts=13, author='Bob', mentions=['Me'])])
        self.assertEqual(self.session.unread_chat_count, 2)
        self.assertEqual(self.session.unread_mention_count, 1)

        # 指定不存在的 pid：不能把已有项目的未读清掉
        self.session.mark_chat_read(project_id='no-such')
        self.assertEqual(self.session.unread_chat_count, 2)

        # 只标记 p2 已读 → p1 未读保留
        self.session.mark_chat_read(project_id='p2')
        self.assertEqual(self.session.unread_chat_count, 1)
        self.assertEqual(self.session.unread_mention_count, 0)
        self.assertEqual(self.session._discuss_states['p2'].unread_chat, 0)
        self.assertEqual(self.session._discuss_states['p1'].unread_chat, 1)

        # 不传 project_id：全部标记已读
        self.session.mark_chat_read()
        self.assertEqual(self.session.unread_chat_count, 0)
        self.assertEqual(self.session._discuss_states['p1'].unread_chat, 0)

    def test_toast_scoped_by_project_and_suppressed_when_viewing_that_project(self):
        self._snapshot(None, chat=[_chat('c0', ts=10)])
        self._snapshot(self.ch2, chat=[_chat('x0', ts=10)])
        self.toasts.clear()

        # 主项目正在展示全部会话：主项目新消息不弹 toast
        view = SimpleNamespace(get_project_filter=lambda: 'p1')
        self.ws.is_collab_sidebar_tab_visible = lambda tab: tab == 'chat'
        self.session.workspace.is_collab_sidebar_tab_visible = self.ws.is_collab_sidebar_tab_visible
        # _sidebar_discuss_view 读取 workspace 侧栏页视图，直接 mock 该查找更稳
        with mock.patch('setzer.collab.session._sidebar_discuss_view', return_value=view):
            self._snapshot(None, chat=[_chat('c0', ts=10), _chat('c1', text='from p1', ts=11, author='Alice')])
            self.assertEqual([t for t in self.toasts if 'from p1' in t[0]], [])

            # p2 不在当前查看的项目 → 弹带项目前缀的 toast，按钮回调携带 project_id='p2'
            opened = []
            self.session.workspace.open_collab_discuss_window = lambda tab, **kw: opened.append((tab, kw))
            self._snapshot(self.ch2, chat=[_chat('x0', ts=10), _chat('x1', text='from p2', ts=12, author='Bob')])
            p2_msgs = [(m, kw) for m, kw in self.toasts if 'from p2' in m]
            self.assertTrue(p2_msgs)
            msg_text, toast_kw = p2_msgs[0]
            self.assertTrue(msg_text.startswith('[proj-beta] '), msg_text)
            toast_kw['on_button_clicked']()
            self.assertEqual(opened, [('chat', {'project_id': 'p2'})])

    def test_toast_throttle_keys_are_scoped_per_project(self):
        self._snapshot(None, chat=[_chat('c0', ts=10)])
        self._snapshot(self.ch2, chat=[_chat('x0', ts=10)])
        self.toasts.clear()
        self._snapshot(None, chat=[_chat('c0', ts=10), _chat('c1', text='p1 msg', ts=11, author='Alice')])
        self._snapshot(self.ch2, chat=[_chat('x0', ts=10), _chat('x1', text='p2 msg', ts=12, author='Bob')])
        keys = [kw['key'] for _m, kw in self.toasts if 'msg' in _m]
        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 2, f'toast throttle keys must differ per project: {keys}')

    def test_post_discuss_routes_to_target_project_and_requests_bridge_discuss(self):
        sent_http = []
        with mock.patch.object(session_mod, 'api_request',
                               side_effect=lambda base, pid, method, path, **kw: (
                                   sent_http.append((pid, method, path, kw.get('body'))) or {})):
            self.assertTrue(self.session.reply_comment('t9', 'reply', project_id='p2'))
            # 工作线程异步执行
            deadline = time.monotonic() + 3
            while not sent_http and time.monotonic() < deadline:
                _pump_glib(0.02)
            _pump_glib(0.05)
        self.assertEqual(sent_http, [('p2', 'POST', '/api/comments',
                                     {'op': 'reply', 'id': 't9', 'text': 'reply'})])
        self.assertIn({'cmd': 'request_discuss'}, self.ch2.bridge.sent)
        # 主项目 bridge 不应收到 p2 写操作的 request_discuss
        self.assertNotIn({'cmd': 'request_discuss'}, self.session.bridge.sent)

        # 未知 project_id 直接拒绝并提示
        self.toasts.clear()
        self.assertFalse(self.session.send_chat_message('x', project_id='unknown'))
        self.assertTrue(self.toasts)

    def test_write_apis_pass_expected_project_id(self):
        posts = []
        self.session._post_discuss = lambda path, body, ctx, on_success=None, on_error=None, project_id=None: (
            posts.append((path, body, project_id)) or True)
        self.session.reply_comment('t1', 'ok', project_id='p2')
        self.session.set_comment_resolved('t1', True, project_id='p2')
        self.session.edit_comment_message('t1', 'm1', 'edit', project_id='p2')
        self.session.delete_comment_message('t1', 'm1', project_id='p2')
        self.session.send_chat_message('hi', ref={'file': 'main.tex', 'line': 1},
                                       mentions=['Bob'], project_id='p2')
        self.session.recall_chat_message('c5', project_id='p2')
        self.session.create_prompt_preset('N', 'T', project_id='p2')
        self.session.update_prompt_preset('pr1', template='T2', project_id='p2')
        self.session.delete_prompt_preset('pr1', project_id='p2')
        self.assertTrue(posts)
        self.assertTrue(all(p[2] == 'p2' for p in posts), posts)

    def test_active_selection_anchor_returns_project_id_and_utf16_offsets(self):
        text = 'alpha 🌍 gamma\nline2\n'
        self.doc2.source_buffer.set_text(text, -1)
        # '🌍' 是 1 个码点、2 个 UTF-16 码元：选中 'gamma' 码点 8..13
        start = text.index('gamma')
        buf = self.doc2.source_buffer
        buf.select_range(buf.get_iter_at_offset(start), buf.get_iter_at_offset(start + 5))
        self._active_doc = self.doc2

        anchor = self.session.get_active_selection_anchor()
        self.assertIsNotNone(anchor)
        rel, a, b, line_1, quote, doc, pid = anchor
        self.assertEqual((rel, a, b, line_1, quote, doc, pid),
                         ('main.tex', start, start + 5, 1, 'gamma', self.doc2, 'p2'))
        self.assertIsNone(self.session.get_project_id_for_filename('/home/user/other/main.tex'))
        self.assertEqual(self.session.get_project_id_for_filename(self.path2), 'p2')

        # create_comment 按 p2 文档文本换算 UTF-16 偏移，并把请求发往 p2
        posts = []
        self.session._post_discuss = lambda path, body, ctx, on_success=None, on_error=None, project_id=None: (
            posts.append((body, project_id)) or True)
        self.assertTrue(self.session.create_comment(rel, a, b, 'on emoji', project_id=pid))
        body, target_pid = posts[-1]
        self.assertEqual(target_pid, 'p2')
        self.assertEqual(body['from'], 9)  # alpha(5)+空格(1)+🌍(2 UTF-16)+空格(1) = 9
        self.assertEqual(body['to'], 14)

        # 主项目同名路径的选区应返回主项目 pid
        self._active_doc = self.doc1
        anchor1 = self.session.get_active_selection_anchor()
        self.assertEqual(anchor1[6], 'p1')

    def test_comments_changed_extra_bridge_requests_discuss(self):
        self.session._handle_extra_bridge_message(
            self.ch2, {'type': 'comments_changed'})
        self.assertIn({'cmd': 'request_discuss'}, self.ch2.bridge.sent)

    def test_agent_mention_relay_scoped_to_matching_project(self):
        from setzer.collab import agent_mirror
        sent = []
        fake_agent_sess = SimpleNamespace(
            send=lambda prompt, root: sent.append((prompt, root)) or (True, ''),
            is_alive=lambda: True,
            tool_switch_conflict=lambda: None,
        )
        self.session.state = 'active'
        agent_mirror.set_agent_chat_target(self.session, fake_agent_sess, self.dir2)
        # 首份快照只建基线不转发；后续新消息才转发
        self._snapshot(self.ch2, chat=[_chat('x0', text='old @agent backlog', ts=15, mentions=['agent'])])
        self.assertEqual(sent, [])
        self._snapshot(self.ch2, chat=[
            _chat('x0', text='old @agent backlog', ts=15, mentions=['agent']),
            _chat('x1', text='@agent p2 ping', ts=20, mentions=['agent']),
        ])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], self.ch2.root_dir)
        self.assertIn('p2 ping', sent[0][0])

        # 主项目先建基线，再来新消息：cwd 在 p2 的 Agent 不响应主项目 @agent
        self._snapshot(None, chat=[_chat('c0', ts=10)])
        self._snapshot(None, chat=[_chat('c0', ts=10), _chat('c1', text='@agent p1 ping', ts=30, mentions=['agent'])])
        self.assertEqual(len(sent), 1)

    def test_comment_highlights_separate_projects_with_same_rel(self):
        session = self.session
        session._comment_tag_rgba = lambda: None
        session.bindings['main.tex'] = SimpleNamespace(
            attached=True, document=self.doc1)
        self.ch2.bindings['main.tex'] = SimpleNamespace(
            attached=True, document=self.doc2)
        # p1 的 main.tex 有 0..5 评论；p2 的 main.tex 没有
        self._snapshot(None, comments=[_thread('t1', path='main.tex', frm=0, to=5)])
        self._snapshot(self.ch2, comments=[])

        buf1 = self.doc1.source_buffer
        buf2 = self.doc2.source_buffer
        self.assertEqual(len(session._highlight_buffers), 2)
        e1 = session._highlight_buffers[id(buf1)]
        e2 = session._highlight_buffers[id(buf2)]
        self.assertEqual(e1[2], [(0, 5)])
        self.assertEqual(e2[2], [])
        tags1 = buf1.get_iter_at_offset(2).get_tags()
        tags2 = buf2.get_iter_at_offset(2).get_tags()
        self.assertIn(e1[1], tags1)
        self.assertNotIn(e1[1], tags2)

        # p2 也加上同区间评论，各自独立维护
        self._snapshot(self.ch2, comments=[_thread('t1', path='main.tex', frm=2, to=8)])
        self.assertEqual(e1[2], [(0, 5)])
        self.assertEqual(e2[2], [(2, 8)])


class MultiProjectAiSyncTest(_SessionFixture):

    def _make_model(self, anns):
        listeners = []

        class Model:
            def __init__(self):
                self.items = list(anns)
                self.removed = []

            def connect(self, sig, cb):
                listeners.append(cb)
                return 1

            def disconnect(self, sig, cb):
                if cb in listeners:
                    listeners.remove(cb)

            def get_all(self):
                return list(self.items)

            def get_iters(self, a):
                return a['iters']

            def get_number(self, a):
                return a.get('number', 1)

            def get_text(self, a):
                return a.get('quote', '')

            def remove(self, aid):
                self.removed.append(aid)
                self.items = [x for x in self.items if x.get('id') != aid]

            def add_at_range(self, frm, to, comment='', preset=None, collab_key=None):
                a = {'id': len(self.items) + 1, 'collab_key': collab_key or ('k%d' % frm),
                     'comment': comment, 'preset': preset, 'iters': (None, None)}
                return a

        return Model()

    def test_publish_documents_partitioned_by_channel(self):
        class _It:
            def __init__(self, n):
                self.n = n
            def equal(self, other):
                return self.n == other.n
            def get_offset(self):
                return self.n

        def ann(key, label):
            return {'id': key, 'collab_key': key, 'number': 1, 'quote': label,
                    'comment': label, 'preset': None, 'sent': False,
                    'iters': (_It(0), _It(5))}

        m1 = self._make_model([ann('a1', 'in p1')])
        m2 = self._make_model([ann('b1', 'in p2')])
        self.doc1.ai_annotations = m1
        self.doc2.ai_annotations = m2
        # 再加一个不在任何共享项目内的未共享文档
        outside = _doc('/home/user/elsewhere/private.tex')
        outside.ai_annotations = self._make_model([ann('z1', 'outside')])

        s = self.session
        s._ai_sync._active = True
        s._ai_sync.flush_publish()
        primary_items = [m for m in s.bridge.sent if m.get('cmd') == 'publish_ai'][-1]['items']
        self.assertEqual([it['id'] for it in primary_items], ['a1'])
        self.assertEqual(primary_items[0]['path'], 'main.tex')

        sync2 = session_mod.AiAnnotationSync(s, self.ch2)
        sync2._active = True
        sync2.flush_publish()
        extra_items = [m for m in self.ch2.bridge.sent if m.get('cmd') == 'publish_ai'][-1]['items']
        self.assertEqual([it['id'] for it in extra_items], ['b1'])
        self.assertEqual(extra_items[0]['path'], 'main.tex')
        # 两边发布的消息互不串到对方 bridge
        self.assertFalse([m for m in s.bridge.sent
                          if m.get('cmd') == 'publish_ai' and any(i['id'] == 'b1' for i in m['items'])])
        self.assertFalse([m for m in self.ch2.bridge.sent
                          if m.get('cmd') == 'publish_ai' and any(i['id'] == 'a1' for i in m['items'])])

    def test_remote_snapshot_and_command_stay_in_owning_project(self):
        s = self.session
        s._ai_sync._active = True
        sync2 = session_mod.AiAnnotationSync(s, self.ch2)
        sync2._active = True

        # p1 的模型里没有批注；收到 p2 的快照不应往主项目 bridge 发结果
        # WebUI 在 p2 点 Send All：只发送 p2 文档的批注
        sent_entries = []

        class FakeSender:
            def send_annotations(self, entries, on_sent=None):
                sent_entries.extend(entries)
                if on_sent is not None:
                    on_sent()

        self.ws.get_annotation_sender = lambda: FakeSender()
        a2 = {'id': 1, 'collab_key': 'key-p2', 'comment': 'c2', 'sent': False, 'preset': None}

        class M2:
            def get_all(self):
                return [a2]
            def get_iters(self, a):
                class It:
                    def __init__(self, n): self.n = n
                    def get_offset(self): return self.n
                    def equal(self, o): return self.n == o.n
                return (It(0), It(5))
            def get_number(self, a): return 1
            def get_text(self, a): return 'alpha'
            def mark_sent(self, aid, val):
                for x in self.items_list():
                    if x['id'] == aid:
                        x['sent'] = val
            def items_list(self): return [a2]

        self.doc2.ai_annotations = M2()
        self.ws.get_annotation_entries = lambda: [(self.doc1, {'id': 9, 'sent': False}),
                                                  (self.doc2, a2)]
        sync2.on_command({'cid': 'cmd2', 'action': 'send_all', 'ids': []})
        self.assertEqual(sent_entries, [(self.doc2, a2)])
        results2 = [m for m in self.ch2.bridge.sent if m.get('cmd') == 'ai_result']
        self.assertEqual(len(results2), 1)
        self.assertEqual(results2[0]['cid'], 'cmd2')
        self.assertFalse([m for m in s.bridge.sent if m.get('cmd') == 'ai_result'])

        # extra channel 的 ai_command 经 _handle_extra_bridge_message 路由到 sync2
        self.ch2.ai_sync = sync2
        sync2.on_command = mock.Mock(wraps=sync2.on_command)
        self.session._handle_extra_bridge_message(
            self.ch2, {'type': 'ai_command', 'cid': 'cmd3', 'action': 'send', 'ids': ['key-p2']})
        self.assertEqual(sync2.on_command.call_count, 1)

    def test_extra_bridge_exit_cleans_ai_sync_and_discuss_bucket(self):
        sync2 = session_mod.AiAnnotationSync(self.session, self.ch2)
        self.ch2.ai_sync = sync2
        sync2._active = True
        sync2._seen_keys = {'k1'}
        s = self.session
        session_mod._handle_discuss_snapshot(
            s, self.ch2, {'comments': [_thread('pt', path='other.tex')],
                          'chat': [_chat('pc', ts=5)]})
        self.assertEqual(len(s.comment_threads), 1)
        self.assertEqual(len(s.chat_messages), 1)

        # 模拟 bridge 意外退出（不在 teardown 状态）
        s._unbind_document = mock.Mock()
        s._refresh_visible_peers = mock.Mock()
        s._handle_extra_bridge_exit(self.ch2, 1)
        self.assertFalse(sync2._active)
        self.assertIsNone(self.ch2.ai_sync)
        self.assertIsNone(self.ch2.bridge)
        self.assertNotIn('p2', s._discuss_states)
        self.assertEqual(s.comment_threads, [])
        self.assertEqual(s.chat_messages, [])


class ReviewFixRegressionTest(_SessionFixture):
    '''评审回归用例：死通道隔离、崩溃清理、跨项目 seen id 与桶种子隔离。'''

    def _attach_overlay_stub(self, s):
        s.cursor_overlays = SimpleNamespace(
            update=mock.Mock(), shutdown=lambda: None)

    def test_extra_bridge_exit_marks_channel_dead_and_stops_routing(self):
        s = self.session
        self._attach_overlay_stub(s)
        self.assertIs(s._channel_and_rel_for_filename(self.path2)[0], self.ch2)
        # 让 _unbind_document 走真实逻辑也能跑
        s._clear_comment_highlight_for_buffer = lambda buf: None
        s._handle_extra_bridge_exit(self.ch2, 1)
        self.assertTrue(self.ch2.dead)
        self.assertIsNone(self.ch2.bridge)
        self.assertEqual(self.ch2.peers, [])
        self.assertEqual(s._channel_and_rel_for_filename(self.path2), (None, None))
        self.assertIsNone(s.get_project_bridge('p2'))
        # get_project_root 仍返回目录（History / 本地文件定位不受影响）
        self.assertEqual(s.get_project_root('p2'), self.ch2.root_dir)

        # 已打开文档不再被绑进任何 bindings
        s._watch_document_filename = lambda doc: None
        s._attach_document(self.doc2)
        self.assertNotIn('main.tex', s.bindings)
        self.assertNotIn('main.tex', self.ch2.bindings)

        # 死通道拒绝 discuss 写操作
        self.assertFalse(s._post_discuss('/api/comments', {}, 'ctx', project_id='p2'))
        # 忽略死亡通道迟到的非 synced 消息
        self.assertFalse(s._handle_extra_bridge_message(
            self.ch2, {'type': 'discuss', 'comments': [_thread('late')], 'chat': []}))
        self.assertEqual(s.comment_threads, [])

        # 重新 sync 后恢复（若 sidecar 被重新拉起并同步）
        self.ch2.bridge = FakeBridge()
        self.ch2.ai_sync = session_mod.AiAnnotationSync(s, self.ch2)
        with mock.patch.object(s, '_attach_open_documents'), \
                mock.patch.object(s, '_sync_comment_highlights'):
            s._handle_extra_bridge_message(self.ch2, {'type': 'synced'})
        self.assertFalse(self.ch2.dead)
        self.assertTrue(self.ch2.synced)
        self.assertEqual(s._channel_and_rel_for_filename(self.path2)[0], self.ch2)

    def test_primary_relay_does_not_replay_unsynced_extra_history_or_swallow_ids(self):
        from setzer.collab import agent_mirror

        s = self.session

        class RecAgent:
            def __init__(self):
                self.sent = []

            def is_alive(self):
                return True

            def send(self, prompt, cwd):
                self.sent.append((prompt, cwd))
                return True, ''

        agent1, agent2 = RecAgent(), RecAgent()
        s._agent_chat_seen_ids = set()
        s._agent_chat_targets = {'p1': (agent1, s.root_dir), 'p2': (agent2, self.ch2.root_dir)}
        s._agent_chat_target = (agent1, s.root_dir)
        self.ch2.synced = False

        with mock.patch.object(agent_mirror, '_ensure_agent_tw_helpers', return_value=True):
            # P2 尚未同步完成时收到历史快照：不得把其中历史 @agent 发给 P2 Agent。
            session_mod._handle_discuss_snapshot(
                s, self.ch2, {'comments': [], 'chat': [_chat('dup', text='@agent old p2 history', mentions=['agent'])]})
            self.assertTrue(any(m.get('_project_id') == 'p2' for m in s.chat_messages))
            self.assertEqual(agent2.sent, [])

            # P1 首次快照含同 id 'dup'：基线跳过 P1，同时不能把 ('p2','dup') 误吞进 seen。
            session_mod._handle_discuss_snapshot(
                s, None, {'comments': [], 'chat': [_chat('dup', text='@agent p1 initial', mentions=['agent'])]})
            self.assertEqual(agent1.sent, [])

            # 先让 P2 完成一次已同步基线（空 chat），此后 P2 收到的新消息才会触发转发。
            self.ch2.synced = True
            session_mod._handle_discuss_snapshot(
                s, self.ch2, {'comments': [], 'chat': []})
            self.assertEqual(agent2.sent, [])

            # P1 后续新消息 'p2-new' 先被 P1 Agent 投递并进入 P1 prev_chat_ids：
            session_mod._handle_discuss_snapshot(
                s, None, {'comments': [], 'chat': [
                    _chat('dup', text='@agent p1 initial', mentions=['agent']),
                    _chat('p2-new', text='@agent p1 already seen', mentions=['agent']),
                ]})
            self.assertEqual(len(agent1.sent), 1)
            self.assertIn('p1 already seen', agent1.sent[0][0])

            # P2 项目里同 id 的 'p2-new' 是另一条新消息，不应被 P1 的 prev_chat_ids 吞掉。
            session_mod._handle_discuss_snapshot(
                s, self.ch2, {'comments': [], 'chat': [
                    _chat('p2-new', text='@agent p2 fresh mention', mentions=['agent']),
                ]})
            self.assertEqual(len(agent2.sent), 1, f'agent2 should get fresh P2 mention: {agent2.sent}')
            self.assertIn('p2 fresh mention', agent2.sent[0][0])
            self.assertEqual(len(agent1.sent), 1, 'P1 relay must never touch P2 messages')

    def test_dead_channel_synced_replay_is_ignored_when_session_not_active(self):
        s = self.session
        ch = self.ch2
        ch.dead = True
        ch.synced = False
        drained = []

        class FakeBridge:
            def drain_pending(self, handler, max_items=2000):
                drained.append(max_items)
                return 0

        ch.bridge = FakeBridge()
        old_state = s.state
        s.state = 'error'
        try:
            with mock.patch.object(s.bridge, 'drain_pending', return_value=0, create=True):
                s._pump_bridge_queue()
            self.assertEqual(drained, [], 'dead extra channel bridge must not be drained after main exit')
            self.assertFalse(s._handle_extra_bridge_message(ch, {'type': 'synced', 'project': 'p2'}))
            self.assertTrue(ch.dead)
        finally:
            s.state = old_state

        # 会话仍 active 时，非 synced 的迟到消息同样不得复活 dead 通道。
        self.assertFalse(s._handle_extra_bridge_message(
            ch, {'type': 'discuss', 'comments': [_thread('late-dead')], 'chat': []}))
        self.assertTrue(ch.dead)
        self.assertFalse(any(t.get('id') == 'late-dead' for t in s.comment_threads))

    def test_send_ai_annotations_multi_group_publishes_after_all_batches(self):
        s = self.session
        s._stopping = False
        self.assertIs(s._channel_and_rel_for_filename(self.doc2.get_filename())[0], self.ch2)
        entries = [(self.doc1, {'id': 'a1'}), (self.doc2, {'id': 'b1'})]

        class FakeSyncer:
            def __init__(self, auto_all=False):
                self.auto_all = auto_all
                self.all_done_cb = None
                self.publishes = 0

            def send_local_annotations(self, entries_, on_sent=None, all_done=None):
                self.all_done_cb = all_done
                if self.auto_all and all_done is not None:
                    all_done()
                return True, ''

            def schedule_publish(self, delay=0):
                self.publishes += 1

        prim = FakeSyncer(auto_all=False)
        extra = FakeSyncer(auto_all=True)
        old_ai_sync = s._ai_sync
        s._ai_sync = prim
        try:
            def fake_for_channel(channel):
                return extra if channel is self.ch2 else prim

            with mock.patch.object(s, '_ai_sync_for_channel', side_effect=fake_for_channel):
                ok, _msg = s.send_ai_annotations(entries)
            self.assertTrue(ok)
            self.assertIsNotNone(prim.all_done_cb)
            self.assertEqual(
                extra.publishes, 0,
                'extra project sent flags must not be published before all batches complete')
            prim.all_done_cb()
            self.assertGreaterEqual(extra.publishes, 1)
        finally:
            s._ai_sync = old_ai_sync

    def test_extra_disconnected_clears_stale_peers(self):
        s = self.session
        self._attach_overlay_stub(s)
        self.ch2.peers = [{'name': 'Bob', '_project_id': 'p2'}]
        self.ch2.presence_active = True
        self.ch2.synced = True
        s._primary_peers = [{'name': 'Ann', '_project_id': 'p1'}]
        s._primary_presence_active = True
        s._refresh_visible_peers()
        self.assertEqual({p['name'] for p in s.peers}, {'Ann', 'Bob'})

        s._handle_extra_bridge_message(self.ch2, {'type': 'status', 'status': 'disconnected'})
        self.assertFalse(self.ch2.synced)
        self.assertEqual(self.ch2.peers, [])
        self.assertFalse(self.ch2.presence_active)
        self.assertEqual([p['name'] for p in s.peers], ['Ann'])

    def test_primary_bridge_exit_shuts_down_ai_sync_and_clears_aggregates(self):
        s = self.session
        self._attach_overlay_stub(s)
        s._ai_sync._active = True
        sync2 = session_mod.AiAnnotationSync(s, self.ch2)
        sync2._active = True
        self.ch2.ai_sync = sync2
        s.comment_threads = [_thread('t1')]
        s.chat_messages = [_chat('m1')]
        s.open_comment_count = 1
        s.unread_chat_count = 2
        s.peers = [{'name': 'Ann'}]
        s._discuss_states['p2'] = discuss_merge.ProjectDiscussState('p2', self.dir2)

        s._handle_bridge_exit(9)
        self.assertEqual(s.state, 'error')
        self.assertFalse(s._ai_sync._active)
        self.assertFalse(sync2._active)
        self.assertIsNone(self.ch2.ai_sync)
        self.assertIsNone(self.ch2.bridge)
        self.assertTrue(self.ch2.dead)
        self.assertEqual(s.comment_threads, [])
        self.assertEqual(s.chat_messages, [])
        self.assertEqual(s.open_comment_count, 0)
        self.assertEqual(s.unread_chat_count, 0)
        self.assertEqual(s._discuss_states, {})
        self.assertEqual(s.peers, [])

    def test_unbind_document_does_not_respawn_channel_ai_sync(self):
        s = self.session
        self.ch2.ai_sync = None
        self.ch2.bindings = {}
        b = session_mod._DocBinding(self.doc2, 'main.tex', channel=self.ch2)
        b.undo_was_enabled = True
        self.ch2.bindings['main.tex'] = b
        s._clear_comment_highlight_for_buffer = lambda buf: None
        s._unbind_document(b)
        self.assertIsNone(self.ch2.ai_sync)
        self.assertNotIn('main.tex', self.ch2.bindings)

    def test_ensure_states_does_not_seed_primary_from_extra_items(self):
        s = self.session
        s._discuss_states = {}
        s.chat_messages = [
            {'id': 'e1', '_project_id': 'p2', 'text': 'extra'},
            {'id': 'm1', 'text': 'main'},
        ]
        s.comment_threads = [
            dict(_thread('te'), _project_id='p2'),
            _thread('tp'),
        ]
        discuss_merge.ensure_states(s)
        st1 = s._discuss_states['p1']
        self.assertEqual([m['id'] for m in st1.chat], ['m1'])
        self.assertEqual([t['id'] for t in st1.comments], ['tp'])

    def test_agent_seen_ids_scoped_by_project(self):
        from setzer.collab import agent_mirror
        s = self.session
        calls = []

        class FakeAgent:
            def is_alive(self):
                return True
            def tool_switch_conflict(self):
                return None
            def send(self, text, cwd):
                calls.append((text, cwd))
                return True, ''

        # p1 已有 id 为 dup 的消息；目标 agent 在 p2
        s.chat_messages = [{'id': 'dup', '_project_id': 'p1', 'text': '@agent p1'}]
        agent_mirror.set_agent_chat_target(s, FakeAgent(), self.dir2)
        self.assertNotIn(('p1', 'dup'), s._agent_chat_seen_ids)
        self.assertFalse(any(k[1] == 'dup' for k in s._agent_chat_seen_ids))

        # p2 随后收到同 id 'dup' 的 @agent 消息，仍应投递且只投递一次
        s.chat_messages = [
            {'id': 'dup', '_project_id': 'p1', 'text': '@agent p1'},
            {'id': 'dup', '_project_id': 'p2', 'text': '@agent p2 hello', 'mentions': ['agent']},
        ]
        agent_mirror.relay_agent_chat_mentions(s, set(), project_id='p2')
        self.assertEqual(len(calls), 1)
        self.assertIn('p2 hello', calls[0][0])
        self.assertEqual(calls[0][1], self.dir2)
        self.assertIn(('p2', 'dup'), s._agent_chat_seen_ids)
        self.assertNotIn(('p1', 'dup'), s._agent_chat_seen_ids)

        agent_mirror.relay_agent_chat_mentions(s, set(), project_id='p2')
        self.assertEqual(len(calls), 1)

    def test_start_resets_stopping_flag(self):
        s = self.session
        s.state = 'stopped'
        s._stopping = True
        s.settings = SimpleNamespace(get_value=lambda sec, key: 0 if key == 'texwerk_share_port' else '')
        with mock.patch.object(session_mod, 'collect_shared_project_dirs',
                               return_value=[('p1', self.dir1)]):
            s._set_state = mock.Mock(side_effect=RuntimeError('probe-after-flag'))
            with self.assertRaisesRegex(RuntimeError, 'probe-after-flag'):
                s.start()
        self.assertFalse(s._stopping)

    def test_discuss_window_open_project_location_strict_primary_scope(self):
        from setzer.collab.discuss_window import CollabDiscussWindow
        s = self.session
        os.remove(self.path1)  # 主项目同名文件不存在，p2 存在 main.tex
        opened = []
        dummy = SimpleNamespace(
            _current_session=lambda: s,
            workspace=SimpleNamespace(open_document_by_filename=lambda p: opened.append(p)),
        )
        with mock.patch('setzer.collab.discuss_window.toast.show'):
            CollabDiscussWindow.open_project_location(
                dummy, 'main.tex', project_id='p1')
        self.assertEqual(opened, [])

    def test_mark_chat_read_idempotent_and_scoped_to_explicit_project(self):
        def snap(channel, chat):
            msg = {'type': 'discuss', 'comments': [], 'chat': list(chat)}
            if channel is None:
                self.session.state = 'active'
                return session_mod._handle_discuss_snapshot(self.session, None, msg)
            self.ch2.synced = True
            return self.session._handle_extra_bridge_message(self.ch2, dict(msg))

        snap(None, [_chat('c0', ts=10, author='Alice')])
        snap(self.ch2, [_chat('x0', ts=10, author='Bob')])
        self.session.mark_chat_read()

        # p2 收到一条新消息产生未读，p1 已读为 0
        snap(self.ch2, [
            _chat('x0', ts=10, author='Bob'), _chat('x1', ts=11, text='hi p2', author='Bob')])
        self.assertEqual(self.session.unread_chat_count, 1)

        seen = []
        self.session.connect_listener(lambda s: seen.append(1))

        # 主项目已无未读：标主项目已读既不通知，也不清掉 p2 的未读
        self.session.mark_chat_read(project_id='p1')
        self.assertEqual(seen, [])
        self.assertEqual(self.session.unread_chat_count, 1)

        # 标 p2 已读：通知一次并清零；重复调用幂等不再通知
        self.session.mark_chat_read(project_id='p2')
        self.assertEqual(len(seen), 1)
        self.assertEqual(self.session.unread_chat_count, 0)
        self.session.mark_chat_read(project_id='p2')
        self.assertEqual(len(seen), 1)

        # 两个项目同时有未读时 mark_chat_read()（无参）一次清全部
        snap(None, [
            _chat('c0', ts=10, author='Alice'), _chat('c1', ts=20, text='hi p1', author='Alice')])
        snap(self.ch2, [
            _chat('x0', ts=10, author='Bob'), _chat('x1', ts=11, text='hi p2', author='Bob'),
            _chat('x2', ts=21, text='hi again', author='Bob')])
        self.assertGreaterEqual(self.session.unread_chat_count, 2)
        before_all = len(seen)
        self.session.mark_chat_read()
        self.assertEqual(len(seen), before_all + 1)
        self.assertEqual(self.session.unread_chat_count, 0)
        self.session.mark_chat_read()
        self.assertEqual(len(seen), before_all + 1)

    def test_call_with_optional_kw_does_not_retry_when_body_raises_typeerror(self):
        calls = []

        def impl(a, project_id=None):
            calls.append((a, project_id))
            raise TypeError("'project_id' invalid value")

        with self.assertRaisesRegex(TypeError, 'invalid value'):
            session_mod._call_with_optional_kw(impl, 'x', project_id='p2')
        self.assertEqual(calls, [('x', 'p2')])

    def test_is_viewing_discuss_project_requires_active_main_window(self):
        active_box = [True]
        main_win = SimpleNamespace(is_active=lambda: active_box[0])
        s = self.session
        s.workspace.main_window = main_win
        s.workspace.is_collab_sidebar_tab_visible = lambda tab: tab == 'chat'
        view = SimpleNamespace(get_project_filter=lambda: 'all')
        with mock.patch('setzer.collab.session._sidebar_discuss_view', return_value=view):
            self.assertTrue(session_mod._is_viewing_discuss_project(s, 'chat', 'p2'))
            active_box[0] = False
            self.assertFalse(session_mod._is_viewing_discuss_project(s, 'chat', 'p2'))

    def test_per_project_agent_chat_targets_route_without_stealing_each_other(self):
        from setzer.collab import agent_mirror

        class FakeAgent:
            def __init__(self):
                self.sent = []
                self.alive = True

            def is_alive(self):
                return self.alive

            def tool_switch_conflict(self):
                return None

            def send(self, text, cwd):
                self.sent.append((text, cwd))
                return True, ''

        s = self.session
        s._agent_chat_targets = {}
        s._agent_chat_seen_ids = set()
        a1, a2 = FakeAgent(), FakeAgent()
        s.chat_messages = [
            {'id': 'old1', '_project_id': 'p1', 'author': 'A', 'text': '@agent before p2 reg'},
        ]
        agent_mirror.set_agent_chat_target(s, a1, self.dir1)
        # 注册 p2 目标不得把 p1 已见消息抹掉导致重放
        agent_mirror.set_agent_chat_target(s, a2, self.dir2)
        self.assertIn(('p1', 'old1'), s._agent_chat_seen_ids)

        # 两个项目出现相同 message id 的新消息也互不遮蔽
        s.chat_messages = [
            {'id': 'm1', '_project_id': 'p1', 'author': 'A', 'text': '@agent task one', 'mentions': ['agent']},
            {'id': 'm1', '_project_id': 'p2', 'author': 'B', 'text': '@agent task two', 'mentions': ['agent']},
        ]
        # 无参（桌面主通道快照路径）把两个项目分别投给各自的 Agent
        agent_mirror.relay_agent_chat_mentions(s, set())
        self.assertEqual(len(a1.sent), 1)
        self.assertEqual(len(a2.sent), 1)
        self.assertIn('task one', a1.sent[0][0])
        self.assertIn('task two', a2.sent[0][0])
        self.assertEqual(a1.sent[0][1], self.dir1)
        self.assertEqual(a2.sent[0][1], self.dir2)

        # 指定项目只投给该项目；p2 Agent 死掉不影响 p1
        s.chat_messages.append(
            {'id': 'm2', '_project_id': 'p2', 'author': 'B', 'text': '@agent only p2', 'mentions': ['agent']})
        a2.alive = False
        agent_mirror.relay_agent_chat_mentions(s, set(), project_id='p2')
        self.assertEqual(len(a1.sent), 1)
        self.assertEqual(len(a2.sent), 1)

        a2.alive = True
        # p2 Agent 工作在子目录也能映射回 p2；死掉的 p1 Agent 不影响 p2 投递
        sub_root = os.path.join(self.dir2, 'sub')
        os.makedirs(sub_root, exist_ok=True)
        a2_sub = FakeAgent()
        agent_mirror.set_agent_chat_target(s, a2_sub, sub_root)
        s.chat_messages.append(
            {'id': 'm3', '_project_id': 'p2', 'author': 'B', 'text': '@agent subdir task', 'mentions': ['agent']})
        a1.alive = False
        agent_mirror.relay_agent_chat_mentions(s, set(), project_id='p2')
        self.assertEqual(len(a2_sub.sent), 1)
        self.assertEqual(a2_sub.sent[0][1], sub_root)

    def test_agent_tw_helpers_ensured_per_project_and_target_aware(self):
        import json
        import shutil
        from setzer.collab import agent_mirror

        s = self.session
        s._agent_tw_helpers_prepared = set()
        fake_root = os.path.join(self.dir2, 'proj2')
        os.makedirs(fake_root, exist_ok=True)
        self.addCleanup(shutil.rmtree, fake_root, True)
        tw_dir = os.path.join(fake_root, '.texwerk')
        os.makedirs(tw_dir, exist_ok=True)
        with open(os.path.join(tw_dir, 'mirror.json'), 'w', encoding='utf-8') as fh:
            json.dump({'project': 'p1'}, fh)  # 残留了指向 p1 的配置！

        prep_calls = []

        def fake_prep(root_dir, base_url, project_id, user_name=None, policy='auto'):
            prep_calls.append((root_dir, project_id))
            meta_dir = os.path.join(root_dir, '.texwerk')
            os.makedirs(meta_dir, exist_ok=True)
            with open(os.path.join(meta_dir, 'tw'), 'w', encoding='utf-8') as fh:
                fh.write('#!/usr/bin/env node\n')
            with open(os.path.join(meta_dir, 'mirror.json'), 'w', encoding='utf-8') as fh:
                json.dump({'project': project_id}, fh)

        with mock.patch.object(agent_mirror, 'prepare_direct_agent_files', side_effect=fake_prep):
            self.assertTrue(agent_mirror._ensure_agent_tw_helpers(s, fake_root, 'p2'))
            self.assertEqual(prep_calls, [(os.path.realpath(fake_root), 'p2')])
            # 已就绪且 mirror.json 指向 p2：第二次不重复写
            self.assertTrue(agent_mirror._ensure_agent_tw_helpers(s, fake_root, 'p2'))
            self.assertEqual(len(prep_calls), 1)
            # 另一个项目目录独立准备
            self.assertTrue(agent_mirror._ensure_agent_tw_helpers(s, self.dir1, 'p1'))
            self.assertEqual(len(prep_calls), 2)

        # prepare 抛异常也不阻断 prompt 投递
        class FakeAgent:
            def __init__(self):
                self.sent = []

            def is_alive(self):
                return True

            def send(self, text, cwd):
                self.sent.append(text)
                return True, ''

        ag = FakeAgent()
        agent_mirror.set_agent_chat_target(s, ag, fake_root)
        s.chat_messages = [
            {'id': 'tw1', '_project_id': 'p2', 'author': 'B', 'text': '@agent run', 'mentions': ['agent']}]
        with mock.patch.object(agent_mirror, 'prepare_direct_agent_files', side_effect=RuntimeError('net down')), \
             mock.patch.object(agent_mirror, '_notify_agent_chat_error'):
            # 清缓存强制走一次 prepare
            s._agent_tw_helpers_prepared = set()
            agent_mirror.relay_agent_chat_mentions(s, set(), project_id='p2')
        self.assertEqual(len(ag.sent), 1)

    def test_browser_url_for_and_open_browser_follows_active_project(self):
        from urllib.parse import parse_qs, urlparse
        from setzer.collab import ui as ui_mod

        s = self.session
        u2 = s.browser_url_for('p2', file_path='ch1/a.tex')
        q2 = parse_qs(urlparse(u2).query)
        self.assertEqual(q2.get('project'), ['p2'])
        self.assertEqual(q2.get('file'), ['ch1/a.tex'])
        # 未知 project_id 回退主项目
        self.assertEqual(parse_qs(urlparse(s.browser_url_for('nope')).query).get('project'), ['p1'])

        opened = []
        doc2 = s.workspace.get_document_by_filename(self.path2)
        s.workspace.get_active_document = lambda: doc2
        dummy = SimpleNamespace(
            _observed_session=s,
            workspace=s.workspace,
            button=SimpleNamespace(get_root=lambda: None),
        )
        with mock.patch.object(ui_mod.uri_launcher, 'open_uri', side_effect=lambda url, _parent: opened.append(url)):
            ui_mod.CollabHeaderController._on_open_browser_clicked(dummy, None)
        self.assertEqual(len(opened), 1)
        self.assertEqual(parse_qs(urlparse(opened[0]).query).get('project'), ['p2'])

        # 切回主项目文档则打开主项目 URL
        s.workspace.get_active_document = lambda: self.doc1
        with mock.patch.object(ui_mod.uri_launcher, 'open_uri', side_effect=lambda url, _parent: opened.append(url)):
            ui_mod.CollabHeaderController._on_open_browser_clicked(dummy, None)
        self.assertEqual(parse_qs(urlparse(opened[1]).query).get('project'), ['p1'])


if __name__ == '__main__':
    unittest.main()
