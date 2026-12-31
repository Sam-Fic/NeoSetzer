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
# along with this program at <http://www.gnu.org/licenses/>

import os.path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GLib, Pango

from setzer.app.ui_zoom import UIZoomManager

from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers.ellipsize import ellipsize_row_subtitle
from setzer.widgets.search_highlight import escape_markup


class InsertImageView(DialogView):

    # 浮动位置参数预设（含 float 包提供的 [H] 选项说明）
    # (key, msgid) — labels are translated at runtime in __init__,
    # because module-level _() calls are not allowed before gettext.install.
    PLACEMENT_OPTIONS = [
        ('htbp', 'htbp (here, top, bottom, page) — most flexible, default'),
        ('ht',   'ht (here, top) — common default'),
        ('h',    'h (here only)'),
        ('t',    't (top)'),
        ('b',    'b (bottom)'),
        ('p',    'p (separate float page)'),
        ('H',    'H (HERE, forced in place by float package)'),
        ('h!',   'h! (here, override restrictions with !)'),
    ]

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)
        # 图片就绪状态（由控制器写入），决定 Insert 是否可用。
        self._clipboard_texture = None
        self._source_file_path = None
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度内容驱动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(680))

        # 工具栏
        self.headerbar.set_title_widget(Adw.WindowTitle(title=_('Insert Image')))
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)

        self.cancel_button = Gtk.Button.new_with_mnemonic(_('_Cancel'))
        self.headerbar.pack_start(self.cancel_button)

        self.save_defaults_button = Gtk.Button(icon_name='document-save-symbolic')
        self.save_defaults_button.set_tooltip_text(_('Store the current options to be used next time'))
        self.save_defaults_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Store the current options to be used next time')])
        self.save_defaults_button.add_css_class('flat')
        self.save_defaults_button.set_can_focus(True)
        self.headerbar.pack_start(self.save_defaults_button)

        self.insert_button = Gtk.Button.new_with_mnemonic(_('_Insert'))
        self.insert_button.add_css_class('suggested-action')
        self.insert_button.set_sensitive(False)
        self.headerbar.pack_end(self.insert_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）；未选图时按钮
        # insensitive，Return 即无动作。
        self.set_default_widget(self.insert_button)

        # 滚动内容
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))
        scrolled.set_child(content)
        # 对话框内 toast：前提不满足（没选图、纹理丢失、文件消失）时
        # 在按钮旁给出反馈，而不是让 Insert 看起来毫无反应。
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_vexpand(True)
        self.toast_overlay.set_child(scrolled)
        self.topbox.append(self.toast_overlay)

        # ---- 来源组 ----
        src_group = Adw.PreferencesGroup()
        src_group.set_title(_('Image Source'))

        self.source_row = Adw.ComboRow()
        self.source_row.set_title(_('Source'))
        self.source_row.set_subtitle(_('Where the image comes from'))
        self.source_row.set_tooltip_text(_('Pick an image file or use the picture currently on the clipboard'))
        self.source_model = Gtk.StringList.new([_('From file…'), _('From clipboard (pasted)')])
        self.source_row.set_model(self.source_model)
        src_group.add(self.source_row)

        self.choose_row = Adw.ActionRow()
        self.choose_row.set_title(_('Image File'))
        self.choose_row.set_subtitle(_('No file chosen'))
        # 图片完整路径保留头尾；选中后 tooltip 给出完整路径。
        ellipsize_row_subtitle(self.choose_row)
        self.choose_button = Gtk.Button.new_with_mnemonic(_('C_hoose…'))
        self.choose_button.set_valign(Gtk.Align.CENTER)
        self.choose_row.add_suffix(self.choose_button)
        self.choose_row.set_activatable_widget(self.choose_button)
        src_group.add(self.choose_row)

        # 预览（仅在有图片时显示）
        self.preview = Gtk.Picture()
        self.preview.set_size_request(UIZoomManager.scale_px(240), UIZoomManager.scale_px(160))
        self.preview.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.preview.add_css_class('card')
        # 圆角只画在 Picture 的 CSS 盒上；贴图本身不会自动贴圆角，
        # 需要 overflow HIDDEN 把图像裁到圆角内（同 ai-annotation-thumb）。
        self.preview.set_overflow(Gtk.Overflow.HIDDEN)
        self.preview.set_margin_top(UIZoomManager.scale_px(6))
        self.preview.set_visible(False)
        preview_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        preview_box.set_halign(Gtk.Align.CENTER)
        preview_box.append(self.preview)
        src_group.add(preview_box)

        content.append(src_group)

        # ---- 文件保存组 ----
        save_group = Adw.PreferencesGroup()
        save_group.set_title(_('Save Location'))

        self.filename_row = Adw.EntryRow()
        self.filename_row.set_title(_('File name (without extension)'))
        self.filename_row.set_tooltip_text(_('Base name used when saving the image; the actual extension depends on the image format'))
        save_group.add(self.filename_row)

        self.subdir_row = Adw.EntryRow()
        self.subdir_row.set_title(_('Subfolder'))
        self.subdir_row.set_text('images')
        self.subdir_row.set_tooltip_text(_('Subfolder inside the document folder where the image is stored'))
        save_group.add(self.subdir_row)

        # description 按 Pango markup 解析，尖括号必须转义，否则会被当成标签。
        save_group.set_description(GLib.markup_escape_text(_(
            'Saved into "<document folder>/<subfolder>/". Clipboard images are saved as PNG; '
            'SVG is converted to PDF to stay scalable; other unsupported formats are converted to PNG.'), -1))

        content.append(save_group)

        # ---- 排版组 ----
        layout_group = Adw.PreferencesGroup()
        layout_group.set_title(_('Layout'))

        self.placement_row = Adw.ComboRow()
        self.placement_row.set_title(_('Float placement'))
        self.placement_row.set_subtitle(_('For example [ht] — use "H" for forced in-place (needs float package)'))

        # 为下拉列表项设置自定义 factory，使每个选项都有完整文字的悬停气泡
        def _setup_list_item(factory, list_item):
            label = Gtk.Label()
            label.set_xalign(0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            list_item.set_child(label)

        def _bind_list_item(factory, list_item):
            child = list_item.get_child()
            if isinstance(child, Gtk.Label):
                text = list_item.get_item().get_string()
                child.set_label(text)
                child.set_tooltip_text(text)

        list_factory = Gtk.SignalListItemFactory()
        list_factory.connect('setup', _setup_list_item)
        list_factory.connect('bind', _bind_list_item)

        placement_labels = [_('htbp (here, top, bottom, page) — most flexible, default'),
                             _('ht (here, top) — common default'),
                             _('h (here only)'),
                             _('t (top)'),
                             _('b (bottom)'),
                             _('p (separate float page)'),
                             _('H (HERE, forced in place by float package)'),
                             _('h! (here, override restrictions with !)')]
        self.placement_row.set_model(Gtk.StringList.new(placement_labels))
        self.placement_row.set_list_factory(list_factory)
        self.placement_row.set_selected(1)  # 默认 ht
        layout_group.add(self.placement_row)

        self.scale_row = Adw.SpinRow()
        self.scale_row.set_title(_('Scale'))
        self.scale_row.set_subtitle(_('Relative size, 1.0 = original'))
        self.scale_row.set_digits(2)
        adjustment_scale = Gtk.Adjustment(value=1.0, lower=0.05, upper=5.0, step_increment=0.05, page_increment=0.25)
        self.scale_row.set_adjustment(adjustment_scale)
        layout_group.add(self.scale_row)

        self.width_row = Adw.EntryRow()
        self.width_row.set_title(_('Width (optional, such as 0.8\\textwidth)'))
        layout_group.add(self.width_row)

        self.centered_switch = Adw.SwitchRow()
        self.centered_switch.set_title(_('Center the Image'))
        self.centered_switch.set_subtitle(_('Wrap in \\begin{center}…\\end{center}'))
        self.centered_switch.set_active(True)
        layout_group.add(self.centered_switch)

        self.figure_switch = Adw.SwitchRow()
        self.figure_switch.set_title(_('Use Figure Environment'))
        self.figure_switch.set_subtitle(_('Floating wrapper with caption &amp; label'))
        self.figure_switch.set_active(True)
        layout_group.add(self.figure_switch)

        content.append(layout_group)

        # ---- 文本组 ----
        text_group = Adw.PreferencesGroup()
        text_group.set_title(_('Caption &amp; Label'))

        self.caption_row = Adw.EntryRow()
        self.caption_row.set_title(_('Caption'))
        self.caption_row.set_tooltip_text(_('Text shown below the image; leave empty for no caption'))
        self.caption_row.set_text(_('Caption'))
        text_group.add(self.caption_row)

        self.label_row = Adw.EntryRow()
        self.label_row.set_title(_('Label (for \\ref)'))
        self.label_row.set_tooltip_text(_('Identifier used with \\ref to cross-reference this figure'))
        self.label_row.set_text('fig:')
        text_group.add(self.label_row)

        text_group.set_description(_('Label is referenced with \\ref{label}. Leave "fig:" prefix or customize.'))

        content.append(text_group)

        # 内容已挂到 self.topbox（DialogView 的 ToolbarView 内容区）
        self._apply_row_tooltips()

    def _apply_row_tooltips(self):
        '''给所有 PreferenceRow 在缺少显式 tooltip 时，用其标题作为悬停气泡，
        以便标题被折叠/省略时仍能通过鼠标悬停查看完整文字。'''
        def walk(widget):
            if isinstance(widget, Adw.PreferencesRow) and not widget.get_tooltip_text():
                title = widget.get_title()
                if title:
                    widget.set_tooltip_text(title)
            child = widget.get_first_child()
            while child is not None:
                walk(child)
                child = child.get_next_sibling()
        walk(self.topbox)

    def get_toast_overlay(self):
        return self.toast_overlay

    # 工具属性
    @property
    def source_is_clipboard(self):
        return self.source_row.get_selected() == 1

    def set_preview_texture(self, texture):
        if texture is not None:
            self.preview.set_paintable(texture)
            self.preview.set_visible(True)
        else:
            self.preview.set_paintable(None)
            self.preview.set_visible(False)
        self.update_insert_sensitivity()

    def set_source_file(self, file_path):
        if file_path:
            # 行内只显示文件名；完整路径放在 tooltip，便于区分同名文件。
            # 副标题按 Pango markup 解析，文件名里的 `&` / `<` 必须转义
            # （gtk-pitfalls §4.8）。
            self.choose_row.set_subtitle(escape_markup(os.path.basename(file_path)))
            self.choose_row.set_tooltip_text(file_path)
            self.choose_button.set_label(_('Change…'))
        else:
            self.choose_row.set_subtitle(_('No file chosen'))
            self.choose_row.set_tooltip_text(None)
            self.choose_button.set_label(_('C_hoose…'))
        self.update_insert_sensitivity()

    def set_filename(self, name):
        self.filename_row.set_text(name)

    def update_insert_sensitivity(self):
        '''Insert 只在“有图可插且文件名非空”时可用。

        旧实现只看文件名：用户随手敲个名字，Insert 就亮起，点下去却因为
        没有文件/纹理而静默返回，看起来像按钮坏了。
        '''
        self.insert_button.set_sensitive(self._has_image())

    def _has_image(self):
        '''图片是否真的就绪：剪贴板来源要有纹理，文件来源要有已选路径。

        （文件是否仍然存在由控制器在插入时再校验，这里只负责启用状态。）
        '''
        if not self.filename_row.get_text().strip():
            return False
        if self.source_is_clipboard:
            return self._clipboard_texture is not None
        return bool(self._source_file_path)

    @property
    def clipboard_texture(self):
        return self._clipboard_texture

    def set_clipboard_texture(self, texture):
        self._clipboard_texture = texture
        self.update_insert_sensitivity()

    @property
    def source_file_path(self):
        return self._source_file_path

    def set_source_file_path(self, path):
        self._source_file_path = path
        self.update_insert_sensitivity()

    def get_values(self):
        '''返回当前可持久化为默认值的选项。'''
        return {
            'subdir': self.subdir_row.get_text().strip() or 'images',
            'placement_index': self.placement_row.get_selected(),
            'scale': self.scale_row.get_value(),
            'width': self.width_row.get_text().strip(),
            'centered': self.centered_switch.get_active(),
            'figure': self.figure_switch.get_active(),
        }

    def apply_values(self, values):
        '''从已保存的默认值恢复选项（不影响文件名/图片来源等每次插入相关项）。'''
        if not isinstance(values, dict):
            return
        if 'subdir' in values:
            self.subdir_row.set_text(str(values['subdir']))
        if 'placement_index' in values:
            self.placement_row.set_selected(int(values['placement_index']))
        if 'scale' in values:
            self.scale_row.set_value(float(values['scale']))
        if 'width' in values:
            self.width_row.set_text(str(values['width']))
        if 'centered' in values:
            self.centered_switch.set_active(bool(values['centered']))
        if 'figure' in values:
            self.figure_switch.set_active(bool(values['figure']))
