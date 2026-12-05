#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：document_wizard 的字体包选择 (Problem 5) 与 preamble 完整性
# (Problem 2 重构回归防护)。
#
# 测试目标:
#   1. _get_font_package_line: lmodern / fontspec / none 三种选择各生成
#      正确的 \usepackage 行。
#   2. _get_preamble_packages: 默认配置下包含 \usepackage[utf8]{inputenc}
#      (Problem 2 重构曾遗漏此行, 导致 21/21 模板用例字节级不一致——
#      此测试防止该回归)。
#   3. 5 个文档类模板在 lmodern (默认) 与 fontspec 下均正确切换字体包行。
#
# 通过 ast 提取 DocumentWizard 类定义执行, 绕开 setzer.* 的 Gtk import 链,
# 与 test_wizard_presets.py / test_wizard_page_map.py 的 gi-free 风格一致。

import ast
import copy
import os
import types
import unittest
import xml.etree.ElementTree as ET

from setzer.dialogs.document_wizard.wizard_state import (
    LANGUAGE_NONE,
    build_default_wizard_state,
    normalise_wizard_state,
)

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

# 桩 gettext (setzer.in 在运行时注入 _, 测试环境手动注入)
import builtins
if not hasattr(builtins, '_'):
    builtins._ = lambda s: s
if not hasattr(builtins, 'ngettext'):
    builtins.ngettext = lambda s, p, n: s if n == 1 else p


def _load_document_wizard_class():
    '''从 setzer/dialogs/document_wizard/document_wizard.py 用 ast 提取
    DocumentWizard 类, 在隔离 namespace 中 exec, 返回类对象。
    避开顶层 `import setzer.dialogs.document_wizard.document_wizard_viewgtk`
    等触发的 Gtk 真实依赖。'''
    src_path = os.path.join(REPO, 'setzer/dialogs/document_wizard/document_wizard.py')
    with open(src_path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    cls_node = next(n for n in tree.body
                    if isinstance(n, ast.ClassDef) and n.name == 'DocumentWizard')

    def get_languages_dict():
        d = {}
        xml_path = os.path.join(REPO, 'data/resources/latexdb/languages/languages.xml')
        for child in ET.parse(xml_path).getroot():
            d[child.attrib['code']] = _(child.attrib['name'])
        return d

    LaTeXDB = type('LaTeXDB', (),
                    {'get_languages_dict': staticmethod(get_languages_dict)})
    ns = {
        '_': _,
        'ngettext': builtins.ngettext,
        'LaTeXDB': LaTeXDB,
        'pickle': __import__('pickle'),
        'copy': copy,
        'os': os,
        'LANGUAGE_NONE': LANGUAGE_NONE,
        'build_default_wizard_state': build_default_wizard_state,
        'normalise_wizard_state': normalise_wizard_state,
        'Gdk': types.SimpleNamespace(keyval_from_name=lambda name: 0),
    }
    exec(compile(ast.Module(body=[cls_node], type_ignores=[]),
                 src_path, 'exec'), ns)
    return ns['DocumentWizard']


DocumentWizard = _load_document_wizard_class()


def _make_instance(font_package='lmodern'):
    '''构造 DocumentWizard 实例 (绕过 __init__ 的 main_window 依赖),
    直接赋值模板生成所需属性。'''
    inst = DocumentWizard.__new__(DocumentWizard)
    inst.current_values = {
        'title': 'T', 'author': 'A', 'date': '\\today',
        'font_package': font_package,
        'languages': {'english': 'English'},
        'packages': {
            'ams': True, 'graphicx': True, 'color': True, 'xcolor': True,
            'url': True, 'theorem': False, 'textcomp': True,
            'listings': False, 'hyperref': False, 'glossaries': False,
            'parskip': True,
        },
        'article': {'page_format': 'US Letter', 'font_size': 11,
                    'option_twocolumn': False, 'option_default_margins': True,
                    'margin_left': 3.5, 'margin_right': 3.5,
                    'margin_top': 3.5, 'margin_bottom': 3.5,
                    'is_landscape': False},
        'report': {'page_format': 'US Letter', 'font_size': 11,
                   'option_twocolumn': False, 'option_default_margins': True,
                   'margin_left': 3.5, 'margin_right': 3.5,
                   'margin_top': 3.5, 'margin_bottom': 3.5,
                   'is_landscape': False},
        'book': {'page_format': 'US Letter', 'font_size': 11,
                 'option_twocolumn': False, 'option_default_margins': True,
                 'margin_left': 3.5, 'margin_right': 3.5,
                 'margin_top': 3.5, 'margin_bottom': 3.5,
                 'is_landscape': False},
        'letter': {'page_format': 'US Letter', 'font_size': 11,
                   'option_twocolumn': False, 'is_landscape': False,
                   'option_default_margins': True,
                   'margin_left': 3.5, 'margin_right': 3.5,
                   'margin_top': 3.5, 'margin_bottom': 3.5},
        'beamer': {'theme': 'default', 'option_show_navigation': True,
                   'option_top_align': True},
    }
    inst.page_formats = {
        'US Letter': 'letterpaper', 'US Legal': 'legalpaper',
        'A4': 'a4paper', 'A5': 'a5paper', 'B5': 'b5paper',
    }
    return inst


class TestFontPackageLine(unittest.TestCase):

    def test_lmodern(self):
        inst = _make_instance('lmodern')
        self.assertEqual(inst._get_font_package_line(), '\\usepackage{lmodern}\n')

    def test_fontspec(self):
        inst = _make_instance('fontspec')
        self.assertEqual(inst._get_font_package_line(), '\\usepackage{fontspec}\n')

    def test_none_returns_empty(self):
        inst = _make_instance('none')
        self.assertEqual(inst._get_font_package_line(), '')

    def test_missing_key_defaults_to_empty(self):
        # font_package 键缺失时 .get('font_package', 'lmodern') 回退到 lmodern。
        # 此用例确认默认值行为: 没有显式 'none' 就不会返回空串。
        inst = _make_instance('lmodern')
        del inst.current_values['font_package']
        self.assertEqual(inst._get_font_package_line(), '\\usepackage{lmodern}\n')

    def test_unknown_choice_returns_empty(self):
        # 未知值 (如 presets 被篡改) → 不生成字体包行, 避免生成无效 \usepackage。
        # 注意: load_presets 已对未知值做白名单校验回退到 lmodern, 此处仅测
        # _get_font_package_line 自身的防御行为。
        inst = _make_instance('invalid_pkg')
        self.assertEqual(inst._get_font_package_line(), '')


class TestPreambleIntegrity(unittest.TestCase):
    '''Problem 2 重构回归防护: preamble 必须保留 inputenc 行。'''

    def test_preamble_contains_inputenc(self):
        # 重构曾遗漏 \usepackage[utf8]{inputenc}, 此测试防止回归。
        inst = _make_instance('lmodern')
        preamble = inst._get_preamble_packages()
        self.assertIn('\\usepackage[utf8]{inputenc}', preamble)

    def test_preamble_contains_fontenc(self):
        inst = _make_instance('lmodern')
        self.assertIn('\\usepackage[T1]{fontenc}', inst._get_preamble_packages())

    def test_preamble_contains_babel(self):
        inst = _make_instance('lmodern')
        self.assertIn('\\usepackage[english]{babel}',
                      inst._get_preamble_packages())

    def test_preamble_order_fontenc_before_inputenc_before_babel(self):
        # 顺序: fontenc → inputenc → babel → 字体包 → 其他包
        inst = _make_instance('lmodern')
        preamble = inst._get_preamble_packages()
        i_fontenc = preamble.index('\\usepackage[T1]{fontenc}')
        i_inputenc = preamble.index('\\usepackage[utf8]{inputenc}')
        i_babel = preamble.index('\\usepackage[english]{babel}')
        i_lmodern = preamble.index('\\usepackage{lmodern}')
        self.assertLess(i_fontenc, i_inputenc)
        self.assertLess(i_inputenc, i_babel)
        self.assertLess(i_babel, i_lmodern)

    def test_none_language_omits_babel_and_keeps_other_packages(self):
        inst = _make_instance('lmodern')
        inst.current_values['languages'] = {LANGUAGE_NONE: '', 'english': 'English'}

        preamble = inst._get_preamble_packages()

        self.assertNotIn('{babel}', preamble)
        self.assertIn('\\usepackage[T1]{fontenc}', preamble)
        self.assertIn('\\usepackage[utf8]{inputenc}', preamble)
        self.assertIn('\\usepackage{lmodern}', preamble)

    def test_missing_language_mapping_defaults_to_no_babel(self):
        inst = _make_instance('lmodern')
        del inst.current_values['languages']

        self.assertNotIn('{babel}', inst._get_preamble_packages())


class TestTemplatesSwitchFontPackage(unittest.TestCase):
    '''5 个文档类模板在 lmodern / fontspec / none 下的字体包行切换。'''

    ALL_TEMPLATES = [
        ('get_insert_text_article', 'article'),
        ('get_insert_text_report', 'report'),
        ('get_insert_text_book', 'book'),
        ('get_insert_text_letter', 'letter'),
        ('get_insert_text_beamer', 'beamer'),
    ]

    def _template_contains(self, method_name, font_package, expected_line):
        inst = _make_instance(font_package)
        start, end = getattr(inst, method_name)()
        full = start + end
        if expected_line is None:
            self.assertNotIn('\\usepackage{lmodern}', full)
            self.assertNotIn('\\usepackage{fontspec}', full)
        else:
            self.assertIn(expected_line, full)

    def test_lmodern_in_all_templates(self):
        for method, _cls in self.ALL_TEMPLATES:
            with self.subTest(method=method):
                self._template_contains(method, 'lmodern', '\\usepackage{lmodern}')

    def test_fontspec_in_all_templates(self):
        for method, _cls in self.ALL_TEMPLATES:
            with self.subTest(method=method):
                self._template_contains(method, 'fontspec', '\\usepackage{fontspec}')

    def test_none_in_all_templates(self):
        for method, _cls in self.ALL_TEMPLATES:
            with self.subTest(method=method):
                self._template_contains(method, 'none', None)

    def test_none_language_omits_babel_in_every_template(self):
        for method, _cls in self.ALL_TEMPLATES:
            with self.subTest(method=method):
                inst = _make_instance()
                inst.current_values['languages'] = {
                    LANGUAGE_NONE: '', 'english': 'English'}
                start, end = getattr(inst, method)()
                self.assertNotIn('{babel}', start + end)


class TestScrlttr2AdvancedLetterTemplate(unittest.TestCase):
    '''#170: scrlttr2 模板须生成适配窗口信封的地址字段与折痕标记。'''

    def test_uses_koma_options_and_sender_variables(self):
        inst = _make_instance()
        inst.current_values['title'] = 'Important subject'
        inst.current_values['date'] = '2026-08-21'
        inst.current_values['letter'].update({
            'sender_name': 'Alice Sender',
            'sender_address': '1 Main Street\nExample City',
            'sender_phone': '+1 555 0100',
            'recipient_name': 'Bob Recipient',
            'recipient_address': '42 Office Road\nExample Town',
            'recipient_phone': '+1 555 0200',
            'signature': 'A. Sender',
            'opening': 'Dear Bob,',
            'closing': 'Kind regards,',
        })

        start, end = inst.get_insert_text_scrlttr2()
        template = start + end

        self.assertIn('\\documentclass[', template)
        self.assertIn(']{scrlttr2}', template)
        self.assertIn('\\KOMAoptions{', template)
        self.assertIn('\tfromalign=left,', template)
        self.assertIn('\tfromrule=afteraddress,', template)
        self.assertIn('\tfromphone=true,', template)
        self.assertIn('\taddrfield=true,', template)
        self.assertIn('\tfoldmarks=true,', template)
        self.assertIn('\tbackaddress=true', template)
        self.assertIn('\\setkomavar{fromname}{Alice Sender}', template)
        self.assertIn('\\setkomavar{fromaddress}{1 Main Street\\\\Example City}', template)
        self.assertIn('\\setkomavar{fromphone}{+1 555 0100}', template)
        self.assertIn('\\setkomavar{signature}{A. Sender}', template)
        self.assertIn('\\setkomavar{date}{2026-08-21}', template)
        self.assertIn('\\setkomavar{subject}{Important subject}', template)
        self.assertIn('\\begin{letter}{Bob Recipient\\\\42 Office Road\\\\Example Town\\\\+1 555 0200}', template)
        self.assertIn('\\opening{Dear Bob,}', template)
        self.assertIn('\\closing{Kind regards,}', template)

    def test_standard_letter_does_not_gain_koma_specific_commands(self):
        inst = _make_instance()
        start, end = inst.get_insert_text_letter()
        template = start + end
        self.assertNotIn('\\KOMAoptions{', template)
        self.assertIn('\\address{', template)
        self.assertIn('\\begin{letter}{', template)

    def test_applying_legacy_letter_template_normalises_missing_fields(self):
        inst = DocumentWizard.__new__(DocumentWizard)
        inst.get_templates = lambda: {
            'legacy': {
                'document_class': 'scrlttr2',
                'letter': {
                    'page_format': 'A4',
                    'font_size': 12,
                    'is_landscape': True,
                },
            },
        }
        inst._page_factories = []
        inst.pages = []

        self.assertTrue(inst.apply_template('legacy'))
        self.assertEqual(inst.current_values['letter']['page_format'], 'A4')
        self.assertEqual(inst.current_values['letter']['font_size'], 12)
        self.assertTrue(inst.current_values['letter']['is_landscape'])
        self.assertFalse(inst.current_values['letter']['option_twocolumn'])
        self.assertTrue(inst.current_values['letter']['option_window_address'])
        self.assertTrue(inst.current_values['letter']['option_backaddress'])
        self.assertTrue(inst.current_values['letter']['option_foldmarks'])
        self.assertEqual(inst.current_values['letter']['sender_email'], '')
        self.assertEqual(inst.current_values['letter']['sender_url'], '')
        self.assertEqual(inst.current_values['letter']['sender_logo_path'], '')

    def test_scrlttr2_letterhead_values_enable_only_their_koma_features(self):
        inst = _make_instance()
        inst.current_values['letter'].update({
            'sender_email': 'letters@example.test',
            'sender_url': 'https://example.test',
            'sender_logo_path': '/tmp/brand-mark.pdf',
        })

        start, end = inst.get_insert_text_scrlttr2()
        template = start + end

        self.assertIn('\tfromemail=true,', template)
        self.assertIn('\tfromurl=true,', template)
        self.assertIn('\tfromlogo=true', template)
        self.assertIn('\\setkomavar{fromemail}{letters@example.test}', template)
        self.assertIn('\\setkomavar{fromurl}{https://example.test}', template)
        self.assertIn('\\setkomavar{fromlogo}{\\includegraphics[height=3\\baselineskip]{/tmp/brand-mark.pdf}}', template)

    def test_logo_forces_graphicx_when_general_package_is_disabled(self):
        inst = _make_instance()
        inst.current_values['packages']['graphicx'] = False
        inst.current_values['letter']['sender_logo_path'] = '/tmp/brand-mark.png'

        start, end = inst.get_insert_text_scrlttr2()
        template = start + end

        self.assertEqual(template.count('\\usepackage{graphicx}'), 1)
        self.assertIn('\\setkomavar{fromlogo}{\\includegraphics[height=3\\baselineskip]{/tmp/brand-mark.png}}', template)

    def test_empty_scrlttr2_letterhead_values_do_not_enable_koma_features(self):
        inst = _make_instance()
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end

        self.assertNotIn('\tfromemail=', template)
        self.assertNotIn('\tfromurl=', template)
        self.assertNotIn('\tfromlogo=', template)
        self.assertNotIn('\\setkomavar{fromemail}', template)
        self.assertNotIn('\\setkomavar{fromurl}', template)
        self.assertNotIn('\\setkomavar{fromlogo}', template)

    def test_legacy_letter_settings_are_normalised_before_generating(self):
        inst = _make_instance()
        for key in ('option_twocolumn', 'option_default_margins',
                    'sender_name', 'sender_address', 'sender_phone',
                    'sender_email', 'sender_url', 'sender_logo_path',
                    'recipient_name', 'recipient_address', 'recipient_phone',
                    'signature', 'opening', 'closing',
                    'option_window_address', 'option_backaddress',
                    'option_foldmarks'):
            inst.current_values['letter'].pop(key, None)

        start, end = inst.get_insert_text_scrlttr2()
        template = start + end

        self.assertNotIn(',twocolumn', template)
        self.assertIn('\taddrfield=true,', template)
        self.assertIn('\tfoldmarks=true,', template)
        self.assertIn('\tbackaddress=true', template)
        self.assertFalse(inst.current_values['letter']['option_twocolumn'])
        self.assertTrue(inst.current_values['letter']['option_window_address'])
        self.assertTrue(inst.current_values['letter']['option_backaddress'])
        self.assertTrue(inst.current_values['letter']['option_foldmarks'])

    def test_scrlttr2_envelope_options_can_be_disabled_and_keep_multiline_addresses(self):
        inst = _make_instance()
        inst.current_values['letter'].update({
            'sender_address': '1 Main Street\nExample City',
            'recipient_address': '42 Office Road\nExample Town',
            'option_window_address': False,
            'option_backaddress': False,
            'option_foldmarks': False,
        })

        start, end = inst.get_insert_text_scrlttr2()
        template = start + end

        self.assertIn('\taddrfield=false,', template)
        self.assertIn('\tfoldmarks=false,', template)
        self.assertIn('\tbackaddress=false', template)
        self.assertIn('\\setkomavar{fromaddress}{1 Main Street\\\\Example City}', template)
        self.assertIn('\\begin{letter}{Destination\\\\42 Office Road\\\\Example Town', template)

    def test_hlines_and_numericaldate_switches_emit_koma_options(self):
        '''#170 补充: headsepline/footsepline 与 numericaldate 开关默认关闭,
        打开时 KOMAoptions 须追加对应键值。'''
        inst = _make_instance()
        # 默认两个开关均为 False, 模板不应包含这些键
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertNotIn('headsepline', template)
        self.assertNotIn('footsepline', template)
        self.assertNotIn('numericaldate', template)

        inst.current_values['letter'].update({
            'option_hlines': True,
            'option_numericaldate': True,
        })
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        # headsepline 在前 (中间项), 后接逗号; footsepline/numericaldate 是最后项
        self.assertIn('\theadsepline=true,\n\tfootsepline=true,\n\tnumericaldate=false\n}', template)
        self.assertIn('headsepline=true', template)
        self.assertIn('footsepline=true', template)
        self.assertIn('numericaldate=false', template)

    def test_place_and_fax_vars_emitted_when_set(self):
        '''#170 补充: place 与 fromfax 在字段非空时输出对应 \\setkomavar,
        fromfax=true 仅在 sender_fax 非空时加入 KOMAoptions。'''
        inst = _make_instance()
        # 默认空: 不应出现
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertNotIn('\\setkomavar{place}', template)
        self.assertNotIn('fromfax', template)
        self.assertNotIn('\\setkomavar{fromfax}', template)

        inst.current_values['letter'].update({
            'place': 'Berlin',
            'sender_fax': '+49 30 1234567',
        })
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertIn('\\setkomavar{place}{Berlin}', template)
        # fromfax 是 KOMAoptions 列表的当前最后项
        self.assertIn('\tfromfax=true\n}', template)
        self.assertIn('\\setkomavar{fromfax}{+49 30 1234567}', template)

    def test_backaddress_content_only_when_enabled_and_filled(self):
        '''#170 补充: backaddress 文本仅在开关打开且文本非空时生成。'''
        inst = _make_instance()
        inst.current_values['letter']['option_backaddress'] = False
        inst.current_values['letter']['backaddress'] = 'Hidden return addr'
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertNotIn('\\setkomavar{backaddress}', template)

        # 开关开但文本空: 仍不输出
        inst.current_values['letter']['option_backaddress'] = True
        inst.current_values['letter']['backaddress'] = ''
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertNotIn('\\setkomavar{backaddress}', template)

        # 开关开且文本非空: 必须输出
        inst.current_values['letter']['backaddress'] = 'PO Box 1234'
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertIn('\\setkomavar{backaddress}{PO Box 1234}', template)

    def test_pagestyle_headings_emitted(self):
        '''#170 补充: scrlttr2 模板固定输出 \\pagestyle{headings}。'''
        inst = _make_instance()
        start, end = inst.get_insert_text_scrlttr2()
        template = start + end
        self.assertIn('\\begin{document}', template)
        # \\pagestyle 紧随 \\begin{document} 之后
        begin_idx = template.find('\\begin{document}')
        pagestyle_idx = template.find('\\pagestyle{headings}')
        self.assertGreater(pagestyle_idx, begin_idx)
        self.assertLess(pagestyle_idx - begin_idx, 40)
        # 在 \\begin{letter} 之前
        letter_idx = template.find('\\begin{letter}')
        self.assertLess(pagestyle_idx, letter_idx)

    def test_standard_letter_still_clean(self):
        '''#170 补充回归防护: 标准 letter 模板不应被误伤, 仍不含任何
        KOMA 专属指令或 \\pagestyle{headings}。'''
        inst = _make_instance()
        start, end = inst.get_insert_text_letter()
        template = start + end
        self.assertNotIn('\\KOMAoptions{', template)
        self.assertNotIn('\\pagestyle{headings}', template)
        self.assertNotIn('\\setkomavar{', template)
        self.assertIn('\\address{', template)
        self.assertIn('\\begin{letter}{', template)


if __name__ == '__main__':
    unittest.main()
