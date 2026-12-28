#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''Fork 外部编译模式下的主机编译协调器。

编译器、PhiTeX 常驻 session、日志解析与本地预览全部复用 NeoSetzer 原生
`document.build_system`；TeXWerk（fork 版）绝不自己启动 latexmk。

时序保证（让 TeXWerk 落盘文件与 Y.Doc 一致后再让 PhiTeX 读盘）：
1. 主线程先 flush 所有已绑定文档尚未发出的本地增量到 sidecar；
2. sidecar 处理 `flush_barrier`（stdin 顺序执行，前面命令产生的 Yjs update
   帧已全部 ws.send）并等 `ws.bufferedAmount` 排空后回 `barrier`；
3. 工作线程请求 fork `/api/host/compile` `{phase:'flush'}`（服务端同步
   `persistAll()` 把所有 Y.Text 写入原目录）再发 `{phase:'running'}` 广播
   编译中状态给浏览器；
4. 回主线程调 `build_system.start_building()`；监听 `'build_state_change'`
   到 `'idle'` 后采集 PDF/log/issues 并 POST `{phase:'done'}` 给 fork 分发。
'''

import base64
import os
import threading
import time

from gi.repository import GLib

from setzer.collab.server import api_request
from setzer.helpers import toast

LOG_READ_LIMIT = 512 * 1024


class HostBuildCoordinator(object):
    '''管理一次协作共享会话中的本机构建、去抖与网页编译请求策略。'''

    def __init__(self, session):
        self.session = session
        self.settings = session.settings
        self.busy = False
        self.flushing = False
        self.queued = False
        self._queued_auto = True
        self._queued_project_ids = []
        self.pending_requests = []

        self._gen = 1
        self._barrier_seq = 0
        self._pending_flush = None
        self._barrier_timeout = None
        self._bs = None
        self._bs_handler = None
        self._finishing = False
        self._saw_building = False
        self._build_started_at = 0.0
        self._build_main_rel = 'main.tex'
        self._build_project_id = None
        self._build_project_root = None
        self._watchdog_timeout = None
        self._auto_build_timeout = None
        self._seeded_pdf = False
        self._seeded_extra_projects = set()
        self._seeding_extra_inflight = set()
        self._recent_request_ids = {}

    # ---------- 对外入口 ----------

    def set_web_policy(self, policy, sync_remote=True):
        if policy not in ('auto', 'ask', 'deny'):
            return
        self.session.web_compile_policy = policy
        if policy != 'ask':
            self.pending_requests = []
            self.session._notify_listeners()
        if sync_remote and self.session.external_compile and self.session.base_url:
            base_url = self.session.base_url
            project_ids = [pid for pid, _d in self._shared_projects()]
            token = self.session.control_token

            def worker():
                for project_id in project_ids:
                    try:
                        api_request(base_url, project_id, 'POST', '/api/host/policy',
                                    body={'webCompile': policy}, token=token, timeout=15)
                    except Exception:
                        pass

            threading.Thread(target=worker, daemon=True).start()

    def _shared_projects(self):
        '''[(project_id, real_root_dir)]，主项目在最前；兼容未设 shared_projects 的旧测试桩。'''
        session = self.session
        pairs = []
        seen = set()
        for pid, pdir in (getattr(session, 'shared_projects', None) or []):
            if pid and pdir and pid not in seen:
                seen.add(pid)
                pairs.append((pid, os.path.realpath(os.path.expanduser(pdir))))
        primary_pid = getattr(session, 'project_id', None)
        primary_root = getattr(session, 'root_dir', None)
        if primary_pid and primary_root and primary_pid not in seen:
            pairs.insert(0, (primary_pid, os.path.realpath(primary_root)))
        return pairs

    @staticmethod
    def _rel_in_dir(root_dir, filename):
        if not root_dir or not filename:
            return None
        real = os.path.realpath(filename)
        root = os.path.realpath(root_dir)
        if real == root or not real.startswith(root.rstrip(os.sep) + os.sep):
            return None
        rel = os.path.relpath(real, root).replace(os.sep, '/')
        parts = rel.split('/')
        if not parts or parts[0] in ('.git', '.texwerk'):
            return None
        return rel

    def push_remote_policy(self):
        '''会话启动后把本地配置的策略同步给 fork 服务端。'''
        if not self.session.external_compile or not self.session.base_url:
            return
        self.set_web_policy(self.session.web_compile_policy, sync_remote=True)

    def seed_existing_pdf(self):
        '''共享建立时把 NeoSetzer 当前已有的预览 PDF 直接发布给 fork。

        这样网页端首次打开就能展示和本地一致的 PDF（走 fork 原生 compile
        广播与 PDF delta 通道），而不必先点一次编译。只在每会话首次同步后
        尝试一次，且不触发任何构建；已有在途构建时跳过。
        '''
        session = self.session
        if (self._seeded_pdf or self.busy or session._stopping
                or not session.external_compile or not session.base_url):
            return False
        found = self._find_existing_preview_pdf()
        if found is None:
            return False
        pdf_path, doc = found
        main_rel = session.rel_path_for_filename(doc.get_filename())
        if not main_rel:
            return False
        self._seeded_pdf = True
        base_url = session.base_url
        project_id = session.project_id
        token = session.control_token

        def worker():
            try:
                with open(pdf_path, 'rb') as fh:
                    pdf_bytes = fh.read()
                if not pdf_bytes.startswith(b'%PDF-'):
                    return
                pdf_b64 = base64.b64encode(pdf_bytes).decode('ascii')
            except OSError:
                return
            synctex_b64 = None
            synctex_path = self._find_synctex_file(
                pdf_path, os.path.splitext(os.path.basename(main_rel))[0], None, doc)
            if synctex_path:
                try:
                    with open(synctex_path, 'rb') as fh:
                        synctex_b64 = base64.b64encode(fh.read()).decode('ascii')
                except OSError:
                    pass
            log_text = ''
            log_path = os.path.splitext(pdf_path)[0] + '.log'
            try:
                if os.path.isfile(log_path):
                    with open(log_path, 'rb') as fh:
                        raw_log = fh.read()[-LOG_READ_LIMIT:]
                    log_text = raw_log.decode('latin1', errors='replace')
            except OSError:
                pass
            started_ms = int(time.time() * 1000)
            body = {
                'phase': 'done', 'ok': True, 'mainFile': main_rel,
                'pdfBase64': pdf_b64, 'synctexBase64': synctex_b64,
                'issues': [], 'log': log_text,
                'output': 'Showing existing PDF from NeoSetzer (no rebuild).',
                'startedAt': started_ms, 'by': 'NeoSetzer',
            }
            try:
                api_request(base_url, project_id, 'POST', '/api/host/compile',
                            body=body, token=token, timeout=30)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _find_existing_preview_pdf(self):
        '''按 NeoSetzer 预览自己的解析顺序找现有 PDF（只读，不触发构建或开文件）。'''
        ws = self.session.workspace
        candidates_docs = []
        for name in ('get_preview_target_document', 'get_magic_root_or_active_latex_document'):
            fn = getattr(ws, name, None)
            if callable(fn):
                try:
                    doc = fn() if name == 'get_preview_target_document' else None
                except Exception:
                    doc = None
                if doc is not None and doc not in candidates_docs:
                    candidates_docs.append(doc)
        active_getter = getattr(ws, 'get_active_document', None)
        if callable(active_getter):
            try:
                doc = active_getter()
            except Exception:
                doc = None
            if doc is not None and doc not in candidates_docs:
                candidates_docs.append(doc)
        root_doc = self._find_root_document()
        if root_doc is not None and root_doc not in candidates_docs:
            candidates_docs.append(root_doc)

        for doc in candidates_docs:
            filename = doc.get_filename() if hasattr(doc, 'get_filename') else None
            if not filename or self.session.rel_path_for_filename(filename) is None:
                continue
            preview = getattr(doc, 'preview', None)
            pdf_path = getattr(preview, 'pdf_filename', None)
            if not (pdf_path and self._is_nonempty_pdf(pdf_path)):
                pdf_path = self._fallback_existing_pdf_for_source(filename)
            if pdf_path and self._is_nonempty_pdf(pdf_path):
                return pdf_path, doc
        return None

    @staticmethod
    def _is_nonempty_pdf(path):
        try:
            return os.path.isfile(path) and os.path.getsize(path) > 0
        except OSError:
            return False

    @staticmethod
    def _fallback_existing_pdf_for_source(filename):
        try:
            from setzer.document.preview.preview import Preview
            found = Preview._existing_pdf_for_source(filename)
            if found:
                return found
        except Exception:
            pass
        sibling = os.path.splitext(filename)[0] + '.pdf'
        return sibling if os.path.exists(sibling) else None

    def seed_extra_projects_pdfs(self):
        '''把其余共享项目已生成的 PDF 逐个发布到各自 TeXWerk 项目，不触发编译。

        在单个后台线程中顺序上传；正在构建某项目的会话已立即把该项目标记为已播种，
        避免迟到的旧 PDF 覆盖刚编译出的新 PDF。某项目暂时没有 PDF 时不记为已播种，
        之后仍可通过补播尝试。
        '''
        session = self.session
        if (session._stopping or not session.external_compile or not session.base_url):
            return False
        primary_root = os.path.realpath(session.root_dir)
        todo = []
        for pid, pdir in self._shared_projects():
            if pid == session.project_id and pdir == primary_root:
                continue
            if pid in self._seeded_extra_projects or pid in self._seeding_extra_inflight:
                continue
            todo.append((pid, pdir))
        if not todo:
            return False
        for pid, _pdir in todo:
            self._seeding_extra_inflight.add(pid)

        def worker():
            try:
                for pid, pdir in todo:
                    if session._stopping:
                        break
                    if pid in self._seeded_extra_projects:
                        continue
                    try:
                        ok = self._seed_one_extra_project(pid, pdir)
                    except Exception:
                        ok = False
                    if ok:
                        self._seeded_extra_projects.add(pid)
            finally:
                for pid, _pdir in todo:
                    self._seeding_extra_inflight.discard(pid)

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _seed_one_extra_project(self, pid, pdir):
        found = self._find_existing_pdf_in_dir(pdir)
        if found is None:
            return False
        tex_rel, pdf_path = found
        session = self.session
        # 先设置 mainFile 再发 compile 快照，浏览器 hello / SyncTeX 与 PDF 对应同一入口。
        try:
            api_request(session.base_url, pid, 'POST', '/api/settings',
                        user_name=session.user_name, body={'mainFile': tex_rel}, timeout=10)
        except Exception:
            pass
        if pid in self._seeded_extra_projects:
            return False
        body = self._build_existing_pdf_body(pdf_path, tex_rel)
        if body is None:
            return False
        api_request(session.base_url, pid, 'POST', '/api/host/compile',
                    body=body, token=session.control_token, timeout=30)
        return True

    def _build_existing_pdf_body(self, pdf_path, main_rel):
        try:
            with open(pdf_path, 'rb') as fh:
                pdf_bytes = fh.read()
            if not pdf_bytes.startswith(b'%PDF-'):
                return None
            pdf_b64 = base64.b64encode(pdf_bytes).decode('ascii')
        except OSError:
            return None
        synctex_b64 = None
        stem = os.path.splitext(os.path.basename(main_rel))[0]
        synctex_path = self._find_synctex_file(pdf_path, stem, None, None)
        if synctex_path:
            try:
                with open(synctex_path, 'rb') as fh:
                    synctex_b64 = base64.b64encode(fh.read()).decode('ascii')
            except OSError:
                pass
        log_text = ''
        log_path = os.path.splitext(pdf_path)[0] + '.log'
        try:
            if os.path.isfile(log_path):
                with open(log_path, 'rb') as fh:
                    log_text = fh.read()[-LOG_READ_LIMIT:].decode('latin1', errors='replace')
        except OSError:
            pass
        return {
            'phase': 'done', 'ok': True, 'mainFile': main_rel,
            'pdfBase64': pdf_b64, 'synctexBase64': synctex_b64,
            'issues': [], 'log': log_text,
            'output': 'Showing existing PDF from NeoSetzer (no rebuild).',
            'startedAt': int(time.time() * 1000), 'by': 'NeoSetzer',
        }

    def _find_existing_pdf_in_dir(self, pdir):
        '''在项目目录里找可对应的 (主 tex 相对路径, 已有 PDF 绝对路径)。只读磁盘。'''
        session = self.session
        ws = session.workspace
        candidates = []  # [(tex_abs, doc_or_None)]
        seen_tex = set()

        def add_candidate(tex_abs, doc):
            if not tex_abs or tex_abs in seen_tex:
                return
            if self._rel_in_dir(pdir, tex_abs) is None:
                return
            seen_tex.add(tex_abs)
            candidates.append((tex_abs, doc))

        open_docs = list(getattr(ws, 'open_documents', None) or [])
        for doc in open_docs:
            try:
                fn = doc.get_filename() if doc is not None else None
            except Exception:
                fn = None
            if not fn or self._rel_in_dir(pdir, fn) is None:
                continue
            root_doc = None
            getter = getattr(ws, 'get_root_or_active_latex_document', None)
            if callable(getter):
                try:
                    root_doc = getter(doc)
                except Exception:
                    root_doc = None
            if root_doc is not None and root_doc is not doc:
                try:
                    add_candidate(os.path.realpath(root_doc.get_filename()), root_doc)
                except Exception:
                    pass
            add_candidate(os.path.realpath(fn), doc)

        def sort_key(item):
            tex_abs = item[0]
            base = os.path.basename(tex_abs).lower()
            return (0 if (os.path.dirname(tex_abs) == os.path.realpath(pdir)
                          and base == 'main.tex') else 1, tex_abs)

        candidates.sort(key=sort_key)
        try:
            disk_tex = sorted(
                os.path.join(pdir, name) for name in os.listdir(pdir)
                if name.lower().endswith('.tex')
                and os.path.isfile(os.path.join(pdir, name)))
        except OSError:
            disk_tex = []
        for tex_abs in sorted(disk_tex, key=lambda t: (os.path.basename(t).lower() != 'main.tex', t)):
            add_candidate(os.path.realpath(tex_abs), None)

        for tex_abs, doc in candidates:
            pdf_path = getattr(getattr(doc, 'preview', None), 'pdf_filename', None) if doc is not None else None
            if not (pdf_path and self._is_nonempty_pdf(pdf_path)):
                pdf_path = self._fallback_existing_pdf_for_source(tex_abs)
            if pdf_path and self._is_nonempty_pdf(pdf_path):
                return self._rel_in_dir(pdir, tex_abs), pdf_path
        return None

    def _project_dir_for_pid(self, project_id):
        session = self.session
        for pid, pdir in self._shared_projects():
            if pid == project_id:
                return pdir
        return session.root_dir if project_id == session.project_id else None

    def _find_extra_root_and_main(self, project_id, pdir):
        '''为非主项目找 (可构建的 root_doc, 相对该项目根目录的 mainFile)。'''
        session = self.session
        ws = session.workspace
        docs = []
        for doc in list(getattr(ws, 'open_documents', None) or []):
            try:
                fn = doc.get_filename() if doc is not None else None
            except Exception:
                fn = None
            if (fn and getattr(doc, 'build_system', None) is not None
                    and self._rel_in_dir(pdir, fn) is not None):
                docs.append(doc)
        active_getter = getattr(ws, 'get_active_document', None)
        active = None
        try:
            active = active_getter() if callable(active_getter) else None
        except Exception:
            active = None
        docs.sort(key=lambda d: (
            0 if d is active else 1,
            0 if os.path.basename(d.get_filename() or '').lower() == 'main.tex' else 1,
            d.get_filename() or ''))

        tried = set()
        for doc in docs:
            resolved_list = [doc]
            for getter_name in ('get_root_or_active_latex_document',
                                'get_magic_root_or_active_latex_document'):
                getter = getattr(ws, getter_name, None)
                if callable(getter):
                    try:
                        rd = getter(doc)
                    except Exception:
                        rd = None
                    if rd is not None:
                        resolved_list.insert(0, rd)
            for rd in resolved_list:
                if rd is None or id(rd) in tried:
                    continue
                tried.add(id(rd))
                try:
                    fn = rd.get_filename()
                except Exception:
                    fn = None
                if (fn and not getattr(rd, '_is_shutdown', False)
                        and getattr(rd, 'build_system', None) is not None):
                    main_rel = self._rel_in_dir(pdir, fn)
                    if main_rel:
                        return rd, main_rel
        return None, None

    def request_compile(self, is_auto=False, project_id=None):
        '''请求一次由 NeoSetzer 执行的原生构建（与在途构建合并去抖）。

        project_id 缺省为主项目（保持原有 sidecar flush barrier 语义）；非主项目
        不经过 sidecar barrier（它们的 Y.Doc 在 TeXWerk 服务端，不在 sidecar），
        直接请求 fork persistAll 后用该项目目录内的根文档 build_system 编译。
        '''
        session = self.session
        target_pid = project_id or session.project_id
        if session._stopping or session.state not in ('active', 'connecting'):
            return False
        if not session.external_compile:
            return False
        if self.busy or self.flushing:
            self.queued = True
            self._queued_auto = self._queued_auto and bool(is_auto)
            if target_pid and target_pid not in self._queued_project_ids:
                self._queued_project_ids.append(target_pid)
            return True

        pdir = self._project_dir_for_pid(target_pid)
        if target_pid == session.project_id:
            root_doc = self._find_root_document()
            main_rel = self._main_rel_for(root_doc)
            if root_doc is None or not main_rel:
                toast.show(_('No buildable LaTeX document found for collaboration compile.'), timeout=5)
                return False
        else:
            if not pdir:
                return False
            root_doc, main_rel = self._find_extra_root_and_main(target_pid, pdir)
            if root_doc is None or not main_rel:
                self._report_extra_unbuildable(target_pid, pdir)
                return False

        # 构建开始后，避免尚未落地的旧 PDF 播种迟到覆盖新产物。
        if target_pid != session.project_id:
            self._seeded_extra_projects.add(target_pid)
        self.flushing = True
        self._queued_auto = bool(is_auto)
        # 把本机尚未发出的 buffer 增量先发给 sidecar，保证 persistAll 落盘最新。
        if hasattr(session, 'iter_bindings'):
            bindings_to_flush = list(session.iter_bindings())
        else:
            bindings_to_flush = list(getattr(session, 'bindings', {}).values())
        for binding in bindings_to_flush:
            try:
                session.flush_document(binding.document)
            except Exception:
                pass

        pf = {
            'gen': self._gen,
            'root_doc': root_doc,
            'main_rel': main_rel,
            'project_id': target_pid,
            'project_root': pdir,
            'is_auto': bool(is_auto),
            'started_at': int(time.time() * 1000),
            'barrier_id': None,
            'flushed': False,
        }
        self._pending_flush = pf
        target_bridge = None
        if hasattr(session, 'get_project_bridge'):
            target_bridge = session.get_project_bridge(target_pid)
        elif target_pid == session.project_id:
            target_bridge = session.bridge
        if target_bridge is not None:
            self._barrier_seq += 1
            barrier_id = self._barrier_seq
            pf['barrier_id'] = barrier_id
            target_bridge.send({'cmd': 'flush_barrier', 'id': barrier_id})
            self._barrier_timeout = GLib.timeout_add(2000, self._on_barrier_timeout, barrier_id)
        elif target_pid == session.project_id:
            self.flushing = False
            self._pending_flush = None
            return False
        else:
            pf['flushed'] = True
            self._flush_and_run_on_server(pf)
        return True

    def _report_extra_unbuildable(self, target_pid, pdir):
        '''该项目未在 NeoSetzer 中打开为可编译文档：提示本机用户，并在 WebUI 日志面板说明原因（保留已显示的旧 PDF）。'''
        session = self.session
        msg = _('This shared project is not open as a buildable LaTeX document in NeoSetzer; open it on the host to compile it here.')
        toast.show(msg, timeout=6, key='collab-extra-build-unavailable')
        main_file = 'main.tex'
        server_main = (getattr(session, 'server_settings', {}) or {}).get('mainFile')
        if isinstance(server_main, str) and server_main:
            main_file = server_main
        base_url = session.base_url
        token = session.control_token
        body = {
            'phase': 'done', 'ok': False, 'mainFile': main_file,
            'issues': [{'level': 'error', 'file': '', 'line': None, 'message': msg}],
            'log': msg, 'output': msg,
            'startedAt': int(time.time() * 1000), 'by': 'NeoSetzer',
        }

        def worker():
            try:
                api_request(base_url, target_pid, 'POST', '/api/host/compile',
                            body=body, token=token, timeout=15)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def approve_requests(self):
        '''用户在弹窗或 toast 里确认处理积累的网页编译请求。'''
        project_ids = []
        for item in self.pending_requests:
            pid = item.get('project_id') or self.session.project_id
            if pid not in project_ids:
                project_ids.append(pid)
        if self.pending_requests:
            self.pending_requests = []
            self.session._notify_listeners()
        if not project_ids:
            project_ids = [self.session.project_id]
        for pid in project_ids:
            self.request_compile(is_auto=False, project_id=pid)
        return True

    def dismiss_requests(self):
        if self.pending_requests:
            self.pending_requests = []
            self.session._notify_listeners()

    def shutdown(self):
        '''会话解绑/停止时调用（主线程）：撤销定时器、断开观察器，不阻塞。'''
        self._gen += 1
        self.busy = False
        self.flushing = False
        self.queued = False
        self._queued_project_ids = []
        self._pending_flush = None
        self.pending_requests = []
        self._seeded_pdf = True
        self._recent_request_ids = {}
        if self._barrier_timeout is not None:
            GLib.Source.remove(self._barrier_timeout)
            self._barrier_timeout = None
        if self._watchdog_timeout is not None:
            GLib.Source.remove(self._watchdog_timeout)
            self._watchdog_timeout = None
        if self._auto_build_timeout is not None:
            GLib.Source.remove(self._auto_build_timeout)
            self._auto_build_timeout = None
        self._disconnect_bs()

    # ---------- 编译请求与 auto_build 触发 ----------

    def handle_server_event(self, event, project_id=None):
        etype = event.get('t')
        if etype == 'compile_request':
            self.handle_remote_compile_request(project_id or self.session.project_id, event)
        elif etype == 'host_control':
            control = event.get('control') or {}
            # 本地设置为主；服务端回显仅用于记录。
            if project_id is None or project_id == self.session.project_id:
                self.session.remote_host_control = control

    def handle_remote_compile_request(self, project_id, event):
        '''统一的网页编译请求入口（sidecar WS 或 agent_bridge 回调）。

        主项目请求可能同时经 WS 与 HTTP 回调到达，按请求 id 去重（60 秒窗口）。
        必须在 GTK 主线程调用。
        '''
        project_id = project_id or self.session.project_id
        req_id = str(event.get('id') or '')
        now = time.monotonic()
        for key, ts in list(self._recent_request_ids.items()):
            if now - ts > 60.0:
                self._recent_request_ids.pop(key, None)
        dedupe_key = '{}|{}'.format(project_id, req_id) if req_id else ''
        if dedupe_key:
            if dedupe_key in self._recent_request_ids:
                return False
            self._recent_request_ids[dedupe_key] = now

        policy = self.session.web_compile_policy
        if policy == 'deny' or self.session._stopping:
            return False
        by = str(event.get('by') or 'A collaborator')[:60]
        if policy == 'auto':
            toast.show(
                _('{name} requested a compile — building with NeoSetzer.').format(name=by),
                timeout=3, key='collab-web-compile')
            return self.request_compile(is_auto=True, project_id=project_id)
        self.pending_requests.append({
            'id': req_id,
            'by': by,
            'clean': bool(event.get('clean')),
            'project_id': project_id,
        })
        if len(self.pending_requests) > 30:
            self.pending_requests = self.pending_requests[-30:]
        self.session._notify_listeners()
        count = len(self.pending_requests)
        toast.show(
            _('{count} collaborator compile request(s) waiting for your approval.').format(count=count),
            timeout=8, key='collab-compile-approval',
            button_label=_('Compile Now'), on_button_clicked=self.approve_requests)
        return True

    def notify_document_changed(self, document):
        '''协作受管文档变动时按 NeoSetzer 自身的 auto_build 偏好排自动编译。'''
        session = self.session
        if (not session.external_compile or session._stopping
                or session.state not in ('active', 'connecting')):
            return
        if document is None or getattr(document, '_is_shutdown', False):
            return
        try:
            from setzer.settings.document_settings import DocumentSettings
            enabled = bool(DocumentSettings.get_effective_value(
                document, self.settings, 'auto_build'))
            delay = float(DocumentSettings.get_effective_value(
                document, self.settings, 'auto_build_delay') or 2.0)
        except Exception:
            enabled = bool(self.settings.get_value('preferences', 'auto_build'))
            delay = float(self.settings.get_value('preferences', 'auto_build_delay') or 2.0)
        if not enabled:
            return
        if self._auto_build_timeout is not None:
            GLib.Source.remove(self._auto_build_timeout)
            self._auto_build_timeout = None
        delay_ms = int(max(0.3, delay) * 1000)
        gen = self._gen
        auto_pid = None
        get_pid = getattr(session, 'get_project_id_for_filename', None)
        if callable(get_pid):
            auto_pid = get_pid(getattr(document, 'filename', None))
        self._auto_build_timeout = GLib.timeout_add(
            delay_ms, self._auto_build_fire, gen, auto_pid)

    def _auto_build_fire(self, gen, project_id=None):
        self._auto_build_timeout = None
        if gen == self._gen and not self.session._stopping:
            self.request_compile(is_auto=True, project_id=project_id)
        return False

    # ---------- 落盘屏障与构建启动 ----------

    def handle_bridge_message(self, msg):
        if msg.get('type') != 'barrier':
            return False
        pf = self._pending_flush
        if pf is None or pf.get('barrier_id') != msg.get('id') or pf.get('flushed'):
            return False
        pf['flushed'] = True
        if self._barrier_timeout is not None:
            GLib.Source.remove(self._barrier_timeout)
            self._barrier_timeout = None
        self._flush_and_run_on_server(pf)
        return True

    def _on_barrier_timeout(self, barrier_id):
        self._barrier_timeout = None
        pf = self._pending_flush
        if pf is not None and pf.get('barrier_id') == barrier_id and not pf.get('flushed'):
            pf['flushed'] = True
            self._flush_and_run_on_server(pf)
        return False

    def _flush_and_run_on_server(self, pf):
        session = self.session
        if session._stopping or session.server is None or not session.base_url:
            self.flushing = False
            self._pending_flush = None
            return False
        if self._pending_flush is not pf:
            self.flushing = False
            return False
        self._pending_flush = None
        base_url = session.base_url
        project_id = pf.get('project_id') or session.project_id
        token = session.control_token
        main_rel = pf['main_rel']
        label = self._compiler_label(root_doc=pf['root_doc'])

        def worker():
            try:
                api_request(base_url, project_id, 'POST', '/api/host/compile',
                            body={'phase': 'flush'}, token=token, timeout=20)
                api_request(base_url, project_id, 'POST', '/api/host/compile',
                            body={
                                'phase': 'running', 'mainFile': main_rel,
                                'startedAt': pf['started_at'], 'by': label,
                            },
                            token=token, timeout=20)
                GLib.idle_add(self._start_build_main, pf, label, None)
            except Exception as error:
                GLib.idle_add(self._start_build_main, pf, label, str(error))

        threading.Thread(target=worker, daemon=True).start()
        return False

    def _start_build_main(self, pf, label, error):
        if pf.get('gen') != self._gen or self.session._stopping:
            return False
        self.flushing = False
        if error is not None:
            toast.show(_('Shared compile prepare failed: {reason}').format(reason=error), timeout=5)
            self._after_build_finished()
            return False

        root_doc = pf['root_doc']
        if root_doc is None or getattr(root_doc, '_is_shutdown', False) or not root_doc.get_filename():
            self._after_build_finished()
            return False
        bs = getattr(root_doc, 'build_system', None)
        if bs is None:
            self._after_build_finished()
            return False

        self.busy = True
        self._finishing = False
        self._saw_building = False
        self._build_started_at = time.time()
        self._build_main_rel = pf['main_rel']
        self._build_root_doc = root_doc
        self._build_label = label
        self._build_project_id = pf.get('project_id') or self.session.project_id
        self._build_project_root = pf.get('project_root') or self.session.root_dir

        self._disconnect_bs()
        self._bs = bs
        self._bs_handler = self._on_build_state_change
        try:
            bs.connect('build_state_change', self._bs_handler)
        except Exception:
            pass

        gen = self._gen
        self._watchdog_timeout = GLib.timeout_add_seconds(600, self._on_build_watchdog, gen)
        try:
            bs.set_build_mode('build')
            bs.is_auto_build = bool(pf['is_auto'])
            bs.start_building()
        except Exception as exc:
            traceback_msg = str(exc)
            print('NeoSetzer collab build failed to start:', traceback_msg, flush=True)
            self._finish_build_async(gen)
            return False

        self._saw_building = bs.get_build_state() == 'building_in_progress'
        # 若 start_building 因故未进入构建态（未产生任何任务或同步完成），下一拍收尾。
        if not self._saw_building:
            self._finish_build_async(gen)
        return False

    def _finish_build_async(self, gen):
        bs = self._bs

        def cb():
            if gen == self._gen and self.busy and not self._finishing:
                self._finishing = True
                self._disconnect_bs()
                self._collect_and_publish(bs=bs)
            return False

        GLib.timeout_add(80, cb)

    def _on_build_state_change(self, source, parameter=None):
        if source is not self._bs or not self.busy or self._finishing:
            return
        state = parameter if isinstance(parameter, str) else source.get_build_state()
        if state == 'building_in_progress':
            self._saw_building = True
            return
        if state == 'idle' and self._saw_building:
            self._finishing = True
            bs = self._bs
            self._disconnect_bs()
            self._collect_and_publish(bs=bs)

    def _on_build_watchdog(self, gen):
        self._watchdog_timeout = None
        if gen == self._gen and self.busy and not self._finishing:
            print('NeoSetzer collab build watchdog timeout; resetting.', flush=True)
            self._finishing = True
            bs = self._bs
            self._disconnect_bs()
            self._collect_and_publish(bs=bs, force_fail=True)
        return False

    # ---------- 采集结果并发布给 fork ----------

    def _collect_and_publish(self, bs=None, force_fail=False):
        session = self.session
        gen = self._gen
        root_doc = self._build_root_doc
        main_rel = self._build_main_rel
        project_id = self._build_project_id or session.project_id
        project_root = self._build_project_root or session.root_dir
        started_ms = int(self._build_started_at * 1000)
        label = getattr(self, '_build_label', None) or 'NeoSetzer'

        issues = []
        error_count = 0
        bld = getattr(bs, 'build_log_data', None) or {}
        try:
            error_count = int(bld.get('error_count', 0) or 0)
        except (TypeError, ValueError):
            error_count = 0
        level_map = {'Error': 'error', 'Warning': 'warning', 'Badbox': 'badbox'}
        for item in (bld.get('items') or [])[:500]:
            try:
                kind, _stage, fname, line_no, desc = item[:5]
            except (TypeError, ValueError):
                continue
            level = level_map.get(kind)
            if level is None:
                continue
            try:
                line_int = int(line_no)
                if line_int <= 0:
                    line_int = None
            except (TypeError, ValueError):
                line_int = None
            rel_name = self._issue_rel_path(fname, project_root)
            issues.append({
                'level': level, 'file': rel_name, 'line': line_int,
                'message': str(desc)[:1000],
            })

        pdf_b64 = None
        synctex_b64 = None
        pdf_path = getattr(getattr(root_doc, 'preview', None), 'pdf_filename', None)
        pdf_ok = False
        # 不强制 PDF mtime 晚于本次构建开始：PhiTeX 增量缓存命中且内容未变时
        # 会直接复用上一轮 PDF 而不重写文件。只要本轮确实进入过构建、无错误
        # 且 PDF 存在非空，复用的 PDF 就是本轮的正确产物。
        if (pdf_path and os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 0
                and error_count == 0 and not force_fail and self._saw_building):
            pdf_ok = True
            try:
                with open(pdf_path, 'rb') as fh:
                    pdf_b64 = base64.b64encode(fh.read()).decode('ascii')
            except OSError:
                pdf_ok = False
                pdf_b64 = None

        if pdf_path:
            stem = os.path.splitext(os.path.basename(main_rel))[0]
            synctex_path = self._find_synctex_file(pdf_path, stem, bs, root_doc)
            if synctex_path:
                try:
                    if os.path.getsize(synctex_path) < 50 * 1024 * 1024:
                        with open(synctex_path, 'rb') as fh:
                            synctex_b64 = base64.b64encode(fh.read()).decode('ascii')
                except OSError:
                    pass

        log_text = self._read_build_log(pdf_path, bs, issues)
        ok = (not force_fail) and error_count == 0 and pdf_ok
        output = ('NeoSetzer ({label}) built in {sec:.2f}s — {errs} error(s), '
                  '{warns} warning(s)').format(
                      label=label,
                      sec=max(0.0, time.time() - self._build_started_at),
                      errs=error_count,
                      warns=int(bld.get('warning_count', 0) or 0) if bld else 0)

        base_url = session.base_url
        token = session.control_token
        body = {
            'phase': 'done', 'ok': ok, 'mainFile': main_rel,
            'pdfBase64': pdf_b64, 'synctexBase64': synctex_b64,
            'issues': issues, 'log': log_text, 'output': output,
            'startedAt': started_ms, 'by': label,
        }

        def worker():
            payload = None
            err = None
            try:
                payload = api_request(base_url, project_id, 'POST', '/api/host/compile',
                                      body=body, token=token, timeout=30)
            except Exception as error:
                err = str(error)
            GLib.idle_add(self._on_publish_done, gen, payload, err, project_id)

        threading.Thread(target=worker, daemon=True).start()

    def _on_publish_done(self, gen, payload, err, project_id=None):
        self.busy = False
        if (project_id is None or project_id == self.session.project_id) and payload and isinstance(payload.get('compile'), dict):
            self.session.compile_info = payload['compile']
        if err is not None and not self.session._stopping:
            toast.show(_('Publishing shared PDF failed: {reason}').format(reason=err), timeout=5)
        self._after_build_finished()
        return False

    def _after_build_finished(self):
        self.busy = False
        self._finishing = False
        if self._watchdog_timeout is not None:
            GLib.Source.remove(self._watchdog_timeout)
            self._watchdog_timeout = None
        self._disconnect_bs()
        self.session._notify_listeners()
        if (self.queued or self._queued_project_ids) and not self.session._stopping:
            queued_auto = self._queued_auto
            next_pid = (self._queued_project_ids.pop(0)
                        if self._queued_project_ids else self.session.project_id)
            self.queued = bool(self._queued_project_ids)
            self._queued_auto = True
            GLib.timeout_add(80, self._run_queued_once, queued_auto, next_pid)
        else:
            self.queued = False

    def _run_queued_once(self, queued_auto, project_id=None):
        if not self.session._stopping:
            self.request_compile(is_auto=queued_auto, project_id=project_id)
        return False

    # ---------- 辅助 ----------

    def _disconnect_bs(self):
        if self._bs is not None and self._bs_handler is not None:
            try:
                self._bs.disconnect('build_state_change', self._bs_handler)
            except Exception:
                pass
        self._bs = None
        self._bs_handler = None

    def _find_root_document(self):
        ws = self.session.workspace
        for name in ('get_magic_root_or_active_latex_document',
                     'get_root_or_active_latex_document', 'get_active_document'):
            fn = getattr(ws, name, None)
            if callable(fn):
                try:
                    doc = fn()
                except Exception:
                    doc = None
                if doc is not None and getattr(doc, 'build_system', None) is not None:
                    return doc
        return None

    def _main_rel_for(self, root_doc):
        if root_doc is None:
            return ''
        try:
            rel = self.session.rel_path_for_filename(root_doc.get_filename())
            if rel:
                return rel
        except Exception:
            pass
        return (self.session.server_settings.get('mainFile') or 'main.tex')

    def _compiler_label(self, root_doc=None):
        interp = 'phitex'
        try:
            bs = getattr(root_doc, 'build_system', None)
            if bs is not None and hasattr(bs, 'get_effective_interpreter'):
                text = root_doc.get_all_text() if hasattr(root_doc, 'get_all_text') else ''
                interp = bs.get_effective_interpreter(text) or interp
            else:
                interp = self.settings.get_value('preferences', 'latex_interpreter') or interp
        except Exception:
            pass
        names = {'phitex': 'PhiTeX', 'xelatex': 'XeLaTeX', 'pdflatex': 'pdfLaTeX',
                 'lualatex': 'LuaLaTeX', 'tectonic': 'Tectonic'}
        return 'NeoSetzer ({})'.format(names.get(interp, str(interp)))

    def _issue_rel_path(self, fname, project_root=None):
        text = str(fname or '')
        if os.path.isabs(text):
            if project_root:
                rel = self._rel_in_dir(project_root, text)
                if rel:
                    return rel
            rel = self.session.rel_path_for_filename(text)
            if rel:
                return rel
            return os.path.basename(text)
        return text

    def _find_synctex_file(self, pdf_path, main_stem, bs, root_doc):
        candidates = [
            os.path.splitext(pdf_path)[0] + '.synctex.gz',
        ]
        out_dir = getattr(bs, 'last_output_directory', None)
        if out_dir:
            candidates.append(os.path.join(out_dir, main_stem + '.synctex.gz'))
        doc_dir = os.path.dirname(root_doc.get_filename()) if root_doc and root_doc.get_filename() else None
        if doc_dir:
            candidates.append(os.path.join(doc_dir, main_stem + '.synctex.gz'))
        for path in candidates:
            if path and os.path.isfile(path) and os.path.getsize(path) > 0:
                return path
        return None

    def _read_build_log(self, pdf_path, bs, issues):
        candidates = []
        if pdf_path:
            candidates.append(os.path.splitext(pdf_path)[0] + '.log')
        out_dir = getattr(bs, 'last_output_directory', None)
        stem = os.path.splitext(os.path.basename(self._build_main_rel))[0]
        if out_dir:
            candidates.append(os.path.join(out_dir, stem + '.log'))
        for path in candidates:
            if path and os.path.isfile(path):
                try:
                    with open(path, 'rb') as fh:
                        fh.seek(0, os.SEEK_END)
                        size = fh.tell()
                        fh.seek(max(0, size - LOG_READ_LIMIT))
                        return fh.read().decode('latin1', errors='replace')
                except OSError:
                    pass
        if not issues:
            return ''
        lines = []
        for it in issues:
            loc = '{}:{}'.format(it['file'], it['line']) if it['line'] else it['file']
            lines.append('{}: {}: {}'.format(it['level'].upper(), loc, it['message']))
        return '\n'.join(lines)
