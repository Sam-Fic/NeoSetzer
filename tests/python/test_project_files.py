#!/usr/bin/env python3
# coding: utf-8

import os
import tempfile
import unittest

from setzer.project.files import ProjectFileResolver


class ProjectFileResolverTest(unittest.TestCase):

    def _write(self, root, relative, content=''):
        filename = os.path.join(root, relative)
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        with open(filename, 'w', encoding='utf-8') as file:
            file.write(content)
        return filename

    def test_collects_recursive_safe_project_dependencies(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', r'''\documentclass{localclass}
\usepackage{localstyle,graphicx}
\bibliography{references}
\includegraphics{images/figure.pdf}
\LoadLetterOption{letterhead}
\input{chapters/intro}
''')
            self._write(project, 'chapters/intro.tex', r'\subfile{methods}')
            self._write(project, 'chapters/methods.tex', '')
            self._write(project, 'references.bib', '')
            self._write(project, 'images/figure.pdf', 'not-a-real-pdf')
            self._write(project, 'localclass.cls', '')
            self._write(project, 'localstyle.sty', '')
            self._write(project, 'letterhead.lco', '')
            project_files = ProjectFileResolver(main, project).collect()
            relatives = {os.path.relpath(path, project) for path in project_files.files}
            self.assertEqual(relatives, {
                'main.tex', 'chapters/intro.tex', 'chapters/methods.tex',
                'references.bib', 'images/figure.pdf', 'localclass.cls',
                'localstyle.sty', 'letterhead.lco',
            })
            self.assertEqual(project_files.missing_files, ())
            self.assertEqual({os.path.basename(path) for path in project_files.text_files},
                             {'main.tex', 'intro.tex', 'methods.tex', 'references.bib',
                              'localclass.cls', 'localstyle.sty', 'letterhead.lco'})

    def test_ignores_dependency_symlink_to_an_external_target(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            external = self._write(parent, 'external.tex', 'outside')
            linked = os.path.join(project, 'linked.tex')
            os.symlink(external, linked)
            main = self._write(project, 'main.tex', r'\input{linked}')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertEqual(project_files.files, (main,))
            self.assertNotIn(linked, project_files.files)
            self.assertNotIn(external, project_files.files)

    def test_reports_missing_and_refuses_paths_above_project_root(self):
        with tempfile.TemporaryDirectory() as parent:
            project = os.path.join(parent, 'project')
            os.mkdir(project)
            external = self._write(parent, 'external.tex', '')
            main = self._write(project, 'main.tex', r'''\input{missing}
\input{../external}
''')
            project_files = ProjectFileResolver(main, project).collect()
            self.assertEqual(project_files.files, (main,))
            self.assertEqual(project_files.missing_files,
                             (os.path.join(project, 'missing.tex'),))
            self.assertNotIn(external, project_files.files)
            self.assertNotIn(external, project_files.missing_files)

    def test_extensionless_includegraphics_resolves_existing_file(self):
        # graphicx 会自动尝试 .pdf/.png/...；无扩展名的写法不应被误报缺失。
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex',
                               '\\includegraphics{figures/plot}\n')
            image = self._write(project, 'figures/plot.png', '')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertEqual(project_files.missing_files, ())
            self.assertIn(image, project_files.files)

    def test_missing_extensionless_includegraphics_keeps_source_reference(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(
                project, 'main.tex', r'\includegraphics{figures/plot}')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertEqual(
                project_files.missing_files,
                (os.path.join(project, 'figures/plot'),))
            self.assertNotIn(
                os.path.join(project, 'figures/plot.pdf'),
                project_files.missing_files)

    def test_extensionless_includegraphics_accepts_jpeg_candidate(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex',
                               r'\includegraphics{figures/photo}')
            image = self._write(project, 'figures/photo.jpeg', '')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertEqual(project_files.missing_files, ())
            self.assertIn(image, project_files.files)

    def test_commented_and_verbatim_dependencies_are_ignored(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex', r'''\input{chapter}
% \input{removed}
\begin{verbatim}
\input{sample}
\end{verbatim}
''')
            self._write(project, 'chapter.tex', '')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertEqual(project_files.missing_files, ())
            self.assertEqual(
                {os.path.basename(path) for path in project_files.files},
                {'main.tex', 'chapter.tex'})

    def test_two_argument_subimport_uses_directory_and_file(self):
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex',
                               '\\subimport{chapters/}{intro}\n')
            intro = self._write(project, 'chapters/intro.tex', '')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertIn(intro, project_files.files)
            self.assertEqual(project_files.missing_files, ())

    def test_child_relative_path_falls_back_to_root_directory(self):
        # 子文件里按主文档目录书写 \input{sections/method} 是常见写法，
        # 解析时应回退到根文档目录而不是误报缺失。
        with tempfile.TemporaryDirectory() as project:
            main = self._write(project, 'main.tex',
                               '\\input{chapters/intro}\n')
            self._write(project, 'chapters/intro.tex',
                        '\\input{sections/method}\n')
            method = self._write(project, 'sections/method.tex', '')

            project_files = ProjectFileResolver(main, project).collect()

            self.assertIn(method, project_files.files)
            self.assertEqual(project_files.missing_files, ())


if __name__ == '__main__':
    unittest.main()
