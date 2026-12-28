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
from gi.repository import Adw, GLib, Gtk

from setzer.helpers import a11y
from setzer.helpers import animation_prefs


# 侧栏各页的互斥切换档位：(面板名, 图标, 无障碍名/提示)。
# 面板名同时用作 Gtk.Stack 的子页名与 ToggleGroup 的档位名。
#
# 前四档提示文字经 _(label) 运行时查表翻译：msgid 与「偏好设置 → 快捷键」页里的
# 同名条目共用（page_shortcuts.py 中有字面量 _() 调用，xgettext 据此提取）。
# Collaboration 是新面板名，在下方 build 时显式 _() 提取。
PANEL_SWITCH_OPTIONS = (
    ('document_structure', 'view-list-symbolic', 'Document Structure'),
    ('symbols', 'emoji-symbols-symbolic', 'Symbols'),
    ('git', 'xsi-git-symbolic', 'Git'),
    ('ai_agent', 'ai-slop-symbolic', 'AI Agent'),
    ('collaboration', 'connected-dots-symbolic', 'Collaboration'),
)


def _panel_switch_tooltip(name, label):
    if name == 'collaboration':
        return _('Collaboration')
    return _(label)


def build_panel_switch_group():
    '''构建侧栏面板切换器（libadwaita「Group with Icons」分段控件）。

    图标档位 + 当前档高亮，取代原先「单个按钮、图标显示目标面板」的写法：
    两个面板同时可见、单击直达，也省掉了切换时改写按钮图标的逻辑。
    两页工具栏各放一个实例，它们由 Sidebar.set_visible_child_name() 统一同步。
    '''
    group = Adw.ToggleGroup()
    # 不加 .flat：保留分段控件自带的底槽（.flat 会移除该背景，把它变成一排
    # 独立按钮）。底槽让两档的归属关系一眼可辨，与旁边 .flat 的导航/查找按钮
    # 也形成层次区分。
    group.set_valign(Gtk.Align.CENTER)
    group.set_homogeneous(True)
    for name, icon_name, label in PANEL_SWITCH_OPTIONS:
        group.add(Adw.Toggle(name=name, icon_name=icon_name,
                             tooltip=_panel_switch_tooltip(name, label)))
    # Adw.Toggle 是 model（没有 update_property），无障碍名要落到
    # ToggleGroup 内部生成的按钮子件上。
    a11y.label_toggle_group(group)
    return group


class Sidebar(Gtk.Box):

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)

        self.stack = Gtk.Stack()
        # 关闭横向齐宽：隐藏一级页内容的最小宽度不再把当前可见页的左栏撑大。
        self.stack.set_hhomogeneous(False)
        self.stack.set_vexpand(True)
        animation_prefs.set_transition(
            self.stack, Gtk.StackTransitionType.CROSSFADE, 200)
        self.append(self.stack)

        # 面板名 -> 该页工具栏上的切换器。两个切换器互为镜像，权威状态是
        # Gtk.Stack 的可见子页（而非某个本地布尔），避免快捷键 / 会话恢复等
        # 旁路切换后出现图标与实际显示不一致。
        self.switch_groups = dict()
        self._syncing_switch = False

        # 各页顶部工具栏（含第二行子视图/分类行），供 measure_minimum_width()
        # 推导左栏宽度下限。
        self.toolbars = list()
        self._page_toolbars = dict()
        self._adaptive_width_idle = None

    def register_switch_group(self, name, group):
        '''登记某页工具栏上的面板切换器（见 build_panel_switch_group）。

        登记时立即对齐一次当前可见页，这样即使注册晚于首次
        set_visible_child_name()（例如会话恢复先拨了页），高亮也不会停在
        默认档位上。'''
        self.switch_groups[name] = group
        self._set_group_active(group, self.stack.get_visible_child_name())

    def set_visible_child_name(self, name):
        self.stack.set_visible_child_name(name)
        self._sync_switch_groups(name)
        self._schedule_adaptive_widths()

    def _set_group_active(self, group, name):
        '''把单个切换器拨到 name；name 不是本组档位时保持原状。

        Adw.ToggleGroup.set_active_name() 对未知名字会打 CRITICAL 并拒绝赋值，
        故先确认档位存在（侧栏将来若加第三个页面，未同步登记的组不会刷警告）。'''
        if name is not None and group.get_toggle_by_name(name) is not None:
            group.set_active_name(name)

    def _sync_switch_groups(self, name):
        '''把各页工具栏上的切换器拨到当前可见面板。

        重入保护：set_active_name() 会发射 notify::active，控制器据此回调
        set_visible_child_name()；不拦就会来回递归。'''
        self._syncing_switch = True
        try:
            for group in self.switch_groups.values():
                self._set_group_active(group, name)
        finally:
            self._syncing_switch = False

    def set_switch_option_visible(self, name, visible):
        '''显示/隐藏各页工具栏切换器里的某个面板档位。

        Adw.Toggle 不是 Widget，没有 set_visible（libadwaita 的档位是纯
        GObject），所以「隐藏」只能是把它从 ToggleGroup 里 remove 掉。
        ToggleGroup 也没有 insert：add 只会追加到末尾，而档位顺序必须与
        PANEL_SWITCH_OPTIONS 一致（AI 固定在最右），因此重新补档不能像
        早期「AI 恰为最后一档」时那样直接 add，而是整组重建——记下当前
        激活档位，remove 全部，再按 spec 顺序 re-add 可见档位，最后由
        _sync_switch_groups 按可见页对齐高亮。AI Agent 与 Collaboration 档位
        分别随各自总开关隐藏。'''
        if next((opt for opt in PANEL_SWITCH_OPTIONS if opt[0] == name), None) is None:
            return
        self._syncing_switch = True
        try:
            for group in self.switch_groups.values():
                toggle = group.get_toggle_by_name(name)
                if visible and toggle is not None:
                    continue
                if not visible and toggle is None:
                    continue
                # 目标档位集合：组里现有的档位，按 desired 状态增删目标档。
                desired_names = [
                    opt[0] for opt in PANEL_SWITCH_OPTIONS
                    if (opt[0] == name and visible)
                    or (opt[0] != name and group.get_toggle_by_name(opt[0]) is not None)
                ]
                # 重建前记下激活档位：移除正在激活的档位会让组失去高亮，
                # 而重建后的 set_active_name 由循环外的 _sync_switch_groups 做。
                active_name = group.get_active_name()
                for opt in PANEL_SWITCH_OPTIONS:
                    existing = group.get_toggle_by_name(opt[0])
                    if existing is not None:
                        group.remove(existing)
                for toggle_name in desired_names:
                    # 不用 `_, icon_name, label = ...`：解包会把 `_` 写成模块
                    # 全局（str），遮蔽 builtins._ 翻译函数，下一行 _(label)
                    # 就会变成调用 str。丢弃项须用具名变量接。
                    spec_name, icon_name, label = next(
                        opt for opt in PANEL_SWITCH_OPTIONS if opt[0] == toggle_name)
                    group.add(Adw.Toggle(
                        name=toggle_name, icon_name=icon_name,
                        tooltip=_panel_switch_tooltip(toggle_name, label)))
                # 整组重建后新按钮是新建的，无障碍名要重新补。
                a11y.label_toggle_group(group)
                # 激活档位仍在组里（未被本次操作移除）时才恢复，否则留给
                # _sync_switch_groups 按可见页对齐。
                if (active_name is not None
                        and active_name != name
                        and group.get_toggle_by_name(active_name) is not None):
                    group.set_active_name(active_name)
        finally:
            self._syncing_switch = False
        # 增删档位后按可见页重新对齐一次（目标档位被移除且原本激活时，
        # 这里会把高亮拨回当前可见页）。
        self._sync_switch_groups(self.stack.get_visible_child_name())

    def add_named(self, child, name):
        self.stack.add_named(child, name)
        # 各页把工具栏放在不同属性上，这里按约定名登记实际存在的那些。
        page_toolbars = []
        for attribute_name in ('toolbar', 'subview_toolbar', 'category_toolbar'):
            toolbar = getattr(child, attribute_name, None)
            if toolbar is not None and toolbar not in self.toolbars:
                self.toolbars.append(toolbar)
            if toolbar is not None and toolbar not in page_toolbars:
                page_toolbars.append(toolbar)
        self._page_toolbars[name] = page_toolbars

    def measure_minimum_width(self):
        '''返回当前可见页顶部工具栏水平最小宽度的最大值（像素）。

        Adw.OverlaySplitView 的 sidebar-width-fraction 只给比例宽度，窄栏里
        工具栏按钮会被裁切。用工具栏自身的最小宽度作为侧栏宽度请求，下限就
        随字体、缩放和按钮数量自适应，不必维护一组固定像素档位。
        只测量当前可见页的已登记工具栏：Git / AI 等页第一行同时放了页内两档
        切换器与五档主面板切换器，它们的工具栏较宽；若把所有页工具栏（含
        隐藏页）无条件取最大值，会把 Collaboration 等窄栏页的最小宽度也撑大。
        未找到当前页工具栏时回退到全部已登记工具栏。隐藏页测得的非正值忽略。
        '''
        width = 0
        current_name = self.stack.get_visible_child_name()
        toolbars = self._page_toolbars.get(current_name) or self.toolbars
        for toolbar in toolbars:
            # 从未挂到窗口树上的工具栏对象（或已解挂对象）不参与侧栏下限。
            if toolbar.get_root() is None:
                continue
            result = toolbar.measure(Gtk.Orientation.HORIZONTAL, -1)
            minimum = result[0]
            if minimum > width:
                width = minimum
        return width

    def _schedule_adaptive_widths(self):
        '''切页后异步刷新主窗口左栏宽度下限（若主窗口提供该入口）。'''
        if self._adaptive_width_idle is not None:
            return
        self._adaptive_width_idle = GLib.idle_add(self._do_refresh_adaptive_widths)

    def _do_refresh_adaptive_widths(self):
        self._adaptive_width_idle = None
        window = self.get_root()
        if window is not None and hasattr(window, '_schedule_adaptive_widths'):
            window._schedule_adaptive_widths()
        return False

    def get_visible_child(self):
        return self.stack.get_visible_child()


