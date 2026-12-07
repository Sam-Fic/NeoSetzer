#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# This program is free software; you can redistribute it and/or modify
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

'''配置目录改名的一次性迁移（gi-free，可在无 GTK 环境下测试）。

品牌从 Setzer 改名为 NeoSetzer 后，两处用户目录发生改名：

- 配置目录：``~/.config/setzer/`` → ``~/.config/neosetzer/``
  （设置、工作区状态、自动保存副本、用户代码片段、自定义配色方案、
  用户拼写词典）
- 用户数据目录（随 app id 改名）：
  ``~/.local/share/org.cvfosammmm.Setzer/``（上游）
  → ``~/.local/share/org.cvfosammmm.NeoSetzer/``（v92）
  → ``~/.local/share/io.github.Sam_Fic.NeoSetzer/``（当前）
  （用户自定义 LaTeX 源模板）

两处都存放**用户数据**，不能改名了事，否则用户升级后看起来「配置全丢」。

迁移策略（复制而非移动）：

- **复制**而非移动：旧目录保留为备份，用户确认新版本运行正常后可自行删除。
  一旦移动，旧版本 NeoSetzer / 上游 Setzer 就再也读不到自己的配置了。
- 仅当**新目录尚不存在**时才迁移：新目录已存在说明用户已在新路径上使用过
  （或手动整理过），此时旧目录多半是历史残留，合并反而可能覆盖用户数据。
- 逐项复制而非整目录改名：旧目录可能混有已废弃的 .pickle 文件，整目录搬运
  会把它们一起带过去；这里只搬运当前版本仍在用的文件。
'''

import os
import shutil


#: 旧配置目录名（品牌改名前）。
LEGACY_CONFIG_DIRNAME = 'setzer'

#: 新配置目录名（品牌改名后）。
CONFIG_DIRNAME = 'neosetzer'

#: 历史 app id，从新到旧排列，决定用户数据目录名。
#: v92 用 ``.NeoSetzer``；品牌改名前（含上游 Setzer）是 ``.Setzer``。
LEGACY_APP_IDS = (
    'org.cvfosammmm.NeoSetzer',
    'org.cvfosammmm.Setzer',
)

#: 新 app id（io.github 命名空间）。
APP_ID = 'io.github.Sam_Fic.NeoSetzer'

#: 迁移时需要搬运的文件/子目录。
#:
#: 只列当前版本仍在读取的部分；旧的 .pickle（已被 JSON 取代）留在原处，
#: 不再搬运——它们只是历史备份，搬过去反而容易让人误以为还在生效。
MIGRATED_ENTRIES = (
    'settings.json',
    'workspace.json',
    'untitled',
    'autosave',
    'snippets',
    'themes',
    'spellchecking_pwl.txt',
)


def config_dirname():
    '''返回当前版本使用的配置目录名。'''
    return CONFIG_DIRNAME


def legacy_config_path(user_config_dir):
    '''返回旧配置目录的完整路径。'''
    return os.path.join(user_config_dir, LEGACY_CONFIG_DIRNAME)


def config_path(user_config_dir):
    '''返回新配置目录的完整路径。'''
    return os.path.join(user_config_dir, CONFIG_DIRNAME)


def legacy_user_data_paths(user_data_dir):
    '''按「新 → 旧」返回历史 app id 的用户数据目录。'''
    return [os.path.join(user_data_dir, legacy) for legacy in LEGACY_APP_IDS]


def legacy_user_data_path(user_data_dir):
    '''返回最近一个历史 app id 的用户数据目录（v92 的位置）。'''
    return legacy_user_data_paths(user_data_dir)[0]


def user_data_path(user_data_dir):
    '''返回新用户数据目录的完整路径（随 app id 改名）。'''
    return os.path.join(user_data_dir, APP_ID)


def migrate_config_dir(user_config_dir, log=None):
    '''把旧配置目录的内容迁移到新目录。

    返回迁移的条目名列表（空列表表示无需迁移或无法迁移）。

    仅在「旧目录存在且新目录不存在」时执行；新目录已存在时不动任何东西，
    避免覆盖用户在新路径上的数据。迁移采用复制，旧目录原样保留。
    '''
    legacy = legacy_config_path(user_config_dir)
    target = config_path(user_config_dir)

    if not os.path.isdir(legacy):
        return []
    # 新目录已存在：用户已在新路径上使用过，不合并。
    if os.path.exists(target):
        return []

    migrated = []
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as error:
        if log is not None:
            log('Could not create config directory {}: {}'.format(target, error))
        return []

    for entry in MIGRATED_ENTRIES:
        source = os.path.join(legacy, entry)
        destination = os.path.join(target, entry)
        if not os.path.exists(source):
            continue
        # 目标已存在同名条目时跳过：宁可少搬也不要覆盖。
        if os.path.exists(destination):
            continue
        try:
            if os.path.isdir(source):
                shutil.copytree(source, destination)
            else:
                shutil.copy2(source, destination)
            migrated.append(entry)
        except OSError as error:
            if log is not None:
                log('Could not migrate {}: {}'.format(source, error))

    if migrated and log is not None:
        log('Migrated config from {} to {}: {}'.format(
            legacy, target, ', '.join(migrated)))

    return migrated


def migrate_user_data_dir(user_data_dir, log=None):
    '''把旧用户数据目录（随 app id 改名）的内容迁移到新目录。

    返回迁移的条目名列表（空列表表示无需迁移或无法迁移）。

    旧目录（``org.cvfosammmm.NeoSetzer/`` 或上游的
    ``org.cvfosammmm.Setzer/``）下只有用户自定义的 LaTeX 源模板
    （``document-templates/``），是用户自己写的内容——丢了就是真丢。

    按「新 → 旧」找第一个存在的历史目录；新目录已存在则不合并。
    '''
    target = user_data_path(user_data_dir)

    # 新目录已存在：用户已在新路径上使用过，不合并。
    if os.path.exists(target):
        return []

    legacy = None
    for candidate in legacy_user_data_paths(user_data_dir):
        if os.path.isdir(candidate):
            legacy = candidate
            break
    if legacy is None:
        return []

    migrated = []
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as error:
        if log is not None:
            log('Could not create user data directory {}: {}'.format(target, error))
        return []

    for entry in os.listdir(legacy):
        source = os.path.join(legacy, entry)
        destination = os.path.join(target, entry)
        if os.path.exists(destination):
            continue
        try:
            if os.path.isdir(source):
                shutil.copytree(source, destination)
            else:
                shutil.copy2(source, destination)
            migrated.append(entry)
        except OSError as error:
            if log is not None:
                log('Could not migrate {}: {}'.format(source, error))

    if migrated and log is not None:
        log('Migrated user data from {} to {}: {}'.format(
            legacy, target, ', '.join(migrated)))

    return migrated


def migrate_or_resolve_config_folder(user_config_dir, log=None):
    '''返回配置目录路径，必要时先完成一次性迁移。

    这是给应用入口用的便捷包装：先尝试迁移旧目录，再返回新目录路径。
    迁移失败（权限不足等）时仍返回新目录路径——目录不存在时后续写入会
    自动创建，用户最坏情况是「设置回到默认值」，不会因此启动失败。
    '''
    migrate_config_dir(user_config_dir, log=log)
    return config_path(user_config_dir)
