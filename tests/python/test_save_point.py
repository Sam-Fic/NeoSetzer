#!/usr/bin/env python3
# coding: utf-8

'''Save-point contracts: undoing back to saved content clears the dirty flag.

GtkSource's ``modified`` only means "an edit happened since the flag was last
cleared", so save -> type -> Ctrl+Z kept ``*`` in the title bar, still prompted
on close, and still produced crash-recovery copies of content identical to the
file. gtksourceview 5 exposes no undo-stack depth (``GtkSource.Buffer`` offers
only can-undo / can-redo), so the save point is detected by comparing the
buffer against a baseline captured at the last real save/load.

These tests deliberately avoid GTK and a running main loop: they extract the
real method bodies with AST and execute them against stub objects.
'''

import ast
import os
import shutil
import tempfile
import types
from pathlib import Path
import unittest

from setzer.helpers import path as path_helpers


ROOT = Path(__file__).resolve().parents[2]
DOCUMENT = ROOT / 'setzer/document/document.py'
CONTROLLER = ROOT / 'setzer/document/document_controller.py'
AUTOSAVE_RECOVERY = ROOT / 'setzer/dialogs/autosave_recovery/autosave_recovery.py'
GIT_SECTION = ROOT / 'setzer/workspace/sidebar/git/git_section.py'
DOCUMENT_PROPERTIES = ROOT / 'setzer/dialogs/document_properties/document_properties.py'
PRESENTER = ROOT / 'setzer/workspace/workspace_presenter.py'


def class_methods(path, class_name, *names, **extra_globals):
    '''Extract methods of ``class_name`` and exec them standalone.

    ``extra_globals`` injects the module-level names the real methods close
    over (``os``, ``_``, ``Gio`` …) — without them the exec'd bodies raise
    NameError the moment they touch a module global.
    '''
    tree = parse_class(path, class_name)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    selected = [node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name in names]
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise AssertionError('missing methods in {}: {}'.format(path, missing))
    module = ast.Module(body=selected, type_ignores=[])
    namespace = dict(extra_globals)
    exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), namespace)
    return {name: namespace[name] for name in names}


def parse_class(path, class_name):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    if not any(isinstance(node, ast.ClassDef) and node.name == class_name
               for node in tree.body):
        raise AssertionError('{} not found in {}'.format(class_name, path))
    return tree


def binds_call(path, class_name, method_name, callee):
    '''True if ``callee`` is called inside ``class_name.method_name``.'''
    tree = parse_class(path, class_name)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    func = next(node for node in cls.body
                if isinstance(node, ast.FunctionDef) and node.name == method_name)
    return any(isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute)
               and node.func.attr == callee
               for node in ast.walk(func))


class FakeBuffer:
    '''Minimal GtkSource.Buffer stand-in that records how it gets used.'''

    def __init__(self, text='', modified=True):
        self.text = text
        self.modified = modified
        self.set_modified_calls = []
        self.get_text_calls = 0
        self.user_action_calls = 0

    def get_modified(self):
        return self.modified

    def set_modified(self, modified):
        self.set_modified_calls.append(modified)
        self.modified = modified

    def get_char_count(self):
        # Mirrors the real buffer: '\r' counts as one character too, so a
        # CRLF buffer's char count equals len(get_all_text()).
        return len(self.text)

    def get_start_iter(self):
        return None

    def get_end_iter(self):
        return None

    def get_text(self, start, end, include_hidden_chars):
        self.get_text_calls += 1
        return self.text

    def begin_user_action(self):
        self.user_action_calls += 1

    def end_user_action(self):
        self.user_action_calls += 1


class FakeDocument:
    def __init__(self, text='alpha\n', modified=False, filename='/tmp/doc.tex',
                 save_point=None, dirty_unverified=False):
        self.source_buffer = FakeBuffer(text, modified)
        self.filename = filename
        self._save_point_text = save_point
        # 未命名文档没有基线（set_filename(None) 也会作废基线），此时靠闩锁
        # 维持"编辑过就保持脏"。
        self._dirty_unverified = dirty_unverified
        self._is_shutdown = False
        self._loading_from_disk = False
        self.change_codes = []
        self.file_encoding = 'utf-8'
        self.has_bom = False
        self.line_ending = '\n'
        self.save_error_toasts = []
        self._content_pending = False
        self.controller = types.SimpleNamespace(
            deleted_on_disk_dialog_shown_after_last_save=False)

    def _load_content_if_pending(self):
        pass


methods = class_methods(
    DOCUMENT, 'Document', 'get_all_text', 'capture_save_point',
    'invalidate_save_point', '_reconcile_save_point', 'save_to_disk',
    '_get_text_for_save', 'on_modified_change', 'set_filename',
    os=os, _=lambda text: text)


def make_document(**kwargs):
    document = FakeDocument(**kwargs)
    for name in ('get_all_text', 'capture_save_point', 'invalidate_save_point',
                 '_reconcile_save_point', 'save_to_disk', '_get_text_for_save',
                 'on_modified_change', 'set_filename'):
        setattr(document, name, bind(methods[name], document))
    document.add_change_code = lambda code, *args: document.change_codes.append(code)
    document.update_save_date = lambda: None
    document._show_save_error_toast = (
        lambda message: document.save_error_toasts.append(message))
    document._prepend_bom = lambda encoded, encoding: encoded
    return document


def bind(method, self):
    def bound(*args, **kwargs):
        return method(self, *args, **kwargs)
    return bound


class ReconcileTests(unittest.TestCase):

    def test_matching_baseline_clears_modified(self):
        document = make_document(text='alpha\n', modified=True,
                                 save_point='alpha\n')
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [False])
        self.assertFalse(document.source_buffer.modified)

    def test_different_content_keeps_modified(self):
        document = make_document(text='alpha beta\n', modified=True,
                                 save_point='alpha\n')
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [])
        self.assertTrue(document.source_buffer.modified)

    def test_same_length_different_content_stays_dirty(self):
        # The pre-filter only screens by length; equal length must still be
        # compared character by character.
        document = make_document(text='omega\n', modified=True,
                                 save_point='alpha\n')
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [])

    def test_char_count_prefilter_skips_full_extraction(self):
        document = make_document(text='alpha x\n', modified=True,
                                 save_point='alpha\n')
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.get_text_calls, 0,
                         'the typing hot path must never materialise the buffer')
        self.assertEqual(document.source_buffer.set_modified_calls, [])

    def test_clean_buffer_is_not_re_extracted(self):
        document = make_document(text='alpha\n', modified=False,
                                 save_point='alpha\n')
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.get_text_calls, 0)
        self.assertEqual(document.source_buffer.set_modified_calls, [])

    def test_untitled_document_has_no_baseline_stays_dirty(self):
        # Decided behaviour: an untitled document gets no baseline (and losing
        # the filename drops it), so the content comparison never runs — and the
        # latch re-marks what GTK's own stack-position save point clears when
        # the user undoes everything back to the starter template.
        document = make_document(text='alpha\n', modified=False, filename=None,
                                 save_point=None, dirty_unverified=True)
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [True])
        self.assertTrue(document.source_buffer.modified)

    def test_filename_removal_drops_the_baseline(self):
        # 保住「有基线 ⇒ 有文件名」：文件在磁盘上消失后不能再按内容判干净。
        document = make_document(text='alpha\n', modified=False,
                                 save_point='alpha\n')
        document.set_filename(None)
        self.assertIsNone(document._save_point_text)

    def test_latch_only_without_baseline(self):
        document = make_document(text='alpha\n', modified=False, save_point=None)
        document.source_buffer.modified = True
        document.on_modified_change(document.source_buffer)
        self.assertTrue(document._dirty_unverified)
        other = make_document(text='alpha\n', modified=False, save_point='alpha\n')
        other.source_buffer.modified = True
        other.on_modified_change(other.source_buffer)
        self.assertFalse(other._dirty_unverified,
                         '有可信基线时由内容比对判定，不需要闩锁')

    def test_capture_clears_latch(self):
        document = make_document(text='alpha\n', modified=True, save_point=None,
                                 dirty_unverified=True)
        document.capture_save_point()
        self.assertFalse(document._dirty_unverified)
        self.assertEqual(document._save_point_text, 'alpha\n')

    def test_invalidate_sets_latch_when_already_dirty(self):
        # 多数调用点先 invalidate 再 set_modified(True)，而 True→True 不发
        # modified-changed，闩锁必须就地补上。
        document = make_document(text='alpha\n', modified=True,
                                 save_point='alpha\n')
        document.invalidate_save_point()
        self.assertTrue(document._dirty_unverified)
        document.source_buffer.modified = False   # GTK 撤销时自行清了标志
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [True])

    def test_missing_baseline_disables_reconcile(self):
        document = make_document(text='alpha\n', modified=True, save_point=None)
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [])
        self.assertEqual(document.source_buffer.get_text_calls, 0)

    def test_shutdown_and_loading_guards(self):
        for attribute in ('_is_shutdown', '_loading_from_disk'):
            document = make_document(text='alpha\n', modified=True,
                                     save_point='alpha\n')
            setattr(document, attribute, True)
            document._reconcile_save_point()
            self.assertEqual(document.source_buffer.set_modified_calls, [],
                             '{} must suppress reconciliation'.format(attribute))

    def test_invalidate_save_point_disables_auto_clear(self):
        document = make_document(text='alpha\n', modified=True,
                                 save_point='alpha\n')
        document.invalidate_save_point()
        self.assertIsNone(document._save_point_text)
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [])

    def test_reconcile_never_touches_undo_grouping(self):
        # A delayed end_user_action on an emptied undo stack is a known
        # SIGSEGV source (see the set_buffer_content guard in document.py);
        # reconciliation must stay flag-only.
        document = make_document(text='alpha\n', modified=True,
                                 save_point='alpha\n')
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.user_action_calls, 0)

    def test_undo_and_pause_hooks_reconcile(self):
        self.assertTrue(binds_call(DOCUMENT, 'Document', '_end_undo_redo',
                                   '_reconcile_save_point'))
        self.assertTrue(binds_call(DOCUMENT, 'Document', '_on_undo_timeout',
                                   '_reconcile_save_point'))


class BaselineCaptureTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='setzer-savepoint-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_save_captures_buffer_content_after_write(self):
        path = os.path.join(self.tmp, 'doc.tex')
        document = make_document(text='\\section{a}\n', modified=True,
                                 filename=path)
        self.assertTrue(document.save_to_disk(show_toast=False))
        with open(path, 'r', encoding='utf-8') as handle:
            self.assertEqual(handle.read(), '\\section{a}\n')
        self.assertEqual(document._save_point_text, '\\section{a}\n')
        self.assertIn('saved', document.change_codes)

    def test_baseline_is_buffer_text_for_crlf_document(self):
        # GtkTextBuffer keeps '\r' verbatim, so a baseline taken from the
        # save-encoded text would never equal get_all_text() for CRLF files and
        # the whole feature would silently do nothing.
        path = os.path.join(self.tmp, 'crlf.tex')
        with open(path, 'wb') as handle:
            handle.write(b'one\r\ntwo\r\n')
        document = make_document(text='one\r\ntwo\r\n', modified=True,
                                 filename=path)
        document.line_ending = '\r\n'
        self.assertTrue(document.save_to_disk(show_toast=False))
        with open(path, 'rb') as handle:
            self.assertEqual(handle.read(), b'one\r\ntwo\r\n')
        self.assertEqual(document._save_point_text, 'one\r\ntwo\r\n')
        document.source_buffer.modified = True
        document.source_buffer.set_modified_calls.clear()
        document._reconcile_save_point()
        self.assertEqual(document.source_buffer.set_modified_calls, [False])

    def test_failed_save_does_not_move_baseline(self):
        path = os.path.join(self.tmp, 'lossy.tex')
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('plain\n')
        document = make_document(text='naïve\n', modified=True, filename=path)
        document.file_encoding = 'ascii'
        self.assertFalse(document.save_to_disk(show_toast=False))
        self.assertIsNone(document._save_point_text)
        self.assertEqual(document.source_buffer.set_modified_calls, [])
        with open(path, 'r', encoding='utf-8') as handle:
            self.assertEqual(handle.read(), 'plain\n')


def unpaired_dirty_lines(lines):
    '''行号（1-based）里 set_modified(True) 附近没有 invalidate_save_point 的。

    窗口是双向的：有些调用点先作废基线再置脏（Document Properties 换行符切换：
    文本没变但下一次保存写出的字节会变），有些在后面补。注释会占掉几行。
    '''
    offenders = []
    for index, line in enumerate(lines):
        if 'source_buffer.set_modified(True)' not in line:
            continue
        window = '\n'.join(lines[max(0, index - 4):index + 6])
        if 'invalidate_save_point' not in window:
            offenders.append(index + 1)
    return offenders


class ForcedDirtySiteTests(unittest.TestCase):
    '''Every programmatic set_modified(True) must invalidate the baseline.'''

    FILES = (CONTROLLER, AUTOSAVE_RECOVERY, GIT_SECTION, DOCUMENT_PROPERTIES)

    def test_gate_detects_an_unpaired_site(self):
        # 反向对照：门禁本身必须能失败，否则它保护不了任何东西。
        lines = [
            'if deleted:',
            '    doc.source_buffer.set_modified(True)',
            '    doc.statusbar.show_disk_warning(\'deleted\')',
        ]
        self.assertEqual(unpaired_dirty_lines(lines), [2])
        lines.insert(3, '    doc.invalidate_save_point()')
        self.assertEqual(unpaired_dirty_lines(lines), [])

    def test_forced_dirty_lines_invalidate_save_point(self):
        offenders = []
        for path in self.FILES:
            lines = path.read_text(encoding='utf-8').splitlines()
            offenders.extend('{}:{}'.format(path.name, line)
                             for line in unpaired_dirty_lines(lines))
        self.assertEqual(offenders, [],
                         'forced-dirty sites without invalidate_save_point: '
                         + ', '.join(offenders))

    def test_load_and_save_capture_the_baseline(self):
        self.assertTrue(binds_call(DOCUMENT, 'Document', 'save_to_disk',
                                   'capture_save_point'))
        self.assertTrue(binds_call(DOCUMENT, 'Document', '_load_file_content',
                                   'capture_save_point'))

    def test_untitled_clean_sites_do_not_capture_a_baseline(self):
        # Session restore and starter documents mark the buffer clean without a
        # file behind it; capturing there would make an untitled document
        # closable without a prompt after an undo.
        workspace = (ROOT / 'setzer/workspace/workspace.py').read_text(
            encoding='utf-8')
        actions = (ROOT / 'setzer/workspace/actions/actions.py').read_text(
            encoding='utf-8')
        self.assertNotIn('capture_save_point', workspace)
        self.assertNotIn('capture_save_point', actions)


class TabDirtyIndicatorTests(unittest.TestCase):

    def refresh(self, modified):
        presenter_methods = class_methods(
            PRESENTER, 'WorkspacePresenter', '_refresh_page_label',
            '_get_page_title', '_get_page_titles',
            Gio=types.SimpleNamespace(ThemedIcon=types.SimpleNamespace(
                new=lambda name: ('themed', name))),
            _=lambda text: text, os=os, path_helpers=path_helpers)
        calls = {}
        page = types.SimpleNamespace(
            set_title=lambda title: calls.setdefault('title', []).append(title),
            set_tooltip=lambda tooltip: calls.setdefault('tooltip', []).append(tooltip),
            set_indicator_icon=lambda icon: calls.setdefault('icon', []).append(icon),
            set_indicator_tooltip=lambda tooltip: calls.setdefault(
                'indicator_tooltip', []).append(tooltip))
        # SimpleNamespace 不可哈希，不能当 _doc_to_page 的键。
        document = _TabDocument('/tmp/doc.tex')
        document.source_buffer = FakeBuffer('body\n', modified)
        presenter = types.SimpleNamespace(_doc_to_page={document: page})
        presenter._get_page_title = bind(presenter_methods['_get_page_title'],
                                         presenter)
        presenter._get_page_titles = bind(presenter_methods['_get_page_titles'],
                                         presenter)
        bind(presenter_methods['_refresh_page_label'], presenter)(document)
        return calls

    def test_dirty_tab_gets_indicator_and_clean_tab_clears_it(self):
        dirty = self.refresh(modified=True)
        self.assertEqual(dirty['icon'], [('themed', 'document-dirty-symbolic')])
        self.assertEqual(dirty['indicator_tooltip'], ['Unsaved changes'])
        clean = self.refresh(modified=False)
        self.assertEqual(clean['icon'], [None])
        # Adw.TabPage.set_indicator_tooltip 不接受 None（实测 TypeError），
        # 干净分支清状态用空串。
        self.assertEqual(clean['indicator_tooltip'], [''])

    def test_title_text_carries_no_dirty_marker(self):
        self.assertEqual(self.refresh(modified=True)['title'], ['doc.tex'])

    def test_indicator_icon_asset_is_bundled(self):
        # Adwaita has no document-modified / document-edited symbolic icon, so
        # the dot ships with the app (installed wholesale via data/resources).
        self.assertTrue((ROOT / 'data/resources/icons/hicolor/scalable/actions/'
                         'document-dirty-symbolic.svg').is_file())

    def test_indicator_tooltip_is_not_built_from_user_data(self):
        # adw-tab.ui binds indicator-tooltip to tooltip-markup (Pango markup),
        # so a filename in there would be parsed as markup.
        source = PRESENTER.read_text(encoding='utf-8')
        start = source.index('def _refresh_page_label')
        block = source[start:source.index('def _get_page_title', start)]
        tooltip_lines = [line for line in block.splitlines()
                         if 'set_indicator_tooltip' in line]
        self.assertTrue(tooltip_lines)
        for line in tooltip_lines:
            self.assertNotIn('filename', line)
            self.assertNotIn('displayname', line)


class _TabDocument:
    '''可哈希的文档桩：SimpleNamespace 不可哈希，不能当 _doc_to_page 的键。'''

    def __init__(self, filename, basename=None):
        self._filename = filename
        self._basename = basename

    def get_filename(self):
        return self._filename

    def get_basename(self):
        if self._basename is not None:
            return self._basename
        return os.path.basename(self._filename)


class TabTitleTests(unittest.TestCase):

    def titles(self, paths):
        methods = class_methods(
            PRESENTER, 'WorkspacePresenter', '_get_page_title', '_get_page_titles',
            os=os, path_helpers=path_helpers)
        documents = [_TabDocument(path) for path in paths]
        presenter = types.SimpleNamespace(_doc_to_page=dict.fromkeys(documents))
        presenter._get_page_titles = bind(methods['_get_page_titles'], presenter)
        presenter._get_page_title = bind(methods['_get_page_title'], presenter)
        return [presenter._get_page_title(document) for document in documents]

    def test_unique_basenames_do_not_show_directories(self):
        self.assertEqual(
            self.titles(['/project/main.tex', '/project/chapters/intro.tex']),
            ['main.tex', 'intro.tex'])

    def test_duplicate_basenames_are_disambiguated_by_directory(self):
        self.assertEqual(
            self.titles(['/project/a/main.tex', '/project/b/main.tex',
                         '/project/b/notes.tex']),
            ['a/main.tex', 'b/main.tex', 'notes.tex'])

    def test_untitled_documents_keep_their_display_name(self):
        methods = class_methods(
            PRESENTER, 'WorkspacePresenter', '_get_page_title', '_get_page_titles',
            os=os, path_helpers=path_helpers)
        document = _TabDocument(None, basename='Untitled Document 1')
        presenter = types.SimpleNamespace(_doc_to_page={document: object()})
        presenter._get_page_titles = bind(methods['_get_page_titles'], presenter)
        presenter._get_page_title = bind(methods['_get_page_title'], presenter)

        self.assertEqual(presenter._get_page_title(document), 'Untitled Document 1')


if __name__ == '__main__':
    unittest.main()
