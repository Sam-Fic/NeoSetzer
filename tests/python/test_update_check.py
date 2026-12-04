#!/usr/bin/env python3
# coding: utf-8
#
# 更新检查的纯逻辑测试：版本解析/比较、24h 节流与 1h 退避、Release JSON
# 校验、URL 白名单、请求体大小上限。全部 gi-free，CI 无显示直接跑。

import json
import unittest
from pathlib import Path

from setzer.helpers import update_check


class VersionKeyTest(unittest.TestCase):

    def test_plain_and_prefixed(self):
        self.assertEqual(update_check.version_key('91'), (91,))
        self.assertEqual(update_check.version_key('v91'), (91,))
        self.assertEqual(update_check.version_key(' V91.2 '), (91, 2))

    def test_invalid(self):
        for value in ('', 'v', 'v92-beta', '91.beta', None, 92):
            self.assertEqual(update_check.version_key(value), ())


class IsNewerTest(unittest.TestCase):

    def test_newer(self):
        self.assertTrue(update_check.is_newer('v92', '91'))
        self.assertTrue(update_check.is_newer('91.10', '91.9'))
        self.assertTrue(update_check.is_newer('92.0.1', '92'))

    def test_not_newer(self):
        self.assertFalse(update_check.is_newer('v91', '91'))
        self.assertFalse(update_check.is_newer('91.0', '91'))
        self.assertFalse(update_check.is_newer('90', '91'))
        self.assertFalse(update_check.is_newer('', '91'))
        self.assertFalse(update_check.is_newer('v92', ''))


class ShouldCheckTest(unittest.TestCase):

    def test_never_checked(self):
        self.assertTrue(update_check.should_check(1000, 0, 0))

    def test_within_success_window(self):
        now = 100 * 24 * 60 * 60
        self.assertFalse(update_check.should_check(now, now - 23 * 3600, now - 23 * 3600))

    def test_success_window_elapsed(self):
        now = 100 * 24 * 60 * 60
        self.assertTrue(update_check.should_check(now, now - 24 * 3600, now - 24 * 3600))

    def test_failure_backoff(self):
        now = 100 * 24 * 60 * 60
        self.assertFalse(update_check.should_check(now, 0, now - 30 * 60))
        self.assertTrue(update_check.should_check(now, 0, now - 60 * 60))

    def test_clock_moved_back(self):
        now = 1000
        self.assertTrue(update_check.should_check(now, now + 500, now + 500))


class SafeReleaseUrlTest(unittest.TestCase):

    def test_accepts_repo_release(self):
        url = 'https://github.com/Sam-Fic/NeoSetzer/releases/tag/v92'
        self.assertEqual(update_check.safe_release_url(url), url)

    def test_rejects_other_destinations(self):
        for url in (
            'http://github.com/Sam-Fic/NeoSetzer/releases/tag/v92',
            'https://github.com.evil.com/Sam-Fic/NeoSetzer/releases/tag/v92',
            'https://gitlab.com/Sam-Fic/NeoSetzer/releases/tag/v92',
            'https://github.com/other/NeoSetzer/releases/tag/v92',
            'https://github.com/Sam-Fic/NeoSetzer/issues',
            None,
        ):
            self.assertEqual(update_check.safe_release_url(url),
                             update_check.RELEASES_URL)


class ParseReleaseTest(unittest.TestCase):

    def test_valid_payload(self):
        release = update_check.parse_release({
            'tag_name': 'v92',
            'name': 'NeoSetzer 92',
            'html_url': 'https://github.com/Sam-Fic/NeoSetzer/releases/tag/v92',
            'draft': False,
            'prerelease': False,
        })
        self.assertEqual(release['version'], 'v92')
        self.assertEqual(release['name'], 'NeoSetzer 92')
        self.assertEqual(release['url'],
                         'https://github.com/Sam-Fic/NeoSetzer/releases/tag/v92')

    def test_name_falls_back_to_tag(self):
        release = update_check.parse_release({
            'tag_name': 'v92',
            'name': '',
            'html_url': 'https://github.com/Sam-Fic/NeoSetzer/releases/tag/v92',
        })
        self.assertEqual(release['name'], 'v92')

    def test_rejects_draft_prerelease_and_bad_tag(self):
        base = {'tag_name': 'v92',
                'html_url': 'https://github.com/Sam-Fic/NeoSetzer/releases/tag/v92'}
        self.assertIsNone(update_check.parse_release(dict(base, draft=True)))
        self.assertIsNone(update_check.parse_release(dict(base, prerelease=True)))
        self.assertIsNone(update_check.parse_release(dict(base, tag_name='nightly')))
        self.assertIsNone(update_check.parse_release(dict(base, tag_name=None)))
        self.assertIsNone(update_check.parse_release([]))
        self.assertIsNone(update_check.parse_release(None))


class FakeResponse:

    def __init__(self, body):
        self.body = body
        self.closed = False

    def read(self, size):
        return self.body[:size]

    def close(self):
        self.closed = True


class FetchLatestReleaseTest(unittest.TestCase):

    def _fetch(self, body, max_bytes=1024):
        response = FakeResponse(body)
        release = update_check.fetch_latest_release(
            urlopen=lambda request, timeout: response, max_bytes=max_bytes)
        return release, response

    def test_valid_response(self):
        release, response = self._fetch(json.dumps({
            'tag_name': 'v92',
            'name': 'NeoSetzer 92',
            'html_url': 'https://github.com/Sam-Fic/NeoSetzer/releases/tag/v92',
        }).encode('utf-8'))
        self.assertEqual(release['version'], 'v92')
        self.assertTrue(response.closed)

    def test_malformed_json(self):
        release, _ = self._fetch(b'{not json')
        self.assertIsNone(release)

    def test_oversized_response(self):
        release, _ = self._fetch(b'x' * 100, max_bytes=8)
        self.assertIsNone(release)

    def test_network_error(self):
        def failing_urlopen(request, timeout):
            raise OSError('offline')
        self.assertIsNone(update_check.fetch_latest_release(urlopen=failing_urlopen))


class NoGtkImportTest(unittest.TestCase):

    def test_helper_stays_gi_free(self):
        source = (Path(update_check.__file__)).read_text(encoding='utf-8')
        self.assertNotIn('import gi', source)


if __name__ == '__main__':
    unittest.main()
