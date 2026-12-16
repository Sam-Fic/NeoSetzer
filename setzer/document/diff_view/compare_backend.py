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

'''Diff 视图的 compare 后端抽象。

两个实现产出同一份 payload 约定（见 helpers/phitex_compare.py）：
* PhiTexCompareBackend：包装活着的 PhitexSession，实时、带 JOB-diff
  会话复用与排版裁剪缩略图；
* LatexdiffCompareBackend：任意 LaTeX 编译链的 latexdiff 后端，非实时
  （手动 Refresh 才跑），无缩略图。

本模块不 import gi，测试可直接构造假 backend。
'''

from setzer.helpers import phitex_compare
from setzer.helpers import latexdiff_compare


class CompareBackend(object):
    name = 'generic'
    realtime = False
    supports_crop = False

    def available(self):
        return True

    def compare(self, reference, timeout=600):
        raise NotImplementedError

    def stop(self):
        pass

    def cleanup(self):
        pass

    def png_crop(self, reference, change_n, out_path):
        return 1, ''


class PhiTexCompareBackend(CompareBackend):
    '''`phitex session compare --json` 的适配器（保持原实时路径行为）。'''

    name = 'phitex'
    realtime = True
    supports_crop = True

    def __init__(self, session):
        self.session = session
        self.last_errors = []

    def available(self):
        return self.session is not None and getattr(self.session, 'pid', None) is not None

    def compare(self, reference, timeout=600):
        returncode, stdout = self.session.compare(reference, timeout=timeout)
        payload = phitex_compare.parse_compare_json(stdout)
        if payload is None or phitex_compare.compare_failed(payload):
            self.last_errors = (payload.get('errors') if isinstance(payload, dict)
                                else None) or []
            return None
        self.last_errors = []
        return payload

    def stop(self):
        self.session.compare_stop()

    def png_crop(self, reference, change_n, out_path):
        return self.session.png_compare_crop(reference, change_n, out_path)


class LatexdiffCompareBackend(CompareBackend):
    '''通用后端：latexdiff + 用户引擎，非实时、一次性子进程。'''

    name = 'latexdiff'
    realtime = False
    supports_crop = False

    def __init__(self, config):
        self.config = dict(config or {})
        engine = (self.config.get('engine')
                  or self.config.get('interpreter') or 'pdflatex')
        self._comparator = latexdiff_compare.LatexdiffComparator(
            tex_filename=self.config.get('tex_filename'),
            engine=engine,
            extra_arguments=self.config.get('extra_arguments') or (),
            timeout=self.config.get('timeout', 600),
            output_directory=self.config.get('output_directory'))
        self._comparator.timeout = self.config.get('timeout', 600)
        self.last_errors = []

    def available(self):
        return self._comparator.available()

    def compare(self, reference, timeout=600):
        payload = self._comparator.compare(reference, timeout=timeout)
        if not isinstance(payload, dict):
            self.last_errors = []
            return None
        self.last_errors = list(payload.get('errors') or [])
        if phitex_compare.compare_failed(payload):
            return None
        return payload

    def stop(self):
        self._comparator.stop()

    def cleanup(self):
        self._comparator.cleanup()


def is_phitex_document(build_system):
    '''本文档是否走 PhiTeX 编译链。

    拿不到引擎信息（测试替身/启动早期）时按 PhiTeX 处理，保持旧行为；
    明确是 pdflatex/xelatex/lualatex/tectonic 时走通用后端。
    '''
    if build_system is None:
        return True
    interpreter = None
    try:
        getter = getattr(build_system, 'get_effective_interpreter', None)
        if callable(getter):
            interpreter = getter()
        if not isinstance(interpreter, str):
            interpreter = getattr(build_system, 'latex_interpreter', None)
    except Exception:
        interpreter = None
    if interpreter == 'phitex':
        return True
    if interpreter in ('pdflatex', 'xelatex', 'lualatex', 'tectonic'):
        return False
    return not callable(getattr(build_system, 'diff_toolchain', None))


def latexdiff_backend_config(build_system):
    '''BuildSystem.diff_toolchain() 的配置；不可用/非 LaTeX 引擎返回 None。'''
    method = getattr(build_system, 'diff_toolchain', None)
    if not callable(method):
        return None
    try:
        config = method()
    except Exception:
        return None
    if not isinstance(config, dict):
        return None
    if not config.get('tex_filename'):
        return None
    return config


def backend_support(document, build_system):
    '''(available, reason)：Diff 档位能不能用、不能用是为什么。

    reason 取值：'phitex-version' | 'no-latexdiff' | 'no-engine' | None。
    '''
    if is_phitex_document(build_system):
        from setzer.document.build_system.phitex_session.phitex_session import (
            PhitexSession)
        if PhitexSession.supports_compare():
            return True, None
        return False, 'phitex-version'
    config = latexdiff_backend_config(build_system)
    if config is None:
        return False, 'no-engine'
    engine = config.get('engine') or config.get('interpreter') or 'pdflatex'
    if not latexdiff_compare.latexdiff_available(engine):
        return False, 'no-latexdiff'
    if not latexdiff_compare.tool_available(engine):
        return False, 'no-engine'
    return True, None


def make_backend(document, build_system, session=None):
    '''按文档编译链挑一个后端；不可用时返回 None。'''
    if is_phitex_document(build_system):
        if session is None:
            return None
        return PhiTexCompareBackend(session)
    config = latexdiff_backend_config(build_system)
    if config is None:
        return None
    backend = LatexdiffCompareBackend(config)
    if not backend.available():
        return None
    return backend
