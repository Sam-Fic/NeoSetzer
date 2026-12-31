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

'''Integrated, source-preserving BibTeX entry manager for Setzer.'''

from __future__ import annotations

import builtins
import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.latex_db import LaTeXDB
from setzer.helpers import a11y, animation_prefs
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers.text_input_card import style_text_input
from setzer.helpers import clamp as clamp_tiers
from setzer.helpers.clamp import (
    create_scaled_preferences_page,
    scale_clamp_on_map,
)
from setzer.helpers.ellipsize import ellipsize_middle
from setzer.widgets.search_highlight import escape_markup, highlight
from setzer.document.bibtex.entry_store import (
    BibTeXEntry,
    BibTeXEntryError,
    BibTeXEntryStore,
)
from setzer.document.bibtex.file_session import (
    BibTeXExternalChangeError,
    BibTeXFileSession,
)
from setzer.document.bibtex.text_utils import (
    latex_to_unicode,
    protect_cases,
    unicode_to_latex,
)


def _(message: str) -> str:
    '''Look up a runtime gettext translation with a test-safe fallback.'''
    return getattr(builtins, '_', lambda value: value)(message)


FIELD_LABELS = {
    'author': _('Author'),
    'title': _('Title'),
    'year': _('Year'),
    'journal': _('Journal'),
    'booktitle': _('Book Title'),
    'publisher': _('Publisher'),
    'volume': _('Volume'),
    'number': _('Number'),
    'pages': _('Pages'),
    'doi': _('DOI'),
    'url': _('URL'),
    'editor': _('Editor'),
    'edition': _('Edition'),
    'address': _('Address'),
    'month': _('Month'),
    'note': _('Note'),
    'series': _('Series'),
    'institution': _('Institution'),
    'school': _('School'),
    'howpublished': _('How Published'),
    'keywords': _('Keywords'),
}



class BibliographyManagerDialog(DialogView):
    '''Browse, safely edit, and cite entries from project bibliography files.'''

    PAGE_LIBRARY = 'library'
    PAGE_ENTRY = 'entry'
    PAGE_CITE = 'cite'
    PAGE_FORM = 'form'

    def __init__(self, main_window, workspace):
        DialogView.__init__(self, main_window)
        self.main_window = main_window
        self.workspace = workspace
        self.document = None
        self.sources = []
        self.selected_source = None
        self.file_session = None
        self.store = None
        self.loaded_text = ''
        self.page = self.PAGE_LIBRARY
        self._composer_return_page = self.PAGE_LIBRARY
        self._form_return_page = self.PAGE_LIBRARY
        self.detail_key = None
        self.editing_key = None
        self.entry_rows = []
        self.sort_options = (
            ('key', _('Sort by Citation Key')),
            ('title', _('Sort by Title')),
            ('author', _('Sort by Author')),
            ('year', _('Sort by Year')),
        )
        self.sort_by = 'key'
        # cited_keys 是引用选择的唯一真源：列表勾选、确认页、预览和插入
        # 都以它为准；不再依赖 ListBox 的焦点/选中模型。
        self.cited_keys = set()
        self._form_snapshot = None
        self._pending_form_action = None
        self._pending_close_message = None
        self._syncing_source = False
        self._syncing_search = False

        self.set_title(_('Manage Bibliography'))
        # 固定设计尺寸（docs/ui-guidelines.md §6.5）：宽度 M 档 600；高度
        # 640 给搜索/列表/底部操作条与编辑表单留出稳定空间。显式关闭
        # follows-content-size，不让页面内容或状态切换把弹窗缩回自然尺寸。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(640))
        self.set_follows_content_size(False)
        self._build_view()
        # 脏表单统一经 close() → close-attempt 确认，Esc 与关闭入口不丢草稿。
        self.set_can_close(True)
        self.connect('close-attempt', self._on_close_attempt)
        self.connect('closed', self._on_closed)

    # --- 页面骨架 -------------------------------------------------------------

    @staticmethod
    def _icon_button(icon_name, tooltip):
        button = Gtk.Button()
        button.set_icon_name(icon_name)
        button.set_tooltip_text(tooltip)
        button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        return button

    def _new_page(self, title, name, show_window_close=False):
        page = Adw.ToolbarView()
        header = Adw.HeaderBar()
        # 左端不放系统标题按钮（避免与页面 Back 按钮重复）。只有根页面
        # （文献列表）保留原生右上角窗口关闭按钮；二级页（条目详情、引用
        # 组合、新建/编辑表单）用左上角 Back 返回上级，各有 Esc 关闭路径，
        # 不再重复显示窗口叉号。
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(show_window_close)
        # 返回按钮由本弹窗自己维护（需要经过草稿守卫与页面状态清理），
        # 关闭 NavigationView 内建返回按钮避免出现两个返回箭头。
        header.set_show_back_button(False)
        title_widget = Adw.WindowTitle(title=title)
        header.set_title_widget(title_widget)
        page.add_top_bar(header)
        nav_page = Adw.NavigationPage()
        nav_page.set_title(title)
        nav_page.set_tag(name)
        nav_page.set_child(page)
        self.navigation_pages[name] = nav_page
        # 全部页面持久加入；首张（Library）自动成为根页，其余按需 push_by_tag。
        self.navigation_view.add(nav_page)
        return page, header, title_widget

    def _build_source_button(self):
        '''标题栏里的文献来源切换器：单行标题 + 当前来源 + 下拉箭头。'''
        self.source_select_action = Gio.SimpleAction.new_stateful(
            'select-source', GLib.VariantType.new('i'), GLib.Variant('i', 0))
        self.source_select_action.connect('activate', self._on_source_selected)
        self.source_actions = Gio.SimpleActionGroup()
        self.source_actions.add_action(self.source_select_action)

        self.source_menu = Gio.Menu()
        self.source_button = Gtk.MenuButton()
        self.source_button.add_css_class('flat')
        # 作为标题栏 Stack 子项时只占内容宽度并居中，不把整段标题区都
        # 变成可点击来源按钮。
        self.source_button.set_halign(Gtk.Align.CENTER)
        self.source_button.set_valign(Gtk.Align.CENTER)
        self.source_button.set_menu_model(self.source_menu)
        self.source_button.insert_action_group('sources', self.source_actions)
        # 不用 insensitive 表示「无可切换项」：那会把标题一起变灰。
        # 无切换项时仅关闭指针与焦点，外观保持正常。
        self.source_button.set_can_target(False)
        self.source_button.set_can_focus(False)
        self.source_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Bibliography')])

        # 单行标题：不把文件名另起一行，标题栏保持官方单行高度（约 47px）。
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                            spacing=UIZoomManager.scale_px(6))
        title_box.set_valign(Gtk.Align.CENTER)
        self.source_title_label = Gtk.Label(label=_('Manage Bibliography'))
        self.source_title_label.add_css_class('title')
        self.source_title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.source_name_label = Gtk.Label()
        self.source_name_label.add_css_class('dimmed')
        self.source_name_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.source_name_label.set_max_width_chars(22)
        self.source_name_label.set_visible(False)
        self.source_arrow = Gtk.Image.new_from_icon_name('pan-down-symbolic')
        self.source_arrow.set_valign(Gtk.Align.CENTER)
        self.source_arrow.set_visible(False)
        title_box.append(self.source_title_label)
        title_box.append(self.source_name_label)
        title_box.append(self.source_arrow)
        self.source_button.set_child(title_box)
        return self.source_button

    @staticmethod
    def _end_box(*widgets):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                      spacing=UIZoomManager.scale_px(6))
        box.set_valign(Gtk.Align.CENTER)
        for widget in widgets:
            box.append(widget)
        return box

    def _build_view(self):
        # 与设置页（Adw.PreferencesDialog 内部 NavigationView）一致：
        # 上下级页面用原生 push/pop 导航动画（新页从右侧滑入、返回时原路
        # 滑出并带层级阴影），不再用一个平面 Stack 按索引左右滑动。
        self.navigation_view = Adw.NavigationView()
        self.navigation_view.set_vexpand(True)
        self.navigation_view.set_hexpand(True)
        self.navigation_view.set_animate_transitions(True)
        # Esc 仍由弹窗原生流程关闭（表单草稿走 close-attempt 守卫），
        # 不让 NavigationView 把 Esc 抢去只弹回上一页。
        self.navigation_view.set_pop_on_escape(False)
        self.navigation_pages = {}
        # 页面栈镜像：NavigationView 没有公开查询栈内标签顺序的便捷接口，
        # 用它判断目标页是「入栈」还是「弹回到已有上级」。
        self._nav_stack = [self.PAGE_LIBRARY]
        # 替代 DialogView 的单标题栏外壳：导航页各自携带 HeaderBar。
        self.set_child(self.navigation_view)
        self._build_library_page()
        self._build_entry_page()
        self._build_composer_page()
        self._build_form_page()

    def _build_file_menu(self):
        actions = Gio.SimpleActionGroup()
        self.open_file_action = Gio.SimpleAction.new('open-file', None)
        self.open_file_action.connect('activate', lambda *_a: self._on_open_file(None))
        self.format_action = Gio.SimpleAction.new('format-bibliography', None)
        self.format_action.connect('activate', lambda *_a: self._on_format_bibliography(None))
        self.strings_action = Gio.SimpleAction.new('strings', None)
        self.strings_action.connect('activate', lambda *_a: self._on_open_strings_dialog(None))
        for action in (self.open_file_action, self.format_action, self.strings_action):
            actions.add_action(action)

        menu = Gio.Menu()
        open_section = Gio.Menu()
        open_section.append(_('Open BibTeX File…'), 'bib-file.open-file')
        menu.append_section(None, open_section)
        tools_section = Gio.Menu()
        tools_section.append(_('Format Bibliography'), 'bib-file.format-bibliography')
        tools_section.append(_('Strings'), 'bib-file.strings')
        menu.append_section(None, tools_section)

        button = Gtk.MenuButton()
        button.set_icon_name('view-more-symbolic')
        button.set_tooltip_text(_('Bibliography Actions'))
        button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Bibliography Actions')])
        button.set_menu_model(menu)
        button.insert_action_group('bib-file', actions)
        return button

    def _build_sort_button(self):
        self.sort_action = Gio.SimpleAction.new_stateful(
            'sort', GLib.VariantType.new('s'), GLib.Variant.new_string(self.sort_by))
        self.sort_action.connect('change-state', self._on_sort_change_state)
        actions = Gio.SimpleActionGroup()
        actions.add_action(self.sort_action)
        menu = Gio.Menu()
        for key, label in self.sort_options:
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value(
                'entries.sort', GLib.Variant.new_string(key))
            menu.append_item(item)
        self.sort_button = Gtk.MenuButton()
        self.sort_button.set_icon_name('view-sort-ascending-symbolic')
        self.sort_button.set_menu_model(menu)
        self.sort_button.insert_action_group('entries', actions)
        self._sync_sort_button()
        return self.sort_button

    def _sync_sort_button(self):
        label = dict(self.sort_options)[self.sort_by]
        self.sort_button.set_tooltip_text(label)
        self.sort_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [label])

    def _build_library_page(self):
        page, header, _title = self._new_page(
            _('Manage Bibliography'), self.PAGE_LIBRARY, show_window_close=True)
        self.library_header = header

        # 加号固定在标题栏最左；搜索切换按钮紧随其后（libadwaita
        # PreferencesDialog 同一模式：标题栏内 34px 搜索框，上下各 6px）。
        # 三点文件菜单留在右半边，原生关闭叉号在其右。
        self.add_button = self._icon_button('list-add-symbolic', _('Add Entry'))
        self.add_button.connect('clicked', self._on_add_entry)
        header.pack_start(self.add_button)
        self.search_button = Gtk.ToggleButton()
        self.search_button.set_icon_name('edit-find-symbolic')
        self.search_button.set_tooltip_text(_('Search'))
        self.search_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Search')])
        self.search_button.connect('toggled', self._on_search_toggled)
        header.pack_start(self.search_button)
        header.pack_end(self._build_file_menu())

        self.search_entry = Gtk.SearchEntry()
        placeholder = _('Search citation key, title, author, or year')
        self.search_entry.set_placeholder_text(placeholder)
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [placeholder])
        self.search_entry.set_hexpand(True)
        self.search_entry.connect('search-changed', self._on_search_changed)
        # 标题栏搜索模式下 Esc（stop-search）退出搜索并还原来源标题，
        # 与弹窗其它位置的 Esc 关闭互不冲突。
        self.search_entry.connect('stop-search', self._on_search_stop)
        # 组件推荐宽度：libadwaita 标题栏搜索框同款 400/300 限宽（NARROW 档），
        # 居中而不是随 600 弹窗拉满；缩放由 Clamp 同比换算。
        self.search_clamp = Adw.Clamp()
        self.search_clamp.set_maximum_size(clamp_tiers.NARROW)
        self.search_clamp.set_tightening_threshold(
            clamp_tiers.NARROW_THRESHOLD)
        self.search_clamp.set_hexpand(True)
        self.search_clamp.set_child(self.search_entry)
        scale_clamp_on_map(self.search_clamp)

        # 标题栏标题区在「来源切换按钮 ↔ 搜索框」之间切换，搜索框不再
        # 单独占内容行：标题栏高度固定 46px，内部控件上下各留 6px。
        self.library_title_stack = Gtk.Stack()
        animation_prefs.set_transition(
            self.library_title_stack, Gtk.StackTransitionType.CROSSFADE)
        self.library_title_stack.set_hhomogeneous(False)
        self.library_title_stack.set_vhomogeneous(True)
        self.library_title_stack.set_hexpand(True)
        self.library_title_stack.add_named(
            self._build_source_button(), 'title')
        self.library_title_stack.add_named(self.search_clamp, 'search')
        self.library_title_stack.set_visible_child_name('title')
        header.set_title_widget(self.library_title_stack)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.set_hexpand(True)
        body.set_vexpand(True)

        self.banner = Adw.Banner()
        self.banner.set_revealed(False)
        self.banner.set_use_markup(False)
        self.banner.set_button_label(_('Reload'))
        self.banner.connect('button-clicked', self._on_banner_reload)
        body.append(self.banner)

        self.library_stack = Gtk.Stack()
        animation_prefs.set_transition(
            self.library_stack, Gtk.StackTransitionType.NONE)
        self.library_stack.set_vhomogeneous(False)
        self.library_stack.set_hhomogeneous(False)
        self.library_stack.set_vexpand(True)
        self.library_stack.set_hexpand(True)

        self.library_scroller = Gtk.ScrolledWindow()
        self.library_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.library_scroller.set_overflow(Gtk.Overflow.VISIBLE)
        self.library_scroller.set_vexpand(True)
        self.library_scroller.set_hexpand(True)

        self.library_content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=UIZoomManager.scale_px(12))
        self.library_content.set_valign(Gtk.Align.START)
        # 搜索框已回到标题栏内；内容区恢复统一的对话框 md 外边距 12。
        self.library_content.set_margin_top(UIZoomManager.scale_px(12))
        self.library_content.set_margin_bottom(UIZoomManager.scale_px(12))
        self.library_content.set_margin_start(UIZoomManager.scale_px(12))
        self.library_content.set_margin_end(UIZoomManager.scale_px(12))
        self.entries_group = Adw.PreferencesGroup()
        self.entries_group.set_title(_('Entries'))
        self.entries_group.set_header_suffix(self._build_sort_button())
        self.library_content.append(self.entries_group)
        library_clamp = Adw.Clamp()
        library_clamp.set_child(self.library_content)
        self.library_scroller.set_child(library_clamp)
        self.library_stack.add_named(self.library_scroller, 'list')

        self.library_status_page = Adw.StatusPage()
        self.library_status_page.set_vexpand(True)
        self.library_status_page.set_hexpand(True)
        self.library_stack.add_named(self.library_status_page, 'status')
        body.append(self.library_stack)

        page.set_content(body)

        self.library_footer = Gtk.ActionBar()
        self.selection_label = Gtk.Label()
        self.selection_label.set_halign(Gtk.Align.START)
        self.selection_label.add_css_class('dimmed')
        self.selection_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.selection_label.set_hexpand(True)
        self.library_footer.pack_start(self.selection_label)

        self.insert_clear_button = Gtk.Button(label=_('Clear'))
        self.insert_clear_button.add_css_class('flat')
        self.insert_clear_button.connect('clicked', self._on_insert_clear)
        self.open_composer_button = Gtk.Button(label=_('Insert Citation…'))
        self.open_composer_button.add_css_class('suggested-action')
        self.open_composer_button.set_tooltip_text(
            _('Choose citation options and insert at the cursor'))
        self.open_composer_button.connect('clicked', self._on_open_composer)
        self.library_footer.pack_end(
            self._end_box(self.insert_clear_button, self.open_composer_button))
        self.library_footer.set_visible(False)
        page.add_bottom_bar(self.library_footer)

    def _build_text_card(self, title, label):
        group = Adw.PreferencesGroup()
        group.set_title(title)
        row = Adw.PreferencesRow()
        row.set_activatable(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_margin_top(UIZoomManager.scale_px(6))
        box.set_margin_bottom(UIZoomManager.scale_px(6))
        box.set_margin_start(UIZoomManager.scale_px(12))
        box.set_margin_end(UIZoomManager.scale_px(12))
        label.set_halign(Gtk.Align.START)
        label.set_hexpand(True)
        label.set_xalign(0)
        label.set_wrap(True)
        # 不能用 WORD_CHAR：GTK 该模式报告的最小宽度等于整段自然宽度，
        # 长 BibTeX 行会把固定 600 的弹窗撑开（同 diff_change_dialog）。
        label.set_wrap_mode(Gtk.WrapMode.CHAR)
        label.set_selectable(True)
        label.add_css_class('monospace')
        box.append(label)
        row.set_child(box)
        group.add(row)
        return group

    def _build_entry_page(self):
        page, header, _title = self._new_page(_('Entry'), self.PAGE_ENTRY)
        self.entry_header = header

        back_button = self._icon_button(
            'go-previous-symbolic', _('Back to Bibliography'))
        back_button.connect('clicked', lambda *_a: self._show_page(self.PAGE_LIBRARY))
        header.pack_start(back_button)

        edit_button = self._icon_button('document-edit-symbolic', _('Edit Entry'))
        edit_button.connect('clicked', self._on_edit_entry)
        delete_actions = Gio.SimpleActionGroup()
        self.entry_delete_action = Gio.SimpleAction.new('delete-entry', None)
        self.entry_delete_action.connect(
            'activate', lambda *_a: self._on_delete_entry(None))
        delete_actions.add_action(self.entry_delete_action)
        delete_menu = Gio.Menu()
        delete_menu.append(_('Delete Entry'), 'entry.delete-entry')
        delete_button = Gtk.MenuButton()
        delete_button.set_icon_name('view-more-symbolic')
        delete_button.set_tooltip_text(_('Entry Actions'))
        delete_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Entry Actions')])
        delete_button.set_menu_model(delete_menu)
        delete_button.insert_action_group('entry', delete_actions)
        self.entry_insert_button = Gtk.Button(label=_('Insert Citation…'))
        self.entry_insert_button.add_css_class('suggested-action')
        self.entry_insert_button.connect('clicked', self._on_entry_insert_clicked)
        header.pack_end(self._end_box(
            edit_button, delete_button, self.entry_insert_button))

        self.entry_scroller = Gtk.ScrolledWindow()
        self.entry_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.entry_scroller.set_overflow(Gtk.Overflow.VISIBLE)
        self.entry_scroller.set_vexpand(True)
        self.entry_scroller.set_hexpand(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                          spacing=UIZoomManager.scale_px(12))
        content.set_valign(Gtk.Align.START)
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        self.entry_title_label = Gtk.Label()
        self.entry_title_label.add_css_class('title-2')
        self.entry_title_label.set_halign(Gtk.Align.START)
        self.entry_title_label.set_xalign(0)
        self.entry_title_label.set_wrap(True)
        self.entry_title_label.set_wrap_mode(Gtk.WrapMode.WORD)
        content.append(self.entry_title_label)

        self.entry_meta_label = Gtk.Label()
        self.entry_meta_label.add_css_class('dimmed')
        self.entry_meta_label.set_halign(Gtk.Align.START)
        self.entry_meta_label.set_xalign(0)
        self.entry_meta_label.set_wrap(True)
        self.entry_meta_label.set_wrap_mode(Gtk.WrapMode.WORD)
        content.append(self.entry_meta_label)

        details_group = Adw.PreferencesGroup()
        details_group.set_title(_('Details'))
        self.entry_type_row = Adw.ActionRow()
        self.entry_type_row.set_title(_('Type'))
        self.entry_type_row.set_activatable(False)
        self.entry_type_row.set_subtitle_selectable(True)
        details_group.add(self.entry_type_row)
        self.entry_key_row = Adw.ActionRow()
        self.entry_key_row.set_title(_('Citation Key'))
        self.entry_key_row.set_activatable(False)
        self.entry_key_row.set_subtitle_selectable(True)
        details_group.add(self.entry_key_row)
        content.append(details_group)

        self.entry_source_label = Gtk.Label()
        content.append(self._build_text_card(
            _('BibTeX Source'), self.entry_source_label))

        clamp = Adw.Clamp()
        clamp.set_child(content)
        self.entry_scroller.set_child(clamp)
        self.entry_banner = Adw.Banner()
        self.entry_banner.set_revealed(False)
        self.entry_banner.set_use_markup(False)
        entry_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        entry_body.set_hexpand(True)
        entry_body.set_vexpand(True)
        entry_body.append(self.entry_banner)
        entry_body.append(self.entry_scroller)
        page.set_content(entry_body)

    def _build_composer_page(self):
        page, header, self.composer_title = self._new_page(
            _('Insert Citations'), self.PAGE_CITE)
        self.composer_header = header

        back_button = self._icon_button(
            'go-previous-symbolic', _('Go Back'))
        back_button.connect('clicked', self._on_composer_back)
        header.pack_start(back_button)

        self.insert_button_multi = Gtk.Button(label=_('Insert'))
        self.insert_button_multi.add_css_class('suggested-action')
        self.insert_button_multi.connect('clicked', self._on_insert_citation_multi)
        header.pack_end(self.insert_button_multi)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.set_hexpand(True)
        body.set_vexpand(True)
        self.composer_banner = Adw.Banner()
        self.composer_banner.set_revealed(False)
        self.composer_banner.set_use_markup(False)
        body.append(self.composer_banner)

        self.composer_stack = Gtk.Stack()
        animation_prefs.set_transition(
            self.composer_stack, Gtk.StackTransitionType.NONE)
        self.composer_stack.set_vhomogeneous(False)
        self.composer_stack.set_hhomogeneous(False)
        self.composer_stack.set_vexpand(True)
        self.composer_stack.set_hexpand(True)
        body.append(self.composer_stack)

        self.composer_scroller = Gtk.ScrolledWindow()
        self.composer_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.composer_scroller.set_overflow(Gtk.Overflow.VISIBLE)
        self.composer_scroller.set_vexpand(True)
        self.composer_scroller.set_hexpand(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                          spacing=UIZoomManager.scale_px(12))
        content.set_valign(Gtk.Align.START)
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        self.selected_group = Adw.PreferencesGroup()
        self.selected_group.set_title(_('Selected Entries'))
        self.selected_group.set_visible(False)
        content.append(self.selected_group)
        self.selected_rows = []

        citation_group = Adw.PreferencesGroup()
        citation_group.set_title(_('Citation'))
        citation_group.set_description(
            _('The locator is placed in brackets after the command, for example p. 12 or ch. 3.'))
        commands = list(LaTeXDB.dynamic_commands.get('citations') or ['\\cite'])
        self.insert_command_options = commands
        self.insert_command_model = Gtk.StringList.new(commands)
        default_index = commands.index('\\cite') if '\\cite' in commands else 0
        self.insert_command_selected = commands[default_index]
        self.command_row = Adw.ComboRow()
        self.command_row.set_title(_('Command'))
        self.command_row.set_model(self.insert_command_model)
        self.command_row.set_selected(default_index)
        self.command_row.connect(
            'notify::selected', self._on_insert_command_changed)
        citation_group.add(self.command_row)

        locator_tooltip = _('Optional argument, such as p. 12 or ch. 3')
        self.insert_locator_entry = Adw.EntryRow()
        self.insert_locator_entry.set_title(_('Locator (optional)'))
        self.insert_locator_entry.set_tooltip_text(locator_tooltip)
        self.insert_locator_entry.connect(
            'notify::text', self._on_insert_locator_changed)
        citation_group.add(self.insert_locator_entry)
        content.append(citation_group)

        self.insert_preview = Gtk.Label()
        content.append(self._build_text_card(_('Preview'), self.insert_preview))

        clamp = Adw.Clamp()
        clamp.set_child(content)
        self.composer_scroller.set_child(clamp)
        self.composer_stack.add_named(self.composer_scroller, 'form')

        self.composer_empty_page = Adw.StatusPage()
        self.composer_empty_page.set_icon_name('insert-text-symbolic')
        self.composer_empty_page.set_title(_('No Citations Selected'))
        self.composer_empty_page.set_description(
            _('Go back and select bibliography entries to cite.'))
        self.composer_empty_page.set_vexpand(True)
        self.composer_empty_page.set_hexpand(True)
        empty_button = Gtk.Button(label=_('Back to Bibliography'))
        empty_button.set_halign(Gtk.Align.CENTER)
        empty_button.connect('clicked', lambda *_a: self._show_page(self.PAGE_LIBRARY))
        self.composer_empty_page.set_child(empty_button)
        self.composer_stack.add_named(self.composer_empty_page, 'empty')

        page.set_content(body)

    def _build_form_page(self):
        page, header, self.form_title = self._new_page(
            _('New Entry'), self.PAGE_FORM)
        self.form_header = header

        # 同窗口返回上级页面用 Back 箭头（与 Entry / Composer 一致）；
        # Cancel 只用于点击即关闭整个独立弹窗的场景。离开未保存表单的
        # 脏草稿确认逻辑仍由 _on_cancel_edit / 关闭守卫统一处理。
        back_button = self._icon_button('go-previous-symbolic', _('Go Back'))
        back_button.connect('clicked', self._on_cancel_edit)
        header.pack_start(back_button)

        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.add_css_class('suggested-action')
        self.save_button.connect('clicked', self._on_save_entry)
        header.pack_end(self.save_button)

        self.form_scroller = Gtk.ScrolledWindow()
        self.form_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.form_scroller.set_overflow(Gtk.Overflow.VISIBLE)
        self.form_scroller.set_vexpand(True)
        self.form_scroller.set_hexpand(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                          spacing=UIZoomManager.scale_px(12))
        content.set_valign(Gtk.Align.START)
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        group = Adw.PreferencesGroup()
        group.set_title(_('Entry Details'))
        content.append(group)

        self.type_entry = Adw.EntryRow()
        self.type_entry.set_title(_('Entry type'))
        self.type_entry.set_tooltip_text(_('Entry type, for example article'))
        self.type_entry.set_activates_default(True)
        group.add(self.type_entry)
        self.key_entry = Adw.EntryRow()
        self.key_entry.set_title(_('Citation key'))
        self.key_entry.set_tooltip_text(_('Unique Citation Key'))
        self.key_entry.set_activates_default(True)
        group.add(self.key_entry)

        self._field_popover = self._build_field_popover()
        self.field_entries = {}
        for field in BibTeXEntryStore.common_fields():
            entry = Adw.EntryRow()
            entry.set_title(FIELD_LABELS[field])
            entry.set_tooltip_text(field)
            entry.set_activates_default(True)
            self.field_entries[field] = entry
            group.add(entry)
            self._attach_field_popover(entry)

        # 多行附加字段：样式直接落在 TextView 上，不另套 ScrolledWindow，
        # 长内容由表单页唯一的主滚动区承接。
        extra_row = Adw.PreferencesRow()
        extra_row.set_activatable(False)
        extra_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                               spacing=UIZoomManager.scale_px(6))
        extra_column.set_margin_top(UIZoomManager.scale_px(6))
        extra_column.set_margin_bottom(UIZoomManager.scale_px(6))
        extra_column.set_margin_start(UIZoomManager.scale_px(12))
        extra_column.set_margin_end(UIZoomManager.scale_px(12))
        extra_label = Gtk.Label(label=_('Additional Fields'))
        extra_label.set_halign(Gtk.Align.START)
        extra_label.add_css_class('heading')
        extra_column.append(extra_label)
        extra_hint = Gtk.Label(label=_('One field per line: name = value'))
        extra_hint.set_halign(Gtk.Align.START)
        extra_hint.add_css_class('dimmed')
        extra_hint.set_wrap(True)
        extra_hint.set_wrap_mode(Gtk.WrapMode.WORD)
        extra_column.append(extra_hint)
        self.extra_fields = Gtk.TextView()
        self.extra_fields.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.extra_fields.set_monospace(True)
        self.extra_fields.set_hexpand(True)
        self.extra_fields.set_size_request(
            -1, UIZoomManager.scale_px(110))
        style_text_input(self.extra_fields, text_margin=12)
        extra_column.append(self.extra_fields)
        extra_row.set_child(extra_column)
        group.add(extra_row)
        self._attach_field_popover(self.extra_fields)

        clamp = Adw.Clamp()
        clamp.set_child(content)
        self.form_scroller.set_child(clamp)
        self.form_banner = Adw.Banner()
        self.form_banner.set_revealed(False)
        self.form_banner.set_use_markup(False)
        form_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        form_body.set_hexpand(True)
        form_body.set_vexpand(True)
        form_body.append(self.form_banner)
        form_body.append(self.form_scroller)
        page.set_content(form_body)
        self.set_default_widget(self.save_button)
        self._watch_form_changes()

    # --- 页面导航与来源/列表 --------------------------------------------------

    def run(self, document):
        '''Present the manager for the current LaTeX or BibTeX document.'''
        self.document = document
        self._pending_form_action = None
        self._pending_close_message = None
        self._syncing_source = False
        self._syncing_search = False
        self.cited_keys.clear()
        self.detail_key = None
        self.editing_key = None
        self._form_snapshot = None
        self.selected_source = None
        self.file_session = None
        self.store = None
        self.loaded_text = ''
        self._composer_return_page = self.PAGE_LIBRARY
        self._form_return_page = self.PAGE_LIBRARY
        if self.search_button.get_active():
            self.search_button.set_active(False)
        self.library_title_stack.set_visible_child_name('title')
        self._set_search_text('')
        self.insert_locator_entry.set_text('')
        self._show_message('', False)
        self._show_form_error('')
        self._show_composer_error('')
        self.entry_banner.set_revealed(False)
        self.page = self.PAGE_LIBRARY
        self._reset_navigation()
        self._sync_can_close()
        self._populate_sources()
        Adw.Dialog.present(self, self.main_window)

    def _on_closed(self, dialog):
        self._deliver_pending_toast()
        self._reset_editing()
        self._pending_form_action = None
        self._pending_close_message = None
        self.document = None
        self.selected_source = None
        self.file_session = None
        self.store = None
        self.loaded_text = ''
        self.cited_keys.clear()
        self.detail_key = None
        self.page = self.PAGE_LIBRARY
        self._reset_navigation()
        if self.search_button.get_active():
            self.search_button.set_active(False)
        self.library_title_stack.set_visible_child_name('title')
        self._show_message('', False)
        self._show_composer_error('')
        self.entry_banner.set_revealed(False)
        self.set_can_close(True)

    def _deliver_pending_toast(self):
        message = self._pending_close_message
        self._pending_close_message = None
        if not message or self.main_window is None:
            return
        overlay = getattr(self.main_window, 'toast_overlay', None)
        if overlay is not None:
            overlay.add_toast(Adw.Toast.new(message))

    def _can_insert_citations(self):
        return (
            self.document is not None
            and self.document.is_latex_document()
        )

    def _entry_for_key(self, key):
        if self.store is None or key is None:
            return None
        return self.store.get_entry(key)

    def _reset_navigation(self):
        '''回到根页面 Library，清空导航栈（入栈/出栈动画按原生导航处理）。'''
        self._nav_stack = [self.PAGE_LIBRARY]
        if self.navigation_view.get_visible_page_tag() != self.PAGE_LIBRARY:
            self.navigation_view.pop_to_tag(self.PAGE_LIBRARY)

    def _show_page(self, name):
        if name == self.PAGE_ENTRY and self._entry_for_key(self.detail_key) is None:
            self.detail_key = None
            name = self.PAGE_LIBRARY
        if name == self.PAGE_FORM and self.store is None:
            name = self.PAGE_LIBRARY
        self.page = name
        current = self._nav_stack[-1] if self._nav_stack else self.PAGE_LIBRARY
        if name != current:
            if name in self._nav_stack:
                # 目标页在当前栈内 = 返回上级：原生出栈动画。
                index = self._nav_stack.index(name)
                del self._nav_stack[index + 1:]
                self.navigation_view.pop_to_tag(name)
            else:
                # 新的一级子页：原生入栈动画。
                self.navigation_view.push_by_tag(name)
                self._nav_stack.append(name)
        if name == self.PAGE_LIBRARY:
            self._update_citation_ui()
        elif name == self.PAGE_ENTRY:
            self._render_entry_page()
        elif name == self.PAGE_CITE:
            self._show_composer_error('')
            self._update_citation_ui()
        self._sync_can_close()

    def _on_open_entry(self, button, key):
        self.detail_key = key
        self._show_page(self.PAGE_ENTRY)

    def _render_entry_page(self):
        entry = self._entry_for_key(self.detail_key)
        if entry is None:
            return False
        title = entry.get('title') or entry.key
        self.entry_title_label.set_text(title)
        self.entry_meta_label.set_text(self._entry_summary(entry))
        self.entry_type_row.set_subtitle(escape_markup(entry.entry_type))
        self.entry_key_row.set_subtitle(escape_markup(entry.key))
        self.entry_source_label.set_text(entry.raw)
        self.entry_banner.set_revealed(False)
        can_insert = self._can_insert_citations()
        self.entry_delete_action.set_enabled(True)
        self.entry_insert_button.set_visible(can_insert)
        self.entry_insert_button.set_sensitive(can_insert)
        return True

    def _on_entry_insert_clicked(self, button):
        if self.page != self.PAGE_ENTRY:
            return
        if self.detail_key is None or self._entry_for_key(self.detail_key) is None:
            return
        self.cited_keys.add(self.detail_key)
        self._composer_return_page = self.PAGE_ENTRY
        self._show_page(self.PAGE_CITE)

    def _on_open_composer(self, button):
        if not self.cited_keys or not self._can_insert_citations():
            return
        self._composer_return_page = self.PAGE_LIBRARY
        self._show_page(self.PAGE_CITE)

    def _on_composer_back(self, button):
        self._show_page(self._composer_return_page)

    def _set_search_text(self, text):
        self._syncing_search = True
        try:
            self.search_entry.set_text(text)
        finally:
            self._syncing_search = False

    def _on_search_changed(self, entry):
        if self._syncing_search:
            return
        self._refresh_entry_rows()

    def _on_search_toggled(self, button):
        if button.get_active():
            self.library_title_stack.set_visible_child_name('search')
            self.search_entry.grab_focus()
            return
        self.library_title_stack.set_visible_child_name('title')
        had_query = bool(self.search_entry.get_text())
        self._set_search_text('')
        if self.search_entry.has_focus():
            self.search_button.grab_focus()
        if had_query and self.store is not None:
            self._refresh_entry_rows()

    def _on_search_stop(self, entry):
        # 标题栏搜索模式有明确退出态：Esc 收起搜索框并清除过滤，不关弹窗。
        if self.search_button.get_active():
            self.search_button.set_active(False)

    def _on_clear_search(self):
        self._set_search_text('')
        self._refresh_entry_rows()
        self.search_entry.grab_focus()

    def _on_sort_change_state(self, action, value):
        action.set_state(value)
        key = value.get_string()
        if key not in dict(self.sort_options) or key == self.sort_by:
            return
        self.sort_by = key
        self._sync_sort_button()
        self._refresh_entry_rows()

    def _sync_source_actions(self):
        available = self.store is not None
        self.add_button.set_sensitive(available)
        self.format_action.set_enabled(available)
        self.strings_action.set_enabled(available)
        self.search_button.set_sensitive(available)
        if not available and self.search_button.get_active():
            self.search_button.set_active(False)
        self.search_entry.set_sensitive(available)
        self._sync_source_title()

    def _sync_source_title(self):
        source = self.selected_source
        label = source.get('label') if source else ''
        if label:
            self.source_name_label.set_text(label)
            self.source_name_label.set_visible(True)
        else:
            self.source_name_label.set_visible(False)
        # 只有一个来源时没有可切换项，标题保持纯文本；多来源才出现下拉箭头。
        can_switch = len(self.sources) > 1
        self.source_button.set_can_target(can_switch)
        self.source_button.set_can_focus(can_switch)
        self.source_arrow.set_visible(can_switch)
        if can_switch:
            self.source_button.set_tooltip_text(_('Switch Bibliography'))
            self.source_button.update_property(
                [Gtk.AccessibleProperty.LABEL], [_('Switch Bibliography')])
        else:
            self.source_button.set_tooltip_text(None)
            self.source_button.update_property(
                [Gtk.AccessibleProperty.LABEL], [_('Bibliography')])

    def _rebuild_source_model(self, selected_index):
        if self.sources:
            index = max(0, min(selected_index, len(self.sources) - 1))
        else:
            index = -1
        menu = Gio.Menu()
        section = Gio.Menu()
        for position, source in enumerate(self.sources):
            item = Gio.MenuItem.new(source['label'], None)
            item.set_action_and_target_value(
                'sources.select-source', GLib.Variant('i', position))
            section.append_item(item)
        menu.append_section(None, section)
        self._syncing_source = True
        try:
            self.source_menu = menu
            self.source_button.set_menu_model(menu)
            if index >= 0:
                self.source_select_action.set_state(GLib.Variant('i', index))
            self._sync_source_title()
        finally:
            self._syncing_source = False

    def _populate_sources(self):
        self.sources = self._collect_sources()
        if self.sources:
            self._rebuild_source_model(0)
            self._select_source(self.sources[0])
        else:
            self._rebuild_source_model(-1)
            self._clear_source()

    def _on_source_selected(self, action, parameter):
        if self._syncing_source:
            return
        selected = parameter.unpack()
        if selected < 0 or selected >= len(self.sources):
            return
        action.set_state(parameter)
        source = self.sources[selected]
        if source is self.selected_source:
            return
        self._select_source(source)

    def _select_source(self, source):
        self._reset_editing()
        self.detail_key = None
        self.cited_keys.clear()
        self._set_search_text('')
        self._show_message('', False)
        self._load_source(source)

    def _collect_sources(self):
        result = []
        seen = set()

        def add_source(path, label=None, document=None):
            normalized = os.path.realpath(path) if path else None
            identity = normalized or f'untitled:{id(document)}'
            if identity in seen:
                return
            seen.add(identity)
            result.append({
                'path': normalized,
                'label': label or (os.path.basename(normalized) if normalized else _('Untitled BibTeX File')),
                'document': document,
            })

        active = self.document
        if active is not None and active.is_bibtex_document():
            add_source(active.get_filename(), document=active)
        if active is not None and active.is_latex_document() and active.get_filename():
            base_directory = active.get_dirname()
            for filename in sorted(active.parser.symbols.get('bibliographies', set())):
                path = os.path.realpath(os.path.join(base_directory, filename))
                if os.path.isfile(path):
                    add_source(path)
        documents = getattr(self.workspace, 'open_documents', None) or ()
        for document in documents:
            if document.is_bibtex_document():
                add_source(document.get_filename(), document=document)
        return result

    def _load_source(self, source):
        try:
            self.selected_source = source
            target_document = self._document_for_path(source.get('path')) or source.get('document')
            source['document'] = target_document
            self.file_session = None
            if target_document is not None:
                text = self._document_text(target_document)
            else:
                self.file_session = BibTeXFileSession(source['path'])
                text = self.file_session.text
            self.loaded_text = text
            self.store = BibTeXEntryStore(text)
            self._show_message('', False)
            if self.store.diagnostics:
                self._show_message('\n'.join(self.store.diagnostics), True)
            self._sync_source_actions()
            self._refresh_entry_rows()
        except (OSError, UnicodeError, BibTeXEntryError) as error:
            self._load_source_failed(source, error)

    def _load_source_failed(self, source, error):
        self.selected_source = source
        self.file_session = None
        self.store = None
        self.loaded_text = ''
        self.detail_key = None
        self.cited_keys.clear()
        self._clear_entry_rows()
        self._show_message('', False)
        self.entry_banner.set_revealed(False)
        self._show_library_status(
            'dialog-warning-symbolic',
            _('Could Not Load Bibliography'),
            escape_markup(str(error)),
            _('Retry'),
            lambda: self._load_source(source),
        )
        self._sync_source_actions()
        if self.page != self.PAGE_LIBRARY:
            self._reset_editing()
            self._show_page(self.PAGE_LIBRARY)
        self._update_citation_ui()

    def _clear_source(self):
        self._reset_editing()
        self.selected_source = None
        self.file_session = None
        self.store = None
        self.loaded_text = ''
        self.detail_key = None
        self.cited_keys.clear()
        self._clear_entry_rows()
        self._show_library_status(
            'library-symbolic',
            _('No Bibliography'),
            _('Open a BibTeX file to browse and cite its entries.'),
            _('Open BibTeX File…'),
            lambda: self._on_open_file(None),
        )
        self._sync_source_actions()
        self._update_citation_ui()

    def _show_library_status(self, icon_name, title, description,
                             action_label=None, action=None):
        page = self.library_status_page
        page.set_icon_name(icon_name)
        page.set_title(title)
        page.set_description(description or '')
        button = None
        if action_label and action is not None:
            button = Gtk.Button(label=action_label)
            button.set_halign(Gtk.Align.CENTER)
            button.connect('clicked', lambda *_a: action())
        if button is not None:
            page.set_child(button)
        elif page.get_child() is not None:
            page.set_child(None)
        self.library_stack.set_visible_child_name('status')

    def _refresh_entry_rows(self):
        self._clear_entry_rows()
        if self.store is None:
            self._update_citation_ui()
            return
        available = {entry.key for entry in self.store.entries}
        stale = self.cited_keys - available
        if stale:
            self.cited_keys -= stale
        if self.detail_key is not None and self.detail_key not in available:
            self.detail_key = None
            if self.page == self.PAGE_ENTRY:
                self._show_page(self.PAGE_LIBRARY)
        query = self.search_entry.get_text()
        entries = self.store.list_entries(query, sort_by=self.sort_by)
        can_cite = self._can_insert_citations()
        for entry in entries:
            row = self._build_entry_row(entry, can_cite, query)
            self.entries_group.add(row)
            self.entry_rows.append(row)
        if entries:
            self.library_stack.set_visible_child_name('list')
        elif not self.store.entries:
            self._show_library_status(
                'library-symbolic',
                _('No Entries'),
                _('Add an entry to this bibliography.'),
                _('Add Entry'),
                lambda: self._on_add_entry(None),
            )
        else:
            self._show_library_status(
                'system-search-symbolic',
                _('No Matching Entries'),
                _('No entries match the current search. Adjust or clear it.'),
                _('Clear Search'),
                self._on_clear_search,
            )
        self._update_citation_ui()

    def _build_entry_row(self, entry, can_cite, query=''):
        row = Adw.ActionRow()
        title = entry.get('title') or entry.key
        byline = self._entry_summary(entry)
        # ActionRow 的 title/subtitle 解析 Pango markup，用户字段必须转义。
        # list_entries 按去首尾空白的子串过滤，高亮词用同一口径；若命中来自
        # 未在标题/副标题展示的 entry_type 等字段，则不插入 <b>，仅显示原文。
        needle = query.strip()
        row.set_use_markup(True)
        row.set_title(highlight(title, needle))
        row.set_subtitle(highlight(byline, needle))
        row.set_tooltip_text(f'{title}\n{byline}\n{entry.key}')
        row.set_activatable(True)
        row.connect('activated', self._on_open_entry, entry.key)
        checkbox = None
        if can_cite:
            checkbox = Gtk.CheckButton()
            checkbox.set_active(entry.key in self.cited_keys)
            checkbox.set_valign(Gtk.Align.CENTER)
            checkbox_label = _('Add {key} to the citation list').format(key=entry.key)
            checkbox.set_tooltip_text(checkbox_label)
            a11y.label_widget(checkbox, checkbox_label)
            handler_id = checkbox.connect(
                'toggled', self._on_entry_check_toggled, entry.key)
            checkbox._toggle_handler_id = handler_id
            row.add_prefix(checkbox)

        key_label = Gtk.Label(label=entry.key)
        # 引用键本身也是搜索字段，后缀键徽标同样标出命中子串（highlight 内部已转义）。
        key_label.set_markup(highlight(entry.key, needle))
        ellipsize_middle(key_label)
        key_label.set_max_width_chars(18)
        key_label.set_valign(Gtk.Align.CENTER)
        key_label.add_css_class('dimmed')
        key_label.add_css_class('caption')
        key_label.set_tooltip_text(entry.key)
        row.add_suffix(key_label)

        chevron = Gtk.Image.new_from_icon_name('go-next-symbolic')
        chevron.set_valign(Gtk.Align.CENTER)
        chevron.add_css_class('dimmed')
        row.add_suffix(chevron)
        row.entry_key = entry.key
        row.checkbox = checkbox
        row.chevron = chevron
        return row

    def _clear_entry_rows(self):
        for row in self.entry_rows:
            self.entries_group.remove(row)
        self.entry_rows = []

    @staticmethod
    def _entry_summary(entry: BibTeXEntry):
        parts = []
        if entry.get('author'):
            parts.append(entry.get('author'))
        if entry.get('year'):
            parts.append(entry.get('year'))
        return ' · '.join(parts) if parts else entry.entry_type

    def _focus_library_row(self, key):
        if self.page != self.PAGE_LIBRARY:
            return False
        for row in self.entry_rows:
            if row.entry_key == key:
                row.grab_focus()
                break
        return False

    # --- 引用选择、预览与确认页 ------------------------------------------------

    def _on_entry_check_toggled(self, checkbox, key):
        if checkbox.get_active():
            self.cited_keys.add(key)
        else:
            self.cited_keys.discard(key)
        self._update_citation_ui()

    def _sync_row_checkboxes(self):
        for row in self.entry_rows:
            checkbox = row.checkbox
            if checkbox is None:
                continue
            desired = row.entry_key in self.cited_keys
            if checkbox.get_active() == desired:
                continue
            handler_id = getattr(checkbox, '_toggle_handler_id', None)
            if handler_id is not None:
                checkbox.handler_block(handler_id)
            checkbox.set_active(desired)
            if handler_id is not None:
                checkbox.handler_unblock(handler_id)

    def _update_citation_ui(self):
        if not hasattr(self, 'library_footer'):
            return
        self._sync_row_checkboxes()
        count = len(self.cited_keys)
        can_insert = self._can_insert_citations()
        self.library_footer.set_visible(count > 0 and can_insert)
        if count == 1:
            self.selection_label.set_text(
                _('1 entry selected for citation'))
        else:
            self.selection_label.set_text(
                _('{count} entries selected for citation').format(count=count))
        self.insert_clear_button.set_sensitive(count > 0)
        self.open_composer_button.set_label(
            _('Insert Citation…') if count == 1 else _('Insert Citations…'))
        self.open_composer_button.set_sensitive(count > 0 and can_insert)
        entry = self._entry_for_key(self.detail_key)
        self.entry_insert_button.set_visible(
            entry is not None and can_insert)
        self.entry_insert_button.set_sensitive(
            entry is not None and can_insert)
        self._refresh_composer_rows()
        self._update_insert_preview()

    def _refresh_composer_rows(self):
        if not hasattr(self, 'composer_stack'):
            return
        if self.store is None:
            stale = set(self.cited_keys)
        else:
            stale = {key for key in self.cited_keys
                     if self._entry_for_key(key) is None}
        if stale:
            self.cited_keys -= stale
        for row in self.selected_rows:
            self.selected_group.remove(row)
        self.selected_rows = []
        entries = []
        for key in sorted(self.cited_keys):
            entry = self._entry_for_key(key)
            if entry is not None:
                entries.append(entry)
        for entry in entries:
            row = Adw.ActionRow()
            row.set_title(escape_markup(entry.key))
            row.set_subtitle(escape_markup(entry.get('title') or entry.entry_type))
            row.set_activatable(False)
            remove_label = _('Remove “{key}” from the citation').format(key=entry.key)
            remove_button = self._icon_button('list-remove-symbolic', remove_label)
            remove_button.add_css_class('flat')
            remove_button.connect('clicked', self._on_remove_cited, entry.key)
            row.add_suffix(remove_button)
            self.selected_group.add(row)
            self.selected_rows.append(row)
        if entries:
            self.selected_group.set_visible(True)
            self.composer_stack.set_visible_child_name('form')
        else:
            self.selected_group.set_visible(False)
            self.composer_stack.set_visible_child_name('empty')
        if len(entries) == 1:
            title = _('Insert Citation')
        else:
            title = _('Insert Citations')
        self.composer_title.set_title(title)

    def _on_remove_cited(self, button, key):
        self.cited_keys.discard(key)
        self._update_citation_ui()

    def _on_insert_clear(self, button):
        self.cited_keys.clear()
        self._update_citation_ui()

    def _on_insert_command_changed(self, dropdown, parameter):
        selected = dropdown.get_selected()
        if 0 <= selected < len(self.insert_command_options):
            self.insert_command_selected = self.insert_command_options[selected]
        self._update_insert_preview()

    def _on_insert_locator_changed(self, entry, *args):
        self._update_insert_preview()

    def _show_composer_error(self, message):
        if not hasattr(self, 'composer_banner'):
            return
        self.composer_banner.set_title(message)
        self.composer_banner.set_revealed(bool(message))

    def _update_insert_preview(self):
        if not hasattr(self, 'insert_preview'):
            return
        text = self._build_citation_text(
            self.insert_command_selected,
            sorted(self.cited_keys),
            self.insert_locator_entry.get_text().strip(),
        )
        self.insert_preview.set_text(text)
        self.insert_preview.set_tooltip_text(text or '')
        self.insert_button_multi.set_sensitive(
            bool(text)
            and self._can_insert_citations()
            and self.page == self.PAGE_CITE)

    # --- 条目表单与草稿保护 ----------------------------------------------------

    def _on_add_entry(self, button):
        if self.store is None or self.page != self.PAGE_LIBRARY:
            return
        self._start_new_entry()

    def _populate_form(self, entry=None):
        if entry is None:
            self.type_entry.set_text('article')
            self.key_entry.set_text('')
            for field in self.field_entries.values():
                field.set_text('')
            self.extra_fields.get_buffer().set_text('')
            return
        self.type_entry.set_text(entry.entry_type)
        self.key_entry.set_text(entry.key)
        fields = entry.field_map
        for name, field in self.field_entries.items():
            field.set_text(fields.pop(name, ''))
        extra = '\n'.join(f'{name} = {value}' for name, value in fields.items())
        self.extra_fields.get_buffer().set_text(extra)

    def _start_new_entry(self):
        self.editing_key = None
        self.detail_key = None
        self._show_form_error('')
        self._populate_form(None)
        self._form_return_page = self.PAGE_LIBRARY
        self.form_title.set_title(_('New Entry'))
        self._begin_form_snapshot()
        self._show_page(self.PAGE_FORM)
        self.key_entry.grab_focus()

    def _on_edit_entry(self, button):
        if self.page != self.PAGE_ENTRY:
            return
        entry = self._entry_for_key(self.detail_key)
        if entry is None:
            return
        self.editing_key = entry.key
        self._show_form_error('')
        self._populate_form(entry)
        self._form_return_page = self.PAGE_ENTRY
        self.form_title.set_title(_('Edit Entry'))
        self._begin_form_snapshot()
        self._show_page(self.PAGE_FORM)
        self.key_entry.grab_focus()

    def _on_cancel_edit(self, button):
        if self._confirm_form_discard(self._leave_form):
            return
        self._leave_form()

    def _leave_form(self):
        self._reset_editing()
        self._show_page(self._form_return_page)

    def _reset_editing(self):
        self.editing_key = None
        self._form_snapshot = None
        self._show_form_error('')
        self._sync_can_close()

    def _form_state(self):
        buffer = self.extra_fields.get_buffer()
        start, end = buffer.get_bounds()
        return (
            self.type_entry.get_text(),
            self.key_entry.get_text(),
            tuple(entry.get_text() for entry in self.field_entries.values()),
            buffer.get_text(start, end, True),
        )

    def _form_is_dirty(self):
        return (
            self.page == self.PAGE_FORM
            and self._form_snapshot is not None
            and self._form_state() != self._form_snapshot
        )

    def _begin_form_snapshot(self):
        self._form_snapshot = self._form_state()
        self._sync_can_close()

    def _sync_can_close(self):
        self.set_can_close(not self._form_is_dirty())
        self._sync_form_actions()

    def _sync_form_actions(self):
        if not hasattr(self, 'save_button'):
            return
        can_save = (
            self.page == self.PAGE_FORM
            and self._form_snapshot is not None
            and self._form_state() != self._form_snapshot
            and bool(self.type_entry.get_text().strip())
            and bool(self.key_entry.get_text().strip())
        )
        self.save_button.set_sensitive(can_save)

    def _show_form_error(self, message):
        if not hasattr(self, 'form_banner'):
            return
        self.form_banner.set_title(message)
        self.form_banner.set_revealed(bool(message))

    def _watch_form_changes(self):
        for entry in [self.type_entry, self.key_entry, *self.field_entries.values()]:
            entry.connect('notify::text', lambda *args: self._sync_can_close())
        self.extra_fields.get_buffer().connect(
            'changed', lambda *args: self._sync_can_close())

    def _confirm_form_discard(self, action):
        '''离开表单前确认草稿去向；返回 True 表示动作被拦下等待确认。'''
        if self._pending_form_action is not None:
            return True
        if not self._form_is_dirty():
            return False
        self._pending_form_action = action
        confirm = Adw.AlertDialog(
            heading=_('Discard Unsaved Changes?'),
            body=_('Changes to this entry have not been saved yet'),
        )
        confirm.add_response('cancel', _('Keep Editing'))
        confirm.add_response('discard', _('Discard'))
        confirm.set_response_appearance(
            'discard', Adw.ResponseAppearance.DESTRUCTIVE)
        confirm.set_default_response('cancel')
        confirm.set_close_response('cancel')
        confirm.connect('response', self._on_discard_form_response)
        confirm.present(self)
        return True

    def _on_discard_form_response(self, dialog, response):
        action = self._pending_form_action
        self._pending_form_action = None
        if response != 'discard':
            return
        self._reset_editing()
        if action is not None:
            action()

    def _on_close_attempt(self, dialog):
        if not self._confirm_form_discard(self._close_after_discard):
            self._close_after_discard()

    def _close_after_discard(self):
        self.set_can_close(True)
        self.close()

    def _on_save_entry(self, button):
        if self.store is None or self.page != self.PAGE_FORM:
            return
        old_key = self.editing_key
        new_key = self.key_entry.get_text().strip()
        was_new = old_key is None
        try:
            fields = self._collect_form_fields()
            if was_new:
                updated_text = self.store.add_entry(
                    self.type_entry.get_text(), self.key_entry.get_text(), fields)
            else:
                updated_text = self.store.update_entry(
                    old_key, self.type_entry.get_text(), self.key_entry.get_text(), fields)
            self._apply_text(updated_text)
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self._show_form_error(str(error))
            return
        if old_key is not None and old_key != new_key and old_key in self.cited_keys:
            self.cited_keys.discard(old_key)
            self.cited_keys.add(new_key)
        self.detail_key = new_key
        self._reset_editing()
        if was_new:
            self._set_search_text('')
        self._load_source(self.selected_source)
        if self.store is None:
            return
        if was_new:
            self._show_page(self.PAGE_LIBRARY)
            GLib.idle_add(self._focus_library_row, new_key)
        else:
            self._show_page(self.PAGE_ENTRY)

    def _collect_form_fields(self):
        fields = {name: entry.get_text() for name, entry in self.field_entries.items()}
        start, end = self.extra_fields.get_buffer().get_bounds()
        extra = self.extra_fields.get_buffer().get_text(start, end, True)
        for line in extra.splitlines():
            if not line.strip():
                continue
            if '=' not in line:
                raise BibTeXEntryError(_('Additional fields must use “name = value”'))
            name, value = line.split('=', 1)
            name = name.strip().lower()
            if name in fields and fields[name].strip():
                raise BibTeXEntryError(_('The field “{field}” occurs more than once').format(field=name))
            fields[name] = value.strip()
        return fields

    def _on_delete_entry(self, button):
        if self.page != self.PAGE_ENTRY:
            return
        entry = self._entry_for_key(self.detail_key)
        if entry is None:
            return
        key = entry.key
        confirmation = Adw.AlertDialog(
            heading=_('Delete BibTeX Entry?'),
            body=_('Delete “{key}” from this bibliography? This can be undone when the file is open in NeoSetzer.').format(key=key),
        )
        confirmation.add_response('cancel', _('Cancel'))
        confirmation.add_response('delete', _('Delete'))
        confirmation.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        confirmation.set_default_response('cancel')
        confirmation.set_close_response('cancel')
        confirmation.connect('response', self._on_delete_response, key)
        confirmation.present(self)

    def _on_delete_response(self, dialog, response, key):
        if response != 'delete' or self.store is None:
            return
        try:
            self._apply_text(self.store.delete_entry(key))
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self.entry_banner.set_title(str(error))
            self.entry_banner.set_revealed(True)
            return
        self.cited_keys.discard(key)
        self.detail_key = None
        self._show_page(self.PAGE_LIBRARY)
        self._load_source(self.selected_source)

    def _on_format_bibliography(self, button):
        if self.store is None or self.page != self.PAGE_LIBRARY:
            return
        self._prompt_format_bibliography()

    def _prompt_format_bibliography(self):
        confirmation = Adw.AlertDialog(
            heading=_('Format Bibliography?'),
            body=_('Rewrite every entry with fields in a consistent order and aligned values. Comments and everything outside entries stay unchanged. This can be undone when the file is open in NeoSetzer.'),
        )
        confirmation.add_response('cancel', _('Cancel'))
        confirmation.add_response('format', _('Format'))
        confirmation.set_response_appearance('format', Adw.ResponseAppearance.SUGGESTED)
        confirmation.set_default_response('cancel')
        confirmation.set_close_response('cancel')
        confirmation.connect('response', self._on_format_response)
        confirmation.present(self)

    def _on_format_response(self, dialog, response):
        if response != 'format' or self.store is None:
            return
        try:
            formatted = self.store.format_bibliography()
            if formatted == self.loaded_text:
                self._show_message('', False)
                self._show_local_toast(_('The bibliography already uses the canonical entry style'))
                return
            self._apply_text(formatted)
            self._load_source(self.selected_source)
            if self.store is not None:
                self._show_local_toast(_('Bibliography formatted'))
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self._show_message(str(error), True)

    # --- 实际插入与反馈 --------------------------------------------------------

    def _build_citation_text(self, command, keys, locator):
        r'''构造稳定的、可预览的 \command[locator]{k1,k2,...} 文本。

        - 命令名以反斜杠开头；不带反斜杠时自动补上（防御性，避免预览
          与插入结果不一致）。
        - locator 去除首尾空白；空字符串时不带方括号——经典 \cite{...}
          形态最常见，显式空方括号 (\cite[]{...}) 易让 biblatex 误
          解析。
        - key 列表按字母序排序、去除前后空白；空条目被丢弃。已存在的
          反斜杠/花括号不做转义——BibTeX key 本身在 store 解析阶段就
          限制为不含空白/逗号/花括号/圆括号（entry_store._ENTRY_KEY），
          因此无需额外清洗。
        - 用 ', ' 而非 ',' 拼接键列表，与 Setzer 现有 cite 补全提议
          风格一致；与 LaTeX 编译器对多余空白的容忍度也更高。
        '''
        if not command.startswith('\\'):
            command = '\\' + command.lstrip()
        # locator 在函数内统一 strip 一次——所有调用方都期望"全空白
        # 即无 locator"，避免散落在调用方各处单独处理而漏掉一处。
        if isinstance(locator, str):
            locator = locator.strip()
        else:
            locator = ''
        cleaned = []
        seen = set()
        for key in keys:
            if not isinstance(key, str):
                continue
            stripped = key.strip()
            if not stripped or stripped in seen:
                continue
            seen.add(stripped)
            cleaned.append(stripped)
        cleaned.sort()
        if not cleaned:
            return ''
        if locator:
            return f'{command}[{locator}]{{{", ".join(cleaned)}}}'
        return f'{command}{{{", ".join(cleaned)}}}'

    def _insert_citation_text(self):
        if (
            not self._can_insert_citations()
            or not self.cited_keys
        ):
            return ''
        text = self._build_citation_text(
            self.insert_command_selected,
            sorted(self.cited_keys),
            self.insert_locator_entry.get_text().strip(),
        )
        if not text:
            return ''
        buffer = self.document.source_buffer
        with self.document.user_action_group():
            buffer.insert_at_cursor(text)
        self.document.scroll_cursor_onscreen()
        LaTeXDB.schedule_parse_included_files()
        return text

    def _on_insert_citation_multi(self, button):
        if self.page != self.PAGE_CITE:
            return
        self._show_composer_error('')
        if not self._can_insert_citations():
            self._show_composer_error(
                _('Citations can only be inserted into a LaTeX document'))
            return
        if not self.cited_keys:
            self._show_composer_error(
                _('Select at least one entry to cite'))
            return
        if not self._insert_citation_text():
            self._show_composer_error(
                _('Could not build the citation text'))
            return
        count = len(self.cited_keys)
        if count == 1:
            message = _('Inserted citation with 1 key')
        else:
            message = _('Inserted citation with {count} keys').format(count=count)
        self._pending_close_message = message
        self.set_can_close(True)
        self.close()

    # --- 写回、打开外部文件与反馈 ----------------------------------------------

    def _apply_text(self, text):
        target_document = self.selected_source.get('document') if self.selected_source else None
        if target_document is not None:
            current_text = self._document_text(target_document)
            if current_text != self.loaded_text:
                raise BibTeXExternalChangeError(_('The open BibTeX document changed. Reload before saving.'))
            buffer = target_document.source_buffer
            with target_document.user_action_group():
                buffer.set_text(text)
            parser = getattr(target_document, 'parser', None)
            if parser is not None and hasattr(parser, 'parse_symbols'):
                parser.parse_symbols(text)
        elif self.file_session is not None:
            self.file_session.write_text(text)
        else:
            raise BibTeXEntryError(_('No BibTeX file is selected'))
        LaTeXDB.schedule_parse_included_files()

    @staticmethod
    def _document_text(document):
        start, end = document.source_buffer.get_bounds()
        return document.source_buffer.get_text(start, end, True)

    def _document_for_path(self, pathname):
        if not pathname:
            return None
        normalized = os.path.realpath(pathname)
        documents = getattr(self.workspace, 'open_documents', None) or ()
        for document in documents:
            if document.is_bibtex_document() and document.get_filename() and \
                    os.path.realpath(document.get_filename()) == normalized:
                return document
        return None

    def _on_open_file(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Open BibTeX File'))
        file_filter = Gtk.FileFilter()
        file_filter.set_name(_('BibTeX Files'))
        file_filter.add_suffix('bib')
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.open(self.main_window, None, self._on_open_file_finished)

    def _on_open_file_finished(self, dialog, result):
        try:
            file = dialog.open_finish(result)
            path = file.get_path()
            if not path:
                return
            self._add_external_source(path)
        except Exception as error:
            # Gtk.DialogError.CANCELLED is normal and should remain silent.
            if 'cancel' not in str(error).lower():
                self._show_message(str(error), False)

    def _add_external_source(self, path):
        normalized = os.path.realpath(path)
        for index, source in enumerate(self.sources):
            if source.get('path') == normalized:
                self._rebuild_source_model(index)
                if source is not self.selected_source:
                    self._select_source(source)
                return
        source = {
            'path': normalized,
            'label': os.path.basename(normalized),
            'document': self._document_for_path(normalized),
        }
        self.sources.append(source)
        self._rebuild_source_model(len(self.sources) - 1)
        self._select_source(source)

    def _on_banner_reload(self, banner):
        if self.selected_source is None:
            return
        self._reload_source()

    def _reload_source(self):
        self._reset_editing()
        self._load_source(self.selected_source)

    def _show_message(self, message, warning):
        if not hasattr(self, 'banner'):
            return
        self.banner.set_title(message)
        self.banner.set_button_label(_('Reload') if warning else '')
        self.banner.set_revealed(bool(message))

    # --- Field right-click popover ------------------------------------------

    def _build_field_popover(self):
        '''Return a single shared popover for the field right-click menu.

        The popover exposes three text transformations that operate on
        the field widget the user right-clicked on.  The active widget
        is recorded on ``popover._field_target`` just before the popover
        pops up, so one popover instance can serve every field entry and
        the extra-fields TextView.
        '''
        popover = Gtk.PopoverMenu()
        popover.set_autohide(True)
        popover.set_has_arrow(False)
        popover.set_size_request(UIZoomManager.scale_px(288), -1)
        popover.set_halign(Gtk.Align.START)
        popover.connect('map', lambda p: p.grab_focus())

        actions = Gio.SimpleActionGroup.new()
        for name, callback in (
                ('protect', self._on_field_protect_cases),
                ('to-latex', self._on_field_unicode_to_latex),
                ('to-unicode', self._on_field_latex_to_unicode)):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            actions.add_action(action)
        popover.insert_action_group('field-context', actions)

        menu = Gio.Menu()
        section = Gio.Menu()
        section.append(_('Protect Upper-Case'), 'field-context.protect')
        section.append(_('Unicode → LaTeX'), 'field-context.to-latex')
        section.append(_('LaTeX → Unicode'), 'field-context.to-unicode')
        menu.append_section(None, section)
        popover.set_menu_model(menu)
        popover._field_target = None
        popover._field_generation = 0
        popover.connect(
            'closed', lambda p: GLib.idle_add(
                self._clear_field_target, p._field_generation))
        return popover

    def _attach_field_popover(self, widget):
        '''Bind a right-click gesture on ``widget`` to the shared popover.'''
        gesture = Gtk.GestureClick()
        gesture.set_button(Gdk.BUTTON_SECONDARY)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect('pressed', self._on_field_popup, widget)
        widget.add_controller(gesture)

    def _on_field_popup(self, gesture, n_press, x, y, widget):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        if self._field_popover.get_visible():
            self._field_popover.popdown()
        self._field_popover._field_generation += 1
        self._field_popover._field_target = widget
        parent = self._field_popover.get_parent()
        if parent is not None and parent is not widget:
            self._field_popover.unparent()
        if parent is not widget:
            self._field_popover.set_parent(widget)
        rectangle = Gdk.Rectangle()
        rectangle.x = int(x)
        rectangle.y = int(y)
        rectangle.width = 1
        rectangle.height = 1
        self._field_popover.set_pointing_to(rectangle)
        gesture.reset()
        GLib.idle_add(self._field_popover.popup)

    def _clear_field_target(self, generation):
        if generation == self._field_popover._field_generation:
            self._field_popover._field_target = None
        return False

    def _field_selection(self):
        '''Return ``(widget, text, start, end)`` for the active field.'''
        if self.store is None:
            return None
        widget = getattr(self._field_popover, '_field_target', None)
        if widget is None:
            return None
        if isinstance(widget, Gtk.TextView):
            buffer = widget.get_buffer()
            if buffer.get_has_selection():
                start_iter, end_iter = buffer.get_selection_bounds()
                text = buffer.get_text(start_iter, end_iter, True)
                return widget, text, start_iter.get_offset(), end_iter.get_offset()
            start_iter, end_iter = buffer.get_bounds()
            text = buffer.get_text(start_iter, end_iter, True)
            return widget, text, start_iter.get_offset(), end_iter.get_offset()
        if isinstance(widget, Gtk.Editable):
            # Adw.EntryRow 实现了 GtkEditable 接口（Gtk.Entry 亦然），
            # 用 Editable 而非 Gtk.Entry 判定即可同时覆盖两类字段行。
            text = widget.get_text()
            selection = widget.get_selection_bounds()
            # Gtk.Entry 无选区时返回 None；Adw.EntryRow（Gtk.Editable 接口）
            # 返回空元组 ()——统一按真值判断。
            if selection:
                start, end = selection
                return widget, text[start:end], start, end
            return widget, text, 0, len(text)
        return None

    def _field_replace_text(self, widget, start, end, new_text):
        '''Replace ``[start, end)`` in ``widget`` with ``new_text``.'''
        if isinstance(widget, Gtk.TextView):
            buffer = widget.get_buffer()
            start_iter = buffer.get_iter_at_offset(start)
            end_iter = buffer.get_iter_at_offset(end)
            buffer.delete(start_iter, end_iter)
            buffer.insert(buffer.get_iter_at_offset(start), new_text)
            return
        if isinstance(widget, Gtk.Editable):
            # Editable.delete_text(start, end) 的第二个参数是结束位置
            # （不含），与 TextView 分支的 [start, end) 语义一致。
            widget.delete_text(start, end)
            widget.insert_text(new_text, start)
            widget.set_position(start + len(new_text))

    def _popdown_field_popover(self):
        if self._field_popover.get_visible():
            self._field_popover.popdown()

    def _apply_field_transform(self, transform):
        selection = self._field_selection()
        if selection is None:
            return
        widget, text, start, end = selection
        new_text = transform(text)
        if new_text == text:
            self._popdown_field_popover()
            return
        self._field_replace_text(widget, start, end, new_text)
        self._popdown_field_popover()

    def _on_field_protect_cases(self, *args):
        self._apply_field_transform(protect_cases)

    def _on_field_unicode_to_latex(self, *args):
        self._apply_field_transform(unicode_to_latex)

    def _on_field_latex_to_unicode(self, *args):
        self._apply_field_transform(latex_to_unicode)

    # --- Strings sub-dialog -------------------------------------------------

    def _on_open_strings_dialog(self, button):
        if self.store is None:
            return
        _StringsDialog(self)


class _StringsDialog(DialogView):
    '''A small modal sub-dialog for browsing and editing ``@string`` blocks.

    Opens with an in-memory copy of every ``@string`` definition in the
    current source, rendered as one expander row per macro.  Additions,
    renames, revaluations and deletions stay local until the headerbar
    Save button writes them back to the bibliography in a single batch;
    closing with unsaved changes asks for confirmation.  Import writes
    through immediately and rebuilds the buffer, so it is blocked while
    unsaved edits exist.
    '''

    def __init__(self, parent):
        DialogView.__init__(self, parent.main_window)
        self.parent = parent
        # 编辑缓冲：每项 {'orig': 原名或 None（本次会话新增）, 'name': str,
        # 'value': str, 'orig_value': str, 'row': ExpanderRow,
        # 'name_entry'/'value_entry': EntryRow}。保存时与 orig/orig_value
        # 对比算出增删改，全部成功才一次性写回。
        self._items = []
        self._row_widgets = []
        self._original_names = []
        self._dirty = False
        # 关闭守卫（与 page_snippets._EditorDialog 同一模式）：脏缓冲时把
        # can-close 置 False，所有关闭入口都收敛到 close() → close-attempt，
        # 由 _on_close_attempt 统一弹「Discard Unsaved Changes?」。标题栏
        # Close、搜索框 stop-search、弹窗原生 Esc、承载窗口的
        # DialogEscapeController 因此走同一条路，不再有绕过确认的旁路。
        self._allow_close = False
        self._discard_dialog_open = False
        self._build_view()
        self.refresh_from_store()
        # 必须传父窗口：present() 缺省父窗口时会呈现为独立顶层窗口，
        # 失去 transient 父子关系（不随父窗口居中、无模态遮罩等对话框效果）
        self.present(self.parent.main_window)

    def _build_view(self):
        self.set_title(_('Manage @string Macros'))
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度内容驱动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(520))
        # Adw.Dialog 无 set_modal：present() 展示时天然模态

        # HeaderBar：Close（start）| Import、Save（end，Save 为 suggested）
        # 隐藏窗口标题按钮：右上角的原生 ✕ 与左上 Close 重复
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)
        close_button = Gtk.Button.new_with_mnemonic(_('_Close'))
        close_button.set_can_focus(True)
        close_button.connect('clicked', self._on_close_requested)
        self.headerbar.pack_start(close_button)

        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.set_can_focus(True)
        self.save_button.add_css_class('suggested-action')
        self.save_button.set_sensitive(False)
        self.save_button.connect('clicked', self._on_save)
        self.headerbar.pack_end(self.save_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）；无改动时按钮
        # insensitive，Return 即无动作。
        self.set_default_widget(self.save_button)

        import_button = Gtk.Button.new_from_icon_name('document-open-symbolic')
        import_button.set_tooltip_text(
            _('Import @string macros from a .bib file'))
        a11y.label_widget(import_button,
                          _('Import @string macros from a .bib file'))
        import_button.connect('clicked', self._on_import_strings)
        self.headerbar.pack_end(import_button)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(6))
        content.set_margin_start(UIZoomManager.scale_px(6))
        content.set_margin_end(UIZoomManager.scale_px(6))
        content.set_vexpand(True)
        self.topbox.append(content)

        # Toast 承载非模态反馈（_show_local_error/_info），ToastOverlay 包在
        # ToolbarView 外，提示落在弹窗自身而非主窗口。
        self.toast_overlay = Adw.ToastOverlay()
        # 同 project_build_configuration_viewgtk：先解除基类挂载再包裹。
        self.set_child(None)
        self.toast_overlay.set_child(self.toolbar_view)
        self.set_child(self.toast_overlay)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_('Search string name or value'))
        self.search_entry.connect('search-changed', self._rebuild_rows)
        self.search_entry.connect('stop-search', self._on_search_stop)
        content.append(self.search_entry)

        # Adw.PreferencesPage 是官方的偏好设置滚动容器（内部自带
        # ScrolledWindow + Clamp，展开行高度测量正确）。必须 vexpand(True)
        # 让它填满剩余空间——若为 False，页面高度=自然高度，窗口偏高时
        # 下方留白、窗口偏矮时内容被 ToolbarView 裁切且无滚动条。
        self.prefs_page = create_scaled_preferences_page()
        self.prefs_page.set_vexpand(True)
        content.append(self.prefs_page)

        self.group = Adw.PreferencesGroup(title=_('@string Macros'))
        self.prefs_page.add(self.group)

        add_button = Gtk.Button.new_from_icon_name('list-add-symbolic')
        add_button.set_tooltip_text(_('New String'))
        a11y.label_widget(add_button, _('New String'))
        add_button.set_valign(Gtk.Align.CENTER)
        add_button.connect('clicked', self._on_add)
        self.group.set_header_suffix(add_button)

        # Adw.Dialog 的 close-attempt 是 void 信号，不能靠返回值拦截；脏表单
        # 时先关掉 can-close，用户按 Close / Esc 时信号发出、弹窗不关，这里
        # 再弹确认。保存成功与明确丢弃后才把 can-close 打开。
        self.set_can_close(True)
        self.connect('close-attempt', self._on_close_attempt)

    def refresh_from_store(self):
        '''Rebuild the edit buffer from the parent manager's current text.'''
        self._items = []
        if self.parent.store is not None:
            self.parent.store = BibTeXEntryStore(self.parent.loaded_text)
            for string in self.parent.store.list_strings():
                self._items.append(self._make_item(string.name, string.value))
        self._original_names = [item['orig'] for item in self._items]
        self._dirty = False
        self.save_button.set_sensitive(False)
        self._sync_can_close()
        self._rebuild_rows()

    @staticmethod
    def _make_item(name, value):
        return {
            'orig': name, 'name': name, 'value': value,
            'orig_value': value,
            'row': None, 'name_entry': None, 'value_entry': None,
        }

    def _visible_items(self):
        needle = self.search_entry.get_text().casefold().strip()
        if not needle:
            return list(self._items)
        return [item for item in self._items
                if needle in item['name'].casefold()
                or needle in item['value'].casefold()]

    def _rebuild_rows(self, *args):
        for row in self._row_widgets:
            self.group.remove(row)
        self._row_widgets = []
        for item in self._visible_items():
            row = self._make_row(item)
            self.group.add(row)
            self._row_widgets.append(row)
        if not self._row_widgets:
            empty = Adw.ActionRow(
                title=_('No @string Macros'),
                subtitle=_('Use the + button to add one'))
            self.group.add(empty)
            self._row_widgets.append(empty)

    def _on_search_stop(self, entry):
        self.close()

    def _make_row(self, item):
        row = Adw.ExpanderRow()
        item['row'] = row

        # 先 set_text 再 connect，避免重建行时误标 dirty
        name_entry = Adw.EntryRow(title=_('Name'))
        name_entry.set_text(item['name'])
        name_entry.connect('changed', self._on_name_changed, item)
        row.add_row(name_entry)
        item['name_entry'] = name_entry

        value_entry = Adw.EntryRow(title=_('Value'))
        value_entry.set_text(item['value'])
        value_entry.connect('changed', self._on_value_changed, item)
        row.add_row(value_entry)
        item['value_entry'] = value_entry

        delete_button = Gtk.Button.new_from_icon_name('user-trash-symbolic')
        delete_button.add_css_class('flat')
        delete_button.set_valign(Gtk.Align.CENTER)
        delete_button.set_tooltip_text(_('Delete'))
        a11y.label_widget(delete_button, _('Delete'))
        delete_button.connect('clicked', self._on_delete, item)
        row.add_suffix(delete_button)

        self._update_row_display(item)
        return row

    @staticmethod
    def _update_row_display(item):
        if item['row'] is None:
            return
        # 字段名/值来自用户编辑的 bib 源码，含 `&` 等 markup 敏感字符。
        item['row'].set_title(escape_markup(
            item['name'].strip() or _('(untitled)')))
        item['row'].set_subtitle(escape_markup(
            item['value'].strip() or _('No value')))

    def _on_name_changed(self, entry, item):
        item['name'] = entry.get_text()
        self._mark_dirty()
        self._update_row_display(item)

    def _on_value_changed(self, entry, item):
        item['value'] = entry.get_text()
        self._mark_dirty()
        self._update_row_display(item)

    def _mark_dirty(self):
        self._dirty = True
        self.save_button.set_sensitive(True)
        self._sync_can_close()

    def _sync_can_close(self):
        self.set_can_close(self._allow_close or not self._dirty)

    def _on_add(self, button):
        item = self._make_item('', '')
        item['orig'] = None  # 标记为本次会话新增
        self._items.append(item)
        self._mark_dirty()
        if self.search_entry.get_text():
            self.search_entry.set_text('')  # 触发一次重建
        else:
            self._rebuild_rows()
        if item['row'] is not None:
            item['row'].set_expanded(True)
            item['name_entry'].grab_focus()

    def _on_delete(self, button, item):
        self._items.remove(item)
        self._mark_dirty()
        self._rebuild_rows()

    def _on_close_requested(self, button):
        # 不在这里判 dirty：close() 尊重 can-close，脏缓冲时只发 close-attempt，
        # 于是 Close 按钮与搜索框 Esc、弹窗原生 Esc 共用同一条确认路径。
        self.close()

    def _on_close_attempt(self, dialog):
        if self._allow_close or not self._dirty or self._discard_dialog_open:
            return
        self._discard_dialog_open = True
        confirm = Adw.AlertDialog(
            heading=_('Discard Unsaved Changes?'),
            body=_('Changes to @string macros have not been saved yet'))
        confirm.add_response('cancel', _('Cancel'))
        confirm.add_response('discard', _('Discard'))
        confirm.set_response_appearance(
            'discard', Adw.ResponseAppearance.DESTRUCTIVE)
        confirm.set_default_response('cancel')
        confirm.set_close_response('cancel')
        confirm.connect('response', self._on_discard_response)
        confirm.present(self)

    def _on_discard_response(self, dialog, response):
        self._discard_dialog_open = False
        if response != 'discard':
            return
        # 用户已确认丢弃：先放行关闭，否则 close() 又会回到 close-attempt。
        self._allow_close = True
        self.set_can_close(True)
        self.close()

    def _on_save(self, button):
        if self.parent.store is None:
            return
        for item in self._items:
            name = item['name'].strip()
            if not name:
                self._show_local_error(_('Enter a macro name first'))
                return
            if not item['value'].strip():
                self._show_local_error(
                    _('Enter a value for the macro “{name}”').format(name=name))
                return
        try:
            # store 的增删改方法不修改内部状态、只返回新文本，因此每个
            # 操作都基于最新文本新建 store；全部成功后才一次性写回。
            text = self.parent.loaded_text
            kept = {item['orig'].casefold() for item in self._items
                    if item['orig'] is not None}
            for orig in self._original_names:
                if orig.casefold() not in kept:
                    text = BibTeXEntryStore(text).delete_string(orig)
            for item in self._items:
                name = item['name'].strip()
                if item['orig'] is None:
                    text = BibTeXEntryStore(text).add_string(name, item['value'])
                elif name != item['orig'] or item['value'] != item['orig_value']:
                    text = BibTeXEntryStore(text).update_string(
                        item['orig'], name, item['value'])
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self._show_local_error(str(error))
            return
        try:
            self.parent._apply_text(text)
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self._show_local_error(str(error))
            return
        self.parent._load_source(self.parent.selected_source)
        self.refresh_from_store()

    def _on_import_strings(self, button):
        if self.parent.store is None:
            return
        if self._dirty:
            # 导入会立即写回并重建缓冲，会丢掉未保存的本地编辑
            self._show_local_error(
                _('Save or discard your changes before importing'))
            return
        chooser = Gtk.FileDialog()
        chooser.set_title(_('Choose a BibTeX File to Import'))
        filter_ = Gtk.FileFilter()
        filter_.set_name(_('BibTeX Files'))
        filter_.add_suffix('bib')
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filter_)
        chooser.set_filters(filters)
        chooser.open(self.parent.main_window, None, self._on_import_file_finished)

    def _on_import_file_finished(self, chooser, result):
        try:
            file = chooser.open_finish(result)
        except Exception as error:
            if 'cancel' not in str(error).lower():
                self._show_local_error(str(error))
            return
        path = file.get_path()
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                source_text = handle.read()
        except (OSError, UnicodeError) as error:
            self._show_local_error(str(error))
            return
        try:
            updated, summary = self.parent.store.import_strings(source_text)
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self._show_local_error(str(error))
            return
        if updated == self.parent.loaded_text:
            skipped = summary.get('skipped') or []
            errors = summary.get('errors') or []
            message = self._format_import_message(0, skipped, errors)
            self._show_local_error(message)
            return
        try:
            self.parent._apply_text(updated)
        except (BibTeXEntryError, BibTeXExternalChangeError, OSError, UnicodeError) as error:
            self._show_local_error(str(error))
            return
        self.parent._load_source(self.parent.selected_source)
        self.refresh_from_store()
        imported = summary.get('imported') or []
        skipped = summary.get('skipped') or []
        errors = summary.get('errors') or []
        self._show_local_info(self._format_import_message(
            len(imported), skipped, errors))

    @staticmethod
    def _format_import_message(imported_count, skipped, errors):
        parts = [_('Imported {count} new @string macros').format(count=imported_count)]
        if skipped:
            parts.append(
                _('Skipped {count} duplicate names: {names}').format(
                    count=len(skipped),
                    names=', '.join(skipped)))
        if errors:
            parts.append(
                _('Errors: {messages}').format(messages='; '.join(errors)))
        return ' '.join(parts)

    def _show_local_error(self, message):
        # 非模态反馈按规范走 toast，不弹 AlertDialog 打断。
        self._show_local_toast(message)

    def _show_local_info(self, message):
        self._show_local_toast(message)

    def _show_local_toast(self, message):
        toast = Adw.Toast.new(message)
        toast.set_timeout(5)
        self.toast_overlay.add_toast(toast)
