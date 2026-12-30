#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''本地 Agent / 编辑器目录镜像逻辑、子进程管理与原生弹窗测试。'''

import builtins
import os
import pty
import select
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from setzer.ai_fix import presets
import io
import json
import stat

from setzer.collab.agent_mirror import (
    LocalMirrorManager, build_remote_command, direct_agent_guide,
    default_mirror_folder, default_mirror_root, launch_direct_collab_agent,
    mirror_folder_name, origin_of, relay_agent_chat_mentions,
    session_url_for_mirror)


def _gtk_available():
    try:
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Gdk', '4.0')
        from gi.repository import Gdk, Gtk
        Gtk.init_check()
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


GTK_AVAILABLE = _gtk_available()

if GTK_AVAILABLE:
    gi = __import__('gi')
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, GLib, Gtk


def _pump(seconds=0.25):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


def session_root(dialog):
    return dialog._session.root_dir


def _all_buttons(widget):
    found = []
    if isinstance(widget, Gtk.Button):
        found.append(widget)
    child = widget.get_first_child()
    while child is not None:
        found.extend(_all_buttons(child))
        child = child.get_next_sibling()
    return found


class MirrorNamingAndCommandTest(unittest.TestCase):

    def test_folder_name_keeps_unicode_and_never_collapses_to_dash(self):
        self.assertEqual(mirror_folder_name('示例项目'), '示例项目')
        self.assertEqual(mirror_folder_name('论文 v2'), '论文-v2')
        self.assertEqual(mirror_folder_name('My Paper (2026)'), 'My-Paper-2026')
        self.assertEqual(mirror_folder_name('---'), 'project')
        self.assertEqual(mirror_folder_name('✨🎉'), 'project')
        self.assertEqual(mirror_folder_name(''), 'project')
        self.assertEqual(mirror_folder_name(None), 'project')
        self.assertEqual(mirror_folder_name('../../etc'), 'etc')

    def test_default_mirror_folder_auto_derived_and_collision_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {'XDG_CACHE_HOME': tmp}
            with mock.patch.dict(os.environ, env):
                root = default_mirror_root(flatpak=False)
                self.assertEqual(root, os.path.join(tmp, 'neosetzer', 'collab-mirrors'))
                url_a = 'http://192.168.1.2:5000/?project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE'
                folder_a = default_mirror_folder('示例项目', url_a)
                self.assertTrue(folder_a.endswith(os.path.join('collab-mirrors', '示例项目')))
                # 同名但属于另一个会话源站时自动加短后缀，不互相覆盖。
                os.makedirs(os.path.join(folder_a, '.texwerk'))
                with open(os.path.join(folder_a, '.texwerk', 'mirror.json'), 'w') as fh:
                    fh.write('{"origin": "http://192.168.1.2:5000"}')
                url_b = 'http://192.168.9.9:5000/?project=x'
                folder_b = default_mirror_folder('示例项目', url_b)
                self.assertNotEqual(folder_a, folder_b)
                self.assertTrue(folder_b.startswith(folder_a + '-'))
                self.assertEqual(default_mirror_folder('示例项目', url_a), folder_a)

        # Flatpak 下落在宿主可见的下载目录隐藏子目录，而不是沙盒私有 cache。
        self.assertTrue(default_mirror_root(flatpak=True).endswith('.neosetzer-collab'))

    def test_direct_agent_guide_documents_bare_start_and_chat(self):
        for policy in ('auto', 'ask', 'deny'):
            guide = direct_agent_guide('示例项目', 'http://127.0.0.1:54149', 'Sam', policy)
            self.assertIn('original project directory', guide)
            self.assertIn('no mirror folder', guide)
            self.assertIn('started bare (no startup prompt)', guide)
            self.assertIn(policy, guide)
            self.assertIn('tw say', guide)
            self.assertIn('chat --wait', guide)
            self.assertIn('@agent', guide)

    def test_origin_and_session_url(self):
        share = 'http://192.168.31.107:54149/?project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE'
        self.assertEqual(origin_of(share), 'http://192.168.31.107:54149')
        url = session_url_for_mirror(
            'http://127.0.0.1:54149', '示例项目', user_name='Sam Li')
        self.assertEqual(
            url,
            'http://127.0.0.1:54149/?project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE&name=Sam%20Li')

    def test_remote_command_quotes_urls_and_folder(self):
        share = 'http://192.168.31.107:54149/?project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE'
        cmd = build_remote_command(share, '示例项目', user_name='Sam Li')
        self.assertIn('curl -fsSL http://192.168.31.107:54149/texwerk-connect.mjs -o texwerk-connect.mjs', cmd)
        self.assertIn('node texwerk-connect.mjs', cmd)
        self.assertIn('project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE', cmd)
        self.assertIn('&name=Sam%20Li', cmd)
        self.assertTrue(cmd.endswith("'示例项目'") or cmd.endswith('示例项目'))
        self.assertNotIn(" './-'", cmd)


class LocalMirrorManagerTest(unittest.TestCase):

    def test_start_status_readiness_stop_lifecycle_with_stub_node(self):
        with tempfile.TemporaryDirectory() as root:
            texwerk_dir = os.path.join(root, 'texwerk')
            os.makedirs(os.path.join(texwerk_dir, 'dist'))
            script = os.path.join(texwerk_dir, 'dist', 'texwerk-connect.mjs')
            with open(script, 'w', encoding='utf-8') as fh:
                fh.write('// stub bridge\n')
            node_bin = os.path.join(root, 'fake-node')
            argv_file = os.path.join(root, 'argv.txt')
            with open(node_bin, 'w', encoding='utf-8') as fh:
                fh.write('#!/bin/sh\nprintf "%s\\n" "$@" > "{}"\nexec sleep 30\n'.format(argv_file))
            os.chmod(node_bin, 0o755)

            manager = LocalMirrorManager()
            target = os.path.join(root, 'mirror-out')
            session_url = 'http://127.0.0.1:54149/?project=p'

            res_missing = manager.start(target, os.path.join(root, 'no-tw'), node_bin, session_url)
            self.assertFalse(res_missing['ok'])
            self.assertEqual(res_missing['error'], 'bridge_missing')

            res_nonode = manager.start(target, texwerk_dir, os.path.join(root, 'no-node'), session_url)
            self.assertFalse(res_nonode['ok'])
            self.assertEqual(res_nonode['error'], 'node_missing')

            with mock.patch.object(sys.modules['setzer.collab.agent_mirror'].sandbox,
                                   'is_flatpak', return_value=False):
                started = manager.start(target, texwerk_dir, node_bin, session_url)
            self.assertTrue(started['ok'], started)
            try:
                st = manager.status(target)
                self.assertTrue(st['running'])
                self.assertEqual(st['pid'], started['pid'])
                again = manager.start(target, texwerk_dir, node_bin, 'http://127.0.0.1:1')
                self.assertFalse(again['ok'])
                self.assertEqual(again['error'], 'already_running')

                for _ in range(30):
                    if os.path.isfile(argv_file):
                        break
                    time.sleep(0.05)
                with open(argv_file, encoding='utf-8') as fh:
                    lines = fh.read().splitlines()
                copied_script = os.path.join(target, '.texwerk', 'texwerk-connect.mjs')
                self.assertEqual(lines, [copied_script, session_url, target])
                self.assertTrue(os.path.isfile(copied_script))
                with open(copied_script, encoding='utf-8') as fh:
                    self.assertEqual(fh.read(), '// stub bridge\n')

                # 未首轮同步完成前不算 ready；写出辅助文件与日志后变为 ready。
                self.assertFalse(manager.is_ready(target))
                with open(os.path.join(target, '.texwerk', 'AGENT.md'), 'w') as fh:
                    fh.write('guide')
                with open(os.path.join(target, '.texwerk', 'tw'), 'w') as fh:
                    fh.write('tw')
                time.sleep(0.05)
                self.assertFalse(manager.is_ready(target))
                with open(os.path.join(target, '.texwerk', 'mirror.log'), 'a') as fh:
                    fh.write('in sync: 2 text file(s), 0 other file(s)\n')
                self.assertTrue(manager.is_ready(target))

                # 按会话停止只停属于该会话的镜像。
                self.assertEqual(manager.stop_for_session('http://other:1/'), 0)
                self.assertEqual(manager.stop_for_session(session_url), 1)
            finally:
                manager.stop(target)
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and manager.status(target)['running']:
                time.sleep(0.1)
            self.assertFalse(manager.status(target)['running'])
            self.assertEqual(manager.status(target)['log_tail'], '')


class _FakeMirrorManager:
    def __init__(self, ready=True):
        self.ready = ready
        self.running = False
        self.started_with = None
        self.stopped = []

    def normalize_folder(self, folder):
        return os.path.abspath(os.path.expanduser(folder))

    def start(self, folder, texwerk_dir, node_path, session_url):
        self.started_with = (folder, texwerk_dir, node_path, session_url)
        self.running = True
        return {'ok': True, 'pid': 4242}

    def status(self, folder):
        return {'running': self.running, 'pid': 4242 if self.running else None,
                'returncode': None if self.running else 0,
                'stopping': False, 'log_tail': ''}

    def is_ready(self, folder):
        return self.running and self.ready

    def stop(self, folder):
        self.stopped.append(folder)
        self.running = False
        return True

    def stop_for_session(self, url):
        self.running = False
        return 0


class _FakeAgentSession:
    def __init__(self):
        self.sent = []
        self.alive = True

    def is_alive(self):
        return self.alive

    def tool_switch_conflict(self):
        return None

    def send(self, prompt, cwd):
        self.sent.append((prompt, cwd))
        return (True, None)


class _FakeWorkspace:
    def __init__(self, settings, sidebar_open=False):
        self.settings = settings
        self.show_symbols = sidebar_open
        self.show_document_structure = False
        self.show_ai_agent = sidebar_open
        self.show_git = False
        self.requested_cwds = []
        self.agent_session = _FakeAgentSession()
        self.set_ai_calls = []
        self.revealed = 0
        self.popped_out = 0

    def get_agent_session(self, cwd):
        self.requested_cwds.append(cwd)
        return self.agent_session

    def set_show_ai_agent(self, val):
        self.set_ai_calls.append(val)

    def reveal_agent_terminal(self):
        self.revealed += 1

    def pop_out_agent_terminal(self):
        self.popped_out += 1


@unittest.skipUnless(GTK_AVAILABLE, 'GTK display not available')
class AgentMirrorDialogTest(unittest.TestCase):

    def setUp(self):
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text

    def tearDown(self):
        if self._orig_gettext is None:
            if hasattr(builtins, '_'):
                del builtins._
        else:
            builtins._ = self._orig_gettext

    def _make_session(self, policy='ask'):
        class FakeSettings:
            def get_value(self, section, key):
                values = {
                    'texwerk_directory': '/tmp/texwerk-dir',
                    'texwerk_node_path': '',
                    'ai_fix_tools': presets.default_tools(),
                    'ai_fix_active_tool': 'claude',
                    'ai_fix_embedded_terminal': True,
                    'ai_fix_terminal_cmd': '',
                }
                return values.get(key, '')

        return SimpleNamespace(
            project_id='示例项目',
            user_name='Sam',
            share_url='http://192.168.31.107:54149/?project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE',
            base_url='http://127.0.0.1:54149',
            web_compile_policy=policy,
            settings=FakeSettings(),
            state='active',
            root_dir=tempfile.mkdtemp(prefix='agent-direct-root-'),
            _listeners=[],
            connect_listener=lambda cb: None,
            disconnect_listener=lambda cb: None,
        )

    def test_dialog_structure_tooltips_and_policy_text(self):
        from setzer.collab.agent_mirror_dialog import AgentMirrorDialog
        win = Gtk.Window()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {'XDG_CACHE_HOME': tmp}):
                manager = _FakeMirrorManager()
                try:
                    dialog = AgentMirrorDialog(win, self._make_session('ask'), manager=manager)
                    self.assertTrue(dialog.command.startswith('curl -fsSL http://192.168.31.107:54149/texwerk-connect.mjs'))
                    self.assertIn('project=%E7%A4%BA%E4%BE%8B%E9%A1%B9%E7%9B%AE', dialog.command)
                    self.assertTrue(dialog.local_session_url.startswith('http://127.0.0.1:54149/'))
                    self.assertTrue(dialog.selected_folder().endswith('示例项目'))
                    self.assertTrue(dialog.selected_folder().startswith(tmp))
                    self.assertEqual(dialog.launch_agent_button.get_label(), 'Launch Agent')
                    self.assertIn('suggested-action', dialog.launch_agent_button.get_css_classes())
                    self.assertEqual(dialog.start_local_button.get_label(), 'Start Mirror Only')
                    self.assertIsInstance(dialog.expander_row, Adw.ExpanderRow)
                    self.assertFalse(dialog.expander_row.get_expanded())
                    self.assertFalse(dialog.stop_mirror_button.get_sensitive())
                    self.assertFalse(dialog.stop_mirror_button.get_visible())
                    self.assertEqual(dialog.mirror_info_row.get_subtitle(), session_root(dialog))
                    self.assertTrue(dialog.start_local_button.get_sensitive())
                    self.assertIn('approval', dialog.notes_label.get_label())
                    with mock.patch('setzer.collab.agent_mirror_dialog.agent_runner.check_tool_available', return_value=False):
                        dialog._refresh_tool_row()
                        self.assertFalse(dialog.launch_agent_button.get_sensitive())
                        self.assertTrue(dialog.open_prefs_button.get_visible())
                    dialog._refresh_tool_row()
                    for btn in _all_buttons(dialog):
                        self.assertTrue(btn.get_tooltip_text(), f'button missing tooltip: {btn.get_label()}')

                    dialog.present(win)
                    _pump(0.2)
                    dialog.close()
                    _pump(0.2)
                finally:
                    import shutil
                    shutil.rmtree(dialog._session.root_dir, ignore_errors=True)
        win.destroy()

    def test_one_click_launch_works_directly_in_project_folder_without_mirror(self):
        from setzer.collab.agent_mirror_dialog import AgentMirrorDialog
        win = Gtk.Window()
        win.present()
        _pump(0.1)
        try:
            for sidebar_open in (False, True):
                session = self._make_session('auto')
                manager = _FakeMirrorManager(ready=True)
                ws = _FakeWorkspace(session.settings, sidebar_open=sidebar_open)
                sent = []
                tw_bytes = b'#!/usr/bin/env node\n// tw helper\n'

                class FakeResp(io.BytesIO):
                    pass

                with mock.patch('urllib.request.urlopen', return_value=FakeResp(tw_bytes)) as mock_open, \
                     mock.patch('setzer.ai_fix.agent_runner.check_tool_available', return_value=True), \
                     mock.patch('setzer.ai_fix.agent_session.VTE_AVAILABLE', True), \
                     mock.patch('setzer.ai_fix.agent_sessions.ensure_started_with_tool_confirmation') as start_mock:
                    def fake_start(sess, cwd, on_done=None):
                        # 签名即不含 prompt：启动阶段绝不向 TUI 注入预置提示词。
                        sent.append((sess, cwd))
                        on_done(True, None, sess)
                    start_mock.side_effect = fake_start

                    dialog = AgentMirrorDialog(win, session, workspace=ws, manager=manager)
                    dialog.present(win)
                    _pump(0.1)
                    dialog._on_launch_agent_clicked(None)
                    _pump(0.5)

                    self.assertEqual(len(sent), 1, 'expected one bare start of AgentSession')
                    # cwd 是原项目目录，不是任何镜像目录。
                    self.assertEqual(sent[0][1], session.root_dir)
                    self.assertEqual(ws.requested_cwds, [session.root_dir])
                    # 启动后 Agent 输入队列为空（没有预置提示词、也没有自动打招呼）。
                    self.assertEqual(ws.agent_session.sent, [])
                    # 从未启动任何镜像进程，也没有复制项目文件。
                    self.assertIsNone(manager.started_with)
                    # 只在已有 .texwerk 内写入 tw / mirror.json / AGENT.md。
                    meta = os.path.join(session.root_dir, '.texwerk')
                    tw_path = os.path.join(meta, 'tw')
                    self.assertTrue(os.path.isfile(tw_path))
                    self.assertTrue(os.stat(tw_path).st_mode & stat.S_IXUSR)
                    with open(os.path.join(meta, 'mirror.json'), encoding='utf-8') as fh:
                        cfg = json.load(fh)
                    self.assertEqual(cfg['origin'], 'http://127.0.0.1:54149')
                    self.assertEqual(cfg['project'], '示例项目')
                    with open(os.path.join(meta, 'AGENT.md'), encoding='utf-8') as fh:
                        guide = fh.read()
                    self.assertIn('original project directory', guide)
                    self.assertIn('auto', guide)
                    self.assertTrue(mock_open.called)
                    # 顶层只新增 .texwerk，没有把项目复制到别的目录。
                    self.assertEqual(os.listdir(session.root_dir), ['.texwerk'])
                    if sidebar_open:
                        self.assertEqual(ws.set_ai_calls, [True])
                        self.assertEqual(ws.revealed, 1)
                        self.assertEqual(ws.popped_out, 0)
                    else:
                        self.assertEqual(ws.popped_out, 1)
                        self.assertEqual(ws.revealed, 0)
                    self.assertFalse(dialog._launching)
                    self.assertFalse(dialog.get_mapped())
                import shutil
                shutil.rmtree(session.root_dir, ignore_errors=True)
        finally:
            win.destroy()

    def test_chat_agent_mentions_relay_only_new_human_mentions(self):
        session = self._make_session('auto')
        session.chat_messages = [{'id': 'old', 'author': 'Ann', 'text': '@agent old', 'mentions': ['agent']}]
        agent_sess = _FakeAgentSession()
        from setzer.collab.agent_mirror import set_agent_chat_target
        set_agent_chat_target(session, agent_sess, session.root_dir)

        # 旧消息不补发；新 @agent 人类消息投递一次。
        session.chat_messages = session.chat_messages + [
            {'id': 'm1', 'author': 'Ann', 'text': '@agent please fix intro', 'mentions': ['agent']},
            {'id': 'm2', 'author': 'Bob', 'text': 'unrelated @mention', 'mentions': []},
            {'id': 'm3', 'author': 'Sam · agent', 'agent': True, 'text': 'reply', 'mentions': []},
        ]
        relay_agent_chat_mentions(session, prev_chat_ids={'old'})
        self.assertEqual(len(agent_sess.sent), 1)
        self.assertIn('please fix intro', agent_sess.sent[0][0])
        self.assertIn('tw say', agent_sess.sent[0][0])
        self.assertEqual(agent_sess.sent[0][1], session.root_dir)

        # 下一次快照同一条消息不重复转发；agent 自己发的消息不回流。
        session.chat_messages.append(
            {'id': 'm4', 'author': 'Sam · agent', 'agent': True, 'text': '@agent self', 'mentions': ['agent']})
        relay_agent_chat_mentions(session, prev_chat_ids={'old', 'm1', 'm2', 'm3'})
        self.assertEqual(len(agent_sess.sent), 1)

        # Agent 终端退出后不再投递。
        agent_sess.alive = False
        session.chat_messages.append(
            {'id': 'm5', 'author': 'Ann', 'text': '@agent after exit', 'mentions': ['agent']})
        relay_agent_chat_mentions(session, prev_chat_ids={'m1', 'm2', 'm3', 'm4'})
        self.assertEqual(len(agent_sess.sent), 1)
        import shutil
        shutil.rmtree(session.root_dir, ignore_errors=True)

    def test_collab_session_on_discuss_hooks_agent_chat_relay(self):
        from types import MethodType
        from setzer.collab.session import CollabSession
        session = self._make_session('auto')
        agent_sess = _FakeAgentSession()
        session._stopping = False
        session.comment_threads = []
        session.chat_messages = [{'id': 'old', 'author': 'Ann', 'text': '@agent old', 'mentions': ['agent']}]
        session._chat_initial_loaded = True
        session._chat_read_marker = ('old', 0)
        session.open_comment_count = 0
        session.unread_chat_count = 0
        session.unread_mention_count = 0
        session._sync_comment_highlights = lambda: None
        session._notify_listeners = lambda: None
        session._notify_discuss_toasts = lambda *a: None
        session._recompute_chat_unread = MethodType(lambda self: None, session)
        session._agent_chat_target = (agent_sess, session.root_dir)
        session._agent_chat_seen_ids = set()
        on_discuss = MethodType(CollabSession._on_discuss, session)

        # 已见过的 old 不重发；新的 m1 @agent 才投递。
        on_discuss({'type': 'discuss', 'comments': [], 'chat': session.chat_messages + [
            {'id': 'm1', 'author': 'Ann', 'text': '@agent hello from chat', 'mentions': ['agent'], 'ts': 1},
        ]})
        self.assertEqual(len(agent_sess.sent), 1)
        self.assertIn('hello from chat', agent_sess.sent[0][0])
        import shutil
        shutil.rmtree(session.root_dir, ignore_errors=True)

    def test_external_pty_launch_and_chat_relay_end_to_end(self):
        import shutil

        tmp = tempfile.mkdtemp(prefix='ns-pty-e2e-')
        log_path = os.path.join(tmp, 'agent-inbox.log')
        fake_agent = os.path.join(tmp, 'fake_agent')
        with open(fake_agent, 'w', encoding='utf-8') as fh:
            fh.write(
                '#!/usr/bin/python3\n'
                'import os, select, tty\n'
                'tty.setraw(0)\n'
                'buf = bytearray()\n'
                'os.write(1, b"FAKE_AGENT_READY\\r\\n")\n'
                'log_path = os.environ["FAKE_AGENT_LOG"]\n'
                'while True:\n'
                '    r, _, _ = select.select([0], [], [], 0.5)\n'
                '    if not r:\n'
                '        continue\n'
                '    data = os.read(0, 65536)\n'
                '    if not data:\n'
                '        break\n'
                '    buf.extend(data)\n'
                '    while b"\\r" in buf:\n'
                '        idx = buf.index(b"\\r")\n'
                '        line = bytes(buf[:idx]).decode("utf-8", "replace")\n'
                '        del buf[:idx + 1]\n'
                '        line = line.replace("\\x1b[200~", "").replace("\\x1b[201~", "")\n'
                '        with open(log_path, "a", encoding="utf-8") as out:\n'
                '            out.write("SUBMIT:" + line + "\\n")\n'
                '        os.write(1, b"SUBMITTED_LINE\\r\\n")\n')
        os.chmod(fake_agent, 0o755)

        session = self._make_session('auto')
        root_real = os.path.realpath(session.root_dir)
        real_settings = session.settings

        class NoEmbedSettings:
            def get_value(self, section, key):
                if key == 'ai_fix_embedded_terminal':
                    return False
                return real_settings.get_value(section, key)
        session.settings = NoEmbedSettings()

        term_master, term_slave = pty.openpty()
        attach_procs = []

        def fake_launch_in_terminal(argv, cwd, terminal_cmd=None):
            proc = subprocess.Popen(
                argv, cwd=cwd, stdin=term_slave, stdout=term_slave,
                stderr=term_slave, close_fds=True)
            attach_procs.append(proc)
            return (True, None)

        def read_term_until(marker, timeout=6.0):
            got = bytearray()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                r, _, _ = select.select([term_master], [], [], 0.2)
                if r:
                    try:
                        chunk = os.read(term_master, 65536)
                    except OSError:
                        break
                    got.extend(chunk)
                    if marker in got:
                        return bytes(got)
            return bytes(got)

        session.chat_messages = []
        try:
            with mock.patch.dict(os.environ, {'FAKE_AGENT_LOG': log_path}), \
                 mock.patch('setzer.ai_fix.agent_runner.check_tool_available', return_value=True), \
                 mock.patch('setzer.ai_fix.agent_runner._which_on_host', return_value=fake_agent), \
                 mock.patch('setzer.ai_fix.agent_runner.launch_argv_in_terminal', side_effect=fake_launch_in_terminal), \
                 mock.patch('urllib.request.urlopen', return_value=io.BytesIO(b'#!/usr/bin/env node\n')):
                results = []
                launch_direct_collab_agent(
                    session, workspace=None,
                    on_done=lambda ok, msg, info: results.append((ok, msg, info)))
                self.assertTrue(results and results[0][0], results)
                self.assertTrue(results[0][2]['chat_relay'])
                self.assertTrue(results[0][2]['terminal'] == 'external')
                self.assertTrue(os.path.isfile(os.path.join(root_real, '.texwerk', 'agent_pty.py')))

                # 1. 外部终端窗口（attach 客户端）能看到 Agent 输出。
                screen = read_term_until(b'FAKE_AGENT_READY')
                self.assertIn(b'FAKE_AGENT_READY', screen)

                # 2. 启动后没有任何预置提示词投递给 Agent。
                time.sleep(0.4)
                self.assertFalse(os.path.exists(log_path), 'startup must not inject a prompt')

                # 3. 用户直接在外部终端窗口打字也能原样到达 Agent。
                os.write(term_master, 'typed-in-window\r'.encode('utf-8'))
                deadline = time.monotonic() + 5
                logged = ''
                while time.monotonic() < deadline:
                    if os.path.exists(log_path):
                        with open(log_path, encoding='utf-8') as fh:
                            logged = fh.read()
                        if 'typed-in-window' in logged:
                            break
                    time.sleep(0.1)
                self.assertIn('SUBMIT:typed-in-window', logged)

                # 4. Chat 中新的 @agent 消息经 relay_agent_chat_mentions 到达同一个 Agent。
                session.chat_messages = [
                    {'id': 'c1', 'author': 'Ann', 'text': '@agent change title color',
                     'mentions': ['agent']},
                ]
                relay_agent_chat_mentions(session, prev_chat_ids=set())
                deadline = time.monotonic() + 5
                logged = ''
                while time.monotonic() < deadline:
                    with open(log_path, encoding='utf-8') as fh:
                        logged = fh.read()
                    if 'change title color' in logged:
                        break
                    time.sleep(0.1)
                self.assertIn('change title color', logged)
                self.assertIn('tw say', logged)
                # 同一条消息在后续快照不重复投递。
                relay_agent_chat_mentions(session, prev_chat_ids=set())
                time.sleep(0.4)
                with open(log_path, encoding='utf-8') as fh:
                    self.assertEqual(fh.read().count('change title color'), 1)
        finally:
            pty_sess = getattr(session, '_agent_pty_session', None)
            if pty_sess is not None:
                pty_sess.stop()
            for p in attach_procs:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=3)
                    except Exception:
                        p.kill()
            for fd in (term_master, term_slave):
                try:
                    os.close(fd)
                except OSError:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(session.root_dir, ignore_errors=True)

    def test_missing_tool_blocks_launch_and_offers_preferences(self):
        from setzer.collab import agent_mirror_dialog as dlg_mod
        from setzer.collab.agent_mirror_dialog import AgentMirrorDialog
        win = Gtk.Window()
        with mock.patch.object(dlg_mod.agent_runner, 'check_tool_available', return_value=False):
            dialog = AgentMirrorDialog(win, self._make_session('ask'), manager=_FakeMirrorManager())
            self.assertFalse(dialog.launch_agent_button.get_sensitive())
            self.assertTrue(dialog.open_prefs_button.get_visible())
            self.assertIn('Preferences', dialog.tool_row.get_subtitle())
        win.destroy()

    def test_share_controller_entry_button_presents_dialog(self):
        from setzer.collab.ui import CollabHeaderController
        from setzer.collab import agent_mirror_dialog
        ctrl = CollabHeaderController.__new__(CollabHeaderController)
        win = Gtk.Window()
        ws = SimpleNamespace()
        ctrl.dialog = SimpleNamespace(main_window=win)
        ctrl.workspace = ws
        ctrl._observed_session = self._make_session('auto')
        captured = []
        try:
            class FakeDialog:
                def __init__(self, main_window, session, workspace=None):
                    captured.append((main_window, session, workspace))

                def present(self, parent):
                    self.parent = parent

            with mock.patch.object(agent_mirror_dialog, 'AgentMirrorDialog', FakeDialog):
                ctrl._on_open_agent_mirror_clicked(None)
            self.assertEqual(captured, [(win, ctrl._observed_session, ws)])
        finally:
            win.destroy()


class MultiProjectAgentRelayTests(unittest.TestCase):
    '''多项目 Chat `@agent` 转发：项目隔离、失败 toast 带项目前缀并按项目节流。'''

    def _session(self, dir1, dir2):
        return SimpleNamespace(
            state='active',
            project_id='proj-a',
            root_dir=dir1,
            _extra_channels={'proj-b': SimpleNamespace(root_dir=dir2)},
            shared_projects=[
                {'id': 'proj-a', 'name': '论文初稿'},
                {'id': 'proj-b', 'name': '开题报告'},
            ],
            project_directories=[dir1, dir2],
            _agent_chat_target=None,
            _agent_chat_targets={},
            _agent_chat_seen_ids=set(),
            chat_messages=[],
        )

    def _agent(self):
        agent = SimpleNamespace(sent=[])
        agent.is_alive = lambda: True

        def send(prompt, cwd):
            agent.sent.append((prompt, cwd))
            return True, ''

        agent.send = send
        return agent

    def test_relay_scoped_to_project_and_error_toast_throttled(self):
        from unittest import mock
        from setzer.collab import agent_mirror

        with tempfile.TemporaryDirectory() as tmp:
            dir1 = os.path.join(tmp, 'p1')
            dir2 = os.path.join(tmp, 'p2')
            os.makedirs(dir1)
            os.makedirs(dir2)
            session = self._session(dir1, dir2)
            agent1, agent2 = self._agent(), self._agent()
            session._agent_chat_targets = {
                'proj-a': (agent1, dir1),
                'proj-b': (agent2, dir2),
            }
            session._agent_chat_target = (agent2, dir2)
            session.chat_messages = [
                {'id': 'm1', '_project_id': 'proj-b', 'author': 'U',
                 'text': '@agent from B', 'mentions': ['agent']},
            ]
            agent_mirror.relay_agent_chat_mentions(session, set(), project_id='proj-b')
            self.assertEqual(len(agent1.sent), 0)
            self.assertEqual(len(agent2.sent), 1)

            # 失败 toast：带项目名前缀，5 秒内同项目同内容只弹一次，不同项目互不节流。
            shown = []
            with mock.patch('gi.repository.GLib.idle_add', side_effect=lambda fn, *a: fn()), \
                    mock.patch('gi.repository.Adw.Toast.new', side_effect=lambda s: s), \
                    mock.patch('setzer.app.service_locator.ServiceLocator.get_main_window',
                               return_value=SimpleNamespace(
                                   toast_overlay=SimpleNamespace(
                                       add_toast=lambda t: shown.append(t)))):
                agent_mirror._notify_agent_chat_error(session, 'fail A', project_id='proj-a')
                agent_mirror._notify_agent_chat_error(session, 'fail A', project_id='proj-a')
                agent_mirror._notify_agent_chat_error(session, 'fail A', project_id='proj-b')
            self.assertEqual(len(session._agent_chat_error_throttle), 2)
            self.assertEqual(len(shown), 2)
            self.assertIn('[proj-a] fail A', shown[0])
            self.assertIn('[proj-b] fail A', shown[1])


class BwrapAgentBridgeEnvTest(unittest.TestCase):

    def test_agent_bridge_token_passed_via_setenv_not_positional(self):
        from setzer.collab.server import build_bwrap_argv
        argv = build_bwrap_argv(
            '/usr/bin/bwrap', '/usr/bin/node', '/tmp/tw', '/tmp/proj', 'proj',
            '/tmp/ns-root', '127.0.0.1', 59999,
            external_compile=True, control_token='ctrl-tok',
            agent_bridge_url='http://127.0.0.1:40001/collab-agent',
            agent_bridge_token='agent-tok-123')
        pairs = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == '--setenv']
        env_map = dict(pairs)
        self.assertEqual(env_map.get('TEXWERK_AGENT_URL'), 'http://127.0.0.1:40001/collab-agent')
        self.assertEqual(env_map.get('TEXWERK_AGENT_TOKEN'), 'agent-tok-123')
        self.assertNotIn('agent-tok-123', argv[-10:])

    def test_no_agent_bridge_env_without_args(self):
        from setzer.collab.server import build_bwrap_argv
        argv = build_bwrap_argv(
            '/usr/bin/bwrap', '/usr/bin/node', '/tmp/tw', '/tmp/proj', 'proj',
            '/tmp/ns-root', '127.0.0.1', 59999,
            external_compile=True, control_token='ctrl-tok')
        self.assertNotIn('TEXWERK_AGENT_URL', argv)


class TexwerkSelfIgnoreTest(unittest.TestCase):
    '''写进用户项目目录的 .texwerk/ 必须自带自忽略的 .gitignore。'''

    def test_direct_agent_files_self_ignore_texwerk(self):
        from setzer.collab import agent_mirror
        with tempfile.TemporaryDirectory() as root:
            with mock.patch('urllib.request.urlopen',
                            return_value=io.BytesIO(b'#!/usr/bin/env node\n')):
                meta = agent_mirror.prepare_direct_agent_files(
                    root, 'http://127.0.0.1:54149', 'proj', None, 'auto')
            self.assertEqual(meta, os.path.join(root, '.texwerk'))
            with open(os.path.join(meta, '.gitignore'), encoding='utf-8') as fh:
                self.assertEqual(fh.read(), '*\n')
            # 用户已有 .gitignore 时不覆盖。
            with open(os.path.join(meta, '.gitignore'), 'w', encoding='utf-8') as fh:
                fh.write('custom\n')
            with mock.patch('urllib.request.urlopen',
                            return_value=io.BytesIO(b'#!/usr/bin/env node\n')):
                agent_mirror.prepare_direct_agent_files(
                    root, 'http://127.0.0.1:54149', 'proj', None, 'auto')
            with open(os.path.join(meta, '.gitignore'), encoding='utf-8') as fh:
                self.assertEqual(fh.read(), 'custom\n')

    def test_agent_pty_install_script_self_ignores_texwerk(self):
        from setzer.collab import agent_pty
        with tempfile.TemporaryDirectory() as root:
            agent_pty.PtyAgentSession._install_script(root)
            with open(os.path.join(root, '.texwerk', '.gitignore'),
                      encoding='utf-8') as fh:
                self.assertEqual(fh.read(), '*\n')


if __name__ == '__main__':
    unittest.main()
