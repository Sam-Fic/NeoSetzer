#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
#
# 插图对话框落盘路径回归：保留真实图片扩展名、不覆盖同名图片、SVG 优先
# 转 PDF（失败再转 PNG）、其余非原生格式转 PNG（失败时保留原扩展名），
# 以及 \caption/\label 只出现在浮动体里。

import os
import tempfile
import unittest

from setzer.dialogs.insert_image.insert_image_controller import InsertImageController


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


class _Switch:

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


if __name__ == '__main__':
    unittest.main()
