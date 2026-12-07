#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''`synctex view` 的源文件行 → PDF 矩形查询。

原先这段解析只长在 builder_forward_sync.run() 里。增量编译的改动高亮要做
同样的事（拿一批改动行换成页面上的矩形），正则与输出格式抄两份必然漂移：
它匹配的是 synctex CLI 的九行输出块，任何一方改了而另一方没跟上，表现都是
静默拿到空列表（高亮没了 / 正向同步不动），而不是报错。
'''

import collections
import os.path
import subprocess
import sys
import threading

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import sandbox
from setzer.helpers.decode_output import decode_process_output
from setzer.helpers.synctex_folder import synctex_folder

# ---- 进程内查询缓存 ------------------------------------------------------
# 一次 PDF 点击选区要发几十上百次 synctex CLI，而每次调用都要重新解压
# 整份 .synctex.gz（大文档单次几十到上百毫秒）。同一行/同一坐标的重复
# 查询占了绝大多数，故按参数缓存结果。
# 失效策略：缓存键带实际会被 CLI 读取的那份 .synctex.gz 的 (mtime, size)，
# 重新编译后自动失效；读不到 gz（测试桩、缺件、外部产物）时完全不缓存，
# 行为与无缓存时逐字节一致。
_CACHE_MAX_ENTRIES = 8192
_CACHE_LOCK = threading.Lock()
_CACHE_MISS = object()
_VIEW_CACHE = collections.OrderedDict()
_EDIT_CACHE = collections.OrderedDict()


def _synctex_fingerprint(pdf_filename, synctex_directory):
    '''CLI 实际读取的 .synctex.gz 的 (路径, mtime_ns, size)；缺件返回 None。

    顺序与 query_pdf_path 一致：查询目录里的 gz 优先（影子 synctex 装在
    那里），否则是 PDF 旁边的。'''
    gz_name = os.path.splitext(os.path.basename(pdf_filename))[0] + '.synctex.gz'
    for folder in (synctex_directory, os.path.dirname(pdf_filename) or '.'):
        if not folder:
            continue
        path = os.path.join(folder, gz_name)
        try:
            status = os.stat(path)
        except OSError:
            continue
        return (path, status.st_mtime_ns, status.st_size)
    return None


def _cache_get(cache, key):
    with _CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        return _CACHE_MISS


def _cache_put(cache, key, value):
    with _CACHE_LOCK:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > _CACHE_MAX_ENTRIES:
            cache.popitem(last=False)

# Output/Page/x/y/h/v/W/H/before/offset/middle/after 一整块。
# group 1=页(1-based) 2=h(x) 3=v(框底边距页顶) 4=W(宽) 5=H(高)，单位 PDF pt。
_VIEW_REGEX = None


def _regex():
    global _VIEW_REGEX
    if _VIEW_REGEX is None:
        _VIEW_REGEX = ServiceLocator.get_regex_object(
            r'\nOutput:.*\nPage:([0-9]+)\nx:.*\ny:.*\nh:(-?(?:[0-9]|\.)+)\nv:((?:[0-9]|\.)+)\nW:((?:[0-9]|\.)+)\nH:((?:[0-9]|\.)+)\nbefore:.*\noffset:.*\nmiddle:.*\nafter:.*')
    return _VIEW_REGEX


def parse_view_output(raw):
    '''解析 `synctex view` 的输出为矩形列表（与 query_rectangles 同一格式）。
    '''
    rectangles = list()
    for match in _regex().finditer(raw or ''):
        rectangles.append({'page': int(match.group(1)),
                          'h': float(match.group(2)),
                          'v': float(match.group(3)),
                          'width': float(match.group(4)),
                          'height': float(match.group(5))})
    return rectangles


def query_pdf_path(pdf_filename, synctex_directory):
    '''synctex CLI 优先读 PDF 旁边的 .synctex.gz，-d 目录只是回退（实测）。
    影子 synctex 把活动 gz 装在 synctex_directory，而 PDF 旁边躺着的还是
    phitex 的粗记录——不处理的话影子 gz 永远被遮蔽。把 -o 的路径映射进
    查询目录（该文件无需存在，synctex 只用它推导 gz 名），旁边无同名 gz
    时 CLI 即回退到 -d，读到的就是我们指定的那份。查询目录里没 gz 时
    原样返回，不影响外部编译/产物目录直查的回退路线。'''
    if synctex_directory:
        gz_name = os.path.splitext(os.path.basename(pdf_filename))[0] + '.synctex.gz'
        if os.path.exists(os.path.join(synctex_directory, gz_name)):
            return os.path.join(synctex_directory, os.path.basename(pdf_filename))
    return pdf_filename


def query_rectangles(tex_filename, pdf_filename, line, synctex_directory, offset=0,
                     timeout=5):
    '''把 tex_filename 的第 line 行（1-based）换成 PDF 上的矩形列表。

    返回 [{'page': 1-based, 'h', 'v', 'width', 'height'}]，查不到时为空列表。
    synctex 缺件、超时无输出都按空列表处理：调用方全是"锦上添花"的用法
    （正向同步、改动高亮），不该因为定位不到就把构建或预览判成失败。

    同一 (gz 版本, tex, line, offset) 的结果走进程内缓存（见文件头）。
    '''
    key = None
    fingerprint = _synctex_fingerprint(pdf_filename, synctex_directory)
    if fingerprint is not None:
        key = (fingerprint, os.path.normpath(tex_filename), line, offset)
        cached = _cache_get(_VIEW_CACHE, key)
        if cached is not _CACHE_MISS:
            # 浅拷贝外层列表：调用方不得改写缓存内容。
            return list(cached)
    arguments = ['synctex', 'view', '-i',
                 '{}:{}:{}'.format(line, offset, tex_filename),
                 '-o', query_pdf_path(pdf_filename, synctex_directory),
                 '-d', synctex_directory]
    try:
        kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if sys.platform == 'win32':
            # 与 builder_build.popen_no_window 同理：不弹控制台窗口。
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        process = subprocess.Popen(
            sandbox.host_fallback_argv(arguments), **kwargs)
    except (FileNotFoundError, OSError):
        return []
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        process.kill()
    rectangles = parse_view_output(decode_process_output(process.communicate()[0]))
    # 仅缓存进程正常跑完的结果：被杀（超时）与缺件不缓存，保留下次重试机会。
    if key is not None and process.returncode == 0:
        _cache_put(_VIEW_CACHE, key, rectangles)
    return rectangles


def synctex_directory_for(pdf_filename):
    '''PhiTeX/texlive 把 .synctex.gz 写在 PDF 旁边，直接用产物目录。'''
    return os.path.dirname(pdf_filename) or '.'


def synctex_directory_for_source(tex_filename, pdf_filename):
    '''反查/正向直查的目录解析：优先构建缓存目录（builder 把 synctex 复制
    到 synctex_folder），缺件时回退产物目录（外部编译/PhiTeX 场景）。'''
    folder = synctex_folder(ServiceLocator.get_config_folder(), tex_filename)
    gz_name = os.path.splitext(os.path.basename(tex_filename))[0] + '.synctex.gz'
    if os.path.exists(os.path.join(folder, gz_name)):
        return folder
    return synctex_directory_for(pdf_filename)


# synctex edit 输出块：Input/Line/Column/Offset。与 builder_backward_sync
# 同一格式，但保留 Column/Offset（焦点子串映射要用）。
_EDIT_REGEX = None


def _edit_regex():
    global _EDIT_REGEX
    if _EDIT_REGEX is None:
        _EDIT_REGEX = ServiceLocator.get_regex_object(
            r'\nOutput:.*\nInput:(.*)\nLine:([0-9]+)\nColumn:(-?[0-9]+)\nOffset:(-?[0-9]+)\nContext:.*\n')
    return _EDIT_REGEX


def parse_edit_output(raw):
    '''解析 `synctex edit` 输出为源码位置 dict；无匹配返回 None。

    line 1-based；column/offset 为 -1 时置 None（synctex 常给 -1 表示不可用）。
    '''
    match = _edit_regex().search(raw or '')
    if match is None or not match.group(1):
        return None
    column = int(match.group(3))
    offset = int(match.group(4))
    return {'filename': os.path.normpath(match.group(1)),
            'line': int(match.group(2)),
            'column': column if column >= 0 else None,
            'offset': offset if offset >= 0 else None}


def query_source_position(pdf_filename, page, x, y, synctex_directory, timeout=5):
    '''把 PDF 上的点（page 1-based，x/y 为未旋转 PDF points）反查为源码位置。

    返回 {'filename', 'line', 'column', 'offset'} 或 None。与 query_rectangles
    同一容错哲学：缺件/超时/无匹配都按 None，调用方自行降级。调用方应在
    后台线程跑（subprocess 同步等待）。

    同一 (gz 版本, page, x, y) 的结果走进程内缓存（见文件头），坐标按
    0.01pt 量化。
    '''
    key = None
    fingerprint = _synctex_fingerprint(pdf_filename, synctex_directory)
    if fingerprint is not None:
        key = (fingerprint, page, round(x, 2), round(y, 2))
        cached = _cache_get(_EDIT_CACHE, key)
        if cached is not _CACHE_MISS:
            return None if cached is None else dict(cached)
    arguments = ['synctex', 'edit', '-o',
                 '{}:{}:{}:{}'.format(page, x, y, query_pdf_path(pdf_filename, synctex_directory)),
                 '-d', synctex_directory]
    try:
        kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if sys.platform == 'win32':
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        process = subprocess.Popen(
            sandbox.host_fallback_argv(arguments), **kwargs)
    except (FileNotFoundError, OSError):
        return None
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        process.kill()
    position = parse_edit_output(decode_process_output(process.communicate()[0]))
    # 仅缓存进程正常跑完的结果：被杀（超时）与缺件不缓存，保留下次重试机会。
    if key is not None and process.returncode == 0:
        _cache_put(_EDIT_CACHE, key, position)
    return position
