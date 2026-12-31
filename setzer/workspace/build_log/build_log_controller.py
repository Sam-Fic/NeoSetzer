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

from gi.repository import Gdk, Adw, Gtk, Gio, GLib
import os.path

from setzer.widgets.search_highlight import escape_markup

# 延迟导入避免循环：controller 引用 presenter 的 ALL_TYPES 常量及 classify_warning_type。
import setzer.workspace.build_log.build_log_presenter as presenter_module
from setzer.workspace.build_log.build_log_presenter import classify_warning_type
# agent_runner 是纯 stdlib 模块，无 GTK 依赖，可安全模块级导入：
# _initiate_ai_fix 与 _execute 都要用，函数局部导入互不可见。
from setzer.ai_fix import agent_runner
from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.helpers import path as path_helpers


class BuildLogPanelController(object):
    '''处理底部面板内的用户交互：单击行跳转报错行 + Copy All 按钮 + AI 修复按钮。'''

    def __init__(self, build_log, panel_view):
        self.build_log = build_log
        self.view = panel_view
        self.presenter = None

        # AI 修复 PreviewDialog 懒加载：避免在 controller 构造时即创建 GTK 控件
        # （controller 在 BuildLog.__init__ 时实例化，那时 main_window 可能尚未就绪）。
        # 首次点修复按钮时才创建；后续复用同一实例。
        self._preview_dialog = None

        # 「更多」菜单：Copy All 与 Save Log As
        self.view.copy_all_action.connect('activate', self.on_copy_all_clicked)
        self.view.save_log_action.connect('activate', self.on_save_log_clicked)

        # AI Fix All 按钮（顶栏批量）：把当前可见的 Error 项批量发给 Agent CLI
        self.view.ai_fix_all_button.connect('clicked', self.on_ai_fix_all_clicked)

        # 搜索框：输入文本实时过滤日志项。
        self.view.search_entry.connect('changed', self.on_search_changed)

        # 搜索框内按 Esc：Gtk.SearchEntry 会拦截 Escape（发 stop-search 并消费
        # 事件），Adw.Dialog 内建 Esc shortcut（冒泡阶段）收不到。按 GTK 惯例
        # （同 Adw.PreferencesDialog 自家实现）先退出搜索模式；焦点回到弹窗后
        # 再按 Esc 走原生关闭。
        self.view.search_entry.connect('stop-search', self.on_stop_search)

        # 收起搜索栏即退出搜索模式：清空搜索词以解除过滤。覆盖所有收起路径
        # （Esc / stop-search、再点 toggle 按钮、prepare_for_reparent），它们
        # 最终都是把 search_button.active 置 False。
        self.view.search_button.connect('notify::active', self.on_search_button_active)

        # 过滤器信号：Adw.ComboRow 用 notify::selected（GObject 属性变化），
        # Adw.SpinRow 用 notify::value。presenter._updating_filters 标志
        # 会在 model 重建期间早退 on_filter_changed，无需 handler_block。
        self.view.file_combo.connect('notify::selected', self.on_filter_changed)
        self.view.type_combo.connect('notify::selected', self.on_filter_changed)
        self.view.line_min_row.connect('notify::value', self.on_filter_changed)
        self.view.line_max_row.connect('notify::value', self.on_filter_changed)

        # 类型过滤复选框：Gtk.CheckButton 用 toggled。
        self.view.error_check.connect('toggled', self.on_filter_changed)
        self.view.warning_check.connect('toggled', self.on_filter_changed)
        self.view.badbox_check.connect('toggled', self.on_filter_changed)

        # 每个 list 的 row-activated：单击跳转报错行（与原 BuildLogController 一致）。
        # 弹窗内有 3 个 list（Errors / Warnings / Badboxes），全部连同一个回调。
        # 同时注入 ai_fix_row_callback，使行尾 AI 修复按钮点击转回 controller。
        for lst in self.view.lists.values():
            lst.connect('row-activated', self.on_row_activated)
            lst.connect('selected-rows-changed', self.on_selected_rows_changed)
            lst.ai_fix_row_callback = self.on_ai_fix_row_clicked
            lst.ignore_row_callback = self.on_ignore_row_clicked

        # 「恢复忽略的警告」头部按钮：注入回调并初始化显隐（若有已忽略类型）。
        self.view.on_restore_ignored_callback = self.on_restore_ignored_clicked
        self._update_restore_button()

        # group 折叠/展开切换回调：保存状态到 settings
        self.view.on_group_toggle_callback = self.on_group_toggle

        # AI Agent 总开关：关闭时顶栏 Fix All 与行尾修复按钮都从弹窗里消失。
        self.build_log.settings.connect('settings_changed', self.on_settings_changed)
        self.update_ai_availability()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if item == 'ai_fix_enabled':
            self.update_ai_availability()

    def update_ai_availability(self):
        '''按 AI Agent 开关同步弹窗内 AI 入口。

        开关变化后需要重建行：行尾按钮是 make_row 时决定的，仅切换标志
        不会让已有行长/掉按钮。已打开时强制绕过 populate 的签名短路。'''
        enabled = is_ai_agent_enabled(self.build_log.settings)
        self.view.ai_fix_all_button.set_visible(enabled)
        for lst in self.view.lists.values():
            lst.ai_fix_enabled = enabled
        if self.presenter is not None:
            self.presenter._last_signature = None
            self.presenter.populate()

    def on_selected_rows_changed(self, listbox):
        '''保证整个 Build Log 弹窗内只有一个高亮选中项。

        弹窗内有 3 个独立的 Gtk.ListBox（Error / Warning / Badbox），各自
        的 SINGLE 选择模式只在「单个列表内部」保证唯一。点击不同分类里的
        行会导致多个分类同时各有一个高亮项，不符合「整体唯一选中」的语义。
        这里在任一列表出现选中时，清空其余列表的选中，使全局只有一项高亮。
        '''
        if listbox.get_selected_row() is None:
            return
        for other in self.view.lists.values():
            if other is not listbox:
                other.unselect_all()

    def on_group_toggle(self, item_type, expanded):
        '''用户切换 group 折叠/展开状态时调用，保存到 settings。'''
        self.presenter.on_group_toggle(item_type, expanded)

    def on_row_activated(self, listbox, row):
        '''单击行：打开对应源文件并定位到报错行。

        优化：根据目标文档的状态采用不同策略：
        1. 若目标文档已是当前活动文档，直接定位到行（无延迟、无 spinnner、无 toast）
        2. 若目标文档已打开但非活动文档，调用 set_active_document（无 toast）
        3. 仅当目标文档未打开时，才调用 open_document_by_filename

        跳转不改变面板状态：面板保持展开，用户可以连续点下一条错误；
        需要让出视野时由用户自行收起。
        '''
        if self.build_log.document is None:
            return
        if row is None or row.filename is None:
            return

        workspace = self.build_log.workspace
        active_document = workspace.get_active_document()
        target_document = workspace.get_document_by_filename(row.filename)

        if target_document is None:
            # 目标文档未打开，需要打开它
            target_document = workspace.open_document_by_filename(row.filename)
            if target_document is None:
                self.view.toast_overlay.add_toast(Adw.Toast.new(_('Could not open file')))
                return
        elif target_document is not active_document:
            # 目标文档已打开但非活动文档，直接切换（避免 toast）
            workspace.set_active_document(target_document)
        # 如果目标文档已是活动文档，无需任何文档切换操作

        line_number = row.line_number - 1
        if line_number < 0:
            return

        # 错误行若落在折叠区内会不可见，reveal_line 内部先展开再落光标、滚动。
        target_document.reveal_line(line_number, mode='center', grab_focus=True)

        start, end = target_document.source_buffer.get_iter_at_line(line_number)[1], None
        if start is not None:
            end = start.copy()
            if not start.ends_line():
                end.forward_to_line_end()
            target_document.highlight_section(start, end)

    def on_copy_all_clicked(self, action, parameter=None):
        '''Copy 所有当前显示的 items（按设置项过滤后），格式 file:line: description per line。'''
        if not self.build_log.has_items():
            self.view.toast_overlay.add_toast(Adw.Toast.new(_('The log is empty, nothing to copy')))
            return
        lines = self._get_filtered_lines()
        Gdk.Display.get_default().get_clipboard().set('\n'.join(lines))
        self.view.toast_overlay.add_toast(Adw.Toast.new(_('Copied to clipboard')))

    def on_save_log_clicked(self, action, parameter=None):
        '''Save Log As：将过滤后的日志保存到文件。'''
        if not self.build_log.has_items():
            self.view.toast_overlay.add_toast(Adw.Toast.new(_('The log is empty, nothing to save')))
            return
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Save Build Log As'))
        dialog.set_initial_name('build_log.txt')

        # 过滤器：文本文件
        filter_text = Gtk.FileFilter()
        filter_text.set_name(_('Text files'))
        filter_text.add_mime_type('text/plain')

        filter_all = Gtk.FileFilter()
        filter_all.set_name(_('All files'))
        filter_all.add_pattern('*')

        filters_model = Gio.ListStore.new(Gtk.FileFilter)
        filters_model.append(filter_text)
        filters_model.append(filter_all)
        dialog.set_filters(filters_model)
        dialog.set_default_filter(filter_text)

        dialog.save(self.view.get_root(), None, self.on_save_log_response)

    def on_save_log_response(self, dialog, result):
        '''处理文件保存对话框的响应。'''
        try:
            file = dialog.save_finish(result)
        except GLib.Error:
            # 用户取消了对话框。
            return
        if file is None:
            return
        lines = self._get_filtered_lines()
        try:
            with open(file.get_path(), 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines) + '\n')
            # 保存成功不弹 toast：文件选择器关闭即完成确认（「非必要不打扰」）。
        except Exception:
            self.view.toast_overlay.add_toast(Adw.Toast.new(_('Failed to save build log')))

    def _get_filtered_lines(self):
        '''获取当前过滤条件下所有 items 的文本行列表。

        类型可见性始终为全部类型；`autoshow_build_log` / `auto_build_autoshow_log`
        只控制「何时自动弹出」弹窗，不用于过滤内容（内容筛选完全由弹窗内控件决定）。
        '''
        visible_types = presenter_module.BuildLogPanelPresenter.ALL_TYPES

        # 获取过滤器值
        file_filter = self.view.filter_popover.get_file_label()
        type_filter = self.view.filter_popover.get_type_label()

        line_min = int(self.view.line_min_row.get_value())
        line_max = int(self.view.line_max_row.get_value())
        if line_max == 0:
            line_max = 999999

        lines = []
        search_text = self.view.search_entry.get_text().lower()
        # 「忽略此类 warning」同样作用于复制 / 保存，与弹窗展示保持一致。
        ignored_keys = set(
            self.build_log.settings.get_value('preferences', 'ignored_warning_types') or [])
        for item in self.build_log.items:
            if item[0] not in visible_types:
                continue
            # 被忽略的 warning 类型：跳过
            if ignored_keys and classify_warning_type(item[0], item[4])[0] in ignored_keys:
                continue
            # 搜索过滤
            if search_text:
                description = (item[4] or '').lower()
                filename = (item[2] or '').lower()
                line_number = str(item[3]) if item[3] >= 0 else ''
                if not (search_text in description or search_text in filename or search_text in line_number):
                    continue
            # 文件过滤（与弹窗下拉选项一致：按相对项目根目录的路径匹配）
            if file_filter and file_filter != _('All'):
                project_root = presenter_module.project_root_for_build_log(
                    self.build_log)
                if item[2] is None or presenter_module.file_filter_label(
                        item[2], project_root) != file_filter:
                    continue
            # 错误类型过滤（基于描述内容的关键词匹配）
            if type_filter and type_filter != _('All'):
                desc = (item[4] or '').lower()
                if not self._matches_error_type(type_filter, desc, item[0]):
                    continue
            # 行号范围过滤
            if item[3] >= 0 and (item[3] < line_min or item[3] > line_max):
                continue
            lines.append(self._format_item(item))
        return lines

    def _matches_error_type(self, type_filter, description, item_type):
        '''检查日志项是否匹配指定的错误类型过滤。'''
        if type_filter == _('Undefined reference'):
            return 'undefined' in description and 'reference' in description
        elif type_filter == _('Missing package'):
            return 'missing' in description or 'not found' in description
        elif type_filter == _('Syntax error'):
            return 'syntax' in description or 'error' in description.lower()
        elif type_filter == _('All types'):
            return True
        return True

    def on_filter_changed(self, widget, *args):
        '''过滤器变化时触发视图重建。'''
        if self.presenter is not None:
            self.presenter.set_filter_values(
                self._get_file_filter_value(),
                self._get_type_filter_value(),
                int(self.view.line_min_row.get_value()),
                int(self.view.line_max_row.get_value()),
                self.view.get_selected_types())

    def _get_file_filter_value(self):
        return self.view.filter_popover.get_file_label()

    def _get_type_filter_value(self):
        return self.view.filter_popover.get_type_label()

    def on_search_changed(self, search_entry):
        self.presenter.set_search_text(search_entry.get_text())

    def on_search_button_active(self, button, _gparam):
        '''搜索按钮弹起（搜索栏收起）：清空搜索词，解除隐藏过滤。

        收起后列表若仍被裁剪甚至显示空状态，用户看不到过滤条件，形同
        “日志凭空消失”。清空 entry 会触发 changed，联动 presenter 重建。'''
        if not button.get_active() and self.view.search_entry.get_text():
            self.view.search_entry.set_text('')

    def on_stop_search(self, search_entry):
        '''Esc 在搜索框内：收起搜索栏（stop-search 的 GTK 惯例语义），弹窗保持打开。
        实际清理由 notify::active 处理器完成。'''
        self.view.search_button.set_active(False)

    @staticmethod
    def _format_item(item):
        '''单行文本格式，与 BuildLogList._format_row_text 一致。'''
        # item 元组：item[0]=type, item[1]=stage, item[2]=filename, item[3]=line_number, item[4]=description
        item_type, _, filename, line_number, description = item
        parts = []
        if filename:
            parts.append(filename)
            if line_number >= 0:
                parts.append(str(line_number))
        text = ':'.join(parts)
        if description:
            text = (text + ': ' + description) if text else description
        return text

    # ==================== 忽略此类 warning ====================
    # 右键弹出的「忽略此类 warning」入口。被忽略的类型（稳定 key）存入
    # preferences.ignored_warning_types，写入配置文件持久化；弹窗展示、Copy All、
    # Save Log 均会跳过这些类型，从而消除「每次构建都看到同一类无意义 warning」。
    # 为避免误忽略无法挽回，忽略后弹 toast 提供 Undo。

    def on_ignore_row_clicked(self, row):
        '''右键菜单「忽略此类 warning」回调：把该 row 的类型加入忽略列表。'''
        key, label = classify_warning_type(row.item_type, row.description)
        settings = self.build_log.settings
        ignored = list(settings.get_value('preferences', 'ignored_warning_types') or [])
        if key in ignored:
            return
        ignored.append(key)
        settings.set_value('preferences', 'ignored_warning_types', ignored)
        settings.pickle()
        # 强制重建弹窗内容（绕过签名短路），被忽略项立即消失。
        if self.presenter is not None:
            self.presenter.refresh()
        self._update_restore_button()
        # label 来自编译器输出，含 `<` `&` 时整条 toast 文案会被 markup
        # 解析丢弃，需转义（gtk-pitfalls §4.8）。
        toast = Adw.Toast.new(escape_markup(
            _('Ignored “{label}” warnings').format(label=label)))
        toast.set_timeout(6)
        toast.set_button_label(_('Undo'))
        toast.connect('button-clicked', self._on_undo_ignore, key)
        self._dispatch_toast(toast)

    def _on_undo_ignore(self, toast, key):
        '''toast 的 Undo：从忽略列表移除该类型并重建弹窗。'''
        settings = self.build_log.settings
        ignored = list(settings.get_value('preferences', 'ignored_warning_types') or [])
        if key in ignored:
            ignored.remove(key)
            settings.set_value('preferences', 'ignored_warning_types', ignored)
            settings.pickle()
            if self.presenter is not None:
                self.presenter.refresh()
            self._update_restore_button()

    def on_restore_ignored_clicked(self):
        '''头部「恢复忽略的警告」按钮：清空忽略列表并重建弹窗。'''
        settings = self.build_log.settings
        if settings.get_value('preferences', 'ignored_warning_types'):
            settings.set_value('preferences', 'ignored_warning_types', [])
            settings.pickle()
            if self.presenter is not None:
                self.presenter.refresh()
            # 恢复后列表即时重灌、按钮随之隐藏，状态变化可见，无需 toast
        self._update_restore_button()

    def _update_restore_button(self):
        '''根据当前忽略列表刷新头部「恢复忽略的警告」按钮的显隐与计数。'''
        try:
            ignored = self.build_log.settings.get_value('preferences', 'ignored_warning_types') or []
            if self.view is not None and hasattr(self.view, 'set_restore_visible'):
                self.view.set_restore_visible(bool(ignored), len(ignored))
        except Exception:
            pass

    # ==================== AI 修复集成 ====================
    # 设计见 .trae/documents/ai-fix-agent-integration.md §3.2。
    # 流程：
    #   点按钮 → 组装 prompt → [若 cwd 已信任] 直接执行
    #                            └─→ [否则] 弹预览/确认单弹窗
    #                                  ├─ 用户点「发送」→ 执行 + 可选加信任
    #                                  └─ 用户点「取消」→ 什么都不做
    #   执行：先保存文档（保证磁盘=缓冲区，避免无头改文件触发冲突对话框）
    #        → 无头: 后台线程跑 + idle 回调 toast + 可选自动重构
    #        → 有头: 同步启动外部终端（flatpak 下用 flatpak-spawn --host）
    #   单弹窗即确认：用户点「发送」就是同意启动 Agent，不再叠第二个确认弹窗。

    def on_ai_fix_row_clicked(self, row):
        '''行内 AI 修复按钮点击：取该 row 的数据，调 _initiate_ai_fix(single=True)。'''
        # row 由 make_row 设置 .filename/.line_number/.description/.item_type
        item = (
            getattr(row, 'item_type', 'Error'),
            None,
            getattr(row, 'filename', None),
            getattr(row, 'line_number', -1),
            getattr(row, 'description', ''),
        )
        self._initiate_ai_fix(single=True, item=item)

    def on_ai_fix_all_clicked(self, button):
        '''顶栏 AI Fix All 按钮：批量修复当前在弹窗中可见的所有日志项。

        跟随筛选：发送的内容 = 用户在 Build Log 弹窗里「看到什么」就发什么。
        包括弹窗内的类型筛选 + 搜索框文本 + 文件/类型/行号筛选器。Warning /
        Badbox 也会被纳入，因为有时用户也想修这些（如 Underfull \\hbox 等 badbox）。
        '''
        if self.presenter is None:
            return
        visible_items = self.presenter.get_visible_items()
        if not visible_items:
            self._toast(_('No visible log items to send'))
            return
        self._initiate_ai_fix(single=False, items=visible_items)

    def _initiate_ai_fix(self, single, item=None, items=None):
        '''统一的入口：检查 enabled / 取文档 / 组装 prompt / 信任跳过 / 弹预览。

        Args:
            single: True=单条；False=批量。
            item: 单条时传入的 build_log.items 元组。
            items: 批量时传入的元组列表。
        '''
        settings = self.build_log.settings

        # 1. 全局开关
        if not settings.get_value('preferences', 'ai_fix_enabled'):
            self._toast(_('AI agent is disabled. Enable it in Preferences → General → AI Settings.'))
            return

        # 2. 取构建根文档（构建日志所属文档优先于当前活动文档）
        workspace = self.build_log.workspace
        active_document = workspace.get_active_document()
        build_document = getattr(self.build_log, 'document', None)
        document = build_document if build_document is not None else active_document
        if document is None:
            self._toast(_('No active document'))
            return
        cwd = document.get_dirname()
        if not cwd:
            # 未保存的新文档：无 cwd 无法定位工作目录，也无法写文件
            self._toast(_('Save the document first'))
            return
        open_documents = self._open_documents(workspace, document)
        items_for_save = [item] if single else list(items or [])
        save_documents = self._documents_to_save(
            document, open_documents, items_for_save)

        # 3. 取激活工具配置（agent_runner.resolve_tool_config 优先按 active_tool_name，
        #    找不到或不可用时回退到第一个 _which_on_host 可探测到的工具）。
        # 本地化钩子（agent_runner 模块文档声明）：让返回的提示消息走 gettext。
        agent_runner._ = _
        active_tool_name = settings.get_value('preferences', 'ai_fix_active_tool')
        tools = settings.get_value('preferences', 'ai_fix_tools')
        tool_config = agent_runner.resolve_tool_config(tools, active_tool_name)
        if tool_config is None:
            self._toast(_('No agent tool configured. Add one in Preferences → General → AI Settings.'))
            return

        # 4. 组装 prompt（所有已打开文档读缓冲区，cwd 固定为构建根目录）
        from setzer.ai_fix import prompt_builder
        language = prompt_builder.resolve_language(document)
        interpreter = prompt_builder.resolve_engine(document, language)
        if single:
            prompt = prompt_builder.build_prompt_for_item(
                document, item, cwd=cwd, language=language,
                interpreter=interpreter, open_documents=open_documents)
        else:
            prompt = prompt_builder.build_prompt_for_items(
                document, items, cwd=cwd, language=language,
                interpreter=interpreter, open_documents=open_documents)

        # 5. 信任跳过：精确 / 子树条目可覆盖执行目录或其所属项目根。
        # 执行 cwd 始终保持构建根目录；trust_root 只决定授权记录的位置。
        trust_root = cwd
        resolver = getattr(workspace, 'get_trust_project_dir', None)
        if callable(resolver):
            resolved_root = resolver(document, build_document=document)
            if isinstance(resolved_root, str) and resolved_root:
                trust_root = resolved_root
        trusted_dirs = settings.get_value('preferences', 'ai_fix_trusted_dirs') or []
        if path_helpers.is_location_trusted(trusted_dirs, cwd, trust_root):
            self._execute(prompt, tool_config, cwd, document, save_documents)
            return

        # 6. 未信任：弹预览/确认单弹窗
        parent = self._get_main_window()
        dialog = self._get_preview_dialog()
        dialog.present_for(
            parent=parent,
            prompt=prompt,
            tool_name=tool_config.get('name', 'agent'),
            cwd=cwd,
            trust_root=trust_root,
            on_send_cb=lambda edited_prompt, dont_ask: self._on_send_confirmed(
                edited_prompt, dont_ask, tool_config, cwd, document,
                save_documents, trust_root=trust_root),
        )

    def _open_documents(self, workspace, document):
        '''返回全部已打开文档（含构建根文档），用于读取最新缓冲区内容。'''
        documents = []
        getter = getattr(workspace, 'get_all_documents', None)
        if callable(getter):
            try:
                documents = list(getter() or [])
            except Exception:
                documents = []
        else:
            documents = list(getattr(workspace, 'open_documents', []) or [])
        if document is not None and document not in documents:
            documents.insert(0, document)
        return documents

    def _documents_to_save(self, document, open_documents, items):
        '''构建根文档 + 错误涉及且已打开的文档；发送前全部落盘。'''
        targets = [document] if document is not None else []
        error_paths = set()
        for item in items or []:
            filename = item[2] if len(item) > 2 else None
            if filename:
                try:
                    error_paths.add(os.path.realpath(filename))
                except Exception:
                    error_paths.add(filename)
        for candidate in open_documents or []:
            if candidate is None or candidate in targets:
                continue
            try:
                filename = candidate.get_filename()
            except Exception:
                filename = None
            if not filename:
                continue
            try:
                matches = os.path.realpath(filename) in error_paths
            except Exception:
                matches = filename in error_paths
            if matches:
                targets.append(candidate)
        return targets

    def _on_send_confirmed(self, prompt, dont_ask, tool_config, cwd, document,
                           save_documents=None, trust_root=None):
        '''预览弹窗「发送」回调：可选加信任 + 执行。

        授权记录到项目根而非当前子目录；路径规范化与匹配规则统一由
        helpers.path 处理，避免符号链接导致「加了信任但不生效」。
        '''
        if dont_ask:
            settings = self.build_log.settings
            trusted = settings.get_value('preferences', 'ai_fix_trusted_dirs') or []
            trust_path = trust_root or cwd
            updated = path_helpers.add_trusted_location(trusted, trust_path)
            if updated != list(trusted):
                settings.set_value('preferences', 'ai_fix_trusted_dirs', updated)
                # 立即落盘：这里的设置变更发生在发送操作中，不能等偏好页关闭。
                settings.pickle()
                self._toast(_('Added to trusted projects'))
        self._execute(prompt, tool_config, cwd, document, save_documents)

    def _execute(self, prompt, tool_config, cwd, document, save_documents=None):
        '''执行：先保存涉及文档，再启动有头终端 Agent。

        保存让缓冲区=磁盘：Agent 在终端修改文件后，Setzer 的 2 秒轮询
        （auto_reload_on_external_change）检测到 mtime 变化自动重载。
        若缓冲区有未保存改动，轮询会弹「磁盘已更改」对话框让用户选择。
        '''
        targets = []
        for candidate in [document] + list(save_documents or []):
            if candidate is not None and candidate not in targets:
                targets.append(candidate)
        # 保存文档：无 filename 视为未保存，已检查过，此处兜底再判一次
        if document.get_filename() is None:
            self._toast(_('Save the document first'))
            return
        for target in targets:
            if target.get_filename() is None:
                if target is document:
                    self._toast(_('Save the document first'))
                    return
                continue
            if not target.save_to_disk():
                # 保存失败，中止 AI fix（toast 已由 save_to_disk 弹出）
                return
            # Diff 基线：发送前快照正文（与批注入口同一 helper，失败不阻塞发送）。
            self.build_log.workspace.snapshot_diff_baseline(target, source='ai')

        # agent_runner 的本地化钩子已在 _initiate_ai_fix 设置（发送必经该入口）。
        # VTE 可用且内嵌终端开启：经共享 AgentSession 注入（与批注同一会话，
        # 避免多开）；否则维持外部终端路径。
        from setzer.ai_fix import agent_session as agent_session_module
        settings = self.build_log.settings
        if (agent_session_module.VTE_AVAILABLE
                and settings.get_value('preferences', 'ai_fix_embedded_terminal')):
            agent_session_module._ = _
            workspace = self.build_log.workspace
            session = workspace.get_agent_session(cwd)

            def on_done(success, msg, _session_used):
                if success:
                    workspace.set_show_ai_agent(True)
                    workspace.reveal_agent_terminal()
                self._toast(msg)

            from setzer.ai_fix.agent_sessions import send_with_tool_confirmation
            send_with_tool_confirmation(session, prompt, cwd, on_done=on_done)
            return

        filename = document.get_filename()
        terminal_cmd = settings.get_value('preferences', 'ai_fix_terminal_cmd') or None
        from setzer.ai_fix.agent_sessions import send_external_prompt
        workspace = self.build_log.workspace
        if send_external_prompt(
                workspace, tool_config, prompt, cwd, filename=filename,
                settings=settings, terminal_cmd=terminal_cmd,
                on_done=lambda success, msg, _s: self._toast(msg)):
            return
        success, msg = agent_runner.run_headed(
            tool_config, prompt, cwd, filename, terminal_cmd=terminal_cmd)
        self._toast(msg)

    def _get_preview_dialog(self):
        '''懒加载 PreviewDialog 单例。'''
        if self._preview_dialog is None:
            from setzer.ai_fix.preview_dialog import PreviewDialog
            main_window = self._get_main_window()
            self._preview_dialog = PreviewDialog(main_window)
        return self._preview_dialog

    def _get_main_window(self):
        from setzer.app.service_locator import ServiceLocator
        return ServiceLocator.get_main_window()

    def _toast(self, message):
        '''显示 toast：若弹窗已打开用弹窗的 toast_overlay，否则用主窗口的。'''
        try:
            self._dispatch_toast(Adw.Toast.new(escape_markup(message)))
        except Exception:
            pass  # toast 失败不影响主流程

    def _dispatch_toast(self, toast):
        """把已有 toast 对象派发到正确的 toast_overlay（弹窗已打开则弹窗内，否则主窗口）。"""
        try:
            if self.build_log.is_expanded and self.view is not None and self.view.toast_overlay is not None:
                self.view.toast_overlay.add_toast(toast)
            else:
                main_window = self._get_main_window()
                if main_window is not None and hasattr(main_window, 'toast_overlay'):
                    main_window.toast_overlay.add_toast(toast)
        except Exception:
            pass  # toast 失败不影响主流程
