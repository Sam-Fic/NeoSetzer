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
# but WITHOUT ANY WARRANTY, without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk, Gio, GLib

from setzer.app.ui_zoom import UIZoomManager

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.helpers.observable import Observable
from setzer.app.service_locator import ServiceLocator
from setzer.widgets.search_entry.search_entry import SearchEntry


def _action_item(label, detailed_action, accel=None):
    '''A Gio.MenuItem for an action, optionally with a parseable accel.'''
    item = Gio.MenuItem.new(label, detailed_action)
    if accel is not None:
        item.set_attribute_value('accel', GLib.Variant('s', accel))
    return item


class ContextMenu(Observable):
    '''Preview area right-click context menu.

    Uses native ``Gtk.PopoverMenu`` with a ``Gio.Menu`` model, matching the
    source view context menu's technology and styling.  The model is rebuilt
    on each right-click to adapt to link / page context.  The search-in-PDF
    bar is a floating capsule overlaid on top center of the PDF preview.
    '''

    def __init__(self, preview, preview_view):
        Observable.__init__(self)

        self.preview = preview
        self.preview_view = preview_view

        self.current_page_number = None
        self.current_link = None
        self.current_diff_change = None
        self.popup_view_x = 0
        self.popup_view_y = 0
        self._context_generation = 0

        # Persistent Gtk.PopoverMenu — model rebuilt per right-click.
        self.popover_pointer = Gtk.PopoverMenu()
        self.popover_pointer.set_size_request(UIZoomManager.scale_px(288), -1)
        # 原生角点锚定：菜单左上角对齐光标，RTL 下由 GTK 自动镜像。
        self.popover_pointer.set_halign(Gtk.Align.START)
        if hasattr(self.popover_pointer, 'set_can_shrink'):
            self.popover_pointer.set_can_shrink(False)
        self.popover_pointer.set_has_arrow(False)
        self.popover_pointer.connect('map', self._on_popover_map)
        self.popover_pointer.connect(
            'closed', lambda p: GLib.idle_add(
                self._clear_context, self._context_generation))
        # Gtk.PopoverMenu 内部用 GtkScrolledWindow 包裹菜单内容，
        # 其 max-content-height 默认约 400px，超出即滚动。
        # 遍历子树找到该 ScrolledWindow，取消高度限制。
        self._remove_internal_scroll(self.popover_pointer)
        self._context_actions = self._install_context_actions()

        self.search_capsule = None
        self.search_entry = None
        self.search_count_label = None

        self.view = preview_view
        # GTK4 要求 Popover 在 popup() 前必须有 parent，否则
        # gdk_surface_new_popup 因无 parent surface 而段错误。
        self.popover_pointer.set_parent(preview_view.content.content)
        self.view.content.connect('secondary_button_press', self.on_secondary_button_press)

    # --- Internal helpers -----------------------------------------------------

    @staticmethod
    def _remove_internal_scroll(widget):
        '''递归遍历子树，找到 GtkScrolledWindow 并取消其 max-content-height 限制，
        使 Gtk.PopoverMenu 内部菜单不需要滚动即可完整显示。'''
        if isinstance(widget, Gtk.ScrolledWindow):
            # 2147483647 是“取消上限”的哨兵值，不是设计尺寸，绝不能缩放。
            widget.set_max_content_height(2147483647)
            widget.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
            return
        child = widget.get_first_child() if hasattr(widget, 'get_first_child') else None
        while child is not None:
            ContextMenu._remove_internal_scroll(child)
            child = child.get_next_sibling() if hasattr(child, 'get_next_sibling') else None

    # --- Menu-local actions ---------------------------------------------------

    def _create_context_actions(self):
        group = Gio.SimpleActionGroup.new()
        actions = {}
        for name in ('copy-text', 'ai-annotate', 'ai-send'):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', self._on_context_action, name)
            group.add_action(action)
            actions[name] = action
        return group, actions

    def _install_context_actions(self):
        '''菜单局部 action：只在本 popover 内解析，按右键上下文置灰。'''
        group, actions = self._create_context_actions()
        self.popover_pointer.insert_action_group('preview-context', group)
        return actions

    def _on_context_action(self, action, parameter, name):
        if name == 'copy-text':
            self.preview.copy_selected_text()
            return
        target = {'ai-annotate': 'win.ai-annotate-pdf',
                  'ai-send': 'win.ai-send-pdf'}.get(name)
        main_window = ServiceLocator.get_main_window()
        if target is None or main_window is None:
            return
        main_window.activate_action(target, None)

    def _sync_context_actions(self):
        self._context_actions['copy-text'].set_enabled(
            bool(getattr(self.preview, 'text_selection_text', '')))
        has_selection = self.preview.get_selection_payload() is not None
        self._context_actions['ai-annotate'].set_enabled(has_selection)
        self._context_actions['ai-send'].set_enabled(has_selection)

    # --- Model construction ---------------------------------------------------

    def _build_model(self, page_number, link, diff_change=None):
        '''Build the Gio.Menu model for the current context.'''
        if getattr(self.preview, 'showing_diff_pdf', False):
            return self._build_diff_model(page_number, link, diff_change)
        model = Gio.Menu()

        # AI section：PDF 选区 → 反查源码整行/整块 → 批注/直发
        # （与源码右键菜单同 label，复用已译字符串）。AI Agent 总开关关闭时
        # 整段不出现（空 section 不渲染）。置于菜单首位。
        settings = getattr(getattr(self.preview, 'document', None), 'settings', None)
        if is_ai_agent_enabled(settings):
            ai_section = Gio.Menu()
            ai_section.append_item(_action_item(_('Add AI Annotation…'), 'preview-context.ai-annotate'))
            ai_section.append_item(_action_item(_('Send Selection to Agent'), 'preview-context.ai-send'))
            model.append_section(None, ai_section)

        # Link-aware section (conditional).
        if link is not None:
            link_section = Gio.Menu()
            link_section.append_item(_action_item(_('Open Link'), 'win.preview-open-link'))
            link_type = link[2]
            if link_type == 'uri':
                link_section.append_item(_action_item(_('Copy Link Location'), 'win.preview-copy-link'))
            model.append_section(None, link_section)

        # Page content section. Copy 复制当前文字选区（无选区时置灰）；两项
        # 图片操作渲染的是整页，命名需明确页级语义，不做命中置灰。
        page_section = Gio.Menu()
        page_section.append_item(_action_item(_('Copy'), 'preview-context.copy-text'))
        if page_number is not None:
            target = GLib.Variant('i', page_number)
            copy_img_item = Gio.MenuItem.new(
                _('Copy Page as Image'), 'win.preview-copy-image')
            copy_img_item.set_action_and_target_value('win.preview-copy-image', target)
            page_section.append_item(copy_img_item)

            save_img_item = Gio.MenuItem.new(
                _('Save Page as Image…'), 'win.preview-save-image')
            save_img_item.set_action_and_target_value('win.preview-save-image', target)
            page_section.append_item(save_img_item)
        model.append_section(None, page_section)

        # Find & Print section.
        find_section = Gio.Menu()
        find_section.append_item(_action_item(_('Search in PDF'), 'win.preview-search-pdf'))
        find_section.append_item(_action_item(_('Print…'), 'win.preview-print'))
        model.append_section(None, find_section)

        # View controls section.
        view_section = Gio.Menu()
        view_section.append_item(_action_item(_('Rotate Clockwise'), 'win.preview-rotate-cw'))
        view_section.append_item(_action_item(_('Rotate Counterclockwise'), 'win.preview-rotate-ccw'))
        view_section.append_item(_action_item(_('Single Page View'), 'win.preview-single-page'))
        view_section.append_item(_action_item(_('Match Theme Colors'), 'win.preview-recolor'))
        view_section.append_item(_action_item(
            _('Open in External PDF Viewer'), 'win.preview-open-external-viewer'))
        model.append_section(None, view_section)

        # Show Source.
        source_section = Gio.Menu()
        source_section.append_item(_action_item(_('Show Source'), 'win.preview-show-source'))
        model.append_section(None, source_section)

        return model

    def _build_diff_model(self, page_number, link, diff_change):
        '''Diff 审阅档的右键菜单：改动动作优先，只留与审阅相关的通用项。'''
        model = Gio.Menu()

        if diff_change is not None:
            change_section = Gio.Menu()
            change_section.append_item(_action_item(
                _('Review This Change…'), 'win.preview-diff-review-change'))
            if diff_change.get('block_id'):
                change_section.append_item(_action_item(
                    _('Accept This Change'), 'win.preview-diff-accept-change'))
            controller = getattr(self.preview, 'controller', None)
            can_revert = getattr(controller, 'can_revert_diff_change', None)
            if callable(can_revert) and can_revert(diff_change):
                change_section.append_item(_action_item(
                    _('Revert This Change…'), 'win.preview-diff-revert-change'))
            model.append_section(None, change_section)

        visible = self.preview.visible_diff_rectangles()
        if visible:
            nav_section = Gio.Menu()
            nav_section.append_item(_action_item(
                _('Previous Change'), 'win.preview-diff-previous-change'))
            nav_section.append_item(_action_item(
                _('Next Change'), 'win.preview-diff-next-change'))
            model.append_section(None, nav_section)

        diff_section = Gio.Menu()
        diff_section.append_item(_action_item(_('Refresh Diff'), 'win.diff-refresh'))
        diff_section.append_item(_action_item(
            _('Show Current PDF'), 'win.preview-diff-show-current'))
        model.append_section(None, diff_section)

        if link is not None:
            link_section = Gio.Menu()
            link_section.append_item(_action_item(
                _('Open Link'), 'win.preview-open-link'))
            if link[2] == 'uri':
                link_section.append_item(_action_item(
                    _('Copy Link Location'), 'win.preview-copy-link'))
            model.append_section(None, link_section)

        page_section = Gio.Menu()
        page_section.append_item(_action_item(_('Copy'), 'preview-context.copy-text'))
        model.append_section(None, page_section)

        find_section = Gio.Menu()
        find_section.append_item(_action_item(
            _('Search in PDF'), 'win.preview-search-pdf'))
        model.append_section(None, find_section)

        source_section = Gio.Menu()
        source_section.append_item(_action_item(
            _('Show Source'), 'win.preview-show-source'))
        model.append_section(None, source_section)

        return model

    # --- Menu activation ------------------------------------------------------

    def on_secondary_button_press(self, content, data):
        if self.preview.layout is None:
            return True

        x_offset, y_offset, state = data
        annotations = getattr(self.preview, 'annotations', None)
        if annotations is not None and annotations.hit_test(x_offset, y_offset) is not None:
            return True
        # x_offset/y_offset 是事件画布坐标，也直接用于同一画布上的 popover
        # 指向矩形；不要减去 scrolling_offset 后再挂到外层 ScrolledWindow。
        self.popup_view_x = x_offset
        self.popup_view_y = y_offset

        page_number, link = self.preview.get_context_at(x_offset, y_offset)
        diff_change = None
        if getattr(self.preview, 'showing_diff_pdf', False):
            diff_change = self.preview.diff_change_at(x_offset, y_offset)
        self._context_generation += 1
        self.current_page_number = page_number
        self.current_link = link
        self.current_diff_change = diff_change

        # Rebuild model for current context.
        model = self._build_model(page_number, link, diff_change)
        self.popover_pointer.set_menu_model(model)
        self._sync_context_actions()
        if getattr(self.preview, 'showing_diff_pdf', False):
            index = None
            if diff_change is not None:
                index = self.preview.visible_diff_index(diff_change.get('n'))
            self._sync_diff_nav_actions(index)

        # Sync recolor action state so checkmark is current.
        recolor_action = self.preview.document.settings.get_value('preferences', 'recolor_pdf')
        self._sync_recolor_state(recolor_action)
        self._sync_toggle_state('preview-single-page', self.preview.single_page)
        # halign=START 已让菜单左上角对齐光标，动态宽度不影响锚点。
        rect = Gdk.Rectangle()
        rect.x = int(self.popup_view_x)
        rect.y = int(self.popup_view_y)
        rect.width = 1
        rect.height = 1
        self.popover_pointer.set_pointing_to(rect)
        # 必须用 idle 延迟到事件序列结束后再 popup：在 GestureClick 回调内
        # 同步 popup() 会被立刻关闭（MAP→UNMAP→CLOSED）。sidebar 的 popover
        # 每次右键新建、controller 单一，可同步 popup；preview 的 popover 是
        # 持久的，且 DrawingArea 上挂了多个 controller，回调内同步 popup 时
        # grab 冲突导致 popover 弹出后立即被关闭。
        GLib.idle_add(self.popover_pointer.popup)
        return True

    def _on_popover_map(self, popover):
        popover.grab_focus()

    def _sync_diff_nav_actions(self, index=None):
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        visible = self.preview.visible_diff_rectangles()
        if index is None:
            index = self.preview.diff_change_index
        if not isinstance(index, int) or not 0 <= index < len(visible):
            index = 0
        for name, enabled in (
                ('preview-diff-previous-change', index > 0),
                ('preview-diff-next-change', index < len(visible) - 1)):
            action = main_window.lookup_action(name)
            if action is not None:
                action.set_enabled(enabled)

    def _clear_context(self, generation):
        # closed 先于 activate，必须等菜单动作读完 link/page 后再清。
        if generation != self._context_generation:
            return False
        self.current_link = None
        self.current_diff_change = None
        if self.search_capsule is None or not self.search_capsule.get_visible():
            self.current_page_number = None
        return False

    def _sync_recolor_state(self, recolor_pdf):
        '''Sync the preview-recolor action state to match current recolor setting.'''
        self._sync_toggle_state('preview-recolor', recolor_pdf)

    def _sync_toggle_state(self, action_name, active):
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        action = main_window.lookup_action(action_name)
        if action is not None:
            action.set_state(GLib.Variant.new_boolean(active))

    # --- Search in PDF --------------------------------------------------------

    def open_search(self, page_number=None):
        self.current_page_number = page_number
        if self.search_capsule is None:
            self._build_search_capsule()
        if self.search_capsule.get_parent() is None:
            self.preview_view.overlay.add_overlay(self.search_capsule)
        self.search_capsule.set_visible(True)
        self._update_search_counter()
        # 首次挂载的 overlay 子件要等下一帧才 mapped，立刻 grab_focus 可能
        # 静默失败；已 mapped 时直接成功，否则空闲阶段补一次。
        if not self.search_entry.grab_focus():
            GLib.idle_add(self._focus_search_entry)

    def _focus_search_entry(self):
        if (self.search_capsule is not None
                and self.search_capsule.get_visible()):
            self.search_entry.grab_focus()
        return False

    def _build_search_capsule(self):
        '''构建悬浮在 PDF 预览区上方居中的查找胶囊（与缩放/页码胶囊同范式）。'''
        capsule = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                          spacing=UIZoomManager.scale_px(6))
        capsule.add_css_class('preview-search-capsule')
        capsule.set_halign(Gtk.Align.CENTER)
        capsule.set_valign(Gtk.Align.START)
        # 12px 与右下缩放胶囊/左下页码胶囊距卡片内缘的间距一致。
        capsule.set_margin_top(UIZoomManager.scale_px(12))
        capsule.set_margin_start(UIZoomManager.scale_px(12))
        capsule.set_margin_end(UIZoomManager.scale_px(12))
        capsule.set_visible(False)

        entry = SearchEntry()
        entry.add_css_class('preview-search-entry')
        entry.set_hexpand(True)
        entry.set_placeholder_text(_('Find in PDF…'))
        entry.connect('activate', self._on_search_next)
        entry.connect('search-changed', self._on_search_changed)
        # Gtk.SearchEntry 会消费 Esc（stop-search）；重定向为关掉整个查找框，
        # 否则焦点在输入框时 Esc 毫无反应。
        entry.connect('stop-search', self._on_search_entry_stop)

        count = Gtk.Label()
        count.add_css_class('dimmed')
        count.set_valign(Gtk.Align.CENTER)
        count.set_visible(False)

        prev = Gtk.Button(icon_name='go-up-symbolic')
        prev.add_css_class('flat')
        prev.set_tooltip_text(_('Previous Match'))
        prev.update_property([Gtk.AccessibleProperty.LABEL], [_('Previous Match')])
        prev.connect('clicked', self._on_search_prev)

        nxt = Gtk.Button(icon_name='go-down-symbolic')
        nxt.add_css_class('flat')
        nxt.set_tooltip_text(_('Next Match'))
        nxt.update_property([Gtk.AccessibleProperty.LABEL], [_('Next Match')])
        nxt.connect('clicked', self._on_search_next)

        close = Gtk.Button(icon_name='window-close-symbolic')
        close.add_css_class('flat')
        close.set_tooltip_text(_('Close Search'))
        close.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Close Search')])
        close.connect('clicked', lambda *_args: self.close_search())

        capsule.append(entry)
        capsule.append(count)
        capsule.append(prev)
        capsule.append(nxt)
        capsule.append(close)

        # 焦点落在按钮上时 Esc 也要能关掉查找胶囊（焦点在输入框时由
        # stop-search 处理）。
        key_controller = Gtk.EventControllerKey()
        key_controller.connect(
            'key-pressed', self._on_search_capsule_key_pressed)
        capsule.add_controller(key_controller)

        self.search_capsule = capsule
        self.search_entry = entry
        self.search_count_label = count
        return capsule

    def close_search(self):
        if self.search_capsule is not None:
            self.search_capsule.set_visible(False)
        self._on_search_closed()

    def _on_search_closed(self, popover=None):
        self.current_page_number = None
        # 查询词与命中页留在 preview 上时，重开查找框就直接处于活动导航态
        # （上一步/下一步接着旧位置走）；命中高亮不清掉会在页面上留下来源
        # 不明的框。关掉即彻底复位。
        if self.search_entry is not None:
            self.search_entry.set_text('')
        self.preview.reset_search()
        self._update_search_counter()

    def _on_search_entry_stop(self, entry):
        self.close_search()

    def _on_search_capsule_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.close_search()
            return True
        return False

    def _on_search_changed(self, entry):
        query = entry.get_text()
        if query.strip():
            self.preview.search(
                query, start_page=self._visible_search_start_page())
        else:
            self.preview.clear_search_highlights()
        self._update_search_counter()

    def _on_search_next(self, *args):
        q = self.search_entry.get_text()
        if not q.strip():
            return
        self.preview.search_next()
        self._update_search_counter()

    def _on_search_prev(self, *args):
        q = self.search_entry.get_text()
        if not q.strip():
            return
        self.preview.search_previous()
        self._update_search_counter()

    def _visible_search_start_page(self):
        '''新查询从当前可见页开始找；有右键页上下文时优先用它。'''
        if isinstance(self.current_page_number, int):
            return max(self.current_page_number, 0)
        layout = getattr(self.preview, 'layout', None)
        content = getattr(getattr(self.preview, 'view', None), 'content', None)
        if layout is not None and content is not None:
            try:
                page = layout.get_page_by_offset(content.scrolling_offset_y)
                if isinstance(page, int) and page >= 1:
                    return page - 1
            except Exception:
                pass
        return 0

    def _update_search_counter(self):
        if self.search_count_label is None:
            return
        query = ''
        if self.search_entry is not None:
            query = self.search_entry.get_text().strip()
        if not query:
            self.search_count_label.set_text('')
            self.search_count_label.set_visible(False)
            return
        getter = getattr(self.preview, 'get_search_position', None)
        if callable(getter):
            current, total = getter()
        else:
            current, total = 0, 0
        self.search_count_label.set_text(
            '{} {}'.format(current, _('of {total}').format(total=total)))
        self.search_count_label.set_visible(True)
