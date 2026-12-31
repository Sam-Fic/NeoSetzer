# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Snippet insertion preview, enabled state, starter pack, and in-app guidance.'''

import builtins
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

builtins._ = lambda text: text
builtins.ngettext = (
    lambda singular, plural, n: singular if n == 1 else plural)

from setzer.keyboard_shortcuts.reserved_shortcuts import ACTION
from setzer.snippets.importers import (
    ImportedSnippet, literal_only_constructs)
from setzer.snippets.preview import render_snippet_preview
from setzer.snippets.snippet_expansion import find_trigger_at_cursor
from setzer.snippets.starter_pack import starter_snippets
from setzer.snippets.user_snippets import SnippetStoreError, UserSnippetStore

try:
    from setzer.document.snippet_expansion_controller import (
        SnippetExpansionController)
except Exception:
    SnippetExpansionController = None

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()


def _make_toast_host():
    overlay = Adw.ToastOverlay()
    orig_add = overlay.add_toast

    def _add(toast):
        overlay.captured_toasts.append(toast)
        orig_add(toast)

    overlay.captured_toasts = []
    overlay.add_toast = _add
    return overlay


def _walk(widget):
    yield widget
    if isinstance(widget, Adw.Dialog):
        child = widget.get_child()
        if child is not None:
            yield from _walk(child)
        return
    child = widget.get_first_child() if hasattr(widget, 'get_first_child') else None
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


class RenderPreviewTest(unittest.TestCase):

    def test_frac_stops_and_implicit_zero_marker(self):
        pv = render_snippet_preview(r'\frac{$1}{$2}')
        self.assertEqual(pv.text, r'\frac{}{}')
        self.assertEqual(pv.annotated_text, r'\frac{⟨1⟩}{⟨2⟩}⟨0⟩')
        self.assertEqual(pv.stops, (1, 2, 0))
        self.assertEqual(pv.mirrored, ())

    def test_explicit_zero_not_duplicated_and_numeric_order(self):
        pv = render_snippet_preview(r'$2 then $0 then $1')
        self.assertEqual(pv.stops, (1, 2, 0))
        self.assertEqual(pv.annotated_text, '⟨2⟩ then ⟨0⟩ then ⟨1⟩')

    def test_mirrored_numbers_reported_once_in_stops(self):
        pv = render_snippet_preview('\\begin{$1}\n$2\n\\end{$1}')
        self.assertEqual(pv.stops, (1, 2, 0))
        self.assertEqual(pv.mirrored, (1,))
        self.assertEqual(pv.text.count('\\begin{}\n'), 1)
        self.assertIn(r'\begin{⟨1⟩}', pv.annotated_text)
        self.assertIn(r'\end{⟨1⟩}⟨0⟩', pv.annotated_text)

    def test_bullet_after_explicit_number_and_math_dollar_preserved(self):
        # • 的编号取最大显式编号 + 1（这里是 3），而 Tab 顺序按数字升序：
        # 文本位置从左到右是 ⟨1⟩ ⟨3⟩ ⟨2⟩，Tab 访问顺序是 1 → 2 → 3 → 0。
        mixed = render_snippet_preview('$1 • $2')
        self.assertEqual(mixed.stops, (1, 2, 3, 0))
        self.assertEqual(mixed.annotated_text, '⟨1⟩ ⟨3⟩ ⟨2⟩⟨0⟩')

        math = render_snippet_preview('$1$')
        self.assertEqual(math.text, '$1$')
        self.assertEqual(math.stops, (0,))
        self.assertEqual(math.annotated_text, '$1$⟨0⟩')

    def test_selected_text_sample_inserted_verbatim(self):
        pv = render_snippet_preview(
            r'\textbf{$SELECTED_TEXT}', selected_text='$1 • a')
        self.assertTrue(pv.has_selected_text)
        self.assertEqual(pv.text, r'\textbf{$1 • a}')
        self.assertEqual(pv.stops, (0,))
        self.assertIn(r'\textbf{$1 • a}⟨0⟩', pv.annotated_text)


class LiteralConstructsTest(unittest.TestCase):

    def test_external_variables_nested_and_dynamic_reported(self):
        items = literal_only_constructs(
            r'$TM_FILENAME $SELECTED_TEXT \$5 ${1:${2:x}} `!p tex`')
        self.assertIn('$TM_FILENAME', items)
        self.assertNotIn('$SELECTED_TEXT', items)
        self.assertIn('nested placeholder', items)
        self.assertIn('dynamic interpolation', items)

    def test_clean_body_has_no_warnings(self):
        self.assertEqual(literal_only_constructs(r'\frac{$1}{$2} $SELECTED_TEXT'), [])


class StarterPackTest(unittest.TestCase):

    def test_starter_records_valid_and_no_shortcuts_or_extra_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = UserSnippetStore(tmp)
            triggers = set()
            for entry in starter_snippets():
                store.validate_name(entry.name)
                store.validate_trigger(entry.trigger)
                store.validate_body(entry.body)
                self.assertNotEqual(entry.body, '')
                self.assertNotIn('enumitem', entry.body)
                self.assertEqual(entry.shortcut, '')
                self.assertNotIn(entry.trigger, triggers)
                triggers.add(entry.trigger)

    def test_starter_import_is_idempotent_and_keeps_custom_body(self):
        with tempfile.TemporaryDirectory() as config_dir:
            store = UserSnippetStore(config_dir)
            custom = store.create('My Fraction', 'frac', r'\dfrac{$1}{$2}')
            first = store.import_snippets(starter_snippets(), overwrite=False)
            self.assertEqual(first.imported, len(starter_snippets()) - 1)
            self.assertEqual(first.skipped, 1)

            second = store.import_snippets(starter_snippets(), overwrite=False)
            self.assertEqual(second.imported, 0)
            self.assertEqual(second.skipped, len(starter_snippets()))
            frac_body = next(
                s.body for s in store.list_snippets() if s.trigger == 'frac')
            self.assertEqual(frac_body, custom.body)


class EnabledStoreTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = UserSnippetStore(self._tmp.name)

    def test_default_enabled_and_persists_across_reload(self):
        created = self.store.create('Tau', 'ta', r'\tau')
        self.assertTrue(created.enabled)
        reloaded = UserSnippetStore(self._tmp.name).list_snippets()
        self.assertTrue(reloaded[0].enabled)

        self.store.set_enabled(created.identifier, False)
        disabled = self.store.list_snippets()[0]
        self.assertFalse(disabled.enabled)
        self.assertFalse(
            UserSnippetStore(self._tmp.name).list_snippets()[0].enabled)

    def test_update_and_overwrite_import_preserve_disabled_state(self):
        created = self.store.create('Tau', 'ta', r'\tau', '<Alt><Shift>t')
        self.store.set_enabled(created.identifier, False)

        updated = self.store.update(
            created.identifier, 'Tau', 'ta', r'\tau', '<Alt><Shift>t')
        self.assertFalse(updated.enabled)

        summary = self.store.import_snippets(
            [ImportedSnippet('Tau 2', 'ta', r'\tau ', '<Alt><Shift>t')],
            overwrite=True)
        self.assertEqual(summary.updated, 1)
        reloaded = self.store.list_snippets()[0]
        self.assertFalse(reloaded.enabled)
        self.assertEqual(reloaded.body, r'\tau ')
        from setzer.helpers.accelerators import normalize_accelerator
        self.assertEqual(
            reloaded.shortcut, normalize_accelerator('<Alt><Shift>t'))

        reenabled = self.store.update(
            reloaded.identifier, reloaded.name, reloaded.trigger, reloaded.body,
            reloaded.shortcut, enabled=True)
        self.assertTrue(reenabled.enabled)

    def test_proposals_skip_disabled_and_disabled_still_reserve_trigger(self):
        created = self.store.create('Tau', 'ta', r'\tau')
        self.store.set_enabled(created.identifier, False)
        self.assertEqual(self.store.proposals_for('ta'), [])
        self.assertIsNone(
            find_trigger_at_cursor('ta', self.store.list_snippets()))
        with self.assertRaises(SnippetStoreError):
            self.store.create('Tau again', 'ta', r'\tau')

    def test_find_trigger_skips_disabled_snippet(self):
        enabled = SimpleNamespace(
            trigger='ta', body='enabled', enabled=True)
        disabled = SimpleNamespace(
            trigger='ta', body='disabled', enabled=False)
        match = find_trigger_at_cursor('ta', [disabled, enabled])
        self.assertEqual(match.snippet.body, 'enabled')

    def test_legacy_record_without_enabled_reads_enabled_and_export_omits_it(self):
        created = self.store.create('Tau', 'ta', r'\tau')
        raw = json.loads(Path(self.store.index_path).read_text(encoding='utf-8'))
        del raw['snippets'][0]['enabled']
        Path(self.store.index_path).write_text(
            json.dumps(raw), encoding='utf-8')
        loaded = UserSnippetStore(self._tmp.name).list_snippets()[0]
        self.assertTrue(loaded.enabled)
        self.assertEqual(created.identifier, loaded.identifier)
        self.assertNotIn('enabled', loaded.to_export_dict())

    def test_non_boolean_enabled_rejected(self):
        created = self.store.create('Tau', 'ta', r'\tau')
        with self.assertRaises(SnippetStoreError):
            self.store.set_enabled(created.identifier, 'yes')
        raw = json.loads(Path(self.store.index_path).read_text(encoding='utf-8'))
        raw['snippets'][0]['enabled'] = 'yes'
        Path(self.store.index_path).write_text(json.dumps(raw), encoding='utf-8')
        self.assertEqual(self.store.list_snippets(), [])


@unittest.skipIf(SnippetExpansionController is None, 'controller import unavailable')
class ControllerEnabledFilterTest(unittest.TestCase):

    def test_snapshot_excludes_disabled_from_tab_and_shortcut(self):
        enabled = SimpleNamespace(
            trigger='ta', body='\\tau', shortcut='<Alt><Shift>t', enabled=True)
        disabled = SimpleNamespace(
            trigger='pi', body='\\pi', shortcut='<Alt><Shift>p', enabled=False)
        controller = object.__new__(SnippetExpansionController)
        controller.store = SimpleNamespace(
            revision=1, list_snippets=lambda: [enabled, disabled])
        controller._revision = None
        controller._snippets = ()
        controller._shortcut_map = {}
        controller._snippets_snapshot()
        self.assertEqual(controller._snippets, (enabled,))
        from setzer.helpers.accelerators import normalize_accelerator
        self.assertEqual(
            controller._shortcut_map,
            {normalize_accelerator('<Alt><Shift>t'): enabled})


class _FakeSettings:

    def __init__(self, shortcuts=None, prefs=None):
        base_prefs = {
            'autocomplete_manual_trigger': '<Control>space',
            'autocomplete_accept': 'Return',
            'enable_snippet_tab_expansion': True,
            'snippet_completion_mode': 'manual',
        }
        if prefs:
            base_prefs.update(prefs)
        self.defaults = {
            'keyboard_shortcuts': dict(shortcuts or {}),
            'preferences': base_prefs,
        }
        self._values = {section: dict(values)
                        for section, values in self.defaults.items()}

    def get_value(self, section, key):
        if key is None:
            return self._values.get(section)
        return self._values.get(section, {}).get(key)


class _FakePreferences:
    def __init__(self, page_shortcuts=None):
        self.view = types_simple_view()
        self.page_shortcuts = page_shortcuts
        self.revealed_pages = []

    def reveal_page(self, name):
        self.revealed_pages.append(name)

    def push_subpage(self, page):
        return True


def types_simple_view():
    return SimpleNamespace(
        push_subpage=lambda page: True,
        add_toast=lambda toast: None)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class SnippetGuidanceWidgetsTest(unittest.TestCase):

    def setUp(self):
        from setzer.app.service_locator import ServiceLocator
        from setzer.dialogs.preferences.pages.page_snippets import PageSnippets

        self.PageSnippets = PageSnippets
        self.config_dir = tempfile.mkdtemp(prefix='neosetzer-snippets-ui-')
        self.addCleanup(shutil.rmtree, self.config_dir, True)
        patcher = mock.patch.object(
            ServiceLocator, 'get_config_folder', return_value=self.config_dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_editor_live_preview_warnings_and_enabled_dirty_state(self):
        from setzer.dialogs.preferences.pages.page_snippets import (
            SnippetEditorDialog)

        saved = []
        dialog = SnippetEditorDialog(
            None, lambda *args: saved.append(args))
        self.assertFalse(dialog._is_dirty())
        self.assertEqual(dialog.preview_buffer.get_text(
            *dialog.preview_buffer.get_bounds(), False), '⟨0⟩')

        dialog.body_buffer.set_text(r'\frac{$1}{$2}')
        self.assertEqual(
            dialog.preview_buffer.get_text(*dialog.preview_buffer.get_bounds(), False),
            r'\frac{⟨1⟩}{⟨2⟩}⟨0⟩')
        self.assertIn('1 → 2 → 0', dialog.preview_stops_label.get_text())
        self.assertTrue(dialog._is_dirty())

        dialog.body_buffer.set_text(r'$TM_FILENAME ${1:${2:x}}')
        self.assertTrue(dialog.body_warning_label.get_visible())
        warning = dialog.body_warning_label.get_text()
        self.assertIn('$TM_FILENAME', warning)
        self.assertIn('nested placeholder', warning)

        dialog.enabled_row.set_active(False)
        dialog._on_save_clicked(None)
        self.assertEqual(len(saved), 1)
        self.assertFalse(saved[0][-1])

    def test_editor_disabled_snippet_starts_clean(self):
        from setzer.dialogs.preferences.pages.page_snippets import (
            SnippetEditorDialog)
        from setzer.snippets.user_snippets import UserSnippet

        snippet = UserSnippet(
            identifier='00000000-0000-0000-0000-000000000001', name='Tau',
            trigger='ta', body=r'\tau', created_at='t', updated_at='t',
            enabled=False)
        dialog = SnippetEditorDialog(snippet, lambda *args: None)
        self.assertFalse(dialog.enabled_row.get_active())
        self.assertFalse(dialog._is_dirty())

    def test_library_shows_disabled_badge_and_guide_dialog_renders_literals(self):
        from setzer.dialogs.preferences.pages.page_snippets import (
            SnippetsListGroup)
        from setzer.dialogs.preferences.pages.snippet_guide import (
            SnippetGuideDialog)

        group = SnippetsListGroup()
        group.populate(
            [UserSnippetStore(self.config_dir).create('Tau', 'ta', r'\tau')],
            lambda *_args: None, lambda *_args: None)
        self.assertNotIn('Disabled', group.rows[0].get_subtitle())

        store = UserSnippetStore(self.config_dir)
        snippet = store.list_snippets()[0]
        store.set_enabled(snippet.identifier, False)
        group.populate(store.list_snippets(), lambda *_args: None,
                       lambda *_args: None)
        self.assertIn('Disabled', group.rows[0].get_subtitle())

        guide = SnippetGuideDialog('Ctrl+Space', 'Return')
        self.assertEqual(guide.get_title(), 'Snippet Guide')
        labels = [w.get_text() for w in _walk(guide) if isinstance(w, Gtk.Label)]
        self.assertTrue(any('$${1}$' in text and r'\frac{$1}{$2}' in text
                            for text in labels))

    def _real_toast_parent(self, prefs):
        host = _make_toast_host()
        parent_win = Gtk.Window()
        parent_win.set_child(host)
        parent_win.present()
        prefs.view = host
        self.addCleanup(parent_win.close)
        return host, parent_win

    def test_import_preview_shows_specific_owner_and_jumps_to_shortcut(self):
        from setzer.dialogs.preferences.pages import page_snippets as ps_module

        focus_mock = mock.Mock()
        page_shortcuts_stub = SimpleNamespace(
            get_action_title=lambda name: {'left': r'\left command'}.get(name, name),
            completion_owner_label=lambda key: 'Completion ({})'.format(key),
            focus_shortcut_target=focus_mock)
        prefs = _FakePreferences(page_shortcuts_stub)
        host, _parent_win = self._real_toast_parent(prefs)

        settings = _FakeSettings(shortcuts={'left': '<Alt><Shift>l'})
        controller = self.PageSnippets(prefs, settings)
        self.assertEqual(
            controller._shortcut_conflict('<Alt><Shift>l', None),
            r'\left command')
        own = controller.store.create('Own', 'own', 'body', '<Alt><Shift>o')
        self.assertIsNone(
            controller._shortcut_conflict('<Alt><Shift>o', own.identifier))
        controller.store.create('Fraction old', 'frac', 'old body')

        result = SimpleNamespace(
            snippets=(
                ImportedSnippet('Tau', 'ta', r'\tau', '<Alt><Shift>l'),
                ImportedSnippet('Fraction new', 'frac', r'\frac{$1}{$2}'),
            ),
            errors=(), warnings=())

        made = []
        real_cls = ps_module.ImportPreviewDialog

        def _make(*args, **kwargs):
            dialog = real_cls(*args, **kwargs)
            made.append(dialog)
            return dialog

        with mock.patch.object(ps_module, 'ImportPreviewDialog', side_effect=_make):
            dialog = controller._present_import_preview(result)
            self.assertEqual(len(made), 1)
            rows = [w for w in _walk(dialog) if isinstance(w, Adw.ActionRow)]
            subtitles = [row.get_subtitle() for row in rows]
            self.assertTrue(any('left' in s for s in subtitles))
            self.assertFalse(any('another NeoSetzer action' in s for s in subtitles))
            from setzer.helpers.accelerators import normalize_accelerator
            keycaps = [w for w in _walk(dialog)
                       if isinstance(w, Adw.ShortcutLabel)]
            self.assertEqual(len(keycaps), 1)
            self.assertEqual(
                normalize_accelerator(keycaps[0].get_accelerator()),
                normalize_accelerator('<Alt><Shift>l'))
            self.assertIn('⟨1⟩', dialog.preview_label.get_text())
            self.assertIn('monospace', dialog.preview_label.get_css_classes())

            scrolls = [w for w in _walk(dialog) if isinstance(w, Gtk.ScrolledWindow)]
            self.assertLessEqual(len(scrolls), 1)

            self.assertTrue(hasattr(dialog, 'skip_radio'))
            self.assertEqual(dialog.import_button.get_label(), 'Skip Existing')
            dialog.overwrite_radio.set_active(True)
            self.assertEqual(dialog.import_button.get_label(), 'Overwrite Existing')
            dialog.skip_radio.set_active(True)

            buttons = [w for w in _walk(dialog)
                       if isinstance(w, Gtk.Button) and
                       w.get_label() == 'Open Keyboard Shortcuts']
            self.assertEqual(len(buttons), 1)
            buttons[0].emit('clicked')

            self.assertEqual(prefs.revealed_pages, ['shortcuts'])
            focus_mock.assert_called_once()
            self.assertEqual(focus_mock.call_args[0][0], ACTION)
            toasts = host.captured_toasts
            self.assertEqual(len(toasts), 1)
            self.assertEqual(toasts[0].get_button_label(), 'Resume Import')

            # 点击 toast 的 Resume Import 重新跑 dry-run 并再次弹出预览
            toasts[0].emit('button-clicked')
            self.assertEqual(len(made), 2)
            d2 = made[1]
            self.assertEqual(d2.import_button.get_label(), 'Skip Existing')
            d2.overwrite_radio.set_active(True)
            d2.import_button.emit('clicked')

        frac = next(s for s in controller.store.list_snippets()
                    if s.trigger == 'frac')
        self.assertEqual(frac.body, r'\frac{$1}{$2}')
        for leftover in made:
            leftover.close()

    def test_import_preview_confirm_and_skip_paths(self):
        prefs = _FakePreferences()
        self._real_toast_parent(prefs)
        controller = self.PageSnippets(prefs, _FakeSettings())
        controller.store.create('Tau old', 'ta', 'old body')
        result = SimpleNamespace(
            snippets=(ImportedSnippet('Tau new', 'ta', r'\tau'),),
            errors=(), warnings=())

        d_skip = controller._present_import_preview(result)
        self.assertTrue(hasattr(d_skip, 'skip_radio'))
        self.assertEqual(d_skip.import_button.get_label(), 'Skip Existing')
        d_skip.import_button.emit('clicked')
        self.assertEqual(
            next(s.body for s in controller.store.list_snippets()
                 if s.trigger == 'ta'), 'old body')

        d_overwrite = controller._present_import_preview(result)
        d_overwrite.overwrite_radio.set_active(True)
        self.assertEqual(d_overwrite.import_button.get_label(), 'Overwrite Existing')
        d_overwrite.import_button.emit('clicked')
        self.assertEqual(
            next(s.body for s in controller.store.list_snippets()
                 if s.trigger == 'ta'), r'\tau')

        fresh_result = SimpleNamespace(
            snippets=(ImportedSnippet('Pi new', 'pi', r'\pi'),),
            errors=(), warnings=())
        d_fresh = controller._present_import_preview(fresh_result)
        self.assertFalse(hasattr(d_fresh, 'skip_radio'))
        self.assertEqual(d_fresh.import_button.get_label(), 'Import')
        d_fresh.import_button.emit('clicked')
        self.assertTrue(
            any(s.trigger == 'pi' for s in controller.store.list_snippets()))

    def test_import_preview_more_snippets_singular_plural(self):
        prefs = _FakePreferences()
        self._real_toast_parent(prefs)
        controller = self.PageSnippets(prefs, _FakeSettings())

        def _entries(total):
            return tuple(
                ImportedSnippet('Name {}'.format(i), 'tr{:02d}'.format(i), r'\tau')
                for i in range(total))

        for total, expected in ((11, '…and 1 more snippet\n'),
                                (12, '…and 2 more snippets\n')):
            d = controller._present_import_preview(SimpleNamespace(
                snippets=_entries(total), errors=(), warnings=()))
            self.assertIn(expected, d.preview_label.get_text() + '\n')
            if total == 11:
                self.assertNotIn('1 more snippets', d.preview_label.get_text())
            d.close()

    def test_onboarding_starter_button_imports_examples_without_shortcuts(self):
        controller = self.PageSnippets(
            _FakePreferences(), _FakeSettings())
        controller.init()
        controller.on_add_starter_clicked(None)
        records = controller.store.list_snippets()
        self.assertEqual(len(records), len(starter_snippets()))
        self.assertTrue(all(record.shortcut == '' for record in records))
        self.assertTrue(all(record.enabled for record in records))

    def test_picker_lists_only_enabled_snippets(self):
        import setzer.dialogs.insert_snippet.insert_snippet as picker_module

        store = UserSnippetStore(self.config_dir)
        enabled = store.create('Tau', 'ta', r'\tau')
        disabled = store.create('Pi', 'pi', r'\pi')
        disabled = store.set_enabled(disabled.identifier, False)

        fake_store = SimpleNamespace(
            list_snippets=lambda: [enabled, disabled])
        with mock.patch.object(
                picker_module, 'UserSnippetStore', return_value=fake_store), \
                mock.patch.object(Adw.Dialog, 'present', lambda *args: None):
            dialog = picker_module.InsertSnippetDialog(Gtk.Window())
            dialog.open(None)
        self.assertEqual(dialog.snippets, [enabled])
        self.assertFalse(dialog._all_disabled)

        fake_store.list_snippets = lambda: [disabled]
        with mock.patch.object(
                picker_module, 'UserSnippetStore', return_value=fake_store), \
                mock.patch.object(Adw.Dialog, 'present', lambda *args: None):
            dialog.open(None)
        self.assertTrue(dialog._all_disabled)
        self.assertEqual(dialog.empty_page.get_title(), 'All Snippets Are Disabled')
        self.assertTrue(dialog.manage_button.get_visible())


class FocusShortcutTargetTest(unittest.TestCase):

    def test_focus_unknown_or_fixed_target_is_safe(self):
        if not gtk_ready:
            self.skipTest('GTK display not available')
        from setzer.dialogs.preferences.pages.page_shortcuts import PageShortcuts

        page = object.__new__(PageShortcuts)
        row = Adw.ActionRow()
        button = Gtk.Button()
        page.shortcut_entries = {'left': {'row': row, 'button': button}}
        page.completion_entries = {}
        self.assertFalse(page.focus_shortcut_target(ACTION, ''))
        self.assertFalse(page.focus_shortcut_target(ACTION, 'does_not_exist'))
        self.assertTrue(page.focus_shortcut_target(ACTION, 'left'))
        self.assertTrue(page.focus_shortcut_target('completion', 'missing') is False)


if __name__ == '__main__':
    unittest.main()
