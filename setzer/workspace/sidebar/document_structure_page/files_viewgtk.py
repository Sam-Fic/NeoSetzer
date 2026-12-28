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
# along with this program. If not to, see <http://www.gnu.org/licenses/>

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, Gio, GLib

import os.path

import setzer.helpers.path as path_helpers
from setzer.helpers import uri_launcher
import setzer.workspace.sidebar.document_structure_page.sidebar_list_viewgtk as sidebar_list_view
from setzer.app.service_locator import ServiceLocator


class FilesSectionView(sidebar_list_view.SidebarListView):

    # 分组名常量：重建与 setup-menu 共用。
    SECTION_MAIN = 'main'
    SECTION_INCLUDES = 'includes'
    SECTION_BIBS = 'bibs'

    def __init__(self, model):
        sidebar_list_view.SidebarListView.__init__(self, model)
        self.set_placeholder_info(
            'folder-symbolic',
            _('No Files'),
            _('The main document is always shown. Add \\input{...} or \\include{...} to include other files.')
        )

        # 右键菜单上下文：被右键的 (kind, entry)，win.file-ctx-* action 读取。
        self._ctx_item = None
        # Adw.Sidebar 只有 :menu-model 非空时才响应右键：adw-sidebar.c 的
        # open_context_menu() 先取模型、为空直接 return，之后才发 setup-menu，
        # 且取到的模型在发信号前已快照。因此这里常驻挂一份静态模型，条目
        # 可见性由 setup-menu 里启停 action + hidden-when="action-disabled"
        # 控制（不能像旧实现那样在 setup-menu 里换模型）。
        self.sidebar.set_menu_model(self._build_menu_model())

        self._register_context_actions()

    def populate(self):
        # 签名 = 主文档文件名与打开状态 + 各 include/bib 文件名与打开状态。
        # 按键不动 \input/\include 或开闭标签页时签名命中，跳过重建。
        doc = self.model.data_provider.document
        main_entry = self.model.data_provider.get_files_main()
        includes = self.model.data_provider.get_files_includes()
        bibliographies = self.model.data_provider.get_bibliographies()
        signature = (
            main_entry['filename'],
            doc.get_displayname() if doc is not None else None,
            main_entry['document'] is not None,
            tuple((include['filename'], include['document'] is not None)
                  for include in includes),
            tuple((bib['filename'], bib['document'] is not None)
                  for bib in bibliographies),
        )
        if not self.populate_if_changed(signature):
            # The rows stay, but the entries are made anew on every update.
            entries = [('main', main_entry)]
            entries += [('include', entry) for entry in includes + bibliographies]
            for item, entry in zip(self._items, entries):
                item.item_data = entry
            self.sync_accent_to_active_document()
            return
        self.clear_items()
        # clear_items() forgets the signature; without this every edit would
        # rebuild the list.
        self._last_signature = signature

        # 副标题一律相对主文档目录（处于子文件时主文档仍是列表的根）。
        main_filename = main_entry['filename']
        doc_dir = os.path.dirname(main_filename) if main_filename else ''

        # 三个产品级分组替代原 0/18px 两级缩进：主文档 / 包含文件 / 文献。
        # 空分组（无 include/bib）不添加，自然隐藏。
        self.add_section(self.SECTION_MAIN, _('Main Document'))
        main_item = self.make_file_item(
            os.path.basename(main_filename) if main_filename else doc.get_displayname(),
            doc_dir,
            'document-open-symbolic',
            is_open=main_entry['document'] is not None,
        )
        if main_filename is not None:
            # tooltip 补全完整路径（basename 只能到文件名）。
            main_item.set_tooltip(main_filename)
        main_item.item_data = ('main', main_entry)
        self.append_item(self.SECTION_MAIN, main_item)

        if includes:
            self.add_section(self.SECTION_INCLUDES, _('Included Files'))
            for include in includes:
                item = self.make_file_item(
                    include['filename'],
                    doc_dir,
                    'text-x-generic-symbolic',
                    is_open=include['document'] is not None,
                )
                item.item_data = ('include', include)
                self.append_item(self.SECTION_INCLUDES, item)

        if bibliographies:
            self.add_section(self.SECTION_BIBS, _('Bibliographies'))
            for bib in bibliographies:
                item = self.make_file_item(
                    bib['filename'],
                    doc_dir,
                    'document-bibtex-symbolic',
                    is_open=bib['document'] is not None,
                )
                item.item_data = ('include', bib)
                self.append_item(self.SECTION_BIBS, item)

        self.sync_accent_to_active_document()

    def sync_accent_to_active_document(self):
        '''选中项跟随当前活跃文档所在行，与 Document Structure 的光标跟随
        语义一致（structure.py 把光标所在节设为选中）。迁移自原 .accent
        css 方案——Adw.Sidebar 的 selected 即选中状态，程序化对齐。'''
        workspace = self.model.data_provider.workspace
        active_document = workspace.get_active_document()
        active_filename = active_document.get_filename() if active_document is not None else None

        selected_index = None
        for index, item in enumerate(self._items):
            item_data = getattr(item, 'item_data', None)
            row_filename = None
            if item_data is not None:
                kind, entry = item_data
                # main 与 include 的条目都带 filename（未命名主文档为 None）。
                row_filename = entry['filename']
            if active_filename is not None and row_filename is not None \
                    and os.path.abspath(row_filename) == os.path.abspath(active_filename):
                selected_index = index
                break
        if selected_index is not None:
            self.sidebar.set_selected(selected_index)
        else:
            self.select_first()

    def make_file_item(self, filename, doc_dir, icon_name, is_open=False):
        basename = os.path.basename(filename)
        item = self.make_item(basename, icon_name=icon_name, tooltip=filename)
        if is_open:
            # 已在标签页打开的文件加圆点后缀，区分"项目里有"与"正开着"。
            dot = Gtk.Label(label='●')
            dot.add_css_class('sidebar-open-dot')
            item.set_suffix(dot)

        dirname = os.path.dirname(filename)
        if dirname and dirname != doc_dir:
            # 显示相对于文档目录的目录，若无法相对则显示原始目录
            try:
                rel_dir = os.path.relpath(dirname, doc_dir) if doc_dir else dirname
            except ValueError:
                rel_dir = dirname
            if rel_dir and rel_dir != '.':
                item.set_subtitle(rel_dir)

        return item

    def _register_context_actions(self):
        '''在 main_window 上注册带 win. 前缀的上下文 action。

        把 action 注册到窗口而非 PopoverMenu，可避免 Gtk.PopoverMenu 基于
        menu model 渲染的菜单项在点击时无法解析到 action group 的问题。
        action 不带参数，操作对象由 setup-menu 记录在 self._ctx_item 里。
        '''
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        if main_window.lookup_action('file-ctx-open-folder') is not None:
            return  # 已经注册过

        def add(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            main_window.add_action(action)

        add('file-ctx-copy-path', self._on_file_ctx_copy_path)
        add('file-ctx-copy-relative-path', self._on_file_ctx_copy_relative_path)
        add('file-ctx-open-folder', self._on_file_ctx_open_folder)
        add('file-ctx-open-terminal', self._on_file_ctx_open_terminal)
        add('file-ctx-save-as', self._on_file_ctx_save_as)
        add('file-ctx-set-root', self._on_file_ctx_set_root)
        add('file-ctx-unset-root', self._on_file_ctx_unset_root)
        add('file-ctx-close', self._on_file_ctx_close)

    def _ctx_filename(self):
        if self._ctx_item is None:
            return None
        return self._ctx_item[1]['filename']

    def _ctx_document(self):
        # entry['document'] 只在构建缓存那一刻正确（期间可能被打开/关闭），
        # 弹菜单与激活时都按 filename 重新解析。
        filename = self._ctx_filename()
        if filename is None:
            return None
        workspace = self.model.data_provider.workspace
        return workspace.get_document_by_filename(filename)

    def _on_file_ctx_copy_path(self, action, parameter):
        self._copy_path_to_clipboard(self._ctx_filename())

    def _on_file_ctx_copy_relative_path(self, action, parameter):
        self._copy_relative_path_to_clipboard(self._ctx_filename())

    def _on_file_ctx_open_folder(self, action, parameter):
        self._open_containing_folder(self._ctx_filename())

    def _on_file_ctx_open_terminal(self, action, parameter):
        self._open_terminal(self._ctx_filename())

    def _on_file_ctx_save_as(self, action, parameter):
        self._save_document_as(self._ctx_document())

    def _on_file_ctx_set_root(self, action, parameter):
        self._set_as_root(None, self._ctx_filename())

    def _on_file_ctx_unset_root(self, action, parameter):
        self._unset_root(self._ctx_document())

    def _on_file_ctx_close(self, action, parameter):
        self._close_document(self._ctx_document())

    def _build_menu_model(self):
        '''常驻静态菜单模型：所有条目都在，按行状态在 setup-menu 里
        启停 action。hidden-when="action-disabled" 让不适用条目自动隐藏，
        全空的 section 也不会留下分隔线。
        '''
        menu = Gio.Menu()

        def make_item(label, action_name):
            item = Gio.MenuItem.new(label, action_name)
            item.set_attribute_value('hidden-when', GLib.Variant('s', 'action-disabled'))
            return item

        file_section = Gio.Menu()
        file_section.append_item(make_item(_('Copy Path'), 'win.file-ctx-copy-path'))
        file_section.append_item(make_item(_('Copy Relative Path'), 'win.file-ctx-copy-relative-path'))
        file_section.append_item(make_item(_('Open Containing Folder'), 'win.file-ctx-open-folder'))
        file_section.append_item(make_item(_('Open Terminal'), 'win.file-ctx-open-terminal'))
        menu.append_section(None, file_section)

        doc_section = Gio.Menu()
        doc_section.append_item(make_item(_('Save Document As…'), 'win.file-ctx-save-as'))
        doc_section.append_item(make_item(_('Set as Root'), 'win.file-ctx-set-root'))
        doc_section.append_item(make_item(_('Unset Root Document'), 'win.file-ctx-unset-root'))
        menu.append_section(None, doc_section)

        close_section = Gio.Menu()
        close_section.append_item(make_item(_('Close Document'), 'win.file-ctx-close'))
        menu.append_section(None, close_section)

        return menu

    def _on_setup_menu(self, sidebar, item):
        # 惰性补注册：万一初始化顺序导致 __init__ 时 main_window 尚未就绪，
        # 这里再尝试一次（_register_context_actions 内部幂等）。
        self._register_context_actions()

        # 记录被右键的条目（菜单关闭时 item 为 None），再按它启停 action。
        self._ctx_item = getattr(item, 'item_data', None)
        self._update_ctx_actions()

    def _update_ctx_actions(self):
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return

        filename = self._ctx_filename()
        document = self._ctx_document()
        workspace = self.model.data_provider.workspace
        is_root = bool(document is not None and (
            document.get_is_root()
            or document == workspace.get_root_for_document(document)))

        def set_enabled(name, enabled):
            action = main_window.lookup_action(name)
            if action is not None:
                action.set_enabled(enabled)

        set_enabled('file-ctx-copy-path', filename is not None)
        set_enabled('file-ctx-copy-relative-path', filename is not None)
        set_enabled('file-ctx-open-folder', filename is not None)
        set_enabled('file-ctx-open-terminal', filename is not None)
        set_enabled('file-ctx-save-as', document is not None)
        set_enabled('file-ctx-close', document is not None)
        set_enabled('file-ctx-set-root', self._ctx_item is not None and not is_root)
        set_enabled('file-ctx-unset-root', is_root)

    def _copy_path_to_clipboard(self, filename):
        if filename is None:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(filename)

    def _copy_relative_path_to_clipboard(self, filename):
        '''相对路径的基准固定取主文档目录——与列表里的行副标题、以及
        \\input{...} 的书写口径一致，复制出来可直接粘进 LaTeX 命令。
        未命名主文档（无 filename）时基准缺失，helper 回退为绝对路径。
        '''
        if filename is None:
            return
        main_entry = self.model.data_provider.get_files_main()
        main_filename = main_entry['filename']
        base_dir = os.path.dirname(main_filename) if main_filename else None
        relpath = path_helpers.get_relative_path(filename, base_dir)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(relpath)

    def _open_terminal(self, filename):
        '''在被右键文件所在目录打开一个系统终端窗口。

        不复用侧栏/独立窗口里的 Agent 终端：这里只用 agent_runner 的终端
        检测链（同一套 spec 表，尊重 Preferences 里的自定义终端）开一个普通
        shell，工作目录 = 该文件所在目录，便于就地跑构建脚本。
        '''
        if filename is None:
            return
        folder = os.path.dirname(filename)
        if not folder:
            return

        # 惰性导入：本视图在无 AI 配置的普通使用路径也要能加载。
        from setzer.ai_fix import agent_runner
        from setzer.helpers import toast

        try:
            terminal_cmd = ServiceLocator.get_settings().get_value(
                'preferences', 'ai_fix_terminal_cmd') or None
        except Exception:
            terminal_cmd = None
        success, message = agent_runner.launch_plain_terminal(folder, terminal_cmd=terminal_cmd)
        if not success and message:
            toast.show(message, key='open-terminal-failed')

    def _open_containing_folder(self, filename):
        if filename is None:
            return
        folder = os.path.dirname(filename)
        if not folder:
            return
        try:
            folder_uri = GLib.filename_to_uri(folder)
        except Exception:
            return
        # 目录 URI 以 '/' 结尾更稳妥，部分文件管理器对非结尾斜杠的目录 URI 处理不一致。
        if not folder_uri.endswith('/'):
            folder_uri += '/'
        # 统一走 uri_launcher：沙盒里 Gio.AppInfo 看不到宿主的文件管理器。
        uri_launcher.open_uri(folder_uri)

    def _save_document_as(self, document):
        if document is None:
            return
        from setzer.dialogs.dialog_locator import DialogLocator
        DialogLocator.get_dialog('save_document').run(document)

    def _set_as_root(self, document, filename):
        workspace = self.model.data_provider.workspace
        if document is None:
            # include 文件尚未打开：先打开（open_document_by_filename 内部会
            # set_active_document），文件不存在/无法打开时返回 None 并弹 toast。
            document = workspace.open_document_by_filename(
                filename, notify_on_failure=True)
        if document is not None and document.is_buildable_document():
            workspace.set_one_document_root(document)

    def _unset_root(self, document=None):
        workspace = self.model.data_provider.workspace
        if document is None:
            document = self.model.data_provider.document
        if document is not None and document.is_typst_document():
            workspace.unset_typst_root_document(document)
        else:
            workspace.unset_root_document(document)

    def _close_document(self, document):
        if document is None:
            return
        workspace = self.model.data_provider.workspace
        # 统一走 Actions.close_document → TabView close-page 协议，
        # 未保存确认和保存成功后的移除都由 presenter 串行处理。
        workspace.actions.close_document(document)
