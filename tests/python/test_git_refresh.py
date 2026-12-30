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
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''Git 侧栏刷新：手动刷新按钮 + 事件/可见性触发的自动刷新。

契约：
- 刷新按钮在分支行 pull 左侧（flat 图标按钮，带无障碍名与 tooltip）。
- 控制器 refresh_now() 无仓库时静默返回；有仓库时调 repo.refresh()。
- 切回 Git 页（set_active(True) 翻转）刷新一次；重复相同可见性不重复刷新。
- 仓库根目录监控：顶层条目变化经 500ms 去抖触发 refresh；.git/ 内条目
  忽略（已有元数据监控负责），但 .gitignore 这类同前缀文件名不算 .git/。
- 快捷键 git_refresh 默认空绑定，映射到 win.git-refresh；命令面板收录。
'''

import builtins
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

from setzer.vcs import git_repository as git_module
from setzer.vcs.git_repository import GitRepository
from setzer.command_palette import catalog as command_catalog

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.helpers import a11y
    from setzer.workspace.sidebar.git.git_section_viewgtk import GitSectionView
    from setzer.workspace.sidebar.git.git_section import GitSection


class WorktreeMonitorTest(unittest.TestCase):
    '''仓库根目录监控的事件过滤与去抖调度。'''

    def setUp(self):
        self.repo = GitRepository.__new__(GitRepository)
        self.repo.root = '/tmp/worktree'
        self.repo._monitor_debounce_id = None

    @staticmethod
    def _file(*parts):
        return Gio.File.new_for_path(os.path.join('/tmp/worktree', *parts))

    def test_worktree_entry_event_schedules_debounced_refresh(self):
        with mock.patch.object(git_module.GLib, 'timeout_add', return_value=77) as timeout_add:
            self.repo.on_worktree_dir_changed(
                None, self._file('new.tex'), None, Gio.FileMonitorEvent.CREATED)
        self.assertEqual(self.repo._monitor_debounce_id, 77)
        timeout_add.assert_called_once_with(500, self.repo.on_monitor_debounce)

    def test_pending_debounce_merges_followup_events(self):
        self.repo._monitor_debounce_id = 77
        with mock.patch.object(git_module.GLib, 'timeout_add') as timeout_add:
            self.repo.on_worktree_dir_changed(
                None, self._file('a.tex'), None, Gio.FileMonitorEvent.DELETED)
            self.repo.on_git_file_changed(None, None, None, None)
        timeout_add.assert_not_called()
        self.assertEqual(self.repo._monitor_debounce_id, 77)

    def test_git_dir_events_are_ignored(self):
        for parts in (('.git',), ('.git', 'index'), ('.git', 'objects', 'ab', 'cd')):
            with mock.patch.object(git_module.GLib, 'timeout_add') as timeout_add:
                self.repo.on_worktree_dir_changed(
                    None, self._file(*parts), None, Gio.FileMonitorEvent.CHANGED)
            timeout_add.assert_not_called()
            self.assertIsNone(self.repo._monitor_debounce_id)

    def test_rename_touching_git_dir_is_ignored(self):
        with mock.patch.object(git_module.GLib, 'timeout_add') as timeout_add:
            self.repo.on_worktree_dir_changed(
                None, self._file('moved.tex'), self._file('.git', 'index'),
                Gio.FileMonitorEvent.RENAMED)
            self.repo.on_worktree_dir_changed(
                None, self._file('.git', 'HEAD'), self._file('moved.tex'),
                Gio.FileMonitorEvent.RENAMED)
        timeout_add.assert_not_called()

    def test_dot_gitignore_is_not_the_git_dir(self):
        with mock.patch.object(git_module.GLib, 'timeout_add', return_value=88) as timeout_add:
            self.repo.on_worktree_dir_changed(
                None, self._file('.gitignore'), None, Gio.FileMonitorEvent.CHANGED)
        timeout_add.assert_called_once()
        self.assertEqual(self.repo._monitor_debounce_id, 88)

    def test_git_metadata_event_still_schedules_refresh(self):
        with mock.patch.object(git_module.GLib, 'timeout_add', return_value=99) as timeout_add:
            self.repo.on_git_file_changed(
                None, self._file('.git', 'index'), None, Gio.FileMonitorEvent.CHANGED)
        timeout_add.assert_called_once_with(500, self.repo.on_monitor_debounce)

    def test_setup_monitors_attaches_root_directory_monitor(self):
        created = []

        class FakeMonitor:
            def __init__(self, kind, target):
                self.kind = kind
                self.target = target
                self.connections = {}

            def connect(self, signal, callback):
                self.connections[signal] = callback

        class FakeFile:
            def __init__(self, path):
                self.path = path

            def monitor_file(self, flags, cancellable):
                monitor = FakeMonitor('file', self.path)
                created.append(monitor)
                return monitor

            def monitor_directory(self, flags, cancellable):
                monitor = FakeMonitor('directory', self.path)
                created.append(monitor)
                return monitor

        repo = GitRepository.__new__(GitRepository)
        repo.root = '/repo'
        repo._monitors = []
        fake_gio = SimpleNamespace(
            File=SimpleNamespace(new_for_path=lambda path: FakeFile(path)),
            FileMonitorFlags=SimpleNamespace(NONE=None, WATCH_MOVES=None),
        )
        with mock.patch.object(git_module, 'run_git', return_value=(1, '')), \
                mock.patch.object(git_module, 'Gio', fake_gio):
            repo._setup_monitors()

        directory_monitors = [m for m in created if m.kind == 'directory']
        self.assertEqual([m.target for m in directory_monitors], ['/repo'])
        self.assertEqual(directory_monitors[0].connections['changed'],
                         repo.on_worktree_dir_changed)
        self.assertEqual(len(created), 5 + 1)


class GitRefreshCommandTest(unittest.TestCase):
    '''命令面板收录 git-refresh，快捷键声明指向可配置键 git_refresh。'''

    def test_command_entry_exists(self):
        entries = {command.identifier: command
                   for command in command_catalog.COMMANDS}
        self.assertIn('git-refresh', entries)
        entry = entries['git-refresh']
        self.assertEqual(entry.action_name, 'git-refresh')
        self.assertEqual(entry.shortcut_key, 'git_refresh')


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class RefreshButtonTest(unittest.TestCase):

    def _branch_box_children(self, view):
        children = []
        child = view.branch_box.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        return children

    def test_refresh_button_sits_left_of_pull(self):
        view = GitSectionView()
        children = self._branch_box_children(view)
        self.assertIn(view.button_refresh, children)
        self.assertEqual(children.index(view.button_refresh) + 1,
                         children.index(view.button_pull))
        self.assertEqual(children[children.index(view.button_pull) + 1],
                         view.button_push)

    def test_refresh_button_is_flat_icon_with_tooltip(self):
        view = GitSectionView()
        button = view.button_refresh
        self.assertTrue(button.has_css_class('flat'))
        self.assertEqual(button.get_icon_name(), 'view-refresh-symbolic')
        self.assertEqual(button.get_tooltip_text(), 'Refresh Git Status')

    def test_refresh_button_gets_accessible_name(self):
        with mock.patch.object(a11y, 'label_widget', wraps=a11y.label_widget) as label_widget:
            view = GitSectionView()
        label_widget.assert_any_call(view.button_refresh, 'Refresh Git Status')


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class RefreshControllerTest(unittest.TestCase):

    @staticmethod
    def _section(repo):
        section = GitSection.__new__(GitSection)
        section.repo = repo
        section._active = False
        return section

    def test_refresh_now_without_repo_is_noop(self):
        section = self._section(None)
        section.refresh_now()
        section.on_refresh_clicked(None)

    def test_refresh_now_refreshes_repo(self):
        repo = mock.Mock()
        section = self._section(repo)
        section.refresh_now()
        repo.refresh.assert_called_once_with()
        repo.refresh.reset_mock()
        section.on_refresh_clicked(None)
        repo.refresh.assert_called_once_with()

    def test_visibility_transition_refreshes_once(self):
        repo = mock.Mock()
        section = self._section(repo)
        # 初始不可见：重复 False 不刷新。
        section.set_active(False)
        repo.refresh.assert_not_called()
        # 切到 Git 页刷新一次；重复 True 不重复刷新。
        section.set_active(True)
        repo.refresh.assert_called_once_with()
        section.set_active(True)
        repo.refresh.assert_called_once_with()
        # 离开不刷新；再次切回再刷新一次。
        section.set_active(False)
        repo.refresh.assert_called_once_with()
        section.set_active(True)
        self.assertEqual(repo.refresh.call_count, 2)

    def test_sidebar_routes_visibility_to_git_section(self):
        from setzer.workspace.sidebar.sidebar import Sidebar
        sidebar = Sidebar.__new__(Sidebar)
        sidebar.document_structure_page = object()
        sidebar.git_page = object()
        sidebar.document_stats_section = mock.Mock()
        sidebar.git_section = mock.Mock()
        sidebar.collab_page = mock.Mock()
        stack = mock.Mock()
        stack.get_visible_child.return_value = sidebar.git_page

        sidebar.on_visible_child_changed(stack, None)
        sidebar.document_stats_section.set_active.assert_called_once_with(False)
        sidebar.git_section.set_active.assert_called_once_with(True)

        stack.get_visible_child.return_value = sidebar.document_structure_page
        sidebar.on_visible_child_changed(stack, None)
        sidebar.git_section.set_active.assert_called_with(False)


if __name__ == '__main__':
    unittest.main()