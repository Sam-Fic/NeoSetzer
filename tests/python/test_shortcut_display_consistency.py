#!/usr/bin/env python3
# coding: utf-8
#
# 快捷键「显示层」一致性门禁。
#
# 这类缺陷的共同点是：按键本身不生效、界面上却看不出来，或反过来——界面
# 上显示了一个根本按不出来的键。历史上踩过四次：
#   1. 默认键位写成小写 f2（GTK4 keysym 大小写敏感），书签快捷键从未生效，
#      快捷键窗口该行渲染成空白，而 format_shortcut 的手工兜底把它显示成
#      "Ctrl+F2"，把错误藏了起来；
#   2. 菜单 accel 写成 '<Tab>'，渲染成空白列（裸 'Tab' 才对）；
#   3. 命令面板按 action 名推断 settings 键，Ctrl+L / Ctrl+N / Ctrl+O
#      三条明明有键却显示为「无快捷键」；
#   4. 偏好页与快捷键窗口各写一份固定键清单，加键或提升键位时只动一边，
#      两个入口的地图从此对不上；
#   5. document_controller.on_keypress 里硬编码了一份 Ctrl+Alt+Up/Down「上/下
#      方添加光标」，与可配置键同功能同门控，却不在偏好页、快捷键窗口、冲突
#      检测任何一处——用户改绑也关不掉。键位迁到 Alt+Shift+Up/Down 的同时补上
#      CaptureKeyConsumptionTest，杜绝下一条隐形键。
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
PREFERENCES_PAGE = ROOT / 'setzer/dialogs/preferences/pages/page_shortcuts.py'
SHORTCUTS_DIALOG = ROOT / 'setzer/dialogs/keyboard_shortcuts/keyboard_shortcuts.py'
DOCUMENT_CONTROLLER = ROOT / 'setzer/document/document_controller.py'
DOCUMENT_SHORTCUTS = ROOT / 'setzer/keyboard_shortcuts/shortcut_controller_document.py'
SHORTCUTS_PACKAGE = ROOT / 'setzer/keyboard_shortcuts'

# Gdk.ModifierType.*_MASK → accel 串里的修饰键名。
MODIFIER_MASKS = {
    'CONTROL_MASK': 'Control',
    'SHIFT_MASK': 'Shift',
    'ALT_MASK': 'Alt',
    'META_MASK': 'Super',
    'SUPER_MASK': 'Super',
}


def load_dicts():
    '''Parse registry tables without importing gi.'''
    tree = ast.parse(ACCELS.read_text(encoding='utf-8'))
    tables = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)):
            name = node.targets[0].id
            if name in ('SETTINGS_KEY_TO_ACTION', 'FIXED_ACCELS',
                        'FIXED_SHORTCUTS'):
                tables[name] = ast.literal_eval(node.value)
    # 别名默认值与隐藏 ID 规则位于 gi-free 的 accelerators 模块，供设置层
    # 直接复用；其余动作映射仍从 shortcut_accels 的静态表读取。
    accelerator_tree = ast.parse(
        (ROOT / 'setzer/helpers/accelerators.py').read_text(encoding='utf-8'))
    for node in accelerator_tree.body:
        if (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == 'ACTION_ALIASES'):
            tables['ACTION_ALIASES'] = ast.literal_eval(node.value)
    return tables


def load_page_categories():
    '''Parse PageShortcuts.SHORTCUT_CATEGORIES without importing gi.'''
    tree = ast.parse(PREFERENCES_PAGE.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'PageShortcuts')
    for node in cls.body:
        if (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == 'SHORTCUT_CATEGORIES'):
            return ast.literal_eval(node.value)
    raise AssertionError('SHORTCUT_CATEGORIES not found')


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


def load_keyval_constants(tree):
    '''模块级 ``_KEYVAL_D = Gdk.keyval_from_name('d')`` → {'_KEYVAL_D': 'd'}。'''
    constants = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.startswith('_KEYVAL_')
                and isinstance(node.value, ast.Call) and node.value.args):
            try:
                constants[node.targets[0].id] = ast.literal_eval(node.value.args[0])
            except (ValueError, SyntaxError):
                continue
    return constants


def _keyval_name(node, constants):
    '''认得出 ``_KEYVAL_D`` 与 ``Gdk.KEY_d`` 两种写法，其余返回 None。'''
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr.startswith('KEY_'):
        return node.attr[len('KEY_'):]
    return None


def _positive_modifiers(node, local_masks):
    '''表达式中被正向检查的修饰键；``not (...)`` 包住的子树不计。'''
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return set()
        return _positive_modifiers(node.operand, local_masks)
    mods = set()
    if isinstance(node, ast.Attribute) and node.attr in MODIFIER_MASKS:
        mods.add(MODIFIER_MASKS[node.attr])
    elif isinstance(node, ast.Name) and node.id in local_masks:
        mods.update(local_masks[node.id])
    for child in ast.iter_child_nodes(node):
        mods.update(_positive_modifiers(child, local_masks))
    return mods


def load_consumed_key_combos(path):
    '''抽出文件里所有按键处理器主张的「修饰键 + 键」组合，形如 ``<Control><Alt>Up``。

    判定刻意宽松：只要一个 if 同时比较 ``keyval == <某个键>`` 又正向检查了
    Control/Alt/Super，就算应用主张这把键，不追问它最终有没有 return True——
    宁可多报，也不能漏掉一条偏好页与冲突检测都看不见的键。纯 Shift 组合不计：
    Shift+方向键是编辑器原生的扩选键，本应用从不主张。
    '''
    tree = ast.parse(path.read_text(encoding='utf-8'))
    constants = load_keyval_constants(tree)

    combos = set()
    for handler in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        # ``ctrl_alt = CONTROL | ALT`` 这类局部掩码别名与直接写掩码等价。
        local_masks = {}
        for node in ast.walk(handler):
            if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.BinOp)):
                mods = _positive_modifiers(node.value, local_masks)
                if mods:
                    local_masks[node.targets[0].id] = mods

        for node in ast.walk(handler):
            if not isinstance(node, ast.If):
                continue
            keys = set()
            for sub in ast.walk(node.test):
                if (isinstance(sub, ast.Compare) and len(sub.ops) == 1
                        and isinstance(sub.ops[0], ast.Eq)
                        and isinstance(sub.left, ast.Name) and sub.left.id == 'keyval'):
                    key = _keyval_name(sub.comparators[0], constants)
                    if key:
                        keys.add(key)
            mods = _positive_modifiers(node.test, local_masks)
            if not keys or not (mods & {'Control', 'Alt', 'Super'}):
                continue
            prefix = ''.join('<%s>' % name for name in ('Control', 'Shift', 'Alt', 'Super')
                             if name in mods)
            combos.update(prefix + key for key in keys)
    return combos


def registered_accels():
    '''用户能发现的键位并集：可配置默认值 ∪ 固定别名 ∪ 固定键表 ∪ 已登记硬编码键。'''
    tables = load_dicts()
    accels = {value for value in load_defaults().values() if value}
    for accelerators in tables['ACTION_ALIASES'].values():
        accels.update(accelerators)
    for accelerator, _title, _subtitle in tables['FIXED_SHORTCUTS']:
        accels.add(accelerator)
    accels.update(FixedShortcutsTableTest.HARDCODED_ACCELS)
    return {ShortcutRegistryCoverageTest._normalize(accel) for accel in accels if accel}


class AddCursorKeyTest(unittest.TestCase):
    '''「上/下方添加光标」键位重排：默认值、显示 fallback、迁移链三处一致。

    Ctrl+Shift+↑/↓ 是 GtkTextView 内建的按段落扩展选区（gtktextview.c 的
    add_move_binding 会连带注册 Shift 扩展版），文档层 CAPTURE 抢走它会让键盘
    用户失去段落选择，因此这组键迁到 Alt+Shift+↑/↓。
    '''

    def test_defaults_are_alt_shift_arrows(self):
        defaults = load_defaults()
        self.assertEqual(defaults['add_cursor_above'], '<Alt><Shift>Up')
        self.assertEqual(defaults['add_cursor_below'], '<Alt><Shift>Down')

    def test_fallbacks_match_settings_defaults(self):
        # 两处 fallback 与默认值逐字符相同，否则老配置缺键时会显示一个按不出来的键。
        defaults = load_defaults()
        for path in (SHORTCUTS_DIALOG, DOCUMENT_SHORTCUTS):
            source = path.read_text(encoding='utf-8')
            for settings_key in ('add_cursor_above', 'add_cursor_below'):
                match = re.search(
                    r"shortcuts\.get\('{}', '([^']*)'\)".format(settings_key), source)
                self.assertIsNotNone(
                    match, '{} not listed in {}'.format(settings_key, path.name))
                self.assertEqual(match.group(1), defaults[settings_key])

    def test_both_legacy_defaults_migrate(self):
        source = SETTINGS.read_text(encoding='utf-8')
        for entry in ("'add_cursor_above': ('<Control><Alt>Up', '<Alt><Shift>Up')",
                      "'add_cursor_below': ('<Control><Alt>Down', '<Alt><Shift>Down')",
                      "if shortcuts.get('add_cursor_above') == '<Control><Shift>Up':",
                      "if shortcuts.get('add_cursor_below') == '<Control><Shift>Down':"):
            self.assertIn(entry, source,
                          'missing add_cursor migration entry: {}'.format(entry))

    def test_no_hardcoded_duplicate_binding(self):
        # Ctrl+Alt+↑/↓ 曾作为隐形第二绑定硬编码在按键处理器里：同功能、同门控，
        # 却不出现在偏好页与冲突检测中，用户改绑也关不掉。只允许走可配置键。
        self.assertNotIn('ctrl_alt', DOCUMENT_CONTROLLER.read_text(encoding='utf-8'))


class CaptureKeyConsumptionTest(unittest.TestCase):
    '''按键处理器主张的每个组合键都必须在某张地图上有名有姓。

    隐形硬编码键的代价不是「按不出来」，而是「按得出来却无从取消」：它不进
    偏好设置、不进快捷键窗口、也不进冲突检测，用户改绑别的动作后它照样抢键。

    范围只覆盖文档按键处理器。补全 / 片段 / 预览那几个同相位控制器的组合键要么
    由 preferences 里的上下文键驱动（补全触发键、接受键，刻意不参与全局冲突检测），
    要么是无修饰键的裸键，都不属于「地图外的可配置键位」。
    '''

    def test_handler_combos_are_discoverable(self):
        registered = registered_accels()
        offenders = sorted(
            combo for combo in load_consumed_key_combos(DOCUMENT_CONTROLLER)
            if ShortcutRegistryCoverageTest._normalize(combo) not in registered)
        self.assertEqual(
            offenders, [],
            'combos consumed by document key handlers but bound nowhere user-visible: {} '
            '— make them configurable in keyboard_shortcuts or list them in '
            'FIXED_SHORTCUTS / HARDCODED_ACCELS'.format(offenders))

    def test_literal_shortcut_registrations_are_discoverable(self):
        # create_and_add_shortcut 直接写字面键串（不走 shortcuts.get）同样必须可见。
        registered = registered_accels()
        offenders = []
        for path in sorted(SHORTCUTS_PACKAGE.glob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and getattr(node.func, 'attr', None) == 'create_and_add_shortcut'
                        and node.args and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str)):
                    accel = node.args[0].value
                    if ShortcutRegistryCoverageTest._normalize(accel) not in registered:
                        offenders.append('{}:{}'.format(path.name, accel))
        self.assertEqual(offenders, [],
                         'literal accels registered nowhere visible: {}'.format(offenders))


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
        # 别名是附加项，主绑定仍必须来自 settings（可在偏好页改绑）；
        # 别名自身的隐藏项只用于精确移除，不替代主绑定。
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


def load_page_action_titles():
    '''Return the keys of PageShortcuts.get_action_title's title dict.'''
    tree = ast.parse(PREFERENCES_PAGE.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Attribute)
                and node.targets[0].attr == '_action_titles'
                and isinstance(node.value, ast.Dict)):
            return {ast.literal_eval(key) for key in node.value.keys}
    raise AssertionError('_action_titles not found')


class ShortcutPageCoverageTest(unittest.TestCase):
    '''设置页是快捷键的唯一地图：可配置键一行不少，固定键单列只读组。

    偏好页与快捷键窗口一度各写一份清单，加键与改键时必然漂移。本组把
    「快捷键全收进设置页」变成回归约束：新增 keyboard_shortcuts 键必须登记进
    SHORTCUT_CATEGORIES，新增 application accel 别名必须进 FIXED_SHORTCUTS。
    '''

    def setUp(self):
        self.defaults = load_defaults()
        self.listed = {name
                       for _title, names in load_page_categories()
                       for name in names}

    def test_every_configurable_key_is_listed_on_the_page(self):
        missing = sorted(set(self.defaults) - self.listed)
        self.assertEqual(
            missing, [],
            'these keys work in the app but never appear on the Keyboard '
            'page: {}'.format(missing))

    def test_page_lists_only_configurable_keys(self):
        # 分类里写了 settings 没有的键：load_shortcuts 的
        # ``if action_name in shortcuts`` 会跳过它，等于把死键写进地图。
        self.assertEqual(sorted(self.listed - set(self.defaults)), [])

    def test_every_listed_key_has_a_row_title(self):
        # 缺标题时 get_action_title 回落到 settings 键名，页面行会显示
        # 'fullscreen'、'next_bookmark' 这类 snake_case 原文——既不可读，
        # 也永远不会进翻译目录。
        missing = sorted(self.listed - load_page_action_titles())
        self.assertEqual(
            missing, [],
            'these keys render their raw settings name on the Keyboard page: '
            '{}'.format(missing))

    def test_fixed_group_is_built_from_the_shared_table(self):
        source = PREFERENCES_PAGE.read_text(encoding='utf-8')
        self.assertIn('self._build_fixed_group()', source)
        self.assertIn('for accelerator, title, subtitle in FIXED_SHORTCUTS',
                      source)

    def test_dialog_shares_the_fixed_table(self):
        # 固定键在快捷键窗口手写一遍就会与偏好页漂移（此前正是两份清单）。
        dialog = SHORTCUTS_DIALOG.read_text(encoding='utf-8')
        self.assertIn('FIXED_SHORTCUTS', dialog)
        for literal in ("'F3'", "'<Shift>F3'", "'<Control>equal'",
                        "'<ctrl>Y'", "'Insert'"):
            self.assertNotIn(literal, dialog,
                             '{} must come from FIXED_SHORTCUTS'.format(literal))


class FixedShortcutsTableTest(unittest.TestCase):
    '''只读展示的固定键必须真实存在，也不能抢可配置键的位置。'''

    # 由控制器硬编码注册、不在 accel 别名表里的固定键：文档层的 Ctrl+Y、
    # GtkSourceView 的 Insert、Git 提交框的 Ctrl+Return / Ctrl+KP_Enter、
    # 章节导航的 Alt+Up/Down。
    HARDCODED_ACCELS = frozenset({
        '<Control>y', 'Insert', '<Alt>Up', '<Alt>Down',
        '<Control>Return', '<Control>KP_Enter',
    })
    # 上下文键与可配置默认键同串时按焦点分流：章节导航与编辑态移动行，
    # 以及 Git 提交框内的 Ctrl+Return（编辑器中仍是可配置的换行键）。
    CONTEXT_SPLIT_ACCELS = frozenset({
        '<Alt>Up', '<Alt>Down', '<Control>Return', '<Control>KP_Enter',
    })

    def setUp(self):
        self.tables = load_dicts()
        self.fixed = self.tables['FIXED_SHORTCUTS']

    def test_every_fixed_entry_is_registered(self):
        aliases = set()
        for accelerators in self.tables['ACTION_ALIASES'].values():
            aliases.update(accelerators)
        for accelerator, _title, _subtitle in self.fixed:
            self.assertTrue(
                accelerator in aliases or accelerator in self.HARDCODED_ACCELS,
                '{} is shown as fixed but nothing registers it'.format(accelerator))

    def test_every_alias_is_shown_as_fixed(self):
        shown = {accelerator for accelerator, _title, _subtitle in self.fixed}
        for accelerators in self.tables['ACTION_ALIASES'].values():
            for accelerator in accelerators:
                self.assertIn(
                    accelerator, shown,
                    '{} is bound but never shown on the Keyboard page'.format(
                        accelerator))

    def test_fixed_entries_do_not_shadow_configurable_defaults(self):
        normalized = {
            ShortcutRegistryCoverageTest._normalize(accelerator)
            for accelerator in load_defaults().values() if accelerator
        }
        for accelerator, _title, _subtitle in self.fixed:
            if accelerator in self.CONTEXT_SPLIT_ACCELS:
                continue
            self.assertNotIn(
                ShortcutRegistryCoverageTest._normalize(accelerator), normalized,
                '{} collides with a configurable default binding'.format(accelerator))


def _literal_translation_dict(path, function_name, class_name=None,
                              local_dict_name=None):
    '''Extract a dict whose values must all be literal _('...') calls.'''
    tree = ast.parse(path.read_text(encoding='utf-8'))
    scope = tree.body
    if class_name is not None:
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == class_name)
        scope = cls.body
    fn = next(node for node in scope
              if isinstance(node, ast.FunctionDef) and node.name == function_name)
    if local_dict_name is None:
        dict_node = next(node for node in ast.walk(fn) if isinstance(node, ast.Dict))
    else:
        assign = next(
            node for node in ast.walk(fn)
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == local_dict_name
                    for t in node.targets))
        dict_node = assign.value
    result = {}
    for key_node, value_node in zip(dict_node.keys, dict_node.values):
        key = ast.literal_eval(key_node)
        assert isinstance(value_node, ast.Call), (key, ast.dump(value_node))
        assert isinstance(value_node.func, ast.Name) and value_node.func.id == '_'
        assert len(value_node.args) == 1 and isinstance(value_node.args[0], ast.Constant)
        result[key] = value_node.args[0].value
    return result


def _pot_msgids():
    import polib
    pot = polib.pofile(str(ROOT / 'po/setzer.pot'), wrapwidth=-1)
    return {entry.msgid for entry in pot if entry.msgid}


class FixedShortcutLabelsContractTest(unittest.TestCase):
    '''固定键标题/副标题的字面量提取与大小写契约（不实例化 widget）。'''

    HEADER_TITLES = {
        'Find next match': 'Find Next Match',
        'Find previous match': 'Find Previous Match',
        'Zoom in': 'Zoom In',
        'Zoom out': 'Zoom Out',
        'Redo': 'Redo',
        'Commit': 'Commit',
        'Toggle insert / overwrite': 'Toggle Insert / Overwrite',
        'Previous section': 'Previous Section',
        'Next section': 'Next Section',
    }

    def setUp(self):
        self.fixed = load_dicts()['FIXED_SHORTCUTS']

    def test_preferences_header_titles_cover_table_and_use_literals(self):
        titles = _literal_translation_dict(
            PREFERENCES_PAGE, 'fixed_shortcut_titles')
        self.assertEqual(titles, self.HEADER_TITLES)
        self.assertEqual({title for _accel, title, _sub in self.fixed},
                         set(titles))

    def test_preferences_build_group_has_no_variable_translation_call(self):
        tree = ast.parse(PREFERENCES_PAGE.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'PageShortcuts')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == '_build_fixed_group')
        variable_calls = [
            ast.unparse(call) for call in ast.walk(fn)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == '_'
            and not (len(call.args) == 1 and isinstance(call.args[0], ast.Constant))
        ]
        self.assertEqual(variable_calls, [])
        self.assertIn('row.set_title(titles[title])', ast.unparse(fn))
        self.assertIn('row.set_subtitle(subtitles[subtitle])', ast.unparse(fn))

    def test_preferences_subtitles_cover_table_and_use_literals(self):
        subtitles = _literal_translation_dict(
            PREFERENCES_PAGE, 'fixed_shortcut_subtitles')
        expected = {entry[2] for entry in self.fixed if entry[2]}
        self.assertEqual(set(subtitles), expected)
        for key, value in subtitles.items():
            self.assertEqual(value, key)

    def test_dialog_fixed_titles_are_sentence_case_literals(self):
        titles = _literal_translation_dict(
            SHORTCUTS_DIALOG, 'build_shortcuts_data',
            class_name='KeyboardShortcutsDialog', local_dict_name='fixed_titles')
        self.assertEqual(set(titles), {title for _accel, title, _sub in self.fixed})
        for key, value in titles.items():
            self.assertEqual(value, key)

    def test_dialog_items_use_literal_translations_only(self):
        tree = ast.parse(SHORTCUTS_DIALOG.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'KeyboardShortcutsDialog')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == 'build_shortcuts_data')
        non_literal = [
            ast.unparse(call) for call in ast.walk(fn)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == '_'
            and not (len(call.args) == 1 and isinstance(call.args[0], ast.Constant))
        ]
        self.assertEqual(non_literal, [])

    def test_latex_shortcut_titles_are_clean_sentence_case(self):
        tree = ast.parse(SHORTCUTS_DIALOG.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'KeyboardShortcutsDialog')
        fn = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == 'build_shortcuts_data')
        title_values = []
        for node in ast.walk(fn):
            if isinstance(node, ast.Dict):
                for key_node, value_node in zip(node.keys, node.values):
                    if (isinstance(key_node, ast.Constant)
                            and key_node.value == 'title'):
                        title_values.append(value_node)
        self.assertIn('_(\'Comment or uncomment current lines\')',
                      [ast.unparse(v) for v in title_values])
        self.assertIn('_(\'New line\')', [ast.unparse(v) for v in title_values])
        for value_node in title_values:
            if (isinstance(value_node, ast.BinOp)
                    and isinstance(value_node.left, ast.Call)
                    and ast.unparse(value_node.left) == "_('New line')"):
                self.fail('New line item must not append a key hint to the title')

    def test_pot_contains_fixed_shortcut_and_updated_latex_msgids(self):
        msgids = _pot_msgids()
        expected = (
            set(self.HEADER_TITLES.values())
            | {entry[1] for entry in self.fixed}
            | {entry[2] for entry in self.fixed if entry[2]}
            | {'Comment or uncomment current lines', 'New line'}
        )
        self.assertEqual(sorted(expected - msgids), [])
        self.assertNotIn('Comment / Uncomment current line(s)', msgids)


if __name__ == '__main__':
    unittest.main()
