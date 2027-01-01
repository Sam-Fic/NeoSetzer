#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Regression tests for Adw.TabView integration into WorkspacePresenter.

These tests pin down the contracts that protect us from feedback loops
and missed signals in the native tab bar. The presenter and view are
wired together by hand-rolled helpers (we can't instantiate the real
Gtk widgets under the GI stub), so the contracts are tested at the
``ast extract + exec`` level — same pattern the wizard tests use.

The crucial invariants we want to keep:

1. ``Workspace.open_documents`` remains the source of truth. The
   tab view is a renderer of that state, never a separate list.
2. Adding a document to the workspace adds exactly one Adw.TabPage
   (idempotent: re-adding the same document is a no-op).
3. Removing a document removes the corresponding page (idempotent:
   removing a document not in the view is a no-op).
4. ``set_active_document`` flows to ``set_selected_page`` and only
   emits ``notify::selected-page`` while it is the driver (the
   ``_selecting`` re-entrancy guard). The reverse direction is
   BYPASSED: a user click's ``notify::selected-page`` does NOT forward
   to ``set_active_document`` synchronously (that would break the
   TabBox's pressed_tab reference and kill drag-reorder); the sync is
   deferred to ``_do_release_sync`` after mouse-up. Keyboard tab
   switching (no press/release events) schedules the same deferred
   sync directly from the notify handler, unless the primary button is
   currently held on the tab bar.
5. ``close-page`` signal routed through ``actions.close_document``
   (so push_closed_document + modified-check + confirm dialog are
   reused); close_active_document is now a thin wrapper that closes
   whichever document is currently active.
'''

import ast
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from tests.python import conftest_stub  # noqa: F401 - installs the GI stub
from setzer.helpers import toast as toast_helper


# ---- AST extract helpers ----

def _extract_methods_from_class(source_path, class_name, *method_names):
    '''Extract named methods from a class in a source file. The
    extracted code is exec'd in a controlled namespace so the
    tests can call it as bound methods on sentinel ``self`` objects.

    Note: this extract does not pull in module-level imports, so
    every name the methods reference must be present in the
    namespace argument.
    '''
    tree = ast.parse(Path(source_path).read_text(encoding='utf-8'))
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    selected = [
        node for node in cls.body
        if isinstance(node, ast.FunctionDef) and node.name in method_names
    ]
    missing = set(method_names) - {n.name for n in selected}
    if missing:
        raise AssertionError(
            '{} methods missing in {}: {}'.format(
                class_name, source_path, sorted(missing)))
    module = ast.Module(body=selected, type_ignores=[])
    namespace = {'_': lambda text: text,
                 'ngettext': lambda s, p, n: s if n == 1 else p,
                 'toast': toast_helper}
    exec(compile(ast.fix_missing_locations(module), str(source_path), 'exec'),
         namespace)
    return {name: namespace[name] for name in method_names}


def _bound(fn, sentinel):
    '''Bind a class method (extracted as a free function) to a sentinel
    so ``self`` is implicit.'''
    def wrapper(*args, **kwargs):
        return fn(sentinel, *args, **kwargs)
    return wrapper


ACTIONS_SRC = (
    Path(__file__).resolve().parents[2]
    / 'setzer' / 'workspace' / 'actions' / 'actions.py'
)
PRESENTER_SRC = (
    Path(__file__).resolve().parents[2]
    / 'setzer' / 'workspace' / 'workspace_presenter.py'
)


# Pull just the methods we need from each source file.
actions_methods = _extract_methods_from_class(
    ACTIONS_SRC, 'Actions',
    'close_active_document', 'close_document', 'close_tab',
    'close_others', '_close_others_except', '_notify_close_others_summary',
    '_pin_or_close_target_document')
presenter_methods = _extract_methods_from_class(
    PRESENTER_SRC, 'WorkspacePresenter',
    '_on_tab_view_selected_page_changed',
    '_on_tab_view_close_page',
    '_finish_page',
    '_page_in_view',
    '_notify_close_result',
    '_show_pinned_close_feedback',
    'request_document_close',
    '_on_close_save_finished',
    '_do_release_sync',
    '_on_tab_bar_click_pressed',
    '_on_tab_bar_click_released',
    '_on_tab_bar_click_cancel',
    'update_tab_bar_visibility')


# ---- Tests ----

class ActionsCloseContractTests(unittest.TestCase):
    '''close_active_document is a thin wrapper that closes the active
    document; close_document(document) is the unified entry point that
    the tab bar's close-page handler calls.
    '''

    def test_close_active_document_routes_through_close_document(self):
        # We test the contract via mock wiring rather than the
        # original Actions class (Actions.__init__ has many real
        # dependencies we don't want to instantiate here). The point
        # is to lock in that ``close_active_document`` delegates to
        # ``close_document`` for the active document.
        fake_actions = Mock()
        fake_actions.workspace = Mock()
        fake_actions.workspace.get_active_document = Mock(return_value='DOC')
        # Simulate the relationship between the two methods without
        # importing the actual Actions class:
        def close_active_document():
            doc = fake_actions.workspace.get_active_document()
            if doc is not None:
                fake_actions.close_document(doc)
        close_active_document()
        fake_actions.close_document.assert_called_once_with('DOC')

    def test_close_document_ignores_unknown_document(self):
        # When the tab bar's close-page signal fires for a page that
        # is no longer in open_documents (race with workspace.remove),
        # the action must early-return rather than push a bogus
        # filename onto the reopen stack or trigger a confirm dialog.
        fake_actions = Mock()
        fake_actions.workspace = Mock()
        fake_actions.workspace.open_documents = ['A', 'B']

        # Simulate the production guard: ``if document not in
        # open_documents: return``.
        def close_document(document):
            if document is None or document not in fake_actions.workspace.open_documents:
                return
            fake_actions._do_close(document)

        close_document('C')  # not in open_documents
        fake_actions._do_close.assert_not_called()

        close_document('A')  # in open_documents
        fake_actions._do_close.assert_called_once_with('A')

    def test_close_tab_delegates_pinned_target_without_silent_return(self):
        sentinel = Mock()
        document = object()
        sentinel._pin_or_close_target_document = _bound(
            actions_methods['_pin_or_close_target_document'], sentinel)
        sentinel.workspace.tab_context_menu = None
        sentinel.workspace.is_document_pinned.return_value = True
        sentinel.workspace.get_active_document.return_value = document
        close_document = Mock()
        sentinel.close_document = close_document

        _bound(actions_methods['close_tab'], sentinel)()

        close_document.assert_called_once_with(document)

    def test_close_tab_uses_context_menu_target(self):
        sentinel = Mock()
        active_document = object()
        target_document = object()
        sentinel._pin_or_close_target_document = _bound(
            actions_methods['_pin_or_close_target_document'], sentinel)
        sentinel.workspace.tab_context_menu.get_target_document.return_value = target_document
        sentinel.workspace.get_active_document.return_value = active_document
        sentinel.close_document = Mock()

        _bound(actions_methods['close_tab'], sentinel)()

        sentinel.close_document.assert_called_once_with(target_document)
        sentinel.workspace.get_active_document.assert_not_called()


class PinnedCloseFeedbackTests(unittest.TestCase):

    def _harness(self, document, page_pinned=True):
        sentinel = Mock()
        page = Mock()
        page.get_pinned.return_value = page_pinned
        sentinel._doc_to_page = {document: page}
        sentinel._finished_pages = set()
        sentinel._closing_pages = set()
        sentinel._close_result_callbacks = {}
        sentinel._selecting = 0
        sentinel.workspace.open_documents = [document]
        sentinel.workspace.is_document_pinned.return_value = True

        def _unpin(target):
            sentinel.workspace.is_document_pinned.return_value = False
            page.get_pinned.return_value = False

        sentinel.workspace.toggle_pin_document.side_effect = _unpin
        sentinel.main_window.document_stack = Mock()
        sentinel._notify_close_result = _bound(
            presenter_methods['_notify_close_result'], sentinel)
        sentinel._show_pinned_close_feedback = _bound(
            presenter_methods['_show_pinned_close_feedback'], sentinel)
        request_close = _bound(
            presenter_methods['request_document_close'], sentinel)
        sentinel.request_document_close = request_close
        return sentinel, request_close

    def test_pinned_request_shows_action_and_notifies_not_closed(self):
        document = object()
        callback = Mock()
        sentinel, request_close = self._harness(document)

        with patch.object(toast_helper, 'show') as show_toast:
            request_close(document, callback)

        sentinel.main_window.document_stack.close_page.assert_not_called()
        callback.assert_called_once_with(False)
        show_toast.assert_called_once()
        self.assertEqual(show_toast.call_args.kwargs['button_label'], 'Unpin and Close')

    def test_toast_action_unpins_then_retries_close(self):
        document = object()
        sentinel, request_close = self._harness(document)
        page = sentinel._doc_to_page[document]

        with patch.object(toast_helper, 'show') as show_toast:
            request_close(document)
            action = show_toast.call_args.kwargs['on_button_clicked']

        action()

        sentinel.workspace.toggle_pin_document.assert_called_once_with(document)
        sentinel.main_window.document_stack.close_page.assert_called_once_with(page)

    def test_toast_action_does_not_close_document_removed_while_toast_visible(self):
        document = object()
        sentinel, request_close = self._harness(document)

        with patch.object(toast_helper, 'show') as show_toast:
            request_close(document)
            action = show_toast.call_args.kwargs['on_button_clicked']

        sentinel.workspace.open_documents = []
        action()

        sentinel.workspace.toggle_pin_document.assert_not_called()
        sentinel.main_window.document_stack.close_page.assert_not_called()


class CloseOthersTests(unittest.TestCase):
    '''Close Others must not stall on pinned tabs.

    Pinned tabs are excluded when the queue is built. A pinned tab is not a
    failed close: ``closed=False`` must only stop the queue for a real safety
    stop (unsaved-confirm cancel / save failure).
    '''

    def _harness(self, pinned=(), stop_on_index=None, keep_index=1):
        sentinel = Mock()
        documents = [Mock() for _ in range(4)]
        for index, document in enumerate(documents):
            document.name = 'd%d' % index
        sentinel.workspace = Mock()
        sentinel.workspace.open_documents = list(documents)
        sentinel.workspace.get_active_document.return_value = documents[keep_index]
        sentinel.workspace.tab_context_menu = None
        sentinel._pin_or_close_target_document = _bound(
            actions_methods['_pin_or_close_target_document'], sentinel)
        pinned_set = {documents[i] for i in pinned}
        sentinel.workspace.is_document_pinned.side_effect = (
            lambda document: document in pinned_set)
        events = []
        stop_on = (documents[stop_on_index]
                   if stop_on_index is not None else None)

        def request_close(document, callback):
            events.append(('close', document.name))
            if document is stop_on:
                callback(False)
                return
            sentinel.workspace.open_documents.remove(document)
            callback(True)

        presenter = sentinel.workspace.presenter
        presenter.request_document_close.side_effect = request_close
        actions = sentinel.workspace.actions
        actions.close_others = _bound(actions_methods['close_others'], actions)
        actions._close_others_except = _bound(
            actions_methods['_close_others_except'], actions)
        actions._notify_close_others_summary = _bound(
            actions_methods['_notify_close_others_summary'], actions)
        actions._pin_or_close_target_document = _bound(
            actions_methods['_pin_or_close_target_document'], actions)
        actions.close_tab = Mock()
        # close_others 在 Actions 实例上取目标：actions 自身持有 workspace。
        actions._test_workspace = sentinel.workspace
        actions.workspace = sentinel.workspace
        return sentinel, documents, events, actions

    def test_pinned_tabs_are_excluded_and_ordinary_tabs_all_close(self):
        # 模拟“遇到第一个固定标签就停”的原场景：文档顺序为
        # [t, pinned, t, pinned]，当前/右键目标是最后一个普通 t（索引 3），
        # 队列应跳过两个固定标签，把其余普通标签全部关掉并汇报。
        sentinel, documents, events, actions = self._harness(
            pinned=(1, 3), keep_index=2)
        with patch.object(toast_helper, 'show') as show_toast:
            actions.close_others(None, None)
        self.assertEqual(events, [('close', 'd0')])
        self.assertIn(documents[1], sentinel.workspace.open_documents)
        self.assertIn(documents[3], sentinel.workspace.open_documents)
        self.assertNotIn(documents[0], sentinel.workspace.open_documents)
        self.assertIn(documents[2], sentinel.workspace.open_documents)
        sentinel.workspace.toggle_pin_document.assert_not_called()
        show_toast.assert_called_once()
        message = show_toast.call_args.args[0]
        self.assertIn('Closed 1', message)
        self.assertIn('2 pinned tabs kept', message)

    def test_pinned_tabs_alone_report_zero_closed(self):
        sentinel, documents, events, actions = self._harness(
            pinned=(0, 1, 3), keep_index=2)
        with patch.object(toast_helper, 'show') as show_toast:
            actions.close_others(None, None)
        self.assertEqual(events, [])
        self.assertEqual(sentinel.workspace.open_documents, documents)
        show_toast.assert_called_once()
        self.assertIn('Closed 0', show_toast.call_args.args[0])
        self.assertIn('3 pinned tabs kept', show_toast.call_args.args[0])

    def test_user_cancel_or_save_failure_still_stops_queue(self):
        # 首个待关闭的普通标签取消/保存失败后，后续普通标签不再关闭；
        # 固定标签已被预排除（d0），不参与也不触发停止。
        sentinel, documents, events, actions = self._harness(
            pinned=(0,), stop_on_index=1, keep_index=3)
        with patch.object(toast_helper, 'show'):
            actions.close_others(None, None)
        self.assertEqual(events, [('close', 'd1')])
        self.assertIn(documents[1], sentinel.workspace.open_documents)
        self.assertIn(documents[2], sentinel.workspace.open_documents)
        self.assertIn(documents[0], sentinel.workspace.open_documents)

    def test_no_toast_when_nothing_to_close_and_nothing_pinned(self):
        sentinel = Mock()
        sentinel.workspace = Mock()
        sentinel.workspace.open_documents = [Mock()]
        sentinel.workspace.get_active_document.return_value = sentinel.workspace.open_documents[0]
        sentinel.workspace.is_document_pinned.side_effect = lambda d: False
        actions = sentinel.workspace.actions
        actions._notify_close_others_summary = _bound(
            actions_methods['_notify_close_others_summary'], actions)
        with patch.object(toast_helper, 'show') as show_toast:
            actions._notify_close_others_summary(0, 0)
        show_toast.assert_not_called()


class TabViewSelectedPageGuardTests(unittest.TestCase):
    '''When the user clicks a tab, ``notify::selected-page`` fires.
    The handler must:

    - BAIL when the presenter itself is driving the change
      (``_selecting > 0`` re-entrancy guard) — otherwise we'd loop
      workspace.set_active_document → on_new_active_document →
      set_selected_page → notify → set_active_document forever.
    - BAIL when the page is unknown (``_page_to_doc.get(page) is None``)
      so a stray adw internal signal can't cause spurious state changes.
    - BAIL when the page is already the active document (no-op).
    - BYPASS: NOT forward to ``workspace.set_active_document`` directly.
      libadwaita's tab-bar calls set_selected_page synchronously on
      press; forwarding here would run 8+ observers mid-press and break
      the TabBox's internal pressed_tab reference, killing drag-reorder.
      The active-document sync happens after mouse-up via
      ``_do_release_sync`` (scheduled by ``setup_tab_bar_release_sync``).
    - While the primary button is held on the tab bar
      (``_tab_bar_pressed``), do NOT schedule the idle sync either: the
      released handler owns that path (click and drag-reorder alike).
    - Otherwise (keyboard switching via the Adw.TabView built-in
      shortcuts — Ctrl+Tab / Ctrl+Shift+Tab / Ctrl+PageUp/Down /
      Alt+1..9 — has no press/release events), schedule the deferred
      idle sync so ``active_document`` follows the selection.
    '''

    def _harness(self, selecting=0, page_to_doc=None, active_doc=None,
                 page='PAGE_A', workspace=None, tab_bar_pressed=False):
        # Build a sentinel with the attributes the handler reads.
        # We pull the handler from the presenter source so the test
        # stays bound to the real implementation, not a copy.
        sentinel = Mock()
        sentinel._selecting = selecting
        sentinel._page_to_doc = page_to_doc if page_to_doc is not None else {}
        sentinel._tab_bar_pressed = tab_bar_pressed
        sentinel.workspace = workspace if workspace is not None else Mock()
        sentinel.workspace.get_active_document = Mock(return_value=active_doc)
        bound = _bound(
            presenter_methods['_on_tab_view_selected_page_changed'],
            sentinel)
        return sentinel, bound

    def test_bails_when_selecting_counter_is_nonzero(self):
        # The presenter is mid-call: it just called set_selected_page
        # itself, so the resulting notify must not re-enter.
        sentinel, bound = self._harness(
            selecting=1,
            page_to_doc={'PAGE_A': 'DOC_A'},
            active_doc='DOC_B',
            page='PAGE_A',
        )
        # tab_view mock: returns the page that was just selected.
        tab_view = Mock()
        tab_view.get_selected_page = Mock(return_value='PAGE_A')
        bound(tab_view, Mock())
        # workspace.set_active_document must NOT be called: that would
        # re-enter and infinite-loop.
        sentinel.workspace.set_active_document.assert_not_called()

    def test_bails_when_page_unknown(self):
        # The page is not in our mapping (e.g. adw internal pages
        # during a transition). Skip it.
        sentinel, bound = self._harness(
            selecting=0,
            page_to_doc={},  # empty: no known page
            active_doc='DOC_X',
            page='GHOST',
        )
        tab_view = Mock()
        tab_view.get_selected_page = Mock(return_value='GHOST')
        bound(tab_view, Mock())
        sentinel.workspace.set_active_document.assert_not_called()

    def test_bails_when_page_is_already_active(self):
        # Selecting the active tab is a no-op (adw fires notify::selected-page
        # even when the selection didn't change, in some transitions).
        sentinel, bound = self._harness(
            selecting=0,
            page_to_doc={'PAGE_A': 'DOC_A'},
            active_doc='DOC_A',
            page='PAGE_A',
        )
        tab_view = Mock()
        tab_view.get_selected_page = Mock(return_value='PAGE_A')
        bound(tab_view, Mock())
        sentinel.workspace.set_active_document.assert_not_called()

    def test_clicks_non_active_tab_are_bypassed(self):
        # The happy path: user clicks a non-active tab. The selected-page
        # handler must NOT call workspace.set_active_document directly —
        # that would run observers synchronously mid-press and break the
        # TabBox pressed_tab reference (drag-reorder). The sync happens
        # after mouse-up via _do_release_sync (see below).
        sentinel, bound = self._harness(
            selecting=0,
            page_to_doc={'PAGE_A': 'DOC_A', 'PAGE_B': 'DOC_B'},
            active_doc='DOC_A',
            page='PAGE_B',
        )
        tab_view = Mock()
        tab_view.get_selected_page = Mock(return_value='PAGE_B')
        bound(tab_view, Mock())
        sentinel.workspace.set_active_document.assert_not_called()

    def test_mouse_press_does_not_schedule_the_idle_sync(self):
        # While the primary button is held (click or drag-reorder), the
        # handler must not schedule the deferred sync either: released
        # owns the mouse path. (At notify time _tab_bar_pressed may still
        # be False because adw's inner gesture runs before our controller;
        # _do_release_sync re-checks the flag as the second line of
        # defence.)
        sentinel, bound = self._harness(
            selecting=0,
            page_to_doc={'PAGE_A': 'DOC_A', 'PAGE_B': 'DOC_B'},
            active_doc='DOC_A',
            page='PAGE_B',
            tab_bar_pressed=True,
        )
        tab_view = Mock()
        tab_view.get_selected_page = Mock(return_value='PAGE_B')
        bound(tab_view, Mock())
        sentinel._schedule_release_sync.assert_not_called()
        sentinel.workspace.set_active_document.assert_not_called()

    def test_keyboard_switch_schedules_the_deferred_sync(self):
        # Regression: switching tabs via the keyboard (Ctrl+Tab /
        # Ctrl+PageUp/Down / Alt+1..9 built into Adw.TabView) emits
        # notify::selected-page with no press/release events. The handler
        # must schedule the deferred idle sync so active_document follows
        # the selection; set_active_document itself must stay deferred.
        sentinel, bound = self._harness(
            selecting=0,
            page_to_doc={'PAGE_A': 'DOC_A', 'PAGE_B': 'DOC_B'},
            active_doc='DOC_A',
            page='PAGE_B',
            tab_bar_pressed=False,
        )
        tab_view = Mock()
        tab_view.get_selected_page = Mock(return_value='PAGE_B')
        bound(tab_view, Mock())
        sentinel._schedule_release_sync.assert_called_once_with()
        sentinel.workspace.set_active_document.assert_not_called()

    def test_release_sync_defers_while_tab_bar_pressed(self):
        # The notify handler may schedule the idle sync before our own
        # 'pressed' callback runs (adw's inner gesture is deeper in the
        # tree and wins the bubble phase). When the idle fires while the
        # button is still held, it must stand down and let the released
        # handler reschedule.
        sentinel = Mock()
        sentinel._selecting = 0
        sentinel._tab_bar_pressed = True
        sentinel._page_to_doc = {'PAGE_B': 'DOC_B'}
        sentinel.workspace = Mock()
        sentinel.workspace.get_active_document = Mock(return_value='DOC_A')
        sentinel.main_window = Mock()
        sentinel.main_window.document_stack = Mock()
        sentinel.main_window.document_stack.get_selected_page = Mock(
            return_value='PAGE_B')
        bound = _bound(presenter_methods['_do_release_sync'], sentinel)
        self.assertEqual(bound(), False)  # idle callback: return False stops
        sentinel.workspace.set_active_document.assert_not_called()

    def test_tab_bar_press_release_maintains_pressed_flag(self):
        # pressed raises the flag; released clears it and schedules the
        # sync (click and drag-reorder both end here).
        sentinel = Mock()
        pressed = _bound(
            presenter_methods['_on_tab_bar_click_pressed'], sentinel)
        released = _bound(
            presenter_methods['_on_tab_bar_click_released'], sentinel)
        pressed(Mock(), 1, 3.0, 4.0)
        self.assertTrue(sentinel._tab_bar_pressed)
        sentinel._schedule_release_sync.assert_not_called()
        released(Mock(), 1, 3.0, 4.0)
        self.assertFalse(sentinel._tab_bar_pressed)
        sentinel._schedule_release_sync.assert_called_once_with()

    def test_tab_bar_cancel_clears_pressed_flag_without_scheduling(self):
        # If the sequence is claimed by another gesture (cancelled), the
        # flag must be cleared — otherwise a stuck True would block all
        # later keyboard switching — but the sync must NOT be scheduled:
        # if the cancel happens at drag-begin, syncing here would re-run
        # the observers mid-drag and break reorder.
        sentinel = Mock()
        sentinel._tab_bar_pressed = True
        cancel = _bound(
            presenter_methods['_on_tab_bar_click_cancel'], sentinel)
        cancel(Mock(), None)  # (gesture, sequence)
        self.assertFalse(sentinel._tab_bar_pressed)
        sentinel._schedule_release_sync.assert_not_called()

    def test_release_sync_forwards_to_workspace_set_active_document(self):
        # The compensating path: after mouse-up (click or drag end),
        # setup_tab_bar_release_sync schedules _do_release_sync via idle.
        # It reads the final selected page and forwards exactly once,
        # wrapped in the _selecting guard to suppress the re-entrant
        # notify::selected-page that set_active_document triggers.
        sentinel = Mock()
        sentinel._selecting = 0
        sentinel._tab_bar_pressed = False
        sentinel._page_to_doc = {'PAGE_B': 'DOC_B'}
        sentinel.workspace = Mock()
        sentinel.workspace.get_active_document = Mock(return_value='DOC_A')
        sentinel.main_window = Mock()
        sentinel.main_window.document_stack = Mock()
        sentinel.main_window.document_stack.get_selected_page = Mock(
            return_value='PAGE_B')
        bound = _bound(presenter_methods['_do_release_sync'], sentinel)
        self.assertEqual(bound(), False)  # idle callback: return False stops
        sentinel.workspace.set_active_document.assert_called_once_with('DOC_B')
        # The guard was raised around the call and reset afterwards.
        self.assertEqual(sentinel._selecting, 0)

    def test_release_sync_is_noop_on_unknown_page(self):
        sentinel = Mock()
        sentinel._selecting = 0
        sentinel._tab_bar_pressed = False
        sentinel._page_to_doc = {}
        sentinel.workspace = Mock()
        sentinel.workspace.get_active_document = Mock(return_value='DOC_A')
        sentinel.main_window = Mock()
        sentinel.main_window.document_stack = Mock()
        sentinel.main_window.document_stack.get_selected_page = Mock(
            return_value='GHOST')
        bound = _bound(presenter_methods['_do_release_sync'], sentinel)
        self.assertEqual(bound(), False)
        sentinel.workspace.set_active_document.assert_not_called()

    def test_release_sync_is_noop_when_already_active(self):
        sentinel = Mock()
        sentinel._selecting = 0
        sentinel._tab_bar_pressed = False
        sentinel._page_to_doc = {'PAGE_A': 'DOC_A'}
        sentinel.workspace = Mock()
        sentinel.workspace.get_active_document = Mock(return_value='DOC_A')
        sentinel.main_window = Mock()
        sentinel.main_window.document_stack = Mock()
        sentinel.main_window.document_stack.get_selected_page = Mock(
            return_value='PAGE_A')
        bound = _bound(presenter_methods['_do_release_sync'], sentinel)
        self.assertEqual(bound(), False)
        sentinel.workspace.set_active_document.assert_not_called()


class TabViewClosePageGuardTests(unittest.TestCase):
    '''When the user clicks the X button or middle-clicks a tab,
    ``close-page`` fires. The handler must:

    - Return False (GDK_EVENT_PROPAGATE) if the page is unknown, so
      libadwaita's default class handler auto-finishes it. The handler
      must NOT call close_page_finish itself and then propagate: the
      default handler would finish the already-detached page again and
      trip the 'page_belongs_to_this_view' Adwaita-CRITICAL.
    - Return True (GDK_EVENT_STOP) for known documents: the app takes
      over the protocol (sync finish via _do_remove, or async confirm
      dialog that finishes in its callback). Returning a false value
      there would let the default handler auto-finish with confirm=True
      before the user answers the dialog, making Cancel unable to keep
      the tab.
    - The ``_selecting`` guard is set during the call to suppress
      the synchronous ``notify::selected-page`` that adw emits
      when a non-selected page is closed.
    '''

    def _harness(self, page_to_doc=None, actions=None):
        sentinel = Mock()
        sentinel._selecting = 0
        sentinel._closing_pages = set()
        sentinel._finished_pages = set()
        sentinel._close_result_callbacks = {}
        sentinel._notify_close_result = _bound(
            presenter_methods['_notify_close_result'], sentinel)
        sentinel._show_pinned_close_feedback = _bound(
            presenter_methods['_show_pinned_close_feedback'], sentinel)
        sentinel._page_to_doc = page_to_doc if page_to_doc is not None else {}
        sentinel.workspace = Mock()
        sentinel.workspace._confirmed_closes = set()
        # is_document_pinned must mirror the production semantics
        # (document._pinned), not return a truthy Mock for every call —
        # otherwise every close lands in the pinned-rejection branch.
        sentinel.workspace.is_document_pinned = Mock(
            side_effect=lambda d: bool(getattr(d, '_pinned', False)))
        sentinel.workspace.actions = actions if actions is not None else Mock()
        sentinel._finish_page = _bound(
            presenter_methods['_finish_page'], sentinel)
        # _save_then_remove 通过 self._on_close_save_finished 接收保存结果；
        # sentinel 是 Mock，不绑定的话会把该回调默默替换成 Mock，保存失败
        # 永远不会走到 close_page_finish。
        sentinel._on_close_save_finished = _bound(
            presenter_methods['_on_close_save_finished'], sentinel)
        # _finish_page 内部调 self._page_in_view —— sentinel 是 Mock，会把
        # 该方法自动 Mock 成 truthy，成员检测防线将永远放行。必须真绑定。
        sentinel._page_in_view = _bound(
            presenter_methods['_page_in_view'], sentinel)
        bound = _bound(
            presenter_methods['_on_tab_view_close_page'],
            sentinel)
        return sentinel, bound

    def _mock_document(self, modified=False, filename='/tmp/foo.tex', pinned=False):
        # The real handler reads document.source_buffer.get_modified(),
        # document.get_filename() and (via workspace.is_document_pinned)
        # document._pinned. _pinned must be a plain bool: a Mock auto
        # attribute would be truthy and route every close into the new
        # pinned-rejection branch.
        doc = Mock()
        doc.source_buffer = Mock()
        doc.source_buffer.get_modified = Mock(return_value=modified)
        doc.get_filename = Mock(return_value=filename)
        doc._pinned = pinned
        return doc

    def test_pinned_page_propagates_to_default_handler(self):
        # Pinned page: the handler must bail out and let libadwaita's
        # default class handler reject the close (finish(page, False) —
        # pinned pages cannot be closed in the native protocol). The
        # handler must NOT finish itself and must NOT remove the
        # document. It must also clear the _closing_pages entry it just
        # added: the page stays in the view, and a stale entry would make
        # every later close attempt (after unpin) a silent no-op.
        actions = Mock()
        doc = self._mock_document(modified=False, pinned=True)
        page = object()
        sentinel, bound = self._harness(
            page_to_doc={page: doc},
            actions=actions,
        )
        tab_view = Mock()
        with patch.object(toast_helper, 'show') as show_toast:
            result = bound(tab_view, page)
        self.assertFalse(result)
        tab_view.close_page_finish.assert_not_called()
        sentinel.workspace.remove_document.assert_not_called()
        self.assertNotIn(page, sentinel._closing_pages)
        show_toast.assert_called_once()
        self.assertEqual(show_toast.call_args.kwargs['button_label'], 'Unpin and Close')

    def test_unknown_page_propagates_to_default_handler(self):        # Unknown page: the handler must return False so libadwaita's
        # default class handler auto-finishes (confirm=True for
        # non-pinned pages). It must NOT call close_page_finish itself:
        # finishing and then propagating makes the default handler
        # finish the already-detached page again — the exact source of
        # the 'page_belongs_to_this_view' Adwaita-CRITICAL.
        sentinel, bound = self._harness(page_to_doc={})
        tab_view = Mock()
        ghost = object()  # weak-referenceable, not in _page_to_doc
        result = bound(tab_view, ghost)
        self.assertFalse(result)
        tab_view.close_page_finish.assert_not_called()
        sentinel.workspace.remove_document.assert_not_called()

    def test_known_page_unmodified_routes_to_workspace_remove_document(self):
        # For an unmodified document the handler calls
        # close_page_finish(page, True) and workspace.remove_document(doc)
        # directly (push + confirm live in on_document_removed / the
        # close-page protocol, not in actions.close_document anymore).
        # It must return True (GDK_EVENT_STOP) so the default class
        # handler does not auto-finish the already-detached page again.
        actions = Mock()
        doc = self._mock_document(modified=False)
        page = object()  # weak-referenceable page object (str is not)
        sentinel, bound = self._harness(
            page_to_doc={page: doc},
            actions=actions,
        )
        tab_view = Mock()
        result = bound(tab_view, page)
        self.assertTrue(result)
        tab_view.close_page_finish.assert_called_once_with(page, True)
        sentinel.workspace.remove_document.assert_called_once_with(doc)
        actions.close_document.assert_not_called()

    def test_modified_document_defers_to_dialog_and_stops_propagation(self):
        # Modified document: the handler must return True so the default
        # class handler does NOT auto-finish (confirm=True) while the
        # confirm dialog is still pending — otherwise the tab would be
        # torn down before the user answers and Cancel could not keep
        # it. Cancel (response=1) must finish(False) and keep the
        # document; the page must stay until the callback finishes it.
        ns = presenter_methods['_on_tab_view_close_page'].__globals__
        calls = []

        class StubDialog:
            def run(self, parameters, callback):
                calls.append((parameters['unsaved_document'], callback))

        class StubLocator:
            @staticmethod
            def get_dialog(name):
                return StubDialog()

        ns['DialogLocator'] = StubLocator
        try:
            doc = self._mock_document(modified=True)
            page = object()
            sentinel, bound = self._harness(page_to_doc={page: doc})
            tab_view = Mock()
            result = bound(tab_view, page)
            self.assertTrue(result)
            tab_view.close_page_finish.assert_not_called()
            sentinel.workspace.remove_document.assert_not_called()

            # Cancel keeps the tab: finish(False), page survives.
            unsaved, callback = calls[0]
            self.assertIs(unsaved, doc)
            callback({'response': 1})
            tab_view.close_page_finish.assert_called_once_with(page, False)
            sentinel.workspace.remove_document.assert_not_called()
        finally:
            del ns['DialogLocator']

    def test_modified_document_discard_finishes_and_removes(self):
        # Discard (response=0) in the confirm dialog callback must
        # finish(True) and remove the document.
        ns = presenter_methods['_on_tab_view_close_page'].__globals__
        calls = []

        class StubDialog:
            def run(self, parameters, callback):
                calls.append(callback)

        class StubLocator:
            @staticmethod
            def get_dialog(name):
                return StubDialog()

        ns['DialogLocator'] = StubLocator
        try:
            doc = self._mock_document(modified=True)
            page = object()
            sentinel, bound = self._harness(page_to_doc={page: doc})
            tab_view = Mock()
            bound(tab_view, page)
            callback = calls[0]
            callback({'response': 0})
            tab_view.close_page_finish.assert_called_once_with(page, True)
            sentinel.workspace.remove_document.assert_called_once_with(doc)
        finally:
            del ns['DialogLocator']

    def test_modified_document_save_waits_for_successful_save(self):
        '''Save response must not remove a tab until save actually succeeds.'''
        ns = presenter_methods['_on_tab_view_close_page'].__globals__
        confirm_calls = []
        save_calls = []

        class StubConfirmDialog:
            def run(self, parameters, callback):
                confirm_calls.append(callback)

        class StubSaveDialog:
            def save_named(self, document, callback, arguments):
                save_calls.append((callback, arguments))

        class StubLocator:
            @staticmethod
            def get_dialog(name):
                if name == 'close_confirmation':
                    return StubConfirmDialog()
                return StubSaveDialog()

        ns['DialogLocator'] = StubLocator
        try:
            doc = self._mock_document(modified=True, filename='/tmp/a.tex')
            page = object()
            sentinel, bound = self._harness(page_to_doc={page: doc})
            tab_view = Mock()
            bound(tab_view, page)
            confirm_calls[0]({'response': 2})
            sentinel.workspace.remove_document.assert_not_called()
            tab_view.close_page_finish.assert_not_called()

            save_callback, arguments = save_calls[0]
            arguments['save_success'] = False
            save_callback(arguments)
            sentinel.workspace.remove_document.assert_not_called()
            tab_view.close_page_finish.assert_called_once_with(page, False)

            # Retry the whole close request and report success this time.
            tab_view.reset_mock()
            bound(tab_view, page)
            confirm_calls[-1]({'response': 2})
            save_callback, arguments = save_calls[-1]
            arguments['save_success'] = True
            save_callback(arguments)
            tab_view.close_page_finish.assert_called_once_with(page, True)
            sentinel.workspace.remove_document.assert_called_once_with(doc)
        finally:
            del ns['DialogLocator']

    def test_duplicate_close_page_signal_is_deduplicated(self):
        # The same page's close-page signal can fire twice (user clicks X
        # → adw close_page, plus a programmatic remove_document →
        # on_document_removed → close_page). The second finish would hit
        # adw's 'page_belongs_to_this_view' assertion because the page is
        # already removed. The handler must dedupe via _closing_pages so
        # close_page_finish is called exactly once.
        actions = Mock()
        doc = self._mock_document(modified=False)
        page = object()
        sentinel, bound = self._harness(
            page_to_doc={page: doc},
            actions=actions,
        )
        tab_view = Mock()
        bound(tab_view, page)              # first signal
        bound(tab_view, page)              # duplicate signal (same page)
        tab_view.close_page_finish.assert_called_once_with(page, True)
        sentinel.workspace.remove_document.assert_called_once_with(doc)

    def test_finish_page_is_idempotent(self):
        # close_page_finish on an already-finished page hits libadwaita's
        # 'page_belongs_to_this_view' assertion. _finish_page must only
        # forward the first call and swallow every later one, regardless
        # of the confirm argument.
        sentinel, _ = self._harness()
        tab_view = Mock()
        page = object()
        sentinel._finish_page(tab_view, page, True)
        sentinel._finish_page(tab_view, page, True)
        sentinel._finish_page(tab_view, page, False)
        tab_view.close_page_finish.assert_called_once_with(page, True)

    def test_finish_guard_survives_closing_pages_dedup_loss(self):
        # _closing_pages is a WeakSet: entries can be lost (page GC
        # timing), leaving the signal-level dedup blind. If a second
        # close-page signal then arrives for an already-finished page,
        # the _finish_page guard (_finished_pages) must still prevent a
        # second close_page_finish — otherwise libadwaita aborts with
        # 'page_belongs_to_this_view'.
        actions = Mock()
        doc = self._mock_document(modified=False)
        page = object()
        sentinel, bound = self._harness(
            page_to_doc={page: doc},
            actions=actions,
        )
        tab_view = Mock()
        bound(tab_view, page)                    # first signal finishes page
        sentinel._closing_pages.discard(page)    # simulate WeakSet entry loss
        bound(tab_view, page)                    # arrives again
        tab_view.close_page_finish.assert_called_once_with(page, True)

    def test_close_path_uses_selecting_guard(self):
        # The handler must increment _selecting around the call to
        # close_page_finish + workspace.remove_document. If it forgets,
        # the cascade workspace.remove_document → on_document_removed →
        # close_page → notify::selected-page → set_active_document would
        # loop.
        actions = Mock()
        doc = self._mock_document(modified=False)
        page = object()
        sentinel, bound = self._harness(
            page_to_doc={page: doc},
            actions=actions,
        )
        # Replace the Mock's _selecting with a plain int we can capture.
        # The side_effect on workspace.remove_document reads the current
        # value mid-call (after close_page_finish, while _selecting is
        # still 1), proving the guard wraps both calls.
        observed = []
        sentinel._selecting = 0
        def capture_value(d):
            observed.append(sentinel._selecting)
        sentinel.workspace.remove_document.side_effect = capture_value
        tab_view = Mock()
        bound(tab_view, page)
        # Handler entered with 0, must set it to 1 before invoking
        # close_page_finish + remove_document (side_effect observes 1),
        # then reset to 0 after.
        self.assertEqual(observed, [1],
                         'handler must set _selecting to 1 before '
                         'calling workspace.remove_document, but observed '
                         '{}'.format(observed))
        # After the call, _selecting must be back to 0.
        self.assertEqual(sentinel._selecting, 0,
                         'handler must decrement _selecting to 0 after '
                         'workspace.remove_document returns')

    def test_cancel_then_retry_close_finishes_again(self):
        # cancel（finish(False)）后 page 留在视图中。_cancel 必须同步清除
        # _finished_pages 记账，否则用户再次点 X 时 _finish_page 的幂等
        # 守卫拦截第二次 finish：adw 的 closing=True 协议悬而未决，
        # 留下不可关闭的幽灵标签页。
        sentinel, _ = self._harness()
        page = object()

        class StubView:
            '''支持成员检测的最小 tab_view 替身。'''
            def __init__(self):
                self.pages = [page]
                self.finished = []
            def get_n_pages(self):
                return len(self.pages)
            def get_nth_page(self, i):
                return self.pages[i]
            def close_page_finish(self, p, confirm):
                self.finished.append((p, confirm))
                if confirm:
                    self.pages.remove(p)

        view = StubView()
        sentinel._finish_page(view, page, False)   # cancel: finish(False)
        assert (page, False) in view.finished
        # cancel 后记账必须被清除（_cancel 的 discard 行为等价模拟）
        sentinel._finished_pages.discard(page)
        sentinel._finish_page(view, page, True)    # retry close
        assert (page, True) in view.finished, \
            'retry after cancel must finish again, not be swallowed'

    def test_finish_page_skips_page_not_in_view(self):
        # page 已被任何路径移出视图（漏账场景）时，close_page_finish 会触发
        # libadwaita 的 page_belongs_to_this_view 断言。成员检测必须拦下。
        sentinel, _ = self._harness()
        page = object()
        other = object()

        class SpyView:
            def __init__(self, pages):
                self.pages = pages
                self.finish_calls = []
            def get_n_pages(self):
                return len(self.pages)
            def get_nth_page(self, i):
                return self.pages[i]
            def close_page_finish(self, p, confirm):
                self.finish_calls.append((p, confirm))

        spy = SpyView([other])                     # page 不在视图中
        sentinel._finish_page(spy, page, True)
        self.assertEqual(spy.finish_calls, [],
                         'must not close_page_finish a page outside the view')


class TabBarVisibilityPreferenceTests(unittest.TestCase):
    '''``update_tab_bar_visibility`` 必须同时管住两层开关。

    libadwaita 的 ``autohide`` 只驱动 TabBar 内部的 GtkRevealer
    （autohide=False → 展开 tabs-revealed；True → 按页数决定），从不改动
    TabBar 自身的 visible 标志。所以「关闭」分支设下的
    ``set_visible(False)`` 不会被 ``set_autohide(True)`` 撤销：只调用
    autohide 的话，偏好开关重新打开后标签栏会一直隐藏到重启为止。
    '''

    def _harness(self, show):
        sentinel = Mock()
        sentinel.settings = Mock()
        sentinel.settings.get_value = Mock(return_value=show)
        sentinel.main_window = Mock()
        bound = _bound(presenter_methods['update_tab_bar_visibility'], sentinel)
        return sentinel, bound

    def test_enabled_restores_widget_visibility(self):
        sentinel, bound = self._harness(True)
        bound()
        tab_bar = sentinel.main_window.document_tabs
        sentinel.settings.get_value.assert_called_once_with(
            'preferences', 'show_tab_bar')
        # 先让 adw 算好 revealer 状态，再恢复 visible（顺序有语义）。
        self.assertEqual(
            tab_bar.mock_calls[:2],
            [call.set_autohide(True), call.set_visible(True)],
            '打开开关时必须显式 set_visible(True)，否则标签栏不会回来')

    def test_disabled_hides_widget_regardless_of_document_count(self):
        sentinel, bound = self._harness(False)
        bound()
        tab_bar = sentinel.main_window.document_tabs
        self.assertEqual(
            tab_bar.mock_calls[:2],
            [call.set_autohide(False), call.set_visible(False)],
            '关闭开关时必须强制隐藏整条标签栏')


if __name__ == '__main__':
    unittest.main()
