#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, see <http://www.gnu.org/licenses/>

'''「跳转到行」对话框的回调接线与取数逻辑测试。

回归现场：Ctrl+L 按了没反应。run / setup 把 self._dialog_process_response 与
self._on_insert_text 当回调传入，类里定义的是无前缀名，第一次调用即抛
AttributeError；快捷键、命令面板、右键菜单三条入口都经 win.go-to-line 汇到
dialog.run（setzer/workspace/actions/actions.py），于是一起静默失效——只有
终端有报错，UI 毫无提示。

这里用 AST 抽取对话框类并替换 Adw/Gtk（与 test_save_document_dialog 同套路，
保持 gi-free 以便无显示环境直接跑），钉住三件事：

1. 名字解析契约：类里每个被调用或被当回调/实参传入的 self.<name> 必须有定义。
   契约只查解析、不锁定命名风格，`_` 前缀与无前缀都放行，专拦重命名漏改。
2. 取数逻辑：只有范围内的整数行号才跳转，越界 / 空 / 非数字与取消都不动。
3. 响应写法：`Adw.AlertDialog` 没有 response() 方法（1.9.1 实测 AttributeError），
   而 `emit('response', id)` 虽投递响应却不会关窗——只有激活默认控件（即
   set_default_response 绑上的 Go 按钮）才与用户点击同路，既响应又关闭。

'''

import ast
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
GO_TO_LINE_SOURCE = REPO / 'setzer' / 'dialogs' / 'go_to_line' / 'go_to_line.py'
GO_TO_PAGE_SOURCE = REPO / 'setzer' / 'dialogs' / 'go_to_page' / 'go_to_page.py'


# --- 假 GTK / libadwaita ----------------------------------------------------

class _ResponseAppearance:
    SUGGESTED = 'suggested'


class _InputPurpose:
    DIGITS = 'digits'


class _FakeEntry:
    '''Gtk.Entry + Gtk.Editable 中被对话框用到的那一小片。'''

    instances = []

    def __init__(self):
        self.handlers = {}
        self.text = ''
        self.position = 0
        self.stopped = []
        self.reinserted = []
        self.selected_region = None
        self.placeholder = None
        self.input_purpose = None
        self.css_classes = set()
        _FakeEntry.instances.append(self)

    def connect(self, signal_name, handler):
        self.handlers.setdefault(signal_name, []).append(handler)

    def emit(self, signal_name, *args):
        for handler in self.handlers.get(signal_name, []):
            handler(self, *args)

    def set_input_purpose(self, purpose):
        self.input_purpose = purpose

    def set_placeholder_text(self, text):
        self.placeholder = text

    def set_hexpand(self, hexpand):
        self.hexpand = hexpand

    def set_text(self, text):
        self.text = text
        # Gtk.Editable emits 'changed' after the text is replaced.  Emitting it
        # here makes validation behave like the real widget in tests.
        if 'changed' in self.handlers:
            self.emit('changed')

    def get_text(self):
        return self.text

    def add_css_class(self, name):
        self.css_classes.add(name)

    def remove_css_class(self, name):
        self.css_classes.discard(name)

    def get_position(self):
        return self.position

    def select_region(self, start, end):
        self.selected_region = (start, end)

    def stop_emission_by_name(self, signal_name):
        self.stopped.append(signal_name)

    def insert_text(self, text, position):
        self.reinserted.append((text, position))
        self.text = self.text[:position] + text + self.text[position:]
        self.position = position + len(text)
        return True


class _FakeLabel:
    def __init__(self):
        self.text = ''
        self.visible = True
        self.css_classes = set()

    def set_xalign(self, xalign):
        self.xalign = xalign

    def set_wrap(self, wrap):
        self.wrap = wrap

    def add_css_class(self, name):
        self.css_classes.add(name)

    def set_text(self, text):
        self.text = text

    def set_visible(self, visible):
        self.visible = visible


class _FakeBox:
    def __init__(self, orientation=None, spacing=None):
        self.orientation = orientation
        self.spacing = spacing
        self.children = []

    def set_hexpand(self, hexpand):
        self.hexpand = hexpand

    def append(self, child):
        self.children.append(child)


class _FakeButton:
    def __init__(self, dialog, response_id, label):
        self.dialog = dialog
        self.response_id = response_id
        self.label = label
        self.activations = 0

    def activate(self):
        # 真实现里这就是用户点按钮：响应 + 自动关窗。
        self.activations += 1
        self.dialog._respond(self.response_id, close=True)


class _FakeAlertDialog:
    '''按 libadwaita 1.9.1 实测语义建模。

    关键差异（都验证过）：`emit('response', id)` 能让 choose 回调拿到响应，但
    **不会关窗**；只有激活响应按钮（即 set_default_response 绑上的默认控件）
    才走完整路径。Adw.AlertDialog 根本没有 response() 方法。
    '''

    instances = []

    def __init__(self, heading=None, body=None):
        self.heading = heading
        self.body = body
        self.responses = []
        self.buttons = {}
        self.appearances = {}
        self.default_response = None
        self.close_response = None
        self.extra_child = None
        self.parent = None
        self.choose_callback = None
        self.handlers = {}
        self.closed = False
        self.response_log = []
        self.response_enabled = {}
        _FakeAlertDialog.instances.append(self)

    def add_response(self, response_id, label):
        self.responses.append((response_id, label))
        self.buttons[response_id] = _FakeButton(self, response_id, label)

    def set_response_appearance(self, response_id, appearance):
        self.appearances[response_id] = appearance

    def set_response_enabled(self, response_id, enabled):
        self.response_enabled[response_id] = enabled

    def get_response_enabled(self, response_id):
        return self.response_enabled.get(response_id, True)

    def set_default_response(self, response_id):
        self.default_response = response_id

    def set_close_response(self, response_id):
        self.close_response = response_id

    def set_extra_child(self, child):
        self.extra_child = child

    def get_default_widget(self):
        return self.buttons.get(self.default_response)

    def connect(self, signal_name, handler):
        self.handlers.setdefault(signal_name, []).append(handler)

    def choose(self, parent, cancellable, callback):
        self.parent = parent
        self.choose_callback = callback

    def _respond(self, response_id, close):
        self.response_log.append(response_id)
        for handler in self.handlers.get('response', []):
            handler(self, response_id)
        if self.choose_callback is not None:
            self.choose_callback(self, response_id)
        if close:
            self.closed = True
            for handler in self.handlers.get('closed', []):
                handler(self)

    def emit(self, signal_name, *args):
        if signal_name == 'response':
            # 与真机一致：只投递响应，不关窗。
            self._respond(args[0], close=False)

    def close(self):
        self._respond(self.close_response, close=True)

    def choose_finish(self, result):
        return result


class _Adw:
    ResponseAppearance = _ResponseAppearance
    AlertDialog = _FakeAlertDialog


class _Gtk:
    InputPurpose = _InputPurpose
    Entry = _FakeEntry
    Label = _FakeLabel
    Box = _FakeBox
    Orientation = type('Orientation', (), {'VERTICAL': 'vertical'})


# --- AST 装载与名字解析契约 -------------------------------------------------

def _class_node(source, class_name):
    tree = ast.parse(source.read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return node
    raise AssertionError(f'class {class_name} not found in {source}')


def _defined_member_names(class_node):
    names = {node.name for node in class_node.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    names.update(node.attr for node in ast.walk(class_node)
                 if isinstance(node, ast.Attribute)
                 and isinstance(node.value, ast.Name)
                 and node.value.id == 'self'
                 and isinstance(node.ctx, ast.Store))
    return names


def _used_self_names(class_node):
    '''被调用的 self.<name> 方法，以及被当回调/实参传出去的 self.<name>。'''
    used = set()
    for func in (node for node in class_node.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        for call in (node for node in ast.walk(func) if isinstance(node, ast.Call)):
            arguments = list(call.args) + [kw.value for kw in call.keywords]
            if (isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == 'self'):
                arguments.append(call.func)
            for argument in arguments:
                if (isinstance(argument, ast.Attribute)
                        and isinstance(argument.value, ast.Name)
                        and argument.value.id == 'self'):
                    used.add(f'{func.name}.{argument.attr}')
    return used


def _unresolved_self_names(source, class_name):
    class_node = _class_node(source, class_name)
    defined = _defined_member_names(class_node)
    return sorted(name for name in _used_self_names(class_node)
                  if name.rsplit('.', 1)[1] not in defined)


def _load_dialog_class(source, class_name):
    node = _class_node(source, class_name)
    namespace = {
        'Adw': _Adw, 'Gtk': _Gtk, '_': lambda message: message,
        'UIZoomManager': type('UIZoomManager', (), {
            'scale_px': staticmethod(lambda value: value)})(),
    }
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(source), 'exec'), namespace)
    return namespace[class_name]


_GO_TO_LINE_DIALOG = _load_dialog_class(GO_TO_LINE_SOURCE, 'GoToLineDialog')
_GO_TO_PAGE_DIALOG = _load_dialog_class(GO_TO_PAGE_SOURCE, 'GoToPageDialog')


class DialogCallbackResolutionTest(unittest.TestCase):
    '''重命名漏改会让对话框在第一次调用时抛 AttributeError 并静默失效。'''

    def test_go_to_line_callback_names_resolve(self):
        self.assertEqual(
            _unresolved_self_names(GO_TO_LINE_SOURCE, 'GoToLineDialog'), [],
            'GoToLineDialog 引用了类中未定义的 self 成员')

    def test_go_to_page_callback_names_resolve(self):
        self.assertEqual(
            _unresolved_self_names(GO_TO_PAGE_SOURCE, 'GoToPageDialog'), [],
            'GoToPageDialog 引用了类中未定义的 self 成员')

    def test_dialogs_activate_default_widget_on_enter(self):
        # 两种写法都不许回到源码里：`view.response()` 在 libadwaita 1.9.1 上不存在
        # （AttributeError，Enter 静默失效）；`view.emit('response', ...)` 能拿到
        # 响应却不关窗。唯一与点击同路的是激活默认控件。
        for source in (GO_TO_LINE_SOURCE, GO_TO_PAGE_SOURCE):
            text = source.read_text(encoding='utf-8')
            with self.subTest(source=source.name):
                self.assertNotIn('view.response(', text)
                self.assertNotIn("view.emit('response'", text)
                self.assertIn('get_default_widget()', text)
                self.assertIn('.activate()', text)


class GoToLineDialogTest(unittest.TestCase):

    def setUp(self):
        _FakeAlertDialog.instances.clear()
        _FakeEntry.instances.clear()
        self.jumps = []
        self.dialog = _GO_TO_LINE_DIALOG(object())
        self.dialog.run(100, self.jumps.append, current_line=7)
        self.view = _FakeAlertDialog.instances[-1]
        self.entry = self.view.extra_child.children[0]
        self.error_label = self.view.extra_child.children[1]

    def test_dialog_is_wired_with_cancel_and_suggested_go(self):
        self.assertEqual(self.view.heading, 'Go to Line')
        self.assertEqual(self.view.body, 'Enter a line number (1–100)')
        self.assertEqual(
            self.view.responses, [('cancel', 'Cancel'), ('go', 'Go')])
        self.assertEqual(self.view.appearances, {'go': 'suggested'})
        self.assertEqual(self.view.default_response, 'go')
        self.assertEqual(self.view.close_response, 'cancel')
        self.assertEqual(self.entry.input_purpose, 'digits')
        self.assertEqual(self.entry.placeholder, 'Line number')
        self.assertTrue(self.view.get_response_enabled('go'))

    def test_current_line_is_prefilled_and_selected(self):
        # 预选中全部文本：直接打字换行号，直接回车跳当前行。
        self.assertEqual(self.entry.text, '7')
        self.entry.emit('realize')
        self.assertEqual(self.entry.selected_region, (0, -1))

    def test_no_current_line_skips_prefill(self):
        _FakeAlertDialog.instances.clear()
        dialog = _GO_TO_LINE_DIALOG(object())
        dialog.run(100, self.jumps.append)
        view = _FakeAlertDialog.instances[-1]
        entry = view.extra_child.children[0]

        self.assertEqual(entry.text, '')
        self.assertNotIn('realize', entry.handlers)
        self.assertFalse(view.get_response_enabled('go'))

    def test_enter_jumps_and_closes(self):
        # 真机踩过两个坑：self.view.response() 不存在（AttributeError）；
        # view.emit('response', 'go') 有响应却不关窗。必须与点按钮同路。
        self.entry.set_text('42')
        self.entry.emit('activate')

        self.assertEqual(self.jumps, [42])
        self.assertEqual(self.view.response_log, ['go'])
        self.assertTrue(self.view.closed, 'Enter 后对话框应关闭')

    def test_surrounding_whitespace_is_stripped(self):
        self.entry.set_text(' 42 ')
        self.entry.emit('activate')

        self.assertEqual(self.jumps, [42])

    def test_out_of_range_and_unusable_inputs_do_not_jump(self):
        for text in ('0', '101', '', 'abc'):
            with self.subTest(text=text):
                self.jumps.clear()
                self.entry.set_text(text)
                self.view.emit('response', 'go')

                self.assertEqual(self.jumps, [])
                self.assertFalse(self.view.get_response_enabled('go'))
                if text:
                    self.assertTrue(self.error_label.visible)
                    self.assertEqual(
                        self.error_label.text,
                        'Enter a line number between 1 and 100')
                else:
                    self.assertFalse(self.error_label.visible)

    def test_cancel_does_not_jump(self):
        self.entry.set_text('42')
        self.view.emit('response', 'cancel')

        self.assertEqual(self.jumps, [])

    def test_non_digits_are_filtered_out_on_insert(self):
        # 混合粘贴：拦下默认插入，只把数字部分重插回光标处。
        self.entry.set_text('')
        self.entry.emit('insert-text', '12a', 3, 0)

        self.assertEqual(self.entry.stopped, ['insert-text'])
        self.assertEqual(self.entry.reinserted, [('12', 0)])
        self.assertEqual(self.entry.text, '12')

    def test_digit_insert_passes_through_untouched(self):
        # 纯数字（含全选后直接打新行号）必须放行给默认处理器，才能顶掉预选中的旧数字。
        self.entry.emit('insert-text', '12', 2, 0)

        self.assertEqual(self.entry.stopped, [])
        self.assertEqual(self.entry.reinserted, [])


class GoToPageDialogTest(unittest.TestCase):
    '''预览面板的姊妹对话框：同一条 activate / 响应链路，防止只修一处。'''

    def setUp(self):
        _FakeAlertDialog.instances.clear()
        _FakeEntry.instances.clear()
        self.jumps = []
        self.dialog = _GO_TO_PAGE_DIALOG(object())
        self.dialog.run(12, self.jumps.append)
        self.view = _FakeAlertDialog.instances[-1]
        self.entry = self.view.extra_child.children[0]
        self.error_label = self.view.extra_child.children[1]

    def test_enter_jumps_to_page(self):
        self.entry.set_text('3')
        self.entry.emit('activate')

        self.assertEqual(self.jumps, [3])
        self.assertTrue(self.view.closed, 'Enter 后对话框应关闭')

    def test_activate_without_default_widget_is_inert(self):
        # 没设 default-response 时 get_default_widget() 返回 None，不该炸。
        self.view.default_response = None
        self.entry.set_text('3')
        self.entry.emit('activate')

        self.assertEqual(self.jumps, [])

    def test_out_of_range_page_does_not_jump(self):
        self.entry.set_text('13')
        self.view.emit('response', 'go')

        self.assertEqual(self.jumps, [])
        self.assertFalse(self.view.get_response_enabled('go'))
        self.assertTrue(self.error_label.visible)
        self.assertEqual(
            self.error_label.text,
            'Enter a page number between 1 and 12')

    def test_go_is_disabled_until_a_valid_page_is_typed(self):
        # 空输入：Go 按钮不可用，但不报错（用户还没输完）。
        self.assertFalse(self.view.get_response_enabled('go'))
        self.assertFalse(self.error_label.visible)

        self.entry.set_text('13')
        self.assertFalse(self.view.get_response_enabled('go'))
        self.assertTrue(self.error_label.visible)

        self.entry.set_text('3')
        self.assertTrue(self.view.get_response_enabled('go'))
        self.assertFalse(self.error_label.visible)

    def test_empty_input_does_not_jump(self):
        self.entry.set_text('')
        self.view.emit('response', 'go')

        self.assertEqual(self.jumps, [])
        self.assertFalse(self.view.get_response_enabled('go'))
        self.assertFalse(self.error_label.visible)

    def test_non_numeric_input_does_not_jump(self):
        self.entry.set_text('abc')
        self.view.emit('response', 'go')

        self.assertEqual(self.jumps, [])
        self.assertFalse(self.view.get_response_enabled('go'))
        self.assertTrue(self.error_label.visible)


if __name__ == '__main__':
    unittest.main()
