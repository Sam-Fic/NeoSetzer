#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
'''macOS 包完整性守卫（无界面源码测试）。

锁住 issue #17 修出来的三条约束：

1. GtkSourceView / Poppler 经 GObject Introspection 延迟加载，PyInstaller 不会
   自动收集它们，因此打包脚本必须用 `--add-binary` 显式加入，并补
   `share/gtksourceview-5`；
2. 这些 dylib 的依赖必须改写成包内路径，不能留 Homebrew 绝对路径；
3. typelib 校验必须在 `codesign` 之前跑：签名后再改 bundle 会破坏签名，而
   `--version` 不初始化 GTK，拦不住这类「启动后才崩」的缺失。

`tools/macos/verify_bundle_typelibs.py` 的 typelib 解析也用合成样本覆盖。
'''

import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / '.github/workflows/build-macos.yml'
SCRIPT = ROOT / 'tools/macos/verify_bundle_typelibs.py'


def load_verifier():
    spec = importlib.util.spec_from_file_location('verify_bundle_typelibs',
                                                  SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify_bundle = load_verifier()


def fake_typelib(*shared_libraries):
    '''最小 typelib 头：magic + 版本 + 头部字符串表（依赖、命名空间、库名）。'''
    return (verify_bundle.MAGIC + b'\x04\x00\x00\x00' + b'\x00' * 32 +
            b'Gtk-4.0\x00GtkSource\x00\x005\x00\x00\x00' +
            b','.join(lib.encode('ascii') for lib in shared_libraries) +
            b'\x00')


class TestWorkflowBundlesGtkSourceView(unittest.TestCase):

    def setUp(self):
        self.body = WORKFLOW.read_text(encoding='utf-8')

    def test_lazily_loaded_libraries_are_added(self):
        for needle in ['--add-binary "$GTV_LIB:."',
                       '--add-binary "$POPPLER_LIB:."',
                       '--add-data "$GTV_DATA:share/gtksourceview-5"',
                       'libgtksourceview-5.0.dylib',
                       'libpoppler-glib.8.dylib',
                       'language-specs/latex.lang']:
            with self.subTest(needle=needle):
                self.assertIn(needle, self.body)

    def test_typelib_gate_runs_after_build_and_before_signing(self):
        build = self.body.index('python3 -m PyInstaller')
        gate = self.body.index('verify_bundle_typelibs.py')
        sign = self.body.index('codesign --force --deep --sign -')
        self.assertLess(build, gate)
        self.assertLess(gate, sign, '签名后再改 bundle 会破坏签名')

    def test_bundled_library_is_loaded(self):
        # 只查文件存在挡不住依赖缺失或路径没重写；这里锁住「真的 dlopen 并调用
        # 版本函数」的冒烟，以及清空 DYLD 搜索路径的前提。
        self.assertIn('gtk_source_get_major_version', self.body)
        self.assertIn('ctypes.CDLL', self.body)
        self.assertIn('env -u DYLD_LIBRARY_PATH -u DYLD_FALLBACK_LIBRARY_PATH',
                      self.body)


class TestWorkflowEmbedsAppIcon(unittest.TestCase):
    '''应用包图标回归守卫。

    PyInstaller 缺省会把自带的 `icon-windowed.icns` 放进 bundle，并把
    `Info.plist` 的 `CFBundleIconFile` 指向它，Dock / Finder 显示的就是
    PyInstaller 的默认图标（v92 的 macOS 包正是如此）。因此打包脚本必须
    从仓库里的 SVG 生成 `.icns` 并显式传 `--icon`，同时校验 plist 指向。
    '''

    def setUp(self):
        self.body = WORKFLOW.read_text(encoding='utf-8')

    def test_icns_is_generated_from_repo_svg(self):
        self.assertIn('data/io.github.sam_fic.NeoSetzer.svg', self.body)
        self.assertIn('data/io.github.sam_fic.NeoSetzer.Devel.svg', self.body)
        for tool in ('rsvg-convert', 'sips', 'iconutil'):
            with self.subTest(tool=tool):
                self.assertIn(tool, self.body)

    def test_icns_is_passed_to_pyinstaller(self):
        self.assertIn('--icon "$PWD/NeoSetzer.icns"', self.body)

    def test_bundle_icon_and_hicolor_icon_are_verified(self):
        self.assertIn('CFBundleIconFile', self.body)
        self.assertIn('Contents/Resources/NeoSetzer.icns', self.body)
        self.assertIn('share/icons/hicolor', self.body)


class TestWorkflowSetsBundleVersion(unittest.TestCase):
    '''bundle 版本字段守卫。

    PyInstaller 的命令行没有版本参数，缺省把 `CFBundleShortVersionString` 写成
    `0.0.0`；Finder「显示简介」和 macOS 崩溃报告读的就是它。打包脚本必须在
    `codesign` 之前用 plutil 改成项目版本，且 `CFBundleVersion` 不能带 nightly
    的连字符后缀。
    '''

    def setUp(self):
        self.body = WORKFLOW.read_text(encoding='utf-8')

    def test_short_version_is_written_from_project_version(self):
        self.assertIn(
            'plutil -replace CFBundleShortVersionString -string "$VERSION"',
            self.body)

    def test_bundle_version_is_numeric_only(self):
        self.assertIn('BASE_VERSION="${VERSION%%-*}"', self.body)
        self.assertIn(
            'plutil -replace CFBundleVersion -string "$BASE_VERSION"',
            self.body)

    def test_version_patch_precedes_signing(self):
        patch = self.body.index('plutil -replace CFBundleShortVersionString')
        sign = self.body.index('codesign --force --deep --sign -')
        self.assertLess(patch, sign, '签名后改 Info.plist 会破坏签名')


class TestTypelibParser(unittest.TestCase):

    def test_reads_shared_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'GtkSource-5.typelib'
            path.write_bytes(fake_typelib('libgtksourceview-5.0.dylib'))
            self.assertEqual(verify_bundle.shared_libraries(path),
                             ['libgtksourceview-5.0.dylib'])

    def test_reads_multiple_shared_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Poppler-0.18.typelib'
            path.write_bytes(fake_typelib('libpoppler-glib.8.dylib',
                                          'libpoppler.140.dylib'))
            self.assertEqual(verify_bundle.shared_libraries(path),
                             ['libpoppler-glib.8.dylib', 'libpoppler.140.dylib'])

    def test_rejects_non_typelib(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bogus.typelib'
            path.write_bytes(b'not a typelib')
            with self.assertRaises(ValueError):
                verify_bundle.shared_libraries(path)


class TestBundleVerification(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = Path(self.tmp.name) / 'NeoSetzer.app'
        self.typelibs = (self.app / 'Contents' / 'Resources' / 'lib' /
                         'girepository-1.0')
        self.frameworks = self.app / 'Contents' / 'Frameworks'
        self.typelibs.mkdir(parents=True)
        self.frameworks.mkdir(parents=True)
        (self.typelibs / 'GtkSource-5.typelib').write_bytes(
            fake_typelib('libgtksourceview-5.0.dylib'))

    def run_verify(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return verify_bundle.verify(self.app, ROOT)

    def test_missing_library_fails(self):
        self.assertEqual(self.run_verify(), 1)

    def test_present_library_passes(self):
        (self.frameworks / 'libgtksourceview-5.0.dylib').write_bytes(b'')
        self.assertEqual(self.run_verify(), 0)

    def test_app_source_requires_gtksource(self):
        required = verify_bundle.required_namespaces(ROOT)
        self.assertIn(('GtkSource', '5'), required)
        self.assertIn(('Gtk', '4.0'), required)
        self.assertIn(('Adw', '1'), required)


if __name__ == '__main__':
    unittest.main()
