#!/usr/bin/env python3
# coding: utf-8
#
# Diff 视图的三层状态（baseline / result / view）与归属过滤。
#
# 这一组守的是本次重规划的四条承诺——它们都是"旧版本做不到"的地方，
# 所以每条都要有回归：
#   1. 关闭视图不丢基线（关掉之后还能再打开、重新比较）；
#   2. 档位不随结果消失（入口不再"凭空出现又凭空消失"）；
#   3. 构建期间停在 diff 视图不被踢回正式 PDF（原地刷新）；
#   4. 归属过滤只作用于"涉及"语义，mixed 在两个过滤片里都出现。
#
# Preview 的完整构造依赖 GTK/显示，因此这里是**方法级**测试：把真实方法
# 绑到一个只带必要属性的桩对象上（CONTRIBUTING 的既定做法），不实例化
# widget。

import unittest
from unittest import mock

import setzer.document.preview.preview as preview_module


class _FakePreview(object):
    '''承载从 Preview 上摘下来的真实方法所需的全部状态。'''

    diff_result = None
    showing_diff_pdf = False
    diff_rectangles = []
    diff_change_index = None
    diff_empty_shown = False
    _pending_diff_jump = False
    _diff_refreshing = False
    layout = None
    document = None

    def __init__(self):
        self.codes = []
        self.loaded = []
        self.scrolled = []

    # -- 被摘下来的方法会调用的外部动作 --
    @staticmethod
    def _diff_failure_text(result):
        return preview_module.Preview._diff_failure_text(result)

    def add_change_code(self, code, parameter=None):
        self.codes.append(code)

    def load_pdf(self, external_reload=False, display_path=None):
        self.loaded.append(display_path)
        return True

    def _scroll_to_rectangle(self, rectangle):
        self.scrolled.append(rectangle)
        return True

    def _decorate_diff_rectangles(self, rectangles):
        return preview_module.Preview._decorate_diff_rectangles(self, rectangles)

    def visible_diff_rectangles(self):
        return preview_module.Preview.visible_diff_rectangles(self)

    def visible_change_count(self):
        return preview_module.Preview.visible_change_count(self)

    def _sync_diff_empty_refreshing(self, empty=None, build_state=None):
        return preview_module.Preview._sync_diff_empty_refreshing(
            self, empty, build_state)


def _bind(fake, *names):
    for name in names:
        setattr(fake, name, preview_module.Preview.__dict__[name].__get__(fake))


def _result(count=2, pdf='/tmp/diff.pdf', failed=False):
    changes = [{'n': index, 'kind': 'add', 'file': 'main.tex', 'line': index,
                'new_text': 'x'} for index in range(1, count + 1)]
    owners = {}
    for index in range(1, count + 1):
        owners[index] = {'owner': 'agent', 'inferred': False}
    return {'rectangles': [{'page': 1, 'h': 1, 'v': 1, 'width': 2, 'height': 1,
                            'kind': 'add', 'n': index}
                           for index in range(1, count + 1)],
            'changes': changes, 'pdf': pdf, 'pages': 1,
            'change_count': count, 'failed': failed, 'owners': owners}


class EndReviewKeepsBaselineTest(unittest.TestCase):

    def test_end_review_clears_result_but_review_is_told(self):
        fake = _FakePreview()
        _bind(fake, 'end_diff_review')
        diff_review = mock.Mock()
        fake.document = mock.Mock(build_system=mock.Mock(diff_review=diff_review))
        fake.diff_result = _result()
        fake.showing_diff_pdf = True
        fake.end_diff_review()
        self.assertIsNone(fake.diff_result)
        self.assertFalse(fake.showing_diff_pdf)
        self.assertEqual(fake.loaded, [None])      # 落回正式 PDF
        diff_review.end_review.assert_called_once()

    def test_end_review_does_not_clear_baseline(self):
        '''契约的核心：关闭只走 end_review，绝不调 clear_baseline。'''
        fake = _FakePreview()
        _bind(fake, 'end_diff_review')
        diff_review = mock.Mock()
        fake.document = mock.Mock(build_system=mock.Mock(diff_review=diff_review))
        fake.end_diff_review()
        diff_review.end_review.assert_called_once()
        diff_review.clear_baseline.assert_not_called()


class RefreshKeepsViewTest(unittest.TestCase):

    def test_begin_refresh_keeps_page_and_flags(self):
        fake = _FakePreview()
        _bind(fake, 'begin_diff_refresh')
        fake.showing_diff_pdf = True
        fake.begin_diff_refresh()
        self.assertTrue(fake._diff_refreshing)
        # 不清结果、不重载页面：用户眼前的 diff 页要留着。
        self.assertIsNone(fake.diff_result)
        self.assertEqual(fake.loaded, [])
        self.assertIn('diff_state_changed', fake.codes)

    def test_begin_refresh_outside_diff_view_is_noop(self):
        fake = _FakePreview()
        _bind(fake, 'begin_diff_refresh')
        fake.showing_diff_pdf = False
        fake.begin_diff_refresh()
        self.assertFalse(fake._diff_refreshing)

    def test_begin_refresh_on_empty_view_disables_refresh_button(self):
        fake = _FakePreview()
        _bind(fake, 'begin_diff_refresh', '_sync_diff_empty_refreshing')
        fake.diff_empty_shown = True
        fake.view = mock.Mock()
        fake.view.diff_empty = mock.Mock()
        fake.document = mock.Mock()
        fake.document.build_system.get_build_state.return_value = 'idle'
        fake.begin_diff_refresh()
        self.assertTrue(fake._diff_refreshing)
        fake.view.diff_empty.set_refreshing.assert_called_with(True)

    def test_build_state_toggles_empty_refresh_button(self):
        fake = _FakePreview()
        _bind(fake, 'on_build_state_change', '_sync_diff_empty_refreshing')
        fake.diff_empty_shown = True
        fake.view = mock.Mock()
        fake.view.diff_empty = mock.Mock()
        fake._suppress_monitor_for_build = False
        fake._external_pdf_tracker = mock.Mock()
        fake._clear_external_pdf_debounce = mock.Mock()
        build_system = mock.Mock()
        fake.on_build_state_change(build_system, 'building_in_progress')
        fake.view.diff_empty.set_refreshing.assert_called_with(True)
        fake.view.diff_empty.set_refreshing.reset_mock()
        fake.on_build_state_change(build_system, 'idle')
        fake.view.diff_empty.set_refreshing.assert_called_with(False)

    def test_show_empty_page_syncs_existing_build_state(self):
        fake = _FakePreview()
        _bind(fake, 'show_diff_empty', '_sync_diff_empty_refreshing')
        fake.presenter = mock.Mock()
        fake.view = mock.Mock()
        fake.view.diff_empty = mock.Mock()
        fake.document = mock.Mock()
        fake.document.build_system.get_build_state.return_value = (
            'building_in_progress')
        fake.show_diff_empty(has_baseline=True)
        fake.view.diff_empty.set_refreshing.assert_called_with(True)

    def test_end_refresh_clears_flag(self):
        fake = _FakePreview()
        _bind(fake, 'end_diff_refresh')
        fake._diff_refreshing = True
        fake.end_diff_refresh()
        self.assertFalse(fake._diff_refreshing)

    def test_end_refresh_without_flag_does_not_churn(self):
        fake = _FakePreview()
        _bind(fake, 'end_diff_refresh')
        fake.end_diff_refresh()
        self.assertEqual(fake.codes, [])


class SetResultInViewTest(unittest.TestCase):

    def test_result_while_in_diff_reloads_in_place(self):
        '''正在看 diff 时收到新结果：原地换页，不把档位顶回 pdf。'''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result', 'show_diff_pdf',
              '_sync_diff_index_to_viewport', '_nearest_visible_diff_index')
        fake.showing_diff_pdf = True
        # show_diff_pdf 会核对 diff PDF 是否真的在磁盘上；这里用一个真实
        # 存在的小文件代替（否则它按"PDF 打不开"静默返回，测不到换页）。
        with mock.patch.object(preview_module.os.path, 'isfile', return_value=True):
            fake.set_diff_result(_result(count=3))
        self.assertTrue(fake.showing_diff_pdf)
        self.assertEqual(fake.diff_result['change_count'], 3)
        self.assertEqual(fake.loaded, ['/tmp/diff.pdf'])
        # 自动刷新时不能重新滚到改动处；视野保持原样。
        self.assertEqual(fake.scrolled, [])

    def test_result_while_in_diff_refresh_updates_nearest_index_without_scroll(self):
        fake = _FakePreview()
        _bind(fake, 'set_diff_result', 'show_diff_pdf',
              '_sync_diff_index_to_viewport')
        fake.showing_diff_pdf = True
        fake.diff_change_index = 0
        fake.layout = object()
        fake.layouter = mock.Mock()
        fake._nearest_visible_diff_index = mock.Mock(return_value=2)
        with mock.patch.object(preview_module.os.path, 'isfile', return_value=True):
            fake.set_diff_result(_result(count=3))
        self.assertEqual(fake.scrolled, [])
        self.assertEqual(fake.diff_change_index, 2)
        self.assertIn('diff_position_changed', fake.codes)

    def test_result_while_outside_diff_only_updates_state(self):
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        fake.set_diff_result(_result())
        self.assertIsNotNone(fake.diff_result)
        self.assertEqual(fake.loaded, [])
        self.assertIn('diff_state_changed', fake.codes)

    def test_result_outside_diff_still_refreshes_rectangles(self):
        '''不在 diff 视图时收到新结果：矩形也必须按新结果重算。

        以前只有 show_diff_pdf 才更新 diff_rectangles，于是结果已换、几何
        还是上一轮的——命中测试、导航器下标、计数兜底都会读到旧几何。
        '''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        fake.diff_rectangles = [{'page': 1, 'n': 99, 'block_id': 'stale'}]
        fake.set_diff_result(_result(count=3))
        self.assertEqual([r['n'] for r in fake.diff_rectangles], [1, 2, 3])

    def test_none_result_leaves_diff_view(self):
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        fake.showing_diff_pdf = True
        fake.diff_result = _result()
        fake.set_diff_result(None)
        self.assertIsNone(fake.diff_result)
        self.assertFalse(fake.showing_diff_pdf)
        self.assertEqual(fake.loaded, [None])

    def test_none_result_clears_refresh_flag(self):
        '''清结果必须同时收掉“正在更新”，否则工具栏会永久停在刷新态。'''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        fake._diff_refreshing = True
        fake.showing_diff_pdf = True
        fake.set_diff_result(None)
        self.assertFalse(fake._diff_refreshing)

    def test_result_in_empty_state_loads_diff_pdf_in_place(self):
        '''用户停在 Diff 空状态页时结果到达：原地换页，而不是落回 PDF。'''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result', 'show_diff_pdf')
        fake.diff_empty_shown = True
        with mock.patch.object(preview_module.os.path, 'isfile', return_value=True):
            fake.set_diff_result(_result())
        self.assertTrue(fake.showing_diff_pdf)
        self.assertFalse(fake.diff_empty_shown)
        self.assertEqual(fake.loaded, ['/tmp/diff.pdf'])

    def test_failed_result_does_not_try_to_load_empty_pdf(self):
        '''排版失败的结果没有 PDF：空状态页留着让 presenter 报错。'''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        fake.diff_empty_shown = True
        fake.set_diff_result(_result(failed=True))
        self.assertFalse(fake.showing_diff_pdf)
        self.assertEqual(fake.loaded, [])

    def test_show_diff_pdf_without_result_is_not_a_load_failure(self):
        fake = _FakePreview()
        _bind(fake, 'show_diff_pdf')
        self.assertFalse(fake.show_diff_pdf())
        self.assertNotIn('diff_view_load_failed', fake.codes)

    def test_show_diff_pdf_sets_flags_before_pdf_changed_callback(self):
        '''load_pdf 会同步发 pdf_changed；回调必须已看到“在 diff 视图”，
        否则从空状态换页时会被回调重新切回空状态。'''
        fake = _FakePreview()
        _bind(fake, 'show_diff_pdf')
        fake.diff_empty_shown = True
        observed = []

        def load_pdf(external_reload=False, display_path=None):
            observed.append((fake.showing_diff_pdf, fake.diff_empty_shown))
            fake.loaded.append(display_path)
            return True

        fake.load_pdf = load_pdf
        fake.diff_result = _result()
        with mock.patch.object(preview_module.os.path, 'isfile', return_value=True):
            self.assertTrue(fake.show_diff_pdf())
        self.assertEqual(observed, [(True, False)])
        self.assertEqual(fake.loaded, ['/tmp/diff.pdf'])


class DiffFailureDetailTest(unittest.TestCase):

    def test_failed_result_exposes_the_native_compare_error(self):
        '''compare 的 errors 是原生诊断（file:line: message）；失败 toast
        拿它当说明，别只说“可能有错”。'''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        result = _result(failed=True)
        result['errors'] = ['main.tex:7: Undefined control sequence']
        fake.set_diff_result(result)
        self.assertEqual(fake.diff_failure_detail,
                         'main.tex:7: Undefined control sequence')

    def test_clearing_the_result_clears_the_detail(self):
        fake = _FakePreview()
        _bind(fake, 'set_diff_result')
        fake.diff_failure_detail = 'stale'
        fake.set_diff_result(None)
        self.assertEqual(fake.diff_failure_detail, '')

    def test_discarding_an_unloadable_pdf_keeps_the_detail(self):
        '''结果被丢弃（PDF 打不开）后 presenter 仍要能说出原因。'''
        fake = _FakePreview()
        _bind(fake, 'set_diff_result', 'show_diff_pdf', '_discard_unloadable_diff')
        result = _result()
        result['errors'] = ['diff.tex:3: Boom']
        fake.set_diff_result(result)
        fake.showing_diff_pdf = True
        with mock.patch.object(preview_module.os.path, 'isfile', return_value=False):
            self.assertFalse(fake.show_diff_pdf())
        self.assertIsNone(fake.diff_result)
        self.assertEqual(fake.diff_failure_detail, 'diff.tex:3: Boom')


class OnPdfUpdatedTest(unittest.TestCase):

    def test_build_while_in_diff_keeps_view(self):
        '''agent 落盘触发构建时，不能把用户从 diff 视图踢回正式 PDF。'''
        fake = _FakePreview()
        _bind(fake, 'on_pdf_updated', 'begin_diff_refresh')
        fake.showing_diff_pdf = True
        fake.on_pdf_updated(mock.Mock())
        self.assertTrue(fake.showing_diff_pdf)
        self.assertTrue(fake._diff_refreshing)
        self.assertEqual(fake.loaded, [])

    def test_build_outside_diff_loads_formal_pdf(self):
        fake = _FakePreview()
        _bind(fake, 'on_pdf_updated')
        fake.on_pdf_updated(mock.Mock())
        self.assertEqual(fake.loaded, [None])


class AcceptedToggleScrollTest(unittest.TestCase):
    '''Pending / Accepted 共用同一份 diff PDF：切换只换高亮过滤，不动滚动位置。'''

    def _fake(self, scroll_y):
        fake = _FakePreview()
        _bind(fake, 'set_diff_show_accepted', '_nearest_visible_diff_index',
              'visible_diff_rectangles')
        fake.layout = object()
        fake.layouter = mock.Mock()
        fake.view = mock.Mock()
        fake.view.content.scrolling_offset_y = scroll_y
        fake.view.content.height = 100
        fake.original_to_canvas = lambda page, x, y: (x, page * 1000 + y)
        fake.diff_rectangles = [
            {'page': 1, 'h': 0, 'v': 30, 'width': 10, 'height': 10,
             'block_id': 'pending-far'},
            {'page': 2, 'h': 0, 'v': 30, 'width': 10, 'height': 10,
             'block_id': 'accepted-far'},
            {'page': 3, 'h': 0, 'v': 60, 'width': 10, 'height': 10,
             'block_id': 'accepted-near'},
            {'page': 4, 'h': 0, 'v': 30, 'width': 10, 'height': 10,
             'block_id': 'pending-near'},
        ]
        fake.diff_accepted_blocks = {'accepted-far', 'accepted-near'}
        return fake

    def test_switch_does_not_scroll_and_picks_nearest_change(self):
        fake = self._fake(scroll_y=3020)   # 视口中心 ≈ 3070，落在第 3 页
        fake.set_diff_show_accepted(True)
        self.assertEqual(fake.scrolled, [])
        self.assertFalse(fake._pending_diff_jump)
        self.assertEqual(fake.diff_change_index, 1)  # accepted-near
        fake.set_diff_show_accepted(False)
        self.assertEqual(fake.scrolled, [])
        self.assertFalse(fake._pending_diff_jump)
        self.assertEqual(fake.diff_change_index, 1)  # pending-near

    def test_switch_clears_stale_pending_jump(self):
        fake = self._fake(scroll_y=3020)
        fake._pending_diff_jump = True
        fake.layout = None               # 布局未建好，先切了范围
        fake.diff_change_index = 0
        fake.set_diff_show_accepted(True)
        self.assertFalse(fake._pending_diff_jump)
        self.assertEqual(fake.diff_change_index, 0)  # 无几何 → 退回首处
        self.assertEqual(fake.scrolled, [])

    def test_switch_to_empty_accepted_clears_index(self):
        fake = self._fake(scroll_y=3020)
        fake.diff_accepted_blocks = set()
        fake.set_diff_show_accepted(True)
        self.assertIsNone(fake.diff_change_index)
        self.assertEqual(fake.scrolled, [])


class ModeSwitchScrollSyncTest(unittest.TestCase):
    '''普通 PDF 预览与 Diff PDF 切换时「尽可能」保持同一滚动位置。'''

    def _fake(self):
        fake = _FakePreview()
        _bind(fake, 'show_diff_pdf', '_sync_diff_index_to_viewport',
              '_nearest_visible_diff_index', 'visible_diff_rectangles')
        fake.layout = object()
        fake.layouter = mock.Mock()
        fake._pending_view_anchor = None
        fake.view = mock.Mock()
        fake.view.content.scrolling_offset_y = 1020
        fake.view.content.height = 100
        fake.original_to_canvas = lambda page, x, y: (x, page * 1000 + y)
        fake.diff_change_index = None
        result = _result(count=3)
        result['rectangles'] = [
            {'page': 1, 'h': 0, 'v': 30, 'width': 10, 'height': 10,
             'kind': 'add', 'n': 1},
            {'page': 2, 'h': 0, 'v': 60, 'width': 10, 'height': 10,
             'kind': 'add', 'n': 2},
            {'page': 3, 'h': 0, 'v': 30, 'width': 10, 'height': 10,
             'kind': 'add', 'n': 3},
        ]
        fake.diff_result = result
        return fake

    def test_entering_diff_keeps_scroll_and_picks_nearest_change(self):
        fake = self._fake()
        with mock.patch.object(preview_module.os.path, 'isfile',
                               return_value=True):
            self.assertTrue(fake.show_diff_pdf())
        self.assertEqual(fake.scrolled, [])
        self.assertFalse(fake._pending_diff_jump)
        # 视口中心 ≈ 1070 → 最近的是第 2 页的改动。
        self.assertEqual(fake.diff_change_index, 1)
        self.assertIn('diff_state_changed', fake.codes)

    def test_geometry_change_defers_to_anchor_and_resyncs_index(self):
        fake = self._fake()
        fake.layout = None
        fake._pending_view_anchor = (1, 0.5)  # load_pdf 已挂好比例锚点
        fake.diff_change_index = 0
        with mock.patch.object(preview_module.os.path, 'isfile',
                               return_value=True):
            self.assertTrue(fake.show_diff_pdf())
        self.assertEqual(fake.scrolled, [])
        self.assertFalse(fake._pending_diff_jump)
        self.assertEqual(fake.diff_change_index, 0)  # 暂无布局，先不猜
        # 新布局建好并按锚点还原后，导航下标对到视口附近。
        fake.layout = object()
        fake.layouter = mock.Mock()
        self.assertTrue(fake._sync_diff_index_to_viewport())
        self.assertEqual(fake.diff_change_index, 1)

    def test_without_layout_or_anchor_falls_back_to_first_change(self):
        fake = self._fake()
        fake.layout = None
        fake._pending_view_anchor = None
        with mock.patch.object(preview_module.os.path, 'isfile',
                               return_value=True):
            self.assertTrue(fake.show_diff_pdf())
        self.assertEqual([r['n'] for r in fake.scrolled], [1])
        self.assertEqual(fake.diff_change_index, 0)


if __name__ == '__main__':
    unittest.main()
