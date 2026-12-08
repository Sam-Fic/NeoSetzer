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
                        is_phitex_live=False, counts=counts(errors=1),
                        mode='errors')
        defaults.update(kw)
        return S.decide_state_after_build(**defaults)

    def test_phitex_live_auto_never_touches_panel(self):
        self.assertIsNone(self.decide(
            is_auto=True, is_phitex_live=True, auto_shown=True,
            state='expanded', counts=counts(errors=0)))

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
                        visible_child_name='preview', preview_popped_out=False)
        defaults.update(kw)
        return S.choose_build_log_host(**defaults)

    def test_welcome_and_presentation_suspend(self):
        self.assertIsNone(self.choose(is_documents_mode=False))
        self.assertIsNone(self.choose(is_presentation=True))

    def test_no_buildable_document_suspends(self):
        self.assertIsNone(self.choose(has_buildable_document=False))

    def test_preview_page_uses_preview_column(self):
        self.assertEqual(self.choose(
            sidebar_visible=True, visible_child_name='preview'), 'preview')

    def test_help_page_uses_editor_column(self):
        self.assertEqual(self.choose(
            sidebar_visible=True, visible_child_name='help'), 'editor')

    def test_popped_out_preview_uses_editor_column(self):
        self.assertEqual(self.choose(
            sidebar_visible=True, visible_child_name='preview',
            preview_popped_out=True), 'editor')

    def test_closed_sidebar_uses_editor_column(self):
        self.assertEqual(self.choose(sidebar_visible=False), 'editor')


class BudgetTest(unittest.TestCase):

    def test_clamps(self):
        self.assertEqual(S.compute_sheet_budget(0), 160)
        self.assertEqual(S.compute_sheet_budget(200), 160)
        self.assertEqual(S.compute_sheet_budget(2000), 520)
        self.assertEqual(S.compute_sheet_budget(800), 360)


if __name__ == '__main__':
    unittest.main()
