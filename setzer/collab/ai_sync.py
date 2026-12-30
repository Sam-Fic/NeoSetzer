#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''NeoSetzer AI 批注（AiAnnotations）与 TeXWerk WebUI 的双向实时同步。

通道：sidecar 直连服务端 Y.Doc 的 `aiAnnotations` / `aiAnnotationMeta` 两个顶层 map。
- Python -> sidecar（`publish_ai`）：把本机各打开文档 `ai_annotations` 模型快照
  按码点偏移写入 Y.Map（存 Y.RelativePosition，随输入伸缩），同时发布预设列表与
  AI 开关；本机删掉的键通过 `remove` 精确删除（不会误删网页刚建、尚未回执的新项）。
- sidecar -> Python（`ai_annotations` 快照）：网页端通过 `/api/ai-annotations`
  新增/编辑/删除/恢复批注后实时推回。按 `collab_key` 合并；字段冲突按同一台机器上的
  `updatedAt` 时间戳 last-writer-wins；本地 marks 始终是源码区间锚点的权威。
- `ai_command`：网页端点 Send / Send All 触发服务端写 meta command，Python 在收到
  后调用原生 `AnnotationSender.send_annotations`（保留本机信任目录确认门、Agent
  终端派发与 `sent` 标记），并把即时回执写回 `aiMeta.result` 供网页 toast 提示。

所有方法都在 GTK 主线程调用。
'''

import inspect
import os
import sys
import time
import traceback
from uuid import uuid4

from gi.repository import GLib

from setzer.ai_fix.presets import canonical_annotation_preset_reference
from setzer.helpers import path as path_helpers, toast


def _accepts_kwarg(func, name):
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

_COLLAB_META_KEYS = ('collab_key', 'collab_created', 'collab_updated', 'collab_author')


def _now_ms():
    return int(time.time() * 1000)


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class AiAnnotationSync(object):
    '''一次 CollabSession 生命周期内的 AI 批注同步器。'''

    def __init__(self, session, channel=None):
        self.session = session
        self.channel = channel   # None = 主项目；否则为 _ProjectChannel（附加共享项目）
        self.project_id = (channel.project_id if channel is not None
                           else getattr(session, 'project_id', None))
        self.root_dir = (channel.root_dir if channel is not None
                         else getattr(session, 'root_dir', None))
        self._publish_timeout = None
        self._retry_timeout = None
        self._pending_retry = {}       # key -> (entry_dict, attempts_left)
        self._published_keys = set()   # 本机上次发布到 Y.Map 的 collab_key 集合
        self._removed_pending = set()  # 已请求删除、等待 Y.Map 快照确认的键（防复活）
        self._seen_keys = set()        # 最近一次 sidecar 快照里 Y.Map 的键集合
        self._last_incoming = {}       # key -> 最新远端快照项
        self._handled_cmds = {}
        self._applying_remote = False
        self._settings_connected = False
        self._active = False
        self._model_connections = {}   # binding -> (model, callback)
        self._drop_warned = False      # 本轮「未同步」提示是否已经弹过
        self._republished_missing = set()  # 已补发过的「本机有、Y.Map 无」键集

    # ------------------------------------------------------------------ 生命周期

    def on_session_active(self):
        '''首次（或重连后）进入 active：拉取网页侧现状并安排发布本机批注。'''
        self._active = True
        # 不在重连时重置 _drop_warned：断线重连不是新的用户事件，同一批
        # 「未同步」批注不该每次重连都再弹一次 toast；新会话是新实例，仍会提示一次。
        self._republished_missing = set()
        self._ensure_settings_signal()
        bridge = self._bridge()
        if bridge is not None:
            try:
                bridge.send({'cmd': 'request_ai_annotations'})
            except Exception:
                pass
        self.schedule_publish(200)

    def shutdown(self):
        self._active = False
        for attr in ('_publish_timeout', '_retry_timeout'):
            tid = getattr(self, attr)
            if tid is not None:
                try:
                    GLib.Source.remove(tid)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._pending_retry.clear()
        self._published_keys.clear()
        self._removed_pending.clear()
        self._seen_keys.clear()
        self._last_incoming.clear()
        self._handled_cmds.clear()
        self._republished_missing.clear()
        self._drop_warned = False
        self.detach_all_models()
        if self._settings_connected:
            try:
                self.session.settings.disconnect('settings_changed', self._on_settings_changed)
            except Exception:
                pass
            self._settings_connected = False

    def _bridge(self):
        bridge = (self.channel.bridge if self.channel is not None
                  else getattr(self.session, 'bridge', None))
        if bridge is None:
            return None
        is_running = getattr(bridge, 'is_running', None)
        if callable(is_running) and not is_running():
            return None
        return bridge

    def _ensure_settings_signal(self):
        if self._settings_connected:
            return
        settings = getattr(self.session, 'settings', None)
        if settings is None or not hasattr(settings, 'connect'):
            return
        try:
            settings.connect('settings_changed', self._on_settings_changed)
            self._settings_connected = True
        except Exception:
            self._settings_connected = False

    def _on_settings_changed(self, settings, parameter):
        section, item, _value = parameter if isinstance(parameter, tuple) and len(parameter) == 3 else (None, None, None)
        if section not in (None, 'preferences'):
            return
        if item not in (None, 'ai_annotation_presets', 'ai_fix_enabled'):
            return
        self.schedule_publish(150)

    # ------------------------------------------------------------------ 本地 -> 远端

    def attach_binding(self, binding):
        '''订阅文档 AiAnnotations 模型的 Observable 通知（解绑时手动断开）。'''
        model = getattr(binding.document, 'ai_annotations', None)
        if model is None or binding in self._model_connections:
            return
        cb = self._on_model_changed
        model.connect('annotations_changed', cb)
        self._model_connections[binding] = (model, cb)
        if self._active and model.get_all():
            self.schedule_publish(300)

    def detach_binding(self, binding):
        pair = self._model_connections.pop(binding, None)
        if pair is None:
            return
        try:
            pair[0].disconnect('annotations_changed', pair[1])
        except Exception:
            pass

    def detach_all_models(self):
        for binding in list(self._model_connections.keys()):
            self.detach_binding(binding)

    def on_buffer_changed(self, _binding):
        '''源码编辑改变批注的偏移/摘录：低频防抖重发快照（marks 本身已跟随移动）。'''
        if self._active:
            self.schedule_publish(700)

    def _on_model_changed(self, model, *_args):
        if self._applying_remote:
            return
        now = _now_ms()
        for a in list(model.get_all()):
            sig = self._signature(a)
            if a.get('_collab_sig') != sig:
                a['collab_updated'] = now
                a['_collab_sig'] = sig
        if self._active:
            self.schedule_publish(100)

    def schedule_publish(self, delay_ms=100):
        if not self._active:
            return
        if self._publish_timeout is not None:
            try:
                GLib.Source.remove(self._publish_timeout)
            except Exception:
                pass
        self._publish_timeout = GLib.timeout_add(int(delay_ms), self._flush_publish_idle)

    def _flush_publish_idle(self):
        self._publish_timeout = None
        self.flush_publish()
        return False

    def _signature(self, a):
        return (str(a.get('comment') or ''), a.get('preset') or None, bool(a.get('sent')))

    def _presets_setting(self):
        try:
            return self.session.settings.get_value('preferences', 'ai_annotation_presets') or []
        except Exception:
            return []

    def _ai_enabled(self):
        try:
            return bool(self.session.settings.get_value('preferences', 'ai_fix_enabled'))
        except Exception:
            return False

    def _canonical_preset(self, reference):
        if not reference:
            return None
        try:
            return canonical_annotation_preset_reference(
                self._presets_setting(), str(reference))
        except Exception:
            return None

    def _preset_payload(self):
        out = []
        for p in self._presets_setting():
            if not isinstance(p, dict):
                continue
            ref = p.get('id') or p.get('name')
            name = p.get('name') or ref
            if ref and name:
                out.append({'id': str(ref), 'name': str(name), 'readOnly': bool(p.get('read_only'))})
        return out

    def _open_documents(self):
        return list(getattr(self.session.workspace, 'open_documents', []) or [])

    def _rel_for_path(self, filename):
        '''按本同步器所属项目的根目录换算相对路径（不在该项目内返回 None）。'''
        if not filename:
            return None
        if self.channel is None:
            return self.session.rel_path_for_filename(filename)
        root = os.path.realpath(self.channel.root_dir)
        real = os.path.realpath(filename)
        if real == root or not real.startswith(root.rstrip(os.sep) + os.sep):
            return None
        rel = os.path.relpath(real, root).replace(os.sep, '/')
        parts = rel.split('/')
        if (any(p in ('', '.', '..') for p in parts) or parts[0] in ('.git', '.texwerk')
                or parts[-1].startswith('.texwerk-tmp-')):
            return None
        return rel

    def _owns_document(self, document):
        try:
            return self._rel_for_path(document.get_filename()) is not None
        except Exception:
            return False

    def _in_foreign_extra_project(self, filename):
        '''该文件属于其它附加共享项目（主同步器不应代发，也不该报 not-in-project）。'''
        if self.channel is not None or not filename:
            return False
        real = os.path.realpath(filename)
        for channel in list((getattr(self.session, '_extra_channels', None) or {}).values()):
            root = os.path.realpath(channel.root_dir)
            if real != root and real.startswith(root.rstrip(os.sep) + os.sep):
                return True
        return False

    def _publish_documents(self):
        if self.channel is not None:
            return [d for d in self._open_documents() if self._owns_document(d)]
        return [d for d in self._open_documents()
                if not self._in_foreign_extra_project(d.get_filename())]

    def _iter_local(self):
        for document in self._open_documents():
            if self._in_foreign_extra_project(document.get_filename()):
                continue
            if not self._owns_document(document):
                continue
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            for a in list(model.get_all()):
                yield document, model, a

    def _local_by_key(self):
        out = {}
        for doc, model, a in self._iter_local():
            key = a.get('collab_key')
            if key:
                out[str(key)] = (doc, model, a)
        return out

    def flush_publish(self):
        if not self._active:
            return
        bridge = self._bridge()
        if bridge is None:
            return
        items = []
        current_keys = set()
        dropped = {}        # 丢弃原因 -> 条数
        drop_details = []   # 供 stderr 定位到具体批注（只打前几条）
        now = _now_ms()

        def drop(reason, annotation=None, filename=None):
            dropped[reason] = dropped.get(reason, 0) + 1
            if len(drop_details) < 20:
                drop_details.append('{} #{}: {}'.format(
                    os.path.basename(filename) if filename else '<unsaved>',
                    annotation.get('id') if annotation else '-', reason))

        for document in self._publish_documents():
            filename = document.get_filename()
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            local_annotations = list(model.get_all())
            rel = self._rel_for_path(filename)
            if not rel:
                # 不在共享工程内的文件本就不该同步；但必须留痕，否则用户会
                # 以为批注已经发布到网页端。
                for a in local_annotations:
                    drop('not-in-project', a, filename)
                continue
            for a in local_annotations:
                try:
                    iters = model.get_iters(a)
                    if iters is None or iters[0].equal(iters[1]):
                        drop('empty-range', a, filename)
                        continue
                    key = a.get('collab_key')
                    if not key or key in current_keys:
                        key = uuid4().hex[:12]
                        a['collab_key'] = key
                    created = _safe_int(a.get('collab_created'), now) or now
                    a['collab_created'] = created
                    updated = _safe_int(a.get('collab_updated'), created) or created
                    a['collab_updated'] = updated
                    a['_collab_sig'] = self._signature(a)
                    author = a.get('collab_author')
                    if not author:
                        author = getattr(self.session, 'user_name', '') or 'NeoSetzer'
                        a['collab_author'] = author
                    items.append({
                        'id': key,
                        'path': rel,
                        'from': int(iters[0].get_offset()),
                        'to': int(iters[1].get_offset()),
                        'number': int(model.get_number(a)),
                        'quote': model.get_text(a) or '',
                        'comment': str(a.get('comment') or ''),
                        'preset': a.get('preset') or None,
                        'sent': bool(a.get('sent')),
                        'author': str(author),
                        'createdAt': created,
                        'updatedAt': updated,
                    })
                    current_keys.add(key)
                except Exception:
                    drop('error', a, filename)
                    traceback.print_exc()
        remove = sorted(self._published_keys - current_keys)
        self._removed_pending.update(remove)
        self._removed_pending.difference_update(current_keys)
        self._published_keys = set(current_keys)
        try:
            bridge.send({
                'cmd': 'publish_ai',
                'items': items,
                'remove': remove,
                'presets': self._preset_payload(),
                'aiEnabled': self._ai_enabled(),
            })
        except Exception:
            traceback.print_exc()
        if dropped:
            self._report_publish_drops(dropped, drop_details)
        else:
            # 这轮没有任何丢弃：下次真的丢时再提示一次。
            self._drop_warned = False

    _PROJECT_DROP_REASONS = ('not-in-project', 'not-attached')

    def _report_publish_drops(self, reasons, details=()):
        '''本机批注没能写入 Y.Map：stderr 留痕，并在一次「丢弃潮」里只提示一次。

        「丢弃」本身不改：不在共享工程内的文件、失效区间确实不该同步，
        但静默会让用户以为批注已经发布到网页端。
        '''
        if not reasons:
            return
        total = sum(reasons.values())
        summary = ', '.join('{}={}'.format(reason, count)
                            for reason, count in sorted(reasons.items()))
        sys.stderr.write(
            '[collab ai] publish skipped {} annotation(s): {}\n'.format(total, summary))
        for line in details:
            sys.stderr.write('[collab ai]   {}\n'.format(line))
        if self._drop_warned:
            return
        self._drop_warned = True
        if all(reason in self._PROJECT_DROP_REASONS for reason in reasons):
            message = _(
                '{count} AI annotation(s) are in files that are not shared with '
                'collaborators, so they stay local.').format(count=total)
        else:
            message = _(
                '{count} AI annotation(s) could not be synced to the web page: '
                'the commented text is empty or no longer exists.').format(count=total)
        try:
            toast.show(message, timeout=6)
        except Exception:
            pass

    def on_publish_skipped(self, msg):
        '''sidecar 收到了 publish_ai 却写不进 Y.Map（文件不在 Y.Doc 里 / 区间塌陷）。'''
        entries = [e for e in (msg.get('items') or []) if isinstance(e, dict)]
        if not entries:
            return
        reasons = {}
        details = []
        for entry in entries:
            reason = str(entry.get('reason') or 'unknown')
            reasons[reason] = reasons.get(reason, 0) + 1
            details.append('{} #{}: {}'.format(
                entry.get('path') or '?', entry.get('id') or '-', reason))
        self._report_publish_drops(reasons, details)

    def _reconcile_missing_keys(self):
        '''本机有、Y.Map 快照里没有的键：补发一次（重连或发布被丢后自愈）。

        只在键集变化时补发；补发内容与上次相同，sidecar 不会重写 Y.Map，
        也就不会再触发快照，publish <-> snapshot 不会来回打转。
        '''
        if not self._active:
            return
        missing = set(self._local_by_key()) - self._seen_keys - self._removed_pending
        if not missing:
            self._republished_missing = set()
            return
        if missing == self._republished_missing:
            return
        self._republished_missing = set(missing)
        self.schedule_publish(400)

    # ------------------------------------------------------------------ 远端 -> 本地

    def on_annotations_snapshot(self, msg):
        if not self._active or getattr(self.session, '_stopping', False):
            return
        raw_list = msg.get('annotations')
        incoming = {}
        if isinstance(raw_list, list):
            for entry in raw_list:
                if isinstance(entry, dict) and entry.get('id'):
                    incoming[str(entry['id'])] = entry
        deleted_keys = self._seen_keys - set(incoming.keys())
        self._removed_pending.intersection_update(incoming.keys())
        self._seen_keys = set(incoming.keys())
        self._last_incoming = incoming

        try:
            if deleted_keys:
                for doc, model, a in list(self._iter_local()):
                    key = a.get('collab_key')
                    if key and str(key) in deleted_keys:
                        model.remove(a['id'])

            by_key = self._local_by_key()
            to_import = []
            for key, entry in incoming.items():
                local = by_key.get(key)
                if local is not None:
                    self._reconcile_existing(local, entry)
                elif key not in self._removed_pending:
                    to_import.append(entry)
            for entry in to_import:
                self._import_remote_entry(entry)
            self._schedule_retries()
        except Exception:
            traceback.print_exc()
        self._reconcile_missing_keys()

    def _reconcile_existing(self, local, entry):
        document, model, a = local
        in_comment = str(entry.get('comment') or '')
        in_preset = self._canonical_preset(entry.get('preset'))
        in_sent = bool(entry.get('sent'))
        changed = (
            str(a.get('comment') or '') != in_comment
            or (a.get('preset') or None) != in_preset
            or bool(a.get('sent')) != in_sent
        )
        if not changed:
            return
        local_upd = _safe_int(a.get('collab_updated'), 0)
        in_upd = _safe_int(entry.get('updatedAt'), 0)
        # 本机未经协作编辑过的批注 local_upd 为 0，网页修改可直接应用；
        # 其余按同机时钟 last-writer-wins。
        if local_upd and in_upd < local_upd:
            return
        self._applying_remote = True
        try:
            if str(a.get('comment') or '') != in_comment or (a.get('preset') or None) != in_preset:
                model.update(a['id'], comment=in_comment, preset=in_preset)
            if bool(a.get('sent')) != in_sent:
                model.mark_sent(a['id'], in_sent)
        finally:
            self._applying_remote = False
        a['collab_updated'] = in_upd or local_upd
        a['_collab_sig'] = self._signature(a)

    def _find_open_document(self, rel):
        for document in self._open_documents():
            try:
                if self._rel_for_path(document.get_filename()) == rel:
                    return document
            except Exception:
                continue
        return None

    def _valid_rel(self, rel):
        if not rel or rel.startswith('/') or '\\' in rel:
            return None
        parts = rel.split('/')
        if any(p in ('', '.', '..') for p in parts) or parts[0] in ('.git', '.texwerk'):
            return None
        root = os.path.realpath(self.root_dir)
        abs_path = os.path.realpath(os.path.join(root, rel))
        if abs_path != root and not abs_path.startswith(root.rstrip(os.sep) + os.sep):
            return None
        return rel if self._rel_for_path(abs_path) == rel else None

    def _import_remote_entry(self, entry, attempts_left=15):
        key = str(entry.get('id') or '')
        if not key:
            return None
        if self._local_by_key().get(key) is not None:
            return self._local_by_key()[key][2]
        rel = self._valid_rel(str(entry.get('path') or ''))
        if not rel:
            return None
        if entry.get('from') is None or entry.get('to') is None:
            return None  # 文本已被删空：保留网页端记录，不在本机创建空区间批注
        from_cp = _safe_int(entry.get('from'), -1)
        to_cp = _safe_int(entry.get('to'), -1)
        if to_cp <= from_cp or from_cp < 0:
            return None

        document = self._find_open_document(rel)
        if document is None:
            abs_path = os.path.join(self.root_dir, rel)
            if not os.path.isfile(abs_path):
                return None
            opener = getattr(self.session.workspace, 'open_document_by_filename', None)
            if callable(opener):
                try:
                    document = opener(abs_path)
                except Exception:
                    document = None
            if document is None:
                document = self._find_open_document(rel)
        if document is None:
            return None
        model = getattr(document, 'ai_annotations', None)
        if model is None:
            return None

        buffer_end = document.source_buffer.get_end_iter().get_offset()
        if getattr(document, '_loading_from_disk', False) or to_cp > buffer_end:
            # 懒加载文档内容未就绪：稍后重试（不阻塞主线程）。
            if attempts_left > 0:
                self._pending_retry[key] = (entry, attempts_left - 1)
                self._schedule_retries()
            return None

        self._applying_remote = True
        try:
            created_ann = model.add_at_range(
                from_cp, to_cp,
                comment=str(entry.get('comment') or ''),
                preset=self._canonical_preset(entry.get('preset')),
                collab_key=key)
        finally:
            self._applying_remote = False
        if created_ann is not None:
            if bool(entry.get('sent')):
                model.mark_sent(created_ann['id'], True)
            now = _now_ms()
            created_ms = _safe_int(entry.get('createdAt'), now) or now
            created_ann['collab_created'] = created_ms
            created_ann['collab_updated'] = _safe_int(entry.get('updatedAt'), created_ms) or created_ms
            created_ann['collab_author'] = str(entry.get('author') or 'Collaborator')
            created_ann['_collab_sig'] = self._signature(created_ann)
        return created_ann

    def _schedule_retries(self):
        if not self._pending_retry or self._retry_timeout is not None or not self._active:
            return
        self._retry_timeout = GLib.timeout_add(350, self._retry_imports_idle)

    def _retry_imports_idle(self):
        self._retry_timeout = None
        pending = self._pending_retry
        self._pending_retry = {}
        by_key = self._local_by_key()
        for key, (entry, left) in list(pending.items()):
            if key in by_key or key not in self._last_incoming:
                continue
            if left <= 0 or key in self._removed_pending:
                continue
            # 若内容仍未就绪，_import_remote_entry 会用 left-1 重新登记并调度重试。
            self._import_remote_entry(self._last_incoming[key], attempts_left=left)
        return False

    # ------------------------------------------------------------------ Send 指令

    def on_command(self, msg):
        if not self._active or getattr(self.session, '_stopping', False):
            return
        cid = str(msg.get('cid') or '')
        if cid and cid in self._handled_cmds:
            return
        if cid:
            self._handled_cmds[cid] = True
            while len(self._handled_cmds) > 200:
                self._handled_cmds.pop(next(iter(self._handled_cmds)))

        action = str(msg.get('action') or '')
        ids = [str(x) for x in (msg.get('ids') or []) if x]
        bridge = self._bridge()
        if bridge is None:
            return

        if not self._ai_enabled():
            message = _('AI agent is disabled in NeoSetzer (Preferences → General → AI Settings).')
            self._send_result(cid, False, message)
            try:
                toast.show(message, timeout=5)
            except Exception:
                pass
            return

        # 立即导入网页刚提交、可能还在同步途中的批注，保证「新建后马上 Send」不丢单。
        try:
            local_keys = set(self._local_by_key().keys())
            for key, entry in list(self._last_incoming.items()):
                if key not in local_keys and entry.get('sent') is False:
                    self._import_remote_entry(entry)
        except Exception:
            pass

        by_key = self._local_by_key()
        if action == 'send_all':
            getter = getattr(self.session.workspace, 'get_annotation_entries', None)
            if callable(getter):
                # 只发本项目文档的批注：网页端按 ?project= 隔离，不能把别的共享项目一起发走。
                entries = [(d, a) for d, a in getter()
                           if not a.get('sent') and self._owns_document(d)
                           and not self._in_foreign_extra_project(d.get_filename())]
            else:
                entries = [(d, a) for d, m, a in self._iter_local() if not a.get('sent')]
        elif action == 'send':
            entries = []
            for key in ids:
                local = by_key.get(key)
                if local is not None:
                    pair = (local[0], local[2])
                    if pair not in entries:
                        entries.append(pair)
        else:
            return

        if not entries:
            self._send_result(cid, False, _('No pending AI annotations to send.'))
            return

        try:
            sender = self.session.workspace.get_annotation_sender()
        except Exception as exc:
            self._send_result(cid, False, str(exc))
            return

        first_doc = entries[0][0]
        trusted = self._is_trusted(sender, first_doc)
        state = {'reported': False}

        def report_sent():
            if state['reported']:
                return
            state['reported'] = True
            self._send_result(
                cid, True,
                _('Sent {count} AI annotation(s) to the agent from NeoSetzer.').format(count=len(entries)))
            self.schedule_publish(500)

        try:
            sender.send_annotations(entries, on_sent=report_sent)
        except Exception as exc:
            self._send_result(cid, False, _('Failed to dispatch AI annotations: {reason}').format(reason=str(exc))[:300])
            return

        if not state['reported'] and not trusted:
            self._send_result(
                cid, True,
                _('Confirm the AI prompt dialog in NeoSetzer to send {count} annotation(s).').format(count=len(entries)))

    def send_local_annotations(self, entries, on_sent=None, all_done=None):
        '''派发宿主本地创建的 AI 批注（评论提示词「Send to AI」）；返回 (ok, message)。

        ``all_done`` 非空时在全部批次成功投递后才触发（兼容不支持该参数的 sender）。'''
        if not self._active or getattr(self.session, '_stopping', False):
            return False, _('Live collaboration is not active.')
        if not entries:
            return False, _('No pending AI annotations to send.')
        if not self._ai_enabled():
            return False, _('AI agent is disabled in NeoSetzer (Preferences → General → AI Settings).')
        try:
            sender = self.session.workspace.get_annotation_sender()
        except Exception as exc:
            return False, str(exc)

        state = {'reported': False}

        def report_sent():
            if state['reported']:
                return
            state['reported'] = True
            self.schedule_publish(500)
            if on_sent is not None:
                try:
                    on_sent()
                except Exception:
                    pass

        try:
            if all_done is not None and _accepts_kwarg(sender.send_annotations, 'all_done'):
                state_all = {'done': False}

                def report_all():
                    if state_all['done']:
                        return
                    state_all['done'] = True
                    self.schedule_publish(500)
                    all_done()

                sender.send_annotations(entries, on_sent=report_sent, all_done=report_all)
            elif all_done is not None:
                # 不支持 all_done 的旧式 sender：退化为首批投递回调里触发一次 all_done。
                base_done = {'fired': False}

                def legacy_all_done():
                    if base_done['fired']:
                        return
                    base_done['fired'] = True
                    self.schedule_publish(500)
                    all_done()

                sender.send_annotations(entries, on_sent=legacy_all_done)
            else:
                sender.send_annotations(entries, on_sent=report_sent)
        except Exception as exc:
            return False, _('Failed to dispatch AI annotations: {reason}').format(reason=str(exc))[:300]

        if not state['reported']:
            first_doc = entries[0][0]
            if not self._is_trusted(sender, first_doc):
                return True, _('Confirm the AI prompt dialog in NeoSetzer to send {count} annotation(s).').format(count=len(entries))
        return True, ''

    def _is_trusted(self, sender, document):
        try:
            settings = self.session.settings
            cwd = document.get_dirname()
            if not cwd:
                return False
            trust_root = cwd
            resolver = getattr(self.session.workspace, 'get_trust_project_dir', None)
            if callable(resolver):
                resolved = resolver(document, build_document=getattr(getattr(self.session.workspace, 'build_log', None), 'document', None))
                if isinstance(resolved, str) and resolved:
                    trust_root = resolved
            trusted = settings.get_value('preferences', 'ai_fix_annotation_trusted_dirs') or []
            return bool(path_helpers.is_location_trusted(trusted, cwd, trust_root))
        except Exception:
            return False

    def _send_result(self, cid, ok, message):
        bridge = self._bridge()
        if bridge is None:
            return
        try:
            bridge.send({'cmd': 'ai_result', 'cid': cid or uuid4().hex[:8], 'ok': bool(ok), 'message': str(message)})
        except Exception:
            pass
