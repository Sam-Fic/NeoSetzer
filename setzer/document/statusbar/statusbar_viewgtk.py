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

'''编辑器底部状态栏视图。

显示：行号/列号、语法语言、编码、缩进设置、Labels/Todos 计数、应用缩放、
选区行数、构建结果指示、片段占位符进度。位于编辑器圆角卡片下方，与窗口底边之间。

布局：左侧信息标签组 + 右侧构建结果与选区行数。

窄宽度策略（两层）：
1. 折叠——按优先级从低到高依次隐藏左侧字段，保证显示出来的字段永远读得完整；
2. 省略号 + tooltip——连最高优先级字段都放不下时退化为省略，tooltip 兜全文。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GLib, Pango
from setzer.app.ui_zoom import UIZoomManager


class _StatusbarLayout(Gtk.BoxLayout):
    '''状态栏布局：横向不请求宽度，并在每次分配前按实际宽度折叠字段。

    两个必要原因（与 ShortcutsBar._NoNaturalWidthLayout 同源）：

    1. 断开宽度反馈环。折叠会减少状态栏的自然/最小宽度，而
       Adw.OverlaySplitView 用「总宽 − 内容最小宽」给侧栏封顶：状态栏参与
       宽度请求时，「折叠 → 预览侧栏变宽 → 编辑列变窄 → 再折叠」会级联到
       只剩行/列。横向返回 (0, 0) 后状态栏宽度只由编辑列分配决定，折叠
       只读不写。
    2. reflow 钩子必须挂在 layout manager 的 do_allocate 上。widget 一旦
       设有 layout manager，GTK4 就不再调用其 do_size_allocate vfunc
       （docs/dev/gtk-pitfalls.md 3.3），写在 widget 里等于不存在。

    do_allocate 收到的 width 是扣除自身 margin/padding 后的内容宽度，
    与 get_width() 的语义一致，因此折叠判定不再另扣内边距。'''

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return (0, 0, -1, -1)
        return Gtk.BoxLayout.do_measure(self, widget, orientation, for_size)

    def do_allocate(self, widget, width, height, baseline):
        widget.reflow_for_width(width)
        Gtk.BoxLayout.do_allocate(self, widget, width, height, baseline)


class StatusBarView(Gtk.Box):
    '''状态栏：水平 Gtk.Box，嵌入 editor-card 底部。

    各字段为独立 Gtk.Label，由 StatusBar presenter 在光标移动/
    设置变化/选区变化/构建完成时更新内容与可见性。构建结果大胶囊
    （build_status_button）也在这里创建以便统一更新，但不 append 到本行，
    由 StatusBar 挂到编辑器左下角的 overlay 上悬浮显示。
    '''

    # info_box 的字段间距，同时用于折叠所需的宽度总和计算。
    _INFO_SPACING = 12
    # 状态栏子项之间的间距（右侧构建结果/选区等相邻字段），对应
    # --setzer-spacing-sm。Gtk.Box.spacing 不随 CSS 缩放，需按 UI 倍率换算；
    # 折叠预算要把可见项之间的间距一并计入，否则窄宽度下字段会贴在一起。
    _RIGHT_SPACING = 6
    # 折叠安全余量：覆盖 measure() 未计入的 box-shadow/边框与子像素取整。
    # 口径同 ShortcutsBar._OVERFLOW_SAFETY_MARGIN，只是文本字段被省略号兜住，
    # 不需要按钮那种「提前一个档位」的激进收起。
    _COLLAPSE_SAFETY_MARGIN = 16
    # 迟滞带：放回字段要求比隐藏阈值再宽出这么多像素。拖动窗口/分栏手柄时
    # 分配宽度会有 ±1~2px 取整抖动（issue #1 记录过同族现象），没有迟滞带
    # 的话阈值上的字段会逐帧出现/消失。
    _COLLAPSE_HYSTERESIS = 12

    # 折叠档位：宽度不足时按此顺序依次隐藏。排序口径是「与当前文档编辑状态
    # 的关系」——行/列永不隐藏；Labels/Todos 是全文静态统计、Zoom 是全局
    # 设置，与当前文档关系最弱，先隐藏；语言/编码/缩进最后。
    _COLLAPSE_ORDER = ('todos_count_label', 'labels_count_label', 'zoom_label',
                       'indent_label', 'encoding_label', 'language_label')

    def __init__(self):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.HORIZONTAL)
        self.add_css_class('editor-statusbar')
        # 必须在添加子部件之前设置（见 _StatusbarLayout 文档）。
        self.set_layout_manager(_StatusbarLayout())
        self._reflow_pending = False
        self._last_reflow_width = None
        # 字段自然宽度缓存：隐藏字段沿用最后一次可见时的值，见
        # _refresh_width_cache。
        self._width_cache = {}
        self._dirty_widths = set()
        self._hidden = set()
        # Gtk.Box spacing 和折叠判定里的像素余量不随主题 CSS 缩放，需按
        # 有效 UI 倍率手动换算（实例属性覆盖类常量，保留原始设计值）。
        self._INFO_SPACING = UIZoomManager.scale_px(self._INFO_SPACING)
        self._RIGHT_SPACING = UIZoomManager.scale_px(self._RIGHT_SPACING)
        # Gtk.Box 间距（外层）：info_box 与 spacer、spacer 与右侧各项之间。
        # 右侧可见项（磁盘警告、占位符进度、选区等）相邻时不再粘成一串（§3.6 / §5.4）。
        self.set_spacing(self._RIGHT_SPACING)
        self._COLLAPSE_SAFETY_MARGIN = UIZoomManager.scale_px(
            self._COLLAPSE_SAFETY_MARGIN)
        self._COLLAPSE_HYSTERESIS = UIZoomManager.scale_px(
            self._COLLAPSE_HYSTERESIS)

        # 左侧信息组：行/列、语言、编码、缩进。
        # 用 spacing 而非分隔符点：点在窄窗口下浪费横向空间，spacing 更紧凑。
        # spacing 对应 --setzer-spacing-md（Gtk.Box.spacing 无法用 CSS 设置）。
        self.info_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                                spacing=self._INFO_SPACING)
        self.info_box.set_halign(Gtk.Align.START)
        self.info_box.set_hexpand(False)

        self.line_col_label = Gtk.Label(label='')
        self.language_label = Gtk.Label(label='')
        self.encoding_label = Gtk.Label(label='')
        self.indent_label = Gtk.Label(label='')
        self.labels_count_label = Gtk.Label(label='')
        self.todos_count_label = Gtk.Label(label='')
        # 编辑器缩放指示器：缩放是全局（FontManager 类级）设置，所有文档共享，
        # 故每个文档状态栏都显示同一百分比，在缩放变化时由 actions 统一刷新。
        self.zoom_label = Gtk.Label(label='')

        # 视觉顺序（左 → 右），折叠计算按此累加字段宽度与间距。
        self._info_labels = (self.line_col_label, self.language_label,
                             self.encoding_label, self.indent_label,
                             self.labels_count_label, self.todos_count_label,
                             self.zoom_label)
        # 折叠档位名 → 控件，隐藏顺序见 _COLLAPSE_ORDER。
        self._collapsible = [getattr(self, name) for name in self._COLLAPSE_ORDER]

        for label in self._info_labels:
            label.add_css_class('caption')
            label.add_css_class('dimmed')
            # 省略号是折叠之后的第二层兜底：连行/列都放不下时截断而非裁切。
            # 注意不能只靠省略号——折叠前的 min 宽度问题依然存在：
            # Gtk.Box 的横向 min 是各子控件 min 之和，而 Adw.OverlaySplitView
            # 用「总宽 − 内容最小宽」给侧栏封顶：选中文字时行/列文本变长、
            # 选区标签出现，编辑器列 min 随之变大，预览侧栏就被压得窄于设置
            # 里的占比（表现为宽度跳变）。省略号把这些字段对 min 的贡献固定
            # 为「…」的宽度（另见 _StatusbarLayout 的反馈环说明与
            # tests/python/test_editor_chrome_min_width.py）。
            label.set_ellipsize(Pango.EllipsizeMode.END)
            # 文本变化要同步 tooltip（省略号/折叠后取回全文），并重新折叠：
            # 状态栏横向自然宽度为 0，文本变长不会触发 GTK 重新分配，
            # 不主动 request_reflow 的话折叠状态会过期。
            label.connect('notify::label', self._on_field_text_changed)
            self.info_box.append(label)

        # 弹性间隔把右侧字段推到窗口右端
        self.spacer = Gtk.Box()
        self.spacer.set_hexpand(True)

        # 外部磁盘变更：只在所属文档的状态栏持续显示，不使用窗口级 Banner，
        # 也不因为后台文件事件弹出模态框。点击后才打开原有决策对话框。
        self.disk_warning_button = Gtk.Button()
        self.disk_warning_button.add_css_class('flat')
        self.disk_warning_button.add_css_class('warning')
        self.disk_warning_button.set_visible(False)
        self.disk_warning_label = Gtk.Label(label='')
        self.disk_warning_label.add_css_class('caption')
        self.disk_warning_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.disk_warning_button.set_child(self.disk_warning_label)

        # 崩溃恢复入口：待处理的崩溃副本显示在所属文档的状态栏，用户
        # 点击后才打开决策对话框（与外部磁盘变更同一范式）。后台检测本身
        # 不抢焦点、不弹窗。
        self.recovery_button = Gtk.Button()
        self.recovery_button.add_css_class('flat')
        self.recovery_button.add_css_class('warning')
        self.recovery_button.set_visible(False)
        self.recovery_label = Gtk.Label(label='')
        self.recovery_label.add_css_class('caption')
        self.recovery_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.recovery_button.set_child(self.recovery_label)

        # 构建结果指示：根文档最近一次构建的错误/警告数，大胶囊悬浮在编辑器
        # 左下角（与预览页码指示器胶囊同一范式），不进状态栏行内，不占横向
        # 宽度也不撑高状态栏。flat 按钮承载点击打开构建日志（连接在控制器）。
        # 无构建记录、或 0 错误 0 警告的干净构建时隐藏（成功由 PDF 换页等表达，
        # 见 StatusBar.update_build_status_field）。
        self.build_status_button = Gtk.Button()
        # A colored pill: yellow with only warnings, red with errors.
        self.build_status_button.add_css_class('flat')
        self.build_status_button.add_css_class('build-status-pill')
        self.build_status_button.set_halign(Gtk.Align.START)
        self.build_status_button.set_valign(Gtk.Align.END)
        # 18px：--setzer-spacing-lg，与预览页码指示器 margin_start 一致
        # （margin 不随主题 CSS 缩放，需按 UI 倍率换算）。
        self.build_status_button.set_margin_start(UIZoomManager.scale_px(18))
        self.build_status_button.set_tooltip_text(_('Show Build Log'))
        self.build_status_button.set_visible(False)
        self.build_status_label = Gtk.Label(label='')
        # 大胶囊文字用正文档 body（不用状态栏 caption 小字）。
        self.build_status_label.add_css_class('body')
        self.build_status_label.set_valign(Gtk.Align.CENTER)
        self.build_status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.build_status_icon = Gtk.Image(icon_name='dialog-warning-symbolic')
        self.build_status_icon.set_valign(Gtk.Align.CENTER)
        build_status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        # 6px：--setzer-spacing-sm，图标与文字的间距。图标左侧距离只由 CSS
        # padding-left 决定（不加 margin-right），使图标中心精确落在左端
        # 圆角圆心上（几何推导见 style_gtk.css 的 button.build-status-pill）。
        build_status_box.set_spacing(UIZoomManager.scale_px(6))
        build_status_box.set_halign(Gtk.Align.START)
        build_status_box.set_valign(Gtk.Align.CENTER)
        build_status_box.append(self.build_status_icon)
        build_status_box.append(self.build_status_label)
        self.build_status_button.set_child(build_status_box)

        # 占位符进度：插入片段/模板后，待填位置在 buffer 里是零宽的
        # （见 setzer/snippets/placeholders.py），光标能指出「在哪」，
        # 但说不出「还有几个、按什么键走下一个」。这一格就是那句话，
        # 只在会话存活时可见，会话结束后立刻消失。
        self.tabstop_label = Gtk.Label(label='')
        self.tabstop_label.add_css_class('caption')
        self.tabstop_label.add_css_class('dimmed')
        self.tabstop_label.set_halign(Gtk.Align.END)
        # 与其他瞬时字段同理：不合入折叠档位，也不让文本变化撑大最小宽度。
        self.tabstop_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.tabstop_label.set_visible(False)
        self.tabstop_label.connect('notify::label', self._on_field_text_changed)

        # 右侧选区词数：仅有选区时可见（无选区时 set_visible(False)）
        self.selection_label = Gtk.Label(label='')
        self.selection_label.add_css_class('caption')
        self.selection_label.add_css_class('dimmed')
        self.selection_label.set_halign(Gtk.Align.END)
        # 省略号把 text="" → "7 lines selected" 的最小宽度变化压到「…」宽度，
        # 选区出现/消失不会再撑大编辑器列的最小宽度（见 info_box 的注释）。
        self.selection_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.selection_label.set_visible(False)
        self.selection_label.connect('notify::label', self._on_field_text_changed)

        # 右侧项不参与折叠：磁盘警告是可操作入口，选区行数是 presenter 控制
        # 的瞬时信息。它们的宽度作为折叠判定的固定开销，可见性变化时补一次折叠。
        # （构建结果大胶囊悬浮在 overlay 上，不属于这里的右侧行内项。）
        # 本视图只改左侧字段可见性，不回环。
        self._fixed_right_items = (self.recovery_button,
                                   self.disk_warning_button,
                                   self.tabstop_label,
                                   self.selection_label)
        for widget in self._fixed_right_items:
            widget.connect('notify::visible', lambda *_: self.request_reflow())
        # 右侧按钮内嵌的标签变化不会经由按钮自身的 notify 暴露；内容一变
        # 就失效对应按钮的宽度缓存，避免折叠判定使用过期宽度。
        for button, label in ((self.disk_warning_button, self.disk_warning_label),
                              (self.recovery_button, self.recovery_label)):
            label.connect(
                'notify::label',
                lambda _label, _pspec, widget=button:
                    self._invalidate_width_cache(widget))

        self.append(self.info_box)
        self.append(self.spacer)
        self.append(self.recovery_button)
        self.append(self.disk_warning_button)
        self.append(self.tabstop_label)
        self.append(self.selection_label)

    def set_build_status(self, text, has_errors):
        self.build_status_label.set_text(text)
        self.build_status_icon.set_from_icon_name(
            'dialog-error-symbolic' if has_errors else 'dialog-warning-symbolic')
        if has_errors:
            self.build_status_button.add_css_class('error')
        else:
            self.build_status_button.remove_css_class('error')

    # ------- 窄宽度折叠 -------

    def _invalidate_width_cache(self, widget):
        self._dirty_widths.add(widget)
        self.request_reflow()

    def _on_field_text_changed(self, label, _parameter):
        '''省略/折叠内容的兜底：tooltip 始终给出完整文本（§3.6）。'''
        label.set_tooltip_text(label.get_label() or None)
        self._dirty_widths.add(label)
        if label.get_visible():
            self._width_cache.pop(label, None)
        self.request_reflow()

    @staticmethod
    def _measure_natural(widget):
        minimum, natural, _baseline_min, _baseline_nat = widget.measure(
            Gtk.Orientation.HORIZONTAL, -1)
        # ellipsize 标签的 natural 是全文宽，minimum 是「…」宽。
        return max(minimum, natural)

    def _refresh_width_cache(self):
        '''记录当前可见字段的自然宽度。

        必须缓存：measure() 对**不可见**控件返回 (0, 0)。隐藏字段若按 0 参与
        「全部字段是否放得下」的判断，就会被放回；放回后又量到真实宽度而再次
        隐藏——拖动窗口时每 1~2px 翻转一次，表现为高频闪烁（2026-12-10 回归）。
        隐藏字段沿用最后一次可见时的宽度，判定结果即与可见性历史无关。

        可见字段也只在首次或文本变化（脏位）后测量：侧栏开合动画每帧都会
        重跑折叠判定，重复 measure 走完整 Pango 排版纯属浪费。'''
        for label in self._info_labels:
            if label.get_visible():
                if (label in self._dirty_widths
                        or label not in self._width_cache):
                    self._width_cache[label] = self._measure_natural(label)
                    self._dirty_widths.discard(label)

    def _info_total(self, hidden):
        '''给定隐藏集合时，左侧字段组所需的宽度（含字段间距）。'''
        widths = [self._width_cache.get(label, 0) for label in self._info_labels
                  if label not in hidden]
        if not widths:
            return 0
        return sum(widths) + self._INFO_SPACING * (len(widths) - 1)

    def _right_total(self):
        '''当前可见右侧项所需的总宽度（含 Gtk.Box 间距）。

        spacer 有 hexpand，会吸收剩余空间，但可见项之间（以及首个右侧项
        与 spacer/info_box 之间）仍各占一个 spacing，计入固定开销才不会在
        折叠判定时把间距挤掉。'''
        total = 0
        visible_count = 0
        for widget in self._fixed_right_items:
            if not widget.get_visible():
                continue
            visible_count += 1
            width = self._width_cache.get(widget)
            if width is None or widget in self._dirty_widths:
                width = self._measure_natural(widget)
                self._width_cache[widget] = width
                self._dirty_widths.discard(widget)
            total += width
        # 可见子件：info_box、spacer、visible_count 个右侧项，
        # 间距个数 = 可见子件数 - 1 = visible_count + 1。
        total += self._RIGHT_SPACING * (visible_count + 1)
        return total

    def _compute_hidden(self, available_width):
        '''返回应隐藏的左侧字段集合。行/列永不返回。

        以当前隐藏集合为起点（而非空集），迟滞带才有意义：收窄时按
        _COLLAPSE_SAFETY_MARGIN 判定隐藏，放宽时要再多出
        _COLLAPSE_HYSTERESIS 才放回，两个阈值之间保持稳定。'''
        if available_width <= 1:
            return set(self._hidden)
        budget = (available_width - self._right_total()
                  - self._COLLAPSE_SAFETY_MARGIN)
        hidden = set(self._hidden)

        # 先试着放回：按隐藏的相反顺序（档位表尾部先回），且要求多出迟滞带。
        for label in reversed(self._collapsible):
            if label not in hidden:
                continue
            candidate = hidden - {label}
            if self._info_total(candidate) + self._COLLAPSE_HYSTERESIS <= budget:
                hidden = candidate
            else:
                break
        # 再按需隐藏，直到放得下。
        for label in self._collapsible:
            if self._info_total(hidden) <= budget:
                break
            hidden.add(label)
        return hidden

    def _apply_hidden(self, hidden):
        for label in self._collapsible:
            visible = label not in hidden
            # 只在真的变化时写，避免重复的 visible notify。
            if label.get_visible() != visible:
                label.set_visible(visible)
        self._hidden = hidden

    def reflow_for_width(self, allocated_width):
        '''按实际分配宽度重算折叠状态。每帧分配都会调用，必须幂等。

        宽度未变时直接返回：measure() 要走 Pango 排版，侧栏开合动画期间本
        方法每帧进入一次，重复测量白烧主线程（ShortcutsBar 为此缓存按钮
        宽度，这里用宽度守卫达到同样效果）。文本/可见性变化经
        request_reflow 显式失效该守卫。

        迭代到不动点：刚放回的字段这一轮还没进缓存（上一帧不可见，量到 0），
        应用可见性后重测一次才知道它其实放不下，需要再收回去。正常一帧内
        1~2 轮收敛。'''
        if allocated_width == self._last_reflow_width:
            return
        for _pass in range(len(self._collapsible) + 1):
            self._refresh_width_cache()
            hidden = self._compute_hidden(allocated_width)
            if hidden == self._hidden:
                break
            self._apply_hidden(hidden)
        self._last_reflow_width = allocated_width

    def request_reflow(self):
        '''字段文本或右侧项可见性变化后补一次折叠。

        正常折叠在 _StatusbarLayout.do_allocate 里按分配宽度触发，但这些变化
        不会改变状态栏自身的分配宽度（横向自然宽度为 0），GTK 不会重新分配，
        折叠状态会过期。用 idle 合并连续变化（拖选时光标逐像素通知）。'''
        if self._reflow_pending:
            return
        self._reflow_pending = True
        GLib.idle_add(self._reflow_after_change)

    def _reflow_after_change(self):
        self._reflow_pending = False
        # 宽度没变也要重算：变的是内容，不是分配。
        self._last_reflow_width = None
        allocated_width = self.get_width()
        if allocated_width > 1:
            self.reflow_for_width(allocated_width)
        return False
