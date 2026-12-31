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
from gi.repository import GObject
from gi.repository import Gio
from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import a11y
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.popovers.shortcutsbar.document_menu import DocumentMenu
from setzer.popovers.shortcutsbar.beamer_menu import BeamerMenu
from setzer.popovers.shortcutsbar.bibliography_menu import BibliographyMenu
from setzer.popovers.shortcutsbar.cross_reference_menu import CrossReferenceMenu
from setzer.popovers.shortcutsbar.list_menu import ListMenu
from setzer.popovers.shortcutsbar.text_menu import TextMenu
from setzer.popovers.shortcutsbar.quotes_menu import QuotesMenu
from setzer.popovers.shortcutsbar.math_menu import MathMenu
from setzer.popovers.shortcutsbar.object_menu import ObjectMenu
from setzer.popovers.shortcutsbar.sectioning_menu import SectioningMenu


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
    '''Icon bar above the editor.

    结构：主栏 11 个高频写作动作（分四组，组间一条短竖线），紧跟其后的「更多」，再往右（弹簧推到
    最右端）是「查找 / 构建日志」。

    设计口径（2026-12 重设计，取代早先的「10 个平铺插入按钮」）：
    - 只放写作时每分钟都在按的动作。凡是别处已有入口的（新建文档向导在
      汉堡菜单《Use a Template…》）、或与右键菜单完全重复的（原最右
      「更多」按钮弹的就是 context_menu 同一份 Gio.Menu），一律不上栏。
    - 低频插入（Document / Beamer / Text / Math / Quotes）收进「更多」的
      第二个 section。**不删除功能，只降级入口**。
    - 窄窗溢出与低频入口共用同一个「更多」按钮：`_overflow_model` 作第一
      section 动态收纳被挤掉的左侧按钮，`_static_model` 作第二 section 装
      低频子菜单。
    - 「更多」的位置紧跟左侧按钮组右端，而不是整条工具栏最右：三点按钮
      是「这一组放不下的东西在这儿」，GNOME 惯例就是跟在被收起的那一组
      末尾，视线不用横跨整条栏；最右端留给查找 / 构建日志这类视图开关。
      早先左侧另有一个三点按钮，窄窗时会出现两个相同图标，那个已经删掉。

    Overflow 沿用 GNOME Builder / Text Editor 的连续 reflow 口径：窗口变窄
    时把最右侧的左侧按钮从栏上隐藏、挪进菜单，`set_overflow_count(n)` 做
    这件事；n=0 表示全部内联。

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

    # Space beside the line between two groups, on top of the spacing of the
    # buttons, and above and below it, which keeps the line short.
    _SEPARATOR_MARGIN_X = 3
    _SEPARATOR_MARGIN_Y = 8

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
        self.set_margin_bottom(UIZoomManager.scale_px(6))
        self._margin_horizontal = UIZoomManager.scale_px(6)
        self.set_margin_start(self._margin_horizontal)
        self.set_margin_end(self._margin_horizontal)

        self.current_popover = None # popover being processed
        self.current_page = 'main' # page being processed

        # 可见 left 按钮容器（普通 Gtk.Box，不是 FlowBox——避免 FlowBox
        # 内部布局对 children 拉伸/换行的副作用）。窄窗收起时用
        # set_visible(False) 藏起按钮，并把同名条目写进更多菜单。
        self.left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.left_box.set_spacing(UIZoomManager.scale_px(6))
        self.left_box.set_can_focus(False)

        # 右侧固定按钮容器（查找 / 构建日志）。「更多」不在这一组：它紧跟
        # 左侧按钮组，见下方组装顺序。
        self.right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.right_box.set_spacing(UIZoomManager.scale_px(6))
        self.right_box.set_can_focus(False)

        # 中间弹簧：把 right_box 推到最右端
        self._spacer = Gtk.Box()
        self._spacer.set_hexpand(True)

        # 「更多」菜单的两段模型。
        # 第一段 _overflow_model：窄窗时被挤掉的左侧按钮（reflow 动态重建）。
        # 第二段 _static_model：低频插入子菜单（文档切换 / 解释器变更时重建）。
        # 两段每次重建都换成全新的 Gio.Menu，再由 _refresh_more_menu_model()
        # 换掉按钮上的整棵模型与 popover：Gtk.PopoverMenu 用 GtkStack 承载
        # 嵌套子菜单，页面名即菜单标签，原地重填不会递归销毁旧子菜单页面，
        # 会持续报 "duplicate child name in GtkStack" 并残留旧页面（GTK 已知
        # 问题）。菜单开着时换模型会把 popover 拆掉、按钮停在按下态，因此
        # 刷新会推迟到 popover 关闭后执行。
        self._overflow_model = Gio.Menu()
        self._static_model = Gio.Menu()
        self._more_model = Gio.Menu()
        self._more_model.append_section(None, self._overflow_model)
        self._more_model.append_section(None, self._static_model)
        self._more_menu_refresh_pending = False
        # 菜单模型重建（含 5 个嵌套子菜单的整棵 PopoverMenu）非常昂贵；
        # 只有用户真正展开（或初始化尚未映射）时才应用到按钮上。侧栏动画
        # 会持续改变快捷栏宽度、触发 overflow 集合变化，不能因此同步重建。
        self._more_menu_dirty = False

        # 按钮元信息：icon_name, tooltip, menu_model (仅 MenuButton 有)
        self._button_meta = {}

        # 组装：left | more | spacer(hexpand) | right
        # 「更多」紧跟左侧按钮组：它是「这组放不下的都在这儿」，位置就该贴
        # 着被收起的那一组末尾（GNOME Builder / Text Editor 同款排布）。
        # 放在整条栏最右会和右侧的查找 / 构建日志混成一组，语义上是两件事。
        self.append(self.left_box)
        self.insert_more_button()
        self.append(self._spacer)
        self.append(self.right_box)

        # The buttons in groups, first = leftmost. A narrow window hides them
        # from the right, so the last group holds what also has a dialog or
        # completion.
        self.left_buttons = []
        # First button of a group -> the line in front of it.
        self.group_separators = {}
        self.insert_bold_button()
        self.insert_italic_button()
        self.insert_comment_button()

        self.insert_math_inline_button()
        self.insert_symbols_button()

        self.insert_sectioning_button()
        self.insert_list_button()

        self.insert_crossref_button()
        self.insert_bibliography_button()
        self.insert_image_button()
        self.insert_table_button()

        for button in (self.math_inline_button, self.sectioning_button,
                       self.crossref_button):
            self._add_group_separator(button)

        # 创建所有 right button（2 个）
        # 顺序：search | build_log（都靠弹簧推到最右端）
        self.insert_search_button()
        self.insert_build_log_button()
        # 先按「无活动文档」建一次低频段，保证菜单在控制器挂上来之前也不是空的；
        # 打开文档 / 切文档 / 换解释器时由控制器重建。
        self.rebuild_static_more_menu()

        # Overflow state: 0 = 全部 visible
        self._overflow_count = 0
        # 按钮自然宽度缓存。避免在 reflow 热路径中调用 measure()。
        self._button_widths = None
        # Gio.Menu 重建延迟到 idle：更多菜单只在用户点击时显示，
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
            nat = UIZoomManager.scale_px(36)
        return max(0, nat)

    def _ensure_width_cache(self):
        '''一次性测量所有按钮自然宽度并缓存。仅在缓存为空时执行，
        后续 reflow 直接读缓存，不再调用 measure()。'''
        if self._button_widths is not None:
            return
        cache = {}
        for btn in self.left_buttons:
            cache[id(btn)] = self._measure_width(btn)
            # The line in front of a group comes and goes with its first
            # button, so its room counts as part of that button.
            separator = self.group_separators.get(btn)
            if separator is not None:
                cache[id(btn)] += (self._measure_width(separator)
                                   + UIZoomManager.scale_px(6))
        # 「更多」+ 右组（查找 / 构建日志）：都是固定项，不参与收起。
        for btn in [self.button_more, self.button_search, self.button_build_log]:
            cache[id(btn)] = self._measure_width(btn)
        self._button_widths = cache

    def _is_base_visible(self, btn):
        '''检查按钮的"基础可见性"——由 update_buttons 设置（latex 专属按钮在非
        latex 文档时隐藏）。reflow 只在 base-visible 的按钮中决定哪些 overflow。'''
        base = getattr(btn, '_base_visible', None)
        if base is None:
            return True  # 未设置 = 始终可见（「更多」与右侧固定按钮）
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
        fallback_width = UIZoomManager.scale_px(36)
        spacing = UIZoomManager.scale_px(6)
        left_widths = []
        for btn in self.left_buttons:
            if not self._is_base_visible(btn):
                continue
            left_widths.append(cache.get(id(btn), fallback_width))
        # 右侧按钮用 get_visible（right 按钮不会被 reflow 隐藏）
        right_widths = []
        for btn in [self.button_search, self.button_build_log]:
            if not btn.get_visible():
                continue
            right_widths.append(cache.get(id(btn), fallback_width))
        # 「更多」紧贴左组右端、恒显（只有非 latex 文档时整体隐藏，那时左组
        # 也已全空），不参与收起，宽度计入 fixed。
        more_width = 0
        if self.button_more.get_visible():
            more_width = cache.get(id(self.button_more), fallback_width)

        n_left = len(left_widths)
        n_right = len(right_widths)

        left_total = sum(left_widths) + spacing * max(0, n_left - 1)
        right_total = sum(right_widths) + spacing * max(0, n_right - 1)
        # fixed = 右组 + 「更多」（含其 margin_start，measure 已计入）。
        # 左组与「更多」之间的间距由该 margin 承担，故不再额外加 spacing。
        fixed = right_total + more_width

        # 安全余量：覆盖 measure() 未计入的 box-shadow/border/子像素取整，
        # 同时是"激进收起"档位——数值越大收起越早。详见类常量
        # _OVERFLOW_SAFETY_MARGIN 的文档。
        avail = (available_width - fixed
                 - UIZoomManager.scale_px(self._OVERFLOW_SAFETY_MARGIN))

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

        # target == 1 是有效的「最小收起」：更多按钮恒显示（已计入 fixed），
        # 不因收起而出现，因此只藏 1 个按钮就真的省下了一个按钮宽。早先跳过
        # 该中间态，是因为当时的三点按钮只在收起时出现，藏 1 个再加一个三点
        # 净省 0。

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

        # 不能因 n == _overflow_count 就提前返回：update_buttons 会直接
        # set_visible(base)，把之前被 reflow 隐藏的按钮重新显示。若此时
        # target 仍是同一个 n，提前返回便无法恢复 overflow 可见性，启动/
        # 切文档后整排按钮会超出编辑器宽度。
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

    def _deferred_refresh_overflow_list(self):
        self._menu_refresh_pending = False
        buttons = self._pending_overflow_buttons
        overflow_model = Gio.Menu()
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
                overflow_model.append_submenu(label, menu_model)
            else:
                item = Gio.MenuItem.new(label, meta.get('action_name'))
                target = meta.get('action_target')
                if target is not None:
                    item.set_action_and_target_value(meta['action_name'], target)
                if icon_name:
                    item.set_icon(Gio.ThemedIcon.new(icon_name))
                overflow_model.append_item(item)
        self._overflow_model = overflow_model
        self._refresh_more_menu_model()
        return False

    # ------- left button construction helpers -------

    def _add_left_button(self, button):
        '''Append a new left button to left_box and record it in left_buttons.'''
        self.left_box.append(button)
        self.left_buttons.append(button)

    def _add_group_separator(self, button):
        '''A short line in front of the first button of a group.

        A narrow window hides the buttons from the right, so the first one is
        the last of its group to go, and the line goes with it.
        '''
        separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        separator.set_margin_start(UIZoomManager.scale_px(self._SEPARATOR_MARGIN_X))
        separator.set_margin_end(UIZoomManager.scale_px(self._SEPARATOR_MARGIN_X))
        separator.set_margin_top(UIZoomManager.scale_px(self._SEPARATOR_MARGIN_Y))
        separator.set_margin_bottom(UIZoomManager.scale_px(self._SEPARATOR_MARGIN_Y))
        self.left_box.insert_child_after(separator, button.get_prev_sibling())
        button.bind_property('visible', separator, 'visible',
                             GObject.BindingFlags.SYNC_CREATE)
        self.group_separators[button] = separator

    def _create_action_button(self, icon_name, label, action_name,
                              target=None, tooltip_key=None):
        '''平铺图标按钮 + `win.*` 动作（点一下就插入）的标准构造。

        tooltip_key 传 keyboard_shortcuts 的动作名，tooltip 里才会带出当前
        键位并在改键后跟随（§4.5）；无障碍名复用同一文案（§4.3，不新增
        msgid）。'''
        button = Gtk.Button()
        button.set_icon_name(icon_name)
        button.add_css_class('flat')
        button.set_action_name(action_name)
        if target is not None:
            button.set_action_target_value(target)
        if tooltip_key is None:
            shortcut_tooltips.set_tooltip(button, label)
        else:
            shortcut_tooltips.set_tooltip(button, label, tooltip_key)
        a11y.label_widget(button, label)
        self._button_meta[id(button)] = {
            'icon_name': icon_name,
            'label': label,
            'tooltip': label,
            'menu_model': None,
            'action_name': action_name,
            'action_target': target,
        }
        return button

    def _create_menu_button(self, icon_name, label, builder):
        '''下拉按钮 + Gio.Menu 子菜单（插入命令集合）的标准构造。'''
        button = Gtk.MenuButton()
        button.set_icon_name(icon_name)
        # 先给纯文本 tooltip：_setup_menu_button 从它取菜单/溢出项里的 label。
        button.set_tooltip_text(label)
        self._setup_menu_button(button, builder)
        shortcut_tooltips.set_tooltip(button, label)
        a11y.label_widget(button, label)
        return button

    def insert_bold_button(self):
        self.bold_button = self._create_action_button(
            'format-text-bold-symbolic', _('Bold'), 'win.insert-before-after',
            GLib.Variant('as', ['\\textbf{', '}']), 'bold')
        self._add_left_button(self.bold_button)

    def insert_italic_button(self):
        self.italic_button = self._create_action_button(
            'format-text-italic-symbolic', _('Italic'), 'win.insert-before-after',
            GLib.Variant('as', ['\\textit{', '}']), 'italic')
        self._add_left_button(self.italic_button)

    def insert_math_inline_button(self):
        '''行内公式 `$ … $`。

        原先是 Math 下拉的第一项（两次点击），而它是 LaTeX 写作里出现频率
        最高的插入，提到一级按钮；Math 下拉本身降级进「更多」。
        图标沿用 own-math-menu-symbolic（π）。label 复用既有 msgid
        「Inline Math Section」（MathMenu 里的同一动作），不新增翻译条目。
        '''
        self.math_inline_button = self._create_action_button(
            'own-math-menu-symbolic', _('Inline Math Section'),
            'win.insert-before-after', GLib.Variant('as', ['$ ', ' $']),
            'inline_math')
        self._add_left_button(self.math_inline_button)

    def insert_comment_button(self):
        '''注释切换。图标用 eye-crossed：语义是「让这段不参与编译」，
        比 comment-symbolic（对话气泡，更像批注/评论）准确——后者仍留给
        侧栏批注面板，免得两处入口撞同一个图标。'''
        self.comment_button = self._create_action_button(
            'eye-crossed-symbolic', _('Toggle Comment'), 'win.toggle-comment',
            tooltip_key='toggle_comment')
        self._add_left_button(self.comment_button)

    def insert_sectioning_button(self):
        self.sectioning_button = self._create_menu_button(
            # The icon of the outline; the list icons are for lists.
            'catlog-symbolic', _('Sectioning'), SectioningMenu())
        self._add_left_button(self.sectioning_button)

    def insert_list_button(self):
        self.list_button = self._create_menu_button(
            'view-list-bullet-symbolic', _('List Environments'), ListMenu())
        self._add_left_button(self.list_button)

    def insert_crossref_button(self):
        '''交叉引用。图标用 interlinked-rectangles：`\\label` / `\\ref` 就是
        「两个互相指向的锚点」，比 tag-symbolic（单个标签牌，且侧栏「标签」
        页已在用）更能说明是「引用关系」。'''
        self.crossref_button = self._create_menu_button(
            'interlinked-rectangles-symbolic', _('Cross References'),
            CrossReferenceMenu())
        self._add_left_button(self.crossref_button)

    def insert_bibliography_button(self):
        self.bibliography_button = self._create_menu_button(
            'library-symbolic', _('Bibliography'), BibliographyMenu())
        self._add_left_button(self.bibliography_button)

    def insert_image_button(self):
        self.image_button = self._create_action_button(
            'image-x-generic-symbolic', _('Insert Image'), 'win.insert-image-dialog')
        self._add_left_button(self.image_button)

    def insert_table_button(self):
        self.table_button = self._create_action_button(
            'view-grid-symbolic', _('Insert Table'), 'win.insert-table-dialog',
            tooltip_key='insert_table_dialog')
        self._add_left_button(self.table_button)

    def insert_symbols_button(self):
        self.symbols_button = self._create_action_button(
            'emoji-symbols-symbolic', _('Symbols'), 'win.show-symbols',
            tooltip_key='symbols')
        self._add_left_button(self.symbols_button)

    def rebuild_static_more_menu(self, document=None, is_beamer=True):
        '''重建「更多」的第二段：低频插入子菜单。

        为什么不在展开时重建：Gio.Menu 模型是构建那一刻的快照，菜单里的
        「当前解释器」会随活动文档变化，所以确实需要重建。但旧实现把它挂在
        按钮的 notify::active（popover 已打开）里 set_menu_model，替换掉正在
        被 popover 使用的模型 → popover 被拆、按钮却停在按下态，表现为
        「点了没反应」。现在改成事件驱动：文档切换、解释器变更时重建，
        打开菜单只读模型。

        整段换成全新的 Gio.Menu 而非 remove_all() 原地重填：嵌套子菜单的
        GtkStack 页面不会被递归销毁，原地重填会重复添加同名页面（见 __init__
        中的说明）。
        '''
        build_system = getattr(document, 'build_system', None) if document else None
        interpreter_info = None
        interpreter_fallback = None
        if build_system is not None:
            interpreter_info = build_system.describe_interpreter()
            interpreter_fallback = build_system.describe_interpreter_fallback()

        self._static_model = Gio.Menu()
        # 非 LaTeX 文档（Typst / BibTeX）没有这些插入的语义：塞进去只会把
        # \begin{...} 之类的命令写进别的格式里。此时静态段留空，控制器同时
        # 把「更多」按钮隐藏（update_buttons），栏上只剩查找与构建日志。
        if document is None or document.is_latex_document():
            builders = [(_('Document'), DocumentMenu(
                interpreter_info=interpreter_info,
                interpreter_fallback=interpreter_fallback))]
            # beamer 片段只对 \documentclass{beamer} 的文档有意义（issue #10）；
            # 判定不到文档类时调用方保守传 True，宁可多显示不误藏。
            if is_beamer:
                builders.append((_('Beamer'), BeamerMenu()))
            builders.extend((
                (_('Objects'), ObjectMenu()),
                (_('Text'), TextMenu()),
                (_('Math'), MathMenu()),
                (_('Quotes'), QuotesMenu()),
            ))
            for label, builder in builders:
                builder.finalize()
                self._static_model.append_submenu(label, builder.model)
        self._refresh_more_menu_model()

    def _refresh_more_menu_model(self):
        '''用新的 overflow / static 段重组「更多」模型并换掉 popover。

        运行期只更新轻量的 Gio.Menu 并标记 dirty；真正昂贵的
        PopoverMenu（含嵌套子菜单页面）重建推迟到用户展开菜单，或在
        初始化尚未映射时立即完成，保证首帧菜单模型可断言且可用。'''
        self._more_model = Gio.Menu()
        self._more_model.append_section(None, self._overflow_model)
        self._more_model.append_section(None, self._static_model)
        self._more_menu_dirty = True

        popover = self.button_more.get_popover()
        if popover is not None and popover.get_visible():
            # 菜单开着时换模型会让 popover 被拆、按钮停在按下态（历史坑位）。
            self._more_menu_refresh_pending = True
            return
        if not self.button_more.get_mapped():
            # 尚未映射（初始化/测试）：立即建立菜单，保持可预期。
            self._apply_more_menu_model()

    def _on_more_popup_create(self, *_args):
        '''Gtk.MenuButton 展开前回调：把最新模型应用到新的 PopoverMenu。'''
        if self._more_menu_dirty or self._more_menu_refresh_pending:
            self._apply_more_menu_model()

    def _apply_more_menu_model(self):
        self._more_menu_refresh_pending = False
        self._more_menu_dirty = False
        # 先销毁旧 popover 再设置新模型：让 Gtk.PopoverMenu 连同其嵌套
        # 子菜单页面一起重建，避免旧页面残留。
        self.button_more.set_popover(None)
        self.button_more.set_menu_model(self._more_model)
        popover = self.button_more.get_popover()
        if popover is not None:
            popover.add_css_class('menu')
            popover.connect('closed', self._on_more_popover_closed)
        return False

    def _on_more_popover_closed(self, popover):
        # 菜单开着期间模型被标记 dirty 时，关闭后无需重建；下次展开前
        # 由 _on_more_popup_create 一次性应用最新模型。
        self._more_menu_refresh_pending = False

    # ------- right button construction helpers -------

    def _add_right_button(self, button):
        self.right_box.append(button)

    def insert_search_button(self):
        self.button_search = Gtk.ToggleButton()
        # One button for Find and for Find and Replace; the tooltip names both.
        self.button_search.set_icon_name('edit-find-symbolic')
        self.button_search.add_css_class('flat')
        shortcut_tooltips.set_tooltip(self.button_search, _('Find and Replace'), 'find')
        self._add_right_button(self.button_search)

    def insert_more_button(self):
        '''左侧按钮组右端的「更多」：窄窗收起的按钮 + 低频插入子菜单。

        早先这里是第二个「更多」按钮，绑的是 context_menu popover——和编辑器
        右键菜单共用同一份 Gio.Menu，等于把右键菜单抄了一份到工具栏上。现在
        F8 的右键菜单改走 context_menu 自己的锚点（shortcutsbar_anchor），
        这个按钮专职做「主栏放不下的东西都在这儿」。

        位置紧跟 left_box 之后（而不是 right_box）：三点按钮紧邻被收起的那
        一组按钮，视线不用横跨整条工具栏；right_box 只留视图开关。
        '''
        self.button_more = Gtk.MenuButton()
        self.button_more.set_icon_name('view-more-symbolic')
        self.button_more.add_css_class('flat')
        # 展开时才把最新模型同步到 PopoverMenu：重排 overflow 只更新
        # Gio.Menu 数据，不立刻重建整棵弹出菜单。
        self.button_more.set_create_popup_func(self._on_more_popup_create)
        self.button_more.set_menu_model(self._more_model)
        shortcut_tooltips.set_tooltip(self.button_more, _('More Options'))
        a11y.label_widget(self.button_more, _('More Options'))
        popover = self.button_more.get_popover()
        if popover is not None:
            popover.add_css_class('menu')
        # left_box 内部是 6px spacing；它是独立子部件，与 left_box 之间没有
        # 间距可继承，显式补一个 margin_start，视觉上等同组内间距。
        self.button_more.set_margin_start(UIZoomManager.scale_px(6))
        self.append(self.button_more)

    def insert_build_log_button(self):
        self.button_build_log = Gtk.ToggleButton()
        self.button_build_log.set_icon_name('build-log-symbolic')
        self.button_build_log.add_css_class('flat')
        shortcut_tooltips.set_tooltip(self.button_build_log, _('Build Log'), 'build_log')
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
