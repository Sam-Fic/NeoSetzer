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

'''第一方自更新检查的纯逻辑：版本解析、节流判定、Release JSON 解析。

刻意不依赖 gi，便于在无 GTK 的 unittest 环境直接测试。

范围边界：只查询 NeoSetzer 自己的 GitHub Release，不下载安装包、不发送
遥测，也不查询任何第三方工具的版本。PhiTeX 等第三方版本信息仍由各自
的 CLI 负责（见 phitex_session.py 中的策略注释）。
'''

import json
import os
import re
import sys
import urllib.parse
import urllib.request


REPO_OWNER = 'Sam-Fic'
REPO_NAME = 'NeoSetzer'
RELEASES_URL = 'https://github.com/{}/{}/releases'.format(REPO_OWNER, REPO_NAME)
API_URL = 'https://api.github.com/repos/{}/{}/releases/latest'.format(
    REPO_OWNER, REPO_NAME)

CHECK_INTERVAL_S = 24 * 60 * 60
RETRY_INTERVAL_S = 60 * 60
REQUEST_TIMEOUT_S = 8
MAX_RESPONSE_BYTES = 1024 * 1024

ALLOWED_HOSTS = frozenset(('github.com', 'www.github.com'))
_RELEASE_PATH_PREFIX = '/{}/{}/releases/'.format(REPO_OWNER, REPO_NAME)
_VERSION_PATTERN = re.compile(r'^[vV]?(\d+(?:\.\d+)*)$')
# 自动检查失败时界面保持静默；排查 TLS/网络问题时设该变量看 stderr。
_DEBUG = bool(os.environ.get('SETZER_UPDATE_DEBUG', ''))


def _timestamp(value):
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def version_key(text):
    '''把 ``91`` / ``v91`` / ``91.10`` 解析为可比较的整数元组。

    后缀（``v92-beta``）或非数字文本返回空元组，调用方据此视为"版本未知"，
    宁可放弃比较也不要把预发布标签误判成正式版本。
    '''
    if not isinstance(text, str):
        return ()
    match = _VERSION_PATTERN.match(text.strip())
    if match is None:
        return ()
    return tuple(int(part) for part in match.group(1).split('.'))


def is_newer(candidate, local):
    '''candidate 是否严格新于 local；任一版本无法解析时为 False。'''
    candidate_key = version_key(candidate)
    local_key = version_key(local)
    if not candidate_key or not local_key:
        return False
    length = max(len(candidate_key), len(local_key))
    padded_candidate = candidate_key + (0,) * (length - len(candidate_key))
    padded_local = local_key + (0,) * (length - len(local_key))
    return padded_candidate > padded_local


def should_check(now, last_success, last_attempt):
    '''是否应发起自动检查。

    成功检查决定 24 小时节奏；失败尝试只做 1 小时退避，避免离线启动后
    一整天都不再重试。时钟回拨时视为到期，防止时间戳把功能永久锁死。
    '''
    now = _timestamp(now)
    last_success = _timestamp(last_success)
    last_attempt = _timestamp(last_attempt)
    if last_success <= 0 and last_attempt <= 0:
        return True
    if now < last_success or now < last_attempt:
        return True
    return (now - last_success >= CHECK_INTERVAL_S
            and now - last_attempt >= RETRY_INTERVAL_S)


def safe_release_url(candidate):
    '''只允许指回本仓库 Releases 的 https URL，其余一律回退到发布列表页。'''
    if not isinstance(candidate, str):
        return RELEASES_URL
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError:
        return RELEASES_URL
    if parsed.scheme != 'https':
        return RELEASES_URL
    if (parsed.hostname or '').lower() not in ALLOWED_HOSTS:
        return RELEASES_URL
    if not parsed.path.startswith(_RELEASE_PATH_PREFIX):
        return RELEASES_URL
    return candidate


def parse_release(payload):
    '''校验 GitHub ``releases/latest`` 响应，返回最小发布信息。'''
    if not isinstance(payload, dict):
        return None
    if payload.get('draft') or payload.get('prerelease'):
        return None
    tag = payload.get('tag_name')
    if not isinstance(tag, str):
        return None
    tag = tag.strip()
    if not version_key(tag):
        return None
    name = payload.get('name')
    if not isinstance(name, str) or not name.strip():
        name = tag
    return {
        'version': tag,
        'url': safe_release_url(payload.get('html_url')),
        'name': name.strip(),
    }


def fetch_latest_release(user_agent='NeoSetzer', urlopen=None,
                         timeout=REQUEST_TIMEOUT_S,
                         max_bytes=MAX_RESPONSE_BYTES):
    '''同步 GET GitHub Releases API；任何失败都返回 None。

    该函数在工作线程中调用，必须自行吞掉所有异常：全局 threading.excepthook
    会把未捕获的线程异常升级成阻塞错误对话框。
    '''
    if urlopen is None:
        urlopen = urllib.request.urlopen
    request = urllib.request.Request(API_URL, headers={
        'User-Agent': user_agent,
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    try:
        response = urlopen(request, timeout=timeout)
        try:
            data = response.read(max_bytes + 1)
        finally:
            close = getattr(response, 'close', None)
            if close is not None:
                close()
        if len(data) > max_bytes:
            return None
        payload = json.loads(data.decode('utf-8'))
        return parse_release(payload)
    except Exception as error:
        if _DEBUG and sys.stderr is not None:
            print('[update_check] {}: {}'.format(type(error).__name__, error),
                  file=sys.stderr)
        return None
