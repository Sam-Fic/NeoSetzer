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

import os

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.helpers import a11y, toast
from setzer.keyboard_shortcuts import shortcut_tooltips
from gi.repository import GLib, Gtk

import builtins as _builtins
import gettext as _gettext
_ngettext = getattr(_builtins, 'ngettext', _gettext.ngettext)


def _set_tool_item_visible(view, widget, visible):
    '''更新基础可见性；窄宽收纳中的按钮由视图决定是否真正显示。

    独立加载 presenter 方法的测试桩可能只有普通 Mock 控件，因此保留
    set_visible 回退，且不要求宿主一定是完整的 PreviewPanelView。'''
    setter = getattr(view, 'set_item_visible', None)
    if callable(setter):
        setter(widget, visible)
    else:
        widget.set_visible(bool(visible))


class PreviewPanelPresenter(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()
        self.view = self.main_window.preview_panel
        self.stack = self.main_window.preview_panel.stack
        self.document = None
        self._label_update_timeout_id = None
        # 页码指示器的刷新节奏（毫秒）。滚动时 position_changed 每帧触发，
        # 直接刷新等于每帧调 get_n_pages / get_page_by_offset；但纯 debounce
        # （每次滚动都重置定时器）会让页码在滚动全程都不动，只在停下后跳到
        # 最终页。这里用节流：最短间隔内最多刷新一次，滚动中页码跟着走。
        self._label_update_interval_ms = 100
        # 上次真正刷新的时刻（单调时钟，毫秒）；None = 还没刷新过。
        self._label_update_last_ms = None

        # 当前已接线信号的 preview 对象。不能从 self.document 反查：目标是
        # 随时可变的，反查会 disconnect 到从未连接的对象，或在切换瞬间漏断
        # 旧对象两者都炸。
        self._connected_preview = None
        # 当前连线的预览是否 Typst 的 Web 预览（只连了 pdf_changed）。
        self._connected_is_typst = False
        # 片段模式下正被跟踪的 TikzPreview（同时最多一个文档起编译器）。
        self._tracked_tikz = None
        # 'pdf'（整篇）| 'snippet'（片段图）。会话级状态，不落设置文件。
        self.mode = 'pdf'
        self._syncing_mode_switch = False
        # 用户正在进入 diff 档。进入过程中 show_diff_pdf 可能因 diff PDF
        # 不可用而丢弃结果并同步发出 diff_state_changed；若让回调把模式
        # 踢回 pdf，而随后本方法又落到 diff 空状态页，就会出现"档位是
        # pdf、主区域却是 compare 空状态"的错位。
        self._entering_diff = False

        # Diff 档内部的第二层切换：全量（基线→当前）或已接受态临时预览。
        # 临时预览是快照，离开 Diff 档/切换文档时回到 full。
        self.diff_preview_mode = 'full'
        self._syncing_diff_view_switch = False
        # 当前显示完整 diff 的文档：切换目标时据此退出临时预览。
        self._diff_view_document = None

        self.workspace.connect('new_document', self.on_new_document)
        self.workspace.connect('document_removed', self.on_document_removed)
        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('root_state_change', self.on_root_state_change)
        # Preview 可能晚于 new_document 才挂接（会话恢复的非活跃文档在激活
        # 时才建工具链）：latex_toolchain_ready 时补做 stack 挂载。
        self.workspace.connect('latex_toolchain_ready', self.on_latex_toolchain_ready)
        # 弹出/收回时刷新 detach 按钮可见性（popped_out 时隐藏——独立窗口已 detached）。
        self.workspace.connect('preview_pop_state_changed', self.on_preview_pop_state_changed)

        self.view.page_spin.connect('activate', self._on_page_spin_activate)
        self.view.fit_width_button.connect('clicked', self._on_fit_width_clicked)

        # 模式/面板切换（整篇 PDF / TikZ 片段图 / 帮助面板）与片段视图的 Retry。
        self.view.mode_switch.connect('notify::active', self._on_mode_switch_changed)
        self.view.diff_view_switch.connect(
            'notify::active', self._on_diff_view_switch_changed)
        self.view.set_diff_nav_handlers(self.on_diff_nav_previous,
                                        self.on_diff_nav_next,
                                        self.on_diff_accept_current)
        set_accept_all = getattr(self.view, 'set_diff_accept_all_handler', None)
        if callable(set_accept_all):
            set_accept_all(self.on_diff_accept_all)
        self.view.diff_refresh_button.connect(
            'clicked', lambda _b: self.on_diff_refresh())
        # 空状态页的按钮接在**面板**上而不是某个文档的 view 上：diff_empty
        # 是每文档一份（在 PreviewView 里），而回调属于面板，切换文档后
        # 仍然有效（presenter 从 _target_document 取当前目标）。
        # Diff 档的"有新改动"圆点：有新结果而用户不在 Diff 档时亮，
        # 进入后熄灭。用"是否看过这一版结果"判断，而不是简单的 mode 比较
        # ——否则每次构建都会重新点亮一遍。
        self._diff_seen_result = None
        # 当前订阅了 state_changed 的 git 仓库：HEAD 变化（用户 commit/切
        # 分支）时自动前移基线并重算，不必等用户切档位或按 Refresh。
        self._diff_git_repo = None
        # 空状态页三个按钮的回调（跨文档稳定）。传下去由预览侧挂到每文档
        # 一份的空状态页上，见 Preview.show_diff_empty。
        self._diff_empty_handlers = (
            self.on_diff_set_baseline,
            self.on_diff_compare_head,
            self.on_diff_refresh)
        self.view.snippet_view.retry_button.connect('clicked', self._on_snippet_retry_clicked)
        self.view.snippet_view.open_preferences_button.connect(
            'clicked', self._on_snippet_open_preferences_clicked)

        # 帮助面板工具栏的分段控件（与预览工具栏相同的三档）：点 pdf/snippet
        # 档切回预览（并顺带设好预览内部模式），help 档保持现状。

        # 反向挂到 view，便于其它地方（如 workspace_presenter 切换同步）
        # 通过 main_window.preview_panel.presenter 访问。
        self.view.presenter = self

        self._sync_mode_switch()
        self._sync_mode_action_state()
        self.update_label()
        self.update_buttons()

        self.view.magnifier_toggle.set_active(self.workspace.settings.get_value('preferences', 'use_magnifier'))
        self.workspace.settings.connect('settings_changed', self.on_settings_changed)

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter

        if item == 'use_magnifier':
            self.view.magnifier_toggle.set_active(value)
        elif item == 'ai_fix_enabled':
            if not value:
                preview = getattr(self.document, 'preview', None)
                set_area_mode = getattr(preview, 'set_area_select_mode', None)
                if callable(set_area_mode):
                    set_area_mode(False)
            self.update_buttons()
        elif item in ('git_integration', None):
            # 总开关 / 整表重置：及时断开或重建 HEAD 状态监视，并重算
            # Compare with HEAD 的可用性，不能等切换文档才生效。
            self._sync_diff_git_watch()
            self.update_buttons()

    def on_new_document(self, workspace, document):
        if document.is_buildable_document():
            # 工具链可能尚未挂接（会话恢复的非活跃轻量文档）：无 preview 则
            # 跳过，等 latex_toolchain_ready 再补挂 stack。
            doc_preview = getattr(document, 'preview', None)
            if doc_preview is not None:
                self._attach_preview_toast_overlay(doc_preview.view)
                self.stack.add_child(doc_preview.view)

    def on_latex_toolchain_ready(self, workspace, document):
        '''延迟挂接的工具链就绪：补做 new_document 时被跳过的 stack 挂载。

        若该文档正是当前展示目标（如会话恢复时根文档在 set_active_document
        中补挂），还需刷新可见 child 与信号连接——set_preview_document 统一
        处理。'''
        if not document.is_buildable_document():
            return
        doc_preview = getattr(document, 'preview', None)
        if doc_preview is not None and doc_preview.view.get_parent() is None:
            self._attach_preview_toast_overlay(doc_preview.view)
            self.stack.add_child(doc_preview.view)
        if self.document is document:
            self.set_preview_document()

    def _attach_preview_toast_overlay(self, view):
        '''让文档的 PreviewView 复用面板级 ToastOverlay（位于悬浮胶囊之上）。'''
        overlay = getattr(self.view, 'toast_overlay', None)
        setter = getattr(view, 'set_toast_overlay', None)
        if overlay is not None and callable(setter):
            setter(overlay)

    def on_document_removed(self, workspace, document):
        if document.is_buildable_document():
            # preview 可能不存在（从未激活过的轻量文档）或 view 从未加入
            # stack：两种情况都无需（也不能）从 stack 移除。
            doc_preview = getattr(document, 'preview', None)
            if doc_preview is not None and doc_preview.view.get_parent() is not None:
                self.stack.remove(doc_preview.view)
        # 被跟踪文档正在关闭：即使之后没有活动文档切换，也要在这里断开
        # 面板回调并释放引用。_stop_snippet_tracking 对已 shutdown 控件做了
        # 防护，不会因 set_tracking(False) 失败而跳过 Observable 断连。
        if getattr(document, 'tikz_preview', None) is self._tracked_tikz:
            self._stop_snippet_tracking()
        # 最后一个文档关闭后没有 new_active_document(None)。重跑目标解析，
        # 走空状态分支断开 _connected_preview、Git repo 和 Diff 临时状态。
        if self.workspace.get_active_document() is None:
            self.set_preview_document()

    def on_new_active_document(self, workspace, document):
        self.set_preview_document()

    def on_root_state_change(self, workspace, root_state):
        self.set_preview_document()

    def _set_tool_item_visible(self, widget, visible):
        _set_tool_item_visible(self.view, widget, visible)

    def on_preview_pop_state_changed(self, workspace, popped_out):
        # 弹出后 preview_panel 搬进独立窗口，detach 按钮在那里无意义（收回走窗口 X）；
        # 收回后恢复可见。update_buttons 也会顺带刷新按钮敏感状态。
        self._set_tool_item_visible(
            self.view.detach_button,
            not popped_out and not self._is_presentation_active())
        self.update_buttons()

    def _preview_target(self):
        '''当前模式该展示的文档。

        PDF 模式取预览目标（显式 root / magic root / 活跃文档）：整篇论文
        的产物挂在 root 上，跳转子文件后仍展示 root 的 PDF。片段模式
        取「正在编辑的文件」——图在章节文件里，跟着 root 会让用户在图里
        打字却看不到反应（root 打开时 get_root_or_active 恒返回 root）。'''
        if self.mode == 'snippet':
            document = self.workspace.get_active_latex_document()
            if document is not None:
                return document
        return self.workspace.get_preview_target_document()

    def set_preview_document(self):
        # 临时预览绑定在某个预览目标上：切到别的文档时立即退出，不能把
        # A 文档的 accepted 快照挂在 B 文档上。同一目标的重入不复位。
        target = self._preview_target()
        if (self.diff_preview_mode == 'accepted'
                and self._diff_view_document is not None
                and target is not self._diff_view_document):
            old_document = self._diff_view_document
            # document_removed 路径上旧文档已经 shutdown；不能再向它的
            # Preview/DiffReview 发恢复指令，只解除面板侧的状态引用。
            if old_document in self.workspace.open_documents:
                self._reset_accepted_preview_state(old_document)
            else:
                self.diff_preview_mode = 'full'
                self._diff_view_document = None
        # 切文档 / 切模式都要先停止对旧目标的片段跟踪：只有被展示的文档
        # 该起编译器。
        self._stop_snippet_tracking()

        # 子 tex 映射会激活另一个源码文档，但 PDF 目标通常仍是同一个
        # root Preview。重连其信号不等于切换 PDF，不能在这时退出框选工具。
        document = self._preview_target()
        new_preview = getattr(document, 'preview', None) if document is not None else None

        if self._connected_preview is not None:
            if not self._connected_is_typst:
                self._connected_preview.disconnect('area_mode_changed', self.on_area_mode_changed)
                if self._connected_preview is not new_preview:
                    # 真正离开这份 PDF 时才复位旧工具；同一 Preview 重入
                    # （如打开映射到的子文件）保持连续框选状态与当前区域。
                    # 最后文档关闭时 Preview 已 shutdown，只断信号，不再
                    # 操作其已释放的 UI/渲染状态。
                    if self.document in self.workspace.open_documents:
                        self._connected_preview.set_area_select_mode(False)
            self._connected_preview.disconnect('pdf_changed', self.on_pdf_changed)
            if not self._connected_is_typst:
                self._connected_preview.disconnect('position_changed', self.on_position_changed)
                self._connected_preview.disconnect('layout_changed', self.on_layout_changed)
                self._connected_preview.disconnect('pdf_stale_changed', self.on_pdf_stale_changed)
                self._connected_preview.disconnect('pdf_stale_hint', self.on_pdf_stale_hint)
                self._connected_preview.disconnect('diff_state_changed', self.on_diff_state_changed)
                self._connected_preview.disconnect('diff_position_changed', self.on_diff_position_changed)
                self._connected_preview.zoom_manager.disconnect('zoom_level_changed', self.on_zoom_level_changed)
                self._connected_preview.zoom_manager.disconnect('zoom_clamped', self.on_zoom_clamped)
                self._connected_preview.zoom_manager.disconnect('zoom_mode_changed', self.on_zoom_mode_changed)
            self._connected_preview = None
            self._connected_is_typst = False

        document = self._preview_target()
        self._ensure_preview_toolchain(document)
        self.document = document
        self._sync_diff_git_watch()

        if self.mode == 'snippet':
            self._show_snippet_document()
            return

        # 工具链仍未挂接（非 LaTeX 文档 / 已 shutdown）：无预览可展示。
        doc_preview = getattr(self.document, 'preview', None) if self.document != None else None
        if self.document == None or doc_preview is None:
            if self.mode == 'diff':
                # 没有可用的预览就没有 diff 可显示：档位与内容一起落回 pdf，
                # 不能只留一个亮着的 diff 档。
                self.mode = 'pdf'
                self._sync_mode_switch()
            self.view.show_mode_status(self.mode)
            self._sync_diff_toggle_visibility(None)
            self.update_label()
            self.update_buttons()
            self._detach_target_bar()
        else:
            view = self.document.preview.view
            # 必须确保 view 已在 stack 里：set_visible_child 对非子控件只发
            # GTK 警告、不切换可见页，面板会停在别的文档的 PDF 或全空。
            if view.get_parent() is None:
                self._attach_preview_toast_overlay(view)
                self.stack.add_child(view)
            self.stack.set_visible_child(view)
            # diff 档对可编译的 LaTeX 文档**常驻**：没有结果时进去是空状态
            # （说明怎么取基线），而不是一个点开无内容的死档位，也不是
            # 结果消失后连入口一起消失。旧实现按 diff_result 增删档位，
            # 结果一清入口就整个消失——"关掉之后不知道怎么再触发"。
            preview_target = self._target_document() or self.document
            if self.mode == 'diff' and not self._diff_document_supported(
                    preview_target):
                self.mode = 'pdf'
                self._sync_mode_switch()
                # 档位落回 pdf 时内容也要一起回正式 PDF：这份文档可能正停在
                # diff 空状态页（没有 showing_diff_pdf，不能只改档位）。
                doc_preview.show_main_pdf()
            self._sync_diff_toggle_visibility(preview_target)
            self.update_label()
            self.update_buttons()
            self.update_zoom_level()
            self._sync_zoom_action_state()
            # 拦截重入造成的一次双连：目标文档恰是上一个目标时，
            # _ensure_preview_toolchain 里的 latex_toolchain_ready 会同步再走
            # 一遍本方法并完成连接，回到这里就没必要再连一次（否则每个信号
            # 都会被处理两遍）。
            if self._connected_preview is not doc_preview:
                doc_preview.connect('pdf_changed', self.on_pdf_changed)
                is_typst = getattr(doc_preview, 'is_typst_preview', False)
                if not is_typst:
                    doc_preview.connect('area_mode_changed', self.on_area_mode_changed)
                    doc_preview.connect('position_changed', self.on_position_changed)
                    doc_preview.connect('layout_changed', self.on_layout_changed)
                    doc_preview.connect('pdf_stale_changed', self.on_pdf_stale_changed)
                    doc_preview.connect('pdf_stale_hint', self.on_pdf_stale_hint)
                    doc_preview.connect('diff_state_changed', self.on_diff_state_changed)
                    doc_preview.connect('diff_position_changed', self.on_diff_position_changed)
                    doc_preview.zoom_manager.connect('zoom_level_changed', self.on_zoom_level_changed)
                    doc_preview.zoom_manager.connect('zoom_clamped', self.on_zoom_clamped)
                    doc_preview.zoom_manager.connect('zoom_mode_changed', self.on_zoom_mode_changed)
                self._connected_preview = doc_preview
                self._connected_is_typst = is_typst
                self._attach_target_bar(view)
            # Typst 的预览任务只在成为展示目标时才启动（见 TypstWebPreview
            # 里对 primary 预览槽的说明）；每次切换都补一次启动尝试。
            ensure_started = getattr(doc_preview, 'ensure_started', None)
            if ensure_started is not None:
                ensure_started()

    def on_area_mode_changed(self, preview):
        active = bool(getattr(preview, 'area_select_mode', False))
        button = self.view.area_select_toggle
        if button.get_active() != active:
            button.set_active(active)
        available = self._area_tool_available()
        button.set_sensitive(available)
        self.view.magnifier_toggle.set_sensitive(available and not active)

    def _area_tool_available(self):
        doc_preview = self._displayed_pdf_preview()
        has_pdf = doc_preview is not None and doc_preview.poppler_document is not None
        return (has_pdf and self.mode == 'pdf'
                and not getattr(doc_preview, 'showing_diff_pdf', False)
                and is_ai_agent_enabled(self.workspace.settings))

    def _displayed_pdf_preview(self):
        '''当前实际展示的 PDF Preview；子 tex 激活时仍取 root 目标。'''
        if self.mode == 'pdf' and self._connected_preview is not None:
            return self._connected_preview
        return getattr(self.document, 'preview', None) if self.document is not None else None

    def _sync_area_tool(self, doc_preview, has_pdf, hide_for_mode):
        available = (not hide_for_mode and has_pdf
                     and not getattr(doc_preview, 'showing_diff_pdf', False)
                     and is_ai_agent_enabled(self.workspace.settings))
        button = self.view.area_select_toggle
        ai_enabled = is_ai_agent_enabled(self.workspace.settings)
        # AI 总开关关闭时入口直接消失，与其它 AI 批注入口一致。
        self._set_tool_item_visible(button, not hide_for_mode and ai_enabled)
        # 激活后仍须可点击取消，不能把按下态按钮本身设为 insensitive。
        button.set_sensitive(available)
        active = bool(getattr(doc_preview, 'area_select_mode', False))
        if button.get_active() != active:
            button.set_active(active)
        if not available and active:
            doc_preview.set_area_select_mode(False)
        self.view.magnifier_toggle.set_sensitive(
            has_pdf and not active and not hide_for_mode)

    def on_diff_state_changed(self, preview):
        '''Diff 结果出现/消失：维护工具栏状态，并在必要时落回 pdf。

        档位本身**不再**随结果显隐——它对可编译的 LaTeX 文档常驻（见
        set_preview_document）。旧实现按结果增删档位，结果一清入口就整个
        消失，用户再也找不到"再看一眼"的地方；这是"关掉之后不知道怎么
        再触发"的直接原因。

        三种情形分开处理，别混成一条「不在 diff 视图就回 pdf」：
        * 结果没了 → 如果正停在 diff 档，落回 pdf（档位仍在，只是空状态）；
        * 结果还在但视图被顶回正式 PDF → 档位保留、模式落回 pdf；
        * 正常在 diff 视图里（show_diff_pdf 自己发的这条）→ 什么都不做。
        * 用户还停在 Diff 空状态页 → 结果到了原地换页，失败/零改动则留在
          空状态并刷新文案，绝不把人踢回 pdf。'''
        available = preview.diff_result_usable
        self._sync_diff_navigator()
        self._sync_diff_status()
        self._sync_diff_unread(preview)
        # diff 结果到达 / 刷新结束时，源码→diff 正向同步的可用性会变：
        # 不刷新动作状态的话快捷键(Shift+F7)与菜单项可能仍停在禁用态。
        actions = getattr(getattr(self, 'workspace', None), 'actions', None)
        update_actions = getattr(actions, 'update_actions', None)
        if callable(update_actions):
            update_actions()
        if self.mode != 'diff':
            return
        if self._entering_diff:
            # 正在从其他档位进入 diff：结果不可用 / 页未加载好都是进入流程
            # 自己会处理的中间态，交给 set_mode 决定落空状态还是 diff PDF。
            # 这里若把模式改回 pdf，紧随其后的空状态页就会和档位对不上。
            return
        empty_shown = bool(getattr(preview, 'diff_empty_shown', False))
        if empty_shown:
            # Preview.set_diff_result 对可用结果已经自动原地加载；这里只兜
            # 住加载失败/零改动/失败结果：空状态页留着并换成对应说法。
            if available and not preview.showing_diff_pdf:
                preview.show_diff_pdf()
            if not preview.showing_diff_pdf:
                self._show_diff_empty(preview)
            return
        if not available and not preview.diff_refreshing:
            self.set_mode('pdf')
        elif available and not preview.showing_diff_pdf:
            # 结果换了（原地刷新失败/页还没加载好）：留在 pdf，但档位还在。
            was_accepted = self.diff_preview_mode == 'accepted'
            self.mode = 'pdf'
            self._sync_mode_switch()
            # 档位已经落回 pdf，画面也必须跟着回正式 PDF：用户可能正停在
            # diff 空状态页（此时 showing_diff_pdf 同样是 False）。
            preview.show_main_pdf()
            if was_accepted:
                self._reset_accepted_preview_state()
                self._sync_diff_status()

    def _ensure_preview_toolchain(self, document):
        '''预览目标没有工具链（也就没有 PreviewView）时补挂一次。

        会话恢复的非活跃文档是轻量的（attach_preview=False），工具链要等它
        被激活才建。而预览目标未必是活跃文档：多文件工程里 root 才是目标，
        用户只点开了某个章节文件 —— 此时目标文档没有 PreviewView，stack 只能
        显示空白占位，哪怕 root 的 PDF 早就在磁盘上。切到该章节即补挂。

        `_attach_latex_toolchain` 经 latex_toolchain_ready 把 view 加进 stack
        （见 on_latex_toolchain_ready）。通常在切换路径上 self.document 还是旧
        值，那里的「目标即本文档就重走一遍」分支不会触发；但若目标没变（仅因
        root_state_change 重跑），会同步重入一次 set_preview_document，那条
        路径的连接由 `_connected_preview` 身份判定去重。'''
        if document is None:
            return
        is_buildable = getattr(document, 'is_buildable_document', None)
        buildable = is_buildable() if callable(is_buildable) else None
        if buildable is False:
            return
        if buildable is not True and not document.is_latex_document():
            return
        if getattr(document, 'preview', None) is not None:
            return
        is_typst = getattr(document, 'is_typst_document', None)
        if callable(is_typst) and is_typst() is True:
            self.workspace._attach_typst_toolchain(document)
        else:
            self.workspace._attach_latex_toolchain(document)
        # 「从未编译过的文档自动收起预览栏」的判据在挂接前一律为真（没有
        # build_system / preview）。若这次显隐评估排在本方法之前（root_state_change
        # 路径是同步的），侧栏已经被收起，而工具链就绪信号只补连 build_state、
        # 不动侧栏，就会一直收着。idle 延迟到当前信号链结束再重估，避免在
        # 布局分配期间操作 OverlaySplitView。
        workspace_presenter = getattr(self.workspace, 'presenter', None)
        if workspace_presenter is not None:
            GLib.idle_add(workspace_presenter.update_preview_visibility, False)

    # ---------- 模式（整篇 PDF / TikZ 片段图） ----------

    def get_mode(self):
        return self.mode

    def toggle_mode(self):
        self.set_mode('pdf' if self.mode == 'snippet' else 'snippet')

    def set_mode(self, mode, auto_baseline=True):
        '''切换侧栏的展示对象（模式是会话级的，不持久化）。

        'diff' 与 'pdf' 共用同一个 PDF 视图，只是让那个 Preview 以覆盖方式
        加载 diff 排版 PDF，所以**不**重新挂工具链；但若当前不是 pdf 档
        （例如从片段档过来），仍需先把面板可见子切回该 PDF 视图，
        见下方 diff 分支里的 set_preview_document 调用。

        auto_baseline=False 给外部来源（Git 页「工作区 vs HEAD」PDF diff）
        用：结果已经由 git compare 填好，进入档位不能再自动取 HEAD 基线并
        重新跑一轮 DiffReview compare 把结果覆盖掉。

        没有结果时**不**落回 pdf，而是显示空状态：档位已经常驻，用户点进来
        必须得到解释与入口（"怎么取基线"），而不是被静默弹回去——那正是旧
        版本"关掉之后就找不到"的另一半。
        '''
        # 判据用**预览目标**而不是 self.document：多文件工程里用户在编辑
        # 子文件（可能是轻量文档、没有 preview），而 PDF/diff 挂在 root 上。
        # 用错对象会让"打开子文件后切不到 Diff"。
        if mode == 'diff' and not self._diff_document_supported(
                self._target_document() or self.document):
            mode = 'pdf'
        if mode == 'diff':
            # 档位可能还没建起来（面板刚连上这份文档）：先补上，否则下面的
            # _sync_mode_switch 找不到 diff 档会把它降级回 pdf。
            self._sync_diff_toggle_visibility(
                self._target_document() or self.document)
        if mode == self.mode:
            return
        previous = self.mode
        self.mode = mode
        self._sync_mode_switch()
        if mode == 'diff':
            # 每次进入 Diff 都从全量开始；临时预览不跨档位保留。
            if previous != 'diff':
                self._reset_accepted_preview_state()
            # 整个进入流程都算「正在进入 diff」：自动取基线、show_diff_pdf
            # 都可能同步发出 diff_state_changed（结果出现/被丢弃）。若让
            # 回调在流程中途把模式拨回 pdf，随后的 diff 空状态页就会和
            # 档位对不上。由本方法在 finally 里统一结束这个窗口。
            self._entering_diff = True
            try:
                if previous != 'pdf':
                    # 从片段档进入时，面板 stack 还停在片段视图 / 片段空状态页；
                    # diff 与 pdf 共用 PDF 视图，但那条「不用切子页」的捷径只
                    # 在已经显示 PDF 时成立。这里先按 pdf 目标恢复可见子与信号
                    # 连接，否则档位已是 diff、主区域却还是片段状态页。
                    self.set_preview_document()
                # 进入 Diff 档才懒取默认基线（git HEAD）：这是"跟着 Git 版本动"
                # 的入口——用户不必先按按钮，打开就该看到"相对上次提交改了什么"，
                # 其中既包括 agent 的改动，也包括自己手改的。
                diff_review = self._target_diff_review()
                if auto_baseline and diff_review is not None:
                    auto = getattr(diff_review, 'ensure_default_baseline', None)
                    advance = getattr(diff_review, 'refresh_git_baseline', None)
                    auto_taken = False
                    try:
                        if callable(auto):
                            auto_taken = auto()
                        # 用户提交过：基线要跟着前移，否则刚提交的内容还被当成
                        # "待审阅的改动"。提交是用户主动动作，看到 diff 变化符合
                        # 预期；不跟随才是意外。
                        if callable(advance) and not auto_taken:
                            auto_taken = advance()
                    except Exception:
                        # 基线只是便利：失败就走空状态页的正常路径。
                        auto_taken = False
                    if auto_taken and self._target_preview() is not None:
                        # 基线就位/前移。若手上已有结果，先按旧结果正常显示，
                        # 再异步重算——直接清掉会让档位变空白，像点了没反应。
                        self._start_diff_refresh()
                preview = self._target_preview()
                if preview is not None:
                    preview.show_diff_pdf()
                if preview is None or not preview.showing_diff_pdf:
                    # 没有可看的 diff PDF（还没基线/没编译/排版失败）：落到空
                    # 状态页，而不是把档位拨回去。档位留着，用户能读到原因。
                    self._show_diff_empty(preview)
            finally:
                self._entering_diff = False
            self.update_buttons()
            self._sync_diff_navigator()
            self._sync_diff_status()
            # 进入 Diff 档 = 看过了：把"有新改动"圆点熄灭。
            self._sync_diff_unread(preview)
            self._sync_mode_action_state()
            self.workspace.actions.update_actions()
            return
        if previous == 'diff':
            # 离开 diff 视图：切回正式 PDF。diff **结果**保留——用户只是
            # 去看别的内容，不是放弃审阅。临时预览是快照，不跨档位保留：
            # 先把 preview.diff_result 换回全量，否则再进 Diff 会把临时
            # PDF 当成 Full 显示。
            self._reset_accepted_preview_state()
            preview = self._target_preview()
            if preview is not None:
                preview.show_main_pdf()
        self.set_preview_document()
        self._sync_diff_navigator()
        self._sync_diff_status()
        # 刚离开 Diff 档：这一版结果已经看过了，圆点不该再亮。
        self._sync_diff_unread(self._target_preview())
        self._sync_mode_action_state()
        self.workspace.actions.update_actions()

    def _show_diff_empty(self, preview):
        '''让预览显示 Diff 空状态，并按当前处境填好入口与原因。

        原因（reason）是这一段的关键：老版本在"没有 phitex / 没编译"时完全是静默的，用户只能看到"什么都没发生"。现在每条都写明。
        '''
        if preview is None:
            return
        document = self._target_document()
        diff_review = self._target_diff_review()
        has_baseline = diff_review is not None and diff_review.has_baseline
        baseline_label = None
        if has_baseline:
            baseline_label = self._baseline_label(diff_review)
        head_available = self._git_available(document)
        reason = self._diff_unavailable_reason(document, diff_review)
        compare_failed = bool(
            diff_review is not None
            and getattr(diff_review, 'last_compare_failed', False))
        result = getattr(preview, 'diff_result', None)
        diff_failed = compare_failed or bool(
            isinstance(result, dict) and result.get('failed'))
        if reason is None and diff_failed:
            reason = _('Failed to typeset the diff; the document may have errors')
            detail = getattr(preview, 'diff_failure_detail', '')
            if not detail and diff_review is not None:
                errors = getattr(diff_review, 'last_compare_errors', None)
                if not isinstance(errors, (list, tuple)):
                    errors = ()
                for error in errors:
                    text = ' '.join(str(error).split())
                    if text:
                        detail = text[:300]
                        break
            if detail:
                reason = '{} — {}'.format(reason, detail)
        if (reason is None and has_baseline and diff_review is not None
                and not self._is_realtime_compare(diff_review)):
            reason = _('Click Refresh to typeset the diff')
        # 有基线、但没有结果：区分"此刻与基线一致"与"还在等构建"。
        # 前者是用户撤销掉自己所有改动后会看到的画面，必须说"没有改动"，
        # 否则他读到的"还没有可比较的内容"会像功能坏了。
        matches_baseline = bool(
            has_baseline and not diff_failed
            and diff_review.matches_current_text())
        # 源码相对基线变了，但排版级 compare 已跑完且零改动（例如只改了
        # 注释 / 空白 / 导言区命令）：这不是"等待构建"，也不该说"相对
        # 基线没改动"，否则像功能坏了。
        no_visible_changes = bool(
            has_baseline and not diff_failed and not matches_baseline
            and self._compared_without_visible_changes(diff_review))
        # 通过 Preview 自己的接口显示空状态：presenter 不该知道
        # preview.view.diff_empty 这个 widget 的存在（层级耦合会让
        # 这个面板的测试必须造出整棵 widget 树）。
        preview.show_diff_empty(has_baseline=has_baseline,
                                baseline_label=baseline_label,
                                head_available=head_available,
                                reason=reason,
                                handlers=self._diff_empty_handlers,
                                matches_baseline=matches_baseline,
                                no_visible_changes=no_visible_changes)
        # Diff 空状态页出现/刷新时同步页码胶囊显隐（此路径不经过 pdf_changed）。
        update_label = getattr(self, 'update_label', None)
        if callable(update_label):
            update_label()

    @staticmethod
    def _compared_without_visible_changes(diff_review):
        '''DiffReview 是否已比较当前正文且排版级零改动。'''
        if diff_review is None:
            return False
        checker = getattr(diff_review,
                          'compared_without_visible_changes', None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            return False

    @staticmethod
    def _typeset_diff_available():
        """当前环境能否产出排版级 diff（PhiTeX 1.0.3+）。"""
        try:
            from setzer.document.build_system.phitex_session.phitex_session import (
                PhitexSession)
            return bool(PhitexSession.supports_compare())
        except Exception:
            return False

    @staticmethod
    def _is_realtime_compare(diff_review):
        method = getattr(diff_review, 'is_realtime_diff', None)
        if callable(method):
            try:
                return bool(method())
            except Exception:
                pass
        return True

    def _diff_support_for(self, document):
        '''(available, reason)：优先问文档的 DiffReview（PhiTeX / latexdiff
        双后端），拿不到再回退旧的 PhiTeX 全局探测。'''
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        method = getattr(diff_review, 'typeset_diff_support', None)
        if callable(method):
            try:
                result = method()
                if (isinstance(result, (tuple, list)) and len(result) == 2
                        and isinstance(result[0], bool)):
                    return bool(result[0]), result[1]
            except Exception:
                pass
        available = bool(self._typeset_diff_available())
        return available, None if available else 'phitex-version'

    @staticmethod
    def _baseline_label(diff_review):
        source = getattr(diff_review, 'baseline_source', None)
        if source == 'git':
            # 基线钉的是具体提交：短 sha 能让用户认出是哪一次，比笼统的
            # "HEAD" 更有信息量（尤其提交过几次之后）。
            ref = getattr(diff_review, 'baseline_ref', None) or ''
            if isinstance(ref, str) and len(ref) >= 7:
                return _('the last commit ({sha})').format(sha=ref[:7])
            return _('the last commit')
        if source == 'manual':
            return _('a snapshot you took')
        if source == 'ai':
            return _('the document before the AI task')
        return _('an earlier snapshot')

    def _target_document(self):
        return self.workspace.get_preview_target_document()

    def _target_diff_review(self):
        document = self._target_document()
        build_system = getattr(document, 'build_system', None) if document else None
        return getattr(build_system, 'diff_review', None)

    def _sync_diff_toggle_visibility(self, document):
        '''预览工具栏：文档不支持 diff 时置灰档位。'''
        self.view.set_diff_toggle_visible(self._diff_document_supported(document))

    def _diff_document_supported(self, document):
        """档位是否可用：能编译出 PDF 的 LaTeX 文档，且 PhiTeX 支持 compare。

        两个条件缺一不可，理由不同：
        * 没有 PDF 就没有"排版级改动"可谈；
        * 没有 PhiTeX 的 `session compare` 就没有可用的对比引擎。Diff 的
          价值在于"改完立刻能看到排版结果"，靠事后手动刷新或文本级降级都
          达不到这个实时性，所以那种环境下**不提供**这一档，而不是给一个
          半成品。

        刻意**不**看"有没有 diff 结果"——档位常驻是这一版的核心决定。
        """
        if document is None or not document.is_latex_document():
            return False
        if getattr(document, 'preview', None) is None:
            return False
        return self._diff_support_for(document)[0]

    @staticmethod
    def _git_available(document):
        if document is None or document.get_filename() is None:
            return False
        filename = document.get_filename()
        try:
            from setzer.app.service_locator import ServiceLocator
            if not ServiceLocator.get_settings().get_value(
                    'preferences', 'git_integration'):
                return False
            from setzer.helpers import phitex_compare
            from setzer.vcs.git_repository import GitRepository
            if GitRepository.get_for_path(filename) is None:
                return False
            # 空仓库（没有 HEAD）没有“上一次提交”可比：回到手动基线入口。
            return phitex_compare.has_head_commit(os.path.dirname(filename))
        except Exception:
            return False

    def _diff_unavailable_reason(self, document, diff_review):
        '''为什么现在看不到 diff（None = 没有特别原因）。'''
        if document is None:
            return None
        available, reason = self._diff_support_for(document)
        if available:
            return None
        messages = {
            'phitex-version': _('Typeset diffs need PhiTeX 1.0.3 or newer'),
            'no-latexdiff': _('Typeset diffs need latexdiff (install it with '
                              'TeX Live or MiKTeX)'),
            'no-engine': _('No LaTeX compiler is available for typeset diffs'),
        }
        return messages.get(reason)

    # ---- 基线入口（空状态页 / 命令面板 / 快捷键共用） ----

    def on_diff_set_baseline(self):
        '''以"此刻的文档"为基线。'''
        self._take_diff_baseline('manual')

    def on_diff_compare_head(self):
        '''以 HEAD 为基线（工作区 vs 最后一次提交）。'''
        if not self._git_available(self._target_document()):
            return
        self._take_diff_baseline('git')

    def _take_diff_baseline(self, source):
        document = self._target_document()
        if document is None:
            return
        # 取基线前先落盘。git 通道的快照按**磁盘**内容做（git add -A 读的是
        # 工作区），而用户此刻可能正在改还没保存：不落盘就会把"内存里已有的
        # 改动"一并算进基线，随后立刻显示成差异——看起来像"刚取完基线就冒出
        # 一堆改动"。文件通道同理。子文件缓冲区也要保存：latexdiff/git 快照
        # 覆盖整个工程，只存主文件会让未保存的子文件改动漏拍。
        save_project = getattr(self.workspace, 'save_project_documents', None)
        if callable(save_project):
            save_project(document)
        elif document.source_buffer.get_modified():
            document.save_to_disk(show_toast=False)
        ok, reason = self.workspace.snapshot_diff_baseline(document, source=source)
        if not ok:
            self._report_baseline_failure(reason)
            return
        # 基线换好之后立刻重算一次：用户按了按钮就该看到反馈，而不是等
        # 下一次自动构建（可能根本没有下一次）。
        preview = self._target_preview()
        if preview is not None:
            preview.set_diff_result(None)
        self._request_diff_refresh()
        if self.mode != 'diff':
            self.set_mode('diff')

    def on_diff_refresh(self):
        '''用当前基线重算一次（空状态里的 Refresh）。'''
        self._request_diff_refresh()

    def _start_diff_refresh(self):
        '''发起一次比较（无提示）。

        与 `_request_diff_refresh` 的差别：这条用于"基线刚就位、结果还没出"
        的自动路径，不弹任何"没有改动"之类的 toast（用户只是刚打开档位）。
        有现成 PDF 就直接比较，否则先构建。
        '''
        diff_review = self._target_diff_review()
        preview = self._target_preview()
        if diff_review is None:
            return
        if preview is not None and preview.showing_diff_pdf:
            preview.begin_diff_refresh()
        self._sync_diff_status()
        document = self._target_document()
        save_project = getattr(self.workspace, 'save_project_documents', None)
        if callable(save_project):
            try:
                save_project(document)
            except Exception:
                pass
        else:
            buffer = getattr(document, 'source_buffer', None)
            getter = getattr(buffer, 'get_modified', None)
            try:
                if callable(getter) and getter():
                    document.save_to_disk(show_toast=False)
            except Exception:
                pass
        pdf_filename = getattr(preview, 'pdf_filename', None) if preview else None
        if pdf_filename and os.path.isfile(pdf_filename):
            if not self._is_realtime_compare(diff_review):
                # 通用后端非实时：自动路径（进入 Diff 档 / 提交后基线前移）
                # 也必须按手动比较发起，否则会被非实时门控直接挡掉。
                request = getattr(diff_review, 'request_manual_compare', None)
                if callable(request):
                    request(pdf_filename)
                else:
                    diff_review.diff_after_build(pdf_filename)
            else:
                diff_review.diff_after_build(pdf_filename)
            return
        if not self._is_realtime_compare(diff_review):
            mark = getattr(diff_review, 'mark_manual_compare_pending', None)
            if callable(mark):
                mark()
        action = self.workspace.actions.actions.get('build')
        if action is not None:
            action.activate(None)

    def _request_diff_refresh(self, notify=True):
        '''踢一次 compare。

        正常路径是"构建成功后由 BuildSystem 调 diff_after_build"；手动刷新
        需要先保证有一份最新的正式 PDF——已经编译过就直接比较，否则先构建。
        PhiTeX 首次启动时磁盘上可能已有旧 PDF、但 watch 还没起来：此时自动
        触发一次构建，构建成功后由现有回调完成比较，而不是让用户再找编译
        按钮。已有构建在进行时只等待，不重复触发。

        `notify`：手动点 Refresh 时为 True —— 什么都没发生时也要说一声
        （"没有改动" / "还没有基线"），否则按钮看起来是坏的。用户取完基线
        后的自动刷新也走这里，但不需要额外提示（空状态页本身已经说明了）。
        '''
        document = self._target_document()
        diff_review = self._target_diff_review()
        preview = self._target_preview()
        if document is None or diff_review is None:
            return
        if preview is not None and (preview.showing_diff_pdf
                                    or preview.diff_empty_shown):
            preview.begin_diff_refresh()
            self._sync_diff_status()
        pdf_filename = getattr(preview, 'pdf_filename', None) if preview else None
        if pdf_filename and os.path.isfile(pdf_filename):
            from setzer.document.diff_view import diff_review as diff_review_module
            save_project = getattr(self.workspace, 'save_project_documents', None)
            if callable(save_project):
                try:
                    save_project(document)
                except Exception:
                    pass
            else:
                buffer = getattr(document, 'source_buffer', None)
                getter = getattr(buffer, 'get_modified', None)
                try:
                    if callable(getter) and getter():
                        document.save_to_disk(show_toast=False)
                except Exception:
                    pass
            realtime = self._is_realtime_compare(diff_review)
            if not realtime:
                request = getattr(diff_review, 'request_manual_compare', None)
                if callable(request):
                    outcome = request(pdf_filename)
                else:
                    outcome = diff_review.diff_after_build(pdf_filename)
            else:
                outcome = diff_review.diff_after_build(pdf_filename)
            # 实时后端（PhiTeX）的 no-session 通常只是 watch 还没起来（首次
            # 启动、旧 PDF 已存在）。Refresh 直接带上一次构建，成功后由
            # BuildSystem 的 diff_after_build 自动补出比较结果。
            auto_building = False
            if (realtime and outcome == diff_review_module.DIFF_NO_SESSION):
                auto_building = self._trigger_diff_refresh_build(document)
            if notify and not auto_building:
                self._report_refresh_outcome(outcome, preview,
                                             diff_review_module)
            # 结果为空（与基线一致 / 没有可用 session）：空状态页要换成
            # 对应说法，而不是一直停在"等待构建"。
            if (self.mode == 'diff' and preview is not None
                    and not preview.showing_diff_pdf):
                self._show_diff_empty(preview)
            return
        # 还没有正式 PDF：走与手动构建按钮同一条动作，不直接碰
        # build_system（构建模式/校验/保存提示都在 action 里）。
        # 通用后端先挂起手动比较请求，本轮构建完成后自动补跑。
        if not self._is_realtime_compare(diff_review):
            mark = getattr(diff_review, 'mark_manual_compare_pending', None)
            if callable(mark):
                mark()
        action = self.workspace.actions.actions.get('build')
        if action is not None:
            action.activate(None)

    def _trigger_diff_refresh_build(self, document):
        '''为 PhiTeX diff 刷新补起一次构建；返回是否已经消费这次刷新。

        构建在途时（含正在停止）不重复激活构建动作，只让调用方维持
        等待状态；没有构建动作则返回 False，交给原有 toast 路径兜底。
        '''
        build_system = getattr(document, 'build_system', None)
        get_state = getattr(build_system, 'get_build_state', None)
        state = None
        if callable(get_state):
            try:
                state = get_state()
            except Exception:
                state = None
        if state in ('building_in_progress', 'building_to_stop'):
            return True
        action = self.workspace.actions.actions.get('build')
        if action is None:
            return False
        action.activate(None)
        return True

    def _report_refresh_outcome(self, outcome, preview, module):
        '''把"没做成"的原因说给用户听（成功时不打扰：结果自会显示）。'''
        if outcome == module.DIFF_IDENTICAL:
            diff_review = self._target_diff_review()
            if self._compared_without_visible_changes(diff_review):
                toast.show(_('The source differs from the baseline, but the '
                             'typeset PDF is unchanged'), timeout=4,
                           key='diff_refresh_novisible')
            else:
                toast.show(_('No changes since the baseline'), timeout=3,
                           key='diff_refresh_nochange')
        elif outcome == module.DIFF_NO_BASELINE:
            toast.show(_('Set a baseline first'), timeout=3,
                       key='diff_refresh_nobaseline')
        elif outcome == module.DIFF_NO_SESSION:
            message = _('The typeset diff needs a running PhiTeX build')
            diff_review = self._target_diff_review()
            if (diff_review is not None
                    and not self._is_realtime_compare(diff_review)):
                message = _('The typeset diff needs latexdiff and a working '
                            'LaTeX compiler')
            toast.show(message, timeout=4, key='diff_refresh_nosession')


    def _report_baseline_failure(self, reason):
        messages = {
            'not-latex': _('Diff works on LaTeX documents only'),
            'unsaved': _('Save the document before taking a baseline'),
            'no-toolchain': _('This document has no build chain yet'),
            'snapshot-failed': _('Could not take a baseline snapshot here'),
            'no-git': _('This folder is not a Git repository'),
        }
        message = messages.get(reason)
        if message is None:
            return
        toast.show(message, timeout=4)

    def on_diff_position_changed(self, preview):
        '''导航器所指的改动变了（进入 diff 视图 / 上一下一处 / 点击高亮）。'''
        self._sync_diff_navigator()

    def on_diff_nav_previous(self):
        preview = self._target_preview()
        if preview is not None:
            preview.step_diff_change(-1)

    def on_diff_accept_current(self):
        """接受导航器当前指着的这一处。

        与弹窗里的 Accept 走同一条业务路径（DiffReview.accept_block），
        只是省掉一次点开弹窗的操作——审阅时最常用的就是"这处没问题，继续"。
        """
        preview = self._target_preview()
        if preview is None:
            return
        index = preview.diff_change_index
        visible = preview.visible_diff_rectangles() if hasattr(
            preview, 'visible_diff_rectangles') else []
        if not isinstance(index, int) or not 0 <= index < len(visible):
            index = 0
        if not visible:
            return
        block_id = visible[index].get('block_id')
        diff_review = self._target_diff_review()
        if diff_review is None or not block_id:
            return
        # 下标由 DiffReview.accept_block 统一重锚：接受当前块后列表左移，
        # 原地下标已经指向下一处，不能再 step(+1)（会跳过一处）。
        diff_review.accept_block(block_id)

    def on_diff_nav_next(self):
        preview = self._target_preview()
        if preview is not None:
            preview.step_diff_change(1)

    def _sync_diff_git_watch(self):
        """订阅当前目标文档所属仓库的 state_changed。

        GitRepository 已经监听 `.git/index` 与 `.git/HEAD`（500ms 去抖），
        提交/切分支都会触发 state_changed。这里只是搭上这班车：基线跟着
        HEAD 前移，然后重算——用户在 Diff 档里提交之后，画面会自动更新到
        "相对新提交的改动"，不用切走再切回。
        """
        repo = None
        try:
            from setzer.app.service_locator import ServiceLocator
            git_enabled = ServiceLocator.get_settings().get_value(
                'preferences', 'git_integration')
            from setzer.vcs.git_repository import GitRepository
            document = self._target_document()
            if (git_enabled and document is not None
                    and document.get_filename()):
                repo = GitRepository.get_for_path(document.get_filename())
        except Exception:
            repo = None
        if repo is self._diff_git_repo:
            return
        if self._diff_git_repo is not None:
            try:
                self._diff_git_repo.disconnect('state_changed',
                                               self.on_diff_repo_state_changed)
            except (KeyError, AttributeError):
                pass
        self._diff_git_repo = repo
        if repo is not None:
            try:
                repo.connect('state_changed', self.on_diff_repo_state_changed)
            except AttributeError:
                self._diff_git_repo = None

    def on_diff_repo_state_changed(self, repo):
        """仓库状态变了（可能是提交）：前移基线并重算。

        只在真的前移了才动画面——普通的文件保存也会触发 state_changed，
        那种情况基线没变，不需要重算（否则每存一次都白跑一次 compare）。
        """
        if self._diff_git_repo is not None and repo is not self._diff_git_repo:
            return
        diff_review = self._target_diff_review()
        advance = getattr(diff_review, 'refresh_git_baseline', None)
        if not callable(advance):
            return
        try:
            advanced = advance()
        except Exception:
            advanced = False
        if not advanced:
            return
        if self._target_preview() is not None:
            self._start_diff_refresh()
        self._sync_diff_navigator()
        self._sync_diff_status()
        self._sync_diff_unread(self._target_preview())

    def _sync_diff_unread(self, preview=None):
        """Diff 档的"有新改动"圆点。

        判据是"这一版结果我还没在 Diff 档里看过"，而不是"有结果"：
        后者会让圆点在每次构建后重新亮起，哪怕用户正看着同一批改动。
        """
        preview = preview if preview is not None else self._target_preview()
        result = getattr(preview, 'diff_result', None) if preview is not None else None
        if result is None or self.mode == 'diff':
            if self.mode == 'diff' and result is not None:
                # 正在看：记为已看过，切走后不再点亮。
                self._diff_seen_result = self._result_identity(result)
            else:
                self._diff_seen_result = None
            self.view.set_diff_unread(False)
            return
        identity = self._result_identity(result)
        unread = identity != self._diff_seen_result
        self.view.set_diff_unread(unread)

    @staticmethod
    def _result_identity(result):
        """结果的"身份"：同一版结果重复送达不该再点亮圆点。

        用改动条数 + 首个块指纹做摘要：内容变了就必须亮，内容没变就不亮。
        """
        if not result:
            return None
        changes = result.get('changes') or ()
        first = changes[0].get('block_id') if changes else None
        return (len(changes), first, bool(result.get('failed')))

    def _sync_diff_navigator(self):
        '''右侧 diff 导航组：胶囊（上一处/接受/下一处）与上方批量接受按钮。

        Full 档里：待审块正常导航；「全部接受 / 接受其余 N 项」始终给，
        有待定块时跳过它们。Accepted 档里只导航已接受块（可点击取回），
        隐藏接受按钮与批量接受按钮。'''
        preview = self._target_preview()
        in_diff = self.mode == 'diff'
        accepted_mode = self.diff_preview_mode == 'accepted'
        total = 0
        if preview is not None and preview.showing_diff_pdf:
            total = len(preview.visible_diff_rectangles())
        nav_visible = in_diff and total > 0
        accept_visible = False
        accept_label = ''
        accept_tooltip = ''
        if (in_diff and not accepted_mode and preview is not None
                and preview.showing_diff_pdf):
            changes = (preview.diff_result or {}).get('changes') or ()
            accepted = getattr(preview, 'diff_accepted_blocks', None) or set()
            undecided = getattr(preview, 'diff_undecided_blocks', None) or set()
            pending = [change for change in changes
                       if isinstance(change, dict)
                       and change.get('block_id')
                       and change.get('block_id') not in accepted]
            undecided_count = sum(1 for change in pending
                                  if change.get('block_id') in undecided)
            others = len(pending) - undecided_count
            if others > 0:
                accept_visible = True
                if undecided_count:
                    accept_label = _('Accept Others ({})').format(others)
                    accept_tooltip = _(
                        'Accept all pending changes except those marked as undecided')
                else:
                    accept_label = _('Accept All')
                    accept_tooltip = _('Accept all pending changes')
        self.view.set_diff_nav_visible(
            in_diff and (nav_visible or accept_visible))
        set_buttons_visible = getattr(
            self.view, 'set_diff_nav_buttons_visible', None)
        if callable(set_buttons_visible):
            set_buttons_visible(nav_visible)
        set_accept_all = getattr(self.view, 'set_diff_accept_all', None)
        if callable(set_accept_all):
            set_accept_all(accept_visible, accept_label, accept_tooltip)
        if not nav_visible:
            return
        index = preview.diff_change_index
        if not isinstance(index, int) or not 0 <= index < total:
            index = 0
        try:
            self.view.set_diff_nav_state(
                index, total, accepted_mode=accepted_mode)
        except TypeError:
            self.view.set_diff_nav_state(index, total)

    def _sync_diff_view_switch(self, preview=None):
        '''全量/已接受态切换器的显隐、启用与 active 回写。'''
        preview = preview if preview is not None else self._target_preview()
        visible = (self.mode == 'diff' and preview is not None
                   and preview.diff_result_usable)
        self.view.set_diff_view_switch_visible(visible)
        if not visible:
            return
        diff_review = self._target_diff_review()
        result = getattr(preview, 'diff_result', None) if preview is not None else None
        reviewable = bool(
            (diff_review is not None
             and getattr(diff_review, 'has_baseline', False))
            or (isinstance(result, dict) and result.get('source') == 'git'))
        if self.diff_preview_mode == 'accepted' and not reviewable:
            self._reset_accepted_preview_state()
        self.view.set_diff_view_switch_sensitive(reviewable)
        self._syncing_diff_view_switch = True
        try:
            self.view.set_diff_view_mode(self.diff_preview_mode)
        finally:
            self._syncing_diff_view_switch = False

    def _on_diff_view_switch_changed(self, group, parameter):
        if self._syncing_diff_view_switch:
            return
        name = group.get_active_name()
        if name not in ('full', 'accepted'):
            self._sync_diff_view_switch()
            return
        self.set_diff_preview_mode(name)

    def set_diff_preview_mode(self, mode):
        '''切换 Diff 档显示范围：full（待审）或 accepted（已接受，可取回）。'''
        if mode not in ('full', 'accepted'):
            return
        preview = self._target_preview()
        diff_review = self._target_diff_review()
        if mode == self.diff_preview_mode:
            self._sync_diff_view_switch(preview)
            return
        if mode == 'accepted':
            result = (getattr(preview, 'diff_result', None)
                      if preview is not None else None)
            reviewable = bool(
                diff_review is not None
                and getattr(diff_review, 'has_baseline', False))
            if not reviewable and isinstance(result, dict):
                reviewable = result.get('source') == 'git'
            if (preview is None or not preview.diff_result_usable
                    or not reviewable):
                self._sync_diff_view_switch(preview)
                return
            self.diff_preview_mode = 'accepted'
            self._diff_view_document = self._target_document()
            setter = getattr(preview, 'set_diff_show_accepted', None)
            if callable(setter):
                setter(True)
            self._sync_diff_view_switch(preview)
            self._sync_diff_status()
            self._sync_diff_navigator()
            return

        self.diff_preview_mode = 'full'
        self._diff_view_document = None
        if preview is not None:
            setter = getattr(preview, 'set_diff_show_accepted', None)
            if callable(setter):
                setter(False)
        self._sync_diff_view_switch(preview)
        self._sync_diff_status()
        self._sync_diff_navigator()

    def _reset_accepted_preview_state(self, document=None):
        '''退出 Accepted 显示范围并复位到 full（不重跑 compare）。'''
        if document is None:
            document = self._target_document()
        preview = getattr(document, 'preview', None) if document else None
        if preview is not None:
            setter = getattr(preview, 'set_diff_show_accepted', None)
            if callable(setter):
                setter(False)
        build_system = getattr(document, 'build_system', None) if document else None
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is not None:
            deactivate = getattr(
                diff_review, 'set_accepted_preview_active', None)
            if callable(deactivate):
                deactivate(False)
        self.diff_preview_mode = 'full'
        self._diff_view_document = None

    def _restore_full_diff_result(self, document=None):
        '''兼容旧路径：确保 preview 里不是临时结果（现在已不再生成临时结果）。'''
        if document is None:
            document = self._target_document()
        preview = getattr(document, 'preview', None) if document else None
        build_system = getattr(document, 'build_system', None) if document else None
        diff_review = getattr(build_system, 'diff_review', None)
        if preview is None or diff_review is None:
            return
        full_result = (diff_review.full_result()
                       if diff_review.full_result_ready() else None)
        if getattr(preview, 'diff_result', None) is full_result:
            return
        preview.set_diff_result(full_result)

    def leave_accepted_preview(self):
        '''源码被改（如 Revert）或需要返回 Full 时退出 Accepted 范围。'''
        if self.diff_preview_mode != 'accepted':
            return
        preview = self._target_preview()
        self._reset_accepted_preview_state()
        self._sync_diff_view_switch(preview)
        self._sync_diff_status()
        self._sync_diff_navigator()

    def on_accepted_preview_failed(self, reason):
        '''保留兼容入口：旧的临时预览失败路径已不再触发。'''
        if self.diff_preview_mode == 'accepted':
            self.leave_accepted_preview()
        messages = {
            'no-session': _('The typeset diff needs a running PhiTeX build'),
            'not-locatable': _('Could not build the accepted-state preview: a pending change could not be located'),
        }
        diff_review = self._target_diff_review()
        if (diff_review is not None
                and not self._is_realtime_compare(diff_review)):
            messages['no-session'] = _('The typeset diff needs latexdiff and '
                                       'a working LaTeX compiler')
        toast.show(
            messages.get(reason, _('Could not build the accepted-state preview')),
            timeout=5, key='diff_accepted_preview_failed')

    def on_diff_accept_all(self):
        '''一键接受所有待审块（跳过待定块），toast 提供撤销快照。'''
        diff_review = self._target_diff_review()
        if diff_review is None:
            return
        snapshot = diff_review.review_snapshot()
        count = diff_review.accept_blocks_except_undecided()
        if not count:
            return

        def undo():
            diff_review.restore_review_snapshot(snapshot)

        toast.show(
            _ngettext('Accepted {} change', 'Accepted {} changes',
                      count).format(count),
            timeout=6, throttle_ms=None, key='diff_accept_others',
            button_label=_('Undo'), on_button_clicked=undo)

    def _sync_diff_status(self):
        """工具栏的刷新态、来源说明与改动计数。

        只看"有多少处改动"，不再按归属过滤：跟随 Git 基线之后，提交前的
        改动本来就是人和 agent 混在一起的，让用户先选"按谁筛"只会多一层
        无用的决策。
        """
        preview = self._target_preview()
        in_diff = self.mode == 'diff'
        refreshing = bool(preview is not None and preview.diff_refreshing)
        self.view.set_diff_refreshing(refreshing)
        result = (getattr(preview, 'diff_result', None)
                  if preview is not None else None)
        diff_review = self._target_diff_review()
        # 非实时引擎（latexdiff）时显示手动刷新按钮；PhiTeX 自动刷新不需要。
        needs_manual_refresh = (
            in_diff and diff_review is not None
            and not self._is_realtime_compare(diff_review))
        self.view.set_diff_refresh_button_visible(needs_manual_refresh)
        untracked = bool(getattr(diff_review, 'baseline_file_untracked', False))
        accepted_mode = self.diff_preview_mode == 'accepted'
        if in_diff and accepted_mode:
            self.view.set_diff_source_hint(
                _('Showing accepted changes — click one to restore it'))
        elif untracked:
            self.view.set_diff_source_hint(
                _('This file is not in the last commit, so all of it shows as added'))
        elif result is not None and result.get('source') == 'git':
            self.view.set_diff_source_hint(
                _('Comparing the working tree with the last commit'))
        else:
            self.view.set_diff_source_hint(None)
        count = preview.visible_change_count() if preview is not None else 0
        try:
            self.view.set_diff_count(
                count if in_diff else 0, accepted=accepted_mode)
        except TypeError:
            self.view.set_diff_count(count if in_diff else 0)
        self._sync_diff_view_switch(preview)
        self._sync_diff_navigator()

    def _target_preview(self):
        '''预览目标文档的 Preview（多文件工程里是 root 的那份）。

        刻意用 get_preview_target_document 而非 self.document：片段模式下
        self.document 是正在编辑的子文件，而 diff 挂在产出整篇 PDF 的那份
        文档上（与 'pdf' 模式同一目标）。'''
        document = self.workspace.get_preview_target_document()
        return getattr(document, 'preview', None) if document is not None else None

    def _sync_mode_switch(self):
        '''把 self.mode 落到分段控件上（按**档位名**定位，不按索引）。

        name 定位是刚需：diff 档按需增删，索引会随它漂移。set_active_name
        对未知名字会打 CRITICAL 并拒绝赋值，所以档位不存在时先降级到 pdf
        ——这条同时兜住"结果已清但档位还没被移除"的短暂窗口。
        '''
        name = self.mode
        if self.view.mode_switch.get_toggle_by_name(name) is None:
            name = 'pdf'
            self.mode = 'pdf'
        self._syncing_mode_switch = True
        try:
            self.view.mode_switch.set_active_name(name)
        finally:
            self._syncing_mode_switch = False

    def _on_mode_switch_changed(self, group, parameter):
        if self._syncing_mode_switch:
            return
        name = group.get_active_name()
        if name is None:
            # 全灭兜底：get_active_name() 无选中时返回 None（get_active() 则
            # 返回 G_MAXUINT）。ToggleGroup 允许全灭，拨回当前档，恒有一档亮。
            self._sync_mode_switch()
            return
        if name == 'help':
            # 历史遗留档位名（旧版把帮助塞在第四档）：现在的分组控件里不该
            # 再有它，收到就把档位拨回当前模式，避免停在全灭状态。
            self._sync_mode_switch()
            return
        self.set_mode(name)

    def _sync_mode_action_state(self):
        '''同步"当前模式"两个有状态动作（命令面板按 state 渲染条目）。'''
        action = self.workspace.actions.actions.get('toggle-preview-snippet-mode')
        if action is not None:
            action.set_state(GLib.Variant.new_boolean(self.mode == 'snippet'))
        diff_action = self.workspace.actions.actions.get('toggle-diff-view')
        if diff_action is not None:
            diff_action.set_state(GLib.Variant.new_boolean(self.mode == 'diff'))

    def _show_snippet_document(self):
        '''片段模式的可见子与跟踪目标（目标是 self.document，即正在编辑的
        文件，由 _preview_target 按模式解析）。'''
        tikz = getattr(self.document, 'tikz_preview', None) if self.document != None else None
        self._detach_target_bar()
        if tikz is None:
            self.view.snippet_view.set_source(None)
            self.view.show_mode_status('snippet')
        else:
            # 先让视图渲染当前 state，再开跟踪——set_tracking(True) 会立即
            # 评估一次，评估结果经信号推回视图。
            self.view.snippet_view.set_source(tikz)
            tikz.connect('tikz_preview_state_changed', self.on_snippet_state_changed)
            self._tracked_tikz = tikz
            tikz.set_tracking(True)
            self.stack.set_visible_child(self.view.snippet_view)
        self.update_label()
        self.update_buttons()

    def _stop_snippet_tracking(self):
        tikz = self._tracked_tikz
        if tikz is None:
            return
        # 先解除面板持有；关闭已 shutdown 的文档时，set_tracking 可能碰到
        # 已销毁控件，但不能因此跳过 Observable 断连。
        self._tracked_tikz = None
        try:
            tikz.set_tracking(False)
        except Exception:
            pass
        try:
            tikz.disconnect('tikz_preview_state_changed', self.on_snippet_state_changed)
        except (KeyError, TypeError, AttributeError):
            pass

    def on_snippet_state_changed(self, tikz):
        '''帧的有无决定 zoom± 的敏感状态（画面本身由片段视图自渲染）。'''
        has_frame = tikz.state.texture is not None
        self.view.zoom_controls.set_visible(has_frame)
        self.view.zoom_in_button.set_sensitive(has_frame)
        self.view.zoom_out_button.set_sensitive(has_frame)

    def _on_snippet_retry_clicked(self, button):
        if self._tracked_tikz is not None:
            self._tracked_tikz.retry()

    def _on_snippet_open_preferences_clicked(self, button):
        '''空状态里的「去开启」：打开设置并直接落在 Editor 页的开关上。

        与汉堡菜单、命令面板共用 win.show-preferences-dialog 动作，打开
        后再切到 Editor 页；页名未被识别时对话框停在主页，不会报错。
        '''
        # 局部导入：dialog_locator 会连带构造所有对话框的模块，不适合
        # 放在面板 presenter 的顶层（与文件侧栏的用法一致）。
        from setzer.dialogs.dialog_locator import DialogLocator

        self.main_window.activate_action('win.show-preferences-dialog', None)
        dialog = DialogLocator.get_dialog('preferences')
        dialog.reveal_page('editor')

    def zoom_in(self):
        '''工具栏 zoom+ 的公共入口：片段模式路由到片段视图。'''
        if self.mode == 'snippet':
            if not self.view.snippet_view.zoom_in():
                self._show_zoom_toast('in')
            return
        document = self.workspace.get_preview_target_document()
        doc_preview = getattr(document, 'preview', None) if document is not None else None
        if doc_preview is not None:
            doc_preview.zoom_manager.zoom_in()

    def zoom_out(self):
        if self.mode == 'snippet':
            if not self.view.snippet_view.zoom_out():
                self._show_zoom_toast('out')
            return
        document = self.workspace.get_preview_target_document()
        doc_preview = getattr(document, 'preview', None) if document is not None else None
        if doc_preview is not None:
            doc_preview.zoom_manager.zoom_out()

    def on_pdf_changed(self, preview):
        self.update_label()
        self.update_buttons()
        self._sync_zoom_action_state()

    def on_position_changed(self, preview):
        self.update_label_throttled()

    def on_layout_changed(self, preview):
        self.update_label()

    def on_pdf_stale_changed(self, preview):
        # 构建失败未产出 PDF 时在页码区显示红色提示；只有新 PDF 成功加载
        # 提交（load_pdf 清除 stale）或预览清空时才隐藏。由
        # preview.set_pdf_is_stale 触发。
        self.update_label()
        self.update_buttons()

    def on_pdf_stale_hint(self, preview):
        # stale 状态未变、但构建模式（自动/手动）可能已变：只重算提示显隐，
        # 不重复刷新按钮与批注。
        self.update_label()

    def on_zoom_level_changed(self, preview):
        self.update_label()
        # fit-to-width 动画期间 zoom_level_changed 每帧触发；update_buttons
        # 会重算全部工具栏显隐、无障碍描述与菜单动作，绝大部分与缩放无关。
        # PDF 档只需更新缩放按钮的上下限敏感态；片段档仍走完整刷新。
        if self.mode == 'snippet':
            self.update_buttons()
        else:
            self._update_zoom_sensitivity()
        self.update_zoom_level()
        self._sync_zoom_action_state()

    def _update_zoom_sensitivity(self):
        doc_preview = (getattr(self.document, 'preview', None)
                       if self.document is not None else None)
        if doc_preview is None or getattr(doc_preview, 'is_typst_preview', False):
            return
        has_pdf = doc_preview.poppler_document is not None
        if not has_pdf:
            self.view.zoom_in_button.set_sensitive(False)
            self.view.zoom_out_button.set_sensitive(False)
            return
        zoom_level = doc_preview.zoom_manager.get_zoom_level()
        self.view.zoom_in_button.set_sensitive(
            zoom_level is not None and zoom_level < 4)
        self.view.zoom_out_button.set_sensitive(
            zoom_level is not None and zoom_level > 0.25)

    def on_zoom_mode_changed(self, zoom_manager):
        self._sync_fit_width_button()

    def _sync_fit_width_button(self):
        '''fit_to_width 模式（本按钮点击后进入的模式）下按钮呈按下（checked）
        态；text-width / height 两个 fit 模式不亮，与弹窗菜单里的独立档位一致。'''
        if self.mode == 'snippet':
            return
        doc_preview = getattr(self.document, 'preview', None) if self.document != None else None
        if doc_preview is None:
            self.view.fit_width_button.set_active(False)
            return
        self.view.fit_width_button.set_active(doc_preview.zoom_manager.zoom_mode == 'fit_to_width')

    def _sync_zoom_action_state(self):
        '''同步两个有状态 action 的 state，使弹窗里「当前缩放档位」或「当前 fit
        模式」前自动显示对钩（GTK 标准做法），二者互斥：
        - fit 模式激活时，fit 项高亮、数值项不亮；
        - 手动缩放（数值档位）时，对应数值项高亮、fit 项不亮。

        片段模式下两个 action 都被禁用（弹窗与命令面板都够不着），保持原
        state 即可，切回 PDF 时由 set_preview_document 重同步。'''
        if self.mode == 'snippet':
            return
        zoom_action = self.workspace.actions.actions.get('preview-set-zoom-level')
        fit_action = self.workspace.actions.actions.get('preview-fit-mode')
        if self.document is None:
            return
        zoom_manager = getattr(self.document, 'preview', None)
        if zoom_manager is None:
            return
        zoom_manager = zoom_manager.zoom_manager
        zoom_level = zoom_manager.get_zoom_level()
        mode = zoom_manager.zoom_mode

        # 与弹窗菜单一致的离散缩放档位。
        levels = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0, 4.0]
        mode_map = {
            'fit_to_width': 'width',
            'fit_to_text_width': 'text-width',
            'fit_to_height': 'height',
        }

        if mode in mode_map:
            if fit_action is not None:
                fit_action.set_state(GLib.Variant('s', mode_map[mode]))
            # fit 模式下不亮任何数值项：把数值 state 设为不在档位中的哨兵值。
            if zoom_action is not None and zoom_level is not None:
                zoom_action.set_state(GLib.Variant('d', -1.0))
        else:
            if fit_action is not None:
                fit_action.set_state(GLib.Variant('s', 'none'))
            current = -1.0
            if zoom_level is not None:
                for level in levels:
                    if abs(zoom_level - level) < 1e-6:
                        current = level
                        break
            if zoom_action is not None:
                zoom_action.set_state(GLib.Variant('d', current))

    def on_zoom_clamped(self, zoom_manager, direction):
        self._show_zoom_toast(direction)

    def _show_zoom_toast(self, direction):
        if direction == 'in':
            message = _('Maximum zoom level reached')
        else:
            message = _('Minimum zoom level reached')
        # 滚轮/捏合到顶后继续操作会一直命中同一句：节流，别每帧弹一次。
        toast.show(message, timeout=2)

    def update_label_throttled(self):
        '''滚动时 position_changed 高频触发（每帧），页码指示器按节流刷新。

        原来是纯 debounce：每次滚动都重置 150ms 定时器，于是滚动期间一次
        都不刷新，页码指示器要等滚动完全停止才跳到最终页——用户滚动时看着
        它不动，观感上像失灵。

        改成节流：最短间隔 _label_update_interval_ms（100ms）内最多刷新一次，
        首次滚动事件立即刷新，之后滚动过程中每 100ms 跟一次；滚动停下后
        仍会补一次尾刷新，落到最终页码。刷新读的是当下的 scrolling_offset_y，
        所以每次刷新显示的都是真实位置，不会滞后。
        '''
        now_ms = GLib.get_monotonic_time() // 1000
        last_ms = self._label_update_last_ms
        elapsed = (self._label_update_interval_ms if last_ms is None
                   else now_ms - last_ms)
        if elapsed >= self._label_update_interval_ms:
            # 距上次刷新够久：直接刷新，不必等定时器。
            self._label_update_last_ms = now_ms
            self.update_label()
            return
        if self._label_update_timeout_id is None:
            # 间隔内：排一次尾刷新。已有待处理定时器时不重排——重排会把刷新
            # 一直推到滚动结束，等于退回原来的 debounce 行为。
            delay = max(1, self._label_update_interval_ms - elapsed)
            self._label_update_timeout_id = GLib.timeout_add(
                delay, self._do_update_label)

    def _do_update_label(self):
        self._label_update_timeout_id = None
        self._label_update_last_ms = GLib.get_monotonic_time() // 1000
        self.update_label()
        return False

    def update_label(self):
        # 兼容只提供普通 label mock 的单方法测试桩：完整视图会把可见性
        # 区分为“基础显示”和“窄宽临时收纳”。
        def set_paging_visible(visible):
            setter = getattr(self.view, 'set_item_visible', None)
            if callable(setter):
                setter(self.view.paging_of_label, visible)
            else:
                self.view.paging_of_label.set_visible(bool(visible))

        if self.mode == 'snippet':
            # 片段模式没有页码；编译状态与失败原因显示在片段视图自身的
            # 状态层（叠在图上，窄侧栏也看得见），工具栏不再占位。
            self.view.page_spin.set_visible(False)
            set_paging_visible(False)
            self.view.stale_label.set_text('')
            return
        if self.document == None:
            self.view.page_spin.set_visible(False)
            set_paging_visible(False)
            self.view.stale_label.set_text('')
        else:
            preview = getattr(self.document, 'preview', None)
            if preview is None:
                # 工具链未挂接：与「无文档」同样显示占位。
                self.view.page_spin.set_visible(False)
                set_paging_visible(False)
                self.view.stale_label.set_text('')
                return
            if getattr(preview, 'is_typst_preview', False):
                # Web 预览自带页码（页面内），面板不再重复显示。
                self.view.page_spin.set_visible(False)
                set_paging_visible(False)
                self.view.stale_label.set_text('')
                return
            if getattr(preview, 'diff_empty_shown', False):
                # Diff 空状态页没有 PDF 可翻页：页码胶囊整体收起（底层可能
                # 还留着正式 PDF 的旧页数，显示出来只会误导）。
                self.view.page_spin.set_visible(False)
                set_paging_visible(False)
                self.view.stale_label.set_text('')
                return
            # diff 视图里"构建失败—显示上一版 PDF"说的是正式 PDF，与眼前
            # 排出来的 diff 无关：不给这条提示（页码照常，那是 diff PDF 的）。
            if (self.mode != 'diff' and preview.pdf_is_stale
                    and not self._hide_stale_banner(self.document)):
                self.view.stale_label.set_text(_('Build failed — showing the previous PDF'))
            else:
                self.view.stale_label.set_text('')
            self.view.page_spin.set_visible(True)
            set_paging_visible(True)
            if preview.poppler_document != None:
                total = preview.poppler_document.get_n_pages()
                if preview.layout != None:
                    offset = preview.view.content.scrolling_offset_y
                    current = preview.layout.get_page_by_offset(offset)
                else:
                    current = 1
                self.view.page_spin.set_range(1, max(total, 1))
                self.view.page_spin.set_value(current)
                # paging_of_label 的文案变化会改变悬浮胶囊的宽度并触发一次
                # 窄宽适配（reflow）。页码指示器跟着滚动刷新，若每次都重设
                # 同样的文本，适配就成了纯浪费：文本没变就不动。
                paging_label = self.view.paging_of_label
                paging_text = _('of {total}').format(total=total)
                if paging_label.get_text() != paging_text:
                    paging_label.set_text(paging_text)
                    a11y.update_property(
                        self.view.page_spin,
                        Gtk.AccessibleProperty.DESCRIPTION, paging_text)
            else:
                paging_label = self.view.paging_of_label
                if paging_label.get_text() != _('No Preview'):
                    paging_label.set_text(_('No Preview'))

    @staticmethod
    def _hide_stale_banner(document):
        '''PhiTeX 常驻自动构建下不显示"构建失败，显示的是上一版 PDF"横幅。

        这种模式里自动编译被强制打开、每 150ms 一轮，用户敲到半个命令就是
        一次失败：横幅会在"失败/恢复"之间每秒闪合好几次，正好挡在页码区。
        错误本身已有行内波浪线、gutter 色条与按钮区失败计数三处表达，这条
        横幅在这种节奏下只剩噪音。手动构建（F5）与其它引擎照旧显示。
        '''
        build_system = getattr(document, 'build_system', None)
        if build_system is None:
            return False
        try:
            return (bool(getattr(build_system, 'is_auto_build', False))
                    and bool(build_system.is_phitex_live_build()))
        except Exception:
            return False

    def _sync_target_document(self):
        '''目标文档变了就走 set_preview_document 的完整重接线路径。

        update_buttons 被「文档切换」之外的路径频繁调用（构建状态、弹出
        状态、设置变化），这些调用也可能顺带把目标文档推进一格：只重算
        按钮可见性会漏接信号。目标按模式解析（见 _preview_target）。'''
        if self._preview_target() is not self.document:
            self.set_preview_document()

    def update_buttons(self):
        self._sync_target_document()
        doc_preview = getattr(self.document, 'preview', None) if self.document != None else None
        has_pdf = doc_preview is not None and doc_preview.poppler_document != None
        snippet_mode = self.mode == 'snippet'
        diff_mode = self.mode == 'diff'
        presenting = self._is_presentation_active()
        if not diff_mode:
            self.view.set_diff_view_switch_visible(False)

        self.view.toolbar.set_visible(True)
        # Typst 的 Web 预览自带翻页/缩放/主题，面板只保留「切到帮助」与
        # 弹出；PDF 专属控件（页码、缩放、放大镜、区域选择）全部隐藏，
        # 避免给出点了没反应的按钮。
        if doc_preview is not None and getattr(doc_preview, 'is_typst_preview', False):
            self.view.zoom_controls.set_visible(False)
            for widget in (self.view.magnifier_toggle, self.view.area_select_toggle,
                           self.view.zoom_out_button,
                           self.view.fit_width_button, self.view.zoom_level_button,
                           self.view.zoom_in_button, self.view.page_spin):
                widget.set_visible(False)
            self._set_tool_item_visible(self.view.paging_of_label, False)
            self.view.stale_label.set_text('')
            self._set_tool_item_visible(
                self.view.detach_button,
                not self.workspace.is_preview_popped_out() and not presenting)
            self._set_tool_item_visible(self.view.presentation_button, False)
            self.view.presentation_button.set_sensitive(False)
            self._sync_presentation_state(presenting)
            return
        # 片段模式下整篇 PDF 专属的操作（页码、放大镜、区域选择）一并隐藏，
        # 只留两档切换、悬浮组的 zoom±、detach 与切到 Help。
        # diff 模式同理收缩工具栏，把空间让给改动导航器：
        #   - magnifier：点击语义在 diff 视图已让给"审阅这一处"；
        #   - detach：为逐处审阅把整块预览弹到别的屏不是当下任务。
        hide_for_mode = snippet_mode or diff_mode
        self._set_tool_item_visible(
            self.view.magnifier_toggle, not hide_for_mode)
        self._sync_area_tool(doc_preview, has_pdf, hide_for_mode)
        self.view.zoom_out_button.set_visible(True)
        self.view.fit_width_button.set_visible(not snippet_mode)
        self.view.zoom_level_button.set_visible(not snippet_mode)
        self.view.zoom_in_button.set_visible(True)
        # 弹出状态下隐藏 detach 按钮（preview_panel 已在独立窗口内，收回走窗口 X）。
        self._set_tool_item_visible(
            self.view.detach_button,
            not self.workspace.is_preview_popped_out()
            and not diff_mode and not presenting)
        # 演示只对整篇 PDF 有意义（diff 也是整篇 PDF）；片段档不提供入口。
        # 与 Actions 的启用判据对齐：以 pdf_filename 存在为准，而不是
        # poppler_document 是否已加载（构建刚完成时两者可能差一拍）。
        presentable = (has_pdf or
                       getattr(doc_preview, 'pdf_filename', None) is not None)
        self._set_tool_item_visible(
            self.view.presentation_button, not snippet_mode or presenting)
        self.view.presentation_button.set_sensitive(presentable or presenting)
        self._sync_diff_navigator()

        if snippet_mode:
            # 有帧才谈得上缩放；上下限由视图钳制并弹 toast 提示。
            has_frame = self.view.snippet_view.has_frame()
            self.view.zoom_controls.set_visible(has_frame)
            self.view.zoom_in_button.set_sensitive(has_frame)
            self.view.zoom_out_button.set_sensitive(has_frame)
            self.view.page_spin.set_sensitive(False)
            self._sync_fit_width_button()
            self._sync_presentation_state(presenting)
            return

        self.view.magnifier_toggle.set_sensitive(has_pdf)
        self.view.zoom_out_button.set_sensitive(has_pdf)
        self.view.fit_width_button.set_sensitive(has_pdf)
        self.view.zoom_level_button.set_sensitive(has_pdf)
        self.view.zoom_in_button.set_sensitive(has_pdf)
        self.view.page_spin.set_sensitive(has_pdf)

        if has_pdf:
            zoom_level = doc_preview.zoom_manager.get_zoom_level()
            self.view.zoom_in_button.set_sensitive(zoom_level != None and zoom_level < 4)
            self.view.zoom_out_button.set_sensitive(zoom_level != None and zoom_level > 0.25)

        # Diff 空状态页没有可缩放的 PDF（底层文档可能仍有旧 PDF），
        # 与空白页一样收起悬浮组。
        zoomable = has_pdf and not (
            diff_mode and getattr(doc_preview, 'diff_empty_shown', False))
        self.view.zoom_controls.set_visible(zoomable)
        self._sync_fit_width_button()
        self._sync_presentation_state(presenting)

    def _is_presentation_active(self):
        '''主窗口演示或独立窗口系统全屏。

        两种形态共用同一个按钮，但状态来源不同：弹出后若仍读主窗口的
        preview_presentation，按钮就无法反映 PDF 窗口自身的全屏。
        getattr 兜底，兼容只实现部分接口的测试 fake。'''
        popped_checker = getattr(self.workspace, 'is_preview_popped_out', None)
        popped_out = bool(popped_checker()) if callable(popped_checker) else False
        state_method = ('is_preview_fullscreen' if popped_out
                        else 'is_preview_presentation')
        checker = getattr(self.workspace, state_method, None)
        return bool(checker()) if callable(checker) else False

    def _sync_presentation_state(self, presenting):
        '''同步全窗口演示按钮与工具栏收缩。

        按钮是 ToggleButton：程序化 set_active 会发 toggled，用
        _setzer_syncing 标让控制器跳过回写。'''
        presenting = bool(presenting)
        button = self.view.presentation_button
        button._setzer_syncing = True
        try:
            button.set_active(presenting)
            button.set_icon_name(
                'view-restore-symbolic' if presenting else 'view-fullscreen-symbolic')
        finally:
            button._setzer_syncing = False
        label = (_('Exit Fullscreen PDF Preview') if presenting
                 else _('Fullscreen PDF Preview'))
        shortcut_tooltips.set_tooltip(button, label, 'preview_presentation')
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        # 只有主窗口演示需要收起模式切换：那时 Help/侧栏被演示层遮住。
        # 独立窗口的系统全屏仍保留 PDF / 片段 / Diff 等可用模式。
        main_checker = getattr(self.workspace, 'is_preview_presentation', None)
        main_presenting = bool(main_checker()) if callable(main_checker) else False
        # 主窗口演示中只剩 PDF：切到片段/Diff 的档位没有意义。
        # detach 也不能与演示并存；独立窗口里它本就因 popped_out 隐藏。
        self.view.mode_switch.set_visible(not main_presenting)
        if main_presenting:
            self._set_tool_item_visible(self.view.detach_button, False)

    def update_zoom_level(self):
        doc_preview = getattr(self.document, 'preview', None) if self.document != None else None
        if doc_preview is None:
            return
        zoom_level = doc_preview.zoom_manager.get_zoom_level()

        if zoom_level != None:
            self.view.set_zoom_percentage('{0:.1f}%'.format(zoom_level * 100))

    def _on_page_spin_activate(self, spin_button):
        if self.mode == 'snippet':
            return
        # 兜底：直接 emit('activate') 或旧信号路径进来时也先提交输入文本。
        update = getattr(spin_button, 'update', None)
        if callable(update):
            update()
        page_number = int(spin_button.get_value())
        preview = getattr(self.document, 'preview', None) if self.document != None else None
        if preview is None:
            return
        if preview.layout == None or preview.poppler_document == None:
            return
        total = preview.poppler_document.get_n_pages()
        page_number = max(1, min(page_number, total))
        content = preview.view.content
        # per-page：用 get_page_top 取第 N 页顶部（已含 vertical_padding）。
        y = preview.layout.get_page_scroll_top(page_number - 1)
        if y is None:
            return
        preview.scroll_to_position(content.scrolling_offset_x, y)

    def _on_fit_width_clicked(self, button):
        if self.mode == 'snippet':
            return
        if self.document == None:
            return
        doc_preview = getattr(self.document, 'preview', None)
        if doc_preview is None:
            return
        doc_preview.zoom_manager.set_zoom_fit_to_width_auto_offset()
        # 已处于 fit_to_width 时模式未变、不发 zoom_mode_changed，而 ToggleButton
        # 的 clicked 默认处理已把 active 翻成 False，故此处无条件回写一次。
        self._sync_fit_width_button()

    def _attach_target_bar(self, preview_view):
        # Typst 的 Web 预览没有 PDF 目标栏（目标始终是当前文档）。
        revealer = getattr(preview_view, 'target_label_revealer', None)
        if revealer is None:
            return
        parent = revealer.get_parent()
        if parent is not None:
            parent.remove(revealer)
        # 卡片底边距归面板外框所有，跨文档切换时按当前提示条状态补一次。
        revealer.set_progress_handler(self.view.set_target_bar_progress)
        self.view.set_target_bar_progress(
            1.0 if revealer.get_reveal_child() else 0.0)
        self.view.target_bar_placeholder.append(revealer)

    def _detach_target_bar(self):
        self.view.set_target_bar_progress(0.0)
        placeholder = self.view.target_bar_placeholder
        child = placeholder.get_first_child()
        if child is not None:
            # 摘下的提示条仍可能因链接目标变化而动画，不能再驱动面板边距。
            child.set_progress_handler(None)
            placeholder.remove(child)
