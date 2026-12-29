#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Flatpak 沙盒的宿主命令组装（纯逻辑，无 gi）。

`setzer/helpers/sandbox.py` 的判据只有一条：`argv[0]` 在沙盒文件系统里存不
存在。存在＝沙盒内工具（texlive 扩展的 latexmk、随包捆绑的 git），原样执
行；不存在＝宿主路径，前面加 `flatpak-spawn --host`。

这条规则是「Flatpak 版和 deb 版行为一致」的地基：判错的后果分别是——
该转出去的没转（宿主 typst 起不来，功能静默消失）和不该转的转了（沙盒内
的 latexmk 被送到宿主，编译直接失败）。所以两个方向都要钉住。
'''

import os
import shutil
import tempfile
import unittest
from unittest import mock

from setzer.helpers import sandbox


class SpawnArgvTest(unittest.TestCase):

    def setUp(self):
        sandbox.reset_cache()

    def tearDown(self):
        sandbox.reset_cache()

    def test_non_flatpak_returns_argv_unchanged(self):
        argv = ['/usr/bin/typst', 'compile', 'main.typ']
        self.assertEqual(sandbox.spawn_argv(argv, flatpak=False), argv)

    def test_host_path_gets_wrapped(self):
        with mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'):
            argv = sandbox.spawn_argv(['/usr/bin/typst', 'compile'], flatpak=True)
        self.assertEqual(argv, ['/usr/bin/flatpak-spawn', '--host',
                                '/usr/bin/typst', 'compile'])

    def test_sandbox_path_is_not_wrapped(self):
        # /app/bin/typst 是随包捆绑的那种：沙盒里能直接执行，绕一层反而错。
        with mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'):
            argv = sandbox.spawn_argv(
                [__file__, 'compile'], flatpak=True)
        self.assertEqual(argv, [__file__, 'compile'])

    def test_bare_command_is_left_to_sandbox_path(self):
        # 裸命令名交给沙盒 PATH：找不到就让 Popen 抛 FileNotFoundError，
        # 由调用方按「工具缺失」处理，不在这一层替用户猜宿主路径。
        with mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'):
            argv = sandbox.spawn_argv(['typst', 'compile'], flatpak=True)
        self.assertEqual(argv, ['typst', 'compile'])

    def test_wrapping_degrades_without_flatpak_spawn(self):
        with mock.patch.object(sandbox, 'flatpak_spawn', return_value=None):
            argv = sandbox.spawn_argv(['/usr/bin/typst'], flatpak=True)
        self.assertEqual(argv, ['/usr/bin/typst'])

    def test_empty_argv_is_untouched(self):
        self.assertEqual(sandbox.spawn_argv([], flatpak=True), [])


class WhichOnHostTest(unittest.TestCase):
    '''宿主 which：Flatpak 下必须走登录 shell。

    沙盒的 PATH 被 `--env=PATH=/app/bin:...` 写死，原样带给宿主后 /app 前缀
    在宿主上不存在；phitex / typst 常装在 ~/.local/bin 或 /usr/local/bin，
    直接 `which` 会漏，用户看到的是「装了却显示未安装」。
    '''

    def setUp(self):
        sandbox.reset_cache()

    def tearDown(self):
        sandbox.reset_cache()

    def test_non_flatpak_uses_shutil_which(self):
        with mock.patch.object(sandbox, 'is_flatpak', return_value=False), \
             mock.patch.object(sandbox.shutil, 'which',
                               return_value='/usr/bin/typst') as which:
            self.assertEqual(sandbox.which_on_host('typst'), '/usr/bin/typst')
        which.assert_called_once_with('typst')

    def test_flatpak_asks_host_login_shell(self):
        done = mock.Mock(returncode=0, stdout='/home/u/.local/bin/phitex\n')
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'), \
             mock.patch.object(sandbox.subprocess, 'run',
                               return_value=done) as run:
            self.assertEqual(sandbox.which_on_host('phitex'),
                             '/home/u/.local/bin/phitex')
        self.assertEqual(run.call_args_list[0][0][0],
                         ['/usr/bin/flatpak-spawn', '--host',
                          'sh', '-lc', 'command -v phitex'])

    def test_falls_back_to_which_when_login_shell_fails(self):
        failures = iter([mock.Mock(returncode=1, stdout=''),
                         mock.Mock(returncode=0, stdout='/usr/bin/phitex\n')])
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'), \
             mock.patch.object(sandbox.subprocess, 'run',
                               side_effect=lambda *a, **k: next(failures)) as run:
            self.assertEqual(sandbox.which_on_host('phitex'), '/usr/bin/phitex')
        self.assertEqual(run.call_args_list[1][0][0],
                         ['/usr/bin/flatpak-spawn', '--host', 'which', 'phitex'])

    def test_profile_noise_does_not_hide_the_path(self):
        done = mock.Mock(returncode=0,
                         stdout='Welcome to your shell\n/opt/texlive/bin/phitex\n')
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'), \
             mock.patch.object(sandbox.subprocess, 'run', return_value=done):
            self.assertEqual(sandbox.which_on_host('phitex'),
                             '/opt/texlive/bin/phitex')


class HostCommandTest(unittest.TestCase):

    def setUp(self):
        sandbox.reset_cache()

    def tearDown(self):
        sandbox.reset_cache()

    def test_non_flatpak_is_identical_to_bare_command(self):
        # 非 Flatpak 必须与改动前的 `[name] + args` 逐字一致：deb / Windows /
        # macOS, 行为一个字都不能变。
        self.assertEqual(
            sandbox.host_command('git', ['status', '--porcelain']),
            ['git', 'status', '--porcelain'])

    def test_flatpak_uses_host_lookup_result(self):
        # 宿主路径必须用本机不存在的位置：/usr/bin/git 在装了 git 的机器上
        # 是真实存在的，会被 spawn_argv 当成「沙盒内可见」而不包裹。
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox, 'which_on_host',
                               return_value='/opt/host-only/bin/git'), \
             mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'):
            argv = sandbox.host_command('git', ['status'])
        self.assertEqual(argv, ['/usr/bin/flatpak-spawn', '--host',
                                '/opt/host-only/bin/git', 'status'])

    def test_flatpak_falls_back_to_bare_name_when_not_found(self):
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox, 'which_on_host', return_value=None), \
             mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'):
            argv = sandbox.host_command('git', ['status'])
        # 宿主也没有：保持裸命令名，让调用方拿到 FileNotFoundError。
        self.assertEqual(argv, ['git', 'status'])


class HostCommandEnvTest(unittest.TestCase):
    '''flatpak-spawn --host drops the environment, so it must be spelled out.'''

    def command(self, flatpak, spawn='/usr/bin/flatpak-spawn'):
        with mock.patch.object(sandbox, 'is_flatpak', return_value=flatpak), \
                mock.patch.object(sandbox, 'flatpak_spawn', return_value=spawn), \
                mock.patch.object(sandbox, 'which_on_host',
                                  return_value='/nonexistent/git'):
            return sandbox.host_command('git', ['add'], env={'GIT_INDEX_FILE': '/c/index'})

    def test_variables_are_passed_to_the_host(self):
        self.assertEqual(self.command(True), [
            '/usr/bin/flatpak-spawn', '--host', '--env=GIT_INDEX_FILE=/c/index',
            '/nonexistent/git', 'add'])

    def test_other_commands_are_unchanged(self):
        self.assertEqual(self.command(False), ['git', 'add'])
        self.assertEqual(self.command(True, spawn=None), ['/nonexistent/git', 'add'])

    def test_sandbox_local_command_gets_env_from_popen_only(self):
        # 沙盒内直接执行的命令不经过 flatpak-spawn，env 由 Popen 传入即可。
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
                mock.patch.object(sandbox, 'which_on_host',
                                  return_value='/usr/bin/git'), \
                mock.patch('os.path.exists', return_value=True):
            argv = sandbox.host_command('git', ['add'],
                                        env={'GIT_INDEX_FILE': '/c/index'})
        self.assertEqual(argv, ['/usr/bin/git', 'add'])


class HostFallbackArgvTest(unittest.TestCase):
    '''构建命令用的「沙盒优先、宿主兜底」。

    同一条命令名可能两边都有：latexmk 在 texlive 扩展里，tectonic 只在宿主。
    沙盒里有就必须用沙盒那份，否则装了两套 TeX 的用户会莫名跑到宿主那套。
    '''

    def setUp(self):
        sandbox.reset_cache()

    def tearDown(self):
        sandbox.reset_cache()

    def test_non_flatpak_returns_argv_unchanged(self):
        argv = ['latexmk', '-pdf', 'main.tex']
        self.assertEqual(sandbox.host_fallback_argv(argv), argv)

    def test_sandbox_binary_wins(self):
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox.shutil, 'which',
                               return_value='/app/texlive/bin/latexmk'), \
             mock.patch.object(sandbox, 'which_on_host',
                               return_value='/usr/bin/latexmk'):
            argv = sandbox.host_fallback_argv(['latexmk', '-pdf'])
        self.assertEqual(argv, ['latexmk', '-pdf'])

    def test_missing_in_sandbox_goes_to_host(self):
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox.shutil, 'which', return_value=None), \
             mock.patch.object(sandbox, 'which_on_host',
                               return_value='/usr/bin/tectonic'), \
             mock.patch.object(sandbox, 'flatpak_spawn',
                               return_value='/usr/bin/flatpak-spawn'):
            argv = sandbox.host_fallback_argv(['tectonic', '--keep-logs', 'main.tex'])
        self.assertEqual(argv, ['/usr/bin/flatpak-spawn', '--host',
                                '/usr/bin/tectonic', '--keep-logs', 'main.tex'])

    def test_missing_on_both_sides_stays_bare(self):
        with mock.patch.object(sandbox, 'is_flatpak', return_value=True), \
             mock.patch.object(sandbox.shutil, 'which', return_value=None), \
             mock.patch.object(sandbox, 'which_on_host', return_value=None):
            argv = sandbox.host_fallback_argv(['tectonic', 'main.tex'])
        # 两边都没有：保持裸命令名，让 Popen 抛 FileNotFoundError，
        # 由构建系统按「引擎缺失」提示用户。
        self.assertEqual(argv, ['tectonic', 'main.tex'])


class TexlivePerlEnvTest(unittest.TestCase):
    '''texlive 扩展里 perl 的运行时路径补齐（issue #8 的根因）。'''

    def _texlive_tree(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        core = os.path.join(root, 'lib', 'perl5', '5.42.0',
                            'x86_64-linux', 'CORE')
        os.makedirs(core)
        os.makedirs(os.path.join(root, 'lib', 'perl5', 'site_perl',
                                 '5.42.0', 'x86_64-linux'))
        return root

    def test_discovers_perl_dirs_without_hardcoding_version(self):
        root = self._texlive_tree()
        env = sandbox.apply_texlive_perl_env({}, root=root)
        libs = env['LD_LIBRARY_PATH'].split(os.pathsep)
        incs = env['PERL5LIB'].split(os.pathsep)

        self.assertIn(os.path.join(root, 'lib'), libs)
        self.assertIn(os.path.join(root, 'lib', 'perl5', '5.42.0',
                                   'x86_64-linux', 'CORE'), libs)
        self.assertIn(os.path.join(root, 'lib', 'perl5', '5.42.0'), incs)
        self.assertIn(os.path.join(root, 'lib', 'perl5', '5.42.0',
                                   'x86_64-linux'), incs)
        self.assertIn(os.path.join(root, 'lib', 'perl5', 'site_perl',
                                   '5.42.0'), incs)
        self.assertIn(os.path.join(root, 'lib', 'perl5', 'site_perl',
                                   '5.42.0', 'x86_64-linux'), incs)

    def test_missing_extension_is_noop(self):
        env = {'LD_LIBRARY_PATH': '/existing'}
        result = sandbox.apply_texlive_perl_env(
            env, root='/nonexistent/texlive')
        self.assertEqual(result, {'LD_LIBRARY_PATH': '/existing'})
        self.assertNotIn('PERL5LIB', result)

    def test_existing_values_are_kept_and_deduplicated(self):
        root = self._texlive_tree()
        core = os.path.join(root, 'lib', 'perl5', '5.42.0',
                            'x86_64-linux', 'CORE')
        env = {'LD_LIBRARY_PATH': os.pathsep.join([core, '/existing']),
               'PERL5LIB': '/existing/perl'}
        sandbox.apply_texlive_perl_env(env, root=root)
        libs = env['LD_LIBRARY_PATH'].split(os.pathsep)
        self.assertEqual(libs.count(core), 1)
        self.assertIn('/existing', libs)
        self.assertIn('/existing/perl', env['PERL5LIB'].split(os.pathsep))


if __name__ == '__main__':
    unittest.main()
