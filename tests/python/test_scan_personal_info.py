# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
"""个人信息扫描器的单测。

扫描器在 scripts/dev/ 下，不在 setzer 包里，所以按路径 importlib 加载。
"""
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
SCRIPT = os.path.join(REPO_ROOT, 'scripts', 'dev', 'scan_personal_info.py')


def _load():
    spec = importlib.util.spec_from_file_location('scan_personal_info', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scan = _load()


class HomeUsernameRuleTest(unittest.TestCase):
    def test_real_username_is_reported(self):
        hits = scan.Scanner().scan_line('a.py', 1, "p = '/home/sam/paper.tex'")
        self.assertEqual([h.rule for h in hits], ['HOME_USERNAME'])

    def test_generic_username_is_allowed(self):
        self.assertEqual(
            scan.Scanner().scan_line('a.py', 1, "p = '/home/user/a.tex'"), [])

    def test_placeholder_dots_are_not_a_username(self):
        self.assertEqual(scan.Scanner().scan_line('a.py', 1, '/Users/...'), [])

    def test_windows_home_is_reported(self):
        hits = scan.Scanner().scan_line('a.py', 1, r'C:\Users\sam\notes.tex')
        self.assertEqual([h.rule for h in hits], ['HOME_USERNAME'])

    def test_home_username_is_skipped_in_allowlisted_path(self):
        scanner = scan.Scanner()
        self.assertEqual(
            scanner.scan_line('data/resources/help/x.html', 1, '/home/jim'), [])


class ContactRuleTest(unittest.TestCase):
    def test_cn_mobile_is_reported(self):
        hits = scan.Scanner().scan_line('a.py', 1, 'phone 13800138000')
        self.assertEqual([h.rule for h in hits], ['CN_MOBILE'])

    def test_cn_id_is_reported(self):
        hits = scan.Scanner().scan_line('a.py', 1, 'id 11010519491231002X')
        self.assertEqual([h.rule for h in hits], ['CN_ID'])

    def test_public_email_is_reported(self):
        hits = scan.Scanner().scan_line('a.py', 1, 'mail samfic@foxmail.com')
        self.assertEqual([h.rule for h in hits], ['EMAIL'])

    def test_example_email_is_allowed(self):
        self.assertEqual(
            scan.Scanner().scan_line('a.py', 1, 'user@example.com'), [])

    def test_email_in_allowlisted_path_is_skipped(self):
        scanner = scan.Scanner()
        self.assertEqual(scanner.scan_line('AUTHORS.md', 1, 'user@qq.com'), [])
        self.assertEqual(scanner.scan_line('po/zh_CN.po', 1, 'user@qq.com'), [])

    def test_extra_allowlist_suppresses_email(self):
        scanner = scan.Scanner(extra_allowlist=['docs/*.md'])
        self.assertEqual(scanner.scan_line('docs/x.md', 1, 'person@qq.com'), [])
        self.assertNotEqual(scanner.scan_line('src/x.py', 1, 'person@qq.com'), [])

    def test_allowed_email_is_not_reported(self):
        # 刻意公开的联系方式（打包元数据里的 Maintainer 之类）不该每次都拦
        scanner = scan.Scanner(allowed_emails=['maintainer@example.net'])
        self.assertEqual(
            scanner.scan_line('debian/control', 1, 'M: a <maintainer@example.net>'), [])
        self.assertNotEqual(
            scanner.scan_line('debian/control', 1, 'M: a <other@somemail.net>'), [])

    def test_git_remote_style_is_not_an_email(self):
        scanner = scan.Scanner()
        self.assertEqual(
            scanner.scan_line('config', 1, 'url = https://git@github.com/u/r.git'), [])

    def test_code_hosting_domain_is_allowed(self):
        scanner = scan.Scanner()
        self.assertEqual(scanner.scan_line('a.ts', 1, 'x@github.com'), [])

    def test_npm_style_name_at_version_is_not_an_email(self):
        self.assertEqual(
            scan.Scanner().scan_line('a.py', 1, 'react@19.0.0'), [])

    def test_icon_filename_is_not_an_email(self):
        self.assertEqual(
            scan.Scanner().scan_line('a.py', 1, '0@-symbolic.svg'), [])

    def test_reserved_example_domain_is_allowed(self):
        scanner = scan.Scanner()
        self.assertEqual(
            scanner.scan_line('a.py', 1, 'hello@northstar.example'), [])
        self.assertEqual(
            scanner.scan_line('a.py', 1, 'pass@proxy.example.com'), [])


class SecretRuleTest(unittest.TestCase):
    def test_github_token_is_reported(self):
        hits = scan.Scanner().scan_line('a.py', 1, 'ghp_' + 'a' * 36)
        self.assertIn('SECRET', [h.rule for h in hits])

    def test_private_key_block_is_reported(self):
        hits = scan.Scanner().scan_line(
            'a.py', 1, '-----BEGIN RSA PRIVATE KEY-----')
        self.assertIn('SECRET', [h.rule for h in hits])

    def test_placeholder_secret_is_allowed(self):
        self.assertEqual(
            scan.Scanner().scan_line(
                'a.py', 1, 'password = "placeholder-value-here"'), [])

    def test_word_shaped_test_fixture_is_not_a_secret(self):
        # 测试套件里满是 secret = "refresh-coalesce-secret" 这类夹具，
        # 按真凭据报会把警告淹掉。
        self.assertEqual(
            scan.Scanner().scan_line(
                'a.py', 1, 'secret: "refresh-coalesce-secret"'), [])

    def test_high_entropy_value_is_a_secret(self):
        hits = scan.Scanner().scan_line(
            'a.py', 1, 'apiKey = "Xy9kQ2mB7vN4pL8sT3wR6zY1c5dH0gJ"')
        self.assertIn('SECRET', [h.rule for h in hits])

    def test_secret_is_reported_even_in_allowlisted_path(self):
        scanner = scan.Scanner()
        hits = scanner.scan_line('AUTHORS.md', 1, 'ghp_' + 'b' * 36)
        self.assertIn('SECRET', [h.rule for h in hits])


class PrivatePatternTest(unittest.TestCase):
    def test_literal_pattern_is_reported(self):
        scanner = scan.Scanner([('literal', '真实项目名')])
        hits = scanner.scan_line('a.py', 1, "project = '真实项目名'")
        self.assertEqual([h.rule for h in hits], ['PRIVATE'])

    def test_regex_pattern_is_reported(self):
        scanner = scan.Scanner([('regex', re.compile(r'真实\w+'))])
        hits = scanner.scan_line('a.py', 1, 'x = 真实项目名')
        self.assertEqual([h.rule for h in hits], ['PRIVATE'])

    def test_missing_pattern_file_yields_nothing(self):
        self.assertEqual(scan.load_private_patterns('/nonexistent/file'), [])

    def test_comments_and_blank_lines_are_ignored(self):
        with open('/tmp/ns-test-patterns.txt', 'w', encoding='utf-8') as handle:
            handle.write('# 注释\n\n真实项目名\n')
        patterns = scan.load_private_patterns('/tmp/ns-test-patterns.txt')
        self.assertEqual(patterns, [('literal', '真实项目名')])


class OnlyPublishedTest(unittest.TestCase):
    def test_repo_without_remote_is_not_published(self):
        # 纯本地仓库没有发布通道，钩子不该拦它
        self.assertFalse(scan.repo_has_remote(None))
        self.assertFalse(scan.repo_has_remote('/nonexistent-repo-dir'))

    def test_only_published_skips_local_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'init', '-q', tmp], check=True)
            self.assertFalse(scan.repo_has_remote(tmp))
            self.assertEqual(scan.main(['--staged', '--only-published']), 0)

    def test_only_published_scans_repo_with_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'init', '-q', tmp], check=True)
            subprocess.run(['git', '-C', tmp, 'remote', 'add', 'origin',
                            'https://example.invalid/x.git'], check=True)
            self.assertTrue(scan.repo_has_remote(tmp))


class RepoExemptTest(unittest.TestCase):
    def test_exempt_repo_skips_private_patterns(self):
        scanner = scan.Scanner([('literal', '真实项目名')], exempt_private=True)
        self.assertEqual(scanner.scan_line('a.py', 1, 'x = 真实项目名'), [])

    def test_non_exempt_repo_still_reports(self):
        scanner = scan.Scanner([('literal', '真实项目名')])
        self.assertNotEqual(scanner.scan_line('a.py', 1, 'x = 真实项目名'), [])

    def test_exempt_repo_still_reports_credentials(self):
        # 整仓豁免只放过私密词表，凭据照拦
        scanner = scan.Scanner(exempt_private=True)
        hits = scanner.scan_line('a.py', 1, 'ghp_' + 'a' * 36)
        self.assertIn('SECRET', [h.rule for h in hits])

    def test_exempt_marker_detection(self):
        self.assertFalse(scan.repo_is_exempt(None))
        self.assertFalse(scan.repo_is_exempt('/nonexistent-repo-dir'))


class DiffParsingTest(unittest.TestCase):
    def test_added_lines_are_parsed_with_line_numbers(self):
        diff = (
            'diff --git a/a.py b/a.py\n'
            '--- a/a.py\n'
            '+++ b/a.py\n'
            '@@ -1,0 +2,2 @@\n'
            '+first\n'
            '+second\n'
        )
        self.assertEqual(list(scan.parse_added_lines(diff)),
                         [('a.py', 2, 'first'), ('a.py', 3, 'second')])

    def test_removed_lines_are_not_yielded(self):
        diff = (
            'diff --git a/a.py b/a.py\n'
            '--- a/a.py\n'
            '+++ b/a.py\n'
            '@@ -1,1 +1,1 @@\n'
            '-gone\n'
            '+kept\n'
        )
        self.assertEqual(list(scan.parse_added_lines(diff)),
                         [('a.py', 1, 'kept')])


if __name__ == '__main__':
    unittest.main()
