# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Safe, local storage and autocomplete proposals for user-defined snippets.'''

from __future__ import annotations

import builtins
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import re
import tempfile
import uuid
from typing import Any

from setzer.helpers.accelerators import (
    canonicalize_accelerator, is_acceptable_shortcut, normalize_accelerator)


STORE_DIRECTORY = 'snippets'
INDEX_FILENAME = 'index.json'
STORE_VERSION = 1
MAX_NAME_LENGTH = 80
MAX_TRIGGER_LENGTH = 80
MAX_PLAIN_TRIGGER_LENGTH = 24
MAX_SHORTCUT_LENGTH = 40
MAX_BODY_BYTES = 128 * 1024
_TRIGGER_RE = re.compile(r'^\\[A-Za-z][A-Za-z0-9@]*$')
_PLAIN_TRIGGER_RE = re.compile(r'^[A-Za-z][A-Za-z0-9]*$')
_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')


def _(message: str) -> str:
    '''Translate lazily after the application installs its gettext function.'''
    return getattr(builtins, '_', lambda value: value)(message)


class SnippetStoreError(ValueError):
    '''A user-safe error raised for invalid snippet data or store failures.'''


@dataclass(frozen=True)
class UserSnippet:
    '''Validated metadata and source for one user-defined snippet.'''

    identifier: str
    name: str
    trigger: str
    body: str
    created_at: str
    updated_at: str
    shortcut: str = ''
    enabled: bool = True

    def to_dict(self) -> dict[str, str | bool]:
        return {
            'id': self.identifier,
            'name': self.name,
            'trigger': self.trigger,
            'body': self.body,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'shortcut': self.shortcut,
            'enabled': self.enabled,
        }

    def to_export_dict(self) -> dict[str, str]:
        '''Return the portable record shared with other users.

        The library index needs a local UUID and timestamps, but a shared
        snippet pack must not carry them: they are per-machine noise, they
        make diffs between two exports unreadable, and nothing reads them
        back on import.  Only the fields the importer and the editor use
        are written, and an empty shortcut is omitted instead of written
        as an empty string. Local ``enabled`` state is deliberately not exported.
        '''
        record = {
            'name': self.name,
            'trigger': self.trigger,
            'body': self.body,
        }
        if self.shortcut:
            record['shortcut'] = self.shortcut
        return record


@dataclass(frozen=True)
class SnippetImportSummary:
    '''Counts and user-facing validation errors from one bulk import.'''

    imported: int = 0
    updated: int = 0
    skipped: int = 0
    invalid: int = 0
    dropped_shortcuts: int = 0
    # (trigger, shortcut, owner)：owner 是占用该快捷键的已有片段名或应用动作
    # 标签；快捷键本身不合法时为空串。导入前的干跑预览靠它给出冲突明细。
    dropped: tuple[tuple[str, str, str], ...] = ()
    errors: tuple[str, ...] = ()


class UserSnippetStore:
    '''Persist and query user-defined LaTeX snippets in a versioned JSON file.'''

    def __init__(self, user_data_directory: str):
        if not isinstance(user_data_directory, str) or not user_data_directory:
            raise ValueError(_('A user data directory is required'))
        self.directory = os.path.join(os.path.abspath(user_data_directory), STORE_DIRECTORY)
        self.index_path = os.path.join(self.directory, INDEX_FILENAME)
        self._revision_serial = 0
        self._cached_revision = None
        self._cached_snippets: tuple[UserSnippet, ...] | None = None

    @property
    def revision(self) -> tuple[tuple[int, int, int, int, int] | None, int]:
        '''Return a file fingerprint and local invalidation serial, without reading JSON.'''
        try:
            stat = os.stat(self.index_path)
        except FileNotFoundError:
            return (None, self._revision_serial)
        except OSError as error:
            raise SnippetStoreError(_('The snippet library could not be read')) from error
        fingerprint = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return (fingerprint, self._revision_serial)

    @staticmethod
    def validate_name(name: str) -> str:
        if not isinstance(name, str):
            raise SnippetStoreError(_('Snippet name must be text'))
        name = name.strip()
        if not name:
            raise SnippetStoreError(_('Snippet name cannot be empty'))
        if len(name) > MAX_NAME_LENGTH:
            raise SnippetStoreError(_('Snippet name is too long'))
        # 名称只用于展示，从不参与路径拼接：斜杠与反斜杠必须放行，
        # 否则 VS Code 片段里 `Figure/Table`、`\frac` 这类常见描述会被整条判废。
        if any(ord(character) < 32 for character in name):
            raise SnippetStoreError(_('Snippet name contains unsupported characters'))
        return name

    @staticmethod
    def validate_trigger(trigger: str) -> str:
        if not isinstance(trigger, str):
            raise SnippetStoreError(_('Snippet trigger must be text'))
        trigger = trigger.strip()
        if _TRIGGER_RE.fullmatch(trigger):
            pass
        elif _PLAIN_TRIGGER_RE.fullmatch(trigger):
            if not 2 <= len(trigger) <= MAX_PLAIN_TRIGGER_LENGTH:
                raise SnippetStoreError(_(
                    'Plain triggers must be 2–24 letters or digits and start '
                    'with a letter'))
        else:
            raise SnippetStoreError(_(
                'Use a plain trigger starting with a letter (2–24 letters or '
                'digits), or a LaTeX command such as \\tau'))
        if len(trigger) > MAX_TRIGGER_LENGTH:
            raise SnippetStoreError(_('Snippet trigger is too long'))
        return trigger

    @staticmethod
    def validate_shortcut(shortcut: str) -> str:
        if shortcut is None:
            return ''
        if not isinstance(shortcut, str):
            raise SnippetStoreError(_('Snippet shortcut must be text'))
        shortcut = normalize_accelerator(shortcut)
        if not shortcut:
            return ''
        if any(character.isspace() or ord(character) < 32 for character in shortcut):
            raise SnippetStoreError(_('Snippet shortcut contains unsupported characters'))
        if not is_acceptable_shortcut(shortcut):
            raise SnippetStoreError(_(
                'Snippet shortcut must use Ctrl, Alt, or Super, or be a function key'))
        # 语法检查看不出 keysym 是否存在：`<Control>/`、`<Control>f2` 都能通过
        # 上面的修饰键判断，但 GTK 解析失败后就永远不会触发。存储边界再问一次
        # GTK，同时把 `<Control>S` 归一成 `<Control>s`，让冲突比较与
        # accelerator_name 的存储格式一致。无 GTK（无头单测）时保持原值。
        canonical = canonicalize_accelerator(shortcut)
        if canonical is None:
            canonical = shortcut
        if not canonical:
            raise SnippetStoreError(_(
                'Snippet shortcut is not a valid key combination'))
        if len(canonical) > MAX_SHORTCUT_LENGTH:
            raise SnippetStoreError(_('Snippet shortcut is too long'))
        if not is_acceptable_shortcut(canonical):
            raise SnippetStoreError(_(
                'Snippet shortcut must use Ctrl, Alt, or Super, or be a function key'))
        return canonical

    @staticmethod
    def validate_body(body: str) -> str:
        if not isinstance(body, str):
            raise SnippetStoreError(_('Snippet body must be text'))
        body = body.replace('\r\n', '\n').replace('\r', '\n')
        try:
            encoded = body.encode('utf-8')
        except UnicodeEncodeError as error:
            raise SnippetStoreError(_('Snippet body must be valid UTF-8 text')) from error
        if not body.strip():
            raise SnippetStoreError(_('Snippet body cannot be empty'))
        if len(encoded) > MAX_BODY_BYTES:
            raise SnippetStoreError(_('Snippet body is too large'))
        return body

    def list_snippets(self) -> list[UserSnippet]:
        revision = self.revision
        if self._cached_snippets is not None and self._cached_revision == revision:
            return list(self._cached_snippets)

        snippets = tuple(sorted(self._read_index(),
                                key=lambda snippet: (snippet.trigger.casefold(), snippet.name.casefold())))
        # A file replaced during the read must not be cached under its old revision.
        if self.revision == revision:
            self._cached_revision = revision
            self._cached_snippets = snippets
        return list(snippets)

    @staticmethod
    def validate_enabled(enabled) -> bool:
        if not isinstance(enabled, bool):
            raise SnippetStoreError(_('Snippet enabled state must be true or false'))
        return enabled

    def create(self, name: str, trigger: str, body: str, shortcut: str = '',
               enabled: bool = True) -> UserSnippet:
        name = self.validate_name(name)
        trigger = self.validate_trigger(trigger)
        body = self.validate_body(body)
        shortcut = self.validate_shortcut(shortcut)
        enabled = self.validate_enabled(enabled)
        snippets = self._read_index()
        self._validate_unique_trigger(snippets, trigger)
        self._validate_unique_shortcut(snippets, shortcut)

        timestamp = self._timestamp()
        snippet = UserSnippet(
            identifier=str(uuid.uuid4()), name=name, trigger=trigger, body=body,
            created_at=timestamp, updated_at=timestamp, shortcut=shortcut,
            enabled=enabled)
        self._write_index_atomic(snippets + [snippet])
        return snippet

    def update(self, identifier: str, name: str, trigger: str, body: str,
               shortcut: str = '', enabled: bool | None = None) -> UserSnippet:
        name = self.validate_name(name)
        trigger = self.validate_trigger(trigger)
        body = self.validate_body(body)
        shortcut = self.validate_shortcut(shortcut)
        snippets = self._read_index()
        existing = self._get_snippet(snippets, identifier)
        if enabled is None:
            enabled = existing.enabled
        enabled = self.validate_enabled(enabled)
        self._validate_unique_trigger(snippets, trigger, ignored_identifier=existing.identifier)
        self._validate_unique_shortcut(
            snippets, shortcut, ignored_identifier=existing.identifier)

        updated = UserSnippet(
            identifier=existing.identifier, name=name, trigger=trigger, body=body,
            created_at=existing.created_at, updated_at=self._timestamp(),
            shortcut=shortcut, enabled=enabled)
        self._write_index_atomic([
            updated if snippet.identifier == existing.identifier else snippet
            for snippet in snippets])
        return updated

    def set_enabled(self, identifier: str, enabled: bool) -> UserSnippet:
        enabled = self.validate_enabled(enabled)
        snippets = self._read_index()
        existing = self._get_snippet(snippets, identifier)
        updated = UserSnippet(
            identifier=existing.identifier, name=existing.name,
            trigger=existing.trigger, body=existing.body,
            created_at=existing.created_at, updated_at=self._timestamp(),
            shortcut=existing.shortcut, enabled=enabled)
        self._write_index_atomic([
            updated if snippet.identifier == existing.identifier else snippet
            for snippet in snippets])
        return updated

    def delete(self, identifier: str) -> bool:
        snippets = self._read_index()
        retained = [snippet for snippet in snippets if snippet.identifier != identifier]
        if len(retained) == len(snippets):
            return False
        self._write_index_atomic(retained)
        return True

    def import_snippets(self, entries, overwrite: bool = False,
                        reserved_shortcuts=(), dry_run: bool = False
                        ) -> SnippetImportSummary:
        '''Validate and merge imported records, writing the index only once.

        Existing triggers are matched case-sensitively and skipped by default:
        ``pi`` and ``Pi`` are distinct snippets because LaTeX distinguishes
        ``\\pi`` from ``\\Pi``.  A shortcut that collides with another snippet,
        an application shortcut, or an imported record is dropped without
        losing the snippet body, mirroring the editor's conflict policy.
        ``dry_run`` performs the same merge in memory and reports what would
        happen without touching the index, so the import preview can warn
        about dropped shortcuts before the user commits. Overwriting keeps the
        existing record's local ``enabled`` flag; newly imported records start
        enabled.
        '''
        snippets = self._read_index()
        by_trigger = {snippet.trigger: snippet for snippet in snippets}
        used_shortcuts = {
            normalize_accelerator(snippet.shortcut): snippet.name
            for snippet in snippets if snippet.shortcut}
        reserved = self._reserved_shortcut_owners(reserved_shortcuts)
        imported = updated = skipped = invalid = dropped = 0
        errors = []
        dropped_details = []
        changed = False
        timestamp = self._timestamp()

        for entry in entries:
            try:
                name = self.validate_name(entry.name)
                trigger = self.validate_trigger(entry.trigger)
                body = self.validate_body(entry.body)
            except (AttributeError, SnippetStoreError) as error:
                invalid += 1
                label = getattr(entry, 'trigger', '') or getattr(entry, 'name', '')
                if label:
                    errors.append('{}: {}'.format(label, error))
                else:
                    errors.append(str(error))
                continue

            key = trigger
            existing = by_trigger.get(key)
            if existing is not None and not overwrite:
                skipped += 1
                continue

            shortcut = ''
            if getattr(entry, 'shortcut', ''):
                try:
                    shortcut = self.validate_shortcut(entry.shortcut)
                except SnippetStoreError:
                    dropped += 1
                    # 无法解析的快捷键只能报出原始值；非字符串没有可展示形式。
                    raw = entry.shortcut if isinstance(entry.shortcut, str) else ''
                    dropped_details.append((trigger, raw, ''))
            if shortcut and shortcut in reserved:
                dropped += 1
                dropped_details.append((trigger, shortcut, reserved[shortcut]))
                shortcut = ''

            if existing is not None:
                previous_shortcut = normalize_accelerator(existing.shortcut)
                if shortcut and shortcut != previous_shortcut and \
                        shortcut in used_shortcuts:
                    dropped += 1
                    dropped_details.append(
                        (trigger, shortcut, used_shortcuts[shortcut]))
                    shortcut = ''
                record = UserSnippet(
                    identifier=existing.identifier,
                    name=name,
                    trigger=trigger,
                    body=body,
                    created_at=existing.created_at,
                    updated_at=timestamp,
                    shortcut=shortcut,
                    enabled=existing.enabled)
                for index, snippet in enumerate(snippets):
                    if snippet.identifier == existing.identifier:
                        snippets[index] = record
                        break
                by_trigger[key] = record
                used_shortcuts.pop(previous_shortcut, None)
                if shortcut:
                    used_shortcuts[shortcut] = name
                updated += 1
                changed = True
                continue

            if shortcut and shortcut in used_shortcuts:
                dropped += 1
                dropped_details.append((trigger, shortcut, used_shortcuts[shortcut]))
                shortcut = ''
            record = UserSnippet(
                identifier=str(uuid.uuid4()),
                name=name,
                trigger=trigger,
                body=body,
                created_at=timestamp,
                updated_at=timestamp,
                shortcut=shortcut)
            snippets.append(record)
            by_trigger[key] = record
            if shortcut:
                used_shortcuts[shortcut] = name
            imported += 1
            changed = True

        if changed and not dry_run:
            self._write_index_atomic(snippets)
        return SnippetImportSummary(
            imported=imported,
            updated=updated,
            skipped=skipped,
            invalid=invalid,
            dropped_shortcuts=dropped,
            dropped=tuple(dropped_details),
            errors=tuple(errors))

    @staticmethod
    def _reserved_shortcut_owners(reserved_shortcuts) -> dict[str, str]:
        '''Normalize reserved accelerators into ``{accelerator: owner label}``.

        Accepts a mapping (accelerator to the action or snippet that owns it)
        or a plain iterable of accelerators whose owner is unknown, so callers
        that can name the conflict and callers that cannot share one path.
        '''
        if isinstance(reserved_shortcuts, Mapping):
            pairs = reserved_shortcuts.items()
        else:
            pairs = ((shortcut, '') for shortcut in reserved_shortcuts)
        owners = {}
        for shortcut, owner in pairs:
            accelerator = normalize_accelerator(shortcut)
            if accelerator and accelerator not in owners:
                owners[accelerator] = owner if isinstance(owner, str) else ''
        return owners

    def proposals_for(self, current_word: str) -> list[dict[str, Any]]:
        '''Return autocomplete-compatible candidates matching a prefix.

        The prefix comparison is case-sensitive so that accepting a proposal
        inserts the command the user actually typed towards: offering ``\\Pi``
        while typing ``\\pi`` would silently insert the wrong symbol.

        Plain-word triggers are included here for manually opened completion;
        automatic completion still decides when to activate, so ordinary prose
        is not interrupted by a popup on every letter. Disabled snippets are
        skipped.
        '''
        if not isinstance(current_word, str) or not current_word:
            return []
        if not current_word.startswith('\\') and \
                not _PLAIN_TRIGGER_RE.fullmatch(current_word):
            return []
        prefix = current_word
        try:
            snippets = self.list_snippets()
        except SnippetStoreError:
            # Retry transient failures even if the file fingerprint stays unchanged.
            self._revision_serial += 1
            return []
        proposals = []
        for snippet in snippets:
            if not snippet.enabled:
                continue
            if snippet.trigger.startswith(prefix):
                proposals.append({
                    'command': snippet.trigger,
                    'description': snippet.name,
                    'dotlabels': '',
                    'insert_text': snippet.body,
                    'is_snippet': True,
                    '_preamble_only': False,
                })
        return proposals

    def _validate_unique_trigger(self, snippets: list[UserSnippet], trigger: str,
                                 ignored_identifier: str | None = None):
        # 精确比较：LaTeX 里 \pi 与 \Pi 是不同的命令，触发器不该折叠大小写。
        if any(snippet.identifier != ignored_identifier and
               snippet.trigger == trigger for snippet in snippets):
            raise SnippetStoreError(_('A snippet with this trigger already exists'))

    @staticmethod
    def _validate_unique_shortcut(snippets: list[UserSnippet], shortcut: str,
                                  ignored_identifier: str | None = None):
        if not shortcut:
            return
        target = normalize_accelerator(shortcut)
        if any(snippet.identifier != ignored_identifier and
               normalize_accelerator(snippet.shortcut) == target for snippet in snippets):
            raise SnippetStoreError(_('A snippet with this shortcut already exists'))

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    @staticmethod
    def _get_snippet(snippets: list[UserSnippet], identifier: str) -> UserSnippet:
        if not isinstance(identifier, str) or not _UUID_RE.fullmatch(identifier):
            raise SnippetStoreError(_('Snippet identifier is invalid'))
        for snippet in snippets:
            if snippet.identifier == identifier:
                return snippet
        raise SnippetStoreError(_('The selected snippet no longer exists'))

    def _read_index(self) -> list[UserSnippet]:
        try:
            with open(self.index_path, 'r', encoding='utf-8') as index_file:
                raw_index = json.load(index_file)
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError, ValueError) as error:
            # UnicodeError：文件是合法 JSON 字节但不是合法 UTF-8 时，
            # open(...).read() 在 json 之前就抛 UnicodeDecodeError。它不属于
            # OSError，漏掉会穿透到偏好页与选择器（它们只捕获
            # SnippetStoreError），表现为整页加载失败。
            raise SnippetStoreError(_('The snippet library could not be read')) from error

        if not isinstance(raw_index, dict) or raw_index.get('version') != STORE_VERSION:
            raise SnippetStoreError(_('The snippet library has an unsupported format'))
        raw_snippets = raw_index.get('snippets')
        if not isinstance(raw_snippets, list):
            raise SnippetStoreError(_('The snippet library is invalid'))

        snippets = []
        for raw_snippet in raw_snippets:
            try:
                snippets.append(self._snippet_from_dict(raw_snippet))
            except SnippetStoreError:
                # Ignore a stale or manually damaged record without losing the library.
                continue
        return snippets

    @classmethod
    def _snippet_from_dict(cls, raw_snippet: Any) -> UserSnippet:
        if not isinstance(raw_snippet, dict):
            raise SnippetStoreError(_('Snippet metadata is invalid'))
        identifier = raw_snippet.get('id')
        try:
            if str(uuid.UUID(identifier)) != identifier:
                raise ValueError
        except (ValueError, AttributeError, TypeError) as error:
            raise SnippetStoreError(_('Snippet identifier is invalid')) from error
        name = cls.validate_name(raw_snippet.get('name'))
        trigger = cls.validate_trigger(raw_snippet.get('trigger'))
        body = cls.validate_body(raw_snippet.get('body'))
        created_at = raw_snippet.get('created_at')
        updated_at = raw_snippet.get('updated_at')
        if not isinstance(created_at, str) or not isinstance(updated_at, str):
            raise SnippetStoreError(_('Snippet metadata is invalid'))
        try:
            shortcut = cls.validate_shortcut(raw_snippet.get('shortcut', ''))
        except SnippetStoreError:
            # 手改坏的快捷键不应连累整条片段；读取时降级为空。
            shortcut = ''
        enabled = raw_snippet.get('enabled', True)
        enabled = cls.validate_enabled(enabled)
        return UserSnippet(
            identifier, name, trigger, body, created_at, updated_at, shortcut,
            enabled=enabled)

    def _ensure_directory(self):
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass

    def _write_index_atomic(self, snippets: list[UserSnippet]):
        content = json.dumps({
            'version': STORE_VERSION,
            'snippets': [snippet.to_dict() for snippet in snippets],
        }, ensure_ascii=False, indent=2, sort_keys=True) + '\n'
        try:
            # 目录创建与临时文件创建都在 try 内：配置目录只读、磁盘满或
            # 路径被文件占用时，这两个调用同样抛 OSError，不能只包住写入段。
            self._ensure_directory()
            descriptor, temporary_path = tempfile.mkstemp(
                prefix='.new-', dir=self.directory, text=True)
        except OSError as error:
            raise SnippetStoreError(_('The snippet library could not be written')) from error
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output_file:
                descriptor = None
                output_file.write(content)
                output_file.flush()
                os.fsync(output_file.fileno())
            os.replace(temporary_path, self.index_path)
            self._revision_serial += 1
            self._cached_revision = None
            self._cached_snippets = None
        except OSError as error:
            raise SnippetStoreError(_('The snippet library could not be written')) from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass
