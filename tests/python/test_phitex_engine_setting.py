#!/usr/bin/env python3
# coding: utf-8
#
# PhiTeX 底层引擎偏好（phitex_engine）的端到端配置链路。
#
# 覆盖：
#   - Settings 默认值 auto 与导入白名单；
#   - 构建系统解析链：项目配置 > 全局偏好，非法值归一为 auto；
#   - PhitexSession 构造时的归一化；
#   - 偏好页值表与顺序（auto / pdflatex / xelatex）。

import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import setzer.document.build_system.phitex_session.phitex_session as ps
from setzer.settings.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
BUILD_SYSTEM = 'setzer/document/build_system/build_system.py'
PAGE = 'setzer/dialogs/preferences/pages/page_build_system.py'


def load_methods(relative_path, class_name, method_names, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    wanted = [node for node in cls.body if isinstance(node, ast.FunctionDef)
              and node.name in method_names]
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(source), 'exec'),
         namespace)
    return SimpleNamespace(**{node.name: namespace[node.name] for node in wanted})


class FakeSettings:

    def __init__(self, engine='auto'):
        self.engine = engine

    def get_value(self, section, key):
        if key == 'phitex_engine':
            return self.engine
        return None


class SettingsDefaultTest(unittest.TestCase):

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.settings = Settings(self.tempdir.name)

    def test_default_is_auto(self):
        self.assertEqual(
            self.settings.defaults['preferences']['phitex_engine'], 'auto')
        self.assertEqual(
            self.settings.get_value('preferences', 'phitex_engine'), 'auto')

    def test_import_whitelist(self):
        for value in ('auto', 'pdflatex', 'xelatex'):
            self.assertTrue(self.settings.is_valid_imported_value(
                'preferences', 'phitex_engine', value), value)
        for value in ('lualatex', 'phitex', '', 'XeLaTeX', 1, None):
            self.assertFalse(self.settings.is_valid_imported_value(
                'preferences', 'phitex_engine', value), repr(value))


class EffectiveEngineTest(unittest.TestCase):

    def setUp(self):
        self.fns = load_methods(
            BUILD_SYSTEM, 'BuildSystem',
            {'_effective_build_value', '_effective_build_value_with_source',
             'get_effective_phitex_engine', '_shadow_override_engine'},
            {'DocumentSettings': SimpleNamespace(
                get_document_override=lambda document, key: None)})

    def system(self, global_engine, project_data=None):
        obj = SimpleNamespace(settings=FakeSettings(global_engine),
                              document=object(),
                              _project_build_data=lambda: (None, {}))
        for name in ('_effective_build_value',
                     '_effective_build_value_with_source',
                     'get_effective_phitex_engine',
                     '_shadow_override_engine'):
            setattr(obj, name,
                    lambda *args, _n=name, **kwargs: getattr(self.fns, _n)(
                        obj, *args, **kwargs))
        return obj

    def test_global_explicit_engine_is_used(self):
        system = self.system('xelatex')
        self.assertEqual(system.get_effective_phitex_engine({}), 'xelatex')
        self.assertEqual(system._shadow_override_engine(), 'xelatex')

    def test_project_engine_overrides_global(self):
        system = self.system('xelatex')
        self.assertEqual(
            system.get_effective_phitex_engine({'phitex_engine': 'pdflatex'}),
            'pdflatex')
        # 项目显式 auto 可把全局固定引擎拉回文档自判。
        self.assertEqual(
            system.get_effective_phitex_engine({'phitex_engine': 'auto'}),
            'auto')

    def test_auto_normalizes_to_none_for_shadow_runner(self):
        for engine in ('auto', 'lualatex', None, ''):
            system = self.system(engine)
            self.assertEqual(system.get_effective_phitex_engine({}), 'auto')
            self.assertIsNone(system._shadow_override_engine())

    def test_invalid_project_value_falls_back_to_auto(self):
        system = self.system('xelatex')
        self.assertEqual(
            system.get_effective_phitex_engine({'phitex_engine': 'lualatex'}),
            'auto')


class SessionNormalizationTest(unittest.TestCase):

    def session(self, engine):
        return ps.PhitexSession('/proj/main.tex', None, False,
                                phitex_engine=engine)

    def test_valid_engines_are_preserved(self):
        for engine in ('auto', 'pdflatex', 'xelatex'):
            self.assertEqual(self.session(engine).phitex_engine, engine)

    def test_invalid_engines_normalize_to_auto(self):
        for engine in ('lualatex', None, '', 'xelatex '):
            self.assertEqual(self.session(engine).phitex_engine, 'auto')


class PreferencesPageValuesTest(unittest.TestCase):

    def test_engine_values_match_import_whitelist_order(self):
        source = (ROOT / PAGE).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'PageBuildSystem')
        assign = next(node for node in cls.body
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name)
                              and target.id == 'phitex_engine_values'
                              for target in node.targets))
        values = ast.literal_eval(assign.value)
        self.assertEqual(values, ['auto', 'pdflatex', 'xelatex'])
        # 下拉框 model 文案顺序与值表一一对应。
        self.assertIn("for label in [_('Automatic (from document)'), "
                      "'PDFLaTeX', 'XeLaTeX']:", source)
        self.assertIn("'preferences', 'phitex_engine'", source)


if __name__ == '__main__':
    unittest.main()
