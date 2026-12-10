#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
'''检查 macOS 应用包里 GI typelib 指向的共享库是否真的被打进了 bundle。

GObject Introspection 的 typelib 只是一份元数据，其中以 `shared-library`
字符串记录运行期要 dlopen 的库名。PyInstaller 只顺着 Mach-O 的链接关系收集
dylib，看不到这条字符串引用，于是「typelib 在、库不在」的包能构建成功，直到
第一次调用该命名空间的函数才抛 GLib.GError（issue #17：GtkSource-5 缺
libgtksourceview-5.0.dylib，应用启动约 2 秒后退出）。

只校验应用真的会 require 的命名空间（扫描 `setzer/` 下的 gi.require_version）：
Homebrew girepository 目录里顺带拷进来的无关 typelib 不会误报，应用不 require
的命名空间即使缺库也不会被加载。除 issue #17 的 GtkSource-5 外，同一道检查也
覆盖 Poppler：它在打开 PDF 预览时才加载，缺库同样以 GLib.GError 失败。

用法（在仓库根目录）：
    python3 tools/macos/verify_bundle_typelibs.py dist-pyinstaller/NeoSetzer.app
'''

import os
from pathlib import Path
import re
import sys


MAGIC = b'GOBJ\nMETADATA\r\n\x1a'
# typelib 头部字符串表里唯一形如共享库文件名的条目（多个库用逗号分隔）。
# 依赖项写的是命名空间（如 "Gtk-4.0"），文档字符串在文件末尾的字符串区，
# 都不会落在这个窗口里。
HEADER_WINDOW = 2048
LIBRARY_TOKEN = re.compile(rb'^[A-Za-z0-9_+@./-]+\.(?:dylib|so(?:\.\d+)*)$')
REQUIRE_VERSION = re.compile(
    r"gi\.require_version\(\s*'([A-Za-z0-9_.+]+)'\s*,\s*'([0-9.]+)'\s*\)")


def shared_libraries(typelib):
    '''返回 typelib 声明的共享库文件名；解析不出时返回空列表。'''
    header = typelib.read_bytes()[:HEADER_WINDOW]
    if not header.startswith(MAGIC):
        raise ValueError('不是 GI typelib: {}'.format(typelib))
    for token in header[len(MAGIC):].split(b'\x00'):
        names = token.split(b',')
        if names and all(LIBRARY_TOKEN.match(name) for name in names):
            return [name.decode('ascii') for name in names]
    return []


def required_namespaces(root):
    '''应用源码 require 的 (命名空间, 版本) 集合。'''
    sources = [root / 'setzer.in'] + sorted((root / 'setzer').rglob('*.py'))
    namespaces = set()
    for source in sources:
        if not source.is_file():
            continue
        text = source.read_text(encoding='utf-8', errors='replace')
        for match in REQUIRE_VERSION.finditer(text):
            namespaces.add((match.group(1), match.group(2)))
    return namespaces


def verify(app, root):
    typelib_dir = app / 'Contents' / 'Resources' / 'lib' / 'girepository-1.0'
    frameworks = app / 'Contents' / 'Frameworks'
    if not typelib_dir.is_dir():
        raise SystemExit('找不到 typelib 目录: {}'.format(typelib_dir))
    if not frameworks.is_dir():
        raise SystemExit('找不到 Frameworks 目录: {}'.format(frameworks))

    missing = []
    checked = 0
    typelibs = 0
    for namespace, version in sorted(required_namespaces(root)):
        label = '{}-{}'.format(namespace, version)
        typelib = typelib_dir / (label + '.typelib')
        if not typelib.is_file():
            # 跨平台代码（Vte、GdkX11 等）在 macOS 上没有对应 typelib。
            print('not bundled, skipped: ' + label)
            continue
        typelibs += 1
        for library in shared_libraries(typelib):
            if (frameworks / os.path.basename(library)).is_file():
                checked += 1
            else:
                missing.append('{} -> {}'.format(label, library))

    if missing:
        print('typelib 指向的共享库不在 Contents/Frameworks：', file=sys.stderr)
        for item in missing:
            print('  ' + item, file=sys.stderr)
        print('请在打包步骤里补上这些 dylib，或确认对应命名空间不该被 require。',
              file=sys.stderr)
        return 1

    print('verified {} shared libraries for {} typelibs'.format(checked, typelibs))
    return 0


def main(argv):
    if len(argv) != 1:
        print('usage: verify_bundle_typelibs.py <NeoSetzer.app>', file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parents[2]
    return verify(Path(argv[0]), root)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
