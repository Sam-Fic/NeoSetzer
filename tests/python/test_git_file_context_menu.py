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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''Git 侧栏改动文件行的右键菜单：菜单结构、启用/勾选态、各动作落到哪条链路。

契约：
- 每个改动行都挂 secondary GestureClick，且捕获阶段 CLAIMED（右键不得
  顺带激活行弹出 diff）。
- 菜单分四组：编辑 / 暂存 / 路径 / 危险操作；「Staged」是布尔 stateful
  action 渲染的单一勾选项，勾选态 = 该文件在暂存区。
- 已删除（D）文件隐藏「在编辑器中打开」（磁盘上不存在）。
- 各动作复用行内既有链路（stage_paths / on_discard_clicked / diff），
  不另写一套。
'''

import builtins
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    # 视图是 libadwaita 组件（GitSectionView 基类与 Adw.ActionRow），
    # 未 init 时构建行会告警。
    Adw.init()
    from setzer.workspace.sidebar.git.git_section_viewgtk import GitSectionView
    from setzer.workspace.sidebar.git.git_section import GitSection
    from setzer.vcs.git_repository import is_staged_status


def _section_labels(model):
    '''把 Gio.Menu 按 section 展开成 [[label, ...], ...]。'''
    out = []
    for index in range(model.get_n_items()):
        label = model.get_item_attribute_value(index, 'label', None)
        if label is not None:
            out.append([label.get_string()])
            continue
        section = model.get_item_link(index, Gio.MENU_LINK_SECTION)
        if section is None:
            continue
        labels = []
        for i in range(section.get_n_items()):
            value = section.get_item_attribute_value(i, 'label', None)
            if value is not None:
                labels.append(value.get_string())
        out.append(labels)
    return out


def _section_actions(model):
    out = []
    for index in range(model.get_n_items()):
        section = model.get_item_link(index, Gio.MENU_LINK_SECTION)
        if section is None:
            continue
        actions = []
        for i in range(section.get_n_items()):
            value = section.get_item_attribute_value(i, 'action', None)
            if value is not None:
                actions.append(value.get_string())
        out.append(actions)
    return out


def _pump_until(predicate, limit=300):
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        time.sleep(0.002)
        if predicate():
            return True
    return False


def _walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def _menu_buttons(popover):
    return [widget for widget in _walk_widgets(popover)
            if type(widget).__name__ == 'GtkModelButton']


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class FileRowMenuModelTest(unittest.TestCase):

    def setUp(self):
        self.view = GitSectionView()
        self.model = self.view.build_file_row_menu_model(
            {'path': 'chapters/intro.tex', 'status': ' M', 'untracked': False})

    def test_groups_and_labels(self):
        self.assertEqual(_section_labels(self.model), [
            ['Open in Editor', 'View Changes'],
            ['Staged'],
            ['Copy Path', 'Copy Relative Path', 'Show in File Manager'],
            ['Discard Changes…'],
        ])

    def test_every_item_targets_a_window_action(self):
        for actions in _section_actions(self.model):
            for action in actions:
                self.assertTrue(action.startswith('win.git-file-ctx-'), action)

    def test_staged_entry_is_the_only_stateful_one(self):
        # 「Staged」必须是布尔 stateful action：GTK 才会画成勾选项，
        # 也就不会出现「Stage / Unstage」两条互为反义的普通项。
        # 直接查控制器真实注册的 action，而不是另建一个探针。
        section = GitSection.__new__(GitSection)
        window = mock.Mock()
        registered = {}

        def add_action(action):
            registered[action.get_name()] = action

        window.lookup_action.return_value = None
        window.add_action.side_effect = add_action
        with mock.patch('setzer.workspace.sidebar.git.git_section.ServiceLocator.get_main_window',
                        return_value=window):
            section._register_context_actions()

        staged = registered['git-file-ctx-staged']
        self.assertIsNotNone(staged.get_state())
        self.assertEqual(staged.get_state().get_type_string(), 'b')
        # 其余都是无状态的一次性动作（get_state() 为 None）
        for name, action in registered.items():
            if name == 'git-file-ctx-staged':
                continue
            self.assertIsNone(action.get_state(), name)

    def test_items_hide_when_disabled(self):
        # 禁用即整条隐藏（hidden-when），不留灰行。
        for index in range(self.model.get_n_items()):
            section = self.model.get_item_link(index, Gio.MENU_LINK_SECTION)
            for i in range(section.get_n_items()):
                value = section.get_item_attribute_value(i, 'hidden-when', None)
                self.assertIsNotNone(value)
                self.assertEqual(value.get_string(), 'action-disabled')


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class FileRowGestureTest(unittest.TestCase):

    def test_row_gets_secondary_click_gesture(self):
        view = GitSectionView()
        entry = {'path': 'main.tex', 'status': ' M', 'untracked': False}
        row, *_rest = view.build_file_row(entry)

        gestures = [c for c in row.observe_controllers()
                    if isinstance(c, Gtk.GestureClick)]
        self.assertTrue(gestures, '改动行必须挂右键手势')
        gesture = gestures[0]
        self.assertEqual(gesture.get_button(), Gdk.BUTTON_SECONDARY)
        # 捕获阶段拦截，避免右键同时激活行（activatable 会弹 diff）。
        self.assertEqual(gesture.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
        self.assertIs(row.git_entry, entry)

    def test_right_click_claims_and_routes_to_handler(self):
        view = GitSectionView()
        calls = []
        view.file_row_context_menu_handler = lambda row, entry, x, y: calls.append(
            (entry['path'], x, y))
        row, *_rest = view.build_file_row(
            {'path': 'main.tex', 'status': ' M', 'untracked': False})

        class FakeGesture:
            def __init__(self):
                self.state = None

            def set_state(self, state):
                self.state = state

        gesture = FakeGesture()
        view._on_file_row_right_click(gesture, 1, 4, 8, row)
        self.assertEqual(gesture.state, Gtk.EventSequenceState.CLAIMED)
        self.assertEqual(calls, [('main.tex', 4, 8)])

    def test_second_press_of_a_double_click_does_not_open_menu(self):
        view = GitSectionView()
        calls = []
        view.file_row_context_menu_handler = lambda *args: calls.append(args)
        row, *_rest = view.build_file_row(
            {'path': 'main.tex', 'status': ' M', 'untracked': False})

        class FakeGesture:
            def set_state(self, state):
                pass

        view._on_file_row_right_click(FakeGesture(), 2, 4, 8, row)
        self.assertEqual(calls, [])


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class FileRowMenuRuntimeTest(unittest.TestCase):

    def test_action_activates_before_deferred_cleanup(self):
        events = []
        view = GitSectionView()
        window = Gtk.Window()
        window.set_default_size(600, 300)
        list_box = Gtk.ListBox()
        row = Gtk.ListBoxRow()
        row.set_size_request(400, 80)
        list_box.append(row)
        window.set_child(list_box)
        actions = Gio.SimpleActionGroup.new()
        action = Gio.SimpleAction.new('git-file-ctx-open', None)
        action.connect('activate', lambda *args: events.append('activate'))
        actions.add_action(action)
        row.insert_action_group('win', actions)
        window.present()

        try:
            self.assertTrue(_pump_until(
                lambda: window.get_mapped() and row.get_width() > 0))
            popover = view.show_file_row_menu(
                row, {'path': 'main.tex', 'status': ' M', 'untracked': False},
                20, 20, lambda popover: None,
                on_closed=lambda popover: events.append('cleanup'))
            self.assertTrue(_pump_until(lambda: popover.get_mapped()))
            buttons = _menu_buttons(popover)
            self.assertGreaterEqual(len(buttons), 1)
            buttons[0].emit('clicked')
            self.assertTrue(_pump_until(lambda: popover.get_parent() is None))
            for _ in range(5):
                GLib.MainContext.default().iteration(False)
            self.assertEqual(events, ['activate', 'cleanup'])
        finally:
            window.destroy()
            for _ in range(5):
                GLib.MainContext.default().iteration(False)

    def test_menu_uses_standard_width_and_cursor_corner(self):
        view = GitSectionView()
        with mock.patch(
                'setzer.workspace.sidebar.git.git_section_viewgtk.Gtk.PopoverMenu') as menu_type:
            popover = view.show_file_row_menu(
                mock.Mock(), {'path': 'main.tex', 'status': ' M', 'untracked': False},
                23.9, 41.2, lambda popover: None)

        self.assertIs(popover, menu_type.return_value)
        popover.set_size_request.assert_called_once_with(288, -1)
        popover.set_halign.assert_called_once_with(Gtk.Align.START)
        popover.set_offset.assert_not_called()
        rect = popover.set_pointing_to.call_args.args[0]
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (23, 41, 1, 1))


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ContextActionStateTest(unittest.TestCase):
    '''控制器按目标文件刷新勾选/启用态；只验证纯逻辑，不弹真实菜单。'''

    def _section(self, status, root='/tmp/proj', exists=True):
        section = GitSection.__new__(GitSection)
        section.repo = SimpleNamespace(root=root, state={'changed_files': []})
        section._ctx_entry = {'path': 'sub/a.tex', 'status': status,
                              'untracked': status == '??'}
        main_window = mock.Mock()
        enabled = {}
        states = {}

        def lookup(name):
            action = mock.Mock()
            action.set_enabled.side_effect = lambda v, n=name: enabled.__setitem__(n, v)
            action.set_state.side_effect = lambda v, n=name: states.__setitem__(
                n, v.get_boolean())
            return action

        main_window.lookup_action.side_effect = lookup
        section.view = mock.Mock()
        with mock.patch('setzer.workspace.sidebar.git.git_section.ServiceLocator.get_main_window',
                        return_value=main_window), \
             mock.patch('setzer.workspace.sidebar.git.git_section.os.path.exists',
                        return_value=exists):
            section._show_file_row_menu(mock.Mock(), section._ctx_entry, 1, 1)
        return section, enabled, states

    def test_unstaged_file_shows_unchecked(self):
        section, enabled, states = self._section(' M')
        self.assertFalse(states['git-file-ctx-staged'])
        self.assertTrue(enabled['git-file-ctx-staged'])

    def test_staged_file_shows_checked(self):
        section, enabled, states = self._section('M ')
        self.assertTrue(states['git-file-ctx-staged'])
        self.assertTrue(is_staged_status('M '))

    def test_missing_file_hides_open_in_editor(self):
        section, enabled, states = self._section(' D', exists=False)
        self.assertFalse(enabled['git-file-ctx-open'])
        # 目录仍可显示（路径本身有效）
        self.assertTrue(enabled['git-file-ctx-show-folder'])

    def test_existing_file_enables_open(self):
        section, enabled, states = self._section(' M', exists=True)
        self.assertTrue(enabled['git-file-ctx-open'])


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ContextActionBehaviourTest(unittest.TestCase):
    '''动作复用行内既有链路（stage_paths / discard / 打开文件）。'''

    def _section(self, untracked=False):
        section = GitSection.__new__(GitSection)
        section.repo = mock.Mock()
        section.repo.root = '/tmp/proj'
        section.repo.state = {'changed_files': []}
        section._ctx_entry = {'path': 'sub/a.tex', 'status': ' M',
                              'untracked': untracked}
        section.workspace = mock.Mock()
        section.show_error = mock.Mock()
        section.on_stage_done = mock.Mock()
        section._operation_token = 0
        section._is_trusted = mock.Mock(return_value=True)
        return section

    @staticmethod
    def _staged_action():
        '''真实 stateful action：断言信号与状态变化一起被验证。'''
        return Gio.SimpleAction.new_stateful(
            'git-file-ctx-staged', None, GLib.Variant.new_boolean(False))

    def test_staged_toggle_calls_stage_paths_with_new_value(self):
        # 菜单点击 stateful 项走 change-state：处理器收到的是「新值」，
        # 与 GTK 实际信号顺序一致。
        section = self._section()
        action = self._staged_action()
        section._on_ctx_staged_change_state(action, GLib.Variant.new_boolean(True))
        section.repo.stage_paths.assert_called_once()
        args = section.repo.stage_paths.call_args.args
        self.assertEqual(args[:2], (['sub/a.tex'], True))
        self.assertTrue(callable(args[2]))
        self.assertTrue(action.get_state().get_boolean())

    def test_unstaging_passes_false(self):
        section = self._section()
        action = self._staged_action()
        action.set_state(GLib.Variant.new_boolean(True))
        section._on_ctx_staged_change_state(action, GLib.Variant.new_boolean(False))
        section.repo.stage_paths.assert_called_once()
        args = section.repo.stage_paths.call_args.args
        self.assertEqual(args[:2], (['sub/a.tex'], False))
        self.assertTrue(callable(args[2]))
        self.assertFalse(action.get_state().get_boolean())

    def test_change_state_syncs_action_state(self):
        section = self._section()
        action = self._staged_action()
        section._on_ctx_staged_change_state(action, GLib.Variant.new_boolean(True))
        self.assertTrue(action.get_state().get_boolean())

    def test_relative_path_is_relative_to_repo_root(self):
        section = self._section()
        clipboard = mock.Mock()
        display = SimpleNamespace(get_clipboard=lambda: clipboard)
        with mock.patch('setzer.workspace.sidebar.git.git_section.Gdk.Display.get_default',
                        return_value=display):
            section._on_ctx_copy_relative_path(None, None)
        clipboard.set.assert_called_once_with(os.path.join('sub', 'a.tex'))

    def test_absolute_path_copy(self):
        section = self._section()
        clipboard = mock.Mock()
        display = SimpleNamespace(get_clipboard=lambda: clipboard)
        with mock.patch('setzer.workspace.sidebar.git.git_section.Gdk.Display.get_default',
                        return_value=display):
            section._on_ctx_copy_path(None, None)
        clipboard.set.assert_called_once_with('/tmp/proj/sub/a.tex')

    def test_discard_goes_through_confirmation_flow(self):
        section = self._section(untracked=True)
        section.on_discard_clicked = mock.Mock()
        section._on_ctx_discard(None, None)
        section.on_discard_clicked.assert_called_once_with(None, section._ctx_entry)

    def test_diff_uses_row_activation_path(self):
        section = self._section()
        section.on_file_row_activated = mock.Mock()
        section._on_ctx_diff(None, None)
        section.on_file_row_activated.assert_called_once_with(None, section._ctx_entry)

    def test_stale_cleanup_does_not_clear_new_target(self):
        section = self._section()
        old_popover = mock.Mock()
        new_popover = mock.Mock()
        entry = section._ctx_entry
        section._ctx_popover = new_popover
        section._clear_ctx_entry(old_popover)
        self.assertIs(section._ctx_entry, entry)
        self.assertIs(section._ctx_popover, new_popover)
        section._clear_ctx_entry(new_popover)
        self.assertIsNone(section._ctx_entry)
        self.assertIsNone(section._ctx_popover)


if __name__ == '__main__':
    unittest.main()
