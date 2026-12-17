#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk
from gi.repository import Adw

from setzer.app.ui_zoom import UIZoomManager

from setzer.dialogs.document_wizard.pages.page import Page, PageView
from setzer.helpers import clamp as clamp_tiers
from setzer.dialogs.document_wizard import page_map
from setzer.app.service_locator import ServiceLocator
import setzer.widgets.async_svg.async_svg as async_svg

import os


class DocumentClassPage(Page):

    def __init__(self, current_values):
        self.current_values = current_values
        self.view = DocumentClassPageView()

    def _sync_document_class_selection(self, current_row):
        # 两个分组各是一个 ListBox，GTK 的单选语义只在列表内部生效。
        # 直接遍历原有行并取消其它类，避免依赖信号参数与保存对象的身份，
        # 也避免 get_selected_rows() 返回的包装对象丢失自定义属性。
        document_class = current_row.document_class
        self.view.list = current_row.get_parent()
        for other_class, other_row in self.view.list_rows.items():
            if other_class != document_class:
                other_row.get_parent().unselect_row(other_row)

    def observe_view(self):
        # Adw.breakpoint_add() 只保存弱引用、不接管 breakpoint 生命周期；不持有
        # 引用的话它会在本方法返回后立刻被回收，断点永远不会生效。
        self.layout_breakpoint = self.view.layout_breakpoint

        def row_selected(box, row, user_data=None):
            if row is None or not hasattr(row, 'document_class'):
                return
            self._sync_document_class_selection(row)
            document_class = row.document_class
            self.current_values['document_class'] = document_class
            self.view.preview_container.set_visible_child_name(document_class)

        def template_selected(combo, pspec):
            # 索引 0 为"不加载"；其余对应已保存模板。
            selected = combo.get_selected()
            if selected == 0 or selected == Gtk.INVALID_LIST_POSITION:
                return
            name = self.view.template_names[selected - 1]
            if self.controller.apply_template(name):
                # apply_template 已刷新各页控件；跳到通用设置页并刷新预览。
                self.controller.goto_page(page_map.GENERAL_PAGE_INDEX)

        for group_list in self.view.group_lists:
            group_list.connect('row-selected', row_selected)
        self.view.templates_combo.connect('notify::selected', template_selected)

    def load_presets(self, presets):
        try:
            row = self.view.list_rows[presets['document_class']]
        except (TypeError, KeyError):
            row = self.view.list_rows[self.current_values['document_class']]
        row.get_parent().select_row(row)
        # select_row 对已选中的行不会再次发出 row-selected；恢复预设时
        # 也要主动清掉另一组可能残留的选择。
        self._sync_document_class_selection(row)
        self.view.preview_container.set_visible_child_name(row.document_class)

    def on_activation(self):
        # 进入文档类页时刷新向导预设下拉。
        if getattr(self, 'controller', None) is not None:
            self.view.set_templates(list(self.controller.get_templates().keys()))
        # 此列表决定后续页面和生成结果，必须是键盘流程中的首个控件。
        self.view.list.grab_focus()


class DocumentClassPageView(PageView):

    # 双栏并排所需的最小内容宽度：348（列表）+ 366（预览）+ 24（间距）= 738。
    # 840px 对话框可用内容约 800px，能并排；对话框被缩窄（如 510px 时内容
    # 视口仅 426px）时，这个宽度放不下任何一行，双栏会直接溢出视口，因此
    # 内容宽低于该值时改为纵向堆叠（预览跟在列表下方）。
    # 视口宽度 = 断点 + 本页左右的 12px 边距，因此这里加回边距。
    # 必须精确：低于阈值却没触发重排时，横向滚动已关闭（见 wrap_content），
    # 右侧内容会被裁掉。
    WIDE_LAYOUT_MIN_WIDTH = 348 + 366 + 24 + 24

    def __init__(self):
        PageView.__init__(self)

        self.headerbar_subtitle = _('Step 1: Choose a Document Class')

        self.list_rows = dict()
        self.group_lists = list()
        self.group_headings = list()
        self.class_groups_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        class_groups = [
            (_('Common document classes'), [
                ('article', _('Article')), ('report', _('Report')),
                ('book', _('Book')), ('letter', _('Letter')),
                ('beamer', _('Beamer')),]),
            (_('Advanced KOMA-Script classes'), [
                ('scrartcl', _('KOMA-Script Article (scrartcl)')),
                ('scrreprt', _('KOMA-Script Report (scrreprt)')),
                ('scrbook', _('KOMA-Script Book (scrbook)')),
                ('scrlttr2', _('KOMA-Script Letter (scrlttr2)')),]),
        ]
        for group_title, classes in class_groups:
            # 分组标题是普通的标题标签，而不是塞进 ListBox 的行——这样它才真正
            # 是“标题”，不会跟列表项在滚动 / 样式上混在一起。
            heading = Gtk.Label(label=group_title)
            heading.set_xalign(0)
            heading.add_css_class('heading')
            heading.set_margin_top(UIZoomManager.scale_px(12))
            heading.set_margin_bottom(UIZoomManager.scale_px(6))

            group_list = Gtk.ListBox()
            # BROWSE 不允许通过 unselect_row/unselect_all 清空已有选择，
            # 因而无法清除另一分组的旧选中项；SINGLE 允许临时空选择。
            group_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
            group_list.set_size_request(UIZoomManager.scale_px(348), -1)
            group_list.set_can_focus(True)
            group_list.add_css_class('boxed-list')
            # 当前文档类指示用统一的半透明 accent 选中样式。
            group_list.add_css_class('accent-selection')
            for document_class, title in classes:
                row = Adw.ActionRow()
                row.set_title(title)
                row.document_class = document_class
                self.list_rows[document_class] = row
                group_list.append(row)
            group_list.set_vexpand(False)

            self.group_headings.append(heading)
            self.group_lists.append(group_list)
            self.class_groups_box.append(heading)
            self.class_groups_box.append(group_list)

        # 初始使用首个分组；选中文档类后，list 会跟随到其所在分组。
        self.list = self.group_lists[0]
        self.list.set_can_focus(True)

        self.preview_container = Gtk.Stack()
        self.preview_container.set_size_request(UIZoomManager.scale_px(366), -1)
        self.preview_data = list()
        self.preview_data.append({'name': 'article', 'image': 'article1.svg', 'text': _('<b>Article:</b>  For articles in scientific journals, term papers, handouts, short reports, …\n\nThis class on its own is pretty simplistic and is often used as a starting point for more custom layouts.')})
        self.preview_data.append({'name': 'book', 'image': 'book1.svg', 'text': _('<b>Book:</b>  For actual books containing many chapters and sections')})
        self.preview_data.append({'name': 'report', 'image': 'report1.svg', 'text': _('<b>Report:</b>  For longer reports and articles containing more than one chapter, small books, thesis')})
        self.preview_data.append({'name': 'letter', 'image': 'letter1.svg', 'text': _('<b>Letter:</b>  For writing letters')})
        self.preview_data.append({'name': 'beamer', 'image': 'beamer1.svg', 'text': _('<b>Beamer:</b>  A class for making presentation slides with LaTeX.\n\nThere are many predefined presentation styles.')})
        # KOMA-Script 类复用对应标准类缩略图，仅文案不同（报告 #4）。
        self.preview_data.append({'name': 'scrartcl', 'image': 'article1.svg', 'text': _('<b>Scrartcl:</b>  KOMA-Script replacement for the article class. Adds many customizations and sensible defaults.')})
        self.preview_data.append({'name': 'scrreprt', 'image': 'report1.svg', 'text': _('<b>Scrreprt:</b>  KOMA-Script replacement for the report class')})
        self.preview_data.append({'name': 'scrbook', 'image': 'book1.svg', 'text': _('<b>Scrbook:</b>  KOMA-Script replacement for the book class')})
        self.preview_data.append({'name': 'scrlttr2', 'image': 'letter1.svg', 'text': _('<b>Scrlttr2:</b>  KOMA-Script letter class with advanced features for address, date, and subject layout')})
        for item in self.preview_data:
            # 预览图只给首选尺寸（74% 宽度、262 高），最小宽度为 0：堆叠后
            # 预览铺满整行，图随列宽放大到 74%，同时窄屏下不会被 374px 的
            # 最小宽度撑破视口。
            image = async_svg.AsyncSvg(
                os.path.join(ServiceLocator.get_resources_path(),
                             'document_wizard', item['image']),
                374, 262, min_width=0)
            image.set_hexpand(True)
            image.set_margin_bottom(UIZoomManager.scale_px(6))

            label = Gtk.Label()
            label.set_markup(item['text'])
            label.set_xalign(0)
            label.set_wrap(True)
            label.set_margin_start(UIZoomManager.scale_px(6))
            label.set_margin_end(UIZoomManager.scale_px(6))

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.append(image)
            box.append(label)

            self.preview_container.add_named(box, item['name'])

        # 向导设置预设（不是模板）：下拉加载已保存的命名预设。
        # 真正的“模板”是 Templates 文件夹里的 .tex 文件，入口在菜单的
        # “New Document from Template…”——两者不可混称。
        self.group_templates = Adw.PreferencesGroup()
        self.group_templates.set_title(_('Presets'))
        self.templates_combo = Adw.ComboRow()
        self.templates_combo.set_title(_('Load preset'))
        # 空状态说明：只有先保存过命名预设，这里才会有选项。
        self.templates_combo.set_tooltip_text(_(
            'Shows your saved presets. Use the ⋮ menu → “Save as Preset” '
            'to add one — otherwise only “None” is listed.'))
        self.templates_combo.set_model(Gtk.StringList())  # 占位，on_activation 填充
        self.template_names = list()
        self.group_templates.add(self.templates_combo)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(18))
        self.inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(24))
        self.inner.append(self.class_groups_box)
        self.inner.append(self.preview_container)
        self.content.append(self.inner)
        self.content.append(self.group_templates)

        # 把内容放入滚动容器（ScrolledWindow + Clamp），这样 Step 1 的高度也被
        # 收进和其它步骤一致的 520px 对话框高度，内容超长时滚动而不是撑大窗口。
        # WIDE 档（760）让并排的文档类列表（348）+ 预览（366）+ 间距 24
        # （共 738）刚好在 840px 对话框里并排；窄于该宽度时 _update_layout
        # 把双栏改为纵向堆叠，而不是让固定宽度的两栏溢出视口。
        self.append(self.wrap_content(
            self.content,
            maximum_size=clamp_tiers.WIDE,
            tightening_threshold=clamp_tiers.WIDE_THRESHOLD,
            minimum_size=self.WIDE_LAYOUT_MIN_WIDTH))

        # 断点挂在本页上，条件里的宽度就是本页（即滚动视口）的分配宽度。
        # 贴到 Clamp 上不行：Clamp 在最小宽度下同样会被钉到 738，永远不触发。
        # BreakpointSet 不抢布局（Gtk.Widget 无 layout manager 时照常走 GTK
        # 默认分配），只负责在阈值内切换 inner 的方向。
        self.layout_breakpoint = Adw.Breakpoint.new(
            Adw.BreakpointCondition.new_length(
                Adw.BreakpointConditionLengthType.MAX_WIDTH,
                self.WIDE_LAYOUT_MIN_WIDTH, Adw.LengthUnit.PX))
        self.layout_breakpoint.add_setter(
            self.inner, 'orientation', Gtk.Orientation.VERTICAL)
        # 堆叠后预览铺满整行，覆盖列表宽度，不再固定 366px（否则窄屏下
        # 预览仍会比视口宽）。breakpoint 撤销时 Adw 会自动恢复原值。
        self.layout_breakpoint.add_setter(
            self.preview_container, 'size-request', -1)
        self.add_breakpoint(self.layout_breakpoint)

    def set_templates(self, names):
        '''用已保存模板名填充下拉；索引 0 为"不加载"。'''
        self.template_names = list(names)
        model = Gtk.StringList()
        model.append(_('None'))
        for name in self.template_names:
            model.append(name)
        self.templates_combo.set_model(model)
        self.templates_combo.set_selected(0)
