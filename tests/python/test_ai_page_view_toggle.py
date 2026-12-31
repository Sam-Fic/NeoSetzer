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

'''AI 页视图档位（批注 / Agent 终端标签页）接线测试。

契约：工具栏 .round InlineViewSwitcher 绑定 content_stack（Adw.ViewStack）
自动切页，栈可见页是单一事实源；控制器监听 notify::visible-child-name。
弹出独立窗口时会话标签区从栈里整体摘下、以空占位页保留 agent 档位并
弹回批注；收回时移除占位页、装回终端并落在终端档；弹出态切到终端档 →
抬起独立窗口并弹回批注档；reveal_terminal 仅在未弹出时切档。

无显示环境时整体跳过（守卫原因见 test_agent_terminal_tabs.py docstring）。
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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gdk, Gio, GLib, GObject, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

# Observable 是纯 Python 辅助类，不依赖显示服务，无头环境也必须能导入：
# 下面的 FakeSessions 在模块级继承它，若放进 gtk_ready 分支会在 CI 无头
# 环境下抛 NameError，导致整个测试模块加载失败。
from setzer.helpers.observable import Observable
from setzer.ai_fix import agent_session

if gtk_ready:
    from setzer.workspace.sidebar.ai_page.ai_page import AiPage
    from tests.python import popover_menu_support as menus


class FakeSettings:
    def __init__(self, embedded=True):
        self.embedded = embedded
        self.callbacks = []

    def get_value(self, section, key):
        if key == 'ai_fix_embedded_terminal':
            return self.embedded
        return None

    def connect(self, change_code, callback):
        self.callbacks.append(callback)

    def emit(self, item):
        for callback in list(self.callbacks):
            callback(self, ('preferences', item, None))


class FakeSession(GObject.Object):
    __gsignals__ = {'state_changed': (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self):
        super().__init__()
        self.settings = FakeSettings()
        self.state = 'idle'
        self.terminal = None
        self.session_cwd = None


class FakeSessions(Observable):
    '''AgentSessions 的最小替身（只覆盖 AiPage / 标签页用到的部分）。'''

    def __init__(self, session=None):
        Observable.__init__(self)
        self.sessions = [session] if session is not None else []
        self.active = session

    def ensure_default(self):
        if not self.sessions:
            return self.new_session()
        return self.active

    def new_session(self):
        session = FakeSession()
        self.sessions.append(session)
        self.active = session
        self.add_change_code('session_added', session)
        self.add_change_code('active_changed', session)
        return session

    def set_active(self, session):
        if session in self.sessions and session is not self.active:
            self.active = session
            self.add_change_code('active_changed', session)

    def remove(self, session):
        if session not in self.sessions:
            return
        self.sessions.remove(session)
        self.add_change_code('session_removed', session)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class AiPageViewToggleTest(unittest.TestCase):

    def setUp(self):
        self.session = FakeSession()
        self.manager = FakeSessions(self.session)
        self.workspace = mock.Mock()
        self.workspace.get_agent_sessions.return_value = self.manager
        self.workspace.open_documents = []
        self.workspace.settings = FakeSettings(embedded=True)
        # 批注收集已归位到 Workspace.get_annotation_entries（侧栏与顶栏共用），
        # Mock workspace 上必须显式给空列表，否则 rebuild_list 迭代到 Mock。
        self.workspace.get_annotation_entries.return_value = []
        self.ai_page = AiPage(self.workspace)
        self.view = self.ai_page.view

    def test_toggle_construction_and_initial_state(self):
        group = self.view.view_toggle
        self.assertTrue(group.has_css_class('round'))
        self.assertIs(group.get_stack(), self.view.content_stack)
        child = self.view.content_stack.get_first_child()
        names = []
        while child is not None:
            names.append(self.view.content_stack.get_page(child).get_name())
            child = child.get_next_sibling()
        self.assertEqual(names, ['annotations', 'agent'])
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'annotations')

    def test_row_menu_matches_structure_width_and_cursor_corner(self):
        with mock.patch(
                'setzer.workspace.sidebar.ai_page.ai_page.Gtk.PopoverMenu') as menu_type:
            self.ai_page._show_row_menu(mock.Mock(), 23.9, 41.2)

        from setzer.app.ui_zoom import UIZoomManager
        popover = menu_type.return_value
        popover.set_size_request.assert_called_once_with(
            UIZoomManager.scale_px(288), -1)
        popover.set_halign.assert_called_once_with(Gtk.Align.START)
        popover.set_offset.assert_not_called()
        rect = popover.set_pointing_to.call_args.args[0]
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (23, 41, 1, 1))
        popover.popup.assert_called_once_with()

    def test_row_menu_actions_activate_before_deferred_cleanup(self):
        annotation = {'id': 'ann-1', 'comment': 'note', 'preset': 'review'}
        model = mock.Mock()
        document = mock.Mock(ai_annotations=model)
        entry = (document, annotation)
        self.ai_page.sender = mock.Mock()
        self.ai_page.popover = mock.Mock()
        self.ai_page._presets = mock.Mock(return_value=[])

        for index, name in ((0, 'edit'), (1, 'copy'), (4, 'delete')):
            with self.subTest(action=name):
                self.ai_page.popover.reset_mock()
                self.ai_page.sender.reset_mock()
                model.reset_mock()
                window = Gtk.Window()
                window.set_default_size(600, 300)
                list_box = Gtk.ListBox()
                row = Gtk.ListBoxRow()
                row.set_size_request(400, 80)
                list_box.append(row)
                window.set_child(list_box)
                actions = Gio.SimpleActionGroup.new()
                for action_name, callback in (
                        ('ai-ann-ctx-edit', self.ai_page._on_ctx_edit),
                        ('ai-ann-ctx-copy', self.ai_page._on_ctx_copy),
                        ('ai-ann-ctx-resend-last', self.ai_page._on_ctx_resend_last),
                        ('ai-ann-ctx-view-prompt', self.ai_page._on_ctx_view_prompt),
                        ('ai-ann-ctx-delete', self.ai_page._on_ctx_delete)):
                    action = Gio.SimpleAction.new(action_name, None)
                    action.connect('activate', callback)
                    actions.add_action(action)
                row.insert_action_group('win', actions)
                window.present()

                try:
                    self.assertTrue(menus.pump_until(
                        lambda: window.get_mapped() and row.get_mapped()
                        and row.get_width() > 0 and row.get_height() > 0))
                    self.ai_page._ctx_entry = entry
                    self.ai_page._ctx_row = row
                    popover = self.ai_page._show_row_menu(row, 20, 20)
                    menus.wait_popover_shown(self, popover)
                    self.assertEqual(len(menus.menu_items(popover)), 5)
                    self.assertEqual(
                        [item['label'].unpack()
                         for item in menus.menu_items(popover)],
                        ['Edit Annotation',
                         'Copy Prompt for This Annotation',
                         'Resend Last Sent', 'View Last Prompt',
                         'Delete Annotation'])
                    menus.activate_menu_item(self, popover, index)
                    self.assertTrue(menus.pump_until(
                        lambda: popover.get_parent() is None))
                    for _ in range(5):
                        GLib.MainContext.default().iteration(False)

                    if name == 'edit':
                        self.ai_page.popover.present_for.assert_called_once_with(
                            row, None, comment='note', preset='review',
                            images=None, on_save_cb=mock.ANY)
                    elif name == 'copy':
                        self.ai_page.sender.copy_prompt.assert_called_once_with([entry])
                    else:
                        model.remove.assert_called_once_with('ann-1')
                    self.assertIsNone(self.ai_page._ctx_entry)
                    self.assertIsNone(self.ai_page._ctx_row)
                    self.assertIsNone(self.ai_page._ctx_popover)
                finally:
                    if self.ai_page._ctx_popover is not None:
                        self.ai_page._cleanup_row_menu(self.ai_page._ctx_popover)
                    window.destroy()
                    for _ in range(5):
                        GLib.MainContext.default().iteration(False)

    def test_toggle_switch_updates_content_stack(self):
        self.view.set_active_view('agent')
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'agent')
        self.view.set_active_view('annotations')
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'annotations')

    def test_detach_agent_panel_removes_terminal_and_reverts(self):
        self.view.set_active_view('agent')
        self.view.detach_agent_panel()
        # terminal_panel 已摘出（reparent 前必须无父）；栈里以空占位页保留
        # agent 档位，弹出态点击该档仍能重新抬起独立窗口。
        self.assertFalse(self.view._agent_panel_attached)
        self.assertIs(
            self.view.content_stack.get_child_by_name('agent'),
            self.view._agent_placeholder)
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'annotations')

    def test_agent_toggle_after_detach_uses_placeholder_to_present(self):
        self.view.detach_agent_panel()
        self.ai_page.terminal_tabs._popped_out = True
        # 弹出态栈里是占位页，切到 agent 档仍应抬起独立窗口并弹回批注。
        self.view.set_active_view('agent')
        self.workspace.pop_out_agent_terminal.assert_called_once()
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'annotations')
        self.assertIs(
            self.view.content_stack.get_child_by_name('agent'),
            self.view._agent_placeholder)

    def test_attach_agent_panel_restores_on_agent_view(self):
        self.view.detach_agent_panel()
        self.view.attach_agent_panel()
        self.assertIs(
            self.view.content_stack.get_child_by_name('agent'),
            self.view.terminal_panel)
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'agent')

    def test_view_toggle_while_popped_out_presents_and_reverts(self):
        self.ai_page.terminal_tabs._popped_out = True
        # set_active_view('agent') 经真实 visible-child-name 通知进入 on_view_toggle。
        self.view.set_active_view('agent')
        self.workspace.pop_out_agent_terminal.assert_called_once()
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'annotations')

    def test_reveal_terminal_switches_only_when_docked(self):
        self.ai_page.reveal_terminal()
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'agent')
        self.view.set_active_view('annotations')
        self.ai_page.terminal_tabs._popped_out = True
        self.ai_page.reveal_terminal()
        self.assertEqual(self.view.content_stack.get_visible_child_name(), 'annotations')

    # ---- 内嵌终端开关联动 ----

    def _make_page(self, embedded):
        manager = FakeSessions()
        workspace = mock.Mock()
        workspace.get_agent_sessions.return_value = manager
        workspace.open_documents = []
        workspace.settings = FakeSettings(embedded=embedded)
        workspace.get_annotation_entries.return_value = []
        return AiPage(workspace)

    def test_embedded_disabled_hides_agent_toggle_and_panel(self):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True):
            page = self._make_page(embedded=False)
        group = page.view.view_toggle
        self.assertIsNone(page.view.content_stack.get_child_by_name('agent'))
        self.assertFalse(page.view.has_agent_view())
        self.assertEqual(
            page.view.content_stack.get_visible_child_name(), 'annotations')
        # 只剩批注一档时切换组整组隐藏，不留单个无意义按钮。
        self.assertFalse(group.get_visible())

    def test_embedded_enabled_keeps_agent_toggle_and_panel(self):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True):
            page = self._make_page(embedded=True)
        self.assertIs(
            page.view.content_stack.get_child_by_name('agent'),
            page.view.terminal_panel)
        self.assertTrue(page.view.has_agent_view())
        self.assertTrue(page.view.view_toggle.get_visible())

    def test_runtime_toggle_off_detaches_panel_and_docks_window(self):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True):
            page = self._make_page(embedded=True)
        page.terminal_tabs._popped_out = True
        page.view.set_active_view('agent')
        page.workspace.settings.embedded = False
        page.workspace.settings.emit('ai_fix_embedded_terminal')
        # 已弹出的独立窗口收回，agent 档与面板从页内摘掉。
        page.workspace.pop_in_agent_terminal.assert_called_once()
        self.assertIsNone(page.view.content_stack.get_child_by_name('agent'))
        self.assertEqual(
            page.view.content_stack.get_visible_child_name(), 'annotations')

    def test_runtime_toggle_on_restores_agent_view(self):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True):
            page = self._make_page(embedded=False)
        self.assertIsNone(page.view.content_stack.get_child_by_name('agent'))
        page.workspace.settings.embedded = True
        page.workspace.settings.emit('ai_fix_embedded_terminal')
        self.assertIs(
            page.view.content_stack.get_child_by_name('agent'),
            page.view.terminal_panel)
        self.assertEqual(
            page.view.content_stack.get_visible_child_name(), 'annotations')
        self.assertTrue(page.view.view_toggle.get_visible())

    def test_reveal_terminal_ignored_when_embedded_disabled(self):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', True):
            page = self._make_page(embedded=False)
        page.reveal_terminal()
        self.assertEqual(
            page.view.content_stack.get_visible_child_name(), 'annotations')

    def test_vte_unavailable_treats_embedded_as_disabled(self):
        with mock.patch.object(agent_session, 'VTE_AVAILABLE', False):
            page = self._make_page(embedded=True)
        self.assertIsNone(page.view.content_stack.get_child_by_name('agent'))

    def test_starts_without_tab_when_no_session(self):
        '''初次启动不预建会话：零标签 + 占位卡片。'''
        manager = FakeSessions()
        workspace = mock.Mock()
        workspace.get_agent_sessions.return_value = manager
        workspace.open_documents = []
        workspace.settings = FakeSettings()
        workspace.get_annotation_entries.return_value = []
        ai_page = AiPage(workspace)
        self.assertEqual(ai_page.terminal_tabs.tab_view.get_n_pages(), 0)
        self.assertEqual(
            ai_page.terminal_tabs.content_stack.get_visible_child_name(), 'empty')

    def test_annotation_tabs_switch_current_and_history_lists(self):
        self.assertTrue(self.view.list_tabs_tools.has_css_class(
            'sidebar-subview-tools'))
        group = self.view.list_toggle
        self.assertTrue(group.get_homogeneous())
        self.assertEqual(
            [group.get_toggle_by_name(name).get_label()
             for name in ('current', 'history')],
            ['Current', 'History'])
        self.assertEqual(group.get_active_name(), 'current')

        document = mock.Mock()
        active = {'id': 'a', 'number': 1, 'sent': False}
        sent = {'id': 'b', 'number': 2, 'sent': True}
        self.workspace.get_annotation_entries.return_value = [
            (document, active), (document, sent)]
        built = []
        self.ai_page._build_row = lambda doc, ann: (
            built.append(ann['id']) or Gtk.ListBoxRow())

        self.ai_page.rebuild_list()
        self.assertEqual(built, ['a'])
        self.assertEqual(self.view.list_stack.get_visible_child_name(), 'list')
        self.assertTrue(self.view.send_all_button.get_visible())

        built.clear()
        self.view.list_toggle.set_active_name('history')
        self.assertEqual(built, ['b'])
        self.assertEqual(self.view.list_stack.get_visible_child_name(), 'list')
        self.assertFalse(self.view.send_all_button.get_visible())

        self.workspace.get_annotation_entries.return_value = []
        self.ai_page.rebuild_list()
        self.assertEqual(
            self.view.list_stack.get_visible_child_name(), 'history_empty')
        self.view.list_toggle.set_active_name('current')
        self.assertEqual(self.view.list_stack.get_visible_child_name(), 'empty')
        self.assertFalse(self.view.send_all_button.get_visible())

    def test_send_all_only_sends_current_tab_entries(self):
        document = mock.Mock()
        active = {'id': 'a', 'sent': False}
        sent = {'id': 'b', 'sent': True}
        self.workspace.get_annotation_entries.return_value = [
            (document, active), (document, sent)]
        self.ai_page.sender = mock.Mock()
        self.ai_page.on_send_all_clicked(None)
        self.ai_page.sender.send_annotations.assert_called_once_with(
            [(document, active)])

    def test_history_context_actions_wire_resend_and_last_prompt(self):
        self.ai_page.sender = mock.Mock()
        self.ai_page.on_view_last_prompt_clicked = mock.Mock()
        self.ai_page._on_ctx_resend_last(None, None)
        self.ai_page._on_ctx_view_prompt(None, None)
        self.ai_page.sender.resend_last.assert_called_once_with()
        self.ai_page.on_view_last_prompt_clicked.assert_called_once_with(None)

    def test_sent_row_label_and_undo_resend_view_prompt_wiring(self):
        model = mock.Mock()
        model.get_tooltip_text.return_value = 'tip'
        model.get_number.return_value = 3
        model.get_line_range.return_value = (2, 2)
        model.get_text.return_value = 'two'
        document = mock.Mock()
        document.ai_annotations = model
        document.get_displayname.return_value = 'doc.tex'
        document.get_filename.return_value = '/tmp/doc.tex'
        annotation = {'id': 'a', 'number': 3, 'comment': '', 'preset': None,
                      'sent': True}
        row = self.ai_page._build_row(document, annotation)
        labels = []

        def collect(widget):
            if isinstance(widget, Gtk.Label):
                labels.append(widget.get_label())
            child = widget.get_first_child()
            while child is not None:
                collect(child)
                child = child.get_next_sibling()

        collect(row)
        self.assertIn('Sent — waiting for the agent', labels)
        # 历史批注行的发送按钮语义改为重新发送。
        button_tooltips = []

        def collect_tooltips(widget):
            tooltip = widget.get_tooltip_text()
            if tooltip:
                button_tooltips.append(tooltip)
            child = widget.get_first_child()
            while child is not None:
                collect_tooltips(child)
                child = child.get_next_sibling()

        collect_tooltips(row)
        self.assertIn('Resend this annotation', button_tooltips)

        # 删除快照 → Toast Undo 恢复
        snapshot = {'text': 'two', 'number': 3}
        model.snapshot_for_undo.return_value = snapshot
        model.restore.return_value = {'id': 'b'}
        self.ai_page.sender = mock.Mock()
        self.ai_page._ctx_entry = (document, annotation)
        with mock.patch.object(self.ai_page, '_show_undo_delete_toast') as toast:
            self.ai_page._on_ctx_delete(None, None)
        toast.assert_called_once_with()
        model.snapshot_for_undo.assert_called_once_with('a')
        model.remove.assert_called_once_with('a')
        self.assertEqual(self.ai_page._last_deleted, (document, snapshot))
        self.workspace.open_documents.append(document)
        self.ai_page.on_undo_delete_clicked(None)
        model.restore.assert_called_once_with(snapshot)
        self.assertIsNone(self.ai_page._last_deleted)

        self.ai_page.sender.resend_last = mock.Mock()
        self.ai_page.on_resend_last_clicked(None)
        self.ai_page.sender.resend_last.assert_called_once()

        self.ai_page.sender.last_prompt.return_value = 'LAST PROMPT'
        with mock.patch.object(self.ai_page, '_present_last_prompt_dialog') as present:
            self.ai_page.on_view_last_prompt_clicked(None)
        present.assert_called_once_with('LAST PROMPT')
        self.ai_page.sender.last_prompt.return_value = None
        with mock.patch.object(self.ai_page, '_toast') as toast:
            self.ai_page.on_view_last_prompt_clicked(None)
        toast.assert_called_once_with('No prompt has been sent yet')

    def test_undo_delete_failure_toasts(self):
        model = mock.Mock()
        model.restore.return_value = None
        document = mock.Mock()
        document.ai_annotations = model
        self.workspace.open_documents.append(document)
        self.ai_page._last_deleted = (document, {'text': 'x'})
        self.ai_page.sender = mock.Mock()
        self.ai_page.sender.can_resend.return_value = False
        self.ai_page.sender.has_last_prompt.return_value = False
        self.ai_page._toast = mock.Mock()
        self.ai_page.on_undo_delete_clicked(None)
        self.ai_page._toast.assert_called_once_with('Could not restore the annotation')

    def test_undo_delete_toast_has_action_button(self):
        overlay = mock.Mock()
        main_window = SimpleNamespace(toast_overlay=overlay)
        with mock.patch(
                'setzer.workspace.sidebar.ai_page.ai_page.ServiceLocator.get_main_window',
                return_value=main_window), \
             mock.patch('setzer.workspace.sidebar.ai_page.ai_page.Adw.Toast') as toast_cls:
            self.ai_page._show_undo_delete_toast()
        toast = toast_cls.new.return_value
        toast.set_button_label.assert_called_once_with('Undo')
        toast.connect.assert_any_call(
            'button-clicked', self.ai_page.on_undo_delete_clicked)
        overlay.add_toast.assert_called_once_with(toast)
        self.assertIs(self.ai_page._undo_toast, toast)
        # 连续删除时旧 Toast 被撤下，避免点击旧 Undo 恢复成最新快照。
        with mock.patch(
                'setzer.workspace.sidebar.ai_page.ai_page.ServiceLocator.get_main_window',
                return_value=main_window), \
             mock.patch('setzer.workspace.sidebar.ai_page.ai_page.Adw.Toast'):
            self.ai_page._show_undo_delete_toast()
        toast.dismiss.assert_called_once_with()

    def test_new_session_button_adds_tab(self):
        before = len(self.manager.sessions)
        self.manager.new_session()
        self.assertEqual(len(self.manager.sessions), before + 1)
        # 标签页随 session_added 同步新增。
        self.assertEqual(self.ai_page.terminal_tabs.tab_view.get_n_pages(), before + 1)


if __name__ == '__main__':
    unittest.main()
