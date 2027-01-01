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

import os
import weakref

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.collab.availability import is_collab_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.app.font_manager import FontManager
from setzer.helpers import animation_prefs, toast
from setzer.helpers import path as path_helpers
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
        # TabBar 主键按下状态（pressed → released/cancel 之间为 True）。
        # notify::selected-page 期间用它区分鼠标切页（同步延后到 released，
        # 见 _do_release_sync）与键盘切页（notify 里 idle 补同步）。
        self._tab_bar_pressed = False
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
        self._drag_preview_controller = None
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
        # 窄窗覆盖式抽屉：进入前（宽窗）的预览/帮助显隐快照。
        # None = 当前不在窄窗。见 _enter_narrow_mode / _leave_narrow_mode_if_expanded。
        # 左侧栏不进入快照：它的开/关按普通开关语义随用户操作保留。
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
        self.workspace.connect('set_show_preview', self.on_set_show_preview)
        self.workspace.connect('build_log_state_change', self.on_build_log_state_change)
        self.settings.connect('settings_changed', self.on_settings_changed)

        # 窄窗（三栏平铺阈值以下）两侧栏都是覆盖式抽屉：折叠/展开由
        # breakpoint 驱动，按钮高亮必须跟着抽屉真实状态走，否则只显示编辑器
        # 时按钮仍保持按下。左侧抽屉的开/关状态按普通开关语义保留，用户点
        # 外部/Esc 收起后要同步回 workspace，避免窗口拉宽时又按旧偏好打开。
        self.main_window.sidebar_split.connect(
            'notify::collapsed', self._on_split_collapsed_changed)
        self.main_window.sidebar_split.connect(
            'notify::show-sidebar', self._on_sidebar_shown_changed)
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

        if item in ('collab_enabled', None) and not is_collab_enabled(self.settings):
            # 关闭实时协作：收回正在显示的协作入口、停止后台会话，并把侧栏
            # 从已隐藏的 Collaboration 页落回结构页。
            stop_session = getattr(self.workspace, 'stop_collab_session', None)
            if callable(stop_session):
                stop_session()
            close_discuss = getattr(self.workspace, 'close_collab_discuss_window', None)
            if callable(close_discuss):
                close_discuss()
            if getattr(self.workspace, 'show_collab', False):
                fallback = getattr(
                    self.workspace, 'set_show_symbols_or_document_structure', None)
                if callable(fallback):
                    fallback(False, True)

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
        # 把 page 的 title / tooltip 接到 document 的 displayname / filename，
        # 未保存状态用 Adw.TabPage 的 indicator-icon 圆点（见
        # _refresh_page_label）；类型图标只在 pinned 页通过 set_icon 出现。
        # 新文档可能让已有同名标签需要显示父目录，因此重算全部标题。
        self._refresh_all_page_titles()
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
        document.connect(
            'content_availability_changed',
            self._on_document_content_availability_changed)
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
            GLib.idle_add(self.update_preview_visibility)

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

        # page 已从映射移除，批量重算只访问仍打开的文档。关闭同名文件后，
        # 其余标签可能不再需要父目录前缀。
        self._refresh_all_page_titles()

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
        self.update_preview_visibility(False)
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
        self.update_preview_visibility(False)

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
        elif getattr(self.workspace, 'show_collab', False):
            self.main_window.sidebar.set_visible_child_name('collaboration')
        self.focus_active_document()

        # 同步 headerbar 侧栏开关高亮（程序化路径如发送批注时展开 AI 页）。
        # set_active 会触发 toggled → set_show_sidebar，但状态已一致时为幂等
        # no-op，不会递归；窄窗下强制未按下（见 _sync_sidebar_toggle）。
        self._sync_sidebar_toggle(
            bool(self.workspace.show_symbols or self.workspace.show_document_structure
                 or self.workspace.show_ai_agent or self.workspace.show_git
                 or getattr(self.workspace, 'show_collab', False)))

        # 窄窗快照恢复期间由 _leave_narrow_mode_if_expanded 统一同步一次。
        if not self._restoring_pane_state:
            self.update_sidebar_visibility(allow_collapsed=True)

    def on_set_show_preview(self, workspace):
        # 右栏只有预览一页，不存在"切到哪一页"的问题；帮助有自己的窗口。
        # 预览已弹出独立窗口时右栏没有内容可显示：_preview_should_show 内部
        # 按 popped_out 一律按关闭处理，这里不再另算一份局部状态。
        self.focus_active_document()
        # 用户手动开关预览：即使文档从未编译也展开（显示 "No preview
        # available" 占位，提示用户点编译按钮）。suppress_unbuilt=False 跳过
        # 「从未编译则抑制」的自动展开逻辑。窄窗快照恢复期间由
        # _leave_narrow_mode_if_expanded 统一按正常语义同步。
        if not self._restoring_pane_state:
            self.update_preview_visibility(suppress_unbuilt=False)

    def on_build_log_state_change(self, workspace, parameter):
        self.apply_build_log_state()

    def update_sidebar_visibility(self, animate=True, allow_collapsed=False):
        sidebar_visible_for_latex_docs = (self.workspace.show_symbols or self.workspace.show_document_structure
                                          or self.workspace.show_ai_agent or self.workspace.show_git
                                          or getattr(self.workspace, 'show_collab', False))
        active_document = self.workspace.get_active_document()
        show_sidebar = (active_document is not None
                        and active_document.is_buildable_document()
                        and sidebar_visible_for_latex_docs)
        # 左侧栏折叠成覆盖抽屉时，切换文档等自动路径不应把抽屉重新弹到
        # 编辑器上；只有显式“打开侧栏/某页”的路径（allow_collapsed=True）
        # 才允许在折叠状态下打开抽屉。已经打开的抽屉沿用当前显隐，不因自动
        # 路径被悄悄收起——它的开/关是普通开关状态。
        if (self.main_window.sidebar_split.get_collapsed()
                and not allow_collapsed
                and not self._left_drawer_is_open()):
            show_sidebar = False
        # 打开左栏会把编辑器逐帧压窄。自动换行下 GtkSourceView 每帧重新
        # 折行/校验长文档代价极高；开始滑动前先让当前编辑器冻结成静态纹理，
        # 动画结束再按最终宽度重排一次（关闭/变宽保持原有行为）。
        if (show_sidebar
                and not self.main_window.sidebar_split.get_show_sidebar()
                and not self.main_window.sidebar_split.get_collapsed()):
            active_document = self.workspace.get_active_document()
            view = getattr(active_document, 'view', None)
            begin_freeze = getattr(view, 'begin_sidebar_opening_freeze', None)
            if callable(begin_freeze):
                try:
                    begin_freeze()
                except Exception:
                    pass
        # 左栏开合会改变预览面板宽度（PDF 画布逐帧重排/重绘代价极高）。
        # 在动画开始前给当前预览抓一张静态纹理，滑动期间按宽度等比缩放，
        # 结束后再一次性重建最终布局。
        if (self.main_window.sidebar_split.get_show_sidebar() != show_sidebar
                and not self.main_window.sidebar_split.get_collapsed()
                and not self.main_window.preview_split.get_collapsed()
                and self.main_window.preview_split.get_show_sidebar()
                and not animation_prefs.is_reduced()):
            active_document = self.workspace.get_active_document()
            preview = getattr(active_document, 'preview', None)
            prepare = getattr(
                getattr(preview, 'controller', None),
                'prepare_sidebar_animation_snapshot', None)
            if callable(prepare):
                try:
                    prepare(show_sidebar)
                except Exception:
                    pass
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

    def _preview_should_show(self, show_preview, suppress_unbuilt=True):
        '''按显隐偏好与文档状态计算右栏是否应该显示。

        `suppress_unbuilt` 为 False 时用于用户手动打开预览（即使从未编译
        也展示占位页）；其余自动路径为 True。
        '''
        target_doc = self.workspace.get_preview_target_document()
        if self.workspace.is_preview_popped_out():
            # 预览已 detach 到独立窗口：右栏没有可显示的内容。
            # pop_out 时已把 show_preview 置 False 并收起侧栏。
            return False
        visible = bool(show_preview and target_doc is not None)
        # 新建/从未编译过的文档没有 PDF，预览侧栏只会显示空白占位（"No preview
        # available"）。自动展开（文档激活时）默认抑制，避免无意义地占据屏幕空间。
        # 一旦文档首次编译成功（document_has_been_built=True）或重新打开时磁盘上
        # 已有 PDF（poppler_document 非 None），恢复正常显隐
        # （on_build_state 在编译成功后回调本方法重新评估）。
        # 用户手动点预览按钮时传 suppress_unbuilt=False，始终展开（显示占位提示
        # 用户去编译）。
        if (suppress_unbuilt and visible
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

    def update_preview_visibility(self, animate=True, suppress_unbuilt=True):
        preview_visible = self._preview_should_show(
            self.workspace.show_preview, suppress_unbuilt)
        # preview_split 为 Adw.OverlaySplitView，set_show_sidebar() 自带滑入/滑出动画
        # （与 sidebar_split 一致），故 toggle preview 有滑入动画。
        animation_prefs.set_show_sidebar(self.main_window.preview_split, preview_visible)
        # 按钮无条件跟随面板真实状态：无 PDF 自动收起时按钮也要取消高亮，
        # 否则出现「面板已收起、按钮仍按下」的错位。
        self._sync_preview_toggle(preview_visible)

    def _sync_preview_toggle(self, active):
        '''把预览按钮高亮同步为面板实际状态（程序化同步，非用户操作）。

        set_active 会同步触发 'toggled'；打标让控制器回调跳过，避免它按
        同步后的状态回写 workspace.show_preview（例如无 PDF 自动收起时
        把用户的「预览开启」记忆错误清掉，切回已编译文档后预览就不会
        自动恢复）。
        '''
        # 窄窗折叠时右栏是覆盖式抽屉：按钮等效单击动作，不保留按下态。
        if self.main_window.preview_split.get_collapsed():
            active = False
        toggle = self.main_window.headerbar.preview_toggle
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
        show-sidebar，因此展开/折叠两种状态下它都直接反映当前真实显隐
        （presenter 程序化写入，或用户点外部/Esc/边缘滑动）。
        '''
        return bool(self.main_window.sidebar_split.get_show_sidebar())

    def _apply_snapshot_visibility_immediately(self):
        '''分栏展开时按快照立刻按住不该出现的预览/帮助侧栏。

        pin-sidebar 已阻止 Adw 在展开时自动 show-sidebar，正常情况下
        不会再闪；这里保留同一调用栈的兜底，防止其他入口（断点/恢复）
        先显示后隐藏。只做「隐藏」，不在这里打开抽屉。

        左侧栏不参与窄窗快照：它的显隐就是用户最后的开关意图，缩放窗口
        不应改写它。
        '''
        snapshot = self._pre_narrow_state
        if snapshot is None:
            return
        show_preview = snapshot
        if not self._preview_should_show(show_preview):
            animation_prefs.set_show_sidebar_immediately(
                self.main_window.preview_split, False)

    def _on_split_collapsed_changed(self, split, pspec):
        '''窄窗折叠/展开：右侧进入/退出覆盖模式，左侧保持开关状态。

        右侧预览/帮助的 collapsed 由 breakpoint 在「三栏放不下」时切换，
        这里负责快照宽窗偏好、收起抽屉、同步按钮，展开时恢复快照。

        左侧栏的 collapsed 由 workspace_viewgtk._update_left_collapse 动态
        决定（右侧内联而编辑器不够宽时提前让位），它不是全局窄窗模式，
        也不进入快照：折叠时已打开的侧栏继续以覆盖抽屉显示并熄灭按钮，
        展开时保持当前显隐（以平铺呈现）。
        '''
        if split is self.main_window.sidebar_split:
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
        '''左侧栏折叠为抽屉/恢复内联：保持显隐并同步按钮。'''
        split = self.main_window.sidebar_split
        if split.get_collapsed():
            # 折叠只是把左栏从内联换成覆盖，不改变用户「打开侧栏」的意图：
            # 宽窗里开着的侧栏在变窄时继续以 320sp 抽屉显示；若先收起再要求
            # 用户点一下，等于把没变过的状态当成已关闭。只有本来就关着的
            # 才确保隐藏。
            if not self._left_drawer_is_open():
                animation_prefs.set_show_sidebar_immediately(split, False)
            self._sync_sidebar_toggle(False)
            return
        # 展开同样沿用当前显隐：开着的从覆盖态连续过渡到内联，关着的保持
        # 关闭。左侧状态就是普通开关状态，不再按窄窗快照恢复。
        self._sync_sidebar_toggle(
            bool(self.workspace.show_symbols or self.workspace.show_document_structure
                 or self.workspace.show_ai_agent or self.workspace.show_git
                 or getattr(self.workspace, 'show_collab', False)))

    def _on_sidebar_shown_changed(self, split, pspec):
        '''窄窗里用户收起/打开左侧抽屉时同步回 workspace。

        pin-sidebar 后点外部、Esc、边缘滑动只改 Adw 的 show-sidebar，
        不经过 workspace。不同步的话，用户关掉覆盖抽屉再把窗口拉宽，
        会按旧偏好重新出现；这与普通开关的「所见即所得」不一致。
        程序化显隐由 animation_prefs 打 ``_setzer_syncing_visibility`` 标记。
        '''
        if getattr(split, '_setzer_syncing_visibility', False):
            return
        if not split.get_collapsed():
            return
        self.workspace.set_show_sidebar(split.get_show_sidebar())

    def _enter_narrow_mode(self):
        '''进入窄窗：只快照右侧预览/帮助，并暂停其偏好落盘。

        左侧栏不参与快照：它的开/关是普通开关状态，缩放窗口本身不应
        改写用户意图。
        '''
        if self._pre_narrow_state is not None:
            return
        self._pre_narrow_state = bool(self.workspace.show_preview)
        self.workspace.set_pane_state_transient(True, side='preview')

    def _leave_narrow_mode_if_expanded(self):
        '''右侧退出覆盖模式时恢复进入前的预览/帮助显隐。

        左侧栏按普通开关语义保留当前状态：宽窗里开着的抽屉仍是开的，
        用户收起过的仍是关的，不在这里按快照覆盖。
        '''
        if self.main_window.preview_split.get_collapsed():
            return False
        if self.workspace.is_preview_presentation():
            # 整窗演示期间不改分栏显隐（set_show_preview 会退出
            # 演示）；保持快照，等演示结束后再补恢复。
            return False
        snapshot = self._pre_narrow_state
        if snapshot is None:
            return False
        self._pre_narrow_state = None
        show_preview = snapshot
        # 快照恢复期间抑制 set_show_* 的即时显隐，末尾统一按正常语义同步，
        # 避免「手动展开（suppress_unbuilt=False）」与「未编译自动收起」
        # 两套动画在一次恢复里来回播放。
        self._restoring_pane_state = True
        try:
            self.workspace.set_show_preview(show_preview)
        finally:
            self._restoring_pane_state = False
            self.workspace.set_pane_state_transient(False, side='preview')
        self.update_preview_visibility()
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
        self._refresh_preview_chrome()
        fade_in = getattr(self.main_window,
                          'fade_in_preview_presentation', None)
        if callable(fade_in):
            fade_in()
        GLib.idle_add(self._focus_preview_for_presentation)
        self._schedule_presentation_zoom_refit()

    def _exit_preview_presentation(self):
        panel = self.main_window.preview_panel
        exit_transition = getattr(
            self.main_window, 'exit_preview_presentation', None)
        if (not callable(exit_transition)
                or self._presentation_exit_must_be_instant(panel)):
            self._restore_exit_preview_presentation()
            self._after_exit_preview_transition()
            return
        # 幕布盖住后先同步还原底层布局，淡出完成后再做焦点/抽屉/缩放
        # 收尾，避免分栏滑动与 PDF 重新 fit 在淡出途中被看见。
        exit_transition(self._restore_exit_preview_presentation,
                        on_transition_done=self._after_exit_preview_transition)

    def _presentation_exit_must_be_instant(self, panel):
        '''布局已失效时直接收尾，不做幕布过渡。'''
        if self.workspace.get_active_document() is None:
            return True
        target = self.workspace.get_preview_target_document()
        if target is None or not target.is_latex_document():
            return True
        root = getattr(panel, 'get_root', lambda: None)()
        return root is not self.main_window

    def _restore_exit_preview_presentation(self):
        '''幕布下（或瞬时退出时）还原布局与可见状态。'''
        # 淡出被新一次进入取消时不应再执行收尾。
        if self.workspace.is_preview_presentation():
            return
        panel = self.main_window.hide_preview_presentation()
        presenter = getattr(panel, 'presenter', None)
        if presenter is not None:
            presenter.update_buttons()
        self._refresh_preview_chrome()
        # 面板回到右栏后按进入前的 show_preview 恢复侧栏。
        self.update_preview_visibility()

    def _after_exit_preview_transition(self):
        '''退出过渡结束后的收尾：分栏抽屉、焦点与缩放重算。'''
        if self.workspace.is_preview_presentation():
            return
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
        - 用户打开：set_autohide(True) + set_visible(True) — 把「1 文档
          自动收起、≥2 显示」交给 adw，同时恢复控件自身的可见性。

        打开分支必须显式 set_visible(True)：libadwaita 的 autohide 只驱动
        内部 GtkRevealer（autohide=False 时展开 tabs-revealed，True 时按
        页数决定），从不改动 TabBar 自身的 visible 标志。关闭分支设下的
        set_visible(False) 因此不会被 set_autohide(True) 撤销——只调
        autohide 会让开关重新打开后整条标签栏继续隐藏，直到重启。
        '''
        show = self.settings.get_value('preferences', 'show_tab_bar')
        tab_bar = self.main_window.document_tabs
        if show:
            # 先让 adw 算好 revealer 状态，再恢复 visible，避免 1 文档时
            # 先亮出一条空标签栏再被收起。
            tab_bar.set_autohide(True)
            tab_bar.set_visible(True)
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
        # 右栏只有预览：有没有 buildable 文档决定它能否显示。
        show_preview_panel = (self.workspace.get_root_or_active_buildable_document()
                              and self.workspace.show_preview)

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
        elif getattr(self.workspace, 'show_collab', False): self.main_window.sidebar.set_visible_child_name('collaboration')

        # 初始显隐（首次无动画）：面板三态由 workspace 持久化状态决定。
        self.apply_build_log_state(animate=False)
        animation_prefs.set_show_sidebar_immediately(
            self.main_window.sidebar_split, show_sidebar)
        self.main_window.preview_split.set_show_sidebar(show_preview_panel)

        # fraction 变更（偏好设置滑杆或边缘拖动）实时持久化到 settings
        # （仅更新内存 dict，pickle 在关闭及延迟保存时落盘）。
        self.main_window.sidebar_split.connect('notify::sidebar-width-fraction', self.on_sidebar_width_changed)
        self.main_window.preview_split.connect('notify::sidebar-width-fraction', self.on_preview_width_changed)
        preview_handle = getattr(self.main_window, 'preview_resize_handle', None)
        if preview_handle is not None:
            preview_handle.set_drag_state_callback(
                lambda dragging: self._on_split_drag_state('preview', dragging))
        sidebar_handle = getattr(self.main_window, 'sidebar_resize_handle', None)
        if sidebar_handle is not None:
            sidebar_handle.set_drag_state_callback(
                lambda dragging: self._on_split_drag_state('sidebar', dragging))

        self._sync_sidebar_toggle(
            self.workspace.show_symbols or self.workspace.show_document_structure
            or self.workspace.show_ai_agent or self.workspace.show_git
            or getattr(self.workspace, 'show_collab', False))
        self._sync_preview_toggle(self.workspace.show_preview)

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

    def _on_split_drag_state(self, kind, dragging):
        '''拖动分隔线期间冻结/恢复预览快照，松开后一次性重建最终布局。'''
        if dragging:
            active_document = self.workspace.get_active_document()
            preview = getattr(active_document, 'preview', None)
            controller = getattr(preview, 'controller', None)
            starter = getattr(controller, 'start_drag_preview_snapshot', None)
            if callable(starter):
                try:
                    if starter(kind):
                        self._drag_preview_controller = controller
                except Exception:
                    pass
            return
        controller = getattr(self, '_drag_preview_controller', None)
        self._drag_preview_controller = None
        if controller is None:
            return
        ender = getattr(controller, 'end_drag_preview_snapshot', None)
        if callable(ender):
            try:
                ender()
            except Exception:
                pass



    # ---- Adw.TabView ↔ Workspace 双向同步 ----

    def _on_tab_view_selected_page_changed(self, tab_view, pspec):
        '''切页触发的 selected-page::notify（鼠标与键盘共用）。

        BYPASS：本 handler 不同步调 workspace.set_active_document。原因：
        libadwaita 的 tab-bar 在 press 时同步 set_selected_page → 本 handler
        → set_active_document → 8+ 观察者同步跑（preview/shortcutsbar/
        build_log 等），会破坏 TabBox 内部 pressed_tab 引用，导致后续
        reorder 失效。已通过实验验证：完全不调 set_active_document 时
        拖动可正常重排且普通点击切 tab 也正常（用户实测确认）。

        副作用：active_document 不自动跟上，分两路补同步：
        - 鼠标路径（_tab_bar_pressed）：setup_tab_bar_release_sync 在
          mouse-up（点击或拖拽结束）后通过 idle 补跑。
        - 键盘路径（Ctrl+Tab / Ctrl+Shift+Tab / Ctrl+PageUp/Down /
          Alt+1..9 等 adw 内置快捷键，无 press/release 事件）：本 handler
          直接调度同一 idle 补跑。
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
        if getattr(self, '_tab_bar_pressed', False):
            # 鼠标按住期间（点击切页或拖拽排序）：notify 在 press/drag
            # 过程中发出，同步跑 set_active_document 会打断 TabBox 内部
            # gesture 状态机导致 reorder 失效。同步延后到 released 补跑。
            return
        # 键盘切页（Adw.TabView 内置快捷键：Ctrl+Tab / Ctrl+Shift+Tab /
        # Ctrl+PageUp/Down / Alt+1..9）没有 press/release 事件，上面的
        # BYPASS 会让 active_document 永远停在旧文档。延迟到 idle 补一次
        # 同步；鼠标路径 notify 抢先调度的 idle 会在 _do_release_sync 里
        # 按 _tab_bar_pressed 让路，由 released 再调度，不会提前同步。
        self._schedule_release_sync()

    def setup_tab_bar_release_sync(self):
        '''挂 GestureClick 监听 TabBar：mouse-up 后（无论点击还是拖拽结束）
        通过 idle 跑一次 set_active_document，把 preview / shortcutsbar /
        build_log 等观察者同步到最终位置。

        根因：_on_tab_view_selected_page_changed 对鼠标路径 BYPASS 不调
        set_active_document，避免 press 时同步跑重活破坏 TabBox 内部
        pressed_tab 导致 reorder 失效。但不调就没任何机制让 preview 等
        状态跟到新 doc。补这个机制：mouse-up 时一次性同步。键盘切页
        （无 press/release 事件）由 notify handler 调度同一 idle 补跑。

        只用 GestureClick（不挂 GestureDrag）——GestureDrag 会与
        libadwaita 内部的 GestureDrag 抢 button 序列导致 reorder 失效。
        GestureClick 不抢序列，released 信号在 drag 结束后也会 fire。
        pressed / cancel 只维护 _tab_bar_pressed，供 notify handler 和
        _do_release_sync 区分鼠标与键盘路径。
        '''
        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_PRIMARY)
        click.connect('pressed', self._on_tab_bar_click_pressed)
        click.connect('released', self._on_tab_bar_click_released)
        click.connect('cancel', self._on_tab_bar_click_cancel)
        self.main_window.document_tabs.add_controller(click)

        self._release_sync_id = 0

    def _on_tab_bar_click_pressed(self, gesture, n_press, x, y):
        # 主键按下：此后到 released/cancel 之间的 notify 都视为鼠标路径。
        self._tab_bar_pressed = True

    def _on_tab_bar_click_released(self, gesture, n_press, x, y):
        # mouse-up（点击或拖拽结束）：idle 跑 set_active_document 同步 preview。
        self._tab_bar_pressed = False
        self._schedule_release_sync()

    def _on_tab_bar_click_cancel(self, gesture, sequence):
        # 序列被其它手势接管等导致 released 不来的场景：只复位按下状态，
        # 不在这里补同步——若 cancel 发生在拖拽开始，此时跑 set_active_document
        # 会重蹈 press 同步的覆辙。拖拽正常路径由 released 兜底（实测
        # GestureClick 不抢序列，drag 结束后 released 仍会 fire）。
        self._tab_bar_pressed = False

    def _schedule_release_sync(self):
        if self._release_sync_id != 0:
            return
        self._release_sync_id = GLib.idle_add(self._do_release_sync)

    def _do_release_sync(self):
        self._release_sync_id = 0
        if getattr(self, '_tab_bar_pressed', False):
            # notify 抢先调度的 idle（鼠标 press 早于本 controller 的
            # pressed 回调）：让路，released 会再调度。
            return False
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

    def _show_pinned_close_feedback(self, document):
        '''固定页拒绝关闭时说明原因，并提供一次性的解除固定入口。

        “关闭其他”已在构建队列时排除固定标签，不会走到这里；这里是
        用户显式点 X / 中键 / 右键 Close Tab 的单标签路径。
        动作按钮只关闭用户指定的这个文档，不自动继续任何队列，
        以免一次点击产生用户未预期的连环关闭。
        '''
        def _unpin_and_close():
            if document not in self.workspace.open_documents:
                return
            if self.workspace.is_document_pinned(document):
                self.workspace.toggle_pin_document(document)
            self.request_document_close(document)

        toast.show(
            _('Pinned tabs cannot be closed. Unpin the tab first.'),
            timeout=5,
            # 动作按钮绑定本文档；不能让另一个固定标签的提示被节流后，
            # 仍显示/保留上一个文档的“Unpin and Close”动作。
            key='pinned-tab-close:{}'.format(id(document)),
            button_label=_('Unpin and Close'),
            on_button_clicked=_unpin_and_close)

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
            self._show_pinned_close_feedback(document)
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
            # 里先解除页面 pin，不经过本分支。静默拒绝会让快捷键像失灵，
            # 因此所有用户入口都在这里说明原因并提供解除固定动作。
            self._closing_pages.discard(page)
            self._show_pinned_close_feedback(document)
            self._notify_close_result(document, False)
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

    def _refresh_page_label(self, document, title=None):
        '''把 document 的标题 / 未保存状态推到 Adw.TabPage（title 已算好时直接复用）。

        标题文字不带脏标记；未保存状态走 Adw.TabPage 的 indicator-icon ——
        libadwaita 唯一的每页状态徽标：普通标签画在标题最左侧、pinned 标签
        居中并顶掉类型图标；indicator-activatable 默认 FALSE（adw-tab-view.c
        的 paramspec），AdwTab 会关掉 can_target，因此它只是视觉标记，不会
        呈现可点击的按钮底。
        '''
        page = self._doc_to_page.get(document)
        if page is None:
            return
        if title is None:
            title = self._get_page_title(document)
        page.set_title(title)
        filename = document.get_filename()
        if filename is not None:
            page.set_tooltip(path_helpers.collapse_home(filename))
        # Adwaita 图标主题没有"未保存"的现成图标（无 document-modified /
        # document-edited-symbolic），用随应用自带的 document-dirty-symbolic。
        # indicator-tooltip 在 adw-tab.ui 里绑的是 tooltip-markup，吃 Pango
        # 标记 —— 只放固定译文，绝不能拼文件名。
        if getattr(document, '_content_unavailable', False) is True:
            # 后台懒加载失败的非活动标签也需要可见标记；它没有内存正文，
            # 因而不能用「未保存修改」圆点来表达。
            page.set_indicator_icon(
                Gio.ThemedIcon.new('dialog-warning-symbolic'))
            page.set_indicator_tooltip(_('File unavailable'))
        elif document.source_buffer.get_modified():
            page.set_indicator_icon(Gio.ThemedIcon.new('document-dirty-symbolic'))
            page.set_indicator_tooltip(_('Unsaved changes'))
        else:
            # icon 可传 None，但 Adw.TabPage.set_indicator_tooltip 的形参不允许
            # None（实测 TypeError），清状态只能给空串。
            page.set_indicator_icon(None)
            page.set_indicator_tooltip('')
        # 根文档不再另加 indicator：该槽位已用于未保存标记，根 / 构建状态在
        # 顶栏与侧栏已有明确呈现。

    def _refresh_all_page_titles(self):
        '''文档新增 / 移除 / 改名后重算全部标签标题。

        同名文件只能靠父目录区分，而增删或改名都会改变「是否同名」，
        因此这几条路径要整体重算；纯脏标记刷新仍只更新单个标签。
        '''
        titles = self._get_page_titles()
        for document in list(self._doc_to_page):
            self._refresh_page_label(document, titles.get(document))

    def _get_page_titles(self):
        '''返回以文件名为准的短标题；重名时才补上能区分它们的最短父目录。'''
        documents = list(self._doc_to_page)
        titles = {document: document.get_basename() for document in documents}
        groups = dict()
        for document in documents:
            filename = document.get_filename()
            if filename is None:
                continue
            basename = os.path.basename(filename)
            key = os.path.normcase(basename).casefold()
            groups.setdefault(key, []).append(document)

        for group in groups.values():
            if len(group) < 2:
                continue
            filenames = [document.get_filename() for document in group]
            try:
                common_dir = os.path.commonpath(
                    [os.path.dirname(filename) for filename in filenames])
                for document, filename in zip(group, filenames):
                    titles[document] = path_helpers.display_relpath(
                        filename, common_dir)
            except ValueError:
                # Windows 跨盘符时没有公共前缀，退回完整路径。
                for document, filename in zip(group, filenames):
                    titles[document] = path_helpers.collapse_home(filename)
        return titles

    def _get_page_title(self, document):
        '''标签文字只用文件名，脏标记由 indicator-icon 承担。'''
        return self._get_page_titles().get(document, document.get_basename())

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
        # A rename can create or resolve a basename collision for other tabs.
        self._refresh_all_page_titles()

    def _on_document_modified_changed(self, document, value=None):
        # 脏↔净既可能来自编辑，也可能来自"撤销回保存点"后的自动清脏
        # （Document._reconcile_save_point），一律重刷标签与 indicator。
        self._refresh_page_label(document)

    def _on_document_content_availability_changed(self, document, value=None):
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
