#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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

import datetime
import os.path


# 可保存文档类型 → 默认扩展名。未知类型（如 .cls/.sty 对应的 'other'）不补。
SAVE_EXTENSIONS = {'latex': '.tex', 'bibtex': '.bib', 'typst': '.typ'}


def get_save_extension(document_type):
    '''返回文档类型对应的保存扩展名，未知类型返回空串。'''
    return SAVE_EXTENSIONS.get(document_type, '')


def _sanitize_save_stem(display_name):
    '''把标签名清洗成可用作文件基名的文本。

    自动保存恢复可能把完整路径写进 displayname，所以先取 basename；标签名里
    的空格会变成下划线（LaTeX 工程对带空格的文件名不友好），非字母数字字符
    统一替换为下划线，并去掉首尾的点/下划线/连字符避免生成隐藏文件。
    '''
    if not display_name:
        return ''

    name = os.path.basename(display_name)
    base, extension = os.path.splitext(name)
    if extension.casefold() in SAVE_EXTENSIONS.values():
        name = base

    stem = ''.join(
        character if character.isalnum() or character in '_-.' else '_'
        for character in name
    )
    while '__' in stem:
        stem = stem.replace('__', '_')
    return stem.strip('._-')


def make_default_save_name(display_name, document_type, today=None):
    '''生成未保存文档“另存为”时的默认文件名：日期_标签名.扩展名。'''
    extension = get_save_extension(document_type)
    stem = _sanitize_save_stem(display_name) or 'Untitled'
    if not extension:
        return stem

    date_prefix = (today or datetime.date.today()).strftime('%Y_%m_%d')
    return '{}_{}{}'.format(date_prefix, stem, extension)


def ensure_save_extension(filename, document_type):
    '''文件名没有扩展名时按文档类型补上；显式输入的其他扩展名保留。'''
    extension = get_save_extension(document_type)
    if not filename or not extension:
        return filename

    filename_root, current_extension = os.path.splitext(filename)
    if current_extension == '.':
        # 用户只留下一个尾点：去掉后再补，避免 "foo..tex" 或 Windows 尾点问题。
        filename = filename_root
    elif current_extension:
        return filename

    return filename + extension


def get_abspath(filename, dirname):

    if os.path.isabs(filename):
        return filename
    else:
        return os.path.normpath(os.path.join(dirname, filename))


def get_abspath_with_fallback(filename, dirname, fallback_dirname=None):
    '''按当前文件目录解析，主候选不存在时再试项目根目录。

    LaTeX 的 \\input / \\includegraphics 等既可相对包含它的文件，也可相对
    编译器工作目录（主文档目录）解析。只有回退候选真实存在时才切换，避免
    把真正缺失的文件悄悄报成另一个路径。
    '''
    if os.path.isabs(filename):
        return os.path.normpath(filename)
    if not dirname:
        return os.path.normpath(filename)

    primary = os.path.normpath(os.path.join(dirname, filename))
    if fallback_dirname and not os.path.exists(primary):
        if os.path.abspath(fallback_dirname) != os.path.abspath(dirname):
            fallback = os.path.normpath(os.path.join(fallback_dirname, filename))
            if os.path.exists(fallback):
                return fallback
    return primary


def get_relative_path(filename, base_dir):
    '''把 filename 表示成相对 base_dir 的路径。

    调用方（各右键菜单的「复制相对路径」）需要的是「能直接粘进文档的文本」，
    因此无可用的基准目录、或路径跨盘无法相对化（Windows 上 os.path.relpath
    抛 ValueError）时，回退成原样的绝对路径，而不是报错或给出空串。
    '''

    if not filename or not base_dir:
        return filename
    try:
        return os.path.relpath(filename, base_dir)
    except ValueError:
        return filename


