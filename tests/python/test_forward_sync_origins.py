#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''正向同步的 origins 优先与 synctex 回退（ast 隔离 builder 方法）。'''

import ast
import os
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SOURCE = 'setzer/document/build_system/builder/builder_forward_sync.py'


class FakeProcess:

    def wait(self, timeout):
        return 0

    def communicate(self):
        return b'', b''

    def kill(self):
        pass


def load_run():
    source = ROOT / SOURCE
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'BuilderForwardSync')
    run = next(node for node in cls.body
               if isinstance(node, ast.FunctionDef) and node.name == 'run')
    namespace = {
        'os': os,
        'subprocess': subprocess,
        'synctex_folder': mock.Mock(return_value='/sync'),
        'synctex_query': SimpleNamespace(
            query_pdf_path=mock.Mock(return_value='/p.pdf'),
            parse_view_output=mock.Mock(return_value=[])),
        'builder_build': SimpleNamespace(
            popen_no_window=mock.Mock(return_value=FakeProcess())),
        'decode_process_output': lambda raw: raw,
    }
    exec(compile(ast.Module(body=[run], type_ignores=[]), str(source), 'exec'),
         namespace)
    return namespace, namespace['run']


class ForwardSyncOriginsTest(unittest.TestCase):

    def setUp(self):
        self.ns, self.run = load_run()
        self.holder = SimpleNamespace(config_folder='/cfg')

    def query(self, session=None, can_sync=False):
        return SimpleNamespace(
            can_sync=can_sync,
            phitex_session=session,
            forward_sync_origins=False,
            forward_sync_result=None,
            forward_sync_data={'filename': '/proj/ch.tex', 'line': 12,
                               'line_offset': 1},
            tex_filename='/proj/main.tex')

    def test_origins_hit_does_not_need_synctex(self):
        rectangle = {'page': 2, 'h': 10.0, 'v': 40.0,
                     'width': 20.0, 'height': 20.0}
        session = mock.Mock()
        session.where_at.return_value = rectangle
        query = self.query(session=session, can_sync=False)
        self.run(self.holder, query)
        session.where_at.assert_called_once_with('/proj/ch.tex', 12)
        self.assertTrue(query.forward_sync_origins)
        self.assertEqual(query.forward_sync_result, [rectangle])
        self.ns['builder_build'].popen_no_window.assert_not_called()

    def test_origins_miss_without_synctex_is_empty(self):
        session = mock.Mock()
        session.where_at.return_value = None
        query = self.query(session=session, can_sync=False)
        self.run(self.holder, query)
        self.assertFalse(query.forward_sync_origins)
        self.assertIsNone(query.forward_sync_result)
        self.ns['builder_build'].popen_no_window.assert_not_called()

    def test_origins_miss_falls_back_to_synctex(self):
        session = mock.Mock()
        session.where_at.return_value = None
        rectangle = {'page': 1, 'h': 1.0, 'v': 5.0,
                     'width': 2.0, 'height': 3.0}
        self.ns['synctex_query'].parse_view_output.return_value = [rectangle]
        query = self.query(session=session, can_sync=True)
        self.run(self.holder, query)
        self.assertFalse(query.forward_sync_origins)
        self.assertEqual(query.forward_sync_result, [rectangle])
        self.ns['builder_build'].popen_no_window.assert_called_once()


if __name__ == '__main__':
    unittest.main()
