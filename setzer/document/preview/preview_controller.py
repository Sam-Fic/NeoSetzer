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
gi.require_version('Adw', '1')
from gi.repository import Gdk, Gtk, Adw, GLib

import webbrowser
import threading
import queue
import time
import sys
import os
import uuid

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import animation_prefs, toast
from setzer.helpers.sync_debug import sync_debug
from setzer.helpers.split_widths import (
    PREVIEW_MIN_FRACTION,
    PREVIEW_MAX_FRACTION,
    SIDEBAR_MAX_FRACTION,
    SIDEBAR_MIN_FRACTION,
)
from setzer.app.color_manager import ColorManager
from setzer.dialogs.go_to_page.go_to_page import GoToPageDialog
from setzer.document.preview.single_page_scrolling import SinglePageScrolling
from setzer.document.preview.magnifier_geometry import (
    compute_magnifier_params,
    compute_magnifier_placement,
)

# 放大镜坐标诊断开关（排查「内容与按下点恒定偏移」）：SETZER_MAGNIFIER_DEBUG=1
# 时，主视图会画出裁剪中心反算回画布坐标的高亮圆点，并打印各段坐标值。
_MAGNIFIER_DEBUG = os.environ.get('SETZER_MAGNIFIER_DEBUG') == '1'

# 裁剪图文件名的进程内令牌：pid 会被复用，光靠 pid 命名的话新进程可能读到
# 上一次会话留在 /tmp 的同名旧 PNG。文件名里再加一段随机令牌即可避免，
# 同时保持"每个 change 一张图"的固定命名（调用方不删图，固定名才不会
# 无限堆积临时文件）。
_CROP_TOKEN = uuid.uuid4().hex[:8]


class PreviewController(object):

    def __init__(self, preview, view):
        self.preview = preview
        self.view = view

        self.zoom_buffer = 1
        self.cursor_default = Gdk.Cursor.new_from_name('default')
        self.cursor_pointer = Gdk.Cursor.new_from_name('pointer')
        # Standard GTK cursor; fall back gracefully on themes that do not
        # provide it.  Links retain the pointer cursor and page gaps/default
        # canvas retain the normal cursor.
        self.cursor_magnifier = Gdk.Cursor.new_from_name('zoom-in') or self.cursor_default
        # 普通光标模式（放大镜关闭）下悬停页面用 text 光标提示可拖动选择。
        self.cursor_text = Gdk.Cursor.new_from_name('text') or self.cursor_default
        self.cursor_area = Gdk.Cursor.new_from_name('crosshair') or self.cursor_default
        # 区域框选的边缘自动滚动：single-shot 风格的持续 timer，仅在拖动
        # 期间存在；松开、Esc、PDF/layout 变化和 shutdown 都必须注销。
        self._area_auto_scroll_id = None
        self._area_last_viewport_pos = None
        # 区域框选按帧合并：一帧内多个 motion 只保留最后一个画布坐标，
        # 避免高刷新率鼠标在同一帧反复做整页字形命中和重绘安排。
        self._area_update_tick_id = None
        self._area_pending_pos = None
        self._area_auto_scroll_interval_ms = 50
        self._area_auto_scroll_edge_px = 28.0
        # 缓存上次的 cursor / link_target：update_cursor 由
        # 滚动 + 鼠标移动每帧触发，原每次都无条件 set_cursor / set_link_target_string。
        # 鼠标在无链接区域移动时三者恒定，却每帧触发 GtkWidget cursor 属性设置 +
        # Gtk.Label set_text（Pango 重排）+ valign 变化（Overlay 重排）。仅在值
        # 变化时设置，将 60 次/秒降为实际跨越链接边界时（典型 0-2 次/秒）。
        self._current_cursor = None
        self._current_link_target = None
        # URI 链接的悬停 tooltip（仅在指向 uri 链接时设置，离开即清空）。
        # 仅变化时设置，避免每帧重置 GTK 内部 tooltip 状态。
        self._current_tooltip = None

        self.view.content.connect('size_changed', self.on_size_change)
        self.view.content.connect('scrolling_offset_changed', self.on_scrolling_offset_change)
        self.view.content.connect('hover_state_changed', self.on_hover_state_change)
        self.view.content.connect('primary_button_press', self.on_primary_button_press)
        self.view.content.connect('primary_button_double_press', self.on_primary_button_double_press)
        self.view.content.connect('primary_button_release', self.on_primary_button_release)
        self.view.content.connect('primary_button_cancel', self.on_primary_button_cancel)
        self.view.content.connect('zoom_request', self.on_zoom_request)
        self.view.content.connect('pinch_zoom', self.on_pinch_zoom)
        self.preview.page_renderer.connect('magnifier_result_ready', self.on_magnifier_result_ready)
        # A held pointer can outlive a rebuild triggered by a new PDF, a
        # rotation/zoom layout rebuild, or recolouring.  Cancel immediately
        # instead of waiting for the next motion event to notice stale state.
        self.preview.connect('pdf_changed', self.on_magnifier_context_changed)
        self.preview.connect('layout_changed', self.on_magnifier_context_changed)
        self.preview.connect('recolor_pdf_changed', self.on_magnifier_context_changed)

        self._pinch_baseline_zoom = None

        self.single_page_scrolling = SinglePageScrolling(preview, view.content)
        self.view.content.scroll_policy = self.single_page_scrolling

        # ---- 放大镜（按住左键放大）状态 ----
        # 触发条件：无修饰键左键按下且光标下无链接（链接优先，不破坏既有
        # 跳转工作流）。跟手靠 hover_state_changed + scrolling_offset_changed
        # （按住期间滚轮滚动也要跟着动）。节流：最短更新间隔 + 最小位移。
        # 内容产出走页级缓存裁剪（renderer.get_magnifier_surface，每帧同步
        # 完成无竞态），仅页级缓存构建是异步任务。缩放（Ctrl+滚轮 / 捏合）
        # 与 layout 重建即取消。
        self._magnifier_active = False
        self._magnifier_layout_ref = None
        self._magnifier_last_update_time = 0.0
        self._magnifier_last_update_pos = None
        # 文字选区按帧合并：一帧内到达多个 motion 时只保留最后一个画布点，
        # 避免高刷新率鼠标在同一帧重复做 Poppler Region / 字形精修。
        self._selection_tick_id = None
        self._selection_pending_pos = None
        self._selection_pending_selection = None
        # 诊断（SETZER_MAGNIFIER_DEBUG=1）：最近一次裁剪的中心反算回画布
        # 坐标，presenter.draw 据此在主视图上画高亮圆点。
        self._magnifier_debug_pos = None
        self._MAGNIFIER_DIAMETER = self.view.magnifier.diameter
        self._MAGNIFIER_MIN_INTERVAL_S = 1.0 / 60.0
        self._MAGNIFIER_MIN_MOVE_PX = 3.0
        # 跟手更新按帧合并：motion / 滚动事件在一次刷新周期内可能到达多次
        # （1000Hz 鼠标、动能滚动），逐事件做「页面映射 + 裁剪 +
        # Gtk.Fixed.move」既浪费又触发多余的重新分配。挂一个 FrameClock
        # tick，帧回调里做一次完整更新（见 _schedule_magnifier_update）。
        self._magnifier_tick_id = None
        # 视口尺寸变化的延迟处理（合并动画期间的多次 size_changed）。
        self._size_change_idle_id = None
        # 侧栏宽度动画期间冻结预览重排/重绘：动画开始时一次性按最终视口宽
        # 重建布局，并用固定画布宽撑住 DrawingArea，动画帧里只做廉价平移，
        # 不再每帧整幅重绘大画布。状态见 _handle_sidebar_animation_size_change。
        self._sidebar_animation_frozen = False
        self._sidebar_animation_target_width = None
        self._sidebar_animation_canvas_width = None
        self._sidebar_animation_layout_id = None
        self._sidebar_animation_sync_id = None
        self._sidebar_animation_anchor = None
        self._sidebar_animation_last_width = None
        self._sidebar_animation_stable_polls = 0
        # 新的预览快照冻结：动画期间只缩放预览快照纹理，结束后再重建一次布局。
        self._sidebar_snapshot_start_id = None
        self._sidebar_animation_legacy_fallback = False
        # 手动拖动分割线期间也沿用预览快照，拖动中不再逐帧重建 PDF 布局。
        self._preview_drag_snapshot_active = False

        # 键盘导航：PgUp/PgDn 翻页、Home/End 首末页、方向键微调；跳页读
        # 可配置键 pdf_goto_page（见 _matches_goto_page_shortcut）。
        self._goto_page_accel = None
        self._goto_page_trigger = (0, 0)
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect('key-pressed', self.on_key_pressed)
        self.view.add_controller(key_controller)
        # 预览侧栏关闭时 AdwOverlaySplitView 仍会保留其宽度并响应左栏开合
        # 改变这个隐藏面板的宽度；此时做 layout/zoom 重算是纯浪费。重新
        # 映射时补一次尺寸同步，保证恢复显示时几何是最新的。
        self.view.connect('map', self._on_view_mapped)

    def _on_view_mapped(self, *_args):
        view = getattr(self, 'view', None)
        if not animation_prefs.is_sidebar_animating():
            cancel = getattr(view, 'cancel_sidebar_animation_snapshot', None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    pass
        self.on_size_change()

    def on_size_change(self, *arguments):
        # 视口尺寸变化是在布局/分配过程中由 adjustment 的 page-size 变化触发的。
        # 若在此期间同步重建布局、改画布尺寸并设置滚动值，ScrolledWindow 要到
        # 之后的分配才把绘图区挪到新位置：画面会先按旧位移绘制，等分配真正发生
        # 后再整体跳一下（减弱动画时侧栏瞬间切换，这一跳最明显）。推迟到空闲
        # 阶段处理，让几何与滚动值在下一帧分配前就绪；连续多次变化只处理一次。
        view = getattr(self, 'view', None)
        get_mapped = getattr(view, 'get_mapped', None)
        if callable(get_mapped) and not get_mapped():
            return
        if getattr(self, '_preview_drag_snapshot_active', False):
            return
        if animation_prefs.is_sidebar_animating():
            if getattr(self, '_sidebar_animation_legacy_fallback', False):
                self._handle_sidebar_animation_size_change()
            else:
                self._schedule_preview_sidebar_snapshot()
            return
        if getattr(self, '_sidebar_animation_legacy_fallback', False):
            self._sidebar_animation_legacy_fallback = False
        if getattr(self, '_sidebar_animation_frozen', False):
            self._finish_sidebar_animation_freeze()
        if self._size_change_idle_id is not None:
            return
        self._size_change_idle_id = GLib.idle_add(
            self._handle_size_change, priority=GLib.PRIORITY_HIGH_IDLE)

    def _schedule_preview_sidebar_snapshot(self):
        '''动画期间首次收到尺寸变化时，推迟到空闲阶段抓取预览快照。'''
        view = getattr(self, 'view', None)
        is_active = getattr(view, 'is_sidebar_animation_snapshot_active', None)
        if callable(is_active) and is_active():
            return
        starter = getattr(view, 'start_sidebar_animation_snapshot', None)
        if not callable(starter):
            self._sidebar_animation_legacy_fallback = True
            self._handle_sidebar_animation_size_change()
            return
        if getattr(self, '_sidebar_snapshot_start_id', None) is not None:
            return
        self._sidebar_snapshot_start_id = GLib.idle_add(
            self._start_preview_sidebar_snapshot,
            priority=GLib.PRIORITY_HIGH_IDLE)

    def _start_preview_sidebar_snapshot(self):
        self._sidebar_snapshot_start_id = None
        view = getattr(self, 'view', None)
        if not animation_prefs.is_sidebar_animating():
            return GLib.SOURCE_REMOVE
        get_mapped = getattr(view, 'get_mapped', None)
        if callable(get_mapped) and not get_mapped():
            return GLib.SOURCE_REMOVE
        zoom_manager = getattr(
            getattr(self, 'preview', None), 'zoom_manager', None)
        zoom_mode = getattr(zoom_manager, 'zoom_mode', 'fit_to_width')
        stretch = zoom_mode in ('fit_to_width', 'fit_to_text_width')
        starter = getattr(view, 'start_sidebar_animation_snapshot', None)
        started = False
        if callable(starter):
            try:
                started = bool(starter(stretch))
            except Exception:
                started = False
        if not started:
            self._sidebar_animation_legacy_fallback = True
            self._handle_sidebar_animation_size_change()
        return GLib.SOURCE_REMOVE

    def start_drag_preview_snapshot(self, kind='preview'):
        '''手动拖动分隔线开始时冻结预览为纹理，避免逐帧重排 PDF。'''
        view = getattr(self, 'view', None)
        if view is None:
            return False
        get_mapped = getattr(view, 'get_mapped', None)
        if callable(get_mapped) and not get_mapped():
            return False
        is_active = getattr(view, 'is_sidebar_animation_snapshot_active', None)
        if callable(is_active) and is_active():
            return False
        starter = getattr(view, 'start_sidebar_animation_snapshot', None)
        if not callable(starter):
            return False
        zoom_manager = getattr(
            getattr(self, 'preview', None), 'zoom_manager', None)
        zoom_mode = getattr(zoom_manager, 'zoom_mode', 'fit_to_width')
        stretch = zoom_mode in ('fit_to_width', 'fit_to_text_width')
        capture_height = None
        pixel_scale = 1.0
        if stretch:
            try:
                viewport_h = float(view.overlay.get_height() or 0)
                ratio_min = 1.0
                ratio_max = 1.0
                root = view.get_root()
                if kind == 'preview' and root is not None:
                    split = getattr(root, 'preview_split', None)
                    if split is not None:
                        cur = float(split.get_sidebar_width_fraction() or 0)
                        if cur > 0.01:
                            ratio_min = min(
                                1.0, PREVIEW_MIN_FRACTION / cur)
                            ratio_max = max(
                                1.0, PREVIEW_MAX_FRACTION / cur)
                elif kind == 'sidebar' and root is not None:
                    split = getattr(root, 'sidebar_split', None)
                    if (split is not None
                            and split.get_show_sidebar()
                            and not split.get_collapsed()):
                        cur = float(split.get_sidebar_width_fraction() or 0)
                        ratio_min = min(
                            1.0,
                            max(0.2, (1.0 - SIDEBAR_MAX_FRACTION)
                                / max(1.0 - cur, 0.1)))
                        ratio_max = max(
                            1.0,
                            (1.0 - SIDEBAR_MIN_FRACTION)
                            / max(1.0 - cur, 0.1))
                ratio_min = max(0.2, ratio_min)
                if viewport_h > 1:
                    capture_height = min(
                        viewport_h * 2.5, viewport_h / ratio_min * 1.1)
                # 快照纹理按拖动最大可能宽度超采样，避免从小拖到大时
                # 低分辨率纹理被放大得发虚；受单张纹理像素预算约束。
                viewport_w = float(view.overlay.get_width() or 0)
                device_scale = max(
                    1.0, float(view.get_scale_factor() or 1))
                desired = min(2.0, ratio_max * device_scale)
                base_h = capture_height or viewport_h
                base_pixels = max(1.0, viewport_w * max(1.0, base_h))
                # 单张快照纹理上限约 4M 像素（16MB），兼顾放大清晰度与
                # 拖动开始时的抓取耗时，避免窄预览拉到全宽明显发虚。
                budget_scale = (4_000_000.0 / base_pixels) ** 0.5
                pixel_scale = max(1.0, min(desired, budget_scale))
            except Exception:
                capture_height = None
                pixel_scale = 1.0
        try:
            started = bool(starter(
                stretch, capture_height, hold=True,
                pixel_scale=pixel_scale))
        except Exception:
            started = False
        if started:
            self._preview_drag_snapshot_active = True
        return started

    def end_drag_preview_snapshot(self):
        if not getattr(self, '_preview_drag_snapshot_active', False):
            return
        self._preview_drag_snapshot_active = False
        view = getattr(self, 'view', None)
        release = getattr(view, 'release_sidebar_animation_snapshot', None)
        if callable(release):
            try:
                release()
            except Exception:
                pass

    def prepare_sidebar_animation_snapshot(self, show_sidebar):
        '''动画开始前抓预览快照；按估算的最终宽度多抓视口下方内容。'''
        view = getattr(self, 'view', None)
        if view is None:
            return False
        is_active = getattr(view, 'is_sidebar_animation_snapshot_active', None)
        if callable(is_active) and is_active():
            return True
        starter = getattr(view, 'start_sidebar_animation_snapshot', None)
        if not callable(starter):
            return False
        zoom_manager = getattr(
            getattr(self, 'preview', None), 'zoom_manager', None)
        zoom_mode = getattr(zoom_manager, 'zoom_mode', 'fit_to_width')
        stretch = zoom_mode in ('fit_to_width', 'fit_to_text_width')
        capture_height = None
        try:
            target = self._estimate_sidebar_animation_target_width(
                force_left_show=show_sidebar)
            content = getattr(view, 'content', None)
            current = float(getattr(content, 'width', 0) or 0)
            if current <= 1:
                current = float(view.get_width() or 0)
            if stretch and target and current > 1 and target < current - 1:
                ratio = max(0.2, float(target) / current)
                viewport_h = float(view.overlay.get_height() or 0)
                if viewport_h > 1:
                    # 1.1 倍余量覆盖目标估算的少量偏差
                    capture_height = min(viewport_h * 2.5,
                                         viewport_h / ratio * 1.1)
        except Exception:
            capture_height = None
        try:
            return bool(starter(stretch, capture_height))
        except Exception:
            return False

    def _estimate_sidebar_animation_target_width(self, force_left_show=None):
        '''估算左栏开合动画结束后预览视口的最终宽度。

        左栏开合会改变 preview_split 的可用宽度，预览（右栏）占
        preview_split 的一个分数。动画开始后 Adw 立即暴露目标 show-sidebar
        状态，因此可由布局分数与侧栏最小宽度直接算出最终值，用来在动画
        第一帧就按最终视口宽重建一次布局。拿不到主窗口/处于折叠抽屉态时
        返回 None，由调用方退回"冻结当前宽度"。'''
        try:
            view = self.view
            get_root = getattr(view, 'get_root', None)
            root = get_root() if callable(get_root) else None
            if root is None:
                return None
            left_split = getattr(root, 'sidebar_split', None)
            preview_split = getattr(root, 'preview_split', None)
            preview_panel = getattr(root, 'preview_panel', None)
            if (left_split is None or preview_split is None
                    or preview_panel is None):
                return None
            if left_split.get_collapsed() or preview_split.get_collapsed():
                return None
            total = float(left_split.get_width() or 0)
            if total <= 1:
                return None
            left_width = 0.0
            left_shown = (left_split.get_show_sidebar()
                          if force_left_show is None else bool(force_left_show))
            if left_shown:
                frac = float(left_split.get_sidebar_width_fraction() or 0)
                min_width = float(left_split.get_min_sidebar_width() or 0)
                max_width = float(left_split.get_max_sidebar_width() or total)
                left_width = max(min_width, min(frac * total, max_width))
                sidebar = left_split.get_sidebar()
                measure = getattr(sidebar, 'measure', None)
                if callable(measure):
                    try:
                        left_width = max(
                            left_width,
                            float(measure(Gtk.Orientation.HORIZONTAL, -1).minimum))
                    except Exception:
                        pass
                left_width = min(left_width, total)
            available = total - left_width
            if available <= 1:
                return None
            frac = float(preview_split.get_sidebar_width_fraction() or 0)
            min_width = float(preview_split.get_min_sidebar_width() or 0)
            max_width = float(preview_split.get_max_sidebar_width() or available)
            panel_width = max(min_width, min(frac * available, max_width))
            sidebar = preview_split.get_sidebar()
            measure = getattr(sidebar, 'measure', None)
            if callable(measure):
                try:
                    panel_width = max(
                        panel_width,
                        float(measure(Gtk.Orientation.HORIZONTAL, -1).minimum))
                except Exception:
                    pass
            panel_width = min(panel_width, available)
            overhead = max(
                0.0,
                float(preview_panel.get_width() or 0) - float(view.get_width() or 0))
            target = panel_width - overhead
            return int(round(target)) if target > 1 else None
        except Exception:
            return None

    def _handle_sidebar_animation_size_change(self):
        target = self._estimate_sidebar_animation_target_width()
        view = getattr(self, 'view', None)
        content = getattr(view, 'content', None)
        current_viewport = float(getattr(content, 'width', 0) or 0)
        if target is None or target <= 1:
            target = max(int(round(current_viewport)), 1)
        if (self._sidebar_animation_frozen
                and self._sidebar_animation_target_width is not None
                and abs(target - self._sidebar_animation_target_width) <= 2):
            self._center_canvas_during_animation()
            return
        # 画布宽度直接取最终目标视口宽，而不是保留旧宽：
        # * 打开左栏（预览变窄）时，画布比当前视口窄，由 PreviewView 把
        #   画布居中并填同色背景，整个动画过程无需横向滚动、无需再重绘；
        # * 关闭左栏（预览变宽）时，画布比当前视口宽，用居中的横向滚动
        #   展示画布中段，视口扩大后自然露出整页。
        # 两种情况动画结束后画布尺寸都已与最终视口一致，收尾不需重绘。
        canvas_width = float(target)
        changing_target = self._sidebar_animation_frozen
        self._sidebar_animation_frozen = True
        self._sidebar_animation_target_width = target
        self._sidebar_animation_canvas_width = int(round(canvas_width))
        self._sidebar_animation_last_width = None
        self._sidebar_animation_stable_polls = 0
        setter = getattr(view, 'set_sidebar_animation_geometry_override', None)
        if callable(setter):
            setter(target, self._sidebar_animation_canvas_width)
        else:
            try:
                view._animation_layout_viewport_width = target
                view._animation_canvas_width = self._sidebar_animation_canvas_width
            except Exception:
                pass
        if changing_target:
            self._sidebar_animation_anchor = None
        if self._sidebar_animation_layout_id is None:
            self._sidebar_animation_layout_id = GLib.idle_add(
                self._apply_sidebar_animation_layout,
                priority=GLib.PRIORITY_HIGH_IDLE)
        if self._sidebar_animation_sync_id is None:
            self._sidebar_animation_sync_id = GLib.timeout_add(
                30, self._poll_sidebar_animation_settle)
        self._center_canvas_during_animation()

    def _apply_sidebar_animation_layout(self):
        self._sidebar_animation_layout_id = None
        if not self._sidebar_animation_frozen:
            return GLib.SOURCE_REMOVE
        view = getattr(self, 'view', None)
        get_mapped = getattr(view, 'get_mapped', None)
        if callable(get_mapped) and not get_mapped():
            return GLib.SOURCE_REMOVE
        anchor = self._capture_viewport_anchor()
        self._sidebar_animation_anchor = anchor
        previous_layout = self.preview.layout
        self.preview.zoom_manager.update_dynamic_zoom_levels()
        layout_changed = (previous_layout is not None
                          and self.preview.layout is not previous_layout)
        if (not layout_changed and previous_layout is not None
                and self.preview.layout is previous_layout
                and getattr(previous_layout, 'viewport_width', None)
                != self.view.get_viewport_width()):
            self.preview.zoom_manager.rebuild_layout()
            layout_changed = self.preview.layout is not previous_layout
        if not layout_changed:
            presenter = getattr(self.preview, 'presenter', None)
            on_layout = getattr(presenter, 'on_layout_changed', None)
            if callable(on_layout):
                on_layout(self.preview)
        self._restore_viewport_anchor(anchor)
        self.update_cursor()
        self._center_canvas_during_animation()
        return GLib.SOURCE_REMOVE

    def _center_canvas_during_animation(self):
        if not self._sidebar_animation_frozen:
            return
        view = getattr(self, 'view', None)
        content = getattr(view, 'content', None)
        layout = self.preview.layout
        if content is None or layout is None:
            return
        canvas_width = float(
            self._sidebar_animation_canvas_width
            or getattr(layout, 'canvas_width', 0) or 0)
        viewport_width = float(getattr(content, 'width', 0) or 0)
        adjustment = getattr(content, 'adjustment_x', None)
        if adjustment is None or viewport_width <= 0:
            return
        canvas_layout_width = float(getattr(layout, 'canvas_width', 0) or 0)
        if canvas_width > viewport_width + 0.5:
            try:
                adjustment.set_upper(max(
                    canvas_width, canvas_layout_width, adjustment.get_upper()))
            except Exception:
                pass
        elif canvas_layout_width <= viewport_width + 0.5:
            # 画布窄于视口：由 PreviewView 居中画布，这里不建立横向滚动。
            try:
                if abs(adjustment.get_value()) > 0.01:
                    adjustment.set_value(0.0)
            except Exception:
                pass
        page_width = float(getattr(layout, 'page_width', 0) or 0)
        layout_viewport = getattr(layout, 'viewport_width', None)
        if layout_viewport is not None and page_width > layout_viewport + 0.5:
            # 手动放大到页面宽于视口：保留锚点恢复的用户横向滚动位置。
            return
        try:
            if canvas_width > viewport_width + 0.5:
                value = (canvas_width - viewport_width) / 2.0
                if abs(adjustment.get_value() - value) > 0.01:
                    adjustment.set_value(value)
            elif abs(adjustment.get_value()) > 0.01:
                adjustment.set_value(0.0)
        except Exception:
            pass

    def _poll_sidebar_animation_settle(self):
        if not self._sidebar_animation_frozen:
            self._sidebar_animation_sync_id = None
            return False
        view = getattr(self, 'view', None)
        content = getattr(view, 'content', None)
        width = float(getattr(content, 'width', 0) or 0)
        if (self._sidebar_animation_last_width is None
                or abs(width - self._sidebar_animation_last_width) > 0.5):
            self._sidebar_animation_stable_polls = 0
        else:
            self._sidebar_animation_stable_polls += 1
        self._sidebar_animation_last_width = width
        target = self._sidebar_animation_target_width or width
        reached_target = abs(width - target) <= 1.5
        animating = animation_prefs.is_sidebar_animating()
        if ((not animating)
                or (reached_target and self._sidebar_animation_stable_polls >= 1)
                or self._sidebar_animation_stable_polls >= 3):
            self._sidebar_animation_sync_id = None
            self._finish_sidebar_animation_freeze()
            return False
        return True

    def _finish_sidebar_animation_freeze(self):
        if not self._sidebar_animation_frozen:
            return
        was_layout_pending = self._sidebar_animation_layout_id is not None
        if self._sidebar_animation_layout_id is not None:
            try:
                GLib.source_remove(self._sidebar_animation_layout_id)
            except Exception:
                pass
            self._sidebar_animation_layout_id = None
        if self._sidebar_animation_sync_id is not None:
            try:
                GLib.source_remove(self._sidebar_animation_sync_id)
            except Exception:
                pass
            self._sidebar_animation_sync_id = None
        self._sidebar_animation_frozen = False
        self._sidebar_animation_target_width = None
        self._sidebar_animation_canvas_width = None
        self._sidebar_animation_last_width = None
        self._sidebar_animation_stable_polls = 0
        anchor = self._sidebar_animation_anchor
        self._sidebar_animation_anchor = None
        view = getattr(self, 'view', None)
        clear = getattr(view, 'clear_sidebar_animation_geometry_override', None)
        if callable(clear):
            clear()
        else:
            try:
                view._animation_layout_viewport_width = None
                view._animation_canvas_width = None
            except Exception:
                pass
        if was_layout_pending:
            # 布局还没按目标宽重建就结束了（例如动画极短），交给正常的
            # size_changed 空闲同步即可。
            return
        get_mapped = getattr(view, 'get_mapped', None)
        if callable(get_mapped) and not get_mapped():
            return
        layout = self.preview.layout
        if layout is None:
            return
        actual_viewport = self.view.get_viewport_width()
        layout_matches = (abs(
            float(getattr(layout, 'viewport_width', actual_viewport) or 0)
            - float(actual_viewport)) <= 1.0)
        presenter = getattr(self.preview, 'presenter', None)
        on_layout = getattr(presenter, 'on_layout_changed', None)
        drawing_area = getattr(view, 'drawing_area', None)
        get_content_width = getattr(drawing_area, 'get_content_width', None)
        get_content_height = getattr(drawing_area, 'get_content_height', None)
        size_matches = True
        if callable(get_content_width) and callable(get_content_height):
            size_matches = (
                abs(get_content_width() - layout.canvas_width) <= 1.5
                and abs(get_content_height() - layout.canvas_height) <= 1.5)
        if not layout_matches:
            # 目标宽估算与实际有偏差：走正常尺寸同步重算最终布局。
            if self._size_change_idle_id is None:
                self._size_change_idle_id = GLib.idle_add(
                    self._handle_size_change, priority=GLib.PRIORITY_HIGH_IDLE)
        elif not size_matches and callable(on_layout):
            on_layout(self.preview)
        if anchor is not None:
            self._restore_viewport_anchor(anchor)
        self.update_cursor()

    def shutdown(self):
        for attr in ('_sidebar_animation_layout_id',
                     '_sidebar_animation_sync_id',
                     '_sidebar_snapshot_start_id'):
            source_id = getattr(self, attr, None)
            setattr(self, attr, None)
            if source_id is not None:
                try:
                    GLib.source_remove(source_id)
                except Exception:
                    pass
        self._sidebar_animation_frozen = False
        self._sidebar_animation_target_width = None
        self._sidebar_animation_canvas_width = None
        self._sidebar_animation_anchor = None
        view = getattr(self, 'view', None)
        clear = getattr(view, 'clear_sidebar_animation_geometry_override', None)
        if callable(clear):
            try:
                clear()
            except Exception:
                pass
        cancel_snapshot = getattr(view, 'cancel_sidebar_animation_snapshot', None)
        if callable(cancel_snapshot):
            try:
                cancel_snapshot()
            except Exception:
                pass

    def _handle_size_change(self):
        self._size_change_idle_id = None
        view = getattr(self, 'view', None)
        get_mapped = getattr(view, 'get_mapped', None)
        if callable(get_mapped) and not get_mapped():
            return GLib.SOURCE_REMOVE
        reuse_snapshot = False
        consume = getattr(view, 'consume_sidebar_animation_resize_reuse', None)
        if callable(consume):
            try:
                reuse_snapshot = bool(consume())
            except Exception:
                reuse_snapshot = False
        if reuse_snapshot:
            renderer = getattr(self.preview, 'page_renderer', None)
            if renderer is not None:
                try:
                    renderer._sidebar_animation_resize_pending = True
                except Exception:
                    pass
        # 先记下当前视野（页号 + 页内比例），fit 模式重算缩放并重建布局后再
        # 还原；若沿用绝对像素偏移，重建后画面会落到别的内容上。
        anchor = self._capture_viewport_anchor()
        previous_layout = self.preview.layout
        self.preview.zoom_manager.update_dynamic_zoom_levels()
        # fit 级别恰好不变时（手动缩放、适应页高下只变宽），缩放管理器不会
        # 经 set_zoom_level 重建布局，画布里仍是旧视口算出的页边距与画布
        # 宽度，页面会横向偏移甚至被裁掉。显式刷新一次几何（缩放值不变）。
        if (previous_layout is not None
                and self.preview.layout is previous_layout
                and (getattr(previous_layout, 'viewport_width', None)
                     != self.view.get_viewport_width()
                     or (previous_layout.is_single_page()
                         and previous_layout.viewport_height
                         != int(self.view.content.height)))):
            self.preview.zoom_manager.rebuild_layout()
        self._restore_viewport_anchor(anchor)
        self.update_cursor()
        finish_snapshot = getattr(view, 'finish_sidebar_animation_snapshot', None)
        if callable(finish_snapshot):
            try:
                finish_snapshot()
            except Exception:
                pass
        return GLib.SOURCE_REMOVE

    def _capture_viewport_anchor(self):
        '''记录视口左上角在文档中的位置，供视口尺寸变化后还原。

        返回 (page, ratio, x_in_page, zoom_mode)；布局未建立时返回 None。
        x_in_page 是横向滚动偏移相对页面左边距的量：手动缩放 / fit_to_height
        下页面可能比视口宽，宽度变化后需保持同一段内容在视口内。'''
        layout = self.preview.layout
        if layout is None or self.preview.poppler_document is None:
            return None
        content = self.view.content
        offset_y = content.scrolling_offset_y
        if layout.settled_offset is not None:
            offset_y = layout.settled_offset
        anchor = layout.get_viewport_anchor(offset_y)
        if anchor is None:
            return None
        margin = layout.get_horizontal_margin(self.view.get_viewport_width())
        return (anchor[0], anchor[1],
                content.scrolling_offset_x - margin,
                self.preview.zoom_manager.zoom_mode)

    def _restore_viewport_anchor(self, anchor):
        '''把视野还原到 _capture_viewport_anchor 记录的位置。

        fit_to_text_width 的横向位置由缩放管理器居中决定，这里只还原纵向；
        其余模式同时按新的页面左边距还原横向偏移。布局刚重建，ScrolledWindow
        的 adjustment 上界要等下一次分配才更新，先按已知的新画布尺寸抬高上界，
        避免还原值被旧上界钳制（与 preview_zoom_manager 的水平居中做法一致）。'''
        if anchor is None:
            return
        layout = self.preview.layout
        if layout is None:
            return
        page, ratio, x_in_page, mode = anchor
        content = self.view.content
        y = layout.get_offset_for_anchor(page, ratio)
        content.adjustment_y.set_upper(
            max(layout.canvas_height, content.adjustment_y.get_upper()))
        if mode == 'fit_to_text_width':
            # 水平居中已由 zoom manager 完成，保持其设定值。
            x = content.scrolling_offset_x
        else:
            margin = layout.get_horizontal_margin(self.view.get_viewport_width())
            content.adjustment_x.set_upper(
                max(layout.canvas_width, content.adjustment_x.get_upper()))
            x = max(margin + x_in_page, 0)
        self.preview.scroll_to_position(x, y)

    def on_scrolling_offset_change(self, *arguments):
        self.preview.remember_single_page_offset()
        self.preview.update_position()
        area_dragging = self.preview.area_drag is not None
        selecting = getattr(self.preview, 'text_selection_dragging', False)
        # 按住放大镜期间光标已固定为 zoom-in，悬停链接 / 角标的命中测试
        # 纯属浪费（松手时 on_primary_button_release 会重新计算）。
        if (not selecting and not area_dragging
                and not self._magnifier_active
                and not animation_prefs.is_sidebar_animating()):
            # 侧栏动画期间滚动偏移来自布局重算后的锚点还原，不是用户滚动；
            # 此时悬停链接命中测试每帧重建毫无意义（指针也多半不在文档上）。
            self.update_cursor()
        # 放大镜激活期间滚轮滚动：光标视口坐标不变但文档位置变了，
        # 需要重新换算、重渲染并重新定位浮窗。
        if self._magnifier_active:
            self._schedule_magnifier_update()
        # 滚动时显示每页页码徽章（在 view 的画布 overlay 中摆真正按钮，
        # 每页一个）。徽章画哪一页由 view 根据传入的 visible_pages 决定，
        # controller 只算「哪些页在视口里」、把结果交给 view 去定位。
        layout = self.preview.layout
        poppler_doc = self.preview.poppler_document
        if layout is not None and poppler_doc is not None:
            visible_pages = self._compute_visible_pages(layout, poppler_doc)
            self.view.show_page_indicator(visible_pages, layout)
        if selecting:
            # 光标视口坐标不变，但文档坐标已随滚动偏移改变。
            self._update_active_text_selection()
        if area_dragging:
            self._update_active_area_selection()

    def _compute_visible_pages(self, layout, poppler_doc):
        '''计算当前视口内可见的页（1-based 页码列表）。

        用 layout.get_page_by_offset 把视口顶 / 底各自映射到页号。
        per-page 实现：bisect 在 page_y_starts 上定位,所以即便页面高度
        不一致,「视口底落在哪页」也是准确的。'''
        n_pages = poppler_doc.get_n_pages()
        if n_pages == 0:
            return []
        content = self.view.content
        offset_y = content.scrolling_offset_y
        viewport_h = content.height
        first_page = max(0, layout.get_page_by_offset(offset_y) - 1)
        last_offset = offset_y + viewport_h
        last_page = min(layout.get_page_by_offset(last_offset) - 1, n_pages - 1)
        if last_page < first_page:
            last_page = first_page
        return [p + 1 for p in range(first_page, last_page + 1)]

    def on_zoom_request(self, content, amount):
        # Ctrl+滚轮缩放会重建 layout：放大镜立即取消，避免在旧 layout 上
        # 继续换算坐标。
        if self._magnifier_active:
            self._end_magnifier()
        self.preview.update_position()

        layout = self.preview.layout
        manager = self.preview.zoom_manager

        prev_zoom_level = manager.get_zoom_level()
        zoom_level = self._compute_zoom_level(prev_zoom_level, amount)

        factor = zoom_level / manager.zoom_level
        x = factor * self.view.content.scrolling_offset_x + (factor - 1) * self.view.content.cursor_x
        # per-page：用 layout 找当前页（0-based）。
        prev_pages = max(0, layout.get_page_by_offset(self.view.content.scrolling_offset_y) - 1)
        y = (1 - factor) * prev_pages * layout.page_gap + factor * self.view.content.scrolling_offset_y + (factor - 1) * self.view.content.cursor_y
        # Ctrl+滚轮是手动缩放：脱离任何 fit 模式，保留用户设定的绝对级别。
        manager.zoom_mode = 'manual'
        offset_y = self.view.content.scrolling_offset_y
        manager.set_zoom_level(zoom_level)
        y = self.preview.get_zoomed_offset(
            layout, offset_y, self.view.content.cursor_y, y)
        self.preview.scroll_to_position(x, y)

    def on_pinch_zoom(self, content, data):
        phase, scale, cx, cy = data

        if phase == 'begin':
            # 捏合缩放优先于放大镜（两指手势与按住拖看互斥）。
            if self._magnifier_active:
                self._end_magnifier()
            if self.preview.layout is None:
                self._pinch_baseline_zoom = None
                return
            self._pinch_baseline_zoom = self.preview.zoom_manager.get_zoom_level()
            self.preview.zoom_manager.zoom_mode = 'manual'
            return

        if phase == 'end':
            self._pinch_baseline_zoom = None
            return

        # phase == 'update'
        if self._pinch_baseline_zoom is None or self.preview.layout is None:
            return
        if scale <= 0:
            return

        target_zoom = self._pinch_baseline_zoom * scale
        if target_zoom < 0.25:
            target_zoom = 0.25
        elif target_zoom > 4.0:
            target_zoom = 4.0

        manager = self.preview.zoom_manager
        prev_zoom = manager.get_zoom_level()
        if prev_zoom is None or prev_zoom == 0:
            prev_zoom = self._pinch_baseline_zoom

        factor = target_zoom / prev_zoom

        x = factor * self.view.content.scrolling_offset_x + (factor - 1) * cx
        layout = self.preview.layout
        # per-page：用 layout 找当前页（0-based）。
        prev_pages = max(0, layout.get_page_by_offset(self.view.content.scrolling_offset_y) - 1)
        y = (1 - factor) * prev_pages * layout.page_gap + factor * self.view.content.scrolling_offset_y + (factor - 1) * cy

        offset_y = self.view.content.scrolling_offset_y
        manager.set_zoom_level(target_zoom)
        y = self.preview.get_zoomed_offset(layout, offset_y, cy, y)
        self.preview.scroll_to_position(x, y)
        self.preview.update_position()

    def _compute_zoom_level(self, prev_zoom_level, amount):
        '''根据缩放量计算目标缩放级别。

        在停靠点（fit-to-width / fit-to-text-width / fit-to-height）附近使用
        zoom_buffer 平滑过渡，避免在停靠点处抖动；跨越停靠点时吸附到停靠点。
        zoom_buffer 作为实例状态在调用间保持，实现「累积缩放」手感。

        参数:
            prev_zoom_level: 当前缩放级别
            amount: 缩放量（正值放大，负值缩小）
        返回:
            目标缩放级别（夹在 [0.25, 4]）
        '''
        manager = self.preview.zoom_manager
        gap = 1.25
        # 停靠点由 update_dynamic_zoom_levels 缓存为 tuple，避免每次缩放都
        # 重建 3 元素列表。tuple 的 `in` 也略快于 list。
        stopping_points = manager._stopping_points

        if prev_zoom_level in stopping_points:
            if amount <= 0:
                self.zoom_buffer *= (1 - amount)
                adj_amount = max(1, self.zoom_buffer / gap)
                zoom_level = min(max(prev_zoom_level * adj_amount, 0.25), 4)
            else:
                self.zoom_buffer *= (1 - amount)
                adj_amount = min(1, self.zoom_buffer * gap)
                zoom_level = min(max(prev_zoom_level * adj_amount, 0.25), 4)
        else:
            zoom_level = min(max(prev_zoom_level * (1 - amount), 0.25), 4)
            if amount <= 0:
                for level in stopping_points:
                    if prev_zoom_level < level and zoom_level >= level:
                        zoom_level = level
                        self.zoom_buffer = 1 / gap
            if amount > 0:
                for level in stopping_points:
                    if prev_zoom_level > level and zoom_level <= level:
                        zoom_level = level
                        self.zoom_buffer = 1 * gap
        return zoom_level

    def on_hover_state_change(self, *arguments):
        # 文字/区域拖动期间跳过链接遍历和 tooltip 刷新，把 motion 时间留给
        # 选区本身；区域框选的光标由 update_cursor 固定为 crosshair。
        # 放大镜按住期间同理：光标已是 zoom-in，悬停命中测试对当前手势
        # 毫无意义，而 motion 事件在 1000Hz 鼠标下每秒可达上千次。
        if (not self.preview.text_selection_dragging
                and self.preview.area_drag is None
                and not self._magnifier_active):
            self.update_cursor()
        if self._magnifier_active and self.preview.area_drag is None:
            self._schedule_magnifier_update()
        self._update_active_text_selection()
        if self.preview.area_drag is not None:
            self._update_active_area_selection()

    def _cancel_area_pending_update(self):
        tick_id = getattr(self, '_area_update_tick_id', None)
        self._area_update_tick_id = None
        self._area_pending_pos = None
        if tick_id is None:
            return
        content = getattr(getattr(self, 'view', None), 'content', None)
        target = getattr(content, 'content', content)
        remover = getattr(target, 'remove_tick_callback', None)
        if callable(remover):
            try:
                remover(tick_id)
            except (TypeError, ValueError, RuntimeError):
                pass

    def _area_frame_tick(self, drawing_area, frame_clock):
        '''每帧最多应用一次最新框选坐标；返回 False 自动注销 tick。'''
        self._area_update_tick_id = None
        pos = self._area_pending_pos
        self._area_pending_pos = None
        if pos is None or self.preview.area_drag is None:
            return False
        self.preview.update_area_selection(*pos)
        return False

    def _update_active_area_selection(self, release_pos=None):
        drag = self.preview.area_drag
        if drag is None:
            return
        content = self.view.content
        if release_pos is not None:
            doc_x, doc_y = release_pos
            self._area_last_viewport_pos = None
            cancel_pending = getattr(self, '_cancel_area_pending_update', None)
            if callable(cancel_pending):
                cancel_pending()
            self.preview.update_area_selection(doc_x, doc_y)
            self._update_area_auto_scroll()
            return
        cursor_x, cursor_y = content.cursor_x, content.cursor_y
        if cursor_x is None or cursor_y is None:
            # 指针离开视图后不能继续按最后一次边缘坐标自动滚动；
            # 保留拖动本身，重新进入时可从新位置继续框选。
            self._stop_area_auto_scroll()
            return
        self._area_last_viewport_pos = (cursor_x, cursor_y)
        doc_x = content.scrolling_offset_x + cursor_x
        doc_y = content.scrolling_offset_y + cursor_y
        self._area_pending_pos = (doc_x, doc_y)
        tick_id = getattr(self, '_area_update_tick_id', None)
        if tick_id is not None:
            self._update_area_auto_scroll()
            return
        target = getattr(content, 'content', content)
        add_tick = getattr(target, 'add_tick_callback', None)
        if not callable(add_tick):
            # 轻量测试/桩对象没有 FrameClock：退化为同步更新。
            self._area_pending_pos = None
            self.preview.update_area_selection(doc_x, doc_y)
            self._update_area_auto_scroll()
            return
        self._area_update_tick_id = add_tick(self._area_frame_tick)
        self._update_area_auto_scroll()

    def _update_area_auto_scroll(self):
        '''指针停在视口边缘时滚动；滚动后用同一视口坐标重算 document 点。'''
        if self.preview.area_drag is None:
            self._stop_area_auto_scroll()
            return
        pos = self._area_last_viewport_pos
        content = self.view.content
        if pos is None:
            self._stop_area_auto_scroll()
            return
        cursor_x, cursor_y = pos
        width = max(content.width, 1)
        height = max(content.height, 1)
        edge = self._area_auto_scroll_edge_px
        dx = dy = 0
        if cursor_x < edge:
            dx = -self._area_auto_scroll_step(cursor_x, edge)
        elif cursor_x > width - edge:
            dx = self._area_auto_scroll_step(width - cursor_x, edge)
        if cursor_y < edge:
            dy = -self._area_auto_scroll_step(cursor_y, edge)
        elif cursor_y > height - edge:
            dy = self._area_auto_scroll_step(height - cursor_y, edge)
        if dx == 0 and dy == 0:
            self._stop_area_auto_scroll()
            return
        if self._area_auto_scroll_id is None:
            self._area_auto_scroll_id = GLib.timeout_add(
                self._area_auto_scroll_interval_ms, self._on_area_auto_scroll_tick)

    @staticmethod
    def _area_auto_scroll_step(distance_from_edge, edge):
        ratio = max(0.0, min(1.0, 1.0 - distance_from_edge / edge))
        return 4 + int(18 * ratio * ratio)

    def _on_area_auto_scroll_tick(self):
        self._area_auto_scroll_id = None
        if self.preview.area_drag is None:
            return False
        pos = self._area_last_viewport_pos
        content = self.view.content
        if pos is None:
            return False
        cursor_x, cursor_y = pos
        width = max(content.width, 1)
        height = max(content.height, 1)
        edge = self._area_auto_scroll_edge_px
        dx = dy = 0
        if cursor_x < edge:
            dx = -self._area_auto_scroll_step(cursor_x, edge)
        elif cursor_x > width - edge:
            dx = self._area_auto_scroll_step(width - cursor_x, edge)
        if cursor_y < edge:
            dy = -self._area_auto_scroll_step(cursor_y, edge)
        elif cursor_y > height - edge:
            dy = self._area_auto_scroll_step(height - cursor_y, edge)
        if dx == 0 and dy == 0:
            self._stop_area_auto_scroll()
            return False
        content.scroll_to_position([
            content.scrolling_offset_x + dx,
            content.scrolling_offset_y + dy,
        ])
        self._update_active_area_selection()
        # scroll_to_position 可能同步触发 offset change 并重新安排 timer；
        # 若本回调尚未重新挂表，则在这里续上下一拍。
        if (self.preview.area_drag is not None
                and self._area_auto_scroll_id is None):
            self._area_auto_scroll_id = GLib.timeout_add(
                self._area_auto_scroll_interval_ms, self._on_area_auto_scroll_tick)
        return False

    def _stop_area_auto_scroll(self):
        if self._area_auto_scroll_id is not None:
            try:
                GLib.source_remove(self._area_auto_scroll_id)
            except (TypeError, ValueError, RuntimeError):
                pass
            self._area_auto_scroll_id = None
        self._area_last_viewport_pos = None

    def _finish_area_gesture(self, x_offset, y_offset):
        self._update_active_area_selection(release_pos=(x_offset, y_offset))
        self._stop_area_auto_scroll()
        self.preview.finish_area_selection()
        self._current_cursor = None
        self.update_cursor()
        self.view.content.queue_draw()
        if self.preview.area_selection is None:
            return True
        # 即使没有文字/图片命中，也尝试公式/矢量块的中心映射；真正空白
        # 或中心不在实际块内时，由映射结果提示失败。
        # 完成一次框选不退出工具：允许连续框选，直到用户再次点击工具栏
        # 按钮、按 Esc 或切换文档/模式。
        workspace = ServiceLocator.get_workspace()
        actions = getattr(workspace, 'actions', None)
        if actions is not None:
            actions.ai_annotate_pdf()
        return True

    def _update_active_text_selection(self, force=False, release_pos=None):
        '''拖动选择中：把光标当前位置（视口坐标 + 滚动偏移 = 画布坐标）
        作为 head 更新选择并重绘。由 hover motion 与滚轮滚动共同调用
        （按住拖动途中滚轮滚动，选择也要跟住）。

        普通事件合并到下一帧；release 传 force=True 与事件自带坐标，立即
        处理尾部位移。无 FrameClock 的轻量测试/桩对象退化为同步更新。'''
        if not self.preview.text_selection_dragging:
            return
        content = self.view.content
        if release_pos is not None:
            doc_x, doc_y = release_pos
        else:
            if content.cursor_x is None or content.cursor_y is None:
                return
            doc_x = content.scrolling_offset_x + content.cursor_x
            doc_y = content.scrolling_offset_y + content.cursor_y

        tick_id = getattr(self, '_selection_tick_id', None)
        if force:
            if tick_id is not None:
                content.content.remove_tick_callback(tick_id)
                self._selection_tick_id = None
            self._selection_pending_pos = None
            self._selection_pending_selection = None
            changed = self.preview.update_text_selection(doc_x, doc_y)
            if changed:
                content.queue_draw()
            return

        self._selection_pending_pos = (doc_x, doc_y)
        self._selection_pending_selection = getattr(self.preview, 'text_selection', None)
        if tick_id is not None:
            return
        add_tick = getattr(content.content, 'add_tick_callback', None)
        if not callable(add_tick):
            self._selection_pending_pos = None
            self._selection_pending_selection = None
            changed = self.preview.update_text_selection(doc_x, doc_y)
            if changed:
                content.queue_draw()
            return
        self._selection_tick_id = add_tick(self._selection_frame_tick)

    def _selection_frame_tick(self, drawing_area, frame_clock):
        '''每帧最多消费一次最新选区坐标；返回 False 自动注销 tick。'''
        self._selection_tick_id = None
        pos = self._selection_pending_pos
        selection = self._selection_pending_selection
        self._selection_pending_pos = None
        self._selection_pending_selection = None
        if (pos is None or not self.preview.text_selection_dragging
                or selection is not self.preview.text_selection):
            return False
        changed = self.preview.update_text_selection(*pos)
        if changed:
            self.view.content.queue_draw()
        return False

    def on_magnifier_context_changed(self, *arguments):
        '''Cancel a held lens as soon as its PDF pixels or layout may change.'''
        if not self._cancel_magnifier('preview-context-changed'):
            # 非激活时也要丢弃页级渲染缓存：PDF / 布局（缩放、旋转）/
            # 反色变化使旧缓存的像素与密度失效。缓存跨按下保留以加速重复
            # 激活，但绝不跨上下文保留（激活路径的取消已含 invalidate）。
            self.preview.page_renderer.invalidate_magnifier_requests()
        # PDF / 布局变化后选择的页码、几何、旋转可能已失效，清除。
        self._stop_area_auto_scroll()
        self.preview.clear_text_selection()
        self.preview.clear_area_for_context_change()

    def on_magnifier_setting_changed(self):
        '''工具栏放大镜开关切换（preview.use_magnifier 已更新后调用）。

        关闭：取消激活中的放大镜（若在按住时被关闭，浮窗立即消失）。
        两种方向都重置光标缓存并立即刷新悬停光标——_set_hover_feedback
        有按值缓存，直接调 update_cursor 会因缓存值"未变"而跳过设置，
        光标停留旧状态（如 zoom-in）直到鼠标移动。'''
        if not self.preview.use_magnifier:
            self._cancel_magnifier('magnifier-disabled')
        self._current_cursor = None
        self.update_cursor()

    def _set_hover_feedback(self, cursor, link_target='', tooltip=''):
        '''Apply hover feedback only when values change, including on leave.'''
        if cursor is not self._current_cursor:
            self._current_cursor = cursor
            self.view.set_cursor(cursor)
        if link_target != self._current_link_target:
            self._current_link_target = link_target
            self.view.set_link_target_string(link_target)
        if tooltip != self._current_tooltip:
            self._current_tooltip = tooltip
            self.view.drawing_area.set_tooltip_text(tooltip)

    def _diff_change_at(self, x_offset, y_offset):
        '''diff 视图下命中测试：点击点落在哪个可见改动矩形里。'''
        return self.preview.diff_change_at(x_offset, y_offset)

    def _diff_review(self):
        document = self.preview.document
        build_system = getattr(document, 'build_system', None)
        return getattr(build_system, 'diff_review', None)

    def diff_revert_info(self, change):
        if not change or not change.get('file'):
            return None
        describe = getattr(self._diff_review(), 'describe_revert', None)
        if not callable(describe):
            return None
        return describe(change)

    def can_revert_diff_change(self, change):
        if not change or not change.get('file'):
            return False
        if self._diff_review() is None:
            return False
        info = self.diff_revert_info(change)
        return info is None or bool(info.get('available'))

    def review_diff_change(self, change):
        '''右键“查看改动”：与左键点高亮一致，先同步导航再开详情。'''
        if not change:
            return
        change_n = change.get('n')
        if change_n is not None:
            self.preview.sync_diff_change_from_click(change_n)
        self._show_diff_change_dialog(change)

    def accept_diff_change(self, change):
        block_id = change.get('block_id') if change else None
        diff_review = self._diff_review()
        if diff_review is not None and block_id:
            self._accept_diff_block(diff_review, block_id)

    def revert_diff_change(self, change):
        if not change or not change.get('file'):
            return
        diff_review = self._diff_review()
        if diff_review is None:
            return
        revert_info = self.diff_revert_info(change)
        if revert_info is not None and not revert_info.get('available'):
            return

        def on_confirmed():
            self._revert_diff_block(diff_review, change)

        from setzer.document.preview.diff_change_dialog import confirm_diff_revert
        confirm_diff_revert(self.view, revert_info or {}, on_confirmed)

    def _show_diff_change_dialog(self, change):
        '''展示该处改动的 before/after 详情，并接上逐块处置。

        延迟导入：弹窗模块链进 Adw，而本模块在部分无显示测试里被 import，
        顶层导入会拖累它们。

        两个动作都委托给 DiffReview（它持有接受集合与撤销逻辑），controller
        只负责把"点了"变成一次调用——不在 UI 层重写业务规则。
        '''
        from setzer.document.preview.diff_change_dialog import show_diff_change_dialog
        document = self.preview.document
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        block_id = change.get('block_id')
        on_accept = None
        on_revert = None
        on_undecided = None
        on_restore = None
        revert_info = None
        accepted = block_id in (
            getattr(self.preview, 'diff_accepted_blocks', None) or ())
        undecided = block_id in (
            getattr(self.preview, 'diff_undecided_blocks', None) or ())
        if diff_review is not None:
            if block_id:
                if accepted:
                    on_restore = lambda: self._restore_accepted_diff_block(
                        diff_review, block_id)
                else:
                    on_accept = lambda: self._accept_diff_block(
                        diff_review, block_id)
                    on_undecided = lambda active: (
                        diff_review.set_block_undecided(block_id, active))
            if change.get('file'):
                describe = getattr(diff_review, 'describe_revert', None)
                if callable(describe):
                    revert_info = describe(change)
                if revert_info is None or revert_info.get('available'):
                    on_revert = lambda: self._revert_diff_block(diff_review, change)
                # 定位不到（子文件不在磁盘上、同文本多处出现）：不给按钮，
                # 把 revert_info 交给弹窗在窗口内写明原因，免得用户以为不支持。
        show_diff_change_dialog(self.view, change,
                                crop_provider=self._make_crop_provider(),
                                on_accept=on_accept, on_revert=on_revert,
                                revert_info=revert_info,
                                on_undecided=on_undecided,
                                undecided=undecided,
                                on_restore=on_restore)

    def _accept_diff_block(self, diff_review, block_id):
        '''接受一块：收起标记，不改文档，并把导航器重锚到下一处。

        接受后可见列表会左移，``diff_change_index`` 若停在原数值就已经指向
        下一处；再 step(+1) 会跳过一处。重锚由 DiffReview.accept_block 统一
        处理（接受非当前块时还要按指纹找回原位置）。
        '''
        diff_review.accept_block(block_id)

    def _restore_accepted_diff_block(self, diff_review, block_id):
        '''Accepted 视图里取回一块：回到待审并切回 Full 定位到它。'''
        if not diff_review.restore_accepted_block(block_id):
            return
        presenter = getattr(self.view, 'presenter', None)
        if (presenter is not None
                and getattr(presenter, 'diff_preview_mode', None) == 'accepted'):
            presenter.set_diff_preview_mode('full')
        for index, rectangle in enumerate(self.preview.visible_diff_rectangles()):
            if rectangle.get('block_id') == block_id:
                self.preview.jump_to_diff_change(index)
                break

    def _revert_diff_block(self, diff_review, change):
        """撤销一块：写回旧文本；失败时如实说明原因，不做补救性猜测。

        子文件没在编辑器里打开时是**直接写磁盘**（reason='on-disk'）：那种
        情况下没有 undo 栈，必须当场告诉用户"不可撤销"，不能让他以为还能
        Ctrl+Z 回来。
        """
        ok, reason = diff_review.revert_block(change)
        from setzer.helpers import toast
        if ok:
            block_id = change.get('block_id')
            if block_id:
                accepted = getattr(
                    self.preview, 'diff_accepted_blocks', None)
                if accepted:
                    accepted.discard(block_id)
                undecided = getattr(
                    self.preview, 'diff_undecided_blocks', None)
                if undecided:
                    undecided.discard(block_id)
            refresh = getattr(diff_review, '_refresh_block_views', None)
            if callable(refresh):
                refresh()
            presenter = getattr(
                getattr(self.preview, 'view', None), 'presenter', None)
            if (presenter is not None
                    and getattr(presenter, 'diff_preview_mode', None) == 'accepted'):
                leave = getattr(presenter, 'leave_accepted_preview', None)
                if callable(leave):
                    leave()
            if reason == 'on-disk':
                toast.show(
                    _('Reverted in the file on disk. This one cannot be undone '
                      'with Ctrl+Z because the file was not open.'),
                    timeout=6, key='diff_revert_on_disk')
            return
        messages = {
            'not-locatable': _('Could not locate this block in the current text — nothing was changed'),
            'not-editable': _('The document is not editable right now'),
        }
        message = messages.get(reason)
        if message:
            toast.show(message, timeout=5, key='diff_revert_failed')

    def _make_crop_provider(self):
        '''弹窗裁剪图的取图回调：diff 构建里 change N 的排版裁剪 PNG。

        需要三样东西齐全才提供：基线引用（DiffReview）、活着的 phitex
        session。缺任何一样返回 None——弹窗就只显示前后文本，不显示图。
        回调会在后台线程被调（一次 png 子进程调用，秒级），只允许碰
        session/路径这些线程安全的对象，不碰 GTK。'''
        document = self.preview.document
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        builder = build_system.builders.get('build_latex') if build_system else None
        session = getattr(builder, 'phitex_session', None) if builder else None
        result = getattr(self.preview, 'diff_result', None) or {}
        if result.get('backend') == 'latexdiff':
            # 通用后端没有 `session png --compare` 的裁剪缩略图：弹窗只显示
            # 前后文本，不假装有排版图。
            return None
        # 临时预览的 compare 引用是合成快照；用 baseline_ref 重跑 png 会
        # 覆写 JOB-diff.pdf 并把画面翻回全量，change_n 也对不上。
        baseline = result.get('reference')
        if not baseline and not result.get('temporary_preview'):
            baseline = getattr(diff_review, 'baseline_ref', None)
        if session is None or session.pid is None or not baseline:
            return None

        def provider(change_n):
            from setzer.helpers import phitex_compare
            out_path = os.path.join(
                phitex_compare.exchange_temp_dir(),
                'neosetzer-diff-crop-{}-{}-{}.png'.format(
                    session.pid, _CROP_TOKEN, change_n))
            # 先删掉上次弹窗留下的同名旧图：万一 png 命令返回 0 却没写出
            # 新文件，os.path.isfile 会把旧图当成本次结果回填进弹窗。
            try:
                os.remove(out_path)
            except OSError:
                pass
            returncode, _ = session.png_compare_crop(baseline, change_n, out_path)
            if returncode == 0 and os.path.isfile(out_path):
                return out_path
            return None

        return provider

    def _annotation_at(self, x_offset, y_offset):
        annotations = getattr(self.preview, 'annotations', None)
        if annotations is None:
            return None
        return annotations.hit_test(x_offset, y_offset)

    def _diff_badge_at(self, x_offset, y_offset):
        '''Diff 改动编号角标命中：角标放在 can_target=False 的画布固定层，
        点击不经 GTK 拾取，与 AI 批注一样由 drawing area 的坐标命中测试决定。'''
        if not getattr(self.preview, 'showing_diff_pdf', False):
            return None
        badges = getattr(self.preview, 'diff_badges', None)
        if badges is None:
            return None
        return badges.hit_test(x_offset, y_offset)

    def _get_link_at(self, x_offset, y_offset):
        '''返回鼠标位置命中的链接 [rect, target, type]，未命中返回 None。

        坐标换算说明见 update_cursor。两个调用点（悬停高亮、点击命中）
        复用同一套「文档偏移 → 页号 → 页内 y-up 坐标 → 命中测试」逻辑，
        避免重复实现导致漂移。
        '''
        if self.preview.layout == None: return None

        window_width = self.view.content.width
        data = self.preview.layout.get_page_number_and_offsets_by_document_offsets(x_offset, y_offset, window_width)
        if data == None: return None

        page_number, x_offset, y_offset = data
        links = self.preview.links_parser.get_links_for_page(page_number)
        # per-page：用该页 height 把 top-down y 转 y-up（与 link y1/y2 一致）。
        y_offset = self.preview.get_page_height(page_number) - y_offset
        for link in links:
            if x_offset > link[0].x1 and x_offset < link[0].x2 and y_offset > link[0].y1 and y_offset < link[0].y2:
                return link
        return None

    def update_cursor(self):
        badges = getattr(self.preview, 'diff_badges', None)
        if badges is not None:
            badges.set_hovered(None)
        if self.preview.layout == None:
            self._set_hover_feedback(self.cursor_default)
            return True

        content = self.view.content
        # Motion controllers report None on leave.  Do not map that sentinel to
        # canvas (0, 0), because an action cursor/tooltip could then get stuck.
        if content.cursor_x is None or content.cursor_y is None:
            self._set_hover_feedback(
                self.cursor_area if self.preview.area_select_mode else self.cursor_default,
                '', '')
            return True
        x_offset = content.scrolling_offset_x + content.cursor_x
        y_offset = content.scrolling_offset_y + content.cursor_y

        if self.preview.area_select_mode:
            self._set_hover_feedback(self.cursor_area, '', '')
            return True

        marker = self._annotation_at(x_offset, y_offset)
        if marker is not None:
            self._set_hover_feedback(
                self.cursor_default, '',
                self.preview.annotations.get_tooltip(marker))
            return True

        badge = self._diff_badge_at(x_offset, y_offset)
        if badge is not None:
            if badges is not None:
                badges.set_hovered(badge['index'])
            self._set_hover_feedback(
                self.cursor_pointer, '',
                _('Change {}').format(badge.get('text', '')))
            return True

        window_width = content.width
        data = self.preview.layout.get_page_number_and_offsets_by_document_offsets(x_offset, y_offset, window_width)
        if data == None:
            self._set_hover_feedback(self.cursor_default)
            return True

        page_number, x_offset, y_offset = data
        # 放大镜开启 → zoom-in 光标；关闭 → text 光标提示可拖动选择文字
        # （悬停在链接上会在下方覆盖为 pointer）。
        cursor = self.cursor_magnifier if self.preview.use_magnifier else self.cursor_text
        link_target = ''
        tooltip = ''
        # per-page：用该页 height 把 top-down y 转 y-up（与 link y1/y2 一致）。
        y_offset = self.preview.get_page_height(page_number) - y_offset
        links = self.preview.links_parser.get_links_for_page(page_number)
        for link in links:
            if x_offset > link[0].x1 and x_offset < link[0].x2 and y_offset > link[0].y1 and y_offset < link[0].y2:
                cursor = self.cursor_pointer
                if link[2] == 'uri':
                    link_target = link[1]
                    # URI 链接需按住 Ctrl 才打开，悬停时提醒用户，避免误触
                    # 直接打开外部 / 本地链接。
                    tooltip = _('Hold Ctrl and Click to Open This Link')
                elif link[2] == 'goto':
                    link_target = _('Go to page {n}').format(n=link[1].page_num)
                break

        self._set_hover_feedback(cursor, link_target, tooltip)

    def on_primary_button_press(self, content, data):
        if self.preview.layout == None: return True

        x_offset, y_offset, state = data

        # 角标仅展示：消费普通与 Ctrl+点击，不触发链接、反向同步、
        # 放大镜或文字选择。
        if self._annotation_at(x_offset, y_offset) is not None:
            return True

        # Diff 改动编号角标：点击跳到该处（与上一处/下一处同一条路径），
        # 不打开详情弹窗、也不启动文字选择。
        badge = self._diff_badge_at(x_offset, y_offset)
        if badge is not None:
            self.preview.jump_to_diff_change(badge['index'])
            return True

        # 独立 AI 框选模式：除角标外，左键手势优先于链接、Ctrl+反查、
        # diff 审阅、放大镜、普通文字拖选和块吸附。
        if self.preview.area_select_mode:
            self._cancel_magnifier('area-selection-begin')
            if self.preview.begin_area_selection(x_offset, y_offset):
                self._cancel_area_pending_update()
                if content.cursor_x is not None and content.cursor_y is not None:
                    self._area_last_viewport_pos = (content.cursor_x, content.cursor_y)
                else:
                    self._area_last_viewport_pos = None
                self._update_area_auto_scroll()
            return True

        ctrl = (state & Gdk.ModifierType.CONTROL_MASK) != 0
        sync_debug('点击 (%.0f, %.0f) ctrl=%s state=%s（单击只在按住 Ctrl 时反向跳转，双击另走 double_press）'
                   % (x_offset, y_offset, ctrl, state))

        if ctrl:
            # Ctrl+点击：若命中 URI 链接则打开（需用户主动按住 Ctrl，
            # 防止误触）；否则保持原有的反向同步（点击 PDF 跳到源位置）。
            link = self._get_link_at(x_offset, y_offset)
            if link is not None and link[2] == 'uri':
                self.open_link(link)
                return True
            self.preview.init_backward_sync(x_offset, y_offset)
            return True

        if state == 0:
            link = self._get_link_at(x_offset, y_offset)
            if link is not None:
                if link[2] == 'goto':
                    self.preview.scroll_dest_on_screen(link[1])
                    return True
                elif link[2] == 'uri':
                    # 普通点击不再直接打开 URI 链接，避免误触。提示用户
                    # 按住 Ctrl 再点击。
                    self._show_ctrl_hint_toast()
                    return True
            # diff 视图：点击命中 AI 改动矩形 → 详情弹窗。链接优先级更高
            # （上面已判），弹窗又优先于放大镜/拖动选择——高亮区域内的点击
            # 语义是"审阅这一处"，误入选择模式反而是意外。
            if self.preview.showing_diff_pdf:
                change = self._diff_change_at(x_offset, y_offset)
                if change is not None:
                    # 点中哪处就把导航器拨到哪处；再把后续处置统一交给
                    # review_diff_change（与右键“查看改动”同一条路径）。
                    self.review_diff_change(change)
                    return True
            else:
                # 无链接、无修饰键的普通左键按下：放大镜开启时进入放大镜
                # 模式（按住显示、松开消失）；关闭时开始拖动选择文字。
                # 链接优先——上面命中链接时绝不激活。state == 0 已保证无
                # Ctrl/Shift 等修饰键。
                if self.preview.use_magnifier:
                    self._begin_magnifier(x_offset, y_offset)
                else:
                    self.preview.begin_text_selection(x_offset, y_offset)
                    # 拖选开始即把键盘焦点收到预览滚动区：复制 / 剪切的快捷键
                    # 控制器挂在 source_view 上，焦点留在编辑器时 Ctrl+C 到不了
                    # 本视图的 CAPTURE 键控制器（它只覆盖焦点在预览内的情况），
                    # 选中的文字就复制不出来。画布自身不可聚焦，焦点落在
                    # ScrollingWidget 的 ScrolledWindow 上，按键经父链冒泡到这里。
                    self.view.content.view.grab_focus()
                    self.view.content.queue_draw()
            return True

        return True

    def on_primary_button_double_press(self, content, data):
        '''双击 PDF 正文 → 跳到源码（与 Ctrl+点击同一条反向同步路径）。

        角标、链接、diff 改动块与框选模式各有自己的单击语义，双击不介入；
        带修饰键的双击也忽略（Ctrl 的第一下已经跳过一次）。'''
        if self.preview.layout is None: return True

        x_offset, y_offset, state = data
        if state != 0 or self.preview.area_select_mode:
            return True
        if (self._annotation_at(x_offset, y_offset) is not None
                or self._diff_badge_at(x_offset, y_offset) is not None
                or self._get_link_at(x_offset, y_offset) is not None):
            return True
        if (self.preview.showing_diff_pdf
                and self._diff_change_at(x_offset, y_offset) is not None):
            return True
        # 页间空隙 / 页边外的双击不跳：Ctrl+点击会夹到最近页，双击是更容易
        # 误触的手势，只在页面上生效。
        if self.preview.page_point_from_doc_offsets(x_offset, y_offset) is None:
            return True

        # 第一下单击触发的块吸附可能已上屏或仍在后台解析，一并撤掉。
        self.preview.cancel_block_snap()
        self.preview.init_backward_sync(x_offset, y_offset)
        return True

    def on_primary_button_release(self, content, data):
        x_offset, y_offset = data[:2]
        if self.preview.area_drag is not None:
            return self._finish_area_gesture(x_offset, y_offset)
        if self.preview.area_select_mode:
            return True
        # 角标从按下到松开都只消费；否则松手可能结束上一次文字选区，
        # 或在旧选区上触发块吸附，破坏「角标无 PDF 操作」的约定。
        if self._annotation_at(x_offset, y_offset) is not None:
            return True
        if self._diff_badge_at(x_offset, y_offset) is not None:
            return True

        # 无论何种状态松开都结束放大镜：即使因边界条件未激活也是无害 no-op。
        if self._magnifier_active:
            self._end_magnifier()
            # 按住期间跳过了悬停检测（光标固定 zoom-in）；松开后立即恢复
            # 链接 / 默认光标，否则要等下一次 motion 才会更新。
            self._current_cursor = None
            self.update_cursor()
        # 结束拖动选择：提取文本写入主选择，高亮保留在屏幕上（与 Evince
        # 一致），Ctrl+C 可复制到剪贴板。无拖动的单击 → 块吸附。
        if self.preview.text_selection is not None:
            was_selecting = getattr(self.preview, 'text_selection_dragging', False)
            if was_selecting:
                # release 的坐标是最新的 canvas 坐标；补上最后一次 motion
                # 尚未处理的尾部位移，再判断是否达到拖动阈值。
                self._update_active_text_selection(
                    force=True, release_pos=(x_offset, y_offset))
            anchor = self.preview.text_selection['anchor']
            head = self.preview.text_selection['head']
            dragged = (abs(head[0] - anchor[0]) >= 3
                       or abs(head[1] - anchor[1]) >= 3)
            if dragged:
                self.preview.finish_text_selection()
            else:
                self.preview.clear_text_selection()
                self.preview.snap_block_at(head[0], head[1])
            if was_selecting:
                # 拖动中跳过了悬停检测；松开后立即恢复链接/默认光标。
                self.update_cursor()
            self.view.content.queue_draw()

    def on_primary_button_cancel(self, content):
        '''手势被抢占时丢弃未完成的区域，不把取消当成一次框选结果。'''
        if self.preview.area_drag is None:
            return
        self._stop_area_auto_scroll()
        cancel_pending = getattr(self, '_cancel_area_pending_update', None)
        if callable(cancel_pending):
            cancel_pending()
        self.preview.cancel_area_drag()
        self._current_cursor = None
        self.update_cursor()
        self.view.content.queue_draw()

    # ---- 放大镜 ----

    def _begin_magnifier(self, doc_x, doc_y):
        '''在文档坐标 (doc_x, doc_y) 处激活放大镜并立即请求首帧渲染。'''
        layout = self.preview.layout
        if layout == None or self.preview.poppler_document == None:
            return
        window_width = self.view.content.width
        data = layout.get_page_number_and_offsets_by_document_offsets(doc_x, doc_y, window_width)
        if data == None:
            # 按在页间 gap / 页边距 / 画布空白处：无内容可放大，不激活。
            return
        page_number, x_pt, y_pt = data
        self._magnifier_active = True
        # 记住 layout 对象引用：后续更新时校验身份，layout 被重建
        # （缩放 / 重编译 / 旋转）即失效取消，避免用过期几何换算。
        self._magnifier_layout_ref = layout
        self._magnifier_last_update_pos = None
        self._update_magnifier(doc_x=doc_x, doc_y=doc_y, page_data=(page_number, x_pt, y_pt))

    def _cancel_magnifier(self, reason):
        '''End a held lens and invalidate all renderer work belonging to it.

        invalidate_magnifier_requests 同时丢弃页级渲染缓存与在途构建任务
        （缓存可达数十 MB，松开即释放）。'''
        if not self._magnifier_active:
            return False
        self._magnifier_active = False
        self._magnifier_layout_ref = None
        self._magnifier_last_update_pos = None
        self._magnifier_debug_pos = None
        # 撤销挂起的帧更新：否则 tick 会在放大镜已结束后再跑一次
        # （用 getattr：AST 单方法测试的桩对象没有这个属性）。
        tick_id = getattr(self, '_magnifier_tick_id', None)
        if tick_id is not None:
            remove_tick = getattr(getattr(self.view.content, 'content', None),
                                  'remove_tick_callback', None)
            if callable(remove_tick):
                remove_tick(tick_id)
            self._magnifier_tick_id = None
        self.preview.page_renderer.invalidate_magnifier_requests()
        self.view.magnifier.dismiss()
        self.view.content.queue_draw()
        return True

    def _end_magnifier(self):
        '''End the lens after its primary-button gesture finishes.'''
        return self._cancel_magnifier('primary-button-release')

    def _schedule_magnifier_update(self):
        '''把跟手更新合并到下一帧（FrameClock tick）。

        一次刷新周期内可能到达多个 motion / 滚动事件，逐事件做完整更新
        （页面映射 + 裁剪 + Gtk.Fixed.move）既浪费又触发多余的重新分配。
        只挂一个 tick，帧回调里做一次：帧率对齐显示器刷新率，且
        Gtk.Fixed.move 每帧至多一次。'''
        if getattr(self, '_magnifier_tick_id', None) is not None:
            return
        add_tick = getattr(getattr(self.view.content, 'content', None),
                           'add_tick_callback', None)
        if not callable(add_tick):
            # 无 FrameClock 的轻量测试 / 桩对象：退化为同步更新。
            self._update_magnifier()
            return
        self._magnifier_tick_id = add_tick(self._magnifier_frame_tick)

    def _magnifier_frame_tick(self, drawing_area, frame_clock):
        '''每帧最多消费一次最新光标位置；返回 False 自动注销 tick。'''
        self._magnifier_tick_id = None
        if not self._magnifier_active:
            return False
        # 帧合并已把更新频率对齐刷新率，不再叠加 1/60s 时间节流（它会把
        # 120/144Hz 屏压回 60fps）；最小位移阈值仍然生效。
        self._update_magnifier(throttle=False)
        return False

    def _update_magnifier(self, doc_x=None, doc_y=None, page_data=None,
                          force=False, throttle=True):
        '''跟手主循环入口：换算光标文档坐标 → 同步裁剪镜面 → 定位浮窗。

        doc_x / doc_y 为 None 时从 content.cursor_* + scrolling_offset 现算
        （motion / 滚动路径）；两者须成对提供——press 路径同时传
        doc_x / doc_y 与 page_data（调用方已做好页面映射），缺一会因局部
        变量未绑定在按下瞬间抛 UnboundLocalError。

        force=True 跳过节流：页级缓存构建完成的通知路径用，确保清晰帧
        立即替换软帧（此时光标可能没动，常规节流会把裁剪跳过）。
        throttle=False 关闭时间节流：帧合并路径已把频率对齐刷新率。'''
        # 同步更新已覆盖挂起的帧更新：撤销它，避免同一帧重复裁剪。
        # （_magnifier_frame_tick 进入时已把 id 清空，不会自我撤销。）
        tick_id = getattr(self, '_magnifier_tick_id', None)
        if tick_id is not None:
            remove_tick = getattr(getattr(self.view.content, 'content', None),
                                  'remove_tick_callback', None)
            if callable(remove_tick):
                remove_tick(tick_id)
            self._magnifier_tick_id = None

        content = self.view.content
        layout = self.preview.layout
        if not self._magnifier_active or layout == None:
            return
        if layout is not self._magnifier_layout_ref or self.preview.poppler_document == None:
            self._end_magnifier()
            return

        if doc_x is None or doc_y is None:
            cursor_x = content.cursor_x
            cursor_y = content.cursor_y
            if cursor_x == None or cursor_y == None:
                # 光标离开视口（leave 事件）：隐藏浮窗但保持激活，
                # 重新进入后自动恢复。
                self.view.magnifier.dismiss()
                return
            doc_x = content.scrolling_offset_x + cursor_x
            doc_y = content.scrolling_offset_y + cursor_y

        window_width = content.width
        if page_data is None:
            page_data = layout.get_page_number_and_offsets_by_document_offsets(doc_x, doc_y, window_width)
        if page_data == None:
            # 光标移到页间 gap / 边距：无页面内容，隐藏浮窗。
            self.view.magnifier.dismiss()
            return

        page_number, x_pt, y_pt = page_data
        params = compute_magnifier_params(self._MAGNIFIER_DIAMETER, layout.hidpi_factor, layout.scale_factor)

        now = time.monotonic()
        pos = (doc_x, doc_y)
        last_pos = self._magnifier_last_update_pos
        moved = last_pos is None or abs(pos[0] - last_pos[0]) >= self._MAGNIFIER_MIN_MOVE_PX or abs(pos[1] - last_pos[1]) >= self._MAGNIFIER_MIN_MOVE_PX
        if force or (moved and (not throttle
                                or now - self._magnifier_last_update_time
                                >= self._MAGNIFIER_MIN_INTERVAL_S)):
            # 同步裁剪：瓦片命中 → 清晰帧；未就绪/漂出瓦片 → 整页纹理放大
            # 软帧（与屏幕显示同一张图，位置与倍率均正确）。内容与光标严格
            # 一致，不再有异步结果的 stale 丢弃竞态；瓦片构建任务由 renderer
            # 按锚点覆盖关系去重入队。
            surface = self.preview.page_renderer.get_magnifier_surface(
                page_number, x_pt, y_pt,
                self._MAGNIFIER_DIAMETER,
                layout.hidpi_factor, params['density'], self.preview.rotation,
                self._magnifier_colors(), self.preview.pdf_version,
                layout.scale_factor)
            if surface is not None:
                self.view.magnifier.set_magnified_surface(surface)
            self._magnifier_last_update_time = now
            self._magnifier_last_update_pos = pos
            if _MAGNIFIER_DEBUG:
                # 反算回画布坐标：该点若与光标尖不重合，偏差在输入/
                # 映射段（渲染之前）；重合而镜内内容仍偏，则在裁剪/
                # 浮窗显示段。presenter 在页面绘制之后画双标记：
                # 红点=反算点（映射+几何），蓝点=原始输入 doc 坐标。
                back = self.preview.original_to_canvas(page_number, x_pt, y_pt)
                self._magnifier_debug_pos = {
                    'back': back,
                    'input': (doc_x, doc_y),
                }
                self.view.content.queue_draw()
                print('[magnifier] cursor_doc=({:.1f},{:.1f}) page={} pt=({:.2f},{:.2f}) density={:.1f} back_to_canvas={}'.format(
                    doc_x, doc_y, page_number, x_pt, y_pt, params['density'], back),
                    file=sys.stderr)

        viewport_w = max(content.width, 1)
        viewport_h = max(content.height, 1)
        place_x, place_y = compute_magnifier_placement(
            doc_x, doc_y, self._MAGNIFIER_DIAMETER,
            content.scrolling_offset_x, content.scrolling_offset_y,
            viewport_w, viewport_h)
        self.view.magnifier.present_at(place_x, place_y)
        if _MAGNIFIER_DEBUG:
            alloc = self.view.magnifier.get_allocation()
            print('[magnifier] place=({:.1f},{:.1f}) alloc=x{}+{} y{}+{} w{} h{} viewscale={} layouthidpi={} zoom={}'.format(
                place_x, place_y,
                alloc.x, self.view.magnifier.get_margin_start(),
                alloc.y, self.view.magnifier.get_margin_top(),
                alloc.width, alloc.height,
                self.view.get_scale_factor(), layout.hidpi_factor,
                self.preview.zoom_manager.get_zoom_level()),
                file=sys.stderr)

    def _magnifier_colors(self):
        '''放大镜渲染的反色主题色，与 update_rendered_pages 的取色逻辑一致。'''
        if self.preview.recolor_pdf:
            return (ColorManager.get_ui_color('view_fg_color'), ColorManager.get_ui_color('view_bg_color'))
        return None

    def on_magnifier_result_ready(self, renderer):
        '''渲染线程通知页级缓存构建完成：排空队列并强制重裁剪，按当前
        光标位置产出清晰帧替换软帧。未激活时仅消费通知（缓存已在取消
        路径经 invalidate 清空，重建由下次激活触发）。'''
        has_cache = False
        q = self.preview.page_renderer.magnified_pages_queue
        try:
            while True:
                if q.get_nowait().get('kind') == 'magnifier_cache':
                    has_cache = True
        except queue.Empty:
            pass
        if _MAGNIFIER_DEBUG and has_cache:
            print('[magnifier] page cache ready, re-crop', file=sys.stderr)
        if has_cache and self._magnifier_active:
            self._update_magnifier(force=True)

    def _show_ctrl_hint_toast(self):
        '''普通点击 URI 链接时，提醒用户需按住 Ctrl 才打开。

        读到提示之前用户往往已经连点了两三下，节流避免一句提示排队弹好几遍。
        '''
        toast.show(_('Hold Ctrl and Click to Open This Link'), timeout=3)
        return False

    def open_link(self, link):
        if link is None: return
        if link[2] == 'goto':
            self.preview.scroll_dest_on_screen(link[1])
            return
        if link[2] == 'uri':
            url = link[1]
            # 安全：拦截可能执行脚本的 scheme（javascript: / vbscript:
            # / data:），并要求用户确认后再打开本地文件（file://），
            # 防止恶意 PDF 在用户不知情下运行脚本或访问本机文件。
            scheme = ''
            try:
                scheme = (GLib.uri_parse_scheme(url) or '').lower()
            except Exception:
                scheme = ''
            if scheme in ('javascript', 'vbscript', 'data'):
                self._show_blocked_link_toast()
                return
            if scheme == 'file':
                self._confirm_open_file(url)
                return
            # 其它（http(s) / mailto / ftp 等）在后台线程打开，避免
            # 阻塞 GTK 主线程；失败时在主线程弹 toast。
            def _open_url():
                try:
                    webbrowser.open_new_tab(url)
                except Exception:
                    GLib.idle_add(self._show_url_error_toast)
            threading.Thread(target=_open_url, daemon=True).start()

    def _show_url_error_toast(self):
        '''在主线程显示「无法打开链接」toast。

        webbrowser.open_new_tab 在后台线程中调用；失败时通过 GLib.idle_add
        切回主线程显示 toast（GTK 控件非线程安全，不能从后台线程操作）。
        '''
        toast.show(_('Could not open link'), timeout=5)
        return False

    def _show_blocked_link_toast(self):
        '''在主线程显示「链接被拦截」toast（危险 scheme）。'''
        toast.show(_('Link blocked: this link type is unsafe'), timeout=5)
        return False

    def _confirm_open_file(self, uri):
        '''打开本地文件（file://）前先征得用户同意。'''
        dialog = Adw.AlertDialog(
            heading=_('Open Local File From This PDF?'),
            body=_('This link points to a file on your computer:\n\n{uri}').format(uri=uri))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('open', _('Open'))
        dialog.set_response_appearance('open', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        # 把 uri 作为 user_data 传给回调。
        dialog.choose(main_window, None, self._on_open_file_response, uri)

    def _on_open_file_response(self, dialog, result, uri):
        try:
            dialog.choose_finish(result)
        except Exception:
            return
        if dialog.get_response() == 'open':
            def _open_url():
                try:
                    webbrowser.open_new_tab(uri)
                except Exception:
                    GLib.idle_add(self._show_url_error_toast)
            threading.Thread(target=_open_url, daemon=True).start()

    # ── 键盘导航 ──────────────────────────────────────────────

    def on_key_pressed(self, controller, keyval, keycode, state):
        '''支持标准 PDF 阅读器键盘快捷键：
        PgDn / Space — 下翻一页视口
        PgUp         — 上翻一页视口
        Home         — 跳到首页
        End          — 跳到末页
        ↑ / ↓        — 微调滚动（50px）
        跳转到指定页面走可配置键 pdf_goto_page（默认未绑定，见偏好设置）。
        '''
        # 锚在本视图里的弹层（Find in PDF 搜索框、PDF 批注输入框）是视图的
        # 后代控件，它们的按键也会从这里 CAPTURE 经过；焦点在文本输入上时
        # 整组阅读器快捷键（Space/PgDn/Home/End/方向键/Esc）必须让给输入框，
        # 否则组字选词时按空格/方向键会滚动或翻页（gtk-pitfalls §4.11）。
        root_getter = getattr(self.view, 'get_root', None)
        if callable(root_getter):
            root = root_getter()
            widget = root.get_focus() if root is not None else None
            while widget is not None:
                if isinstance(widget, (Gtk.Editable, Gtk.TextView)):
                    return False
                if widget is self.view:
                    break
                widget = widget.get_parent()
        if keyval == Gdk.KEY_Escape:
            if self.preview.area_select_mode:
                # Esc 直接取消选中框选工具，同时丢弃未完成手势与已完成区域。
                self._stop_area_auto_scroll()
                self.preview.set_area_select_mode(False)
                self._current_cursor = None
                self.update_cursor()
                return True
            if self.preview.area_drag is not None:
                self._stop_area_auto_scroll()
                self.preview.cancel_area_drag()
                self._current_cursor = None
                self.update_cursor()
                return True
            if self.preview.area_selection is not None:
                self.preview.clear_completed_area()
                self._current_cursor = None
                self.update_cursor()
                return True
            if self.preview.use_magnifier:
                # Esc 取消激活放大镜工具（与工具栏开关同一份偏好），
                # 设置变更回调会同时取消按住中的放大镜并恢复光标。
                settings = getattr(getattr(self.preview, 'document', None), 'settings', None)
                if settings is not None:
                    settings.set_value('preferences', 'use_magnifier', False)
                    return True
            if self._magnifier_active:
                self._cancel_magnifier('escape')
                return True
            if self.preview.text_selection is not None:
                self.preview.clear_text_selection()
                return True
        if self.preview.layout == None or self.preview.poppler_document == None:
            return False

        ctrl = (state & Gdk.ModifierType.CONTROL_MASK) != 0

        # Ctrl+C — 把选中文本复制到剪贴板（松开鼠标时已写入主选择）。
        if (ctrl and keyval in (Gdk.KEY_c, Gdk.KEY_C)
                and self.preview.copy_selected_text()):
            return True

        # 跳转到页面：读可配置键 pdf_goto_page。此前硬编码 Ctrl+G，而 Ctrl+G
        # 是 find_next 的 application accel，app accel 先于本控制器命中，
        # 编辑器的「查找下一个」会把这次按键吃掉——跳页从未真正可用。
        if self._matches_goto_page_shortcut(keyval, state):
            self._show_goto_page_dialog()
            return True

        # 以下快捷键不含 Ctrl
        if ctrl:
            return False

        content = self.view.content
        cur_y = content.scrolling_offset_y
        viewport_h = content.height
        layout = self.preview.layout
        # 快捷键 PageUp/PageDown/Home/End 是按视口比例滚动（0.9 * 视口高），
        # 不依赖单页尺寸；per-page 不影响。
        total_h = layout.canvas_height
        max_y = max(total_h - viewport_h, 0)

        steps = {
            Gdk.KEY_Page_Down: 0.9 * viewport_h, Gdk.KEY_space: 0.9 * viewport_h,
            Gdk.KEY_KP_Space: 0.9 * viewport_h,
            Gdk.KEY_Page_Up: -0.9 * viewport_h, Gdk.KEY_KP_Page_Up: -0.9 * viewport_h,
            Gdk.KEY_Down: 50, Gdk.KEY_KP_Down: 50,
            Gdk.KEY_Up: -50, Gdk.KEY_KP_Up: -50,
        }
        if (keyval in steps
                and self.single_page_scrolling.scroll_or_turn(steps[keyval])):
            return True

        if keyval in (Gdk.KEY_Page_Down, Gdk.KEY_space, Gdk.KEY_KP_Space):
            new_y = min(cur_y + viewport_h * 0.9, max_y)
            self.preview.scroll_to_position(content.scrolling_offset_x, new_y)
            return True

        if keyval in (Gdk.KEY_Page_Up, Gdk.KEY_KP_Page_Up):
            new_y = max(cur_y - viewport_h * 0.9, 0)
            self.preview.scroll_to_position(content.scrolling_offset_x, new_y)
            return True

        if keyval in (Gdk.KEY_Home, Gdk.KEY_KP_Home):
            self.preview.scroll_to_position(content.scrolling_offset_x, 0)
            return True

        if keyval in (Gdk.KEY_End, Gdk.KEY_KP_End):
            self.preview.scroll_to_position(content.scrolling_offset_x, max_y)
            return True

        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            new_y = min(cur_y + 50, max_y)
            self.preview.scroll_to_position(content.scrolling_offset_x, new_y)
            return True

        if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
            new_y = max(cur_y - 50, 0)
            self.preview.scroll_to_position(content.scrolling_offset_x, new_y)
            return True

        return False

    def _matches_goto_page_shortcut(self, keyval, state):
        '''当前按键是否命中设置里的 pdf_goto_page；未绑定则恒 False。

        解析结果按原始串缓存，偏好页改键后串一变就重新解析，因此不必监听
        settings_changed（预览控件也没有生命周期保证能收到）。
        '''
        settings = ServiceLocator.get_settings()
        shortcuts = settings.get_value('keyboard_shortcuts', None)
        if shortcuts is None:
            shortcuts = settings.defaults['keyboard_shortcuts']
        accelerator = shortcuts.get('pdf_goto_page', '')
        if accelerator != self._goto_page_accel:
            self._goto_page_accel = accelerator
            if accelerator:
                _ok, parsed_keyval, parsed_mods = Gtk.accelerator_parse(accelerator)
                self._goto_page_trigger = (parsed_keyval, parsed_mods)
            else:
                self._goto_page_trigger = (0, 0)
        want_keyval, want_mods = self._goto_page_trigger
        if not want_keyval:
            return False
        return (keyval == want_keyval
                and (state & Gtk.accelerator_get_default_mod_mask()) == want_mods)

    def _show_goto_page_dialog(self):
        '''弹出"跳转到页面"对话框。'''
        n_pages = self.preview.poppler_document.get_n_pages()
        if n_pages < 2:
            return
        main_window = ServiceLocator.get_main_window()
        dialog = GoToPageDialog(main_window)
        dialog.run(n_pages, self._goto_page)

    def _goto_page(self, page_number):
        '''跳转到指定页面（1-based）。'''
        layout = self.preview.layout
        if layout == None:
            return
        content = self.view.content
        # per-page：第 N 页顶部在 page_y_starts[N-1]（已含 vertical_padding）。
        y = layout.get_page_scroll_top(page_number - 1)
        if y is None:
            return
        self.preview.scroll_to_position(content.scrolling_offset_x, y)


