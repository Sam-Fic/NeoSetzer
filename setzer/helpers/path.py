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
import os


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


def collapse_home(path):
    '''把用户主目录前缀缩写成「~」，用于界面展示。

    展示给用户的路径不得露出 /home/<user> 这样的主目录前缀（规范见
    docs/ui-guidelines.md §8.5）。tooltip 等供定位/复制的完整路径不受此
    约束。非前缀路径、空值与非字符串原样返回。
    '''
    if not isinstance(path, str) or not path:
        return path
    home = os.path.expanduser('~')
    if not home or home == '~':
        return path
    if path == home:
        return '~'
    if path.startswith(home + os.sep):
        return '~' + path[len(home):]
    return path


def display_relpath(filename, common_dir):
    '''以 common_dir 为基准的展示相对路径，主目录一侧补回「~」前缀。

    同名文件消歧会裁掉公共前缀（先例：标签页标题）；公共目录恰好是主
    目录（或其祖先）时，裁掉的是 /home/<user> 本身，标题会以 Desktop/
    裸开头甚至露出 home/<user>（规范见 docs/ui-guidelines.md §8.5）。
    此时主目录内的文件改从 ~ 起展示；公共目录在主目录之内或之外时，
    裁掉的根不涉及主目录，维持普通 relpath 行为。
    '''
    home = os.path.expanduser('~')
    if (home and home != '~'
            and location_contains(common_dir, home)
            and location_contains(home, filename)):
        return os.path.join('~', os.path.relpath(filename, home))
    return os.path.relpath(filename, common_dir)


# ---- 可信项目 / 仓库位置 -------------------------------------------------
#
# 旧版本只存路径字符串，语义始终是「精确匹配」。新版本可存
# {'path': ..., 'recursive': bool}，让用户明确选择是否包含子目录。
# 所有判断都先做 realpath：符号链接路径不能因为写法不同而绕过信任，也不
# 能让同一条目在列表里重复出现。

def normalize_location(path):
    if not isinstance(path, str) or not path.strip():
        return None
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(
            os.path.expanduser(path))))
    except (OSError, ValueError):
        return None


def location_contains(parent, child):
    '''child 是否等于 parent 或位于其子树内（按路径段比较）。'''
    parent_real = normalize_location(parent)
    child_real = normalize_location(child)
    if parent_real is None or child_real is None:
        return False
    try:
        return os.path.commonpath((parent_real, child_real)) == parent_real
    except ValueError:
        # Windows 不同盘符没有共同路径。
        return False


def parse_trusted_location(entry):
    '''返回 (规范化路径, recursive)；损坏或空条目返回 None。'''
    if isinstance(entry, str):
        path = entry
        recursive = False
    elif isinstance(entry, dict):
        path = entry.get('path')
        recursive = entry.get('recursive', False)
        if not isinstance(recursive, bool):
            return None
    else:
        return None
    path = normalize_location(path)
    if path is None:
        return None
    return path, recursive


def trusted_location_path(entry):
    parsed = parse_trusted_location(entry)
    return parsed[0] if parsed is not None else None


def is_location_trusted(entries, cwd, project_root=None):
    '''判断信任条目是否覆盖实际执行目录 cwd。

    精确条目可直接匹配 cwd，也可匹配包含 cwd 的 project_root：旧配置只
    记录主文档目录，子文件自身目录不同，但仍属于同一项目。project_root
    必须确实是 cwd 的祖先，不能让位于项目外的文档用一条指向受信任主文档
    的 magic comment 把自己的外部 cwd 一并放行。递归条目直接按 cwd 子树
    判断，因此同样不会跨出项目边界。
    '''
    cwd_real = normalize_location(cwd)
    root_real = normalize_location(project_root)
    if cwd_real is None and root_real is not None:
        cwd_real = root_real
    if cwd_real is None:
        return False
    root_covers_cwd = (root_real is not None
                       and location_contains(root_real, cwd_real))
    for entry in entries or []:
        parsed = parse_trusted_location(entry)
        if parsed is None:
            continue
        trusted_path, recursive = parsed
        if recursive:
            if location_contains(trusted_path, cwd_real):
                return True
        elif trusted_path == cwd_real:
            return True
        elif root_covers_cwd and trusted_path == root_real:
            return True
    return False


def add_trusted_location(entries, path, recursive=False):
    '''幂等追加 / 更新条目并归并该路径的重复项。

    只有范围确实改变或存在重复项时才换成字典；单个旧字符串且范围不变时
    原样保留，避免无意义地改写用户配置。
    '''
    normalized = normalize_location(path)
    if normalized is None:
        return list(entries or [])
    result = []
    first_index = None
    effective_recursive = bool(recursive)
    for entry in entries or []:
        parsed = parse_trusted_location(entry)
        if parsed is None or parsed[0] != normalized:
            result.append(entry)
            continue
        effective_recursive = effective_recursive or parsed[1]
        if first_index is None:
            first_index = len(result)
            result.append(entry)
        # 后续重复项丢弃；任一已有递归授权都不能被本次默认的精确添加降级。
    if first_index is None:
        result.append({'path': normalized, 'recursive': bool(recursive)})
    else:
        first = result[first_index]
        if parse_trusted_location(first)[1] != effective_recursive:
            result[first_index] = {
                'path': normalized, 'recursive': effective_recursive}
    return result


def remove_trusted_location(entries, path):
    normalized = normalize_location(path)
    if normalized is None:
        return list(entries or [])
    return [entry for entry in (entries or [])
            if (parse_trusted_location(entry) or (None, False))[0] != normalized]


def set_trusted_location_recursive(entries, path, recursive):
    '''修改已有条目的范围并合并该路径的重复项；路径不存在时不创建。'''
    normalized = normalize_location(path)
    if normalized is None:
        return list(entries or [])
    result = []
    updated = False
    for entry in entries or []:
        parsed = parse_trusted_location(entry)
        if parsed is None or parsed[0] != normalized:
            result.append(entry)
            continue
        if updated:
            continue
        updated = True
        result.append({'path': parsed[0], 'recursive': bool(recursive)})
    return result


def choose_trust_project_root(configured_folder=None, root_document_dir=None,
                              magic_root_dir=None, build_document_dir=None,
                              git_root=None, document_dir=None):
    '''按「具体项目优先于 Git 大仓」选择信任项目目录。

    所有参数都可以是 None；只做路径规范化，不访问文件系统。显式工程边界
    （Open Folder / build.json）最优先，其次是真正的 Root / 构建主文档，
    然后才是当前文档声明的 magic root，避免把章节自身目录误当项目根。
    '''
    candidates = (
        configured_folder, root_document_dir, build_document_dir,
        magic_root_dir, git_root, document_dir,
    )
    for candidate in candidates:
        normalized = normalize_location(candidate)
        if normalized is not None:
            return normalized
    return None


