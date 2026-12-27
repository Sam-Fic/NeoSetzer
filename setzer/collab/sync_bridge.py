#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''把 NeoSetzer 的双向精准 SyncTeX 能力借给 TeXWerk WebUI。

TeXWerk 自带的 /api/synctex/* 在 bwrap 里裸调 ``synctex`` CLI，有两个硬伤：
1. ``.synctex.gz`` 里的 ``Input:`` 是宿主机真实路径（或影子编译路径），而 bwrap
   里项目挂在 ``<ns_dir>/root/<id>``，路径比对直接把反查结果判为项目外而丢弃；
2. 只查 adopted PDF 旁边的粗 gz，拿不到影子 synctex、PhiTeX origins、行号修复、
   数学区重定向与字符级列号映射。

本模块在 NeoSetzer 宿主进程（非沙箱、真实 PATH、真实源路径）里复刻预览器的
正反查链，由 ``agent_bridge`` 回环 HTTP 暴露给 TeXWerk 服务端。所有 GTK buffer
读取与 origins WS 泵均切到 GTK 主线程短任务执行，Poppler 查询使用独立实例在
当前 worker 线程完成。
'''

import os
import threading
import unicodedata

import gi

gi.require_version('Poppler', '0.18')
from gi.repository import GLib, Poppler

from setzer.ai_fix import source_blocks
from setzer.helpers import synctex_query
from setzer.helpers.synctex_line_repair import (
    has_matchable_text, match_pdf_line, repair_line,
)

MAIN_CALL_TIMEOUT_SEC = 6.0
MAX_BATCH_ITEMS = 300

# 独立 Poppler.Document 按 (realpath, mtime_ns, size) 缓存，避免每次点击重新解析。
_POPPLER_LOCK = threading.Lock()
_POPPLER_CACHE = {}
_POPPLER_CACHE_MAX = 4

# 批量 pins / 重复正查结果缓存（键含 PDF 与活动 gz 指纹，编译后自动失效）。
_FORWARD_CACHE_LOCK = threading.Lock()
_FORWARD_CACHE = {}


def _run_on_main(func, timeout=MAIN_CALL_TIMEOUT_SEC):
    '''在 GTK 主线程执行短任务并等待返回值（带超时兜底，不死锁）。'''
    done = threading.Event()
    box = {}

    def wrapper():
        try:
            box['value'] = func()
        except Exception as error:
            box['error'] = error
        finally:
            done.set()
        return False

    GLib.idle_add(wrapper)
    if not done.wait(timeout=timeout):
        raise TimeoutError('GTK main thread sync query timed out')
    if 'error' in box:
        raise box['error']
    return box.get('value')


def _inside_dir(path, root_dir):
    if not path or not root_dir:
        return False
    try:
        root_real = os.path.realpath(root_dir)
        real = os.path.realpath(path)
    except OSError:
        return False
    return real == root_real or real.startswith(root_real + os.sep)


def _project_root_for(session, project_id):
    '''把 TeXWerk 的逻辑项目 id 映射回宿主真实项目根目录。'''
    pid = str(project_id or getattr(session, 'project_id', '') or '')
    shared = getattr(session, 'shared_projects', None) or []
    for item in shared:
        try:
            cand_id, cand_dir = item
        except (TypeError, ValueError):
            continue
        if cand_id == pid and cand_dir and os.path.isdir(cand_dir):
            return pid, os.path.realpath(os.path.expanduser(cand_dir))
    root_dir = getattr(session, 'root_dir', None)
    if pid == str(getattr(session, 'project_id', '') or '') and root_dir:
        return pid, os.path.realpath(os.path.expanduser(root_dir))
    return None, None


def _allowed_pdf_path(session, project_root, raw_pdf, pdf_rel=None):
    '''把 TeXWerk 的 adopted PDF 还原成宿主真实路径并做目录包含校验。

    bwrap 里 project.dir 是 <ns_dir>/root/<id>（bind 挂载宿主真实目录），宿主进程里
    <ns_dir>/root/<id> 只是空的挂载源目录；因此优先用项目内相对路径 pdfRelPath 拼回
    宿主真实 project_root，raw pdfPath 直传仅作兼容回退。
    '''
    if isinstance(pdf_rel, str) and pdf_rel.strip():
        rel = pdf_rel.replace('\\', '/').strip('/')
        if rel.startswith('..') or not rel.lower().endswith('.pdf'):
            return None
        candidate = os.path.realpath(os.path.join(project_root, rel))
        if _inside_dir(candidate, project_root) and os.path.isfile(candidate):
            return candidate
    if not raw_pdf or not isinstance(raw_pdf, str):
        return None
    candidate = os.path.abspath(os.path.expanduser(raw_pdf))
    if not candidate.lower().endswith('.pdf') or not os.path.isfile(candidate):
        return None
    server = getattr(session, 'server', None)
    ns_dir = getattr(server, 'ns_dir', None) if server is not None else None
    for root in (project_root, ns_dir):
        if root and _inside_dir(candidate, root):
            return os.path.realpath(candidate)
    return None


def _safe_join_project(project_root, rel_file):
    rel = str(rel_file or '').replace('\\', '/').strip('/')
    if not rel or rel.startswith('..'):
        return None
    candidate = os.path.realpath(os.path.join(project_root, rel))
    if not _inside_dir(candidate, project_root):
        return None
    rel_norm = os.path.relpath(candidate, project_root).replace(os.sep, '/')
    if rel_norm.startswith('..'):
        return None
    return candidate, rel_norm


def _doc_lines_on_main(doc):
    try:
        text = doc.get_all_text()
    except Exception:
        buf = getattr(doc, 'source_buffer', None)
        if buf is None:
            return None
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
    return text.split('\n')


def _read_lines_from_disk(abs_path):
    try:
        with open(abs_path, encoding='utf-8', errors='replace') as handle:
            return handle.read().split('\n')
    except OSError:
        return []


def _snapshot_context(session, project_root, target_rel=None, main_rel=None, pdf_path=None):
    '''在主线程收集打开文档引用、根文档候选与 buffer 文本快照。'''
    workspace = getattr(session, 'workspace', None)
    if workspace is None:
        return {'root_doc': None, 'root_abs': None, 'root_lines': None,
                'target_doc': None, 'target_lines': None, 'docs': []}
    docs = workspace.get_all_documents() if hasattr(workspace, 'get_all_documents') \
        else list(getattr(workspace, 'open_documents', []) or [])
    docs = [d for d in docs if getattr(d, 'get_filename', None) and d.get_filename()]
    project_docs = [d for d in docs if _inside_dir(d.get_filename(), project_root)]

    target_abs = target_rel and os.path.join(project_root, target_rel)
    target_doc = None
    if target_abs:
        for doc in project_docs:
            if os.path.realpath(doc.get_filename()) == os.path.realpath(target_abs):
                target_doc = doc
                break

    main_abs = None
    if main_rel:
        main_abs = os.path.join(project_root, str(main_rel).replace('\\', '/'))
    pdf_real = os.path.realpath(pdf_path) if pdf_path else None

    root_doc = None
    # 1) 预览正好加载这份 PDF 的打开文档（PhiTeX watch / synctex 缓存都以它为属主）。
    if pdf_real:
        for doc in project_docs:
            preview = getattr(doc, 'preview', None)
            prev_pdf = getattr(preview, 'pdf_filename', None) if preview is not None else None
            if prev_pdf and os.path.realpath(prev_pdf) == pdf_real:
                root_doc = doc
                break
    # 2) mainFile 对应的已打开根文档。
    if root_doc is None and main_abs:
        for doc in project_docs:
            if os.path.realpath(doc.get_filename()) == os.path.realpath(main_abs):
                root_doc = doc
                break
    # 3) 通过 workspace 根解析器或 .tex 子文件反查显式根。
    if root_doc is None and target_doc is not None:
        resolver = getattr(workspace, 'get_root_or_active_latex_document', None)
        if callable(resolver):
            try:
                root_doc = resolver(target_doc)
            except Exception:
                root_doc = None
    # 4) 项目内第一份 LaTeX 文档。
    if root_doc is None:
        for doc in project_docs:
            if doc.get_filename().lower().endswith('.tex') and getattr(doc, 'build_system', None) is not None:
                root_doc = doc
                break

    root_abs = root_doc.get_filename() if root_doc is not None else main_abs
    root_lines = _doc_lines_on_main(root_doc) if root_doc is not None else None
    target_lines = _doc_lines_on_main(target_doc) if target_doc is not None else None
    return {
        'root_doc': root_doc, 'root_abs': root_abs, 'root_lines': root_lines,
        'target_doc': target_doc, 'target_lines': target_lines,
        'docs': docs,
    }


def _lines_for_file(session, abs_path, context):
    if not abs_path:
        return []
    for doc in context.get('docs') or []:
        try:
            if os.path.realpath(doc.get_filename()) == os.path.realpath(abs_path):
                lines = _run_on_main(lambda d=doc: _doc_lines_on_main(d))
                if lines is not None:
                    return lines
        except Exception:
            pass
    return _read_lines_from_disk(abs_path)


def _get_poppler_doc(pdf_path):
    status = os.stat(pdf_path)
    key = (os.path.realpath(pdf_path), status.st_mtime_ns, status.st_size)
    with _POPPLER_LOCK:
        entry = _POPPLER_CACHE.get(key)
        if entry is not None:
            return entry
        doc = Poppler.Document.new_from_file(GLib.filename_to_uri(pdf_path, None))
        _POPPLER_CACHE.clear()
        _POPPLER_CACHE[key] = doc
        return doc


def _pdf_point_details(pdf_path, page_index, x, y):
    '''提取点击处 Poppler 的 word/context、行内字符偏移与整页字形盒（worker 线程独立实例）。'''
    details = {
        'word': None, 'context': None,
        'pdf_line_offset': None, 'pdf_line_text': None,
        'glyph_rects': [], 'n_pages': 0, 'page_height': 0.0,
    }
    doc = _get_poppler_doc(pdf_path)
    details['n_pages'] = doc.get_n_pages()
    if page_index < 0 or page_index >= details['n_pages']:
        return details
    page = doc.get_page(page_index)
    width, height = page.get_size()
    details['page_height'] = float(height)
    px = min(max(float(x), 0.0), float(width))
    py = min(max(float(y), 0.0), float(height))
    rect = Poppler.Rectangle()
    rect.x1, rect.x2, rect.y1, rect.y2 = px, px, py, py
    try:
        details['word'] = page.get_selected_text(Poppler.SelectionStyle.WORD, rect)
        details['context'] = page.get_selected_text(Poppler.SelectionStyle.LINE, rect)
    except Exception:
        pass
    try:
        ok, rects = page.get_text_layout()
        page_text = page.get_text()
    except Exception:
        ok, rects, page_text = False, [], ''
    if not ok or not rects:
        return details
    details['glyph_rects'] = [(r.x1, r.y1, r.x2, r.y2) for r in rects]
    if len(rects) != len(page_text):
        return details

    best_idx = -1
    best_x_dist = float('inf')
    best_y_dist = float('inf')
    for i, r in enumerate(rects):
        if r.x2 <= r.x1 and r.y2 <= r.y1:
            continue
        if py < r.y1 - 2 or py > r.y2 + 2:
            continue
        x_dist = 0.0 if r.x1 <= px <= r.x2 else min(abs(r.x1 - px), abs(r.x2 - px))
        y_dist = abs((r.y1 + r.y2) / 2 - py)
        if x_dist < best_x_dist or (x_dist == best_x_dist and y_dist < best_y_dist):
            best_x_dist = x_dist
            best_y_dist = y_dist
            best_idx = i
    if best_idx >= 0:
        line_start = best_idx
        while line_start > 0 and page_text[line_start - 1] != '\n':
            line_start -= 1
        line_end = best_idx
        while line_end < len(page_text) - 1 and page_text[line_end + 1] != '\n':
            line_end += 1
        raw_line = page_text[line_start:line_end + 1]
        raw_offset = best_idx - line_start
        details['pdf_line_text'] = unicodedata.normalize('NFC', raw_line)
        details['pdf_line_offset'] = len(unicodedata.normalize('NFC', raw_line[:raw_offset]))
    return details


def _pdf_text_lines(pdf_path, page_index):
    doc = _get_poppler_doc(pdf_path)
    if page_index < 0 or page_index >= doc.get_n_pages():
        return []
    page = doc.get_page(page_index)
    try:
        ok, rects = page.get_text_layout()
        page_text = page.get_text()
    except Exception:
        return []
    if not ok or not rects or len(rects) != len(page_text):
        return []
    lines, chars = [], []
    box = [float('inf'), float('inf'), float('-inf'), float('-inf')]
    for char, rect in zip(page_text, rects):
        if char in ('\n', '\r'):
            if chars:
                lines.append((''.join(chars), tuple(box)))
            chars = []
            box = [float('inf'), float('inf'), float('-inf'), float('-inf')]
            continue
        if rect.x2 <= rect.x1 and rect.y2 <= rect.y1:
            continue
        chars.append(char)
        box[0] = min(box[0], rect.x1)
        box[1] = min(box[1], rect.y1)
        box[2] = max(box[2], rect.x2)
        box[3] = max(box[3], rect.y2)
    if chars:
        lines.append((''.join(chars), tuple(box)))
    return lines


def _find_rectangle_for_source_text(pdf_path, source_text, rectangles):
    '''与 Preview._find_rectangle_for_source_text 同一规则：源码行文字挑准 PDF 行。'''
    if not has_matchable_text(source_text):
        return None
    candidate_pages = []
    for rect in rectangles:
        page = rect.get('page')
        if isinstance(page, int) and page not in candidate_pages:
            candidate_pages.append(page)
    try:
        page_count = _get_poppler_doc(pdf_path).get_n_pages()
    except Exception:
        page_count = 0
    pages = [p for p in candidate_pages if 1 <= p <= page_count]
    pages += [p for p in range(1, page_count + 1) if p not in pages]
    for page in pages:
        lines = _pdf_text_lines(pdf_path, page - 1)
        if not lines:
            continue
        index = match_pdf_line(source_text, [text for text, _box in lines])
        if index is None:
            continue
        x1, y1, x2, y2 = lines[index][1]
        return {'page': page, 'h': x1, 'v': y2,
                'width': max(x2 - x1, 1.0), 'height': max(y2 - y1, 1.0)}
    return None


def _synctex_dir_for(root_abs, pdf_path):
    return synctex_query.synctex_directory_for_source(root_abs, pdf_path)


def _cache_fp(pdf_path, synctex_dir):
    gz_fp = synctex_query._synctex_fingerprint(pdf_path, synctex_dir)
    try:
        st = os.stat(pdf_path)
        pdf_fp = (st.st_mtime_ns, st.st_size)
    except OSError:
        pdf_fp = None
    return (pdf_fp, gz_fp)


def _forward_rectangles(pdf_path, target_abs, line, offset, root_abs, line_text,
                       phitex_unreliable=False, use_cache=False):
    synctex_dir = _synctex_dir_for(root_abs or target_abs, pdf_path)
    key = None
    if use_cache:
        key = (_cache_fp(pdf_path, synctex_dir), os.path.realpath(target_abs), line, offset)
        with _FORWARD_CACHE_LOCK:
            cached = _FORWARD_CACHE.get(key)
        if cached is not None:
            return list(cached), synctex_dir

    rects = synctex_query.query_rectangles(
        target_abs, pdf_path, line, synctex_dir, offset=offset)
    if rects and line_text and (len(rects) > 1 or phitex_unreliable):
        matched = _find_rectangle_for_source_text(pdf_path, line_text, rects)
        if matched is not None:
            rects = [matched]
    if key is not None and rects:
        with _FORWARD_CACHE_LOCK:
            if len(_FORWARD_CACHE) > 4096:
                _FORWARD_CACHE.clear()
            _FORWARD_CACHE[key] = list(rects)
    return list(rects), synctex_dir


def _rect_to_response(rect):
    top = max(rect['v'] - rect['height'], 0.0)
    item = {'page': int(rect['page']), 'x': float(rect['h']), 'y': float(top),
            'w': float(rect['width']), 'h': float(rect['height'])}
    return {
        'ok': True, 'handled': True, 'page': item['page'],
        'x': item['x'], 'y': item['y'],
        'rect': item,
    }


def forward_sync(session, body):
    pid, project_root = _project_root_for(session, body.get('project'))
    if project_root is None:
        return {'ok': False, 'handled': True, 'error': 'unknown project'}
    pdf_path = _allowed_pdf_path(session, project_root, body.get('pdfPath'), body.get('pdfRelPath'))
    if pdf_path is None:
        return {'ok': True, 'handled': True, 'page': None, 'reason': 'no-pdf'}
    safe_target = _safe_join_project(project_root, body.get('file'))
    if safe_target is None:
        return {'ok': True, 'handled': True, 'page': None, 'reason': 'bad-file'}
    target_abs, _rel = safe_target
    try:
        line = max(int(body.get('line') or 1), 1)
    except (TypeError, ValueError):
        line = 1
    try:
        offset = max(int(body.get('offset') or 1), 1)
    except (TypeError, ValueError):
        offset = 1

    ctx = _run_on_main(lambda: _snapshot_context(
        session, project_root, _rel, body.get('mainFile'), pdf_path))
    lines = ctx.get('target_lines') or _lines_for_file(session, target_abs, ctx)
    line_text = ''
    if 1 <= line <= len(lines):
        line_text = lines[line - 1]
        if source_blocks.line_needs_content_redirect(line_text):
            redirected = source_blocks.nearest_content_line(lines, line)
            if redirected != line:
                line = redirected
                line_text = lines[line - 1] if 1 <= line <= len(lines) else line_text
                offset = 1

    root_abs = ctx.get('root_abs') or target_abs
    root_doc = ctx.get('root_doc')
    bs = getattr(root_doc, 'build_system', None) if root_doc is not None else None

    # PhiTeX live origins：与内置 viewer follow 同源的逐字形盒。
    if bs is not None and not body.get('skipOrigins'):
        phitex_live = False
        try:
            phitex_live = bool(_run_on_main(lambda: bs.is_phitex_live_build()))
        except Exception:
            phitex_live = False
        if phitex_live:
            try:
                session_obj = bs._get_phitex_session()
                rect = session_obj.where_at(target_abs, line) if session_obj is not None else None
                if rect:
                    return _rect_to_response(rect)
            except Exception:
                pass

    phitex_unreliable = False
    if bs is not None:
        try:
            fresh = _run_on_main(lambda: bs.synctex_is_fresh())
            if not fresh:
                return {'ok': True, 'handled': True, 'page': None, 'reason': 'updating'}
            phitex_unreliable = bool(_run_on_main(lambda: bs._phitex_synctex_lines_unreliable()))
        except Exception:
            pass

    rects, _dir = _forward_rectangles(
        pdf_path, target_abs, line, offset, root_abs, line_text,
        phitex_unreliable=phitex_unreliable, use_cache=False)
    if not rects:
        return {'ok': True, 'handled': True, 'page': None, 'reason': 'no-position'}
    out = _rect_to_response(rects[0])
    out['count'] = len(rects)
    return out


def _resolve_input_path(raw_input, project_root, root_abs, synctex_dir):
    text = str(raw_input or '').strip()
    if not text:
        return None
    candidates = []
    if os.path.isabs(text):
        candidates.append(text)
    else:
        if root_abs:
            candidates.append(os.path.join(os.path.dirname(root_abs), text))
        candidates.append(os.path.join(project_root, text))
        if synctex_dir:
            candidates.append(os.path.join(synctex_dir, text))
            candidates.append(os.path.join(synctex_dir, 'shadow', text))
        candidates.append(os.path.abspath(text))
    for cand in candidates:
        cand_norm = os.path.normpath(cand)
        if os.path.isfile(cand_norm) and _inside_dir(cand_norm, project_root):
            return os.path.realpath(cand_norm)
    # synctex 偶尔回传宿主路径而项目被 symlink：realpath 再试一次。
    for cand in candidates:
        real = os.path.realpath(cand)
        if os.path.isfile(real) and _inside_dir(real, project_root):
            return real
    return None


def _phitex_live_and_connected(bs):
    if not bs.is_phitex_live_build():
        return False
    client = getattr(bs, 'viewer_client', None)
    return bool(client is not None and getattr(client, 'connected', False))


def backward_sync(session, body):
    pid, project_root = _project_root_for(session, body.get('project'))
    if project_root is None:
        return {'ok': False, 'handled': True, 'error': 'unknown project'}
    pdf_path = _allowed_pdf_path(session, project_root, body.get('pdfPath'), body.get('pdfRelPath'))
    if pdf_path is None:
        return {'ok': True, 'handled': True, 'file': None, 'reason': 'no-pdf'}
    try:
        page = int(body.get('page'))
        x = float(body.get('x'))
        y = float(body.get('y'))
    except (TypeError, ValueError):
        return {'ok': False, 'handled': True, 'error': 'invalid coordinates'}

    ctx = _run_on_main(lambda: _snapshot_context(
        session, project_root, None, body.get('mainFile'), pdf_path))
    root_doc = ctx.get('root_doc')
    root_abs = ctx.get('root_abs') or os.path.join(project_root, str(body.get('mainFile') or 'main.tex'))
    bs = getattr(root_doc, 'build_system', None) if root_doc is not None else None

    # 1) PhiTeX live origins 快路径：逐字形映射 + 精确列号，必须在主线程泵 WS。
    if bs is not None:
        try:
            origin = _run_on_main(
                lambda: _query_origins_safe(bs, page - 1, x, y), timeout=4.0)
        except Exception:
            origin = None
        if origin and origin.get('filename'):
            pos_abs = _resolve_input_path(
                origin['filename'], project_root, root_abs, None)
            if pos_abs is not None:
                rel = os.path.relpath(pos_abs, project_root).replace(os.sep, '/')
                target_lines = _lines_for_file(session, pos_abs, ctx)
                line1 = max(int(origin.get('line') or 1), 1)
                line1 = min(line1, max(len(target_lines), 1))
                line_text = (target_lines[line1 - 1] if 1 <= line1 <= len(target_lines) else '').rstrip('\r\n')
                col0 = origin.get('column')
                if not isinstance(col0, int) or col0 < 0:
                    col0 = 0
                col0 = min(col0, len(line_text))
                return {
                    'ok': True, 'handled': True, 'file': rel,
                    'line': line1,
                    'column': col0 + 1, 'exact': True,
                }

    # 2) 影子 synctex 新鲜度门控：陈旧时不拿错行糊弄用户。
    if bs is not None:
        try:
            if not _run_on_main(lambda: bs.synctex_is_fresh()):
                return {'ok': True, 'handled': True, 'file': None, 'reason': 'updating'}
        except Exception:
            pass

    synctex_dir = _synctex_dir_for(root_abs, pdf_path)
    position = synctex_query.query_source_position(
        pdf_path, page, x, y, synctex_dir)
    if not position or position.get('reason') or not position.get('filename'):
        return {
            'ok': True, 'handled': True, 'file': None,
            'reason': (position or {}).get('reason') or 'no-position',
        }

    pos_abs = _resolve_input_path(position['filename'], project_root, root_abs, synctex_dir)
    if pos_abs is None:
        return {'ok': True, 'handled': True, 'file': None, 'reason': 'outside-project'}

    details = _pdf_point_details(pdf_path, page - 1, x, y)
    if page < 1 or (details['n_pages'] and page > details['n_pages']):
        return {'ok': True, 'handled': True, 'file': None, 'reason': 'page-out-of-range'}

    pos_lines = _lines_for_file(session, pos_abs, ctx)
    pdf_line_offset = details['pdf_line_offset']
    pdf_line_text = details['pdf_line_text']

    # 数学区视觉归属重定向（与预览器一致，仅 PhiTeX 粗 synctex 时生效）。
    math_redirected = False
    if bs is not None and details['glyph_rects'] and root_doc is not None:
        try:
            from setzer.ai_fix import pdf_annotation_mapper
            new_line1 = pdf_annotation_mapper.backward_math_redirect(
                root_doc, pdf_path, page - 1, x, y, position,
                ctx.get('root_lines') or pos_lines, details['glyph_rects'], synctex_dir)
            if new_line1 and 1 <= int(new_line1) <= max(len(pos_lines), 1):
                position = dict(position, line=int(new_line1))
                math_redirected = True
        except Exception:
            pass

    line0 = max(int(position['line']) - 1, 0)
    if math_redirected:
        pdf_line_offset, pdf_line_text = None, None

    # 行号修复（与 set_synctex_position 同一顺序：先 repair，再块内最近内容行重定向）。
    phitex_unreliable = False
    if bs is not None:
        try:
            phitex_unreliable = bool(_run_on_main(lambda: bs._phitex_synctex_lines_unreliable()))
        except Exception:
            phitex_unreliable = False
    if phitex_unreliable and not math_redirected and pos_lines:
        line0 = repair_line(line0, pdf_line_text, pos_lines)

    if pos_lines and not math_redirected:
        nearest = source_blocks.nearest_content_line(pos_lines, line0 + 1)
        if nearest != line0 + 1:
            line0 = nearest - 1
            pdf_line_offset, pdf_line_text = None, None

    if pos_lines:
        line0 = min(max(line0, 0), len(pos_lines) - 1)
        line_text = pos_lines[line0].rstrip('\r\n')
    else:
        line_text = ''

    col0 = None
    if bs is not None and pdf_line_offset is not None and pdf_line_text:
        try:
            col0 = bs._map_pdf_offset_to_source(pdf_line_text, line_text, pdf_line_offset)
        except Exception:
            col0 = None
    if col0 is None and bs is not None and details['word']:
        try:
            bounds = bs.get_synctex_word_bounds(line_text, details['word'], details['context'] or '')
            if bounds:
                col0 = bounds[0][0]
        except Exception:
            pass
    if col0 is None:
        col0 = len(line_text) - len(line_text.lstrip())
    col0 = min(max(int(col0), 0), len(line_text))

    rel = os.path.relpath(pos_abs, project_root).replace(os.sep, '/')
    return {
        'ok': True, 'handled': True,
        'file': rel, 'line': line0 + 1, 'column': col0 + 1,
    }


def _query_origins_safe(bs, page0, x, y):
    if not _phitex_live_and_connected(bs):
        return None
    return bs.query_origin_position(page0, x, y)


def batch_lines(session, body):
    '''给评论/AI 钉子的 /api/synctex/lines 提供与 pdfPosition 同构的结果。'''
    pid, project_root = _project_root_for(session, body.get('project'))
    if project_root is None:
        return {'ok': False, 'handled': True, 'error': 'unknown project'}
    pdf_path = _allowed_pdf_path(session, project_root, body.get('pdfPath'), body.get('pdfRelPath'))
    items = (body.get('items') or [])[:MAX_BATCH_ITEMS]
    if pdf_path is None:
        return {'ok': True, 'handled': True, 'results': [None for _item in items]}

    ctx = _run_on_main(lambda: _snapshot_context(
        session, project_root, None, body.get('mainFile'), pdf_path))
    root_abs = ctx.get('root_abs') or pdf_path
    root_doc = ctx.get('root_doc')
    bs = getattr(root_doc, 'build_system', None) if root_doc is not None else None
    phitex_unreliable = False
    if bs is not None:
        try:
            phitex_unreliable = bool(_run_on_main(lambda: bs._phitex_synctex_lines_unreliable()))
        except Exception:
            phitex_unreliable = False

    out = []
    for item in items:
        safe_target = _safe_join_project(project_root, (item or {}).get('file'))
        try:
            line = int((item or {}).get('line'))
        except (TypeError, ValueError):
            line = 0
        if safe_target is None or line < 1:
            out.append(None)
            continue
        target_abs, _rel = safe_target
        rects, _dir = _forward_rectangles(
            pdf_path, target_abs, line, 1, root_abs, '',
            phitex_unreliable=phitex_unreliable, use_cache=True)
        if not rects:
            out.append(None)
            continue
        min_page = min(r['page'] for r in rects)
        on_page = [r for r in rects if r['page'] == min_page]
        top = min(r['v'] - r['height'] for r in on_page)
        bottom = max(r['v'] for r in on_page)
        out.append({
            'page': int(min_page),
            'x': min(r['h'] for r in on_page),
            'y': top + min(10.0, max(bottom - top, 0.0)),
            'top': top,
            'bottom': bottom,
        })
    return {'ok': True, 'handled': True, 'results': out}


OPERATIONS = {
    '/synctex/forward': forward_sync,
    '/synctex/backward': backward_sync,
    '/synctex/lines': batch_lines,
}


def handle_synctex_request(session, path, body):
    handler = OPERATIONS.get(path)
    if handler is None:
        return 404, {'ok': False, 'error': 'unknown sync operation'}
    try:
        result = handler(session, body if isinstance(body, dict) else {})
    except Exception as error:
        return 200, {'ok': False, 'handled': True, 'reason': 'error', 'message': str(error)[:300]}
    return (200 if result.get('ok', True) else 400), result
