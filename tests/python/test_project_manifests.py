#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''防止测试与翻译源文件清单漏注册（纯文本检查，不构造 GTK）。'''

import ast
import html
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def pot_msgids(path):
    '''提取 POT 中的 msgid/msgid_plural，忽略行号、时间戳等非语义差异。'''
    entries = set()
    current = []
    section = None
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.startswith('msgid '):
            current = [ast.literal_eval(line[6:].strip())]
            section = 'msgid'
        elif line.startswith('msgid_plural '):
            entries.add(''.join(current))
            current = [ast.literal_eval(line[13:].strip())]
            section = 'msgid_plural'
        elif line.startswith('msgstr'):
            if current:
                entries.add(''.join(current))
            current = []
            section = None
        elif line.startswith('"') and section in ('msgid', 'msgid_plural'):
            current.append(ast.literal_eval(line.strip()))
        elif line and not line.startswith('#'):
            section = None
    return entries


def normalize_msgid(msgid):
    '''gettext 版本对 Unicode 转义与 XML 实体的解码不一致，按语义文本比较。'''
    msgid = html.unescape(msgid)
    return re.sub(r'\\u([0-9a-fA-F]{4})',
                  lambda match: chr(int(match.group(1), 16)), msgid)


def normalized_msgids(path):
    return {normalize_msgid(msgid) for msgid in pot_msgids(path)}


class TestProjectManifests(unittest.TestCase):

    def test_every_test_file_is_registered_in_meson(self):
        build_file = (ROOT / 'tests/python/meson.build').read_text(encoding='utf-8')
        registered = set(re.findall(
            r"\['(test_[^']+)', '(test_[^']+\.py)'\]", build_file))
        registered_files = {filename for test_name, filename in registered}
        test_files = {path.name for path in (ROOT / 'tests/python').glob('test_*.py')}

        # 本文件也必须出现在注册表中；先比较再由同一条目覆盖。
        self.assertEqual(test_files - registered_files, set(),
                         '未注册的测试文件；请加入 tests/python/meson.build')
        self.assertEqual(registered_files - test_files, set(),
                         'meson 注册了不存在的测试文件')

        for test_name, filename in registered:
            self.assertEqual(test_name, filename[:-3],
                             'Meson 测试名应与文件名一致: ' + filename)

        # discover 方式直接运行时不会读 Meson，这里兜底检查本文件。
        self.assertIn('test_project_manifests.py', test_files)

    def test_potfiles_covers_all_python_sources(self):
        potfiles = (ROOT / 'po/POTFILES').read_text(encoding='utf-8').splitlines()
        listed = {line[2:] for line in potfiles if line.startswith('./setzer/')}
        sources = {str(path.relative_to(ROOT))
                   for path in (ROOT / 'setzer').rglob('*.py')}
        self.assertEqual(sources - listed, set(),
                         'POTFILES 缺少 Python 源文件；运行 po/generate-potfiles.sh')
        self.assertEqual(listed - sources, set(),
                         'POTFILES 包含不存在的 Python 源文件；重新生成 POTFILES')

    def test_only_package_descriptions_are_extracted_from_latexdb(self):
        update_script = (ROOT / 'po/update-pot.sh').read_text(encoding='utf-8')
        self.assertIn('data/resources/latexdb/packages/general.xml', update_script)
        self.assertNotIn('latexdb/*/*.xml', update_script)
        self.assertNotIn('languages/languages.xml', update_script)

    @unittest.skipUnless(shutil.which('xgettext') and shutil.which('msgcat'),
                         'xgettext and msgcat are required')
    def test_pot_contains_current_source_strings(self):
        version_match = re.search(
            r"^  version: '([^']+)'",
            (ROOT / 'meson.build').read_text(encoding='utf-8'), re.MULTILINE)
        self.assertIsNotNone(version_match)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            common = [
                '--from-code=UTF-8', '--package-name=NeoSetzer',
                '--package-version=' + version_match.group(1),
                '--msgid-bugs-address=https://github.com/Sam-Fic/NeoSetzer/issues',
            ]
            sources_pot = tmp_path / 'sources.pot'
            sources_command = [
                'xgettext', *common,
                '--files-from=po/POTFILES', '--directory=' + str(ROOT),
                '--keyword=_', '--keyword=_ngettext:1,2',
                '--output=' + str(sources_pot),
            ]
            result = subprocess.run(sources_command, cwd=ROOT,
                                     capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

            xml_pot = tmp_path / 'latexdb.pot'
            xml_command = [
                'xgettext', *common,
                '--its=po/setzer.its',
                'data/resources/latexdb/packages/general.xml',
                '--output=' + str(xml_pot),
            ]
            result = subprocess.run(xml_command, cwd=ROOT,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

            generated = tmp_path / 'setzer.pot'
            result = subprocess.run(
                ['msgcat', str(sources_pot), str(xml_pot),
                 '--output-file=' + str(generated)],
                cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = normalized_msgids(generated)
            committed = normalized_msgids(ROOT / 'po/setzer.pot')
            self.assertEqual(expected - committed, set(),
                             'setzer.pot 缺少当前源字符串；运行 po/update-pot.sh')
            self.assertEqual(committed - expected, set(),
                             'setzer.pot 含已不存在的字符串；运行 po/update-pot.sh')


if __name__ == '__main__':
    unittest.main()
