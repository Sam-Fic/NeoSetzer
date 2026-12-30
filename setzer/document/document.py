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
gi.require_version('GtkSource', '5')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GtkSource, Gtk, GObject, Adw, GLib, Gdk

import os.path, stat, sys, time
import contextlib
import codecs
import re
from types import SimpleNamespace

from setzer.helpers.file_io import detect_encoding
from setzer.helpers.file_load_failure import (
    LOAD_FAILURE_MISSING, LOAD_FAILURE_NO_FILENAME, LOAD_FAILURE_UNREADABLE,
)
from setzer.helpers.line_ending import normalize_line_ending
from setzer.document.update_matching_blocks.begin_end_match import is_in_line_comment

import setzer.document.document_controller as document_controller
import setzer.document.document_presenter as document_presenter
import setzer.document.document_viewgtk as document_view
import setzer.document.search.search as search
import setzer.document.gutter.gutter as gutter
import setzer.document.overview_map.overview_map as overview_map
import setzer.document.sticky_scroll.sticky_scroll as sticky_scroll
import setzer.document.statusbar.statusbar as statusbar
import setzer.document.parser.parser_latex as parser_latex
import setzer.document.parser.parser_bibtex as parser_bibtex
import setzer.document.parser.parser_typst as parser_typst
import setzer.document.parser.parser_dummy as parser_dummy
import setzer.document.code_folding.code_folding as code_folding
import setzer.document.bookmarks.bookmarks as bookmarks
import setzer.document.ai_annotations.ai_annotations as ai_annotations
import setzer.document.multicursor.multicursor as multicursor
import setzer.document.bracket_completion.bracket_completion as bracket_completion
import setzer.document.update_matching_blocks.update_matching_blocks as update_matching_blocks
import setzer.document.autocomplete.autocomplete as autocomplete
import setzer.document.snippet_expansion_controller as snippet_expansion_controller
import setzer.document.snippet_session as snippet_session
from setzer.snippets.placeholders import (
    parse_snippet_body_with_selected_text, parse_template_body)
import setzer.document.begin_end_highlight.begin_end_highlight as begin_end_highlight
import setzer.document.same_word_highlight.same_word_highlight as same_word_highlight
import setzer.document.spellchecking.spellchecking as spellchecking
import setzer.document.build_diagnostics.build_diagnostics as build_diagnostics
import setzer.document.chktex.chktex as chktex_linter
import setzer.document.snippet_preview.math_preview as math_preview
import setzer.document.snippet_preview.snippet_engine as snippet_engine
import setzer.document.snippet_preview.tikz_preview as tikz_preview
from setzer.helpers.observable import Observable
from setzer.helpers import animation_prefs
from setzer.app.service_locator import ServiceLocator
from setzer.app.color_manager import ColorManager
from setzer.app.font_manager import FontManager


# PDF 反向同步 / build log 跳转段落高亮（编辑器侧）的最大 alpha。
# accent_color 全不透明(1.0)在编辑器里太浓——比行高亮还要浓一个量级。
# 0.20 与 begin_end_match 保持同一浓度，「比行高亮浓厚一点点」。若想再
# 淡/再浓,改这个常量即可。详见 begin_end_highlight._BEGIN_END_HIGHLIGHT_ALPHA。
_HIGHLIGHT_SECTION_MAX_ALPHA = 0.20

# 环境名集合与 begin_end_match._PAIR_REGEX / parser_latex 块符号正则保持一致。
_SNIPPET_ENV_REGEX = re.compile(r'\\(begin|end)\{((?:\w|•|\*)+)\}')

class Document(Observable):

    # 改动高亮所用的脏行区间列表上限，见 _mark_dirty_lines。
    MAX_DIRTY_LINE_RANGES = 32

    # 贴顶对齐时留的阅读余量（行数）：不让目标死贴在视窗第一像素。
    # scroll_cursor_to_top 与超屏区间的贴顶分支共用。
    TOP_ALIGN_READING_LINES = 1

    def __init__(self, language):
        Observable.__init__(self)
        self.language = language
        self.snippet_session = None
        # 插入模板/片段时抑制视图的 \begin 自动缩进（见 _insert_parsed_body）。
        self._suppress_auto_indent = False

        self.displayname = ''
        self.filename = None
        self.save_date = None
        # 磁盘版本基线：上次成功读盘 / 写盘那一刻的 (mtime_ns, size, inode)。
        # 保存前用它做一次轻量 os.stat 比较，外部程序改过同一文件时拒绝
        # 静默覆盖。None = 没有可信基线（未命名、Save As 换了路径、外部删除）。
        self._disk_signature = None
        # 保存失败 toast 每条失败链只提示一次：auto-save / auto-build 会反复
        # 重试，逐次弹 toast 会在磁盘满/权限错误时变成复读。保存成功后重置。
        self._save_error_notified = False
        self.last_activated = 0
        # 标签页固定状态：会话级 UI 状态（随 workspace.json / .stzs 持久化），
        # Adw.TabPage 的 pin 与固定区图标由 WorkspacePresenter 依据本值同步。
        self._pinned = False
        # 记录原始文件的换行符格式（'\n' | '\r\n' | '\r'），用于保存时还原。
        # 这里是构造期占位；__init__ 末尾会按偏好 default_line_ending 初始化，
        # 读盘时再被文件实际检测值覆盖。
        self.line_ending = '\n'
        # 该文件三类终止符各有多少（LineEndingCounts），供文档属性报出构成；
        # 未命名 / 尚未读盘的文档为 None。
        self._line_ending_counts = None
        # 每文档「最近使用」符号列表，结构同 favorites：[(category, command), ...]。
        # 由 DocumentSettings 随文档状态文件持久化（仅 filename 非空时落盘），
        # 区别于全局 app_recent_symbols——最近符号按文档区分，切文档即切换列表。
        self.recent_symbols = list()
        # 每文档「文档结构折叠」状态：已折叠的 section 节点 offset 集合。
        # 由 DocumentSettings 随文档状态文件持久化，切换文档或重启后恢复。
        self.collapsed_sections = set()
        self.is_root = False
        self.root_is_set = False
        self.highlight_tag_count = 0
        self.highlight_tags = dict()
        self._highlight_timeout_id = None
        # 行号拖动选区期间置 True：拖动会把插入标记放在选区起点（按下时的
        # 锚点行），自动滚动后该行可能已移出视口。此时若仍按光标可见性回拉
        # 视图，就会与拖动自动滚动互相抵消，选区卡在一屏内反复抖动。
        # 必须在连接 notify::cursor-position 之前初始化。
        self._cursor_scroll_suppressed = False

        self.source_buffer = GtkSource.Buffer()
        self.source_buffer.set_language(ServiceLocator.get_source_language(language))
        self.source_view = GtkSource.View.new_with_buffer(self.source_buffer)
        self.source_buffer.set_style_scheme(ServiceLocator.get_style_scheme())
        self.source_buffer.connect('modified-changed', self.on_modified_change)
        self.source_buffer.connect('changed', self.on_change)
        self.source_buffer.connect('notify::cursor-position', self.on_cursor_position_change)
        self.settings = ServiceLocator.get_settings()

        # Undo 分组：合并连续打字为一个 undo 组，停顿 500ms 后开新组。
        self._undo_timeout_id = None
        self._undo_group_depth = 0
        self._view_size_handler = None
        self._view_size_idle_id = None
        # undo/redo 期间置 True，使 _ensure_undo_group 跳过——undo manager 修改
        # buffer 时触发的 insert-text/delete-range 不应再开新 user action 组。
        self._in_undo = False
        # 命令自包 begin/end_user_action 的嵌套深度：>0 时 _ensure_undo_group 直接
        # 早退，避免在命令已开组的情况下再叠一层应用组并挂 500ms 定时器（否则命令
        # 结束后打字会被并进同一条 undo）。见 user_action_group。
        self._action_group_nesting = 0
        # 保存点基线：上次成功写盘 / 读盘那一刻的缓冲区全文。GTK 的 modified
        # 判定是「撤销栈位置是否等于 set_modified(False) 时记录的栈位」，而保存
        # 之后应用还会因诊断 / 折叠 / 搜索高亮 / 批注施加标签改动、打字又被
        # 500ms 合并成一个用户动作组——栈位一错开，撤销回原文后 modified 仍是
        # True（实测见 docs/dev/gtk-pitfalls.md 4.14）。gtksourceview 5 又不导出
        # 栈深度（Buffer 只有 can-undo / can-redo），无法按「距保存点几步」纠正，
        # 只能按内容比对。None = 当前没有可信保存点（未命名文档、外部删文件、
        # 恢复副本写入等）。
        self._save_point_text = None
        # 「无法证明干净」闩锁：没有可信基线时发生过编辑。GTK 在撤销回它记录的
        # 栈位时会自行把 modified 清成 False，而那恰恰是无法证明内容与磁盘一致
        # 的状态（未命名文档没有磁盘对照物、基线已作废），所以要在对账时把标志
        # 补回来，否则"未命名文档编辑后保持脏"这类判定根本不成立。
        self._dirty_unverified = False
        self.source_buffer.connect('insert-text', self._on_buffer_insert_text)
        self.source_buffer.connect('delete-range', self._on_buffer_delete_range)
        self.source_buffer.connect('undo', self._on_buffer_undo)
        self.source_buffer.connect('redo', self._on_buffer_redo)
        self.source_buffer.connect('paste-done', self._on_buffer_paste_done)

        self.view = document_view.DocumentView(self)
        self.presenter = document_presenter.DocumentPresenter(self, self.view)
        self.controller = document_controller.DocumentController(self, self.view)

        if self.is_latex_document(): self.parser = parser_latex.ParserLaTeX(self)
        elif self.is_bibtex_document(): self.parser = parser_bibtex.ParserBibTeX(self)
        elif self.is_typst_document(): self.parser = parser_typst.ParserTypst(self)
        else: self.parser = parser_dummy.ParserDummy(self)
        # 首帧同步构造「能编辑」的最小集合。gutter 依赖 code_folding /
        # bookmarks / build_diagnostics（绘制折叠箭头、书签标记、诊断色条），
        # 必须晚于这三者；search 不能延迟——shortcutsbar 在文档激活时立即
        # connect 其 mode_changed 信号；code_folding / bookmarks 需要立刻
        # 读写会话恢复的折叠 / 书签状态（DocumentSettings.load_document_state
        # 在 add_document 中同步调用）。
        self.code_folding = code_folding.CodeFolding(self)
        self.bookmarks = bookmarks.Bookmarks(self)
        # AI 批注（选区锚定 + 高亮）：与 bookmarks 同样直连 source_buffer
        # 信号，需随文档 shutdown 断开；批注随文档状态持久化。
        self.ai_annotations = ai_annotations.AiAnnotations(self)
        self.build_diagnostics = build_diagnostics.BuildDiagnostics(self)
        # 片段预览（仅 LaTeX）：共用的编译引擎（临时目录 + 缓存 + 编译编排）
        # 先建，公式 hover 与 TikZ 侧栏两个前端注入其中。不构造 UI（弹窗与
        # 侧栏视图分别由 document_controller 与预览栏懒创建），同步构造
        # 开销可忽略。
        self.snippet_engine = None
        self.math_preview = None
        self.tikz_preview = None
        if self.is_latex_document():
            self.snippet_engine = snippet_engine.SnippetEngine(self)
            self.math_preview = math_preview.MathPreview(self, self.snippet_engine)
            self.tikz_preview = tikz_preview.TikzPreview(self, self.snippet_engine)
        self.gutter = gutter.Gutter(self, self.view)
        self.search = search.Search(self, self.view)
        # 状态栏：每文档一个，嵌入 editor-card 底部。监听光标移动与设置变化
        # 更新行/列、语言、编码、缩进、选区词数。构造后注入 view。
        self.statusbar = statusbar.StatusBar(self)
        self.view.set_statusbar(self.statusbar.view)

        # 其余编辑器增强子系统延迟到 idle 构造（_init_deferred_features）：
        # - 全部文档：sticky_scroll（粘性滚动章节标题条）、multicursor；
        # - 仅 LaTeX 文档：begin_end_highlight、spellchecking、
        #   update_matching_blocks、bracket_completion、autocomplete。
        #   BeginEndHighlight 只对 LaTeX 构造：它依赖 parser 的
        #   block_symbol_matches['begin_or_end']（latex parser 才会填充），
        #   其它类型 parser 没有此字段，构造会 KeyError；spellchecking 无
        #   latex 语法引擎不可用。这些子系统只在用户交互（按键/Ctrl+Click）
        #   时才需要，idle 调度时文档已可见可编辑。需要完整功能的路径
        # （激活文档等）调 ensure_editor_features() 同步补齐，避免
        # AttributeError。
        self._editor_features_ready = False
        self._latex_features_ready = False
        self._typst_features_ready = False
        self._is_shutdown = False
        self._deferred_features_idle_id = None
        # 懒加载：会话恢复时非活跃文档不立即读取文件内容，标记 _content_pending
        # 后由 idle 回调或激活时同步加载。_lazy_load_idle_id 跟踪挂起的 idle
        # 以便激活/关闭时取消。详见 populate_from_disk / _load_content_if_pending。
        self._content_pending = False
        self._lazy_load_idle_id = None
        # 会话恢复后首次读取失败（文件被移动、删除或暂时不可访问）时为 True。
        # 与运行中「已加载文件被删除」不同：此时缓冲区仍是空的，不能标脏、
        # 不能作废保存点，更不能把空字符串写回原路径。保留 filename 作为
        # 会话身份和「定位…」的起点，由视图显示持续错误状态。
        self._content_unavailable = False
        # 会话恢复的原始条目：内容未就绪期间，快照以它为基底保留光标、
        # 滚动和折叠状态；真实正文载入后清空。
        self._session_restore_item = None
        # 新建（尚未读盘）文档的初始编码 / 行尾取自偏好设置。读盘文档由
        # _load_file_content 用实际检测值覆盖，因此这里只影响未命名文档
        # 首次保存时的编码与换行符。编码同时作为检测失败时的回退（见
        # file_io.detect_encoding 的 fallback 参数）；非法编码名回退 UTF-8，
        # 否则保存时 text.encode 会抛 LookupError。
        encoding = self.settings.get_value(
            'preferences', 'default_encoding') or 'utf-8'
        try:
            codecs.lookup(encoding)
        except (LookupError, TypeError):
            encoding = 'utf-8'
        self.file_encoding = encoding
        self.has_bom = False
        # 读盘时是否用 U+FFFD 替换过无法解码的字节。为 True 时保存前需用户
        # 明确确认，否则第一次 Ctrl+S 就会把原字节永久替换掉。
        self._has_decode_errors = False
        self.line_ending = normalize_line_ending(
            self.settings.get_value('preferences', 'default_line_ending'))
        # 程序化读盘期间（_load_file_content 的 set_text）置 True。set_text 会
        # 触发 buffer 'changed' 信号，但这是会话恢复/懒加载/文件打开，并非用户
        # 编辑——auto_build 据此跳过启动即重编。仅 auto_build 读取此标志，
        # parser 等其它 'changed' 观察者仍照常收到通知以初始化文档结构。
        self._loading_from_disk = False
        # 自上次构建以来被用户改过的行区间（0-based，闭区间），供增量编译的
        # 改动高亮换成 PDF 矩形。上限与合并见 _mark_dirty_lines。
        self._dirty_line_ranges = []
        # 延迟子系统 idle 对全部文档类型调度（sticky_scroll / multicursor
        # 对 bibtex / other 文档同样适用）。
        self._deferred_features_idle_id = GLib.idle_add(self._init_deferred_features)

        self.settings.connect('settings_changed', self.on_settings_changed)

        self.style_manager = Adw.StyleManager.get_default()
        self._theme_handler_id = self.style_manager.connect('notify::dark', self.on_theme_colors_changed)

    def _init_deferred_features(self):
        '''延迟构造编辑器增强子系统（idle 回调，也可经
        ensure_editor_features 同步调用）。

        全部文档：sticky_scroll（顶部常驻当前章节标题条；此前 StickyScroll
        类已存在但从未被实例化，导致功能不生效——drawing_area 挂进编辑器
        overlay，生命周期随文档）、multicursor。
        仅 LaTeX：begin_end_highlight、spellchecking（enchant 后端 + latex.lang
        的 no-spell-check 上下文跳过）、update_matching_blocks、
        bracket_completion、autocomplete。

        构造前文档可能已被关闭（如快速新建后立即关闭）：此时不再构造——
        它们会向已失效的 source_view 挂控制器、向主窗口 overlay 挂已失效的
        补全 widget，造成引用泄漏与报错。
        '''
        self._deferred_features_idle_id = None
        if self._is_shutdown:
            return False

        if not self._editor_features_ready:
            self.sticky_scroll = sticky_scroll.StickyScroll(self)
            self.multicursor = multicursor.MultiCursor(self)
            self.same_word_highlight = same_word_highlight.SameWordHighlight(self)
            self.overview_map = overview_map.OverviewMap(self)
            self._editor_features_ready = True

        if self.is_latex_document() and not self._latex_features_ready:
            self.begin_end_highlight = begin_end_highlight.BeginEndHighlight(self)
            self.spellchecking = spellchecking.SpellChecker(self)
            self.chktex = chktex_linter.ChktexLinter(self)
            self.update_matching_blocks = update_matching_blocks.UpdateMatchingBlocks(self)
            self.bracket_completion = bracket_completion.BracketCompletion(self)
            self.autocomplete = autocomplete.Autocomplete(self)
            self.snippet_expansion = snippet_expansion_controller.SnippetExpansionController(self)
            self._latex_features_ready = True

            # on_new_active_document 在 idle 之前就已执行，当时 autocomplete
            # 尚未构造，overlay 挂载被 try/except 跳过。此处补做。
            workspace = ServiceLocator.get_workspace()
            is_active = workspace is not None and workspace.active_document is self
            if is_active:
                main_window = ServiceLocator.get_main_window()
                try:
                    main_window.preview_paned_overlay.add_overlay(self.autocomplete.widget.view)
                except AttributeError:
                    pass

        # Typst 只构造语言无关的拼写检查：chktex / begin-end / 数学补全都是
        # LaTeX 语义。拼写检查的核心是 GtkSource context class + 正则，typst.lang
        # 已为代码/公式/标签标注 no-spell-check，可直接复用。
        if self.is_typst_document() and not self._typst_features_ready:
            self.spellchecking = spellchecking.SpellChecker(self)
            self._typst_features_ready = True

        return False

    def ensure_editor_features(self):
        '''同步补齐延迟构造的编辑器子系统。

        调用时机：workspace.set_active_document 在发出激活信号前调用；
        其它需要在 idle 完成前访问 sticky_scroll / multicursor /
        begin_end_highlight 等属性的路径亦可调用。幂等：全部就绪或文档已
        shutdown 时直接返回；若 idle 尚未执行则取消之（改为同步构造，
        避免与 idle 双重构造）。
        '''
        latex_ready = (self._latex_features_ready or not self.is_latex_document())
        typst_ready = (self._typst_features_ready or not self.is_typst_document())
        if self._editor_features_ready and latex_ready and typst_ready:
            return
        if self._is_shutdown:
            return
        if self._deferred_features_idle_id is not None:
            GLib.Source.remove(self._deferred_features_idle_id)
            self._deferred_features_idle_id = None
        self._init_deferred_features()

    def shutdown(self):
        '''文档关闭时由 workspace.remove_document 调用，清理信号连接与
        挂起的 idle 回调，防止已关闭文档的回调仍被触发（内存泄漏 + 报错）。

        settings / style_manager 是进程级单例，不随文档释放。若不断开
        连接，单例会持续持有文档的回调引用，文档对象无法被 GC 回收，
        且后续设置/主题变更会调到已失效的 on_settings_changed /
        on_theme_colors_changed（后者会 set_style_scheme 到已销毁的
        source_buffer，可能触发 GTK 警告）。
        '''
        self._is_shutdown = True
        self._cancel_waiting_for_size()
        self.finish_snippet_session()

        # 取消尚未执行的 idle 回调；若已执行则 id 已在回调内清为 None。
        if self._deferred_features_idle_id is not None:
            GLib.Source.remove(self._deferred_features_idle_id)
            self._deferred_features_idle_id = None
        # 取消懒加载 idle：文档关闭时内容可能尚未加载，无需再读。
        if self._lazy_load_idle_id is not None:
            GLib.Source.remove(self._lazy_load_idle_id)
            self._lazy_load_idle_id = None
        # 取消 undo 分组定时器，防止文档关闭后回调访问已释放的 buffer。
        if self._undo_timeout_id is not None:
            GLib.Source.remove(self._undo_timeout_id)
            self._undo_timeout_id = None
        # Typst parser 的解析防抖定时器。
        parser = getattr(self, 'parser', None)
        if parser is not None:
            try:
                parser.shutdown()
            except (AttributeError, TypeError):
                pass
        # 先关闭 Typst/PDF 预览：Web 预览需要通过仍连接的 Tinymist session
        # 发送 doKillPreview。若先 detach LSP，共享会话还活着时会漏杀任务。
        preview = getattr(self, 'preview', None)
        if preview is not None:
            try:
                preview.shutdown()
            except Exception:
                pass

        # Tinymist 语言客户端：didClose + 引用计数释放。
        language_client = getattr(self, 'typst_lsp', None)
        if language_client is not None:
            try:
                language_client.shutdown()
            except Exception:
                pass
        language_ui = getattr(self, 'typst_lsp_ui', None)
        if language_ui is not None:
            try:
                language_ui.shutdown()
            except Exception:
                pass

        # 断开单例信号连接。
        # settings 是 Observable（自定义观察者模式），disconnect 接受
        # (change_code, callback)；Python 3 中同一实例的绑定方法 hash/eq
        # 一致，故可在 disconnect 时再次传 self.on_settings_changed。
        # style_manager 是 GObject，disconnect 接受 handler_id。
        try:
            self.settings.disconnect('settings_changed', self.on_settings_changed)
        except (TypeError, KeyError, AttributeError):
            pass
        try:
            self.style_manager.disconnect(self._theme_handler_id)
        except (TypeError, AttributeError):
            pass

        # gutter 连接了 settings 单例信号 + idle 回调 + 减速 timeout,
        # 需显式清理,否则 settings 单例持有 gutter→document 引用导致无法 GC。
        gutter = getattr(self, 'gutter', None)
        if gutter is not None:
            try:
                gutter.shutdown()
            except Exception:
                pass

        # sticky scroll 的 drawing_area 挂在编辑器 overlay 上、并连接了 parser
        # 的 finished_parsing / settings 单例信号，需显式移除 overlay + 断开连接，
        # 否则 settings 单例持有文档引用导致无法 GC、且切换主题/设置时回调访问
        # 已失效的 drawing_area。
        sticky = getattr(self, 'sticky_scroll', None)
        if sticky is not None:
            try:
                sticky.shutdown()
            except Exception:
                pass

        same_word = getattr(self, 'same_word_highlight', None)
        if same_word is not None:
            try:
                same_word.shutdown()
            except Exception:
                pass

        overview = getattr(self, 'overview_map', None)
        if overview is not None:
            try:
                overview.shutdown()
            except Exception:
                pass

        # 搜索栏监听 buffer changed / style-scheme 以维护选区作用域高亮，
        # 关闭文档时取消 idle 并断开这两个信号。
        search = getattr(self, 'search', None)
        if search is not None:
            try:
                search.shutdown()
            except Exception:
                pass

        # bookmarks 连接了 source_buffer 的 insert-text / delete-range 信号,
        # 需断开以防止已关闭文档的回调继续被触发。
        bookmarks = getattr(self, 'bookmarks', None)
        if bookmarks is not None:
            try:
                bookmarks.shutdown()
            except Exception:
                pass

        # ai_annotations 同样连接了 source_buffer 的 delete-range 信号。
        annotations = getattr(self, 'ai_annotations', None)
        if annotations is not None:
            try:
                annotations.shutdown()
            except Exception:
                pass

        # spellchecking 连接了 settings / style_manager 单例信号 + 防抖与
        # 分片 idle 回调，需显式清理（取消回调、断开连接、清除错误标记），
        # 否则单例持有文档引用阻碍 GC、关闭后回调访问已失效的 buffer。
        spell = getattr(self, 'spellchecking', None)
        if spell is not None:
            try:
                spell.shutdown()
            except Exception:
                pass

        # chktex 连接了 settings 单例信号 + 防抖回调与后台线程，需显式清理
        # （同 spellchecking：断开连接、作废在途结果、清除波浪线标记），
        # 否则单例持有文档引用阻碍 GC、关闭后回调访问已失效的 buffer。
        chktex = getattr(self, 'chktex', None)
        if chktex is not None:
            try:
                chktex.shutdown()
            except Exception:
                pass

        # multicursor 连接了 source_buffer 的 changed / undo / redo 信号，挂了
        # 滚动 adjustment 与尺寸观察器，也挂载了 overlay，需清理以防止已关闭
        # 文档的回调继续触发和 UI 残留。
        mc = getattr(self, 'multicursor', None)
        if mc is not None:
            try:
                mc.shutdown()
            except Exception:
                pass

        # 片段预览前端连接了 settings 单例信号 + buffer changed 信号，需
        # 断开并作废各自的挂起请求；共用的编译引擎最后关闭（删除会话级
        # 临时目录）。LaTeX 专属。
        mp = getattr(self, 'math_preview', None)
        if mp is not None:
            try:
                mp.shutdown()
            except Exception:
                pass

        tp = getattr(self, 'tikz_preview', None)
        if tp is not None:
            try:
                tp.shutdown()
            except Exception:
                pass

        engine = getattr(self, 'snippet_engine', None)
        if engine is not None:
            try:
                engine.shutdown()
            except Exception:
                pass

        # bracket_completion / autocomplete 连接了 settings 单例信号 + idle
        # 回调,需断开 + 取消挂起 idle。它们是 LaTeX 专属子系统,延迟到 idle
        # 构造,文档可能在构造前就被关闭(此时属性不存在)。
        for attr in ('bracket_completion', 'autocomplete', 'snippet_expansion'):
            module = getattr(self, attr, None)
            if module is not None and hasattr(module, 'shutdown'):
                try:
                    module.shutdown()
                except Exception:
                    pass

        # 以下模块仅连接了 settings 单例信号(无 idle/timeout 资源),
        # 集中断开即可。settings 是进程级单例,不断开会导致单例持续持有
        # 模块→document 引用,文档对象无法被 GC 回收,且后续设置变更会调到
        # 已失效的 on_settings_changed。
        for module in (self.presenter, self.code_folding):
            try:
                self.settings.disconnect('settings_changed', module.on_settings_changed)
            except (TypeError, KeyError, AttributeError):
                pass

        # statusbar 连接了 workspace.build_log(进程级单例),需断开,否则
        # 关闭文档后构建完成仍回调已关闭文档的状态栏,单例持有引用阻碍 GC。
        statusbar = getattr(self, 'statusbar', None)
        if statusbar is not None:
            try:
                statusbar.shutdown()
            except Exception:
                pass
        # LaTeX 专属模块,可能尚未构造。
        # parser 挂有防抖定时器(GLib.timeout_add),需取消以免对已关闭文档
        # 的 buffer 触发解析回调。
        parser = getattr(self, 'parser', None)
        if parser is not None and hasattr(parser, 'stop'):
            try:
                parser.stop()
            except Exception:
                pass

        # update_matching_blocks 仅连接 settings,断开即可。
        umb = getattr(self, 'update_matching_blocks', None)
        if umb is not None:
            try:
                self.settings.disconnect('settings_changed', umb.on_settings_changed)
            except (TypeError, KeyError, AttributeError):
                pass
        # begin_end_highlight 同样仅连接 settings 信号,但仅 LaTeX 文档构造。
        # 不断开会持有文档引用阻碍 GC,且后续设置变更会调到失效的 on_settings_changed。
        beh = getattr(self, 'begin_end_highlight', None)
        if beh is not None:
            try:
                self.settings.disconnect('settings_changed', beh.on_settings_changed)
            except (TypeError, KeyError, AttributeError):
                pass
        # build_widget 连接 settings 且持有构建计时器 timeout,需 shutdown
        # 停止计时器 + 断开 settings。
        bw = getattr(self, 'build_widget', None)
        if bw is not None:
            try:
                bw.shutdown()
            except Exception:
                pass
            try:
                self.settings.disconnect('settings_changed', bw.on_settings_changed)
            except (TypeError, KeyError, AttributeError):
                pass

        # 取消高亮淡出 timeout：文档关闭时若仍有 tag 在淡出（最多 ~1.75s），
        # 回调会持续访问已逻辑失效的 source_buffer 并持有 document 引用阻碍 GC。
        if self._highlight_timeout_id is not None:
            try:
                GLib.Source.remove(self._highlight_timeout_id)
            except (ValueError, RuntimeError):
                pass
            self._highlight_timeout_id = None

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter

        # 用户在 Preferences 中切换了编辑器配色方案。
        # ServiceLocator.set_style_scheme_name 在 set_value 前已清空缓存，
        # 此处 get_style_scheme 会重新读取设置返回新方案；应用到 source_buffer。
        # 系统主题切换走 on_theme_colors_changed 路径，与此互不干扰。
        if item == 'editor_style_scheme':
            self.source_buffer.set_style_scheme(ServiceLocator.get_style_scheme())

    def on_theme_colors_changed(self, style_manager, pspec=None):
        self.source_buffer.set_style_scheme(ServiceLocator.get_style_scheme())

    def set_filename(self, filename):
        # 换了文件名就没有可用的磁盘版本基线：不重置会把旧文件的签名
        # 拿去和新路径比较，Save As 本身就会误报冲突。
        previous_filename = self.filename
        self._disk_signature = None
        if filename == None:
            self.filename = filename
            # 维持「有保存点基线 ⇒ 有文件名」这条不变式：基线记录的是"内容与
            # 某个磁盘文件一致"，文件名一旦没了（磁盘上被删、Save As 前放弃）
            # 这个断言就不再成立，留着会让未命名文档被误判成已保存。
            self.invalidate_save_point()
        else:
            self.filename = os.path.realpath(filename)
        if self.filename != previous_filename or filename is None:
            # 新路径/未命名身份不再属于旧的失效读取。是否真的可加载由调用方
            # （定位后的 reload、另存为成功）决定；这里只清 UI，避免旧错误
            # 状态一直盖住新文档。若调用方随后读取失败，会重新置位。
            clear_unavailable = getattr(self, '_set_content_unavailable', None)
            if callable(clear_unavailable):
                clear_unavailable(False)
        self.add_change_code('filename_change', filename)

    def get_filename(self):
        return self.filename

    def update_build_diagnostics(self):
        '''从根文档的编译日志里挑出属于本文件路径的错误/警告行号，
        驱动编辑器 gutter 色条与 source buffer 整行高亮，并保留行内描述
        供悬停提示使用。'''
        # line_number(1-based) -> [description, ...]
        error_map = dict()
        warning_map = dict()

        source = None
        workspace = ServiceLocator.get_workspace()
        root_build_system = None
        if workspace is not None:
            if getattr(self, 'is_typst_document', lambda: False)():
                root_getter = getattr(
                    workspace, 'get_typst_root_for_document', None)
                if root_getter is not None:
                    root_document = root_getter(self)
                else:
                    root_document = getattr(
                        workspace, 'typst_root_document', None)
            else:
                root_getter = getattr(workspace, 'get_root_for_document', None)
                if root_getter is not None:
                    root_document = root_getter(self)
                else:
                    root_document = workspace.root_document
            if root_document is not None:
                root_build_system = getattr(root_document, 'build_system', None)
        build_system = getattr(self, 'build_system', None)
        if root_build_system is not None:
            source = root_build_system.build_log_data['items']
        elif build_system is not None:
            source = build_system.build_log_data['items']

        if source:
            for item in source:
                type_name, stage, filename, line_number, description = item
                if line_number < 1:
                    continue
                if self.filename is None or filename != self.filename:
                    continue
                if type_name == 'Error':
                    error_map.setdefault(line_number, list()).append(description)
                elif type_name == 'Warning':
                    warning_map.setdefault(line_number, list()).append(description)

        self.build_diagnostics.set_diagnostics(error_map, warning_map)

    def get_dirname(self):
        if self.filename != None:
            return os.path.dirname(self.filename)
        else:
            return ''

    def get_displayname(self):
        if self.filename != None:
            return self.get_filename()
        else:
            return self.displayname
        
    def set_displayname(self, displayname):
        self.displayname = displayname
        self.add_change_code('displayname_change')

    def get_basename(self):
        if self.filename != None:
            return os.path.basename(self.filename)
        else:
            return self.displayname

    def get_last_activated(self):
        return self.last_activated
        
    def set_last_activated(self, date):
        self.last_activated = date

    def populate_from_filename(self, preserve_view=False, failure=None):
        '''从 filename 读入内容，返回是否成功。

        failure 是可选的 dict：失败原因以 (reason, error) 写进
        failure['reason'] / failure['error']，供用户显式打开的入口区分
        「文件已不存在」和「存在但无法读取」；reason 取 helpers.file_load_failure
        的 LOAD_FAILURE_* 常量。不传则完全静默，
        编程式路径（外部改动重载、搜索替换同步）保持现有行为。
        '''
        def _fail(reason, error=None):
            if failure is not None:
                failure['reason'] = reason
                failure['error'] = error
            return False

        if self.filename == None: return _fail(LOAD_FAILURE_NO_FILENAME)
        try:
            if not os.path.isfile(self.filename):
                # 只报告「这次读盘没成功」，不动 filename / 缓冲区。调用方（外部
                # 改动重载、搜索替换后的同步）才是决定后续动作的人：清掉路径会
                # 让已打开文档静默变成未命名文档，后续保存、构建与关闭确认都
                # 失去原路径依据。打开失败的新文档本来就不会加入工作区。
                return _fail(LOAD_FAILURE_MISSING)

            self._load_file_content(preserve_view=preserve_view)
        except OSError as error:
            # 存在但不可读、读取时被移走、磁盘 IO 错误等都走同一个失败出口，
            # 不要让打开文档的回调被异常打断。读取过程中被移走同样归为
            # 「已不存在」：重试没有意义，用户需要的是定位文件。
            print('NeoSetzer: could not read {}: {}'.format(
                self.filename, error), file=sys.stderr)
            if isinstance(error, FileNotFoundError) or not os.path.lexists(self.filename):
                return _fail(LOAD_FAILURE_MISSING, error)
            return _fail(LOAD_FAILURE_UNREADABLE, error)
        return True

    @staticmethod
    def _detect_line_ending(data):
        '''检测文件的换行符格式：终止符里出现最多的那种，平票 LF > CRLF > CR。

        按计数判定，不按"见过一次 \\r\\n 就算 CRLF 文件"：后者会让 2002 行 LF
        混 1 行 CRLF 的文件在保存时被整体改写成 CRLF——git 管理的工程里就是
        整篇 diff 加 blame 漂移。空文件与无终止符返回 LF。调用方应传入文本
        （解码后）而非原始字节，否则 UTF-16 等多字节编码会被误判。
        '''
        from setzer.helpers.line_ending import dominant_line_ending
        return dominant_line_ending(data)

    @staticmethod
    def _strip_bom_bytes(raw_bytes):
        '''移除文件开头的 BOM 字节（如果存在）。

        支持 UTF-8 BOM (EF BB BF)、UTF-16 LE BOM (FF FE)、
        UTF-16 BE BOM (FE FF)。只移除 BOM 字节，不修改其他内容。
        '''
        if raw_bytes.startswith(b'\xef\xbb\xbf'):
            return raw_bytes[3:]
        if raw_bytes.startswith(b'\xff\xfe'):
            return raw_bytes[2:]
        if raw_bytes.startswith(b'\xfe\xff'):
            return raw_bytes[2:]
        return raw_bytes

    @staticmethod
    def _prepend_bom(encoded_bytes, encoding):
        '''根据编码类型在字节开头添加对应的 BOM。

        只在 has_bom=True 时调用，支持 utf-8/utf-16-le/utf-16-be。
        '''
        enc = encoding.lower().replace('-', '_')
        if enc in ('utf_8', 'utf8'):
            return b'\xef\xbb\xbf' + encoded_bytes
        if enc in ('utf_16_le', 'utf16_le', 'utf_16le'):
            return b'\xff\xfe' + encoded_bytes
        if enc in ('utf_16_be', 'utf16_be', 'utf_16be'):
            return b'\xfe\xff' + encoded_bytes
        return encoded_bytes

    def set_buffer_content(self, text):
        '''程序化整篇写入缓冲区（会话恢复、自动恢复等路径）。

        自带 _loading_from_disk 纪律：进入置位、退出还原旧值（可嵌套）。
        直写 set_text 会触发 insert-text 信号 → _ensure_undo_group 开用户组
        并挂 500ms 定时器；随后 end_irreversible_action 清空撤销栈，定时器
        触发时 end_user_action 在空撤销栈上取队尾条目（g_queue_peek_tail
        返回 NULL 被直接解引用）——GTK 段错误。所有不经 _load_file_content
        的整篇写入都必须走本方法。
        '''
        prev = self._loading_from_disk
        self._close_undo_group()
        self._loading_from_disk = True
        begun = False
        try:
            self.source_buffer.begin_irreversible_action()
            begun = True
            self.source_buffer.set_text(text)
        finally:
            if begun:
                self.source_buffer.end_irreversible_action()
            self._loading_from_disk = prev

    def _load_file_content(self, preserve_view=False):
        '''读取文件内容并填入 source_buffer。

        从 populate_from_filename 抽出，供懒加载复用：会话恢复时非活跃文档
        延迟调用此方法（idle 或激活时），避免启动期同步读取 N 个大文件。
        加载后应用 _restore_cursor_offset / _restore_scroll_offset（若存在），
        因为懒加载文档在 _restore_document_states idle 时缓冲区尚为空，
        偏移恢复会失败——此处补做。

        同时检测原始换行符格式（CRLF / CR / LF）并按文件缓存计数，保存时按
        多数那种统一。缓冲区其实原样留着 \\r（GTK4 的 GtkTextBuffer 只做 \\n
        断行，实测 set_text("a\\r\\nb\\rc\\n") 回读不变、行数为 4），但"留着"
        不等于"是用户想要的"：从 PDF / 文献粘贴进来的段落会带行内 \\r，保存
        时要按判定结果统一掉，所以仍需外部记录目标格式与构成计数。

        preserve_view=True 用于「已打开文档的重载」（外部改动自动重载、
        对话框重载、git discard 同步）：抹除缓冲区之前先记录当前光标/
        选区/滚动，复用 _restore_* 恢复链路，重载后跳回原位而非第 1 行。
        首次打开 / 会话恢复走默认 False，行为不变。
        '''
        if preserve_view:
            buf = self.source_buffer
            self._restore_cursor_offset = buf.get_iter_at_mark(
                buf.get_insert()).get_offset()
            self._restore_selection_bound_offset = buf.get_iter_at_mark(
                buf.get_selection_bound()).get_offset()
            scrolled_window = getattr(getattr(self, 'view', None),
                                      'scrolled_window', None)
            if scrolled_window is not None:
                try:
                    self._restore_scroll_offset = \
                        scrolled_window.get_vadjustment().get_value()
                except Exception:
                    pass
        # 先以二进制读取原始字节，按检测到的编码解码后再统计换行符
        with open(self.filename, 'rb') as f:
            raw_bytes = f.read()

        # 先去掉 BOM（如果存在），再用正确的编码解码
        raw_bytes_no_bom = self._strip_bom_bytes(raw_bytes)

        # 检测编码并用正确的编码解码。检测全部失败时回落到用户偏好的
        # default_encoding；非法编码名会在 detect_encoding 内退回 UTF-8。
        # getattr 兜底：重载路径的测试/会话对象可能尚未跑完 __init__。
        fallback_encoding = getattr(self, 'file_encoding', '') or 'utf-8'
        self.file_encoding, self.has_bom = detect_encoding(
            raw_bytes, fallback=fallback_encoding)
        self._has_decode_errors = False
        try:
            text = raw_bytes_no_bom.decode(self.file_encoding)
        except UnicodeDecodeError:
            self._has_decode_errors = True
            text = raw_bytes_no_bom.decode(self.file_encoding, errors='replace')
        except LookupError:
            self.file_encoding = 'utf-8'
            self.has_bom = False
            try:
                text = raw_bytes_no_bom.decode(self.file_encoding)
            except UnicodeDecodeError:
                self._has_decode_errors = True
                text = raw_bytes_no_bom.decode(
                    self.file_encoding, errors='replace')

        # 换行符必须在解码后的文本上统计：UTF-16 等宽编码的 CR/LF 是多字节
        # 序列，直接数原始字节会把 \r\n 拆成孤立的 CR 与 LF，平票后误判为 LF。
        from setzer.helpers.line_ending import count_line_endings
        self._line_ending_counts = count_line_endings(text)
        self.line_ending = self._detect_line_ending(text)

        # 预置行号宽度：在 set_text 之前用文件真实行数把 gutter 宽度算好，
        # 避免大文档加载后行数从 0 跳到几千时行号区域“突然变宽”的跳变。
        # text.count('\n') + 1 是 O(1) 计数；空文件记 1 行，保持最小宽度。
        line_count = text.count('\n') + 1
        if getattr(self, 'gutter', None) is not None:
            self.gutter.presize_for_line_count(line_count)

        # 标记程序化读盘：set_text 会同步触发 buffer 'changed' → auto_build
        # 的 on_document_changed。此处的 changed 并非用户编辑（会话恢复/懒加载
        # /文件打开），auto_build 据此标志跳过，避免每次启动都白白重编一次。
        # 用 try/finally 保证异常路径也能复位，否则该文档后续真实编辑会被永久忽略。
        # 书签重载锚点快照：_loading_from_disk 置位期间 Bookmarks 的信号回调
        # 被跳过（整篇 set_text 的"全删全插"会先把书签塌缩到 0 行再平移到
        # 越界），位置改由载入后的内容锚点重锚恢复。必须在 set_text 之前取，
        # 此时缓冲区还是旧内容。
        bookmarks_snapshot = (
            self.bookmarks.snapshot_anchors()
            if getattr(self, 'bookmarks', None) is not None else []
        )
        self._loading_from_disk = True
        try:
            # 清除上一份内容的编辑记录：程序化载入没有增量编辑语义，若残留
            # 旧值（同一文档对象重载时），code_folding 等观察者会拿陈旧
            # offset 做平移，破坏折叠状态。观察者以 None 判别"整篇载入"。
            if hasattr(self.parser, 'last_edit'):
                self.parser.last_edit = None
            # 整篇写入收敛到 set_buffer_content：其内部还原旧值，不影响本层
            # 守卫，且防止 insert-text → _ensure_undo_group 在 irreversible
            # action 期间开组（否则 500ms 后 end_user_action 段错误）。
            self.set_buffer_content(text)
            self.source_buffer.set_modified(False)
            # 建立保存点：基线读缓冲区实际内容，不直接用解码出的 text——
            # 比对两侧必须同源，否则预筛与整串比较永远对不上。
            self.capture_save_point()

            # set_text 会以单次 insert-text 信号提交全部内容，若不拦截，
            # parser 的防抖器会在 ~200ms 后再跑一遍全量解析并 emit
            # 'finished_parsing'——所有下游观察者（code_folding、sticky_scroll
            # 等）在打开路径上各执行两遍。_loading_from_disk 使 on_insert_text/
            # on_text_deleted 跳过调度；这里显式触发一次全量解析（仅 LaTeX
            # parser 实现该方法，其他类型忽略），保证打开后立即可用。
            initial_parse = getattr(self.parser, 'initial_parse', None)
            if callable(initial_parse):
                initial_parse(text)
        finally:
            self._loading_from_disk = False
        # 书签定位恢复：懒加载首载优先应用状态文件中暂存的持久化数据
        # （load_document_state 在 buffer 为空时只存不应用）；普通重载则按
        # 载入前的快照重锚。两者都走内容锚点，外部改动后不静默错位。
        bookmarks = getattr(self, 'bookmarks', None)
        if bookmarks is not None:
            if bookmarks.has_pending_restore():
                bookmarks.apply_pending_restore()
            elif bookmarks_snapshot:
                bookmarks.restore_from_anchors(bookmarks_snapshot)
        annotations = getattr(self, 'ai_annotations', None)
        if annotations is not None:
            has_pending = getattr(annotations, 'has_pending_restore', None)
            apply_pending = getattr(annotations, 'apply_pending_restore', None)
            if callable(has_pending) and callable(apply_pending) and has_pending():
                apply_pending()
        if not preserve_view:
            self.place_cursor(0, 0)
        self.update_save_date()
        # 缓冲区内容此刻等于刚读到的磁盘版本：登记版本基线，之后保存前
        # 若签名对不上就说明文件被外部改过。
        self.capture_disk_signature()

        # 更新状态栏的编码显示（已在 __init__ 初始化，这里根据实际检测结果更新）
        if getattr(self, 'statusbar', None) is not None:
            self.statusbar.update_encoding_display()

        # 懒加载文档的游标/滚动恢复：_restore_document_states idle 在内容
        # 加载前运行时偏移无效（缓冲区空），此处内容已就绪，补做恢复。
        self.apply_restored_cursor()
        # 内容锚点（行号 + 行文本）优先于像素偏移：像素依赖折行宽度，窗口
        # 宽度一变就会停在别处。锚点解析不出目标行时回退像素。
        anchor = getattr(self, '_restore_scroll_anchor', None)
        scroll_offset = getattr(self, '_restore_scroll_offset', None)
        if anchor is not None:
            self._restore_scroll_anchor = None
            try:
                restore_anchor = getattr(
                    self.view, 'restore_session_scroll_anchor', None)
                if callable(restore_anchor):
                    GLib.idle_add(self._apply_scroll_anchor, anchor,
                                  scroll_offset)
                    scroll_offset = None
            except Exception:
                pass
        if scroll_offset is not None:
            try:
                adj = self.view.scrolled_window.get_vadjustment()
                # 显式函数返回 False 移除源。不能用返回元组的 lambda——
                # 非空元组恒为真值，idle 会每轮主循环永久重调度（与
                # workspace_controller._restore_document_states 中已修复的
                # 同类问题；此处曾漏改）。
                def _apply_scroll_offset(a=adj, v=scroll_offset):
                    a.set_value(v)
                    return False
                GLib.idle_add(_apply_scroll_offset)
            except Exception:
                pass
        self._restore_scroll_offset = None

    def _apply_scroll_anchor(self, anchor, scroll_offset=None):
        '''应用会话内容锚点；解析不出目标行时回退到像素偏移恢复。

        锚点恢复排在 idle：此时视图已完成首次布局，行几何与 adjustment 上界都已就绪，按行计算的目标位置才不会被钳制。
        '''
        try:
            restore_anchor = getattr(
                self.view, 'restore_session_scroll_anchor', None)
            if callable(restore_anchor) and restore_anchor(anchor):
                return False
        except Exception:
            pass
        # 锚点失效（该行已被删除等）：退回像素偏移，至少停在近似位置。
        if scroll_offset is not None:
            try:
                adj = self.view.scrolled_window.get_vadjustment()
                adj.set_value(scroll_offset)
            except Exception:
                pass
        return False

    def reload_from_disk(self):
        '''从磁盘重载缓冲区（git discard 后同步编辑器显示）。

        复用 _load_file_content 的全部纪律（编码/BOM/换行检测、gutter 预置宽、
        set_buffer_content 的撤销栈守卫、initial_parse）；preserve_view=True
        让重载后光标/滚动跳回原位而非第 1 行。'''
        self._load_file_content(preserve_view=True)

    def _load_content_if_pending(self, retry=False):
        '''懒加载入口：若文档内容尚未加载（_content_pending），同步加载。

        调用时机：
        - workspace.set_active_document：激活文档前同步加载（用户切换到该文档）
        - GLib.idle_add 回调：启动后空闲时后台加载非活跃文档

        幂等：普通调用在 _content_pending 为 False 时直接返回；用户点击
        「重试」时 retry=True 允许在失败后再次读取。
        取消挂起的 idle（若由激活触发，idle 不应再执行）。
        返回是否成功读到内容。
        '''
        if not self._content_pending and not (
                retry and self._content_unavailable):
            return False
        # 取消挂起的 idle 回调（激活时同步加载，idle 不必再跑）
        if self._lazy_load_idle_id is not None:
            GLib.Source.remove(self._lazy_load_idle_id)
            self._lazy_load_idle_id = None
        self._content_pending = False
        if self.filename is not None and os.path.isfile(self.filename):
            try:
                self._load_file_content()
            except OSError as error:
                # isfile 成功不代表随后一定可读：文件可能在两次 stat 之间
                # 被移走，或挂载点/权限暂时异常。与不存在走同一持续状态。
                print('NeoSetzer: could not lazily read {}: {}'.format(
                    self.filename, error), file=sys.stderr)
                self._set_content_unavailable(True)
                return False
            self._set_content_unavailable(False)
            # 真实正文已载入，后续快照可以从 buffer / 折叠状态采集；不再
            # 使用原始会话条目作为覆盖空状态的基底。
            self._session_restore_item = None
            return True
        # 文件在会话恢复后已被移动、删除、替换成目录或暂时不可达。绝不能
        # set_filename(None) 或把空缓冲区当成新内容：原路径是恢复会话、
        # 另存和重新定位的唯一依据。
        self._set_content_unavailable(True)
        return False

    def _set_content_unavailable(self, unavailable, force_notify=False):
        '''切换「首次内容读取失败」状态并通知所属视图。

        force_notify 用于定位失败后恢复旧路径：布尔状态没有变化，但视图
        需要重新读取 filename，把尝试过的新路径换回原路径。
        '''
        unavailable = bool(unavailable)
        changed = unavailable != self._content_unavailable
        self._content_unavailable = unavailable
        # 磁盘轮询由 DocumentController.save_date_loop 提前处理该状态；
        # 这里不能标脏或作废保存点，因为缓冲区里还没有任何文件正文。
        if changed or force_notify:
            self.add_change_code('content_availability_changed', unavailable)

    def retry_load_content(self):
        '''用户在失效状态页点击「重试」：重新读取原路径。'''
        return self._load_content_if_pending(retry=True)

    def relocate_and_load(self, filename):
        '''把尚未载入的失效文档指向新路径并立即读取。

        只有新内容读成功后才通过 set_filename 提交身份；失败则恢复旧路径
        与不可用状态。调用方负责查重和 UI loading 反馈。
        '''
        previous_filename = self.filename
        self.filename = os.path.realpath(filename)
        self._content_pending = True
        if self._load_content_if_pending():
            self.set_filename(filename)
            # set_filename 按 Save As 语义清空旧路径签名；这里读取已经成功，
            # 重新登记新路径的磁盘基线，供后续外部修改/删除检测使用。
            capture_signature = getattr(self, 'capture_disk_signature', None)
            if callable(capture_signature):
                capture_signature()
            return True
        self.filename = previous_filename
        self._set_content_unavailable(True, force_notify=True)
        return False

    def schedule_lazy_load(self):
        '''调度 idle 加载文档内容（会话恢复时对非活跃文档调用）。

        使用 PRIORITY_LOW（=300）让 UI 渲染与交互优先于后台文件读取。
        多个文档各自调度一个 idle，按 GTK 事件循环顺序依次执行——
        不会一次性占满主线程，每个 idle 只读一个文件。
        '''
        self._content_pending = True
        self._lazy_load_idle_id = GLib.idle_add(self._on_lazy_load_idle)

    def _on_lazy_load_idle(self):
        self._lazy_load_idle_id = None
        # 文档可能在 idle 排队期间被关闭（schedule 后立即关闭）
        if self._is_shutdown or not self._content_pending:
            return False
        self._load_content_if_pending()
        return False

    def set_line_ending(self, ending):
        '''把缓冲区里所有行尾就地统一成 ending，并记下保存目标格式。

        只替换终止符本身、且不整篇 set_text：书签 / 折叠 / AI 批注这些缓冲区
        观察者本来就跟着增量编辑平移，整篇替换反而是它们没有预案的路径。
        倒序应用替换区间，前面的偏移就不会被后面的改动影响。文本真的变了，
        所以 modified 由缓冲区自己置位，整段包在一个 undo 步骤里可一键回退。

        ``_line_ending_counts`` 描述的是**磁盘**上的构成，这里刻意不动它——
        改完缓冲区还没写盘，副标题要继续报旧构成直到保存成功。
        返回是否改动了缓冲区内容。
        '''
        from setzer.helpers.line_ending import (
            VALID_LINE_ENDINGS, mismatched_terminators)
        if ending not in VALID_LINE_ENDINGS:
            return False
        text = self.get_all_text()
        if text is None:
            return False
        self.line_ending = ending
        replacements = mismatched_terminators(text, ending)
        if not replacements:
            return False
        buffer = self.source_buffer
        # 成组纪律与 user_action_group 一致，只用既有的 _close_undo_group 与
        # _undo_group_depth：入口收掉尚未落定的打字组（否则命令被并进上一次输入），
        # 抬 depth 让编辑期间的 insert-text / delete-range 不再回到 _ensure_undo_group
        # 嵌套第二层（实测裸 begin/end 后紧随的 Ctrl+Z 取不到这一步），收尾一并合组
        # 并撤掉编辑期间挂上的定时器——留着它会在 500ms 后提前关掉下一次打字的组。
        self._close_undo_group()
        buffer.begin_user_action()
        self._undo_group_depth = 1
        try:
            for start, end in reversed(replacements):
                buffer.delete(buffer.get_iter_at_offset(start),
                              buffer.get_iter_at_offset(end))
                buffer.insert(buffer.get_iter_at_offset(start), ending)
        finally:
            self._close_undo_group()
        return True

    def _get_text_for_save(self):
        '''返回已应用原换行格式的完整正文；内容不可用时返回 None。'''
        # 懒加载安全守卫：内容未加载时缓冲区为空，直接保存会用空内容覆盖
        # 原文件（数据丢失）。先同步加载内容再保存。正常流程下非活跃文档
        # 不会被保存（UI 仅对活跃文档触发保存），此守卫防御 Save All /
        # AutoSave 等批量保存路径。
        if self._content_pending:
            self._load_content_if_pending()
        # 首次读取失败时缓冲区是空占位，不是文件内容。所有保存路径（含
        # Save All / 自动构建 / AI 写入）都必须在这里停止，防止空字符串
        # 覆盖稍后重新挂载的原文件或被当成有效正文另存。恢复副本写入正文
        # 时会显式清除该标志。
        if getattr(self, '_content_unavailable', False) is True:
            return None

        text = self.get_all_text()
        if text is None:
            return None

        # 缓冲区里的终止符本就是混合的：读盘进来的行保留原样 \r，编辑中新
        # 插入的只有 \n。按判定出的目标格式统一一趟（一趟，避免 \r\n 被
        # 二次替换成 \r\r\n）。
        from setzer.helpers.line_ending import (
            convert_line_endings, normalize_line_ending)
        return convert_line_endings(
            text, normalize_line_ending(getattr(self, 'line_ending', '\n')))

    def can_encode_with_current_encoding(self):
        '''保存前检查正文能否由原编码完整表示（含未知编码器）。'''
        if getattr(self, '_content_unavailable', False) is True:
            # 没有载入正文，就无从判断编码；返回 True 让保存流程走到统一的
            # 「内容尚未载入」失败出口，而不是误弹 UTF-8 转换对话框。
            return True
        text = self._get_text_for_save()
        if text is None:
            return False
        try:
            text.encode(self.file_encoding)
        except (UnicodeEncodeError, LookupError):
            return False
        return True

    def has_unconfirmed_decode_errors(self):
        '''读盘时发生过替换解码，且替换字符仍留在当前正文中。'''
        if not getattr(self, '_has_decode_errors', False):
            return False
        if getattr(self, '_content_pending', False):
            self._load_content_if_pending()
        text = self.get_all_text()
        return text is not None and '\ufffd' in text

    def save_to_disk(self, show_toast=True, allow_overwrite_external=False,
                     allow_decode_loss=False, target_filename=None):
        '''把缓冲区写入磁盘；target_filename 仅供「另存为」指定新路径。

        指定不同的目标路径时，文档当前的 filename 保持不变，直到目标文件
        真正写成功才由 set_filename 提交。这样权限不足、路径无效或磁盘满时，
        标题栏、后续 Ctrl+S、构建目标与会话状态仍指向保存着旧内容的旧文件。
        '''
        # 函数级导入：本方法被 tests/python/test_line_ending.py 用 AST 提取后
        # 在 {'os': os} 的最小命名空间里执行，模块级名字那里看不到。
        from setzer.helpers.persistence import (
            atomic_write_user_file, file_matches_bytes)

        if target_filename is not None:
            filename = os.path.realpath(target_filename)
        else:
            filename = self.filename
        if filename == None: return False

        # 实时协作会话中，TeXWerk 服务端负责把 Y.Text 原子写回原文件，并用
        # 磁盘 watcher 回流外部写入。这里若再按本地 buffer 写盘，既会与 120ms
        # 服务端落盘竞争，又会因 rename 造成的 mtime 变化误判外部冲突。
        # （仅用 getattr/builtin，兼容 test_line_ending.py 的 AST 最小命名空间抽取。）
        if getattr(self, '_collab_managed', False) and target_filename is None:
            self.update_save_date()
            self.capture_disk_signature()
            self.source_buffer.set_modified(False)
            self.add_change_code('saved')
            return True

        has_decode_errors = getattr(
            self, 'has_unconfirmed_decode_errors', None)
        if (not allow_decode_loss and callable(has_decode_errors)
                and has_decode_errors()):
            if show_toast:
                from setzer.helpers import toast as toast_helpers
                toast_helpers.show(
                    _('Not saved: parts of the file could not be decoded'),
                    timeout=5, key='save_decode_error')
            return False

        # 保存前轻量磁盘版本检查：外部程序改过同一文件时，不能拿手里的旧
        # 缓冲区直接覆盖。交互式保存由 SaveDocumentDialog 提前询问用户
        # （比较 / 重新载入 / 覆盖）；自动构建、AI fix 等后台路径在这里
        # 安全失败，保留缓冲区内容与磁盘上的外部版本。
        # getattr 兼容 AST 抽取测试里的最小 Fake（那里没有磁盘基线）。
        check_disk_change = getattr(self, 'has_external_disk_change', None)
        # 「另存为」选择当前文件时 target_filename 非空，但写入的仍是这份
        # 文档的磁盘身份，必须和普通保存一样接受外部修改检查；只有真正换到
        # 另一个路径才不适用当前文档的签名基线。
        overwrites_current_file = (
            target_filename is None
            or (self.filename is not None
                and filename == os.path.realpath(self.filename)))
        if (overwrites_current_file and not allow_overwrite_external
                and callable(check_disk_change)
                and check_disk_change()):
            if show_toast:
                from setzer.helpers import toast as toast_helpers
                toast_helpers.show(
                    _('Not saved: the file has changed on disk'),
                    timeout=5, key='save_conflict')
            return False

        text = self._get_text_for_save()
        if text == None:
            if show_toast and getattr(self, '_content_unavailable', False) is True:
                from setzer.helpers import toast as toast_helpers
                toast_helpers.show(
                    _('Not saved: the document could not be loaded. '
                      'Use Locate… or Retry before saving.'),
                    timeout=5, key='save_content_unavailable')
            return False

        try:
            dirname = os.path.dirname(filename)
            # exist_ok=True 一次调用替代 exists + makedirs：dirname 几乎总是存在，
            # 原实现每次保存都做一次多余 stat；exist_ok 时已存在不报错，省一次系统调用。
            if dirname:
                os.makedirs(dirname, exist_ok=True)

            # 编码 + BOM 在写之前全部算完：任何编码错误都发生在落盘动作之前，
            # 失败时磁盘上仍是完整的旧文件。
            try:
                encoded = text.encode(self.file_encoding)
                # 如果原文件有 BOM，保存时保留 BOM 状态
                if self.has_bom:
                    encoded = self._prepend_bom(encoded, self.file_encoding)
            except (UnicodeEncodeError, LookupError):
                # 不静默换编码，更不能用 errors='replace' 把正文字符写成 '?'。
                # 交互式保存由 SaveDocumentDialog 询问用户是否显式转为 UTF-8；
                # 自动保存/后台构建则安全失败并保留 modified 与恢复副本。
                if show_toast:
                    self._show_save_error_toast(
                        _('the document contains characters that cannot be encoded as {encoding}').format(
                            encoding=self.file_encoding))
                return False
            # 内容未变则根本不碰磁盘：原子替换每次都会换新 inode 并刷新 mtime，
            # 一次没改过东西的 Ctrl+S 也会把 latexmk -pvc 之类的外部轮询点着。
            if not file_matches_bytes(filename, encoded):
                atomic_write_user_file(filename, encoded)
        except OSError as e:
            if show_toast:
                self._show_save_error_toast(str(e))
            return False

        # 目标文件已经完整写成功，此刻才提交「另存为」的新身份。写盘失败
        # （包括 makedirs、编码、权限与磁盘满）会在上面直接返回，原 filename
        # 和磁盘基线都不受影响。
        if filename != self.filename:
            self.set_filename(filename)

        # 磁盘上的换行符构成已经等于刚写出去的内容：刷新计数，否则文档属性
        # 里的「Mixed on disk」会在文件被统一之后继续报载入时的旧状态。
        from setzer.helpers.line_ending import count_line_endings
        self._line_ending_counts = count_line_endings(text)
        self.update_save_date()
        self._save_error_notified = False
        self.controller.deleted_on_disk_dialog_shown_after_last_save = False
        self.source_buffer.set_modified(False)
        # 已按用户确认或保留下来的内容写盘，此后磁盘字节与正文一致，
        # 不再需要每次保存重复提示替换解码损失。
        self._has_decode_errors = False
        # 保存成功后缓冲区内容确实等于磁盘：登记保存点，之后撤销 / 手工改回
        # 这份内容时由 _reconcile_save_point 再次清 modified。
        self.capture_save_point()
        # 刚刚写出去的内容就是磁盘版本：刷新签名基线，下一次保存的冲突
        # 检测以这次写盘为起点。
        capture_disk_signature = getattr(self, 'capture_disk_signature', None)
        if callable(capture_disk_signature):
            capture_disk_signature()
        # 通知监听者文档已成功保存（AutoSave 据此删除对应的崩溃恢复临时文件，
        # 避免下次启动误把已保存的旧版本当作可恢复内容）。无参数，与 'changed'
        # 同模式：回调签名 callback(document)。
        self.add_change_code('saved')
        return True

    def _show_save_error_toast(self, error_msg):
        # 「非必要不打扰」：磁盘满/权限问题会随自动保存与自动构建反复触发，
        # 一条失败链只提示一次（stderr/日志不受影响），保存成功后重置。
        if self._save_error_notified:
            return
        self._save_error_notified = True
        from setzer.helpers import toast as toast_helpers
        toast_helpers.show(
            _('Could not save document: {error}').format(error=error_msg),
            # 保存失败可能意味着内容无法落盘；保留到用户手动关闭，不用短 Toast
            # 让关键错误自动消失。同一失败链由 _save_error_notified 去重。
            timeout=0, key='save_error')

    def update_save_date(self):
        # 未命名文档没有 mtime 可读（Save As 前放弃、磁盘文件已删除）。
        # 保持 __init__ 的初值 None；文件不存在时状态栏删除警告继续保留，
        # 不能在这里假装"已成功对齐磁盘版本"。
        if self.filename is None:
            self.save_date = None
            return
        try:
            self.save_date = os.path.getmtime(self.filename)
        except OSError:
            # 用户还在决策框里（重载 / 保留当前版本）时文件被删：此刻没有
            # 可信的磁盘时间戳。保存警告不动，交给 2s 轮询转入删除流程，
            # 不要从对话框回调里抛 FileNotFoundError。
            self.save_date = None
            return
        # 成功保存、重新载入或明确处理磁盘版本后，磁盘警告已完成本轮使命；
        # 文件仍不存在时不会走到这里，Deleted from disk 警告继续保留。
        statusbar = getattr(self, 'statusbar', None)
        if statusbar is not None:
            statusbar.clear_disk_warning()

    def get_disk_status(self):
        '''一次 os.stat 返回 (deleted, changed)，供 save_date_loop 每 2s 轮询。

        原实现分别用 get_deleted_on_disk（os.path.isfile）与
        get_changed_on_disk（os.path.getmtime），两次独立 stat。正常情况
        （文件存在且未变更）每文档每 2s 2 次 stat，N 文档 = N 次 stat/秒。
        合并为单 os.stat 省 50% syscall；HDD/网络盘 stat 延迟叠加时收益显著。

        deleted 语义保持与原 os.path.isfile 一致：不存在或非常规文件
        （如被目录替换）均视为已删除。
        '''
        try:
            st = os.stat(self.filename)
        except FileNotFoundError:
            return (True, False)
        except OSError:
            # 权限不足等：当作未删除未变更，避免误弹「已删除」对话框。
            return (False, False)
        if not stat.S_ISREG(st.st_mode):
            return (True, False)
        return (False, self.save_date is not None and self.save_date <= st.st_mtime - 0.001)

    def _current_disk_signature(self):
        '''当前磁盘文件的轻量版本签名 (mtime_ns, size, inode)。

        不可用（不存在、非常规文件、无权限）时返回 None。inode 用来识别
        「同尺寸、同 mtime 精度的整文件替换」，原子替换写出的新文件即使
        mtime 落在同一秒内也能与旧内容区分开。
        '''
        if self.filename is None:
            return None
        try:
            st = os.stat(self.filename)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return (st.st_mtime_ns, st.st_size, getattr(st, 'st_ino', 0))

    def capture_disk_signature(self):
        '''登记磁盘版本基线：仅在缓冲区内容确实等于磁盘时调用。'''
        self._disk_signature = self._current_disk_signature()

    def has_external_disk_change(self):
        '''保存前的轻量磁盘版本检查：文件是否在读盘/保存之后被外部改动。

        热路径只有一次 os.stat（签名一致即返回 False）。签名不一致时才
        读一遍磁盘内容二次确认：外部工具只是 touch 或原样重写同一内容时
        不应弹冲突框，此时顺手把基线对齐到当前签名。
        文件已删除不算本函数的冲突——删除有独立的 Deleted-on-disk 流程。
        '''
        baseline = self._disk_signature
        if self.filename is None or baseline is None:
            return False
        current = self._current_disk_signature()
        if current is None:
            return False
        if current == baseline:
            return False

        text = self._get_text_for_save()
        if text is None:
            return True
        try:
            encoded = text.encode(self.file_encoding)
            if self.has_bom:
                encoded = self._prepend_bom(encoded, self.file_encoding)
        except (UnicodeEncodeError, LookupError):
            # 编码都过不去时无法判定内容是否相同，按冲突处理更安全。
            return True
        from setzer.helpers.persistence import file_matches_bytes
        if file_matches_bytes(self.filename, encoded):
            self._disk_signature = current
            return False
        return True

    def set_root_state(self, is_root, root_is_set):
        self.is_root = is_root
        self.root_is_set = root_is_set
        self.add_change_code('is_root_changed', is_root)

    def get_is_root(self):
        return self.is_root

    def is_latex_document(self):
        return self.language == 'latex'

    def is_bibtex_document(self):
        return self.language == 'bibtex'

    def is_typst_document(self):
        return self.language == 'typst'

    def is_buildable_document(self):
        '''是否拥有构建/预览工具链（LaTeX 或 Typst）。

        LaTeX 专属功能（SyncTeX、chktex、数学补全、文档向导）仍须用
        is_latex_document 判定，不要把本方法当作它的替代品。
        '''
        return self.language in ('latex', 'typst')

    def get_sync_kind(self):
        '''源码↔PDF 同步后端：'synctex'、'tinymist' 或 None。

        Typst 的 'tinymist' 只有在同步后端真正就绪后才由构建系统设置；
        未就绪时返回 None，UI 不应展示同步入口。
        '''
        if self.is_latex_document():
            return 'synctex'
        return getattr(self, '_typst_sync_kind', None)

    def get_document_type(self):
        return self.language

    def get_all_text(self):
        return self.source_buffer.get_text(self.source_buffer.get_start_iter(), self.source_buffer.get_end_iter(), True)

    def get_selected_text(self):
        bounds = self.source_buffer.get_selection_bounds()
        if len(bounds) == 2:
            return self.source_buffer.get_text(bounds[0], bounds[1], True)
        else:
            return None

    def get_line(self, line_number):
        found, start_iter = self.source_buffer.get_iter_at_line(line_number)
        end_iter = start_iter.copy()
        if not end_iter.ends_line():
            end_iter.forward_to_line_end()
        return self.source_buffer.get_slice(start_iter, end_iter, False)

    def get_line_after_offset(self, offset):
        start_iter = self.source_buffer.get_iter_at_offset(offset)
        return self.get_line(start_iter.get_line())[start_iter.get_line_offset():]

    def get_chars_at_cursor(self, number_of_chars):
        return self.get_chars_at_iter(self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert()), number_of_chars)

    # ref-like 命令的命令名集合：get_label_at_iter 在此集合中查找。
    _REF_COMMANDS = frozenset([
        'ref', 'eqref', 'autoref', 'Autoref', 'pageref', 'nameref', 'vref',
        'Vref', 'cref', 'Cref', 'cpageref', 'Cpageref',
        'cite', 'citep', 'citet', 'citeauthor', 'citeyear', 'citealt',
        'citealp', 'parencite', 'textcite', 'autocite', 'Citep', 'Citet',
    ])

    def get_label_at_iter(self, iter_at_click):
        r'''检查 iter 是否在 \ref{...} 等引用命令的参数内，返回引用的 label 名。

        从 iter 所在行向前搜索反斜杠开头的命令名，若命令名属于
        _REF_COMMANDS 且 iter 在其后 {…} 大括号参数范围内，则返回

        光标所在的那个键（cleveref 的 \cref{a,b} 按逗号拆分，只取光标
        覆盖的键；否则整串会被当成一个不存在的 label，跳转静默失败）。
        '''
        if not self.is_latex_document():
            return None
        offset = iter_at_click.get_offset()
        line = iter_at_click.get_line()
        line_text = self.get_line(line)
        line_start_offset = self.source_buffer.get_iter_at_line(line)[1].get_offset()
        col = offset - line_start_offset
        if col < 0 or col > len(line_text):
            return None
        # 从光标位置向前查找最近的反斜杠
        search_text = line_text[:col + 1]
        backslash_pos = search_text.rfind('\\')
        if backslash_pos < 0:
            return None
        rest = line_text[backslash_pos:]
        # 匹配 \command{...} 模式（允许 * 与闭合的可选参数）
        import re
        match = re.match(r'\\([a-zA-Z]+)\*?(?:\[[^\]\n]*\])?\{([^}]*)\}', rest)
        if match is not None:
            # 点击必须落在命令参数范围内；否则同一长行后面出现过的 \cite
            # 会把普通正文点击误判成引用跳转，抢走后续的 forward sync。
            if col - backslash_pos >= match.end():
                return None
        else:
            # 光标可能在 { 内但 } 尚未闭合
            match = re.match(r'\\([a-zA-Z]+)\*?(?:\[[^\]\n]*\])?\{([^}]*)$', rest)
            if match is None:
                return None
        command = match.group(1)
        if command not in self._REF_COMMANDS:
            return None
        label_text = match.group(2)
        keys = [key.strip() for key in label_text.split(',')]
        keys = [key for key in keys if key]
        if not keys:
            return None
        if len(keys) == 1:
            return keys[0]

        # 光标在参数内的相对位置：决定返回哪个键。
        relative = col - (backslash_pos + match.start(2))
        if relative < 0:
            # 光标停在命令名上（尚未进入参数）：按第一个引用处理。
            return keys[0]
        position = 0
        for index, raw_key in enumerate(label_text.split(',')):
            segment_end = position + len(raw_key)
            if position <= relative <= segment_end + 1:
                key = keys[min(index, len(keys) - 1)]
                return key
            position = segment_end + 1
        return keys[-1]

    def get_label_at_cursor(self):
        r'''返回光标位置处的引用 label 名（若在 \ref{...} 内），否则 None。'''
        return self.get_label_at_iter(self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert()))

    def get_chars_at_iter(self, start_iter, number_of_chars):
        end_iter = start_iter.copy()
        end_iter.forward_chars(number_of_chars)
        return self.source_buffer.get_text(start_iter, end_iter, False)

    def has_syntax_class(self, text_iter, syntax_class):
        '''查询语法引擎在 text_iter 处的 context class。'''
        return self.controller._has_syntax_class(text_iter, syntax_class)

    def is_in_literal_context(self, text_iter):
        '''text_iter 是否位于 % 行内注释或 verbatim / lstlisting 等字面环境。

        与 BracketCompletion._in_code_context、Autocomplete._in_literal_context
        同一判据：注释按文本判（\\% 转义不计），其余字面环境查 code-context。
        '''
        line = self.get_line(text_iter.get_line())
        if is_in_line_comment(line, text_iter.get_line_offset()):
            return True
        has_syntax_class = getattr(self, 'has_syntax_class', None)
        if callable(has_syntax_class):
            return has_syntax_class(text_iter, 'code-context')
        return False

    def place_cursor(self, line_number, offset=0):
        _, text_iter = self.source_buffer.get_iter_at_line_offset(line_number, offset)
        self.source_buffer.place_cursor(text_iter)

    def unfold_for_reveal(self, start_line, end_line=None):
        '''折叠感知定位的共享底层：展开与闭区间 [start_line, end_line] 的隐藏
        部分重叠的折叠区域，返回是否发生变化。

        reveal_line / reveal_cursor 内部使用；自带 scroll_to_iter 对齐语义的
        调用点（搜索作用域视图、Typst LSP、AI 侧栏、PDF 选区）直接调本方法，
        使「折叠区内的目标不可见」这一不变量只有一处定义。无折叠时只是一次
        带早退的 region 扫描，不触碰 tag 与 buffer。'''
        folding = getattr(self, 'code_folding', None)
        if folding is None or not folding.has_folded_regions():
            return False
        if end_line is None:
            end_line = start_line
        return folding.unfold_regions_overlapping(start_line, end_line)

    def reveal_line(self, line, offset=0, mode='onscreen', margin_lines=5, grab_focus=False):
        '''统一的"跳到第 line 行"漏斗：先展开、再落光标、再滚动。

        顺序不可颠倒：place_cursor 同步触发 notify::cursor-position 的自动滚动
        （on_cursor_position_change），折叠未解开时那一步用的是塌缩几何，会把
        目标判成"已在视口内"而完全不滚动。mode ∈ onscreen / center / top / context。
        命中高亮（highlight_section）留在调用方，只有构建日志与 synctex 需要。'''
        self.unfold_for_reveal(line)
        self.place_cursor(line, offset)
        if self.view.scrolled_window.get_allocated_height() <= 0:
            self._when_view_has_size(lambda: self.reveal_line(
                line, offset, mode=mode, margin_lines=margin_lines))
        elif mode == 'center':
            self.scroll_cursor_to_center()
        elif mode == 'top':
            self.scroll_cursor_to_top()
        elif mode == 'context':
            self.scroll_cursor_with_context()
        else:
            self.scroll_cursor_onscreen(margin_lines=margin_lines)
        if grab_focus:
            self.source_view.grab_focus()

    def _when_view_has_size(self, callback):
        '''Call callback once the view of a just opened file has a size.

        Before that GTK aligns a line in a view without height, and the line
        ends up outside the view. Only the last callback counts.
        '''
        self._cancel_waiting_for_size()
        adjustment = self.view.scrolled_window.get_vadjustment()

        def on_changed(adjustment):
            if adjustment.get_page_size() > 0:
                self._cancel_waiting_for_size()
                # After the restored scroll position, which is also set when idle.
                self._view_size_idle_id = GLib.idle_add(on_idle)

        def on_idle():
            self._view_size_idle_id = None
            callback()
            return False

        self._view_size_handler = (
            adjustment, adjustment.connect('changed', on_changed))

    def _cancel_waiting_for_size(self):
        if self._view_size_handler is not None:
            adjustment, handler_id = self._view_size_handler
            adjustment.disconnect(handler_id)
            self._view_size_handler = None
        if self._view_size_idle_id is not None:
            GLib.Source.remove(self._view_size_idle_id)
            self._view_size_idle_id = None

    def reveal_cursor(self, mode='center', end_offset=None):
        '''光标已由他人落点（synctex 块吸附 + 词级精修）时的漏斗：展开光标所在行
        并按 mode 滚动，不移动光标、不改选区。

        end_offset 给定时表示这次落点只能精修到一段高亮区间（例如整行/整段
        源码），滚动锚点取整个区间的垂直中心，而不是只居中区间起点。
        '''
        if self.view.scrolled_window.get_allocated_height() <= 0:
            self._when_view_has_size(
                lambda: self.reveal_cursor(mode=mode, end_offset=end_offset))
            return
        cursor_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        if end_offset is not None:
            end_iter = self.source_buffer.get_iter_at_offset(end_offset)
            if end_iter.get_offset() < cursor_iter.get_offset():
                start_iter, end_iter = end_iter, cursor_iter
            else:
                start_iter = cursor_iter
            self.unfold_for_reveal(start_iter.get_line(), end_iter.get_line())
            if mode == 'onscreen':
                self.scroll_cursor_onscreen()
            else:
                self.scroll_range_to_center(start_iter, end_iter)
            return
        self.unfold_for_reveal(cursor_iter.get_line())
        if mode == 'onscreen':
            self.scroll_cursor_onscreen()
        else:
            self.scroll_cursor_to_center()

    def apply_restored_cursor(self):
        '''应用会话恢复的光标位置及（可选）选区范围。
        由 _restore_document_states（idle，内容已加载）与 _load_file_content
        （懒加载内容就绪后补做）共同调用，避免两处重复维护导致行为漂移。
        仅恢复 insert 与 selection_bound 两个 mark：若无选区则折叠光标，
        否则按保存的两端分别落点，保留原有选择方向与范围。'''
        cursor_offset = getattr(self, '_restore_cursor_offset', None)
        if cursor_offset is None:
            return
        try:
            buf = self.source_buffer
            end_offset = buf.get_end_iter().get_offset()
            if 0 <= cursor_offset <= end_offset:
                insert_iter = buf.get_iter_at_offset(cursor_offset)
                sel_bound = getattr(self, '_restore_selection_bound_offset', None)
                bound_iter = None
                if (sel_bound is not None and 0 <= sel_bound <= end_offset
                        and sel_bound != cursor_offset):
                    bound_iter = buf.get_iter_at_offset(sel_bound)
                # 恢复位置落在折叠区内时必须先展开：隐藏行的几何塌缩到一点，
                # 光滚动只会停在折叠头，用户看到的是"文档停在了别的地方"，
                # 上次编辑位置反倒不见了。
                lines = [insert_iter.get_line()]
                if bound_iter is not None:
                    lines.append(bound_iter.get_line())
                self.unfold_for_reveal(min(lines), max(lines))
                if bound_iter is not None:
                    buf.move_mark(buf.get_insert(), insert_iter)
                    buf.move_mark(buf.get_selection_bound(), bound_iter)
                else:
                    buf.place_cursor(insert_iter)
        except Exception:
            pass
        self._restore_cursor_offset = None
        self._restore_selection_bound_offset = None

    def delete_selection(self):
        self.source_buffer.delete_selection(True, True)

    def select_all(self, widget=None):
        self.source_buffer.select_range(self.source_buffer.get_start_iter(), self.source_buffer.get_end_iter())

    def add_packages(self, packages):
        # 用 join 替代循环 +=：每次 += 创建新字符串并复制全部已有内容，
        # N 个包的复杂度为 O(N²)。join 一次性分配。
        text = '\n'.join('\\usepackage{' + name + '}' for name in packages)
        self.insert_text_after_packages_if_possible(text)

    def insert_text_after_packages_if_possible(self, text):
        package_data = self.parser.symbols['packages_detailed']
        if package_data:
            # 找所有 \usepackage match 中最大的 end offset，确定插入位置。
            # 原双层循环 O(P×M) 手写比较；改用 max + 生成器，仍是 O(P×M) 但
            # 比较逻辑下沉到 C 层，Python 字节码循环更少。default=0 处理
            # package_data 非空但所有 match list 为空的边界（max() 空序列会抛
            # ValueError）。
            max_end = max(
                (offset + match_obj.end() - match_obj.start()
                 for match_list in package_data.values()
                 for offset, match_obj in match_list),
                default=0,
            )
            insert_iter = self.source_buffer.get_iter_at_offset(max_end)
            if not insert_iter.ends_line():
                insert_iter.forward_to_line_end()
            self.source_buffer.place_cursor(insert_iter)
            text = '\n' + text
        else:
            end_iter = self.source_buffer.get_end_iter()
            result = end_iter.backward_search('\\documentclass', Gtk.TextSearchFlags.VISIBLE_ONLY, None)
            if result != None:
                result[0].forward_to_line_end()
                self.source_buffer.place_cursor(result[0])
                text = '\n' + text

        # 插入点已由 place_cursor 定好，交给模板插入：\usetheme{•} 这类带占位符
        # 的条目由此获得 Tab 序列，纯 \usepackage 文本的渲染结果不变。
        self.insert_template_text(text)

    def remove_packages(self, packages):
        packages_data = self.parser.symbols['packages_detailed']
        for package in packages:
            if package in packages_data:
                with self.user_action_group():
                    # 原实现对每个 match 调 get_text 取出文本与 match_obj.group(0)
                    # 比较验证 buffer 未变。但 remove_packages 在成组内执行，期间
                    # buffer 不会被外部并发修改；parser 数据在 buffer 变化时同步刷新。
                    # 若 parser 数据过期，正确做法是重新解析而非逐 match 验证。移除
                    # N 次 get_text（GtkTextIter→C→Python 字符串分配）调用，直接按
                    # offset 删除。
                    for package_match in reversed(packages_data[package]):
                        offset, match_obj = package_match
                        start_iter = self.source_buffer.get_iter_at_offset(offset)
                        end_iter = self.source_buffer.get_iter_at_offset(offset + match_obj.end() - match_obj.start())
                        if start_iter.get_line_offset() == 0:
                            start_iter.backward_char()
                        self.source_buffer.delete(start_iter, end_iter)

    def insert_before_document_end(self, text):
        end_iter = self.source_buffer.get_end_iter()
        result = end_iter.backward_search('\\end{document}', Gtk.TextSearchFlags.VISIBLE_ONLY, None)
        if result != None:
            with self.user_action_group():
                self.source_buffer.place_cursor(result[0])
                self.source_buffer.insert_at_cursor('''
''' + text + '''

''')
        else:
            self.source_buffer.insert_at_cursor(text)

    def insert_symbol_at_cursor(self, text):
        '''在光标处插入一段文本，占位符与 insert_symbol 动作走同一条 Tab 序列。'''
        self.insert_template_text(text)

    def insert_snippet_text(self, text, start_offset=None):
        '''Insert a snippet body as one undo action, replacing from start_offset.

        ``$SELECTED_TEXT`` is replaced with the current selection as raw text:
        the selection bypasses placeholder parsing and formatting, so its own
        ``$1`` / ``•`` / tabs / line breaks reach the buffer verbatim. With no
        selection the token collapses to nothing, so a snippet written for
        wrapping never writes the token itself into the document.

        Multi-line snippet bodies without their own leading indentation get
        relative indentation from LaTeX environment nesting (see
        ``_indent_snippet_environments``); bodies that already carry relative
        indentation keep it as written.
        '''
        bounds = self.source_buffer.get_selection_bounds()
        selected_text = ''
        if len(bounds) > 1:
            selected_text = self.source_buffer.get_text(
                bounds[0], bounds[1], False)
        prepare_source = self._make_snippet_source_transformer(start_offset)
        text = self._indent_snippet_environments(text, start_offset)
        self._insert_parsed_body(
            text,
            lambda body: parse_snippet_body_with_selected_text(
                body, selected_text, prepare_source),
            start_offset)

    def _snippet_environment_indent_unit(self):
        if not self.settings.get_value('preferences', 'spaces_instead_of_tabs'):
            return '\t'
        tab_width = self.settings.get_value('preferences', 'tab_width')
        return ' ' * tab_width

    def _indent_snippet_environments(self, body, start_offset=None):
        '''Add LaTeX environment-depth indent to flat multi-line snippet bodies.

        Only bodies whose non-blank lines all lack leading spaces/tabs qualify;
        a body that already writes relative indentation keeps only the base
        alignment from ``indent_text_with_whitespace_at_iter`` (and built-in
        ``insert_template_text`` bodies never pass through here). Each eligible
        line gets ``unit * line_depth`` prepended, where ``line_depth`` is the
        open-environment depth before the line (one less on lines starting
        with ``\\end{``, clamped at 0). Net ``\\begin``/``\\end`` delta on the
        same line cancels out, so single-line environments do not drift later
        lines. Comments, literal environments and literal-context insertion
        points follow ``is_in_literal_context`` / ``_line_is_literal``: those
        lines get no relative indent and do not change depth. Blank lines get no
        relative whitespace. Prefixes are added to the snippet source before
        ``$SELECTED_TEXT`` substitution, so the selection stays raw and the
        placeholder parser computes marks from the final rendered string.
        '''
        if '\n' not in body or not self.is_latex_document():
            return body
        lines = body.split('\n')
        if any(line.startswith((' ', '\t')) and line.strip()
               for line in lines):
            return body

        bounds = self.source_buffer.get_selection_bounds()
        if len(bounds) > 1:
            offset = bounds[0].get_offset()
        elif start_offset is not None:
            offset = start_offset
        else:
            offset = self.source_buffer.get_iter_at_mark(
                self.source_buffer.get_insert()).get_offset()
        if self.is_in_literal_context(
                self.source_buffer.get_iter_at_offset(offset)):
            return body

        # 在临时 buffer 上用项目的 latex 语法类判 verbatim/code-context，
        # 与 DocumentView 自动缩进的字面环境保护同源；不写 snippet 真实 buffer，
        # 不触发 insert-text / undo 信号。
        scratch = GtkSource.Buffer()
        language = self.source_buffer.get_language()
        if language is not None:
            scratch.set_language(language)
            scratch.set_highlight_syntax(True)
        scratch.set_text(body)
        shim = SimpleNamespace(
            source_buffer=scratch,
            get_line=lambda line_no: (
                lines[line_no] if 0 <= line_no < len(lines) else ''))
        shim_controller = SimpleNamespace(document=shim)
        shim.has_syntax_class = lambda text_iter, syntax_class: (
            document_controller.DocumentController._has_syntax_class(
                shim_controller, text_iter, syntax_class))
        shim.is_in_literal_context = lambda text_iter: (
            Document.is_in_literal_context(shim, text_iter))

        unit = self._snippet_environment_indent_unit()
        depth = 0
        indented_lines = []
        for line_number, line in enumerate(lines):
            if not line.strip() or document_view._line_is_literal(
                    shim, scratch, line_number):
                indented_lines.append(line)
                continue
            net = 0
            for match in _SNIPPET_ENV_REGEX.finditer(line):
                pos = match.start()
                if is_in_line_comment(line, pos):
                    continue
                backslashes = 0
                scan = pos - 1
                while scan >= 0 and line[scan] == '\\':
                    backslashes += 1
                    scan -= 1
                if backslashes % 2 == 1:
                    continue
                token_iter = scratch.get_iter_at_line_offset(
                    line_number, pos)[1]
                if shim.is_in_literal_context(token_iter):
                    continue
                net += 1 if match.group(1) == 'begin' else -1
            if line.lstrip().startswith('\\end{'):
                line_depth = max(0, depth - 1)
            else:
                line_depth = depth
            indented_lines.append(unit * line_depth + line)
            depth = max(0, depth + net)
        return '\n'.join(indented_lines)

    def _make_snippet_source_transformer(self, start_offset):
        '''Return a hook formatting only the snippet's own text segments.

        The insertion point is resolved the same way ``_insert_parsed_body``
        resolves it, so indentation aligns to the line the snippet lands on.
        '''

        def prepare(source):
            source = self.replace_tabs_with_spaces_if_set(source)
            bounds = self.source_buffer.get_selection_bounds()
            if len(bounds) > 1:
                offset = bounds[0].get_offset()
            elif start_offset is not None:
                offset = start_offset
            else:
                offset = self.source_buffer.get_iter_at_mark(
                    self.source_buffer.get_insert()).get_offset()
            return self.indent_text_with_whitespace_at_iter(
                source, self.source_buffer.get_iter_at_offset(offset))

        return prepare

    def insert_template_text(self, text, start_offset=None, activate_session=True):
        '''Insert a built-in template: ``•`` is a tabstop, ``$`` stays text.

        Built-in insert actions hand over literal LaTeX source that may contain
        math dollars, so the body is parsed with ``parse_template_body``. The
        resulting session gives the insert a real Tab sequence — every ``•``
        in order, then the implicit final cursor past the inserted text — which
        the old "select the first ``•`` glyph" path never had: Tab stopped at
        the last ``•`` and the cursor stayed inside the closing brace.

        ``activate_session=False`` keeps the cursor wherever the caller places
        it; the session then waits for the first Tab instead of jumping to the
        first tabstop (``\\begin{`` autoclose types the name before that).
        '''
        prepare_source = self._make_snippet_source_transformer(start_offset)
        self._insert_parsed_body(
            text,
            lambda body: parse_template_body(body, prepare_source),
            start_offset, activate_session)

    def _insert_parsed_body(self, text, parse_body, start_offset=None,
                            activate_session=True):
        '''Shared insert path for snippets and built-in templates.

        Replacing an existing range takes its bounds from the selection when
        there is one, so a selection that was made backwards (cursor on the
        anchor side) is still replaced whole; ``start_offset`` is the fallback
        for trigger expansion, where only the typed word has to go.

        Tab-to-space conversion and indentation are done by the parser's
        ``transform_source`` hook, not here: they must apply to the snippet's
        own text only, never to a ``$SELECTED_TEXT`` selection.
        '''
        self.finish_snippet_session()
        insert_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        bounds = self.source_buffer.get_selection_bounds()
        if len(bounds) > 1:
            replace_from = bounds[0].get_offset()
            replace_to = bounds[1].get_offset()
        elif start_offset is not None:
            replace_from = start_offset
            replace_to = insert_iter.get_offset()
        else:
            replace_from = None
            replace_to = None

        if replace_from is None:
            insert_start = insert_iter.get_offset()
        else:
            insert_start = replace_from
        parsed = parse_body(text)

        # 正文自己做过缩进对齐；DocumentView 的 \begin 自动缩进会对插入块内
        # 每一行链式校正，紧跟 \begin 的正文行会被再叠一级，与片段自带的对齐
        # 打架，所以与 autocomplete / bracket_completion 插入模板时一样抑制它。
        self._suppress_auto_indent = True
        try:
            with self.user_action_group():
                if replace_from is not None:
                    self.source_buffer.delete(
                        self.source_buffer.get_iter_at_offset(replace_from),
                        self.source_buffer.get_iter_at_offset(replace_to))
                    self.source_buffer.place_cursor(
                        self.source_buffer.get_iter_at_offset(replace_from))
                self.source_buffer.insert_at_cursor(parsed.text)
        finally:
            self._suppress_auto_indent = False

        if parsed.occurrences:
            self.snippet_session = snippet_session.SnippetSession(
                self, parsed, insert_start, activate=activate_session)
        self.scroll_cursor_onscreen()

    def finish_snippet_session(self):
        session = self.snippet_session
        if session is not None:
            session.finish()
            self.snippet_session = None

    @property
    def snippet_session(self):
        '''The live tabstop session for the last inserted snippet, or None.

        Zero-width stops mean the buffer text no longer tells whether an
        inserted snippet is still waiting for input, so this attribute *is*
        that state.  Observers (status bar, ``\\begin{`` tail ownership) read
        it; nothing should infer it from the text.
        '''
        return self._snippet_session

    @snippet_session.setter
    def snippet_session(self, session):
        # 写点只有四处：构造时清空、插入时建立、显式结束、会话自己结束
        # （SnippetSession.finish）。全走这个 setter，所以中转通知一定与
        # 真实生命周期一致——不要去监听 buffer 的 changed/cursor-position
        # 猜会话是否还活着，那条路对 Esc 结束会话（不动光标也不改文本）
        # 完全失明。
        previous = getattr(self, '_snippet_session', None)
        self._snippet_session = session
        if previous is not session:
            self.add_change_code('snippet_session_changed', session)

    def replace_tabs_with_spaces_if_set(self, text):
        if self.settings.get_value('preferences', 'spaces_instead_of_tabs'):
            number_of_spaces = self.settings.get_value('preferences', 'tab_width')
            text = text.replace('\t', ' ' * number_of_spaces)
        return text

    def indent_text_with_whitespace_at_iter(self, text, start_iter):
        found, line_iter = self.source_buffer.get_iter_at_line(start_iter.get_line())
        ws_line = self.source_buffer.get_text(line_iter, start_iter, False)
        lines = text.split('\n')
        ws_number = len(ws_line) - len(ws_line.lstrip())
        whitespace = ws_line[:ws_number]
        # 用 join 替代循环 +=：每次 += 都创建新字符串并复制全部已有内容，
        # N 行片段的复杂度为 O(N²)。join 一次性分配。多行片段插入
        # （\begin{..}\n\t•\n\\end{..}）时差异最明显。
        if whitespace:
            lines = [lines[0]] + [whitespace + line for line in lines[1:]]
        return '\n'.join(lines)

    def on_modified_change(self, buffer):
        # 没有可信基线时发生编辑 = 从此无法证明缓冲区等于磁盘，记下闩锁；
        # _reconcile_save_point 会在 GTK 自行把标志清掉之后把它补回来。
        if buffer.get_modified() and self._save_point_text is None:
            self._dirty_unverified = True
        self.add_change_code('modified_changed')

    def on_change(self, buffer):
        self.add_change_code('changed')
        # 不在此调用 scroll_cursor_onscreen：文本插入/删除必然伴随光标移动，
        # notify::cursor-position 会触发 on_cursor_position_change 完成滚动。
        # 原实现两处各调一次，快速打字时双倍 set_kinetic_scrolling + scroll_to_mark。

    def on_cursor_position_change(self, buffer, location):
        self.add_change_code('cursor_position_changed')
        # 行号拖动期间禁止回拉视图：select_range 把光标留在选区起点（锚点
        # 行），该行随自动滚动移出视口后，回拉会把每一 tick 的滚动抵消掉。
        if not self._cursor_scroll_suppressed:
            self.scroll_cursor_onscreen(margin_lines=0)
        return True

    # ------------------------------------------------------------------
    # Undo 分组：合并连续打字为一个 undo 组，停顿 500ms 后开新组。
    # ------------------------------------------------------------------
    def _on_buffer_insert_text(self, buffer, location, text, length):
        self._ensure_undo_group()
        # insert-text 在插入发生前发出：location 就是新文本首行的位置。
        if self._records_user_edits():
            start = location.get_line()
            self._mark_dirty_lines(start, start + text.count('\n'))

    def _on_buffer_delete_range(self, buffer, start, end):
        self._ensure_undo_group()
        # delete-range 同样在删除前发出，start..end 就是要消失的区间。
        if self._records_user_edits():
            self._mark_dirty_lines(start.get_line(), end.get_line())

    def _records_user_edits(self):
        '''本次 buffer 变化是否是用户真的在编辑。

        与 _ensure_undo_group 用同一组守卫，理由也一致：程序化读盘（会话恢复、
        外部文件重载）和撤销/重做都不是"我刚改的地方"，若照样记进脏行，恢复
        一个文档或按一次 Ctrl+Z 就会在 PDF 上闪出一块无关的荧光。
        '''
        if (self._is_shutdown or self._loading_from_disk
                or getattr(self, '_in_undo', False)
                or getattr(self, '_collab_applying_remote', False)):
            return False
        return True

    def _mark_dirty_lines(self, start_line, end_line):
        '''记下 [start_line, end_line]（0-based 闭区间）被改过。

        相邻或重叠的区间会合并——连续打一个字只该闪一次、闪一整段，而不是攒下
        几十条单行区间。数量上限是防呆：长时间不构建（关闭自动构建、未保存的
        草稿）时列表不该无界增长，溢出时丢最旧的，留下用户最近的改动。

        同时把这次键入转发给 Diff 的归属账本（`diff_typed_lines`）：账本要
        判"这一行是谁写的"，不能只靠会被 `take_dirty_line_ranges` 消费掉的
        这个队列——被消费完的区间是"上一轮以来"，而归属要的是"基线以来"。
        账本自己维护合并与去重，这里只管广播；两个观察者的读法互不干扰。
        '''
        ranges = self._dirty_line_ranges
        start_line, end_line = min(start_line, end_line), max(start_line, end_line)
        ranges.append((start_line, end_line))
        ranges.sort()
        merged = []
        for start, end in ranges:
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        del merged[:-self.MAX_DIRTY_LINE_RANGES]
        self._dirty_line_ranges = merged
        self.add_change_code('diff_typed_lines', (start_line, end_line))

    def take_dirty_line_ranges(self):
        '''取走并清空自上次构建以来的改动行区间。'''
        ranges = self._dirty_line_ranges
        self._dirty_line_ranges = []
        return ranges

    def _ensure_undo_group(self):
        if self._is_shutdown:
            return
        # 跳过程序化读盘（set_text）：在此期间调用 begin_user_action 会
        # 在 buffer 内部插入操作的信号处理中嵌套，导致 500ms 后
        # end_user_action 在不一致状态下段错误。
        if getattr(self, '_loading_from_disk', False):
            return
        # 撤销/重做期间 undo manager 会修改 buffer（delete-range / insert-text），
        # 此信号会回到这里。若此时 begin_user_action 开新组，会在 undo manager
        # 正在重组栈的过程中嵌套一个用户动作，破坏其内部状态；随后 500ms 定时器
        # 的 end_user_action 在该不一致状态下段错误。故 undo/redo 期间跳过。
        # _in_undo 在 _on_buffer_undo / _on_buffer_redo（undo 信号，RUN_LAST，
        # 先于默认 handler 即真正的撤销/重做执行）中置位，idle 清除。
        if getattr(self, '_in_undo', False):
            return
        # 命令正通过 user_action_group 自包 begin/end 时跳过：它的 insert/delete
        # 同样触发本信号，若在此开应用组会叠一层并把 500ms 定时器留到命令结束后，
        # 使紧随其后的打字被并进同一条 undo。命令的成组由 user_action_group 负责。
        if self._action_group_nesting:
            return
        if self._undo_group_depth == 0:
            self.source_buffer.begin_user_action()
            self._undo_group_depth = 1
        if self._undo_timeout_id is not None:
            GLib.Source.remove(self._undo_timeout_id)
        self._undo_timeout_id = GLib.timeout_add(500, self._on_undo_timeout)

    @contextlib.contextmanager
    def user_action_group(self):
        '''把一段程序化编辑包成单个 undo 步骤，且不吞并后续打字。

        行操作 / 全部替换 / 多光标 / 括号补全等命令自带 begin/end_user_action，但它
        们的 insert/delete 会经 insert-text/delete-range 信号回到 _ensure_undo_group
        再叠一层应用组并挂 500ms 定时器，命令结束后打字被并进同一条 undo。走本助手：
        入口先关掉尚未落定的打字组（修反向合并：先打字再执行命令），随后抑制信号版
        开组，只保留这一层 begin/end；finally 保证异常时也能闭合。结束时补一次
        _reconcile_save_point——程序化写入不再经定时器做保存点对账。
        '''
        self._close_undo_group()
        self._action_group_nesting += 1
        self.source_buffer.begin_user_action()
        try:
            yield
        finally:
            self.source_buffer.end_user_action()
            self._action_group_nesting -= 1
            self._reconcile_save_point()

    def _on_undo_timeout(self):
        # 定时器回调：source 由返回 False 自动移除，先清 id 再调 _close_undo_group，
        # 使后者不会重复 remove 一个正在派发的 source。
        self._undo_timeout_id = None
        self._close_undo_group()
        # 这条 500ms 计时器就是现成的「用户停顿」信号，顺带做一次保存点比对：
        # 覆盖手工删回原文、replace-all / 括号补全 / 片段插入等程序化写入
        # （它们同样经 insert-text 挂上本计时器），且远离编辑信号发射栈。
        self._reconcile_save_point()
        return False

    def _close_undo_group(self):
        if self._is_shutdown:
            return False
        if self._undo_group_depth > 0:
            self.source_buffer.end_user_action()
            self._undo_group_depth = 0
        # 必须移除 GLib source 再置 None：仅置 None 会留下孤儿 source，它稍后触发
        # 时会误关新开的 undo 组（_undo_group_depth 仍为 1），或在文档关闭后访问
        # 已释放的 buffer。定时器回调路径已在 _on_undo_timeout 清 id，此处为 None 跳过。
        if self._undo_timeout_id is not None:
            GLib.Source.remove(self._undo_timeout_id)
            self._undo_timeout_id = None
        return False

    def _on_buffer_undo(self, buffer):
        # undo 信号是 RUN_LAST：本回调先于默认 handler（真正的撤销）执行。
        # 置 _in_undo 使随后撤销操作修改 buffer 时触发的 _ensure_undo_group 跳过，
        # 避免在 undo manager 重组栈期间嵌套 begin_user_action。idle 清除。
        self._in_undo = True
        self._close_undo_group()
        GLib.idle_add(self._end_undo_redo)

    def _on_buffer_redo(self, buffer):
        self._in_undo = True
        self._close_undo_group()
        GLib.idle_add(self._end_undo_redo)

    def _end_undo_redo(self):
        self._in_undo = False
        # undo / redo 信号是 RUN_LAST：本 idle 跑到时默认处理器已完成实际的
        # 撤销 / 重做，此时读到的才是回退后的内容，能即时把 `*` 收掉
        # （最多闪现一帧），不必等 500ms 的分组计时器。
        self._reconcile_save_point()
        return False

    # ------------------------------------------------------------------
    # 保存点：内容回到上次保存 / 读盘那一刻时清掉 modified
    # ------------------------------------------------------------------
    def capture_save_point(self):
        '''把当前缓冲区内容登记为保存点基线。

        只在内容确实等于磁盘时调用（成功写盘、读盘 / 重载）。基线取缓冲区
        文本而非文件字节：缓冲区里 \\r 原样保留，与 get_all_text() 同源才比得上。
        '''
        self._save_point_text = self.get_all_text()
        # 内容已证明等于磁盘：闩锁随之失效。
        self._dirty_unverified = False

    def invalidate_save_point(self):
        '''作废保存点：此后除非真正保存 / 读盘，不会因内容相符自动清脏。

        给「缓冲区内容与磁盘不一致却被程序性标脏 / 清脏」的路径用：磁盘文件
        被删、外部改动后选「保留当前版本」、崩溃恢复副本写入、git discard
        掉一个已不在磁盘上的文件。漏掉这一步，用户在这些状态下撤销回原文
        会抹掉 `*`，而磁盘上其实是另一份内容。
        '''
        self._save_point_text = None
        # 此刻已经脏着的话（不少调用点先 invalidate 再 set_modified(True)，
        # 而 True→True 不会发 modified-changed 信号），就地补上闩锁；否则后续
        # 撤销会让 GTK 把它判成"没有未保存内容"，关标签时不再提示。
        if self.source_buffer.get_modified():
            self._dirty_unverified = True

    def _reconcile_save_point(self):
        '''内容等于保存点时清 modified；无法证明干净时把标志补回来。

        标题栏 `*`、关窗确认、AutoSave 恢复副本、保存前构建全部只看
        source_buffer.get_modified()，经 Observable 的 'modified_changed'
        变更码扩散（on_modified_change 桥接 GTK 的 modified-changed），因此
        这里只需改标志，不需要动任何消费方。
        '''
        if self._is_shutdown or getattr(self, '_loading_from_disk', False):
            return
        buffer = self.source_buffer
        if self._save_point_text is None:
            # 没有可信基线（未命名文档、外部删文件、恢复副本写入后）：既无从
            # 判定"等于磁盘"，还得把 GTK 撤销时自行清掉的 modified 补回来——
            # 它只按撤销栈位置判定，并不知道磁盘上其实是另一份内容。
            if self._dirty_unverified and not buffer.get_modified():
                buffer.set_modified(True)
            return
        if not buffer.get_modified():
            return
        # O(1) 预筛：字数不同必然不等于基线，打字热路径绝不落到取全文那步。
        if buffer.get_char_count() != len(self._save_point_text):
            return
        if self.get_all_text() != self._save_point_text:
            return
        buffer.set_modified(False)

    def _on_buffer_paste_done(self, buffer, clipboard):
        self._close_undo_group()

    def highlight_section(self, start_iter, end_iter):
        # 立即清除已有高亮：快速连续点击 PDF 不同位置时，旧高亮不应等自己的
        # 倒计时结束才消失，而应在新高亮出现的瞬间熄灭。
        self._clear_highlight_tags()
        if self._highlight_timeout_id is not None:
            try:
                GLib.Source.remove(self._highlight_timeout_id)
            except (ValueError, RuntimeError):
                pass
            self._highlight_timeout_id = None

        self.highlight_tag_count += 1
        # 复制并降 alpha:accent 全不透明(1.0)在编辑器里太浓,与
        # begin_end_match 保持同一浓度(0.20),「比行高亮浓厚一点点」。
        # get_ui_color 返回的是缓存引用,不能直接改 alpha。
        accent = ColorManager.get_ui_color('highlight_tag_textview')
        color = Gdk.RGBA(red=accent.red, green=accent.green, blue=accent.blue,
                         alpha=_HIGHLIGHT_SECTION_MAX_ALPHA)
        self.source_buffer.create_tag('highlight-' + str(self.highlight_tag_count), background_rgba=color, background_full_height=True)
        tag = self.source_buffer.get_tag_table().lookup('highlight-' + str(self.highlight_tag_count))
        self.source_buffer.apply_tag(tag, start_iter, end_iter)
        # 延迟首次淡出 tick：tag 创建后 1.5s 内无需任何处理（淡出在 1.5s 后才开始）。
        # 原实现立即启动 15ms timeout，1.5s 等待期内每 15ms 空转遍历所有 tag 检查
        # time_factor > 1.5（约 100 次无谓 tick + 每次调 time.time()）。改为 1.5s 后
        # 才启动 33ms（~30fps）淡出循环：消除等待期空转，且 33ms 对 0.25s 淡出
        # 足够平滑（约 7-8 帧），相比 15ms（~67Hz，高于 60fps 刷新率）减半 tick。
        # _highlight_timeout_id 先持有 1500ms 一次性 id，_start_highlight_fade 触发后
        # 切换为 33ms 循环 id；shutdown 据此 id 取消（两种 id 都能 remove）。
        if self._highlight_timeout_id is None:
            self._highlight_timeout_id = GObject.timeout_add(1500, self._start_highlight_fade)
        self.highlight_tags[self.highlight_tag_count] = {'tag': tag, 'time': time.time()}

    def _start_highlight_fade(self):
        # 1.5s 等待结束：切换为 33ms 淡出循环。返回 False 让本一次性 source 移除。
        # 若此期间所有 tag 已被外部移除（极端情况），直接清空 id 不启动循环。
        if not self.highlight_tags:
            self._highlight_timeout_id = None
            return False
        if animation_prefs.is_reduced():
            # 「减弱动画」：不跑 0.25s 逐帧淡出（约 7-8 次 tag 改色 + 重绘），
            # 高亮保持满 1.5s 后一次性摘除。
            self._highlight_timeout_id = None
            self._clear_highlight_tags()
            return False
        self._highlight_timeout_id = GObject.timeout_add(33, self.remove_or_color_highlight_tags)
        return False

    def _clear_highlight_tags(self):
        '''立即摘除全部 SyncTeX 高亮 tag（无淡出）。'''
        if not self.highlight_tags:
            return
        start = self.source_buffer.get_start_iter()
        end = self.source_buffer.get_end_iter()
        tag_table = self.source_buffer.get_tag_table()
        for item in self.highlight_tags.values():
            self.source_buffer.remove_tag(item['tag'], start, end)
            tag_table.remove(item['tag'])
        self.highlight_tags.clear()

    def remove_or_color_highlight_tags(self):
        # start/end iter 对所有 tag 相同，提到循环外避免每个过期 tag 各调一次
        # get_start_iter / get_end_iter（C 调用 + 对象创建）。fade 色也仅取决于
        # 主题，循环内只需算 opacity_factor。
        start = end = None
        fade_color = None
        for tag_count in list(self.highlight_tags):
            item = self.highlight_tags[tag_count]
            time_factor = time.time() - item['time']
            if time_factor > 1.5:
                if time_factor <= 1.75:
                    if fade_color is None:
                        fade_color = ColorManager.get_ui_color('highlight_tag_textview')
                    color = Gdk.RGBA()
                    color.red, color.green, color.blue = fade_color.red, fade_color.green, fade_color.blue
                    # 淡出从「tag 创建时的浓度」起算，不能按 accent 的原始 alpha
                    # 重新铺满：tag 建时用的是 _HIGHLIGHT_SECTION_MAX_ALPHA(0.20)，
                    # 这里若仍乘 accent.alpha(1.0)，淡出第一帧 alpha 会从 0.20
                    # 突跳到 1.0——肉眼看到「淡橙 → 闪一下纯橙 → 消失」。
                    # 系数与 PDF 侧 start_fade_loop 用同一条 ease 曲线，两边手感一致；
                    # 不再取整成 20 档，避免淡出过程中出现台阶。
                    fade = self.ease(1 - (time_factor - 1.5) * 4)
                    color.alpha = _HIGHLIGHT_SECTION_MAX_ALPHA * fade
                    item['tag'].set_property('background-rgba', color)
                else:
                    if start is None:
                        start = self.source_buffer.get_start_iter()
                        end = self.source_buffer.get_end_iter()
                    self.source_buffer.remove_tag(item['tag'], start, end)
                    self.source_buffer.get_tag_table().remove(item['tag'])
                    del(self.highlight_tags[tag_count])
        # 无剩余 tag 时返回 False 让 GLib 自动移除 source，并清空缓存的 id，
        # 以便 highlight_section 判断「无运行中 timeout」、shutdown 判断「无需取消」。
        if not self.highlight_tags:
            self._highlight_timeout_id = None
            return False
        return True

    def ease(self, factor): return (factor - 1)**3 + 1

    def scroll_cursor_to_top(self):
        '''Align the cursor line with the top of the editor viewport.

        This is deliberately separate from :meth:`scroll_cursor_onscreen`.
        The latter preserves the least-disruptive "make visible" behaviour
        used by search, diagnostics and ordinary editing; document-structure
        navigation has a different reading-oriented intent and benefits from
        leaving the selected heading's following content in view.
        '''

        cursor_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        sticky_scroll = getattr(self, 'sticky_scroll', None)
        reserved_height = 0
        if sticky_scroll is not None:
            reserved_height = sticky_scroll.get_navigation_reserved_height(cursor_iter.get_line())
        viewport_height = self.view.scrolled_window.get_allocated_height()
        if viewport_height > 0:
            # 贴顶余量：不把目标行死贴在视窗第一像素，留一行呼吸空间。
            reserved_height += self._top_align_margin_px()
            vertical_alignment = reserved_height / viewport_height
        else:
            vertical_alignment = 0.0

        self.view.scrolled_window.set_kinetic_scrolling(False)
        self.source_view.scroll_to_mark(
            self.source_buffer.get_insert(), 0.0, True, 0.0, vertical_alignment)
        self.view.scrolled_window.set_kinetic_scrolling(True)

    def scroll_cursor_to_center(self):
        '''Align the cursor line with the vertical center of the editor view.

        Diagnostic navigation and explicit line-number jumps need balanced
        context on both sides of the target, unlike reading-oriented headings
        or in-paragraph labels.  Gtk naturally clamps alignment near either
        end of the document where a full half-viewport is unavailable.
        '''

        self.view.scrolled_window.set_kinetic_scrolling(False)
        # xalign 必须是 0.5（居中）而不是 0.0：0.0 会把光标所在列顶到视口
        # 左缘，光标在行中间时其左侧文字被横向滚出屏幕（Ctrl+点击 PDF
        # 反向同步后行首被裁）。GTK 在行首附近会把 xalign 自动 clamp 到 0，
        # 居中不会让行首消失。
        self.source_view.scroll_to_mark(
            self.source_buffer.get_insert(), 0.0, True, 0.5, 0.5)
        self.view.scrolled_window.set_kinetic_scrolling(True)

    def scroll_range_to_center(self, start_iter, end_iter):
        '''Align a highlighted source range's vertical center with the viewport.

        Used when PDF→source mapping cannot resolve a character or word and
        falls back to highlighting a whole source line/paragraph.  Centering
        only the cursor (the range start) would leave the rest of a wrapped
        paragraph below the fold.
        '''
        source_view = self.source_view
        start_loc = source_view.get_iter_location(start_iter)
        probe = end_iter.copy()
        if probe.get_offset() > start_iter.get_offset():
            probe.backward_char()
            end_loc = source_view.get_iter_location(probe)
        else:
            end_loc = start_loc
        top = min(start_loc.y, end_loc.y)
        bottom = max(start_loc.y + max(start_loc.height, 1),
                     end_loc.y + max(end_loc.height, 1))
        visible = source_view.get_visible_rect()
        adjustment = self.view.scrolled_window.get_vadjustment()
        lower = adjustment.get_lower()
        upper = max(lower, adjustment.get_upper() - adjustment.get_page_size())
        # 区间达到或超过一屏时不居中：开头贴视窗顶，并留一点余量（
        # 见 _top_align_margin_px 的说明）。
        if (bottom - top) >= max(visible.height, 1):
            value = top - self._top_align_margin_px()
        else:
            value = (top + bottom) / 2.0 - visible.height / 2.0
        if upper > lower:
            value = min(max(value, lower), upper)
        else:
            value = max(value, lower)
        self.view.scrolled_window.set_kinetic_scrolling(False)
        try:
            adjustment.set_value(value)
        finally:
            self.view.scrolled_window.set_kinetic_scrolling(True)

    def range_height_exceeds_viewport(self, start_iter, end_iter):
        '''区间像素高度是否不小于视口高度。

        区间超过一屏时不存在真正的「垂直居中」：中点居中会把区间开头
        顶出视口上半，而读者要先看到的是开头。供各跳转路径决定是否退化为
        「开头贴视窗顶」（见 scroll_range_to_center_by_mark）。
        '''
        source_view = self.source_view
        start_loc = source_view.get_iter_location(start_iter)
        probe = end_iter.copy()
        if probe.get_offset() > start_iter.get_offset():
            probe.backward_char()
            end_loc = source_view.get_iter_location(probe)
        else:
            end_loc = start_loc
        top = min(start_loc.y, end_loc.y)
        bottom = max(start_loc.y + max(start_loc.height, 1),
                     end_loc.y + max(end_loc.height, 1))
        visible = source_view.get_visible_rect()
        return (bottom - top) >= max(visible.height, 1)

    def _top_align_margin_px(self):
        '''贴顶对齐时留的阅读余量（像素）：行高 × TOP_ALIGN_READING_LINES。

        无布局/无字体度量的场合（假对象、尚未分配）返回 0，不阻断滚动。
        '''
        try:
            lines = getattr(self, 'TOP_ALIGN_READING_LINES', 0)
            if not lines:
                return 0.0
            return FontManager.get_line_height(self.source_view) * lines
        except Exception:
            return 0.0

    def scroll_range_to_center_by_mark(self, start_iter, end_iter):
        '''Align a source range with the viewport via TextView.scroll_to_mark.

        Same shape as ``scroll_cursor_to_center`` (mark + alignment), but the
        anchor is the middle character offset of the range rather than the
        insert mark.  Used by comment navigation: calling scroll_to_mark
        instead of writing the adjustment directly lets the scrolled window's
        own scrolling path handle the move, which is what makes the
        cursor-based jumps feel smooth.

        区间高度达到或超过一屏时不做居中：改把区间开头对齐视窗顶
        （xalign 0.5 保持水平居中不变），否则读者一打开就看不到评论/高亮的
        开头部分。
        '''
        source_view = self.source_view
        buffer = self.source_buffer
        if self.range_height_exceeds_viewport(start_iter, end_iter):
            anchor_iter = start_iter
            # 贴顶但留一点余量，不把区间开头死贴在视窗第一像素。
            margin = self._top_align_margin_px()
            visible_height = self.source_view.get_visible_rect().height
            yalign = (margin / visible_height
                      if visible_height > 0 else 0.0)
        else:
            mid_offset = (start_iter.get_offset() + end_iter.get_offset()) // 2
            anchor_iter = buffer.get_iter_at_offset(mid_offset)
            yalign = 0.5
        mark_name = 'range-center-anchor'
        stale = buffer.get_mark(mark_name)
        if stale is not None:
            buffer.delete_mark(stale)
        anchor_mark = buffer.create_mark(mark_name, anchor_iter, False)
        self.view.scrolled_window.set_kinetic_scrolling(False)
        try:
            source_view.scroll_to_mark(anchor_mark, 0.0, True, 0.5, yalign)
        finally:
            self.view.scrolled_window.set_kinetic_scrolling(True)
            buffer.delete_mark(anchor_mark)

    def scroll_cursor_with_context(self, context_lines=2):
        '''Place the cursor near the top while retaining preceding text context.

        Labels and TODO markers often live inside prose, equations or figures.
        Unlike heading navigation, their preceding lines can be essential to
        understanding the destination, so the scroll anchor is moved upward
        while the actual cursor remains at the selected target.
        '''

        cursor_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
        anchor_iter = cursor_iter.copy()
        anchor_iter.backward_lines(max(0, context_lines))
        sticky_scroll = getattr(self, 'sticky_scroll', None)
        reserved_height = 0
        if sticky_scroll is not None:
            reserved_height = sticky_scroll.get_navigation_reserved_height(anchor_iter.get_line())
        viewport_height = self.view.scrolled_window.get_allocated_height()
        vertical_alignment = (reserved_height / viewport_height
                              if viewport_height > 0 else 0.0)

        self.view.scrolled_window.set_kinetic_scrolling(False)
        self.source_view.scroll_to_iter(
            anchor_iter, 0.0, True, 0.0, vertical_alignment)
        self.view.scrolled_window.set_kinetic_scrolling(True)

    def set_cursor_scroll_suppressed(self, suppressed):
        '''临时抑制「光标位置变化时自动滚动到可见区」。

        行号拖动选区会把插入标记放在选区起点（按下时的锚点行）。自动滚动
        让锚点行移出视口后，若仍按光标可见性把视图拉回锚点，每一 tick 的
        滚动都会被抵消，表现为选区卡在一屏内持续跳动。gutter 在
        ``select_range`` 前后开关抑制；无论选区是否成功都要恢复。
        '''
        self._cursor_scroll_suppressed = suppressed

    def scroll_cursor_onscreen(self, margin_lines=5):
        height = self.view.scrolled_window.get_allocated_height()
        if height > 0:
            # 可见性短路：on_cursor_position_change 每次光标移动都调本方法
            # （margin_lines=0），绝大多数按键光标本就可见。原实现每次都
            # set_kinetic_scrolling(False)+scroll_to_mark+set_kinetic_scrolling(True)，
            # 是无谓的属性抖动 + C 调用。先判断光标是否已在可视区域（含 margin）
            # 内，可见则直接返回，不触发 kinetic toggle。
            visible_rect = self.source_view.get_visible_rect()
            cursor_iter = self.source_buffer.get_iter_at_mark(self.source_buffer.get_insert())
            cursor_loc = self.source_view.get_iter_location(cursor_iter)
            if margin_lines > 0:
                line_height = FontManager.get_line_height(self.source_view)
                margin_pixels = margin_lines * line_height
            else:
                margin_pixels = 0
            # 被折叠隐藏的整段字符，get_iter_location 一律返回隐藏段末端的同一个
            # 点（实测 GtkSource 5.18：折叠 11..20 时这十行的 y 完全相同）。折叠
            # 段落在视口内时那个点就在视口内，可见性短路据此把隐藏光标判成"已
            # 可见"。注意本守卫只回答"该不该滚"：文本仍是隐藏的，滚过去也不会
            # 凭空可见，要看见内容必须展开（unfold_for_reveal / reveal_* 漏斗，
            # 会话恢复在 apply_restored_cursor 里自己展开）。守卫兜的是滚了才有
            # 意义的落点：undo 撤进折叠区、多光标、侧栏打开文档时的光标位置。
            # 可见性的唯一可靠判据是 tag，不是几何。
            code_folding = getattr(self, 'code_folding', None)
            cursor_hidden = (code_folding is not None and
                             cursor_iter.has_tag(code_folding.tag))
            if (not cursor_hidden and
                    visible_rect.height > 0 and
                    cursor_loc.y >= visible_rect.y + margin_pixels and
                    cursor_loc.y + cursor_loc.height <= visible_rect.y + visible_rect.height - margin_pixels):
                return

            if margin_lines > 0:
                margin = margin_lines / (height / FontManager.get_line_height(self.source_view))
            else:
                margin = 0

            self.view.scrolled_window.set_kinetic_scrolling(False)
            self.source_view.scroll_to_mark(self.source_buffer.get_insert(), margin, False, 0, 0)
            self.view.scrolled_window.set_kinetic_scrolling(True)


