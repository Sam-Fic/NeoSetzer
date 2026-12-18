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

'''PhiTeX 常驻 watch（session）的控制面。

PhiTeX 的增量依赖图活在进程内存里：`phitex build` 每次冷启动，实测 62 页
文档改一行要 1.25 s，比 pdflatex 的 0.26 s 还慢；而同一文档的常驻
`phitex watch` 只要 6–14 ms，并且精确报出哪一页变了。所以适配 PhiTeX 的关键
不是换一条命令，而是换进程生命周期：start 一次，此后每轮构建只做
wait → 取 PDF → 取问题。

本模块只在 worker 线程里被调用（builder 的 run 不在主线程），因此全部用
阻塞式 subprocess，不引入新的异步管道。

所有子命令都显式带 `--session <pid>`：同目录下放多个 main 文件时，不带该
参数会解析到"这里在跑的那个 watch"，实测会把上一次构建的 PDF 路径当成本次
结果返回。
'''

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading

from setzer.document.build_system.builder.builder_build import build_env, popen_no_window
from setzer.helpers import sandbox, viewer_protocol

_LAUNCH_RE = re.compile(r'(?:started|running) pid (\d+)')

# start 等首轮完整构建；wait 只等增量，取一个保守上限即可。
START_TIMEOUT = '10m'
WAIT_TIMEOUT = '2m'

# session 子命令的进程开销实测约 6 ms/次，相对增量构建的 6–14 ms 不可忽略，
# 因此一次构建只调用必需的三条。
_CALL_TIMEOUT_S = 180
# `session start` 会阻塞等待首轮完整构建，命令行向 phitex 宣称等 10m；
# 客户端超时必须更大，否则大文档首启在 180s 被误杀成"起不来"。
_START_CALL_TIMEOUT_S = 660

# 与 latexdiff 默认 UNDERLINE 样式对齐：保留原字体字号，新增文字蓝色波浪线、
# 删除文字红色删除线。PhiTeX 自带的 underline 宏按空格切词、把 CJK 长段塞进
# 不可断行 hbox 导致超页；cfont 虽然能换行但会把新增改成无衬线、删除缩小。
# 因此把样式恢复为 latexdiff 的样子，并通过文档类影子副本预定义
# \DIFaddtex/\DIFdeltex；PhiTeX 的 diff preamble 用 \providecommand 定义
# 这两个宏且插在 \begin{document} 之后，预定义的 CJK 安全版本不会被覆盖。
_DIFF_STYLE = 'markup=underline,subtype=safe,add=#0000ff,del=#ff0000'
# 注入不可用（找不到文档类/kpsewhich/外部旧 watch 无法重启）时的兜底：
# cfont 只染色不改断行，至少不会让 CJK 长段溢出页面。
_DIFF_STYLE_FALLBACK = 'markup=cfont,subtype=safe'

# 追加到用户文档类最前面的注入片段。文档类文件在 @ 为字母的 catcode 下读入，
# 但这里仍显式 \makeatletter 并保持到结尾，避免改变原文件对 @ 的预期。
_DIFF_SHADOW_INJECTION = r'''\makeatletter
\AtBeginDocument{%
  \@ifundefined{color}{%
    \IfFileExists{color.sty}{\RequirePackage{color}}{}%
  }{}%
  \@ifpackageloaded{xeCJK}{%
    \@ifpackageloaded{xeCJKfntef}{}{%
      \IfFileExists{xeCJKfntef.sty}{\RequirePackage{xeCJKfntef}}{}%
    }%
  }{}%
  \ifdefined\CJKunderwave
    \providecommand{\DIFaddtex}[1]{\ifmmode\mathsf{#1}\else{\color{blue}\CJKunderwave{#1}}\fi}%
    \providecommand{\DIFdeltex}[1]{\ifmmode{\color{red}#1}\else{\color{red}\CJKsout{#1}}\fi}%
  \else
    \@ifpackageloaded{ulem}{}{%
      \IfFileExists{ulem.sty}{\RequirePackage[normalem]{ulem}}{}%
    }%
    \providecommand{\DIFaddtex}[1]{\ifmmode\mathsf{#1}\else{\protect\color{blue}\uwave{#1}}\fi}%
    \providecommand{\DIFdeltex}[1]{\ifmmode{\color{red}#1}\else{\protect\color{red}\sout{#1}}\fi}%
  \fi
}
\makeatletter
'''

_DOCUMENTCLASS_RE = re.compile(
    r'\\documentclass\s*(?:\[[^\]]*\])?\s*\{\s*([^}\s]+)\s*\}')
_CLASS_NAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]*$')
_REUSED_WATCH_RE = re.compile(r'\brunning pid \d+')


def parse_documentclass(text):
    r'''从主文件源码里取 \documentclass 的类名（去注释后首个匹配）。'''
    if not text:
        return None
    cleaned_lines = []
    for line in text.splitlines():
        search_from = 0
        cut = None
        while True:
            position = line.find('%', search_from)
            if position < 0:
                break
            backslashes = 0
            cursor = position - 1
            while cursor >= 0 and line[cursor] == '\\':
                backslashes += 1
                cursor -= 1
            if backslashes % 2 == 0:
                cut = position
                break
            search_from = position + 1
        cleaned_lines.append(line if cut is None else line[:cut])
    match = _DOCUMENTCLASS_RE.search('\n'.join(cleaned_lines))
    if match is None:
        return None
    name = match.group(1).strip()
    if '..' in name or not _CLASS_NAME_RE.match(name):
        return None
    return name


def _diff_shadow_cache_root():
    '''影子类与 watch 标记的落盘根目录（Flatpak 下宿主也看得见）。'''
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return os.path.join(base, 'neosetzer', 'phitex-diff-shadow')


def _diff_shadow_key(tex_filename):
    absolute = os.path.abspath(tex_filename)
    return hashlib.sha1(
        absolute.encode('utf-8', 'replace')).hexdigest()[:16]


def _read_host_file(path):
    '''读取 TeX 发行版里的文件；Flatpak 下经宿主 cat 兜底。'''
    try:
        with open(path, 'rb') as handle:
            return handle.read()
    except OSError:
        pass
    if not sandbox.is_flatpak():
        return None
    spawn = sandbox.flatpak_spawn()
    if spawn is None:
        return None
    try:
        result = subprocess.run(
            [spawn, '--host', 'cat', path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout or b''


def _locate_tex_class(class_name, base_dir):
    '''用 kpsewhich 找到用户文档类的真实文件内容，找不到返回 None。'''
    executable = None
    for finder in (shutil.which, sandbox.which_on_host):
        try:
            executable = finder('kpsewhich')
        except Exception:
            executable = None
        if executable:
            break
    if not executable:
        return None
    try:
        process = popen_no_window(
            sandbox.spawn_argv([executable, class_name + '.cls']),
            cwd=base_dir or None, env=build_env(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors='replace')
        stdout, _ = process.communicate(timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if process.returncode != 0:
        return None
    for line in (stdout or '').splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        if not os.path.isabs(candidate):
            if not base_dir:
                continue
            candidate = os.path.join(base_dir, candidate)
        content = _read_host_file(candidate)
        if content is not None:
            return content
    return None


def prepare_diff_shadow(tex_filename):
    r'''生成带 diff 宏注入的文档类影子副本，返回可直接加进 TEXINPUTS 的目录。

    只复制并包装主文件 \documentclass 指定的那一个类文件；其余文件仍由
    kpathsea 正常搜索。任何一步失败都返回 None（调用方退回兜底样式），
    绝不影响正常构建。
    '''
    if not tex_filename or not os.path.isfile(tex_filename):
        return None
    try:
        with open(tex_filename, 'r', encoding='utf-8',
                  errors='replace') as handle:
            source = handle.read()
    except OSError:
        return None
    class_name = parse_documentclass(source)
    if class_name is None:
        return None
    class_bytes = _locate_tex_class(class_name, os.path.dirname(tex_filename))
    if not class_bytes:
        return None
    bom = b''
    if class_bytes.startswith(b'\xef\xbb\xbf'):
        bom = b'\xef\xbb\xbf'
        class_bytes = class_bytes[3:]
    content = (bom + _DIFF_SHADOW_INJECTION.encode('ascii') + b'\n' + class_bytes)
    shadow_dir = os.path.join(_diff_shadow_cache_root(),
                              _diff_shadow_key(tex_filename))
    target = os.path.join(shadow_dir, class_name + '.cls')
    try:
        os.makedirs(shadow_dir, exist_ok=True)
        try:
            with open(target, 'rb') as handle:
                existing = handle.read()
        except OSError:
            existing = None
        if existing != content:
            temp_path = target + '.tmp'
            with open(temp_path, 'wb') as handle:
                handle.write(content)
            os.replace(temp_path, target)
    except OSError:
        return None
    return shadow_dir


def _shadow_marker_path(tex_filename):
    root = _diff_shadow_cache_root()
    return os.path.join(root, _diff_shadow_key(tex_filename) + '.watch.json')


def _write_shadow_marker(tex_filename, pid, shadow_dir):
    '''记录"这个 pid 的 watch 是用带注入的 TEXINPUTS 启动的"（无 procfs 时用）。'''
    if not tex_filename or pid is None or not shadow_dir:
        return
    path = _shadow_marker_path(tex_filename)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump({'pid': int(pid), 'shadow': shadow_dir}, handle)
    except (OSError, ValueError):
        pass


def _read_shadow_marker(tex_filename):
    if not tex_filename:
        return None
    try:
        with open(_shadow_marker_path(tex_filename), 'r',
                  encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _watch_shadow_state(pid, shadow_dir, tex_filename=None):
    '''watch 是否带注入环境：True 是、False 否、None 无法确认。'''
    if pid is None or not shadow_dir:
        return False
    try:
        with open('/proc/{}/environ'.format(pid), 'rb') as handle:
            raw = handle.read()
    except OSError:
        raw = None
    if raw is not None:
        for entry in raw.split(b'\0'):
            if entry.startswith(b'TEXINPUTS='):
                value = entry[len(b'TEXINPUTS='):].decode('utf-8', 'replace')
                return shadow_dir in value.split(os.pathsep)
        return False
    marker = _read_shadow_marker(tex_filename)
    if (isinstance(marker, dict) and marker.get('pid') == pid
            and marker.get('shadow') == shadow_dir):
        return True
    return None


class PhitexSession:
    '''一个文档对应一个常驻 watch 进程。'''

    def __init__(self, tex_filename, output_directory, enable_synctex=True,
                 additional_arguments='', phitex_engine='auto'):
        self.tex_filename = tex_filename
        self.output_directory = output_directory
        self.enable_synctex = enable_synctex
        # build_system 现在传 argv token 元组；旧调用方/测试仍可能传字符串。
        # 原样保存以保持 config_signature 的比较语义，拆分只在 build() 里做。
        self.additional_arguments = additional_arguments
        # 显式底层引擎（pdflatex / xelatex）；auto 传 None，不追加 --engine，
        # 让 PhiTeX 按文档自判。归一化保证指纹里只有两种有效形态。
        self.phitex_engine = (phitex_engine if phitex_engine in ('pdflatex', 'xelatex')
                              else 'auto')
        self.pid = None
        # viewer 的 HTTP URL（"http://127.0.0.1:PORT/TOKEN/"）：页 hash 与
        # origins 这些只存在于 viewer WS 上的元数据都要从它出发连接。start
        # 的输出行里有（"… · viewer http://… · log …"），status --json 里也
        # 有（viewer 字段），两处都能补齐。
        self.viewer_url = None
        # 在途的 session 子命令（`start` 冷启动最长 10 分钟、`wait` 最长
        # 2 分钟）。停止构建要能中断它，否则 worker 会一直阻塞到子命令自己
        # 返回，按钮停在"正在停止"。见 cancel_active_call。
        self._call_lock = threading.Lock()
        self._active_call = None
        # start() 成功把注入 diff 宏的影子文档类放进 watch 的 TEXINPUTS 时
        # 记录目录；compare 据此决定是否可用 latexdiff 同款样式，None 时退回
        # CJK 不溢出的 cfont。
        self._diff_shadow_dir = None

    @property
    def config_signature(self):
        '''watch 的启动配置指纹。

        PhiTeX 只在启动那一刻读入这些参数（-o、--synctex、--shell-escape、
        项目额外参数，以及进程环境里的 TEXMFHOME），之后改设置对正在跑的
        session 完全无效。构建前比对指纹，不一致就先停掉旧的再起新的——
        否则用户会对着一个"改了没反应"的开关（假生效）。

        引擎同样在指纹里：显式选择（pdflatex/xelatex）会以 --engine 传给
        watch，auto 则让 PhiTeX 按文档自判；改选后下次构建先停旧 watch。
        '''
        return (self.tex_filename, self.output_directory, self.enable_synctex,
                self.additional_arguments, self.phitex_engine)

    @staticmethod
    def _executable():
        '''PhiTeX 的启动路径。

        只有 Flatpak 沙盒里才需要问宿主 PATH（PhiTeX 装在宿主上）；其余平台
        继续走本地 `shutil.which` —— 单元测试正是通过替换模块级 `shutil` 来
        控制这个查找的，无条件走 sandbox 会让那些桩失效。
        '''
        if sandbox.is_flatpak():
            return sandbox.which_on_host('phitex')
        return shutil.which('phitex')

    @staticmethod
    def available():
        return PhitexSession._executable() is not None

    @staticmethod
    def run(*args, timeout=_CALL_TIMEOUT_S):
        '''直接跑一条 phitex 子命令，返回 (returncode, stdout)。

        给"读版本 / 读写用户配置 / 升级"这类非构建路径的控制命令用。它们在
        偏好页里被调用，那里没有 query 对象，也不该复用实例的 _call。
        调用方负责放到后台线程——每条都是子进程，实测约 4 ms。
        '''
        # 刻意内联而不复用 _executable()：test_phitex_update_ui 用 AST 把本方法
        # 单独抽出来 exec，命名空间里只有 shutil / sandbox / subprocess / sys，
        # 引用 PhitexSession 这个名字会直接 NameError。
        executable = (sandbox.which_on_host('phitex') if sandbox.is_flatpak()
                      else shutil.which('phitex'))
        if executable is None:
            return None, None
        try:
            kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors='replace')
            if sys.platform == 'win32':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            process = subprocess.Popen(
                sandbox.spawn_argv([executable] + list(args)), **kwargs)
        except (FileNotFoundError, OSError):
            return None, None
        try:
            stdout, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, _ = process.communicate()
            return None, None
        return process.returncode, stdout or ''

    @classmethod
    def installed_version(cls):
        '''`phitex --version` 首行的版本号（如 `phitex 1.0.4`），取不到 None。'''
        returncode, stdout = cls.run('--version')
        if returncode != 0 or not stdout:
            return None
        parts = stdout.split()
        if len(parts) >= 2 and parts[0] == 'phitex':
            return parts[1]
        return None

    # `session compare`（AI diff 显示的数据源）最低版本。1.0.3 起才从文档
    # 已有构建 fork 出旁路 diff 构建；更早版本没有这个子命令（1.0.2 实测）。
    _COMPARE_MIN_VERSION = (1, 0, 3)
    _supports_compare_cache = None

    @classmethod
    def version_tuple(cls, version):
        ''''1.0.4' → (1, 0, 4)；解析不了返回 None。

        只取纯数字段：PhiTeX 的里程碑版本（1.6、1.618）不是每段都是整数，
        但 1.0.x 区间内是，而 compare 门控只关心能不能到 1.0.3——解析失败
        一律按"不支持"处理，宁可少显示也不炸。
        '''
        if not version:
            return None
        parts = version.split('.')
        numbers = []
        for part in parts[:3]:
            if not part.isdigit():
                return None
            numbers.append(int(part))
        return tuple(numbers)

    @classmethod
    def supports_compare(cls):
        '''已装的 phitex 是否带 `session compare` 子命令。

        每次构建后都会问一次，而两条探测路径都是子进程（~4ms），故按进程
        生命周期缓存。先走版本号比较（一条命令就能判），版本读不出来再退
        回 `session compare --help` 的退出码直接探测——版本字符串不可靠时
        以实际能力为准。
        '''
        if cls._supports_compare_cache is not None:
            return cls._supports_compare_cache
        version = cls.version_tuple(cls.installed_version())
        if version is not None:
            supported = version >= cls._COMPARE_MIN_VERSION
        else:
            returncode, _ = cls.run('session', 'compare', '--help')
            supported = returncode == 0
        cls._supports_compare_cache = supported
        return supported

    @classmethod
    def reset_capabilities_cache(cls):
        '''清掉能力探测缓存：升级/安装/改配置后下一次询问必须重新探测。'''
        cls._supports_compare_cache = None

    @classmethod
    def update_check_enabled(cls):
        '''用户配置里 update-check 是否开启。

        PhiTeX 自己每日后台检查并把提示给编辑器；默认关。这里读它的值，
        不替它做检查——NeoSetzer 不联网获取第三方版本信息。
        '''
        returncode, stdout = cls.run('config', 'update-check')
        if returncode != 0 or not stdout:
            return False
        # 输出形如 "  update-check  true (yours)" 或 "  update-check  off (default)"。
        for line in stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith('update-check'):
                value = stripped[len('update-check'):].strip().split()[:1]
                if value:
                    return value[0].lower() in ('true', 'on')
        return False

    @classmethod
    def set_update_check(cls, enabled):
        '''写用户级配置（`phitex config update-check on|off`），可逆。

        刻意只走 PhiTeX 自己的命令、不自己改它的 toml：键的写法、注释保留、
        与项目级配置的优先级都是它的职责范围，我们重复实现一遍就是漂移点。
        '''
        returncode, stdout = cls.run('config', 'update-check',
                                     'on' if enabled else 'off')
        return returncode == 0

    @classmethod
    def upgrade(cls):
        '''跑 `phitex upgrade -y`，返回 (returncode, 输出)。

        必须显式 -y：非终端环境下（我们这里 stdout 是管道）PhiTeX 什么都不问、
        也什么都不装，不带 -y 会静默变成空操作——界面上看起来"升级成功"而二进制
        没变。下载与校验都由 PhiTeX 自己做，NeoSetzer 只是触发它。
        '''
        return cls.run('upgrade', '-y', timeout=600)


    @staticmethod
    def session_retention():
        '''退出后保留哪些 watch：'preview' / 'all' / 'none'。

        读不到设置（尚未初始化、配置损坏）时按 'preview' 处理——比默认
        全留省内存，也比全停更接近"接续增量"的预期。
        '''
        try:
            from setzer.app.service_locator import ServiceLocator
            value = ServiceLocator.get_settings().get_value(
                'preferences', 'phitex_session_retention')
        except Exception:
            return 'preview'
        return value if value in ('preview', 'all', 'none') else 'preview'

    @staticmethod
    def _scope_runner():
        '''Linux/systemd 上用来把 watch 放进独立 transient scope 的 runner。

        应用从桌面菜单启动时通常位于自己的 `app-…scope`；只 `setsid` 不够，
        scope 停止时内核会把里面的 watch 一并杀掉，重启应用就只能靠持久化
        graph 重新加载（大文档几秒到十几秒）。`systemd-run --user --scope`
        给的 scope 是 app scope 的兄弟，应用退出后 watch 继续活着，下次
        `session start` 直接复用（实测 35 ms），这才是"接续增量"。

        没有 systemd、没有用户 manager、或显式关掉时返回 None，退回原行为。
        retention 为 'none' 时同样返回 None：用户要求退出即停，就不该把
        watch 放进能活过应用的 scope。
        '''
        if not sys.platform.startswith('linux'):
            return None
        if os.environ.get('NEOSETZER_NO_SESSION_SCOPE'):
            return None
        if PhitexSession.session_retention() == 'none':
            return None
        if not os.environ.get('XDG_RUNTIME_DIR'):
            return None
        # Flatpak 里不用 scope：宿主 systemd-run 得整个 watch 一起转到宿主，
        # 而沙盒内的 systemd-run 连不上用户的 manager。退回直接启动 watch，
        # 功能不变，只是应用退出后 watch 一起结束。
        if sandbox.is_flatpak():
            return None
        return shutil.which('systemd-run')

    def start(self):
        '''拉起（或复用）该文档的 watch，成功返回 True。

        带 --exact：PhiTeX 默认只在编辑器空闲时写完整 PDF，中间状态是"追加
        更新段"；--exact 让每次增量构建都把完整 PDF 落盘，且这一步发生在
        增量构建内部（实测 62 页 6–14 ms）。若不带它、改用 `session pdf`
        现场物化 PDF，则每次要多花 ~285 ms（它重走一遍完整写出），增量优势
        被全部吃掉——实测数据见 build()。

        引擎自己的参数放在 `--` 之后（session start 的约定）。附加参数以
        argv token 传入（旧字符串形式在 __init__ 里拆一次），不经 shell，
        项目配置文件里的内容不可能被当成命令执行。

        有 systemd 时整条 start 包在独立 scope 里（见 _scope_runner）：watch
        因此能在应用退出后继续存活，重启后直接复用内存里的增量图；包不动
        就退回直接启动，功能不变。
        '''
        executable = self._executable()
        if executable is None:
            return False
        shadow_dir = prepare_diff_shadow(self.tex_filename)
        watch_env = self._watch_env(shadow_dir)
        self._diff_shadow_dir = None
        watch_args = ['--exact']
        if isinstance(self.additional_arguments, str):
            try:
                watch_args += shlex.split(self.additional_arguments or '')
            except ValueError:
                # 引号不闭合等项目配置里的畸形值：丢掉附加参数继续构建，
                # 而不是让整次构建起不来。
                pass
        else:
            watch_args += list(self.additional_arguments)
        if self.output_directory:
            watch_args += ['-o', self.output_directory]
        if self.phitex_engine in ('pdflatex', 'xelatex'):
            watch_args += ['--engine', self.phitex_engine]
        if self.enable_synctex:
            watch_args += ['--synctex']
        command = ([executable, 'session', 'start', '--timeout', START_TIMEOUT,
                    self.tex_filename, '--'] + watch_args)
        returncode, stdout = self._launch_watch(command, watch_env)
        if returncode not in (0, 1) or not stdout:
            return False
        match = _LAUNCH_RE.search(stdout)
        if match is None:
            return False
        pid = int(match.group(1))
        if (shadow_dir is not None and _REUSED_WATCH_RE.search(stdout)
                and _watch_shadow_state(pid, shadow_dir,
                                        self.tex_filename) is not True):
            # 复用的 watch 不是带注入 TEXINPUTS 起的（外部启动、旧版
            # NeoSetzer 留下、或换了文档类）：停掉后按新 env 重起一次。
            # 仍被复用时退回 cfont，避免反复重启。
            self._call([executable, 'session', 'stop', '--session', str(pid),
                        '-y'], timeout=15)
            returncode, stdout = self._launch_watch(command, watch_env)
            if returncode not in (0, 1) or not stdout:
                return False
            match = _LAUNCH_RE.search(stdout)
            if match is None:
                return False
            pid = int(match.group(1))
            if (_REUSED_WATCH_RE.search(stdout)
                    and _watch_shadow_state(pid, shadow_dir,
                                            self.tex_filename) is not True):
                shadow_dir = None
        self.pid = pid
        # 同一行还有 "viewer http://127.0.0.1:PORT/TOKEN/"（WS 元数据的入口）。
        self.viewer_url = viewer_protocol.parse_viewer_url(stdout)
        self._diff_shadow_dir = shadow_dir
        if shadow_dir is not None:
            _write_shadow_marker(self.tex_filename, pid, shadow_dir)
        return True

    def _launch_watch(self, command, env):
        '''起 watch：有 systemd 时塞进独立 scope，失败退回直接启动。'''
        scope = self._scope_runner()
        if scope is not None:
            returncode, stdout = self._call(
                [scope, '--user', '--scope', '--collect', '--quiet', '--'] + command,
                timeout=_START_CALL_TIMEOUT_S, track=True, env=env)
            # systemd-run 不可用（容器/无用户 manager）时它自己失败；退回
            # 直接启动。session start 幂等，半启动过也能安全再来一次。
            if returncode in (0, 1) and stdout \
                    and _LAUNCH_RE.search(stdout) is not None:
                return returncode, stdout
        return self._call(
            command, timeout=_START_CALL_TIMEOUT_S, track=True, env=env)

    @staticmethod
    def _watch_env(shadow_dir):
        '''watch 进程环境：把影子文档类目录前置到 TEXINPUTS。

        末尾空段是 kpathsea 的"默认搜索路径"占位，不能省略；已有值
        （终端继承或 Flatpak 的 `.:~/texmf/:`）原样保留在后面。
        '''
        env = build_env()
        if not shadow_dir:
            return env
        existing = env.get('TEXINPUTS')
        env['TEXINPUTS'] = (shadow_dir + os.pathsep + existing
                            if existing else shadow_dir + os.pathsep)
        return env

    def build(self, timeout=WAIT_TIMEOUT):
        '''等增量构建读入磁盘现状，返回 (是否成功, 状态 dict 或 None)。

        `wait --json` 直接返回本次构建的 Status（与 `status --json` 同构）：
        省掉一条子进程，也避免"wait 等到构建 N、status 却报 N+1"的窗口。
        老版本没有 --json 输出时退回单独调 status，行为不变。
        '''
        if self.pid is None:
            return False, None
        returncode, stdout = self._call(
            self._session_args('wait', '--json', '--timeout', timeout),
            track=True)
        # wait 的退出码沿用引擎语义：0 无错、1 文档有错，两者都已构建完成；
        # 2/3 才是 PhiTeX 自己没跑起来，此时不拿旧状态冒充本次结果。
        if returncode not in (0, 1):
            return False, None
        # `--json` 的输出是"一行一个 JSON 对象"的事件流，最终状态在最后一行；
        # 取第一条可能拿到中间事件而不是本次构建的 Status。
        status = self._last_json_object(stdout)
        if not isinstance(status, dict):
            status = self.status()
        elif status.get('viewer'):
            # 与 status() 同一补全：复用别人起的 watch 时，viewer URL 只有
            # 这里能拿到。
            self.viewer_url = status['viewer']
        return True, status

    def status(self):
        _, stdout = self._call(self._session_args('status', '--json'),
                               track=True)
        status = self._first_json_object(stdout)
        # viewer URL 的第二个来源：start 输出只在拉起 watch 那一次解析得到，
        # 而 status 每次构建都会经过这里——复用别人起的 watch 时靠它补齐。
        if isinstance(status, dict) and status.get('viewer'):
            self.viewer_url = status['viewer']
        return status

    def pdf_path(self, status=None, materialize=True):
        '''本次构建的完整 PDF 绝对路径。

        --exact 下 watch 已把 PDF 写好，路径直接取自 status，省掉一次
        `session pdf`（它现场物化完整 PDF，实测多花 ~285 ms）。只有状态里
        没有路径时才退回显式写出。

        materialize=False 时不退回 `session pdf`：status['pdf'] 显式为 null
        表示这次构建没有产出 PDF（失败的构建），而 watch 的输出目录里仍留着
        上一次成功的 PDF——`session pdf` 物化出来的正是那份旧产物，拿它当本次
        结果就是"编译结果不是最后编辑状态"。
        '''
        if isinstance(status, dict):
            candidate = status.get('pdf')
            if candidate:
                if not os.path.isabs(candidate):
                    candidate = os.path.join(status.get('root') or '', candidate)
                path = os.path.abspath(os.path.normpath(candidate))
                if os.path.isfile(path):
                    return path
            elif candidate is None and not materialize:
                return None
        if not materialize:
            return None
        _, stdout = self._call(self._session_args('pdf'), track=True)
        for line in (stdout or '').splitlines():
            candidate = line.strip()
            if candidate.endswith('.pdf'):
                return os.path.abspath(os.path.normpath(candidate))
        return None

    def problems_payload(self):
        '''`session problems --json` 的完整 payload（含 build 号），读不到 None。

        必须带 build 号：`problems` 永远报"最后一次构建"，而 `wait` 可能返回更早
        的一次（内容 hash 命中旧构建——把写坏的那行删掉、内容回到曾经编译成功
        的字节时就是如此）。调用方据此判断两者是否同一次构建，不一致就不能把
        这份问题列表当本次结果。
        '''
        _, stdout = self._call(self._session_args('problems', '--json'),
                               track=True)
        payload = self._first_json_object(stdout)
        if not isinstance(payload, dict):
            return None
        return payload

    def problems(self):
        '''最后一次构建的问题列表（不带 build 号，见 problems_payload）。'''
        payload = self.problems_payload()
        if not isinstance(payload, dict):
            return None
        return payload.get('problems')

    def compare(self, rev_or_path, timeout=_CALL_TIMEOUT_S):
        '''`session compare <REV> --json`：diff 排版 + 每 change 的页码/矩形。

        REV 两种形态（PhiTeX 都收）：
        * **git rev**（私有快照 sha 等）：多文件全量 diff——rev 里的全部
          文本文件参与对比，\\input/\\include 子文件的改动可见。原样传给
          PhiTeX，**不能** abspath（40 位 sha 接上 cwd 就成了不存在的路径）。
        * **旧主文件副本路径**：只有主文件文本换成副本，子文件读当前版
          （OldCopy 语义），多文件文档的子文件改动看不出来。

        返回 (returncode, stdout)。退出码沿 PhiTeX 语义：0 成功、1 是 diff
        构建有 TeX 错误（payload 仍带 changes，只是定位全 null）、3 无 watch、
        4 请求被拒（payload 形如 {"error": ..., "status": N}）。payload 解析
        交给 helpers/phitex_compare，这里只负责把 stdout 完整带回。
        '''
        from setzer.helpers.phitex_compare import looks_like_rev
        if looks_like_rev(rev_or_path):
            reference = rev_or_path
        else:
            reference = os.path.abspath(rev_or_path)
        # shadow 生效时用 latexdiff 同款外观（见 _DIFF_STYLE），否则退回
        # cfont。`session png --compare` 没有 --style，沿用最近一次 compare
        # 的 look，缩略图与 diff 视图自动一致。
        style = (_DIFF_STYLE if self._diff_shadow_dir
                 else _DIFF_STYLE_FALLBACK)
        returncode, stdout = self._call(
            self._session_args('compare', '--json', '--style',
                               style, reference),
            timeout=timeout)
        if returncode == 2 and not (stdout or '').strip():
            # 更早的 1.0.x 可能还不认 --style（clap 未知参数退出 2 且 stdout
            # 为空）：回退默认样式，保持 compare 可用。
            returncode, stdout = self._call(
                self._session_args('compare', '--json', reference),
                timeout=timeout)
        return returncode, stdout

    def compare_stop(self):
        '''结束 agent 的 diff job（JOB-diff 旁路 session 随之销毁）。

        没在 diff 时也不算错（stdout 是 "no agent's diff was running"，
        exit 0），所以关文档/清横幅时可以无脑调，不用先问状态。
        '''
        if self.pid is None:
            return
        self._call(self._session_args('compare', '--stop'))

    def where_label(self, label, timeout=_CALL_TIMEOUT_S):
        '''`session where LABEL --json`：label 指向内容的页码与盒（页左上 pt）。

        实测（1.0.4）回 {"approximate", "bbox":[x0,y0,x1,y1], "build", "page"
        (1-based), "number", "pdf", "printed_page", "target"}；label 不存在
        或没构建过时输出不含 JSON，返回 None 由调用方降级。解析交给
        helpers/viewer_protocol.parse_where_json（逐行找 JSON 对象）。
        '''
        if self.pid is None:
            return None
        returncode, stdout = self._call(
            self._session_args('where', '--json', label), timeout=timeout)
        if returncode != 0:
            return None
        return viewer_protocol.parse_where_json(stdout)

    def where_at(self, filename, line, timeout=15, build_timeout='3s'):
        r'''`session where --at FILE:LINE --json`：某源码行排出的页码与盒。

        与内置 viewer 的 follow 同源（watch 自己构建数据里的 glyph
        origins，不是 synctex），所以行号准确、也不依赖 --synctex。返回
        app 的 synctex 矩形惯例 {page,h,v,width,height}；行没排出字形
        （空行/注释/\label）、文件不在 watch root 下、或 watch 不在时返回
        None，由调用方回退。

        `--timeout` 限 phitex 等构建的时间：F7 撞上打字触发的自动构建时，
        不能让用户等满默认 60 s。`--context 0` 取贴合字形的盒。
        '''
        if self.pid is None or not filename \
                or not isinstance(line, int) or line < 1:
            return None
        target = '{}:{}'.format(os.path.abspath(os.path.normpath(filename)),
                                line)
        try:
            returncode, stdout = self._call(
                self._session_args('where', '--at', target, '--json',
                                   '--timeout', build_timeout, '--context', '0'),
                timeout=timeout)
        except Exception:
            return None
        if returncode != 0:
            return None
        return viewer_protocol.where_to_rectangle(
            viewer_protocol.parse_where_json(stdout))

    def png_label(self, label, out_path, timeout=120):
        '''`session png --label LABEL --out PATH`：label 指向内容裁剪 PNG。

        用于"把图导成图片"（粘到幻灯片/聊天里）。--out 是唯一输出通道
        （stdout 只报路径与尺寸）；调用方检查文件是否落盘。返回
        (returncode, stdout)。
        '''
        if self.pid is None:
            return None, None
        return self._call(
            self._session_args('png', '--label', label, '--out', out_path),
            timeout=timeout)

    def png_compare_crop(self, baseline_ref, change_n, out_path, timeout=120):
        '''`session png --compare <REV> --change N --out PATH`：diff 构建
        里 change N 所在区域的裁剪 PNG（latexdiff 标记排版，1.0.3+）。

        用于 diff 点击弹窗里的"这处改动排出来长什么样"缩略图。--compare 的
        REV 与 session compare 同一语义（git rev 或旧副本路径，须与当初出
        changes 的那份一致，change 编号才对得上）。返回 (returncode, stdout)；
        PNG 是否落盘由调用方检查 out_path。

        走 png 而不是自己从 diff PDF 裁：png 按字形边界自动收边（--context
        的页边距），比拿 bbox 硬裁好看。
        '''
        if self.pid is None:
            return None, None
        from setzer.helpers.phitex_compare import looks_like_rev
        if looks_like_rev(baseline_ref):
            reference = baseline_ref
        else:
            reference = os.path.abspath(baseline_ref)
        returncode, stdout = self._call(
            self._session_args('png', '--compare', reference,
                               '--change', str(change_n), '--out', out_path),
            timeout=timeout)
        return returncode, stdout

    def alive(self):
        '''watch 进程是否还活着。

        用 `session status` 的退出码判定：0（构建正常）与 1（文档有错）都表示
        watch 在跑，3 才是 "no phitex watch with pid ... runs"。实测 phitex
        1.0.2 的 status 沿用 wait 的引擎语义，**不是**只在无错时才返回 0——
        按 `== 0` 判定会把"文档正报错"的 watch 误判成死的，于是每次报错都白
        重启一次全量构建。

        重建 session 之前先问它，能区分"watch 死了"与"wait 只是没等到"——
        后者重启会白丢增量图（下一轮变全量重编）。
        '''
        if self.pid is None:
            return False
        returncode, _ = self._call(self._session_args('status', '--json'))
        return returncode in (0, 1)

    def stop(self):
        if self.pid is None:
            return
        # -y：watch 退出前会问"要不要写出完整 PDF"，后台终止时无人应答。
        self._call(self._session_args('stop', '-y'))
        self.pid = None

    def cancel_active_call(self):
        '''终止在途的 session 子命令（停止构建用），不碰 watch 本身。

        只杀这条客户端子进程：watch 的增量图还在，下一轮构建仍是增量。
        被杀的 `wait` 会以非 0/1 退出，run_via_phitex_session 的
        force_building_to_stop 检查据此丢弃本轮结果，不再走重启分支。
        '''
        with self._call_lock:
            process = self._active_call
        if process is None:
            return
        try:
            process.terminate()
        except OSError:
            return

        def _escalate():
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try: process.kill()
                except OSError: pass

        threading.Thread(target=_escalate, daemon=True).start()

    def _session_args(self, subcommand, *extra):
        return [self._executable(), 'session', subcommand,
                '--session', str(self.pid)] + list(extra)

    def _call(self, command, timeout=_CALL_TIMEOUT_S, track=False, env=None):
        '''在 worker 线程里同步跑一条 phitex 子命令，返回 (returncode, stdout)。

        timeout 只在 communicate 上生效（进程起不来/启动阻塞由 Popen 层的
        异常兜住）。compare 的 diff 构建首跑要 prime + 重排标记文本，远超
        普通 6ms 子命令，调用方按需放宽。

        track=True 只给 start/build 这类"构建路径"用：它们可能阻塞数分钟，
        停止构建要能精确中断它们（cancel_active_call），而 compare/where
        这类旁路命令不该被停止按钮误杀。
        '''
        # Flatpak 下 phitex 在宿主上，整条命令要经 flatpak-spawn --host 转出去。
        try:
            process = popen_no_window(
                sandbox.spawn_argv(command),
                cwd=os.path.dirname(self.tex_filename) or None,
                env=build_env() if env is None else env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, errors='replace')
        except (FileNotFoundError, OSError):
            return None, None
        if track:
            with self._call_lock:
                self._active_call = process
        try:
            try:
                stdout, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                return None, None
            return process.returncode, stdout
        finally:
            if track:
                with self._call_lock:
                    if self._active_call is process:
                        self._active_call = None

    @staticmethod
    def _first_json_object(stdout):
        for line in (stdout or '').splitlines():
            line = line.strip()
            if line.startswith('{'):
                try:
                    return json.loads(line)
                except ValueError:
                    continue
        return None

    @staticmethod
    def _last_json_object(stdout):
        '''`--json` 事件流里的最后一个对象（最终状态），坏行跳过。

        `wait --json` 的文档是"one JSON object a line"：中间事件在前、最终
        Status 在后。取第一条会把事件当成构建状态（实测 1.0.4 每次只有一行，
        但按文档语义取最后一条才是对的）。
        '''
        found = None
        for line in (stdout or '').splitlines():
            line = line.strip()
            if line.startswith('{'):
                try:
                    found = json.loads(line)
                except ValueError:
                    continue
        return found


# PhiTeX 的 problem.kind 到 NeoSetzer 日志分桶的映射。overfull/underfull 归
# badbox（与 latex_log_parser 的输出一致，构建日志按同一列渲染），reference/
# font/other 这类非致命项归 warning。
_BADBOX_KINDS = frozenset(('overfull', 'underfull'))


def build_succeeded(status):
    '''`session status --json` 是否表示这次构建没有错误。

    实测 phitex 1.0.2 的 status 同时带 `errors`（整数）与 `ok`（布尔），
    文档有错时 `errors: 2, ok: false`，正常时 `ok: true`。返回值是三态：
    True / False 之外还有 None（结构不认识，例如 "no phitex watch with pid"
    那种错误 JSON）——调用方据此不要冒充成功，也不要假装失败。
    '''
    if not isinstance(status, dict):
        return None
    if 'error' in status:
        return False
    errors = status.get('errors')
    if isinstance(errors, int) and not isinstance(errors, bool):
        return errors == 0
    ok = status.get('ok')
    if isinstance(ok, bool):
        return ok
    return None


def to_log_messages(problems, project_root, main_tex_filename):
    '''把 `session problems --json` 转成 log_messages 的既有结构。

    结构必须是 {filename: {'error': [...], 'warning': [...], 'badbox': [...]}}，
    每个元素是 (error_type_or_None, line_number, text) 三元组——构建日志、
    行内波浪线和跳转都按它取值（见 builder_build_latex 里的同构注释）。

    PhiTeX 报的 file 是相对项目根的路径（实测 `bad.tex`），而 NeoSetzer 全
    按绝对路径索引，故在此展开；解析不出根目录时退回主文件所在目录。
    '''
    log_items = dict()
    for problem in problems or []:
        if not isinstance(problem, dict):
            continue
        kind = (problem.get('kind') or '').lower()
        severity = (problem.get('severity') or '').lower()
        if severity == 'error' or kind == 'error':
            bucket = 'error'
        elif kind in _BADBOX_KINDS:
            bucket = 'badbox'
        else:
            bucket = 'warning'
        text = problem.get('message') or ''
        detail = (problem.get('detail') or '').strip()
        if detail and detail not in text:
            text = '{}\n{}'.format(text, detail)
        line_number = problem.get('line')
        filename = problem.get('file') or main_tex_filename
        if not os.path.isabs(filename):
            base = project_root or os.path.dirname(main_tex_filename)
            filename = os.path.abspath(os.path.join(base, filename))
        log_items.setdefault(
            filename, {'error': [], 'warning': [], 'badbox': []})[bucket].append(
            (None, line_number if isinstance(line_number, int) else -1, text))

    for items in log_items.values():
        for bucket in items.values():
            bucket.sort(key=lambda item: item[1])
    return log_items

