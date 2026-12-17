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
- 标题跟随活动文档的 PDF 文件名，并与预览工具控件合并在同一行 HeaderBar；
  窗口最小宽度按实际工具控件测量，长文件名只省略、不撑宽窗口。
- 全屏按钮 / Ctrl+Shift+F 只切换本窗口的系统全屏，不把面板收回主窗口；
  主窗口的同动作仍是编辑器收起的整窗 PDF 演示。
- Esc：有框选/选区/放大镜时先取消它们（与侧栏内一致），否则先退出全屏，
  非全屏时再收回到侧边栏。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Pango', '1.0')
from gi.repository import Adw, Gtk, Gdk, Gio, GLib, Pango

from setzer.app.ui_zoom import UIZoomManager

import builtins
import os.path

from setzer.helpers import build_info, win_frame


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入 trans.gettext），
    未注入时回退到原字符串——便于开发/测试。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


class PdfPreviewWindow(Adw.Window):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = workspace.main_window if hasattr(workspace, 'main_window') else None
        if self.main_window is None:
            from setzer.app.service_locator import ServiceLocator
            self.main_window = ServiceLocator.get_main_window()

        Adw.Window.__init__(self)
        build_info.apply_devel_style(self)
        win_frame.attach(self)
        # 设为 main_window 的 transient child：随主窗口一起销毁、共享任务栏条目、
        # 不在任务栏单独显示（视为辅助窗口）。
        if self.main_window is not None:
            self.set_transient_for(self.main_window)
        self.set_modal(False)
        self.set_title(_('PDF Preview'))
        # 查看器窗口豁免 §6.5 档位：纸张竖版比例（520×720）。
        self.set_default_size(UIZoomManager.scale_px(520), UIZoomManager.scale_px(720))

        # ToolbarView + HeaderBar：弹出时 preview_panel.toolbar 的自有控件
        # 直接迁入这一行，标题居中，不再另占一行标题栏。
        self.toolbar_view = Adw.ToolbarView()
        self.headerbar = Adw.HeaderBar()
        # 与主窗口共用 46px / 6px 垂直节奏；按钮样式也复用 setzer-headerbar
        # 下的既有规则，不另写一套尺寸。
        self.headerbar.add_css_class('setzer-headerbar')
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(True)
        # 单行可省略标题：不能让长文件名参与窗口最小宽度测量，否则窗口会被
        # 一个长 PDF 名撑到超出屏幕。完整文件名保留在 tooltip 与 WM 标题中。
        self.document_title = Gtk.Label(label=_('PDF Preview'))
        self.document_title.add_css_class('heading')
        self.document_title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.document_title.set_width_chars(16)
        self.document_title.set_max_width_chars(24)
        self.document_title.set_valign(Gtk.Align.CENTER)
        self.headerbar.set_title_widget(self.document_title)

        # set_panel() 时，页码进入左组，其余预览操作按原顺序进入右组。
        # 窗口右侧的最小化/最大化/关闭由 Adw.HeaderBar 按 WM 布局提供，
        # 不再像主窗口分栏那样另放一组 Gtk.WindowControls。
        self.toolbar_start = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.toolbar_start.add_css_class('pdf-preview-toolbar')
        self.toolbar_end = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.toolbar_end.add_css_class('pdf-preview-toolbar')
        self.headerbar.pack_start(self.toolbar_start)
        self.headerbar.pack_end(self.toolbar_end)
        self.toolbar_view.add_top_bar(self.headerbar)

        # 内容区：pop_out 时把 preview_panel（已移出主工具栏）放进这里。
        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toolbar_view.set_content(self.content_box)
        self.set_content(self.toolbar_view)

        # 当前 reparent 进来的 preview_panel（同时只在一处）。
        self._panel = None
        # 原工具栏的直接子控件与主窗口专属控件，供 take_panel 按原顺序还原。
        self._toolbar = None
        self._toolbar_children = []
        self._main_window_controls = set()
        self._toolbar_connections = []
        self._stale_label = None
        self._stale_label_hexpand = None
        self._stale_label_max_chars = None
        self._min_width_idle = None
        self._display_settings_handlers = []
        # 当前连接了 sync 信号的活动文档 preview（用于切文档时重连）。
        self._preview = None
        # 避免重复添加 timeout 回调：当用户快速切换时。
        self._zoom_update_timeout_id = None
        # 快捷键随设置重建；保留唯一的 Gtk.Shortcut 以替换 trigger。
        self._presentation_shortcut = None

        # 关窗 = 收回，而非销毁。返回 True 阻止 destroy。
        self.connect('close-request', self._on_close_request)
        # WM 也可能直接切换/退出全屏（而非经过应用按钮），同步按钮状态。
        self.connect('notify::fullscreened', self._on_fullscreened_changed)
        # 每次 map（present）后重新布局/缩放：首帧 alloc 有效后再算一遍，
        # 不依赖固定 50ms 延时（慢机器/分数缩放下可能来不及）。
        self.connect('map', self._on_map)
        self.connect('destroy', self._on_window_destroy)

        # Esc：阅读器习惯是「先取消临时状态，再收起窗口」。预览视图自带的
        # CAPTURE 控制器只覆盖焦点在视图里的情况，其余焦点位置由本控制器在
        # 冒泡阶段接手（见 _on_key_pressed）。
        self.escape_controller = Gtk.EventControllerKey()
        self.escape_controller.connect('key-pressed', self._on_key_pressed)
        self.add_controller(self.escape_controller)

        # application accel 不会进入独立顶层窗口，因此在这里按同一份
        # settings 注册预览全屏键；按键最终仍走 Workspace 的统一动作。
        self.presentation_shortcut_controller = Gtk.ShortcutController()
        self.presentation_shortcut_controller.set_scope(Gtk.ShortcutScope.GLOBAL)
        self._presentation_shortcut = Gtk.Shortcut()
        self._presentation_shortcut.set_action(
            Gtk.NamedAction.new('win.toggle-preview-presentation'))
        self.presentation_shortcut_controller.add_shortcut(
            self._presentation_shortcut)
        self.add_controller(self.presentation_shortcut_controller)
        self._sync_presentation_shortcut()
        settings = getattr(workspace, 'settings', None)
        if settings is not None:
            settings.connect('settings_changed', self._on_settings_changed)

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
            for name in ('preview-fit-mode', 'preview-set-zoom-level',
                         'toggle-preview-presentation'):
                action = actions_obj.actions.get(name)
                if action is not None:
                    action_group.add_action(action)
                    added = True
            if added:
                self.insert_action_group('win', action_group)

    def _sync_presentation_shortcut(self):
        '''快捷键与主窗口同读 preview_presentation 设置项。'''
        settings = getattr(self.workspace, 'settings', None)
        shortcuts = settings.get_value('keyboard_shortcuts', None) if settings else None
        if not isinstance(shortcuts, dict):
            defaults = getattr(settings, 'defaults', {}) if settings else {}
            shortcuts = defaults.get('keyboard_shortcuts', {})
        trigger_string = shortcuts.get('preview_presentation', '')
        trigger = Gtk.ShortcutTrigger.parse_string(trigger_string) if trigger_string else None
        if trigger is None and trigger_string:
            # 与 ShortcutController 相同的兜底，兼容旧键位串的解析差异。
            parsed = Gtk.accelerator_parse(trigger_string)
            if parsed[0] and parsed[1]:
                trigger = Gtk.KeyvalTrigger.new(parsed[1], parsed[2])
        # None 会被 GTK 转成 NeverTrigger；未绑定时不能保留上一次的键。
        self._presentation_shortcut.set_trigger(trigger)

    def _on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section == 'keyboard_shortcuts':
            self._sync_presentation_shortcut()

    def _on_fullscreened_changed(self, window, parameter):
        fullscreen = self.is_fullscreen()
        # WM/标题栏直接切换全屏也要落盘，不只依赖 set_preview_fullscreen 的请求值。
        settings = getattr(self.workspace, 'settings', None)
        if settings is not None:
            settings.set_value('window_state', 'preview_fullscreen', fullscreen)
        panel = self._panel
        presenter = getattr(panel, 'presenter', None) if panel is not None else None
        if presenter is not None:
            presenter._sync_presentation_state(fullscreen)
        actions_obj = getattr(self.workspace, 'actions', None)
        if actions_obj is not None:
            actions_obj.update_actions()

    def _main_window_toolbar_controls(self):
        '''由 MainWindow 注入、只控制主窗口的两个工具栏控件。'''
        if self.main_window is None:
            return ()
        return tuple(widget for widget in (
            getattr(self.main_window, 'preview_back_button', None),
            getattr(self.main_window, 'preview_window_controls', None),
        ) if widget is not None)

    @staticmethod
    def _collect_toolbar_children(toolbar):
        children = []
        child = toolbar.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            children.append(child)
            child = next_child
        return children

    def _move_toolbar_into_headerbar(self, panel):
        toolbar = getattr(panel, 'toolbar', None)
        if toolbar is None or not hasattr(toolbar, 'get_first_child'):
            return False

        # HeaderBar 的左右两组有自己的宽度分配，不运行侧栏的连续收敛；
        # 先恢复被收纳控件，避免把临时隐藏状态和 More 按钮搬进新窗口。
        set_reflow_enabled = getattr(panel, 'set_reflow_enabled', None)
        if callable(set_reflow_enabled):
            set_reflow_enabled(False)

        self._toolbar = toolbar
        self._toolbar_children = self._collect_toolbar_children(toolbar)
        self._main_window_controls = set(self._main_window_toolbar_controls())

        # toolbar 本身暂时离开 panel。presenter 之后仍可调用
        # toolbar.set_visible(True)，但它没有父对象，不会形成空白第二行。
        # 必须经 handle 清空 child：直接 unparent() 后 handle 仍持有旧
        # child 指针，收回时 set_child(同一个 toolbar) 会被当作无变化跳过，
        # 主窗口预览区顶部整条工具栏就再也挂不回去。
        handle = getattr(panel, 'toolbar_handle', None)
        if handle is not None:
            handle.set_child(None)
        elif toolbar.get_parent() is not None:
            toolbar.unparent()
        page_spin = getattr(panel, 'page_spin', None)
        paging_label = getattr(panel, 'paging_of_label', None)
        for child in self._toolbar_children:
            child.unparent()
            if child in self._main_window_controls:
                # 主窗口的返回按钮和窗口按钮不能控制本窗口；收回时按原
                # 顺序放回。迁移期间它们随原工具栏一起处于无父状态。
                continue
            target = (self.toolbar_start
                      if child in (page_spin, paging_label)
                      else self.toolbar_end)
            target.append(child)

        stale_label = getattr(panel, 'stale_label', None)
        self._stale_label = stale_label
        if stale_label is not None:
            self._stale_label_hexpand = stale_label.get_hexpand()
            self._stale_label_max_chars = stale_label.get_max_width_chars()
            # 右侧操作组不再需要弹簧；长错误文本继续省略，完整内容由
            # 既有 tooltip 提供，也不能把窗口最小宽度撑到上千像素。
            stale_label.set_hexpand(False)
            stale_label.set_max_width_chars(24)

        for root in (self.toolbar_start, self.toolbar_end,
                     getattr(panel, 'diff_view_bar', None)):
            if root is not None:
                self._watch_toolbar_layout(root)

        self._disconnect_display_metrics()
        settings = Gtk.Settings.get_default()
        if settings is not None:
            self._display_settings_handlers = [
                settings.connect('notify::gtk-font-name',
                                 self._on_display_metrics_changed),
                settings.connect('notify::gtk-xft-dpi',
                                 self._on_display_metrics_changed),
            ]
        self._scale_handler_id = self.connect(
            'notify::scale-factor', self._on_display_metrics_changed)
        self._schedule_min_width_update()
        return True

    def _watch_toolbar_layout(self, widget):
        '''按钮/计数显隐与文本变化后重新测量窗口下限。'''
        handler_id = widget.connect(
            'notify::visible', self._on_toolbar_layout_changed)
        self._toolbar_connections.append((widget, handler_id))
        if isinstance(widget, Gtk.Label):
            handler_id = widget.connect(
                'notify::label', self._on_toolbar_layout_changed)
            self._toolbar_connections.append((widget, handler_id))
        elif isinstance(widget, Gtk.SpinButton):
            handler_id = widget.connect(
                'notify::value', self._on_toolbar_layout_changed)
            self._toolbar_connections.append((widget, handler_id))
        child = widget.get_first_child()
        while child is not None:
            self._watch_toolbar_layout(child)
            child = child.get_next_sibling()

    def _restore_toolbar(self):
        panel = self._panel
        toolbar = self._toolbar
        if panel is None or toolbar is None:
            return
        self._disconnect_toolbar_signals()
        for child in self._toolbar_children:
            parent = child.get_parent()
            if parent is not None:
                child.unparent()
            toolbar.append(child)
        handle = getattr(panel, 'toolbar_handle', None)
        if handle is not None:
            # 工具栏原本挂在 panel 的 Gtk.WindowHandle 里（空白处拖动窗口，
            # 见 preview_panel_viewgtk）；挂回 handle 而不是直接 prepend，
            # 否则会多出一条空 handle 行，且工具栏失去拖动能力。
            # 先清空再挂：兼容 handle 残留旧 child 指针的情形（见迁移处）。
            handle.set_child(None)
            handle.set_child(toolbar)
        elif toolbar.get_parent() is None:
            # 原本就是 panel 的第一个子件，位于 diff_view_bar 之前。
            panel.prepend(toolbar)
        if self._stale_label is not None:
            if self._stale_label_hexpand is not None:
                self._stale_label.set_hexpand(self._stale_label_hexpand)
            if self._stale_label_max_chars is not None:
                self._stale_label.set_max_width_chars(
                    self._stale_label_max_chars)
        set_reflow_enabled = getattr(panel, 'set_reflow_enabled', None)
        if callable(set_reflow_enabled):
            set_reflow_enabled(True)
        self._stale_label = None
        self._toolbar = None
        self._toolbar_children = []
        self._main_window_controls = set()
        self.set_size_request(-1, -1)
        self._disconnect_display_metrics()
        if self._min_width_idle is not None:
            GLib.source_remove(self._min_width_idle)
            self._min_width_idle = None

    def _on_window_destroy(self, window):
        self._disconnect_toolbar_signals()
        self._disconnect_display_metrics()
        if self._min_width_idle is not None:
            GLib.source_remove(self._min_width_idle)
            self._min_width_idle = None

    def _disconnect_toolbar_signals(self):
        for widget, handler_id in getattr(self, '_toolbar_connections', []):
            try:
                widget.disconnect(handler_id)
            except (TypeError, RuntimeError):
                pass
        self._toolbar_connections = []

    def _disconnect_display_metrics(self):
        settings = Gtk.Settings.get_default()
        if settings is not None:
            for handler_id in self._display_settings_handlers:
                try:
                    settings.disconnect(handler_id)
                except (TypeError, RuntimeError):
                    pass
        self._display_settings_handlers = []
        scale_handler_id = getattr(self, '_scale_handler_id', None)
        if scale_handler_id is not None:
            try:
                self.disconnect(scale_handler_id)
            except (TypeError, RuntimeError):
                pass
            self._scale_handler_id = None

    def _on_toolbar_layout_changed(self, widget, parameter):
        self._schedule_min_width_update()

    def _on_display_metrics_changed(self, *args):
        self._schedule_min_width_update()

    def _schedule_min_width_update(self):
        if self._min_width_idle is not None or not self._toolbar_children:
            return
        self._min_width_idle = GLib.idle_add(self._refresh_minimum_width)

    def _refresh_minimum_width(self):
        self._min_width_idle = None
        if self._panel is None or not self._toolbar_children:
            return False
        result = self.headerbar.measure(Gtk.Orientation.HORIZONTAL, -1)
        minimum = max(0, result[0])
        # Diff 第二行不属于 HeaderBar；它可见时也要完整容纳分段控件。
        # 来源标签可省略，因此长说明不会成为不可压缩的宽度下限。
        diff_bar = getattr(self._panel, 'diff_view_bar', None)
        if diff_bar is not None and diff_bar.get_visible():
            diff_result = diff_bar.measure(Gtk.Orientation.HORIZONTAL, -1)
            minimum = max(minimum, max(0, diff_result[0]))
        if minimum > 0 and self.get_size_request()[0] != minimum:
            self.set_size_request(minimum, -1)
        return False

    def set_panel(self, panel):
        '''把 preview_panel reparent 进本窗口内容区，并连接 sync 信号。'''
        self._panel = panel
        if panel.get_parent() is not None:
            panel.unparent()
        panel.set_visible(True)
        panel.set_hexpand(True)
        panel.set_vexpand(True)
        self.content_box.append(panel)
        self._move_toolbar_into_headerbar(panel)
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
        '''还原主工具栏，再把 preview_panel 交还侧边栏并断开 sync 信号。'''
        self._disconnect_active_preview()
        panel = self._panel
        if panel is not None:
            self._restore_toolbar()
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
        self._schedule_min_width_update()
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
        # 全屏中的 Esc 先恢复普通窗口；再次 Esc 才收回到侧边栏。
        if self.is_fullscreen():
            self.unfullscreen()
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
            self.document_title.set_label(_('PDF Preview'))
            self.document_title.set_tooltip_text(None)
            self.set_title(_('PDF Preview'))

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
            title = name if name else _('PDF Preview')
        self.document_title.set_label(title)
        self.document_title.set_tooltip_text(title)
        self.set_title(title)
