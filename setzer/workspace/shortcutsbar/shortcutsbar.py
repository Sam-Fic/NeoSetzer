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

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.folder_project import is_beamer_source
from setzer.workspace.shortcutsbar.symbols_popover import SymbolsPopover


class ShortcutsBar(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.view = ServiceLocator.get_main_window().shortcutsbar
        self.symbols_popover = SymbolsPopover(workspace, self.view)

        self.view.button_build_log.set_active(self.workspace.get_show_build_log())
        self.view.button_build_log.connect('clicked', self.on_build_log_button_clicked)

        self.view.button_search.connect('clicked', self.on_find_button_clicked)

        self.workspace.connect('document_removed', self.on_document_removed)
        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('show_build_log_state_change', self.update_buttons)
        self.workspace.connect('root_state_change', self.on_root_state_change)
        # BuildSystem 可能晚于 new_document 才挂接（会话恢复的非活跃文档）：
        # 就绪时若正是当前文档，刷新 Log 按钮错误样式。
        self.workspace.connect('latex_toolchain_ready', self.on_latex_toolchain_ready)

        # Pass-10: build_log_paned 已移除（build_log 改为弹窗）。原 width-changed
        # 监听早已无操作（注释说明），此处一并清理。
        self.document = self.workspace.active_document
        if self.document != None:
            self.document.search.connect('mode_changed', self.update_buttons)
            if self.document.is_buildable_document():
                self.document.build_system.connect('build_state', self.on_build_state)
                self.document.build_system.connect(
                    'latex_interpreter_changed', self.on_latex_interpreter_changed)
            self.view.rebuild_static_more_menu(self.document, self._is_beamer_context())
            # 启动时按当前编译结果初始化错误样式（如会话恢复了一个上次报错的文档）。
            self._refresh_build_log_error_style(self.document)

        # 按钮构造时默认全可见：非 LaTeX 文档 / 没有可构建文档的初始状态必须
        # 在这里收敛一次，不能等后续信号（会话恢复的首个文档不会补发）。
        self.update_buttons()

    def on_document_removed(self, workspace=None, parameter=None):
        if self.workspace.active_document == None:
            if self.document != None:
                self.document.search.disconnect('mode_changed', self.update_buttons)
                if self.document.is_buildable_document():
                    self.document.build_system.disconnect('build_state', self.on_build_state)
                    self.document.build_system.disconnect(
                        'latex_interpreter_changed', self.on_latex_interpreter_changed)
                self._clear_build_log_error_style()
            self.document = None

        self.update_buttons()

    def on_new_active_document(self, workspace=None, parameter=None):
        if self.document != None:
            self.document.search.disconnect('mode_changed', self.update_buttons)
            if self.document.is_buildable_document():
                self.document.build_system.disconnect('build_state', self.on_build_state)
                self.document.build_system.disconnect(
                    'latex_interpreter_changed', self.on_latex_interpreter_changed)

        self.document = self.workspace.active_document
        if self.document != None:
            self.document.search.connect('mode_changed', self.update_buttons)
            if self.document.is_buildable_document():
                self.document.build_system.connect('build_state', self.on_build_state)
                self.document.build_system.connect(
                    'latex_interpreter_changed', self.on_latex_interpreter_changed)
            # 「更多 ▸ Document」里的解释器快照按活动文档重建（不再在展开
            # 菜单时换模型——那会把正在显示的 popover 拆掉）。
            self.view.rebuild_static_more_menu(self.document, self._is_beamer_context())
            # 切换文档后立刻按新文档当前的编译结果刷新错误样式。
            # 关键修复：切换到无 error 的文档时，按钮必须退出红色状态，
            # 而不能残留上一个文档（曾有 error）的红色样式——因为切换文档本身
            # 不会触发 build_state 信号，仅靠 on_build_state 无法纠正残留态。
            self._refresh_build_log_error_style(self.document)

        self.update_buttons()

    def on_root_state_change(self, workspace, state):
        self.update_buttons()
        # 项目根变化会改变 beamer 判定对象（子文档自身没有 \documentclass）。
        if self.document is not None:
            self.view.rebuild_static_more_menu(
                self.document, self._is_beamer_context())

    def _is_beamer_context(self):
        '''「更多」里 Beamer 子菜单的显示条件：根文档的文档类是 beamer。

        判定对象取无副作用的 root-or-active 链（显式项目根优先，否则活跃
        LaTeX 文档），不打开任何文件。取不到 LaTeX 上下文时保守返回 True，
        让非 beamer 误藏只可能发生在判定明确失败之外的场景。
        '''
        target = self.workspace.get_root_or_active_latex_document()
        if target is None:
            return True
        return is_beamer_source(target.get_all_text())

    def on_latex_toolchain_ready(self, workspace, document):
        '''延迟挂接的工具链就绪：若正是当前跟踪的文档，按其（恢复出的）
        编译结果刷新 Log 按钮错误样式。

        build_state 信号连接无需在此补连——shortcutsbar 只连接「活跃文档」
        的 build_system，而激活路径（workspace.set_active_document）保证
        工具链先于 new_active_document 挂接完成。'''
        if self.document is document:
            self._refresh_build_log_error_style(document)

    def on_latex_interpreter_changed(self, *args):
        '''解释器变更后刷新「更多 ▸ Document」里的引擎快照。

        build_system 的 add_change_code 以无参数形式回调（见
        setzer/helpers/observable.py），因此这里只能取 *args 忽略实参。'''
        if self.document is not None:
            self.view.rebuild_static_more_menu(self.document, self._is_beamer_context())

    def update_buttons(self, workspace=None, parameter=None):
        if self.document == None: return

        # 搜索入口合并为一个按钮：无论是 search 还是 replace 模式，都显示按下。
        self.view.button_search.set_active(self.document.search.search_bar_mode in ('search', 'replace'))

        is_latex = self.document.is_latex_document()
        # _base_visible 让 reflow 区分"update_buttons 隐藏"和
        # "reflow overflow 隐藏"——reflow 只 overflow base-visible 的按钮，
        # 不会意外显示被 update_buttons 隐藏的非 latex 按钮。
        for btn in [self.view.sectioning_button, self.view.crossref_button,
                    self.view.bibliography_button, self.view.list_button,
                    self.view.image_button, self.view.table_button,
                    self.view.symbols_button,
                    self.view.math_inline_button, self.view.comment_button,
                    self.view.bold_button, self.view.italic_button]:
            btn._base_visible = is_latex
            btn.set_visible(is_latex)

        root_or_active_buildable = self.workspace.get_root_or_active_buildable_document()
        self.view.button_build_log.set_active(self.workspace.get_show_build_log())
        self.view.button_build_log.set_visible(root_or_active_buildable is not None)
        # 非 LaTeX 文档时静态段为空（见 rebuild_static_more_menu），此时
        # 「更多」只剩一个空菜单，不如整颗隐藏。
        self.view.button_more.set_visible(is_latex)

        # latex 专属按钮可见性变化会改变 left_box 总宽度，需重新计算 overflow
        self.view.request_reflow()

    def on_build_state(self, build_system, message):
        '''构建状态事件到达时按当前计数重上 Log 按钮色（issue #10）。

        不读 message 字符串而读 counts：结果事件总在 set_build_log_items
        之后发出，计数已是本轮最终值；且 '' 事件（中止/自愈）不清色，
        红/黄天然挂到下一次构建结果改写计数为止。'''
        self._refresh_build_log_error_style(self.document)

    def _clear_build_log_error_style(self):
        self.view.button_build_log.remove_css_class('build-log-error')
        self.view.button_build_log.remove_css_class('build-log-warning')

    def _refresh_build_log_error_style(self, document):
        '''根据文档当前的编译结果刷新 build_log 按钮着色：
        - error_count > 0：红（优先）
        - 无 error 但 warning_count > 0：黄（warnings-only 的常驻载体）
        - 未编译过 / 干净构建：清除
        文档切换、工具链就绪与构建结果事件都走这里，使按钮状态始终跟随
        当前活动文档，而非残留上一个文档的视觉状态。'''
        # build_system 可能尚未挂接（延迟工具链的文档在激活前不可能成为
        # 本方法的 document 参数，这里仅防御），无编译结果即无色。
        build_system = getattr(document, 'build_system', None) if document is not None else None
        buildable = (document is not None and document.is_buildable_document()
                     and build_system is not None)
        if buildable and build_system.get_error_count() > 0:
            self.view.button_build_log.add_css_class('build-log-error')
            self.view.button_build_log.remove_css_class('build-log-warning')
        elif buildable and build_system.get_warning_count() > 0:
            self.view.button_build_log.add_css_class('build-log-warning')
            self.view.button_build_log.remove_css_class('build-log-error')
        else:
            self._clear_build_log_error_style()

    def on_build_log_button_clicked(self, toggle_button, parameter=None):
        self.workspace.set_show_build_log(toggle_button.get_active())

    def on_find_button_clicked(self, button=None):
        if button.get_active():
            self.workspace.actions.start_search()
        else:
            self.workspace.actions.stop_search()


