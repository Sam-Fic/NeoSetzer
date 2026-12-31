#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''主菜单分享入口、可选顶栏「共享项目」按钮与居中的协作共享对话框（含二维码）。

遵循 docs/ui-guidelines.md：
- 复用 DialogView（Adw.Dialog + HeaderBar），与设置页同类的居中浮窗、boxed-list 分组卡片。
- 语义色与 libadwaita 标准类（heading / dimmed / caption / suggested-action /
  boxed-list），不写硬编码 UI 颜色与字号。
- 一个视图至多一个强强调按钮（未共享时是 Start Sharing，共享中不刷红/绿）。
- 弹窗只保留右上角默认 X 作为唯一关闭入口（Esc 原生支持），不再额外加 Close 按钮；
  展开期间不重建正在编辑的输入框（仅按结构 key 变化重建，动态字段原地更新）。
'''

import os
import threading
import time
import traceback
from urllib.parse import urlsplit

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.availability import is_collab_enabled
from setzer.collab.collab_capsule import (
    CollabPresenceCapsule, is_path_in_root, jump_to_peer)
from setzer.collab.qr import QRCodeWidget
from setzer.collab.server import (
    TEXWERK_URL, check_texwerk_dir, default_user_name, is_platform_supported,
    probe_texwerk)
from setzer.collab.session import (
    collect_shared_project_dirs, project_directory_for_document)
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers import install_prompts, toast


def _label_spin_steppers(widget):
    '''给 Adw.SpinRow 内嵌 SpinButton 的加减图标按钮补 tooltip（满足图标按钮提示规范）。'''
    if isinstance(widget, Gtk.Button):
        icon = widget.get_icon_name() or ''
        if icon == 'value-decrease-symbolic':
            widget.set_tooltip_text(_('Decrease'))
        elif icon == 'value-increase-symbolic':
            widget.set_tooltip_text(_('Increase'))
    child = widget.get_first_child()
    while child is not None:
        _label_spin_steppers(child)
        child = child.get_next_sibling()


class CollabShareDialog(DialogView):
    '''设置页风格的居中协作对话框：M 档宽度 + 分组 boxed-list + 滚动视口。'''

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)
        # 宽度 M 档 600（§6.5 preferences 风格）。
        # 高度跟随内容：follows_content_size 让弹窗随共享状态收缩或展开——未共享
        # （只有表单卡）时贴着内容高度，不再留出大片空白；共享中（二维码卡 + 成员
        # 列表 + 说明区）自然撑到 700 的上限，超出在滚动区滚动。
        # 700 是内容上限（共享中二维码卡约 240 + 表单卡 + 链接行 + 说明区），
        # 不是固定高度：set_content_height 在 follows_content_size 下只作上限用。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(700))
        self.set_follows_content_size(True)
        self.set_can_focus(False)
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Live Collaboration')))

        # 左上角 HeaderBar 按钮：仅保留共享开关；评论与聊天入口已移至编辑区右上角的
        # CollabPresenceCapsule（由 CollabHeaderController 管理）。
        self.share_toggle_button = Gtk.Button(label=_('Start Sharing'))
        self.share_toggle_button.add_css_class('suggested-action')
        self.share_toggle_button.set_valign(Gtk.Align.CENTER)
        self.share_toggle_button.set_tooltip_text(_('Start Sharing'))
        self.headerbar.pack_start(self.share_toggle_button)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_box.set_valign(Gtk.Align.START)
        margin = UIZoomManager.scale_px(12)
        self.content_box.set_margin_top(margin)
        self.content_box.set_margin_bottom(margin)
        self.content_box.set_margin_start(margin)
        self.content_box.set_margin_end(margin)
        self.content_box.set_spacing(UIZoomManager.scale_px(12))

        content_clamp = Adw.Clamp()
        content_clamp.set_child(self.content_box)
        # follows_content_size 下弹窗宽度跟着内容的最小宽度走；可换行的标签
        # 最小宽度会塌到一两个字符（中文逐字断行），整个弹窗被挤成一条竖缝。
        # 给内容限宽块一个最小宽度，弹窗宽度才稳定在 600。
        content_clamp.set_size_request(UIZoomManager.scale_px(600), -1)

        scrolled_window = Gtk.ScrolledWindow()
        scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled_window.set_vexpand(True)
        # 高度跟随内容：natural height 交给内容本身（弹窗才能跟着收缩），
        # 超过 700 才滚动。
        scrolled_window.set_propagate_natural_height(True)
        scrolled_window.set_max_content_height(UIZoomManager.scale_px(700))
        scrolled_window.set_child(content_clamp)
        self.topbox.append(scrolled_window)


def _collab_api_base(session):
    return (getattr(session, 'base_url', None)
            or (getattr(session, 'share_url', '') or '').split('?', 1)[0].rstrip('/'))


class CollabHeaderController(object):

    def __init__(self, workspace, headerbar_view):
        self.workspace = workspace
        self.headerbar_view = headerbar_view
        self.settings = workspace.settings
        self.button = headerbar_view.share_button

        self.dialog = CollabShareDialog(ServiceLocator.get_main_window())
        self._content = self.dialog.content_box

        self._built_key = None
        self._observed_session = None
        self._texwerk_probe = None
        self._texwerk_probe_at = 0.0
        self._probe_serial = 0
        self._directory_debounce = None

        # 动态控件引用（原地更新，不随文字刷新重建整棵子树）
        self._link_entry = None
        self._status_label = None
        self._install_row = None
        self._members_label = None
        self._members_group = None
        self._members_list = None
        self._members_key = None
        self._member_role_rows = {}
        self._syncing_member_role = False
        self._comments_label = None
        self._compile_label = None
        self._form_list = None
        self._user_entry = None
        self._scope_row = None
        self._port_row = None
        self._web_compile_row = None
        self._pending_box = None
        self._agent_button = None
        self._pending_label = None
        self._compiler_info_label = None
        self._qr_box = None
        self._qr_widget = None
        self._qr_hint_label = None

        # 编辑区右上角协作者悬浮胶囊：单实例跟随当前活动文档的 overlay 挂载。
        self.capsule = CollabPresenceCapsule(on_person_clicked=self._on_capsule_person_clicked)
        self._capsule_doc = None
        self._capsule_timer_id = None
        self._capsule_zoom = UIZoomManager.zoom_level

        self.dialog.share_toggle_button.connect('clicked', self._on_header_share_clicked)
        self.capsule.discuss_button.connect('clicked', self._on_open_discuss_clicked)

        self.button.connect('clicked', self._on_share_button_clicked)
        for sig in ('new_active_document', 'document_removed', 'root_state_change'):
            self.workspace.connect(sig, lambda *_args: self.update_visibility())
        try:
            self.workspace.connect('preview_presentation_changed', lambda *_args: self._update_capsule())
        except Exception:
            pass
        self.settings.connect('settings_changed', self._on_settings_changed)
        self.update_visibility()

    # ---------- 按钮显隐与状态 ----------

    def update_visibility(self):
        active = self.workspace.get_active_document()
        has_file = bool(active is not None and active.get_filename())
        enabled = is_collab_enabled(self.settings)
        self.button.set_visible(has_file and enabled)
        self._refresh_button_appearance()
        self._sync_session_subscription()
        self._update_capsule()

    def _refresh_button_appearance(self):
        session = self.workspace.get_collab_session() or self._observed_session
        active = session is not None and session.state == 'active'
        icon = 'screen-shared-symbolic' if active else 'connected-dots-symbolic'
        if self.button.get_icon_name() != icon:
            self.button.set_icon_name(icon)
        if active and session.share_url:
            tip = _('Live collaboration active — show share link')
        elif session is not None and session.state in ('starting', 'connecting'):
            tip = _('Starting live collaboration…')
        else:
            tip = _('Share Project for Live Collaboration')
        self.button.set_tooltip_text(tip)
        self.button.update_property([Gtk.AccessibleProperty.LABEL], [tip])

    def _on_settings_changed(self, settings, parameter=None):
        if UIZoomManager.zoom_level != self._capsule_zoom:
            self._capsule_zoom = UIZoomManager.zoom_level
            self.capsule.apply_metrics()
        if isinstance(parameter, tuple) and len(parameter) == 3:
            section, item, _value = parameter
            if section == 'preferences' and item in ('collab_enabled', None):
                if not is_collab_enabled(self.settings):
                    self._shutdown_feature_ui()
        self.update_visibility()
        return False

    def _shutdown_feature_ui(self):
        '''总开关关闭时收回所有仍在显示/运行的协作 UI 与后台会话。'''
        try:
            if self.dialog.get_mapped():
                self.dialog.close()
        except Exception:
            pass
        stop = getattr(self.workspace, 'stop_collab_session', None)
        if callable(stop):
            try:
                stop()
            except Exception:
                pass
        close_discuss = getattr(self.workspace, 'close_collab_discuss_window', None)
        if callable(close_discuss):
            try:
                close_discuss()
            except Exception:
                pass

    def _on_share_button_clicked(self, button):
        self.open_dialog()

    def open_dialog(self):
        '''居中弹出原来的 Live Collaboration 独立共享窗口（Start Sharing 等配置保留在弹窗中）。'''
        if not is_collab_enabled(self.settings):
            return
        self._probe_texwerk_async(force=True)
        session = self.workspace.get_collab_session()
        refresh = getattr(session, 'refresh_awareness', None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass
        self._rebuild_if_needed(force=True)
        self._update_dynamic_labels()
        parent = self.button.get_root()
        if not isinstance(parent, Gtk.Window):
            parent = ServiceLocator.get_main_window()
        if isinstance(parent, Gtk.Window):
            self.dialog.present(parent)

    # ---------- TeXWerk 探测缓存 ----------

    def _texwerk_settings(self):
        directory = (self.settings.get_value('preferences', 'texwerk_directory') or '').strip()
        node_path = (self.settings.get_value('preferences', 'texwerk_node_path') or '').strip()
        return directory, node_path

    def _is_texwerk_ready_fast(self):
        directory, _node = self._texwerk_settings()
        ok, _reason = check_texwerk_dir(directory)
        return ok and (self._texwerk_probe is None or self._texwerk_probe.get('ok', False)
                       or time.monotonic() - self._texwerk_probe_at > 30)

    def _probe_texwerk_async(self, force=False):
        directory, node_path = self._texwerk_settings()
        now = time.monotonic()
        if (not force and self._texwerk_probe is not None
                and self._texwerk_probe.get('texwerk_dir') == (os.path.realpath(directory) if directory else '')
                and now - self._texwerk_probe_at < 5):
            return
        self._probe_serial += 1
        serial = self._probe_serial
        self._texwerk_probe_at = now

        def worker():
            info = probe_texwerk(directory, node_path)
            GLib.idle_add(self._apply_probe, serial, info)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_probe(self, serial, info):
        if serial != self._probe_serial:
            return False
        self._texwerk_probe = info
        self._texwerk_probe_at = time.monotonic()
        self._rebuild_if_needed(force=True)
        return False

    # ---------- 会话订阅 ----------

    def _sync_session_subscription(self):
        session = self.workspace.get_collab_session()
        if session is self._observed_session:
            return
        if self._observed_session is not None:
            self._observed_session.disconnect_listener(self._on_session_changed)
        self._observed_session = session
        if session is not None:
            session.connect_listener(self._on_session_changed)

    def _on_session_changed(self, session):
        if session is not self._observed_session:
            return
        self._refresh_button_appearance()
        self._rebuild_if_needed(force=False)
        self._update_dynamic_labels()
        self._update_capsule()

    # ---------- Popover 内容 ----------

    def _clear_content(self):
        child = self._content.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._content.remove(child)
            child = nxt
        self._link_entry = None
        self._status_label = None
        self._install_row = None
        self._members_label = None
        self._members_group = None
        self._members_list = None
        self._members_key = None
        self._member_role_rows = {}
        self._syncing_member_role = False
        self._comments_label = None
        self._compile_label = None
        self._form_list = None
        self._user_entry = None
        self._scope_row = None
        self._port_row = None
        self._web_compile_row = None
        self._pending_box = None
        self._agent_button = None
        self._pending_label = None
        self._compiler_info_label = None
        self._qr_box = None
        self._qr_widget = None
        self._qr_hint_label = None

    def _structure_key(self):
        if not is_platform_supported():
            # 非 Linux 平台没有 bwrap，服务端起不来：直接给不支持说明与 WSL2
            # 指引，不再展示「选 TeXWerk 目录」的表单。
            return ('unsupported', 'idle')
        session = self._observed_session
        state = session.state if session is not None else 'idle'
        if state in ('starting', 'connecting', 'stopping'):
            phase = 'starting'
        elif state == 'active':
            phase = 'active'
        elif state == 'error':
            phase = 'error'
        else:
            phase = 'idle'
        ready = (self._texwerk_probe.get('ok', False) if self._texwerk_probe is not None
                 else self._is_texwerk_ready_fast())
        if not ready:
            return ('setup', phase)
        return ('ready', phase)

    def _rebuild_if_needed(self, force=False):
        self._sync_session_subscription()
        key = self._structure_key()
        if not force and key == self._built_key:
            return
        self._built_key = key
        self._build_content(key)

    def _rebuild_view(self):
        self._rebuild_if_needed(force=True)

    def _build_content(self, key):
        self._clear_content()
        mode, phase = key

        if mode == 'unsupported':
            self._build_unsupported_section()
        elif mode == 'setup':
            self._build_setup_section()
        else:
            self._build_ready_form(disabled=(phase in ('starting', 'active')))

            if phase in ('idle', 'error'):
                session = self._observed_session
                if phase == 'error' and session is not None:
                    err = Gtk.Label(xalign=0)
                    err.set_wrap(True)
                    err.add_css_class('caption')
                    err.add_css_class('error')
                    detail = session.state_detail or ''
                    err.set_label(_('Could not start collaboration: {reason}').format(
                        reason=self._friendly_reason(detail)))
                    err.set_tooltip_text(detail)
                    self._content.append(err)

                info = Gtk.Label(xalign=0)
                info.set_wrap(True)
                info.add_css_class('caption')
                info.add_css_class('dimmed')
                active_doc = self.workspace.get_active_document()
                folder = project_directory_for_document(self.workspace, active_doc) or ''
                projects = collect_shared_project_dirs(self.workspace, folder) if folder else []
                names = [os.path.basename(path.rstrip(os.sep)) or path
                         for _pid, path in projects]
                preview = ', '.join(names[:4])
                if len(names) > 4:
                    preview += ', …'
                if names:
                    folder_text = _('Sharing {count} open project(s): {names}').format(
                        count=len(names), names=preview)
                    folder_text += '\n' + _(
                        'The share link opens a project list (no ?project= suffix). '
                        'Projects opened after sharing starts are not included.')
                else:
                    folder_text = ''
                if folder:
                    folder_text += '\n' + _('TeXWerk stores its metadata in .texwerk and initializes Git if the folder has none. Your folder is not moved.')
                info.set_label(folder_text)
                if projects:
                    info.set_tooltip_text('\n'.join(path for _pid, path in projects))
                elif folder:
                    info.set_tooltip_text(folder)
                self._content.append(info)

            elif phase == 'starting':
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                spinner = Gtk.Spinner()
                spinner.start()
                row.append(spinner)
                label = Gtk.Label(label=_('Starting TeXWerk and syncing open files…'), xalign=0)
                label.set_wrap(True)
                label.set_hexpand(True)
                row.append(label)
                self._content.append(row)
                stop_btn = Gtk.Button(label=_('Cancel'), hexpand=True)
                stop_btn.set_tooltip_text(_('Cancel'))
                stop_btn.connect('clicked', self._on_stop_clicked)
                self._content.append(stop_btn)

            elif phase == 'active':
                session = self._observed_session
                link_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                self._link_entry = Gtk.Entry()
                self._link_entry.set_editable(False)
                self._link_entry.set_hexpand(True)
                self._link_entry.set_text(session.share_url or '')
                self._link_entry.set_tooltip_text(session.share_url or '')
                link_row.append(self._link_entry)

                copy_btn = Gtk.Button()
                copy_btn.set_icon_name('edit-copy-symbolic')
                copy_btn.set_tooltip_text(_('Copy Share Link'))
                copy_btn.update_property([Gtk.AccessibleProperty.LABEL], [_('Copy Share Link')])
                copy_btn.connect('clicked', self._on_copy_link_clicked, copy_btn)
                link_row.append(copy_btn)

                open_btn = Gtk.Button()
                open_btn.set_icon_name('web-browser-symbolic')
                open_btn.set_tooltip_text(_('Open Share Link in Browser'))
                open_btn.update_property([Gtk.AccessibleProperty.LABEL], [_('Open Share Link in Browser')])
                open_btn.connect('clicked', self._on_open_browser_clicked)
                link_row.append(open_btn)
                self._content.append(link_row)

                # 本地 Agent / 编辑器镜像入口（对应 WebUI 的 Agent… 对话框）。
                self._agent_button = Gtk.Button(label=_('Agent / Local Editor…'), hexpand=True)
                self._agent_button.set_tooltip_text(
                    _('Mirror this session to a local folder for an external editor or AI agent'))
                self._agent_button.update_property(
                    [Gtk.AccessibleProperty.LABEL], [_('Agent / Local Editor…')])
                self._agent_button.connect('clicked', self._on_open_agent_mirror_clicked)
                self._content.append(self._agent_button)

                # 扫码加入卡片：仅在链接对其它设备可达且二维码库可用时显示。
                self._qr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
                self._qr_box.set_halign(Gtk.Align.CENTER)
                self._qr_widget = QRCodeWidget(size_px=196)
                self._qr_box.append(self._qr_widget)
                self._qr_hint_label = Gtk.Label(xalign=0)
                self._qr_hint_label.set_wrap(True)
                self._qr_hint_label.set_justify(Gtk.Justification.CENTER)
                self._qr_hint_label.add_css_class('caption')
                self._qr_hint_label.add_css_class('dimmed')
                self._qr_box.append(self._qr_hint_label)
                self._qr_box.set_visible(False)
                self._content.append(self._qr_box)

                self._members_label = Gtk.Label(xalign=0)
                self._members_label.set_wrap(True)
                self._members_label.add_css_class('body')
                self._content.append(self._members_label)

                self._pending_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                self._pending_label = Gtk.Label(xalign=0)
                self._pending_label.set_wrap(True)
                self._pending_box.append(self._pending_label)
                pending_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                approve_btn = Gtk.Button(label=_('Compile Now'), hexpand=True)
                approve_btn.add_css_class('suggested-action')
                approve_btn.set_tooltip_text(_('Compile Now'))
                approve_btn.connect('clicked', lambda *_args: session.approve_compile_requests())
                dismiss_btn = Gtk.Button(label=_('Dismiss'), hexpand=True)
                dismiss_btn.set_tooltip_text(_('Dismiss'))
                dismiss_btn.connect('clicked', lambda *_args: session.dismiss_compile_requests())
                pending_btns.append(approve_btn)
                pending_btns.append(dismiss_btn)
                self._pending_box.append(pending_btns)
                self._pending_box.set_visible(False)
                self._content.append(self._pending_box)

                # 协作者 boxed list 紧接二维码/等待提示展示，方便一眼看到谁在线。直接放进
                # PreferencesGroup、不套内层 ScrolledWindow：否则 .boxed-list 的外扩 box-shadow
                # 四边细线与圆角会被滚动视口裁掉。
                self._members_group = Adw.PreferencesGroup()
                self._members_list = self._new_boxed_list()
                self._members_group.add(self._members_list)
                self._members_group.set_visible(False)
                self._content.append(self._members_group)

                # 安全范围说明与评论/编译状态统一放在协作者列表下方的底部说明区。
                notes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                hint = Gtk.Label(xalign=0)
                hint.set_wrap(True)
                hint.add_css_class('caption')
                hint.add_css_class('dimmed')
                eff_scope = session.server.effective_scope if session.server is not None else 'local'
                if eff_scope == 'lan':
                    hint.set_label(_('LAN mode: anyone on the same Wi-Fi/Ethernet with this link can edit without a password. Your original files update live. If other devices cannot connect, check your system firewall for this port.'))
                elif eff_scope == 'tailscale':
                    hint.set_label(_('Anyone on your Tailscale network with this link can edit in a browser. Your original files update live.'))
                else:
                    hint.set_label(_('Listening on 127.0.0.1: only local browsers (or SSH/tunnel clients) can reach this link.'))
                notes_box.append(hint)

                self._comments_label = Gtk.Label(xalign=0)
                self._comments_label.set_wrap(True)
                self._comments_label.add_css_class('caption')
                self._comments_label.add_css_class('dimmed')
                notes_box.append(self._comments_label)

                self._compile_label = Gtk.Label(xalign=0)
                self._compile_label.set_wrap(True)
                self._compile_label.add_css_class('caption')
                self._compile_label.add_css_class('dimmed')
                notes_box.append(self._compile_label)

                self._compiler_info_label = Gtk.Label(xalign=0)
                self._compiler_info_label.set_wrap(True)
                self._compiler_info_label.add_css_class('caption')
                self._compiler_info_label.add_css_class('dimmed')
                notes_box.append(self._compiler_info_label)
                self._content.append(notes_box)

        self._update_dynamic_labels()

    def _build_unsupported_section(self):
        '''当前平台（Windows / macOS）不支持实时协作时的说明与 WSL2 指引。'''
        title = Gtk.Label(xalign=0)
        title.set_wrap(True)
        title.add_css_class('body')
        title.set_label(_('Live collaboration is only available on Linux.'))
        self._content.append(title)

        hint = Gtk.Label(xalign=0)
        hint.set_wrap(True)
        hint.add_css_class('caption')
        hint.add_css_class('dimmed')
        hint.set_label(_('On Windows, run NeoSetzer inside WSL2 to use live collaboration.'))
        self._content.append(hint)

    def _build_setup_section(self):
        desc = Gtk.Label(xalign=0)
        desc.set_wrap(True)
        desc.set_label(_(
            'Install and build TeXWerk yourself, then choose its folder. '
            'NeoSetzer never downloads or installs TeXWerk and never moves your project.'))
        desc.add_css_class('body')
        self._content.append(desc)

        listbox = self._new_boxed_list()
        dir_row = Adw.EntryRow()
        dir_row.set_title(_('TeXWerk Folder'))
        dir_row.set_text(self.settings.get_value('preferences', 'texwerk_directory') or '')
        dir_row.connect('notify::text', self._on_directory_text)
        listbox.append(dir_row)

        self._install_row = Adw.ActionRow()
        self._install_row.set_title(_('Checking TeXWerk…'))
        prompt_btn = Gtk.Button()
        prompt_btn.set_icon_name('edit-copy-symbolic')
        prompt_btn.set_valign(Gtk.Align.CENTER)
        prompt_btn.set_tooltip_text(_('Copy AI Agent install prompt'))
        prompt_btn.update_property([Gtk.AccessibleProperty.LABEL], [_('Copy AI Agent install prompt')])
        prompt_btn.connect('clicked', self._on_copy_prompt_clicked)
        self._install_row.add_suffix(prompt_btn)

        repo_btn = Gtk.Button(label=_('Repository'))
        repo_btn.set_tooltip_text(_('Repository'))
        repo_btn.set_valign(Gtk.Align.CENTER)
        repo_btn.connect('clicked', self._on_open_repo_clicked)
        self._install_row.add_suffix(repo_btn)
        self._install_row.set_activatable_widget(repo_btn)
        listbox.append(self._install_row)
        self._content.append(listbox)

    def _build_ready_form(self, disabled=False):
        listbox = self._new_boxed_list()
        self._form_list = listbox
        self._user_entry = Adw.EntryRow()
        self._user_entry.set_title(_('Display Name for Collaborators'))
        self._user_entry.set_text(self.settings.get_value('preferences', 'texwerk_user_name') or '')
        placeholder = _('Account name') if default_user_name() else ''
        if placeholder:
            self._user_entry.set_tooltip_text(_('Leave empty to use your account name'))
        self._user_entry.connect('notify::text', self._on_user_name_changed)
        listbox.append(self._user_entry)

        self._scope_row = Adw.ComboRow()
        self._scope_row.set_title(_('Link Reachability'))
        model = Gtk.StringList()
        # 选项文案必须短到能在行尾完整显示：下拉框的当前值宽度由选中项决定，
        # 文案过长会被省略号截断（完整语义见行 tooltip）。
        model.append(_('LAN (same network)'))
        model.append(_('Tailscale network'))
        model.append(_('This computer only'))
        self._scope_row.set_model(model)
        scope_values = ('lan', 'tailscale', 'local')
        scope = self.settings.get_value('preferences', 'texwerk_share_scope')
        self._scope_row.set_selected(
            scope_values.index(scope) if scope in scope_values else 0)
        self._scope_row.connect('notify::selected', self._on_scope_changed)
        listbox.append(self._scope_row)

        self._port_row = Adw.SpinRow()
        self._port_row.set_title(_('Fixed Port'))
        self._port_row.set_subtitle(
            _('0 = auto (starts at 5810); 1024-65535 = fixed for bookmarks'))
        port_adjustment = Gtk.Adjustment(
            value=float(self._configured_port()), lower=0, upper=65535,
            step_increment=1, page_increment=10)
        self._port_row.set_adjustment(port_adjustment)
        self._port_row.set_digits(0)
        self._port_row.set_numeric(True)
        self._port_row.set_value(self._configured_port())
        _label_spin_steppers(self._port_row)
        self._port_row.connect('notify::value', self._on_port_changed)
        listbox.append(self._port_row)

        # 网页端编译策略在共享进行中也可切换，因此不放进 disabled 循环。
        self._web_compile_row = Adw.ComboRow()
        self._web_compile_row.set_title(_('Web Compile Requests'))
        wc_model = Gtk.StringList()
        # 短标签 + 副标题解释语义：值列宽度有限，长文案会被截断。
        wc_model.append(_('Automatic'))
        wc_model.append(_('Ask me first'))
        wc_model.append(_('Disabled'))
        self._web_compile_row.set_model(wc_model)
        wc_values = ('auto', 'ask', 'deny')
        wc = self.settings.get_value('preferences', 'texwerk_web_compile')
        if wc not in wc_values:
            wc = 'auto'
        self._web_compile_row.set_selected(wc_values.index(wc))
        self._web_compile_row.set_subtitle(self._web_compile_subtitle(wc))
        self._web_compile_row.connect('notify::selected', self._on_web_compile_changed)
        listbox.append(self._web_compile_row)

        for row in (self._user_entry, self._scope_row, self._port_row):
            row.set_sensitive(not disabled)
        self._content.append(listbox)
        self._update_combo_tooltips()

    @staticmethod
    def _web_compile_subtitle(policy):
        if policy == 'ask':
            return _('You approve or reject each compile request from browsers')
        if policy == 'deny':
            return _('Browser compile requests are rejected; only NeoSetzer on this computer compiles')
        return _('NeoSetzer on this computer compiles automatically for browser requests')

    @staticmethod
    def _set_combo_tooltip(row, texts):
        '''把当前值的完整说明写进行 tooltip（下拉框里的值被截断时仍可读全）。'''
        if row is None:
            return
        index = row.get_selected()
        if 0 <= index < len(texts):
            row.set_tooltip_text(texts[index])

    def _update_combo_tooltips(self):
        '''下拉框当前值可能因行宽不足被截断：tooltip 给出完整说明。'''
        self._set_combo_tooltip(self._scope_row, [
            _('LAN (Same Network)'),
            _('Tailscale Network (falls back to LAN)'),
            _('This Computer Only (127.0.0.1)'),
        ])
        if self._web_compile_row is not None:
            policy = self.settings.get_value('preferences', 'texwerk_web_compile')
            if policy not in ('auto', 'ask', 'deny'):
                policy = 'auto'
            self._set_combo_tooltip(self._web_compile_row, [
                self._web_compile_subtitle('auto'),
                self._web_compile_subtitle('ask'),
                self._web_compile_subtitle('deny'),
            ])

    @staticmethod
    def _new_boxed_list():
        listbox = Gtk.ListBox()
        listbox.add_css_class('boxed-list')
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        return listbox

    def _update_dynamic_labels(self):
        session = self._observed_session
        if self._install_row is not None:
            if self._texwerk_probe is None:
                self._install_row.set_title(_('Checking TeXWerk…'))
                self._install_row.set_subtitle('')
            elif self._texwerk_probe.get('ok'):
                self._install_row.set_title(_('TeXWerk Ready'))
                node_ver = self._texwerk_probe.get('node_version') or ''
                if self._texwerk_probe.get('external_compile'):
                    self._install_row.set_subtitle(
                        _('Fork ready for PhiTeX host compilation · Node {version}').format(
                            version=node_ver))
                else:
                    self._install_row.set_subtitle(node_ver)
            else:
                self._install_row.set_title(_('TeXWerk Not Ready'))
                self._install_row.set_subtitle(self._friendly_reason(
                    'texwerk_unavailable:' + str(self._texwerk_probe.get('reason') or '')))
        if self._link_entry is not None and session is not None and session.share_url:
            if self._link_entry.get_text() != session.share_url:
                self._link_entry.set_text(session.share_url)
                self._link_entry.set_tooltip_text(session.share_url)
        if self._qr_box is not None and self._qr_widget is not None:
            url = (session.share_url if session is not None else '') or ''
            hostname = (urlsplit(url).hostname or '').lower() if url else ''
            loopback = hostname in ('127.0.0.1', 'localhost', '::1') or hostname.startswith('127.')
            if url and not loopback and self._qr_widget.set_text(url):
                self._qr_box.set_visible(True)
                if self._qr_hint_label is not None:
                    eff_scope = session.server.effective_scope if (
                        session is not None and session.server is not None) else 'lan'
                    if eff_scope == 'tailscale':
                        self._qr_hint_label.set_label(_('Scan with a device on your Tailscale network to join.'))
                    else:
                        self._qr_hint_label.set_label(_('Scan with a phone or tablet on the same Wi-Fi to join.'))
            else:
                self._qr_box.set_visible(False)
        if self._members_label is not None and session is not None:
            members = self._session_members(session)
            stale = bool(getattr(session, 'peers_stale', False))
            if stale:
                # 断线但曾经连上过：保留旧成员列表并标注可能过期，重连收到
                # 新 awareness 后恢复；从未连上过则仍显示等待提示。
                self._members_label.set_label(
                    _('Collaborator list may be out of date'))
                self._members_label.add_css_class('dimmed')
                self._members_label.set_visible(True)
            elif members:
                self._members_label.set_label('')
                self._members_label.remove_css_class('dimmed')
                self._members_label.set_visible(False)
            else:
                self._members_label.set_label(_('Waiting for collaborators to open the link…'))
                self._members_label.remove_css_class('dimmed')
                self._members_label.set_visible(True)
            if self._members_list is not None:
                self._update_member_avatars(members, session, stale=stale)

        if self._comments_label is not None and session is not None:
            count = session.open_comment_count
            base = _('Open comments: {count}').format(count=count) if count else _('No open comments')
            unread = getattr(session, 'unread_chat_count', 0)
            if unread:
                base += ' · ' + _('Unread chat: {count}').format(count=unread)
            self._comments_label.set_label(base)
        if self._compile_label is not None and session is not None:
            comp = session.compile_info or {}
            state = comp.get('state') or 'idle'
            ext_mode = bool(getattr(session, 'external_compile', False))
            if state == 'running':
                text = (_('Compiling with NeoSetzer…') if ext_mode
                        else _('Compiling on server…'))
            elif state == 'done':
                errors = sum(1 for i in comp.get('issues', []) if i.get('level') == 'error')
                if comp.get('ok'):
                    text = _('Last compile succeeded (PDF refreshed in preview).')
                else:
                    text = _('Last compile reported {count} error(s).').format(count=errors)
            else:
                text = (_('Build with NeoSetzer (Ctrl+S / F5) to share the PDF.')
                        if ext_mode
                        else _('Ctrl+S compiles via TeXWerk and refreshes the preview.'))
            self._compile_label.set_label(text)
        if self._compiler_info_label is not None and session is not None:
            if getattr(session, 'external_compile', False):
                self._compiler_info_label.set_label(_(
                    'Compiler & timing are controlled by this computer\'s NeoSetzer (PhiTeX). '
                    'TeXWerk only syncs text and serves PDFs to browsers.'))
            else:
                self._compiler_info_label.set_label(_(
                    'Upstream TeXWerk detected: compilation runs on the TeXWerk server. '
                    'Install the Sam-Fic/texwerk fork to compile locally with PhiTeX.'))
            self._compiler_info_label.set_visible(True)
        if self._web_compile_row is not None:
            policy = self.settings.get_value('preferences', 'texwerk_web_compile')
            if policy not in ('auto', 'ask', 'deny'):
                policy = 'auto'
            self._web_compile_row.set_subtitle(self._web_compile_subtitle(policy))
            self._update_combo_tooltips()
        if self._pending_box is not None and session is not None:
            pending = (session.get_pending_compile_requests()
                       if hasattr(session, 'get_pending_compile_requests') else [])
            self._pending_box.set_visible(bool(pending))
            if pending and self._pending_label is not None:
                names = ', '.join(sorted({p.get('by', '?') for p in pending})[:4])
                self._pending_label.set_label(
                    _('{count} compile request(s) from {names}').format(
                        count=len(pending), names=names))
        self._update_header_buttons()

    def _update_header_buttons(self):
        dialog = self.dialog
        mode, phase = self._structure_key()
        share_btn = dialog.share_toggle_button

        ready = mode == 'ready'
        share_btn.set_visible(ready)
        self._update_discuss_badge(self.capsule.get_visible())
        if not ready:
            return

        if phase == 'active':
            share_btn.set_label(_('Stop Sharing'))
            share_btn.set_tooltip_text(_('Stop Sharing'))
            share_btn.set_sensitive(True)
        else:
            share_btn.set_label(_('Start Sharing'))
            share_btn.set_tooltip_text(_('Start Sharing'))
            share_btn.set_sensitive(phase != 'starting')

    def _update_discuss_badge(self, active):
        session = self._observed_session if active else None
        comments = int(getattr(session, 'open_comment_count', 0) or 0) if session else 0
        unread = int(getattr(session, 'unread_chat_count', 0) or 0) if session else 0
        total = max(0, comments + unread)
        badge = self.capsule.discuss_badge
        if active and total > 0:
            badge.set_label('99+' if total > 99 else str(total))
            badge.set_visible(True)
            parts = []
            if comments > 0:
                parts.append(_('Open comments: {count}').format(count=comments))
            if unread > 0:
                parts.append(_('Unread chat: {count}').format(count=unread))
            tip = _('Open Comments & Chat') + '\n' + '\n'.join(parts)
        else:
            badge.set_visible(False)
            tip = _('Open Comments & Chat')
        self.capsule.discuss_button.set_tooltip_text(tip)
        self.capsule.discuss_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [tip])

    # ---------- 右上角协作者胶囊 ----------

    def _update_capsule(self):
        if not is_collab_enabled(self.settings):
            self.capsule.set_visible(False)
            self._detach_capsule()
            self._update_discuss_badge(False)
            return
        session = self.workspace.get_collab_session()
        active_session = session is not None and getattr(session, 'state', None) == 'active'
        doc = self.workspace.get_active_document()
        is_presentation = False
        try:
            if hasattr(self.workspace, 'is_preview_presentation'):
                is_presentation = bool(self.workspace.is_preview_presentation())
        except Exception:
            is_presentation = False

        doc_view = getattr(doc, 'view', None) if doc is not None else None
        overlay = getattr(doc_view, 'overlay', None) if doc_view is not None else None
        stack = getattr(doc_view, 'content_stack', None) if doc_view is not None else None
        editor_visible = True
        if stack is not None and hasattr(stack, 'get_visible_child_name'):
            try:
                editor_visible = stack.get_visible_child_name() in (None, 'editor')
            except Exception:
                editor_visible = True
        filename = doc.get_filename() if (doc is not None and hasattr(doc, 'get_filename')) else None
        if active_session:
            in_scope = getattr(session, 'is_filename_in_shared_scope', None)
            if callable(in_scope):
                in_root = bool(in_scope(filename))
            else:
                in_root = is_path_in_root(filename, getattr(session, 'root_dir', None))
        else:
            in_root = False

        if not (active_session and doc is not None and in_root and overlay is not None
                and editor_visible and not is_presentation):
            self.capsule.set_visible(False)
            self._detach_capsule()
            self._update_discuss_badge(False)
            return

        # Gtk.Overlay 按加入顺序绘制（后加入者在最上层）。远端光标层由
        # cursors.py 在 awareness 消息里按需创建，可能晚于胶囊挂载；此处始终
        # 把胶囊提到 overlay 末尾，避免光标竖线/名牌胶囊盖住头像胶囊。
        if self.capsule.get_parent() is not overlay:
            self._detach_capsule()
            overlay.add_overlay(self.capsule)
        elif overlay.get_last_child() is not self.capsule:
            overlay.remove_overlay(self.capsule)
            overlay.add_overlay(self.capsule)
        overlay.set_measure_overlay(self.capsule, False)
        self._capsule_doc = doc
        self.capsule.set_visible(True)
        self.capsule.refresh_people(session)
        self.capsule.update_sticky_margin(getattr(doc, 'sticky_scroll', None))
        self._update_discuss_badge(True)
        self._start_capsule_timer()

    def _detach_capsule(self):
        parent = self.capsule.get_parent()
        if parent is not None:
            if isinstance(parent, Gtk.Overlay):
                parent.remove_overlay(self.capsule)
            else:
                parent.remove(self.capsule)
        self._capsule_doc = None

    def _start_capsule_timer(self):
        if self._capsule_timer_id is None:
            self._capsule_timer_id = GLib.timeout_add(200, self._on_capsule_timer)

    def _on_capsule_timer(self):
        # Sticky Scroll 高度随滚动/章节变化在 idle 更新，这里仅跟随读值、不变不改 margin。
        if not self.capsule.get_visible() or self.capsule.get_parent() is None:
            self._capsule_timer_id = None
            return False
        doc = self.workspace.get_active_document()
        if doc is not self._capsule_doc:
            self._update_capsule()
            if not self.capsule.get_visible():
                self._capsule_timer_id = None
                return False
        self.capsule.update_sticky_margin(getattr(doc, 'sticky_scroll', None))
        return True

    def _on_capsule_person_clicked(self, target_key):
        session = self.workspace.get_collab_session()
        try:
            jump_to_peer(self.workspace, session, target_key)
        except Exception:
            traceback.print_exc()

    def _on_header_share_clicked(self, button):
        session = self.workspace.get_collab_session()
        if session is not None and session.state == 'active':
            self._on_stop_clicked(button)
        else:
            self._on_start_clicked(button)

    @staticmethod
    def _session_members(session):
        from setzer.collab.collab_capsule import _peer_person_key
        members = []
        seen_keys = set()
        for peer in getattr(session, 'peers', None) or []:
            if not isinstance(peer, dict):
                continue
            name = str(peer.get('name') or '').strip()
            if not name:
                continue
            key = _peer_person_key(peer)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            raw_device = peer.get('device')
            device = raw_device.strip() if isinstance(raw_device, str) and raw_device.strip() else None
            members.append({'key': key, 'name': name, 'device': device})
        if not members and not getattr(session, 'peers', None):
            names = session.get_member_names() if hasattr(session, 'get_member_names') else []
            for name in names or []:
                name = str(name or '').strip()
                if name and all(m['name'] != name for m in members):
                    members.append({'key': 'name:' + name, 'name': name, 'device': None})
        return members

    @staticmethod
    def _member_role_for(session, device):
        if not device:
            return 'edit'
        role_fn = getattr(session, 'role_for_device', None)
        if callable(role_fn):
            try:
                return role_fn(device)
            except Exception:
                return 'edit'
        roles = getattr(session, 'collaborator_roles', None)
        if isinstance(roles, dict):
            return roles.get(device)
        return 'edit'

    def _sync_member_role_selections(self, session):
        if not self._member_role_rows:
            return
        self._syncing_member_role = True
        try:
            for device, combo in list(self._member_role_rows.items()):
                index = 1 if self._member_role_for(session, device) == 'view' else 0
                if combo.get_selected() != index:
                    combo.set_selected(index)
        finally:
            self._syncing_member_role = False

    def _update_member_avatars(self, members, session, stale=False):
        listbox = self._members_list
        group = self._members_group
        if listbox is None or group is None:
            return
        # 过期快照：整组压暗（.dimmed 为 libadwaita 官方 dim 层级），提示文案另在
        # _update_dynamic_labels 中给出。
        if stale:
            listbox.add_css_class('dimmed')
        else:
            listbox.remove_css_class('dimmed')
        roles_supported = bool(getattr(session, 'host_roles_supported', False))
        key = (roles_supported, tuple((m['key'], m['name'], m['device'] or '') for m in members))
        if key == self._members_key:
            self._sync_member_role_selections(session)
            group.set_visible(bool(members))
            return
        self._members_key = key
        self._member_role_rows = {}
        row = listbox.get_first_child()
        while row is not None:
            nxt = row.get_next_sibling()
            listbox.remove(row)
            row = nxt
        for member in members:
            name = member['name']
            device = member.get('device')
            avatar = Adw.Avatar.new(UIZoomManager.scale_px(32), name, True)
            avatar.set_valign(Gtk.Align.CENTER)
            if roles_supported and device:
                combo = Adw.ComboRow()
                combo.set_title(name)
                combo.set_title_lines(1)
                combo.add_prefix(avatar)
                model = Gtk.StringList()
                model.append(_('Can edit'))
                model.append(_('View only'))
                combo.set_model(model)
                combo.set_selected(1 if self._member_role_for(session, device) == 'view' else 0)
                combo.connect('notify::selected', self._on_member_role_selected, device, session)
                listbox.append(combo)
                self._member_role_rows[device] = combo
            else:
                action_row = Adw.ActionRow(title=name)
                action_row.set_title_lines(1)
                action_row.set_tooltip_text(name)
                action_row.add_prefix(avatar)
                listbox.append(action_row)
        self._sync_member_role_selections(session)
        group.set_title(_('Collaborators here ({count})').format(count=len(members)))
        group.set_visible(bool(members))

    def _on_member_role_selected(self, combo, pspec, device, session):
        if self._syncing_member_role:
            return
        role = 'view' if combo.get_selected() == 1 else 'edit'
        setter = getattr(session, 'set_collaborator_role', None)
        ok = False
        if callable(setter):
            ok = bool(setter(device, role))
        if not ok:
            self._sync_member_role_selections(session)

    @staticmethod
    def _friendly_reason(raw):
        code = (raw or '').split(':', 1)[0]
        if code.startswith('http_'):
            return raw.split(':', 1)[1][:160] if ':' in raw else raw
        reasons = {
            'empty': _('Choose the folder where you built TeXWerk.'),
            'not_directory': _('TeXWerk folder not found.'),
            'package': _('Not a TeXWerk checkout.'),
            'server_entry': _('src/server/main.ts is missing from the TeXWerk folder.'),
            'client_build': _('TeXWerk web client is not built (run npm run build).'),
            'dependencies': _('TeXWerk dependencies are missing (run npm ci).'),
            'bwrap_missing': _('bubblewrap (bwrap) is required for isolation.'),
            'unsupported_platform': _('Live collaboration is only available on Linux.'),
            'node_missing': _('Node.js >= 22.18 was not found.'),
            'node_broken': _('Node.js failed to run.'),
            'node_too_old': _('Node.js 22.18 or newer is required.'),
            'project_dir_missing': _('Project directory is missing.'),
            'spawn_failed': _('Could not launch the collaboration server.'),
            'timeout': _('Timed out waiting for the TeXWerk server.'),
            'process_exited': _('TeXWerk server exited during startup.'),
            'texwerk_unavailable': _('TeXWerk is not ready.'),
            'epoch_changed': _('Project was reloaded on the server.'),
        }
        if raw.startswith('texwerk_unavailable:'):
            # 探测失败时调用方把具体原因（bwrap_missing / node_too_old …）
            # 包在 texwerk_unavailable: 前缀里；直接取外层码只会得到笼统的
            # "TeXWerk is not ready."，把真正原因吞掉。
            inner_code = raw.split(':', 1)[1].split(':', 1)[0]
            return reasons.get(inner_code, reasons['texwerk_unavailable'])
        if raw.startswith('spawn_failed:'):
            return reasons['spawn_failed']
        if raw.startswith('process_exited') or raw.startswith('timeout'):
            return reasons.get(code, _('TeXWerk server did not start.'))
        if raw.startswith('ws_'):
            return _('Connection closed by TeXWerk ({detail}).').format(detail=raw)
        if code == 'port_in_use':
            port_str = raw.split(':', 1)[1] if ':' in raw else ''
            return _('Port {port} is already in use. Close the other program sharing it or choose another port.').format(
                port=port_str)
        return reasons.get(code, _('TeXWerk server reported an error.'))

    def _configured_port(self):
        value = self.settings.get_value('preferences', 'texwerk_share_port') or 0
        try:
            value = int(value)
        except (TypeError, ValueError):
            return 0
        return value if 0 <= value <= 65535 else 0

    def _on_port_changed(self, row, pspec):
        port = int(round(row.get_value()))
        if not 0 <= port <= 65535:
            port = 0
        self.settings.set_value('preferences', 'texwerk_share_port', port)

    # ---------- 控件回调 ----------

    def _on_directory_text(self, row, pspec):
        self.settings.set_value('preferences', 'texwerk_directory', row.get_text())
        if self._directory_debounce is not None:
            GLib.Source.remove(self._directory_debounce)
        self._directory_debounce = GLib.timeout_add(400, self._debounced_dir_probe)

    def _debounced_dir_probe(self):
        self._directory_debounce = None
        self._texwerk_probe = None
        self._rebuild_if_needed(force=True)
        self._probe_texwerk_async(force=True)
        return False

    def _on_user_name_changed(self, row, pspec):
        self.settings.set_value('preferences', 'texwerk_user_name', row.get_text())

    def _on_scope_changed(self, row, pspec):
        values = ('lan', 'tailscale', 'local')
        index = row.get_selected()
        if 0 <= index < len(values):
            self.settings.set_value('preferences', 'texwerk_share_scope', values[index])
        self._update_combo_tooltips()

    def _on_web_compile_changed(self, row, pspec):
        values = ('auto', 'ask', 'deny')
        index = row.get_selected()
        if 0 <= index < len(values):
            policy = values[index]
            row.set_subtitle(self._web_compile_subtitle(policy))
            self.settings.set_value('preferences', 'texwerk_web_compile', policy)
            session = self._observed_session
            if session is not None and hasattr(session, 'set_web_compile_policy'):
                session.set_web_compile_policy(policy)
        self._update_combo_tooltips()

    def _on_copy_prompt_clicked(self, button):
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set_content(Gdk.ContentProvider.new_for_value(install_prompts.texwerk()))
        button.set_icon_name('object-select-symbolic')
        GLib.timeout_add_seconds(2, self._reset_copy_icon, button)

    def _reset_copy_icon(self, button):
        try:
            button.set_icon_name('edit-copy-symbolic')
        except Exception:
            pass
        return False

    def _on_copy_link_clicked(self, button, copy_btn):
        session = self._observed_session
        url = (session.share_url if session is not None else '') or ''
        if not url:
            return
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set_content(Gdk.ContentProvider.new_for_value(url))
        copy_btn.set_icon_name('object-select-symbolic')
        GLib.timeout_add_seconds(2, self._reset_copy_icon, copy_btn)

    def _on_open_browser_clicked(self, button):
        session = self._observed_session
        if session is None:
            return
        url = None
        # 当前活动文档属于某个附加共享项目时，直接打开该项目的 WebUI；
        # 用户仍可在 Web 端左上角项目列表切换到其它共享项目。
        workspace = getattr(self, 'workspace', None)
        active_doc = (workspace.get_active_document()
                      if workspace is not None and hasattr(workspace, 'get_active_document')
                      else None)
        filename = (active_doc.get_filename()
                    if active_doc is not None and hasattr(active_doc, 'get_filename')
                    else None)
        browser_for = getattr(session, 'browser_url_for', None)
        channel_for_file = getattr(session, '_channel_and_rel_for_filename', None)
        if filename and callable(browser_for) and callable(channel_for_file):
            channel, _rel = channel_for_file(filename)
            if channel is not None and getattr(channel, 'project_id', None):
                url = browser_for(channel.project_id)
        if not url:
            url = getattr(session, 'browser_url', None) or session.share_url
        if url:
            Gtk.show_uri(self.button.get_root(), url, Gdk.CURRENT_TIME)

    def _on_open_repo_clicked(self, button):
        Gtk.show_uri(self.button.get_root(), TEXWERK_URL, Gdk.CURRENT_TIME)

    def _on_open_agent_mirror_clicked(self, _button):
        session = self._observed_session
        if session is None or not (session.share_url or session.base_url):
            return
        from setzer.collab.agent_mirror_dialog import AgentMirrorDialog
        dialog = AgentMirrorDialog(
            self.dialog.main_window, session, workspace=self.workspace)
        dialog.present(self.dialog)

    def _on_open_discuss_clicked(self, button):
        opener = getattr(self.workspace, 'open_collab_discuss_window', None)
        if callable(opener):
            opener()

    def _on_start_clicked(self, button):
        active_doc = self.workspace.get_active_document()
        root_dir = project_directory_for_document(self.workspace, active_doc)
        if not root_dir or not os.path.isdir(root_dir):
            toast.show(_('Open a saved project file before starting live sharing.'), timeout=5)
            return
        self.workspace.start_collab_session(root_dir)
        self._sync_session_subscription()
        self._rebuild_view()

    def _on_stop_clicked(self, button):
        self.workspace.stop_collab_session()
        self._sync_session_subscription()
        self._rebuild_view()
