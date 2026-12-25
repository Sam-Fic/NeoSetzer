#!/usr/bin/env python3
# coding: utf-8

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

"""每文档的 AI 批注模型（选区 → 批注 → 发送给 Agent）。

仿 bookmarks 的 Observable 模式：批注用一对 Gtk.TextMark 锚定选区
（start 左重力 / end 右重力），编辑时自动跟随；高亮用匿名 TextTag
（半透明琥珀色背景），随缓冲区编辑自动伸缩。

批注随文档状态持久化（DocumentSettings），重启后按内容锚点重锚恢复；
选区被删空（start == end）或 mark 失效（如外部重载整段替换文本）时
自动移除批注。
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib

from setzer.app.color_manager import ColorManager
from setzer.ai_fix.annotation_images import normalize_images
from setzer.ai_fix.presets import (
    annotation_preset_display_name,
    canonical_annotation_preset_reference,
)
from setzer.helpers.observable import Observable


# 批注高亮背景：主题 warning 语义色叠半透明（明暗 / 高对比度主题自动适配），
# 取色不可用时退回原琥珀色。
_HIGHLIGHT_ALPHA = 0.25
_HIGHLIGHT_ALPHA_HC = 0.35
_HIGHLIGHT_FALLBACK = 'rgba(245, 194, 17, 0.25)'

# update() 的"未传入"哨兵：preset=None 是合法值（自定义，无预制指令），
# 不能用 None 区分"不改"与"改成自定义"。
_UNSET = object()


class AiAnnotations(Observable):
    """Manages AI annotations (commented selections) for a single document."""

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.source_buffer = document.source_buffer
        self._settings = getattr(document, 'settings', None)
        self._settings_connected = False
        if self._settings is not None:
            self._settings.connect('settings_changed', self.on_settings_changed)
            self._settings_connected = True

        # 批注 dict 列表（按添加顺序）：id 是文档局部主键，number 是
        # Workspace 分配的可见编号（删除后不回收）；marks 锚定选区，
        # pdf_anchor 可选保存 PDF 选区批注的原始位置。
        self._annotations = list()
        self._next_id = 1
        self._next_number = 1
        self._number_allocator = None
        self._sweep_idle_id = None
        # 懒加载文档内容就绪前收到的持久化批注数据，暂存待 _load_file_content
        # 载入内容后按内容重锚应用。
        self._pending_restore = None

        rgba = self._highlight_rgba()
        # 匿名 tag：避免与 tag table 中既有命名 tag 冲突。
        self._tag = self.source_buffer.create_tag(None, background_rgba=rgba)
        # 主题 / 高对比度切换后刷新高亮底色（色值来自主题语义色）。
        style_manager = Adw.StyleManager.get_default()
        self._theme_handlers = [
            style_manager.connect('notify::dark', self._on_theme_changed),
            style_manager.connect('notify::high-contrast', self._on_theme_changed),
        ]

        # delete-range 在删除前触发，iter 随即失效；延迟到 idle 统一清扫
        # 被删空 / mark 失效的批注（一次删除可能波及多条）。
        self.source_buffer.connect('delete-range', self.on_text_delete)

    @staticmethod
    def _highlight_rgba():
        '''当前批注底色：主题 warning 色 + 半透明，无主窗口时用固定琥珀。'''
        if ColorManager.main_window is None:
            rgba = Gdk.RGBA()
            rgba.parse(_HIGHLIGHT_FALLBACK)
            return rgba
        alpha = (_HIGHLIGHT_ALPHA_HC if ColorManager.is_high_contrast()
                 else _HIGHLIGHT_ALPHA)
        return ColorManager.get_ui_color_copy('warning_color', alpha)

    def _on_theme_changed(self, *_args):
        try:
            self._tag.set_property('background-rgba', self._highlight_rgba())
        except Exception:
            pass

    def shutdown(self):
        """Disconnect signals and drop marks/tag to prevent leaks."""
        if self._settings_connected and self._settings is not None:
            try:
                self._settings.disconnect('settings_changed', self.on_settings_changed)
            except (TypeError, AttributeError):
                pass
            self._settings_connected = False
        try:
            self.source_buffer.disconnect_by_func(self.on_text_delete)
        except (TypeError, AttributeError):
            pass
        style_manager = Adw.StyleManager.get_default()
        for handler_id in getattr(self, '_theme_handlers', ()):
            try:
                style_manager.disconnect(handler_id)
            except (TypeError, ValueError):
                pass
        self._theme_handlers = []
        if self._sweep_idle_id is not None:
            GLib.source_remove(self._sweep_idle_id)
            self._sweep_idle_id = None
        for annotation in list(self._annotations):
            self._detach(annotation)
        self._annotations.clear()
        self._number_allocator = None
        self._pending_restore = None

    # ---- 查询 ----

    def get_all(self):
        '''返回批注 dict 列表（按添加顺序，调用方不应修改）。'''
        return self._annotations

    def get_by_id(self, annotation_id):
        return next((a for a in self._annotations if a['id'] == annotation_id), None)

    def get_number(self, annotation):
        '''返回工作区可见编号；兼容旧批注数据时回退到局部 id。'''
        return annotation.get('number', annotation.get('id'))

    def set_number_allocator(self, allocator):
        '''注入 Workspace 编号分配器；未注入时使用文档内单调编号。'''
        self._number_allocator = allocator

    def _notify_annotations_changed(self):
        self.add_change_code('annotations_changed')

    def _presets(self):
        if self._settings is None:
            return None
        try:
            return self._settings.get_value(
                'preferences', 'ai_annotation_presets') or []
        except Exception:
            return None

    def _canonical_preset(self, preset, presets=None):
        if not preset:
            return None
        if presets is None:
            return preset
        return canonical_annotation_preset_reference(presets, preset)

    def normalize_preset_references(self):
        '''按当前预设表迁移在线及待恢复批注；返回是否有变化。

        没有 settings 对象时无法判断删除，保留原引用（独立单元测试或
        文档早期初始化）；设置存在但列表为空是合法状态，会清空失效引用。
        '''
        presets = self._presets()
        if presets is None:
            return False
        changed = False
        for annotation in self._annotations:
            old = annotation.get('preset')
            new = self._canonical_preset(old, presets)
            if old != new:
                annotation['preset'] = new
                changed = True
        if self._pending_restore is not None:
            normalized_pending = []
            for entry in self._pending_restore:
                if not isinstance(entry, dict):
                    normalized_pending.append(entry)
                    continue
                updated = dict(entry)
                old = updated.get('preset')
                new = self._canonical_preset(old, presets)
                if old != new:
                    updated['preset'] = new
                    changed = True
                normalized_pending.append(updated)
            self._pending_restore = normalized_pending
        return changed

    def on_settings_changed(self, settings, parameter):
        section, item, _value = parameter
        if section != 'preferences':
            return
        if item not in (None, 'ai_annotation_presets'):
            return
        # 即使引用未变，重命名或修改指令也会改变行/tooltip 的显示。
        had_preset = any(
            isinstance(annotation, dict) and annotation.get('preset')
            for annotation in self._annotations)
        changed = self.normalize_preset_references()
        if changed or had_preset:
            self._notify_annotations_changed()

    def get_tooltip_text(self, annotation):
        '''源码 gutter、PDF 角标与 AI 侧栏共用的批注提示。'''
        parts = [_('AI Annotation {number}').format(
            number=self.get_number(annotation))]
        line_range = self.get_line_range(annotation)
        if line_range is not None:
            range_text = ('{}–{}'.format(*line_range)
                          if line_range[0] != line_range[1]
                          else str(line_range[0]))
            parts.append(_('lines {range}').format(range=range_text))
        preset_name = annotation.get('preset')
        presets = self._presets()
        if presets is not None and preset_name:
            preset_name = annotation_preset_display_name(presets, preset_name) or None
        request = ' · '.join(
            part for part in (preset_name,
                              (annotation.get('comment') or '').strip())
            if part)
        if request:
            parts.append(request[:300])
        images = normalize_images(annotation.get('images'))
        if len(images) == 1:
            parts.append(_('1 attached image'))
        elif images:
            parts.append(_('{count} attached images').format(
                count=len(images)))
        if annotation.get('sent'):
            parts.append(_('Sent — waiting for the agent'))
        snippet = ' '.join(self.get_text(annotation).split())
        if snippet:
            parts.append(snippet if len(snippet) <= 240
                         else snippet[:237].rstrip() + '…')
        return '\n'.join(parts)

    def get_iters(self, annotation):
        '''取批注当前 (start_iter, end_iter)；mark 已失效返回 None。'''
        start_mark = annotation['start_mark']
        end_mark = annotation['end_mark']
        if start_mark.get_deleted() or end_mark.get_deleted():
            return None
        return (self.source_buffer.get_iter_at_mark(start_mark),
                self.source_buffer.get_iter_at_mark(end_mark))

    def get_line_range(self, annotation):
        '''1-based 闭区间行号 (start_line, end_line)；失效返回 None。

        选区末尾恰在行首（含换行符的整行选择）时不把下一行计入。
        '''
        iters = self.get_iters(annotation)
        if iters is None:
            return None
        start, end = iters
        start_line = start.get_line()
        end_line = end.get_line()
        if end.get_line_offset() == 0 and end_line > start_line:
            end_line -= 1
        return (start_line + 1, end_line + 1)

    def get_text(self, annotation):
        '''批注锚定的当前原文（随编辑更新）；失效返回空串。'''
        iters = self.get_iters(annotation)
        if iters is None:
            return ''
        start, end = iters
        return self.source_buffer.get_text(start, end, False)

    # ---- 增删改 ----

    def add_from_selection(self, comment='', preset=None, focus=None,
                            pdf_anchor=None, images=None):
        '''把当前选区登记为批注并高亮。无选区返回 None。

        focus: 可选 {'text', 'kind'}——PDF 派生批注单独强调用户实际选中
        部分（整行/整块范围仅作上下文）。
        pdf_anchor: 可选 {'filename', 'pdf_version', 'page', 'rect'}，
        保存 PDF 选区批注的原始锚点。
        images: 可选附图列表 [{'path', 'kind', 'name'}, ...]。
        '''
        bounds = self.source_buffer.get_selection_bounds()
        if not bounds:
            return None
        start, end = bounds
        return self.add_at_range(
            start.get_offset(), end.get_offset(), comment=comment,
            preset=preset, focus=focus, pdf_anchor=pdf_anchor, images=images)

    def add_at_range(self, start_offset, end_offset, comment='', preset=None,
                     focus=None, pdf_anchor=None, images=None, collab_key=None):
        '''在指定码点 offset 区间直接登记批注，不改变当前选区（协作远端入口）。'''
        buffer = self.source_buffer
        buffer_end = buffer.get_end_iter().get_offset()
        if not (0 <= start_offset < end_offset <= buffer_end):
            return None
        start = buffer.get_iter_at_offset(start_offset)
        end = buffer.get_iter_at_offset(end_offset)
        snippet = buffer.get_text(start, end, False)
        if not snippet:
            return None
        # start 左重力 / end 右重力：在两端边界处输入会扩展批注范围。
        start_mark = buffer.create_mark(None, start, True)
        end_mark = buffer.create_mark(None, end, False)
        buffer.apply_tag(self._tag, start, end)
        number = (self._number_allocator() if self._number_allocator is not None
                  else self._next_number)
        self._next_number = max(self._next_number, number + 1)
        preset = self._canonical_preset(preset, self._presets())
        annotation = {
            'id': self._next_id,
            'number': number,
            'start_mark': start_mark,
            'end_mark': end_mark,
            'comment': comment if isinstance(comment, str) else '',
            'preset': preset,
            'snippet': snippet,
            'focus': dict(focus) if isinstance(focus, dict) else focus,
            'pdf_anchor': dict(pdf_anchor) if pdf_anchor is not None else None,
            'images': normalize_images(images),
            'sent': False,
        }
        if collab_key:
            annotation['collab_key'] = str(collab_key)
        self._next_id += 1
        self._annotations.append(annotation)
        self._notify_annotations_changed()
        return annotation

    def add_from_range(self, start_offset, end_offset, comment='', preset=None,
                        focus=None, pdf_anchor=None, images=None):
        '''把指定 offset 区间登记为批注（PDF 反向映射入口：先 select_range
        再复用 add_from_selection 的 marks/高亮主体）。'''
        start = self.source_buffer.get_iter_at_offset(start_offset)
        end = self.source_buffer.get_iter_at_offset(end_offset)
        self.source_buffer.select_range(start, end)
        return self.add_from_selection(comment, preset, focus=focus,
                                        pdf_anchor=pdf_anchor, images=images)

    def remove(self, annotation_id):
        annotation = self.get_by_id(annotation_id)
        if annotation is None:
            return
        self._detach(annotation)
        self._annotations.remove(annotation)
        self._notify_annotations_changed()

    def mark_sent(self, annotation_id, sent=True):
        annotation = self.get_by_id(annotation_id)
        if annotation is None:
            return
        sent = bool(sent)
        if bool(annotation.get('sent')) == sent:
            return
        annotation['sent'] = sent
        # 已发送的批注进入 History，不再在源码中高亮；恢复未发送时重新上色。
        iters = self.get_iters(annotation)
        if iters is not None:
            start, end = iters
            if sent:
                self.source_buffer.remove_tag(self._tag, start, end)
            else:
                self.source_buffer.apply_tag(self._tag, start, end)
        self._notify_annotations_changed()

    @staticmethod
    def _collab_meta_fields(annotation):
        return {k: annotation[k] for k in (
            'collab_key', 'collab_created', 'collab_updated', 'collab_author',
        ) if annotation.get(k) is not None}

    def snapshot_for_undo(self, annotation_id):
        """删除前快照（offset + 正文 + 元数据），供撤销删除原样恢复。"""
        annotation = self.get_by_id(annotation_id)
        if annotation is None:
            return None
        iters = self.get_iters(annotation)
        if iters is None or iters[0].equal(iters[1]):
            return None
        start, end = iters
        return {
            'start_offset': start.get_offset(),
            'end_offset': end.get_offset(),
            'text': self.source_buffer.get_text(start, end, False),
            'comment': annotation.get('comment', ''),
            'preset': annotation.get('preset'),
            'focus': (dict(annotation['focus'])
                      if isinstance(annotation.get('focus'), dict) else None),
            'pdf_anchor': (dict(annotation['pdf_anchor'])
                           if isinstance(annotation.get('pdf_anchor'), dict)
                           else None),
            'images': [dict(image) for image in normalize_images(
                annotation.get('images'))],
            'number': annotation.get('number'),
            'sent': bool(annotation.get('sent', False)),
            **self._collab_meta_fields(annotation),
        }

    def restore(self, snapshot):
        """撤销删除：按快照恢复批注；正文已变化不再匹配时返回 None。"""
        if not isinstance(snapshot, dict):
            return None
        text = snapshot.get('text')
        if not isinstance(text, str) or not text:
            return None
        offsets = self._resolve_offsets(
            snapshot.get('start_offset'), snapshot.get('end_offset'), text)
        if offsets is None:
            return None
        number = snapshot.get('number')
        if not isinstance(number, int) or number < 1:
            number = None
        if number is not None and any(
                self.get_number(item) == number for item in self._annotations):
            number = None
        restored = self._insert_restored(
            offsets[0], offsets[1], text,
            comment=snapshot.get('comment', ''),
            preset=snapshot.get('preset'),
            focus=snapshot.get('focus'),
            pdf_anchor=snapshot.get('pdf_anchor'),
            number=number,
            sent=bool(snapshot.get('sent', False)),
            images=snapshot.get('images'))
        if restored is not None:
            for key, value in self._collab_meta_fields(snapshot).items():
                restored[key] = value
        return restored

    def update(self, annotation_id, comment=None, preset=_UNSET, images=_UNSET):
        annotation = self.get_by_id(annotation_id)
        if annotation is None:
            return
        if comment is not None:
            annotation['comment'] = comment
        if preset is not _UNSET:
            annotation['preset'] = preset
        if images is not _UNSET:
            annotation['images'] = normalize_images(images)
        self._notify_annotations_changed()

    def clear(self):
        for annotation in list(self._annotations):
            self._detach(annotation)
        self._annotations.clear()
        self._notify_annotations_changed()

    # ---- 持久化 ----

    def get_data_for_persistence(self):
        """JSON 安全的批注快照列表；懒加载尚未应用时原样返回暂存数据。"""
        if self._pending_restore is not None:
            return [dict(entry) for entry in self._pending_restore
                    if isinstance(entry, dict)]
        data = []
        for annotation in self._annotations:
            iters = self.get_iters(annotation)
            if iters is None or iters[0].equal(iters[1]):
                continue
            start, end = iters
            text = self.source_buffer.get_text(start, end, False)
            if not text:
                continue
            data.append({
                'number': self.get_number(annotation),
                'comment': annotation.get('comment', ''),
                'preset': annotation.get('preset'),
                'focus': (dict(annotation['focus'])
                          if isinstance(annotation.get('focus'), dict) else None),
                'pdf_anchor': (dict(annotation['pdf_anchor'])
                               if isinstance(annotation.get('pdf_anchor'), dict)
                               else None),
                'images': [dict(image) for image in normalize_images(
                    annotation.get('images'))],
                'text': text,
                'start_offset': start.get_offset(),
                'end_offset': end.get_offset(),
                'sent': bool(annotation.get('sent', False)),
                **self._collab_meta_fields(annotation),
            })
        return data

    def load_from_data(self, annotation_data):
        """恢复持久化的批注；内容懒加载未就绪时先暂存。"""
        if not isinstance(annotation_data, list) or not annotation_data:
            return
        presets = self._presets()
        if presets is not None:
            normalized_data = []
            for entry in annotation_data:
                if not isinstance(entry, dict):
                    normalized_data.append(entry)
                    continue
                updated = dict(entry)
                updated['preset'] = self._canonical_preset(
                    updated.get('preset'), presets)
                normalized_data.append(updated)
            annotation_data = normalized_data
        if getattr(self.document, '_content_pending', False):
            self._pending_restore = list(annotation_data)
            return
        self._apply_persisted(annotation_data)

    def has_pending_restore(self):
        return self._pending_restore is not None

    def apply_pending_restore(self):
        if self._pending_restore is None:
            return
        pending = self._pending_restore
        self._pending_restore = None
        self._apply_persisted(pending)

    def _apply_persisted(self, annotation_data):
        restored = False
        for entry in annotation_data:
            if not isinstance(entry, dict):
                continue
            text = entry.get('text')
            if not isinstance(text, str) or not text:
                continue
            offsets = self._resolve_offsets(
                entry.get('start_offset'), entry.get('end_offset'), text)
            if offsets is None:
                continue
            number = entry.get('number')
            if not isinstance(number, int) or number < 1:
                number = None
            inserted = self._insert_restored(
                offsets[0], offsets[1], text,
                comment=entry.get('comment', ''),
                preset=entry.get('preset'),
                focus=entry.get('focus'),
                pdf_anchor=entry.get('pdf_anchor'),
                number=number,
                sent=bool(entry.get('sent', False)),
                notify=False,
                images=entry.get('images'))
            if inserted is not None:
                for key, value in self._collab_meta_fields(entry).items():
                    inserted[key] = value
            restored = True
        if restored:
            self._notify_annotations_changed()

    # ---- 内部 ----

    def _resolve_offsets(self, start_offset, end_offset, text):
        """定位持久化/撤销文本：先按原 offset 校验，再唯一内容匹配。"""
        if not isinstance(text, str) or not text:
            return None
        buffer = self.source_buffer
        buffer_end = buffer.get_end_iter().get_offset()
        if (isinstance(start_offset, int) and isinstance(end_offset, int)
                and 0 <= start_offset < end_offset <= buffer_end):
            start = buffer.get_iter_at_offset(start_offset)
            end = buffer.get_iter_at_offset(end_offset)
            if buffer.get_text(start, end, False) == text:
                return (start_offset, end_offset)
        full_text = buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), False)
        index = full_text.find(text)
        if index < 0:
            return None
        if full_text.find(text, index + 1) >= 0:
            return None
        return (index, index + len(text))

    def _insert_restored(self, start_offset, end_offset, text, comment, preset,
                         focus, pdf_anchor, number, sent, notify=True,
                         images=None):
        # 覆盖撤销删除：快照生成后预设可能已被删除或重命名。
        preset = self._canonical_preset(preset, self._presets())
        buffer = self.source_buffer
        start = buffer.get_iter_at_offset(start_offset)
        end = buffer.get_iter_at_offset(end_offset)
        start_mark = buffer.create_mark(None, start, True)
        end_mark = buffer.create_mark(None, end, False)
        # History 批注只作记录，不在源码中高亮。
        if not sent:
            buffer.apply_tag(self._tag, start, end)
        if number is None:
            number = (self._number_allocator() if self._number_allocator is not None
                      else self._next_number)
        self._next_number = max(self._next_number, number + 1)
        annotation = {
            'id': self._next_id,
            'number': number,
            'start_mark': start_mark,
            'end_mark': end_mark,
            'comment': comment if isinstance(comment, str) else '',
            'preset': preset,
            'snippet': text,
            'focus': dict(focus) if isinstance(focus, dict) else None,
            'pdf_anchor': (self._normalize_pdf_anchor(pdf_anchor)
                           if isinstance(pdf_anchor, dict) else None),
            'images': normalize_images(images),
            'sent': bool(sent),
        }
        self._next_id += 1
        self._annotations.append(annotation)
        if notify:
            self._notify_annotations_changed()
        return annotation

    @staticmethod
    def _normalize_pdf_anchor(pdf_anchor):
        anchor = dict(pdf_anchor)
        rect = anchor.get('rect')
        if isinstance(rect, list):
            anchor['rect'] = tuple(rect)
        return anchor

    def _detach(self, annotation):
        '''移除高亮与 marks（不动列表，调用方负责）。'''
        iters = self.get_iters(annotation)
        if iters is not None:
            start, end = iters
            self.source_buffer.remove_tag(self._tag, start, end)
        for key in ('start_mark', 'end_mark'):
            mark = annotation[key]
            if not mark.get_deleted():
                self.source_buffer.delete_mark(mark)

    def on_text_delete(self, buffer, start, end):
        if not self._annotations:
            return
        if self._sweep_idle_id is None:
            self._sweep_idle_id = GLib.idle_add(self._sweep_collapsed)

    def _sweep_collapsed(self):
        '''清除被删空（start==end）或 mark 失效的批注。'''
        self._sweep_idle_id = None
        removed = False
        for annotation in list(self._annotations):
            iters = self.get_iters(annotation)
            if iters is None or iters[0].equal(iters[1]):
                self._detach(annotation)
                self._annotations.remove(annotation)
                removed = True
        if removed:
            self._notify_annotations_changed()
        return False