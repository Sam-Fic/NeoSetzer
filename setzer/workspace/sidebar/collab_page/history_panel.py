#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏 History 子面板：TeXWerk 历史标签、逐文件 diff、恢复/回滚与远端 Git。

与 Web ``historyView.ts`` 对齐：
- 标签（git commit）与编辑时间线分组；点标签查看详情并可回滚（Revert）；
- 点编辑分组查看逐文件 diff、恢复单个文件或把项目恢复到该时间点；
- 大文件（HTTP 409）弹确认后带 ``allowLarge=True`` 重试；
- Git Remote 视图提供远端 URL、Pull/Push、Deploy Key 生成/复制/连接测试。
"""


import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk, Pango

from setzer.app.color_manager import ColorManager
from setzer.app.ui_zoom import UIZoomManager
from setzer.collab.history_timeline import (
    align_diff_rows, build_timeline, default_file_index, format_time,
    format_time_range, group_file_versions, label_virtual_group,
    large_files_from_error)
from setzer.helpers import a11y
from setzer.helpers.ellipsize import ellipsize_middle, ellipsize_row
from setzer.helpers import path as path_helpers
from setzer.widgets.search_highlight import escape_markup
from setzer.workspace.sidebar.collab_page.panel_helpers import (
    api_call, base_url_of, build_action_menu, clear_box, copy_text, format_api_error, history_session_usable, make_icon_button,
    make_list_scroller, make_menu_button, make_scrolled_box, project_id_for_filename, project_label, read_blob_text,
    run_async, session_usable, set_menu_action_handler, shared_project_pairs, show_toast)


MAX_DIFF_ROWS = 4000


def _parent_window(widget):
    root = widget.get_root()
    return root if isinstance(root, Gtk.Window) else None


class CollabHistoryView(Gtk.Box):
    """History & Labels 完整面板（Overview 之外的子页之一）。"""

    def __init__(self, workspace):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.workspace = workspace
        self.session = None
        self._active = False
        self._busy = False
        self._serial = 0
        self._req_serial = 0
        self._git_status_serial = 0
        self._entries = []
        self._labels = []
        self._items = []
        self._project_ids = []
        self._active_project_id = None
        self._loading_project_id = None
        self._pending_refresh_id = None
        self._git_loaded_project_id = None
        self._selected_item = None
        self._selected_file = None
        self._syncing_projects = False
        self._diff_cache = {}
        self._row_items = {}

        # History 不自带第三行 .sidebar-toolbar：统一由 CollabPage 两行工具栏管理，
        # 避免额外工具行推高内容并拉高左侧栏最小宽度。
        self.project_dropdown = Gtk.DropDown()
        self.project_dropdown.set_visible(False)
        self.project_dropdown.connect('notify::selected', self._on_project_selected)

        self.outer_stack = Gtk.Stack()
        self.outer_stack.set_hhomogeneous(False)
        self.outer_stack.set_vexpand(True)
        self.append(self.outer_stack)

        # —— inactive 引导页 ——
        inactive_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        status = Adw.StatusPage()
        status.set_icon_name('connected-dots-symbolic')
        status.set_title(_('Collaboration History'))
        status.set_description(_('Start Live Collaboration to view version labels, edit history and project Git.'))
        status.add_css_class('compact')
        status.add_css_class('sidebar-empty-state')
        status.set_vexpand(True)
        open_btn = Gtk.Button(label=_('Live Collaboration…'))
        open_btn.add_css_class('suggested-action')
        open_btn.set_halign(Gtk.Align.CENTER)
        open_btn.connect('clicked', self._on_open_overview)
        status.set_child(open_btn)
        inactive_box.append(status)
        self.outer_stack.add_named(inactive_box, 'inactive')
        self._inactive_status = status
        self._inactive_button = open_btn

        # —— History 内容（列表 ↔ 详情）——
        history_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.history_stack = Gtk.Stack()
        self.history_stack.set_hhomogeneous(False)
        self.history_stack.set_vexpand(True)
        history_page.append(self.history_stack)

        # 列表页：共享项目选择 + 新建标签 + 时间线
        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        for setter in (self.project_dropdown.set_margin_start, self.project_dropdown.set_margin_end):
            setter(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        self.project_dropdown.set_margin_bottom(UIZoomManager.scale_px(6))
        list_box.append(self.project_dropdown)
        label_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        # 顶距归零：与上方子视图切换器行的 6px 间距由 .sidebar-toolbar.subview-row
        # 的 6px 底距单独承担（§5.5），再叠加顶 margin 会变成 12px 空档。
        label_bar.set_margin_top(0)
        label_bar.set_margin_bottom(UIZoomManager.scale_px(6))  # 与列表之间的 sm 间距由标签栏底距承担
        for setter in (label_bar.set_margin_start, label_bar.set_margin_end):
            setter(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        self.label_entry = Gtk.Entry()
        self.label_entry.set_hexpand(True)
        self.label_entry.set_placeholder_text(_('Version label name…'))
        a11y.label_widget(self.label_entry, _('Label name (creates a commit)'))
        self.label_entry.connect('activate', self._on_create_label)
        label_bar.append(self.label_entry)
        self.button_label = make_icon_button('tag-add-symbolic', _('Label Version…'))
        self.button_label.connect('clicked', self._on_create_label)
        label_bar.append(self.button_label)
        # 分享入口与刷新收进原生更多菜单，标签栏只留 输入框 + 主图标 + 更多。
        self.history_more_btn = make_menu_button(_('More History Options'))
        _ag, self._history_more_actions = build_action_menu(self.history_more_btn, 'hist-more', [[
            (_('Live Collaboration…'), 'live-collab', 'connected-dots-symbolic'),
            (_('Refresh History'), 'refresh-history', 'view-refresh-symbolic'),
        ]])
        set_menu_action_handler(self._history_more_actions, 'live-collab', self._on_open_overview)
        set_menu_action_handler(self._history_more_actions, 'refresh-history', lambda: self.refresh(force=True))
        label_bar.append(self.history_more_btn)
        self.button_share_dialog = self.history_more_btn
        self.label_refresh_btn = self.history_more_btn
        list_box.append(label_bar)

        self.status_label = Gtk.Label(xalign=0)
        self.status_label.set_wrap(True)
        self.status_label.set_max_width_chars(36)
        self.status_label.add_css_class('caption')
        self.status_label.add_css_class('dimmed')
        self.status_label.set_margin_start(UIZoomManager.scale_px(10))
        self.status_label.set_margin_end(UIZoomManager.scale_px(10))
        self.status_label.set_margin_bottom(UIZoomManager.scale_px(6))  # --setzer-spacing-sm
        self.status_label.set_visible(False)
        list_box.append(self.status_label)

        # make_list_scroller 已设 10px Python margin，不再叠加 .git-card-list 的 10px CSS margin
        # （CSS margin 与 Python margin 相加会变成 20px，导致列表比上方工具栏左右各缩进 10px）。
        scroller, self.list = make_list_scroller()
        # 空 boxed-list 高度为 0 但仍画卡片投影（外层滚动容器裁掉上半后留下一条
        # 顶部横阴影），由 _render_timeline 按是否有条目同步可见性，这里先隐藏。
        self.list.set_visible(False)
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.connect('row-activated', self._on_row_activated)
        list_box.append(scroller)
        self.history_stack.add_named(list_box, 'timeline')

        # 详情页：返回 + 操作区 + 文件选择 + 只读 diff
        detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        detail_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        back_btn = make_icon_button('go-previous-symbolic', _('Back to History'))
        back_btn.connect('clicked', lambda *_a: self.history_stack.set_visible_child_name('timeline'))
        detail_head.append(back_btn)
        self.detail_title = Gtk.Label(xalign=0)
        self.detail_title.set_hexpand(True)
        self.detail_title.add_css_class('heading')
        self.detail_title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        detail_head.append(self.detail_title)
        self.detail_refresh_btn = None
        self.detail_menu_btn = make_menu_button(_('Version Actions'))
        self._rebuild_detail_menu()
        detail_head.append(self.detail_menu_btn)
        for setter in (detail_head.set_margin_start, detail_head.set_margin_end):
            setter(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        detail_box.append(detail_head)

        action_scroll = Gtk.ScrolledWindow()
        action_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        action_scroll.set_min_content_height(UIZoomManager.scale_px(44))
        self.chips_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.chips_box.set_margin_start(UIZoomManager.scale_px(10))
        self.chips_box.set_margin_end(UIZoomManager.scale_px(10))
        action_scroll.set_child(self.chips_box)
        detail_box.append(action_scroll)

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.detail_meta = Gtk.Label(xalign=0)
        self.detail_meta.set_hexpand(True)
        self.detail_meta.set_wrap(True)
        self.detail_meta.add_css_class('caption')
        self.detail_meta.add_css_class('dimmed')
        meta_row.append(self.detail_meta)
        self.diff_window_btn = make_icon_button('view-dual-symbolic', _('Open Side-by-Side Diff'))
        self.diff_window_btn.set_visible(False)
        for setter in (meta_row.set_margin_start, meta_row.set_margin_end):
            setter(UIZoomManager.scale_px(10))
        detail_box.append(meta_row)

        # 恢复/回滚操作统一收在详情头右侧的 Version Actions 菜单按钮中，
        # 避免一排长文字按钮在窄侧栏里把 Stack / 左侧栏最小宽度撑大。
        self.diff_view = Gtk.TextView()
        self.diff_view.set_editable(False)
        self.diff_view.set_cursor_visible(False)
        self.diff_view.set_monospace(True)
        self.diff_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.diff_view.set_left_margin(UIZoomManager.scale_px(6))
        self.diff_view.set_right_margin(UIZoomManager.scale_px(6))
        self.diff_view.set_top_margin(UIZoomManager.scale_px(6))
        self.diff_view.set_bottom_margin(UIZoomManager.scale_px(6))
        self._init_diff_tags()
        diff_scroller = Gtk.ScrolledWindow()
        diff_scroller.set_vexpand(True)
        diff_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        diff_scroller.set_child(self.diff_view)
        diff_margin = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        diff_margin.add_css_class('diff-card')
        diff_margin.set_overflow(Gtk.Overflow.HIDDEN)
        for setter in (diff_margin.set_margin_start, diff_margin.set_margin_end):
            setter(UIZoomManager.scale_px(10))
        diff_margin.set_margin_bottom(UIZoomManager.scale_px(12))
        diff_margin.append(diff_scroller)
        detail_box.append(diff_margin)
        self.history_stack.add_named(detail_box, 'detail')
        self.history_stack.set_visible_child_name('timeline')
        self.outer_stack.add_named(history_page, 'history')

        # —— Git Remote 子页 ——
        self._build_git_remote_page()

        self.outer_stack.set_visible_child_name('inactive')
        style_manager = Adw.StyleManager.get_default()
        style_manager.connect('notify::dark', lambda *_a: self._init_diff_tags())

    # ------------------------------------------------------------------ 基础生命周期

    def _init_diff_tags(self):
        buf = self.diff_view.get_buffer()
        tags = buf.get_tag_table()
        for name, color_name in (('diff-add', 'success_color'), ('diff-del', 'destructive_color')):
            alpha = 0.30 if ColorManager.is_high_contrast() else 0.20
            rgba = ColorManager.get_ui_color_copy(color_name, alpha)
            tag = tags.lookup(name)
            if tag is None:
                tag = buf.create_tag(name, background_rgba=rgba)
            else:
                tag.set_property('background-rgba', rgba)
        fg = tags.lookup('diff-equal-fg')
        if fg is None:
            buf.create_tag('diff-equal-fg', foreground_rgba=ColorManager.get_ui_color_copy('view_fg_color', 0.75))

    def set_session(self, session):
        previous = self.session
        if previous is not session:
            if previous is not None:
                previous.disconnect_listener(self._on_session_changed)
            # 旧会话在途的请求会被 run_async 按 session 不一致丢弃（且不会复位
            # _busy）；切换会话时主动清忙、作废序号并取消排队重试，否则新会话
            # 的刷新会永远卡在 _busy 上。
            self._req_serial += 1
            self._loading_project_id = None
            self._git_loaded_project_id = None
            self._cancel_pending_refresh()
            self.set_busy(False)
            self.session = session
            if session is not None:
                session.connect_listener(self._on_session_changed)
        self._sync_projects()
        self._sync_inactive()
        if self._is_usable():
            self.refresh()

    def set_active(self, active):
        self._active = bool(active)
        if active and self.session is not None:
            self._sync_projects()
            self.refresh()

    def _on_session_changed(self, session):
        GLib.idle_add(self._on_session_state_idle, session)

    def _on_session_state_idle(self, session):
        if self.session is not session:
            return False
        self._sync_inactive()
        if self._is_usable() and self._active:
            self.refresh()
        return False

    def _on_open_overview(self, *_a):
        opener = getattr(self.workspace, 'open_collab_share_dialog', None)
        if callable(opener):
            opener()

    def _is_usable(self):
        return history_session_usable(self.session) and bool(self._project_ids)

    def _selected_project_id(self):
        index = self.project_dropdown.get_selected()
        if 0 <= index < len(self._project_ids):
            return self._project_ids[index]
        return self._project_ids[0] if self._project_ids else ''

    def _active_document_project_id(self):
        getter = getattr(self.workspace, 'get_active_document', None)
        document = getter() if callable(getter) else None
        filename = None
        if document is not None and hasattr(document, 'get_filename'):
            filename = document.get_filename()
        pid = project_id_for_filename(self.session, filename)
        if pid and pid in self._project_ids:
            return pid
        return None

    def _sync_projects(self):
        before_pid = self._selected_project_id() if self._project_ids else ''
        shared = shared_project_pairs(self.session)
        ids = [pid for pid, _path in shared]
        changed = ids != self._project_ids
        self._project_ids = ids
        self.project_dropdown.set_visible(len(ids) > 1)

        active_pid = self._active_document_project_id()
        previous_active = self._active_project_id
        self._active_project_id = active_pid
        desired = None
        if active_pid is not None and active_pid != previous_active:
            # 活动文档切到另一个共享项目：历史/Git 跟随它。
            desired = active_pid
        elif before_pid in ids:
            desired = before_pid
        elif active_pid in ids:
            desired = active_pid
        elif ids:
            desired = ids[0]

        if changed or len(ids) > 1:
            self._syncing_projects = True
            try:
                self.project_dropdown.set_model(Gtk.StringList.new([
                    project_label(pid, path) for pid, path in shared]))
                if desired in ids:
                    self.project_dropdown.set_selected(ids.index(desired))
            finally:
                self._syncing_projects = False

        after_pid = self._selected_project_id()
        if before_pid != after_pid:
            self._reset_history_for_project()

    def _reset_history_for_project(self):
        self._selected_item = None
        self._selected_file = None
        self._entries = []
        self._labels = []
        self._items = []
        self._diff_cache = {}
        clear_box(self.list)
        self.list.set_visible(False)
        if self.history_stack.get_visible_child_name() != 'timeline':
            self.history_stack.set_visible_child_name('timeline')
        self._show_status(_('Loading history…'))

    def _sync_inactive(self):
        usable = self._is_usable()
        target = 'history' if usable else 'inactive'
        if self.outer_stack.get_visible_child_name() != target:
            self.outer_stack.set_visible_child_name(target)

    def set_busy(self, busy):
        self._busy = bool(busy)
        self.button_label.set_sensitive(not busy)
        self.label_entry.set_sensitive(not busy)
        self.project_dropdown.set_sensitive(not busy)
        self.detail_menu_btn.set_sensitive(not busy)

    def _show_status(self, message, is_error=False):
        if message:
            self.status_label.set_label(message)
            self.status_label.set_visible(True)
            if is_error:
                self.status_label.remove_css_class('dimmed')
                self.status_label.add_css_class('error')
            else:
                self.status_label.remove_css_class('error')
                self.status_label.add_css_class('dimmed')
        else:
            self.status_label.set_visible(False)

    def _on_project_selected(self, *_a):
        if not self._syncing_projects:
            self._reset_history_for_project()
            self.history_stack.set_visible_child_name('timeline')
            self.refresh(force=True)

    def set_active_page(self, page_name):
        """CollabPage 切换 'history' / 'git' 档时调用（Git 内容已独立成子页）。"""
        if page_name == 'history':
            self._sync_inactive()

    def _rebuild_detail_menu(self):
        """详情页版本操作收进原生菜单按钮（Gio.Menu），不占工具行横向空间。"""
        item = self._selected_item
        is_label = item is not None and item['kind'] == 'label'
        group_entries = [] if is_label else [
            (_('Restore This File'), 'restore-file', 'document-revert-symbolic'),
            (_('Restore Project to Here…'), 'restore-group', 'view-restore-symbolic'),
        ]
        label_entries = [(_('Revert Project to This Label…'), 'revert-label', 'document-revert-symbolic')] if is_label else []
        diff_entries = []
        if not is_label:
            diff_entries.append((_('Open Side-by-Side Diff'), 'open-diff', 'view-dual-symbolic'))
        diff_entries.extend([
            (_('Refresh'), 'refresh-detail', 'view-refresh-symbolic'),
            (_('Live Collaboration…'), 'share-dialog', 'connected-dots-symbolic'),
        ])
        _ag, actions = build_action_menu(self.detail_menu_btn, 'hist-detail', [
            group_entries, label_entries, diff_entries])
        set_menu_action_handler(actions, 'restore-file', self._on_restore_file)
        set_menu_action_handler(actions, 'restore-group', self._on_restore_group)
        set_menu_action_handler(actions, 'revert-label', self._on_revert_label)
        set_menu_action_handler(actions, 'open-diff', self._on_open_diff_window)
        set_menu_action_handler(actions, 'refresh-detail', lambda: self.refresh(force=True))
        set_menu_action_handler(actions, 'share-dialog', self._on_open_overview)
        if 'restore-file' in actions:
            actions['restore-file'].set_enabled(item is not None and item['kind'] == 'group')

    # ------------------------------------------------------------------ History 拉取与列表

    def refresh(self, force=False):
        if self.session is not None:
            self._sync_projects()
        if not self._is_usable():
            return
        if self._busy:
            # 切换文档时旧项目的请求可能还在路上：排队等它结束后按新项目重拉，
            # 否则这次刷新被吞掉，侧栏会停在旧项目的快照上。
            self._queue_refresh_retry()
            return
        pid = self._selected_project_id()
        self._loading_project_id = pid

        def do():
            return api_call(self.session, 'GET', '/api/history', pid=pid, timeout=30)

        self.set_busy(True)
        self._show_status(_('Loading history…'))
        run_async(self, do, self._apply_history)
        # 让 label_entry 顶栏位置能显示提示：状态栏位于 label_bar 下方。

    def _queue_refresh_retry(self):
        if self._pending_refresh_id is None:
            self._pending_refresh_id = GLib.timeout_add(120, self._retry_refresh)

    def _cancel_pending_refresh(self):
        if self._pending_refresh_id is not None:
            GLib.source_remove(self._pending_refresh_id)
            self._pending_refresh_id = None

    def _retry_refresh(self):
        self._pending_refresh_id = None
        if self._busy:
            self._pending_refresh_id = GLib.timeout_add(120, self._retry_refresh)
            return False
        if self._is_usable():
            self.refresh()
        return False

    def _apply_history(self, data, error):
        if (self._loading_project_id is not None
                and self._loading_project_id != self._selected_project_id()):
            # 请求发出后已切到另一个共享项目，丢弃旧项目的结果。
            return
        if error is None and not isinstance(data, dict):
            error = 'Unexpected response from server ({})'.format(type(data).__name__)
        if error is not None:
            self._show_status(_('Could not load history: {error}').format(error=error), True)
            return
        self._entries = list(data.get('entries') or [])
        self._labels = list(data.get('labels') or [])
        self._items = build_timeline(self._entries, self._labels)
        self._render_timeline()
        count = sum(1 for i in self._items if i['kind'] == 'group')
        self._show_status(_('{labels} label(s), {groups} edit group(s).').format(
            labels=len(self._labels), groups=count))

    def _render_timeline(self):
        clear_box(self.list)
        self.list.set_visible(bool(self._items))
        for item in self._items:
            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
            for setter in (box.set_margin_top, box.set_margin_bottom):
                setter(UIZoomManager.scale_px(6))
            box.set_margin_start(UIZoomManager.scale_px(12))   # --setzer-spacing-md（对齐 Adw.ActionRow 12px 内边距）
            box.set_margin_end(UIZoomManager.scale_px(12))     # --setzer-spacing-md
            if item['kind'] == 'label':
                label = item['label']
                msg = label.get('message') or ''
                title = Gtk.Label(xalign=0)
                title.set_markup('<b>{}</b>'.format(escape_markup(msg)))
                title.set_ellipsize(Pango.EllipsizeMode.END)
                title.set_wrap(False)
                title.set_lines(1)
                box.append(title)
                meta = Gtk.Label(xalign=0)
                stamp = format_time(label.get('ts'))
                meta_text = '{} · {}'.format(label.get('author') or '', stamp).strip(' ·')
                meta.set_label(meta_text)
                meta.add_css_class('caption')
                meta.add_css_class('dimmed')
                meta.set_ellipsize(Pango.EllipsizeMode.END)
                meta.set_wrap(False)
                meta.set_lines(1)
                box.append(meta)
                row.set_tooltip_text(msg)
            else:
                first_ts = item['first'].get('ts') or 0
                last_ts = item['last'].get('ts') or 0
                top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
                when = Gtk.Label(label=format_time_range(first_ts, last_ts) or format_time(last_ts), xalign=0)
                when.set_hexpand(True)
                top_row.append(when)
                count = Gtk.Label(label=_('{} file(s)').format(len(item['files'])))
                count.add_css_class('caption')
                count.add_css_class('dimmed')
                top_row.append(count)
                box.append(top_row)
                authors_text = ', '.join(item['authors'])
                who = Gtk.Label(label=authors_text, xalign=0)
                who.add_css_class('caption')
                who.add_css_class('dimmed')
                who.set_ellipsize(Pango.EllipsizeMode.END)
                who.set_wrap(False)
                who.set_lines(1)
                box.append(who)
                # 文件名逐个竖排、各自单行中间省略（§3.6）：横排时所有路径的
                # 自然宽度累加，会把左侧栏撑到覆盖整个屏幕（经 Adw.OverlaySplitView
                # 的宽度封顶级联）；竖排后每行只占一条路径、各自 ellipsize 保留
                # 头尾，tooltip 给出完整路径，宽度不再随文件数量增长。
                files_box = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=UIZoomManager.scale_px(2))
                for path in item['files']:
                    file_label = Gtk.Label(
                        label=path_helpers.collapse_home(path), xalign=0)
                    file_label.add_css_class('caption')
                    file_label.set_tooltip_text(path_helpers.collapse_home(path))
                    ellipsize_middle(file_label)
                    files_box.append(file_label)
                box.append(files_box)
                row.set_tooltip_text('\n'.join(
                    path_helpers.collapse_home(path)
                    for path in item['files']))
            # 注意：不能用 id(row) 建字典索引——PyGObject 在信号回调或遍历时
            # 可能返回同一底层 GTK 控件的新 Python 包装器，id() 不相等会导致
            # 点击行时查不到 item（表现为「点了没反应、看不到 diff」）。
            # 直接把数据挂在 row 实例属性上，随 wrapper 生命周期一起保留。
            row._collab_item = item
            row.set_child(box)
            row.set_activatable(True)
            self.list.append(row)
        if self._selected_item is not None:
            for row in self.list:
                if self._same_item(getattr(row, '_collab_item', None), self._selected_item):
                    self.list.select_row(row)
                    break

    @staticmethod
    def _same_item(a, b):
        if not a or not b or a.get('kind') != b.get('kind'):
            return False
        if a['kind'] == 'label':
            return a['label'].get('commit') == b['label'].get('commit')
        return a['first'].get('id') == b['first'].get('id')

    def _on_row_activated(self, _list, row):
        item = getattr(row, '_collab_item', None)
        if item is None:
            return
        self._selected_item = item
        self._selected_file = None
        self._label_group = label_virtual_group(
            self._entries, self._labels, item['label']) if item.get('kind') == 'label' else None
        group = self._diff_source_group()
        if group is not None and group.get('files'):
            # 与 Git 页一致：点击条目直接弹出独立的并排 DiffWindow，侧栏停留在列表页。
            self._present_diff_window_for_group(group, item)
            return
        # 无 historyId 的外部 Git 标签等无区间文件列表的条目：仍显示标签说明详情页。
        self._render_detail()
        self.history_stack.set_visible_child_name('detail')

    def _present_diff_window_for_group(self, group, item):
        files = list(group.get('files') or [])
        if not files:
            return
        heading = self._item_heading(item)
        pid = self._selected_project_id()
        session = self.session
        if not hasattr(self, '_diff_cache') or self._diff_cache is None:
            self._diff_cache = {}

        def fetch():
            result_files = []
            for path in files:
                before, last, _op, _hash = group_file_versions(self._entries, group, path)
                before_hash = (before or {}).get('hash') if (before or {}).get('op') != 'delete' else None
                last_hash = (last or {}).get('hash') if (last or {}).get('op') != 'delete' else None
                try:
                    old_text = read_blob_text(session, before_hash, pid=pid, cache=self._diff_cache) if before_hash else ''
                    new_text = read_blob_text(session, last_hash, pid=pid, cache=self._diff_cache) if last_hash else ''
                except ValueError:
                    old_text, new_text = '', _('Binary file — content diff not available.')
                result_files.append((path, old_text, new_text))
            return result_files

        def done(result, error):
            if error is not None:
                show_toast(self, str(error))
                return
            from setzer.workspace.sidebar.git.diff_dialog import DiffWindow
            parent = _parent_window(self)
            default_index = default_file_index([path for path, _old, _new in result])
            first_path, old_text, new_text = result[default_index] if result else (files[0] or '', '', '')
            win = DiffWindow(first_path, old_text, new_text, parent)
            win.set_files(result, heading=heading, selected_index=default_index)
            self._active_diff_window = win
            win.connect('close-request', self._on_diff_window_closed)
            win.present()

        run_async(self, fetch, done)

    def _on_diff_window_closed(self, *_a):
        self._active_diff_window = None
        return False

    @staticmethod
    def _item_heading(item):
        if item.get('kind') == 'label':
            return item['label'].get('message') or _('Label')
        when = format_time_range(item['first'].get('ts'), item['last'].get('ts'))
        return _('Changes ({})').format(when)

    # ------------------------------------------------------------------ 详情与 diff

    def _diff_source_group(self):
        """当前详情页用于逐文件 diff 的分组（group 自身或 label 的区间分组）。"""
        item = self._selected_item
        if item is None:
            return None
        if item.get('kind') == 'group':
            return item
        if item.get('kind') == 'label':
            vg = getattr(self, '_label_group', None)
            if vg and vg.get('files'):
                return vg
        return None

    def _render_detail(self):
        clear_box(self.chips_box)
        item = self._selected_item
        if item is None:
            return
        is_label = item['kind'] == 'label'
        source_group = self._diff_source_group()

        self._rebuild_detail_menu()
        if is_label and source_group is None:
            label = item['label']
            self.chips_box.get_parent().set_visible(False)
            self.detail_title.set_label(label.get('message') or '')
            self.detail_title.set_tooltip_text(label.get('message') or '')
            self.detail_meta.set_label('{} · commit {}'.format(
                label.get('author') or '', (label.get('commit') or '')[:8]))
            self.diff_view.get_buffer().set_text(_(
                'A labelled version is a Git commit of the whole project. Use “Revert to Label…” in the menu to put every file back to this version.'))
            return

        files = (source_group or item)['files']
        self.chips_box.get_parent().set_visible(bool(files))
        if self._selected_file not in files:
            self._selected_file = files[0] if files else None
        for path in files:
            before, last, op, _hash = group_file_versions(self._entries, source_group, path)
            chip = Gtk.ToggleButton()
            chip.set_has_frame(False)
            chip.add_css_class('pill')
            chip.set_active(path == self._selected_file)
            chip.set_tooltip_text('{} ({})'.format(path, op))
            a11y.label_widget(chip, '{} ({})'.format(path, op))
            chip_label = Gtk.Label(label='{}  {}'.format(op, path), xalign=0)
            chip_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            chip_label.set_max_width_chars(18)
            chip.set_child(chip_label)
            chip.connect('clicked', self._on_chip_clicked, path)
            self.chips_box.append(chip)

        if is_label:
            label = item['label']
            self.detail_title.set_label(label.get('message') or '')
            self.detail_title.set_tooltip_text(label.get('message') or '')
            self.detail_meta.set_label('{} · {} · commit {}'.format(
                label.get('author') or '', format_time(label.get('ts')),
                (label.get('commit') or '')[:8]))
        else:
            when = format_time_range(item['first'].get('ts'), item['last'].get('ts'))
            self.detail_meta.set_label('{} · {}'.format(', '.join(item['authors']), when))

    def _on_chip_clicked(self, button, path):
        if self._selected_item is not None:
            self._selected_file = path
            for child in self.chips_box:
                child.set_active(child is button)
            self._load_diff()

    def _selected_file_entry(self):
        group = self._diff_source_group()
        if group is None:
            return None
        return group_file_versions(self._entries, group, self._selected_file)

    def _load_diff(self):
        entry = self._selected_file_entry()
        if entry is None:
            return
        before, last, op, file_hash = entry
        self.diff_view.get_buffer().set_text(_('Loading diff…'))
        session = self.session
        pid = self._selected_project_id()
        before_hash = (before or {}).get('hash') if (before or {}).get('op') != 'delete' else None
        last_hash = last.get('hash') if last.get('op') != 'delete' else None
        if before and before.get('binary') or last.get('binary'):
            self.diff_view.get_buffer().set_text(
                _('{} is a binary file — {} in this step.').format(self._selected_file, last.get('op')))

            self.detail_meta.set_tooltip_text(_('Binary file cannot be shown as text diff.'))
            return

        def fetch():
            old_text = read_blob_text(session, before_hash, pid=pid, cache=self._diff_cache) if before_hash else ''
            new_text = read_blob_text(session, last_hash, pid=pid, cache=self._diff_cache) if last_hash else ''
            return old_text, new_text

        def done(result, error):
            if error is not None:
                self.diff_view.get_buffer().set_text(str(error))
                return
            if self._selected_item is not self._selected_item_at_request:
                return
            old_text, new_text = result
            self._render_diff_text(old_text, new_text)

        self._selected_item_at_request = self._selected_item
        self._selected_file_at_request = self._selected_file
        run_async(self, fetch, done)

    def _render_diff_text(self, old_text, new_text):
        rows = align_diff_rows(old_text, new_text)
        buf = self.diff_view.get_buffer()
        buf.set_text('')
        end = buf.get_end_iter()
        if not rows:
            buf.insert(end, _('No changes in this file.'))
            return
        tag_table = buf.get_tag_table()
        add_tag = tag_table.lookup('diff-add')
        del_tag = tag_table.lookup('diff-del')
        truncated = len(rows) > MAX_DIFF_ROWS
        for kind, old_no, new_no, text in rows[:MAX_DIFF_ROWS]:
            prefix = ('{:>4}     - '.format(old_no) if kind == 'del'
                      else ('     {:>4} + '.format(new_no) if kind == 'add'
                            else '{:>4} {:>4}   '.format(old_no, new_no)))
            start = buf.get_end_iter()
            buf.insert(start, prefix + text + '\n')
            if kind in ('del', 'add'):
                tag = del_tag if kind == 'del' else add_tag
                buf.apply_tag(tag, start, buf.get_end_iter())
        if truncated:
            buf.insert(buf.get_end_iter(), _('… (diff truncated: too many lines)\n'))

    def _on_open_diff_window(self, *_a):
        group = self._diff_source_group()
        if group is not None:
            self._present_diff_window_for_group(group, self._selected_item)

    # ------------------------------------------------------------------ 写操作（标签 / 恢复 / 回滚）

    def _confirm(self, heading, body, confirm_label, callback):
        alert = Adw.AlertDialog(heading=heading, body=body)
        alert.add_response('cancel', _('Cancel'))
        alert.add_response('ok', confirm_label)
        alert.set_response_appearance('ok', Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response('cancel')
        alert.set_close_response('cancel')
        alert.connect('response', lambda _d, response: callback() if response == 'ok' else None)
        alert.present(_parent_window(self))

    def _on_create_label(self, *_a, allow_large=False):
        message = (self.label_entry.get_text() or '').strip()
        if self._busy or not message or not self._is_usable():
            return
        pid = self._selected_project_id()
        session = self.session

        def do():
            try:
                return api_call(session, 'POST', '/api/label', pid=pid,
                                body={'message': message, 'allowLarge': allow_large}, timeout=60)
            except Exception as exc:
                files = large_files_from_error(exc)
                if files and not allow_large:
                    return ('large', files)
                raise

        self.set_busy(True)
        self._show_status(_('Labeling version…'))

        def done(result, error):
            if isinstance(result, tuple) and result and result[0] == 'large':
                files = result[1]
                self._confirm(
                    _('Commit Large Files?'),
                    _('{count} large file(s) would be committed:\n{files}\n\nCommit them anyway?').format(
                        count=len(files), files='\n'.join(files[:12])),
                    _('Commit'),
                    lambda: self._on_create_label(allow_large=True))
                return
            if error is not None:
                self._show_status(_('Label failed: {error}').format(error=error), True)
                return
            self.label_entry.set_text('')
            self.refresh(force=True)

        run_async(self, do, done)

    def _on_revert_label(self, *_a):
        item = self._selected_item
        if self._busy or not item or item.get('kind') != 'label':
            return
        label = item['label']
        commit, msg = label.get('commit'), label.get('message') or ''
        if not commit:
            return
        pid = self._selected_project_id()
        session = self.session

        def run():
            return api_call(session, 'POST', '/api/git/revert', pid=pid,
                            body={'commit': commit, 'message': msg}, timeout=60)

        self._confirm(
            _('Revert Project to This Label?'),
            _('Put every file back to "{label}"? The current state stays in history and the revert is saved as a new label.').format(label=msg),
            _('Revert'),
            lambda: self._run_write(run, _('Reverted to "{label}"').format(label=msg)))

    def _on_restore_file(self, *_a):
        entry = self._selected_file_entry()
        if self._busy or entry is None:
            return
        before, last, _op, file_hash = entry
        del before
        path = self._selected_file
        pid = self._selected_project_id()
        session = self.session

        def run():
            return api_call(session, 'POST', '/api/history/restore-file', pid=pid,
                            body={'path': path, 'hash': file_hash}, timeout=60)

        self._confirm(
            _('Restore This File?'),
            _('Set "{path}" back to this version? Everyone sees the change live, and it can be undone from history.').format(path=path),
            _('Restore'),
            lambda: self._run_write(run, _('Restored {path}').format(path=path), reload_diff=True))

    def _on_restore_group(self, *_a):
        item = self._selected_item
        if self._busy or not item or item.get('kind') != 'group':
            return
        group_id = item['last'].get('id')
        when = format_time(item['last'].get('ts'))
        pid = self._selected_project_id()
        session = self.session

        def run():
            return api_call(session, 'POST', '/api/history/restore-project', pid=pid,
                            body={'id': group_id}, timeout=60)

        self._confirm(
            _('Restore Project to This Point?'),
            _('Put every file back to how it was at {}? The current state stays in history.').format(when),
            _('Restore'),
            lambda: self._run_write(run, _('Project restored')))

    def _run_write(self, fn, ok_message, reload_diff=False):
        self.set_busy(True)
        self._show_status(_('Working…'))

        def done(result, error):
            if error is not None:
                self._show_status(_('Operation failed: {error}').format(error=error), True)
                return
            self.history_stack.set_visible_child_name('timeline' if not reload_diff else 'detail')
            self._show_status(ok_message)
            self.refresh(force=True)
            if reload_diff:
                GLib.timeout_add(600, self._reload_diff_once)

        run_async(self, fn, done)

    def _reload_diff_once(self):
        if self._selected_item and self._selected_item.get('kind') == 'group':
            self._load_diff()
        return False

    # ------------------------------------------------------------------ Git Remote 子页

    def _build_git_remote_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        # 顶距归零：与子视图切换器行的 6px 间距由 .sidebar-toolbar.subview-row 的
        # 6px 底距承担（§5.5），不叠加 6px 顶 margin。
        scroll, box = make_scrolled_box(spacing=10, margin_top=0)
        page.append(scroll)

        # 直接通过 PreferencesGroup.add() 添加行（与兄弟页偏好分组写法一致，
        # 不再手动在 PreferencesGroup 里再套一层 boxed-list，避免双层容器投影与多余边距）。
        status_group = Adw.PreferencesGroup(title=_('Repository Status'))
        self.git_status_row = Adw.ActionRow(title=_('Status'))
        ellipsize_row(self.git_status_row)
        status_group.add(self.git_status_row)
        box.append(status_group)

        remote_group = Adw.PreferencesGroup(title=_('Remote (origin)'))
        # 远端 URL 输入行：用普通 Entry + 34×34 保存图标按钮，避免 EntryRow 自带铅笔 indicator 并排拥挤。
        # 直接落在侧栏底色上，不垫 boxed-list 卡片（下方移除内部分组的 boxed-list 样式类，
        # 并挂 .git-remote-list 清掉主题给裸 ListBox 的列表底色与行内 padding）。
        remote_row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.git_remote_row = Gtk.Entry()
        self.git_remote_row.set_hexpand(True)
        self.git_remote_row.set_valign(Gtk.Align.CENTER)
        self.git_remote_row.set_placeholder_text(_('Remote URL (https:// or git@…)'))
        a11y.label_widget(self.git_remote_row, _('Remote URL'))
        self.git_remote_row.set_tooltip_text(_('Remote URL (https:// or git@…)'))
        self.git_remote_row.connect('activate', self._on_save_remote)
        remote_row_box.append(self.git_remote_row)
        remote_save_btn = make_icon_button('document-save-symbolic', _('Save Remote'))
        remote_row_box.append(remote_save_btn)
        remote_save_btn.connect('clicked', self._on_save_remote)
        remote_list_row = Gtk.ListBoxRow()
        remote_list_row.set_child(remote_row_box)
        self.remote_row_container = remote_list_row
        remote_group.add(remote_list_row)
        # PreferencesGroup 内部 ListBox 默认带 boxed-list 圆角卡片；这里输入框与保存按钮
        # 直接放在侧栏底色上，不要卡片。注意只摘掉 boxed-list 不够：ListBox 会退回主题
        # 自带的列表样式（整块列表底色 + 行内 2px padding），在侧栏底色上就是一块直角
        # 白底垫在行下面。.git-remote-list 负责把列表与行的底色/描边/水平 padding 清零，
        # 让输入框左缘和保存按钮右缘贴齐同组卡片的边缘线。
        remote_group_list = remote_list_row.get_parent()
        if isinstance(remote_group_list, Gtk.ListBox):
            remote_group_list.remove_css_class('boxed-list')
            remote_group_list.add_css_class('git-remote-list')
        box.append(remote_group)

        action_group = Adw.PreferencesGroup(title=_('Labels and Sync'))
        label_row = Adw.ActionRow(title=_('Label version…'), subtitle=_('Save a named Git commit'))
        ellipsize_row(label_row)
        label_btn = make_icon_button('tag-add-symbolic', _('Label Version…'))
        label_btn.connect('clicked', self._on_git_label_clicked)
        label_row.add_suffix(label_btn)
        label_row.set_activatable(True)
        label_row.connect('activated', self._on_git_label_clicked)
        action_group.add(label_row)

        sync_row = Adw.ActionRow(title=_('Sync with Remote'), subtitle=_('Pull and push with labels'))
        ellipsize_row(sync_row)
        pull_btn = make_icon_button('base-down-arrow-symbolic', _('Pull'))
        pull_btn.connect('clicked', self._on_git_pull)
        push_btn = make_icon_button('base-up-arrow-symbolic', _('Push'))
        push_btn.connect('clicked', self._on_git_push)
        sync_row.add_suffix(pull_btn)
        sync_row.add_suffix(push_btn)
        action_group.add(sync_row)
        box.append(action_group)

        key_group = Adw.PreferencesGroup(title=_('Deploy Key'))
        self.key_group = key_group
        self.deploy_key_row = Adw.ActionRow(title=_('Manage Deploy Key'))
        ellipsize_row(self.deploy_key_row)
        self.key_menu_btn = make_menu_button(_('Deploy Key Actions'))
        _ag, self._key_menu_actions = build_action_menu(self.key_menu_btn, 'git-key', [
            [(_('Create Deploy Key'), 'create-key', 'list-add-symbolic')],
            [
                (_('Copy Public Key'), 'copy-key', 'edit-copy-symbolic'),
                (_('Copy Instructions for an Agent'), 'copy-instructions', 'utilities-terminal-symbolic'),
            ],
            [(_('Test Connection'), 'test-remote', 'network-transmit-receive-symbolic')],
        ])
        set_menu_action_handler(self._key_menu_actions, 'create-key', self._on_create_deploy_key)
        set_menu_action_handler(self._key_menu_actions, 'copy-key', self._on_copy_deploy_key)
        set_menu_action_handler(self._key_menu_actions, 'copy-instructions', self._on_copy_key_instructions)
        set_menu_action_handler(self._key_menu_actions, 'test-remote', self._on_test_git_remote)
        self.deploy_key_row.add_suffix(self.key_menu_btn)
        self.deploy_key_row.set_activatable_widget(self.key_menu_btn)
        key_group.add(self.deploy_key_row)
        self.copy_key_row = self.deploy_key_row
        self.key_agent_row = self.deploy_key_row
        box.append(key_group)

        download_group = Adw.PreferencesGroup(title=_('Download'))
        download_row = Adw.ActionRow(title=_('Download Project'))
        ellipsize_row(download_row)
        download_btn = make_menu_button(_('Download'), icon_name='folder-download-symbolic')
        _ag, self._download_menu_actions = build_action_menu(download_btn, 'git-dl', [[
            (_('Project as .zip'), 'zip', 'folder-download-symbolic'),
            (_('Project as .zip + comments'), 'zip-comments', 'comment-symbolic'),
            (_('Compiled PDF'), 'pdf', 'folder-download-symbolic'),
            (_('Compiled PDF with comments'), 'pdf-comments', 'comment-symbolic'),
        ]])
        set_menu_action_handler(self._download_menu_actions, 'zip', self._on_download_zip)
        set_menu_action_handler(self._download_menu_actions, 'zip-comments', self._on_download_zip_comments)
        set_menu_action_handler(self._download_menu_actions, 'pdf', self._on_download_pdf)
        set_menu_action_handler(self._download_menu_actions, 'pdf-comments', self._on_download_annotated_pdf)
        download_row.add_suffix(download_btn)
        download_row.set_activatable_widget(download_btn)
        download_group.add(download_row)
        box.append(download_group)

        self.git_output = Gtk.TextView()
        self.git_output.set_editable(False)
        self.git_output.set_cursor_visible(False)
        self.git_output.set_monospace(True)
        self.git_output.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.git_output.set_left_margin(UIZoomManager.scale_px(6))
        self.git_output.set_right_margin(UIZoomManager.scale_px(6))
        self.git_output.set_top_margin(UIZoomManager.scale_px(6))
        self.git_output.set_bottom_margin(UIZoomManager.scale_px(6))
        self._git_output_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._git_output_box.add_css_class('card')
        self._git_output_box.add_css_class('git-output-card')
        # TextView 自身会铺一层直角主题底色，盖住 .card 的圆角；与 text_input_card
        # 同理：底与圆角只画在外层卡片上，子件透明并裁到圆角内。
        self._git_output_box.set_overflow(Gtk.Overflow.HIDDEN)
        self._git_output_box.append(self.git_output)
        self._git_output_box.set_visible(False)
        box.append(self._git_output_box)
        # Git Remote 作为 CollabPage 的独立子页（git 档）挂载，不嵌在 History 栈里。
        page.set_session = lambda session: self.set_git_session(session)
        page.set_active = lambda active: self.set_git_active(active)
        page.refresh = self.refresh_git
        self.git_widget = page
        self._deploy_key = None
        self._git_host = ''
        self._git_project_name = ''

    def _on_download_zip(self, *_a):
        self._download_file('zip', annotated=False, with_comments=False)

    def _on_download_zip_comments(self, *_a):
        self._download_file('zip', annotated=False, with_comments=True)

    def _on_download_pdf(self, *_a):
        self._download_file('pdf', annotated=False, with_comments=False)

    def _on_download_annotated_pdf(self, *_a):
        self._download_file('pdf', annotated=True, with_comments=True)

    def _download_file(self, kind, annotated, with_comments):
        import json
        import threading
        import urllib.request
        from urllib.parse import quote, urlencode
        from setzer.workspace.sidebar.collab_page.panel_helpers import save_bytes_to_file

        session = self.session
        if not session_usable(session):
            show_toast(self, _('Live collaboration is not active.'))
            return
        pid = self._selected_project_id() or 'project'
        base = base_url_of(session)
        user_name = getattr(session, 'user_name', None) or ''
        parent = _parent_window(self)
        if parent is None:
            from setzer.app.service_locator import ServiceLocator
            parent = ServiceLocator.get_main_window()

        def worker():
            data, error = None, None
            try:
                params = {'project': pid, 'name': user_name}
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                if kind == 'zip':
                    if with_comments:
                        params['comments'] = '1'
                    url = base.rstrip('/') + '/api/zip?' + urlencode(params)
                    req = urllib.request.Request(url, method='GET')
                    suffix = ' (comments).zip' if with_comments else '.zip'
                elif annotated:
                    url = '{}/pdf/{}/output.pdf?comments=1&{}'.format(
                        base.rstrip('/'), quote(pid, safe=''), urlencode(params))
                    body = json.dumps({'positions': {}}).encode('utf-8')
                    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
                    suffix = ' (comments).pdf'
                else:
                    url = '{}/pdf/{}/output.pdf?download=1&{}'.format(
                        base.rstrip('/'), quote(pid, safe=''), urlencode(params))
                    req = urllib.request.Request(url, method='GET')
                    suffix = '.pdf'
                with opener.open(req, timeout=90) as resp:
                    data = resp.read()
            except Exception as exc:  # noqa: BLE001
                error = exc

            def finish():
                if error is not None:
                    show_toast(self, _('Download failed: {error}').format(error=error))
                else:
                    save_bytes_to_file(parent, pid + suffix, data)
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def set_git_session(self, session):
        if self.session is not session:
            self.set_session(session)
        self.refresh_git()

    def set_git_active(self, active):
        self._git_active = bool(active)
        if active and self._is_usable():
            self._sync_projects()
            self.refresh_git()

    def refresh_git(self):
        if not self._is_usable():
            return
        self._sync_projects()
        pid = self._selected_project_id()
        if pid != self._git_loaded_project_id:
            # 切换共享项目后先清空旧项目的远端/输出/密钥展示，避免新项目
            # 状态返回前误显示或复制上一项目的值。
            self.git_status_row.set_subtitle('')
            self.git_remote_row.set_text('')
            self._git_output_box.set_visible(False)
            self._deploy_key = None
            self.deploy_key_row.set_subtitle('')
            self.key_group.set_description('')
            self._key_menu_actions['create-key'].set_enabled(True)
            self._key_menu_actions['copy-key'].set_enabled(False)
            self._key_menu_actions['copy-instructions'].set_enabled(False)
        session = self.session

        def do():
            return api_call(session, 'GET', '/api/git', pid=pid, timeout=30)

        # 状态查询与写操作各用一套序号：切换文档触发的状态刷新不能把正在
        # 进行中的 Push/Pull/保存远端回调当成过期结果丢掉。
        run_async(self, do, self._apply_git_status, serial_key='_git_status_serial')

    def _apply_git_status(self, data, error):
        if error is None and not isinstance(data, dict):
            error = 'Unexpected response from server ({})'.format(type(data).__name__)
        if error is not None:
            self.git_status_row.set_subtitle(str(error))
            return
        pid = self._selected_project_id()
        status = data.get('status') or {}
        self._deploy_key = data.get('deployKey')
        self._git_host = data.get('host') or ''
        self._git_project_name = pid
        branch = status.get('branch') or ''
        remote = status.get('remote') or ''
        ahead, behind = status.get('ahead'), status.get('behind')
        since = _('no labels yet') if not status.get('hasCommits') else (_('unlabelled changes') if status.get('dirty') else _('nothing new since label'))
        sync = (f'{ahead} to push, {behind} to pull' if ahead is not None
                else (_('not pushed yet') if remote else _('no remote')))
        self.git_status_row.set_subtitle(_('{branch} · {since} · {sync}').format(branch=branch, since=since, sync=sync))
        self.git_status_row.set_tooltip_text(remote)
        if pid != self._git_loaded_project_id or not self.git_remote_row.get_text():
            self.git_remote_row.set_text(remote)
        self._git_loaded_project_id = pid
        has_key = bool(self._deploy_key)
        self._key_menu_actions['create-key'].set_enabled(not has_key)
        self._key_menu_actions['copy-key'].set_enabled(has_key)
        self._key_menu_actions['copy-instructions'].set_enabled(has_key)
        self.deploy_key_row.set_subtitle(_('Public key generated') if has_key else _('No deploy key yet'))
        is_ssh = remote.startswith('git@') or remote.startswith('ssh://')
        if has_key:
            key_desc = _('Add this public key to the repository as a deploy key with write access.')
        elif not remote or is_ssh:
            key_desc = _('Use an SSH remote to push to a private repository with this project’s deploy key.')
        else:
            key_desc = _('This remote uses HTTPS: fine for pulling public repositories. To push, use an SSH remote.')
        self.key_group.set_description(key_desc)

    def _git_write(self, method, path, body, label, allow_large=False):
        pid = self._selected_project_id()
        session = self.session

        def do():
            try:
                return api_call(session, method, path, pid=pid,
                                body=body if method == 'POST' else body,
                                timeout=60)
            except Exception as exc:
                files = large_files_from_error(exc)
                if files and not allow_large and isinstance(body, dict):
                    return ('large', files)
                raise

        self._git_output_box.set_visible(True)
        self.git_output.get_buffer().set_text(_('{label}…').format(label=label))

        def done(result, error):
            if isinstance(result, tuple) and result and result[0] == 'large':
                files = result[1]
                self._confirm(
                    _('Commit Large Files?'),
                    _('{count} large file(s) would be committed:\n{files}').format(count=len(files), files='\n'.join(files[:12])),
                    _('Commit & Continue'),
                    lambda: self._git_write(method, path, dict(body, allowLarge=True), label, allow_large=True))
                return
            if error is not None:
                self.git_output.get_buffer().set_text('{label}: {err}'.format(label=label, err=format_api_error(error)))
            elif isinstance(result, dict):
                text = result.get('output') or _('{label}: done.').format(label=label)
                self.git_output.get_buffer().set_text(text)
            else:
                self.git_output.get_buffer().set_text(_('{label}: done.').format(label=label))
            self._git_output_box.set_visible(True)
            self.refresh_git()
            if path in ('/api/git/push', '/api/git/pull'):
                self.refresh(force=True)

        run_async(self, do, done, serial_key='_git_req_serial')

    def _on_save_remote(self, *_a):
        url = self.git_remote_row.get_text().strip()
        self._git_write('POST', '/api/git/remote', {'url': url}, _('Saving remote'))

    def _on_git_pull(self, *_a):
        self._git_write('POST', '/api/git/pull', {'allowLarge': False}, _('Pulling'))

    def _on_git_push(self, *_a):
        self._git_write('POST', '/api/git/push', {}, _('Pushing'))

    def _on_git_label_clicked(self, *_a):
        # Git 是 CollabPage 独立子页：创建标签回到 History 页的标签输入框。
        parent_page = self.git_widget.get_parent() if self.git_widget else None
        while parent_page is not None and not hasattr(parent_page, 'show_tab'):
            parent_page = parent_page.get_parent()
        if parent_page is not None:
            parent_page.show_tab('history')
        self.label_entry.grab_focus()

    def _on_create_deploy_key(self, *_a):
        pid = self._selected_project_id()
        session = self.session

        def do():
            return api_call(session, 'POST', '/api/git/deploy-key', pid=pid, body={}, timeout=30)

        def done(result, error):
            if error is not None:
                show_toast(self, str(error))
            else:
                self._deploy_key = result.get('deployKey') if isinstance(result, dict) else None
                self.refresh_git()

        run_async(self, do, done, serial_key='_git_req_serial')

    def _on_copy_deploy_key(self, *_a):
        if self._deploy_key:
            copy_text(self, self._deploy_key)
            show_toast(self, _('Key copied'))

    def _on_copy_key_instructions(self, *_a):
        import re
        m = re.search(r'github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$', self.git_remote_row.get_text() or '')
        repo = '{}/{}'.format(m.group(1), m.group(2)) if m else 'OWNER/REPO'
        title = 'TeXWerk: {} ({})'.format(self._git_project_name, self._git_host)
        text = (
            'Please give the TeXWerk server push access to the GitHub repository {repo} using the GitHub CLI (gh).\n\n'
            "cat > /tmp/texwerk-deploy-key.pub <<'EOF'\n{key}\nEOF\n"
            'gh repo deploy-key add /tmp/texwerk-deploy-key.pub --repo {repo} --allow-write --title "{title}"\n'
            'gh repo deploy-key list --repo {repo}\n'
        ).format(repo=repo, key=self._deploy_key or '', title=title)
        copy_text(self, text)
        show_toast(self, _('Instructions copied — paste them into your agent'))

    def _on_test_git_remote(self, *_a):
        self._git_write('POST', '/api/git/test', {}, _('Testing the connection'))
