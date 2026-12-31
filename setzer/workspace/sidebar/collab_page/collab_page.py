#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""左侧栏第 5 个一级面板 Collaboration：聚合历史标签、评论与聊天。

结构与其他侧栏页一致：
- ``self.view``：Gtk.Box（第一行 .sidebar-toolbar 右侧是绑定到 Sidebar.stack
  的五档面板切换器 ``self.switch_group``；第二行是 Collaboration 内部 4 档
  子页切换器）；
- 内部 ``Adw.ViewStack`` 管理 4 个子面板，只有可见页与可见子页激活轮询。
- AI 批注不在本面板重复提供：侧栏「AI Agent」页已覆盖批注列表与发送。
- Start Sharing 所在的 Live Collaboration 表单保留在原来的独立居中弹窗中，
  本页左上角分享图标与空态引导按钮都会打开该独立弹窗。
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.view_switcher import set_page_tooltip
from setzer.workspace.sidebar.sidebar_viewgtk import build_panel_switch_group
from setzer.workspace.sidebar.collab_page.history_panel import CollabHistoryView
from setzer.workspace.sidebar.collab_page.comments_panel import CollabCommentsView
from setzer.workspace.sidebar.collab_page.chat_panel import CollabChatView

# (子页名, 图标, tooltip)
SUBVIEW_OPTIONS = (
    ('history', 'tag-symbolic', 'History and Labels'),
    ('git', 'xsi-git-symbolic', 'Collaboration Git'),
    ('comments', 'comment-symbolic', 'Comments'),
    ('chat', 'chat-message-new-symbolic', 'Chat'),
)


class CollabPage(Gtk.Box):
    """Collaboration 侧栏页 widget（同时暴露 ``.view = self`` 兼容两种挂载约定）。"""

    def __init__(self, workspace):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.workspace = workspace
        self.view = self
        self.session = None
        self._active = False
        self._syncing_subview = False

        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.toolbar.add_css_class('sidebar-toolbar')
        self.toolbar.set_valign(Gtk.Align.START)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        self.toolbar.append(spacer)
        self.switch_group = build_panel_switch_group()
        self.toolbar.append(self.switch_group)
        self.toolbar_handle = Gtk.WindowHandle()
        self.toolbar_handle.set_child(self.toolbar)
        self.append(self.toolbar_handle)

        self.subview_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.subview_toolbar.add_css_class('sidebar-toolbar')
        self.subview_toolbar.add_css_class('subview-row')

        self.stack = Adw.ViewStack()
        # 关闭横向均一宽度：隐藏子页不应把可见子页/整个左栏的最小宽度撑大。
        self.stack.set_hhomogeneous(False)
        self.stack.set_vexpand(True)

        self.history_view = CollabHistoryView(workspace)
        # 左上角分享按钮放在 History 内容行的 label_bar 左侧（不挤占顶层工具栏宽度），
        # 这里把引用暴露为 self.share_status_btn 兼容外部测试/调用。
        self.share_status_btn = self.history_view.button_share_dialog
        self.comments_view = CollabCommentsView(workspace)
        self.chat_view = CollabChatView(workspace)
        self.git_view = self.history_view.git_widget
        self.views = {
            'history': self.history_view,
            'git': self.git_view,
            'comments': self.comments_view,
            'chat': self.chat_view,
        }
        # 页面顺序与 SUBVIEW_OPTIONS 一致，切换器档位顺序随之对齐；首页
        # history 即默认可见页。
        for name, icon_name, label in SUBVIEW_OPTIONS:
            self.stack.add_titled_with_icon(
                self.views[name], name, self._subview_tooltip(name, label), icon_name)

        self.subview_switch_group = Adw.InlineViewSwitcher()
        self.subview_switch_group.set_display_mode(Adw.InlineViewSwitcherDisplayMode.ICONS)
        self.subview_switch_group.set_hexpand(True)
        self.subview_switch_group.set_homogeneous(True)
        self.subview_switch_group.set_valign(Gtk.Align.CENTER)
        self.subview_switch_group.set_stack(self.stack)
        for name, _icon, label in SUBVIEW_OPTIONS:
            set_page_tooltip(
                self.subview_switch_group, self.stack, name,
                self._subview_tooltip(name, label))
        self.subview_toolbar.append(self.subview_switch_group)
        self.subview_toolbar_handle = Gtk.WindowHandle()
        self.subview_toolbar_handle.set_child(self.subview_toolbar)
        self.append(self.subview_toolbar_handle)
        self.append(self.stack)
        self.stack.connect('notify::visible-child', self._on_subview_changed)

        # 订阅当前协作会话：跨会话自动重连并分发到子面板。
        workspace.connect('new_active_document', lambda *_a: self._sync_session_from_workspace())
        workspace.connect('root_state_change', lambda *_a: self._sync_session_from_workspace())
        if hasattr(workspace, 'settings'):
            workspace.settings.connect('settings_changed', self._on_settings_changed)
        self._session_poll_id = None
        self.refresh_session()

    # ------------------------------------------------------------------ 公共接口

    def current_tab(self):
        name = self.stack.get_visible_child_name()
        return name if name in self.views else 'history'

    def open_share_dialog(self):
        """弹出原来的独立 Live Collaboration 共享窗口。"""
        opener = getattr(self.workspace, 'open_collab_share_dialog', None)
        if callable(opener):
            opener()
        else:
            self.workspace.open_collab_share_dialog()

    def show_tab(self, tab):
        mapping = {
            'history': 'history', 'labels': 'history', 'history and labels': 'history',
            'comments': 'comments', 'comment': 'comments',
            'chat': 'chat',
        }
        if tab in ('overview', 'share', 'sharing'):
            self.open_share_dialog()
            tab = 'history'
        if tab in ('git', 'remote'):
            tab = 'git'
        name = mapping.get(tab or '', 'history' if not tab else tab)
        if name not in self.views:
            name = 'history'
        # 程序化切页：副作用在下面显式做（git 档走 refresh_git 而非通用
        # refresh），故用守卫拦住 notify 处理器，避免重复执行。
        self._syncing_subview = True
        try:
            self.stack.set_visible_child_name(name)
        finally:
            self._syncing_subview = False
        if name == 'git':
            self._sync_active_states()
            self.history_view.refresh_git()
            return
        self._sync_active_states()
        if hasattr(self.views[name], 'refresh'):
            self.views[name].refresh()

    def set_active(self, active):
        self._active = bool(active)
        if active:
            self.refresh_session()
        self._sync_active_states()

    def refresh_session(self):
        session = None
        if hasattr(self.workspace, 'get_collab_session'):
            session = self.workspace.get_collab_session()
        if session is None:
            session = getattr(self.workspace, '_collab_session', None)
        if session is not self.session:
            if self.session is not None:
                try:
                    self.session.disconnect_listener(self._on_session_changed)
                except Exception:
                    pass
            self.session = session
            if session is not None:
                session.connect_listener(self._on_session_changed)
            self.history_view.set_session(session)
            self.comments_view.set_session(session)
            self.chat_view.set_session(session)
        self._sync_active_states()
        self._update_badges()
        self._ensure_poll_timer()

    def _sync_session_from_workspace(self):
        prev_session = self.session
        self.refresh_session()
        if self.session is prev_session:
            # 同一会话内切换活动文档（尤其是跨共享项目）：让 History/Git/Comments/Chat
            # 跟随当前文档重新同步项目过滤与列表，而不是只刷新共享会话徽标。
            for view in (self.history_view, self.comments_view, self.chat_view):
                if hasattr(view, 'refresh'):
                    view.refresh()

    def refresh(self):
        self.refresh_session()

    def _on_session_changed(self, session):
        GLib.idle_add(self._on_session_idle, session)

    def _on_session_idle(self, session):
        if self.session is not session:
            self.refresh_session()
        else:
            self._update_badges()
            state = getattr(session, 'state', None)
            label = (_('Live Collaboration Active') if state == 'active'
                     else _('Collaboration Starting…') if state in ('starting', 'connecting') else _('Collaboration'))
            self.share_status_btn.set_tooltip_text(label)
        return False

    def _on_settings_changed(self, settings, parameter):
        self._sync_active_states()

    def _on_subview_changed(self, stack, pspec=None):
        '''用户点击子视图切换器：ViewStack 已切页，这里同步激活态与刷新。'''
        if self._syncing_subview:
            return
        name = stack.get_visible_child_name()
        if name in self.views:
            self.history_view.set_active_page('git' if name == 'git' else 'history')
            self._sync_active_states()
            view = self.views[name]
            if hasattr(view, 'refresh'):
                view.refresh()

    def _sync_active_states(self):
        current = self.current_tab()
        doc = self.workspace.get_active_document() if hasattr(self.workspace, 'get_active_document') else None
        sidebar_visible = self.get_visible() and doc is not None
        is_active_panel = bool(self._active and sidebar_visible)
        self.history_view.set_active(is_active_panel and current in ('history', 'git'))
        self.history_view.set_active_page('git' if current == 'git' else 'history')
        self.git_view.set_active(is_active_panel and current == 'git')
        self.comments_view.set_active(is_active_panel and current == 'comments')
        self.chat_view.set_active(is_active_panel and current == 'chat')
        self._update_badges()

    # ------------------------------------------------------------------ 角标与 tooltip

    def _subview_tooltip(self, name, label):
        if name == 'history':
            return _('History and Labels')
        if name == 'git':
            return _('Collaboration Git')
        if name == 'comments':
            return _('Comments')
        return _('Chat')

    def _ensure_poll_timer(self):
        if self._session_poll_id is None:
            self._session_poll_id = GLib.timeout_add_seconds(2, self._poll_session)

    def _poll_session(self):
        session = (self.workspace.get_collab_session()
                   if hasattr(self.workspace, 'get_collab_session') else None)
        if session is not self.session:
            self.refresh_session()
        else:
            self._update_badges()
        return True

    def _update_badges(self):
        session = self.session
        open_comments = int(getattr(session, 'open_comment_count', 0) or 0) if session is not None else 0
        unread_chat = int(getattr(session, 'unread_chat_count', 0) or 0) if session is not None else 0
        mention_chat = int(getattr(session, 'unread_mention_count', 0) or 0) if session is not None else 0
        states = []
        if open_comments:
            states.append(_('{count} open comments').format(count=open_comments))
        if unread_chat:
            states.append(_('{count} unread chat messages').format(count=unread_chat))
        for name, _icon, label in SUBVIEW_OPTIONS:
            base = self._subview_tooltip(name, label)
            if name == 'comments' and open_comments:
                base = '{} ({})'.format(base, open_comments)
            elif name == 'chat' and unread_chat:
                base = '{} ({} unread)'.format(base, unread_chat)
                if mention_chat:
                    base += ' · @'
            set_page_tooltip(self.subview_switch_group, self.stack, name, base)
        switch_tip = _('Collaboration')
        if states:
            switch_tip = switch_tip + '\n' + '\n'.join(states)
        # 同步镜像切换器里 Collaboration 档的 tooltip（经 Sidebar 记下最新
        # 文本，面板显隐重建按钮后会补回）。
        sidebar_ctrl = getattr(self.workspace, 'sidebar', None)
        sidebar_view = getattr(sidebar_ctrl, 'view', None)
        if sidebar_view is not None and hasattr(sidebar_view, 'set_switch_tooltip'):
            sidebar_view.set_switch_tooltip('collaboration', switch_tip)

    def focus_comment(self, thread_id, project_id=None):
        self.show_tab('comments')
        return self.comments_view.focus_comment(thread_id, project_id=project_id)

    def focus_chat_message(self, message_id, project_id=None):
        self.show_tab('chat')
        return self.chat_view.focus_chat_message(message_id, project_id=project_id)
