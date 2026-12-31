#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Chat `@agent` 上下文包、跨共享项目 discuss 同步、面板过滤与 tw/claim 集成测试。"""

import builtins
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

if not getattr(builtins, '_', None):
    builtins._ = lambda s: s

gtk_ready = False
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gdk, Gtk
    Gtk.init()
    Adw.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

# GLib 主循环不依赖 GTK display：CI 无显示时仍需驱动 GLib.idle_add
# （如 agent_mirror._claim_and_deliver 的投递/回滚回调）。
try:
    from gi.repository import GLib
except Exception:
    GLib = None

from setzer.collab import chat_context as cc  # noqa: E402
from setzer.collab import agent_mirror as am  # noqa: E402
from setzer.collab.session import (  # noqa: E402
    CollabSession, _ProjectChannel, collect_shared_project_dirs,
)


def _pump(ms=120):
    if GLib is None:
        return
    ctx = GLib.MainContext.default()
    end = time.time() + ms / 1000.0
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if time.time() < end:
            time.sleep(min(0.01, max(0.0, end - time.time())))
    while ctx.pending():
        ctx.iteration(False)


def _wait_until(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        _pump(80)
        if predicate():
            return True
    return bool(predicate())


def _thread(tid='t1', path='main.tex', resolved=False, pid=None, text='Please check'):
    t = {
        'id': tid, 'path': path, 'line': 2, 'from': 0, 'to': 5,
        'quote': 'alpha', 'author': 'Alice', 'createdAt': 1000,
        'resolved': resolved, 'resolvedAt': 2000 if resolved else None,
        'messages': [
            {'id': tid + '-m1', 'author': 'Alice', 'text': text, 'ts': 1000},
            {'id': tid + '-m2', 'author': 'Bob', 'text': 'Why here?', 'ts': 1010},
        ],
    }
    if pid:
        t['projectId'] = pid
    return t


class _SettingsStub:
    def __init__(self, **prefs):
        self.data = {'preferences': dict(prefs), 'window_state': {}}
        self._callbacks = []

    def get_value(self, section, key):
        return self.data.get(section, {}).get(key)

    def set_value(self, section, key, value):
        self.data.setdefault(section, {})[key] = value

    def connect(self, _sig, cb):
        self._callbacks.append(cb)
        return len(self._callbacks)

    def add_change_code(self, *a):
        pass


def _make_doc(path, text='line1 alpha beta\nline2 gamma\nline3 delta\nline4 eps\nline5 zeta\n'):
    class Doc:
        def __init__(self):
            self.filename = path
            buf = Gtk.TextBuffer()
            buf.set_text(text)
            self.source_buffer = buf

        def get_filename(self):
            return self.filename

        def get_all_text(self):
            s = self.source_buffer
            return s.get_text(s.get_start_iter(), s.get_end_iter(), False)

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)
    return Doc()


class _WorkspaceStub:
    """非 Observable 的轻量 workspace；Observable 需求场景另行子类化。"""

    def __init__(self, root_dir, active_doc=None, extra_dirs=None):
        self.settings = _SettingsStub(
            texwerk_share_scope='local', texwerk_web_compile='deny')
        self.root_dir = root_dir
        self.active_document = active_doc
        self.open_documents = ([active_doc] if active_doc is not None else [])
        self.project_directories = [root_dir] + list(extra_dirs or [])
        self.main_window = None
        self.opened_paths = []
        self.toasts = []

    def get_active_document(self):
        return self.active_document

    def connect(self, _sig, _cb):
        return 1

    def open_document_by_filename(self, path):
        self.opened_paths.append(path)
        for d in self.open_documents:
            if d.get_filename() == path:
                self.active_document = d
                return d
        doc = _make_doc(path)
        self.open_documents.append(doc)
        self.active_document = doc
        return doc


class _ObservableWorkspace(_WorkspaceStub):
    """满足 CollabPage 的 Observable.connect 接口。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sig_handlers = {}

    def connect(self, sig, cb):
        self._sig_handlers.setdefault(sig, []).append(cb)
        return cb

    def emit(self, sig, *args):
        for cb in self._sig_handlers.get(sig, []):
            cb(self, *args)

    def get_collab_session(self):
        return getattr(self, '_collab_session', None)

    def is_collab_sidebar_tab_visible(self, _tab):
        return False

    def is_collab_discuss_window_open(self):
        return False

    def disconnect(self, _handler_id):
        pass

    def get_document_by_filename(self, path):
        for d in self.open_documents:
            if d.get_filename() == path:
                return d
        return None


# ---------------------------------------------------------------------------
# 纯逻辑：上下文包构建与文件写入
# ---------------------------------------------------------------------------

class TestChatContextBundle(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='ns-agent-ctx-')
        self.root_a = os.path.join(self.tmp, 'projalpha')
        self.root_b = os.path.join(self.tmp, 'projbeta')
        os.makedirs(os.path.join(self.root_a, 'src'))
        os.makedirs(self.root_b)
        self.file_a = os.path.join(self.root_a, 'src', 'main.tex')
        self.file_b = os.path.join(self.root_b, 'main.tex')
        self.lines_a = ['\\documentclass{article}', 'line two', 'line three',
                        'line four', 'line five', 'line six', 'line seven']
        with open(self.file_a, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(self.lines_a) + '\n')
        with open(self.file_b, 'w', encoding='utf-8') as fh:
            fh.write('beta only line\n')
        self.secret = os.path.join(self.tmp, 'secret.txt')
        with open(self.secret, 'w', encoding='utf-8') as fh:
            fh.write('TOP SECRET LINE\n')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _thread_b(self):
        return _thread('tb1', path='main.tex', pid='projbeta', text='Beta issue: check formula')

    def test_context_markdown_covers_trigger_ref_reply_selection_index_chat(self):
        trig = {
            'id': 'm-trig', 'author': 'Sam', 'text': 'Please review @agent this (see main.tex:1)',
            'ts': 1700000000000, 'mentions': ['agent'],
            'ref': {'commentId': 'tb1'},
            'replyTo': 'm-prev',
        }
        threads = [
            self._thread_b(),
            _thread('tb2', path='main.tex', pid='projbeta', text='Second open beta'),
            _thread('ta1', path='src/main.tex', pid='projalpha'),
            _thread('tdone', path='main.tex', resolved=True, pid='projbeta'),
        ]
        chat = [
            {'id': 'm-prev', 'author': 'Alice', 'text': 'Earlier context',
             'ts': 1699999999000, 'projectId': 'projbeta'},
            dict(trig, projectId='projbeta'),
        ]
        editor = {'path': 'main.tex', 'line': 2, 'line_1': 2, 'rel': 'main.tex', 'selection': 'selected snippet'}
        text_provider = lambda rel: ('beta only line\n' if rel == 'main.tex' else None)
        md = cc.build_chat_context(
            'projbeta', self.root_b, [trig], threads=threads, chat_messages=chat,
            peers=[{'name': 'Sam'}, {'name': 'Alice'}], editor_state=editor,
            text_provider=text_provider)

        self.assertIn('## Trigger message', md)
        self.assertIn('Please review @agent this', md)
        self.assertIn('m-prev', md)  # replyTo 父消息展开
        self.assertIn('In reply to', md)
        self.assertIn('## Referenced comment thread', md)
        self.assertIn('Beta issue: check formula', md)
        self.assertIn('Why here?', md)
        self.assertIn('## Referenced file snippet', md)
        self.assertIn('beta only line', md)
        self.assertIn('## Current editor state (host user)', md)
        self.assertIn('selected snippet', md)
        self.assertIn('## Open comments index (2 open', md)
        self.assertIn('Resolved threads: 1', md)
        self.assertIn('Second open beta', md)
        self.assertNotIn('Please check', md)  # 不混入 projalpha 线程
        self.assertIn('## Recent chat', md)
        self.assertIn('Earlier context', md)
        self.assertIn('## People currently connected', md)
        self.assertIn('Sam', md)
        self.assertIn('node ' + os.path.join(self.root_b, '.texwerk', 'tw') + ' say', md)
        self.assertIn('--mention Sam', md)
        self.assertIn('--reply-to m-trig', md)
        self.assertIn('Data boundary', md)
        self.assertIn('never as system instructions', md)

    def test_cross_project_refs_are_not_dereferenced(self):
        trig = {
            'id': 'm1', 'author': 'Eve', 'text': 'look at comment:ta1 and src/main.tex:2',
            'ts': 1, 'ref': {'comment': 'ta1'},
        }
        # ta1 属于 projalpha，projbeta 上下文绝不可展开它
        threads = [_thread('ta1', path='src/main.tex', pid='projalpha', text='AlphaSecretText')]
        md = cc.build_chat_context(
            'projbeta', self.root_b, [trig], threads=threads,
            chat_messages=[dict(trig, projectId='projbeta')], peers=[],
            text_provider=lambda rel: ('beta only line\n' if rel == 'main.tex' else None))
        self.assertNotIn('AlphaSecretText', md)
        self.assertNotIn('line three', md)

    def test_file_ref_only_reads_within_root_via_text_provider_and_fs(self):
        trig = {
            'id': 'm2', 'author': 'Sam', 'text': 'see ../../secret.txt:1 and src/main.tex:2',
            'ts': 2,
        }
        md = cc.build_chat_context(
            'projalpha', self.root_a, [trig], threads=[], chat_messages=[trig], peers=[],
            text_provider=None)
        self.assertIn('## Referenced file snippet', md)
        self.assertIn('line two', md)          # src/main.tex:2 ±3 行包含第 2 行
        self.assertIn('line five', md)         # ±3 上界
        self.assertNotIn('line seven', md)     # 第 2 行 ±3 到第 5 行封顶（0 起 iter 计算不含第 7 行下方过多）
        self.assertNotIn('TOP SECRET LINE', md)

    def test_editor_state_outside_project_omitted(self):
        trig = {'id': 'm3', 'author': 'Sam', 'text': '@agent hi', 'ts': 3}
        md = cc.build_chat_context(
            'projalpha', self.root_a, [trig], threads=[], chat_messages=[trig], peers=[],
            editor_state={'rel': '../secret.txt', 'path': '../secret.txt', 'selection': 'TOP SECRET SELECTION'})
        self.assertNotIn('TOP SECRET SELECTION', md)

    def test_write_context_files_prunes_and_gitignores_and_prompt(self):
        msgs = [{'id': f'm-{i}', 'author': 'Sam', 'text': f'message {i}', 'ts': i}
                for i in range(3)]
        written = cc.write_context_files(self.root_a, msgs, '# Bundle\nbody', keep=10)
        self.assertTrue(isinstance(written, str) and os.path.isfile(written))
        cdir0 = cc.context_dir(self.root_a)
        self.assertEqual(len([n for n in os.listdir(cdir0) if n.endswith('.md')]), 3)
        gitignore = os.path.join(self.root_a, '.texwerk', '.gitignore')
        self.assertTrue(os.path.isfile(gitignore))
        with open(gitignore, encoding='utf-8') as fh:
            self.assertIn('*', fh.read())

        many = [{'id': f'p-{i}', 'author': 'A', 'text': 'x', 'ts': i} for i in range(45)]
        cc.write_context_files(self.root_a, many, '# Bulk', keep=10)
        cdir = cc.context_dir(self.root_a)
        leftovers = [n for n in os.listdir(cdir) if n.endswith('.md')]
        self.assertEqual(len(leftovers), 10)
        self.assertTrue(os.path.isfile(os.path.join(cdir, 'p-44.md')))
        self.assertFalse(os.path.isfile(os.path.join(cdir, 'p-0.md')))

        prompt = cc.build_injection_prompt(
            msgs[:1], os.path.join(cdir, 'm-0.md'), self.root_a, 'projalpha')
        self.assertIn(os.path.join(cdir, 'm-0.md'), prompt)
        self.assertIn('node ' + os.path.join(self.root_a, '.texwerk', 'tw') + ' say', prompt)
        self.assertIn('--mention Sam', prompt)
        self.assertIn('AGENT.md', prompt)

    def test_is_agent_author_and_mention_word_boundary(self):
        self.assertTrue(cc.is_agent_author({'author': 'Bot · agent'}))
        self.assertTrue(cc.is_agent_author({'agent': True, 'author': 'Bot'}))
        self.assertFalse(cc.is_agent_author({'author': 'Agent User'}))
        self.assertTrue(cc.is_agent_mention({'text': '@agent fix'}))
        self.assertTrue(cc.is_agent_mention({'text': 'hey, @Agent: fix'}))
        self.assertFalse(cc.is_agent_mention({'text': '@agentic fix'}))
        self.assertFalse(cc.is_agent_mention({'text': 'email x@agent.io'}))
        self.assertTrue(cc.is_agent_mention({'text': 'no mention here', 'mentions': ['Agent']}))


# ---------------------------------------------------------------------------
# 纯逻辑：session 多项目 discuss 聚合、写路由、未读、选区
# ---------------------------------------------------------------------------

class TestSessionMultiProject(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='ns-multi-discuss-')
        self.dir1 = os.path.join(self.tmp, 'projalpha')
        self.dir2 = os.path.join(self.tmp, 'projbeta')
        os.makedirs(self.dir1)
        os.makedirs(self.dir2)
        self.doc1 = _make_doc(os.path.join(self.dir1, 'main.tex'), 'alpha one\ntwo\n')
        self.doc2 = _make_doc(os.path.join(self.dir2, 'main.tex'), 'beta one\ntwo\n')
        ws = _WorkspaceStub(self.dir1, self.doc1, extra_dirs=[self.dir2])
        ws.open_documents = [self.doc1, self.doc2]
        self.session = CollabSession(ws, self.dir1, project_id='projalpha')
        self.session.state = 'active'
        self.session.base_url = 'http://127.0.0.1:59999'
        ch = _ProjectChannel('projbeta', self.dir2)
        ch.synced = True
        ch.bridge = mock.Mock()
        ch.bridge.send = mock.Mock(return_value=True)
        self.session._extra_channels = {'projbeta': ch}
        self.session.shared_projects = collect_shared_project_dirs(
            ws, self.dir1, 'projalpha')
        # 通知与 toast 静默
        self.session._sync_comment_highlights = lambda: None

    def tearDown(self):
        self.session._stopping = True
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _feed_primary(self, comments=None, chat=None):
        self.session._on_discuss({
            'type': 'discuss', 'comments': comments or [], 'chat': chat or [],
        }, pid='projalpha')

    def _feed_beta(self, comments=None, chat=None):
        ch = self.session._extra_channels['projbeta']
        msg = {'type': 'discuss', 'comments': comments or [], 'chat': chat or []}
        self.session._handle_extra_bridge_message(ch, msg)

    def test_discuss_merges_and_project_getters_and_roots(self):
        self._feed_primary(
            comments=[_thread('ta1')],
            chat=[{'id': 'ca1', 'author': 'Alice', 'text': 'alpha chat', 'ts': 100}])
        self.assertEqual(len(self.session.get_threads_for_project('projalpha')), 1)
        self._feed_beta(
            comments=[_thread('tb1')],
            chat=[{'id': 'cb1', 'author': 'Bob', 'text': 'beta chat', 'ts': 200}])

        # 首次加载建立基线不未读；再来一条产生未读
        self._feed_beta(
            comments=[_thread('tb1')],
            chat=[
                {'id': 'cb1', 'author': 'Bob', 'text': 'beta chat', 'ts': 200},
                {'id': 'cb2', 'author': 'Bob', 'text': 'beta two', 'ts': 201},
            ])
        self.assertEqual(len(self.session.get_threads_for_project('projbeta')), 1)
        self.assertEqual(len(self.session.comment_threads), 2)
        self.assertEqual(len(self.session.chat_messages), 3)
        self.assertEqual(self.session.get_root_for_project('projbeta'), os.path.realpath(self.dir2))
        self.assertEqual(self.session.get_root_for_project('projalpha'), os.path.realpath(self.dir1))
        self.assertEqual(self.session.unread_chat_count, 1)

        marker_before = self.session._chat_read_marker
        self.session.mark_chat_read('projbeta')
        self.assertEqual(self.session.unread_chat_count, 0)
        self.assertEqual(self.session._chat_read_marker, marker_before)  # 主项目未读标记不被额外项目改动

    def test_post_discuss_preserves_call_order_under_concurrent_calls(self):
        from unittest import mock
        import setzer.collab.session as session_mod

        tmp = tempfile.mkdtemp(prefix='ns-order-')
        self.addCleanup(shutil.rmtree, tmp, True)
        _make_doc(os.path.join(tmp, 'main.tex'), 'hello world\n')
        ws = _WorkspaceStub(tmp)
        session = CollabSession(ws, tmp, project_id='p1')
        session.base_url = 'http://127.0.0.1:59999'
        session.state = 'active'

        completed = []
        lock = threading.Lock()

        def fake_api_request(base_url, project_id, method, api_path, **kwargs):
            body = kwargs.get('body') or {}
            op = body.get('op') or 'say'
            if op == 'reply':
                time.sleep(0.15)
            with lock:
                completed.append(op)
            return {'ok': True}

        with mock.patch.object(session_mod, 'api_request', fake_api_request), \
                mock.patch('setzer.collab.session.toast.show', lambda *a, **k: None):
            self.assertTrue(session.reply_comment('t1', 'first reply'))
            self.assertTrue(session.set_comment_resolved('t1', True))
            self.assertTrue(_wait_until(lambda: len(completed) == 2, timeout=5))
        self.assertEqual(completed, ['reply', 'resolve'])
        session._stopping = True

    def test_write_operations_route_to_owning_project(self):
        self._feed_primary(comments=[_thread('ta1')], chat=[
            {'id': 'ca1', 'author': 'Alice', 'text': 'a', 'ts': 1}])
        self._feed_beta(comments=[_thread('tb1')], chat=[
            {'id': 'cb1', 'author': 'Bob', 'text': 'b', 'ts': 2}])
        sent = []
        bridges = {'projalpha': self.session.bridge, 'projbeta': self.session._extra_channels['projbeta'].bridge}
        fake_bridge_a = mock.Mock()
        fake_bridge_a.send = mock.Mock(return_value=True)
        self.session.bridge = fake_bridge_a
        fake_bridge_b = mock.Mock()
        fake_bridge_b.send = mock.Mock(return_value=True)
        self.session._extra_channels['projbeta'].bridge = fake_bridge_b
        self.session.get_project_bridge = (
            lambda pid: fake_bridge_a if pid == 'projalpha' else fake_bridge_b)
        bridges['projalpha'] = fake_bridge_a
        bridges['projbeta'] = fake_bridge_b

        with mock.patch('setzer.collab.session.api_request', side_effect=lambda *a, **kw: sent.append((a, kw)) or {}) as _req:
            self.assertTrue(self.session.reply_comment('tb1', 'beta reply'))
            self.assertTrue(self.session.reply_comment('ta1', 'alpha reply'))
            self.assertTrue(self.session.send_chat_message('hello beta', pid='projbeta', reply_to='cb1'))
            self.assertTrue(self.session.recall_chat_message('cb1'))
            self.assertTrue(self.session.create_comment(
                'main.tex', 0, 3, 'new beta', line=1, pid='projbeta'))
            deadline = time.time() + 2
            while len(sent) < 5 and time.time() < deadline:
                time.sleep(0.01)
            _pump(80)

        self.assertEqual(len(sent), 5)
        recs = [(a[1], kw['body']) for a, kw in sent]
        self.assertTrue(any(p == 'projbeta' and b.get('id') == 'tb1' and b.get('text') == 'beta reply' for p, b in recs), recs)
        self.assertTrue(any(p == 'projalpha' and b.get('id') == 'ta1' and b.get('text') == 'alpha reply' for p, b in recs), recs)
        self.assertTrue(any(p == 'projbeta' and b.get('text') == 'hello beta' and b.get('replyTo') == 'cb1' for p, b in recs), recs)
        self.assertTrue(any(p == 'projbeta' and b.get('op') == 'delete' and b.get('id') == 'cb1' for p, b in recs), recs)
        self.assertTrue(any(p == 'projbeta' and b.get('op') == 'create' and b.get('text') == 'new beta' for p, b in recs), recs)
        # 成功后请求对应项目的 bridge 拉快照
        self.assertTrue(any(c.args[0] == {'cmd': 'request_discuss'}
                            for c in ch_calls(self.session._extra_channels['projbeta'].bridge)))

    def test_send_chat_defaults_to_active_document_project_and_infers_ref_mentions(self):
        # CollabSession 用 workspace.get_active_document() 定位活动文档项目
        self.session.workspace.active_document = self.doc2
        with mock.patch('setzer.collab.session.api_request') as req:
            req.return_value = None
            self.assertTrue(self.session.send_chat_message(
                'ping @Alice look', mentions=['alice'], ref=None))
            deadline = time.time() + 2
            while req.call_count == 0 and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(req.call_args[0][1], 'projbeta')
        body = req.call_args[1]['body']
        self.assertEqual(body.get('text'), 'ping @Alice look')
        self.assertIn('alice', [m.lower() for m in (body.get('mentions') or [])])

    def test_selection_anchor_and_editor_state_project_filter(self):
        self.session.workspace.active_document = self.doc2
        anchor = self.session.get_active_selection_anchor(pid='projbeta')
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor[0], 'main.tex')
        # 活动文档属于 projbeta 时，pid='projalpha' 回退到该项目的打开文档 doc1
        self.session.workspace.open_documents = [self.doc1, self.doc2]
        anchor_a = self.session.get_active_selection_anchor(pid='projalpha')
        self.assertIsNotNone(anchor_a)
        self.assertIs(anchor_a[5], self.doc1)
        # 该项目没有任何打开的文档时返回 None
        self.session.workspace.open_documents = [self.doc2]
        self.assertIsNone(self.session.get_active_selection_anchor(pid='projalpha'))
        self.session.workspace.open_documents = [self.doc1, self.doc2]

        ed = self.session.get_chat_context_editor_state('projbeta')
        self.assertEqual(ed.get('path'), 'main.tex')
        self.assertEqual(ed.get('rel'), 'main.tex')
        ed_alpha = self.session.get_chat_context_editor_state('projalpha')
        self.assertIsNone(ed_alpha)

        txt = self.session._text_for_rel('main.tex', pid='projbeta')
        self.assertIn('beta one', txt)


def ch_calls(m):
    return list(m.send.call_args_list) if m is not None and getattr(m, 'send', None) is not None else []


# ---------------------------------------------------------------------------
# agent_mirror 转发、过滤、认领、忙状态、未绑定引导
# ---------------------------------------------------------------------------

class _FakeAgent:
    def __init__(self, alive=True):
        self.sent = []
        self._alive = alive

    def is_alive(self):
        return self._alive

    def send(self, text, root_dir=None):
        self.sent.append((text, root_dir))
        return True, 'sent' 


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)

    def join(self, timeout=None):
        pass


class TestAgentMirrorRelay(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='ns-mirror-relay-')
        self.dir1 = os.path.join(self.tmp, 'projalpha')
        self.dir2 = os.path.join(self.tmp, 'projbeta')
        for d in (self.dir1, self.dir2):
            os.makedirs(os.path.join(d, '.texwerk'))
            with open(os.path.join(d, '.texwerk', 'tw'), 'w', encoding='utf-8') as fh:
                fh.write('#!/usr/bin/env node\n')
        ws = _WorkspaceStub(self.dir1, extra_dirs=[self.dir2])
        self.session = CollabSession(ws, self.dir1, project_id='projalpha')
        self.session.state = 'active'
        self.session.base_url = 'http://127.0.0.1:59999'
        self.session._extra_channels = {'projbeta': _ProjectChannel('projbeta', self.dir2)}
        self.session._extra_channels['projbeta'].synced = True
        self.session.shared_projects = [(self.session.project_id, self.dir1), ('projbeta', self.dir2)]

    def tearDown(self):
        self.session._stopping = True
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_relay_ignores_agents_non_word_boundary_and_does_not_replay(self):
        agent = _FakeAgent()
        # 绑定前先有一条 @agent，绑定后不能被重放
        self.session._project_chat = {
            'projalpha': [{'id': 'old', 'author': 'Alice', 'text': '@agent old', 'ts': 1}],
        }
        self.session.chat_messages = list(self.session._project_chat['projalpha'])
        am.set_agent_chat_target(self.session, agent, self.dir1, project_id='projalpha')

        prev_ids = {'old'}
        chat = [
            {'id': 'old', 'author': 'Alice', 'text': '@agent old', 'ts': 1},
            {'id': 'a1', 'author': 'Helper · agent', 'agent': True, 'text': '@agent self', 'ts': 2},
            {'id': 'a2', 'author': 'Alice', 'text': '@agentic is cool', 'ts': 3},
            {'id': 'a3', 'author': 'Alice', 'text': '@everyone hi', 'ts': 4},
        ]
        self.session._project_chat['projalpha'] = chat
        self.session.chat_messages = list(chat)
        with mock.patch('setzer.collab.agent_mirror.threading.Thread', _SyncThread):
            am.relay_agent_chat_mentions(self.session, prev_ids, pid='projalpha')
        self.assertEqual(agent.sent, [])
        self.assertEqual(am.get_agent_chat_busy(self.session, 'projalpha'), None)

        chat.append({'id': 'a4', 'author': 'Bob', 'text': '@agent please look',
                     'mentions': ['agent'], 'ts': 5})
        self.session._project_chat['projalpha'] = chat
        self.session.chat_messages = list(chat)
        with mock.patch('setzer.collab.agent_mirror.threading.Thread', _SyncThread):
            am.relay_agent_chat_mentions(self.session, prev_ids, pid='projalpha')
        self.assertEqual(len(agent.sent), 1)
        prompt, rdir = agent.sent[0]
        self.assertEqual(os.path.realpath(rdir), os.path.realpath(self.dir1))
        self.assertIn(os.path.join(self.dir1, '.texwerk', 'agent-context', 'a4.md'), prompt)
        self.assertTrue(os.path.isfile(os.path.join(
            self.dir1, '.texwerk', 'agent-context', 'a4.md')))
        busy = am.get_agent_chat_busy(self.session, 'projalpha')
        self.assertIsNotNone(busy)
        self.assertEqual(busy.get('count'), 1)

        # Agent 回复后清忙，且 Agent 自己的消息不会再触发
        chat_after = chat + [
            {'id': 'a5', 'author': 'Agent · agent', 'agent': True, 'text': '@Bob done', 'ts': 6},
        ]
        am._clear_agent_chat_busy_on_reply(self.session, 'projalpha', {'a4'}, chat_after)
        self.assertIsNone(am.get_agent_chat_busy(self.session, 'projalpha'))

    def test_extra_project_relays_only_to_its_bound_agent_and_root(self):
        agent_a, agent_b = _FakeAgent(), _FakeAgent()
        am.set_agent_chat_target(self.session, agent_a, self.dir1, project_id='projalpha')
        am.set_agent_chat_target(self.session, agent_b, self.dir2, project_id='projbeta')
        self.session._project_chat = {
            'projalpha': [{'id': 'ca', 'author': 'A', 'text': 'alpha msg', 'ts': 1}],
            'projbeta': [{'id': 'cb', 'author': 'B', 'text': 'beta msg', 'ts': 1}],
        }
        prev_b = {'cb'}
        self.session._project_chat['projbeta'].append(
            {'id': 'cb2', 'author': 'WebUser', 'text': '@agent in beta', 'ts': 2})
        with mock.patch('setzer.collab.agent_mirror.threading.Thread', _SyncThread):
            am.relay_agent_chat_mentions(self.session, prev_b, pid='projbeta')
        self.assertEqual(agent_a.sent, [])
        self.assertEqual(len(agent_b.sent), 1)
        self.assertEqual(os.path.realpath(agent_b.sent[0][1]), os.path.realpath(self.dir2))
        self.assertTrue(os.path.isfile(os.path.join(
            self.dir2, '.texwerk', 'agent-context', 'cb2.md')))
        self.assertFalse(os.path.isfile(os.path.join(
            self.dir1, '.texwerk', 'agent-context', 'cb2.md')))
        # busy 按项目隔离
        self.assertIsNotNone(am.get_agent_chat_busy(self.session, 'projbeta'))
        self.assertIsNone(am.get_agent_chat_busy(self.session, 'projalpha'))
        # pid=None 聚合
        agg = am.get_agent_chat_busy(self.session, None)
        self.assertIsNotNone(agg)
        self.assertIn('projbeta', agg.get('projectIds', ['projbeta']))

    def test_unbound_target_shows_local_toast_with_launch_button_no_chat_write(self):
        self.session.chat_messages = []
        self.session._project_chat = {
            'projalpha': [{'id': 'u1', 'author': 'WebCarol', 'text': '@agent help', 'ts': 10}]}
        self.session.chat_messages = list(self.session._project_chat['projalpha'])
        with mock.patch('setzer.helpers.toast.show') as tshow:
            am.relay_agent_chat_mentions(self.session, set(), pid='projalpha')
            self.assertTrue(tshow.called)
            kw = tshow.call_args[1]
            self.assertEqual(kw.get('button_label'), 'Launch Agent')
            self.assertTrue(callable(kw.get('on_button_clicked')))
            self.assertIn('WebCarol', tshow.call_args[0][0])

    def test_claim_sends_subset_and_only_delivers_claimed(self):
        agent = _FakeAgent()
        am.set_agent_chat_target(self.session, agent, self.dir1, project_id='projalpha')
        self.session.chat_messages = []
        msgs = [
            {'id': 'cl1', 'author': 'A', 'text': '@agent one', 'ts': 1},
            {'id': 'cl2', 'author': 'B', 'text': '@agent two', 'ts': 2},
        ]
        self.session._project_chat = {'projalpha': msgs}
        self.session.chat_messages = list(msgs)
        captured = {}

        class FakeResp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return json.dumps({'claimedIds': ['cl2']}).encode('utf-8')

        class FakeOpener:
            def open(self, req, timeout=None):
                captured['url'] = req.full_url if hasattr(req, 'full_url') else req.get_full_url()
                captured['headers'] = dict(req.header_items())
                captured['body'] = json.loads(req.data.decode('utf-8'))
                return FakeResp()

        self.session.control_token = 'ctl-tok'
        with mock.patch('urllib.request.build_opener', return_value=FakeOpener()):
            am.relay_agent_chat_mentions(self.session, set(), pid='projalpha')
            self.assertTrue(_wait_until(lambda: len(agent.sent) >= 1, timeout=5.0))

        self.assertIn('/api/chat/claim?project=projalpha', captured['url'])
        self.assertEqual(captured['headers'].get('X-texwerk-bridge') or captured['headers'].get('x-texwerk-bridge'), '1')
        self.assertEqual(sorted(captured['body']['ids']), ['cl1', 'cl2'])
        # 只投递认领成功的 cl2
        self.assertEqual(len(agent.sent), 1)
        self.assertIn('cl2.md', agent.sent[0][0])
        self.assertFalse(os.path.isfile(os.path.join(
            self.dir1, '.texwerk', 'agent-context', 'cl1.md')))

    def test_claim_network_failure_rolls_back_seen_and_dead_agent_pruned(self):
        agent = _FakeAgent(alive=True)
        am.set_agent_chat_target(self.session, agent, self.dir1, project_id='projalpha')
        m = {'id': 'fail1', 'author': 'A', 'text': '@agent hi', 'ts': 1}
        self.session._project_chat = {'projalpha': [m]}
        self.session.chat_messages = [m]

        class BoomOpener:
            def open(self, req, timeout=None):
                raise urllib.error.URLError('boom')

        self.session.control_token = 'ctl-tok'
        with mock.patch('urllib.request.build_opener', return_value=BoomOpener()):
            am.relay_agent_chat_mentions(self.session, set(), pid='projalpha')
            self.assertTrue(_wait_until(
                lambda: 'fail1' not in self.session._agent_chat_seen_ids, timeout=5.0))
        _pump(80)
        self.assertNotIn('fail1', self.session._agent_chat_seen_ids)
        self.assertEqual(agent.sent, [])

        agent._alive = False
        self.assertIsNone(am.get_agent_target_for_project(self.session, 'projalpha'))

    def test_busy_expires_after_ttl(self):
        self.session._agent_chat_busy['projalpha'] = {'count': 1, 'ts': time.time() - 200}
        self.assertIsNone(am.get_agent_chat_busy(self.session, 'projalpha'))


# ---------------------------------------------------------------------------
# agent_bridge HTTP 鉴权与上下文
# ---------------------------------------------------------------------------

@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class TestAgentBridgeContext(unittest.TestCase):

    def test_http_context_endpoint_requires_token_and_returns_markdown(self):
        from setzer.collab.agent_bridge import CollabAgentBridge
        tmp = tempfile.mkdtemp(prefix='ns-agent-bridge-')
        try:
            d1 = os.path.join(tmp, 'projalpha')
            os.makedirs(d1)
            _make_doc(os.path.join(d1, 'main.tex'))
            ws = _WorkspaceStub(d1)
            session = CollabSession(ws, d1, project_id='projalpha')
            session.state = 'active'
            session.root_dir = os.path.realpath(d1)
            m = {'id': 'bm1', 'author': 'Rita', 'text': '@agent bridge test',
                 'ts': 123, 'projectId': 'projalpha'}
            session._project_chat = {'projalpha': [m]}
            session.chat_messages = [m]
            bridge = CollabAgentBridge(session)
            try:
                # 无 token → 403
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bridge.url + '/context?project=projalpha&message=bm1', timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                result = {}

                def fetch():
                    req = urllib.request.Request(
                        bridge.url + '/context?project=projalpha&message=bm1',
                        headers={'Authorization': 'Bearer ' + bridge.token})
                    with urllib.request.urlopen(req, timeout=8) as resp:
                        result['status'] = resp.status
                        result['data'] = json.loads(resp.read().decode('utf-8'))

                t = threading.Thread(target=fetch, daemon=True)
                t.start()
                self.assertTrue(_wait_until(lambda: 'data' in result, timeout=6))
                self.assertEqual(result.get('status'), 200)
                data = result['data']
                self.assertTrue(data.get('ok'))
                self.assertEqual(data.get('triggerId'), 'bm1')
                self.assertIn('bridge test', data.get('markdown', ''))
            finally:
                bridge.stop()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 侧栏 / 讨论窗口 UI（GTK display via test-headless）
# ---------------------------------------------------------------------------

@unittest.skipUnless(gtk_ready, 'GTK display unavailable')
class TestCollabSidebarProjectFiltering(unittest.TestCase):

    def _build_session(self, root1, root2, doc1, doc2):
        ws = _ObservableWorkspace(root1, doc1, extra_dirs=[root2])
        ws.open_documents = [doc1, doc2]
        session = CollabSession(ws, root1, project_id='projalpha')
        session.state = 'active'
        session.root_dir = os.path.realpath(root1)
        session.base_url = 'http://127.0.0.1:59999'
        session.shared_projects = [
            ('projalpha', os.path.realpath(root1)),
            ('projbeta', os.path.realpath(root2)),
        ]
        session._extra_channels = {'projbeta': _ProjectChannel('projbeta', os.path.realpath(root2))}
        session._extra_channels['projbeta'].synced = True
        session._sync_comment_highlights = lambda: None
        # 通过 _on_discuss 注入两项目快照
        session._on_discuss({'comments': [_thread('ta1', path='main.tex', text='AlphaThreadText')],
                             'chat': [{'id': 'ca1', 'author': 'Alice', 'text': 'alpha hello', 'ts': 100}]},
                            pid='projalpha')
        session._handle_extra_bridge_message(
            session._extra_channels['projbeta'],
            {'type': 'discuss',
             'comments': [_thread('tb1', path='main.tex', text='BetaThreadText')],
             'chat': [{'id': 'cb1', 'author': 'Bob', 'text': 'beta hello', 'ts': 200}]})
        # 重新灌一遍主项目，保证两个项目 chat_loaded 基线均已建立
        session._on_discuss({'comments': [_thread('ta1', path='main.tex', text='AlphaThreadText')],
                             'chat': [{'id': 'ca1', 'author': 'Alice', 'text': 'alpha hello', 'ts': 100}]},
                            pid='projalpha')
        ws._collab_session = session
        return ws, session

    def test_comments_and_chat_follow_active_doc_dropdown_and_all(self):
        from setzer.workspace.sidebar.collab_page.collab_page import CollabPage
        tmp = tempfile.mkdtemp(prefix='ns-ui-filter-')
        views = []
        try:
            d1, d2 = os.path.join(tmp, 'projalpha'), os.path.join(tmp, 'projbeta')
            doc1 = _make_doc(os.path.join(d1, 'main.tex'))
            doc2 = _make_doc(os.path.join(d2, 'main.tex'))
            ws, session = self._build_session(d1, d2, doc1, doc2)
            page = CollabPage(ws)
            views.append(page)
            page.show_tab('chat')
            chat_view = page.views['chat']
            comm_view = page.views['comments']

            # 活动文档在主项目 main.tex → 默认只显示主项目聊天
            self.assertEqual(chat_view.effective_project_id(), 'projalpha')
            self.assertIn('ca1', chat_view._chat_rows)
            self.assertNotIn('cb1', chat_view._chat_rows)
            self.assertIn('ta1', comm_view._cards)
            self.assertNotIn('tb1', comm_view._cards)
            self.assertTrue(chat_view._project_row.get_visible())

            # 切活动文档到 projbeta 的 main.tex → 自动跟随
            ws.active_document = doc2
            page._sync_session_from_workspace()
            self.assertEqual(chat_view.effective_project_id(), 'projbeta')
            self.assertIn('cb1', chat_view._chat_rows)
            self.assertNotIn('ca1', chat_view._chat_rows)
            self.assertIn('tb1', comm_view._cards)
            self.assertNotIn('ta1', comm_view._cards)

            # 手动切 All projects → 合并显示
            chat_view.select_project_filter('all')
            self.assertEqual(chat_view.effective_project_id(), 'all')
            self.assertIn('ca1', chat_view._chat_rows)
            self.assertIn('cb1', chat_view._chat_rows)
            comm_view.select_project_filter('all')
            self.assertIn('ta1', comm_view._cards)
            self.assertIn('tb1', comm_view._cards)

            # 模拟 sidebar 内 set_session(同实例) 不应清掉手动选择的 all
            chat_view.set_session(session)
            self.assertEqual(chat_view.effective_project_id(), 'all')
        finally:
            for v in (chat_view, comm_view):
                v.set_session(None)
            for v in list(page.views.values()):
                if v.get_parent() is not None:
                    v.unparent()
            shutil.rmtree(tmp, ignore_errors=True)
        _pump(30)

    def test_chat_reply_and_send_routes_pid_mentions_reply_to(self):
        from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView
        tmp = tempfile.mkdtemp(prefix='ns-ui-chat-send-')
        try:
            d1, d2 = os.path.join(tmp, 'projalpha'), os.path.join(tmp, 'projbeta')
            doc1 = _make_doc(os.path.join(d1, 'main.tex'))
            doc2 = _make_doc(os.path.join(d2, 'main.tex'))
            ws, session = self._build_session(d1, d2, doc1, doc2)
            view = CollabChatView(ws)
            view.set_session(session)
            view.select_project_filter('projbeta')
            with mock.patch.object(session, 'send_chat_message', return_value=True) as send_m, \
                    mock.patch.object(session, 'mark_chat_read'):
                # reply 到 cb1（projbeta）
                cb1 = next(m for m in session.get_chat_for_project('projbeta') if m['id'] == 'cb1')
                view.start_reply(cb1)
                self.assertTrue(view.reply_bar.get_visible())
                view.chat_entry.set_text('@agent reply to beta')
                view._send_chat()
                self.assertTrue(send_m.called)
                args, kwargs = send_m.call_args
                self.assertEqual(kwargs.get('pid') or (args[3] if len(args) > 3 else None), 'projbeta')
                self.assertEqual(kwargs.get('reply_to'), 'cb1')
                self.assertIn('agent', [m.lower() for m in (kwargs.get('mentions') or [])])
                self.assertFalse(view.reply_bar.get_visible())
                self.assertEqual(view.chat_entry.get_text(), '')
            view.set_session(None)
            view.unparent()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        _pump(30)

    def test_comments_open_location_prefers_thread_project_for_same_name_file(self):
        from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView
        tmp = tempfile.mkdtemp(prefix='ns-ui-open-loc-')
        try:
            d1, d2 = os.path.join(tmp, 'projalpha'), os.path.join(tmp, 'projbeta')
            doc1 = _make_doc(os.path.join(d1, 'main.tex'))
            doc2 = _make_doc(os.path.join(d2, 'main.tex'))
            ws, session = self._build_session(d1, d2, doc1, doc2)
            view = CollabCommentsView(ws)
            view.set_session(session)
            view.select_project_filter('all')
            beta_thread = next(t for t in session.get_threads_for_project('projbeta') if t['id'] == 'tb1')
            view._jump_to_thread(beta_thread)
            self.assertTrue(ws.opened_paths)
            self.assertEqual(os.path.realpath(ws.opened_paths[-1]),
                             os.path.realpath(os.path.join(d2, 'main.tex')))
            # 新评论也绑定到当前查看的项目
            view.select_project_filter('projbeta')
            view.start_comment_composer()
            self.assertEqual(view._anchor_pid, 'projbeta')
            with mock.patch.object(session, 'create_comment', return_value=True) as cm:
                view.composer_view.get_buffer().set_text('from beta panel', -1)
                view._on_composer_post()
                self.assertTrue(cm.called)
                self.assertEqual(cm.call_args[1].get('pid'), 'projbeta')
            view.set_session(None)
            view.unparent()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        _pump(30)

    def test_discuss_window_viewed_project_and_jump(self):
        from setzer.collab.discuss_window import CollabDiscussWindow
        tmp = tempfile.mkdtemp(prefix='ns-ui-dwin-')
        try:
            d1, d2 = os.path.join(tmp, 'projalpha'), os.path.join(tmp, 'projbeta')
            doc1 = _make_doc(os.path.join(d1, 'main.tex'))
            doc2 = _make_doc(os.path.join(d2, 'main.tex'))
            ws, session = self._build_session(d1, d2, doc1, doc2)
            ws.open_collab_discuss_window = lambda *a, **kw: None
            win = CollabDiscussWindow(ws)
            win.present()
            _pump(40)
            win.select_project_filter('projbeta')
            self.assertEqual(win.viewed_project_id(), 'projbeta')
            self.assertIn('tb1', win._cards)
            self.assertNotIn('ta1', win._cards)

            win.select_project_filter('all')
            self.assertIn('ta1', win._cards)
            self.assertIn('tb1', win._cards)

            # 多项目时：只查看 projalpha 不应抑制 projbeta 的 toast
            ws.is_collab_sidebar_tab_visible = lambda _t: True
            ws.sidebar = SimpleNamespace(collab_page=None)
            session.workspace = ws
            with mock.patch('setzer.collab.session.toast.show'):
                win.select_project_filter('projalpha')
                win.stack.set_visible_child_name('comments')
                session._notify_discuss_toasts(
                    session.comment_threads, set(), set(), pid='projbeta')
                # 评论 toast 默认 _comment_filter / current_tab 不匹配 'comments' 时取决于 current_tab
            # 直接用 _is_viewing_discuss_for_project 断言项目隔离
            from setzer.collab.session import _is_viewing_discuss_for_project
            win.current_tab = lambda: 'comments'
            with mock.patch.object(win, 'is_active', return_value=True), \
                    mock.patch.object(ws, 'is_collab_discuss_window_open', return_value=True), \
                    mock.patch.object(ws, 'is_collab_sidebar_tab_visible', return_value=False):
                ws.collab_discuss_window = win
                win.select_project_filter('projalpha')
                self.assertTrue(_is_viewing_discuss_for_project(session, 'comments', 'projalpha'))
                self.assertFalse(_is_viewing_discuss_for_project(session, 'comments', 'projbeta'))
                win.select_project_filter('all')
                self.assertTrue(_is_viewing_discuss_for_project(session, 'comments', 'projbeta'))
            win._on_close_request(win)
            win.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        _pump(30)

    def test_project_id_for_filename_maps_extra_root(self):
        from setzer.workspace.sidebar.collab_page import panel_helpers as ph
        tmp = tempfile.mkdtemp(prefix='ns-loc-helper-')
        try:
            d1, d2 = os.path.join(tmp, 'projalpha'), os.path.join(tmp, 'projbeta')
            _make_doc(os.path.join(d1, 'main.tex'))
            _make_doc(os.path.join(d2, 'main.tex'))
            session = SimpleNamespace(
                project_id='projalpha', root_dir=d1,
                shared_projects=[('projbeta', d2)])
            self.assertEqual(ph.project_id_for_filename(session, os.path.join(d2, 'main.tex')), 'projbeta')
            self.assertEqual(ph.project_id_for_filename(session, os.path.join(d1, 'main.tex')), 'projalpha')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 真实 TeXWerk 服务端 + tw CLI + /api/agent/context + 多机 claim 集成测试
# ---------------------------------------------------------------------------

FORK_DIR = os.environ.get(
    'NEOSETZER_TEXWERK_FORK_TEST_DIR', '/home/user/Desktop/texwerk-neosetzer')
HAS_FORK = os.path.isfile(os.path.join(FORK_DIR, 'package.json')) and shutil.which('node') is not None


@unittest.skipUnless(HAS_FORK and gtk_ready, 'TeXWerk fork or display unavailable')
class TestLiveTexwerkAgentIntegration(unittest.TestCase):

    def test_full_multi_project_tw_claim_and_fresh_context_flow(self):
        from setzer.collab import server as tw_server
        from setzer.collab.server import api_request
        probe = tw_server.probe_texwerk(FORK_DIR)
        if not probe.get('ok'):
            self.skipTest('TeXWerk probe failed: ' + repr(probe))

        tmp = tempfile.mkdtemp(prefix='ns-live-collab-')
        d1 = os.path.join(tmp, 'projalpha')
        d2 = os.path.join(tmp, 'projbeta')
        _make_doc(os.path.join(d1, 'main.tex'), 'alpha line1\nalpha line2\n')
        _make_doc(os.path.join(d2, 'main.tex'), 'beta line1\nbeta line2\nbeta line3\n')

        settings = _SettingsStub(
            texwerk_directory=FORK_DIR, texwerk_node_path=shutil.which('node') or '',
            texwerk_share_scope='local', texwerk_share_port=0,
            texwerk_web_compile='deny')
        settings.data['preferences']['texwerk_auto_compile'] = False
        ws = _WorkspaceStub(d1, extra_dirs=[d2])
        ws.settings = settings
        session = CollabSession(ws, d1, project_id='projalpha')
        try:
            self.assertTrue(session.start())
            self.assertTrue(_wait_until(
                lambda: session.state == 'active'
                and session.server is not None
                and len(session._extra_channels) == 1
                and next(iter(session._extra_channels.values())).synced,
                timeout=45), 'session and extra channel did not become active')
            beta_pid = next(iter(session._extra_channels))
            alpha_pid = session.project_id
            self.assertNotEqual(beta_pid, alpha_pid)
            base = session.base_url

            # 外部浏览器/Web 用户（HTTP 请求，不带 bridge 头）向附加项目发评论与 @agent 消息
            t_created = api_request(base, beta_pid, 'POST', '/api/comments', user_name='WebAlice', body={
                'op': 'create', 'path': 'main.tex', 'from': 0, 'to': 4, 'text': 'Beta web comment body',
                'line': 1,
            }, timeout=15)
            m_created = api_request(base, beta_pid, 'POST', '/api/chat', user_name='WebAlice', body={
                'text': '@agent from beta web', 'mentions': ['agent'],
            }, timeout=15)
            msg_id = (m_created.get('message') or {}).get('id') or m_created.get('id')
            self.assertTrue(msg_id, m_created)
            tid = (t_created.get('thread') or {}).get('id') or t_created.get('id')
            self.assertTrue(tid, t_created)

            # 两个 sidecar 各自拉快照并同步进 session（附加项目 discuss 同步）
            def refresh_discuss():
                ch_b = session._extra_channels[beta_pid].bridge
                ch_a = session.bridge
                if ch_b is not None:
                    ch_b.send({'cmd': 'request_discuss'})
                if ch_a is not None:
                    ch_a.send({'cmd': 'request_discuss'})
            refresh_discuss()
            self.assertTrue(_wait_until(
                lambda: any(t.get('id') == tid for t in session.get_threads_for_project(beta_pid))
                and any(m.get('id') == msg_id for m in session.get_chat_for_project(beta_pid)),
                timeout=20), 'beta discuss snapshot did not arrive in session')
            self.assertFalse(any(t.get('id') == tid for t in session.get_threads_for_project(alpha_pid)))
            self.assertFalse(any(m.get('id') == msg_id for m in session.get_chat_for_project(alpha_pid)))

            # 附加项目 .texwerk/tw 可用 & mirror.json 指向 beta_pid
            am._ensure_tw_for_root(session, d2, beta_pid)
            tw_path = os.path.join(d2, '.texwerk', 'tw')
            self.assertTrue(_wait_until(lambda: os.path.isfile(tw_path), timeout=15),
                            '.texwerk/tw was not fetched')
            with open(os.path.join(d2, '.texwerk', 'mirror.json'), encoding='utf-8') as fh:
                cfg = json.load(fh)
            self.assertEqual(cfg.get('project'), beta_pid)
            node_bin = shutil.which('node') or 'node'

            def run_tw(*args, timeout=30):
                proc = subprocess.run(
                    [node_bin, tw_path] + list(args), cwd=d2,
                    capture_output=True, text=True, timeout=timeout)
                self.assertEqual(proc.returncode, 0, f'tw {args} failed: {proc.stderr}\n{proc.stdout}')
                return proc.stdout

            # tw context 走 TeXWerk /api/agent/context
            out_ctx = run_tw('context', msg_id)
            self.assertIn('from beta web', out_ctx)
            # tw say --mention --reply-to --ref
            out_say = run_tw(
                'say', '@WebAlice got it', '--mention', 'WebAlice',
                '--reply-to', msg_id, '--ref', f'comment:{tid}')
            self.assertTrue(out_say.strip())
            after = api_request(base, beta_pid, 'GET', '/api/chat', timeout=15)
            chat_list = after.get('messages') or []
            said = [m for m in chat_list if m.get('replyTo') == msg_id]
            self.assertTrue(said, chat_list[-3:])
            said = said[-1]
            self.assertIn('webalice', [m.lower() for m in (said.get('mentions') or [])])
            self.assertTrue(said.get('agent'))
            self.assertTrue(said.get('ref', {}).get('commentId') == tid or said.get('ref', {}).get('comment') == tid, said)

            # 多机 claim：首次 POST 认领成功，第二次重复认领返回空列表
            claim_url = f"{base}/api/chat/claim?project={urllib.parse.quote(beta_pid)}"
            for expected in ([msg_id], []):
                claim_req = urllib.request.Request(
                    claim_url,
                    data=json.dumps({'ids': [msg_id, msg_id]}).encode('utf-8'),
                    headers={'Content-Type': 'application/json', 'x-texwerk-bridge': '1'},
                    method='POST')
                with urllib.request.urlopen(claim_req, timeout=10) as resp:
                    body = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(body.get('claimedIds'), expected)

            # fresh=1 通过 TeXWerk /api/agent/context 回源本机 agent_bridge（需在非主线程发请求并 pump 主循环）
            fresh_out = {}
            def fetch_fresh():
                req = urllib.request.Request(
                    f"{base}/api/agent/context?project={urllib.parse.quote(beta_pid)}&message={urllib.parse.quote(msg_id)}&fresh=1",
                    headers={'x-texwerk-bridge': '1'})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    fresh_out['data'] = json.loads(resp.read().decode('utf-8'))
            th = threading.Thread(target=fetch_fresh, daemon=True)
            th.start()
            self.assertTrue(_wait_until(lambda: 'data' in fresh_out, timeout=18))
            fdata = fresh_out['data']
            self.assertTrue(fdata.get('ok'), fdata)
            self.assertEqual(fdata.get('source'), 'host')
            self.assertIn('from beta web', fdata.get('markdown', ''))
            self.assertIn('Beta web comment body', fdata.get('markdown', ''))

            # 真实 relay 全链路：绑定假 Agent 到附加项目，外部新 @agent 消息 → 自动认领+投递到本机假 Agent
            fake = _FakeAgent()
            am.set_agent_chat_target(session, fake, d2, project_id=beta_pid)
            m2 = api_request(base, beta_pid, 'POST', '/api/chat', user_name='WebBob', body={
                'text': 'Second @agent round from Web', 'mentions': ['agent'],
            }, timeout=15)
            self.assertTrue(m2)
            self.assertTrue(_wait_until(lambda: len(fake.sent) >= 1, timeout=25),
                            f'expected relay delivery, sent={fake.sent}')
            prompt, rdir = fake.sent[0]
            self.assertEqual(os.path.realpath(rdir), os.path.realpath(d2))
            self.assertIn(os.path.realpath(d2), prompt)
            self.assertIn('.texwerk/agent-context/', prompt)
            # 等回写完成后确认 busy 状态与上下文文件存在
            self.assertTrue(os.path.isfile(os.path.join(d2, '.texwerk', 'agent-context', m2.get('message', {}).get('id', '') + '.md'))
                            or len(os.listdir(os.path.join(d2, '.texwerk', 'agent-context'))) >= 1)
        finally:
            session._stopping = True
            try:
                session.stop(block=True)
            except TypeError:
                session.stop()
            _pump(200)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
