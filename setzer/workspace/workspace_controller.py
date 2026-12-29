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

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import animation_prefs

from gi.repository import GLib


class WorkspaceController(object):
    ''' Mediator between workspace and view. '''

    def __init__(self, workspace):

        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()

        self._syncing_toggles = False

        self.main_window.headerbar.sidebar_toggle.connect('toggled', self.on_sidebar_toggle_toggled)
        self.main_window.headerbar.preview_toggle.connect('toggled', self.on_preview_toggle_toggled)
        # 窄窗抽屉返回按钮（预览工具栏行首）：与标题栏开关的关闭路径共用
        # 同一套状态回写。左栏不设返回按钮——窄窗抽屉本身已限宽，
        # 点击抽屉外即可收起（见 workspace_viewgtk 的 breakpoint setter）。
        self.main_window.preview_back_button.connect('clicked', self.on_preview_back_clicked)
        # 左栏各页是在 Sidebar 构造时才加进 stack 的；create_widgets 里排的
        # 首个测量 idle 可能早于页面就位而测到 0。这里再排一次，保证窄窗
        # 折叠阈值（三栏最小宽之和）用的是真实工具栏宽度。
        self.main_window._schedule_adaptive_widths()

        # 加载指示器：连接 workspace 的 loading 信号到主窗口 spinner
        self.workspace.connect('loading-started', self.on_loading_started)
        self.workspace.connect('loading-finished', self.on_loading_finished)

        # populate workspace
        # ③ 启动偏好：on_startup='empty' 时不恢复上次会话，直接显示欢迎屏。
        on_startup = self.workspace.settings.get_value('preferences', 'on_startup')
        if on_startup == 'empty':
            self.workspace.populated = True
            # 「空白工作区」只表示不重开上次的文档，最近文档不是会话状态而是
            # 跨会话的使用记录：必须照常读回，否则欢迎页永远显示「没有最近
            # 文档」，并且随后任何一次保存都会把空列表写回磁盘、抹掉历史。
            self.workspace.populate_recent_from_disk()
            GLib.idle_add(self._restore_document_states)
        else:
            # 会话恢复：先显示 spinner，再延迟到 idle 执行 populate_from_disk。
            # 这样 spinner 在首帧渲染出来（覆盖窗口 present 后到文档加载完成
            # 之间的空白/卡顿期），而非在同步调用栈中 show→hide 导致从不渲染。
            # populate_from_disk 内部的 _loading_start/_loading_finish 会再次
            # show/hide，但 hide 被 deferred-hide 机制推迟到 idle，确保至少
            # 渲染一帧。set_active_document 触发的 on_new_active_document 会
            # 重新 show（取消 pending hide），文档激活完成后才真正 hide。
            self.main_window.show_loading_spinner()
            GLib.idle_add(self._deferred_populate_from_disk)

    def _deferred_populate_from_disk(self):
        '''idle 回调：执行会话恢复的文档加载与激活。

        延迟到 idle 确保 spinner 已渲染：__init__ 中先 show_loading_spinner，
        本回调在主循环下次 idle 时执行，此时 spinner 已绘制到屏幕。
        '''
        self.workspace.populate_from_disk()
        open_documents = self.workspace.open_documents
        if len(open_documents) > 0:
            active_filename = getattr(self.workspace, '_restore_active_filename', None)
            if active_filename:
                target = next(
                    (d for d in open_documents
                     if d.get_filename() == active_filename
                     or getattr(d, '_untitled_id', None) == active_filename),
                    None
                )
                if target is not None:
                    self.workspace.set_active_document(target)
                else:
                    self.workspace.set_active_document(open_documents[-1])
            else:
                self.workspace.set_active_document(open_documents[-1])
            self.workspace._restore_active_filename = None
        else:
            # 无文档可恢复（首次启动 / workspace.json 为空 / 文件全被移动）：
            # populate_from_disk 可能未触发 _loading_start/finish（data 为 None
            # 时提前返回），显式 hide 兜底，避免 spinner 永久停留。
            self.main_window.hide_loading_spinner()
        # 文档已恢复并激活：按上次退出时的布局恢复预览（分离/全屏/演示）。
        self.workspace.restore_preview_state()
        # 偏好 collab_auto_start：启动恢复完成后自动开始共享当前项目（只尝试一次）。
        self.workspace.auto_start_collab_session()
        GLib.idle_add(self._restore_document_states)
        return False

    def _apply_anchor(self, document, anchor, scroll_offset=None):
        '''应用会话内容锚点；解析不出目标行时回退到像素偏移恢复。

        锚点恢复在 idle 里执行：此时视图已完成首次布局，行几何与 adjustment 上界都已就绪，按行计算的目标位置才不会被钳制。
        '''
        try:
            restore_anchor = getattr(
                document.view, 'restore_session_scroll_anchor', None)
            if callable(restore_anchor) and restore_anchor(anchor):
                return False
        except Exception:
            pass
        # 锚点失效（该行已被删除等）：退回像素偏移，至少停在近似位置。
        if scroll_offset is not None:
            try:
                adj = document.view.scrolled_window.get_vadjustment()
                adj.set_value(scroll_offset)
            except Exception:
                pass
        return False

    def _restore_document_states(self):
        for document in self.workspace.get_all_documents():
            # 懒加载或首次读取失败的文档：缓冲区尚空，偏移恢复会失败且会清掉
            # _restore_*_offset（_load_file_content 需要这些值在内容加载后
            # 恢复）。跳过，留给重试/重新定位成功后的 _load_file_content。
            if (getattr(document, '_content_pending', False) is True
                    or getattr(document, '_content_unavailable', False) is True):
                continue
            # 内容就绪后恢复游标位置（及可选选区）。
            document.apply_restored_cursor()
            # 内容锚点（行号 + 行文本）优先：像素偏移依赖折行宽度，窗口宽度
            # 一变就会停在别处。锚点恢复需要视图已完成布局，故排在 idle 里。
            anchor = getattr(document, '_restore_scroll_anchor', None)
            scroll_offset = getattr(document, '_restore_scroll_offset', None)
            if anchor is not None:
                document._restore_scroll_anchor = None
                # 锚点与像素只走一条路：像素若先于锚点生效，会把视图拉到旧
                # 像素位置，锚点随后再纠正也不稳（谁先执行由 idle 队列决定）。
                # 锚点失败时由 _apply_anchor 内部回退到像素。
                try:
                    restore_anchor = getattr(
                        document.view, 'restore_session_scroll_anchor', None)
                    if callable(restore_anchor):
                        GLib.idle_add(self._apply_anchor, document, anchor,
                                      scroll_offset)
                        scroll_offset = None
                except Exception:
                    pass
            if scroll_offset is not None:
                try:
                    adj = document.view.scrolled_window.get_vadjustment()
                    # GLib idle 回调的返回值：falsy（False/0/None）→ 移除源，
                    # truthy → 重新调度。原实现误写成 lambda 返回元组
                    # `(a.set_value(v), False)`——非空元组恒 truthy，导致 idle
                    # 永久 reschedule，每帧重设同一滚动值，并把用户后续手动滚动
                    # 持续抢回原位置。改为显式函数 return False（perf-15 问题 1 /
                    # perf-18 CRITICAL-1）。
                    def _apply_scroll(adj=adj, v=scroll_offset):
                        adj.set_value(v)
                        return False
                    GLib.idle_add(_apply_scroll)
                except Exception:
                    pass
            document._restore_scroll_offset = None
        return False

    def on_loading_started(self, workspace):
        '''显示加载中 spinner。'''
        if hasattr(self.main_window, 'show_loading_spinner'):
            self.main_window.show_loading_spinner()

    def on_loading_finished(self, workspace):
        '''隐藏加载中 spinner。'''
        if hasattr(self.main_window, 'hide_loading_spinner'):
            self.main_window.hide_loading_spinner()

    def on_sidebar_toggle_toggled(self, toggle_button, parameter=None):
        # 程序化状态同步（presenter._sync_sidebar_toggle）也会触发 toggled：
        # 跳过，避免按同步后的按钮状态回写 workspace。
        if getattr(toggle_button, '_setzer_syncing', False):
            return
        split = self.main_window.sidebar_split
        if split.get_collapsed():
            self._toggle_narrow_sidebar(split, toggle_button)
            return
        show = toggle_button.get_active()
        self.workspace.set_show_sidebar(show)

    def _toggle_narrow_sidebar(self, split, toggle_button):
        '''窄窗抽屉左侧栏：按钮是一次性动作，开/关抽屉但不保留按下态。

        抽屉可被点击外部/返回路径收起（show-sidebar 变 False），而
        workspace 偏好仍是「开」；因此开关判断只看抽屉的真实状态，
        不能看被强制熄灭的按钮。
        '''
        if split.get_show_sidebar():
            self.workspace.set_show_sidebar(False)
        else:
            self.workspace.set_show_sidebar(True)
            # workspace 已处于「开」时 set_show_sidebar 不发通知，presenter
            # 不会再展开抽屉；直接补一次打开。
            animation_prefs.set_show_sidebar(split, True)
        self._reset_toggle_active(toggle_button)

    @staticmethod
    def _reset_toggle_active(toggle_button):
        '''熄灭按钮但不触发控制器回写（窄窗按钮为单击动作）。'''
        toggle_button._setzer_syncing = True
        try:
            toggle_button.set_active(False)
        finally:
            toggle_button._setzer_syncing = False

    def on_preview_back_clicked(self, button):
        '''窄窗抽屉返回：收起右栏预览。'''
        self.hide_preview()

    def hide_preview(self):
        '''收起右栏预览。所有关闭入口共用同一语义：

        入口包括标题栏 toggle、抽屉返回按钮与窄窗单击。右栏只有预览，
        不再需要「记住上次显示的是预览还是帮助」。
        '''
        self.workspace.set_show_preview(False)

    def on_preview_toggle_toggled(self, toggle_button, parameter=None):
        # 程序化状态同步（presenter._sync_preview_toggle）也会触发 toggled：
        # 跳过，避免按同步后的按钮状态回写 show_preview。
        if getattr(toggle_button, '_setzer_syncing', False):
            return
        split = self.main_window.preview_split
        if split.get_collapsed():
            self._toggle_narrow_preview(split, toggle_button)
            return
        if toggle_button.get_active():
            # 该入口无条件通知观察者（suppress_unbuilt=False 强制展开），
            # 即使偏好已是「开」也能重新打开被无 PDF 抑制收起的侧栏。
            self.workspace.set_show_preview(True)
        else:
            self.hide_preview()

    def _toggle_narrow_preview(self, split, toggle_button):
        '''窄窗抽屉右侧栏：按钮是一次性动作，开/关抽屉但不保留按下态。'''
        if split.get_show_sidebar():
            self.hide_preview()
        else:
            self.workspace.set_show_preview(True)
        self._reset_toggle_active(toggle_button)
