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

'''GTK4 command palette dialog.'''

from __future__ import annotations

import builtins

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.command_palette.catalog import (
    CommandCatalog,
    CommandDescriptor,
    HELP_RESULT_LIMIT,
    HelpPageDescriptor,
    help_page_results,
    highlight_query_words,
    normalize,
    prioritize_exact_page,
    update_recent_command_ids,
)
from setzer.document.ime_preedit import ImePreeditTracker
from setzer.keyboard_shortcuts.shortcut_tooltips import get_detailed_action_accelerator
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers import clamp as clamp_tiers
from setzer.helpers.clamp import scale_clamp_on_map
from setzer.widgets.search_highlight import highlight_words


def _(message: str) -> str:
    '''Look up a runtime gettext translation with a test-safe fallback.'''

    return getattr(builtins, '_', lambda value: value)(message)


GROUP_TITLES = {
    'recent': _('Recent Commands'),
    'all': _('All Commands'),
    'available': _('Available Commands'),
    'unavailable': _('Unavailable in Current Context'),
    'help': _('Help Pages'),
}


class CommandPaletteDialog(DialogView):
    '''A reusable modal command palette backed by ``CommandCatalog``.'''

    def __init__(self, main_window, workspace):
        DialogView.__init__(self, main_window)
        self.main_window = main_window
        self.workspace = workspace
        self.catalog = CommandCatalog(workspace.actions)
        self.settings = ServiceLocator.get_settings()
        # 可激活行的选择序列：命令与手册页共用一套方向键/Enter 逻辑，
        # 所以两行列表必须等长对齐（手册页行也进 command_rows）。
        self.command_rows: list[Adw.ActionRow] = []
        # 每个分组一张独立 boxed-list 卡片，选中态跨卡片靠这两个列表协调。
        self.listboxes: list[Gtk.ListBox] = []
        self._previous_focus = None
        self._settings_handler = None

        self.set_title(_('Command Palette'))
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度 440：搜索框 +
        # 可滚动列表（约 8 行命令）+ 底部提示行。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(440))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.topbox.append(content)

        self.search_entry = Gtk.SearchEntry()
        placeholder = _('Search commands and help pages')
        self.search_entry.set_placeholder_text(placeholder)
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [placeholder])
        self.search_entry.set_hexpand(True)
        self.search_entry.connect('search-changed', self.on_search_changed)
        # 搜索框的 IMContext 挂在内部 Gtk.Text 子件上；CAPTURE 处理器早于它
        # 的输入法过滤，组字中按 Enter 选词/方向键翻页必须先问这里
        # （docs/dev/gtk-pitfalls.md §4.11）。
        self.ime_preedit = ImePreeditTracker(self.search_entry)
        # present 后焦点常驻搜索框，Gtk.SearchEntry 会消费 Esc 并发 stop-search，
        # 原生弹窗 Esc 收不到。启动器里的 Esc 语义就是关闭面板。
        self.search_entry.connect('stop-search', self.on_stop_search)
        # 搜索框进 HeaderBar（对齐 AdwShortcutsDialog 的标题栏搜索形态），
        # 去掉与搜索框重复的标题行；限宽 NARROW 居中，两侧留出关闭按钮空间。
        search_clamp = Adw.Clamp()
        search_clamp.set_maximum_size(clamp_tiers.NARROW)
        search_clamp.set_tightening_threshold(clamp_tiers.NARROW_THRESHOLD)
        search_clamp.set_hexpand(True)
        search_clamp.set_child(self.search_entry)
        scale_clamp_on_map(search_clamp)
        self.headerbar.set_title_widget(search_clamp)

        # 设置页同款：分组标题 + boxed-list 卡片，左右留白放在滚动视口内，
        # 卡片投影不被裁切，滚动条也落在视口边缘留白里而不是盖住卡片。
        self.groups_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        self.groups_box.set_valign(Gtk.Align.START)
        self.groups_box.set_margin_top(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_bottom(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_start(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_end(UIZoomManager.scale_px(12))

        # 与设置页相同的默认限宽（Adw.Clamp 默认 600/400，不手设）。
        content_clamp = Adw.Clamp()
        content_clamp.set_child(self.groups_box)
        scale_clamp_on_map(content_clamp)

        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled_window.set_vexpand(True)
        self.scrolled_window.set_child(content_clamp)
        content.append(self.scrolled_window)

        self.empty_status_page = Adw.StatusPage()
        self.empty_status_page.add_css_class('compact')
        self.empty_status_page.set_icon_name('system-search-symbolic')
        self.empty_status_page.set_title(_('No Commands Found'))
        self.empty_status_page.set_valign(Gtk.Align.CENTER)
        self.empty_status_page.set_vexpand(True)
        self.empty_status_page.set_visible(False)
        content.append(self.empty_status_page)

        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect('key-pressed', self.on_key_pressed)
        self.add_controller(key_controller)
        self.connect('closed', self.on_closed)

    def present(self):
        '''Refresh commands, observe shortcut changes, and focus search.'''

        self._previous_focus = self.main_window.get_focus()
        self._connect_settings_updates()
        self.search_entry.set_text('')
        self.refresh_results()
        Adw.Dialog.present(self, self.main_window)
        self.search_entry.grab_focus()

    def close(self):
        Adw.Dialog.close(self)

    def on_closed(self, dialog):
        self._disconnect_settings_updates()
        self.ime_preedit.on_focus_out()
        if self._previous_focus is not None:
            self._previous_focus.grab_focus()
        self._previous_focus = None

    def _connect_settings_updates(self):
        if self._settings_handler is None:
            self._settings_handler = self.settings.connect('settings_changed', self._on_settings_changed)

    def _disconnect_settings_updates(self):
        if self._settings_handler is not None:
            self.settings.disconnect(self._settings_handler)
            self._settings_handler = None

    def _on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section == 'keyboard_shortcuts':
            self.refresh_results()

    def on_search_changed(self, entry):
        self.refresh_results()

    def on_stop_search(self, entry):
        self.close()

    def on_key_pressed(self, controller, keyval, keycode, state):
        # 组字期间按键属于输入法（Enter 选词、↑/↓ 翻页）：CAPTURE 早于
        # 搜索框的 IM 过滤，不先让路会把拼音回车直接当成激活选中命令。
        if self.ime_preedit.is_composing:
            return False
        # 焦点常驻搜索框（GNOME 面板惯例）：方向键只改选中，Home/End 放行给
        # entry 做文本光标导航；Enter 统一在 CAPTURE 阶段激活选中行，与焦点无关。
        if keyval == Gdk.KEY_Down:
            self.select_relative(1)
            return True
        if keyval == Gdk.KEY_Up:
            self.select_relative(-1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return self.activate_selected()
        return False

    def on_row_activated(self, listbox, row):
        if getattr(row, 'help_page', None) is not None:
            self.open_help_page(row.help_page)
            return
        command = getattr(row, 'command', None)
        if command is not None:
            self.execute(command)

    def clear_rows(self):
        child = self.groups_box.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.groups_box.remove(child)
            child = next_child
        self.listboxes = []
        self.command_rows = []

    def get_recent_command_ids(self):
        recent = self.settings.get_value('app_command_palette', 'recent_commands')
        return recent if isinstance(recent, list) else []

    def record_recent_command(self, command: CommandDescriptor):
        recent = update_recent_command_ids(command.identifier, self.get_recent_command_ids())
        self.settings.set_value('app_command_palette', 'recent_commands', recent)

    def refresh_results(self):
        query = self.search_entry.get_text()
        groups = self.catalog.search_groups(query, self.get_recent_command_ids())
        self.clear_rows()
        for group in groups:
            listbox = self.create_group_box(group.identifier)
            for command in group.commands:
                row = self.create_row(command, group.available, query)
                self.append_row(listbox, row)
                if group.available:
                    self.command_rows.append(row)
        # 手册结果排在命令之后：命令是可执行动作，用户打一个词多半是想执行；
        # 手册页是"顺带查一下"的补充。空查询不显示（2080 页里没有"全部"可言）。
        help_pages = self.search_help_pages(query)
        if help_pages:
            listbox = self.create_group_box('help')
            for page in help_pages:
                row = self.create_help_row(page, query)
                self.append_row(listbox, row)
                self.command_rows.append(row)
        has_results = bool(groups) or bool(help_pages)
        self.scrolled_window.set_visible(has_results)
        self.empty_status_page.set_visible(not has_results)
        if self.command_rows:
            self.select_row(self.command_rows[0])
            # 结果集重建后选中回到第一行，视口也要跟着回顶部，否则改查询时
            # 会停在上一轮滚到的位置，选中的首行落在视野外。这里不靠
            # scroll_row_into_view：新行还没布局，compute_bounds 拿不到坐标。
            self.scrolled_window.get_vadjustment().set_value(0)

    def append_row(self, listbox: Gtk.ListBox, row):
        listbox.append(row)
        row.listbox = listbox

    def search_help_pages(self, query: str) -> list[HelpPageDescriptor]:
        '''查询手册索引，把命中的页面包装成面板结果。

        索引与模糊匹配逻辑归 HelpPanel（帮助窗口的搜索页用的是同一份，
        见 HelpPanel.search_pages）：面板这里只负责"要不要显示"和限量。
        模型层自己保证索引缺失时返回空列表，因此从不搜帮助的会话里这里
        只是一次空查询，不会碰磁盘。
        '''
        if not normalize(query):
            return []
        help_panel = getattr(self.workspace, 'help_panel', None)
        if help_panel is None:
            return []
        pages = help_page_results(
            help_panel.search_pages(query, limit=HELP_RESULT_LIMIT),
            limit=HELP_RESULT_LIMIT)
        # 同名的页排到最前（去重、仍按 HELP_RESULT_LIMIT 截断）。
        return prioritize_exact_page(
            pages, help_panel.find_page(query), HELP_RESULT_LIMIT)

    def create_group_box(self, identifier: str) -> Gtk.ListBox:
        '''建一个「分组标题 + boxed-list 卡片」区块，返回卡片内的 ListBox。'''
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        label = Gtk.Label(label=_(GROUP_TITLES[identifier]))
        label.add_css_class('heading')
        label.set_halign(Gtk.Align.START)
        group.append(label)

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        listbox.add_css_class('boxed-list')
        # 仅作高对比度兜底的样式钩子；卡片外观交给 libadwaita boxed-list。
        listbox.add_css_class('command-palette-list')
        listbox.connect('row-activated', self.on_row_activated)
        listbox.connect('row-selected', self.on_row_selected)
        group.append(listbox)

        self.groups_box.append(group)
        self.listboxes.append(listbox)
        return listbox

    def on_row_selected(self, listbox, row):
        # 每张卡片各有一个 ListBox，选中跨卡片时清掉其它卡片的选中态。
        if row is None:
            return
        for other in self.listboxes:
            if other is not listbox:
                other.unselect_all()

    def select_row(self, row):
        listbox = getattr(row, 'listbox', None)
        if listbox is not None:
            listbox.select_row(row)

    def get_selected_row(self):
        for listbox in self.listboxes:
            row = listbox.get_selected_row()
            if row is not None:
                return row
        return None

    def create_row(self, command: CommandDescriptor, available: bool, query: str = ''):
        row = Adw.ActionRow()
        row.command = command if available else None
        row.set_activatable(available)
        row.set_selectable(available)
        # 命中加粗与构建日志、帮助面板同款（highlight_words 内部已转义
        # & < >）。只经关键词/动作名命中的命令标题里未必含查询词，此时不
        # 插入 <b>，仅显示原文（与 HelpPanel.set_search_query 一致）。
        words = highlight_query_words(query)
        row.set_use_markup(True)
        # 分类放副标题（与 Open Documents 的标题/路径两行结构一致），
        # 不可用命令在分类后追加原因说明。
        subtitle = _(command.category)
        if not available:
            row.set_sensitive(False)
            row.add_css_class('command-palette-unavailable')
            subtitle += ' · ' + _('Unavailable in the current document or view')
        row.set_title(highlight_words(_(command.title), words))
        row.set_subtitle(highlight_words(subtitle, words))

        # 先按 settings 键查（含显式 shortcut_key），未命中的再回落到固定加速器表
        # （Ctrl+L 这类不来自 settings 的键）。快捷键在行尾用 Adw.ShortcutLabel
        # 渲染成键帽，与 libadwaita 快捷键窗口同款。
        accelerator = get_detailed_action_accelerator(
            'win.' + command.action_name, command.settings_shortcut_key)
        if accelerator:
            shortcut_label = Adw.ShortcutLabel(accelerator=accelerator)
            shortcut_label.set_valign(Gtk.Align.CENTER)
            row.add_suffix(shortcut_label)

        return row

    def create_help_row(self, page: HelpPageDescriptor, query: str = ''):
        '''一条手册结果：标题即页面标题，副标题是所在章节。'''
        row = Adw.ActionRow()
        row.help_page = page
        row.command = None
        row.set_activatable(True)
        row.set_selectable(True)
        # 手册索引的标题/章节是文档原文（英文），不做翻译：它们是书名页
        # 的标题，硬翻会与页面正文对不上。索引字符串自带 HTML 实体
        # （如 `&amp;`、`\&lt;`），与帮助面板搜索页一样先 unescape_html
        # 再由 highlight_words 转义成 Pango markup 并加粗命中词，避免
        # 二次转义显示出字面 `&amp;`（gtk-pitfalls §4.8）。
        words = highlight_query_words(query)
        row.set_use_markup(True)
        row.set_title(highlight_words(page.title, words, unescape_html=True))
        row.set_subtitle(highlight_words(page.section, words, unescape_html=True))
        return row

    def select_relative(self, offset: int):
        if not self.command_rows:
            return
        selected = self.get_selected_row()
        try:
            current = self.command_rows.index(selected)
        except ValueError:
            current = 0
        self.select_index(max(0, min(current + offset, len(self.command_rows) - 1)))

    def select_index(self, index: int):
        if not 0 <= index < len(self.command_rows):
            return
        row = self.command_rows[index]
        # 只改选中不抢焦点：焦点留在搜索框，之后继续打字仍进查询框。
        self.select_row(row)
        self.scroll_row_into_view(row)

    def scroll_row_into_view(self, row):
        '''把选中行滚进可视区。

        焦点常驻搜索框，方向键由面板自己消费，列表拿不到焦点，所以
        Gtk.ListBox 不会替我们把选中行带进视野；跨分组下移时选中项会
        跑出视口。这里手动调整 vadjustment。

        坐标系：``compute_bounds(viewport)`` 返回的坐标含滚动偏移，而且
        同一帧内 ``set_value()`` 之后仍返回旧几何（实测），按住方向键
        时增量修正会越滚越偏。改用视口内容层（clamp）为参照，它的
        y 就是与滚动无关的内容坐标，可直接和 adjustment 的
        value/page_size 比较并设成绝对值。
        '''
        viewport = self.scrolled_window.get_child()
        adjustment = self.scrolled_window.get_vadjustment()
        content = viewport.get_child() if viewport is not None else None
        if content is None or adjustment is None:
            return
        page_size = adjustment.get_page_size()
        if page_size <= 0:
            return
        # 首帧（present 之前 refresh_results）还没布局，拿不到坐标就跳过；
        # 那时选中的是第一行，本来就在视口顶部。
        ok, rect = row.compute_bounds(content)
        if not ok:
            return
        top = rect.get_y()
        bottom = top + rect.get_height()
        value = adjustment.get_value()
        if top < value:
            adjustment.set_value(top)
        elif bottom > value + page_size:
            adjustment.set_value(bottom - page_size)

    def activate_selected(self) -> bool:
        row = self.get_selected_row()
        if row is None:
            return False
        page = getattr(row, 'help_page', None)
        if page is not None:
            self.open_help_page(page)
            return True
        command = getattr(row, 'command', None)
        if command is None:
            return False
        self.execute(command)
        return True

    def open_help_page(self, page: HelpPageDescriptor):
        '''打开帮助窗口并定位到选中的手册页。'''
        self.close()
        # 与 execute 同理：先关本面板，下一帧再开窗口，避免两个呈现流程
        # 在同一帧里抢主窗口的输入/焦点。
        GLib.idle_add(self._open_help_page, page)

    def _open_help_page(self, page: HelpPageDescriptor) -> bool:
        self.workspace.open_help_window(page.uri_ending)
        return GLib.SOURCE_REMOVE

    def execute(self, command: CommandDescriptor):
        # Re-check enablement at execution time: the active document or preview
        # may have changed while the dialog was open.
        if not self.catalog.is_available(command):
            self.refresh_results()
            return
        self.record_recent_command(command)
        self.close()
        # 必须先关面板、下一帧再激活命令：palette 与目标弹窗（如 Preamble
        # Assistant）都是模态 Adw.Dialog。若先激活——action 处理器同步
        # present 目标弹窗、叠在面板上方——再 close 关闭的是位于下层的
        # dialog，libadwaita 的 modal/input-grab 状态会被弄坏：面板残留
        # 屏幕，整个窗口对鼠标和键盘全部无响应。GLib.idle 等本帧关闭
        # 流程走完后再触发 action。
        GLib.idle_add(self._activate_command, command)

    def _activate_command(self, command: CommandDescriptor) -> bool:
        self.catalog.execute(command)
        return GLib.SOURCE_REMOVE
