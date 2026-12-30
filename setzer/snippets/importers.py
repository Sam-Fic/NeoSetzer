# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Parse snippet libraries from NeoSetzer, Gummi, snipMate and VS Code.'''

from __future__ import annotations

import builtins
from dataclasses import dataclass
import json
import os
import re
import textwrap


def _(message: str) -> str:
    '''Translate lazily after the application installs its gettext function.'''
    return getattr(builtins, '_', lambda value: value)(message)


@dataclass(frozen=True)
class ImportedSnippet:
    name: str
    trigger: str
    body: str
    shortcut: str = ''


@dataclass(frozen=True)
class ImportResult:
    snippets: tuple[ImportedSnippet, ...]
    errors: tuple[str, ...]
    #: 能导入但会按字面插入、可能编译不过或行为不符的构造（VS Code 变量、
    #: 嵌套占位符、UltiSnips 动态插值）。与 errors 分开，避免把「能导入」
    #: 说成「导入失败」。
    warnings: tuple[str, ...] = ()


_SNIPPET_HEADER_RE = re.compile(r'^snippet\s+(.+)$')

# VS Code 的 ``$TM_FILENAME`` / ``$CURRENT_YEAR`` 与 UltiSnips 的 ``$VISUAL``
# 在这里都没有求值环境，只能按字面插入。负向后顾排除 LaTeX 的 ``\$``。
_EDITOR_VARIABLE_RE = re.compile(r'(?<!\\)\$[A-Z][A-Z0-9_]*')
# ``${1:${2:inner}}``：解析器不递归解析默认值，内层会原样留在正文里。
_NESTED_PLACEHOLDER_RE = re.compile(r'\$\{\d+:[^{}]*\$\{')
# UltiSnips 的 Python / Vimscript 插值；``$VISUAL`` 本身已被上面的变量规则
# 覆盖，这里只补 ``${VISUAL}`` 与反引号插值，避免同一条片段报两次。
_DYNAMIC_INTERPOLATION_RE = re.compile(r'`![pv]|\$\{VISUAL\}')


def parse_import(text: str, filename: str = '') -> ImportResult:
    '''Detect the snippet format and return importable records plus errors.'''
    if not isinstance(text, str):
        return ImportResult((), (_('The selected file could not be read'),))
    text = text.lstrip('\ufeff')
    suffix = os.path.splitext(filename)[1].lower()
    stripped = text.lstrip()

    if suffix in ('.json', '.code-snippets') or stripped.startswith(('{', '[')):
        try:
            data = json.loads(text)
        except ValueError:
            try:
                data = json.loads(_strip_json_comments(text))
            except ValueError:
                try:
                    data = json.loads(_strip_trailing_commas(
                        _strip_json_comments(text)))
                except ValueError:
                    return ImportResult((), (_('The JSON snippet file is invalid'),))
        return _annotate(_parse_json(data))

    if '# key:' in text and '# --' in text:
        return _annotate(_parse_yasnippet(text, filename))

    if suffix == '.snippets' or 'endsnippet' in text:
        return _annotate(_parse_snipmate(text))

    if suffix == '.cfg' or _looks_like_gummi(text):
        return _annotate(_parse_gummi(text))

    return ImportResult((), (
        _('“{}” is not a supported snippet file').format(
            filename or _('This file')),))


def _annotate(result: ImportResult) -> ImportResult:
    '''Attach portability warnings to an otherwise successful parse.'''
    warnings = []
    for snippet in result.snippets:
        warnings.extend(_body_warnings(snippet.name, snippet.body))
    if not warnings:
        return result
    return ImportResult(result.snippets, result.errors, tuple(warnings))


def literal_only_constructs(body: str) -> list[str]:
    '''Return constructs in ``body`` that NeoSetzer inserts without evaluating.

    Used by the manual snippet editor so hand-written bodies get the same
    heads-up that the import preview already shows. ``$SELECTED_TEXT`` is
    supported by NeoSetzer and therefore excluded.
    '''
    if not isinstance(body, str):
        return []
    found = []
    for variable in _EDITOR_VARIABLE_RE.findall(body):
        if variable != '$SELECTED_TEXT' and variable not in found:
            found.append(variable)
    if _NESTED_PLACEHOLDER_RE.search(body):
        found.append(_('nested placeholder'))
    if _DYNAMIC_INTERPOLATION_RE.search(body):
        found.append(_('dynamic interpolation'))
    return found


def _body_warnings(name: str, body: str) -> list[str]:
    '''Report constructs that import fine but will not expand as expected.'''
    warnings = []
    variables = []
    for variable in _EDITOR_VARIABLE_RE.findall(body):
        if variable == '$SELECTED_TEXT' or variable in variables:
            continue
        variables.append(variable)
        warnings.append(_(
            'Snippet “{}” uses {}, which will be inserted literally').format(
                name, variable))
    if _NESTED_PLACEHOLDER_RE.search(body):
        warnings.append(_(
            'Snippet “{}” contains a nested placeholder, which will be '
            'inserted literally').format(name))
    if _DYNAMIC_INTERPOLATION_RE.search(body):
        warnings.append(_(
            'Snippet “{}” uses dynamic interpolation, which is not supported'
        ).format(name))
    return warnings


def _looks_like_gummi(text: str) -> bool:
    for line in text.splitlines():
        if line.startswith('snippet ') and ',' in line:
            return True
        if line.strip() and not line.startswith('#'):
            return False
    return False


def _strip_json_comments(text: str) -> str:
    '''Remove JSONC line/block comments without touching quoted strings.'''
    output = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        character = text[index]
        if in_string:
            output.append(character)
            if escaped:
                escaped = False
            elif character == '\\':
                escaped = True
            elif character == '"':
                in_string = False
            index += 1
            continue
        if character == '"':
            in_string = True
            output.append(character)
            index += 1
            continue
        if character == '/' and index + 1 < len(text) and text[index + 1] == '/':
            index += 2
            while index < len(text) and text[index] not in '\r\n':
                index += 1
            continue
        if character == '/' and index + 1 < len(text) and text[index + 1] == '*':
            index += 2
            while index + 1 < len(text) and text[index:index + 2] != '*/':
                index += 1
            index += 2
            continue
        output.append(character)
        index += 1
    return ''.join(output)


def _strip_trailing_commas(text: str) -> str:
    '''Drop commas that are followed only by whitespace and a closing bracket.'''
    output = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        character = text[index]
        if in_string:
            output.append(character)
            if escaped:
                escaped = False
            elif character == '\\':
                escaped = True
            elif character == '"':
                in_string = False
            index += 1
            continue
        if character == '"':
            in_string = True
            output.append(character)
            index += 1
            continue
        if character == ',':
            lookahead = index + 1
            while lookahead < len(text) and text[lookahead].isspace():
                lookahead += 1
            if lookahead < len(text) and text[lookahead] in '}]':
                index += 1
                continue
        output.append(character)
        index += 1
    return ''.join(output)


def _parse_json(data) -> ImportResult:
    errors = []
    if isinstance(data, dict) and isinstance(data.get('snippets'), list):
        return _parse_native_records(data.get('snippets'), errors)
    if isinstance(data, list):
        if any(isinstance(item, dict) and 'prefix' in item for item in data):
            return _parse_vscode(data, errors)
        if any(isinstance(item, dict) and 'text' in item and 'keyword' in item
               for item in data):
            return _parse_raycast(data, errors)
        return _parse_native_records(data, errors)
    if isinstance(data, dict):
        values = list(data.values())
        if any(isinstance(item, dict) and 'prefix' in item and 'body' in item
               for item in values):
            return _parse_vscode(data, errors)
        if any(isinstance(item, dict) and 'trigger' in item for item in values):
            return _parse_native_records(values, errors)
    return ImportResult((), (_('The JSON snippet file has an unknown format'),))


def _parse_native_records(records, errors: list[str]) -> ImportResult:
    snippets = []
    if not isinstance(records, list):
        return ImportResult((), (_('The snippet list is invalid'),))
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            errors.append(_('Snippet {} is not an object').format(index))
            continue
        trigger = record.get('trigger')
        body = record.get('body')
        name = record.get('name') or trigger
        shortcut = record.get('shortcut', '')
        if not isinstance(trigger, str) or not trigger.strip():
            errors.append(_('Snippet {} has no trigger').format(index))
            continue
        if isinstance(body, list):
            body = '\n'.join(str(part) for part in body)
        if not isinstance(body, str):
            errors.append(_('Snippet {} has no body').format(index))
            continue
        if not isinstance(name, str) or not name.strip():
            name = trigger
        if not isinstance(shortcut, str):
            shortcut = ''
        snippets.append(ImportedSnippet(name, trigger, body, shortcut))
    return ImportResult(tuple(snippets), tuple(errors))


def _parse_vscode(data, errors: list[str]) -> ImportResult:
    snippets = []
    items = data.items() if isinstance(data, dict) else enumerate(data, start=1)
    for key, record in items:
        if not isinstance(record, dict):
            errors.append(_('Snippet “{}” is not an object').format(key))
            continue
        body = record.get('body')
        prefixes = record.get('prefix')
        if isinstance(body, list):
            body = '\n'.join(str(part) for part in body)
        if not isinstance(body, str):
            errors.append(_('Snippet “{}” has no body').format(key))
            continue
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        if not isinstance(prefixes, list) or not prefixes:
            errors.append(_('Snippet “{}” has no prefix').format(key))
            continue
        description = record.get('description')
        name = description.strip() if isinstance(description, str) \
            and description.strip() else str(key)
        for prefix in prefixes:
            if isinstance(prefix, str) and prefix.strip():
                snippets.append(ImportedSnippet(name, prefix, body))
    return ImportResult(tuple(snippets), tuple(errors))


def _parse_raycast(data, errors: list[str]) -> ImportResult:
    snippets = []
    for index, record in enumerate(data, start=1):
        if not isinstance(record, dict):
            errors.append(_('Snippet {} is not an object').format(index))
            continue
        keyword = record.get('keyword')
        text = record.get('text')
        name = record.get('name') or keyword
        if not isinstance(keyword, str) or not keyword.strip():
            errors.append(_('Snippet {} has no trigger').format(index))
            continue
        if not isinstance(text, str) or not text.strip():
            errors.append(_('Snippet {} has no body').format(index))
            continue
        if not isinstance(name, str) or not name.strip():
            name = keyword
        snippets.append(ImportedSnippet(name, keyword, text))
    return ImportResult(tuple(snippets), tuple(errors))


def _parse_gummi(text: str) -> ImportResult:
    snippets = []
    errors = []
    current = None

    def flush():
        nonlocal current
        if current is None:
            return
        body = '\n'.join(current['body'])
        if not body.strip():
            errors.append(_('Snippet “{}” has an empty body').format(current['name']))
        else:
            snippets.append(ImportedSnippet(
                current['name'], current['trigger'], body, current['shortcut']))
        current = None

    for line in text.splitlines():
        if line.startswith('\t'):
            if current is not None:
                current['body'].append(line[1:])
            continue
        flush()
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if not line.startswith('snippet '):
            continue
        payload = line[len('snippet '):]
        parts = payload.split(',', 2)
        trigger = parts[0].strip()
        shortcut = parts[1].strip() if len(parts) > 1 else ''
        name = parts[2].strip() if len(parts) > 2 and parts[2].strip() else trigger
        if not trigger:
            errors.append(_('A Gummi snippet has no trigger'))
            continue
        current = {'trigger': trigger, 'shortcut': shortcut, 'name': name, 'body': []}
    flush()
    return ImportResult(tuple(snippets), tuple(errors))


def _parse_snipmate(text: str) -> ImportResult:
    snippets = []
    errors = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith('global ') or line.strip() == 'global':
            index += 1
            while index < len(lines) and lines[index].strip() != 'endglobal':
                index += 1
            index += 1
            continue
        if not line.startswith('snippet '):
            index += 1
            continue
        header = _parse_snipmate_header(line)
        index += 1
        body_lines = []
        while index < len(lines) and lines[index].strip() != 'endsnippet':
            body_lines.append(lines[index])
            index += 1
        if index < len(lines):
            index += 1
        if header is None:
            errors.append(_('A snipMate snippet header is invalid'))
            continue
        trigger, name = header
        body = textwrap.dedent('\n'.join(body_lines))
        if not body.strip():
            errors.append(_('Snippet “{}” has an empty body').format(name))
            continue
        snippets.append(ImportedSnippet(name, trigger, body))
    return ImportResult(tuple(snippets), tuple(errors))


def _parse_snipmate_header(line: str):
    rest = line[len('snippet '):].strip()
    if not rest:
        return None
    if rest[0] in ('"', "'"):
        quote = rest[0]
        end = rest.find(quote, 1)
        if end == -1:
            return None
        trigger = rest[1:end]
        rest = rest[end + 1:].strip()
    else:
        parts = rest.split(None, 1)
        trigger = parts[0]
        rest = parts[1] if len(parts) > 1 else ''
    name = trigger
    match = re.search(r'"([^"]*)"', rest) or re.search(r"'([^']*)'", rest)
    if match and match.group(1).strip():
        name = match.group(1).strip()
    return (trigger, name)


def _parse_yasnippet(text: str, filename: str) -> ImportResult:
    lines = text.splitlines()
    keys = []
    name = ''
    body_start = None
    for index, line in enumerate(lines):
        if line.strip() == '# --':
            body_start = index + 1
            break
        if line.startswith('# key:'):
            keys.extend(key.strip() for key in line[len('# key:'):].split()
                        if key.strip())
        elif line.startswith('# name:'):
            name = line[len('# name:'):].strip()
    if body_start is None:
        return ImportResult((), (_('The yasnippet file has no body separator'),))
    body = '\n'.join(lines[body_start:])
    if not keys:
        return ImportResult((), (_('The yasnippet file has no key'),))
    if not name:
        name = os.path.splitext(os.path.basename(filename))[0] or keys[0]
    if not body.strip():
        return ImportResult((), (_('Snippet “{}” has an empty body').format(name),))
    return ImportResult(
        tuple(ImportedSnippet(name, key, body) for key in keys), ())