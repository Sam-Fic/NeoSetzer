# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''评论提示词渲染与筛选（与 TeXWerk WebUI 的 shared/comments.ts 保持一致）。

评论线程快照来自 sidecar 的 discuss 消息（码点偏移），预设来自 Y.Doc 的
``commentPrompts`` 映射。这里只做纯函数计算，不依赖 GTK，便于无显示环境测试。
'''

import os
import re
from datetime import datetime, timezone

DEFAULT_PROMPT_TEMPLATE = 'Please address the following comments:\n\n{{comments}}'

_PLACEHOLDER_RE = re.compile(r'\{\{(comments|project|count|ids|files)\}\}')


def thread_sort_key(thread):
    '''与 WebUI sortThreads 同序：未解决在前，已解决按 resolvedAt 倒序。'''
    if thread.get('resolved'):
        return (1, -(thread.get('resolvedAt') or 0))
    from_cp = thread.get('from')
    return (0, thread.get('path') or '', from_cp if from_cp is not None else float('inf'))


def sort_comment_threads(threads):
    return sorted(list(threads or []), key=thread_sort_key)


def select_comment_threads(threads, ids=None, file=None, include_all=False, project_id=None):
    '''显式 ids 优先（包含已解决）；否则按文件过滤，默认只取未解决线程。

    传入 ``project_id`` 时只在对应共享项目的线程内选取（不同项目同名文件或
    相同 id 不会串选）；``ids`` 也可传 ``(project_id, id)`` 二元组消歧。
    '''
    pool = [t for t in (threads or []) if isinstance(t, dict)]
    if project_id is not None:
        pool = [t for t in pool if t.get('_project_id') == project_id]
    raw_ids = [item for item in (ids or [])
               if (str(item).strip() if not isinstance(item, (tuple, list)) else bool(item))]
    if raw_ids:
        by_key = {}
        for thread in pool:
            by_key[(thread.get('_project_id'), str(thread.get('id')))] = thread
            if project_id is None:
                by_key.setdefault(('', str(thread.get('id'))), thread)
        selected = []
        seen = set()
        for item in raw_ids:
            if isinstance(item, (tuple, list)) and len(item) == 2:
                key = (item[0], str(item[1]))
                disp = key[1]
            else:
                disp = str(item).strip()
                key = (project_id, disp) if project_id is not None else ('', disp)
            thread = by_key.get(key)
            if thread is None and project_id is None and isinstance(item, str):
                matches = [t for t in pool if str(t.get('id')) == disp]
                thread = matches[0] if matches else None
            if thread is None:
                raise ValueError('no such comment: {id}'.format(id=disp))
            tid = (thread.get('_project_id'), thread.get('id'))
            if tid not in seen:
                seen.add(tid)
                selected.append(thread)
        return sort_comment_threads(selected)
    selected = [thread for thread in pool
                if include_all or not thread.get('resolved')]
    if file:
        selected = [thread for thread in selected if thread.get('path') == file]
    return sort_comment_threads(selected)


def _format_stamp(ts_ms):
    try:
        return datetime.fromtimestamp(float(ts_ms or 0) / 1000.0, tz=timezone.utc).strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError, OSError, OverflowError):
        return '1970-01-01 00:00'


def project_label_for_pair(pid, path):
    '''与侧栏项目下拉一致的显示名：``pid`` 与 ``pid (目录名)``。'''
    pid_str = str(pid or '')
    base = os.path.basename((path or '').rstrip(os.sep)) if path else pid_str
    return base if base == pid_str else '{pid} ({base})'.format(pid=pid_str, base=base)


def threads_span_projects(threads):
    '''选中线程是否横跨多个带 ``_project_id`` 标记的共享项目。'''
    pids = {t.get('_project_id') for t in (threads or []) if isinstance(t, dict) and t.get('_project_id')}
    return len(pids) > 1


def thread_markdown_lines(thread, project_label=None):
    '''单个评论线程的 markdown 行（对应 threadMarkdownLines）。

    ``project_label`` 非空时在 ``where`` 前加 ``{label}/``，供跨项目提示词区分同名文件。
    '''
    path = thread.get('path') or ''
    if project_label:
        path = '{label}/{path}'.format(label=project_label, path=path)
    line = thread.get('line')
    where = ('{path}:{line}'.format(path=path, line=line)
             if line is not None else '{path} (commented text was deleted)'.format(path=path))
    resolved = bool(thread.get('resolved'))
    suffix = ' — resolved by {who}'.format(who=thread.get('resolvedBy') or '?') if resolved else ''
    lines = ['### [{id}] {where}{suffix}'.format(
        id=thread.get('id') or '', where=where, suffix=suffix), '']
    quote = str(thread.get('quote') or '')
    lines.extend('> {line}'.format(line=part) for part in quote.split('\n'))
    lines.append('')
    for message in thread.get('messages') or []:
        text = str(message.get('text') or '').replace('\n', '\n  ')
        lines.append('- **{author}** ({stamp}): {text}'.format(
            author=message.get('author') or '',
            stamp=_format_stamp(message.get('ts')),
            text=text))
    return lines


def render_comment_prompt(template, project, threads, project_labels=None):
    '''用模板渲染选中线程；模板不含 {{comments}} 时把摘要追加到末尾。

    单项目时输出与原行为完全一致；线程跨多个 ``_project_id`` 时按项目分组排序，
    并在线程路径与 ``{{files}}`` 前加项目标签（``project_labels`` 给出 pid→显示名），
    ``{{project}}`` 列出涉及的项目显示名。
    '''
    labels = project_labels or {}
    multi = threads_span_projects(threads)
    if multi:
        ordered = sorted(
            list(threads or []),
            key=lambda t: (str(t.get('_project_id') or ''), thread_sort_key(t)))
    else:
        ordered = sort_comment_threads(threads)

    def _label_for(thread):
        pid = str(thread.get('_project_id') or '')
        return labels.get(pid) or pid

    def _qualify_path(thread):
        path = str(thread.get('path') or '')
        return '{label}/{path}'.format(label=_label_for(thread), path=path) if multi else path

    digest = '\n\n'.join(
        '\n'.join(thread_markdown_lines(thread, project_label=_label_for(thread) if multi else None))
        for thread in ordered).strip()
    files = []
    for thread in ordered:
        path = _qualify_path(thread)
        if path not in files:
            files.append(path)
    if multi:
        project_names = []
        for thread in ordered:
            name = _label_for(thread) or str(project or '')
            if name and name not in project_names:
                project_names.append(name)
        project_display = ', '.join(project_names) or str(project or '')
    else:
        project_display = str(project or '')
    variables = {
        'comments': digest,
        'project': project_display,
        'count': str(len(ordered)),
        'ids': ', '.join(str(thread.get('id') or '') for thread in ordered),
        'files': ', '.join(files),
    }
    base = (template or '').strip() or DEFAULT_PROMPT_TEMPLATE
    if '{{comments}}' not in base:
        base = base + '\n\n{{comments}}'
    return _PLACEHOLDER_RE.sub(lambda match: variables[match.group(1)], base)
