#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''The user's template library: discover, read, save and copy .tex templates.

Templates are ordinary files in the XDG Templates folder — the user can edit,
share, back up and version them with any external tool.  There is deliberately
no application-private template store any more: a second home for the same data
only produced two competing "template" concepts in the UI.

This module intentionally stays free of GTK dependencies so discovery, read,
save and copy rules can be tested in headless environments.  It exposes only
direct ``.tex`` files in the Templates directory; adjacent assets such as
images, bibliography databases or style files are never copied.
'''

from __future__ import annotations

import builtins
from dataclasses import dataclass
import json
import os
import re
import stat
import tempfile


MAX_TEMPLATE_BYTES = 8 * 1024 * 1024
MAX_TEMPLATE_NAME_LENGTH = 80
_COPY_CHUNK_SIZE = 128 * 1024
_TEX_SUFFIX = '.tex'

#: 旧私有模板库里快照的文件名形态；迁移时用它挡住路径穿越。
_LEGACY_SNAPSHOT_FILENAME_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.tex$')

#: 旧私有模板库在用户数据目录下的子目录名（迁移后不再创建）。
LEGACY_STORE_DIRECTORY = 'document-templates'


def _(message: str) -> str:
    '''Translate lazily after the application installs its gettext function.'''
    return getattr(builtins, '_', lambda value: value)(message)


class FileTemplateError(ValueError):
    '''A user-safe error raised while discovering or copying file templates.'''


@dataclass(frozen=True)
class FileTemplate:
    '''A valid top-level .tex file offered from the user's Templates directory.'''

    path: str
    name: str


def list_file_templates(directory: str) -> list[FileTemplate]:
    '''Return valid top-level ``.tex`` files, ordered case-insensitively.

    Missing or inaccessible directories are treated as an empty library.  This
    is appropriate for the optional XDG Templates directory and avoids making
    a missing directory an application-level error.
    '''
    if not isinstance(directory, str) or not directory:
        return []
    directory = os.path.abspath(directory)
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return []

    templates = []
    for entry in entries:
        try:
            if (entry.name.startswith('.') or not entry.is_file(follow_symlinks=False)
                    or not entry.name.casefold().endswith('.tex')):
                continue
            if entry.stat(follow_symlinks=False).st_size > MAX_TEMPLATE_BYTES:
                continue
        except OSError:
            continue
        templates.append(FileTemplate(os.path.abspath(entry.path), entry.name))
    return sorted(templates, key=lambda template: template.name.casefold())


def get_templates_directory() -> str:
    '''Return the user's XDG Templates folder, with ~/Templates as fallback.'''
    # 延迟 import：本模块在没有 GTK 的测试环境里也要能直接 import。
    from gi.repository import GLib
    directory = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_TEMPLATES)
    if directory:
        return directory
    return os.path.join(os.path.expanduser('~'), 'Templates')


def read_file_template(template_path: str) -> str:
    '''Return one template's source text, validated like a copy source.'''
    template_path = _validate_template_source(template_path)
    try:
        with open(template_path, 'rb') as source_file:
            data = source_file.read(MAX_TEMPLATE_BYTES + 1)
    except OSError as error:
        raise FileTemplateError(_('The template file could not be read')) from error
    if len(data) > MAX_TEMPLATE_BYTES:
        raise FileTemplateError(_('The template file is too large'))
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as error:
        raise FileTemplateError(_('The template file is not valid UTF-8')) from error


def validate_template_name(name) -> str:
    '''Return a safe file stem for a template, rejecting path-like input.'''
    if not isinstance(name, str):
        raise FileTemplateError(_('Template name must be text'))
    name = name.strip()
    if name.casefold().endswith(_TEX_SUFFIX):
        name = name[:-len(_TEX_SUFFIX)].rstrip()
    if not name:
        raise FileTemplateError(_('Template name cannot be empty'))
    if len(name) > MAX_TEMPLATE_NAME_LENGTH:
        raise FileTemplateError(_('Template name is too long'))
    if (name.startswith('.') or '/' in name or '\\' in name
            or any(ord(character) < 32 or ord(character) == 127 for character in name)):
        raise FileTemplateError(_('Template name contains unsupported characters'))
    return name


def save_file_template(directory: str, name, source: str) -> str:
    '''Write one template as ``<name>.tex`` inside the Templates directory.

    The destination is never overwritten: saving under a name that already
    exists fails, so a template the user may have edited by hand is safe.
    The return value is the absolute template path on success.
    '''
    name = validate_template_name(name)
    if not isinstance(source, str):
        raise FileTemplateError(_('Template source must be text'))
    if not source.strip():
        raise FileTemplateError(_('Template source cannot be empty'))
    try:
        encoded = source.encode('utf-8')
    except UnicodeEncodeError as error:
        raise FileTemplateError(_('Template source must be valid UTF-8 text')) from error
    if len(encoded) > MAX_TEMPLATE_BYTES:
        raise FileTemplateError(_('Template source is too large'))
    if not isinstance(directory, str) or not directory:
        raise FileTemplateError(_('The Templates folder is unavailable'))
    directory = os.path.abspath(directory)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as error:
        raise FileTemplateError(_('The Templates folder could not be created')) from error
    if not os.path.isdir(directory):
        raise FileTemplateError(_('The Templates folder is unavailable'))

    destination_path = os.path.join(directory, name + _TEX_SUFFIX)
    try:
        descriptor, temporary_path = tempfile.mkstemp(
            prefix='.new-', suffix=_TEX_SUFFIX, dir=directory)
    except OSError as error:
        raise FileTemplateError(_('The Templates folder could not be written')) from error
    try:
        # 模板是用户自己会打开编辑的普通文件，用常规权限位而不是 mkstemp 的 0600。
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, 'wb') as destination_file:
            descriptor = None
            destination_file.write(encoded)
            destination_file.flush()
            os.fsync(destination_file.fileno())
        # link() 只在目标不存在时成功，因此不会静默覆盖同名模板。
        os.link(temporary_path, destination_path)
    except FileExistsError as error:
        raise FileTemplateError(_('A template with this name already exists')) from error
    except OSError as error:
        raise FileTemplateError(_('The template could not be saved')) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
    return destination_path


def copy_file_template(source_path: str, destination_path: str) -> str:
    '''Atomically create a new .tex file from a selected user template.

    The destination is never overwritten.  Source bytes are copied verbatim so
    template encoding and line-ending conventions remain intact.  The return
    value is the absolute destination path on success.
    '''
    source_path = _validate_template_source(source_path)
    destination_path = _validate_destination(destination_path)
    if os.path.abspath(source_path) == destination_path:
        raise FileTemplateError(_('The destination must be different from the template file'))
    if os.path.exists(destination_path):
        raise FileTemplateError(_('The destination file already exists'))

    destination_directory = os.path.dirname(destination_path)
    try:
        source_mode = os.stat(source_path, follow_symlinks=False).st_mode & 0o777
    except OSError as error:
        raise FileTemplateError(_('The template file could not be read')) from error
    try:
        descriptor, temporary_path = tempfile.mkstemp(
            prefix='.new-', suffix='.tex', dir=destination_directory)
    except OSError as error:
        raise FileTemplateError(_('The destination folder could not be written')) from error

    try:
        # 模板常是团队共享文件；继承其普通访问位，比 mkstemp 默认的 0600
        # 更符合“创建新文档”的用户预期，同时不复制所有者或特殊权限位。
        os.fchmod(descriptor, source_mode)
        with os.fdopen(descriptor, 'wb') as destination_file:
            descriptor = None
            with open(source_path, 'rb') as source_file:
                _copy_bounded(source_file, destination_file)
            destination_file.flush()
            os.fsync(destination_file.fileno())
        # link() succeeds only if destination_path does not exist, so another
        # process cannot be silently overwritten between the preflight check
        # and publication of the fully written temporary file.
        os.link(temporary_path, destination_path)
    except FileExistsError as error:
        raise FileTemplateError(_('The destination file already exists')) from error
    except (OSError, FileTemplateError) as error:
        if isinstance(error, FileTemplateError):
            raise
        raise FileTemplateError(_('Could not create the document from this template')) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
    return destination_path


def _validate_template_source(source_path: str) -> str:
    if not isinstance(source_path, str) or not source_path:
        raise FileTemplateError(_('The template file is missing'))
    source_path = os.path.abspath(source_path)
    if not source_path.casefold().endswith('.tex'):
        raise FileTemplateError(_('Template files must use the .tex extension'))
    try:
        stat_result = os.stat(source_path, follow_symlinks=False)
    except FileNotFoundError as error:
        raise FileTemplateError(_('The template file is missing')) from error
    except OSError as error:
        raise FileTemplateError(_('The template file could not be read')) from error
    if not stat.S_ISREG(stat_result.st_mode) or stat_result.st_size > MAX_TEMPLATE_BYTES:
        raise FileTemplateError(_('The template file is not a supported LaTeX file'))
    return source_path


def _validate_destination(destination_path: str) -> str:
    if not isinstance(destination_path, str) or not destination_path:
        raise FileTemplateError(_('Choose a destination for the new document'))
    destination_path = os.path.abspath(destination_path)
    if not destination_path.casefold().endswith('.tex'):
        raise FileTemplateError(_('The destination file must use the .tex extension'))
    if not os.path.isdir(os.path.dirname(destination_path)):
        raise FileTemplateError(_('The destination folder does not exist'))
    return destination_path


def _copy_bounded(source_file, destination_file) -> None:
    copied = 0
    while True:
        chunk = source_file.read(_COPY_CHUNK_SIZE)
        if not chunk:
            return
        copied += len(chunk)
        if copied > MAX_TEMPLATE_BYTES:
            raise FileTemplateError(_('The template file is too large'))
        destination_file.write(chunk)


def migrate_legacy_template_store(user_data_directory: str, templates_directory: str,
                                  log=None) -> int:
    '''Export snapshots from the removed private store into the Templates folder.

    The private store kept templates in application data as UUID files behind an
    ``index.json``, which made them invisible and unshareable.  Every snapshot is
    written out as its own ``<name>.tex``; the index is then renamed to
    ``index.json.migrated`` so a second start does not duplicate the exports.
    Names that already exist get a numeric suffix instead of overwriting what the
    user may have edited by hand.  Returns the number of exported templates.
    '''
    if not isinstance(user_data_directory, str) or not user_data_directory:
        return 0
    if not isinstance(templates_directory, str) or not templates_directory:
        return 0
    store_directory = os.path.join(
        os.path.abspath(user_data_directory), LEGACY_STORE_DIRECTORY)
    index_path = os.path.join(store_directory, 'index.json')
    if not os.path.isfile(index_path):
        return 0
    try:
        with open(index_path, 'r', encoding='utf-8') as index_file:
            raw_index = json.load(index_file)
    except (OSError, json.JSONDecodeError):
        return 0
    raw_templates = raw_index.get('templates') if isinstance(raw_index, dict) else None
    if not isinstance(raw_templates, list):
        return 0

    exported = 0
    for raw_template in raw_templates:
        try:
            filename = raw_template.get('filename')
            if not isinstance(filename, str) or not _LEGACY_SNAPSHOT_FILENAME_RE.fullmatch(filename):
                continue
            with open(os.path.join(store_directory, filename), 'rb') as snapshot:
                data = snapshot.read(MAX_TEMPLATE_BYTES + 1)
            if len(data) > MAX_TEMPLATE_BYTES:
                continue
            source = data.decode('utf-8')
            name = validate_template_name(raw_template.get('name'))
            unique_name = _unique_template_name(templates_directory, name)
            save_file_template(templates_directory, unique_name, source)
            exported += 1
        except (OSError, UnicodeDecodeError, FileTemplateError) as error:
            if log is not None:
                log('template migration skipped {}: {}'.format(
                    raw_template.get('name') if isinstance(raw_template, dict) else '?', error))
            continue

    # 即使有单条失败也打上标记：重启后重试只会生成一堆 "name (2)" 副本，
    # 远不如保留旧目录作为备份、由用户自行处理。
    try:
        os.replace(index_path, index_path + '.migrated')
    except OSError as error:
        if log is not None:
            log('template migration could not mark the old store: {}'.format(error))
    return exported


def _unique_template_name(directory: str, name: str) -> str:
    candidate = name
    suffix = 2
    while os.path.exists(os.path.join(directory, candidate + _TEX_SUFFIX)):
        candidate = '{} ({})'.format(name, suffix)
        suffix += 1
    return candidate
