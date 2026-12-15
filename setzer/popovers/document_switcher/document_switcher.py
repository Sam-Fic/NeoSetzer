#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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
from gi.repository import Gtk, Gdk, Gio, GLib

import os.path

import setzer.helpers.path as path_helpers
from setzer.helpers import uri_launcher
from setzer.helpers.observable import Observable
from setzer.popovers.document_switcher.document_switcher_viewgtk import DocumentSwitcherView
from setzer.app.service_locator import ServiceLocator


class DocumentSwitcher(Observable):

    def __init__(self, workspace):
        Observable.__init__(self)
        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()
        self.view = DocumentSwitcherView()
        self.view.search_entry.connect('search-changed', self.on_search_changed)
        # Gtk.SearchEntry 用 widget-class binding 在冒泡阶段拦截 Escape（发
        # stop-search 并消费事件），而 Adw.Dialog 内建 Esc shortcut 同为冒泡
        # 阶段、挂在更高层——焦点在搜索框时事件到不了 dialog，Esc 关不掉弹窗。
        # 借 GTK 为此场景设计的 stop-search 信号关闭弹窗（搜索在此弹窗是常驻
        # 功能而非模式，"停止搜索"即关闭）；焦点不在搜索框时仍走原生 Esc 关闭。
        self.view.search_entry.connect('stop-search', self.on_stop_search)

        self.root_selection_mode = False
        self._is_visible = False
        self._dirty = False

        self._register_context_actions()

        self.workspace.connect('new_document', self.on_new_document)
        self.workspace.connect('document_removed', self.on_document_removed)
        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('update_recently_opened_documents', self.on_update_recently_opened_documents)

        self.view.dialog.connect('closed', self.on_dialog_closed)
        self.view.set_root_document_row.connect('activated', self.set_selection_mode)
        self.view.unset_root_document_row.connect('activated', self.unset_root_document)
        self.view.cancel_button.connect('clicked', self.activate_normal_mode)
        self.view.other_documents_row.connect('activated', self.on_other_docs_clicked)

        self._rebuild_rows()
        self._update_root_buttons()

    # ---- context menu ----

    def _register_context_actions(self):
        main_window = self.main_window
        if main_window.lookup_action('tab-ctx-copy-path') is not None:
            return

        def add_action(name, callback, parameter_type=GLib.VariantType('s')):
            action = Gio.SimpleAction.new(name, parameter_type)
            action.connect('activate', callback)
            main_window.add_action(action)

        add_action('tab-ctx-copy-path', self._on_copy_path)
        add_action('tab-ctx-copy-relative-path', self._on_copy_relative_path)
        add_action('tab-ctx-open-folder', self._on_open_containing_folder)
        add_action('tab-ctx-close-others', self._on_close_others, GLib.VariantType('i'))

    def _on_copy_path(self, action, parameter):
        filename = parameter.get_string()
        if not filename:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(filename)

    def _on_copy_relative_path(self, action, parameter):
        filename = parameter.get_string()
        if not filename:
            return
        base_dir = None
        document = self.workspace.get_document_by_filename(filename)
        root_getter = getattr(self.workspace, 'get_root_for_document', None)
        root_doc = root_getter(document) if callable(root_getter) and document else None
        if root_doc is None:
            root_doc = self.workspace.root_document
        if root_doc is not None and root_doc.get_filename() is not None:
            base_dir = root_doc.get_dirname()
        elif document is not None and document.get_filename() is not None:
            base_dir = document.get_dirname()
        else:
            active = self.workspace.get_active_document()
            if active is not None and active.get_filename() is not None:
                base_dir = active.get_dirname()
        relpath = path_helpers.get_relative_path(filename, base_dir)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(relpath)

    def _on_open_containing_folder(self, action, parameter):
        filename = parameter.get_string()
        if not filename:
            return
        folder = os.path.dirname(filename)
        if not folder:
            return
        try:
            folder_uri = GLib.filename_to_uri(folder)
        except Exception:
            return
        if not folder_uri.endswith('/'):
            folder_uri += '/'
        # 统一走 uri_launcher：沙盒里 Gio.AppInfo 看不到宿主的文件管理器。
        uri_launcher.open_uri(folder_uri)

    def _on_close_others(self, action, parameter):
        # 用打开列表索引而不是 filename 标识目标：未命名文档没有文件名，
        # 旧的空字符串 target 会把“保留此未命名标签”误判成关闭它。
        index = parameter.get_int32() if parameter is not None else -1
        documents = self.workspace.open_documents
        if 0 <= index < len(documents):
            keep_document = documents[index]
        else:
            keep_document = self.workspace.get_active_document()
        to_close = [d for d in list(self.workspace.open_documents)
                    if d is not keep_document]
        if not to_close:
            return
        # 逐个走统一关闭协议。取消/保存失败时停止后续关闭，不能静默跳过
        # 脏文档，也不能在用户尚未回答时并发弹出多个确认框。
        queue = list(to_close)

        def _close_next():
            while queue and queue[0] not in self.workspace.open_documents:
                queue.pop(0)
            if not queue:
                return
            document = queue.pop(0)
            presenter = getattr(self.workspace, 'presenter', None)
            if presenter is None:
                self.workspace.actions.close_document(document)
                _close_next()
                return

            def _one_finished(closed):
                # 任一取消/保存失败都停止剩余批量关闭，避免越过用户选择。
                if closed:
                    _close_next()

            presenter.request_document_close(document, _one_finished)

        _close_next()

    def _build_context_menu(self, document):
        menu = Gio.Menu()
        filename = document.get_filename()
        has_path = filename is not None

        if has_path:
            section_file = Gio.Menu()
            item_copy_path = Gio.MenuItem.new(_('Copy Path'), 'win.tab-ctx-copy-path')
            item_copy_path.set_action_and_target_value('win.tab-ctx-copy-path',
                                                        GLib.Variant('s', filename))
            section_file.append_item(item_copy_path)

            item_copy_rel = Gio.MenuItem.new(_('Copy Relative Path'), 'win.tab-ctx-copy-relative-path')
            item_copy_rel.set_action_and_target_value('win.tab-ctx-copy-relative-path',
                                                       GLib.Variant('s', filename))
            section_file.append_item(item_copy_rel)

            item_open_folder = Gio.MenuItem.new(_('Open Containing Folder'), 'win.tab-ctx-open-folder')
            item_open_folder.set_action_and_target_value('win.tab-ctx-open-folder',
                                                          GLib.Variant('s', filename))
            section_file.append_item(item_open_folder)
            menu.append_section(None, section_file)

        section_close = Gio.Menu()
        item_close_others = Gio.MenuItem.new(_('Close Others'), 'win.tab-ctx-close-others')
        try:
            keep_index = self.workspace.open_documents.index(document)
        except ValueError:
            keep_index = -1
        item_close_others.set_action_and_target_value(
            'win.tab-ctx-close-others', GLib.Variant('i', keep_index))
        section_close.append_item(item_close_others)
        menu.append_section(None, section_close)

        return menu

    def _show_context_menu(self, row, document, x, y):
        menu_model = self._build_context_menu(document)
        popover = Gtk.PopoverMenu()
        popover.set_has_arrow(False)
        popover.set_size_request(288, -1)
        popover.set_halign(Gtk.Align.START)
        popover.set_menu_model(menu_model)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        popover.set_pointing_to(rect)
        popover.set_parent(row)
        popover.connect('map', lambda p: p.grab_focus())
        popover.connect('closed', lambda p: GLib.idle_add(self._unparent_context_menu, p))
        popover.popup()
        return popover

    @staticmethod
    def _unparent_context_menu(popover):
        if popover.get_parent() is not None:
            popover.unparent()
        return False

    def _on_row_right_click(self, gesture, n_press, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        row = gesture.get_widget()
        document = getattr(row, 'document', None)
        if document is None:
            return
        self._show_context_menu(row, document, int(x), int(y))
        gesture.reset()

    # ---- open / close ----

    def open(self):
        self._is_visible = True
        self.view.query = ''
        self.view.search_entry.set_text('')
        if self._dirty:
            self._dirty = False
            self._rebuild_rows()
        self.view.dialog.present(self.main_window)
        # 焦点确定性：Adw.Dialog 的 map_tick_cb 焦点抓取经 move_focus(TAB_FORWARD)
        # 委托给窗口 tab 链，第二次及以后 present 时实测焦点会落在弹窗 subtree
        # 之外（focus=None），ESC 随之失效（sheet_bin 的 Esc shortcut 与搜索框的
        # stop-search 都收不到事件）。present 后显式把焦点交给搜索框（打字即过滤，
        # 也符合此类 switcher 的惯例）；首次 present 映射是异步的，未映射时短暂重试。
        GLib.idle_add(self._grab_search_focus)

    def _grab_search_focus(self, tries=0):
        '''present 后把焦点交给搜索框（见 open() 中注释）。未映射时短暂重试。'''
        if not self._is_visible:
            return False
        if self.view.search_entry.get_mapped():
            self.view.search_entry.grab_focus()
            return False
        if tries < 10:
            GLib.timeout_add(16, self._grab_search_focus, tries + 1)
        return False

    def on_dialog_closed(self, dialog=None):
        self._is_visible = False
        active_document = self.workspace.get_active_document()
        if active_document is not None:
            active_document.view.source_view.grab_focus()
        self.activate_normal_mode()

    def _show_switcher(self):
        self._is_visible = True
        if self._dirty:
            self._dirty = False
            self._rebuild_rows()
        self.view.dialog.present(self.main_window)
        # 与 open() 一致：present 后焦点确定性交给搜索框，保证 Esc 可关。
        GLib.idle_add(self._grab_search_focus)

    # ---- rebuild ----

    def _rebuild_rows(self):
        query = self.view.query
        active_doc = self.workspace.get_active_document()

        self.view.update_open_items(
            self.workspace.open_documents,
            self.root_selection_mode,
            active_doc,
            query,
        )
        for row in self.view.open_rows:
            row.connect('activated', self.on_row_activated)
            row.close_button.connect('clicked', self.on_close_button_clicked)
            gesture = Gtk.GestureClick()
            gesture.set_button(3)
            gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            gesture.connect('pressed', self._on_row_right_click)
            row.add_controller(gesture)

        self.view.update_recent_items(
            self.workspace.recently_opened_documents,
            self.workspace.open_documents,
            query,
            self.workspace.pinned_recent_documents,
        )
        for row in self.view.recent_rows:
            row.connect('activated', self.on_recent_row_activated)

        self._update_root_buttons()

    # ---- signal handlers ----

    def on_search_changed(self, entry):
        self.view.query = entry.get_text().strip().lower()
        self._rebuild_rows()

    def on_stop_search(self, entry):
        '''搜索框内按 Esc：关闭弹窗，与 Adw.Dialog 原生 Esc 关闭语义一致。'''
        self.view.dialog.close()

    def on_new_document(self, workspace, document):
        document.connect('filename_change', self.on_name_change)
        document.connect('displayname_change', self.on_name_change)
        document.connect('modified_changed', self.on_modified_changed)
        document.connect('is_root_changed', self.on_is_root_changed)
        self._mark_dirty()

    def on_document_removed(self, workspace, document):
        document.disconnect('filename_change', self.on_name_change)
        document.disconnect('displayname_change', self.on_name_change)
        document.disconnect('modified_changed', self.on_modified_changed)
        document.disconnect('is_root_changed', self.on_is_root_changed)
        self._mark_dirty()

    def on_new_active_document(self, workspace, document):
        self._mark_dirty()

    def on_name_change(self, document, name=None):
        self._mark_dirty()

    def on_is_root_changed(self, document, is_root):
        self._mark_dirty()

    def on_modified_changed(self, document):
        self._mark_dirty()

    def on_update_recently_opened_documents(self, workspace, recently_opened_documents):
        self._mark_dirty()

    def _mark_dirty(self):
        if not self._is_visible:
            self._dirty = True
            return
        self._rebuild_rows()

    # ---- row actions ----

    def on_row_activated(self, row):
        if row is None:
            return
        document = row.document
        if self.root_selection_mode:
            self.workspace.set_one_document_root(document)
            self.activate_normal_mode()
        else:
            self.workspace.set_active_document(document)
            self.view.dialog.close()

    def on_recent_row_activated(self, row):
        if row is None:
            return
        filename = row.filename
        if not os.path.isfile(filename):
            self.workspace.remove_recently_opened_document(filename, notify=True)
            return
        self.view.dialog.close()
        self.workspace.open_document_by_filename_with_spinner(filename)

    def on_close_button_clicked(self, button):
        row = button.row
        document = row.document
        # 先请求标签关闭协议；未保存确认完成前不能从 workspace 删除文档。
        if document == self.workspace.get_active_document():
            self.view.dialog.close()
        self.workspace.actions.close_document(document)

    def _on_save_new_document_callback(self, parameters):
        self._show_switcher()

    def on_other_docs_clicked(self, button):
        self.workspace.actions.actions['open-document-dialog'].activate()
        self.view.dialog.close()

    # ---- root selection mode ----

    def set_selection_mode(self, action, parameter=None):
        self.root_selection_mode = True
        self.view.dialog.set_title(_('Select Root Document'))
        self.view.set_root_document_row.set_sensitive(False)
        self.view.unset_root_document_row.set_sensitive(True)
        self.view.explanation_group.set_visible(True)
        self.view.root_group.set_visible(True)
        self._rebuild_rows()

    def unset_root_document(self, action, parameter=None):
        root_document = self.workspace.root_document
        if root_document is not None and root_document.is_typst_document():
            self.workspace.unset_typst_root_document(root_document)
        else:
            self.workspace.unset_root_document(root_document)
        self.activate_normal_mode()

    def activate_normal_mode(self, button=None):
        self.root_selection_mode = False
        self.view.dialog.set_title(_('Open Documents'))
        self.view.explanation_group.set_visible(False)
        self.view.root_group.set_visible(False)
        self._rebuild_rows()

    def _update_root_buttons(self):
        has_latex = len(self.workspace.open_latex_documents) > 0
        self.view.set_root_document_row.set_sensitive(has_latex)
        self.view.unset_root_document_row.set_sensitive(self.workspace.root_document is not None)
