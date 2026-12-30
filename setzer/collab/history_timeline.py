#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""协作历史时间线的纯数据整理（与 GTK 无关，可无显示环境单测）。

与 TeXWerk Web 端 ``historyView.ts`` 的分组语义保持一致：
- 相邻编辑间隔小于 10 分钟视为一段工作（group），否则另起一组；
- 标签（label）总是落在它包含的改动上方、下一组改动之下；
- 时间线按新到旧排列（labels 在最前兜底）。
"""

import os

GROUP_GAP_MS = 10 * 60_000


def build_timeline(entries, labels):
    """把 /api/history 的 entries 与 labels 整理为 [{kind, ...}, ...]。"""
    entries = list(entries or [])
    labels = list(labels or [])
    groups = []
    current = None
    label_ids = [
        label.get('historyId') for label in labels
        if label.get('historyId') is not None]
    for entry in entries:
        entry_id = entry.get('id') or 0
        ts = entry.get('ts') or 0
        label_between = (
            current is not None
            and any(current['last'].get('id', 0) <= lid < entry_id
                    for lid in label_ids))
        if (current is not None and not label_between
                and ts - (current['last'].get('ts') or 0) < GROUP_GAP_MS):
            current['entries'].append(entry)
            current['last'] = entry
        else:
            current = {
                'kind': 'group', 'first': entry, 'last': entry,
                'entries': [entry], 'authors': [], 'files': []}
            groups.append(current)
    for group in groups:
        group['authors'] = list(dict.fromkeys(
            author for item in group['entries']
            for author in (item.get('authors') or [])))
        group['files'] = list(dict.fromkeys(
            item.get('path') or '' for item in group['entries']))

    items = []
    remaining = list(labels)
    for group in reversed(groups):
        last_id = group['last'].get('id') or 0
        last_ts = group['last'].get('ts') or 0
        above = [
            label for label in remaining
            if (label.get('historyId') >= last_id
                if label.get('historyId') is not None
                else (label.get('ts') or 0) >= last_ts)]
        for label in above:
            items.append({'kind': 'label', 'label': label})
            remaining.remove(label)
        items.append(group)
    for label in remaining:
        items.append({'kind': 'label', 'label': label})
    return items


def format_time_range(first_ms, last_ms):
    """时间范围短文案（本地 HH:MM 或 MM-DD HH:MM）。"""
    import time
    def fmt(ms, include_day=False):
        tm = time.localtime((ms or 0) / 1000)
        return time.strftime('%m-%d %H:%M' if include_day else '%H:%M', tm)
    if not last_ms:
        return ''
    day = (time.strftime('%Y-%m-%d', time.localtime((first_ms or 0) / 1000))
           != time.strftime('%Y-%m-%d', time.localtime((last_ms or 0) / 1000)))
    first = fmt(first_ms, day)
    last = fmt(last_ms, day)
    return first if first == last else '{} – {}'.format(first, last)


def entry_before(entries, path, entry_id):
    """The history entry for ``path`` in effect just before ``entry_id`` (exclusive)."""
    found = None
    for item in entries or []:
        if (item.get('id') or 0) >= entry_id:
            break
        if item.get('path') == path:
            found = item
    return found


def group_file_versions(entries, group, path):
    """Return ``(before, last_in_group, operation, file_hash_or_None)`` for a group file.

    与 Web ``historyView.ts`` 一致：同一组内先建后删的文件展示其最后非删除内容，
    恢复已删文件时 hash 传 None（恢复为删除）。
    """
    group_entries = list((group or {}).get('entries') or [])
    group_first_id = ((group or {}).get('first') or {}).get('id') or 0
    before = entry_before(entries, path, group_first_id)
    matching = [e for e in group_entries if e.get('path') == path]
    last = matching[-1] if matching else {}
    added = (before is None or before.get('op') == 'delete')
    if last.get('op') == 'delete' and added and len(matching) > 1:
        non_deleted = [e for e in matching if e.get('op') != 'delete']
        if non_deleted:
            last = non_deleted[-1]
            return before, last, 'add+delete', None
    if last.get('op') == 'delete':
        op = 'add+delete' if added else 'delete'
        return before, last, op, None
    return before, last, ('add' if added else 'edit'), last.get('hash')


def label_virtual_group(entries, labels, label):
    """为一个标签计算「自上一标签（或起点）以来到本标签为止」的虚拟改动分组。

    TeXWerk 的 label 是 Git 提交，而 ``/api/history`` 的每个标签带有 ``historyId``
    （打标签时的历史序号）。取本标签 ``historyId`` 与前一个标签 ``historyId`` 之间
    的 entries 聚合文件改动，配合 ``group_file_versions`` 的 ``entry_before``
    语义即可算出相对上一标签的文件差异，无需服务端新增 git diff 接口。
    缺少 ``historyId`` 时返回 None（详情页只显示标签说明）。
    """
    lid = (label or {}).get('historyId')
    if lid is None:
        return None
    prev_ids = [
        l.get('historyId') for l in (labels or [])
        if l.get('historyId') is not None and l.get('historyId') < lid]
    lower_id = max(prev_ids) if prev_ids else 0
    range_entries = [
        e for e in (entries or [])
        if lower_id < (e.get('id') or 0) <= lid]
    files = list(dict.fromkeys(e.get('path') or '' for e in range_entries))
    return {
        'kind': 'label-range',
        'first': {
            'id': lower_id + 1,
            'ts': range_entries[0].get('ts') if range_entries else (label.get('ts') or 0),
        },
        'last': {
            'id': lid,
            'ts': range_entries[-1].get('ts') if range_entries else (label.get('ts') or 0),
        },
        'entries': range_entries,
        'files': files,
        'authors': list(dict.fromkeys(
            a for item in range_entries for a in (item.get('authors') or []))),
    }


def default_file_index(files):
    """Diff 窗口默认打开的文件下标：``main.tex`` > 第一个 ``.tex`` > 0。

    分组里的 ``files`` 按 entry 首现顺序排列，构建产物（``.aux`` 等）常常
    先出现；默认打开第一个文件会落到 ``main.aux``，所以这里单独挑出用户
    真正想看的源文件。列表为空时回退到 0。
    """
    paths = [str(path or '') for path in (files or [])]
    for index, path in enumerate(paths):
        if os.path.basename(path).lower() == 'main.tex':
            return index
    for index, path in enumerate(paths):
        if path.lower().endswith('.tex'):
            return index
    return 0


def format_time(ts_ms):
    """Local short timestamp matching Web ``formatTime`` style."""
    import time
    if not ts_ms:
        return ''
    tm = time.localtime(ts_ms / 1000.0)
    now = time.localtime()
    if (tm.tm_year, tm.tm_yday) == (now.tm_year, now.tm_yday):
        return time.strftime('today %H:%M', tm)
    return time.strftime('%Y-%m-%d %H:%M', tm)


def align_diff_rows(old_text, new_text):
    """Unified diff row list for narrow sidebars: [(kind, old_lineno, new_lineno, text)]."""
    import difflib
    old_lines = (old_text or '').splitlines()
    new_lines = (new_text or '').splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    rows = []
    old_no = 1
    new_no = 1
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            for offset in range(i2 - i1):
                rows.append(('equal', old_no, new_no, old_lines[i1 + offset]))
                old_no += 1
                new_no += 1
        elif tag == 'replace':
            for line in old_lines[i1:i2]:
                rows.append(('del', old_no, None, line))
                old_no += 1
            for line in new_lines[j1:j2]:
                rows.append(('add', None, new_no, line))
                new_no += 1
        elif tag == 'delete':
            for line in old_lines[i1:i2]:
                rows.append(('del', old_no, None, line))
                old_no += 1
        elif tag == 'insert':
            for line in new_lines[j1:j2]:
                rows.append(('add', None, new_no, line))
                new_no += 1
    return rows


def chat_mention_names(session, project_id=None):
    """Candidates for ``@`` completion: online peers + 'agent' + 'all', excluding self.

    ``project_id`` 指定时只列该共享项目的在线成员（peers 无 ``_project_id`` 标记时不过滤）。
    """
    my_name = (getattr(session, 'user_name', None) or '').strip()
    names = []
    for peer in getattr(session, 'peers', None) or []:
        if project_id and peer.get('_project_id') and peer.get('_project_id') != project_id:
            continue
        name = str(peer.get('name') or '').strip()
        if name and name != my_name and not name.endswith(' · agent') and name not in names:
            names.append(name)
    for extra in ('agent', 'all'):
        if extra not in names:
            names.append(extra)
    return names


def mention_suggestions(text, caret_offset, candidates):
    """Return ``(start, query, matches)`` for a typed ``@query`` before caret, or ``None``."""
    if text is None or caret_offset is None:
        return None
    caret_offset = max(0, min(int(caret_offset), len(text)))
    before = text[:caret_offset]
    at = before.rfind('@')
    if at < 0 or (at > 0 and not before[at - 1].isspace()):
        return None
    query = before[at + 1:]
    if '@' in query or '\n' in query:
        return None
    q_lower = query.lower()
    matches = []
    for name in candidates or []:
        lower = name.lower()
        if lower.startswith(q_lower) or any(w.startswith(q_lower) for w in lower.split()):
            matches.append(name)
    if not matches:
        return None
    return at, query, matches[:8]


def large_files_from_error(error):
    """Extract large file list when TeXWerk answers HTTP 409 for label/pull."""
    payload = getattr(error, 'payload', None)
    if isinstance(payload, dict):
        files = payload.get('largeFiles') or []
        return [str(f) for f in files]
    return []
