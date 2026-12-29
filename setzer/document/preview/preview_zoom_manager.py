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

from setzer.helpers.observable import Observable
from setzer.app.service_locator import ServiceLocator


class PreviewZoomManager(Observable):

    def __init__(self, preview, view):
        Observable.__init__(self)
        self.preview = preview
        self.view = view

        self.zoom_level_fit_to_width = None
        self.zoom_level_fit_to_text_width = None
        self.zoom_level_fit_to_height = None
        self.zoom_level = None
        self.zoom_set = False
        # “fit to text width 后水平居中文字”的目标滚动位置(详见
        # _apply_center_text_horizontally：缩放后先把 hadjustment 上界设为已知的新
        # 画布宽度，再同步设好滚动位置，首帧即居中，无闪烁也无需手动滚动)。
        self._center_text_target_x = None
        # 递归保护：update_dynamic_zoom_levels 内部可能调用
        # set_zoom_fit_to_width_auto_offset → set_zoom_level → update_dynamic_zoom_levels，
        # 此标志防止递归调用导致多余的布局重建。
        self._in_update_dynamic_levels = False
        # 缩放停靠点缓存：on_zoom_request 原每次 Ctrl+滚轮都重建 3 元素列表
        # + `in` 线性扫描。fit_to_* 级别仅在 update_dynamic_zoom_levels 后变化，
        # 故在那里缓存为 tuple，on_zoom_request 直接读取，tuple 的 `in` 也快于 list。
        self._stopping_points = ()
        # 当前缩放模式：'fit_to_width' / 'fit_to_text_width' / 'fit_to_height' /
        # 'manual'。重启/重编译/缩放窗口后据此重新推导级别，并在 fit_to_text_width
        # 时重新水平居中，使“文字居中”这一偏好可持久化且始终正确。
        self._zoom_mode = ServiceLocator.get_settings().get_value('preferences', 'preview_zoom')
        # 文档状态恢复时暂存的滚动位置 (x, y, mode)，待首帧布局就绪后在
        # on_layout_changed 中一次性应用：fit_to_text_width 仅恢复 y（x 由居中决定），
        # 其余模式同时恢复 x/y。
        self._restore_pending = None
        # 精确滚动位置不可用时的页码兜底（PDF 被重建、mtime 已变）：布局就绪后
        # 跳到该页顶部。与 _restore_pending 互斥，前者优先。
        self._restore_page_pending = None
        self.preview.connect('layout_changed', self.on_layout_changed)

    @property
    def zoom_mode(self):
        return self._zoom_mode

    @zoom_mode.setter
    def zoom_mode(self, mode):
        if mode == self._zoom_mode:
            return
        self._zoom_mode = mode
        # 单独通知模式变化：新 fit 级别恰好等于当前级别时，set_zoom_level 会
        # 提前返回而不发 zoom_level_changed，仅靠该信号会漏掉这类模式切换
        # （工具栏按钮的按下态因此不会刷新）。
        self.add_change_code('zoom_mode_changed')

    def update_dynamic_zoom_levels(self):
        if self.preview.layout == None: return
        if self.view.get_allocated_width() < 300: return

        self._in_update_dynamic_levels = True
        try:
            self.update_fit_to_width()
            self.update_fit_to_text_width()
            self.update_fit_to_height()

            # 依据当前缩放模式重新推导级别并（必要时）居中。fit 模式因此能在
            # 布局就绪后（首次绘制、重编译、缩放窗口）始终保持正确，重启也能恢复；
            # 手动模式（'manual'）的级别保持用户设定的绝对值，不被覆盖。
            if self.zoom_mode == 'fit_to_text_width':
                self.set_zoom_fit_to_text_width()
            elif self.zoom_mode == 'fit_to_height':
                self.set_zoom_fit_to_height()
            elif self.zoom_mode == 'fit_to_width':
                self.set_zoom_fit_to_width_auto_offset()
            else:
                # 手动模式：级别已由 set_zoom_level 设好，绝不能在此覆盖
                # （否则首次 set_zoom_level 时 zoom_set 仍为 False，会误调用
                # set_zoom_fit_to_width 把 'manual' 模式冲回 'fit_to_width'）。
                pass

            if not self.zoom_set:
                self.zoom_set = True

            # fit_to_* 级别此刻已最终确定，缓存停靠点供 on_zoom_request 读取。
            self._stopping_points = tuple(
                lvl for lvl in (self.zoom_level_fit_to_width, self.zoom_level_fit_to_text_width, self.zoom_level_fit_to_height)
                if lvl is not None
            )
        finally:
            self._in_update_dynamic_levels = False

    def update_fit_to_width(self):
        # 与绘制端同基准：页面 margin 用视口宽（content.width）计算，且
        # ScrolledWindow 的 page_size 也是它。不要改用 allocated_width：
        # 滚动条等差异会让页面宽度与视口不一致。
        self.zoom_level_fit_to_width = self.view.get_viewport_width() / (self.preview.page_width * self.preview.layout.hidpi_factor)

    def update_fit_to_text_width(self):
        self.zoom_level_fit_to_text_width = self.zoom_level_fit_to_width * (self.preview.page_width / (self.preview.page_width - 2 * self.preview.vertical_margin))

    def update_fit_to_height(self):
        self.zoom_level_fit_to_height = (self.view.stack.get_allocated_height() + self.preview.layout.border_width) / (self.preview.page_height * self.preview.layout.hidpi_factor)

    def set_zoom_fit_to_height(self):
        self.zoom_mode = 'fit_to_height'
        self.set_zoom_level_auto_offset(self.zoom_level_fit_to_height)

    def set_zoom_fit_to_text_width(self):
        self.zoom_mode = 'fit_to_text_width'
        if self.zoom_level_fit_to_text_width != None:
            self.set_zoom_level_auto_offset(self.zoom_level_fit_to_text_width)
        else:
            self.set_zoom_level_auto_offset(1.0)
            self.zoom_set = False
        # 居中需在 ScrolledWindow 完成尺寸分配（hadjustment 上界更新到新画布宽度）
        # 之后进行，故 center_text_horizontally 内部先把上界设为已知的新画布宽度再
        # 同步滚动，首帧即居中，无闪烁也无需手动滚动。
        self.center_text_horizontally()

    def on_layout_changed(self, *args):
        '''布局（重）建立后，按缩放模式恢复正确的显示。

        - fit_to_text_width：把文字区域水平居中（依赖视口宽度，故每次 relayout
          都需重算，否则重启/重编译/缩放窗口后会偏左）。
        - 其余模式：不额外处理（fit_to_width/fit_to_height 的页面本身已居中）。
        最后，若文档状态恢复时暂存了滚动位置（_restore_pending），一次性应用之：
        fit_to_text_width 仅恢复垂直位置（水平由居中决定），其余模式同时恢复
        水平/垂直位置。'''
        if self.preview.layout is None:
            return
        if self.zoom_mode == 'fit_to_text_width':
            self.center_text_horizontally()
        if self._restore_pending is not None:
            x, y, mode = self._restore_pending
            self._restore_pending = None
            self._restore_page_pending = None
            content = self.view.content
            # 画布尺寸由 PreviewPresenter 以 content width/height 的"尺寸请求"
            # 设置，下一次分配才反映到 ScrolledWindow 的 adjustment 上界；此刻
            # 直接 set_value 会被旧上界（启动首帧为 0）钳成 0，恢复位置因此丢失
            # 且 pending 已清空。先按已知画布尺寸抬高上界再滚动（与
            # PreviewController._restore_viewport_anchor 同一做法）。
            content.adjustment_y.set_upper(
                max(self.preview.layout.canvas_height,
                    content.adjustment_y.get_upper()))
            if mode == 'fit_to_text_width':
                # 水平已居中，仅恢复垂直滚动位置。
                self.preview.scroll_to_position(content.scrolling_offset_x, y)
            else:
                content.adjustment_x.set_upper(
                    max(self.preview.layout.canvas_width,
                        content.adjustment_x.get_upper()))
                self.preview.scroll_to_position(x, y)
        elif self._restore_page_pending is not None:
            page = self._restore_page_pending
            self._restore_page_pending = None
            page_top = self.preview.layout.get_page_scroll_top(max(0, int(page) - 1))
            if page_top is not None:
                content = self.view.content
                # 同上：页码跳转也依赖画布高度，先抬高上界避免被钳到 0。
                content.adjustment_y.set_upper(
                    max(self.preview.layout.canvas_height,
                        content.adjustment_y.get_upper()))
                self.preview.scroll_to_position(
                    content.scrolling_offset_x, page_top)

    def center_text_horizontally(self):
        '''把 PDF 预览的水平滚动偏移居中到文字内容（页面）中心。

        绘制时页面左边缘位于画布 canvas_x = horizontal_margin，文字内容左右各
        内缩 vertical_margin（PDF 点数），左右页边距对称，故文字中心 == 页面中心。
        缩放使文字内容宽度恰好铺满可视视口时，居中文字 == 居中页面。'''
        layout = self.preview.layout
        if layout is None or self.zoom_level is None:
            return

        # 用实际可视视口宽度（而非外层盒子宽度）计算。绘制时 page 左边界
        # 正是按该视口宽度求出的 margin，两者一致才能保证文字区域真正
        # 水平居中，而非偏左/偏右若干像素。
        viewport_width = self.view.content.adjustment_x.get_page_size()
        if viewport_width <= 0:
            viewport_width = self.view.get_allocated_width()
        margin = layout.get_horizontal_margin(viewport_width)
        # 文字在 page 内左右对称（vertical_margin 同时作用于两侧），故 page 中心
        # 即文字中心。把该中心对齐到视口中心即完成居中。
        page_center = margin + layout.page_width / 2
        target_x = max(page_center - viewport_width / 2, 0)

        self._center_text_target_x = target_x
        self._apply_center_text_horizontally()

    def _apply_center_text_horizontally(self):
        if self._center_text_target_x is None:
            return
        adj = self.view.content.adjustment_x
        # 缩放已改变画布宽度，但 ScrolledWindow 的 hadjustment 上界要等布局阶段
        # 重新分配后才更新。若此刻直接设滚动值，会被旧上界钳制（表现为"只缩放不
        # 居中"，或需手动滚动一下 'changed' 才补上）。此处先把上界设为已知的新
        # 画布宽度（与即将到来的布局结果一致），滚动值便不再被钳制；随后布局时
        # ScrolledWindow 也会把它设成同一个值，无冲突。整个过程同步完成，首帧即
        # 居中，既不闪烁也无需再滚动。
        new_upper = max(self.preview.layout.canvas_width, adj.get_upper())
        adj.set_upper(new_upper)
        max_scroll = max(new_upper - adj.get_page_size(), 0)
        target = min(self._center_text_target_x, max_scroll)
        self._center_text_target_x = None
        self.preview.scroll_to_position(target, self.view.content.scrolling_offset_y)

    def set_zoom_fit_to_width(self):
        self.zoom_mode = 'fit_to_width'
        if self.zoom_level_fit_to_width != None:
            self.set_zoom_level(self.zoom_level_fit_to_width)
        else:
            self.set_zoom_level(1.0)
            self.zoom_set = False

    def set_zoom_fit_to_width_auto_offset(self):
        self.zoom_mode = 'fit_to_width'
        if self.zoom_level_fit_to_width != None:
            zoom_level = self.zoom_level_fit_to_width
        else:
            zoom_level = 1.0
            self.zoom_set = False
        self.set_zoom_level_auto_offset(zoom_level)

    def zoom_in(self):
        # 缩放档位是手动缩放，脱离任何 fit 模式。
        self.zoom_mode = 'manual'
        current = self.zoom_level
        if current is None:
            self.set_zoom_level_auto_offset(min(self.get_list_of_zoom_levels()))
            return
        larger = [level for level in self.get_list_of_zoom_levels() if level > current]
        if not larger:
            # 已在最大档：不再静默无效缩放，给上层一个机会提示用户。
            self.add_change_code('zoom_clamped', 'in')
            return
        self.set_zoom_level_auto_offset(min(larger))

    def zoom_out(self):
        # 缩放档位是手动缩放，脱离任何 fit 模式。
        self.zoom_mode = 'manual'
        current = self.zoom_level
        if current is None:
            return
        smaller = [level for level in self.get_list_of_zoom_levels() if level < current]
        if not smaller:
            # 已在最小档：不再静默无效缩放，给上层一个机会提示用户。
            self.add_change_code('zoom_clamped', 'out')
            return
        self.set_zoom_level_auto_offset(max(smaller))

    def get_list_of_zoom_levels(self):
        zoom_levels = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0, 4.0]
        if self.zoom_level_fit_to_width != None:
            zoom_levels.append(self.zoom_level_fit_to_width)
        if self.zoom_level_fit_to_text_width != None:
            zoom_levels.append(self.zoom_level_fit_to_text_width)
        if self.zoom_level_fit_to_height != None:
            zoom_levels.append(self.zoom_level_fit_to_height)
        return zoom_levels

    def set_zoom_level_auto_offset(self, zoom_level):
        # 注意：本方法不再自行设置 zoom_mode。它既被 fit 设置器
        # （set_zoom_fit_to_*）复用以保持“fit 模式”不变，也被真正的手动缩放
        # 入口（zoom_in / zoom_out / popover 选百分比）调用。手动语义由那些
        # 调用方负责设置 zoom_mode = 'manual'，否则 fit 模式会被错误地冲掉。
        layout = self.preview.layout
        if layout == None or self.zoom_level == None:
            # 首次设置缩放（zoom_level 仍为 None）或布局尚未建立时，
            # 无法计算偏移量，直接设置级别即可。
            self.set_zoom_level(zoom_level)
            return
        # 恢复流程中 set_zoom_level 会触发 layout_changed，由 on_layout_changed
        # 消费 pending 并恢复保存的位置；此时末尾按"恢复前的偏移"算出的相对
        # 偏移必须跳过，否则会把刚恢复的位置冲掉（启动恢复时该偏移恒为 0），
        # 与 _restore_preview_state 对页码 pending 的补挂逻辑目标一致。
        restoring = (self._restore_pending is not None
                     or self._restore_page_pending is not None)
        factor = zoom_level / self.zoom_level

        x = factor * self.view.content.scrolling_offset_x + (factor - 1) * self.view.content.width / 2
        # per-page：用 layout 找当前页（0-based），用于"已滚过的页数"项。
        prev_pages = max(0, layout.get_page_by_offset(self.view.content.scrolling_offset_y) - 1)
        y = (1 - factor) * prev_pages * layout.page_gap + factor * self.view.content.scrolling_offset_y

        offset_y = self.view.content.scrolling_offset_y
        self.set_zoom_level(zoom_level)
        if not restoring:
            y = self.preview.get_zoomed_offset(layout, offset_y, 0, y)
            self.preview.scroll_to_position(x, y)

    def set_zoom_level(self, level):
        if level == None: return
        if level == self.zoom_level: return
        if level > 4.0: level = 4.0
        if level < 0.25: level = 0.25

        self.zoom_level = level

        previous_layout = self.preview.layout
        self.preview.layout = self.preview.layouter.create_layout()
        self.preview.keep_single_page(previous_layout)
        self.preview.add_change_code('layout_changed')
        # 仅在非递归调用时更新动态缩放级别——update_dynamic_zoom_levels
        # 内部可能调用 set_zoom_fit_to_width_auto_offset → set_zoom_level，
        # 递归调用会导致多余的布局重建。递归路径中的 set_zoom_level 仍会
        # 设置 zoom_level + 创建 layout，只是跳过再次 update_dynamic。
        if not self._in_update_dynamic_levels:
            self.update_dynamic_zoom_levels()

        self.zoom_set = True
        self.add_change_code('zoom_level_changed')

    def get_zoom_level(self):
        return self.zoom_level

    def rebuild_layout(self):
        '''按当前缩放重建布局，仅刷新几何（页边距 / 画布尺寸），不改缩放。

        视口宽度变化但 fit 级别恰好不变时（手动缩放、适应页高），
        update_dynamic_zoom_levels 不会经过 set_zoom_level，布局里仍是旧
        视口算出的水平边距与画布宽度，页面会横向偏移甚至被裁掉。'''
        if self.preview.layout is None:
            return
        previous_layout = self.preview.layout
        layout = self.preview.layouter.create_layout()
        if layout is None:
            return
        self.preview.layout = layout
        self.preview.keep_single_page(previous_layout)
        self.preview.add_change_code('layout_changed')


