#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.zoom_css（应用缩放的「非文字量」样式表生成）。
#
# 覆盖：
# - 100% 必须返回空串（不装 provider ⇒ 与未启用缩放零差异）；
# - 图标 px 取整规则、下限保护、非法倍率防御；
# - font-size 的 pt/em/% 不镜像（gtk-xft-dpi 已放大），避免双重缩放；
# - `*` 兜底排最前、自研声明后置且去重（特异性覆盖关系与源样式一致）；
# - 自研样式表解析：注释/at-rule/@import 的干扰与选择器白名单；
# - 守卫：data/resources/style_gtk.css 里每个可镜像的 -gtk-icon-size 声明
#   都必须被解析到（运行时镜像依赖它，漏一条该处图标就不随缩放）。

import os.path
import unittest

from setzer.helpers import zoom_css


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
APP_CSS_PATH = os.path.join(REPO_ROOT, 'data', 'resources', 'style_gtk.css')


class TestScaledSize(unittest.TestCase):

    def test_rounds_to_nearest_int_px(self):
        self.assertEqual(zoom_css.scaled_size(16, 1.1), 18)       # 17.6
        self.assertEqual(zoom_css.scaled_size(32, 1.1), 35)       # 35.2
        self.assertEqual(zoom_css.scaled_size(14, 1.1), 15)       # 15.4
        self.assertEqual(zoom_css.scaled_size(16, 1.21), 19)      # 19.36

    def test_floor_at_one_pixel(self):
        self.assertEqual(zoom_css.scaled_size(8, 0.01), 1)

    def test_non_numeric_level_returns_base(self):
        self.assertEqual(zoom_css.scaled_size(16, 'broken'), 16)
        self.assertEqual(zoom_css.scaled_size(16, None), 16)


class TestBuildCss(unittest.TestCase):

    def test_default_level_returns_empty(self):
        self.assertEqual(zoom_css.build_css(1.0), '')
        self.assertEqual(zoom_css.build_css(1.0, (('.x', 'font-size', 0.9),)), '')

    def test_garbage_levels_return_empty(self):
        for level in (0, -1, None, 'x', float('nan'), float('inf')):
            self.assertEqual(zoom_css.build_css(level), '', msg=repr(level))

    def test_wildcard_fallback_is_first_rule(self):
        # `*` 兜底必须排在所有具体选择器之前：同一 provider 内特异性靠后置覆盖
        lines = zoom_css.build_css(1.5).splitlines()
        self.assertTrue(lines[0].startswith('* {'))

    def test_all_theme_rules_present_and_scaled(self):
        css = zoom_css.build_css(2.0)
        for selector, base_px in zoom_css.THEME_ICON_SIZE_RULES:
            self.assertIn(
                '{} {{ -gtk-icon-size: {}px; }}'.format(selector, base_px * 2), css)

    def test_every_generated_selector_is_plain(self):
        # 生成表里不能混进 at-rule 头/注释/花括号：非法选择器会让整表解析失败
        for line in zoom_css.build_css(1.331).splitlines():
            selector = line.split('{')[0].strip()
            self.assertNotIn('@', selector)
            self.assertNotIn('}', selector)
            self.assertNotIn('/*', selector)

    def test_font_size_declarations_are_not_mirrored(self):
        # em / pt 随 gtk-xft-dpi 缩放；这里不能再用 calc 乘一次
        css = zoom_css.build_css(1.1, (('.drop-label', 'font-size', 1.1),))
        self.assertNotIn('.drop-label', css)
        self.assertNotIn('calc(', css)

    def test_app_declaration_replaces_same_selector_theme_rule(self):
        # 同一 (选择器, 属性) 只出一份：自研值优先，且不重复输出主题项
        css = zoom_css.build_css(
            2.0, (('*', '-gtk-icon-size', 24.0),))
        self.assertEqual(css.count('* {'), 1)
        self.assertIn('* { -gtk-icon-size: 48px; }', css)

    def test_app_rules_come_after_theme_fallback(self):
        css = zoom_css.build_css(2.0, (('.big image', '-gtk-icon-size', 48.0),))
        self.assertLess(css.index('* {'), css.index('.big image {'))


class TestParseDeclarations(unittest.TestCase):

    def test_parses_icon_px_only(self):
        found = zoom_css.parse_scalable_declarations(
            '.a image { -gtk-icon-size: 48px; }\n'
            '.b { font-size: 0.9em; color: red; }')
        self.assertEqual(found, [('.a image', '-gtk-icon-size', 48.0)])

    def test_ignores_unsupported_units(self):
        # font-size 的 pt/em/% 随 gtk-xft-dpi 放大，px 字号则交给
        # scale_css_lengths 整表处理，都不进图标镜像表
        self.assertEqual(zoom_css.parse_scalable_declarations('.a { font-size: 0.9em; }'), [])
        self.assertEqual(zoom_css.parse_scalable_declarations('.a { font-size: 15px; }'), [])
        self.assertEqual(zoom_css.parse_scalable_declarations('.a { font-size: larger; }'), [])
        self.assertEqual(zoom_css.parse_scalable_declarations('.a { -gtk-icon-size: inherit; }'), [])

    def test_comments_with_at_mentions_do_not_break_parsing(self):
        # style_gtk.css 里真有这种注释（「不依赖 @media prefers-contrast」）
        found = zoom_css.parse_scalable_declarations(
            '/* 不依赖 @media prefers-contrast: more 触发 */\n.a { -gtk-icon-size: 16px; }')
        self.assertEqual(found, [('.a', '-gtk-icon-size', 16.0)])

    def test_at_rule_blocks_are_skipped(self):
        # at-rule 内的声明带条件，无条件镜像会改变语义 ⇒ 整块丢弃
        found = zoom_css.parse_scalable_declarations(
            '@media (prefers-contrast: more) { .dark-only { font-size: 0.9em } }\n'
            '.plain { -gtk-icon-size: 16px }')
        self.assertEqual(found, [('.plain', '-gtk-icon-size', 16.0)])

    def test_at_statement_lines_are_skipped(self):
        found = zoom_css.parse_scalable_declarations(
            '@import url("other.css");\n.a { -gtk-icon-size: 32px }')
        self.assertEqual(found, [('.a', '-gtk-icon-size', 32.0)])

    def test_selector_whitespace_is_normalized(self):
        found = zoom_css.parse_scalable_declarations(
            '.a\n    > .b {\n  -gtk-icon-size: 16px;\n}')
        self.assertEqual(found, [('.a > .b', '-gtk-icon-size', 16.0)])

    def test_real_app_css_is_fully_covered(self):
        # 守卫：样式表里每条可镜像声明都必须被解析到（漏一条 = 该处不随缩放）
        if not os.path.exists(APP_CSS_PATH):
            self.skipTest('style_gtk.css 不在仓库预期位置')
        with open(APP_CSS_PATH, encoding='utf-8') as handle:
            text = handle.read()
        expected = [
            (selector.strip(), prop, float(value))
            for selector, body in _flat_blocks(text)
            for prop, value in _declarations(body)
            if selector.strip() and not _inside_at_rule(text, selector)]
        found = zoom_css.parse_scalable_declarations(text)
        self.assertTrue(found, '解析结果为空，说明解析器已失效')
        self.assertEqual(sorted(found), sorted(expected))


def _flat_blocks(css_text):
    """独立实现的参考解析（不复用被测代码）：顶层块 → (选择器, 声明文本)。"""
    import re
    stripped = re.sub(r'/\*.*?\*/', ' ', css_text, flags=re.S)
    blocks = []
    for match in re.finditer(r'([^{}]+)\{([^{}]*)\}', stripped):
        selector = re.sub(r'\s+', ' ', match.group(1)).strip()
        blocks.append((selector, match.group(2)))
    return blocks


def _declarations(body):
    import re
    out = []
    for match in re.finditer(r'(-gtk-icon-size)\s*:\s*([0-9]*\.?[0-9]+)px\b', body):
        out.append((match.group(1), match.group(2)))
    return out


def _inside_at_rule(css_text, selector):
    """参考实现的粗判：选择器文本自带 at-rule 头 ⇒ 属于 at-rule 内。"""
    return '@' in selector


class TestScaleCssLengths(unittest.TestCase):
    '''整表几何量缩放：主题与自研样式表的 px 字面值按倍率放大。'''

    def test_scales_px_and_rounds(self):
        css = zoom_css.scale_css_lengths(
            'button { min-height: 24px; padding: 5px 10px; border-radius: 9px; }',
            1.5)
        self.assertIn('min-height: 36px;', css)
        self.assertIn('padding: 8px 15px;', css)      # 7.5→8, 15
        self.assertIn('border-radius: 14px;', css)    # 13.5→14

    def test_scales_negative_and_preserves_zero(self):
        css = zoom_css.scale_css_lengths(
            '.a { margin-left: -1px; margin-top: 0px; outline-offset: -1.5px; }', 1.5)
        self.assertIn('margin-left: -2px;', css)
        self.assertIn('margin-top: 0px;', css)
        self.assertIn('outline-offset: -2px;', css)

    def test_symmetric_negative_margin_keeps_positive_floor(self):
        # 空符号网格：-3px 边距 + min-width 6px 的地板乘 1.5 后不得变成负值
        css = zoom_css.scale_css_lengths(
            '.symbols-flowbox { margin-left: -3px; margin-right: -3px; '
            'min-width: 6px; }', 1.5)
        self.assertIn('margin-left: -4px;', css)
        self.assertIn('margin-right: -4px;', css)
        self.assertIn('min-width: 9px;', css)

    def test_tiny_nonzero_px_has_one_pixel_floor(self):
        css = zoom_css.scale_css_lengths('.a { border-width: 0.5px; }', 1.1)
        self.assertIn('border-width: 1px;', css)

    def test_leaves_pt_font_sizes_and_percent_em_rem_untouched(self):
        # pt / em / % 已随 gtk-xft-dpi 放大，再乘会双重缩放（11pt 96→144
        # 实测宽 90→130px）；只有 CSS px 需要几何镜像
        css = zoom_css.scale_css_lengths(
            '.large-title { font-size: 24pt; } '
            '.t { font-size: 181%; } .e { font-size: 0.75rem; } '
            '.m { padding: 1em; }', 1.5)
        self.assertIn('font-size: 24pt;', css)
        self.assertIn('font-size: 181%;', css)
        self.assertIn('font-size: 0.75rem;', css)
        self.assertIn('padding: 1em;', css)

    def test_strings_urls_comments_untouched(self):
        css = zoom_css.scale_css_lengths(
            '.a { content: "8px"; background: url(img-8px.png); /* 8px */ } '
            '.b { padding: 8px; }', 1.5)
        self.assertIn('content: "8px";', css)
        self.assertIn('url(img-8px.png)', css)
        self.assertIn('/* 8px */', css)
        self.assertIn('padding: 12px;', css)

    def test_define_color_is_stripped_but_geometry_kept(self):
        # 颜色继续由原主题（及动态强调色）决定；缩放副本只负责几何量
        css = zoom_css.scale_css_lengths(
            '@define-color accent_bg_color #3584e4;\n'
            'button { color: @accent_bg_color; min-height: 24px; }', 1.5)
        self.assertNotIn('@define-color', css)
        self.assertIn('min-height: 36px;', css)
        self.assertIn('color: @accent_bg_color;', css)

    def test_scales_inside_media_and_calc(self):
        css = zoom_css.scale_css_lengths(
            '@media (prefers-contrast: more) { .a { min-height: 24px; } }\n'
            '.b { width: calc(100% - 8px); }', 1.5)
        self.assertIn('@media (prefers-contrast: more)', css)
        self.assertIn('min-height: 36px;', css)
        self.assertIn('calc(100% - 12px)', css)

    def test_default_and_bad_levels_return_empty(self):
        for level in (1.0, 0, -1, None, 'x', float('nan'), float('inf')):
            self.assertEqual(
                zoom_css.scale_css_lengths('.a { min-height: 24px; }', level),
                '', repr(level))
        self.assertEqual(zoom_css.scale_css_lengths('', 1.5), '')
        self.assertEqual(zoom_css.scale_css_lengths(None, 1.5), '')

    def test_real_theme_like_css_stays_parseable_by_structure(self):
        # 花括号配平/引号不破损的粗检：大段真实样式缩放后结构不变
        if not os.path.exists(APP_CSS_PATH):
            self.skipTest('style_gtk.css 不在仓库预期位置')
        with open(APP_CSS_PATH, encoding='utf-8') as handle:
            text = handle.read()
        scaled = zoom_css.scale_css_lengths(text, 1.5)
        self.assertTrue(scaled)
        self.assertEqual(scaled.count('{'), text.count('{'))
        self.assertEqual(scaled.count('}'), text.count('}'))
        self.assertIn('min-height: 51px;', scaled)  # 34px × 1.5


class TestResolveResourceUrls(unittest.TestCase):
    '''主题副本脱离 gresource 装载，相对 url() 必须补成绝对 URI。'''

    def test_relative_asset_urls_become_resource_uris(self):
        css = zoom_css.resolve_resource_urls(
            'check:checked { -gtk-icon-source: -gtk-recolor(url("assets/check-symbolic.svg")); }',
            '/org/gnome/Adwaita/styles')
        self.assertIn(
            'url("resource:///org/gnome/Adwaita/styles/assets/check-symbolic.svg")', css)

    def test_absolute_and_data_urls_are_untouched(self):
        original = ('a { background: url("https://x/y.png"); } '
                    'b { background: url(data:image/png;base64,AAAA); } '
                    'c { background: url("/abs.png"); }')
        self.assertEqual(
            zoom_css.resolve_resource_urls(original, '/org/gnome/Adwaita/styles'),
            original)

    def test_unquoted_relative_url_is_rewritten(self):
        css = zoom_css.resolve_resource_urls(
            'a { background: url(assets/bullet-symbolic.svg); }', '/org/x')
        self.assertIn('url("resource:///org/x/assets/bullet-symbolic.svg")', css)


if __name__ == '__main__':
    unittest.main()
