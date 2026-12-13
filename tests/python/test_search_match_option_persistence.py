#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''查找栏匹配选项的应用级持久化回归（无界面源码测试）。

曾经只有每文档一份的 GtkSource.SearchSettings 拿到这三个开关，切标签页、
重启后全部回默认；查找历史反倒一直是有持久化的。修复后四个开关（三个按钮
加 ⋮ 里的「保留大小写」）成为全局偏好：

1. defaults 里必须声明这四个键，否则下次启动被 _drop_removed_preference_keys
   当成废弃键删掉；
2. 构造时按设置读回，用户拨动才写盘；程序化回灌一律不写、也不重跑搜索；
3. 广播回灌以 settings 里的值为准（整节重置发的是 (preferences, None, None)），
   且只在本文档查找栏开着、有搜索词时重跑——收起的查找栏不能被别的标签页
   拉去跳首个匹配；
4. 文档关闭时摘掉 settings 单例上的观察，否则关闭的文档无法回收。
'''

import ast
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.python import conftest_stub  # noqa: F401  无 GTK 环境时提供 Gtk/Pango 桩

from setzer.helpers.observable import Observable
from setzer.settings.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
SEARCH = ROOT / 'setzer/document/search/search.py'

MATCH_OPTION_KEYS = ('search_match_case', 'search_regex',
                     'search_whole_word', 'search_preserve_case')

# 连成一链抽出执行，才能同时验证守卫、写盘与重跑判定。
LOADED_METHODS = ('on_match_option_toggled', '_apply_match_option_flags',
                  '_get_match_option_state', '_set_match_option_state',
                  '_restore_match_options', '_persist_match_option',
                  'on_preserve_case_state_changed', 'on_settings_changed')


def search_source():
    return SEARCH.read_text(encoding='utf-8')


def search_class_node():
    return next(node for node in ast.parse(search_source()).body
                if isinstance(node, ast.ClassDef) and node.name == 'Search')


def source_constant(name):
    for node in search_class_node().body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return ast.literal_eval(node.value)
    raise AssertionError('Search 上没有类常量 {}'.format(name))


def function_names():
    return [node.name for node in search_class_node().body
            if isinstance(node, ast.FunctionDef)]


def load_search_methods():
    '''抽出被测方法编译执行，返回 {name: function}（GLib 只用到 Variant）。'''
    wanted = set(LOADED_METHODS)
    functions = [node for node in search_class_node().body
                 if isinstance(node, ast.FunctionDef) and node.name in wanted]
    missing = wanted - {node.name for node in functions}
    assert not missing, 'search.py 缺少方法：{}'.format(sorted(missing))
    namespace = {'GLib': FakeGLib}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(SEARCH), 'exec'),
         namespace)
    return {node.name: namespace[node.name] for node in functions}


class FakeVariant:
    def __init__(self, value):
        self._value = bool(value)

    def get_boolean(self):
        return self._value


class FakeGLib:
    class Variant:
        @staticmethod
        def new_boolean(value):
            return FakeVariant(value)


class FakeToggle:
    '''按钮替身：set_active 既记调用又真的改值，否则读回来的还是旧状态。

    信号不自动派发——被测代码会手动调到 handler，正是要验证守卫。
    '''

    def __init__(self, value=False):
        self.value = bool(value)
        self.set_active = mock.Mock(side_effect=self._set)

    def _set(self, value):
        self.value = bool(value)

    def get_active(self):
        return self.value


class FakeAction:
    def __init__(self, value=False):
        self.value = bool(value)
        self.set_state = mock.Mock(side_effect=self._set)

    def _set(self, variant):
        self.value = variant.get_boolean()

    def get_state(self):
        return FakeVariant(self.value)


class FakeSettings:
    '''一个设置单例挂多个 Search 桩：写盘立刻广播，回调按 data 回读。

    与真 Settings 的时序一致（set_value 先写 data 再 add_change_code），整节
    重置同理（reset_preferences 也是先换 dict 再发 (preferences, None, None)）。
    '''

    def __init__(self, values=None):
        self.data = dict(values or {})
        self.write_log = []
        self.observers = []
        self.set_value = mock.Mock(side_effect=self._set_value)
        self.get_value = lambda section, key: self.data.get(key, False)

    def _set_value(self, section, key, value):
        self.write_log.append((section, key, value))
        self.data[key] = value
        self.notify(section, key, value)

    def notify(self, section, key, value):
        for observer in list(self.observers):
            observer(self, (section, key, value))

    def connect(self, change_code, callback):
        self.observers.append(callback)

    def written(self):
        return {key: value for _section, key, value in self.write_log}


def make_search(methods, settings=None, states=None, bar_mode=None, entry_text=''):
    '''构造 Search 桩：view 用真语义替身，被测方法按 MethodType 绑定。

    states 是控件当前状态（新建文档即全 False）；设置里的已存值走 settings。
    '''
    states = dict(states or {})
    instance = mock.Mock()
    instance.MATCH_OPTION_KEYS = source_constant('MATCH_OPTION_KEYS')
    instance._syncing_match_options = False
    instance.search_bar_mode = bar_mode
    instance.view = mock.Mock()
    instance.view.entry.get_text.return_value = entry_text
    instance.view.case_toggle = FakeToggle(states.get('search_match_case', False))
    instance.view.regex_toggle = FakeToggle(states.get('search_regex', False))
    instance.view.word_toggle = FakeToggle(states.get('search_whole_word', False))
    instance.view.preserve_case_action = FakeAction(states.get('search_preserve_case', False))

    instance.settings = settings if settings is not None else FakeSettings()
    for name, function in methods.items():
        setattr(instance, name, types.MethodType(function, instance))
    instance.on_search_entry_changed = mock.Mock()
    instance.settings.connect('settings_changed', instance.on_settings_changed)
    return instance


class TestDefaults(unittest.TestCase):
    '''键必须进 defaults，且与 search.py 的常量表一致。'''

    def settings_with_defaults(self):
        settings = Settings.__new__(Settings)
        Observable.__init__(settings)
        settings.data = {}
        settings.defaults = {}
        settings.set_defaults()
        return settings

    def test_all_four_keys_declared_false(self):
        preferences = self.settings_with_defaults().defaults['preferences']
        for key in MATCH_OPTION_KEYS:
            self.assertIn(key, preferences)
            self.assertFalse(preferences[key])

    def test_search_side_list_matches_declared_keys(self):
        # 两处清单漂移会让某个开关静默失效：常量即测试断言的来源。
        self.assertEqual(tuple(source_constant('MATCH_OPTION_KEYS')), MATCH_OPTION_KEYS)

    def test_drop_removed_preference_keys_keeps_them(self):
        settings = self.settings_with_defaults()
        settings.pathname = tempfile.mkdtemp()
        settings._json_path = os.path.join(settings.pathname, 'settings.json')
        settings._persistence_source_id = None
        settings.data['preferences'] = {key: True for key in MATCH_OPTION_KEYS}
        settings.data['preferences']['long_removed_option'] = True
        with mock.patch.object(Settings, 'pickle', return_value=True):
            settings._drop_removed_preference_keys()
        for key in MATCH_OPTION_KEYS:
            self.assertTrue(settings.data['preferences'][key])
        self.assertNotIn('long_removed_option', settings.data['preferences'])


class TestRestore(unittest.TestCase):
    '''构造期读回：控件、SearchSettings 一起跟上，且不反向写盘。'''

    def setUp(self):
        self.methods = load_search_methods()

    def test_stored_values_reach_widgets_and_search_settings(self):
        settings = FakeSettings({'search_regex': True, 'search_preserve_case': True})
        search = make_search(self.methods, settings=settings)
        rerun = search._restore_match_options()
        self.assertTrue(search.view.regex_toggle.value)
        self.assertTrue(search.view.preserve_case_action.value)
        self.assertTrue(search.search_settings.set_regex_enabled.call_args.args[0])
        self.assertEqual(settings.write_log, [])
        # 新建文档的查找栏是关闭的，读回不该跑搜索
        self.assertFalse(rerun)

    def test_nothing_stored_leaves_everything_off(self):
        settings = FakeSettings()
        search = make_search(self.methods, settings=settings)
        search._restore_match_options()
        self.assertEqual([search.view.case_toggle.value, search.view.regex_toggle.value,
                          search.view.word_toggle.value,
                          search.view.preserve_case_action.value], [False] * 4)
        self.assertEqual(settings.write_log, [])

    def test_non_boolean_stored_value_is_coerced(self):
        # 手改 settings.json 写进 1 / 'yes' 之类时按真值处理，不抛异常。
        search = make_search(self.methods, settings=FakeSettings({'search_regex': 1}))
        search._restore_match_options()
        self.assertTrue(search.view.regex_toggle.value)

    def test_already_matching_values_are_not_repoked(self):
        search = make_search(self.methods,
                             settings=FakeSettings({'search_match_case': True}),
                             states={'search_match_case': True})
        self.assertFalse(search._restore_match_options())
        search.view.case_toggle.set_active.assert_not_called()


class TestWritePath(unittest.TestCase):
    def setUp(self):
        self.methods = load_search_methods()

    def test_user_toggle_persists_only_the_changed_key(self):
        settings = FakeSettings()
        search = make_search(self.methods, settings=settings,
                             states={'search_match_case': True})
        search.on_match_option_toggled()
        # 另两项本来就与已存值相同，changed-guard 让本次只写变化的那一个键。
        self.assertEqual(settings.written(), {'search_match_case': True})
        search.search_settings.set_case_sensitive.assert_called_once_with(True)
        search.on_search_entry_changed.assert_called_once()

    def test_unchanged_value_is_not_written(self):
        settings = FakeSettings({'search_match_case': True})
        search = make_search(self.methods, settings=settings)
        search._persist_match_option('search_match_case', True)
        self.assertEqual(settings.write_log, [])

    def test_programmatic_restore_never_writes_or_reruns(self):
        # 构造读回与跨标签页回灌都带守卫：此时 on_match_option_toggled 必须
        # 整段退出，否则收起的查找栏会被拉去跳首个匹配。
        search = make_search(self.methods, bar_mode='search', entry_text='foo')
        search._syncing_match_options = True
        search.on_match_option_toggled()
        search.settings.set_value.assert_not_called()
        search.on_search_entry_changed.assert_not_called()

    def test_preserve_case_writes_without_researching(self):
        # 保留大小写只影响替换文本，命中集合不变，不该重跑搜索。
        settings = FakeSettings()
        search = make_search(self.methods, settings=settings,
                             bar_mode='replace', entry_text='foo')
        search.view.preserve_case_action.set_state(FakeVariant(True))
        search.on_preserve_case_state_changed(search.view.preserve_case_action,
                                             mock.Mock())
        self.assertEqual(settings.written(), {'search_preserve_case': True})
        search.on_search_entry_changed.assert_not_called()

    def test_guarded_preserve_case_state_does_not_write(self):
        search = make_search(self.methods)
        search._syncing_match_options = True
        search.view.preserve_case_action.set_state(FakeVariant(True))
        search.on_preserve_case_state_changed(search.view.preserve_case_action,
                                             mock.Mock())
        search.settings.set_value.assert_not_called()


class TestLiveSync(unittest.TestCase):
    def setUp(self):
        self.methods = load_search_methods()
        self.settings = FakeSettings()

    def test_other_keys_and_sections_are_ignored(self):
        search = make_search(self.methods, settings=self.settings)
        self.settings.notify('preferences', 'use_magnifier', True)
        self.settings.notify('window_state', 'search_regex', True)
        search.view.regex_toggle.set_active.assert_not_called()
        search.on_search_entry_changed.assert_not_called()

    def test_toggle_in_one_tab_syncs_another(self):
        a = make_search(self.methods, settings=self.settings,
                        states={'search_regex': True})
        b = make_search(self.methods, settings=self.settings, bar_mode=None)
        a.on_match_option_toggled()
        self.assertTrue(b.view.regex_toggle.value)
        b.search_settings.set_regex_enabled.assert_called_once_with(True)
        # b 的查找栏没开：不重跑、不跳匹配、不反向写盘。
        b.on_search_entry_changed.assert_not_called()
        self.assertEqual(self.settings.written(), {'search_regex': True})

    def test_originator_does_not_rescan_twice(self):
        # 自己的写盘会广播回自己，此时四个开关都已对齐，不该再扫一遍 buffer。
        a = make_search(self.methods, settings=self.settings,
                        bar_mode='search', entry_text='foo',
                        states={'search_regex': True})
        a.on_match_option_toggled()
        a.on_search_entry_changed.assert_called_once()

    def test_open_peer_with_query_reruns_once(self):
        a = make_search(self.methods, settings=self.settings,
                        states={'search_whole_word': True})
        b = make_search(self.methods, settings=self.settings,
                        bar_mode='search', entry_text='foo')
        b.on_search_entry_changed.reset_mock()
        a.on_match_option_toggled()
        # b 的查找栏开着且有词：跟随新开关重跑一次，让用户立刻看到命中变化。
        b.on_search_entry_changed.assert_called_once()

    def test_open_peer_without_query_does_not_rerun(self):
        b = make_search(self.methods, settings=self.settings,
                        bar_mode='search', entry_text='')
        b.on_search_entry_changed.assert_not_called()
        self.settings.set_value('preferences', 'search_match_case', True)
        self.assertTrue(b.view.case_toggle.value)
        b.on_search_entry_changed.assert_not_called()

    def test_no_duplicate_work_when_nothing_changed(self):
        # 发起方自己的广播回来后四个键都已对齐：不重拨控件、不重设搜索设置。
        a = make_search(self.methods, settings=self.settings,
                        bar_mode='search', entry_text='foo',
                        states={'search_regex': True})
        a.on_match_option_toggled()
        self.assertEqual(a.view.regex_toggle.set_active.call_count, 0)
        self.assertEqual(a.search_settings.set_regex_enabled.call_count, 1)

    def test_preserve_case_peer_syncs_without_rescanning(self):
        # 「保留大小写」只影响替换文本，命中集合不变：别的标签页拨它时，
        # 本文档只回灌开关，不该重扫 buffer 并把查找位置拉回首个匹配。
        a = make_search(self.methods, settings=self.settings,
                        states={'search_preserve_case': True})
        b = make_search(self.methods, settings=self.settings,
                        bar_mode='replace', entry_text='foo')
        b.on_search_entry_changed.reset_mock()
        a.on_preserve_case_state_changed(a.view.preserve_case_action, mock.Mock())
        self.assertTrue(b.view.preserve_case_action.value)
        b.on_search_entry_changed.assert_not_called()

    def test_whole_section_reset_follows_defaults(self):
        # reset_preferences 换掉整节 dict 后发 (preferences, None, None)：
        # 已打开的标签页要跟着回默认，否则按钮与落盘状态长期背离。
        settings = FakeSettings({key: True for key in MATCH_OPTION_KEYS})
        search = make_search(self.methods, settings=settings,
                             states={key: True for key in MATCH_OPTION_KEYS})
        for key in MATCH_OPTION_KEYS:
            settings.data.pop(key)
        settings.notify('preferences', None, None)
        self.assertEqual([search.view.case_toggle.value, search.view.regex_toggle.value,
                          search.view.word_toggle.value,
                          search.view.preserve_case_action.value], [False] * 4)


class TestWiring(unittest.TestCase):
    '''接线形状：读回、订阅、摘钩都得在位。'''

    def setUp(self):
        self.body = search_source()

    def block(self, start_marker, end_marker):
        start = self.body.index(start_marker)
        return self.body[start:self.body.index(end_marker, start)]

    def test_init_restores_then_subscribes(self):
        init = self.block('def __init__', 'def _ensure_scope_highlight_tags')
        self.assertIn('self._restore_match_options()', init)
        self.assertIn("self.settings.connect('settings_changed', self.on_settings_changed)", init)
        self.assertIn("'notify::state', self.on_preserve_case_state_changed", init)
        # 读回要排在订阅之前：否则自己拨控件会先被自己的广播绕一遍。
        self.assertLess(init.index('self._restore_match_options()'),
                        init.index("settings.connect('settings_changed'"))

    def test_guard_initialised_before_signals(self):
        # 属性缺失会让首个回调 AttributeError：必须在任何 connect 之前定义。
        init = self.block('def __init__', 'def _ensure_scope_highlight_tags')
        self.assertLess(init.index('self._syncing_match_options = False'),
                        init.index("case_toggle.connect('toggled'"))

    def test_shutdown_detaches_settings_observer(self):
        shutdown = self.block('def shutdown', 'def _show_search_view')
        self.assertIn(
            "self.settings.disconnect('settings_changed', self.on_settings_changed)",
            shutdown)
        self.assertIn('_preserve_case_handler', shutdown)

    def test_selection_scope_stays_unpersisted(self):
        self.assertNotIn("set_value('preferences', 'search_in_selection'", self.body)
        self.assertNotIn('search_selection', self.body)

    def test_method_order_keeps_existing_source_slices(self):
        # test_search_selection_scope 按 'def _on_buffer_mark_set' → 'def
        # on_match_option_toggled' 切块，新方法一律排在标记之后。
        order = function_names()
        self.assertLess(order.index('_on_buffer_mark_set'),
                        order.index('on_match_option_toggled'))
        self.assertLess(order.index('on_match_option_toggled'),
                        order.index('_replace_all_in_range'))
        for name in LOADED_METHODS:
            if name != 'on_match_option_toggled':
                self.assertGreater(order.index(name), order.index('_on_buffer_mark_set'))


if __name__ == '__main__':
    unittest.main()
