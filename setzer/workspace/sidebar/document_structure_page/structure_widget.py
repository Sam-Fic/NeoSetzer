#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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
from gi.repository import Gtk, Adw, Gdk
from setzer.widgets.search_highlight import escape_markup, highlight


class StructureWidget(Gtk.Box):
    '''Base class for the Document Structure tree view.

    Formerly a Gtk.DrawingArea with a custom snapshot()/draw_nodes() that
    hand-painted icons, text and a hover background; now a standard Gtk.ListBox
    whose rows are Adw.ActionRow instances. Hover highlighting comes from the
    built-in row :hover state, and clicks are handled via the row-activated
    signal (delegated to the presenter's on_row_activated, which receives the
    row carrying an `item_data` payload).

    files/labels/todos 三个平铺列表已迁至 SidebarListView（Adw.Sidebar），
    本基类收缩为可折叠树专用——树需要 expander/层级缩进/TREE_ITEM 角色，
    Adw.Sidebar 的平铺分组模型装不下。
    '''

    def __init__(self, model):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)

        self.model = model

        self.list_box = Gtk.ListBox()
        self.list_box.set_selection_mode(Gtk.SelectionMode.BROWSE)
        self.list_box.set_activate_on_single_click(True)
        self.list_box.set_can_focus(True)
        self.list_box.set_hexpand(True)
        # navigation-sidebar（官方样式类）+ sidebar-tree（自定义行规格，
        # 见 style_gtk.css）：与迁移后的 files/labels/todos 三个 Adw.Sidebar
        # 子页统一外观——同款行高/内边距/圆角/中性选中。原 .compact-rows
        # 紧凑密度与 accent 双态选中在树页退役（.compact-rows 仍被构建
        # 日志面板使用）。
        self.list_box.add_css_class('sidebar-tree')
        self.list_box.add_css_class('navigation-sidebar')
        self.list_box.connect('row-activated', self.on_row_activated)
        self.list_box.connect('map', self._on_list_box_map)

        # Focus-in handler: sync keyboard selection to the cursor-follow
        # row (the one matching the editor cursor, tracked via the
        # _cursor_row attribute), so keyboard navigation starts from the
        # user's current context rather than the top of the list.
        focus_controller = Gtk.EventControllerFocus()
        focus_controller.connect('enter', self._on_list_box_focus_in)
        self.list_box.add_controller(focus_controller)

        # Tab/Shift+Tab: move focus to the editor instead of cycling
        # through the sidebar's internal widgets. This lets keyboard
        # users quickly jump between the outline and the source view.
        key_controller = Gtk.EventControllerKey()
        key_controller.connect('key-pressed', self._on_list_box_key_pressed)
        self.list_box.add_controller(key_controller)

        Gtk.Box.append(self, self.list_box)

        self.empty_state = Adw.StatusPage()
        self.empty_state.set_visible(False)
        self.empty_state.set_vexpand(True)
        self.empty_state.add_css_class('compact')
        self.empty_state.add_css_class('sidebar-empty-state')
        # Adw.StatusPage wraps its content in a Gtk.ScrolledWindow with
        # propagate-natural-height disabled, so it will happily start scrolling
        # when given a small height. Make it request its content height instead.
        scrolled = self._find_child_of_type(self.empty_state, Gtk.ScrolledWindow)
        if scrolled is not None:
            scrolled.set_propagate_natural_height(True)
        Gtk.Box.append(self, self.empty_state)

        # 签名短路：populate() 调用 populate_if_changed(signature)，若签名与
        # 上次相同则跳过 clear_rows + 重建。按键在正文（不涉及 \section /
        # \label / \todo / \input）时，四个 section 的数据完全不变，签名命中，
        # 0 个 row 变动——这是打字卡顿的主要消除点。
        # 签名中包含 id(document)，确保文档切换时即便两文档结构恰好相同也强制重建。
        self._last_signature = None
        # 过滤缓存：filter_rows 原每次按键对每个 row 调 get_title().lower()
        # （C 调用 + 新字符串分配）+ 无条件 set_visible（触发 invalidate_filter）。
        # 大文档数百行 × 每次按键 = 显著开销。优化：同查询短路；标题小写化首次
        # 计算后缓存于 row（标题构造后不变）；仅在可见性实际变化时 set_visible。
        self._last_filter_query = None
        self._last_filter_any_visible = False

    def on_row_activated(self, listbox, row):
        self.model.on_row_activated(row)

    def _on_list_box_map(self, widget):
        """When the list_box is first mapped, attempt to select the row
        that matches the cursor position (cursor-follow row)."""
        self.sync_selection_to_cursor_row()

    def _on_list_box_focus_in(self, controller):
        """When the list_box gains focus, sync the keyboard selection
        to the cursor-follow row so the user starts navigating
        from the section they're currently editing."""
        self.sync_selection_to_cursor_row()

    def sync_selection_to_cursor_row(self):
        """Select the row marked as the cursor-follow row (the row matching
        the current editor cursor position, tracked by structure.py via the
        ``_cursor_row`` attribute). Falls back to the first visible row.

        迁移自 accent css 类标记：外观统一到 Adw.Sidebar 的官方中性选中后，
        css 类不再承载"当前项"语义，改用行属性标记（无视觉副作用）。
        """
        # GTK sets the initial selection to the first row; override it
        # to follow the cursor instead.
        selected = self.list_box.get_selected_row()
        cursor_row = self._find_cursor_row()
        if cursor_row is not None and cursor_row != selected:
            self.list_box.select_row(cursor_row)
            self._ensure_row_visible(cursor_row)
        elif selected is None:
            # No cursor-follow row and nothing selected — select first visible.
            first_visible = self._get_first_visible_row()
            if first_visible is not None:
                self.list_box.select_row(first_visible)

    def _ensure_row_visible(self, row):
        '''把跟随行滚进侧栏视口（完全不可见时才滚动，避免逐行抖动）。'''
        scrolled = self.get_ancestor(Gtk.ScrolledWindow)
        if scrolled is None:
            return
        success, bounds = row.compute_bounds(self)
        if not success:
            return
        vadjustment = scrolled.get_vadjustment()
        top = bounds.get_y()
        bottom = top + bounds.get_height()
        value = vadjustment.get_value()
        page_size = vadjustment.get_page_size()
        if top < value:
            vadjustment.set_value(top)
        elif page_size > 0 and bottom > value + page_size:
            vadjustment.set_value(bottom - page_size)

    def _find_cursor_row(self):
        """Walk visible rows looking for the one marked ``_cursor_row``."""
        child = self.list_box.get_first_child()
        while child is not None:
            if isinstance(child, Adw.ActionRow) and child.get_visible():
                if getattr(child, '_cursor_row', False):
                    return child
            child = child.get_next_sibling()
        return None

    def _get_first_visible_row(self):
        """Return the first visible Adw.ActionRow, or None."""
        child = self.list_box.get_first_child()
        while child is not None:
            if isinstance(child, Adw.ActionRow) and child.get_visible():
                return child
            child = child.get_next_sibling()
        return None

    def _on_list_box_key_pressed(self, controller, keyval, keycode, state):
        """Handle Tab / Shift+Tab to move focus to the editor instead
        of cycling through internal sidebar widgets."""
        if keyval == Gdk.KEY_Tab and not (state & Gdk.ModifierType.CONTROL_MASK):
            if state & Gdk.ModifierType.SHIFT_MASK:
                self._focus_previous()
            else:
                self._focus_editor()
            return True
        return False

    def _focus_editor(self):
        """Move focus to the active document's source view."""
        source_view = self._get_source_view()
        if source_view is not None:
            source_view.grab_focus()

    def _focus_previous(self):
        """Move focus to the search entry (if visible) or the search button."""
        page = self._get_document_structure_page()
        if page is not None:
            if page.search_revealer.get_reveal_child():
                page.search_entry.grab_focus()
            else:
                page.search_button.grab_focus()

    def _get_source_view(self):
        """Get the source view from the model's data provider.

        This is the most reliable path since all models have
        data_provider.workspace which exposes the active document.
        """
        if hasattr(self, 'model') and self.model is not None:
            if hasattr(self.model, 'data_provider'):
                workspace = self.model.data_provider.workspace
                if workspace is not None:
                    doc = workspace.active_document
                    if doc is not None and hasattr(doc, 'view') and hasattr(doc.view, 'source_view'):
                        return doc.view.source_view
        # Fallback: try via the widget tree
        window = self.get_root()
        if window is not None and hasattr(window, 'workspace'):
            doc = window.workspace.active_document
            if doc is not None and hasattr(doc, 'view') and hasattr(doc.view, 'source_view'):
                return doc.view.source_view
        return None

    def _get_document_structure_page(self):
        """Walk up the widget hierarchy to find the DocumentStructurePage."""
        widget = self
        while widget is not None:
            if widget.__class__.__name__ == 'DocumentStructurePage':
                return widget
            widget = widget.get_parent()
        return None

    def set_empty_state(self, icon_name, title, description=None):
        self.empty_state.set_icon_name(icon_name)
        self.empty_state.set_title(title)
        if description is not None:
            self.empty_state.set_description(description)

    def set_empty_state_visible(self, visible):
        self.set_visible(True)
        self.list_box.set_visible(not visible)
        self.empty_state.set_visible(visible)

    def populate_if_changed(self, signature):
        '''若 signature 与上次 populate 时相同，返回 False（调用方应跳过重建）；
        否则记录并返回 True（调用方继续重建）。首次调用必返回 True。'''
        if signature == self._last_signature:
            return False
        self._last_signature = signature
        return True

    def clear_rows(self):
        self._last_signature = None
        # 行已全部移除，缓存的过滤状态失效：新行无 _filter_visible / _filter_*_lower
        # 属性，下次 filter_rows 必须重新计算。置 None 使同查询短路失效。
        self._last_filter_query = None
        # 清除当前选择，避免指向已销毁的行。
        self.list_box.unselect_all()
        # Gtk.ListBox.remove_all（GTK 4.6+）内部批量释放，替代原手动
        # get_first_child + remove 循环（n 次 remove 各 O(n) → O(n²)）。
        self.list_box.remove_all()

    def append_row(self, row):
        self.list_box.append(row)

    def filter_rows(self, query):
        query = query.lower() if query else ''
        # 同查询短路：去抖合并后常以相同 query 重复调用（如仅滚动触发），且
        # 行集未变时结果必然一致，直接返回上次结果，零 set_visible 调用。
        if query == self._last_filter_query:
            return self._last_filter_any_visible
        self._last_filter_query = query

        any_visible = False
        child = self.list_box.get_first_child()
        while child is not None:
            if isinstance(child, Adw.ActionRow):
                # 标题/副标题在 make_row 后不变，首次计算小写化并缓存于 row，
                # 避免每次按键对每行调 get_title()（C 调用）+ .lower()（新分配）。
                #
                # 过滤必须用**原文**：Adw.ActionRow.set_title 解析 Pango markup，
                # get_title() 返回的是转义串（"A &amp; B"），拿它比对会让标题里
                # 带 & / < / > 的章节永远搜不到，搜 "amp" 反而误命中。
                # _title_text 是 structure_viewgtk.make_row 保存的原文。
                title_text = getattr(child, '_title_text', None)
                if title_text is None:
                    title_text = child.get_title() or ''
                title_lower = getattr(child, '_filter_title_lower', None)
                if title_lower is None:
                    title_lower = title_text.lower()
                    child._filter_title_lower = title_lower
                subtitle_lower = getattr(child, '_filter_subtitle_lower', None)
                if subtitle_lower is None:
                    subtitle_lower = (child.get_subtitle() or '').lower()
                    child._filter_subtitle_lower = subtitle_lower
                match = not query or query in title_lower or query in subtitle_lower
                # 仅在可见性实际变化时 set_visible：ListBox 每次可见性变更都
                # 触发 invalidate_filter + 布局重排，重复设置同值是纯开销。
                if getattr(child, '_filter_visible', None) != match:
                    child.set_visible(match)
                    child._filter_visible = match
                # 搜索命中高亮：匹配子串加粗（Pango markup）。query 为空时
                # 还原纯文本，清除此前的高亮。
                self._highlight_row(child, query, title_lower, subtitle_lower)
                if match:
                    any_visible = True
            child = child.get_next_sibling()
        self._last_filter_any_visible = any_visible

        # If the currently selected row became invisible, select the
        # next visible row to keep keyboard navigation functional.
        selected = self.list_box.get_selected_row()
        if selected is not None and not selected.get_visible():
            new_selected = self._find_next_visible_row(selected)
            if new_selected is not None:
                self.list_box.select_row(new_selected)
            else:
                self.list_box.unselect_all()
        return any_visible

    def _find_next_visible_row(self, row):
        """Find the next visible row after the given row (or the first visible row)."""
        child = self.list_box.get_first_child()
        found = False
        while child is not None:
            if isinstance(child, Adw.ActionRow):
                if found and child.get_visible():
                    return child
                if child is row:
                    found = True
            child = child.get_next_sibling()
        # If we didn't find a next visible row, try the first visible row
        return self._get_first_visible_row()

    def _highlight_row(self, row, query, title_lower, subtitle_lower):
        '''Bold the matched substring of a row's title/subtitle via Pango markup.

        Adw.ActionRow.set_title() 解析 Pango markup（gtk-pitfalls §4.8），所以
        行标题是**转义后**的字符串；这里必须回到 ``_title_text`` 原文再重新拼
        markup，否则同一次转义会被叠加两次。'''
        title_text = getattr(row, '_title_text', None)
        if title_text is None:
            title_text = row.get_title() or ''
        title_label = getattr(row, '_title_label', None)
        subtitle_label = getattr(row, '_subtitle_label', None)
        subtitle_text = row.get_subtitle() or ''

        if not query:
            if title_label is not None:
                title_label.set_text(title_text)
            if subtitle_label is not None and subtitle_text:
                subtitle_label.set_text(subtitle_text)
            return

        if query in title_lower and title_label is not None:
            title_label.set_markup(highlight(title_text, query))
            if subtitle_label is not None and subtitle_text:
                subtitle_label.set_markup(escape_markup(subtitle_text))
        elif subtitle_lower and query in subtitle_lower and subtitle_label is not None:
            subtitle_label.set_markup(highlight(subtitle_text, query))
            if title_label is not None:
                title_label.set_markup(escape_markup(title_text))
        else:
            if title_label is not None:
                title_label.set_markup(escape_markup(title_text))
            if subtitle_label is not None and subtitle_text:
                subtitle_label.set_markup(escape_markup(subtitle_text))

    def _capture_row_labels(self, row, text):
        '''Capture the title and subtitle Gtk.Label widgets of an Adw.ActionRow.

        Adw.ActionRow has no public API to fetch these labels, and set_title()
        only accepts plain text, so we locate them by walking the widget tree.
        The subtitle label is the title label's sibling inside the same
        (header) container, which avoids mistaking prefix widgets' labels.'''
        labels = []
        def collect(w):
            if isinstance(w, Gtk.Label):
                labels.append(w)
            c = w.get_first_child()
            while c is not None:
                collect(c)
                c = c.get_next_sibling()
        collect(row)
        row._title_label = None
        row._subtitle_label = None
        for label in labels:
            if label.get_text() == text:
                row._title_label = label
                break
        if row._title_label is not None:
            parent = row._title_label.get_parent()
            if parent is not None:
                sib = parent.get_first_child()
                while sib is not None:
                    if sib is not row._title_label and isinstance(sib, Gtk.Label):
                        row._subtitle_label = sib
                        break
                    sib = sib.get_next_sibling()

    def _find_child_of_type(self, widget, type_):
        if isinstance(widget, type_):
            return widget
        child = widget.get_first_child()
        while child is not None:
            found = self._find_child_of_type(child, type_)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None
