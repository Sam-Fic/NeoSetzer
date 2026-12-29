#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''AI 批注「发布到协作」链路上的丢弃必须留痕。

回归背景：`AiAnnotationSync.flush_publish` 对「文件不在共享工程内」和
「批注区间为空/失效」直接 continue，sidecar 对「文件不在 Y.Doc 里」和
「偏移换算后区间塌陷」也直接 continue。丢弃本身是对的（不共享的文件不该
同步），但三处都是静默的：用户以为批注已发布，网页端却看不到。

这里断言：丢弃走 stderr + 一次性 toast；sidecar 回传的
`ai_publish_skipped` 同样留痕；`_seen_keys` 差集补发只触发一次。
'''

import builtins
import contextlib
import io
import os
import sys
import unittest
import unittest.mock as mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from setzer.collab import ai_sync


class FakeIter:

    def __init__(self, offset):
        self._offset = offset

    def equal(self, other):
        return self._offset == other._offset

    def get_offset(self):
        return self._offset


class FakeAnnotationModel:
    '''只实现 flush_publish 用到的模型方法。'''

    def __init__(self, annotations):
        self.annotations = annotations

    def get_all(self):
        return list(self.annotations)

    def get_iters(self, annotation):
        return annotation.get('iters')

    def get_number(self, annotation):
        return annotation.get('number', 1)

    def get_text(self, annotation):
        return annotation.get('quote', '')


class FakeDocument:

    def __init__(self, filename, model):
        self._filename = filename
        self.ai_annotations = model

    def get_filename(self):
        return self._filename


class FakeSettings:

    def __init__(self):
        self.values = {}

    def get_value(self, section, key):
        return self.values.get(key)

    def connect(self, *_args):
        return 1

    def disconnect(self, *_args):
        pass


class FakeBridge:

    def __init__(self):
        self.sent = []

    def is_running(self):
        return True

    def send(self, cmd):
        self.sent.append(cmd)
        return True


class FakeSession:

    def __init__(self, rel_paths, documents):
        self._rel_paths = rel_paths
        self.workspace = type('FakeWorkspace', (), {'open_documents': documents})()
        self.settings = FakeSettings()
        self.bridge = FakeBridge()
        self.user_name = 'HostUser'
        self.root_dir = '/home/user/project'
        self._stopping = False

    def rel_path_for_filename(self, filename):
        return self._rel_paths.get(filename)


def _annotation(key=None, from_offset=0, to_offset=5):
    annotation = {
        'id': 1,
        'number': 1,
        'quote': 'text',
        'comment': 'rewrite this',
        '_collab_sig': None,
        'iters': (FakeIter(from_offset), FakeIter(to_offset)),
    }
    if key:
        annotation['collab_key'] = key
    return annotation


class AiPublishDropTest(unittest.TestCase):

    def setUp(self):
        # `_` 由应用启动时注入 builtins（见 AGENTS.md），单测自己补上。
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text
        self.addCleanup(self._restore_gettext)
        self._toast_patch = mock.patch.object(ai_sync.toast, 'show')
        self.toast_show = self._toast_patch.start()
        self.addCleanup(self._toast_patch.stop)
        # toast.show 的节流表是模块全局量，别的用例可能污染。
        ai_sync.toast.reset()

    def _restore_gettext(self):
        if self._orig_gettext is None:
            if hasattr(builtins, '_'):
                del builtins._
        else:
            builtins._ = self._orig_gettext

    def _make_sync(self, rel_paths, documents):
        session = FakeSession(rel_paths, documents)
        sync = ai_sync.AiAnnotationSync(session)
        sync._active = True
        return sync, session

    def _flush(self, sync):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            sync.flush_publish()
        return out.getvalue()

    def test_file_outside_project_logs_and_toasts_once(self):
        model = FakeAnnotationModel([_annotation(key='k1')])
        doc = FakeDocument('/home/user/other/main.tex', model)
        sync, session = self._make_sync({'/home/user/other/main.tex': None}, [doc])

        first = self._flush(sync)
        self.assertIn('publish skipped 1 annotation(s)', first)
        self.assertIn('not-in-project=1', first)
        self.toast_show.assert_called_once()

        # 同一批丢弃只提示一次，但每次仍然写 stderr。
        second = self._flush(sync)
        self.assertIn('not-in-project=1', second)
        self.toast_show.assert_called_once()

        published = [c for c in session.bridge.sent if c['cmd'] == 'publish_ai']
        self.assertEqual(len(published), 2)
        self.assertEqual(published[0]['items'], [])

    def test_empty_range_logs_and_toasts(self):
        model = FakeAnnotationModel([
            _annotation(key='k1'),
            _annotation(from_offset=4, to_offset=4),
        ])
        doc = FakeDocument('/home/user/project/main.tex', model)
        sync, session = self._make_sync({'/home/user/project/main.tex': 'main.tex'}, [doc])

        err = self._flush(sync)
        self.assertIn('empty-range=1', err)
        self.toast_show.assert_called_once()

        published = [c for c in session.bridge.sent if c['cmd'] == 'publish_ai']
        self.assertEqual([item['id'] for item in published[0]['items']], ['k1'])

    def test_clean_flush_does_not_toast_and_rearms_warning(self):
        model = FakeAnnotationModel([_annotation(key='k1')])
        doc = FakeDocument('/home/user/project/main.tex', model)
        sync, _session = self._make_sync({'/home/user/project/main.tex': 'main.tex'}, [doc])

        self.assertEqual(self._flush(sync), '')
        self.toast_show.assert_not_called()
        self.assertFalse(sync._drop_warned)

    def test_sidecar_skip_report_logs_and_toasts(self):
        model = FakeAnnotationModel([])
        doc = FakeDocument('/home/user/project/main.tex', model)
        sync, _session = self._make_sync({'/home/user/project/main.tex': 'main.tex'}, [doc])

        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            sync.on_publish_skipped({'items': [
                {'id': 'k9', 'path': 'chapter/one.tex', 'reason': 'not-attached'},
                {'id': 'k10', 'path': 'main.tex', 'reason': 'collapsed'},
            ]})
            sync.on_publish_skipped({'items': [
                {'id': 'k10', 'path': 'main.tex', 'reason': 'collapsed'},
            ]})
        err = out.getvalue()
        self.assertIn('not-attached=1', err)
        self.assertIn('collapsed=1', err)
        self.assertIn('chapter/one.tex #k9', err)
        self.toast_show.assert_called_once()

    def test_missing_keys_are_republished_only_once(self):
        model = FakeAnnotationModel([_annotation(key='k1')])
        doc = FakeDocument('/home/user/project/main.tex', model)
        sync, session = self._make_sync({'/home/user/project/main.tex': 'main.tex'}, [doc])

        scheduled = []
        sync.schedule_publish = lambda delay_ms=100: scheduled.append(delay_ms)

        with contextlib.redirect_stderr(io.StringIO()):
            sync.on_annotations_snapshot({'annotations': []})
            self.assertEqual(scheduled, [400])
            # 快照没变、本机键集也没变：不再补发（避免 publish/snapshot 打转）。
            sync.on_annotations_snapshot({'annotations': []})
            self.assertEqual(scheduled, [400])
        self.assertEqual(sync._republished_missing, {'k1'})

    def test_reconnect_does_not_rearm_drop_warning(self):
        model = FakeAnnotationModel([_annotation(key='k1')])
        doc = FakeDocument('/home/user/other/main.tex', model)
        sync, _session = self._make_sync({'/home/user/other/main.tex': None}, [doc])
        self._flush(sync)
        self.toast_show.assert_called_once()

        # 同一会话掉线重连（再次进入 active）不是新事件，不再弹同一批丢弃提示。
        sync.schedule_publish = lambda delay_ms=100: None
        sync.on_session_active()
        self.assertTrue(sync._drop_warned)
        with contextlib.redirect_stderr(io.StringIO()):
            sync.flush_publish()
        self.toast_show.assert_called_once()


class SidecarDropReportWiringTest(unittest.TestCase):
    '''sidecar 丢弃必须回传主机，主机必须路由到 AiAnnotationSync。'''

    def test_sidecar_emits_and_host_routes(self):
        sidecar = os.path.join(REPO, 'setzer', 'collab', 'texwerk_sidecar.mjs')
        with open(sidecar, encoding='utf-8') as handle:
            source = handle.read()
        self.assertIn("type: 'ai_publish_skipped'", source)
        self.assertIn("reason: 'not-attached'", source)
        self.assertIn("reason: 'collapsed'", source)

        session_src = os.path.join(REPO, 'setzer', 'collab', 'session.py')
        with open(session_src, encoding='utf-8') as handle:
            session_text = handle.read()
        self.assertIn("mtype == 'ai_publish_skipped'", session_text)
        self.assertIn('on_publish_skipped(msg)', session_text)


if __name__ == '__main__':
    unittest.main()