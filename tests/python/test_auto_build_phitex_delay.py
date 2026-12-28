#!/usr/bin/env python3
# coding: utf-8
#
# 自动构建延迟：PhiTeX 用短延迟，且不能被任何调用处的地板夹回去。
#
# 上一版常数 (0.5s) 与调用处的 max(..., 500) 正好相等、叠在一起，改小常数
# 会被静默夹回 500ms——不报错、不报错、也不报错。这组测试把"延迟只算一处"
# 钉住。实测依据：写完文件到增量编译完 + PDF 落盘 15–19ms，整条约 70–90ms。

import ast
import importlib
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
AUTO_BUILD = 'setzer/workspace/auto_build/auto_build.py'


def load_method(relative_path, class_name, method_name, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[method_name]


class FakeSettings:
    def __init__(self, values):
        self.values = values

    def get_value(self, section, key):
        return self.values[key]


class Doc:
    # DocumentSettings.get_document_override 会读 filename。
    filename = '/p/main.tex'

    def __init__(self, live):
        self.build_system = Doc._BS(live)

    class _BS:
        def __init__(self, live):
            self._live = live

        def is_phitex_live_build(self, text=None):
            return self._live


class Holder:
    PHITEX_DELAY_MS = 150
    MIN_DELAY_MS = 500


class DelayTest(unittest.TestCase):

    def setUp(self):
        namespace = {'DocumentSettings': importlib.import_module(
            'setzer.settings.document_settings').DocumentSettings}
        self.values = load_method(AUTO_BUILD, 'AutoBuild', '_auto_build_values', namespace)

    def call(self, live, settings_values):
        obj = Holder()
        obj.settings = FakeSettings(settings_values)
        return self.values(obj, Doc(live))

    def test_phitex_gets_the_short_delay(self):
        enabled, delay_ms = self.call(True, {'auto_build': False, 'auto_build_delay': 2})
        self.assertTrue(enabled)          # 强制开启，不看用户设置
        self.assertEqual(delay_ms, 150)

    def test_other_engines_keep_user_delay_with_the_old_floor(self):
        enabled, delay_ms = self.call(False, {'auto_build': True, 'auto_build_delay': 2})
        self.assertTrue(enabled)
        self.assertEqual(delay_ms, 2000)

    def test_floor_still_applies_to_other_engines_only(self):
        # 用户填 0.2s：传统引擎夹回 500，PhiTeX 用自己的 150。
        self.assertEqual(self.call(False, {'auto_build': True, 'auto_build_delay': 0.2})[1], 500)
        self.assertEqual(self.call(True, {'auto_build': False, 'auto_build_delay': 0.2})[1], 150)

    def test_no_caller_reapplies_a_floor(self):
        '''调用处不得再 max(..., 500)，否则短延迟会被静默夹回。'''
        source = (ROOT / AUTO_BUILD).read_text(encoding='utf-8')
        offenders = [line for line in source.splitlines()
                     if 'max(int(delay * 1000), 500)' in line]
        self.assertEqual(offenders, [])
        # 延迟只在 _auto_build_values 里算一次，两个调用点直接用毫秒值。
        self.assertEqual(source.count('schedule_build(document, delay_ms)'), 2)


class ReloadTest(unittest.TestCase):
    '''Reload after an external change, using the real scheduling methods.'''

    def setUp(self):
        namespace = {'DocumentSettings': importlib.import_module(
            'setzer.settings.document_settings').DocumentSettings}
        for name in ('_auto_build_values', 'schedule_build_for_reload'):
            setattr(self, name, load_method(AUTO_BUILD, 'AutoBuild', name, namespace))

    def reload(self, document):
        scheduled = []
        obj = Holder()
        obj.workspace = None
        obj.settings = FakeSettings({'auto_build': True, 'auto_build_delay': 2})
        obj._retry_counts = {}
        obj._recheck_counts = {}
        obj._auto_build_values = lambda doc: self._auto_build_values(obj, doc)
        obj.schedule_build = lambda doc, delay_ms: scheduled.append((doc, delay_ms))
        self.schedule_build_for_reload(obj, document)
        return scheduled

    def test_file_without_build_system_is_ignored(self):
        # Editing a .bib does not start a build, so reloading it must not.
        document = SimpleNamespace(
            filename='/p/refs.bib',
            get_filename=lambda: '/p/refs.bib',
            is_buildable_document=lambda: False)
        self.assertEqual(self.reload(document), [])

    def test_restored_tab_without_build_system_uses_the_settings(self):
        # Inactive tabs of a restored session have no build_system yet; this
        # used to raise AttributeError.
        document = SimpleNamespace(
            filename='/p/chapter.tex',
            get_filename=lambda: '/p/chapter.tex',
            is_buildable_document=lambda: True)
        self.assertEqual(self.reload(document), [(document, 2000)])

    def test_latex_document_still_schedules_a_build(self):
        document = Doc(False)
        document.get_filename = lambda: document.filename
        document.is_buildable_document = lambda: True
        self.assertEqual(self.reload(document), [(document, 2000)])


if __name__ == '__main__':
    unittest.main()
