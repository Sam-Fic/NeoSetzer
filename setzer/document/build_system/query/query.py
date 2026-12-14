#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import threading


class Query(object):

    def __init__(self, tex_filename):
        self.build_result = None
        self.build_result_lock = threading.Lock()
        self.forward_sync_result = None
        self.forward_sync_result_lock = threading.Lock()
        self.backward_sync_result = None
        self.backward_sync_result_lock = threading.Lock()
        self.done_executing = False
        self.done_executing_lock = threading.Lock()
        self.synctex_file = None
        self.synctex_file_lock = threading.Lock()

        self.build_data = {'rerun_latex_reasons': set()}
        self.biber_data = {'ran_on_files': []}
        self.bibtex_data = {'ran_on_files': []}
        self.makeindex_data = {'ran_on_files': []}
        self.can_sync = False
        self.forward_sync_data = dict()
        self.backward_sync_data = dict()
        self.tex_filename = tex_filename
        # PhiTeX live：前向同步优先走 watch 的 glyph origins（`session where
        # --at`），而不是 synctex。worker 在 build_latex/forward_sync 两个 job
        # 之间靠这两个字段传递 session 与矩形来源。
        self.phitex_session = None
        self.forward_sync_origins = False

        self.log_messages = dict()
        self.bibtex_log_messages = {'error': list(), 'warning': list(), 'badbox': list()}
        self.biber_log_messages = {'error': list(), 'warning': list(), 'badbox': list()}
        self.force_building_to_stop = False
        self.error_count = 0

    def get_build_result(self):
        return_value = None
        with self.build_result_lock:
            if self.build_result != None:
                return_value = self.build_result
        return return_value

    def get_forward_sync_result(self):
        return_value = None
        with self.forward_sync_result_lock:
            if self.forward_sync_result != None:
                return_value = self.forward_sync_result
        return return_value

    def get_backward_sync_result(self):
        return_value = None
        with self.backward_sync_result_lock:
            if self.backward_sync_result != None:
                return_value = self.backward_sync_result
        return return_value

    def mark_done(self):
        with self.done_executing_lock:
            self.done_executing = True
    
    def is_done(self):
        with self.done_executing_lock:
            return self.done_executing
    

