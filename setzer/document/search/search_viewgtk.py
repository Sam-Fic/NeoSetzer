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
from gi.repository import Gtk, GLib, Gio, Pango
from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import animation_prefs
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.widgets.search_entry.search_entry import SearchEntry
from setzer.document.search.search_history_popup import SearchHistoryPopup


class _FindRowLayout(Gtk.BoxLayout):
    '''查找行的响应式布局：按实际分配宽度把低频控件收进 ⋮ 菜单。

    横向测量只上报「核心控件 + 最小可用输入框」的下限，不上报整排
    按钮/选项的自然宽度：否则窄窗下整条查找行会作为最小宽度参与
    Adw.OverlaySplitView 的内容测量，把预览侧栏压窄、反过来再挤搜索框。
    收敛钩子挂在 layout manager 的 do_allocate 上——widget 一旦设有
    layout manager，GTK4 就不再调用其 do_size_allocate（gtk-pitfalls 3.3）。
    '''

    def __init__(self, view):
        Gtk.BoxLayout.__init__(self)
        self.view = view

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum = self.view._core_minimum_width()
            return (minimum, minimum, -1, -1)
        return Gtk.BoxLayout.do_measure(self, widget, orientation, for_size)

    def do_allocate(self, widget, width, height, baseline):
        self.view.reflow_for_width(width)
        Gtk.BoxLayout.do_allocate(self, widget, width, height, baseline)


class SearchBar(Gtk.SearchBar):
    ''' Find / replace bar for the document editor.

    Built on the native ``Gtk.SearchBar``: it provides the standard reveal
    animation and search-bar chrome via ``set_search_mode``. The
    content is a vertical box holding the find row (entry + prev/next/close)
    and an optional replace row. The match counter is overlaid on the right
    side of the entry (a fixed margin, no dynamic width math).

    Narrow widths: the find row reflows continuously. Match-option toggles
    and then prev/next navigation collapse into the ⋮ menu (the same
    Gio.SimpleAction state as the original controls), keeping the search
    entry at a usable width instead of squeezing it under its icons.
    '''

    # 输入框的舒适宽度下限：窄到低于它时先收选项、再收导航，而不是继续
    # 压缩输入框导致文字/清空图标与放大镜重叠。
    _ENTRY_COMFORT_WIDTH = 140
    # 覆盖按钮阴影、边框与子像素取整的判定余量。
    _REFLOW_SAFETY_MARGIN = 4
    # 迟滞带：恢复比收起多留一点余量，拖动窗口/分栏时避免阈值抖动翻转。
    _REFLOW_HYSTERESIS = 8
    # 折叠档位（按顺序收起；最后两项作为一组同时收纳，避免只剩一个箭头）。
    _COLLAPSE_GROUPS = (
        ('word_toggle',),
        ('regex_toggle',),
        ('case_toggle',),
        ('prev_button', 'next_button'),
    )
    _COLLAPSE_ORDER = ('word_toggle', 'regex_toggle', 'case_toggle',
                       'prev_button', 'next_button')

    def __init__(self):
        Gtk.SearchBar.__init__(self)
        self.add_css_class('document-searchbar')
        self.set_show_close_button(False)
        self.set_search_mode(False)

        self._syncing_match_option_actions = False
        self._collapsed = set()
        self._width_cache = {}
        self._last_reflow_width = None
        self._find_row_spacing = UIZoomManager.scale_px(6)
        self._options_box_spacing = UIZoomManager.scale_px(6)
        self._entry_comfort_width = UIZoomManager.scale_px(
            self._ENTRY_COMFORT_WIDTH)
        self._reflow_safety_margin = UIZoomManager.scale_px(
            self._REFLOW_SAFETY_MARGIN)
        self._reflow_hysteresis = UIZoomManager.scale_px(
            self._REFLOW_HYSTERESIS)

        # Gtk.SearchBar 内部的 Revealer 默认用 SLIDE_DOWN：子控件相对搜索栏
        # 底边固定不动，只由不断升高的裁剪窗口露出，看起来像被「擦除」。
        # 改成 SLIDE_UP 后子控件与裁剪窗口一起上移，搜索栏以「向上平移」的
        # 方式出现。内部 Revealer 是 SearchBar 的首个子控件（见 GTK 源码
        # gtk_search_bar_init），set_search_mode 只动 reveal-child，不会覆盖
        # 这里设置的过渡类型。
        revealer = self.get_first_child()
        if isinstance(revealer, Gtk.Revealer):
            # 过渡必须经 animation_prefs 登记，否则「减弱动画」管不到这根 revealer。
            animation_prefs.set_transition(
                revealer, Gtk.RevealerTransitionType.SLIDE_UP,
                revealer.get_transition_duration())

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.set_hexpand(True)
        # 间距改为 0：find/replace 两行之间的间距由 find_row 动态下边距控制，
        # 否则 replace_revealer 未展开时仍会占据 content 的 6px 间距，导致搜索
        # 栏上下外边距不对称。
        content.set_spacing(0)
        content.set_margin_top(UIZoomManager.scale_px(6))
        content.set_margin_bottom(UIZoomManager.scale_px(6))
        content.set_margin_start(UIZoomManager.scale_px(6))
        content.set_margin_end(UIZoomManager.scale_px(6))

        # --- find row ---
        self.find_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.find_row.set_spacing(self._find_row_spacing)
        self.find_row.set_hexpand(True)
        self.find_row.set_margin_bottom(0)
        find_row_layout = _FindRowLayout(self)
        find_row_layout.set_orientation(Gtk.Orientation.HORIZONTAL)
        find_row_layout.set_spacing(self._find_row_spacing)
        self.find_row.set_layout_manager(find_row_layout)

        # 左侧「搜索/替换」模式切换按钮（替代原来的固定箭头占位）。
        # 点击展开/收起 replace 行；图标与 replace 行左侧箭头一致，按下时表示
        # 当前处于替换模式。
        self.replace_mode_button = Gtk.ToggleButton()
        self.replace_mode_button.set_child(Gtk.Image(icon_name='go-next-symbolic'))
        self.replace_mode_button.set_can_focus(True)
        self.replace_mode_button.add_css_class('flat')
        self.replace_mode_button.set_tooltip_text(_('Search and Replace'))
        self.replace_mode_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Search and Replace')])
        self.replace_mode_button.connect('notify::active', self._on_replace_mode_active_notify)
        self.find_row.append(self.replace_mode_button)

        self.entry = SearchEntry()
        self.entry.set_hexpand(True)

        # Overlay the match counter at the right inside the entry.
        self.entry_overlay = Gtk.Overlay()
        self.entry_overlay.set_child(self.entry)
        self.match_counter = Gtk.Label()
        self.match_counter.set_halign(Gtk.Align.END)
        self.match_counter.set_valign(Gtk.Align.CENTER)
        # 默认仅靠右不贴边；当 entry 有内容、Gtk.SearchEntry 显示「清空」按钮时，
        # 由 _update_counter_margin 调大右边距避开它（见下方连接）。
        self.match_counter.set_margin_end(UIZoomManager.scale_px(12))
        self.match_counter.add_css_class('dimmed')
        # 计数/正则报错文本不得把 entry_overlay 的最小宽度撑大（否则长错误
        # 信息会把右侧选项/导航顶出行宽）：省略号兜底，真实状态由主体提示。
        self.match_counter.set_ellipsize(Pango.EllipsizeMode.END)
        self.entry_overlay.add_overlay(self.match_counter)
        self.entry.connect('notify::text', self._update_counter_margin)
        self._update_counter_margin()
        self.find_row.append(self.entry_overlay)

        # 查找历史弹窗：锚定到搜索输入框（原来挂在 find_history_button 上，
        # 该按钮已收进 ⋮ 菜单；MenuButton 的 menu_model 与自定义 popover 互斥，
        # 故 popup 改挂 entry_overlay，由菜单里的「Search history」项触发）。
        self.find_history_popup = SearchHistoryPopup()
        self.find_history_popup.set_parent(self.entry_overlay)

        # --- match-option toggles (case / regex / whole-word) ---
        # 与 gedit / GNOME Text Editor 一致的右侧一排开关。
        # 「保留大小写 / 在选区中搜索 / 搜索历史」三个低频控件收进 ⋮ 菜单
        # （Gio.Menu 勾选项，见下方 _init_more_menu）。
        options_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        options_box.set_spacing(self._options_box_spacing)
        options_box.set_valign(Gtk.Align.CENTER)
        self.options_box = options_box

        self.case_toggle = Gtk.ToggleButton()
        self.case_toggle.set_child(Gtk.Image(icon_name='uppercase-symbolic'))
        self.case_toggle.set_can_focus(True)
        self.case_toggle.set_hexpand(False)
        self.case_toggle.add_css_class('flat')
        self.case_toggle.add_css_class('search-toggle')
        self.case_toggle.set_tooltip_text(_('Match Case'))
        self.case_toggle.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Match Case')])
        options_box.append(self.case_toggle)

        self.regex_toggle = Gtk.ToggleButton()
        self.regex_toggle.set_child(Gtk.Image(icon_name='regex-symbolic'))
        self.regex_toggle.set_can_focus(True)
        self.regex_toggle.set_hexpand(False)
        self.regex_toggle.add_css_class('flat')
        self.regex_toggle.add_css_class('search-toggle')
        self.regex_toggle.set_tooltip_text(_('Use Regular Expressions'))
        self.regex_toggle.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Use Regular Expressions')])
        options_box.append(self.regex_toggle)

        self.word_toggle = Gtk.ToggleButton()
        self.word_toggle.set_child(Gtk.Image(icon_name='completion-word-symbolic'))
        self.word_toggle.set_can_focus(True)
        self.word_toggle.set_hexpand(False)
        self.word_toggle.add_css_class('flat')
        self.word_toggle.add_css_class('search-toggle')
        self.word_toggle.set_tooltip_text(_('Match Entire Word'))
        self.word_toggle.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Match Entire Word')])
        options_box.append(self.word_toggle)

        # --- overflow menu (⋮): preserve-case / search-in-selection / history ---
        # 低频选项收进标准 Gio.Menu 勾选菜单（布尔 stateful action 渲染为勾选项），
        # 与 document_wizard / document_structure 的 MenuButton + ActionGroup 同款。
        # 位置紧跟 3 个内联开关（归属「选项组」），在 ↑/↓ 导航之前。
        # 「在选区中搜索」原为常驻占位按钮（显隐会改变查找行 min 宽度、挤压预览
        # 侧栏份额）；改为菜单 action 后完全不参与布局，约束简化为 set_enabled。
        self.more_button = Gtk.MenuButton()
        self.more_button.set_icon_name('view-more-symbolic')
        self.more_button.set_can_focus(True)
        self.more_button.add_css_class('flat')
        self.more_button.set_tooltip_text(_('More Options'))
        self.more_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('More Options')])
        self._init_more_menu()
        options_box.append(self.more_button)

        self.find_row.append(options_box)

        self.prev_button = Gtk.Button(icon_name='go-up-symbolic')
        self.prev_button.set_can_focus(True)
        shortcut_tooltips.set_tooltip(self.prev_button, _('Previous Result'), 'find_previous')
        self.prev_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Previous Result')])
        self.find_row.append(self.prev_button)

        self.next_button = Gtk.Button(icon_name='go-down-symbolic')
        self.next_button.set_can_focus(True)
        shortcut_tooltips.set_tooltip(self.next_button, _('Next Result'), 'find_next')
        self.next_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Next Result')])
        self.find_row.append(self.next_button)

        self.close_button = Gtk.Button(icon_name='window-close-symbolic')
        self.close_button.add_css_class('flat')
        self.close_button.set_can_focus(True)
        self.close_button.set_tooltip_text(_('Close Search') + ' (Esc)')
        self.close_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Close Search')])
        self.find_row.append(self.close_button)

        # 导航菜单项与内联按钮同灵敏度：没有匹配时一起置灰，而不是留一个
        # 永久可点的菜单项。
        for button, action in ((self.prev_button, self.previous_action),
                               (self.next_button, self.next_action)):
            action.set_enabled(button.get_sensitive())
            button.connect(
                'notify::sensitive',
                self._on_nav_button_sensitive_changed, action)

        content.append(self.find_row)

        # --- replace row (revealed only in replace mode) ---
        # 用 Revealer 包住替换行，使其在切换 replace 模式时随 SearchBar
        # 一起平滑滑出/收起，而不是生硬地显隐。
        self.replace_revealer = Gtk.Revealer()
        animation_prefs.set_transition(
            self.replace_revealer, Gtk.RevealerTransitionType.SLIDE_DOWN, 200)

        self.replace_wrapper = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.replace_wrapper.set_spacing(UIZoomManager.scale_px(6))

        self.replace_entry = Gtk.Entry()
        self.replace_entry.set_width_chars(4)
        self.replace_entry.set_hexpand(True)
        self.replace_entry.set_placeholder_text(_('Type replacement text…'))
        self.replace_wrapper.append(self.replace_entry)

        self.replace_history_button = Gtk.Button()
        self.replace_history_button.set_icon_name('document-open-recent-symbolic')
        self.replace_history_button.set_can_focus(True)
        self.replace_history_button.add_css_class('flat')
        self.replace_history_button.set_tooltip_text(_('Replacement History'))
        self.replace_history_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Replacement History')])
        self.replace_history_popup = SearchHistoryPopup()
        self.replace_history_popup.set_parent(self.replace_history_button)
        self.replace_history_button.connect('clicked', self._on_replace_history_button_clicked)
        self.replace_wrapper.append(self.replace_history_button)

        self.replace_button = Gtk.Button.new_with_label(_('Replace'))
        self.replace_button.set_can_focus(True)
        self.replace_button.set_sensitive(False)
        self.replace_wrapper.append(self.replace_button)

        self.replace_all_button = Gtk.Button.new_with_label(_('Replace All'))
        self.replace_all_button.set_can_focus(True)
        self.replace_all_button.set_sensitive(False)
        self.replace_wrapper.append(self.replace_all_button)

        self.replace_revealer.set_child(self.replace_wrapper)
        content.append(self.replace_revealer)

        self.replace_revealer.connect('notify::reveal-child', self._on_replace_revealed)
        self._on_replace_revealed()

        self.set_child(content)

    def _on_replace_mode_active_notify(self, button, gparam):
        '''切换按钮图标：未展开时显示向右箭头，展开后显示向下箭头。'''
        icon_name = 'go-down-symbolic' if button.get_active() else 'go-next-symbolic'
        button.get_child().set_from_icon_name(icon_name)

    def _on_match_action_state_changed(self, action, gparam, toggle):
        '''菜单勾选项变化 → 拨动原 toggle（由 search.py 负责持久化与重跑）。'''
        if self._syncing_match_option_actions:
            return
        value = action.get_state().get_boolean()
        if toggle.get_active() == value:
            return
        self._syncing_match_option_actions = True
        try:
            toggle.set_active(value)
        finally:
            self._syncing_match_option_actions = False

    def _on_match_toggle_active_changed(self, toggle, gparam, action):
        '''原 toggle 变化（含程序化恢复）→ 同步菜单勾选状态。'''
        if self._syncing_match_option_actions:
            return
        value = toggle.get_active()
        if action.get_state().get_boolean() == value:
            return
        self._syncing_match_option_actions = True
        try:
            action.set_state(GLib.Variant.new_boolean(value))
        finally:
            self._syncing_match_option_actions = False

    def _on_nav_button_sensitive_changed(self, button, gparam, action):
        action.set_enabled(button.get_sensitive())

    def _on_previous_action_activate(self, action, parameter):
        self.prev_button.emit('clicked')

    def _on_next_action_activate(self, action, parameter):
        self.next_button.emit('clicked')

    def _update_counter_margin(self, *args):
        '''根据 entry 是否有内容动态调整计数提示的右外边距。

        Gtk.SearchEntry 仅在内容非空时显示右侧「清空」按钮；有按钮时把计数
        提示右移避开重叠（36px 为非间距标度值：12px 常规右距 + 清空按钮
        占位宽，锚点是清空按钮左缘），无按钮（空内容）时仅保持 12px 不贴边。'''
        if len(self.entry.get_text()) > 0:
            self.match_counter.set_margin_end(UIZoomManager.scale_px(36))
        else:
            self.match_counter.set_margin_end(UIZoomManager.scale_px(12))

    def _on_replace_revealed(self, *args):
        '''Replace 行展开/收起时动态控制 find_row 的下边距。

        收起时设为 0，避免 content 内部在 find_row 与隐藏的 replace_revealer 之间
        留下多余间距，保证搜索栏上下绿框区域等高；展开时恢复 6px 间距。'''
        if self.replace_revealer.get_reveal_child():
            self.find_row.set_margin_bottom(UIZoomManager.scale_px(6))
        else:
            self.find_row.set_margin_bottom(0)

    def set_replace_all_scope(self, scoped):
        '''选区模式改按钮文案：不再暗示会替换全文。'''
        self.replace_all_button.set_label(
            _('Replace Selection') if scoped else _('Replace All'))

    def _init_more_menu(self):
        '''构建 ⋮ 按钮的 Gio.Menu 与 action 组。

        actions 暴露给 search.Search：
        - ``preserve-case`` / ``selection``：布尔 stateful，菜单渲染为勾选项；
          search.py 读 get_state()、监听 notify::state。
        - ``selection`` 可 set_enabled（是否存在可用选区），菜单项原生置灰。
        - ``history``：激活后在搜索框下方弹出查找历史 popup。
          菜单项激活会先关闭菜单 popover，故用 idle 延迟弹出，避免同周期
          两个 popover 冲突。
        '''
        self.search_actions = Gio.SimpleActionGroup()

        # 布尔勾选动作按约定不设 activation parameter；菜单点击时由 GAction
        # 自动切换 state。若把 parameter type 设为 'b' 却不给菜单项 target，
        # GtkMenuTrackerItem 会判定 can_activate=false，将整项永久置灰，
        # 并忽略后续 enabled / state 变化。
        self.preserve_case_action = Gio.SimpleAction.new_stateful(
            'preserve-case', None,
            GLib.Variant.new_boolean(False))
        self.search_actions.add_action(self.preserve_case_action)

        self.selection_action = Gio.SimpleAction.new_stateful(
            'selection', None,
            GLib.Variant.new_boolean(False))
        # 初始置灰：打开查找栏并捕获到非空选区后，由
        # update_selection_toggle_sensitivity 启用；作用域启用期间保持可用。
        self.selection_action.set_enabled(False)
        self.search_actions.add_action(self.selection_action)

        self.history_action = Gio.SimpleAction.new('history', None)
        self.history_action.connect('activate', self._on_history_action_activate)
        self.search_actions.add_action(self.history_action)

        # 三个内联匹配开关的菜单镜像：窄宽把它们收进 ⋮ 后仍可勾选。
        # 状态以原 toggle 为准：菜单激活时 GSimpleAction 自动翻转布尔 state，
        # notify::state 回调再把值拨到 toggle，沿用 search.py 既有的设置
        # 回灌/持久化/重跑链路，不在这里重复业务逻辑。
        self.case_action = Gio.SimpleAction.new_stateful(
            'match-case', None,
            GLib.Variant.new_boolean(self.case_toggle.get_active()))
        self.regex_action = Gio.SimpleAction.new_stateful(
            'regex', None,
            GLib.Variant.new_boolean(self.regex_toggle.get_active()))
        self.word_action = Gio.SimpleAction.new_stateful(
            'word', None,
            GLib.Variant.new_boolean(self.word_toggle.get_active()))
        for action, toggle in ((self.case_action, self.case_toggle),
                               (self.regex_action, self.regex_toggle),
                               (self.word_action, self.word_toggle)):
            self.search_actions.add_action(action)
            action.connect(
                'notify::state', self._on_match_action_state_changed, toggle)
            toggle.connect(
                'notify::active', self._on_match_toggle_active_changed, action)

        self.previous_action = Gio.SimpleAction.new('previous-match', None)
        self.previous_action.connect(
            'activate', self._on_previous_action_activate)
        self.search_actions.add_action(self.previous_action)

        self.next_action = Gio.SimpleAction.new('next-match', None)
        self.next_action.connect('activate', self._on_next_action_activate)
        self.search_actions.add_action(self.next_action)

        def make_item(title, action_name, icon_name):
            item = Gio.MenuItem.new(title, 'search.' + action_name)
            item.set_icon(Gio.ThemedIcon.new(icon_name))
            return item

        section_options = Gio.Menu()
        section_options.append_item(make_item(
            _('Match Case'), 'match-case', 'uppercase-symbolic'))
        section_options.append_item(make_item(
            _('Use Regular Expressions'), 'regex', 'regex-symbolic'))
        section_options.append_item(make_item(
            _('Match Entire Word'), 'word', 'completion-word-symbolic'))
        section_options.append_item(make_item(
            _('Preserve Case'), 'preserve-case', 'keyboard-caps-lock-wide-symbolic'))
        section_options.append_item(make_item(
            _('Search in Selection'), 'selection', 'edit-select-all-symbolic'))

        section_navigation = Gio.Menu()
        section_navigation.append_item(make_item(
            _('Previous Result'), 'previous-match', 'go-up-symbolic'))
        section_navigation.append_item(make_item(
            _('Next Result'), 'next-match', 'go-down-symbolic'))

        section_history = Gio.Menu()
        section_history.append_item(make_item(
            _('Search History'), 'history', 'document-open-recent-symbolic'))

        menu = Gio.Menu()
        menu.append_section(None, section_options)
        menu.append_section(None, section_navigation)
        menu.append_section(None, section_history)

        self.more_button.insert_action_group('search', self.search_actions)
        self.more_button.set_menu_model(menu)
        popover = self.more_button.get_popover()
        if popover is not None:
            popover.add_css_class('menu')

    def _on_history_action_activate(self, action, parameter):
        GLib.idle_add(self._popup_find_history)

    def _popup_find_history(self):
        self.find_history_popup.popup()
        return GLib.SOURCE_REMOVE

    def _on_replace_history_button_clicked(self, button):
        self._toggle_popover(self.replace_history_popup)

    def _toggle_popover(self, popover):
        if popover.get_visible():
            popover.popdown()
        else:
            popover.popup()

    # ------- narrow-width reflow -------

    @staticmethod
    def _measure_minimum(widget):
        return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]

    def _reflow_widgets(self):
        '''参与宽度缓存的可折叠控件与查找行直接子件。

        隐藏控件 measure() 返回 (0, 0)，必须沿用最后一次可见宽度缓存，
        否则会陷入「放回 → 量到真实宽 → 再隐藏」的高频翻转。
        '''
        return (self.replace_mode_button, self.entry_overlay,
                self.options_box, self.prev_button, self.next_button,
                self.close_button, self.case_toggle, self.regex_toggle,
                self.word_toggle, self.more_button)

    def _refresh_width_cache(self):
        for widget in self._reflow_widgets():
            if widget.get_visible():
                self._width_cache[widget] = self._measure_minimum(widget)

    def _cached_width(self, widget):
        width = self._width_cache.get(widget)
        if width is not None:
            return width
        if widget.get_visible():
            width = self._measure_minimum(widget)
            self._width_cache[widget] = width
            return width
        return 0

    def _core_minimum_width(self):
        '''所有可折叠项收起后仍必须保留的最小宽度。

        输入框按「舒适下限」而不是自身最小宽度（约 62px）计入：否则继承
        布局会允许窗口把查找行压到输入框最小宽，文字又和放大镜/清空图标
        叠在一起；宽度不足以容纳舒适输入框时，剩余空间只能来自折叠按钮
        之外，不能靠继续挤压输入框。
        '''
        widths = []
        for name in ('replace_mode_button', 'entry_overlay',
                     'more_button', 'close_button'):
            widget = getattr(self, name, None)
            if widget is None or not widget.get_visible():
                continue
            width = self._measure_minimum(widget)
            if name == 'entry_overlay':
                width = max(width, self._entry_comfort_width)
            widths.append(width)
        if not widths:
            return 0
        return (sum(widths)
                + self._find_row_spacing * (len(widths) - 1))

    def _options_width(self, collapsed):
        widths = []
        for name, widget in (('case_toggle', self.case_toggle),
                             ('regex_toggle', self.regex_toggle),
                             ('word_toggle', self.word_toggle)):
            if name not in collapsed:
                widths.append(self._cached_width(widget))
        widths.append(self._cached_width(self.more_button))
        return (sum(widths)
                + self._options_box_spacing * (len(widths) - 1))

    def _required_width(self, collapsed):
        '''给定折叠集合时，查找行需要的宽度（输入框按舒适下限计）。'''
        widths = [self._cached_width(self.replace_mode_button),
                  self._entry_comfort_width,
                  self._options_width(collapsed)]
        for name in ('prev_button', 'next_button'):
            if name not in collapsed:
                widths.append(self._cached_width(getattr(self, name)))
        widths.append(self._cached_width(self.close_button))
        return sum(widths) + self._find_row_spacing * (len(widths) - 1)

    def _compute_collapsed(self, content_width):
        budget = content_width - self._reflow_safety_margin
        collapsed = set(self._collapsed)
        # 先尝试按逆序恢复：多让出一个迟滞带，阈值附近 ±1px 不翻转。
        # 某档恢复不了就停：若跳过它去恢复更早（低优先级）档位，会出现
        # 「窗越窄反而多出按钮」的逆序跳动；也无法保持折叠优先顺序。
        for group in reversed(self._COLLAPSE_GROUPS):
            if not any(name in collapsed for name in group):
                continue
            candidate = collapsed.difference(group)
            if (self._required_width(candidate) + self._reflow_hysteresis
                    <= budget):
                collapsed = candidate
            else:
                break
        # 再按优先级收起，直到放得下或所有可折叠项都已收完。
        for group in self._COLLAPSE_GROUPS:
            if self._required_width(collapsed) <= budget:
                break
            collapsed.update(group)
        return collapsed

    def _apply_collapsed(self, collapsed):
        self._collapsed = set(collapsed)
        for group in self._COLLAPSE_GROUPS:
            for name in group:
                widget = getattr(self, name)
                visible = name not in collapsed
                if widget.get_visible() != visible:
                    widget.set_visible(visible)

    def reflow_for_width(self, content_width):
        if content_width <= 1:
            return
        if content_width == self._last_reflow_width:
            return
        self._last_reflow_width = content_width
        self._refresh_width_cache()
        self._apply_collapsed(self._compute_collapsed(content_width))
