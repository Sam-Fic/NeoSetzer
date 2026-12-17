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
# along with this program; if not, write to the <http://www.gnu.org/licenses/>

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, Gio, GLib

from setzer.app.ui_zoom import UIZoomManager


# 悬停预览中放大符号的像素尺寸（侧边栏列表里仅约 16px，放大便于看清细节）。
# 悬停预览属内容渲染，不受图标尺寸档硬性约束，仍对齐 HIG 档位 64
# （docs/ui-guidelines.md §3.3）。
PREVIEW_PIXEL_SIZE = 64

# 悬停多久才弹出预览。enter 即弹的原实现有两个后果：
#
# 1. 预览是独立的 popup 表面，而侧栏符号网格一格只有 40px 上下，气泡必然
#    盖住相邻几格（实测：94×100 的气泡锚在第二列，向右盖住同排两列、向下
#    盖住两行）。被盖住的那几格在气泡收起前收不到 press。气泡只在 leave 时
#    收起，指针停在原处连点同一个符号时它一直悬着，一旦手抖落到邻格，那一
#    下就白点了。
# 2. 每次插入都会重建 Recent 列表。若被悬停的按钮正好在 Recent 里，它会连同
#    挂在它上面、正处于 mapped 状态的气泡一起被销毁（见 release_symbol_popovers
#    的注释），留下吃点击的残骸。
#
# 加上驻留延迟后，连续点击的间隔远短于该值，气泡根本不会出现；停留查看时才
# 弹，指针一离开就收起。
HOVER_DELAY_MS = 450

# 全局标记：当前是否有符号的右键上下文菜单处于打开状态。
# 右键菜单打开期间必须禁止 hover 预览气泡弹出，否则两个 Popover 会互相遮挡
# 「打架」（预览气泡是非 autohide 的，会盖在菜单上且不随点击消失）。
# 用列表做可变容器，便于在嵌套闭包中修改。
_context_menu_open = [False]


def _is_context_menu_open():
    return _context_menu_open[0]


def release_symbol_popovers(widget):
    '''销毁符号按钮之前必须调用：把它挂着的 Popover 先 popdown 并 unparent。

    Gtk.Popover 通过 set_parent() 成为锚点按钮的**子控件**。按钮被销毁时
    GTK 不会替你回收这些子件，只打一条
    ``Finalizing GtkButton ..., but it still has children left: GtkPopover``
    警告（实测：popup 表面继续留在屏幕上，非 autohide 的预览气泡就那样悬在
    原地，按钮本身已经没了）。留下的 popup 表面会**永久吞掉它覆盖区域内的
    点击**——符号网格正好在它下面，于是表现为「越点越不灵」。

    调用点：SymbolsPage 从 Recent / Favorites 列表里摘除条目时（见
    _dispose_symbol_entry）。注意页面销毁时**不要**这样回收：GTK 先 finalize
    子件再发父件的 destroy，那时访问按钮是踩已释放内存。
    （症状、警告原文与 finalize 顺序实测见 docs/dev/gtk-pitfalls.md §1.6。）
    '''
    for attribute in ('_hover_popover', '_context_menu'):
        popover = getattr(widget, attribute, None)
        if popover is None:
            continue
        setattr(widget, attribute, None)
        if popover.get_visible():
            popover.popdown()
        if popover.get_parent() is not None:
            popover.unparent()


def attach_symbol_hover_preview(button, symbol):
    '''为符号按钮挂载 hover 预览 Popover：放大版符号 + LaTeX 命令（+ 包名）。

    symbol 结构为 [icon_name_suffix, command, package, w, h, ...]，与
    SidebarSymbolsList 及 recent 列表保持一致。指针驻留 HOVER_DELAY_MS 后
    弹出，离开或按下即收起。

    收藏操作已统一收进右键上下文菜单（见 attach_symbol_context_menu），
    hover 预览只负责展示，不再带收藏按钮。

    Popover 懒创建：主列表约 10 个分类 × 每分类数十到上百符号 = 数百到上千
    按钮，原实现为每个按钮立即构造完整 Popover + Image + Label (+ Button)，
    绝大多数永不被打开却常驻内存并参与样式匹配/a11y 注册，拖慢启动。改为
    首次悬停（且驻留够久）时按需构造并缓存于 button._hover_popover，后续
    悬停复用。启动时数百个 Popover 的构造降为 0。
    '''

    def _build_popover():
        popover = Gtk.Popover()
        popover.set_has_arrow(True)
        # 关键：悬停预览气泡不开启 autohide。autohide 的 Popover 会抢占
        # seat grab，而右键上下文菜单（同样是该 button 上的 autohide Popover）
        # 与它在同一时刻出现时，两者的 seat grab 会相互打架：上下文菜单拿不到
        # autohide 抓取，于是点击空白处无法关闭菜单（只有点菜单项才消失）。
        # 关闭 autohide 后，本气泡完全不抢占 seat grab，由 leave 自行
        # 收起，右键菜单即可干净地获得抓取。
        popover.set_autohide(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_spacing(UIZoomManager.scale_px(6))
        # 外边距交给 Adw popover 自带的 contents padding，避免重复叠加。

        image = Gtk.Image(icon_name='sidebar-' + symbol[0] + '-symbolic')
        image.set_pixel_size(UIZoomManager.scale_px(PREVIEW_PIXEL_SIZE))
        image.set_halign(Gtk.Align.CENTER)
        box.append(image)

        command_label = Gtk.Label(label=symbol[1])
        command_label.set_selectable(True)
        command_label.add_css_class('monospace')
        box.append(command_label)

        if symbol[2] is not None:
            package_label = Gtk.Label(label=_('Package') + ': ' + symbol[2])
            package_label.add_css_class('dimmed')
            box.append(package_label)

        popover.set_child(box)
        return popover

    def _cancel_reveal():
        source_id = getattr(button, '_hover_timeout_id', None)
        if source_id is not None:
            GLib.Source.remove(source_id)
            button._hover_timeout_id = None

    def _popdown():
        _cancel_reveal()
        popover = getattr(button, '_hover_popover', None)
        if popover is not None and popover.get_visible():
            popover.popdown()

    def _reveal():
        button._hover_timeout_id = None
        # 右键菜单期间不弹，避免非 autohide 的预览气泡盖在菜单上。
        if _is_context_menu_open():
            return False
        if button.get_root() is None:
            return False
        popover = getattr(button, '_hover_popover', None)
        if popover is None:
            popover = _build_popover()
            button._hover_popover = popover
        if popover.get_parent() is None:
            popover.set_parent(button)
        popover.popup()
        return False

    def on_enter(controller, x, y):
        if _is_context_menu_open():
            return
        _cancel_reveal()
        button._hover_timeout_id = GLib.timeout_add(HOVER_DELAY_MS, _reveal)

    def on_leave(controller):
        _popdown()

    motion = Gtk.EventControllerMotion()
    motion.connect('enter', on_enter)
    motion.connect('leave', on_leave)
    button.add_controller(motion)


def attach_symbol_context_menu(button, symbol, folder=None,
                                insert_func=None, copy_func=None,
                                favorite_state_func=None, favorite_toggle_func=None):
    '''为符号按钮挂载右键上下文菜单：Insert / Add to Favorites / Copy LaTeX Command。

    symbol 同 attach_symbol_hover_preview：[icon_name_suffix, command, package, w, h, ...]。
    folder 为该符号所属分类目录，用于插入时记最近、以及对收藏状态（最近/收藏列表中的符号
    同样携带其原始分类）的判断。

    insert_func(folder, command)：执行「插入」操作（与左键一致：插入 + 记最近）。
    copy_func(command)：把 LaTeX 命令复制到剪贴板。
    favorite_state_func(folder, command) -> bool / favorite_toggle_func(folder, command)：
    二者齐备时菜单显示「Add/Remove from Favorites」项，并按当前状态切换文案。

    菜单模型（PopoverMenu）同样懒创建：动作组必须常驻（菜单模型绑定
    'symbol-context.*'），但 PopoverMenu 只在首次右键时构造。原实现给每个符号
    按钮立即 set_parent 一个 PopoverMenu，上千个按钮就是上千个常驻子件，
    退出时逐个触发 `Finalizing GtkButton ... still has children left`。
    '''
    command = symbol[1]

    action_group = Gio.SimpleActionGroup()
    button.insert_action_group('symbol-context', action_group)

    def on_insert(action, param):
        if insert_func is not None:
            insert_func(folder, command)

    def on_copy(action, param):
        if copy_func is not None:
            copy_func(command)

    def on_favorite(action, param):
        if folder is not None and favorite_toggle_func is not None:
            favorite_toggle_func(folder, command)

    insert_action = Gio.SimpleAction.new('insert', None)
    insert_action.connect('activate', on_insert)
    action_group.add_action(insert_action)

    copy_action = Gio.SimpleAction.new('copy', None)
    copy_action.connect('activate', on_copy)
    action_group.add_action(copy_action)

    if folder is not None and favorite_state_func is not None and favorite_toggle_func is not None:
        favorite_action = Gio.SimpleAction.new('favorite', None)
        favorite_action.connect('activate', on_favorite)
        action_group.add_action(favorite_action)

    def build_menu_model():
        menu = Gio.Menu()
        menu.append(_('Insert'), 'symbol-context.insert')
        if favorite_state_func is not None and folder is not None:
            if favorite_state_func(folder, command):
                menu.append(_('Remove From Favorites'), 'symbol-context.favorite')
            else:
                menu.append(_('Add to Favorites'), 'symbol-context.favorite')
        menu.append(_('Copy LaTeX Command'), 'symbol-context.copy')
        return menu

    def on_menu_map(popover):
        # 菜单映射后抢键盘焦点：方向键/回车可在菜单内导航，并让 autohide
        #（点击空白处关闭）的抓取稳定生效（与项目中其它菜单一致）。
        popover.grab_focus()

    def on_menu_unmap(popover):
        # 标记必须在 unmap 时复位：菜单无论怎么消失（点条目、点空白、
        # 锚点被销毁）都会经过这里，否则 hover 预览会被永久禁用。
        _context_menu_open[0] = False

    def _context_menu():
        popover = getattr(button, '_context_menu', None)
        if popover is None:
            popover = Gtk.PopoverMenu()
            popover.set_parent(button)
            popover.set_has_arrow(False)
            popover.set_size_request(UIZoomManager.scale_px(288), -1)
            popover.set_halign(Gtk.Align.START)
            popover.set_autohide(True)
            popover.connect('map', on_menu_map)
            popover.connect('unmap', on_menu_unmap)
            button._context_menu = popover
        return popover

    def on_pressed(gesture, n_press, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1 or gesture.get_current_button() != Gdk.BUTTON_SECONDARY:
            return
        popover = _context_menu()
        # 进入「右键菜单打开」状态：期间任何符号的 hover 预览都不再弹出，
        # 否则非 autohide 的预览气泡会盖在菜单上与之打架。
        _context_menu_open[0] = True
        # 悬停预览气泡已改为非 autohide（见 attach_symbol_hover_preview），
        # 不再抢占 seat grab；这里主动收起它，避免与右键菜单视觉重叠。
        hover_popover = getattr(button, '_hover_popover', None)
        if hover_popover is not None and hover_popover.get_visible():
            hover_popover.popdown()
        # 每次右键重建菜单模型，以刷新「收藏」项的文案（状态可能在别处被切换）。
        popover.set_menu_model(build_menu_model())
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        popover.set_pointing_to(rect)

        def _popup_when_attached():
            # 延迟到 idle 弹出：press 事件序列还没结束就 popup 会因 grab
            # 冲突被立刻关掉（docs/dev/gtk-pitfalls.md §1.3）。
            if popover.get_parent() is None or button.get_root() is None:
                # 锚点已经没了（条目在此期间被摘除）：不能再弹，也不能让
                # 「菜单打开」标记永久为 True——那会禁掉所有 hover 预览。
                _context_menu_open[0] = False
                return False
            popover.popup()
            if not popover.get_visible():
                _context_menu_open[0] = False
            return False

        # GLib.idle_add(popover.popup) 的带守卫版本：见 _popup_when_attached。
        GLib.idle_add(_popup_when_attached)
        # 释放手势对本次事件序列的占用，使右键菜单能干净地建立 autohide 抓取
        #（参考 document/context_menu/context_menu.py 的 popup_at_cursor 做法）。
        gesture.reset()

    gesture = Gtk.GestureClick()
    gesture.set_button(Gdk.BUTTON_SECONDARY)
    gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    gesture.connect('pressed', on_pressed)
    button.add_controller(gesture)
