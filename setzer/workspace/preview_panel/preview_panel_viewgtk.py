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
from gi.repository import Adw, Gtk, Pango

from setzer.app.color_manager import ColorManager
from setzer.helpers import a11y
from setzer.popovers.popover_manager import PopoverManager

# ngettext 在生产环境由启动脚本注入 builtins；这里取 builtins 上的那份，
# 缺失（测试/未注入）时退回 gettext 的同名函数，保证模块可独立导入。
import builtins as _builtins
import gettext as _gettext
_ngettext = getattr(_builtins, 'ngettext', _gettext.ngettext)
import setzer.workspace.preview_panel.snippet_preview_view as snippet_preview_view


class PreviewPanelView(Gtk.Box):
    '''PDF 预览面板的视图层。

    Pass-12 重构：与左侧栏（Symbols / Document Structure）保持一致的
    "内嵌工具栏 + 内容区" 结构：
      - 顶部 .sidebar-toolbar 工具栏：左侧 page spinner + of N 标签，
        右侧放大镜/区域选择/弹出按钮（主题重着色与外部查看器在右键菜单）；
        缩放四件套悬浮在内容区右下角。
      - 下方 .preview-card 内容区：PDF stack，带边距与圆角，呈"卡片"外观；
        构建日志的 AdwBottomSheet 宿主也放在这层卡片内部，只在卡片范围内
        覆盖 PDF 下部。
    工具栏样式与左侧栏统一（.sidebar-toolbar CSS class），不再使用 Gtk.ActionBar
    （原 ActionBar 在面板顶部绘制了一条 inset 分隔线，与左侧栏样式不一致）。
    标题栏不再覆盖预览面板，由 workspace_viewgtk 将 headerbar overlay 移到
    document_stack_wrapper 上，预览侧栏整体（含工具栏）与左侧栏行为一致。
    '''

    # 缩放胶囊距卡片内缘的默认间距（原 18px 减去卡片 6px 外边距）。
    ZOOM_CONTROLS_MARGIN = 12
    # 卡片底边距：目标提示条滑入时由 set_target_bar_progress 收拢到 0。
    CARD_BOTTOM_MARGIN = 6

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        # 宽度下限不写死像素：MainWindow 按本页与帮助页工具栏的最小宽度
        # 统一设置（见 workspace_viewgtk._refresh_adaptive_widths）。
        self.add_css_class('preview')
        # 构建日志底部面板展开/露头时，缩放胶囊按此额外上移，避免被盖住。
        self._zoom_bottom_inset = 0
        self._zoom_bottom_margin = self.ZOOM_CONTROLS_MARGIN

        # ---- 顶部内嵌工具栏（与左侧栏 .sidebar-toolbar 统一外观）----
        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.toolbar.add_css_class('sidebar-toolbar')
        self.toolbar.set_valign(Gtk.Align.START)
        self.toolbar.set_halign(Gtk.Align.FILL)

        # 模式/面板切换（整篇 PDF / 片段图 / 帮助 / Diff）：Adw.ToggleGroup
        # 分段控件（图标档）。四档纯图标、无文字，tooltip 兼作无障碍名。
        # presenter 按**档位名**裁决（不按索引），help 档切到帮助面板，
        # 其余是预览内容模式。恒有一档亮着。
        #
        # 四档**全部在构造时建好**，之后不再增删：
        #   * 档位本来就已经常驻（Diff 跟着"能不能产出 PDF"走，不跟结果走），
        #     动态增删的前提消失了；
        #   * 而且 Adw.ToggleGroup 动态 add 之后不会重新测量底板——实测第 4 个
        #     档位会带着白色选中底"悬"在胶囊底板之外（截图确认过），是真实
        #     的视觉缺陷。静态建好就没有这个问题。
        # 「没有结果时不该有死档位」由空状态页解决（进去有解释与入口），
        # 不再靠隐藏档位。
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
        # 帮助档放最后：切到帮助面板（合并了原先独立的 switch to help 按钮）。
        # 弹出预览独立窗口时此档被禁用（见 presenter 的
        # on_preview_pop_state_changed 与 workspace.pop_out / pop_in）。
        self.help_toggle = Adw.Toggle(
            name='help', icon_name='help-browser-symbolic',
            tooltip=_('Switch to Help'))
        self.mode_switch.add(self.help_toggle)
        # Adw.Toggle 是 model，无障碍名落在 ToggleGroup 内部的按钮子件上。
        a11y.label_toggle_group(self.mode_switch)
        self.mode_switch.set_active(0)

        # 页码指示器（可输入跳转）— SpinButton + "of N" 标签
        self.page_spin = Gtk.SpinButton()
        self.page_spin.set_range(1, 1)
        self.page_spin.set_increments(1, 1)
        self.page_spin.set_digits(0)
        self.page_spin.set_halign(Gtk.Align.START)
        self.page_spin.set_hexpand(False)
        self.page_spin.set_editable(True)
        self.page_spin.set_can_focus(True)
        # 数字居中（GTK CSS 不支持 text-align，需用 Editable 接口设置）。
        self.page_spin.set_alignment(0.5)
        for child in self.page_spin:
            if isinstance(child, Gtk.Button):
                child.set_visible(False)
        self.page_spin.add_css_class('preview-page-entry')
        self.toolbar.append(self.page_spin)

        self.paging_of_label = Gtk.Label()
        self.paging_of_label.set_xalign(0)
        self.paging_of_label.set_hexpand(False)
        self.paging_of_label.add_css_class('dimmed')
        self.toolbar.append(self.paging_of_label)

        # 构建失败提示：居中显示在页码区与右侧按钮之间的空白区，红色突出严重性。
        # 该标签始终占位（hexpand）以把右侧按钮推到最右；无提示时文本为空。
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
        self.toolbar.append(self.stale_label)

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
        self.toolbar.append(self.magnifier_toggle)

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
        self.toolbar.append(self.area_select_toggle)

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
        self.toolbar.append(self.presentation_button)

        # 弹出为独立窗口：多显示器场景下把预览拖到另一块屏。图标 window-new-symbolic
        # 是 GNOME「新建/弹出窗口」惯用图标。popped_out 状态下此按钮由 presenter 隐藏
        # （独立窗口已 detached，收回走窗口关闭按钮）。
        self.detach_button = Gtk.Button(icon_name='window-new-symbolic')
        self.detach_button.set_tooltip_text(_('Detach Preview to Separate Window'))
        self.detach_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Detach Preview to Separate Window')])
        self.detach_button.add_css_class('flat')
        self.toolbar.append(self.detach_button)

        # 这里刻意**没有**「关闭 Diff」按钮：档位本身常驻，切走档位就是
        # 离开视图（结果与基线都保留，切回来立刻可用）。多一个 × 会让
        # 同一个动作有两个入口，而两者的效果其实没有区别；真正"丢弃这段
        # 历史"是 Clear baseline，语义明确且不可混淆，放在命令面板里。
        # 刷新中提示：compare 在途时原地保留旧 diff 页，用这行小字说明
        # "正在算新的"，避免用户以为画面卡住了。
        self.diff_refreshing_label = Gtk.Label(label=_('Updating…'))
        self.diff_refreshing_label.add_css_class('dimmed')
        self.diff_refreshing_label.set_visible(False)
        self.toolbar.append(self.diff_refreshing_label)

        # 来源说明：改动来源无法逐处判定时（Git 的工作区 vs HEAD）如实写出来。
        # 临时视图提示也复用这一行。文本可能很长（工具链/临时视图说明），
        # 窄侧栏放不下整句：必须省略，否则整条工具栏的 minimum width 会被
        # 一句话撑到上千像素。
        self.diff_source_label = Gtk.Label()
        self.diff_source_label.add_css_class('dimmed')
        self.diff_source_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.diff_source_label.set_max_width_chars(48)
        self.diff_source_label.set_xalign(0)
        self.diff_source_label.set_hexpand(True)
        self.diff_source_label.set_visible(False)

        # Diff 的改动计数：只说"有多少处"，不分来源。
        # 早期版本这里有 All/Agent/You 三个过滤片，但"谁改的"在跟随 Git
        # 基线之后意义有限（提交后的改动本来就混在一起），反而让用户先想
        # "我该按哪个筛"。计数在 diff 档且确有改动时才出现。
        self.diff_count_label = Gtk.Label()
        self.diff_count_label.add_css_class('dimmed')
        self.diff_count_label.set_visible(False)
        self.toolbar.append(self.diff_count_label)

        # 全量 / 已接受态 切换：临时预览只标记仍待审的改动。两档用短文字，
        # 完整说明放 tooltip——窄侧栏的 diff 工具栏还要放页码、计数和
        # 导航器，长句子会把它们挤出去。只在 diff 档且结果可用时显示。
        self.diff_view_switch = Adw.ToggleGroup()
        self.diff_view_switch.set_valign(Gtk.Align.CENTER)
        self.diff_view_switch.add(Adw.Toggle(
            name='full', label=_('Full'),
            tooltip=_('Show All Changes Since the Baseline')))
        self.diff_view_switch.add(Adw.Toggle(
            name='accepted', label=_('Accepted'),
            tooltip=_('Temporary preview: accepted changes are not marked')))
        self.diff_view_switch.set_active_name('full')
        self.diff_view_switch.set_visible(False)

        # diff 改动导航器（diff 档专用）：上一处 / 计数 / 下一处。多处不连续
        # 的改动靠它逐处走，不用在长文档里肉眼扫高亮。与 diff 档同生灭；
        # 显示时 presenter 会收起 magnifier / area-select / detach 三个
        # 按钮腾出位置（见 PreviewPanelPresenter.update_buttons）。
        # 计数标签用 "2/9" 而非整句（数字自明，免去 i18n 复数）。
        self.diff_nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.diff_nav.add_css_class('linked')
        self.diff_nav.add_css_class('preview-diff-nav')
        self.diff_nav_prev_button = Gtk.Button(icon_name='go-previous-symbolic')
        self.diff_nav_prev_button.set_tooltip_text(_('Previous Change'))
        self.diff_nav_prev_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Previous Change')])
        self.diff_nav.append(self.diff_nav_prev_button)
        self.diff_nav_label = Gtk.Label()
        self.diff_nav_label.add_css_class('dimmed')
        self.diff_nav_label.set_width_chars(6)
        self.diff_nav.append(self.diff_nav_label)
        self.diff_nav_next_button = Gtk.Button(icon_name='go-next-symbolic')
        self.diff_nav_next_button.set_tooltip_text(_('Next Change'))
        self.diff_nav_next_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Next Change')])
        self.diff_nav.append(self.diff_nav_next_button)
        # "接受当前这块"：审阅时最常用的动作，给一个不必点进弹窗的路径。
        # 图标用 object-select（Adwaita 里确有的一张）。
        self.diff_accept_button = Gtk.Button(icon_name='object-select-symbolic')
        self.diff_accept_button.set_tooltip_text(
            _('Accept This Change (Stop Marking It)'))
        self.diff_accept_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Accept this change')])
        self.diff_nav.append(self.diff_accept_button)
        self.diff_nav.set_visible(False)
        self._on_diff_accept_current = None
        self.diff_accept_button.connect(
            'clicked', lambda button: self._on_diff_accept_current
            and self._on_diff_accept_current())
        self._on_diff_nav_previous = None
        self._on_diff_nav_next = None
        self.diff_nav_prev_button.connect('clicked', self._on_diff_nav_prev_clicked)
        self.diff_nav_next_button.connect('clicked', self._on_diff_nav_next_clicked)
        self.toolbar.append(self.diff_nav)

        # 分段控件在窗口控制组之前 append；窗口控制组由 MainWindow 接到
        # 其后，仅在主窗口内嵌右栏展开时可见。
        #
        # 用 Overlay 包一层，是为了在 Diff 档上叠一个"有新改动"的小圆点：
        # Adw.Toggle 是纯 GObject、不是 widget，没法单独给它加叠层。圆点
        # 画在一张铺满整组的 DrawingArea 上，横向位置按档数与顺序在
        # draw_func 里算（GTK4 的 GtkWidget 没有可靠的 width 通知，不能靠
        # margin 跟随分配宽度）。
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
        self.toolbar.append(self.mode_switch_overlay)

        # Diff 内部视图（全量 / 已接受态）与来源说明单独一行：侧栏常见宽度
        # 只有 400–600px，塞进顶部工具栏会把两个档位名压成 "F…"/"A…"，
        # 临时视图提示也只剩 "…"。独立一行后文字完整可读，又能常驻显示
        # "这是临时视图"的语义（只占 diff 视图存在的时段）。
        # sm=6：分段控件与来源说明之间的行内间隙。
        self.diff_view_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        # 复用侧栏第二行工具样式：top=0、水平 edge=10、底部 sm=6。
        self.diff_view_bar.add_css_class('sidebar-subview-tools')
        self.diff_view_bar.append(self.diff_view_switch)
        self.diff_view_bar.append(self.diff_source_label)
        self.diff_view_bar.set_visible(False)

        # 工具栏包进 Gtk.WindowHandle：侧栏顶部不是窗口标题栏，否则整条
        # 工具栏不可拖动窗口（issue #15）。空白处可拖动 / 双击最大化，
        # 按钮等子控件仍照常接收点击。弹出独立窗口时工具栏本身会被摘走
        # 迁进该窗口的 HeaderBar，收回时由 pdf_preview_window 重新挂回
        # 这个 handle（见 _restore_toolbar），故 handle 需保留为属性。
        self.toolbar_handle = Gtk.WindowHandle()
        self.toolbar_handle.set_child(self.toolbar)
        self.append(self.toolbar_handle)
        self.append(self.diff_view_bar)

        # ---- PDF 内容区：带边距 + 圆角的 card ----
        # set_overflow(HIDDEN) 让 PDF drawingarea 被裁剪到 border-radius 圆角内。
        # GTK4 CSS 不支持 overflow 属性，必须用 widget API。
        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_overflow(Gtk.Overflow.HIDDEN)

        # 各模式的空状态页（§5.3：无内容时不留白板）。PDF / 片段两档各有
        # 一份，文案与各自「什么时候会有内容」对应；help 档由帮助面板的
        # StatusPage 承担，diff 档由每文档一份的 DiffEmptyView 承担。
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
        self.zoom_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.zoom_controls.add_css_class('preview-zoom-controls')
        self.zoom_controls.set_halign(Gtk.Align.END)   # 不 hexpand：宽度取自然值
        self.zoom_controls.set_valign(Gtk.Align.END)
        # 12px：stack_overlay 现在就是卡片内缘（外层卡片边距由 content_frame
        # 的 .preview-card 承担），故直接距内缘 12px、避开滚动条。
        # 底部面板出现时由 set_zoom_controls_bottom_inset() 继续上移。
        self.zoom_controls.set_margin_end(self.ZOOM_CONTROLS_MARGIN)
        self.zoom_controls.set_margin_bottom(self._zoom_bottom_margin)
        for widget in (self.zoom_out_button, self.fit_width_button,
                       self.zoom_level_button, self.zoom_in_button):
            self.zoom_controls.append(widget)
        # 初始隐藏；presenter 首次 update_buttons 按内容决定显隐。
        self.zoom_controls.set_visible(False)

        # 圆角裁剪在分数缩放下是亚像素抗锯齿的，边缘像素会混入最底层子件
        # 颜色。PDF 页是白色，直接贴边会在卡片边缘留下 1px 白缝。让 stack
        # 相对卡片内缘内缩 1px：边缘只与卡片底色混合；sheet/摘要条仍铺满。
        self.stack_inset = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.set_margin_top(1)
        self.stack.set_margin_bottom(1)
        self.stack.set_margin_start(1)
        self.stack.set_margin_end(1)
        self.stack_inset.append(self.stack)

        # stack 的 overflow:HIDDEN 只服务卡片圆角裁剪；胶囊放 overlay 层，
        # 才不会被裁成半个 pill。
        self.stack_overlay = Gtk.Overlay()
        self.stack_overlay.set_vexpand(True)
        self.stack_overlay.set_child(self.stack_inset)
        self.stack_overlay.add_overlay(self.zoom_controls)

        # Build Log 底部宿主放进预览内容区：BottomSheet 的覆盖范围就是
        # 圆角卡片内部（而不是整个右栏），面板使用库默认外观。外框卡片
        # 由 content_frame 承担，内层各页卡片不再重复边距/底色/圆角
        # （见 style_gtk.css 的 .preview-content-frame .preview-card）。
        self.build_log_host = Adw.BottomSheet()
        self.build_log_host.set_vexpand(True)
        self.build_log_host.set_content(self.stack_overlay)

        self.content_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.content_frame.add_css_class('preview-card')
        self.content_frame.add_css_class('preview-content-frame')
        self.content_frame.set_overflow(Gtk.Overflow.HIDDEN)
        self.content_frame.set_vexpand(True)
        # CSS 已把 .preview-content-frame 的底边距清零，这里用 API margin 作为
        # 唯一来源，才能和提示条进度逐帧同步（两者会叠加）。
        self.content_frame.set_margin_bottom(self.CARD_BOTTOM_MARGIN)
        self.content_frame.append(self.build_log_host)
        self.append(self.content_frame)

        # 链接目标提示栏：由 PreviewPanelPresenter 在文档切换时将当前
        # PreviewView 的 target_label_revealer 挂到此处（卡片之外），
        # 避免被卡片的 overflow:HIDDEN 裁剪。
        self.target_bar_placeholder = Gtk.Box()
        self.target_bar_placeholder.set_hexpand(True)
        self.append(self.target_bar_placeholder)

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

        help 与 diff 各有自己的状态视图（帮助面板 / DiffEmptyView），
        不在本 stack 里；这里按 mode 兜底到 PDF，避免切模式时留在错误页。'''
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
            round(self.CARD_BOTTOM_MARGIN * (1.0 - progress)))

    def set_zoom_controls_bottom_inset(self, inset):
        '''把右下角缩放胶囊上移，避开覆盖在预览区底部的构建日志面板。

        inset 是面板可见高度；0 表示恢复默认贴底位置。只在值变化时写
        margin，避免布局回调里反复触发重排。
        '''
        inset = max(0, int(inset))
        if inset == self._zoom_bottom_inset:
            return
        self._zoom_bottom_inset = inset
        margin = self.ZOOM_CONTROLS_MARGIN + inset
        if margin == self._zoom_bottom_margin:
            return
        self._zoom_bottom_margin = margin
        self.zoom_controls.set_margin_bottom(margin)

    def set_diff_toggle_visible(self, enabled):
        '''启用/禁用 Diff 档位（**不增删**档位本身）。

        档位在构造时建好、之后常驻（见 __init__ 的说明）。这里只表达
        "这份文档能不能产出排版级 diff"：非 LaTeX / 没有预览工具链时禁用
        （置灰），可编译时启用。用禁用而不是移除，既避免了 ToggleGroup
        动态增删的测量缺陷，也让"这份文档不支持 Diff"这件事在界面上可见
        （置灰本身就是解释），而不是档位忽隐忽现。
        '''
        self.diff_toggle.set_enabled(bool(enabled))

    def _draw_diff_badge(self, area, ctx, width, height):
        """在 Diff 档（倒数第二档）中心上方画实心小圆点。

        颜色交给 CSS（深浅主题自适应）；DrawingArea 铺满整组，横向位置按
        当前档数计算，顺序固定为 PDF / Snippet / Diff / Help。
        """
        count = self.mode_switch.get_n_toggles()
        if count <= 0 or width <= 0:
            return
        index = max(0, count - 2)
        radius = 4.0
        x = (index + 0.5) * width / count
        ctx.arc(x, 3 + radius, radius, 0, 2 * 3.141592653589793)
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
        self.diff_refreshing_label.set_visible(bool(refreshing))

    def set_diff_source_hint(self, text):
        '''Diff 视图第二行的一行来源说明（None/空串 = 隐藏）。

        只有"改动来源无法逐处判定"时才出现（例如 Git 的「工作区 vs HEAD」，
        改动的作者是历史而不是本次编辑器会话），如实说明比让用户对着
        满屏"未标注"猜要好。
        '''
        if text:
            self.diff_source_label.set_text(text)
            self.diff_source_label.set_tooltip_text(text)
            self.diff_source_label.set_visible(True)
        else:
            self.diff_source_label.set_text('')
            self.diff_source_label.set_tooltip_text(None)
            self.diff_source_label.set_visible(False)
        self._sync_diff_view_bar()

    def set_diff_view_switch_visible(self, visible):
        self.diff_view_switch.set_visible(bool(visible))
        self._sync_diff_view_bar()

    def _sync_diff_view_bar(self):
        visible = (self.diff_view_switch.get_visible()
                   or self.diff_source_label.get_visible())
        self.diff_view_bar.set_visible(visible)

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

    def set_diff_count(self, count):
        """显示"N 处改动"；0 或 None 时隐藏。

        只给总数：用户在 Diff 档里关心的是"还有多少要看"，不是"这处是谁改的"。
        """
        if not count:
            self.diff_count_label.set_text('')
            self.diff_count_label.set_visible(False)
            return
        self.diff_count_label.set_text(
            _ngettext('{} change', '{} changes', count).format(count))
        self.diff_count_label.set_visible(True)

    def set_diff_nav_visible(self, visible):
        '''导航器跟着 diff 档走：只有正看着 diff PDF 且确有改动时才给
        （否则一排 0/0 的死按钮只是占位）。'''
        self.diff_nav.set_visible(visible)

    def set_diff_nav_state(self, index, total):
        '''index 0-based、total 为改动处数：更新 "2/9" 与两端禁用。

        两端不循环：审阅是有终点的线性过程，最后一处再点"下一处"跳回
        第一处会让人分不清"看完了"还是"又开始了"。'''
        if total <= 0:
            self.diff_nav_label.set_text('')
            self.diff_nav_prev_button.set_sensitive(False)
            self.diff_nav_next_button.set_sensitive(False)
            return
        self.diff_nav_label.set_text('{}/{}'.format(index + 1, total))
        self.diff_nav_prev_button.set_sensitive(index > 0)
        self.diff_nav_next_button.set_sensitive(index < total - 1)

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
