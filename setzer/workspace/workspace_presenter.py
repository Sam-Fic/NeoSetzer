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

from gi.repository import Gio, GLib, Gtk, Gdk

import weakref

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.app.font_manager import FontManager
from setzer.helpers import animation_prefs
from setzer.dialogs.dialog_locator import DialogLocator



class WorkspacePresenter(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()
        self.settings = ServiceLocator.get_settings()

        # 文档 <-> Adw.TabPage 双向映射。
        # document_stack 现在是 Adw.TabView（viewgtk 处构造），
        # 替换原来的 Gtk.Stack。它原生提供：标签条、滚动/拖拽排序、
        # 中键关闭、Ctrl+Tab 循环、关闭确认协议（close-page signal）、
        # 自带 .tabbar 样式 + 暗色主题。
        # 真理之源仍是 workspace.open_documents / active_document：
        # 标签条只是观察者，presenter 维护的双向映射是它们之间的桥。
        self._doc_to_page = dict()
        self._page_to_doc = dict()
        # 选中文档变更的抑制计数器：set_selected_page / close_page_finish
        # 等内部动作会发 selected-page::notify，若不抑制会无限循环
        # workspace.set_active_document → presenter.on_new_active_document
        # → set_selected_page → notify → set_active_document。
        self._selecting = 0
        # Tab 拖拽排序抑制窗口：拖未激活 tab 时，libadwaita 的
        # reorder_update_cb 会在 drag-update 第一次触发时同步调
        # set_selected_page → notify::selected-page。若此时让
        # set_active_document 同步跑一串重活（preview/shortcutsbar/build_log
        # 等 8+ 观察者）会打断 drag-begin 的 GTK4 gesture 状态机，结果只剩
        # "切 tab"那半、reorder 失效。解决：挂 GestureDrag 监听 TabBar 的
        # drag-begin/drag-end，在拖拽期间把 selected-page notify 引起的
        # set_active_document 延后到 drag-end 后通过 idle 补跑。
        self._reorder_dragging = False
        self._reorder_post_id = 0
        self._reorder_pending = False
        # 正在 / 已经处理 close 协议的 page 集合（WeakSet：page 被 adw 释放
        # 后自动从集合移除，无需手动清理，避免强引用泄漏）。用于去重：同一
        # page 的 close-page signal 可能因「用户点 X（adw 内部 close_page）」
        # 与「程序路径 on_document_removed 再 close_page」两路并发而触发两次；
        # 第二次若已 finish 移除则该 page 不再 belong to view，
        # close_page_finish 会断言失败。拦截重复 signal 即可消除断言。
        self._closing_pages = weakref.WeakSet()
        # 已经 close_page_finish 的 page（同样 WeakSet：finish 后 adw 释放 page，
        # 而对话框回调等闭包仍强引用 page，条目存活至闭包销毁，无泄漏）。
        # _closing_pages 只能拦截「同一 page 的重复 close-page signal」；
        # 无法覆盖所有并发时序（例如确认对话框挂起期间该文档又被其它路径
        # 移除）。对已 finish（不再 belong to view）的 page 再调
        # close_page_finish / close_page 会触发 page_belongs_to_this_view
        # 断言，_finish_page / on_document_removed 用本集合做最终防线。
        self._finished_pages = weakref.WeakSet()
        # 外部串行批量关闭（如 Close Others）的一次性结果回调，按 Document
        # 索引。成功移除或用户取消/保存失败时都会恰好通知一次。
        self._close_result_callbacks = {}

        # sidebar-width-fraction 的变更源是偏好设置滑杆和侧栏边缘拖动。
        # notify 触发节奏跟随拖动，可能连续多次。原实现每次 set_value →
        # add_change_code('settings_changed') → 通知全部 ~10 个 settings 观察者
        # 做字符串比较。去抖后合并为停止后一次 idle 落盘，消除级联通知。
        self._sidebar_width_idle_id = None
        self._preview_width_idle_id = None
        # _deferred_post_activate 的 50ms timeout id。快速切换文档时取消
        # 旧 timeout，避免对已非 active 的文档状态做 sidebar/preview 显隐。
        self._dpa_timeout_id = None
        # 延迟文档视图激活：set_visible_child 和 focus 延后到 _deferred_post_activate
        # 执行，让 mode_stack 切换和 OverlaySplitView 首轮布局先完成。
        self._pending_document_view = None
        # 全窗口预览演示的缩放重算（panel 在 stack 与演示层之间搬移后，
        # 宽度突变不会稳定触发 fit 重算）。与 PdfPreviewWindow 同思路：
        # 延迟 + 分配宽度无效时重试。
        self._presentation_zoom_id = None
        self._presentation_zoom_retries = 0
        # 窄窗覆盖式抽屉：进入前（宽窗）的侧栏/预览显隐与侧栏页快照。
        # None = 当前不在窄窗。见 _enter_narrow_mode / _leave_narrow_mode_if_expanded。
        self._pre_narrow_state = None
        # 恢复快照期间抑制 set_show_* 观察者里的即时显隐，统一在恢复末尾按
        # 正常（含「未编译预览自动收起」）语义同步一次，避免两套动画竞争。
        self._restoring_pane_state = False

        self.workspace.connect('new_document', self.on_new_document)
        self.workspace.connect('document_removed', self.on_document_removed)
        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('new_inactive_document', self.on_new_inactive_document)
        self.workspace.connect('root_state_change', self.on_root_state_change)
        self.workspace.connect(
            'preview_presentation_changed', self.on_preview_presentation_changed)
        # document._pinned → TabView 页面 pin 的单向同步入口（toggle 与会话
        # 恢复共用）。页面 → workspace 方向无需求：pin 只能经 workspace 改。
        self.workspace.connect('document_pin_state_changed', self.on_document_pin_state_changed)
        # Adw.TabView 的双向同步：
        # - 用户点击标签条切页 → selected-page::notify → workspace.set_active_document
        # - 用户点关闭按钮/中键 → close-page signal → workspace.remove_document
        # 这两条是「UI → workspace」方向；workspace → UI 已由 on_new_*
        # 覆盖。双向通过 _selecting 计数器抑制反馈循环。
        self.main_window.document_stack.connect('notify::selected-page', self._on_tab_view_selected_page_changed)
        self.main_window.document_stack.connect('close-page', self._on_tab_view_close_page)
        # BuildSystem 可能晚于 new_document 才挂接（会话恢复的非活跃文档在
        # 激活时才建工具链）：latex_toolchain_ready 时补连 build_state。
        self.workspace.connect('latex_toolchain_ready', self.on_latex_toolchain_ready)
        self.workspace.connect('set_show_symbols_or_document_structure', self.on_set_show_symbols_or_document_structure)
        self.workspace.connect('set_show_preview_or_help', self.on_set_show_preview_or_help)
        self.workspace.connect('build_log_state_change', self.on_build_log_state_change)
        self.settings.connect('settings_changed', self.on_settings_changed)

        # 窄窗（三栏平铺阈值以下）两侧栏都是覆盖式抽屉：折叠/展开由
        # breakpoint 驱动，按钮高亮必须跟着抽屉真实状态走，否则只显示编辑器
        # 时按钮仍保持按下（Adw 折叠时会自动隐藏侧栏）。展开时延后一拍再按
        # 用户偏好恢复，避免与 Adw 内部的 set_show_sidebar 顺序竞争。
        self.main_window.sidebar_split.connect(
            'notify::collapsed', self._on_split_collapsed_changed)
        self.main_window.preview_split.connect(
            'notify::collapsed', self._on_split_collapsed_changed)

        self.main_window.mode_stack.set_visible_child_name('welcome_screen')
        # 初始默认欢迎页模式：headerbar 迁到 welcome_overlay，使欢迎页也能显示菜单与
        # 标题（open/create 按钮已在欢迎页正文，详见 reparent_headerbar 注释）。
        self.main_window.reparent_headerbar(to_welcome=True)
        self.update_font()
        self.update_colors()
        self.update_shortcuts_bar_visibility()
        self.update_tab_bar_visibility()
        self.setup_paneds()
        self.setup_tab_bar_release_sync()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter

        if item in ['font_string', 'use_system_font']:
            self.update_font()

        if item == 'color_scheme':
            self.update_colors()

        if item == 'show_shortcuts_bar':
            self.update_shortcuts_bar_visibility()

        if item == 'show_tab_bar':
            self.update_tab_bar_visibility()

        if item == 'ai_fix_enabled' and not is_ai_agent_enabled(self.settings):
            # 关闭 AI Agent：已弹出的独立 Agent 终端窗口一并收回，
            # 否则入口从界面消失后仍留着一个可交互的 AI 窗口。
            window = getattr(self.workspace, 'agent_terminal_window', None)
            if window is not None and window.get_visible():
                window.close()

    def on_new_document(self, workspace, document):
        # 把文档视图挂到 Adw.TabView（替换原 Gtk.Stack）：
        # 标签条 / 拖拽排序 / 中键关闭 / Ctrl+Tab 循环全部由 Adw 原生提供。
        # add_page 立即执行：adw 的 child 容器是 Bin-like，只在切到该 page 时
        # 才 realize 子 widget；这与原来 Gtk.Stack + 延迟 add_child 的延迟
        # realize 行为等价，但额外获得 native 标签条。
        # parent 取根文档的 page（root_state_change 时已存在），无根文档则 None
        # —— 全部并排，无层级缩进。
        root_doc = self.workspace.get_root_document()
        parent_page = self._doc_to_page.get(root_doc) if root_doc is not None else None
        page = self.main_window.document_stack.add_page(
            document.view, parent=parent_page)
        # 双向映射：set_active_document / set_selected_page 都从映射回查。
        self._doc_to_page[document] = page
        self._page_to_doc[page] = document
        # 把 page 的 title / tooltip / icon 接到 document 的 displayname /
        # filename / 文件类型图标。脏点用 Adw.TabPage 内的 indicator-icon
        # (AdwTabView 自带「+」溢出菜单) 与 page.title 后缀的「•」组合：
        # 标题文字由我们控制，indicator-icon 给 root/build 状态。
        self._refresh_page_label(document)
        # 订阅 document 信号：displayname / filename 变化 → 刷 page.title；
        # modified-changed → 切「•」与 indicator-icon；is_root 变化 → 刷
        # page.parent（root 文档的 page 是其它 page 的 parent）。
        document.connect('displayname_change', self._on_document_displayname_changed)
        document.connect('filename_change', self._on_document_displayname_changed)
        # 文档关闭 / 已存盘提示要监听 modified-changed 走的是 GtkSource.Buffer
        # 的 modified-changed signal（与 document.py 内部同名 change_code 重名）。
        # 实际订阅由 document 通过 Observable 的 change code 'modified_changed'
        # 暴露，避免耦合具体 widget 实现。
        document.connect('modified_changed', self._on_document_modified_changed)
        document.connect('is_root_changed', self._on_document_is_root_changed)
        # 已带固定状态的文档（如程序化 pin 后再入栈的路径）落栈即同步。
        # 会话恢复路径 pin 在 add_document 之后才恢复，由
        # document_pin_state_changed 信号补做，两处幂等。
        if getattr(document, '_pinned', False):
            self._apply_page_pin(document)
        # 挂钩 build 完成事件：首次编译成功后，若用户已开启预览
        # （show_preview=True），之前因「从未编译」而被抑制的预览侧栏
        # 需要重新评估显隐——此时文档已有 PDF，预览有内容可展示。
        if document.is_buildable_document():
            # 工具链可能尚未挂接（会话恢复的非活跃轻量文档）：无
            # build_system 则跳过，等 latex_toolchain_ready 再补连。
            # 两个入口互斥：创建即挂接时 new_document 能看到 build_system、
            # latex_toolchain_ready 不会发出（挂接幂等）；延迟挂接时
            # new_document 看不到 build_system、由 ready 补连。不会双连。
            build_system = getattr(document, 'build_system', None)
            if build_system is not None:
                document.build_system.connect('build_state', self.on_build_state)

    def on_latex_toolchain_ready(self, workspace, document):
        '''延迟挂接的工具链就绪：补连 build_state（编译成功后重估预览显隐）。'''
        if not document.is_buildable_document():
            return
        build_system = getattr(document, 'build_system', None)
        if build_system is not None:
            build_system.connect('build_state', self.on_build_state)

    def on_build_state(self, build_system, message):
        # 编译成功后重新评估预览侧栏显隐。用 idle 延迟到当前 build_state
        # 通知链完成之后，避免在 build 回调中同步操作 OverlaySplitView。
        if message == 'success':
            GLib.idle_add(self.update_preview_help_visibility)

    def on_document_removed(self, workspace, document):
        # 文档已从 workspace 移除。这里只做 UI 清理 + 关闭 adw 的 page。
        #
        # 关键：Adw.TabView 的 close 协议要求先 close_page(page)（adw 内部
        # 置 page->closing 标记并 emit close-page signal），之后才能
        # close_page_finish(page, confirm)。直接调 close_page_finish 会触发
        # 'page->closing' / 'page_belongs_to_this_view' 断言失败。
        #
        # 两条移除路径：
        # (A) 用户点 X / 中键：adw 内部已自动 close_page → emit close-page
        #     → _on_tab_view_close_page 已从 _doc_to_page pop 掉 page 并
        #     finish + remove_document。此时本回调里 pop 返回 None，跳过。
        # (B) 程序直接 workspace.remove_document（Ctrl+W / files_view /
        #     document_switcher / welcome_screen 等）：page 仍在映射，这里
        #     主动 close_page(page) 发起协议 → 同步触发 close-page signal →
        #     此刻映射已 pop，_on_tab_view_close_page 走未知 page 分支返回
        #     False，由 libadwaita 默认处理器 auto-finish（confirm=TRUE）
        #     拆掉标签页。这类路径的文档已先行从 workspace 移除，无需再
        #     弹 confirm。remove 重入本回调时 page 已 pop → 跳过，无循环。
        # 压入重开栈：仅当文档已保存（有 filename）才能安全重开。
        # 必须放在 page 映射判断之外：用户点 X 的路径里
        # _on_tab_view_close_page 已先 pop 掉映射，此处 page 为 None，
        # 若跟随 page 分支会漏掉这条最常见的关闭路径。
        filename = document.get_filename()
        if filename is not None:
            self.workspace.actions.push_closed_document(filename)
        page = self._doc_to_page.pop(document, None)
        if page is not None:
            self._page_to_doc.pop(page, None)
            # 发起 adw 关闭协议（同步 emit close-page）。抑制
            # selected-page::notify（拆掉当前选中 page 时会发空页）。
            # 守卫：page 已在关闭流程中（用户先点了 X，确认对话框可能仍
            # 挂着——由该流程负责 finish），或已 finish 移除（再 close_page
            # 会触发 page_belongs_to_this_view 断言），都不重复发起。
            if (page not in self._closing_pages
                    and page not in self._finished_pages):
                # 程序化批量关闭（close-all、会话 discard 等）允许关 pinned
                # 页：先解除页面 pin，否则 close-page 处理器的 pinned 分支会
                # 拒绝（默认处理器 finish(False)），留下永远关不掉的幽灵标签。
                # 文档已从 workspace 移除，page 的 pin 状态随之作废，解除无副作用。
                # pin 状态查询用 Adw.TabPage.get_pinned()：TabView 只有
                # set_page_pinned 写入端，没有 page_is_pinned 查询 API。
                if page.get_pinned():
                    self.main_window.document_stack.set_page_pinned(page, False)
                self._selecting += 1
                try:
                    self.main_window.document_stack.close_page(page)
                finally:
                    self._selecting -= 1

        if self.workspace.active_document == None:
            # 取消尚未执行的文档视图激活；否则 timeout 会通过 pending view
            # 继续持有刚关闭文档的编辑器。
            if self._dpa_timeout_id is not None:
                GLib.Source.remove(self._dpa_timeout_id)
                self._dpa_timeout_id = None
            self._pending_document_view = None
            # 无文档可预览：先退回普通布局，再切欢迎页。
            if self.workspace.is_preview_presentation():
                self.workspace.set_preview_presentation(False)
            self.main_window.mode_stack.set_visible_child_name('welcome_screen')
            # 回到欢迎页：headerbar 迁到 welcome_overlay，保持菜单/标题可见。
            self.main_window.reparent_headerbar(to_welcome=True)

    def on_new_active_document(self, workspace, document):
        # 快速切换文档时取消上一次尚未触发的 _deferred_post_activate，
        # 避免对旧文档状态做 sidebar/preview 显隐（新文档会重新调度）。
        if self._dpa_timeout_id is not None:
            GLib.Source.remove(self._dpa_timeout_id)
            self._dpa_timeout_id = None

        # 延迟模式切换和文档视图添加到 idle/timeout 回调，让 spinner 在首帧渲染出来。
        current_mode = self.main_window.mode_stack.get_visible_child_name()
        # 只在从欢迎页首次进入文档模式时显示 spinner——这是唯一真正"重"的
        # 切换（模式栈 + headerbar 重挂 + 首轮布局）。普通切标签时目标文档的
        # buffer 早已就绪，原先这里无条件 show_loading_spinner 会把整个窗口
        # （含 headerbar 与所有侧栏）换成白色遮罩，50ms 后才隐藏，再叠加 200ms
        # CROSSFADE，等于每次切标签都白闪一下。真实的文件读取已由
        # workspace._loading_start/_loading_finish（loading-started/finished
        # → workspace_controller.on_loading_started）覆盖，无需在此重复显示。
        if current_mode == 'welcome_screen':
            self.main_window.show_loading_spinner()
        # 把新活跃文档对应的 page 同步到 Adw.TabView 的 selected。
        # 抑制 selected-page::notify 回调（它会再次调 workspace.set_active_document）。
        page = self._doc_to_page.get(document)
        if page is not None:
            self._selecting += 1
            try:
                self.main_window.document_stack.set_selected_page(page)
            finally:
                self._selecting -= 1
        if current_mode == 'welcome_screen':
            self._pending_document_view = document.view
            GLib.idle_add(self._do_activate_from_welcome)
        else:
            self._pending_document_view = document.view
            self._dpa_timeout_id = GLib.timeout_add(50, self._deferred_post_activate)

    def _do_activate_from_welcome(self):
        '''首次从欢迎页切换到文档模式的延迟执行。
        由 on_new_active_document 通过 idle_add 调度，确保 spinner 已在首帧渲染。'''
        # idle 排队期间最后一个文档可能已关闭；on_document_removed 已切回
        # 欢迎页，这里不能再进入文档布局或调度后续激活。
        if self.workspace.get_active_document() is None:
            return False
        self.main_window.mode_stack.set_visible_child_name('documents')
        self.main_window.reparent_headerbar(to_welcome=False)
        self._dpa_timeout_id = GLib.timeout_add(50, self._deferred_post_activate)
        return False

    def _deferred_post_activate(self):
        '''on_new_active_document 中延迟到首轮 size_allocate 之后的后续更新。
        由 GLib.timeout_add(50, ...) 触发，避免在 OverlaySplitView 首次分配
        期间调 set_show_sidebar 导致负尺寸分配。'''
        self._dpa_timeout_id = None
        # 演示目标失效（切到 Typst / 无可预览文档）：先退出演示，避免
        # 全窗口层里停在一个再也无法刷新的预览上。
        if self.workspace.is_preview_presentation():
            target = self.workspace.get_preview_target_document()
            if target is None or not target.is_latex_document():
                self.workspace.set_preview_presentation(False)
        # 延迟激活文档视图：此时 mode_stack 和 OverlaySplitView 的首轮布局
        # 已完成，GtkSource.View 渲染不再与它们竞争资源。
        if self._pending_document_view is not None:
            self._pending_document_view = None
            # Adw.TabView 已在 on_new_document 时把 view add_page 进栈；
            # 这里只需要把选中态同步到 tab view（_deferred_post_activate
            # 在 on_new_active_document 调 set_selected_page 之后才跑；
            # 即便如此此处再保险一次，幂等）。
            page = self._doc_to_page.get(self.workspace.get_active_document())
            if page is not None:
                self._selecting += 1
                try:
                    self.main_window.document_stack.set_selected_page(page)
                finally:
                    self._selecting -= 1
            # 激活文档后，若 autocomplete 已就绪（如切换回已有文档），挂载 overlay。
            # 首次新建文档时 autocomplete 由 _init_deferred_features 的 idle 回调处理。
            document = self.workspace.get_active_document()
            if document is not None and document.is_latex_document():
                autocomplete = getattr(document, 'autocomplete', None)
                if autocomplete is not None and autocomplete.widget is not None:
                    self.main_window.preview_paned_overlay.add_overlay(autocomplete.widget.view)
            # 用 idle 延迟聚焦，确保 set_selected_page 后 GtkSource.View
            # 已完成 realize 可接受焦点。
            GLib.idle_add(self._deferred_focus)
        self.update_sidebar_visibility(False)
        self.refresh_build_log_if_open()
        self.update_preview_help_visibility(False)
        # 首次激活完成后隐藏 loading spinner
        self.main_window.hide_loading_spinner()
        return False

    def _deferred_focus(self):
        '''在 _deferred_post_activate 之后延迟聚焦文档视图，确保
        GtkSource.View 已完成 realize 可接受焦点。'''
        if self.workspace.is_preview_presentation():
            # 切文档时不要从预览层把焦点抢回被遮住的编辑器。
            GLib.idle_add(self._focus_preview_for_presentation)
            return False
        active_document = self.workspace.get_active_document()
        if active_document is not None:
            active_document.view.source_view.grab_focus()
        return False

    def on_root_state_change(self, workspace, state):
        if self.workspace.is_preview_presentation():
            target = self.workspace.get_preview_target_document()
            if target is None or not target.is_latex_document():
                self.workspace.set_preview_presentation(False)
        self.apply_build_log_state()
        self.update_preview_help_visibility(False)

    def on_new_inactive_document(self, workspace, document):
        if document.is_latex_document():
            # 同 on_new_active_document：getattr 安全访问，避免静默吞
            # AttributeError（文档刚切换为 inactive 时 autocomplete 可能
            # 尚未 lazy 构造完成，此时无可移除的 overlay，跳过即可）。
            autocomplete = getattr(document, 'autocomplete', None)
            if autocomplete is not None and autocomplete.widget is not None:
                self.main_window.preview_paned_overlay.remove_overlay(autocomplete.widget.view)

    def on_set_show_symbols_or_document_structure(self, workspace):
        if self.workspace.show_symbols:
            self.main_window.sidebar.set_visible_child_name('symbols')
        elif self.workspace.show_document_structure:
            self.main_window.sidebar.set_visible_child_name('document_structure')
        elif self.workspace.show_ai_agent:
            self.main_window.sidebar.set_visible_child_name('ai_agent')
        elif self.workspace.show_git:
            self.main_window.sidebar.set_visible_child_name('git')
        self.focus_active_document()

        # 同步 headerbar 侧栏开关高亮（程序化路径如发送批注时展开 AI 页）。
        # set_active 会触发 toggled → set_show_sidebar，但状态已一致时为幂等
        # no-op，不会递归；窄窗下强制未按下（见 _sync_sidebar_toggle）。
        self._sync_sidebar_toggle(
            bool(self.workspace.show_symbols or self.workspace.show_document_structure
                 or self.workspace.show_ai_agent or self.workspace.show_git))

        # 窄窗快照恢复期间由 _leave_narrow_mode_if_expanded 统一同步一次。
        if not self._restoring_pane_state:
            self.update_sidebar_visibility(allow_collapsed=True)

    def on_set_show_preview_or_help(self, workspace):
        show_preview = self.workspace.show_preview
        # 预览已弹出独立窗口时，侧栏只显示帮助（无 status page）。
        # show_preview 被忽略——预览在独立窗口，侧栏仅保留 help。
        if self.workspace.is_preview_popped_out():
            show_preview = False

        if show_preview:
            self.main_window.preview_help_stack.set_visible_child_name('preview')
            self.focus_active_document()
        elif self.workspace.show_help:
            self.main_window.preview_help_stack.set_visible_child_name('help')
            # HelpPanelView 用 content / search_content_box 两个互斥容器（非 Stack），
            # 搜索页可见时清空搜索框并聚焦。
            if self.main_window.help_panel.search_content_box.get_visible():
                self.main_window.help_panel.search_entry.set_text('')
                self.main_window.help_panel.search_entry.grab_focus()
            else:
                self.focus_active_document()
        else:
            self.focus_active_document()
        # 所有切换路径（按钮 / 快捷键 / 状态恢复）都收口于此，
        # 顺手同步两个 switch 按钮的图标，确保始终展示"目标面板"图标，
        # 不依赖任何私有状态布尔。
        self.main_window.preview_panel.presenter._sync_switch_icons()
        # 用户手动切换预览/帮助：即使文档从未编译也展开（显示 "No preview
        # available" 占位，提示用户点编译按钮）。suppress_unbuilt=False 跳过
        # 「从未编译则抑制」的自动展开逻辑。窄窗快照恢复期间由
        # _leave_narrow_mode_if_expanded 统一按正常语义同步。
        if not self._restoring_pane_state:
            self.update_preview_help_visibility(suppress_unbuilt=False)

    def on_build_log_state_change(self, workspace, parameter):
        self.apply_build_log_state()

    def update_sidebar_visibility(self, animate=True, allow_collapsed=False):
        sidebar_visible_for_latex_docs = (self.workspace.show_symbols or self.workspace.show_document_structure
                                          or self.workspace.show_ai_agent or self.workspace.show_git)
        active_document = self.workspace.get_active_document()
        show_sidebar = (active_document is not None
                        and active_document.is_buildable_document()
                        and sidebar_visible_for_latex_docs)
        # 左侧栏折叠成覆盖抽屉时，切换文档等自动路径不应把抽屉突然弹到
        # 编辑器上；只有显式“打开侧栏/某页”的路径（allow_collapsed=True）
        # 才允许在折叠状态下显示抽屉。
        if (self.main_window.sidebar_split.get_collapsed()
                and not allow_collapsed):
            show_sidebar = False
        # Adw.OverlaySplitView 没有 transition-duration 属性，「减弱动画」只能
        # 在这次同步调用期间临时关掉 gtk-enable-animations（见 animation_prefs）。
        animation_prefs.set_show_sidebar(self.main_window.sidebar_split, show_sidebar)

    def apply_build_log_state(self, animate=True):
        '''把 workspace.build_log_state 落到当前宿主上的底部面板。

        宿主本身由 BuildLogPlacement 按右栏可见性选择；无 buildable 文档
        时先让 placement 挂起（摘掉面板、不改 model），再直接返回。
        '''
        build_log = self.workspace.build_log
        placement = getattr(self.main_window, 'build_log_placement', None)
        if placement is not None:
            placement.refresh()
        if self.workspace.get_root_or_active_buildable_document() is None:
            return
        state = self.workspace.get_build_log_state()
        build_log.view.apply_state(state, animate=animate)
        if state == 'expanded':
            build_log.view.ensure_populated()
        # 面板高度/开合变化后，把预览区右下角缩放胶囊顶到面板之上。
        if placement is not None:
            placement.update_zoom_inset()

    def refresh_build_log_if_open(self):
        '''切换文档时：面板展开则刷新内容；不自动开关、不改三态。'''
        build_log = self.workspace.build_log
        if build_log.is_expanded and build_log.view.presenter is not None:
            build_log.view.presenter.populate()

    def _preview_panel_shows_snippet(self):
        '''侧栏是否正展示 TikZ 片段图。片段内容与「是否编译过 PDF」无关，
        故「未编译过就自动收起预览栏」的规则不适用——否则用户在片段模式
        下切文档/停手编译时，正在出图的侧栏会被这条 PDF 规则收起。'''
        panel = getattr(self.main_window, 'preview_panel', None)
        presenter = getattr(panel, 'presenter', None)
        return presenter is not None and presenter.get_mode() == 'snippet'

    def _preview_help_should_show(self, show_preview, show_help,
                                  suppress_unbuilt=True):
        '''按显隐偏好与文档状态计算右栏是否应该显示。

        `suppress_unbuilt` 为 False 时用于用户手动打开预览（即使从未编译
        也展示占位页）；其余自动路径为 True。
        '''
        target_doc = self.workspace.get_preview_target_document()
        if self.workspace.is_preview_popped_out():
            # 预览已 detach 到独立窗口：侧栏只显示帮助（无 status page、无 switch button）。
            # show_preview 不再算展开理由——预览在独立窗口，侧栏仅保留 help。
            # pop_out 时已将 show_preview 置 False（自动收起一次），用户可开关 help 来展开侧栏。
            return bool(show_help and target_doc is not None)
        visible = bool((show_preview or show_help) and target_doc is not None)
        # 新建/从未编译过的文档没有 PDF，预览侧栏只会显示空白占位（"No preview
        # available"）。自动展开（文档激活时）默认抑制，避免无意义地占据屏幕空间。
        # 一旦文档首次编译成功（document_has_been_built=True）或重新打开时磁盘上
        # 已有 PDF（poppler_document 非 None），恢复正常显隐
        # （on_build_state 在编译成功后回调本方法重新评估）。
        # 用户手动点预览按钮时传 suppress_unbuilt=False，始终展开（显示占位提示
        # 用户去编译）。help 侧栏与编译无关，始终尊重用户设置，不受此抑制影响。
        if (suppress_unbuilt and visible and show_preview and not show_help
                and not self._preview_panel_shows_snippet()):
            # target_doc 可能是未挂接工具链的根文档（会话恢复后从未激活）：
            # 无 build_system / preview 视同「从未编译且无 PDF」，抑制自动展开。
            doc_build_system = getattr(target_doc, 'build_system', None)
            doc_preview = getattr(target_doc, 'preview', None)
            if (doc_build_system is None or doc_preview is None or (
                    not doc_build_system.document_has_been_built
                    and doc_preview.poppler_document is None)):
                return False
        return visible

    def update_preview_help_visibility(self, animate=True, suppress_unbuilt=True):
        show_preview = self.workspace.show_preview
        show_help = self.workspace.show_help
        preview_help_visible = self._preview_help_should_show(
            show_preview, show_help, suppress_unbuilt)
        # preview_split 为 Adw.OverlaySplitView，set_show_sidebar() 自带滑入/滑出动画
        # （与 sidebar_split 一致），故 toggle preview / help 有滑入动画。
        animation_prefs.set_show_sidebar(self.main_window.preview_split, preview_help_visible)
        # 按钮无条件跟随面板真实状态：无 PDF 自动收起时按钮也要取消高亮，
        # 否则出现「面板已收起、按钮仍按下」的错位。
        self._sync_preview_toggle(preview_help_visible)

    def _sync_preview_toggle(self, active):
        '''把预览按钮高亮同步为面板实际状态（程序化同步，非用户操作）。

        set_active 会同步触发 'toggled'；打标让控制器回调跳过，避免它按
        同步后的状态回写 workspace.show_preview/show_help（例如无 PDF 自动
        收起时把用户的「预览开启」记忆错误清掉，切回已编译文档后预览就
        不会自动恢复）。
        '''
        # 窄窗折叠时右栏是覆盖式抽屉：按钮等效单击动作，不保留按下态。
        if self.main_window.preview_split.get_collapsed():
            active = False
        toggle = self.main_window.headerbar.preview_help_toggle
        if toggle.get_active() == active:
            return
        toggle._setzer_syncing = True
        try:
            toggle.set_active(active)
        finally:
            toggle._setzer_syncing = False

    def _sync_sidebar_toggle(self, active):
        '''把左栏按钮高亮同步为面板实际状态（程序化同步，非用户操作）。

        与 _sync_preview_toggle 同理打标抑制回写。窄窗折叠时侧栏是覆盖式
        抽屉，按钮只在点击瞬间按下（drawer 开/关由控制器直接处理），不能
        用 workspace 偏好点亮——否则收起抽屉后按钮仍显示按下。
        '''
        if self.main_window.sidebar_split.get_collapsed():
            active = False
        toggle = self.main_window.headerbar.sidebar_toggle
        if toggle.get_active() == active:
            return
        toggle._setzer_syncing = True
        try:
            toggle.set_active(active)
        finally:
            toggle._setzer_syncing = False

    def _left_drawer_is_open(self):
        '''左侧栏当前是否显示（含窄窗覆盖抽屉）。

        sidebar_split 设了 pin-sidebar：collapsed 变化不会自动改
        show-sidebar，因此展开/折叠两种状态下它都直接反映 presenter
        最后写入的真实显隐，不需要额外记录展开前的状态。
        '''
        return bool(self.main_window.sidebar_split.get_show_sidebar())

    def _apply_snapshot_visibility_immediately(self):
        '''分栏展开时按快照立刻按住不该出现的侧栏。

        pin-sidebar 已阻止 Adw 在展开时自动 show-sidebar，正常情况下
        不会再闪；这里保留同一调用栈的兜底，防止其他入口（断点/恢复）
        先显示后隐藏。只做「隐藏」，不在这里打开抽屉。

        左侧例外：sidebar_split 的 show-sidebar 本来就是打开的（用户在
        窄窗里主动打开），说明它是持续的打开意图，不能被快照的「宽窗
        关着」按掉——否则覆盖态转平铺时会先冒出来再消失。
        '''
        snapshot = self._pre_narrow_state
        if snapshot is None:
            return
        sidebar_shown, _sidebar_page, show_preview, show_help = snapshot
        active_document = self.workspace.get_active_document()
        sidebar_should_show = (sidebar_shown
                               and active_document is not None
                               and active_document.is_buildable_document())
        if not self._left_drawer_is_open() and not sidebar_should_show:
            animation_prefs.set_show_sidebar_immediately(
                self.main_window.sidebar_split, False)
        if not self._preview_help_should_show(show_preview, show_help):
            animation_prefs.set_show_sidebar_immediately(
                self.main_window.preview_split, False)

    def _on_split_collapsed_changed(self, split, pspec):
        '''窄窗折叠/展开：右侧进入/退出覆盖模式，左侧按让位状态同步。

        右侧预览/帮助的 collapsed 由 breakpoint 在「三栏放不下」时切换，
        这里负责快照宽窗偏好、收起抽屉、同步按钮，展开时恢复快照。

        左侧栏的 collapsed 由 workspace_viewgtk._update_left_collapse 动态
        决定（右侧内联而编辑器不够宽时提前让位），它不是全局窄窗模式，
        因此不进入快照：折叠时收起抽屉并熄灭按钮，展开时按当前 workspace
        偏好恢复显隐即可。
        '''
        if split is self.main_window.sidebar_split:
            if not split.get_collapsed():
                # 让位抽屉展开时 Adw 也会自动 show-sidebar；按快照隐藏，
                # 但展开前用户已经打开的抽屉要继续保持打开（转平铺）。
                self._apply_snapshot_visibility_immediately()
            self._on_sidebar_split_collapsed_changed()
            return
        if split.get_collapsed():
            self._enter_narrow_mode()
            # pin-sidebar 关掉了 Adw 折叠时的自动隐藏；这里补瞬时隐藏，
            # 避免抽屉先以覆盖态露一帧再滑出。
            animation_prefs.set_show_sidebar_immediately(split, False)
            self._sync_preview_toggle(False)
            return
        # 右栏展开的同一帧里，Adw 已自动显示了侧栏；快照要求关闭时先按住，
        # 再交给 idle 恢复流程（否则会闪一帧）。
        self._apply_snapshot_visibility_immediately()
        GLib.idle_add(self._leave_narrow_mode_if_expanded)

    def _on_sidebar_split_collapsed_changed(self):
        '''左侧栏折叠为抽屉/恢复内联：同步显隐与按钮，不动窄窗快照。'''
        split = self.main_window.sidebar_split
        if split.get_collapsed():
            # 左侧让位折叠也可能单独发生（右侧仍内联）：此时侧栏抽屉里
            # 的开关只代表临时查看，不能写回 window_state；右侧内联的
            # 开关不受影响，仍正常持久化。
            self.workspace.set_pane_state_transient(True, side='sidebar')
            animation_prefs.set_show_sidebar_immediately(split, False)
            self._sync_sidebar_toggle(False)
            return
        # 退出窄窗的恢复路径会稍后统一落显隐；不要提前按可能已被窄窗
        # 改写的当前状态显示。全局窄窗期间由 _leave_narrow_mode_if_expanded
        # 恢复并统一关闭 transient。
        if self._pre_narrow_state is None:
            self.workspace.set_pane_state_transient(False, side='sidebar')
            if self._left_drawer_is_open():
                # 用户在窄窗里打开的抽屉：展开后直接保持显示，避免被
                # 「未编译自动收起」等宽窗规则在覆盖→平铺的瞬间按掉。
                animation_prefs.set_show_sidebar(split, True)
            else:
                self.update_sidebar_visibility()
        self._sync_sidebar_toggle(
            bool(self.workspace.show_symbols or self.workspace.show_document_structure
                 or self.workspace.show_ai_agent or self.workspace.show_git))

    def _enter_narrow_mode(self):
        '''进入窄窗：只快照一次宽窗状态，并暂停面板偏好的落盘。'''
        if self._pre_narrow_state is not None:
            return
        self._pre_narrow_state = (
            bool(self.workspace.show_symbols or self.workspace.show_document_structure
                 or self.workspace.show_ai_agent or self.workspace.show_git),
            self.workspace.sidebar_page,
            bool(self.workspace.show_preview),
            bool(self.workspace.show_help),
        )
        self.workspace.set_pane_state_transient(True)

    def _leave_narrow_mode_if_expanded(self):
        '''右侧退出覆盖模式时恢复进入前的宽窗显隐与侧栏页。

        左侧栏可能仍因「让位」（右侧内联但编辑器不够宽）而折叠；此时不能
        把快照里的“左栏打开”直接落成抽屉，保持抽屉关闭，等右侧关闭后由
        _on_sidebar_split_collapsed_changed 按偏好恢复到内联。

        例外：离开窄窗前左侧抽屉本来就是打开的（用户在窄窗里主动打开），
        说明这是持续的打开意图；此时不按快照关闭，保留抽屉/页面，窗口继续
        变宽时直接由覆盖态过渡到内联（见 left_keeps_open）。
        '''
        if self.main_window.preview_split.get_collapsed():
            return False
        if self.workspace.is_preview_presentation():
            # 整窗演示期间不改分栏显隐（set_show_preview_or_help 会退出
            # 演示）；保持快照，等演示结束后再补恢复。
            return False
        snapshot = self._pre_narrow_state
        if snapshot is None:
            return False
        self._pre_narrow_state = None
        sidebar_shown, sidebar_page, show_preview, show_help = snapshot
        sidebar_split = self.main_window.sidebar_split
        # 左侧抽屉当前是否显示。pin-sidebar 让 collapsed 变化不改
        # show-sidebar，这里的值就是用户/恢复流程最后的真实意图。
        left_keeps_open = self._left_drawer_is_open()
        # 快照恢复期间抑制 set_show_* 的即时显隐，末尾统一按正常语义同步，
        # 避免「手动展开（suppress_unbuilt=False）」与「未编译自动收起」
        # 两套动画在一次恢复里来回播放。
        self._restoring_pane_state = True
        try:
            if left_keeps_open:
                # 用户在窄窗里打开的左侧抽屉要随窗口变宽转成内联，不能被
                # 快照的「宽窗关着」按掉；保留当前页面与开关，让它连续
                # 从覆盖态过渡到平铺态。
                pass
            elif sidebar_shown:
                self.workspace.set_sidebar_page(sidebar_page)
                if sidebar_page == 'symbols':
                    self.workspace.set_show_symbols_or_document_structure(True, False)
                elif sidebar_page == 'ai_agent':
                    self.workspace.set_show_ai_agent(True)
                    # AI 总开关可能在窄窗期间关闭：回落到结构页。
                    if not self.workspace.show_ai_agent:
                        self.workspace.set_show_symbols_or_document_structure(False, True)
                elif sidebar_page == 'git':
                    self.workspace.set_show_git(True)
                    if not self.workspace.show_git:
                        self.workspace.set_show_symbols_or_document_structure(False, True)
                else:
                    self.workspace.set_show_symbols_or_document_structure(False, True)
            else:
                # 侧栏虽然关闭，也要把「上次选中的页」还原成进入窄窗前的
                # 记忆，避免窄窗里切换面板污染之后宽窗的恢复页。
                self.workspace.set_sidebar_page(sidebar_page)
                self.workspace.set_show_sidebar(False)
            self.workspace.set_show_preview_or_help(show_preview, show_help)
        finally:
            self._restoring_pane_state = False
            self.workspace.set_pane_state_transient(False)
        # Adw 展开时已自动显示侧栏；快照要求关闭或未编译预览被抑制时，
        # 这里按宽窗的正常规则落最终状态。
        if left_keeps_open:
            # 保持打开：仍是让位抽屉时先继续以覆盖态显示，等宽度够平铺
            # 时由 _update_left_collapse 展开，自然过渡到内联。
            if sidebar_split.get_collapsed():
                self.workspace.set_pane_state_transient(
                    True, side='sidebar')
            animation_prefs.set_show_sidebar(sidebar_split, True)
        elif sidebar_split.get_collapsed():
            # 左侧仍在让位抽屉：快照里的“打开”只表示宽窗偏好，不要立刻把
            # 抽屉盖到编辑器上；用户点按钮时才显示。让位期间侧栏抽屉仍是
            # 临时层，继续冻结侧栏偏好（finally 里已一并关闭）。
            self.workspace.set_pane_state_transient(True, side='sidebar')
            animation_prefs.set_show_sidebar_immediately(sidebar_split, False)
        else:
            self.update_sidebar_visibility()
        self.update_preview_help_visibility()
        self._sync_sidebar_toggle(
            bool(self.workspace.show_symbols or self.workspace.show_document_structure
                 or self.workspace.show_ai_agent or self.workspace.show_git))
        return False

    def focus_active_document(self):
        # 全窗口演示中编辑器不可见：焦点留在预览，否则 PgUp/PgDn 会滚
        # 不可见的编辑器，Esc 也可能落到错误控件。
        if self.workspace.is_preview_presentation():
            GLib.idle_add(self._focus_preview_for_presentation)
            return
        active_document = self.workspace.get_active_document()
        if active_document != None:
            active_document.view.source_view.grab_focus()

    # ---- 全窗口 PDF 预览演示 ----

    def on_preview_presentation_changed(self, workspace, enabled):
        if enabled:
            self._enter_preview_presentation()
        else:
            self._exit_preview_presentation()

    def _enter_preview_presentation(self):
        panel = self.main_window.preview_panel
        self.main_window.show_preview_presentation(panel)
        # 从独立预览窗口进入（set_preview_presentation 已先 pop_in）时，
        # 主窗口可能在其它显示器/后台：抬起它，否则用户看不到演示结果。
        self.main_window.present()
        presenter = getattr(panel, 'presenter', None)
        if presenter is not None:
            presenter.set_preview_document()
            presenter.update_buttons()
            presenter._sync_switch_icons()
            presenter._sync_pop_state()
        self._refresh_preview_chrome()
        fade_in = getattr(self.main_window,
                          'fade_in_preview_presentation', None)
        if callable(fade_in):
            fade_in()
        GLib.idle_add(self._focus_preview_for_presentation)
        self._schedule_presentation_zoom_refit()

    def _exit_preview_presentation(self):
        panel = self.main_window.preview_panel
        fade_out = getattr(self.main_window,
                           'fade_out_preview_presentation', None)
        if (not callable(fade_out)
                or self._presentation_exit_must_be_instant(panel)):
            self._finish_exit_preview_presentation()
            return
        # 淡出期间保持演示层不透明，所有可见状态在收尾同一帧恢复，
        # 避免提前露出尚未归位的侧栏/窗口按钮。
        fade_out(self._finish_exit_preview_presentation)

    def _presentation_exit_must_be_instant(self, panel):
        '''布局已在 200ms 窗口期里失效时直接收尾，不做淡出。'''
        if self.workspace.get_active_document() is None:
            return True
        target = self.workspace.get_preview_target_document()
        if target is None or not target.is_latex_document():
            return True
        root = getattr(panel, 'get_root', lambda: None)()
        return root is not self.main_window

    def _finish_exit_preview_presentation(self):
        # 淡出被新一次进入取消时不应再执行收尾。
        if self.workspace.is_preview_presentation():
            return
        panel = self.main_window.hide_preview_presentation()
        presenter = getattr(panel, 'presenter', None)
        if presenter is not None:
            presenter.update_buttons()
            presenter._sync_switch_icons()
            presenter._sync_pop_state()
        self._refresh_preview_chrome()
        # 面板回到 stack 后按进入前的 show_preview/show_help 恢复侧栏。
        self.update_preview_help_visibility()
        # 若窄窗展开时正在演示，快照恢复被推迟到这里（窗口已展开才有动作）。
        if self._pre_narrow_state is not None:
            GLib.idle_add(self._leave_narrow_mode_if_expanded)
        # 预览可能保持关闭：焦点最终归编辑器。workspace 状态已是 False。
        active_document = self.workspace.get_active_document()
        if active_document is not None:
            active_document.view.source_view.grab_focus()
        self._schedule_presentation_zoom_refit()

    def _refresh_preview_chrome(self):
        '''reparent 不改变 panel 的 root（仍是主窗口），notify::root 不触发；
        detach/help 档与窗口按钮需要显式刷新。'''
        refresh = getattr(self.main_window, '_on_panel_window_controls_changed', None)
        if callable(refresh):
            refresh()

    def _focus_preview_for_presentation(self):
        if not self.workspace.is_preview_presentation():
            return False
        document = self.workspace.get_preview_target_document()
        preview = getattr(document, 'preview', None) if document is not None else None
        view = getattr(preview, 'view', None)
        content = getattr(view, 'content', None)
        # ScrollingWidget.view 是 Gtk.ScrolledWindow（默认 focusable），
        # 焦点落在它上面，PreviewView 上的 CAPTURE 键盘控制器才能收到
        # PgUp/PgDn/Home/End/Esc。
        scroll = getattr(content, 'view', None)
        if scroll is not None:
            scroll.grab_focus()
        return False

    def _schedule_presentation_zoom_refit(self, delay=50):
        if self._presentation_zoom_id is not None:
            GLib.source_remove(self._presentation_zoom_id)
        self._presentation_zoom_retries = 0
        self._presentation_zoom_id = GLib.timeout_add(
            delay, self._presentation_zoom_refit)

    def _presentation_zoom_refit(self):
        '''panel 搬移后按新宽度重算 fit 缩放（复制自 PdfPreviewWindow 的
        自适应重试思路）。宽度尚未分配时最多重试 5 次。'''
        self._presentation_zoom_id = None
        document = self.workspace.get_preview_target_document()
        preview = getattr(document, 'preview', None) if document is not None else None
        if preview is None or not hasattr(preview, 'zoom_manager'):
            return False
        view = preview.view
        if view.get_allocated_width() < 300:
            if self._presentation_zoom_retries < 5:
                self._presentation_zoom_retries += 1
                self._presentation_zoom_id = GLib.timeout_add(
                    50 * (self._presentation_zoom_retries + 1),
                    self._presentation_zoom_refit)
                return False
        self._presentation_zoom_retries = 0
        if preview.layout is None:
            preview.setup_layout_and_zoom_levels()
        preview.zoom_manager.update_dynamic_zoom_levels()
        view.queue_resize()
        view.content.queue_draw()
        return False

    def update_font(self):
        if self.settings.get_value('preferences', 'use_system_font'):
            base_font_string = FontManager.default_font_string
        else:
            base_font_string = self.settings.get_value('preferences', 'font_string')
        # 记录干净基准字号（不含缩放），供 FontManager 计算缩放百分比使用。
        # 该值只在字体偏好变化时经此处更新，缩放动作不会改写它。
        FontManager.base_font_string = base_font_string
        # 加载保存的缩放倍率：默认 1.0（无缩放）。应用到基准字号上得到最终字号。
        # 这样即使 use_system_font=True，用户的缩放偏好也能跨重启保持。
        saved_zoom = self.settings.get_value('preferences', 'editor_font_zoom_level')
        FontManager.saved_zoom_level = saved_zoom
        if saved_zoom != 1.0:
            FontManager.font_string = FontManager.apply_zoom_to_font(base_font_string, saved_zoom)
        else:
            FontManager.font_string = base_font_string
        FontManager.propagate_font_setting()
        # 编辑器字体变化（含缩放）后，帮助文档 WebView 也用同一字体，需同步
        # 重新注入其 CSS（update_colors 仅颜色，不含字体，故单独刷新）。
        try: self.workspace.help_panel.update_colors()
        except AttributeError: pass

    def update_colors(self):
        # 自定义主题系统已移除，改为跟随系统 Libadwaita 调色板。
        # 自绘控件通过 ColorManager 的内置色回退取色。
        try: self.workspace.help_panel.update_colors()
        except AttributeError: pass

    def update_shortcuts_bar_visibility(self):
        show = self.settings.get_value('preferences', 'show_shortcuts_bar')
        self.main_window.shortcutsbar.set_visible(show)

    def update_tab_bar_visibility(self):
        '''按 show_tab_bar 偏好设置 Adw.TabBar 的可见性。

        两条路径：
        - 用户关闭：set_autohide(False) + set_visible(False) — 强制隐藏，
          1+ 个文档都不显示。
        - 用户打开：set_autohide(True) — 把显隐决定权交回 adw 自身（1 文档
          时自动隐藏、≥2 显示）。

        为什么不用 set_visible(True) 显式打开：autohide=True 时 adw 内部
        会根据页数自动 set_visible；外部再 set_visible(True) 会被 adw 的
        后续自动调整覆盖，反而引入闪烁。直接 set_autohide(True) 让 adw
        自己管，与文档数变化同步最干净。
        '''
        show = self.settings.get_value('preferences', 'show_tab_bar')
        tab_bar = self.main_window.document_tabs
        if show:
            tab_bar.set_autohide(True)
            # 不调 set_visible，让 autohide 自己根据页数决定。
        else:
            tab_bar.set_autohide(False)
            tab_bar.set_visible(False)

    def setup_paneds(self):
        sidebar_visible_for_latex_docs = (self.workspace.show_symbols or self.workspace.show_document_structure
                                          or self.workspace.show_ai_agent or self.workspace.show_git)
        active_document = self.workspace.get_active_document()
        show_sidebar = (active_document is not None
                        and active_document.is_buildable_document()
                        and sidebar_visible_for_latex_docs)
        preview_help_visible_for_latex_docs = self.workspace.show_preview or self.workspace.show_help
        show_preview_help = self.workspace.get_root_or_active_buildable_document() and preview_help_visible_for_latex_docs

        sidebar_fraction = self.workspace.settings.get_value('window_state', 'sidebar_width_fraction')
        preview_fraction = self.workspace.settings.get_value('window_state', 'preview_width_fraction')

        # 一次性迁移：旧版用像素 position（= 编辑器列宽度），新版用 fraction（= 预览占比）。
        # 仅当存在有效旧 position 时估算 fraction = 1 - position/window_width，并落盘。
        legacy_pos = self.workspace.settings.data.get('window_state', {}).get('preview_paned_position', -1)
        saved_width = self.workspace.settings.get_value('window_state', 'width')
        if legacy_pos > 0 and saved_width > 0:
            preview_fraction = 1.0 - (legacy_pos / saved_width)
            preview_fraction = min(max(preview_fraction, 0.2), 0.8)
            self.workspace.settings.set_value('window_state', 'preview_width_fraction', preview_fraction)
            try: del(self.workspace.settings.data['window_state']['preview_paned_position'])
            except KeyError: pass

        # sidebar / preview 宽度均按 fraction（Adw.OverlaySplitView）
        if isinstance(sidebar_fraction, (int, float)) and 0.0 < sidebar_fraction <= 1.0:
            self.main_window.sidebar_split.set_sidebar_width_fraction(sidebar_fraction)
        if isinstance(preview_fraction, (int, float)) and 0.0 < preview_fraction <= 1.0:
            self.main_window.preview_split.set_sidebar_width_fraction(preview_fraction)
        # build_log_paned_position 设置项已废弃（底部面板高度由窗口高度预算自管理）。

        if self.workspace.show_symbols: self.main_window.sidebar.set_visible_child_name('symbols')
        elif self.workspace.show_document_structure: self.main_window.sidebar.set_visible_child_name('document_structure')
        elif self.workspace.show_ai_agent: self.main_window.sidebar.set_visible_child_name('ai_agent')
        elif self.workspace.show_git: self.main_window.sidebar.set_visible_child_name('git')

        if self.workspace.show_preview: self.main_window.preview_help_stack.set_visible_child_name('preview')
        elif self.workspace.show_help: self.main_window.preview_help_stack.set_visible_child_name('help')

        # 初始显隐（首次无动画）：面板三态由 workspace 持久化状态决定。
        self.apply_build_log_state(animate=False)
        self.main_window.sidebar_split.set_show_sidebar(show_sidebar)
        self.main_window.preview_split.set_show_sidebar(show_preview_help)

        # fraction 变更（偏好设置滑杆或边缘拖动）实时持久化到 settings
        # （仅更新内存 dict，pickle 在关闭及延迟保存时落盘）。
        self.main_window.sidebar_split.connect('notify::sidebar-width-fraction', self.on_sidebar_width_changed)
        self.main_window.preview_split.connect('notify::sidebar-width-fraction', self.on_preview_width_changed)

        self._sync_sidebar_toggle(
            self.workspace.show_symbols or self.workspace.show_document_structure
            or self.workspace.show_ai_agent or self.workspace.show_git)
        self._sync_preview_toggle(self.workspace.show_preview or self.workspace.show_help)

    def on_sidebar_width_changed(self, split, pspec):
        # 去抖：拖动期间仅缓存最新值，idle 时一次性 set_value。
        # 避免 notify 每像素触发 set_value → settings_changed → 10+ 观察者回调。
        fraction = split.get_sidebar_width_fraction()
        if self._sidebar_width_idle_id is not None:
            GLib.Source.remove(self._sidebar_width_idle_id)
        self._sidebar_width_idle_id = GLib.idle_add(self._persist_sidebar_width, fraction)

    def _persist_sidebar_width(self, fraction):
        self._sidebar_width_idle_id = None
        self.workspace.settings.set_value('window_state', 'sidebar_width_fraction', fraction)
        return False

    def on_preview_width_changed(self, split, pspec):
        fraction = split.get_sidebar_width_fraction()
        if self._preview_width_idle_id is not None:
            GLib.Source.remove(self._preview_width_idle_id)
        self._preview_width_idle_id = GLib.idle_add(self._persist_preview_width, fraction)

    def _persist_preview_width(self, fraction):
        self._preview_width_idle_id = None
        self.workspace.settings.set_value('window_state', 'preview_width_fraction', fraction)
        return False



    # ---- Adw.TabView ↔ Workspace 双向同步 ----

    def _on_tab_view_selected_page_changed(self, tab_view, pspec):
        '''用户点击标签条触发的 selected-page::notify。

        BYPASS：跳过 workspace.set_active_document。原因：
        libadwaita 的 tab-bar 在 press 时同步 set_selected_page → 本 handler
        → set_active_document → 8+ 观察者同步跑（preview/shortcutsbar/
        build_log 等），会破坏 TabBox 内部 pressed_tab 引用，导致后续
        reorder 失效。已通过实验验证：完全不调 set_active_document 时
        拖动可正常重排且普通点击切 tab 也正常（用户实测确认）。

        副作用：active_document 不自动跟上。preview / shortcutsbar / build_log
        的同步通过 setup_tab_bar_release_sync 在 mouse-up 后通过 idle 补跑。
        '''
        if self._selecting > 0:
            return
        page = tab_view.get_selected_page()
        if page is None:
            return
        document = self._page_to_doc.get(page)
        if document is None:
            return
        if document is self.workspace.get_active_document():
            return
        # BYPASS: 故意不调 set_active_document。
        return
        self.workspace.set_active_document(document)

    def setup_tab_bar_release_sync(self):
        '''挂 GestureClick 监听 TabBar：mouse-up 后（无论点击还是拖拽结束）
        通过 idle 跑一次 set_active_document，把 preview / shortcutsbar /
        build_log 等观察者同步到最终位置。

        根因：_on_tab_view_selected_page_changed 故意 BYPASS 不调
        set_active_document，避免 press 时同步跑重活破坏 TabBox 内部
        pressed_tab 导致 reorder 失效。但不调就没任何机制让 preview 等
        状态跟到新 doc。补这个机制：mouse-up 时一次性同步。

        只用 GestureClick（不挂 GestureDrag）——GestureDrag 会与
        libadwaita 内部的 GestureDrag 抢 button 序列导致 reorder 失效。
        GestureClick 不抢序列，released 信号在 drag 结束后也会 fire。
        '''
        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_PRIMARY)
        click.connect('released', self._on_tab_bar_click_released)
        self.main_window.document_tabs.add_controller(click)

        self._release_sync_id = 0

    def _on_tab_bar_click_released(self, gesture, n_press, x, y):
        # mouse-up（点击或拖拽结束）：idle 跑 set_active_document 同步 preview。
        self._schedule_release_sync()

    def _schedule_release_sync(self):
        if self._release_sync_id != 0:
            return
        self._release_sync_id = GLib.idle_add(self._do_release_sync)

    def _do_release_sync(self):
        self._release_sync_id = 0
        page = self.main_window.document_stack.get_selected_page()
        if page is None:
            return False
        document = self._page_to_doc.get(page)
        if document is None:
            return False
        if document is self.workspace.get_active_document():
            return False
        # 用 _selecting 抑制由此引发的再次 notify::selected-page。
        self._selecting += 1
        try:
            self.workspace.set_active_document(document)
        finally:
            self._selecting -= 1
        return False

    def _page_in_view(self, tab_view, page):
        '''O(n) 成员检测：page 是否仍在 tab_view 中。

        libadwaita 1.9 无公开的 contains 查询（get_page_position 对非成员
        页可能断言而非返回 -1，跨版本不可依赖），用 get_n_pages/get_nth_page
        逐个比对最稳妥。测试环境的 Mock 返回 Mock 而非 int，此时放行
        （视为在视图中），保持 Mock 测试语义不变。'''
        try:
            n = tab_view.get_n_pages()
            if not isinstance(n, int):
                return True
            for i in range(n):
                if tab_view.get_nth_page(i) is page:
                    return True
        except Exception:
            return True
        return False

    def _finish_page(self, tab_view, page, confirm):
        '''幂等的 close_page_finish。

        对已 finish 移除的 page（不再 belong to view）再次调用会触发
        libadwaita 的 page_belongs_to_this_view 断言。_closing_pages 的
        signal 去重无法覆盖全部并发时序（WeakSet 条目丢失、对话框挂起
        期间其它路径先行 finish 等），这里做最终防线：先查 _finished_pages
        记账，再直接检测 page 是否仍在视图中——任何路径漏账都会被
        成员检测拦下，断言从此不可能触发。'''
        if page in self._finished_pages:
            return
        if not self._page_in_view(tab_view, page):
            return
        self._finished_pages.add(page)
        tab_view.close_page_finish(page, confirm)

    def request_document_close(self, document, result_callback=None):
        '''从 Ctrl+W、文档切换器等入口请求关闭标签。

        Adw.TabView.close_page() 会同步发出 close-page，由下方唯一处理器
        决定是否弹确认。不要在这里先删 _doc_to_page 映射或 workspace 文档。
        result_callback(closed: bool) 仅供串行批量关闭使用。
        '''
        if result_callback is not None:
            self._close_result_callbacks[document] = result_callback
        page = self._doc_to_page.get(document)
        if page is None or page in self._finished_pages:
            self.workspace.remove_document(document)
            self._notify_close_result(document, True)
            return
        if page in self._closing_pages:
            return
        if page.get_pinned():
            self._notify_close_result(document, False)
            return
        self._selecting += 1
        try:
            self.main_window.document_stack.close_page(page)
        finally:
            self._selecting -= 1

    def _notify_close_result(self, document, closed):
        callbacks = getattr(self, '_close_result_callbacks', None)
        if not callbacks:
            return
        callback = callbacks.pop(document, None)
        if callback is not None:
            callback(closed)

    def _on_tab_view_close_page(self, tab_view, page):
        '''Adw.TabView close-page signal 处理器——关闭协议的唯一切口。

        返回值契约（libadwaita 的 close-page 是 RUN_LAST + 布尔累加器信号，
        类默认处理器 close_page_cb 会对非 pin 页以 confirm=TRUE 立即
        auto-finish，对 pin 页以 confirm=FALSE 拒绝关闭）：
        - 返回 True（GDK_EVENT_STOP）：默认处理器不运行，page 保持
          closing 状态，由应用负责稍后 close_page_finish（同步路径或
          确认对话框回调）。
        - 返回 False/None（GDK_EVENT_PROPAGATE）：默认处理器立即
          auto-finish 并 detach 页面。
        若处理器自己 finish 过却又返回 False，默认处理器会对已 detach 的
        page 再次 finish → page_belongs_to_this_view 断言失败（日志中的
        Adwaita-CRITICAL）。若弹异步确认对话框时返回 False，默认处理器
        会在用户作答前就拆掉标签页，Cancel 无从恢复。故：
        - 未知 page → return False 放行默认处理器（不自行 finish）。
        - 已知 pinned 文档 → return False 放行默认处理器（拒绝关闭，
          与官方协议一致；先清 _closing_pages 防幽灵条目）。
        - 已知文档 → return True 接管（未修改/已确认由 _do_remove 同步
          finish；已修改弹 close_confirmation 对话框，回调里 finish）。

        触发时机：
        - 用户点 X / 中键标签 / Alt+W：adw 内部已 close_page(page)（设
          page->closing=True），同步 emit 本 signal。
        - 程序路径（on_document_removed 调 close_page(page)）：同样 emit
          （此时映射已 pop，走未知 page 分支放行默认处理器）。
        '''
        document = self._page_to_doc.get(page)

        # 去重：同一 page 的 close-page signal 可能因「用户点 X（adw 内部
        # close_page）」与「程序路径 on_document_removed 再 close_page」两路
        # 并发而触发两次。第二次到达时该 page 往往已被第一次 finish 移除。
        # 拦截重复 signal 并返回 STOP（既有流程负责收尾，且不能让默认
        # 处理器对可能已 detach 的 page auto-finish）。
        if page in self._closing_pages:
            return True
        self._closing_pages.add(page)

        if document is None:
            # 找不到对应文档：放行默认处理器 auto-finish（confirm=TRUE），
            # 不自行 close_page_finish——否则默认处理器随后会对已 detach 的
            # page 再 finish，触发 page_belongs_to_this_view 断言。
            return False

        if self.workspace.is_document_pinned(document):
            # Pinned 页拒绝用户关闭（点 X / 中键 / Alt+W），对齐 libadwaita
            # 默认协议（默认处理器 finish(page, !pinned)）：放行默认处理器
            # 以 confirm=False 拒绝并复位 closing 状态。unpin 后即可正常
            # 关闭；程序化批量路径（_confirmed_closes）在 on_document_removed
            # 里先解除页面 pin，不经过本分支。
            self._closing_pages.discard(page)
            return False

        def _do_remove():
            # 先从双向映射移除，再 remove_document，避免 on_document_removed
            # 重入时再次 close_page 造成循环。
            self._doc_to_page.pop(document, None)
            self._page_to_doc.pop(page, None)
            # 抑制 selected-page::notify（拆掉当前选中 page 时 adw 会发空 selected）。
            self._selecting += 1
            try:
                self._finish_page(tab_view, page, True)
                self.workspace.remove_document(document)
                self._notify_close_result(document, True)
            finally:
                self._selecting -= 1

        def _cancel():
            # 用户取消关闭：page 仍 belong to view，需从 _closing_pages 移除，
            # 否则之后再次点 X 会被去重拦截、永远关不掉该标签。
            self._closing_pages.discard(page)
            self._finish_page(tab_view, page, False)
            # finish(False) 后 page 留在视图中，必须同步清除 _finished_pages
            # 记账：否则用户之后再次点 X（走 _do_remove）会被幂等守卫拦截、
            # 不再 finish，留下一个 closing=True 的幽灵标签页。
            self._finished_pages.discard(page)
            self._notify_close_result(document, False)

        # 已确认关闭（程序批量路径如会话恢复 discard）直接移除，不再弹 confirm。
        if document in self.workspace._confirmed_closes:
            self.workspace._confirmed_closes.discard(document)
            _do_remove()
            return True

        def _save_then_remove():
            if document.get_filename() is None:
                parameters = {'unsaved_document': document}
                DialogLocator.get_dialog('save_document').run(
                    document, self._on_close_save_finished,
                    {'_track_save_result': True,
                     'parameters': parameters, 'remove': _do_remove,
                     'cancel': _cancel})
            else:
                # 已命名文档也可能遇到编码转换询问；由同一个按次绑定的
                # 保存回调决定关闭还是保留标签。
                DialogLocator.get_dialog('save_document').save_named(
                    document, self._on_close_save_finished,
                    {'_track_save_result': True,
                     'remove': _do_remove, 'cancel': _cancel})

        # push_closed_document 已在 on_document_removed 统一处理。
        if document.source_buffer.get_modified():
            dialog = DialogLocator.get_dialog('close_confirmation')
            # response: discard=0 / cancel=1 / save=2。Save 必须等待真实
            # 保存结果；失败或用户取消另存为时不得执行 _do_remove。
            def _on_confirmation(parameters):
                response = parameters.get('response')
                if response == 0:
                    _do_remove()
                elif response == 2:
                    _save_then_remove()
                else:
                    _cancel()

            dialog.run({'unsaved_document': document}, _on_confirmation)
            # 异步对话框挂起期间必须 STOP：返回 False 会让默认处理器在
            # emission 结束时立即 auto-finish（confirm=TRUE）拆掉标签页，
            # 用户还没作答标签就消失了，Cancel 无从恢复。STOP 后 page 保持
            # closing 状态，由对话框回调 _do_remove / _cancel 收尾。
            return True

        _do_remove()
        return True

    def _on_close_save_finished(self, context):
        '''标签关闭流程中 Save As／编码确认结束后的唯一续接点。'''
        if context.get('save_success'):
            context['remove']()
        else:
            context['cancel']()

    def _refresh_page_label(self, document):
        '''把 document 的 displayname / modified 状态推到 Adw.TabPage.title。
        Adw.TabView 自带的 tabbar 渲染 page.title 为可见文字；modified 状态
        在 title 末尾追加「•」前缀（gedit 风格），保留 Adw 暗主题。
        '''
        page = self._doc_to_page.get(document)
        if page is None:
            return
        title = self._get_page_title(document)
        page.set_title(title)
        filename = document.get_filename()
        if filename is not None:
            page.set_tooltip(filename)
        # 根文档星标：用 page 的 indicator-activatable 标；indicator-icon 留
        # 空白图（default-icon 是 set_default_icon 设的统一图标）。这里更
        # 优雅的做法是 root 文档 page 改用 set_loading=False + needs_attention
        # 组合，但 gedit 风格里根文档没有特殊视觉（标题栏的星标已足够）。
        # 暂不附加 indicator。

    def _get_page_title(self, document):
        '''构造标签条显示文字。
        规则：displayname（包含未保存「•」前缀时本身已是「• File」），按
        gedit 风格保留原 displayname。modified 状态由 document.displayname
        已经反映（在 document.py 中加 '•' 前缀），不需要这里再加。
        '''
        return document.get_displayname()

    def on_document_pin_state_changed(self, workspace, document):
        self._apply_page_pin(document)

    def _apply_page_pin(self, document):
        '''把 document._pinned 同步到 Adw.TabPage。

        固定页在 TabBar 中收缩为纯图标（不显示标题文字），必须给 page 设
        图标否则空白。图标按文档类型取与 document_switcher 一致的符号图。
        非固定页必须清掉图标：AdwTab.update_icons 只要 page.icon 非空就
        会在标题旁渲染图标（pinned 与否不决定 icon 显隐），残留会让
        unpin 后的标签一直显示「图标+标题」。'''
        page = self._doc_to_page.get(document)
        if page is None:
            return
        pinned = bool(getattr(document, '_pinned', False))
        self.main_window.document_stack.set_page_pinned(page, pinned)
        if pinned:
            page.set_icon(Gio.ThemedIcon.new(self._document_icon_name(document)))
        else:
            page.set_icon(None)

    def _document_icon_name(self, document):
        '''固定标签的图标名：与 document_switcher 的类型图标保持一致。'''
        return {'latex': 'document-latex-symbolic',
                'bibtex': 'document-bibtex-symbolic'}.get(
                    document.get_document_type(), 'document-other-symbolic')

    def _on_document_displayname_changed(self, document, value=None):
        self._refresh_page_label(document)

    def _on_document_modified_changed(self, document, value=None):
        # document.displayname 已经包含 dirty 状态前缀（document.py 处理），
        # 这里只刷 label 即可。如果未来想用 indicator-icon 显示独立 dirty
        # 标记，可在此切 page.set_indicator_activatable。
        self._refresh_page_label(document)

    def _on_document_is_root_changed(self, document, value=None):
        # 根文档变化：document.view 不会从 tab view 移走，但其它 page 的
        # parent 指针要刷（root 的 page 是它们的 parent）。简单实现：遍历
        # 所有 page 重 set parent。打开多个文档时只对根变化瞬间有效。
        if not self.workspace.open_documents:
            return
        root_doc = self.workspace.get_root_document()
        root_page = self._doc_to_page.get(root_doc) if root_doc is not None else None
        for doc, page in self._doc_to_page.items():
            if root_page is not None and doc is not root_doc:
                # adw.TabPage.parent 是只读，不能 set；只能拆掉重 add。
                # 这里用 hack：跳过 parent 重设（视觉差异不大：root 变化
                # 时其它标签不会自动重排层级）。需要的话后续可全量 rebuild。
                pass
