#!/usr/bin/env python3
# coding: utf-8
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''多共享项目的评论 / 聊天 / 提示词预设快照分桶与聚合（纯 Python，无 GTK 依赖）。

每个共享项目（主项目 ``channel=None`` 与 ``_extra_channels`` 中每个附加项目）
各自拥有独立的 sidecar 与 ``Y.Doc``，因此 ``discuss`` 快照按项目分桶保存在
``ProjectDiscussState`` 中，再聚合成 ``CollabSession`` 对外暴露的扁平列表：

- 聚合列表中的每个 dict 都浅拷贝并打上 ``_project_id``（所属共享项目 id），
  原始服务端返回字典不被修改；UI 与路由据此定位项目根目录与 bridge。
- 单项目时 ``chat`` 保持 sidecar 原始顺序、``comment_threads`` 保持 sidecar
  原始排序；多项目时 ``chat`` 按 ``ts`` 归并排序。
'''

import os

MAX_CHAT_PER_PROJECT = 2000


def accepts_keyword(func, name):
    '''用签名判断 callable 是否接受 ``name`` 关键字参数，避免靠 TypeError 重试导致写操作执行两次。'''
    import inspect
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return True
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    param = sig.parameters.get(name)
    return param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY)


class ProjectDiscussState(object):
    '''单个共享项目的 discuss 同步状态（基线、未读标记、原始分桶数据）。'''

    def __init__(self, project_id=None, root_dir=None):
        self.project_id = project_id
        self.root_dir = root_dir
        self.comments = []
        self.chat = []
        self.presets = []
        self.initial_loaded = False
        self.read_marker = None
        self.unread_chat = 0
        self.unread_mention = 0


def tag_project_id(item, project_id):
    '''浅拷贝 dict 并标注 ``_project_id``（若已有且相同则原样返回）。'''
    if item.get('_project_id') == project_id and '_project_id' in item:
        return item
    out = dict(item)
    out['_project_id'] = project_id
    return out


def compute_unread(chat, read_marker, my_name):
    '''相对 ``read_marker=(id, ts)`` 计算 ``(unread, mention_unread)``。'''
    idx = 0
    if read_marker is not None:
        marker_id, marker_ts = read_marker
        found_idx = None
        if marker_id:
            for i, m in enumerate(chat):
                if m.get('id') == marker_id:
                    found_idx = i
                    break
        if found_idx is not None:
            idx = found_idx + 1
        else:
            while (idx < len(chat)
                   and chat[idx].get('ts', 0) <= (marker_ts or 0)):
                idx += 1
    my_name = (my_name or '').strip().lower()
    unread = 0
    mentions = 0
    for m in chat[idx:]:
        author = (m.get('author') or '').strip().lower()
        if my_name and author == my_name:
            continue
        unread += 1
        m_mentions = [str(x).lower() for x in (m.get('mentions') or [])]
        if my_name in m_mentions or 'all' in m_mentions or 'everyone' in m_mentions:
            mentions += 1
    return unread, mentions


def apply_snapshot(state, msg, synced, my_name, root_dir=None):
    '''把一条 ``discuss`` 快照写入项目状态；返回 ``(was_loaded, state)``。

    ``synced=False``（该项目的 sidecar 尚未完成 Yjs sync step2）时不建立
    已读基线、不计未读，避免把未同步完成的空/旧快照当作已读基线。
    '''
    was_loaded = state.initial_loaded
    threads = msg.get('comments') if isinstance(msg.get('comments'), list) else []
    chat = msg.get('chat') if isinstance(msg.get('chat'), list) else []
    pid = state.project_id
    state.comments = [
        tag_project_id(t, pid) for t in threads if isinstance(t, dict)]
    state.chat = [tag_project_id(m, pid) for m in chat[-MAX_CHAT_PER_PROJECT:]
                  if isinstance(m, dict)]
    if isinstance(msg.get('promptPresets'), list):
        state.presets = [
            tag_project_id(p, pid) for p in msg['promptPresets']
            if isinstance(p, dict)]
    if root_dir is not None:
        state.root_dir = root_dir

    if not state.initial_loaded:
        if synced:
            state.initial_loaded = True
            last = state.chat[-1] if state.chat else None
            state.read_marker = (last.get('id'), last.get('ts', 0)) if last else None
            state.unread_chat = 0
            state.unread_mention = 0
    else:
        state.unread_chat, state.unread_mention = compute_unread(
            state.chat, state.read_marker, my_name)
    return was_loaded, state


def mark_state_read(state):
    last = state.chat[-1] if state.chat else None
    state.read_marker = (last.get('id'), last.get('ts', 0)) if last else None
    state.unread_chat = 0
    state.unread_mention = 0


def merge_threads(states_in_order):
    out = []
    for st in states_in_order:
        out.extend(st.comments)
    return out


def merge_chat(states_in_order):
    states = [st for st in states_in_order if st.chat]
    if not states:
        return []
    if len(states) == 1:
        # 单项目严格保持 Y.Array 顺序（不按 ts 重排同毫秒内的先后）。
        return list(states[0].chat)
    decorated = []
    for order_idx, st in enumerate(states):
        for item_idx, m in enumerate(st.chat):
            decorated.append((m.get('ts') or 0, order_idx, item_idx, m))
    decorated.sort(key=lambda row: row[:3])
    return [row[3] for row in decorated[-MAX_CHAT_PER_PROJECT:]]


def merge_presets(states_in_order):
    out = []
    seen = set()
    for st in states_in_order:
        for p in st.presets:
            key = (st.project_id, p.get('id'))
            if key in seen:
                continue
            seen.add(key)
            out.append(p)
    return out


def open_comment_count(states_in_order):
    return sum(1 for st in states_in_order for t in st.comments if not t.get('resolved'))


def message_key(item):
    return (item.get('_project_id'), item.get('id'))


def comment_message_keys(threads):
    return {
        (t.get('_project_id'), t.get('id'), m.get('id'))
        for t in threads for m in (t.get('messages') or [])
    }


# ---------- 面向 CollabSession 的模块级操作 ----------
# 单测会用 SimpleNamespace + MethodType 只绑定部分方法调用，因此这里保持
# 纯模块函数访问 session 属性，不依赖未绑定的新实例方法。

def primary_pid(session):
    return getattr(session, 'project_id', None)


def item_project_id(item, session):
    return item.get('_project_id') or primary_pid(session)


def ordered_states(session):
    '''按 (主项目, 附加项目声明顺序, 其它) 返回 ``[(pid, state), ...]``。'''
    states_map = getattr(session, '_discuss_states', None) or {}
    result = []
    seen = set()
    p_pid = primary_pid(session)
    if p_pid in states_map:
        result.append((p_pid, states_map[p_pid]))
        seen.add(p_pid)
    extras = getattr(session, '_extra_channels', None) or {}
    for pid, channel in extras.items():
        if pid in states_map and pid not in seen:
            st = states_map[pid]
            st.root_dir = channel.root_dir
            result.append((pid, st))
            seen.add(pid)
    for pid, st in states_map.items():
        if pid not in seen:
            result.append((pid, st))
    if p_pid in states_map and getattr(session, 'root_dir', None):
        states_map[p_pid].root_dir = session.root_dir
    return result


def ensure_states(session):
    states_map = getattr(session, '_discuss_states', None)
    if states_map is None:
        states_map = {}
        session._discuss_states = states_map
    p_pid = primary_pid(session)
    if p_pid not in states_map:
        st = ProjectDiscussState(
            p_pid, getattr(session, 'root_dir', None))
        # 兼容直接预置 legacy 字段的测试桩：首次创建主桶时继承已读标记与基线状态。
        st.initial_loaded = bool(getattr(session, '_chat_initial_loaded', False))
        st.read_marker = getattr(session, '_chat_read_marker', None)
        seed_chat = [m for m in (getattr(session, 'chat_messages', None) or [])
                     if isinstance(m, dict) and (m.get('_project_id') or p_pid) == p_pid]
        st.chat = [tag_project_id(m, p_pid) for m in seed_chat[-MAX_CHAT_PER_PROJECT:]]
        seed_threads = [t for t in (getattr(session, 'comment_threads', None) or [])
                        if isinstance(t, dict) and (t.get('_project_id') or p_pid) == p_pid]
        st.comments = [tag_project_id(t, p_pid) for t in seed_threads]
        states_map[p_pid] = st
    return states_map


def rebuild_aggregates(session):
    ordered = ordered_states(session)
    states = [st for _, st in ordered]
    session.comment_threads = merge_threads(states)
    session.chat_messages = merge_chat(states)
    session.comment_prompt_presets = merge_presets(states)
    session.open_comment_count = open_comment_count(states)


def project_root_dir(session, pid=None):
    pid = pid or primary_pid(session)
    if pid == primary_pid(session) or pid is None:
        return getattr(session, 'root_dir', None)
    channel = (getattr(session, '_extra_channels', None) or {}).get(pid)
    return channel.root_dir if channel is not None else None


def project_display_label(session, pid):
    pid = pid or primary_pid(session)
    root = project_root_dir(session, pid)
    if root:
        base = os.path.basename(os.path.normpath(root))
        if base:
            return base
    return str(pid or '')
