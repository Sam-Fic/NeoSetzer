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

'''单元测试：helpers/install_guide 的按系统安装指引。

被测模块 gi-free，文案在调用时经 builtins._ 求值；注入恒等 _ 让断言
拿到原始 msgid（即英文文案）。平台通过 platform_name 注入，无需 mock
sys.platform。
'''

import builtins
import unittest

from setzer.helpers import install_guide, install_prompts


class _GettextMixin(unittest.TestCase):

    def setUp(self):
        self._original = getattr(builtins, '_', None)
        builtins._ = lambda text: text

    def tearDown(self):
        if self._original is None:
            del builtins._
        else:
            builtins._ = self._original


class TestHostSystem(unittest.TestCase):

    def test_known_platforms(self):
        self.assertEqual(install_guide.host_system('win32'), 'windows')
        self.assertEqual(install_guide.host_system('darwin'), 'macos')
        self.assertEqual(install_guide.host_system('linux'), 'linux')

    def test_unknown_platform_falls_back_to_linux(self):
        self.assertEqual(install_guide.host_system('freebsd13'), 'linux')

    def test_predicates(self):
        self.assertTrue(install_guide.is_windows('win32'))
        self.assertFalse(install_guide.is_windows('darwin'))
        self.assertTrue(install_guide.is_macos('darwin'))
        self.assertTrue(install_guide.is_linux('linux'))


class TestInterpreterMissingBody(_GettextMixin):

    def test_windows_gives_winget_not_apt(self):
        body = install_guide.interpreter_missing_body(
            'pdflatex', platform_name='win32')
        self.assertIn('winget install -e --id MiKTeX.MiKTeX', body)
        self.assertIn('miktex.org/download', body)
        self.assertIn('pdflatex', body)
        self.assertNotIn('sudo apt', body)

    def test_macos_gives_homebrew_not_apt(self):
        body = install_guide.interpreter_missing_body(
            'xelatex', platform_name='darwin')
        self.assertIn('brew install --cask mactex', body)
        self.assertIn('tug.org/mactex/', body)
        self.assertIn('xelatex', body)
        self.assertNotIn('sudo apt', body)

    def test_linux_keeps_distro_commands(self):
        body = install_guide.interpreter_missing_body(
            'pdflatex', platform_name='linux')
        self.assertIn('sudo apt install texlive-latex-base', body)
        self.assertIn('sudo dnf install texlive-scheme-medium', body)
        self.assertIn('sudo pacman -S texlive-core', body)

    def test_latexmk_windows_mentions_bundle_and_opt_out(self):
        body = install_guide.interpreter_missing_body(
            'latexmk', platform_name='win32')
        self.assertIn('MiKTeX includes latexmk', body)
        self.assertIn('turn off latexmk in Preferences', body)
        self.assertNotIn('sudo apt install latexmk', body)

    def test_latexmk_macos_mentions_bundle_and_opt_out(self):
        body = install_guide.interpreter_missing_body(
            'latexmk', platform_name='darwin')
        self.assertIn('MacTeX includes latexmk', body)
        self.assertIn('turn off latexmk in Preferences', body)
        self.assertNotIn('sudo apt install latexmk', body)

    def test_latexmk_linux_unchanged(self):
        body = install_guide.interpreter_missing_body(
            'latexmk', platform_name='linux')
        self.assertIn('sudo apt install latexmk', body)
        self.assertIn('sudo dnf install latexmk', body)
        self.assertIn('sudo pacman -S latexmk', body)


class TestMissingLatexNote(_GettextMixin):

    def test_windows_miktex(self):
        note = install_guide.missing_latex_note('win32')
        self.assertIn('winget install -e --id MiKTeX.MiKTeX', note)
        self.assertNotIn('en.wikibooks.org', note)

    def test_macos_mactex(self):
        note = install_guide.missing_latex_note('darwin')
        self.assertIn('brew install --cask mactex', note)
        self.assertNotIn('en.wikibooks.org', note)

    def test_linux_keeps_wikibooks_link(self):
        note = install_guide.missing_latex_note('linux')
        self.assertIn('en.wikibooks.org/wiki/LaTeX/Installation', note)

    def test_download_link_matches_note(self):
        cases = [
            ('win32', 'Download MiKTeX', 'https://miktex.org/download'),
            ('darwin', 'Download MacTeX', 'https://tug.org/mactex/'),
            ('linux', 'Get LaTeX', 'https://www.latex-project.org/get/'),
        ]
        for platform_name, label, url in cases:
            got_label, got_uri = install_guide.latex_download_link(platform_name)
            self.assertEqual(got_label, label)
            self.assertEqual(got_uri, url)


class TestAgentInstallPrompts(_GettextMixin):

    def test_common_contract_and_tool_specific_identifiers(self):
        cases = [
            (install_prompts.phitex, 'PhiTeX', 'phitex',
             'https://github.com/accl-kaust/PhiTeX'),
            (install_prompts.typst, 'Typst', 'typst',
             'https://github.com/typst/typst'),
            (install_prompts.tinymist, 'Tinymist', 'tinymist',
             'https://github.com/Myriad-Dreamin/tinymist'),
        ]
        for factory, name, executable, url in cases:
            prompt = factory()
            self.assertIn(name, prompt)
            self.assertIn(url, prompt)
            self.assertIn('`{}`'.format(executable), prompt)
            self.assertIn('system-wide or for the current user', prompt)
            self.assertIn('verify that it runs', prompt)
            self.assertIn('give the user the exact command to run', prompt)
            self.assertNotIn('no sudo', prompt)
        self.assertIn('Do not compile PhiTeX into NeoSetzer', install_prompts.phitex())
        self.assertNotIn('Do not compile PhiTeX', install_prompts.typst())

    def test_latex_prompt_contract(self):
        prompt = install_prompts.latex()
        for token in ('MiKTeX', 'MacTeX', 'TeX Live', 'pdflatex', 'xelatex',
                      'lualatex', 'latexmk', 'system-wide or for the current user',
                      'verify that each runs', 'give the user the exact command to run',
                      'Do not modify NeoSetzer itself.'):
            self.assertIn(token, prompt)

    def test_chktex_and_spellchecking_prompt_contract(self):
        chktex_prompt = install_prompts.chktex()
        for token in ('chktex', 'TeX distribution', 'system-wide or for the current user',
                      'verify that it runs', 'give the user the exact command to run',
                      'Do not modify NeoSetzer itself.'):
            self.assertIn(token, chktex_prompt)
        spell_prompt = install_prompts.spellchecking()
        for token in ('pyenchant', 'hunspell', 'import enchant',
                      'give the user the exact command to run',
                      'Do not modify NeoSetzer itself.'):
            self.assertIn(token, spell_prompt)

    def test_texwerk_prompt_allows_system_install_and_hands_off_commands(self):
        prompt = install_prompts.texwerk()
        self.assertIn(install_prompts.TEXWERK_URL, prompt)
        self.assertIn('system-wide or per-user', prompt)
        self.assertIn('give the user the exact command to run', prompt)
        self.assertNotIn('without sudo', prompt)
        self.assertIn('user-owned directory', prompt)


class TestOtherHints(_GettextMixin):

    def test_webkit_linux_keeps_gir_package(self):
        text = install_guide.missing_webkit_message('linux')
        self.assertIn('gir1.2-webkit-6.0', text)

    def test_webkit_windows_macos_avoid_linux_package(self):
        for platform_name in ('win32', 'darwin'):
            text = install_guide.missing_webkit_message(platform_name)
            self.assertIn('no embedded WebKit', text)
            self.assertNotIn('gir1.2-webkit-6.0', text)

    def test_terminal_linux_keeps_gnome_terminal(self):
        text = install_guide.missing_terminal_message('linux')
        self.assertIn('gnome-terminal / xterm', text)

    def test_terminal_windows_uses_windows_shells(self):
        text = install_guide.missing_terminal_message('win32')
        self.assertIn('wt.exe', text)
        self.assertNotIn('gnome-terminal', text)

    def test_terminal_macos_uses_item2(self):
        text = install_guide.missing_terminal_message('darwin')
        self.assertIn('iTerm2', text)
        self.assertNotIn('gnome-terminal', text)

    def test_tooltip_terminal_names_follow_platform(self):
        self.assertIn('gnome-terminal', install_guide.terminal_command_tooltip('linux'))
        self.assertIn('wt.exe', install_guide.terminal_command_tooltip('win32'))
        self.assertIn('iTerm2', install_guide.terminal_command_tooltip('darwin'))


if __name__ == '__main__':
    unittest.main()
