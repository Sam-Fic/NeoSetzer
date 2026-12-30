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
gi.require_version('Graphene', '1.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, Graphene, GLib, Gio, Gdk

import os

from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import animation_prefs, build_info, gtk_containers

import setzer.workspace.headerbar.headerbar_viewgtk as headerbar_view
import setzer.workspace.shortcutsbar.shortcutsbar_viewgtk as shortcutsbar_view
import setzer.workspace.preview_panel.preview_panel_viewgtk as preview_panel_view
import setzer.workspace.sidebar.sidebar_viewgtk as sidebar_view
import setzer.workspace.welcome_screen.welcome_screen_viewgtk as welcome_screen_view
import setzer.workspace.build_log.build_log_placement as build_log_placement
from setzer.widgets.split_resize_handle import SplitResizeHandle
from setzer.widgets.panel_back_button import create_panel_back_button
from setzer.helpers.split_widths import (
    EDITOR_MIN_WIDTH,
    SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION,
    SIDEBAR_NARROW_MAX_WIDTH,
    PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION,
    WINDOW_MIN_WIDTH,
    left_sidebar_should_collapse,
    narrow_layout_threshold,
)


_PRESENTATION_TRANSITION_MS = 220


class HeaderbarHostOverlay(Gtk.Overlay):
    '''在 Overlay 完成分配后同步浮动标题栏与下方内容的顶部间距。

    GTK4 没有可靠的顶层窗口 size-allocate 通知，且标题栏因字体/副标题变化
    重新请求高度时，窗口本身未必再次分配。由实际承载 HeaderBar 的 Overlay
    在每次分配完成后同步，才能覆盖这些情况。回调只在 margin 真正变化时写
    属性，避免“分配 → 改 margin → 再分配”的循环。
    '''

    def __init__(self):
        Gtk.Overlay.__init__(self)
        self.on_after_allocate = None

    def do_size_allocate(self, width, height, baseline):
        Gtk.Overlay.do_size_allocate(self, width, height, baseline)
        if self.on_after_allocate is not None:
            self.on_after_allocate()


class MainWindow(Adw.ApplicationWindow):

    def __init__(self, app):
        Adw.ApplicationWindow.__init__(self, application=app)
        build_info.apply_devel_style(self)

        self.app = app
        # Ctrl+Tab MRU 循环在松开 Ctrl 时提交。只观察 release，不消费事件，
        # 因而不会影响输入法、编辑器或其他快捷键。
        self._document_switch_key_controller = Gtk.EventControllerKey()
        self._document_switch_key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._document_switch_key_controller.connect(
            'key-released', self._on_document_switch_key_released)
        self.add_controller(self._document_switch_key_controller)
        # 最小尺寸请求在 create_widgets() 中设置：MainWindow.__init__ 执行时
# UIZoomManager.init 尚未调用（系统分数缩放倍率仍为 1），放到主窗口创建
# 之后才能按有效倍率换算。

        self.popoverlay = Gtk.Overlay()
        # ToastOverlay 包裹整个窗口内容，供全局 toast 通知使用
        # （保存失败、工作区状态丢失等非阻塞提示）。
        # hexpand/vexpand 确保 toast overlay 填满窗口，避免其 natural size
        # 因内部 toast 间距/阴影而略大于窗口宽度，触发 Adwaita 告警。
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_hexpand(True)
        self.toast_overlay.set_vexpand(True)
        self.toast_overlay.set_child(self.popoverlay)
        self.set_content(self.toast_overlay)

        # 全屏状态追踪
        self._is_fullscreen = False
        self._headerbar_visible_in_fullscreen = False
        self._sidebar_was_visible = False
        # popover 是否打开：防止鼠标进入 popover（独立 surface）时主窗口
        # leave 导致顶栏收起。该标志由 popover 的 map / closed 信号维护。
        self._popover_open = False
        # 顶栏隐藏延时计时器：隐藏不再「立即」执行，而是经计时器再判定，
        # 以消解「主窗口 leave」与「popover 打开」之间的竞态。
        self._headerbar_hide_timeout_id = None
        # 鼠标是否在主窗口内、最近一次纵向位置：供隐藏判定使用。
        self._pointer_inside = True
        self._last_pointer_y = 0
        # loading spinner 的 hide 是否已调度到 idle（去重 + show 取消）。
        # 详见 hide_loading_spinner / _do_hide_loading_spinner。
        self._spinner_hide_pending = False
        # 三栏自适应宽度：合并到一次 idle 的句柄与设置监听句柄（见
        # _refresh_adaptive_widths / _watch_display_metrics）。
        self._adaptive_width_idle = None
        self._adaptive_width_settings_handlers = list()
        # 最近一次实测的最小宽度。do_size_allocate 每帧用它判断左侧栏是否
        # 需要让位为覆盖抽屉（见 _update_left_collapse），避免每帧重新测量。
        self._left_min_width = 0
        self._panel_min_width = 0
        self._left_collapse_idle = None

    def _on_document_switch_key_released(self, controller, keyval, keycode, state):
        if keyval in (Gdk.KEY_Control_L, Gdk.KEY_Control_R):
            workspace = ServiceLocator.get_workspace()
            if workspace is not None:
                workspace.confirm_document_switch()
        return False

    def create_widgets(self):
        # 设置最小宽度：使用 breakpoint（窄窗口折叠侧边栏）时 Adw 要求窗口有
        # width-request，否则会告警。同时作为整窗下限，保证窄到折叠后单栏
        # 编辑器仍能正常显示（见 WINDOW_MIN_WIDTH 的取值理由）。此时
        # UIZoomManager 已 init，尺寸按有效倍率换算。
        self.set_size_request(UIZoomManager.scale_px(WINDOW_MIN_WIDTH),
                              UIZoomManager.scale_px(550))
        self.shortcutsbar = shortcutsbar_view.ShortcutsBar()

        # Adw.TabView 替换原 Gtk.Stack：多文档承载 + native 标签条 +
        # 拖拽排序 + Ctrl+Tab 循环 + 关闭协议（close-page signal）+ 暗色主题。
        # 不再设 transition（Adw.TabView 内部 page 切换不需过渡，避免
        # 与 Ctrl+Tab 快速循环的视觉冲突）。
        self.document_stack = Adw.TabView()
        self.document_stack.set_vexpand(True)
        # 不设 expand-tabs：标签按内容收缩，多文档时滚动而非均分占满，
        # 与 gedit / GNOME Text Editor 默认行为一致。
        # 屏蔽 Adw 内置的 Ctrl+Tab / Ctrl+Shift+Tab 快捷键：shortcut_accels 已把
        # 两个方向的 MRU 切页注册为 application accel；两者同键并存时胜负取决于
        # 注册顺序，显式禁用 Adw 内置让自定义动作稳定生效。其它 Adw
        # 内置（Alt+数字、Page Up/Dn、Home/End）仍启用，给高级用户额外导航。
        ALL_SHORTCUTS = (
            Adw.TabViewShortcuts.CONTROL_TAB
            | Adw.TabViewShortcuts.CONTROL_SHIFT_TAB
            | Adw.TabViewShortcuts.CONTROL_PAGE_UP
            | Adw.TabViewShortcuts.CONTROL_PAGE_DOWN
            | Adw.TabViewShortcuts.CONTROL_HOME
            | Adw.TabViewShortcuts.CONTROL_END
            | Adw.TabViewShortcuts.CONTROL_SHIFT_PAGE_UP
            | Adw.TabViewShortcuts.CONTROL_SHIFT_PAGE_DOWN
            | Adw.TabViewShortcuts.CONTROL_SHIFT_HOME
            | Adw.TabViewShortcuts.CONTROL_SHIFT_END
            | Adw.TabViewShortcuts.ALT_DIGITS
            | Adw.TabViewShortcuts.ALT_ZERO
        )
        # 注：Adw.TabViewShortcuts.ALT_ZERO 在 1.2 引入；若未来升级移除
        # 该位会抛 AttributeError——届时用 ALL_SHORTCUTS & ~CTRL_TAB 数值法回退。
        self.document_stack.set_shortcuts(ALL_SHORTCUTS)

        # Adw.TabBar 是 Adw.TabView 的可视化标签条。
        # view=document_stack 把数据源绑到上面的 TabView。
        # autohide=True 实现 gedit 规则：1 个文档时整条隐藏，≥2 时显示。
        # add_css_class('inline')：adw 默认 .tabbar 走 @headerbar_bg_color，
        # 视觉上比 shortcutsbar 深一档（shortcutsbar 是普通 Gtk.Box，走
        # @view_bg_color）。.inline 移除默认 headerbar 背景，让 tabbar
        # 与 shortcutsbar 同色，组成一条连续的工具带。这是 libadwaita
        # 文档对"非 headerbar 上下文"的明确建议。
        # 垂直对齐：标签条顶部不设 margin，顶边由 document_stack_wrapper 的
        # margin_top（= 浮动标题栏高度）决定；libadwaita 默认的
        # `tabbar tabbox { padding-top: 6px }` 已在 style_gtk.css 里对
        # `.inline` 清零，使标签顶边与右侧预览卡片（.preview-card，顶边 =
        # 侧栏工具栏下沿）齐平。别在 Python 侧再加 padding/margin 破坏该对齐。
        # shortcuts 设为 ALL（去掉 Ctrl+Tab/Ctrl+Shift+Tab，保留其余）。
        self.document_tabs = Adw.TabBar()
        self.document_tabs.add_css_class('inline')
        # 主编辑器标签条专用钩子：只让它的 tabbox 承担到快捷栏的 6px 间距，
        # 不波及 AI 页 Agent 会话标签条（后者由卡片 margin-top 提供间距）。
        self.document_tabs.add_css_class('document-tabs')
        self.document_tabs.set_view(self.document_stack)
        self.document_tabs.set_autohide(True)
        # end_action_widget 与 start_action_widget 留空（保留为后续接
        # 「新建标签」按钮或 build 状态指示）。需要时：box.append(button);
        # self.document_tabs.set_end_action_widget(box)。

        self.document_stack_wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # 三明治布局：[tab_bar, shortcutsbar, tab_view]。
        # tab_bar 在最上：标签条是切换文档的高频入口，靠近标题栏最显眼。
        # shortcutsbar 保持在标签与编辑器之间，不被 tab_bar 遮挡。
        # shortcutsbar 外面套一层 Overlay：F8 次级菜单在快捷栏隐藏时需要
        # 一个仍留在原快捷栏位置的锚点，否则 popover 会跟随隐藏控件落到
        # 窗口左上角。锚点 1x1 且不参与尺寸测量，不会把隐藏后的工具带撑开。
        self.shortcutsbar_overlay = Gtk.Overlay()
        self.shortcutsbar_overlay.set_child(self.shortcutsbar)
        self.shortcutsbar_anchor = Gtk.Box()
        self.shortcutsbar_anchor.set_size_request(UIZoomManager.scale_px(1), UIZoomManager.scale_px(1))
        self.shortcutsbar_anchor.set_halign(Gtk.Align.END)
        self.shortcutsbar_anchor.set_valign(Gtk.Align.START)
        self.shortcutsbar_anchor.set_margin_end(UIZoomManager.scale_px(6))
        self.shortcutsbar_anchor.set_can_target(False)
        self.shortcutsbar_overlay.add_overlay(self.shortcutsbar_anchor)
        self.shortcutsbar_overlay.set_measure_overlay(self.shortcutsbar_anchor, False)
        self.document_stack_wrapper.append(self.document_tabs)
        self.document_stack_wrapper.append(self.shortcutsbar_overlay)
        self.document_stack_wrapper.append(self.document_stack)

        # Pass-12: headerbar 只覆盖编辑器区域（document_stack_wrapper），
        # 不再覆盖 preview_paned_overlay（那会把预览/帮助侧栏也压在标题栏下）。
        # 把 document_stack_wrapper 包进 document_stack_overlay，headerbar 作为
        # 其 overlay。这样预览/帮助侧栏出现时，document_stack_overlay（连同
        # headerbar）随编辑器列一起被推到左侧——与左侧 sidebar_split 的行为一致：
        # 侧栏占自己的空间，标题栏按钮被推开而非被覆盖。
        # 当侧栏关闭时，document_stack_overlay 占满 preview_split 的内容列，
        # 标题栏按钮回到右侧靠边位置。
        self.document_stack_overlay = HeaderbarHostOverlay()
        self.document_stack_overlay.set_child(self.document_stack_wrapper)

        # Build Log 面板的编辑器宿主不再是列级控件：每个 DocumentView 在
        # 自己的 .editor-card 内部提供一个 AdwBottomSheet，placement 随活动
        # 文档切换搬运同一个面板（右栏可见时改用预览列宿主）。
        self.preview_panel = preview_panel_view.PreviewPanelView()

        self.sidebar = sidebar_view.Sidebar()

        self.preview_paned_overlay = Gtk.Overlay()

        # preview_split: 横向 Adw.OverlaySplitView（PDF 预览在右 = sidebar）。
        # 与 sidebar_split 同款控件，set_show_sidebar() 自带滑入/滑出动画，
        # 因此 toggle preview 能得到与 toggle document structure 一致的
        # 滑入动画。Adw 本身没有可拖拽分隔条；preview_resize_handle 在侧栏
        # 左缘提供透明应用级热区，拖动仍只修改 sidebar-width-fraction。
        # 宽度也可由偏好设置外观页滑杆调整，notify 回调负责持久化。
        # 窄窗口下由下方 breakpoint 折叠为浮层抽屉，热区随之禁用。
        #
        # 右栏只承载预览：帮助是独立参考资料窗口（help_window.py），不再
        # 与预览共用同一个 stack——把资料塞进「当前文档的投影」这一列，
        # 既会让查手册顶掉正在看的 PDF，也会让帮助显隐跟着文档状态走。
        self.preview_split = Adw.OverlaySplitView()
        # 显隐完全由 presenter 管理。默认行为是 collapsed 变化时自动
        # show/hide 侧栏；展开时自动 show 会让「宽窗本来关着的侧栏」在
        # 覆盖→平铺瞬间先出现再被恢复流程收起（缩放窗口闪一帧）。pin 之后
        # 只有显式 set_show_sidebar 才改变显隐；点外部/Esc/手势仍走
        # show-sidebar，不受影响。
        self.preview_split.set_pin_sidebar(True)
        self.preview_split.set_content(self.document_stack_overlay)
        # 热区作为 sidebar overlay 浮在预览内容左缘，不参与宽度测量，
        # 因而不会改变预览面板原本的自然宽度与布局。
        # Build Log 底部宿主已移进 PreviewPanelView 的预览内容区（只在
        # PDF 卡片范围内覆盖，见 preview_panel_viewgtk.content_frame）；
        # 这里只把它暴露给 placement，并让副栏直接承载预览面板。
        self.build_log_preview_host = self.preview_panel.build_log_host
        self.preview_sidebar_overlay = Gtk.Overlay()
        self.preview_sidebar_overlay.set_child(self.preview_panel)
        self.preview_split.set_sidebar(self.preview_sidebar_overlay)
        self.preview_split.set_sidebar_position(Gtk.PackType.END)  # 预览在右侧
        # min/max 保持宽松；实际拖动范围由 SplitResizeHandle 与偏好滑杆共同
        # 限制，Adw 仍按子内容最小宽度做最终分配钳制。单位用 PX：下面的
        # min-sidebar-width 来自工具栏实测像素，不能按 SP 再乘一次文本缩放。
        self.preview_split.set_sidebar_width_unit(Adw.LengthUnit.PX)
        self.preview_split.set_min_sidebar_width(1)
        self.preview_split.set_max_sidebar_width(4000)
        self.preview_split.set_sidebar_width_fraction(0.5)
        self.preview_window_controls = self._create_panel_window_controls()
        self.preview_panel.toolbar.append(self.preview_window_controls)
        # 右栏回退按钮：预览抽屉保留全宽（表格/PDF 需要空间），抽屉盖住
        # 标题栏时用面板工具栏行首的返回按钮退出。预览放在 page spinner
        # 之前；宽窗（inline 侧栏）由 _sync_preview_back_buttons 隐藏。
        self.preview_back_button = create_panel_back_button()
        self.preview_panel.toolbar.prepend(self.preview_back_button)
        self.preview_split.connect(
            'notify::show-sidebar', self._on_panel_window_controls_changed)
        self.preview_panel.connect(
            'notify::root', self._on_panel_window_controls_changed)
        self.preview_resize_handle = SplitResizeHandle(
            self.preview_split, Gtk.PackType.END,
            PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION)
        self.preview_sidebar_overlay.add_overlay(self.preview_resize_handle)
        self.preview_sidebar_overlay.set_measure_overlay(self.preview_resize_handle, False)
        self.preview_paned_overlay.set_child(self.preview_split)

        # sidebar_split: Adw.OverlaySplitView —— 原生可折叠侧边栏。
        # 宽窗口：侧边栏内联（与内容并排，等价原 Gtk.Paned 行为）；
        # 窄窗口（三栏平铺阈值以下，动态计算）：侧边栏折叠为浮层抽屉。
        # sidebar 为 Sidebar(Gtk.Stack)，含 symbols / document_structure 两页，共享同一抽屉。
        # Adw 本身没有可拖拽分隔条；sidebar_resize_handle 放在内容 overlay
        # 左缘，拖动时修改 sidebar-width-fraction，偏好页滑杆仍可精确调整。
        self.sidebar_split = Adw.OverlaySplitView()
        # 同 preview_split：显隐由 presenter 控制，避免 Adw 在展开时自动
        # show-sidebar，导致宽窗里关着的左栏在缩放时闪一下。
        self.sidebar_split.set_pin_sidebar(True)
        self.sidebar_split.set_sidebar(self.sidebar)
        self.sidebar_split.set_content(self.preview_paned_overlay)
        self.sidebar_split.set_min_sidebar_width(1)
        self.sidebar_split.set_max_sidebar_width(4000)
        # 初始值仅为占位：真正的宽度由 setup_paneds() 按持久化的
        # window_state/sidebar_width_fraction（默认 0.20）覆盖设定。
        self.sidebar_split.set_sidebar_width_fraction(0.20)
        self.sidebar_resize_handle = SplitResizeHandle(
            self.sidebar_split, Gtk.PackType.START,
            SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION)
        self.preview_paned_overlay.add_overlay(self.sidebar_resize_handle)
        self.preview_paned_overlay.set_measure_overlay(self.sidebar_resize_handle, False)

        # 预览抽屉的返回按钮显隐：collapsed 由 breakpoint 驱动；面板还可能
        # 被临时迁出右栏（演示层 / 独立预览窗口），两者都要重算。
        self.preview_split.connect(
            'notify::collapsed', self._sync_preview_back_buttons)
        self.preview_panel.connect(
            'notify::root', self._sync_preview_back_buttons)
        self._sync_preview_back_buttons()

        self.welcome_screen = welcome_screen_view.WelcomeScreenView()

        # welcome_overlay：把欢迎页包进 Gtk.Overlay，以便 headerbar 在欢迎页
        # 模式下作为浮层叠在欢迎页顶部（无文档时 mode_stack 显示 welcome_screen）。
        # 注意：欢迎模式下 open 按钮已移到欢迎页正文（activate_welcome_screen_mode
        # 会隐藏 headerbar 的 open 按钮；新建文档入口本来就在汉堡菜单里，无需隐藏），
        # headerbar 仅保留居中标题与菜单按钮；
        # 迁到 welcome_overlay 是为了让这个菜单/标题在欢迎页依然可见可用。headerbar 是
        # 单一控件，通过 reparent_headerbar() 在 welcome_overlay 与 document_stack_overlay
        # 之间迁移，详见该方法注释。
        self.welcome_overlay = HeaderbarHostOverlay()
        self.welcome_overlay.set_child(self.welcome_screen)

        self.mode_stack = Gtk.Stack()
        self.mode_stack.add_named(self.welcome_overlay, 'welcome_screen')
        self.mode_stack.add_named(self.sidebar_split, 'documents')
        # welcome↔documents 模式切换时加 CROSSFADE 过渡（200ms 与 libadwaita
        # 默认动画时长一致）。这是一次性切换，原用 NONE（无过渡）显得硬切，
        # 与 document_stack / headerbar center_widget 的过渡风格统一。200ms
        # 与 headerbar 的 welcome↔document 切换等长，避免两者动画节奏不一致。
        animation_prefs.set_transition(
            self.mode_stack, Gtk.StackTransitionType.CROSSFADE, 200)

        self.headerbar = headerbar_view.HeaderBar()
        self._on_panel_window_controls_changed()

        # 浮层 headerbar 会覆盖下方内容区顶部，给内容区整体留出 headerbar
        # 高度的上边距，避免编辑器内容被标题栏遮住。
        # 初始使用 46px 作为兜底（= 标题栏 min-height / 对称 6px 内边距下的
        # 实际高度，见 style_gtk.css 的 .setzer-headerbar 覆写），随后由
        # 窗口 / HeaderBar 所在 Overlay 的分配回调按实际高度动态调整。
        # 兜底值与实际高度一致，首帧 headerbar 尚未分配时编辑器卡片/标签条
        # 不会比侧栏卡片高/低一像素闪一下。welcome_screen 同样留上边距，
        # 否则欢迎页顶部的图标/标题会被浮层 headerbar 遮住。
        # Pass-12: preview_panel 不再设 margin_top——它不再
        # 被标题栏覆盖（侧栏有自己的 .sidebar-toolbar 工具栏）。
        self.document_stack_wrapper.set_margin_top(
            UIZoomManager.scale_px(headerbar_view.HEADERBAR_FALLBACK_HEIGHT))
        self.welcome_screen.set_margin_top(
            UIZoomManager.scale_px(headerbar_view.HEADERBAR_FALLBACK_HEIGHT))
        self.document_stack_overlay.on_after_allocate = self._sync_headerbar_content_insets
        self.welcome_overlay.on_after_allocate = self._sync_headerbar_content_insets

        # Pass-12: headerbar 作为 document_stack_overlay 的 overlay（只覆盖编辑器列）。
        # 不再放在 preview_paned_overlay 上——那样会连预览/帮助侧栏一起覆盖，
        # 与左侧栏行为不一致。现在侧栏出现时 headerbar 随编辑器列被推开，
        # 侧栏关闭时 headerbar 回到右侧靠边位置，与 sidebar_split 一致。
        # 欢迎页模式下 headerbar 由 reparent_headerbar 迁移到 welcome_overlay，
        # 保证无文档时汉堡菜单（含新建文档入口）依然可见可用。
        self.headerbar.widget.set_valign(Gtk.Align.START)
        self.document_stack_overlay.add_overlay(self.headerbar.widget)
        # 标题栏按钮组参与中间列的尺寸测量，保证编辑器列下限放得下它们。
        # Gtk.Overlay 默认不测量 overlay 子件；只取标题栏的 minimum width，
        # 长文件名/目录不会进入下限（省略仍由 Adw.WindowTitle 负责）。
        self.document_stack_overlay.set_measure_overlay(self.headerbar.widget, True)

        # Build Log 面板宿主选择与 reparent。created after all split views /
        # stacks exist; the panel itself is attached later by BuildLog.__init__.
        self.build_log_placement = build_log_placement.BuildLogPlacement(self)

        # 全屏模式下 headerbar 是浮层，默认隐藏；鼠标移到顶部边缘时弹出。
        # 对带下拉气泡（popover）的按钮（汉堡菜单），点击后
        # 气泡作为独立 surface 弹出，鼠标从主窗口移入气泡会触发主窗口的 leave；
        # 若此时直接隐藏顶栏，用户操作菜单时顶栏会闪退。处理要点：
        #   1. 监听每个 popover 的 map / closed，可靠维护 _popover_open；
        #      popover 可能首次激活时才创建，故按钮回调里也补连（用 _hb_tracked
        #      标记防重复连接）。
        #   2. 顶栏隐藏不再「立即」执行，而是经延时计时器再判定：计时器触发时
        #      才核对 _popover_open 与鼠标位置，从而消解「leave 先于 activate /
        #      map 设置标志」的竞态——即便 leave 先到，气泡一旦 map，_popover_open
        #      即被置 True，延时回调会跳过隐藏。
        self.headerbar.sidebar_toggle.connect('clicked', self._on_headerbar_clicked)
        self.headerbar.open_document_button.connect('clicked', self._on_headerbar_clicked)
        self.headerbar.center_button.connect('clicked', self._on_headerbar_clicked)
        self.headerbar.preview_toggle.connect('clicked', self._on_headerbar_clicked)
        # Gtk.MenuButton（汉堡菜单）没有 clicked 信号，用 activate 替代。
        self.headerbar.menu_button.connect('activate', self._on_menu_button_activate)

        # 预创建阶段 popover 已存在则直接连接；不存在则等首次激活时再连。
        self._track_popover(self.headerbar.menu_button.get_popover())

        # 记录 headerbar 当前所在 overlay，供 reparent_headerbar 判断迁移方向。
        # 不用 get_parent()：Gtk.Overlay 的 overlay 子部件实际父级是内部 Bin，
        # 而非 Gtk.Overlay 本身，get_parent() 比较会失真。
        self._headerbar_in_welcome = False

        self.content_overlay = Gtk.Overlay()
        self.content_overlay.set_child(self.mode_stack)

        # 全窗口 PDF 预览层：演示模式下把 preview_panel 临时 reparent 到这里，
        # 覆盖 mode_stack（编辑器列、左右侧栏、浮动 headerbar 全部不可见）。
        # 不用 preview_split 的 fraction=1 实现：AdwOverlaySplitView 会减去
        # content 的最小宽度，隐藏 content 后仍留白；整层覆盖是确定性方案。
        # 预览面板自身背景透明，必须由本层填 window_bg_color，否则编辑器会
        # 从预览卡片的 margin 缝隙透出（见 style_gtk.css）。
        self.preview_presentation_surface = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.preview_presentation_surface.add_css_class('preview-presentation-surface')
        self.preview_presentation_surface.set_halign(Gtk.Align.FILL)
        self.preview_presentation_surface.set_valign(Gtk.Align.FILL)
        self.preview_presentation_surface.set_hexpand(True)
        self.preview_presentation_surface.set_vexpand(True)
        self.preview_presentation_surface.set_visible(False)
        self.content_overlay.add_overlay(self.preview_presentation_surface)
        # 不参与窗口最小宽度测量：preview_panel 工具栏自带 set_size_request 下限。
        self.content_overlay.set_measure_overlay(self.preview_presentation_surface, False)
        # 退出演示时的交叉淡变幕布：先给全屏演示层拍一张静态快照，在幕布
        # 遮住的情况下把面板搬回侧栏、恢复编辑器，再把幕布淡出，避免退出
        # 途中露出空白底色。普通进入不经过幕布（surface 直接 0→1 淡入）。
        self.presentation_transition_cover = Gtk.Picture()
        self.presentation_transition_cover.set_content_fit(Gtk.ContentFit.FILL)
        self.presentation_transition_cover.set_can_shrink(False)
        self.presentation_transition_cover.set_halign(Gtk.Align.FILL)
        self.presentation_transition_cover.set_valign(Gtk.Align.FILL)
        self.presentation_transition_cover.set_hexpand(True)
        self.presentation_transition_cover.set_vexpand(True)
        self.presentation_transition_cover.set_focusable(False)
        self.presentation_transition_cover.set_can_target(False)
        self.presentation_transition_cover.set_visible(False)
        self.content_overlay.add_overlay(self.presentation_transition_cover)
        self.content_overlay.set_measure_overlay(
            self.presentation_transition_cover, False)
        self._presentation_cover_token = 0
        self._presentation_cover_fading = False
        self._presentation_cover_done = None

        # 加载指示器：全屏白色背景 + 居中 spinner，覆盖整个应用。
        # 在打开文档/新建文档时显示，让用户知道应用正在加载。
        # 使用 Gtk.Stack 层叠在 content_overlay 之上，切换到 loading 页时
        # 完全遮盖下方内容，包括 headerbar 和所有侧栏。
        self._loading_overlay = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._loading_overlay.set_halign(Gtk.Align.FILL)
        self._loading_overlay.set_valign(Gtk.Align.FILL)
        self._loading_overlay.set_hexpand(True)
        self._loading_overlay.set_vexpand(True)
        self._loading_overlay.add_css_class('loading-overlay')
        self._loading_overlay.set_can_target(False)

        # Adw.Spinner 无 start()/stop()：永远在转，动画挂在 frame clock 上，
        # loading 页不显示（未映射）时自然静止，无需手动停转。
        self._loading_spinner = Adw.Spinner()
        self._loading_spinner.set_size_request(UIZoomManager.scale_px(48), UIZoomManager.scale_px(48))
        self._loading_spinner.set_halign(Gtk.Align.CENTER)
        self._loading_spinner.set_valign(Gtk.Align.CENTER)
        # vexpand 让 spinner 撑满垂直空间，配合 valign=CENTER 实现垂直居中。
        # 否则 VERTICAL Box 仅分配 48px 自然高度，无居中效果。
        self._loading_spinner.set_vexpand(True)

        self._loading_overlay.append(self._loading_spinner)

        self._content_stack = Gtk.Stack()
        animation_prefs.set_transition(
            self._content_stack, Gtk.StackTransitionType.CROSSFADE, 200)
        self._content_stack.add_named(self.content_overlay, 'content')
        self._content_stack.add_named(self._loading_overlay, 'loading')
        self.popoverlay.set_child(self._content_stack)

        # 文件拖放视觉反馈浮层：圆角描边 + 居中计数标签。
        # can_target=False 让拖放事件穿透到挂在同一 overlay 上的 DropTarget（不被此浮层拦截），
        # 否则它会抢走 drag/drop 事件导致 on_drop 收不到。enter 时显示、
        # leave 时隐藏，motion 时根据可接受文件数更新标签文字。
        # 文件类型不可接受时叠加 .drop-reject（描边转错误色），配合 GTK「禁止」光标。
        # 该浮层随 headerbar 在 welcome_overlay 与 document_stack_overlay 间迁移：
        # welcome 模式下覆盖整窗；documents 模式下只覆盖编辑器列，并通过 .editor-mode 类
        # 复用 .editor-card 的 8px 圆角与 6px 内边距，正好盖在编辑器卡片上。
        self.drop_highlight = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.drop_highlight.set_can_target(False)
        self.drop_highlight.add_css_class('drop-highlight')
        self.drop_highlight.set_visible(False)
        # 让浮层铺满所在 overlay，描述边框覆盖整片区域；
        # 标签则向四个方向撑开并居中，使提示语落在正中。
        self.drop_highlight.set_halign(Gtk.Align.FILL)
        self.drop_highlight.set_valign(Gtk.Align.FILL)
        self.drop_label = Gtk.Label()
        self.drop_label.add_css_class('drop-label')
        self.drop_label.add_css_class('title-4')
        self.drop_label.set_hexpand(True)
        self.drop_label.set_vexpand(True)
        self.drop_label.set_valign(Gtk.Align.CENTER)
        self.drop_label.set_halign(Gtk.Align.CENTER)
        self.drop_label.set_text(_('Drop to Open File'))
        self.drop_highlight.append(self.drop_label)
        # 初始挂到 document_stack_overlay，与 headerbar 初始位置一致（_headerbar_in_welcome=False）；
        # 欢迎模式下 reparent_headerbar(True) 会把 headerbar 与浮层一并迁到 welcome_overlay。
        self.document_stack_overlay.add_overlay(self.drop_highlight)
        self._drop_highlight_in_welcome = False

        # 窄窗口自动把侧边栏与预览侧栏折叠为浮层抽屉（Adw.OverlaySplitView
        # 的 collapsed 属性）。阈值不是固定像素，而是三栏平铺所需的最小总宽
        # （左栏最小 + 编辑器列最小 + 右栏最小）；_refresh_adaptive_widths
        # 实测后再 set_condition 更新，字体/DPI/缩放变大就提前折叠，不在
        # "其实已塞不下三栏"的宽度上继续挤压三列。
        # 两者同款控件、同一 breakpoint，但退出方式不同：
        #   - 左栏抽屉限宽 320sp，抽屉外始终留出可点击的"外部"（点击收起）；
        #   - 右栏预览/帮助保留全宽（表格/PDF 需要空间），靠工具栏行首的
        #     返回按钮退出（抽屉可能盖满整窗，没有可点的外部）。
        # preview_split 之前显式保持 collapsed=False，导致窄窗时预览（min 300px）inline
        # 挤死编辑器（360px 窗口下编辑器仅剩 ~60px）。折叠为 drawer 后编辑器不再被挤，
        # 预览按需打开（preview_toggle / Shift+F9），与 sidebar 行为对称。
        # collapsed 属性 presenter 从不触碰（只调 set_show_sidebar），add_setter 无冲突。
        # 700 只是样式测量完成前的占位；首个 idle 会换成实测的三栏总宽。
        self.narrow_breakpoint = self._build_narrow_breakpoint(700)
        self._narrow_breakpoint_width = 700
        self.add_breakpoint(self.narrow_breakpoint)
        # 注意：shortcutsbar overflow 现在由 _NoNaturalWidthLayout.do_allocate
        # 连续测量后动态计算（每像素自适应），不再用 Adw.Breakpoint 阶梯。
        # 钩子必须挂在 layout manager 上：widget 设置了 layout manager 后，
        # GTK4 不再调用其 do_size_allocate vfunc（实测曾致缩放时按钮不收起）。

        self.css_provider_font_size = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(self.get_display(), self.css_provider_font_size, Gtk.STYLE_PROVIDER_PRIORITY_USER)

        # 加载项目自定义 CSS（仅 shortcutsbar 的 FlowBoxChild padding 归零等少量微调，
        # 见 data/resources/style_gtk.css）。与上面的 css_provider_font_size 同用
        # STYLE_PROVIDER_PRIORITY_USER 优先级（800），高于 libadwaita 默认样式
        # （APPLICATION 级 600），确保微调规则不被默认 flowbox 样式覆盖。
        css_file = os.path.join(ServiceLocator.get_resources_path(), 'style_gtk.css')
        if os.path.exists(css_file):
            self.css_provider_app = Gtk.CssProvider()
            self.css_provider_app.load_from_path(css_file)
            Gtk.StyleContext.add_provider_for_display(
                self.get_display(), self.css_provider_app,
                Gtk.STYLE_PROVIDER_PRIORITY_USER)

        # 样式就绪后按三栏顶部工具栏的实际最小宽度设置宽度下限。放到 idle
        # 执行，确保自定义 padding / 字体已参与测量；字体、DPI、缩放变化时
        # 由 _watch_display_metrics 重新调度。
        self._schedule_adaptive_widths()
        self._watch_display_metrics()

        # shortcutsbar overflow reflow 安全网已移除：_NoNaturalWidthLayout.do_allocate
        # 是可靠主路径（同步 reflow，零延迟），request_reflow() 覆盖内容变化场景。
        # 删除永久 250ms 轮询，避免全生命周期每秒唤醒 4 次及窗口销毁后仍调度。

        # 文件拖放：欢迎页（welcome_overlay）与编辑器列（document_stack_overlay）各挂一个
        # 同配置的 DropTarget，共用同一套 on_drag_* 处理函数。两 overlay 分别只在对应模式下
        # 可见/激活，所以拖放自然只在该模式生效。优先用 Gdk.FileList 接收整批文件
        # （多文件拖入时一次拿到全部路径用于计数），无 Gdk.FileList 的环境退回 Gio.File。
        # preload=True：拖拽过程中即可通过 get_value() 读取文件列表，实时显示「将打开 N 个文件」。
        # 扩展名过滤与文件打开分流保持一致：支持 TeX、BibTeX、类/样式及
        # KOMA Letter Option 文件。其它文件仍被消费（返回 True），以红色描边提示。
        # CAPTURE 阶段先于 overlay 内子控件接管；本 DropTarget 仅接受文件类型，
        # 纯文本拖放不受影响。
        self._drop_exts = ('.tex', '.bib', '.cls', '.sty', '.lco', '.loc', '.typ')

        def _make_drop_target():
            drop_target = Gtk.DropTarget()
            drop_target.set_actions(Gdk.DragAction.COPY)
            gtypes = [Gio.File]
            if hasattr(Gdk, 'FileList'):
                gtypes = [Gdk.FileList, Gio.File]
            drop_target.set_gtypes(gtypes)
            drop_target.set_preload(True)
            drop_target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            drop_target.connect('enter', self.on_drag_enter)
            drop_target.connect('leave', self.on_drag_leave)
            drop_target.connect('motion', self.on_drag_motion)
            drop_target.connect('accept', self.on_drag_accept)
            drop_target.connect('drop', self.on_drop)
            return drop_target
        self.welcome_overlay.add_controller(_make_drop_target())
        self.document_stack_overlay.add_controller(_make_drop_target())

        # 关闭 GTK/Adwaita/Yaru 自带的 drop(active) 默认高亮：该状态会向祖先控件传播，
        # 每个带状态的祖先都会画一圈直角矩形提示（与圆角浮层叠在一起）。拖放期间给拖放
        # 目标及其所有祖先临时加 .dnd-no-indicator 类（普通 CSS 类，USER 优先级高于主题，
        # 可覆盖 Yaru 的 box-shadow/border/outline 默认描边）；leave/drop 后移除。
        # 注意：此处不能用 :drop(active) 伪类去覆盖——在 CAPTURE 阶段 + 主题组合下不稳定。
        # 拖放目标链取 welcome_overlay 与 document_stack_overlay 祖先的并集：
        # 两 overlay 分别只在各自模式下成为实际拖放目标，但其祖先（含 content_overlay、
        # mode_stack、popoverlay 等）在任一模式下都可能需要清掉 Yaru 默认 drop 高亮，
        # 故并集统一挂/摘 .dnd-no-indicator。
        self._dnd_chain = []
        for _start in (self.welcome_overlay, self.document_stack_overlay):
            widget = _start
            while widget is not None:
                if widget not in self._dnd_chain:
                    self._dnd_chain.append(widget)
                widget = widget.get_parent()

        # 全屏鼠标追踪：检测鼠标是否在窗口顶部边缘，以显示/隐藏 headerbar
        self._motion_controller = Gtk.EventControllerMotion()
        self._motion_controller.connect('motion', self._on_motion)
        self._motion_controller.connect('leave', self._on_leave)
        self.add_controller(self._motion_controller)

        # 全窗口预览演示的 Esc：与 PdfPreviewWindow 同样的「先取消临时状态，
        # 再退出」顺序。冒泡相位，焦点在预览视图内时由预览控制器先消费。
        self._presentation_key_controller = Gtk.EventControllerKey()
        self._presentation_key_controller.connect(
            'key-pressed', self._on_presentation_key_pressed)
        self.add_controller(self._presentation_key_controller)

        # 全屏状态变化监听

        # 监听 shortcut 栏可见性变化，与全屏状态联动更新编辑器卡片边距
        self.shortcutsbar.connect('notify::visible', self._on_shortcutsbar_visibility_changed)

    # ---- 文件拖放（DnD）处理 ----

    def _set_dnd_indicator(self, active):
        # 拖放期间临时给目标及其所有祖先挂/摘 .dnd-no-indicator，
        # 用普通类覆盖 Yaru 的默认 drop 高亮（圆角浮层由我们自己的 drop_highlight 负责）。
        for w in self._dnd_chain:
            if active:
                w.add_css_class('dnd-no-indicator')
            else:
                w.remove_css_class('dnd-no-indicator')

    def _set_dnd_blank(self, active):
        # 拖放期间把背景淡出为空白以增强圆角浮层下文字的可读性：
        # welcome 模式淡出欢迎页正文；documents 模式只淡出编辑器卡片区域（document_stack，
        # 即 .editor-card 的容器），保留快捷键栏可见——即使有快捷键栏也不隐藏它。
        # leave/drop 后移除类即复原。
        if self._headerbar_in_welcome:
            target = self.welcome_screen
        else:
            target = self.document_stack
        if active:
            target.add_css_class('dnd-blank')
        else:
            target.remove_css_class('dnd-blank')

    def _extract_drop_files(self, value):
        '''从拖放值中归一化出文件路径列表（兼容 Gdk.FileList 与单 Gio.File）。'''
        if value is None:
            return []
        if hasattr(Gdk, 'FileList') and isinstance(value, Gdk.FileList):
            return value.get_files()
        if isinstance(value, Gio.File):
            return [value]
        return []

    def _is_acceptable_file(self, file):
        path = file.get_path()
        if path is None:
            return False
        return path.endswith(self._drop_exts)

    def _layout_drop_highlight(self):
        # 按当前模式布局拖放浮层框：
        # - welcome 模式：浮层在 welcome_overlay（整窗），四向 12px 内边距，顶部用标题栏高度
        #   （headerbar 浮在 welcome_overlay 顶部）使框线停在标题栏下沿、不覆盖它；全屏且标题栏
        #   隐藏时回落 12px。圆角沿用 .drop-highlight 的 12px。
        # - documents 模式：浮层在 document_stack_overlay（仅编辑器列），通过 .editor-mode 类
        #   复用 .editor-card 的 8px 圆角（与卡片同形），左右 6px 内边距也与 .editor-card 对齐；
        #   顶部跳过浮层标题栏与快捷键栏，正好落在编辑器卡片上沿，使圆角框覆盖在卡片之上。
        # 每次 motion 都重算，覆盖拖放期间标题栏显隐的动态变化。
        if self._headerbar_in_welcome:
            top = 12
            fullscreen_hidden = self._is_fullscreen and not self._headerbar_visible_in_fullscreen
            if not fullscreen_hidden:
                top = self.headerbar.widget.get_allocated_height()
            self.drop_highlight.set_margin_top(top)
            self.drop_highlight.set_margin_bottom(UIZoomManager.scale_px(12))
            self.drop_highlight.set_margin_start(UIZoomManager.scale_px(12))
            self.drop_highlight.set_margin_end(UIZoomManager.scale_px(12))
            self.drop_highlight.remove_css_class('editor-mode')
        else:
            # documents 模式：高亮浮层覆盖编辑器卡片（.editor-card）。
            # 卡片几何会随快捷键栏有无、全屏/标题栏显隐等动态变化，故直接取当前文档
            # 编辑器卡片在编辑器列 overlay 中的实际矩形来对齐（8px 圆角由 .editor-mode
            # 复用卡片形状；左右内边距随卡片自身的 6px margin 一同对齐）。底部额外留 6px
            # 呼吸空隙。compute_bounds 不可用时回退到按标题栏/快捷键栏高度估算。
            self.drop_highlight.add_css_class('editor-mode')
            overlay = self.document_stack_overlay
            geom = self._get_card_geom_in_overlay(overlay)
            if geom is not None:
                x, y, w, h = geom
                overlay_w = overlay.get_allocated_width()
                # 钳制为非负，避免拖放瞬间的布局抖动产生负尺寸分配告警。
                # 底部固定距编辑器列（窗口）底部 6px，不随卡片几何变化。
                self.drop_highlight.set_margin_top(max(0, int(y)))
                self.drop_highlight.set_margin_bottom(UIZoomManager.scale_px(6))
                self.drop_highlight.set_margin_start(max(0, int(x)))
                self.drop_highlight.set_margin_end(max(0, int(overlay_w - x - w)))
            else:
                in_fullscreen_hidden = self._is_fullscreen and not self._headerbar_visible_in_fullscreen
                headerbar_height = 0 if in_fullscreen_hidden else self.headerbar.widget.get_allocated_height()
                shortcuts_height = self.shortcutsbar.get_allocated_height() if self.shortcutsbar.get_visible() else 0
                self.drop_highlight.set_margin_top(headerbar_height + shortcuts_height)
                self.drop_highlight.set_margin_bottom(UIZoomManager.scale_px(6))
                self.drop_highlight.set_margin_start(UIZoomManager.scale_px(6))
                self.drop_highlight.set_margin_end(UIZoomManager.scale_px(6))

    def _get_card_geom_in_overlay(self, overlay):
        '''返回当前文档编辑器卡片（.editor-card）在 overlay 坐标系中的 (x, y, w, h)。
        兼容 Gdk.Rectangle 与 graphene.Rect（compute_bounds 的返回类型随 PyGObject/GTK
        版本而异），以及 (success, rect) 元组形式；取不到时返回 None。'''
        try:
            doc = ServiceLocator.get_workspace().get_active_document()
            card = doc.view.vbox if doc is not None else None
            if card is None:
                return None
            result = card.compute_bounds(overlay)
            # compute_bounds 可能返回 (success, rect) 元组（PyGObject 绑定形式）。
            if isinstance(result, tuple):
                if len(result) == 2 and isinstance(result[0], bool):
                    if not result[0]:
                        return None
                    rect = result[1]
                else:
                    rect = result[0]
            else:
                rect = result
            if rect is None:
                return None
            x = getattr(rect, 'x', None)
            if x is None:
                try:
                    x = rect.get_x()
                except Exception:
                    x = 0
            y = getattr(rect, 'y', None)
            if y is None:
                try:
                    y = rect.get_y()
                except Exception:
                    y = 0
            w = getattr(rect, 'width', None)
            if w is None:
                try:
                    w = rect.get_width()
                except Exception:
                    w = 0
            h = getattr(rect, 'height', None)
            if h is None:
                try:
                    h = rect.get_height()
                except Exception:
                    h = 0
            return (x, y, w, h)
        except Exception:
            return None

    def _update_drop_feedback(self, target):
        '''根据当前拖放值刷新浮层标签与描边（文件计数 / 可接受性提示）。
        target 为触发本次回调的 DropTarget（welcome 或 document_stack_overlay 上的那份），
        用它的 get_value() 读取本拖拽已 preload 的文件列表。描边状态必须在这里同步，
        因为 enter/motion 时 preload 已读到文件列表，而 accept 可能在列表就绪前就跑过
        一次（那时 get_value() 为空）——若只在 accept 里设描边，红框会卡住。'''
        self._layout_drop_highlight()
        if not hasattr(self, 'drop_highlight') or not self.drop_highlight.get_visible():
            return
        files = self._extract_drop_files(target.get_value())
        if not files:
            # preload 尚未拿到文件列表，保持中性提示，避免误闪「无法打开」
            self.drop_label.set_text(_('Drop to Open File'))
            self.drop_highlight.remove_css_class('drop-reject')
            return
        count = sum(1 for f in files if self._is_acceptable_file(f))
        if count > 1:
            self.drop_label.set_text(_('Will open {count} files').format(count=count))
        elif count == 1:
            self.drop_label.set_text(_('Drop to Open File'))
        else:
            self.drop_label.set_text(_('Cannot Open This File Type'))
        # 同步描边：有可接受文件→强调色；全不可接受→红色禁止样式
        if count > 0:
            self.drop_highlight.remove_css_class('drop-reject')
        else:
            self.drop_highlight.add_css_class('drop-reject')

    def _drag_has_files(self, target, drop=None):
        '''判断当前拖放是否为「文件拖入」（而非 Adw.TabView 的标签条内部
        拖拽排序 DnD 等其它来源）。

        document_stack_overlay 是 Adw.TabView 的祖先控件，且本 DropTarget
        处于 CAPTURE 阶段。若对「任何拖放」都返回 COPY / accept=True，会抢在
        Adw.TabView 内部排序处理器之前把「拖动标签页」也当成文件拖入消费掉，
        导致标签条拖拽排序失效（只激活标签、不排序）。因此必须只在拖入物
        确实含文件时认领，其余一律放行给更内层的原生处理器。

        优先用「拖拽源实际提供」的内容类型（Gdk.Drop.get_formats()）判断——
        注意：不能用 Gtk.DropTarget.get_formats()，那返回的是本 target 自己
        声明的、恒为 file 类型的 formats（因为 set_gtypes([FileList, File])），
        会令任何 DnD 都误判为「有文件」从而继续劫持标签条排序。必须用真实
        drop 的 formats：文件拖放含 Gio.File / Gdk.FileList，而标签条内部排序
        DnD 携带的是自定义类型，不含文件，可干净放行。

        drop 参数由 on_drag_accept 传入；enter/motion 阶段没有该参数，则从
        target.get_drop() 取当前关联的真实 drop。'''
        # 取真实拖拽源提供的 formats（drop 优先，否则从 target 取当前 drop）。
        if drop is None:
            try:
                drop = target.get_drop()
            except Exception:
                drop = None
        if drop is not None:
            formats = drop.get_formats()
            if formats is not None:
                if hasattr(Gdk, 'FileList') and formats.contain_gtype(Gdk.FileList):
                    return True
                if formats.contain_gtype(Gio.File):
                    return True
                # 真实 formats 已知且不含文件 → 直接判定为非文件拖放，
                # 避免再走 get_value 兜底（get_value 在 enter 阶段常为空）。
                return False
        # 兜底：preload 已解析出文件值也算。
        try:
            value = target.get_value()
        except Exception:
            value = None
        if value is None:
            return False
        if hasattr(Gdk, 'FileList') and isinstance(value, Gdk.FileList):
            return bool(value.get_files())
        if isinstance(value, Gio.File):
            return True
        return False

    def on_drag_enter(self, target, x, y):
        # 非文件拖放（如标签条内部排序 DnD）不认领，直接放行（返回 0 =
        # GDK_ACTION_NONE），让 Adw.TabView 原生排序接管。
        if not self._drag_has_files(target):
            return Gdk.DragAction.NONE
        self._set_dnd_indicator(True)
        self._set_dnd_blank(True)
        self.drop_highlight.set_visible(True)
        self._update_drop_feedback(target)
        # GTK4 中 enter/motion 信号返回的是 GdkDragAction；返回 False 会被当作
        # GDK_ACTION_NONE（不接受该拖放），导致目标被立即否决、drop 永不触发。
        # 必须返回一个有效动作（COPY）。是否真正可接受由 on_drag_accept 与视觉
        # 反馈决定；这里始终接收以消费拖放（阻止文本视图插入路径）。
        return Gdk.DragAction.COPY

    def on_drag_motion(self, target, x, y):
        if not self._drag_has_files(target):
            return Gdk.DragAction.NONE
        self._update_drop_feedback(target)
        return Gdk.DragAction.COPY

    def on_drag_leave(self, target):
        self._set_dnd_indicator(False)
        self._set_dnd_blank(False)
        self.drop_highlight.set_visible(False)
        self.drop_highlight.remove_css_class('drop-reject')
        return False

    def on_drag_accept(self, target, drop):
        '''必须返回 True 才能被 GTK 选为拖放目标。一旦返回 False，GTK 会直接
        否决该目标，导致 enter/motion/drop 永远不触发。文件类型已由 gtypes 限定，
        这里只对真正含文件内容的拖放接收；标签条内部排序 DnD 等内容不含文件，
        返回 False 放行给 Adw.TabView 原生排序处理器。'''
        if not self._drag_has_files(target, drop=drop):
            return False
        self._update_drop_feedback(target)
        return True

    def on_drop(self, target, value, x, y):
        workspace = ServiceLocator.get_workspace()
        self._set_dnd_indicator(False)
        self._set_dnd_blank(False)
        self.drop_highlight.set_visible(False)
        self.drop_highlight.remove_css_class('drop-reject')
        # drop 信号的 value 参数在某些构建中未被正确解包（为空），此时回退到
        # target.get_value()——拖拽过程中 _update_drop_feedback 正是靠它拿到文件列表。
        files = self._extract_drop_files(value)
        if not files:
            files = self._extract_drop_files(target.get_value())
        if not files:
            return False
        # 始终消费拖放（返回 True），避免文本视图接管并插入路径。
        # 仅打开白名单内的文件，其余静默忽略。
        # 收集可接受路径，显示 spinner 后延迟约一帧（16ms）批量打开，
        # 让 spinner 先画出第一帧。
        if workspace is not None:
            paths = []
            for file in files:
                path = file.get_path()
                if path and self._is_acceptable_file(file):
                    paths.append(path)
            if paths:
                self.show_loading_spinner()
                GLib.timeout_add(16, self._do_open_dropped_files, workspace, paths)
        return True

    def _do_open_dropped_files(self, workspace, paths):
        '''timeout 回调：spinner 渲染后批量打开拖放的文件。'''
        for path in paths:
            try:
                # 批量拖放常包含已打开的文件：静默（notify_if_already_open
                # 默认 False），否则会在 toast 队列里堆一串「is already open」。
                workspace.open_document_by_filename(path)
            except Exception:
                pass
        return False

    def _create_panel_window_controls(self):
        '''创建右侧面板末端的原生窗口按钮组。'''
        controls = Gtk.WindowControls()
        controls.set_side(Gtk.PackType.END)
        controls.set_valign(Gtk.Align.CENTER)
        controls.set_visible(False)
        if hasattr(controls, 'set_use_native_controls'):
            controls.set_use_native_controls(True)
        controls.connect('notify::empty', self._on_panel_window_controls_changed)
        return controls

    def _on_panel_window_controls_changed(self, *args):
        '''让右侧预览面板承接窗口按钮，并避免与主标题栏重复。

        Adw.HeaderBar 位于 OverlaySplitView 的 content 侧，右栏展开时会按
        分栏边缘规则删除 end 侧按钮。这里在右栏可见时改由面板工具栏最右端
        的 Gtk.WindowControls 提供同一组按钮；右栏收起、回到欢迎页或 PDF
        面板移入独立窗口后，恢复主标题栏（独立 PDF 窗口则使用自己的
        Adw.HeaderBar）。显隐不依赖 collapsed：窄屏抽屉打开时也应只有一份
        按钮，且位于当前可见面板的右上角。

        右栏只有预览这一页，不再有"两份按钮交替显示"的问题。
        '''
        if (not hasattr(self, 'headerbar') or not hasattr(self, 'mode_stack')
                or not hasattr(self, 'preview_window_controls')):
            return

        in_documents = self.mode_stack.get_visible_child_name() == 'documents'
        sidebar_shown = self.preview_split.get_show_sidebar()
        # pop_out_preview() 会把 preview_panel 搬到 PdfPreviewWindow。
        # 直接比较 root，避免 gtk_widget_is_ancestor() 容易混淆的参数方向；
        # 面板尚未 rooted 时 get_root() 为 None，同样按未嵌入处理。
        preview_root = self.preview_panel.get_root()
        preview_embedded = preview_root is not None and preview_root == self
        workspace = (ServiceLocator.get_workspace()
                     if ServiceLocator.is_initialized() else None)
        presenting = (workspace is not None
                      and workspace.is_preview_presentation())
        if presenting:
            # 演示中 headerbar 被整层遮住，窗口按钮必须由预览面板工具栏承接，
            # 否则用户既看不到也点不到最小化/关闭。
            panel_active = True
        else:
            panel_active = in_documents and sidebar_shown and preview_embedded
        self.preview_window_controls.set_visible(
            panel_active and not self.preview_window_controls.get_empty())
        # set_show_end_title_buttons(False) 会移除 Adw 自动创建的控件；
        # 恢复 True 时由 Adw 按当前分栏状态决定是否重建，不触碰内部子件。
        self.headerbar.widget.set_show_end_title_buttons(not panel_active)
        # 右栏显隐会改变左侧栏是否需要让位（left_sidebar_should_collapse），
        # 也会改变工具栏实际包含的窗口按钮，顺带重测一次。
        self._schedule_left_collapse()
        self._schedule_adaptive_widths()

    def _sync_preview_back_buttons(self, *args):
        '''同步右侧预览抽屉工具栏行首返回按钮的显隐。

        preview_split 折叠（窄窗 breakpoint）时，右栏以覆盖内容区的浮层
        抽屉出现，标题栏里的侧栏开关被挡住；预览工具栏行首返回按钮是抽屉
        里唯一可见的退出入口。宽窗 inline 侧栏不需要，隐藏后也不参与工具栏
        最小宽度测量。

        只看 collapsed、不看 show-sidebar：抽屉收起动画期间按钮保持可见，
        避免它在滑动途中突然消失导致工具栏控件跳位；抽屉收起后整块侧栏
        未映射，按钮自然不可见也点不到。

        面板还可能被临时迁出（演示层 / 独立预览窗口），因此只有仍挂在
        右栏容器里时才显示返回按钮。
        '''
        collapsed = self.preview_split.get_collapsed()
        # 折叠为全宽抽屉时立刻解除 min-sidebar-width，避免首帧仍按内联
        # 最小宽把抽屉撑出窗口；展开时先恢复到已测值（随后 idle 再精测）。
        self.preview_split.set_min_sidebar_width(
            1 if collapsed else max(1, self._panel_min_width))
        preview_in_panel = (self.preview_panel.get_parent()
                            is self.preview_sidebar_overlay)
        self.preview_back_button.set_visible(collapsed and preview_in_panel)
        # 返回按钮显隐会改变工具栏最小宽度（侧栏宽度下限来自该测量），
        # 因此顺带重测一次三栏下限。set_size_request 只在值变化时写入，
        # 不会与布局通知形成循环。
        self._schedule_adaptive_widths()

    def do_size_allocate(self, width, height, baseline):
        Adw.ApplicationWindow.do_size_allocate(self, width, height, baseline)
        placement = getattr(self, 'build_log_placement', None)
        if placement is not None:
            placement.update_height_budget()

        self._sync_headerbar_content_insets()
        # 不在 allocate 内直接改 collapsed（会 queue_resize）；合并到 idle。
        self._schedule_left_collapse()

    def _sync_headerbar_content_insets(self):
        '''按标题栏实际高度设置编辑器/欢迎页顶部留白。

        可由窗口 allocate、HeaderBar 所在 Overlay allocate、全屏显隐和
        标题栏迁移调用。所有入口都收敛到这里；只有 margin 真的变化才写入，
        防止分配回调与布局属性互相触发。
        '''
        if not hasattr(self, 'headerbar') or not hasattr(self, 'document_stack_wrapper'):
            return

        # 全屏隐藏 headerbar 时内容占满全高；其余状态即使 HeaderBar 透明，
        # 也仍按它的高度留白，避免鼠标移到顶部时内容突然跳动。
        if self._is_fullscreen and not self._headerbar_visible_in_fullscreen:
            target_margin = 0
        else:
            headerbar_height = self.headerbar.widget.get_allocated_height()
            if headerbar_height <= 0:
                headerbar_height = UIZoomManager.scale_px(
                    headerbar_view.HEADERBAR_FALLBACK_HEIGHT)
            target_margin = headerbar_height

        if self.document_stack_wrapper.get_margin_top() != target_margin:
            self.document_stack_wrapper.set_margin_top(target_margin)
        if hasattr(self, 'welcome_screen') and self.welcome_screen.get_margin_top() != target_margin:
            self.welcome_screen.set_margin_top(target_margin)

    # ---- 三栏自适应最小宽度 ----

    def _watch_display_metrics(self):
        '''字体 / DPI / 缩放变化时重新测量三栏下限。

        这些设置对象（Gtk.Settings）比窗口活得久，窗口销毁时必须断开，
        否则回调会打到已释放的窗口上。
        '''
        settings = Gtk.Settings.get_default()
        if settings is not None:
            self._adaptive_width_settings_handlers = [
                settings.connect('notify::gtk-font-name',
                                 self._on_display_metrics_changed),
                settings.connect('notify::gtk-xft-dpi',
                                 self._on_display_metrics_changed),
            ]
        self.connect('notify::scale-factor', self._on_display_metrics_changed)
        self.connect('destroy', self._on_window_destroy)

    def _on_display_metrics_changed(self, *args):
        self._schedule_adaptive_widths()

    def _schedule_adaptive_widths(self):
        '''把多次触发合并成一次 idle 测量，避免重复写宽度请求。'''
        if self._adaptive_width_idle is not None:
            return
        self._adaptive_width_idle = GLib.idle_add(self._refresh_adaptive_widths)

    def _schedule_left_collapse(self):
        '''合并到 idle 再改侧栏 collapsed，避免在 allocate 内 queue_resize。'''
        if self._left_collapse_idle is not None:
            return
        self._left_collapse_idle = GLib.idle_add(self._do_update_left_collapse)

    def _do_update_left_collapse(self):
        self._left_collapse_idle = None
        self._update_left_collapse()
        return False

    def _build_narrow_breakpoint(self, max_width):
        '''创建窄窗折叠 breakpoint：只负责右侧预览/帮助的折叠。

        左侧栏的折叠状态由 _update_left_collapse 动态决定：它比右侧更早
        让位成覆盖抽屉（见 left_sidebar_should_collapse），不能和右侧共用
        同一个 setter。抽屉限宽也随折叠状态在 _update_left_collapse 里
        设置，而不是作为 breakpoint setter。
        '''
        breakpoint = Adw.Breakpoint.new(
            Adw.BreakpointCondition.new_length(
                Adw.BreakpointConditionLengthType.MAX_WIDTH,
                max_width, Adw.LengthUnit.PX))
        breakpoint.add_setter(self.preview_split, 'collapsed', True)
        return breakpoint

    def _update_narrow_breakpoint(self, max_width):
        '''把折叠阈值更新为实测的「三栏平铺最小总宽」。

        Adw.Breakpoint:condition 可写，AdwBreakpointBin 监听 notify::condition
        后会重新判定；不必 remove/add breakpoint，也就不会把 collapsed /
        max-sidebar-width 临时还原成未应用值造成闪烁。阈值不变时直接跳过。
        '''
        max_width = max(0, int(round(max_width)))
        # 折叠期间阈值绝不能降到当前窗口宽以下：一次测量抖动（例如折叠
        # 后窗口按钮换到标题栏、工具栏变窄）就会让 breakpoint 立刻判定
        # “可以展开”，把右栏闪一下又收回。留出与左侧相同的死区。
        if (self.preview_split.get_collapsed()
                and self.get_width() > 0):
            max_width = max(max_width, self.get_width() + 16)
        if max_width == self._narrow_breakpoint_width:
            return
        # 折叠状态会改变工具栏里可见的按钮（返回按钮/窗口按钮），实测值
        # 可能相差几像素；阈值只有变化超过死区才更新，否则在边界上拖动
        # 窗口时会让 breakpoint 反复应用/回退，表现为右栏闪一下。
        if (self._narrow_breakpoint_width > 0
                and abs(max_width - self._narrow_breakpoint_width) < 16):
            return
        self.narrow_breakpoint.set_condition(
            Adw.BreakpointCondition.new_length(
                Adw.BreakpointConditionLengthType.MAX_WIDTH,
                max_width, Adw.LengthUnit.PX))
        self._narrow_breakpoint_width = max_width

    def _refresh_adaptive_widths(self):
        '''按顶部工具栏的最小宽度更新左右栏下限、折叠阈值与左侧让位。

        左栏取各页工具栏最大值；右栏预览与帮助取同一个值，避免切页时
        下限跳变。右栏最小宽另按折叠状态无关的最坏情况计（见
        _measure_panel_threshold_width），既用于 breakpoint 阈值，也写进
        preview_split 的 min-sidebar-width（PX）——Adw 会按它把侧栏放宽，
        即使 fraction 分配更窄，也不会把右栏工具栏/PDF 压到裁切。

        左侧栏的折叠状态不交给 breakpoint：右侧内联时它要更积极让位，
        见 _update_left_collapse。
        '''
        self._adaptive_width_idle = None
        left_width = self.sidebar.measure_minimum_width()
        self._request_min_width(self.sidebar, left_width)
        preview_in_panel = (self.preview_panel.get_parent()
                            is self.preview_sidebar_overlay)
        preview_width = (self.preview_panel.core_minimum_width()
                         if preview_in_panel else 0)
        if preview_in_panel:
            # 折叠为全宽抽屉时窗口本身可能比工具栏自然宽度窄：不能给面板
            # 写最小宽度把抽屉顶出屏幕。横向收敛器会按实际宽度收起按钮。
            if self.preview_split.get_collapsed():
                if self.preview_panel.get_size_request()[0] != -1:
                    self.preview_panel.set_size_request(-1, -1)
            else:
                self._request_min_width(self.preview_panel, preview_width)
        else:
            # 预览弹出独立窗口：面板不在主窗口里，独立窗口有自身默认尺寸，
            # 不继承主窗口侧栏的下限。
            if self.preview_panel.get_size_request()[0] != -1:
                self.preview_panel.set_size_request(-1, -1)
        threshold_panel_width = self._measure_panel_threshold_width(
            preview_width)
        self._left_min_width = left_width
        self._panel_min_width = threshold_panel_width
        if threshold_panel_width > 0:
            # 折叠为全宽抽屉时不设下限（窗口可能比工具栏还窄，不能把
            # 抽屉撑出窗口）；内联时强制侧栏至少容得下完整工具栏。
            self.preview_split.set_min_sidebar_width(
                1 if self.preview_split.get_collapsed()
                else threshold_panel_width)
        # 测量失败（启动早期还没有页面 / 工具栏未就绪）时保持占位阈值，
        # 不让 0 下限把折叠阈值拉到窗口最小值。
        if left_width > 0 and threshold_panel_width > 0:
            self._update_narrow_breakpoint(
                narrow_layout_threshold(
                    left_width, threshold_panel_width,
                    UIZoomManager.scale_px(EDITOR_MIN_WIDTH)))
        self._update_left_collapse()
        return False

    def _update_left_collapse(self, window_width=None):
        '''按当前窗口宽度决定左侧栏是否折叠为覆盖抽屉（让位给右侧）。

        右侧预览/帮助内联时，左侧栏比右侧更积极让位：保留左侧若会让
        编辑器低于 WINDOW_MIN_WIDTH 的可用宽度，就把左侧收成限宽抽屉；
        窄到连三栏最低配置都放不下时，左侧也折叠（右侧由 breakpoint 折叠）。
        '''
        if window_width is None:
            window_width = self.get_width()
        if (window_width <= 0 or self._left_min_width <= 0
                or self._panel_min_width <= 0):
            return
        right_inline = (self.preview_split.get_show_sidebar()
                        and not self.preview_split.get_collapsed())
        left_preferred = round(
            window_width * self.sidebar_split.get_sidebar_width_fraction())
        # 阈值附近留死区：折叠/展开会改变窗口按钮归属，实测最小宽有几像素
        # 差；当前内联时要求明确低于阈值才折叠，当前折叠时要求明确高于
        # 阈值才展开，避免拖动窗口时左栏在边界反复出现/消失。
        currently_collapsed = self.sidebar_split.get_collapsed()
        # 死区略大于 breakpoint 的 16px：右侧 breakpoint 的阈值可能因
        # 测量死区暂时偏高，右栏先折叠时左侧若立刻展开就会“闪一下”。
        margin = 24
        probe_width = (window_width - margin if currently_collapsed
                       else window_width + margin)
        collapsed = left_sidebar_should_collapse(
            probe_width, self._left_min_width, self._panel_min_width,
            right_inline, left_preferred_width=left_preferred,
            editor_comfort_width=UIZoomManager.scale_px(WINDOW_MIN_WIDTH))
        if self.sidebar_split.get_collapsed() == collapsed:
            return
        # 折叠后再收窄 max-sidebar-width：Adw 折叠时忽略 fraction、使用
        # max-sidebar-width，不收回抽屉会铺满整窗；展开前先还原 4000，
        # 避免 fraction 分配被抽屉上限钳住。
        if collapsed:
            self.sidebar_split.set_collapsed(True)
            self.sidebar_split.set_max_sidebar_width(
                UIZoomManager.scale_px(SIDEBAR_NARROW_MAX_WIDTH))
        else:
            self.sidebar_split.set_max_sidebar_width(4000)
            self.sidebar_split.set_collapsed(False)

    def _measure_panel_threshold_width(self, preview_width):
        '''右栏在「三栏平铺」判定中要预留的最小宽度（与折叠状态无关）。

        core_minimum_width 只包含当前可见的窗口按钮；返回按钮与窗口按钮随
        collapsed / show-sidebar 显隐。两者隐藏时都按自身宽度补入，使折叠、
        展开以及预览开关各状态算出同一个值，避免 breakpoint 边界抖动。
        '''
        if self.preview_panel.get_parent() is not self.preview_sidebar_overlay:
            return preview_width
        if not self.preview_back_button.get_visible():
            preview_width += self._measure_hidden_control_width(
                self.preview_back_button)
        if not self.preview_window_controls.get_visible():
            preview_width += self._measure_hidden_control_width(
                self.preview_window_controls)
        return preview_width

    @staticmethod
    def _measure_toolbar_width(toolbar):
        result = toolbar.measure(Gtk.Orientation.HORIZONTAL, -1)
        minimum = result[0]
        return minimum if minimum > 0 else 0

    @staticmethod
    def _measure_hidden_control_width(widget):
        '''measure() 对不可见控件返回 0；临时显示以取得当前主题的真实宽度。

        这里只在 idle 宽度测量中同步切换并恢复 visible，不经过绘制，也不
        触发窗口按钮归属变化（监听的是 empty/root/show-sidebar，而不是
        visible）。不要用固定 108/34 代替：字体、缩放与 WM 布局都会改变它。'''
        was_visible = widget.get_visible()
        if not was_visible:
            widget.set_visible(True)
        width = MainWindow._measure_toolbar_width(widget)
        if not was_visible:
            widget.set_visible(False)
        return width

    @staticmethod
    def _request_min_width(widget, width):
        '''只在测量值有效且确有变化时写宽度请求，避免反复触发布局。'''
        if width <= 0:
            return
        if widget.get_size_request()[0] == width:
            return
        widget.set_size_request(width, -1)

    def _on_window_destroy(self, window):
        if self._adaptive_width_idle is not None:
            GLib.Source.remove(self._adaptive_width_idle)
            self._adaptive_width_idle = None
        if self._left_collapse_idle is not None:
            GLib.Source.remove(self._left_collapse_idle)
            self._left_collapse_idle = None
        # 淡变回调可能引用 presenter/已销毁控件；窗口销毁时直接取消。
        animation_prefs.cancel_fade(self.preview_presentation_surface)
        animation_prefs.cancel_fade(self.preview_panel)
        if getattr(self, 'presentation_transition_cover', None) is not None:
            self._cancel_presentation_cover()
        settings = Gtk.Settings.get_default()
        if settings is not None:
            for handler_id in self._adaptive_width_settings_handlers:
                settings.disconnect(handler_id)
        self._adaptive_width_settings_handlers = list()

    # ---- 全窗口 PDF 预览演示 ----

    def show_preview_presentation(self, panel):
        '''把预览面板 reparent 进全窗口演示层。

        与 PdfPreviewWindow.set_panel 的契约一致：带父控件时先彻底断开，
        否则 Gtk.Box.append 只打警告并静默丢弃。

        淡变：普通进入让 surface 从 0 淡到 1（编辑器→PDF 交叉淡入）；
        退出幕布淡出中又进入时幕布仍盖在最上层，这里把面板直接重建进
        不透明的 surface（幕布下面），由 fade_in 接着把幕布淡到 0，
        快照与原画面一致，不会重新闪。'''
        surface = self.preview_presentation_surface
        cover_fading = self._presentation_cover_is_fading()
        animation_prefs.cancel_fade(surface)
        animation_prefs.cancel_fade(panel)
        if cover_fading:
            # 退出收尾回调作废：这是重新进入而非离开。
            self._presentation_cover_done = None
            cover = getattr(self, 'presentation_transition_cover', None)
            if cover is not None:
                animation_prefs.cancel_fade(cover)

        # 演示层接管面板：先从右栏（或演示层自身，折返时）摘下来——
        # 带父控件时 append 只打警告并静默丢弃。
        if panel.get_parent() is not None:
            panel.unparent()
        # overlay 不会因 unparent 清掉内部引用；一并清空，右栏槽位才真正
        # 空出来（否则它仍声称 panel 是自己的子件）。
        gtk_containers.clear_overlay_child(self.preview_sidebar_overlay)
        panel.set_visible(True)
        panel.set_hexpand(True)
        panel.set_vexpand(True)
        surface.append(panel)
        surface.set_can_target(True)
        panel.set_opacity(1.0)
        if cover_fading:
            # 幕布盖在上面，底下的演示层必须立即完全不透明。
            surface.set_opacity(1.0)
            surface.set_visible(True)
        elif not surface.get_visible():
            surface.set_opacity(0.0)
            surface.set_visible(True)
        # surface 已可见（进入淡入中途重复进入）时保留当前 opacity 继续淡向 1。
        # 演示层占满全窗：把构建日志面板从列宿主上摘下（不改三态）。
        # 必须早于下面的 insensitive：GTK 的 unparent 不清除从父控件继承的
        # 禁用状态，否则退出演示后面板仍是灰的，按钮点不动。
        placement = getattr(self, 'build_log_placement', None)
        if placement is not None:
            placement.refresh()
        # 遮住的编辑器仍会参与焦点链：整体设为 insensitive，键盘/指针都
        # 不会落回不可见区域（应用级快捷键不受影响）。
        self.mode_stack.set_sensitive(False)

    def hide_preview_presentation(self):
        '''把预览面板从演示层收回右栏。

        只还原布局；退出幕布（若有）由 exit_preview_presentation 管理，
        不在这里隐藏或取消，否则淡出会提前露出尚未就位的界面。'''
        animation_prefs.cancel_fade(self.preview_presentation_surface)
        animation_prefs.cancel_fade(self.preview_panel)
        panel = self.preview_panel
        if panel.get_parent() is not None:
            panel.unparent()
        panel.set_visible(True)
        # overlay 在 unparent 后仍留着旧 child 引用，直接 set_child 会被
        # 静默丢弃（面板变孤儿、右栏空白），先清空再挂。
        gtk_containers.attach_overlay_child(self.preview_sidebar_overlay, panel)
        surface = self.preview_presentation_surface
        surface.set_visible(False)
        surface.set_opacity(1.0)
        panel.set_opacity(1.0)
        surface.set_can_target(True)
        self.mode_stack.set_sensitive(True)
        # 演示结束：按当前右栏状态重新挂回列宿主并重放三态。
        placement = getattr(self, 'build_log_placement', None)
        if placement is not None:
            placement.refresh()
        return panel

    def _presentation_cover_is_fading(self):
        return bool(getattr(self, '_presentation_cover_fading', False))

    def _cancel_presentation_cover(self):
        '''让幕布淡变的过期回调失效，并立即隐藏/释放幕布贴图。'''
        self._presentation_cover_token = getattr(
            self, '_presentation_cover_token', 0) + 1
        self._presentation_cover_fading = False
        self._presentation_cover_done = None
        cover = getattr(self, 'presentation_transition_cover', None)
        if cover is None:
            return
        animation_prefs.cancel_fade(cover)
        cover.set_visible(False)
        cover.set_opacity(1.0)
        cover.set_can_target(False)
        try:
            cover.set_paintable(None)
        except Exception:
            pass

    def _capture_presentation_texture(self):
        '''把当前全屏演示层拍成静态纹理（离屏快照）。

        必须对 mapped 且尺寸有效的 surface 操作，并显式传 viewport：
        ``render_texture(node, None)`` 会按 node 紧缩边界裁切。按窗口缩放
        系数放大快照，避免 HiDPI 下幕布半分辨率发糊；缩放路径失败时退回
        1x。任一步失败返回 None，调用方走瞬时还原兜底。
        '''
        surface = self.preview_presentation_surface
        if not surface.get_visible() or not surface.get_mapped():
            return None
        width = surface.get_width()
        height = surface.get_height()
        if width <= 0 or height <= 0:
            return None
        native = surface.get_native()
        renderer = native.get_renderer() if native is not None else None
        if renderer is None:
            return None
        # WidgetPaintable 会把控件 opacity 烘进快照；半透明时 to_node()
        # 可能返回 None（cairo 后端实测），拍全屏画面前先补齐。
        surface.set_opacity(1.0)
        paintable = Gtk.WidgetPaintable.new(surface)
        scale = max(1, int(surface.get_scale_factor() or 1))

        def render(factor):
            snapshot = Gtk.Snapshot()
            if factor != 1:
                snapshot.scale(factor, factor)
            paintable.snapshot(snapshot, width, height)
            node = snapshot.to_node()
            if node is None:
                return None
            viewport = Graphene.Rect().init(
                0, 0, width * factor, height * factor)
            return renderer.render_texture(node, viewport)

        try:
            texture = render(scale)
        except Exception:
            texture = None
        if texture is None and scale != 1:
            try:
                texture = render(1)
            except Exception:
                texture = None
        return texture

    def _fade_presentation_cover_out(self):
        '''把已显示且不透明的幕布 opacity 淡到 0，完成后释放贴图。'''
        cover = getattr(self, 'presentation_transition_cover', None)
        if cover is None or not cover.get_visible():
            self._presentation_cover_fading = False
            return
        self._presentation_cover_fading = True
        self._presentation_cover_token = getattr(
            self, '_presentation_cover_token', 0) + 1
        token = self._presentation_cover_token
        opacity = max(0.0, min(1.0, cover.get_opacity()))
        # 中途折返续淡按当前不透明度折算时长，速度两向一致。
        duration = max(1, int(round(
            _PRESENTATION_TRANSITION_MS * opacity)))

        def finished():
            if getattr(self, '_presentation_cover_token', None) != token:
                return
            self._presentation_cover_fading = False
            cover.set_visible(False)
            cover.set_opacity(1.0)
            cover.set_can_target(False)
            try:
                cover.set_paintable(None)
            except Exception:
                pass
            done = getattr(self, '_presentation_cover_done', None)
            self._presentation_cover_done = None
            if done is not None:
                done()

        animation_prefs.fade_widget(
            cover, 0.0, duration=duration,
            easing=Adw.Easing.EASE_OUT_CUBIC, on_done=finished)

    def fade_in_preview_presentation(self):
        '''进入演示的淡入。

        普通路径淡 surface（含底色与面板）；退出幕布淡出中折返时，演示层
        已在幕布下面重建为不透明，只需把幕布从当前 opacity 续淡到 0。'''
        if self._presentation_cover_is_fading():
            self._fade_presentation_cover_out()
            return
        animation_prefs.fade_widget(
            self.preview_presentation_surface, 1.0,
            duration=_PRESENTATION_TRANSITION_MS,
            easing=Adw.Easing.EASE_OUT_CUBIC)

    def exit_preview_presentation(self, restore, on_transition_done=None):
        '''退出演示：不透明幕布盖住后立即还原底层，再淡出幕布。

        restore 在幕布下方同步执行（收回侧栏、恢复 mode_stack 等）；
        on_transition_done 在幕布完全移除后调用，若中途重新进入则不会
        调用。减弱动画、无法截图或界面本身不可用时同步完成两者。
        '''
        surface = self.preview_presentation_surface
        cover = getattr(self, 'presentation_transition_cover', None)
        if (animation_prefs.is_reduced() or cover is None
                or not surface.get_visible()):
            self._cancel_presentation_cover()
            restore()
            if on_transition_done is not None:
                on_transition_done()
            return
        if self._presentation_cover_is_fading() and cover.get_visible():
            # 退出幕布淡出中又退出（折返进入后马上再退）：沿用原快照，
            # 拉回完全不透明当幕布，不重新截图。
            animation_prefs.cancel_fade(cover)
            cover.set_opacity(1.0)
        else:
            animation_prefs.cancel_fade(surface)
            surface.set_opacity(1.0)
            texture = self._capture_presentation_texture()
            if texture is None:
                self._cancel_presentation_cover()
                restore()
                if on_transition_done is not None:
                    on_transition_done()
                return
            cover.set_paintable(texture)
            cover.set_opacity(1.0)
            cover.set_visible(True)
            cover.set_can_target(True)
        self._presentation_cover_fading = True
        # 幕布此刻不透明：先在幕布下方还原真实布局，再淡出露出已就位的
        # 编辑器/侧栏/预览卡片，避免退出途中闪过空白窗口底色。
        restore()
        self._presentation_cover_done = on_transition_done
        self._fade_presentation_cover_out()

    def _on_presentation_key_pressed(self, controller, keyval, keycode, state):
        '''演示模式下 Esc：先取消预览临时状态，再退出演示。'''
        if keyval != Gdk.KEY_Escape:
            return False
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        workspace = (ServiceLocator.get_workspace()
                     if ServiceLocator.is_initialized() else None)
        if workspace is None or not workspace.is_preview_presentation():
            return False
        # 对话框自带 Esc 关闭；此处不越权。
        get_dialog = getattr(self, 'get_visible_dialog', None)
        if callable(get_dialog) and get_dialog() is not None:
            return False
        document = workspace.get_preview_target_document()
        preview = getattr(document, 'preview', None) if document is not None else None
        preview_controller = getattr(preview, 'controller', None)
        if (preview_controller is not None
                and preview_controller.on_key_pressed(controller, keyval, keycode, state)):
            return True
        workspace.set_preview_presentation(False)
        return True

    def reparent_headerbar(self, to_welcome):
        '''在 welcome_overlay 与 document_stack_overlay 之间迁移 headerbar。

        根因（为什么必须搬运，而不是更简单的方式）：
        - headerbar 是单一控件实例（按钮/信号/菜单气泡唯一绑定），同一时刻只能有
          一个父容器，无法同时出现在两个 overlay 上。
        - 设计上 headerbar 在文档模式下只浮在「编辑器列」上方（document_stack_overlay），
          以便左右预览/帮助侧栏保留各自顶部那一条 .sidebar-toolbar，不被标题栏遮挡。
        - 但欢迎模式没有「编辑器列/侧栏」这套结构，headerbar 必须改挂到 welcome_overlay
          才能盖住整个欢迎页。于是切模式时只能把它从一处物理搬到另一处。

        为什么不干脆做成窗口级标题栏（set_titlebar）来彻底避免搬运？
        ——那样标题栏会横跨整窗宽度，左右侧栏顶部工具栏会被压到标题栏下方，破坏
        「侧栏工具栏与标题栏顶对齐」的观感。当前设计优先保留该观感，因此接受搬运的
        脆弱性（可能丢焦点/关闭已打开的菜单气泡/触发断点重算），属刻意为之。

        无文档时 mode_stack 显示 welcome_screen，headerbar 叠在 welcome_overlay 上，
        使欢迎页仍能显示菜单按钮与「Welcome to NeoSetzer」标题（open/create 按钮已在
        欢迎页正文，由 activate_welcome_screen_mode 隐藏）；有文档时回到
        document_stack_overlay，只覆盖编辑器列。迁移由 presenter 在 mode_stack 切页
        前后调用，避免可见瞬间的空标题栏。'''
        if to_welcome == self._headerbar_in_welcome:
            return
        hb = self.headerbar.widget
        if to_welcome:
            self.document_stack_overlay.remove_overlay(hb)
            self.welcome_overlay.add_overlay(hb)
            # 欢迎页不按标题栏宽度约束（标题栏只保留菜单/标题，不应把
            # 欢迎页最小宽度撑大）。
            self.welcome_overlay.set_measure_overlay(hb, False)
            self._headerbar_in_welcome = True
        else:
            self.welcome_overlay.remove_overlay(hb)
            self.document_stack_overlay.add_overlay(hb)
            # 回到编辑器列后恢复测量，令中间列下限容得下标题栏按钮。
            self.document_stack_overlay.set_measure_overlay(hb, True)
            self._headerbar_in_welcome = False
        self._on_panel_window_controls_changed()
        # 拖放高亮浮层与 headerbar 始终位于同一 overlay：documents 模式下它只覆盖
        # 编辑器列（与卡片同形），welcome 模式下覆盖整窗。二者随模式切换同步迁移。
        self._reparent_drop_highlight(to_welcome)
        self._sync_headerbar_content_insets()

    def _reparent_drop_highlight(self, to_welcome):
        '''把拖放高亮浮层随 headerbar 一起在 welcome_overlay 与 document_stack_overlay
        间迁移，使其始终与标题栏同处一个 overlay（从而自动对齐到对应区域）。'''
        if to_welcome == self._drop_highlight_in_welcome:
            return
        if to_welcome:
            self.document_stack_overlay.remove_overlay(self.drop_highlight)
            self.welcome_overlay.add_overlay(self.drop_highlight)
        else:
            self.welcome_overlay.remove_overlay(self.drop_highlight)
            self.document_stack_overlay.add_overlay(self.drop_highlight)
        self._drop_highlight_in_welcome = to_welcome

    def _on_fullscreened_changed(self, window, param):
        '''全屏状态变化回调：保存/恢复 UI 状态。'''
        self._is_fullscreen = self.is_fullscreen()
        if self._is_fullscreen:
            self._enter_fullscreen()
        else:
            self._exit_fullscreen()
        # 更新编辑器卡片在全屏 + shortcut 隐藏时的顶部边距
        self._update_fullscreen_editor_margin()

    def _on_shortcutsbar_visibility_changed(self, shortcutsbar, param):
        '''shortcut 栏可见性变化回调：联动更新编辑器卡片顶部边距。'''
        self._update_fullscreen_editor_margin()

    def _update_fullscreen_editor_margin(self):
        '''F11 全屏 + shortcut 栏隐藏 + headerbar 也隐藏时，编辑器卡片顶部加 6px 间距。

        鼠标靠近顶部边缘时 headerbar 会临时显示（_headerbar_visible_in_fullscreen=True），
        此时不需要额外的顶部间距，避免内容与 headerbar 重叠。'''
        fullscreen = getattr(self, '_is_fullscreen', False)
        shortcuts_hidden = not self.shortcutsbar.get_visible()
        headerbar_hidden = fullscreen and not getattr(self, '_headerbar_visible_in_fullscreen', True)
        if fullscreen and shortcuts_hidden and headerbar_hidden:
            self.document_stack_wrapper.add_css_class('fullscreen-no-shortcuts')
        else:
            self.document_stack_wrapper.remove_css_class('fullscreen-no-shortcuts')

    def _enter_fullscreen(self):
        '''进入全屏：隐藏 headerbar，折叠 sidebar。'''
        workspace = ServiceLocator.get_workspace()
        if workspace is None:
            return
        # 重置 popover / 指针追踪状态，避免上次全屏残留的标志影响本次判定。
        if self._headerbar_hide_timeout_id is not None:
            GLib.Source.remove(self._headerbar_hide_timeout_id)
            self._headerbar_hide_timeout_id = None
        self._popover_open = False
        self._pointer_inside = True
        self._last_pointer_y = 0
        # 保存并隐藏 headerbar
        self._show_fullscreen_headerbar(False)
        # 折叠 sidebar（如果开启）
        self._sidebar_was_visible = (workspace.show_symbols or workspace.show_document_structure
                                     or workspace.show_ai_agent or workspace.show_git
                                     or getattr(workspace, 'show_collab', False))
        if self._sidebar_was_visible:
            workspace.set_show_sidebar(False)

    def _exit_fullscreen(self):
        '''退出全屏：恢复 headerbar 和 sidebar。'''
        workspace = ServiceLocator.get_workspace()
        if workspace is None:
            return
        # 取消任何待隐藏计时并重置追踪状态。
        if self._headerbar_hide_timeout_id is not None:
            GLib.Source.remove(self._headerbar_hide_timeout_id)
            self._headerbar_hide_timeout_id = None
        self._popover_open = False
        self._pointer_inside = True
        # 恢复 headerbar
        self._show_fullscreen_headerbar(True)
        # 恢复 sidebar
        if self._sidebar_was_visible:
            workspace.set_show_sidebar(True)

    def _show_fullscreen_headerbar(self, show):
        '''全屏时显示/隐藏 headerbar（通过 opacity 过渡）。'''
        self._headerbar_visible_in_fullscreen = show
        headerbar = self.headerbar.widget
        if show:
            headerbar.set_opacity(1.0)
            headerbar.set_can_target(True)
        else:
            headerbar.set_opacity(0.0)
            headerbar.set_can_target(False)
        # 立即收敛一次；若 HeaderBar 高度随后变化，Overlay 分配回调还会更新。
        self._sync_headerbar_content_insets()
        self.queue_resize()
        # 同步更新编辑器卡片在全屏 + shortcut 隐藏时的顶部边距
        self._update_fullscreen_editor_margin()

    def _on_motion(self, controller, x, y):
        '''全屏下根据鼠标位置显隐 headerbar。

        - headerbar 隐藏时：鼠标进入顶部边缘（<=阈值）即显示。
        - headerbar 显示后：鼠标仍在 headerbar 高度内则保持；移动到 headerbar
          之外且无打开 popover 时，经延时再隐藏，避免点击按钮打开下拉菜单后
          鼠标短暂移出顶栏导致闪退。'''
        if not self._is_fullscreen:
            return
        self._pointer_inside = True
        self._last_pointer_y = y

        if not self._headerbar_visible_in_fullscreen:
            show = y <= 5
        else:
            headerbar_height = self.headerbar.widget.get_allocated_height()
            show = y <= headerbar_height

        if show != self._headerbar_visible_in_fullscreen:
            if show:
                self._cancel_hide_headerbar()
                self._show_fullscreen_headerbar(True)
            else:
                # 鼠标移出 headerbar 区域：无打开 popover 时才安排隐藏，
                # 否则交给定时器在 popover 关闭后再判定。
                if not self._popover_open:
                    self._schedule_hide_headerbar()
        else:
            # 状态未翻转：鼠标仍在 headerbar 内且无 popover 时取消待隐藏，
            # 防止此前因 popover 关闭等触发的延时隐藏在鼠标回到顶栏后误执行。
            if show and not self._popover_open:
                self._cancel_hide_headerbar()

    def _schedule_hide_headerbar(self):
        '''(重)启动隐藏顶栏的延时计时器。延时回调会再次核对 _popover_open
        与鼠标位置，因此可安全地在 leave / 移出等竞态场景下调用。'''
        if self._headerbar_hide_timeout_id is not None:
            GLib.Source.remove(self._headerbar_hide_timeout_id)
        self._headerbar_hide_timeout_id = GLib.timeout_add(1500, self._do_hide_headerbar)

    def _cancel_hide_headerbar(self):
        if self._headerbar_hide_timeout_id is not None:
            GLib.Source.remove(self._headerbar_hide_timeout_id)
            self._headerbar_hide_timeout_id = None

    def _do_hide_headerbar(self):
        '''延时隐藏：最终判定后才执行隐藏。'''
        self._headerbar_hide_timeout_id = None
        if not (self._is_fullscreen and self._headerbar_visible_in_fullscreen):
            return False
        # 有 popover 打开时绝不隐藏；其 closed 信号会重新评估。
        if self._popover_open:
            return False
        # 鼠标仍在窗口内且位于 headerbar 高度范围内，保持显示。
        headerbar_height = self.headerbar.widget.get_allocated_height()
        if self._pointer_inside and self._last_pointer_y <= headerbar_height:
            return False
        self._show_fullscreen_headerbar(False)
        return False

    def _on_leave(self, controller):
        '''鼠标离开主窗口：全屏时安排隐藏，但不在 leave 时立即隐藏——否则鼠标
        移入 popover（独立 surface）触发的 leave 会立刻收起顶栏。

        是否真正隐藏交由延时计时器在 fire 时核对 _popover_open 与鼠标位置决定，
        从而消解「leave 先于 activate / map 设置标志」的竞态。'''
        if not (self._is_fullscreen and self._headerbar_visible_in_fullscreen):
            return
        self._pointer_inside = False
        if not self._popover_open:
            self._schedule_hide_headerbar()

    def _on_headerbar_clicked(self, button):
        '''无 popover 的 headerbar 按钮（sidebar_toggle / 主操作区 /
        preview_toggle / center）：点击后取消待隐藏计时，保持顶栏可见。'''
        if not (self._is_fullscreen and self._headerbar_visible_in_fullscreen):
            return
        self._cancel_hide_headerbar()

    def show_loading_spinner(self):
        '''显示全屏 loading overlay。

        立即切换到 loading 页（spinner 可见即转动）。取消任何待执行的
        hide（show 优先级高于 hide：若 show 在 deferred hide 之前到达，
        hide 应被取消，否则会错误地隐藏刚显示的 spinner）。
        '''
        self._spinner_hide_pending = False
        self._content_stack.set_visible_child_name('loading')

    def hide_loading_spinner(self):
        '''隐藏全屏 loading overlay（延迟到 idle 执行）。

        关键：hide 必须延迟到下一个 idle 周期，确保 spinner 至少渲染一帧。
        这解决了会话恢复路径中 show→hide 同步执行导致 spinner 从不渲染
        的问题：show 在同步调用栈中切换 stack，hide 在此处仅标记待隐藏，
        真正的隐藏在主循环下次 idle 时执行——此时 spinner 已渲染。
        若 show 在 idle 触发前再次到达（_spinner_hide_pending 被置 False），
        则取消隐藏，避免误藏。
        '''
        if self._content_stack.get_visible_child_name() != 'loading':
            return
        if self._spinner_hide_pending:
            return
        self._spinner_hide_pending = True
        GLib.idle_add(self._do_hide_loading_spinner)

    def _do_hide_loading_spinner(self):
        '''idle 回调：真正执行隐藏。若期间有新的 show 到达则跳过。'''
        self._spinner_hide_pending = False
        if self._content_stack.get_visible_child_name() == 'loading':
            self._content_stack.set_visible_child_name('content')
        return False

    def _on_menu_button_activate(self, button):
        '''Gtk.MenuButton（汉堡菜单）没有 clicked 信号，用 activate。
        点击展开 popover，立即标记打开并补连 map / closed 信号。'''
        self._track_popover(button.get_popover())
        self._popover_open = True
        self._cancel_hide_headerbar()

    def _track_popover(self, popover):
        '''为 popover 连接 map / closed，可靠维护 _popover_open。

        GTK4 的 popover 用 map（而非 show）表示显示。用 _hb_tracked 标记
        防止重复连接（popover 可能首次激活时才创建）。'''
        if popover is None:
            return
        if getattr(popover, '_hb_tracked', False):
            return
        popover.connect('map', self._on_popover_opened)
        popover.connect('closed', self._on_popover_closed)
        popover._hb_tracked = True

    def _on_popover_opened(self, popover):
        '''popover 显示：标记打开并取消待隐藏计时。'''
        self._popover_open = True
        self._cancel_hide_headerbar()

    def _on_popover_closed(self, popover):
        '''popover 关闭：解除标记并重新评估是否隐藏顶栏。'''
        self._popover_open = False
        if self._is_fullscreen and self._headerbar_visible_in_fullscreen:
            headerbar_height = self.headerbar.widget.get_allocated_height()
            if self._pointer_inside and self._last_pointer_y <= headerbar_height:
                # 鼠标仍在 headerbar 上，保持显示。
                self._cancel_hide_headerbar()
            else:
                self._schedule_hide_headerbar()
        return False
