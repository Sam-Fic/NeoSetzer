#!/usr/bin/env python3
# coding: utf-8
#
# Typst 分组只对用得上的人出现，PhiTeX 行为三行归属 PhiTeX 组。
#
# Typst 组曾无条件展示：没装 typst、也从没打开过 .typ 的用户照样看到
# 执行文件行、安装提示、LSP 开关与 Advanced 折叠行。现在整组默认隐藏，
# 仅当探测到 typst/tinymist、有自定义 Typst 配置、或开着 .typ 文档时
# 显示。.typ 构建因引擎缺失失败时 toast 会把用户引进偏好页，那一刻
# 文档必然开着，隐藏不留死胡同。
# live build / 影子 SyncTeX / session 保留三行从 Options 杂物袋移入
# PhiTeX 组：组显隐 = 装了，行显隐 = 选中为解释器。

import ast
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PAGE = 'setzer/dialogs/preferences/pages/page_build_system.py'
PAGE_SOURCE = (ROOT / PAGE).read_text(encoding='utf-8')


def load_method(relative_path, class_name, method_name, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[method_name]


def method_calls_self(method_name, call_name):
    tree = ast.parse(PAGE_SOURCE)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'PageBuildSystem')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == call_name
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == 'self'
        for node in ast.walk(fn))


def page_group_order():
    '''View.__init__ 里 self.add(<group>) 的调用顺序，即页面分组显示顺序。'''
    tree = ast.parse(PAGE_SOURCE)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'PageBuildSystemView')
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == '__init__')
    order = []
    for stmt in fn.body:
        call = stmt.value if isinstance(stmt, ast.Expr) else None
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == 'add'
                and isinstance(call.func.value, ast.Name) and call.func.value.id == 'self'
                and len(call.args) == 1):
            arg = call.args[0]
            if isinstance(arg, ast.Name):
                order.append(arg.id)
            elif isinstance(arg, ast.Attribute):
                order.append(arg.attr)
    return order


def fake_document(is_typst):
    document = mock.Mock()
    document.is_typst_document.return_value = is_typst
    return document


def make_page(settings_values=None, documents=(), results=None):
    namespace = {'ServiceLocator': mock.Mock()}
    namespace['ServiceLocator'].get_workspace.return_value = \
        mock.Mock(open_documents=list(documents))
    Page = type('Page', (), {
        '_typst_context_relevant': load_method(
            PAGE, 'PageBuildSystem', '_typst_context_relevant', namespace),
        '_update_typst_group_visibility': load_method(
            PAGE, 'PageBuildSystem', '_update_typst_group_visibility', namespace),
    })
    page = Page()
    defaults = {
        'typst_executable': '', 'typst_arguments': '', 'typst_font_paths': '',
        'tinymist_executable': '', 'enable_typst_lsp': True,
    }
    defaults.update(settings_values or {})
    page.settings = mock.Mock()
    page.settings.get_value.side_effect = lambda section, key: defaults[key]
    page.typst_results = results or {}
    page.view = mock.Mock()
    return page


def group_visible(**kwargs):
    page = make_page(**kwargs)
    page._update_typst_group_visibility()
    return page.view.group_typst.set_visible.call_args[0][0]


class TypstGroupVisibilityTest(unittest.TestCase):

    def test_hidden_for_users_without_any_typst_context(self):
        self.assertFalse(group_visible(documents=[fake_document(False)]))

    def test_visible_when_executable_customized(self):
        self.assertTrue(group_visible(
            settings_values={'typst_executable': '/opt/typst'}))

    def test_visible_when_lsp_deliberately_disabled(self):
        # 默认开着；关掉即用户主动配置过 Typst，不能把设置藏没。
        self.assertTrue(group_visible(
            settings_values={'enable_typst_lsp': False}))

    def test_visible_when_a_typst_document_is_open(self):
        self.assertTrue(group_visible(documents=[fake_document(True)]))

    def test_visible_when_probe_finds_a_tool(self):
        self.assertTrue(group_visible(
            results={'typst': {'status': 'ok', 'path': '/usr/bin/typst'}}))

    def test_broken_but_installed_tools_keep_the_group_visible(self):
        # timeout/unavailable = 装了但有问题，组必须可见才给得出修复入口。
        for status in ('timeout', 'unavailable'):
            self.assertTrue(group_visible(results={'tinymist': {'status': status}}), status)

    def test_checking_placeholder_alone_does_not_show_the_group(self):
        self.assertFalse(group_visible(results={'typst': {'status': 'checking'}}))


class PageStructureTest(unittest.TestCase):

    def test_phitex_rows_live_in_the_phitex_group(self):
        for row in ('option_phitex_live_build', 'option_phitex_shadow_synctex',
                    'option_phitex_session_retention', 'option_phitex_engine'):
            self.assertIn(f'group_phitex.add(self.{row})', PAGE_SOURCE)
            self.assertNotIn(f'group_options.add(self.{row})', PAGE_SOURCE)

    def test_phitex_engine_row_hidden_until_phitex_is_active(self):
        self.assertIn('self.option_phitex_engine.set_visible(False)',
                      PAGE_SOURCE)
        self.assertIn('self.view.option_phitex_engine.set_visible(phitex_active)',
                      PAGE_SOURCE)

    def test_long_combo_subtitles_do_not_squeeze_dropdown_value(self):
        # 副标题的自然宽度若不收窄，会按比例压缩右侧下拉，把当前值挤成省略号；
        # 同时覆盖 libadwaita 默认 factory 的 20 字符上限，避免长选项文案被截断。
        for row in ('option_phitex_engine',
                    'option_phitex_session_retention',
                    'option_output_chain', 'option_build_timer'):
            self.assertIn(f'set_combo_row_value_factory(self.{row})', PAGE_SOURCE)
        for row in ('option_phitex_engine', 'option_phitex_session_retention'):
            self.assertIn(f'cap_row_subtitle_width(self.{row}, 24)', PAGE_SOURCE)
        for row in ('option_output_chain', 'option_build_timer'):
            self.assertIn(f'cap_row_subtitle_width(self.{row})', PAGE_SOURCE)

    def test_typst_group_starts_hidden(self):
        self.assertIn('group_typst.set_visible(False)', PAGE_SOURCE)
        self.assertIn('self.group_typst = group_typst', PAGE_SOURCE)

    def test_common_groups_come_before_engine_groups(self):
        # 常用设置置顶，引擎管理组（PhiTeX / Typst）沉到 Build Log 之后；TeXWerk 协作组已迁到通用页。
        self.assertEqual(page_group_order(), [
            'group_interpreter', 'group_options', 'group_auto_build',
            'group_build_log', 'group_build_ui', 'group_phitex',
            'group_shell_escape', 'group_texmf', 'group_typst',
            'group_project_folders', 'group_reset'])

    def test_visibility_refreshed_on_all_paths(self):
        # 首次 init、探测结果回填、外部重置后重开三条路径都要重算显隐。
        for method in ('init', '_set_typst_status', 'refresh_typst_from_settings'):
            self.assertTrue(
                method_calls_self(method, '_update_typst_group_visibility'), method)

    def test_checking_skips_recompute_to_avoid_flicker(self):
        # 探测启动即回填 checking 占位；若参与判定，装了 typst 的用户每次
        # 开页都会看到组先消失再出现。
        self.assertIn("if status != 'checking':\n"
                      '            self._update_typst_group_visibility()',
                      PAGE_SOURCE)


if __name__ == '__main__':
    unittest.main()
