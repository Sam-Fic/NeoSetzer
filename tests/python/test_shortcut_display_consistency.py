#!/usr/bin/env python3
# coding: utf-8
#
# 快捷键「显示层」一致性门禁。
#
# 这类缺陷的共同点是：按键本身不生效、界面上却看不出来，或反过来——界面
# 上显示了一个根本按不出来的键。历史上踩过三次：
#   1. 默认键位写成小写 f2（GTK4 keysym 大小写敏感），书签快捷键从未生效，
#      快捷键窗口该行渲染成空白，而 format_shortcut 的手工兜底把它显示成
#      "Ctrl+F2"，把错误藏了起来；
#   2. 菜单 accel 写成 '<Tab>'，渲染成空白列（裸 'Tab' 才对）；
#   3. 命令面板按 action 名推断 settings 键，Ctrl+L / Ctrl+N / Ctrl+O
#      三条明明有键却显示为「无快捷键」。
#
# 本测试在无显示环境下运行（meson test 的口径），只做字符串与注册表层面的
# 交叉校验，不实例化任何 widget。

import ast
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SETTINGS = ROOT / 'setzer/settings/settings.py'
ACCELS = ROOT / 'setzer/keyboard_shortcuts/shortcut_accels.py'
CATALOG = ROOT / 'setzer/command_palette/catalog.py'
CONTEXT_MENU = ROOT / 'setzer/popovers/context_menu/context_menu_viewgtk.py'


def load_dicts():
    '''Parse the two registry tables without importing gi.'''
    tree = ast.parse(ACCELS.read_text(encoding='utf-8'))
    tables = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)):
            name = node.targets[0].id
            if name in ('SETTINGS_KEY_TO_ACTION', 'ACTION_ALIASES', 'FIXED_ACCELS'):
                tables[name] = ast.literal_eval(node.value)
    return tables


def load_defaults():
    source = SETTINGS.read_text(encoding='utf-8')
    return dict(re.findall(
        r"self\.defaults\['keyboard_shortcuts'\]\['([a-z_0-9]+)'\] = '([^']*)'",
        source))


def load_commands():
    '''Return (identifier, action_name, shortcut_key) for every palette command.'''
    tree = ast.parse(CATALOG.read_text(encoding='utf-8'))
    commands = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'CommandDescriptor':
            identifier = ast.literal_eval(node.args[0])
            action = ast.literal_eval(node.args[3])
            key = ast.literal_eval(node.args[5]) if len(node.args) > 5 else None
            commands.append((identifier, action, key))
    return commands


class ShortcutLiteralSyntaxTest(unittest.TestCase):
    '''键位串必须是 GTK4 能解析的写法（不依赖 gi，用与 GTK 一致的规则）。'''


    def test_function_keys_are_uppercase(self):
        # GTK4 的 accelerator 解析对 keysym 大小写敏感：'f2' 不是 keysym，
        # gtk_accelerator_parse 返回 False。功能键必须写成 F1..F12。
        offenders = [
            (settings_key, accelerator)
            for settings_key, accelerator in load_defaults().items()
            if accelerator and re.fullmatch(r'(?:<[^>]+>)*f\d{1,2}', accelerator)
        ]
        self.assertEqual(offenders, [],
                         'function-key keysyms must be uppercase (e.g. F2, not f2)')

    def test_bare_tab_is_written_without_brackets(self):
        # '<Tab>' 不可解析（渲染成空白列），裸 'Tab' 才有效。只检查 _action_item
        # 调用的实参，不看注释文本——注释里引用这个坏写法是说明性的。
        tree = ast.parse(CONTEXT_MENU.read_text(encoding='utf-8'))
        offenders = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and getattr(node.func, 'id', None) == '_action_item'):
                for arg in node.args[2:]:
                    if isinstance(arg, ast.Constant) and arg.value == '<Tab>':
                        offenders.append(node.lineno)
        self.assertEqual(offenders, [],
                         "'<Tab>' does not parse; use bare 'Tab' for the accel attribute")

    def test_no_modifier_only_accelerators(self):
        # 只有修饰符没有主键的串（如 '<Control>' ）无法解析。
        offenders = [
            (key, accel) for key, accel in load_defaults().items()
            if accel and re.fullmatch(r'(?:<[A-Za-z]+>)+', accel)
        ]
        self.assertEqual(offenders, [])


class ShortcutRegistryCoverageTest(unittest.TestCase):
    '''显示层引用的每个键都必须真实存在、且指向真实注册的动作。'''

    def setUp(self):
        self.defaults = load_defaults()
        self.tables = load_dicts()

    def test_every_mapped_settings_key_exists_in_defaults(self):
        for settings_key in self.tables['SETTINGS_KEY_TO_ACTION']:
            self.assertIn(settings_key, self.defaults,
                          'settings key {} missing from defaults'.format(settings_key))

    def test_defaults_have_no_duplicate_bindings(self):
        # 同键只能映射一个动作（后注册者覆盖），默认值层面不允许重复。
        seen = {}
        for settings_key, accelerator in self.defaults.items():
            if not accelerator:
                continue
            normalized = self._normalize(accelerator)
            self.assertNotIn(
                normalized, seen,
                'duplicate default binding {} between {} and {}'.format(
                    accelerator, seen.get(normalized), settings_key))
            seen[normalized] = settings_key

    @staticmethod
    def _normalize(accelerator):
        mods = re.findall(r'<([^>]+)>', accelerator)
        key = re.sub(r'<[^>]+>', '', accelerator)
        order = ('Control', 'Shift', 'Alt', 'Super')
        ordered = [m for m in order if m in mods] + [m for m in mods if m not in order]
        key = key.lower() if len(key) == 1 else key
        return ''.join('<%s>' % m for m in ordered) + key


class CommandPaletteShortcutLabelTest(unittest.TestCase):
    '''命令面板的快捷键标注覆盖：有键的命令不能显示成「无快捷键」。'''

    def setUp(self):
        self.defaults = load_defaults()
        self.tables = load_dicts()
        self.actions_with_accel = self._actions_with_accel()

    def _actions_with_accel(self):
        '''action 名 -> 生效的键位数组（application accel + 固定键）。'''
        result = {}
        for settings_key, detailed_action in self.tables['SETTINGS_KEY_TO_ACTION'].items():
            accelerator = self.defaults.get(settings_key, '')
            accels = [accelerator] if accelerator else []
            accels += self.tables['ACTION_ALIASES'].get(detailed_action, [])
            if accels:
                result.setdefault(detailed_action.split('.', 1)[1], []).extend(accels)
        for detailed_action, accels in self.tables['FIXED_ACCELS'].items():
            result.setdefault(detailed_action.split('.', 1)[1], []).extend(accels)
        return result

    def test_commands_with_a_real_accel_render_a_label(self):
        # 有键却显示为空，是因为推断出的 settings 键不存在（如
        # new-latex-document -> new_latex_document）。修复后的渲染路径是
        # 「先查 settings 键，未命中再回落 FIXED_ACCELS」，这里按同一契约断言。
        fixed = {action.split('.', 1)[1]: accels
                 for action, accels in self.tables['FIXED_ACCELS'].items()}
        missing = []
        for identifier, action, shortcut_key in load_commands():
            declared = shortcut_key or action.replace('-', '_')
            shown = self.defaults.get(declared, '') or fixed.get(action, [])
            real = self.actions_with_accel.get(action, [])
            if real and not shown:
                missing.append((identifier, action, declared, real))
        self.assertEqual(missing, [],
                         'these commands have a key but would render without one')

    def test_no_stale_shortcut_key_pointing_at_missing_setting(self):
        # 反向保护：显式声明的 shortcut_key 必须真实存在于默认键位表，
        # 否则等于把标注静默丢掉。
        stale = []
        for identifier, _action, shortcut_key in load_commands():
            if shortcut_key is None:
                continue
            if shortcut_key not in self.defaults:
                stale.append((identifier, shortcut_key))
        self.assertEqual(stale, [])


class ZoomAliasTest(unittest.TestCase):
    '''Ctrl+= 必须能放大：它是 Ctrl++ 的别名，不是第二个独立绑定。'''

    def setUp(self):
        self.tables = load_dicts()

    def test_ctrl_equal_is_an_alias_of_zoom_in(self):
        # 美式键盘不带 Shift 的那个键产生 keysym 'equal'（keyval 61），
        # 而默认绑定是 'plus'（43）——不补别名时 Ctrl+= 静默无反应。
        self.assertIn('<Control>equal',
                      self.tables['ACTION_ALIASES'].get('win.zoom-in', []),
                      'Ctrl+= must be registered as a zoom-in alias')

    def test_keypad_keys_are_covered(self):
        self.assertIn('<Control>KP_Add',
                      self.tables['ACTION_ALIASES'].get('win.zoom-in', []))
        self.assertIn('<Control>KP_Subtract',
                      self.tables['ACTION_ALIASES'].get('win.zoom-out', []))

    def test_zoom_defaults_stay_in_settings(self):
        # 别名是附加项，主绑定仍必须来自 settings（可在偏好页改绑）。
        mapping = self.tables['SETTINGS_KEY_TO_ACTION']
        self.assertEqual(mapping['zoom_in'], 'win.zoom-in')
        self.assertEqual(mapping['zoom_out'], 'win.zoom-out')

    def test_alias_targets_have_a_primary_settings_binding(self):
        # 别名必须挂在「有 settings 主绑定」的动作上，否则用户改不掉它。
        primary = set(self.tables['SETTINGS_KEY_TO_ACTION'].values())
        for detailed_action in self.tables['ACTION_ALIASES']:
            self.assertIn(detailed_action, primary,
                          '{} has aliases but no configurable primary binding'.format(
                              detailed_action))


class BookmarkShortcutTest(unittest.TestCase):
    '''书签三键：默认值可解析、迁移覆盖坏值、快捷键窗口与菜单标注一致。'''

    def test_defaults_use_uppercase_function_keys(self):
        defaults = load_defaults()
        self.assertEqual(defaults['toggle_bookmark'], '<Control>F2')
        self.assertEqual(defaults['next_bookmark'], 'F2')
        self.assertEqual(defaults['previous_bookmark'], '<Control><Shift>F2')

    def test_migration_rewrites_lowercase_legacy_values(self):
        source = SETTINGS.read_text(encoding='utf-8')
        legacy_pairs = (
            "'toggle_bookmark': ('<Control>f2', '<Control>F2')",
            "'next_bookmark': ('f2', 'F2')",
            "'previous_bookmark': ('<Control><Shift>f2', '<Control><Shift>F2')",
        )
        for legacy in legacy_pairs:
            self.assertIn(legacy, source,
                          'missing lowercase-F2 migration entry: {}'.format(legacy))

    def test_dialog_fallbacks_match_settings_defaults(self):
        # 快捷键窗口的 fallback 与实际默认值必须同形，否则老配置缺键时
        # 会显示一个按不出来的键。
        dialog = (ROOT / 'setzer/dialogs/keyboard_shortcuts/keyboard_shortcuts.py').read_text(encoding='utf-8')
        defaults = load_defaults()
        for settings_key in ('toggle_bookmark', 'next_bookmark', 'previous_bookmark'):
            match = re.search(
                r"shortcuts\.get\('{}', '([^']*)'\)".format(settings_key), dialog)
            self.assertIsNotNone(match, '{} not listed in shortcuts dialog'.format(settings_key))
            self.assertEqual(match.group(1), defaults[settings_key])


class SidebarAndMenuKeyTest(unittest.TestCase):
    '''F8/F9/Shift+F9 重排：动作映射、默认值、显示 fallback 三者一致。'''

    def setUp(self):
        self.defaults = load_defaults()
        self.tables = load_dicts()

    def test_actions_are_mapped(self):
        mapping = self.tables['SETTINGS_KEY_TO_ACTION']
        self.assertEqual(mapping['sidebar_left'], 'win.toggle-left-sidebar')
        self.assertEqual(mapping['sidebar_right'], 'win.toggle-right-sidebar')
        self.assertEqual(mapping['context_menu'], 'win.show-context-menu')

    def test_default_keys(self):
        self.assertEqual(self.defaults['context_menu'], 'F8')
        self.assertEqual(self.defaults['symbols'], 'F12')
        self.assertEqual(self.defaults['sidebar_left'], 'F9')
        self.assertEqual(self.defaults['sidebar_right'], '<Shift>F9')
        # Diff 视图不再占默认键，但仍可在偏好设置里绑定。
        self.assertEqual(self.defaults['diff_view'], '')

    def test_dialog_fallbacks_match_new_defaults(self):
        dialog = (ROOT / 'setzer/dialogs/keyboard_shortcuts/keyboard_shortcuts.py').read_text(encoding='utf-8')
        for settings_key in ('sidebar_left', 'sidebar_right', 'symbols',
                             'context_menu'):
            match = re.search(
                r"shortcuts\.get\('{}', '([^']*)'\)".format(settings_key), dialog)
            self.assertIsNotNone(
                match, '{} not listed in shortcuts dialog'.format(settings_key))
            self.assertEqual(match.group(1), self.defaults[settings_key])

    def test_migration_entries_are_present(self):
        source = SETTINGS.read_text(encoding='utf-8')
        for entry in ("'symbols': ('<Control><Shift>s', 'F12')",
                      "'context_menu': ('F12', 'F8')",
                      "'diff_view': ('F9', '')"):
            self.assertIn(entry, source,
                          'missing F-key migration entry: {}'.format(entry))

    def test_callbacks_are_registered(self):
        source = ACCELS.read_text(encoding='utf-8')
        for entry in ("'toggle-left-sidebar': self.toggle_left_sidebar",
                      "'toggle-right-sidebar': self.toggle_right_sidebar"):
            self.assertIn(entry, source,
                          'missing sidebar action callback: {}'.format(entry))


if __name__ == '__main__':
    unittest.main()
