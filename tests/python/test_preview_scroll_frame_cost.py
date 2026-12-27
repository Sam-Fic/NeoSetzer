#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''跳转动画的每帧成本回归。

滚动时每帧都在做的事，落在「整幅画布重绘」上的那些才是掉帧主因：

- 超扫范围：动画期间扩到覆盖整条路径 → 起点重绘一次就够，动画全程
  都是纯纹理平移；
- 纹理到达时的重绘：动画期间合并成最多每 60ms 一次；
- 页码徽章定位：坐标只随布局变，滚动时位置不变 → 不再每帧 Fixed.move
  （那会让画布尺寸的 Overlay/Fixed 每帧重新布局）。

方法体经 AST 提取 exec，注入轻量桩，不依赖 GTK 显示。
'''

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
PRESENTER = ROOT / 'setzer' / 'document' / 'preview' / 'preview_presenter.py'
VIEW = ROOT / 'setzer' / 'document' / 'preview' / 'preview_viewgtk.py'


def _load(path, class_name, method_name, namespace=None):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    ns = dict(namespace or {})
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), 'exec'), ns)
    return ns[method_name]


class OverscanTest(unittest.TestCase):
    '''超扫范围：动画期间覆盖整条路径，其余时候保持一个视口。'''

    def setUp(self):
        self.method = _load(PRESENTER, 'PreviewPresenter', '_overscan_height')

    def _presenter(self, anim_target=None):
        presenter = SimpleNamespace()
        if anim_target is not None:
            presenter._anim_target_y = lambda: anim_target
        return presenter

    def test_without_animation_overscan_is_one_viewport(self):
        presenter = self._presenter()
        self.assertEqual(self.method(presenter, 800.0, 0.0), 800.0)

    def test_animation_covers_the_whole_path(self):
        '''动画期间超扫覆盖起点到终点的整段，动画途中不再需要补绘。'''
        presenter = self._presenter(anim_target=2400.0)
        overscan = self.method(presenter, 800.0, 0.0)
        self.assertGreaterEqual(overscan, 2400.0 + 800.0)

    def test_overscan_is_capped_for_very_long_jumps(self):
        '''超长跳转不能无限扩超扫：单帧要画的页太多反而更慢。'''
        presenter = self._presenter(anim_target=100000.0)
        overscan = self.method(presenter, 800.0, 0.0)
        self.assertLessEqual(overscan, 4.0 * 800.0)


class BadgePositionCacheTest(unittest.TestCase):
    '''页码徽章定位缓存：坐标不变就不重复 move。'''

    def setUp(self):
        self.method = _load(VIEW, 'PreviewView',
                            '_update_indicator_button_positions')

    def _view(self):
        moves = []
        layout = SimpleNamespace(
            canvas_width=1200.0,
            get_horizontal_margin=lambda width: 20.0,
            get_page_top=lambda index: 100.0 * index)
        button = SimpleNamespace(_badge_width=40.0, page=None,
                                set_page_number=lambda number: None)
        revealer = SimpleNamespace(_setzer_indicator_revealed=True,
                                  set_reveal_child=lambda value: None)
        view = SimpleNamespace(
            _page_indicator_buttons=[button],
            _page_indicator_revealers=[revealer],
            get_viewport_width=lambda: 800.0,
            content=SimpleNamespace(
                move_overlay_widget=lambda widget, x, y: moves.append((x, y))))
        return view, layout, moves

    def test_same_layout_moves_badge_only_once(self):
        '''滚动时坐标没变：第二次调用不应再动 Fixed（每帧重排大画布）。'''
        view, layout, moves = self._view()
        self.method(view, [3], layout)
        self.method(view, [3], layout)
        self.assertEqual(len(moves), 1)

    def test_new_layout_moves_badge_again(self):
        view, layout, moves = self._view()
        self.method(view, [3], layout)
        self.method(view, [3], SimpleNamespace(
            canvas_width=1200.0,
            get_horizontal_margin=lambda width: 20.0,
            get_page_top=lambda index: 120.0 * index))
        self.assertEqual(len(moves), 2)


class TextureRedrawCoalesceTest(unittest.TestCase):
    '''动画期间纹理到达的重绘要合并，不要每帧重画整幅画布。'''

    def setUp(self):
        self.method = _load(PRESENTER, 'PreviewPresenter',
                            'on_rendered_pages_changed')

    def _presenter(self, anim_target=None):
        draws = []
        scheduled = []
        presenter = SimpleNamespace(
            view=SimpleNamespace(
                drawing_area=SimpleNamespace(
                    queue_draw=lambda: draws.append(True))),
            _selection_overlay_cache={},
            _synctex_overlay_cache={},
            _search_overlay_cache={},
            _block_overlay_cache={},
            _area_overlay_cache={},
            _diff_overlay_cache={},
            _schedule_anim_redraw=lambda: scheduled.append(True))
        if anim_target is not None:
            presenter._anim_target_y = lambda: anim_target
        return presenter, draws, scheduled

    def test_during_animation_redraw_is_coalesced(self):
        presenter, draws, scheduled = self._presenter(anim_target=1000.0)
        self.method(presenter, SimpleNamespace(rendered_pages={}))
        self.assertEqual(draws, [])
        self.assertEqual(len(scheduled), 1)

    def test_without_animation_redraw_is_immediate(self):
        presenter, draws, scheduled = self._presenter()
        self.method(presenter, SimpleNamespace(rendered_pages={}))
        self.assertEqual(len(draws), 1)
        self.assertEqual(scheduled, [])


if __name__ == '__main__':
    unittest.main()
