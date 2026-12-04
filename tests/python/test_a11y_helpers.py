#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''setzer.helpers.a11y 的无界面测试（不依赖 GTK）。

重点回归两件事：
1. update_property / update_state 必须把属性与值都包成序列——单值形式在
   GTK 4 会抛 TypeError，曾被 except 吞掉导致 LEVEL / 展开状态 / 符号名
   从来没生效；
2. Adw.Toggle 是 model 不是 Widget：label_toggle_group 要把名称落到
   ToggleGroup 内部的按钮子件上，并跳过同级的 Gtk.Separator。
'''

import unittest

from setzer.helpers import a11y


class FakeWidget:
    '''最小控件替身：记录 update_property / update_state 收到的序列。'''

    def __init__(self, label=None):
        self.label = label
        self.properties = []
        self.states = []
        self._next = None

    def get_label(self):
        return self.label

    def update_property(self, props, values):
        self.properties.append((list(props), list(values)))

    def update_state(self, states, values):
        self.states.append((list(states), list(values)))

    def get_next_sibling(self):
        return self._next


class FakeSeparator:
    '''Gtk.Separator 替身：有 update_property 但没有 get_label。'''

    def __init__(self):
        self.properties = []
        self._next = None

    def update_property(self, props, values):
        self.properties.append((list(props), list(values)))

    def get_next_sibling(self):
        return self._next


class FakeToggle:
    def __init__(self, label=None, tooltip=None):
        self.label = label
        self.tooltip = tooltip

    def get_label(self):
        return self.label

    def get_tooltip(self):
        return self.tooltip


class FakeGroup:
    '''Adw.ToggleGroup 替身：子件顺序 = separator, button, separator, ...'''

    def __init__(self, toggles, separators=True):
        self.toggles = toggles
        children = []
        for toggle in toggles:
            if separators:
                children.append(FakeSeparator())
            children.append(FakeWidget(label=toggle.label))
        for current, nxt in zip(children, children[1:]):
            current._next = nxt
        self._first = children[0] if children else None

    def get_n_toggles(self):
        return len(self.toggles)

    def get_toggle(self, index):
        return self.toggles[index]

    def get_first_child(self):
        return self._first


class A11yHelpersTestCase(unittest.TestCase):

    def setUp(self):
        a11y.reset_cache()
        # 注入假的 LABEL 枚举，避免测试依赖 GTK。
        a11y._LABEL_PROPERTY = 'LABEL'
        a11y._PROPERTY_RESOLVED = True
        self.addCleanup(a11y.reset_cache)

    def widgets(self, group):
        out = []
        child = group.get_first_child()
        while child is not None:
            out.append(child)
            child = child.get_next_sibling()
        return out


class TestUpdateProperty(A11yHelpersTestCase):

    def test_property_is_passed_as_two_sequences(self):
        widget = FakeWidget()
        self.assertTrue(a11y.update_property(widget, 'LEVEL', 2))
        self.assertEqual(widget.properties, [(['LEVEL'], [2])])

    def test_state_is_passed_as_two_sequences(self):
        widget = FakeWidget()
        self.assertTrue(a11y.update_state(widget, 'EXPANDED', True))
        self.assertEqual(widget.states, [(['EXPANDED'], [True])])

    def test_none_property_is_ignored(self):
        widget = FakeWidget()
        self.assertFalse(a11y.update_property(widget, None, 1))
        self.assertEqual(widget.properties, [])

    def test_widget_without_api_is_tolerated(self):
        '''Adw.Toggle model 没有 update_property，不能崩。'''
        class Model:
            pass
        self.assertFalse(a11y.update_property(Model(), 'LABEL', 'x'))

    def test_api_failure_returns_false(self):
        class Broken(FakeWidget):
            def update_property(self, props, values):
                raise TypeError('broken binding')
        self.assertFalse(a11y.update_property(Broken(), 'LABEL', 'x'))


class TestLabelWidget(A11yHelpersTestCase):

    def test_sets_label(self):
        widget = FakeWidget()
        self.assertTrue(a11y.label_widget(widget, 'Insert \\alpha'))
        self.assertEqual(widget.properties, [(['LABEL'], ['Insert \\alpha'])])

    def test_empty_text_is_ignored(self):
        widget = FakeWidget()
        self.assertFalse(a11y.label_widget(widget, ''))
        self.assertEqual(widget.properties, [])


class TestLabelToggleGroup(A11yHelpersTestCase):

    def test_labels_buttons_and_skips_separators(self):
        group = FakeGroup([
            FakeToggle(tooltip='Full PDF preview'),
            FakeToggle(label='Full'),
            FakeToggle(tooltip='Switch to Help'),
        ])
        self.assertEqual(a11y.label_toggle_group(group), 3)
        widgets = self.widgets(group)
        buttons = [w for w in widgets if not isinstance(w, FakeSeparator)]
        separators = [w for w in widgets if isinstance(w, FakeSeparator)]
        self.assertEqual(
            [b.properties[0] for b in buttons],
            [(['LABEL'], ['Full PDF preview']),
             (['LABEL'], ['Full']),
             (['LABEL'], ['Switch to Help'])])
        self.assertTrue(all(len(b.properties) == 1 for b in buttons))
        self.assertTrue(all(s.properties == [] for s in separators))

    def test_label_wins_over_tooltip(self):
        group = FakeGroup([FakeToggle(label='Visible', tooltip='Tooltip')])
        a11y.label_toggle_group(group)
        button = self.widgets(group)[-1]
        self.assertEqual(button.properties, [(['LABEL'], ['Visible'])])

    def test_missing_text_is_skipped(self):
        group = FakeGroup([FakeToggle(), FakeToggle(tooltip='X')])
        self.assertEqual(a11y.label_toggle_group(group), 1)

    def test_group_without_gtk_enum_is_noop(self):
        a11y._LABEL_PROPERTY = None
        group = FakeGroup([FakeToggle(tooltip='X')])
        self.assertEqual(a11y.label_toggle_group(group), 0)
        self.assertTrue(all(w.properties == [] for w in self.widgets(group)))

    def test_tolerates_model_api_changes(self):
        class BrokenGroup(FakeGroup):
            def get_toggle(self, index):
                raise TypeError('layout changed')
        self.assertEqual(a11y.label_toggle_group(BrokenGroup([FakeToggle(tooltip='X')])), 0)


if __name__ == '__main__':
    unittest.main()