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

import os
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gdk, Gio, GLib

from setzer.dialogs.insert_image.insert_image_viewgtk import InsertImageView
from setzer.app.service_locator import ServiceLocator
from setzer.helpers import toast
from setzer.helpers import file_dialog_folder
from setzer.widgets.search_highlight import escape_markup


class InsertImageController():
    '''处理"插入图片"对话框：从文件或剪贴板选取图片，落盘并生成 LaTeX 代码。'''

    SETTINGS_SECTION = 'app_insert_image_dialog'

    # LaTeX 引擎原生支持的图片格式：保持原扩展名，不做转码。
    NATIVE_IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.pdf')
    # SVG 是矢量格式：优先转成 PDF 保持可缩放，失败再退回 PNG。
    SVG_EXTENSIONS = ('.svg', '.svgz')
    IMAGE_EXTENSIONS = {
        '.png', '.jpg', '.jpeg', '.jpe', '.jfif', '.gif', '.bmp', '.webp',
        '.svg', '.svgz', '.tif', '.tiff', '.ico', '.ppm', '.pgm', '.pbm',
        '.eps', '.pdf',
    }

    def __init__(self, main_window):
        self.main_window = main_window
        self.settings = ServiceLocator.get_settings()
        self.view = InsertImageView(main_window)
        self.document = None
        self.clipboard_texture = None   # 当粘贴流程传入的纹理
        self.source_file_path = None    # 从文件选择的路径
        self._conversion_fell_back = False  # 转码失败，已按原格式落盘
        self.view.connect('closed', self._on_view_closed)
        self._connect_signals()

    def _connect_signals(self):
        self.view.cancel_button.connect('clicked', self._on_cancel)
        self.view.insert_button.connect('clicked', self._on_insert)
        self.view.save_defaults_button.connect('clicked', self._on_save_defaults)
        self.view.choose_button.connect('clicked', self._on_choose_file)
        self.view.source_row.connect('notify::selected', self._on_source_changed)
        self.view.filename_row.connect('changed', self._on_filename_changed)
        self.view.figure_switch.connect('notify::active', self._on_figure_switch_changed)

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------
    def open(self, document, texture=None):
        '''打开对话框。

        document: 当前激活文档（用于定位 images/ 与插入代码）
        texture:  若为粘贴流程，传入 Gdk.Texture（图片已就绪），
                  此时来源默认设为"剪贴板"且不可选文件。
        '''
        self.document = document
        self._set_source_file(None)
        self.view.choose_button.set_label(_('C_hoose…'))
        self.view.filename_row.set_text('')
        self.view.label_row.set_text('fig:')
        self.view.caption_row.set_text(_('Caption'))
        self.view.scale_row.set_value(1.0)
        self.view.width_row.set_text('')
        # 恢复上次保存的默认值
        try:
            saved = self.settings.get_value(self.SETTINGS_SECTION, 'defaults')
        except KeyError:
            saved = None
        self.view.apply_values(saved)
        self._update_text_rows_sensitivity()

        if texture is not None:
            self._set_clipboard_texture(texture)
            self.view.source_row.set_selected(1)  # 剪贴板
            self.view.choose_row.set_sensitive(False)
            self.view.source_row.set_sensitive(False)
            # 默认文件名 figureN
            self.view.set_filename(self._default_name())
        else:
            self._set_clipboard_texture(None)
            self.view.source_row.set_selected(0)  # 从文件
            self.view.choose_row.set_sensitive(True)
            self.view.source_row.set_sensitive(True)

        if document.get_dirname() is None:
            # 文档尚未保存：没有目录可保存 PNG，否则 _do_insert 里
            # os.path.join(None, ...) 会崩溃，figure 无法生成。先让用户
            # 保存文档以获取目标目录，仅当保存成功后再弹出图片对话框；
            # 用户取消保存则不展示（无目录可插入）。
            from setzer.dialogs.dialog_locator import DialogLocator
            DialogLocator.get_dialog('save_document').run(
                document,
                lambda context: self._present_if_saved(document, context),
                {'_track_save_result': True})
            return

        self.view.present(self.main_window)

    def _present_if_saved(self, document, context):
        # 保存框关闭期间用户可能已切换到另一文档；不要把旧文档重新设为
        # 控制器的当前目标，也不要在旧文档已关闭时打开它的插入对话框。
        if (not context or not context.get('save_success')
                or document not in ServiceLocator.get_workspace().open_documents):
            # 此路径的图片窗口尚未 present，取消保存不会产生 closed 信号。
            if self.document is document:
                self.document = None
                self._set_clipboard_texture(None)
                self._set_source_file(None)
            return
        self.open(document)

    # ------------------------------------------------------------------
    # 状态同步（Insert 的启用条件直接读视图里的状态，避免两处各存一份）
    # ------------------------------------------------------------------
    def _set_clipboard_texture(self, texture):
        self.clipboard_texture = texture
        self.view.set_clipboard_texture(texture)
        self.view.set_preview_texture(texture)

    def _set_source_file(self, path):
        # 先只写视图状态：set_source_file() 会刷新副标题并按状态重算按钮启用。
        self.source_file_path = path
        self.view.set_source_file_path(path)
        self.view.set_source_file(path)

    # ------------------------------------------------------------------
    # 信号处理
    # ------------------------------------------------------------------
    def _on_source_changed(self, row, pspec):
        is_clip = self.view.source_is_clipboard
        self.view.choose_row.set_sensitive(not is_clip)
        if is_clip:
            self.view.set_preview_texture(self.clipboard_texture)
            self.view.choose_button.set_label(_('C_hoose…'))
            if self.clipboard_texture is not None and not self.view.filename_row.get_text():
                self.view.set_filename(self._default_name())
        else:
            self._set_source_file(None)
        # 切换来源后图片是否就绪变了，Insert 的启用状态跟着更新。
        self.view.update_insert_sensitivity()

    def _on_filename_changed(self, row):
        self.view.update_insert_sensitivity()

    def _on_figure_switch_changed(self, switch, pspec):
        self._update_text_rows_sensitivity()

    def _update_text_rows_sensitivity(self):
        r'''Caption / Label 只对浮动体有意义。

        关闭 Figure 环境后仍插入 \caption{...} 会在 figure 外产生编译错误，
        因此把两行输入一并置灰（而不是静默丢弃用户已经填好的文字）。
        '''
        use_figure = self.view.figure_switch.get_active()
        self.view.caption_row.set_sensitive(use_figure)
        self.view.label_row.set_sensitive(use_figure)

    def _on_choose_file(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Select Image'))
        img_filter = Gtk.FileFilter()
        img_filter.set_name(_('Images'))
        for mime in ['image/png', 'image/jpeg', 'image/gif', 'image/bmp',
                     'image/svg+xml', 'image/webp', 'image/tiff',
                     'application/pdf']:
            img_filter.add_mime_type(mime)
        filters_model = Gio.ListStore.new(Gtk.FileFilter)
        filters_model.append(img_filter)
        dialog.set_filters(filters_model)
        dialog.set_default_filter(img_filter)
        # 初始目录用「上次文件对话框用过的文件夹」。
        last_folder = file_dialog_folder.get_last_folder()
        if last_folder is not None:
            dialog.set_initial_folder(Gio.File.new_for_path(last_folder))
        dialog.open(self.main_window, None, self._on_file_chosen)

    def _on_file_chosen(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            # 用户取消了对话框。
            return

        if file is not None:
            path = file.get_path()
            file_dialog_folder.remember_last_folder(path)
            self._set_source_file(path)
            # 用文件名（去扩展名）作为默认保存名
            base = os.path.splitext(os.path.basename(path))[0]
            if not self.view.filename_row.get_text():
                self.view.set_filename(base)
            # 预览
            try:
                texture = Gdk.Texture.new_from_file(file)
                self.view.set_preview_texture(texture)
            except Exception:
                self.view.set_preview_texture(None)

    def _on_cancel(self, button):
        self.view.close()

    def _on_view_closed(self, *_args):
        self.document = None
        self._set_clipboard_texture(None)
        self._set_source_file(None)

    def _on_insert(self, button):
        self._do_insert()

    def _on_save_defaults(self, button):
        self.settings.set_value(self.SETTINGS_SECTION, 'defaults', self.view.get_values())
        self.settings.pickle()
        # 视觉反馈：短暂改为 "Saved"
        original = self.view.save_defaults_button.get_label()
        self.view.save_defaults_button.set_label(_('Saved'))
        GLib.timeout_add(1200, self._restore_save_button_label, original)

    def _restore_save_button_label(self, label):
        self.view.save_defaults_button.set_label(label)
        return False

    # ------------------------------------------------------------------
    # 核心逻辑
    # ------------------------------------------------------------------
    def _default_name(self):
        folder = self._images_folder(create=False)
        if folder is None:
            return 'figure1'
        existing = [f for f in os.listdir(folder)] if os.path.isdir(folder) else []
        stems = {os.path.splitext(name)[0] for name in existing
                 if os.path.splitext(name)[1].lower() in self.NATIVE_IMAGE_EXTENSIONS}
        n = 1
        while 'figure{}'.format(n) in stems:
            n += 1
        return f'figure{n}'

    def _document_folder(self):
        folder = self.document.get_dirname()
        if folder is None:
            return None
        return folder

    def _images_folder(self, create=True):
        folder = self._document_folder()
        if folder is None:
            return None
        sub = self.view.subdir_row.get_text().strip() or 'images'
        images_dir = os.path.join(folder, sub)
        if create and not os.path.isdir(images_dir):
            os.makedirs(images_dir, exist_ok=True)
        return images_dir

    def _ensure_graphicx(self):
        # 通过 document 的 add_packages 机制确保 graphicx 已加载
        try:
            self.document.add_packages(['graphicx'])
            # 若使用 [H]，还需要 float 包
            if self._selected_placement() == 'H':
                self.document.add_packages(['float'])
        except Exception:
            pass

    def _selected_placement(self):
        selected = self.view.placement_row.get_selected()
        return InsertImageView.PLACEMENT_OPTIONS[selected][0]

    def _build_latex(self, relative_path):
        scale = self.view.scale_row.get_value()
        width = self.view.width_row.get_text().strip()
        caption = self.view.caption_row.get_text().strip()
        label = self.view.label_row.get_text().strip()

        # 构造 includegraphics 选项
        opts = []
        if width:
            opts.append(f'width={width}')
        else:
            opts.append(f'scale={scale:.2f}')
        opt_str = '[' + ','.join(opts) + ']' if opts else ''

        inner = f'\\includegraphics{opt_str}{{{relative_path}}}'

        use_figure = self.view.figure_switch.get_active()
        centered = self.view.centered_switch.get_active()

        body = inner
        if centered:
            body = '\\begin{center}\n\t' + inner + '\n\\end{center}'
        if use_figure:
            if caption:
                body += f'\n\\caption{{{caption}}}'
            if label:
                body += f'\n\\label{{{label}}}'
            placement = self._selected_placement()
            tex = f'\\begin{{figure}}[{placement}]\n\t{body}\n\\end{{figure}}'
        else:
            tex = body
        return tex

    def _do_insert(self):
        folder = self._document_folder()
        if folder is None:
            # 文档尚未保存：先要求保存
            from setzer.dialogs.dialog_locator import DialogLocator
            document = self.document
            DialogLocator.get_dialog('save_document').run(
                document,
                lambda context: self._after_save_then_insert(document, context),
                {'document_save_action': 'save', '_track_save_result': True})
            return

        images_dir = self._images_folder(create=True)
        requested_name = self.view.filename_row.get_text().strip()
        if not requested_name:
            self._notify_unavailable(_('Enter a file name for the image first.'))
            return

        # 剪贴板统一保存为真正的 PNG；文件来源按真实格式落盘，
        # 非原生格式先尝试转成 PNG。
        fell_back = False
        if self.view.source_is_clipboard:
            texture = self.clipboard_texture
            if texture is None:
                # 纹理只存在于内存，丢失后无法恢复：明确告知并切到文件来源。
                self._notify_unavailable(
                    _('The pasted image is no longer available. Choose an image file instead.'))
                self.view.source_row.set_selected(0)
                return
            name = self._image_filename(requested_name, '.png')
            target_path = self._available_target_path(images_dir, name)
            texture.save_to_png(target_path)
        else:
            src = self.source_file_path
            if src is None:
                self._notify_unavailable(
                    _('No image file chosen yet. Use “Choose…” to pick one.'))
                return
            if not os.path.isfile(src):
                self._notify_unavailable(
                    _('The image file could not be found: {}')
                    .format(os.path.basename(src)))
                self._set_source_file(None)
                return
            target_path = self._materialize_file_image(
                src, images_dir, requested_name)
            if target_path is None:
                self._notify_unavailable(
                    _('“{}” is not an image file that can be inserted.')
                    .format(os.path.basename(src)))
                return
            fell_back = self._conversion_fell_back

        subdir = self.view.subdir_row.get_text().strip() or 'images'
        relative_path = os.path.join(subdir, os.path.basename(target_path))
        relative_path = relative_path.replace(os.sep, '/')

        self._ensure_graphicx()
        tex = self._build_latex(relative_path)

        # 插入到光标处
        self.document.insert_symbol_at_cursor(tex)
        self.view.close()
        if fell_back:
            toast.show(
                _('Could not convert “{}” to a format LaTeX can use; the inserted file may not compile.')
                .format(os.path.basename(target_path)),
                timeout=8, key='insert-image-format-fallback')

    def _notify_unavailable(self, message):
        '''插入前提不满足时的统一反馈（对话框内 toast，不打断输入）。

        以前这些分支直接 return，按钮看起来完全没反应。
        Adw.Toast 的 title 按 Pango markup 解析，文件名需转义。
        '''
        import gi
        gi.require_version('Adw', '1')
        from gi.repository import Adw
        item = Adw.Toast.new(escape_markup(message))
        item.set_timeout(6)
        self.view.get_toast_overlay().add_toast(item)

    def _after_save_then_insert(self, document, arguments):
        # 文档未保存时先保存；保存完成后剪贴板纹理已丢失，
        # 改为从文件选择图片重新打开对话框。取消/失败不得重开。
        if not arguments or not arguments.get('save_success'):
            return
        if document not in ServiceLocator.get_workspace().open_documents:
            return
        self.open(document, texture=None)

    def _copy_file(self, src, dst):
        import shutil
        shutil.copyfile(src, dst)

    def _image_filename(self, requested_name, extension):
        '''清洗用户输入的文件名并补上真实扩展名。'''
        return self._sanitize(requested_name) + extension

    def _available_target_path(self, images_dir, name, source_path=None):
        '''不覆盖已有图片：同名时追加 -1/-2…；源文件即目标时原样复用。'''
        target = os.path.join(images_dir, name)
        if source_path is not None and self._same_file(source_path, target):
            return target
        stem, extension = os.path.splitext(name)
        index = 1
        while os.path.exists(target):
            target = os.path.join(
                images_dir, '{}-{}{}'.format(stem, index, extension))
            index += 1
        return target

    @staticmethod
    def _same_file(first, second):
        try:
            return os.path.samefile(first, second)
        except OSError:
            return os.path.abspath(first) == os.path.abspath(second)

    def _materialize_file_image(self, src, images_dir, requested_name):
        '''把选中的图片落盘并返回目标路径；无法处理时返回 None。

        LaTeX 引擎原生只支持 png/jpg/pdf（eps 视驱动而定）。SVG 先转成
        矢量 PDF（缩放保持清晰），失败再转 PNG；webp/gif/bmp 等直接转
        PNG。转码失败时退回原扩展名复制，而不是把非 PNG 字节伪装成
        .png（后者编译必失败且难以排查）。退回时置
        _conversion_fell_back，由调用方提示用户该格式可能编译不过。
        '''
        self._conversion_fell_back = False
        extension = os.path.splitext(src)[1].lower()
        if extension not in self.IMAGE_EXTENSIONS:
            return None

        if extension in self.NATIVE_IMAGE_EXTENSIONS:
            name = self._image_filename(requested_name, extension)
            target = self._available_target_path(
                images_dir, name, source_path=src)
            if not self._same_file(src, target):
                self._copy_file(src, target)
            return target

        if extension in self.SVG_EXTENSIONS:
            pdf_name = self._image_filename(requested_name, '.pdf')
            pdf_target = self._available_target_path(
                images_dir, pdf_name, source_path=src)
            if self._save_svg_as_pdf(src, pdf_target):
                return pdf_target

        png_name = self._image_filename(requested_name, '.png')
        png_target = self._available_target_path(
            images_dir, png_name, source_path=src)
        if self._save_as_png(src, png_target):
            return png_target

        self._conversion_fell_back = True
        name = self._image_filename(requested_name, extension)
        target = self._available_target_path(
            images_dir, name, source_path=src)
        if not self._same_file(src, target):
            self._copy_file(src, target)
        return target

    @staticmethod
    def _save_as_png(src, dst):
        '''用 GdkPixbuf 把非原生格式转成 PNG；失败时清理半成品。'''
        try:
            gi.require_version('GdkPixbuf', '2.0')
            from gi.repository import GdkPixbuf
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(src)
            pixbuf.savev(dst, 'png', [], [])
        except Exception:
            InsertImageController._remove_partial(dst)
            return False
        return True

    @classmethod
    def _save_svg_as_pdf(cls, src, dst):
        '''把 SVG 转成矢量 PDF；进程内 Rsvg 不可用时再尝试外部转换器。'''
        if cls._svg_to_pdf_with_rsvg(src, dst):
            return True
        if cls._svg_to_pdf_with_cli(src, dst):
            return True
        return False

    @staticmethod
    def _svg_to_pdf_with_rsvg(src, dst):
        '''用 Rsvg + cairo 在进程内生成 PDF，保持矢量。'''
        try:
            import cairo
            import gi
            gi.require_version('Rsvg', '2.0')
            from gi.repository import Rsvg

            handle = Rsvg.Handle.new_from_file(src)
            try:
                has_size, width, height = handle.get_intrinsic_size_in_pixels()
            except Exception:
                has_size, width, height = False, 0, 0
            if not has_size or width <= 0 or height <= 0:
                dimensions = handle.get_dimensions()
                width, height = dimensions.width, dimensions.height
            if width <= 0 or height <= 0:
                return False

            # SVG 的 px 按 96 dpi 定义，PDF 的坐标单位是 pt（72 dpi）。
            scale = 72.0 / 96.0
            surface = cairo.PDFSurface(dst, width * scale, height * scale)
            # PDF 1.4 的兼容性最好；旧版 pdfTeX 对 1.5+ 的对象流支持不稳。
            pdf_version = getattr(cairo, 'PDF_VERSION_1_4', None)
            if pdf_version is not None:
                try:
                    surface.restrict_to_version(pdf_version)
                except Exception:
                    pass
            try:
                context = cairo.Context(surface)
                context.scale(scale, scale)
                viewport = Rsvg.Rectangle()
                viewport.x = 0
                viewport.y = 0
                viewport.width = width
                viewport.height = height
                rendered = handle.render_document(context, viewport)
            finally:
                surface.finish()
            if not rendered:
                raise RuntimeError('Rsvg render returned false')
            return InsertImageController._looks_like_pdf(dst)
        except Exception:
            InsertImageController._remove_partial(dst)
            return False

    @staticmethod
    def _svg_to_pdf_with_cli(src, dst):
        '''Rsvg 不可用时，用 rsvg-convert 或 Inkscape 生成 PDF。'''
        import shutil
        import subprocess

        commands = []
        if shutil.which('rsvg-convert'):
            commands.append(['rsvg-convert', '-f', 'pdf', '-o', dst, src])
        if shutil.which('inkscape'):
            commands.append(['inkscape', src, '--export-type=pdf',
                             '--export-filename=' + dst])
        for command in commands:
            try:
                subprocess.run(
                    command, check=True, timeout=30,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if InsertImageController._looks_like_pdf(dst):
                    return True
            except Exception:
                pass
            InsertImageController._remove_partial(dst)
        return False

    @staticmethod
    def _looks_like_pdf(path):
        try:
            with open(path, 'rb') as file:
                return file.read(4) == b'%PDF'
        except OSError:
            return False

    @staticmethod
    def _remove_partial(path):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    def _sanitize(self, name):
        # 清洗非法文件名字符（保留字母数字 _ -）
        keep = []
        for ch in name:
            if ch.isalnum() or ch in ('_', '-'):
                keep.append(ch)
            else:
                keep.append('_')
        return ''.join(keep)
