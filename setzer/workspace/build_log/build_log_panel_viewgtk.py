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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gdk, Gio, GObject, GLib, Pango

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.clamp import create_scaled_clamp
from setzer.helpers import a11y, animation_prefs
from setzer.helpers.build_status_text import format_build_status
from setzer.helpers.ellipsize import ellipsize_row_subtitle
from setzer.widgets.search_highlight import highlight
from setzer.widgets.search_entry.search_entry import SearchEntry
from setzer.workspace.build_log.build_log_presenter import classify_warning_type
import os.path


# build-log item 类型 → 图标名（与旧 BuildLogList 保持一致）。
ICON_MAP = {
    'Error': 'dialog-error-symbolic',
    'Warning': 'dialog-warning-symbolic',
    'Badbox': 'own-badbox-symbolic',
}

# 面板内 group 的显示顺序：错误置顶，警告居中，badbox 居底。
TYPE_ORDER = ['Error', 'Warning', 'Badbox']


class BuildLogBottomBar(Gtk.Box):
    '''peek 态的底部摘要条。

    AdwBottomSheet 在关闭（open=False）且 reveal-bottom-bar=True 时显示
    它；点空白处由库内建展开，本组件只负责内容与两颗显式按钮。
    '''

    def __init__(self):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.HORIZONTAL,
                         spacing=UIZoomManager.scale_px(6))
        self.add_css_class('build-log-bottom-bar')
        self.set_margin_top(UIZoomManager.scale_px(6))    # --setzer-spacing-sm
        self.set_margin_bottom(UIZoomManager.scale_px(6))
        self.set_margin_start(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        self.set_margin_end(UIZoomManager.scale_px(10))

        self.icon = Gtk.Image(icon_name='build-log-symbolic')
        self.icon.set_valign(Gtk.Align.CENTER)
        self.append(self.icon)

        self.label = Gtk.Label()
        self.label.set_xalign(0)
        self.label.set_hexpand(True)
        self.label.set_ellipsize(Pango.EllipsizeMode.END)
        self.label.set_valign(Gtk.Align.CENTER)
        self.append(self.label)

        self.expand_button = self._make_icon_button(
            'pan-up-symbolic', _('Expand Build Log'))
        self.append(self.expand_button)

        self.close_button = self._make_icon_button(
            'window-close-symbolic', _('Close Build Log'))
        self.append(self.close_button)

        self.on_expand = None
        self.on_close = None
        self.expand_button.connect('clicked', self._on_expand_clicked)
        self.close_button.connect('clicked', self._on_close_clicked)

    @staticmethod
    def _make_icon_button(icon_name, tooltip):
        button = Gtk.Button(icon_name=icon_name)
        button.add_css_class('flat')
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(tooltip)
        a11y.label_widget(button, tooltip)
        button.set_can_focus(True)
        return button

    def _on_expand_clicked(self, button):
        if self.on_expand is not None:
            self.on_expand()

    def _on_close_clicked(self, button):
        if self.on_close is not None:
            self.on_close()

    def set_summary(self, error_count, warning_count, built=True):
        '''更新摘要文字与状态图标。未构建过时只显示面板标题。'''
        if not built:
            self.icon.set_from_icon_name('build-log-symbolic')
            self.label.set_text(_('Build Log'))
            return
        if error_count > 0:
            self.icon.set_from_icon_name('dialog-error-symbolic')
        elif warning_count > 0:
            self.icon.set_from_icon_name('dialog-warning-symbolic')
        else:
            self.icon.set_from_icon_name('object-select-symbolic')
        status = format_build_status(error_count, warning_count)
        self.label.set_text(_('Build Log') + ' · ' + status)


class BuildLogPanelView(Gtk.Box):
    '''Build Log 底部面板的视图层。

    root = Gtk.Box（vertical）→ Adw.ToolbarView（顶栏 Adw.HeaderBar +
    可滚动内容），作为 AdwBottomSheet.sheet。Adw.ToolbarView 是 final
    类型不能直接子类化，因此包一层 Box。BuildLogBottomBar 作为
    AdwBottomSheet.bottom-bar。
    '''

    def __init__(self, main_window):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
        self.main_window = main_window

        self.toolbar_view = Adw.ToolbarView()
        self.toolbar_view.set_vexpand(True)
        self.append(self.toolbar_view)

        # HeaderBar：宿主关闭了库自带的拖拽手柄，标题栏保持正常高度。
        # 关闭入口用底部摘要条 × / 面板内 × / Esc；收起用面板内的
        # collapse 按钮，因此禁用原生窗口按钮。
        self.headerbar = Adw.HeaderBar()
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)
        self.toolbar_view.add_top_bar(self.headerbar)

        self.title_widget = Adw.WindowTitle()
        self.title_widget.set_title(_('Build Log'))
        self.title_widget.set_subtitle('')
        self.headerbar.set_title_widget(self.title_widget)

        # pack_end 的视觉顺序与调用顺序相反：先 pack 的靠近右缘。
        # 左侧：search / filter。右侧（左→右）：restore / ai / more / collapse / close。
        self.close_button = self._make_header_button(
            'window-close-symbolic', _('Close Build Log'))
        self.headerbar.pack_end(self.close_button)

        self.collapse_button = self._make_header_button(
            'pan-down-symbolic', _('Collapse to Summary Bar'))
        self.headerbar.pack_end(self.collapse_button)

        # Used rarely, and the save icon looks like a second collapse button:
        # both have a name in this menu instead.
        self.more_button = Gtk.ToggleButton(icon_name='view-more-symbolic')
        self.more_button.add_css_class('flat')
        self.more_button.set_tooltip_text(_('More Options'))
        a11y.label_widget(self.more_button, _('More Options'))
        self.headerbar.pack_end(self.more_button)

        self.copy_all_action = Gio.SimpleAction.new('copy-all', None)
        self.save_log_action = Gio.SimpleAction.new('save', None)
        more_actions = Gio.SimpleActionGroup()
        more_actions.add_action(self.copy_all_action)
        more_actions.add_action(self.save_log_action)
        self.more_button.insert_action_group('build-log', more_actions)
        more_menu = Gio.Menu()
        more_menu.append(_('Copy All Log Entries'), 'build-log.copy-all')
        more_menu.append(_('Save Log to File'), 'build-log.save')
        self.more_popover = Gtk.PopoverMenu.new_from_model(more_menu)
        self.more_popover.set_parent(self.more_button)
        self.more_button.connect('notify::active', self._on_more_button_active)
        self.more_popover.connect('closed', self._on_more_popover_closed)

        self.ai_fix_all_button = self._make_header_button(
            'ai-slop-symbolic', _('Fix All Errors With AI'))
        self.headerbar.pack_end(self.ai_fix_all_button)

        # Filter 按钮 + 手动 Popover：Gtk.MenuButton 在底部面板/弹窗里偶现
        # 无法二次点击关闭，沿用旧实现的手动 popup/popdown。
        self.filter_button = Gtk.ToggleButton()
        self.filter_button.set_child(Gtk.Image(icon_name='filter-symbolic'))
        self.filter_button.add_css_class('flat')
        self.filter_button.set_tooltip_text(_('Filter Log Entries'))
        a11y.label_widget(self.filter_button, _('Filter Log Entries'))
        self.filter_button.set_can_focus(True)

        self.restore_button = self._make_header_button(
            'edit-undo-symbolic', _('Restore Ignored Warnings'))
        self.restore_button.set_visible(False)
        self.restore_button.connect('clicked', self._on_restore_ignored_clicked)
        self.headerbar.pack_end(self.restore_button)
        self.on_restore_ignored_callback = None

        self.search_button = Gtk.ToggleButton(icon_name='edit-find-symbolic')
        self.search_button.add_css_class('flat')
        self.search_button.set_tooltip_text(_('Search Build Log'))
        a11y.label_widget(self.search_button, _('Search Build Log'))
        self.search_button.set_can_focus(True)
        self.headerbar.pack_start(self.search_button)
        self.headerbar.pack_start(self.filter_button)

        self.filter_popover = self._create_filter_popover()
        self.filter_popover.set_parent(self.filter_button)
        self.filter_button.connect('notify::active', self._on_filter_button_active)
        self.filter_popover.connect('closed', self._on_filter_popover_closed)
        self.file_combo = self.filter_popover.file_combo
        self.type_combo = self.filter_popover.type_combo
        self.error_check = self.filter_popover.error_check
        self.warning_check = self.filter_popover.warning_check
        self.badbox_check = self.filter_popover.badbox_check
        self.line_min_row = self.filter_popover.line_min_row
        self.line_max_row = self.filter_popover.line_max_row

        # 搜索栏用 Revealer + SearchEntry，不挂顶层 key controller（Esc 交给
        # AdwBottomSheet 的 LOCAL shortcut）。
        self.search_revealer = Gtk.Revealer()
        animation_prefs.set_transition(
            self.search_revealer, Gtk.RevealerTransitionType.SLIDE_DOWN, 150)
        search_clamp = create_scaled_clamp()
        search_bar_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        search_bar_box.set_margin_top(UIZoomManager.scale_px(4))
        search_bar_box.set_margin_bottom(UIZoomManager.scale_px(4))
        search_bar_box.set_margin_start(UIZoomManager.scale_px(6))
        search_bar_box.set_margin_end(UIZoomManager.scale_px(6))
        self.search_entry = SearchEntry()
        self.search_entry.set_hexpand(True)
        search_bar_box.append(self.search_entry)
        search_clamp.set_child(search_bar_box)
        self.search_revealer.set_child(search_clamp)
        self.search_button.bind_property(
            'active', self.search_revealer, 'reveal-child',
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)

        # 内容：自建 ScrolledWindow（propagate-natural-height + max-content-height）
        # 而不是 Adw.PreferencesPage——后者的内部滚动会把面板撑满整列。
        # 360 只是首次分配前的兜底，实际值由 BuildLogPlacement 按宿主
        # 高度算出的预算覆盖（compute_sheet_budget）。
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_propagate_natural_height(True)
        self.scroller.set_max_content_height(UIZoomManager.scale_px(360))
        self.scroller.set_vexpand(True)

        self.container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # 面板宽度跟随右侧预览列，但日志列表按 preferences 内容的标准
        # 阅读宽度限宽居中（Adw.Clamp 默认 600/400，与 PreferencesPage
        # 内建一致），避免长错误行横向铺满整块面板。
        self.clamp = create_scaled_clamp()
        self.clamp.set_child(self.container)
        self.scroller.set_child(self.clamp)

        self.page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.page.set_margin_top(UIZoomManager.scale_px(6))
        self.page.set_margin_bottom(UIZoomManager.scale_px(12))
        self.page.set_margin_start(UIZoomManager.scale_px(12))
        self.page.set_margin_end(UIZoomManager.scale_px(12))
        self.container.append(self.page)

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_vexpand(True)
        self.toast_overlay.set_child(self.scroller)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.folder_access_banner = Adw.Banner()
        self.folder_access_banner.set_revealed(False)
        self.folder_access_banner.set_button_label(_('Open a Folder…'))
        self.folder_access_banner.connect(
            'button-clicked',
            lambda banner: self.main_window.activate_action(
                'win.open-folder-for-access', None))
        self.content_box.append(self.folder_access_banner)
        self.content_box.append(self.search_revealer)
        self.content_box.append(self.toast_overlay)
        self.toolbar_view.set_content(self.content_box)

        self.on_group_toggle_callback = None

        type_labels = {
            'Error': _('Errors'),
            'Warning': _('Warnings'),
            'Badbox': _('Badboxes'),
        }
        self.groups = {}
        self.lists = {}
        self.revealers = {}
        self.toggle_buttons = {}
        for item_type in TYPE_ORDER:
            group = Adw.PreferencesGroup()
            group.set_title(type_labels[item_type])
            self.page.append(group)
            self.groups[item_type] = group

            toggle_btn = self._make_header_button(
                'pan-down-symbolic', _('Collapse or Expand Group'))
            toggle_btn.connect('clicked', self._on_group_toggle_clicked, item_type)
            group.set_header_suffix(toggle_btn)
            self.toggle_buttons[item_type] = toggle_btn

            revealer = Gtk.Revealer()
            animation_prefs.set_transition(
                revealer, Gtk.RevealerTransitionType.SLIDE_UP, 150)
            lst = BuildLogList(self.toast_overlay)
            revealer.set_child(lst)
            group.add(revealer)
            self.revealers[item_type] = revealer
            self.lists[item_type] = lst

        self.empty_state = Adw.StatusPage()
        self.empty_state.set_icon_name('object-select-symbolic')
        self.empty_state.set_title(_('No Build Log Items to Show'))
        self.empty_state.set_vexpand(True)
        self.empty_state.set_visible(False)
        self.empty_state.set_margin_top(UIZoomManager.scale_px(6))
        self.empty_state.set_margin_bottom(UIZoomManager.scale_px(12))
        self.container.append(self.empty_state)

        # peek 摘要条（AdwBottomSheet.bottom-bar 的子件）。
        self.bottom_bar = BuildLogBottomBar()

    @staticmethod
    def _make_header_button(icon_name, tooltip):
        button = Gtk.Button(icon_name=icon_name)
        button.add_css_class('flat')
        button.set_tooltip_text(tooltip)
        a11y.label_widget(button, tooltip)
        button.set_can_focus(True)
        return button

    @staticmethod
    def _create_filter_popover():
        from setzer.workspace.build_log.build_log_filter_popover import (
            BuildLogFilterPopover)
        return BuildLogFilterPopover()

    def set_max_content_height(self, height):
        '''展开态滚动区的内容高度上限（由主窗口按宿主高度计算）。'''
        if height > 0:
            self.scroller.set_max_content_height(height)

    def prepare_for_reparent(self):
        '''从旧宿主搬出前收起所有独立 popover，避免悬空 surface。'''
        self.filter_popover.popdown()
        self.search_button.set_active(False)
        self.filter_button.set_active(False)
        self.more_popover.popdown()
        self.more_button.set_active(False)
        for lst in self.lists.values():
            lst.popdown_row_menu()

    def _on_filter_button_active(self, button, gparam):
        if button.get_active():
            self.filter_popover.popup()
        else:
            self.filter_popover.popdown()

    def _on_filter_popover_closed(self, popover):
        self.filter_button.set_active(False)

    def _on_more_button_active(self, button, gparam):
        if button.get_active():
            self.more_popover.popup()
        else:
            self.more_popover.popdown()

    def _on_more_popover_closed(self, popover):
        self.more_button.set_active(False)

    def _on_group_toggle_clicked(self, button, item_type):
        revealer = self.revealers.get(item_type)
        if revealer is None:
            return
        expanded = revealer.get_child_revealed()
        new_expanded = not expanded
        self.set_group_expanded(item_type, new_expanded)
        if self.on_group_toggle_callback is not None:
            self.on_group_toggle_callback(item_type, new_expanded)

    def set_group_expanded(self, item_type, expanded):
        revealer = self.revealers.get(item_type)
        toggle_btn = self.toggle_buttons.get(item_type)
        if revealer is None or toggle_btn is None:
            return
        revealer.set_reveal_child(expanded)
        toggle_btn.set_icon_name(
            'pan-down-symbolic' if expanded else 'pan-end-symbolic')

    def clear_all(self):
        for lst in self.lists.values():
            lst.clear_rows()

    def add_item(self, item_type, filename, line_number, description):
        lst = self.lists.get(item_type)
        if lst is None:
            return
        lst.append(lst.make_row(item_type, filename, line_number, description))

    def add_stage_header(self, item_type, stage):
        lst = self.lists.get(item_type)
        if lst is None:
            return
        lst.add_stage_header(stage)

    def set_header_title(self, title, subtitle=''):
        self.title_widget.set_title(title)
        self.title_widget.set_subtitle(subtitle)

    def set_folder_access_hint(self, visible, message=''):
        if message:
            self.folder_access_banner.set_title(message)
        self.folder_access_banner.set_revealed(visible)

    def set_restore_visible(self, visible, count=0):
        if visible and count > 0:
            self.restore_button.set_tooltip_text(
                _('Restore {count} ignored warning type(s)').format(count=count))
            a11y.label_widget(
                self.restore_button,
                _('Restore {count} ignored warning type(s)').format(count=count))
        self.restore_button.set_visible(visible and count > 0)

    def _on_restore_ignored_clicked(self, button):
        if self.on_restore_ignored_callback is not None:
            self.on_restore_ignored_callback()

    def update_file_filter(self, filenames):
        self.filter_popover.set_file_options(filenames)

    def update_type_filter(self, error_types):
        self.filter_popover.set_type_options(error_types)

    def get_selected_types(self):
        return self.filter_popover.get_visible_types()

    def set_selected_types(self, selected_types):
        self.filter_popover.set_visible_types(selected_types)

    def set_filter_active(self, active):
        '''非默认筛选生效时让 filter 按钮脱离 flat。

        筛选条件在 popover 收起后仍持续裁剪列表，而按钮的按下态只表达弹层
        开合，所以列表被裁到空态时看不到任何来源。这里用「有无边框」表达
        过滤生效（同 welcome 页折叠按钮的非 flat 约定），不改按下态、也不
        在关闭弹层时清空条件。
        '''
        if active:
            self.filter_button.remove_css_class('flat')
        else:
            self.filter_button.add_css_class('flat')


class BuildLogList(Gtk.ListBox):
    '''原生 Gtk.ListBox + Adw.ActionRow（与原 BuildLogDialogView 内的实现一致）。'''

    def __init__(self, toast_overlay=None):
        Gtk.ListBox.__init__(self)
        self.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.set_activate_on_single_click(True)
        self.add_css_class('boxed-list')
        self.add_css_class('compact-rows')
        self.ai_fix_row_callback = None
        self.ai_fix_enabled = True
        self.ignore_row_callback = None
        self.search_text = ''
        self.toast_overlay = toast_overlay

        self._row_menu = Gtk.PopoverMenu()
        self._row_menu.set_autohide(True)
        self._row_menu.set_has_arrow(False)
        self._row_menu.set_size_request(UIZoomManager.scale_px(288), -1)
        self._row_menu.set_halign(Gtk.Align.START)
        self._row_menu.connect('map', lambda p: p.grab_focus())
        self._row_menu.connect(
            'closed', lambda p: GLib.idle_add(
                self._clear_row_menu_target, self._row_menu_generation))

        actions = Gio.SimpleActionGroup.new()
        copy_action = Gio.SimpleAction.new('copy', None)
        copy_action.connect('activate', self._on_menu_copy_action)
        actions.add_action(copy_action)
        ignore_action = Gio.SimpleAction.new('ignore', None)
        ignore_action.connect('activate', self._on_menu_ignore_action)
        actions.add_action(ignore_action)
        self.insert_action_group('build-log-context', actions)
        self._row_menu_row = None
        self._row_menu_generation = 0

    def popdown_row_menu(self):
        '''关闭当前右键菜单（reparent 前调用，避免 popover 悬空）。'''
        self._row_menu.popdown()

    def make_row(self, item_type, filename, line_number, description):
        row = Adw.ActionRow()
        row.set_selectable(True)
        row.set_activatable(True)
        row.set_use_markup(True)
        row.add_prefix(Gtk.Image(
            icon_name=ICON_MAP.get(item_type, 'dialog-warning-symbolic')))
        title_text = description if description else ''
        row.set_title(highlight(title_text, self.search_text))
        if description:
            row._full_description = description
            row.set_tooltip_text(description)
        if filename:
            subtitle = os.path.basename(filename)
            if line_number >= 0:
                subtitle += ':' + str(line_number)
            row.set_subtitle(highlight(subtitle, self.search_text) if subtitle else '')
            row._full_subtitle = subtitle
            # 文件名保留头尾（扩展名可见）；tooltip 同时给出完整位置与描述。
            ellipsize_row_subtitle(row)
            location = filename
            if line_number >= 0:
                location += ':' + str(line_number)
            row.set_tooltip_text(
                '{}\n{}'.format(location, description) if description else location)
        row.filename = filename
        row.line_number = line_number
        row.description = description
        row.item_type = item_type

        copy_button = Gtk.Button(icon_name='edit-copy-symbolic')
        copy_button.set_tooltip_text(_('Copy to Clipboard'))
        a11y.label_widget(copy_button, _('Copy to Clipboard'))
        copy_button.add_css_class('flat')
        copy_button.set_valign(Gtk.Align.CENTER)
        copy_button.set_can_focus(True)
        copy_button.connect('clicked', self.on_copy_row_clicked, row)
        row.add_suffix(copy_button)

        if self.ai_fix_enabled:
            ai_fix_button = Gtk.Button(icon_name='ai-slop-symbolic')
            ai_fix_button.set_tooltip_text(_('Fix This Error With AI'))
            a11y.label_widget(ai_fix_button, _('Fix This Error With AI'))
            ai_fix_button.add_css_class('flat')
            ai_fix_button.set_valign(Gtk.Align.CENTER)
            ai_fix_button.set_can_focus(True)
            ai_fix_button.connect('clicked', self.on_ai_fix_row_clicked, row)
            row.add_suffix(ai_fix_button)

        gesture = Gtk.GestureClick()
        gesture.set_button(Gdk.BUTTON_SECONDARY)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect('pressed', self.on_right_click, row)
        row.add_controller(gesture)
        return row

    def on_copy_row_clicked(self, button, row):
        text = self._format_row_text(row)
        Gdk.Display.get_default().get_clipboard().set(text)
        if self.toast_overlay is not None:
            self.toast_overlay.add_toast(Adw.Toast.new(_('Copied to clipboard')))

    def on_ai_fix_row_clicked(self, button, row):
        if self.ai_fix_row_callback is not None:
            self.ai_fix_row_callback(row)

    def on_right_click(self, gesture, n_press, x, y, row):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        key, label = classify_warning_type(row.item_type, row.description)
        self._row_menu_generation += 1
        self._row_menu_row = row

        menu = Gio.Menu()
        copy_section = Gio.Menu()
        copy_section.append(_('Copy to Clipboard'), 'build-log-context.copy')
        menu.append_section(None, copy_section)
        if row.item_type in ('Warning', 'Badbox'):
            ignore_section = Gio.Menu()
            ignore_section.append(
                _('Ignore “{label}” warnings').format(label=label),
                'build-log-context.ignore')
            menu.append_section(None, ignore_section)
        self._row_menu.set_menu_model(menu)
        parent = self._row_menu.get_parent()
        if parent is not None and parent is not row:
            self._row_menu.unparent()
        if parent is not row:
            self._row_menu.set_parent(row)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        self._row_menu.set_pointing_to(rect)
        GLib.idle_add(self._row_menu.popup)

    def _clear_row_menu_target(self, generation):
        if generation == self._row_menu_generation:
            self._row_menu_row = None
        return False

    def _on_menu_copy_action(self, action, parameter):
        row = self._row_menu_row
        if row is not None:
            self.on_copy_row_clicked(None, row)
        self._row_menu.popdown()

    def _on_menu_ignore_action(self, action, parameter):
        row = self._row_menu_row
        self._row_menu.popdown()
        if row is not None and self.ignore_row_callback is not None:
            self.ignore_row_callback(row)

    @staticmethod
    def _format_row_text(row):
        parts = []
        if row.filename:
            parts.append(row.filename)
            if row.line_number >= 0:
                parts.append(str(row.line_number))
        text = ':'.join(parts)
        if row.description:
            text = (text + ': ' + row.description) if text else row.description
        return text

    def add_stage_header(self, stage):
        row = Gtk.ListBoxRow()
        row.add_css_class('build-log-stage-header')
        row.add_css_class('caption-heading')
        label = Gtk.Label(label=stage)
        label.set_xalign(0)
        row.set_child(label)
        row.set_activatable(False)
        row.set_selectable(False)
        self.append(row)

    def clear_rows(self):
        self.remove_all()
