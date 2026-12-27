#!/usr/bin/env python3
# coding: utf-8

'''Safe project-wide text search and previewed replacement.'''

from dataclasses import dataclass
import hashlib
import os
import re

from setzer.helpers.persistence import atomic_write_user_file
from setzer.project.files import MAX_SOURCE_BYTES, TEXT_EXTENSIONS, ProjectFileResolver


MAX_MATCHES = 10000

# 扫描项目时要跳过的目录（任意层级，按目录名匹配）。
# ``.phitex`` 是 PhiTeX 的会话与比较快照目录，它会原样复制源码（实测
# ``.phitex/compare/tex/main.tex``）：一起搜就是同一处文本命中两个文件，
# 批量替换还会改写快照、让下一次 compare 失去基线。它和 ``.git``、
# ``.neosetzer`` 一样是工具生成的状态，不属于用户源码。
EXCLUDED_DIRECTORIES = frozenset(
    {'.git', '.neosetzer', '.phitex', '.texwerk', 'build', 'out'})


@dataclass(frozen=True)
class SearchMatch:
    filename: str
    start: int
    end: int
    line: int
    column: int
    matched_text: str
    preview: str


@dataclass(frozen=True)
class ReplacementFile:
    filename: str
    original_digest: str
    original_text: str
    replacement_text: str
    replacement_count: int


@dataclass(frozen=True)
class ReplacementFailure:
    filename: str
    error: str


@dataclass(frozen=True)
class ReplacementApplyResult:
    '''Outcome of one write pass; some files may have been updated already.'''

    changed: tuple[str, ...]
    failures: tuple[ReplacementFailure, ...]

    @property
    def applied_count(self):
        return len(self.changed)

    @property
    def failed_count(self):
        return len(self.failures)


@dataclass(frozen=True)
class ReplacementPlan:
    search_text: str
    replacement_text: str
    files: tuple[ReplacementFile, ...]
    blocked_files: tuple[str, ...]

    @property
    def replacement_count(self):
        return sum(file.replacement_count for file in self.files)

    def without_files(self, filenames):
        '''Return a plan for the files that were not written yet.

        Partial write failures are reported per file; the dialog keeps only the
        failed entries so a retry cannot re-check (and reject) the files that
        already succeeded.
        '''
        removed = set(filenames)
        return ReplacementPlan(
            self.search_text, self.replacement_text,
            tuple(file for file in self.files if file.filename not in removed),
            self.blocked_files)

    def apply(self):
        '''Atomically replace each unchanged planned file.

        Every file is re-hashed before any write.  This avoids silently
        replacing a document that was edited after the preview was produced.
        Per-file atomic replacement protects each write from interruption; a
        cross-filesystem transaction is not possible, so callers retain this
        immutable plan as the preview/audit record.

        Write failures are collected instead of aborting the whole pass: files
        before the failing one are already on disk, and the caller needs the
        exact success/failure split to explain the partial result and retry only
        the remaining files.  A stale preview still raises ``ValueError`` before
        any write happens.
        '''
        if self.blocked_files:
            raise ValueError('The replacement plan contains blocked files')
        for replacement_file in self.files:
            data = _read_project_text(replacement_file.filename)
            if data is None or _digest(data) != replacement_file.original_digest:
                raise ValueError('A project file changed after replacement preview')
        changed = []
        failures = []
        for replacement_file in self.files:
            try:
                atomic_write_user_file(
                    replacement_file.filename,
                    replacement_file.replacement_text.encode('utf-8'))
            except OSError as error:
                failures.append(ReplacementFailure(
                    replacement_file.filename, str(error)))
            else:
                changed.append(replacement_file.filename)
        return ReplacementApplyResult(tuple(changed), tuple(failures))

    def undo(self, filenames=None):
        '''Restore original contents of applied files if still unchanged.

        The same stale-check discipline as ``apply``: before touching any
        file, every target must still match the replacement text this plan
        wrote.  That keeps undo from clobbering a file edited after the
        replacement.  ``filenames`` limits undo to a partial apply's changed
        subset; omitted means every file in the plan.
        '''
        selected = None if filenames is None else {os.path.abspath(name)
                                                    for name in filenames}
        entries = tuple(
            replacement_file for replacement_file in self.files
            if selected is None or replacement_file.filename in selected)
        if not entries:
            return ReplacementApplyResult((), ())
        for replacement_file in entries:
            data = _read_project_text(replacement_file.filename)
            if (data is None
                    or _digest(data) != _digest(replacement_file.replacement_text)):
                raise ValueError('A project file changed after the replacement')
        restored = []
        failures = []
        for replacement_file in entries:
            try:
                atomic_write_user_file(
                    replacement_file.filename,
                    replacement_file.original_text.encode('utf-8'))
            except OSError as error:
                failures.append(ReplacementFailure(
                    replacement_file.filename, str(error)))
            else:
                restored.append(replacement_file.filename)
        return ReplacementApplyResult(tuple(restored), tuple(failures))


class ProjectSearchReplace:
    '''Search local project text files without touching editor buffers.'''

    def __init__(self, root_filename, project_root=None):
        self.root_filename = os.path.abspath(root_filename)
        self.project_root = os.path.abspath(project_root or
                                            os.path.dirname(self.root_filename))

    def pattern_error(self, query, *, case_sensitive=False, regex=False,
                      whole_word=False):
        '''Return the ``re.error`` for an invalid expression, else ``None``.'''
        return _pattern_error(query, case_sensitive=case_sensitive,
                              regex=regex, whole_word=whole_word)

    def replacement_error(self, query, replacement, *, case_sensitive=False,
                          regex=False, whole_word=False):
        '''Validate backreferences/escapes in ``replacement`` without scanning.

        In regex mode ``Match.expand`` raises ``re.error`` for bad escapes and
        ``IndexError`` for unknown group names. ``Pattern.sub(..., count=0)``
        performs the same replacement compilation even when the subject is
        empty, so the dialog can reject an invalid replacement before building
        a preview. In literal mode the replacement is not a template at all,
        so backslashes such as ``\\textbf{x}`` must be accepted verbatim.
        '''
        pattern = _compile_pattern(query, case_sensitive, regex, whole_word)
        if (not regex or pattern is None
                or not isinstance(replacement, str)):
            return None
        try:
            pattern.sub(replacement, '', count=0)
        except (re.error, IndexError) as error:
            return error
        return None

    def search(self, query, *, case_sensitive=False, regex=False,
               whole_word=False, maximum_matches=MAX_MATCHES):
        pattern = _compile_pattern(query, case_sensitive, regex, whole_word)
        if pattern is None:
            return ()
        matches = []
        for filename in self._text_filenames():
            text = _read_project_text(filename)
            if text is None:
                continue
            # 匹配位置单调递增。换行计数和行首查找只扫描相邻匹配之间的
            # 区间；若每个结果都从文件开头统计，大量匹配时会形成 O(M·N)。
            line = 1
            line_start = 0
            line_end = text.find('\n')
            previous_match_start = 0
            for match in _nonempty_matches(pattern, text):
                match_start = match.start()
                newlines = text.count('\n', previous_match_start, match_start)
                if newlines:
                    line += newlines
                    last_newline = text.rfind(
                        '\n', previous_match_start, match_start)
                    line_start = last_newline + 1
                    line_end = text.find('\n', line_start)
                preview_start = max(line_start, match_start - 48)
                # 同一行上的多个匹配复用行尾。跨行匹配之后仍从 match.end()
                # 向后查找，保持原有预览范围不变。
                if line_end != -1 and match.end() <= line_end:
                    preview_end = line_end
                else:
                    preview_end = text.find('\n', match.end())
                if preview_end == -1:
                    preview_end = min(len(text), match.end() + 48)
                preview = text[preview_start:preview_end].replace('\t', '    ')
                matches.append(SearchMatch(
                    filename, match_start, match.end(), line,
                    match_start - line_start, match.group(0), preview))
                previous_match_start = match_start
                if len(matches) >= maximum_matches:
                    return tuple(matches)
        return tuple(matches)

    def create_replacement_plan(self, query, replacement, *,
                                case_sensitive=False, regex=False,
                                whole_word=False, blocked_files=()):
        pattern = _compile_pattern(query, case_sensitive, regex, whole_word)
        if pattern is None:
            return ReplacementPlan(query, replacement, (), ())
        blocked = {os.path.abspath(filename) for filename in blocked_files}
        candidates = []
        for filename in self._text_filenames():
            text = _read_project_text(filename)
            if text is None:
                continue
            replacement_text, replacement_count = _replace_nonempty_matches(
                pattern, replacement, text, regex=regex)
            if replacement_count:
                candidates.append(ReplacementFile(
                    filename, _digest(text), text, replacement_text,
                    replacement_count))
        blocked = {candidate.filename for candidate in candidates
                   if candidate.filename in blocked}
        files = tuple(candidate for candidate in candidates
                      if candidate.filename not in blocked)
        return ReplacementPlan(query, replacement, files, tuple(sorted(blocked)))

    def _text_filenames(self):
        filenames = set(ProjectFileResolver(
            self.root_filename, self.project_root).collect().text_files)
        for directory, folders, names in os.walk(self.project_root):
            folders[:] = [folder for folder in folders
                          if folder not in EXCLUDED_DIRECTORIES]
            for name in names:
                filename = os.path.abspath(os.path.join(directory, name))
                if (os.path.splitext(name)[1].lower() in TEXT_EXTENSIONS
                        and _inside(self.project_root, filename)):
                    filenames.add(filename)
        return tuple(sorted(filenames))

    def unsearchable_files(self):
        r'''项目文本文件中无法按 UTF-8 搜索的条目与原因。

        预览里显式列出：否则「替换看起来已经全项目生效」其实静默跳过了
        非 UTF-8 或超大文件。
        '''
        skipped = []
        for filename in self._text_filenames():
            reason = _unsearchable_reason(filename)
            if reason is not None:
                skipped.append((filename, reason))
        return tuple(skipped)


def _pattern_expression(query, regex, whole_word):
    expression = query if regex else re.escape(query)
    if whole_word:
        expression = r'(?<!\w)(?:' + expression + r')(?!\w)'
    return expression


def _compile_pattern(query, case_sensitive, regex, whole_word):
    if not isinstance(query, str) or not query:
        return None
    try:
        return re.compile(
            _pattern_expression(query, regex, whole_word),
            0 if case_sensitive else re.IGNORECASE)
    except re.error:
        return None


def _pattern_error(query, *, case_sensitive=False, regex=False, whole_word=False):
    '''Return the ``re.error`` for an invalid expression, else ``None``.

    ``_compile_pattern`` deliberately collapses "empty" and "invalid" into
    ``None`` for the search path.  The dialog needs to tell those apart: an
    invalid regular expression must not be presented as "0 replacements".
    '''
    if not isinstance(query, str) or not query:
        return None
    try:
        re.compile(_pattern_expression(query, regex, whole_word),
                   0 if case_sensitive else re.IGNORECASE)
    except re.error as error:
        return error
    return None


def _nonempty_matches(pattern, text):
    '''Yield matches that replace visible source text rather than empty positions.'''
    for match in pattern.finditer(text):
        if match.start() != match.end():
            yield match


def _replace_nonempty_matches(pattern, replacement, text, regex=True):
    '''Apply a replacement while ignoring zero-length matches.

    Only regex mode interprets backreferences/escapes in ``replacement``;
    literal mode writes the user's text verbatim so LaTeX such as
    ``\\textbf{x}`` is not mistaken for a replacement template.
    '''
    parts = []
    offset = 0
    count = 0
    for match in _nonempty_matches(pattern, text):
        parts.append(text[offset:match.start()])
        parts.append(match.expand(replacement) if regex else replacement)
        offset = match.end()
        count += 1
    if not count:
        return text, 0
    parts.append(text[offset:])
    return ''.join(parts), count


def _read_project_text(filename):
    try:
        if os.path.getsize(filename) > MAX_SOURCE_BYTES:
            return None
        with open(filename, 'rb') as file:
            return file.read().decode('utf-8')
    except (OSError, UnicodeDecodeError):
        return None


def _unsearchable_reason(filename):
    '''返回无法搜索的原因键（too_large / not_utf8 / unreadable），可搜索返回 None。'''
    try:
        if os.path.getsize(filename) > MAX_SOURCE_BYTES:
            return 'too_large'
        with open(filename, 'rb') as file:
            file.read().decode('utf-8')
    except UnicodeDecodeError:
        return 'not_utf8'
    except OSError:
        return 'unreadable'
    return None


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _inside(root, filename):
    '''Return whether a path resolves inside the real project directory.'''
    try:
        real_root = os.path.realpath(root)
        return os.path.commonpath((real_root, os.path.realpath(filename))) == real_root
    except ValueError:
        return False
