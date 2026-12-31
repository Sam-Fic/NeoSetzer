#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''本机 TeXWerk 服务端的发现、沙箱化启动与生命周期管理（不依赖 gi）。

不移动、不复制用户的项目目录：
外层 bubblewrap 建立独立挂载与 PID 命名空间，在其中用 tmpfs 建一个最小
根文件系统，只挂载系统目录、TeXWerk checkout（只读）和 node 二进制；再把
用户原项目 bind-mount 成 <ns_dir>/root/<project_id> 传给 TeXWerk 作为项目
根目录。对 TeXWerk 来说这是 rootDir 下的一级真实目录；对 NeoSetzer 来说，
文件仍然是原路径上的原文件，服务端的 120ms 防抖写盘直接写回原目录。
'''

import collections
import glob
import ipaddress
import json
import os
import queue
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote, urlencode
import urllib.error
import urllib.request

from setzer.helpers import sandbox
from setzer.helpers.install_prompts import TEXWERK_URL

MIN_NODE_VERSION = (22, 18, 0)
START_TIMEOUT_SECONDS = 30.0
STOP_TIMEOUT_SECONDS = 4.0
TAILSCALE_NETWORK = ipaddress.IPv4Network('100.64.0.0/10')


def is_platform_supported():
    '''实时协作当前仅在 Linux 上可用。

    服务端启动依赖 bubblewrap（bwrap）建立挂载与 PID 命名空间来隔离共享
    项目目录，Windows / macOS 没有等价工具，也没有非 bwrap 的降级路径，
    因此其它平台直接按「不支持」处理（Windows 用户可改用 WSL2）。
    '''
    return sys.platform.startswith('linux')


class TexwerkError(Exception):
    '''启动或探测 TeXWerk 服务端失败。'''

    def __init__(self, message, status=None, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload


def default_user_name():
    try:
        import getpass
        name = getpass.getuser()
    except Exception:
        name = ''
    name = (name or os.environ.get('USER') or '').strip()
    return (name[:40] if name else 'NeoSetzer')


def clean_project_id(raw):
    '''与 TeXWerk cleanProjectName 对齐的单段项目 id。'''
    if not isinstance(raw, str):
        return 'project'
    name = raw.strip()
    if (not name or len(name) > 120 or name.startswith('.')
            or '/' in name or '\\' in name or '\x00' in name):
        return 'project'
    return name


def clean_node_env():
    '''去掉开发环境注入的 Node preload（挂载命名空间里找不到 shim 文件）。'''
    env = dict(os.environ)
    for key in ('NODE_OPTIONS', 'ELECTRON_RUN_AS_NODE', 'TS_NODE_PROJECT',
                'NODE_PATH'):
        env.pop(key, None)
    env.setdefault('LANG', 'C.UTF-8')
    return env


def parse_node_version(text):
    match = re.search(r'v?(\d+)\.(\d+)\.(\d+)', text or '')
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def check_texwerk_dir(texwerk_dir):
    '''检查用户配置的 checkout 是否已具备运行条件（纯文件检查，无子进程）。

    返回 (ok, reason)。reason 用于 UI 状态行（英文 key 文案由调用方翻译）。
    '''
    if not texwerk_dir or not isinstance(texwerk_dir, str):
        return False, 'empty'
    expanded = os.path.realpath(os.path.expanduser(texwerk_dir.strip()))
    if not os.path.isdir(expanded):
        return False, 'not_directory'
    required = [
        ('package.json', 'package'),
        ('src/server/main.ts', 'server_entry'),
        ('dist/client/index.html', 'client_build'),
    ]
    for rel, code in required:
        if not os.path.isfile(os.path.join(expanded, rel)):
            return False, code
    if not os.path.isdir(os.path.join(expanded, 'node_modules')):
        return False, 'dependencies'
    return True, ''


def supports_host_compile(texwerk_dir):
    '''是否为 NeoSetzer fork 版 TeXWerk（带 src/server/hostCompile.ts）。

    fork 版支持 --external-compile：编译器、PhiTeX 会话与编译时机完全交给
    本机 NeoSetzer，TeXWerk 只负责协同编辑与 PDF 分发。
    '''
    if not texwerk_dir:
        return False
    expanded = os.path.realpath(os.path.expanduser(texwerk_dir))
    return os.path.isfile(os.path.join(expanded, 'src', 'server', 'hostCompile.ts'))


def _version_dir_sort_key(path):
    m = re.search(r'v?(\d+)\.(\d+)(?:\.(\d+))?', os.path.basename(os.path.dirname(os.path.dirname(path))))
    if not m:
        m = re.search(r'v?(\d+)\.(\d+)(?:\.(\d+))?', path)
    if not m:
        return (0, 0, 0)
    return tuple(int(g or 0) for g in m.groups())


def _node_search_candidates():
    '''未显式指定 node 时的候选路径：PATH、宿主 PATH、常见版本管理器与系统目录。'''
    home = os.path.expanduser('~')
    raw = [shutil.which('node'), sandbox.which_on_host('node'),
           '/usr/local/bin/node', os.path.join(home, '.volta', 'bin', 'node')]
    version_dirs = []
    for pattern in (
            os.path.join(home, '.local', 'share', 'fnm', 'node-versions', '*', 'installation', 'bin', 'node'),
            os.path.join(home, '.fnm', 'node-versions', '*', 'installation', 'bin', 'node'),
            os.path.join(home, '.nvm', 'versions', 'node', '*', 'bin', 'node')):
        version_dirs.extend(glob.glob(pattern))
    version_dirs.sort(key=_version_dir_sort_key, reverse=True)
    raw.extend(version_dirs)

    seen = set()
    candidates = []
    for item in raw:
        if not item or not os.path.isfile(item) or not os.access(item, os.X_OK):
            continue
        real = os.path.realpath(item)
        if real in seen:
            continue
        seen.add(real)
        candidates.append(item)
    return candidates


def resolve_node_executable(configured=''):
    '''解析 node 路径；空配置优先返回满足 >=22.18 的解释器（找不到新版则回退首个可用 node 供报错提示）。'''
    if isinstance(configured, str) and configured.strip():
        path = os.path.expanduser(configured.strip())
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    fallback = None
    for candidate in _node_search_candidates():
        if fallback is None:
            fallback = candidate
        version, _version_str, _err = probe_node_version(candidate)
        if version is not None and version >= MIN_NODE_VERSION:
            return candidate
    return fallback


def probe_node_version(node_exe):
    '''返回 (version_tuple_or_None, version_string, error_message)。'''
    try:
        result = subprocess.run(
            [node_exe, '--version'], capture_output=True, text=True,
            timeout=6, env=clean_node_env())
    except Exception as error:
        return None, '', str(error)
    version = parse_node_version(result.stdout)
    if result.returncode != 0 or version is None:
        return None, (result.stdout or '').strip(), (result.stderr or '').strip()
    return version, (result.stdout or '').strip(), ''


def resolve_bwrap():
    path = shutil.which('bwrap')
    if path and os.path.isfile(path):
        return path
    return sandbox.which_on_host('bwrap')


def probe_texwerk(texwerk_dir, node_path='', check_node=True):
    '''综合检查目录与 node >= 22.18，返回可展示字典（不安装任何东西）。'''
    info = {
        'ok': False, 'reason': '', 'detail': '',
        'texwerk_dir': os.path.realpath(os.path.expanduser(texwerk_dir or ''))
        if texwerk_dir else '',
        'node_exe': None, 'node_version': '', 'bwrap_path': None,
        'external_compile': False,
    }
    if not is_platform_supported():
        info['reason'] = 'unsupported_platform'
        return info
    ok, reason = check_texwerk_dir(texwerk_dir)
    if not ok:
        info['reason'] = reason
        return info
    info['external_compile'] = supports_host_compile(texwerk_dir)
    info['bwrap_path'] = resolve_bwrap()
    if not info['bwrap_path']:
        info['reason'] = 'bwrap_missing'
        return info
    if not check_node:
        info['ok'] = True
        return info
    node_exe = resolve_node_executable(node_path)
    if not node_exe:
        info['reason'] = 'node_missing'
        return info
    version, version_str, error = probe_node_version(node_exe)
    info['node_exe'] = node_exe
    info['node_version'] = version_str
    if version is None:
        info['reason'] = 'node_broken'
        info['detail'] = error
        return info
    if version < MIN_NODE_VERSION:
        info['reason'] = 'node_too_old'
        return info
    info['ok'] = True
    return info


def is_tailscale_ipv4(address):
    try:
        ip = ipaddress.IPv4Address(address)
    except (ValueError, TypeError):
        return False
    return ip in TAILSCALE_NETWORK


def detect_tailscale_ipv4():
    '''优先环境变量（测试/特殊组网），否则查询 tailscale CLI。'''
    override = os.environ.get('NEOSETZER_TEXWERK_TAILSCALE_IP', '').strip()
    if override and is_tailscale_ipv4(override):
        return override
    tailscale = shutil.which('tailscale') or sandbox.which_on_host('tailscale')
    if not tailscale:
        return None
    try:
        result = subprocess.run(
            [tailscale, 'ip', '-4'], capture_output=True, text=True,
            timeout=2.5, env=clean_node_env())
    except Exception:
        return None
    if result.returncode != 0:
        return None
    for token in (result.stdout or '').split():
        if is_tailscale_ipv4(token):
            return token
    return None


def is_lan_ipv4(address):
    '''非回环、非链路本地（169.254）、非 Tailscale CGNAT 的 IPv4 视为局域网地址。'''
    try:
        ip = ipaddress.IPv4Address(address)
    except (ValueError, TypeError):
        return False
    if (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast
            or ip in TAILSCALE_NETWORK):
        return False
    return True


def detect_lan_ipv4():
    '''检测本机局域网 IPv4：优先默认路由出口地址（避开 docker 网桥），再扫网卡列表。'''
    override = os.environ.get('NEOSETZER_TEXWERK_LAN_IP', '').strip()
    if override and is_lan_ipv4(override):
        return override
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.5)
            # UDP connect 不发送任何数据包，仅让内核选出默认路由出口接口地址。
            sock.connect(('192.0.2.1', 9))
            ip = sock.getsockname()[0]
            if is_lan_ipv4(ip):
                return ip
    except Exception:
        pass

    ip_tool = shutil.which('ip') or '/usr/sbin/ip'
    if os.path.isfile(ip_tool):
        try:
            result = subprocess.run(
                [ip_tool, '-o', '-4', 'addr', 'show', 'scope', 'global'],
                capture_output=True, text=True, timeout=2.5, env=clean_node_env())
        except Exception:
            result = None
        if result is not None and result.returncode == 0:
            skip_prefixes = ('lo', 'docker', 'br-', 'veth', 'virbr', 'tailscale', 'zt')
            for line in (result.stdout or '').splitlines():
                tokens = line.split()
                if len(tokens) < 4 or tokens[2] != 'inet':
                    continue
                iface = tokens[1].split('@')[0]
                if iface.startswith(skip_prefixes):
                    continue
                addr = tokens[3].split('/')[0]
                if is_lan_ipv4(addr):
                    return addr
    return None


def choose_listen_endpoint(scope='lan'):
    '''返回 (bind_host, advertised_host, effective_scope)。

    始终只绑定一个具体 IPv4 地址，绝不绑 0.0.0.0：
    - 'lan'：本机局域网 IP（找不到回退 127.0.0.1）；
    - 'tailscale'：Tailscale IP（无 Tailscale 时回退局域网 IP，再不行回退 127.0.0.1）；
    - 'local'：仅 127.0.0.1。
    '''
    if scope == 'local':
        return '127.0.0.1', '127.0.0.1', 'local'
    if scope == 'lan':
        lan_ip = detect_lan_ipv4()
        if lan_ip:
            return lan_ip, lan_ip, 'lan'
        return '127.0.0.1', '127.0.0.1', 'local'
    tail_ip = detect_tailscale_ipv4()
    if tail_ip:
        return tail_ip, tail_ip, 'tailscale'
    lan_ip = detect_lan_ipv4()
    if lan_ip:
        return lan_ip, lan_ip, 'lan'
    return '127.0.0.1', '127.0.0.1', 'local'


def _probe_bind(host, port):
    '''探测端口可绑定性。必须带 SO_REUSEADDR（与 Node 服务端 listen 一致）：
    刚停止的服务端留下的 TIME-WAIT 旧连接不算占用，否则每次重开都会顺延端口。'''
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return sock.getsockname()[1]


def pick_free_port(host):
    return _probe_bind(host, 0)


DEFAULT_COLLAB_PORT = 5810  # TeXWerk 默认端口；作为共享基准端口保持稳定 origin
PORT_PROBE_SPAN = 50


def pick_stable_port(host, base_port=DEFAULT_COLLAB_PORT, max_tries=PORT_PROBE_SPAN):
    '''优先从固定基准端口向后顺序探测第一个可绑定的端口。

    浏览器 localStorage 按完整 origin（含端口）隔离：原先每次 pick_free_port 随机
    高端口会让同一部手机扫码后看到全新 origin，反复弹「Who are you?」。固定基准端口
    顺序探测让常态下端口每次一致；端口偶发被占导致变化时，TeXWerk 端 host-only
    Cookie 仍能跨端口记住协作名。
    '''
    for port in range(int(base_port), int(base_port) + max(1, int(max_tries))):
        try:
            _probe_bind(host, port)
            return port
        except OSError:
            continue
    return pick_free_port(host)


def normalize_fixed_port(value):
    '''把偏好值归一成 0（自动）或 1024–65535 的严格固定端口；非法值安全回 0。'''
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    port = int(value)
    if 1024 <= port <= 65535:
        return port
    return 0


def resolve_share_port(host, configured_port=0):
    '''解析共享端口：0 走顺序探测；固定端口空闲才用，被占时报错绝不静默偏移。

    静默顺延端口会让协作者收藏的 ``http://host:port/`` 指向另一台服务或打不开，
    所以固定端口模式下端口冲突必须显式失败（port_in_use:<port>）。
    '''
    fixed = normalize_fixed_port(configured_port)
    if not fixed:
        return pick_stable_port(host)
    try:
        _probe_bind(host, fixed)
    except OSError as error:
        raise TexwerkError('port_in_use:' + str(fixed)) from error
    return fixed


def _popen_kwargs():
    if sys.platform == 'win32':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        flags |= getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        return {'creationflags': flags}
    return {'start_new_session': True}


def build_bwrap_argv(bwrap_path, node_real, texwerk_real, project_real,
                     project_id, ns_dir, bind_host, port, gitconfig=None,
                     external_compile=False, control_token=None,
                     compiler_label='NeoSetzer',
                     agent_bridge_url=None, agent_bridge_token=None,
                     extra_projects=None):
    '''构造外层 bwrap 参数（纯函数，便于单元测试断言安全边界）。

    注意顺序：先铺最小 tmpfs 根与系统目录，再 bind 宿主临时目录 ns_dir，
    最后把单个 node 文件和只读 TeXWerk checkout、原项目 bind 到挂载点上。
    内层 TeXWerk 编译沙箱（自身也是 bwrap）依赖 --unshare-pid --proc /proc。
    '''
    argv = [
        bwrap_path,
        '--unshare-pid',
        '--die-with-parent',
        '--tmpfs', '/',
        '--proc', '/proc',
        '--dev', '/dev',
        '--dir', '/tmp',
    ]
    for path in ('/usr', '/etc', '/lib', '/lib64', '/bin', '/sbin'):
        if os.path.islink(path):
            argv += ['--symlink', os.readlink(path), path]
        elif os.path.isdir(path):
            argv += ['--ro-bind', path, path]
    if os.path.isdir('/var/lib/texmf'):
        argv += ['--dir', '/var', '--ro-bind', '/var/lib/texmf', '/var/lib/texmf']
    argv += [
        '--bind', ns_dir, ns_dir,
        '--ro-bind', node_real, os.path.join(ns_dir, 'node'),
        '--ro-bind', texwerk_real, texwerk_real,
        '--bind', project_real, os.path.join(ns_dir, 'root', project_id),
    ]
    # 额外共享的项目各自 bind 到 <ns_dir>/root/<project_id> 一级目录（原目录直写），
    # TeXWerk 会把 rootDir 下每个一级目录自动识别为一个项目并列入项目选择页。
    for extra_id, extra_real in (extra_projects or []):
        extra_id = clean_project_id(extra_id)
        if extra_id != project_id and extra_real:
            argv += ['--bind', extra_real,
                     os.path.join(ns_dir, 'root', extra_id)]
    if gitconfig and os.path.isfile(gitconfig):
        argv += ['--ro-bind', os.path.realpath(gitconfig),
                 os.path.join(ns_dir, 'home', '.gitconfig')]
    argv += [
        '--setenv', 'HOME', os.path.join(ns_dir, 'home'),
        '--setenv', 'PATH', '/usr/local/bin:/usr/bin:/bin',
        '--setenv', 'LANG', 'C.UTF-8',
        '--unsetenv', 'NODE_OPTIONS',
        '--unsetenv', 'ELECTRON_RUN_AS_NODE',
        '--chdir', os.path.join(ns_dir, 'root', project_id),
    ]
    if external_compile and control_token:
        # Token 通过环境变量传入，避免在宿主进程列表 argv 中暴露。
        argv += ['--setenv', 'TEXWERK_CONTROL_TOKEN', control_token]
    if agent_bridge_url and agent_bridge_token:
        # /agent/context 也需要回环桥（即便未开启 external_compile），token 只走环境变量。
        argv += ['--setenv', 'TEXWERK_AGENT_URL', str(agent_bridge_url),
                 '--setenv', 'TEXWERK_AGENT_TOKEN', str(agent_bridge_token)]
    argv += [
        '--',
        os.path.join(ns_dir, 'node'),
        os.path.join(texwerk_real, 'src', 'server', 'main.ts'),
        os.path.join(ns_dir, 'root'),
        '--port', str(port),
        '--host', bind_host,
    ]
    if external_compile and control_token:
        # fork 版支持显式 id -> 目录映射（--project-map），项目 id 与目录路径解耦。
        mount_dir = os.path.join(ns_dir, 'root', project_id)
        argv += [
            '--external-compile', '--compiler-label', compiler_label or 'NeoSetzer',
            '--project-map', '{}={}'.format(project_id, mount_dir),
        ]
    return argv


def api_request(base_url, project_id, method, api_path, user_name=None,
                query=None, body=None, timeout=20, token=None, raw=False):
    '''对 TeXWerk HTTP API 发请求；body 为 dict 时按 JSON 编码并解析响应 JSON。

    ``raw=True`` 时返回响应字节（供 /api/history/blob、/api/zip 等非 JSON 接口使用）。
    '''
    params = {'project': project_id}
    if user_name:
        params['name'] = user_name
    if query:
        params.update(query)
    url = base_url.rstrip('/') + api_path + ('?' + urlencode(params) if params else '')
    headers = {}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    data = None
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    elif isinstance(body, bytes):
        data = body
        headers['Content-Type'] = 'application/octet-stream'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        # 本地/局域网直连请求不走用户 shell 的 http_proxy（避免 Clash 等代理拦截内网请求）。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
            status = resp.status
    except urllib.error.HTTPError as error:
        raw_detail = b''
        try:
            raw_detail = error.read()
            detail = raw_detail.decode('utf-8', errors='replace')[:300]
        except Exception:
            detail = ''
        payload = None
        try:
            payload = json.loads(raw_detail.decode('utf-8'))
        except (ValueError, TypeError, UnicodeDecodeError):
            payload = None
        raise TexwerkError(f'http_{error.code}:{detail}', status=error.code, payload=payload) from error
    if raw:
        return raw_bytes
    try:
        return json.loads(raw_bytes.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return raw_bytes if status != 200 else None


def project_web_url(base_url, project_id, file_path=None, user_name=None):
    url = '{}/?project={}'.format(base_url.rstrip('/'), quote(project_id, safe=''))
    if file_path:
        url += '&file=' + quote(file_path, safe='/')
    if user_name and user_name.strip():
        url += '&name=' + quote(user_name.strip(), safe='')
    return url


def share_root_url(base_url):
    '''对外分享的根地址（不带 ?project=）：打开 TeXWerk 项目选择页，列出全部共享项目。'''
    return base_url.rstrip('/') + '/'


class TexwerkServer(object):
    '''托管共享项目的 TeXWerk 服务端子进程（包装在外层 bwrap 中）。

    主项目为 self.project_dir（本机桥接/宿主编译所在项目）；extra_projects 中的
    其它项目以一级子目录形式一同挂载到 <ns_dir>/root/ 下供 WebUI 项目页列出。
    start() 与 stop() 都应在工作线程调用；start() 内部会阻塞直到收到
    main.ts 输出的 `{"status":"serving", ...}` JSON 或超时/失败。
    '''

    def __init__(self, texwerk_dir, project_dir, project_id=None,
                 node_path='', share_scope='lan', external_compile=False,
                 compiler_label='NeoSetzer',
                 agent_bridge_url=None, agent_bridge_token=None,
                 share_port=0, extra_projects=None):
        self.texwerk_dir = os.path.realpath(os.path.expanduser(texwerk_dir or ''))
        self.project_dir = os.path.realpath(os.path.expanduser(project_dir or ''))
        self.project_id = clean_project_id(
            project_id or os.path.basename(self.project_dir.rstrip('/')) or 'project')
        self.node_path = node_path or ''
        self.share_scope = share_scope or 'lan'
        self.share_port = share_port
        self.extra_projects = list(extra_projects or [])
        self.external_compile = bool(external_compile)
        self.compiler_label = compiler_label or 'NeoSetzer'
        self.control_token = secrets.token_hex(24) if self.external_compile else None
        self.agent_bridge_url = agent_bridge_url
        self.agent_bridge_token = agent_bridge_token
        self.process = None
        self.port = None
        self.bind_host = '127.0.0.1'
        self.advertised_host = '127.0.0.1'
        self.effective_scope = 'local'
        self.base_url = None
        self.ns_dir = None
        self._stderr_tail = collections.deque(maxlen=80)
        self._stderr_thread = None
        self._stdout_thread = None
        self._spawner_thread = None
        self._stop_spawner_event = threading.Event()
        self._stopped = False

    def start(self, timeout=START_TIMEOUT_SECONDS):
        info = probe_texwerk(self.texwerk_dir, self.node_path)
        if not info['ok']:
            raise TexwerkError('texwerk_unavailable:' + info['reason'])
        if not os.path.isdir(self.project_dir):
            raise TexwerkError('project_dir_missing')

        node_real = os.path.realpath(info['node_exe'])
        bwrap_real = os.path.realpath(info['bwrap_path'])
        bind_host, adv_host, eff_scope = choose_listen_endpoint(self.share_scope)
        port = resolve_share_port(bind_host, self.share_port)
        extra_mounts = self._extra_mount_pairs()

        ns_dir = tempfile.mkdtemp(prefix='neosetzer-texwerk-')
        os.makedirs(os.path.join(ns_dir, 'root', self.project_id), exist_ok=True)
        for extra_id, _extra_real in extra_mounts:
            os.makedirs(os.path.join(ns_dir, 'root', extra_id), exist_ok=True)
        os.makedirs(os.path.join(ns_dir, 'home'), exist_ok=True)
        with open(os.path.join(ns_dir, 'node'), 'w', encoding='utf-8'):
            pass
        gitconfig = os.path.realpath(os.path.expanduser('~/.gitconfig'))
        if os.path.isfile(gitconfig):
            with open(os.path.join(ns_dir, 'home', '.gitconfig'), 'w',
                      encoding='utf-8'):
                pass

        argv = build_bwrap_argv(
            bwrap_real, node_real, self.texwerk_dir, self.project_dir,
            self.project_id, ns_dir, bind_host, port, gitconfig=gitconfig,
            external_compile=self.external_compile,
            control_token=self.control_token,
            compiler_label=self.compiler_label,
            agent_bridge_url=self.agent_bridge_url,
            agent_bridge_token=self.agent_bridge_token,
            extra_projects=extra_mounts)
        if sandbox.is_flatpak() and not os.path.exists(argv[0]):
            argv = sandbox.spawn_argv(argv)

        popen_kw = _popen_kwargs()
        popen_kw.update({
            'stdin': subprocess.DEVNULL,
            'stdout': subprocess.PIPE,
            'stderr': subprocess.PIPE,
            'text': True,
            'encoding': 'utf-8',
            'errors': 'replace',
            'bufsize': 1,
            'env': clean_node_env(),
        })
        # --die-with-parent 在 Linux 上通过 PR_SET_PDEATHSIG 绑定「创建它的线程」。
        # 若在短生命周期 worker 线程里 Popen，该线程一返回，内核就会给 bwrap 发
        # SIGKILL（实测进程返回码 -9，表现为刚连上就 connection refused）。
        # 因此由本服务专属的长驻 spawner 线程创建 bwrap，并一直存活到服务端停止。
        spawn_result = []
        spawned_event = threading.Event()
        stop_spawner = self._stop_spawner_event

        def spawner():
            try:
                proc = subprocess.Popen(argv, **popen_kw)
                spawn_result.append(proc)
            except Exception as error:
                spawn_result.append(error)
            finally:
                spawned_event.set()
            while not stop_spawner.wait(0.5):
                proc_ref = spawn_result[0] if spawn_result else None
                if isinstance(proc_ref, subprocess.Popen) and proc_ref.poll() is not None:
                    return

        self._spawner_thread = threading.Thread(target=spawner, daemon=True)
        self._spawner_thread.start()
        spawned_event.wait(timeout=10)
        if not spawn_result or isinstance(spawn_result[0], Exception):
            err = spawn_result[0] if spawn_result else RuntimeError('spawner_thread_timeout')
            shutil.rmtree(ns_dir, ignore_errors=True)
            raise TexwerkError('spawn_failed:' + str(err)) from (err if isinstance(err, Exception) else None)
        proc = spawn_result[0]
        self.process = proc
        self.ns_dir = ns_dir
        self.port = port
        self.bind_host = bind_host
        self.advertised_host = adv_host
        self.effective_scope = eff_scope
        self.base_url = 'http://{}:{}'.format(bind_host, port)
        self._stdout_queue = queue.Queue()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, args=(proc.stderr,), daemon=True)
        self._stderr_thread.start()
        self._stdout_thread = threading.Thread(
            target=self._drain_stdout, args=(proc.stdout,), daemon=True)
        self._stdout_thread.start()

        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                remaining = max(0.05, deadline - time.monotonic())
                try:
                    line = self._stdout_queue.get(timeout=min(0.5, remaining))
                except queue.Empty:
                    if proc.poll() is not None:
                        raise TexwerkError(self._exit_error('process_exited'))
                    continue
                if line is None:
                    if proc.poll() is not None:
                        raise TexwerkError(self._exit_error('process_exited'))
                    continue
                stripped = line.strip()
                if not stripped.startswith('{'):
                    continue
                try:
                    payload = json.loads(stripped)
                except ValueError:
                    continue
                if payload.get('status') == 'serving':
                    self._stopped = False
                    return self
            raise TexwerkError('timeout:' + self._stderr_summary())
        except Exception:
            self.stop()
            raise

    def _drain_stderr(self, stream):
        try:
            for line in stream:
                self._stderr_tail.append(line.rstrip())
        except Exception:
            pass

    def _drain_stdout(self, stream):
        try:
            for line in stream:
                self._stdout_queue.put(line)
        except Exception:
            pass
        finally:
            self._stdout_queue.put(None)

    def _stderr_summary(self):
        lines = [item for item in self._stderr_tail if item.strip()]
        return '\n'.join(lines[-8:])[:1500]

    def _exit_error(self, code):
        summary = self._stderr_summary()
        return code + (':' + summary if summary else '')

    def _extra_mount_pairs(self):
        '''去重并清洗额外项目 [(project_id, real_dir)]，排除主项目与重复 id/路径。'''
        pairs = []
        seen_ids = {self.project_id}
        seen_dirs = {self.project_dir}
        for raw_id, raw_dir in self.extra_projects:
            if not raw_dir:
                continue
            real = os.path.realpath(os.path.expanduser(raw_dir))
            pid = clean_project_id(raw_id)
            if (pid in seen_ids or real in seen_dirs or not os.path.isdir(real)):
                continue
            seen_ids.add(pid)
            seen_dirs.add(real)
            pairs.append((pid, real))
        return pairs

    def web_url(self, file_path=None):
        if file_path:
            return project_web_url(self.base_url, self.project_id, file_path)
        return share_root_url(self.base_url)

    def is_running(self):
        return self.process is not None and self.process.poll() is None

    def stop(self):
        '''终止整个进程组并清理临时命名空间挂载目录（幂等）。'''
        if self._stopped and self.process is None:
            self._stop_spawner_event.set()
            return
        self._stopped = True
        proc = self.process
        self.process = None
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.terminate()
                except Exception:
                    pass
            deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.05)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except Exception:
                        pass
        for stream in (getattr(proc, 'stdout', None), getattr(proc, 'stderr', None)):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        self._stop_spawner_event.set()
        if self._spawner_thread is not None and self._spawner_thread is not threading.current_thread():
            self._spawner_thread.join(timeout=2.0)
        if self.ns_dir:
            # 命名空间退出后内核已自动卸载其中所有 bind mount，剩下的是普通空目录。
            shutil.rmtree(self.ns_dir, ignore_errors=True)
            self.ns_dir = None

    def __repr__(self):
        return 'TexwerkServer(project={!r}, url={!r})'.format(
            self.project_id, self.base_url)


__all__ = [
    'MIN_NODE_VERSION', 'TEXWERK_URL', 'TexwerkError', 'TexwerkServer',
    'build_bwrap_argv', 'check_texwerk_dir', 'choose_listen_endpoint',
    'clean_project_id', 'default_user_name', 'detect_tailscale_ipv4',
    'pick_free_port', 'pick_stable_port', 'DEFAULT_COLLAB_PORT', 'PORT_PROBE_SPAN',
    'normalize_fixed_port', 'resolve_share_port', 'share_root_url',
    'probe_texwerk', 'project_web_url',
]
