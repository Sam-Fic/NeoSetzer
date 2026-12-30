#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''TeXWerk 实时协作最小闭环测试。

分层覆盖：
1. 纯 Python 偏移换算与文本 diff/apply（无 gi）；
2. 外层 bwrap 参数安全边界、项目 id 清洗、监听地址安全降级与安装提示词契约；
3. 真实 TeXWerk 服务端（bwrap 内）+ 两个 Node sidecar 的端到端双向增量、
   撤销隔离、awareness 光标坐标与原目录零移动落盘（环境不具备时自动 skip）；
4. GTK/GtkSource 缓冲绑定、防回声、save_to_disk 不抢写盘、Actions 重定向、
   Observable 断开契约与顶栏共享 Popover 构建（Xvfb 下运行）。
'''

import builtins
import os
import random
import shutil
import sys
import tempfile
import threading
import types
import time
import unittest
from urllib.parse import parse_qs, urlparse

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from setzer.collab import offsets, server
from setzer.collab.bridge import SidecarBridge
from setzer.helpers import install_prompts

DEFAULT_TEXWERK_CHECKOUT = '/tmp/texwerk-upstream'


def _gtk_display_available():
    # GTK >= 4.14 的 Gtk.init() / init_check() 无显示也返回成功，但随后实例化
    # widget 会段错误；必须查 Gdk.Display.get_default()。
    try:
        import gi
        gi.require_version('Gdk', '4.0')
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gdk, Gtk
        Gtk.init_check()
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


GTK_DISPLAY_AVAILABLE = _gtk_display_available()


def texwerk_checkout_for_tests():
    return os.environ.get('NEOSETZER_TEXWERK_TEST_DIR', DEFAULT_TEXWERK_CHECKOUT)


def runtime_ready_for_integration():
    checkout = texwerk_checkout_for_tests()
    ok, _code = server.check_texwerk_dir(checkout)
    if not ok:
        return False, 'TeXWerk built checkout not present'
    if server.resolve_bwrap() is None:
        return False, 'bubblewrap missing'
    node_exe = server.resolve_node_executable()
    if node_exe is None:
        return False, 'node missing'
    version, _vstr, _err = server.probe_node_version(node_exe)
    if version is None or version < server.MIN_NODE_VERSION:
        return False, 'node >= 22.18 required'
    return True, ''


class TestCollabOffsets(unittest.TestCase):

    def test_utf16_roundtrip_with_emoji_and_cjk(self):
        text = 'ab你好🌍🚀🎉cd\\textbf{数学}'
        # 每个 code point 边界往返一致
        for cp in range(len(text) + 1):
            u16 = offsets.cp_to_utf16(text, cp)
            self.assertEqual(offsets.utf16_to_cp(text, u16), cp)
        self.assertEqual(offsets.cp_to_utf16('🌍', 1), 2)
        self.assertEqual(offsets.utf16_to_cp('🌍a', 1), 0)  # 代理对中间取字符前
        self.assertEqual(offsets.cp_to_utf16(text, 999), offsets.cp_to_utf16(text, len(text)))
        self.assertEqual(offsets.cp_to_utf16(text, -3), 0)
        self.assertEqual(offsets.utf16_to_cp(text, -1), 0)

    def test_diff_single_span_and_compute_edits_fuzz(self):
        rng = random.Random(2026)
        alphabet = ['a', 'b', '中', '文', '🌍', '🚀', '\n', ' ', '\\', '{', '}']
        base = ''.join(rng.choice(alphabet) for _ in range(60))
        for _ in range(200):
            pos1 = rng.randint(0, len(base))
            pos2 = min(len(base), pos1 + rng.randint(0, 12))
            ins = ''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 8)))
            changed = base[:pos1] + ins + base[pos2:]
            self.assertEqual(offsets.apply_edits(base, offsets.compute_edits(base, changed)), changed)
            span = offsets.diff_single_span(base, changed)
            if changed == base:
                self.assertIsNone(span)
            else:
                self.assertIsNotNone(span)
                self.assertEqual(offsets.apply_edits(base, [span]), changed)
            # 多区间编辑列表必须升序非重叠
            edits = offsets.compute_edits(base, changed)
            last_end = -1
            for edit in edits:
                self.assertGreaterEqual(edit['from'], last_end)
                self.assertGreaterEqual(edit['to'], edit['from'])
                last_end = edit['to']

    def test_apply_edits_defends_against_overlap(self):
        edits = [
            {'from': 0, 'to': 2, 'text': 'X'},
            {'from': 1, 'to': 3, 'text': 'BAD'},
            {'from': 4, 'to': 4, 'text': '!'},
        ]
        self.assertEqual(offsets.apply_edits('abcdef', edits), 'Xcd!ef')


class TestTexwerkServerHelpers(unittest.TestCase):

    def test_resolve_node_prefers_compatible_over_old_path_and_explicit_wins(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            def make_node(rel, version):
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8') as handle:
                    handle.write(f'#!/bin/sh\necho v{version}\n')
                os.chmod(path, 0o755)
                return path

            old_node = make_node('bin/node-old', '18.19.0')
            new_node = make_node('fnm/v24.22.1/bin/node', '24.22.1')
            # 版本目录解析（fnm 目录层级）单独验证排序键
            key_v24 = server._version_dir_sort_key(
                '/h/.local/share/fnm/node-versions/v24.22.1/installation/bin/node')
            key_v9 = server._version_dir_sort_key(
                '/h/.nvm/versions/node/v9.1.0/bin/node')
            self.assertGreater(key_v24, key_v9)

            with mock.patch.object(server, '_node_search_candidates',
                                   return_value=[old_node, new_node]):
                # 自动模式跳过过老的 PATH node，挑到满足 >=22.18 的候选
                self.assertEqual(server.resolve_node_executable(''), new_node)
            with mock.patch.object(server, '_node_search_candidates',
                                   return_value=[old_node]):
                # 只有旧版时仍返回旧版，便于上层报 node_too_old 而非 node_missing
                self.assertEqual(server.resolve_node_executable(''), old_node)
            self.assertIsNone(server.resolve_node_executable(old_node + '.missing'))
            self.assertEqual(server.resolve_node_executable(new_node), new_node)

    def test_pdf_preview_refresh_dedupes_same_mtime_and_size(self):
        from setzer.collab.session import CollabSession

        class Preview:
            def __init__(self):
                self.calls = 0
            def set_pdf_filename(self, p):
                self.last = p
            def load_pdf(self, external_reload=False):
                self.calls += 1

        with tempfile.TemporaryDirectory() as tmp:
            build_dir = os.path.join(tmp, '.texwerk', 'build')
            os.makedirs(build_dir)
            pdf_path = os.path.join(build_dir, 'main.pdf')
            with open(pdf_path, 'wb') as handle:
                handle.write(b'%PDF-1.7 fake')
            preview = Preview()
            doc = type('Doc', (), {'preview': preview})()
            ws = type('WS', (), {
                'get_preview_target_document': lambda self: doc,
                'get_root_or_active_buildable_document': lambda self: doc,
            })()
            session = CollabSession.__new__(CollabSession)
            session.root_dir = tmp
            session.workspace = ws
            session.server_settings = {}
            session.compile_info = {}
            session._last_preview_pdf_token = None
            session._refresh_preview_pdf({'mainFile': 'main.tex'})
            session._refresh_preview_pdf({'mainFile': 'main.tex'})
            self.assertEqual(preview.calls, 1)
            # 内容大小变化（新一次编译）后重新加载
            with open(pdf_path, 'ab') as handle:
                handle.write(b'more')
            session._refresh_preview_pdf({'mainFile': 'main.tex'})
            self.assertEqual(preview.calls, 2)

    def test_clean_project_id_rejects_unsafe_names(self):
        for bad in ('', '   ', '.hidden', 'a/b', 'a\\b', 'x\x00y', 'a' * 121, None, 123):
            self.assertEqual(server.clean_project_id(bad), 'project')
        self.assertEqual(server.clean_project_id(' 示例论文 v2 '), '示例论文 v2')

    def test_check_texwerk_dir_reason_codes(self):
        self.assertEqual(server.check_texwerk_dir(''), (False, 'empty'))
        self.assertEqual(server.check_texwerk_dir('/no/such/texwerk-dir-xyz'), (False, 'not_directory'))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(server.check_texwerk_dir(tmp), (False, 'package'))
            for rel in ('package.json', 'src/server/main.ts', 'dist/client/index.html'):
                full = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, 'w', encoding='utf-8') as handle:
                    handle.write('x')
            self.assertEqual(server.check_texwerk_dir(tmp), (False, 'dependencies'))
            os.makedirs(os.path.join(tmp, 'node_modules'))
            self.assertEqual(server.check_texwerk_dir(tmp), (True, ''))

    def test_build_bwrap_argv_security_boundaries(self):
        argv = server.build_bwrap_argv(
            '/usr/bin/bwrap', '/usr/bin/node', '/opt/texwerk',
            '/home/user/示例论文', '示例论文', '/tmp/ns-test', '127.0.0.1', 43210)
        self.assertIn('--unshare-pid', argv)
        self.assertIn('--die-with-parent', argv)
        self.assertIn('--proc', argv)
        self.assertIn('/proc', argv)
        # 绝不把宿主整个根目录挂进去
        for flag in ('--bind', '--ro-bind'):
            for idx, token in enumerate(argv[:-2]):
                if argv[idx] == flag:
                    self.assertNotEqual(argv[idx + 1], '/')
                    self.assertNotEqual(argv[idx + 2], '/')
        # 原项目可写 bind 到 rootDir 下的一级真实目录，而不是复制或覆盖别处
        self.assertIn('--bind', argv)
        bind_pairs = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == '--bind']
        self.assertIn(('/home/user/示例论文', '/tmp/ns-test/root/示例论文'), bind_pairs)
        ro_pairs = [(argv[i + 1], argv[i + 2]) for i in range(len(argv) - 2) if argv[i] == '--ro-bind']
        self.assertIn(('/opt/texwerk', '/opt/texwerk'), ro_pairs)
        self.assertNotIn(('/home/user/示例论文', '/opt/texwerk'), ro_pairs)
        self.assertIn('--unsetenv', argv)
        for env_key in ('NODE_OPTIONS', 'ELECTRON_RUN_AS_NODE'):
            self.assertTrue(any(argv[i] == '--unsetenv' and argv[i + 1] == env_key
                               for i in range(len(argv) - 1)))
        self.assertIn('HOME', argv)
        home_idx = argv.index('HOME')
        self.assertTrue(argv[home_idx + 1].startswith('/tmp/ns-test'))
        sep = argv.index('--')
        cmd = argv[sep + 1:]
        self.assertEqual(cmd[0], '/tmp/ns-test/node')
        self.assertEqual(cmd[1], '/opt/texwerk/src/server/main.ts')
        self.assertEqual(cmd[2], '/tmp/ns-test/root')
        self.assertNotIn('npm', cmd)
        self.assertEqual(cmd[-2:], ['--host', '127.0.0.1'])
        self.assertIn('43210', cmd)

    def test_choose_listen_endpoint_never_defaults_to_all_interfaces(self):
        from unittest import mock
        old_env = os.environ.get('NEOSETZER_TEXWERK_TAILSCALE_IP')
        old_lan_env = os.environ.get('NEOSETZER_TEXWERK_LAN_IP')
        try:
            os.environ.pop('NEOSETZER_TEXWERK_LAN_IP', None)
            os.environ['NEOSETZER_TEXWERK_TAILSCALE_IP'] = '100.101.102.103'
            self.assertEqual(server.choose_listen_endpoint('tailscale'),
                             ('100.101.102.103', '100.101.102.103', 'tailscale'))
            self.assertEqual(server.choose_listen_endpoint('local'),
                             ('127.0.0.1', '127.0.0.1', 'local'))
            # 非 CGNAT 地址（如公网 IP）不能当 Tailscale IP 用，会回退局域网或 127.0.0.1
            os.environ['NEOSETZER_TEXWERK_TAILSCALE_IP'] = '8.8.8.8'
            with mock.patch.object(server, 'detect_lan_ipv4', return_value=None):
                self.assertEqual(server.choose_listen_endpoint('tailscale'),
                                 ('127.0.0.1', '127.0.0.1', 'local'))
            with mock.patch.object(server, 'detect_lan_ipv4', return_value='192.168.31.77'):
                self.assertEqual(server.choose_listen_endpoint('tailscale'),
                                 ('192.168.31.77', '192.168.31.77', 'lan'))

            # 显式 lan 模式优先绑局域网地址；找不到时回退 127.0.0.1
            with mock.patch.object(server, 'detect_lan_ipv4', return_value='192.168.31.107'):
                self.assertEqual(server.choose_listen_endpoint('lan'),
                                 ('192.168.31.107', '192.168.31.107', 'lan'))
            with mock.patch.object(server, 'detect_lan_ipv4', return_value=None):
                self.assertEqual(server.choose_listen_endpoint('lan'),
                                 ('127.0.0.1', '127.0.0.1', 'local'))

            # 局域网 IP 合法性：拒绝回环 / 169.254 / Tailscale CGNAT / 非法字符串
            self.assertTrue(server.is_lan_ipv4('192.168.31.107'))
            # 含 0.0.0.0（未指定/通配地址），一律拒绝，确保绝不绑通配地址
            for bad in ('127.0.0.1', '169.254.1.2', '100.64.1.5', '0.0.0.0', '224.0.0.1', 'bad', ''):
                self.assertFalse(server.is_lan_ipv4(bad), bad)
        finally:
            if old_env is None:
                os.environ.pop('NEOSETZER_TEXWERK_TAILSCALE_IP', None)
            else:
                os.environ['NEOSETZER_TEXWERK_TAILSCALE_IP'] = old_env
            if old_lan_env is None:
                os.environ.pop('NEOSETZER_TEXWERK_LAN_IP', None)
            else:
                os.environ['NEOSETZER_TEXWERK_LAN_IP'] = old_lan_env

    def test_detect_lan_ipv4_prefers_default_route_over_docker_bridge(self):
        ip = server.detect_lan_ipv4()
        if ip is not None:
            self.assertTrue(server.is_lan_ipv4(ip))

    def test_project_web_url_and_settings_defaults(self):
        url = server.project_web_url('http://127.0.0.1:1234/', '论文 A#1', 'chap/第一章.tex')
        parsed = urlparse(url)
        self.assertEqual(parsed.scheme, 'http')
        self.assertEqual(parsed.netloc, '127.0.0.1:1234')
        qs = parse_qs(parsed.query)
        self.assertEqual(qs['project'], ['论文 A#1'])
        self.assertEqual(qs['file'], ['chap/第一章.tex'])
        self.assertNotIn('name', qs)

        named = server.project_web_url(
            'http://192.168.31.107:1234/', 'paper', user_name='张三 Sam')
        nqs = parse_qs(urlparse(named).query)
        self.assertEqual(nqs['name'], ['张三 Sam'])
        self.assertEqual(nqs['project'], ['paper'])
        blank = server.project_web_url('http://127.0.0.1:1234/', 'paper', user_name='   ')
        self.assertNotIn('name=', blank)

        from setzer.settings.settings import Settings, _IMPORT_ENUM_VALUES
        self.assertEqual(_IMPORT_ENUM_VALUES['texwerk_share_scope'], ('lan', 'tailscale', 'local'))
        s = Settings.__new__(Settings)
        s.defaults = {}
        s.set_defaults()
        prefs = s.defaults['preferences']
        self.assertEqual(prefs['texwerk_directory'], '')
        self.assertEqual(prefs['texwerk_node_path'], '')
        self.assertEqual(prefs['texwerk_user_name'], '')
        self.assertEqual(prefs['texwerk_share_scope'], 'lan')
        self.assertIs(prefs['collab_enabled'], False)
        self.assertNotIn('show_collab_share_button', prefs)

    def test_share_entry_in_hamburger_menu_and_settings_switch(self):
        import ast
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(root, 'setzer/popovers/hamburger_menu/hamburger_menu.py'),
                  encoding='utf-8') as handle:
            hamburger_src = handle.read()
        self.assertIn("'win.share-project'", hamburger_src)
        self.assertIn("'hidden-when'", hamburger_src)

        with open(os.path.join(root, 'setzer/workspace/actions/actions.py'),
                  encoding='utf-8') as handle:
            actions_src = handle.read()
        self.assertIn("add_action('share-project', self.share_project)", actions_src)

        with open(os.path.join(root, 'setzer/dialogs/preferences/pages/page_appearance.py'),
                  encoding='utf-8') as handle:
            page_src = handle.read()
        tree = ast.parse(page_src)
        self.assertIsInstance(tree, ast.Module)
        self.assertIn('option_collab_enabled', page_src)
        self.assertIn("'collab_enabled'", page_src)
        self.assertNotIn('show_collab_share_button', page_src)


class TestTexwerkPromptContract(unittest.TestCase):

    def setUp(self):
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text

    def tearDown(self):
        if self._orig_gettext is None:
            if hasattr(builtins, '_'):
                del builtins._
        else:
            builtins._ = self._orig_gettext

    def test_texwerk_prompt_contract(self):
        prompt = install_prompts.texwerk()
        self.assertIn('https://github.com/Sam-Fic/texwerk', prompt)
        self.assertIn('22.18', prompt)
        self.assertIn('bubblewrap', prompt)
        self.assertIn('dist/client/index.html', prompt)
        self.assertIn('src/server/main.ts', prompt)
        self.assertIn('src/server/hostCompile.ts', prompt)
        self.assertIn('node_modules', prompt)
        self.assertIn('temporary', prompt)
        self.assertIn('Do not run a permanent daemon', prompt)
        self.assertIn('public internet', prompt)
        self.assertIn('absolute path of the built checkout root', prompt)
        self.assertIn('Do not modify NeoSetzer itself', prompt)


class _SidecarClient(object):
    '''测试用 sidecar 客户端：用与 GTK 一致的「本地输入落本地 buffer、
    非 LOCAL_ORIGIN 的 text_edits 应用到本地 buffer」模型维护镜像文本。'''

    def __init__(self, texwerk_dir, name):
        self.name = name
        self.messages = []
        self.cond = threading.Condition()
        self.texts = {}            # path -> buffer text
        self.shadows = {}          # path -> sidecar lastText（attached/text_edits 同步）
        self.sent_local = []
        self.bridge = SidecarBridge(texwerk_dir, on_message=self._on_msg)

    def _on_msg(self, msg):
        mtype = msg.get('type')
        path = msg.get('path')
        if mtype == 'attached':
            self.texts[path] = msg.get('text') or ''
            self.shadows[path] = self.texts[path]
        elif mtype == 'text_edits':
            if msg.get('origin') != 'local':
                self.texts[path] = offsets.apply_edits(self.texts.get(path, ''), msg.get('edits') or [])
                self.shadows[path] = offsets.apply_edits(
                    self.shadows.get(path, ''), msg.get('edits') or [])
        with self.cond:
            self.messages.append(msg)
            self.cond.notify_all()

    def start(self):
        self.bridge.start()

    def send(self, cmd):
        self.bridge.send(cmd)
        if cmd.get('cmd') == 'local_replace':
            path = cmd['path']
            old = self.texts.get(path, '')
            new = old[:cmd['from']] + cmd['text'] + old[cmd['to']:]
            self.texts[path] = new
            self.shadows[path] = new
            self.sent_local.append((cmd['from'], cmd['to'], cmd['text']))

    def wait_for(self, predicate, timeout=8.0, description=''):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for msg in list(self.messages):
                    if predicate(msg):
                        return msg
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.bridge.drain_pending(lambda m: None)
                    raise AssertionError(
                        f'[{self.name}] timed out waiting for {description}; '
                        f'tail={[m.get("type") for m in self.messages[-12:]]}; '
                        f'stderr={self.bridge.stderr_summary()[-400:]}')
                self.cond.wait(timeout=min(0.2, remaining))

    def drain(self):
        self.bridge.drain_pending(lambda m: None)

    def stop(self):
        self.bridge.stop()


@unittest.skipUnless(*runtime_ready_for_integration())
class TestTexwerkEndToEnd(unittest.TestCase):

    def test_two_clients_sync_undo_awareness_and_original_dir_unmoved(self):
        checkout = os.path.realpath(texwerk_checkout_for_tests())
        project_dir = tempfile.mkdtemp(prefix='tw-e2e-project-')
        project_id = 'collab测试项目'
        main_path = os.path.join(project_dir, 'main.tex')
        initial = '\\documentclass{article}\n\\begin{document}\n你好 🌍\n\\end{document}\n'
        with open(main_path, 'w', encoding='utf-8') as handle:
            handle.write(initial)
        self.assertTrue(os.path.isfile(main_path))

        srv = server.TexwerkServer(checkout, project_dir, project_id=project_id, share_scope='local')
        alice = _SidecarClient(checkout, 'Alice')
        bob = _SidecarClient(checkout, 'Bob')
        try:
            srv.start(timeout=30)
            self.assertEqual(srv.bind_host, '127.0.0.1')
            self.assertTrue(srv.base_url.startswith('http://127.0.0.1:'))
            self.assertEqual(srv.web_url(), srv.base_url.rstrip('/') + '/')
            self.assertNotIn('project=', srv.web_url())

            me = server.api_request(srv.base_url, project_id, 'GET', '/api/me', user_name='Alice')
            self.assertIsNotNone(me)

            alice.start()
            bob.start()
            base_ws = srv.base_url.replace('http://', 'ws://', 1)
            from urllib.parse import quote
            alice.send({'cmd': 'connect', 'url': base_ws + '/ws?project=' + quote(project_id, safe='')
                        + '&name=' + quote('Alice', safe='')})
            bob.send({'cmd': 'connect', 'url': base_ws + '/ws?project=' + quote(project_id, safe='')
                      + '&name=Bob'})

            hello_a = alice.wait_for(lambda m: m.get('type') == 'hello', timeout=15, description='Alice hello')
            hello_b = bob.wait_for(lambda m: m.get('type') == 'hello', timeout=15, description='Bob hello')
            self.assertEqual(hello_a['event']['you']['name'], 'Alice')
            self.assertNotIn('agent', hello_a['event']['you']['name'].lower())
            self.assertFalse(hello_a['event']['you'].get('agent'))
            self.assertEqual(hello_b['event']['you']['name'], 'Bob')

            alice.wait_for(lambda m: m.get('type') == 'synced', timeout=10, description='Alice synced')
            bob.wait_for(lambda m: m.get('type') == 'synced', timeout=10, description='Bob synced')

            alice.send({'cmd': 'attach', 'path': 'main.tex'})
            bob.send({'cmd': 'attach', 'path': 'main.tex'})
            alice.wait_for(lambda m: m.get('type') == 'attached' and m.get('path') == 'main.tex',
                           description='Alice attached')
            bob.wait_for(lambda m: m.get('type') == 'attached' and m.get('path') == 'main.tex',
                         description='Bob attached')
            self.assertEqual(alice.texts['main.tex'], initial)
            self.assertEqual(bob.texts['main.tex'], initial)

            # 1) Alice 本地插入中文+emoji：Bob 同步收到，Alice 不收到自身回声导致翻倍
            marker_pos = initial.index('你好') + 2
            alice.send({'cmd': 'local_replace', 'path': 'main.tex',
                        'from': marker_pos, 'to': marker_pos, 'text': '【Alice🚀】'})
            expected_after_a = initial[:marker_pos] + '【Alice🚀】' + initial[marker_pos:]
            deadline = time.monotonic() + 8
            while bob.texts['main.tex'] != expected_after_a and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertEqual(bob.texts['main.tex'], expected_after_a)
            time.sleep(0.25)
            self.assertEqual(alice.texts['main.tex'], expected_after_a)
            self.assertFalse(alice.messages[-1].get('type') == 'text_edits'
                             and alice.messages[-1].get('path') == 'main.tex'
                             and alice.texts['main.tex'] != expected_after_a)

            # 2) Bob 随后编辑（含 emoji 代理对）并确认 can_undo 状态
            bob_tail = len(bob.texts['main.tex'])
            bob.send({'cmd': 'local_replace', 'path': 'main.tex',
                      'from': bob_tail, 'to': bob_tail, 'text': '% Bob🎉\n'})
            expected_after_b = expected_after_a + '% Bob🎉\n'
            deadline = time.monotonic() + 8
            while alice.texts['main.tex'] != expected_after_b and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertEqual(alice.texts['main.tex'], expected_after_b)
            self.assertEqual(bob.texts['main.tex'], expected_after_b)
            bob.wait_for(lambda m: m.get('type') == 'undo_state' and m.get('can_undo'),
                         description='Bob undo available')

            # 3) Bob undo：只撤 Bob 自己的插入，保留 Alice 的修改，双方收敛
            bob.send({'cmd': 'undo', 'path': 'main.tex'})
            deadline = time.monotonic() + 8
            while (alice.texts['main.tex'] != expected_after_a
                   or bob.texts['main.tex'] != expected_after_a) and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertEqual(bob.texts['main.tex'], expected_after_a)
            self.assertEqual(alice.texts['main.tex'], expected_after_a)
            undo_msgs = [m for m in bob.messages
                         if m.get('type') == 'text_edits' and m.get('origin') == 'undo']
            self.assertTrue(undo_msgs, 'Bob 应收到 origin=undo 的 text_edits 用于局部还原')

            # 4) Alice undo：撤 Alice 自己的插入，双方回到初始文本
            alice.send({'cmd': 'undo', 'path': 'main.tex'})
            deadline = time.monotonic() + 8
            while (alice.texts['main.tex'] != initial or bob.texts['main.tex'] != initial) and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertEqual(alice.texts['main.tex'], initial)
            self.assertEqual(bob.texts['main.tex'], initial)

            # 5) Awareness：在 emoji 之后放光标，验证 UTF-16 → code point 往返
            cp_pos = initial.index('🌍') + 2  # emoji 之后第 1 个 code point
            bob.send({'cmd': 'awareness', 'path': 'main.tex', 'head': cp_pos, 'anchor': cp_pos})
            deadline = time.monotonic() + 6
            seen_peer = None
            while time.monotonic() < deadline and seen_peer is None:
                for msg in list(alice.messages):
                    if msg.get('type') == 'awareness':
                        for peer in msg.get('peers') or []:
                            if peer.get('name') == 'Bob' and peer.get('head') == cp_pos:
                                seen_peer = peer
                if seen_peer is None:
                    time.sleep(0.05)
            self.assertIsNotNone(seen_peer, 'Alice 应收到 Bob 的 code-point 精确光标位置')
            self.assertEqual(seen_peer['anchor'], cp_pos)
            self.assertEqual(seen_peer['file'], 'main.tex')

            # 6) HTTP 创建新文件后 sidecar attach 成功（不动 text map 的 key）
            extra_data = '新建文件内容 🎉\n'.encode('utf-8')
            server.api_request(srv.base_url, project_id, 'PUT', '/api/file',
                               user_name='Alice', query={'path': 'extra.tex'},
                               body=extra_data, timeout=15)
            deadline = time.monotonic() + 6
            attached_extra = None
            while time.monotonic() < deadline and attached_extra is None:
                alice.send({'cmd': 'attach', 'path': 'extra.tex'})
                for msg in list(alice.messages):
                    if msg.get('type') == 'attached' and msg.get('path') == 'extra.tex':
                        attached_extra = msg
                if attached_extra is None:
                    time.sleep(0.15)
            self.assertIsNotNone(attached_extra)
            self.assertEqual(attached_extra['text'], '新建文件内容 🎉\n')

            # 7) 原路径原 inode 落盘（服务端 120ms 原子写回原文件，不移动目录）
            deadline = time.monotonic() + 5
            disk_text = None
            while time.monotonic() < deadline:
                with open(main_path, 'rb') as handle:
                    disk_text = handle.read().decode('utf-8')
                if disk_text == initial:
                    break
                time.sleep(0.1)
            self.assertEqual(disk_text, initial)
            self.assertTrue(os.path.isdir(project_dir))
            self.assertTrue(os.path.isfile(os.path.join(project_dir, '.texwerk', 'project.json'))
                            or os.path.isdir(os.path.join(project_dir, '.texwerk')))
        finally:
            alice.stop()
            bob.stop()
            srv.stop()
            self.assertFalse(srv.is_running())
            self.assertIsNone(srv.ns_dir)
            shutil.rmtree(project_dir, ignore_errors=True)


class TestCursorOverlayManagerMinimap(unittest.TestCase):
    '''CursorOverlayManager 把正文远端光标同源 peers 同步到各文档 minimap。'''

    class _RecordingOverlay:
        def __init__(self, doc):
            self.doc = doc
            self.overlay = object()
            self.peers = []
            self.shut_down = False

        def update_peers(self, peers):
            self.peers = list(peers)

        def shutdown(self):
            self.shut_down = True

    class _RecordingOverview:
        def __init__(self, raises=False):
            self.calls = []
            self.raises = raises

        def set_collaborator_peers(self, peers):
            if self.raises:
                raise RuntimeError('overview broken')
            self.calls.append(list(peers))

    def setUp(self):
        from unittest.mock import patch
        from setzer.collab.cursors import CursorOverlayManager
        patcher = patch(
            'setzer.collab.cursors.DocCursorOverlay', self._RecordingOverlay)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.manager = CursorOverlayManager()
        self.addCleanup(self.manager.shutdown)

    class _FakeDoc:
        def __init__(self, overview=None):
            self.overview_map = overview

    def _doc(self, raises=False):
        return self._FakeDoc(self._RecordingOverview(raises=raises))

    def test_update_filters_and_syncs_overview_per_doc(self):
        doc1 = self._doc()
        doc2 = self._doc()
        doc3 = self._FakeDoc()
        del doc3.overview_map
        doc4 = self._doc()
        managed = {
            doc1: ('p1', 'main.tex'),
            doc2: ('p2', 'main.tex'),
            doc3: 'plain.tex',
            doc4: ('p1', 'four.tex'),
        }
        alice = {'name': 'Alice', 'file': 'main.tex', 'head': 5,
                 'anchor': 5, '_project_id': 'p1'}
        bob = {'name': 'Bob', 'file': 'main.tex', 'head': 8,
               'anchor': 8, '_project_id': 'p2'}
        carol = {'name': 'Carol', 'file': 'plain.tex', 'head': 2, 'anchor': 2}
        no_head = {'name': 'NoHead', 'file': 'main.tex', 'head': None,
                   '_project_id': 'p1'}
        other_file = {'name': 'Other', 'file': 'other.tex', 'head': 3,
                      '_project_id': 'p1'}
        self.manager.update(
            managed, [alice, bob, carol, no_head, other_file])

        self.assertEqual(doc1.overview_map.calls[-1], [alice])
        self.assertEqual(doc2.overview_map.calls[-1], [bob])
        self.assertEqual(doc4.overview_map.calls[-1], [])
        self.assertEqual(self.manager.get_peers_for_doc(doc1), [alice])
        self.assertEqual(self.manager.get_peers_for_doc(doc2), [bob])
        self.assertEqual(self.manager.get_peers_for_doc(doc3), [carol])
        self.assertEqual(self.manager.get_peers_for_doc(doc4), [])

        got = self.manager.get_peers_for_doc(doc1)
        got.append(bob)
        self.assertEqual(self.manager.get_peers_for_doc(doc1), [alice])

    def test_clear_on_peer_leave_doc_detach_reset_and_shutdown(self):
        doc = self._doc()
        alice = {'name': 'Alice', 'file': 'main.tex', 'head': 5,
                 'anchor': 5, '_project_id': 'p1'}
        managed = {doc: ('p1', 'main.tex')}
        self.manager.update(managed, [alice])
        self.assertEqual(doc.overview_map.calls[-1], [alice])

        moved = dict(alice, file='other.tex')
        self.manager.update(managed, [moved])
        self.assertEqual(doc.overview_map.calls[-1], [])
        self.assertEqual(self.manager.get_peers_for_doc(doc), [])

        self.manager.update(managed, [alice])
        self.assertEqual(doc.overview_map.calls[-1], [alice])
        self.manager.update({}, [alice])
        self.assertEqual(doc.overview_map.calls[-1], [])
        self.assertEqual(self.manager.get_peers_for_doc(doc), [])

        self.manager.update(managed, [alice])
        self.assertEqual(self.manager.get_peers_for_doc(doc), [alice])
        self.manager.update({}, [])
        self.assertEqual(doc.overview_map.calls[-1], [])

        self.manager.update(managed, [alice])
        self.manager.shutdown()
        self.assertEqual(doc.overview_map.calls[-1], [])
        self.assertEqual(self.manager.get_peers_for_doc(doc), [])
        self.assertEqual(self.manager._minimap_peers, {})

    def test_deferred_overview_and_exception_isolated(self):
        # 模拟 overview_map 尚未经延迟 idle 创建的文档（属性尚不存在）。
        doc_lazy = self._FakeDoc()
        del doc_lazy.overview_map
        doc_bad = self._doc(raises=True)
        alice = {'name': 'Alice', 'file': 'main.tex', 'head': 5,
                 'anchor': 5, '_project_id': 'p1'}
        self.manager.update(
            {doc_lazy: ('p1', 'main.tex'), doc_bad: ('p1', 'main.tex')},
            [alice])
        self.assertEqual(self.manager.get_peers_for_doc(doc_lazy), [alice])
        doc_lazy.overview_map = self._RecordingOverview()
        self.manager.update(
            {doc_lazy: ('p1', 'main.tex'), doc_bad: ('p1', 'main.tex')},
            [alice])
        self.assertEqual(doc_lazy.overview_map.calls[-1], [alice])
        self.assertIn(doc_lazy, self.manager.overlays)

    def test_session_refresh_does_not_draw_stale_peers_on_minimap(self):
        from setzer.collab.session import CollabSession

        doc = self._doc()
        alice = {'name': 'Alice', 'clientId': 11, 'file': 'main.tex',
                 'head': 5, 'anchor': 5}
        stub = types.SimpleNamespace(
            _primary_peers=[alice],
            _extra_channels={},
            project_id='p1',
            peers=[],
            peers_stale=False,
            _stale_peers=[],
            state='active',
            cursor_overlays=self.manager,
            _managed_doc_map=lambda: {doc: ('p1', 'main.tex')},
            _notify_listeners=lambda: None,
        )
        stub._presence_synced = types.MethodType(
            CollabSession._presence_synced, stub)

        CollabSession._refresh_visible_peers(stub)
        self.assertEqual(doc.overview_map.calls[-1], [
            dict(alice, _project_id='p1')])

        # 掉线：成员列表保留旧快照并标 stale，但 minimap 与正文光标一样清空。
        stub.state = 'connecting'
        stub._primary_peers = []
        CollabSession._refresh_visible_peers(stub)
        self.assertTrue(stub.peers_stale)
        self.assertEqual(len(stub.peers), 1)
        self.assertEqual(doc.overview_map.calls[-1], [])
        self.assertEqual(self.manager.get_peers_for_doc(doc), [])

        # 重连收到新快照后恢复。
        stub.state = 'active'
        stub._primary_peers = [alice]
        CollabSession._refresh_visible_peers(stub)
        self.assertFalse(stub.peers_stale)
        self.assertEqual(doc.overview_map.calls[-1], [
            dict(alice, _project_id='p1')])


class TestGtkCollabIntegration(unittest.TestCase):
    '''GTK 绑定与防冲突测试；在 test-headless 的 Xvfb 下运行。'''

    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version('Gdk', '4.0')
            gi.require_version('Gtk', '4.0')
            gi.require_version('GtkSource', '5')
            gi.require_version('Adw', '1')
            from gi.repository import Gdk, Gtk, GtkSource, Adw
            Gtk.init_check()
            if Gdk.Display.get_default() is not None:
                Adw.init()
        except Exception as error:
            raise unittest.SkipTest(f'GTK unavailable: {error}')
        cls.Gtk = Gtk
        cls.GtkSource = GtkSource

    def setUp(self):
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text

    def tearDown(self):
        if self._orig_gettext is None:
            if hasattr(builtins, '_'):
                del builtins._
        else:
            builtins._ = self._orig_gettext

    def _make_document(self, filename, text):
        from setzer.document.document import Document

        doc = Document.__new__(Document)
        doc.filename = filename
        doc.source_buffer = self.GtkSource.Buffer()
        doc.source_buffer.set_text(text)
        doc.source_buffer.set_modified(False)
        doc.source_buffer.set_enable_undo(True)
        doc._undo_group_depth = 0
        doc._undo_timeout_id = None
        doc.source_view = self.GtkSource.View.new_with_buffer(doc.source_buffer)
        doc.view = None
        doc.controller = None
        doc.statusbar = None
        doc.save_date = None
        doc._disk_signature = None
        doc._is_shutdown = False
        doc._loading_from_disk = False
        doc._in_undo = False
        doc.line_ending = '\n'
        doc.connected_functions = {}
        return doc

    def _make_workspace(self, root_dir, doc):
        from setzer.helpers.observable import Observable

        class FakeSettings(Observable):
            def __init__(self):
                super().__init__()
                self.values = {
                    'collab_enabled': True,
                    'texwerk_user_name': 'HostUser',
                    'texwerk_directory': '',
                    'texwerk_node_path': '',
                    'texwerk_share_scope': 'local',
                }

            def get_value(self, section, key):
                return self.values.get(key)

            def set_value(self, section, key, value):
                self.values[key] = value
                self.add_change_code('settings_changed', (section, key, value))

        class FakeWorkspace(Observable):
            def __init__(self):
                super().__init__()
                self.settings = FakeSettings()
                self.open_documents = [doc]
                self.project_directories = [root_dir]
                self.active_document = doc
                self.actions = None

            def get_active_document(self):
                return self.active_document

            def get_root_or_active_latex_document(self, document=None):
                return self.active_document

            def get_root_or_active_typst_document(self):
                return None

            def get_collab_session(self):
                return self._collab_session

            def start_collab_session(self, root_dir_arg, project_id=None):
                self._collab_session = _DummySession(self)
                return self._collab_session

            def stop_collab_session(self):
                self._collab_session = None

        ws = FakeWorkspace()
        ws._collab_session = None
        return ws

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_document_binding_diff_undo_guard_and_disconnect(self):
        from setzer.collab.session import CollabSession
        from setzer.document.document import Document

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'main.tex')
            initial = '你好 🌍 abc\n'
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(initial)
            doc = self._make_document(path, initial)
            ws = self._make_workspace(root, doc)

            class FakeBridge:
                def __init__(self):
                    self.sent = []
                    self.queue = []
                    self._running = True

                def send(self, cmd):
                    self.sent.append(cmd)
                    return True

                def drain_pending(self, handler, max_items=2000):
                    items = list(self.queue[:max_items])
                    self.queue = self.queue[len(items):]
                    for item in items:
                        handler(item)
                    return len(items)

                def is_running(self):
                    return self._running

            session = CollabSession(ws, root, project_id='p1')
            session.bridge = FakeBridge()
            session.state = 'active'
            session._attach_document(doc)
            self.assertIn('main.tex', session.bindings)
            # 模拟服务端 Y.Text 比本地多出一段（例如协作者已改过）
            remote_text = '远端:' + initial
            session._handle_bridge_message({
                'type': 'attached', 'path': 'main.tex', 'text': remote_text})

            self.assertTrue(doc._collab_managed)
            self.assertFalse(doc.source_buffer.get_enable_undo())
            # 本地非空：用 compute_edits 把本地未保存内容合并进 Y.Text（local_batch）
            local_batches = [c for c in session.bridge.sent if c['cmd'] == 'local_batch']
            self.assertEqual(len(local_batches), 1)
            self.assertEqual(doc.get_all_text(), initial)

            # 模拟本地按键插入：发出精确 local_replace，无回声
            it = doc.source_buffer.get_iter_at_offset(len('你好 🌍'))
            doc.source_buffer.insert(it, 'XYZ')
            replaces = [c for c in session.bridge.sent if c['cmd'] == 'local_replace']
            self.assertEqual(len(replaces), 1)
            self.assertEqual(replaces[0]['text'], 'XYZ')
            sent_before_remote = len(session.bridge.sent)

            # 模拟远端增量：应用到 buffer，且不向 bridge 回传（防回声）
            shadow_before_remote = session.bindings['main.tex'].shadow_text
            new_shadow = 'REMOTE>>' + shadow_before_remote
            session._handle_bridge_message({
                'type': 'text_edits', 'path': 'main.tex',
                'edits': [{'from': 0, 'to': 0, 'text': 'REMOTE>>'}],
                'origin': 'remote'})
            self.assertEqual(doc.get_all_text(), new_shadow)
            self.assertEqual(session.bindings['main.tex'].shadow_text, new_shadow)
            self.assertEqual(len(session.bridge.sent), sent_before_remote,
                             '远端编辑不得回传 local_replace 形成回声')

            # 远端应用期间不记录脏行高亮
            doc._collab_applying_remote = True
            self.assertFalse(Document._records_user_edits(doc))
            doc._collab_applying_remote = False

            # save_to_disk 在协作模式下不覆盖服务端已写入的磁盘文件
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('SERVER_DISK_CONTENT')
            doc.source_buffer.set_modified(True)
            self.assertTrue(doc.save_to_disk())
            with open(path, 'r', encoding='utf-8') as handle:
                self.assertEqual(handle.read(), 'SERVER_DISK_CONTENT')
            self.assertFalse(doc.source_buffer.get_modified())

            # save_date_loop 跳过受管文档
            from setzer.document.document_controller import DocumentController
            ctrl = DocumentController.__new__(DocumentController)
            ctrl.document = doc
            self.assertTrue(ctrl.save_date_loop())

            # Actions 重定向
            from setzer.workspace.actions.actions import Actions
            calls = []

            class RecordingCollab:
                def handles_document(self, d):
                    return d is doc

                def can_undo(self, d):
                    return True

                def can_redo(self, d):
                    return False

                def undo(self, d):
                    calls.append('undo')

                def redo(self, d):
                    calls.append('redo')

                def save(self, d):
                    calls.append('save')

                def compile(self):
                    calls.append('compile')

            actions = Actions.__new__(Actions)
            ws._collab_session = RecordingCollab()
            actions.workspace = ws
            actions.undo()
            actions.redo()
            actions.save()
            actions.build()
            actions.save_and_build()
            self.assertEqual(calls, ['undo', 'redo', 'save', 'compile', 'save'])
            self.assertTrue(session.can_undo(doc) is False)  # binding.can_undo 默认 False，由 undo_state 驱动
            session._handle_bridge_message({'type': 'undo_state', 'path': 'main.tex',
                                            'can_undo': True, 'can_redo': True})
            self.assertTrue(session.can_undo(doc))
            self.assertTrue(session.can_redo(doc))

            # 停止后恢复本地状态、恢复 undo 设置，且 Observable 回调全部断开
            session.stop(block=True)
            self.assertFalse(doc._collab_managed)
            self.assertTrue(doc.source_buffer.get_enable_undo())
            self.assertFalse(session.handles_document(doc))
            self.assertEqual(ws.connected_functions.get('new_document'), None)
            self.assertEqual(ws.connected_functions.get('document_removed'), None)
            self.assertEqual(ws.connected_functions.get('new_active_document'), None)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_new_document_joins_after_save_and_rebinds_on_save_as(self):
        from setzer.collab.session import CollabSession

        with tempfile.TemporaryDirectory() as root:
            doc = self._make_document(None, 'hello')
            doc._content_unavailable = False
            ws = self._make_workspace(root, doc)

            class FakeBridge:
                def __init__(self):
                    self.sent = []

                def send(self, cmd):
                    self.sent.append(cmd)
                    return True

                def is_running(self):
                    return True

            session = CollabSession(ws, root, project_id='p1')
            session.bridge = FakeBridge()
            session.state = 'active'

            # 新建的未命名文档本身没有路径：不建绑定，但开始监听 filename_change
            session._on_workspace_new_document(ws, doc)
            self.assertEqual(session.bindings, {})
            self.assertIn('filename_change', doc.connected_functions)

            # 首次保存到共享目录：自动绑定并通知 sidecar attach
            saved_path = os.path.join(root, 'new.tex')
            with open(saved_path, 'w', encoding='utf-8') as handle:
                handle.write('hello')
            doc.set_filename(saved_path)
            self.assertIn('new.tex', session.bindings)
            self.assertEqual(session.bindings['new.tex'].document, doc)
            self.assertTrue(doc._collab_managed)
            self.assertFalse(doc.source_buffer.get_enable_undo())
            self.assertIn({'cmd': 'attach', 'path': 'new.tex'}, session.bridge.sent)
            session._handle_bridge_message(
                {'type': 'attached', 'path': 'new.tex', 'text': 'hello'})
            self.assertTrue(session.bindings['new.tex'].attached)

            # 另存为共享目录内的新路径：解绑旧路径并绑定新路径
            renamed_path = os.path.join(root, 'renamed.tex')
            with open(renamed_path, 'w', encoding='utf-8') as handle:
                handle.write('hello')
            doc.set_filename(renamed_path)
            self.assertEqual(list(session.bindings), ['renamed.tex'])
            self.assertEqual(session.bindings['renamed.tex'].document, doc)
            self.assertIn({'cmd': 'detach', 'path': 'new.tex'}, session.bridge.sent)
            self.assertIn({'cmd': 'attach', 'path': 'renamed.tex'}, session.bridge.sent)

            # 另存为共享目录外：解绑并恢复本地管理状态
            with tempfile.TemporaryDirectory() as outside_root:
                outside_path = os.path.join(outside_root, 'outside.tex')
                doc.set_filename(outside_path)
                self.assertEqual(session.bindings, {})
                self.assertFalse(doc._collab_managed)
                self.assertTrue(doc.source_buffer.get_enable_undo())

            session.stop(block=True)
            self.assertIsNone(doc.connected_functions.get('filename_change'))

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_extra_shared_project_document_binds_and_routes_to_its_channel(self):
        from setzer.collab.session import CollabSession, _ProjectChannel

        class FakeBridge:
            def __init__(self):
                self.sent = []

            def send(self, cmd):
                self.sent.append(cmd)
                return True

            def is_running(self):
                return True

            def drain_pending(self, handler, max_items=2000):
                return 0

        with tempfile.TemporaryDirectory() as root_tmp:
            d1 = os.path.join(root_tmp, 'one')
            d2 = os.path.join(root_tmp, 'two')
            os.makedirs(d1)
            os.makedirs(d2)
            p1 = os.path.join(d1, 'main.tex')
            p2 = os.path.join(d2, 'main.tex')
            with open(p1, 'w', encoding='utf-8') as handle:
                handle.write('one')
            with open(p2, 'w', encoding='utf-8') as handle:
                handle.write('two')

            doc1 = self._make_document(p1, 'one')
            doc2 = self._make_document(p2, 'two')
            doc1._content_unavailable = False
            doc2._content_unavailable = False
            ws = self._make_workspace(d1, doc1)
            ws.open_documents = [doc1, doc2]
            ws.project_directories = [d1, d2]

            session = CollabSession(ws, d1, project_id='p1')
            session.state = 'active'
            session.shared_projects = [('p1', os.path.realpath(d1)),
                                       ('p2', os.path.realpath(d2))]
            session.bridge = FakeBridge()
            channel = _ProjectChannel('p2', d2)
            channel.bridge = FakeBridge()
            channel.synced = True
            session._extra_channels = {'p2': channel}

            self.assertTrue(session.is_filename_in_shared_scope(p2))
            self.assertIs(session.get_project_bridge('p2'), channel.bridge)

            session._attach_open_documents()
            self.assertIn('main.tex', session.bindings)
            self.assertIn('main.tex', channel.bindings)
            self.assertIs(channel.bindings['main.tex'].document, doc2)
            self.assertTrue(doc2._collab_managed)
            self.assertEqual(
                {'cmd': 'attach', 'path': 'main.tex'}, channel.bridge.sent[-1])
            self.assertEqual(len(session.bridge.sent), 1)

            session._handle_extra_bridge_message(
                channel, {'type': 'attached', 'path': 'main.tex', 'text': 'two'})
            binding2 = channel.bindings['main.tex']
            self.assertTrue(binding2.attached)

            # 远端编辑只落到对应项目的文档
            session._handle_extra_bridge_message(channel, {
                'type': 'text_edits', 'path': 'main.tex',
                'edits': [{'from': 0, 'to': 3, 'text': 'TWO'}]})
            self.assertEqual(doc2.get_all_text(), 'TWO')
            self.assertEqual(doc1.get_all_text(), 'one')
            self.assertEqual(binding2.shadow_text, 'TWO')

            # 本地编辑通过该项目的 sidecar 发送，不串到主项目
            channel.bridge.sent.clear()
            session.bridge.sent.clear()
            buf2 = doc2.source_buffer
            buf2.insert(buf2.get_end_iter(), '!')
            self.assertIn('!', [c.get('text') for c in channel.bridge.sent
                                if c.get('cmd') == 'local_replace'])
            self.assertEqual(session.bridge.sent, [])

            # 新建未命名文档首次保存进额外共享项目目录 → 绑定到该项目
            doc3 = self._make_document(None, 'new')
            doc3._content_unavailable = False
            ws.open_documents = [doc1, doc2, doc3]
            session._on_workspace_new_document(ws, doc3)
            extra_path = os.path.join(d2, 'extra.tex')
            with open(extra_path, 'w', encoding='utf-8') as handle:
                handle.write('new')
            doc3.set_filename(extra_path)
            self.assertIn('extra.tex', channel.bindings)
            self.assertIs(channel.bindings['extra.tex'].document, doc3)

            # 额外项目文档另存为到主项目目录 → 从额外通道解绑并换绑主项目
            moved_path = os.path.join(d1, 'moved.tex')
            with open(moved_path, 'w', encoding='utf-8') as handle:
                handle.write('TWO')
            doc2.set_filename(moved_path)
            self.assertNotIn('main.tex', channel.bindings)
            self.assertIn('moved.tex', session.bindings)
            self.assertIs(session.bindings['moved.tex'].document, doc2)

            session.stop(block=True)
            self.assertEqual(session.bindings, {})
            self.assertEqual(channel.bindings, {})

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_shareable_filter_and_project_dir_resolution(self):
        from setzer.collab.session import is_shareable_text_file, project_directory_for_document

        with tempfile.TemporaryDirectory() as root:
            sub = os.path.join(root, 'chapters')
            os.makedirs(sub)
            tex = os.path.join(sub, 'ch1.tex')
            with open(tex, 'w', encoding='utf-8') as handle:
                handle.write('hi')
            pdf = os.path.join(root, 'a.pdf')
            with open(pdf, 'wb') as handle:
                handle.write(b'%PDF-1.4\x00')
            self.assertTrue(is_shareable_text_file(tex))
            self.assertFalse(is_shareable_text_file(pdf))

            doc = self._make_document(tex, 'hi')
            ws = self._make_workspace(root, doc)
            ws.project_directories = [root, sub]
            self.assertEqual(project_directory_for_document(ws, doc), sub)
            ws.project_directories = []
            root_tex = os.path.join(root, 'root.tex')
            with open(root_tex, 'w', encoding='utf-8') as handle:
                handle.write('root')
            doc_root = self._make_document(root_tex, 'root')
            ws.get_root_or_active_latex_document = lambda document=None: doc_root
            self.assertEqual(project_directory_for_document(ws, doc), root)
            ws.get_root_or_active_latex_document = lambda document=None: doc
            self.assertEqual(project_directory_for_document(ws, doc), sub)

            class FakeRootDoc:
                def get_filename(self):
                    return root_tex
            ws.get_root_or_active_latex_document = lambda document=None: FakeRootDoc()
            self.assertEqual(project_directory_for_document(ws, doc), root)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_full_session_live_sync_with_browser_peer(self):
        ready, reason = runtime_ready_for_integration()
        if not ready:
            self.skipTest(reason)
        from gi.repository import GLib
        from urllib.parse import quote
        from setzer.collab.session import CollabSession

        checkout = os.path.realpath(texwerk_checkout_for_tests())
        root = tempfile.mkdtemp(prefix='tw-gtk-session-')
        project_id = 'gtkhost'
        main_path = os.path.join(root, 'main.tex')
        initial = 'start 🌍 body\n'
        with open(main_path, 'w', encoding='utf-8') as handle:
            handle.write(initial)
        doc = self._make_document(main_path, initial)
        ws = self._make_workspace(root, doc)
        ws.settings.values['texwerk_directory'] = checkout
        ws.settings.values['texwerk_share_scope'] = 'local'

        def pump(duration):
            end = time.monotonic() + duration
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.015)

        session = CollabSession(ws, root, project_id=project_id)
        peer = _SidecarClient(checkout, 'BrowserPeer')
        try:
            self.assertTrue(session.start())
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline and session.state != 'active':
                pump(0.05)
            self.assertEqual(session.state, 'active',
                             f'expected active session, got {session.state} ({session.state_detail})')
            # attach 绑定对象创建即开启 _collab_managed 保护；增量同步待 attach 握手完成后开始
            self.assertTrue(session.is_document_managed(doc))
            deadline = time.monotonic() + 10
            binding = session.get_binding_for_document(doc)
            while time.monotonic() < deadline and (binding is None or not binding.attached):
                pump(0.05)
                binding = session.get_binding_for_document(doc)
            self.assertIsNotNone(binding)
            self.assertTrue(binding.attached)
            self.assertTrue(session.handles_document(doc))
            pump(0.1)
            self.assertEqual(binding.shadow_text, initial)

            # 浏览器协作者上线并 attach
            peer.start()
            peer_url = (session.base_url.replace('http://', 'ws://', 1)
                        + '/ws?project=' + quote(project_id, safe='') + '&name=BrowserPeer')
            peer.send({'cmd': 'connect', 'url': peer_url})
            peer.wait_for(lambda m: m.get('type') == 'synced', timeout=10, description='peer synced')
            peer.send({'cmd': 'attach', 'path': 'main.tex'})
            peer.wait_for(lambda m: m.get('type') == 'attached' and m.get('path') == 'main.tex',
                          description='peer attached')
            pump(0.2)

            # 1) 本地 GTK buffer 输入 → 浏览器端收到；远端再插一段 → GTK buffer 更新且不回声
            offset_1 = len('start 🌍')
            doc.source_buffer.insert(doc.source_buffer.get_iter_at_offset(offset_1), '本地')
            expected_1 = 'start 🌍本地 body\n'
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and peer.texts.get('main.tex') != expected_1:
                pump(0.04)
            self.assertEqual(peer.texts.get('main.tex'), expected_1)
            self.assertEqual(doc.get_all_text(), expected_1)

            peer.send({'cmd': 'local_replace', 'path': 'main.tex',
                       'from': 0, 'to': 0, 'text': 'REMOTE/'})
            expected_2 = 'REMOTE/' + expected_1
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and doc.get_all_text() != expected_2:
                pump(0.04)
            self.assertEqual(doc.get_all_text(), expected_2)
            pump(0.3)
            self.assertEqual(peer.texts.get('main.tex'), expected_2, '远端编辑不得回声翻倍')
            self.assertEqual(binding.shadow_text, expected_2)

            # 2) 只撤销本地自己的编辑，浏览器端的前缀保留
            session.undo(doc)
            expected_3 = 'REMOTE/' + initial
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and (doc.get_all_text() != expected_3
                                                  or peer.texts.get('main.tex') != expected_3):
                pump(0.04)
            self.assertEqual(doc.get_all_text(), expected_3)
            self.assertEqual(peer.texts.get('main.tex'), expected_3)
            self.assertEqual(binding.shadow_text, expected_3)

            # 3) 等服务端 120ms 落盘 + 700ms 基线对齐，无 mtime 冲突弹窗/重载
            deadline = time.monotonic() + 6
            disk_ok = False
            while time.monotonic() < deadline and not disk_ok:
                pump(0.2)
                with open(main_path, 'rb') as handle:
                    disk_ok = handle.read().decode('utf-8') == expected_3
            self.assertTrue(disk_ok, '服务端必须把合并结果写回原目录原文件')
            pump(1.4)  # 跨过一次 700ms baseline 检查
            self.assertEqual(doc.get_all_text(), expected_3)
            self.assertFalse(doc.source_buffer.get_modified())
        finally:
            session.stop(block=True)
            peer.stop()
            self.assertFalse(doc._collab_managed)
            shutil.rmtree(root, ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_extra_project_local_sync_with_browser_peer(self):
        ready, reason = runtime_ready_for_integration()
        if not ready:
            self.skipTest(reason)
        from gi.repository import GLib
        from urllib.parse import quote
        from setzer.collab.session import CollabSession

        checkout = os.path.realpath(texwerk_checkout_for_tests())
        root_tmp = tempfile.mkdtemp(prefix='tw-gtk-extra-')
        d1 = os.path.join(root_tmp, 'primary')
        d2 = os.path.join(root_tmp, 'extra')
        os.makedirs(d1)
        os.makedirs(d2)
        p1 = os.path.join(d1, 'main.tex')
        p2 = os.path.join(d2, 'main.tex')
        with open(p1, 'w', encoding='utf-8') as handle:
            handle.write('one')
        with open(p2, 'w', encoding='utf-8') as handle:
            handle.write('two')
        doc1 = self._make_document(p1, 'one')
        doc2 = self._make_document(p2, 'two')
        ws = self._make_workspace(d1, doc1)
        ws.open_documents = [doc1, doc2]
        ws.project_directories = [d1, d2]
        ws.settings.values['texwerk_directory'] = checkout
        ws.settings.values['texwerk_share_scope'] = 'local'

        def pump(duration):
            end = time.monotonic() + duration
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.015)

        session = CollabSession(ws, d1, project_id='hostp1')
        peer = _SidecarClient(checkout, 'BrowserPeer')
        try:
            self.assertTrue(session.start())
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline and session.state != 'active':
                pump(0.05)
            self.assertEqual(session.state, 'active',
                             f'expected active, got {session.state} ({session.state_detail})')
            self.assertEqual(len(session._extra_channels), 1)
            extra_pid, extra_channel = next(iter(session._extra_channels.items()))
            self.assertEqual(extra_pid, 'extra')
            binding = session.get_binding_for_document(doc2)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and (binding is None or not binding.attached):
                pump(0.05)
                binding = session.get_binding_for_document(doc2)
            self.assertIsNotNone(binding)
            self.assertIs(binding.channel, extra_channel)
            self.assertTrue(binding.attached)
            self.assertTrue(session.is_document_managed(doc2))

            peer.start()
            peer_url = (session.base_url.replace('http://', 'ws://', 1)
                        + '/ws?project=' + quote(extra_pid, safe='') + '&name=BrowserPeer')
            peer.send({'cmd': 'connect', 'url': peer_url})
            peer.wait_for(lambda m: m.get('type') == 'synced', timeout=10, description='peer synced')
            peer.send({'cmd': 'attach', 'path': 'main.tex'})
            peer.wait_for(lambda m: m.get('type') == 'attached' and m.get('path') == 'main.tex',
                          timeout=8, description='peer attached')

            # 浏览器编辑额外共享项目 → 本机 NeoSetzer 文档收到增量
            peer.send({'cmd': 'local_replace', 'path': 'main.tex',
                       'from': 3, 'to': 3, 'text': ' phone', 'seq': 1})
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and doc2.get_all_text() != 'two phone':
                pump(0.05)
            self.assertEqual(doc2.get_all_text(), 'two phone')
            self.assertEqual(doc1.get_all_text(), 'one')

            # 本机编辑额外共享项目 → 浏览器收到增量
            buf2 = doc2.source_buffer
            buf2.insert(buf2.get_end_iter(), '!')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and peer.texts.get('main.tex') != 'two phone!':
                pump(0.05)
            self.assertEqual(peer.texts.get('main.tex'), 'two phone!')
        finally:
            try:
                peer.stop()
            except Exception:
                pass
            session.stop(block=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_multiproject_webui_picker_chat_agent_and_comments(self):
        ready, reason = runtime_ready_for_integration()
        if not ready:
            self.skipTest(reason)
        chrome = '/usr/bin/google-chrome' if os.path.isfile('/usr/bin/google-chrome') else '/usr/bin/chromium'
        if not os.path.isfile(chrome):
            self.skipTest('chromium/google-chrome not installed')
        import json as _json
        import subprocess
        from gi.repository import GLib
        from setzer.collab.agent_mirror import set_agent_chat_target
        from setzer.collab.session import CollabSession

        checkout = os.path.realpath(texwerk_checkout_for_tests())
        if not os.path.isdir(os.path.join(checkout, 'node_modules', 'playwright-core')):
            self.skipTest('playwright-core not installed in TeXWerk checkout')

        root_tmp = tempfile.mkdtemp(prefix='tw-mp-web-e2e-')
        d1 = os.path.join(root_tmp, 'primary')
        d2 = os.path.join(root_tmp, 'webextra')
        os.makedirs(d1)
        os.makedirs(d2)
        p1 = os.path.join(d1, 'main.tex')
        p2 = os.path.join(d2, 'main.tex')
        with open(p1, 'w', encoding='utf-8') as handle:
            handle.write('alpha primary\nsecond line\n')
        with open(p2, 'w', encoding='utf-8') as handle:
            handle.write('beta extra\nsecond line\n')
        doc1 = self._make_document(p1, 'alpha primary\nsecond line\n')
        doc2 = self._make_document(p2, 'beta extra\nsecond line\n')
        ws = self._make_workspace(d1, doc1)
        ws.open_documents = [doc1, doc2]
        ws.project_directories = [d1, d2]
        ws.settings.values['texwerk_directory'] = checkout
        ws.settings.values['texwerk_share_scope'] = 'local'

        def pump(duration):
            end = time.monotonic() + duration
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.015)

        def pump_until(pred, timeout):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if pred():
                    return True
                pump(0.05)
            return bool(pred())

        session = CollabSession(ws, d1, project_id='hostp1')
        out_path = os.path.join(root_tmp, 'web_e2e_result.json')
        script_path = os.path.join(checkout, f'.neosetzer-mp-web-e2e-{os.getpid()}.mjs')
        proc = None

        class _RecordingAgent(object):
            def __init__(self):
                self.sent = []

            def send(self, prompt, root_dir):
                self.sent.append((prompt, root_dir))
                return True, ''

        js_script = r'''import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { chromium } from 'playwright-core';

const base = process.env.MP_E2E_BASE;
const p1 = process.env.MP_E2E_P1;
const p2 = process.env.MP_E2E_P2;
const outPath = process.env.MP_E2E_OUT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const steps = [];

async function until(label, fn, arg = null, timeoutMs = 20000) {
  const end = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < end) {
    try {
      last = await page.evaluate(fn, arg);
      if (last) return last;
    } catch (e) {
      last = String(e?.message || e);
    }
    await sleep(250);
  }
  throw new Error(`timeout waiting for ${label}; last=${JSON.stringify(last)}`);
}

async function openPickerAndSwitch(target) {
  await until('open picker via brand', () => {
    const b = document.querySelector('.brand');
    if (!b) return false;
    b.click();
    return true;
  });
  await until('picker lists both projects', ([a, b]) => {
    const names = [...document.querySelectorAll('.picker-overlay .picker-name')].map((e) => e.textContent || '');
    return (names.includes(a) && names.includes(b)) ? names : false;
  }, [p1, p2]);
  await until(`click picker row ${target}`, (id) => {
    const row = [...document.querySelectorAll('.picker-overlay button.picker-row')]
      .find((r) => r.querySelector('.picker-name')?.textContent === id);
    if (!row) return false;
    row.click();
    return true;
  }, target);
  await until(`url project=${target}`, (id) => new URL(location.href).searchParams.get('project') === id, target, 15000);
  await page.reload();
  await until('brand after reload', () => Boolean(document.querySelector('.brand')));
}

async function selectViewerTab(label) {
  await until(`click viewer tab ${label}`, (name) => {
    const tab = [...document.querySelectorAll('.viewer-tabs .tab')]
      .find((e) => (e.textContent || '').trim().startsWith(name));
    if (!tab) return false;
    tab.click();
    return true;
  }, label);
  await sleep(250);
}

function sendChatIntoDom(text) {
  const box = document.querySelector('.chat-input');
  if (!box || box.offsetParent === null) return false;
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
  setter.call(box, text);
  box.dispatchEvent(new Event('input', { bubbles: true }));
  const btn = document.querySelector('.chat-compose button.primary');
  if (!btn) return false;
  btn.click();
  return true;
}

const browser = await chromium.launch({
  executablePath: process.env.MP_E2E_CHROME,
  args: ['--no-sandbox', '--disable-gpu'],
});
let page;
try {
  page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  await page.addInitScript(() => { localStorage.setItem('texwerk-name', 'WebE2E'); });
  await page.goto(`${base}/?project=${encodeURIComponent(p1)}`);
  await until('initial brand', () => Boolean(document.querySelector('.brand')));

  await openPickerAndSwitch(p2);
  steps.push('picker switch p1 -> p2');

  await selectViewerTab('Comments');
  await until('p2 comments visible and p1 absent', () => {
    const t = document.querySelector('.comments-view')?.textContent || '';
    return t.includes('p2 seed comment beta') && !t.includes('p1 seed comment alpha');
  });
  await until('reply box filled and submitted', () => {
    const box = document.querySelector('.comments-view textarea.reply-box');
    if (!box) return false;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(box, 'p2 reply from browser');
    box.dispatchEvent(new Event('input', { bubbles: true }));
    box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true }));
    return true;
  });
  await until('p2 reply rendered in WebUI', () => (document.querySelector('.comments-view')?.textContent || '')
    .includes('p2 reply from browser'));
  steps.push('p2 comments isolated and replied in WebUI');

  await selectViewerTab('Chat');
  await until('send p2 chat', sendChatIntoDom, 'p2 chat from browser');
  await until('p2 chat rendered', () => (document.querySelector('.chat-list')?.textContent || '')
    .includes('p2 chat from browser'));
  await until('send p2 @agent', sendChatIntoDom, '@agent route from p2 browser');
  await until('p2 @agent rendered', () => (document.querySelector('.chat-list')?.textContent || '')
    .includes('@agent route from p2 browser'));
  steps.push('p2 chat sent in WebUI');

  await openPickerAndSwitch(p1);
  await selectViewerTab('Chat');
  await until('p1 chat panel loaded', () => {
    const el = document.querySelector('.chat-list');
    return Boolean(el && el.offsetParent !== null);
  });
  await sleep(1500);
  const p1ChatText = await page.evaluate(() => document.querySelector('.chat-list')?.textContent || '');
  assert.ok(!p1ChatText.includes('p2 chat from browser'), 'p2 chat leaked into p1 view: ' + p1ChatText);
  assert.ok(!p1ChatText.includes('@agent route from p2 browser'), 'p2 @agent leaked into p1 view');
  await until('send p1 chat', sendChatIntoDom, 'p1 chat from browser');
  await until('p1 chat rendered', () => (document.querySelector('.chat-list')?.textContent || '')
    .includes('p1 chat from browser'));

  await selectViewerTab('Comments');
  await until('p1 comments isolated', () => {
    const t = document.querySelector('.comments-view')?.textContent || '';
    return t.includes('p1 seed comment alpha') && !t.includes('p2 seed comment beta')
      && !t.includes('p2 reply from browser');
  });
  steps.push('switch back to p1 isolated');

  writeFileSync(outPath, JSON.stringify({ ok: true, steps }));
  await browser.close();
  process.exit(0);
} catch (err) {
  let diag = {};
  try {
    diag = await page.evaluate(() => ({
      url: location.href,
      tabs: [...document.querySelectorAll('.viewer-tabs .tab')].map((e) => e.textContent),
      commentsText: [...document.querySelectorAll('.comments-view')].map((e) => (e.textContent || '').slice(0, 500)),
      chatText: (document.querySelector('.chat-list')?.textContent || '').slice(0, 500),
    }));
  } catch {}
  try { writeFileSync(outPath, JSON.stringify({ ok: false, steps, error: String(err), stack: err?.stack, diag })); } catch {}
  await browser.close().catch(() => {});
  console.error(err);
  process.exit(1);
}
'''
        try:
            self.assertTrue(session.start())
            self.assertTrue(pump_until(lambda: session.state == 'active', 25),
                            f'session state={session.state} detail={session.state_detail}')
            self.assertIn('webextra', session._extra_channels)
            self.assertTrue(pump_until(
                lambda: all(
                    (b := session.get_binding_for_document(d)) is not None and b.attached
                    for d in (doc1, doc2)), 15),
                'both documents must be attached')

            server.api_request(session.base_url, 'hostp1', 'POST', '/api/comments',
                               user_name='WebSeed',
                               body={'op': 'create', 'path': 'main.tex', 'from': 0, 'to': 5,
                                     'text': 'p1 seed comment alpha'})
            server.api_request(session.base_url, 'webextra', 'POST', '/api/comments',
                               user_name='WebSeed',
                               body={'op': 'create', 'path': 'main.tex', 'from': 0, 'to': 4,
                                     'text': 'p2 seed comment beta'})
            self.assertTrue(pump_until(
                lambda: {t.get('_project_id') for t in session.comment_threads} >= {'hostp1', 'webextra'},
                15), f'seed threads not synced: {session.comment_threads}')

            agent1, agent2 = _RecordingAgent(), _RecordingAgent()
            set_agent_chat_target(session, agent1, d1)
            set_agent_chat_target(session, agent2, d2)

            with open(script_path, 'w', encoding='utf-8') as handle:
                handle.write(js_script)
            env = dict(os.environ)
            env.update({
                'MP_E2E_BASE': session.base_url,
                'MP_E2E_P1': 'hostp1',
                'MP_E2E_P2': 'webextra',
                'MP_E2E_OUT': out_path,
                'MP_E2E_CHROME': chrome,
            })
            proc = subprocess.Popen(
                [server.resolve_node_executable() or 'node', script_path],
                cwd=checkout, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 120
            while proc.poll() is None and time.monotonic() < deadline:
                pump(0.05)
            timed_out = proc.poll() is None
            if timed_out:
                proc.kill()
            out, err = proc.communicate(timeout=15)
            self.assertFalse(timed_out, f'WebUI browser E2E timed out.\nSTDOUT:\n{out}\nSTDERR:\n{err}')
            report = {}
            if os.path.isfile(out_path):
                with open(out_path, encoding='utf-8') as handle:
                    report = _json.load(handle)
            self.assertEqual(proc.returncode, 0,
                             f'WebUI E2E failed: {report}\nSTDOUT:\n{out}\nSTDERR:\n{err}')

            # 桌面端聚合数据必须按项目归属正确
            def chat_has(text, pid):
                return any(m.get('text') == text and (m.get('_project_id') or session.project_id) == pid
                           for m in session.chat_messages)

            self.assertTrue(pump_until(
                lambda: (chat_has('p2 chat from browser', 'webextra')
                         and chat_has('@agent route from p2 browser', 'webextra')
                         and chat_has('p1 chat from browser', 'hostp1')), 15),
                f'desktop chat not synced per project: {session.chat_messages}')
            self.assertFalse(chat_has('p2 chat from browser', 'hostp1'))

            t2 = next(t for t in session.comment_threads if 'p2 seed comment beta' in str(t.get('quote')) or
                      any('p2 seed comment beta' in (m.get('text') or '') for m in t.get('messages') or []))
            t1 = next(t for t in session.comment_threads if 'p1 seed comment alpha' in str(t.get('quote')) or
                      any('p1 seed comment alpha' in (m.get('text') or '') for m in t.get('messages') or []))
            self.assertEqual(t2.get('_project_id'), 'webextra')
            self.assertEqual(t1.get('_project_id'), 'hostp1')
            self.assertTrue(any('p2 reply from browser' in (m.get('text') or '')
                                for m in t2.get('messages') or []))
            self.assertFalse(any('p2 reply from browser' in (m.get('text') or '')
                                 for m in t1.get('messages') or []))

            # WebUI 发出的 p2 @agent 只能路由到 p2 的 Agent 目标
            self.assertTrue(pump_until(
                lambda: any('route from p2 browser' in pr for pr, _rd in agent2.sent), 15),
                f'p2 @agent was not relayed to p2 agent: agent1={agent1.sent} agent2={agent2.sent}')
            self.assertFalse(any('route from p2 browser' in pr for pr, _rd in agent1.sent),
                             f'p2 @agent leaked to p1 agent: {agent1.sent}')
            for _pr, rd in agent2.sent:
                self.assertEqual(os.path.realpath(rd), os.path.realpath(d2))
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            if os.path.isfile(script_path):
                try:
                    os.unlink(script_path)
                except OSError:
                    pass
            session.stop(block=True)
            shutil.rmtree(root_tmp, ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_cursor_overlay_draws_remote_peers_offscreen(self):
        import cairo
        from gi.repository import GLib, GtkSource
        from setzer.collab.cursors import (
            CursorOverlayManager, _DARK_TEXT_RGB, _LIGHT_TEXT_RGB, adw_avatar_bright_rgb,
            label_text_color,
        )

        Gtk = self.Gtk
        buffer = GtkSource.Buffer()
        buffer.set_text('hello remote cursor world\n')
        view = GtkSource.View.new_with_buffer(buffer)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(view)
        box = Gtk.Box()
        box.append(scrolled)
        overlay_widget = Gtk.Overlay()
        overlay_widget.set_child(box)
        win = Gtk.Window()
        win.set_default_size(640, 360)
        win.set_child(overlay_widget)
        win.present()
        for _ in range(8):
            while GLib.MainContext.default().iteration(False):
                pass

        doc = type('DocStub', (), {})()
        doc.source_buffer = buffer
        doc.source_view = view
        doc.view = None

        manager = CursorOverlayManager()
        peers = [
            {'name': 'Bob', 'color': '#e01b24', 'file': 'main.tex', 'head': 5, 'anchor': 2},
            {'name': 'Other', 'color': '#3584e4', 'file': 'other.tex', 'head': 1, 'anchor': 1},
        ]
        try:
            manager.update({doc: 'main.tex'}, peers)
            overlay = manager.overlays.get(doc)
            self.assertIsNotNone(overlay)
            self.assertIs(overlay.overlay, overlay_widget)
            self.assertTrue(overlay.draw_area.get_visible())
            # 只分发属于当前文档的协作者
            self.assertEqual(len(overlay.peers), 2 - 1)

            # 直接在 Cairo 离屏表面上跑绘制函数（覆盖 PangoCairo.create_layout 与标签渲染）
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 640, 360)
            ctx = cairo.Context(surface)
            overlay._on_draw(overlay.draw_area, ctx, 640, 360, None)
            data = surface.get_data()
            nonzero_alpha = sum(1 for i in range(3, len(data), 4) if data[i] != 0)
            self.assertGreater(nonzero_alpha, 10)

            # 名牌为光标色实心胶囊（深色光标配白字、浅色光标配深字，对比度自动择优）。
            self.assertEqual(label_text_color((0.878, 0.106, 0.141)), _LIGHT_TEXT_RGB)
            self.assertEqual(label_text_color((0.98, 0.86, 0.25)), _DARK_TEXT_RGB)
            # 光标色按协作者名字取 Adw.Avatar 渐变上端浅亮色标（Bob -> 对应 14 组色板之一），
            # 不再使用 awareness 上报的 peer['color']（上面传的是 #e01b24 红）。
            mr, mg, mb = adw_avatar_bright_rgb('Bob')
            er, eg, eb = round(mr * 255), round(mg * 255), round(mb * 255)
            self.assertNotEqual((er, eg, eb), (224, 27, 36))
            fill_pixels = 0
            for idx in range(0, len(data), 4):
                b, g, r, a = data[idx:idx + 4]
                if a == 255 and abs(r - er) <= 1 and abs(g - eg) <= 1 and abs(b - eb) <= 1:
                    fill_pixels += 1
            # 去掉 2px 宽光标竖线本身（约 24 行 × 2px ≈ 48 像素），胶囊实色底应贡献数百像素。
            self.assertGreater(fill_pixels, 200,
                               '名牌胶囊背景应使用 Adw 同色系光标色实色填充')

            # 其他文件的光标或协作者离开后自动移除叠层
            manager.update({doc: 'main.tex'}, [peers[1]])
            self.assertEqual(manager.overlays, {})
            manager.update({doc: 'main.tex'}, [peers[0]])
            self.assertIsNotNone(manager.overlays.get(doc))
        finally:
            manager.shutdown()
            win.set_child(None)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_header_collab_dialog_builds_and_icons_exist(self):
        import gi
        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from setzer.app.ui_zoom import UIZoomManager
        from setzer.collab.ui import CollabHeaderController

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'main.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('x')
            doc = self._make_document(path, 'x')
            ws = self._make_workspace(root, doc)

            Gtk = self.Gtk

            class FakeHeaderView:
                def __init__(self):
                    self.share_button = Gtk.Button()

            view = FakeHeaderView()
            controller = CollabHeaderController(ws, view)
            # 居中 Adw.Dialog 而非锚定 Popover；宽度取设置页同款 M 档 600。
            self.assertIsInstance(controller.dialog, Adw.Dialog)
            self.assertFalse(hasattr(controller, 'popover'))
            self.assertEqual(controller.dialog.get_content_width(), UIZoomManager.scale_px(600))
            # 总开关开启且有活动已保存文档时顶栏按钮可见；关闭后入口隐藏。
            self.assertTrue(controller.button.get_visible())
            ws.settings.set_value('preferences', 'collab_enabled', False)
            self.assertFalse(controller.button.get_visible())
            ws.settings.set_value('preferences', 'collab_enabled', True)
            self.assertTrue(controller.button.get_visible())

            # 工作区共享对话框入口委托给同一控制器。
            from setzer.workspace.workspace import Workspace
            from unittest import mock
            opened = mock.Mock()
            ws.headerbar = type('FakeHB', (), {'collab_controller': type(
                'FakeCtrl', (), {'open_dialog': opened})()})()
            Workspace.open_collab_share_dialog(ws)
            opened.assert_called_once_with()
            icon_theme = Gtk.IconTheme.get_for_display(view.share_button.get_display())
            for icon in ('folder-publicshare-symbolic', 'screen-shared-symbolic',
                         'edit-copy-symbolic', 'object-select-symbolic', 'web-browser-symbolic'):
                self.assertTrue(icon_theme.has_icon(icon), f'missing icon: {icon}')

            # setup 分支与 ready 分支都能无异常构建
            controller._build_content(('setup', 'idle'))
            controller._build_content(('ready', 'idle'))
            self.assertIsNotNone(controller._port_row)
            self.assertTrue(controller._port_row.get_sensitive())
            controller._port_row.set_value(61234)
            self.assertEqual(ws.settings.get_value('preferences', 'texwerk_share_port'), 61234)
            controller._port_row.set_value(0)
            self.assertEqual(ws.settings.get_value('preferences', 'texwerk_share_port'), 0)
            controller._build_content(('ready', 'starting'))
            self.assertFalse(controller._port_row.get_sensitive())
            self.assertIn('61234', controller._friendly_reason('port_in_use:61234'))
            dummy = _DummySession(ws)
            dummy.state = 'active'
            dummy.share_url = 'http://192.168.31.107:43210/?project=p1'
            ws._collab_session = dummy
            controller._sync_session_subscription()
            controller._build_content(('ready', 'active'))
            self.assertEqual(controller._link_entry.get_text(), dummy.share_url)
            self.assertIsNotNone(controller._members_label.get_label())
            self.assertIsNotNone(controller._agent_button)
            self.assertEqual(controller._agent_button.get_label(), 'Agent / Local Editor…')
            self.assertTrue(controller._agent_button.get_tooltip_text())
            self.assertNotIn('flat', controller._agent_button.get_css_classes())
            self.assertTrue(controller._agent_button.get_hexpand())
            self.assertEqual(controller._agent_button.get_halign(), self.Gtk.Align.FILL)
            # 局域网 URL 显示可扫码二维码；127.0.0.1 回环链接对手机无意义，自动隐藏。
            self.assertTrue(controller._qr_widget.get_visible())
            matrix = controller._qr_widget.get_matrix()
            self.assertIsNotNone(matrix)
            self.assertGreaterEqual(len(matrix), 21)
            dummy.share_url = 'http://127.0.0.1:43210/?project=p1'
            controller._update_dynamic_labels()
            self.assertFalse(controller._qr_box.get_visible())
            dummy.share_url = 'http://192.168.31.107:43210/?project=p1'
            controller._update_dynamic_labels()
            self.assertTrue(controller._qr_box.get_visible())

            # 左上角 HeaderBar 按钮：仅保留强调色 Start/Stop Sharing；Open Comments & Chat
            # 移到编辑区右上角 CollabPresenceCapsule 里，不在弹窗 HeaderBar 中。
            saved_probe = controller._texwerk_probe
            controller._texwerk_probe = {'ok': True, 'external_compile': True}
            header_overlay = Gtk.Overlay()
            doc.view = type('FakeDocView', (), {'overlay': header_overlay, 'content_stack': None})()
            dummy.root_dir = root
            controller.update_visibility()
            controller._update_capsule()
            controller._update_header_buttons()
            header_share = controller.dialog.share_toggle_button
            header_discuss = controller.capsule.discuss_button
            self.assertIs(controller.capsule.get_parent(), header_overlay)
            self.assertTrue(controller.capsule.get_visible())
            self.assertFalse(header_overlay.get_measure_overlay(controller.capsule))
            self.assertIn('suggested-action', header_share.get_css_classes())
            self.assertTrue(header_share.get_visible())
            self.assertEqual(header_share.get_label(), 'Stop Sharing')
            self.assertEqual(header_share.get_tooltip_text(), 'Stop Sharing')
            self.assertTrue(header_discuss.get_visible())
            self.assertTrue(header_discuss.get_tooltip_text())
            self.assertEqual(header_discuss.get_tooltip_text(), 'Open Comments & Chat')
            # 纯图标：除右上角数量角标外没有文字标签子控件，内部有 Gtk.Image 图标。
            badge_label = controller.capsule.discuss_badge

            # 弹窗 HeaderBar 里不再有评论与聊天按钮（pack_start 的子项只有 share_toggle_button）。
            hb_child = controller.dialog.headerbar.get_first_child()
            header_widgets = []
            while hb_child is not None:
                header_widgets.append(hb_child)
                hb_child = hb_child.get_next_sibling()
            self.assertNotIn(header_discuss, header_widgets)

            def has_label(widget):
                if widget is badge_label:
                    return False
                child = widget.get_first_child()
                while child is not None:
                    if isinstance(child, Gtk.Label) and child.get_label():
                        return True
                    if has_label(child):
                        return True
                    child = child.get_next_sibling()
                return False

            def find_image(widget):
                if isinstance(widget, Gtk.Image):
                    return widget
                child = widget.get_first_child()
                while child is not None:
                    found = find_image(child)
                    if found is not None:
                        return found
                    child = child.get_next_sibling()
                return None

            self.assertFalse(has_label(header_discuss))
            self.assertIsNotNone(find_image(header_discuss))
            self.assertIsInstance(header_discuss.get_first_child(), Gtk.Image)

            # 角标：未处理评论 + 未读聊天合计，超过 99 显示 99+，tooltip 列出明细；为 0 时隐藏。
            # 角标显隐与数值长度都不得改变按钮测量尺寸，图标也不加边距（按钮保持方形、图标居中）。
            icon_widget = find_image(header_discuss)
            self.assertEqual(icon_widget.get_margin_end(), 0)
            self.assertEqual(icon_widget.get_margin_top(), 0)
            self.assertEqual(icon_widget.get_margin_start(), 0)
            self.assertEqual(icon_widget.get_margin_bottom(), 0)
            def btn_size(btn):
                w_min, w_nat, _, _ = btn.measure(Gtk.Orientation.HORIZONTAL, -1)
                h_min, h_nat, _, _ = btn.measure(Gtk.Orientation.VERTICAL, -1)
                return w_min, w_nat, h_min, h_nat

            base_size = btn_size(header_discuss)
            self.assertEqual(base_size[0], base_size[2], '胶囊内评论按钮应为正方形圆形按钮')
            self.assertFalse(badge_label.get_visible())
            dummy.open_comment_count = 2
            dummy.unread_chat_count = 3
            controller._update_dynamic_labels()
            self.assertTrue(badge_label.get_visible())
            self.assertEqual(badge_label.get_label(), '5')
            tip = header_discuss.get_tooltip_text()
            self.assertIn('Open Comments & Chat', tip)
            self.assertIn('Open comments: 2', tip)
            self.assertIn('Unread chat: 3', tip)
            dummy.open_comment_count = 120
            dummy.unread_chat_count = 0
            controller._update_dynamic_labels()
            self.assertEqual(badge_label.get_label(), '99+')
            self.assertIn('Open comments: 120', header_discuss.get_tooltip_text())
            self.assertNotIn('Unread chat:', header_discuss.get_tooltip_text())
            self.assertEqual(btn_size(header_discuss), base_size)
            dummy.open_comment_count = 0
            controller._update_dynamic_labels()
            self.assertFalse(badge_label.get_visible())
            self.assertEqual(btn_size(header_discuss), base_size)
            self.assertEqual(header_discuss.get_tooltip_text(), 'Open Comments & Chat')

            # 点击分发：active 时走 stop，idle 时走 start；idle 下标签切回 Start Sharing。
            called = []
            orig_start, orig_stop = controller._on_start_clicked, controller._on_stop_clicked
            controller._on_start_clicked = lambda b: called.append('start')
            controller._on_stop_clicked = lambda b: called.append('stop')
            header_share.emit('clicked')
            self.assertEqual(called, ['stop'])
            dummy.state = 'idle'
            controller._update_dynamic_labels()
            self.assertEqual(header_share.get_label(), 'Start Sharing')
            self.assertEqual(header_share.get_tooltip_text(), 'Start Sharing')
            header_share.emit('clicked')
            self.assertEqual(called, ['stop', 'start'])
            controller._on_start_clicked, controller._on_stop_clicked = orig_start, orig_stop
            dummy.state = 'active'
            controller._update_dynamic_labels()

            # 正文里已移除 Build Now、底部 Start/Stop Sharing 与 Open Comments & Chat 大按钮。
            def walk(widget):
                yield widget
                child = widget.get_first_child()
                while child is not None:
                    yield from walk(child)
                    child = child.get_next_sibling()

            content_labels = [
                w.get_label() for w in walk(controller._content) if isinstance(w, Gtk.Button)
            ]
            self.assertNotIn('Build Now', content_labels)
            self.assertNotIn('Stop Sharing', content_labels)
            self.assertNotIn('Start Sharing', content_labels)
            self.assertNotIn('Open Comments & Chat', content_labels)
            # 弹窗正文及我们添加的 HeaderBar 按钮都必须有非空 tooltip。
            buttons = [w for w in walk(controller._content) if isinstance(w, Gtk.Button)]
            buttons.extend([header_share, header_discuss])
            for btn in buttons:
                self.assertTrue(btn.get_tooltip_text(),
                                f'按钮缺少 tooltip: {btn.get_label() or btn.get_icon_name()}')

            # 协作者 boxed list 在底部说明文字上方，紧接二维码/等待提示。
            self.assertIsNotNone(controller._members_list)
            self.assertIn('boxed-list', controller._members_list.get_css_classes())
            self.assertFalse(controller._members_group.get_visible())
            self.assertTrue(controller._members_label.get_visible())
            content_children = []
            child = controller._content.get_first_child()
            while child is not None:
                content_children.append(child)
                child = child.get_next_sibling()
            notes_box = controller._comments_label.get_parent()
            self.assertLess(content_children.index(controller._qr_box),
                            content_children.index(controller._members_group))
            self.assertLess(content_children.index(controller._members_label),
                            content_children.index(controller._members_group))
            self.assertLess(content_children.index(controller._members_group),
                            content_children.index(notes_box))
            self.assertIs(controller._compile_label.get_parent(), notes_box)
            self.assertIs(controller._compiler_info_label.get_parent(), notes_box)
            self.assertEqual(content_children[-1], notes_box)

            dummy.get_member_names = lambda: ['Charlotte Han', 'Owen Berat', 'Charlotte Han']
            controller._update_dynamic_labels()
            self.assertTrue(controller._members_group.get_visible())
            self.assertFalse(controller._members_label.get_visible())
            self.assertIn('2', controller._members_group.get_title())

            def list_rows():
                out = []
                row = controller._members_list.get_first_child()
                while row is not None:
                    out.append(row)
                    row = row.get_next_sibling()
                return out

            def find_avatar(widget):
                child = widget.get_first_child()
                while child is not None:
                    if isinstance(child, Adw.Avatar):
                        return child
                    found = find_avatar(child)
                    if found is not None:
                        return found
                    child = child.get_next_sibling()
                return None

            rows = list_rows()
            self.assertEqual(len(rows), 2)
            self.assertIsInstance(rows[0], Adw.ActionRow)
            self.assertEqual(rows[0].get_title(), 'Charlotte Han')
            first_avatar = find_avatar(rows[0])
            self.assertIsNotNone(first_avatar)
            self.assertEqual(first_avatar.get_text(), 'Charlotte Han')
            self.assertTrue(first_avatar.get_show_initials())
            self.assertEqual(first_avatar.get_size(), 32)
            controller._update_dynamic_labels()
            self.assertIs(list_rows()[0], rows[0], '同名单刷新不应重建行')

            # 列表直接放在组内、不套内层 ScrolledWindow，保证 boxed-list 外扩阴影四边不被裁切。
            self.assertNotIsInstance(controller._members_list.get_parent(), Gtk.Viewport)
            self.assertNotIsInstance(controller._members_list.get_parent(), Gtk.ScrolledWindow)
            controller._texwerk_probe = saved_probe

            # peers 字段优先且同名去重；清空后回到等待提示并收起列表。
            dummy.peers = [{'name': 'Frédérique Lopez'}, {'name': 'Frédérique Lopez'}, {'name': ''}]
            controller._update_dynamic_labels()
            rows = list_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].get_title(), 'Frédérique Lopez')
            dummy.peers = []
            dummy.get_member_names = lambda: []
            controller._update_dynamic_labels()
            self.assertFalse(controller._members_group.get_visible())
            self.assertTrue(controller._members_label.get_visible())
            self.assertEqual(
                controller._members_label.get_label(),
                'Waiting for collaborators to open the link…')
            ws.stop_collab_session()
            controller._sync_session_subscription()

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_member_list_keeps_stale_snapshot_while_reconnecting(self):
        import tempfile
        from setzer.collab.session import CollabSession
        from setzer.collab.ui import CollabHeaderController

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'main.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('x')
            doc = self._make_document(path, 'x')
            ws = self._make_workspace(root, doc)
            Gtk = self.Gtk

            class FakeHeaderView:
                def __init__(self):
                    self.share_button = Gtk.Button()

            controller = CollabHeaderController(ws, FakeHeaderView())
            dummy = _DummySession(ws)
            dummy.state = 'active'
            dummy.share_url = 'http://192.168.31.107:43210/?project=p1'
            dummy.root_dir = root
            dummy.peers = [{'clientId': 7, 'name': 'Alice', 'device': 'dev-a'}]
            dummy.peers_stale = False
            ws._collab_session = dummy
            controller._sync_session_subscription()
            controller._build_content(('ready', 'active'))
            controller._update_dynamic_labels()
            self.assertTrue(controller._members_group.get_visible())
            self.assertFalse(controller._members_label.get_visible())
            self.assertNotIn('dimmed', controller._members_list.get_css_classes())

            def list_rows():
                out = []
                row = controller._members_list.get_first_child()
                while row is not None:
                    out.append(row)
                    row = row.get_next_sibling()
                return out

            rows_before = list_rows()
            self.assertEqual(len(rows_before), 1)

            # 掉线：保留旧成员列表并压暗 + 过期提示，而不是清空成 Waiting。
            dummy.state = 'connecting'
            dummy.peers_stale = True
            controller._update_dynamic_labels()
            self.assertTrue(controller._members_group.get_visible())
            self.assertIn('dimmed', controller._members_list.get_css_classes())
            self.assertTrue(controller._members_label.get_visible())
            self.assertEqual(
                controller._members_label.get_label(),
                'Collaborator list may be out of date')
            self.assertIn('dimmed', controller._members_label.get_css_classes())
            self.assertEqual(len(list_rows()), 1)
            self.assertEqual(list_rows()[0].get_title(), 'Alice')

            # 重连并收到新 awareness：恢复正常显示、去掉过期标记。
            dummy.state = 'active'
            dummy.peers_stale = False
            controller._update_dynamic_labels()
            self.assertTrue(controller._members_group.get_visible())
            self.assertNotIn('dimmed', controller._members_list.get_css_classes())
            self.assertFalse(controller._members_label.get_visible())

            # 在线状态下成员确实离开：回到 Waiting，不保留过期标记。
            dummy.peers = []
            controller._update_dynamic_labels()
            self.assertFalse(controller._members_group.get_visible())
            self.assertTrue(controller._members_label.get_visible())
            self.assertEqual(
                controller._members_label.get_label(),
                'Waiting for collaborators to open the link…')

            # 会话侧：断线时保留最后一次在线快照，synced 后空快照才真的清空。
            session = CollabSession(ws, os.path.join(root, 'proj'), project_id='proj')
            session.state = 'active'
            session._handle_bridge_message(
                {'type': 'awareness', 'peers': [{'clientId': 1, 'name': 'Alice'}]})
            self.assertEqual([p['name'] for p in session.peers], ['Alice'])
            self.assertFalse(session.peers_stale)

            session._handle_bridge_message({'type': 'status', 'status': 'disconnected'})
            self.assertTrue(session.peers_stale)
            # sidecar 掉线时会清掉远端 awareness 并发来空列表。
            session._handle_bridge_message({'type': 'awareness', 'peers': []})
            self.assertTrue(session.peers_stale)
            self.assertEqual([p['name'] for p in session.peers], ['Alice'])

            # 重连完成 sync 后服务端重推整份 awareness：此时空列表才是真实状态。
            session.state = 'active'
            session._handle_bridge_message({'type': 'awareness', 'peers': []})
            self.assertFalse(session.peers_stale)
            self.assertEqual(session.peers, [])

            # 从未连上过（没有快照）时，空 awareness 不得伪造成员。
            session._handle_bridge_message({'type': 'status', 'status': 'disconnected'})
            self.assertFalse(session.peers_stale)
            self.assertEqual(session.peers, [])

            ws._collab_session = None

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_collab_collaborator_roles_ui_and_session_api(self):
        import tempfile
        import time
        from unittest import mock
        import gi
        gi.require_version('Adw', '1')
        from gi.repository import Adw, GLib
        from setzer.collab.session import CollabSession
        from setzer.collab.ui import CollabHeaderController

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'main.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('x')
            doc = self._make_document(path, 'x')
            ws = self._make_workspace(root, doc)
            Gtk = self.Gtk

            class FakeHeaderView:
                def __init__(self):
                    self.share_button = Gtk.Button()

            controller = CollabHeaderController(ws, FakeHeaderView())
            dummy = _DummySession(ws)
            dummy.state = 'active'
            dummy.share_url = 'http://192.168.31.107:43210/?project=p1'
            dummy.root_dir = root
            dummy.host_roles_supported = True
            dummy.collaborator_roles = {'device-aaaa-1111': 'view'}
            dummy.role_for_device = lambda device: 'view' if dummy.collaborator_roles.get(device) == 'view' else 'edit'
            calls = []

            def fake_set_role(device, role):
                calls.append((device, role))
                return True

            dummy.set_collaborator_role = fake_set_role
            dummy.peers = [
                {'clientId': 11, 'name': 'Alice', 'device': 'device-aaaa-1111'},
                {'clientId': 12, 'name': 'Bob'},
            ]
            ws._collab_session = dummy
            controller._sync_session_subscription()
            controller._build_content(('ready', 'active'))
            controller._update_dynamic_labels()

            rows = []
            row = controller._members_list.get_first_child()
            while row is not None:
                rows.append(row)
                row = row.get_next_sibling()
            self.assertEqual(len(rows), 2)
            self.assertIsInstance(rows[0], Adw.ComboRow)
            self.assertEqual(rows[0].get_title(), 'Alice')
            self.assertEqual(rows[0].get_selected(), 1)
            self.assertEqual(rows[0].get_model().get_string(0), 'Can edit')
            self.assertEqual(rows[0].get_model().get_string(1), 'View only')
            self.assertIsInstance(rows[1], Adw.ActionRow)
            self.assertNotIsInstance(rows[1], Adw.ComboRow)
            self.assertEqual(rows[1].get_title(), 'Bob')

            # 用户切换下拉：回调会话；程序性同步选中项不得再次触发写回，也不重建行。
            rows[0].set_selected(0)
            self.assertEqual(calls, [('device-aaaa-1111', 'edit')])
            dummy.collaborator_roles['device-aaaa-1111'] = 'edit'
            controller._update_dynamic_labels()
            self.assertEqual(calls, [('device-aaaa-1111', 'edit')])
            self.assertIs(controller._members_list.get_first_child(), rows[0])
            dummy.collaborator_roles['device-aaaa-1111'] = 'view'
            controller._update_dynamic_labels()
            self.assertEqual(rows[0].get_selected(), 1)
            self.assertEqual(calls, [('device-aaaa-1111', 'edit')])

            # 不支持宿主角色时退化为纯头像行。
            dummy.host_roles_supported = False
            controller._update_dynamic_labels()
            self.assertNotIsInstance(controller._members_list.get_first_child(), Adw.ComboRow)

            # 会话侧：拉取/更新宿主角色、失败回滚与旧版服务端退化。
            session = CollabSession(ws, os.path.join(root, 'proj'), project_id='proj')
            session.base_url = 'http://127.0.0.1:9'
            session.control_token = 'tok-123'
            session.state = 'active'
            session.host_roles_supported = True
            requests = []
            listener_calls = []
            session.connect_listener(lambda s: listener_calls.append(dict(s.collaborator_roles)))

            def fake_request(base_url, project_id, method, api_path, **kwargs):
                requests.append((base_url, project_id, method, api_path, kwargs))
                if api_path != '/api/host/roles':
                    raise AssertionError(api_path)
                if kwargs.get('body') is None:
                    return {'roles': {'device-bbbb-2222': 'view'}}
                body = kwargs['body']
                return {'roles': {body['device']: body['role']}}

            def pump_until(pred, timeout=5.0):
                end = time.monotonic() + timeout
                while time.monotonic() < end:
                    while GLib.MainContext.default().iteration(False):
                        pass
                    if pred():
                        return True
                    time.sleep(0.02)
                return bool(pred())

            with mock.patch('setzer.collab.session.api_request', side_effect=fake_request):
                self.assertTrue(session._refresh_collaborator_roles())
                self.assertTrue(pump_until(lambda: session.collaborator_roles.get('device-bbbb-2222') == 'view'))
                self.assertEqual(requests[-1][2:4], ('GET', '/api/host/roles'))
                self.assertEqual(requests[-1][4].get('token'), 'tok-123')
                self.assertEqual(session.role_for_device('device-bbbb-2222'), 'view')
                self.assertEqual(session.role_for_device('unknown-device-1'), 'edit')

                self.assertTrue(session.set_collaborator_role('device-bbbb-2222', 'edit'))
                self.assertTrue(pump_until(lambda: session.role_for_device('device-bbbb-2222') == 'edit'))
                self.assertEqual(requests[-1][2:4], ('PUT', '/api/host/roles'))
                self.assertEqual(requests[-1][4].get('token'), 'tok-123')
                self.assertEqual(requests[-1][4].get('body'),
                                 {'device': 'device-bbbb-2222', 'role': 'edit'})

                before = dict(session.collaborator_roles)

                def failing_request(*args, **kwargs):
                    raise RuntimeError('http_403:denied')

                shown = []
                with mock.patch('setzer.collab.session.api_request', side_effect=failing_request), \
                        mock.patch('setzer.collab.session.toast.show',
                                   side_effect=lambda msg, **kw: shown.append(msg)):
                    self.assertTrue(session.set_collaborator_role('device-bbbb-2222', 'view'))
                    self.assertTrue(pump_until(lambda: any('Failed to update collaborator permission' in m for m in shown)))
                self.assertEqual(session.collaborator_roles, before)
                session._on_roles_fetch_error('http_404:not found')
                self.assertFalse(session.host_roles_supported)
                with mock.patch('setzer.collab.session.toast.show'):
                    self.assertFalse(session.set_collaborator_role('device-bbbb-2222', 'view'))

            ws._collab_session = None
            controller._sync_session_subscription()
            session.stop(block=True)

    def test_texwerk_pick_stable_port_prefers_fixed_base(self):
        # 固定基准端口优先，被占用时顺序顺延而非随机高端口，保证手机扫码后的 origin 稳定。
        import socket
        from setzer.collab.server import DEFAULT_COLLAB_PORT, pick_stable_port

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1', 0))
            base = probe.getsockname()[1]

        # base 空闲时直接拿到 base
        self.assertEqual(pick_stable_port('127.0.0.1', base_port=base), base)

        # 占用 base 与 base+1（若空闲）时顺延到后续可绑定端口
        holders = []
        try:
            s0 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s0.bind(('127.0.0.1', base))
            s0.listen(1)
            holders.append(s0)
            try:
                s1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s1.bind(('127.0.0.1', base + 1))
                s1.listen(1)
                holders.append(s1)
            except OSError:
                pass
            chosen = pick_stable_port('127.0.0.1', base_port=base, max_tries=20)
            self.assertGreater(chosen, base)
            for s in holders:
                self.assertNotEqual(chosen, s.getsockname()[1])
            # 返回的端口确实可立即绑定
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
                check.bind(('127.0.0.1', chosen))
        finally:
            for s in holders:
                s.close()

        self.assertIsInstance(DEFAULT_COLLAB_PORT, int)

    def test_resolve_share_port_fixed_strictness_and_root_url(self):
        import socket
        from setzer.settings.settings import Settings, _IMPORT_NUMBER_RANGES

        s = Settings.__new__(Settings)
        s.defaults = {}
        s.set_defaults()
        self.assertEqual(s.defaults['preferences']['texwerk_share_port'], 0)
        self.assertEqual(_IMPORT_NUMBER_RANGES['texwerk_share_port'], (0, 65535))

        self.assertEqual(server.normalize_fixed_port(0), 0)
        self.assertEqual(server.normalize_fixed_port(1023), 0)
        self.assertEqual(server.normalize_fixed_port(1024), 1024)
        self.assertEqual(server.normalize_fixed_port(65535), 65535)
        self.assertEqual(server.normalize_fixed_port(70000), 0)
        self.assertEqual(server.normalize_fixed_port(True), 0)
        self.assertEqual(server.normalize_fixed_port('5810'), 0)
        self.assertEqual(
            server.share_root_url('http://192.168.31.50:5810/'),
            'http://192.168.31.50:5810/')

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1', 0))
            fixed = probe.getsockname()[1]
        if fixed < 1024:
            self.skipTest('ephemeral port below 1024')

        # 固定端口被占用：必须报 port_in_use 而非顺延到其它端口。
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        holder.bind(('127.0.0.1', fixed))
        holder.listen(1)
        try:
            with self.assertRaises(server.TexwerkError) as ctx:
                server.resolve_share_port('127.0.0.1', fixed)
            self.assertEqual(str(ctx.exception), 'port_in_use:%d' % fixed)
        finally:
            holder.close()

        # 端口释放后精确命中固定端口；0 自动模式返回可绑定端口。
        self.assertEqual(server.resolve_share_port('127.0.0.1', fixed), fixed)
        auto_port = server.resolve_share_port('127.0.0.1', 0)
        self.assertNotEqual(auto_port, fixed)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind(('127.0.0.1', auto_port))

    def test_probe_and_fixed_port_ignore_server_time_wait(self):
        '''刚停止的服务端留下的 TIME-WAIT 旧连接不能把基准端口顺延到 +1。'''
        import socket
        base_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        base_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        base_srv.bind(('127.0.0.1', 0))
        base_srv.listen(4)
        base = base_srv.getsockname()[1]

        cli = socket.create_connection(('127.0.0.1', base))
        conn, _addr = base_srv.accept()
        # 服务端先主动关闭连接 -> 服务端侧端口进入 TIME-WAIT。
        conn.close()
        cli.settimeout(2)
        try:
            while cli.recv(1024):
                pass
        except OSError:
            pass
        cli.close()
        base_srv.close()

        # 确认裸 bind（无 SO_REUSEADDR）确实会被 TIME-WAIT 挡住（否则说明内核已清完，测试环境差异跳过）。
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bare:
            try:
                bare.bind(('127.0.0.1', base))
            except OSError:
                pass
            else:
                self.skipTest('no lingering TIME-WAIT on server port in this kernel timing')

        self.assertEqual(server.pick_stable_port('127.0.0.1', base_port=base), base)
        self.assertEqual(server.resolve_share_port('127.0.0.1', base), base)

    def test_workspace_stop_keeps_stopping_session_until_stopped(self):
        '''stop 未收尾完成前 start_collab_session 必须复用旧会话，不能另起进程重叠。'''
        from setzer.workspace.workspace import Workspace

        class FakeSession:
            def __init__(self):
                self.state = 'active'
                self._listeners = []

            def connect_listener(self, cb):
                if cb not in self._listeners:
                    self._listeners.append(cb)

            def disconnect_listener(self, cb):
                if cb in self._listeners:
                    self._listeners.remove(cb)

            def notify(self):
                for cb in list(self._listeners):
                    cb(self)

            def stop(self, block=False):
                self.state = 'stopping'

        host = types.SimpleNamespace(
            _collab_session=FakeSession(),
            # Collaboration is off by default.
            settings=types.SimpleNamespace(get_value=lambda section, item: True))
        host_type = type(host)
        start_fn = Workspace.start_collab_session.__get__(host, host_type)
        stop_fn = Workspace.stop_collab_session.__get__(host, host_type)
        # 绑定 workspace 上的私有监听回调
        host._on_collab_session_stopped = Workspace._on_collab_session_stopped.__get__(host, host_type)

        stop_fn()
        old = host._collab_session
        self.assertIsNotNone(old)
        self.assertEqual(old.state, 'stopping')

        # 停止未完成时调用 start 不得新建会话（state 仍是 stopping，start 返回 None 不报错）。
        self.assertIs(start_fn('/tmp', project_id=None), old)
        self.assertIs(host._collab_session, old)

        # 收尾完成 -> stopped 通知 -> 释放 _collab_session 引用。
        old.state = 'stopped'
        old.notify()
        self.assertIsNone(host._collab_session)
        self.assertEqual(old._listeners, [])

    def test_collect_shared_projects_and_extra_bwrap_binds_pure(self):
        from setzer.collab.session import collect_shared_project_dirs

        class FakeDoc:
            def __init__(self, filename):
                self._filename = filename

            def get_filename(self):
                return self._filename

        class FakeWS:
            def __init__(self, dirs, docs):
                self.project_directories = dirs
                self.open_documents = docs

            def get_root_or_active_latex_document(self, doc):
                return doc

        with tempfile.TemporaryDirectory() as tmp:
            d1 = os.path.join(tmp, 'one', 'paper')
            nested = os.path.join(d1, 'subproj')
            d2 = os.path.join(tmp, 'two', 'paper')
            loose = os.path.join(tmp, 'loose')
            for d in (d1, nested, d2, loose):
                os.makedirs(d, exist_ok=True)
            for f in (os.path.join(d1, 'main.tex'), os.path.join(nested, 'n.tex'),
                      os.path.join(d2, 'main.tex'), os.path.join(loose, 'a.tex')):
                with open(f, 'w', encoding='utf-8') as h:
                    h.write('x')

            ws = FakeWS(
                [d2, d1, nested, os.path.join(tmp, 'missing')],
                [FakeDoc(os.path.join(loose, 'a.tex')),
                 FakeDoc(os.path.join(nested, 'n.tex')), FakeDoc(None)])
            collected = collect_shared_project_dirs(ws, d1)
            dirs = [path for _pid, path in collected]
            ids = [pid for pid, _path in collected]
            self.assertEqual(dirs[0], os.path.realpath(d1))
            self.assertEqual(ids[0], 'paper')
            self.assertNotIn(os.path.realpath(nested), dirs)
            self.assertIn(os.path.realpath(d2), dirs)
            self.assertIn(os.path.realpath(loose), dirs)
            self.assertEqual(len(dirs), len(set(dirs)))
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(ids[dirs.index(os.path.realpath(d2))], 'paper-2')

            pid2 = ids[dirs.index(os.path.realpath(d2))]
            argv = server.build_bwrap_argv(
                '/usr/bin/bwrap', '/usr/bin/node', '/opt/tw', d1, 'paper',
                '/tmp/ns-multi', '127.0.0.1', 5810,
                extra_projects=[(pid2, d2), ('paper', d2)])
            bind_pairs = [(argv[i + 1], argv[i + 2])
                          for i in range(len(argv) - 2) if argv[i] == '--bind']
            self.assertIn((os.path.realpath(d1), '/tmp/ns-multi/root/paper'), bind_pairs)
            self.assertIn((os.path.realpath(d2), '/tmp/ns-multi/root/' + pid2), bind_pairs)
            self.assertNotIn((os.path.realpath(d2), '/tmp/ns-multi/root/paper'), bind_pairs)
            sep = argv.index('--')
            self.assertEqual(argv[sep + 3], '/tmp/ns-multi/root')

            srv = server.TexwerkServer(
                '/opt/tw', d1, project_id='paper', share_scope='local',
                share_port=61234,
                extra_projects=[(pid2, d2), ('paper', d2), ('gone', '/nonexistent-xyz')])
            self.assertEqual(srv.share_port, 61234)
            self.assertEqual(srv._extra_mount_pairs(), [(pid2, os.path.realpath(d2))])

    def test_adw_avatar_bright_palette_and_capsule_aggregation_pure(self):
        from setzer.collab.cursors import (
            adw_avatar_color_class, adw_avatar_bright_hex, adw_avatar_bright_rgb)
        from setzer.collab.collab_capsule import (
            build_capsule_people, find_active_peer_for_person, resolve_peer_abs_path)

        self.assertEqual(adw_avatar_color_class('User0'), 1)
        self.assertEqual(adw_avatar_bright_hex('User0'), '#83b6ec')

        # 非 ASCII 名字（中文、全角标点、emoji）必须与 libadwaita 内部调用的
        # GLib g_str_hash 完全一致（signed char 语义），否则胶囊头像与光标不同色。
        import ctypes
        import ctypes.util
        glib = ctypes.CDLL(ctypes.util.find_library('glib-2.0'))
        glib.g_str_hash.argtypes = [ctypes.c_char_p]
        glib.g_str_hash.restype = ctypes.c_uint
        for non_ascii in ('3！', '张三', '李雷 · agent', '张三 · agent', 'üöä', '🔥test', '中文用户甲'):
            expected = glib.g_str_hash(non_ascii.encode('utf-8')) % 14 + 1
            self.assertEqual(adw_avatar_color_class(non_ascii), expected, non_ascii)
        self.assertEqual(adw_avatar_color_class('3！'), 9)
        self.assertEqual(adw_avatar_bright_hex('3！'), '#e973ab')
        seen_classes = set()
        for i in range(200):
            name = '成员%d' % i
            cls = adw_avatar_color_class(name)
            seen_classes.add(cls)
            hx = adw_avatar_bright_hex(name)
            self.assertRegex(hx, r'^#[0-9a-f]{6}$')
            rgb = adw_avatar_bright_rgb(name)
            self.assertTrue(all(0.0 <= c <= 1.0 for c in rgb))
        self.assertEqual(len(seen_classes), 14)

        session = type('S', (), {})()
        session.hello_event = {'you': {'name': 'Sam', 'color': '#3584e4'}}
        session.peers = [
            {'clientId': 0, 'name': 'Sam', 'color': '#3584e4', 'file': 'self.tex', 'lastUpdated': 999},
            # Alice 同一浏览器开两个标签：共享 device -> 合并成一个头像并选最新会话。
            {'clientId': 1, 'name': 'Alice', 'color': '#337fdc', 'device': 'dev-alice', 'file': 'a.tex', 'lastUpdated': 100},
            {'clientId': 2, 'name': 'Alice', 'color': '#337fdc', 'device': 'dev-alice', 'file': 'b.tex', 'lastUpdated': 300},
            {'clientId': 3, 'name': 'Bob', 'color': '#e01b24', 'file': None, 'lastUpdated': 200},
            {'clientId': 4, 'name': 'Sam · agent', 'color': '#00aa00', 'file': 'agent.tex', 'agent': True, 'lastUpdated': 50},
        ]
        # clientId=0 的远端 peer 与本端 hello_event.you 同名同配色（如同名 Sam 或对方改名），
        # 但它不是本端 awareness clientId（本端已由 sidecar 过滤），必须保留头像，
        # 否则会出现「远端光标还在、胶囊头像却消失」的不一致。
        data = build_capsule_people(session)
        names = [p['name'] for p in data['people']]
        self.assertEqual(names, ['Alice', 'Bob', 'Sam', 'Sam · agent'])
        alice = data['people'][0]
        self.assertEqual(alice['active_client_id'], 2)
        self.assertEqual(set(alice['files']), {'a.tex', 'b.tex'})
        bob = data['people'][1]
        self.assertIsNone(bob['active_client_id'])
        self.assertEqual(data['people'][2]['active_client_id'], 0)
        self.assertTrue(data['people'][3]['agent'])
        # max_avatars 截断与 +N 溢出名单
        limited = build_capsule_people(session, max_avatars=1)
        self.assertEqual(len(limited['visible']), 1)
        self.assertEqual(limited['overflow_count'], 3)
        self.assertEqual(limited['overflow_names'], ['Bob', 'Sam', 'Sam · agent'])
        # 点击时实时重查最新 peers 选最近活跃会话
        session.peers[0]['lastUpdated'] = 0
        session.peers[1]['lastUpdated'] = 500
        active = find_active_peer_for_person(session, alice['key'])
        self.assertEqual(active['clientId'], 1)
        # 路径越界与绝对路径拒绝
        self.assertIsNone(resolve_peer_abs_path('/tmp/proj', '../outside.tex'))
        self.assertIsNone(resolve_peer_abs_path('/tmp/proj', '/etc/passwd'))
        self.assertIsNone(resolve_peer_abs_path('/tmp/proj', '.'))
        self.assertEqual(resolve_peer_abs_path('/tmp/proj', 'ch1/intro.tex'),
                         os.path.realpath('/tmp/proj/ch1/intro.tex'))

        # 两个同名同色但不同 device（或旧客户端仅不同 clientId）的人是不同协作者：
        # 胶囊必须各出一个头像，点击各自 key 跳到各自的会话，绝不折叠成一人。
        session.peers = [
            {'clientId': 21, 'name': 'Sam', 'color': '#337fdc', 'device': 'dev-phone-A',
             'file': 'chap1.tex', 'lastUpdated': 10},
            {'clientId': 22, 'name': 'Sam', 'color': '#337fdc', 'device': 'dev-phone-B',
             'file': 'chap2.tex', 'lastUpdated': 20},
            {'clientId': 23, 'name': 'Legacy', 'color': '#3584e4',
             'file': 'l1.tex', 'lastUpdated': 5},
            {'clientId': 24, 'name': 'Legacy', 'color': '#3584e4',
             'file': 'l2.tex', 'lastUpdated': 6},
        ]
        twins = build_capsule_people(session)
        self.assertEqual(twins['people'] and len(twins['people']), 4)
        self.assertEqual(len({p['key'] for p in twins['people']}), 4)
        self.assertEqual([p['name'] for p in twins['people'][:2]], ['Legacy', 'Legacy'])
        legacy0, legacy1 = twins['people'][0], twins['people'][1]
        self.assertEqual(find_active_peer_for_person(session, legacy0['key'])['clientId'], 23)
        self.assertEqual(find_active_peer_for_person(session, legacy1['key'])['clientId'], 24)
        sams = [p for p in twins['people'] if p['name'] == 'Sam']
        self.assertEqual({find_active_peer_for_person(session, p['key'])['clientId'] for p in sams}, {21, 22})
        # 同一 device 刷新后的新旧两个 clientId 合并为一个头像，并选中活跃 clientId
        session.peers.append({'clientId': 25, 'name': 'Sam', 'color': '#337fdc',
                              'device': 'dev-phone-A', 'file': 'chap3.tex', 'lastUpdated': 99})
        after_refresh = build_capsule_people(session)
        self.assertEqual(len(after_refresh['people']), 4)
        sam_a = next(p for p in after_refresh['people'] if p['key'] == 'dev:dev-phone-A')
        self.assertEqual(sam_a['active_client_id'], 25)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_collab_capsule_jump_webui_semantics(self):
        from gi.repository import GLib
        from unittest import mock
        from setzer.collab.collab_capsule import jump_to_peer, _peer_person_key

        Gtk = self.Gtk
        with tempfile.TemporaryDirectory() as root:
            main_path = os.path.join(root, 'main.tex')
            other_path = os.path.join(root, 'other.tex')
            text = 'line0\nline1\nline2 target here\nline3\nline4\n'
            for p in (main_path, other_path):
                with open(p, 'w', encoding='utf-8') as handle:
                    handle.write(text)

            doc = self._make_document(other_path, text)
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_child(doc.source_view)
            doc.view = type('V', (), {
                'overlay': Gtk.Overlay(),
                'scrolled_window': scrolled,
                'content_stack': None,
            })()
            doc.view.overlay.set_child(scrolled)
            doc.code_folding = None
            highlights = []
            doc.highlight_section = lambda s, e: highlights.append((s.get_line(), e.get_line()))
            win = Gtk.Window()
            win.set_default_size(600, 400)
            win.set_child(doc.view.overlay)
            win.present()
            for _ in range(8):
                while GLib.MainContext.default().iteration(False):
                    pass

            opened = []

            class FakeWS:
                def get_active_document(self):
                    return doc

                def open_document_by_filename(self, path):
                    opened.append(path)
                    return doc

            ws = FakeWS()
            session = type('S', (), {
                'state': 'active',
                'root_dir': root,
            })()
            session.peers = [
                {'clientId': 9, 'name': 'Alice', 'color': '#337fdc', 'file': 'other.tex',
                 'head': text.index('line3') + 2, 'anchor': None, 'lastUpdated': 10},
            ]
            key = _peer_person_key(session.peers[0])
            insert_pos = doc.source_buffer.get_iter_at_offset(1)
            doc.source_buffer.place_cursor(insert_pos)
            before_pos = doc.source_buffer.get_property('cursor-position')

            # head 指向 line3 的第 2 个字符附近（line 索引 3）
            ok = jump_to_peer(ws, session, key)
            self.assertTrue(ok)
            self.assertEqual(opened, [os.path.realpath(other_path)])
            self.assertEqual(doc.source_buffer.get_property('cursor-position'), before_pos,
                             '跳转不能移动本地插入光标')
            self.assertEqual(highlights[-1][0], 3)
            # head=None 只切文件聚焦，不闪烁也不报错
            highlights.clear()
            session.peers[0]['head'] = None
            self.assertTrue(jump_to_peer(ws, session, key))
            self.assertEqual(highlights, [])
            # 文件不存在：弹 toast 且不抛异常
            session.peers[0]['file'] = 'missing.tex'
            with mock.patch('setzer.collab.collab_capsule.toast.show') as toast_mock:
                self.assertFalse(jump_to_peer(ws, session, key))
                self.assertTrue(toast_mock.called)
            session.state = 'idle'
            self.assertFalse(jump_to_peer(ws, session, key))
            win.set_child(None)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_collab_capsule_lifecycle_sticky_and_avatars(self):
        import gi
        gi.require_version('Adw', '1')
        from gi.repository import Adw, GLib
        from setzer.app.ui_zoom import UIZoomManager
        from setzer.collab.ui import CollabHeaderController

        Gtk = self.Gtk
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'main.tex')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('hello world\n')
            doc = self._make_document(path, 'hello world\n')
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_child(doc.source_view)
            overlay = Gtk.Overlay()
            overlay.set_child(scrolled)
            doc.view = type('V', (), {
                'overlay': overlay, 'scrolled_window': scrolled, 'content_stack': None})()
            win = Gtk.Window()
            win.set_default_size(700, 500)
            win.set_child(overlay)
            win.present()
            for _ in range(5):
                while GLib.MainContext.default().iteration(False):
                    pass

            ws = self._make_workspace(root, doc)
            view = type('FakeHeaderView', (), {'share_button': Gtk.Button()})()
            controller = CollabHeaderController(ws, view)
            self.assertFalse(controller.capsule.get_visible())

            dummy = _DummySession(ws)
            dummy.state = 'active'
            dummy.root_dir = root
            dummy.hello_event = {'you': {'name': 'Sam', 'color': '#3584e4'}}
            dummy.peers = [
                {'clientId': 10, 'name': 'Bob', 'color': '#111111', 'file': 'main.tex', 'lastUpdated': 2},
                {'clientId': 11, 'name': 'Alice', 'color': '#222222', 'file': 'main.tex', 'lastUpdated': 3},
                {'clientId': 12, 'name': 'Bot', 'color': '#333333', 'file': 'main.tex', 'agent': True, 'lastUpdated': 4},
            ]
            ws._collab_session = dummy
            controller.update_visibility()
            self.assertTrue(controller.capsule.get_visible())
            self.assertIs(controller.capsule.get_parent(), overlay)
            self.assertFalse(overlay.get_measure_overlay(controller.capsule))

            # 远端光标层（cursors.py）在 awareness 消息里可能晚于胶囊挂载；
            # Gtk.Overlay 按加入顺序绘制，胶囊必须被提到最顶层，避免被光标/名牌盖住。
            cursor_layer = Gtk.DrawingArea()
            overlay.add_overlay(cursor_layer)
            controller._update_capsule()
            self.assertIs(overlay.get_last_child(), controller.capsule)
            self.assertFalse(overlay.get_measure_overlay(controller.capsule))
            overlay.remove_overlay(cursor_layer)

            # 胶囊头像直接用 Adw.Avatar：真人 show_initials=True、文本为完整 name；
            # agent 头像 show_initials=False 且带图标。
            avatars = []

            def collect(w):
                if isinstance(w, Adw.Avatar):
                    avatars.append(w)
                c = w.get_first_child()
                while c is not None:
                    collect(c)
                    c = c.get_next_sibling()
            collect(controller.capsule.avatars_box)
            self.assertEqual(len(avatars), 3)
            self.assertEqual([a.get_text() for a in avatars], ['Alice', 'Bob', 'Bot'])
            self.assertEqual([a.get_show_initials() for a in avatars], [True, True, False])
            self.assertTrue(avatars[2].get_icon_name())

            # Sticky Scroll 避让：可见且有高度时 margin_top = sticky 高 + 6px；不可见时回到 12px。
            sticky = type('Sticky', (), {'visible': True, '_requested_height': 80, 'drawing_area': None})()
            controller.capsule.update_sticky_margin(sticky)
            self.assertEqual(controller.capsule.get_margin_top(), 80 + UIZoomManager.scale_px(6))
            sticky.visible = False
            controller.capsule.update_sticky_margin(sticky)
            self.assertEqual(controller.capsule.get_margin_top(), UIZoomManager.scale_px(12))

            # 停止共享 / 切到项目外文档 → 胶囊隐藏并脱离 overlay，不留残余。
            dummy.state = 'idle'
            controller._on_session_changed(dummy)
            self.assertFalse(controller.capsule.get_visible())
            self.assertIsNone(controller.capsule.get_parent())

            dummy.state = 'active'
            outside = self._make_document('/tmp/outside_proj_x.tex', 'x')
            ws.active_document = outside
            controller.update_visibility()
            self.assertFalse(controller.capsule.get_visible())
            ws.active_document = doc
            controller.update_visibility()
            self.assertTrue(controller.capsule.get_visible())
            self.assertTrue(controller.capsule.discuss_button.get_can_focus())

            controller._update_capsule()
            ws._collab_session = None
            controller.update_visibility()
            self.assertFalse(controller.capsule.get_visible())
            self.assertIsNone(controller.capsule.get_parent())
            if controller._capsule_timer_id is not None:
                controller._on_capsule_timer()
            win.set_child(None)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_collab_capsule_spacing_and_button_size_tokens(self):
        # 间距规范（docs/ui-guidelines.md §2.2）与胶囊一致性（§5.5 46px 基线、
        # 与 .preview-search-capsule / .preview-zoom-controls 同为 6px 内距 + 34×34 按钮）。
        from gi.repository import Adw, Gdk
        from setzer.app.ui_zoom import UIZoomManager
        from setzer.collab.collab_capsule import CollabPresenceCapsule

        Gtk = self.Gtk
        css_path = os.path.join(REPO, 'data', 'resources', 'style_gtk.css')
        with open(css_path, encoding='utf-8') as handle:
            css_text = handle.read()

        # 静态 CSS 约束：不用非档内 2/3px 或负 margin 硬凑，角标不写裸 font-size/font-weight。
        badge_start = css_text.index('.collab-notify-badge {')
        badge_block = css_text[badge_start:css_text.index('}', badge_start)]
        self.assertNotIn('font-size', badge_block)
        self.assertNotIn('font-weight', badge_block)
        self.assertIn('var(--setzer-spacing-xs)', badge_block)

        cap_start = css_text.index('.collab-presence-capsule {')
        cap_block = css_text[cap_start:css_text.index('}', cap_start)]
        self.assertIn('padding: var(--setzer-spacing-sm);', cap_block)
        veil_hover_sel = '.collab-presence-capsule button.collab-avatar-button:hover .collab-avatar-hover-veil {'
        veil_hover_start = css_text.index(veil_hover_sel)
        veil_hover_block = css_text[veil_hover_start:css_text.index('}', veil_hover_start)]
        self.assertIn('background-color: @setzer_fill_hover;', veil_hover_block)

        provider = Gtk.CssProvider()
        provider.load_from_path(css_path)
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        try:
            cap = CollabPresenceCapsule()
            cap.apply_metrics()
            session = type('S', (), {
                'hello_event': {'you': {'name': 'Me', 'color': '#3584e4'}},
                'peers': [
                    {'clientId': 1, 'name': 'Alice', 'color': '#337fdc', 'file': 'a.tex'},
                ],
            })()
            cap.refresh_people(session)

            scale = UIZoomManager.scale_px
            # 按钮间距统一为规范 sm 档 6px（同预览缩放/查找胶囊），且无分隔线，
            # 因此「头像之间」与「头像与 chat 之间」按钮间距严格相等（不翻倍）。
            self.assertEqual(cap.get_spacing(), scale(6))
            self.assertEqual(cap.avatars_box.get_spacing(), cap.get_spacing())
            child_types = []
            c = cap.get_first_child()
            while c is not None:
                child_types.append(type(c))
                self.assertNotIsInstance(c, Gtk.Separator)
                c = c.get_next_sibling()
            self.assertEqual(child_types, [Gtk.Box, Gtk.Overlay])
            self.assertEqual(cap.get_margin_end(), scale(18))
            self.assertEqual(cap.discuss_badge.get_margin_top(), 0)
            self.assertEqual(cap.discuss_badge.get_margin_end(), 0)
            self.assertIn('caption-heading', cap.discuss_badge.get_css_classes())

            def measure_size(w):
                # GTK4 公开 measure() 含自身 margin，扣除外边距后比较控件本体内容盒尺寸。
                w_min, _, _, _ = w.measure(Gtk.Orientation.HORIZONTAL, -1)
                h_min, _, _, _ = w.measure(Gtk.Orientation.VERTICAL, -1)
                return (
                    w_min - w.get_margin_start() - w.get_margin_end(),
                    h_min - w.get_margin_top() - w.get_margin_bottom(),
                )

            first_avatar_btn = cap.avatars_box.get_first_child()
            self.assertEqual(measure_size(first_avatar_btn), (scale(34), scale(34)))
            self.assertEqual(measure_size(cap.discuss_button), (scale(34), scale(34)))
            # 头像圆直径与可点击按钮尺寸完全一致（34px，不内缩一圈）。
            overlay = first_avatar_btn.get_child()
            self.assertIsInstance(overlay, Gtk.Overlay)
            avatar_widget = overlay.get_child()
            self.assertIsInstance(avatar_widget, Adw.Avatar)
            self.assertEqual(avatar_widget.get_size(), scale(34))
            self.assertEqual(measure_size(avatar_widget), measure_size(first_avatar_btn))
            # 悬停/按下反馈由头像上方的圆形半透明遮罩承担（不被不透明头像盖住、不吃点击）。
            veil = None
            node = overlay.get_first_child()
            while node is not None:
                if 'collab-avatar-hover-veil' in node.get_css_classes():
                    veil = node
                    break
                node = node.get_next_sibling()
            self.assertIsNotNone(veil)
            self.assertFalse(veil.get_can_target())
            # 34 + 2×6 = 46px 胶囊高度（46px 垂直基线；不可见控件 measure 返回 0）。
            # 挂进 Gtk.Window：--setzer-spacing-* 自定义属性定义在 window 选择器上，
            # 真实界面里胶囊正是 main window 的后代。
            win = Gtk.Window()
            win.set_child(cap)
            cap.set_visible(True)
            self.assertEqual(measure_size(cap)[1], scale(46))

            # 无协作者时仅显示聊天按钮：空 avatars_box 隐藏，根盒不为其分配 6px spacing，
            # 胶囊测量为标准正圆（46×46，宽高相等）。
            session.peers = []
            cap.refresh_people(session)
            self.assertFalse(cap.avatars_box.get_visible())
            w_only, h_only = measure_size(cap)
            self.assertEqual(w_only, h_only)
            self.assertEqual(h_only, scale(46))

            # 有协作者时 avatars_box 恢复可见，头像之间与 chat 之间间距一致。
            session.peers = [
                {'clientId': 1, 'name': 'Alice', 'color': '#337fdc', 'file': 'a.tex'},
            ]
            cap.refresh_people(session)
            self.assertTrue(cap.avatars_box.get_visible())
            win.set_child(None)
            win.destroy()
        finally:
            Gtk.StyleContext.remove_provider_for_display(display, provider)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_qr_code_matrix_decodes_with_zbar(self):
        import ctypes
        import cairo
        from setzer.collab.qr import QRCodeWidget, encode_qr_matrix, matrix_to_luminance_bytes

        url = 'http://192.168.31.107:59349/?project=%E5%BC%80%E9%A2%98%E6%9D%90%E6%96%99'
        matrix = encode_qr_matrix(url)
        if matrix is None:
            self.skipTest('libqrencode not available')
        self.assertEqual(len(matrix), len(matrix[0]))
        # 三个角的定位符外框左上角必须为黑模块
        self.assertEqual(matrix[0][0], 1)
        self.assertEqual(matrix[0][-1], 1)
        self.assertEqual(matrix[-1][0], 1)

        # 离屏 Cairo 绘制：确认 _on_draw 产生真实黑白像素而非空画布。
        widget = QRCodeWidget(size_px=200)
        self.assertTrue(widget.set_text(url))
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 200)
        ctx = cairo.Context(surface)
        widget._on_draw(widget, ctx, 200, 200)
        surface.flush()
        data = surface.get_data()
        blue = [data[i] for i in range(0, len(data), 4)]
        self.assertLess(min(blue), 30)
        self.assertGreater(max(blue), 240)

        try:
            z = ctypes.CDLL('libzbar.so.0')
        except OSError:
            self.skipTest('libzbar not available')
        z.zbar_image_scanner_create.restype = ctypes.c_void_p
        z.zbar_image_create.restype = ctypes.c_void_p
        z.zbar_image_set_format.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        z.zbar_image_set_size.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        z.zbar_image_set_data.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
        z.zbar_scan_image.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        z.zbar_image_first_symbol.argtypes = [ctypes.c_void_p]
        z.zbar_image_first_symbol.restype = ctypes.c_void_p
        z.zbar_symbol_get_data.argtypes = [ctypes.c_void_p]
        z.zbar_symbol_get_data.restype = ctypes.c_char_p
        z.zbar_image_destroy.argtypes = [ctypes.c_void_p]
        z.zbar_image_scanner_destroy.argtypes = [ctypes.c_void_p]

        raw, side = matrix_to_luminance_bytes(matrix)
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        scanner = z.zbar_image_scanner_create()
        img = z.zbar_image_create()
        try:
            z.zbar_image_set_format(img, 0x30303859)  # fourcc 'Y800'
            z.zbar_image_set_size(img, side, side)
            z.zbar_image_set_data(img, buf, len(raw), None)
            self.assertEqual(z.zbar_scan_image(scanner, img), 1)
            sym = z.zbar_image_first_symbol(img)
            self.assertTrue(bool(sym))
            decoded = z.zbar_symbol_get_data(sym).decode('utf-8')
            self.assertEqual(decoded, url)
        finally:
            # 解绑 Python 侧 buffer 后再销毁 image，避免 libzbar 默认 free() 释放 Python 内存。
            z.zbar_image_set_data(img, None, 0, None)
            z.zbar_image_destroy(img)
            z.zbar_image_scanner_destroy(scanner)


def fork_checkout_for_tests():
    return os.environ.get(
        'NEOSETZER_TEXWERK_FORK_TEST_DIR', '/home/user/Desktop/texwerk-neosetzer')


def fork_runtime_ready():
    fork_dir = fork_checkout_for_tests()
    if not server.supports_host_compile(fork_dir):
        return False, 'NeoSetzer TeXWerk fork checkout not built'
    ok, reason = server.check_texwerk_dir(fork_dir)
    if not ok:
        return False, 'fork checkout incomplete: ' + reason
    if server.resolve_bwrap() is None:
        return False, 'bubblewrap missing'
    node_exe = server.resolve_node_executable()
    if node_exe is None:
        return False, 'node missing'
    version, _s, _e = server.probe_node_version(node_exe)
    if version is None or version < server.MIN_NODE_VERSION:
        return False, 'node >= 22.18 required'
    phitex = shutil.which('phitex') or os.path.expanduser('~/.local/bin/phitex')
    if not os.path.isfile(phitex) or not os.access(phitex, os.X_OK):
        return False, 'phitex missing'
    return True, ''


class TestForkHostCompile(TestGtkCollabIntegration):
    '''fork 外部编译模式：编译完全由 NeoSetzer 本机 PhiTeX 执行，TeXWerk 分发 PDF。'''

    def test_build_bwrap_external_flags_keep_token_out_of_command_argv(self):
        cmd = server.build_bwrap_argv(
            '/usr/bin/bwrap', '/usr/bin/node', '/tmp/tw', '/tmp/proj', 'p',
            '/tmp/ns', '127.0.0.1', 12345, external_compile=True,
            control_token='secret-token-xyz', compiler_label='NeoSetzer (PhiTeX)')
        dash = cmd.index('--')
        self.assertIn('--external-compile', cmd)
        self.assertIn('--project-map', cmd[dash:])
        self.assertIn('p=/tmp/ns/root/p', cmd[dash:])
        self.assertNotIn('secret-token-xyz', cmd[dash:])
        env_pairs = [
            (cmd[i + 1], cmd[i + 2])
            for i in range(dash - 2) if cmd[i] == '--setenv'
        ]
        self.assertIn(('TEXWERK_CONTROL_TOKEN', 'secret-token-xyz'), env_pairs)

    def test_fork_settings_defaults(self):
        from setzer.settings.settings import Settings, _IMPORT_ENUM_VALUES
        self.assertEqual(_IMPORT_ENUM_VALUES['texwerk_web_compile'], ('auto', 'ask', 'deny'))
        s = Settings.__new__(Settings)
        s.defaults = {}
        s.set_defaults()
        self.assertEqual(s.defaults['preferences']['texwerk_web_compile'], 'auto')

    def test_browser_url_and_seed_existing_pdf(self):
        import base64
        import threading
        import types
        from urllib.parse import parse_qs, urlparse
        from setzer.collab import host_build as hb_mod
        from setzer.collab.session import CollabSession

        with tempfile.TemporaryDirectory() as root:
            session = CollabSession.__new__(CollabSession)
            session.root_dir = os.path.realpath(root)
            session.settings = None
            session.base_url = 'http://192.168.31.107:23456'
            session.project_id = 'paper'
            session.user_name = 'Sam Lee'
            session.share_url = session.base_url + '/?project=paper'
            session._stopping = False
            session.external_compile = True
            session.control_token = 'tok'
            bqs = parse_qs(urlparse(session.browser_url).query)
            self.assertEqual(bqs['project'], ['paper'])
            self.assertEqual(bqs['name'], ['Sam Lee'])
            self.assertNotIn('name=', session.share_url)

            tex_path = os.path.join(root, 'main.tex')
            with open(tex_path, 'w', encoding='utf-8') as fh:
                fh.write('\\documentclass{article}\\begin{document}Hi\\end{document}\n')
            pdf_bytes = b'%PDF-1.4\n%existing-preview-bytes\n%%EOF\n'
            pdf_path = os.path.join(root, 'main.pdf')
            with open(pdf_path, 'wb') as fh:
                fh.write(pdf_bytes)
            with open(os.path.join(root, 'main.synctex.gz'), 'wb') as fh:
                fh.write(b'gz-synctex-bytes')
            doc = types.SimpleNamespace(
                get_filename=lambda: tex_path,
                preview=types.SimpleNamespace(pdf_filename=pdf_path))
            session.workspace = types.SimpleNamespace(
                get_preview_target_document=lambda: doc,
                get_active_document=lambda: doc)
            session.rel_path_for_filename = (
                lambda fn: CollabSession.rel_path_for_filename(session, fn))
            session.server_settings = {'mainFile': 'main.tex'}

            calls = []
            done = threading.Event()
            orig_request = hb_mod.api_request

            def fake_request(base_url, project_id, method, path, body=None, token=None, timeout=30):
                calls.append((path, body, token))
                done.set()
                return {'compile': {'rev': 1, 'hasPdf': True}}

            hb_mod.api_request = fake_request
            try:
                coord = hb_mod.HostBuildCoordinator(session)
                session._host_build = coord
                self.assertTrue(coord.seed_existing_pdf())
                self.assertTrue(done.wait(5))
                # 每会话只 seed 一次，重复调用不重复上传
                self.assertFalse(coord.seed_existing_pdf())
            finally:
                hb_mod.api_request = orig_request
            self.assertEqual(len(calls), 1)
            path, body, token = calls[0]
            self.assertEqual(path, '/api/host/compile')
            self.assertEqual(token, 'tok')
            self.assertEqual(body['phase'], 'done')
            self.assertTrue(body['ok'])
            self.assertEqual(body['mainFile'], 'main.tex')
            self.assertEqual(base64.b64decode(body['pdfBase64']), pdf_bytes)
            self.assertEqual(base64.b64decode(body['synctexBase64']), b'gz-synctex-bytes')
            coord.shutdown()

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_comments_chat_live_sync_and_discuss_window(self):
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        import time
        from gi.repository import Adw, GLib
        from setzer.collab import offsets
        from setzer.collab.discuss_window import CollabDiscussWindow
        from setzer.collab.server import api_request
        from setzer.collab.session import CollabSession

        fork_dir = os.path.realpath(fork_checkout_for_tests())
        root = tempfile.mkdtemp(prefix='tw-fork-discuss-')
        project_id = 'forkdiscuss'
        # 第 2 行故意带 emoji：验证 Yjs UTF-16 ↔ Python 码点偏移双向换算精确无误
        initial = ('\\documentclass{article}\n\\begin{document}\n'
                   'pre\n\U0001F600 Alpha beta gamma\n\\end{document}\n')
        main_path = os.path.join(root, 'main.tex')
        with open(main_path, 'w', encoding='utf-8') as handle:
            handle.write(initial)
        doc = self._make_document(main_path, initial)
        doc.controller = None
        ws = self._make_workspace(root, doc)
        ws.settings.values['texwerk_directory'] = fork_dir
        ws.settings.values['texwerk_share_scope'] = 'local'
        ws.settings.values['texwerk_web_compile'] = 'auto'
        ws.settings.values['auto_build'] = False
        ws.settings.values['auto_build_delay'] = 5.0

        session = CollabSession(ws, root, project_id=project_id)
        session.start()
        ws._collab_session = session

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.02)

        def pump_until(pred, timeout_s):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        win = None
        try:
            self.assertTrue(pump_until(
                lambda: session.state in ('active', 'error'), 25),
                f'state={session.state} detail={session.state_detail}')
            self.assertEqual(session.state, 'active', session.state_detail)
            self.assertTrue(pump_until(
                lambda: (session.get_binding_for_document(doc) is not None
                         and session.get_binding_for_document(doc).attached), 15))

            # --- WebUI 用户在 emoji 后面对 beta 发评论 ---
            cp_from = initial.index('beta')
            cp_to = cp_from + len('beta')
            web_from = offsets.cp_to_utf16(initial, cp_from)
            web_to = offsets.cp_to_utf16(initial, cp_to)
            api_request(session.base_url, project_id, 'POST', '/api/comments',
                        user_name='WebAlice',
                        body={'op': 'create', 'path': 'main.tex', 'from': web_from,
                              'to': web_to, 'text': 'Web comment on beta'})
            self.assertTrue(pump_until(
                lambda: (session.open_comment_count == 1
                         and session.comment_threads
                         and session.comment_threads[0].get('from') == cp_from
                         and session.comment_threads[0].get('to') == cp_to), 15),
                f'threads={session.comment_threads}')
            thread = session.comment_threads[0]
            self.assertEqual(thread['line'], 4)
            self.assertEqual(thread['path'], 'main.tex')
            # 未关闭评论自动在源码 buffer 加高亮 tag
            tag_ranges = [e[2] for e in session._highlight_buffers.values()]
            self.assertTrue(any((cp_from, cp_to) in ranges for ranges in tag_ranges))
            tid = thread['id']

            # --- WebUI 用户发聊天（提及 HostUser） ---
            api_request(session.base_url, project_id, 'POST', '/api/chat',
                        user_name='WebAlice',
                        body={'text': 'hello from web @HostUser'})
            self.assertTrue(pump_until(
                lambda: any(m.get('text') == 'hello from web @HostUser'
                            for m in session.chat_messages), 15))
            self.assertEqual(session.unread_chat_count, 1)
            self.assertEqual(session.unread_mention_count, 1)

            # --- 窗口 UI：卡片构建、回复草稿保留、过滤 ---
            win = CollabDiscussWindow(ws)
            # 页签与设置页同款 wide（扁平）形态；两档过滤器用胶囊底槽
            self.assertEqual(win.switcher.get_policy(), Adw.ViewSwitcherPolicy.WIDE)
            self.assertTrue(win.filter_group.has_css_class('round'))
            win.show_tab('comments')
            win.refresh()
            self.assertIn(tid, win._cards)
            card = win._cards[tid]
            card.reply_entry.set_text('unsent draft reply')
            api_request(session.base_url, project_id, 'POST', '/api/comments',
                        user_name='WebAlice',
                        body={'op': 'reply', 'id': tid, 'text': 'second from web'})
            self.assertTrue(pump_until(
                lambda: (session.comment_threads
                         and len(session.comment_threads[0].get('messages') or []) >= 2), 15))
            win.refresh()
            self.assertEqual(card.reply_entry.get_text(), 'unsent draft reply')

            # --- NeoSetzer 端回复 / Resolve / 发聊天，WebUI（HTTP 视角）立即可见 ---
            # reply 与 resolve 各自在 worker 线程并发 POST；若 resolve 先落库，
            # 随后到达的 reply 会按服务端语义把已解决线程重新打开。先等 reply 落库再 resolve。
            self.assertTrue(session.reply_comment(tid, 'Reply from NeoSetzer'))
            self.assertTrue(session.send_chat_message('Chat reply from desktop'))

            def web_sees_reply_and_chat():
                try:
                    cdata = api_request(session.base_url, project_id, 'GET', '/api/comments')
                    mine = next((t for t in (cdata or {}).get('threads') or []
                                 if t.get('id') == tid), None)
                    mtexts = [m['text'] for m in mine['messages']] if mine else []
                    chdata = api_request(session.base_url, project_id, 'GET', '/api/chat')
                    chtexts = [m['text'] for m in (chdata or {}).get('messages', [])]
                    return 'Reply from NeoSetzer' in mtexts and 'Chat reply from desktop' in chtexts
                except Exception:
                    return False

            self.assertTrue(pump_until(web_sees_reply_and_chat, 15))
            self.assertTrue(session.set_comment_resolved(tid, True))

            last_web_state = []

            def web_sees_done():
                try:
                    cdata = api_request(session.base_url, project_id, 'GET', '/api/comments')
                    cthreads = (cdata or {}).get('threads') or []
                    mine = next((t for t in cthreads if t.get('id') == tid), None)
                    mtexts = [m['text'] for m in mine['messages']] if mine else []
                    chdata = api_request(session.base_url, project_id, 'GET', '/api/chat')
                    chtexts = [m['text'] for m in (chdata or {}).get('messages', [])]
                    last_web_state[:] = [
                        tid, mine.get('resolved') if mine else None, mtexts, chtexts[-3:]]
                    return (mine is not None and mine.get('resolved') is True
                            and 'Reply from NeoSetzer' in mtexts
                            and 'Chat reply from desktop' in chtexts)
                except Exception as exc:
                    last_web_state[:] = [type(exc).__name__, str(exc)[:200]]
                    return False

            self.assertTrue(pump_until(web_sees_done, 15),
                            f'web_sees_done state={last_web_state} local_threads={session.comment_threads}')
            self.assertTrue(pump_until(lambda: session.open_comment_count == 0, 15))
            self.assertTrue(pump_until(
                lambda: all(not e[2] for e in session._highlight_buffers.values()), 10))

            # 已解决卡片在 Open 过滤下隐藏，切 All 显示；Chat 页渲染消息行
            win.refresh()
            self.assertNotIn(tid, win._cards)
            win._comment_filter = 'all'
            win.filter_group.set_active_name('all')
            win.refresh()
            self.assertIn(tid, win._cards)

            win.show_tab('chat')
            win.refresh()
            self.assertGreaterEqual(len(win._chat_row_order), 2)

            # --- NeoSetzer 端在 emoji 后选中 gamma 创建评论（验 UTF-16 反向换算） ---
            gamma_cp = initial.index('gamma')
            buf = doc.source_buffer
            buf.select_range(buf.get_iter_at_offset(gamma_cp),
                             buf.get_iter_at_offset(gamma_cp + len('gamma')))
            anchor = session.get_active_selection_anchor()
            self.assertIsNotNone(anchor)
            rel, a, b, line_1, quote, _doc, sel_pid = anchor
            self.assertEqual(sel_pid, session.project_id)
            self.assertEqual((a, b, quote), (gamma_cp, gamma_cp + 5, 'gamma'))
            self.assertTrue(session.create_comment(rel, a, b, 'Comment from desktop on gamma', line=line_1))
            self.assertTrue(pump_until(
                lambda: any(t.get('path') == 'main.tex' and t.get('from') == gamma_cp
                            and t.get('to') == gamma_cp + 5 for t in session.comment_threads), 15))

            # 真实 map 窗口触发 map -> refresh 回调，并走 _is_viewing_discuss / toast 分支
            import sys
            hook_errors = []
            prev_excepthook = sys.excepthook
            sys.excepthook = lambda et, ev, tb: hook_errors.append((et, ev))
            prev_ws_win = getattr(ws, 'collab_discuss_window', None)
            try:
                ws.collab_discuss_window = win
                win.show_tab('chat')
                win.present()
                pump(0.4)
                # 直接调用，确保窗口未聚焦时也不抛 AttributeError
                viewing_chat = session._is_viewing_discuss('chat')
                self.assertIsInstance(viewing_chat, bool)
                session._notify_discuss_toasts(session.comment_threads, set(), set())
                session.mark_chat_read()
                self.assertEqual(hook_errors, [])
            finally:
                ws.collab_discuss_window = prev_ws_win
                sys.excepthook = prev_excepthook

            # 关窗回调只隐藏不销毁
            self.assertTrue(win._on_close_request(win))
            self.assertFalse(win.get_visible())
            win.destroy()
            win = None
        finally:
            if win is not None:
                win.destroy()
            session.stop(block=True)
            self.assertFalse(doc._collab_managed)
            shutil.rmtree(root, ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_ai_annotations_webui_live_sync_and_web_send(self):
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        import time
        from gi.repository import GLib
        from setzer.ai_fix.presets import default_annotation_presets
        from setzer.collab import offsets
        from setzer.collab.server import api_request
        from setzer.collab.session import CollabSession
        from setzer.document.ai_annotations.ai_annotations import AiAnnotations

        fork_dir = os.path.realpath(fork_checkout_for_tests())
        root = tempfile.mkdtemp(prefix='tw-fork-ai-')
        project_id = 'forkai'
        # emoji 在批注文字之前：专门验证 UTF-16 RelativePosition ↔ 码点偏移换算
        initial = ('\\documentclass{article}\n\\begin{document}\n'
                   '😀 Alpha beta gamma\n\\end{document}\n')
        main_path = os.path.join(root, 'main.tex')
        with open(main_path, 'w', encoding='utf-8') as handle:
            handle.write(initial)
        doc = self._make_document(main_path, initial)
        ws = self._make_workspace(root, doc)
        doc.settings = ws.settings
        doc.ai_annotations = AiAnnotations(doc)
        ws.settings.values['texwerk_directory'] = fork_dir
        ws.settings.values['texwerk_share_scope'] = 'local'
        ws.settings.values['texwerk_web_compile'] = 'auto'
        ws.settings.values['auto_build'] = False
        ws.settings.values['ai_fix_enabled'] = True
        ws.settings.values['ai_annotation_presets'] = default_annotation_presets()
        ws.settings.values['ai_fix_annotation_trusted_dirs'] = [root]

        sender_calls = []

        class FakeSender(object):
            def send_annotations(self, entries, on_sent=None):
                sender_calls.append(list(entries))
                for d, ann in entries:
                    d.ai_annotations.mark_sent(ann['id'], True)
                if on_sent is not None:
                    on_sent()

        ws.get_annotation_sender = lambda: FakeSender()
        ws.get_annotation_entries = lambda: [
            (d, a) for d in ws.open_documents
            for a in d.ai_annotations.get_all()]

        session = CollabSession(ws, root, project_id=project_id)
        session.start()
        ws._collab_session = session

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.02)

        def pump_until(pred, timeout_s):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        def http_ai():
            return api_request(session.base_url, project_id, 'GET', '/api/ai-annotations')

        try:
            self.assertTrue(pump_until(
                lambda: session.state in ('active', 'error'), 25),
                f'state={session.state} detail={session.state_detail}')
            self.assertEqual(session.state, 'active', session.state_detail)
            self.assertTrue(pump_until(
                lambda: (session.get_binding_for_document(doc) is not None
                         and session.get_binding_for_document(doc).attached), 15))
            # 预设列表与 AI 开关已发布到 Y.Doc（网页下拉立即有项可选）
            self.assertTrue(pump_until(
                lambda: len(http_ai().get('presets') or []) > 0
                and http_ai().get('aiEnabled') is True, 15), 'presets not published')

            # --- 1. 本机创建批注 -> 网页端实时看到 ---
            alpha_cp = initial.index('Alpha')
            ann = doc.ai_annotations.add_at_range(
                alpha_cp, alpha_cp + 5, comment='Improve alpha', preset='improve-writing')
            self.assertIsNotNone(ann)
            u16_alpha = offsets.cp_to_utf16(initial, alpha_cp)

            def web_sees_local():
                items = http_ai().get('annotations') or []
                return any(i.get('comment') == 'Improve alpha' and i.get('from') == u16_alpha
                           and i.get('quote') == 'Alpha' and i.get('preset') == 'improve-writing'
                           for i in items)

            self.assertTrue(pump_until(web_sees_local, 15),
                            f'http={http_ai()} local_key={ann.get("collab_key")}')
            key1 = ann['collab_key']
            self.assertTrue(key1)

            # --- 2. 网页端改指令/预设 -> 本机模型同步更新 ---
            api_request(session.base_url, project_id, 'POST', '/api/ai-annotations',
                        user_name='WebBob',
                        body={'op': 'update', 'id': key1, 'comment': 'Edited on web',
                              'preset': 'fix-latex-code'})
            self.assertTrue(pump_until(
                lambda: ann.get('comment') == 'Edited on web'
                and ann.get('preset') == 'fix-latex-code', 15),
                f'ann={ann}')

            # --- 3. 网页端在 emoji 后新建第二条 -> 本机码点区间与高亮准确 ---
            gamma_cp = initial.index('gamma')
            u16_gamma = offsets.cp_to_utf16(initial, gamma_cp)
            created_resp = api_request(session.base_url, project_id, 'POST', '/api/ai-annotations',
                                       user_name='WebBob',
                                       body={'op': 'create', 'path': 'main.tex',
                                             'from': u16_gamma, 'to': u16_gamma + 5,
                                             'comment': 'Web gamma note', 'preset': None})
            key2 = created_resp.get('id')
            self.assertTrue(key2)

            def local_has_second():
                return any(a.get('collab_key') == key2 for a in doc.ai_annotations.get_all())

            self.assertTrue(pump_until(local_has_second, 15))
            ann2 = next(a for a in doc.ai_annotations.get_all() if a.get('collab_key') == key2)
            i2_s, i2_e = doc.ai_annotations.get_iters(ann2)
            self.assertEqual((i2_s.get_offset(), i2_e.get_offset()), (gamma_cp, gamma_cp + 5))
            self.assertEqual(doc.ai_annotations.get_text(ann2), 'gamma')

            # --- 4. 本机在批注前插入文本 -> Y.Map 中的相对锚点随 marks 一起移动 ---
            shift_cp = initial.index('😀')
            doc.source_buffer.insert(doc.source_buffer.get_iter_at_offset(shift_cp), 'Prefix ')
            self.assertTrue(pump_until(
                lambda: any(i.get('id') == key1 and i.get('quote') == 'Alpha'
                            and i.get('from') == u16_alpha + len('Prefix ')
                            for i in (http_ai().get('annotations') or [])), 15),
                f'positions not shifted: {http_ai()}')

            # --- 5. 网页端点 Send -> 本机 AnnotationSender 执行并回写 sent 与结果回执 ---
            api_request(session.base_url, project_id, 'POST', '/api/ai-annotations',
                        user_name='WebBob',
                        body={'op': 'send', 'ids': [key1]})
            self.assertTrue(pump_until(
                lambda: len(sender_calls) == 1 and ann.get('sent') is True, 15),
                f'calls={sender_calls} ann={ann}')
            self.assertEqual(sender_calls[0][0][1]['id'], ann['id'])

            def web_sees_sent():
                data = http_ai()
                items = {i.get('id'): i for i in (data.get('annotations') or [])}
                return key1 in items and items[key1].get('sent') is True

            self.assertTrue(pump_until(web_sees_sent, 15))

            # --- 6. 网页端删除第二条 -> 本机同步移除（不会被本地旧快照复活） ---
            api_request(session.base_url, project_id, 'POST', '/api/ai-annotations',
                        user_name='WebBob', body={'op': 'delete', 'id': key2})
            self.assertTrue(pump_until(
                lambda: all(a.get('collab_key') != key2 for a in doc.ai_annotations.get_all()), 15))
            self.assertTrue(pump_until(
                lambda: all(i.get('id') != key2 for i in (http_ai().get('annotations') or [])), 15))

            # --- 7. 本机删除剩余批注 -> 网页端同步移除 ---
            doc.ai_annotations.remove(ann['id'])
            self.assertTrue(pump_until(
                lambda: all(i.get('id') != key1 for i in (http_ai().get('annotations') or [])), 15))
        finally:
            session.stop(block=True)
            doc.ai_annotations.shutdown()
            shutil.rmtree(root, ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_fork_host_controlled_phitex_compile_end_to_end(self):
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        import subprocess
        import time
        import urllib.request
        from gi.repository import GLib
        from setzer.collab.session import CollabSession
        from setzer.collab.server import api_request
        from setzer.helpers.observable import Observable

        fork_dir = os.path.realpath(fork_checkout_for_tests())
        phitex_bin = shutil.which('phitex') or os.path.expanduser('~/.local/bin/phitex')
        phitex_dir = os.path.dirname(phitex_bin)
        if phitex_dir not in os.environ.get('PATH', ''):
            os.environ['PATH'] = phitex_dir + ':' + os.environ.get('PATH', '')

        root = tempfile.mkdtemp(prefix='tw-fork-host-')
        project_id = 'forkcompile'
        main_path = os.path.join(root, 'main.tex')
        initial = ('\\documentclass{article}\n\\begin{document}\n'
                   'InitialTextToken\n\\end{document}\n')
        with open(main_path, 'w', encoding='utf-8') as handle:
            handle.write(initial)
        doc = self._make_document(main_path, initial)
        doc.controller = None

        class PreviewStub:
            def __init__(self):
                self.pdf_filename = None

            def set_pdf_filename(self, path):
                self.pdf_filename = path

        doc.preview = PreviewStub()

        class RealPhitexBS(Observable):
            def __init__(self):
                super().__init__()
                self.build_state = 'idle'
                self.build_mode = 'build'
                self.is_auto_build = False
                self.build_log_data = {'items': [], 'error_count': 0, 'warning_count': 0}
                self.calls = 0
                self.last_output_directory = os.path.join(root, 'phitex-out')

            def get_build_state(self):
                return self.build_state

            def set_build_mode(self, mode):
                self.build_mode = mode

            def change_build_state(self, state):
                self.build_state = state
                self.add_change_code('build_state_change', state)

            def start_building(self):
                self.change_build_state('building_in_progress')
                self.calls += 1

                def worker():
                    os.makedirs(self.last_output_directory, exist_ok=True)
                    r = subprocess.run(
                        [phitex_bin, 'build', '--engine', 'xelatex', '--synctex',
                         '-o', self.last_output_directory, main_path],
                        cwd=root, stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, timeout=120)
                    pdf_path = os.path.join(self.last_output_directory, 'main.pdf')
                    ok = r.returncode == 0 and os.path.isfile(pdf_path)

                    def done():
                        detail = (r.stderr or '')[-600:] + ' | ' + (r.stdout or '')[-600:]
                        self.build_log_data = {
                            'items': [] if ok else [
                                ('Error', 'LaTeX', main_path, 2,
                                 f'rc={r.returncode} pdf_exists={os.path.isfile(pdf_path)} {detail}')],
                            'error_count': 0 if ok else 1,
                            'warning_count': 0,
                        }
                        if ok:
                            doc.preview.set_pdf_filename(pdf_path)
                        self.change_build_state('idle')
                        return False

                    GLib.idle_add(done)

                threading.Thread(target=worker, daemon=True).start()

        bs = RealPhitexBS()
        doc.build_system = bs
        ws = self._make_workspace(root, doc)
        ws.settings.values['texwerk_directory'] = fork_dir
        ws.settings.values['texwerk_share_scope'] = 'local'
        ws.settings.values['texwerk_web_compile'] = 'auto'
        ws.settings.values['auto_build'] = False

        session = CollabSession(ws, root, project_id=project_id)
        session.start()

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.02)

        def pump_until(pred, timeout_s):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        try:
            self.assertTrue(pump_until(
                lambda: session.state in ('active', 'error'), 25),
                f'session state={session.state} detail={session.state_detail}')
            self.assertEqual(session.state, 'active', session.state_detail)
            self.assertTrue(session.external_compile)
            self.assertTrue(pump_until(
                lambda: session.get_binding_for_document(doc) is not None
                and session.get_binding_for_document(doc).attached, 15))

            # 用户在 NeoSetzer 中输入最新文本后立即 Build（不等 120ms 落盘防抖），
            # 验证 flush_barrier + persistAll 保证编译读到的就是最新磁盘内容。
            marker = 'FlushedMarker' + str(int(time.time()) % 1000000)
            buf = doc.source_buffer
            buf.insert(buf.get_iter_at_offset(buf.get_char_count() - 15), marker + '\n')
            # 远端先输入（触发编译前未落盘的 Y.Doc 改动）由 peer bridge 模拟浏览器
            peer_events = []
            peer = SidecarBridge(fork_dir, on_message=None)
            peer.start()
            try:
                ws_url = (session.base_url.replace('http://', 'ws://', 1)
                          + '/ws?project=' + project_id + '&name=BrowserPeer')
                peer.send({'cmd': 'connect', 'url': ws_url})
                end = time.monotonic() + 10
                synced = False
                while time.monotonic() < end and not synced:
                    peer.drain_pending(lambda item: peer_events.append(item))
                    synced = any(m.get('type') == 'synced' for m in peer_events)
                    time.sleep(0.05)
                self.assertTrue(synced, 'browser peer failed to sync')

                self.assertTrue(session.compile())
                rev1 = session.compile_info.get('rev', 0)
                ok = pump_until(
                    lambda: bs.calls >= 1
                    and session.compile_info.get('state') == 'done'
                    and session.compile_info.get('ok'),
                    60)
                self.assertTrue(ok, f'compile_info={session.compile_info}')
                rev1 = session.compile_info['rev']
                self.assertTrue(session.compile_info['by'].startswith('NeoSetzer'))

                # fork 通过原生 /pdf 接口分发的就是 NeoSetzer 刚编出的 PDF
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                pdf_url = f'{session.base_url}/pdf/{project_id}/output.pdf?name=WebViewer'
                with opener.open(pdf_url, timeout=10) as resp:
                    self.assertEqual(resp.status, 200)
                    served_pdf = resp.read()
                self.assertTrue(served_pdf.startswith(b'%PDF-'))
                local_pdf = doc.preview.pdf_filename
                with open(local_pdf, 'rb') as fh:
                    self.assertEqual(served_pdf, fh.read())
                if shutil.which('pdftotext'):
                    r = subprocess.run(['pdftotext', local_pdf, '-'],
                                       capture_output=True, text=True, timeout=15)
                    self.assertIn(marker, r.stdout,
                                  'PDF served via TeXWerk must contain text typed right before compile')

                # TeXWerk 自身设置被锁定：autoCompile 不能开启、engine 不被网页改
                s_res = api_request(
                    session.base_url, project_id, 'POST', '/api/settings',
                    user_name='WebUser', body={'autoCompile': True, 'engine': 'lualatex'})
                self.assertFalse(s_res['settings']['autoCompile'])
                self.assertNotEqual(s_res['settings']['engine'], 'lualatex')

                # 策略 auto：网页点击 /api/compile 不跑 latexmk，而是发请求给 NeoSetzer 自动编译
                calls_before = bs.calls
                r = api_request(session.base_url, project_id, 'POST', '/api/compile',
                                user_name='WebUser')
                self.assertTrue(r['accepted'])
                self.assertTrue(r['external'])
                self.assertTrue(pump_until(
                    lambda: bs.calls > calls_before
                    and session.compile_info.get('state') == 'done'
                    and session.compile_info.get('ok')
                    and session.compile_info.get('rev', 0) > rev1,
                    45), f'auto policy did not build: calls={bs.calls} info={session.compile_info}')
                self.assertGreater(session.compile_info['rev'], rev1)
                rev1 = session.compile_info['rev']

                # 策略 deny：网页点击被拒绝且不触发本机构建
                session.set_web_compile_policy('deny')
                pump(0.4)
                calls_before = bs.calls
                r = api_request(session.base_url, project_id, 'POST', '/api/compile',
                                user_name='WebUser')
                self.assertFalse(r['accepted'])
                pump(0.8)
                self.assertEqual(bs.calls, calls_before)

                # 策略 ask：网页点击进入待批准列表，批准后才由 NeoSetzer 编译
                session.set_web_compile_policy('ask')
                pump(0.4)
                calls_before = bs.calls
                r = api_request(session.base_url, project_id, 'POST', '/api/compile',
                                user_name='WebUser')
                self.assertTrue(r['accepted'])
                self.assertTrue(pump_until(
                    lambda: len(session.get_pending_compile_requests()) >= 1, 5))
                pump(0.5)
                self.assertEqual(bs.calls, calls_before)
                session.approve_compile_requests()
                prev_rev = session.compile_info['rev']
                self.assertTrue(pump_until(
                    lambda: bs.calls > calls_before
                    and session.compile_info.get('state') == 'done'
                    and session.compile_info.get('ok')
                    and session.compile_info.get('rev', 0) > prev_rev,
                    45), f'ask policy approved build did not finish: {session.compile_info}')
                self.assertEqual(session.get_pending_compile_requests(), [])

                # 外部编译期间本地预览不被 _refresh_preview_pdf 切到 .texwerk/build 副本
                self.assertEqual(doc.preview.pdf_filename, local_pdf)
            finally:
                peer.stop()
        finally:
            session.stop(block=True)
            shutil.rmtree(root, ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_extra_project_pdf_seed_and_host_compile_routing(self):
        import base64
        import types
        from gi.repository import GLib
        from setzer.collab import host_build as hb_mod
        from setzer.collab.session import CollabSession
        from setzer.helpers.observable import Observable

        root_tmp = tempfile.mkdtemp(prefix='tw-extra-coord-')
        d1 = os.path.join(root_tmp, 'one')
        d2 = os.path.join(root_tmp, 'two')
        d3 = os.path.join(root_tmp, 'three')
        for d in (d1, d2, d3):
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, 'main.tex'), 'w', encoding='utf-8') as fh:
                fh.write('\\documentclass{article}\\begin{document}x\\end{document}\n')

        init_pdf2 = b'%PDF-1.4\n%extra-initial-pdf\n%%EOF\n'
        pdf2_path = os.path.join(d2, 'main.pdf')
        with open(pdf2_path, 'wb') as fh:
            fh.write(init_pdf2)

        class FakeBS(Observable):
            def __init__(self, out_pdf):
                super().__init__()
                self.build_state = 'idle'
                self.out_pdf = out_pdf
                self.build_log_data = {'items': [], 'error_count': 0, 'warning_count': 0}
                self.last_output_directory = os.path.dirname(out_pdf)
                self.calls = 0
                self.doc = None

            def get_build_state(self):
                return self.build_state

            def set_build_mode(self, mode):
                self.build_mode = mode

            def start_building(self):
                self.calls += 1
                self.build_state = 'building_in_progress'

                def finish():
                    os.makedirs(os.path.dirname(self.out_pdf), exist_ok=True)
                    payload = b'%PDF-1.4\n%rebuilt-by-extra-' + str(self.calls).encode() + b'\n%%EOF\n'
                    with open(self.out_pdf, 'wb') as fh:
                        fh.write(payload)
                    if self.doc is not None:
                        self.doc.preview.pdf_filename = self.out_pdf
                    self.build_state = 'idle'
                    self.add_change_code('build_state_change', 'idle')
                    return False

                GLib.timeout_add(30, finish)

        bs1 = FakeBS(os.path.join(d1, 'out', 'main.pdf'))
        bs2 = FakeBS(os.path.join(d2, 'out', 'main.pdf'))
        doc1 = self._make_document(os.path.join(d1, 'main.tex'), 'one')
        doc2 = self._make_document(os.path.join(d2, 'main.tex'), 'two')
        bs1.doc = doc1
        bs2.doc = doc2
        doc1.build_system = bs1
        doc2.build_system = bs2
        doc1.preview = types.SimpleNamespace(pdf_filename=None)
        doc2.preview = types.SimpleNamespace(pdf_filename=pdf2_path)

        ws = self._make_workspace(d1, doc1)
        ws.open_documents = [doc1, doc2]
        ws.project_directories = [d1, d2]
        ws.get_root_or_active_latex_document = lambda document=None: document or doc1
        ws.get_magic_root_or_active_latex_document = lambda source_document=None: source_document or doc1

        session = CollabSession(ws, d1, project_id='proj1')
        session.state = 'active'
        session.external_compile = True
        session.base_url = 'http://127.0.0.1:9'
        session.control_token = 'tok'
        session.server = types.SimpleNamespace()
        session.user_name = 'HostUser'
        session.compile_info = {'sentinel': True}
        session.shared_projects = [
            ('proj1', os.path.realpath(d1)),
            ('proj2', os.path.realpath(d2)),
            ('proj3', os.path.realpath(d3)),
        ]

        calls = []
        orig_request = hb_mod.api_request
        orig_toast = hb_mod.toast.show
        hb_mod.toast.show = lambda *a, **k: None

        def fake_request(base_url, project_id, method, path, body=None, token=None, timeout=30, **kw):
            calls.append((project_id, path, body, token))
            return {'compile': {'rev': 99, 'hasPdf': True, 'state': 'done', 'ok': True}}

        hb_mod.api_request = fake_request
        coord = hb_mod.HostBuildCoordinator(session)

        def pump(seconds):
            end = time.monotonic() + seconds
            ctx = GLib.MainContext.default()
            while time.monotonic() < end:
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.01)

        def pump_until(pred, timeout_s):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        try:
            # 1. 非主项目已有 PDF 被播种到对应 project_id，不触碰主项目
            self.assertTrue(coord.seed_extra_projects_pdfs())
            self.assertTrue(pump_until(lambda: any(
                pid == 'proj2' and path == '/api/host/compile' for pid, path, _b, _t in calls), 5))
            pump(0.3)
            seed_posts = [(pid, b) for pid, path, b, _t in calls if path == '/api/host/compile']
            self.assertEqual(len(seed_posts), 1)
            self.assertEqual(seed_posts[0][0], 'proj2')
            self.assertEqual(seed_posts[0][1]['mainFile'], 'main.tex')
            self.assertEqual(base64.b64decode(seed_posts[0][1]['pdfBase64']), init_pdf2)
            self.assertIn(('proj2', '/api/settings'), [(pid, path) for pid, path, _b, _t in calls])
            # 再次播种不会重发已播种的 proj2（proj3 尚无 PDF，允许后续补播）
            coord.seed_extra_projects_pdfs()
            pump(0.3)
            proj2_seed_posts = [b for pid, path, b, _t in calls
                                if pid == 'proj2' and path == '/api/host/compile']
            self.assertEqual(len(proj2_seed_posts), 1)

            # 2. 网页在非主项目上点编译：同一请求 id 重复送达只编译一次，PDF 回传到该项目
            calls.clear()
            coord.handle_remote_compile_request('proj2', {'id': 'req-A', 'by': 'PhoneUser'})
            coord.handle_remote_compile_request('proj2', {'id': 'req-A', 'by': 'PhoneUser'})
            ok = pump_until(lambda: any(
                pid == 'proj2' and path == '/api/host/compile'
                and isinstance(b, dict) and b.get('phase') == 'done' for pid, path, b, _t in calls), 10)
            self.assertTrue(ok, f'extra compile not published: {calls}')
            pump(0.3)
            phases = [b.get('phase') for pid, path, b, _t in calls if path == '/api/host/compile']
            self.assertEqual(phases, ['flush', 'running', 'done'])
            done_body = [b for _pid, _p, b, _t in calls
                         if _p == '/api/host/compile' and b.get('phase') == 'done'][0]
            self.assertTrue(done_body['ok'])
            with open(bs2.out_pdf, 'rb') as fh:
                self.assertEqual(base64.b64decode(done_body['pdfBase64']), fh.read())
            self.assertEqual(bs1.calls, 0)
            self.assertEqual(session.compile_info, {'sentinel': True})

            # 3. 未在 NeoSetzer 中打开的非主项目：报告可读错误且不把协调器卡 busy
            calls.clear()
            coord.handle_remote_compile_request('proj3', {'id': 'req-B', 'by': 'PhoneUser'})
            self.assertTrue(pump_until(lambda: any(
                pid == 'proj3' and path == '/api/host/compile'
                and b.get('phase') == 'done' and b.get('ok') is False
                for pid, path, b, _t in calls), 5))
            pump(0.2)
            self.assertFalse(coord.busy)
            self.assertFalse(coord.flushing)
        finally:
            coord.shutdown()
            hb_mod.api_request = orig_request
            hb_mod.toast.show = orig_toast
            shutil.rmtree(root_tmp, ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_multi_project_webui_pdf_and_compile_end_to_end(self):
        '''真实 TeXWerk 服务端：非主项目 PDF 自动播种；网页点编译经回环回调触发 NeoSetzer 构建该项目。'''
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        import subprocess
        import time
        import urllib.error
        import urllib.request
        from gi.repository import GLib
        from setzer.collab.session import CollabSession
        from setzer.collab.server import api_request
        from setzer.helpers.observable import Observable

        fork_dir = os.path.realpath(fork_checkout_for_tests())
        phitex_bin = shutil.which('phitex') or os.path.expanduser('~/.local/bin/phitex')
        phitex_dir = os.path.dirname(phitex_bin)
        if phitex_dir not in os.environ.get('PATH', ''):
            os.environ['PATH'] = phitex_dir + ':' + os.environ.get('PATH', '')

        base_tmp = tempfile.mkdtemp(prefix='tw-multi-proj-')
        root1 = os.path.join(base_tmp, 'firstproj')
        root2 = os.path.join(base_tmp, 'secondproj')
        os.makedirs(root1, exist_ok=True)
        os.makedirs(root2, exist_ok=True)
        main1 = os.path.join(root1, 'main.tex')
        main2 = os.path.join(root2, 'main.tex')
        with open(main1, 'w', encoding='utf-8') as fh:
            fh.write('\\documentclass{article}\n\\begin{document}\nPrimaryOnlyText\n\\end{document}\n')
        with open(main2, 'w', encoding='utf-8') as fh:
            fh.write('\\documentclass{article}\n\\begin{document}\nExtraInitialPdfText\n\\end{document}\n')

        # 先让第二个项目磁盘上有现成的 PDF（模拟 NeoSetzer 里已打开并预览过的另一项目）。
        pre = subprocess.run(
            [phitex_bin, 'build', '--engine', 'xelatex', '-o', root2, main2],
            cwd=root2, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        self.assertEqual(pre.returncode, 0, (pre.stderr or '')[-500:])
        initial_pdf2 = os.path.join(root2, 'main.pdf')
        self.assertTrue(os.path.isfile(initial_pdf2))

        doc1 = self._make_document(main1, open(main1, encoding='utf-8').read())
        doc2 = self._make_document(main2, open(main2, encoding='utf-8').read())
        doc1.controller = None
        doc2.controller = None

        class PreviewStub:
            def __init__(self, pdf):
                self.pdf_filename = pdf

            def set_pdf_filename(self, path):
                self.pdf_filename = path

        doc1.preview = PreviewStub(None)
        doc2.preview = PreviewStub(initial_pdf2)

        def make_bs(doc, out_dir):
            class BS(Observable):
                def __init__(self):
                    super().__init__()
                    self.build_state = 'idle'
                    self.is_auto_build = False
                    self.build_log_data = {'items': [], 'error_count': 0, 'warning_count': 0}
                    self.last_output_directory = out_dir
                    self.calls = 0

                def get_build_state(self):
                    return self.build_state

                def set_build_mode(self, mode):
                    pass

                def change(self, state):
                    self.build_state = state
                    self.add_change_code('build_state_change', state)

                def start_building(self):
                    self.change('building_in_progress')
                    self.calls += 1
                    src = doc.get_filename()

                    def worker():
                        os.makedirs(out_dir, exist_ok=True)
                        r = subprocess.run(
                            [phitex_bin, 'build', '--engine', 'xelatex', '-o', out_dir, src],
                            cwd=os.path.dirname(src), stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=120)
                        pdf = os.path.join(out_dir, os.path.splitext(os.path.basename(src))[0] + '.pdf')
                        ok = r.returncode == 0 and os.path.isfile(pdf)

                        def done():
                            self.build_log_data = {
                                'items': [] if ok else [('Error', 'LaTeX', src, 2, 'build failed')],
                                'error_count': 0 if ok else 1, 'warning_count': 0,
                            }
                            if ok:
                                doc.preview.set_pdf_filename(pdf)
                            self.change('idle')
                            return False

                        GLib.idle_add(done)

                    threading.Thread(target=worker, daemon=True).start()

            return BS()

        bs1 = make_bs(doc1, os.path.join(root1, 'out'))
        bs2 = make_bs(doc2, os.path.join(root2, 'out'))
        doc1.build_system = bs1
        doc2.build_system = bs2

        ws = self._make_workspace(root1, doc1)
        ws.settings.values['texwerk_directory'] = fork_dir
        ws.settings.values['texwerk_share_scope'] = 'local'
        ws.settings.values['texwerk_web_compile'] = 'auto'
        ws.settings.values['auto_build'] = False
        ws.open_documents = [doc1, doc2]
        ws.project_directories = [root1, root2]
        ws.get_root_or_active_latex_document = lambda document=None: document or doc1
        ws.get_magic_root_or_active_latex_document = lambda source_document=None: source_document or doc1

        session = CollabSession(ws, root1, project_id='firstproj')
        session.start()

        def pump(seconds):
            end = time.monotonic() + seconds
            ctx = GLib.MainContext.default()
            while time.monotonic() < end:
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.02)

        def pump_until(pred, timeout_s):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def fetch_pdf_bytes(pid):
            try:
                with opener.open(f'{session.base_url}/pdf/{pid}/output.pdf?name=Web', timeout=5) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as err:
                err.read()
                return err.code, b''

        try:
            self.assertTrue(pump_until(
                lambda: session.state in ('active', 'error'), 25), session.state_detail)
            self.assertEqual(session.state, 'active', session.state_detail)
            extra_ids = [pid for pid, _d in session.shared_projects if pid != session.project_id]
            self.assertEqual(extra_ids, ['secondproj'])
            extra_pid = extra_ids[0]

            # 1) 网页打开非主项目即可拿到已播种的现成 PDF，无需先编译
            with open(initial_pdf2, 'rb') as fh:
                expected_seed = fh.read()
            self.assertTrue(pump_until(
                lambda: fetch_pdf_bytes(extra_pid) == (200, expected_seed), 20))
            self.assertEqual(bs2.calls, 0)

            # 2) 网页端修改非主项目源码后点击编译：经 /compile-request 回调由 NeoSetzer 编译该项目
            marker = 'ExtraWebEdit' + str(int(time.time()) % 1000000)
            new_tex = ('\\documentclass{article}\n\\begin{document}\n'
                       + marker + '\n\\end{document}\n')
            api_request(session.base_url, extra_pid, 'PUT', '/api/file',
                        user_name='WebUser', query={'path': 'main.tex'},
                        body=new_tex.encode('utf-8'))
            r = api_request(session.base_url, extra_pid, 'POST', '/api/compile',
                            user_name='WebUser')
            self.assertTrue(r['accepted'])
            self.assertTrue(pump_until(
                lambda: bs2.calls >= 1 and fetch_pdf_bytes(extra_pid)[0] == 200
                and fetch_pdf_bytes(extra_pid)[1] != expected_seed
                and fetch_pdf_bytes(extra_pid)[1].startswith(b'%PDF-'), 60))
            self.assertEqual(bs1.calls, 0, 'compiling extra project must not rebuild primary project')
            with open(doc2.preview.pdf_filename, 'rb') as fh:
                built_bytes = fh.read()
            self.assertEqual(fetch_pdf_bytes(extra_pid)[1], built_bytes)
            if shutil.which('pdftotext'):
                r_txt = subprocess.run(
                    ['pdftotext', doc2.preview.pdf_filename, '-'],
                    capture_output=True, text=True, timeout=15)
                self.assertIn(marker, r_txt.stdout)
        finally:
            session.stop(block=True)
            shutil.rmtree(base_tmp, ignore_errors=True)

    def test_webui_synctex_precise_forward_and_inverse_e2e(self):
        '''WebUI /api/synctex/view|edit|lines 全部经宿主桥走 NeoSetzer 精准链，跨文件与坐标落点准确。'''
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        if not (shutil.which('pdflatex') and shutil.which('synctex')):
            self.skipTest('pdflatex / synctex missing')
        import subprocess
        import time
        import types
        from unittest import mock
        from gi.repository import GLib
        from setzer.collab import sync_bridge
        from setzer.collab.session import CollabSession
        from setzer.collab.server import api_request
        from setzer.document.build_system.build_system import BuildSystem
        from setzer.helpers.observable import Observable

        fork_dir = os.path.realpath(fork_checkout_for_tests())
        base_tmp = tempfile.mkdtemp(prefix='tw-synctex-proj-')
        root1 = os.path.join(base_tmp, 'firstproj')
        root2 = os.path.join(base_tmp, 'secondproj')
        os.makedirs(root1, exist_ok=True)
        os.makedirs(root2, exist_ok=True)
        main1 = os.path.join(root1, 'main.tex')
        main2 = os.path.join(root2, 'main.tex')
        sub2 = os.path.join(root2, 'sub.tex')
        with open(main1, 'w', encoding='utf-8') as fh:
            fh.write('\\documentclass{article}\n\\begin{document}\nMainProjLineOne\n\\end{document}\n')
        with open(main2, 'w', encoding='utf-8') as fh:
            fh.write('\\documentclass{article}\n\\begin{document}\n\nRootDocFirstLine\n\n\\input{sub}\n\\end{document}\n')
        with open(sub2, 'w', encoding='utf-8') as fh:
            fh.write('SubAlphaUniqueSentence.\n\nSubGammaDistinctSentence.\n')

        def run_pdflatex(src):
            out_dir = os.path.join(os.path.dirname(src), 'out')
            os.makedirs(out_dir, exist_ok=True)
            r = subprocess.run(
                ['pdflatex', '-interaction=nonstopmode', '-synctex=1',
                 '-output-directory=' + out_dir, src],
                cwd=os.path.dirname(src), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=60)
            pdf = os.path.join(out_dir, os.path.splitext(os.path.basename(src))[0] + '.pdf')
            return r.returncode == 0 and os.path.isfile(pdf), pdf

        ok_seed, seed_pdf2 = run_pdflatex(main2)
        self.assertTrue(ok_seed)

        doc1 = self._make_document(main1, open(main1, encoding='utf-8').read())
        doc2 = self._make_document(main2, open(main2, encoding='utf-8').read())
        doc1.controller = None
        doc2.controller = None

        class PreviewStub:
            def __init__(self, pdf=None):
                self.pdf_filename = pdf

            def set_pdf_filename(self, path):
                self.pdf_filename = path

        doc1.preview = PreviewStub()
        doc2.preview = PreviewStub(seed_pdf2)

        def make_bs(doc):
            class BS(Observable):
                def __init__(self):
                    super().__init__()
                    self.build_state = 'idle'
                    self.is_auto_build = False
                    self.build_log_data = {'items': [], 'error_count': 0, 'warning_count': 0}
                    self.last_output_directory = os.path.join(os.path.dirname(doc.get_filename()), 'out')
                    self.calls = 0

                def get_build_state(self):
                    return self.build_state

                def set_build_mode(self, mode):
                    pass

                def change(self, state):
                    self.build_state = state
                    self.add_change_code('build_state_change', state)

                def is_phitex_live_build(self):
                    return False

                def synctex_is_fresh(self):
                    return True

                def _phitex_synctex_lines_unreliable(self):
                    return False

                def start_building(self):
                    self.change('building_in_progress')
                    self.calls += 1
                    src = doc.get_filename()

                    def worker():
                        ok, pdf = run_pdflatex(src)

                        def done():
                            self.build_log_data = {
                                'items': [] if ok else [('Error', 'LaTeX', src, 2, 'build failed')],
                                'error_count': 0 if ok else 1, 'warning_count': 0,
                            }
                            if ok:
                                doc.preview.set_pdf_filename(pdf)
                            self.change('idle')
                            return False

                        GLib.idle_add(done)

                    threading.Thread(target=worker, daemon=True).start()

            bs = BS()
            bs._map_pdf_offset_to_source = types.MethodType(BuildSystem._map_pdf_offset_to_source, bs)
            bs.get_synctex_word_bounds = types.MethodType(BuildSystem.get_synctex_word_bounds, bs)
            return bs

        bs1, bs2 = make_bs(doc1), make_bs(doc2)
        doc1.build_system = bs1
        doc2.build_system = bs2

        ws = self._make_workspace(root1, doc1)
        ws.settings.values['texwerk_directory'] = fork_dir
        ws.settings.values['texwerk_share_scope'] = 'local'
        ws.settings.values['texwerk_web_compile'] = 'auto'
        ws.settings.values['auto_build'] = False
        ws.open_documents = [doc1, doc2]
        ws.project_directories = [root1, root2]
        ws.get_root_or_active_latex_document = lambda document=None: document or doc1
        ws.get_magic_root_or_active_latex_document = lambda source_document=None: source_document or doc1

        session = CollabSession(ws, root1, project_id='firstproj')
        session.start()

        def pump(seconds):
            end = time.monotonic() + seconds
            ctx = GLib.MainContext.default()
            while time.monotonic() < end:
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.02)

        def pump_until(pred, timeout_s):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        def api_async(method, pid, path, query=None, body=None):
            box = {}

            def worker():
                try:
                    box['value'] = api_request(
                        session.base_url, pid, method, path,
                        user_name='WebUser', query=query, body=body, timeout=20)
                except Exception as error:
                    box['error'] = error

            threading.Thread(target=worker, daemon=True).start()
            end = time.monotonic() + 25
            while time.monotonic() < end and 'value' not in box and 'error' not in box:
                pump(0.05)
            if 'error' in box:
                raise box['error']
            self.assertIn('value', box, 'async api_request timed out: ' + path)
            return box['value']

        bridge_calls = []
        orig_handle = sync_bridge.handle_synctex_request

        def spy_handle(sess, path, payload):
            bridge_calls.append((path, dict(payload or {})))
            return orig_handle(sess, path, payload)

        try:
            self.assertTrue(pump_until(
                lambda: session.state in ('active', 'error'), 25), session.state_detail)
            self.assertEqual(session.state, 'active', session.state_detail)
            self.assertIsNotNone(session.agent_bridge)
            extra_pid = [pid for pid, _d in session.shared_projects if pid != session.project_id][0]

            # 非主项目开场自动播种已有 PDF + synctex：等 adopted PDF 可访问（即 project.lastPdf 已就位）。
            import urllib.request

            def pdf_ready():
                try:
                    with urllib.request.urlopen(
                            f'{session.base_url}/pdf/{extra_pid}/output.pdf?name=Web', timeout=3) as resp:
                        return resp.status == 200
                except Exception as error:
                    if hasattr(error, 'close'):
                        try:
                            error.close()
                        except Exception:
                            pass
                    return False

            with mock.patch.object(sync_bridge, 'handle_synctex_request', side_effect=spy_handle):
                self.assertTrue(pump_until(pdf_ready, 30), 'seeded PDF never became available on TeXWerk')
                self.assertTrue(os.path.isfile(os.path.join(root2, '.texwerk', 'build', 'main.synctex.gz')))

                # 1) 正查：WebUI 请求子文件 sub.tex 第 1/3 行 → 各自独立页内高度，且带 rect 高亮框
                v1 = api_async('GET', extra_pid, '/api/synctex/view',
                               query={'file': 'sub.tex', 'line': '1'})
                v3 = api_async('GET', extra_pid, '/api/synctex/view',
                               query={'file': 'sub.tex', 'line': '3'})
                self.assertEqual(v1.get('page'), 1, v1)
                self.assertEqual(v3.get('page'), 1, v3)
                self.assertIn('rect', v1)
                self.assertLess(v1['y'], v3['y'], (v1, v3))

                # 2) 反查：用正查 line 3 矩形内一点反查 → 精确回到 sub.tex:3 而非 bwrap 外路径
                rect3 = v3['rect']
                click_x = rect3['x'] + 5.0
                click_y = rect3['y'] + rect3['h'] * 0.6
                e_back = api_async('GET', extra_pid, '/api/synctex/edit', query={
                    'page': str(v3['page']), 'x': str(click_x), 'y': str(click_y)})
                self.assertEqual(e_back.get('file'), 'sub.tex', e_back)
                self.assertEqual(e_back.get('line'), 3, e_back)
                self.assertIsInstance(e_back.get('column'), int)

                # 反查根文件 main.tex 的 RootDocFirstLine（第 4 行）
                vm = api_async('GET', extra_pid, '/api/synctex/view',
                               query={'file': 'main.tex', 'line': '4'})
                self.assertEqual(vm.get('page'), 1, vm)
                rm = vm['rect']
                em = api_async('GET', extra_pid, '/api/synctex/edit', query={
                    'page': '1', 'x': str(rm['x'] + 5.0), 'y': str(rm['y'] + rm['h'] * 0.6)})
                self.assertEqual(em.get('file'), 'main.tex', em)
                self.assertEqual(em.get('line'), 4, em)

                # 3) 批量 lines（评论/AI 钉子的定位源）：返回与 pdfPosition 同构的 page/top/bottom
                pins = api_async('POST', extra_pid, '/api/synctex/lines', body={
                    'items': [{'file': 'sub.tex', 'line': 1}, {'file': 'sub.tex', 'line': 3}]})
                results = pins.get('results') or []
                self.assertEqual(len(results), 2, pins)
                self.assertIsNotNone(results[0], pins)
                self.assertIsNotNone(results[1], pins)
                self.assertEqual(results[0]['page'], 1)
                self.assertLess(results[0]['top'], results[1]['top'], pins)

            paths_hit = [p for p, _b in bridge_calls]
            self.assertGreaterEqual(paths_hit.count('/synctex/forward'), 3, paths_hit)
            self.assertGreaterEqual(paths_hit.count('/synctex/backward'), 2, paths_hit)
            self.assertIn('/synctex/lines', paths_hit, paths_hit)
            # 请求里的 pdfRelPath 必须指向 adopted PDF（.texwerk/build），不是 NeoSetzer 预览路径。
            for _path, payload in bridge_calls:
                self.assertIn('.texwerk', payload.get('pdfRelPath', ''), payload)
        finally:
            session.stop(block=True)
            shutil.rmtree(base_tmp, ignore_errors=True)


class SyncBridgeUnitTest(unittest.TestCase):
    '''不依赖 TeXWerk 服务的 sync_bridge 纯逻辑与安全边界测试。'''

    def test_backward_column_mapping_and_path_guards(self):
        import types
        from types import SimpleNamespace
        from unittest import mock
        from setzer.collab import sync_bridge
        from setzer.document.build_system.build_system import BuildSystem

        with tempfile.TemporaryDirectory() as root:
            root_real = os.path.realpath(root)
            sub_path = os.path.join(root_real, 'sub.tex')
            src = 'Header command\n\n  Beta gamma DeltaWord in prose line\n'
            with open(sub_path, 'w', encoding='utf-8') as fh:
                fh.write(src)

            class Doc:
                def __init__(self):
                    self.build_system = None
                    self.preview = SimpleNamespace(pdf_filename=None)

                def get_filename(self):
                    return sub_path

                def get_all_text(self):
                    return src

            class FakeBS:
                def synctex_is_fresh(self):
                    return True

                def _phitex_synctex_lines_unreliable(self):
                    return False

            bs = FakeBS()
            bs._map_pdf_offset_to_source = types.MethodType(BuildSystem._map_pdf_offset_to_source, bs)
            bs.get_synctex_word_bounds = types.MethodType(BuildSystem.get_synctex_word_bounds, bs)
            doc = Doc()
            doc.build_system = bs

            class WS:
                def get_all_documents(self):
                    return [doc]

            session = SimpleNamespace(
                project_id='projA', root_dir=root_real,
                shared_projects=[('projA', root_real)], workspace=WS(), server=None)

            pdf_file = os.path.join(root_real, 'main.pdf')
            with open(pdf_file, 'wb') as fh:
                fh.write(b'%PDF-1.4\n')

            details = {
                'word': 'gamma', 'context': 'Beta gamma DeltaWord', 'pdf_line_offset': 5,
                'pdf_line_text': 'Beta gamma DeltaWord in prose line',
                'glyph_rects': [], 'n_pages': 1, 'page_height': 800.0,
            }
            with mock.patch.object(sync_bridge, '_run_on_main', side_effect=lambda fn, timeout=6.0: fn()), \
                    mock.patch.object(sync_bridge, '_pdf_point_details', return_value=details), \
                    mock.patch.object(sync_bridge.synctex_query, 'synctex_directory_for_source', return_value=root_real), \
                    mock.patch.object(sync_bridge.synctex_query, 'query_source_position',
                                      return_value={'filename': sub_path, 'line': 3, 'column': None, 'offset': None}):
                res = sync_bridge.backward_sync(session, {
                    'project': 'projA', 'pdfPath': pdf_file, 'page': 1, 'x': 50, 'y': 50})
                self.assertTrue(res['ok'] and res['handled'], res)
                self.assertEqual(res['file'], 'sub.tex')
                self.assertEqual(res['line'], 3)
                # PDF offset 5 ('gamma' 起点) 映射到源码行内 'gamma' 的位置（1-based）
                expected_col = src.split('\n')[2].index('gamma') + 1
                self.assertEqual(res['column'], expected_col)

                # 项目外 Input 路径必须拒绝，不能泄漏给 WebUI 或越界打开。
                with mock.patch.object(sync_bridge.synctex_query, 'query_source_position',
                                      return_value={'filename': '/etc/passwd', 'line': 1}):
                    outside = sync_bridge.backward_sync(session, {
                        'project': 'projA', 'pdfPath': pdf_file, 'page': 1, 'x': 50, 'y': 50})
                    self.assertIsNone(outside['file'])

            self.assertIsNone(sync_bridge._allowed_pdf_path(session, root_real, '/etc/passwd'))
            self.assertIsNone(sync_bridge._safe_join_project(root_real, '../../etc/passwd'))
            unknown = sync_bridge.forward_sync(session, {
                'project': 'other-proj', 'pdfPath': pdf_file, 'file': 'sub.tex', 'line': 1})
            self.assertFalse(unknown['ok'])


class _DummySession(object):
    def __init__(self, workspace):
        self.workspace = workspace
        self.state = 'idle'
        self.share_url = None
        self.state_detail = ''
        self.server = None
        self.compile_info = {}
        self.open_comment_count = 0
        self.unread_chat_count = 0
        self.peers = []
        self.root_dir = (getattr(workspace, 'project_directories', None) or [None])[0]
        self.hello_event = {}
        self._listeners = []

    def connect_listener(self, cb):
        self._listeners.append(cb)

    def disconnect_listener(self, cb):
        if cb in self._listeners:
            self._listeners.remove(cb)

    def get_member_names(self):
        return []

    def compile(self):
        pass


_WEB_PEER_NODE_SCRIPT = r'''
import path from 'node:path';
import readline from 'node:readline';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const argValue = (flag) => {
  const i = process.argv.indexOf(flag);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : '';
};
const texwerkDir = argValue('--texwerk-dir');
const url = argValue('--url');
const require = createRequire(path.join(texwerkDir, 'package.json'));
async function loadDep(name, probeKey) {
  const mod = await import(pathToFileURL(require.resolve(name)).href);
  if (mod && mod[probeKey] !== undefined) return mod;
  if (mod && mod.default && mod.default[probeKey] !== undefined) return mod.default;
  throw new Error('cannot load ' + name);
}
const Y = await loadDep('yjs', 'Doc');
const syncProtocol = await loadDep('y-protocols/sync', 'writeSyncStep1');
const encoding = await loadDep('lib0/encoding', 'createEncoder');
const decoding = await loadDep('lib0/decoding', 'createDecoder');
const MSG_SYNC = 0, MSG_AWARENESS = 1;
const ORIGIN = Symbol('web-peer');
const doc = new Y.Doc();
const textsMap = doc.getMap('text');
const aiMap = doc.getMap('aiAnnotations');
const aiMetaMap = doc.getMap('aiAnnotationMeta');
let ws = null, synced = false, helloSeen = false;

function emit(obj) { process.stdout.write(JSON.stringify(obj) + '\n'); }
function sendBinary(bytes) { if (ws && ws.readyState === 1) ws.send(bytes); }
function u16ToCp(text, u16Index) {
  let cp = 0, u16 = 0;
  for (const ch of text) {
    const next = u16 + ch.length;
    if (next > u16Index) break;
    u16 = next; cp++;
  }
  return cp;
}
function absIndex(ytext, rel) {
  if (!rel) return null;
  try {
    const abs = Y.createAbsolutePositionFromRelativePosition(Y.createRelativePositionFromJSON(rel), doc);
    return abs && abs.type === ytext && typeof abs.index === 'number' ? abs.index : null;
  } catch (_e) { return null; }
}
function snapshotItems() {
  const out = [];
  for (const [id, raw] of aiMap) {
    if (!raw || typeof raw !== 'object') continue;
    const pathName = String(raw.path ?? '');
    const ytext = textsMap.get(pathName);
    const u16From = absIndex(ytext, raw.start);
    const u16To = absIndex(ytext, raw.end);
    const text = ytext ? ytext.toString() : '';
    out.push({
      id: String(id), path: pathName,
      from: ytext && u16From !== null ? u16ToCp(text, u16From) : null,
      to: ytext && u16To !== null ? u16ToCp(text, u16To) : null,
      quote: ytext && u16From !== null && u16To !== null ? text.slice(u16From, u16To) : String(raw.quote ?? ''),
      comment: String(raw.comment ?? ''),
      preset: raw.preset ? String(raw.preset) : null,
      sent: Boolean(raw.sent),
      author: String(raw.author ?? ''),
      updatedAt: Number(raw.updatedAt ?? 0),
    });
  }
  return out;
}

doc.on('update', (update, origin) => {
  if (origin === ORIGIN) return;
  const enc = encoding.createEncoder();
  encoding.writeVarUint(enc, MSG_SYNC);
  syncProtocol.writeUpdate(enc, update);
  sendBinary(encoding.toUint8Array(enc));
});
ws = new WebSocket(url);
ws.binaryType = 'arraybuffer';
ws.onmessage = (ev) => {
  if (typeof ev.data === 'string') {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.t === 'hello' && !helloSeen) {
        helloSeen = true;
        const enc = encoding.createEncoder();
        encoding.writeVarUint(enc, MSG_SYNC);
        syncProtocol.writeSyncStep1(enc, doc);
        sendBinary(encoding.toUint8Array(enc));
      }
    } catch (_e) {}
    return;
  }
  if (!helloSeen) return;
  const dec = decoding.createDecoder(new Uint8Array(ev.data));
  const type = decoding.readVarUint(dec);
  if (type === MSG_SYNC) {
    const enc = encoding.createEncoder();
    encoding.writeVarUint(enc, MSG_SYNC);
    const kind = syncProtocol.readSyncMessage(dec, enc, doc, ORIGIN);
    if (encoding.length(enc) > 1) sendBinary(encoding.toUint8Array(enc));
    if (kind === syncProtocol.messageYjsSyncStep2 && !synced) {
      synced = true;
      emit({ type: 'synced' });
    }
  } else if (type === MSG_AWARENESS) {
    decoding.readVarUint8Array(dec);
  }
};
ws.onclose = () => { emit({ type: 'closed' }); process.exit(0); };
ws.onerror = (e) => { process.stderr.write('ws error\n'); };

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', (line) => {
  if (!line.trim()) return;
  let msg;
  try { msg = JSON.parse(line); } catch (_e) { return; }
  const rid = msg.rid;
  try {
    if (msg.op === 'create_ai') {
      const ytext = textsMap.get(String(msg.path));
      if (!ytext) throw new Error('no ytext for ' + msg.path);
      const u16From = Number(msg.fromU16), u16To = Number(msg.toU16);
      const now = Date.now();
      aiMap.set(String(msg.key), {
        path: String(msg.path),
        start: Y.createRelativePositionFromTypeIndex(ytext, u16From, 0),
        end: Y.createRelativePositionFromTypeIndex(ytext, u16To, -1),
        number: 1,
        quote: ytext.toString().slice(u16From, u16To),
        comment: String(msg.comment || ''),
        preset: msg.preset || null,
        sent: false,
        author: String(msg.author || 'WebPeer'),
        login: 'web',
        createdAt: now, updatedAt: now,
      });
      emit({ type: 'ack', rid });
    } else if (msg.op === 'edit_ai') {
      const prev = aiMap.get(String(msg.key)) || {};
      aiMap.set(String(msg.key), { ...prev, comment: String(msg.comment), updatedAt: Number(msg.updatedAt) });
      emit({ type: 'ack', rid });
    } else if (msg.op === 'command') {
      aiMetaMap.set('command', {
        cid: String(msg.cid), action: String(msg.action),
        ids: Array.isArray(msg.ids) ? msg.ids.map(String) : [],
        by: String(msg.by || 'WebPeer'), ts: Date.now(),
      });
      emit({ type: 'ack', rid });
    } else if (msg.op === 'snapshot') {
      emit({ type: 'snapshot', rid, items: snapshotItems() });
    } else if (msg.op === 'quit') {
      process.exit(0);
    }
  } catch (err) {
    emit({ type: 'error', rid, message: String(err && err.message || err) });
  }
});
'''


class _WebPeer(object):
    '''模拟网页端：独立 Node Yjs 客户端直连 TeXWerk /ws?project=<pid>（走与浏览器相同的 Yjs 同步协议）。'''

    def __init__(self, texwerk_dir, ws_url, node_script):
        import queue
        import subprocess
        import threading
        self._queue = queue.Queue()
        self._closed = False
        self._script_path = os.path.join(tempfile.mkdtemp(prefix='web-peer-'), 'peer.mjs')
        with open(self._script_path, 'w', encoding='utf-8') as handle:
            handle.write(node_script)
        node_bin = shutil.which('node') or 'node'
        self._proc = subprocess.Popen(
            [node_bin, self._script_path, '--texwerk-dir', texwerk_dir, '--url', ws_url],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1)

        def _reader():
            import json as _json
            for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._queue.put(_json.loads(line))
                except ValueError:
                    continue
            self._queue.put({'type': '_eof'})

        self._thread = threading.Thread(target=_reader, daemon=True)
        self._thread.start()

    def next_msg(self, timeout_s=15):
        import queue
        end = time.monotonic() + timeout_s
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('web peer timed out waiting for message')
            try:
                msg = self._queue.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError('web peer queue timeout')
            if msg.get('type') == '_eof':
                raise RuntimeError('web peer exited unexpectedly')
            yield_not = msg
            return yield_not

    def wait_synced(self, timeout_s=20):
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            msg = self.next_msg(timeout_s=max(0.1, end - time.monotonic()))
            if msg.get('type') == 'synced':
                return True
        return False

    def do(self, payload, timeout_s=15):
        import json as _json
        import uuid as _uuid
        rid = _uuid.uuid4().hex[:10]
        body = dict(payload)
        body['rid'] = rid
        self._proc.stdin.write(_json.dumps(body) + '\n')
        self._proc.stdin.flush()
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            msg = self.next_msg(timeout_s=max(0.1, end - time.monotonic()))
            if msg.get('rid') == rid:
                if msg.get('type') == 'error':
                    raise AssertionError('web peer op failed: ' + msg.get('message', ''))
                return msg
        raise TimeoutError('web peer op ack timeout')

    def snapshot(self):
        return self.do({'op': 'snapshot'})['items']

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._proc.stdin.close()
        except Exception:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=5)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass



class TestMultiProjectDiscussIntegration(unittest.TestCase):
    '''两个真实共享项目（独立 Y.Doc + 独立 sidecar 连接 + 独立 Web Yjs 客户端）端到端隔离测试。'''

    GtkSource = None

    @classmethod
    def setUpClass(cls):
        if GTK_DISPLAY_AVAILABLE:
            import gi
            gi.require_version('GtkSource', '5')
            from gi.repository import GtkSource as _GtkSource
            cls.GtkSource = _GtkSource

    def setUp(self):
        import builtins
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda s, *a, **k: s

    def tearDown(self):
        import builtins
        if self._orig_gettext is None:
            try:
                del builtins._
            except AttributeError:
                pass
        else:
            builtins._ = self._orig_gettext

    def _make_document(self, filename, text):
        from setzer.document.document import Document

        doc = Document.__new__(Document)
        doc.filename = filename
        doc.source_buffer = self.GtkSource.Buffer()
        doc.source_buffer.set_text(text)
        doc.source_buffer.set_modified(False)
        doc.source_buffer.set_enable_undo(True)
        doc._undo_group_depth = 0
        doc._undo_timeout_id = None
        doc.source_view = self.GtkSource.View.new_with_buffer(doc.source_buffer)
        doc.view = None
        doc.controller = None
        doc.statusbar = None
        doc.save_date = None
        doc._disk_signature = None
        doc._is_shutdown = False
        doc._loading_from_disk = False
        doc._in_undo = False
        doc.line_ending = '\n'
        doc.connected_functions = {}
        return doc

    def _make_workspace(self, root_dir, doc):
        from setzer.helpers.observable import Observable

        class FakeSettings(Observable):
            def __init__(self):
                super().__init__()
                self.values = {
                    'collab_enabled': True,
                    'texwerk_user_name': 'HostUser',
                    'texwerk_directory': '',
                    'texwerk_node_path': '',
                    'texwerk_share_scope': 'local',
                }

            def get_value(self, section, key):
                return self.values.get(key)

            def set_value(self, section, key, value):
                self.values[key] = value
                self.add_change_code('settings_changed', (section, key, value))

        class FakeWorkspace(Observable):
            def __init__(self):
                super().__init__()
                self.settings = FakeSettings()
                self.open_documents = [doc]
                self.project_directories = [root_dir]
                self.active_document = doc
                self.actions = None
                self._collab_session = None

            def get_active_document(self):
                return self.active_document

            def get_root_or_active_latex_document(self, document=None):
                return self.active_document

            def get_root_or_active_typst_document(self):
                return None

            def get_collab_session(self):
                return self._collab_session

        return FakeWorkspace()

    def _start_two_projects(self, prefix):
        from gi.repository import GLib
        from setzer.ai_fix.presets import default_annotation_presets
        from setzer.collab.session import CollabSession
        from setzer.document.ai_annotations.ai_annotations import AiAnnotations

        base = tempfile.mkdtemp(prefix=prefix)
        pid1, pid2 = 'projalpha', 'projbeta'
        root1 = os.path.join(base, pid1)
        root2 = os.path.join(base, pid2)
        os.makedirs(root1)
        os.makedirs(root2)
        text1 = ('\\documentclass{article}\n\\begin{document}\n'
                 'alpha one beta\n\\end{document}\n')
        # emoji + 中文位于目标词之前，专门验证附加项目的 UTF-16 ↔ 码点双向换算
        text2 = ('\\documentclass{article}\n\\begin{document}\n'
                 '😀 第二项目 gamma delta\n\\end{document}\n')
        main1 = os.path.join(root1, 'main.tex')
        main2 = os.path.join(root2, 'main.tex')
        with open(main1, 'w', encoding='utf-8') as handle:
            handle.write(text1)
        with open(main2, 'w', encoding='utf-8') as handle:
            handle.write(text2)
        doc1 = self._make_document(main1, text1)
        doc2 = self._make_document(main2, text2)
        doc1.ai_annotations = AiAnnotations(doc1)
        doc2.ai_annotations = AiAnnotations(doc2)
        ws = self._make_workspace(root1, doc1)
        ws.open_documents = [doc1, doc2]
        ws.project_directories = [root1, root2]
        doc1.settings = ws.settings
        doc2.settings = ws.settings
        ws.get_document_by_filename = lambda fn: next(
            (d for d in ws.open_documents if d.get_filename() == fn), None)
        ws.settings.values.update({
            'texwerk_directory': os.path.realpath(fork_checkout_for_tests()),
            'texwerk_share_scope': 'local',
            'texwerk_web_compile': 'auto',
            'auto_build': False,
            'ai_fix_enabled': True,
            'ai_annotation_presets': default_annotation_presets(),
            'ai_fix_annotation_trusted_dirs': [root1, root2],
        })
        sender_calls = []

        class FakeSender(object):
            def send_annotations(self, entries, on_sent=None):
                sender_calls.append(list(entries))
                for d, ann in entries:
                    d.ai_annotations.mark_sent(ann['id'], True)
                if on_sent is not None:
                    on_sent()

        ws.get_annotation_sender = lambda: FakeSender()
        ws.get_annotation_entries = lambda: [
            (d, a) for d in ws.open_documents for a in d.ai_annotations.get_all()]

        session = CollabSession(ws, root1, project_id=pid1)
        session.start()
        ws._collab_session = session

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.02)

        def pump_until(pred, timeout_s=20):
            end = time.monotonic() + timeout_s
            while time.monotonic() < end:
                pump(0.05)
                if pred():
                    return True
            return bool(pred())

        return {
            'base': base, 'pid1': pid1, 'pid2': pid2, 'root1': root1, 'root2': root2,
            'text1': text1, 'text2': text2, 'doc1': doc1, 'doc2': doc2, 'ws': ws,
            'session': session, 'sender_calls': sender_calls,
            'pump': pump, 'pump_until': pump_until,
            'texwerk_dir': os.path.realpath(fork_checkout_for_tests()),
            'ws_base': session.base_url.replace('http://', 'ws://', 1) if session.base_url else None,
            'peers': [],
        }

    def _connect_web_peer(self, env, pid):
        from urllib.parse import quote
        ws_url = (env['session'].base_url.replace('http://', 'ws://', 1)
                  + '/ws?project=' + quote(pid, safe='') + '&name=' + quote('WebPeer-' + pid, safe=''))
        peer = _WebPeer(env['texwerk_dir'], ws_url, _WEB_PEER_NODE_SCRIPT)
        env['peers'].append(peer)
        self.assertTrue(peer.wait_synced(20), f'web peer failed to sync with project {pid}')
        return peer

    def _wait_both_active(self, env):
        session = env['session']
        pid2 = env['pid2']
        self.assertTrue(env['pump_until'](
            lambda: session.state in ('active', 'error'), 25),
            f'session did not reach active: {session.state} {session.state_detail}')
        self.assertEqual(session.state, 'active', session.state_detail)
        ch = session._extra_channels.get(pid2)
        self.assertIsNotNone(ch, f'extra channels={list(session._extra_channels)}')
        self.assertTrue(env['pump_until'](lambda: ch.synced and not ch.dead, 20),
                        f'extra channel not synced: state={ch.synced} dead={ch.dead}')
        self.assertTrue(env['pump_until'](
            lambda: (
                session.get_binding_for_document(env['doc1']) is not None
                and session.get_binding_for_document(env['doc1']).attached
                and session.get_binding_for_document(env['doc2']) is not None
                and session.get_binding_for_document(env['doc2']).attached), 20))
        return ch

    def _cleanup_env(self, env):
        for peer in env.get('peers') or []:
            peer.close()
        session = env.get('session')
        if session is not None:
            session.stop(block=True)
        shutil.rmtree(env['base'], ignore_errors=True)

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_multiproject_comments_chat_anchor_highlights_and_presets(self):
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        from setzer.collab import offsets
        from setzer.collab.server import api_request

        env = self._start_two_projects('tw-fork-mp-discuss-')
        session = env['session']
        ws = env['ws']
        pid1, pid2 = env['pid1'], env['pid2']
        text2 = env['text2']

        def comments(pid):
            return (api_request(session.base_url, pid, 'GET', '/api/comments') or {}).get('threads') or []

        def chat(pid):
            return (api_request(session.base_url, pid, 'GET', '/api/chat') or {}).get('messages') or []

        try:
            ch = self._wait_both_active(env)
            self.assertEqual(os.path.realpath(ch.root_dir), os.path.realpath(env['root2']))
            self.assertIsNone(session.get_binding_for_document(env['doc1']).channel)
            self.assertIs(session.get_binding_for_document(env['doc2']).channel, ch)
            self.assertFalse(any(b.channel is ch for b in session.bindings.values()))
            self.assertIn('main.tex', ch.bindings)

            # --- 1. Web 在 P2 对 emoji/CJK 后的 gamma 发评论 -> 聚合带 P2 归属且偏移准确 ---
            cp_gamma = text2.index('gamma')
            u16_gamma = offsets.cp_to_utf16(text2, cp_gamma)
            created = api_request(session.base_url, pid2, 'POST', '/api/comments',
                                  user_name='WebP2', body={
                                      'op': 'create',
                                      'path': 'main.tex',
                                      'from': u16_gamma, 'to': u16_gamma + 5,
                                      'text': 'P2 comment on gamma',
                                  })
            self.assertTrue(created.get('id'))
            self.assertTrue(env['pump_until'](
                lambda: any(t.get('_project_id') == pid2 and t.get('from') == cp_gamma
                            for t in session.comment_threads), 15),
                f'threads={session.comment_threads}')
            self.assertEqual(comments(pid1), [])

            # --- 2. P2 活动文档选区 anchor 带 pid2，create_comment 只落 P2（UTF-16 回算） ---
            cp_delta = text2.index('delta')
            buf2 = env['doc2'].source_buffer
            buf2.select_range(buf2.get_iter_at_offset(cp_delta),
                              buf2.get_iter_at_offset(cp_delta + 5))
            ws.active_document = env['doc2']
            anchor = session.get_active_selection_anchor()
            self.assertIsNotNone(anchor)
            rel, a, b, line_1, quote, sel_doc, sel_pid = anchor
            self.assertEqual((rel, quote, sel_pid), ('main.tex', 'delta', pid2))
            self.assertIs(sel_doc, env['doc2'])
            self.assertEqual((a, b, line_1), (cp_delta, cp_delta + 5, 3))
            self.assertTrue(session.create_comment(
                rel, a, b, 'Desktop comment on delta', line=line_1, project_id=pid2))

            def p2_has_delta_on_server():
                return any('Desktop comment on delta' in [m.get('text') for m in (t.get('messages') or [])]
                           and t.get('from') == offsets.cp_to_utf16(text2, cp_delta)
                           for t in comments(pid2))

            self.assertTrue(env['pump_until'](p2_has_delta_on_server, 15))
            self.assertEqual(comments(pid1), [])

            # --- 3. P1 同名 main.tex 也加评论 -> 两项目并存、范围高亮各归各 buffer ---
            cp_beta1 = env['text1'].index('beta')
            buf1 = env['doc1'].source_buffer
            ws.active_document = env['doc1']
            buf1.select_range(buf1.get_iter_at_offset(cp_beta1),
                              buf1.get_iter_at_offset(cp_beta1 + 4))
            rel1, a1, b1, l1, q1, d1, sp1 = session.get_active_selection_anchor()
            self.assertEqual((rel1, q1, sp1), ('main.tex', 'beta', pid1))
            self.assertIs(d1, env['doc1'])
            self.assertTrue(session.create_comment(
                rel1, a1, b1, 'P1 comment on beta', line=l1, project_id=sp1))

            def p1_has_beta_on_server():
                return any('P1 comment on beta' in [m.get('text') for m in (t.get('messages') or [])]
                           for t in comments(pid1))

            self.assertTrue(env['pump_until'](p1_has_beta_on_server, 15))
            self.assertEqual(len(comments(pid2)), 2)
            self.assertTrue(env['pump_until'](
                lambda: len(session.comment_threads) == 3 and session.open_comment_count == 3, 15))
            self.assertTrue(env['pump_until'](
                lambda: (
                    session._highlight_buffers.get(id(buf2)) is not None
                    and len(session._highlight_buffers[id(buf2)][2]) == 2
                    and session._highlight_buffers.get(id(buf1)) is not None
                    and len(session._highlight_buffers[id(buf1)][2]) == 1), 15),
                f'highlights={[(e[0] is buf1, len(e[2])) for e in session._highlight_buffers.values()]}')

            # --- 4. 回复 / 解决 P2 线程只影响 P2，P1 计数不受影响 ---
            p2_gamma_tid = next(t['id'] for t in comments(pid2)
                                if t.get('from') == u16_gamma)
            self.assertTrue(session.reply_comment(p2_gamma_tid, 'Reply to P2', project_id=pid2))
            self.assertTrue(env['pump_until'](
                lambda: any(t['id'] == p2_gamma_tid and len(t.get('messages') or []) >= 2
                            for t in comments(pid2)), 15))
            self.assertTrue(session.set_comment_resolved(p2_gamma_tid, True, project_id=pid2))
            self.assertTrue(env['pump_until'](
                lambda: session.open_comment_count == 2, 15))
            p1_server_threads = comments(pid1)
            self.assertEqual(len(p1_server_threads), 1)
            self.assertFalse(bool(p1_server_threads[0].get('resolved')))

            # --- 5. Chat：分项目未读、按项目已读、发送与撤回只落目标项目 ---
            api_request(session.base_url, pid2, 'POST', '/api/chat',
                        user_name='WebP2', body={'text': 'hello from P2 web'})
            self.assertTrue(env['pump_until'](
                lambda: any(m.get('text') == 'hello from P2 web' and m.get('_project_id') == pid2
                            for m in session.chat_messages), 15))
            self.assertEqual(session.unread_chat_count, 1)
            api_request(session.base_url, pid1, 'POST', '/api/chat',
                        user_name='WebP1', body={'text': 'hello from P1 web'})
            self.assertTrue(env['pump_until'](
                lambda: any(m.get('text') == 'hello from P1 web' and m.get('_project_id') == pid1
                            for m in session.chat_messages), 15))
            self.assertEqual(session.unread_chat_count, 2)

            session.mark_chat_read(project_id=pid2)
            self.assertEqual(session.unread_chat_count, 1)
            self.assertTrue(session.send_chat_message('Desktop chat to P2', project_id=pid2))
            self.assertTrue(env['pump_until'](
                lambda: any(m.get('text') == 'Desktop chat to P2' for m in chat(pid2)), 15))
            self.assertFalse(any(m.get('text') == 'Desktop chat to P2' for m in chat(pid1)))
            p2_msg_id = next(m['id'] for m in chat(pid2) if m.get('text') == 'Desktop chat to P2')
            self.assertTrue(session.recall_chat_message(p2_msg_id, project_id=pid2))
            self.assertTrue(env['pump_until'](
                lambda: all(m.get('text') != 'Desktop chat to P2' for m in chat(pid2)), 15))

            # --- 6. Prompt 预设按项目隔离 ---
            self.assertTrue(session.create_prompt_preset('P2 模板', 'Revise {{comments}}', project_id=pid2))
            self.assertTrue(env['pump_until'](
                lambda: any(p.get('name') == 'P2 模板' and p.get('_project_id') == pid2
                            for p in session.comment_prompt_presets), 15))
            self.assertFalse(any(
                p.get('name') == 'P2 模板'
                for p in session.comment_prompt_presets if (p.get('_project_id') or pid1) == pid1))
        finally:
            self._cleanup_env(env)
            self.assertFalse(getattr(env['doc1'], '_collab_managed', False))
            self.assertFalse(getattr(env['doc2'], '_collab_managed', False))

    @unittest.skipUnless(GTK_DISPLAY_AVAILABLE, 'GTK display not available')
    def test_multiproject_ai_annotations_web_sync_and_extra_bridge_crash(self):
        ready, reason = fork_runtime_ready()
        if not ready:
            self.skipTest(reason)
        from setzer.collab import offsets
        from setzer.collab.server import api_request

        env = self._start_two_projects('tw-fork-mp-ai-')
        session = env['session']
        doc1, doc2 = env['doc1'], env['doc2']
        pid1, pid2 = env['pid1'], env['pid2']
        text1, text2 = env['text1'], env['text2']
        sender_calls = env['sender_calls']

        try:
            ch = self._wait_both_active(env)
            self.assertTrue(env['pump_until'](
                lambda: getattr(ch, 'ai_sync', None) is not None and ch.ai_sync._active, 15))
            self.assertIsNotNone(session._ai_sync)
            self.assertTrue(env['pump_until'](lambda: session._ai_sync._active, 15))

            peer1 = self._connect_web_peer(env, pid1)
            peer2 = self._connect_web_peer(env, pid2)

            # --- 1. 本机 P2 批注只发布到 P2 的 Y.Map，本机 P1 批注只发布到 P1 ---
            cp_gamma = text2.index('gamma')
            ann_p2 = doc2.ai_annotations.add_at_range(
                cp_gamma, cp_gamma + 5, comment='Local P2 gamma AI note', preset='improve-writing')
            self.assertIsNotNone(ann_p2)
            self.assertTrue(env['pump_until'](
                lambda: any(i['comment'] == 'Local P2 gamma AI note' for i in peer2.snapshot()), 15))
            p2_snap = {i['id']: i for i in peer2.snapshot()}
            self.assertEqual(p2_snap[ann_p2['collab_key']]['from'], cp_gamma)
            self.assertEqual(p2_snap[ann_p2['collab_key']]['to'], cp_gamma + 5)
            self.assertNotIn(ann_p2.get('collab_key'),
                             {i['id'] for i in peer1.snapshot()})

            cp_alpha = text1.index('alpha')
            ann_p1 = doc1.ai_annotations.add_at_range(
                cp_alpha, cp_alpha + 5, comment='Local P1 alpha AI note', preset=None)
            self.assertIsNotNone(ann_p1)
            self.assertTrue(env['pump_until'](
                lambda: any(i['comment'] == 'Local P1 alpha AI note' for i in peer1.snapshot()), 15))
            self.assertNotIn(ann_p1['collab_key'], {i['id'] for i in peer2.snapshot()})

            # --- 2. Web 在 P2 对 emoji 后的 CJK「第二」建批注 -> 只进 doc2 模型，码点区间精确 ---
            u16_cjk = offsets.cp_to_utf16(text2, text2.index('第二'))
            peer2.do({
                'op': 'create_ai', 'key': 'web-p2-cjk-1', 'path': 'main.tex',
                'fromU16': u16_cjk, 'toU16': u16_cjk + 2,
                'comment': 'Web P2 CJK AI note', 'author': 'WebP2',
            })
            self.assertTrue(env['pump_until'](
                lambda: any(a.get('collab_key') == 'web-p2-cjk-1' for a in doc2.ai_annotations.get_all()), 15))
            imported = next(a for a in doc2.ai_annotations.get_all()
                            if a.get('collab_key') == 'web-p2-cjk-1')
            self.assertEqual(imported.get('comment'), 'Web P2 CJK AI note')
            model2 = doc2.ai_annotations
            iters = model2.get_iters(imported)
            self.assertEqual([iters[0].get_offset(), iters[1].get_offset()],
                             [text2.index('第二'), text2.index('第二') + 2])
            self.assertEqual(len(doc1.ai_annotations.get_all()), 1)
            self.assertFalse(any(a.get('collab_key') == 'web-p2-cjk-1'
                                for a in doc1.ai_annotations.get_all()))

            # --- 3. Web 在 P2 点 Send All -> 只派发 doc2 的批注，P1 保持未发送，并回写 Y.Map ---
            peer2.do({'op': 'command', 'cid': 'cid-p2-sendall-0001', 'action': 'send_all'})
            self.assertTrue(env['pump_until'](
                lambda: len(sender_calls) >= 1 and bool(ann_p2.get('sent')), 15),
                f'sender_calls={sender_calls}')
            dispatched_docs = [d for call in sender_calls for d, _a in call]
            self.assertTrue(dispatched_docs)
            self.assertTrue(all(d is doc2 for d in dispatched_docs),
                            f'cross-project AI dispatch: {dispatched_docs}')
            self.assertTrue(env['pump_until'](
                lambda: all(i['sent'] for i in peer2.snapshot() if i['path'] == 'main.tex'), 15),
                f'p2 snapshot after send_all={peer2.snapshot()}')
            self.assertFalse(ann_p1.get('sent'))
            p1_items = {i['id']: i for i in peer1.snapshot()}
            self.assertIn(ann_p1['collab_key'], p1_items)
            self.assertFalse(p1_items[ann_p1['collab_key']]['sent'])

            # --- 4. Web 改 P1 批注 -> 只更新本机 doc1 模型（LWW 时间戳更新） ---
            peer1.do({
                'op': 'edit_ai', 'key': ann_p1['collab_key'],
                'comment': 'Web edited P1 alpha',
                'updatedAt': int(time.time() * 1000) + 60000,
            })
            self.assertTrue(env['pump_until'](
                lambda: ann_p1.get('comment') == 'Web edited P1 alpha', 15))
            self.assertTrue(all(a.get('comment') != 'Web edited P1 alpha'
                                for a in doc2.ai_annotations.get_all()))

            # --- 5. 两项目各加一条评论，然后模拟 P2 sidecar 进程崩溃：
            #        会话保持 active，P1 评论/AI 同步/绑定不受影响，P2 桶与绑定被清理 ---
            for pid, path_off, body_text in (
                    (pid1, cp_alpha, 'Surviving P1 comment'),
                    (pid2, text2.index('第二'), 'Doomed P2 comment')):
                api_request(session.base_url, pid, 'POST', '/api/comments',
                            user_name='Web', body={
                                'op': 'create',
                                'path': 'main.tex',
                                'from': offsets.cp_to_utf16(env['text1'] if pid == pid1 else text2, path_off),
                                'to': offsets.cp_to_utf16(env['text1'] if pid == pid1 else text2, path_off + 2),
                                'text': body_text,
                            })
            self.assertTrue(env['pump_until'](
                lambda: ({t.get('_project_id') for t in session.comment_threads} == {pid1, pid2}), 15))

            proc2 = ch.bridge.process
            self.assertIsNotNone(proc2)
            proc2.kill()
            self.assertTrue(env['pump_until'](lambda: ch.dead is True and ch.bridge is None, 15))
            self.assertEqual(session.state, 'active')
            self.assertIsNone(ch.ai_sync)
            self.assertFalse(any(t.get('_project_id') == pid2 for t in session.comment_threads))
            self.assertTrue(any(t.get('_project_id') == pid1 for t in session.comment_threads))
            self.assertIsNone(session.get_binding_for_document(doc2))
            self.assertFalse(doc2._collab_managed)
            self.assertIsNotNone(session.get_binding_for_document(doc1))
            self.assertTrue(doc1._collab_managed)
            self.assertTrue(session._ai_sync._active)
        finally:
            self._cleanup_env(env)


if __name__ == '__main__':
    unittest.main()
