#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
'''Joining or leaving a shared session right after an edit.

Edits are grouped for undo, and a timer closes the group 500 ms after the last
one. A session turns undo off and on again, which empties the undo history. If
the group is still open then, closing it crashes GTK. Each case runs in its own
process, so that a crash is a failed test and not the end of the test run.
'''

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SETUP = '''
import builtins
from types import SimpleNamespace
builtins._ = lambda text: text
builtins.ngettext = lambda one, many, count: one if count == 1 else many
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GtkSource', '5')
from gi.repository import GLib, Gtk
from setzer.collab.session import CollabSession
from setzer.document.document import Document

document = Document.__new__(Document)
buffer = document.source_buffer = Gtk.TextBuffer()
buffer.set_text('text')
document._is_shutdown = document._loading_from_disk = False
document._undo_group_depth = document._action_group_nesting = 0
document._undo_timeout_id = None
document._reconcile_save_point = lambda: None
document.update_save_date = document.capture_disk_signature = lambda: None
buffer.connect('insert-text', lambda *args: document._ensure_undo_group())
buffer.connect('delete-range', lambda *args: document._ensure_undo_group())

binding = SimpleNamespace(
    document=document, channel=None, handlers=[], rel_path='main.tex',
    undo_was_enabled=None, baseline_timeout=None, cursor_timeout=None)
session = SimpleNamespace(
    _ai_sync=None, bindings={}, bridge=None,
    _on_buffer_changed=lambda *args: None,
    _on_cursor_signal=lambda *args: None,
    _clear_comment_highlight_for_buffer=lambda buffer: None)

def type_text(text):
    buffer.insert(buffer.get_end_iter(), text)

def remote_edit(text):
    end = buffer.get_char_count()
    CollabSession._apply_edits_to_buffer(
        session, binding, [{'from': end, 'to': end, 'text': text}])

def join():
    CollabSession._enable_managed_doc(session, binding)

def leave():
    CollabSession._unbind_document(session, binding)

def pause():
    loop = GLib.MainLoop()
    GLib.timeout_add(700, loop.quit)
    loop.run()

def content():
    return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
'''


class CollabUndoGroupsTest(unittest.TestCase):

    def run_case(self, code):
        result = subprocess.run(
            [sys.executable, '-c', SETUP + code + "\nprint('finished')"],
            cwd=ROOT, env={**os.environ, 'PYTHONPATH': ROOT},
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn('finished', result.stdout)

    def test_leave_right_after_typing(self):
        self.run_case("join(); type_text(' mine'); leave(); pause()")

    def test_leave_right_after_an_edit_from_someone_else(self):
        self.run_case("join(); remote_edit(' theirs'); leave(); pause()")

    def test_join_and_leave_right_after_typing(self):
        self.run_case("type_text(' mine'); join(); leave(); pause()")

    def test_undo_works_again_after_the_session(self):
        self.run_case('''
type_text(' before'); join(); type_text(' during'); leave(); pause()
assert buffer.get_enable_undo() and not buffer.get_can_undo()
type_text(' after'); pause()
assert buffer.get_can_undo()
document._in_undo = True
buffer.undo()
assert content() == 'text before during', content()
''')


if __name__ == '__main__':
    unittest.main()
