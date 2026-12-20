#!/usr/bin/env python3
# coding: utf-8

r'''输入法组字（preedit）期间编辑器必须让路。

按键控制器全在 CAPTURE 相位，早于 GtkTextView 的 IMContext 过滤，任何吃掉
可打印键的规则都会让输入法收不到键。本文件锁住两件事：

1. 文档级 tracker 的状态机（含 preedit-end 丢失时的自愈与降级）；
2. DocumentController.on_keypress 在组字期间不动缓冲区、不吞键，且不组字时
   行为与改动前逐条一致（多点编辑、Escape 清光标、方向键折叠、Return 续行
   列表、Tab 缩进/跳括号）。智能引号与自动下标的同一条闸门在
   test_smart_typing_controller.py 里按真实缓冲区文本断言。

被测方法按仓库惯例从源码里 AST 取真实现，避免测到假货。
'''

import ast
import os
import sys
import unittest
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

_IMPORT_ERROR = None
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import Gdk, Gtk, GtkSource

    from setzer.document.ime_preedit import ImePreeditTracker, find_im_context
    from setzer.document.ime_preedit import is_composing as document_is_composing
except (ImportError, ValueError) as error:  # 缺 PyGObject / GTK typelib
    Gdk = Gtk = GtkSource = ImePreeditTracker = find_im_context = None
    document_is_composing = None
    _IMPORT_ERROR = error

CONTROLLER_SOURCE = os.path.join('setzer', 'document', 'document_controller.py')

# 真 GDK keyval 值（控制键的 keysym 不是自身码点，见 _FakeGdk 注释）。
KEYVAL = {
    'Escape': 0xFF1B,
    'BackSpace': 0xFF08,
    'Tab': 0xFF09,
    'ISO_Left_Tab': 0xFE20,
    'Return': 0xFF0D,
    'KP_Enter': 0xFF8D,
    'Delete': 0xFFFF,
    'Up': 0xFF52,
    'Down': 0xFF54,
    'Left': 0xFF51,
    'Right': 0xFF53,
    'Home': 0xFF50,
    'End': 0xFF57,
    'Page_Up': 0xFF55,
    'Page_Down': 0xFF56,
    'd': ord('d'),
    'l': ord('l'),
}
CONTROL_MASK = 1 << 2
ALT_MASK = 1 << 3
SHIFT_MASK = 1 << 0
# 真 Gdk 里非字符键的 keyval_to_unicode 是 0（Tab/Return/BackSpace 例外，
# GTK 把它们映射到控制码点）。
UNICODE_OF = {
    KEYVAL['BackSpace']: 8,
    KEYVAL['Tab']: 9,
    KEYVAL['ISO_Left_Tab']: 0,
    KEYVAL['Return']: 13,
    KEYVAL['KP_Enter']: 0,
    KEYVAL['Delete']: 0x7F,
    KEYVAL['Escape']: 0,
    KEYVAL['Up']: 0,
    KEYVAL['Down']: 0,
    KEYVAL['Left']: 0,
    KEYVAL['Right']: 0,
    KEYVAL['Home']: 0,
    KEYVAL['End']: 0,
    KEYVAL['Page_Up']: 0,
    KEYVAL['Page_Down']: 0,
}


class _FakeGdk:
    # on_keypress 顶部的撤销/重做分组判断用 Gdk.KEY_z / KEY_y / KEY_Y。
    KEY_z = ord('z')
    KEY_Z = ord('Z')
    KEY_y = ord('y')
    KEY_Y = ord('Y')

    class ModifierType:
        CONTROL_MASK = CONTROL_MASK
        ALT_MASK = ALT_MASK
        SHIFT_MASK = SHIFT_MASK

    @staticmethod
    def keyval_to_unicode(keyval):
        return UNICODE_OF.get(keyval, keyval)


class _FakeGtk:

    @staticmethod
    def accelerator_get_default_mod_mask():
        return SHIFT_MASK | CONTROL_MASK | ALT_MASK


class _FakeBuffer:

    def __init__(self):
        self.text = ''

    def get_has_selection(self):
        return False


class _FakeMultiCursor:

    def __init__(self, multiple=True):
        self.multiple = multiple
        self.calls = []

    def has_multiple_cursors(self):
        return self.multiple

    def is_column_mode(self):
        return False

    def handle_insert(self, text):
        self.calls.append(('insert', text))
        return True

    def handle_delete(self, direction):
        self.calls.append(('delete', direction))
        return True

    def clear_all(self):
        self.calls.append(('clear',))

    def select_next_occurrence(self):
        self.calls.append(('select_next',))

    def select_all_occurrences(self):
        self.calls.append(('select_all',))


class _FakeDocument:

    def __init__(self, multicursor=None):
        self.multicursor = multicursor
        self.source_buffer = _FakeBuffer()
        self.settings = SimpleNamespace(get_value=lambda section, key: False)
        self.undo_closes = 0

    def _close_undo_group(self):
        self.undo_closes += 1

    def is_latex_document(self):
        return True

    def get_chars_at_cursor(self, number_of_chars):
        return ''


_METHOD_NAMES = ('on_keypress', '_ime_composing', '_ime_owns_keypress')


def _load_controller_methods():
    '''AST 取 DocumentController 的按键入口，配假依赖运行。'''
    path = os.path.join(REPO, CONTROLLER_SOURCE)
    with open(path, encoding='utf-8') as handle:
        tree = ast.parse(handle.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef)
               and node.name == 'DocumentController')
    functions = [node for node in cls.body
                 if isinstance(node, ast.FunctionDef)
                 and node.name in _METHOD_NAMES]
    missing = set(_METHOD_NAMES) - {node.name for node in functions}
    if missing:
        raise AssertionError('methods not found in document_controller.py: %s' % missing)
    # 键表用 GDK 的键名，转成大写正好对上源码里的 _KEYVAL_<名> 常量。
    namespace = {
        'Gdk': _FakeGdk,
        'Gtk': _FakeGtk,
        'DocumentSettings': SimpleNamespace(
            get_effective_value=lambda document, settings, key: False),
        **{'_KEYVAL_' + name.upper(): value for name, value in KEYVAL.items()},
    }
    # 元组常量按源码里的真定义求值：测试自写一份键表就等于自证。
    tuples = [node for node in tree.body
              if isinstance(node, ast.Assign)
              and getattr(node.targets[0], 'id', '') in _CONSTANT_NAMES]
    found = {node.targets[0].id for node in tuples}
    missing = set(_CONSTANT_NAMES) - found
    if missing:
        raise AssertionError('constants not found in document_controller.py: %s'
                             % missing)
    module = ast.Module(body=tuples + functions, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, path, 'exec'), namespace)
    return {name: namespace[name] for name in _METHOD_NAMES}


_CONSTANT_NAMES = ('_NAV_KEYVALS', '_IME_YIELD_KEYVALS')


_METHODS = _load_controller_methods()


def make_controller(composing, multicursor=None):
    controller = type('Controller', (), dict(_METHODS))()
    controller.document = _FakeDocument(multicursor)
    controller.ime_preedit = SimpleNamespace(is_composing=composing)
    controller.touched = []
    controller._multi_cursor_indent = lambda outdent=False: controller.touched.append('mc_indent')
    controller.indent_selection = lambda outdent=False: controller.touched.append('indent')
    controller.jump_over_closing_bracket = lambda: controller.touched.append('jump') or False
    controller.handle_smart_list_newline = lambda: controller.touched.append('smart_list') or False
    controller._is_mc_enabled = lambda feature=None: True
    return controller


@unittest.skipIf(ImePreeditTracker is None,
                 'PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)
class TrackerStateTest(unittest.TestCase):
    '''tracker 自身的状态机：start/end 主路，changed 与失焦查询兜底。'''

    def bare_tracker(self, im_context=None):
        tracker = ImePreeditTracker.__new__(ImePreeditTracker)
        tracker._im_context = im_context
        tracker._composing = False
        tracker._handler_ids = []
        return tracker

    def test_preedit_start_and_end_toggle_state(self):
        tracker = self.bare_tracker()

        tracker._on_preedit_start(None)
        self.assertTrue(tracker.is_composing)

        tracker._on_preedit_end(None)
        self.assertFalse(tracker.is_composing)

    def test_changed_with_empty_string_heals_a_lost_preedit_end(self):
        r'''外部输入法在切引擎等场景可能不发 preedit-end；GTK4 保证组字
        结束时 preedit-changed 会以空串再发一次，所以它是权威派生源。'''
        context = SimpleNamespace(get_preedit_string=lambda: ('', None, -1))
        tracker = self.bare_tracker(context)
        tracker._on_preedit_start(None)

        tracker._on_preedit_changed(None)

        self.assertFalse(tracker.is_composing)

    def test_changed_with_text_keeps_composing(self):
        context = SimpleNamespace(get_preedit_string=lambda: ('ni', None, -1))
        tracker = self.bare_tracker(context)
        tracker._on_preedit_start(None)

        tracker._on_preedit_changed(None)

        self.assertTrue(tracker.is_composing)

    def test_focus_out_clears_only_a_stale_flag(self):
        stale = self.bare_tracker(SimpleNamespace(
            get_preedit_string=lambda: ('', None, -1)))
        stale._on_preedit_start(None)

        stale.on_focus_out()
        self.assertFalse(stale.is_composing)

        live_context = SimpleNamespace(get_preedit_string=lambda: ('ni', None, -1))
        live = self.bare_tracker(live_context)
        live._on_preedit_start(None)

        live.on_focus_out()
        self.assertTrue(live.is_composing)

    def test_focus_out_without_context_is_quiet(self):
        tracker = self.bare_tracker(None)
        tracker._on_preedit_start(None)

        tracker.on_focus_out()

        self.assertTrue(tracker.is_composing)

    def test_unanswerable_preedit_query_keeps_previous_answer(self):
        class _BrokenContext:
            def get_preedit_string(self):
                raise TypeError('binding mismatch')

        tracker = self.bare_tracker(_BrokenContext())
        tracker._on_preedit_start(None)

        tracker._on_preedit_changed(None)

        self.assertTrue(tracker.is_composing)

    def test_shutdown_disconnects_every_handler(self):
        disconnected = []
        context = SimpleNamespace(
            get_preedit_string=lambda: ('', None, -1),
            disconnect=lambda handler_id: disconnected.append(handler_id))
        tracker = self.bare_tracker(context)
        tracker._handler_ids = [1, 2, 3]
        tracker._composing = True

        tracker.shutdown()

        self.assertEqual(disconnected, [1, 2, 3])
        self.assertIsNone(tracker._im_context)
        self.assertFalse(tracker.is_composing)

    def test_shutdown_without_im_context_does_not_raise(self):
        tracker = self.bare_tracker(None)

        tracker.shutdown()

        self.assertFalse(tracker.is_composing)

    def test_no_im_context_degrades_to_never_composing(self):
        r'''取不到 IMContext（旧绑定/视图里没有带它的控制器）时不连任何信号，
        is_composing 恒 False，等价于加闸门之前的行为。'''
        class _EmptyControllerList:
            def get_n_items(self):
                return 0

            def get_item(self, index):
                raise IndexError(index)

        class _ViewWithoutKeyController:
            def observe_controllers(self):
                return _EmptyControllerList()

        tracker = ImePreeditTracker(_ViewWithoutKeyController())

        self.assertEqual(tracker._handler_ids, [])
        self.assertFalse(tracker.is_composing)
        tracker.shutdown()

    def test_view_without_observe_controllers_degrades(self):
        class _OldView:
            pass

        tracker = ImePreeditTracker(_OldView())

        self.assertFalse(tracker.is_composing)


@unittest.skipIf(document_is_composing is None,
                 'PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)
class SharedReadTest(unittest.TestCase):
    '''子系统侧统一读法，以及拿不到 tracker 时的降级。'''

    def test_missing_controller_reads_as_not_composing(self):
        self.assertFalse(document_is_composing(SimpleNamespace()))

    def test_missing_tracker_reads_as_not_composing(self):
        document = SimpleNamespace(controller=SimpleNamespace())
        self.assertFalse(document_is_composing(document))

    def test_none_tracker_reads_as_not_composing(self):
        document = SimpleNamespace(
            controller=SimpleNamespace(ime_preedit=None))
        self.assertFalse(document_is_composing(document))

    def test_non_latex_document_is_covered_too(self):
        r'''闸门挂在文档级 controller 而不是 LaTeX 专属的 autocomplete 上，
        所以 typst / bibtex 文档（没有 document.autocomplete）同样受保护。'''
        tracker = ImePreeditTracker.__new__(ImePreeditTracker)
        tracker._im_context = None
        tracker._composing = True
        tracker._handler_ids = []
        document = SimpleNamespace(
            controller=SimpleNamespace(ime_preedit=tracker))

        self.assertTrue(document_is_composing(document))


class MultiCaretCompositionTest(unittest.TestCase):
    r'''组字时多光标不得插字符、不得清光标、不得折叠光标。'''

    def press(self, controller, keyval, state=0):
        return controller.on_keypress(None, keyval, 0, state)

    def test_printable_letter_does_not_reach_the_carets(self):
        mc = _FakeMultiCursor()
        controller = make_controller(True, mc)

        handled = self.press(controller, ord('n'))

        self.assertFalse(handled)
        self.assertEqual(mc.calls, [])

    def test_printable_letter_still_reaches_every_caret_without_composition(self):
        mc = _FakeMultiCursor()
        controller = make_controller(False, mc)

        handled = self.press(controller, ord('n'))

        self.assertTrue(handled)
        self.assertEqual(mc.calls, [('insert', 'n')])

    def test_capital_and_shifted_letters_yield(self):
        mc = _FakeMultiCursor()
        controller = make_controller(True, mc)

        self.assertFalse(self.press(controller, ord('N'), SHIFT_MASK))
        self.assertEqual(mc.calls, [])

    def test_editing_keys_yield_to_the_im(self):
        for keyval in (KEYVAL['BackSpace'], KEYVAL['Delete'], KEYVAL['Tab'],
                       KEYVAL['ISO_Left_Tab'], KEYVAL['Return'],
                       KEYVAL['KP_Enter'], KEYVAL['Escape']):
            with self.subTest(keyval=keyval):
                mc = _FakeMultiCursor()
                controller = make_controller(True, mc)

                handled = self.press(controller, keyval)

                self.assertFalse(handled)
                self.assertEqual(mc.calls, [])
                self.assertEqual(controller.touched, [])

    def test_plain_navigation_does_not_collapse_the_carets(self):
        r'''方向键在组字时是候选翻页；折叠附加光标会让输入落到别处。'''
        mc = _FakeMultiCursor()
        controller = make_controller(True, mc)

        handled = self.press(controller, KEYVAL['Down'])

        self.assertFalse(handled)
        self.assertEqual(mc.calls, [])

    def test_navigation_still_collapses_carets_without_composition(self):
        mc = _FakeMultiCursor()
        controller = make_controller(False, mc)

        handled = self.press(controller, KEYVAL['Down'])

        self.assertFalse(handled)
        self.assertEqual(mc.calls, [('clear',)])

    def test_escape_clears_carets_only_when_not_composing(self):
        composing = make_controller(True, _FakeMultiCursor())
        self.assertFalse(self.press(composing, KEYVAL['Escape']))
        self.assertEqual(composing.document.multicursor.calls, [])

        idle_mc = _FakeMultiCursor()
        idle = make_controller(False, idle_mc)
        self.assertTrue(self.press(idle, KEYVAL['Escape']))
        self.assertEqual(idle_mc.calls, [('clear',)])

    def test_editor_chords_stay_with_the_editor(self):
        r'''Ctrl/Alt 和弦是编辑器自己的命令（Ctrl+S 保存、Ctrl+D 加选区……），
        组字中不抢：输入法吃掉的候选键都是无修饰键的。'''
        mc = _FakeMultiCursor()
        controller = make_controller(True, mc)

        self.assertTrue(self.press(controller, KEYVAL['d'], CONTROL_MASK))
        self.assertEqual(mc.calls, [('select_next',)])

    def test_modified_backspace_and_delete_still_yield(self):
        r'''拼音引擎把 Ctrl+Backspace / Ctrl+Delete 用作删掉一个音节，这两把
        带修饰的删除键例外于上面的和弦规则。'''
        for keyval in (KEYVAL['BackSpace'], KEYVAL['Delete']):
            with self.subTest(keyval=keyval):
                mc = _FakeMultiCursor()
                controller = make_controller(True, mc)

                handled = self.press(controller, keyval, CONTROL_MASK)

                self.assertFalse(handled)
                self.assertEqual(mc.calls, [])

    def test_chords_still_add_carets_when_not_composing(self):
        mc = _FakeMultiCursor()
        controller = make_controller(False, mc)

        self.assertTrue(self.press(controller, KEYVAL['d'], CONTROL_MASK))

        self.assertEqual(mc.calls, [('select_next',)])

    def test_undo_group_still_closes_before_the_gate(self):
        r'''Ctrl+Z 只关撤销分组、不吞键，必须留在闸门之前。'''
        controller = make_controller(True)

        handled = self.press(controller, ord('z'), CONTROL_MASK)

        self.assertFalse(handled)
        self.assertEqual(controller.document.undo_closes, 1)

    def test_single_caret_return_does_not_continue_a_list(self):
        r'''Enter 常常是提交候选词的键：续行插 \\item 会让候选一选完就多一行。'''
        mc = _FakeMultiCursor(multiple=False)
        controller = make_controller(True, mc)

        handled = self.press(controller, KEYVAL['Return'])

        self.assertFalse(handled)
        self.assertEqual(controller.touched, [])

    def test_single_caret_return_still_continues_a_list_when_idle(self):
        mc = _FakeMultiCursor(multiple=False)
        controller = make_controller(False, mc)

        self.press(controller, KEYVAL['Return'])

        self.assertEqual(controller.touched, ['smart_list'])

    def test_tab_still_indents_a_selection_when_idle(self):
        mc = _FakeMultiCursor(multiple=False)
        controller = make_controller(False, mc)
        controller.document.source_buffer = SimpleNamespace(
            get_has_selection=lambda: True)

        self.assertTrue(self.press(controller, KEYVAL['Tab']))
        self.assertEqual(controller.touched, ['indent'])

        tabbing = make_controller(True, mc)
        tabbing.document.source_buffer = SimpleNamespace(
            get_has_selection=lambda: True)
        self.assertFalse(self.press(tabbing, KEYVAL['Tab']))
        self.assertEqual(tabbing.touched, [])


@unittest.skipIf(ImePreeditTracker is None,
                 'PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)
class LiveImContextTest(unittest.TestCase):
    '''真 GtkSource.View 上的接线：视图内部 IMContext 找得到、信号收得到。'''

    def setUp(self):
        if not _display_ready():
            self.skipTest('needs a GDK display')

    def test_find_im_context_and_signal_round_trip(self):
        view = GtkSource.View()
        context = find_im_context(view)
        self.assertIsNotNone(context)
        self.assertIsInstance(context, Gtk.IMContext)

        tracker = ImePreeditTracker(view)
        try:
            context.emit('preedit-start')
            self.assertTrue(tracker.is_composing)
            context.emit('preedit-end')
            self.assertFalse(tracker.is_composing)
        finally:
            tracker.shutdown()
            view.run_dispose()

    def test_search_entry_internal_im_context_is_found(self):
        r'''Gtk.SearchEntry 的 IM 控制器挂在内部 Gtk.Text 子件上，对入口本身
        observe_controllers() 看不到；find_im_context 必须下探子件树。'''
        entry = Gtk.SearchEntry()
        context = find_im_context(entry)
        self.assertIsNotNone(context)
        self.assertIsInstance(context, Gtk.IMContext)

        tracker = ImePreeditTracker(entry)
        try:
            context.emit('preedit-start')
            self.assertTrue(tracker.is_composing)
            context.emit('preedit-end')
            self.assertFalse(tracker.is_composing)
        finally:
            tracker.shutdown()
            entry.run_dispose()

    def test_spin_button_internal_im_context_is_found(self):
        r'''Gtk.SpinButton 内部同样是 Gtk.Text 子件承载 IMContext。'''
        spin = Gtk.SpinButton.new_with_range(1, 10, 1)
        context = find_im_context(spin)
        self.assertIsNotNone(context)
        self.assertIsInstance(context, Gtk.IMContext)

        tracker = ImePreeditTracker(spin)
        try:
            context.emit('preedit-start')
            self.assertTrue(tracker.is_composing)
            context.emit('preedit-end')
            self.assertFalse(tracker.is_composing)
        finally:
            tracker.shutdown()
            spin.run_dispose()


_display = None


@unittest.skipIf(ImePreeditTracker is None,
                 'PyGObject/GTK unavailable: %s' % _IMPORT_ERROR)
class PopupSearchImeGateTest(unittest.TestCase):
    '''弹层搜索框同样受 CAPTURE / IM 过滤顺序影响。'''

    def setUp(self):
        if not _display_ready():
            self.skipTest('needs a GDK display')

    def test_insert_snippet_dialog_yields_to_the_im_while_composing(self):
        from setzer.dialogs.insert_snippet.insert_snippet import InsertSnippetDialog
        dialog = InsertSnippetDialog(None)
        context = find_im_context(dialog.search_entry)
        self.assertIsNotNone(context)
        activated = []
        dialog.activate_selected = lambda: activated.append(True) or True
        try:
            context.emit('preedit-start')
            for keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter,
                           Gdk.KEY_Down, Gdk.KEY_Up):
                with self.subTest(keyval=keyval):
                    self.assertFalse(
                        dialog.on_key_pressed(None, keyval, 0, 0))
            self.assertEqual(activated, [])

            context.emit('preedit-end')
            self.assertTrue(dialog.on_key_pressed(None, Gdk.KEY_Return, 0, 0))
            self.assertEqual(activated, [True])
        finally:
            dialog.ime_preedit.shutdown()
            dialog.run_dispose()


def _display_ready():
    '''无显示环境实例化控件会 SIGSEGV（docs/dev/gtk-pitfalls.md 6.1）。'''
    global _display
    if _display is None:
        try:
            Gtk.init()
            from gi.repository import Gdk
            _display = Gdk.Display.get_default() is not None
        except Exception:
            _display = False
    return _display


if __name__ == '__main__':
    unittest.main()
