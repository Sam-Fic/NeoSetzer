# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''评论提示词渲染与筛选（与 TeXWerk WebUI 的 shared/comments.ts 保持一致）。

评论线程快照来自 sidecar 的 discuss 消息（码点偏移），预设来自 Y.Doc 的
``commentPrompts`` 映射。这里只做纯函数计算，不依赖 GTK，便于无显示环境测试。
'''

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


def select_comment_threads(threads, ids=None, file=None, include_all=False):
    '''显式 ids 优先（包含已解决）；否则按文件过滤，默认只取未解决线程。'''
    clean_ids = [str(item).strip() for item in (ids or []) if str(item).strip()]
    if clean_ids:
        by_id = {thread.get('id'): thread for thread in threads or []}
        selected = []
        seen = set()
        for thread_id in clean_ids:
            thread = by_id.get(thread_id)
            if thread is None:
                raise ValueError('no such comment: {id}'.format(id=thread_id))
            if thread_id not in seen:
                seen.add(thread_id)
                selected.append(thread)
        return sort_comment_threads(selected)
    selected = [thread for thread in (threads or [])
                if include_all or not thread.get('resolved')]
    if file:
        selected = [thread for thread in selected if thread.get('path') == file]
    return sort_comment_threads(selected)


def _format_stamp(ts_ms):
    try:
        return datetime.fromtimestamp(float(ts_ms or 0) / 1000.0, tz=timezone.utc).strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError, OSError, OverflowError):
        return '1970-01-01 00:00'


def thread_markdown_lines(thread):
    '''单个评论线程的 markdown 行（对应 threadMarkdownLines）。'''
    path = thread.get('path') or ''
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


def render_comment_prompt(template, project, threads):
    '''用模板渲染选中线程；模板不含 {{comments}} 时把摘要追加到末尾。'''
    ordered = sort_comment_threads(threads)
    digest = '\n\n'.join('\n'.join(thread_markdown_lines(thread)) for thread in ordered).strip()
    files = []
    for thread in ordered:
        path = str(thread.get('path') or '')
        if path not in files:
            files.append(path)
    variables = {
        'comments': digest,
        'project': str(project or ''),
        'count': str(len(ordered)),
        'ids': ', '.join(str(thread.get('id') or '') for thread in ordered),
        'files': ', '.join(files),
    }
    base = (template or '').strip() or DEFAULT_PROMPT_TEMPLATE
    if '{{comments}}' not in base:
        base = base + '\n\n{{comments}}'
    return _PLACEHOLDER_RE.sub(lambda match: variables[match.group(1)], base)
