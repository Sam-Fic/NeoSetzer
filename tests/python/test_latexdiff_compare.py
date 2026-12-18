#!/usr/bin/env python3
# coding: utf-8
#
# latexdiff 通用 compare 后端：扫描、标记注入、aux 坐标换算、基线树提取。

import io
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from setzer.helpers import latexdiff_compare as lc
from setzer.helpers import phitex_compare


SAMPLE_DIFF = (
    '\\documentclass{article}\n'
    '\\begin{document}\n'
    'Keep \\DIFdelbegin \\DIFdel{old}\\DIFdelend '
    '\\DIFaddbegin \\DIFadd{new}\\DIFaddend{} end.\n'
    '\\end{document}\n'
)
SAMPLE_NEW = (
    '\\documentclass{article}\n'
    '\\begin{document}\n'
    'Keep new end.\n'
    '\\end{document}\n'
)


class ParseDifOccurrencesTest(unittest.TestCase):

    def test_nested_braces_and_escapes(self):
        text = ('A \\DIFadd{new {inner}} B \\DIFdel{old \\{x\\}} '
                '\\DIFaddFL{caption}')
        occurrences = lc.parse_dif_occurrences(text)
        self.assertEqual([o['kind'] for o in occurrences],
                         ['add', 'del', 'add'])
        self.assertEqual(occurrences[0]['text'], 'new {inner}')
        self.assertEqual(occurrences[1]['text'], 'old \\{x\\}')
        self.assertEqual(occurrences[2]['text'], 'caption')
        self.assertEqual(text[occurrences[0]['start']:
                              occurrences[0]['end']],
                         '\\DIFadd{new {inner}}')

    def test_unbalanced_is_ignored(self):
        self.assertEqual(lc.parse_dif_occurrences('\\DIFadd{open'), [])


class StripDiffAlignmentTest(unittest.TestCase):

    def test_backslash_parity_before_brace(self):
        '''偶数个反斜杠后面的 `}` 是闭合括号（如 `\\\\}`），不能被当成转义。'''
        stripped = lc._strip_diff_for_alignment(
            '\\DIFadd{a\\\\} \\DIFadd{b}')
        self.assertEqual(stripped, 'a\\\\ b')


class ChangesScanTest(unittest.TestCase):

    def test_del_add_merge_into_change(self):
        changes, occurrences, next_id = lc.scan_file_changes(
            'main.tex', SAMPLE_DIFF, SAMPLE_NEW, 1)
        self.assertEqual(len(occurrences), 2)
        self.assertEqual(next_id, 3)
        self.assertEqual(len(changes), 1)
        change = changes[0]
        self.assertEqual(change['kind'], 'change')
        self.assertEqual(change['old_text'], 'old')
        self.assertEqual(change['new_text'], 'new')
        self.assertEqual(change['file'], 'main.tex')
        self.assertEqual(change['line'], 3)
        self.assertEqual(change['occ_ids'], [1, 2])

    def test_isolated_add_and_section(self):
        diff = ('\\section{Intro}\nHello \\DIFadd{world}\n')
        new = ('\\section{Intro}\nHello world\n')
        changes, _occurrences, _next = lc.scan_file_changes(
            'main.tex', diff, new, 5)
        self.assertEqual(changes[0]['kind'], 'add')
        self.assertEqual(changes[0]['old_text'], '')
        self.assertEqual(changes[0]['new_text'], 'world')
        self.assertEqual(changes[0]['line'], 2)
        self.assertEqual(changes[0]['section'], 'Intro')

    def test_mark_and_inject_preamble(self):
        occurrences = lc.parse_dif_occurrences(SAMPLE_DIFF)
        for index, occurrence in enumerate(occurrences, start=1):
            occurrence['id'] = index
        marked = lc.mark_diff_text(SAMPLE_DIFF, occurrences)
        self.assertIn('\\NSDmark{1}{a}\\DIFdel{old}\\NSDmark{1}{b}', marked)
        self.assertIn('\\NSDmark{2}{a}\\DIFadd{new}\\NSDmark{2}{b}', marked)
        injected = lc.inject_preamble(marked)
        self.assertLess(injected.index('\\NSDmark'),
                        injected.index('\\begin{document}'))
        self.assertIn('zref-savepos', injected)


class DiffLineMapAndSynctexTest(unittest.TestCase):

    def test_changed_hunk_rows_map_individually(self):
        diff_text = (
            '\\begin{document}\n'
            ' & \\DIFaddbegin \\DIFadd{new row one}\\DIFaddend \\\\\n'
            ' & \\DIFaddbegin \\DIFadd{new row two}\\DIFaddend \\\\\n'
            ' & \\DIFaddbegin \\DIFadd{new row three}\\DIFaddend \\\\\n'
            '\\end{document}\n'
        )
        new_text = (
            '\\begin{document}\n'
            ' & new row one \\\\\n'
            ' & new row two \\\\\n'
            ' & new row three \\\\\n'
            '\\end{document}\n'
        )
        mapping, _lines = lc.map_diff_lines_to_new(diff_text, new_text)
        self.assertEqual(mapping[1], 1)
        self.assertEqual(mapping[2], 2)
        self.assertEqual(mapping[3], 3)

    def test_continuation_lines_stay_with_their_source_line(self):
        diff_text = (
            '\\begin{document}\n'
            'Text \\DIFaddbegin \\DIFadd{\\mbox{%DIFAUXCMD\n'
            '\\cite{key} }\\hskip0pt%DIFAUXCMD\n'
            '}\\DIFaddend rest of line.\n'
            'Next line.\n'
            '\\end{document}\n'
        )
        new_text = (
            '\\begin{document}\n'
            'Text \\cite{key} rest of line.\n'
            'Next line.\n'
            '\\end{document}\n'
        )
        mapping, _lines = lc.map_diff_lines_to_new(diff_text, new_text)
        self.assertEqual(mapping[1], 1)
        self.assertEqual(mapping[2], 1)
        self.assertEqual(mapping[3], 1)
        self.assertEqual(mapping[4], 2)

    def test_synctex_forward_targets_and_backward_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            project = os.path.join(root, 'project')
            shadow = os.path.join(root, 'shadow')
            os.makedirs(project)
            os.makedirs(shadow)
            original = os.path.join(project, 'main.tex')
            shadow_main = os.path.join(shadow, 'main.tex')
            for path in (original, shadow_main):
                with open(path, 'w') as handle:
                    handle.write('a\nb\nc\nd\n')
            meta = {
                'project_dir': project,
                'shadow_root': shadow,
                'files': {'main.tex': {
                    'shadow': shadow_main,
                    'line_map': [0, 1, 1, 2],
                }},
            }
            targets = lc.synctex_forward_targets(meta, original, 2)
            self.assertEqual(targets, [(shadow_main, 2), (shadow_main, 3)])
            mapped = lc.synctex_backward_position(meta, {
                'filename': os.path.join(shadow, '.', 'main.tex'),
                'line': 3,
                'column': 7,
                'offset': 12,
            })
            self.assertEqual(mapped['filename'], original)
            self.assertEqual(mapped['line'], 2)
            self.assertIsNone(mapped['column'])
            self.assertIsNone(mapped['offset'])

    def test_synctex_unchanged_subfile_maps_identity(self):
        with tempfile.TemporaryDirectory() as root:
            project = os.path.join(root, 'project')
            shadow = os.path.join(root, 'shadow')
            os.makedirs(project)
            os.makedirs(shadow)
            original = os.path.join(project, 'part.tex')
            shadow_part = os.path.join(shadow, 'part.tex')
            for path in (original, shadow_part):
                with open(path, 'w') as handle:
                    handle.write('one\ntwo\n')
            meta = {'project_dir': project, 'shadow_root': shadow,
                    'files': {}}
            self.assertEqual(
                lc.synctex_forward_targets(meta, original, 2),
                [(shadow_part, 2)])
            mapped = lc.synctex_backward_position(meta, {
                'filename': shadow_part, 'line': 2})
            self.assertEqual(mapped['filename'], original)
            self.assertEqual(mapped['line'], 2)

    def test_synctex_forward_keeps_all_matching_targets(self):
        '''一行源码映射到多个 shadow 行时不截断（旧实现只取前 8 个）。'''
        with tempfile.TemporaryDirectory() as root:
            project = os.path.join(root, 'project')
            shadow = os.path.join(root, 'shadow')
            os.makedirs(project)
            os.makedirs(shadow)
            original = os.path.join(project, 'main.tex')
            shadow_main = os.path.join(shadow, 'main.tex')
            meta = {
                'project_dir': project,
                'shadow_root': shadow,
                'files': {'main.tex': {
                    'shadow': shadow_main,
                    'line_map': [0] * 12,
                }},
            }
            targets = lc.synctex_forward_targets(meta, original, 1)
            self.assertEqual(len(targets), 12)

    def test_synctex_backward_relative_path_uses_shadow_root(self):
        '''SyncTeX 里的相对路径以编译影子目录为基准，不是进程 cwd。'''
        with tempfile.TemporaryDirectory() as root:
            project = os.path.join(root, 'project')
            shadow = os.path.join(root, 'shadow')
            os.makedirs(os.path.join(project, 'chapters'))
            os.makedirs(os.path.join(shadow, 'chapters'))
            original = os.path.join(project, 'chapters', 'part.tex')
            shadow_part = os.path.join(shadow, 'chapters', 'part.tex')
            for path in (original, shadow_part):
                with open(path, 'w') as handle:
                    handle.write('one\ntwo\n')
            meta = {
                'project_dir': project,
                'shadow_root': shadow,
                'files': {'chapters/part.tex': {
                    'shadow': shadow_part,
                    'line_map': [0, 1],
                }},
            }
            mapped = lc.synctex_backward_position(meta, {
                'filename': 'chapters/part.tex', 'line': 2})
            self.assertEqual(mapped['filename'], original)
            self.assertEqual(mapped['line'], 2)


class AuxBboxTest(unittest.TestCase):

    def _aux(self, extra=''):
        return (
            '\\zref@newlabel{nsd:1:a}{\\posx{11475574}\\posy{46515936}'
            '\\nsdph{794.96999pt}\\nsdpw{614.295pt}\\nsdlm{62.0pt}'
            '\\nsdtw{345.0pt}\\nsdfs{10}\\abspage{1}}' + extra + '\n'
            '\\zref@newlabel{nsd:1:b}{\\posx{13061184}\\posy{46515936}'
            '\\nsdph{794.96999pt}\\nsdpw{614.295pt}\\nsdlm{62.0pt}'
            '\\nsdtw{345.0pt}\\nsdfs{10}\\abspage{1}}\n'
            '\\zref@newlabel{nsd:2:a}{\\posx{13061184}\\posy{46515936}'
            '\\nsdph{794.96999pt}\\nsdpw{614.295pt}\\nsdlm{62.0pt}'
            '\\nsdtw{345.0pt}\\nsdfs{10}\\abspage{1}}\n'
            '\\zref@newlabel{nsd:2:b}{\\posx{14500000}\\posy{46515936}'
            '\\nsdph{794.96999pt}\\nsdpw{614.295pt}\\nsdlm{62.0pt}'
            '\\nsdtw{345.0pt}\\nsdfs{10}\\abspage{1}}\n'
            '\\zref@newlabel{nsd:0:z}{\\posx{0}\\posy{0}'
            '\\nsdph{794.96999pt}\\nsdpw{614.295pt}\\nsdlm{62.0pt}'
            '\\nsdtw{345.0pt}\\nsdfs{10}\\abspage{3}}\n'
        )

    def test_single_line_bbox_y_flip(self):
        labels = lc.parse_aux_labels(self._aux())
        page, bbox = lc.marker_bbox(labels[(1, 'a')], labels[(1, 'b')])
        self.assertEqual(page, 1)
        x0, y0, x1, y1 = bbox
        self.assertLess(x0, x1)
        self.assertLess(y0, y1)
        # y0 是页顶到文字上沿：基线 y 向上 → 翻页高后约在页面上部。
        self.assertGreater(y0, 60.0)
        self.assertLess(y1, 120.0)

    def test_cross_page_degrades_to_none(self):
        labels = lc.parse_aux_labels(self._aux())
        end = dict(labels[(1, 'b')])
        end['abspage'] = '2'
        self.assertEqual(lc.marker_bbox(labels[(1, 'a')], end), (None, None))
        self.assertEqual(lc.marker_bbox(labels[(1, 'a')], None), (None, None))

    def test_multiline_uses_text_width(self):
        labels = lc.parse_aux_labels(self._aux())
        start = dict(labels[(1, 'a')])
        end = dict(labels[(1, 'b')])
        # 基线相距远超一行字高 → 多行块用版心宽度包络。
        end['posy'] = str(int(labels[(1, 'b')]['posy']) - 30 * 65536)
        page, bbox = lc.marker_bbox(start, end)
        self.assertEqual(page, 1)
        margin = 72.0 + lc._pt_to_bp('62.0pt')
        self.assertAlmostEqual(bbox[0], margin, places=2)
        self.assertAlmostEqual(bbox[2], margin + lc._pt_to_bp('345.0pt'),
                               places=2)

    def test_payload_matches_changes_to_rectangles(self):
        labels = lc.parse_aux_labels(self._aux())
        changes, occurrences, _next = lc.scan_file_changes(
            'main.tex', SAMPLE_DIFF, SAMPLE_NEW, 1)
        comparator = lc.LatexdiffComparator('/tmp/main.tex')
        payload = comparator._payload(
            'HEAD', '/tmp/diff.pdf', 3, changes, labels,
            {'main.tex': occurrences}, [])
        self.assertEqual(payload['backend'], 'latexdiff')
        self.assertEqual(payload['pages'], 3)
        change = payload['changes'][0]
        self.assertEqual(change['n'], 1)
        self.assertEqual(change['kind'], 'change')
        self.assertEqual(change['page'], 1)
        self.assertNotIn('occ_ids', change)
        rectangles = phitex_compare.changes_to_rectangles(payload['changes'])
        self.assertEqual(len(rectangles), 1)
        self.assertEqual(rectangles[0]['page'], 1)


class BaselineTreeTest(unittest.TestCase):

    def test_empty_body_old(self):
        old = lc.empty_body_old(SAMPLE_NEW)
        self.assertIn('\\begin{document}', old)
        self.assertIn('\\end{document}', old)
        self.assertNotIn('Keep new end', old)

    def test_empty_old_for_missing_file(self):
        self.assertIn('\\begin{document}',
                      lc.empty_old_for_missing_file(SAMPLE_NEW))
        # 子文件通常没有 preamble：整份按新增处理。
        self.assertEqual(lc.empty_old_for_missing_file('Chapter text\n'), '')

    def test_copy_project_tree_skips_state_and_output(self):
        root = tempfile.mkdtemp()
        try:
            source = os.path.join(root, 'src')
            os.makedirs(os.path.join(source, '.neosetzer', 'ai-baseline'))
            os.makedirs(os.path.join(source, 'out'))
            os.makedirs(os.path.join(source, 'chapters'))
            for path, text in (
                    ('main.tex', 'x'),
                    ('.neosetzer/ai-baseline/main.tex', 'old'),
                    ('out/main.pdf', 'pdf'),
                    ('chapters/a.tex', 'chapter')):
                with open(os.path.join(source, path), 'w') as handle:
                    handle.write(text)
            destination = os.path.join(root, 'shadow')
            lc.copy_project_tree(source, destination,
                                 skip_output=os.path.join(source, 'out'))
            copied = sorted(lc.list_project_files(destination))
            self.assertEqual(copied, ['chapters/a.tex', 'main.tex'])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_git_archive_texts_relative_to_document_directory(self):
        if lc.tool_available('git') is False:
            self.skipTest('git not available')
        root = tempfile.mkdtemp()
        try:
            sub = os.path.join(root, 'proj')
            os.makedirs(sub)
            with open(os.path.join(root, 'root.txt'), 'w') as handle:
                handle.write('root')
            with open(os.path.join(sub, 'main.tex'), 'w') as handle:
                handle.write('v1')
            subprocess.run(['git', '-C', root, 'init', '-q'], check=True)
            subprocess.run(['git', '-C', root, 'add', '-A'], check=True)
            subprocess.run(
                ['git', '-C', root, '-c', 'user.name=t', '-c',
                 'user.email=t@t', 'commit', '-q', '-m', 'base'], check=True)
            texts = lc.git_archive_texts(sub, 'HEAD')
            self.assertIsNotNone(texts)
            self.assertEqual(texts.get('main.tex'), 'v1')
            self.assertNotIn('root.txt', texts)
            self.assertIsNone(lc.git_archive_texts(sub, 'no-such-rev'))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_git_archive_root_prefix_excludes_outside_files(self):
        '''归档成员带仓库根前缀时，前缀外的文件不能回退成相对路径收进来。'''
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w') as bundle:
            for name, data in (('proj/main.tex', b'inside'),
                               ('other/root.txt', b'outside')):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                bundle.addfile(info, io.BytesIO(data))
        root_proc = SimpleNamespace(returncode=0, stdout='/repo\n')
        archive_proc = SimpleNamespace(returncode=0, stdout=buffer.getvalue())
        with mock.patch.object(
                lc.subprocess, 'run',
                side_effect=[root_proc, archive_proc]):
            texts = lc.git_archive_texts('/repo/proj', 'HEAD')
        self.assertEqual(texts, {'main.tex': 'inside'})


class MissingFileAndFailureTest(unittest.TestCase):
    '''新子文件不被跳过；latexdiff 失败/零改动必须区分。'''

    def _write_fake_latexdiff(self, root, body):
        bindir = os.path.join(root, 'bin')
        os.makedirs(bindir, exist_ok=True)
        fake = os.path.join(bindir, 'latexdiff')
        with open(fake, 'w') as handle:
            handle.write('#!/usr/bin/env python3\n' + body)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        return bindir

    def _env(self, bindir, log_path):
        patcher = mock.patch.dict(
            os.environ,
            {'PATH': bindir + os.pathsep + os.environ.get('PATH', ''),
             'FAKE_LATEXDIFF_LOG': log_path},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _project(self, root, with_subfile=True):
        project = os.path.join(root, 'proj')
        os.makedirs(project, exist_ok=True)
        main = os.path.join(project, 'main.tex')
        with open(main, 'w') as handle:
            handle.write('\\documentclass{article}\n'
                         '\\begin{document}\n'
                         'Hello new world.\n'
                         '\\end{document}\n')
        if with_subfile:
            os.makedirs(os.path.join(project, 'chapters'), exist_ok=True)
            with open(os.path.join(project, 'chapters', 'extra.tex'),
                      'w') as handle:
                handle.write('New chapter body\n')
        return project, main

    def test_git_baseline_new_subfile_is_not_skipped(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bindir = self._write_fake_latexdiff(
            root,
            'import os, sys\n'
            'with open(os.environ["FAKE_LATEXDIFF_LOG"], "a") as log:\n'
            '    log.write(sys.argv[2] + "\\n")\n'
            'with open(sys.argv[2], encoding="utf-8") as handle:\n'
            '    sys.stdout.write(handle.read())\n')
        log_path = os.path.join(root, 'log.txt')
        self._env(bindir, log_path)
        project, main = self._project(root, with_subfile=False)
        subprocess.run(['git', '-C', project, 'init', '-q'], check=True)
        subprocess.run(['git', '-C', project, 'add', '-A'], check=True)
        subprocess.run(
            ['git', '-C', project, '-c', 'user.name=t', '-c',
             'user.email=t@t', 'commit', '-q', '-m', 'base'], check=True)
        os.makedirs(os.path.join(project, 'chapters'), exist_ok=True)
        with open(os.path.join(project, 'chapters', 'extra.tex'),
                  'w') as handle:
            handle.write('New chapter body\n')
        comparator = lc.LatexdiffComparator(main, engine='pdflatex')
        self.addCleanup(comparator.cleanup)
        payload = comparator.compare('HEAD', timeout=30)
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('changes'), [])
        with open(log_path, encoding='utf-8') as handle:
            invoked = [os.path.basename(line.strip())
                       for line in handle if line.strip()]
        self.assertEqual(invoked.count('extra.tex'), 1)

    def test_file_baseline_missing_subfile_stays_skipped(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bindir = self._write_fake_latexdiff(
            root,
            'import os, sys\n'
            'with open(os.environ["FAKE_LATEXDIFF_LOG"], "a") as log:\n'
            '    log.write(sys.argv[2] + "\\n")\n'
            'with open(sys.argv[2], encoding="utf-8") as handle:\n'
            '    sys.stdout.write(handle.read())\n')
        log_path = os.path.join(root, 'log.txt')
        self._env(bindir, log_path)
        project, main = self._project(root, with_subfile=True)
        baseline = os.path.join(root, 'old.tex')
        with open(baseline, 'w') as handle:
            handle.write('\\documentclass{article}\n'
                         '\\begin{document}\n'
                         'Hello old world.\n'
                         '\\end{document}\n')
        comparator = lc.LatexdiffComparator(main, engine='pdflatex')
        self.addCleanup(comparator.cleanup)
        payload = comparator.compare(baseline, timeout=30)
        self.assertNotIn('error', payload)
        with open(log_path, encoding='utf-8') as handle:
            invoked = [os.path.basename(line.strip())
                       for line in handle if line.strip()]
        self.assertEqual(invoked, ['main.tex'])

    def test_latexdiff_failure_is_not_zero_changes(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bindir = self._write_fake_latexdiff(
            root,
            'import sys\n'
            'sys.stderr.write("latexdiff exploded\\n")\n'
            'sys.exit(2)\n')
        self._env(bindir, os.path.join(root, 'log.txt'))
        project, main = self._project(root, with_subfile=False)
        baseline = os.path.join(root, 'old.tex')
        with open(baseline, 'w') as handle:
            handle.write('\\documentclass{article}\n'
                         '\\begin{document}\n'
                         'Hello old world.\n'
                         '\\end{document}\n')
        comparator = lc.LatexdiffComparator(main, engine='pdflatex')
        self.addCleanup(comparator.cleanup)
        payload = comparator.compare(baseline, timeout=30)
        self.assertEqual(payload.get('error'), 'latexdiff failed')
        self.assertIsNone(payload.get('changes'))
        self.assertTrue(payload.get('errors'))

    def test_successful_zero_changes_is_not_error(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bindir = self._write_fake_latexdiff(
            root,
            'import sys\n'
            'with open(sys.argv[2], encoding="utf-8") as handle:\n'
            '    sys.stdout.write(handle.read())\n')
        self._env(bindir, os.path.join(root, 'log.txt'))
        project, main = self._project(root, with_subfile=False)
        comparator = lc.LatexdiffComparator(main, engine='pdflatex')
        self.addCleanup(comparator.cleanup)
        payload = comparator.compare(main, timeout=30)
        self.assertNotIn('error', payload)
        self.assertEqual(payload.get('changes'), [])
        self.assertEqual(payload.get('backend'), 'latexdiff')

    def test_cancel_during_compile_rejects_partial_pdf(self):
        '''编译期间 Stop：即使已写出非空 PDF，也必须返回取消并清理 workdir。'''
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bindir = self._write_fake_latexdiff(
            root,
            'print(r"""\\documentclass{article}\n'
            '\\begin{document}\n'
            'Hello \\DIFadd{new} world.\n'
            '\\end{document}""")\n')
        self._env(bindir, os.path.join(root, 'log.txt'))
        _project, main = self._project(root, with_subfile=False)
        baseline = os.path.join(root, 'old.tex')
        with open(baseline, 'w') as handle:
            handle.write('\\documentclass{article}\n'
                         '\\begin{document}\n'
                         'Hello old world.\n'
                         '\\end{document}\n')
        comparator = lc.LatexdiffComparator(main, engine='pdflatex')
        self.addCleanup(comparator.cleanup)

        def fake_compile(shadow, out_dir, main_rel, deadline):
            pdf_path = os.path.join(out_dir, 'main.pdf')
            with open(pdf_path, 'wb') as handle:
                handle.write(b'%PDF-1.4 partial')
            comparator._stopped = True
            return pdf_path, ''

        with mock.patch.object(comparator, '_compile',
                               side_effect=fake_compile):
            payload = comparator.compare(baseline, timeout=30)
        self.assertEqual(payload.get('error'), 'cancelled')
        self.assertIsNone(payload.get('pdf'))
        self.assertIsNone(payload.get('changes'))
        self.assertTrue(comparator._workdirs)
        self.assertFalse(os.path.isdir(comparator._workdirs[-1]))

    def test_preamble_injection_shifts_line_map_without_begin_document(self):
        '''没有 \\begin{document} 的片段：宏插在文件头，行映射同样要平移。'''
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bindir = self._write_fake_latexdiff(
            root,
            'print(r"""first line\n'
            'Hello \\DIFadd{new} world.\n""")\n')
        self._env(bindir, os.path.join(root, 'log.txt'))
        project = os.path.join(root, 'proj')
        os.makedirs(project)
        main = os.path.join(project, 'main.tex')
        with open(main, 'w') as handle:
            handle.write('first line\nHello new world.\n')
        baseline = os.path.join(root, 'old.tex')
        with open(baseline, 'w') as handle:
            handle.write('first line\nHello old world.\n')
        comparator = lc.LatexdiffComparator(main, engine='pdflatex')
        self.addCleanup(comparator.cleanup)

        def fake_compile(shadow, out_dir, main_rel, deadline):
            pdf_path = os.path.join(out_dir, 'main.pdf')
            with open(pdf_path, 'wb') as handle:
                handle.write(b'%PDF-1.4')
            return pdf_path, ''

        with mock.patch.object(comparator, '_compile',
                               side_effect=fake_compile):
            payload = comparator.compare(baseline, timeout=30)
        self.assertNotIn('error', payload)
        added_lines = lc.MARKER_PREAMBLE.count('\n') + 1
        mapping = payload['synctex']['files']['main.tex']['line_map']
        self.assertNotEqual(mapping[1], 1)
        self.assertEqual(mapping[1 + added_lines], 1)


class ComparatorPipelineTest(unittest.TestCase):
    '''完整 compare 流程：伪造 latexdiff 输出 + 真 pdflatex 编译。'''

    @unittest.skipUnless(lc.tool_available('pdflatex'),
                         'pdflatex not available')
    def test_compare_produces_pdf_and_change_bbox(self):
        root = tempfile.mkdtemp()
        previous_path = os.environ.get('PATH', '')
        try:
            bindir = os.path.join(root, 'bin')
            os.makedirs(bindir)
            fake = os.path.join(bindir, 'latexdiff')
            with open(fake, 'w') as handle:
                handle.write(
                    '#!/usr/bin/env python3\n'
                    'print(r"""\\documentclass{article}\n'
                    '\\usepackage[normalem]{ulem}\n'
                    '\\usepackage{xcolor}\n'
                    '\\newcommand{\\DIFadd}[1]{{\\color{blue}\\uwave{#1}}}\n'
                    '\\newcommand{\\DIFdel}[1]{{\\color{red}\\sout{#1}}}\n'
                    '\\providecommand{\\DIFaddbegin}{}'
                    '\\providecommand{\\DIFaddend}{}\n'
                    '\\providecommand{\\DIFdelbegin}{}'
                    '\\providecommand{\\DIFdelend}{}\n'
                    '\\begin{document}\n'
                    'Hello \\DIFaddbegin \\DIFadd{new}\\DIFaddend{} world.\n'
                    '\\end{document}""")\n')
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
            project = os.path.join(root, 'proj')
            os.makedirs(project)
            main = os.path.join(project, 'main.tex')
            with open(main, 'w') as handle:
                handle.write('\\documentclass{article}\n'
                             '\\begin{document}\n'
                             'Hello new world.\n'
                             '\\end{document}\n')
            baseline = os.path.join(root, 'old.tex')
            with open(baseline, 'w') as handle:
                handle.write('\\documentclass{article}\n'
                             '\\begin{document}\n'
                             'Hello old world.\n'
                             '\\end{document}\n')
            os.environ['PATH'] = bindir + os.pathsep + previous_path
            comparator = lc.LatexdiffComparator(main, engine='pdflatex')
            self.addCleanup(comparator.cleanup)
            payload = comparator.compare(baseline, timeout=120)
            self.assertEqual(payload.get('backend'), 'latexdiff')
            self.assertIsNotNone(payload.get('pdf'))
            self.assertTrue(os.path.isfile(payload['pdf']))
            self.assertEqual(payload.get('pages'), 1)
            self.assertEqual(payload.get('errors'), [])
            synctex = payload.get('synctex') or {}
            self.assertTrue(synctex.get('pdf'))
            self.assertTrue(synctex.get('directory'))
            self.assertIn('main.tex', synctex.get('files') or {})
            changes = payload.get('changes') or []
            self.assertEqual(len(changes), 1)
            change = changes[0]
            self.assertEqual(change['n'], 1)
            self.assertEqual(change['kind'], 'add')
            self.assertEqual(change['new_text'], 'new')
            self.assertEqual(change['file'], 'main.tex')
            self.assertEqual(change['line'], 3)
            self.assertEqual(change['page'], 1)
            self.assertEqual(len(change['bbox']), 4)
            self.assertLess(change['bbox'][0], change['bbox'][2])
            self.assertLess(change['bbox'][1], change['bbox'][3])
        finally:
            os.environ['PATH'] = previous_path
            shutil.rmtree(root, ignore_errors=True)

    @unittest.skipUnless(lc.tool_available('pdflatex'),
                         'pdflatex not available')
    def test_latexdiff_stderr_warning_does_not_pollute_source(self):
        '''latexdiff 往 stderr 写的 WARNING 不能被当成 diff 源写进 .tex。'''
        root = tempfile.mkdtemp()
        previous_path = os.environ.get('PATH', '')
        try:
            bindir = os.path.join(root, 'bin')
            os.makedirs(bindir)
            argv_log = os.path.join(root, 'argv.txt')
            fake = os.path.join(bindir, 'latexdiff')
            with open(fake, 'w') as handle:
                handle.write(
                    '#!/usr/bin/env python3\n'
                    'import os, sys\n'
                    'with open(os.environ["FAKE_ARGV_LOG"], "w") as log:\n'
                    '    log.write("\\n".join(sys.argv))\n'
                    'sys.stderr.write("WARNING: Inconsistency in length\\n"\n'
                    '                 "Missing characters near word 56\\n")\n'
                    'print(r\"\"\"\\documentclass{article}\n'
                    '\\usepackage[normalem]{ulem}\n'
                    '\\usepackage{color}\n'
                    '\\newcommand{\\DIFadd}[1]{{\\color{blue}\\uwave{#1}}}\n'
                    '\\providecommand{\\DIFaddbegin}{}'
                    '\\providecommand{\\DIFaddend}{}\n'
                    '\\begin{document}\n'
                    'Hello \\DIFaddbegin \\DIFadd{new}\\DIFaddend{} world.\n'
                    '\\end{document}\"\"\")\n')
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
            project = os.path.join(root, 'proj')
            os.makedirs(project)
            main = os.path.join(project, 'main.tex')
            with open(main, 'w') as handle:
                handle.write('\\documentclass{article}\n'
                             '\\begin{document}\n'
                             'Hello new world.\n'
                             '\\end{document}\n')
            baseline = os.path.join(root, 'old.tex')
            with open(baseline, 'w') as handle:
                handle.write('\\documentclass{article}\n'
                             '\\begin{document}\n'
                             'Hello old world.\n'
                             '\\end{document}\n')
            os.environ['PATH'] = bindir + os.pathsep + previous_path
            os.environ['FAKE_ARGV_LOG'] = argv_log
            comparator = lc.LatexdiffComparator(main, engine='pdflatex')
            self.addCleanup(comparator.cleanup)
            payload = comparator.compare(baseline, timeout=120)
            self.assertIsNotNone(payload.get('pdf'))
            self.assertEqual(payload.get('errors'), [])
            with open(argv_log) as handle:
                argv = handle.read().splitlines()
            self.assertIn('--graphics-markup=none', argv)
        finally:
            os.environ['PATH'] = previous_path
            os.environ.pop('FAKE_ARGV_LOG', None)
            shutil.rmtree(root, ignore_errors=True)


class LatexdiffDiscoveryTest(unittest.TestCase):

    def test_finds_sibling_of_engine(self):
        root = tempfile.mkdtemp()
        try:
            bindir = os.path.join(root, 'texbin')
            os.makedirs(bindir)
            engine = os.path.join(bindir, 'pdflatex')
            latexdiff = os.path.join(bindir, 'latexdiff')
            for path in (engine, latexdiff):
                with open(path, 'w') as handle:
                    handle.write('#!/bin/sh\n')
                os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

            def fake_which(name):
                return engine if name == 'pdflatex' else None

            with mock.patch.object(lc.shutil, 'which', side_effect=fake_which), \
                 mock.patch.object(lc.sandbox, 'which_on_host',
                                   return_value=None):
                self.assertTrue(lc.latexdiff_available('pdflatex'))
                self.assertEqual(lc.latexdiff_executable('pdflatex'), latexdiff)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class CompileMarkerProbeTest(unittest.TestCase):

    @unittest.skipUnless(lc.tool_available('pdflatex'),
                         'pdflatex not available')
    def test_markers_resolve_to_bbox(self):
        workdir = tempfile.mkdtemp()
        try:
            tex = (
                '\\documentclass{article}\n'
                '\\begin{document}\n'
                'Hello \\NSDmark{1}{a}world\\NSDmark{1}{b} end.\n'
                '\\end{document}\n'
            )
            tex = tex.replace('\\begin{document}',
                              lc.MARKER_PREAMBLE + '\n\\begin{document}')
            main = os.path.join(workdir, 'main.tex')
            with open(main, 'w') as handle:
                handle.write(tex)
            out_dir = os.path.join(workdir, 'out')
            os.makedirs(out_dir)
            comparator = lc.LatexdiffComparator(main, engine='pdflatex')
            pdf, _log = comparator._compile(
                workdir, out_dir, 'main.tex', time.monotonic() + 60)
            self.assertIsNotNone(pdf)
            with open(os.path.join(out_dir, 'main.aux')) as handle:
                labels = lc.parse_aux_labels(handle.read())
            page, bbox = lc.marker_bbox(labels[(1, 'a')], labels[(1, 'b')])
            self.assertEqual(page, 1)
            self.assertLess(bbox[0], bbox[2])
            self.assertLess(bbox[1], bbox[3])
            self.assertEqual(labels[(0, 'z')]['abspage'], '1')
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
