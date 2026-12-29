#!/usr/bin/env python3
# coding: utf-8
#
# 预览分段控件的 diff 档：模式切换、按 name 定位、回落同步。
#
# 两条硬约束（都是踩过的坑）：
#   - 档位按 **name** 定位，不能按索引：diff 档是按需增删的，索引会漂移，
#     `set_active(2)` 曾经指 help，加一档就指到别处。
#   - diff 档亮着时内容必须真的是 diff PDF：结果被清、构建把视图顶回正式
#     PDF、diff PDF 打不开——任一情形都要把模式拨回 pdf，不能让档位说谎。
#   - 档位本身**常驻**（跟着"文档能不能产出 PDF"走，不跟结果走）：没有
#     结果时进入的是空状态页（带取基线入口），不是被静默弹回 pdf。
#
# presenter 方法用 ast 抽取到假对象上测（同 test_change_highlight 的范式），
# 不构造真 GTK widget；档位增删（Adw.ToggleGroup 是真 widget）在
# test_preview_diff_toggle.py 里做有显示守卫的测试。

import ast
import builtins
import os
import types
import unittest
from pathlib import Path
from unittest import mock

# presenter 的方法体里有 _() 翻译调用（运行时由启动脚本注入 builtins）。
# 这里补一个恒等注入，与 tests/python 下其它提取方法体的用例一致。
builtins._ = getattr(builtins, '_', lambda message: message)
builtins._ngettext = getattr(
    builtins, '_ngettext', lambda s, p, n: s if n == 1 else p)

ROOT = Path(__file__).resolve().parents[2]
PRESENTER = 'setzer/workspace/preview_panel/preview_panel_presenter.py'

METHODS = ['set_mode', '_target_preview', '_sync_mode_switch',
           '_on_mode_switch_changed', 'on_diff_state_changed',
           'on_diff_position_changed',
           '_sync_diff_navigator', 'on_diff_nav_previous', 'on_diff_nav_next',
           '_diff_document_supported', '_sync_diff_toggle_visibility',
           '_target_document', '_target_diff_review',
           '_show_diff_empty', '_baseline_label', '_sync_diff_status',
           '_git_available', '_diff_unavailable_reason',
           'on_diff_set_baseline', 'on_diff_compare_head', 'on_diff_refresh',
           '_take_diff_baseline', '_request_diff_refresh',
           '_trigger_diff_refresh_build', '_report_refresh_outcome',
           '_report_baseline_failure', '_sync_diff_unread',
           '_result_identity', '_start_diff_refresh',
           '_typeset_diff_available', '_is_realtime_compare',
           '_diff_support_for', 'on_diff_accept_current',
           '_reset_accepted_preview_state', '_sync_diff_view_switch',
           '_on_diff_view_switch_changed', 'set_diff_preview_mode',
           'on_accepted_preview_failed', 'leave_accepted_preview',
           '_restore_full_diff_result', 'on_diff_accept_all',
           '_compared_without_visible_changes']


def load_methods(relative_path, class_name, method_names, namespace):
    '''把类里的若干方法 exec 进 namespace 并返回，供拼装假类使用。'''
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    found = {}
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in method_names:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'),
                 namespace)
            found[node.name] = namespace[node.name]
    missing = set(method_names) - set(found)
    if missing:
        raise AssertionError('missing methods: {}'.format(sorted(missing)))
    return found


class FakeModeSwitch:
    '''Adw.ToggleGroup 的最小替身：按 name 增删与激活。'''

    def __init__(self, names=('pdf', 'snippet')):
        self.names = list(names)
        self.active_name = 'pdf'

    def get_toggle_by_name(self, name):
        return object() if name in self.names else None

    def set_active_name(self, name):
        if name not in self.names:
            raise AssertionError('set_active_name on unknown name: {}'.format(name))
        self.active_name = name

    def get_active_name(self):
        return self.active_name


class FakeButton:
    def __init__(self):
        self._handlers = {}

    def connect(self, signal, handler):
        self._handlers.setdefault(signal, []).append(handler)

    def set_sensitive(self, _val):
        pass


class FakeView:
    def __init__(self, names=('pdf', 'snippet')):
        self.mode_switch = FakeModeSwitch(names)
        self.diff_view_switch = FakeModeSwitch(('full', 'accepted'))
        self.diff_view_switch_visible = False
        self.diff_view_switch_sensitive = True
        self.diff_toggle_visible = False
        self.diff_end_visible = False
        self.diff_end_requests = []
        self.diff_nav_visible = False
        self.diff_nav_state = None
        self.diff_nav_handlers = None
        self.diff_nav_buttons_visible = True
        self.diff_accept_all_state = (False, '', '')
        self.diff_accept_all_handler = None
        self.diff_refreshing = False
        self.diff_refresh_button_visible = False
        self.diff_refresh_button = FakeButton()

    def set_diff_refresh_button_visible(self, visible):
        self.diff_refresh_button_visible = bool(visible)

    def set_diff_toggle_visible(self, visible):
        self.diff_toggle_visible = visible
        if visible and 'diff' not in self.mode_switch.names:
            self.mode_switch.names.append('diff')
        elif not visible and 'diff' in self.mode_switch.names:
            self.mode_switch.names.remove('diff')

    def set_diff_nav_visible(self, visible):
        self.diff_nav_visible = visible

    def set_diff_nav_buttons_visible(self, visible):
        self.diff_nav_buttons_visible = bool(visible)

    def set_diff_accept_all(self, visible, label='', tooltip=''):
        self.diff_accept_all_state = (bool(visible), label, tooltip)

    def set_diff_accept_all_handler(self, handler):
        self.diff_accept_all_handler = handler

    def set_diff_nav_state(self, index, total, accepted_mode=False):
        self.diff_nav_state = (index, total)
        self.diff_nav_accepted_mode = accepted_mode

    def set_diff_nav_handlers(self, previous, next_):
        self.diff_nav_handlers = (previous, next_)

    def set_diff_refreshing(self, refreshing):
        self.diff_refreshing = refreshing

    def set_diff_source_hint(self, text):
        self.diff_source_hint = text

    def set_diff_unread(self, unread):
        self.diff_unread = bool(unread)

    def set_diff_count(self, count, accepted=False):
        self.diff_count = count
        self.diff_count_accepted = accepted

    def set_diff_view_switch_visible(self, visible):
        self.diff_view_switch_visible = bool(visible)

    def set_diff_view_switch_sensitive(self, sensitive):
        self.diff_view_switch_sensitive = bool(sensitive)

    def set_diff_view_mode(self, mode):
        self.diff_view_switch.set_active_name(mode)

    def click_diff_nav_previous(self):
        self.diff_nav_handlers[0]()

    def click_diff_nav_next(self):
        self.diff_nav_handlers[1]()


class FakePreview:
    def __init__(self, diff_result=None):
        self.diff_result = diff_result
        self.showing_diff_pdf = False
        self.show_diff_calls = 0
        self.show_main_calls = 0
        # diff 导航器用：矩形列表与其下标（真 Preview 的对应字段）。
        self.diff_rectangles = []
        self.diff_change_index = None
        self.step_calls = []
        self.diff_accepted_blocks = set()
        self.diff_undecided_blocks = set()
        self.diff_show_accepted = False
        # 模拟 "diff PDF 打不开" 的失败模式：show_diff_pdf 不置位。
        self.show_diff_succeeds = True

    @property
    def diff_result_usable(self):
        # 与 Preview.diff_result_usable 同语义（失败结果不算可看）。
        result = self.diff_result
        return result is not None and not result.get('failed')

    # 空状态页的落地标记（真 Preview 上的对应字段/方法）。
    diff_empty_shown = False
    pdf_filename = None

    @property
    def diff_text_only(self):
        # 文本降级：结果里没有 PDF（source='text'）。
        return bool(self.diff_result and self.diff_result.get('text_only'))
    diff_owner_filter = 'all'
    diff_refreshing_flag = False

    def end_diff_refresh(self):
        pass

    empty_states = None

    def show_diff_empty(self, has_baseline=False, baseline_label=None,
                        head_available=True, reason=None, handlers=None,
                        matches_baseline=False, text_mode=False,
                        no_visible_changes=False):
        # 真 Preview.show_diff_empty 的收窄替身：presenter 只通过它落地。
        if self.empty_states is None:
            self.empty_states = []
        self.empty_states.append(dict(has_baseline=has_baseline,
                                      baseline_label=baseline_label,
                                      head_available=head_available,
                                      reason=reason,
                                      matches_baseline=matches_baseline,
                                      no_visible_changes=no_visible_changes,
                                      text_mode=text_mode))
        self.diff_empty_shown = True

    @property
    def diff_refreshing(self):
        return self.diff_refreshing_flag

    def visible_diff_rectangles(self):
        return list(self.diff_rectangles)

    def visible_change_count(self):
        return len(self.diff_rectangles)

    def owner_counts(self):
        counts = {'agent': 0, 'you': 0, 'mixed': 0, 'external': 0, 'unknown': 0}
        for rectangle in self.diff_rectangles:
            owner = rectangle.get('owner') or 'unknown'
            counts[owner] = counts.get(owner, 0) + 1
        return counts

    def set_diff_owner_filter(self, owner_filter):
        self.diff_owner_filter = owner_filter
        return True

    def set_diff_result(self, result):
        self.diff_result = result
        self.result_sets = getattr(self, 'result_sets', 0) + 1

    def set_diff_show_accepted(self, show):
        self.diff_show_accepted = bool(show)

    def begin_diff_refresh(self):
        self.refreshing_started = True

    def show_diff_pdf(self):
        self.show_diff_calls += 1
        if self.show_diff_succeeds and self.diff_result is not None:
            self.showing_diff_pdf = True
            self.diff_empty_shown = False
            self.diff_rectangles = list(self.diff_result.get('rectangles') or [])
            if self.diff_rectangles and self.diff_change_index is None:
                self.diff_change_index = 0

    def show_main_pdf(self):
        self.show_main_calls += 1
        self.showing_diff_pdf = False
        self.diff_rectangles = []

    def step_diff_change(self, delta):
        self.step_calls.append(delta)
        total = len(self.diff_rectangles)
        if not total:
            return False
        current = self.diff_change_index if isinstance(self.diff_change_index, int) else 0
        self.diff_change_index = max(0, min(current + delta, total - 1))
        return True


class FakeDiffEmpty:
    '''空状态页：只记最后一次 set_state 的参数。'''

    def __init__(self):
        self.states = []

    def set_handlers(self, set_baseline, compare_head, refresh):
        self.handlers = (set_baseline, compare_head, refresh)

    def set_state(self, has_baseline, baseline_label=None, head_available=True,
                  reason=None, matches_baseline=False,
                  no_visible_changes=False):
        self.states.append(dict(has_baseline=has_baseline,
                                baseline_label=baseline_label,
                                head_available=head_available,
                                reason=reason,
                                matches_baseline=matches_baseline,
                                no_visible_changes=no_visible_changes))


class FakeActions:
    def __init__(self):
        self.update_calls = 0
        # _start_diff_refresh 在没有 PDF 时会激活 'build' 动作。
        self.actions = {'build': mock.Mock()}

    def update_actions(self):
        self.update_calls += 1


class FakeWorkspace:
    def __init__(self, preview):
        self._preview = preview
        self.actions = FakeActions()
        self.preview_calls = []
        # 空状态页要读偏好（开关关了就写明原因）与文档列表。
        self.settings = mock.Mock()
        self.settings.get_value.return_value = True

    def get_preview_target_document(self):
        if self._preview is None:
            return None
        document = mock.Mock(preview=self._preview)
        document.is_latex_document.return_value = True
        document.get_filename.return_value = '/tmp/e2e-diff/main.tex'
        # 空状态页会问 DiffReview 有没有基线：默认没有（显式给 False，
        # 否则 Mock 属性是真值，会走"已取基线"分支）。
        diff_review = mock.Mock(has_baseline=False, baseline_source=None)
        diff_review.matches_current_text.return_value = False
        diff_review.compared_without_visible_changes.return_value = False
        diff_review.full_result_ready.return_value = False
        diff_review.full_result.return_value = None
        document.build_system = mock.Mock(diff_review=diff_review)
        return document

    def set_show_preview(self, *args):
        self.preview_calls.append(args)

    def get_all_documents(self):
        return []


class FakePresenter:
    '''由抽取出来的真方法 + 最小桩组成的假 presenter。'''

    def __init__(self, preview, names=('pdf', 'snippet')):
        self.mode = 'pdf'
        self._diff_seen_result = None
        self.view = FakeView(names)
        self.workspace = FakeWorkspace(preview)
        self._syncing_mode_switch = False
        self._entering_diff = False
        self.diff_preview_mode = 'full'
        self._syncing_diff_view_switch = False
        self._diff_view_document = None
        self.preview_document_calls = []
        self.update_buttons_calls = 0
        self.document = self.workspace.get_preview_target_document()
        self.view.diff_empty = FakeDiffEmpty()
        # 真 presenter 在 __init__ 里就备好这三个回调；桩同样要备。
        # 用类级惰性 property：__init__ 执行时方法还没挂上来（文件末尾的
        # setattr 循环在后），直接取会 AttributeError。
        type(self)._diff_empty_handlers = property(
            lambda this: (this.on_diff_set_baseline, this.on_diff_compare_head,
                          this.on_diff_refresh))
        self.view.set_diff_nav_handlers(self.on_diff_nav_previous, self.on_diff_nav_next)

    def _typeset_diff_available(self):
        # 桩环境没有真实 PhiTeX；这里假定可用（档位逻辑才是被测对象）。
        return True

    def get_mode(self):
        return self.mode

    def set_preview_document(self):
        self.preview_document_calls.append(self.mode)

    def update_buttons(self):
        # 真实现里还管着一堆工具栏按钮的显隐；这里只数调用，
        # 导航器的效果由 set_mode/on_diff_state_changed 自己触发。
        self.update_buttons_calls += 1

    def _sync_mode_action_state(self):
        pass


for _name, _fn in load_methods(PRESENTER, 'PreviewPanelPresenter', METHODS, {}).items():
    setattr(FakePresenter, _name, _fn)

# 上面把真实方法挂上来了（含 _typeset_diff_available），会覆盖桩。
# 档位逻辑才是被测对象，引擎可用性统一假定为 True。
FakePresenter._typeset_diff_available = staticmethod(lambda: True)


DIFF_RESULT = {'rectangles': [], 'changes': [], 'pdf': '/tmp/x-diff.pdf', 'pages': 2,
               'change_count': 3}
DIFF_RECT_1 = {'page': 1, 'h': 10, 'v': 20, 'width': 30, 'height': 5, 'kind': 'add', 'n': 1}
DIFF_RECT_2 = {'page': 2, 'h': 10, 'v': 40, 'width': 30, 'height': 5, 'kind': 'del', 'n': 2}
NAV_RESULT = dict(DIFF_RESULT, rectangles=[DIFF_RECT_1, DIFF_RECT_2], change_count=2)


class SetModeDiffTest(unittest.TestCase):

    def test_pdf_to_diff_shows_diff_pdf(self):
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(preview.show_diff_calls, 1)
        self.assertTrue(preview.showing_diff_pdf)
        self.assertEqual(presenter.view.mode_switch.active_name, 'diff')
        # diff 档不换 stack 子页：不走 set_preview_document。
        self.assertEqual(presenter.preview_document_calls, [])

    def test_diff_to_pdf_restores_main_pdf_and_keeps_result(self):
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        presenter.set_mode('pdf')
        self.assertEqual(presenter.mode, 'pdf')
        self.assertEqual(preview.show_main_calls, 1)
        self.assertFalse(preview.showing_diff_pdf)
        # 结果保留：切走只是去看别的内容，不是放弃审阅。
        self.assertIs(preview.diff_result, DIFF_RESULT)

    def test_diff_without_result_shows_empty_state(self):
        '''没有结果时**留在** diff 档，显示空状态与取基线入口。

        旧版本在这里静默弹回 pdf，于是"点了没反应"——档位与内容对不上。
        '''
        preview = FakePreview(None)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        self.assertEqual(presenter.mode, 'diff')
        # show_diff_pdf 会被调一次，但没有结果它什么都不做（也不置位）。
        self.assertFalse(preview.showing_diff_pdf)
        self.assertEqual(len(preview.empty_states), 1)
        self.assertFalse(preview.empty_states[0]['has_baseline'])

    def test_unopenable_diff_shows_empty_state(self):
        preview = FakePreview(DIFF_RESULT)
        preview.show_diff_succeeds = False
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        # diff PDF 打不开：不进"亮着但没有内容"的状态，而是落到空状态页
        # 说明原因（档位本身仍在该档，用户能读到解释）。
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(presenter.view.mode_switch.active_name, 'diff')
        self.assertEqual(len(preview.empty_states), 1)

    def test_entering_diff_creates_missing_toggle(self):
        # 面板还没建过 diff 档（例如结果送达时面板没连着）：set_mode 要
        # 自己补档位，否则 _sync_mode_switch 会把它降级回 pdf。
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview, names=('pdf', 'snippet'))
        self.assertNotIn('diff', presenter.view.mode_switch.names)
        presenter.set_mode('diff')
        self.assertIn('diff', presenter.view.mode_switch.names)
        self.assertEqual(presenter.mode, 'diff')

    def test_snippet_to_diff_switches_without_touching_stack(self):
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.mode = 'snippet'
        presenter.set_mode('diff')
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(preview.show_diff_calls, 1)


class SyncModeSwitchTest(unittest.TestCase):

    def test_name_based_sync(self):
        presenter = FakePresenter(FakePreview(DIFF_RESULT))
        presenter.mode = 'snippet'
        presenter._sync_mode_switch()
        self.assertEqual(presenter.view.mode_switch.active_name, 'snippet')

    def test_missing_diff_toggle_downgrades_to_pdf(self):
        # 档位不在时 set_active_name 会对未知名字打 CRITICAL 并拒绝，所以
        # 必须先在 _sync_mode_switch 里降级——这条兜住"结果已清但档位还没
        # 被移除"的窗口期。
        presenter = FakePresenter(FakePreview(DIFF_RESULT), names=('pdf', 'snippet'))
        presenter.mode = 'diff'
        presenter._sync_mode_switch()
        self.assertEqual(presenter.mode, 'pdf')
        self.assertEqual(presenter.view.mode_switch.active_name, 'pdf')


class ModeSwitchChangedTest(unittest.TestCase):

    def test_help_by_name_is_a_legacy_fallback(self):
        # 帮助已迁到独立参考资料窗口，分段控件里不再有 help 档：收到遗留的
        # 'help' 名字时拨回当前模式即可，不能再去切右栏（那里只剩预览）。
        presenter = FakePresenter(FakePreview(DIFF_RESULT))
        presenter.view.mode_switch.active_name = 'help'
        presenter._on_mode_switch_changed(presenter.view.mode_switch, None)
        self.assertEqual(presenter.workspace.preview_calls, [])
        # 拨回当前模式，恒有一档亮着。
        self.assertEqual(presenter.view.mode_switch.active_name, 'pdf')

    def test_no_active_falls_back_to_current(self):
        presenter = FakePresenter(FakePreview(DIFF_RESULT))
        presenter.mode = 'snippet'
        presenter.view.mode_switch.active_name = None
        presenter._on_mode_switch_changed(presenter.view.mode_switch, None)
        self.assertEqual(presenter.view.mode_switch.active_name, 'snippet')

    def test_diff_name_routes_to_set_mode(self):
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.view.set_diff_toggle_visible(True)
        presenter.view.mode_switch.active_name = 'diff'
        presenter._on_mode_switch_changed(presenter.view.mode_switch, None)
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(preview.show_diff_calls, 1)

    def test_syncing_flag_swallows_callback(self):
        presenter = FakePresenter(FakePreview(DIFF_RESULT))
        presenter._syncing_mode_switch = True
        presenter.view.mode_switch.active_name = 'snippet'
        presenter._on_mode_switch_changed(presenter.view.mode_switch, None)
        self.assertEqual(presenter.mode, 'pdf')


class DiffStateChangedTest(unittest.TestCase):

    def test_result_gone_keeps_toggle_and_shows_empty(self):
        '''结果被清不等于入口消失：档位常驻，内容换成空状态。'''
        preview = FakePreview(None)
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter.view.set_diff_toggle_visible(True)
        presenter.on_diff_state_changed(preview)
        self.assertTrue(presenter.view.diff_toggle_visible)
        self.assertEqual(presenter.mode, 'pdf')

    def test_empty_state_result_does_not_bounce_to_pdf(self):
        '''用户停在 Diff 空状态页时结果送达：保持在 Diff 档，不 show_main。'''
        preview = FakePreview(DIFF_RESULT)
        preview.diff_empty_shown = True
        preview.showing_diff_pdf = False
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter._entering_diff = False
        presenter.on_diff_state_changed(preview)
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(preview.show_main_calls, 0)

    def test_empty_state_zero_result_stays_in_diff(self):
        '''零改动/结果被清时，空状态页留着并刷新文案，不该弹回 PDF。'''
        preview = FakePreview(None)
        preview.diff_empty_shown = True
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter._entering_diff = False
        presenter.on_diff_state_changed(preview)
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(preview.show_main_calls, 0)
        self.assertIsNotNone(preview.empty_states)

    def test_view_kicked_back_keeps_result_but_mode_pdf(self):
        # 新构建把视图顶回正式 PDF：档位保留（可再切回去），模式落回 pdf。
        preview = FakePreview(DIFF_RESULT)
        preview.showing_diff_pdf = False
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter.view.set_diff_toggle_visible(True)
        presenter.on_diff_state_changed(preview)
        self.assertTrue(presenter.view.diff_toggle_visible)
        self.assertEqual(presenter.mode, 'pdf')
        self.assertEqual(presenter.view.mode_switch.active_name, 'pdf')

    def test_staying_in_diff_view_is_noop(self):
        preview = FakePreview(DIFF_RESULT)
        preview.showing_diff_pdf = True
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter.view.set_diff_toggle_visible(True)
        presenter.on_diff_state_changed(preview)
        self.assertEqual(presenter.mode, 'diff')
        self.assertEqual(preview.show_main_calls, 0)

    def test_pdf_mode_keeps_mode(self):
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.on_diff_state_changed(preview)
        self.assertEqual(presenter.mode, 'pdf')

    def test_clear_baseline_action_clears_result_then_baseline(self):
        '''Clear baseline 是唯一"丢弃历史"的入口：先清结果再清基线。'''
        preview = FakePreview(DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        preview.end_diff_review = mock.Mock(
            side_effect=lambda: setattr(preview, 'diff_result', None))
        diff_review = mock.Mock()
        presenter._target_diff_review = lambda: diff_review
        presenter._show_diff_empty = mock.Mock()

        from setzer.workspace.actions import actions as actions_module
        obj = actions_module.Actions.__new__(actions_module.Actions)
        obj.workspace = presenter.workspace
        obj.main_window = mock.Mock()
        obj._diff_presenter = lambda: presenter
        actions_module.Actions.clear_diff_baseline(obj)

        preview.end_diff_review.assert_called_once()
        diff_review.clear_baseline.assert_called_once()


class ToggleViewGuardTest(unittest.TestCase):
    '''view 侧档位增删的结构守护。

    Adw.ToggleGroup 是真 widget，无显示环境构造会段错误（见项目里 GTK
    headless 的教训），所以这里只钉住两条约定，行为由上面的假对象测试覆盖：
    档位必须按 name 增删、presenter 不许再按索引路由档位。
    '''

    def test_diff_toggle_is_built_statically(self):
        '''挡位在构造时建好，运行时只置灰、不增删。

        动态 add 之后 Adw.ToggleGroup 不会重新测量胶囊底板，第 4 档会带着
        选中底"悬"在底板之外（截图实测过）。所以这里钉住：构造期 add 一个
        name='diff' 的档位，而 set_diff_toggle_visible 只 set_enabled。
        '''
        source = (ROOT / 'setzer/workspace/preview_panel/preview_panel_viewgtk.py').read_text(
            encoding='utf-8')
        self.assertIn("name='diff'", source)
        start = source.index('def set_diff_toggle_visible')
        end = source.index('def set_diff_refreshing', start)
        body = source[start:end]
        self.assertIn('set_enabled', body)
        # 运行时不许再增删（mode_switch.add / .remove 只该出现在构造里）
        self.assertNotIn('mode_switch.add(', body)
        self.assertNotIn('mode_switch.remove(', body)

    def test_presenter_has_no_index_routing(self):
        source = (ROOT / PRESENTER).read_text(encoding='utf-8')
        # 加档前的写法：set_active(0 if ... else 1) 与 active == 2 指 help。
        # 它们会随 diff 档增删而错位，任何回归都该在这里被拦下。
        self.assertNotIn('set_active(0 if', source)
        self.assertNotIn('active == 2', source)
        self.assertIn('set_active_name', source)
        self.assertIn('get_active_name', source)

    def test_diff_mode_hides_irrelevant_tools(self):
        '''diff 档收缩工具栏：放大镜与 detach 都不该在 diff 视图里出现
        （空间让给改动导航器）。主题着色/外部查看器已移入右键菜单，
        不再随档位显隐。'''
        source = (ROOT / PRESENTER).read_text(encoding='utf-8')
        self.assertIn('hide_for_mode = snippet_mode or diff_mode', source)
        self.assertIn('self._set_tool_item_visible(\n            self.view.magnifier_toggle, not hide_for_mode)',
                      source)
        self.assertIn('and not diff_mode', source)

    def test_view_has_diff_navigator(self):
        source = (ROOT / 'setzer/workspace/preview_panel/preview_panel_viewgtk.py').read_text(
            encoding='utf-8')
        self.assertIn('self.diff_nav = Gtk.Box', source)
        self.assertIn('Gtk.Orientation.VERTICAL', source)
        self.assertIn('go-up-symbolic', source)
        self.assertIn('go-down-symbolic', source)
        self.assertIn('preview-diff-controls', source)
        self.assertIn('self.stack_overlay.add_overlay(self.diff_nav_group)', source)
        self.assertIn('def set_diff_nav_state', source)
        # Gtk4 的 can-target=False 会连同子控件一起排除在拾取之外，
        # 悬浮导航容器不能设，否则三个按钮全部点不动。
        self.assertNotIn('self.diff_nav.set_can_target(False)', source)


class DiffNavigatorTest(unittest.TestCase):
    '''工具栏改动导航器：显隐、计数、上下切换的路由。'''

    def test_navigator_shows_with_state_on_diff_entry(self):
        preview = FakePreview(NAV_RESULT)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        self.assertTrue(presenter.view.diff_nav_visible)
        # show_diff_pdf 落第一处 → 计数 1/2。
        self.assertEqual(presenter.view.diff_nav_state, (0, 2))

    def test_navigator_hidden_outside_diff_mode(self):
        preview = FakePreview(NAV_RESULT)
        presenter = FakePresenter(preview)
        presenter.on_diff_state_changed(preview)
        self.assertFalse(presenter.view.diff_nav_visible)

    def test_navigator_hidden_when_diff_pdf_unopenable(self):
        # diff PDF 打不开：落到空状态，计数器跟着收（别给一个指不了
        # 任何东西的死按钮）。
        preview = FakePreview(NAV_RESULT)
        preview.show_diff_succeeds = False
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        self.assertFalse(presenter.view.diff_nav_visible)

    def test_prev_next_route_to_preview(self):
        preview = FakePreview(NAV_RESULT)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        presenter.view.click_diff_nav_next()
        presenter.view.click_diff_nav_previous()
        self.assertEqual(preview.step_calls, [1, -1])
        self.assertTrue(preview.diff_change_index in (0, 1))

    def test_position_change_resyncs_state(self):
        preview = FakePreview(NAV_RESULT)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        preview.diff_change_index = 1
        presenter.on_diff_position_changed(preview)
        self.assertEqual(presenter.view.diff_nav_state, (1, 2))

    def test_leaving_diff_hides_navigator(self):
        preview = FakePreview(NAV_RESULT)
        presenter = FakePresenter(preview)
        presenter.set_mode('diff')
        self.assertTrue(presenter.view.diff_nav_visible)
        presenter.set_mode('pdf')
        self.assertFalse(presenter.view.diff_nav_visible)


class RealToggleGroupTest(unittest.TestCase):
    '''真实 Adw.ToggleGroup 上的档位数与激活（需显示环境，无显示则跳过）。

    这条替代"看截图数图标"：截图上 4 档的图标只有几像素，视觉判读反复
    出错（实测被读成 3/4/5/7 个、第 1/2/4 个高亮），而控件状态是确定的。
    '''

    def setUp(self):
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        from gi.repository import Gdk, Gtk
        Gtk.init()
        if Gdk.Display.get_default() is None:
            self.skipTest('no display')

    def test_three_toggles_and_diff_activates(self):
        import builtins
        builtins._ = getattr(builtins, '_', lambda message: message)
        from setzer.workspace.preview_panel.preview_panel_viewgtk import (
            PreviewPanelView)
        view = PreviewPanelView()
        group = view.mode_switch
        names = [group.get_toggle(i).get_name()
                 for i in range(group.get_n_toggles())]
        # 右栏只剩三档：PDF / TikZ 片段 / Diff。帮助是独立窗口，不占档位。
        self.assertEqual(names, ['pdf', 'snippet', 'diff'])
        group.set_active_name('diff')
        self.assertEqual(group.get_active_name(), 'diff')
        self.assertEqual(group.get_active(), 2)

    def test_diff_toggle_can_be_disabled_without_removal(self):
        import builtins
        builtins._ = getattr(builtins, '_', lambda message: message)
        from setzer.workspace.preview_panel.preview_panel_viewgtk import (
            PreviewPanelView)
        view = PreviewPanelView()
        view.set_diff_toggle_visible(False)
        group = view.mode_switch
        # 不增删：档位仍在，只是被禁用。
        self.assertEqual(group.get_n_toggles(), 3)
        self.assertFalse(group.get_toggle_by_name('diff').get_enabled())
        view.set_diff_toggle_visible(True)
        self.assertTrue(group.get_toggle_by_name('diff').get_enabled())


class DiffBadgeGeometryTest(unittest.TestCase):
    '''“有新改动”圆点必须落在 Diff 档图标的右上角。

    历史缺陷：位置按 count - 2 推算（Help 迁出后剩三档，圆点落到了
    snippet 的图片图标上），而且画在该档正上方而不是图标右上角。
    '''

    def _draw(self, names, width=300, height=40):
        namespace = {
            'UIZoomManager': types.SimpleNamespace(
                scale_px=lambda value: value),
            'ColorManager': types.SimpleNamespace(main_window=None),
        }
        load_methods(
            'setzer/workspace/preview_panel/preview_panel_viewgtk.py',
            'PreviewPanelView', ['_draw_diff_badge', '_diff_toggle_index'],
            namespace)
        group = types.SimpleNamespace(
            get_n_toggles=lambda: len(names),
            get_toggle=lambda index: types.SimpleNamespace(
                get_name=lambda: names[index]))
        calls = []

        class FakeContext:
            def arc(self, x, y, radius, start, end):
                calls.append((x, y, radius))

            def set_source_rgba(self, *args):
                pass

            def fill(self):
                pass

        view = types.SimpleNamespace(
            mode_switch=group, _MODE_TOGGLE_ICON_SIZE=16)
        view._diff_toggle_index = types.MethodType(
            namespace['_diff_toggle_index'], view)
        namespace['_draw_diff_badge'](
            view, None, FakeContext(), width, height)
        return calls

    def test_badge_anchors_to_diff_icon_top_right(self):
        # 三档等宽 100px：Diff 是第 3 档（中心 x=250），16px 图标右上角为
        # (258, height/2 - 8) = (258, 12)。
        self.assertEqual(self._draw(['pdf', 'snippet', 'diff']),
                         [(258.0, 12.0, 4.0)])

    def test_badge_follows_diff_by_name_not_index_from_end(self):
        # Diff 排在第一档时圆点也要跟过去，不能仍按「倒数第二档」落点。
        self.assertEqual(self._draw(['diff', 'pdf', 'snippet']),
                         [(58.0, 12.0, 4.0)])

    def test_no_diff_toggle_draws_nothing(self):
        self.assertEqual(self._draw(['pdf', 'snippet']), [])


class PreviewDiffSaveScopeTest(unittest.TestCase):
    '''取基线 / 手动刷新前要把整个工程的未保存缓冲区落盘。'''

    def test_compare_failure_empty_state_is_not_no_changes(self):
        preview = FakePreview()
        presenter = FakePresenter(preview)
        review = mock.Mock(has_baseline=True, baseline_source=None)
        review.matches_current_text.return_value = True
        review.compared_without_visible_changes.return_value = False
        review.last_compare_failed = True
        review.last_compare_errors = []
        review.typeset_diff_support.return_value = (True, None)
        presenter._target_diff_review = lambda: review
        presenter._show_diff_empty(preview)
        state = preview.empty_states[-1]
        self.assertFalse(state['matches_baseline'])
        self.assertFalse(state['no_visible_changes'])
        self.assertIn('Failed to typeset the diff', state['reason'])

    def test_failed_diff_result_shows_detail_and_avoids_no_changes_state(self):
        preview = FakePreview()
        preview.diff_result = {'failed': True}
        preview.diff_failure_detail = 'diff.tex:405: Package pgfkeys Error'
        presenter = FakePresenter(preview)
        review = mock.Mock(has_baseline=True, baseline_source=None)
        review.matches_current_text.return_value = True
        review.compared_without_visible_changes.return_value = False
        review.last_compare_failed = False
        review.typeset_diff_support.return_value = (True, None)
        presenter._target_diff_review = lambda: review
        presenter._show_diff_empty(preview)
        state = preview.empty_states[-1]
        self.assertFalse(state['matches_baseline'])
        self.assertFalse(state['no_visible_changes'])
        self.assertIn('Package pgfkeys Error', state['reason'])

    def test_typeset_identical_after_source_change_is_reported(self):
        '''源码相对基线改了但排版零改动（如只改注释）：空状态要解释，
        不能说"等待构建"或"相对基线没改动"。'''
        preview = FakePreview()
        presenter = FakePresenter(preview)
        review = mock.Mock(has_baseline=True, baseline_source='ai')
        review.matches_current_text.return_value = False
        review.compared_without_visible_changes.return_value = True
        review.last_compare_failed = False
        review.typeset_diff_support.return_value = (True, None)
        presenter._target_diff_review = lambda: review
        presenter._show_diff_empty(preview)
        state = preview.empty_states[-1]
        self.assertFalse(state['matches_baseline'])
        self.assertTrue(state['no_visible_changes'])

    def test_take_baseline_saves_project_documents(self):
        preview = FakePreview()
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        document = presenter.workspace.get_preview_target_document()
        presenter.workspace.save_project_documents = mock.Mock()
        presenter.workspace.snapshot_diff_baseline = mock.Mock(
            return_value=(True, None))
        presenter._request_diff_refresh = mock.Mock()
        presenter._target_document = lambda: document
        presenter._target_preview = lambda: preview
        presenter._take_diff_baseline('manual')
        presenter.workspace.save_project_documents.assert_called_once_with(
            document)
        presenter.workspace.snapshot_diff_baseline.assert_called_once_with(
            document, source='manual')

    def test_manual_refresh_saves_project_documents_for_latexdiff(self):
        import tempfile
        handle, pdf_path = tempfile.mkstemp(suffix='.pdf')
        os.close(handle)
        self.addCleanup(os.remove, pdf_path)
        preview = FakePreview()
        preview.pdf_filename = pdf_path
        presenter = FakePresenter(preview)
        presenter.mode = 'pdf'
        document = presenter.workspace.get_preview_target_document()
        review = mock.Mock()
        review.is_realtime_diff = lambda: False
        review.request_manual_compare.return_value = 'started'
        presenter.workspace.save_project_documents = mock.Mock()
        presenter._target_document = lambda: document
        presenter._target_diff_review = lambda: review
        presenter._target_preview = lambda: preview
        presenter._request_diff_refresh.__globals__['os'] = os
        presenter._request_diff_refresh(notify=False)
        presenter.workspace.save_project_documents.assert_called_once_with(
            document)
        review.request_manual_compare.assert_called_once_with(pdf_path)

    def test_start_diff_refresh_uses_manual_request_for_latexdiff(self):
        '''进入 Diff / 基线前移的自动刷新：非实时后端也必须走手动比较。'''
        import tempfile
        handle, pdf_path = tempfile.mkstemp(suffix='.pdf')
        os.close(handle)
        self.addCleanup(os.remove, pdf_path)
        preview = FakePreview()
        preview.pdf_filename = pdf_path
        presenter = FakePresenter(preview)
        document = presenter.workspace.get_preview_target_document()
        review = mock.Mock()
        review.is_realtime_diff = lambda: False
        review.request_manual_compare.return_value = 'started'
        presenter.workspace.save_project_documents = mock.Mock()
        presenter._target_document = lambda: document
        presenter._target_diff_review = lambda: review
        presenter._target_preview = lambda: preview
        presenter._sync_diff_status = mock.Mock()
        presenter._start_diff_refresh.__globals__['os'] = os
        presenter._start_diff_refresh()
        presenter.workspace.save_project_documents.assert_called_once_with(
            document)
        review.request_manual_compare.assert_called_once_with(pdf_path)
        review.diff_after_build.assert_not_called()

    def test_start_diff_refresh_without_pdf_marks_manual_pending(self):
        '''无 PDF 时先记下手动比较意图，再触发构建。'''
        preview = FakePreview()
        preview.pdf_filename = None
        presenter = FakePresenter(preview)
        document = presenter.workspace.get_preview_target_document()
        review = mock.Mock()
        review.is_realtime_diff = lambda: False
        review.mark_manual_compare_pending = mock.Mock()
        presenter._target_document = lambda: document
        presenter._target_diff_review = lambda: review
        presenter._target_preview = lambda: preview
        presenter._sync_diff_status = mock.Mock()
        presenter._start_diff_refresh()
        review.mark_manual_compare_pending.assert_called_once_with()
        presenter.workspace.actions.actions['build'].activate.assert_called_once_with(
            None)

    def _phitex_no_session_refresh(self, build_state='idle'):
        import tempfile
        from setzer.document.diff_view import diff_review as diff_review_module
        handle, pdf_path = tempfile.mkstemp(suffix='.pdf')
        os.close(handle)
        self.addCleanup(os.remove, pdf_path)
        preview = FakePreview()
        preview.pdf_filename = pdf_path
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        document = presenter.workspace.get_preview_target_document()
        document.build_system.get_build_state.return_value = build_state
        review = mock.Mock()
        review.is_realtime_diff = lambda: True
        review.diff_after_build.return_value = diff_review_module.DIFF_NO_SESSION
        presenter.workspace.save_project_documents = mock.Mock()
        presenter._target_document = lambda: document
        presenter._target_diff_review = lambda: review
        presenter._target_preview = lambda: preview
        presenter._sync_diff_status = mock.Mock()
        toast = mock.Mock()
        presenter._request_diff_refresh.__globals__['toast'] = toast
        presenter._request_diff_refresh.__globals__['os'] = os
        return presenter, document, review, preview, toast, diff_review_module

    def test_manual_refresh_phitex_no_session_builds_once_instead_of_toast(self):
        '''PhiTeX 首次启动：旧 PDF 在、watch 未起时 Refresh 直接构建。'''
        presenter, _document, review, preview, toast, _module = (
            self._phitex_no_session_refresh())
        preview.diff_empty_shown = True
        presenter._request_diff_refresh(notify=True)
        review.diff_after_build.assert_called_once()
        presenter.workspace.actions.actions['build'].activate.assert_called_once_with(
            None)
        toast.show.assert_not_called()
        self.assertTrue(getattr(preview, 'refreshing_started', False))

    def test_manual_refresh_phitex_no_session_waits_for_running_build(self):
        '''构建在途时 Refresh 不重复触发构建，也不弹 toast。'''
        presenter, _document, _review, _preview, toast, _module = (
            self._phitex_no_session_refresh(
                build_state='building_in_progress'))
        presenter._request_diff_refresh(notify=True)
        presenter.workspace.actions.actions['build'].activate.assert_not_called()
        toast.show.assert_not_called()

    def test_manual_refresh_latexdiff_no_session_keeps_toast(self):
        '''非实时后端缺 latexdiff/编译器不是构建能解决的，仍提示原因。'''
        import tempfile
        from setzer.document.diff_view import diff_review as diff_review_module
        handle, pdf_path = tempfile.mkstemp(suffix='.pdf')
        os.close(handle)
        self.addCleanup(os.remove, pdf_path)
        preview = FakePreview()
        preview.pdf_filename = pdf_path
        presenter = FakePresenter(preview)
        document = presenter.workspace.get_preview_target_document()
        review = mock.Mock()
        review.is_realtime_diff = lambda: False
        review.request_manual_compare.return_value = diff_review_module.DIFF_NO_SESSION
        presenter.workspace.save_project_documents = mock.Mock()
        presenter._target_document = lambda: document
        presenter._target_diff_review = lambda: review
        presenter._target_preview = lambda: preview
        presenter._sync_diff_status = mock.Mock()
        toast = mock.Mock()
        presenter._request_diff_refresh.__globals__['toast'] = toast
        presenter._request_diff_refresh.__globals__['os'] = os
        presenter._request_diff_refresh(notify=True)
        presenter.workspace.actions.actions['build'].activate.assert_not_called()
        toast.show.assert_called_once()


if __name__ == '__main__':
    unittest.main()


class AcceptedViewSwitchTest(unittest.TestCase):
    '''Diff 档内部 Full / Accepted 切换器的状态与接线。'''

    def _presenter(self, result=None):
        preview = FakePreview(result if result is not None else DIFF_RESULT)
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter.view.mode_switch.names.append('diff')
        review = mock.Mock(has_baseline=True)
        review.full_result_ready.return_value = True
        review.full_result.return_value = DIFF_RESULT
        presenter._target_diff_review = lambda: review
        return presenter, preview, review

    def test_switch_is_visible_in_diff_with_usable_result(self):
        presenter, _preview, _review = self._presenter()
        presenter._sync_diff_status()
        self.assertTrue(presenter.view.diff_view_switch_visible)
        self.assertTrue(presenter.view.diff_view_switch_sensitive)
        self.assertEqual(presenter.view.diff_view_switch.active_name, 'full')

    def test_switch_to_accepted_switches_overlay_without_rebuild(self):
        presenter, preview, review = self._presenter()
        presenter.set_diff_preview_mode('accepted')
        self.assertEqual(presenter.diff_preview_mode, 'accepted')
        self.assertEqual(presenter.view.diff_view_switch.active_name, 'accepted')
        self.assertTrue(preview.diff_show_accepted)
        review.set_accepted_preview_active.assert_not_called()
        review.request_accepted_preview.assert_not_called()
        self.assertFalse(getattr(preview, 'refreshing_started', False))

    def test_switch_back_clears_overlay_flag_and_keeps_full_result(self):
        presenter, preview, review = self._presenter()
        presenter.diff_preview_mode = 'accepted'
        preview.diff_show_accepted = True
        presenter.set_diff_preview_mode('full')
        self.assertEqual(presenter.diff_preview_mode, 'full')
        self.assertFalse(preview.diff_show_accepted)
        self.assertEqual(preview.diff_result, DIFF_RESULT)
        review.set_accepted_preview_active.assert_not_called()

    def test_accepted_view_shows_accepted_hint_and_count(self):
        presenter, preview, _review = self._presenter()
        preview.showing_diff_pdf = True
        preview.diff_rectangles = [{'block_id': 'b1'}]
        presenter.diff_preview_mode = 'accepted'
        presenter._sync_diff_status()
        self.assertIn('accepted changes', presenter.view.diff_source_hint)
        self.assertTrue(presenter.view.diff_count_accepted)
        self.assertEqual(presenter.view.diff_count, 1)

    def test_leaving_diff_resets_accepted_flag(self):
        preview = FakePreview(DIFF_RESULT)
        preview.diff_show_accepted = True
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        presenter.view.mode_switch.names.append('diff')
        presenter.diff_preview_mode = 'accepted'
        presenter._diff_view_document = presenter._target_document()
        review = mock.Mock()
        presenter._target_diff_review = lambda: review
        presenter.set_mode('pdf')
        self.assertEqual(presenter.diff_preview_mode, 'full')
        self.assertFalse(preview.diff_show_accepted)


class DiffAcceptAllTest(unittest.TestCase):
    '''批量接受按钮：无待定也给、有待定时跳过并显示剩余数量。'''

    def _presenter(self, changes, undecided=()):
        result = dict(DIFF_RESULT, changes=list(changes))
        preview = FakePreview(result)
        preview.showing_diff_pdf = True
        preview.diff_rectangles = [{'block_id': c['block_id']}
                                   for c in changes
                                   if c['block_id'] not in undecided]
        preview.diff_accepted_blocks = set()
        preview.diff_undecided_blocks = set(undecided)
        presenter = FakePresenter(preview)
        presenter.mode = 'diff'
        return presenter, preview

    def test_accept_all_visible_without_undecided(self):
        presenter, _preview = self._presenter(
            [{'block_id': 'b1'}, {'block_id': 'b2'}])
        presenter._sync_diff_navigator()
        visible, label, _tooltip = presenter.view.diff_accept_all_state
        self.assertTrue(visible)
        self.assertEqual(label, 'Accept All')
        self.assertTrue(presenter.view.diff_nav_visible)
        self.assertTrue(presenter.view.diff_nav_buttons_visible)

    def test_accept_all_button_survives_when_no_visible_count(self):
        presenter, preview = self._presenter(
            [{'block_id': 'b1'}, {'block_id': 'b2'}])
        preview.diff_rectangles = []
        presenter._sync_diff_navigator()
        visible, label, _tooltip = presenter.view.diff_accept_all_state
        self.assertTrue(visible)
        self.assertEqual(label, 'Accept All')
        self.assertTrue(presenter.view.diff_nav_visible)
        self.assertFalse(presenter.view.diff_nav_buttons_visible)

    def test_accept_others_excludes_undecided(self):
        presenter, _preview = self._presenter(
            [{'block_id': 'b1'}, {'block_id': 'b2'}, {'block_id': 'b3'}],
            undecided={'b2'})
        presenter._sync_diff_navigator()
        visible, label, _tooltip = presenter.view.diff_accept_all_state
        self.assertTrue(visible)
        self.assertEqual(label, 'Accept Others (2)')

    def test_accepted_and_undecided_state_does_not_show_accept_all(self):
        presenter, preview = self._presenter(
            [{'block_id': 'b1'}, {'block_id': 'b2'}],
            undecided={'b1', 'b2'})
        preview.diff_rectangles = []
        presenter._sync_diff_navigator()
        visible, _label, _tooltip = presenter.view.diff_accept_all_state
        self.assertFalse(visible)
        self.assertFalse(presenter.view.diff_nav_visible)

    def test_on_diff_accept_all_accepts_and_offers_undo(self):
        presenter, _preview = self._presenter(
            [{'block_id': 'b1'}, {'block_id': 'b2'}])
        review = mock.Mock()
        review.review_snapshot.return_value = ({'b9'}, {'b2'})
        review.accept_blocks_except_undecided.return_value = 2
        presenter._target_diff_review = lambda: review
        toast = mock.Mock()
        presenter.on_diff_accept_all.__globals__['toast'] = toast
        presenter.on_diff_accept_all()
        toast.show.assert_called_once()
        args, kwargs = toast.show.call_args
        self.assertIn('2', args[0])
        self.assertEqual(kwargs['button_label'], 'Undo')
        kwargs['on_button_clicked']()
        review.restore_review_snapshot.assert_called_once_with(
            ({'b9'}, {'b2'}))


class PageSpinActivateTest(unittest.TestCase):
    '''页码输入框：单次 Enter 就提交输入并跳页。'''

    def test_activate_commits_typed_value_before_scrolling(self):
        namespace = {}
        load_methods(
            PRESENTER, 'PreviewPanelPresenter',
            ['_on_page_spin_activate'], namespace)
        calls = []

        class FakeSpin:
            committed = 1

            def update(self):
                calls.append('update')
                self.committed = 8

            def get_value(self):
                calls.append('get')
                return self.committed

        preview = mock.Mock()
        preview.layout.get_page_scroll_top.side_effect = lambda index: (index + 1) * 1000
        preview.poppler_document.get_n_pages.return_value = 9
        preview.view.content.scrolling_offset_x = 5
        presenter = types.SimpleNamespace(
            mode='diff',
            document=types.SimpleNamespace(preview=preview))
        namespace['_on_page_spin_activate'](presenter, FakeSpin())
        self.assertEqual(calls, ['update', 'get'])
        preview.scroll_to_position.assert_called_once_with(5, 8000)

    def test_return_key_handler_commits_then_emits_activate(self):
        namespace = {
            'Gdk': types.SimpleNamespace(
                KEY_Return=11, KEY_KP_Enter=12,
                ModifierType=types.SimpleNamespace(
                    CONTROL_MASK=1, ALT_MASK=2, SHIFT_MASK=4)),
        }
        load_methods(
            'setzer/workspace/preview_panel/preview_panel_viewgtk.py',
            'PreviewPanelView', ['_on_page_spin_key_pressed'], namespace)
        handler = namespace['_on_page_spin_key_pressed']
        events = []

        class FakeSpin:
            def update(self):
                events.append('update')

            def emit(self, signal):
                events.append('emit:' + signal)

        view = types.SimpleNamespace(
            page_spin=FakeSpin(),
            ime_preedit=types.SimpleNamespace(is_composing=False))
        self.assertTrue(handler(view, None, 11, 0, 0))
        self.assertEqual(events, ['update', 'emit:activate'])

        events.clear()
        self.assertTrue(handler(view, None, 12, 0, 0))
        self.assertEqual(events, ['update', 'emit:activate'])

        events.clear()
        self.assertFalse(handler(view, None, 65, 0, 0))
        self.assertFalse(handler(view, None, 11, 0, 1))
        self.assertEqual(events, [])

        view.ime_preedit.is_composing = True
        self.assertFalse(handler(view, None, 11, 0, 0))
        self.assertFalse(handler(view, None, 12, 0, 0))
        self.assertEqual(events, [])


class _VisibilityWidget:
    def __init__(self):
        self.visible = True
        self.text = ''

    def set_visible(self, visible):
        self.visible = bool(visible)

    def get_visible(self):
        return self.visible

    def set_text(self, text):
        self.text = text

    def get_text(self):
        return self.text


class DiffEmptyPageIndicatorTest(unittest.TestCase):
    '''Diff 空状态页没有 PDF 可翻页：左下页码胶囊要收起。'''

    def _presenter(self, diff_empty):
        namespace = {}
        load_methods(PRESENTER, 'PreviewPanelPresenter',
                     ['update_label'], namespace)
        presenter = type('Fake', (), {'mode': 'diff'})()
        presenter.document = types.SimpleNamespace(
            preview=types.SimpleNamespace(
                is_typst_preview=False, diff_empty_shown=diff_empty,
                poppler_document=None))
        presenter.view = types.SimpleNamespace(
            page_spin=_VisibilityWidget(),
            paging_of_label=_VisibilityWidget(),
            stale_label=mock.Mock())
        presenter.update_label = types.MethodType(
            namespace['update_label'], presenter)
        return presenter

    def test_empty_diff_hides_page_capsule(self):
        presenter = self._presenter(True)
        presenter.update_label()
        self.assertFalse(presenter.view.page_spin.get_visible())
        self.assertFalse(presenter.view.paging_of_label.get_visible())

    def test_leaving_empty_diff_restores_page_capsule(self):
        presenter = self._presenter(False)
        presenter.update_label()
        self.assertTrue(presenter.view.page_spin.get_visible())
        self.assertTrue(presenter.view.paging_of_label.get_visible())
