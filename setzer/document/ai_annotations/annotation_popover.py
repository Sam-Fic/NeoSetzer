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

"""批注输入 popover：右键「Add AI Annotation…」与批注面板「编辑」共用。

Gtk.Popover（非模态、锚定选区/按钮）：TextView 写要求 + 预制提示词
菜单（AI 页工具栏同款 MenuButton）+ 保存按钮。保存回调
(comment, preset_name)；preset_name 为 None 表示自定义（仅用户批注，
无预制指令）。
"""

import os

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gio, Gdk, Gtk, Pango

from setzer.app.ui_zoom import UIZoomManager
from setzer.ai_fix import annotation_images

from setzer.helpers import a11y
from setzer.helpers.text_input_card import create_text_input_card


class AnnotationPopover(Gtk.Popover):

    def __init__(self):
        Gtk.Popover.__init__(self)
        self.set_autohide(True)
        self._on_save_cb = None
        self._on_dismiss_cb = None
        self._allow_external_press_cb = None
        self._reparenting = False
        self._root_gesture = None
        self._preset_display_names = {}
        self._preset_reference_aliases = {}
        # 附件：内部项 {'path', 'source_path', 'texture', 'kind', 'name'}。
        self._attachments = []
        self._suppress_dismiss = False
        self._present_args = None
        self._cached_state = None
        self._resize_source_id = None

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        box.set_margin_top(UIZoomManager.scale_px(12))
        box.set_margin_bottom(UIZoomManager.scale_px(12))
        box.set_margin_start(UIZoomManager.scale_px(12))
        box.set_margin_end(UIZoomManager.scale_px(12))
        box.set_size_request(UIZoomManager.scale_px(320), -1)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.title_label = Gtk.Label(label=_('AI Annotation'))
        self.title_label.add_css_class('heading')
        self.title_label.set_xalign(0.0)
        self.title_label.set_hexpand(True)
        title_row.append(self.title_label)
        self.attach_button = Gtk.Button(icon_name='mail-attachment-symbolic')
        self.attach_button.add_css_class('flat')
        self.attach_button.set_tooltip_text(_('Attach Image'))
        self.attach_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Attach Image')])
        self.attach_button.connect('clicked', self._on_attach_clicked)
        title_row.append(self.attach_button)
        box.append(title_row)

        self.text_view = Gtk.TextView()
        a11y.label_widget(self.text_view, _('AI Annotation'))
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_view.set_accepts_tab(False)
        self.text_view.set_size_request(-1, UIZoomManager.scale_px(80))
        self.text_view.connect('paste-clipboard', self._on_paste_clipboard)
        # 与「发送到 AI Agent」弹窗的 prompt 区同款圆角输入卡片
        box.append(create_text_input_card(
            self.text_view, min_height=80, max_height=160))

        self.attachment_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.attachment_box.set_visible(False)
        box.append(self.attachment_box)

        button_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))

        # 预设选择：与 AI 页工具栏的 preset 菜单同款组件（MenuButton +
        # label + 下箭头，popover 用 Gio.Menu 有状态 action，选中项自动
        # 打圆点）。
        self.preset_button = Gtk.MenuButton()
        self.preset_button.set_tooltip_text(_('Preset Instruction'))
        self.preset_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Preset Instruction')])
        self.preset_button.set_hexpand(True)
        self.preset_button.set_can_focus(True)

        # spacing=2（§2.2 光学例外）：label 与下拉箭头的微间隙（xs 档一半），
        # 箭头是 label 的附属指示符，不该吃 4px 的独立控件间距。
        preset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(2))
        self.preset_label = Gtk.Label(label=_('Custom (No Preset)'))
        self.preset_label.set_xalign(0.0)
        self.preset_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.preset_label.set_hexpand(True)
        preset_box.append(self.preset_label)
        arrow_icon = Gtk.Image(icon_name='pan-down-symbolic')
        preset_box.append(arrow_icon)
        self.preset_button.set_child(preset_box)
        button_row.append(self.preset_button)

        self._preset_action = Gio.SimpleAction.new_stateful(
            'select', GLib.VariantType('s'), GLib.Variant('s', ''))
        self._preset_action.connect('change-state', self._on_preset_change_state)
        preset_group = Gio.SimpleActionGroup()
        preset_group.add_action(self._preset_action)
        self.preset_button.insert_action_group('preset', preset_group)

        # 纯图标保存按钮（名称由 tooltip 展示）；object-select-symbolic
        # 是 Adwaita 的简单对钩，表示「完成保存」。
        self.save_button = Gtk.Button(icon_name='object-select-symbolic')
        self.save_button.add_css_class('suggested-action')
        self.save_button.set_tooltip_text(_('Save Annotation'))
        self.save_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Save Annotation')])
        self.save_button.connect('clicked', self._on_save_clicked)
        button_row.append(self.save_button)

        box.append(button_row)

        self.set_child(box)
        self.connect('map', self._on_map)
        self.connect('unmap', self._on_unmap)
        # closed 覆盖 Esc、点击外部、autohide 与 popdown；保存时先在
        # _on_save_clicked 取出并清空 dismiss 回调，避免重复清理。
        self.connect('closed', self._on_closed)

    def set_presets(self, presets, include_custom=True):
        '''presets: [{'name', 'instruction'}, ...]。

        普通批注首项为「自定义」；直发必须携带明确任务，因此不提供该项。
        action target 使用稳定 ID（旧列表无 ID 时回退名称），显示名只用于
        菜单与按钮标签。
        '''
        menu = Gio.Menu()
        self._preset_display_names = {}
        self._preset_reference_aliases = {}
        self._preset_fallback_reference = ''
        self._preset_include_custom = include_custom
        if include_custom:
            item = Gio.MenuItem.new(_('Custom (No Preset)'), 'preset.select')
            item.set_action_and_target_value('preset.select', GLib.Variant('s', ''))
            menu.append_item(item)
        for preset in (presets or []):
            name = preset.get('name', '')
            reference = preset.get('id') or name
            label = self._preset_display_name(name)
            self._preset_display_names[reference] = label
            if name != reference:
                self._preset_reference_aliases[name] = reference
            for alias in preset.get('legacy_names') or []:
                if isinstance(alias, str) and alias != reference:
                    self._preset_reference_aliases[alias] = reference
            item = Gio.MenuItem.new(label, 'preset.select')
            item.set_action_and_target_value(
                'preset.select', GLib.Variant('s', reference))
            menu.append_item(item)
            if not self._preset_fallback_reference:
                self._preset_fallback_reference = reference
        self.preset_button.set_menu_model(menu)
        popover = self.preset_button.get_popover()
        if popover is not None:
            popover.add_css_class('menu')

    def present_for(self, parent, rect, comment='', preset=None, on_save_cb=None,
                    on_dismiss_cb=None, allow_external_press_cb=None,
                    images=None):
        '''锚定 parent（rect 非 None 时指向该 Gdk.Rectangle）并预填内容。

        images: 可选初始附件列表；项可带 'path'（已有持久附件）、
        'texture'（待保存的预置图片，如 PDF 区域截图）或 'source_path'。
        '''
        # 复用同一个 popover 打开新批注时，先结算旧的 dismiss 回调。
        # 重 parent 可能同步发 closed：此时新回调尚未安装，且 _reparenting
        # 会忽略该信号，避免旧关闭清掉刚请求的新区域。
        old_dismiss = self._on_dismiss_cb
        self._on_save_cb = None
        self._on_dismiss_cb = None
        self._allow_external_press_cb = None
        if old_dismiss is not None and on_dismiss_cb is None:
            # 新弹窗不是区域批注：旧区域不能继续留在屏幕上。若新弹窗也
            # 属于区域请求，则由它的 dismiss 接管；不能先执行旧回调，
            # 否则同一 generation 的新区域会被旧清理立刻删掉。
            old_dismiss()
        self.text_view.get_buffer().set_text(comment or '')
        aliases = getattr(self, '_preset_reference_aliases', {})
        preset = aliases.get(preset, preset)
        valid_references = set(getattr(self, '_preset_display_names', {}))
        if preset and preset not in valid_references:
            preset = None
        if not preset and not getattr(self, '_preset_include_custom', True):
            preset = self._preset_fallback_reference
        self._preset_action.change_state(GLib.Variant('s', preset or ''))
        self._reparenting = True
        try:
            self.unparent()
            self.set_parent(parent)
        finally:
            self._reparenting = False
        self._on_save_cb = on_save_cb
        self._on_dismiss_cb = on_dismiss_cb
        self._allow_external_press_cb = allow_external_press_cb
        remember = getattr(self, '_remember_present_args', None)
        if callable(remember):
            remember(parent, rect, on_save_cb=on_save_cb,
                     on_dismiss_cb=on_dismiss_cb,
                     allow_external_press_cb=allow_external_press_cb)
        set_attachments = getattr(self, '_set_attachments', None)
        if callable(set_attachments):
            set_attachments(images)
        if rect is not None:
            self.set_pointing_to(rect)
        else:
            # 同一个 popover 会被下一条批注复用：上一轮的 pointing 不能
            # 带到新锚点（如锚定整行的编辑入口）上。
            self.set_pointing_to(None)
        self.set_position(self._adaptive_position(parent, rect))
        self.popup()

    # ---- 附件 ----

    def _remember_present_args(self, parent, rect, on_save_cb=None,
                               on_dismiss_cb=None,
                               allow_external_press_cb=None):
        self._present_args = {
            'parent': parent,
            'rect': rect,
            'on_save_cb': on_save_cb,
            'on_dismiss_cb': on_dismiss_cb,
            'allow_external_press_cb': allow_external_press_cb,
        }

    def _set_attachments(self, images):
        self._attachments = []
        for item in images or ():
            attachment = self._attachment_from_item(item)
            if attachment is None:
                continue
            self._attachments.append(attachment)
            if len(self._attachments) >= annotation_images.MAX_IMAGES:
                break
        self._rebuild_attachments()

    @staticmethod
    def _attachment_from_item(item):
        if not isinstance(item, dict):
            return None
        path = item.get('path')
        source_path = item.get('source_path')
        texture = item.get('texture')
        kind = item.get('kind')
        if kind not in annotation_images.ALLOWED_KINDS:
            kind = 'file'
        if texture is None and path:
            texture = annotation_images.load_texture(path)
        if texture is None and source_path:
            texture = annotation_images.load_texture(source_path)
        if not path and not source_path and texture is None:
            return None
        name = item.get('name')
        if not isinstance(name, str) or not name.strip():
            name = os.path.basename(path or source_path or '') or _('Image')
        thumbnail = item.get('thumbnail')
        if thumbnail is None and texture is not None:
            thumbnail = annotation_images.make_square_thumbnail(texture)
        return {
            'path': path if isinstance(path, str) and path else None,
            'source_path': (source_path
                            if isinstance(source_path, str) and source_path
                            else None),
            'texture': texture,
            'thumbnail': thumbnail,
            'kind': kind,
            'name': name,
        }

    def _rebuild_attachments(self):
        while True:
            child = self.attachment_box.get_first_child()
            if child is None:
                break
            self.attachment_box.remove(child)
        for index, attachment in enumerate(self._attachments):
            self.attachment_box.append(
                self._build_attachment_tile(attachment, index))
        self.attachment_box.set_visible(bool(self._attachments))
        # 隐藏/增删缩略图后主动请求重新布局，让弹窗随内容回收高度。
        self.queue_resize()
        self.attachment_box.queue_resize()
        self._schedule_popover_resize()
        full = len(self._attachments) >= annotation_images.MAX_IMAGES
        self.attach_button.set_sensitive(not full)
        tooltip = (_('Maximum 4 images') if full else _('Attach Image'))
        self.attach_button.set_tooltip_text(tooltip)
        self.attach_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [tooltip])

    def _schedule_popover_resize(self):
        if getattr(self, '_resize_source_id', None) is not None:
            return
        if not self.get_mapped():
            return
        self._resize_source_id = GLib.idle_add(self._refresh_popover_geometry)

    def _refresh_popover_geometry(self):
        '''按当前内容重新分配弹窗尺寸。

        锚点父控件（如 PDF DrawingArea）没有布局管理器，不会在 popover
        内容变化时调用 present()；直接 allocate 可原地更新表面尺寸，
        既回收空白区域，也避免 popdown/popup 造成整窗闪烁。
        '''
        self._resize_source_id = None
        if not self.get_mapped():
            return False
        try:
            width_measure = self.measure(Gtk.Orientation.HORIZONTAL, -1)
            height_measure = self.measure(Gtk.Orientation.VERTICAL, -1)
            width = max(width_measure[1], 1)
            height = max(height_measure[1], 1)
            if (self.get_allocated_width() != width
                    or self.get_allocated_height() != height):
                self.allocate(width, height, -1, None)
                self.present()
        except Exception:
            pass
        return False

    def _build_attachment_tile(self, attachment, index):
        overlay = Gtk.Overlay()
        overlay.set_tooltip_text(attachment.get('name') or _('Image'))
        picture = None
        thumbnail = attachment.get('thumbnail')
        if thumbnail is not None:
            picture = Gtk.Picture()
            picture.set_paintable(thumbnail)
            picture.set_content_fit(Gtk.ContentFit.COVER)
            picture.set_can_shrink(True)
            click = Gtk.GestureClick()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.connect('released', self._on_attachment_clicked, index)
            picture.add_controller(click)
        elif attachment.get('texture') is not None:
            # 缩略图生成失败时保留固定尺寸占位，仍可点击查看原图。
            picture = Gtk.Image(icon_name='image-x-generic-symbolic')
            picture.set_pixel_size(24)
            click = Gtk.GestureClick()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.connect('released', self._on_attachment_clicked, index)
            picture.add_controller(click)
        else:
            picture = Gtk.Image(icon_name='image-missing-symbolic')
            picture.set_pixel_size(24)
        picture.set_size_request(56, 56)
        picture.set_hexpand(False)
        picture.set_vexpand(False)
        picture.set_overflow(Gtk.Overflow.HIDDEN)
        picture.add_css_class('ai-annotation-thumb')
        overlay.set_child(picture)
        remove_button = Gtk.Button(icon_name='window-close-symbolic')
        remove_button.add_css_class('flat')
        remove_button.add_css_class('circular')
        remove_button.add_css_class('ai-annotation-thumb-remove')
        remove_button.set_halign(Gtk.Align.END)
        remove_button.set_valign(Gtk.Align.START)
        remove_tooltip = _('Remove Image')
        remove_button.set_tooltip_text(remove_tooltip)
        remove_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [remove_tooltip])
        remove_button.connect('clicked', self._on_remove_attachment, index)
        overlay.add_overlay(remove_button)
        return overlay

    def _add_attachment(self, texture=None, kind='clipboard', name='',
                        source_path=None):
        if len(self._attachments) >= annotation_images.MAX_IMAGES:
            return False
        attachment = self._attachment_from_item({
            'texture': texture,
            'source_path': source_path,
            'kind': kind,
            'name': name,
        })
        if attachment is None:
            return False
        self._attachments.append(attachment)
        self._rebuild_attachments()
        return True

    def _on_remove_attachment(self, button, index):
        if 0 <= index < len(self._attachments):
            self._attachments.pop(index)
            self._rebuild_attachments()

    def _on_attachment_clicked(self, gesture, n_press, x, y, index):
        if n_press != 1:
            return
        if not (0 <= index < len(self._attachments)):
            return
        if getattr(self, '_preview_popover', None) is not None:
            self._close_preview_popover()
            return
        attachment = self._attachments[index]
        texture = attachment.get('texture')
        if texture is None:
            return
        anchor = gesture.get_widget()
        if anchor is None:
            return
        self._open_image_preview(texture, anchor)

    def _suspend_popover(self):
        '''外部对话框/预览打开前收起弹窗并保存输入状态与回调。'''
        if self._present_args is None:
            return None
        buffer = self.text_view.get_buffer()
        comment = buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), False)
        preset = self._preset_action.get_state().get_string() or None
        self._cached_state = (
            comment, preset, [dict(item) for item in self._attachments])
        parent = self.get_root()
        if not isinstance(parent, Gtk.Window):
            parent = None
        self._suppress_dismiss = True
        self.popdown()
        return parent

    def _resume_popover(self, extra_attachments=None):
        '''外部对话框/预览关闭后按缓存状态恢复弹窗。'''
        self._suppress_dismiss = False
        args = self._present_args
        state = self._cached_state
        self._cached_state = None
        if args is None or state is None:
            return
        comment, preset, attachments = state
        for item in extra_attachments or ():
            if len(attachments) >= annotation_images.MAX_IMAGES:
                break
            attachments.append(item)
        parent = args.get('parent')
        if parent is None or parent.get_root() is None:
            return
        self.present_for(
            parent, args.get('rect'), comment=comment, preset=preset,
            images=attachments, on_save_cb=args.get('on_save_cb'),
            on_dismiss_cb=args.get('on_dismiss_cb'),
            allow_external_press_cb=args.get('allow_external_press_cb'))

    def _open_image_preview(self, texture, anchor_widget):
        '''在缩略图上方弹出嵌套 popover 查看大图，批注弹窗保持打开。'''
        preview_texture = annotation_images.make_scaled_preview(texture)
        if preview_texture is None:
            return
        preview = Gtk.Popover()
        preview.set_autohide(True)
        preview.set_parent(anchor_widget)
        # 贴图直接作为 popover 子件：留白只由 popover > contents 的内边距
        # 提供（§2.2 弹层不再叠 margin），贴图圆角与外侧框同心（见
        # style_gtk.css 的 .ai-annotation-preview 注释）。
        preview.add_css_class('ai-annotation-preview-popover')
        picture = Gtk.Picture.new_for_paintable(preview_texture)
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_can_shrink(True)
        picture.set_overflow(Gtk.Overflow.HIDDEN)
        picture.add_css_class('ai-annotation-preview')
        preview.set_child(picture)
        self._preview_popover = preview
        preview.connect('closed', self._on_preview_closed, preview)
        preview.popup()

    def _on_preview_closed(self, preview, *_args):
        if getattr(self, '_preview_popover', None) is preview:
            self._preview_popover = None
        try:
            preview.unparent()
        except Exception:
            pass

    def _close_preview_popover(self):
        preview = getattr(self, '_preview_popover', None)
        if preview is None:
            return
        self._preview_popover = None
        try:
            preview.popdown()
        except Exception:
            pass
        try:
            preview.unparent()
        except Exception:
            pass

    def _on_attach_clicked(self, button):
        if len(self._attachments) >= annotation_images.MAX_IMAGES:
            return
        if self._present_args is None:
            return
        parent = self._suspend_popover()
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Attach Images'))
        dialog.set_modal(True)
        image_filter = Gtk.FileFilter()
        image_filter.set_name(_('Images'))
        for mime in ('image/png', 'image/jpeg', 'image/webp',
                     'image/gif', 'image/bmp'):
            image_filter.add_mime_type(mime)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(image_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(image_filter)
        dialog.open_multiple(parent, None, self._on_attach_files_chosen)

    def _on_attach_files_chosen(self, dialog, result):
        paths = []
        try:
            files = dialog.open_multiple_finish(result)
            if files is not None:
                for index in range(files.get_n_items()):
                    file = files.get_item(index)
                    path = file.get_path() if file is not None else None
                    if path:
                        paths.append(path)
        except Exception:
            paths = []
        new_attachments = []
        for path in paths:
            if len(new_attachments) >= annotation_images.MAX_IMAGES:
                break
            texture = annotation_images.load_texture(path)
            if texture is None:
                continue
            new_attachments.append({
                'path': None,
                'source_path': path,
                'texture': texture,
                'thumbnail': annotation_images.make_square_thumbnail(texture),
                'kind': 'file',
                'name': os.path.basename(path),
            })
        self._resume_popover(new_attachments)

    def _on_paste_clipboard(self, text_view):
        if len(self._attachments) >= annotation_images.MAX_IMAGES:
            return
        clipboard = text_view.get_clipboard()
        if self._clipboard_has_text(clipboard):
            return
        if not self._clipboard_has_image(clipboard):
            return
        text_view.stop_emission_by_name('paste-clipboard')
        clipboard.read_value_async(
            Gdk.Texture, GLib.PRIORITY_DEFAULT, None,
            self._on_clipboard_texture, None)

    @staticmethod
    def _clipboard_mime_types(clipboard):
        try:
            formats = clipboard.get_formats()
            if formats is None:
                return []
            return list(formats.get_mime_types())
        except Exception:
            return []

    @classmethod
    def _clipboard_has_text(cls, clipboard):
        for mime in cls._clipboard_mime_types(clipboard):
            if (mime.startswith('text/')
                    or mime in ('UTF8_STRING', 'STRING', 'TEXT')):
                return True
        return False

    @classmethod
    def _clipboard_has_image(cls, clipboard):
        for mime in cls._clipboard_mime_types(clipboard):
            if mime.startswith('image/'):
                return True
        return False

    def _on_clipboard_texture(self, clipboard, result, _user_data):
        try:
            texture = clipboard.read_value_finish(result)
        except Exception:
            texture = None
        if texture is None:
            return
        self._add_attachment(
            texture=texture, kind='clipboard', name=_('Pasted image'))

    def _save_attachments(self):
        saved = []
        failed = False
        for attachment in self._attachments:
            path = attachment.get('path')
            if path:
                saved.append({
                    'path': path,
                    'kind': attachment.get('kind', 'file'),
                    'name': attachment.get('name', ''),
                })
                continue
            result = None
            if attachment.get('source_path'):
                result = annotation_images.save_file(
                    attachment['source_path'],
                    kind=attachment.get('kind', 'file'))
            elif attachment.get('texture') is not None:
                result = annotation_images.save_texture(
                    attachment['texture'],
                    kind=attachment.get('kind', 'clipboard'),
                    name=attachment.get('name', ''))
            if result is None:
                failed = True
                continue
            saved.append(result)
        if failed:
            self._toast(_('Could not save the attached image'))
        return saved

    def _toast(self, message):
        try:
            from gi.repository import Adw
            from setzer.app.service_locator import ServiceLocator
            main_window = ServiceLocator.get_main_window()
            if main_window is not None and hasattr(main_window, 'toast_overlay'):
                main_window.toast_overlay.add_toast(Adw.Toast.new(message))
        except Exception:
            pass

    def _adaptive_position(self, parent, rect):
        '''按锚点上下可用高度选择展开方向，下方更宽裕时向下弹出。

        GTK 默认先试 BOTTOM、放不下才翻转到锚点上方；翻转结果贴着窗口
        上边缘时会远离锚点。这里主动比较两侧空间：空间够就按更宽裕的
        一侧放，避免出现「顶边弹窗」。rect 为 None（锚定整个父控件）
        时按父控件的上下边界计算。
        '''
        root = parent.get_root()
        if root is None:
            return Gtk.PositionType.BOTTOM
        translated = parent.translate_coordinates(root, 0, 0)
        if translated is None:
            return Gtk.PositionType.BOTTOM
        origin_y = translated[1]
        if rect is not None:
            anchor_top = origin_y + rect.y
            anchor_bottom = anchor_top + max(rect.height, 1)
        else:
            anchor_top = origin_y
            anchor_bottom = origin_y + parent.get_height()
        above = max(anchor_top, 0)
        below = max(root.get_height() - anchor_bottom, 0)
        measured = self.measure(Gtk.Orientation.VERTICAL, -1)
        needed = max(measured[1], 1)
        if below >= needed:
            return Gtk.PositionType.BOTTOM
        if above >= needed:
            return Gtk.PositionType.TOP
        return Gtk.PositionType.BOTTOM if below >= above else Gtk.PositionType.TOP

    def _on_map(self, popover):
        self.text_view.grab_focus()
        # 兜底「点击弹窗外关闭」：映射期间在根窗口 capture 阶段拦截所有按下。
        # set_autohide 只在部分场景可靠，这里保证同窗口任意区域按下即收起。
        root = self.get_root()
        if root is not None and self._root_gesture is None:
            gesture = Gtk.GestureClick()
            gesture.set_button(0)
            gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            gesture.connect('pressed', self._on_root_pressed)
            root.add_controller(gesture)
            self._root_gesture = gesture

    def _on_unmap(self, popover):
        if self._root_gesture is not None:
            root = self._root_gesture.get_widget()
            if root is not None:
                root.remove_controller(self._root_gesture)
            self._root_gesture = None

    def _on_root_pressed(self, gesture, n_press, x, y):
        root = self.get_root()
        if root is None:
            return
        picked = root.pick(x, y, Gtk.PickFlags.DEFAULT)
        if picked is not None and (picked == self or picked.is_ancestor(self)):
            return
        allow = self._allow_external_press_cb
        if allow is not None:
            try:
                if allow(picked):
                    # 关闭弹窗但不消费事件：区域工具下这次按下可直接开始
                    # 下一次框选，无需用户再点一次。
                    self.popdown()
                    return
            except Exception:
                # 命中判定只用于改善连续框选体验；异常时回退原行为。
                pass
        # 消费掉这次按下，避免点击下方控件（如同一编辑按钮）立刻重新弹出。
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.popdown()

    @staticmethod
    def _preset_display_name(name):
        # 内置名称同时是持久化键；这里只翻译显示层，不改变写入 prompt 的键。
        builtin_names = {
            'Improve writing': _('Improve writing'),
            'Fix LaTeX code': _('Fix LaTeX code'),
            'Explain': _('Explain'),
            'Refactor': _('Refactor'),
            'Translate': _('Translate'),
            'Check only': _('Check only'),
        }
        return builtin_names.get(name, name)

    def _on_preset_change_state(self, action, value):
        action.set_state(value)
        reference = value.get_string()
        label = self._preset_display_names.get(reference)
        if not label:
            name = self._preset_reference_aliases.get(reference, reference)
            label = self._preset_display_name(name) if name else _('Custom (No Preset)')
        self.preset_label.set_text(label)

    def _on_save_clicked(self, button):
        cb = self._on_save_cb
        self._on_save_cb = None
        # on_save 已负责区域清理；closed 信号不再调用 dismiss 回调。
        self._on_dismiss_cb = None
        self._allow_external_press_cb = None
        buffer = self.text_view.get_buffer()
        comment = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()
        preset = self._preset_action.get_state().get_string() or None
        images = self._save_attachments()
        self.popdown()
        if cb is not None:
            cb(comment, preset, images)

    def _on_closed(self, popover):
        '''未保存关闭（Esc/外部点击）时通知调用方清理临时 PDF 区域。'''
        if self._reparenting or getattr(self, '_suppress_dismiss', False):
            return
        self._close_preview_popover()
        cb = self._on_dismiss_cb
        self._on_dismiss_cb = None
        self._on_save_cb = None
        self._allow_external_press_cb = None
        if cb is not None:
            cb()


class DirectSendPopover(AnnotationPopover):
    '''选区直发任务层：复用批注输入，但不提供「无预设」和保存批注语义。'''

    def __init__(self):
        AnnotationPopover.__init__(self)
        self.title_label.set_text(_('Send Selection to Agent'))
        send_label = _('Send to Agent')
        self.save_button.set_icon_name('mail-send-symbolic')
        self.save_button.set_tooltip_text(send_label)
        self.save_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [send_label])

    def set_presets(self, presets, include_custom=False):
        super().set_presets(presets, include_custom=False)