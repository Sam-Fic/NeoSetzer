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
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from setzer.app.color_manager import ColorManager
from setzer.app.ui_zoom import UIZoomManager
from setzer.document.ime_preedit import ImePreeditTracker
from setzer.helpers import a11y
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.popovers.popover_manager import PopoverManager

# ngettext 在生产环境由启动脚本注入 builtins；这里取 builtins 上的那份，
# 缺失（测试/未注入）时退回 gettext 的同名函数，保证模块可独立导入。
import builtins as _builtins
import gettext as _gettext
_ngettext = getattr(_builtins, 'ngettext', _gettext.ngettext)
import setzer.workspace.preview_panel.snippet_preview_view as snippet_preview_view


def _scaled_px(value):
    '''Python 侧 layout 像素常量（spacing / margin）按有效 UI 倍率换算。'''
    return UIZoomManager.scale_px(value)


class _PreviewToolbarLayout(Gtk.BoxLayout):
    '''按实际分配宽度收敛预览页头，并断开侧栏宽度反馈环。

    与 ShortcutsBar / StatusBar 同理：横向 min/nat 返回 0，工具栏不再把
    整排按钮的宽度经 preview_panel → Adw.OverlaySplitView 反向写回侧栏。
    收敛钩子必须位于 layout manager 的 do_allocate；设有 layout manager 的
    Gtk.Box 不会执行 widget 自己的 do_size_allocate（gtk-pitfalls 3.3）。
    '''

    def __init__(self, view):
        Gtk.BoxLayout.__init__(self)
        # toolbar 是普通 Gtk.Box，不是 PreviewPanelView；不能把回调的
        # widget 当成视图调用 reflow_for_width。
        self.view = view

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return (0, 0, -1, -1)
        return Gtk.BoxLayout.do_measure(self, widget, orientation, for_size)

    def do_allocate(self, widget, width, height, baseline):
        self.view.reflow_for_width(width)
        Gtk.BoxLayout.do_allocate(self, widget, width, height, baseline)


class PreviewPanelView(Gtk.Box):
    '''PDF 预览面板的视图层。

    Pass-12 重构：与左侧栏（Symbols / Document Structure）保持一致的
    "内嵌工具栏 + 内容区" 结构：
      - 顶部 .sidebar-toolbar 工具栏按三段排列（与左侧栏「页内控件在左、
        面板切换器在右」互为镜像）：放大镜/区域选择/演示/弹出按钮与当前
        档位专属控件在左，构建失败提示与 Diff 计数居中，模式切换档位与
        More 收纳在右（主题重着色与外部查看器在右键菜单）；页码在内容区
        左下角悬浮胶囊，缩放四件套悬浮在内容区右下角——底边左右对称，
        都不占工具栏。
      - 下方 .preview-card 内容区：PDF stack，带边距与圆角，呈"卡片"外观；
        构建日志的 AdwBottomSheet 宿主也放在这层卡片内部，只在卡片范围内
        覆盖 PDF 下部。
    工具栏样式与左侧栏统一（.sidebar-toolbar CSS class），不再使用 Gtk.ActionBar
    （原 ActionBar 在面板顶部绘制了一条 inset 分隔线，与左侧栏样式不一致）。
    标题栏不再覆盖预览面板，由 workspace_viewgtk 将 headerbar overlay 移到
    document_stack_wrapper 上，预览侧栏整体（含工具栏）与左侧栏行为一致。
    '''

    # 悬浮胶囊距卡片内缘的默认间距（原 18px 减去卡片 6px 外边距）。
    ZOOM_CONTROLS_MARGIN = 12
    # 右缘额外让位：避免与 PDF 滚动条重叠。左下页码胶囊的左边距也用
    # 这个值，保证两枚胶囊到内容区左右边界的距离一致。
    ZOOM_CONTROLS_RIGHT_MARGIN = 18
    # 左下页码胶囊与右下缩放胶囊之间至少保留的间隙（--setzer-spacing-sm）。
    FLOATING_CAPSULES_GAP = 6
    # 卡片左右外边距 6×2 与 stack 内缩 1×2：把面板宽度换算成 overlay 宽度。
    FLOATING_OVERLAY_INSET = 14
    # 卡片底边距：目标提示条滑入时由 set_target_bar_progress 收拢到 0。
    CARD_BOTTOM_MARGIN = 6
    # 底部悬浮胶囊的固定高度：34px 圆按钮 + 上下各 6px 内距（与 CSS
    # .preview-page-indicator / .preview-zoom-controls 及 §5.5 46px 基线一致）。
    # 胶囊浮在卡片底部的让位带里，滚动内容在它上方结束、不被压住。
    FLOATING_CAPSULE_HEIGHT = 46
    # 滚动内容底边与胶囊顶边之间的间隙（--setzer-spacing-sm）。
    FLOATING_CAPSULE_CLEARANCE = 6

    # 收起顺序：先隐藏瞬时状态与低频操作，再隐藏演示按钮。Diff 导航
    # 已迁到 PDF 画布右侧悬浮（不参与工具栏收起）；页码胶囊也在悬浮层，
    # 不占工具栏、不参与收起。返回按钮、窗口按钮、模式切换不参与收起。
    # diff 档专属的切换器/来源说明只在 diff 时出现，窄宽时优先收起，
    # 保住常驻控件的位置。
    _COLLAPSE_ORDER = (
        'diff_view_switch', 'diff_count_label', 'diff_refresh_button',
        'detach_button', 'magnifier_toggle', 'area_select_toggle',
        'presentation_button',
    )
    # 判定余量覆盖按钮阴影、CSS 取整与 1px 渲染误差；放宽时额外要求一个
    # 迟滞带，避免分栏宽度 ±1px 抖动让按钮反复进出 More 菜单。
    _REFLOW_SAFETY_MARGIN = 4
    _REFLOW_HYSTERESIS = 8
    # .sidebar-toolbar 左右各 10px（--setzer-spacing-edge）。do_allocate
    # 的宽度已扣除它；写给面板/分栏的 size request 是外宽，需要加回。
    _TOOLBAR_HORIZONTAL_PADDING = 20
    # 模式切换档位的图标盒（GTK 默认 symbolic 图标尺寸）；"有新改动"
    # 圆点按它定位到 Diff 图标的右上角。
    _MODE_TOGGLE_ICON_SIZE = 16
    _ACTIONABLE_OVERFLOW = frozenset((
        'magnifier_toggle', 'area_select_toggle', 'presentation_button',
        'detach_button', 'diff_refresh_button'))

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        # 横向尺寸由实际分配决定，不把整排按钮的自然宽度反向写回分栏。
        self.add_css_class('preview')
        # 构建日志底部面板展开/露头时，悬浮胶囊（缩放 + 页码）按此额外上移，
        # 避免被盖住。
        self._floating_bottom_inset = 0
        self._floating_bottom_margin = _scaled_px(self.ZOOM_CONTROLS_MARGIN)
        # 为底部悬浮胶囊预留的滚动内容让位带高度（0 = 无可见胶囊，不预留）。
        self._bottom_clearance = 0
        # 悬浮胶囊窄宽适配状态：先收掉 of N 文本，再整体让位隐藏页码胶囊。
        self._floating_measuring = False
        self._page_label_compact = False
        self._page_indicator_suppressed = False

        # ---- 顶部内嵌工具栏（与左侧栏 .sidebar-toolbar 统一外观）----
        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=_scaled_px(6))
        self.toolbar.add_css_class('sidebar-toolbar')
        self.toolbar.set_valign(Gtk.Align.START)
        self.toolbar.set_halign(Gtk.Align.FILL)
        # 必须在添加子件前设置。窗口/分栏宽度变化经 do_allocate 触发收敛，
        # 而不是依赖异步 resize 回调（拖动时会有明显延迟）。
        toolbar_layout = _PreviewToolbarLayout(self)
        # 替换 layout manager 会丢失 Gtk.Box 原先的 spacing；必须显式同步，
        # 否则实际排列与收敛求和会使用两套间距。
        toolbar_layout.set_spacing(self.toolbar.get_spacing())
        self.toolbar.set_layout_manager(toolbar_layout)
        self._reflow_enabled = True
        self._last_reflow_width = None
        self._last_content_width = 0
        self._width_cache = {}
        self._dirty_widths = set()
        self._floating_widths_cache = None
        self._collapsed = set()
        self._base_visible = {}
        self._applying_visibility = False
        self._reflow_pending = False
        self._overflow_menu_pending = False
        self._overflow_menu_dirty = False
        self._menu_actions = {}
        self._menu_action_sources = {}
        self._menu_action_group = None
        self._more_button_width = 0

        # 预览内容模式切换（整篇 PDF / TikZ 片段图 / Diff）：Adw.ToggleGroup
        # 分段控件（图标档）。三档纯图标、无文字，tooltip 兼作无障碍名。
        # presenter 按**档位名**裁决（不按索引），恒有一档亮着。
        #
        # 三档都是「当前文档的投影」：同一份源码、随文档切换、按文档存状态。
        # 帮助曾经作为第四档挂在这里，那是分类错误——LaTeX2e 手册与当前文档
        # 无关，塞进同一个分段控件会让查手册顶掉正在看的 PDF。它现在是独立
        # 参考资料窗口（help_window.py），这里的档位不该再出现。
        #
        # 档位**全部在构造时建好**，之后不再增删：Adw.ToggleGroup 动态 add
        # 之后不会重新测量底板，新档位会带着选中底"悬"在胶囊底板之外。
        self.mode_switch = Adw.ToggleGroup()
        self.mode_switch.set_valign(Gtk.Align.CENTER)
        self.mode_switch.add(Adw.Toggle(
            name='pdf', icon_name='view-paged-symbolic',
            tooltip=_('Full PDF Preview')))
        self.mode_switch.add(Adw.Toggle(
            name='snippet', icon_name='image-x-generic-symbolic',
            tooltip=_('TikZ Snippet Preview')))
        # view-dual-symbolic 是 Adwaita symbolic/actions 里确有的一张
        # （双栏对照的语感）；别用 changes-prevent-symbolic——那名字只在
        # 第三方主题（breeze/HighContrast）里，Adwaita 下会退化成破图标。
        self.diff_toggle = Adw.Toggle(
            name='diff', icon_name='view-dual-symbolic',
            tooltip=_('Review Changes Since the Baseline'))
        self.mode_switch.add(self.diff_toggle)
        # Adw.Toggle 是 model，无障碍名落在 ToggleGroup 内部的按钮子件上。
        a11y.label_toggle_group(self.mode_switch)
        self.mode_switch.set_active(0)

        # 页码指示器（可输入跳转）— SpinButton + "of N" 标签，合在一个
        # 悬浮胶囊里，叠在内容区左下角（与右下角缩放胶囊左右对称）。
        # 不占工具栏：工具栏行首留给常驻工具，窄宽时页码也不再被收进
        # More 菜单。胶囊位置/显隐在下方 content_frame 的 stack_overlay 组装。
        self.page_spin = Gtk.SpinButton()
        self.page_spin.set_range(1, 1)
        self.page_spin.set_increments(1, 1)
        self.page_spin.set_digits(0)
        self.page_spin.set_halign(Gtk.Align.CENTER)
        self.page_spin.set_hexpand(False)
        self.page_spin.set_editable(True)
        self.page_spin.set_can_focus(True)
        # 数字居中（GTK CSS 不支持 text-align，需用 Editable 接口设置）。
        self.page_spin.set_alignment(0.5)
        for child in self.page_spin:
            if isinstance(child, Gtk.Button):
                child.set_visible(False)
        self.page_spin.add_css_class('preview-page-entry')
        a11y.label_widget(self.page_spin, _('Page number'))
        # GTK 的 SpinButton 第一次 Enter 只提交输入文本、第二次才发
        # activate（官方文档如此）。页码输入需要单次 Enter 即跳页，
        # 所以在捕获阶段先提交，再主动发 activate。
        self._page_spin_key_controller = Gtk.EventControllerKey()
        self._page_spin_key_controller.set_propagation_phase(
            Gtk.PropagationPhase.CAPTURE)
        self._page_spin_key_controller.connect(
            'key-pressed', self._on_page_spin_key_pressed)
        self.page_spin.add_controller(self._page_spin_key_controller)
        # 组字期间 Enter 归输入法（选词），CAPTURE 早于页码框内部 Gtk.Text 的
        # IM 过滤，不先问 tracker 会在选词时提前提交并跳页（gtk-pitfalls §4.11）。
        self.ime_preedit = ImePreeditTracker(self.page_spin)

        self.paging_of_label = Gtk.Label()
        self.paging_of_label.set_xalign(0)
        self.paging_of_label.set_hexpand(False)
        self.paging_of_label.add_css_class('dimmed')

        self.page_indicator = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=_scaled_px(4))  # 4px：xs 档，页码框与 of N 的微间隙
        self.page_indicator.add_css_class('preview-page-indicator')
        self.page_indicator.set_halign(Gtk.Align.START)
        self.page_indicator.set_valign(Gtk.Align.END)
        self.page_indicator.set_margin_start(
            _scaled_px(self.ZOOM_CONTROLS_RIGHT_MARGIN))
        # 与右下缩放胶囊共用底部避让量（见 set_zoom_controls_bottom_inset）。
        self.page_indicator.set_margin_bottom(self._floating_bottom_margin)
        self.page_indicator.append(self.page_spin)
        self.page_indicator.append(self.paging_of_label)
        self.page_spin.connect(
            'notify::visible', self._on_page_indicator_child_visible)
        self.paging_of_label.connect(
            'notify::visible', self._on_page_indicator_child_visible)
        # 页数文案变化（如 9→10）会改变胶囊宽度，触发一次窄宽适配。
        self.paging_of_label.connect(
            'notify::label', self._on_reflow_content_changed)
        self._sync_page_indicator_visibility()

        # 待审 / 已接受切换：两档用短文字，完整说明放 tooltip。窄宽时按
        # _COLLAPSE_ORDER 优先收起。位置在常驻工具之后（见下方 append 块）。
        # 只在 diff 档且结果可用时显示。内部 name 保留 'full' 以兼容 presenter 逻辑。
        self.diff_view_switch = Adw.ToggleGroup()
        self.diff_view_switch.set_valign(Gtk.Align.CENTER)
        self.diff_view_switch.add(Adw.Toggle(
            name='full', label=_('Pending'),
            tooltip=_('Show changes awaiting review')))
        self.diff_view_switch.add(Adw.Toggle(
            name='accepted', label=_('Accepted'),
            tooltip=_('Show accepted changes (click one to restore it)')))
        self.diff_view_switch.set_active_name('full')
        self.diff_view_switch.set_visible(False)

        # Diff 的改动计数 + 来源说明 + 刷新状态：合并为一行居中显示在空白区。
        # 显示时接管 stale_label 的 hexpand 弹簧，让自己真正居中。
        self._diff_refreshing = False
        self._diff_count_text = ''
        self._diff_source_text = ''
        self.diff_count_label = Gtk.Label()
        self.diff_count_label.add_css_class('dimmed')
        self.diff_count_label.set_xalign(0.5)
        self.diff_count_label.set_halign(Gtk.Align.CENTER)
        self.diff_count_label.set_hexpand(True)
        self.diff_count_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.diff_count_label.set_max_width_chars(48)
        self.diff_count_label.set_visible(False)

        # 构建失败提示：居中显示在左侧工具组与模式切换之间的空白区，红色突出
        # 严重性。该标签始终占位（hexpand）撑住这段空白，无提示时文本为空。
        # 必须允许省略并限制请求宽度：长提示会抬高整个工具栏的 minimum width，
        # 而 Adw.OverlaySplitView 在侧栏接近该宽度时会在「按比例分配」与
        # 「最小宽度」之间往返，进而触发 fit-to-width 缩放抖动。
        self.stale_label = Gtk.Label()
        self.stale_label.set_xalign(0.5)
        self.stale_label.set_halign(Gtk.Align.CENTER)
        self.stale_label.set_hexpand(True)
        self.stale_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.stale_label.set_max_width_chars(40)
        # 省略后仍可悬停读到完整提示；空文本时清除旧 tooltip。
        self.stale_label.connect('notify::label', self._on_stale_label_changed)
        self.stale_label.add_css_class('preview-stale-label')
        self.stale_label.add_css_class('heading')

        # 缩放控件：构造后装入内容区右下角的悬浮胶囊（见 stack 构造处）。
        self.zoom_out_button = Gtk.Button(icon_name='loupe-minus-symbolic')
        self.zoom_out_button.set_tooltip_text(_('Zoom Out'))
        self.zoom_out_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Zoom Out')])
        self.zoom_out_button.add_css_class('flat')

        # ToggleButton：处于 fit_to_width 模式时呈按下（checked）态，状态由
        # presenter 依 zoom_manager.zoom_mode 同步（见 _sync_fit_width_button）。
        self.fit_width_button = Gtk.ToggleButton()
        self.fit_width_button.set_icon_name('double-ended-arrows-horizontal-symbolic')
        self.fit_width_button.set_tooltip_text(_('Fit to Width'))
        self.fit_width_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Fit to Width')])
        self.fit_width_button.add_css_class('flat')

        self.zoom_level_label = Gtk.Label()
        self.zoom_level_label.set_xalign(0.5)
        self.zoom_level_label.set_halign(Gtk.Align.CENTER)
        # 「209.5%」与「211.0%」的自然宽度并不完全相同。fit 缩放变化时
        # 标签宽度也会改变分栏最小宽度，再反向触发一次 fit 计算；固定请求
        # 宽度可切断这条反馈路径，并避免百分比数字左右跳动。
        self.zoom_level_label.set_width_chars(7)
        self.zoom_level_label.set_max_width_chars(7)
        self.zoom_level_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.zoom_level_button = Gtk.MenuButton()
        self.zoom_level_button.set_popover(PopoverManager.create_popover('preview_zoom_level').view)
        self.zoom_level_button.set_tooltip_text(_('Set Zoom Level'))
        self.zoom_level_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Set Zoom Level')])
        self.zoom_level_button.add_css_class('flat')
        self.zoom_level_button.set_child(self.zoom_level_label)

        self.zoom_in_button = Gtk.Button(icon_name='loupe-plus-symbolic')
        self.zoom_in_button.set_tooltip_text(_('Zoom In'))
        self.zoom_in_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Zoom In')])
        self.zoom_in_button.add_css_class('flat')

        # 放大镜开关：开启时按住左键显示放大镜；关闭则左键不触发放大镜
        # （悬停光标也恢复普通箭头），便于将来按住拖动选择 PDF 文字等交互。
        self.magnifier_toggle = Gtk.ToggleButton()
        self.magnifier_toggle.set_icon_name('edit-find-symbolic')
        self.magnifier_toggle.set_tooltip_text(
            _('Magnifier: hold left mouse button on the PDF to zoom'))
        self.magnifier_toggle.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Magnifier: hold left mouse button on the PDF to zoom')])
        self.magnifier_toggle.add_css_class('flat')

        # AI 矩形框选是独立模式：不改变普通文字选择、链接和块吸附。
        # edit-select-all-symbolic 是 Adwaita 自带图标，勿用仅第三方主题
        # 才有的 tool-rectangle-symbolic。
        self.area_select_toggle = Gtk.ToggleButton()
        self.area_select_toggle.set_icon_name('edit-select-all-symbolic')
        area_tooltip = _('Select an Area for AI Annotation')
        self.area_select_toggle.set_tooltip_text(area_tooltip)
        self.area_select_toggle.update_property(
            [Gtk.AccessibleProperty.LABEL], [area_tooltip])
        self.area_select_toggle.add_css_class('flat')

        # 主题重着色（Match theme colors）与外部 PDF 查看器不占工具栏位置：
        # 两者都是低频动作，收进预览区右键菜单（Open in external PDF viewer
        # 也在同一组）。

        # 全窗口预览（编辑器整列收起，窗口只留 PDF）。ToggleButton 的
        # active 态表示当前处于演示；presenter 会同步图标/tooltip/读屏名。
        self.presentation_button = Gtk.ToggleButton()
        self.presentation_button.set_icon_name('view-fullscreen-symbolic')
        presentation_tooltip = _('Fullscreen PDF Preview')
        self.presentation_button.set_tooltip_text(presentation_tooltip)
        self.presentation_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [presentation_tooltip])
        self.presentation_button.add_css_class('flat')

        # 弹出为独立窗口：多显示器场景下把预览拖到另一块屏。图标 window-new-symbolic
        # 是 GNOME「新建/弹出窗口」惯用图标。popped_out 状态下此按钮由 presenter 隐藏
        # （独立窗口已 detached，收回走窗口关闭按钮）。
        self.detach_button = Gtk.Button(icon_name='window-new-symbolic')
        self.detach_button.set_tooltip_text(_('Detach Preview to Separate Window'))
        self.detach_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Detach Preview to Separate Window')])
        self.detach_button.add_css_class('flat')

        # 手动刷新 diff 按钮：非 PhiTeX 引擎（latexdiff）时显示，
        # 触发重新排版并比较。PhiTeX 实时引擎自动刷新，不需要这个。
        self.diff_refresh_button = Gtk.Button(icon_name='view-refresh-symbolic')
        self.diff_refresh_button.set_tooltip_text(_('Refresh Diff'))
        self.diff_refresh_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Refresh Diff')])
        self.diff_refresh_button.add_css_class('flat')
        self.diff_refresh_button.set_visible(False)

        # 刷新中提示已合并到 diff_count_label（见上方），不再单独建 widget。
        self.diff_refreshing_label = None

        # 来源说明已合并到 diff_count_label（见上方），不再单独建 widget。
        self.diff_source_label = None

        # Diff 改动导航：右侧竖排悬浮圆形按钮（上一处 / 接受当前 / 下一处）。
        # 不再占工具栏位置：PDF 画布右缘中段对齐，浮在内容之上、不随页面滚动。
        # 上方另挂一枚独立的「全部接受 / 接受其余」胶囊按钮（不在胶囊组
        # 内部——「待定」在详情弹窗里；这里是批量接受的主入口）。
        self.diff_nav_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                      spacing=_scaled_px(8))
        self.diff_nav_group.set_halign(Gtk.Align.END)
        self.diff_nav_group.set_valign(Gtk.Align.CENTER)
        self.diff_nav_group.set_margin_end(_scaled_px(self.ZOOM_CONTROLS_RIGHT_MARGIN))
        self.diff_accept_all_button = Gtk.Button(
            icon_name='circle-check-symbolic')
        self.diff_accept_all_button.add_css_class('preview-diff-accept-all')
        self.diff_accept_all_button.set_visible(False)
        self._on_diff_accept_all = None
        self.diff_accept_all_button.connect(
            'clicked', lambda button: self._on_diff_accept_all
            and self._on_diff_accept_all())
        self.diff_nav_group.append(self.diff_accept_all_button)
        self.diff_nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                spacing=_scaled_px(6))
        self.diff_nav.add_css_class('preview-diff-controls')
        self.diff_nav_group.append(self.diff_nav)
        self.diff_nav_prev_button = Gtk.Button(icon_name='go-up-symbolic')
        self.diff_nav_prev_button.set_tooltip_text(_('Previous Change'))
        self.diff_nav_prev_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Previous Change')])
        self.diff_nav_prev_button.add_css_class('preview-diff-nav-button')
        self.diff_nav.append(self.diff_nav_prev_button)
        # "接受当前这块"：审阅时最常用的动作，给一个不必点进弹窗的路径。
        # 图标用 object-select（Adwaita 里确有的一张）。
        self.diff_accept_button = Gtk.Button(icon_name='object-select-symbolic')
        self.diff_accept_button.set_tooltip_text(
            _('Accept This Change (Stop Marking It)'))
        self.diff_accept_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Accept this change')])
        self.diff_accept_button.add_css_class('preview-diff-nav-button')
        self.diff_nav.append(self.diff_accept_button)
        self.diff_nav_next_button = Gtk.Button(icon_name='go-down-symbolic')
        self.diff_nav_next_button.set_tooltip_text(_('Next Change'))
        self.diff_nav_next_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Next Change')])
        self.diff_nav_next_button.add_css_class('preview-diff-nav-button')
        self.diff_nav.append(self.diff_nav_next_button)
        self.diff_nav.set_visible(False)
        self._on_diff_accept_current = None
        for widget in self._reflow_widgets():
            self._base_visible[widget] = widget.get_visible()
            widget.connect(
                'notify::visible', self._on_external_visibility_changed)
            if isinstance(widget, Gtk.Label):
                widget.connect('notify::label', self._on_reflow_content_changed)
            else:
                widget.connect('notify::sensitive',
                               self._on_button_state_changed)
                if isinstance(widget, Gtk.ToggleButton):
                    widget.connect('notify::active',
                                   self._on_button_state_changed)
        self.mode_switch.connect('notify::visible',
                                 self._on_core_item_visibility_changed)
        self.diff_accept_button.connect(
            'clicked', lambda button: self._on_diff_accept_current
            and self._on_diff_accept_current())
        self._on_diff_nav_previous = None
        self._on_diff_nav_next = None
        self.diff_nav_prev_button.connect('clicked', self._on_diff_nav_prev_clicked)
        self.diff_nav_next_button.connect('clicked', self._on_diff_nav_next_clicked)

        # 分段控件在窗口控制组之前；窗口控制组由 MainWindow 接到其后，
        # 仅在主窗口内嵌右栏展开时可见。
        #
        # 用 Overlay 包一层，是为了在 Diff 档上叠一个"有新改动"的小圆点：
        # Adw.Toggle 是纯 GObject、不是 widget，没法单独给它加叠层。圆点
        # 画在一张铺满整组的 DrawingArea 上，位置由 diff 档在档位组里的
        # 实际顺序与图标盒在 draw_func 里算（GTK4 的 GtkWidget 没有可靠的
        # width 通知，不能靠 margin 跟随分配宽度）。
        self.mode_switch_overlay = Gtk.Overlay()
        self.mode_switch_overlay.set_valign(Gtk.Align.CENTER)
        self.mode_switch_overlay.set_child(self.mode_switch)
        self.diff_badge = Gtk.DrawingArea()
        self.diff_badge.set_halign(Gtk.Align.FILL)
        self.diff_badge.set_valign(Gtk.Align.FILL)
        self.diff_badge.set_can_target(False)
        self.diff_badge.add_css_class('diff-unread-badge')
        self.diff_badge.set_visible(False)
        # 圆点本身：纯装饰，语义由 tooltip/无障碍名承载（见 set_diff_unread）。
        self.diff_badge.set_draw_func(self._draw_diff_badge)
        self.mode_switch_overlay.add_overlay(self.diff_badge)

        # 窄宽收纳入口：被收起的按钮/状态在这里仍可操作。默认在首次 reflow
        # 确认没有溢出项后隐藏。
        self.more_button = Gtk.MenuButton()
        self.more_button.set_icon_name('view-more-symbolic')
        self.more_button.add_css_class('flat')
        self.more_button.connect(
            'notify::active', self._on_more_button_active_changed)
        shortcut_tooltips.set_tooltip(self.more_button, _('More Options'))
        a11y.label_widget(self.more_button, _('More Options'))

        # 工具栏行序集中在此声明——构造顺序不表达布局意图，读代码时只需要看
        # 这一处。三段式与左侧栏互为镜像（常驻控件在左、面板/档位切换在右）：
        #   左：常驻工具 → 当前档位专属控件
        #   中：瞬态状态文本（hexpand 弹簧，构建失败提示与 Diff 计数二选一）
        #   右：模式切换档位 + More 收纳入口
        # 常驻工具排在 diff 专属控件之前，切档不会平移它们；MainWindow 之后
        # 还会 prepend 返回按钮、append 窗口控制组，占住行首与行尾。
        # 首次分配前 more_button 保持可见，让 _refresh_width_cache 量到真实
        # 宽度；宽窗的第一次 do_allocate 会在绘制前把它收起，不会闪一帧。
        for widget in (
            self.magnifier_toggle, self.area_select_toggle,
            self.presentation_button, self.detach_button,
            self.diff_view_switch, self.diff_refresh_button,
            self.stale_label, self.diff_count_label,
            self.mode_switch_overlay, self.more_button,
        ):
            self.toolbar.append(widget)

        # 工具栏包进 Gtk.WindowHandle：侧栏顶部不是窗口标题栏，否则整条
        # 工具栏不可拖动窗口（issue #15）。空白处可拖动 / 双击最大化，
        # 按钮等子控件仍照常接收点击。弹出独立窗口时工具栏本身会被摘走
        # 迁进该窗口的 HeaderBar，收回时由 pdf_preview_window 重新挂回
        # 这个 handle（见 _restore_toolbar），故 handle 需保留为属性。
        self.toolbar_handle = Gtk.WindowHandle()
        self.toolbar_handle.set_child(self.toolbar)
        self.append(self.toolbar_handle)

        # ---- PDF 内容区：带边距 + 圆角的 card ----
        # set_overflow(HIDDEN) 让 PDF drawingarea 被裁剪到 border-radius 圆角内。
        # GTK4 CSS 不支持 overflow 属性，必须用 widget API。
        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_overflow(Gtk.Overflow.HIDDEN)

        # 各模式的空状态页（§5.3：无内容时不留白板）。PDF / 片段两档各有
        # 一份，文案与各自「什么时候会有内容」对应；diff 档由每文档一份的
        # DiffEmptyView 承担。
        self.pdf_status_page = Adw.StatusPage()
        self.pdf_status_page.set_icon_name('document-properties-symbolic')
        self.pdf_status_page.set_title(_('No Preview Available'))
        self.stack.add_named(self._status_card(self.pdf_status_page),
                             'pdf_status')

        self.snippet_status_page = Adw.StatusPage()
        self.snippet_status_page.set_icon_name('image-x-generic-symbolic')
        self.snippet_status_page.set_title(_('TikZ Snippet Preview'))
        self.snippet_status_page.set_description(
            _('Put the cursor inside a tikzpicture to preview it here'))
        self.stack.add_named(self._status_card(self.snippet_status_page),
                             'snippet_status')

        # 片段图视图：全应用共享一个（与每文档一份的 PDF 视图不同），
        # 只有当前可见文档驱动它——后台标签页不编译。
        self.snippet_view = snippet_preview_view.SnippetPreviewView()
        self.stack.add_named(self.snippet_view, 'snippet')

        # ---- 缩放悬浮组：覆盖在内容区右下角（参考 GNOME Papers）----
        # 单胶囊承载 − / 适应页宽 / 百分比 / +。宿主用面板级 overlay 而非
        # PreviewView.overlay：片段视图是 stack 的兄弟页，没有 PreviewView。
        self.zoom_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=_scaled_px(6))
        self.zoom_controls.add_css_class('preview-zoom-controls')
        self.zoom_controls.set_halign(Gtk.Align.END)   # 不 hexpand：宽度取自然值
        self.zoom_controls.set_valign(Gtk.Align.END)
        # 12px：stack_overlay 现在就是卡片内缘（外层卡片边距由 content_frame
        # 的 .preview-card 承担），故直接距内缘 12px、避开滚动条。
        # 底部面板出现时由 set_zoom_controls_bottom_inset() 继续上移。
        self.zoom_controls.set_margin_end(_scaled_px(self.ZOOM_CONTROLS_RIGHT_MARGIN))
        self.zoom_controls.set_margin_bottom(self._floating_bottom_margin)
        for widget in (self.zoom_out_button, self.fit_width_button,
                       self.zoom_level_button, self.zoom_in_button):
            self.zoom_controls.append(widget)
        # 初始隐藏；presenter 首次 update_buttons 按内容决定显隐。
        self.zoom_controls.set_visible(False)
        self.zoom_controls.connect(
            'notify::visible', self._on_floating_visibility_changed)
        for widget in (self.zoom_out_button, self.fit_width_button,
                       self.zoom_level_button, self.zoom_in_button):
            widget.connect(
                'notify::visible', self._on_floating_visibility_changed)

        # 圆角裁剪在分数缩放下是亚像素抗锯齿的，边缘像素会混入最底层子件
        # 颜色。PDF 页是白色，直接贴边会在卡片边缘留下 1px 白缝。让 stack
        # 相对卡片内缘内缩 1px：边缘只与卡片底色混合；sheet/摘要条仍铺满。
        self.stack_inset = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.set_margin_top(UIZoomManager.scale_px(1))
        self.stack.set_margin_bottom(UIZoomManager.scale_px(1))
        self.stack.set_margin_start(UIZoomManager.scale_px(1))
        self.stack.set_margin_end(UIZoomManager.scale_px(1))
        self.stack_inset.append(self.stack)

        # stack 的 overflow:HIDDEN 只服务卡片圆角裁剪；胶囊放 overlay 层，
        # 才不会被裁成半个 pill。
        self.stack_overlay = Gtk.Overlay()
        self.stack_overlay.set_vexpand(True)
        self.stack_overlay.set_child(self.stack_inset)
        self.stack_overlay.add_overlay(self.zoom_controls)
        self.stack_overlay.add_overlay(self.diff_nav_group)
        # 页码胶囊与右下缩放胶囊对称，贴内容区左下角。放在同一 overlay 层，
        # 同样不参与工具栏宽度分配。
        self.stack_overlay.add_overlay(self.page_indicator)
        self._sync_bottom_clearance()

        # Build Log 底部宿主放进预览内容区：BottomSheet 的覆盖范围就是
        # 圆角卡片内部（而不是整个右栏），面板使用库默认外观。外框卡片
        # 由 content_frame 承担，内层各页卡片不再重复边距/底色/圆角
        # （见 style_gtk.css 的 .preview-content-frame .preview-card）。
        self.build_log_host = Adw.BottomSheet()
        self.build_log_host.set_vexpand(True)
        self.build_log_host.set_content(self.stack_overlay)

        # 面板级 ToastOverlay 包住整个内容区（含缩放/页码胶囊所在的
        # stack_overlay），保证 toast 画在所有悬浮胶囊之上；此前 ToastOverlay
        # 挂在内层 PreviewView 里，toast 会被这两枚胶囊压住。
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_vexpand(True)
        self.toast_overlay.set_child(self.build_log_host)

        self.content_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_frame.add_css_class('preview-card')
        self.content_frame.add_css_class('preview-content-frame')
        self.content_frame.set_overflow(Gtk.Overflow.HIDDEN)
        self.content_frame.set_vexpand(True)
        # CSS 已把 .preview-content-frame 的底边距清零，这里用 API margin 作为
        # 唯一来源，才能和提示条进度逐帧同步（两者会叠加）。
        self.content_frame.set_margin_bottom(_scaled_px(self.CARD_BOTTOM_MARGIN))
        self.content_frame.append(self.toast_overlay)
        self.append(self.content_frame)

        # 链接目标提示栏：由 PreviewPanelPresenter 在文档切换时将当前
        # PreviewView 的 target_label_revealer 挂到此处（卡片之外），
        # 避免被卡片的 overflow:HIDDEN 裁剪。
        self.target_bar_placeholder = Gtk.Box()
        self.target_bar_placeholder.set_hexpand(True)
        self.append(self.target_bar_placeholder)

    # ------- 窄宽度连续收敛 -------

    def set_reflow_enabled(self, enabled):
        '''独立预览窗口使用原生 HeaderBar 布局，暂停面板内的宽度收敛。

        搬迁前由 PdfPreviewWindow 关闭，并把仍被收纳的控件恢复为基础可见；
        收回主窗口后重新开启。暂停期间不得再用旧的分配宽度计算可见性。'''
        self._reflow_enabled = bool(enabled)
        self._last_reflow_width = None
        if not enabled:
            # 独立窗口的 HeaderBar 有自己的宽度策略：恢复所有基础可见项，
            # 不把侧栏窄宽状态（以及 More 按钮）带过去。页码胶囊仍留在
            # 内容区左下角，恢复成完整形态（不保留窄栏的紧凑/让位状态）。
            self._page_label_compact = False
            self._page_indicator_suppressed = False
            self._applying_visibility = True
            try:
                for widget in self._reflow_widgets():
                    widget.set_visible(self._is_base_visible(widget))
                self.paging_of_label.set_visible(
                    self._is_base_visible(self.paging_of_label))
                self.more_button.set_visible(False)
            finally:
                self._applying_visibility = False
            self._sync_page_indicator_visibility()
            self._collapsed = set()
            self._last_content_width = 0
        else:
            self.request_reflow()

    def set_item_visible(self, widget, visible):
        '''presenter 设置基础可见性的唯一入口（兼容无通知的重复隐藏）。'''
        visible = bool(visible)
        if widget in self._reflow_widgets():
            shown = visible and (
                not self._reflow_enabled or widget not in self._collapsed)
        elif widget is self.paging_of_label:
            # 页码胶囊的 of N 参与悬浮层窄宽适配：基础可见之外还要看
            # 是否处于紧凑态（窄栏先收掉它，只留页码框）。
            shown = visible and not self._page_label_compact
        else:
            shown = visible
        # 高频调用方（缩放动画期间每帧调用的 update_label / update_buttons）
        # 常常只是重申同一状态；状态未变时直接返回，避免无意义地失效 reflow
        # 并同步递归重算整个工具栏。
        if (self._base_visible.get(widget) == visible
                and widget.get_visible() == shown):
            return
        self._base_visible[widget] = visible
        if widget.get_visible() != shown:
            self._applying_visibility = True
            try:
                widget.set_visible(shown)
            finally:
                self._applying_visibility = False
        if shown and self._is_base_visible(widget):
            # 新显示/文本可能有变化；只失效该控件与悬浮胶囊的缓存。
            self._width_cache.pop(widget, None)
            self._dirty_widths.discard(widget)
        if widget is self.paging_of_label:
            self._floating_widths_cache = None
        self._last_reflow_width = None
        if widget in self._actionable_widgets():
            self._schedule_overflow_menu_refresh()
        # 立即在当前宽度重算：重新显示一个刚恢复基础可见性的按钮时，不能
        # 一直等到下一次窗口 resize 才决定它是否应进入 overflow。
        if self._reflow_enabled and self._last_content_width > 1:
            self.reflow_for_width(self._last_content_width)
        else:
            self.request_reflow()
        GLib.idle_add(self._notify_core_width_changed)

    def _on_external_visibility_changed(self, widget, parameter):
        '''区分 presenter 的基础可见性变化与本视图的收敛隐藏。

        presenter 仍沿用既有 set_visible() 调用，不要求逐个改成新 API。
        非收敛期间的 visible 通知视为基础状态；收敛期间由 _apply_collapsed
        发出的通知只是同一结果的回声，不能把 _base_visible 改成 False。'''
        if not self._applying_visibility:
            self._base_visible[widget] = bool(widget.get_visible())
            self._last_reflow_width = None
            self.request_reflow()
            GLib.idle_add(self._notify_core_width_changed)

    def _is_base_visible(self, widget):
        return self._base_visible.get(widget, True)

    def _on_page_spin_key_pressed(self, _controller, keyval, _keycode, state):
        if self.ime_preedit.is_composing:
            return False
        if keyval not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            return False
        blocked = (Gdk.ModifierType.CONTROL_MASK
                   | Gdk.ModifierType.ALT_MASK
                   | Gdk.ModifierType.SHIFT_MASK)
        if state & blocked:
            return False
        self.page_spin.update()
        self.page_spin.emit('activate')
        return True

    def _on_reflow_content_changed(self, widget, parameter=None):
        # 隐藏控件 measure()=0：可见控件立即失效，隐藏控件标记脏位，等重新
        # 可见时再测量；其余控件沿用缓存，避免侧栏动画每帧重复 Pango 测量。
        self._dirty_widths.add(widget)
        if widget.get_visible():
            self._width_cache.pop(widget, None)
        if widget is self.paging_of_label:
            self._floating_widths_cache = None
        self._last_reflow_width = None
        self.request_reflow()

    def _on_floating_visibility_changed(self, _widget, _parameter=None):
        '''缩放胶囊或内部按钮显隐变化：只失效悬浮宽度缓存。'''
        if self._floating_measuring:
            return
        self._floating_widths_cache = None
        self._last_reflow_width = None
        self._sync_bottom_clearance()
        self.request_reflow()

    def _on_core_item_visibility_changed(self, widget, parameter):
        '''模式切换不参与收起，但会改变核心宽度。'''
        self._last_reflow_width = None
        self.request_reflow()
        if self._reflow_enabled:
            GLib.idle_add(self._notify_core_width_changed)

    def _on_page_indicator_child_visible(self, _widget, _pspec):
        '''页码胶囊跟随两个子控件显隐；presenter 直接 set_visible 时也生效。'''
        if self._floating_measuring:
            return
        self._floating_widths_cache = None
        self._sync_page_indicator_visibility()
        self._last_reflow_width = None
        self.request_reflow()

    def _sync_page_indicator_visibility(self):
        '''胶囊只在页码框或 of N 任一可见时显示；窄宽让位时整体隐藏。'''
        visible = (not self._page_indicator_suppressed
                   and (self.page_spin.get_visible()
                        or self.paging_of_label.get_visible()))
        if self.page_indicator.get_visible() != visible:
            self.page_indicator.set_visible(visible)
        self._sync_bottom_clearance()

    def _sync_bottom_clearance(self):
        '''底部胶囊可见时为滚动内容预留让位带，避免压住 PDF 正文。

        胶囊仍是浮在卡片底角的控件，只让 stack 在胶囊上方结束；胶囊全部
        隐藏（无 PDF、片段未就绪、窄宽让位）时让位带归零，内容重新贴满。'''
        inset = getattr(self, 'stack_inset', None)
        if inset is None:
            return
        visible = (self.zoom_controls.get_visible()
                   or self.page_indicator.get_visible())
        clearance = (_scaled_px(
            self.ZOOM_CONTROLS_MARGIN
            + self.FLOATING_CAPSULE_HEIGHT
            + self.FLOATING_CAPSULE_CLEARANCE) if visible else 0)
        if clearance == self._bottom_clearance:
            return
        self._bottom_clearance = clearance
        inset.set_margin_bottom(clearance)

    def _notify_core_width_changed(self):
        '''通知主窗口重算 inline 侧栏下限与三栏折叠阈值。'''
        window = self.get_root()
        refresh = getattr(window, '_schedule_adaptive_widths', None)
        if callable(refresh):
            refresh()
        return False

    def _on_button_state_changed(self, widget, parameter):
        # 已打开的菜单不能换模型，但 action 的 enabled/state 可以就地更新；
        # 模型结构（哪些项出现）等菜单关闭后再重建。
        for name, source in self._menu_action_sources.items():
            if source is not widget:
                continue
            action = self._menu_actions.get(name)
            if action is None:
                continue
            action.set_enabled(widget.get_sensitive())
            if isinstance(widget, Gtk.ToggleButton):
                action.set_state(
                    GLib.Variant.new_boolean(widget.get_active()))
        self._schedule_overflow_menu_refresh()

    def request_reflow(self):
        '''文本、计数或模式变化后补算；这些变化不改变工具栏的分配宽度。'''
        if self._reflow_pending or not self._reflow_enabled:
            return
        self._reflow_pending = True
        GLib.idle_add(self._reflow_after_change)

    def _reflow_after_change(self):
        self._reflow_pending = False
        if not self._reflow_enabled:
            return False
        self._last_reflow_width = None
        width = self._last_content_width
        if width <= 1:
            outer_width = self.toolbar.get_width()
            width = max(1,
                        outer_width
                        - _scaled_px(self._TOOLBAR_HORIZONTAL_PADDING))
        if width > 1:
            self.reflow_for_width(width)
        return False

    @staticmethod
    def _measure_natural(widget):
        minimum, natural, _baseline_min, _baseline_nat = widget.measure(
            Gtk.Orientation.HORIZONTAL, -1)
        return max(minimum, natural)

    def _refresh_width_cache(self):
        '''隐藏控件 measure() 返回 0，必须缓存其最后可见宽度。

        可见控件也只在首次或内容变化（脏位）时测量：侧栏开合动画每帧都会
        经过 reflow_for_width，重复 measure 走完整 Pango 排版的代价远高于
        后面的纯算术收敛。'''
        for widget in self._reflow_widgets():
            if not widget.get_visible():
                continue
            if widget in self._dirty_widths or widget not in self._width_cache:
                self._width_cache[widget] = self._measure_natural(widget)
                self._dirty_widths.discard(widget)
        if self.more_button.get_visible() and self._more_button_width <= 0:
            self._more_button_width = self._measure_natural(self.more_button)

    def _reflow_widgets(self):
        return tuple(getattr(self, name) for name in self._COLLAPSE_ORDER)

    def _toolbar_children(self):
        children = []
        child = self.toolbar.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        return children

    def _toolbar_spacing_total(self, visible_count):
        if visible_count <= 1:
            return 0
        spacing = self.toolbar.get_spacing()
        return spacing * (visible_count - 1)

    def _required_width(self, collapsed):
        '''候选可见子件按完整自然宽度排列所需的内容宽度。

        与 layout manager 的 do_allocate 宽度同口径（已扣除 CSS padding）。
        stale_label / diff_count_label 是 hexpand 弹簧，宽度记 0，但
        仍占两侧 spacing，因此计入数量。'''
        total = 0
        visible_count = 0
        for child in self._toolbar_children():
            if child is self.more_button:
                continue
            if child in collapsed:
                continue
            if child in self._reflow_widgets() and not self._is_base_visible(child):
                continue
            if not child.get_visible() and child not in collapsed:
                # 候选恢复项当前虽不可见，仍按缓存宽度判断恢复后能否放下；
                # 非收敛子件（如尚未显示的返回按钮）不做候选恢复。
                if child not in self._reflow_widgets():
                    continue
            if child is self.stale_label or child is self.diff_count_label:
                if not child.get_visible():
                    continue
                width = 0
            else:
                width = self._width_cache.get(child)
                if width is None:
                    width = self._measure_natural(child)
                if width <= 0 and child in self._reflow_widgets():
                    # 启动早期不可见控件量到 0，不能据此误判“放得下”。
                    width = 34 if isinstance(child, Gtk.Button) else 0
            total += width
            visible_count += 1
        if self._has_actionable_overflow(collapsed):
            total += self._more_button_width or self._measure_natural(
                self.more_button)
            visible_count += 1
        return total + self._toolbar_spacing_total(visible_count)

    def _actionable_widgets(self):
        return tuple(getattr(self, name) for name in self._ACTIONABLE_OVERFLOW)

    def _has_actionable_overflow(self, collapsed):
        return any(widget in collapsed and self._is_base_visible(widget)
                   for widget in self._actionable_widgets())

    def _compute_collapsed(self, allocated_width):
        if allocated_width <= 1 or not self._reflow_enabled:
            return set(self._collapsed)
        budget = allocated_width - _scaled_px(self._REFLOW_SAFETY_MARGIN)
        collapsed = set(self._collapsed)

        # 先尝试放回：按收起顺序的逆序恢复，并要求迟滞带。以当前集合为
        # 起点，阈值附近的 ±1px 分配抖动不会造成来回翻转。
        for name in reversed(self._COLLAPSE_ORDER):
            widget = getattr(self, name)
            if widget not in collapsed or not self._is_base_visible(widget):
                continue
            candidate = collapsed - {widget}
            if (self._required_width(candidate)
                    + _scaled_px(self._REFLOW_HYSTERESIS) <= budget):
                collapsed = candidate
            else:
                break

        # 再按优先级收起，直到所有保留项完整放得下。
        for name in self._COLLAPSE_ORDER:
            if self._required_width(collapsed) <= budget:
                break
            widget = getattr(self, name)
            if self._is_base_visible(widget):
                collapsed.add(widget)
        return collapsed

    def _apply_collapsed(self, collapsed):
        changed = collapsed != self._collapsed
        self._applying_visibility = True
        try:
            for widget in self._reflow_widgets():
                visible = self._is_base_visible(widget) and widget not in collapsed
                if widget.get_visible() != visible:
                    widget.set_visible(visible)
            more_visible = self._has_actionable_overflow(collapsed)
            if self.more_button.get_visible() != more_visible:
                self.more_button.set_visible(more_visible)
        finally:
            self._applying_visibility = False
        self._sync_center_spring()
        self._collapsed = set(collapsed)
        if changed:
            self._schedule_overflow_menu_refresh()

    def _sync_center_spring(self):
        '''确保中段空白始终有一个控件占据 hexpand 弹簧。

        diff_count_label 可见时由它居中；否则由 stale_label 占据。弹出到独立
        窗口时宽度由 HeaderBar 的左右两组自己分配，弹簧会把居中标题挤偏，
        两处都不占（见 pdf_preview_window._move_toolbar_into_headerbar）。
        '''
        count_shown = self.diff_count_label.get_visible()
        expand = not count_shown and self._reflow_enabled
        if self.stale_label.get_hexpand() != expand:
            self.stale_label.set_hexpand(expand)

    def _update_diff_center_text(self):
        '''把刷新状态、计数与来源说明合并为一行居中显示。

        格式："Updating… · 98 changes · Comparing the working tree…"
        只有其中一部分时不加分隔符。
        '''
        parts = []
        if self._diff_refreshing:
            parts.append(_('Updating\u2026'))
        if self._diff_count_text:
            parts.append(self._diff_count_text)
        if self._diff_source_text:
            parts.append(self._diff_source_text)
        combined = ' \u00b7 '.join(parts)
        if combined:
            self.diff_count_label.set_text(combined)
            self.diff_count_label.set_tooltip_text(combined)
            self.set_item_visible(self.diff_count_label, True)
        else:
            self.diff_count_label.set_text('')
            self.diff_count_label.set_tooltip_text(None)
            self.set_item_visible(self.diff_count_label, False)
        self._sync_center_spring()
        self._last_reflow_width = None
        self.request_reflow()

    def reflow_for_width(self, content_width):
        '''按 layout manager 给出的内容宽度在分配前同步收敛。'''
        if not self._reflow_enabled or content_width <= 1:
            return
        if content_width == self._last_reflow_width:
            return
        self._last_reflow_width = content_width
        self._last_content_width = content_width
        collapsed = set(self._collapsed)
        for _pass in range(len(self._COLLAPSE_ORDER) + 1):
            self._refresh_width_cache()
            collapsed = self._compute_collapsed(content_width)
            if collapsed == self._collapsed:
                break
            self._apply_collapsed(collapsed)
        # 即使集合没变，也要重新应用基础可见性：presenter 可能刚刚直接
        # show 过某个本应收起的按钮。
        self._apply_collapsed(collapsed)
        self._apply_floating_fit(content_width)

    def _measure_floating_widths(self):
        '''量出缩放胶囊与页码胶囊的完整 / 紧凑（无 of N）宽度。

        两个胶囊在无内容、片段模式下可能整体或部分隐藏；measure() 对
        隐藏控件返回 0，所以临时显示后测量并在 finally 恢复原状态
        （与 workspace_viewgtk._measure_hidden_control_width 同一做法）。'''
        widgets = (self.zoom_controls, self.page_indicator,
                   self.page_spin, self.paging_of_label)
        saved = tuple((widget, widget.get_visible()) for widget in widgets)
        self._floating_measuring = True
        try:
            for widget, visible in saved:
                if not visible:
                    widget.set_visible(True)
            self.paging_of_label.set_visible(True)
            zoom_width = self._measure_natural(self.zoom_controls)
            full_width = self._measure_natural(self.page_indicator)
            self.paging_of_label.set_visible(False)
            compact_width = self._measure_natural(self.page_indicator)
        finally:
            for widget, visible in saved:
                widget.set_visible(visible)
            self._floating_measuring = False
        return zoom_width, full_width, compact_width

    def _apply_floating_fit(self, content_width):
        '''底部两枚悬浮胶囊的窄宽适配。

        宽度不足时先收起 of N、只留页码框；仍放不下就整体隐藏页码胶囊，
        把底边让给右下角缩放胶囊；宽度恢复后按原状态还原。浮层不参与
        工具栏的宽度分配，所以这层适配必须单独算。'''
        panel_width = (content_width
                       + _scaled_px(self._TOOLBAR_HORIZONTAL_PADDING))
        overlay_width = panel_width - _scaled_px(self.FLOATING_OVERLAY_INSET)
        reserved = _scaled_px(
            self.ZOOM_CONTROLS_RIGHT_MARGIN * 2
            + self.FLOATING_CAPSULES_GAP)
        available = overlay_width - reserved
        widths = self._floating_widths_cache
        if widths is None:
            widths = self._measure_floating_widths()
            self._floating_widths_cache = widths
        zoom_width, full_width, compact_width = widths
        room = available - zoom_width
        compact = full_width > room
        suppressed = compact and compact_width > room
        if (compact != self._page_label_compact
                or suppressed != self._page_indicator_suppressed):
            self._page_label_compact = compact
            self._page_indicator_suppressed = suppressed
            shown = self._is_base_visible(self.paging_of_label) and not compact
            self._applying_visibility = True
            try:
                self.paging_of_label.set_visible(shown)
            finally:
                self._applying_visibility = False
        self._sync_page_indicator_visibility()

    def _on_more_button_active_changed(self, button, parameter):
        if not button.get_active() and self._overflow_menu_dirty:
            self._schedule_overflow_menu_refresh()

    def _schedule_overflow_menu_refresh(self):
        self._overflow_menu_dirty = True
        if self._overflow_menu_pending:
            return
        # Gtk.MenuButton 的 popover 正在使用模型时调用 set_menu_model 会
        # 拆掉 popover，按钮可能停在按下态（gtk-pitfalls 1.5）。等关闭后
        # 由 notify::active 再调度。
        if self.more_button.get_active():
            return
        self._overflow_menu_pending = True
        GLib.idle_add(self._refresh_overflow_menu)

    def _refresh_overflow_menu(self):
        self._overflow_menu_pending = False
        if self.more_button.get_active():
            return False
        # 菜单只承载可操作项；纯状态标签收起后不生成不可点击的菜单项。
        model = Gio.Menu()
        for name in self._COLLAPSE_ORDER:
            widget = getattr(self, name)
            if widget not in self._collapsed or not self._is_base_visible(widget):
                continue
            if name == 'diff_count_label':
                continue
            item = self._create_overflow_item(name, widget)
            if item is not None:
                model.append_item(item)
        self.more_button.set_menu_model(model)
        self._overflow_menu_dirty = False
        return False

    def _create_overflow_item(self, name, widget):
        '''为收起的按钮建立等价菜单项，点击仍走原按钮的控制器。'''
        labels = {
            'magnifier_toggle':
                _('Magnifier: hold left mouse button on the PDF to zoom'),
            'area_select_toggle': _('Select an Area for AI Annotation'),
            'detach_button': _('Detach Preview to Separate Window'),
            'diff_refresh_button': _('Refresh Diff'),
        }
        action_names = {
            'magnifier_toggle': 'magnifier',
            'area_select_toggle': 'area-select',
            'detach_button': 'detach',
            'diff_refresh_button': 'diff-refresh',
        }
        if name == 'presentation_button':
            # 演示动作已有全局快捷键、命令面板和独立窗口 action 接线，
            # 菜单直接复用，避免再复制一份路由。
            label = (_('Exit Fullscreen PDF Preview') if widget.get_active()
                     else _('Fullscreen PDF Preview'))
            item = Gio.MenuItem.new(label, 'win.toggle-preview-presentation')
        elif name in labels:
            action_name = action_names[name]
            action = self._ensure_button_action(action_name, widget)
            action.set_enabled(widget.get_sensitive())
            item = Gio.MenuItem.new(
                labels[name], 'preview-panel.' + action_name)
        else:
            return None
        return item

    def _ensure_button_action(self, name, widget):
        '''把原按钮的 clicked/toggled 暴露为 preview-panel.* 菜单动作。'''
        action = self._menu_actions.get(name)
        if action is not None:
            return action
        if isinstance(widget, Gtk.ToggleButton):
            action = Gio.SimpleAction.new_stateful(
                name, None, GLib.Variant.new_boolean(widget.get_active()))
        else:
            action = Gio.SimpleAction.new(name, None)

        def activate(action, parameter, source=widget):
            if isinstance(source, Gtk.ToggleButton):
                source.set_active(not source.get_active())
            else:
                source.emit('clicked')

        action.connect('activate', activate)
        if self._menu_action_group is None:
            self._menu_action_group = Gio.SimpleActionGroup()
            # 挂在面板而不是 toolbar：工具栏的直接子件会在独立窗口中搬迁，
            # action group 留在面板上，两个顶层窗口都能沿祖先链解析。
            self.insert_action_group('preview-panel', self._menu_action_group)
        self._menu_action_group.add_action(action)
        self._menu_actions[name] = action
        self._menu_action_sources[name] = widget
        return action

    def core_minimum_width(self):
        '''返回窄宽布局必须保留的核心内容宽度（不含 CSS padding）。

        主窗口把它作为侧栏宽度请求；Gtk.Widget 的 measure 会把自身 CSS
        padding 加回，因此这里与 do_allocate 一样只算子件排列区。
        可收起项按「全部收进 More 菜单」计算，避免当前模式和计数让阈值跳动。'''
        return (self._required_width(set(self._reflow_widgets()))
                + _scaled_px(self._TOOLBAR_HORIZONTAL_PADDING))

    @staticmethod
    def _on_stale_label_changed(label, parameter=None):
        '''失败提示被省略时，tooltip 仍提供完整句子。'''
        label.set_tooltip_text(label.get_label() or None)

    @staticmethod
    def _status_card(status_page):
        '''把 StatusPage 包进与内容区一致的卡片，避免空状态贴边/露底色。'''
        status_page.add_css_class('compact')
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.set_hexpand(True)
        card.set_vexpand(True)
        card.add_css_class('preview-card')
        card.set_overflow(Gtk.Overflow.HIDDEN)
        card.append(status_page)
        return card

    def show_mode_status(self, mode):
        '''显示当前模式对应的空状态页（PDF / 片段）。

        diff 有自己的状态视图（DiffEmptyView），不在本 stack 里；这里按
        mode 兜底到 PDF，避免切模式时留在错误页。'''
        name = 'snippet_status' if mode == 'snippet' else 'pdf_status'
        self.stack.set_visible_child_name(name)

    def set_zoom_percentage(self, text):
        '''百分比写标签，并让 menubutton 的读屏描述带上数值。

        MenuButton 的 LABEL 是「Set zoom level」，读屏听不到百分比；
        DESCRIPTION 放纯数字文本，不引入新的可译字符串。'''
        self.zoom_level_label.set_text(text)
        self.zoom_level_button.update_property(
            [Gtk.AccessibleProperty.DESCRIPTION], [text])

    def set_target_bar_progress(self, progress):
        '''与链接目标提示条同帧收拢卡片底边距（6px → 0）。

        卡片视觉边界现在是 content_frame，提示条在它下方；进度驱动同一
        条动画时钟，避免 CSS 过渡与 Adw 动画两套时钟错位造成底缘弹跳。
        '''
        self.content_frame.set_margin_bottom(
            round(_scaled_px(self.CARD_BOTTOM_MARGIN) * (1.0 - progress)))

    def set_zoom_controls_bottom_inset(self, inset):
        '''把底部两枚悬浮胶囊一起上移，避开覆盖在预览区底部的构建日志面板。

        inset 是面板可见高度；0 表示恢复默认贴底位置。右下缩放胶囊与
        左下页码胶囊必须同步，否则两者会一高一低地错开。只在值变化时写
        margin，避免布局回调里反复触发重排。
        '''
        inset = max(0, int(inset))
        if inset == self._floating_bottom_inset:
            return
        self._floating_bottom_inset = inset
        margin = _scaled_px(self.ZOOM_CONTROLS_MARGIN) + inset
        if margin == self._floating_bottom_margin:
            return
        self._floating_bottom_margin = margin
        self.zoom_controls.set_margin_bottom(margin)
        self.page_indicator.set_margin_bottom(margin)

    def set_diff_toggle_visible(self, enabled):
        '''启用/禁用 Diff 档位（**不增删**档位本身）。

        档位在构造时建好、之后常驻（见 __init__ 的说明）。这里只表达
        "这份文档能不能产出排版级 diff"：非 LaTeX / 没有预览工具链时禁用
        （置灰），可编译时启用。用禁用而不是移除，既避免了 ToggleGroup
        动态增删的测量缺陷，也让"这份文档不支持 Diff"这件事在界面上可见
        （置灰本身就是解释），而不是档位忽隐忽现。
        '''
        self.diff_toggle.set_enabled(bool(enabled))

    def _diff_toggle_index(self):
        '''Diff 档在 ToggleGroup 里的当前位置（按 name 查找，找不到返回 -1）。'''
        for index in range(self.mode_switch.get_n_toggles()):
            toggle = self.mode_switch.get_toggle(index)
            if toggle is not None and toggle.get_name() == 'diff':
                return index
        return -1

    def _draw_diff_badge(self, area, ctx, width, height):
        """在 Diff 档图标的右上角画实心小圆点。

        颜色交给 CSS（深浅主题自适应）；DrawingArea 铺满整组，横向位置
        按 Diff 档的实际顺序计算（不假设它固定是倒数第二档——档位数量
        曾随 Help 的迁入迁出变化，按 count 推算会把圆点画到相邻档上）。
        """
        count = self.mode_switch.get_n_toggles()
        if count <= 0 or width <= 0 or height <= 0:
            return
        index = self._diff_toggle_index()
        if index < 0:
            return
        radius = float(UIZoomManager.scale_px(4))
        icon_size = float(UIZoomManager.scale_px(self._MODE_TOGGLE_ICON_SIZE))
        # 各档等宽、图标在档位内水平垂直居中；圆点以图标右上角为圆心。
        cell_width = width / count
        x = (index + 0.5) * cell_width + icon_size / 2
        y = height / 2 - icon_size / 2
        ctx.arc(x, y, radius, 0, 2 * 3.141592653589793)
        # 与 .diff-unread-badge 的 @accent_color 保持一致；高对比度/明暗切换
        # 交给主题语义色，不写死 RGB。无主窗口（无显示单测）时退回旧蓝色。
        if ColorManager.main_window is not None:
            color = ColorManager.get_ui_color('accent_color')
            ctx.set_source_rgba(color.red, color.green, color.blue, color.alpha)
        else:
            ctx.set_source_rgba(0.30, 0.62, 0.98, 1.0)
        ctx.fill()

    def set_diff_unread(self, unread):
        """显示/隐藏 Diff 档上的"有新改动"圆点。

        `unread` 只表达"有未看过的改动"这个事实，不承担计数——小圆点里
        塞数字在紧凑侧栏里读不清，具体处数在档位里的导航器与计数里看。
        """
        self.diff_badge.set_visible(bool(unread))
        toggle = self.mode_switch.get_toggle_by_name('diff')
        # 禁用态（文档不支持）保留默认 tooltip，不改文案。
        if toggle is not None and toggle.get_enabled():
            base = _('Review Changes Since the Baseline')
            toggle.set_tooltip(
                _('{base} — new changes').format(base=base) if unread else base)

    def set_diff_refreshing(self, refreshing):
        self._diff_refreshing = bool(refreshing)
        self._update_diff_center_text()
        self.diff_refresh_button.set_sensitive(not refreshing)

    def set_diff_refresh_button_visible(self, visible):
        self.set_item_visible(self.diff_refresh_button, bool(visible))

    def set_diff_source_hint(self, text):
        '''设置来源说明（与计数合并显示，None/空串 = 无说明）。'''
        self._diff_source_text = text or ''
        self._update_diff_center_text()

    def set_diff_view_switch_visible(self, visible):
        self.set_item_visible(self.diff_view_switch, bool(visible))

    def set_diff_view_switch_sensitive(self, sensitive):
        for name in ('full', 'accepted'):
            toggle = self.diff_view_switch.get_toggle_by_name(name)
            if toggle is not None:
                toggle.set_enabled(bool(sensitive))

    def set_diff_view_mode(self, mode):
        '''把切换器拨到 full/accepted；未知名字不赋值（ToggleGroup 会报错）。'''
        if self.diff_view_switch.get_toggle_by_name(mode) is None:
            return
        self.diff_view_switch.set_active_name(mode)

    def set_diff_count(self, count, accepted=False):
        """显示"N 处改动 / N 处已接受"（与来源说明合并居中）。"""
        if not count:
            self._diff_count_text = ''
        elif accepted:
            self._diff_count_text = _('{} accepted').format(count)
        else:
            self._diff_count_text = _ngettext(
                '{} change', '{} changes', count).format(count)
        self._update_diff_center_text()

    def set_diff_nav_visible(self, visible):
        '''导航组跟着 diff 档走：只有正看着 diff PDF 且确有改动/可接受项时才给
        （否则一排 0/0 的死按钮只是占位）。'''
        self.set_item_visible(self.diff_nav_group, visible)

    def set_diff_nav_buttons_visible(self, visible):
        '''只控制右侧胶囊本体（批量接受按钮可独立于胶囊显示）。'''
        self.diff_nav.set_visible(bool(visible))

    def set_diff_accept_all(self, visible, label='', tooltip=''):
        '''上方批量接受按钮：仅图标，动作名与说明由 tooltip 承载。'''
        label = label or ''
        tooltip = tooltip or ''
        if label and tooltip:
            tooltip_text = '{} — {}'.format(label, tooltip)
        else:
            tooltip_text = label or tooltip
        self.diff_accept_all_button.set_tooltip_text(tooltip_text or None)
        self.diff_accept_all_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [label or tooltip_text or _('Accept All')])
        if tooltip:
            self.diff_accept_all_button.update_property(
                [Gtk.AccessibleProperty.DESCRIPTION], [tooltip])
        self.diff_accept_all_button.set_visible(bool(visible))

    def set_diff_accept_all_handler(self, handler):
        self._on_diff_accept_all = handler

    def set_diff_nav_state(self, index, total, accepted_mode=False):
        '''index 0-based、total 为改动处数：更新三个悬浮按钮的禁用状态。

        两端不循环：审阅是有终点的线性过程，最后一处再点"下一处"跳回
        第一处会让人分不清"看完了"还是"又开始了"；当前位置的编号由 PDF
        上的改动角标表达，工具栏不再单列 "1/101" 计数。'''
        self.diff_accept_button.set_visible(not accepted_mode)
        if total <= 0:
            self.diff_nav_prev_button.set_sensitive(False)
            self.diff_nav_next_button.set_sensitive(False)
            self.diff_accept_button.set_sensitive(False)
            return
        self.diff_nav_prev_button.set_sensitive(index > 0)
        self.diff_nav_next_button.set_sensitive(index < total - 1)
        if not accepted_mode:
            self.diff_accept_button.set_sensitive(True)

    def set_diff_nav_handlers(self, previous, next_, accept=None):
        self._on_diff_nav_previous = previous
        self._on_diff_nav_next = next_
        if accept is not None:
            self._on_diff_accept_current = accept

    def _on_diff_nav_prev_clicked(self, button):
        if self._on_diff_nav_previous is not None:
            self._on_diff_nav_previous()

    def _on_diff_nav_next_clicked(self, button):
        if self._on_diff_nav_next is not None:
            self._on_diff_nav_next()
