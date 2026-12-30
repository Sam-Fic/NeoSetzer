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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''Track tabstops and mirrored fields for one inserted snippet.'''

from gi.repository import GLib

from setzer.snippets.placeholders import ParsedSnippet


class SnippetSession(object):
    '''Navigate placeholder stops and mirror repeated tabstop numbers.

    The session only touches text after the snippet was inserted.  A pending
    mirror is flushed before moving to another stop, so fast typists do not
    leave a half-updated ``\\begin{env} ... \\end{env}`` pair behind.
    '''

    def __init__(self, document, parsed: ParsedSnippet, start_offset: int,
                 activate: bool = True):
        '''``activate=False`` leaves the cursor where the caller puts it.

        The ``\\begin{`` autoclose inserts ``{}`` plus the body placeholder and
        then moves the cursor back inside the braces to type the environment
        name.  Activating the first stop would drag it to the body; with no
        active stop the first Tab still walks to that body and the next one
        leaves the ``\\end``.
        '''

        self.document = document
        self.buffer = document.source_buffer
        self._completed = False
        self._updating = False
        self._idle_id = None
        self._handlers = []
        self._marks = []
        self._groups = {}
        self._active_number = None
        self._active_index = 0

        self._install_marks(parsed, start_offset)

        self._handlers = [
            self.buffer.connect('changed', self._on_changed),
            self.buffer.connect('notify::cursor-position', self._on_cursor_position),
            self.buffer.connect('undo', self._on_undo_redo),
            self.buffer.connect('redo', self._on_undo_redo),
        ]
        if activate:
            self._activate(self._stop_numbers[0])

    def _install_marks(self, parsed, start_offset):
        self._boundary_start = self._create_mark(start_offset, True)
        self._boundary_end = self._create_mark(start_offset + len(parsed.text), False)

        for occurrence in parsed.occurrences:
            start = self._create_mark(start_offset + occurrence.start, True)
            end = self._create_mark(start_offset + occurrence.end, False)
            self._groups.setdefault(occurrence.number, []).append((start, end))
        if 0 not in self._groups:
            final = self._create_mark(start_offset + len(parsed.text), True)
            self._groups[0] = [(final, final)]

        self._stop_numbers = sorted(
            number for number in self._groups if number > 0) + [0]

    def has_mirrors(self):
        '''Whether any tabstop number is shared by multiple occurrences.'''
        return any(len(group) > 1 for group in self._groups.values())

    def sync_tabstops(self, parsed: ParsedSnippet, start_offset: int):
        '''Rebuild tabstop marks after editing outside the cursor's region.

        ``\\begin{`` autoclose adds or removes empty ``{}`` groups after the
        environment name while the cursor is still inside the name braces. The
        buffer text already matches ``parsed``; this swaps the marks in place
        without touching the cursor or restarting the session. Mark creation
        is skipped entirely when every stop is already at the expected offset.
        '''
        if self._completed or self._stops_match(parsed, start_offset):
            return
        self._flush_pending_mirror()
        for mark in self._marks:
            try:
                self.buffer.delete_mark(mark)
            except (AttributeError, TypeError):
                pass
        self._marks = []
        self._groups = {}
        self._install_marks(parsed, start_offset)
        if (self._active_number not in self._stop_numbers or
                self._active_index >= len(self._groups.get(
                    self._active_number, []))):
            self._active_number = None
            self._active_index = 0

    def _stops_match(self, parsed, start_offset):
        boundary_start = self._mark_iter(self._boundary_start)
        boundary_end = self._mark_iter(self._boundary_end)
        end_offset = start_offset + len(parsed.text)
        if (boundary_start is None or boundary_end is None or
                boundary_start.get_offset() != start_offset or
                boundary_end.get_offset() != end_offset):
            return False

        expected = {}
        for occurrence in parsed.occurrences:
            expected.setdefault(occurrence.number, []).append(
                (start_offset + occurrence.start,
                 start_offset + occurrence.end))
        if 0 not in expected:
            expected[0] = [(end_offset, end_offset)]

        if set(expected) != set(self._groups):
            return False
        for number, positions in expected.items():
            group = self._groups[number]
            if len(group) != len(positions):
                return False
            for marks, want in zip(group, positions):
                start_mark, end_mark = marks
                start_offset_want, end_offset_want = want
                start = self._mark_iter(start_mark)
                end = self._mark_iter(end_mark)
                if (start is None or end is None or
                        start.get_offset() != start_offset_want or
                        end.get_offset() != end_offset_want):
                    return False
        return True

    def _create_mark(self, offset, left_gravity):
        mark = self.buffer.create_mark(
            None, self.buffer.get_iter_at_offset(max(0, offset)), left_gravity)
        self._marks.append(mark)
        return mark

    def _mark_iter(self, mark):
        if mark.get_deleted():
            return None
        return self.buffer.get_iter_at_mark(mark)

    def _occurrence(self, number, index):
        group = self._groups.get(number)
        if not group or index >= len(group):
            return None
        return group[index]

    def _active_occurrence(self):
        return self._occurrence(self._active_number, self._active_index)

    def _activate(self, number):
        '''Move to the first occurrence of ``number``.

        Returns False when that stop no longer exists — its marks were deleted
        or removed from the buffer.  A caller must not consume the key in that
        case: swallowing Tab while the cursor stays put looks like a dead
        editor and leaves the user pressing it again.
        '''
        self._flush_pending_mirror()
        occurrence = self._occurrence(number, 0)
        if occurrence is None:
            return False
        start = self._mark_iter(occurrence[0])
        end = self._mark_iter(occurrence[1])
        if start is None or end is None:
            return False
        self._active_number = number
        self._active_index = 0
        if start.equal(end):
            self.buffer.place_cursor(start)
        else:
            self.buffer.select_range(start, end)
        self.document.scroll_cursor_onscreen()
        return True

    def _advance(self, numbers):
        for number in numbers:
            if self._activate(number):
                if number == 0:
                    self.finish()
                return True
        return False

    def next_stop(self):
        '''Move forward; return False when the session has just finished.'''
        if self._completed:
            return False
        if self._active_number is None:
            if self._advance(self._stop_numbers):
                return True
            self.finish()
            return False
        index = self._stop_numbers.index(self._active_number)
        if self._advance(self._stop_numbers[index + 1:]):
            return True
        self.finish()
        return False

    def previous_stop(self):
        '''Move backward; return False when already at the first stop.'''
        if self._completed or self._active_number is None:
            return False
        index = self._stop_numbers.index(self._active_number)
        if self._advance(reversed(self._stop_numbers[:index])):
            return True
        return False

    def progress(self):
        '''``(index, total)`` of the active stop, or None when there is none.

        ``total`` counts stop *numbers*, not occurrences: a mirrored stop
        (``$1`` twice, or ``\\begin{env}`` paired with ``\\end{env}``) is one
        step of the sequence.  The implicit final stop (number 0, "leave the
        snippet") is not counted — activating it ends the session, so it can
        never be the reported position.

        The status bar shows this instead of a visible placeholder glyph: the
        stops are zero-width in the buffer, so "how many are left" is the only
        piece of state the caret cannot express.
        '''
        if self._completed or self._active_number is None:
            return None
        stops = [number for number in self._stop_numbers if number > 0]
        if self._active_number not in stops:
            return None
        return (stops.index(self._active_number) + 1, len(stops))

    def finish(self):
        if self._completed:
            return
        self._completed = True
        if self._idle_id is not None:
            GLib.Source.remove(self._idle_id)
            self._idle_id = None
        for handler in self._handlers:
            self.buffer.disconnect(handler)
        self._handlers = []
        for mark in self._marks:
            try:
                self.buffer.delete_mark(mark)
            except (AttributeError, TypeError):
                pass
        self._marks = []
        self._groups = {}
        if getattr(self.document, 'snippet_session', None) is self:
            self.document.snippet_session = None

    def _on_changed(self, buffer):
        if self._completed or self._updating:
            return
        if self._idle_id is None:
            self._idle_id = GLib.idle_add(self._mirror)

    def _on_cursor_position(self, buffer, pspec):
        if self._completed or self._updating:
            return
        if not self._cursor_inside():
            self._flush_pending_mirror()
            self.finish()
            return
        self._adopt_cursor_occurrence()

    def _on_undo_redo(self, buffer):
        self.finish()

    def _cursor_inside(self):
        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        return self.covers(cursor.get_offset())

    def covers(self, offset):
        '''Whether ``offset`` lies inside the range this session was inserted at.

        Ownership checks (``\\begin{}`` tail detection) used to ask only "is a
        session alive?".  That is nearly equivalent in practice — moving the
        cursor out of the range ends the session — but it couples two unrelated
        lifetimes: a session started by an insert elsewhere would vouch for a
        hand-written tail.  Asking the range directly says what is meant.
        '''
        start = self._mark_iter(self._boundary_start)
        end = self._mark_iter(self._boundary_end)
        if start is None or end is None:
            return False
        return start.get_offset() <= offset <= end.get_offset()

    def _adopt_cursor_occurrence(self):
        cursor_offset = self.buffer.get_iter_at_mark(
            self.buffer.get_insert()).get_offset()
        ordered = []
        if self._active_number in self._groups:
            ordered.append((self._active_number, self._groups[self._active_number]))
        ordered.extend(
            (number, group) for number, group in self._groups.items()
            if number != self._active_number)
        for number, group in ordered:
            for index, (start_mark, end_mark) in enumerate(group):
                start = self._mark_iter(start_mark)
                end = self._mark_iter(end_mark)
                if start is not None and end is not None and \
                        start.get_offset() <= cursor_offset <= end.get_offset():
                    if (number, index) != (self._active_number, self._active_index):
                        self._flush_pending_mirror()
                        self._active_number = number
                        self._active_index = index
                    return

    def _flush_pending_mirror(self):
        if self._idle_id is None:
            return
        GLib.Source.remove(self._idle_id)
        self._idle_id = None
        self._mirror()

    def _mirror(self):
        self._idle_id = None
        if self._completed or self._updating or not self._active_number:
            return False
        occurrence = self._active_occurrence()
        if occurrence is None:
            return False
        active_start = self._mark_iter(occurrence[0])
        active_end = self._mark_iter(occurrence[1])
        if active_start is None or active_end is None:
            return False
        if active_start.get_offset() > active_end.get_offset():
            return False
        text = self.buffer.get_text(active_start, active_end, False)
        group = self._groups.get(self._active_number, [])
        self._updating = True
        try:
            for index, (start_mark, end_mark) in enumerate(group):
                if index == self._active_index:
                    continue
                start = self._mark_iter(start_mark)
                end = self._mark_iter(end_mark)
                if start is None or end is None:
                    continue
                if start.get_offset() > end.get_offset():
                    continue
                if self.buffer.get_text(start, end, False) == text:
                    continue
                self.buffer.delete(start, end)
                start = self._mark_iter(start_mark)
                if start is not None:
                    self.buffer.insert(start, text)
        finally:
            self._updating = False
        return False


def session_covers(document, offset):
    '''Whether ``document``'s live session was inserted over ``offset``.

    Ownership checks (``\\begin{}`` tail detection) ask "is this range ours?",
    not "is any session alive?".  A session started by an insert elsewhere in
    the buffer would otherwise vouch for a hand-written tail; that the cursor
    leaving the range ends such a session is a separate rule, not evidence.
    A stub without range information keeps the old "a session exists" answer so
    small test doubles need not grow a range.
    '''
    session = getattr(document, 'snippet_session', None)
    if session is None:
        return False
    covers = getattr(session, 'covers', None)
    if covers is None:
        return True
    return covers(offset)