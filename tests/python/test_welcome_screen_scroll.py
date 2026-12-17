#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Static contracts for the welcome screen's single scrolling surface.

Adw.StatusPage contains its own Gtk.ScrolledWindow internally. The welcome
page must explicitly disable independent scrolling for those template
scrollers, while the recent-documents list must remain a plain list inside
the page's one outer scroller. These checks do not instantiate GTK and can
therefore run in headless CI.
'''

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
VIEW_PATH = ROOT / 'setzer/workspace/welcome_screen/welcome_screen_viewgtk.py'
PRESENTER_PATH = ROOT / 'setzer/workspace/welcome_screen/welcome_screen.py'


def _parse_functions():
    tree = ast.parse(VIEW_PATH.read_text(encoding='utf-8'))
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }


def _calls(function):
    return [node for node in ast.walk(function) if isinstance(node, ast.Call)]


def _is_call_to(node, qualifier, attribute):
    return (
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == qualifier
        and node.func.attr == attribute
    )


class TestWelcomeScreenScroll(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.functions = _parse_functions()
        cls.view = cls.functions['WelcomeScreenView']
        cls.helper = cls.functions['_disable_status_page_internal_scrolling']

    def test_view_constructs_only_the_outer_page_scroller(self):
        scrollers = [
            node for node in _calls(self.view)
            if _is_call_to(node, 'Gtk', 'ScrolledWindow')
        ]
        self.assertEqual(len(scrollers), 1)

        # The recent list and the crash-recovery list are not wrapped in
        # another scrolling container (the page has a single outer scroller).
        listboxes = [
            node for node in _calls(self.view)
            if _is_call_to(node, 'Gtk', 'ListBox')
        ]
        self.assertEqual(len(listboxes), 2)
        view_source = ast.unparse(self.view)
        self.assertIn('recent_listbox = Gtk.ListBox()', view_source)
        self.assertIn('recovery_listbox = Gtk.ListBox()', view_source)

    def test_outer_scroller_never_scrolls_horizontally(self):
        policies = [
            node for node in _calls(self.view)
            if _is_call_to(node, 'scrolled', 'set_policy')
        ]
        self.assertEqual(len(policies), 1)
        policy = policies[0]
        self.assertEqual(len(policy.args), 2)
        self.assertEqual(ast.unparse(policy.args[0]), 'Gtk.PolicyType.NEVER')
        self.assertEqual(ast.unparse(policy.args[1]), 'Gtk.PolicyType.AUTOMATIC')

    def test_status_page_template_scrollers_are_made_non_scrolling(self):
        source = ast.unparse(self.helper)
        self.assertIn('status.get_first_child()', source)
        self.assertIn('child.get_next_sibling()', source)
        self.assertIn('isinstance(child, Gtk.ScrolledWindow)', source)

        policies = [
            node for node in _calls(self.helper)
            if _is_call_to(node, 'child', 'set_policy')
        ]
        self.assertEqual(len(policies), 1)
        policy = policies[0]
        self.assertEqual(ast.unparse(policy.args[0]), 'Gtk.PolicyType.NEVER')
        self.assertEqual(ast.unparse(policy.args[1]), 'Gtk.PolicyType.NEVER')

        propagation = [
            node for node in _calls(self.helper)
            if _is_call_to(node, 'child', 'set_propagate_natural_height')
        ]
        self.assertEqual(len(propagation), 1)
        self.assertEqual(ast.unparse(propagation[0].args[0]), 'True')

    def test_hero_status_page_uses_the_helper(self):
        # Direct function calls are Name nodes, not Attribute nodes.
        helper_calls = [
            node for node in _calls(self.view)
            if isinstance(node.func, ast.Name)
            and node.func.id == '_disable_status_page_internal_scrolling'
        ]
        self.assertEqual(
            [ast.unparse(node.args[0]) for node in helper_calls],
            ['status'],
        )

    def test_hero_uses_natural_height_without_fixed_floor(self):
        size_requests = {
            ast.unparse(node.func.value): ', '.join(
                ast.unparse(arg) for arg in node.args)
            for node in _calls(self.view)
            if _is_call_to(node, 'status', 'set_size_request')
        }
        # The hero's icon + title already define its minimum height; a fixed
        # height only adds empty space between the title and the action row.
        self.assertNotIn('status', size_requests)

    def test_empty_recent_documents_use_a_compact_hint(self):
        # Only the hero is an Adw.StatusPage. The recent-documents hint is a
        # small clock icon plus one caption line: a second StatusPage would
        # repeat the section heading and push the actions too far down.
        status_pages = [
            node for node in _calls(self.view)
            if _is_call_to(node, 'Adw', 'StatusPage')
        ]
        self.assertEqual(len(status_pages), 1)

        icon_sizes = [
            node for node in _calls(self.view)
            if _is_call_to(node, 'empty_icon', 'set_pixel_size')
        ]
        # 尺寸必须由样式表 .welcome-empty-icon 提供（-gtk-icon-size 随 UI 缩放
        # 镜像放大），Python 侧写死 set_pixel_size 会绕过分数缩放。
        self.assertEqual(icon_sizes, [])
        self.assertIn(
            "empty_icon.add_css_class('welcome-empty-icon')", ast.unparse(self.view))

        view_source = ast.unparse(self.view)
        self.assertNotIn('No Recent Documents', view_source)
        self.assertIn(
            'Documents you open will appear here for quick access', view_source)

        presenter_source = ast.unparse(
            next(
                node for node in ast.walk(ast.parse(PRESENTER_PATH.read_text(encoding='utf-8')))
                if isinstance(node, ast.FunctionDef)
                and node.name == 'refresh_recent_documents'
            )
        )
        self.assertIn('self.view.empty_state.set_visible', presenter_source)

    def test_page_stays_centered_including_headerbar(self):
        source = ast.unparse(self.view)
        self.assertIn('scrolled.center_top_spacer = center_top_spacer', source)
        self.assertIn('scrolled.center_bottom_spacer = center_bottom_spacer', source)
        # Centering must not depend on the recent section being collapsed:
        # short expanded lists should sit centered too.
        self.assertIn(
            'center_top_spacer.set_vexpand(True)',
            source)

        centering = ast.unparse(self.functions['update_welcome_centering'])
        self.assertIn('scrolled.get_margin_top()', centering)
        self.assertEqual(
            [arg.arg for arg in self.functions['update_welcome_centering'].args.args],
            ['scrolled'])


if __name__ == '__main__':
    unittest.main()
