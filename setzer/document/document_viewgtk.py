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
from gi.repository import Gtk, Adw, GLib, Graphene
from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import animation_prefs
from setzer.helpers.split_widths import EDITOR_MIN_WIDTH
from setzer.helpers.ellipsize import ellipsize_middle
from setzer.helpers import scroll_anchor
from setzer.helpers import path as path_helpers
from setzer.settings.document_settings import DocumentSettings
from setzer.document.update_matching_blocks.begin_end_match import is_in_line_comment


def _iter_is_literal(document, text_iter, line_text=None):
    '''text_iter 是否位于 % 注释或 verbatim / lstlisting 等字面环境。'''
    is_literal = getattr(document, 'is_in_literal_context', None)
    if callable(is_literal):
        return is_literal(text_iter)
    if line_text is None:
        line_text = document.get_line(text_iter.get_line())
    return is_in_line_comment(line_text, text_iter.get_line_offset())


def _line_is_literal(document, buffer, line_number):
    '''整行是否属于字面环境（探测行首第一个非空白字符处）。'''
    found, line_start = buffer.get_iter_at_line(line_number)
    if not found:
        return False
    line_text = document.get_line(line_number)
    stripped_len = len(line_text) - len(line_text.lstrip())
    probe = line_start.copy()
    probe.forward_chars(min(stripped_len + 1, len(line_text)))
    return _iter_is_literal(document, probe, line_text)


class _EditorBoxLayout(Gtk.BoxLayout):
    '''DocumentView 的分配钩子：在子项分配前后校正编辑器滚动锚点。

    Gtk.Box 自带 layout manager；GTK4 在 widget 有 layout manager 时走
    layout manager 分配、**不再调用** widget 子类的 do_size_allocate vfunc
    （见 docs/dev/gtk-pitfalls.md 3.3，ShortcutsBar 也踩过）。侧栏开合逐帧
    改编辑器列宽，只有这里每帧可靠进入，所以锚点逻辑挂在这里。
    '''

    def do_allocate(self, widget, width, height, baseline):
        # 分配与重排期间 GTK 自己也会改 vadjustment（value-changed），那不算
        # 用户滚动，不能据此丢弃锚点。先置位再读几何：捕获时的布局验证也
        # 可能触发调整值变化。
        widget._in_size_allocate = True
        try:
            widget._before_editor_allocate(width)
            Gtk.BoxLayout.do_allocate(self, widget, width, height, baseline)
        finally:
            widget._after_editor_allocate(width)


class DocumentView(Gtk.Box):

    def __init__(self, document):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.HORIZONTAL)
        # 与 workspace_viewgtk 的窄窗折叠阈值共用同一下限（split_widths）。
        self.set_size_request(UIZoomManager.scale_px(EDITOR_MIN_WIDTH), -1)
        self.add_css_class('document')

        # 宽度变化期间的滚动锚点：(字符偏移, 该字符显示行内的像素偏移)。
        # 整个开合/缩放过程中复用同一个锚点；用户滚动（value-changed）代表
        # 已重新定位，届时丢弃锚点，下一次宽度变化重新捕获。
        self._scroll_anchor = None
        self._source_width_before = 0
        self._anchor_candidate = None
        self._allocation_last_width = None
        self._anchor_settle_id = None
        self._in_size_allocate = False
        # 自动换行下打开左栏（编辑器变窄）会逐帧改编辑器宽度，GtkSourceView
        # 每帧重新折行并触发多次布局校验，是打开过程掉帧的主要来源。
        # 变窄动画期间把当前可见编辑器画面冻结成纹理覆盖层并暂时隐藏
        # ScrolledWindow，彻底跳过逐帧折行与重绘；结束时再按最终宽度折行
        # 一次并恢复滚动锚点。关闭左栏（变宽）保持原有逐帧换行行为。
        self._sidebar_wrap_freeze_enabled = True
        self._wrap_freeze_width = None
        self._wrap_freeze_anchor = None
        self._wrap_freeze_settle_id = None
        self._wrap_freeze_last_doc_width = None
        self._wrap_freeze_stable_polls = 0
        self._wrap_freeze_picture = None
        self._wrap_freeze_focus = False
        self._freeze_scroll_anchor = None
        self._wrap_freeze_start_doc_width = None
        self._wrap_freeze_moved = False
        # 必须显式替换 Gtk.Box 自带的 layout manager，锚点钩子才有机会执行。
        self.set_layout_manager(_EditorBoxLayout())

        # 外层垂直容器：卡片 + 状态栏上下排列。
        self.outer_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.outer_vbox.set_hexpand(True)

        self.vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.vbox.set_hexpand(True)
        # editor-card：圆角卡片包裹编辑器内容。
        # overflow=HIDDEN 让 source_view 被裁剪到圆角内。
        self.vbox.add_css_class('editor-card')
        self.vbox.set_overflow(Gtk.Overflow.HIDDEN)

        self.source_view = document.source_view
        self.document = document
        self.source_view.set_monospace(True)
        self.source_view.set_smart_home_end(True)
        self.source_view.set_auto_indent(True)

        # LaTeX 感知自动缩进：监听插入文本，在用户按回车时根据上一行
        # 的 \begin / \end 调整缩进。
        self.source_buffer = self.source_view.get_buffer()
        self.source_buffer.connect('insert-text', self.on_insert_text)
        self._indent_anchor_seq = 0

        self.source_view.set_left_margin(UIZoomManager.scale_px(12))
        self.source_view.set_right_margin(UIZoomManager.scale_px(12))

        # 行号交给 GtkSourceView 原生绘制（C 层，零 Python 开销，永不空白/卡顿）。
        # 由 Gutter 在初始化时根据 show_line_numbers 设置启用，见 gutter.py。
        self.source_view.set_show_line_numbers(
            self.document.settings.get_value('preferences', 'show_line_numbers'))

        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_child(self.source_view)
        self.scrolled_window.set_hexpand(True)
        self.scrolled_window.get_vadjustment().connect(
            'value-changed', self._on_editor_scroll_changed)

        # margin：左侧占位框。原生行号已在 source_view 内部绘制，故不再为自绘
        # 行号预留宽度；此处保留极窄占位仅作兼容（宽度由 Gutter 动态设为 0）。
        self.margin = Gtk.Box()
        self.margin.set_hexpand(False)
        self.margin.set_size_request(0, -1)

        self.hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.hbox.append(self.margin)
        self.hbox.append(self.scrolled_window)

        self.overlay = Gtk.Overlay()
        self.overlay.set_vexpand(True)
        self.overlay.set_child(self.hbox)

        # 懒加载失败状态：替换空白编辑器而不是叠加在正文上。文件尚未读入，
        # 这里没有可显示的内容，也不能让用户误以为空缓冲区就是原文件。
        # 状态属于该文档自己的卡片，不是窗口级 Banner；后台加载失败的非活动
        # 标签也能保留它，切回时直接看到完整路径与恢复入口。
        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        self.overlay.set_hexpand(True)
        # Text and side widget (overview map) next to each other.
        self.editor_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.editor_row.append(self.overlay)
        self._side_widget = None
        self.content_stack.add_named(self.editor_row, 'editor')
        self.unavailable_page = Adw.StatusPage()
        self.unavailable_page.set_icon_name('dialog-warning-symbolic')
        self.unavailable_page.set_title(_('Document Unavailable'))
        self.unavailable_page.set_description(
            _('The file could not be loaded. It may have been moved, deleted, '
              'or is temporarily inaccessible.'))
        self.unavailable_path = Gtk.Label()
        self.unavailable_path.add_css_class('caption')
        self.unavailable_path.add_css_class('dimmed')
        self.unavailable_path.set_selectable(True)
        self.unavailable_path.set_max_width_chars(72)
        ellipsize_middle(self.unavailable_path)
        self.unavailable_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        self.unavailable_box.set_halign(Gtk.Align.CENTER)
        self.unavailable_buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.unavailable_buttons.set_halign(Gtk.Align.CENTER)
        self.unavailable_retry_button = Gtk.Button(label=_('Retry'))
        self.unavailable_retry_button.add_css_class('suggested-action')
        self.unavailable_locate_button = Gtk.Button(label=_('Locate…'))
        self.unavailable_buttons.append(self.unavailable_retry_button)
        self.unavailable_buttons.append(self.unavailable_locate_button)
        self.unavailable_box.append(self.unavailable_path)
        self.unavailable_box.append(self.unavailable_buttons)
        self.unavailable_page.set_child(self.unavailable_box)
        self.content_stack.add_named(self.unavailable_page, 'unavailable')
        animation_prefs.set_transition(
            self.content_stack, Gtk.StackTransitionType.CROSSFADE, 150)
        self.content_stack.set_visible_child_name('editor')
        self._content_unavailable = False

        # Build Log 宿主放在编辑器卡片内部（.editor-card）：sheet 与摘要条
        # 只覆盖卡片范围，并被卡片圆角裁剪。每个文档一个宿主，共用面板由
        # BuildLogPlacement 随活动文档/右栏状态搬到对应宿主上；宿主属性
        # （非模态/无拖拽手柄/全宽）由 BuildLogPanel 在绑定前统一配置。
        self.build_log_host = Adw.BottomSheet()
        self.build_log_host.set_vexpand(True)
        self.build_log_host.set_content(self.content_stack)

        self.vbox.append(self.build_log_host)
        # 状态栏由 StatusBar presenter 创建，document.py 在构造 view 后注入。
        # 此处先占位，document.py 设 self.view.statusbar 后 append。
        self.statusbar = None
        self.outer_vbox.append(self.vbox)
        self.append(self.outer_vbox)

        # 编辑器几何（分配尺寸）变化的观察者。GTK4 的 GtkWidget 没有 width /
        # height 属性，`connect('notify::width', ...)` 不会报错但永不触发
        #（实测：TextView 从 300px 拉到 500px，do_size_allocate 各调一次、
        # notify 零次），也没有 GTK3 的 size-allocate 信号，do_size_allocate
        # 是唯一每帧可靠的几何入口。侧栏开合动画期间本方法每帧被调用一次，
        # gutter（行号需与正文同帧重绘）与 sticky scroll（宽度/margin 跟随）
        # 都从这里取事件。回调签名：callback(width, height)。
        self._size_observers = []
        self._last_allocated_size = None

    def add_size_observer(self, callback):
        self._size_observers.append(callback)

    def remove_size_observer(self, callback):
        try:
            self._size_observers.remove(callback)
        except ValueError:
            pass

    def set_side_widget(self, widget):
        '''Show widget to the right of the text, None removes it.'''
        if self._side_widget is not None:
            self.editor_row.remove(self._side_widget)
        self._side_widget = widget
        if widget is not None:
            self.editor_row.append(widget)
        # The text can be wider than its space for a moment while the width
        # changes. It must not be drawn over the side widget then.
        self.overlay.set_overflow(
            Gtk.Overflow.VISIBLE if widget is None else Gtk.Overflow.HIDDEN)

    def set_statusbar(self, statusbar_widget):
        '''由 document.py 在构造 StatusBar 后调用，将状态栏放在卡片下方。'''
        self.statusbar = statusbar_widget
        self.outer_vbox.append(statusbar_widget)

    def set_content_unavailable(self, unavailable, filename=None):
        '''在编辑器与「文件不可用」状态页之间切换。'''
        self._content_unavailable = bool(unavailable)
        if unavailable:
            path = path_helpers.collapse_home(filename or '')
            self.unavailable_path.set_text(path)
            self.unavailable_path.set_tooltip_text(path)
            self.content_stack.set_visible_child_name('unavailable')
            self.source_view.set_editable(False)
            self.source_view.set_cursor_visible(False)
        else:
            self.content_stack.set_visible_child_name('editor')
            self.source_view.set_editable(True)
            self.source_view.set_cursor_visible(True)

    def do_size_allocate(self, width, height, baseline):
        # 注意：Gtk.Box 自带 layout manager，GTK4 分配时走 layout manager 而
        # **跳过本 vfunc**（docs/dev/gtk-pitfalls.md 3.3）。运行时的每帧几何
        # 钩子是 _EditorBoxLayout.do_allocate；本方法只在无 layout manager 的
        # 等价路径与单测里被执行，不要在这里追加新的运行时逻辑。
        #
        # GTK4 没有 GTK3 的 size-allocate 信号；改为覆写虚方法以在
        # 控件实际分配高度变化时更新 source_view 的底部留白。
        # shortcutsbar 与 document_stack 同处一个垂直 Gtk.Box
        # （workspace_viewgtk.py:65-67），shortcutsbar reflow 改变自身高度时
        # document_stack 分配高度随之变化，本方法会被调用——因此 shortcutsbar
        # 高度变化已覆盖。headerbar 高度变化经 document_stack_wrapper 的
        # margin_top 调整后同样传导到此。
        Gtk.Box.do_size_allocate(self, width, height, baseline)
        # 用 source_view 实际分配高度而非 DocumentView 外层 height：外层
        # 包含状态栏，状态栏高度变化（如换行）会改变编辑区可视高度但外层
        # 不变。取 source_view 高度更准确。
        self._update_bottom_margin(self.source_view.get_allocated_height())
        # 尺寸真的变了才通知观察者。侧栏开合动画期间每帧一次；其余时候
        # do_size_allocate 也会因 baseline/重新分配被反复调用，值比较挡掉。
        size = (width, height)
        if size != self._last_allocated_size:
            self._last_allocated_size = size
            for observer in self._size_observers:
                observer(width, height)

    def _before_editor_allocate(self, width):
        '''子项分配前：抓取本轮分配前的滚动锚点。

        此时 DocumentView 已拿到新宽度，但 source_view 还没被重新分配，
        其布局仍是旧列宽下的结果，正好用来记录「顶部字符 + 行内偏移」。
        '''
        self._source_width_before = self.source_view.get_allocated_width()
        self._anchor_candidate = None
        width_changed = (self._allocation_last_width is not None
                         and width != self._allocation_last_width)
        wraps = True
        get_wrap_mode = getattr(self.source_view, 'get_wrap_mode', None)
        if callable(get_wrap_mode):
            try:
                wraps = int(get_wrap_mode()) != 0
            except (TypeError, ValueError):
                wraps = True
        if getattr(self, '_wrap_freeze_width', None) is not None:
            return
        if (width_changed and wraps and self._scroll_anchor is None
                and self._source_width_before > 0):
            self._anchor_candidate = self._capture_scroll_anchor()

    def begin_sidebar_opening_freeze(self):
        '''打开左侧栏（编辑器变窄）前冻结编辑器画面，避免逐帧折行掉帧。

        必须在外层开始播放动画**之前**调用：此时布局仍是完整的旧宽度，
        抓到的快照与隐藏前的画面一致；整个滑动期间只画一张纹理。
        '''
        if getattr(self, '_wrap_freeze_width', None) is not None:
            return True
        if not getattr(self, '_sidebar_wrap_freeze_enabled', False):
            return False
        wraps = True
        get_wrap_mode = getattr(self.source_view, 'get_wrap_mode', None)
        if callable(get_wrap_mode):
            try:
                wraps = int(get_wrap_mode()) != 0
            except (TypeError, ValueError):
                wraps = True
        if not wraps:
            return False
        if not self._begin_wrap_snapshot_freeze():
            return False
        self._wrap_freeze_width = max(
            1, int(self.source_view.get_allocated_width()))
        self._wrap_freeze_anchor = getattr(self, '_freeze_scroll_anchor', None)
        self._freeze_scroll_anchor = None
        self._wrap_freeze_last_doc_width = None
        self._wrap_freeze_stable_polls = 0
        try:
            self._wrap_freeze_start_doc_width = float(self.get_width())
        except Exception:
            self._wrap_freeze_start_doc_width = None
        self._wrap_freeze_moved = False
        self._scroll_anchor = None
        if self._wrap_freeze_settle_id is None:
            self._wrap_freeze_settle_id = GLib.timeout_add(
                25, self._poll_line_wrap_freeze)
        return True

    def _begin_wrap_snapshot_freeze(self):
        '''把当前编辑器可见区域抓成纹理并盖住，隐藏真实编辑器跳过逐帧重排。'''
        try:
            width = self.overlay.get_width()
            height = self.overlay.get_height()
            if width <= 1 or height <= 1:
                return False
            anchor = self._capture_scroll_anchor()
            native = self.overlay.get_native()
            if native is None:
                return False
            paintable = Gtk.WidgetPaintable.new(self.overlay)
            snapshot = Gtk.Snapshot()
            paintable.snapshot(snapshot, float(width), float(height))
            node = snapshot.to_node()
            if node is None:
                return False
            renderer = native.get_renderer()
            rect = Graphene.Rect().init(0, 0, width, height)
            texture = renderer.render_texture(node, rect)
            if texture is None:
                return False
            picture = Gtk.Picture.new_for_paintable(texture)
            picture.set_content_fit(Gtk.ContentFit.FILL)
            picture.set_halign(Gtk.Align.START)
            picture.set_valign(Gtk.Align.START)
            picture.set_can_shrink(False)
            picture.set_size_request(width, height)
            self.overlay.add_overlay(picture)
            self.overlay.set_measure_overlay(picture, False)
            focus = False
            try:
                focus = bool(self.source_view.has_focus())
            except Exception:
                focus = False
            self._wrap_freeze_picture = picture
            self._wrap_freeze_focus = focus
            self._freeze_scroll_anchor = anchor
            self.scrolled_window.set_visible(False)
            return True
        except Exception:
            self._cleanup_wrap_snapshot_freeze()
            self._freeze_scroll_anchor = None
            return False

    def _cleanup_wrap_snapshot_freeze(self):
        picture = getattr(self, '_wrap_freeze_picture', None)
        self._wrap_freeze_picture = None
        if picture is not None:
            try:
                self.overlay.remove_overlay(picture)
            except Exception:
                pass
        try:
            if not self.scrolled_window.get_visible():
                self.scrolled_window.set_visible(True)
        except Exception:
            pass

    def _poll_line_wrap_freeze(self):
        if self._wrap_freeze_width is None:
            self._wrap_freeze_settle_id = None
            return False
        try:
            width = float(self.get_width())
        except Exception:
            width = 0.0
        if (self._wrap_freeze_start_doc_width is not None
                and abs(width - self._wrap_freeze_start_doc_width) > 0.5):
            self._wrap_freeze_moved = True
        if (self._wrap_freeze_last_doc_width is None
                or abs(width - self._wrap_freeze_last_doc_width) > 0.5):
            self._wrap_freeze_stable_polls = 0
        else:
            self._wrap_freeze_stable_polls += 1
        self._wrap_freeze_last_doc_width = width
        if ((not animation_prefs.is_sidebar_animating())
                or (self._wrap_freeze_moved
                    and self._wrap_freeze_stable_polls >= 2)
                or width <= 0):
            self._wrap_freeze_settle_id = None
            self._thaw_line_wrap_freeze()
            return False
        return True

    def _thaw_line_wrap_freeze(self):
        freeze_anchor = self._wrap_freeze_anchor
        focus = self._wrap_freeze_focus
        self._wrap_freeze_width = None
        self._wrap_freeze_anchor = None
        self._wrap_freeze_last_doc_width = None
        self._wrap_freeze_stable_polls = 0
        self._wrap_freeze_start_doc_width = None
        self._wrap_freeze_moved = False
        self._wrap_freeze_focus = False
        self._cleanup_wrap_snapshot_freeze()
        if freeze_anchor is not None and self._scroll_anchor is None:
            self._scroll_anchor = freeze_anchor
        try:
            self.queue_resize()
        except Exception:
            pass
        if focus:
            try:
                self.source_view.grab_focus()
            except Exception:
                pass

    def _after_editor_allocate(self, width):
        try:
            if getattr(self, '_wrap_freeze_width', None) is not None:
                return
            if self.source_view.get_allocated_width() != self._source_width_before:
                wraps = True
                get_wrap_mode = getattr(self.source_view, 'get_wrap_mode', None)
                if callable(get_wrap_mode):
                    try:
                        wraps = int(get_wrap_mode()) != 0
                    except (TypeError, ValueError):
                        wraps = True
                # 不换行时行高与 y 坐标完全不随列宽变化，不需要真实的
                # get_iter_location/set_value 锚点校验（还会触发调整值和
                # 惰性重排）；侧栏动画每帧都做纯属浪费。
                if wraps:
                    if self._scroll_anchor is None:
                        self._scroll_anchor = self._anchor_candidate
                    if self._scroll_anchor is not None:
                        self._restore_scroll_anchor(self._scroll_anchor)
                        # 此处是同步恢复，TextView 的自动换行布局尚未校验完；
                        # GTK 随后在空闲里重新校验并按自己的锚点再挪位。
                        # 校验后（优先级更高）还需要再对齐一次。
                        self._schedule_scroll_anchor_settle()
        finally:
            self._in_size_allocate = False
            self._anchor_candidate = None
            self._allocation_last_width = width

    def on_insert_text(self, buffer, location_iter, text, text_length):
        '''处理 LaTeX 感知的自动缩进。'''
        # 补全逻辑插入多行片段时已自己缩进（indent_text_with_whitespace_at_iter），
        # 再在这里按 \begin 加一级会把正文多缩进一层。
        if getattr(self.document, '_suppress_auto_indent', False):
            return
        # 打开文件时 set_text 会整篇走一次 insert-text；文档缩进由作者决定，
        # 不能被逐块重排（详见 Document._loading_from_disk）。
        if getattr(self.document, '_loading_from_disk', False):
            return
        if '\n' not in text:
            return
        if not self.document.is_latex_document():
            return
        if _iter_is_literal(self.document, location_iter):
            return

        # idle 回调跑的是信号之后的时刻，裸行号会被连续粘贴或上方编辑顶偏；
        # 用唯一命名 mark 锚定插入起点，回调里再取实际行号。
        self._indent_anchor_seq += 1
        mark_name = 'setzer-indent-anchor-%d' % self._indent_anchor_seq
        buffer.create_mark(mark_name, location_iter, True)
        GLib.idle_add(self._reindent_inserted_block, mark_name,
                      text.count('\n'))

    def _reindent_inserted_block(self, mark_name, line_count):
        '''对插入块内 start_line+1 .. start_line+line_count 逐行链式校正缩进。'''
        if getattr(self.document, '_is_shutdown', False):
            return False
        buffer = self.source_buffer
        mark = buffer.get_mark(mark_name)
        if mark is None:
            return False
        start_line = buffer.get_iter_at_mark(mark).get_line()
        try:
            # 整块修正合成一个撤销步（user_action_group 分组，_set_line_indent 不再自行分组）。
            with self.document.user_action_group():
                for offset in range(1, line_count + 1):
                    if start_line + offset >= buffer.get_line_count():
                        break
                    self._adjust_latex_indent(start_line + offset)
        finally:
            buffer.delete_mark(mark)
        return False

    def _adjust_latex_indent(self, line_number):
        document = self.document

        prev_line = line_number - 1
        if prev_line < 0:
            return
        # verbatim / lstlisting 等字面环境内的示例代码逐字保留：
        # 即使粘贴块自身含 \begin{...}，也不按环境层级改缩进。
        if _line_is_literal(document, self.source_buffer, line_number):
            return

        prev_text = document.get_line(prev_line)
        prev_stripped = prev_text.strip()
        prev_ws = len(prev_text) - len(prev_text.lstrip())

        current_line_text = document.get_line(line_number)
        current_ws = len(current_line_text) - len(current_line_text.lstrip())

        use_spaces = DocumentSettings.get_effective_value(document, document.settings, 'spaces_instead_of_tabs')
        tab_width = DocumentSettings.get_effective_value(document, document.settings, 'tab_width')
        level = tab_width if use_spaces else 1

        # 链式校正：目标值取前一行（可能刚被本轮改过）的最终缩进，块内
        # 多层 \begin 才能逐级累加；普通行不动，保留粘贴内容自带的相对缩进。
        current_stripped = current_line_text.strip()
        if prev_stripped.startswith('\\begin{'):
            ws_len = prev_ws + level
        elif current_stripped.startswith('\\end{'):
            ws_len = max(0, prev_ws - level)
        elif prev_stripped.startswith('\\end{'):
            ws_len = max(0, prev_ws - level)
        else:
            return

        if ws_len != current_ws:
            self._set_line_indent(line_number, ws_len)

    def _set_line_indent(self, line_number, ws_len):
        buffer = self.source_buffer
        found, line_start = buffer.get_iter_at_line(line_number)
        if not found:
            return

        iter_after_ws = line_start.copy()
        while not iter_after_ws.ends_line() and iter_after_ws.get_char() in (' ', '\t'):
            iter_after_ws.forward_chars(1)

        use_spaces = DocumentSettings.get_effective_value(self.document, self.document.settings, 'spaces_instead_of_tabs')
        if use_spaces:
            new_ws = ' ' * ws_len
        else:
            new_ws = '\t' * ws_len

        buffer.delete(line_start, iter_after_ws)
        # delete 会失效 line_start，需重新获取
        line_start = buffer.get_iter_at_line(line_number)[1]
        buffer.insert(line_start, new_ws)

    def _update_bottom_margin(self, height):
        # 底部留白 = 编辑区高度的 30%，夹在 [60, 200] px 之间。
        # 30%：短文档（如 300px 高）得到 90px 余量足以滚动，长文档不会
        # 占据过多空间；200px 上限避免超大窗口留白浪费；60px 下限保证
        # 极小窗口也有最小可滚动区域。与 gedit/VS Code 底部留白经验对齐。
        margin = max(UIZoomManager.scale_px(60),
                     min(int(height * 0.3), UIZoomManager.scale_px(200)))
        current = self.source_view.get_bottom_margin()
        if current != margin:
            self.source_view.set_bottom_margin(margin)

    def _schedule_scroll_anchor_settle(self):
        '''安排一次「校验后」的对齐。

        分配钩子里的恢复发生在 GtkTextView 重新校验换行布局之前，GTK 的
        changed_handler 会在高优先级空闲里按自己的锚点改 vadjustment，
        把同步恢复的结果再挪走一点（自动换行开启时最明显）。这里用默认
        优先级空闲，保证排在校验之后执行。
        '''
        if self._anchor_settle_id is None:
            self._anchor_settle_id = GLib.idle_add(self._settle_scroll_anchor)

    def _settle_scroll_anchor(self):
        self._anchor_settle_id = None
        if self._scroll_anchor is None:
            return False
        self._in_size_allocate = True
        try:
            self._restore_scroll_anchor(self._scroll_anchor)
        finally:
            self._in_size_allocate = False
        return False

    # -- 会话滚动锚点（跨会话持久化） --

    def capture_session_scroll_anchor(self):
        '''采集当前视口顶部的会话锚点（行号 + 行文本 + 行内像素偏移）。

        会话恢复过去只存 vadjustment 的绝对像素偏移，而像素依赖当时的折行
        宽度：窗口宽度一变（换分辨率、拖动窗口边、编辑器字号变化），同样的
        像素落在完全不同的内容上。行号 + 行文本的内容锚点（与代码折叠、书签
        同一套思路）不受折行宽度影响。

        视口顶部未必正好落在某行开头（自动换行下一行占多个显示行），故一并
        记录行内像素偏移。
        '''
        try:
            value = self.scrolled_window.get_vadjustment().get_value()
            line, offset_in_line = self._top_visible_line(value)
            if line is None:
                return None
            return scroll_anchor.ScrollAnchor(
                line, self._line_text(line), offset_in_line)
        except Exception:
            return None

    def _top_visible_line(self, y):
        '视口顶部（缓冲坐标 y）落在第几行，以及行内被卷掉的像素。'
        # 按行几何遍历，而不是 get_iter_at_location：后者在 x=0 处落在左侧
        # 边距里会返回 not found（有左边距时必现），而逐行取 get_iter_location
        # 的几何是稳定的。
        # Start at the line GTK finds there. Going through all lines above it
        # took longer the further down the view was.
        line = self.source_view.get_line_at_y(int(y))[0].get_line()
        line_count = self.source_buffer.get_line_count()
        while line < line_count:
            found, iter_at = self.source_buffer.get_iter_at_line(line)
            if not found:
                break
            rect = self.source_view.get_iter_location(iter_at)
            if rect.y + rect.height > y:
                return line, y - rect.y
            line += 1
        return None, 0.0

    def _line_text(self, line):
        '''返回第 line 行（0-based）的文本（不含换行符）；越界返回 None。'''
        line_count = self.source_buffer.get_line_count()
        if line < 0 or line >= line_count:
            return None
        start = self.source_buffer.get_iter_at_line(line)[1]
        stop = start.copy()
        if not stop.ends_line():
            stop.forward_to_line_end()
        return self.source_buffer.get_text(start, stop, False)

    def _all_line_texts(self):
        '''全文的行文本列表，供内容锚点解析使用。'''
        return [self._line_text(line)
                for line in range(self.source_buffer.get_line_count())]

    def restore_session_scroll_anchor(self, anchor):
        '''按会话锚点恢复视口位置；返回 True 表示恢复成功。

        锚点解析不出目标行（文档被改到该行已不存在）时返回 False，由调用方
        回退到像素偏移恢复。
        '''
        if anchor is None:
            return False
        try:
            line = scroll_anchor.resolve_line(anchor, self._all_line_texts())
            if line is None:
                return False
            # 行内像素偏移相对该行显示行的顶边：取该行首字符的显示行顶边，
            # 加上锚点记录的偏移量，即视口顶部应停的缓冲坐标。
            found, iter_at_line = self.source_buffer.get_iter_at_line(line)
            if not found:
                return False
            rect = self.source_view.get_iter_location(iter_at_line)
            target = rect.y + anchor.offset_in_line
            adjustment = self.scrolled_window.get_vadjustment()
            lower = adjustment.get_lower()
            upper = max(lower, adjustment.get_upper() - adjustment.get_page_size())
            adjustment.set_value(min(max(target, lower), upper))
            return True
        except Exception:
            return False

    def _capture_scroll_anchor(self):
        '''记录视口顶部字符的偏移，以及它在其显示行内被卷掉了多少像素。

        vadjustment.value 与 TextView 内部的 anchor 计算同为缓冲坐标（GTK 的
        value_changed 直接用这个值调 gtk_text_layout_get_line_at_y），因此可以
        原样作为 get_iter_at_location 的 y。x 传 0 会落进行首字符，取它是为了
        不受横向滚动影响；get_iter_location().y 是该字符所在**显示行**的顶边，
        直接相减即行内偏移。
        '''
        value = self.scrolled_window.get_vadjustment().get_value()
        _found, top_iter = self.source_view.get_iter_at_location(0, value)
        rect = self.source_view.get_iter_location(top_iter)
        return (top_iter.get_offset(), value - rect.y)

    def _restore_scroll_anchor(self, anchor):
        char_offset, offset_in_line = anchor
        buffer = self.source_buffer
        char_offset = max(0, min(char_offset, buffer.get_char_count()))
        adjustment = self.scrolled_window.get_vadjustment()
        # set_value 会同步触发 TextView 对屏上区域的校验；换行布局若在这
        # 次校验里又改了行高，GTK 会按自己的「逻辑行 + 像素」锚点再挪一次
        # 值。最多重试两次，让最终位置落在校验后的几何上；亚像素差异
        # （GTK 把值量化到整像素）不再重试。
        for _attempt in range(3):
            rect = self.source_view.get_iter_location(
                buffer.get_iter_at_offset(char_offset))
            lower = adjustment.get_lower()
            upper = max(lower, adjustment.get_upper() - adjustment.get_page_size())
            value = min(max(rect.y + offset_in_line, lower), upper)
            if abs(adjustment.get_value() - value) < 1.0:
                return
            adjustment.set_value(value)
            if abs(adjustment.get_value() - value) < 1.0:
                return

    def _on_editor_scroll_changed(self, adjustment):
        # 程序化恢复与 GTK 自己的校验都会改 vadjustment。收尾空闲还没跑完
        # 时（_anchor_settle_id 非空）说明这一轮宽度变化尚未落定，此时的
        # 变化来自布局校验而非用户操作，不能据此丢弃锚点，否则自动换行
        # 下每帧都会被 GTK 的调整值重新带偏。
        if self._in_size_allocate or self._anchor_settle_id is not None:
            return
        # 快照冻结期间真实编辑器被隐藏，显示/恢复过程触发的调整值变化
        # 不代表用户滚动，保留冻结前锚点用于解冻后恢复位置。
        if getattr(self, '_wrap_freeze_width', None) is not None:
            return
        # 其余情况视为用户滚轮/键盘/程序化跳转：当前位置成为新的基准，
        # 开合前锁定的旧字符失效。
        self._clear_scroll_anchor()

    def _clear_scroll_anchor(self):
        self._scroll_anchor = None
