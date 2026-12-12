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
   `--version` 不初始化 GTK，拦不住这类「启动后才崩」的缺失；
4. 签名必须 inside-out 且不用 `--deep`：包内漏签的二进制在用户侧表现为
   「已损坏，无法打开」，那个报错没有任何绕过入口。

`tools/macos/verify_bundle_typelibs.py` 的 typelib 解析与
`tools/macos/verify_bundle_signatures.py` 的 Mach-O 识别都用合成样本覆盖。
'''

import contextlib
import importlib.util
import io
from pathlib import Path
import struct
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / '.github/workflows/build-macos.yml'
SCRIPT = ROOT / 'tools/macos/verify_bundle_typelibs.py'
SIGN_SCRIPT = ROOT / 'tools/macos/verify_bundle_signatures.py'

SEAL = 'codesign --force --sign - "$APP"'


def load_verifier():
    spec = importlib.util.spec_from_file_location('verify_bundle_typelibs',
                                                  SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_signatures():
    spec = importlib.util.spec_from_file_location('verify_bundle_signatures',
                                                  SIGN_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify_bundle = load_verifier()
verify_signatures = load_signatures()


def macho_header(magic=b'\xcf\xfa\xed\xfe'):
    '''最小 Mach-O 头：魔数 + cputype + cpusubtype + filetype。'''
    return magic + struct.pack('<Iii', 0x0100000C, 0, 2) + b'\x00' * 32


def fat_header(cpu_type=0x0100000C, arch_count=1):
    return (b'\xca\xfe\xba\xbe' + struct.pack('>II', arch_count, cpu_type) +
            b'\x00' * 32)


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
                       'libpoppler-glib.8.dylib']:
            with self.subTest(needle=needle):
                self.assertIn(needle, self.body)

    def test_bundled_language_definitions_are_checked(self):
        '''语言定义要查应用自带的那份，不能查 Homebrew 目录。

        GtkSourceView 5.x 把内置语言定义与配色编译进 dylib 的 GResource，
        Homebrew 的 `share/gtksourceview-5` 下只剩 `.rng`/`.dtd` 校验 schema，
        一个 `.lang` 都没有。应用真正加载的是自带的 `data/resources`（装到
        `share/Setzer/resources`），由 `service_locator` 注册为搜索路径。
        按旧假设写 `share/gtksourceview-5/language-specs/latex.lang` 会让打包
        步骤在 PyInstaller 成功后静默 `exit 1`（日志里没有额外输出）。
        '''
        self.assertIn(
            'share/Setzer/resources/language-specs/latex.lang', self.body)
        self.assertIn('share/Setzer/resources/themes/default.xml', self.body)
        self.assertNotIn(
            'share/gtksourceview-5/language-specs/latex.lang', self.body)
        self.assertNotIn('share/gtksourceview-5/styles', self.body)

    def test_typelib_gate_runs_after_build_and_before_signing(self):
        build = self.body.index('python3 -m PyInstaller')
        gate = self.body.index('verify_bundle_typelibs.py')
        sign = self.body.index(SEAL)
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
        sign = self.body.index(SEAL)
        self.assertLess(patch, sign, '签名后改 Info.plist 会破坏签名')


class TestWorkflowSignsInsideOut(unittest.TestCase):
    '''签名顺序守卫。

    `codesign --deep` 只签它自己扫得到的文件，并把同一套参数套给所有嵌套代码；
    PyInstaller 包里的 Homebrew dylib 与 Python 扩展一旦漏签，用户拿到的是
    「已损坏，无法打开」，没有「仍要打开」可点。因此必须按 Mach-O 清单逐个签名，
    签完再复查。
    '''

    def setUp(self):
        self.body = WORKFLOW.read_text(encoding='utf-8')

    def test_deep_is_never_used_to_sign(self):
        for line in self.body.splitlines():
            code = line.split('#')[0]
            if 'codesign' in code and '--sign' in code:
                self.assertNotIn('--deep', code, line)

    def test_signing_is_driven_by_macho_inventory(self):
        self.assertIn('verify_bundle_signatures.py --list "$APP"', self.body)
        self.assertIn('verify_bundle_signatures.py --check "$APP"', self.body)

    def test_binaries_precede_bundles_precede_app_seal(self):
        binaries = self.body.index('verify_bundle_signatures.py --list')
        nested = self.body.index('-mindepth 1 -depth')
        seal = self.body.index(SEAL)
        audit = self.body.index('verify_bundle_signatures.py --check')
        self.assertLess(binaries, nested, '嵌套 bundle 要在里面的二进制签好后再封')
        self.assertLess(nested, seal, '.app 必须最后封')
        self.assertLess(seal, audit, '复查要覆盖最终的包结构')

    def test_signature_check_gates_the_artifact(self):
        # 与 typelib 校验同理：失败必须挡住上传，而不是让用户先拿到坏包。
        audit = self.body.index('verify_bundle_signatures.py --check')
        zip_step = self.body.index('ditto -c -k --sequesterRsrc --keepParent')
        self.assertLess(audit, zip_step)


class TestMachODetection(unittest.TestCase):

    def test_detects_thin_mach_o(self):
        for magic in (b'\xfe\xed\xfa\xce', b'\xfe\xed\xfa\xcf',
                      b'\xce\xfa\xed\xfe', b'\xcf\xfa\xed\xfe'):
            with self.subTest(magic=magic):
                self.assertTrue(verify_signatures.is_macho(macho_header(magic)))

    def test_detects_fat_mach_o(self):
        self.assertTrue(verify_signatures.is_macho(fat_header()))

    def test_rejects_java_class_file(self):
        # Java class 文件魔数与 fat Mach-O 相同，随后是 minor/major 版本号；
        # 靠 cputype 这一层把它排除掉。
        header = b'\xca\xfe\xba\xbe' + struct.pack('>II', 52, 0x000A0A09)
        self.assertFalse(verify_signatures.is_macho(header))

    def test_rejects_non_mach_o(self):
        for header in (b'GIte\x00\x01\x02\x03' + b'\x00' * 32,
                       b'G' * 8, b''):
            with self.subTest(header=header[:4]):
                self.assertFalse(verify_signatures.is_macho(header))

    def test_iter_mach_o_skips_data_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / 'NeoSetzer.app'
            frameworks = app / 'Contents' / 'Frameworks'
            resources = app / 'Contents' / 'Resources'
            frameworks.mkdir(parents=True)
            resources.mkdir(parents=True)
            (frameworks / 'libgtksourceview-5.0.dylib').write_bytes(macho_header())
            (frameworks / 'libpoppler-glib.8.dylib').write_bytes(fat_header())
            (resources / 'index.theme').write_text('[Icon Theme]\n', encoding='utf-8')
            (resources / 'GtkSource-5.typelib').write_bytes(
                verify_bundle.MAGIC + b'\x00' * 40)
            found = verify_signatures.iter_mach_o(app)
            self.assertEqual([path.name for path in found],
                             ['libgtksourceview-5.0.dylib',
                              'libpoppler-glib.8.dylib'])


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
