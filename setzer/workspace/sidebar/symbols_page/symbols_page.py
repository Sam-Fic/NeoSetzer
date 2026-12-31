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
from gi.repository import Gtk, Gdk, GLib, Adw

import setzer.workspace.sidebar.symbols_page.symbols_page_viewgtk as symbols_page_view
from setzer.app.service_locator import ServiceLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.symbol_categories import is_valid_category
from setzer.helpers.scroll_animator import ScrollAnimatorMixin
from setzer.workspace.sidebar.symbols_page.symbol_preview import (
    attach_symbol_hover_preview, attach_symbol_context_menu,
    release_symbol_popovers)
from setzer.settings.document_settings import DocumentSettings

import xml.etree.ElementTree as ET
import os
import time


class SymbolsPage(ScrollAnimatorMixin):

    # Time for making buttons before the next frame gets its turn, in seconds.
    BUILD_TIME = 0.006

    def __init__(self, workspace, build_in_steps=False):
        '''``build_in_steps``: only the first list is there right away, the
        others follow while the page is already on screen.'''
        self.view = symbols_page_view.SymbolsPageView()
        self.workspace = workspace

        self.scroll_to = None
        self._current_section_title = ''  # 缓存 section title，用于变化检测
        # 分类档位防递归：ToggleGroup notify::active → scroll_view，滚动又触发
        # 高亮同步 set_active_name，双向同步需打标（非页面状态同步的
        # ToggleGroup 约定见 docs/ui-guidelines.md §6.3）。
        self._syncing_category = False
        # 符号属性缓存：category -> {command: attrib_dict}。add_recent/favorite_symbol_to_flowbox
        # 原每次插入符号都 ET.parse 整个分类 XML（数十到上百节点）。运行时不可变，
        # 首次访问某分类时一次性解析建字典，后续 O(1) 查找。启动时 recent 列表
        # 20 项若同属一分类，由 20 次解析降为 1 次。
        self._symbol_attrib_cache = {}
        # 收藏命令集合：is_favorite_symbol / toggle_favorite_symbol 原对 self.favorites
        # 列表做 any() 线性扫描，悬停预览每次 popup 都调一次。维护并行 set 做 O(1) 查重。
        self._favorites_commands = set()
        # 搜索 idle 去抖 id：on_search_changed 原每次按键全量过滤，连续输入一个词
        # 的每个字符都触发 10 个 FlowBox 的可见性切换。150ms 停顿后合并为一次。
        self._search_idle_id = None
        self._build_idle_id = None
        # Words that the lists are filtered by at the moment.
        self._filter_words = list()
        # While set, used symbols are kept back from the Recent list.
        self._recent_on_hold = False
        # 跟踪 section 导航滚动动画的 timeout id。原实现不跟踪，连续点击
        # 下一/上一段时多个 timeout 同时写 adjustment 造成抖动；widget 销毁
        # 时（duration 0.2s 内）timeout 仍访问已释放的 scrolled_window。
        self._scroll_timeout_id = None
        # 「记入最近」的待办队列与 idle id。见 _queue_recent_symbol：
        # 激活信号是 FlowBox 自己在事件分发栈上发出的，回调里就地增删它自己的
        # 子件既不安全（正在派发的 child 可能被销毁），也会让连点时的插入次数
        # 与列表刷新次数互相打断。
        self._pending_recent = list()
        self._recent_idle_id = None
        # 上一次符号激活的 (command, monotonic)。鼠标的 GtkButton::clicked 与
        # 键盘的 FlowBox child-activated 会在一次干净点击上同时到达，用极短的
        # 时间窗把它们合成一次插入，见 _insert_from_activation。
        self._last_activation = None

        # 最近符号按文档区分：数据来源于当前活动文档的 recent_symbols（每文档独立），
        # 切换文档时由 on_new_active_document 重新指向并刷新 UI。无活动文档时退化为空列表。
        active_document = self.workspace.get_active_document()
        self.recent = active_document.recent_symbols if active_document is not None else list()
        self._normalize_entries(self.recent)
        self.recent_details = list()
        self.recent_view_size = None
        self.update_recent_widget()
        self.workspace.connect('new_active_document', self.on_new_active_document)
        self.workspace.connect('document_removed', self.on_document_removed)

        self.favorites = ServiceLocator.get_settings().get_value('app_favorite_symbols', 'symbols')
        self._normalize_entries(self.favorites)
        self.favorites_details = list()
        self._favorites_commands = {item[1] for item in self.favorites}
        self.update_favorites_widget()
        # 无收藏时隐藏整个 Favorites 分类。
        self.view.favorites_group.set_visible(len(self.favorites) > 0)
        # 最近符号为空时同样隐藏整个 Recent 分类（update_recent_widget 也会做，
        # 这里保证初始化路径无论走到哪都不留空标题）。
        self._sync_recent_group_visibility()

        for symbols_list_view in self.view.symbols_views:
            symbols_list_view.connect('child-activated', self.on_flowbox_activated, symbols_list_view)
        self.view.symbols_view_recent.connect('child-activated', self.on_recent_activated)
        self.view.symbols_view_favorites.connect('child-activated', self.on_recent_activated)

        # 主列表符号的 hover 预览需要在页面初始化完成后挂载（才能拿到
        # favorites 回调），故在此统一补挂。
        if build_in_steps:
            first = self.view.symbols_views[0]
            self._build_symbols_of(first, len(first.unbuilt))
            self._build_idle_id = GLib.idle_add(
                self._build_next_symbols, priority=GLib.PRIORITY_LOW)
        else:
            self.build_symbols()

        self.view.scrolled_window.get_hadjustment().connect('changed', self.on_symbols_view_size_allocate)
        self.view.scrolled_window.get_vadjustment().connect('changed', self.on_scroll_or_resize)
        self.view.scrolled_window.get_vadjustment().connect('value-changed', self.on_scroll_or_resize)
        self.view.search_entry.connect('changed', self.on_search_changed)

        # 分类档位：点击滚动到对应分类 + 滚动时同步高亮
        self._init_category_switcher()

        # widget 销毁时取消进行中的滚动动画 timeout，避免回调访问已释放的
        # scrolled_window 并持有引用阻碍 GC。SymbolsPage 非控件，故连接
        # 其持有的 scrolled_window 的 destroy。
        self.view.scrolled_window.connect('destroy', self._on_destroy)

    def _on_destroy(self, widget=None):
        self._cancel_scroll_animation()
        for attribute in ('_search_idle_id', '_recent_idle_id', '_build_idle_id'):
            source_id = getattr(self, attribute, None)
            if source_id is not None:
                try:
                    GLib.Source.remove(source_id)
                except (ValueError, RuntimeError):
                    pass
                setattr(self, attribute, None)
        self._pending_recent = list()
        # 注意：不要在这里遍历 recent_details / favorites_details 去释放弹出层。
        # 实测 GTK 先 finalize 子件、后发父件的 destroy：此时访问那些按钮
        # 包装对象是踩已释放内存（直接段错误）。运行期摘除条目走
        # _dispose_symbol_entry，那里才有可靠的时机。

    @staticmethod
    def _as_entry(item):
        '''把一条符号记录统一成 (folder, command) 元组。

        状态文件和设置里持久化的是 JSON 数组（list），运行时新条目是 tuple。
        list 与 tuple 永不相等，原实现直接 `list.remove(item)` / `item in list`
        因此在读到旧记录的会话里永远匹配不上：取消收藏删不掉（重启又回来）、
        最近列表去重失效并越过 20 条上限。
        '''
        return (item[0], item[1])

    def _normalize_entries(self, entries):
        '''就地归一化并丢弃结构不合法的条目，保持与 document/settings 列表的别名。'''
        entries[:] = [self._as_entry(item) for item in entries
                      if isinstance(item, (list, tuple)) and len(item) >= 2]
        return entries

    def update_recent_widget(self):
        # 切文档或初始化时先清空，避免与上一文档的最近符号列表重叠。
        # 摘除必须走 _dispose_symbol_entry：它先收掉挂在按钮上的预览气泡。
        for entry in list(self.recent_details):
            self._dispose_symbol_entry(entry, self.view.symbols_view_recent)
        self.recent_details = list()
        for item in list(self.recent):
            self.add_recent_symbol_to_flowbox(item)
        self._sync_recent_group_visibility()

    def _sync_recent_group_visibility(self):
        '''Recent 分组只在其 flowbox 真有条目时显示。

        原先该分组始终可见：新文档 / 空文档的符号页首屏是一个只有
        「Recent」标题的空分区，把下面的符号分类整体往下推。判据用
        recent_details（实际渲染出来的条目）而不是 len(self.recent)：
        过期条目会在 add_recent_symbol_to_flowbox 里被清掉，两者可能不同。
        '''
        self.view.recent_group.set_visible(
            self.view.symbols_view_recent.get_first_child() is not None)

    def on_new_active_document(self, workspace=None, document=None):
        # 切换文档：把 recent 指向新文档的独立列表并刷新 UI，实现「按文档区分最近符号」。
        self.recent = document.recent_symbols if document is not None else list()
        self._normalize_entries(self.recent)
        # 上一个文档排队的「记入最近」不能落到新文档头上。
        self._pending_recent = list()
        self.update_recent_widget()

    def on_document_removed(self, workspace, document):
        # set_active_document(None) 不发送 new_active_document；不能让
        # self.recent 继续别名持有已关闭 Document.recent_symbols。
        if workspace.get_active_document() is None:
            self.recent = list()
            self.update_recent_widget()

    def _get_symbol_attrib(self, category, command):
        '''从分类 XML 取某 command 的属性字典，带缓存。

        原实现每次插入符号都 ET.parse 整个分类 XML 并 findall 遍历。
        分类 XML 运行时不可变，首次访问建 command→attrib 字典，后续 O(1)。

        category 来自用户配置（recent_symbols / favorite_symbols），
        理论可被注入路径遍历（如 ``../etc/passwd``）。先用白名单校验
        拒绝非法值，再做文件 I/O。详见 setzer.helpers.symbol_categories。
        '''
        # 白名单守卫：非法 category 直接返回 None，不进缓存（避免缓存
        # 被污染后所有后续调用都命中空字典）。仍把空字典写入缓存以表示
        # 「此分类已尝试」，但区分 None（未校验通过）与 {}（已查无文件）。
        if not is_valid_category(category):
            return None
        cache = self._symbol_attrib_cache.get(category)
        if cache is None:
            resources_path = ServiceLocator.get_resources_path()
            if resources_path is None:
                cache = {}
            else:
                try:
                    xml_tree = ET.parse(os.path.join(resources_path, 'symbols', category + '.xml'))
                except (FileNotFoundError, ET.ParseError, TypeError):
                    cache = {}
                else:
                    # iter('symbol') 替代原 findall('./symbol[@command=...']')
                    # 字符串拼接：避免 command 含单引号（如 \\text{'}）破坏
                    # XPath 语法或注入任意表达式。建字典后按 key O(1) 取值。
                    cache = {sym.attrib['command']: sym.attrib for sym in xml_tree.getroot().findall('./symbol')}
            self._symbol_attrib_cache[category] = cache
        return cache.get(command)

    def on_recent_activated(self, flowbox, child):
        symbol_data = getattr(child, 'symbol_data', None)
        if symbol_data is None:
            return
        return self._insert_from_activation(*symbol_data)

    def on_flowbox_activated(self, flowbox, child, symbols_view):
        symbol = getattr(child, 'symbol_data', None)
        if symbol is None:
            return
        return self._insert_from_activation(symbols_view.symbol_folder, symbol[1])

    def _wire_symbol_button(self, button, entry):
        '''把一次鼠标点击接到插入上（entry 为 (folder, command)）。

        为什么不用 GtkFlowBox 的 child-activated 当主入口——它的判据太严：

        - GtkGestureClick 在指针移动超过 gtk-dnd-drag-threshold（默认 8px）时
          会 `_gtk_gesture_click_stop()` 并发 stopped（gtkgestureclick.c 的
          gtk_gesture_click_update）。
        - GtkFlowBox 的 stopped 回调把 priv->active_child 置 NULL
          （gtkflowbox.c 的 gtk_flow_box_click_gesture_stopped），于是 released
          里的 `active_child == get_child_at_pos()` 不成立，child-activated
          根本不发。

        结果就是：按下去的 20px 图标上手指抖一下、或触控板轻点带几像素位移，
        这次点击被 FlowBox 静默丢弃——「点好几下才偶尔插出来一个」。侧栏一格
        才 40px，8px 的门槛很容易越过。

        GtkButton 的判据是 `gtk_widget_contains(release_x, release_y)`
        （gtkbutton.c 的 click_released_cb）：只要松手时指针还在按钮上就发
        clicked，与漂移无关。所以鼠标走 clicked，FlowBox 的信号只用于键盘
        （Space/Enter 经 gtk_flow_box_child_activate，和手势无关）。

        两条通路在「干净的点击」上会同时触发（Clicked 先、child-activated 后），
        用 _insert_from_activation 的时间窗去重，避免一次点击插两次。
        '''
        button.connect('clicked', self._on_symbol_button_clicked, entry)

    def _on_symbol_button_clicked(self, button, entry):
        folder, command = entry
        return self._insert_from_activation(folder, command)

    def _insert_from_activation(self, folder, command):
        '''鼠标的 clicked 与键盘的 child-activated 汇合点，按时间窗去重。

        一次物理点击最多插入一次：两条信号同属一次松手，间隔在微秒级；
        两次真实点击不可能在 10ms 内完成。只比较命令，不同符号互不影响。
        '''
        now = time.monotonic()
        last = self._last_activation
        if last is not None and last[0] == command and now - last[1] < 0.01:
            return False
        self._last_activation = (command, now)
        return self._insert_symbol(folder, command)

    def _insert_symbol(self, folder, command):
        '''插入符号的唯一入口：插入一次、记一次最近、把键盘焦点还给编辑器。

        三条调用点（主列表 / Recent / Favorites / 右键菜单）原先各自重复
        「insert_symbol + add_recent_symbol」，且没有任何一条把焦点送回编辑器，
        也没有任何一条把列表改动推迟出当前事件分发栈。集中到这里后这三件事
        对所有入口一致。
        '''
        document = self.workspace.get_active_document()
        if document is None or not command:
            return False
        self.workspace.actions.insert_symbol(None, [command])
        self._queue_recent_symbol(folder, command)
        self._restore_editor_focus(document)
        return True

    def _queue_recent_symbol(self, folder, command):
        '''把「记入最近」推迟到 idle 执行。

        child-activated 是 GtkFlowBox 在自己的点击/激活分发栈上发出的信号。
        回调里就地增删同一个 FlowBox 的子件（原实现直接调 add_recent_symbol，
        它 remove + insert 一堆 FlowBoxChild），等于在信号派发途中拆掉正在
        派发的那个子件：轻则这次激活被吞、重则 C 侧继续访问已销毁的 child
        指针。docs/dev/gtk-pitfalls.md §2.6 记录的 ComboRow 段错误是同一类。

        推迟还顺带解决「连点次数对不上」：多次点击的记最近合并成一次刷新，
        Recent 列表不会在两次点击之间反复重排（重排会把 Recent 分组下方的
        符号整体推移，指针位置下的目标就换人了）。
        '''
        self._pending_recent.append((folder, command))
        if self._recent_idle_id is None and not self._recent_on_hold:
            self._recent_idle_id = GLib.idle_add(self._flush_recent_queue)

    def set_recent_on_hold(self, on_hold):
        '''Keep the Recent list as it is, so that the symbols below it do not
        move under the pointer while several are inserted in a row.'''
        self._recent_on_hold = on_hold
        if not on_hold:
            self._flush_recent_queue()

    def _flush_recent_queue(self):
        self._recent_idle_id = None
        pending = self._pending_recent
        self._pending_recent = list()
        # 同一命令在一次刷新里只处理一次（保留最后一次的位置）：连点同一个
        # 符号 5 次不该让 Recent 列表做 5 轮 remove + insert。
        collapsed = list()
        seen = set()
        for item in reversed(pending):
            if item[1] in seen:
                continue
            seen.add(item[1])
            collapsed.append(item)
        collapsed.reverse()
        for folder, command in collapsed:
            self.add_recent_symbol((folder, command), save=False)
        if collapsed:
            self.save_recent()
        return False

    def _restore_editor_focus(self, document):
        '''插入后把键盘焦点送回编辑器。

        GtkSourceView 只在拥有焦点时绘制插入光标。原实现点完侧栏按钮焦点
        留在按钮上，用户看到的就是「光标从编辑器里消失了」，接着敲字还会
        打进侧栏。按钮已设 focus-on-click=False（见 ui-guidelines 关于按钮
        抢焦点的规范），这里再兜一层覆盖右键菜单路径：菜单 popover 关闭时
        GTK 会把焦点还给锚点按钮。

        用 idle 而不是同步 grab_focus：child-activated 还在按钮按下的事件
        分发栈上，同步抢焦点会被随后的按钮/菜单焦点处理覆盖掉。
        '''
        def _grab():
            # In a popover the focus goes back when it is closed.
            if self.view.get_ancestor(Gtk.Popover) is not None:
                return False
            if self.workspace.get_active_document() is not document:
                return False
            # 搜索框里正在过滤符号时不抢焦点：那里的焦点本来就在一个真正
            # 能继续输入的地方，抢回编辑器会打断连续挑选。
            if self._focus_is_in_search():
                return False
            source_view = getattr(document, 'source_view', None)
            if source_view is None or not source_view.get_mapped():
                return False
            source_view.grab_focus()
            return False
        GLib.idle_add(_grab)

    def _focus_is_in_search(self):
        root = self.view.get_root()
        if root is None:
            return False
        focus = root.get_focus()
        while focus is not None:
            if focus is self.view.search_entry:
                return True
            if focus is self.view:
                return False
            focus = focus.get_parent()
        return False

    def _dispose_symbol_entry(self, entry, flowbox):
        '''从 FlowBox 上摘掉一条符号条目，并先释放它挂着的弹出层。

        顺序不能反：Gtk.Popover 通过 set_parent 是按钮的子控件，直接销毁
        按钮只会留下一个仍处于 mapped 的 popup 表面（GTK 仅打 warning，不
        回收）。留下的表面会盖住符号网格并永久吞掉那块区域的点击。
        '''
        if len(entry) < 6:
            return
        child = entry[5]
        if child is None:
            return
        button = child.get_child()
        if button is not None:
            release_symbol_popovers(button)
        if child.get_parent() is flowbox:
            flowbox.remove(child)

    def remove_recent_symbol(self, item, save=True):
        item = self._as_entry(item)
        for entry in [entry for entry in self.recent if entry[1] == item[1]]:
            self.recent.remove(entry)
        for symbol in [symbol for symbol in self.recent_details]:
            if item[1] == symbol[1]:
                self._dispose_symbol_entry(symbol, self.view.symbols_view_recent)
                self.recent_details.remove(symbol)
        if save:
            self.save_recent()

    def add_recent_symbol(self, new_item, save=True):
        new_item = self._as_entry(new_item)
        for item in [item for item in self.recent]:
            if item[1] == new_item[1]:
                self.remove_recent_symbol(item, save=False)
        # 用 while 而不是 if：原实现只裁一次，一旦列表因格式不一致多出条目
        # 就永远停在上限之上。
        while len(self.recent) >= 20:
            self.remove_recent_symbol(self.recent[0], save=False)

        self.recent.append(new_item)
        self.add_recent_symbol_to_flowbox(new_item)
        if save:
            self.save_recent()

    def add_recent_symbol_to_flowbox(self, item):
        # 共用 _append_symbol_to_flowbox 构建/插入逻辑；仅在 attrib 缺失时
        # 走 Recent 专属的清理路径（从 recent 列表移除过期条目）。
        if self._append_symbol_to_flowbox(
                item, self.view.symbols_view_recent, self.recent_details) is None:
            self.remove_recent_symbol(item)

    def _append_symbol_to_flowbox(self, item, target_flowbox, details_list):
        '''构建符号按钮并插入指定 flowbox。Recent 与 Favorites 共用。

        原实现 add_recent_symbol_to_flowbox / add_favorite_symbol_to_flowbox
        有约 50 行完全重复的代码（XML 属性取值、图标创建、tooltip 拼接、
        hover 预览挂载、FlowBoxChild 包装），仅 flowbox 目标与 details
        列表不同。提取为本方法后，两处调用各剩 2-3 行。

        返回插入的 symbol 条目（6 元素 list）以与原 symbol 结构兼容；
        若 attrib 缺失（category/command 在 XML 中找不到），返回 None，
        由调用方决定如何清理过期条目（Recent 调 remove_recent_symbol，
        Favorites 调 remove_favorite_symbol）。
        '''
        (category, command) = item
        attrib = self._get_symbol_attrib(category, command)
        if attrib is None:
            return None
        # 属性缺项/非数字（手改过的 XML、旧版本残留）不能让整个面板构建炸掉：
        # 当作「查不到」处理，由调用方清理该条目。
        try:
            icon_name = attrib['file'].rsplit('.')[0]
            original_width = int(attrib.get('original_width', 10))
            original_height = int(attrib.get('original_height', 10))
        except (KeyError, ValueError):
            return None
        symbol = [icon_name, attrib['command'], attrib.get('package', None), original_width, original_height]
        size = max(symbol[3], symbol[4])

        image = Gtk.Image(icon_name='sidebar-' + symbol[0] + '-symbolic')
        image.set_pixel_size(UIZoomManager.scale_px(int(size * 1.5)))
        tooltip_text = symbol[1]
        if symbol[2] != None:
            tooltip_text += ' (' + _('Package') + ': ' + symbol[2] + ')'
        image.set_tooltip_text(tooltip_text)

        button = Gtk.Button(child=image)
        button.add_css_class('flat')
        # 点击不抢焦点：符号按钮是「往编辑器里插一段文本」的输入类按钮，
        # 焦点必须留在编辑器里，否则 GtkSourceView 不再绘制插入光标（用户
        # 看到的就是「光标消失」）。用 focus-on-click 而不是 can-focus，
        # 键盘可达性不受影响（ui-guidelines「按钮不得关闭键盘可达」）。
        button.set_focus_on_click(False)
        button.set_tooltip_text(tooltip_text)
        button.update_property([Gtk.AccessibleProperty.LABEL], [_('Insert') + ' ' + symbol[1]])
        # 悬停时弹出放大预览（放大版符号 + LaTeX 命令 + 收藏切换按钮）。
        # Recent 与 Favorites 共用同一预览组件，仅 folder 与 favorite 回调不同。
        attach_symbol_hover_preview(button, symbol)
        # 右键上下文菜单：Insert / Add to Favorites / Copy LaTeX Command。
        attach_symbol_context_menu(
            button, symbol, folder=category,
            insert_func=self._context_insert_symbol,
            copy_func=self._context_copy_symbol,
            favorite_state_func=self.is_favorite_symbol,
            favorite_toggle_func=self.toggle_favorite_symbol)
        child = Gtk.FlowBoxChild()
        child.set_child(button)
        # FlowBox 的 child 同样不该在点击时接管焦点（FlowBox 会自行把焦点
        # 拨到 child 上，同样会让编辑器丢光标）。
        child.set_focus_on_click(False)
        # 点击只需 (category_folder, command) 即可重新插入并更新 recency / 收藏。
        child.symbol_data = (category, command)
        # 插入走 GtkButton::clicked，而不是 FlowBox 的 child-activated：见
        # _wire_symbol_button 的长注释（FlowBox 会吃掉指针轻微漂移的点击）。
        self._wire_symbol_button(button, child.symbol_data)
        symbol.append(child)
        details_list.append(symbol)

        target_flowbox.insert(child, 0)
        self.view.queue_draw()
        return symbol

    # --- Favorites ---
    # 与 Recent 平行：存储 (category_folder, command)，渲染逻辑与 Recent 一致，
    # 但点击/悬停预览都基于 (folder, command)，且 hover 气泡提供收藏切换按钮。

    def update_favorites_widget(self):
        for entry in list(self.favorites_details):
            self._dispose_symbol_entry(entry, self.view.symbols_view_favorites)
        self.favorites_details = list()
        for item in list(self.favorites):
            self.add_favorite_symbol_to_flowbox(item)

    def add_favorite_symbol(self, new_item):
        new_item = self._as_entry(new_item)
        # 去重：已收藏则忽略（保持首次收藏顺序）。O(1) set 查重替代线性扫描。
        if new_item[1] in self._favorites_commands:
            return
        self._favorites_commands.add(new_item[1])
        self.favorites.append(new_item)
        self.add_favorite_symbol_to_flowbox(new_item)
        self.view.favorites_group.set_visible(True)
        self.save_favorites()

    def remove_favorite_symbol(self, item):
        item = self._as_entry(item)
        # 按命令匹配而不是 `item in self.favorites`：旧记录是 JSON 读回来的
        # list，与运行时 tuple 永不相等，取消收藏会静默失败（重启又出现）。
        for entry in [entry for entry in self.favorites if entry[1] == item[1]]:
            self.favorites.remove(entry)
        self._favorites_commands.discard(item[1])
        for symbol in [symbol for symbol in self.favorites_details]:
            if item[1] == symbol[1]:
                self._dispose_symbol_entry(symbol, self.view.symbols_view_favorites)
                self.favorites_details.remove(symbol)
        if len(self.favorites) == 0:
            self.view.favorites_group.set_visible(False)
        self.save_favorites()

    def toggle_favorite_symbol(self, folder, command):
        '''右键菜单的收藏开关：推迟到 idle 执行。

        菜单的 anchor 按钮就在 Favorites 列表里，在该 PopoverMenu 的动作
        分发栈上同步删掉它，等于把正在派发事件的弹层（连同锚点）拆了——
        与 docs/dev/gtk-pitfalls.md §2.6 的段错误同一类。
        '''
        GLib.idle_add(self._apply_favorite_toggle, (folder, command))
        return True

    def _apply_favorite_toggle(self, item):
        folder, command = item
        if command in self._favorites_commands:
            self.remove_favorite_symbol((folder, command))
        else:
            self.add_favorite_symbol((folder, command))
        return False

    def is_favorite_symbol(self, folder, command):
        return command in self._favorites_commands

    def save_favorites(self):
        ServiceLocator.get_settings().set_value('app_favorite_symbols', 'symbols', list(self.favorites))

    def save_recent(self):
        # 最近符号按文档区分：直接改写当前活动文档的 recent_symbols。文档对象
        # 持有该列表的引用（self.recent 即 document.recent_symbols），这里负责
        # 持久化——仅 filename 非空（有状态文件）才落盘，未保存文档只存内存。
        # 注：不再写入全局 app_recent_symbols（见 symbols_page.py 顶部说明）。
        document = self.workspace.get_active_document()
        if document is not None:
            DocumentSettings.save_document_state(document)

    def add_favorite_symbol_to_flowbox(self, item):
        # 共用 _append_symbol_to_flowbox；attrib 缺失时走 Favorites 专属清理。
        if self._append_symbol_to_flowbox(
                item, self.view.symbols_view_favorites, self.favorites_details) is None:
            self.remove_favorite_symbol(item)

    def build_symbols(self):
        '''Make all buttons that are still missing.'''
        if self._build_idle_id is not None:
            GLib.source_remove(self._build_idle_id)
            self._build_idle_id = None
        for symbols_view in self.view.symbols_views:
            self._build_symbols_of(symbols_view, len(symbols_view.unbuilt))

    def _build_next_symbols(self):
        end = time.monotonic() + self.BUILD_TIME
        for symbols_view in self.view.symbols_views:
            while symbols_view.unbuilt:
                self._build_symbols_of(symbols_view, 5)
                if time.monotonic() >= end:
                    return GLib.SOURCE_CONTINUE
        self._build_idle_id = None
        return GLib.SOURCE_REMOVE

    def _build_symbols_of(self, symbols_view, count):
        '''主列表符号按钮：创建后立即挂载点击、hover 预览与右键菜单。

        Recent / Favorites 列表的按钮在 _append_symbol_to_flowbox 中创建，已直接
        挂载，无需重复。
        '''
        folder = symbols_view.symbol_folder
        for child in symbols_view.build_symbols(count):
            button = child.get_child()
            symbol = child.symbol_data
            self._wire_symbol_button(button, (folder, symbol[1]))
            attach_symbol_hover_preview(button, symbol)
            attach_symbol_context_menu(
                button, symbol, folder=folder,
                insert_func=self._context_insert_symbol,
                copy_func=self._context_copy_symbol,
                favorite_state_func=self.is_favorite_symbol,
                favorite_toggle_func=self.toggle_favorite_symbol)

    def _context_insert_symbol(self, folder, command):
        '''右键菜单「Insert」：与左键一致——插入符号并把本次使用记为最近符号。'''
        self._insert_symbol(folder, command)

    def _context_copy_symbol(self, command):
        '''右键菜单「Copy LaTeX Command」：把 LaTeX 命令复制到系统剪贴板。'''
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(command)
        main_window = ServiceLocator.get_main_window()
        toast_overlay = getattr(main_window, 'toast_overlay', None)
        if toast_overlay is not None:
            toast = Adw.Toast.new(_('Copied to clipboard'))
            toast.set_timeout(2)
            toast_overlay.add_toast(toast)

    def on_scroll_or_resize(self, *args):
        # 原 prev/next 按钮敏感度计算已随按钮移除，仅剩 section label 更新。
        sections = self.get_visible_sections()
        self.update_section_label(sections)

    def get_visible_sections(self):
        """返回 [(title, absolute_y), ...]，含所有 visible group 的内容绝对 Y 坐标。"""
        result = list()
        for group in self.view.labels:
            if not group.get_visible():
                continue
            title = group.get_title()
            y = group.get_allocation().y
            result.append((title, y))
        return result

    def get_section_offsets(self):
        return [y for (title, y) in self.get_visible_sections()]

    def get_current_section_title(self, sections=None):
        """返回当前滚动到视口顶部的分区标题；视口顶部位于第一段之前时返回首段标题。

        接收已取的 visible_sections（绝对 Y），避免重复调用 get_visible_sections。
        """
        if sections is None:
            sections = self.get_visible_sections()
        if len(sections) == 0:
            return ''
        scrolling_offset = self.view.scrolled_window.get_vadjustment().get_value()
        current = sections[0][0]
        for title, y in sections:
            if y <= scrolling_offset + 1:
                current = title
            else:
                break
        return current

    def update_section_label(self, sections=None):
        # 分类档位高亮同步：仅变化时拨档，避免每帧触发 ToggleGroup 无谓重绘
        current_title = self.get_current_section_title(sections)
        if current_title != self._current_section_title:
            self._current_section_title = current_title
            self.update_active_toggle(current_title)

    def _init_category_switcher(self):
        """绑定分类档位：点击滚动到对应分类；建 title → toggle name 映射。"""
        # 分类 group 的 title 是翻译后的 label，toggle name 是 symbol folder，
        # 建一次映射供滚动同步高亮查用。Recent 档的 name 是固定常量（它不是
        # 符号目录，见 symbols_page_viewgtk.RECENT_TOGGLE_NAME）。
        self._title_to_toggle_name = {
            label: folder
            for folder, icon, label, width in self.view.symbols_lists
        }
        self._title_to_toggle_name[_('Recent')] = symbols_page_view.RECENT_TOGGLE_NAME
        self.view.category_switch_group.connect(
            'notify::active', self._on_category_toggle_activated)

    def _on_category_toggle_activated(self, group, pspec):
        if self._syncing_category:
            return
        name = group.get_active_name()
        if name is None:
            return
        for group_widget in self.view.labels:
            # 隐藏的分区（空 Recent / 无收藏的 Favorites）没有落点，点击不应
            # 滚动到别处或拨到无效高亮。
            if not group_widget.get_visible():
                continue
            title = group_widget.get_title()
            if self._title_to_toggle_name.get(title) == name:
                self._syncing_category = True
                try:
                    self.scroll_view(group_widget.get_allocation().y)
                finally:
                    self._syncing_category = False
                return

    def update_active_toggle(self, section_title):
        """按当前滚动所在分区拨高亮档位。

        Recent 有独立档位（空 Recent 时分组隐藏，但静态档位仍可点：按可见
        分区查找落点，找不到就保持当前高亮）；Favorites 无档位（无收藏时整组
        隐藏，静态档位会指向不存在的分区），滚动到该组时保持最近一次高亮
        不变（ToggleGroup 空态 active_name 行为不对称，见 adw-toggle-banner-api）。
        """
        name = self._title_to_toggle_name.get(section_title)
        if name is None:
            return
        self._syncing_category = True
        try:
            self.view.category_switch_group.set_active_name(name)
        finally:
            self._syncing_category = False

    def scroll_next_section(self):
        # 不再对应按钮点击（按钮已删），仅供 Alt+Down 快捷键调用。
        scrolling_offset = self.view.scrolled_window.get_vadjustment().get_value()

        for label_offset in self.get_section_offsets():
            if scrolling_offset < label_offset:
                self.scroll_view(label_offset)
                break

    def scroll_prev_section(self):
        # 仅供 Alt+Up 快捷键调用，见 scroll_next_section 注释。
        scrolling_offset = self.view.scrolled_window.get_vadjustment().get_value()

        for label_offset in reversed([0] + self.get_section_offsets()):
            if scrolling_offset > label_offset:
                self.scroll_view(label_offset)
                break

    def reset_search(self):
        self.view.search_entry.set_text('')
        if self._search_idle_id is not None:
            GLib.source_remove(self._search_idle_id)
            self._search_idle_id = None
        if self._filter_words:
            self.filter_sections()

    def get_best_match(self, text):
        '''The symbol to insert for a search text, as (folder, command).

        ``gamma`` also finds ``\\Gamma`` and ``\\digamma``: an exact name comes
        first, then the same name in other capitals, then names starting with
        the text, then the rest in the order of the lists.
        '''
        words = text.lower().split()
        if not words:
            return None
        text = text.strip().lstrip('\\')
        best = None
        for symbols_view in self.view.symbols_views:
            for symbol in symbols_view.symbols:
                if not self._symbol_matches_search(symbol, words):
                    continue
                name = symbol[1].lstrip('\\')
                rank = (name != text, name.lower() != text.lower(),
                        not name.lower().startswith(text.lower()))
                if best is None or rank < best[0]:
                    best = (rank, (symbols_view.symbol_folder, symbol[1]))
        return None if best is None else best[1]

    def insert_best_match(self):
        match = self.get_best_match(self.view.search_entry.get_text())
        return match is not None and self._insert_symbol(*match)

    def on_search_changed(self, entry):
        # 去抖：取消上一次待执行的过滤，150ms 停顿后合并为一次 filter_sections。
        if self._search_idle_id is not None:
            GLib.source_remove(self._search_idle_id)
        self._search_idle_id = GLib.timeout_add(150, self._do_filter_sections)
        return True

    def _do_filter_sections(self):
        self._search_idle_id = None
        self.filter_sections()
        return False

    def filter_sections(self):
        any_symbols_found = False
        search_active = self.view.search_entry.get_text().strip() != ''

        search_words = self.view.search_entry.get_text().lower().split()
        self._filter_words = search_words
        self.build_symbols()
        # labels / placeholders 除主分类外还含 Favorites、Recent 两个分组，
        # 故主分类 i 对应的 group 索引需跳过它们。原实现直接用 labels[i]，会
        # 错位把 Favorites/Recent 的可见性误判为主分类，且漏掉最后一个主分类。
        offset = len(self.view.labels) - len(self.view.symbols_views)
        for i, symbols_view in enumerate(self.view.symbols_views):
            symbols_view.visible_symbols = []

            for symbol in symbols_view.symbols:
                child = symbol[5]
                symbol_found = True
                for word in search_words:
                    # 同时按图标名（symbol[0]，如 'alpha'）与 LaTeX 命令
                    #（symbol[1]，如 '\alpha'）匹配，输入 'alpha' 或 '\alpha'
                    # 均可命中。任一词不命中即整体不命中，break 短路。
                    if word not in symbol[0].lower() and word not in symbol[1].lower():
                        symbol_found = False
                        break
                # 用 set_visible 替代原 remove + insert：所有 child 在 init 时
                # 已插入 FlowBox，过滤时仅切换可见性，避免每次搜索数百次
                # remove/insert 触发布局重排。FlowBox 跳过不可见 child。
                child.set_visible(symbol_found)
                if symbol_found:
                    symbols_view.visible_symbols.append(symbol)

            symbols_found = (len(symbols_view.visible_symbols) > 0)
            any_symbols_found |= symbols_found
            symbols_view.set_visible(symbols_found)
            self.view.labels[i + offset].set_visible(symbols_found)
            self.view.placeholders[i + offset].set_visible(symbols_found)

        # Recent / Favorites 分组的可见性：搜索时按命中与否隐藏，搜索清空后
        # 必须还原。原实现只在 search_active 分支里 set_visible，清空搜索词时
        # 不还原——搜过一次没命中的 Favorites 分组此后就一直消失（Recent 同理），
        # 直到页面重建才回来。
        for section_idx in [0, 1]:  # Recent, Favorites
            section = self.view.labels[section_idx]
            if search_active:
                section_found = any(
                    self._symbol_matches_search(sym, search_words)
                    for sym in (self.recent_details if section_idx == 0 else self.favorites_details)
                )
                any_symbols_found |= section_found
                section.set_visible(section_found)
            elif section_idx == 0:
                # Recent 空时整组隐藏（与 _sync_recent_group_visibility 一致）。
                section.set_visible(
                    self.view.symbols_view_recent.get_first_child() is not None)
            else:
                # Favorites 无收藏时整组隐藏（与 __init__ 一致）。
                section.set_visible(len(self.favorites) > 0)

        # 搜索激活时隐藏分类档位行（分区跳转对过滤结果无意义）。
        self.view.category_toolbar.set_visible(
            not search_active or any_symbols_found)

        if search_active and not any_symbols_found:
            self.view.search_entry.add_css_class('error')
            self.view.content_stack.set_visible_child_name('no-results')
        else:
            self.view.search_entry.remove_css_class('error')
            self.view.content_stack.set_visible_child_name('content')

    def _symbol_matches_search(self, symbol, search_words):
        """检查单个 symbol 是否匹配搜索词列表。"""
        if not search_words:
            return True
        for word in search_words:
            if word not in symbol[0].lower() and word not in symbol[1].lower():
                return False
        return True

    def on_symbols_view_size_allocate(self, *arguments):
        for symbols_view in self.view.symbols_views:
            allocation = symbols_view.get_allocation()
            if symbols_view.size != (allocation.width, allocation.height):
                symbols_view.size = (allocation.width, allocation.height)

        view = self.view.symbols_view_recent
        allocation = view.get_allocation()
        if self.recent_view_size != (allocation.width, allocation.height):
            self.recent_view_size = (allocation.width, allocation.height)

    def _get_scrolled_window(self):
        return self.view.scrolled_window
