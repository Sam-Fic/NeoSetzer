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
gi.require_version('GtkSource', '5')
from gi.repository import Gtk, Gdk, GLib, Pango, PangoCairo

import math
import cairo

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.app.color_manager import ColorManager
from setzer.app.font_manager import FontManager
from setzer.app.ui_zoom import UIZoomManager
from setzer.document.ai_annotations.annotation_badge import (
    BADGE_GAP,
    BADGE_HEIGHT,
    BADGE_HORIZONTAL_PADDING,
    BADGE_LINE_NUMBER_GAP,
    badge_size,
    rounded_badge_path,
)
from setzer.helpers.drawing import NEWLINE_SYMBOL_X_SHIFT, NEWLINE_SYMBOL_Y_SHIFT
from setzer.vcs.git_repository import GitRepository, DIFF_LINE_LIMIT


class Gutter(object):

    # 行号拖动选区：指针进入距视口上下边缘该像素数的区域时开始自动滚动；
    # 每次定时器触发滚动约一行高（约 50ms 一次）。
    _LINE_DRAG_EDGE = 16
    _LINE_DRAG_SCROLL_INTERVAL_MS = 50
    # 与 PDF/Sidebar 共用同一套角标外观常量。
    _ANNOTATION_BADGE_HEIGHT = BADGE_HEIGHT
    _ANNOTATION_BADGE_GAP = BADGE_GAP
    _ANNOTATION_BADGE_PADDING = BADGE_HORIZONTAL_PADDING
    _ANNOTATION_LINE_NUMBER_GAP = BADGE_LINE_NUMBER_GAP
    # 折叠/书签图标在各自列内的左右留白（--setzer-spacing-sm），
    # 与行号↔角标的 6px 保持同一节奏。
    _GUTTER_ICON_GAP = 6

    def __init__(self, document, document_view):
        self.document = document
        self.document_view = document_view
        self.source_buffer = document.source_buffer
        self.source_view = document_view.source_view
        self.adjustment = self.document_view.scrolled_window.get_vadjustment()
        self.settings = ServiceLocator.get_settings()
        # Cairo 自绘批注角标的最小高度/内边距/圆角需要按有效 UI 倍率缩放；
        # 不能直接依赖 UIZoomManager 命名空间，AST 单测只抽方法执行。
        self._ui_scale = UIZoomManager.scale_px(100) / 100.0

        self.drawing_area = Gtk.DrawingArea()
        self.drawing_area.set_halign(Gtk.Align.START)
        self.document_view.overlay.add_overlay(self.drawing_area)
        self.drawing_area.set_draw_func(self.draw)

        self.line_numbers_visible = self.settings.get_value('preferences', 'show_line_numbers')
        self.line_numbers_width = None

        self.code_folding_visible = self.document.is_latex_document() and self.settings.get_value('preferences', 'enable_code_folding')
        self.code_folding_width = None

        self.bookmarks_width = None
        self._bookmark_icon_nodes = dict()
        self.annotations_width = 0
        self._annotations_by_line = dict()
        self._annotation_slots = dict()

        self.highlight_current_line = self.settings.get_value('preferences', 'highlight_current_line')

        self.char_width = FontManager.get_char_width(self.source_view)
        self.line_height = FontManager.get_line_height(self.source_view)
        # 行号区小图标专用档位：字号档（em × 0.9，见 ui-guidelines §3.3）。
        # 续行符号、折叠箭头、书签共用这一尺寸，随字号/DPI/编辑器缩放等比变化。
        self.gutter_icon_size = FontManager.get_gutter_icon_size(self.source_view)
        self.total_width = None
        self.cursor_x, self.cursor_y = None, None
        self.hovered_folding_region = None
        self._folding_icon_nodes = dict()
        self._newline_icon_nodes = dict()

        # 行号拖动选区（VS Code 风格）：按住行号纵向拖动，按整行扩展选区。
        # 锚点行在按下时确定；拖动过程中当前行由指针 y 换算，锚点与当前行
        # 之间的所有整行被选中。指针到达视口上下边缘时自动滚动。
        self._line_drag_active = False
        self._line_drag_anchor_line = None
        self._line_drag_start_y = None
        self._line_drag_scroll_direction = 0
        self._line_drag_scroll_id = None

        # Shift+点击行号扩展选区：锚点行是「上一次点击的行号」，Shift+点击
        # 时选中锚点行到本次点击行之间的整行（含两端）。尚未点击过行号时，
        # 以当前光标所在行为锚点——等价于从光标处扩展选区。
        # _range_anchor_expected_cursor_line 记录 gutter 自身选区动作后光标
        # 应处的行号，用于识别「用户另行挪动了光标」并作废过期锚点。
        self._range_anchor_line = None
        self._range_anchor_expected_cursor_line = None
        # Shift+点击是否已经处理过本次按下的选区：为真时拖动手势不得覆盖它。
        self._shift_selection_pending = False

        # 配色缓存：_get_scheme_colors 原实现每帧（draw）对每个可见行都重新
        # 取 style-scheme 并解析一堆 hex 字符串构造 RGBA，纯属浪费。缓存后在
        # notify::style-scheme 时失效（见 on_scheme_changed）。
        self._scheme_colors_cache = None

        # 字体度量缓存：char_width / line_height 仅在字体实际变化时重算。
        # 原实现每次 update_size 都重建 Pango.Layout 并遍历显示行，而
        # update_size 在每次文本/光标/滚动变化时都被调用——是打字期间
        # 的主要无谓开销之一。
        #
        # 仅比对 font_string 不足以检测字体实际变化：__init__ 在 source_view
        # realize 前就调用了 get_line_height/get_char_width，此时 textview.monospace
        # CSS 尚未应用到 widget 的 pango context，拿到的度量要么为零、要么基于
        # 系统默认字体（如 MiWithJBMonoNL 10pt），而非 CSS 指定的字体。font_string
        # 在此过程中并不变化，缓存永不失效，self.line_height 长期为陈旧值。
        #
        # self.char_width / self.line_height 仅用于字符宽度估算、gutter 总宽
        # 计算等，不参与"行内竖直定位"——竖直定位一律使用 draw() 主循环传入
        # 的真实行高（source_view.get_line_yrange().height，含行距）。
        # 之所以要在 update_size + draw 两处都做 font_description 比对，
        # 是因为 self.line_height 缓存的是 realize 前的字体度量，若首帧 draw
        # 早于任何信号触发 update_size，比对能及时用实际字体重算，避免
        # gutter 总宽/字符宽用陈旧值。
        self._last_font_string = FontManager.font_string
        self._last_actual_font_str = None

        self.layout = Pango.Layout(self.source_view.get_pango_context())
        self.layout.set_alignment(Pango.Alignment.RIGHT)
        # 当前行加粗用的独立 Layout。原先只有这一个共享 Layout，循环里对当前行
        # set_markup('<b>')、对其它行 set_text()，两者复用同一 Layout 在 GTK cairo
        # 重绘时偶发加粗属性泄漏，表现为“光标明明在一行，却有多行号被加粗”。
        # 拆成两个 Layout 后，加粗与普通文本互不干扰，不再串扰。
        self.layout_current = Pango.Layout(self.source_view.get_pango_context())
        self.layout_current.set_alignment(Pango.Alignment.RIGHT)
        self.annotation_layout = Pango.Layout(self.drawing_area.get_pango_context())
        self.annotation_layout.set_alignment(Pango.Alignment.CENTER)

        # idle 去抖 id：5 路信号（文档变化/光标移动/滚动/折叠状态）共用一次
        # idle 刷新，避免单次按键触发 on_document_change + on_cursor_change
        # 两路各跑一遍 update_hovered_folding_region + update_size + queue_draw。
        self._refresh_idle_id = None

        self._rebuild_annotation_lines()
        self.update_size()

        self.settings.connect('settings_changed', self.on_settings_changed)
        # 保存 settings 信号连接的回调引用，shutdown 时据此断开。
        # settings 是进程级单例，若不断开，单例会持续持有 gutter 回调引用，
        # 进而通过 gutter 持有 document，导致文档关闭后无法被 GC，且后续
        # 设置变更会调到已失效的 on_settings_changed。
        self._settings_callback = self.on_settings_changed
        self.document.connect('changed', self.on_document_change)
        self.document.connect('cursor_position_changed', self.on_cursor_change)
        self.document.code_folding.connect('folding_state_changed', self.on_folding_state_changed)
        self.document.bookmarks.connect('bookmarks_changed', self.on_bookmarks_changed)
        self.document.ai_annotations.connect('annotations_changed', self.on_annotations_changed)
        self.document.connect('build_diagnostics_changed', self.on_build_diagnostics_changed)
        self.document.connect('chktex_diagnostics_changed', self.on_chktex_diagnostics_changed)
        self.document_view.scrolled_window.get_vadjustment().connect('changed', self.on_adjustment_changed)
        self.document_view.scrolled_window.get_vadjustment().connect('value-changed', self.on_adjustment_value_changed)
        # 编辑器几何变化 → 同帧重绘（见 on_editor_size_changed）。GTK4 的
        # GtkWidget 没有 width/height 属性，notify::width 永不触发，只能走
        # DocumentView.do_size_allocate 的观察者。
        self.document_view.add_size_observer(self.on_editor_size_changed)
        self.source_buffer.connect('notify::style-scheme', self.on_scheme_changed)
        # 自动换行开关改变会改变几何指纹依赖（列宽是否参与行号 y 定位）。
        self.source_view.connect('notify::wrap-mode', self._on_wrap_mode_changed)

        # 注意：gutter 不再挂自己的 EventControllerScroll。编辑器滚动完全由
        # document_controller 的滚动控制器（挂在 scrolled_window 上，CAPTURE
        # 阶段）与 Gtk.ScrolledWindow 原生 kinetic 惯性驱动。gutter 此前额外在
        # overlay 的 drawing_area 上挂第二套滚动控制器，其 on_scroll 里
        # set_kinetic_scrolling(False)+set_value 会打断编辑器的原生惯性，造成
        # 滚动抖动/不跟手。现在改为只跟随 vadjustment 的 value-changed 重绘，
        # 行号栏始终与编辑器同步，滚动交给单一、流畅的原生路径。

        event_controller = Gtk.GestureClick()
        event_controller.connect('pressed', self.on_button_press)
        event_controller.set_button(1)
        self.drawing_area.add_controller(event_controller)

        # 行号拖动选区。GestureDrag 与上面的 GestureClick 可以共存：按下时
        # 两者都会收到事件（GTK 手势组内互不阻断），点击仍由 GestureClick
        # 选中单行，拖动则由这里按整行扩展。drag-begin 在按下瞬间就会触发，
        # 此时 x/y 为按下点，用于判断是否从行号区开始拖动。
        drag_controller = Gtk.GestureDrag()
        drag_controller.set_button(1)
        drag_controller.connect('drag-begin', self.on_line_selection_drag_begin)
        drag_controller.connect('drag-update', self.on_line_selection_drag_update)
        drag_controller.connect('drag-end', self.on_line_selection_drag_end)
        drag_controller.connect('cancel', self.on_line_selection_drag_cancel)
        self.drawing_area.add_controller(drag_controller)

        event_controller = Gtk.EventControllerMotion()
        event_controller.connect('enter', self.on_enter)
        event_controller.connect('motion', self.on_hover)
        event_controller.connect('leave', self.on_leave)
        self.drawing_area.add_controller(event_controller)

        # 悬停诊断行（gutter 色条或整行红/琥珀背景）时显示错误/警告详情。
        # gutter 是覆盖在 source_view 之上的 DrawingArea，只覆盖左侧窄条，
        # 因此两个 widget 都要接 query-tooltip 才能覆盖「标红处」的全部范围。
        self.drawing_area.set_has_tooltip(True)
        self.drawing_area.connect('query-tooltip', self.on_query_tooltip)
        self.source_view.set_has_tooltip(True)
        self.source_view.connect('query-tooltip', self.on_query_tooltip)

        # 离屏缓存：把整个 gutter（背景+行号+折叠+书签+诊断）绘到
        # cairo.ImageSurface，覆盖 [surf_top_doc_y, surf_top_doc_y + surf_h]，
        # surf_h = 视口高 + 2*MARGIN 行缓冲。滚动时优先平移旧 surface（命中）或
        # 增量补绘露出带（patch），避免每帧逐行 Pango 重绘。MARGIN 缓冲带保证
        # 小幅滚动不跨带、不重建；跨带时基于「带顶行」基准平移，向上/向下滚动
        # 均正确覆盖（修复旧版 delta==0 顶部空白 bug）。
        # tuple 末位是几何指纹（编辑器列宽 + 文档总高），详见 _draw_cached_gutter：
        # 自动换行下重排会改变所有行的文档 y，指纹不符必须整块重建。
        self._gutter_cache = None
        self._GUTTER_MARGIN = 15

        # —— Git 行级 diff 标记（#216）——
        # git_marks 取值：
        #   None        无标记（不在 repo / 超大文件降级 / 功能关闭 / diff 未就绪）
        #   'untracked' 文件未被 git 跟踪 → 所有行按新增（绿条）处理
        #   dict        {'added': set(1based), 'modified': set(1based),
        #                'deleted_after': set(1based)}，来自共享 GitRepository
        self.git_repo = None
        self.git_marks = None
        self._git_colors_cache = None
        self._setup_git_diff()

    def on_query_tooltip(self, widget, x, y, keyboard_mode, tooltip):
        '''鼠标悬停批注角标或诊断行时返回对应描述文本。'''
        if widget is self.drawing_area and self.get_cursor_area(x) == 'annotations':
            annotation = self._annotation_at_widget(x, y)
            if annotation is not None:
                tooltip.set_text(self.document.ai_annotations.get_tooltip_text(annotation))
                return True
        # gutter 上的 (x, y) 落在左侧窄条，x 对定位行无用：用 source_view
        # 把 (0, y) 映射到该行文本。悬停坐标是部件坐标，而 GTK4 的
        # get_iter_at_location 要求 buffer 坐标，须先转换——否则滚动后
        # 悬停行与实际解析行错位（相差一个滚动量）。
        if widget is self.drawing_area:
            buffer_x, buffer_y = self.source_view.window_to_buffer_coords(
                Gtk.TextWindowType.WIDGET, 0, y)
        else:
            buffer_x, buffer_y = self.source_view.window_to_buffer_coords(
                Gtk.TextWindowType.WIDGET, x, y)
        found, text_iter = self.source_view.get_iter_at_location(buffer_x, buffer_y)
        if not found:
            return False

        line = text_iter.get_line() + 1
        bd = self.document.build_diagnostics
        error_msgs = bd.error_messages.get(line)
        warning_msgs = bd.warning_messages.get(line)
        # chktex 实时检查的行级消息与编译诊断并列展示（各有前缀区分）。
        linter = getattr(self.document, 'chktex', None)
        chktex_msgs = linter.messages.get(line) \
            if linter is not None and linter.enabled else None
        if error_msgs is None and warning_msgs is None and chktex_msgs is None:
            return False

        # 同行既有错误又有警告时，两类内容一并列出（错误在前、警告在后），
        # 即便编辑器/gutter 因「错误优先」只显红色，气泡也不丢失警告信息。
        parts = []
        if error_msgs:
            parts.append('Error:\n' + '\n'.join(error_msgs))
        if warning_msgs:
            parts.append('Warning:\n' + '\n'.join(warning_msgs))
        if chktex_msgs:
            parts.append('chktex:\n' + '\n'.join(chktex_msgs))
        tooltip.set_text('\n\n'.join(parts))
        return True

    def shutdown(self):
        """文档关闭时由 Document.shutdown 调用。断开 settings 单例信号连接、
        取消挂起的 idle 回调和减速动画 timeout。

        settings 是进程级单例，不断开会导致单例持续持有 gutter 回调引用，
        进而通过 gutter 持有 document，文档对象无法被 GC 回收，且后续设置
        变更会调到已失效的 on_settings_changed（访问已销毁的 drawing_area）。
        """
        try:
            self.settings.disconnect('settings_changed', self._settings_callback)
        except (TypeError, KeyError, AttributeError):
            pass

        try:
            self.document.bookmarks.disconnect('bookmarks_changed', self.on_bookmarks_changed)
        except (TypeError, KeyError, AttributeError):
            pass
        try:
            self.document.ai_annotations.disconnect('annotations_changed', self.on_annotations_changed)
        except (TypeError, KeyError, AttributeError):
            pass

        if self._refresh_idle_id is not None:
            GLib.source_remove(self._refresh_idle_id)
            self._refresh_idle_id = None

        self._stop_line_drag_autoscroll()

        self.document_view.remove_size_observer(self.on_editor_size_changed)

        # 断开共享 GitRepository（进程级缓存单例）与文档信号，避免单例
        # 持有 gutter → document 引用阻碍 GC。
        self._teardown_git_diff()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter

        # 行号显隐/当前行高亮/折叠 改变 gutter 静态内容，离屏缓存需失效。
        if item in ('show_line_numbers', 'highlight_current_line', 'enable_code_folding'):
            self._gutter_cache = None

        if item == 'show_line_numbers':
            self.line_numbers_visible = self.settings.get_value('preferences', 'show_line_numbers')
            self.update_hovered_folding_region()
            self.update_size()
            self.drawing_area.queue_draw()

        if item == 'highlight_current_line':
            self.highlight_current_line = self.settings.get_value('preferences', 'highlight_current_line')
            self.drawing_area.queue_draw()

        if item == 'enable_code_folding':
            self.code_folding_visible = self.document.is_latex_document() and self.settings.get_value('preferences', 'enable_code_folding')
            self.update_hovered_folding_region()
            self.update_size()
            self.drawing_area.queue_draw()

        if item in ('git_integration', 'git_gutter_diff') or item is None:
            # Git 开关变化 / 整表重置：关→断开连接清空标记；开→重新建立
            # （文档可能此时已在 repo 内）。两种情况都失效缓存并重绘。
            self._teardown_git_diff()
            self._setup_git_diff()
            self._gutter_cache = None
            self.drawing_area.queue_draw()

        if section == 'preferences' and item in ('ai_fix_enabled', None):
            # None = 整表重置。同步重建（不走 idle），避免角标晚一帧消失。
            # 离屏缓存的几何指纹不含角标宽度，必须一并失效。
            self._gutter_cache = None
            self._rebuild_annotation_lines()
            self.update_size()
            self.drawing_area.queue_draw()

    def on_document_change(self, document):
        self._schedule_refresh()

    def on_scheme_changed(self, buffer, pspec):
        self._scheme_colors_cache = None
        self._git_colors_cache = None
        self._gutter_cache = None
        self.drawing_area.queue_draw()

    def on_cursor_change(self, document):
        self._schedule_refresh()
        # 光标被挪到别处 → 行号锚点过期，后续 Shift+点击行号改用光标行。
        self._invalidate_range_anchor_if_cursor_moved()

    def on_adjustment_value_changed(self, adjustment):
        '''滚动时必须立即重绘 gutter，否则行号/高亮会滞后 source_view 一帧。

        滚动信号频率高且不需要去抖：每次 value-changed 都直接 queue_draw，
        与 source_view 的滚动完全同步。其余信号（文档变化、光标移动等）
        仍走 _schedule_refresh() 的 idle 去抖路径。
        '''
        self.update_hovered_folding_region()
        self.drawing_area.queue_draw()

    def on_adjustment_changed(self, adjustment):
        '''竖直调整范围变化（重排/缩放/修改）只需重绘，不要清离屏缓存。

        缓存是否仍然有效由 _draw_cached_gutter 的几何指纹（换行时含列宽、
        始终含文档总高与 scale）判定；这里顺带清缓存会让侧栏动画中每次
        宽度/重排触发的 'changed' 都退化为整块重建。悬停折叠区不在缓存内，
        照常刷新即可。'''
        self.update_hovered_folding_region()
        self.drawing_area.queue_draw()

    def on_editor_size_changed(self, width, height):
        '''编辑器分配尺寸变化时立即重绘 gutter（理由同 on_adjustment_value_changed）。

        gutter 是覆盖在 source_view 上的 DrawingArea，自身尺寸请求恒定
        （total_width + left_margin），高由 overlay 撑满。开启自动换行时，
        侧栏开合动画每帧改变编辑器列宽 → GtkTextView 把整篇文档的显示行
        失效重排 → 正文行 y 全变；但 drawing_area 既没被标脏、尺寸也没变，
        GTK 会直接复用它上一帧缓存的 render node，行号于是停在旧位置，
        直到 adjustment 'changed' 的 idle 去抖路径补一次 queue_draw 才追上
        ——正是「行号慢正文一拍」。这里在分配阶段同步标脏，让行号与正文
        落在同一帧；离屏 surface 是否重建交给 _draw_cached_gutter 的几何
        指纹判定，不在此处清缓存。

        不换行（Gtk.WrapMode.NONE == 0）时列宽不影响任何行的 y 坐标，
        侧栏动画每帧只是改列宽；此时无需标脏重绘，离屏缓存可全程命中。
        '''
        get_wrap_mode = getattr(self.source_view, 'get_wrap_mode', None)
        if callable(get_wrap_mode) and int(get_wrap_mode()) == 0:
            return
        self.drawing_area.queue_draw()

    def _on_wrap_mode_changed(self, *_args):
        self.drawing_area.queue_draw()

    def on_folding_state_changed(self, code_folding):
        self._schedule_refresh()

    def on_bookmarks_changed(self, bookmarks):
        self._schedule_refresh()

    def on_annotations_changed(self, annotations):
        self._schedule_refresh()

    def on_build_diagnostics_changed(self, document):
        self._schedule_refresh()

    def on_chktex_diagnostics_changed(self, document):
        self._schedule_refresh()

    # —— Git 行级 diff 标记（#216） ——————————————————————————————————

    def _setup_git_diff(self):
        '''连接共享 GitRepository。条件：功能开启 + 文档有文件路径 + 在
        repo 内。否则保持 git_marks=None（不显示任何标记）。'''
        if not self.settings.get_value('preferences', 'git_integration'):
            return
        if not self.settings.get_value('preferences', 'git_gutter_diff'):
            return
        # 打开文件时文档先构造、后设置文件名，此刻 filename 仍为 None；必须在
        # 下面的提前返回之前监听，否则标记永远不会出现。
        self.document.connect('filename_change', self.on_git_filename_change)
        filename = self.document.get_filename()
        if filename is None:
            return
        repo = GitRepository.get_for_path(filename)
        if repo is None:
            return
        self.git_repo = repo
        repo.connect('state_changed', self.on_git_state_changed)
        repo.connect('diff_changed', self.on_git_diff_changed)
        self.document.connect('saved', self.on_document_saved)
        self._update_git_marks()

    def _teardown_git_diff(self):
        '''断开与 GitRepository / 文档信号的连接并清空标记。

        GitRepository 按仓库根缓存且生命周期长于单个文档，不断开会导致
        单例持续持有 gutter → document 引用，文档无法 GC（与 settings
        信号同理，见 shutdown 注释）。'''
        repo = self.git_repo
        if repo is not None:
            repo.disconnect('state_changed', self.on_git_state_changed)
            repo.disconnect('diff_changed', self.on_git_diff_changed)
        try:
            self.document.disconnect('saved', self.on_document_saved)
            self.document.disconnect('filename_change', self.on_git_filename_change)
        except (KeyError, AttributeError):
            pass
        self.git_repo = None
        self.git_marks = None
        self.document.add_change_code('git_marks_changed')

    def _git_diff_enabled(self):
        return (self.settings.get_value('preferences', 'git_integration')
                and self.settings.get_value('preferences', 'git_gutter_diff')
                and self.git_repo is not None)

    def on_git_filename_change(self, document, filename=None):
        '''新建文档首次保存会触发 filename 变化，此时才可能进入 repo 上下文。'''
        self._teardown_git_diff()
        self._setup_git_diff()
        self._gutter_cache = None
        self.drawing_area.queue_draw()

    def on_document_saved(self, document):
        '''保存后磁盘内容变化 → 刷新仓库状态并重取 diff。键入不触发。'''
        if self.git_repo is not None:
            self.git_repo.refresh()

    def on_git_state_changed(self, repo):
        if repo is not self.git_repo:
            return
        self._update_git_marks()

    def on_git_diff_changed(self, repo, filename):
        if repo is not self.git_repo:
            return
        if filename == self.document.get_filename():
            self._update_git_marks()

    def _update_git_marks(self):
        '''重算当前文档的 diff 标记并重绘。

        性能降级：文件超过 DIFF_LINE_LIMIT 行时不逐行映射（git_marks=None），
        Git 面板仍显示文件级状态；diff 变更量超限由 parse_num_diff 标记
        degraded，同样不显示。'''
        if not self._git_diff_enabled():
            self.git_marks = None
        else:
            filename = self.document.get_filename()
            if self.source_buffer.get_line_count() > DIFF_LINE_LIMIT:
                self.git_marks = None
            elif self.git_repo.is_file_untracked(filename):
                # 未跟踪文件：整文件视为新增（与 VS Code gutter 行为一致）
                self.git_marks = 'untracked'
            else:
                self.git_repo.request_file_diff(filename)
                marks = self.git_repo.get_file_diff(filename)
                if marks is not None and marks['degraded']:
                    marks = None
                self.git_marks = marks
        self._gutter_cache = None
        self.drawing_area.queue_draw()
        self.document.add_change_code('git_marks_changed')

    def _get_git_colors(self):
        '''三类 diff 标记色（新增绿/修改蓝/删除红），经 ColorManager 从
        libadwaita 调色板解析，明暗主题自动适配。随 style-scheme 变化失效。'''
        if self._git_colors_cache is not None:
            return self._git_colors_cache
        self._git_colors_cache = (
            ColorManager.get_ui_color('git_added'),
            ColorManager.get_ui_color('git_modified'),
            ColorManager.get_ui_color('git_deleted'),
        )
        return self._git_colors_cache

    def draw_git_diff(self, ctx, line, scroll_base=None):
        '''在行号栏左缘绘制 diff 标记：新增行绿条、修改行蓝条、
        删除点红三角（画在删除位置之后的第一行上）。无标记的行
        先做 O(1) 集合判断并立即返回，不触碰 yrange 计算。'''
        marks = self.git_marks
        if marks is None:
            return
        line_1 = line + 1
        color = None
        deleted_here = False
        if marks == 'untracked':
            color = 0  # 全文件新增
        else:
            if line_1 in marks['added']:
                color = 0
            elif line_1 in marks['modified']:
                color = 1
            elif line_1 in marks['deleted_after']:
                deleted_here = True
        if color is None and not deleted_here:
            return

        added_c, modified_c, deleted_c = self._get_git_colors()
        colors = (added_c, modified_c, deleted_c)

        line_iter = self.source_buffer.get_iter_at_line(line)
        if isinstance(line_iter, tuple):
            line_iter = line_iter[1]
        try:
            yrange = self.source_view.get_line_yrange(line_iter)
        except Exception:
            return
        base = scroll_base if scroll_base is not None else self.adjustment.get_value()
        slot_top = yrange.y - base

        if color is not None:
            # 3px 竖条，与编译诊断色条同位同宽；诊断条在其后绘制，
            # 同行既有 diff 又有错误时错误色优先（与 VS Code 行为一致）。
            ctx.rectangle(0, slot_top, 3, yrange.height)
            Gdk.cairo_set_source_rgba(ctx, colors[color])
            ctx.fill()

        if deleted_here:
            # 红色右指三角，画在删除点之后第一行的左缘中部。
            size = min(7, max(5, round(yrange.height * 0.35)))
            y = slot_top + (yrange.height - size) / 2
            ctx.move_to(0, y)
            ctx.line_to(size * 0.8, y + size / 2)
            ctx.line_to(0, y + size)
            ctx.close_path()
            Gdk.cairo_set_source_rgba(ctx, deleted_c)
            ctx.fill()

    def _schedule_refresh(self):
        '''5 路信号共用一次 idle 刷新。单次按键至少触发 on_document_change +
        on_cursor_change 两路，去抖后只跑一遍 update + queue_draw。'''
        if self._refresh_idle_id is None:
            self._refresh_idle_id = GLib.idle_add(self._refresh_idle)

    def _refresh_idle(self):
        self._refresh_idle_id = None
        # 文档/光标/折叠/书签/诊断变化都使离屏缓存内容过期，必须重建。
        self._gutter_cache = None
        self._rebuild_annotation_lines()
        self.update_hovered_folding_region()
        self.update_size()
        self.drawing_area.queue_draw()
        return False

    def on_button_press(self, event_controller, n_press, x, y):
        cursor_area = self.get_cursor_area(x)
        if cursor_area == 'code_folding' and self.hovered_folding_region != None:
            if self.hovered_folding_region['is_folded']:
                self.document.code_folding.unfold(self.hovered_folding_region)
            else:
                self.document.code_folding.fold(self.hovered_folding_region)
        elif cursor_area == 'annotations':
            # 角标只展示编号；消费点击，避免落入行号选区逻辑。
            pass
        elif cursor_area == 'bookmarks':
            offset = self.adjustment.get_value()
            line_iter, _ = self.source_view.get_line_at_y(offset + y)
            line = line_iter.get_line()
            self.document.bookmarks.toggle_bookmark(line)
        else:
            line_number = self._line_at_widget_y(y)
            if self._shift_pressed(event_controller):
                # Shift+点击：选中「上一次点击的行号」到本次点击行之间的整行。
                self._shift_selection_pending = True
                self._select_line_range_to(line_number)
            else:
                self._shift_selection_pending = False
                self._range_anchor_line = line_number
                self._range_anchor_expected_cursor_line = line_number
                self._select_line_range(line_number, line_number)
        return True

    # —— 行号拖动选区 ————————————————————————————————————————————————

    def on_line_selection_drag_begin(self, controller, x, y):
        '''按住行号开始拖动：记录起始行作为选区锚点。

        只有在行号区按下才进入拖动模式；折叠、书签等其它 gutter 区域
        保持原有点击行为。drag-begin 在按下瞬间触发，即使最终只是单击，
        后续 click 手势仍会正常选中单行，drag-end 再按锚点行兜底一次，
        结果一致。
        '''
        self._reset_line_selection_drag()
        if self.get_cursor_area(x) != 'line_numbers':
            return
        if self._shift_selection_pending or self._shift_pressed(controller):
            # Shift+点击行号由 on_button_press 处理（扩展到锚点行）；
            # 这里必须退出拖动模式，否则 drag-end 会把选区收回到单行。
            self._shift_selection_pending = True
            return
        self._line_drag_active = True
        self._line_drag_start_y = y
        self._line_drag_anchor_line = self._line_at_widget_y(y)

    def on_line_selection_drag_update(self, controller, offset_x, offset_y):
        if not self._line_drag_active:
            return
        if self._shift_selection_pending:
            # Shift+点击的选区已由 on_button_press 决定，拖动不得覆盖它。
            return
        y = self._line_drag_start_y + offset_y
        self._update_line_selection(self._clamp_line_drag_y(y))
        self._update_line_drag_autoscroll(y)

    def on_line_selection_drag_end(self, controller, offset_x, offset_y):
        if self._line_drag_active and not self._shift_selection_pending:
            # 补一次最终位置：拖动很快时最后一个 motion 未必产生 drag-update。
            y = self._line_drag_start_y + offset_y
            self._update_line_selection(self._clamp_line_drag_y(y))
        self._shift_selection_pending = False
        self._reset_line_selection_drag()

    def on_line_selection_drag_cancel(self, controller, *args):
        self._shift_selection_pending = False
        self._reset_line_selection_drag()

    def _reset_line_selection_drag(self):
        self._stop_line_drag_autoscroll()
        self._line_drag_active = False
        self._line_drag_anchor_line = None
        self._line_drag_start_y = None
        self._line_drag_scroll_direction = 0

    def _select_line_range(self, anchor_line, current_line):
        '''选中 anchor_line 到 current_line 之间的整行（含两端）。

        选区终点取末行下一行的行首（与单击行号、VS Code 的整行选择一致）；
        末行则止于 buffer 末尾。行号来自指针 y 的换算，文档并发变化时
        可能越界，这里统一钳制。
        '''
        line_count = self.source_buffer.get_line_count()
        first = max(0, min(min(anchor_line, current_line), line_count - 1))
        last = max(0, min(max(anchor_line, current_line), line_count - 1))
        start_iter = self.source_buffer.get_iter_at_line(first)[1]
        if last >= line_count - 1:
            end_iter = self.source_buffer.get_end_iter()
        else:
            end_iter = self.source_buffer.get_iter_at_line(last + 1)[1]
        # select_range 会把光标放到选区起点（锚点行）。拖动自动滚动后锚点
        # 行可能已滚出视口，若此时仍由文档把视图拉回光标，就会与自动滚动
        # 互相抵消，选区卡在一屏内反复抖动。选区动作期间临时抑制该回拉。
        self.document.set_cursor_scroll_suppressed(True)
        try:
            self.source_buffer.select_range(start_iter, end_iter)
        finally:
            self.document.set_cursor_scroll_suppressed(False)

    # —— Shift+点击行号扩展选区 ———————————————————————————————————————

    def _shift_pressed(self, event_controller):
        '''判断该次鼠标事件发生时 Shift 键是否处于按下状态。

        优先用事件控制器记录的当前事件状态（与 document_controller 里
        Ctrl/Alt 的判定方式一致，实测在 'pressed' / 'drag-begin' 回调中
        都能读到 Shift 位）；拿不到时退回控制器当前事件里的修饰键状态。
        '''
        state = None
        if event_controller is not None:
            try:
                state = event_controller.get_current_event_state()
            except (AttributeError, TypeError):
                state = None
        if not state and event_controller is not None:
            event = None
            try:
                event = event_controller.get_current_event()
            except (AttributeError, TypeError):
                event = None
            if event is not None:
                try:
                    state = event.get_modifier_state()
                except (AttributeError, TypeError):
                    state = None
        if not state:
            return False
        try:
            shift_mask = Gdk.ModifierType.SHIFT_MASK
        except (AttributeError, NameError):
            return False
        return bool(state & shift_mask)

    def _cursor_line(self):
        '''当前光标（插入标记）所在行号，越界时钳制到文档范围内。

        注意：GTK4 的 ``Gtk.TextBuffer.get_insert()`` 返回的是
        ``Gtk.TextMark``（不是 TextIter），不能直接对它调 ``get_line()``；
        必须先用 ``get_iter_at_mark()`` 换成迭代器。写错会导致这里恒返回
        0，行号锚点每次都被误判成「光标已被挪走」而作废，Shift+点击行号
        总是从文档第一行开始选。
        '''
        try:
            mark = self.source_buffer.get_insert()
            iter_ = self.source_buffer.get_iter_at_mark(mark)
            line = iter_.get_line()
        except (AttributeError, TypeError):
            return 0
        line_count = self.source_buffer.get_line_count()
        if not line_count:
            return 0
        return max(0, min(line, line_count - 1))

    def _select_line_range_to(self, current_line):
        '''Shift+点击行号：选中锚点行到 current_line 之间的整行。

        锚点取「上一次点击的行号」；还没点过行号时退化为当前光标所在行，
        效果相当于从光标处扩展选区。选完后锚点更新为 current_line，于是
        「按住 Shift 依次点击两个行号」得到的就是这两行之间的范围。

        锚点与期望光标行都在 select_range 之前写好：gutter 自身的选区动作
        会把光标放到选区起点（两行中较小的那一行），比对一致即认定这次
        光标变化来自 gutter，不会作废锚点。
        '''
        anchor = self._range_anchor_line
        if anchor is None:
            anchor = self._cursor_line()
        self._range_anchor_line = current_line
        self._range_anchor_expected_cursor_line = min(anchor, current_line)
        self._select_line_range(anchor, current_line)

    def _invalidate_range_anchor_if_cursor_moved(self):
        '''用户把光标挪到别处时作废行号锚点。

        行号锚点只在「连续点击行号」这一小段交互里有意义；一旦用户用键盘
        或在文本区点击改变了光标位置，再按 Shift+点击行号就应该以新的
        光标行为起点，而不是继续沿用早已过期的行号锚点。
        '''
        if self._range_anchor_line is None:
            return
        if self._cursor_line() == self._range_anchor_expected_cursor_line:
            return
        self._range_anchor_line = None
        self._range_anchor_expected_cursor_line = None

    def _update_line_selection(self, y):
        if self._line_drag_anchor_line is None:
            return
        self._select_line_range(self._line_drag_anchor_line,
                                self._line_at_widget_y(y))

    def _line_at_widget_y(self, y):
        '''把 gutter 内的控件 y 换算成 buffer 行号（已加滚动偏移并钳制）。

        GTK4 的 ``get_line_at_y()`` 收的是 **buffer 坐标**（不是控件坐标），
        所以这里要把滚动偏移加回去：控件 y + 滚动 = buffer y。绘制行号用的
        也是 buffer 坐标（``get_iter_location().y - 滚动``），命中判定与绘制
        因此保持同一套坐标。
        '''
        offset = self.adjustment.get_value()
        line = self.source_view.get_line_at_y(offset + y).target_iter.get_line()
        line_count = self.source_buffer.get_line_count()
        return max(0, min(line, line_count - 1))

    def _line_drag_viewport_height(self):
        height = self.source_view.get_allocated_height()
        if not height or height <= 0:
            height = self.drawing_area.get_allocated_height()
        return height if height and height > 0 else 0

    def _clamp_line_drag_y(self, y):
        height = self._line_drag_viewport_height()
        if height <= 0:
            return y
        return max(0, min(y, height - 1))

    def _update_line_drag_autoscroll(self, y):
        '''指针靠近视口上下边缘时启动自动滚动，离开边缘则停止。'''
        height = self._line_drag_viewport_height()
        if height <= 0:
            self._stop_line_drag_autoscroll()
            return
        edge = round(self._LINE_DRAG_EDGE * getattr(self, '_ui_scale', 1.0))
        if y < edge:
            direction = -1
        elif y > height - edge:
            direction = 1
        else:
            self._stop_line_drag_autoscroll()
            return
        self._line_drag_scroll_direction = direction
        if self._line_drag_scroll_id is None:
            self._line_drag_scroll_id = GLib.timeout_add(
                self._LINE_DRAG_SCROLL_INTERVAL_MS,
                self._line_drag_autoscroll_timeout)

    def _stop_line_drag_autoscroll(self):
        if self._line_drag_scroll_id is not None:
            GLib.source_remove(self._line_drag_scroll_id)
            self._line_drag_scroll_id = None

    def _line_drag_autoscroll_timeout(self):
        if not self._line_drag_active:
            self._line_drag_scroll_id = None
            return False
        height = self._line_drag_viewport_height()
        if height <= 0:
            self._line_drag_scroll_id = None
            return False

        step = max(12, round((self.line_height or 18) * 0.9))
        lower = self.adjustment.get_lower()
        page_size = self.adjustment.get_page_size()
        max_value = max(lower, self.adjustment.get_upper() - page_size)
        current = self.adjustment.get_value()
        new_value = current + self._line_drag_scroll_direction * step
        new_value = max(lower, min(new_value, max_value))
        if new_value != current:
            self.adjustment.set_value(new_value)

        y = 0 if self._line_drag_scroll_direction < 0 else height - 1
        self._update_line_selection(y)
        return True

    def on_enter(self, controller, x, y):
        self.set_cursor_position(x, y)

    def on_hover(self, controller, x, y):
        self.set_cursor_position(x, y)

    def on_leave(self, controller):
        self.set_cursor_position(None, None)

    def set_cursor_position(self, x, y):
        if x != self.cursor_x or y != self.cursor_y:
            self.cursor_x, self.cursor_y = x, y
            self.drawing_area.queue_draw()
        cursor_area = self.get_cursor_area()
        if self.cursor_x != None and self.cursor_x > self.total_width + 1:
            cursor_name = 'text'
        elif cursor_area == 'bookmarks':
            # 书签列整列可点击（点一下切换当前行的书签），用 pointer 提示可点。
            cursor_name = 'pointer'
        else:
            cursor_name = 'default'
        self.drawing_area.set_cursor_from_name(cursor_name)
        self.update_hovered_folding_region()

    def update_hovered_folding_region(self):
        self.hovered_folding_region = None
        if self.get_cursor_area() == 'code_folding':
            line = self.source_view.get_line_at_y(self.cursor_y + self.adjustment.get_value()).target_iter.get_line()
            self.hovered_folding_region = self.document.code_folding.get_region_by_line(line)

    def _refresh_font_metrics_if_changed(self):
        # 缓存失效检查：除 FontManager.font_string（用户字体/缩放设置）外，
        # 还需比对 source_view 实际生效的 font_description。原因是 Gutter.__init__
        # 在 source_view realize 前就首次取了度量，此时 textview.monospace CSS
        # 尚未应用到 widget 的 pango context，拿到的度量要么为零、要么基于系统
        # 默认字体（如 MiWithJBMonoNL 10pt）而非 CSS 指定的字体（如 monospace
        # 11pt），导致 self.line_height 偏离实际行高。
        #
        # font_string 在此过程中并不变化，仅比对 font_string 无法触发重算。
        # get_font_description / to_string 均为 O(1)，不会成为绘制热点。
        #
        # 该检查在 update_size（idle 去抖路径）和 draw（每帧）中都调用：
        # update_size 依赖信号触发，但 source_view realize 后的首帧 draw 可能
        # 早于任何信号到达（cursor/scroll/change 都尚未发生），此时若不做
        # 检查，self.line_height 仍是 realize 前的陈旧值，draw_folding_region
        # 等用到 self.line_height 的地方会错位。
        font_string = FontManager.font_string
        actual_fd = self.source_view.get_pango_context().get_font_description()
        actual_font_str = actual_fd.to_string() if actual_fd is not None else ''
        if (font_string != self._last_font_string
                or actual_font_str != self._last_actual_font_str):
            self._last_font_string = font_string
            self._last_actual_font_str = actual_font_str
            self.char_width = FontManager.get_char_width(self.source_view)
            self.line_height = FontManager.get_line_height(self.source_view)
            self.gutter_icon_size = FontManager.get_gutter_icon_size(self.source_view)
            # 图标渲染节点是按尺寸缓存的，字体变化导致尺寸变化需失效重算。
            self._folding_icon_nodes.clear()
            self._newline_icon_nodes.clear()
            self._bookmark_icon_nodes.clear()
            # 离屏缓存的 surface 像素基于旧行高，字体变化必须失效重建，
            # 否则行号/图标按旧行高渲染错位一帧。
            self._gutter_cache = None

    def update_size(self, line_count=None):
        self._refresh_font_metrics_if_changed()
        total_width = 0
        line_numbers_width = 0
        if self.line_numbers_visible:
            if line_count is None:
                line_count = self.source_buffer.get_line_count()
            total_width += int(math.log10(line_count) + 3) * self.char_width
            line_numbers_width = total_width

        self._annotation_slots = dict()
        annotations_width = 0
        ui_scale = getattr(self, '_ui_scale', 1.0)
        badge_gap = round(self._ANNOTATION_BADGE_GAP * ui_scale)
        line_number_gap = round(self._ANNOTATION_LINE_NUMBER_GAP * ui_scale)
        for line, annotations in self._annotations_by_line.items():
            x = line_numbers_width + line_number_gap
            slots = []
            for annotation in annotations:
                number = self.document.ai_annotations.get_number(annotation)
                width, height = self._annotation_badge_metrics(number)
                slots.append((annotation, x, width, height))
                x += width + badge_gap
            if slots:
                annotations_width = max(annotations_width,
                                        x - badge_gap - line_numbers_width)
            self._annotation_slots[line] = slots
        self.annotations_width = annotations_width
        total_width += annotations_width

        # gutter 图标列之间的留白也随行高（即 UI 有效倍率）放大，
        # 默认字号行高 20px 时保持设计值 6px。
        icon_gap = max(self._GUTTER_ICON_GAP, round(self.line_height * 0.32))
        self._gutter_icon_gap = icon_gap

        if self.code_folding_visible:
            # 行号区小图标走同一字号档（§3.3），折叠箭头与续行符号同尺寸。
            fold_icon_size = self.gutter_icon_size
            self.code_folding_width = fold_icon_size + 2 * icon_gap
            total_width += self.code_folding_width
        else:
            self.code_folding_width = 0

        # Bookmarks area: always visible, provides toggle for bookmark icons.
        # 列宽 = 图标 + 两侧 --setzer-spacing-sm 留白，与折叠图标列同一节奏；
        # 图标尺寸同样取字号档，不再单独按行高比例取值。
        self.bookmarks_width = self.gutter_icon_size + 2 * icon_gap
        total_width += self.bookmarks_width

        if total_width != self.total_width or line_numbers_width != self.line_numbers_width:
            self.total_width = total_width
            self.line_numbers_width = line_numbers_width
            self.layout.set_width(line_numbers_width * Pango.SCALE)
            self.layout_current.set_width(line_numbers_width * Pango.SCALE)
            # drawing_area 额外覆盖文本区 left_margin，使行高亮延伸到文本区内
            # 在 realize 前 get_left_margin() 可能返回 0，使用 document_view 中的硬编码值
            left_margin = self.source_view.get_left_margin() or 12
            self.drawing_area.set_size_request(total_width + left_margin, -1)
            self.document_view.margin.set_size_request(total_width, -1)

    def presize_for_line_count(self, line_count):
        '''在文本真正填入缓冲区之前，用预估的最终行数预先设定 gutter 宽度。

        大文档加载时 set_text() 会同步阻塞并一次性把行数从 0 推到几千，
        update_size 随后在信号驱动下把宽度从初始窄值跳变到最终值（如 1 位
        → 4 位），视觉上表现为“先窄后突然变宽”。读文件时 text 已可读到，
        line_count = text.count('\\n') + 1 是 O(1) 计数，故可在 set_text 之前
        把宽度预先算好并 set_size_request，使文本填入时宽度已是最终值，
        彻底消除跳变。仅改尺寸、不 queue_draw，避免空白内容被过早绘制。
        '''
        self.update_size(line_count=max(line_count, 1))

    #@timer
    def draw(self, drawing_area, ctx, width, height, data=None):
        if self.total_width == 0: return

        # realize 后首帧可能早于任何信号到达 update_size，此处补一次字体
        # 度量检查，确保用于 gutter 总宽/字符宽的 self.line_height、
        # self.char_width 不会用到 realize 前的陈旧值。O(1) 检查，
        # 仅在字体变化时重算。
        self._refresh_font_metrics_if_changed()

        ctx.save()
        ctx.rectangle(0, 0, width, height)
        ctx.clip()

        viewport_h = self.source_view.get_allocated_height()
        if not viewport_h or viewport_h <= 0:
            viewport_h = height if (height and height > 0) else 600
        scroll_top = self.adjustment.get_value()

        # 用离屏缓存绘制静态内容（背景+行号+折叠+书签+诊断）。命中/增量补绘
        # 避免逐行 Pango 重绘；向上/向下滚动均正确覆盖，绝不空白。
        self._draw_cached_gutter(ctx, int(width), int(viewport_h), scroll_top)

        # 叠加层（不缓存，便宜且频繁变化）：悬停折叠区 + 行号关闭时的当前行高亮。
        # 两段都要查 buffer/view，快速滚动叠加并发修改时会抛。此时行号主体已经
        # 画完，绝不能让异常冒出 draw()——GTK 会因此放弃本帧该控件的绘制，
        # 表现为行号列整条闪白。宁可少画一层悬停高亮。
        try:
            self.draw_hovered_folding_region(ctx)
            if not self.line_numbers_visible and self.highlight_current_line and not self.source_buffer.get_has_selection():
                self._draw_current_line_highlight_full(ctx, width)
        except Exception:
            pass

        ctx.restore()

    def _gutter_surface_top(self, line0_doc_y):
        '''surface 顶文档 y：缓冲带首行的文档 y（已在调用处对齐到行边界）。'''
        return line0_doc_y

    def _paint_stale_cache(self, ctx, cache, scroll_top, scale):
        '''最后兜底：把上一张完好的离屏 surface 按它自己的文档 y 平移后画出来。

        返回是否真的画了东西。用于「本帧所有正常路径都失败」的情形——快速滚动
        时 buffer 常处于并发修改状态，get_line_at_y / get_line_yrange /
        逐行查询都可能抛异常。宁可画一张位置略有偏差的旧 surface，也不要留一
        帧空白：行号晚一拍远比整条行号列消失可接受。

        缓存只在 _paint_line_region 完整画完后才登记（见整块重建处的注释），
        所以这里拿到的 cache 一定是画完的整张 surface，不会是半截空白。'''
        if cache is None:
            return False
        try:
            ctx.save()
            ctx.translate(0, cache[2] - scroll_top)
            ctx.scale(1.0 / scale, 1.0 / scale)
            ctx.set_source_surface(cache[3], 0, 0)
            ctx.paint()
            ctx.restore()
            return True
        except Exception:
            return False

    def _draw_cached_gutter(self, ctx, width, height, scroll_top):
        '''离屏缓存绘制（HiDPI 适配）。

        主 draw 上下文已由 GTK4 自动施加 scale_factor 变换（1 逻辑像素 =
        scale 物理像素）。离屏 surface 必须按物理像素（×scale）创建并在其
        内部 ctx 上 scale(scale,scale)，使 Pango 按物理分辨率排版行号；
        paint 时主 ctx 把物理像素 surface 1:1 映射到设备像素 → 清晰。
        缓存 tuple 含 scale 字段，跨不同 DPI 显示器拖动时自动失效重建。

        缓存 tuple 语义：(band_line, 视口逻辑高, surface顶文档y, surface,
        scale, surface逻辑高, 几何指纹)。'''
        if width <= 0 or height <= 0:
            return

        scale = self.source_view.get_scale_factor() or 1
        # 几何指纹 = 编辑器列宽 + 文档总高。开启自动换行时列宽每变一次，
        # GtkTextView 就把整篇文档的显示行全部失效重排（GTK 的
        # set_screen_width 在 wrapping 打开时 invalidate 整个 layout），同一
        # buffer 行的文档 y 随之改变。侧栏开合动画每帧都在改列宽，而旧 surface
        # 里的行号是按旧 y 画的：指纹不符时必须整块重建，否则会命中平移分支
        # 把行号画在与正文错开的位置上（表现为「行号慢文字一拍」）。
        # 两个读取都是 O(1) 属性访问，不进绘制热点。
        get_wrap_mode = getattr(self.source_view, 'get_wrap_mode', None)
        wrapped = True
        if callable(get_wrap_mode):
            try:
                wrapped = int(get_wrap_mode()) != 0
            except (TypeError, ValueError):
                wrapped = True
        geometry = (self.source_view.get_allocated_width() if wrapped else 0,
                    int(self.adjustment.get_upper()))

        cache = self._gutter_cache
        # 计算缓冲带顶所在行（scroll_top 上移 MARGIN 行），作为 surface 顶基准。
        # 用 get_line_at_y 对齐到显示行边界，确保 surface 顶与行号不出现亚像素错位。
        try:
            margin = self._GUTTER_MARGIN * (self.line_height or 18)
            band_top_iter, _ = self.source_view.get_line_at_y(scroll_top - margin)
            band_line = band_top_iter.get_line()
            # 取该逻辑行 slot 的顶部文档 y 作 surface 顶。
            # 必须用 get_line_yrange().y（slot 顶）而非 get_iter_location().y
            # （文本区顶）：行距 > 0 时 pixels_above_lines = line_spacing // 2，
            # 后者比 slot 顶低 pixels_above_lines 像素。文档滚到顶部时带顶只能
            # 钳在第 1 行，用文本区顶会让 surface 从第 1 行的文本区起画，
            # DrawingArea 最上面 pixels_above_lines 行像素一帧都没被覆盖——
            # DrawingArea 自身不画 CSS 背景，于是透出下层控件底色，表现为
            # 行号列顶部一条等高于行距一半的细亮条。
            line0_doc_y = self.source_view.get_line_yrange(band_top_iter).y
        except Exception:
            line0_doc_y = None

        if line0_doc_y is None:
            # buffer 正被并发修改，取不到带顶：直接逐行降级绘制当前可见区，
            # 不依赖缓存，保证不空白（主 ctx 已 scale，文本仍物理分辨率清晰）。
            # 直绘本身同样可能抛（并发修改会影响逐行查询），故再兜一层：失败
            # 就画上一张完好的 surface，绝不让这一帧空着。
            try:
                self._paint_line_region(ctx, width, None, scroll_top, height, scroll_top)
            except Exception:
                self._paint_stale_cache(ctx, cache, scroll_top, scale)
            return

        new_surf_top = line0_doc_y
        surface_h = height + 2 * margin  # 逻辑高度

        # 覆盖守卫：缓冲带必须真的盖住当前可视区（带顶不高于 scroll_top，
        # 带底不低于 scroll_top + 视口高）。重排进行中 get_line_at_y /
        # get_line_yrange 可能返回基于未验证布局的估计值，使 new_surf_top 偏离
        # scroll_top 成百上千像素；照它平移会把整块 surface 推出可视区，行号
        # 于是整段时间空白（「行号甚至会消失一小段时间」）。这一帧改走不入缓存
        # 的直绘：以 scroll_top 为基准逐行画，位置必然与正文一致。
        if not (new_surf_top <= scroll_top
                and new_surf_top + surface_h >= scroll_top + height):
            # 同上：直绘失败时退回上一张 surface，而不是整帧空白。
            try:
                self._paint_line_region(ctx, width, None, scroll_top, height, scroll_top)
            except Exception:
                self._paint_stale_cache(ctx, cache, scroll_top, scale)
            return

        if (cache is not None and cache[1] == height and cache[4] == scale
                and cache[6] == geometry):
            surf_top = cache[2]
            surf_h_logical = cache[5]
            # 命中：可见区完全落在 surface 内 → 直接平移 paint（逻辑偏移，
            # 主 ctx 已 scale，物理像素 1:1 映射），O(0.01ms。
            if scroll_top >= surf_top and scroll_top + height <= surf_top + surf_h_logical:
                # surface 是物理像素（width*scale × surf_h*scale），主 ctx 的
                # surface 带 device_scale=scale（GTK4 机制：draw_func 的 CTM 是
                # identity，放大由 device_scale 完成）。若直接 paint，源物理像素
                # 会被 device_scale 再放大 scale 倍→行号放大 scale 倍。
                # 解法：用逻辑偏移定位 + scale(1/scale) 抵消 device_scale，使源
                # 物理像素 1:1 落到设备像素，保持清晰且不被放大。
                ctx.save()
                ctx.translate(0, surf_top - scroll_top)
                ctx.scale(1.0 / scale, 1.0 / scale)
                ctx.set_source_surface(cache[3], 0, 0)
                ctx.paint()
                ctx.restore()
                return

            # 跨出缓冲带：增量补绘。new_surf_top 随 scroll_top 单调，跨带时
            # delta = new_surf_top - surf_top 必不为 0（旧版用 first_line 基准，
            # 向上小幅滚动 first_line 不变导致 delta==0、顶部带没补绘 → 空白）。
            delta = new_surf_top - surf_top  # 逻辑坐标差
            if abs(delta) <= surf_h_logical:
                try:
                    pw = int(width * scale)
                    ph = int(surf_h_logical * scale)
                    tmp = cairo.ImageSurface(cairo.Format.ARGB32, pw, ph)
                    tctx = cairo.Context(tmp)  # 物理坐标系（不 scale）
                    # 1) 平移旧内容到新位置（保留已画且行号正确的内容）。
                    #    旧 surface 覆盖 [surf_top, surf_top+surf_h]，新 surface
                    #    覆盖 [new_surf_top, new_surf_top+surf_h]，delta = new - old。
                    #    同一文档位置在 tmp 里的 y = 旧 y - delta，故源 surface
                    #    原点必须放在 -delta*scale（cairo 的正偏移会把内容向下移，
                    #    符号写反会把旧行号整体错位、露出带补到错误的一侧，
                    #    表现为行号错乱或大片空白）。
                    tctx.set_source_surface(cache[3], 0, -delta * scale)
                    tctx.paint()
                    # 2) 补绘露出带（物理矩形）。无论向上(delta<0)还是向下
                    #    (delta>0)，旧内容平移后填满整高，露出带必须重绘以刷新
                    #    当前行高亮/诊断色条等随光标变化的状态。
                    tctx.save()
                    if delta >= 0:
                        # 向下滚动：底部 [surf_top+surf_h, new_surf_top+surf_h] 露出。
                        tctx.rectangle(0, int(ph - delta * scale), pw, int(delta * scale))
                    else:
                        # 向上滚动：顶部 [new_surf_top, surf_top] 露出。
                        tctx.rectangle(0, 0, pw, int(-delta * scale))
                    tctx.clip()
                    # 3) 切回逻辑坐标补绘露出带行号（clip 已固化为设备空间，
                    #    不受后续 scale 影响）。surface 顶文档 y 必须为 new_surf_top
                    #    （已对齐到行边界），与整块重建分支保持一致；若误传
                    #    scroll_top - margin 会让行号按错误基准重绘、位置错乱。
                    tctx.scale(scale, scale)
                    self._paint_line_region(tctx, width, band_line, new_surf_top, surf_h_logical, new_surf_top)
                    tctx.restore()
                    self._gutter_cache = (band_line, height, new_surf_top, tmp, scale, surf_h_logical, geometry)
                    # 同命中分支：逻辑偏移 + scale(1/scale) 抵消 device_scale。
                    ctx.save()
                    ctx.translate(0, new_surf_top - scroll_top)
                    ctx.scale(1.0 / scale, 1.0 / scale)
                    ctx.set_source_surface(tmp, 0, 0)
                    ctx.paint()
                    ctx.restore()
                    return
                except Exception:
                    # 增量异常：落整块重建兜底。
                    pass

        # 整块重建（缓存为空 / 几何指纹变化 / 尺寸变化 / scale 变化 / 跨太多带 /
        # 增量异常）。
        try:
            pw = int(width * scale)
            ph = int(max(surface_h * scale, 1))
            surface = cairo.ImageSurface(cairo.Format.ARGB32, pw, ph)
            sctx = cairo.Context(surface)
            sctx.scale(scale, scale)  # 逻辑坐标系：_paint_line_region 内全用逻辑坐标
            self._paint_line_region(sctx, width, band_line, new_surf_top, surface_h, new_surf_top)
            # 画完才入缓存。若在绘制前登记，中途抛异常（buffer 正被并发修改时
            # 会发生）就会把一张只画了背景色的 surface 当成有效缓存：要么本帧
            # 直接跳到 except 什么都不画，要么下一帧命中平移分支把空白当内容
            # 反复复用——两者都表现为「行号整段时间消失」。
            self._gutter_cache = (band_line, height, new_surf_top, surface, scale, surface_h, geometry)
            # 逻辑偏移 + scale(1/scale) 抵消 device_scale，物理像素 1:1 落位。
            ctx.save()
            ctx.translate(0, new_surf_top - scroll_top)
            ctx.scale(1.0 / scale, 1.0 / scale)
            ctx.set_source_surface(surface, 0, 0)
            ctx.paint()
            ctx.restore()
        except Exception:
            # 绘制失败：先在主 ctx 上直绘当前可见区；直绘也失败就画上一张完好的
            # surface。这里刻意不清空 self._gutter_cache——它只在完整画完后才
            # 登记，留着的是一张完好的旧 surface：既是本帧的兜底素材，也能让下
            # 一帧走命中/增量路径，而不是每帧都重复整块重建。
            # （原先是置 None 后 try/except pass：两条路都失败时这一帧什么都不
            #   画，快速滚动下就表现为行号列整条闪白。）
            try:
                self._paint_line_region(ctx, width, None, scroll_top, height, scroll_top)
            except Exception:
                self._paint_stale_cache(ctx, cache, scroll_top, scale)

    def _paint_line_region(self, ctx, width, start_line, surface_top, region_height, scroll_top_hint):
        '''在 ctx（离屏 surface 或主 ctx）上，相对 surface_top 绘制从 start_line
        起的行号/折叠/书签/诊断。surface_top 为该 surface 顶对应的文档 y，
        绘制偏移 = loc.y - surface_top。scroll_top_hint 仅用于跳过视口外的折叠判定，
        保证命中/补绘时行号与当前可见区一致（向上滚动也正确）。'''
        self.draw_background_and_border(ctx, width, int(region_height))
        fg, _ = self._get_scheme_colors()
        Gdk.cairo_set_source_rgba(ctx, fg)

        source_view = self.source_view
        current_line = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert()).get_line()
        try:
            total_lines = self.source_buffer.get_end_iter().get_line()
        except Exception:
            return

        if start_line is None:
            line_iter, _ = source_view.get_line_at_y(scroll_top_hint)
        else:
            try:
                line_iter = self.source_buffer.get_iter_at_line(start_line)[1]
            except Exception:
                return

        while True:
            try:
                line = line_iter.get_line()
            except Exception:
                break
            if line > total_lines:
                break

            # 跳过被代码折叠隐藏的逻辑行，避免行号堆叠糊成一片。
            # 这里不做越界早退：折叠行的 get_iter_location 返回值依赖 GTK 对
            # 不可见文本的内部处理（通常折叠到隐藏点），不保证与其后可见行的
            # 真实 y 保持单调关系；若据此早退，可能连带跳过本应绘制的可见行
            # 号——那正是要杜绝的「行号缺一块」。折叠区照旧逐行走过，代价是
            # O(带外折叠行数)，仍远小于旧实现的 O(全文行数)。
            try:
                if line_iter.has_tag(self.document.code_folding.tag):
                    if line >= total_lines:
                        break
                    line_iter = self.source_buffer.get_iter_at_line(line + 1)[1]
                    continue
            except Exception:
                break

            is_current = (current_line == line)
            cur = line_iter.copy()
            first = True
            past_bottom = False
            while True:
                try:
                    loc = source_view.get_iter_location(cur)
                except Exception:
                    break
                drawing_offset = loc.y - surface_top
                row_height = loc.height
                # Both are relative to the top of the surface.
                if drawing_offset > region_height:
                    # 该逻辑行的首个显示行已越过带底：y 随行号单调不减，其后
                    # 每一行都在带外，外层循环可以整体结束。
                    # 旧实现这里只 break 内层，外层随后只判 line >= total_lines
                    # 就继续 get_iter_at_line(line+1) 一路走到 EOF——每次重建都
                    # 要为带外的全部剩余行各付约 5 次 GI 调用（get_line /
                    # has_tag / copy / get_iter_location / get_iter_at_line）。
                    # 5000 行文档每次重建约 2.5 万次调用，而 _refresh_idle 在
                    # 每次按键后都会清缓存触发整块重建。
                    if first:
                        past_bottom = True
                    break
                if drawing_offset + row_height >= 0:
                    if first:
                        self.draw_line(ctx, line, is_current, drawing_offset, row_height, width, surface_top)
                    elif self.line_numbers_visible:
                        self.draw_newline_symbol(ctx, drawing_offset, row_height)
                first = False
                if not source_view.forward_display_line(cur):
                    break
                if cur.get_line() != line:
                    break

            if past_bottom or line >= total_lines:
                break
            try:
                line_iter = self.source_buffer.get_iter_at_line(line + 1)[1]
            except Exception:
                break

    def draw_background_and_border(self, ctx, width, height):
        fg, bg = self._get_scheme_colors()
        Gdk.cairo_set_source_rgba(ctx, bg)
        ctx.rectangle(0, 0, width, height)
        ctx.fill()

    def _draw_current_line_highlight_full(self, ctx, width):
        """行号关闭时，绘制覆盖 gutter + left_margin 的当前行高亮。"""
        current_line = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert()).get_line()
        line_start_iter = self.source_buffer.get_iter_at_line(current_line)[1]
        yrange = self.source_view.get_line_yrange(line_start_iter)
        slot_top = yrange.y - self.adjustment.get_value()
        cl_bg = self._get_current_line_bg()
        Gdk.cairo_set_source_rgba(ctx, cl_bg)
        ctx.rectangle(0, slot_top, width, yrange.height)
        ctx.fill()

    def _get_scheme_colors(self):
        # 缓存：原实现每帧（draw）每个可见行都重新取 style-scheme 并解析 hex，
        # 纯属浪费。style-scheme 仅在 notify::style-scheme 时变化，届时在
        # on_scheme_changed 将缓存置 None 失效。
        if self._scheme_colors_cache is not None:
            return self._scheme_colors_cache

        scheme = self.source_buffer.get_style_scheme()
        style = scheme.get_style('text') if scheme else None

        def _parse_hex(s):
            if not s:
                return None
            s = s.strip().lstrip('#')
            if len(s) == 6:
                return Gdk.RGBA(red=int(s[0:2], 16)/255.0,
                                green=int(s[2:4], 16)/255.0,
                                blue=int(s[4:6], 16)/255.0, alpha=1.0)
            elif len(s) == 8:
                return Gdk.RGBA(red=int(s[0:2], 16)/255.0,
                                green=int(s[2:4], 16)/255.0,
                                blue=int(s[4:6], 16)/255.0,
                                alpha=int(s[6:8], 16)/255.0)
            return None

        fg = _parse_hex(style.props.foreground) if style else None
        bg = _parse_hex(style.props.background) if style else None
        if fg is None:
            fg = ColorManager.get_ui_color('view_fg_color')
        if bg is None:
            bg = ColorManager.get_ui_color('view_bg_color')
        self._scheme_colors_cache = (fg, bg)
        return fg, bg

    def _get_current_line_bg(self):
        scheme = self.source_buffer.get_style_scheme()
        style = scheme.get_style('current-line') if scheme else None

        def _parse_hex(s):
            if not s:
                return None
            s = s.strip().lstrip('#')
            if len(s) == 6:
                return Gdk.RGBA(red=int(s[0:2], 16)/255.0,
                                green=int(s[2:4], 16)/255.0,
                                blue=int(s[4:6], 16)/255.0, alpha=1.0)
            elif len(s) == 8:
                return Gdk.RGBA(red=int(s[0:2], 16)/255.0,
                                green=int(s[2:4], 16)/255.0,
                                blue=int(s[4:6], 16)/255.0,
                                alpha=int(s[6:8], 16)/255.0)
            return None

        cl_bg = _parse_hex(style.props.background) if style else None
        if cl_bg is None:
            cl_bg = ColorManager.get_ui_color('line_highlighting_color')
        return cl_bg

    def draw_line(self, ctx, line, is_current, offset, line_height, width, scroll_base=None):
        if self.line_numbers_visible:
            self.draw_line_number(ctx, line, is_current, offset, line_height, width, scroll_base)

        self.draw_annotation_badges(ctx, line, offset, line_height)

        # 折叠符号始终按首显示行（第一行）竖直居中：普通单行即整行居中；
        # 自动换行行则落在第一行中心（而非整逻辑行中间，否则会偏下）。
        # offset / line_height 由主循环对首显示行传入，直接复用即可。
        if self.code_folding_visible:
            self.draw_folding_region(ctx, line, is_current, offset, line_height)

        self.draw_bookmark(ctx, line, offset, line_height)

        # Git diff 行级标记（新增绿条/修改蓝条/删除红三角），画在诊断色条
        # 之前：同行同时存在编译错误时诊断色覆盖 diff 色（错误优先）。
        self.draw_git_diff(ctx, line, scroll_base)

        # 编译诊断色条（错误强制红、警告琥珀色）绘制在最上层、行号左缘，
        # 不跟随强调色。放在最后以避免被 current-line 背景填充覆盖。
        # 提前短路：绝大多数文档无诊断错误，每帧每可见行都白跑一次
        # get_iter_at_line + get_line_yrange 是浪费。先 O(1) 判断该行是否
        # 真有诊断，没有就跳过整段（如同编辑 LaTeX 源码时没有红色边条）。
        diag = self.document.build_diagnostics
        if (line + 1) in diag.error_lines or (line + 1) in diag.warning_lines:
            self.draw_build_diagnostics(ctx, line, scroll_base)

    def draw_build_diagnostics(self, ctx, line, scroll_base=None):
        error_lines = self.document.build_diagnostics.error_lines
        warning_lines = self.document.build_diagnostics.warning_lines
        if (line + 1) in error_lines:
            color = self.document.build_diagnostics.ERROR_COLOR
        elif (line + 1) in warning_lines:
            color = self.document.build_diagnostics.WARNING_COLOR
        else:
            return

        # 用整条逻辑行的 slot 高度（与 current-line 高亮一致），覆盖自动换行的续行。
        found, line_start_iter = self.source_buffer.get_iter_at_line(line)
        yrange = self.source_view.get_line_yrange(line_start_iter)
        base = scroll_base if scroll_base is not None else self.adjustment.get_value()
        slot_top = yrange.y - base
        bar_height = yrange.height
        ctx.rectangle(0, slot_top, 3, bar_height)
        Gdk.cairo_set_source_rgba(ctx, color)
        ctx.fill()

    def draw_line_number(self, ctx, line, is_current, offset, line_height, width, scroll_base=None):
        fg, bg = self._get_scheme_colors()

        if is_current:
            text = '<b>' + str(line + 1) + '</b>'
        else:
            text = str(line + 1)

        # 行高亮（背景色）仅在无文本选区时绘制，与 GtkSourceView 的
        # current-line-highlighting 在选区时自动取消的行为保持一致。
        # 行号加粗（上面的 <b>）不受此影响，光标行始终加粗。
        if is_current and self.highlight_current_line and not self.source_buffer.get_has_selection():
            cl_bg = self._get_current_line_bg()
            Gdk.cairo_set_source_rgba(ctx, cl_bg)
            # 高亮必须覆盖整行 slot（含 pixels_above/below_lines 行距），
            # 与 GtkSourceView 自身的 current-line 高亮一致。
            # 关键：slot 顶部要用 get_line_yrange().y，而非传入的 offset。
            # offset 来自 get_iter_location().y（文本区顶部）；当
            # pixels_above_lines > 0（行距均分到上下使文本居中）时，文本区
            # 顶部比 slot 顶部低 pixels_above_lines 像素。若用 offset 作高亮
            # 顶部，高亮条会比 GtkSourceView 的高亮低 pixels_above_lines 像素，
            # 顶部对不齐、还会溢出到下一行。get_line_yrange().y 是 slot 真正
            # 顶部，用它作顶、.height 作高才能精确覆盖整个 slot。换行（wrapped）
            # 行的 yrange 跨所有视觉续行，高亮随之覆盖整条逻辑行。
            line_start_iter = self.source_buffer.get_iter_at_line(line)[1]
            yrange = self.source_view.get_line_yrange(line_start_iter)
            base = scroll_base if scroll_base is not None else self.adjustment.get_value()
            slot_top = yrange.y - base
            ctx.rectangle(0, slot_top, width, yrange.height)
            ctx.fill()
            Gdk.cairo_set_source_rgba(ctx, fg)

        # 非当前行用普通 Layout + set_text；当前行用独立的 layout_current +
        # set_markup('<b>')。两个 Layout 互不复用，避免加粗属性泄漏到邻近行。
        if is_current:
            self.layout_current.set_markup(text)
            layout = self.layout_current
        else:
            self.layout.set_text(text, -1)
            layout = self.layout

        # 行号颜色：与源码同用 scheme 的 text foreground 色。
        Gdk.cairo_set_source_rgba(ctx, fg)

        # 真正的行内垂直居中：用 layout 自身的 logical_rect 度量来居中，
        # 而非混用 font metrics 的 line_height，避免两套 Pango 计算路径
        # 的亚像素差异导致的偏移。text_height 与 line_height 都来自同一
        # layout 渲染路径，居中结果稳定。
        text_rect = layout.get_extents().logical_rect
        text_height = text_rect.height / Pango.SCALE
        vertical_offset = (line_height - text_height) / 2
        ctx.move_to(0, offset + vertical_offset)

        PangoCairo.show_layout(ctx, layout)

    def _rebuild_annotation_lines(self):
        '''构建显示行到批注列表的映射；折叠区内批注提升到区域首行。'''
        self._annotations_by_line = dict()
        # AI 总开关关闭时只清空展示映射，批注数据原样保留。
        if not is_ai_agent_enabled(self.settings):
            return
        model = getattr(self.document, 'ai_annotations', None)
        if model is None:
            return
        folding = getattr(self.document, 'code_folding', None)
        folded_regions = [region for region in getattr(folding, 'folding_regions', {}).values()
                          if region.get('is_folded')]
        for annotation in model.get_all():
            # 已发送（History）批注只是历史记录，不再在源码 gutter 显示角标。
            if annotation.get('sent'):
                continue
            line_range = model.get_line_range(annotation)
            if line_range is None:
                continue
            line = line_range[0] - 1
            containing = [region for region in folded_regions
                          if region['starting_line'] < line <= region['ending_line']]
            if containing:
                # 嵌套折叠时，最内层首行仍可能被外层隐藏。
                line = min(region['starting_line'] for region in containing)
            self._annotations_by_line.setdefault(line, []).append(annotation)
        for annotations in self._annotations_by_line.values():
            annotations.sort(key=model.get_number)

    def _annotation_badge_metrics(self, number):
        self.annotation_layout.set_text(str(number), -1)
        text_width, text_height = self.annotation_layout.get_pixel_size()
        scale = getattr(self, '_ui_scale', 1.0)
        return badge_size(text_width, text_height, scale)

    def _annotation_at_widget(self, x, y):
        line = self._line_at_widget_y(y)
        try:
            line_iter = self.source_buffer.get_iter_at_line(line)[1]
            location = self.source_view.get_iter_location(line_iter)
        except (AttributeError, TypeError, ValueError):
            return None
        first_line_top = location.y - self.adjustment.get_value()
        for annotation, slot_x, width, height in self._annotation_slots.get(line, []):
            slot_y = first_line_top + (location.height - height) / 2
            if slot_x <= x <= slot_x + width and slot_y <= y <= slot_y + height:
                return annotation
        return None

    def draw_annotation_badges(self, ctx, line, offset, line_height):
        slots = self._annotation_slots.get(line)
        if not slots:
            return
        model = self.document.ai_annotations
        background = ColorManager.get_ui_color('theme_selected_bg_color')
        foreground = ColorManager.get_ui_color('theme_selected_fg_color')
        border = ColorManager.get_ui_color('borders')
        for annotation, x, width, height in slots:
            y = offset + (line_height - height) / 2
            scale = getattr(self, '_ui_scale', 1.0)
            rounded_badge_path(ctx, x, y, width, height, scale)
            Gdk.cairo_set_source_rgba(ctx, background)
            ctx.fill_preserve()
            Gdk.cairo_set_source_rgba(ctx, border)
            ctx.set_line_width(max(1, round(scale)))
            ctx.stroke()

            self.annotation_layout.set_text(str(model.get_number(annotation)), -1)
            text_rect = self.annotation_layout.get_extents().logical_rect
            text_width = text_rect.width / Pango.SCALE
            text_height = text_rect.height / Pango.SCALE
            Gdk.cairo_set_source_rgba(ctx, foreground)
            ctx.move_to(x + (width - text_width) / 2,
                        y + (height - text_height) / 2)
            PangoCairo.show_layout(ctx, self.annotation_layout)

    def _get_folding_icon_node(self, icon_name, size):
        # 把系统图标（symbolic）渲染成 Gsk.RenderNode 并缓存，避免每帧重复
        # lookup + snapshot。纹理按设备物理像素（size*scale）渲染，绘制时
        # cairo 上下文已含 scale，1:1 映射即对齐设备像素，HiDPI/分数缩放不发虚
        # （与 _get_newline_icon_node 一致）。缓存 key 含 scale，避免不同缩放
        # 复用错误纹理。
        scale = self.source_view.get_scale_factor() or 1
        key = (icon_name, size, scale)
        node = self._folding_icon_nodes.get(key)
        if node is not None:
            return node
        theme = Gtk.IconTheme.get_for_display(self.source_view.get_display())
        paintable = theme.lookup_icon(icon_name, None, size, scale,
                                      Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0))
        if paintable is None:
            return None
        pixel_size = size * scale
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, pixel_size, pixel_size)
        node = snapshot.to_node()
        self._folding_icon_nodes[key] = node
        return node

    def _get_newline_icon_node(self, size):
        # 自动换行产生的视觉续行：在续行首位置绘制换行符号
        # (newline-symbolic.svg)，而非行号。IconTheme 在 setzer.in 入口已
        # 把 resources/icons 加入搜索路径，且 SVG 使用 currentColor，故
        # lookup_icon 会按 symbolic 规范自动用主题前景色着色，与折叠图标
        # 行为一致。按 (尺寸, 设备缩放) 缓存成 Gsk.RenderNode。
        # 注：Gsk.RenderNode.draw 在真实 draw 上下文里遵守 cairo 的
        # translate/scale（已用真实渲染截图验证定位正确），无需手工烘焙变换。
        # lookup_icon 的 scale 必须用控件真实设备缩放倍数，否则在 HiDPI/
        # 分数缩放下纹理只按 1x 渲染、被 cairo 放大绘制而发虚。
        scale_factor = self.source_view.get_scale_factor()
        key = (size, scale_factor)
        node = self._newline_icon_nodes.get(key)
        if node is not None:
            return node
        theme = Gtk.IconTheme.get_for_display(self.source_view.get_display())
        paintable = theme.lookup_icon('newline-symbolic', None, size, scale_factor,
                                      Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0))
        if paintable is None:
            return None
        # 以设备像素分辨率渲染纹理（size * scale_factor），绘制时 cairo
        # 上下文已含 scale，1:1 绘制即对齐设备像素，保持清晰。
        pixel_size = size * scale_factor
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, pixel_size, pixel_size)
        node = snapshot.to_node()
        self._newline_icon_nodes[key] = node
        return node

    def draw_newline_symbol(self, ctx, offset, line_height):
        # 横向与数字行号右边缘对齐。尺寸走行号区小图标字号档（em × 0.9，§3.3），
        # 与折叠/书签图标一致。
        size = self.gutter_icon_size
        node = self._get_newline_icon_node(size)
        if node is None:
            return
        # 数字通过 RIGHT 对齐绘制在 (line_numbers_width - char_width) 宽度的
        # layout 上，故其右边缘实际落在 line_numbers_width - char_width 处。
        # 符号右边缘需减去同样的 char_width，才能与数字右边缘真正对齐。
        # 符号字形在其方框内偏左、偏下，右移/上移 NEWLINE_SYMBOL_*_SHIFT
        # 才视觉居中。
        x = round(self.line_numbers_width - self.char_width - size
                  + NEWLINE_SYMBOL_X_SHIFT)
        y = round(offset + (line_height - size) / 3 + NEWLINE_SYMBOL_Y_SHIFT)
        scale = self.source_view.get_scale_factor() or 1
        ctx.save()
        ctx.translate(x, y)
        # 节点按设备物理像素（size*scale）渲染，ctx 已含设备缩放，抵消一次
        ctx.scale(1.0 / scale, 1.0 / scale)
        node.draw(ctx)
        ctx.restore()

    def draw_folding_region(self, ctx, line, is_current, offset, line_height):
        folding_region = self.document.code_folding.get_region_by_line(line)
        if folding_region == None: return

        lnw = self.line_numbers_width + self.annotations_width
        # offset / line_height 由 draw_line 对首显示行（第一行）传入。折叠符号
        # 始终按第一显示行竖直居中：普通单行即整行居中；自动换行行则落在
        # 第一行中心（而非整逻辑行中间，否则会偏下）。
        lh = line_height
        # 与换行符号共用行号区小图标字号档（em × 0.9，§3.3）。
        size = self.gutter_icon_size

        # 用系统自带 symbolic 箭头替换原先手绘的三角形：
        #   is_folded=True  → 区域被折叠、"可展开"，显示右指箭头 pan-end-symbolic
        #   is_folded=False → 区域已展开，显示下指箭头 pan-down-symbolic
        # 颜色随主题（symbolic 默认前景色），与系统其它控件风格一致。
        icon_name = 'pan-end-symbolic' if folding_region['is_folded'] else 'pan-down-symbolic'
        node = self._get_folding_icon_node(icon_name, size)
        if node is not None:
            # 行高方向居中：图标中心对齐到行中心（offset + lh/2）。symbolic 纹理
            # 视觉重心略偏下，故整体向上微调 size*0.15 像素（相对 size，保证
            # 不同字号观感一致），消除"偏下"感。用 round 对齐到整数像素，
            # 避免半像素 translate 被 cairo 四舍五入到像素网格导致视觉偏移。
            gap = getattr(self, '_gutter_icon_gap', self._GUTTER_ICON_GAP)
            x = round(lnw + gap)
            y = round(offset + (lh - size) / 2 - size * 0.15)
            scale = self.source_view.get_scale_factor() or 1
            ctx.save()
            ctx.translate(x, y)
            # 节点按设备物理像素（size*scale）渲染，ctx 已含设备缩放，抵消一次
            ctx.scale(1.0 / scale, 1.0 / scale)
            node.draw(ctx)
            ctx.restore()

    def draw_bookmark(self, ctx, line, offset, line_height):
        """Draw bookmark icon on lines that have bookmarks."""
        if not self.document.bookmarks.has_bookmark(line):
            return

        icon_name = 'bookmark-symbolic'
        size = self.gutter_icon_size
        node = self._get_bookmark_icon_node(icon_name, size)
        if node is None:
            # Fallback to the add-bookmark icon if the plain one is missing
            node = self._get_bookmark_icon_node('bookmark-new-symbolic', size)
        if node is not None:
            # Position: right after code_folding area (or line numbers if no folding)
            x_offset = self.line_numbers_width + self.annotations_width
            if self.code_folding_visible:
                x_offset += self.code_folding_width
            x_offset += getattr(self, '_gutter_icon_gap', self._GUTTER_ICON_GAP)
            y_offset = offset + (line_height - size) / 2
            # 图标节点按设备物理像素（size*scale）渲染，而 ctx 已带设备缩放；
            # 若不抵消，会被再放大 scale 倍，既超出书签列也偏离行中心。
            scale = self.source_view.get_scale_factor() or 1
            ctx.save()
            ctx.translate(round(x_offset), round(y_offset))
            ctx.scale(1.0 / scale, 1.0 / scale)
            node.draw(ctx)
            ctx.restore()

    def _get_bookmark_icon_node(self, icon_name, size):
        """Render a bookmark icon as a cached Gsk.RenderNode.

        纹理按设备物理像素（size*scale）渲染，缓存 key 含 scale，与折叠图标
        保持一致，确保 HiDPI/分数缩放下图标清晰。"""
        scale = self.source_view.get_scale_factor() or 1
        key = (icon_name, size, scale)
        node = self._bookmark_icon_nodes.get(key)
        if node is not None:
            return node
        theme = Gtk.IconTheme.get_for_display(self.source_view.get_display())
        # lookup_icon() 缺图标时返回 image-missing 占位图而非 None，必须先用
        # has_icon() 判断，否则调用方的回退分支永远不生效。
        if not theme.has_icon(icon_name):
            return None
        paintable = theme.lookup_icon(icon_name, None, size, scale,
                                      Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0))
        pixel_size = size * scale
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, pixel_size, pixel_size)
        node = snapshot.to_node()
        self._bookmark_icon_nodes[key] = node
        return node

    def draw_hovered_folding_region(self, ctx):
        Gdk.cairo_set_source_rgba(ctx, ColorManager.get_ui_color('code_folding_hover'))
        if self.hovered_folding_region != None:
            region = self.hovered_folding_region
            yrange_1 = self.source_view.get_line_yrange(self.source_buffer.get_iter_at_line(region['starting_line']).iter)
            yrange_2 = self.source_view.get_line_yrange(self.source_buffer.get_iter_at_line(region['ending_line']).iter)

            ctx.rectangle(self.total_width - 1, yrange_1.y - self.adjustment.get_value(), 3, yrange_2.y - yrange_1.y + yrange_2.height)
            ctx.fill()

    def get_cursor_area(self, x=None):
        if x is None:
            x = self.cursor_x
        if x is None: return None
        offset = 0

        if self.line_numbers_visible:
            offset += self.line_numbers_width
        if x < offset: return 'line_numbers'

        if getattr(self, 'annotations_width', 0):
            offset += self.annotations_width
            if x < offset: return 'annotations'

        if self.code_folding_visible:
            offset += self.code_folding_width
        if x < offset: return 'code_folding'

        if self.bookmarks_width:
            offset += self.bookmarks_width
        if x < offset: return 'bookmarks'

        return None
