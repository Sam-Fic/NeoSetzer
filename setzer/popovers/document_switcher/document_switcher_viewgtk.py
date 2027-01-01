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
# along with this program. If not see <http://www.gnu.org/licenses/>.

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gdk

from setzer.app.ui_zoom import UIZoomManager
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.document.ime_preedit import ImePreeditTracker
from setzer.helpers import a11y
from setzer.helpers import clamp as clamp_tiers
from setzer.helpers.clamp import create_scaled_clamp
from setzer.helpers.ellipsize import ellipsize_row
from setzer.helpers import path as path_helpers
from setzer.widgets.search_highlight import highlight_fuzzy
from setzer.widgets.search_entry.search_entry import SearchEntry
from setzer.workspace import document_capabilities
from setzer.workspace.welcome_screen.welcome_screen_viewgtk import (
    create_recent_document_row,
    update_recent_document_row,
)

import os.path


class _DocumentGroup(Gtk.Box):
    '''分组标题 + boxed-list 卡片（与命令面板的 create_group_box 同构）。'''

    def __init__(self):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self._suffix = None

        self._header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(12))
        self._header.set_visible(False)
        self._title_label = Gtk.Label()
        self._title_label.add_css_class('heading')
        self._title_label.set_halign(Gtk.Align.START)
        self._title_label.set_hexpand(True)
        self._title_label.set_visible(False)
        self._header.append(self._title_label)

        # 无标题但带右侧按钮时（如选择根文档模式的 Cancel），用展开占位把
        # 按钮推到最右，与有标题时的布局对齐。
        self._spacer = Gtk.Box()
        self._spacer.set_hexpand(True)
        self._spacer.set_visible(False)
        self._header.append(self._spacer)
        self.append(self._header)

        self._description_label = Gtk.Label()
        self._description_label.add_css_class('dimmed')
        self._description_label.set_wrap(True)
        self._description_label.set_xalign(0)
        self._description_label.set_visible(False)
        self.append(self._description_label)

        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.add_css_class('boxed-list')
        # 仅作高对比度兜底的样式钩子；卡片外观交给 libadwaita boxed-list。
        self.listbox.add_css_class('command-palette-list')
        self.listbox.set_visible(False)
        self.append(self.listbox)

    def set_title(self, title):
        self._title_label.set_text(title or '')
        self._sync_header()

    def set_description(self, description):
        self._description_label.set_text(description or '')
        self._description_label.set_visible(bool(description))

    def set_header_suffix(self, widget):
        if self._suffix is not None:
            self._header.remove(self._suffix)
        self._suffix = widget
        if widget is not None:
            self._header.append(widget)
            widget.connect('notify::visible', lambda *_: self._sync_header())
        self._sync_header()

    def _sync_header(self):
        has_title = bool(self._title_label.get_text())
        has_suffix = self._suffix is not None and self._suffix.get_visible()
        self._title_label.set_visible(has_title)
        self._spacer.set_visible(not has_title)
        self._header.set_visible(has_title or has_suffix)

    def add(self, row):
        self.listbox.append(row)
        self.listbox.set_visible(True)

    def remove(self, row):
        self.listbox.remove(row)
        if self.listbox.get_row_at_index(0) is None:
            self.listbox.set_visible(False)


class DocumentSwitcherView(object):

    def __init__(self, main_window=None):
        self.dialog = DialogView(main_window)
        self.dialog.set_title(_('Open Documents'))
        # 宽度 M 档 600、高度 440（docs/ui-guidelines.md §6.5），对齐命令面板。
        self.dialog.set_content_width(UIZoomManager.scale_px(600))
        self.dialog.set_content_height(UIZoomManager.scale_px(440))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.dialog.topbox.append(content)

        # 搜索框进 HeaderBar 居中（对齐 command_palette/dialog.py），去掉与
        # 搜索框重复的标题行；限宽 NARROW 居中，两侧留出关闭按钮空间。
        self.search_entry = SearchEntry()
        placeholder = _('Search documents…')
        self.search_entry.set_placeholder_text(placeholder)
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [placeholder])
        self.search_entry.set_hexpand(True)
        self.query = ''
        search_clamp = create_scaled_clamp(
            clamp_tiers.NARROW, clamp_tiers.NARROW_THRESHOLD)
        search_clamp.set_hexpand(True)
        search_clamp.set_child(self.search_entry)
        self.dialog.headerbar.set_title_widget(search_clamp)

        # 设置页同款：分组标题 + boxed-list 卡片，左右留白放在滚动视口内，
        # 卡片投影不被裁切，滚动条也落在视口边缘留白里（同命令面板）。
        self.groups_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        self.groups_box.set_valign(Gtk.Align.START)
        self.groups_box.set_margin_top(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_bottom(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_start(UIZoomManager.scale_px(12))
        self.groups_box.set_margin_end(UIZoomManager.scale_px(12))

        # 与设置页相同的默认限宽（Adw.Clamp 默认 600/400，不手设）。
        content_clamp = create_scaled_clamp()
        content_clamp.set_child(self.groups_box)

        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled_window.set_vexpand(True)
        self.scrolled_window.set_child(content_clamp)
        content.append(self.scrolled_window)

        self.empty_status_page = Adw.StatusPage()
        self.empty_status_page.add_css_class('compact')
        self.empty_status_page.set_icon_name('system-search-symbolic')
        self.empty_status_page.set_title(_('No Matching Documents'))
        self.empty_status_page.set_valign(Gtk.Align.CENTER)
        self.empty_status_page.set_vexpand(True)
        self.empty_status_page.set_visible(False)
        content.append(self.empty_status_page)

        # 根文档选择模式说明 + 退出入口：放在列表上方，用户不必先滚过整张
        # 列表才能取消；仅在 selection 模式下显示。
        self.explanation_group = _DocumentGroup()
        self.explanation_group.set_description(_('Click on a document in the list below to set it as root. The root document will get built, no matter which document you are currently editing, and it will always display in the .pdf preview. The build log will also refer to the root document. This is often useful for working on large projects where typically a top level document (the root) will contain multiple lower level files via include statements.'))

        self.cancel_button = Gtk.Button(label=_('Cancel'))
        self.cancel_button.set_valign(Gtk.Align.CENTER)
        self.cancel_button.set_tooltip_text(_('Exit Root Document Selection Mode'))
        self.explanation_group.set_header_suffix(self.cancel_button)
        self.explanation_group.set_visible(False)
        self.groups_box.append(self.explanation_group)

        # 已打开文档列表。
        self.open_group = _DocumentGroup()
        self.groups_box.append(self.open_group)

        # 最近文档列表（自动排除已打开的文档）。标题右侧的 Clear All 与
        # 欢迎页执行同一动作；没有条目时随分组一起隐藏。
        self.recent_group = _DocumentGroup()
        self.recent_clear_button = Gtk.Button(label=_('Clear All'))
        self.recent_clear_button.set_valign(Gtk.Align.CENTER)
        self.recent_clear_button.set_action_name('win.clear-recent-documents')
        self.recent_group.set_header_suffix(self.recent_clear_button)
        self.groups_box.append(self.recent_group)

        # 根文档操作：普通浏览模式下的维护入口（进入选择模式 / 取消根文档）；
        # 选择模式内由 presenter 的 _update_root_buttons 整组隐藏。
        self.root_group = _DocumentGroup()
        self.root_group.set_title(_('Root Document'))
        self.set_root_document_row = Adw.ActionRow()
        self.set_root_document_row.set_activatable(True)
        # 行可选中：键盘流转对分组内所有可激活行统一处理（见 refresh_selection_rows）。
        self.set_root_document_row.set_selectable(True)
        self.set_root_document_row.set_title(_('Set One Document as Root'))
        # set_icon_name 自 1.3 废弃，官方等价写法是把图标加为 prefix。
        self.set_root_document_row.add_prefix(Gtk.Image.new_from_icon_name('document-properties-symbolic'))
        self.set_root_document_row.set_tooltip_text(_('Designate a document as the build root'))
        self.root_group.add(self.set_root_document_row)

        self.unset_root_document_row = Adw.ActionRow()
        self.unset_root_document_row.set_activatable(True)
        self.unset_root_document_row.set_selectable(True)
        self.unset_root_document_row.set_title(_('Unset Root Document'))
        self.unset_root_document_row.add_prefix(Gtk.Image.new_from_icon_name('edit-clear-symbolic'))
        self.unset_root_document_row.set_tooltip_text(_('Remove the Root Document Designation'))
        self.root_group.add(self.unset_root_document_row)
        self.root_group.set_visible(False)
        self.groups_box.append(self.root_group)

        # 其他文档按钮。
        self.other_group = _DocumentGroup()
        self.other_documents_row = Adw.ActionRow()
        self.other_documents_row.set_activatable(True)
        self.other_documents_row.set_selectable(True)
        self.other_documents_row.set_title(_('Other Documents') + '…')
        self.other_documents_row.add_prefix(Gtk.Image.new_from_icon_name('document-open-symbolic'))
        self.other_documents_row.set_tooltip_text(_('Open a document not in the recent list'))
        self.other_group.add(self.other_documents_row)
        self.groups_box.append(self.other_group)

        self.open_rows = []
        self.recent_rows = []

        # 搜索框内的键盘流转（对齐 command_palette/dialog.py）：方向键只改
        # 编程式选中，焦点留在搜索框继续打字；Enter 激活选中行。行选中态
        # 走各分组的内部 ListBox（从行向上找），跨卡片互斥复用面板的
        # row-selected 清理逻辑。控制器只挂搜索框，不能挂整个弹窗：焦点在
        # Cancel、Clear All 或行内按钮上时，Enter 必须操作那个按钮。
        self.selectable_rows: list[Adw.ActionRow] = []
        self._selected_row = None
        self._wired_listboxes = set()
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect('key-pressed', self.on_key_pressed)
        self.search_entry.add_controller(key_controller)
        # 组字期间 Enter/方向键归输入法（选词/翻页），CAPTURE 早于搜索框内部
        # Gtk.Text 的 IM 过滤，先问 tracker（docs/dev/gtk-pitfalls.md §4.11）。
        self.ime_preedit = ImePreeditTracker(self.search_entry)

    # ---- keyboard flow (command-palette style) ----

    def on_key_pressed(self, controller, keyval, keycode, state):
        if self.ime_preedit.is_composing:
            return False
        # Home/End 放行给 entry 做文本光标导航；Enter 激活当前选中行。
        if keyval == Gdk.KEY_Down:
            self.select_relative(1)
            return True
        if keyval == Gdk.KEY_Up:
            self.select_relative(-1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return self.activate_selected()
        return False

    def activate_selected(self) -> bool:
        row = self._selected_row
        if row is None or not row.get_sensitive():
            return False
        row.emit('activated')
        return True

    def select_relative(self, offset: int):
        if not self.selectable_rows:
            return
        try:
            current = self.selectable_rows.index(self._selected_row)
        except ValueError:
            current = 0
        self.select_index(max(0, min(current + offset, len(self.selectable_rows) - 1)))

    def select_index(self, index: int):
        if not 0 <= index < len(self.selectable_rows):
            return
        self.select_row(self.selectable_rows[index])

    def select_row(self, row):
        listbox = self._row_listbox(row)
        if listbox is not None:
            listbox.select_row(row)

    def clear_selection(self):
        for listbox in self._wired_listboxes:
            listbox.unselect_all()
        self._selected_row = None

    def _row_listbox(self, row):
        parent = row.get_parent()
        while parent is not None and not isinstance(parent, Gtk.ListBox):
            parent = parent.get_parent()
        return parent

    def _on_row_selected(self, listbox, row):
        # 每个分组各有一张内部 ListBox，选中跨分组时清掉其它分组的选中态。
        if row is not None:
            for other in self._wired_listboxes:
                if other is not listbox:
                    other.unselect_all()
        self._selected_row = row

    def refresh_selection_rows(self):
        '''重建键盘可选行序列并复位选中态。

        行会随过滤重建，序列必须每次重算：根文档操作行 + 已打开文档 +
        最近文档 + Other Documents（保持屏幕顺序，隐藏的分组不参与）。同时
        给尚未接线的分组 ListBox 挂上 row-selected 互斥逻辑和面板同款选中
        底色。
        '''
        rows: list[Adw.ActionRow] = []
        # 顺序必须与页面实际排列一致：Open → Recent → Root → Other。
        # 普通模式首项因此是已打开文档，而不是改变根文档的设置动作。
        rows.extend(row for row in self.open_rows if row.get_sensitive())
        if self.recent_group.get_visible():
            rows.extend(row for row in self.recent_rows if row.get_sensitive())
        if self.root_group.get_visible():
            for row in (self.set_root_document_row, self.unset_root_document_row):
                if row.get_visible() and row.get_sensitive():
                    rows.append(row)
        if self.other_group.get_visible() and self.other_documents_row.get_sensitive():
            rows.append(self.other_documents_row)
        self.selectable_rows = rows

        for row in rows:
            listbox = self._row_listbox(row)
            if listbox is None or listbox in self._wired_listboxes:
                continue
            # 选中态底色对齐命令面板（accent-subtle）；分组内部 ListBox 本身
            # 已有 boxed-list 外观，这里只需补样式钩子与信号。
            listbox.add_css_class('command-palette-list')
            listbox.connect('row-selected', self._on_row_selected)
            self._wired_listboxes.add(listbox)

        self.clear_selection()
        if rows:
            self.select_row(rows[0])

    def update_open_items(self, documents, root_selection_mode=False, active_document=None, query=''):
        visible = [d for d in documents if (not root_selection_mode or document_capabilities.is_root_candidate(d))]
        visible.sort(key=lambda val: -val.get_last_activated())
        if query:
            visible = [d for d in visible if self._match_texts(
                query, d.get_displayname(), d.get_filename() or '')]

        for row in self.open_rows:
            self.open_group.remove(row)
        self.open_rows = []
        for document in visible:
            row = self._create_open_row(document, root_selection_mode, document is active_document, query)
            self.open_group.add(row)
            self.open_rows.append(row)

        self.open_group.set_title(_('Open Documents') if visible else '')
        self.open_group.set_visible(True)
        self._update_empty_state(query)

    def update_recent_items(self, recently_opened_documents, open_documents,
                            query='', pinned_filenames=None, root_selection_mode=False):
        open_filenames = set()
        for doc in open_documents:
            fn = doc.get_filename()
            if fn:
                open_filenames.add(fn)

        pinned_filenames = pinned_filenames or set()
        items = []
        # 根文档选择模式下只保留「可设为根」的已打开文档：最近文档是打开
        # 另一个文件的入口，与当前模式语义冲突，整组隐藏。
        if not root_selection_mode:
            for item in recently_opened_documents.values():
                fn = item['filename']
                # Keep missing files visible so their history entry can still be
                # removed. Activating one cleans it up, matching the welcome page.
                if fn not in open_filenames:
                    items.append(item)
            items.sort(key=lambda val: (
                0 if val['filename'] in pinned_filenames else 1, -val['date']))

            if query:
                items = [item for item in items
                         if self._match_texts(query, item['filename'])]

        for row in self.recent_rows:
            self.recent_group.remove(row)
        self.recent_rows = []
        for item in items:
            row = self._create_recent_row(
                item, query, item['filename'] in pinned_filenames)
            self.recent_group.add(row)
            self.recent_rows.append(row)

        has_recent = len(self.recent_rows) > 0
        self.recent_group.set_title(_('Recent Documents') if items else '')
        self.recent_group.set_visible(has_recent)
        self.recent_clear_button.set_visible(has_recent)
        self._update_empty_state(query)

    def set_root_selection_mode(self, active):
        '''切换「选择根文档」模式的标题、说明与专属入口。

        该模式只保留根文档语义：说明与退出入口置于列表上方，Other Documents
        （文件选择器）隐藏；最近文档、行内关闭按钮与 Clear All 由各自的
        构建路径按 root_selection_mode 过滤，模式内每个可点元素都只做
        「设为根」。根文档操作组的显隐仍由 presenter 的 _update_root_buttons
        统一维护，这里不重复设置。
        '''
        self.explanation_group.set_visible(active)
        self.other_group.set_visible(not active)
        self.dialog.set_title(
            _('Select Root Document') if active else _('Open Documents'))

    def _update_empty_state(self, query=''):
        total = len(self.open_rows) + len(self.recent_rows)
        is_empty = bool(query) and total == 0
        self.scrolled_window.set_visible(not is_empty)
        self.empty_status_page.set_visible(is_empty)

    # ---- row builders ----

    def _create_open_row(self, document, root_selection_mode, is_active=False, query=''):
        row = Adw.ActionRow()
        row.set_activatable(True)
        # 行可选中：键盘流转（↓/↑/Enter）用编程式 select_row 表达选中态，
        # 复用命令面板的 accent-subtle 底色（.command-palette-list 钩子），
        # 与当前文档行的 .accent 同色，不会出现两套视觉。残留 :selected 的
        # 旧问题由 refresh_selection_rows() 在每次重建/打开时复位解决。
        row.set_selectable(True)
        row.document = document

        doc_type = document.get_document_type()
        icon_name = {'latex': 'document-latex-symbolic',
                     'bibtex': 'document-bibtex-symbolic'}.get(doc_type, 'document-other-symbolic')
        icon = Gtk.Image(icon_name=icon_name)
        row.add_prefix(icon)

        modified_suffix = '*' if document.source_buffer.get_modified() else ''
        displayname = document.get_displayname()
        basename = os.path.basename(displayname)
        row.set_use_markup(True)
        row.set_title(highlight_fuzzy(basename + modified_suffix, query))

        row.set_tooltip_text(path_helpers.collapse_home(
            document.get_filename() or displayname))
        directory = path_helpers.collapse_home(
            os.path.dirname(document.get_filename() or displayname))
        if directory:
            row.set_subtitle(highlight_fuzzy(directory, query))
        # 文件名与目录都保留头尾（扩展名、路径末端可见），tooltip 同样缩写。
        ellipsize_row(row)

        if is_active:
            row.add_css_class('accent')

        if document.get_is_root():
            root_icon = Gtk.Image(icon_name='starred-symbolic')
            root_tooltip = _('Root Document')
            root_icon.set_tooltip_text(root_tooltip)
            a11y.label_widget(root_icon, root_tooltip)
            row.add_suffix(root_icon)

        # 根文档选择模式下不提供关闭入口：本模式只做「设为根」，误触关闭
        # 会丢标签页，因此行内不挂 close_button（避免出现两套点击语义）。
        if not root_selection_mode:
            close_button = Gtk.Button.new_from_icon_name('window-close-symbolic')
            close_button.set_has_frame(False)
            close_button.set_valign(Gtk.Align.CENTER)
            close_button.set_tooltip_text(_('Close Document'))
            a11y.label_widget(close_button, _('Close Document'))
            close_button.add_css_class('flat')
            close_button.row = row
            row.add_suffix(close_button)
            row.close_button = close_button
        else:
            row.close_button = None

        if root_selection_mode and document.get_is_root():
            select_icon = Gtk.Image(icon_name='object-select-symbolic')
            row.add_suffix(select_icon)

        return row

    def _create_recent_row(self, item, query='', pinned=False):
        filename = item['filename']
        row = create_recent_document_row(filename, show_metadata=False)
        # 可选中：与已打开文档行同用键盘流转（见 _create_open_row 注释）。
        row.set_selectable(True)
        row.set_use_markup(True)
        # The switcher keeps fuzzy search highlighting; the shared suffix
        # still provides the same pin/remove actions as the welcome page.
        basename = os.path.basename(filename)
        directory = path_helpers.collapse_home(os.path.dirname(filename))
        row.set_title(highlight_fuzzy(basename, query))
        if directory:
            row.set_subtitle(highlight_fuzzy(directory, query))
        ellipsize_row(row)
        update_recent_document_row(row, pinned)
        return row

    # ---- search helpers ----

    def _match_texts(self, query, *texts):
        '''两组列表共用的匹配器：对每个候选文本做不区分大小写的子序列匹配。

        「已打开文档」匹配显示名和完整路径，「最近文档」匹配完整路径——
        同一条查询对同一文件在两个列表里命中结果一致。
        '''
        if not query:
            return True
        q = query.lower()
        return any(self._subseq(q, text.lower()) for text in texts if text)

    @staticmethod
    def _subseq(query, text):
        i = 0
        for ch in query:
            i = text.find(ch, i)
            if i == -1:
                return False
            i += 1
        return True
