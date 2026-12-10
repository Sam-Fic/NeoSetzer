#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
'''Windows 便携包启动器与图标守卫（无界面源码测试）。

便携包以前只有 `setzer.bat`：双击必然留下一个 cmd 控制台窗口，资源管理器
也只能给 `.bat` 显示 shell 的脚本图标。现在打包时额外编译一个原生
`setzer.exe`（GUI 子系统、无控制台、图标由 windres 嵌入），它定位同目录的
`pythonw.exe` 与 `setzer` 脚本，用 `CreateProcessW` 启动后立即退出。

本文件锁住：

1. 启动器源码存在，并仍然走 `pythonw.exe` + `setzer` 脚本这条路径；
2. 工作流安装 gcc、用 windres 嵌入 `.ico`、产出 `bin/setzer.exe` 并做存在性
   与 ZIP 内容校验；
3. `.ico` 与 hicolor PNG 一样覆盖 16–256 七档；nightly 用 Devel 版；
4. `.bat` 仍然打进包里，作为需要控制台/traceback 时的调试入口。
'''

from pathlib import Path
import struct
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / '.github/workflows/build-windows.yml'
LAUNCHER = ROOT / 'tools/windows/setzer-launcher.c'
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def read(relative_path):
    return (ROOT / relative_path).read_text(encoding='utf-8')


def read_ico_frames(path):
    '''按 ICONDIR 结构读出 (宽, 高, 数据) 列表。宽高字节 0 表示 256。'''
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from('<HHH', data, 0)
    if (reserved, kind) != (0, 1):
        raise AssertionError('{} 不是 ICO 文件'.format(path))
    frames = []
    for index in range(count):
        (width, height, _colors, _reserved, _planes, _bits,
         size, offset) = struct.unpack_from('<BBBBHHII', data, 6 + 16 * index)
        if offset + size > len(data):
            raise AssertionError('{} 第 {} 帧越界'.format(path, index))
        frames.append((width or 256, height or 256, data[offset:offset + size]))
    return frames


class TestWindowsLauncher(unittest.TestCase):

    def test_launcher_source_exists_and_forwards_to_pythonw(self):
        body = LAUNCHER.read_text(encoding='utf-8')
        self.assertIn('pythonw.exe', body)
        self.assertIn('L"setzer"', body)
        self.assertIn('CommandLineToArgvW', body)
        self.assertIn('CreateProcessW', body)
        self.assertIn('MessageBoxW', body)
        # pythonw 缺失时才退回 python.exe：有控制台也好过完全起不来。
        self.assertIn('L"python.exe"', body)

    def test_workflow_builds_gui_subsystem_exe_with_embedded_icon(self):
        body = read('.github/workflows/build-windows.yml')
        self.assertIn('mingw-w64-ucrt-x86_64-gcc', body)
        self.assertIn('tools/windows/setzer-launcher.c', body)
        self.assertIn('windres launcher.rc -O coff -o launcher.o', body)
        self.assertIn('-Wl,--subsystem,windows', body)
        self.assertIn('bin/setzer.exe', body)
        self.assertIn("grep -q 'ucrt64/bin/setzer.exe'", body)
        # .bat 必须保留，否则没有带控制台的调试入口。
        self.assertIn("grep -q 'ucrt64/bin/setzer.bat'", body)

    def test_nightly_launcher_uses_devel_icon(self):
        body = read('.github/workflows/build-windows.yml')
        self.assertIn('NIGHTLY_BUILD', body)
        self.assertIn('io.github.sam_fic.NeoSetzer.Devel.ico', body)
        self.assertIn('io.github.sam_fic.NeoSetzer.ico', body)


class TestWindowsIcons(unittest.TestCase):

    def _check(self, relative_path):
        path = ROOT / relative_path
        self.assertTrue(path.is_file(), str(path))
        frames = read_ico_frames(path)
        self.assertEqual(
            sorted(width for width, _height, _data in frames),
            list(ICON_SIZES),
            '{} 的尺寸档位必须与 hicolor PNG 一致'.format(relative_path))
        for width, height, data in frames:
            self.assertEqual(width, height)
            if width == 256:
                self.assertTrue(
                    data.startswith(b'\x89PNG\r\n\x1a\n'),
                    '256px 帧须为 PNG（ICO 大图标惯例）')
            else:
                # 小尺寸存 32 位 DIB：首 4 字节是 BITMAPINFOHEADER 大小。
                self.assertEqual(
                    struct.unpack_from('<I', data, 0)[0], 40,
                    '{}px 帧不是预期的 DIB 结构'.format(width))

    def test_release_icon(self):
        self._check('data/io.github.sam_fic.NeoSetzer.ico')

    def test_nightly_icon(self):
        self._check('data/io.github.sam_fic.NeoSetzer.Devel.ico')


if __name__ == '__main__':
    unittest.main()
