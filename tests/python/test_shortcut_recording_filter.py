#!/usr/bin/env python3
# coding: utf-8
#
# 快捷键录制入口的按键过滤（PageShortcuts.event_to_shortcut）。
#
# 旧规则按 "键名长度为 1" 拦可打印键，但裸 minus / space / slash 经
# Gtk.accelerator_name 得到的是多字符 keysym 名，Shift+A 这类组合 state
# 又非零，全都漏过过滤器被写入 keyboard_shortcuts 并注册为全局动作，
# 抢占正常打字。新规则用 Gdk.keyval_to_unicode 判断可打印性（与键名
# 长度无关）：无 Control/Alt/Super 等实际修饰键时，凡产出字符的键一律
# 拒录；F 键、Tab/Return/方向键等不产出字符，仍可单独绑定。
# 同时钉住动作路径要能录出自己现有的默认组合（Ctrl+Tab、Alt+Up、
# Ctrl+Return、Ctrl+space），避免照搬片段规则 is_acceptable_shortcut
# 把这些合法键拦死。

import ast
import unittest
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gtk

from setzer.helpers.accelerators import MODIFIER_KEYVAL_NAMES

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'setzer/dialogs/preferences/pages/page_shortcuts.py'


def load_event_to_shortcut():
    '''从源码里摘出 event_to_shortcut 单独执行，注入它依赖的模块级名字。'''
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'PageShortcuts')
    fn = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
              and node.name == 'event_to_shortcut')
    from setzer.helpers.accelerators import normalize_accelerator
    namespace = {
        'Gtk': Gtk,
        'Gdk': Gdk,
        'MODIFIER_KEYVAL_NAMES': MODIFIER_KEYVAL_NAMES,
        '_normalize_shortcut': normalize_accelerator,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SOURCE), 'exec'),
         namespace)
    return namespace['event_to_shortcut']


class ShortcutRecordingFilterTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # staticmethod 包装：否则类属性函数会经实例访问被绑定，多出隐式 self。
        cls.convert = staticmethod(load_event_to_shortcut())

    def convert_key(self, keyval, mods=0):
        # 第一个位置是方法的 self 形参：方法体不引用 self，传 None 即可。
        return self.convert(None, keyval, mods)

    def test_bare_printable_keys_rejected(self):
        # 多字符 keysym 名的可打印键正是旧 len(key)==1 规则的漏网之鱼。
        for keyval in (Gdk.KEY_minus, Gdk.KEY_space, Gdk.KEY_slash,
                       Gdk.KEY_period, Gdk.KEY_comma):
            self.assertIsNone(self.convert_key(keyval),
                              'bare {} must not be recordable'.format(
                                  Gdk.keyval_name(keyval)))

    def test_bare_dead_keys_rejected(self):
        # dead_ 键 keyval_to_unicode 为 0，但裸按启动重音组合产出组合字符，
        # 与可打印键同类（dead_tilde 的规范名是 dead_perispomeni，同前缀）。
        for keyval in (Gdk.KEY_dead_acute, Gdk.KEY_dead_tilde,
                       Gdk.KEY_dead_diaeresis):
            self.assertIsNone(self.convert_key(keyval),
                              'bare {} starts text composition'.format(
                                  Gdk.keyval_name(keyval)))

    def test_bare_single_char_keys_still_rejected(self):
        # 旧规则本来就拦得住的单字符键名，钉住不回退。
        for keyval in (Gdk.KEY_a, Gdk.KEY_1, Gdk.KEY_slash):
            self.assertIsNone(self.convert_key(keyval))

    def test_shift_only_printable_rejected(self):
        # Shift+A 输入 'A'、Shift+slash 输入 '?'：state 非零但仍是打字，
        # 旧规则（只在 state==0 时检查）整类放行。
        shift = Gdk.ModifierType.SHIFT_MASK
        for keyval in (Gdk.KEY_A, Gdk.KEY_question, Gdk.KEY_underscore):
            self.assertIsNone(self.convert_key(keyval, shift),
                              'shift-only {} still inserts text'.format(
                                  Gdk.keyval_name(keyval)))

    def test_bare_non_printable_keys_allowed(self):
        # 功能键与不产出文本的编辑键维持可单独绑定；Return / Delete 虽有
        # 控制字符映射（0x0D / 0x7F），但补全键默认值就在用它们。
        self.assertEqual(self.convert_key(Gdk.KEY_F5), 'F5')
        self.assertEqual(self.convert_key(Gdk.KEY_Tab), 'Tab')
        self.assertEqual(self.convert_key(Gdk.KEY_Return), 'Return')
        self.assertEqual(self.convert_key(Gdk.KEY_Escape), 'Escape')
        self.assertEqual(self.convert_key(Gdk.KEY_Up), 'Up')
        self.assertEqual(self.convert_key(Gdk.KEY_Delete), 'Delete')

    def test_action_defaults_remain_recordable(self):
        # 动作路径的合法组合：含实际修饰键即可录，含可打印键也不拦。
        # 这些串与 settings 默认键位逐字对得上，用户重申原键不会被卡住。
        control = Gdk.ModifierType.CONTROL_MASK
        alt = Gdk.ModifierType.ALT_MASK
        shift = Gdk.ModifierType.SHIFT_MASK
        self.assertEqual(self.convert_key(Gdk.KEY_Tab, control),
                         '<Control>Tab')
        self.assertEqual(self.convert_key(Gdk.KEY_Tab, control | shift),
                         '<Control><Shift>Tab')
        self.assertEqual(self.convert_key(Gdk.KEY_Up, alt), '<Alt>Up')
        self.assertEqual(self.convert_key(Gdk.KEY_Return, control),
                         '<Control>Return')
        self.assertEqual(self.convert_key(Gdk.KEY_space, control),
                         '<Control>space')
        self.assertEqual(self.convert_key(Gdk.KEY_minus, control),
                         '<Control>minus')
        self.assertEqual(self.convert_key(Gdk.KEY_c, control), '<Control>c')

    def test_modifier_key_press_does_not_finish_capture(self):
        for keyval in (Gdk.KEY_Control_L, Gdk.KEY_Shift_L, Gdk.KEY_Alt_R):
            self.assertIsNone(self.convert_key(keyval))

    def test_lock_modifiers_are_ignored(self):
        # CapsLock 掩码不应进入串（录制 Ctrl+C 时开着大写也得到小写形态）。
        control = Gdk.ModifierType.CONTROL_MASK
        lock = Gdk.ModifierType.LOCK_MASK
        self.assertEqual(self.convert_key(Gdk.KEY_c, control | lock),
                         '<Control>c')


if __name__ == '__main__':
    unittest.main()
