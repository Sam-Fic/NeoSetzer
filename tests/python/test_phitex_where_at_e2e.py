#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''真实 PhiTeX session 的 `where --at` 与 synctex view 对拍（慢测试）。

跳过：缺 phitex/pdflatex/synctex，或设了 NEOSETZER_SKIP_SLOW。
'''

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

TEX = r'''\documentclass{article}
\begin{document}
Hello world.
Second paragraph with words.
\section{Test}
Section text here.
\end{document}
'''

LINES = (3, 4, 6)


def run(command, cwd, timeout=30):
    return subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True,
                          timeout=timeout)


def last_json(text):
    for line in reversed((text or '').splitlines()):
        line = line.strip()
        if line.startswith('{'):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def synctex_box(text):
    values = {}
    for key in ('Page', 'h', 'v', 'W', 'H'):
        match = re.search(r'^%s:([-0-9.]+)$' % key, text or '', re.MULTILINE)
        if match is None:
            return None
        values[key] = float(match.group(1))
    return values


@unittest.skipUnless(
    not os.environ.get('NEOSETZER_SKIP_SLOW')
    and shutil.which('phitex') and shutil.which('pdflatex')
    and shutil.which('synctex'),
    'needs phitex, pdflatex and synctex (or NEOSETZER_SKIP_SLOW)')
class WhereAtEndToEndTest(unittest.TestCase):

    def test_where_at_matches_synctex(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'main.tex'), 'w',
                      encoding='utf-8') as handle:
                handle.write(TEX)
            os.makedirs(os.path.join(tmp, 'out'))
            pid = None
            try:
                started = run(
                    ['phitex', 'session', 'start', '--timeout', '1m',
                     'main.tex', '--', '--exact', '--synctex',
                     '-o', 'out'],
                    tmp, timeout=120)
                match = re.search(r'(?:started|running) pid (\d+)',
                                  started.stdout or '')
                self.assertIsNotNone(match, started.stdout)
                pid = match.group(1)

                for line in LINES:
                    where = run(
                        ['phitex', 'session', 'where', '--at',
                         '{}:{}'.format(os.path.join(tmp, 'main.tex'), line),
                         '--json', '--timeout', '5s', '--context', '0',
                         '--session', pid],
                        tmp)
                    payload = last_json(where.stdout)
                    self.assertIsNotNone(
                        payload, 'line {}: {}'.format(line, where.stdout))
                    view = run(
                        ['synctex', 'view', '-i',
                         '{}:1:main.tex'.format(line),
                         '-o', os.path.join(tmp, 'out', 'main.pdf'),
                         '-d', os.path.join(tmp, 'out')],
                        tmp)
                    box = synctex_box(view.stdout)
                    if box is None:
                        continue
                    x0, y0, x1, y1 = payload['bbox']
                    self.assertEqual(payload['page'], int(box['Page']))
                    self.assertAlmostEqual(x0, box['h'], delta=2.0)
                    # synctex 的 v 是下缘距页顶，y 轴向上。
                    self.assertAlmostEqual(y0, box['v'] - box['H'], delta=3.0)
            finally:
                if pid is not None:
                    run(['phitex', 'session', 'stop', '-y', '--session', pid],
                        tmp, timeout=30)


if __name__ == '__main__':
    unittest.main()
