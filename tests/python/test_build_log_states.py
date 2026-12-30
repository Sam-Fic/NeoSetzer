#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from setzer.workspace.build_log import build_log_states as S


def counts(errors=0, warnings=0, badboxes=0):
    return {'errors': errors, 'warnings': warnings, 'badboxes': badboxes}


class ThresholdTest(unittest.TestCase):

    def test_modes(self):
        c = counts(errors=0, warnings=1, badboxes=1)
        self.assertFalse(S.threshold_met(c, 'errors'))
        self.assertTrue(S.threshold_met(c, 'errors_warnings'))
        self.assertTrue(S.threshold_met(c, 'all'))
        self.assertFalse(S.threshold_met(c, 'never'))
        self.assertFalse(S.threshold_met(counts(), 'all'))


class DecideStateTest(unittest.TestCase):

    def decide(self, **kw):
        defaults = dict(state='hidden', auto_shown=False, is_auto=False,
                        counts=counts(errors=1), mode='errors')
        defaults.update(kw)
        return S.decide_state_after_build(**defaults)

    def test_auto_build_peeks_on_threshold(self):
        self.assertEqual(self.decide(is_auto=True), 'peek')

    def test_auto_build_does_not_expand_an_already_peeking_panel(self):
        self.assertIsNone(self.decide(is_auto=True, state='peek'))

    def test_auto_build_respects_never(self):
        self.assertIsNone(self.decide(is_auto=True, mode='never'))

    def test_manual_build_expands(self):
        self.assertEqual(self.decide(), 'expanded')

    def test_manual_build_keeps_expanded(self):
        self.assertIsNone(self.decide(state='expanded'))

    def test_auto_shown_panel_hides_after_success(self):
        self.assertEqual(self.decide(
            auto_shown=True, state='expanded',
            counts=counts(errors=0)), 'hidden')

    def test_auto_shown_warnings_only_panel_stays_under_its_mode(self):
        # issue: 弹出按 threshold_met、收起却按 errors==0，导致
        # errors_warnings/all 档下 warnings/badboxes 命中的面板，下一次
        # 同样命中门槛的构建反而被关掉——表现为逐次构建状态翻转。
        self.assertIsNone(self.decide(
            auto_shown=True, state='expanded',
            counts=counts(warnings=2), mode='errors_warnings'))
        self.assertIsNone(self.decide(
            auto_shown=True, state='expanded',
            counts=counts(badboxes=1), mode='all'))

    def test_auto_shown_peek_stays_for_warnings_only_auto_build(self):
        self.assertIsNone(self.decide(
            auto_shown=True, is_auto=True, state='peek',
            counts=counts(warnings=1), mode='errors_warnings'))

    def test_auto_shown_panel_hides_when_next_build_below_threshold(self):
        self.assertEqual(self.decide(
            auto_shown=True, state='expanded',
            counts=counts(warnings=1), mode='errors'), 'hidden')
        self.assertEqual(self.decide(
            auto_shown=True, state='expanded',
            counts=counts(), mode='all'), 'hidden')

    def test_user_panel_stays_after_success(self):
        self.assertIsNone(self.decide(
            auto_shown=False, state='expanded',
            counts=counts(errors=0)))

    def test_auto_shown_panel_with_errors_does_not_hide(self):
        self.assertIsNone(self.decide(
            auto_shown=True, is_auto=True, state='peek',
            counts=counts(errors=2)))


class HostChoiceTest(unittest.TestCase):

    def choose(self, **kw):
        defaults = dict(is_documents_mode=True, is_presentation=False,
                        has_buildable_document=True, sidebar_visible=False,
                        preview_popped_out=False)
        defaults.update(kw)
        return S.choose_build_log_host(**defaults)

    def test_welcome_and_presentation_suspend(self):
        self.assertIsNone(self.choose(is_documents_mode=False))
        self.assertIsNone(self.choose(is_presentation=True))

    def test_no_buildable_document_suspends(self):
        self.assertIsNone(self.choose(has_buildable_document=False))

    def test_visible_sidebar_uses_preview_column(self):
        # 右栏只剩预览一页（帮助已迁到独立窗口），可见即挂预览列。
        self.assertEqual(self.choose(sidebar_visible=True), 'preview')

    def test_popped_out_preview_uses_editor_column(self):
        self.assertEqual(self.choose(
            sidebar_visible=True,
            preview_popped_out=True), 'editor')

    def test_setting_keeps_it_under_the_editor(self):
        self.assertEqual(self.choose(
            sidebar_visible=True, always_editor=True), 'editor')
        # It does not show the log where there is nothing to build.
        self.assertIsNone(self.choose(
            has_buildable_document=False, always_editor=True))

    def test_closed_sidebar_uses_editor_column(self):
        self.assertEqual(self.choose(sidebar_visible=False), 'editor')


class BudgetTest(unittest.TestCase):

    def test_clamps(self):
        self.assertEqual(S.compute_sheet_budget(0), 160)
        self.assertEqual(S.compute_sheet_budget(200), 160)
        self.assertEqual(S.compute_sheet_budget(2000), 800)
        self.assertEqual(S.compute_sheet_budget(800), 560)


if __name__ == '__main__':
    unittest.main()
