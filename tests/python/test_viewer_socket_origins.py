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

'''ViewerSocketClient 收到 origins 事件时的缓存作废范围。

viewer_socket 会在导入时加载 gi/libsoup，这里用 ast 把 _on_message 与
_fail_all_waiters 抽到隔离 namespace，保持测试 gi-free；协议纯逻辑本身由
test_viewer_protocol 覆盖，本文件只钉事件到缓存动作的接线。
'''

import ast
import json
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SOURCE = 'setzer/document/build_system/phitex_session/viewer_socket.py'

from setzer.helpers import viewer_protocol


class Payload:
    def __init__(self, message):
        self._data = json.dumps(message).encode('utf-8')

    def get_data(self):
        return self._data


def load_methods():
    source = ROOT / SOURCE
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'ViewerSocketClient')
    names = ('_on_message', '_fail_all_waiters', '_store_origins')
    nodes = [node for node in cls.body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'json': json, 'viewer_protocol': viewer_protocol,
                 'ORIGINS_CACHE_MAX_PAGES': 2}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'),
         namespace)
    return namespace


class OriginsCacheTest(unittest.TestCase):

    def setUp(self):
        self.ns = load_methods()
        self.failed = mock.Mock()
        self.client = SimpleNamespace(
            _origins_cache={0: [], 1: [], 2: []},
            _origins_waiters={7: (self.failed, 0.0, 4)},
            _closed=False,
            _refresh_hashes=mock.Mock())
        for name in ('_on_message', '_fail_all_waiters', '_store_origins'):
            setattr(self.client, name,
                    MethodType(self.ns[name], self.client))

    def deliver(self, message):
        self.ns['_on_message'](self.client, None, None, Payload(message))

    def test_edits_clear_whole_cache_but_keep_waiters(self):
        self.deliver({'event': 'origins', 'pages': [],
                      'edits': [[0, 10, 2]]})
        self.assertEqual(self.client._origins_cache, {})
        self.failed.assert_not_called()

    def test_pages_only_evict_listed(self):
        self.deliver({'event': 'origins', 'pages': [1], 'edits': []})
        self.assertEqual(set(self.client._origins_cache), {0, 2})

    def test_no_changes_keep_cache(self):
        self.deliver({'event': 'origins', 'pages': [], 'edits': []})
        self.assertEqual(set(self.client._origins_cache), {0, 1, 2})

    def test_malformed_pages_clear_and_fail_waiters(self):
        self.deliver({'event': 'origins', 'pages': None, 'edits': []})
        self.assertEqual(self.client._origins_cache, {})
        self.failed.assert_called_once_with(None, None)
        self.assertEqual(self.client._origins_waiters, {})

    def test_store_origins_evicts_oldest_pages(self):
        client = SimpleNamespace(_origins_cache={})
        client._store_origins = MethodType(self.ns['_store_origins'], client)

        for page in range(3):
            client._store_origins(page, [])
        self.assertEqual(set(client._origins_cache), {1, 2})

        client._store_origins(1, [])
        client._store_origins(3, [])
        self.assertEqual(set(client._origins_cache), {1, 3})


if __name__ == '__main__':
    unittest.main()