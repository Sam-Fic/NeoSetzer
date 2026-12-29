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
gi.require_version('Poppler', '0.18')
gi.require_version('Gtk', '4.0')
from gi.repository import Poppler
from gi.repository import GLib
from gi.repository import Gio
from gi.repository import Gdk

import os.path
import math
import sys
import threading
import unicodedata

import cairo
import numpy as np

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.sync_debug import sync_debug as _sync_debug
from setzer.helpers.synctex_line_repair import (
    has_matchable_source_text, has_matchable_text, match_pdf_line,
    match_pdf_stream_line, match_source_position, normalize,
    visible_source_text,
)
from setzer.helpers import synctex_query
from setzer.helpers.latexdiff_compare import (
    synctex_backward_position, synctex_forward_targets,
)
from setzer.helpers import toast
from setzer.project.build_configuration import ProjectBuildConfiguration
from setzer.ai_fix.availability import is_ai_agent_enabled

import setzer.document.preview.preview_viewgtk as preview_view
import setzer.document.preview.preview_layouter as preview_layouter
import setzer.document.preview.preview_presenter as preview_presenter
import setzer.document.preview.preview_controller as preview_controller
import setzer.document.preview.preview_page_renderer as preview_page_renderer
import setzer.document.preview.preview_links_parser as preview_links_parser
import setzer.document.preview.preview_zoom_manager as preview_zoom_manager
import setzer.document.preview.preview_annotations as preview_annotations
import setzer.document.preview.preview_diff_badges as preview_diff_badges
from setzer.document.preview import annotation_geometry
from setzer.document.preview.preview_limits import (
    SELECTION_MAX_RASTER_BYTES,
    fit_raster_size,
    valid_page_size,
)
import setzer.document.preview.context_menu.context_menu as context_menu
from setzer.helpers.observable import Observable
from setzer.document.preview.external_pdf_monitor import (
    ExternalPdfChangeTracker,
    ExternalPdfState,
)

# 外部 PDF 变更误报排查开关。默认关闭，零行为影响；置
# NEOSETZER_PDF_MONITOR_DEBUG=1 时把目录监控事件、已接受签名、构建状态
# 与加载结果打到 stderr，用来区分"自家构建写盘被误判"与"预览没接住新版本"。
_EXTERNAL_PDF_DEBUG = os.environ.get('NEOSETZER_PDF_MONITOR_DEBUG') == '1'


def _pdf_monitor_debug(message):
    if _EXTERNAL_PDF_DEBUG:
        print('NeoSetzer[pdf-monitor] ' + message, file=sys.stderr)

# 选区高亮墨迹测量的栅格分辨率（points → 像素）：2x 足以分辨降部
# 字母的 ~2pt descent 空间；每页只渲染一次，缓存复用。
_TEXT_INK_SCALE = 2.0
# 墨迹判定阈值：任一通道低于此值即算墨迹（覆盖彩色文本）。
_TEXT_INK_THRESHOLD = 200
# 栅格缓存页数上限（A4@2x 约 8MB/页，只保留最近选中的几页）。
_TEXT_INK_RASTER_MAX_PAGES = 4
# 字形墨迹盒缓存上限：长文档全选时不能让每个字符的缓存无限增长。
_TEXT_INK_BOX_MAX_ENTRIES = 16384
# 按页保存的文本分析结果只保留最近使用的若干页。它们都可由 Poppler
# 重建，不能在长文档跨页选择后随访问页数无限累积。
_TEXT_LAYOUT_MAX_PAGES = 8
_TEXT_INK_PROFILE_MAX_PAGES = 8
_AREA_IMAGE_RECTS_MAX_PAGES = 32
# 块查询还包含点击坐标与 PDF 版本，按查询条数限制而非页数。
_BLOCK_CACHE_MAX_ENTRIES = 256


class Preview(Observable):

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document

        self.pdf_filename = None
        # 外部编译器可能原子替换同一路径的 PDF。目录监控与状态协调器
        # 仅在成功加载过一个版本后才提示，避免初次生成 PDF 时出现误报。
        self._external_pdf_tracker = ExternalPdfChangeTracker()
        self._external_pdf_monitor = None
        self._external_pdf_monitor_directory = None
        self._external_pdf_debounce_id = None
        self._external_pdf_state = ExternalPdfState.CURRENT
        self._external_pdf_debounce_ms = 400
        # 构建产物首次加载失败的一次性重试：Poppler/IO 偶发抽风时别把
        # “我加载过的版本”停在上一版，否则构建刚写完的 PDF 会被目录监控
        # 判成外部变更。300ms 刻意短于上面的 400ms 去抖——重试成功先接受
        # 签名，去抖随后比对时就是一致的。_pdf_load_retry_armed 只在
        # on_pdf_updated（本次构建产出）时置位，避免文档打开等路径重试。
        self._pdf_load_retry_source_id = None
        self._pdf_load_retry_delay_ms = 300
        self._pdf_load_retry_armed = False
        # 构建期间抑制外部 PDF 监控：编译器会向同一 PDF 路径增量写入，此时
        # 的监控事件属于本次构建自身而非外部变更。构建结束（idle）后由
        # parse_result → load_pdf 接受新版本，监控恢复正常响应，从而保证
        # 编译全程预览区一直显示上一次编译好的 PDF。
        self._suppress_monitor_for_build = False
        # 构建失败但保留旧 PDF 时为 True：预览面板据此显示「构建失败，显示的是
        # 上一次成功的 PDF」横幅，避免用户误以为构建成功。由 build_system 或
        # PDF 加载失败路径置 True，成功提交新文档 / reset_pdf_data 置 False。
        self.pdf_is_stale = False
        self.recolor_pdf = self.document.settings.get_value('preferences', 'recolor_pdf')
        self.single_page = bool(self.document.settings.get_value(
            'preferences', 'pdf_single_page'))
        # 放大镜开关（预览工具栏切换按钮，preferences/use_magnifier）。
        self.use_magnifier = self.document.settings.get_value('preferences', 'use_magnifier')

        # ---- 文字选择（普通光标模式，放大镜关闭时左键拖动框选）----
        # text_selection: {'anchor': (cx,cy), 'head': (cx,cy)}，画布坐标。
        # regions: page → 精修后的高亮矩形列表（未旋转 points，top-down，
        # 浮点字形框），供 presenter 按 scale_factor 缩放后精确绘制。
        # rects: page → Poppler.Rectangle（未旋转 points，top-down），供
        # 松开后提取文本。text: 完成后缓存，Ctrl+C 再复制到剪贴板。
        self.text_selection = None
        self.text_selection_dragging = False
        self.text_selection_regions = dict()
        self.text_selection_rects = dict()
        self.text_selection_text = None
        # get_text_layout() 字形框缓存：page → 浮点矩形列表（points，top-down）。
        # 拖动选择时每个 motion 事件都要精修高亮矩形，整页字形列表开销不小，
        # 以页为粒度缓存；load_pdf 换文档时整体清空。
        self._text_layout_cache = dict()
        # 高亮墨迹精修缓存：字形框是行高盒（ascent+descent），无降部字母
        # 时底边比实际墨迹低 ~2pt，高亮条看起来偏下。用低分辨率栅格的
        # 逐列墨迹轮廓把选中字形框收缩到实际墨迹范围。raster 每页一次，
        # profile 每字形行一次；load_pdf 换文档时整体清空。
        self._text_ink_raster_cache = dict()
        self._text_ink_profile_cache = dict()
        # profile 一页有多行，单独按访问顺序记录页号，用于按页淘汰。
        self._text_ink_profile_pages = dict()
        # 每个字形盒的上下墨迹缘：拖动超过同一行时无需重复扫描像素列。
        self._text_ink_box_cache = dict()
        # 字形按行分组后的索引，避免每个 Region 矩形都扫描整页字形。
        self._text_layout_line_cache = dict()
        # 当前选区内每页保留最近一次框选几何的精修结果。重复几何可直接
        # 复用；离开当前页范围的条目立即淘汰，避免大幅选择后收缩时滞留。
        self._text_selection_page_cache = dict()

        # ---- 块选择（无拖动单击吸附：整图 / 公式 / 浮动体整块）----
        # block_selection: {'page', 'rect': (x1,y1,x2,y2) 未旋转 points
        # top-down, 'kind': 'image'|'block'}；与 text_selection 互斥。
        self.block_selection = None
        self._block_cache = dict()
        self._block_request_id = 0

        # ---- AI 矩形框选（独立模式，单页、PDF points top-down）----
        # area_drag 只存在于一次左键手势中；area_selection 在松开后保留，
        # 供 presenter 绘制与 Actions 取 payload。二者都不复用普通文字或
        # 块选择字段，因此切换工具不会改写普通复制/吸附的语义。
        self.area_select_mode = False
        self.area_drag = None
        self.area_selection = None
        self._area_image_rects_cache = dict()
        # 每次区域被清除/完成都会递增。异步映射与 popover 关闭回调用它
        # 判断区域是否已被下一次框选取代，避免旧回调清掉新框。
        self.area_generation = 0

        self.poppler_document = None
        # 内存 PDF 文档版本号：仅在成功加载新 Poppler 文档时递增。页面渲染
        # 缓存（PreviewPageRenderer）用它做失效判断——编译期间磁盘上的 PDF
        # 被编译器改写（mtime 变化），但内存文档不变，缓存必须保持有效，
        # 预览才能在编译全程稳定显示上一次编译好的 PDF。get_pdf_date() 的
        # 磁盘 mtime 只用于会话恢复持久化，不能作为渲染缓存版本。
        self.pdf_version = 0
        # 正式 PDF 的独立世代：diff 覆盖加载只递增 pdf_version，不污染
        # 批注原生锚点与 SyncTeX 缓存的有效性判断。
        self.formal_pdf_version = 0
        # PhiTeX viewer WS 送来的**页内容 hash 表**（按 0-based 页序的 hex 列
        # 表；None = 非 PhiTeX/WS 未就绪，行为与引入本字段之前完全一致）。
        # 渲染缓存用它做页级续命：pdf_version 变了但某页内容 hash 没变 → 旧
        # 纹理仍代表当前内容，不重渲（62 页文档 agent 改一段话只重渲那页）。
        # 正确性依据：PhiTeX 页 hash 覆盖该页内容流——hash 相等 ⇔ 渲染必相
        # 等；纹理自带的标签只在"两边都不是 None 且相等"时才作续命凭据，
        # 没有标签的纹理照旧按版本失效（自愈：最多多渲一次，不会错留）。
        self.page_content_hashes = None
        # WS 刚送到、还没轮到上身的 hash 表：load_pdf 成功换版本时才与
        # pdf_version 原子地一起换装（与 settled 事件"重新加载 PDF + 重拉
        # pages"成对的语义同源）。纹理标签的正确性靠"入队时可见的表在该
        # 版本的整个存续期内不变"保证；版本存续期内到了新表也只入 pending，
        # 当前版本的渲染判定不受扰动。
        self._pending_page_hashes = None
        # pending 表对应的正式 PDF mtime（提交前核对，防表落后一轮；None = 未知）。
        self._pending_hashes_mtime = None
        self.page_width = None
        self.page_height = None
        self.page_sizes = []
        self.page_heights = None
        self.layout = None

        self.rotation = 0
        self._search_query = ''
        self._search_page = 0

        self.visible_synctex_rectangles = list()
        self.visible_synctex_rectangles_time = None
        # PDF 内查找命中高亮（与 SyncTeX 分区存储，持久显示到查找关闭）。
        # search_rectangles 按文档顺序保存全部命中，search_current_rectangle
        # 指向当前导航到的命中，供绘制层区分当前项与其余项。
        self.search_rectangles = list()
        self._search_current_index = None
        self.search_current_rectangle = None

        # ---- Diff（PhiTeX session compare）----
        # diff_result: 最近一次 compare 的结果 dict {'rectangles': [...],
        # 'changes': [...], 'pdf': diff PDF 绝对路径, 'pages': N,
        # 'change_count': N, 'owners': {n: {'owner', 'inferred'}}}。矩形坐标
        # 属于 diff PDF（latexdiff 标记文档），只在 diff 视图里绘制——正式
        # PDF 的页面上没有对应物（插入会把后续内容推移到别的页），这是画在
        # diff 视图而非正式 PDF 的根本原因。
        #
        # 三层状态里这一层是 result（算出了什么），与"此刻看不看"无关：
        # 关闭视图只清 showing_diff_pdf，结果保留，重开即时可见。
        self.diff_result = None
        # True = 预览正以覆盖方式显示 diff PDF。不动 pdf_filename / 外部监控 /
        # 构建状态：构建管道对"预览正在看什么"无感知。
        self.showing_diff_pdf = False
        # 构建期间正在原地刷新 diff 页（保留旧页 + 顶部状态条），见
        # begin_diff_refresh / end_diff_refresh。
        self._diff_refreshing = False
        # 当前生效的 diff 矩形（dict 列表，synctex 惯例 + kind）：仅 diff
        # 视图非空。layouter 重建布局时按它重放。
        self.diff_rectangles = list()
        # 导航器所指的改动下标（0-based，对应 diff_rectangles；None = 尚未
        # 定位）。进入 diff 视图落第一处，点击高亮会同步到被点的那处。
        self.diff_change_index = None
        # 已接受的块指纹集合：接受的块不画高亮、不进导航、不计入未读。
        # 由 DiffReview 从文档状态恢复并在接受时更新（见 blocks.py）。
        self.diff_accepted_blocks = set()
        # 待定（undecided）块指纹：审阅时先挂起、留到最后再看。它们仍算
        # 待审（高亮/角标/导航都在），但「全部接受」会跳过它们。
        self.diff_undecided_blocks = set()
        # Accepted 视图：显示已接受块（可点击取回），而不是临时合成预览。
        self.diff_show_accepted = False
        # 预览正停在 Diff 空状态页（没有结果可看）：构建回调据此不抢画面。
        self.diff_empty_shown = False
        # 最近一次 diff 结果的失败说明（compare 的 errors 首条）。结果被
        # 丢弃时 presenter 仍可以用它解释"为什么没排出来"。
        self.diff_failure_detail = ''
        # 进入 diff 视图时布局可能还没建好（页尺寸变了会作废 layout）：
        # 记下待办，布局建立后补一次定位。
        self._pending_diff_jump = False
        # 页面几何变化导致 layout 重建时，记下旧视野的 (页号, 页内比例)，
        # 新布局建好后还原（见 load_pdf / _apply_pending_view_anchor）。
        self._pending_view_anchor = None

        self.view = preview_view.PreviewView()
        self.layouter = preview_layouter.PreviewLayouter(self, self.view)
        self.zoom_manager = preview_zoom_manager.PreviewZoomManager(self, self.view)
        self.page_renderer = preview_page_renderer.PreviewPageRenderer(self)
        self.controller = preview_controller.PreviewController(self, self.view)
        self.links_parser = preview_links_parser.PreviewLinksParser(self)
        self.presenter = preview_presenter.PreviewPresenter(self, self.page_renderer, self.view)
        self.context_menu = context_menu.ContextMenu(self, self.view)
        self.annotations = preview_annotations.PreviewAnnotations(self)
        self.diff_badges = preview_diff_badges.PreviewDiffBadges(self)

        self.document.connect('filename_change', self.on_filename_change)
        self.document.connect('pdf_updated', self.on_pdf_updated)
        self.document.build_system.connect('build_state_change', self.on_build_state_change)

        # 保存回调引用以便 shutdown 时断开 settings 单例连接。
        self._settings_callback = self.on_settings_changed
        self.document.settings.connect('settings_changed', self._settings_callback)

        # 自举：Preview 可能是在文档已有文件名之后才构造的（见方法注释）。
        self._initialize_pdf_from_filename()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter

        if item == 'recolor_pdf':
            self.recolor_pdf = value
            self.add_change_code('recolor_pdf_changed')
            self.view.drawing_area.queue_draw()
        elif item == 'pdf_single_page':
            self.set_single_page(value)
        elif item == 'use_magnifier':
            self.use_magnifier = value
            # 关闭时取消激活中的放大镜、恢复普通光标；开启时刷新悬停光标。
            self.controller.on_magnifier_setting_changed()
        elif section == 'preferences' and item in ('ai_fix_enabled', None):
            # None = reset_preferences() 整表广播；一律读现值，不信 payload。
            self._sync_ai_dependent_state()
        elif section == 'preferences' and item == 'pdf_block_selection':
            self._sync_block_selection_setting()

    def _sync_ai_dependent_state(self):
        '''AI 总开关变化时收敛本 Preview 的 AI 派生显示状态。

        关闭：作废在途块反查 + 立即清块高亮 + 退出框选 + 撤角标（数据不动）。
        开启：只走 refresh，角标与块吸附都从同一条既有路径自然恢复。'''
        if not is_ai_agent_enabled(getattr(self.document, 'settings', None)):
            self._block_request_id += 1
            self.clear_block_selection()
            self.set_area_select_mode(False)
        self.annotations.on_ai_enabled_changed()
        self.controller.update_cursor()
        self.view.drawing_area.queue_draw()

    def _sync_block_selection_setting(self):
        '''关闭「单击元素选择」时立即清块高亮并作废在途块反查。'''
        if self._block_snap_allowed():
            return
        self._block_request_id += 1
        self.clear_block_selection()
        self.view.drawing_area.queue_draw()

    def on_filename_change(self, document, filename=None):
        if filename != None:
            pdf_filename = self._existing_pdf_for_source(filename)
            if pdf_filename != None:
                self.set_pdf_filename(pdf_filename)
        self.load_pdf()

    @staticmethod
    def _existing_pdf_for_source(filename):
        '''源码对应的、磁盘上确实存在的构建产物路径；没有返回 None。

        首选 `<tex 名字>.pdf` 旁边（默认输出位置）。项目在
        `.neosetzer/build.json` 里配了自定义输出目录时，产物不在 .tex 旁边，
        只在输出目录里（与构建端 BuilderBuild.get_output_filename 同一规则）
        ——不查这一步，带输出目录的项目每次重新打开文档预览都是空白页，哪怕
        上一轮编译的 PDF 还在。
        '''
        pdf_filename = os.path.splitext(filename)[0] + '.pdf'
        if os.path.exists(pdf_filename):
            return pdf_filename
        try:
            configuration = ProjectBuildConfiguration.discover(filename)
            if configuration is None:
                return None
            output_directory = configuration.effective_path(
                configuration.load().get('output_directory'))
        except Exception:
            # 配置损坏 / 不可读只是少了一个候选位置，不该影响预览。
            return None
        if not output_directory:
            return None
        candidate = os.path.join(
            output_directory,
            os.path.splitext(os.path.basename(filename))[0] + '.pdf')
        return candidate if os.path.exists(candidate) else None

    def on_pdf_updated(self, document):
        '''新构建产出（正式 PDF 已换）。

        以前这里无条件把 diff 视图落回正式 PDF：用户正在逐处审阅时，agent
        每轮落盘都会把他踢出去——"时机不可预测"的主要来源。现在保留视图，
        只把旧 diff 页标成"刷新中"；新 compare 结果到达后原地换页
        （见 set_diff_result）。若这一轮根本没有 diff 可出（比如用户自己
        按 F5、或 agent 改回了原文），结果会被清空进而正常落回。
        '''
        if self.showing_diff_pdf:
            self.begin_diff_refresh()
            return
        # 本次是自家构建产出：允许 load_pdf 失败时重试一次（见 load_pdf）。
        self._pdf_load_retry_armed = True
        try:
            self.load_pdf()
        finally:
            self._pdf_load_retry_armed = False

    def _initialize_pdf_from_filename(self):
        '''构造期按文档当前文件名自举一次 PDF 加载。

        正常打开流程里 Preview 早于 set_filename 构造（Document() 之后才
        set_filename），加载靠随后的 filename_change 信号；但以下路径反过来
        ——文件名先就位、Preview 后补挂：

        * 会话恢复的非活跃文档：create_document_from_filename 先 set_filename
          且 attach_preview=False，等用户切到该标签页时才由
          _attach_latex_toolchain 构造 Preview。那次 filename_change 早已
          发过，没人再叫它读盘。
        * 同理，apply_pending_latex_state 里 save_date 守卫命中（.tex 比
          状态新）时整段预览状态恢复被跳过，路径更不会被填。

        结果就是：PDF 明明躺在磁盘上（以前编译过），切到该标签页预览区却是
        "No preview available"。这里等价地再走一次 on_filename_change，
        有现成 PDF 就显示，没有才留空白页。
        '''
        filename = self.document.get_filename()
        if filename is not None:
            self.on_filename_change(self.document, filename)

    def set_pdf_filename(self, pdf_filename):
        if pdf_filename != self.pdf_filename:
            _pdf_monitor_debug('set_pdf_filename {} -> {}'.format(
                self.pdf_filename, pdf_filename))
            self.pdf_filename = pdf_filename
        # 仅在路径实际改变时替换目录 monitor；同一路径的内部构建要等
        # Poppler 成功打开新版本后再更新已接受签名，不能提前吞掉外部变更。
        if self._external_pdf_tracker.set_pdf_filename(pdf_filename):
            self._stop_external_pdf_monitor()
            self._set_external_pdf_state(ExternalPdfState.CURRENT)
        # stale 标记不能在这里清除：构建器报告 pdf_filename 只代表磁盘上
        # 有候选产物，Poppler 仍可能拒绝它。只有 load_pdf 成功提交新文档后
        # 才清除；加载失败时继续保留“显示上一次成功 PDF”的状态。

    def set_pdf_is_stale(self, stale):
        '''标记预览显示的 PDF 是否来自之前成功的构建（当前构建失败未产出 PDF）。

        build_system.parse_result 在构建未产出 PDF 但旧 PDF 仍显示时置 True；
        load_pdf 成功提交新文档或 reset_pdf_data（无 PDF）时置 False。
        预览面板据此显示/隐藏「构建失败，显示的是上一次成功的 PDF」横幅。
        状态变化发 pdf_stale_changed；状态未变但仍在失败时发轻量
        pdf_stale_hint，让面板按当前自动/手动构建模式重算提示显隐。
        '''
        if self.pdf_is_stale != stale:
            self.pdf_is_stale = stale
            self.add_change_code('pdf_stale_changed')
        elif stale:
            # 状态没变但仍在失败构建：提示的显隐还取决于“是否 PhiTeX 常驻
            # 自动构建”（见 PreviewPanelPresenter._hide_stale_banner）。该模式
            # 可随手动 F5 / 偏好切换而变，这里发一条只驱动面板重算的轻量
            # 通知，避免横幅停在上一模式的显示状态。不走 pdf_stale_changed：
            # 那会让批注刷新在每 150ms 一轮的自动构建里被反复触发。
            self.add_change_code('pdf_stale_hint')

    def _set_external_pdf_state(self, state):
        '''Publish persistent external-PDF state only when it actually changes.'''

        if self._external_pdf_state != state:
            self._external_pdf_state = state
            self.add_change_code('external_pdf_state_changed', state)

    def _clear_external_pdf_debounce(self):
        if self._external_pdf_debounce_id is not None:
            try:
                GLib.source_remove(self._external_pdf_debounce_id)
            except (TypeError, ValueError):
                pass
            self._external_pdf_debounce_id = None

    def _stop_external_pdf_monitor(self):
        self._clear_external_pdf_debounce()
        if self._external_pdf_monitor is not None:
            try:
                self._external_pdf_monitor.cancel()
            except (AttributeError, TypeError):
                pass
        self._external_pdf_monitor = None
        self._external_pdf_monitor_directory = None

    def _ensure_external_pdf_monitor(self):
        '''Monitor the parent directory so atomic PDF replacement is observed.'''

        directory = self._external_pdf_tracker.directory
        if directory is None or not os.path.isdir(directory):
            return
        if self._external_pdf_monitor is not None and self._external_pdf_monitor_directory == directory:
            return
        self._stop_external_pdf_monitor()
        try:
            directory_file = Gio.File.new_for_path(directory)
            self._external_pdf_monitor = directory_file.monitor_directory(
                Gio.FileMonitorFlags.WATCH_MOVES, None)
            self._external_pdf_monitor.connect('changed', self._on_external_pdf_file_changed)
            self._external_pdf_monitor_directory = directory
        except Exception:
            # File monitoring is a best-effort enhancement. Some sandboxes and
            # virtual filesystems do not support it; retain normal preview use.
            self._external_pdf_monitor = None
            self._external_pdf_monitor_directory = None

    def _pdf_is_owned_by_live_build(self):
        '''本文档的 PDF 是否由 PhiTeX 常驻 session 持续重写。

        常驻 watch 每轮增量构建都会经 --exact 把整份 PDF 重新落盘，会话自己
        也还有补齐性的写盘。也就是说在这份文件上，唯一的写者就是我们的构建
        链——目录监控看到的每一次变化都是自己的产物，报成"外部更改"是假警报，
        而点 Reload 只是与正在跑的 watch 抢同一份文件。

        实测触发方式：抑制窗口只覆盖 building_in_progress → idle 这一段，而
        监控的 400ms 去抖是异步的，两者之间只要有一条缝（或文档因会话恢复与
        命令行各开了一次、存在第二个 Preview 在跟同一路径），横幅就会在打字
        过程中反复弹合——正是"PhiTeX 频繁编译把自家写盘误判成外部更改"。
        '''
        document = getattr(self, 'document', None)
        build_system = getattr(document, 'build_system', None)
        if build_system is None:
            return False
        try:
            return bool(build_system.is_phitex_live_build())
        except Exception:
            return False

    def _absorb_own_build_pdf_event(self):
        '''把一次"自家构建产物"的监控事件吃掉，并把已接受签名追平。

        追平这一步不能省：live 期间我们不接受磁盘上的新版本（预览只在自己的
        构建结果里加载），若签名一直停在旧值，等用户换引擎/关掉会话之后，第
        一条监控事件就会拿这个很旧的签名去比，立刻弹一次假横幅。
        '''
        self._external_pdf_tracker.accept_current_file()
        _pdf_monitor_debug('absorbed own build event; accepted={}'.format(
            self._external_pdf_tracker._accepted_signature))
        self._set_external_pdf_state(ExternalPdfState.CURRENT)

    def _on_external_pdf_file_changed(self, monitor, file, other_file, event_type):
        matched = self._external_pdf_tracker.matches_event_files(file, other_file)
        if _EXTERNAL_PDF_DEBUG:
            paths = []
            for candidate in (file, other_file):
                get_path = getattr(candidate, 'get_path', None)
                paths.append(get_path() if callable(get_path) else None)
            _pdf_monitor_debug(
                'event={} matched={} paths={} suppress={} build_state={} live={}'.format(
                    event_type, matched, paths, self._suppress_monitor_for_build,
                    getattr(getattr(getattr(self, 'document', None), 'build_system', None),
                            'build_state', None),
                    self._pdf_is_owned_by_live_build()))
        if not matched:
            return
        # 构建进行中：事件来自编译器自身的写入，忽略，保持显示旧 PDF。
        if self._suppress_monitor_for_build:
            return
        if self._pdf_is_owned_by_live_build():
            self._absorb_own_build_pdf_event()
            return
        self._clear_external_pdf_debounce()
        self._external_pdf_debounce_id = GLib.timeout_add(
            self._external_pdf_debounce_ms, self._on_external_pdf_debounced)

    def _on_external_pdf_debounced(self):
        self._external_pdf_debounce_id = None
        # 构建开始瞬间仍可能挂着未触发的 debounce（build_state_change 已清除，
        # 此处是兜底），同样丢弃。
        if self._suppress_monitor_for_build:
            _pdf_monitor_debug('debounce dropped: build in progress')
            return False
        # live 模式下同理：debounce 是 400ms 前挂上的，期间可能已经从"非 live"
        # 切了过来，或者那时抑制还没生效。
        if self._pdf_is_owned_by_live_build():
            _pdf_monitor_debug('debounce absorbed: live build owns the PDF')
            self._absorb_own_build_pdf_event()
            return False
        state = self._external_pdf_tracker.inspect_disk_change()
        if _EXTERNAL_PDF_DEBUG:
            _pdf_monitor_debug('debounce result={} accepted={} current={}'.format(
                state, self._external_pdf_tracker._accepted_signature,
                self._external_pdf_tracker.get_signature()))
        self._set_external_pdf_state(state)
        return False

    def on_build_state_change(self, build_system, state):
        '''构建开始时挂起外部 PDF 监控，结束后恢复。

        编译器写 PDF 的过程会被目录监控误判为"外部修改"，导致编译中途弹横幅、
        甚至把写了一半的 PDF 重载进预览。挂起后编译全程预览区稳定显示上一次
        的 PDF，构建结束时 parse_result → load_pdf 加载并接受新版本，监控在
        idle 后恢复对外部修改的正常响应。building_to_stop 期间 worker 仍在
        退出，保持抑制直到 idle。'''
        _pdf_monitor_debug('build_state -> {} (suppress was {})'.format(
            state, self._suppress_monitor_for_build))
        if state == 'building_in_progress':
            self._suppress_monitor_for_build = True
            self._clear_external_pdf_debounce()
            self._external_pdf_tracker.note_build_window_start()
        elif state == 'idle':
            # 窗口关闭：磁盘上这一版是我们自己的构建写出来的，即便这一轮的
            # 结果没有被消费（手动 F5 顶掉在途构建、正在看 diff PDF、产物
            # 加载失败都不会走到 accept_current_file）。不记下这一步，之后
            # 任何一条监控事件都会拿旧签名比出「PDF changed on disk」。
            self._external_pdf_tracker.note_build_window_end()
            self._suppress_monitor_for_build = False
        self._sync_diff_empty_refreshing(build_state=state)

    def _sync_diff_empty_refreshing(self, empty=None, build_state=None):
        '''把"构建/比较在途"同步到 Diff 空状态页的 Refresh 按钮。'''
        if empty is None:
            view = getattr(self, 'view', None)
            empty = getattr(view, 'diff_empty', None) if view is not None else None
        setter = getattr(empty, 'set_refreshing', None)
        if not callable(setter):
            return
        if build_state is None:
            build_system = getattr(self.document, 'build_system', None)
            get_state = getattr(build_system, 'get_build_state', None)
            if callable(get_state):
                try:
                    build_state = get_state()
                except Exception:
                    build_state = None
        refreshing = bool(
            self._diff_refreshing
            or build_state in ('building_in_progress', 'building_to_stop'))
        setter(refreshing)

    def reload_external_pdf(self):
        '''Safely reload a PDF after the user accepts the persistent banner.'''

        if self.pdf_filename is None:
            return False
        # 构建进行中不重载：磁盘上的 PDF 正在被编译器改写，保持显示上一版，
        # 待构建结束由 parse_result 统一加载新 PDF。
        if self._suppress_monitor_for_build:
            return False
        return self.load_pdf(external_reload=True)

    # ---- 构建产物加载失败的一次性重试 ----

    def _cancel_pdf_load_retry(self):
        if self._pdf_load_retry_source_id is not None:
            try:
                GLib.source_remove(self._pdf_load_retry_source_id)
            except (TypeError, ValueError):
                pass
            self._pdf_load_retry_source_id = None

    def _schedule_pdf_load_retry(self):
        '''构建产物加载失败时排队一次重试；返回 True 表示已排队。

        只在 on_pdf_updated（本轮构建产出）时 armed，且只重试一次：重试若
        再次失败就落回正常的 stale/toast 提示，由用户决定 Reload。
        '''
        if not self._pdf_load_retry_armed or self._pdf_load_retry_source_id is not None:
            return False
        self._pdf_load_retry_armed = False
        self._pdf_load_retry_source_id = GLib.timeout_add(
            self._pdf_load_retry_delay_ms, self._retry_pdf_load)
        _pdf_monitor_debug('load failed after build; retry in {}ms'.format(
            self._pdf_load_retry_delay_ms))
        return True

    def _retry_pdf_load(self):
        self._pdf_load_retry_source_id = None
        if self.pdf_filename is None:
            return False
        _pdf_monitor_debug('retrying load after build: {}'.format(self.pdf_filename))
        self.load_pdf()
        return False

    # ---- 文字选择（普通光标模式，放大镜关闭时左键拖动框选）----

    def begin_text_selection(self, doc_x, doc_y):
        '''普通光标模式下左键按下：以 (doc_x, doc_y) 为锚点开始框选。

        替换上一个（仍显示中的）选择。区域立即重算（首帧只有锚点，
        通常得到空区域）。'''
        # 新一轮普通文字操作取代旧的 AI 区域 payload，但不清空文字选区
        # 自身之外的任何普通选择状态。
        self.clear_area_selection()
        self.text_selection = {'anchor': (doc_x, doc_y), 'head': (doc_x, doc_y)}
        self.text_selection_dragging = True
        self.text_selection_text = None
        self.block_selection = None
        self._text_selection_page_cache = dict()
        self._recompute_text_selection_regions()

    def update_text_selection(self, doc_x, doc_y):
        '''拖动中更新 head 并重算各页高亮区域。仅拖动期间有效。

        返回可见高亮是否变化；控制器据此跳过无效重绘。'''
        if not self.text_selection_dragging or self.text_selection is None:
            return False
        if self.text_selection['head'] == (doc_x, doc_y):
            return False
        self.text_selection['head'] = (doc_x, doc_y)
        return self._recompute_text_selection_regions()

    def finish_text_selection(self):
        '''松开左键：提取选中文本，写入 X11/Wayland 主选择（primary）。

        选中高亮保留在屏幕上（与 Evince 一致），文本缓存在
        text_selection_text 供 Ctrl+C 复制到剪贴板。返回所选文本。'''
        if self.text_selection is None or not self.text_selection_dragging:
            return ''
        self.text_selection_dragging = False
        self._text_selection_page_cache = dict()
        self.text_selection_text = self._extract_selected_text()
        text = self.text_selection_text
        if text:
            try:
                Gdk.Display.get_default().get_primary_clipboard().set_content(
                    Gdk.ContentProvider.new_for_value(text))
            except Exception:
                # 主选择不可用（个别后端）不影响选择本身。
                pass
        return text

    def clear_text_selection(self):
        '''清除选择与高亮（Esc、新 PDF / 布局变化时调用）。块选择一并清。'''
        if (self.text_selection is None and not self.text_selection_regions
                and self.block_selection is None):
            return
        self.text_selection = None
        self.text_selection_dragging = False
        self.text_selection_regions = dict()
        self.text_selection_rects = dict()
        self.text_selection_text = None
        self.block_selection = None
        self._text_selection_page_cache = dict()
        self.view.drawing_area.queue_draw()

    def clear_block_selection(self):
        '''仅清块选择高亮。'''
        if self.block_selection is None:
            return
        self.block_selection = None
        self.view.drawing_area.queue_draw()

    def cancel_block_snap(self):
        '''作废在途的块吸附解析并清掉块选择高亮（双击跳转源码时调用）。'''
        self._block_request_id += 1
        self.clear_block_selection()

    def page_point_from_doc_offsets(self, doc_x, doc_y):
        '''画布坐标 → (page 0-based, x, y 未旋转 PDF points)；页隙/越界 None。'''
        if self.layout is None or self.poppler_document is None:
            return None
        window_width = self.view.get_viewport_width()
        data = self.layout.get_page_number_and_offsets_by_document_offsets(
            doc_x, doc_y, window_width)
        if data is None:
            return None
        page, x, y = data
        if page < 0 or page >= self.poppler_document.get_n_pages():
            return None
        return page, x, y

    @staticmethod
    def _image_rect_at(image_rects, x, y):
        '''点击点命中的整图矩形（top-down points，headless 探针确认约定）。

        image_rects 为已取好的本页整图矩形列表（_get_area_image_rects
        带页级缓存）；点击路径上 poppler 的 get_image_mapping 只取一次。'''
        for rect in image_rects or ():
            if rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
                return rect
        return None

    def _block_snap_allowed(self):
        '''块吸附既跟随 AI 总开关，也受「单击元素选择」偏好控制。'''
        settings = getattr(self.document, 'settings', None)
        if not is_ai_agent_enabled(settings):
            return False
        try:
            enabled = settings.get_value('preferences', 'pdf_block_selection')
        except Exception:
            return True
        # 缺省 / 异常值按开启处理，避免把功能误判为关闭。
        return True if enabled is None else bool(enabled)

    def snap_block_at(self, doc_x, doc_y):
        '''无拖动单击：块吸附。整图走 get_image_mapping（同步、内存）；
        否则后台线程反查源码块 + 正向逐行并集矩形。均无命中不产生选择。

        精确解析要发几十次 synctex 子进程，故主线程只负责预提取本页
        图片矩形与字形盒（都走页级缓存，poppler 每页只取一次），矩形
        由后台线程解析回来后一次上屏。'''
        self.clear_area_selection()
        if not self._block_snap_allowed():
            return
        hit = self.page_point_from_doc_offsets(doc_x, doc_y)
        if hit is None:
            return
        page, x, y = hit
        # 本页整图矩形（带页级缓存）：命中测试、块矩形并入整图与空间
        # 降级搜索共用同一份，poppler 只取一次。
        image_rects = self._get_area_image_rects(page)
        image_rect = self._image_rect_at(image_rects, x, y)
        if image_rect is not None:
            self.block_selection = {'page': page, 'rect': image_rect, 'kind': 'image'}
            self.view.drawing_area.queue_draw()
            return
        key = (self.pdf_version, page, round(x, 1), round(y, 1))
        cached = self._block_cache.get(key)
        if cached is not None:
            self._block_cache[key] = self._block_cache.pop(key)
            self.block_selection = dict(cached, page=page)
            self.view.drawing_area.queue_draw()
            return
        tex_filename = self.document.get_filename()
        if tex_filename is None or self.pdf_filename is None:
            return
        # 影子 synctex 新鲜度门控：活动 gz 是影子产物但源码已改（指纹不
        # 匹配）时不产生块选择，避免拿陈旧定位数据高亮错块。
        build_system = getattr(self.document, 'build_system', None)
        if build_system is not None and not build_system.synctex_is_fresh():
            return
        buffer = self.document.source_buffer
        active_lines = buffer.get_text(buffer.get_start_iter(),
                                       buffer.get_end_iter(), True).splitlines(keepends=True)
        # 字形盒主线程预提取（_get_text_layout_glyphs 带页级缓存）：表格/
        # 显示数学的 synctex 盒不可靠，块吸附视觉矩形用字形聚行连通扩展
        # （见 pdf_annotation_mapper）。
        glyphs = self._get_text_layout_glyphs(page)
        glyph_rects = [(g.x1, g.y1, g.x2, g.y2) for g in glyphs] if glyphs else []
        self._block_request_id += 1
        request_id = self._block_request_id
        pdf_filename = self.pdf_filename
        from setzer.ai_fix import pdf_annotation_mapper

        def _run():
            result = pdf_annotation_mapper.resolve_block(
                self.document, pdf_filename, page, x, y, active_lines=active_lines,
                image_rects=image_rects, glyph_rects=glyph_rects)
            GLib.idle_add(self._on_block_resolved, request_id, key, page, result)

        threading.Thread(target=_run, daemon=True).start()

    def _on_block_resolved(self, request_id, key, page, result):
        if request_id != self._block_request_id:
            return False
        if not self._block_snap_allowed():
            return False
        if result is None:
            return False
        # 缓存完整解析结果（含源码块信息）：重复点击免反查，且批注
        # 映射直接复用与高亮框严格一致的块。kind 归一为 'block'
        # （resolve_block 返回的 'environment'/'displaymath' 是源码分类，
        # payload 契约只认 'block'/'image'/'text'）。
        result = dict(result, kind='block')
        self._block_cache[key] = result
        max_entries = _BLOCK_CACHE_MAX_ENTRIES
        while len(self._block_cache) > max_entries:
            del self._block_cache[next(iter(self._block_cache))]
        self.block_selection = dict(result, page=page)
        self.view.drawing_area.queue_draw()
        return False

    def set_area_select_mode(self, enabled):
        '''开关 AI 框选工具；模式本身不持久化。'''
        enabled = bool(enabled)
        if self.area_select_mode == enabled:
            return
        self.area_select_mode = enabled
        if not enabled:
            # 显式退出工具时，未完成手势与已完成区域都不再保留。
            self.clear_area_selection()
        else:
            # 每次重新进入工具都从新框开始，但不主动破坏普通文字选区；
            # 真正按下并开始框选时再清理块吸附高亮。
            self.clear_area_selection()
        self.add_change_code('area_mode_changed')
        self.view.drawing_area.queue_draw()

    def begin_area_selection(self, doc_x, doc_y):
        '''在页面内按下：记录 0-based 页与未旋转 points 锚点。'''
        if not self.area_select_mode:
            return False
        hit = self.page_point_from_doc_offsets(doc_x, doc_y)
        if hit is None:
            return False
        page, x, y = hit
        self.clear_area_selection()
        self.clear_block_selection()
        self.area_drag = {
            'page': page,
            'anchor': (x, y),
            'current': (x, y),
            'display_anchor': (doc_x, doc_y),
            'display_head': (doc_x, doc_y),
        }
        self.view.drawing_area.queue_draw()
        return True

    def update_area_selection(self, doc_x, doc_y):
        '''更新当前页内终点；拖入页缝/页外时钳制回起始页。'''
        drag = self.area_drag
        if drag is None or self.layout is None:
            return False
        page = drag['page']
        page_top = self.layout.get_page_top(page)
        page_w = self.layout.get_page_width(page)
        page_h = self.layout.get_page_height(page)
        if page_top is None or page_w is None or page_h is None:
            return False
        margin = self.layout.get_horizontal_margin(self.view.get_viewport_width())
        local_x = min(max(doc_x - margin, 0.0), page_w)
        local_y = min(max(doc_y - page_top, 0.0), page_h)
        x, y = self._displayed_to_unrotated(local_x, local_y, self.layout, page)
        changed = drag['current'] != (x, y)
        drag['current'] = (x, y)
        drag['display_head'] = (margin + local_x, page_top + local_y)
        if changed:
            rect = annotation_geometry.clamp_rect_to_page(
                (*drag['anchor'], x, y), *self.page_sizes[page])
            if rect is not None:
                # 拖动中只做字形/图片命中，不重复提取整页文本；松开时再
                # 生成 focus 文本。命中盒让用户立刻看出哪些元素会被纳入。
                self.area_selection = self._compute_area_selection(
                    page, rect, extract_text=False)
            else:
                self.area_selection = None
            self.view.drawing_area.queue_draw()
        return changed

    def area_drag_display_rect(self):
        '''当前拖动框在页面局部 display CSS 坐标中的矩形（供绘制/测试）。'''
        drag = self.area_drag
        if drag is None:
            return None
        ax, ay = drag['display_anchor']
        hx, hy = drag['display_head']
        return (min(ax, hx), min(ay, hy), max(ax, hx), max(ay, hy))

    def finish_area_selection(self):
        '''松开并计算命中；原地小单击返回 None 且不结束工具模式。'''
        drag = self.area_drag
        if drag is None:
            return None
        ax, ay = drag['display_anchor']
        hx, hy = drag['display_head']
        is_click = abs(hx - ax) < 3 and abs(hy - ay) < 3
        page = drag['page']
        rect = None if is_click else annotation_geometry.clamp_rect_to_page(
            (*drag['anchor'], *drag['current']), *self.page_sizes[page])
        self.area_drag = None
        if rect is None:
            self.area_selection = None
            self.area_generation += 1
            self.view.drawing_area.queue_draw()
            return None
        self.area_selection = self._compute_area_selection(page, rect)
        self.area_generation += 1
        self.view.drawing_area.queue_draw()
        # 完成框选只更新区域，不退出持续工具模式。
        return self.area_selection

    def cancel_area_drag(self):
        if self.area_drag is None and self.area_selection is None:
            return
        # 拖动中的实时命中也存放在 area_selection，取消时一并丢弃。
        self.area_drag = None
        self.area_selection = None
        self.area_generation += 1
        self.view.drawing_area.queue_draw()

    def clear_area_selection(self):
        changed = self.area_drag is not None or self.area_selection is not None
        self.area_drag = None
        self.area_selection = None
        self.area_generation += 1
        if changed:
            self.view.drawing_area.queue_draw()

    def clear_completed_area(self, generation=None):
        '''清除已完成框；若期间画了新框（generation 已变）则不动。'''
        if generation is not None and generation != self.area_generation:
            return False
        if self.area_selection is None:
            return False
        self.area_selection = None
        self.area_generation += 1
        self.view.drawing_area.queue_draw()
        return True

    def clear_area_for_context_change(self):
        '''PDF、布局或旋转变化后，旧页坐标不能继续使用。'''
        self.clear_area_selection()

    def _get_area_image_rects(self, page):
        cached = self._area_image_rects_cache.get(page)
        if cached is not None:
            self._area_image_rects_cache[page] = self._area_image_rects_cache.pop(page)
            return cached
        try:
            poppler_page = self.poppler_document.get_page(page)
            rects = [(m.area.x1, m.area.y1, m.area.x2, m.area.y2)
                     for m in (poppler_page.get_image_mapping() or [])]
        except Exception:
            rects = []
        self._area_image_rects_cache[page] = rects
        max_pages = _AREA_IMAGE_RECTS_MAX_PAGES
        while len(self._area_image_rects_cache) > max_pages:
            del self._area_image_rects_cache[next(iter(self._area_image_rects_cache))]
        return rects

    def _compute_area_selection(self, page, rect, extract_text=True):
        '''按实质相交收集文字字形与图片，并保留首末实际命中盒。

        拖动时每帧都会调用：用缓存的文本行按 y 快速剔除无关行，再在
        行内做 x 预筛并内联 ``substantial_intersection`` 判定，避免每帧
        对整页数千字形逐个走 Python 几何函数调用与二次全页扫描。'''
        rect = annotation_geometry.normalize_rect(rect)
        sx1, sy1, sx2, sy2 = rect
        selection_w = sx2 - sx1
        selection_h = sy2 - sy1
        eps = annotation_geometry.FLOAT_EPSILON
        ratio = annotation_geometry.AREA_INTERSECTION_RATIO
        max_requirement = annotation_geometry.AREA_MAX_EDGE_REQUIREMENT
        min_selection_edge = min(selection_w, selection_h)

        # 同一行的连续字符合并为文本片段；跨行/跳词不把中间空白当成已选。
        line_groups = {}
        line_order = []
        glyphs = self._get_text_layout_glyphs(page) or []
        if glyphs:
            lines = self._get_text_layout_lines(page, glyphs)
            for line_index, (line_y1, line_y2, entries) in enumerate(lines):
                if line_y2 <= sy1 or line_y1 >= sy2:
                    continue
                selected = []
                for glyph_index, glyph in entries:
                    gx1, gy1, gx2, gy2 = glyph.x1, glyph.y1, glyph.x2, glyph.y2
                    if gx2 <= sx1 or gx1 >= sx2:
                        continue
                    ix1 = sx1 if sx1 >= gx1 else gx1
                    iy1 = sy1 if sy1 >= gy1 else gy1
                    ix2 = sx2 if sx2 <= gx2 else gx2
                    iy2 = sy2 if sy2 <= gy2 else gy2
                    intersection_w = ix2 - ix1
                    intersection_h = iy2 - iy1
                    if intersection_w <= eps or intersection_h <= eps:
                        continue
                    element_w = gx2 - gx1
                    element_h = gy2 - gy1
                    if min(min_selection_edge, element_w, element_h) <= eps:
                        continue
                    required_w = ratio * (selection_w if selection_w < element_w
                                          else element_w)
                    if required_w > max_requirement:
                        required_w = max_requirement
                    required_h = ratio * (selection_h if selection_h < element_h
                                          else element_h)
                    if required_h > max_requirement:
                        required_h = max_requirement
                    if (intersection_w + eps >= required_w
                            and intersection_h + eps >= required_h):
                        selected.append((glyph_index, glyph))
                if selected:
                    line_groups[line_index] = selected
                    line_order.append(line_index)

        image_hits = [image_rect for image_rect in self._get_area_image_rects(page)
                      if annotation_geometry.substantial_intersection(rect, image_rect)]
        def _image_intersection_area(image_rect):
            intersection = annotation_geometry.rect_intersection(rect, image_rect)
            if intersection is None:
                return 0.0
            return ((intersection[2] - intersection[0])
                    * (intersection[3] - intersection[1]))

        image_hits.sort(key=_image_intersection_area, reverse=True)

        line_rects = []
        text_parts = []
        first_text_rect = None
        last_text_rect = None
        poppler_page = None
        if extract_text and line_order:
            try:
                poppler_page = self.poppler_document.get_page(page)
            except Exception:
                poppler_page = None
        for line_index in line_order:
            entries = line_groups[line_index]
            # 相邻索引合成一个盒；不相邻的命中词分别保留，供映射取中心。
            runs = []
            run = [entries[0]]
            for entry in entries[1:]:
                if entry[0] == run[-1][0] + 1:
                    run.append(entry)
                else:
                    runs.append(run)
                    run = [entry]
            runs.append(run)
            line_texts = []
            for run in runs:
                boxes = [entry[1] for entry in run]
                run_rect = (min(g.x1 for g in boxes), min(g.y1 for g in boxes),
                            max(g.x2 for g in boxes), max(g.y2 for g in boxes))
                line_rects.append(run_rect)
                first_text_rect = first_text_rect or run_rect
                last_text_rect = run_rect
                text = ''
                if poppler_page is not None:
                    try:
                        line_rect = Poppler.Rectangle()
                        line_rect.x1, line_rect.y1, line_rect.x2, line_rect.y2 = run_rect
                        text = poppler_page.get_selected_text(
                            Poppler.SelectionStyle.GLYPH, line_rect) or ''
                    except Exception:
                        text = ''
                text = text.strip()
                if text:
                    line_texts.append(text)
            if line_texts:
                text_parts.append(' '.join(line_texts))

        return {
            'page': page,
            'rect': rect,
            'center': ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2),
            'line_rects': line_rects,
            'image_rects': image_hits,
            'first_text_rect': first_text_rect,
            'last_text_rect': last_text_rect,
            'text': '\n'.join(text_parts),
        }

    def get_area_draw_data(self):
        '''当前区域的绘制数据；尚未产生命中的首帧也画拖动外框。'''
        if self.area_selection is not None:
            return self.area_selection
        drag = self.area_drag
        if drag is None:
            return None
        rect = annotation_geometry.clamp_rect_to_page(
            (*drag['anchor'], *drag['current']), *self.page_sizes[drag['page']])
        if rect is None:
            return None
        return {'page': drag['page'], 'rect': rect,
                'line_rects': [], 'image_rects': []}

    def get_selection_payload(self):
        '''当前选择（区域、块、文字依次）的纯数据 payload。'''
        if self.area_selection is not None:
            selection = self.area_selection
            return {
                'kind': 'area',
                'page': selection['page'],
                'rect': tuple(selection['rect']),
                'center': tuple(selection['center']),
                'line_rects': list(selection.get('line_rects') or []),
                'image_rects': list(selection.get('image_rects') or []),
                'first_text_rect': selection.get('first_text_rect'),
                'last_text_rect': selection.get('last_text_rect'),
                'text': selection.get('text') or '',
            }
        if self.block_selection is not None:
            block = self.block_selection
            x1, y1, x2, y2 = block['rect']
            payload = {'kind': block['kind'], 'page': block['page'],
                       'rect': block['rect'], 'center': ((x1 + x2) / 2, (y1 + y2) / 2)}
            # 块吸附已解析出源码块时随 payload 携带，映射端免二次反查。
            for field in ('filename', 'start_line', 'end_line'):
                if block.get(field) is not None:
                    payload[field] = block[field]
            return payload
        if self.text_selection is not None and self.text_selection_rects:
            return {'kind': 'text', 'rects': dict(self.text_selection_rects),
                    'text': self.text_selection_text or ''}
        return None

    def _extract_selected_text(self):
        '''按页序拼接各页选中文本。poppler 的 get_selected_text 对换行
        与词间空格已做处理，页与页之间补换行。'''
        doc = self.poppler_document
        if doc is None:
            return ''
        parts = []
        for page in sorted(self.text_selection_rects):
            text = doc.get_page(page).get_selected_text(
                Poppler.SelectionStyle.GLYPH, self.text_selection_rects[page])
            if text:
                parts.append(text)
        return '\n'.join(parts)

    def _recompute_text_selection_regions(self):
        '''按当前框选矩形重算每页的高亮区域与 poppler 矩形。

        坐标约定（poppler 26.01 无头实验确认）：get_selected_region /
        get_selected_text 的输入矩形与输出区域都是 top-down（顶左原点），
        输出区域在 device 空间（points × scale）。get_text_layout 输出
        同为 top-down points。链接 API 的 y-up 约定与此不同，勿混用。

        画布 → 页面局部：先对每页显示盒（margin..margin+page_width ×
        page_top..page_top+page_heights[i]）求交，得到显示坐标的两个角，
        再逆旋转到未旋转 css 空间、除以 scale_factor 得 points。rotation
        均为 90° 的倍数，轴对齐矩形逆旋转后仍轴对齐，取角点 min/max 即可。

        regions 存的是经 _refine_selection_region 精修的浮点字形框
        （points，绘制时 presenter 乘 scale_factor）；rects 保留 poppler
        原始输入矩形供 get_selected_text 提取文本。'''
        previous_regions = self.text_selection_regions
        self.text_selection_regions = dict()
        self.text_selection_rects = dict()
        layout = self.layout
        doc = self.poppler_document
        if self.text_selection is None or layout is None or doc is None:
            page_cache = getattr(self, '_text_selection_page_cache', None)
            if page_cache is not None:
                page_cache.clear()
            return bool(previous_regions)
        ax, ay = self.text_selection['anchor']
        hx, hy = self.text_selection['head']
        x_min, x_max = min(ax, hx), max(ax, hx)
        y_min, y_max = min(ay, hy), max(ay, hy)
        if x_max - x_min < 2 and y_max - y_min < 2:
            # 原地点击（无拖动）：无选择内容。
            page_cache = getattr(self, '_text_selection_page_cache', None)
            if page_cache is not None:
                page_cache.clear()
            return bool(previous_regions)
        regions_changed = False
        window_width = self.view.content.width
        margin = layout.get_horizontal_margin(window_width)
        scale = layout.scale_factor
        first = max(0, layout.get_page_by_offset(y_min) - 1)
        last = min(max(0, layout.get_page_by_offset(y_max) - 1), doc.get_n_pages() - 1)
        page_cache = getattr(self, '_text_selection_page_cache', None)
        if page_cache is None:
            page_cache = {}
            self._text_selection_page_cache = page_cache
        for cached_page in list(page_cache):
            if cached_page < first or cached_page > last:
                del page_cache[cached_page]
        for page in range(first, last + 1):
            page_top = layout.get_page_top(page)
            page_h = layout.get_page_height(page)
            page_w = layout.get_page_width(page)
            if page_top is None or page_h is None or page_w is None:
                continue
            iy_min = max(y_min, page_top)
            iy_max = min(y_max, page_top + page_h)
            if iy_max - iy_min < 1:
                continue
            ix_min = max(x_min, margin)
            ix_max = min(x_max, margin + page_w)
            if ix_max - ix_min < 1:
                continue
            corners = ((ix_min - margin, iy_min - page_top),
                       (ix_max - margin, iy_max - page_top))
            points = [self._displayed_to_unrotated(dx, dy, layout, page)
                      for dx, dy in corners]
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            rect_x1, rect_y1 = min(xs), min(ys)
            rect_x2, rect_y2 = max(xs), max(ys)
            rect_key = (rect_x1, rect_y1, rect_x2, rect_y2)
            cached = page_cache.get(page)
            if cached is not None and cached[0] == rect_key:
                selected_rect, selected_regions = cached[1], cached[2]
                if selected_rect is not None:
                    self.text_selection_rects[page] = selected_rect
                    self.text_selection_regions[page] = selected_regions
                if previous_regions.get(page) != selected_regions:
                    regions_changed = True
                continue
            rect = Poppler.Rectangle()
            rect.x1, rect.y1 = rect_x1, rect_y1
            rect.x2, rect.y2 = rect_x2, rect_y2
            # rotation 传 0：矩形已换算到未旋转页面空间。
            poppler_page = doc.get_page(page)
            region = poppler_page.get_selected_region(scale, 0, rect)
            region_count = region.num_rectangles()
            region_key = tuple(
                (r.x, r.y, r.width, r.height)
                for r in (region.get_rectangle(i) for i in range(region_count)))
            selected_rect = rect if region_count > 0 else None
            selected_regions = None
            if region_count > 0:
                # 输入 rect 在同一字形内会随鼠标连续变化，但整数 Region 可能
                # 完全不变。此时只更新供文本提取使用的最新 rect，跳过字形
                # 筛选与墨迹扫描；高亮区域继续复用。
                if (cached is not None and len(cached) > 3
                        and cached[3] == region_key):
                    selected_regions = cached[2]
                else:
                    selected_regions = self._refine_selection_region(page, region, scale)
                self.text_selection_rects[page] = rect
                self.text_selection_regions[page] = selected_regions
            if previous_regions.get(page) != selected_regions:
                regions_changed = True
            page_cache[page] = (rect_key, selected_rect, selected_regions, region_key)
        # 同一批字形内移动时，Poppler 输入矩形与文本提取范围可能变化，
        # 但可见高亮不变；调用方据此跳过整页重绘。只比较页键与当前重算页，
        # 不对整本 PDF 的所有坐标做全量相等比较。
        return regions_changed or previous_regions.keys() != self.text_selection_regions.keys()

    def _refine_selection_region(self, page, region, scale):
        '''把 get_selected_region 的整数 Region 精修为浮点字形框列表。

        get_selected_region 返回 cairo.Region（整数 css 矩形，floor/ceil
        取整 + GLYPH 样式自带的行高填充），直接绘制时高亮与文字有 1~3px
        的错位。这里用 get_text_layout() 的浮点字形框（与 page.render
        同一套文本引擎，可精确对齐）重算：取中心落在 Region 矩形内的
        字形，返回它们的包围盒并集（points，top-down，浮点）。

        选择语义（哪些字形被选中）与文本提取（get_selected_text 用
        text_selection_rects）保持 poppler 原样，只改绘制的矩形。
        get_text_layout 不可用时回退为 Region 整数矩形（仍可用，只是
        恢复原 ~1px 取整误差）。'''
        glyphs = self._get_text_layout_glyphs(page)
        if glyphs is None:
            fallback = []
            for i in range(region.num_rectangles()):
                r = region.get_rectangle(i)
                fallback.append((r.x / scale, r.y / scale,
                                 (r.x + r.width) / scale, (r.y + r.height) / scale))
            return fallback
        lines = self._get_text_layout_lines(page, glyphs)
        refined = []
        for i in range(region.num_rectangles()):
            r = region.get_rectangle(i)
            x1, y1 = r.x / scale, r.y / scale
            x2, y2 = (r.x + r.width) / scale, (r.y + r.height) / scale
            matches = []
            for line_y1, line_y2, entries in lines:
                # 行级粗筛；最终仍逐字形判断中心，保证与全页扫描同语义。
                if line_y2 < y1 or line_y1 > y2:
                    continue
                for glyph_index, g in entries:
                    cx = (g.x1 + g.x2) / 2.0
                    cy = (g.y1 + g.y2) / 2.0
                    if x1 <= cx <= x2 and y1 <= cy <= y2:
                        matches.append((glyph_index, (g.x1, g.y1, g.x2, g.y2)))
            # 原实现按 Region → 全页字形顺序追加；跨行时按原索引恢复顺序。
            matches.sort(key=lambda item: item[0])
            refined.extend(box for glyph_index, box in matches)
        return self._tighten_selection_boxes(page, glyphs, refined)

    def _get_text_layout_lines(self, page, glyphs):
        '''把整页字形按原顺序分成同高度的文本行，供选区按 y 范围定位。'''
        cache = getattr(self, '_text_layout_line_cache', None)
        if cache is None:
            cache = {}
            self._text_layout_line_cache = cache
        cached = cache.get(page)
        if cached is not None and cached[0] is glyphs:
            # dict 同时充当 LRU：命中页移到末尾，避免跨页选择时一直保留
            # 最早访问的整页字形行索引。
            del cache[page]
            cache[page] = cached
            return cached[1]
        groups = {}
        order = []
        for glyph_index, g in enumerate(glyphs):
            key = (round(g.y1, 1), round(g.y2, 1))
            entries = groups.get(key)
            if entries is None:
                entries = []
                groups[key] = entries
                order.append(key)
            entries.append((glyph_index, g))
        lines = []
        for key in order:
            entries = groups[key]
            line_y1 = min(g.y1 for glyph_index, g in entries)
            line_y2 = max(g.y2 for glyph_index, g in entries)
            lines.append((line_y1, line_y2, entries))
        cache[page] = (glyphs, lines)
        max_pages = _TEXT_LAYOUT_MAX_PAGES
        while len(cache) > max_pages:
            del cache[next(iter(cache))]
        return lines

    def _tighten_selection_boxes(self, page, glyphs, boxes):
        '''把选中字形框按行收缩到实际渲染墨迹的垂直范围（只缩不扩）。

        get_text_layout 的字形框是行高盒（ascent+descent，整行同高）：
        选中内容无降部字母（p/g/j/y/q 等）时底边比墨迹低 ~2pt，高亮条
        看起来偏下；含降部时又对齐——这就是「偶尔对不齐」的来源。
        这里用页面栅格的逐列墨迹轮廓求选中区域的真实墨迹上下缘，
        同一字形行（y 范围相同）统一收缩，空格与字母保持同高。

        只缩不扩：墨迹超出字形框的情形（大括号/上标）维持原框，
        避免把相邻行的墨迹误并入；扫描严格限在字形行 y 范围内，
        行间隙很小（实测 ~1pt）也不会越界。无墨迹（空格）或测量
        失败时保留原框。'''
        if not boxes:
            return boxes
        groups = dict()
        for b in boxes:
            key = (round(b[1], 1), round(b[3], 1))
            groups.setdefault(key, []).append(b)
        result = []
        for group in groups.values():
            y1 = min(b[1] for b in group)
            y2 = max(b[3] for b in group)
            profiles = self._get_line_ink_profiles(page, glyphs, y1, y2)
            if profiles is None:
                result.extend(group)
                continue
            px1, tops, bottoms = profiles
            s = _TEXT_INK_SCALE
            box_cache = getattr(self, '_text_ink_box_cache', None)
            if box_cache is None:
                box_cache = {}
                self._text_ink_box_cache = box_cache
            ink_top = ink_bot = None
            for b in group:
                cache_key = (page, b)
                if cache_key in box_cache:
                    box_top, box_bottom = box_cache[cache_key]
                else:
                    c1 = max(0, int(math.floor(b[0] * s)) - px1)
                    c2 = min(len(tops), int(math.ceil(b[2] * s)) - px1)
                    box_top = box_bottom = None
                    for i in range(c1, c2):
                        t = tops[i]
                        if t is not None:
                            box_top = t if box_top is None else min(box_top, t)
                            bt = bottoms[i]
                            box_bottom = bt if box_bottom is None else max(box_bottom, bt)
                    box_cache[cache_key] = (box_top, box_bottom)
                    while len(box_cache) > _TEXT_INK_BOX_MAX_ENTRIES:
                        oldest = next(iter(box_cache))
                        del box_cache[oldest]
                if box_top is not None:
                    ink_top = box_top if ink_top is None else min(ink_top, box_top)
                    ink_bot = box_bottom if ink_bot is None else max(ink_bot, box_bottom)
            if ink_top is None:
                result.extend(group)
                continue
            ny1 = max(y1, ink_top)
            ny2 = min(y2, ink_bot)
            if ny2 - ny1 < 0.5:
                # 收缩后过矮（测量异常）：保留原框。
                result.extend(group)
                continue
            result.extend((b[0], ny1, b[2], ny2) for b in group)
        return result

    def _get_line_ink_profiles(self, page, glyphs, y1, y2):
        '''字形行 (y1, y2) 的逐列墨迹轮廓（points，top-down）。

        返回 (px1, tops, bottoms)：tops[i]/bottoms[i] 为第 px1+i 像素列
        在行 y 范围内最上/最下墨迹像素的上/下缘（points），无墨迹为
        None。x 跨度取整页同 y 范围字形的并集（拖动中稳定，缓存友好）。
        测量失败返回 None。'''
        key = (page, round(y1, 1), round(y2, 1))
        if key in self._text_ink_profile_cache:
            # None 也是“测量失败”的有效缓存，必须按 key 而非真值命中。
            cached = self._text_ink_profile_cache.pop(key)
            self._text_ink_profile_cache[key] = cached
            profile_pages = getattr(self, '_text_ink_profile_pages', None)
            if profile_pages is not None and page in profile_pages:
                profile_pages[page] = profile_pages.pop(page)
            return cached
        profiles = None
        raster = self._get_selection_raster(page)
        if raster is not None:
            data, stride, width, height = raster
            s = _TEXT_INK_SCALE
            gx1 = gx2 = None
            ky1, ky2 = key[1], key[2]
            for line_y1, line_y2, entries in self._get_text_layout_lines(page, glyphs):
                first_glyph = entries[0][1]
                line_key = (round(first_glyph.y1, 1), round(first_glyph.y2, 1))
                if line_key == (ky1, ky2):
                    for glyph_index, g in entries:
                        gx1 = g.x1 if gx1 is None else min(gx1, g.x1)
                        gx2 = g.x2 if gx2 is None else max(gx2, g.x2)
                    break
            if gx1 is not None:
                px1 = max(0, int(math.floor(gx1 * s)))
                px2 = min(width, int(math.ceil(gx2 * s)))
                py1 = max(0, int(math.floor(y1 * s)))
                py2 = min(height, int(math.ceil(y2 * s)))
                if px2 > px1 and py2 > py1:
                    n = px2 - px1
                    # 每行只做一次向量化扫描，避免对整行每个像素执行 Python
                    # 切片与循环。ARGB32 在小端机器上的前三通道为 B/G/R，
                    # 与原实现读取的 b/g/r 一致；alpha 不参与墨迹判断。
                    pixels = np.ndarray(
                        shape=(height, width, 4), dtype=np.uint8, buffer=data,
                        strides=(stride, 4, 1))
                    ink = np.any(pixels[py1:py2, px1:px2, :3] < _TEXT_INK_THRESHOLD,
                                 axis=2)
                    has_ink = ink.any(axis=0)
                    first_ink = ink.argmax(axis=0)
                    last_ink_from_bottom = ink[::-1].argmax(axis=0)
                    tops = [None] * n
                    bottoms = [None] * n
                    for i in range(n):
                        if has_ink[i]:
                            tops[i] = (py1 + int(first_ink[i])) / s
                            bottoms[i] = (py2 - int(last_ink_from_bottom[i])) / s
                    profiles = (px1, tops, bottoms)
        self._text_ink_profile_cache[key] = profiles
        profile_pages = getattr(self, '_text_ink_profile_pages', None)
        if profile_pages is None:
            profile_pages = dict()
            self._text_ink_profile_pages = profile_pages
        profile_pages.pop(page, None)
        profile_pages[page] = None
        max_pages = _TEXT_INK_PROFILE_MAX_PAGES
        while len(profile_pages) > max_pages:
            oldest_page = next(iter(profile_pages))
            del profile_pages[oldest_page]
            for profile_key in [item for item in self._text_ink_profile_cache
                                if item[0] == oldest_page]:
                del self._text_ink_profile_cache[profile_key]
        return profiles

    def _get_selection_raster(self, page):
        '''白底未旋转页面栅格（_TEXT_INK_SCALE 倍），供墨迹测量。

        返回 (data, stride, width, height)；渲染失败返回 None。只缓存
        最近 _TEXT_INK_RASTER_MAX_PAGES 页（每页约 8MB），超出时淘汰
        最早的一页；profile 缓存不受影响（已建好的轮廓无需栅格）。'''
        if page in self._text_ink_raster_cache:
            return self._text_ink_raster_cache[page]
        raster = None
        try:
            poppler_page = self.poppler_document.get_page(page)
            pw, ph = poppler_page.get_size()
            s = _TEXT_INK_SCALE
            fit = fit_raster_size(pw, ph, s, SELECTION_MAX_RASTER_BYTES)
            if fit is None or fit[3]:
                raise ValueError('selection raster exceeds memory budget')
            width, height, effective_scale, _clamped = fit
            surface = cairo.ImageSurface(cairo.Format.ARGB32, width, height)
            ctx = cairo.Context(surface)
            ctx.scale(effective_scale, effective_scale)
            ctx.set_source_rgb(1, 1, 1)
            ctx.paint()
            poppler_page.render(ctx)
            surface.flush()
            raster = (surface.get_data(), surface.get_stride(),
                      surface.get_width(), surface.get_height())
        except Exception:
            raster = None
        self._text_ink_raster_cache[page] = raster
        while len(self._text_ink_raster_cache) > _TEXT_INK_RASTER_MAX_PAGES:
            oldest = next(iter(self._text_ink_raster_cache))
            del self._text_ink_raster_cache[oldest]
        return raster

    def _get_text_layout_glyphs(self, page):
        '''取（带缓存的）整页字形浮点矩形列表，失败返回 None。

        本机 poppler（26.x）无头实验确认 get_text_layout 返回 top-down
        points（页顶左原点，y 向下），与 get_selected_region 的输出
        约定一致。'''
        if page in self._text_layout_cache:
            glyphs = self._text_layout_cache.pop(page)
            self._text_layout_cache[page] = glyphs
            return glyphs
        try:
            ok, glyphs = self.poppler_document.get_page(page).get_text_layout()
            if not ok:
                glyphs = None
        except Exception:
            glyphs = None
        self._text_layout_cache[page] = glyphs
        max_pages = _TEXT_LAYOUT_MAX_PAGES
        while len(self._text_layout_cache) > max_pages:
            del self._text_layout_cache[next(iter(self._text_layout_cache))]
        return glyphs

    def _displayed_to_unrotated(self, dx, dy, layout, page):
        '''页面局部显示坐标（css, y-down）→ 未旋转页面坐标（PDF points）。'''
        if page < 0 or page >= len(self.page_sizes):
            return dx / layout.scale_factor, dy / layout.scale_factor
        return annotation_geometry.page_local_to_original_point(
            (dx, dy), self.page_sizes[page], layout.rotation, layout.scale_factor)

    def get_pdf_date(self):
        if self.pdf_filename != None:
            try:
                return os.path.getmtime(self.pdf_filename)
            except OSError:
                # the file may have been removed after a failed build;
                # the in-memory document (if any) is kept for display.
                return None
        else:
            return None

    def notify_page_hashes(self, hashes):
        '''viewer WS 送来 watch 最新构建的页 hash 表（主线程）。

        只寄存 pending，**load_pdf 成功换版本时才提交**——提交时机与"内存
        Poppler 文档换装"严格同点，表与文档的世代配对才有硬保证：

        * 纹理的内容→标签诚实：入队取标签时，committed 表正是本世代文档
          所来自的那次 settled（watch 先写盘、后发 settled，settled 的 WS
          投递几乎总是先于 builder 子进程返回→结果上主线程）；
        * 续命判定只在"版本不同"的旧纹理上做：标签表与当前表都是各自
          世代的真表，相等 ⇔ 页内容跨两代构建相同 ⇒ 旧纹理画的就是新内容。

        残余竞态：settled(k) 的 WS 投递晚于第 k 轮 wait 返回（本机 ws 一帧
        vs 子进程退出+线程 hop，几乎不可能）时表会落后一轮，纹理标签随之
        落后。要造成可见错误还需页内容在相邻两代里 A→B→A 回环（150ms 一
        个构建节拍），且该页内容再变时自然打破链条。synctex 影子 gz 的失
        效窗口以秒计，本方案的最坏陈旧面积远小于现状。

        diff 视图（覆盖加载的 JOB-diff PDF）只清不提交：pending 留着，落回
        正式 PDF 的 load_pdf 会用最新表提交。

        mtime 守卫：收表时记下正式 PDF 的 mtime，提交前核对——期间 PDF 又
        被构建改写（表落后一轮）就作废不提交。watch 写盘在 settled 之前，正
        常流"收表 → 消费构建结果 → load_pdf"看到同一 mtime；连续快速编辑下
        轮次错开在这里被拦下，代价只是这一轮不用页级续命。
        '''
        self._pending_page_hashes = list(hashes) if hashes else None
        try:
            self._pending_hashes_mtime = (os.path.getmtime(self.pdf_filename)
                                          if self.pdf_filename else None)
        except OSError:
            self._pending_hashes_mtime = None

    def clear_page_hash_context(self):
        '''引擎离开 PhiTeX live（或 watch 停掉）时调用：表与 pending 一起清，
        渲染缓存退回"按版本整体失效"。'''
        self.page_content_hashes = None
        self._pending_page_hashes = None
        self._pending_hashes_mtime = None

    def load_pdf(self, external_reload=False, display_path=None):
        '''加载 PDF 到预览。

        display_path 非空时以"覆盖显示"加载该文件（diff PDF 视图）：替换
        poppler_document 与页面几何，但**不碰** pdf_filename、外部 PDF 监控
        和构建状态——构建管道对预览正在看什么保持无感知，监视器继续守着
        正式 PDF 的路径。
        '''
        # 新的加载尝试取代排队中的失败重试（本次调用可能就来自它）。
        self._cancel_pdf_load_retry()
        is_override = display_path is not None
        display_target = display_path if display_path is not None else self.pdf_filename
        new_document = None
        # 重建前的页面几何，用于判断能否沿用现有 layout（见下方说明）。
        page_sizes_before = self.page_sizes
        if display_target is not None:
            try:
                new_document = Poppler.Document.new_from_file(GLib.filename_to_uri(display_target))
            except Exception:
                new_document = None

        # 先完整读取并校验新文档，再改动当前预览。Poppler 可能接受零页或
        # 页面尺寸异常的文档；先替换 self.poppler_document 再读首页会把旧
        # 文档和旧几何一起丢掉，失败构建就可能把预览变成空白。
        new_page_sizes = None
        new_vertical_margin = None
        if new_document is not None:
            try:
                page_count = new_document.get_n_pages()
                if page_count <= 0:
                    raise ValueError('PDF has no pages')
                new_page_sizes = []
                for page_number in range(page_count):
                    page = new_document.get_page(page_number)
                    size = page.get_size()
                    width = float(size.width)
                    height = float(size.height)
                    if not valid_page_size(width, height):
                        raise ValueError('PDF page has invalid dimensions')
                    new_page_sizes.append((width, height))
                # diff 视图（覆盖加载）在几何与上一版一致时沿用缓存的文字
                # 边距：_calculate_vertical_margin 需要对最多 10 页做全文
                # 字符布局解析（实测大文档可达 ~100ms），而 PhiTeX 实时编
                # 辑下每次 compare 都会重载 diff PDF。几何没变、正文边距
                # 基本不会跳变，省掉这轮主线程阻塞；首次加载/页数页面尺寸
                # 变化仍重新计算。正式 PDF 非覆盖路径保持原行为。
                if (is_override
                        and page_sizes_before == new_page_sizes
                        and isinstance(getattr(self, 'vertical_margin', None),
                                       (int, float))):
                    new_vertical_margin = self.vertical_margin
                else:
                    new_vertical_margin = self._calculate_vertical_margin(
                        new_document, new_page_sizes)
            except Exception:
                # 旧文档、旧 page_sizes、旧 layout 与渲染缓存均保持不动，
                # 由下方分支报告加载失败并继续显示上一次成功的 PDF。
                new_document = None
                new_page_sizes = None
                new_vertical_margin = None

        if new_document != None:
            # a new PDF was loaded successfully -- replace the old one.
            self.poppler_document = new_document
            # 新内存文档 → 递增版本号，使渲染缓存整体失效重建。
            self.pdf_version += 1
            if not is_override:
                formal_version = getattr(self, 'formal_pdf_version', None)
                if not isinstance(formal_version, int):
                    formal_version = (self.pdf_version - 1
                                      if isinstance(self.pdf_version, int) else 0)
                self.formal_pdf_version = formal_version + 1
            # 页内容 hash 表与版本**成对换装**（延迟提交）：watch 写盘在前、
            # settled 推表在后，所以进入本次 load 时 pending 里最后的表就是
            # 即将读入的这份磁盘 PDF 的表——表与文档天然配对。表没赶上
            # （pending 为 None）就换 None，渲染缓存退化为按版本整体失效。
            # diff 视图（覆盖加载）显示的是 JOB-diff 旁路构建，hash 表属于
            # 正式 PDF，一律清空防串。
            if is_override:
                self.page_content_hashes = None
                self._pending_page_hashes = None
            else:
                self.page_content_hashes = self._pending_page_hashes
                if self.page_content_hashes is not None:
                    try:
                        current_mtime = (os.path.getmtime(display_target)
                                         if display_target else None)
                    except OSError:
                        current_mtime = None
                    if current_mtime != self._pending_hashes_mtime:
                        # 收表之后 PDF 又被写过：表不是这份文档的构建的。
                        self.page_content_hashes = None
            self._pending_page_hashes = None
            self._pending_hashes_mtime = None
            # 字形框缓存绑定旧文档，必须一并清空。
            self._text_layout_cache = dict()
            self._text_layout_line_cache = dict()
            self._text_ink_raster_cache = dict()
            self._text_ink_profile_cache = dict()
            self._text_ink_profile_pages = dict()
            self._text_ink_box_cache = dict()
            self._text_selection_page_cache = dict()
            self._diff_pdf_lines_cache = None
            self._block_cache = dict()
            self.block_selection = None
            self._area_image_rects_cache = dict()
            self.clear_area_for_context_change()
            self.page_sizes = new_page_sizes
            self.page_width, self.page_height = self.page_sizes[0]
            self.page_heights = [height for width, height in self.page_sizes]
            self.vertical_margin = new_vertical_margin
            # layout 只在几何真的变了时才作废。增量重编译（PhiTeX 一次编辑后
            # 页数与页面尺寸不变）是常态，原先每次构建都置 None：draw 见
            # layout is None 会"建完布局就直接返回、这一帧什么都不画"，于是每
            # 次编译预览区都闪一下白——构建慢时隔一两秒看不出来，构建只要十几
            # 毫秒时就是持续闪烁。保留旧 layout 对象同时也保住了滚动位置。
            if self.layout is not None and page_sizes_before != self.page_sizes:
                # 几何真的变了：先记下当前视野锚点（页号 + 页内比例），新布局
                # 建好后再还原。若只保留绝对像素偏移，增删页/改纸张后画面会
                # 落在完全不同的内容上，看起来像预览"自己滚了一下"。
                self._pending_view_anchor = self.layout.get_viewport_anchor(
                    self.view.content.scrolling_offset_y)
                self.layout = None
            elif self.layout is not None:
                # 几何没变，layout 与滚动位置都仍然有效；丢弃可能过期的锚点。
                self._pending_view_anchor = None
            # 新 PDF 的页码 / 几何与旧选择不再对应，清除选择。
            self.clear_text_selection()
            # 查找命中高亮也属于旧 PDF 的几何，换文档后清掉避免错位残留。
            self._search_query = ''
            self._search_page = 0
            self._search_current_index = None
            self.search_current_rectangle = None
            if getattr(self, 'search_rectangles', None):
                self.search_rectangles = list()
                if self.layout is not None and hasattr(self, 'layouter'):
                    self.layouter.update_search_rectangles(self.layout)
                view = getattr(self, 'view', None)
                if view is not None:
                    view.drawing_area.queue_draw()
            # Only a successfully opened Poppler document is accepted as the
            # current disk version. This also suppresses monitor events caused
            # by NeoSetzer's own successful builds.
            # 覆盖显示（diff PDF）不进这套 tracker/monitor 协调：监视器必须
            # 继续守着正式 PDF 的路径，diff PDF 只是一张"借来展示"的页面。
            if not is_override:
                self._external_pdf_tracker.set_pdf_filename(self.pdf_filename)
                self._external_pdf_tracker.accept_current_file()
                self._ensure_external_pdf_monitor()
                self._set_external_pdf_state(ExternalPdfState.CURRENT)
                _pdf_monitor_debug('load ok; accepted={} target={}'.format(
                    self._external_pdf_tracker._accepted_signature, display_target))
                # 只有新文档已通过校验并完整提交，才能解除构建失败标记。
                if self.pdf_is_stale:
                    self.set_pdf_is_stale(False)
            self.add_change_code('pdf_changed')
            self.add_change_code('layout_changed')
            return True
        elif is_override:
            # diff PDF 打不开（被清理/损坏）：留在当前显示，只发状态码让
            # 横幅端处理。绝不能走下面的 reset_pdf_data——那会把正式 PDF 的
            # 状态整个清掉。
            self.add_change_code('diff_view_load_failed')
            return False
        elif self.poppler_document == None:
            # nothing new and nothing old to fall back on -- show the
            # blank slate.
            self.reset_pdf_data()
        else:
            # the new PDF could not be loaded (e.g. it is still being
            # written or the build failed). Keep showing the previously
            # rendered PDF so the preview does not flicker to blank.
            # 不再静默：通知上层显示 toast + 错误图标，让用户知道构建
            # 实际失败而非误以为成功。
            if external_reload:
                self._set_external_pdf_state(self._external_pdf_tracker.record_reload_failure())
            elif self._schedule_pdf_load_retry():
                # 本轮构建刚写出的 PDF 首次打不开：Poppler/IO 偶发失败占多数，
                # 先静默重试一次，别急着弹失败提示或让监视器报“外部变更”。
                return False
            else:
                _pdf_monitor_debug('load failed (not override); target={} disk={}'.format(
                    display_target, self._external_pdf_tracker.get_signature()))
                # 构建器认为有候选 PDF、但 Poppler 拒绝加载时，也要让面板
                # 保持“正在显示上一次成功 PDF”的提示。
                if self.pdf_filename is not None:
                    self.set_pdf_is_stale(True)
                self.add_change_code('pdf_load_failed')
        return False

    def reset_pdf_data(self):
        self._stop_external_pdf_monitor()
        self._cancel_pdf_load_retry()
        self._pdf_load_retry_armed = False
        self._external_pdf_tracker.clear()
        self._set_external_pdf_state(ExternalPdfState.CURRENT)
        self.pdf_filename = None
        self.poppler_document = None
        self.pdf_version += 1
        formal_version = getattr(self, 'formal_pdf_version', None)
        if not isinstance(formal_version, int):
            formal_version = (self.pdf_version - 1
                              if isinstance(self.pdf_version, int) else 0)
        self.formal_pdf_version = formal_version + 1
        self.page_content_hashes = None
        self._pending_page_hashes = None
        self._pending_hashes_mtime = None
        self.page_width = None
        self.page_height = None
        self.page_sizes = []
        self.page_heights = None
        self.layout = None
        self._pending_view_anchor = None
        # 与成功 load_pdf 一样，所有绑定旧 Poppler 文档的分析结果都要释放；
        # reset 后不会走 load_pdf 的成功分支，不能等下次打开 PDF 才清理。
        self._text_layout_cache = dict()
        self._text_layout_line_cache = dict()
        self._text_ink_raster_cache = dict()
        self._text_ink_profile_cache = dict()
        self._text_ink_profile_pages = dict()
        self._text_ink_box_cache = dict()
        self._diff_pdf_lines_cache = None
        self._block_cache = dict()
        self._area_image_rects_cache = dict()
        self._text_selection_page_cache = dict()
        self.clear_text_selection()
        self._search_query = ''
        self._search_page = 0
        self._search_current_index = None
        self.search_rectangles = list()
        self.search_current_rectangle = None
        if self.pdf_is_stale:
            self.set_pdf_is_stale(False)
        # PDF 没了，diff 结果与其视图一并作废。
        self.diff_result = None
        self.showing_diff_pdf = False
        self.diff_rectangles = list()
        self.diff_change_index = None
        self._pending_diff_jump = False
        self.add_change_code('pdf_changed')
        self.add_change_code('layout_changed')
        self.add_change_code('diff_state_changed')

    def get_page_height(self, page):
        '''第 page 页的 PDF（未旋转）高，0-based。无数据或越界返回 self.page_height
        （首页值，保留旧 API 行为）。'''
        if self.page_heights is None or page < 0 or page >= len(self.page_heights):
            return self.page_height
        return self.page_heights[page]

    def setup_layout_and_zoom_levels(self):
        self.layout = self.layouter.create_layout()
        # 必须在布局建立之后才更新动态缩放级别：fit_to_text_width 等模式依赖
        # 布局（页面尺寸、vertical_margin）与视口宽度来推导级别并居中。若在
        # create_layout 之前调用，会因 layout 为 None 而提前返回，导致恢复的
        # 缩放模式（及文字水平居中）无法生效。
        self.zoom_manager.update_dynamic_zoom_levels()
        # 兜底：仅当 update_dynamic 之后级别仍为空（极端情况，如视口宽度 < 300
        # 导致其提前返回）才退回 fit_to_width。必须放在 update_dynamic 之后，
        # 否则会先用默认值把 update_document 从磁盘恢复的 fit_to_text_width
        # 等模式覆盖掉（恢复时只设了 zoom_mode、未设 zoom_level，会被误判成
        # “尚未设置过缩放”而强制 reset 成 fit_to_width）。
        if self.zoom_manager.get_zoom_level() == None:
            # 仅当 update_dynamic 因极端情况（如首帧视口宽度 < 300 提前返回）
            # 仍未确定级别时，设一个安全默认级别；注意保留 zoom_mode，不要调用
            # set_zoom_fit_to_width()（它会把已恢复的 fit_to_text_width 等模式
            # 覆盖成 fit_to_width）。视口宽度就绪后 on_size_change 会按 zoom_mode 重算。
            self.zoom_manager.set_zoom_level(1.0)
        # 进入 diff 视图时布局尚未建好而挂起的定位，现在补上。
        self._apply_pending_diff_jump()
        # 几何变化重建布局后，把视野按旧锚点还原。
        self._apply_pending_view_anchor()
        if self.showing_diff_pdf:
            # 视野还原（或补跳）后，把导航下标同步到离视口最近的改动。
            self._sync_diff_index_to_viewport()
        self.add_change_code('layout_changed')

    def update_vertical_margin(self):
        if self.poppler_document is None or not self.page_sizes:
            return
        self.vertical_margin = self._calculate_vertical_margin(
            self.poppler_document, self.page_sizes)

    def _calculate_vertical_margin(self, document, page_sizes):
        '''在提交新文档前计算文字边距；单页文本解析失败不影响整份 PDF。'''
        # 均匀采样最多 10 页（含首页/末页），取每页最小 x1 的中位数作为
        # 垂直边距。原实现仅扫前 3 页取全局最小值——若前 3 页是标题页/目录页
        # （边距与正文不同，如全宽标题或居中文字），边距会被错误计算。
        # 中位数对异常页更鲁棒：单个标题页的偏小/偏大 x1 不会左右结果。
        n_pages = len(page_sizes)
        if n_pages == 0:
            return page_sizes[0][0] - 20 if page_sizes else 0

        max_samples = 10
        if n_pages <= max_samples:
            page_indices = range(n_pages)
        else:
            # 均匀采样：含首页(index 0)和末页(index n-1)
            page_indices = [int(i * (n_pages - 1) / (max_samples - 1)) for i in range(max_samples)]

        per_page_mins = []
        for page_number in page_indices:
            page_width = page_sizes[page_number][0]
            try:
                page = document.get_page(page_number)
                layout = page.get_text_layout()
                page_min = page_width
                for rect in layout[1]:
                    if rect.x1 < page_min:
                        page_min = rect.x1
                # 仅收集有文本的页面（page_min 被更新过），跳过空白页
                if page_min < page_width:
                    per_page_mins.append(page_min)
            except Exception:
                # 文字边距只是居中/文字宽度 fit 的辅助信息。坏页或 Poppler
                # 文本布局异常不应让一份本来可显示的 PDF 被判定为加载失败。
                continue

        if len(per_page_mins) > 0:
            per_page_mins.sort()
            # 中位数：偶数个时取下中位数（margin 精度到 pt 级，两中值差异可忽略）
            current_min = per_page_mins[(len(per_page_mins) - 1) // 2]
        else:
            current_min = page_sizes[0][0]
        return current_min - 20

    def scroll_to_position(self, x, y):
        if self.layout == None: return

        self.view.content.scroll_to_position([x, y])
        self.remember_single_page_offset(y)

    # --- Single page view ------------------------------------------------------

    def set_single_page(self, single_page):
        single_page = bool(single_page)
        if single_page == self.single_page:
            return
        self.single_page = single_page
        self.zoom_manager.rebuild_layout()
        self.view.drawing_area.queue_draw()

    def remember_single_page_offset(self, offset=None):
        '''Note the current offset, unless GTK is still resizing the view.'''
        layout = self.layout
        if layout is None or not layout.is_single_page():
            return
        adjustment = self.view.content.adjustment_y
        if abs(adjustment.get_page_size() - layout.viewport_height) <= 0.5:
            layout.settled_offset = adjustment.get_value()
        elif offset is not None:
            layout.settled_offset = layout.confine_offset(max(offset, 0))

    def keep_single_page(self, previous_layout):
        '''Stay on the same page after the layout was rebuilt.

        Only needed when the single page view is on or was just switched; the
        continuous view restores its position in the callers.'''
        layout = self.layout
        if layout is None or previous_layout is None:
            return
        if not layout.is_single_page() and not previous_layout.is_single_page():
            return
        content = self.view.content
        offset = previous_layout.settled_offset
        if offset is None:
            offset = content.scrolling_offset_y
        if previous_layout.is_single_page():
            page = previous_layout.get_page_by_offset(offset) - 1
        else:
            # Several pages may be visible: keep the one in the middle.
            page = previous_layout.get_page_by_offset(offset + content.height / 2) - 1
        page_top = previous_layout.get_page_top(page)
        if page_top is None:
            return
        ratio = (offset - page_top) / max(previous_layout.get_page_height(page), 1)
        if layout.is_single_page() != previous_layout.is_single_page():
            # Free space above a centered page means nothing in the other view.
            ratio = max(ratio, 0)
        y = layout.get_offset_for_anchor(page, ratio)
        if not layout.is_single_page():
            # Rounded down, the offset could belong to the page before.
            y += 1
        layout.settled_offset = y if layout.is_single_page() else None
        content.adjustment_y.set_upper(
            max(layout.canvas_height, content.adjustment_y.get_upper()))
        content.scroll_to_position([content.scrolling_offset_x, y])

    def get_zoomed_offset(self, previous_layout, offset, focus_y, default):
        '''Offset that keeps the point at viewport height focus_y in place.

        Returns default in the continuous view.'''
        layout = self.layout
        if (layout is None or previous_layout is None
                or not layout.is_single_page()
                or not previous_layout.is_single_page()):
            return default
        focus_y = focus_y or 0
        page = previous_layout.get_page_by_offset(offset) - 1
        factor = layout.scale_factor / previous_layout.scale_factor
        y = (layout.get_page_top(page) - focus_y
             + factor * (offset + focus_y - previous_layout.get_page_top(page)))
        return layout.confine_to_page(page, y)

    def scroll_dest_on_screen(self, dest):
        if self.layout == None: return
        if dest == None: return

        # Poppler.Dest.page_num 是 1-based（poppler-glib 在 find_dest 与
        # action.goto_dest.dest 上都做了 +1，用 pdftotext 页码交叉验证过），
        # 而本类与 layout 的页面 API 全是 0-based。不减 1 会把目标页当成
        # 下一页跳（末页链接则因越界直接不动作）。
        page_number = dest.page_num - 1
        content = self.view.content
        if self.rotation == 0:
            left = dest.left * self.layout.scale_factor
            top = dest.top * self.layout.scale_factor
            # width 原代码未定义直接使用，导致 NameError 崩溃。
            # Poppler.Dest 有 right/left 属性，但 XYZ 型链接目标通常只设
            # left/top，right 默认 0。用 max(right-left, 0) 安全取宽。
            width = max((dest.right - dest.left) * self.layout.scale_factor, 0)
            x = max(min(left, content.scrolling_offset_x), left + width - content.width + 18)
            # per-page 几何：y = 页顶 + 页面内 top-down 偏移。dest.top 是
            # PDF y-up（自页底向上量），页面内偏移 = page_height_px - top。
            # 旧等高公式 (h + gap) * page_num_1based - top - gap + padding
            # 展开后正是 page_top + (h - top)，per-page 改写不得再补 gap 项。
            page_top = self.layout.get_page_top(page_number)
            page_h_px = self.layout.get_page_height(page_number)
            if page_top is None or page_h_px is None:
                return
            y = self.layout.confine_to_page(page_number, page_top + (page_h_px - top))
            self.view.content.scroll_to_position([x, y])
        else:
            # dest coords are PDF (y-up). Convert the target to displayed canvas
            # coordinates via the rotation transform, then scroll there.
            page_h_pdf = self.get_page_height(page_number)
            top_down_top = page_h_pdf - dest.top
            pos = self.original_to_canvas(page_number, dest.left, top_down_top)
            if pos is None: return
            x_canvas, y_canvas = pos
            pos_r = self.original_to_canvas(page_number, dest.right, page_h_pdf - dest.bottom)
            width = max(abs(pos_r[0] - x_canvas), 0) if pos_r is not None else 0
            x = max(min(x_canvas, content.scrolling_offset_x), x_canvas + width - content.width + 18)
            y = self.layout.confine_to_page(page_number, y_canvas)
            self.view.content.scroll_to_position([x, y])

    def original_to_canvas(self, page_number, x_pt, y_pt):
        '''Map an original (un-rotated) page point in PDF points (y-down, page
        top-left origin) to canvas coordinates, honoring the current rotation.
        '''
        layout = self.layout
        if layout is None: return None
        scale = layout.scale_factor
        if page_number < 0 or page_number >= len(self.page_sizes):
            return None
        bx, by = annotation_geometry.original_point_to_page_local(
            (x_pt, y_pt), self.page_sizes[page_number], self.rotation, scale)
        margin = layout.get_horizontal_margin(self.view.get_viewport_width())
        x_canvas = margin + bx
        # per-page 几何：用 get_page_top 取代 "(page_height + gap) * page"。
        page_top = layout.get_page_top(page_number)
        if page_top is None:
            return None
        y_canvas = page_top + by
        return (x_canvas, y_canvas)

    def update_position(self):
        if self.layout == None: return

        self.add_change_code('position_changed')

    # --- View toggles used by the context menu --------------------------------

    def rotate(self, delta):
        self.rotation = (self.rotation + delta) % 360
        if self.layout is not None:
            previous_layout = self.layout
            self.layout = self.layouter.create_layout()
            self.keep_single_page(previous_layout)
            self.add_change_code('layout_changed')
        self.view.drawing_area.queue_draw()

    def toggle_recolor(self):
        self.recolor_pdf = not self.recolor_pdf
        try:
            self.document.settings.set_value('preferences', 'recolor_pdf', self.recolor_pdf)
        except Exception:
            pass
        self.add_change_code('recolor_pdf_changed')
        self.view.drawing_area.queue_draw()

    def open_link(self, link):
        self.controller.open_link(link)

    def get_context_at(self, x_offset, y_offset):
        if self.layout is None or self.poppler_document is None:
            return (None, None)
        window_width = self.view.get_viewport_width()
        layout = self.layout
        n_pages = self.poppler_document.get_n_pages()
        # per-page 几何：用 layout.get_page_by_offset 转 1-based，转回 0-based。
        # offset 落在顶部 vertical_padding 时返回第 1 页 → 0；下方 clamp 到 n-1。
        page_number = layout.get_page_by_offset(y_offset) - 1
        if page_number < 0: page_number = 0
        if page_number >= n_pages: page_number = n_pages - 1

        data = layout.get_page_number_and_offsets_by_document_offsets(x_offset, y_offset, window_width)
        if data is not None:
            _, x_pt, y_pt = data
        else:
            # 点击在 gap / padding 区：钳到最近页边缘，再按该页旋转逆变换。
            h_margin = layout.get_horizontal_margin(window_width)
            page_top = layout.get_page_top(page_number)
            page_w_px = layout.get_page_width(page_number)
            page_h_px = layout.get_page_height(page_number)
            if page_top is None or page_w_px is None or page_h_px is None:
                return (page_number, None)
            x_pixels = min(max(x_offset - h_margin, 0), page_w_px)
            y_pixels = min(max(y_offset - page_top, 0), page_h_px)
            x_pt, y_pt = self._displayed_to_unrotated(
                x_pixels, y_pixels, layout, page_number)

        links = self.links_parser.get_links_for_page(page_number)
        # per-page：x_pt / y_pt 是 un-rotated PDF coords；反转为左下原点
        # (x, y) 需使用目标页自身尺寸。
        page_width_pdf = self.page_sizes[page_number][0]
        x_off = page_width_pdf - x_pt
        page_h_pdf = self.get_page_height(page_number)
        y_off = page_h_pdf - y_pt
        link = None
        for l in links:
            if x_off > l[0].x1 and x_off < l[0].x2 and y_off > l[0].y1 and y_off < l[0].y2:
                link = l
                break
        return (page_number, link)

    # --- Context-menu text / image / print actions ----------------------------

    def copy_selected_text(self):
        '''复制当前文字选区到剪贴板；无选区返回 False。'''
        text = self.text_selection_text
        if not text:
            return False
        Gdk.Display.get_default().get_clipboard().set_content(
            Gdk.ContentProvider.new_for_value(text))
        return True

    def copy_page_image(self, page_number):
        self.presenter.copy_page_image(page_number)

    def save_page_image(self, page_number):
        self.presenter.save_page_image(page_number)

    def render_region_texture(self, page_number, rect, scale=None):
        return self.presenter.render_region_texture(page_number, rect, scale)

    def print_pdf(self):
        self.presenter.print_pdf()

    # --- PDF search ------------------------------------------------------------

    def search(self, query, start_page=None):
        '''按 query 收集全文档命中并定位首个命中（默认从当前可见页开始）。'''
        if self.poppler_document is None:
            self.clear_search_highlights()
            return False
        query = query.strip()
        if query == '':
            self.clear_search_highlights()
            return False
        if self.poppler_document.get_n_pages() <= 0:
            self.clear_search_highlights()
            return False
        if query != self._search_query:
            self._search_query = query
            self.search_rectangles = self._collect_search_matches(query)
            self._search_current_index = None
            self.search_current_rectangle = None
            if not self.search_rectangles:
                self._sync_search_layout()
                return False
            preferred = start_page if start_page is not None else self._visible_page_index()
            index = next(
                (i for i, match in enumerate(self.search_rectangles)
                 if match['page'] - 1 >= preferred),
                0)
            self._set_search_current(index, scroll=True)
            return True
        if self.search_rectangles and self._search_current_index is None:
            self._set_search_current(0, scroll=True)
            return True
        return bool(self.search_rectangles)

    def _collect_search_matches(self, query):
        '''按页序收集全文档命中，每项保持文档阅读顺序。'''
        matches = []
        n = self.poppler_document.get_n_pages()
        for page_number in range(n):
            page = self.poppler_document.get_page(page_number)
            try:
                rect = page.find_text(query)
            except AttributeError:
                rect = page.search_text(query, 0)
            # Poppler 的 find_text/search_text 返回 Rectangle 列表；旧绑定
            # 可能返回单个 Rectangle。空列表表示本页没有命中，不能当成结果。
            rectangles = rect if isinstance(rect, (list, tuple)) else [rect]
            rectangles = [item for item in rectangles if item is not None]
            if rectangles:
                matches.extend(
                    self._convert_search_rectangles(page_number, rectangles))
        return matches

    def _convert_search_rectangles(self, page, rect):
        rectangles = rect if isinstance(rect, (list, tuple)) else [rect]
        page_height = self.get_page_height(page)
        highlights = []
        for item in rectangles:
            if item is None:
                continue
            # Poppler find_text 返回 PDF y-up points：y1 是框底、y2 是框顶。
            # 绘制管线（layouter/scroll）的 v 约定是 top-down 框底边距页顶，
            # 所以 v = page_height - y1；layouter 再减 height 得到框顶。
            bottom = page_height - item.y1
            width = max(item.x2 - item.x1, 0)
            height = max(item.y2 - item.y1, 0)
            if width <= 0 or height <= 0:
                continue
            highlights.append({
                'page': page + 1, 'h': item.x1, 'v': bottom,
                'width': width, 'height': height,
            })
        return highlights

    def _visible_page_index(self):
        '''当前视口顶部所在页（0-based）；布局未就绪时退回首页。'''
        try:
            if self.layout is not None:
                page = self.layout.get_page_by_offset(
                    self.view.content.scrolling_offset_y)
                if isinstance(page, int) and page >= 1:
                    return page - 1
        except Exception:
            pass
        return 0

    def _sync_search_layout(self):
        if self.layout is not None:
            self.layouter.update_search_rectangles(self.layout)
        self.view.drawing_area.queue_draw()

    def _set_search_current(self, index, scroll=True):
        if not self.search_rectangles:
            self._search_current_index = None
            self.search_current_rectangle = None
            self._sync_search_layout()
            return
        index = max(0, min(int(index), len(self.search_rectangles) - 1))
        self._search_current_index = index
        current = self.search_rectangles[index]
        self.search_current_rectangle = current
        self._search_page = current['page'] - 1
        self._sync_search_layout()
        if scroll:
            self._scroll_to_rectangle(current, center=True)

    def search_next(self):
        if not self.search_rectangles:
            return False
        if self._search_current_index is None:
            index = 0
        else:
            index = (self._search_current_index + 1) % len(self.search_rectangles)
        self._set_search_current(index, scroll=True)
        return True

    def search_previous(self):
        if not self.search_rectangles:
            return False
        if self._search_current_index is None:
            index = len(self.search_rectangles) - 1
        else:
            index = (self._search_current_index - 1) % len(self.search_rectangles)
        self._set_search_current(index, scroll=True)
        return True

    def get_search_position(self):
        '''返回 (当前第几项 1-based, 总命中数)；无命中返回 (0, 0)。'''
        total = len(self.search_rectangles)
        if total == 0 or self._search_current_index is None:
            return (0, total)
        return (self._search_current_index + 1, total)

    def clear_search_highlights(self):
        '''清掉当前查找命中高亮与查询游标并重绘 PDF。'''
        had_highlight = bool(
            self.search_rectangles or self.search_current_rectangle)
        self._search_query = ''
        self._search_page = 0
        self.search_rectangles = list()
        self._search_current_index = None
        self.search_current_rectangle = None
        if not had_highlight:
            return
        self._sync_search_layout()

    def reset_search(self):
        '''查找框关闭后回到“没有查询”：清游标、清命中高亮。'''
        self.clear_search_highlights()

    def show_synctex_rectangles(self, rectangles):
        '''把矩形交给绘制层并起淡出循环，不做任何滚动。'''
        self.visible_synctex_rectangles = rectangles
        self.layouter.update_synctex_rectangles(self.layout)
        self.visible_synctex_rectangles_time = GLib.get_monotonic_time() / 1_000_000
        if len(rectangles) > 0:
            self.presenter.start_fade_loop()

    def set_synctex_rectangles(self, rectangles, source_text=None, phitex=False,
                               scroll=True, origins=False):
        if self.layout == None: return
        # diff 页是 JOB-diff 旁路 PDF，正式同步的矩形会落错页
        # （与 init_backward_sync 的守卫一致）。
        if getattr(self, 'showing_diff_pdf', False): return

        # 源码行文字反查 PDF 行两个用途：phitex 的 synctex 行号不可靠（见
        # synctex_line_repair），矩形可能落在完全不相干的位置；align 等多行
        # 环境 synctex 会返回多行的盒（实测两行 align 返回 24 个矩形混杂
        # 两行），高亮/滚动落在第一行而非光标行。页面上的文字是对的，
        # 用源码行文字筛出正确行；单盒且非 phitex 时不动（synctex 通常是对的），
        # 匹配不到就保持 synctex 的结果。
        #
        # origins=True（`session where --at` 的盒）不走这一步：它本来就是
        # 该源码行对应的字形并集，再按 PDF 提取文本反查只会挑错/改错。
        if source_text and not origins and (len(rectangles) > 1 or phitex):
            matched = self._find_rectangle_for_source_text(source_text, rectangles)
            if matched is not None:
                _sync_debug('正向同步按源码行文本纠正矩形: page %s' % matched['page'])
                rectangles = [matched]

        self.show_synctex_rectangles(rectangles)

        # scroll=False：编译附带的同步只闪高亮、不移动视野。手动/自动编译都走
        # build_and_forward_sync，若每次构建都把预览滚回编辑器光标，用户只是
        # 打字或在别处读 PDF 时会被反复打断。显式正向同步（Shift+F7）仍传默认 True。
        #
        # 只有真的发生跳转才发 synctex_forward：该信号唯一消费者是独立预览窗口
        # 的 present()；空结果/越界无目标可看，编译同步则不该把弹出窗口抬到前台。
        if not scroll or not rectangles:
            return
        # center_y=True：把落点放到视口高度中点而不是贴顶。贴顶时目标上方
        # 没有任何上下文，读者只能看到一行孤零零的字；居中后能看到目标前
        # 后各半页，跳完接着读更顺。
        #
        # 传整组矩形而非第一个：一行源码可能占 PDF 里的多行，整组作为一个
        # 纵向块居中，多出来的那些行才不会落在视口外（见 _merge_hit_rectangles）。
        #
        # animate=True：滚动带一小段动画。瞬移会丢掉空间感——看不出往哪跳、
        # 跳了多远；一小段平滑滚动（很快，约 0.12~0.3s）把过程演出来。
        if not self._scroll_to_rectangles(rectangles, center_y=True, animate=True):
            return
        self.add_change_code('synctex_forward')

    def _get_pdf_text_lines(self, page_index):
        '''Return [(text, (x1, y1, x2, y2)), ...] for a page, top-down points.

        get_text_layout() 的矩形与 get_text() 的字符一一对应（与
        _get_pdf_line_offset 同一约定），按其中的换行符切行即可拿到每行的
        文字与包围盒，无需额外猜测行边界。
        '''
        try:
            poppler_page = self.poppler_document.get_page(page_index)
            ok, rects = poppler_page.get_text_layout()
            page_text = poppler_page.get_text()
        except Exception:
            return list()
        if not ok or not rects or len(rects) != len(page_text):
            return list()

        lines = list()
        chars = list()
        box = [float('inf'), float('inf'), float('-inf'), float('-inf')]
        for char, rect in zip(page_text, rects):
            if char in ('\n', '\r'):
                if chars:
                    lines.append((''.join(chars), tuple(box)))
                chars = list()
                box = [float('inf'), float('inf'), float('-inf'), float('-inf')]
                continue
            if rect.x2 <= rect.x1 and rect.y2 <= rect.y1:
                continue
            chars.append(char)
            box[0] = min(box[0], rect.x1)
            box[1] = min(box[1], rect.y1)
            box[2] = max(box[2], rect.x2)
            box[3] = max(box[3], rect.y2)
        if chars:
            lines.append((''.join(chars), tuple(box)))
        return lines

    def _find_rectangle_for_source_text(self, source_text, rectangles):
        '''用源码行文字在 PDF 里找对应文本行，返回 synctex 格式矩形。

        synctex 给的页通常是对的，所以先只查这些页；phitex 也可能把一段
        文字归到另一页的节点上（实测代码清单被指到第 10 页），那一页找不到
        时再顺序扫全文档，命中即停。找到后转成与 synctex 一致的约定：
        v 是包围框底边距页顶的距离（_scroll_to_rectangle 会再减 height）。
        '''
        if not has_matchable_text(source_text):
            return None

        candidate_pages = list()
        for rect in rectangles:
            page = rect.get('page')
            if isinstance(page, int) and page not in candidate_pages:
                candidate_pages.append(page)

        try:
            page_count = self.poppler_document.get_n_pages()
        except Exception:
            page_count = 0

        pages = [page for page in candidate_pages if 1 <= page <= page_count]
        pages += [page for page in range(1, page_count + 1)
                  if page not in pages]

        for page in pages:
            lines = self._get_pdf_text_lines(page - 1)
            if not lines:
                continue
            index = match_pdf_line(source_text, [text for text, _ in lines])
            if index is None:
                continue
            x1, y1, x2, y2 = lines[index][1]
            return {'page': page,
                    'h': x1,
                    'v': y2,
                    'width': max(x2 - x1, 1.0),
                    'height': max(y2 - y1, 1.0)}
        return None

    def _merge_hit_rectangles(self, rectangles):
        '''把同一页上的多个命中矩形合成一个纵向块，返回可直接喂给
        _scroll_to_rectangle 的矩形（PDF 点坐标）；没有可用矩形时返回 None。

        一行源码在 PDF 里可能占多行（自动换行的段落、align/多行公式、表格
        行、item 的长文本），synctex 会返回多个盒。跳转时若只盯第一个盒，
        其余行就落在视口外（甚至在页面另一头），读者只看到一行字。

        合成规则：按页分组，取**首个命中所在页**的所有盒（保住"锚在第一处
        命中"的语义，不被后续页的盒带跑）；纵向取整块的上下边界，横向仍用
        首个命中的左右边界——横向若也用整块边界，表格行那种横跨整页宽度
        的命中会把视野拽到块的最右端，原目标行反而滑出画面。
        '''
        if not rectangles:
            return None
        anchor = rectangles[0]
        page = anchor.get('page')
        if not isinstance(page, int) or isinstance(page, bool):
            return None
        try:
            anchor_left = float(anchor['h'])
            anchor_width = float(anchor['width'])
        except (KeyError, TypeError, ValueError):
            return None
        top = None
        bottom = None
        for rect in rectangles:
            if rect.get('page') != page:
                continue
            try:
                v = float(rect['v'])
                height = float(rect['height'])
            except (KeyError, TypeError, ValueError):
                continue
            rect_top = v - height
            top = rect_top if top is None else min(top, rect_top)
            bottom = v if bottom is None else max(bottom, v)
        if top is None or bottom is None:
            return None
        return {'page': page, 'h': anchor_left, 'v': bottom,
                'width': anchor_width, 'height': max(bottom - top, 0.0)}

    def _scroll_to_rectangles(self, rectangles, center=False, center_y=False,
                                  animate=False):
        '''把一组命中矩形作为整体滚进视野（多行命中按整块居中）。

        单矩形时等价于 _scroll_to_rectangle；多行命中时先合成一个纵向块，
        再按块的中点做纵向定位。animate=True 时用平滑滚动而非瞬移。
        '''
        merged = self._merge_hit_rectangles(rectangles)
        if merged is None:
            return False
        return self._scroll_to_rectangle(merged, center=center,
                                         center_y=center_y, animate=animate)

    def _scroll_to_rectangle(self, position, center=False, center_y=False,
                              animate=False):
        '''把矩形滚进视野，成功返回 True（页号越界则不动）。

        坐标换算：SyncTeX 的 v 是包围框**下边缘**距页顶的距离（y 轴向上），
        所以 cairo 的 top 要减掉高度，再乘 scale_factor 得到画布坐标；左右各留
        18px 让文字不被贴边切掉。默认只在矩形下缘高出视口 30% 时才动，免得
        一个小框把整页顶出屏幕；center=True 时把矩形中心放到视口中心（Diff
        导航用，跳转后要一眼看到目标而不是停在顶边）；center_y=True 时只把
        矩形纵向放到视口高度中点，横向仍按"最小位移滚进视野"处理（源码→PDF
        正向同步用：目标贴顶看不见前后文，居中后一眼就能看到落点）。
        '''
        if self.layout is None:
            return False
        content = self.view.content
        page_number = position['page'] - 1
        if self.layout.get_page_top(page_number) is None:
            return False
        left_pt = position['h']
        top_pt = position['v'] - position['height']
        first = self.original_to_canvas(page_number, left_pt, top_pt)
        second = self.original_to_canvas(
            page_number, left_pt + position['width'], position['v'])
        if first is None or second is None:
            return False
        left = min(first[0], second[0])
        top = min(first[1], second[1])
        width = abs(second[0] - first[0])
        height = abs(second[1] - first[1])
        if center:
            x = left + width / 2 - content.width / 2
            y = top + height / 2 - content.height / 2
        else:
            x = max(min(left - 18, content.scrolling_offset_x),
                    left + width - content.width + 18)
            if center_y:
                # 纵向居中：目标落在视口高度中点。文档开头处上方没有内容，
                # 负值由 scroll_to_position 夹到 0（此时目标仍贴顶，属物理
                # 上限）；结尾处同理受 adjustment 上界限制。
                y = top + height / 2 - content.height / 2
            else:
                y = top + max(0, height / 2 - content.height * 0.3)
        y = self.layout.confine_to_page(page_number, y)
        if animate:
            # 平滑滚动：jump_to 场景要保留方向感。减弱动画偏好下
            # scroll_to_position_animated 会直接落位，等于瞬移。
            content.scroll_to_position_animated([x, y])
        else:
            content.scroll_to_position([x, y])
        return True

    def flash_changed_rectangles(self, rectangles):
        '''增量编译后闪一下改动处：只画高亮，不移动视野。

        这条路径每半秒就会走一次（PhiTeX live / AI diff）。与
        set_synctex_rectangles 的"跳过去"是两种手感：任何自动滚动都会在持续
        输入时反复拽走用户视野。改动落在视口外时只闪在别处，"有改动"的提示
        由状态栏/行内标记承担。

        diff 视图（或 diff 空状态）显示的是 compare 的旁路 PDF，正式 PDF 的
        改动坐标对不上，且每轮自动构建后整页重绘没有意义——直接忽略；构建
        路径本身在 diff 视图下已经不再发起高亮查询，这里是拦住进入 diff 前
        已在途、迟到的结果。
        '''
        if (getattr(self, 'showing_diff_pdf', False) is True
                or getattr(self, 'diff_empty_shown', False) is True):
            return False
        if self.layout is None or not rectangles:
            return False
        self.show_synctex_rectangles(rectangles)
        return True

    # ---- AI 编辑 diff（PhiTeX session compare）----

    @staticmethod
    def _diff_failure_text(result):
        '''compare 失败时 `errors` 的首条，压成一行（给 toast 当说明）。'''
        for error in (result or {}).get('errors') or []:
            if isinstance(error, str):
                text = ' '.join(error.split())
                if text:
                    return text[:200]
        return ''

    def set_diff_result(self, result):
        '''DiffReview 交付 compare 结果（None = 清除，如文档回到基线）。

        只存状态 + 发 diff_state_changed：正式 PDF 上不画 diff 矩形（坐标
        属于 diff PDF），档位与提示由 presenter 端按状态刷新。若用户正停留
        在 diff 视图而被清除（结果失效/基线被清），先落回正式 PDF。

        与旧实现的一处关键差别：**在 diff 视图里收到新结果时保留视图**。
        以前每次构建（包括用户手动 F5）都把用户踢回正式 PDF，然后再手动
        切回来——这是"时机不可预测"里最烦人的一半。现在如果正在看 diff，
        新结果直接原地换页（换不动就保持旧页 + 顶栏提示刷新中）。
        '''
        if result is None:
            self.diff_result = None
            self.diff_failure_detail = ''
            self.diff_rectangles = list()
            self.diff_change_index = None
            self.diff_show_accepted = False
            self._pending_diff_jump = False
            self._diff_refreshing = False
            if self.showing_diff_pdf:
                self.showing_diff_pdf = False
                self.load_pdf()
            self.add_change_code('diff_state_changed')
            return
        self.diff_result = result
        self.diff_failure_detail = self._diff_failure_text(result)
        # 无论当前是否在看 diff，都按新结果重算矩形。命中测试、导航器下标、
        # 计数兜底都读 diff_rectangles；只在 show_diff_pdf 里更新会让它与
        # diff_result 脱节（结果已换、几何还是上一轮的）。show_diff_pdf 之后
        # 会再算一次，重复计算的成本远小于读到错几何的代价。
        self.diff_rectangles = self._decorate_diff_rectangles(
            result.get('rectangles') or list())
        if self.showing_diff_pdf:
            # 正在看 diff：原地换页，别把视图顶回正式 PDF；自动编译触发
            # 的结果刷新保持当前视野，不重新跳到第一处/当前改动。
            self.show_diff_pdf(preserve_scroll=True)
            return
        if self.diff_empty_shown and not result.get('failed'):
            # 用户正停在 Diff 空状态页：结果一到就原地换页。没有这一步，
            # 空状态里的结果送达后会被 presenter 当成“视图被顶回 PDF”，
            # 反而把人踢出 Diff 档。
            self.show_diff_pdf()
            return
        self.add_change_code('diff_state_changed')

    def begin_diff_refresh(self):
        '''compare 在途：保住当前 diff 页，只在工具栏显示"刷新中"。

        直接清结果会让整块预览闪回正式 PDF，而 compare 首跑是秒级（要
        prime + 重排），高频重排下就是肉眼可见的闪烁。空状态页没有 diff
        页可保，但同样要进入刷新态（禁用 Refresh 按钮）。'''
        if not (self.showing_diff_pdf or self.diff_empty_shown):
            return
        if self._diff_refreshing:
            return
        self._diff_refreshing = True
        self._sync_diff_empty_refreshing()
        self.add_change_code('diff_state_changed')

    def end_diff_refresh(self):
        if not self._diff_refreshing:
            return
        self._diff_refreshing = False
        self._sync_diff_empty_refreshing()
        self.add_change_code('diff_state_changed')

    def show_diff_pdf(self, preserve_scroll=False):
        '''以覆盖方式加载 diff PDF，并把 diff 矩形推给 layouter 绘制。

        由预览面板的 diff 档驱动（见 PreviewPanelPresenter.set_mode）。

        返回 True 表示 diff PDF 已经显示。失败时（临时产物被 phitex clean
        掉/损坏）会清掉结果并通知：让档位落回 pdf + 空状态，而不是把用户
        留在一张已经不存在的页面上（旧实现是静默 return，视图看起来像卡住）。
        '''
        result = self.diff_result
        if result is None:
            # 还没有结果不是“加载失败”：进入空档位时不应弹失败提示。
            return False
        pdf_path = result.get('pdf')
        if not pdf_path or not os.path.isfile(pdf_path):
            return self._discard_unloadable_diff()
        # 先置位再 load_pdf：load_pdf 会同步发 pdf_changed，回调据此决定
        # 显示正式 PDF 还是 Diff 空状态。若等加载成功后才清 diff_empty_shown，
        # 从空状态原地换页时回调会把画面又切回空状态。
        self.showing_diff_pdf = True
        self.diff_empty_shown = False
        self._diff_refreshing = False
        if not self.load_pdf(display_path=pdf_path):
            return self._discard_unloadable_diff()
        self.diff_rectangles = self._decorate_diff_rectangles(
            result.get('rectangles') or list())
        if self.layout is not None:
            self.layouter.update_diff_rectangles(self.layout)
        visible = self.visible_diff_rectangles()
        # 与普通 PDF 预览「尽可能」保持同一位置：load_pdf 在几何相同时
        # 原地保留滚动偏移，几何变化时已挂好「页号 + 页内比例」锚点，
        # 等新布局建好后由 setup_layout_and_zoom_levels 还原。这里不再
        # 滚到第一处改动，只把导航下标对到离当前视口最近的一处。
        can_preserve = (self.layout is not None
                        or getattr(self, '_pending_view_anchor', None) is not None)
        if preserve_scroll or can_preserve:
            self._pending_diff_jump = False
            self._sync_diff_index_to_viewport(visible)
            self.add_change_code('diff_state_changed')
            return True
        # 没有可映射的位置（布局尚未建立也没有锚点）：回退落到第一处改动。
        total = len(visible)
        if total:
            index = self.diff_change_index
            if not isinstance(index, int) or not 0 <= index < total:
                index = 0
            self.diff_change_index = index
            if not self._scroll_to_rectangle(visible[index]):
                self._pending_diff_jump = True
        else:
            self.diff_change_index = None
        self.add_change_code('diff_position_changed')
        self.add_change_code('diff_state_changed')
        return True

    def _discard_unloadable_diff(self):
        '''diff PDF 用不了：清掉结果，让档位落到空状态并给出原因。'''
        self.diff_result = None
        self.diff_rectangles = list()
        self.diff_change_index = None
        self._pending_diff_jump = False
        self._diff_refreshing = False
        if self.showing_diff_pdf:
            self.showing_diff_pdf = False
            self.load_pdf()
        self.add_change_code('diff_view_load_failed')
        self.add_change_code('diff_state_changed')
        return False

    def show_diff_empty(self, has_baseline=False, baseline_label=None,
                        head_available=True, reason=None, handlers=None,
                        matches_baseline=False, no_visible_changes=False):
        '''进入 Diff 档的空状态页，并填好入口与原因。

        对外的单一入口（面板 presenter 不知道 view 里有 diff_empty 这个
        widget）：这样换实现只动一处，测试也不必造整棵 widget 树。

        `handlers` 是 (取基线, 对比 HEAD, 刷新) 三个回调。按钮属于**面板**、
        跨文档稳定，但 widget 是每文档一份，所以由调用方每次传进来挂上。
        '''
        self.diff_empty_shown = True
        self.presenter.show_diff_empty()
        view = getattr(self, 'view', None)
        empty = getattr(view, 'diff_empty', None) if view is not None else None
        if empty is None:
            return
        if handlers:
            empty.set_handlers(*handlers)
        empty.set_state(has_baseline, baseline_label=baseline_label,
                        head_available=head_available, reason=reason,
                        matches_baseline=matches_baseline,
                        no_visible_changes=no_visible_changes)
        self._sync_diff_empty_refreshing(empty)

    def show_main_pdf(self):
        '''从 diff 视图回到正式 PDF（重新从磁盘加载，清除 diff 矩形）。

        **不清结果**：这是"先去看别处"，不是"审阅结束"。回到 diff 档即可
        原样重看——旧实现把"切走"与"关闭审阅"混在一起，才有了"关掉之后就
        再也找不到"的问题。

        除了 diff PDF 本身，还要收掉 diff 空状态页：没有结果时进入 diff 档
        只置了 ``diff_empty_shown``、没有 ``showing_diff_pdf``，若这里只看
        后者就会提前 return，切回整篇 PDF 后主区域仍停在 "Nothing to
        compare yet"（档位显示 pdf、内容却是 compare 空状态）。'''
        if not self.showing_diff_pdf and not self.diff_empty_shown:
            return
        self.showing_diff_pdf = False
        # 必须在 load_pdf 之前清掉：pdf_changed 回调会据此决定是否把画面
        # 重新切回 diff 空状态（见 preview_presenter.on_pdf_changed）。
        self.diff_empty_shown = False
        self._diff_refreshing = False
        self.diff_rectangles = list()
        self._pending_diff_jump = False
        self.load_pdf()
        self.add_change_code('diff_state_changed')

    # ---- 归属 ----

    def _decorate_diff_rectangles(self, rectangles):
        """给矩形补上块指纹（逐块接受/撤销要用）。

        compare 的矩形只带 n，而接受是按块指纹判断的，所以从
        result['changes'] 建一张 n → block_id 的对照表。
        """
        block_ids = {}
        for change in (self.diff_result or {}).get('changes') or ():
            if isinstance(change, dict) and change.get('block_id'):
                block_ids[change.get('n')] = change['block_id']
        page_sizes = getattr(self, 'page_sizes', None) or ()
        decorated = []
        for rectangle in rectangles:
            item = dict(rectangle)
            item['block_id'] = block_ids.get(rectangle.get('n'))
            page = rectangle.get('page')
            if (isinstance(page, int) and not isinstance(page, bool)
                    and 0 < page <= len(page_sizes)):
                # compare 的 bbox 可能超页（CJK 等不换行场景 x1 可达页宽数倍）：
                # 高亮矩形和角标锚点都从这里取，必须裁进页内，否则角标会落到
                # 页外、被布局兜底堆到页左上。
                top = rectangle['v'] - rectangle['height']
                clamped = annotation_geometry.clamp_rect_to_page(
                    (rectangle['h'], top,
                     rectangle['h'] + rectangle['width'], rectangle['v']),
                    *page_sizes[page - 1])
                if clamped is None:
                    continue
                left, upper, right, bottom = clamped
                item['h'] = left
                item['v'] = bottom
                item['width'] = right - left
                item['height'] = bottom - upper
            decorated.append(item)
        return decorated

    def diff_change_at(self, x_offset, y_offset):
        '''命中当前可见的改动矩形，返回对应 change dict。'''
        if self.layout is None:
            return None
        try:
            data = self.layout.get_page_number_and_offsets_by_document_offsets(
                x_offset, y_offset, self.view.get_viewport_width())
        except Exception:
            return None
        if data is None:
            return None
        page_0based, x_pt, y_pt = data
        tolerance = 2.0
        for rectangle in self.visible_diff_rectangles():
            if rectangle['page'] - 1 != page_0based:
                continue
            left = rectangle['h'] - tolerance
            right = rectangle['h'] + rectangle['width'] + tolerance
            top = rectangle['v'] - rectangle['height'] - tolerance
            bottom = rectangle['v'] + tolerance
            if left <= x_pt <= right and top <= y_pt <= bottom:
                return self.get_diff_change_by_n(rectangle.get('n'))
        return None

    def visible_diff_index(self, change_n):
        '''改动 n 在可见列表中的下标；已被接受/不存在时返回 None。'''
        for index, rectangle in enumerate(self.visible_diff_rectangles()):
            if rectangle.get('n') == change_n:
                return index
        return None

    def visible_diff_rectangles(self):
        """会画出来的矩形（导航器与计数都以此为准）。

        默认（Full）：排除"已接受"的块——接受的意思是"这块我看过了，别再
        标记"，所以它既不画高亮也不进导航。切到 Accepted 视图时反过来，
        只显示已接受块，供点击取回（不再生成合成临时 PDF，既修掉合成失败
        的老问题，也让取回有可点的目标）。不再按归属过滤。
        """
        accepted = getattr(self, 'diff_accepted_blocks', None) or set()
        if getattr(self, 'diff_show_accepted', False):
            return [rectangle for rectangle in self.diff_rectangles
                    if rectangle.get('block_id') in accepted]
        return [rectangle for rectangle in self.diff_rectangles
                if rectangle.get('block_id') not in accepted]

    def set_diff_show_accepted(self, show):
        """切换 Full（待审）与 Accepted（已接受）两个显示范围。

        两个范围共用同一份 diff PDF，切换只改高亮过滤：不重载页面、也不
        滚动——用户停在哪儿，切过去还在哪儿，同一位置在两种范围下的状态
        可以直接对照。导航下标取离当前视口最近的一处可见改动。
        """
        show = bool(show)
        if getattr(self, 'diff_show_accepted', False) == show:
            return
        self.diff_show_accepted = show
        if self.layout is not None:
            self.layouter.update_diff_rectangles(self.layout)
        visible = self.visible_diff_rectangles()
        # 切换范围不是重新进入 diff 档：丢掉悬着的补跳，避免布局建好后把
        # 视野拉回旧下标。
        self._pending_diff_jump = False
        index = self._nearest_visible_diff_index(visible)
        if index != self.diff_change_index:
            self.diff_change_index = index
            self.add_change_code('diff_position_changed')
        self.add_change_code('diff_state_changed')

    def _nearest_visible_diff_index(self, visible):
        '''离当前视口竖直中心最近的可见改动下标；无几何信息时退回 0。'''
        if not visible:
            return None
        layout = getattr(self, 'layout', None)
        view = getattr(self, 'view', None)
        content = getattr(view, 'content', None) if view is not None else None
        if layout is None or content is None:
            return 0
        try:
            center_y = content.scrolling_offset_y + content.height / 2
            best_index = 0
            best_distance = None
            for index, rectangle in enumerate(visible):
                page_number = rectangle['page'] - 1
                first = self.original_to_canvas(
                    page_number, rectangle['h'],
                    rectangle['v'] - rectangle['height'])
                second = self.original_to_canvas(
                    page_number, rectangle['h'] + rectangle['width'],
                    rectangle['v'])
                if first is None or second is None:
                    continue
                distance = abs((first[1] + second[1]) / 2 - center_y)
                if best_distance is None or distance < best_distance:
                    best_distance = distance
                    best_index = index
            return best_index
        except (AttributeError, KeyError, TypeError, ValueError):
            return 0

    def _sync_diff_index_to_viewport(self, visible=None):
        '''把 diff 导航下标对齐到离视口最近的可见改动（不滚动）。

        布局尚未建立时无法判断距离，保持原下标，等布局建好后再调用。
        '''
        if visible is None:
            visible = self.visible_diff_rectangles()
        if self.layout is None:
            return False
        index = self._nearest_visible_diff_index(visible)
        if index != self.diff_change_index:
            self.diff_change_index = index
            self.add_change_code('diff_position_changed')
        return True

    def visible_change_count(self):
        """还有多少处改动待看（已接受的不算）。

        以 changes 为准：矩形只在有排版坐标时存在，而计数应该永远可算。

        注意它与导航器的 total 不是同一个数：导航按**矩形**（visible_diff_rectangles）
        走，没有排版坐标的改动点不到、也不进导航；这里按**块**（changes）算，
        多出来的是"有改动但 compare 没给出坐标"的块。顶部计数因此可能大于
        导航器的 "N/M"。这是刻意的：计数回答"还有多少块没看"，导航回答
        "还能跳到哪儿"，两者都不该因为缺坐标而谎报 0。
        """
        result = self.diff_result or {}
        changes = result.get('changes') or ()
        accepted = getattr(self, 'diff_accepted_blocks', None) or set()
        show_accepted = getattr(self, 'diff_show_accepted', False)
        if changes:
            return sum(1 for change in changes
                       if isinstance(change, dict)
                       and ((change.get('block_id') in accepted)
                            if show_accepted
                            else (change.get('block_id') not in accepted)))
        return len(self.visible_diff_rectangles())

    def get_diff_change_by_n(self, change_n):
        """按 compare 的 n 字段反查 change dict（点击弹窗用）。"""
        for change in (self.diff_result or {}).get('changes') or []:
            if isinstance(change, dict) and change.get('n') == change_n:
                return change
        return None

    def jump_to_diff_change(self, index):
        '''跳到第 index 处改动（0-based，**当前过滤下**的下标）。

        复用 synctex 正向同步的 _scroll_to_rectangle，但用 center=True 把目标
        放在视口中央，并用 show_synctex_rectangles 闪一下再淡出。布局尚未
        建立（diff PDF 页尺寸与正式 PDF 不同会作废 layout）时记待办，等
        setup_layout_and_zoom_levels 建好布局再补跳。'''
        visible = self.visible_diff_rectangles()
        total = len(visible)
        if total == 0:
            return False
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        index = max(0, min(index, total - 1))
        if index != self.diff_change_index:
            self.diff_change_index = index
            self.add_change_code('diff_position_changed')
        rectangle = visible[index]
        if self._scroll_to_rectangle(rectangle, center=True):
            # 复用正向同步的淡出高亮：跳转后先亮一下目标，再自己消失。
            self.show_synctex_rectangles([rectangle])
            return True
        if self.layout is None:
            self._pending_diff_jump = True
        return False

    def step_diff_change(self, delta):
        '''上一处/下一处（delta = ±1）。不循环：审阅有终点。'''
        total = len(self.visible_diff_rectangles())
        if total == 0:
            return False
        current = self.diff_change_index
        if not isinstance(current, int):
            current = 0
        return self.jump_to_diff_change(max(0, min(current + delta, total - 1)))

    def reanchor_diff_change(self, anchor_block_id=None):
        '''可见列表变化（接受一块）后，把下标重新锚到同一处改动。

        接受当前块时它已不在可见列表里，下标数值不变就自然指向下一处，
        **不要**再 step(+1)——那会跳过一处。接受的是别的块时，按锚块指纹
        找回它移动后的新下标，停留在用户原本审阅的位置。
        '''
        visible = self.visible_diff_rectangles()
        if not visible:
            if self.diff_change_index is not None:
                self.diff_change_index = None
                self.add_change_code('diff_position_changed')
            return
        index = None
        if anchor_block_id:
            for position, rectangle in enumerate(visible):
                if rectangle.get('block_id') == anchor_block_id:
                    index = position
                    break
        if index is None:
            current = self.diff_change_index
            if not isinstance(current, int):
                current = 0
            index = max(0, min(current, len(visible) - 1))
        if index != self.diff_change_index:
            self.diff_change_index = index
            self.add_change_code('diff_position_changed')

    def sync_diff_change_from_click(self, change_n):
        '''点击高亮矩形时把导航器拨到对应那处（不滚动——用户已经在那儿）。

        change_n 找不到（矩形与 changes 理论上同源，找不到只可能是数据
        异常）时保持导航器不动。下标按**当前过滤**计算：被过滤掉的矩形
        点不到（也已不绘制），所以必然在可见列表里。'''
        for index, rectangle in enumerate(self.visible_diff_rectangles()):
            if rectangle.get('n') == change_n:
                if self.diff_change_index != index:
                    self.diff_change_index = index
                    self.add_change_code('diff_position_changed')
                return index
        return None

    def _resolve_diff_change_path(self, change_file):
        '''把 compare 的 file 字段解析成绝对路径（相对路径以文档目录为基准）。'''
        if not change_file:
            return None
        expanded = os.path.expanduser(change_file)
        if not os.path.isabs(expanded):
            main = None
            document = getattr(self, 'document', None)
            if document is not None:
                main = document.get_filename()
            base = os.path.dirname(main) if main else None
            if base:
                expanded = os.path.join(base, expanded)
        return os.path.normpath(os.path.abspath(expanded))

    @staticmethod
    def _same_file_path(left, right):
        if not left or not right:
            return False
        try:
            return (os.path.normcase(os.path.realpath(left))
                    == os.path.normcase(os.path.realpath(right)))
        except OSError:
            return os.path.normcase(os.path.normpath(left)) == os.path.normcase(
                os.path.normpath(right))

    @staticmethod
    def _diff_change_line_span(change):
        '''change 在源码里覆盖的行数（1-based 起始行之外的行数）。'''
        text = change.get('new_text') or ''
        if not text:
            return 0
        span = text.count('\n')
        if text.endswith('\n') and span > 0:
            span -= 1
        return max(span, 0)

    def _diff_source_position(self, change):
        '''diff change → jump_to_synctex_position 用的源码位置（行号 1-based）。'''
        if not isinstance(change, dict):
            return None
        line = change.get('line')
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            return None
        filename = self._resolve_diff_change_path(change.get('file'))
        if not filename:
            return None
        return {'filename': filename, 'line': line, 'column': None,
                'offset': None, 'word': None, 'context': None,
                'pdf_line_offset': None, 'pdf_line_text': None, 'exact': True}

    def _diff_clicked_pdf_coordinates(self, x_offset, y_offset):
        '''Ctrl+点击处 → (page_0based, x_pt, y_pt)，布局未就绪返回 None。'''
        if self.layout is None:
            return None
        try:
            data = self.layout.get_page_number_and_offsets_by_document_offsets(
                x_offset, y_offset, self.view.get_viewport_width())
        except Exception:
            return None
        if data is None:
            return None
        page_0based, x_pt, y_pt = data
        return page_0based, x_pt, y_pt

    def _diff_clicked_pdf_line(self, x_offset, y_offset):
        '''取 Ctrl+点击处所在 PDF 文本行（diff PDF 无 synctex 行号时用）。'''
        coordinates = self._diff_clicked_pdf_coordinates(x_offset, y_offset)
        if coordinates is None:
            return None
        page_0based, x_pt, y_pt = coordinates
        poppler_document = getattr(self, 'poppler_document', None)
        if poppler_document is None:
            return None
        try:
            poppler_page = poppler_document.get_page(page_0based)
        except Exception:
            return None
        _offset, line_text = self._get_pdf_line_offset(poppler_page, x_pt, y_pt)
        return line_text

    def _diff_synctex_meta(self):
        '''latexdiff 后端产出的 diff PDF SyncTeX 元数据（缺失返回 None）。'''
        result = self.diff_result or {}
        meta = result.get('synctex')
        if not isinstance(meta, dict):
            return None
        if not meta.get('pdf') or not meta.get('directory'):
            return None
        return meta

    def _diff_source_candidates(self):
        '''列出可参与 diff PDF 文本反查的源码文件及其行。'''
        paths = list()
        seen = set()

        def add(path):
            if not path:
                return
            normalized = os.path.normpath(os.path.abspath(path))
            if normalized in seen:
                return
            if not os.path.isfile(normalized):
                return
            if not normalized.endswith(('.tex', '.ltx')):
                return
            seen.add(normalized)
            paths.append(normalized)

        document = getattr(self, 'document', None)
        main = document.get_filename() if document is not None else None
        add(main)
        for change in (self.diff_result or {}).get('changes') or ():
            if isinstance(change, dict):
                add(self._resolve_diff_change_path(change.get('file')))
        if main:
            root = os.path.dirname(main)
            try:
                for current, dirs, files in os.walk(root):
                    dirs[:] = sorted(
                        name for name in dirs
                        if not name.startswith('.')
                        and name not in ('build', 'dist', 'node_modules'))
                    for name in sorted(files):
                        if name.endswith('.tex'):
                            add(os.path.join(current, name))
                            if len(paths) >= 200:
                                break
                    if len(paths) >= 200:
                        break
            except OSError:
                pass

        candidates = list()
        for path in paths:
            try:
                with open(path, encoding='utf-8', errors='ignore') as handle:
                    candidates.append((path, handle.read().splitlines()))
            except OSError:
                continue
        return candidates

    def _diff_backward_sync_fallback(self, x_offset, y_offset):
        '''没有 diff SyncTeX 时：改动块按 file/line，其余按文本行反查。'''
        change = self.diff_change_at(x_offset, y_offset)
        if change is not None:
            position = self._diff_source_position(change)
            if position is not None:
                self._deliver_backward_sync(position, None)
                return True

        line_text = self._diff_clicked_pdf_line(x_offset, y_offset)
        if not line_text:
            return False
        matched = match_source_position(
            line_text, self._diff_source_candidates())
        if matched is None:
            return False
        filename, line_index, _score = matched
        position = {'filename': filename, 'line': line_index + 1,
                    'column': None, 'offset': None, 'word': None,
                    'context': None, 'pdf_line_offset': None,
                    'pdf_line_text': None, 'exact': True}
        self._deliver_backward_sync(position, None)
        return True

    def _diff_backward_sync(self, x_offset, y_offset):
        '''Diff PDF 里 Ctrl+点击 → 源码：优先精确 SyncTeX，失败再文本兜底。'''
        meta = self._diff_synctex_meta()
        coordinates = self._diff_clicked_pdf_coordinates(x_offset, y_offset)
        if meta is not None and coordinates is not None:
            page, x, y = coordinates
            pdf_filename = meta.get('pdf')
            directory = meta.get('directory')

            def _run():
                position = synctex_query.query_source_position(
                    pdf_filename, page + 1, x, y, directory)
                if position is not None and position.get('reason') is not None:
                    position = None
                mapped = synctex_backward_position(meta, position)                     if position is not None else None
                if mapped is not None:
                    mapped = dict(
                        mapped, word=None, context=None,
                        pdf_line_offset=None, pdf_line_text=None,
                        exact=True)
                    GLib.idle_add(self._deliver_backward_sync, mapped, None)
                else:
                    GLib.idle_add(self._diff_backward_sync_fallback,
                                  x_offset, y_offset)

            threading.Thread(target=_run, daemon=True).start()
            return True
        return self._diff_backward_sync_fallback(x_offset, y_offset)

    def can_forward_sync_diff(self):
        '''Diff 视图能否做源码→PDF 的正向同步（含未改动正文文本映射）。'''
        if not getattr(self, 'showing_diff_pdf', False):
            return False
        return bool(getattr(self, 'diff_result_usable', False))

    def _diff_pdf_lines(self):
        '''缓存 diff PDF 的文本行（文字 + 页面矩形），供正向文本匹配。'''
        poppler_document = getattr(self, 'poppler_document', None)
        if poppler_document is None:
            return []
        key = (id(poppler_document), (self.diff_result or {}).get('pdf'))
        cache = getattr(self, '_diff_pdf_lines_cache', None)
        if cache is not None and cache[0] == key:
            return cache[1]
        lines = list()
        try:
            page_count = poppler_document.get_n_pages()
        except Exception:
            page_count = 0
        for page_index in range(page_count):
            for text, (x1, y1, x2, y2) in self._get_pdf_text_lines(page_index):
                if not text.strip():
                    continue
                lines.append({
                    'page': page_index + 1,
                    'h': x1, 'v': y2,
                    'width': max(x2 - x1, 1.0),
                    'height': max(y2 - y1, 1.0),
                    'text': text,
                })
        self._diff_pdf_lines_cache = (key, lines)
        return lines

    def _diff_pdf_rectangle_for_source_text(self, source_text,
                                             prev_context='',
                                             next_context=''):
        '''按源码行文字在 diff PDF 文本流里找对应 PDF 行矩形。'''
        if not has_matchable_source_text(source_text):
            return None
        pdf_lines = self._diff_pdf_lines()
        if not pdf_lines:
            return None
        texts = [item['text'] for item in pdf_lines]
        index = match_pdf_stream_line(
            source_text, texts, prev_context, next_context)
        if index is None:
            return None
        item = pdf_lines[index]
        return {key: item[key]
                for key in ('page', 'h', 'v', 'width', 'height')}

    @staticmethod
    def _diff_source_line_text(active_document, line_number=None):
        source_buffer = getattr(active_document, 'source_buffer', None)
        if source_buffer is None:
            return None
        if not hasattr(source_buffer, 'get_iter_at_line'):
            return None
        if not hasattr(source_buffer, 'get_text'):
            return None
        try:
            if isinstance(line_number, int) and not isinstance(
                    line_number, bool) and line_number >= 1:
                line_index = line_number - 1
            else:
                insert = source_buffer.get_iter_at_mark(
                    source_buffer.get_insert())
                line_index = insert.get_line()
            if line_index < 0:
                return None
            start = source_buffer.get_iter_at_line(line_index)
            if isinstance(start, tuple):
                found, start = start
                if not found:
                    return None
            end = start.copy()
            if hasattr(end, 'ends_line') and not end.ends_line():
                end.forward_to_line_end()
            return source_buffer.get_text(start, end, False)
        except Exception:
            return None

    @staticmethod
    def _diff_source_context(active_document, cursor_line):
        '''取光标前后几行源码，用作重复标题/短语消歧的上下文。'''
        source_buffer = getattr(active_document, 'source_buffer', None)
        if source_buffer is None:
            return '', ''
        if not hasattr(source_buffer, 'get_iter_at_line'):
            return '', ''
        if not hasattr(source_buffer, 'get_text'):
            return '', ''
        current_index = cursor_line - 1

        def line_text(line_index):
            if line_index < 0:
                return ''
            try:
                start = source_buffer.get_iter_at_line(line_index)
                if isinstance(start, tuple):
                    found, start = start
                    if not found:
                        return ''
                end = start.copy()
                if hasattr(end, 'ends_line') and not end.ends_line():
                    end.forward_to_line_end()
                return source_buffer.get_text(start, end, False) or ''
            except Exception:
                return ''

        prev_parts = list()
        for line_index in range(current_index - 1, current_index - 4, -1):
            text = line_text(line_index)
            if text:
                prev_parts.insert(0, text)
                if sum(len(part) for part in prev_parts) >= 120:
                    break
        next_parts = list()
        for line_index in range(current_index + 1, current_index + 4):
            text = line_text(line_index)
            if text:
                next_parts.append(text)
                if sum(len(part) for part in next_parts) >= 120:
                    break
        return '\n'.join(prev_parts), '\n'.join(next_parts)

    def _forward_sync_diff_by_text(self, source_text,
                                   prev_context='', next_context=''):
        if not source_text or not has_matchable_source_text(source_text):
            return False
        rectangle = self._diff_pdf_rectangle_for_source_text(
            source_text, prev_context, next_context)
        if rectangle is None:
            return False
        if not self._scroll_to_rectangle(rectangle, center=True):
            return False
        self.show_synctex_rectangles([rectangle])
        return True

    def _pick_diff_synctex_rectangle(self, source_text, rectangles):
        '''同一源码行可能返回很多个盒子（表格行/换行拆行），按文字挑对。'''
        if not rectangles:
            return None
        if len(rectangles) == 1:
            return rectangles[0]
        source_norm = normalize(visible_source_text(source_text or ''))
        if len(source_norm) < 4:
            return rectangles[0]
        source_grams = {source_norm[index:index + 4]
                        for index in range(len(source_norm) - 3)}
        page_lines = {}
        best_rectangle = rectangles[0]
        best_score = -1.0
        best_position = None
        for rectangle in rectangles:
            page = rectangle.get('page')
            if not isinstance(page, int) or page < 1:
                continue
            if page not in page_lines:
                try:
                    page_lines[page] = self._get_pdf_text_lines(page - 1)
                except Exception:
                    page_lines[page] = []
            top = rectangle['v'] - rectangle['height']
            bottom = rectangle['v']
            left = rectangle['h']
            right = rectangle['h'] + rectangle['width']
            parts = []
            for text, box in page_lines[page]:
                x1, y1, x2, y2 = box
                center_y = (y1 + y2) / 2
                if (top - 2 <= center_y <= bottom + 2
                        and x2 >= left - 5 and x1 <= right + 5):
                    parts.append(text)
            candidate = normalize(''.join(parts))
            if len(candidate) < 4:
                score = 0.0
            else:
                candidate_grams = {candidate[index:index + 4]
                                   for index in range(len(candidate) - 3)}
                score = len(source_grams & candidate_grams) / len(
                    source_grams)
            position = (page, top, left)
            if (score > best_score + 1e-9
                    or (abs(score - best_score) <= 1e-9
                        and (best_position is None
                             or position < best_position))):
                best_score = score
                best_rectangle = rectangle
                best_position = position
        return best_rectangle

    def _forward_sync_diff_by_synctex(self, filename, cursor_line,
                                      source_text=''):
        '''latexdiff diff PDF 自带 SyncTeX：原源码行 → 影子 marked 行查询。'''
        meta = self._diff_synctex_meta()
        if meta is None:
            return False
        targets = synctex_forward_targets(meta, filename, cursor_line)
        if not targets:
            return False
        pdf_filename = meta.get('pdf')
        directory = meta.get('directory')
        rectangles = []
        seen = set()
        for shadow_path, marked_line in targets:
            try:
                found = synctex_query.query_rectangles(
                    shadow_path, pdf_filename, marked_line, directory)
            except Exception:
                found = []
            for rectangle in found or []:
                key = (
                    rectangle.get('page'),
                    round(rectangle.get('h', 0.0), 1),
                    round(rectangle.get('v', 0.0), 1),
                    round(rectangle.get('width', 0.0), 1),
                    round(rectangle.get('height', 0.0), 1),
                )
                if key in seen:
                    continue
                seen.add(key)
                rectangles.append(rectangle)
        if not rectangles:
            return False
        rectangle = self._pick_diff_synctex_rectangle(
            source_text, rectangles)
        if rectangle is None:
            return False
        if self._scroll_to_rectangle(rectangle, center=True):
            self.show_synctex_rectangles([rectangle])
            return True
        return False

    def forward_sync_diff(self, active_document, cursor_line=None):
        '''Diff 视图源码→PDF：SyncTeX 精确命中；旧 diff PDF 文本兜底。'''
        if not self.can_forward_sync_diff() or active_document is None:
            return False
        filename = active_document.get_filename()
        source_buffer = getattr(active_document, 'source_buffer', None)
        if not filename or source_buffer is None:
            return False
        if not isinstance(cursor_line, int) or isinstance(cursor_line, bool) \
                or cursor_line < 1:
            insert = source_buffer.get_iter_at_mark(
                source_buffer.get_insert())
            cursor_line = insert.get_line() + 1
        source_text = self._diff_source_line_text(
            active_document, cursor_line)
        if self._forward_sync_diff_by_synctex(
                filename, cursor_line, source_text or ''):
            return True
        prev_context, next_context = self._diff_source_context(
            active_document, cursor_line)
        visible = {}
        for index, rectangle in enumerate(self.visible_diff_rectangles()):
            visible[rectangle.get('n')] = index
        changes = (self.diff_result or {}).get('changes') or ()
        nearest = None
        exact = None
        for change in changes:
            if not isinstance(change, dict):
                continue
            change_n = change.get('n')
            if change_n not in visible:
                continue
            if not self._same_file_path(
                    self._resolve_diff_change_path(change.get('file')),
                    filename):
                continue
            line = change.get('line')
            if not isinstance(line, int) or isinstance(line, bool) or line < 1:
                continue
            end_line = line + self._diff_change_line_span(change)
            if line <= cursor_line <= end_line:
                distance = 0
                exact = (distance, visible[change_n])
                break
            elif cursor_line < line:
                distance = line - cursor_line
            else:
                distance = cursor_line - end_line
            if nearest is None or distance < nearest[0]:
                nearest = (distance, visible[change_n])
        if exact is not None:
            self.jump_to_diff_change(exact[1])
            return True
        if source_text is not None and has_matchable_source_text(source_text):
            if self._forward_sync_diff_by_text(
                    source_text, prev_context, next_context):
                return True
            # 有可见正文却匹配不上时不退回最近的改动块，避免跳到错误位置。
            return False
        if nearest is None:
            return False
        self.jump_to_diff_change(nearest[1])
        return True

    def _apply_pending_diff_jump(self):
        '''布局建好后补做进入 diff 视图时那一次定位（见 jump_to_diff_change）。'''
        if not self._pending_diff_jump:
            return
        self._pending_diff_jump = False
        index = self.diff_change_index
        visible = self.visible_diff_rectangles()
        if isinstance(index, int) and 0 <= index < len(visible):
            rectangle = visible[index]
            if self._scroll_to_rectangle(rectangle, center=True):
                self.show_synctex_rectangles([rectangle])

    def _apply_pending_view_anchor(self):
        '''几何变化重建布局后，把视野还原到原来的「页号 + 页内比例」。'''
        anchor, self._pending_view_anchor = self._pending_view_anchor, None
        if anchor is None or self.layout is None:
            return
        y = self.layout.get_offset_for_anchor(*anchor)
        content = self.view.content
        # 画布高度刚变，ScrolledWindow 的 vadjustment 上界要等下一次布局才更新；
        # 先按已知的新画布高度抬高上界，避免还原值被旧上界钳制（横向居中在
        # preview_zoom_manager 里用的是同一做法）。
        adjustment = content.adjustment_y
        adjustment.set_upper(max(self.layout.canvas_height,
                                 adjustment.get_upper()))
        self.scroll_to_position(content.scrolling_offset_x, y)

    @property
    def diff_result_usable(self):
        '''diff 结果是否存在**且可看**（diff PDF 没排出来的失败结果不算）。

        "能否进入 diff 模式"以此为准：失败结果仍保留在 diff_result 里
        （错误信息不丢），只是不作为可切换的内容。
        '''
        result = self.diff_result
        return result is not None and not result.get('failed')

    @property
    def diff_refreshing(self):
        return self._diff_refreshing

    def end_diff_review(self):
        '''清掉 Diff 结果与视图（Clear baseline 动作 / 文档关闭前）。

        清结果（视图落回正式 PDF），并停掉 JOB-diff 旁路构建——**但保留
        基线**。基线独立于视图生命周期，重开 Diff 时能立刻重算；旧实现
        在这里连基线一起清，于是"关掉就再也回不去"。

        显式丢弃基线是另一个动作（工具栏 Clear baseline / 新一轮取基线）。
        '''
        self.diff_result = None
        self.diff_rectangles = list()
        self.diff_change_index = None
        self._pending_diff_jump = False
        self._diff_refreshing = False
        if self.showing_diff_pdf:
            self.showing_diff_pdf = False
            self.load_pdf()
        self.add_change_code('diff_state_changed')
        build_system = getattr(self.document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is not None:
            diff_review.end_review()

    def init_backward_sync(self, x_offset, y_offset):
        # Typst 没有 SyncTeX：同步能力由 TypstBuildSystem 的 sync_backend
        # 决定。后端未就绪时静默忽略点击，不进入 LaTeX 的 synctex 查询链。
        if getattr(self.document, 'is_typst_document', lambda: False)():
            build_system = getattr(self.document, 'build_system', None)
            if build_system is None or not getattr(build_system, 'can_sync', False):
                _sync_debug('Typst 同步后端未就绪，不反查')
                return False
        if self.layout == None:
            _sync_debug('init_backward_sync: layout is None，不反查')
            return False
        if self.showing_diff_pdf:
            # Diff PDF 是旁路排版，没有正式 PDF 的 synctex；用改动块的
            # file/line 直接映射回源码（点中的就是一块 diff 高亮）。
            return self._diff_backward_sync(x_offset, y_offset)

        window_width = self.view.get_viewport_width()
        data = self.layout.get_page_number_and_offsets_by_document_offsets(x_offset, y_offset, window_width)
        if data is None:
            # Click in the gap between pages or outside the page margin: clamp to
            # the nearest page and page-local offsets。per-page 几何：找最近页
            # 并把 y_offset clamp 到该页范围内。
            n_pages = self.poppler_document.get_n_pages()
            page_idx = self.layout.get_page_by_offset(y_offset) - 1
            if page_idx < 0: page_idx = 0
            if page_idx >= n_pages: page_idx = n_pages - 1
            page_top = self.layout.get_page_top(page_idx)
            page_h_px = self.layout.get_page_height(page_idx)
            if page_top is None or page_h_px is None:
                return False
            page_w_px = self.layout.get_page_width(page_idx)
            if page_w_px is None:
                return False
            y_pixels = min(max(y_offset - page_top, 0), page_h_px)
            x_pixels = min(max(
                x_offset - self.layout.get_horizontal_margin(window_width), 0), page_w_px)
            page = page_idx
            x, y = self._displayed_to_unrotated(
                x_pixels, y_pixels, self.layout, page)
        else:
            page, x, y = data

        n_pages = self.poppler_document.get_n_pages()
        if page < 0 or page >= n_pages:
            _sync_debug('页号越界 page=%s n_pages=%s' % (page, n_pages))
            return False

        poppler_page = self.poppler_document.get_page(page)
        # per-page：x / y 是 un-rotated PDF 坐标，clamp 用该页尺寸。
        page_h_pdf = self.get_page_height(page)
        page_w_pdf = self.page_sizes[page][0]
        rect = Poppler.Rectangle()
        rect.x1 = max(min(x, page_w_pdf), 0)
        rect.y1 = max(min(y, page_h_pdf), 0)
        rect.x2 = max(min(x, page_w_pdf), 0)
        rect.y2 = max(min(y, page_h_pdf), 0)
        word = poppler_page.get_selected_text(Poppler.SelectionStyle.WORD, rect)
        context = poppler_page.get_selected_text(Poppler.SelectionStyle.LINE, rect)

        # Character-level refinement: locate the exact character under the
        # click point via Poppler's text layout. The 0-based offset within
        # the PDF line is later mapped to the source line (in build_system)
        # to align the cursor to the precise character, not just the line.
        pdf_line_offset, pdf_line_text = self._get_pdf_line_offset(poppler_page, x, y)

        _sync_debug('反查提交 page(1-based)=%s x=%.1f y=%.1f（直查，不经过 build mode）' % (
            page + 1, x, y))
        build_system = getattr(self.document, 'build_system', None)
        if getattr(self.document, 'is_typst_document', lambda: False)():
            # Typst 暂不支持反向同步（tinymist 预览协议未验证）：后端报告
            # 可同步也不反查，给一次提示，免得点了完全没反应。
            self._notify_backward_sync_failed(synctex_query.MISS_UNSUPPORTED)
            return True
        # 直查路径：后台线程 synctex edit → idle 跳转。编译期间也可用、
        # 无 build mode 往返（builder_backward_sync 旧路径闲置保留）。
        tex_filename = self.document.get_filename()
        if tex_filename is None or self.pdf_filename is None:
            return False
        # diff 视图在函数开头已走 _diff_backward_sync，不会到这里。
        build_system = getattr(self.document, 'build_system', None)
        # origins 快路径（PhiTeX viewer WS，逐字形源码映射）：比 synctex 精
        # 确到词、无行号失真（影子 gz 的整条修复/重定向链就是为治 synctex
        # 行号而存在），且**不需要** synctex 新鲜度门控——origins 由 watch
        # 从自己的构建数据现做，永远跟最新 settled 一致。同步等 ≤1s（交互
        # 语义即"等一下跳过去"）。拿不到就原样落回 synctex。
        if (build_system is not None and build_system.is_phitex_live_build()
                and build_system.viewer_client.connected):
            origin = build_system.query_origin_position(page, x, y)
            if origin is not None:
                _sync_debug('origins 反查命中 %s:%s（绕过 synctex）' % (
                    origin.get('name'), origin['line']))
                # 列号走 set_synctex_position 的字符精修通道（pdf_line_offset
                # + pdf_line_text）：两者同为源码行文本 ⇒ 恒等对齐 ⇒ 光标
                # 落在字形对应的精确字符上（origins 的 word-accuracy）。
                self._deliver_backward_sync(
                    {'filename': origin['filename'], 'line': origin['line'],
                     'column': origin.get('column'), 'offset': None,
                     'word': None, 'context': None,
                     'pdf_line_offset': origin.get('column'),
                     'pdf_line_text': origin.get('line_text'),
                     'exact': True}, None)
                return False
        # 影子 synctex 新鲜度门控：直查路径不经 can_sync，这里自行拦截，
        # 不拿陈旧影子 gz 跳转到错行。
        if build_system is not None and not build_system.synctex_is_fresh():
            toast.show(_('Sync data is being updated in the background. Try again in a moment.'), timeout=2)
            return False
        directory = synctex_query.synctex_directory_for_source(tex_filename, self.pdf_filename)
        pdf_filename = self.pdf_filename
        refinement = (word, context, pdf_line_offset, pdf_line_text)
        # 主线程预提取本页字形盒与 buffer 快照：phitex 数学区反查落
        # prose 时，后台线程用视觉块归属纠正落点（线程里不读 poppler/Gtk）。
        try:
            ok, glyphs = poppler_page.get_text_layout()
            glyph_rects = [(g.x1, g.y1, g.x2, g.y2) for g in glyphs] if ok else []
        except Exception:
            glyph_rects = []
        buffer = self.document.source_buffer
        active_lines = buffer.get_text(buffer.get_start_iter(),
                                       buffer.get_end_iter(), True).splitlines(keepends=True)
        document = self.document

        def _run():
            position = synctex_query.query_source_position(
                pdf_filename, page + 1, x, y, directory)
            reason = None
            if position is not None and position.get('reason') is not None:
                reason = position['reason']
                position = None
            refine = refinement
            if position is not None and glyph_rects:
                from setzer.ai_fix import pdf_annotation_mapper
                target = pdf_annotation_mapper.backward_math_redirect(
                    document, pdf_filename, page, x, y, position,
                    active_lines, glyph_rects, directory)
                if target is not None:
                    _sync_debug('phitex 数学区反查落行 %s，视觉归属重定向到 %s' % (
                        position['line'], target))
                    position = dict(position, line=target)
                    # 精修字段来自点击处 prose 文本，对数学行不再适用。
                    refine = (None, None, None, None)
            GLib.idle_add(self._deliver_backward_sync, position, refine, reason)

        threading.Thread(target=_run, daemon=True).start()
    
    def _deliver_backward_sync(self, position, refinement, reason=None):
        if position is not None:
            if refinement is None:
                # origins 快路径：逐字形映射，行号/文件都已精确，没有 synctex
                # 的"行号失真"概念——不走 PDF 行文本精修与词匹配，直接落点。
                position['line'] -= 1
                ServiceLocator.get_workspace().jump_to_synctex_position(
                    self.document, position)
                self.add_change_code('synctex_backward')
                return False
            (position['word'], position['context'],
             position['pdf_line_offset'], position['pdf_line_text']) = refinement
            position['line'] -= 1  # helper 1-based → set_synctex_position 0-based
            ServiceLocator.get_workspace().jump_to_synctex_position(self.document, position)
            # 通知独立窗口（若预览已 detach）present 主窗口，让用户看到跳转
            # 落点。
            self.add_change_code('synctex_backward')
            return False
        # 查询失败（无 .synctex.gz / 超时 / CLI 起不来）没有落点：不发
        # 'synctex_backward' 码——独立预览场景下不该无谓把主窗口抢到前台。
        # 但要让用户知道为什么没反应：点击落在图片/空白（no-position）仍
        # 保持安静，其余异常给一次节流提示。
        self._notify_backward_sync_failed(reason)
        return False

    def _notify_backward_sync_failed(self, reason=None):
        '''反查没落点时的唯一用户可见反馈（按原因节流）。

        普通 Ctrl+点击是很频繁的动作，逐次弹 toast 会变成噪音：`toast.show`
        按 key 节流，同一原因在窗口内只出现一次；缺件/超时等状态变化后
        文案不同，会再提示一次。no-position（点了图片、空白或无文本区域）
        属于正常结果，保持安静。
        '''
        if reason is None or reason == synctex_query.MISS_NO_POSITION:
            _sync_debug('反查无落点（reason=%s），不提示' % reason)
            return False
        if reason == synctex_query.MISS_TIMEOUT:
            message = _('Could not map to the source: the SyncTeX query timed out. Try again.')
        elif reason == synctex_query.MISS_NO_CLI:
            message = _('Could not map to the source: the synctex tool was not found.')
        elif reason == synctex_query.MISS_UNSUPPORTED:
            message = _('Could not map to the source: backward sync is not available for this document type.')
        else:
            message = _('Could not map to the source. Rebuild the document with SyncTeX enabled.')
        _sync_debug('反查失败提示 reason=%s' % reason)
        return toast.show(message, timeout=3,
                          key='backward_sync_failed:%s' % reason)

    def _get_pdf_line_offset(self, poppler_page, click_x, click_y):
        '''Return (char_offset, line_text) for the character closest to
        (click_x, click_y) within its PDF text line, or (None, None) when
        the text layout is unavailable.

        Poppler's get_text_layout() yields one Rectangle per character in
        get_text(), so the index of the clicked rectangle is also its index
        in the page text. Counting back to the previous newline gives the
        0-based offset within the line.
        '''
        try:
            layout = poppler_page.get_text_layout()
            if not layout or not layout[0]:
                return None, None
            rects = layout[1]
        except (TypeError, IndexError, AttributeError):
            return None, None
        if not rects:
            return None, None

        try:
            page_text = poppler_page.get_text()
        except Exception:
            return None, None
        # Layout must have one rect per character for index arithmetic to hold
        if len(rects) != len(page_text):
            return None, None

        # Find the visible character closest to the click point.
        # Compare by (x_distance, y_distance) so that when two lines both
        # contain the click x (rare, but possible near line boundaries), the
        # character on the actually-clicked line wins.
        best_idx = -1
        best_x_dist = float('inf')
        best_y_dist = float('inf')
        for i, r in enumerate(rects):
            # Skip zero-area rects (newlines, control chars with no glyph)
            if r.x2 <= r.x1 and r.y2 <= r.y1:
                continue
            # Vertical filter: only consider characters near the click line.
            # Use a tight tolerance (2pt) so adjacent text lines (typically
            # 3-4pt apart) don't bleed into each other.
            if click_y < r.y1 - 2 or click_y > r.y2 + 2:
                continue
            # Horizontal distance to this character
            if r.x1 <= click_x <= r.x2:
                x_dist = 0.0
            else:
                x_dist = min(abs(r.x1 - click_x), abs(r.x2 - click_x))
            y_dist = abs((r.y1 + r.y2) / 2 - click_y)
            if x_dist < best_x_dist or (x_dist == best_x_dist and y_dist < best_y_dist):
                best_x_dist = x_dist
                best_y_dist = y_dist
                best_idx = i

        if best_idx < 0:
            return None, None

        # Walk back to the line start in page_text
        line_start = best_idx
        while line_start > 0 and page_text[line_start - 1] != '\n':
            line_start -= 1
        line_end = best_idx
        while line_end < len(page_text) - 1 and page_text[line_end + 1] != '\n':
            line_end += 1

        raw_line = page_text[line_start:line_end + 1]
        raw_offset = best_idx - line_start

        # Poppler may return accented characters in decomposed (NFD) form
        # (e.g. 'é' as 'e' + U+0301), while the Gtk source buffer stores them
        # precomposed (NFC). Normalize to NFC so SequenceMatcher can align the
        # two texts character-by-character. The offset is mapped through by
        # normalizing the prefix up to the clicked position.
        line_text = unicodedata.normalize('NFC', raw_line)
        offset = len(unicodedata.normalize('NFC', raw_line[:raw_offset]))

        return offset, line_text

    def shutdown(self):
        '''文档关闭时由 Document.shutdown 调用。取消滚动减速动画的 timeout、
        synctex 高亮淡出动画、断开 settings 单例信号连接，防止回调在 widget
        已销毁后继续访问 adjustment/drawing_area 等已释放对象，以及 settings
        持有引用导致文档无法 GC。'''
        try:
            self.annotations.shutdown()
        except AttributeError:
            pass
        try:
            self.diff_badges.shutdown()
        except AttributeError:
            pass
        try:
            self.view.content.cancel_deceleration()
        except AttributeError:
            pass
        try:
            self.presenter.cancel_fade_loop()
        except AttributeError:
            pass
        try:
            self.controller._stop_area_auto_scroll()
        except AttributeError:
            pass
        try:
            self.controller.shutdown()
        except AttributeError:
            pass
        self._stop_external_pdf_monitor()
        self._cancel_pdf_load_retry()
        self._pdf_load_retry_armed = False
        # 主动释放大对象，即使文档仍被延迟回调或关闭栈短暂引用。
        for cache_name in (
                '_text_layout_cache', '_text_layout_line_cache',
                '_text_ink_raster_cache', '_text_ink_profile_cache',
                '_text_ink_profile_pages', '_text_ink_box_cache',
                '_text_selection_page_cache', '_block_cache',
                '_area_image_rects_cache'):
            cache = getattr(self, cache_name, None)
            if cache is not None:
                cache.clear()
        presenter = getattr(self, 'presenter', None)
        if presenter is not None:
            for cache_name in (
                    '_selection_overlay_cache', '_synctex_overlay_cache',
                    '_block_overlay_cache', '_area_overlay_cache',
                    '_diff_overlay_cache'):
                cache = getattr(presenter, cache_name, None)
                if cache is not None:
                    cache.clear()
        try:
            self.document.settings.disconnect('settings_changed', self._settings_callback)
        except (TypeError, KeyError, AttributeError):
            pass
