#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''应用标识符守卫（无界面源码测试）。

app id 经历两次改名：``org.cvfosammmm.Setzer``（上游）→
``org.cvfosammmm.NeoSetzer``（v92 品牌改名）→
``io.github.sam_fic.NeoSetzer``（脱离上游域名）。保留独立 id 不是洁癖
问题，而是**功能性**的：上游 Setzer 用的正是第一个 id，两者同时装在
一台机器上时会互相冲突：

1. **D-Bus 抢名字**：app id 决定 GApplication 的总线名字。id 相同则
   第二个实例会把启动请求转给第一个——用户点 NeoSetzer 的图标，弹出的
   却是上游 Setzer。
2. **图标覆盖**：``.desktop`` 的 ``Icon=`` 同名时两边互相覆盖图标文件。
3. **MIME 抢占**：``.stzs`` 会话文件的类型归属混乱。

本文件锁住：

1. 代码、桌面集成文件、图标、构建与打包配置里的 id 全部一致；
2. 旧 id 不再出现在任何**生效**的路径上（迁移代码里的历史常量除外，
   它们是识别旧目录所必需的）；
3. D-Bus 对象路径与 app id 匹配（GApplication 按 id 推导对象路径，
   两者不一致时 ``--new-document`` 的远程激活会静默失败）。

改动 app id 时同步更新本文件。
'''

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]

#: 当前 app id。
APP_ID = 'io.github.sam_fic.NeoSetzer'

#: v92 使用的 app id——只允许出现在注释与迁移代码里。
PREVIOUS_APP_ID = 'org.cvfosammmm.NeoSetzer'

#: 上游 Setzer 使用的 app id——不能再出现在生效路径上。
UPSTREAM_APP_ID = 'org.cvfosammmm.Setzer'

#: 允许保留旧 id 的文件：迁移逻辑必须按旧名查找旧目录；其余为解释改名
#: 原因的注释与说明文字（提到上游用的是哪个 id）。
ALLOWED_LEGACY_FILES = {
    'setzer/helpers/config_dir_migration.py',
    'setzer/dialogs/document_wizard/document_wizard.py',
    'setzer.in',
    '.github/workflows/build-deb.yml',
    'tests/python/test_app_identity.py',
    'tests/python/test_config_dir_migration.py',
    'tests/python/test_deb_packaging.py',
    'CHANGELOG.md',
}

#: 允许保留旧 id 的路径后缀：历史文档里的引用（已归档的发布说明等）。
ALLOWED_LEGACY_SUFFIXES = ('CHANGELOG.md',)


def read(relative_path):
    return (ROOT / relative_path).read_text(encoding='utf-8')


class TestAppIdentityConsistency(unittest.TestCase):

    def test_entry_point_uses_current_app_id(self):
        body = read('setzer.in')
        self.assertIn(
            "application_id='{}'".format(APP_ID), body,
            'setzer.in 的 application_id 必须是 {}'.format(APP_ID))

    def test_dbus_object_path_matches_app_id(self):
        # GApplication 按 app id 推导对象路径（/org/x/y/N）。
        body = read('setzer.in')
        match = re.search(
            r"bus\.call_sync\(\s*'([^']+)'\s*,\s*'([^']+)'", body)
        self.assertIsNotNone(match, 'setzer.in 里的 D-Bus 调用格式变了')
        bus_name, object_path = match.groups()
        self.assertEqual(bus_name, APP_ID)
        self.assertEqual(
            object_path, '/' + APP_ID.replace('.', '/'),
            'D-Bus 对象路径必须与 app id 一致，否则 --new-document '
            '的远程激活会静默失败')

    def test_desktop_file_uses_current_app_id(self):
        body = read('data/{}.desktop'.format(APP_ID))
        self.assertIn('Icon={}'.format(APP_ID), body)

    def test_metainfo_uses_current_app_id(self):
        body = read('data/{}.metainfo.xml.in'.format(APP_ID))
        self.assertIn('<id>{}</id>'.format(APP_ID), body)
        self.assertIn(
            '<launchable type="desktop-id">{}.desktop</launchable>'.format(
                APP_ID), body)
        self.assertIn('<icon type="stock">{}</icon>'.format(APP_ID), body)

    def test_mime_uses_current_app_id(self):
        body = read('data/{}.mime.xml'.format(APP_ID))
        self.assertIn('<icon name="{}"/>'.format(APP_ID), body)

    def test_code_references_current_app_id(self):
        # 图标名在代码里出现三处：About 对话框、欢迎页 symbolic 图标、
        # 文档向导的用户数据目录。
        about = read('setzer/dialogs/about/about.py')
        self.assertIn("set_application_icon('{}')".format(APP_ID), about)
        welcome = read('setzer/workspace/welcome_screen/welcome_screen_viewgtk.py')
        self.assertIn("set_icon_name('{}-symbolic')".format(APP_ID), welcome)

    def test_build_installs_current_id_files(self):
        body = read('data/meson.build')
        for suffix in ('.desktop', '.metainfo.xml.in', '.mime.xml', '.svg'):
            self.assertIn(
                '{}{}'.format(APP_ID, suffix), body,
                'data/meson.build 未引用新 id 的 {}'.format(suffix))
        self.assertIn(
            'resources/icons/hicolor/scalable/apps/'
            '{}-symbolic.svg'.format(APP_ID), body)

    def test_entry_point_sets_window_icon_name(self):
        # Windows 便携包没有 .desktop，窗口 / 任务栏图标只能靠 GTK 的
        # icon-name 从图标主题查找；漏掉这一步时 GTK 不给窗口设图标，
        # Windows 会回退到启动器 python.exe 的图标。
        body = read('setzer.in')
        self.assertIn(
            "Gtk.Window.set_default_icon_name('{}')".format(APP_ID), body)

    def test_hicolor_app_icons_are_installed_for_every_platform(self):
        # 图标安装必须留在「Windows 跳过」分支之外，且每个尺寸都有 PNG：
        # GTK 的 Win32 后端只吃图标主题解析出的位图，只有 SVG 时它只拿到
        # 一张 48px 纹理，任务栏小图标会被缩糊。
        build = read('data/meson.build')
        windows_guard = build.index("host_machine.system() != 'windows'")
        install = build.index('install_subdir(')
        self.assertLess(
            install, windows_guard,
            '应用图标的安装被放进了 Windows 跳过分支，便携包会没有窗口图标')
        self.assertIn("join_paths('icons', 'devel', 'hicolor')", build)
        for root in ('icons', 'icons/devel'):
            for size in ('16x16', '24x24', '32x32', '48x48', '64x64',
                         '128x128', '256x256'):
                path = ROOT.joinpath(
                    'data', root, 'hicolor', size, 'apps', APP_ID + '.png')
                self.assertTrue(path.is_file(), str(path))
                self.assertEqual(
                    path.read_bytes()[:8], b'\x89PNG\r\n\x1a\n',
                    '{} 不是有效的 PNG（占位文件或渲染失败）'.format(path))

    def test_nightly_build_uses_devel_icon(self):
        # 夜间构建用 -Dnightly=true 把 Devel 图标安装成标准图标名；
        # desktop / metainfo / About 里的 Icon= 无需随构建类型变化。
        build = read('data/meson.build')
        self.assertIn("get_option('nightly')", build)
        self.assertIn('{}.Devel.svg'.format(APP_ID), build)
        self.assertIn("'nightly'", read('meson_options.txt'))
        self.assertIn('-Dnightly=', read('.github/workflows/build-deb.yml'))
        self.assertIn(
            '-Dnightly=true', read('.github/workflows/build-flatpak.yml'))
        self.assertTrue(
            (ROOT / 'data/{}.Devel.svg'.format(APP_ID)).is_file())

    def test_every_platform_workflow_passes_nightly_to_meson(self):
        # 漏传 -Dnightly 的后果是同一次构建里两种身份：Windows 启动器用
        # Devel .ico、macOS 的 .icns 由 Devel SVG 现算，而包内 hicolor 图标
        # 与 _build_info.py 的 NIGHTLY 仍是正式版。四个平台构建入口都要传。
        for workflow in ('build-deb.yml', 'build-flatpak.yml',
                         'build-windows.yml', 'build-macos.yml'):
            with self.subTest(workflow=workflow):
                body = read('.github/workflows/' + workflow)
                self.assertIn('NIGHTLY_BUILD', body)
                self.assertIn('nightly', body)
        for workflow in ('build-deb.yml', 'build-windows.yml',
                         'build-macos.yml'):
            with self.subTest(workflow=workflow):
                self.assertIn('-Dnightly=',
                              read('.github/workflows/' + workflow))

    def test_nightly_macos_orchestrator_exposes_step_output(self):
        # nightly-macos 的第二步靠 steps.macos.outputs.run_id 判断要不要上传。
        # dispatch 步骤漏写 `id: macos` 时该输出恒为空：上传被静默跳过，job
        # 仍然报 success，release 上的 macOS 资产却停在旧构建。这里统一校验
        # nightly.yml 里所有 steps.<id>.outputs 引用都有对应的 id 声明。
        body = read('.github/workflows/nightly.yml')
        self.assertIn('id: macos', body)
        refs = re.findall(r'steps\.([A-Za-z0-9_-]+)\.outputs', body)
        self.assertTrue(refs)
        for ref in refs:
            with self.subTest(ref=ref):
                self.assertIn('id: {}'.format(ref), body)

    def test_nightly_tag_follows_master(self):
        # Releases 列表没有置顶功能，顺序按每个 release 的 created_at 倒序，而
        # created_at 取的是它指向的 tag 的日期：tag 固定不动，nightly 就永远
        # 停在创建那天的位置，被之后的正式版一格格挤下去（固定 tag 期间它夹在
        # v92 与 v93 之间）。publish 必须每晚把 tag 强制移到本次构建的提交，
        # 且要在上传资产之前——漏掉这一步时资产和说明每晚都更新，条目却一路
        # 下沉，而且不会有任何报错。
        body = read('.github/workflows/nightly.yml')
        self.assertIn('git/refs/tags/$TAG', body)
        self.assertIn('-F force=true', body)
        self.assertLess(body.index('git/refs/tags/$TAG'),
                        body.index('gh release upload'))

    def test_nightly_build_marks_windows_as_devel(self):
        # libadwaita 只在窗口带 "devel" 样式类时画标题栏斜纹；把图标换成
        # Devel 版不会自动生效，必须由应用自己在夜间构建里加类。
        build = read('meson.build')
        self.assertIn("get_option('nightly')", build)
        self.assertIn("'_build_info.py'", build)
        self.assertIn(
            "add_css_class('devel')",
            read('setzer/helpers/build_info.py'))
        for path in (
                'setzer/workspace/workspace_viewgtk.py',
                'setzer/workspace/pdf_preview_window/pdf_preview_window.py',
                'setzer/workspace/agent_terminal_window/'
                'agent_terminal_window.py',
                'setzer/workspace/sidebar/git/diff_dialog.py'):
            self.assertIn('build_info.apply_devel_style(', read(path), path)

    def test_apply_devel_style_only_touches_nightly_builds(self):
        from setzer.helpers import build_info

        class StubWindow(object):
            def __init__(self):
                self.classes = []

            def add_css_class(self, name):
                self.classes.append(name)

        original = build_info.NIGHTLY
        try:
            build_info.NIGHTLY = False
            window = StubWindow()
            build_info.apply_devel_style(window)
            self.assertEqual(window.classes, [])
            build_info.NIGHTLY = True
            window = StubWindow()
            build_info.apply_devel_style(window)
            self.assertEqual(window.classes, ['devel'])
        finally:
            build_info.NIGHTLY = original

    def test_metainfo_developer_id_is_valid(self):
        # AppStream 1.0 的 developer id 必须全小写，且只允许字母数字与
        # 标点（下划线既不是 isalnum 也不是 ispunct）。大写或下划线会让
        # appstreamcli 报 developer-id-invalid，--pedantic 下直接判失败。
        body = read('data/{}.metainfo.xml.in'.format(APP_ID))
        match = re.search(r'<developer id="([^"]+)">', body)
        self.assertIsNotNone(match)
        devid = match.group(1)
        self.assertRegex(devid, r'^[a-z0-9.-]+$')

    def test_flatpak_manifest_uses_current_app_id(self):
        body = read('{}.json'.format(APP_ID))
        self.assertIn('"id" : "{}"'.format(APP_ID), body)

    def test_flatpak_manifest_is_marked_as_not_published(self):
        # 本 fork 未上架 Flathub。manifest 里必须写明这一点，否则用户会以为
        # 能从 Flathub 装到官方发布物（上游的 org.cvfosammmm.Setzer 才是）。
        # 注释用下划线开头的字段承载——JSON 注释会让 flatpak-builder 解析失败，
        # 下划线字段则只产生告警。
        import json
        manifest = json.loads(read('{}.json'.format(APP_ID)))
        status = manifest.get('_comment_status', '')
        self.assertIn('Flathub', status)
        self.assertIn('未上架', status)
        # 声明了「未上架」就不能又声称已上架
        self.assertNotIn('已上架', status)

    def test_flatpak_texlive_branch_matches_preferences_hint(self):
        # 首选项在无解释器时打印 `flatpak install ...texlive//<branch>`，用户会
        # 照着敲。分支号必须等于 manifest 里 add-extensions 的 version：这个
        # 值是 freedesktop-sdk 底座分支（与 runtime 绑定），不是 TeX Live 年份。
        # 写错的后果是 ref 对不上（装了扩展仍报找不到解释器）或 ABI 不匹配。
        import json
        manifest = json.loads(read('{}.json'.format(APP_ID)))
        branch = manifest['add-extensions'][
            'org.freedesktop.Sdk.Extension.texlive']['version']
        self.assertRegex(branch, r'^\d{2}\.\d{2}$')
        page = read('setzer/dialogs/preferences/pages/page_build_system.py')
        self.assertIn(
            'org.freedesktop.Sdk.Extension.texlive//{}'.format(branch), page,
            '首选项里的 texlive 安装命令缺分支号或与 manifest 不一致')
        # 「LaTeX 解释器缺失」弹窗在 Flatpak 下给的是同一条命令，也必须同步。
        dialog = read('setzer/dialogs/interpreter_missing/interpreter_missing.py')
        self.assertIn(
            'org.freedesktop.Sdk.Extension.texlive//{}'.format(branch), dialog,
            '解释器缺失弹窗的 Flatpak 提示缺分支号或与 manifest 不一致')
        # 首次引导的 TeX 引擎页也内嵌同一条安装命令。
        tutorial = read(
            'setzer/dialogs/first_run_tutorial/first_run_tutorial.py')
        self.assertIn(
            'org.freedesktop.Sdk.Extension.texlive//{}'.format(branch), tutorial,
            '首次引导的 Flatpak 安装命令缺分支号或与 manifest 不一致')

    def test_flatpak_hint_uses_current_folder_menu_path(self):
        page = read('setzer/dialogs/preferences/pages/page_build_system.py')
        self.assertNotIn(
            'File ▸', page,
            '首选项的 Flatpak 提示仍指向已不存在的 File 菜单')
        self.assertIn(
            'Main Menu ▸ Open a Folder…', page,
            '首选项的 Flatpak 提示缺当前「主菜单 ▸ 打开文件夹…」路径')

    def test_macos_bundle_identifier_uses_current_app_id(self):
        body = read('.github/workflows/build-macos.yml')
        self.assertIn(
            '--osx-bundle-identifier {}'.format(APP_ID), body)

    def test_potfiles_reference_current_id_files(self):
        body = read('po/POTFILES')
        self.assertIn('./data/{}.metainfo.xml.in'.format(APP_ID), body)
        self.assertIn('./data/{}.desktop'.format(APP_ID), body)

    def test_id_files_exist_on_disk(self):
        for relative in (
                'data/{}.desktop'.format(APP_ID),
                'data/{}.metainfo.xml.in'.format(APP_ID),
                'data/{}.mime.xml'.format(APP_ID),
                'data/{}.svg'.format(APP_ID),
                'data/resources/icons/hicolor/scalable/apps/'
                '{}-symbolic.svg'.format(APP_ID),
                '{}.json'.format(APP_ID)):
            self.assertTrue((ROOT / relative).is_file(), relative)


class TestNoStaleUpstreamId(unittest.TestCase):

    def test_upstream_id_absent_from_active_paths(self):
        offenders = []
        for path in sorted(ROOT.rglob('*')):
            if not path.is_file():
                continue
            relative = path.relative_to(ROOT).as_posix()
            # 工具缓存/本地笔记目录（都在 .gitignore 里，不会进发布物）：
            # 扫描它们只会把本地记录误判成「旧 id 残留在生效路径上」。
            if relative.startswith((
                    '.git/', 'build/', 'builddir/', '__pycache__/',
                    '.workbuddy/', '.codebuddy/', '.trae/', '.zcode/',
                    '.flatpak-builder/', '.pytest_cache/', '.ruff_cache/')):
                continue
            if relative.startswith('.box-agent'):
                continue
            # msgmerge 留下的备份文件（*.po~）不是生效路径。
            if path.name.endswith('~'):
                continue
            if relative in ALLOWED_LEGACY_FILES:
                continue
            if relative.endswith(ALLOWED_LEGACY_SUFFIXES):
                continue
            try:
                body = path.read_text(encoding='utf-8')
            except (UnicodeDecodeError, OSError):
                continue
            if UPSTREAM_APP_ID in body:
                offenders.append(relative)
        self.assertEqual(
            offenders, [],
            '旧 app id 仍出现在生效路径上（与上游 Setzer 冲突）：{}'.format(
                offenders))


if __name__ == '__main__':
    unittest.main()
