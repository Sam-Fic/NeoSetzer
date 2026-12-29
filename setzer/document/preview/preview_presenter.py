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
from gi.repository import Gdk, Gtk, GLib
import cairo

import os
import os.path
import math
import tempfile

from setzer.app.color_manager import ColorManager
from setzer.helpers import animation_prefs
from setzer.helpers import toast as toast_helpers
from setzer.document.preview import annotation_geometry
from setzer.document.preview.preview_limits import (
    DISPLAY_MAX_RASTER_BYTES,
    fit_raster_size,
)


# synctex 正向同步高亮（编辑器 → PDF 预览）的最大 alpha。
# accent_color 全不透明(1.0)叠加 cairo.Operator.MULTIPLY 在白底 PDF 上
# 等于直接铺一块实色 accent，过于浓重——比行高亮还要浓一个量级。
# 0.30 在 MULTIPLY 模式下可见性已经足够定位（同时仍能透过看到下面的文字），
# 浓度大致与编辑器侧 begin/end_match (0.20) / section highlight (0.20)
# 同一量级，符合「比行高亮浓厚一点点」的总体风格。若想再淡/再浓，
# 改这个常量即可。
_SYNCTEX_HIGHLIGHT_MAX_ALPHA = 0.30
# 查找命中高亮：琥珀色半透明填充（warning_color + OVER），与文字选择 /
# SyncTeX 的 accent 区分；当前项用更高不透明度 + 描边单独强调，
# 其余命中保持轻填充。高对比度下整体提高可见强度。
_SEARCH_HIGHLIGHT_ALPHA = 0.22
_SEARCH_CURRENT_HIGHLIGHT_ALPHA = 0.50
_SEARCH_CURRENT_STROKE_ALPHA = 0.95
_SEARCH_HIGHLIGHT_ALPHA_HC = 0.32
_SEARCH_CURRENT_HIGHLIGHT_ALPHA_HC = 0.68
_SEARCH_CURRENT_STROKE_ALPHA_HC = 1.0
# 文字选择 / 块选择：§3.7.2 表中沿用既有基线的透明档。
_SELECTION_HIGHLIGHT_ALPHA = 0.30
_BLOCK_HIGHLIGHT_FILL_ALPHA = 0.25
_BLOCK_HIGHLIGHT_STROKE_ALPHA = 0.80


def _search_highlight_alphas():
    check = getattr(ColorManager, 'is_high_contrast', None)
    if callable(check) and check():
        return (_SEARCH_HIGHLIGHT_ALPHA_HC,
                _SEARCH_CURRENT_HIGHLIGHT_ALPHA_HC,
                _SEARCH_CURRENT_STROKE_ALPHA_HC)
    return (_SEARCH_HIGHLIGHT_ALPHA,
            _SEARCH_CURRENT_HIGHLIGHT_ALPHA,
            _SEARCH_CURRENT_STROKE_ALPHA)

# AI diff 高亮的 per-kind 颜色（diff PDF 视图，compare 的 kind → 语义色名）。
# 配色沿用 papilot / latexdiff 印刷惯例：added 绿、deleted 红，中间态 change
# 用琥珀；moved 是 papilot 的移动蓝——蓝在这里恰恰是对的：moved 与"链接"
# 语义相反（这段话没变，只是换了地方），用蓝把它从"内容变了"的红绿里摘出来。
# 取色走 libadwaita 语义色，高对比度主题与明暗切换自动适配；无主窗口时退回
# 原固定色（_DIFF_KIND_FALLBACK），保证绘制不因取色失败变成黑色。
# fill 给面积感、stroke 勾精确边界；fill alpha 与 synctex 高亮（0.30）同量级，
# 能透出底下文字；高对比度下提高两档（见 _diff_alphas）。
_DIFF_KIND_COLOR_NAMES = {
    'add': 'success_color',
    'del': 'destructive_color',
    'moved': 'accent_color',
    'change': 'warning_color',
}
_DIFF_KIND_FALLBACK = {
    'add': (0.12, 0.55, 0.32),      # #1f8c52
    'del': (0.78, 0.16, 0.22),      # #c72938
    'moved': (0.15, 0.39, 0.79),    # #2563c9
    'change': (0.72, 0.47, 0.12),   # #b7791f
}
_DIFF_FILL_ALPHA = 0.20
_DIFF_STROKE_ALPHA = 0.65
# 高对比度下白纸页面上 20% 填充几乎不可辨，提到可见强度。
_DIFF_FILL_ALPHA_HC = 0.30
_DIFF_STROKE_ALPHA_HC = 0.95


def _diff_kind_rgb(kind):
    '''返回 (r, g, b)：优先主题语义色，无主窗口时用固定色兜底。'''
    if ColorManager.main_window is None:
        return _DIFF_KIND_FALLBACK.get(kind, _DIFF_KIND_FALLBACK['change'])
    name = _DIFF_KIND_COLOR_NAMES.get(kind, 'warning_color')
    rgba = ColorManager.get_ui_color(name)
    return (rgba.red, rgba.green, rgba.blue)


def _diff_alphas():
    '''返回 (fill_alpha, stroke_alpha)，高对比度下提高。'''
    if ColorManager.is_high_contrast():
        return _DIFF_FILL_ALPHA_HC, _DIFF_STROKE_ALPHA_HC
    return _DIFF_FILL_ALPHA, _DIFF_STROKE_ALPHA



class PreviewPresenter(object):

    def __init__(self, preview, page_renderer, view):
        self.preview = preview
        self.page_renderer = page_renderer
        self.view = view

        self.highlight_duration = 1.5
        self.count = 1
        self._fade_loop_id = None
        # 减弱动画模式下取代 tick callback 的一次性清除定时器 id。
        self._fade_timeout_id = None
        self._current_time_factor = 0.0

        self._build_in_progress = False
        self._last_build_result = None

        self.view.drawing_area.set_draw_func(self.draw)


        self.preview.connect('pdf_changed', self.on_pdf_changed)
        self.preview.connect('layout_changed', self.on_layout_changed)
        self.preview.connect('pdf_load_failed', self.on_pdf_load_failed)
        self.preview.connect('external_pdf_state_changed', self.on_external_pdf_state_changed)
        self.preview.connect('diff_state_changed', self.on_diff_state_changed)
        self.preview.connect('diff_view_load_failed', self.on_diff_view_load_failed)
        self.view.set_external_pdf_reload_handler(self.on_external_pdf_reload_requested)
        self.page_renderer.connect('rendered_pages_changed', self.on_rendered_pages_changed)

        # 滚动不重绘优化（ScrollingWidget 不在偏移变化时 queue_draw，GSK 仅平移
        # 纹理）的正确性保障：快照只含最近一次 draw 画过的页，滚动使视口超出
        # 该覆盖范围时必须补一次重绘，否则滚入「已缓存但未画进快照」的区域会
        # 显示空白，只能靠鼠标移动等无关事件碰巧触发重绘才恢复。
        self._drawn_page_range = None
        # 动画期间的合并重绘定时器（纹理到达时不再每帧重画整幅画布）。
        self._anim_redraw_id = None
        self.view.content.connect('scrolling_offset_changed', self.on_scrolling_offset_change)

        # 高亮的 device 空间叠层缓存：page → (surface, key)。
        # 高亮与页面纹理同尺寸同映射（见 _get_highlight_overlay），分数缩放下
        # GSK 对两者的像素对齐/过滤完全一致，消除高亮偏下。文字选择、
        # synctex 正向同步（源码 → PDF 跳转）、块选择各用一份，互不覆盖。
        self._selection_overlay_cache = dict()
        self._synctex_overlay_cache = dict()
        self._search_overlay_cache = dict()
        self._block_overlay_cache = dict()
        self._area_overlay_cache = dict()
        self._diff_overlay_cache = dict()
        # 页面底色+描边与纹理同映射的 device surface 缓存：
        # 尺寸/颜色/旋转签名 → surface。同尺寸页面共享一份，避免整本重复占内存。
        self._page_box_cache = dict()

        # 注册页码徽章按钮的点击回调。徽章现在是真正的 Gtk.Button（在
        # view 的画布 overlay 里），点击 → 滚动到该页顶部。
        self.view.set_page_indicator_click_handler(self._on_page_indicator_clicked)

        build_system = self.preview.document.build_system
        build_system.connect('build_state_change', self.on_build_state_change)
        build_system.connect('build_state', self.on_build_state)

        self.show_blank_slate()

    def _on_page_indicator_clicked(self, page_number_1based):
        '''用户点击页码徽章：把该页滚到视口顶部（保持当前 x 偏移）。

        滚动到 page_y_starts[page-1]（per-page 几何，已含 vertical_padding）。
        不调 set_synctex_rectangles / start_fade_loop 等额外动作——点击是
        单纯的位置跳转，不涉及 synctex。'''
        layout = self.preview.layout
        if layout is None:
            return
        page_top = layout.get_page_scroll_top(page_number_1based - 1)
        if page_top is None:
            return
        content = self.view.content
        self.preview.scroll_to_position(content.scrolling_offset_x, page_top)

    def on_pdf_changed(self, preview):
        self._selection_overlay_cache = dict()
        self._synctex_overlay_cache = dict()
        self._search_overlay_cache = dict()
        self._block_overlay_cache = dict()
        self._area_overlay_cache = dict()
        self._diff_overlay_cache = dict()
        self._page_box_cache = dict()
        if self.preview.poppler_document != None:
            # 成功加载新 PDF 时清除上次的构建失败提示。
            self.view.hide_pdf_load_failed()
            self.page_renderer.activate()
            if getattr(self.preview, 'diff_empty_shown', False):
                # 用户正停在 Diff 档的空状态里（没有基线/还没出结果）：
                # 后台构建不该把他拽到正式 PDF 上。空状态页留着，构建完成
                # 后若真出了结果，set_diff_result 会正常接管。
                self.show_diff_empty()
            else:
                self.show_pdf()
        else:
            # 回到空白状态（无旧 PDF 可回退）时也清除失败提示。
            self.view.hide_pdf_load_failed()
            self.show_blank_slate()        # 文档切换 / PDF 重置:徽章失去意义,取消挂起的 hide 定时器
        # 并立即隐藏(下一帧 draw 不再画徽章)。
        self.view.cancel_page_indicator_timer()
        if self.view.is_page_indicator_visible():
            self.view._hide_page_indicator()

    def on_pdf_load_failed(self, preview):
        # 新 PDF 加载失败，回退到旧 PDF：显示错误图标，弹出 toast 告知用户。
        self.view.show_pdf_load_failed()

    def on_external_pdf_state_changed(self, preview, state):
        self.view.set_external_pdf_state(state)

    def on_diff_state_changed(self, preview):
        '''Diff 结果变化 → 重绘画布；只在 diff 排版失败时弹 toast。

        成功的 diff 更新**不发 toast**：基线里残留 agent 行不代表这一轮是
        agent 改的（人会接着在别处手改），而 diff 结果每次自动构建后都会
        更新，按归属弹 toast 会把人的连续输入打成连环弹窗。未查看的新结果
        由工具栏 Diff 档上常驻的未读圆点表达（见 PreviewPanelPresenter
        ._sync_diff_unread），符合 docs/ui-guidelines.md §7「例行成功不提示」。
        '''
        # 切换 Full / Accepted 或在弹窗里取回/待定时，diff 矩形集合会变；
        # 画布必须立刻重绘，否则在用户碰巧触发下一次 draw（悬停、滚动）前
        # 仍显示上一套外框——切进 Accepted 的第一眼会像“没刷新”。
        self.view.drawing_area.queue_draw()
        result = preview.diff_result
        if result is None:
            self._diff_failed_toast_shown = False
            return
        if result.get('source', 'ai') == 'git':
            # Git 页的「工作区 vs HEAD」：用户主动点击触发，预览自动切到
            # diff 档已是反馈；失败由 Git 页 show_error 报告。这里不弹。
            return
        if result.get('failed'):
            # diff 构建自己编译失败：报告失败，绝不假装成功（papilot 的
            # 原则——失败要么报出来，要么不出结果，不出"截断的成功"）。
            self._show_diff_failed_toast(preview.diff_failure_detail)
        else:
            # 成功结果说明失败链已结束：下一次再失败时重新提醒一次。
            self._diff_failed_toast_shown = False

    def _show_diff_failed_toast(self, detail=''):
        '''diff 排版失败的唯一 toast 反馈（结果失败与 PDF 加载失败共用）。

        一条失败链只弹一次：自动 compare 在失败期间每轮都会送回 failed 结果
        （且 detail 可能随行号变化），只靠时间节流会每隔几秒重弹。这里用
        标志位锁到 diff 成功/清空为止；详情交给 Diff 空状态的持久原因文本，
        toast 只给一句短文案和 Details 入口，不再拼 200 字符的 TeX 日志。
        '''
        if getattr(self, '_diff_failed_toast_shown', False):
            return
        message = _('Failed to typeset the diff; the document may have errors')
        shown = toast_helpers.show(
            message,
            timeout=5, throttle_ms=8000, key='diff_view_failed',
            overlay=getattr(self.view, 'toast_overlay', None),
            button_label=_('Details'),
            on_button_clicked=self._show_diff_failure_details)
        if shown:
            self._diff_failed_toast_shown = True

    def _show_diff_failure_details(self):
        '''打开 Diff 档：排版失败时落在 Diff 空状态页读持久失败原因。'''
        self.show_diff_view(auto_baseline=False)

    def on_diff_view_load_failed(self, preview):
        '''结果存在但 diff PDF 打不开：清结果时也要把失败说出来。

        这条路径以前只发一个无人监听的 change code，用户正在 diff 视图里
        时结果被静默清掉，看不到任何解释。失败说明先存在 preview 上再清
        结果（见 Preview._discard_unloadable_diff），这里仍拿得到。
        '''
        detail = getattr(preview, 'diff_failure_detail', '')
        self._show_diff_failed_toast(detail)

    def show_diff_view(self, auto_baseline=True):
        '''切到 diff 档（Git 页 PDF diff 结果等外部入口的落点）。

        预览面板不在前台时先把它切回来——diff 档在预览工具栏里，侧栏停在
        帮助面板的话点这个按钮看不到东西。

        auto_baseline=False 供 Git 页交付「工作区 vs HEAD」结果后进入档位：
        该结果不依托 DiffReview 基线（发起前已 disarm），不能触发自动取
        HEAD 基线并重跑一轮 compare 把 git 结果覆盖掉。

        workspace 挂在 ServiceLocator 上，**不是** MainWindow 的属性：MainWindow
        只管 widget（preview_panel 等），workspace 由 bootstrap 另行注入。
        '''
        from setzer.app.service_locator import ServiceLocator
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        presenter = getattr(getattr(main_window, 'preview_panel', None), 'presenter', None)
        if presenter is None:
            return
        workspace = ServiceLocator.get_workspace()
        if workspace is None:
            return
        workspace.set_show_preview(True)
        # 预览已弹出独立窗口时侧栏不再承载 PDF，diff 在那扇窗口里看，
        # 这里的 set_mode 只负责侧栏档位，仍然安全（set_mode 自己会回落）。
        if auto_baseline:
            presenter.set_mode('diff')
            return
        try:
            presenter.set_mode('diff', auto_baseline=False)
        except TypeError:
            presenter.set_mode('diff')

    def on_external_pdf_reload_requested(self):
        self.preview.reload_external_pdf()

    def on_build_state_change(self, build_system, state):
        if state == 'building_in_progress':
            self._build_in_progress = True
            self._last_build_result = None
            if self.view.stack.get_visible_child_name() == 'blank_slate':
                self.view.blank_slate.set_state('building')
        elif state == 'idle':
            self._build_in_progress = False
            # 修复 spinner 卡在 'building' 的 bug：
            # parse_result 内执行顺序为 add_change_code('pdf_updated') → load_pdf
            # → on_pdf_changed → show_blank_slate()，此时 change_build_state('idle')
            # 还没跑，_build_in_progress 仍为 True，show_blank_slate 会把 spinner
            # 设成 'building'；随后 change_build_state('idle') 仅置标志位，没有
            # 通知 blank_slate 重绘，导致 spinner 永远停留。这里在 idle 时若
            # blank_slate 仍可见，按 _last_build_result 重算状态并切换。
            if self.view.stack.get_visible_child_name() == 'blank_slate':
                self.show_blank_slate()

    def on_build_state(self, build_system, message):
        if message in ('error', 'success'):
            self._last_build_result = message

    def on_layout_changed(self, preview):
        if self.preview.layout is None:
            self._selection_overlay_cache = dict()
            self._synctex_overlay_cache = dict()
            self._search_overlay_cache = dict()
            self._block_overlay_cache = dict()
            self._area_overlay_cache = dict()
            self._diff_overlay_cache = dict()
            self._page_box_cache = dict()
            return
        # 缩放/侧栏动画期间 layout_changed 每帧触发。各叠层与页框缓存的键
        # 已包含几何、尺寸、颜色等全部依赖；保留缓存可复用同尺寸 surface
        # 原地重绘，避免每帧重新分配整页位图。旧页的清理仍由
        # on_rendered_pages_changed 的页面淘汰逻辑负责，PDF 切换由
        # on_pdf_changed 整体清空。
        # Size the canvas-sized drawing area to the full PDF canvas; the
        # Gtk.ScrolledWindow derives its adjustment uppers from this and
        # provides the overlay scrollbars/viewport clipping.
        canvas_width = self.preview.layout.canvas_width
        # 侧栏宽度动画期间用冻结画布宽（>= 动画中任意视口宽且 >= 布局宽）
        # 撑住绘图区，避免每帧分配变化导致整张画布重绘。
        get_override = getattr(
            self.view, 'get_animation_canvas_width_override', None)
        if callable(get_override):
            override = get_override()
            if override:
                canvas_width = max(canvas_width, override)
        content_height = self.preview.layout.canvas_height
        get_content_width = getattr(self.view.drawing_area, 'get_content_width', None)
        get_content_height = getattr(self.view.drawing_area, 'get_content_height', None)
        size_changed = True
        if callable(get_content_width) and callable(get_content_height):
            size_changed = (
                get_content_width() != canvas_width
                or get_content_height() != content_height)
        self.view.drawing_area.set_content_width(canvas_width)
        self.view.drawing_area.set_content_height(content_height)
        # 尺寸变化本身会触发 DrawingArea 重新分配并重绘，无需再额外
        # queue_draw（否则会连续两帧各画一次整幅大画布）。
        if not size_changed:
            self.view.content.queue_draw()

    def on_rendered_pages_changed(self, page_renderer):
        # 页面纹理已有像素预算并会按视口逐出；overlay 与纹理同尺寸，
        # 必须跟随同一生命周期，否则滚遍长 PDF 后会留下整本的整页位图。
        # 只清理已经离开渲染工作集的页；尚未完成渲染的目标页仍保留 overlay。
        rendered_pages = getattr(page_renderer, 'rendered_pages', None)
        if rendered_pages is not None:
            # 新跳转到的页可能还没完成渲染，不能因暂时没有纹理就删掉它的
            # 高亮。活动工作集还包括可见/预取区间与在途渲染请求。
            active_pages = set(rendered_pages)
            visible_pages = getattr(page_renderer, 'visible_pages', None)
            if visible_pages:
                active_pages.update(range(visible_pages[0], visible_pages[-1] + 1))
            additional_pages = getattr(page_renderer, 'visible_pages_additional', None)
            if additional_pages:
                active_pages.update(range(additional_pages[0], additional_pages[-1] + 1))
            pending_pages = getattr(page_renderer, '_pending_page_renders', None)
            if pending_pages:
                active_pages.update(pending_pages)
            for cache_name in (
                    '_selection_overlay_cache', '_synctex_overlay_cache',
                    '_search_overlay_cache', '_block_overlay_cache',
                    '_area_overlay_cache',
                    '_diff_overlay_cache'):
                cache = getattr(self, cache_name, None)
                if cache is None:
                    continue
                for page in list(cache):
                    if page not in active_pages:
                        del cache[page]
        anim_getter = getattr(self, '_anim_target_y', None)
        anim_target = anim_getter() if callable(anim_getter) else None
        if anim_target is not None:
            # 动画期间纹理陆续到达：每次都立刻重绘等于每帧重画整幅画布。
            # 合并成最多每 60ms 一次，动画结束后自然补上最后一次。
            self._schedule_anim_redraw()
            return
        self.view.drawing_area.queue_draw()

    def _schedule_anim_redraw(self):
        '''动画期间合并重绘：最多每 60ms 一次。

        纹理在动画途中陆续到达，每到一批就立刻重绘等于每帧重画整幅画布
        （Python draw + 若干页 cairo 绘制），正是滚动掉帧的成本大头。
        合并后动画期间每 60ms 补一次，动画结束后的最后一次照常触发。
        '''
        if self._anim_redraw_id is not None:
            return
        self._anim_redraw_id = GLib.timeout_add(60, self._flush_anim_redraw)

    def _flush_anim_redraw(self):
        self._anim_redraw_id = None
        self.view.drawing_area.queue_draw()
        return GLib.SOURCE_REMOVE

    def _overscan_height(self, visible_height, scrolling_offset_y):
        '''超扫高度：视口上下各多画一个视口高。

        动画进行中额外扩到覆盖整条路径（最多 3 个视口）：动画期间只需在
        起点重绘一次，之后每帧都是纯纹理平移，不再触发「滚出覆盖范围就
        补绘」——那条路径每帧重绘整幅画布，是滚动掉帧的主因。
        '''
        overscan = visible_height
        anim_getter = getattr(self, '_anim_target_y', None)
        anim_target_y = anim_getter() if callable(anim_getter) else None
        if anim_target_y is not None:
            path = abs(anim_target_y - scrolling_offset_y)
            # 额外覆盖最多 3 个视口：覆盖得越多，动画期间要画的页越多，
            # 单帧成本也越高；超长跳转仍需中途补绘。
            overscan = max(overscan, min(path, 3.0 * visible_height) + visible_height)
        return overscan

    def _anim_target_y(self):
        '''程序化滚动动画的目标 y 偏移；没有动画（或拿不到）时返回 None。

        用 getattr 取方法：测试里常用「抽取单个方法 + 轻量桩」的写法，
        桩上没有这个方法时按“没有动画”处理即可。
        '''
        getter = getattr(self, '_scroll_anim_target_y', None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:
            return None

    def _scroll_anim_target_y(self):
        content = getattr(self.view, 'content', None)
        getter = getattr(content, 'scroll_anim_target_y', None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:
            return None

    def on_scrolling_offset_change(self, *arguments):
        '''滚动偏移变化：检查视口是否滚出了最近一次 draw 的覆盖范围。

        滚动本身不 queue_draw（GSK 平移快照纹理），快照里只有上次 draw 画过
        的页（视口 + 上下各一个视口的超扫）。视口滚出覆盖范围时补一次重绘，
        否则滚入「纹理已缓存但未画进快照」的区域会显示空白——此前只能靠
        鼠标移动等无关事件碰巧 queue_draw 才恢复。
        layout 重建路径自带 queue_draw（on_layout_changed），这里只处理纯滚动；
        layout 身份变化 / 尚无覆盖记录时直接跳过。'''
        drawn = self._drawn_page_range
        layout = self.preview.layout
        if drawn is None or layout is None or drawn[2] is not layout:
            return
        poppler_document = self.preview.poppler_document
        if poppler_document is None:
            return
        n_pages = poppler_document.get_n_pages()
        if n_pages == 0:
            return
        content = self.view.content
        first_page = max(0, layout.get_page_by_offset(content.scrolling_offset_y) - 1)
        last_page = min(layout.get_page_by_offset(content.scrolling_offset_y + content.height) - 1, n_pages - 1)
        if first_page < drawn[0] or last_page > drawn[1]:
            self.view.drawing_area.queue_draw()

    def show_blank_slate(self):
        if self._last_build_result == 'error':
            self.view.blank_slate.set_state('build_failed')
        elif self._build_in_progress:
            self.view.blank_slate.set_state('building')
        else:
            self.view.blank_slate.set_state('never_built')
        self.view.stack.set_visible_child_name('blank_slate')

    def show_pdf(self):
        self.preview.diff_empty_shown = False
        self.view.stack.set_visible_child_name('pdf')
        self.view.drawing_area.queue_draw()

    def show_diff_empty(self):
        '''显示 Diff 空状态（没有结果可看时，档位里的落地页）。

        与 show_blank_slate 不是一回事：那个说"还没编译/编译失败"，这个
        说"没有基线可比 / 还没有改动"，并给出取基线的入口。

        `diff_empty_shown` 让随后的构建回调知道"用户停在 Diff 档"，从而
        不把画面拽回正式 PDF（见 on_pdf_changed）。
        '''
        self.preview.diff_empty_shown = True
        self.view.stack.set_visible_child_name('diff_empty')

    def start_fade_loop(self):
        # 上一次淡出还没走完就又来一次高亮 = 构建比 highlight_duration 还密，
        # 这正是 PhiTeX live 打字的节奏。此时逐帧 tick 会变成"打字期间常驻
        # 60fps 全页重绘"，而淡出只作用在最后 0.25s——帧钱花在一个一直满强度
        # 的高亮上。改走「减弱动画」那条一次性 timeout 路径：高亮在持续期间恒亮
        # （这本来就是想要的效果），停手后统一淡出。
        #
        # 引擎判定走 build_system，但它在本类的单测里是按需抽取方法 + 桩命名空
        # 间构造的（见 tests/python/test_preview_scheduling.py），拿不到就按
        # 非 PhiTeX 处理，保持逐帧淡出的原手感。
        re_flashing = (self._fade_loop_id is not None
                       or self._fade_timeout_id is not None)
        build_system = getattr(getattr(self.preview, 'document', None),
                               'build_system', None)
        phitex_live = (re_flashing and hasattr(build_system, 'is_phitex_live_build')
                       and build_system.is_phitex_live_build())
        self.cancel_fade_loop()
        self._current_time_factor = 1.0

        if animation_prefs.is_reduced() or phitex_live:
            # 「减弱动画」：不跑逐帧淡出（原本 highlight_duration+0.25 秒内每帧
            # 一次 time_factor 计算 + 整页重绘）。高亮保持满 highlight_duration
            # 后一次性清除，用一个 GLib timeout 取代 tick callback。
            self.view.drawing_area.queue_draw()
            self._fade_timeout_id = GLib.timeout_add(
                int(self.highlight_duration * 1000),
                self._finish_fade_without_animation)
            return

        def fade_tick(widget, frame_clock):
            elapsed = frame_clock.get_frame_time() / 1_000_000 - self.preview.visible_synctex_rectangles_time
            remaining = self.highlight_duration + 0.25 - elapsed
            if remaining <= 0:
                self.preview.set_synctex_rectangles(list())
                self._fade_loop_id = None
                self._current_time_factor = 0
                self.view.drawing_area.queue_draw()
                return False

            time_factor = self.ease(min(remaining, 0.25) * 4)
            if time_factor != self._current_time_factor:
                self._current_time_factor = time_factor
                self.view.drawing_area.queue_draw()
            return True

        self.view.drawing_area.queue_draw()
        self._fade_loop_id = self.view.drawing_area.add_tick_callback(fade_tick)

    def _finish_fade_without_animation(self):
        self._fade_timeout_id = None
        self.preview.set_synctex_rectangles(list())
        self._current_time_factor = 0
        self.view.drawing_area.queue_draw()
        return False

    def cancel_fade_loop(self):
        if self._fade_loop_id is not None:
            self.view.drawing_area.remove_tick_callback(self._fade_loop_id)
            self._fade_loop_id = None
        # 减弱动画模式下的清除定时器（与 tick callback 互斥，但两个 id 都要清）。
        if self._fade_timeout_id is not None:
            try:
                GLib.Source.remove(self._fade_timeout_id)
            except (ValueError, RuntimeError):
                pass
            self._fade_timeout_id = None
        self._current_time_factor = 0

    #@timer
    def draw(self, drawing_area, ctx, width, height):
        if self.preview.layout == None:
            self.preview.setup_layout_and_zoom_levels()
            return

        # 一帧内颜色不变（主题切换是低频事件），一次性取色传给各子函数。
        # 原实现每页都调 ColorManager.get_ui_color：5 可见页 × (borders + view_bg)
        # × 60fps ≈ 600 次/秒 Python→C 边界调用 + 字典查找。提升到 draw 入口
        # 后降为每帧 2 次。synctex 颜色仅在有高亮矩形时才取（else None），
        # 保持原「无高亮时零取色」行为。
        border_color = ColorManager.get_ui_color('borders')
        # 画布（"桌面"）背景始终跟随视图背景色，与 PDF 页面颜色解耦。
        # 原实现让画布跟随页面底色（recolor 用 view_bg，否则纯白），导致
        # 深色模式下画布与纸张同色融合，看不到"背景板"层次——白色纸张在
        # 深色窗口里应浮在深色桌面之上，而非与桌面融为一体。
        canvas_bg_color = ColorManager.get_ui_color('view_bg_color')
        # 页面（纸张）底色：recolor 时跟随视图背景（匹配反色后页面的深色背景），
        # 否则纯白（None 让子函数走 set_source_rgba(1,1,1,1)）。
        if self.preview.recolor_pdf:
            page_bg_color = canvas_bg_color
        else:
            page_bg_color = None
        synctex_color = ColorManager.get_ui_color('highlight_tag_preview') if self.preview.visible_synctex_rectangles else None
        search_rectangles = getattr(self.preview, 'search_rectangles', None)
        search_color = (
            ColorManager.get_ui_color('warning_color')
            if search_rectangles or getattr(
                self.preview, 'search_current_rectangle', None)
            else None)
        # 文字选择高亮与 synctex 同用 accent 色（无选择时不取色，保持零开销）。
        selection_color = ColorManager.get_ui_color('highlight_tag_preview') if self.preview.text_selection_regions else None
        block_color = ColorManager.get_ui_color('highlight_tag_preview') if self.preview.block_selection else None
        area = self.preview.get_area_draw_data()
        area_color = ColorManager.get_ui_color('highlight_tag_preview') if area is not None else None

        self.draw_background(ctx, drawing_area, canvas_bg_color)

        # 缓存 layout 引用到局部变量：draw 每帧调用，原代码在循环体内多次
        # 经 self.preview.layout.xxx 两级属性链查找（每级 __dict__ 哈希）。
        # 提到局部变量后走 LOAD_FAST，对 5+ 可见页 × 多次属性访问累积省可观。
        layout = self.preview.layout
        # 兼容旧 draw 路径：page_height / page_width 仍取单值（旧 draw_page_
        # background_and_outline 用）；新 per-page 循环用 page_heights / page_y_starts。
        # ``width``/``height`` are the full canvas size now; the visible
        # viewport size is read from the ScrolledWindow adjustments.
        visible_width = self.view.content.adjustment_x.get_page_size()
        visible_height = self.view.content.adjustment_y.get_page_size()
        # 动画冻结期间绘图区比当前视口宽，必须按实际画布宽居中页边距；
        # 这样最终视口在画布中居中裁切时恰好对齐页面（无横向跳变）。
        get_width = getattr(drawing_area, 'get_allocated_width', None)
        allocated_width = get_width() if callable(get_width) else 0
        margin = layout.get_horizontal_margin(max(visible_width, allocated_width))
        scrolling_offset_y = self.view.content.scrolling_offset_y
        # 超扫（overscan）：除视口内页外，上下各多画一个视口高的页。滚动时
        # drawing area 不重绘（GSK 只平移上次快照），视口平移到的区域必须已在
        # 快照中画好；只画视口页的话，滚入「纹理已缓存但未画进快照」的区域
        # 会连页面底色都没有、一片空白。超扫一个视口保证连续滚动中最多每滚过
        # 一个视口高才需要一次重绘（由 on_scrolling_offset_change 触发）。
        overscan = self._overscan_height(visible_height, scrolling_offset_y)
        # per-page：直接用 layout.get_page_by_offset 找首页 0-based。
        first_page = max(0, layout.get_page_by_offset(max(scrolling_offset_y - overscan, 0)) - 1)
        # 末页：找"视口底 + 超扫"所在的页（clamp 到 n-1）。
        last_offset = scrolling_offset_y + visible_height + overscan
        n_pages = self.preview.poppler_document.get_n_pages()
        last_page = min(layout.get_page_by_offset(last_offset) - 1, n_pages - 1)
        if last_page < first_page:
            last_page = first_page
        # 第一页 transform 起点 = page_y_starts[first_page]。后续每页用
        # ctx.transform(0, page_heights[i] + gap) 推进，而非 page_step。
        first_page_top = layout.get_page_top(first_page)
        if first_page_top is None:
            return
        # 记录本次绘制覆盖的页范围（连带 layout 身份）：滚动偏移变化时据此
        # 判断视口是否滚出覆盖区、需要补重绘。
        self._drawn_page_range = (first_page, last_page, layout)
        base_matrix = ctx.get_matrix()
        ctx.transform(cairo.Matrix(1, 0, 0, 1, margin, first_page_top))

        rotation = self.preview.rotation
        page_heights = layout.page_heights
        for page_number in range(first_page, last_page + 1):
            # 每页使用自身显示尺寸；混合页面宽度下不能沿用首页宽度。
            page_w_px = layout.get_page_width(page_number)
            page_h_px = page_heights[page_number]
            self.draw_page_background_and_outline(ctx, layout, border_color, page_bg_color,
                                                  page_w_px, page_h_px, page_number)
            if rotation != 0:
                # Draw the un-rotated texture (and synctex highlight) inside a
                # rotation transform so it appears rotated within the page box.
                ctx.save()
                # 旋转中心与未旋转纹理原点都必须使用目标页自身尺寸。
                original_width, original_height = layout.get_page_original_size(page_number)
                ctx.translate(page_w_px / 2.0, page_h_px / 2.0)
                ctx.rotate(math.radians(rotation))
                ctx.translate(-original_width / 2.0, -original_height / 2.0)
                self.draw_rendered_page(ctx, page_number, layout)
                self.draw_synctex_rectangles(ctx, page_number, synctex_color)
                self.draw_search_rectangles(ctx, page_number, search_color)
                self.draw_diff_rectangles(ctx, page_number)
                self.draw_text_selection_rectangles(ctx, page_number, selection_color)
                self.draw_block_selection(ctx, page_number, block_color)
                self.draw_area_selection(ctx, page_number, area_color)
                ctx.restore()
            else:
                self.draw_rendered_page(ctx, page_number, layout)
                self.draw_synctex_rectangles(ctx, page_number, synctex_color)
                self.draw_search_rectangles(ctx, page_number, search_color)
                self.draw_diff_rectangles(ctx, page_number)
                self.draw_text_selection_rectangles(ctx, page_number, selection_color)
                self.draw_block_selection(ctx, page_number, block_color)
                self.draw_area_selection(ctx, page_number, area_color)

            # Pages are not evenly spaced in the single page view, so advance
            # by the distance between page tops.
            if page_number < last_page:
                ctx.transform(cairo.Matrix(
                    1, 0, 0, 1, 0, layout.get_page_top(page_number + 1)
                    - layout.get_page_top(page_number)))

        # 放大镜诊断双标记（SETZER_MAGNIFIER_DEBUG=1），画在页面纹理之后
        # （此前误画在背景层、被不透明页面盖住导致「点没显示」）：
        # 红十字圆点 = 裁剪中心反算回画布坐标（映射+几何链路）
        # 蓝色小方块 = 原始输入 doc 坐标（输入链路）
        # 光标尖为物理基准。三者比对可唯一定位偏差所在段。
        debug_marker = getattr(self.preview.controller, '_magnifier_debug_pos', None)
        if debug_marker is not None:
            ctx.set_matrix(base_matrix)
            back = debug_marker.get('back')
            if back is not None:
                ctx.set_source_rgba(1, 0, 0, 0.95)
                ctx.set_line_width(1.5)
                ctx.arc(back[0], back[1], 5, 0, 2 * math.pi)
                ctx.stroke()
                ctx.arc(back[0], back[1], 1.5, 0, 2 * math.pi)
                ctx.fill()
                ctx.move_to(back[0] - 10, back[1])
                ctx.line_to(back[0] + 10, back[1])
                ctx.move_to(back[0], back[1] - 10)
                ctx.line_to(back[0], back[1] + 10)
                ctx.stroke()
            inp = debug_marker.get('input')
            if inp is not None:
                ctx.set_source_rgba(0, 0.25, 1, 0.95)
                ctx.rectangle(inp[0] - 4, inp[1] - 4, 8, 8)
                ctx.fill()

    def draw_background(self, ctx, drawing_area, bg_color):
        # 画布（"桌面"）背景始终跟随视图背景色（view_bg_color），与页面
        # 颜色解耦：浅色模式画布为浅灰、深色模式为深色，纸张（白或反色后
        # 深色）浮于其上，形成"纸在桌面上"的视觉层次。
        ctx.rectangle(0, 0, drawing_area.get_allocated_width(), drawing_area.get_allocated_height())
        ctx.set_source_rgba(bg_color.red, bg_color.green, bg_color.blue, bg_color.alpha)
        ctx.fill()

    #@timer
    def draw_page_background_and_outline(self, ctx, layout, border_color, bg_color,
                                          page_w_px, page_h_px, page_number=None):
        '''绘制页面底色与描边。

        纹理会话可用时，把底色+描边栅格化进与页面纹理同密度的 device
        surface，再用与 draw_rendered_page 同样的 scale 映射绘制：
        分数缩放下 GSK 对矢量路径与图像纹理的变换存在约 0.1% 的相对偏差，
        会随画布绝对坐标（页码）累积——到第 20 页矢量页框相对纹理/浮层
        （如页码徽章）偏移十余 CSS px，表现为徽章逐页上浮、正文贴近页顶。
        同映射绘制后页框与纹理/徽章逐像素随动。纹理未就绪时回退矢量。'''
        if page_number is not None and self._draw_page_box_device(
                ctx, page_number, layout, border_color, bg_color):
            return
        # layout / 颜色由 draw 传入（已缓存为局部变量 / 一帧取色一次），
        # 避免每页 4+ 次 self.preview.layout.xxx 两级属性链查找 + 重复取色。
        # 边距：每页实际尺寸（per-page）由 draw 传入；layout.page_width /
        # page_height 仍保留作为单值兜底，但新路径优先用入参。
        border_width = layout.border_width
        page_width = page_w_px
        page_height = page_h_px
        ctx.set_source_rgba(border_color.red, border_color.green, border_color.blue, border_color.alpha)
        ctx.rectangle(- border_width, - border_width, page_width + 2 * border_width, page_height + 2 * border_width)
        ctx.fill()

        if bg_color is not None:
            ctx.set_source_rgba(bg_color.red, bg_color.green, bg_color.blue, bg_color.alpha)
        else:
            ctx.set_source_rgba(1, 1, 1, 1)
        ctx.rectangle(0, 0, page_width, page_height)
        ctx.fill()

    def _draw_page_box_device(self, ctx, page_number, layout, border_color, bg_color):
        '''用与页面纹理同尺寸同映射的 device surface 绘制页框（底色+描边）。

        返回 True 表示已绘制；纹理缺失时返回 False 走矢量回退。'''
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface_tex = rendered[0] if rendered is not None else None
        if not isinstance(surface_tex, cairo.ImageSurface):
            return False
        sw, sh = surface_tex.get_width(), surface_tex.get_height()
        if sw <= 0 or sh <= 0:
            return False
        original_width, original_height = layout.get_page_original_size(page_number)
        css_w = max(1, int(original_width))
        css_h = max(1, int(original_height))
        rotation = getattr(layout, 'rotation', 0)
        if rotation in (90, 270):
            disp_css_w, disp_css_h = css_h, css_w
            density_x = sh / css_h
            density_y = sw / css_w
            wp, hp = sh, sw
        else:
            disp_css_w, disp_css_h = css_w, css_h
            density_x = sw / css_w
            density_y = sh / css_h
            wp, hp = sw, sh
        border_rgba = (border_color.red, border_color.green, border_color.blue, border_color.alpha)
        if bg_color is not None:
            bg_rgba = (bg_color.red, bg_color.green, bg_color.blue, bg_color.alpha)
        else:
            bg_rgba = (1.0, 1.0, 1.0, 1.0)
        bx = max(1, int(round(layout.border_width * density_x)))
        by = max(1, int(round(layout.border_width * density_y)))
        # 键不含显示尺寸：surface 总是按纹理像素绘制，再由下方矩阵缩放到
        # 当前 disp_css_w/h。侧栏动画中页面显示尺寸每帧变化，但纹理尺寸与
        # 描边像素不变，去掉显示尺寸才能跨帧命中缓存，避免每帧重分配整页
        # 位图。
        key = (wp, hp, bx, by, rotation, border_rgba, bg_rgba)
        box = self._page_box_cache.get(key)
        if box is None:
            wb, hb = wp + 2 * bx, hp + 2 * by
            box = cairo.ImageSurface(cairo.FORMAT_ARGB32, wb, hb)
            bctx = cairo.Context(box)
            bctx.set_source_rgba(*border_rgba)
            bctx.rectangle(0, 0, wb, hb)
            bctx.fill()
            bctx.set_source_rgba(*bg_rgba)
            bctx.rectangle(bx, by, wp, hp)
            bctx.fill()
            if len(self._page_box_cache) >= 4:
                self._page_box_cache.clear()
            self._page_box_cache[key] = box
        matrix = ctx.get_matrix()
        ctx.save()
        ctx.scale(disp_css_w / wp, disp_css_h / hp)
        ctx.set_source_surface(box, -bx, -by)
        # 用 paint 而不是 rectangle+fill：分数缩放下矢量路径与图像纹理的
        # 坐标映射有相对漂移，矩形裁剪边会随页码累积下移、把页顶描边裁掉；
        # 图像纹理自身带 EXTEND_NONE，paint 只覆盖其表面范围，不被矢量边裁切。
        ctx.paint()
        ctx.restore()
        ctx.set_matrix(matrix)
        return True

    def draw_rendered_page(self, ctx, page_number, layout):
        # .get() 替代 `in` + `[]` 两次字典查找；layout 由 draw 传入。
        rendered_page_data = self.page_renderer.rendered_pages.get(page_number)
        if rendered_page_data is None: return

        surface = rendered_page_data[0]
        if not isinstance(surface, cairo.ImageSurface): return

        # 使用当前布局的未旋转尺寸，而非缓存生成时的尺寸。侧栏动画/缩放
        # 期间旧图跟随页面矩形连续缩放，新尺寸的高清图就绪后再替换。
        # surface 是设备像素，layout 是画布坐标；两者直接相除同时兼容
        # HiDPI 和低分辨率 draft。旋转由调用方的 context 变换处理。
        surface_w = surface.get_width()
        surface_h = surface.get_height()
        matrix = ctx.get_matrix()
        # 精确映射：surface 尺寸 = int(css) × hidpi / divisor，内容密度 =
        # scale × hidpi / divisor，故 css/device = int(css)/surface（= divisor/hidpi）。
        # 用 int(css) 而非浮点 page_*_original 可消除 int 截断带来的拉伸 δ
        # （否则内容被放大 (1+δ)，页底偏 ~1px，分数缩放下更明显）。
        original_width, original_height = layout.get_page_original_size(page_number)
        ctx.scale(int(original_width) / surface_w,
                  int(original_height) / surface_h)
        ctx.set_source_surface(surface, 0, 0)
        ctx.rectangle(0, 0, surface_w, surface_h)
        ctx.fill()
        ctx.set_matrix(matrix)

    def draw_synctex_rectangles(self, ctx, page_number, synctex_color):
        '''绘制正向同步（编辑器 → PDF 跳转）的高亮矩形。

        与文字选择同一修复思路：矩形不直接画矢量，而是栅格化进与页面
        纹理**同尺寸**的 device surface，再用与 draw_rendered_page **逐字
        相同**的 scale 绘制，分数缩放下与文字严格对齐。淡出 alpha 由绘制
        端施加（MULTIPLY + paint_with_alpha），不进入缓存。纹理未就绪时
        回退矢量矩形（仅短暂占位期）。'''
        if self._current_time_factor <= 0:
            return
        try:
            rectangles = self.preview.layout.visible_synctex_rectangles[page_number]
        except KeyError:
            return
        if synctex_color is None:
            return
        layout = self.preview.layout
        # 不原地修改 synctex_color.alpha：ColorManager 返回的对象可能被缓存，
        # 原代码 color.alpha *= time_factor 会污染缓存，使后续取色（含本帧
        # 其它页与后续帧）拿到不断衰减的 alpha，高亮颜色越来越淡甚至归零。
        # 直接在绘制时算乘积，零副作用。
        #
        # 降 alpha：accent 全不透明(1.0) + MULTIPLY 等于铺实色块，太浓重。
        # 改为 _SYNCTEX_HIGHLIGHT_MAX_ALPHA 封顶，再乘 time_factor 做淡出。
        alpha = _SYNCTEX_HIGHLIGHT_MAX_ALPHA * self._current_time_factor
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface = rendered[0] if rendered is not None else None
        if isinstance(surface, cairo.ImageSurface):
            overlay = self._get_synctex_overlay(page_number, rectangles, layout,
                                                surface.get_width(), surface.get_height())
            if overlay is not None:
                self._paint_device_overlay(ctx, overlay, layout, page_number,
                                           surface.get_width(), surface.get_height(),
                                           alpha, cairo.Operator.MULTIPLY)
                return
        # 回退：纹理未就绪时的矢量矩形。
        ctx.set_source_rgba(synctex_color.red, synctex_color.green, synctex_color.blue, alpha)
        ctx.set_operator(cairo.Operator.MULTIPLY)
        for rectangle in rectangles:
            ctx.rectangle(rectangle.x, rectangle.y, rectangle.width, rectangle.height)
        ctx.fill()
        ctx.set_operator(cairo.Operator.OVER)

    def draw_diff_rectangles(self, ctx, page_number):
        '''Diff 高亮（仅 diff 视图）：按 kind 着色的持久矩形。

        与 synctex/文字选择同一 device 叠层机制（分数缩放下与纹理文字严格
        对齐），但有三点不同：固定 alpha 不淡出（这是审阅标注，不是一闪而过
        的定位提示）；多色（kind → 绿/红/蓝/琥珀）；OVER 而非 MULTIPLY——
        MULTIPLY 在彩色叠加多层时会越叠越黑，diff 高亮需要可预期的颜色。
        正式 PDF 上恒不绘制：矩形坐标属于 diff PDF，页面对不上。

        颜色只表达 kind，不表达归属（谁改的）：DiffRect 里没有 owner 字段，
        归属在弹窗里用文字说明——kind 已占满红绿蓝琥珀，再拿颜色说归属必然
        撞车。
        '''
        preview = self.preview
        if not preview.showing_diff_pdf or preview.diff_result is None:
            return
        try:
            rectangles = preview.layout.diff_rectangles[page_number]
        except (KeyError, AttributeError):
            return
        if not rectangles:
            return
        layout = preview.layout
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface = rendered[0] if rendered is not None else None
        if isinstance(surface, cairo.ImageSurface):
            overlay = self._get_diff_overlay(page_number, rectangles, layout,
                                             surface.get_width(), surface.get_height())
            if overlay is not None:
                self._paint_device_overlay(ctx, overlay, layout, page_number,
                                           surface.get_width(), surface.get_height())
                return
        # 回退：纹理未就绪时的矢量矩形（fill + stroke，同缓存路径的样式）。
        # 线宽只能按 css 尺度估（无 surface 密度可换算）：短暂占位期可接受。
        fill_alpha, stroke_alpha = _diff_alphas()
        for rectangle in rectangles:
            color = _diff_kind_rgb(rectangle.kind)
            ctx.rectangle(rectangle.x, rectangle.y, rectangle.width, rectangle.height)
            ctx.set_source_rgba(color[0], color[1], color[2], fill_alpha)
            ctx.fill_preserve()
            ctx.set_source_rgba(color[0], color[1], color[2], stroke_alpha)
            ctx.set_line_width(max(layout.scale_factor, 1.0))
            ctx.stroke()

    def draw_search_rectangles(self, ctx, page_number, search_color):
        '''绘制 PDF 内查找命中高亮（持久显示，不参与 SyncTeX 淡出）。

        与文字选择 / SyncTeX 同一 device 叠层机制：栅格化进与页面纹理同尺寸
        的 surface，再按逐字相同的映射绘制，分数缩放下与文字严格对齐。'''
        if search_color is None:
            return
        layout = self.preview.layout
        rectangles_by_page = getattr(layout, 'search_rectangles', None) or {}
        current_by_page = (
            getattr(layout, 'search_current_rectangles', None) or {})
        rectangles = rectangles_by_page.get(page_number, [])
        current_rectangles = current_by_page.get(page_number, [])
        if not rectangles and not current_rectangles:
            return
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface = rendered[0] if rendered is not None else None
        if isinstance(surface, cairo.ImageSurface):
            overlay = self._get_search_overlay(
                page_number, rectangles, current_rectangles, layout,
                surface.get_width(), surface.get_height())
            if overlay is not None:
                self._paint_device_overlay(
                    ctx, overlay, layout, page_number,
                    surface.get_width(), surface.get_height())
                return
        # 回退：纹理未就绪时的矢量矩形。
        base_alpha, current_alpha, stroke_alpha = _search_highlight_alphas()
        ctx.set_source_rgba(search_color.red, search_color.green,
                            search_color.blue, base_alpha)
        for rectangle in rectangles:
            ctx.rectangle(rectangle.x, rectangle.y,
                          rectangle.width, rectangle.height)
        ctx.fill()
        if current_rectangles:
            ctx.set_source_rgba(search_color.red, search_color.green,
                                search_color.blue, current_alpha)
            for rectangle in current_rectangles:
                ctx.rectangle(rectangle.x, rectangle.y,
                              rectangle.width, rectangle.height)
            ctx.fill()
            ctx.set_source_rgba(search_color.red, search_color.green,
                                search_color.blue, stroke_alpha)
            ctx.set_line_width(1.5)
            for rectangle in current_rectangles:
                ctx.rectangle(rectangle.x, rectangle.y,
                              rectangle.width, rectangle.height)
                ctx.stroke()

    def _get_diff_overlay(self, page, rectangles, layout, sw, sh):
        '''Diff 高亮 → 与纹理同尺寸的 device surface（多色 fill+stroke）。

        密度换算同 _get_synctex_overlay（矩形已含 scale_factor）。缓存按
        (矩形版本, 尺寸, 调色板, alpha) 键控；不同 kind 各画各的颜色，一个
        surface 承载整页所有 diff 矩形。

        键里的"矩形版本"是 layout.diff_rectangles_version：update_diff_rectangles
        每次重算都会换号，所以缓存命中与否与矩形内容严格对应，而不必每帧把
        整页矩形重建成 tuple 再逐个比较（改动多时那是每帧几百个 5 元组）。'''
        if sw <= 0 or sh <= 0:
            return None
        original_width, original_height = layout.get_page_original_size(page)
        dx = sw / int(original_width)
        dy = sh / int(original_height)
        fill_alpha, stroke_alpha = _diff_alphas()
        colors = tuple(_diff_kind_rgb(kind) for kind in _DIFF_KIND_FALLBACK)
        version = getattr(layout, 'diff_rectangles_version', None)
        if version is None:
            # 测试桩 / 精简 layout 没有版本号：退回按内容键控（行为不变）。
            version = tuple((r.x, r.y, r.width, r.height, r.kind)
                            for r in rectangles)
        key = (version, sw, sh, int(original_width), int(original_height),
               colors, fill_alpha, stroke_alpha)
        entry = self._diff_overlay_cache.get(page)
        if entry is not None and entry[1] == key:
            return entry[0]
        if entry is not None and entry[0].get_width() == sw and entry[0].get_height() == sh:
            overlay = entry[0]
        else:
            overlay = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
        ctx = cairo.Context(overlay)
        ctx.set_operator(cairo.Operator.CLEAR)
        ctx.paint()
        ctx.set_operator(cairo.Operator.OVER)
        for rectangle in rectangles:
            color = _diff_kind_rgb(rectangle.kind)
            ctx.rectangle(rectangle.x * dx, rectangle.y * dy,
                          rectangle.width * dx, rectangle.height * dy)
            ctx.set_source_rgba(color[0], color[1], color[2], fill_alpha)
            ctx.fill_preserve()
            ctx.set_source_rgba(color[0], color[1], color[2], stroke_alpha)
            ctx.set_line_width(max(dx, 1.0))
            ctx.stroke()
        self._diff_overlay_cache[page] = (overlay, key)
        return overlay

    def draw_text_selection_rectangles(self, ctx, page_number, selection_color):
        '''绘制当前文字选择的每页高亮区域。

        区域由 preview._refine_selection_region 精修：未旋转页面 points
        空间的浮点字形框（top-down）。为消除分数缩放下高亮与文字的错位，
        高亮不直接画矢量矩形，而是栅格化进一个与页面纹理**同尺寸**的
        device surface，再用与 draw_rendered_page **逐字相同**的 scale 绘制：
        两者经历完全相同的 GSK 像素对齐/过滤，任何缩放（含分数）下都严格
        对齐。纹理未就绪时回退矢量矩形（仅短暂占位期）。'''
        if selection_color is None:
            return
        rectangles = self.preview.text_selection_regions.get(page_number)
        if not rectangles:
            return
        layout = self.preview.layout
        scale = layout.scale_factor
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface = rendered[0] if rendered is not None else None
        if isinstance(surface, cairo.ImageSurface):
            overlay = self._get_selection_overlay(page_number, rectangles, layout,
                                                  surface.get_width(), surface.get_height())
            if overlay is not None:
                self._paint_device_overlay(ctx, overlay, layout, page_number,
                                           surface.get_width(), surface.get_height())
                return
        # 回退：纹理未就绪时的矢量矩形。
        ctx.set_source_rgba(selection_color.red, selection_color.green,
                            selection_color.blue,
                            _SELECTION_HIGHLIGHT_ALPHA)
        for x1, y1, x2, y2 in rectangles:
            ctx.rectangle(x1 * scale, y1 * scale,
                          (x2 - x1) * scale, (y2 - y1) * scale)
        ctx.fill()

    def _paint_device_overlay(self, ctx, overlay, layout, page_number, sw, sh,
                              alpha=1.0, operator=cairo.Operator.OVER,
                              clip_rect=None):
        '''用与 draw_rendered_page 逐字相同的映射绘制 device 空间叠层。

        scale = int(css)/surface，是 draw_rendered_page 的逆映射；叠层内容
        与纹理同密度，因此两者经历完全相同的 GSK 像素对齐/过滤。

        clip_rect 为 surface 的 device 像素矩形 (x1, y1, x2, y2)；传入时只在
        该范围内混合（框选叠层只需绘制选区包围盒），其余保持透明。
        '''
        if sw <= 0 or sh <= 0:
            return
        matrix = ctx.get_matrix()
        # clip 到页面设备矩形：paint 只在页内混合（等价旧 rectangle+fill 的
        # 覆盖范围），透明源区不产生额外逐像素开销。
        ctx.save()
        original_width, original_height = layout.get_page_original_size(page_number)
        ctx.scale(int(original_width) / sw,
                  int(original_height) / sh)
        if clip_rect is not None:
            clip_x1, clip_y1, clip_x2, clip_y2 = clip_rect
            ctx.rectangle(clip_x1, clip_y1, clip_x2 - clip_x1, clip_y2 - clip_y1)
        else:
            ctx.rectangle(0, 0, sw, sh)
        ctx.clip()
        ctx.set_operator(operator)
        ctx.set_source_surface(overlay, 0, 0)
        if alpha < 1.0:
            ctx.paint_with_alpha(alpha)
        else:
            ctx.paint()
        ctx.restore()
        ctx.set_matrix(matrix)

    def _get_highlight_overlay(self, cache, page, device_rectangles, sw, sh, alpha,
                               color_name='highlight_tag_preview'):
        '''把 device 空间矩形栅格化进 (sw, sh) surface 并缓存。

        矩形已是 device 坐标（调用方用与纹理一致的密度换算），这里只负责
        栅格化。缓存按 (rects, size, color, alpha) 键控；尺寸不变时复用
        同一 surface 仅重绘，避免拖动中反复分配。'''
        if sw <= 0 or sh <= 0:
            return None
        color = ColorManager.get_ui_color(color_name)
        # 颜色与 alpha 一起进键：主题/高对比度切换后不能复用旧色 surface。
        key = (tuple(device_rectangles), sw, sh,
               (color.red, color.green, color.blue), alpha)
        entry = cache.get(page)
        if entry is not None and entry[1] == key:
            return entry[0]
        if entry is not None and entry[0].get_width() == sw and entry[0].get_height() == sh:
            overlay = entry[0]
        else:
            overlay = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
        ctx = cairo.Context(overlay)
        ctx.set_operator(cairo.Operator.CLEAR)
        ctx.paint()
        ctx.set_operator(cairo.Operator.OVER)
        ctx.set_source_rgba(color.red, color.green, color.blue, alpha)
        for x1, y1, x2, y2 in device_rectangles:
            ctx.rectangle(x1, y1, x2 - x1, y2 - y1)
        ctx.fill()
        cache[page] = (overlay, key)
        return overlay

    def _get_selection_overlay(self, page, rectangles, layout, sw, sh):
        '''文字选择高亮（points 空间）→ 与纹理同尺寸的 device surface。

        内容密度与纹理一致：scale × sw / int(css_w)（= scale×hidpi/divisor），
        使后续用 int(css)/sw 的 scale 绘制时净映射 = points×scale，与纹理
        文字逐像素同坐标。'''
        original_width, original_height = layout.get_page_original_size(page)
        dx = layout.scale_factor * sw / int(original_width)
        dy = layout.scale_factor * sh / int(original_height)
        device_rectangles = [(x1 * dx, y1 * dy, x2 * dx, y2 * dy)
                             for x1, y1, x2, y2 in rectangles]
        return self._get_highlight_overlay(self._selection_overlay_cache, page,
                                           device_rectangles, sw, sh,
                                           _SELECTION_HIGHLIGHT_ALPHA)

    def _get_synctex_overlay(self, page, rectangles, layout, sw, sh):
        '''synctex 正向同步高亮（已乘 scale_factor 的 canvas css）→ device。

        与文字选择的唯一差别是坐标空间：visible_synctex_rectangles 已含
        scale_factor，故 css→device 系数为 sw / int(css_w)（= hidpi/divisor），
        不再是 scale×sw/int(css_w)。绘制时同一 int(css)/sw 的 scale 使净
        映射 = css，与纹理文字逐像素同坐标。alpha 固定 1.0，淡出由绘制端
        的 paint_with_alpha 施加，缓存不受 time_factor 影响。'''
        original_width, original_height = layout.get_page_original_size(page)
        dx = sw / int(original_width)
        dy = sh / int(original_height)
        device_rectangles = [(r.x * dx, r.y * dy,
                              (r.x + r.width) * dx, (r.y + r.height) * dy)
                             for r in rectangles]
        return self._get_highlight_overlay(self._synctex_overlay_cache, page,
                                           device_rectangles, sw, sh, 1.0)

    def _get_search_overlay(self, page, rectangles, current_rectangles,
                            layout, sw, sh):
        '''查找命中高亮（已乘 scale_factor 的 canvas css）→ device surface。

        其余命中用轻填充，当前命中叠加更浓填充并描边，二者一起栅格化，
        与页面纹理保持同一像素对齐。'''
        if sw <= 0 or sh <= 0:
            return None
        original_width, original_height = layout.get_page_original_size(page)
        dx = sw / int(original_width)
        dy = sh / int(original_height)
        base_rects = [(r.x * dx, r.y * dy,
                       (r.x + r.width) * dx, (r.y + r.height) * dy)
                      for r in rectangles]
        current_rects = [(r.x * dx, r.y * dy,
                          (r.x + r.width) * dx, (r.y + r.height) * dy)
                         for r in current_rectangles]
        color = ColorManager.get_ui_color('warning_color')
        base_alpha, current_alpha, stroke_alpha = _search_highlight_alphas()
        key = (tuple(base_rects), tuple(current_rects), sw, sh,
               (color.red, color.green, color.blue),
               base_alpha, current_alpha, stroke_alpha)
        entry = self._search_overlay_cache.get(page)
        if entry is not None and entry[1] == key:
            return entry[0]
        if entry is not None and entry[0].get_width() == sw and entry[0].get_height() == sh:
            overlay = entry[0]
        else:
            overlay = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
        ctx = cairo.Context(overlay)
        ctx.set_operator(cairo.Operator.CLEAR)
        ctx.paint()
        ctx.set_operator(cairo.Operator.OVER)
        ctx.set_source_rgba(color.red, color.green, color.blue, base_alpha)
        for x1, y1, x2, y2 in base_rects:
            ctx.rectangle(x1, y1, x2 - x1, y2 - y1)
        ctx.fill()
        if current_rects:
            ctx.set_source_rgba(color.red, color.green, color.blue,
                                current_alpha)
            for x1, y1, x2, y2 in current_rects:
                ctx.rectangle(x1, y1, x2 - x1, y2 - y1)
            ctx.fill()
            ctx.set_source_rgba(color.red, color.green, color.blue,
                                stroke_alpha)
            ctx.set_line_width(max(1.5 * dx, 1.0))
            for x1, y1, x2, y2 in current_rects:
                ctx.rectangle(x1, y1, x2 - x1, y2 - y1)
                ctx.stroke()
        self._search_overlay_cache[page] = (overlay, key)
        return overlay

    def _get_block_overlay(self, page, rect, layout, sw, sh):
        '''块选择高亮（points 空间）→ device surface（填充 + 1px 描边）。

        密度换算同文字选择（rect 也是 points 空间）：device = points ×
        scale × sw / int(css_w)。描边线宽取同一密度，视觉上仍是 1 css px。
        缓存按 (rect, size, color, alpha) 键控。'''
        if sw <= 0 or sh <= 0:
            return None
        original_width, original_height = layout.get_page_original_size(page)
        dx = layout.scale_factor * sw / int(original_width)
        dy = layout.scale_factor * sh / int(original_height)
        # 描边是 CSS px 尺度：用 CSS→device 密度，不要乘 scale_factor（那是
        # points→device 的密度，放大时会把描边一起放大）。
        stroke_width = max(sw / int(original_width), 1.0)
        x1, y1, x2, y2 = rect
        device_rect = (x1 * dx, y1 * dy, x2 * dx, y2 * dy)
        color = ColorManager.get_ui_color('highlight_tag_preview')
        key = (device_rect, sw, sh,
               (color.red, color.green, color.blue),
               _BLOCK_HIGHLIGHT_FILL_ALPHA, _BLOCK_HIGHLIGHT_STROKE_ALPHA)
        entry = self._block_overlay_cache.get(page)
        if entry is not None and entry[1] == key:
            return entry[0]
        if entry is not None and entry[0].get_width() == sw and entry[0].get_height() == sh:
            overlay = entry[0]
        else:
            overlay = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
        ctx = cairo.Context(overlay)
        ctx.set_operator(cairo.Operator.CLEAR)
        ctx.paint()
        ctx.set_operator(cairo.Operator.OVER)
        bx1, by1, bx2, by2 = device_rect
        ctx.rectangle(bx1, by1, bx2 - bx1, by2 - by1)
        ctx.set_source_rgba(color.red, color.green, color.blue,
                            _BLOCK_HIGHLIGHT_FILL_ALPHA)
        ctx.fill_preserve()
        ctx.set_source_rgba(color.red, color.green, color.blue,
                            _BLOCK_HIGHLIGHT_STROKE_ALPHA)
        ctx.set_line_width(stroke_width)
        ctx.stroke()
        self._block_overlay_cache[page] = (overlay, key)
        return overlay

    def draw_block_selection(self, ctx, page_number, block_color):
        '''块选择高亮：同 accent 填充 + 1px 描边区分于文字选择。

        rect 为未旋转 top-down points。与文字选择 / synctex 同一 device
        叠层机制（分数缩放下与纹理文字严格对齐），描边线宽按 css→device
        密度换算，保证视觉上仍是 1 css px。纹理未就绪时回退矢量矩形。'''
        if block_color is None:
            return
        selection = self.preview.block_selection
        if selection is None or selection['page'] != page_number:
            return
        layout = self.preview.layout
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface = rendered[0] if rendered is not None else None
        if isinstance(surface, cairo.ImageSurface):
            overlay = self._get_block_overlay(page_number, selection['rect'], layout,
                                              surface.get_width(), surface.get_height())
            if overlay is not None:
                self._paint_device_overlay(ctx, overlay, layout, page_number,
                                           surface.get_width(), surface.get_height())
                return
        # 回退：纹理未就绪时的矢量矩形。
        x1, y1, x2, y2 = selection['rect']
        scale = layout.scale_factor
        ctx.rectangle(x1 * scale, y1 * scale, (x2 - x1) * scale, (y2 - y1) * scale)
        ctx.set_source_rgba(block_color.red, block_color.green, block_color.blue,
                            _BLOCK_HIGHLIGHT_FILL_ALPHA)
        ctx.fill_preserve()
        ctx.set_source_rgba(block_color.red, block_color.green, block_color.blue,
                            _BLOCK_HIGHLIGHT_STROKE_ALPHA)
        ctx.set_line_width(1.0)
        ctx.stroke()

    def _get_area_overlay(self, page, selection, layout, sw, sh):
        '''区域外框 + 实际命中的文字/图片；points → 纹理 device 像素。'''
        if sw <= 0 or sh <= 0:
            return None
        original_width, original_height = layout.get_page_original_size(page)
        dx = layout.scale_factor * sw / int(original_width)
        dy = layout.scale_factor * sh / int(original_height)
        # 描边保持 1 CSS px：CSS→device 密度，不乘 points→device 的 scale_factor。
        stroke_width = max(sw / int(original_width), 1.0)
        fill_color = ColorManager.get_ui_color('setzer_overlay_accent')
        selected_color = ColorManager.get_ui_color('setzer_accent_selected')
        stroke_color = ColorManager.get_ui_color('setzer_focus_ring')
        rect = selection['rect']
        hit_rects = list(selection.get('line_rects') or [])
        hit_rects.extend(selection.get('image_rects') or [])
        device_rect = tuple(value * (dx if index % 2 == 0 else dy)
                            for index, value in enumerate(rect))
        device_hits = [tuple(value * (dx if index % 2 == 0 else dy)
                             for index, value in enumerate(hit))
                       for hit in hit_rects]
        key = (device_rect, tuple(device_hits), sw, sh,
               fill_color.red, fill_color.green, fill_color.blue, fill_color.alpha,
               selected_color.red, selected_color.green, selected_color.blue, selected_color.alpha,
               stroke_color.red, stroke_color.green, stroke_color.blue, stroke_color.alpha,
               ColorManager.OPACITY_AREA_FILL, ColorManager.OPACITY_AREA_HIT,
               ColorManager.OPACITY_AREA_STROKE)
        # 选区叠层的有效像素包围盒：拖动时每帧内容都变，只清空并重绘
        # 旧/新包围盒（而非整页 surface），绘制端也只混合这块区域。
        pad = stroke_width + 2.0
        bx1 = min(device_rect[0], device_rect[2])
        by1 = min(device_rect[1], device_rect[3])
        bx2 = max(device_rect[0], device_rect[2])
        by2 = max(device_rect[1], device_rect[3])
        for hit_x1, hit_y1, hit_x2, hit_y2 in device_hits:
            if hit_x1 < bx1:
                bx1 = hit_x1
            if hit_y1 < by1:
                by1 = hit_y1
            if hit_x2 > bx2:
                bx2 = hit_x2
            if hit_y2 > by2:
                by2 = hit_y2
        bx1 = max(0.0, bx1 - pad)
        by1 = max(0.0, by1 - pad)
        bx2 = min(float(sw), bx2 + pad)
        by2 = min(float(sh), by2 + pad)
        bounds = (bx1, by1, bx2, by2)
        entry = self._area_overlay_cache.get(page)
        if entry is not None and entry[1] == key:
            return entry[0]
        old_bounds = None
        if entry is not None and entry[0].get_width() == sw and entry[0].get_height() == sh:
            overlay = entry[0]
            if len(entry) >= 3:
                old_bounds = entry[2]
        else:
            overlay = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
        ctx = cairo.Context(overlay)
        ctx.set_operator(cairo.Operator.CLEAR)
        if old_bounds is None:
            ctx.rectangle(0, 0, sw, sh)
            ctx.fill()
        else:
            for clear_rect in (old_bounds, bounds):
                clear_x1, clear_y1, clear_x2, clear_y2 = clear_rect
                ctx.rectangle(clear_x1, clear_y1,
                              clear_x2 - clear_x1, clear_y2 - clear_y1)
                ctx.fill()
        ctx.set_operator(cairo.Operator.OVER)
        for x1, y1, x2, y2 in device_hits:
            ctx.rectangle(x1, y1, x2 - x1, y2 - y1)
        ctx.set_source_rgba(selected_color.red, selected_color.green,
                            selected_color.blue, ColorManager.OPACITY_AREA_HIT)
        ctx.fill()
        x1, y1, x2, y2 = device_rect
        ctx.rectangle(x1, y1, x2 - x1, y2 - y1)
        ctx.set_source_rgba(fill_color.red, fill_color.green,
                            fill_color.blue, ColorManager.OPACITY_AREA_FILL)
        ctx.fill_preserve()
        ctx.set_source_rgba(stroke_color.red, stroke_color.green,
                            stroke_color.blue, ColorManager.OPACITY_AREA_STROKE)
        ctx.set_line_width(stroke_width)
        ctx.stroke()
        self._area_overlay_cache[page] = (overlay, key, bounds)
        return overlay

    def draw_area_selection(self, ctx, page_number, area_color):
        '''绘制 AI 框选；area_color 仅用于判断本帧是否需要取色/绘制。'''
        selection = self.preview.get_area_draw_data()
        if area_color is None or selection is None or selection['page'] != page_number:
            return
        layout = self.preview.layout
        rendered = self.page_renderer.rendered_pages.get(page_number)
        surface = rendered[0] if rendered is not None else None
        if isinstance(surface, cairo.ImageSurface):
            overlay = self._get_area_overlay(page_number, selection, layout,
                                             surface.get_width(), surface.get_height())
            if overlay is not None:
                entry = self._area_overlay_cache.get(page_number)
                clip_rect = (entry[2] if entry is not None and len(entry) >= 3
                             and entry[0] is overlay else None)
                self._paint_device_overlay(ctx, overlay, layout, page_number,
                                           surface.get_width(), surface.get_height(),
                                           clip_rect=clip_rect)
                return
        # 纹理未就绪时的短暂矢量回退，同样使用语义色令牌。
        scale = layout.scale_factor
        fill_color = ColorManager.get_ui_color('setzer_overlay_accent')
        selected_color = ColorManager.get_ui_color('setzer_accent_selected')
        stroke_color = ColorManager.get_ui_color('setzer_focus_ring')
        for rect in list(selection.get('line_rects') or []) + list(selection.get('image_rects') or []):
            x1, y1, x2, y2 = rect
            ctx.rectangle(x1 * scale, y1 * scale, (x2 - x1) * scale, (y2 - y1) * scale)
        ctx.set_source_rgba(selected_color.red, selected_color.green,
                            selected_color.blue, ColorManager.OPACITY_AREA_HIT)
        ctx.fill()
        x1, y1, x2, y2 = selection['rect']
        ctx.rectangle(x1 * scale, y1 * scale, (x2 - x1) * scale, (y2 - y1) * scale)
        ctx.set_source_rgba(fill_color.red, fill_color.green,
                            fill_color.blue, ColorManager.OPACITY_AREA_FILL)
        ctx.fill_preserve()
        ctx.set_source_rgba(stroke_color.red, stroke_color.green,
                            stroke_color.blue, ColorManager.OPACITY_AREA_STROKE)
        ctx.set_line_width(1.0)
        ctx.stroke()

    def ease(self, factor): return (factor - 1)**3 + 1

    # --- Context-menu actions -------------------------------------------------

    def _render_page_surface(self, page_number, scale=None):
        '''Render a single page to a cairo surface at the given scale.

        Honors the current preview rotation. Used by "Copy Page as Image" and
        "Save Page as Image".
        '''
        doc = self.preview.poppler_document
        if doc is None: return (None, 0, 0)
        page = doc.get_page(page_number)
        pw, ph = page.get_size()
        rotation = self.preview.rotation
        if rotation in (90, 270):
            sw, sh = ph, pw
        else:
            sw, sh = pw, ph
        if scale is None:
            layout_scale = self.preview.layout.scale_factor if self.preview.layout is not None else 1.0
            scale = max(layout_scale, 2.0)
        fit = fit_raster_size(sw, sh, scale, DISPLAY_MAX_RASTER_BYTES)
        if fit is None or fit[3]:
            return (None, 0, 0)
        surf_w, surf_h, scale, _clamped = fit
        surface = cairo.ImageSurface(cairo.Format.ARGB32, surf_w, surf_h)
        ctx = cairo.Context(surface)
        if rotation == 0:
            ctx.scale(scale, scale)
            page.render(ctx)
        else:
            ctx.translate(surf_w / 2.0, surf_h / 2.0)
            ctx.rotate(math.radians(rotation))
            ctx.translate(-pw * scale / 2.0, -ph * scale / 2.0)
            ctx.scale(scale, scale)
            page.render(ctx)
        return (surface, surf_w, surf_h)

    def render_region_texture(self, page_number, rect, scale=None):
        '''把 PDF 页面区域（未旋转 top-down points）渲染为 Gdk.Texture。

        复用整页渲染的旋转/缩放逻辑，再按旋转后的页面局部坐标裁剪区域。
        区域无效、文档不可用或尺寸超限时返回 None。
        '''
        doc = self.preview.poppler_document
        if doc is None:
            return None
        try:
            if not isinstance(rect, (tuple, list)) or len(rect) != 4:
                return None
            x1, y1, x2, y2 = [float(value) for value in rect]
            if not all(math.isfinite(value) for value in (x1, y1, x2, y2)):
                return None
            if x2 <= x1 or y2 <= y1:
                return None
            page = doc.get_page(page_number)
            pw, ph = page.get_size()
            rotation = self.preview.rotation
            if rotation in (90, 270):
                sw, sh = ph, pw
            else:
                sw, sh = pw, ph
            if scale is None:
                layout_scale = (self.preview.layout.scale_factor
                                if self.preview.layout is not None else 1.0)
                scale = max(layout_scale, 2.0)
            fit = fit_raster_size(sw, sh, scale, DISPLAY_MAX_RASTER_BYTES)
            if fit is None or fit[3]:
                return None
            surf_w, surf_h, actual_scale, _clamped = fit
            surface = cairo.ImageSurface(cairo.Format.ARGB32, surf_w, surf_h)
            ctx = cairo.Context(surface)
            if rotation == 0:
                ctx.scale(actual_scale, actual_scale)
                page.render(ctx)
            else:
                ctx.translate(surf_w / 2.0, surf_h / 2.0)
                ctx.rotate(math.radians(rotation))
                ctx.translate(-pw * actual_scale / 2.0, -ph * actual_scale / 2.0)
                ctx.scale(actual_scale, actual_scale)
                page.render(ctx)
            first = annotation_geometry.original_point_to_page_local(
                (x1, y1), (pw, ph), rotation, actual_scale)
            second = annotation_geometry.original_point_to_page_local(
                (x2, y2), (pw, ph), rotation, actual_scale)
            left = max(0, int(math.floor(min(first[0], second[0]))))
            top = max(0, int(math.floor(min(first[1], second[1]))))
            right = min(surf_w, int(math.ceil(max(first[0], second[0]))))
            bottom = min(surf_h, int(math.ceil(max(first[1], second[1]))))
            if right <= left or bottom <= top:
                return None
            pixbuf = Gdk.pixbuf_get_from_surface(
                surface, left, top, right - left, bottom - top)
            if pixbuf is None:
                return None
            return Gdk.Texture.new_for_pixbuf(pixbuf)
        except Exception:
            return None

    def _show_page_image_too_large(self):
        toast_helpers.show(
            _('This page is too large to copy or save as an image.'),
            timeout=5, throttle_ms=5000, key='page_image_too_large')

    def copy_page_image(self, page_number):
        surface, w, h = self._render_page_surface(page_number)
        if surface is None:
            self._show_page_image_too_large()
            return
        pixbuf = Gdk.pixbuf_get_from_surface(surface, 0, 0, w, h)
        if pixbuf is None: return
        Gdk.Display.get_default().get_clipboard().set_content(Gdk.ContentProvider.new_for_pixbuf(pixbuf))

    def save_page_image(self, page_number):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Save Image As'))
        dialog.set_initial_name('page-{:03d}.png'.format(page_number + 1))
        file_filter = Gtk.FileFilter()
        file_filter.set_name('PNG')
        file_filter.add_mime_type('image/png')
        dialog.set_default_filter(file_filter)
        window = self.view.get_root()
        dialog.save(window, None, self._on_save_image_response, page_number)

    def _on_save_image_response(self, dialog, result, page_number):
        try:
            file = dialog.save_finish(result)
        except Exception:
            return
        if file is None: return
        path = file.get_path()
        if path is None: return
        surface, w, h = self._render_page_surface(page_number)
        if surface is None:
            self._show_page_image_too_large()
            return
        try:
            surface.write_to_png(path)
        except Exception:
            pass

    def print_pdf(self):
        '''通过系统打印对话框打印生成的 PDF（issue #261）。

        注意：刻意不走 Gtk.PrintOperation 的 PRINT_DIALOG 动作。在委托
        xdg-desktop-portal 的系统上（Ubuntu 26.04 / GNOME 50 实测），该动作会把
        打印流程整体交给 xdg-desktop-portal-gnome，而后者要求会话总线上存在可
        激活的 org.gnome.Papers 打印预览服务；缺这个服务时任务被**静默丢弃**——
        假脱机文件写出来了、所有信号正常、done 返回无错误，但任务永远不提交给
        cupsd（本机 /var/log/cups/access_log 无任何 Print-Job 记录）。

        这里改为直接弹 Gtk.PrintUnixDialog（打印机枚举、份数、纸张等能力与
        原生一致，且不经过门户），用户确认后用 Poppler 把已生成的 PDF 按所选
        纸张重排进临时 spool 文件，再用 Gtk.PrintJob 经 libcups 直接提交。
        该链路已在本机验证：CUPS access_log 出现 Print-Job，输出正常。
        '''
        if self.preview.poppler_document is None:
            return
        # 已有打印对话框打开时不重复弹，直接置前。
        if getattr(self, '_print_dialog', None) is not None:
            self._print_dialog.present()
            return

        dialog = Gtk.PrintUnixDialog.new(_('Print'), self.view.get_root())
        dialog.set_modal(True)
        # 恢复上次保存的打印偏好（沿用旧版打印功能的两份 ini，用户无感迁移）。
        settings, page_setup = self._load_print_prefs()
        if settings is not None:
            dialog.set_settings(settings)
        if page_setup is not None:
            dialog.set_page_setup(page_setup)
        dialog.connect('response', self._on_print_dialog_response)
        dialog.present()
        self._print_dialog = dialog

    PRINT_SETTINGS_FILE = 'print-settings.ini'
    PAGE_SETUP_FILE = 'page-setup.ini'

    def _load_print_prefs(self):
        '''读取持久化的 PrintSettings / PageSetup；缺失或损坏时返回 (None, None)。'''
        from setzer.app.service_locator import ServiceLocator
        config = ServiceLocator.get_config_folder()
        settings = None
        page_setup = None
        try:
            path = os.path.join(config, self.PRINT_SETTINGS_FILE)
            if os.path.exists(path):
                settings = Gtk.PrintSettings.new_from_file(path)
        except Exception:
            settings = None
        try:
            path = os.path.join(config, self.PAGE_SETUP_FILE)
            if os.path.exists(path):
                page_setup = Gtk.PageSetup.new_from_file(path)
        except Exception:
            page_setup = None
        return (settings, page_setup)

    def _save_print_prefs(self, settings, page_setup):
        '''打印偏好落盘，下次打开打印对话框时恢复。失败静默（非关键路径）。'''
        try:
            from setzer.app.service_locator import ServiceLocator
            config = ServiceLocator.get_config_folder()
            if settings is not None:
                settings.to_file(os.path.join(config, self.PRINT_SETTINGS_FILE))
            if page_setup is not None:
                page_setup.to_file(os.path.join(config, self.PAGE_SETUP_FILE))
        except Exception:
            pass

    def _on_print_dialog_response(self, dialog, response):
        settings = dialog.get_settings()
        page_setup = dialog.get_page_setup()
        printer = dialog.get_selected_printer()
        dialog.destroy()
        self._print_dialog = None

        if response != Gtk.ResponseType.OK:
            return
        self._save_print_prefs(settings, page_setup)

        if printer is None:
            self._show_print_error(_('No printer available'))
            return

        spool_path = self._write_print_spool(page_setup)
        if spool_path is None:
            self._show_print_error(_('Could not prepare print data'))
            return

        job_name = self.preview.document.get_displayname()
        if not job_name:
            job_name = _('Document')
        job = Gtk.PrintJob.new(job_name, printer, settings, page_setup)
        job.set_source_file(spool_path)
        self._print_job_spool_path = spool_path
        job.send(self._on_print_job_sent)

    def _show_print_error(self, message):
        # 「非必要不打扰」：打印失败是无须选择的被动结果，走 toast 不弹模态。
        toast_helpers.show(
            _('Printing failed: {message}').format(message=message),
            timeout=5, throttle_ms=8000, key='print_error')

    def _write_print_spool(self, page_setup):
        '''把当前 PDF 按目标纸张逐页重排进临时 PDF，作为提交给 CUPS 的打印数据。

        返回 spool 文件路径；无 PDF 或写盘失败返回 None。页面居中、等比缩放
        适配纸张（与 GtkPrintOperation 内置行为一致）。
        '''
        doc = self.preview.poppler_document
        if doc is None:
            return None

        if page_setup is not None:
            paper_w = page_setup.get_page_width(Gtk.Unit.POINTS)
            paper_h = page_setup.get_page_height(Gtk.Unit.POINTS)
        else:
            paper_w, paper_h = doc.get_page(0).get_size()
        if paper_w <= 0 or paper_h <= 0:
            return None

        path = None
        try:
            fd, path = tempfile.mkstemp(prefix='setzer-print-', suffix='.pdf')
            os.close(fd)
            surface = cairo.PDFSurface(path, paper_w, paper_h)
            for page_number in range(doc.get_n_pages()):
                page = doc.get_page(page_number)
                page_w, page_h = page.get_size()
                if page_w <= 0 or page_h <= 0:
                    continue
                ctx = cairo.Context(surface)
                scale = min(paper_w / page_w, paper_h / page_h)
                ctx.translate((paper_w - page_w * scale) / 2.0,
                              (paper_h - page_h * scale) / 2.0)
                ctx.scale(scale, scale)
                page.render(ctx)
                ctx.show_page()
            surface.finish()
            return path
        except Exception:
            if path is not None:
                try:
                    os.unlink(path)
                except Exception:
                    pass
            return None

    def _on_print_job_sent(self, job, error, user_data=None):
        '''Gtk.PrintJob.send 完成回调：error 非 None 时弹窗告知。'''
        spool_path = getattr(self, '_print_job_spool_path', None)
        if spool_path is not None:
            try:
                os.unlink(spool_path)
            except Exception:
                pass
            self._print_job_spool_path = None
        if error is not None:
            message = error.message if hasattr(error, 'message') else str(error)
            self._show_print_error(message)


