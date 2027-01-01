#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''「接入本地 Agent 或编辑器」原生弹窗（对应 WebUI 的 Agent… 对话框）。

默认零配置：直接复用 NeoSetzer 内置的 Agent CLI 启动能力（偏好设置里已配置的
``ai_fix_active_tool``、内嵌 VTE 会话 ``AgentSessions``、工具冲突确认与外部系统
终端回退），并直接在**原项目目录**启动 Agent —— 不复制项目、不起后台镜像进程，
依靠 TeXWerk 服务端的磁盘监听与 Yjs 落盘实时同步到 WebUI。

跨电脑接入或外部编辑器想单独镜像一份的目录与命令收在底部可折叠分组中。
'''

import os
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk

from setzer.ai_fix import agent_runner
from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.agent_mirror import (
    build_remote_command, default_mirror_folder, get_mirror_manager,
    launch_direct_collab_agent, session_url_for_mirror)
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers import clipboard as clipboard_helper, uri_launcher
from setzer.helpers import path as path_helpers

def _(s):
    import builtins
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


class AgentMirrorDialog(DialogView):
    '''与 Sharing 弹窗同风格的居中浮窗（boxed-list 分组 + 语义色按钮）。'''

    def __init__(self, main_window, session, workspace=None, manager=None):
        DialogView.__init__(self, main_window)
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(660))
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Agent / Local Editor')))

        self._session = session
        self._workspace = workspace
        self._manager = manager or get_mirror_manager()
        self._poll_source = None
        self._launch_poll_source = None
        self._launching = False
        self.root_dir = getattr(session, 'root_dir', '') or ''

        self.project_id = getattr(session, 'project_id', None) or 'project'
        self.user_name = getattr(session, 'user_name', None) or ''
        self.share_url = getattr(session, 'share_url', None) or ''
        local_base = getattr(session, 'base_url', None) or self.share_url
        self.local_session_url = session_url_for_mirror(
            local_base, self.project_id, user_name=self.user_name)
        self.policy = getattr(session, 'web_compile_policy', None) or 'auto'
        settings = getattr(session, 'settings', None)
        self.texwerk_dir = ''
        self.node_path = ''
        if settings is not None:
            try:
                self.texwerk_dir = settings.get_value(
                    'preferences', 'texwerk_directory') or ''
                self.node_path = settings.get_value(
                    'preferences', 'texwerk_node_path') or ''
            except Exception:
                pass
        if not self.texwerk_dir:
            self.texwerk_dir = getattr(getattr(session, 'server', None), 'texwerk_dir', '') or ''

        auto_folder = default_mirror_folder(self.project_id, self.local_session_url)
        folder_name = self._rel_folder_name(auto_folder)
        self.command = build_remote_command(
            self.share_url or local_base, self.project_id,
            folder=folder_name, user_name=self.user_name)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_box.set_valign(Gtk.Align.START)
        margin = UIZoomManager.scale_px(12)
        content_box.set_margin_top(margin)
        content_box.set_margin_bottom(margin)
        content_box.set_margin_start(margin)
        content_box.set_margin_end(margin)
        content_box.set_spacing(UIZoomManager.scale_px(12))
        self.content_box = content_box

        intro = Gtk.Label(xalign=0)
        intro.set_wrap(True)
        intro.set_label(_(
            'Launch your configured AI agent CLI using NeoSetzer\'s built-in agent terminal, '
            'working directly in the live project folder. No copy is made and no command '
            'line or path setup is needed.'))
        content_box.append(intro)

        # 1. 一键启动内置 Agent CLI（主流程）
        agent_group = Adw.PreferencesGroup(title=_('AI Agent on This Computer'))
        agent_list = self._boxed_list()
        agent_group.add(agent_list)
        content_box.append(agent_group)

        self.tool_row = Adw.ActionRow(title=_('Agent CLI'))
        agent_list.append(self.tool_row)

        self.mirror_info_row = Adw.ActionRow(title=_('Project Folder'))
        self.mirror_info_row.set_subtitle(path_helpers.collapse_home(self.root_dir))
        self.mirror_info_row.set_tooltip_text(self.root_dir)
        self.open_folder_icon_button = Gtk.Button(icon_name='folder-open-symbolic')
        self.open_folder_icon_button.set_valign(Gtk.Align.CENTER)
        self.open_folder_icon_button.set_tooltip_text(_('Open the project folder in the file manager'))
        self.open_folder_icon_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Open Folder')])
        self.open_folder_icon_button.connect('clicked', lambda _b: self._open_path(self.root_dir))
        self.mirror_info_row.add_suffix(self.open_folder_icon_button)
        self.mirror_info_row.set_activatable_widget(self.open_folder_icon_button)
        agent_list.append(self.mirror_info_row)

        action_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        action_box.set_margin_top(UIZoomManager.scale_px(2))

        self.launch_agent_button = Gtk.Button(label=_('Launch Agent'))
        self.launch_agent_button.add_css_class('suggested-action')
        self.launch_agent_button.set_tooltip_text(_(
            "Launch your configured agent CLI directly in the project folder with collaboration instructions"))
        self.launch_agent_button.connect('clicked', self._on_launch_agent_clicked)
        action_box.append(self.launch_agent_button)

        secondary_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.stop_mirror_button = Gtk.Button(label=_('Stop Mirror'))
        self.stop_mirror_button.set_hexpand(True)
        self.stop_mirror_button.set_tooltip_text(
            _('Stop the background mirror process without deleting any files'))
        self.stop_mirror_button.connect('clicked', self._on_stop_local_clicked)
        secondary_row.append(self.stop_mirror_button)

        self.open_prefs_button = Gtk.Button(label=_('Open Preferences'))
        self.open_prefs_button.set_hexpand(True)
        self.open_prefs_button.set_tooltip_text(
            _('Open Preferences to choose or configure an installed agent CLI'))
        self.open_prefs_button.connect('clicked', self._on_open_preferences_clicked)
        secondary_row.append(self.open_prefs_button)
        self.secondary_row = secondary_row
        action_box.append(secondary_row)

        self.local_status_label = Gtk.Label(xalign=0)
        self.local_status_label.set_wrap(True)
        self.local_status_label.add_css_class('caption')
        self.local_status_label.add_css_class('dimmed')
        action_box.append(self.local_status_label)

        self.content_box.insert_child_after(action_box, agent_group)

        # 2. 手动目录 / 外部编辑器 / 另一台电脑（折叠在 ExpanderRow 内）
        manual_list = self._boxed_list()
        manual_list.set_margin_top(UIZoomManager.scale_px(4))
        self.expander_row = Adw.ExpanderRow(
            title=_('External Editor or Another Computer'),
            subtitle=_('Manual folder, mirror-only mode or terminal command'))
        manual_list.append(self.expander_row)
        content_box.append(manual_list)

        self.folder_row = Adw.EntryRow(title=_('Mirror Folder'))
        self.folder_row.set_text(auto_folder)
        self.folder_row.set_tooltip_text(_('Local folder to keep in sync with the shared session'))
        self.folder_row.connect('notify::text', self._on_folder_text_changed)
        browse_btn = Gtk.Button(icon_name='folder-open-symbolic')
        browse_btn.set_valign(Gtk.Align.CENTER)
        browse_btn.set_tooltip_text(_('Choose Mirror Folder'))
        browse_btn.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Choose Mirror Folder')])
        browse_btn.connect('clicked', self._on_browse_clicked)
        self.folder_row.add_suffix(browse_btn)
        self.expander_row.add_row(self.folder_row)

        manual_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        manual_btn_box.set_margin_start(UIZoomManager.scale_px(12))
        manual_btn_box.set_margin_end(UIZoomManager.scale_px(12))
        manual_btn_box.set_margin_top(UIZoomManager.scale_px(8))
        manual_btn_box.set_margin_bottom(UIZoomManager.scale_px(8))
        self.start_local_button = Gtk.Button(label=_('Start Mirror Only'))
        self.start_local_button.set_hexpand(True)
        self.start_local_button.set_tooltip_text(
            _('Only sync this folder with the session, without launching an AI agent'))
        self.start_local_button.connect('clicked', self._on_start_local_clicked)
        manual_btn_box.append(self.start_local_button)
        self.open_folder_button = Gtk.Button(label=_('Open Folder'))
        self.open_folder_button.set_hexpand(True)
        self.open_folder_button.set_tooltip_text(_('Open the mirror folder in the file manager'))
        self.open_folder_button.connect('clicked', lambda _b: self._open_path(self.selected_folder()))
        manual_btn_box.append(self.open_folder_button)
        manual_row = Gtk.ListBoxRow()
        manual_row.set_activatable(False)
        manual_row.set_child(manual_btn_box)
        self.expander_row.add_row(manual_row)

        remote_caption = Gtk.Label(xalign=0)
        remote_caption.set_wrap(True)
        remote_caption.set_label(_('Run on another computer (requires Node 22+):'))
        remote_caption.set_margin_start(UIZoomManager.scale_px(12))
        remote_caption.set_margin_end(UIZoomManager.scale_px(12))
        remote_caption.set_margin_top(UIZoomManager.scale_px(6))
        rcap_row = Gtk.ListBoxRow()
        rcap_row.set_activatable(False)
        rcap_row.set_child(remote_caption)
        self.expander_row.add_row(rcap_row)

        cmd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        cmd_box.set_margin_start(UIZoomManager.scale_px(12))
        cmd_box.set_margin_end(UIZoomManager.scale_px(12))
        cmd_box.set_margin_bottom(UIZoomManager.scale_px(10))
        self.command_label = Gtk.Label(xalign=0)
        self.command_label.set_wrap(True)
        self.command_label.set_selectable(True)
        self.command_label.add_css_class('monospace')
        self.command_label.add_css_class('caption')
        self.command_label.set_label(self.command)
        cmd_box.append(self.command_label)
        self.copy_command_button = Gtk.Button(label=_('Copy Command'))
        self.copy_command_button.set_halign(Gtk.Align.END)
        self.copy_command_button.set_tooltip_text(_('Copy mirror command to clipboard (requires Node 22+)'))
        self.copy_command_button.connect('clicked', self._on_copy_command_clicked)
        cmd_box.append(self.copy_command_button)
        cmd_row = Gtk.ListBoxRow()
        cmd_row.set_activatable(False)
        cmd_row.set_child(cmd_box)
        self.expander_row.add_row(cmd_row)

        # 3. NeoSetzer 宿主特性说明
        notes_group = Adw.PreferencesGroup(title=_('Notes for NeoSetzer'))
        notes_label = Gtk.Label(xalign=0)
        notes_label.set_wrap(True)
        notes_label.add_css_class('caption')
        notes_label.add_css_class('dimmed')
        notes_label.set_margin_top(UIZoomManager.scale_px(4))
        notes_label.set_margin_bottom(UIZoomManager.scale_px(4))
        notes_label.set_label(self._notes_text())
        self.notes_label = notes_label
        notes_group.add(notes_label)
        content_box.append(notes_group)

        clamp = Adw.Clamp()
        clamp.set_child(content_box)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(clamp)
        self.topbox.append(scrolled)

        connect_listener = getattr(session, 'connect_listener', None)
        if callable(connect_listener):
            connect_listener(self._on_session_changed)
        self.connect('closed', self._on_dialog_closed)
        self.connect('map', self._on_map)
        self.connect('unmap', self._on_unmap)
        self._refresh_tool_row()
        self._refresh_local_status()

    @staticmethod
    def _boxed_list():
        listbox = Gtk.ListBox()
        listbox.add_css_class('boxed-list')
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        return listbox

    @staticmethod
    def _rel_folder_name(folder):
        # 手动命令默认放在当前目录下的项目名文件夹，简短可读。
        from setzer.collab.agent_mirror import mirror_folder_name
        return mirror_folder_name(os.path.basename(folder))

    def _notes_text(self):
        policy_note = {
            'auto': _('Web Compile Requests is Auto: tw compile triggers a NeoSetzer build automatically and waits for it.'),
            'ask': _('Web Compile Requests is Ask Me: tw compile asks for your approval in the Live Collaboration dialog and waits until you approve and NeoSetzer finishes.'),
            'deny': _('Web Compile Requests is Disabled: only NeoSetzer can compile. tw compile reports refusal; the mirror still receives the PDF after your builds.'),
        }.get(self.policy, '')
        return '\n'.join([
            '• ' + _('Works directly in the original project folder (no copy). Saves sync to web collaborators live; tell it in chat when to pause.'),
            '• ' + _('Compile: node .texwerk/tw compile runs through NeoSetzer (PhiTeX) on this computer. {}').format(policy_note),
            '• ' + _('Chat: the agent starts with no preset prompt. Write @agent in the browser Chat tab (or Discuss window) to forward a message to it; it replies with tw say. You can also type directly in its terminal.'),
        ])

    # ---- 设置 / Agent 工具解析 ----

    def _settings(self):
        settings = getattr(self._session, 'settings', None)
        if settings is None and self._get_workspace() is not None:
            settings = getattr(self._get_workspace(), 'settings', None)
        return settings

    def _resolve_tool(self):
        settings = self._settings()
        if settings is None:
            return None
        try:
            tools = settings.get_value('preferences', 'ai_fix_tools')
            active = settings.get_value('preferences', 'ai_fix_active_tool')
        except Exception:
            return None
        return agent_runner.resolve_tool_config(tools, active)

    def _tool_available(self, tool_config):
        return bool(tool_config and agent_runner.check_tool_available(tool_config))

    def _get_workspace(self):
        if self._workspace is not None:
            return self._workspace
        try:
            from setzer.app.service_locator import ServiceLocator
            ws = ServiceLocator.get_workspace()
            if ws is not None:
                self._workspace = ws
        except Exception:
            pass
        if self._workspace is None:
            self._workspace = getattr(self.main_window, 'workspace', None)
        return self._workspace

    def _refresh_tool_row(self):
        tool = self._resolve_tool()
        name = (tool or {}).get('name') or _('None configured')
        available = self._tool_available(tool)
        if available:
            subtitle = _('{tool} is installed and will open in the project folder without a preset prompt').format(tool=name)
            self.open_prefs_button.set_visible(False)
        else:
            subtitle = _('{tool} was not found on this computer. Choose an installed agent in Preferences → General → AI Settings.').format(tool=name)
            self.open_prefs_button.set_visible(True)
        self._sync_secondary_row()
        self.tool_row.set_subtitle(subtitle)
        self.launch_agent_button.set_sensitive(available and not self._launching)
        return available

    # ---- 状态刷新 ----

    def selected_folder(self):
        return self._manager.normalize_folder(self.folder_row.get_text())

    def _on_folder_text_changed(self, *_args):
        self._refresh_local_status()

    def _on_map(self, *_args):
        self._refresh_tool_row()
        self._refresh_local_status()
        if self._poll_source is None:
            self._poll_source = GLib.timeout_add(800, self._on_poll)

    def _on_unmap(self, *_args):
        if self._poll_source is not None:
            GLib.Source.remove(self._poll_source)
            self._poll_source = None

    def _on_poll(self):
        self._refresh_tool_row()
        self._refresh_local_status()
        return self._poll_source is not None

    def _refresh_local_status(self):
        folder = self.selected_folder()
        info = self._manager.status(folder)
        running = info['running']
        self.start_local_button.set_sensitive(not running and not self._launching)
        self.stop_mirror_button.set_sensitive(running)
        self.stop_mirror_button.set_visible(running)
        self.folder_row.set_sensitive(not running and not self._launching)
        self.open_folder_button.set_sensitive(os.path.isdir(folder))
        self.open_folder_icon_button.set_sensitive(os.path.isdir(self.root_dir))
        self._sync_secondary_row()
        if self._launching:
            return
        if running:
            self.local_status_label.set_label(
                _('Manual mirror running in the background (PID {}).').format(info['pid']))
        elif info.get('log_tail'):
            tail = info['log_tail'].splitlines()[-3:]
            self.local_status_label.set_label(
                _('Mirror stopped. Last output: {}').format(' / '.join(tail)))
        else:
            self.local_status_label.set_label(_(
                'Click Launch Agent: your agent opens in the project folder without a preset prompt. Use @agent in Chat to talk to it.'))

    def _sync_secondary_row(self):
        self.secondary_row.set_visible(
            self.stop_mirror_button.get_visible() or self.open_prefs_button.get_visible())

    def _set_launching(self, flag, label=None):
        self._launching = flag
        self.launch_agent_button.set_label(label or _('Launch Agent'))
        if flag:
            self.launch_agent_button.set_sensitive(False)
        else:
            self._refresh_tool_row()
        self._refresh_local_status()

    # ---- 一键 Launch Agent 流程（直接在原项目目录工作）----

    def _on_launch_agent_clicked(self, _button):
        if self._launching:
            return
        if not self._refresh_tool_row():
            self.local_status_label.set_label(_(
                'Selected agent CLI is not installed. Open Preferences to pick an available one.'))
            return
        self._set_launching(True, _('Starting Agent…'))
        self.local_status_label.set_label(_(
            'Preparing tw helper in .texwerk and starting the agent directly in the project folder…'))
        try:
            launch_direct_collab_agent(
                self._session,
                workspace=self._get_workspace(),
                on_done=self._on_direct_launch_done,
            )
        except Exception as error:
            self._on_direct_launch_done(False, str(error), {})

    def _on_direct_launch_done(self, ok, message, info):
        if ok:
            self._toast(message or _('Agent launched'))
            self.close()
            return
        self._set_launching(False)
        self.local_status_label.set_label(
            message or _('Could not launch the agent CLI'))

    def _open_path(self, path):
        if path and os.path.isdir(path):
            uri_launcher.open_uri(GLib.filename_to_uri(path, None),
                                  self.main_window)

    def _toast(self, message):
        try:
            win = self.main_window
            overlay = getattr(win, 'toast_overlay', None)
            if overlay is None and win is None:
                from setzer.app.service_locator import ServiceLocator
                mw = ServiceLocator.get_main_window()
                overlay = getattr(mw, 'toast_overlay', None) if mw is not None else None
            if overlay is not None and message:
                overlay.add_toast(Adw.Toast.new(GLib.markup_escape_text(str(message), -1)))
        except Exception:
            pass

    # ---- 手动镜像 / 目录 / 命令 ----

    def _show_mirror_start_error(self, error):
        messages = {
            'already_running': _('A mirror is already running in this folder'),
            'node_missing': _('Node 22+ executable was not found on this computer'),
            'bridge_missing': _('Mirror bridge script not found in TeXWerk dist/. Run npm run build in your TeXWerk folder.'),
            'invalid_folder': _('Choose a valid mirror folder'),
        }
        self.local_status_label.set_label(
            messages.get(error, _('Could not start local mirror: {}').format(error)))
        self._refresh_local_status()

    def _on_start_local_clicked(self, _button):
        folder = self.selected_folder()
        result = self._manager.start(
            folder, self.texwerk_dir, self.node_path, self.local_session_url)
        if not result.get('ok'):
            self._show_mirror_start_error(result.get('error'))
            return
        self._refresh_local_status()

    def _on_stop_local_clicked(self, _button):
        self._manager.stop(self.selected_folder())
        self._refresh_local_status()

    def _on_browse_clicked(self, _button):
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Choose Mirror Folder'))
        current = self.selected_folder()
        if os.path.isdir(current):
            dialog.set_initial_folder(Gio.File.new_for_path(current))
        parent = self.main_window if isinstance(self.main_window, Gtk.Window) else self.get_root()
        dialog.select_folder(parent, None, self._on_folder_chosen)

    def _on_folder_chosen(self, dialog, result):
        try:
            gfile = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = gfile.get_path() if gfile is not None else None
        if path:
            self.folder_row.set_text(path)
            self._refresh_local_status()

    def _on_open_preferences_clicked(self, _button):
        try:
            from setzer.dialogs.dialog_locator import DialogLocator
            DialogLocator.get_dialog('preferences').run()
        except Exception:
            pass

    def _on_copy_command_clicked(self, button):
        if not clipboard_helper.copy_text(self.command):
            return
        button.set_label(_('Copied'))
        GLib.timeout_add_seconds(2, self._reset_copy_label, button)

    @staticmethod
    def _reset_copy_label(button):
        try:
            button.set_label(_('Copy Command'))
        except Exception:
            pass
        return False

    # ---- 生命周期清理 ----

    def _on_session_changed(self, session):
        # 停止共享后后台桥接没有存在的意义，自动停掉对应会话的镜像。
        if getattr(session, 'state', 'active') != 'active':
            self._manager.stop_for_session(self.local_session_url)
            GLib.idle_add(self._refresh_local_status_safe)

    def _refresh_local_status_safe(self):
        self._refresh_tool_row()
        self._refresh_local_status()
        return False

    def _on_dialog_closed(self, *_args):
        for source in (self._poll_source, self._launch_poll_source):
            if source is not None:
                GLib.Source.remove(source)
        self._poll_source = None
        self._launch_poll_source = None
        self._launching = False
        disconnect = getattr(self._session, 'disconnect_listener', None)
        if callable(disconnect):
            disconnect(self._on_session_changed)
