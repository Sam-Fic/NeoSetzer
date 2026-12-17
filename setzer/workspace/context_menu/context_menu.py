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
from gi.repository import Gdk, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import a11y
from setzer.popovers.popover_manager import PopoverManager


class ContextMenu(object):
    '''Workspace right-click (secondary-button) context menu for documents.

    popover_pointer 与 F8 弹出的 popover_keyboard 共享同一份 ``Gio.Menu``
    model（PopoverManager 'context_menu' / ContextMenuView），因此右键菜单与
    F8 菜单样式与内容完全一致——均为原生 ``Gtk.PopoverMenu``（同汉堡菜单），
    而非早先的 AdwPopoverMenu（Gtk.Popover + ListBox + boxed-list）。LaTeX-only
    section 由 ContextMenuView.rebuild_latex_section() 重建，对两个 popover
    同时生效（共享 model 中的 latex_section 引用）。

    F8 不再挂在快捷栏的「更多」按钮上（那个按钮随后被改为低频插入菜单，
    与该菜单重复的 context-menu popover 已删除），一律用挂在
    ``main_window.shortcutsbar_anchor``（快捷栏右端隐形锚点）上的
    popover_keyboard：锚点不随快捷栏显隐消失，菜单不会落到窗口左上角。
    zoom 控件是每个 popover 各自的 custom child（各持一个 reset 按钮，标签
    由 actions.py 分别更新），因为 Gtk.PopoverMenu.add_child 注册的 custom
    widget 是 per-popover 的。
    '''

    def __init__(self, workspace):
        self.workspace = workspace
        self.document = None
        self._label_context = None

        # The shortcutsbar "more" popover (F8). Also the source of the shared
        # Gio.Menu model — actions.py updates its reset_zoom_button on zoom.
        self.popover_more = PopoverManager.create_popover('context_menu')

        # 右键 popover：原生 Gtk.PopoverMenu，共享 F8 菜单的 model。
        # 样式（菜单项排版、快捷键标签、分隔线、zoom 行）与 F8 完全一致。
        # 定位见 popup_at_cursor：标准上下文菜单——默认光标落在 popover
        # 左上角；下方空间不足时向上翻转，横向空间不足时由 GTK 滑动贴边。
        self.popover_pointer = Gtk.PopoverMenu()
        self.popover_pointer.set_size_request(UIZoomManager.scale_px(288), -1)
        # 让 GTK 用 SOUTH_WEST → NORTH_WEST 锚点把菜单左上角对齐光标；
        # 不要用半个菜单宽度的 offset 抵消默认的水平居中。
        self.popover_pointer.set_halign(Gtk.Align.START)
        self.popover_pointer.set_has_arrow(False)
        self.popover_pointer.set_menu_model(self.popover_more.view.model)
        self.popover_pointer.add_child(self._build_zoom_widget(), 'zoom-controls')
        self.popover_pointer.connect('map', self.on_popover_map)
        self.popover_pointer.connect('unmap', self.on_popover_unmap)

        # 快捷栏隐藏时的 F8 fallback：同一个 model 另挂一个 popover 到
        # headerbar 主菜单按钮，避免跟隐藏的 More 按钮一起落到窗口左上角。
        # parent 延迟到首次展开（构造时 headerbar 可能尚未创建）。
        self.popover_keyboard = Gtk.PopoverMenu()
        self.popover_keyboard.set_size_request(UIZoomManager.scale_px(288), -1)
        self.popover_keyboard.set_menu_model(self.popover_more.view.model)
        self.popover_keyboard.add_child(
            self._build_zoom_widget('reset_zoom_button_keyboard'), 'zoom-controls')
        self.popover_keyboard.connect('map', self.on_popover_map)
        self.popover_keyboard.connect('map', self.on_more_popover_map)
        self.popover_keyboard.connect('unmap', self.on_popover_unmap)
        # popover_more.view 现在不再被显示（快捷栏那个「更多」按钮改成低频
        # 插入菜单了），PopoverManager 挂给它的 popup/popdown 通知永远不会触发。
        # F8 实际使用的是这个 popover，暂停应用级快捷键的通知必须挂在这里，
        # 否则菜单开着时按 Ctrl+B 之类的键仍会改文档。
        self.popover_keyboard.connect(
            'map', lambda widget: PopoverManager.add_change_code('popup', 'context_menu'))
        self.popover_keyboard.connect(
            'closed', lambda widget: PopoverManager.add_change_code('popdown', 'context_menu'))
        self.key_controller_keyboard = Gtk.EventControllerKey()
        self.key_controller_keyboard.connect('key-pressed', self.on_keyboard_keypress)
        self.popover_keyboard.add_controller(self.key_controller_keyboard)

        # Clear label context when F8 popover is shown, so label items don't
        # leak from right-click into the F8 menu.
        self.popover_more.view.connect('map', self.on_more_popover_map)

        self.workspace.connect('new_active_document', self.on_new_active_document)

    def set_label_context(self, label):
        '''Set the label name for the right-click context menu.
        Called from document_controller before showing the popup.'''
        self._label_context = label
        if label is not None and self.document is not None:
            self.popover_more.view.rebuild_latex_section(self.document, label)
        else:
            self.popover_more.view.rebuild_latex_section(self.document)

    def set_spell_context(self, word_info):
        '''Set the misspelled word context for the right-click menu.

        word_info 为 (word, buffer_offset) 或 None（document_controller 在
        弹出前调用）。非 None 且当前文档有拼写检查器时，向共享 model 的
        spell section 注入建议/忽略/加词典项；否则清空该 section。
        '''
        if word_info is not None and self.document is not None:
            spell = getattr(self.document, 'spellchecking', None)
            if spell is not None:
                word, offset = word_info
                self.popover_more.view.rebuild_spell_section(
                    word, offset, spell.suggest(word))
                return
        self.popover_more.view.rebuild_spell_section(None, 0, [])

    def set_ai_context(self, has_selection):
        '''Set the AI annotation context for the right-click menu.

        document_controller 在弹出前按选区状态调用；无选区时清空 section。
        '''
        self.popover_more.view.rebuild_ai_section(has_selection)

    def _build_zoom_widget(self, reset_button_attr='reset_zoom_button_pointer'):
        '''popover 自己的 zoom 控件行。与 ContextMenuView._build_zoom_widget
        结构一致（label + 减/重置/增）；reset 按钮引用按调用方传入的属性名
        保存，供 actions.py 在缩放变化时更新所有 popover 的标签。'''
        box = Gtk.CenterBox()
        box.set_orientation(Gtk.Orientation.HORIZONTAL)
        box.set_margin_start(UIZoomManager.scale_px(6))
        box.set_margin_end(UIZoomManager.scale_px(6))
        box.set_margin_top(UIZoomManager.scale_px(6))
        box.set_margin_bottom(UIZoomManager.scale_px(6))

        zoom_label = Gtk.Label(label=_('Zoom'))
        box.set_start_widget(zoom_label)

        inner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)

        button_zoom_out = Gtk.Button()
        button_zoom_out.set_icon_name('value-decrease-symbolic')
        button_zoom_out.set_tooltip_text(_('Zoom Out'))
        a11y.label_widget(button_zoom_out, _('Zoom Out'))
        button_zoom_out.add_css_class('flat')
        button_zoom_out.set_action_name('win.zoom-out')
        inner_box.append(button_zoom_out)

        reset_button = Gtk.Button.new_with_label(UIZoomManager.get_zoom_percent())
        reset_button.set_tooltip_text(_('Reset Zoom'))
        a11y.label_widget(reset_button, _('Reset Zoom'))
        reset_button.add_css_class('flat')
        reset_button.set_action_name('win.reset-zoom')
        inner_box.append(reset_button)
        setattr(self, reset_button_attr, reset_button)

        button_zoom_in = Gtk.Button()
        button_zoom_in.set_icon_name('value-increase-symbolic')
        button_zoom_in.set_tooltip_text(_('Zoom In'))
        a11y.label_widget(button_zoom_in, _('Zoom In'))
        button_zoom_in.add_css_class('flat')
        button_zoom_in.set_action_name('win.zoom-in')
        inner_box.append(button_zoom_in)

        box.set_end_widget(inner_box)
        return box

    def on_new_active_document(self, workspace=None, parameter=None):
        # LaTeX section 的显隐由 ContextMenuView.rebuild_latex_section 处理
        # （popovers/context_menu 的 on_new_active_document 回调），对共享 model
        # 生效，本 popover 自动反映。此处只更新 document 引用供 popup_at_cursor 判空。
        self.document = self.workspace.active_document

    def on_popover_map(self, popover):
        popover.grab_focus()

    def toggle_more_popover(self):
        '''F8：快捷栏可见时切 More 按钮的 popover；快捷栏被偏好设置隐藏时，
        改用挂在 headerbar 主菜单按钮上的 fallback popover，避免跟随隐藏
        控件落到窗口左上角。'''
        more = self.popover_more.view
        anchor = more.get_parent()
        if anchor is not None and anchor.get_mapped():
            if more.get_visible():
                more.popdown()
            else:
                more.popup()
            return

        # 快捷栏在 popover 打开期间被隐藏的边缘情况：本次按键只负责收起
        # 旧 popover，下一次 F8 再打开原快捷栏位置的 fallback。
        if more.get_visible():
            more.popdown()
            return
        if not self._ensure_keyboard_popover_parent():
            return
        if self.popover_keyboard.get_visible():
            self.popover_keyboard.popdown()
        else:
            self.popover_keyboard.popup()

    def _ensure_keyboard_popover_parent(self):
        '''把 fallback popover 挂到原快捷栏位置的隐形锚点；该锚点不随
        快捷键栏隐藏而消失，因此菜单不会跑到窗口左上角。旧窗口/测试环境
        没有锚点时回落到 headerbar 主菜单按钮。'''
        if self.popover_keyboard.get_parent() is not None:
            # 锚点存在但所属区域被隐藏（如全窗口预览）时不再弹，避免
            # popover 又回到左上角。
            return self.popover_keyboard.get_parent().get_mapped()
        main_window = getattr(self.workspace, 'main_window', None)
        anchor = getattr(main_window, 'shortcutsbar_anchor', None)
        if anchor is None:
            headerbar = getattr(main_window, 'headerbar', None)
            anchor = getattr(headerbar, 'menu_button', None)
        if anchor is None:
            return False
        self.popover_keyboard.set_parent(anchor)
        return True

    def on_keyboard_keypress(self, controller, keyval, keycode, state):
        # application accel 通常已先处理 F8；这里兜底覆盖焦点在 popover 内
        # 且 app accel 未生效的情况。
        modifiers = Gtk.accelerator_get_default_mod_mask()
        if keyval == Gdk.keyval_from_name('F8') and state & modifiers == 0:
            self.popover_keyboard.popdown()
            return True
        return False

    def on_more_popover_map(self, popover):
        '''Clear label context when a F8 menu popover is shown, so label items
        don't leak from right-click into the F8 menu.'''
        if self._label_context is not None:
            self._label_context = None
            if self.document is not None:
                self.popover_more.view.rebuild_latex_section(self.document)
        # 拼写建议是右键专属内容，同样不能泄漏进 F8 菜单。
        self.popover_more.view.rebuild_spell_section(None, 0, [])
        self.popover_more.view.rebuild_ai_section(False)

    def on_popover_unmap(self, popover):
        '''Clear label context when popover closes.'''
        if self._label_context is not None:
            self._label_context = None
            if self.document is not None:
                self.popover_more.view.rebuild_latex_section(self.document)
        # 关闭时清掉拼写建议，避免残留到下一次（可能换文档的）弹出。
        self.popover_more.view.rebuild_spell_section(None, 0, [])
        self.popover_more.view.rebuild_ai_section(False)

    def popup_at_cursor(self, x, y):
        if self.document == None: return

        # 挂到 source_view：x, y 来自挂在 source_view 上的
        # secondary_click_controller（document_controller.py:61），是 source_view
        # 坐标系。挂到 source_view 后 set_pointing_to 的 rect 与坐标系统一，
        # 避免之前挂到 document.view 导致的 gutter 宽度横向偏移。
        #
        # 标准上下文菜单定位：halign=START 让 GTK 直接以指向矩形的左下角
        # 对齐菜单左上角（RTL 自动镜像），无需按菜单宽度计算 offset。
        # 纵向默认在 pointing-to 下方展开，空间不足时由 GTK 翻转；横向
        # 空间不足时由 GTK 滑动贴边，不手算屏幕坐标。
        source_view = self.document.view.source_view
        self.popover_pointer.unparent()
        self.popover_pointer.set_parent(source_view)

        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        self.popover_pointer.set_pointing_to(rect)
        self.popover_pointer.popup()
