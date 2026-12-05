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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk
from gi.repository import GLib
from gi.repository import Gio

from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.popovers.popover_manager import PopoverManager
from setzer.popovers.shortcutsbar.document_menu import DocumentMenu
from setzer.popovers.shortcutsbar.beamer_menu import BeamerMenu
from setzer.popovers.shortcutsbar.bibliography_menu import BibliographyMenu
from setzer.popovers.shortcutsbar.text_menu import TextMenu
from setzer.popovers.shortcutsbar.quotes_menu import QuotesMenu
from setzer.popovers.shortcutsbar.math_menu import MathMenu
from setzer.popovers.shortcutsbar.object_menu import ObjectMenu


class _NoNaturalWidthLayout(Gtk.BoxLayout):
    '''Gtk.BoxLayout subclass that reports natural width 0 horizontally.

    必要原因：内容列（编辑器）宽度由外层 split 容器分配。若 shortcutsbar
    自然宽度 = left_box 按钮数之和，则 reflow 把按钮移到 overflow 时自然宽度变小
    → 内容列可用宽度随之变化 → sb_width 变小 → reflow 算出更大 target → 移走
    更多按钮 → 自然宽度更小 …… 正反馈级联，target 在两个值之间震荡不收敛，
    按钮被裁切或反复跳动。

    返回 0 后：编辑器列宽度由 document_stack（源码编辑器）的自然宽度驱动，
    不随按钮数变化；shortcutsbar 通过 hexpand 的 _spacer 填充实际分配宽度，
    reflow 按该实际宽度收起按钮。feedback loop 断开。

    实现注意：GTK4 中 Gtk.Box 的 measure 由 layout manager 处理，覆写 widget
    的 do_measure 不生效（PyGObject 3.56.2 + GTK 4.22 验证：Gtk.Box 子类的
    do_measure 从未被调用）。必须覆写 Gtk.BoxLayout.do_measure 才能改变
    Gtk.Box 的测量结果。

    reflow 入口（同族坑位）：widget 设置了 layout manager 后，GTK4 **不再
    调用 widget 子类的 do_size_allocate vfunc**（同环境实测：窗口连续缩放
    期间 ShortcutsBar.do_size_allocate 零次进入，而本类的 do_allocate 每次
    分配都进）。因此连续 reflow 钩子必须挂在本类的 do_allocate 里——在链入
    Gtk.BoxLayout.do_allocate 之前按本次分配宽度重算 overflow（set_visible
    是 flag 改动不是结构改动，分配阶段安全），同帧按新可见性分配子项。

    do_allocate 收到的 width 是 widget **扣除自身 margin 后的内容宽度**
    （实测：右组按钮终点 = width - margin_end），内容宽度语义与 get_width()
    一致。'''

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            # 横向返回 (0, 0)：min=0, nat=0，让 shortcutsbar 不参与父级宽度分配
            return (0, 0, -1, -1)
        else:
            # 纵向用默认测量（按内容决定高度）
            return Gtk.BoxLayout.do_measure(self, widget, orientation, for_size)

    def do_allocate(self, widget, width, height, baseline):
        widget._reflow_before_allocate(width)
        Gtk.BoxLayout.do_allocate(self, widget, width, height, baseline)


class ShortcutsBar(Gtk.Box):
    '''Icon bar above the editor. Uses libadwaita-style overflow menu
    (GNOME Builder/Text Editor pattern) instead of fixed-width wrapping:
    when the window is narrow, the rightmost left-side buttons are hidden
    from the bar and added to a `view-more-symbolic` popover instead.
    Public method `set_overflow_count(n)` moves the rightmost n left
    buttons into the popover; n=0 shows them all inline.

    `_NoNaturalWidthLayout.do_allocate` reflows **continuously** based on
    the actual allocated width (instead of discrete Adw.Breakpoints that
    would only flip at fixed thresholds). The number of overflowed buttons
    matches the available space on every layout pass.

    注意 reflow 钩子在 layout manager 的 do_allocate 里而不是 widget 的
    do_size_allocate——后者在设置了 layout manager 后被 GTK4 跳过，永不
    执行（曾导致窗口缩放时按钮不收起、被裁切一半）。详见
    _NoNaturalWidthLayout 的类文档。'''

    # Overflow 安全余量（像素）。双重作用：
    # 1. 覆盖 GTK4 按钮 measure() 未计入的部分：box-shadow（不参与布局
    #    测量）、CSS border/margin 在某些主题下的额外像素、子像素取整误差。
    #    GTK4 的 measure() 不暴露 box-shadow 尺寸，无法精确动态计算。
    # 2. 「激进收起」档位：数值越大，收起越早（可用宽度判定越紧），
    #    代价是收起态下工具条右侧留白越多。64 ≈ 1.5 个按钮宽，窗口收窄时
    #    比精确适配提前约一个按钮开始收起，避免按钮贴边被裁。
    # 收起判定全程以本常量为唯一裕度来源，别处不得再加 ad-hoc 余量。
    _OVERFLOW_SAFETY_MARGIN = 64

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.HORIZONTAL)
        self.set_can_focus(False)
        # 关键：用自定义 layout manager 让横向自然宽度 = 0，断开 reflow 反馈环
        # （详见 _NoNaturalWidthLayout 文档）。必须在添加子部件之前设置。
        self.set_layout_manager(_NoNaturalWidthLayout())
        # 容器留白，强化"悬浮一排按钮"的视觉归属（无底板横条）。
        # 透明工具条：底色由标题栏/窗口透出，与标题栏保持同一来源、自动随
        # 窗口激活/失焦状态变化（不写死颜色），详见 style_gtk.css 中
        # headerbar 透明处理。顶部间距由 HeaderBar 底部的 6px 内边距提供，
        # 不再叠加 margin_top，避免标题栏按钮到快捷栏按钮出现 12px 空档。
        self.set_margin_bottom(6)
        self._margin_horizontal = 6
        self.set_margin_start(self._margin_horizontal)
        self.set_margin_end(self._margin_horizontal)

        self.current_popover = None # popover being processed
        self.current_page = 'main' # page being processed

        # 可见 left 按钮容器（普通 Gtk.Box，不是 FlowBox——避免 FlowBox
        # 内部布局对 children 拉伸/换行的副作用）。收起时从 left_box
        # remove 并加入 overflow menu model。
        self.left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.left_box.set_spacing(6)
        self.left_box.set_can_focus(False)

        # 右侧 4 个固定按钮容器
        self.right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.right_box.set_spacing(6)
        self.right_box.set_can_focus(False)

        # 中间弹簧：把 right_box 推到最右端（overflow 在 spacer 左侧，紧跟 left_box）
        self._spacer = Gtk.Box()
        self._spacer.set_hexpand(True)

        # Overflow button (三点) + popover (native Gtk.PopoverMenu via Gio.Menu)
        # 位置：紧跟 left_box（左半边按钮组的最右端）——因为收起的是左侧按钮，
        # 三点按钮应出现在左侧按钮群的末尾，而非整条工具栏的最右。
        self.overflow_button = Gtk.MenuButton()
        self.overflow_button.set_icon_name('view-more-symbolic')
        self.overflow_button.add_css_class('flat')
        self.overflow_button.set_tooltip_text(_('More options'))
        # 不走 shortcut_tooltips.set_tooltip 的 icon-only MenuButton：无障碍名
        # 单独补（LABEL 复用同一 tooltip 文案，§4.3 不新增 msgid）。
        self.overflow_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('More options')])
        self.overflow_button.set_visible(False)  # 宽时隐藏
        self.overflow_button.set_margin_start(6)

        self._overflow_model = Gio.Menu()
        self.overflow_button.set_menu_model(self._overflow_model)
        overflow_popover = self.overflow_button.get_popover()
        if overflow_popover is not None:
            overflow_popover.add_css_class('menu')

        # 按钮元信息：icon_name, tooltip, menu_model (仅 MenuButton 有)
        self._button_meta = {}

        # 组装：left | overflow | spacer(hexpand) | right
        # overflow 紧跟 left_box；spacer 把 right_box 推到最右端。
        self.append(self.left_box)
        self.append(self.overflow_button)
        self.append(self._spacer)
        self.append(self.right_box)

        # 创建所有 left button（10 个，顺序：先建 = 最左，后建 = 最右）
        # self.left_buttons[0] = 最左, self.left_buttons[-1] = 最右
        self.left_buttons = []
        self.insert_wizard_button()        # 0
        self.insert_document_button()      # 1
        self.insert_beamer_button()        # 2
        self.insert_bibliography_button()  # 3
        self.insert_object_button()        # 4
        self.insert_text_button()          # 5
        self.insert_math_button()          # 6
        self.insert_quotes_button()        # 7
        self.insert_bold_button()          # 8
        self.insert_italic_button()        # 9 (最右)

        # 创建所有 right button（3 个）
        # 顺序：search | build_log | more（汉堡菜单放在最右端）
        self.insert_search_button()
        self.insert_build_log_button()
        self.insert_more_button()  # F12 context menu（汉堡菜单，最右）

        # Overflow state: 0 = 全部 visible
        self._overflow_count = 0
        # 按钮自然宽度缓存。避免在 reflow 热路径中调用 measure()。
        self._button_widths = None
        # Gio.Menu 重建延迟到 idle：overflow 菜单只在用户点击三点按钮时显示，
        # 不需要在 reflow（分配阶段）同步重建（会触发 PopoverMenu items-changed
        # 信号处理，造成 threshold 切换时的卡顿）。
        self._menu_refresh_pending = False
        self._pending_overflow_buttons = []
        # 宽度缓存不预建：realize 时机可能早于样式验证（CSS 未生效时测得的
        # 按钮宽度系统性偏小，会造成少收、裁切）。首次 reflow 发生在分配阶段，
        # 那时样式必然已验证，惰性建缓存即得准确值（_ensure_width_cache）。

    # ------- continuous reflow: 父级 size 变化时自动计算 overflow -------

    def _reflow_before_allocate(self, width):
        '''同步 reflow：由 _NoNaturalWidthLayout.do_allocate 在链入
        Gtk.BoxLayout.do_allocate 之前调用。

        之前用 idle 异步 reflow 有 ~0.x 秒延迟——因为 idle (PRIORITY_HIGH_IDLE=100)
        优先级低于 motion 事件 (PRIORITY_DEFAULT=0)，连续拖拽时 idle 被事件饿死，
        直到用户停拖才执行。
        之前用 remove/append 同步 reflow 会破坏 GTK4 布局周期（structural change
        during allocate），导致后续分配不再触发。
        现在：set_visible() 不是 structural change（只设 flag），在 allocate 中
        安全；先改可见性再链入 BoxLayout 分配，同一帧按新可见性分配空间——
        零延迟、零帧丢失。'''
        target = self._compute_overflow_target(width)
        # 即使 target 未变也要重新应用可见性：文档切换时的 base-visible
        # 刷新可能已经直接把按钮设回可见，幂等返回会让溢出状态失真。
        self.set_overflow_count(target)

    def request_reflow(self):
        '''Re-run reflow with the current allocated width.

        正常 reflow 只在 shortcutsbar 分配宽度变化时触发
        （_NoNaturalWidthLayout.do_allocate）。但按钮宽度可能因内容变化而改变，
        且不会引起 shortcutsbar 分配宽度变化（_NoNaturalWidthLayout 横向返回
        0，paned 不会因此重分配）。这类情况包括：
          - update_buttons 切换 latex 专属按钮的可见性
        此时需主动触发一次 reflow，按新的按钮宽度重新计算 overflow 数量。
        失效宽度缓存（按钮可见性变了，缓存的宽度不再有效），用 idle 延迟确保
        GTK 已处理 set_visible 后的新首选宽度。'''
        self._button_widths = None
        width = self.get_width()
        if width > 1:
            GLib.idle_add(self.reflow_for_width, width)

    def _measure_width(self, widget):
        try:
            _min, nat, _b1, _b2 = widget.measure(Gtk.Orientation.HORIZONTAL, -1)
        except Exception:
            nat = 36
        return max(0, nat)

    def _ensure_width_cache(self):
        '''一次性测量所有按钮自然宽度并缓存。仅在缓存为空时执行，
        后续 reflow 直接读缓存，不再调用 measure()。'''
        if self._button_widths is not None:
            return
        cache = {}
        for btn in self.left_buttons:
            cache[id(btn)] = self._measure_width(btn)
        for btn in [self.button_search, self.button_more, self.button_build_log]:
            cache[id(btn)] = self._measure_width(btn)
        cache[id(self.overflow_button)] = self._measure_width(self.overflow_button)
        self._button_widths = cache

    def _is_base_visible(self, btn):
        '''检查按钮的"基础可见性"——由 update_buttons 设置（latex 专属按钮在非
        latex 文档时隐藏）。reflow 只在 base-visible 的按钮中决定哪些 overflow。'''
        base = getattr(btn, '_base_visible', None)
        if base is None:
            return True  # 未设置 = 始终可见（如 wizard 按钮）
        return base

    def _compute_overflow_target(self, available_width):
        '''纯计算：返回应该 overflow 的左侧按钮数量。无副作用。

        available_width 是 shortcutsbar **扣除自身 margin 后的内容宽度**
        （_NoNaturalWidthLayout.do_allocate / get_width() 的语义），因此这里
        不再扣减 margin_horizontal——重复扣减会虚增收起量且误导调参。'''
        if available_width <= 1:
            return self._overflow_count
        self._ensure_width_cache()
        cache = self._button_widths

        # 只统计 base-visible 的左侧按钮
        left_widths = []
        for btn in self.left_buttons:
            if not self._is_base_visible(btn):
                continue
            left_widths.append(cache.get(id(btn), 36))
        # 右侧按钮用 get_visible（right 按钮不会被 reflow 隐藏）
        right_widths = []
        for btn in [self.button_search, self.button_more, self.button_build_log]:
            if not btn.get_visible():
                continue
            right_widths.append(cache.get(id(btn), 36))
        overflow_nat = cache.get(id(self.overflow_button), 36)

        spacing = 6
        n_left = len(left_widths)
        n_right = len(right_widths)

        left_total = sum(left_widths) + spacing * max(0, n_left - 1)
        right_total = sum(right_widths) + spacing * max(0, n_right - 1)
        # overflow 按钮恒计入（隐藏时也占判定预算）：提前把它算进 fixed 让
        # "下一级收起"更早发生，同时保证 target==1 跳过规则不产生裁切区
        # （见循环后注释）。注意 measure() 返回值含 overflow_button 的
        # margin_start(6)，此处不再额外加间距，避免重复计费。
        fixed = right_total + overflow_nat

        # 安全余量：覆盖 measure() 未计入的 box-shadow/border/子像素取整，
        # 同时是"激进收起"档位——数值越大收起越早。详见类常量
        # _OVERFLOW_SAFETY_MARGIN 的文档。
        avail = available_width - fixed - self._OVERFLOW_SAFETY_MARGIN

        if left_total <= avail:
            target = 0
        else:
            excess = left_total - avail
            target = 0
            accumulated = 0
            for w in reversed(left_widths):
                accumulated += w + spacing
                target += 1
                if accumulated >= excess:
                    break
            target = min(target, n_left)

        # target == 1 没意义：隐藏 1 个按钮但三点按钮占同等空间，净省 0。
        # 直接显示全部按钮，跳过这个中间态。
        if target == 1:
            target = 0

        return max(0, target)

    def reflow_for_width(self, available_width):
        '''Compute target and apply. Called by request_reflow (via idle) and
        the safety net poll.'''
        target = self._compute_overflow_target(available_width)
        # 同 _reflow_before_allocate：数量相同不代表按钮可见性仍正确。
        self.set_overflow_count(target)

    # ------- overflow API -------

    def set_overflow_count(self, n):
        '''Hide the rightmost n base-visible left buttons via set_visible().
        0 = show all inline. Idempotent.

        用 set_visible() 而非 remove/append：
        - set_visible() 是 flag 设置，在分配阶段（layout manager do_allocate
          链入 BoxLayout 分配之前）安全（不改变 widget tree 结构）
        - remove/append 是 structural change，在 allocate 中会破坏 GTK4 布局周期
        - 配合先于 Gtk.BoxLayout.do_allocate 调用，同帧按新可见性分配

        用 base-visible data 区分两种隐藏来源：
        - update_buttons 设 base-visible=False（非 latex 文档隐藏 latex 专属按钮）
        - reflow 设 reflow_visible=False（宽度不够 overflow 到菜单）
        实际可见 = base_visible and reflow_visible'''
        n = max(0, min(n, len(self.left_buttons)))
        # 计算前 n 个 base-visible 按钮中应 overflow 的（从右到左）
        base_visible_indices = [i for i, btn in enumerate(self.left_buttons) if self._is_base_visible(btn)]
        overflow_count = min(n, len(base_visible_indices))
        overflow_indices = set(base_visible_indices[-overflow_count:]) if overflow_count > 0 else set()
        overflow_buttons = [self.left_buttons[i] for i in sorted(overflow_indices)]

        # 不能因 n == _overflow_count 就提前返回：update_buttons /
        # update_wizard_button 会直接 set_visible(base)，把之前被 reflow
        # 隐藏的按钮重新显示。若此时 target 仍是同一个 n，提前返回便无法
        # 恢复 overflow 可见性，启动/切文档后整排按钮会超出编辑器宽度。
        # get_visible() 比较让重复分配不产生无意义的 visibility 通知。
        for i, btn in enumerate(self.left_buttons):
            base = self._is_base_visible(btn)
            reflow_visible = i not in overflow_indices
            visible = base and reflow_visible
            if btn.get_visible() != visible:
                btn.set_visible(visible)

        # Gio.Menu 重建延迟到 idle：overflow 菜单只在用户点击时显示，不需要
        # 在分配阶段同步重建。连续拖拽时 target 可能快速变化
        # （0→2→3），_menu_refresh_pending 确保只重建一次（用最终状态）。
        # 数量相同但被收纳的按钮集合变化时（如 latex 可见性切换）也要刷新。
        if overflow_buttons != self._pending_overflow_buttons:
            self._pending_overflow_buttons = overflow_buttons
            if not self._menu_refresh_pending:
                self._menu_refresh_pending = True
                GLib.idle_add(self._deferred_refresh_overflow_list)

        self._overflow_count = n
        overflow_visible = n > 0
        if self.overflow_button.get_visible() != overflow_visible:
            self.overflow_button.set_visible(overflow_visible)

    def _deferred_refresh_overflow_list(self):
        self._menu_refresh_pending = False
        buttons = self._pending_overflow_buttons
        self._overflow_model.remove_all()
        for btn in buttons:
            meta = self._button_meta.get(id(btn))
            if meta is None:
                continue
            icon_name = meta['icon_name']
            # label 独立存储，不依赖 tooltip 格式（tooltip 可能含快捷键后缀
            # 如 "Bold (Ctrl+B)"，旧代码用 split(' (') 解析，对 tooltip 中
            # 含其他括号的按钮如 "Beamer (Presentation)" 会错误截断）。
            label = meta.get('label', meta['tooltip'])
            menu_model = meta.get('menu_model')
            if menu_model is not None:
                self._overflow_model.append_submenu(label, menu_model)
            else:
                item = Gio.MenuItem.new(label, meta.get('action_name'))
                target = meta.get('action_target')
                if target is not None:
                    item.set_action_and_target_value(meta['action_name'], target)
                if icon_name:
                    item.set_icon(Gio.ThemedIcon.new(icon_name))
                self._overflow_model.append_item(item)
        return False

    # ------- left button construction helpers -------

    def _add_left_button(self, button):
        '''Append a new left button to left_box and record it in left_buttons.'''
        self.left_box.append(button)
        self.left_buttons.append(button)

    def insert_wizard_button(self):
        self.wizard_button = Gtk.Button()
        self.wizard_button.set_icon_name('own-wizard-symbolic')
        self.wizard_button.add_css_class('flat')
        self.wizard_button.set_action_name('win.show-document-wizard')
        shortcut_tooltips.set_tooltip(self.wizard_button, _('Create a template document'))
        self._button_meta[id(self.wizard_button)] = {
            'icon_name': 'own-wizard-symbolic',
            'label': _('New Document'),
            'tooltip': _('Create a template document'),
            'menu_model': None,
            'action_name': 'win.show-document-wizard',
            'action_target': None,
        }

        self._add_left_button(self.wizard_button)

    def insert_document_button(self):
        self.document_button = Gtk.MenuButton()
        self.document_button.set_icon_name('text-x-generic-symbolic')
        self.document_button.set_tooltip_text(_('Document'))
        self._setup_menu_button(self.document_button, DocumentMenu())
        shortcut_tooltips.set_tooltip(self.document_button, _('Document'))
        self._add_left_button(self.document_button)

    def rebuild_document_menu(self, document=None):
        '''重建文档菜单模型。

        菜单里"当前引擎 / 来源"是构建模型那一刻的快照（Gio.Menu 不会跟随
        之后的数据变化），而生效引擎取决于活动文档、全局偏好和文档开头
        的 `% !TEX program` 注释——都可能在菜单关闭期间变化，所以每次
        展开前重建一次。
        '''
        build_system = getattr(document, 'build_system', None) if document else None
        interpreter_info = None
        if build_system is not None:
            interpreter_info = build_system.describe_interpreter()
        self._setup_menu_button(self.document_button,
                                DocumentMenu(interpreter_info=interpreter_info))
        # overflow 菜单里存的是同一模型的副本，需要一并刷新，否则从 overflow
        # 打开的子菜单还会显示旧标题。
        if (self.document_button in self._pending_overflow_buttons
                and not self._menu_refresh_pending):
            self._menu_refresh_pending = True
            GLib.idle_add(self._deferred_refresh_overflow_list)

    def insert_beamer_button(self):
        self.beamer_button = Gtk.MenuButton()
        self.beamer_button.set_icon_name('x-office-presentation-symbolic')
        self.beamer_button.set_tooltip_text(_('Beamer'))
        self._setup_menu_button(self.beamer_button, BeamerMenu())
        shortcut_tooltips.set_tooltip(self.beamer_button, _('Beamer'))
        self._add_left_button(self.beamer_button)

    def insert_bibliography_button(self):
        self.bibliography_button = Gtk.MenuButton()
        self.bibliography_button.set_icon_name('library-symbolic')
        self.bibliography_button.set_tooltip_text(_('Bibliography'))
        self._setup_menu_button(self.bibliography_button, BibliographyMenu())
        shortcut_tooltips.set_tooltip(self.bibliography_button, _('Bibliography'))
        self._add_left_button(self.bibliography_button)

    def insert_text_button(self):
        self.text_button = Gtk.MenuButton()
        self.text_button.set_icon_name('format-text-rich-symbolic')
        self.text_button.set_tooltip_text(_('Text'))
        self._setup_menu_button(self.text_button, TextMenu())
        shortcut_tooltips.set_tooltip(self.text_button, _('Text'))
        self._add_left_button(self.text_button)

    def insert_quotes_button(self):
        self.quotes_button = Gtk.MenuButton()
        self.quotes_button.set_icon_name('own-quotes-symbolic')
        # 先给纯文本 tooltip 供 _setup_menu_button 提取 label，再注册动态 tooltip
        self.quotes_button.set_tooltip_text(_('Quotes'))
        self._setup_menu_button(self.quotes_button, QuotesMenu())
        shortcut_tooltips.set_tooltip(self.quotes_button, _('Quotes'), 'quotation_marks')
        self._add_left_button(self.quotes_button)

    def insert_math_button(self):
        self.math_button = Gtk.MenuButton()
        self.math_button.set_icon_name('own-math-menu-symbolic')
        self.math_button.set_tooltip_text(_('Math'))
        self._setup_menu_button(self.math_button, MathMenu())
        shortcut_tooltips.set_tooltip(self.math_button, _('Math'))
        self._add_left_button(self.math_button)

    def insert_object_button(self):
        self.object_button = Gtk.MenuButton()
        self.object_button.set_icon_name('insert-object-symbolic')
        self.object_button.set_tooltip_text(_('Objects'))
        self._setup_menu_button(self.object_button, ObjectMenu())
        shortcut_tooltips.set_tooltip(self.object_button, _('Objects'))
        self._add_left_button(self.object_button)

    def insert_bold_button(self):
        self.bold_button = Gtk.Button()
        self.bold_button.set_icon_name('format-text-bold-symbolic')
        self.bold_button.add_css_class('flat')
        self.bold_button.set_action_name('win.insert-before-after')
        self.bold_button.set_action_target_value(GLib.Variant('as', ['\\textbf{', '}']))
        shortcut_tooltips.set_tooltip(self.bold_button, _('Bold'), 'bold')
        self._button_meta[id(self.bold_button)] = {
            'icon_name': 'format-text-bold-symbolic',
            'label': _('Bold'),
            'tooltip': _('Bold'),
            'menu_model': None,
            'action_name': 'win.insert-before-after',
            'action_target': GLib.Variant('as', ['\\textbf{', '}']),
        }
        self._add_left_button(self.bold_button)

    def insert_italic_button(self):
        self.italic_button = Gtk.Button()
        self.italic_button.set_icon_name('format-text-italic-symbolic')
        self.italic_button.add_css_class('flat')
        self.italic_button.set_action_name('win.insert-before-after')
        self.italic_button.set_action_target_value(GLib.Variant('as', ['\\textit{', '}']))
        shortcut_tooltips.set_tooltip(self.italic_button, _('Italic'), 'italic')
        self._button_meta[id(self.italic_button)] = {
            'icon_name': 'format-text-italic-symbolic',
            'label': _('Italic'),
            'tooltip': _('Italic'),
            'menu_model': None,
            'action_name': 'win.insert-before-after',
            'action_target': GLib.Variant('as', ['\\textit{', '}']),
        }
        self._add_left_button(self.italic_button)

    # ------- right button construction helpers -------

    def _add_right_button(self, button):
        self.right_box.append(button)

    def insert_search_button(self):
        self.button_search = Gtk.ToggleButton()
        # 合并 Find / Find and Replace 为一个入口：图标和 tooltip 都表达"两者皆有"。
        self.button_search.set_icon_name('edit-find-replace-symbolic')
        self.button_search.add_css_class('flat')
        shortcut_tooltips.set_tooltip(self.button_search, _('Find and Replace'), 'find')
        self._add_right_button(self.button_search)

    def insert_more_button(self):
        self.button_more = Gtk.MenuButton()
        self.button_more.set_icon_name('view-more-symbolic')
        self.button_more.add_css_class('flat')
        self.button_more.set_popover(PopoverManager.create_popover('context_menu').view)
        shortcut_tooltips.set_tooltip(self.button_more, _('Context Menu'), 'context_menu')
        self._add_right_button(self.button_more)

    def insert_build_log_button(self):
        self.button_build_log = Gtk.ToggleButton()
        self.button_build_log.set_icon_name('build-log-symbolic')
        self.button_build_log.add_css_class('flat')
        shortcut_tooltips.set_tooltip(self.button_build_log, _('Build log'), 'build_log')
        self._add_right_button(self.button_build_log)

    def _setup_menu_button(self, button, menu_builder):
        '''Wire a Gio.Menu model to a Gtk.MenuButton and add the standard
        .menu CSS class to the auto-created Gtk.PopoverMenu — identical to
        how the hamburger menu is set up.'''
        button.add_css_class('flat')
        menu_builder.finalize()
        button.set_menu_model(menu_builder.model)
        popover = button.get_popover()
        if popover is not None:
            popover.add_css_class('menu')
        tooltip = button.get_tooltip_text() or ''
        self._button_meta[id(button)] = {
            'icon_name': button.get_icon_name(),
            # menu button 的 tooltip 不含快捷键后缀，直接用作 label。
            'label': tooltip,
            'tooltip': tooltip,
            'menu_model': menu_builder.model,
        }
