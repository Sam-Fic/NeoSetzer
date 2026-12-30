#!/usr/bin/env python3
# coding: utf-8

import builtins
import os
from pathlib import Path
import unittest

# 测试里对标题取 _() 需要恒等实现（无显示环境不注入 setzer.in）。
builtins._ = getattr(builtins, '_', lambda text: text)

from setzer.command_palette.catalog import (
    COMMANDS,
    CommandCatalog,
    CommandDescriptor,
    HelpPageDescriptor,
    RECENT_COMMAND_LIMIT,
    help_page_results,
    highlight_query_words,
    normalize,
    prioritize_exact_page,
    prioritize_recent,
    search,
    update_recent_command_ids,
)
from setzer.widgets.search_highlight import highlight_words


class FakeAction:

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.activations = []

    def get_enabled(self):
        return self.enabled

    def activate(self, parameter):
        self.activations.append(parameter)


class FakeActions:

    def __init__(self, actions):
        self.actions = actions


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


class CommandPaletteCatalogTest(unittest.TestCase):

    def setUp(self):
        self.build = CommandDescriptor('build', 'Build PDF', 'Build', 'build', ('compile', 'latex'))
        self.save_build = CommandDescriptor('save-build', 'Save and Build PDF', 'Build', 'save-and-build', ('compile', 'latex'))
        self.preferences = CommandDescriptor('preferences', 'Preferences', 'Application', 'preferences', ('settings',))
        self.fake_build = FakeAction()
        self.fake_save_build = FakeAction()
        self.fake_preferences = FakeAction(enabled=False)
        self.catalog = CommandCatalog(FakeActions({
            'build': self.fake_build,
            'save-and-build': self.fake_save_build,
            'preferences': self.fake_preferences,
        }), (self.build, self.save_build, self.preferences))

    def test_new_from_file_template_title_uses_header_case(self):
        entry = next(c for c in COMMANDS if c.identifier == 'new-from-file-template')
        self.assertEqual(entry.title, 'New Document From Template…')

    def test_normalize_ignores_case_accents_and_punctuation(self):
        self.assertEqual(normalize('Préférences — PDF!'), 'preferences pdf')

    def test_search_prefers_exact_title(self):
        self.assertEqual(search((self.build, self.save_build), 'build pdf'), [self.build, self.save_build])

    def test_search_matches_keywords_and_category(self):
        self.assertEqual(search((self.build, self.preferences), 'compile'), [self.build])
        self.assertEqual(search((self.build, self.preferences), 'application'), [self.preferences])

    def test_catalog_hides_disabled_actions_from_executable_search(self):
        self.assertEqual(self.catalog.available(), [self.build, self.save_build])
        self.assertNotIn(self.preferences, self.catalog.search(''))

    def test_empty_query_groups_available_recent_and_all_commands(self):
        groups = self.catalog.search_groups('', ('save-build', 'missing', 'build', 'save-build'))

        self.assertEqual([group.identifier for group in groups], ['recent'])
        self.assertTrue(groups[0].available)
        self.assertEqual(groups[0].commands, (self.save_build, self.build))

    def test_query_shows_unavailable_matches_without_making_them_executable(self):
        groups = self.catalog.search_groups('preferences')

        self.assertEqual([group.identifier for group in groups], ['unavailable'])
        self.assertFalse(groups[0].available)
        self.assertEqual(groups[0].commands, (self.preferences,))
        self.assertEqual(self.catalog.search('preferences'), [])

    def test_execute_activates_enabled_action_without_parameter(self):
        self.assertTrue(self.catalog.execute(self.build))
        self.assertEqual(self.fake_build.activations, [None])

    def test_shortcut_settings_key_uses_explicit_or_action_name_mapping(self):
        self.assertEqual(self.build.settings_shortcut_key, 'build')
        self.assertEqual(self.save_build.settings_shortcut_key, 'save_and_build')
        self.assertEqual(self.preferences.settings_shortcut_key, 'preferences')
        find_command = next(command for command in COMMANDS if command.identifier == 'find')
        self.assertEqual(find_command.settings_shortcut_key, 'find')

    def test_recent_command_ids_are_deduplicated_and_bounded(self):
        previous = ['save-build', 'build', 'save-build', 'missing']
        recent = update_recent_command_ids('build', previous)
        self.assertEqual(recent, ['build', 'save-build', 'missing'])
        self.assertEqual(
            update_recent_command_ids('latest', range(20), limit=RECENT_COMMAND_LIMIT),
            ['latest'],
        )
        with self.assertRaises(ValueError):
            update_recent_command_ids('build', (), limit=0)

    def test_empty_query_prioritizes_available_recent_commands(self):
        commands = self.catalog.search('', ('save-build', 'missing', 'build', 'save-build'))
        self.assertEqual(commands, [self.save_build, self.build])
        self.assertEqual(
            prioritize_recent((self.build, self.save_build), ('missing', 'save-build')),
            [self.save_build, self.build],
        )

    def test_search_query_keeps_relevance_order_over_recent_commands(self):
        self.assertEqual(
            self.catalog.search('build', ('save-build',)),
            [self.build, self.save_build],
        )
        groups = self.catalog.search_groups('build', ('save-build',))
        self.assertEqual([group.identifier for group in groups], ['available'])
        self.assertEqual(groups[0].commands, (self.build, self.save_build))

    def test_global_catalog_includes_searchable_insert_table_command(self):
        table_command = next(command for command in COMMANDS if command.identifier == 'insert-table')
        self.assertEqual(table_command.action_name, 'insert-table-dialog')
        self.assertEqual(table_command.category, 'LaTeX')
        self.assertEqual(search((table_command,), 'booktabs'), [table_command])
        self.assertEqual(search((table_command,), 'tabular'), [table_command])

    def test_global_catalog_includes_searchable_insert_snippet_command(self):
        snippet_command = next(
            command for command in COMMANDS if command.identifier == 'insert-snippet')
        self.assertEqual(snippet_command.action_name, 'insert-snippet-dialog')
        self.assertEqual(snippet_command.settings_shortcut_key, 'insert_snippet_dialog')
        self.assertEqual(search((snippet_command,), 'template'), [snippet_command])

    def test_global_catalog_includes_searchable_line_ending_commands(self):
        # 换行符入口必须真的接到已注册的动作上，否则面板里是一条灰掉的死命令。
        conversions = tuple(
            command for command in COMMANDS
            if command.identifier in ('convert-line-ending-lf', 'convert-line-ending-crlf'))
        self.assertEqual([command.action_name for command in conversions],
                         ['convert-line-ending-lf', 'convert-line-ending-crlf'])
        self.assertEqual([command.category for command in conversions], ['Edit', 'Edit'])
        lf, crlf = conversions
        self.assertEqual(search((lf, crlf), 'crlf'), [crlf])
        self.assertEqual(search((lf, crlf), 'windows'), [crlf])
        self.assertEqual(set(search((lf, crlf), 'eol')), {lf, crlf})
        actions_source = Path(
            os.path.join(REPO, 'setzer/workspace/actions/actions.py')).read_text(encoding='utf-8')
        for name in ('convert-line-ending-lf', 'convert-line-ending-crlf'):
            self.assertIn(f"self.add_action('{name}'", actions_source)
            self.assertIn(f"self.actions['{name}'].set_enabled(document_active)",
                          actions_source)

    def test_dialog_renders_groups_and_refreshes_shortcuts_while_open(self):
        source = Path(
            os.path.join(REPO, 'setzer/command_palette/dialog.py')).read_text(encoding='utf-8')

        self.assertIn("'recent': _('Recent Commands')", source)
        self.assertIn("'unavailable': _('Unavailable in Current Context')", source)
        self.assertIn("row.set_activatable(available)", source)
        self.assertIn("row.set_sensitive(False)", source)
        self.assertIn("Unavailable in the current document or view", source)
        self.assertIn("self.settings.connect('settings_changed', self._on_settings_changed)", source)
        self.assertIn("self.settings.disconnect(self._settings_handler)", source)

    def test_execute_refuses_disabled_action(self):
        self.assertFalse(self.catalog.execute(self.preferences))
        self.assertEqual(self.fake_preferences.activations, [])

    def test_highlight_query_words_normalizes_dedupes_and_sorts_longest_first(self):
        self.assertEqual(highlight_query_words('Sea search search'), ['search', 'sea'])
        self.assertEqual(highlight_query_words('PDF + export'), ['export', 'pdf'])
        self.assertEqual(highlight_query_words('   '), [])

    def test_highlight_words_bolds_title_matches_and_escapes_text(self):
        words = highlight_query_words('search')
        title = highlight_words(_('Search and Replace in Project'), words)
        self.assertEqual(title, '<b>Search</b> and Replace in Project')
        # 只按关键词命中的命令（如 Find ← keyword 'search'）不强造高亮。
        self.assertEqual(highlight_words(_('Find'), words), 'Find')
        self.assertEqual(highlight_words('A & B <c>', ['b']), 'A &amp; <b>B</b> &lt;c&gt;')
        self.assertEqual(highlight_words('Search', []), 'Search')

    def test_highlight_words_unescapes_help_index_entities_once(self):
        words = highlight_query_words('reserved')
        # 索引原文是 'Reserved characters'，含实体时先 unescape 再转义。
        markup = highlight_words('\\&amp; &amp; reserved', ['&', 'reserved'], unescape_html=True)
        self.assertEqual(markup, r'\<b>&amp;</b> <b>&amp;</b> <b>reserved</b>')
        self.assertEqual(words, ['reserved'])


class CommandPaletteHelpSourceTest(unittest.TestCase):
    '''帮助相关的两条命令 + 手册结果源。'''

    def test_help_commands_are_searchable_and_bound(self):
        open_help = next(
            command for command in COMMANDS if command.identifier == 'open-help')
        self.assertEqual(open_help.action_name, 'show-help')
        self.assertEqual(open_help.category, 'Help')
        # F1：settings 键是 'help'，不按 action 名推断（show_help 对不上）。
        self.assertEqual(open_help.settings_shortcut_key, 'help')
        self.assertEqual(search((open_help,), 'manual'), [open_help])

        peek = next(
            command for command in COMMANDS if command.identifier == 'command-help')
        self.assertEqual(peek.action_name, 'command-help')
        self.assertEqual(peek.settings_shortcut_key, 'command_help')
        self.assertEqual(search((peek,), 'cursor'), [peek])

    def test_help_page_results_wrap_and_truncate(self):
        rows = [['latex2e_8.html#tabular', 'tabular environment', 'tabular'],
                ['latex2e_8.html#align', 'align environment', 'eqnarray'],
                ['latex2e_8.html#math', 'math formulas', 'Math formulas']]
        pages = help_page_results(rows)
        self.assertEqual(pages[0], HelpPageDescriptor(
            'latex2e_8.html#tabular', 'tabular environment', 'tabular'))
        self.assertEqual(pages[0].identifier, 'help:latex2e_8.html#tabular')
        self.assertEqual(help_page_results(rows, limit=2), pages[:2])
        self.assertEqual(help_page_results(rows, limit=0), [])

    def test_exact_page_is_moved_first_without_duplicates(self):
        fuzzy = help_page_results([
            ['latex2e_8.html#index-_0026', '&amp;', 'tabular'],
            ['latex2e_8.html#index-tabular-environment', 'tabular environment', 'tabular'],
        ])
        exact = ['latex2e_8.html#index-tabular-environment',
                 'tabular environment', 'tabular']
        pages = prioritize_exact_page(fuzzy, exact, limit=5)
        self.assertEqual([page.uri_ending for page in pages], [
            'latex2e_8.html#index-tabular-environment',
            'latex2e_8.html#index-_0026',
        ])
        # 索引里没有同名页时保持模糊顺序。
        self.assertEqual(prioritize_exact_page(fuzzy, None, limit=5), fuzzy)
        self.assertEqual(prioritize_exact_page(fuzzy, exact, limit=1)[0].uri_ending,
                         'latex2e_8.html#index-tabular-environment')

    def test_dialog_renders_help_group_and_routes_selection_to_window(self):
        source = Path(
            os.path.join(REPO, 'setzer/command_palette/dialog.py')).read_text(
                encoding='utf-8')

        self.assertIn("'help': _('Help Pages')", source)
        self.assertIn('def search_help_pages(', source)
        self.assertIn('help_panel.search_pages(', source)
        self.assertIn('def create_help_row(', source)
        # 手册行与命令行共用同一套方向键选择序列。
        self.assertIn('self.command_rows.append(row)', source)
        self.assertIn('def open_help_page(', source)
        self.assertIn('self.workspace.open_help_window(page.uri_ending)', source)
        # 手册页不是 GAction，执行路径必须与 execute() 分开。
        self.assertIn("getattr(row, 'help_page', None)", source)


if __name__ == '__main__':
    unittest.main()
