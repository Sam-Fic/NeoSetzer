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

import math

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, GLib, Graphene
from gi.repository import Adw

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import animation_prefs
from setzer.helpers import toast
from setzer.widgets.scrolling_widget.scrolling_widget import ScrollingWidget
from setzer.document.preview.preview_magnifier import PreviewMagnifier

# 侧栏宽度动画期间临时给预览卡片填充画布底色的样式，每个 display 只注册
# 一次，避免每次开合都重新注册 provider 触发全局样式重算。
_ANIM_BG_PROVIDERS = {}


def _get_animation_bg_provider(display):
    provider = _ANIM_BG_PROVIDERS.get(display)
    if provider is not None:
        return provider
    try:
        provider = Gtk.CssProvider()
        provider.load_from_data(
            '.preview-sidebar-anim-bg { background-color: @view_bg_color; '
            'background-image: none; }'.encode())
        Gtk.StyleContext.add_provider_for_display(
            display, provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        _ANIM_BG_PROVIDERS[display] = provider
    except Exception:
        provider = None
    return provider


class PageIndicatorButton(Gtk.Button):
    '''页码徽章按钮：内嵌数字的小型按钮，整体作为一个 Gtk widget，
    数字自动居中（不再像之前那样分别用 cairo 画圆 + Pango 算位置放数字，
    数字容易偏离圆心）。

    主题集成：背景 / 前景色由 CSS .page-indicator-button 统一走标准语义色
    （@popover_bg_color + @window_fg_color，明暗主题自动适配），hover / active
    等交互态由 GTK 处理，Python 不需要查 ColorManager。

    位置与显隐：实际放上画布定位层（Gtk.Fixed）的是外层 Gtk.Revealer
    （fade in/out 容器），按钮是 revealer 的子元素。view 在滚动时实时
    用画布坐标 move 定位 revealer + set_reveal_child()，按钮本身不参与
    定位/显隐。不用 Gtk margin 定位：margin 是 gint16（上限 32767px），
    长 PDF 高缩放下 page_top 会超限导致定位失败。

    点击：view 把 'clicked' 信号统一接走，从 button.get_page_number()
    读出 1-based 页码，回调给 PreviewPresenter 滚动到该页顶部。'''

    def __init__(self):
        super().__init__()
        self.add_css_class('page-indicator-button')
        self.add_css_class('heading')
        # §4.3：按钮不得 set_can_focus(False) 关键盘可达。徽章常驻 Tab 可达
        # （屏幕阅读器/键盘用户点页码的路径），只压鼠标点击抢焦点——否则
        # 点徽章后编辑器失去焦点。滚动瞬间才显示的行为不变。
        self.set_focus_on_click(False)
        # tooltip / 无障碍名不在这里设：未分配页码的按钮不会 reveal（调用方
        # 先 set_page_number 再 set_reveal_child），语义文案随页码在
        # set_page_number 里更新，让每个徽章可区分。
        self._label = Gtk.Label()
        self._label.set_label('1')
        self.set_child(self._label)
        self._page_number = None
        self._badge_width = None

    def set_page_number(self, page_number_1based):
        '''更新页码。同步设置内部缓存和 label 文本。

        注意要按这个顺序：先改 _page_number 再 set_text。万一 set_text
        触发了重新布局导致 draw 在老 _page_number 上画了错误数字，
        设置 _page_number 在前可避免这种情况。

        tooltip 与无障碍名带页码：固定文案「Scroll this page to the top」
        对屏幕阅读器每个按钮听起来一样，带页码才能区分（§4.3）。'''
        if self._page_number == page_number_1based:
            return
        self._page_number = page_number_1based
        self._badge_width = None
        self._label.set_text(str(page_number_1based))
        accessible_text = _('Scroll page {} to the top').format(page_number_1based)
        self.set_tooltip_text(accessible_text)
        self.update_property([Gtk.AccessibleProperty.LABEL], [accessible_text])

    def get_page_number(self):
        return self._page_number


class TargetBarRevealer(Gtk.Widget):
    '''单行提示条的缓动滑入容器，替代 Gtk.Revealer 的 SLIDE_UP。

    Gtk.Revealer 的曲线固定为 ease-out-cubic。本控件用 ease-out-quad 自绘
    竖直展开：减速更明显、尾段更短，150–200ms 范围内不会读成「先冲后蹭」。

    measure/size_allocate 只按 progress 缩放竖直尺寸，子控件始终按完整自然
    高度分配、顶部对齐，配合 overflow HIDDEN 裁剪——视觉上等同于 SLIDE_UP，
    文字不会被压缩或省略。对外方法与 Gtk.Revealer 同名，调用方无需区分。
    '''

    _DURATION_MS = 180
    _EASING = Adw.Easing.EASE_OUT_QUAD

    def __init__(self):
        Gtk.Widget.__init__(self)
        self._child = None
        self._progress = 0.0
        self._target = 0.0
        self._animation = None
        self._progress_handler = None
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_accessible_role(Gtk.AccessibleRole.GROUP)

    def set_progress_handler(self, handler):
        '''每帧进度回调（0..1），供宿主同步卡片底边距等伴随几何。'''
        self._progress_handler = handler

    def set_child(self, child):
        if self._child is child:
            return
        if self._child is not None:
            self._child.unparent()
        self._child = child
        if child is not None:
            child.set_parent(self)
            child.set_child_visible(self._progress > 0)
        self.queue_resize()

    def get_child(self):
        return self._child

    def set_reveal_child(self, reveal):
        target = 1.0 if reveal else 0.0
        if target == self._target:
            return
        self._target = target
        self._animate_to(target)

    def get_reveal_child(self):
        return self._target != 0.0

    def get_child_revealed(self):
        return self._progress == self._target

    def _animate_to(self, target):
        if self._animation is not None:
            self._animation.pause()
            self._animation = None
        # 与 Gtk.Revealer 一致：只在启动时读一次减弱动画偏好。
        if animation_prefs.is_reduced() or self._progress == target:
            self._set_progress(target)
            return
        animation = Adw.TimedAnimation.new(
            self, self._progress, target, self._DURATION_MS,
            Adw.CallbackAnimationTarget.new(self._set_progress))
        animation.set_easing(self._EASING)
        animation.connect('done', self._on_animation_done)
        # widget 未 mapped 或全局关闭动画时，play() 会同步 skip 并立刻发
        # done；必须先存引用，done 的身份判断才能通过。
        self._animation = animation
        animation.play()

    def _on_animation_done(self, animation):
        if animation is not self._animation:
            return
        self._animation = None
        self._set_progress(self._target)

    def _set_progress(self, value):
        self._progress = value
        if self._child is not None:
            self._child.set_child_visible(value > 0)
        if self._progress_handler is not None:
            self._progress_handler(value)
        self.queue_resize()

    def do_measure(self, orientation, for_size):
        if self._child is None or not self._child.get_visible():
            return (0, 0, -1, -1)
        measured = self._child.measure(orientation, for_size)
        minimum, natural = measured[0], measured[1]
        if orientation == Gtk.Orientation.VERTICAL:
            minimum = math.ceil(minimum * self._progress)
            natural = math.ceil(natural * self._progress)
        return (minimum, natural, -1, -1)

    def do_size_allocate(self, width, height, baseline):
        if self._child is None:
            return
        measured = self._child.measure(Gtk.Orientation.VERTICAL, width)
        self._child.allocate(width, measured[1], -1, None)

    def do_dispose(self):
        if self._animation is not None:
            self._animation.pause()
            self._animation = None
        if self._child is not None:
            self._child.unparent()
            self._child = None
        Gtk.Widget.do_dispose(self)


class PreviewView(Gtk.Box):

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.add_css_class('preview')

        self.content = ScrollingWidget()
        self.drawing_area = self.content.content
        # 侧栏动画期间冻结几何时的覆盖值（见 PreviewController）：
        # viewport_width 用于按最终视口宽一次性算好布局；canvas_width 用于
        # 撑住绘图区宽度，避免视口逐帧变化导致画布重分配与整幅重绘。
        self._animation_layout_viewport_width = None
        self._animation_canvas_width = None
        self._animation_saved_canvas_halign = None
        self._animation_bg_provider = None
        # 侧栏宽度动画期间：把当前可见预览抓成纹理覆盖层并按视口宽度缩放，
        # 隐藏真实 PDF 画布，避免每帧重排/重绘大画布导致宽度变化掉帧。
        self._sidebar_snapshot_picture = None
        self._sidebar_snapshot_size = None
        self._sidebar_snapshot_scaled = False
        self._sidebar_snapshot_tick_id = None
        self._sidebar_snapshot_last_size = None
        self._sidebar_snapshot_cover_timeout_id = None
        self._sidebar_snapshot_resize_reuse = False
        self._sidebar_snapshot_hold = False
        self._sidebar_snapshot_release_delay = 0
        self._sidebar_snapshot_bottom_picture = None
        self._sidebar_snapshot_bottom_size = None

        self.blank_slate = BlankSlateView()
        # Diff 档的空状态页：没有结果时不是"什么都没有"，而是明确告诉
        # 用户"在比什么、怎么取基线、为什么没结果"。这是把"出现时机不可
        # 预测"变成可预期入口的那一半——档位恒在，页内说明永远可查。
        self.diff_empty = DiffEmptyView()

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.add_named(self.blank_slate, 'blank_slate')
        self.stack.add_named(self.diff_empty, 'diff_empty')
        self.stack.add_named(self.content.view, 'pdf')

        self.overlay = Gtk.Overlay()
        self.overlay.set_vexpand(True)
        self.overlay.set_child(self.stack)

        # 预览卡片：圆角矩形包裹 PDF 内容。外边距/底色/圆角由预览内容区的
        # 外框（PreviewPanelView.content_frame）统一承担，这里只负责裁剪。
        self.card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card_box.set_hexpand(True)
        self.card_box.set_vexpand(True)
        self.card_box.add_css_class('preview-card')
        self.card_box.set_overflow(Gtk.Overflow.HIDDEN)
        self.card_box.append(self.overlay)

        # 构建失败回退到旧 PDF 时，预览角落显示错误图标（右上角）。
        self.error_badge = Gtk.Image(icon_name='dialog-warning-symbolic')
        self.error_badge.set_halign(Gtk.Align.END)
        self.error_badge.set_valign(Gtk.Align.START)
        self.error_badge.set_margin_top(UIZoomManager.scale_px(6))
        self.error_badge.set_margin_end(UIZoomManager.scale_px(6))
        self.error_badge.set_can_target(False)
        self.error_badge.set_tooltip_text(_('PDF Build Failed, Showing Previous Version'))
        self.error_badge.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('PDF Build Failed, Showing Previous Version')])
        self.error_badge.add_css_class('error-badge')
        self.error_badge.set_visible(False)
        self.overlay.add_overlay(self.error_badge)

        # 滚动时显示的页码徽章：现在是真正的 Gtk.Button（见 PageIndicatorButton），
        # 每个按钮放在画布 overlay 里、跟着对应页的纸张一起随滚动平移。
        # 滚动期间显示，静止 1500ms 后自动隐藏（由 _page_indicator_hide_id 控制）。
        # 旧实现是在 PreviewPresenter.draw() 用 cairo 现画圆 + Pango 摆数字，
        # 数字与圆分开绘制，主题色需手动从 ColorManager 取，现在改成原生按钮后
        # 这些问题都不存在了。
        self._page_indicator_visible = False
        self._page_indicator_hide_id = None
        # 1500ms 是「过几秒」与「不打扰」的折衷:
        # 800ms 偏短(数字未看清就消失),3000ms 偏长(长期挡视觉焦点)。
        self._page_indicator_hide_delay_ms = 1500
        # 预创建按钮池：每个可见页用 1 个。最大并发可见页数一般 3-7,
        # 但用户缩小缩放时可能更多;16 足够覆盖大多数屏幕,内存开销可忽略。
        # 池的好处是滚动时不用反复 add/remove widget（GTK widget 构造有成本）。
        self._max_indicator_buttons = 16
        # 淡入淡出动画：每个按钮外层套一个 Gtk.Revealer，revealer 是画布
        # overlay 的子（负责定位 + 显隐动画），按钮是 revealer 的子（负责
        # 数字 / 主题色 / 点击）。set_reveal_child(True/False) 触发交叉淡
        # 入淡出过渡，无需手动做定时器 / opacity 计算。
        self._page_indicator_fade_ms = 200
        self._page_indicator_buttons = []
        self._page_indicator_revealers = []
        # 注意:循环变量不能用 `_`!Python 编译器只要在函数体内看到
        # `for _ in ...`(或任何给 `_` 赋值的语句)就把整个函数的 `_` 都
        # 标成局部变量,导致本函数前面所有 `_('msgid')` gettext 调用
        # 报 UnboundLocalError。这里用 `_i` 显式避开冲突。
        for _i in range(self._max_indicator_buttons):
            btn = PageIndicatorButton()
            revealer = Gtk.Revealer()
            # CROSSFADE:透明度过渡,比 slide 系列更适合"圆角徽章浮在页面
            # 上"这种小元素(滑动方向感不强,容易让人误以为在重排)。
            animation_prefs.set_transition(
                revealer, Gtk.RevealerTransitionType.CROSSFADE,
                self._page_indicator_fade_ms)
            # 定位：revealer 放在画布定位层（Gtk.Fixed）里，由
            # _update_indicator_button_positions 用画布坐标 move 到对应页
            # 右上角。不能用 Gtk margin 定位（gint16 上限 32767px，长 PDF
            # 高缩放下 page_top 超限会定位失败）。
            revealer.set_can_focus(False)
            revealer.set_child(btn)
            # 初始为不可见,等首次 show_page_indicator 时再 reveal。
            revealer.set_reveal_child(False)
            self._page_indicator_buttons.append(btn)
            self._page_indicator_revealers.append(revealer)
            self.content.add_overlay_widget(revealer)
            btn.connect('clicked', self._on_indicator_button_clicked)
        # 外部（presenter）注册的点击回调：收到 (page_number_1based,)
        self._on_page_indicator_clicked = None

        # 放大镜浮窗（按住左键显示）：挂在画布 overlay 层，画布坐标定位、
        # 随滚动平移。can_target=False 不拦截指针事件，交互全部由
        # PreviewController 驱动（press/hover/release → present/dismiss）。
        self.magnifier = PreviewMagnifier()
        self.content.add_overlay_widget(self.magnifier)
        # 注入画布定位函数：Gtk margin 有 int16 上限，长 PDF 高缩放下画布
        # 坐标会超限，放大镜与页码徽章统一走 Gtk.Fixed 的 float 坐标定位。
        self.magnifier.set_positioner(self.content.move_overlay_widget)

        # toast 宿主由 PreviewPanelPresenter 注入面板级 ToastOverlay（位于
        # 页码/缩放胶囊之上）；未注入（测试桩等）时回退主窗口 toast_overlay。
        # 外部 PDF 变更不用 toast，走 Adw.Banner 持续提示。
        self.toast_overlay = None
        # 一条失败链只提示一次 toast：错误徽章常驻，提示消失也不丢状态。
        self._pdf_load_failed_toast_shown = False

        # 内容容器：持续状态 Banner + 预览卡片 + 提示语上下排列。
        # 只有 external_pdf_banner 走 Banner——那是**持续**状态（当前显示的
        # 不是最新 PDF），提示消失后用户就无从得知。AI diff 的"AI 改了几处"
        # 是瞬时反馈：可重复查看的入口是工具栏分段控件的 diff 档（与结果同
        # 生命周期），所以用 toast 通知（见 presenter），不占版面。
        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_box.set_vexpand(True)

        self.external_pdf_banner = Adw.Banner()
        self.external_pdf_banner.set_revealed(False)
        self.external_pdf_banner.set_button_label(_('Reload Preview'))
        self.external_pdf_banner.connect('button-clicked', self._on_external_pdf_banner_clicked)
        self._on_external_pdf_reload_requested = None
        self.content_box.append(self.external_pdf_banner)
        self.content_box.append(self.card_box)

        # 链接目标提示：位于卡片下方（与编辑器状态栏同款设计）。
        # 注意：revealer 不加入 self 的 widget tree，而是由 PreviewPanelPresenter
        # 在文档切换时挂到 PreviewPanelView 层级（stack 之外），避免被 stack 的
        # overflow:HIDDEN 裁剪到圆角内。
        # 不用 Gtk.Revealer：它的曲线固定且尾段偏拖沓。TargetBarRevealer
        # 用 ease-out-quad；挂载时由 presenter 把进度回调接到面板外框，
        # 卡片底边距与滑入共用同一时钟。
        self.target_label_revealer = TargetBarRevealer()
        self.target_label_revealer.add_css_class('preview-target-bar')

        self.target_label = Gtk.Label()
        self.target_label.add_css_class('caption')
        self.target_label.add_css_class('dimmed')
        self.target_label.set_halign(Gtk.Align.START)
        self.target_label.set_can_target(False)
        self.target_label.add_css_class('preview-target-label')
        self.target_label_revealer.set_child(self.target_label)
        self.target_label_revealer.set_reveal_child(False)

        self.append(self.content_box)

        self._current_link_target = None
        self._link_target_at_top = False
        self.set_link_target_string('')

    def get_viewport_width(self):
        '''滚动视口实际宽度（css px）。卡片外边距已上移到预览内容区的
        外框上，不再计入 PreviewView 宽度；绘制端、page_size 与点击反算
        统一用视口宽（content.width），避免滚动条等差异引入水平偏移。'''
        override = getattr(self, '_animation_layout_viewport_width', None)
        if override:
            return override
        width = self.content.width
        if width and width > 0:
            return width
        return self.get_allocated_width()

    def _set_sidebar_animation_centering(self, centered):
        '''左栏打开使预览视口变窄时，画布比当前视口窄：把画布水平居中，
        并把卡片背景暂时填充为画布底色，避免两侧露出卡片色差；这样动画
        帧里不需要每帧改变横向滚动偏移。'''
        canvas = getattr(getattr(self, 'content', None), 'canvas', None)
        if canvas is None:
            return
        if centered:
            if self._animation_saved_canvas_halign is None:
                self._animation_saved_canvas_halign = canvas.get_halign()
                canvas.set_halign(Gtk.Align.CENTER)
            self._ensure_sidebar_animation_background()
        else:
            saved = self._animation_saved_canvas_halign
            if saved is not None:
                self._animation_saved_canvas_halign = None
                canvas.set_halign(saved)
            self._clear_sidebar_animation_background()

    def _ensure_sidebar_animation_background(self):
        display = self.get_display()
        if display is None:
            return
        provider = _get_animation_bg_provider(display)
        if provider is None:
            return
        self._animation_bg_provider = provider
        self.card_box.add_css_class('preview-sidebar-anim-bg')

    def _clear_sidebar_animation_background(self):
        if self._animation_bg_provider is None:
            return
        self._animation_bg_provider = None
        try:
            self.card_box.remove_css_class('preview-sidebar-anim-bg')
        except Exception:
            pass

    def set_sidebar_animation_geometry_override(self, viewport_width, canvas_width):
        '''侧栏动画期间：按最终视口宽算布局，同时固定画布宽度避免逐帧重绘。'''
        self._animation_layout_viewport_width = viewport_width
        self._animation_canvas_width = canvas_width
        try:
            actual_viewport = float(self.content.width or 0)
        except Exception:
            actual_viewport = 0.0
        centered = bool(actual_viewport and canvas_width < actual_viewport - 0.5)
        self._set_sidebar_animation_centering(centered)

    def clear_sidebar_animation_geometry_override(self):
        self._animation_layout_viewport_width = None
        self._animation_canvas_width = None
        self._set_sidebar_animation_centering(False)

    def get_animation_canvas_width_override(self):
        return getattr(self, '_animation_canvas_width', None)

    def is_sidebar_animation_snapshot_active(self):
        return getattr(self, '_sidebar_snapshot_picture', None) is not None

    def start_sidebar_animation_snapshot(self, stretch_to_width=False,
                                         capture_height=None, hold=False,
                                         pixel_scale=1.0):
        '''侧栏动画期间用静态纹理代替实时 PDF 画布。

        stretch_to_width 为 True（fit_to_width / fit_to_text_width）时按当前
        预览宽度相对快照宽度等比缩放整张纹理，视觉上等价于页面随宽度缩放；
        其余缩放模式保持原尺寸居中裁剪。capture_height 可大于视口高，额外
        抓取视口下方内容，避免等比缩小时底部出现空白。'''
        if self.is_sidebar_animation_snapshot_active():
            return True
        try:
            viewport_w = int(self.content.view.get_width() or 0)
            viewport_h = int(self.content.view.get_height() or 0)
            if viewport_w <= 1 or viewport_h <= 1:
                viewport_w = self.overlay.get_width()
                viewport_h = self.overlay.get_height()
            width = viewport_w
            height = viewport_h
            if width <= 1 or height <= 1:
                return False
            capture_h = height
            if capture_height is not None:
                try:
                    capture_h = max(height, int(round(capture_height)))
                except (TypeError, ValueError):
                    capture_h = height
            native = self.get_native()
            if native is None:
                return False
            try:
                pixel_scale = max(1.0, min(3.0, float(pixel_scale)))
            except (TypeError, ValueError):
                pixel_scale = 1.0
            tex_w = max(1.0, float(width) * pixel_scale)
            tex_h = max(1.0, float(height) * pixel_scale)
            texture = None
            bottom_texture = None
            node = None
            try:
                # 只抓绘制区（页面内容+背景），避开 Fixed 上未分配的覆盖图标。
                canvas = self.content.content
                canvas_w = int(canvas.get_width() or 0)
                canvas_h = int(canvas.get_height() or 0)
                if canvas_w > 1 and canvas_h > 1:
                    paintable = Gtk.WidgetPaintable.new(canvas)
                    inner = Gtk.Snapshot()
                    # 只录制一份 1x 节点，再按区域用不同倍率渲染：
                    # 视口区域高倍超采样保证放大清晰，下方额外区域 1x 足够
                    # （只在变窄缩小时显示），显著降低拖动开始的抓取耗时。
                    paintable.snapshot(
                        inner, float(canvas_w), float(canvas_h))
                    node = inner.to_node()
                    if node is not None:
                        renderer = native.get_renderer()
                        try:
                            scroll_x = float(
                                self.content.adjustment_x.get_value())
                            scroll_y = float(
                                self.content.adjustment_y.get_value())
                        except Exception:
                            scroll_x = scroll_y = 0.0

                        def render_region(reg_x, reg_y, reg_w, reg_h,
                                          scale):
                            out_w = max(1.0, float(reg_w) * scale)
                            out_h = max(1.0, float(reg_h) * scale)
                            outer = Gtk.Snapshot()
                            outer.push_clip(Graphene.Rect().init(
                                0, 0, out_w, out_h))
                            outer.save()
                            outer.translate(Graphene.Point().init(
                                -reg_x * scale, -reg_y * scale))
                            outer.scale(scale, scale)
                            outer.append_node(node)
                            outer.restore()
                            outer.pop()
                            clipped = outer.to_node()
                            if clipped is None:
                                return None
                            return renderer.render_texture(
                                clipped,
                                Graphene.Rect().init(0, 0, out_w, out_h))

                        texture = render_region(
                            scroll_x, scroll_y, width, height,
                            pixel_scale)
                        extra_h = capture_h - height
                        if extra_h > 0.5:
                            bottom_texture = render_region(
                                scroll_x, scroll_y + height, width,
                                extra_h, 1.0)
            except Exception:
                texture = None
                bottom_texture = None
            if texture is None:
                # 退路：直接抓整个预览覆盖层（可能没有额外下方内容）。
                capture_h = height
                paintable = Gtk.WidgetPaintable.new(self.overlay)
                snapshot = Gtk.Snapshot()
                paintable.snapshot(snapshot, tex_w, tex_h)
                node = snapshot.to_node()
                if node is None:
                    return False
                renderer = native.get_renderer()
                rect = Graphene.Rect().init(0, 0, tex_w, tex_h)
                texture = renderer.render_texture(node, rect)
                bottom_texture = None
            if texture is None:
                return False

            def make_picture(tex, logical_w, logical_h, margin_top=0):
                pic = Gtk.Picture.new_for_paintable(tex)
                pic.set_content_fit(Gtk.ContentFit.FILL)
                pic.set_halign(Gtk.Align.CENTER)
                pic.set_valign(Gtk.Align.START)
                # 允许缩小：否则 Picture 最小尺寸等于纹理原始像素，
                # 拖动变窄时控件不会跟着尺寸请求收缩。
                pic.set_can_shrink(True)
                pic.set_can_target(False)
                pic.set_size_request(logical_w, logical_h)
                if margin_top:
                    pic.set_margin_top(margin_top)
                self.overlay.add_overlay(pic)
                self.overlay.set_measure_overlay(pic, False)
                return pic

            picture = make_picture(texture, width, height)
            bottom_picture = None
            bottom_size = None
            if bottom_texture is not None:
                bottom_h = capture_h - height
                bottom_picture = make_picture(
                    bottom_texture, width, bottom_h, margin_top=height)
                bottom_size = (width, bottom_h)
            self._sidebar_snapshot_picture = picture
            self._sidebar_snapshot_size = (width, height)
            self._sidebar_snapshot_bottom_picture = bottom_picture
            self._sidebar_snapshot_bottom_size = bottom_size
            self._sidebar_snapshot_scaled = bool(stretch_to_width)
            self._sidebar_snapshot_hold = bool(hold)
            self._sidebar_snapshot_release_delay = 0
            self._sidebar_snapshot_last_size = (width, height)
            self._ensure_sidebar_animation_background()
            self.stack.set_visible(False)
            self._update_sidebar_snapshot_frame()
            if self._sidebar_snapshot_tick_id is None:
                self._sidebar_snapshot_tick_id = self.add_tick_callback(
                    self._on_sidebar_snapshot_tick)
            return True
        except Exception:
            self._end_sidebar_animation_snapshot()
            return False

    def _update_sidebar_snapshot_frame(self):
        picture = self._sidebar_snapshot_picture
        size = self._sidebar_snapshot_size
        if picture is None or size is None:
            return
        snap_w, snap_h = size
        try:
            current_w = float(self.card_box.get_width() or self.get_width() or 0)
        except Exception:
            current_w = 0.0
        if current_w <= 1:
            current_w = float(snap_w)
        if self._sidebar_snapshot_scaled:
            ratio = max(0.2, min(2.5, current_w / float(snap_w)))
        else:
            ratio = 1.0
        new_size = (max(1, int(round(snap_w * ratio))),
                    max(1, int(round(snap_h * ratio))))
        if new_size == self._sidebar_snapshot_last_size:
            return
        self._sidebar_snapshot_last_size = new_size
        picture.set_size_request(new_size[0], new_size[1])
        bottom_picture = getattr(
            self, '_sidebar_snapshot_bottom_picture', None)
        bottom_size = getattr(self, '_sidebar_snapshot_bottom_size', None)
        if bottom_picture is not None and bottom_size is not None:
            bw, bh = bottom_size
            bottom_picture.set_size_request(
                new_size[0], max(1, int(round(bh * ratio))))
            bottom_picture.set_margin_top(new_size[1])

    def release_sidebar_animation_snapshot(self):
        '''手动拖动结束：再更新两帧让缩放追到最终宽度，再交给实时画布重建。'''
        if self._sidebar_snapshot_picture is None:
            return
        self._sidebar_snapshot_hold = False
        self._sidebar_snapshot_release_delay = 2

    def _on_sidebar_snapshot_tick(self, widget, clock):
        if self._sidebar_snapshot_picture is None:
            self._sidebar_snapshot_tick_id = None
            return False
        self._update_sidebar_snapshot_frame()
        if self._sidebar_snapshot_hold:
            return True
        if self._sidebar_snapshot_release_delay > 0:
            self._sidebar_snapshot_release_delay -= 1
            return True
        if not animation_prefs.is_sidebar_animating():
            self._sidebar_snapshot_tick_id = None
            # 先恢复实时画布（被快照盖住，不会闪旧缩放），让 ScrolledWindow
            # 分配出最终视口宽；等 controller 完成这一帧布局重建后再撤掉快照。
            self._sidebar_snapshot_resize_reuse = True
            try:
                if not self.stack.get_visible():
                    self.stack.set_visible(True)
            except Exception:
                pass
            if self._sidebar_snapshot_cover_timeout_id is None:
                self._sidebar_snapshot_cover_timeout_id = GLib.timeout_add(
                    160, self._on_sidebar_snapshot_cover_timeout)
            return False
        return True

    def _on_sidebar_snapshot_cover_timeout(self):
        self._sidebar_snapshot_cover_timeout_id = None
        self.finish_sidebar_animation_snapshot()
        return False

    def consume_sidebar_animation_resize_reuse(self):
        reuse = getattr(self, '_sidebar_snapshot_resize_reuse', False)
        self._sidebar_snapshot_resize_reuse = False
        return reuse

    def finish_sidebar_animation_snapshot(self):
        self._end_sidebar_animation_snapshot()

    def _end_sidebar_animation_snapshot(self):
        self._sidebar_snapshot_tick_id = None
        timeout_id = getattr(self, '_sidebar_snapshot_cover_timeout_id', None)
        self._sidebar_snapshot_cover_timeout_id = None
        if timeout_id is not None:
            try:
                GLib.source_remove(timeout_id)
            except Exception:
                pass
        self._sidebar_snapshot_resize_reuse = False
        self._sidebar_snapshot_hold = False
        self._sidebar_snapshot_release_delay = 0
        picture = self._sidebar_snapshot_picture
        bottom_picture = getattr(
            self, '_sidebar_snapshot_bottom_picture', None)
        self._sidebar_snapshot_picture = None
        self._sidebar_snapshot_size = None
        self._sidebar_snapshot_bottom_picture = None
        self._sidebar_snapshot_bottom_size = None
        self._sidebar_snapshot_scaled = False
        self._sidebar_snapshot_last_size = None
        for pic in (picture, bottom_picture):
            if pic is not None:
                try:
                    self.overlay.remove_overlay(pic)
                except Exception:
                    pass
        try:
            if not self.stack.get_visible():
                self.stack.set_visible(True)
        except Exception:
            pass
        self._clear_sidebar_animation_background()

    def cancel_sidebar_animation_snapshot(self):
        self._end_sidebar_animation_snapshot()

    def set_external_pdf_reload_handler(self, callback):
        '''Register the persistent Banner action owned by PreviewPresenter.'''

        self._on_external_pdf_reload_requested = callback

    def set_toast_overlay(self, overlay):
        '''注入面板级 ToastOverlay（盖过页码/缩放胶囊），None 回退主窗口。'''
        self.toast_overlay = overlay

    def set_external_pdf_state(self, state):
        '''Show or hide the persistent Banner for externally changed PDFs.'''

        state_name = getattr(state, 'value', state)
        messages = {
            'changed': (_('PDF changed on disk'), _('Reload Preview')),
            'unavailable': (_('PDF is no longer available on disk; showing the previous version'), _('Reload Preview')),
            'reload_failed': (_('The changed PDF is not ready yet; showing the previous version'), _('Try Again')),
        }
        message = messages.get(state_name)
        if message is None:
            self.external_pdf_banner.set_revealed(False)
            return
        title, button_label = message
        self.external_pdf_banner.set_title(title)
        self.external_pdf_banner.set_button_label(button_label)
        self.external_pdf_banner.set_revealed(True)

    def _on_external_pdf_banner_clicked(self, banner):
        if self._on_external_pdf_reload_requested is not None:
            self._on_external_pdf_reload_requested()

    def show_pdf_load_failed(self):
        self.error_badge.set_visible(True)
        # 自动构建下连着几次构建失败都会走到这里：错误徽章常驻，toast 只在
        # 一条失败链里说一次；重新加载成功后由 hide_pdf_load_failed 重置。
        if self._pdf_load_failed_toast_shown:
            return
        self._pdf_load_failed_toast_shown = True
        toast.show(_('PDF build failed, showing previous version'),
                   timeout=4, key='pdf_build_failed',
                   overlay=self.toast_overlay)

    def hide_pdf_load_failed(self):
        self.error_badge.set_visible(False)
        self._pdf_load_failed_toast_shown = False

    def set_layout_data(self, layout_data):
        self.layout_data = layout_data

    def set_link_target_string(self, target_string):
        if target_string != self._current_link_target:
            self._current_link_target = target_string
            self.target_label.set_text(target_string)
            # 卡片外观由外层内容区承担，提示条只负责自身滑入滑出。
            self.target_label_revealer.set_reveal_child(target_string != '')

    def set_link_target_at_top(self, at_top):
        '''链接目标提示已在卡片下方，不再需要上下翻转。保留接口兼容。'''

    def set_page_indicator_click_handler(self, callback):
        '''注册点击徽章的回调。callback 签名: callback(page_number_1based)'''
        self._on_page_indicator_clicked = callback

    def show_page_indicator(self, visible_pages=None, layout=None):
        '''请求显示页码徽章,启动(重置)自动隐藏定时器。

        visible_pages: 当前可见页的 1-based 页码列表（如 [3, 4, 5]）。
                       每次滚动都重传，所以按钮位置 / 标签 / 显隐都跟得上。
        layout: PreviewLayout，用于计算按钮在画布坐标系内的位置。
                传 None 时只重启定时器、不重排按钮（适用于「可见状态没变、
                但希望徽章重新显示」的场景，目前没有调用方用到，留作扩展）。

        每次滚动回调都调用:可见标志位无变化时也不早退（因为 visible_pages
        可能变化），定时器始终重置。'''
        if (not self._page_indicator_visible
                and animation_prefs.is_sidebar_animating()):
            # 侧栏滑动引起的滚动偏移是几何重算的副产物；不要让页码徽章
            # 因此整段动画期间常驻并逐帧重排定位。
            return
        if visible_pages is not None and layout is not None:
            self._update_indicator_button_positions(visible_pages, layout)
        self._page_indicator_visible = True
        if self._page_indicator_hide_id is not None:
            GLib.source_remove(self._page_indicator_hide_id)
        self._page_indicator_hide_id = GLib.timeout_add(
            self._page_indicator_hide_delay_ms, self._hide_page_indicator)

    def _update_indicator_button_positions(self, visible_pages, layout):
        '''把按钮池中的前 N 个按 visible_pages 摆到对应页右上角，其余淡出。

        定位（画布坐标系，Gtk.Fixed 绝对定位，float 坐标无 int16 上限）：
        - 左上角 y = page_y_starts[page] + 10
        - 右边缘落在 page_right - 10，故左上角
          x = canvas_width - (horizontal_margin + 10) - badge_width
          （badge_width 为按钮的 measured 自然宽度）
        不用 Gtk margin 定位：margin 是 gint16（上限 32767px），长 PDF 高
        缩放下 page_top 会超限（Gtk-CRITICAL: margin <= G_MAXINT16）且
        定位失败。

        显隐用 set_reveal_child：True 触发 crossfade 淡入（200ms）,
        False 触发淡出。对当前不在 visible_pages 范围内的 revealer 也
        调 False（滚动时那些页滑出视口,自动淡出）。'''
        # 必须与绘制端同基准：layout.canvas_width / 页面 margin 都按视口宽
        # （content.width）算出。不要改用 allocated_width：滚动条等差异
        # 会让徽章相对页面右边缘偏移。
        window_width = self.get_viewport_width()
        h_margin = layout.get_horizontal_margin(window_width)
        right_edge = layout.canvas_width - (h_margin + 10)
        for i, (btn, revealer) in enumerate(zip(self._page_indicator_buttons, self._page_indicator_revealers)):
            if i < len(visible_pages):
                page_number = visible_pages[i]
                page_top = layout.get_page_top(page_number - 1)
                if page_top is None:
                    if getattr(revealer, '_setzer_indicator_revealed', None) is not False:
                        revealer.set_reveal_child(False)
                        try:
                            revealer._setzer_indicator_revealed = False
                        except (AttributeError, TypeError):
                            pass
                    continue
                btn.set_page_number(page_number)
                badge_width = getattr(btn, '_badge_width', None)
                if badge_width is None:
                    _, badge_width, _, _ = btn.measure(Gtk.Orientation.HORIZONTAL, -1)
                    try:
                        btn._badge_width = badge_width
                    except (AttributeError, TypeError):
                        pass
                indicator_x = right_edge - badge_width
                indicator_y = page_top + 10
                # 位置只随布局变，不随滚动变。滚动每帧都重复 Fixed.move 会让
                # 画布尺寸的 Overlay/Fixed 每帧重新布局（长 PDF 上尤其贵），
                # 而坐标没变时这一步纯属浪费。
                if (getattr(revealer, '_setzer_indicator_pos', None)
                        != (indicator_x, indicator_y)
                        or getattr(revealer, '_setzer_indicator_layout', None)
                        is not layout):
                    self.content.move_overlay_widget(
                        revealer, indicator_x, indicator_y)
                    try:
                        revealer._setzer_indicator_pos = (indicator_x, indicator_y)
                        revealer._setzer_indicator_layout = layout
                    except (AttributeError, TypeError):
                        pass
                if getattr(revealer, '_setzer_indicator_revealed', None) is not True:
                    revealer.set_reveal_child(True)
                    try:
                        revealer._setzer_indicator_revealed = True
                    except (AttributeError, TypeError):
                        pass
            else:
                # 池中多余的按钮淡出（被本次可见页列表压缩掉的部分）
                if getattr(revealer, '_setzer_indicator_revealed', None) is not False:
                    revealer.set_reveal_child(False)
                    try:
                        revealer._setzer_indicator_revealed = False
                    except (AttributeError, TypeError):
                        pass

    @staticmethod
    def _set_indicator_revealed(revealer, revealed):
        '''幂等设置 reveal 状态；侧栏动画期间滚动回调每帧都会走到这里。'''
        current = getattr(revealer, '_setzer_indicator_revealed', None)
        if current is revealed:
            return
        revealer.set_reveal_child(revealed)
        try:
            revealer._setzer_indicator_revealed = revealed
        except (AttributeError, TypeError):
            pass

    def _on_indicator_button_clicked(self, button):
        '''按钮 clicked 信号统一处理：读出该按钮代表的页码，回调给外部。'''
        page_number = button.get_page_number()
        if page_number is None:
            return
        if self._on_page_indicator_clicked is not None:
            self._on_page_indicator_clicked(page_number)

    def _hide_page_indicator(self):
        '''定时器回调(也供外部强制隐藏):所有 revealer 触发淡出，标志位复位。

        调 set_reveal_child(False) 让 GTK 自己做 200ms 淡出动画;动画结束
        后 revealer 内部 child (button) 自动变 invisible,无需手动 set_visible。
        多次调 _hide 是幂等的：revealer 已经在淡出 / 已隐藏,再调 False
        是 no-op。

        返回 False 让 GLib.timeout_add one-shot 注销本回调。'''
        self._page_indicator_hide_id = None
        if self._page_indicator_visible:
            self._page_indicator_visible = False
            for revealer in self._page_indicator_revealers:
                self._set_indicator_revealed(revealer, False)
        return False

    def is_page_indicator_visible(self):
        return self._page_indicator_visible

    def cancel_page_indicator_timer(self):
        '''取消挂起的隐藏定时器(用于文档切换 / widget 销毁)。
        同时把所有 revealer 淡出,避免定时器未到就残留徽章。'''
        if self._page_indicator_hide_id is not None:
            GLib.source_remove(self._page_indicator_hide_id)
            self._page_indicator_hide_id = None
        if self._page_indicator_visible:
            self._page_indicator_visible = False
            for revealer in self._page_indicator_revealers:
                self._set_indicator_revealed(revealer, False)


class BlankSlateView(Gtk.Box):

    def __init__(self):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
        self.set_vexpand(True)
        self.set_hexpand(True)
        self.set_valign(Gtk.Align.CENTER)

        self.building_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        self.building_box.set_halign(Gtk.Align.CENTER)
        self.building_box.set_valign(Gtk.Align.CENTER)
        self.spinner = Adw.Spinner()
        self.spinner.set_size_request(UIZoomManager.scale_px(32), UIZoomManager.scale_px(32))
        self.building_label = Gtk.Label(label=_('Building…'))
        self.building_label.add_css_class('heading')
        self.building_box.append(self.spinner)
        self.building_box.append(self.building_label)

        self.status_page = Adw.StatusPage()
        self.status_page.add_css_class('compact')
        self.status_page.set_icon_name('document-properties-symbolic')

        self.stack = Gtk.Stack()
        animation_prefs.set_transition(
            self.stack, Gtk.StackTransitionType.CROSSFADE, 150)
        self.stack.add_named(self.building_box, 'building')
        self.stack.add_named(self.status_page, 'status')
        self.append(self.stack)

        # 初始化为 None 而非 'never_built'：Gtk.Stack 默认显示第一个添加的
        # 子项（'building'），但初始状态应为 'never_built'。若 _current_state
        # 初始化为 'never_built'，则 show_blank_slate → set_state('never_built')
        # 因状态"未变"而提前 return，stack 永远停在 'building' 页面，导致
        # 新建文档（未编译）的预览区显示 "Building…" 而非 "No preview available"。
        # 初始化为 None 保证首次 set_state('never_built') 真正切换到 'status'。
        self._current_state = None

    def set_state(self, state):
        if state == self._current_state:
            return
        self._current_state = state

        if state == 'building':
            self.stack.set_visible_child_name('building')
            # Adw.Spinner 没有 start()/stop()（那是 Gtk.Spinner 的 API）。
            # Adw.Spinner 是常驻动画 widget，可见时自动旋转。stack 切到
            # 'building' 时 building_box（含 spinner）可见，切到 'status'
            # 时自动隐藏，无需显式 start/stop。
        else:
            self.stack.set_visible_child_name('status')
            if state == 'never_built':
                self.status_page.set_title(_('No Preview Available'))
                self.status_page.set_description(_('To show a .pdf preview of your document, click the build button in the headerbar'))
                self.status_page.set_icon_name('document-properties-symbolic')
            elif state == 'build_failed':
                self.status_page.set_title(_('Build Failed'))
                self.status_page.set_description(_('Check the build log for errors'))
                self.status_page.set_icon_name('dialog-error-symbolic')




class DiffEmptyView(Gtk.Box):
    '''Diff 档没有结果时的空状态：说明"在比什么 / 怎么取基线 / 为什么没有"。

    设计取舍：不用一句"没有改动"打发过去。这个视图存在的意义就是让"什么
    时候会出现 diff"从"不可预测"变成"用户自己按出来的"——所以三条入口都
    摆在这里（立刻取基线 / 对比 HEAD / 重新比较），并如实列出当前不可用的
    原因（没编译过、引擎不支持、开关关了）。

    结构用 Adw.StatusPage（与预览的 blank_slate 同规格）：紧凑侧栏下
    `.compact` 的 64px 图标档，标题 + 说明 + 一组按钮 + 一行原因说明。
    '''

    def __init__(self):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
        self.set_vexpand(True)
        self.set_hexpand(True)

        self.status_page = Adw.StatusPage()
        self.status_page.add_css_class('compact')
        self.status_page.set_icon_name('view-dual-symbolic')
        self.status_page.set_title(_('Nothing to Compare Yet'))
        self.status_page.set_description(
            _('Set a baseline first: Diff then shows what changed since that point'))
        self.status_page.set_vexpand(True)
        self.append(self.status_page)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_halign(Gtk.Align.CENTER)

        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        actions.set_halign(Gtk.Align.CENTER)

        # 入口各自配一句"它比的是什么"，避免用户以为三个按钮等价。
        self.baseline_button = self._action_button(
            _('Set Baseline Now'),
            _('Compare Against the Document as It Is Right Now'))
        self.head_button = self._action_button(
            _('Compare With HEAD'),
            _('Compare the Working Tree Against the Last Commit'))
        self.refresh_button = self._action_button(
            _('Refresh'),
            _('Re-Run the Comparison With the Current Baseline'))

        self._on_set_baseline = None
        self._on_compare_head = None
        self._on_refresh = None
        self._refreshing = False
        self.baseline_button.connect(
            'clicked', lambda button: self._invoke(self._on_set_baseline))
        self.head_button.connect(
            'clicked', lambda button: self._invoke(self._on_compare_head))
        self.refresh_button.connect(
            'clicked', lambda button: self._invoke(self._on_refresh))

        actions.append(self.baseline_button)
        actions.append(self.head_button)
        actions.append(self.refresh_button)
        content.append(actions)
        self._actions_box = actions
        self._content_box = content

        # 补充说明：无可用入口时写明原因，而不是让按钮静静地点不动。
        self.hint = Gtk.Label()
        self.hint.set_wrap(True)
        self.hint.set_justify(Gtk.Justification.CENTER)
        self.hint.set_xalign(0.5)
        self.hint.set_max_width_chars(34)
        self.hint.add_css_class('dimmed')
        self.hint.set_visible(False)
        content.append(self.hint)

        self.status_page.set_child(content)

    def _action_button(self, label, tooltip):
        button = Gtk.Button(label=label)
        button.set_tooltip_text(tooltip)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        return button

    @staticmethod
    def _invoke(callback):
        if callback is not None:
            callback()

    def set_refreshing(self, refreshing):
        '''构建/比较在途时暂时禁用 Refresh，避免重复触发。'''
        self._refreshing = bool(refreshing)
        self.refresh_button.set_sensitive(not self._refreshing)

    def set_handlers(self, set_baseline, compare_head, refresh):
        self._on_set_baseline = set_baseline
        self._on_compare_head = compare_head
        self._on_refresh = refresh

    def set_state(self, has_baseline, baseline_label=None, head_available=True,
                  reason=None, matches_baseline=False,
                  no_visible_changes=False):
        '''刷新空状态。

        四种处境，文案必须分开（旧版只有一句"Set a baseline first"，
        用户撤销掉所有改动后会读到"还没有可比较的内容"，以为功能坏了）：

        * 没有基线 → 教用户怎么取基线；
        * 有基线、此刻与基线一致 → 明确说"没有改动"，并保留 Refresh，
          因为差异可能只是还没编译出来；
        * 有基线、比较过但排版无差异（只改了注释等）→ 说明源码改了但
          PDF 看不出来，不要假装"等待构建"；
        * 有基线、还没等到构建 → 说"等待构建"。

        `has_baseline=True` 时不给「Set Baseline Now」：再点一次会把自己的
        改动抹成新基线，看起来像"diff 突然空了"。

        `head_available=True`（文档在 git 仓库里）时，主入口是「Compare
        with HEAD」——Diff 的本义就是"相对上一次提交改了什么"，人改的和
        agent 改的都在里面。
        '''
        self.baseline_button.set_visible(not has_baseline)
        self.head_button.set_visible(not has_baseline and head_available)
        self.head_button.set_sensitive(head_available)
        self.refresh_button.set_visible(has_baseline)
        # 有 git 可用时把"与 HEAD 比较"排到最前（它是默认语义），
        # 手动取基线降为备选。Gtk.Box 没有 insert，用 reorder_child_after。
        if head_available:
            self._actions_box.reorder_child_after(self.head_button,
                                                 self.baseline_button)
        else:
            self._actions_box.reorder_child_after(self.baseline_button,
                                                 self.head_button)
        if not has_baseline:
            self.status_page.set_title(_('See What Changed Since the Last Commit')
                                       if head_available
                                       else _('Nothing to Compare Yet'))
            self.status_page.set_description(
                _('Including your own edits and the agent\'s. Nothing to '
                  'commit or install — this is just a view.')
                if head_available else
                _('Set a baseline first: Diff then shows what changed since that point'))
        elif matches_baseline:
            self.status_page.set_title(_('No Changes'))
            self.status_page.set_description(
                _('The document is identical to the baseline'))
        elif no_visible_changes:
            self.status_page.set_title(_('No Typeset Changes'))
            self.status_page.set_description(
                _('The source differs from the baseline, but the typeset PDF '
                  'is unchanged. Edits such as comments or preamble-only '
                  'lines do not appear in the PDF.'))
        else:
            self.status_page.set_title(_('Nothing to Compare Yet'))
            if baseline_label:
                self.status_page.set_description(
                    _('Comparing against: {}. Waiting for a build to produce '
                      'changes.').format(baseline_label))
            else:
                self.status_page.set_description(
                    _('A baseline is set. Waiting for a build to produce changes.'))
        if reason:
            self.hint.set_text(reason)
            self.hint.set_visible(True)
        else:
            self.hint.set_text('')
            self.hint.set_visible(False)
