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
gi.require_version('GtkSource', '5')
from gi.repository import GLib
from gi.repository import GtkSource

import setzer.document.search.search_viewgtk as search_view
from setzer.helpers import toast
from setzer.helpers.observable import Observable
from setzer.dialogs.dialog_locator import DialogLocator
from setzer.app.color_manager import ColorManager
from setzer.app.service_locator import ServiceLocator


class Search(Observable):

    # 应用级持久化的匹配选项键（settings 的 preferences 节）。顺序与查找栏里
    # 三个开关 + ⋮ 菜单「保留大小写」一一对应；「在选区中搜索」不在其中——它
    # 绑定某个文档的一次性选区，跨标签恢复只会指向无关文本。
    MATCH_OPTION_KEYS = ('search_match_case', 'search_regex',
                         'search_whole_word', 'search_preserve_case')

    def __init__(self, document, document_view):
        Observable.__init__(self)

        self.view = search_view.SearchBar()
        self.search_bar_mode = None
        self.settings = ServiceLocator.get_settings()
        # 程序化拨匹配开关时压掉回写与重跑（见 on_settings_changed）。先于信号
        # 连接初始化，保证任何回调读到它都不会 AttributeError。
        self._syncing_match_options = False

        self.document_view = document_view
        self.document = document
        self.document_view.vbox.append(self.view)
        # 收起的搜索栏仍会按整条查找行的最小宽度参与布局：GtkSearchBar 内部
        # 只在竖直方向收起 Revealer，水平方向的最小宽度照常上报，并进入编辑器
        # 列（Gtk.Box 横向 min 取各可见子控件的 min）。而 Adw.OverlaySplitView
        # 给侧栏分配宽度时用「总宽 − 内容最小宽」封顶，于是预览侧栏会被压得
        # 窄于设置里的占比（1200px 级窗口下约 39%，设置是 50%）。因此搜索栏
        # 收起时隐藏整个控件，让它的最小宽度归零；打开前再显示回来。
        self.view.set_visible(False)
        self._search_view_hide_timeout_id = None

        self.search_settings = GtkSource.SearchSettings()
        # 普通搜索的绕回由本类显式处理；范围收集也依赖 forward() 在到达
        # buffer 末尾后停止，而不是自动绕回已收集过的匹配。
        self.search_settings.set_wrap_around(False)
        self.search_context = GtkSource.SearchContext.new(self.document.source_buffer, self.search_settings)
        self.search_context.set_highlight(True)

        # occurrences-count 由 GtkSource 异步计算：在大文档上首次 set_search_text
        # 后会返回 -1（仍在扫描）。原实现用 `while get_occurrences_count() == -1:
        # forward()` 强制同步扫描整本 buffer，对 50K+ 行的论文每次按键都阻塞
        # 主线程数百毫秒。改为监听 notify::occurrences-count，让 GtkSource 后台
        # 扫描完成时回调刷新计数器，主线程零阻塞。
        self.search_context.connect('notify::occurrences-count', self.on_occurrences_count_changed)
        # 缓存当前选中匹配的序号：on_search_next_match 用 occurrence_position
        # 计算 match_no，但 total 可能此时仍为 -1（异步未完成）。缓存 match_no
        # 等 total 就绪时一并显示。
        self._pending_match_no = None

        self._find_entry_changed_handler = self.view.entry.connect('changed', self.on_search_entry_changed)
        self.view.entry.connect('stop-search', self.on_search_stop)
        self.view.entry.connect('next-match', lambda entry: self.on_search_next_match(entry, record_history=True))
        self.view.entry.connect('previous-match', lambda entry: self.on_search_previous_match(entry, record_history=True))
        self.view.entry.connect('activate', self.on_search_entry_activate)
        self.view.close_button.connect('clicked', self.on_search_close_button_click)
        self.view.next_button.connect('clicked', self.on_search_next_button_click)
        self.view.prev_button.connect('clicked', self.on_search_prev_button_click)
        self.view.replace_button.connect('clicked', self.on_replace_button_click)
        self.view.replace_all_button.connect('clicked', self.on_replace_all_button_click)
        self.view.case_toggle.connect('toggled', self.on_match_option_toggled)
        self.view.regex_toggle.connect('toggled', self.on_match_option_toggled)
        self.view.word_toggle.connect('toggled', self.on_match_option_toggled)
        # 匹配选项是应用级偏好：按上次的使用情况拨好开关再开始找文档。
        self._restore_match_options()

        # 保留大小写只影响替换文本，不参与搜索扫描；_apply_preserve_case 直接读
        # action 状态即可。不要把它接到 on_match_option_toggled：notify::state
        # 会传 (action, pspec) 两个参数，与该 handler 的单参数签名不匹配。
        self._preserve_case_handler = self.view.preserve_case_action.connect(
            'notify::state', self.on_preserve_case_state_changed)
        # 每文档一份 Search，各自的开关要跟随其他标签页的改动，所以订阅全局设置。
        self.settings.connect('settings_changed', self.on_settings_changed)
        self._replace_mode_handler = self.view.replace_mode_button.connect('toggled', self.on_replace_mode_toggled)
        self._selection_action_handler = self.view.selection_action.connect('notify::state', self.on_selection_state_changed)

        # 选区作用域用 GtkTextMark 保存，而不是 (start, end) offset 快照：
        # 用户编辑、替换后 mark 会自动随文本移动，不会出现"替换变长后越界"
        # 或"替换变短后把选区外内容算进来"。
        self._search_in_selection = False
        self._scope_start_mark = None
        self._scope_end_mark = None
        # 打开查找栏时先捕获一次选区。search_entry_grab_focus 随后会用选区文字
        # 覆盖编辑器选区，若不先留一份，用户根本没机会勾「在选区中搜索」。
        self._pending_scope_start_mark = None
        self._pending_scope_end_mark = None
        # 在选区中搜索时计数取 _scope_matches 的长度（GtkSource 的
        # occurrences-count 是整篇 buffer 的）。匹配列表同时用于高亮和前后
        # 导航；搜索词、作用域或文本变化时失效。
        self._scope_matches = None
        self._scope_current_index = -1
        self._scope_current_match = None
        self._scope_resume_offset = None
        self._scope_refresh_idle_id = None
        # 代码里 select_range 也会移动光标，不能让这些程序化选区覆盖用户选中的
        # 作用域；替换循环期间同样屏蔽。
        self._suppress_scope_capture = False
        # 只有在查找栏从关闭变为打开时才用编辑器选区填充搜索词。查找栏已经
        # 打开时再按 Ctrl+F 默认只应聚焦/全选输入框，不能把用户刚输入的词
        # 覆盖掉；显式再次唤起（start-search / start-search-and-replace，
        # reseed_if_open=True）例外——此时若编辑器有新的选区，按 VSCode
        # 口径用它重新取词。
        self._seed_search_from_selection = True

        # 作用域模式不能用 select_range() 逐条选中结果，否则会毁掉用户原来的
        # 选区并移动光标。普通匹配与当前匹配分别用独立 tag 标出。
        self._scope_match_tag = None
        self._scope_current_tag = None
        self._ensure_scope_highlight_tags()
        self._scope_style_handler_id = self.document.source_buffer.connect(
            'notify::style-scheme', self._on_scope_style_scheme_changed)
        self._scope_changed_handler_id = self.document.source_buffer.connect(
            'changed', self._on_scope_buffer_changed)
        # cursor-position 只在 insert 移动时通知；仅改变 selection-bound 的
        # 拖选不会触发它。直接监听 mark-set 才能覆盖反向选择和光标折叠。
        self._mark_set_handler_id = self.document.source_buffer.connect(
            'mark-set', self._on_buffer_mark_set)

        # 查找历史 popup：条目选择/删除/显示前填充信号。弹窗本身由视图内
        # ⋮ 菜单的 history action 触发（find_history_button 已移除），此处只挂数据信号。
        find_popup = self.view.find_history_popup
        find_popup.connect('item-selected', self._on_find_history_selected)
        find_popup.connect('item-deleted', self._on_find_history_deleted)
        find_popup.connect('show', self._on_find_history_show)

        replace_popup = self.view.replace_history_popup
        replace_popup.connect('item-selected', self._on_replace_history_selected)
        replace_popup.connect('item-deleted', self._on_replace_history_deleted)
        replace_popup.connect('show', self._on_replace_history_show)

    # --- Selection scope ---

    def _ensure_scope_highlight_tags(self):
        if self._scope_match_tag is None:
            self._scope_match_tag = self.document.source_buffer.create_tag(None)
        if self._scope_current_tag is None:
            self._scope_current_tag = self.document.source_buffer.create_tag(None)
        self._apply_scope_highlight_styles()

    def _apply_scope_highlight_styles(self):
        '''复用 GtkSourceView 的搜索配色，不另造固定颜色。'''
        buffer = self.document.source_buffer
        scheme = buffer.get_style_scheme()
        match_style = scheme.get_style('search-match') if scheme is not None else None
        current_style = (scheme.get_style('current-search-match')
                         if scheme is not None else None)
        if match_style is not None:
            match_style.apply(self._scope_match_tag)
        if current_style is not None:
            current_style.apply(self._scope_current_tag)
        else:
            # 外部方案可能没有 current-search-match。当前项复用选中态的强调
            # 底色，与普通匹配区分；不改动编辑器的实际 selection tag。
            accent = ColorManager.get_ui_color_copy('setzer_accent_selected')
            self._scope_current_tag.set_property('background-rgba', accent)
        table = buffer.get_tag_table()
        self._scope_match_tag.set_priority(table.get_size() - 1)
        self._scope_current_tag.set_priority(table.get_size() - 1)

    def _on_scope_style_scheme_changed(self, *_args):
        # GtkSourceStyle.apply 只设置方案中显式存在的属性。换用缺少
        # current-search-match 的方案时，旧方案的 foreground / bold 等不能
        # 残留在同一个 tag 上，因此直接重建两个匿名 tag。
        index = self._scope_current_index
        self._clear_scope_match_highlights()
        table = self.document.source_buffer.get_tag_table()
        for tag in (self._scope_match_tag, self._scope_current_tag):
            table.remove(tag)
        self._scope_match_tag = None
        self._scope_current_tag = None
        self._ensure_scope_highlight_tags()
        if self._scope_matches:
            self._render_scope_matches(self._scope_matches)
            if 0 <= index < len(self._scope_matches):
                self._show_scope_current_match(index)

    def _clear_scope_match_highlights(self):
        buffer = self.document.source_buffer
        for tag in (self._scope_match_tag, self._scope_current_tag):
            if tag is not None:
                buffer.remove_tag(tag, buffer.get_start_iter(), buffer.get_end_iter())
        self._scope_current_match = None

    def _clear_scope_current_match(self):
        '''用户接管光标后取消“当前结果”，但保留范围内的全部匹配高亮。'''
        self._scope_current_index = -1
        self._scope_current_match = None
        if self._scope_current_tag is not None:
            buffer = self.document.source_buffer
            buffer.remove_tag(
                self._scope_current_tag,
                buffer.get_start_iter(), buffer.get_end_iter())

    def _invalidate_scope_matches(self, schedule_refresh=False):
        self._scope_matches = None
        self._scope_current_index = -1
        self._scope_current_match = None
        self._clear_scope_match_highlights()
        if schedule_refresh and self._search_in_selection and self.search_bar_mode is not None:
            if self._scope_refresh_idle_id is None:
                self._scope_refresh_idle_id = GLib.idle_add(
                    self._refresh_scope_after_buffer_change)

    def _on_scope_buffer_changed(self, _buffer):
        if not self._search_in_selection:
            return
        if self._suppress_scope_capture:
            # 倒序替换会对每个匹配发一次 changed。此时保留旧 tag，等替换点击
            # 流程结束后统一清理/重建，避免每替换一项都扫描整个 buffer。
            self._scope_matches = None
            self._scope_current_index = -1
            self._scope_current_match = None
            return
        self._invalidate_scope_matches(schedule_refresh=True)

    def _refresh_scope_after_buffer_change(self):
        self._scope_refresh_idle_id = None
        if not self._search_in_selection or self.search_bar_mode is None:
            return False
        # 单项/全部替换后，点击处理函数已经同步重建匹配列表。此时不能再把
        # 当前项重置到第一项；用户真实编辑后的失效列表则为 None，需要重建。
        if self._scope_matches is not None:
            return False
        if not self.view.entry.get_text():
            self._clear_scope_match_highlights()
            return False
        # 正则错误信息由搜索词校验路径维护；文档变化后沿用同一展示，不要用
        # “No Matches”覆盖具体的正则语法错误。
        regex_error = self.search_context.get_regex_error()
        if regex_error is not None:
            self.on_search_entry_changed(self.view.entry)
            return False
        matches = self._get_scope_matches()
        if matches is None:
            self._show_invalid_scope()
        elif not matches:
            self._show_no_scope_matches()
        else:
            # 用户正在编辑器中输入/撤销时，只刷新范围高亮和总数。不能像
            # “修改搜索词”那样自动跳到第一条，否则视图会被拉离光标。
            self._clear_scope_current_match()
            self.set_match_counter(-1, len(matches))
            self.view.replace_all_button.set_sensitive(True)
            self.update_replace_button()
        return False

    def _cancel_scope_refresh(self):
        if self._scope_refresh_idle_id is not None:
            GLib.source_remove(self._scope_refresh_idle_id)
            self._scope_refresh_idle_id = None

    def _restore_pending_editor_selection(self):
        '''打开查找栏后输入框会抢走选区；勾选作用域时恢复用户原来的选区。

        恢复只移动 insert / selection_bound，不改变作用域边界 marks。随后
        光标事件只更新 pending 副本；active 作用域不会被它覆盖。
        '''
        offsets = self._scope_offsets()
        if offsets is None:
            offsets = self._pending_scope_offsets()
        if offsets is None:
            return
        buffer = self.document.source_buffer
        start = buffer.get_iter_at_offset(offsets[0])
        end = buffer.get_iter_at_offset(offsets[1])
        previous_suppress = self._suppress_scope_capture
        self._suppress_scope_capture = True
        try:
            buffer.select_range(start, end)
        finally:
            self._suppress_scope_capture = previous_suppress

    def _delete_active_scope_marks(self):
        buffer = self.document.source_buffer
        for mark in (self._scope_start_mark, self._scope_end_mark):
            if mark is not None and not mark.get_deleted():
                buffer.delete_mark(mark)
        self._scope_start_mark = None
        self._scope_end_mark = None

    def _delete_pending_scope_marks(self):
        buffer = self.document.source_buffer
        for mark in (self._pending_scope_start_mark, self._pending_scope_end_mark):
            if mark is not None and not mark.get_deleted():
                buffer.delete_mark(mark)
        self._pending_scope_start_mark = None
        self._pending_scope_end_mark = None

    def _delete_all_scope_marks(self):
        self._delete_active_scope_marks()
        self._delete_pending_scope_marks()

    def _mark_offsets(self, start_mark, end_mark):
        '''返回一对 mark 的当前 offset；mark 已删除或坍缩为空区间时返回 None。'''
        if start_mark is None or end_mark is None:
            return None
        if start_mark.get_deleted() or end_mark.get_deleted():
            return None
        buffer = self.document.source_buffer
        start_offset = buffer.get_iter_at_mark(start_mark).get_offset()
        end_offset = buffer.get_iter_at_mark(end_mark).get_offset()
        if start_offset >= end_offset:
            return None
        return (start_offset, end_offset)

    def _scope_offsets(self):
        if not self._search_in_selection:
            return None
        return self._mark_offsets(self._scope_start_mark, self._scope_end_mark)

    def _pending_scope_offsets(self):
        return self._mark_offsets(self._pending_scope_start_mark,
                                  self._pending_scope_end_mark)

    def _create_scope_marks(self, start_iter, end_iter):
        buffer = self.document.source_buffer
        # start 左重力、end 右重力：恰在边界插入的文本归入作用域，和
        # GtkTextBuffer 选区对边界插入的处理一致。
        start_mark = buffer.create_mark(None, start_iter, True)
        end_mark = buffer.create_mark(None, end_iter, False)
        return (start_mark, end_mark)

    def _update_pending_scope_from_selection(self):
        '''把当前编辑器选区记成待用作用域（不立即启用）。'''
        buffer = self.document.source_buffer
        # get_selection_bounds() 在无选区时返回空元组而非 2 元组；
        # get_has_selection() 与它之间可能出现瞬时不一致，直接按返回值判定。
        bounds = buffer.get_selection_bounds()
        if len(bounds) != 2:
            self._delete_pending_scope_marks()
            return False
        start, end = bounds
        if start.get_offset() >= end.get_offset():
            self._delete_pending_scope_marks()
            return False
        if (self._pending_scope_start_mark is not None
                and not self._pending_scope_start_mark.get_deleted()
                and self._pending_scope_end_mark is not None
                and not self._pending_scope_end_mark.get_deleted()):
            buffer.move_mark(self._pending_scope_start_mark, start)
            buffer.move_mark(self._pending_scope_end_mark, end)
        else:
            self._delete_pending_scope_marks()
            (self._pending_scope_start_mark,
             self._pending_scope_end_mark) = self._create_scope_marks(start, end)
        return True

    def _capture_pending_scope(self):
        '''打开查找栏时先留住选区，避免随后填入搜索词时把选区冲掉。'''
        self._delete_pending_scope_marks()
        self._update_pending_scope_from_selection()

    def _activate_scope(self):
        buffer = self.document.source_buffer
        if self._pending_scope_offsets() is not None:
            self._delete_active_scope_marks()
            self._scope_start_mark = self._pending_scope_start_mark
            self._scope_end_mark = self._pending_scope_end_mark
            self._pending_scope_start_mark = None
            self._pending_scope_end_mark = None
        elif buffer.get_has_selection():
            bounds = buffer.get_selection_bounds()
            if len(bounds) != 2:
                return False
            start, end = bounds
            if start.get_offset() >= end.get_offset():
                return False
            self._delete_active_scope_marks()
            self._scope_start_mark, self._scope_end_mark = self._create_scope_marks(start, end)
        else:
            return False
        self._search_in_selection = True
        self._scope_matches = None
        self._scope_current_index = -1
        self._scope_resume_offset = None
        # 焦点进入查找框时编辑器选区可能暂时不可见，但 insert / bound 通常
        # 仍保留。显式恢复可确保用户始终看得到正在搜索的原始范围。
        self._restore_pending_editor_selection()
        self.search_context.set_highlight(False)
        self.view.set_replace_all_scope(True)
        return True

    def _auto_scope_requested(self):
        '''读取「打开查找栏时自动限定选区」策略（never / always / multiline）。'''
        mode = self.settings.get_value('preferences', 'auto_find_in_selection')
        if mode not in ('always', 'multiline'):
            return False
        offsets = self._pending_scope_offsets()
        if offsets is None:
            return False
        if mode == 'multiline':
            buffer = self.document.source_buffer
            start_iter = buffer.get_iter_at_offset(offsets[0])
            end_iter = buffer.get_iter_at_offset(offsets[1])
            if start_iter.get_line() == end_iter.get_line():
                return False
        return True

    def _apply_auto_scope(self):
        if not self._auto_scope_requested():
            return False
        if not self._activate_scope():
            return False
        # 用 handler_block 直接同步勾选状态：idle 里的 fill-from-selection
        # 还没执行，此处若走 notify 回调会拿旧搜索词先跑一遍。
        action = self.view.selection_action
        action.handler_block(self._selection_action_handler)
        action.set_state(GLib.Variant.new_boolean(True))
        action.handler_unblock(self._selection_action_handler)
        return True

    def _release_scope(self, keep_as_pending=True):
        '''停用作用域；编辑器选区仍在时保留为 pending，方便再次勾选。'''
        if (keep_as_pending and self.document.source_buffer.get_has_selection()
                and self._pending_scope_start_mark is None
                and self._pending_scope_end_mark is None
                and self._scope_start_mark is not None):
            self._pending_scope_start_mark = self._scope_start_mark
            self._pending_scope_end_mark = self._scope_end_mark
            self._scope_start_mark = None
            self._scope_end_mark = None
        else:
            self._delete_active_scope_marks()
        self._search_in_selection = False
        self._scope_matches = None
        self._scope_current_index = -1
        self._scope_resume_offset = None
        self._clear_scope_match_highlights()
        self.search_context.set_highlight(True)
        self.view.set_replace_all_scope(False)

    # --- History handling ---

    def _add_find_history(self, text):
        """Add a search term to history (called on user-initiated search)."""
        self.settings.add_to_search_history('find', text)

    def _add_replace_history(self, text):
        """Add a replacement term to history (called on replace)."""
        self.settings.add_to_search_history('replace', text)

    def _set_entry_text_blocked(self, entry, text, handler_id):
        """Set entry text while blocking the given signal handler.

        Prevents a programmatic text change (e.g. from picking a history
        item) from running the search twice, since the caller re-runs it
        explicitly afterwards.
        """
        entry.handler_block(handler_id)
        entry.set_text(text)
        entry.handler_unblock(handler_id)

    def _on_find_history_show(self, popup):
        """Populate the find-history popup when it's about to be shown."""
        items = self.settings.get_search_history('find')
        popup.populate(items, on_clear=self._clear_find_history)

    def _on_replace_history_show(self, popup):
        """Populate the replace-history popup when it's about to be shown."""
        items = self.settings.get_search_history('replace')
        popup.populate(items, on_clear=self._clear_replace_history)

    def _clear_find_history(self):
        """Clear all search history (called from popup's Clear button)."""
        self.settings.clear_search_history('find')

    def _clear_replace_history(self):
        """Clear all replace history (called from popup's Clear button)."""
        self.settings.clear_search_history('replace')

    def _on_find_history_selected(self, popup, text):
        """Handle selecting an item from find history: set search text."""
        self._set_entry_text_blocked(self.view.entry, text, self._find_entry_changed_handler)
        self.on_search_entry_changed(self.view.entry)

    def _on_replace_history_selected(self, popup, text):
        """Handle selecting an item from replace history: set replace text."""
        self.view.replace_entry.set_text(text)
        self.update_replace_button()

    def _on_find_history_deleted(self, popup, text):
        """Handle deleting a single item from find history."""
        history = self.settings.get_search_history('find')
        if text in history:
            history.remove(text)
        self.settings.set_value('search_history', 'find', history)

    def _on_replace_history_deleted(self, popup, text):
        """Handle deleting a single item from replace history."""
        history = self.settings.get_search_history('replace')
        if text in history:
            history.remove(text)
        self.settings.set_value('search_history', 'replace', history)

    def _on_buffer_mark_set(self, buffer, location, mark):
        if mark not in (buffer.get_insert(), buffer.get_selection_bound()):
            return
        self.on_selection_might_have_changed(self.document)

    def on_selection_might_have_changed(self, document=None):
        # 搜索栏关闭时它的按钮不可见，也不能被光标事件重新启用。长文档中
        # 每次光标移动都做 SearchContext 匹配探测和 selection action 更新，
        # 对普通编辑是纯浪费；打开/输入搜索时会走各自的刷新路径。
        if self.search_bar_mode is None:
            return
        if not self._suppress_scope_capture:
            if self._search_in_selection:
                # 活动 scope marks 固定不变。只有真正的用户选区变化才更新
                # pending 并撤销旧“当前项”；进入作用域时恢复原选区由
                # _suppress_scope_capture 屏蔽，不能复制出第二份 pending。
                self._update_pending_scope_from_selection()
                self._clear_scope_current_match()
                if self._scope_matches:
                    self.set_match_counter(-1, len(self._scope_matches))
            else:
                self._update_pending_scope_from_selection()
        self.update_replace_button()
        self.update_selection_toggle_sensitivity()

    def on_match_option_toggled(self, toggle_button=None):
        '''Apply case / regex / whole-word flags to GtkSource.SearchSettings
        and re-run the current search so the highlights and counter update.

        同时把三项写进全局设置（应用级偏好，跨标签页与跨重启共享）。
        '''
        # 程序化拨控件（构造读回、别处开关的广播回灌）都带着守卫进来：那些路径
        # 自己已经写好 SearchSettings，并由 on_settings_changed 决定要不要重跑。
        # 这里若照跑，收起的查找栏会被别的标签页拉去跳首个匹配。
        if self._syncing_match_options:
            return
        self._apply_match_option_flags()
        for key, toggle in (('search_match_case', self.view.case_toggle),
                            ('search_regex', self.view.regex_toggle),
                            ('search_whole_word', self.view.word_toggle)):
            self._persist_match_option(key, toggle.get_active())
        # 重新执行当前搜索（若搜索框非空），刷新高亮与计数。
        self.on_search_entry_changed(self.view.entry)

    def _apply_match_option_flags(self):
        '''把三个开关的当前状态推给本文档的 GtkSource.SearchSettings。'''
        self.search_settings.set_case_sensitive(self.view.case_toggle.get_active())
        self.search_settings.set_regex_enabled(self.view.regex_toggle.get_active())
        self.search_settings.set_at_word_boundaries(self.view.word_toggle.get_active())

    def _get_match_option_state(self, key):
        if key == 'search_match_case':
            return self.view.case_toggle.get_active()
        if key == 'search_regex':
            return self.view.regex_toggle.get_active()
        if key == 'search_whole_word':
            return self.view.word_toggle.get_active()
        return self.view.preserve_case_action.get_state().get_boolean()

    def _set_match_option_state(self, key, value):
        '''按设置值拨控件；bool() 兜住手改 settings.json 写进的非布尔值。

        守卫可嵌套：保存上一层的值再恢复，避免内层调用提前放开回写。
        '''
        value = bool(value)
        previous = self._syncing_match_options
        self._syncing_match_options = True
        try:
            if key == 'search_preserve_case':
                self.view.preserve_case_action.set_state(GLib.Variant.new_boolean(value))
            elif key == 'search_match_case':
                self.view.case_toggle.set_active(value)
            elif key == 'search_regex':
                self.view.regex_toggle.set_active(value)
            elif key == 'search_whole_word':
                self.view.word_toggle.set_active(value)
        finally:
            self._syncing_match_options = previous

    def _restore_match_options(self):
        '''把全局设置里的四个开关回灌到本文档，返回是否需要重跑当前搜索。

        值相同的键不重拨、也不重设 SearchSettings（`set_active` 同值不发信号，
        重设一遍纯属白扫 buffer）；发起方自己的写盘广播回来时正是这种情况。
        新建文档时控件与设置同为默认值，跳过同样正确。

        只有「区分大小写 / 正则 / 整词」会改变命中集合，才返回 True 让调用方
        重跑；「保留大小写」只影响替换文本，别的标签页拨它时不该把本文档的
        查找位置拉回首个匹配（与 on_preserve_case_state_changed 的口径一致）。
        '''
        changed = False
        rescans = False
        for key in self.MATCH_OPTION_KEYS:
            value = bool(self.settings.get_value('preferences', key))
            if self._get_match_option_state(key) != value:
                self._set_match_option_state(key, value)
                changed = True
                if key != 'search_preserve_case':
                    rescans = True
        if not changed:
            return False
        self._apply_match_option_flags()
        return (rescans and self.search_bar_mode is not None
                and bool(self.view.entry.get_text()))

    def _persist_match_option(self, key, value):
        '''只在值真的变了时写设置：同步链路里常会拿旧值再确认一遍。'''
        if self.settings.get_value('preferences', key) != value:
            self.settings.set_value('preferences', key, value)

    def on_preserve_case_state_changed(self, action, gparam=None):
        '''⋮ 菜单勾选「保留大小写」：只写设置，不重跑搜索。

        它只影响替换文本的大小写映射，命中集合不变。
        '''
        if not self._syncing_match_options:
            self._persist_match_option('search_preserve_case',
                                       action.get_state().get_boolean())

    def on_settings_changed(self, settings, parameter):
        '''全局匹配选项变化（别的标签页拨的，或偏好重置/导入整节改写）。

        一律以设置为准回灌，不信广播携带的单键值：`reset_preferences` 发的是
        (preferences, None, None)，此时只有 data 里是新默认。回灌只在本文档查找
        栏开着且有搜索词时才重跑搜索——on_search_entry_changed 会跳到首个匹配并
        滚动视图，收起的查找栏不该被别人的开关拉走阅读位置。
        '''
        section, item, _value = parameter
        if section != 'preferences':
            return
        if item is not None and item not in self.MATCH_OPTION_KEYS:
            return
        if self._restore_match_options():
            self.on_search_entry_changed(self.view.entry)

    def on_selection_state_changed(self, action=None, gparam=None):
        '''⋮ 菜单「在选区中搜索」勾选项变化。

        勾上时优先使用打开查找栏时捕获的选区；若没有 pending 选区（用户是
        打开后才框选的），再退回到当前编辑器选区。取消勾选只停用作用域，
        边界转为 pending，方便再次勾选。
        '''
        if action.get_state().get_boolean():
            if not self._activate_scope():
                # 没有可用选区：回退状态。set_state 会再触发一次 notify，
                # 第二次进来 state 已为 False，不会递归。
                self._search_in_selection = False
                action.set_state(GLib.Variant.new_boolean(False))
                return
        else:
            self._release_scope(keep_as_pending=True)
        self._pending_match_no = None
        self._scope_resume_offset = None
        self.on_search_entry_changed(self.view.entry)
        self.update_selection_toggle_sensitivity()

    def on_replace_mode_toggled(self, toggle_button=None):
        '''第一行左侧「搜索/替换」切换按钮：active 时展开 replace 行，inactive 时
        回到纯搜索模式。'''
        if toggle_button.get_active():
            self.set_mode_replace()
        else:
            self.set_mode_search()

    def update_selection_toggle_sensitivity(self):
        '''维护选区菜单项；作用域固定后不随光标移动改变。

        mark 因全文重载等原因失效时只清空匹配和替换状态，菜单仍保持勾选。
        若在这里自动取消，Replace All 会静默变成全文替换。用户可显式取消
        勾选，或重新框选后通过菜单启用新作用域。
        '''
        if self._search_in_selection and self._scope_offsets() is None:
            self._scope_matches = None
            self._scope_current_index = -1
            self._clear_scope_match_highlights()
            self.set_match_counter(-1, 0)
            self.view.replace_all_button.set_sensitive(False)
            self.update_replace_button()
        available = (self._search_in_selection
                     or self._pending_scope_offsets() is not None
                     or self.document.source_buffer.get_has_selection())
        self.view.selection_action.set_enabled(available)

    def on_search_close_button_click(self, button_object=None):
        self.on_search_stop()

    def on_search_next_button_click(self, button_object=None):
        self.on_search_next_match(record_history=True)
        
    def on_search_prev_button_click(self, button_object=None):
        self.on_search_previous_match(record_history=True)
        
    def on_replace_button_click(self, button_object=None):
        replacement = self.view.replace_entry.get_text()
        current = self._current_replace_match()
        if current is not None:
            start, end = current
            old_start_offset = start.get_offset()
            was_zero_length = old_start_offset == end.get_offset()
            matched_text = start.get_text(end)
            previous_suppress = self._suppress_scope_capture
            self._suppress_scope_capture = True
            replaced = False
            try:
                replaced = self.search_context.replace(
                    start, end, self._apply_preserve_case(matched_text, replacement), -1)
                if replaced and self._search_in_selection:
                    # replace() 会把两个 iter 重验证到替换文本边界；从新文本
                    # 末尾继续，替换词本身再次命中时不会立刻被重复替换。
                    self._scope_resume_offset = end.get_offset()
                    if was_zero_length and not replacement:
                        # 删除空匹配不会移动 iter；前进一个字符，避免下一项
                        # 永远停在刚替换的同一位置。
                        self._scope_resume_offset += 1
            finally:
                self._suppress_scope_capture = previous_suppress
            if not replaced:
                self.on_search_entry_changed(self.view.entry)
                return
            self._add_replace_history(replacement)
            if self._search_in_selection:
                self.on_search_entry_changed(
                    self.view.entry, preserve_scope_position=True)
            else:
                self.on_search_next_match()
            self.update_replace_button()

    def on_replace_all_button_click(self, button_object=None):
        original = self.view.entry.get_text()
        replacement = self.view.replace_entry.get_text()
        if replacement:
            self._add_replace_history(replacement)

        if self._search_in_selection:
            # 选区模式：GtkSource.SearchContext 没有选区范围的 replace_all。
            # 先收集范围内的匹配（dry-run，零长度匹配也显式前进），再倒序替换，
            # 这样替换文本长度变化不会移动后续匹配的 offset，也不会把选区外
            # 的匹配误算进来。
            if self._scope_offsets() is None:
                self._show_invalid_scope()
                return
            count = self._count_matches_in_selection()
            if count == 0:
                self._refresh_scope_search()
                return
            if count > 100:
                def do_replace():
                    # 确认对话框打开期间用户可能编辑/重载文档或取消作用域。
                    # 回调执行时必须重新确认仍处于同一个有效作用域。
                    if not self._search_in_selection:
                        # 用户已明确取消选区限制；本次确认不再执行任何替换，
                        # 只按当前全文设置刷新，绝不能补做默认 replace_all。
                        self.on_search_entry_changed(self.view.entry)
                        return
                    if self._scope_offsets() is None:
                        self._show_invalid_scope()
                        return
                    self._replace_all_in_selection(replacement)
                    self.on_search_entry_changed(self.view.entry)
                dialog = DialogLocator.get_dialog('replace_confirmation')
                dialog.run(original, replacement, count, self.search_context, on_confirm=do_replace)
            else:
                self._replace_all_in_selection(replacement)
                self.on_search_entry_changed(self.view.entry)
            return

        number_of_occurrences = self.search_context.get_occurrences_count()

        # 没有匹配则不操作（0 明确无匹配；-1 是 GtkSource 异步扫描尚未就绪，
        # 此时直接返回，用户稍后重按即可得到真实数量，避免显示错误数字）。
        if number_of_occurrences == 0:
            return

        # 仅当匹配数较多（>100）或数量未知（-1）时才弹出二次确认对话框，
        # 少量替换（1–100）直接执行，降低高频确认摩擦。阈值原为 50，调至 100
        # 以减少经常做大量替换的用户的弹窗频次（仍保留对真正大批量替换的防护）。
        if number_of_occurrences > 100 or number_of_occurrences < 0:
            def do_replace():
                # 勾选状态须在执行时刻读取：对话框打开期间可能已变化；
                # preserve-case 走逐匹配映射路径，绝不能落回原生 replace_all。
                self._replace_all_whole_document(replacement)
            dialog = DialogLocator.get_dialog('replace_confirmation')
            dialog.run(original, replacement, number_of_occurrences, self.search_context,
                       on_confirm=do_replace)
        else:
            self._replace_all_whole_document(replacement)

    def _replace_all_whole_document(self, replacement):
        '''全文替换所有匹配，随后刷新计数与按钮状态。

        preserve-case 必须逐匹配映射替换文本的大小写，GtkSource 原生
        replace_all 不支持，故走收集 + 倒序替换路径（整篇范围）。
        不刷新会把已消失的匹配继续算在计数器上。
        '''
        if self.view.preserve_case_action.get_state().get_boolean():
            self._replace_all_in_range(replacement, 0, None)
        else:
            previous_suppress = self._suppress_scope_capture
            self._suppress_scope_capture = True
            try:
                self.search_context.replace_all(replacement, -1)
            finally:
                self._suppress_scope_capture = previous_suppress
        self.on_search_entry_changed(self.view.entry)

    def _set_folding_caveat(self, search_bar, shown):
        '''有折叠时给计数器挂一句 tooltip：折叠区内的匹配不参与搜索与替换。

        GtkSource.SearchContext 按 invisible tag 跳过隐藏文本（实测见 gtk-pitfalls
        4.13），所以"N of M"里的 M 只数可见区域，且被跳过的数量无法事后测出
        （摘掉 tag 也不会让 SearchContext 重扫）。计数本身没有错，用户需要知道的
        是它的口径。用 tooltip 而不是 toast：这是常驻前提，不是一次性结果。'''
        if not shown:
            search_bar.match_counter.set_tooltip_text(None)
            return
        folding = getattr(self.document, 'code_folding', None)
        if folding is None or not folding.has_folded_regions():
            search_bar.match_counter.set_tooltip_text(None)
            return
        search_bar.match_counter.set_tooltip_text(
            _('Matches inside folded regions are neither counted nor replaced.'))

    def _collect_matches_in_range(self, start_offset, end_offset):
        '''收集 [start_offset, end_offset) 内的全部匹配，返回 (start, end) 列表。

        匹配必须完整落在范围内：起点不得达到 end_offset，终点不得超过
        end_offset。零长度匹配（正则 ^ / $ / \\b）显式前进一个字符，避免
        forward 永远返回同一个位置导致死循环。
        '''
        buffer = self.search_context.get_buffer()
        search_iter = buffer.get_iter_at_offset(start_offset)
        matches = []
        while True:
            result = self.search_context.forward(search_iter)
            if not result[0]:
                break
            match_start = result[1].get_offset()
            match_end = result[2].get_offset()
            if end_offset is not None:
                if match_start >= end_offset or match_end > end_offset:
                    break
            # 正常 forward() 不会返回起点早于 search_iter 的匹配，但正则
            # lookbehind / 实现细节可能造成跨左边界命中。只跳过这种匹配，
            # 绝不能把 start_offset 之前的文字加入 tag 或替换列表。
            if match_start >= start_offset:
                matches.append((match_start, match_end))
            next_iter = result[2].copy()
            if next_iter.get_offset() <= match_start:
                if not next_iter.forward_char():
                    break
            search_iter = next_iter
        return matches

    def _count_matches_in_selection(self):
        '''Dry-run：统计选区作用域内的匹配数，不修改 buffer。'''
        offsets = self._scope_offsets()
        if offsets is None:
            return 0
        return len(self._collect_matches_in_range(offsets[0], offsets[1]))

    def _replace_all_in_selection(self, replacement):
        '''在选区作用域内替换所有匹配。'''
        offsets = self._scope_offsets()
        if offsets is None:
            return
        self._replace_all_in_range(replacement, offsets[0], offsets[1])
        self._scope_matches = None

    def _replace_all_in_range(self, replacement, start_offset, end_offset):
        '''替换 [start_offset, end_offset) 内的所有匹配。

        先收集再倒序替换：替换文本长度变化只影响已经处理过的后半段，前面
        尚未替换的匹配 offset 不会漂移；同时避免正向循环里"替换后重新命中
        同一零长度位置"（例如正则 $ 在文末插入文本后再次匹配）导致的无限
        追加。整个替换包在 document.user_action_group() 内作为单个 undo 步骤。
        '''
        matches = self._collect_matches_in_range(start_offset, end_offset)
        if not matches:
            return

        buffer = self.search_context.get_buffer()
        previous_suppress = self._suppress_scope_capture
        self._suppress_scope_capture = True
        try:
            with self.document.user_action_group():
                for match_start, match_end in reversed(matches):
                    start_iter = buffer.get_iter_at_offset(match_start)
                    end_iter = buffer.get_iter_at_offset(match_end)
                    matched_text = buffer.get_text(start_iter, end_iter, False)
                    self.search_context.replace(
                        start_iter, end_iter,
                        self._apply_preserve_case(matched_text, replacement), -1)
        finally:
            self._suppress_scope_capture = previous_suppress

    def _apply_preserve_case(self, matched_text, replacement):
        '''Preserve-case：根据匹配文本的大小写形态调整替换文本（类似 gedit）。

        规则：匹配文本全大写 → 替换文本全大写；全小写 → 全小写；首字母大写且
        其余小写（Title Case）→ 替换文本首字母大写其余小写；其它情况保持替换
        文本原样。仅当 ⋮ 菜单里「保留大小写」勾选时生效，否则原样返回。
        '''
        if not self.view.preserve_case_action.get_state().get_boolean():
            return replacement
        if matched_text.isupper() and matched_text.lower() != matched_text:
            return replacement.upper()
        if matched_text.islower():
            return replacement.lower()
        if matched_text[:1].isupper() and matched_text[1:].islower():
            return replacement[:1].upper() + replacement[1:].lower()
        return replacement

    def on_search_entry_activate(self, entry=None):
        # 输入搜索词时 on_search_entry_changed 已预选首条，回车只做「下一条」；
        # include_current_highlight=True 会从选区起点起搜，命中仍是当前这条。
        # 焦点留在输入框（同 F3 / ↓）：既能连续回车，也避免落回编辑器后紧接着
        # 打字把选中的匹配删掉。
        self.on_search_next_match(entry, record_history=True)

    def on_search_next_match(self, entry=None, include_current_highlight=False, record_history=False, show_wrap_toast=True):
        if record_history:
            search_text = self.view.entry.get_text()
            if search_text:
                self._add_find_history(search_text)

        buffer = self.search_context.get_buffer()
        if self._search_in_selection:
            self._search_next_in_scope(buffer)
            return

        insert_iter = buffer.get_iter_at_mark(buffer.get_insert())
        bound_iter = buffer.get_iter_at_mark(buffer.get_selection_bound())

        if include_current_highlight:
            if insert_iter.get_offset() < bound_iter.get_offset(): search_iter = insert_iter
            else: search_iter = bound_iter
            result = self.search_context.forward(search_iter)
        else:
            if insert_iter.get_offset() < bound_iter.get_offset(): search_iter = bound_iter
            else: search_iter = insert_iter
            result = self.search_context.forward(search_iter)

        if result[0] == True:
            self._select_match(buffer, result)
        else:
            result = self.search_context.forward(buffer.get_start_iter())
            if result[0] == True:
                self._select_match(buffer, result)
                if show_wrap_toast:
                    self._show_wrap_around_toast('next')

    def on_search_previous_match(self, entry=None, record_history=False, show_wrap_toast=True):
        if record_history:
            search_text = self.view.entry.get_text()
            if search_text:
                self._add_find_history(search_text)

        buffer = self.search_context.get_buffer()
        if self._search_in_selection:
            self._search_previous_in_scope(buffer)
            return

        insert_iter = buffer.get_iter_at_mark(buffer.get_insert())
        bound_iter = buffer.get_iter_at_mark(buffer.get_selection_bound())

        if insert_iter.get_offset() > bound_iter.get_offset(): search_iter = bound_iter
        else: search_iter = insert_iter
        result = self.search_context.backward(search_iter)

        if result[0] == True:
            self._select_match(buffer, result, reverse=True)
        else:
            result = self.search_context.backward(buffer.get_end_iter())
            if result[0] == True:
                self._select_match(buffer, result, reverse=True)
                if show_wrap_toast:
                    self._show_wrap_around_toast('prev')

    def _search_next_in_scope(self, buffer):
        matches = self._get_scope_matches()
        if matches is None:
            self._show_invalid_scope()
            return
        if not matches:
            self._show_no_scope_matches()
            return
        index = self._scope_current_index + 1
        if index >= len(matches):
            index = 0
        self._show_scope_current_match(index)

    def _search_previous_in_scope(self, buffer):
        matches = self._get_scope_matches()
        if matches is None:
            self._show_invalid_scope()
            return
        if not matches:
            self._show_no_scope_matches()
            return
        index = self._scope_current_index - 1
        if index < 0:
            index = len(matches) - 1
        self._show_scope_current_match(index)

    def _get_scope_matches(self):
        '''返回作用域内匹配列表；作用域失效时返回 None。'''
        if self._scope_offsets() is None:
            return None
        if self._scope_matches is None:
            offsets = self._scope_offsets()
            matches = self._collect_matches_in_range(offsets[0], offsets[1])
            self._scope_matches = matches
            self._render_scope_matches(matches)
        return self._scope_matches

    def _render_scope_matches(self, matches):
        buffer = self.document.source_buffer
        for start_offset, end_offset in matches:
            if end_offset > start_offset:
                buffer.apply_tag(
                    self._scope_match_tag,
                    buffer.get_iter_at_offset(start_offset),
                    buffer.get_iter_at_offset(end_offset))

    def _show_scope_current_match(self, index):
        matches = self._get_scope_matches()
        if matches is None:
            self._show_invalid_scope()
            return
        if not matches:
            self._show_no_scope_matches()
            return
        if index < 0 or index >= len(matches):
            return
        self._scope_current_index = index
        start_offset, end_offset = matches[index]
        self._scope_current_match = (start_offset, end_offset)
        buffer = self.document.source_buffer
        buffer.remove_tag(
            self._scope_current_tag, buffer.get_start_iter(), buffer.get_end_iter())
        if end_offset > start_offset:
            buffer.apply_tag(
                self._scope_current_tag,
                buffer.get_iter_at_offset(start_offset),
                buffer.get_iter_at_offset(end_offset))
        # 只滚动到匹配，不调用 buffer.select_range / place_cursor：原始选区
        # 与光标必须保持不变。
        self.document_view.source_view.scroll_to_iter(
            buffer.get_iter_at_offset(start_offset), 0.0, False, 0.0, 0.0)
        self._pending_match_no = None
        self.set_match_counter(index + 1, len(matches))
        self.view.replace_all_button.set_sensitive(True)
        self.update_replace_button()

    def _show_no_scope_matches(self):
        self._scope_current_index = -1
        self._scope_current_match = None
        self._pending_match_no = None
        self.set_match_counter(-1, 0)
        self.view.replace_all_button.set_sensitive(False)
        self.update_replace_button()

    def _show_invalid_scope(self):
        '''范围已失效时停止搜索/替换，绝不自动转成全文范围。'''
        self._scope_matches = None
        self._clear_scope_match_highlights()
        self._scope_current_index = -1
        self._pending_match_no = None
        self.set_match_counter(-1, 0)
        self.view.replace_all_button.set_sensitive(False)
        self.update_replace_button()

    def _refresh_scope_search(self):
        '''刷新作用域高亮、计数并显示一个当前匹配。'''
        matches = self._get_scope_matches()
        if matches is None:
            self._show_invalid_scope()
            return
        if not matches:
            self._show_no_scope_matches()
            return

        index = 0
        resume_offset = self._scope_resume_offset
        if resume_offset is not None:
            for match_index, (start_offset, _end_offset) in enumerate(matches):
                if start_offset >= resume_offset:
                    index = match_index
                    break
        self._scope_resume_offset = None
        self._show_scope_current_match(index)

    def _show_wrap_around_toast(self, direction):
        message = _('Reached the end of the document, continuing from the beginning') \
            if direction == 'next' else _('Reached the beginning of the document, continuing from the end')
        # 停在最后一条匹配上连按 Enter 会反复绕回：同一句提示只弹一次。
        toast.show(message, timeout=2)

    def _select_match(self, buffer, result, reverse=False):
        '''全文搜索：选中命中、滚动到光标并更新异步匹配计数。

        命中不需要考虑折叠：GtkSource.SearchContext 会跳过 invisible tag 覆盖的
        文本，折叠区内的匹配压根不会成为命中（实测见 gtk-pitfalls 4.13）。'''
        previous_suppress = self._suppress_scope_capture
        self._suppress_scope_capture = True
        try:
            if reverse:
                buffer.select_range(result[1], result[2])
            else:
                buffer.select_range(result[2], result[1])
        finally:
            self._suppress_scope_capture = previous_suppress
        self.document.scroll_cursor_onscreen()

        match_no = self.search_context.get_occurrence_position(result[1], result[2])
        total = self.search_context.get_occurrences_count()
        self._pending_match_no = match_no
        if total == -1:
            # total 仍在异步扫描中。先清空计数器（避免显示「X of -1」），
            # 待 on_occurrences_count_changed 回调用缓存的 match_no 补全。
            self.set_match_counter(-1, -1)
        else:
            self.set_match_counter(match_no, total)

    def on_occurrences_count_changed(self, search_context, gparam):
        '''GtkSource 后台扫描完成时回调：用缓存的 match_no + 新就绪的 total
        更新计数器。若 total 仍为 -1（极端情况下 GtkSource 二次扫描），等下
        一次通知。'''
        # 选区模式的计数由 _scope_matches 维护，全局 occurrences 只代表
        # 整篇文档，不能拿来覆盖作用域计数。空搜索框也不应被迟到的 0
        # 回调写成「No matches」。
        if (self.search_bar_mode is None or self._search_in_selection
                or not self.view.entry.get_text()):
            return
        total = search_context.get_occurrences_count()
        if total == -1:
            return
        match_no = self._pending_match_no
        if match_no is None:
            # 没有当前选中匹配（如刚清空搜索再输入），但仍要显示总数。
            self.set_match_counter(-1, total)
        else:
            self.set_match_counter(match_no, total)

    def on_search_entry_changed(self, entry, preserve_scope_position=False):
        search_view = self.view
        self.search_settings.set_search_text(entry.get_text())
        self._pending_match_no = None
        if self._search_in_selection:
            if not preserve_scope_position:
                self._scope_resume_offset = None
            # 查询变化后旧偏移列表和全部 tag 都失效。_scope_resume_offset 不在
            # 此清除：单项替换正是通过它把下一项定位到被替换匹配之后。
            self._scope_matches = None
            self._scope_current_index = -1
            self._clear_scope_match_highlights()

        # scan buffer, then highlight match
        if len(entry.get_text()) > 0:
            buffer = self.search_context.get_buffer()
            result = self.search_context.forward(buffer.get_start_iter())
            if result[0] == False:
                # 检查是否有正则表达式错误（GtkSource.SearchContext 提供
                # get_regex_error() 返回 GLib.Error，包含具体的语法错误描述）。
                # 这比笼统的 "No matches" 更有信息量，告诉用户问题出在
                # 正则表达式本身而非文档中不存在该模式。
                regex_error = self.search_context.get_regex_error()
                if regex_error is not None:
                    self.set_match_counter(-1, -2, regex_error.message)
                else:
                    # 明确无匹配：立即显示「No matches」，不要等异步。occurrences-count
                    # 回调最终也会给出 0，但此刻已可确定，避免误显示「Searching…」。
                    self.set_match_counter(-1, 0)
                search_view.entry.add_css_class('error')
                search_view.replace_all_button.set_sensitive(False)
            else:
                search_view.entry.remove_css_class('error')
                if self._search_in_selection:
                    # 作用域模式：计数和首个匹配都只看选区内，不能显示全局
                    # 的 occurrences-count，也不能从全文第一个匹配开始跳。
                    self._refresh_scope_search()
                else:
                    # 清除之前可能存在的正则错误状态
                    self.set_match_counter(-1, -1)
                    # 不再用 while 循环强制同步扫描整本 buffer（大文档每次按键
                    # 阻塞主线程）。改为：立即跳到首个匹配让用户看到结果，总数由
                    # notify::occurrences-count 异步回调刷新计数器。
                    self.on_search_next_match(
                        entry, include_current_highlight=True,
                        show_wrap_toast=False)
                    search_view.replace_all_button.set_sensitive(True)
        else:
            # 空搜索框：不清空搜索状态，但计数器应隐藏（不显示「Searching…」）。
            self._clear_match_counter()
            search_view.entry.remove_css_class('error')
            search_view.replace_all_button.set_sensitive(False)
        self.update_replace_button()

    def _current_match(self):
        '''返回「当前匹配」的 (start, end) iter 对，无则返回 None。

        「当前匹配」定义（与 gedit 一致）：
        1. 选区恰好是一个匹配 → 该匹配（输入搜索词/导航后的常规状态）；
        2. 光标折叠且落在某个高亮匹配的内部或边缘 → 该匹配（用户点击过
           文档后选区塌缩的状态）。

        探测语义（GtkSource.SearchContext）：forward(iter) 返回起始 ≥ iter
        的第一个匹配，backward(iter) 返回结束 ≤ iter 的最后一个匹配——二者
        都会跳过「包含 iter」的匹配，故内部命中需两步探测：backward 取上一
        匹配 P，再 forward(P 末尾) 取其后第一个匹配，检查它是否覆盖光标
        （匹配不重叠时该匹配即包含光标的那一个；backward 无结果时从 buffer
        起点探测首个匹配）。
        '''
        buffer = self.document.source_buffer
        bounds = buffer.get_selection_bounds()
        if len(bounds) == 2 and bounds[0].get_offset() != bounds[1].get_offset():
            start, end = bounds
            result = self.search_context.forward(start)
            if (result[0] and result[1].get_offset() == start.get_offset()
                    and result[2].get_offset() == end.get_offset()):
                return (result[1], result[2])
            return None

        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        offset = cursor.get_offset()
        # 光标恰在匹配起始：forward 直接命中
        result = self.search_context.forward(cursor)
        if result[0] and result[1].get_offset() == offset:
            return (result[1], result[2])
        # 光标恰在匹配末尾：backward 直接命中
        result = self.search_context.backward(cursor)
        if result[0] and result[2].get_offset() == offset:
            return (result[1], result[2])
        # 光标在匹配内部：从上一匹配末尾（或 buffer 起点）forward 探测覆盖光标的匹配
        if result[0]:
            probe_iter = result[2]
        else:
            probe_iter = buffer.get_start_iter()
        result = self.search_context.forward(probe_iter)
        if result[0] and result[1].get_offset() <= offset <= result[2].get_offset():
            return (result[1], result[2])
        return None

    def _current_replace_match(self):
        '''单个 Replace 只允许替换当前匹配。

        作用域模式的当前项来自独立索引，不依赖编辑器选区（原选区必须保留）。
        '''
        buffer = self.document.source_buffer
        if self._search_in_selection:
            current = self._scope_current_match
            if current is None:
                return None
            start_offset, end_offset = current
            offsets = self._scope_offsets()
            if offsets is None:
                return None
            if not (offsets[0] <= start_offset < offsets[1]
                    and start_offset <= end_offset <= offsets[1]):
                return None
            return (buffer.get_iter_at_offset(start_offset),
                    buffer.get_iter_at_offset(end_offset))
        return self._current_match()

    def update_replace_button(self):
        # Replace 按钮只在替换行可见时有意义；搜索模式下也省掉 _current_match
        # 的几次 SearchContext 探测（每次按键都会走这里）。
        if (self.search_bar_mode != 'replace'
                or not self.view.entry.get_text()):
            self.view.replace_button.set_sensitive(False)
            return
        self.view.replace_button.set_sensitive(self._current_replace_match() is not None)

    def on_search_stop(self, entry=None):
        self.hide_search_bar()

    '''
    *** actions: search bar
    '''

    def hide_search_bar(self):
        # 不再调用 on_search_next_match(None, True)：那是 Esc 关闭搜索时的意外
        # 副作用，会把光标跳到下一个匹配。用户只想关闭搜索栏，应保持光标不动。
        # 退出搜索后也不保留任何命中高亮：不能只依赖 entry 的 changed 信号
        # （输入框本来为空时不会再发信号），末尾还要显式关闭 context 高亮。
        self.document_view.source_view.grab_focus()
        self.view.set_search_mode(False)
        self.view.replace_revealer.set_reveal_child(False)
        # handler_block 避免 set_state(False) 触发 on_selection_state_changed
        # 回调链（该回调会在搜索栏已隐藏后再次调用 on_search_entry_changed，
        # 产生不必要的状态变更）。手动清理作用域即可。
        # 选项已收进 ⋮ 菜单，不再有常驻占位按钮，复位 state + enabled 即可
        #（action 不参与布局，与查找行宽度无关）。
        action = self.view.selection_action
        action.handler_block(self._selection_action_handler)
        action.set_state(GLib.Variant.new_boolean(False))
        action.handler_unblock(self._selection_action_handler)
        action.set_enabled(False)
        self._search_in_selection = False
        self._cancel_scope_refresh()
        self._delete_all_scope_marks()
        self._scope_matches = None
        self._scope_current_index = -1
        self._scope_resume_offset = None
        self._clear_scope_match_highlights()
        self._pending_match_no = None
        self.view.set_replace_all_scope(False)
        # 先清空查找框；此时作用域已复位，changed 回调不会再做选区计数。
        self.view.entry.set_text('')
        self.search_settings.set_search_text('')
        self.search_context.set_highlight(False)
        self._clear_match_counter()
        self.view.entry.remove_css_class('error')
        self.view.replace_button.set_sensitive(False)
        self.view.replace_all_button.set_sensitive(False)
        self.view.prev_button.set_sensitive(False)
        self.view.next_button.set_sensitive(False)
        self.view.replace_mode_button.handler_block(self._replace_mode_handler)
        self.view.replace_mode_button.set_active(False)
        self.view.replace_mode_button.handler_unblock(self._replace_mode_handler)
        self.search_bar_mode = None
        self.add_change_code('mode_changed')
        self._schedule_search_view_hide()

    def shutdown(self):
        '''文档关闭时断开 buffer 信号并取消待执行的 idle / 超时回调。'''
        self._cancel_scope_refresh()
        if self._search_view_hide_timeout_id is not None:
            GLib.source_remove(self._search_view_hide_timeout_id)
            self._search_view_hide_timeout_id = None
        # settings 是进程级单例：不摘掉 settings_changed 观察，关闭的文档会被
        # 单例持续引用而无法回收，后续设置变更还会回调到失效实例上。
        try:
            self.settings.disconnect('settings_changed', self.on_settings_changed)
        except (TypeError, KeyError, AttributeError):
            pass
        try:
            handler_id = getattr(self, '_preserve_case_handler', None)
            if handler_id is not None:
                self.view.preserve_case_action.disconnect(handler_id)
        except (TypeError, ValueError, AttributeError):
            pass
        buffer = self.document.source_buffer
        for handler_id in (self._scope_style_handler_id,
                           self._scope_changed_handler_id,
                           self._mark_set_handler_id):
            try:
                buffer.disconnect(handler_id)
            except (TypeError, ValueError):
                pass

    def _show_search_view(self):
        '''显示搜索栏控件（收起时它被隐藏，以免占用编辑器列的最小宽度）。'''
        if self._search_view_hide_timeout_id is not None:
            GLib.source_remove(self._search_view_hide_timeout_id)
            self._search_view_hide_timeout_id = None
        self.view.set_visible(True)

    def _schedule_search_view_hide(self):
        '''收起动画结束后再隐藏控件，免得把搜索栏的收起动画直接掐断。

        250ms 是 GtkSearchBar 内部 Revealer 的过渡时长（GTK 固定值，不受
        preferences.reduce_animations 影响）。回调里再检查一次 search-mode，
        期间若被重新打开则保持可见。
        '''
        if self._search_view_hide_timeout_id is not None:
            GLib.source_remove(self._search_view_hide_timeout_id)
        self._search_view_hide_timeout_id = GLib.timeout_add(
            250, self._hide_search_view_when_closed)

    def _hide_search_view_when_closed(self):
        self._search_view_hide_timeout_id = None
        if not self.view.get_search_mode():
            self.view.set_visible(False)
        return False

    def set_mode_search(self, seed_from_selection=True, apply_auto_scope=True,
                        reseed_if_open=False):
        was_closed = self.search_bar_mode is None
        self._seed_search_from_selection = seed_from_selection and (
            was_closed or reseed_if_open)
        self._show_search_view()
        self.view.set_search_mode(True)
        if was_closed:
            # 打开前先留住选区：idle 里的 fill-from-selection 会覆盖编辑器选区，
            # 晚一步就再也拿不到用户原本框选的范围了。
            self._capture_pending_scope()
            self._search_in_selection = False
            self._delete_active_scope_marks()
            self._scope_matches = None
            self._scope_current_index = -1
            self._clear_scope_match_highlights()
            self.search_context.set_highlight(True)
            self.view.set_replace_all_scope(False)
            if apply_auto_scope:
                self._apply_auto_scope()
        GLib.idle_add(self.search_entry_grab_focus, None)
        self.search_bar_mode = 'search'
        self.update_selection_toggle_sensitivity()
        self.update_replace_button()
        self.view.replace_revealer.set_reveal_child(False)
        self.view.replace_mode_button.handler_block(self._replace_mode_handler)
        self.view.replace_mode_button.set_active(False)
        self.view.replace_mode_button.handler_unblock(self._replace_mode_handler)
        self.add_change_code('mode_changed')

    def set_mode_replace(self, seed_from_selection=True, reseed_if_open=False):
        was_closed = self.search_bar_mode is None
        self._seed_search_from_selection = seed_from_selection and (
            was_closed or reseed_if_open)
        self._show_search_view()
        self.view.set_search_mode(True)
        if was_closed:
            self._capture_pending_scope()
            self._search_in_selection = False
            self._delete_active_scope_marks()
            self._scope_matches = None
            self._scope_current_index = -1
            self._clear_scope_match_highlights()
            self.search_context.set_highlight(True)
            self.view.set_replace_all_scope(False)
            self._apply_auto_scope()
        GLib.idle_add(self.search_entry_grab_focus, None)
        self.search_bar_mode = 'replace'
        self.update_selection_toggle_sensitivity()
        self.update_replace_button()
        self.view.replace_revealer.set_reveal_child(True)
        self.view.replace_mode_button.handler_block(self._replace_mode_handler)
        self.view.replace_mode_button.set_active(True)
        self.view.replace_mode_button.handler_unblock(self._replace_mode_handler)
        self.add_change_code('mode_changed')

    def search_entry_grab_focus(self, args=None):
        entry = self.view.entry

        seed_selection = self._seed_search_from_selection
        self._seed_search_from_selection = True
        selection = self.document.get_selected_text() if seed_selection else None
        if selection != None:
            entry.set_text(selection)

        entry.grab_focus()
        # 唤起即可打字（同 VSCode）：无论搜索词来自选区种子还是输入框原词，
        # 一律整段选中——原先选区种子时光标落在末尾，打字成了追加。
        entry.select_region(0, len(entry.get_text()))

        if selection == None:
            # 查找栏已经打开时再按 Ctrl+F 只聚焦/全选，不重跑搜索把光标
            # 拉回第一个匹配；只有从关闭状态打开才需要初始化结果。
            if seed_selection:
                self.on_search_entry_changed(entry)

        # 替换框只在空的时候用搜索词预填。不要跟着搜索框每次按键重填，
        # 否则用户输入好的替换词会在改搜索词/切选项时被无条件覆盖。
        if (self.search_bar_mode == 'replace'
                and not self.view.replace_entry.get_text()):
            self.view.replace_entry.set_text(entry.get_text())

    def _replace_all_tooltip_text(self):
        if self._search_in_selection:
            return _('Replace Selection')
        return _('Replace All Results')

    def set_match_counter(self, match_no=-1, total=-1, error_message=None):
        search_bar = self.view
        if total == -2 and error_message is not None:
            # 正则表达式语法错误：显示 GtkSource 返回的具体错误消息
            # （如 "missing terminating ] for character class"），
            # 比通用 "No matches" 更能帮助用户定位问题。
            search_bar.match_counter.set_text(error_message)
            search_bar.prev_button.set_sensitive(False)
            search_bar.next_button.set_sensitive(False)
            search_bar.replace_all_button.set_sensitive(False)
            search_bar.replace_all_button.set_tooltip_text(
                self._replace_all_tooltip_text())
        elif total == 0:
            search_bar.match_counter.set_text(_('No Matches'))
            search_bar.prev_button.set_sensitive(False)
            search_bar.next_button.set_sensitive(False)
            search_bar.replace_all_button.set_sensitive(False)
            search_bar.replace_all_button.set_tooltip_text(
                self._replace_all_tooltip_text())
        elif total == -1:
            # GtkSource 异步扫描尚未完成（大文档首次搜索可能持续数秒）。
            # 显示「Searching…」明确状态（原「X of …」让人困惑按钮为何灰着）；
            # 若已有当前匹配（match_no > 0）则保持上/下按钮可用，允许跳转——
            # GtkSource.SearchContext 在扫描进行中也能正确处理 next/prev。
            search_bar.match_counter.set_text(_('Searching…'))
            has_current = match_no > 0
            search_bar.prev_button.set_sensitive(has_current)
            search_bar.next_button.set_sensitive(has_current)
            search_bar.replace_all_button.set_sensitive(has_current)
            search_bar.replace_all_button.set_tooltip_text(
                self._replace_all_tooltip_text())
        else:
            if match_no is None or match_no < 1:
                # total 已就绪但当前没有有效序号（如异步扫描完成时上一次导航
                # 发生在扫描结束前，序号尚未确定）。此时不显示「-1 of N」，
                # 而是显示总数，避免误导。
                search_bar.match_counter.set_text(
                    ngettext('{total} match', '{total} matches', total).format(total=total))
            else:
                search_bar.match_counter.set_text(str(match_no) + ' of ' + str(total))
            search_bar.prev_button.set_sensitive(True)
            search_bar.next_button.set_sensitive(True)
            search_bar.replace_all_button.set_sensitive(True)
            # 仅在替换模式下预览「将替换 N 处匹配」，避免普通搜索时误导。
            # 选区模式只替换作用域内的匹配，tooltip 不再写 "Replace all"。
            if self._search_in_selection:
                search_bar.replace_all_button.set_tooltip_text(_('Replace Selection'))
            elif self.search_bar_mode == 'replace':
                search_bar.replace_all_button.set_tooltip_text(
                    ngettext('Replace all {amount} match',
                              'Replace all {amount} matches', total).format(amount=total))
            else:
                search_bar.replace_all_button.set_tooltip_text(
                    self._replace_all_tooltip_text())
        self._set_folding_caveat(search_bar, error_message is None)

    def _clear_match_counter(self):
        '''空搜索框时隐藏计数器并重置导航/替换按钮灵敏度。

        与 set_match_counter(-1, -1) 不同：后者表示「异步扫描中」会显示
        「Searching…」，而空内容不应显示任何计数提示，故直接清空文本。
        '''
        search_bar = self.view
        search_bar.match_counter.set_text('')
        search_bar.match_counter.set_tooltip_text(None)
        search_bar.prev_button.set_sensitive(False)
        search_bar.next_button.set_sensitive(False)
        search_bar.replace_all_button.set_sensitive(False)
        search_bar.replace_all_button.set_tooltip_text(
            self._replace_all_tooltip_text())


