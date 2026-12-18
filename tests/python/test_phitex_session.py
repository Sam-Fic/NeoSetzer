#!/usr/bin/env python3
# coding: utf-8
#
# PhiTeX 常驻 session 控制面的关键契约。
#
# 这几条都是实测踩出来的，不是从文档推的：
#   - `session pdf` 现场物化完整 PDF 要 ~285 ms，会把增量优势全吃掉，
#     所以必须 --exact 起 watch 并从 status 取路径（pdf_path 优先级）。
#   - 同目录多个 main 时，不带 --session 的 session 子命令会解析到别的
#     watch，把上一次构建的 PDF 当成本次结果返回。
#   - wait 的退出码 1 表示"文档有错但已构建完成"，不能当失败处理。

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
MODULE = 'setzer/document/build_system/phitex_session/phitex_session.py'

import setzer.document.build_system.phitex_session.phitex_session as ps


class FakeProcess:
    def __init__(self, returncode, stdout):
        self.returncode = returncode
        self._stdout = stdout

    def communicate(self, timeout=None):
        return self._stdout, ''

    def kill(self):
        pass

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return self.returncode


class CancelActiveCallTest(unittest.TestCase):
    '''停止构建要能中断在途的 session 子命令（wait/start）。'''

    def test_cancel_terminates_the_in_flight_command(self):
        session = ps.PhitexSession('/proj/main.tex', None, False)
        process = FakeProcess(0, '')
        process.terminate = mock.Mock()
        session._active_call = process
        session.cancel_active_call()
        process.terminate.assert_called_once_with()

    def test_no_in_flight_command_is_a_noop(self):
        session = ps.PhitexSession('/proj/main.tex', None, False)
        session.cancel_active_call()
        self.assertIsNone(session._active_call)

    def test_call_clears_the_active_slot_when_it_finishes(self):
        popen, _ = fake_popen(0, '{"ok": true}\n')
        session = ps.PhitexSession('/proj/main.tex', None, False)
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            session._call(['/usr/bin/phitex', 'session', 'status'], track=True)
        self.assertIsNone(session._active_call)


def fake_popen(returncode, stdout):
    calls = []

    def _popen(command, **kwargs):
        calls.append((command, kwargs))
        return FakeProcess(returncode, stdout)
    return _popen, calls


class StartTest(unittest.TestCase):

    def test_start_passes_exact_and_session_scoped_watch_args(self):
        popen, calls = fake_popen(0, 'started pid 4321 · viewer http://x/ · log /tmp/log\n')
        session = ps.PhitexSession('/proj/main.tex', '/proj/build', True)
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner', return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
        command = calls[0][0]
        self.assertEqual(session.pid, 4321)
        # watch 自己的参数在 `--` 之后
        self.assertIn('--', command)
        watch_args = command[command.index('--') + 1:]
        self.assertEqual(watch_args, ['--exact', '-o', '/proj/build', '--synctex'])

    def test_explicit_engine_goes_to_watch_args(self):
        popen, calls = fake_popen(0, 'started pid 4321 · viewer http://x/ · log /tmp/log\n')
        session = ps.PhitexSession('/proj/main.tex', '/proj/build', True,
                                   phitex_engine='xelatex')
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner', return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
        command = calls[0][0]
        watch_args = command[command.index('--') + 1:]
        self.assertEqual(watch_args, ['--exact', '-o', '/proj/build',
                                      '--engine', 'xelatex', '--synctex'])

    def test_auto_engine_omits_the_watch_flag(self):
        popen, calls = fake_popen(0, 'started pid 4321 · viewer http://x/ · log /tmp/log\n')
        session = ps.PhitexSession('/proj/main.tex', '/proj/build', True)
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner', return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
        command = calls[0][0]
        watch_args = command[command.index('--') + 1:]
        self.assertNotIn('--engine', watch_args)

    def test_config_signature_tracks_effective_engine(self):
        '''改选引擎（含切回自动）必须重启 watch，否则新值静默不生效。'''
        auto = ps.PhitexSession('/proj/main.tex', '/proj/build', True)
        xelatex = ps.PhitexSession('/proj/main.tex', '/proj/build', True,
                                   phitex_engine='xelatex')
        pdflatex = ps.PhitexSession('/proj/main.tex', '/proj/build', True,
                                    phitex_engine='pdflatex')
        self.assertNotEqual(auto.config_signature, xelatex.config_signature)
        self.assertNotEqual(auto.config_signature, pdflatex.config_signature)
        self.assertNotEqual(xelatex.config_signature, pdflatex.config_signature)
        # 非法值归一为 auto（与未指定同一配置）。
        bogus = ps.PhitexSession('/proj/main.tex', '/proj/build', True,
                                 phitex_engine='lualatex')
        self.assertEqual(bogus.config_signature, auto.config_signature)

    def test_reuses_an_existing_watch(self):
        popen, _ = fake_popen(0, 'running pid 999 · viewer http://x/\n')
        session = ps.PhitexSession('/proj/main.tex', None, False)
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner', return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
        self.assertEqual(session.pid, 999)

    def test_missing_binary_is_not_a_session(self):
        session = ps.PhitexSession('/proj/main.tex', None, False)
        with mock.patch.object(ps, 'shutil') as which:
            which.which.return_value = None
            self.assertFalse(session.start())
            self.assertIsNone(session.pid)


class ScopeRunnerTest(unittest.TestCase):
    '''watch 必须能活过应用退出：systemd 桌面把它放进独立 transient scope。'''

    def _start(self, scope, popen):
        session = ps.PhitexSession('/proj/main.tex', None, False)
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner', return_value=scope), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            return session, session.start()

    def test_watch_is_started_in_its_own_transient_scope(self):
        popen, calls = fake_popen(0, 'started pid 77 · viewer http://x/\n')
        session, ok = self._start('/usr/bin/systemd-run', popen)
        self.assertTrue(ok)
        self.assertEqual(session.pid, 77)
        command = calls[0][0]
        self.assertEqual(command[:6], ['/usr/bin/systemd-run', '--user',
                                       '--scope', '--collect', '--quiet', '--'])
        self.assertEqual(command[6:9], ['/usr/bin/phitex', 'session', 'start'])

    def test_scope_failure_falls_back_to_a_direct_start(self):
        replies = iter([(1, ''), (0, 'started pid 88 · viewer http://x/\n')])
        calls = []

        def popen(command, **kwargs):
            calls.append(command)
            return FakeProcess(*next(replies))

        session, ok = self._start('/usr/bin/systemd-run', popen)
        self.assertTrue(ok)
        self.assertEqual(session.pid, 88)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][0], '/usr/bin/phitex')


class SessionScopingTest(unittest.TestCase):
    '''每条 session 子命令都必须显式带 --session <pid>。'''

    def _run(self, method, *args):
        popen, calls = fake_popen(0, '{"ok": true}\n')
        session = ps.PhitexSession('/proj/main.tex', None, False)
        session.pid = 1234
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}):
            which.which.return_value = '/usr/bin/phitex'
            result = getattr(session, method)(*args)
        return calls[0][0], result

    def test_status_problems_and_pdf_are_pid_scoped(self):
        for method, args in (('status', ()), ('problems', ())):
            command, _ = self._run(method, *args)
            self.assertIn('--session', command)
            self.assertEqual(command[command.index('--session') + 1], '1234')

    def test_stop_answers_the_quit_prompt(self):
        command, _ = self._run('stop')
        self.assertIn('stop', command)
        # watch 退出前会问"要不要写出完整 PDF"，后台终止无人应答会挂住。
        self.assertIn('-y', command)


class PdfPathTest(unittest.TestCase):

    def setUp(self):
        self.session = ps.PhitexSession('/proj/main.tex', None, False)
        self.session.pid = 1

    def test_prefers_the_path_from_status_without_calling_session_pdf(self):
        '''--exact 已把 PDF 写好；再调 `session pdf` 实测多花 ~285 ms。'''
        with mock.patch.object(ps.os.path, 'isfile', return_value=True), \
                mock.patch.object(self.session, '_call') as call:
            path = self.session.pdf_path({'pdf': './main.pdf', 'root': '/proj'})
        self.assertEqual(path, '/proj/main.pdf')
        call.assert_not_called()

    def test_falls_back_to_writing_pdf_when_status_has_no_path(self):
        with mock.patch.object(self.session, '_call',
                               return_value=(0, '/proj/./main.pdf\n')) as call:
            path = self.session.pdf_path({'pdf': None})
        self.assertEqual(path, '/proj/main.pdf')
        call.assert_called_once()

    def test_falls_back_when_the_status_path_is_missing_on_disk(self):
        with mock.patch.object(ps.os.path, 'isfile', return_value=False), \
                mock.patch.object(self.session, '_call',
                                  return_value=(0, '/proj/main.pdf\n')):
            self.assertEqual(self.session.pdf_path({'pdf': './gone.pdf',
                                                   'root': '/proj'}),
                             '/proj/main.pdf')


class BuildTest(unittest.TestCase):

    def _build(self, returncode, stdout=''):
        session = ps.PhitexSession('/proj/main.tex', None, False)
        session.pid = 7
        with mock.patch.object(session, '_call',
                               return_value=(returncode, stdout)) as call, \
                mock.patch.object(session, 'status', return_value={'ok': True}):
            return session.build(), call

    def test_wait_json_returns_this_builds_status_without_a_second_call(self):
        '''`wait --json` 已带 Status：不再单跑 status，也避免两次构建之间
        状态被下一轮顶掉的窗口。'''
        status = {'ok': True, 'build': 3, 'written': True}
        (waited, got), call = self._build(0, ps.json.dumps(status) + '\n')
        self.assertTrue(waited)
        self.assertEqual(got, status)
        self.assertEqual(call.call_count, 1)
        self.assertIn('--json', call.call_args[0][0])

    def test_wait_json_still_fills_the_viewer_url(self):
        '''以前每轮 status() 顺手补 viewer_url；改走 wait --json 后
        这条补全必须在同一处继续发生（复用外部 watch 时尤其需要）。'''
        session = ps.PhitexSession('/proj/main.tex', None, False)
        session.pid = 7
        status = {'ok': True, 'viewer': 'http://127.0.0.1:9/token/'}
        with mock.patch.object(session, '_call',
                               return_value=(0, ps.json.dumps(status))):
            session.build()
        self.assertEqual(session.viewer_url, 'http://127.0.0.1:9/token/')

    def test_document_errors_still_count_as_built(self):
        '''wait 沿用引擎语义：1 = 文档有错但已构建完，结果可用。'''
        (waited, status), _ = self._build(1)
        self.assertTrue(waited)
        self.assertEqual(status, {'ok': True})

    def test_phitex_startup_failures_are_not_silently_built(self):
        '''2/3 是 PhiTeX 自己没跑起来，不能拿旧状态冒充本次结果。'''
        for returncode in (2, 3):
            (waited, status), call = self._build(returncode)
            self.assertFalse(waited)
            self.assertIsNone(status)
            call.assert_called_once()


class LogMessagesTest(unittest.TestCase):
    '''problems → 既有 log_messages 结构的映射，构建日志与跳转都按它取值。'''

    def _items(self, problems, root='/proj'):
        return ps.to_log_messages(problems, root, '/proj/main.tex')

    def test_shape_is_filename_to_three_buckets_of_triples(self):
        items = self._items([{'kind': 'error', 'severity': 'error', 'file': 'main.tex',
                              'line': 12, 'message': 'Undefined control sequence'}])
        self.assertEqual(list(items), ['/proj/main.tex'])
        entry = items['/proj/main.tex']
        self.assertEqual(sorted(entry), ['badbox', 'error', 'warning'])
        self.assertEqual(entry['error'],
                         [(None, 12, 'Undefined control sequence')])

    def test_overfull_goes_to_badbox_and_references_to_warning(self):
        items = self._items([
            {'kind': 'overfull', 'severity': 'warning', 'file': 'a.tex', 'line': 3,
             'message': 'Overfull \\hbox'},
            {'kind': 'reference', 'severity': 'warning', 'file': 'a.tex', 'line': 4,
             'message': 'Reference undefined'},
        ])
        entry = items['/proj/a.tex']
        self.assertEqual(len(entry['badbox']), 1)
        self.assertEqual(len(entry['warning']), 1)
        self.assertEqual(entry['error'], [])

    def test_items_sort_by_line_number(self):
        items = self._items([{'kind': 'error', 'severity': 'error', 'file': 'a.tex',
                              'line': line, 'message': 'e'} for line in (30, 2, 17)])
        self.assertEqual([i[1] for i in items['/proj/a.tex']['error']], [2, 17, 30])

    def test_absolute_file_paths_are_not_rebased(self):
        items = self._items([{'kind': 'error', 'severity': 'error',
                              'file': '/other/chap.tex', 'line': 1, 'message': 'e'}])
        self.assertIn('/other/chap.tex', items)

    def test_missing_line_number_does_not_break_the_jump(self):
        items = self._items([{'kind': 'error', 'severity': 'error', 'file': 'a.tex',
                              'message': 'no line'}])
        self.assertEqual(items['/proj/a.tex']['error'][0][1], -1)

    def test_detail_is_appended_but_not_duplicated(self):
        items = self._items([{'kind': 'error', 'severity': 'error', 'file': 'a.tex',
                              'line': 1, 'message': 'Boom', 'detail': 'Boom'}])
        self.assertEqual(items['/proj/a.tex']['error'][0][2], 'Boom')

    def test_no_problems_yields_empty_dict(self):
        self.assertEqual(self._items([]), {})


class ScopeRetentionTest(unittest.TestCase):
    '''退出策略为 'none' 时不能再把 watch 放进能活过应用的 scope。'''

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux/systemd only')
    def test_none_retention_disables_the_scope(self):
        with mock.patch.object(ps.PhitexSession, 'session_retention',
                               return_value='none'), \
                mock.patch.object(ps.os, 'environ',
                                  {'XDG_RUNTIME_DIR': '/run/user/1'}), \
                mock.patch.object(ps.shutil, 'which',
                                  return_value='/usr/bin/systemd-run'):
            self.assertIsNone(ps.PhitexSession._scope_runner())

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux/systemd only')
    def test_preview_retention_still_uses_the_scope(self):
        with mock.patch.object(ps.PhitexSession, 'session_retention',
                               return_value='preview'), \
                mock.patch.object(ps.os, 'environ',
                                  {'XDG_RUNTIME_DIR': '/run/user/1'}), \
                mock.patch.object(ps.shutil, 'which',
                                  return_value='/usr/bin/systemd-run'):
            self.assertEqual(ps.PhitexSession._scope_runner(),
                             '/usr/bin/systemd-run')


class FakeBuilder:

    def __init__(self, has_session=True):
        self.phitex_session = object() if has_session else None
        self.stops = 0

    def stop_phitex_session(self):
        self.stops += 1
        self.phitex_session = None


def fake_document(builder):
    return SimpleNamespace(
        build_system=SimpleNamespace(builders={'build_latex': builder}))


class SessionRetentionCleanupTest(unittest.TestCase):
    '''应用退出时按偏好决定哪些文档的 watch 继续常驻。'''

    def _apply(self, retention, preview, *documents):
        from setzer.workspace.workspace import Workspace
        workspace = object.__new__(Workspace)
        workspace.settings = SimpleNamespace(
            get_value=lambda section, key: retention)
        workspace.open_latex_documents = list(documents)
        workspace.get_preview_target_document = lambda: preview
        workspace._phitex_session_retention_applied = False
        Workspace.apply_phitex_session_retention(workspace)
        return workspace

    def test_all_keeps_every_watch(self):
        builders = [FakeBuilder(), FakeBuilder()]
        self._apply('all', None, *(fake_document(b) for b in builders))
        self.assertEqual([b.stops for b in builders], [0, 0])

    def test_preview_stops_only_the_other_documents(self):
        preview_builder, other_builder = FakeBuilder(), FakeBuilder()
        preview = fake_document(preview_builder)
        other = fake_document(other_builder)
        self._apply('preview', preview, preview, other)
        self.assertEqual(preview_builder.stops, 0)
        self.assertEqual(other_builder.stops, 1)

    def test_none_stops_every_watch_including_the_preview(self):
        builders = [FakeBuilder(), FakeBuilder()]
        documents = [fake_document(b) for b in builders]
        self._apply('none', documents[0], *documents)
        self.assertEqual([b.stops for b in builders], [1, 1])

    def test_documents_without_a_session_are_ignored(self):
        builder = FakeBuilder(has_session=False)
        self._apply('none', None, fake_document(builder))
        self.assertEqual(builder.stops, 0)

    def test_cleanup_is_idempotent(self):
        first_builder = FakeBuilder()
        workspace = self._apply('none', None, fake_document(first_builder))
        second_builder = FakeBuilder()
        workspace.open_latex_documents = [fake_document(second_builder)]
        workspace.apply_phitex_session_retention()
        self.assertEqual(first_builder.stops, 1)
        self.assertEqual(second_builder.stops, 0)


class WhereAtTest(unittest.TestCase):
    '''`session where --at FILE:LINE --json`：源码行 → 页内盒。'''

    def session(self):
        session = ps.PhitexSession('/proj/main.tex', '/proj/out', True)
        session.pid = 4321
        return session

    def test_command_is_pid_scoped_and_absolute(self):
        session = self.session()
        payload = ('{"target":"/proj/ch.tex:12","build":3,"page":2,'
                   '"bbox":[10,20,30,40],"approximate":false}')
        with mock.patch.object(ps.shutil, 'which',
                               return_value='/usr/bin/phitex'), \
                mock.patch.object(session, '_call',
                                  return_value=(0, payload)) as call:
            rectangle = session.where_at('/proj/ch.tex', 12)
        self.assertEqual(rectangle, {'page': 2, 'h': 10, 'v': 40,
                                     'width': 20, 'height': 20})
        command = call.call_args.args[0]
        self.assertTrue(command[0].endswith('phitex'))
        self.assertEqual(command[1:3], ['session', 'where'])
        self.assertEqual(command[command.index('--at') + 1], '/proj/ch.tex:12')
        self.assertIn('--session', command)
        self.assertIn('4321', command)
        self.assertIn('--context', command)
        self.assertEqual(command[command.index('--context') + 1], '0')
        self.assertEqual(call.call_args.kwargs['timeout'], 15)

    def test_missing_session_or_bad_line_does_not_spawn(self):
        session = self.session()
        with mock.patch.object(session, '_call') as call:
            self.assertIsNone(session.where_at('/proj/ch.tex', 0))
            self.assertIsNone(session.where_at('', 4))
            session.pid = None
            self.assertIsNone(session.where_at('/proj/ch.tex', 4))
        call.assert_not_called()

    def test_failed_or_unparseable_query_returns_none(self):
        session = self.session()
        with mock.patch.object(session, '_call', return_value=(3, '')):
            self.assertIsNone(session.where_at('/proj/ch.tex', 4))
        with mock.patch.object(session, '_call',
                               return_value=(0, 'not json')):
            self.assertIsNone(session.where_at('/proj/ch.tex', 4))


class CompareStyleTest(unittest.TestCase):
    '''shadow 生效时用 latexdiff 同款外观，否则退回 CJK 不溢出的 cfont。'''

    def session(self, shadow_dir=None):
        session = ps.PhitexSession('/proj/main.tex', '/proj/out', True)
        session.pid = 4321
        session._diff_shadow_dir = shadow_dir
        return session

    def test_compare_uses_latexdiff_look_when_shadow_is_active(self):
        session = self.session('/cache/shadow')
        with mock.patch.object(ps.PhitexSession, '_executable',
                               return_value='/usr/bin/phitex'), \
                mock.patch.object(session, '_call',
                                  return_value=(0, '{}')) as call:
            returncode, stdout = session.compare('HEAD')
        self.assertEqual((returncode, stdout), (0, '{}'))
        command = call.call_args.args[0]
        self.assertEqual(command[1:3], ['session', 'compare'])
        self.assertEqual(command[command.index('--style') + 1], ps._DIFF_STYLE)
        self.assertEqual(command[-1], 'HEAD')
        self.assertEqual(call.call_count, 1)

    def test_compare_falls_back_to_cfont_without_shadow(self):
        session = self.session()
        with mock.patch.object(ps.PhitexSession, '_executable',
                               return_value='/usr/bin/phitex'), \
                mock.patch.object(session, '_call',
                                  return_value=(0, '{}')) as call:
            returncode, stdout = session.compare('HEAD')
        self.assertEqual((returncode, stdout), (0, '{}'))
        command = call.call_args.args[0]
        self.assertEqual(command[command.index('--style') + 1],
                         ps._DIFF_STYLE_FALLBACK)

    def test_older_phitex_without_style_falls_back(self):
        session = self.session()
        with mock.patch.object(ps.PhitexSession, '_executable',
                               return_value='/usr/bin/phitex'), \
                mock.patch.object(session, '_call',
                                  side_effect=[(2, ''), (0, '{}')]) as call:
            returncode, stdout = session.compare('/tmp/base.tex')
        self.assertEqual((returncode, stdout), (0, '{}'))
        first = call.call_args_list[0].args[0]
        second = call.call_args_list[1].args[0]
        self.assertIn('--style', first)
        self.assertNotIn('--style', second)
        self.assertEqual(second[-1], '/tmp/base.tex')
        self.assertEqual(call.call_count, 2)


class DiffShadowHelpersTest(unittest.TestCase):
    '''文档类影子副本把 \DIFaddtex/\DIFdeltex 预定义为 CJK 安全版本。'''

    def test_parse_documentclass_ignores_comments_and_keeps_names(self):
        source = ('% \\documentclass{comment}\n'
                  '\\documentclass[12pt,a4paper]{ctexart}\n'
                  '\\documentclass{other}')
        self.assertEqual(ps.parse_documentclass(source), 'ctexart')
        self.assertIsNone(ps.parse_documentclass('\\documentclass{../evil}'))
        self.assertIsNone(ps.parse_documentclass('no class here'))

    def test_prepare_shadow_injects_at_the_top_and_preserves_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = os.path.join(tmp, 'main.tex')
            with open(tex, 'w', encoding='utf-8') as handle:
                handle.write('\\documentclass{article}\n')
            original = b'\xef\xbb\xbf\\ProvidesClass{article}\n'
            with mock.patch.object(ps, '_locate_tex_class',
                                   return_value=original), \
                    mock.patch.object(ps, '_diff_shadow_cache_root',
                                      return_value=tmp):
                shadow = ps.prepare_diff_shadow(tex)
                self.assertIsNotNone(shadow)
                target = os.path.join(shadow, 'article.cls')
                with open(target, 'rb') as handle:
                    content = handle.read()
                self.assertTrue(content.startswith(b'\xef\xbb\xbf\\makeatletter'))
                self.assertIn(b'\\DIFaddtex', content)
                self.assertTrue(content.endswith(original[3:]))
                # 幂等：再次准备不改变结果。
                self.assertEqual(ps.prepare_diff_shadow(tex), shadow)
                with open(target, 'rb') as handle:
                    self.assertEqual(handle.read(), content)

    def test_prepare_shadow_returns_none_when_class_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            tex = os.path.join(tmp, 'main.tex')
            with open(tex, 'w', encoding='utf-8') as handle:
                handle.write('\\documentclass{article}\n')
            with mock.patch.object(ps, '_locate_tex_class', return_value=None):
                self.assertIsNone(ps.prepare_diff_shadow(tex))

    def test_watch_env_prepends_shadow_and_keeps_default_path(self):
        with mock.patch.object(ps, 'build_env', lambda: {}), \
                mock.patch.object(ps.os, 'pathsep', ':'):
            self.assertEqual(ps.PhitexSession._watch_env('/shadow')['TEXINPUTS'],
                             '/shadow:')
        with mock.patch.object(ps, 'build_env',
                               lambda: {'TEXINPUTS': '.:~/texmf/:'}), \
                mock.patch.object(ps.os, 'pathsep', ':'):
            self.assertEqual(ps.PhitexSession._watch_env('/shadow')['TEXINPUTS'],
                             '/shadow:.:~/texmf/:')
        with mock.patch.object(ps, 'build_env', lambda: {}):
            self.assertEqual(ps.PhitexSession._watch_env(None), {})

    def test_marker_records_the_watch_and_shadow_used(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ps, '_diff_shadow_cache_root',
                                  return_value=tmp):
            ps._write_shadow_marker('/proj/main.tex', 4321, '/cache/shadow')
            marker = ps._read_shadow_marker('/proj/main.tex')
            self.assertEqual(marker, {'pid': 4321, 'shadow': '/cache/shadow'})


class WatchShadowStartTest(unittest.TestCase):
    '''watch 必须带着影子 TEXINPUTS 起；复用的旧 watch 要换新。'''

    def _session(self):
        return ps.PhitexSession('/proj/main.tex', None, False)

    def test_start_passes_shadow_env_to_watch(self):
        popen, calls = fake_popen(0, 'started pid 4321 · viewer http://x/\n')
        session = self._session()
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner',
                                  return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env',
                                  lambda: {'TEXINPUTS': 'orig'}), \
                mock.patch.object(ps, 'prepare_diff_shadow',
                                  return_value='/cache/shadow'), \
                mock.patch.object(ps, '_write_shadow_marker') as marker:
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
            marker.assert_called_once_with('/proj/main.tex', 4321,
                                           '/cache/shadow')
        self.assertEqual(session._diff_shadow_dir, '/cache/shadow')
        self.assertEqual(calls[0][1]['env']['TEXINPUTS'],
                         '/cache/shadow' + os.pathsep + 'orig')

    def test_reused_watch_without_shadow_is_restarted_with_it(self):
        replies = iter([
            (0, 'running pid 999 · viewer http://x/\n'),
            (0, ''),
            (0, 'started pid 1000 · viewer http://x/\n'),
        ])
        calls = []

        def popen(command, **kwargs):
            calls.append((command, kwargs))
            return FakeProcess(*next(replies))

        session = self._session()
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner',
                                  return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}), \
                mock.patch.object(ps, 'prepare_diff_shadow',
                                  return_value='/cache/shadow'), \
                mock.patch.object(ps, '_watch_shadow_state',
                                  return_value=False), \
                mock.patch.object(ps, '_write_shadow_marker'):
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
        self.assertEqual(session.pid, 1000)
        self.assertEqual(session._diff_shadow_dir, '/cache/shadow')
        self.assertEqual(calls[1][0][1:5], ['session', 'stop', '--session', '999'])
        self.assertIn('-y', calls[1][0])
        self.assertIn('/cache/shadow', calls[2][1]['env']['TEXINPUTS'])

    def test_reused_watch_that_cannot_be_replaced_falls_back(self):
        replies = iter([
            (0, 'running pid 999 · viewer http://x/\n'),
            (0, ''),
            (0, 'running pid 999 · viewer http://x/\n'),
        ])

        def popen(command, **kwargs):
            return FakeProcess(*next(replies))

        session = self._session()
        with mock.patch.object(ps, 'shutil') as which, \
                mock.patch.object(ps.PhitexSession, '_scope_runner',
                                  return_value=None), \
                mock.patch.object(ps, 'popen_no_window', popen), \
                mock.patch.object(ps, 'build_env', lambda: {}), \
                mock.patch.object(ps, 'prepare_diff_shadow',
                                  return_value='/cache/shadow'), \
                mock.patch.object(ps, '_watch_shadow_state',
                                  return_value=False), \
                mock.patch.object(ps, '_write_shadow_marker') as marker:
            which.which.return_value = '/usr/bin/phitex'
            self.assertTrue(session.start())
            marker.assert_not_called()
        self.assertEqual(session.pid, 999)
        self.assertIsNone(session._diff_shadow_dir)


if __name__ == '__main__':
    unittest.main()
