#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''WebUI 一键启动链路测试：TeXWerk HTTP 接口 → NeoSetzer 回环桥 → 原目录内置 Agent。'''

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
import urllib.request
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from setzer.ai_fix import presets
from setzer.collab.agent_bridge import CollabAgentBridge
from setzer.collab.server import resolve_node_executable


def _pump(seconds=0.1):
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


def _request(method, url, token=None, body=None, timeout=20):
    headers = {}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as err:
        raw = err.read().decode('utf-8', errors='replace')
        try:
            return err.code, json.loads(raw)
        except ValueError:
            return err.code, {'raw': raw}


def _call_on_main(fn):
    '''在 GTK 主循环里跑后台请求 fn()，同时驱动 idle/timeout 回调。'''
    box = {}

    def worker():
        try:
            box['result'] = fn()
        except Exception as error:
            box['error'] = error
        finally:
            box['done'] = True

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    deadline = time.monotonic() + 70
    while time.monotonic() < deadline and not box.get('done'):
        _pump(0.05)
    thread.join(timeout=5)
    if 'error' in box:
        raise box['error']
    if not box.get('done'):
        raise TimeoutError('request did not finish in time')
    return box['result']


class _FakeWorkspace:
    def __init__(self, settings):
        self.settings = settings
        self.show_symbols = True
        self.show_document_structure = False
        self.show_ai_agent = True
        self.show_git = False
        self.cwds = []

    def get_agent_session(self, cwd):
        self.cwds.append(cwd)
        return SimpleNamespace(cwd=cwd)


class CollabAgentBridgeHttpTest(unittest.TestCase):

    def setUp(self):
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text
        self.tmp = tempfile.mkdtemp(prefix='agent-bridge-test-')
        tools = presets.default_tools()

        class FakeSettings:
            def get_value(self, section, key):
                if key == 'ai_fix_tools':
                    return tools
                if key == 'ai_fix_active_tool':
                    return 'claude'
                if key == 'ai_fix_embedded_terminal':
                    return True
                return ''

        self.session = SimpleNamespace(
            project_id='示例项目',
            root_dir=self.tmp,
            base_url='http://127.0.0.1:54149',
            share_url='http://127.0.0.1:54149/?project=p',
            user_name='Sam',
            web_compile_policy='auto',
            settings=FakeSettings(),
            state='active',
        )
        self.session.workspace = _FakeWorkspace(self.session.settings)
        self.bridge = CollabAgentBridge(self.session)

    def tearDown(self):
        self.bridge.stop()
        self.bridge.stop()  # idempotent
        shutil.rmtree(self.tmp, ignore_errors=True)
        if self._orig_gettext is None:
            if hasattr(builtins, '_'):
                del builtins._
        else:
            builtins._ = self._orig_gettext

    def test_status_auth_and_tool_info(self):
        url = self.bridge.url + '/status?project=' + urllib.parse.quote('示例项目')
        code, _ = _request('GET', url, token='wrong')
        self.assertEqual(code, 403)

        with mock.patch('setzer.collab.agent_bridge.collab_tool_available', return_value=True):
            code, data = _call_on_main(lambda: _request('GET', url, token=self.bridge.token))
        self.assertEqual(code, 200)
        self.assertTrue(data['ok'])
        self.assertEqual(data['tool'], 'claude')
        self.assertTrue(data['tool_available'])
        self.assertEqual(data['policy'], 'auto')

    def test_launch_rejects_wrong_project_and_dispatches_main_thread(self):
        url = self.bridge.url + '/launch'
        code, _ = _call_on_main(lambda: _request('POST', url, token=self.bridge.token,
                                                 body={'project': 'other'}))
        self.assertEqual(code, 400)

        calls = []

        def fake_launch(session, workspace=None, tool_name=None, on_done=None,
                       target_dir=None, target_project_id=None):
            # 必须已经在 GTK 主线程里执行。
            calls.append((session, workspace, tool_name))
            on_done(True, 'started', {
                'tool': 'claude',
                'folder': target_dir or session.root_dir,
                'project': target_project_id,
            })

        with mock.patch('setzer.collab.agent_bridge.launch_direct_collab_agent', side_effect=fake_launch):
            status, payload = _call_on_main(lambda: _request(
                'POST', url, token=self.bridge.token,
                body={'project': '示例项目', 'requestedBy': 'WebTester'}))
        self.assertEqual(status, 200)
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['tool'], 'claude')
        self.assertEqual(payload['folder'], self.tmp)
        self.assertEqual(calls, [(self.session, self.session.workspace, None)])

    def test_shared_non_primary_status_and_launch(self):
        extra_dir = tempfile.mkdtemp(prefix='agent-bridge-shared-')
        self.addCleanup(shutil.rmtree, extra_dir, True)
        self.session.shared_projects = [
            ('示例项目', self.tmp), ('第二个项目', extra_dir)]

        ok_url = self.bridge.url + '/status?project=' + urllib.parse.quote('第二个项目')
        bad_url = self.bridge.url + '/status?project=' + urllib.parse.quote('未知项目')
        with mock.patch('setzer.collab.agent_bridge.collab_tool_available', return_value=True):
            code, data = _call_on_main(lambda: _request('GET', ok_url, token=self.bridge.token))
        self.assertEqual(code, 200)
        self.assertTrue(data['ok'])
        self.assertEqual(data['project'], '第二个项目')

        code, _ = _call_on_main(lambda: _request('GET', bad_url, token=self.bridge.token))
        self.assertEqual(code, 404)

        launched = []

        def fake_launch(session, workspace=None, tool_name=None, on_done=None,
                       target_dir=None, target_project_id=None):
            launched.append((target_project_id, target_dir))
            on_done(True, 'started', {'tool': 'claude', 'folder': target_dir})

        with mock.patch('setzer.collab.agent_bridge.launch_direct_collab_agent', side_effect=fake_launch):
            status, payload = _call_on_main(lambda: _request(
                'POST', self.bridge.url + '/launch', token=self.bridge.token,
                body={'project': '第二个项目', 'requestedBy': 'WebTester'}))
        self.assertEqual(status, 200)
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['folder'], extra_dir)
        self.assertEqual(launched, [('第二个项目', extra_dir)])

        with mock.patch('setzer.collab.agent_bridge.launch_direct_collab_agent') as mocked:
            status, _ = _call_on_main(lambda: _request(
                'POST', self.bridge.url + '/launch', token=self.bridge.token,
                body={'project': '未共享项目'}))
        self.assertEqual(status, 400)
        mocked.assert_not_called()

    def test_compile_request_auth_and_main_thread_dispatch(self):
        url = self.bridge.url + '/compile-request'
        code, _ = _request('POST', url, token='wrong', body={'project': 'second'})
        self.assertEqual(code, 403)

        received = []

        class FakeCoord:
            def handle_remote_compile_request(self, project_id, event):
                received.append((project_id, event))

        fake_coord = FakeCoord()
        self.session.external_compile = True
        self.session._get_host_build = lambda: fake_coord
        status, payload = _call_on_main(lambda: _request(
            'POST', url, token=self.bridge.token,
            body={'project': 'second', 'id': 'req-42', 'by': 'PhoneUser', 'clean': True}))
        self.assertEqual(status, 200)
        self.assertTrue(payload['ok'])
        _pump(0.2)
        self.assertEqual(len(received), 1)
        pid, event = received[0]
        self.assertEqual(pid, 'second')
        self.assertEqual(event['id'], 'req-42')
        self.assertEqual(event['by'], 'PhoneUser')
        self.assertTrue(event['clean'])

    def test_synctex_routes_auth_active_gate_and_dispatch(self):
        url = self.bridge.url + '/synctex/forward'
        code, _ = _request('POST', url, token='wrong', body={'project': '示例项目'})
        self.assertEqual(code, 403)

        self.session.state = 'starting'
        code, _ = _request('POST', url, token=self.bridge.token, body={'project': '示例项目'})
        self.assertEqual(code, 503)

        self.session.state = 'active'
        # 未知子路径：走真实 handle_synctex_request，返回 404 handled=False。
        code, payload = _request(
            'POST', self.bridge.url + '/synctex/bogus', token=self.bridge.token, body={})
        self.assertEqual(code, 404)
        self.assertFalse(payload['ok'])

        seen = []

        def fake_handle(session, path, body):
            seen.append((session, path, body))
            return 200, {'ok': True, 'handled': True, 'file': 'sub.tex', 'line': 4, 'column': 9}

        with mock.patch('setzer.collab.sync_bridge.handle_synctex_request', side_effect=fake_handle):
            status, data = _request(
                'POST', self.bridge.url + '/synctex/backward', token=self.bridge.token,
                body={'project': '示例项目', 'page': 1, 'x': 20.5, 'y': 130.25})
        self.assertEqual(status, 200)
        self.assertEqual(data['file'], 'sub.tex')
        self.assertEqual(data['column'], 9)
        self.assertEqual(seen, [(self.session, '/synctex/backward',
                                 {'project': '示例项目', 'page': 1, 'x': 20.5, 'y': 130.25})])


@unittest.skipUnless(Gtk.init_check(), 'GTK display not available')
class WebUiToHostAgentEndToEndTest(unittest.TestCase):
    '''真实 TeXWerk 服务端（externalCompile）+ 真实 CollabAgentBridge + 原目录 tw 脚本。'''

    def test_webui_launch_endpoint_reaches_builtin_session_in_original_dir(self):
        node = resolve_node_executable('')
        tw_dir = os.environ.get('TEXWERK_DIR') or os.path.expanduser('~/Desktop/texwerk-neosetzer')
        main_ts = os.path.join(tw_dir, 'src', 'server', 'main.ts')
        if not node or not os.path.isfile(main_ts):
            self.skipTest('node or TeXWerk checkout not available')

        builtins._ = lambda text: text
        srv_root = tempfile.mkdtemp(prefix='tw-oneclick-root-')
        orig_project_dir = tempfile.mkdtemp(prefix='ns-original-project-')
        project_name = 'oneclick-test'
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        base = 'http://127.0.0.1:{}'.format(port)
        ctrl_token = 'ctrl-0123456789abcdef0123456789abcdef'

        tools = presets.default_tools()
        for t in tools:
            if t.get('name') == 'claude':
                t['executable'] = '/bin/true'
                t['headed_template'] = ['/bin/true', '{prompt}']

        class FakeSettings:
            def get_value(self, section, key):
                return {
                    'ai_fix_tools': tools, 'ai_fix_active_tool': 'claude',
                    'ai_fix_embedded_terminal': True, 'ai_fix_terminal_cmd': '',
                }.get(key, '')

        session = SimpleNamespace(
            project_id=project_name,
            root_dir=orig_project_dir,
            user_name='Sam',
            web_compile_policy='auto',
            settings=FakeSettings(),
            state='active',
        )
        session.workspace = _FakeWorkspace(session.settings)
        bridge = CollabAgentBridge(session)
        srv_env = dict(os.environ)
        srv_env['TEXWERK_AGENT_URL'] = bridge.url
        srv_env['TEXWERK_AGENT_TOKEN'] = bridge.token
        srv = subprocess.Popen(
            [node, main_ts, srv_root, '--port', str(port), '--host', '127.0.0.1',
             '--external-compile', '--control-token', ctrl_token,
             '--compiler-label', 'NeoSetzer'],
            cwd=tw_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=srv_env,
        )
        try:
            deadline = time.monotonic() + 15
            ready = False
            while time.monotonic() < deadline:
                line = srv.stdout.readline()
                if 'serving' in line or '"status":"serving"' in line:
                    ready = True
                    break
            self.assertTrue(ready, 'TeXWerk server did not start')

            code, created = _request('POST', base + '/api/projects',
                                     body={'name': project_name, 'blank': True})
            self.assertIn(code, (200, 201), created)
            tw_project_dir = os.path.join(srv_root, project_name)
            # 让 NeoSetzer 侧的原目录指向真实项目文件所在目录（实际 NeoSetzer 里二者本就相同）。
            session.root_dir = tw_project_dir
            session.base_url = base
            session.share_url = base + '/?project=' + project_name

            with open(os.path.join(tw_project_dir, 'main.tex'), 'w', encoding='utf-8') as fh:
                fh.write('\\documentclass{article}\\begin{document}One click\\end{document}\n')

            # 1. /api/agent/status 由浏览器侧查询可用性。
            with mock.patch('setzer.ai_fix.agent_runner.check_tool_available', return_value=True):
                st, status = _call_on_main(lambda: _request(
                    'GET', base + '/api/agent/status?project=' + project_name + '&name=BrowserUser'))
            self.assertEqual(st, 200, status)
            self.assertTrue(status['available'], status)
            self.assertEqual(status['tool'], 'claude')
            self.assertTrue(status['tool_available'])

            # 2. /api/agent/launch 浏览器一键启动（裸启动，不带预置提示词）。
            sent = []

            def fake_start(sess, cwd, on_done=None):
                sent.append(cwd)
                on_done(True, None, sess)

            with mock.patch('setzer.ai_fix.agent_runner.check_tool_available', return_value=True), \
                 mock.patch('setzer.ai_fix.agent_session.VTE_AVAILABLE', True), \
                 mock.patch('setzer.ai_fix.agent_sessions.ensure_started_with_tool_confirmation', side_effect=fake_start):
                st, result = _call_on_main(lambda: _request(
                    'POST', base + '/api/agent/launch?project=' + project_name + '&name=BrowserUser',
                    body={}))
            self.assertEqual(st, 200, result)
            self.assertTrue(result['ok'], result)
            self.assertTrue(result['chat_relay'], result)
            self.assertEqual(len(sent), 1, sent)
            # Agent 在原目录里启动（不是镜像目录）。
            self.assertEqual(os.path.realpath(sent[0]), os.path.realpath(tw_project_dir))

            # 3. 写入的 .texwerk/tw 无需任何桥接进程即可独立查询/发聊天。
            tw_path = os.path.join(tw_project_dir, '.texwerk', 'tw')
            self.assertTrue(os.path.isfile(tw_path))
            res_say = subprocess.run(
                [node, tw_path, 'say', 'hello from direct one-click tw'],
                cwd=tw_project_dir, capture_output=True, text=True, timeout=15)
            self.assertEqual(res_say.returncode, 0, res_say.stderr)
            res_chat = subprocess.run(
                [node, tw_path, 'chat'],
                cwd=tw_project_dir, capture_output=True, text=True, timeout=15)
            self.assertIn('hello from direct one-click tw', res_chat.stdout)
            self.assertIn('Sam · agent', res_chat.stdout)

            # 4. 外部直接写原目录文件 → TeXWerk watchTree/reconcile 自动合入共享文档。
            disk_note = os.path.join(tw_project_dir, 'direct-edit.tex')
            with open(disk_note, 'w', encoding='utf-8') as fh:
                fh.write('agent direct disk save 12345')
            deadline = time.monotonic() + 6
            seen = False
            while time.monotonic() < deadline:
                with urllib.request.urlopen(
                    base + '/raw/' + urllib.parse.quote(project_name) + '/direct-edit.tex',
                    timeout=5,
                ) as resp:
                    if b'agent direct disk save 12345' in resp.read():
                        seen = True
                        break
                time.sleep(0.15)
            self.assertTrue(seen, 'file saved directly on disk was not folded into shared project')
        finally:
            bridge.stop()
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except Exception:
                srv.kill()
            shutil.rmtree(srv_root, ignore_errors=True)
            shutil.rmtree(orig_project_dir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
