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
        self._watchdog_timeout = None
        self._auto_build_timeout = None
        self._seeded_pdf = False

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
            project_id = self.session.project_id
            token = self.session.control_token

            def worker():
                try:
                    api_request(base_url, project_id, 'POST', '/api/host/policy',
                                body={'webCompile': policy}, token=token, timeout=15)
                except Exception:
                    pass

            threading.Thread(target=worker, daemon=True).start()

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

    def request_compile(self, is_auto=False):
        '''请求一次由 NeoSetzer 执行的原生构建（与在途构建合并去抖）。'''
        session = self.session
        if session._stopping or session.state not in ('active', 'connecting'):
            return False
        if not session.external_compile:
            return False
        if self.busy or self.flushing:
            self.queued = True
            self._queued_auto = self._queued_auto and bool(is_auto)
            return True

        root_doc = self._find_root_document()
        main_rel = self._main_rel_for(root_doc)
        if root_doc is None or not main_rel:
            toast.show(_('No buildable LaTeX document found for collaboration compile.'), timeout=5)
            return False
        if session.bridge is None:
            return False

        self.flushing = True
        self._queued_auto = bool(is_auto)
        # 把本机尚未发出的 buffer 增量先发给 sidecar，保证 persistAll 落盘最新。
        for binding in list(session.bindings.values()):
            try:
                session.flush_document(binding.document)
            except Exception:
                pass

        self._barrier_seq += 1
        barrier_id = self._barrier_seq
        self._pending_flush = {
            'gen': self._gen,
            'root_doc': root_doc,
            'main_rel': main_rel,
            'is_auto': bool(is_auto),
            'started_at': int(time.time() * 1000),
            'barrier_id': barrier_id,
            'flushed': False,
        }
        session.bridge.send({'cmd': 'flush_barrier', 'id': barrier_id})
        self._barrier_timeout = GLib.timeout_add(2000, self._on_barrier_timeout, barrier_id)
        return True

    def approve_requests(self):
        '''用户在弹窗或 toast 里确认处理积累的网页编译请求。'''
        if self.pending_requests:
            self.pending_requests = []
            self.session._notify_listeners()
        return self.request_compile(is_auto=False)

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
        self._pending_flush = None
        self.pending_requests = []
        self._seeded_pdf = True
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

    def handle_server_event(self, event):
        etype = event.get('t')
        if etype == 'compile_request':
            policy = self.session.web_compile_policy
            if policy == 'deny' or self.session._stopping:
                return
            by = str(event.get('by') or 'A collaborator')[:60]
            if policy == 'auto':
                toast.show(
                    _('{name} requested a compile — building with NeoSetzer.').format(name=by),
                    timeout=3, key='collab-web-compile')
                self.request_compile(is_auto=True)
            else:
                self.pending_requests.append({
                    'id': str(event.get('id') or ''),
                    'by': by,
                    'clean': bool(event.get('clean')),
                })
                if len(self.pending_requests) > 30:
                    self.pending_requests = self.pending_requests[-30:]
                self.session._notify_listeners()
                count = len(self.pending_requests)
                toast.show(
                    _('{count} collaborator compile request(s) waiting for your approval.').format(count=count),
                    timeout=8, key='collab-compile-approval',
                    button_label=_('Compile Now'), on_button_clicked=self.approve_requests)
        elif etype == 'host_control':
            control = event.get('control') or {}
            # 本地设置为主；服务端回显仅用于记录。
            self.session.remote_host_control = control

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
        self._auto_build_timeout = GLib.timeout_add(delay_ms, self._auto_build_fire, gen)

    def _auto_build_fire(self, gen):
        self._auto_build_timeout = None
        if gen == self._gen and not self.session._stopping:
            self.request_compile(is_auto=True)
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
        project_id = session.project_id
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
            rel_name = self._issue_rel_path(fname)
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
        project_id = session.project_id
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
            GLib.idle_add(self._on_publish_done, gen, payload, err)

        threading.Thread(target=worker, daemon=True).start()

    def _on_publish_done(self, gen, payload, err):
        self.busy = False
        if payload and isinstance(payload.get('compile'), dict):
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
        if self.queued and not self.session._stopping:
            queued_auto = self._queued_auto
            self.queued = False
            self._queued_auto = True
            GLib.timeout_add(80, self._run_queued_once, queued_auto)

    def _run_queued_once(self, queued_auto):
        if not self.session._stopping:
            self.request_compile(is_auto=queued_auto)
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

    def _issue_rel_path(self, fname):
        text = str(fname or '')
        if os.path.isabs(text):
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
