#!/usr/bin/env python3
# Copyright (C) 2017-present Robert Griesel
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, GObject, Adw, GLib

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import animation_prefs
from setzer.widgets.search_highlight import escape_markup


class SearchHistoryPopup(Gtk.Popover):
    """Popover showing search/replace history entries.

    Entries live in an Adw.PreferencesGroup boxed-list card (settings-page
    look). Above it sits a centered title with a red icon-only Clear History
    button on the right. The popup height follows its content, capped by the
    scroller's max height; no fixed minimum height is imposed. Rows activate
    via the ActionRow 'activated' signal; on map the first row takes focus
    instead of the clear button, so Enter cannot clear history by accident.
    """

    __gsignals__ = {
        'item-selected': (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        'item-deleted': (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__()
        self.add_css_class('search-history-popover')
        self.set_size_request(UIZoomManager.scale_px(400), -1)
        self.set_can_focus(True)
        self.connect('map', self._on_map)

        # 外围留白由 popover 自带 contents padding 提供；内部段间距用 sm=6。
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.set_spacing(UIZoomManager.scale_px(6))

        # --- centered header: title + red icon-only clear ---
        self._header = Gtk.CenterBox()
        self._header.set_margin_start(UIZoomManager.scale_px(6))
        self._header.set_margin_end(UIZoomManager.scale_px(6))

        self._title_label = Gtk.Label(label=_('Search History'))
        self._title_label.add_css_class('heading')
        self._title_label.set_valign(Gtk.Align.CENTER)
        self._header.set_center_widget(self._title_label)

        self._clear_button = Gtk.Button.new_from_icon_name('user-trash-symbolic')
        self._clear_button.add_css_class('destructive-action')
        self._clear_button.set_valign(Gtk.Align.CENTER)
        self._clear_button.set_tooltip_text(_('Clear History'))
        self._clear_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Clear History')])
        self._clear_button.connect('clicked', self._on_clear_clicked)
        self._header.set_end_widget(self._clear_button)
        content.append(self._header)

        # --- settings-style boxed-list card (group header hidden) ---
        self._group = Adw.PreferencesGroup()
        # 卡片投影（四周约 5px）留在 viewport 内，避免被 ScrolledWindow 裁掉
        # （docs/dev/gtk-pitfalls.md 3.2）；顶部 6px 同时隔开标题栏，
        # 防止标题看起来压住列表、顶部阴影缺失。6px 取 sm 档。
        self._group.set_margin_top(UIZoomManager.scale_px(6))
        self._group.set_margin_start(UIZoomManager.scale_px(6))
        self._group.set_margin_end(UIZoomManager.scale_px(6))
        self._group.set_margin_bottom(UIZoomManager.scale_px(6))

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # propagate_natural_height：高度跟随内容（否则 natural 被钉死、
        # max_content_height 永不生效）；超长历史封顶后在列表内部滚动，
        # 不给弹窗设固定最小高度。
        self._scroller.set_propagate_natural_height(True)
        self._scroller.set_max_content_height(UIZoomManager.scale_px(460))
        self._scroller.set_child(self._group)
        content.append(self._scroller)

        # --- empty state (ui-guidelines「空状态」：Adw.StatusPage，不留白板) ---
        self._empty_status = Adw.StatusPage()
        self._empty_status.add_css_class('compact')
        self._empty_status.add_css_class('search-history-empty')
        self._empty_status.set_icon_name('document-open-recent-symbolic')
        self._empty_status.set_title(_('No History'))
        self._empty_status.set_visible(False)
        content.append(self._empty_status)

        self.set_child(content)
        self._clear_callback = None
        self._rows = []

    def populate(self, items, on_clear=None):
        """Fill the popup with history strings.

        ``items`` is a list of strings (most-recent first). ``on_clear`` is
        called (without arguments) when the user clicks Clear.
        """
        self._clear_callback = on_clear
        self._clear_list()

        # 减弱动画（§8.2 / docs/ui-guidelines.md）：CSS 里 hover 淡入删除按钮的
        # `transition: opacity 150ms` 不走 animation_prefs 登记的 Revealer/Stack
        # 通道，须像 .preview-card 那样按偏好挂 .no-transition 关掉。populate
        # 每次弹出前都跑，偏好中途切换下次打开即生效。
        if animation_prefs.is_reduced():
            self.add_css_class('no-transition')
        else:
            self.remove_css_class('no-transition')

        if not items:
            self._show_empty_state()
            return

        self._scroller.set_visible(True)
        self._clear_button.set_visible(True)
        self._empty_status.set_visible(False)

        for text in items:
            row = self._make_row(text)
            self._group.add(row)
            self._rows.append(row)

    def _show_empty_state(self):
        '''无条目：隐藏列表与 Clear（标题保留），显示 StatusPage 空状态。'''
        self._scroller.set_visible(False)
        self._clear_button.set_visible(False)
        self._empty_status.set_visible(True)

    def _clear_list(self):
        for row in self._rows:
            self._group.remove(row)
        self._rows = []

    def _make_row(self, text):
        row = Adw.ActionRow()
        row.set_activatable(True)
        # ActionRow 标题自带 ellipsize，无需原 60 字手动截断；
        # 换行符压平为单行显示，row._text 仍保留原文供信号使用。
        # 查询串是用户原样输入（可能含 `&` / `<`），行标题按 Pango markup
        # 解析，必须转义（gtk-pitfalls §4.8）。
        row.set_title(escape_markup(text.replace('\n', ' ')))
        row.set_tooltip_text(text)
        row.connect('activated', self._on_row_activated)

        delete_btn = Gtk.Button()
        delete_btn.set_icon_name('window-close-symbolic')
        delete_btn.add_css_class('flat')
        delete_btn.set_can_focus(True)
        delete_btn.set_tooltip_text(_('Remove From History'))
        delete_btn.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Remove From History')])
        # suffix 盒子默认纵向 fill，会把按钮拉伸到整行高，悬停背景变成
        # 高条；valign=CENTER 保留 Adwaita 图标按钮的自然尺寸与点击区域。
        delete_btn.set_valign(Gtk.Align.CENTER)
        delete_btn.connect('clicked', self._on_delete_clicked, row)
        row.add_suffix(delete_btn)

        row._text = text
        return row

    def _on_row_activated(self, row):
        if hasattr(row, '_text'):
            self.emit('item-selected', row._text)
        self.popdown()

    def _on_delete_clicked(self, button, row):
        removed_index = row.get_index()
        self.emit('item-deleted', getattr(row, '_text', ''))
        if row in self._rows:
            self._rows.remove(row)
        self._group.remove(row)
        next_row = self._group.get_row(removed_index)
        if next_row is None and removed_index > 0:
            next_row = self._group.get_row(removed_index - 1)
        if next_row is None:
            self._show_empty_state()
        else:
            next_row.grab_focus()

    def _on_map(self, popover):
        GLib.idle_add(self._grab_initial_focus)

    def _grab_initial_focus(self):
        if not self.get_mapped():
            return GLib.SOURCE_REMOVE
        first_row = self._group.get_row(0)
        if first_row is not None:
            # 行自身的 grab_focus 才会初始化内部 ListBox 的 cursor_row，
            # 上下方向键与 Enter 激活依赖它（见 gtklistbox.c）。
            first_row.grab_focus()
        return GLib.SOURCE_REMOVE

    def _on_clear_clicked(self, button):
        if callable(self._clear_callback):
            self._clear_callback()
        self.popdown()
