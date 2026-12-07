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

'''PDF 预览弹出独立窗口。

把 workspace 的 preview_panel（工具栏 + 含所有文档 preview.view 的 stack +
target bar）整体 reparent 到本窗口的内容区。模型↔view 引用不变、EventController
绑在 view 上随其搬移，故 SyncTeX 双向跳转、缩放、页码、构建后刷新等全部继续
工作，与窗口位置无关——这是选择「整体 reparent」而非「重建 view」的根本原因。

行为：
- 关窗（X）= 收回到侧边栏（拦截 close-request → workspace.pop_in_preview），
  不销毁窗口对象本身。
- 切换文档时 stack 切可见页，独立窗口自动跟随活动文档（stack 内含所有文档的
  preview.view，切页即可）。
- 正向 sync（源→PDF）present 本窗口；反向 sync（PDF→源）present 主窗口，
  多显示器场景下让用户立刻看到跳转结果。
- 标题跟随活动文档的 PDF 文件名。
- Esc：有框选/选区/放大镜时先取消它们（与侧栏内一致），否则收回到侧边栏。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, Gdk, Gio, GLib

import os.path

from setzer.helpers import build_info


class PdfPreviewWindow(Adw.Window):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = workspace.main_window if hasattr(workspace, 'main_window') else None
        if self.main_window is None:
            from setzer.app.service_locator import ServiceLocator
            self.main_window = ServiceLocator.get_main_window()

        Adw.Window.__init__(self)
        build_info.apply_devel_style(self)
        # 设为 main_window 的 transient child：随主窗口一起销毁、共享任务栏条目、
        # 不在任务栏单独显示（视为辅助窗口）。
        if self.main_window is not None:
            self.set_transient_for(self.main_window)
        self.set_modal(False)
        self.set_title('PDF Preview')
        # 查看器窗口豁免 §6.5 档位：纸张竖版比例（520×720）。
        self.set_default_size(520, 720)

        # ToolbarView + HeaderBar：libadwaita 推荐的带标题栏窗口结构。
        # headerbar 仅放标题（关窗按钮由窗口装饰提供）；预览工具栏（缩放/页码等）
        # 随 preview_panel 一起 reparent 进 content 区，不需在 headerbar 重复。
        self.toolbar_view = Adw.ToolbarView()
        self.headerbar = Adw.HeaderBar()
        self.document_title = Adw.WindowTitle(title='PDF Preview')
        self.headerbar.set_title_widget(self.document_title)
        self.toolbar_view.add_top_bar(self.headerbar)

        # 内容区：pop_out 时把 preview_panel 放进这里。
        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toolbar_view.set_content(self.content_box)
        self.set_content(self.toolbar_view)

        # 当前 reparent 进来的 preview_panel（同时只在一处）。
        self._panel = None
        # 当前连接了 sync 信号的活动文档 preview（用于切文档时重连）。
        self._preview = None
        # 避免重复添加 timeout 回调：当用户快速切换时。
        self._zoom_update_timeout_id = None

        # 关窗 = 收回，而非销毁。返回 True 阻止 destroy。
        self.connect('close-request', self._on_close_request)
        # 每次 map（present）后重新布局/缩放：首帧 alloc 有效后再算一遍，
        # 不依赖固定 50ms 延时（慢机器/分数缩放下可能来不及）。
        self.connect('map', self._on_map)

        # Esc：阅读器习惯是「先取消临时状态，再收起窗口」。预览视图自带的
        # CAPTURE 控制器只覆盖焦点在视图里的情况，其余焦点位置由本控制器在
        # 冒泡阶段接手（见 _on_key_pressed）。
        self.escape_controller = Gtk.EventControllerKey()
        self.escape_controller.connect('key-pressed', self._on_key_pressed)
        self.add_controller(self.escape_controller)

        # 跟踪活动文档切换：重连 sync 信号 + 更新标题。
        # 仅在弹出状态下生效（_on_active_doc_changed 内判断）。
        self.workspace.connect('new_active_document', self._on_active_doc_changed)
        self.workspace.connect('root_state_change', self._on_root_state_changed)

        # 把预览相关的 win. action 加到本窗口：preview_panel 的 zoom_level_button
        # 弹出的是 Gtk.PopoverMenu，菜单项用 win.preview-fit-mode /
        # win.preview-set-zoom-level。GTK4 的 win. 前缀在最近的 Gtk.Window 上查找
        # action——panel reparent 到本窗口后，主窗口的 action 在这里查不到，
        # 菜单项会变灰不可用。
        #
        # Adw.Window 不实现 GActionMap（无 add_action），故用 insert_action_group
        # 插入一个 Gio.SimpleActionGroup 作为 'win' 组。组内放同一批 action 对象
        # （与主窗口共享状态/回调）——从任一窗口激活都会触发同一回调，stateful
        # action 的对钩状态也同步。
        actions_obj = getattr(self.workspace, 'actions', None)
        if actions_obj is not None:
            action_group = Gio.SimpleActionGroup()
            added = False
            for name in ('preview-fit-mode', 'preview-set-zoom-level'):
                action = actions_obj.actions.get(name)
                if action is not None:
                    action_group.add_action(action)
                    added = True
            if added:
                self.insert_action_group('win', action_group)

    def set_panel(self, panel):
        '''把 preview_panel reparent 进本窗口内容区，并连接 sync 信号。'''
        self._panel = panel
        if panel.get_parent() is not None:
            panel.unparent()
        panel.set_visible(True)
        panel.set_hexpand(True)
        panel.set_vexpand(True)
        self.content_box.append(panel)
        self._connect_active_preview()
        # 延迟调用 update_dynamic_zoom_levels，让 GTK 先完成尺寸分配。
        # 否则 fit_to_text_width 等模式的缩放不会根据新窗口尺寸重新计算，
        # 用户需要滚动一下才能触发 size_changed → update_dynamic_zoom_levels。
        self._schedule_zoom_update()

    def _schedule_zoom_update(self, delay=50):
        '''延迟更新缩放，避免重复添加 timeout 回调。'''
        if self._zoom_update_timeout_id is not None:
            GLib.source_remove(self._zoom_update_timeout_id)
        self._zoom_update_timeout_id = GLib.timeout_add(delay, self._update_zoom_after_reparent)

    def _update_zoom_after_reparent(self):
        '''reparent 完成后更新动态缩放级别，确保 fit 模式正确。

        使用自适应重试：检查 view 的 allocated width 是否有效（>= 300），
        如果无效则重新调度自己（最多重试 5 次），确保 GTK 完成布局后再更新。
        
        对于 fit_to_text_width 模式，会在 update_dynamic_zoom_levels 后
        强制重新应用一次，确保水平居中正确。'''
        self._zoom_update_timeout_id = None
        doc = self.workspace.get_preview_target_document()
        doc_preview = getattr(doc, 'preview', None) if doc is not None else None
        if doc_preview is None or not hasattr(doc_preview, 'zoom_manager'):
            return False

        view = doc_preview.view
        zoom_manager = doc_preview.zoom_manager
        
        # 检查 allocated width 是否有效
        if view.get_allocated_width() < 300:
            # 如果无效，重新调度（最多重试 5 次，每次增加延迟）
            retry_count = getattr(self, '_zoom_retry_count', 0)
            if retry_count < 5:
                self._zoom_retry_count = retry_count + 1
                delay = 50 * (retry_count + 2)  # 增加延迟：100, 150, 200, 250, 300
                self._schedule_zoom_update(delay)
                return False
            else:
                # 达到最大重试次数，强制更新
                self._zoom_retry_count = 0

        # 重置重试计数
        self._zoom_retry_count = 0
        # layout 为 None 时 update_dynamic_zoom_levels 直接返回，DrawingArea
        # 的 draw 也会早退 → 独立窗口只剩一张空白卡片。主动补建一次布局。
        if doc_preview.layout is None:
            doc_preview.setup_layout_and_zoom_levels()
        zoom_manager.update_dynamic_zoom_levels()
        # 新尺寸下的画布/页面纹理必须重绘，否则可能停在旧帧或空白帧。
        view.queue_resize()
        view.content.queue_draw()

        # 专门为 fit_to_text_width 模式做额外处理：
        # 延迟后强制重新应用一次，确保缩放比例和水平居中都正确
        if zoom_manager.zoom_mode == 'fit_to_text_width':
            self._fit_text_retry_count = 0
            GLib.timeout_add(100, lambda: self._reapply_fit_to_text_width(zoom_manager))
        
        return False

    def _reapply_fit_to_text_width(self, zoom_manager):
        '''强制重新应用 fit_to_text_width，确保水平居中正确。

        使用自适应重试：检查 viewport width 是否有效，
        如果无效则重新调度自己（最多重试 3 次）。'''
        view = zoom_manager.view
        viewport_width = view.content.adjustment_x.get_page_size()
        
        # 检查 viewport width 是否有效
        if viewport_width <= 0:
            # 如果无效，重新调度（最多重试 3 次）
            retry_count = getattr(self, '_fit_text_retry_count', 0)
            if retry_count < 3:
                self._fit_text_retry_count = retry_count + 1
                delay = 100 * (retry_count + 2)  # 增加延迟：200, 300, 400
                GLib.timeout_add(delay, lambda: self._reapply_fit_to_text_width(zoom_manager))
                return False
            else:
                # 达到最大重试次数，仍然尝试应用
                pass
        
        # 如果还是 fit_to_text_width 模式，强制重新应用
        if zoom_manager.zoom_mode == 'fit_to_text_width':
            zoom_manager.set_zoom_fit_to_text_width()
        self._fit_text_retry_count = 0
        return False

    def take_panel(self):
        '''把 preview_panel 从本窗口取回（交还侧边栏），断开 sync 信号。'''
        self._disconnect_active_preview()
        panel = self._panel
        if panel is not None:
            if panel.get_parent() is not None:
                panel.unparent()
            self._panel = None
        return panel

    def schedule_zoom_update(self):
        '''公开方法：安排缩放更新（用于 pop_in_preview 等场景）。'''
        self._schedule_zoom_update()

    def force_relayout(self):
        # Reparent across surfaces: force a fresh layout and redraw so the
        # panel never stays on a background-only blank frame.
        if self._panel is None:
            return
        self._panel.queue_resize()
        self._panel.queue_draw()

    def _on_map(self, window):
        self.force_relayout()
        self._schedule_zoom_update()
        return False

    def _on_close_request(self, window):
        # 关窗 → 收回到侧边栏。pop_in_preview 会把 panel 取回并隐藏本窗口。
        # 不销毁窗口对象，便于下次弹出保留几何状态（位置/大小）。
        self.workspace.pop_in_preview()
        return True

    def _on_key_pressed(self, controller, keyval, keycode, state):
        '''Esc：弹窗 > 预览临时状态 > 收回侧边栏。

        预览视图自己的 Esc 处理（取消框选、清选区、关放大镜）挂在该视图的
        CAPTURE 阶段，只有焦点在视图里时才收到事件。焦点在工具栏或窗口上时
        这里手动转交一次，避免「取消框选」被跳级成「收起窗口」。
        '''
        if keyval != Gdk.KEY_Escape:
            return False
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        dialog = self.get_visible_dialog()
        if dialog is not None:
            dialog.close()
            return True
        doc = self.workspace.get_preview_target_document()
        preview = getattr(doc, 'preview', None) if doc is not None else None
        preview_controller = getattr(preview, 'controller', None)
        if preview_controller is not None and preview_controller.on_key_pressed(
                controller, keyval, keycode, state):
            return True
        # 走 close-request → workspace.pop_in_preview()，窗口对象不销毁。
        self.close()
        return True

    def _connect_active_preview(self):
        '''连接当前预览目标文档 preview 的 sync 信号，并更新标题。'''
        doc = self.workspace.get_preview_target_document()
        doc_preview = getattr(doc, 'preview', None) if doc is not None else None
        if doc_preview is not None:
            self._preview = doc_preview
            self._preview.connect('synctex_forward', self._on_synctex_forward)
            self._preview.connect('synctex_backward', self._on_synctex_backward)
            self._update_title(doc)
        else:
            self._preview = None
            self.document_title.set_title('PDF Preview')
            self.set_title('PDF Preview')

    def _disconnect_active_preview(self):
        if self._preview is not None:
            try:
                self._preview.disconnect('synctex_forward', self._on_synctex_forward)
                self._preview.disconnect('synctex_backward', self._on_synctex_backward)
            except (TypeError, KeyError):
                pass
            self._preview = None

    def _on_active_doc_changed(self, workspace, document):
        # 仅弹出状态下重连；未弹出时本窗口应不可见，无需操作。
        if self.workspace.is_preview_popped_out():
            self._disconnect_active_preview()
            self._connect_active_preview()

    def _on_root_state_changed(self, workspace, state):
        if self.workspace.is_preview_popped_out():
            self._disconnect_active_preview()
            self._connect_active_preview()

    def _on_synctex_forward(self, preview):
        # 源→PDF：抬起独立窗口让用户看到跳转结果。
        self.present()

    def _on_synctex_backward(self, preview):
        # PDF→源：抬起主窗口让用户看到源码跳转。
        if self.main_window is not None:
            self.main_window.present()

    def _update_title(self, doc):
        '''标题跟随活动文档的 PDF 文件名；无 PDF 时用显示名。
        HeaderBar 内嵌标题与窗口标题（任务栏/WM 显示）同步更新。'''
        pdf = getattr(doc.preview, 'pdf_filename', None)
        if pdf:
            title = os.path.basename(pdf)
        else:
            name = doc.get_displayname()
            title = name if name else 'PDF Preview'
        self.document_title.set_title(title)
        self.set_title(title)
