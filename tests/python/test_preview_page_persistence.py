#!/usr/bin/env python3
# coding: utf-8
#
# 预览页码在重启后的恢复：
# * LaTeX：PDF 未被重建时恢复精确滚动位置，被重建时退回按页码恢复；
# * Typst：页码交给 Tinymist 页面维护，这里只测状态文件的存/取与寄存逻辑。

import ast
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_SETTINGS = 'setzer/settings/document_settings.py'
PREVIEW_ZOOM_MANAGER = 'setzer/document/preview/preview_zoom_manager.py'


def load_class_methods(path, class_name, names):
    source = ROOT / path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    nodes = [node for node in cls.body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in nodes}
    if missing:
        raise AssertionError('%s 缺少方法: %s'
                             % (class_name, ', '.join(sorted(missing))))
    namespace = {'os': os}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'),
         namespace)
    return namespace


def load_functions(names):
    return load_class_methods(DOCUMENT_SETTINGS, 'DocumentSettings', names)


class FakeContent(object):
    scrolling_offset_x = 0.0
    scrolling_offset_y = 120.0


class FakeView(object):

    def __init__(self):
        self.content = FakeContent()


class FakeZoomManager(object):

    def __init__(self):
        self._restore_pending = None
        self._restore_page_pending = None
        self.zoom_mode = 'fit_to_width'
        self.zoom_level = None

    def set_zoom_level(self, level):
        self.zoom_level = level

    def update_dynamic_zoom_levels(self):
        pass

    def on_layout_changed(self):
        pass


class FakeLayout(object):

    def __init__(self, page=1, page_top=0):
        self.page = page
        self.page_top = page_top

    def get_page_by_offset(self, offset):
        return self.page

    def get_page_top(self, index):
        return self.page_top + index * 100


class FakePopplerDocument(object):

    def __init__(self, total=10):
        self.total = total

    def get_n_pages(self):
        return self.total


class FakePreview(object):

    def __init__(self, pdf_filename):
        self.pdf_filename = pdf_filename
        self.poppler_document = None
        self.layout = None
        self.zoom_manager = FakeZoomManager()
        self.view = FakeView()
        self.set_filenames = []
        self.load_calls = 0
        self.scroll_calls = []

    def set_pdf_filename(self, filename):
        self.pdf_filename = filename
        self.set_filenames.append(filename)

    def load_pdf(self):
        self.load_calls += 1

    def scroll_to_position(self, x, y):
        self.scroll_calls.append((x, y))


class FakeDocument(object):

    def __init__(self, preview, latex=True):
        self.preview = preview
        self._latex = latex

    def is_latex_document(self):
        return self._latex

    def is_typst_document(self):
        return not self._latex


class FakeTypstPreview(object):

    def __init__(self, current=None):
        self.current = current
        self.initial_pages = []

    def get_current_page(self):
        return self.current

    def set_initial_page(self, page):
        self.initial_pages.append(page)


class TypstPageStateTest(unittest.TestCase):

    def setUp(self):
        self.ns = load_functions({'update_general_state',
                                  '_restore_typst_preview_page',
                                  '_typst_preview_page'})
        self.restore = self.ns['_restore_typst_preview_page']
        self.saved = self.ns['_typst_preview_page']

    def test_restore_hands_page_to_existing_preview(self):
        preview = FakeTypstPreview()
        document = FakeDocument(preview, latex=False)
        self.restore(document, {'preview_page': 5})
        self.assertEqual(preview.initial_pages, [5])

    def test_restore_parks_page_when_preview_not_attached(self):
        document = FakeDocument(None, latex=False)
        self.restore(document, {'preview_page': 5})
        self.assertEqual(document._pending_typst_page, 5)

    def test_restore_ignores_invalid_page(self):
        document = FakeDocument(None, latex=False)
        for value in ('', None, 'abc', -2):
            self.restore(document, {'preview_page': value})
            self.assertFalse(hasattr(document, '_pending_typst_page'))

    def test_restore_accepts_zero_based_canvas_page(self):
        '''canvas 模式的首页页码是 0，不能被当作"没有状态"丢掉。'''
        preview = FakeTypstPreview()
        document = FakeDocument(preview, latex=False)
        self.restore(document, {'preview_page': 0})
        self.assertEqual(preview.initial_pages, [0])

    def test_saved_page_prefers_live_preview(self):
        document = FakeDocument(FakeTypstPreview(current=3), latex=False)
        self.assertEqual(self.saved(document), 3)

    def test_saved_page_accepts_zero_based_canvas_page(self):
        document = FakeDocument(FakeTypstPreview(current=0), latex=False)
        self.assertEqual(self.saved(document), 0)

    def test_saved_page_falls_back_to_parked_page(self):
        document = FakeDocument(None, latex=False)
        document._pending_typst_page = 8
        self.assertEqual(self.saved(document), 8)

    def test_saved_page_is_none_without_state(self):
        document = FakeDocument(FakeTypstPreview(current=None), latex=False)
        self.assertIsNone(self.saved(document))


class LatexPageStateTest(unittest.TestCase):

    def setUp(self):
        self.ns = load_functions({'update_general_state',
                                  '_latex_preview_page',
                                  '_restore_preview_state'})
        self.current_page = self.ns['_latex_preview_page']
        self.restore = self.ns['_restore_preview_state']

    def test_current_page_from_layout(self):
        preview = FakePreview('/tmp/main.pdf')
        preview.layout = FakeLayout(page=4)
        preview.poppler_document = FakePopplerDocument(total=10)
        self.assertEqual(self.current_page(preview), 4)

    def test_current_page_clamped_to_document_range(self):
        preview = FakePreview('/tmp/main.pdf')
        preview.layout = FakeLayout(page=99)
        preview.poppler_document = FakePopplerDocument(total=3)
        self.assertEqual(self.current_page(preview), 3)

    def test_current_page_none_without_layout(self):
        self.assertIsNone(self.current_page(FakePreview('/tmp/main.pdf')))

    def _state(self, pdf, page=7, pdf_date=None):
        return {'pdf_filename': pdf, 'pdf_date': pdf_date, 'xoffset': 1.0,
                'yoffset': 120.0, 'zoom_level': 1.0, 'zoom_mode': 'manual',
                'preview_page': page}

    def test_matching_pdf_restores_exact_offset(self):
        with tempfile.NamedTemporaryFile(suffix='.pdf') as handle:
            preview = FakePreview(handle.name)
            preview.poppler_document = FakePopplerDocument()
            document = FakeDocument(preview)
            mtime = os.stat(handle.name).st_mtime
            self.restore(document, self._state(handle.name, pdf_date=mtime))
            manager = preview.zoom_manager
            self.assertEqual(manager._restore_pending,
                             (1.0, 120.0, 'manual'))
            self.assertIsNone(manager._restore_page_pending)

    def test_rebuilt_pdf_falls_back_to_page(self):
        with tempfile.NamedTemporaryFile(suffix='.pdf') as handle:
            preview = FakePreview(handle.name)
            preview.poppler_document = FakePopplerDocument()
            document = FakeDocument(preview)
            mtime = os.stat(handle.name).st_mtime
            self.restore(document,
                         self._state(handle.name, pdf_date=mtime - 100))
            manager = preview.zoom_manager
            self.assertIsNone(manager._restore_pending)
            self.assertEqual(manager._restore_page_pending, 7)

    def test_missing_pdf_keeps_page_for_later_layout(self):
        preview = FakePreview('/nonexistent/out/main.pdf')
        document = FakeDocument(preview)
        self.restore(document, self._state('/nonexistent/out/main.pdf'))
        self.assertEqual(preview.zoom_manager._restore_page_pending, 7)
        self.assertEqual(preview.set_filenames, [])


class ZoomLayoutShell(object):
    '''PreviewZoomManager.on_layout_changed 的最小运行环境。'''

    def __init__(self, preview, mode='fit_to_width'):
        self.preview = preview
        self.view = preview.view
        self.zoom_mode = mode
        self._restore_pending = None
        self._restore_page_pending = None

    def center_text_horizontally(self):
        pass


class ZoomManagerPageRestoreTest(unittest.TestCase):

    def setUp(self):
        namespace = load_class_methods(
            PREVIEW_ZOOM_MANAGER, 'PreviewZoomManager', {'on_layout_changed'})
        self.on_layout_changed = namespace['on_layout_changed']

    def test_page_pending_scrolls_to_page_top(self):
        preview = FakePreview('/tmp/main.pdf')
        preview.layout = FakeLayout(page_top=0)
        shell = ZoomLayoutShell(preview, mode='fit_to_width')
        shell._restore_page_pending = 7
        self.on_layout_changed(shell)
        self.assertEqual(preview.scroll_calls, [(0.0, 600)])
        self.assertIsNone(shell._restore_page_pending)

    def test_exact_offset_wins_over_page(self):
        preview = FakePreview('/tmp/main.pdf')
        preview.layout = FakeLayout(page_top=0)
        shell = ZoomLayoutShell(preview, mode='manual')
        shell._restore_pending = (1.5, 120.0, 'manual')
        shell._restore_page_pending = 7
        self.on_layout_changed(shell)
        self.assertEqual(preview.scroll_calls, [(1.5, 120.0)])
        self.assertIsNone(shell._restore_page_pending)

    def test_pending_kept_until_layout_exists(self):
        preview = FakePreview('/tmp/main.pdf')
        preview.layout = None
        shell = ZoomLayoutShell(preview, mode='fit_to_width')
        shell._restore_page_pending = 7
        self.on_layout_changed(shell)
        self.assertEqual(preview.scroll_calls, [])
        self.assertEqual(shell._restore_page_pending, 7)


if __name__ == '__main__':
    unittest.main()
