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


if __name__ == '__main__':
    unittest.main()
