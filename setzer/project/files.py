#!/usr/bin/env python3
# coding: utf-8

'''Safe, source-level project file discovery for LaTeX projects.'''

from dataclasses import dataclass
import os
import re


TEXT_EXTENSIONS = frozenset(('.tex', '.bib', '.cls', '.sty', '.lco', '.loc'))
MAX_SOURCE_BYTES = 2 * 1024 * 1024

_COMMAND_RE = re.compile(
    r'\\(?P<command>input|include|subfile|bibliography|addbibresource|'
    r'includegraphics|documentclass|usepackage|LoadLetterOption)'
    r'(?:\[[^\]]*\])?\{(?P<value>[^{}]+)\}')

# 两参数导入：\subimport{chapters/}{intro}。旧实现把目录当成文件名，
# 依赖列表里既多出一个不存在的 chapters.tex，又漏掉真正的 intro.tex。
_TWO_ARG_IMPORT_RE = re.compile(
    r'\\(?P<command>subimport|subincludefrom|import|inputfrom|includefrom)'
    r'\*?\s*\{(?P<directory>[^{}]*)\}\s*\{(?P<value>[^{}]*)\}')

# graphicx 允许省略图片扩展名：\includegraphics{figures/plot} 会按序尝试。
_GRAPHIC_EXTENSIONS = ('.pdf', '.png', '.jpg', '.jpeg', '.eps')


def _masked_source(source):
    '''按 parser 的同一规则屏蔽注释与 verbatim（保持长度与偏移）。'''
    try:
        from setzer.document.parser.parser_latex import ParserLaTeX
    except ImportError:
        return source
    return ParserLaTeX.mask_comments_and_verbatim(source)


def scan_document_dependencies(filename):
    '''离线扫描单个 .tex 文件的 include / 项目依赖 / bib 引用，带 offset。

    与 ParserLaTeX.parse_symbols 用同一套模块级正则（惰性导入，避免把
    parser_latex 的 gi 依赖拉进本模块导入图），保证未打开文件与增量解析
    提取到的符号行为一致。供 DataProvider 在主文档未打开时构建 Files 列表。

    返回 (latex_includes, project_files, bibliographies)：
    前两者为 [(带扩展名文件名, offset)]，bibliographies 为 set。
    '''
    from setzer.document.parser import parser_latex as _parser

    try:
        if os.path.getsize(filename) > MAX_SOURCE_BYTES:
            return (), (), frozenset()
        with open(filename, 'r', encoding='utf-8', errors='replace') as file:
            source = file.read()
    except OSError:
        return (), (), frozenset()

    latex_includes = []
    project_files = []
    bibliographies = set()
    source = _masked_source(source)
    for match in re.compile(_parser._OTHER_SYMBOLS_REGEX_PATTERN).finditer(source):
        offset = match.start()
        group1 = match.group(1)
        if group1 in ('include', 'input', 'subfile'):
            value = match.group(2).strip()
            if not value:
                continue
            if not value.endswith('.tex'):
                value += '.tex'
            latex_includes.append((value, offset))
        elif group1 == 'bibliography':
            for entry in match.group(2).split(','):
                entry = entry.strip()
                if entry:
                    bibliographies.add(entry + '.bib')
        elif group1 == 'addbibresource':
            for entry in match.group(2).split(','):
                entry = entry.strip()
                if entry:
                    bibliographies.add(entry)
    for match in re.compile(_parser._TWO_ARG_IMPORT_REGEX_PATTERN).finditer(source):
        directory = match.group(2).strip()
        filename = match.group(3).strip()
        if not filename:
            continue
        combined = (directory.rstrip('/') + '/' + filename.lstrip('/')
                    if directory else filename)
        if not combined.endswith('.tex'):
            combined += '.tex'
        latex_includes.append((combined, match.start()))
    for match in re.compile(_parser._PROJECT_DEPENDENCIES_REGEX_PATTERN).finditer(source):
        command = match.group(1)
        value = match.group(2).strip()
        if command == 'LoadLetterOption' and not value.endswith(('.lco', '.loc')):
            value += '.lco'
        elif command == 'documentclass' and not value.endswith('.cls'):
            value += '.cls'
        project_files.append((value, match.start()))
    return latex_includes, project_files, frozenset(bibliographies)


@dataclass(frozen=True)
class ProjectFiles:
    root_filename: str
    files: tuple[str, ...]
    missing_files: tuple[str, ...]

    @property
    def text_files(self):
        return tuple(path for path in self.files
                     if os.path.splitext(path)[1].lower() in TEXT_EXTENSIONS)


class ProjectFileResolver:
    '''Resolve common LaTeX dependencies without executing TeX or shell code.'''

    def __init__(self, root_filename, project_root=None):
        if not isinstance(root_filename, str) or not root_filename:
            raise ValueError('A root filename is required')
        self.root_filename = os.path.abspath(root_filename)
        self.project_root = os.path.abspath(project_root or os.path.dirname(self.root_filename))
        self._real_project_root = os.path.realpath(self.project_root)
        # 子文件里按主文档目录书写的相对路径（\input{sections/method} 等）
        # 需要回退到根文档目录，否则会误报缺失、导出时漏文件。
        self._root_directory = os.path.dirname(self.root_filename)

    def collect(self):
        pending = [self.root_filename]
        seen = set()
        files = []
        missing = set()
        while pending:
            filename = os.path.abspath(pending.pop())
            if filename in seen:
                continue
            seen.add(filename)
            if not self._inside_project(filename):
                continue
            if not os.path.isfile(filename):
                missing.add(filename)
                continue
            files.append(filename)
            if os.path.splitext(filename)[1].lower() != '.tex':
                continue
            for dependency, command in self._dependencies_from_tex(filename):
                if os.path.isfile(dependency):
                    if dependency not in seen:
                        pending.append(dependency)
                elif command not in ('documentclass', 'usepackage', 'LoadLetterOption'):
                    # Classes, packages and letter options can legitimately be
                    # installed in TEXMF rather than the project directory.
                    # Without kpathsea resolution, reporting each absent local
                    # candidate would create false project diagnostics.
                    missing.add(dependency)
        return ProjectFiles(
            self.root_filename, tuple(sorted(files)), tuple(sorted(missing)))

    def _dependencies_from_tex(self, filename):
        try:
            if os.path.getsize(filename) > MAX_SOURCE_BYTES:
                return ()
            with open(filename, 'r', encoding='utf-8', errors='replace') as file:
                source = file.read()
        except OSError:
            return ()
        source = _masked_source(source)
        directory = os.path.dirname(filename)
        dependencies = []
        for match in _COMMAND_RE.finditer(source):
            command = match.group('command')
            values = match.group('value').split(',') if command in ('bibliography', 'usepackage') else (match.group('value'),)
            for value in values:
                value = value.strip()
                if not value:
                    continue
                candidates = [candidate
                              for candidate in self._candidates_for(directory, command, value)
                              if self._inside_project(candidate)]
                if candidates:
                    chosen = next((candidate for candidate in candidates
                                   if os.path.isfile(candidate)), None)
                    if chosen is None:
                        chosen = candidates[0]
                        if (command == 'includegraphics'
                                and not os.path.splitext(value)[1]):
                            # 所有 graphicx 扩展名都不存在时，无法知道用户指的
                            # 是哪一个候选。保留无扩展名引用，避免把 .pdf 误报
                            # 成唯一缺失文件，也让用户能按源码中的名字核对。
                            chosen = os.path.splitext(chosen)[0]
                    dependencies.append((chosen, command))
                    break
        for match in _TWO_ARG_IMPORT_RE.finditer(source):
            directory_value = match.group('directory').strip()
            value = match.group('value').strip()
            if not value:
                continue
            if not value.endswith('.tex'):
                value += '.tex'
            combined = (directory_value.rstrip('/') + '/' + value.lstrip('/')
                        if directory_value else value)
            candidates = [candidate
                          for candidate in self._candidates_for(directory, 'input', combined)
                          if self._inside_project(candidate)]
            if candidates:
                chosen = next((candidate for candidate in candidates
                               if os.path.isfile(candidate)), candidates[0])
                dependencies.append((chosen, 'input'))
        return tuple(dependencies)

    def _candidates_for(self, directory, command, value):
        '''按命令语义生成候选绝对路径，第一个存在（或唯一）的胜出。

        无扩展名的 \\includegraphics{figures/plot} 会按 graphicx 的顺序尝试
        .pdf/.png/... ；其余命令沿用单一扩展名。每个候选都同时考虑当前文件
        目录与根文档目录。
        '''
        if command == 'includegraphics' and not os.path.splitext(value)[1]:
            extensions = _GRAPHIC_EXTENSIONS
        else:
            extensions = (self._extension_for(command, value),)
        bases = [directory]
        if self._root_directory and self._root_directory != directory:
            bases.append(self._root_directory)
        for base in bases:
            for extension in extensions:
                yield os.path.abspath(os.path.join(base, value + extension))

    @staticmethod
    def _extension_for(command, value):
        if os.path.splitext(value)[1]:
            return ''
        if command in ('input', 'include', 'subfile'):
            return '.tex'
        if command in ('bibliography', 'addbibresource'):
            return '.bib'
        if command == 'documentclass':
            return '.cls'
        if command == 'usepackage':
            return '.sty'
        if command == 'LoadLetterOption':
            return '.lco'
        return ''

    def _inside_project(self, filename):
        '''Return whether ``filename`` resolves to a target inside the project.'''
        try:
            return (os.path.commonpath((self._real_project_root,
                                       os.path.realpath(filename)))
                    == self._real_project_root)
        except ValueError:
            return False
