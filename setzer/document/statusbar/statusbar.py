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

'''状态栏控制器：监听文档变化并更新状态栏各字段。

更新时机：
- 光标移动（cursor_position_changed）：行/列、选区词数
- 设置变化（settings_changed）：缩进设置
- 文档加载/语言切换：语言、编码（一次性，构造时即定）
- 构建完成 / 文档切换（build_log_finished_adding）：构建结果指示

每个文档实例拥有自己的 StatusBar（与 Gutter / Search 同模式），
DocumentView 在 Gtk.Stack 中切换时，对应文档的状态栏自然可见，
无需跟踪 active document 切换。
'''

import setzer.document.statusbar.statusbar_viewgtk as statusbar_view
from setzer.helpers.build_status_text import format_build_status, is_clean_build
from setzer.settings.document_settings import DocumentSettings
from setzer.app.ui_zoom import UIZoomManager


# 语言显示名映射：document.language ('latex'/'bibtex') → 展示名
_LANGUAGE_LABELS = {'latex': 'LaTeX', 'bibtex': 'BibTeX', 'typst': 'Typst'}

# 左下角悬浮构建结果大胶囊的基准底边距（md 档 12px，与预览页码指示器一致；
# margin_start 18px 在 StatusBarView 里设置）。
_BUILD_STATUS_MARGIN_BOTTOM = 12
# 监听文档 BottomSheet 宿主的这些属性：peek 摘要条或展开面板出现时按高度
# 顶起胶囊，收起/摘离时回落到默认底边距。与 BuildLogPlacement 监听预览
# 宿主的属性清单一致。
_BUILD_LOG_HOST_INSET_SIGNALS = (
    'notify::open', 'notify::sheet-height',
    'notify::bottom-bar-height', 'notify::reveal-bottom-bar',
)


def build_status_bottom_inset(build_log_host):
    '''构建日志 BottomSheet 当前遮挡编辑器底部的高度（当前设备像素）。

    - hidden（open=False, reveal_bottom_bar=False）：0，胶囊贴编辑器左下角；
    - peek 摘要条（reveal_bottom_bar=True, open=False）：bottom-bar-height；
    - 展开日志（open=True）：sheet-height。
    与 BuildLogPlacement.update_zoom_inset 对预览缩放胶囊的避让口径一致。
    '''
    if build_log_host.get_open():
        return max(0, int(build_log_host.get_sheet_height()))
    if build_log_host.get_reveal_bottom_bar():
        return max(0, int(build_log_host.get_bottom_bar_height()))
    return 0


def sync_build_status_bottom_inset(button, build_log_host):
    '''把胶囊 margin_bottom 同步为「12px 基准边距 + 底部日志遮挡高度」。

    仅在值变化时写入，避免 notify::sheet-height 连续触发时产生冗余布局失效。
    '''
    margin = (UIZoomManager.scale_px(_BUILD_STATUS_MARGIN_BOTTOM)
              + build_status_bottom_inset(build_log_host))
    if button.get_margin_bottom() != margin:
        button.set_margin_bottom(margin)


class StatusBar(object):

    def __init__(self, document):
        self.document = document
        self.source_buffer = document.source_buffer
        self.settings = document.settings
        self.view = statusbar_view.StatusBarView()

        # 哨兵确保首次 update_cursor_fields 一定把初始可见性同步到控件。
        self._last_line_col_text = ''
        self._last_selection_text = False
        self._selection_label_visible = None
        self._disk_warning_kind = None
        self.view.disk_warning_button.connect('clicked', self.on_disk_warning_clicked)
        self.view.recovery_button.connect('clicked', self.on_recovery_clicked)

        # 动态字段：从 document.file_encoding 读取
        self.update_encoding_display()
        self.view.language_label.set_text(
            _LANGUAGE_LABELS.get(document.language, document.language))

        # 初始刷新一次（行/列、缩进、选区、labels/todos 计数、缩放、占位符进度）
        self.update_cursor_fields()
        self.update_indent_field()
        self.update_labels_todos_count()
        self.update_zoom_field()
        self.update_tabstop_field()

        # 监听光标移动：行/列与选区词数都依赖光标位置
        document.connect('cursor_position_changed', self.on_cursor_position_changed)
        # 监听片段会话建立/结束：零宽占位符的「第几个/共几个」只能由会话说
        document.connect('snippet_session_changed', self.on_snippet_session_changed)
        # 监听设置变化：缩进设置（spaces_instead_of_tabs / tab_width）可被用户在偏好中改
        self.settings.connect('settings_changed', self.on_settings_changed)
        # 监听 per-document 设置变化：覆盖值改变时也需刷新缩进显示
        document.connect('document_settings_changed', self.on_document_settings_changed)
        # 监听 parser 完成：labels/todos 数量变化时刷新计数。
        # 注意：'finished_parsing' 由 Parser（document.parser）发出，Document
        # 本身并不转发该信号，因此必须监听 document.parser 而非 document。
        document.parser.connect('finished_parsing', self.on_finished_parsing)

        # 构建结果指示：workspace.build_log 恒指向当前文档的根文档（见
        # workspace.set_build_log），与构建日志弹窗同源。build_log 是进程级
        # 单例，文档关闭时 shutdown() 断开连接，防止阻碍 GC。
        self._build_log = self._get_build_log()
        if self._build_log is not None:
            self._build_log.connect('build_log_finished_adding', self.on_build_log_changed)
            self.view.build_status_button.connect('clicked', self.on_build_status_clicked)
        self._mount_build_status_capsule()
        self.update_build_status_field()

    def _mount_build_status_capsule(self):
        '''把构建结果大胶囊挂到编辑器 overlay 左下角，并连接底部日志高度避让。

        overlay 位于 content_stack 内，切到「文件不可用」页时胶囊随之隐藏。
        BottomSheet 的摘要条/面板画在 content 之上，需同步底部避让高度把胶囊
        顶到日志上方（与预览缩放胶囊同机制）。
        '''
        view = self.document.view
        button = self.view.build_status_button
        self._build_log_host = view.build_log_host
        self._build_log_host_handlers = [
            self._build_log_host.connect(
                signal, self._on_build_log_host_inset_changed)
            for signal in _BUILD_LOG_HOST_INSET_SIGNALS
        ]
        view.overlay.add_overlay(button)
        view.overlay.set_measure_overlay(button, False)
        sync_build_status_bottom_inset(button, self._build_log_host)

    def _on_build_log_host_inset_changed(self, *args):
        '''底部构建日志摘要条/面板的开合或高度变化时同步胶囊底边距。'''
        sync_build_status_bottom_inset(
            self.view.build_status_button, self._build_log_host)

    def on_cursor_position_changed(self, document):
        self.update_cursor_fields()
        # 同一会话内换停靠点不改文本、不换会话，只有光标动；「第几个/共几个」
        # 必须跟着光标刷新，否则 Tab 走两步状态栏还停在 1/3。
        self.update_tabstop_field()

    def on_settings_changed(self, settings, parameter):
        # 设置变化范围广（不止缩进），但状态栏仅关心缩进相关项。
        # parameter 为 (group, key) 元组时精确判断；无参数时全量刷新（廉价）。
        if parameter is None:
            self.update_indent_field()
            return
        group, key = parameter[0], parameter[1]
        if group == 'preferences' and key in ('spaces_instead_of_tabs', 'tab_width'):
            self.update_indent_field()

    def on_document_settings_changed(self, document, parameter):
        preference_key, value = parameter
        if preference_key in ('spaces_instead_of_tabs', 'tab_width'):
            self.update_indent_field()

    def update_cursor_fields(self):
        '''更新行/列与选区词数。光标移动时调用。'''
        # 行/列：get_line/get_line_offset 均为 0-based，显示用 1-based
        insert_mark = self.source_buffer.get_insert()
        iter_at_cursor = self.source_buffer.get_iter_at_mark(insert_mark)
        line = iter_at_cursor.get_line() + 1
        col = iter_at_cursor.get_line_offset() + 1
        # 使用gettext: 行列标签。格式与多数编辑器一致："Ln {line}, Col {col}"
        line_col_text = _('Ln {line}, Col {col}').format(line=line, col=col)
        if line_col_text != self._last_line_col_text:
            self.view.line_col_label.set_text(line_col_text)
            self._last_line_col_text = line_col_text

        # 选区行数：仅有选区时显示。逐像素拖选时同一行数会反复通知光标，
        # 只在文本或可见性变化时更新标签。
        bounds = self.source_buffer.get_selection_bounds()
        selection_text = None
        if len(bounds) == 2 and bounds[0].get_offset() != bounds[1].get_offset():
            start_line = bounds[0].get_line() + 1
            end_line = bounds[1].get_line() + 1
            line_count = end_line - start_line + 1
            # ngettext 处理单复数: "1 line selected" / "N lines selected"
            selection_text = ngettext(
                '{n} line selected', '{n} lines selected', line_count
            ).format(n=line_count)
        if selection_text != self._last_selection_text:
            if selection_text is None:
                self.view.selection_label.set_visible(False)
                self._selection_label_visible = False
            else:
                self.view.selection_label.set_text(selection_text)
                if not self._selection_label_visible:
                    self.view.selection_label.set_visible(True)
                    self._selection_label_visible = True
            self._last_selection_text = selection_text

    def on_snippet_session_changed(self, document, session=None):
        # Observable 只在参数非 None 时传第二个实参（会话结束就是 None），
        # 所以这里必须给默认值。
        self.update_tabstop_field()

    def update_tabstop_field(self):
        '''显示片段占位符进度，会话结束后隐藏。

        零宽占位符把「待填位置」交给光标表达——位置看得见，但「这是一个
        有顺序的填写序列、现在第几个、还有几个」没有别的出口。这一格只在
        会话存活且已停在某个 tabstop 上时出现：``activate=False`` 插入的
        尾巴（``\\begin{`` 自动补全）在用户按下第一次 Tab 之前没有活跃
        停靠点，此时不显示，免得在用户还在打环境名时就报进度。
        '''
        session = self.document.snippet_session
        progress = session.progress() if session is not None else None
        if not progress:
            self.view.tabstop_label.set_visible(False)
            return
        index, total = progress
        text = _('Tab Stop {index}/{total}').format(index=index, total=total)
        self.view.tabstop_label.set_text(text)
        # tooltip 兜住全文（省略号之后仍能读到「第几个/共几个」），再补上按键；
        # 两条 msgid 分开，翻译时不必把进度数字拼进句子里。
        self.view.tabstop_label.set_tooltip_text(
            text + ' · ' + _('Tab: next stop · Shift+Tab: previous stop · Esc: leave'))
        self.view.tabstop_label.set_visible(True)

    def update_indent_field(self):
        '''更新缩进设置标签。'''
        spaces = DocumentSettings.get_effective_value(self.document, self.settings, 'spaces_instead_of_tabs')
        tab_width = DocumentSettings.get_effective_value(self.document, self.settings, 'tab_width')
        if spaces:
            self.view.indent_label.set_text(_('Spaces: {n}').format(n=tab_width))
        else:
            self.view.indent_label.set_text(_('Tabs: {n}').format(n=tab_width))

    def update_encoding_display(self):
        '''更新编码显示。从 document.file_encoding 读取，若有 BOM 则附加提示。'''
        encoding = getattr(self.document, 'file_encoding', 'utf-8')
        has_bom = getattr(self.document, 'has_bom', False)
        display_name = encoding.upper()
        if has_bom:
            display_name += ' (BOM)'
        self.view.encoding_label.set_text(display_name)

    def update_zoom_field(self):
        '''更新状态栏中的应用缩放百分比。

        缩放（UIZoomManager.zoom_level，Ctrl+加/减/0）是全局设置，所有文档
        共享同一值；此处仅读取当前全局值展示，真正的刷新由缩放动作统一触发
        （见 workspace/actions/actions.py 的 _update_zoom_indicators）。
        '''
        self.view.zoom_label.set_text(_('Zoom: {zoom}').format(
            zoom=UIZoomManager.get_zoom_percent()))

    def on_finished_parsing(self, document):
        '''Parser 完成时更新 labels/todos 计数。'''
        self.update_labels_todos_count()

    def _get_build_log(self):
        '''workspace.build_log 单例（ServiceLocator 惰性导入，避免循环导入，
        与 update_labels_todos_count 同样式）。workspace 未就绪时返回 None。'''
        from setzer.app.service_locator import ServiceLocator
        workspace = ServiceLocator.get_workspace()
        return getattr(workspace, 'build_log', None) if workspace is not None else None

    def on_build_log_changed(self, build_log, document_has_been_built):
        '''构建完成或构建日志跟随的根文档变化时刷新构建结果指示。'''
        self.update_build_status_field()

    def update_build_status_field(self):
        '''构建结果指示（彩色胶囊：仅警告为黄，有错误为红）：根文档最近一次构建的错误/警告数，
        与构建日志弹窗数字一致。未构建过、以及 0 错误 0 警告的干净构建
        都隐藏按钮。

        隐藏成功态：成功已由 PDF 换页、预览栏首次成功后自动展开、Log
        按钮不变红表达，状态栏再写一行 "Build succeeded" 是重复信息，还要
        在窄宽度下占掉一个常驻字段。
        保留警告计数：这是警告唯一的常驻出口——Log 按钮只认错误，peek
        摘要条会在下一次构建不命中自动弹出阈值时被收掉（build_log_states.py，
        阈值 mode 决定警告能否续命），行内琥珀底一打字就清空。'''
        document = self._build_log.document if self._build_log is not None else None
        if document is None or not document.build_system.document_has_been_built:
            self.view.build_status_button.set_visible(False)
            return
        data = document.build_system.build_log_data
        error_count = data['error_count']
        warning_count = data['warning_count']
        if is_clean_build(error_count, warning_count):
            self.view.build_status_button.set_visible(False)
            return
        self.view.set_build_status(
            format_build_status(error_count, warning_count), error_count > 0)
        self.view.build_status_button.set_visible(True)

    def on_build_status_clicked(self, button):
        '''点击构建结果指示：展开底部构建日志面板（set_show_build_log 的
        状态写入幂等，已展开时无副作用）。'''
        if self._build_log is not None and self._build_log.document is not None:
            self._build_log.workspace.set_show_build_log(True)

    def show_disk_warning(self, kind):
        '''持续显示外部磁盘状态：kind 为 'changed' 或 'deleted'。'''
        if kind == self._disk_warning_kind:
            return
        self._disk_warning_kind = kind
        if kind == 'deleted':
            text = _('Deleted from Disk')
        else:
            text = _('Changed on Disk')
        self.view.disk_warning_label.set_text(text)
        self.view.disk_warning_button.set_tooltip_text(text)
        self.view.disk_warning_button.set_visible(True)

    def clear_disk_warning(self):
        self._disk_warning_kind = None
        self.view.disk_warning_button.set_visible(False)

    def show_recovery_entry(self, text, tooltip=None):
        '''常驻显示崩溃恢复入口：待处理的崩溃副本属于本文档。

        入口本身不做决定，只把用户带到决策对话框（与外部磁盘变更同一
        范式）：后台检测不抢焦点、不弹模态框。
        '''
        self.view.recovery_label.set_text(text)
        self.view.recovery_button.set_tooltip_text(tooltip or text)
        self.view.recovery_button.set_visible(True)

    def clear_recovery_entry(self):
        '''清除崩溃恢复入口（条目已被处理或不再属于本文档）。'''
        self.view.recovery_button.set_visible(False)

    def on_recovery_clicked(self, button):
        '''用户主动点击后才打开需要做决定的对话框。'''
        self.document.controller.show_recovery_dialog()

    def on_disk_warning_clicked(self, button):
        '''用户主动处理时才打开决策对话框；后台检测本身不抢焦点。'''
        self.document.controller.show_disk_warning_dialog()

    def shutdown(self):
        '''文档关闭时由 document.shutdown 调用：断开与进程级 build_log
        单例及 BottomSheet 宿主的信号连接，否则单例持有本状态栏回调引用，
        已关闭文档无法 GC。'''
        if self._build_log is not None:
            self._build_log.disconnect('build_log_finished_adding', self.on_build_log_changed)
        for handler_id in self._build_log_host_handlers:
            self._build_log_host.disconnect(handler_id)
        self._build_log_host_handlers = []

    def update_labels_todos_count(self):
        '''更新状态栏中的 Labels/Todos 计数标签。
        包含当前文档及其已打开的 LaTeX 子文件。'''
        from setzer.app.service_locator import ServiceLocator
        document = self.document
        workspace = ServiceLocator.get_workspace()
        labels = set()
        todos = set()
        # 当前文档
        for label_name, label_offset in document.parser.symbols.get('labels_with_offset', []):
            labels.add(label_name)
        for todo_text, todo_offset in document.parser.symbols.get('todos_with_offset', []):
            todos.add(todo_text)
        # 已打开的 LaTeX 文档（子文件 / 关联文件）
        if workspace is not None:
            for doc in workspace.open_documents:
                if doc is document and doc.is_latex_document():
                    continue
                if not doc.is_latex_document():
                    continue
                for label_name, label_offset in doc.parser.symbols.get('labels_with_offset', []):
                    labels.add(label_name)
                for todo_text, todo_offset in doc.parser.symbols.get('todos_with_offset', []):
                    todos.add(todo_text)
        self.view.labels_count_label.set_text(_('Labels: {n}').format(n=len(labels)))
        self.view.todos_count_label.set_text(_('To-Dos: {n}').format(n=len(todos)))
