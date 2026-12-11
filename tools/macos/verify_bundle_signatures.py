#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
'''列出 macOS 应用包里的 Mach-O 二进制，或复查它们是否都已签名。

包内**每一个**可执行文件都得有自己的签名：arm64 内核拒绝加载未签名镜像，
Gatekeeper 在首启时还会检查嵌套代码。漏签的表现不是「来自 unidentified 开发者」
那种能放行的弹窗，而是「NeoSetzer.app 已损坏，无法打开」——那个报错没有任何
用户侧绕过入口。

PyInstaller 的包里有几百个 Homebrew dylib 与 Python 扩展模块，不能靠
`codesign --deep` 一把梭：Apple 明确说它只签自己扫得到的文件，并且会把同一套
签名参数与 entitlements 套给所有嵌套代码。所以签名前先用 Mach-O 魔数把清单列全
（不靠文件名后缀猜），签完再复查一遍有没有漏网的。

用法（在仓库根目录）：
    python3 tools/macos/verify_bundle_signatures.py --list  dist-pyinstaller/NeoSetzer.app
    python3 tools/macos/verify_bundle_signatures.py --check dist-pyinstaller/NeoSetzer.app

`--list` 以 NUL 分隔输出包内全部 Mach-O 路径，供 shell 逐个签名；一个都没找到时
直接失败，免得扫描本身坏掉却静默打出未签名的包。`--check` 对每个 Mach-O 跑
`codesign -d`，列出读不出签名的文件并以 1 退出。
'''

import struct
import subprocess
import sys
from pathlib import Path


# 头 4 字节按大端解释出的 thin Mach-O 魔数，覆盖 MH_MAGIC / MH_MAGIC_64 与它们的
# 字节序反转版本（对应磁盘字节 fe ed fa ce / fe ed fa cf / ce fa ed fe / cf fa ed fe）。
THIN_MAGICS = {0xFEEDFACE, 0xFEEDFACF, 0xCEFAEDFE, 0xCFFAEDFE}
# fat_header 的魔数在磁盘上恒为大端，因此只有一个值。
FAT_MAGIC = 0xCAFEBABE
# fat_arch 首项的 cputype。校验它只为了不把 Java class 文件（魔数同为
# 0xCAFEBABE，随后是 minor/major）误认成通用二进制。
CPU_TYPES = {
    0x00000007,  # i386
    0x01000007,  # x86_64
    0x0000000C,  # ARM
    0x0100000C,  # ARM64
    0x0100000E,  # ARM64_32
    0x00000012,  # POWERPC
    0x01000012,  # POWERPC64
}
HEADER_SIZE = 12


def is_macho(header):
    '''按文件头前 12 字节判断是否 Mach-O（thin 或 fat）。'''
    if len(header) < HEADER_SIZE:
        return False
    magic, field_a, field_b = struct.unpack('>III', header[:HEADER_SIZE])
    if magic in THIN_MAGICS:
        return True
    if magic != FAT_MAGIC:
        return False
    # fat_header: magic, nfat_arch, 之后紧着第一项 fat_arch 的 cputype。
    return 1 <= field_a <= 64 and field_b in CPU_TYPES


def iter_mach_o(app):
    '''包内所有 Mach-O 文件，按路径排序。'''
    binaries = []
    for path in app.rglob('*'):
        if not path.is_file():
            continue
        try:
            with path.open('rb') as stream:
                header = stream.read(HEADER_SIZE)
        except OSError:
            continue
        if is_macho(header):
            binaries.append(path)
    return sorted(binaries)


def unsigned_binaries(binaries):
    '''返回 `codesign -d` 读不出签名的文件。'''
    unsigned = []
    for binary in binaries:
        probe = subprocess.run(['codesign', '-d', '--verbose=2', str(binary)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               check=False)
        if probe.returncode != 0:
            unsigned.append(binary)
    return unsigned


def main(argv):
    if len(argv) != 2 or argv[0] not in ('--list', '--check'):
        print('usage: verify_bundle_signatures.py --list|--check <NeoSetzer.app>',
              file=sys.stderr)
        return 2

    app = Path(argv[1])
    if not app.is_dir():
        raise SystemExit('找不到应用包目录: {}'.format(app))
    binaries = iter_mach_o(app)
    if not binaries:
        raise SystemExit('包内没有匹配到任何 Mach-O，扫描逻辑或 bundle 结构有问题: {}'
                         .format(app))

    if argv[0] == '--list':
        sys.stdout.buffer.write(b'\0'.join(str(path).encode('utf-8')
                                           for path in binaries) + b'\0')
        return 0

    missing = unsigned_binaries(binaries)
    if missing:
        print('发现 {} 个未签名的 Mach-O（共 {} 个）：'.format(len(missing), len(binaries)),
              file=sys.stderr)
        for binary in missing:
            print('  ' + str(binary.relative_to(app)), file=sys.stderr)
        print('未签名二进制会让包在用户侧报「已损坏，无法打开」且无法绕过，'
              '检查签名循环是否漏掉了这批文件的收集路径。', file=sys.stderr)
        return 1

    print('signed all {} Mach-O binaries'.format(len(binaries)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
