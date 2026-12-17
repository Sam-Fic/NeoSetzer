#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
#
# 插图对话框落盘路径回归：保留真实图片扩展名、不覆盖同名图片、SVG 优先
# 转 PDF（失败再转 PNG）、其余非原生格式转 PNG（失败时保留原扩展名），
# 以及 \caption/\label 只出现在浮动体里。

import builtins
import os
import tempfile
import unittest

from setzer.dialogs.insert_image.insert_image_controller import InsertImageController
from setzer.dialogs.insert_image.insert_image_viewgtk import InsertImageView

# 对话框文案走 builtins._；无显示测试不经过 setzer.in 启动注入。
builtins._ = lambda text: text


def _make_controller():
    # 这些方法不依赖 GTK 控件；跳过 __init__ 以避开真实对话框构建。
    return InsertImageController.__new__(InsertImageController)


class _TextRow:

    def __init__(self, text=''):
        self.text = text

    def get_text(self):
        return self.text

    def get_value(self):
        return 1.0

    def get_selected(self):
        return 0


class _SignalStub:

    def connect(self, signal, handler):
        pass


class _Switch(_SignalStub):

    def __init__(self, active):
        self.active = active

    def get_active(self):
        return self.active


class _ViewStub:

    def __init__(self, figure=True, centered=False, caption='Cap', label='fig:x'):
        self.figure_switch = _Switch(figure)
        self.centered_switch = _Switch(centered)
        self.caption_row = _TextRow(caption)
        self.label_row = _TextRow(label)
        self.width_row = _TextRow('')
        self.scale_row = _TextRow()
        self.placement_row = _TextRow()


class MaterializeFileImageTest(unittest.TestCase):

    def _write(self, directory, name, data=b'data'):
        path = os.path.join(directory, name)
        with open(path, 'wb') as file:
            file.write(data)
        return path

    def test_png_and_jpeg_keep_their_real_extension(self):
        controller = _make_controller()
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            for name in ('plot.png', 'photo.jpg', 'figure.pdf'):
                source = self._write(root, name)
                target = controller._materialize_file_image(
                    source, images_dir, 'figure')
                self.assertEqual(
                    os.path.basename(target),
                    'figure' + os.path.splitext(name)[1],
                    msg='{0} must keep its own extension'.format(name))
                self.assertFalse(controller._conversion_fell_back)

    def test_existing_target_is_not_overwritten(self):
        controller = _make_controller()
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            existing = self._write(images_dir, 'figure.png', b'first')
            source = self._write(root, 'plot.png', b'second')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            self.assertEqual(os.path.basename(target), 'figure-1.png')
            with open(existing, 'rb') as file:
                self.assertEqual(file.read(), b'first')

    def test_source_inside_images_directory_is_reused(self):
        controller = _make_controller()
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            source = self._write(images_dir, 'figure.png')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            # 同文件不做 copy，也不生成 figure-1.png。
            self.assertEqual(os.path.abspath(target), os.path.abspath(source))
            self.assertEqual(sorted(os.listdir(images_dir)), ['figure.png'])

    def test_non_image_extension_is_rejected(self):
        controller = _make_controller()
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            source = self._write(root, 'notes.txt')

            self.assertIsNone(controller._materialize_file_image(
                source, images_dir, 'figure'))

    def test_svg_is_converted_to_pdf_first(self):
        controller = _make_controller()
        calls = []
        controller._save_svg_as_pdf = lambda src, dst: calls.append('pdf') or True
        controller._save_as_png = lambda src, dst: calls.append('png') or True
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            source = self._write(root, 'diagram.svg', b'<svg/>')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            self.assertEqual(os.path.basename(target), 'figure.pdf')
            self.assertEqual(calls, ['pdf'])
            self.assertFalse(controller._conversion_fell_back)

    def test_svg_falls_back_to_png_when_pdf_conversion_fails(self):
        controller = _make_controller()
        calls = []
        controller._save_svg_as_pdf = lambda src, dst: calls.append('pdf') or False
        controller._save_as_png = lambda src, dst: calls.append('png') or True
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            source = self._write(root, 'diagram.svg', b'<svg/>')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            self.assertEqual(os.path.basename(target), 'figure.png')
            self.assertEqual(calls, ['pdf', 'png'])
            self.assertFalse(controller._conversion_fell_back)

    def test_svg_keeps_its_extension_when_all_conversions_fail(self):
        controller = _make_controller()
        controller._save_svg_as_pdf = lambda src, dst: False
        controller._save_as_png = lambda src, dst: False
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            source = self._write(root, 'diagram.svg', b'<svg/>')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            self.assertEqual(os.path.basename(target), 'figure.svg')
            self.assertTrue(controller._conversion_fell_back)

    def test_non_svg_does_not_try_pdf(self):
        controller = _make_controller()
        controller._save_svg_as_pdf = lambda src, dst: self.fail(
            'PDF path used for a non-SVG source')
        controller._save_as_png = lambda src, dst: True
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            source = self._write(root, 'diagram.webp', b'<svg/>')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            self.assertEqual(os.path.basename(target), 'figure.png')

    def test_unconvertible_format_keeps_its_extension(self):
        controller = _make_controller()
        with tempfile.TemporaryDirectory() as root:
            images_dir = os.path.join(root, 'images')
            os.makedirs(images_dir)
            # 伪 webp：GdkPixbuf 无法解码，不能产出伪 .png。
            source = self._write(root, 'diagram.webp', b'not-a-webp')

            target = controller._materialize_file_image(
                source, images_dir, 'figure')

            self.assertEqual(os.path.basename(target), 'figure.webp')
            self.assertTrue(controller._conversion_fell_back)


class BuildLatexCaptionTest(unittest.TestCase):

    def test_caption_and_label_stay_inside_figure(self):
        controller = _make_controller()
        controller.view = _ViewStub(figure=True)

        tex = controller._build_latex('images/figure.png')

        self.assertIn(r'\begin{figure}', tex)
        self.assertIn(r'\caption{Cap}', tex)
        self.assertIn(r'\label{fig:x}', tex)

    def test_caption_and_label_are_omitted_without_figure(self):
        controller = _make_controller()
        controller.view = _ViewStub(figure=False)

        tex = controller._build_latex('images/figure.png')

        self.assertNotIn(r'\caption', tex)
        self.assertNotIn(r'\label', tex)
        self.assertNotIn(r'\begin{figure}', tex)


class _ButtonStub(_SignalStub):

    def __init__(self):
        self.sensitive = None

    def set_sensitive(self, value):
        self.sensitive = value


class _FilenameRow(_TextRow, _SignalStub):

    def __init__(self, text='', on_changed=None):
        _TextRow.__init__(self, text)
        self.on_changed = on_changed

    def connect(self, signal, handler):
        self.on_changed = handler

    def set_text(self, text):
        self.text = text
        if self.on_changed is not None:
            self.on_changed(self)


class _SourceRow(_SignalStub):
    # 模拟 ComboRow 的 selected 属性。

    def __init__(self):
        self._selected = 0
        self.sensitive = True
        self.handlers = []

    def get_selected(self):
        return self.selected

    @property
    def selected(self):
        return self._selected

    @selected.setter
    def selected(self, index):
        self._selected = index
        for handler in self.handlers:
            handler(self, None)

    def set_selected(self, index):
        self.selected = index

    def set_sensitive(self, value):
        self.sensitive = value

    def connect(self, signal, handler):
        self.handlers.append(handler)


class _PreviewStub:

    def __init__(self):
        self.visible = False
        self.paintable = None

    def set_paintable(self, paintable):
        self.paintable = paintable

    def set_visible(self, visible):
        self.visible = visible


class _ChooseRowStub(_SignalStub):

    def __init__(self):
        self.sensitive = True
        self.subtitle = None
        self.tooltip = None

    def set_sensitive(self, value):
        self.sensitive = value

    def set_subtitle(self, subtitle):
        self.subtitle = subtitle

    def set_tooltip_text(self, text):
        self.tooltip = text


class _ChooseButtonStub(_SignalStub):

    def __init__(self):
        self.label = 'Choose…'

    def connect(self, signal, handler):
        pass

    def set_label(self, label):
        self.label = label


class _ViewStateStub:
    # View stub for insert-button state only; no real GTK widgets.

    source_is_clipboard = property(
        lambda self: self.source_row.get_selected() == 1)
    clipboard_texture = property(lambda self: self._clipboard_texture)
    source_file_path = property(lambda self: self._source_file_path)
    update_insert_sensitivity = InsertImageView.update_insert_sensitivity
    _has_image = InsertImageView._has_image
    set_clipboard_texture = InsertImageView.set_clipboard_texture
    set_source_file_path = InsertImageView.set_source_file_path
    set_source_file = InsertImageView.set_source_file
    set_preview_texture = InsertImageView.set_preview_texture

    def __init__(self):
        self._clipboard_texture = None
        self._source_file_path = None
        self.preview = _PreviewStub()
        self.insert_button = _ButtonStub()
        self.choose_row = _ChooseRowStub()
        self.choose_button = _ChooseButtonStub()
        self.source_row = _SourceRow()
        self.filename_row = _FilenameRow()
        self.cancel_button = _ButtonStub()
        self.save_defaults_button = _ButtonStub()
        self.choose_button = _ChooseButtonStub()
        self.figure_switch = _Switch(True)

    def get_toast_overlay(self):
        return None


class InsertButtonSensitivityTest(unittest.TestCase):
    # Insert must track whether an image is ready, not just a name.

    def _controller(self):
        controller = _make_controller()
        controller.view = _ViewStateStub()
        controller.clipboard_texture = None
        controller.source_file_path = None
        controller._notified = []
        controller._notify_unavailable = controller._notified.append
        controller._document_folder = lambda: 'doc'
        controller._images_folder = lambda create=True: 'doc/images'
        # 模拟真实控件信号：文件名变化、来源切换都会同步到 Insert 状态。
        controller.view.filename_row.on_changed = controller._on_filename_changed
        controller.view.source_row.handlers.append(controller._on_source_changed)
        return controller

    def test_filename_alone_does_not_enable_insert(self):
        controller = self._controller()

        controller.view.filename_row.set_text('figure1')

        self.assertTrue(controller.view.filename_row.get_text())

        self.assertFalse(controller.view.insert_button.sensitive)

    def test_file_source_enables_insert_only_with_chosen_file(self):
        controller = self._controller()
        controller.view.filename_row.set_text('figure1')

        controller._set_source_file('one.png')
        self.assertTrue(controller.view.insert_button.sensitive)

        # 切到剪贴板来源：没有纹理，即使仍记着文件路径也不能插入。
        controller.view.source_row.set_selected(1)
        self.assertFalse(controller.view.insert_button.sensitive)
        controller.view.source_row.set_selected(0)
        # 切回文件来源时清掉了路径，需要重新选择图片。
        self.assertFalse(controller.view.insert_button.sensitive)
        controller._set_source_file('one.png')
        self.assertTrue(controller.view.insert_button.sensitive)

    def test_clipboard_source_requires_texture(self):
        controller = self._controller()
        controller.view.filename_row.set_text('figure1')
        controller.view.source_row.set_selected(1)

        self.assertFalse(controller.view.insert_button.sensitive)
        controller._set_clipboard_texture(object())
        self.assertTrue(controller.view.insert_button.sensitive)

    def test_insert_without_file_notifies_instead_of_silent_return(self):
        controller = self._controller()
        controller.view.filename_row.set_text('figure1')

        controller._do_insert()

        self.assertEqual(len(controller._notified), 1)

    def test_insert_with_missing_file_notifies_and_clears_path(self):
        controller = self._controller()
        controller.view.filename_row.set_text('figure1')
        # 文件不存在：控制器在插入时再校验，并清掉失效路径。
        controller._set_source_file('setzer-definitely-missing.png')

        controller._do_insert()

        self.assertEqual(len(controller._notified), 1)
        self.assertIsNone(controller.source_file_path)
        self.assertFalse(controller.view.insert_button.sensitive)

    def test_insert_with_lost_clipboard_texture_notifies(self):
        controller = self._controller()
        controller.view.filename_row.set_text('figure1')
        controller.view.source_row.set_selected(1)

        controller._do_insert()

        self.assertEqual(len(controller._notified), 1)
        # 纹理丢失无法恢复，切回文件来源让用户重新选择。
        self.assertEqual(controller.view.source_row.get_selected(), 0)


if __name__ == '__main__':
    unittest.main()
