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

"""批注输入 popover：右键「Add AI Annotation…」与批注面板「编辑」共用。

Gtk.Popover（非模态、锚定选区/按钮）：TextView 写要求 + 预制提示词
菜单（AI 页工具栏同款 MenuButton）+ 保存按钮。保存回调
(comment, preset_name)；preset_name 为 None 表示自定义（仅用户批注，
无预制指令）。
"""

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gio, Gtk, Pango

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers.text_input_card import create_text_input_card


class AnnotationPopover(Gtk.Popover):

    def __init__(self):
        Gtk.Popover.__init__(self)
        self.set_autohide(True)
        self._on_save_cb = None
        self._on_dismiss_cb = None
        self._allow_external_press_cb = None
        self._reparenting = False
        self._root_gesture = None
        self._preset_display_names = {}
        self._preset_reference_aliases = {}

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        box.set_margin_top(UIZoomManager.scale_px(12))
        box.set_margin_bottom(UIZoomManager.scale_px(12))
        box.set_margin_start(UIZoomManager.scale_px(12))
        box.set_margin_end(UIZoomManager.scale_px(12))
        box.set_size_request(UIZoomManager.scale_px(320), -1)

        self.title_label = Gtk.Label(label=_('AI Annotation'))
        self.title_label.add_css_class('heading')
        self.title_label.set_xalign(0.0)
        box.append(self.title_label)

        self.text_view = Gtk.TextView()
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_view.set_accepts_tab(False)
        self.text_view.set_size_request(-1, UIZoomManager.scale_px(80))
        # 与「发送到 AI Agent」弹窗的 prompt 区同款圆角输入卡片
        box.append(create_text_input_card(
            self.text_view, min_height=80, max_height=160))

        button_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))

        # 预设选择：与 AI 页工具栏的 preset 菜单同款组件（MenuButton +
        # label + 下箭头，popover 用 Gio.Menu 有状态 action，选中项自动
        # 打圆点）。
        self.preset_button = Gtk.MenuButton()
        self.preset_button.set_tooltip_text(_('Preset Instruction'))
        self.preset_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Preset Instruction')])
        self.preset_button.set_hexpand(True)
        self.preset_button.set_can_focus(True)

        # spacing=2（§2.2 光学例外）：label 与下拉箭头的微间隙（xs 档一半），
        # 箭头是 label 的附属指示符，不该吃 4px 的独立控件间距。
        preset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(2))
        self.preset_label = Gtk.Label(label=_('Custom (No Preset)'))
        self.preset_label.set_xalign(0.0)
        self.preset_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.preset_label.set_hexpand(True)
        preset_box.append(self.preset_label)
        arrow_icon = Gtk.Image(icon_name='pan-down-symbolic')
        preset_box.append(arrow_icon)
        self.preset_button.set_child(preset_box)
        button_row.append(self.preset_button)

        self._preset_action = Gio.SimpleAction.new_stateful(
            'select', GLib.VariantType('s'), GLib.Variant('s', ''))
        self._preset_action.connect('change-state', self._on_preset_change_state)
        preset_group = Gio.SimpleActionGroup()
        preset_group.add_action(self._preset_action)
        self.preset_button.insert_action_group('preset', preset_group)

        # 纯图标保存按钮（名称由 tooltip 展示）；object-select-symbolic
        # 是 Adwaita 的简单对钩，表示「完成保存」。
        self.save_button = Gtk.Button(icon_name='object-select-symbolic')
        self.save_button.add_css_class('suggested-action')
        self.save_button.set_tooltip_text(_('Save Annotation'))
        self.save_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Save Annotation')])
        self.save_button.connect('clicked', self._on_save_clicked)
        button_row.append(self.save_button)

        box.append(button_row)

        self.set_child(box)
        self.connect('map', self._on_map)
        self.connect('unmap', self._on_unmap)
        # closed 覆盖 Esc、点击外部、autohide 与 popdown；保存时先在
        # _on_save_clicked 取出并清空 dismiss 回调，避免重复清理。
        self.connect('closed', self._on_closed)

    def set_presets(self, presets, include_custom=True):
        '''presets: [{'name', 'instruction'}, ...]。

        普通批注首项为「自定义」；直发必须携带明确任务，因此不提供该项。
        action target 使用稳定 ID（旧列表无 ID 时回退名称），显示名只用于
        菜单与按钮标签。
        '''
        menu = Gio.Menu()
        self._preset_display_names = {}
        self._preset_reference_aliases = {}
        self._preset_fallback_reference = ''
        self._preset_include_custom = include_custom
        if include_custom:
            item = Gio.MenuItem.new(_('Custom (No Preset)'), 'preset.select')
            item.set_action_and_target_value('preset.select', GLib.Variant('s', ''))
            menu.append_item(item)
        for preset in (presets or []):
            name = preset.get('name', '')
            reference = preset.get('id') or name
            label = self._preset_display_name(name)
            self._preset_display_names[reference] = label
            if name != reference:
                self._preset_reference_aliases[name] = reference
            for alias in preset.get('legacy_names') or []:
                if isinstance(alias, str) and alias != reference:
                    self._preset_reference_aliases[alias] = reference
            item = Gio.MenuItem.new(label, 'preset.select')
            item.set_action_and_target_value(
                'preset.select', GLib.Variant('s', reference))
            menu.append_item(item)
            if not self._preset_fallback_reference:
                self._preset_fallback_reference = reference
        self.preset_button.set_menu_model(menu)
        popover = self.preset_button.get_popover()
        if popover is not None:
            popover.add_css_class('menu')

    def present_for(self, parent, rect, comment='', preset=None, on_save_cb=None,
                    on_dismiss_cb=None, allow_external_press_cb=None):
        '''锚定 parent（rect 非 None 时指向该 Gdk.Rectangle）并预填内容。'''
        # 复用同一个 popover 打开新批注时，先结算旧的 dismiss 回调。
        # 重 parent 可能同步发 closed：此时新回调尚未安装，且 _reparenting
        # 会忽略该信号，避免旧关闭清掉刚请求的新区域。
        old_dismiss = self._on_dismiss_cb
        self._on_save_cb = None
        self._on_dismiss_cb = None
        self._allow_external_press_cb = None
        if old_dismiss is not None and on_dismiss_cb is None:
            # 新弹窗不是区域批注：旧区域不能继续留在屏幕上。若新弹窗也
            # 属于区域请求，则由它的 dismiss 接管；不能先执行旧回调，
            # 否则同一 generation 的新区域会被旧清理立刻删掉。
            old_dismiss()
        self.text_view.get_buffer().set_text(comment or '')
        aliases = getattr(self, '_preset_reference_aliases', {})
        preset = aliases.get(preset, preset)
        valid_references = set(getattr(self, '_preset_display_names', {}))
        if preset and preset not in valid_references:
            preset = None
        if not preset and not getattr(self, '_preset_include_custom', True):
            preset = self._preset_fallback_reference
        self._preset_action.change_state(GLib.Variant('s', preset or ''))
        self._reparenting = True
        try:
            self.unparent()
            self.set_parent(parent)
        finally:
            self._reparenting = False
        self._on_save_cb = on_save_cb
        self._on_dismiss_cb = on_dismiss_cb
        self._allow_external_press_cb = allow_external_press_cb
        if rect is not None:
            self.set_pointing_to(rect)
        else:
            # 同一个 popover 会被下一条批注复用：上一轮的 pointing 不能
            # 带到新锚点（如锚定整行的编辑入口）上。
            self.set_pointing_to(None)
        self.set_position(self._adaptive_position(parent, rect))
        self.popup()

    def _adaptive_position(self, parent, rect):
        '''按锚点上下可用高度选择展开方向，下方更宽裕时向下弹出。

        GTK 默认先试 BOTTOM、放不下才翻转到锚点上方；翻转结果贴着窗口
        上边缘时会远离锚点。这里主动比较两侧空间：空间够就按更宽裕的
        一侧放，避免出现「顶边弹窗」。rect 为 None（锚定整个父控件）
        时按父控件的上下边界计算。
        '''
        root = parent.get_root()
        if root is None:
            return Gtk.PositionType.BOTTOM
        translated = parent.translate_coordinates(root, 0, 0)
        if translated is None:
            return Gtk.PositionType.BOTTOM
        origin_y = translated[1]
        if rect is not None:
            anchor_top = origin_y + rect.y
            anchor_bottom = anchor_top + max(rect.height, 1)
        else:
            anchor_top = origin_y
            anchor_bottom = origin_y + parent.get_height()
        above = max(anchor_top, 0)
        below = max(root.get_height() - anchor_bottom, 0)
        measured = self.measure(Gtk.Orientation.VERTICAL, -1)
        needed = max(measured[1], 1)
        if below >= needed:
            return Gtk.PositionType.BOTTOM
        if above >= needed:
            return Gtk.PositionType.TOP
        return Gtk.PositionType.BOTTOM if below >= above else Gtk.PositionType.TOP

    def _on_map(self, popover):
        self.text_view.grab_focus()
        # 兜底「点击弹窗外关闭」：映射期间在根窗口 capture 阶段拦截所有按下。
        # set_autohide 只在部分场景可靠，这里保证同窗口任意区域按下即收起。
        root = self.get_root()
        if root is not None and self._root_gesture is None:
            gesture = Gtk.GestureClick()
            gesture.set_button(0)
            gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            gesture.connect('pressed', self._on_root_pressed)
            root.add_controller(gesture)
            self._root_gesture = gesture

    def _on_unmap(self, popover):
        if self._root_gesture is not None:
            root = self._root_gesture.get_widget()
            if root is not None:
                root.remove_controller(self._root_gesture)
            self._root_gesture = None

    def _on_root_pressed(self, gesture, n_press, x, y):
        root = self.get_root()
        if root is None:
            return
        picked = root.pick(x, y, Gtk.PickFlags.DEFAULT)
        if picked is not None and (picked == self or picked.is_ancestor(self)):
            return
        allow = self._allow_external_press_cb
        if allow is not None:
            try:
                if allow(picked):
                    # 关闭弹窗但不消费事件：区域工具下这次按下可直接开始
                    # 下一次框选，无需用户再点一次。
                    self.popdown()
                    return
            except Exception:
                # 命中判定只用于改善连续框选体验；异常时回退原行为。
                pass
        # 消费掉这次按下，避免点击下方控件（如同一编辑按钮）立刻重新弹出。
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.popdown()

    @staticmethod
    def _preset_display_name(name):
        # 内置名称同时是持久化键；这里只翻译显示层，不改变写入 prompt 的键。
        builtin_names = {
            'Improve writing': _('Improve writing'),
            'Fix LaTeX code': _('Fix LaTeX code'),
            'Explain': _('Explain'),
            'Refactor': _('Refactor'),
            'Translate': _('Translate'),
            'Check only': _('Check only'),
        }
        return builtin_names.get(name, name)

    def _on_preset_change_state(self, action, value):
        action.set_state(value)
        reference = value.get_string()
        label = self._preset_display_names.get(reference)
        if not label:
            name = self._preset_reference_aliases.get(reference, reference)
            label = self._preset_display_name(name) if name else _('Custom (No Preset)')
        self.preset_label.set_text(label)

    def _on_save_clicked(self, button):
        cb = self._on_save_cb
        self._on_save_cb = None
        # on_save 已负责区域清理；closed 信号不再调用 dismiss 回调。
        self._on_dismiss_cb = None
        self._allow_external_press_cb = None
        buffer = self.text_view.get_buffer()
        comment = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()
        preset = self._preset_action.get_state().get_string() or None
        self.popdown()
        if cb is not None:
            cb(comment, preset)

    def _on_closed(self, popover):
        '''未保存关闭（Esc/外部点击）时通知调用方清理临时 PDF 区域。'''
        if self._reparenting:
            return
        cb = self._on_dismiss_cb
        self._on_dismiss_cb = None
        self._on_save_cb = None
        self._allow_external_press_cb = None
        if cb is not None:
            cb()


class DirectSendPopover(AnnotationPopover):
    '''选区直发任务层：复用批注输入，但不提供「无预设」和保存批注语义。'''

    def __init__(self):
        AnnotationPopover.__init__(self)
        self.title_label.set_text(_('Send Selection to Agent'))
        send_label = _('Send to Agent')
        self.save_button.set_icon_name('mail-send-symbolic')
        self.save_button.set_tooltip_text(send_label)
        self.save_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [send_label])

    def set_presets(self, presets, include_custom=False):
        super().set_presets(presets, include_custom=False)