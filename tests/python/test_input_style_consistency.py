#!/usr/bin/env python3
# coding: utf-8
# SPDX-License-Identifier: GPL-3.0-or-later
"""全局输入框外观统一（ui-guidelines §4.1）的静态规则测试（gi-free）。"""

import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STYLE_CSS = os.path.join(REPO, 'data/resources/style_gtk.css')
TEXT_INPUT_CARD = os.path.join(REPO, 'setzer/helpers/text_input_card.py')
UI_GUIDELINES = os.path.join(REPO, 'docs/ui-guidelines.md')


def _read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def _strip_comments(css):
    return re.sub(r'/\*.*?\*/', '', css, flags=re.S)


class InputStyleConsistencyTest(unittest.TestCase):

    def setUp(self):
        self.css = _strip_comments(_read(STYLE_CSS))
        self.card_src = _read(TEXT_INPUT_CARD)

    def test_global_entry_variables_defined_and_match_libadwaita_formula(self):
        self.assertIn('--setzer-entry-fill:', self.css)
        self.assertIn('--setzer-entry-focus-ring:', self.css)
        self.assertIn(
            '--setzer-entry-fill: color-mix(in srgb, currentColor 10%, transparent);',
            self.css)
        self.assertIn(
            '--setzer-entry-focus-ring: color-mix(in srgb, var(--accent-color, @accent_color) 50%, transparent);',
            self.css)

    def test_all_custom_input_frames_use_shared_entry_tokens(self):
        # 多行输入入口与 Git commit message 必须引用 --setzer-entry-*，
        # 不得退回旧的 @setzer_input_fill（6%）或 @setzer_focus_ring（60%）。
        self.assertIn('var(--setzer-entry-fill', self.card_src)
        self.assertIn('var(--setzer-entry-focus-ring', self.card_src)
        self.assertNotIn('background-color: @setzer_input_fill', self.card_src)
        self.assertNotIn('box-shadow: inset 0 0 0 2px @setzer_focus_ring', self.card_src)

        m = re.search(r'scrolledwindow\.git-commit-message\s*\{([^}]*)\}', self.css)
        self.assertIsNotNone(m)
        self.assertIn('var(--setzer-entry-fill)', m.group(1))
        self.assertIn('border-radius: 9px;', m.group(1))

        m_focus = re.search(
            r'scrolledwindow\.git-commit-message:focus-within\s*\{([^}]*)\}', self.css)
        self.assertIsNotNone(m_focus)
        self.assertIn('var(--setzer-entry-focus-ring)', m_focus.group(1))

        # 胶囊内嵌输入框同样统一聚焦环颜色。
        for selector in ('.preview-page-entry:focus-within',
                         '.preview-search-entry:focus-within'):
            m_cap = re.search(re.escape(selector) + r'\s*\{([^}]*)\}', self.css)
            self.assertIsNotNone(m_cap, selector)
            self.assertIn('var(--setzer-entry-focus-ring)', m_cap.group(1))

    def test_multiline_input_card_uses_9px_radius_and_paints_on_scroller(self):
        # 圆角必须对齐 Gtk.Entry 的 9px，不能退回 12px 卡片圆角。
        m_card = re.search(r'scrolledwindow\.setzer-text-input-scroll\s*\{([^}]*)\}', self.card_src)
        self.assertIsNotNone(m_card)
        self.assertIn('border-radius: 9px;', m_card.group(1))
        # 内层 TextView 背景透明，避免直角背景盖住外层 ScrolledWindow 的圆角。
        self.assertIn('scrolledwindow.setzer-text-input-scroll textview > text', self.card_src)
        self.assertIn('scrolled.set_overflow(Gtk.Overflow.HIDDEN)', self.card_src)
        self.assertIn('text_margin=9', self.card_src)

    def test_inner_textview_never_paints_second_focus_ring(self):
        # 内层 TextView 不得挂带 :focus 绘制规则的外观类或自写 box-shadow，
        # 聚焦环只能由外层 .setzer-text-input-scroll:focus-within 画一圈。
        self.assertNotIn('textview.setzer-text-input', self.card_src)
        self.assertNotIn('style_text_input', self.card_src)
        self.assertNotIn('text_view.add_css_class', self.card_src)
        focus_rules = re.findall(
            r'([^{}]*:focus(?:-within)?\s*\{[^}]*\})', self.card_src)
        self.assertTrue(focus_rules)
        for rule in focus_rules:
            self.assertTrue(
                rule.strip().startswith('scrolledwindow.setzer-text-input-scroll:focus-within'),
                rule)

        bib_src = _read(os.path.join(
            REPO, 'setzer/dialogs/bibliography_manager/bibliography_manager.py'))
        self.assertIn('create_text_input_card(', bib_src)
        self.assertNotIn('style_text_input(', bib_src)

    def test_guidelines_documents_global_input_rule(self):
        doc = _read(UI_GUIDELINES)
        self.assertIn('全局统一口径', doc)
        self.assertIn('--setzer-entry-fill', doc)
        self.assertIn('--setzer-entry-focus-ring', doc)
        self.assertIn('9px', doc)


if __name__ == '__main__':
    unittest.main()
