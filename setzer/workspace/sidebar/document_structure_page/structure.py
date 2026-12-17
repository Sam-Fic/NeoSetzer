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
from gi.repository import Adw, Gtk, Gdk
from setzer.app.ui_zoom import UIZoomManager

import setzer.workspace.sidebar.document_structure_page.structure_viewgtk as structure_section_view
from setzer.document.parser.structure_numbering import format_structure_title


class StructureSection(object):

    def __init__(self, data_provider):
        self.data_provider = data_provider
        self.data_provider.connect('data_updated', self.update_items)
        self.data_provider.connect('cursor_position_changed', self.on_cursor_position_changed)
        self.data_provider.connect('document_changed', self.on_document_changed)
        # 跟踪当前文档，用于在切换时保存旧文档的折叠状态
        self._current_document = None

        # frame 是 Beamer 中可导航的叶节点：置于既有章节层级之后，既能
        # 归属到当前 section，又不会把随后出现的 subsection 误作其子节点。
        self.levels = {'part': 0, 'chapter': 1, 'section': 2, 'subsection': 3, 'subsubsection': 4, 'paragraph': 5, 'subparagraph': 6, 'frame': 7, 'file': 8,
                       'typst1': 0, 'typst2': 1, 'typst3': 2, 'typst4': 3, 'typst5': 4, 'typst6': 5}
        # 重命名标题 / 升降级命令会改写 LaTeX 命令名与花括号参数，不能用于
        # Typst 的 ``= Title`` 行标题（否则可能找到后文代码里的 ``{``）。
        self.latex_section_types = frozenset({
            'part', 'chapter', 'section', 'subsection', 'subsubsection',
            'paragraph', 'subparagraph',
        })

        # 文档结构图标统一改用系统自带（Adwaita）symbolic 图标，
        # 避免应用自带的 section/file 等图标样式不统一且观感较差。
        self.icon_map = {
            'part': 'view-paged-symbolic',
            'chapter': 'bookmark-new-symbolic',
            'section': 'view-list-symbolic',
            'frame': 'x-office-presentation-symbolic',
            'subsection': 'view-list-bullet-symbolic',
            'subsubsection': 'view-list-ordered-symbolic',
            'paragraph': 'format-justify-left-symbolic',
            'subparagraph': 'insert-text-symbolic',
            'file': 'text-x-generic-symbolic',
            'figure': 'image-x-generic-symbolic',
            'table': 'view-grid-symbolic',
            'equation': 'accessories-calculator-symbolic',
            'typst1': 'view-paged-symbolic',
            'typst2': 'bookmark-new-symbolic',
            'typst3': 'view-list-symbolic',
            'typst4': 'view-list-bullet-symbolic',
            'typst5': 'view-list-ordered-symbolic',
            'typst6': 'format-justify-left-symbolic',
        }

        self.view = structure_section_view.StructureSectionView(self)

        self.nodes = list()
        self.nodes_in_line = list()
        # 子树折叠状态：以节节点稳定偏移（block[0]）为 key，记录已折叠（收起
        # 子节点）的节点集合。跨 update_items 重建时节点对象被重建，但偏移稳定，
        # 故折叠状态可保留；节点消失后其偏移残留在集合内无害（体积小、仅作查表）。
        self.collapsed = set()
        self._row_map = dict()
        self._current_highlight_row = None
        # 高亮短路缓存：记录上次高亮的节节点及其行区间。cursor_position_changed
        # 在每次光标移动时触发，绝大多数按键光标仍在同一节内，target_node 不变。
        # 原实现每次都线性扫描全部 nodes_in_line 并 remove/add css class。改为：
        # 若新行号仍落在 [last_line, next_line) 区间内，直接跳过。
        self._last_highlight_doc = None
        self._last_highlight_node = None
        self._last_highlight_line = None
        self._next_highlight_line = None

        # 滚动跟随：监听活跃文档的纵向 adjustment，光标不动、仅滚动正文时
        # 也把高亮切到视口顶部所在的节（与 sticky scroll 的"可见首行"判定
        # 同源）。文档切换时迁移订阅。
        self._scroll_document = None
        self._scroll_adjustment = None
        self._scroll_handler_id = None
        self.data_provider.workspace.connect('new_active_document', self.on_active_document_changed)
        self._sync_scroll_subscription()

    def on_active_document_changed(self, workspace, document=None):
        self._sync_scroll_subscription()

    def _sync_scroll_subscription(self):
        '''把滚动监听挂到当前活跃文档的编辑器视口上。'''
        document = self.data_provider.workspace.active_document
        if document is self._scroll_document:
            return
        self._disconnect_scroll_subscription()
        self._scroll_document = document
        if document is None:
            return
        view = getattr(document, 'view', None)
        scrolled = getattr(view, 'scrolled_window', None)
        if scrolled is None:
            return
        self._scroll_adjustment = scrolled.get_vadjustment()
        self._scroll_handler_id = self._scroll_adjustment.connect(
            'value-changed', self.on_view_scroll)

    def _disconnect_scroll_subscription(self):
        if self._scroll_adjustment is not None and self._scroll_handler_id is not None:
            try:
                self._scroll_adjustment.disconnect(self._scroll_handler_id)
            except (TypeError, RuntimeError):
                pass
        self._scroll_adjustment = None
        self._scroll_handler_id = None

    def on_view_scroll(self, adjustment):
        '''视口滚动：按可见范围更新高亮。

        光标仍在视口内时沿用光标所在的节——打字触发的自动滚动不应把
        高亮甩到视口顶部的父节；光标滚出视口（纯浏览式滚动）时改跟
        可见首行，与 sticky scroll 的判定同源。
        '''
        document = self._scroll_document
        view = getattr(document, 'view', None)
        source_view = getattr(view, 'source_view', None)
        if source_view is None:
            return
        top_line = source_view.get_line_at_y(adjustment.get_value())[0].get_line()
        line_number = top_line
        cursor_line = self._cursor_line(document)
        page_size = adjustment.get_page_size()
        if cursor_line is not None and page_size > 0:
            bottom_line = source_view.get_line_at_y(
                adjustment.get_value() + page_size)[0].get_line()
            if top_line <= cursor_line <= bottom_line:
                line_number = cursor_line
        self.highlight_current_section(line_number, document)

    def _cursor_line(self, document):
        buffer = getattr(document, 'source_buffer', None)
        if buffer is None:
            return None
        return buffer.get_iter_at_offset(
            buffer.get_property('cursor-position')).get_line()

    def on_row_activated(self, row):
        node = row.item_data
        if node is None:
            return

        item = node['item']
        document = item[0]
        line_number = item[1]
        if document is None:
            filename = item[3]
            document = self.data_provider.workspace.open_document_by_filename(filename)
        # open_document_by_filename 可能返回 None（文件不存在/无法打开），
        # 此时不能继续 set_active_document/place_cursor，否则 AttributeError。
        if document is None:
            return
        self.data_provider.workspace.set_active_document(document)
        document.reveal_line(line_number, mode='top', grab_focus=True)

    def register_row(self, row, node):
        '''以 (文档, 稳定偏移) 为键登记行。

        键不用 id(node)：update_items 每次全量重建节点对象，而 populate 可能
        因签名命中跳过行重建——id 键会随即失配，且被释放节点的 id 还可能被
        新节点复用。(文档 id, offset) 跨重建稳定，行未重建时登记依旧有效。
        '''
        self._row_map[(id(node['item'][0]), node['offset'])] = row

    def on_document_changed(self, data_provider, new_document=None):
        """文档切换时，保存旧文档的折叠状态并加载新文档的。

        Observable 在 add_change_code 的 parameter 为 None 时只回调 self，
        因此文档关到空时这里只会收到 data_provider 一个实参。
        """
        # 保存旧文档的折叠状态
        if self._current_document is not None:
            self._current_document.collapsed_sections = set(self.collapsed)
        # 加载新文档的折叠状态
        if new_document is not None:
            self.collapsed = set(new_document.collapsed_sections)
        else:
            self.collapsed = set()
        self._current_document = new_document
        # 最后文档关闭不发 new_active_document(None)；在这里同步断开旧
        # editor adjustment，避免滚动信号和 _scroll_document 继续持有它。
        self._sync_scroll_subscription()

    def toggle_node(self, offset):
        '''折叠/展开某个有子节点的节。offset 为节点稳定偏移（block[0]）。

        仅翻转折叠集合并重建可见行；不重建模型树，故节点对象、折叠状态、
        行映射的 id 引用均保持稳定。重建后重置高亮缓存并重新应用当前节高亮，
        使新行获得 accent 类。
        '''
        if offset in self.collapsed:
            self.collapsed.discard(offset)
        else:
            self.collapsed.add(offset)

        # 同步到文档对象的 collapsed_sections，以便持久化
        if self.data_provider.document is not None:
            self.data_provider.document.collapsed_sections = set(self.collapsed)

        # 行将被重建，旧 row 失效：清空高亮缓存，避免向已销毁行 remove/add css。
        self._current_highlight_row = None
        self._last_highlight_doc = None
        self._last_highlight_node = None
        self._last_highlight_line = None
        self._next_highlight_line = None

        self.view.populate()

        if self.data_provider.document is not None:
            self.on_cursor_position_changed(self.data_provider, self.data_provider.document)

    def on_cursor_position_changed(self, data_provider, document):
        if document is None:
            return
        line_number = document.source_buffer.get_iter_at_offset(
            document.source_buffer.get_property('cursor-position')).get_line()
        self.highlight_current_section(line_number, document)

    def highlight_current_section(self, line_number, document):
        # 同节内移动短路：光标仍在上次高亮节的行区间内时 target_node 不变，
        # 跳过线性扫描与 css class 操作。
        if (self._last_highlight_doc is document and
                self._last_highlight_node is not None and
                self._last_highlight_line <= line_number < self._next_highlight_line):
            return

        target_node = None
        next_line = float('inf')
        for node in self.nodes_in_line:
            node_doc = node['item'][0]
            node_line = node['item'][1]
            if node_doc is document and node_line <= line_number:
                target_node = node
            elif node_doc is not None and node_doc is not document:
                continue
            elif node_doc is document and node_line > line_number:
                next_line = node_line
                break

        if self._current_highlight_row is not None:
            self._current_highlight_row._cursor_row = False
            self._current_highlight_row = None

        if target_node is not None:
            row = self._row_map.get((id(target_node['item'][0]), target_node['offset']))
            if row is not None:
                # 光标跟随改用行属性标记（_cursor_row），不再挂 accent css 类：
                # 树行外观统一到 Adw.Sidebar 的官方中性选中后，css 类不再承载
                # "当前项"语义，选中行本身即指示。光标跟随行变化时同步选中，
                # 否则侧栏高亮与编辑器所在节脱节（accent 类退役后选中式指示
                # 的唯一实时同步点；只在本分支触发，同节内移动被上方短路）。
                row._cursor_row = True
                self._current_highlight_row = row
                self.view.sync_selection_to_cursor_row()
            self._last_highlight_doc = document
            self._last_highlight_node = target_node
            self._last_highlight_line = target_node['item'][1]
            self._next_highlight_line = next_line
        else:
            self._last_highlight_doc = document
            self._last_highlight_node = None
            self._last_highlight_line = None
            self._next_highlight_line = None

    def _append_include_blocks(self, inc, blocks):
        '''将一个 include 的 blocks 追加到 blocks 列表。

        include 有两种情况：
        - ``inc['document']`` 非 None：include 的文档已打开，从其 parser
          取 blocks 并追加。每个 block 追加 document 引用到 block[6]
          （长度 < 7 时 append，幂等防重复追加）。
        - ``inc['document']`` 为 None：include 文件未打开（找不到/未加载），
          创建 file_block 占位。用 inc['offset'] 作为 block[0] 保证唯一性
          （原代码 block[0]=0 导致多个 file_block 在 sections dict 中互相覆盖）。
        '''
        if inc['document'] is not None:
            for block_included in inc['document'].parser.symbols['blocks']:
                # block 固定 6 个元素，document 引用统一放在索引 6（最后一位）。
                # 少数 block（如 preamble）长度 < 6，先把缺失的中间槽位补齐到 6，
                # 再在 6 处写入 document，绝不能覆盖 block[5]（标题文本）。
                if len(block_included) < 6:
                    block_included.extend([None] * (6 - len(block_included)))
                if len(block_included) < 7:
                    block_included.append(inc['document'])
                blocks.append(block_included)
        else:
            file_block = [inc['offset'], 0, 0, 0, 'file', inc['filename'], inc['document']]
            blocks.append(file_block)

    def _collect_structure_sections(self, blocks):
        '''把 parser blocks 过滤成按出现顺序、以 offset 为键的结构节点。'''
        sections = dict()
        last_line = -1
        for block in blocks:
            is_file = block[4] == 'file'
            # 同一行可能产生重复标题，普通标题仍沿用相邻行去重。未打开的
            # include 占位 block 行号都是 0，若对 file 也套用该规则，第一个
            # 之后的连续 include 会被全部丢弃。
            if (block[1] is not None and block[4] in self.levels
                    and (is_file or block[2] != last_line)):
                # 用 offset 标识节点，重解析后仍然稳定。
                sections[block[0]] = {
                    'document': block[6],
                    'offset_start': block[0],
                    'starting_line': block[2],
                    'block': block,
                }
                last_line = block[2]
        return sections

    #@timer
    def update_items(self, *params):
        # 确保 _current_document 与 data_provider.document 同步
        # 这处理了在 data_updated 信号之前发生的文档切换
        if self._current_document is not self.data_provider.document:
            self.on_document_changed(self.data_provider, self.data_provider.document)

        if self.data_provider.document is None:
            # 隐藏的 Structure 列表也必须释放 nodes/row map 中的 Document
            # 引用；无文档状态页本身不会销毁这些行和模型。
            self.nodes = list()
            self.nodes_in_line = list()
            self._row_map.clear()
            self._current_highlight_row = None
            self._last_highlight_doc = None
            self._last_highlight_node = None
            self.view._ctx_node = None
            self.view.clear_rows()
            self.view.set_empty_state_visible(True)
            return

        # 用游标 include_idx 推进而非 del(includes[0])：后者每次删除需把
        # 剩余元素整体前移，N 个 include 的合并复杂度退化为 O(N²)。
        includes = self.data_provider.get_includes()
        include_idx = 0
        include_count = len(includes)
        blocks = list()
        for block in self.data_provider.document.parser.symbols['blocks']:
            # 处理 offset 在当前 block 之前的 include（按文档顺序交错合并）。
            while include_idx < include_count and includes[include_idx]['offset'] < block[0]:
                self._append_include_blocks(includes[include_idx], blocks)
                include_idx += 1
            # block 固定 6 个元素，document 引用统一放在索引 6（最后一位）。
            # 少数 block（如 preamble）长度 < 6，先把缺失的中间槽位补齐到 6，
            # 再在 6 处写入 document，绝不能覆盖 block[5]（标题文本）。
            if len(block) < 6:
                block.extend([None] * (6 - len(block)))
            if len(block) < 7:
                block.append(self.data_provider.document)
            blocks.append(block)

        # 处理所有 block 之后的尾部 include（报告曾误判为死代码，实则必要：
        # 没有 block 的 offset 大于这些 include 时，上面的内层 while 不会处理它们）。
        while include_idx < include_count:
            self._append_include_blocks(includes[include_idx], blocks)
            include_idx += 1

        sections = self._collect_structure_sections(blocks)

        nodes = list()
        nodes_in_line = list()
        # 动态生成 predecessor 字典：levels 有 N 个层级就初始化 N 个 None，
        # 避免硬编码 8 个后新增层级时遗漏更新。
        predecessor = {i: None for i in range(len(self.levels))}
        for section in sections.values():
            section_type = section['block'][4]
            level = self.levels[section_type]
            document = section['document']
            metadata = (document.parser.symbols.get('block_metadata', {})
                        if document is not None else {})
            number = metadata.get(section['offset_start'], {}).get('number')
            # 保留本地修复：block[5] 可能为 None（如 preamble），需加保护避免崩溃。
            title = ' '.join((section['block'][5] or '').splitlines())
            node = {
                'item': [
                    document,
                    section['starting_line'],
                    self.icon_map.get(section_type, 'text-x-generic-symbolic'),
                    format_structure_title(title, number),
                ],
                'children': list(),
                'offset': section['offset_start'],
                'block': section['block'],
            }
            if predecessor[level] == None:
                nodes.append(node)
            else:
                predecessor[level]['children'].append(node)
            nodes_in_line.append(node)

            for i in range(level + 1, len(self.levels)):
                predecessor[i] = node

        self.nodes_in_line = nodes_in_line
        self.nodes = nodes
        # 节点对象每次全量重建，但 populate 可能因签名命中跳过行重建：行上
        # 残留的 _cursor_row 标记必须显式清掉（_current_highlight_row 置 None
        # 后无人在下轮高亮时清理，残留标记会让 _find_cursor_row 命中旧行）。
        if self._current_highlight_row is not None:
            self._current_highlight_row._cursor_row = False
            self._current_highlight_row = None
        # _row_map 不在此清除：键为 (文档, 稳定偏移)，行未重建时登记依旧有效；
        # 真正的行重建由 populate 的重建路径自行清空并重新登记。
        # 节点已重建，旧的 _last_highlight_node 引用失效，重置缓存强制下次全量扫描。
        self._last_highlight_doc = None
        self._last_highlight_node = None
        self._last_highlight_line = None
        self._next_highlight_line = None
        self.view.populate()
        self._refresh_row_item_data()
        if self.data_provider.document is not None:
            self.on_cursor_position_changed(self.data_provider, self.data_provider.document)

    def _refresh_row_item_data(self):
        '''把重建后的最新节点同步回现存行。

        populate 签名命中跳过行重建时，行的 item_data 仍指向上一轮节点，其
        starting_line 已因上方编辑整体平移——点击行会落到旧行号，光标落点
        与高亮节对不上。行身份由 (文档, offset) 决定，此处按键把新节点写回
        行，行对象与外观保持不变；重建路径下 add_nodes 已写入新节点，此处
        赋值幂等。
        '''
        for node in self.nodes_in_line:
            row = self._row_map.get((id(node['item'][0]), node['offset']))
            if row is not None:
                row.item_data = node

    def _get_document_for_node(self, node):
        document = node['item'][0]
        if document is None:
            filename = node['item'][3]
            document = self.data_provider.workspace.open_document_by_filename(filename)
        return document

    def _copy_to_clipboard(self, text):
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set(text)

    def find_label_for_node(self, node):
        block = node.get('block', None)
        if block is None:
            return None
        document = self._get_document_for_node(node)
        if document is None:
            return None
        # Labels are stored as [label_name, offset]
        labels = document.parser.symbols.get('labels_with_offset', [])
        start_offset = block[0]
        end_offset = block[1] if block[1] is not None else document.source_buffer.get_end_iter().get_offset()
        for label_name, label_offset in labels:
            if start_offset <= label_offset < end_offset:
                return label_name
        return None

    def copy_title(self, node):
        block = node.get('block', None)
        if block is None:
            return
        title = block[5] if len(block) > 5 else ''
        self._copy_to_clipboard(title)

    def copy_ref(self, node):
        label_name = self.find_label_for_node(node)
        if label_name is None:
            return
        self._copy_to_clipboard('\\ref{' + label_name + '}')

    def copy_label(self, node):
        label_name = self.find_label_for_node(node)
        if label_name is None:
            return
        self._copy_to_clipboard('\\label{' + label_name + '}')

    def rename_section(self, node):
        block = node.get('block', None)
        if (block is None
                or block[4] not in self.latex_section_types):
            return
        document = self._get_document_for_node(node)
        if document is None:
            return
        old_title = block[5] or ''
        label_name = self.find_label_for_node(node)
        old_label = label_name

        dialog = Adw.AlertDialog(heading=_('Rename Section'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('rename', _('Rename'))
        dialog.set_response_appearance('rename', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('rename')
        dialog.set_close_response('cancel')

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))

        title_label = Gtk.Label(label=_('Title:'))
        title_label.set_halign(Gtk.Align.START)
        content_box.append(title_label)

        title_entry = Gtk.Entry()
        title_entry.set_text(old_title)
        title_entry.set_activates_default(True)
        content_box.append(title_entry)

        label_entry = None
        if label_name is not None:
            label_label = Gtk.Label(label=_('Label:'))
            label_label.set_halign(Gtk.Align.START)
            content_box.append(label_label)

            label_entry = Gtk.Entry()
            label_entry.set_text(label_name)
            content_box.append(label_entry)

        dialog.set_extra_child(content_box)

        dialog.choose(
            self.view.get_root(), None,
            lambda d, result: self._on_rename_response(
                d, result, title_entry, label_entry, block, document, old_title, old_label))

    def _on_rename_response(self, dialog, result, title_entry, label_entry, block, document, old_title, old_label):
        if dialog.choose_finish(result) != 'rename':
            return
        # 确认框期间若发生外部重载/编辑，旧 offset 可能已指向别的章节；
        # 在改任何文字之前中止，避免把新文档的第一个花括号参数替换掉。
        if not self._section_at_offset_matches(
                document.source_buffer, block[0], block[4], old_title):
            return

        new_title = title_entry.get_text().strip()
        new_label = label_entry.get_text().strip() if label_entry is not None else None

        # Rename label FIRST (offsets are still valid before title edit)
        if new_label is not None and old_label is not None and new_label != old_label:
            self._rename_label_in_document(document, old_label, new_label)
            self._update_label_references(old_label, new_label)

        # Then update section title
        if new_title != old_title:
            self._update_section_title(document, block, new_title)

    @staticmethod
    def _find_braced_argument(buffer, command_offset):
        '''Return (open, after_close) iters for the first {...} after an offset.

        The returned end includes the closing brace. Using it for replacement
        avoids the old delete range that stopped *before* ``}`` and left a
        stray closing brace in the document.
        '''
        start = buffer.get_iter_at_offset(max(0, command_offset))
        result = start.forward_search(
            '{', Gtk.TextSearchFlags.VISIBLE_ONLY, None)
        if result is None:
            return None
        open_brace = result[0]
        close_brace = open_brace.copy()
        depth = 1
        close_brace.forward_char()
        while depth > 0 and not close_brace.is_end():
            ch = close_brace.get_char()
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
            close_brace.forward_char()
        if depth != 0:
            return None
        return open_brace, close_brace

    def _update_section_title(self, document, block, new_title):
        argument = self._find_braced_argument(
            document.source_buffer, block[0])
        if argument is None:
            return
        open_brace, after_close = argument
        with document.user_action_group():
            open_offset = open_brace.get_offset()
            document.source_buffer.delete(open_brace, after_close)
            insertion = document.source_buffer.get_iter_at_offset(open_offset)
            document.source_buffer.insert(
                insertion, '{' + new_title + '}')

    def _rename_label_in_document(self, document, old_label, new_label):
        import re
        labels_with_offset = document.parser.symbols.get('labels_with_offset', [])
        matches = [label_offset
                   for label_name, label_offset in labels_with_offset
                   if label_name == old_label]
        # 同一文档可能有多个同名 label。从后往前改，前面的旧 offset 不受
        # 后续文本长度变化影响；否则第一次改名后后续定位会漂移并吞掉正文。
        for label_offset in sorted(matches, reverse=True):
            buffer = document.source_buffer
            argument = self._find_braced_argument(buffer, label_offset)
            if argument is None:
                continue
            open_brace, after_close = argument
            command_start = buffer.get_iter_at_offset(max(0, label_offset))
            prefix = buffer.get_text(command_start, open_brace, True)
            if re.fullmatch(r'\\label\s*', prefix) is None:
                continue
            title_start = open_brace.copy()
            title_start.forward_char()
            title_end = after_close.copy()
            title_end.backward_char()
            if buffer.get_text(title_start, title_end, True) != old_label:
                continue
            with document.user_action_group():
                open_offset = open_brace.get_offset()
                document.source_buffer.delete(open_brace, after_close)
                insertion = document.source_buffer.get_iter_at_offset(open_offset)
                document.source_buffer.insert(
                    insertion, '{' + new_label + '}')

    def _update_label_references(self, old_label, new_label):
        import re
        # 直接在全文上匹配完整命令。旧实现只向前回看 5 个字符，\eqref{ 有
        # 7 个字符、\pageref{/\autoref{ 更长，因此这些引用永远不会被改名。
        pattern = re.compile(
            r'\\(?:ref|eqref|pageref|autoref)\{'
            + re.escape(old_label) + r'\}')
        all_docs = self.data_provider.workspace.open_documents
        for doc in all_docs:
            buffer = doc.source_buffer
            text = doc.get_all_text()
            matches = list(pattern.finditer(text))
            if not matches:
                continue
            with doc.user_action_group():
                # 从后往前替换，前面的 match offset 保持有效。
                for match in reversed(matches):
                    command = match.group(0).split('{', 1)[0]
                    new_text = command + '{' + new_label + '}'
                    start = buffer.get_iter_at_offset(match.start())
                    end = buffer.get_iter_at_offset(match.end())
                    buffer.delete(start, end)
                    buffer.insert(
                        buffer.get_iter_at_offset(match.start()), new_text)

    def delete_section(self, node):
        block = node.get('block', None)
        if block is None or block[4] == 'frame':
            return
        document = self._get_document_for_node(node)
        if document is None:
            return

        start_offset = block[0]
        section_type = block[4]
        old_title = block[5] if len(block) > 5 else None

        dialog = Adw.AlertDialog(
            heading=_('Delete Section?'),
            body=_('This action cannot be undone'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('delete', _('Delete'))
        dialog.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')

        dialog.choose(
            self.view.get_root(), None,
            lambda d, result: self._on_delete_response(
                d, result, document, start_offset, section_type, old_title))

    def _on_delete_response(self, dialog, result, document, start_offset,
                            section_type, old_title):
        if dialog.choose_finish(result) != 'delete':
            return
        # 确认框打开期间外部修改可能触发自动重载，旧 offset 已指向完全不同
        # 的正文。先确认原位置仍是同一个章节命令与标题，否则放弃删除。
        buffer = document.source_buffer
        if not self._section_at_offset_matches(
                buffer, start_offset, section_type, old_title):
            return
        start_iter = buffer.get_iter_at_offset(start_offset)
        end_iter = self._find_section_delete_end(
            document, start_offset, section_type)
        if end_iter is None:
            return
        with document.user_action_group():
            buffer.delete(start_iter, end_iter)

    def _section_at_offset_matches(self, buffer, offset, section_type, old_title):
        import re
        if not isinstance(section_type, str):
            return False
        start = buffer.get_iter_at_offset(max(0, offset))
        argument = self._find_braced_argument(buffer, offset)
        if argument is None:
            return False
        open_brace, after_close = argument
        prefix = buffer.get_text(start, open_brace, True)
        if re.fullmatch(
                r'\\' + re.escape(section_type) + r'\*?\s*', prefix) is None:
            return False
        if old_title is None:
            return True
        title_start = open_brace.copy()
        title_start.forward_char()
        title_end = after_close.copy()
        title_end.backward_char()  # after_close 指向右花括号之后
        return buffer.get_text(title_start, title_end, True) == old_title

    def _find_section_delete_end(self, document, start_offset, section_type):
        '''Find the next same-or-higher level heading after ``start_offset``.

        Falls back to the end of the document environment. Recomputing this
        from the current buffer after confirmation avoids applying a stale
        parser block end to reloaded text.
        '''
        if section_type not in self.levels:
            return None
        level = self.levels[section_type]
        text = document.get_all_text()
        parser = document.parser
        heading_regex = getattr(parser, '_section_command_regex', None)
        if heading_regex is None:
            return None
        mask = getattr(parser, 'mask_comments_and_verbatim', None)
        search_text = mask(text) if callable(mask) else text
        argument = self._find_braced_argument(
            document.source_buffer, start_offset)
        search_start = argument[1].get_offset() if argument is not None else start_offset + 1
        for match in heading_regex.finditer(search_text, search_start):
            other_type = match.group(1)
            if (other_type in self.levels
                    and self.levels[other_type] <= level):
                # 匹配串包含标题的开括号；返回值仍指向命令起点。
                return document.source_buffer.get_iter_at_offset(match.start())
        end_document = search_text.rfind('\\end{document}')
        if end_document > start_offset:
            return document.source_buffer.get_iter_at_offset(end_document)
        return document.source_buffer.get_end_iter()

    def promote_section(self, node):
        block = node.get('block', None)
        if (block is None
                or block[4] not in self.latex_section_types):
            return
        document = self._get_document_for_node(node)
        if document is None:
            return

        current_level = self.levels[block[4]]
        latex_levels = sorted(
            self.levels[name] for name in self.latex_section_types)
        if current_level <= latex_levels[0]:
            return

        types_by_level = {self.levels[name]: name
                           for name in self.latex_section_types}
        new_type = types_by_level[current_level - 1]
        self._change_section_command(document, block, new_type)

    def demote_section(self, node):
        block = node.get('block', None)
        if (block is None
                or block[4] not in self.latex_section_types):
            return
        document = self._get_document_for_node(node)
        if document is None:
            return

        current_level = self.levels[block[4]]
        latex_levels = sorted(
            self.levels[name] for name in self.latex_section_types)
        if current_level >= latex_levels[-1]:
            return

        types_by_level = {self.levels[name]: name
                           for name in self.latex_section_types}
        new_type = types_by_level[current_level + 1]
        self._change_section_command(document, block, new_type)

    def _change_section_command(self, document, block, new_type):
        old_type = block[4]
        start_offset = block[0]

        start_iter = document.source_buffer.get_iter_at_offset(start_offset)
        end_iter = start_iter.copy()
        # Find the opening brace
        brace_iter = start_iter.copy()
        result = brace_iter.forward_search('{', Gtk.TextSearchFlags.VISIBLE_ONLY, None)
        if result is None:
            return
        end_iter = result[0]

        old_command_text = document.source_buffer.get_text(start_iter, end_iter, True)
        new_command_text = old_command_text.replace('\\' + old_type, '\\' + new_type)
        if new_command_text == old_command_text:
            # Try with different backslash handling
            new_command_text = '\\' + new_type

        with document.user_action_group():
            # 记录偏移后重新取迭代器：buffer 被修改后既有迭代器失效
            # （GTK 会报 "Invalid text buffer iterator" 警告），不能复用。
            delete_offset = start_iter.get_offset()
            document.source_buffer.delete(start_iter, end_iter)
            document.source_buffer.insert(
                document.source_buffer.get_iter_at_offset(delete_offset),
                new_command_text)
