#!/usr/bin/env python3
# coding: utf-8
#
# 重启协作后，历史评论/聊天只建立"已读过"基线，不能弹成新消息提示。

import builtins
import os
import sys
import unittest
from types import MethodType, SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)


def _make_session():
    from setzer.collab.session import CollabSession
    workspace = SimpleNamespace(
        open_collab_discuss_window=lambda tab: None,
        is_collab_sidebar_tab_visible=lambda tab: False,
        is_collab_discuss_window_open=lambda: False,
    )
    session = SimpleNamespace(
        _stopping=False,
        state='connecting',
        user_name='Sam',
        workspace=workspace,
        comment_threads=[],
        comment_prompt_presets=[],
        chat_messages=[],
        open_comment_count=0,
        unread_chat_count=0,
        unread_mention_count=0,
        _chat_initial_loaded=False,
        _chat_read_marker=None,
        _agent_chat_target=None,
        _highlight_buffers={},
        _listeners=[],
    )
    session._on_discuss = MethodType(CollabSession._on_discuss, session)
    session._recompute_chat_unread = MethodType(
        CollabSession._recompute_chat_unread, session)
    session._is_viewing_discuss = MethodType(
        CollabSession._is_viewing_discuss, session)
    session._notify_discuss_toasts = MethodType(
        CollabSession._notify_discuss_toasts, session)
    session._sync_comment_highlights = lambda: None
    session._notify_listeners = lambda: None
    return session


def _old_thread():
    return {
        'id': 't-old', 'path': 'main.tex', 'resolved': False,
        'messages': [
            {'id': 'm-old', 'author': 'Fic', 'ts': 1, 'text': '注释掉'},
        ],
    }


class DiscussToastOnRestartTest(unittest.TestCase):
    def setUp(self):
        self._had_gettext = hasattr(builtins, '_')
        self._orig_gettext = getattr(builtins, '_', None)
        builtins._ = lambda text: text

    def tearDown(self):
        if self._had_gettext:
            builtins._ = self._orig_gettext
        elif hasattr(builtins, '_'):
            del builtins._

    def test_presync_snapshot_does_not_consume_initial_baseline(self):
        session = _make_session()
        shown = []
        with mock.patch('setzer.collab.session.toast.show',
                        side_effect=lambda *a, **kw: shown.append((a, kw))):
            # hello 后立即 request_discuss：Y.Doc 还没同步，拿到的是空快照。
            session.state = 'connecting'
            session._on_discuss({'comments': [], 'chat': []})
            self.assertFalse(session._chat_initial_loaded)
            self.assertEqual(shown, [])

            # sync step2 到达 → synced 置 active → sidecar 自动推完整历史快照。
            session.state = 'active'
            session._on_discuss({
                'comments': [_old_thread()],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
            })
            # 老评论和老聊天只建立基线，不弹 toast、不计未读。
            self.assertTrue(session._chat_initial_loaded)
            self.assertEqual(shown, [])
            self.assertEqual(session.unread_chat_count, 0)
            self.assertEqual(session._chat_read_marker, ('c-old', 1))
            self.assertEqual(session.open_comment_count, 1)

            # 之后真正的新评论才提示。
            session._on_discuss({
                'comments': [{
                    'id': 't-old', 'path': 'main.tex', 'resolved': False,
                    'messages': _old_thread()['messages'] + [
                        {'id': 'm-new', 'author': 'Fic', 'ts': 2, 'text': '新批注'},
                    ],
                }],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
            })
            self.assertEqual(len(shown), 1)
            self.assertIn('New comment from Fic: 新批注', shown[0][0][0])

            # 真正的新聊天消息同样提示一次。
            session._on_discuss({
                'comments': session.comment_threads,
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'},
                         {'id': 'c-new', 'author': 'Fic', 'ts': 3, 'text': '新聊天'}],
            })
            self.assertEqual(len(shown), 2)
            self.assertIn('Fic: 新聊天', shown[1][0][0])

    def test_no_toast_while_still_connecting(self):
        session = _make_session()
        session._chat_initial_loaded = True
        session._chat_read_marker = ('c-old', 1)
        session.comment_threads = [_old_thread()]
        session.chat_messages = [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}]
        shown = []
        with mock.patch('setzer.collab.session.toast.show',
                        side_effect=lambda *a, **kw: shown.append((a, kw))):
            session.state = 'connecting'
            session._on_discuss({
                'comments': [_old_thread()],
                'chat': session.chat_messages,
            })
            self.assertEqual(shown, [])

    def _baseline_session(self):
        session = _make_session()
        session.state = 'connecting'
        session._on_discuss({'comments': [], 'chat': []})
        session.state = 'active'
        session._on_discuss({
            'comments': [_old_thread()],
            'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
        })
        return session

    def test_reconnect_without_new_messages_stays_silent(self):
        session = self._baseline_session()
        shown = []
        with mock.patch('setzer.collab.session.toast.show',
                        side_effect=lambda *a, **kw: shown.append((a, kw))):
            # 掉线重连：connecting 期间的快照不提示。
            session.state = 'connecting'
            session._on_discuss({
                'comments': [_old_thread()],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
            })
            self.assertEqual(shown, [])
            # 重连后 sync step2 快照含同一批历史消息：仍不提示。
            session.state = 'active'
            session._on_discuss({
                'comments': [_old_thread()],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
            })
            self.assertEqual(shown, [])

    def test_reconnect_surfaces_only_messages_missed_offline(self):
        session = self._baseline_session()
        shown = []
        with mock.patch('setzer.collab.session.toast.show',
                        side_effect=lambda *a, **kw: shown.append((a, kw))):
            session.state = 'connecting'
            session._on_discuss({
                'comments': [_old_thread()],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
            })
            # 断线期间协作者新增了一条评论；重连快照只提示这一条。
            session.state = 'active'
            session._on_discuss({
                'comments': [{
                    'id': 't-old', 'path': 'main.tex', 'resolved': False,
                    'messages': _old_thread()['messages'] + [
                        {'id': 'm-offline', 'author': 'Fic', 'ts': 2, 'text': '断线期间的新批注'},
                    ],
                }],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1, 'text': '老消息'}],
            })
            self.assertEqual(len(shown), 1)
            self.assertIn('New comment from Fic: 断线期间的新批注', shown[0][0][0])

    def test_restart_baseline_does_not_relay_old_agent_mentions(self):
        session = _make_session()
        session._agent_chat_target = (object(), '/tmp/project')
        relayed = []
        with mock.patch('setzer.collab.session.toast.show'), \
             mock.patch('setzer.collab.agent_mirror.relay_agent_chat_mentions',
                        side_effect=lambda s, prev: relayed.append(prev)):
            # 重启协作时历史聊天里的 @agent 不能重新转发给本机 Agent。
            session.state = 'connecting'
            session._on_discuss({'comments': [], 'chat': []})
            session.state = 'active'
            session._on_discuss({
                'comments': [],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1,
                          'text': '@agent 老任务', 'mentions': ['agent']}],
            })
            self.assertEqual(relayed, [])
            # 基线之后真正的新 @agent 消息才转发一次。
            session._on_discuss({
                'comments': [],
                'chat': [{'id': 'c-old', 'author': 'Fic', 'ts': 1,
                          'text': '@agent 老任务', 'mentions': ['agent']},
                         {'id': 'c-new', 'author': 'Fic', 'ts': 2,
                          'text': '@agent 新任务', 'mentions': ['agent']}],
            })
            self.assertEqual(len(relayed), 1)
            self.assertIn('c-old', relayed[0])


if __name__ == '__main__':
    unittest.main()