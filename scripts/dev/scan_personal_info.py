#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
"""扫描仓库内容里的疑似个人信息（真实姓名、家目录、联系方式、凭据）。

两个来源的规则：

1. **通用高风险模式**（内置，不需要私密词表）
   家目录里的真实用户名、国内手机号、身份证号、非白名单邮箱、私钥与令牌。
   这些模式误报率低，可以直接进 CI，守住每一次 push。

2. **私密词表**（不入库）
   真实项目名、论文标题、昵称这类只有你知道的字符串。
   词表默认放在仓库外（~/.config/neosetzer/personal-patterns.txt），
   也可用环境变量 NEOSETZER_PRIVATE_PATTERNS 指定路径。
   **词表本身绝不能进仓库**，否则等于把要防的东西直接公开。

用法：

    python3 scripts/dev/scan_personal_info.py --staged     # 暂存区新增行（pre-commit 用）
    python3 scripts/dev/scan_personal_info.py --worktree   # 全部受版本控制的文件
    python3 scripts/dev/scan_personal_info.py --history    # 全部历史提交的新增行

退出码：命中即 1，否则 0。

词表文件格式：每行一个字面量，# 开头是注释，空行忽略；
以 re: 开头则按正则处理（Python 语法）。
"""

import argparse
import fnmatch
import os
import re
import subprocess
import sys

# --------------------------------------------------------------- 规则常量

# 家目录里出现这些名字属正常（测试夹具、CI 账号、文档示例）。
GENERIC_USERNAMES = frozenset({
    'user', 'u', 'users', 'username', 'user_name', 'yourname', 'your-name',
    'your-username', 'your_username', 'test', 'tester', 'testuser',
    'test-user', 'testing', 'example', 'exampleuser', 'example-user',
    'me', 'myself', 'someone', 'somebody', 'guest', 'anonymous', 'nobody',
    'dev', 'developer', 'ci', 'runner', 'builder', 'build', 'packaging',
    'foo', 'bar', 'baz', 'qux', 'alice', 'bob', 'carol', 'dave', 'eve',
    'mallory', 'john', 'jane', 'joe', 'placeholder', 'dummy', 'sample',
    'usr', 'usr2', 'writer', 'notes', 'home', 'path', 'dir', 'tmp',
    # 文档与测试里常见的示例账号
    'private', 'demo', 'e2e', 'buildslave', 'fake_user', 'fakeuser',
    'testuser2', 'builduser', 'runner', 'worker', 'ci',
    'ubuntu', 'wdio', 'wswebcreation', 'visibility', 'name', 'fr',
    # 占位路径与第三方仓库作者的本机目录名
    'workdir', 'device_list_page', 'niki', 'shell',
    # 通用角色名与测试夹具
    'agent', 'rc', 'egg', 'you', 'robot', 'ros', 'ubuntu2', 'music',
    'my', 'young', 'old', 'new',
})

# 家目录片段后面跟的是代码文件名时，那是相对路径而不是家目录：
# /home/AgentHomeScreen.kt 是测试夹具里的路径片段。
CODE_FILENAME_RE = re.compile(
    r'\.(kt|java|kt|py|ts|tsx|js|jsx|mjs|cjs|go|rs|c|cc|cpp|h|hpp|md|txt|'
    r'json|ya?ml|xml|html|css|scss|sh|bash|gradle|pro|cfg|ini)$',
    re.IGNORECASE)

# 允许出现的邮箱域名：示例域名、GitHub noreply、gettext 占位。
ALLOWED_EMAIL_DOMAINS = frozenset({
    'example.com', 'example.test', 'example.org', 'example.net',
    'example.invalid', 'localhost', 'test', 'invalid',
    'noreply.github.com', 'users.noreply.github.com', 'li.org',
    # 代码托管域：真人在 GitHub 上公开的邮箱用 users.noreply.github.com，
    # 源码里裸写的 @github.com 基本都是占位。
    'github.com', 'gitlab.com', 'codeberg.org', 'gitee.com',
    'codeload.github.com', 'raw.githubusercontent.com',
})

# 本地部分是通用词/协议词时不是邮箱：git@github.com 是 remote 地址，
# user@example.com 是文档占位。
GENERIC_EMAIL_LOCALS = frozenset({
    'git', 'ssh', 'http', 'https', 'www', 'example', 'user', 'name',
    'sample', 'demo', 'test', 'your', 'email', 'mail', 'noreply',
    'no-reply', 'contact', 'info', 'support', 'admin', 'hello', 'team',
    'dev', 'devnull', 'placeholder', 'somebody', 'someone', 'nobody',
    # Kotlin 的 this@Label / it@Label 是标签引用，不是邮箱
    'this', 'it', 'self', 'you',
})

# 这些路径里出现邮箱是公开署名（上游作者、译者、维护者），不报警。
PATH_ALLOWLIST = (
    'AUTHORS.md',
    'NOTICE',
    'SECURITY.md',
    '.mailmap',
    'po/',
    'data/debian/copyright',
    'data/resources/themes/',
    'data/resources/help/',
    'data/resources/language-specs/',
    'setzer/dialogs/about/about.py',
    '.github/',
    '.agents/',
    'THIRD-PARTY-NOTICES.md',
    '*.doap',
)

# 扫描器自身、白名单文件与扫描器的用例整条跳过：
# 扫描器的用例按定义就得含有真实的敏感样例，
# 它的职责是验证规则生效，不是自己过规则。
FULL_SKIP = (
    'scripts/dev/scan_personal_info.py',
    'scripts/dev/scan-allowlist.txt',
    'tests/python/test_scan_personal_info.py',
)

# 这些路径只豁免身份类规则（家目录用户名、邮箱）。
SELF_SKIP = FULL_SKIP

# 单文件大小上限：超过就不扫（多半是二进制、生成物或 vendored 大资源）。
MAX_FILE_BYTES = 2 * 1024 * 1024

# 单行长度上限：压缩后的 bundle 可能有几 MB 一行，正则扫它太贵。
MAX_LINE_CHARS = 2000

_DIGIT_RE = re.compile(r'[0-9]')

# 凭据类规则的触发词：先用它筛一遍，避免每行都跑七八条正则。
_SECRET_TRIGGER_RE = re.compile(
    r'-----BEGIN|ghp_|github_pat_|glpat-|xox[baprs]-|AKIA|'
    r'api[_-]?key|secret|password|passwd|passphrase|token',
    re.IGNORECASE)

POSIX_HOME_RE = re.compile(r'/home/([A-Za-z0-9_.-]+)')
MAC_HOME_RE = re.compile(r'/Users/([A-Za-z0-9_.-]+)')
WIN_HOME_RE = re.compile(r'[A-Za-z]:[\\/]Users[\\/]([A-Za-z0-9_.-]+)')
# 邮箱：本地部分须以字母开头，顶级域须以字母开头——
# 否则 npm 包名（react@19.0.0）和图标文件名（0@-symbolic.svg）会被误判。
# 邮箱：本地部分至少两个字符；域名每一段都得以字母开头——
# 否则 icon@2x.png、vitest@4.1.7.patch 这类文件名/包名会被误判。
EMAIL_RE = re.compile(
    r'(?<![A-Za-z0-9._%+-])([A-Za-z0-9][A-Za-z0-9._%+-]{1,})'
    r'@([A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z][A-Za-z0-9-]*)+)'
)
# 前后都不得是字母数字，否则会命中 hex 校验和里的数字串。
CN_MOBILE_RE = re.compile(r'(?<![0-9A-Za-z])1[3-9][0-9]{9}(?![0-9A-Za-z])')
CN_ID_RE = re.compile(
    r'(?<![0-9A-Za-z])[1-9][0-9]{5}'
    r'(?:19|20)[0-9]{2}'
    r'(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])'
    r'[0-9]{3}[0-9Xx](?![0-9A-Za-z])'
)

# 私钥块单独列：它绝不会出现在测试夹具里，不该走假凭据过滤器。
PRIVATE_KEY_RE = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')

# 凭据类：模式明确、误报极低，一律生效，不受路径白名单影响。
SECRET_RES = (
    (re.compile(r'\bghp_[A-Za-z0-9]{30,}'), 'GitHub token'),
    (re.compile(r'\bgithub_pat_[A-Za-z0-9_]{30,}'), 'GitHub 细粒度 token'),
    (re.compile(r'\bglpat-[A-Za-z0-9_-]{20,}'), 'GitLab token'),
    (re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}'), 'Slack token'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), 'AWS access key id'),
    (re.compile(r'\bsk-[A-Za-z0-9_-]{20,}'), 'API 密钥'),
)

# 假 token 的特征：真实 token 是随机串，这些标记几乎不会出现在真凭据里。
FAKE_TOKEN_HINTS = (
    'test', 'fake', 'example', 'dummy', 'xxx', '123456', 'placeholder',
    'sample', 'redacted', 'token', 'secret', 'private', 'notreal', 'demo',
)

# 形如 secret = "..." 的硬编码凭据。值太短或明显是占位符就不报。
ASSIGNED_SECRET_RE = re.compile(
    r'''(?i)\b(?:api[_-]?key|secret|password|passwd|passphrase|token)\b'''
    r'''\s*[:=]\s*["']([^"']{16,})["']'''
)
PLACEHOLDER_HINTS = (
    'example', 'dummy', 'placeholder', 'changeme', 'change_me', 'your',
    'xxxx', 'fake', 'sample', 'test', 'todo', 'none', 'null', 'redacted',
    # 测试夹具里最常见的几类占位凭据名
    'secret', 'token', 'key', 'fixture', 'mock', 'invalid', 'synthetic',
    'not-a-real', 'must-not', 'placeholder-value', 'demo', 'backup',
)

# 词表默认查找位置（仓库外优先，绝不与代码同处一个仓库）。
# 第一条是全机通用词表：机器上所有仓库共用同一份，改一处全机生效。
DEFAULT_PRIVATE_PATTERNS = (
    os.path.join('~', '.config', 'personal-info-scan', 'patterns.txt'),
    os.path.join('~', '.config', 'neosetzer', 'personal-patterns.txt'),
    os.path.join('scripts', 'dev', 'private', 'patterns.txt'),
)


class Hit(object):
    """一处命中。"""

    __slots__ = ('path', 'lineno', 'rule', 'snippet', 'hint')

    def __init__(self, path, lineno, rule, snippet, hint):
        self.path = path
        self.lineno = lineno
        self.rule = rule
        self.snippet = snippet
        self.hint = hint

    def __str__(self):
        return '{}:{}  [{}] {}'.format(self.path, self.lineno, self.rule,
                                       self.snippet)


def _is_placeholder(value):
    low = value.lower()
    return any(hint in low for hint in PLACEHOLDER_HINTS)


def _shannon(text):
    """香农熵：用来区分真凭据与测试夹具里的人类可读占位串。"""
    import math
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(text)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def _looks_like_real_secret(value):
    """这个硬编码值像真凭据吗？

    测试套件里满是 secret = "refresh-coalesce-secret" 这类夹具，
    一律按真凭据报会把警告淹掉，最后没人看。这里按长度、字符构成、
    熵值与占位词四条筛，只留下真正像凭据的。
    """
    if len(value) < 24:
        return False
    if '${' in value or '$(' in value or '%s' in value:
        return False
    if not (any(c.isdigit() for c in value) and any(c.isalpha() for c in value)):
        return False
    if _is_placeholder(value):
        return False
    if re.fullmatch(r'[A-Za-z]+([-_.][A-Za-z]+)*', value):
        return False
    return _shannon(value) >= 4.0


def _is_example_domain(domain):
    """RFC 2606 保留域与含 example 标签的域名：文档里的占位邮箱。"""
    labels = domain.lower().split('.')
    if labels[-1] in ('example', 'invalid', 'test', 'localhost', 'local'):
        return True
    return 'example' in labels


def load_private_patterns(path):
    """读私密词表，返回 [(kind, pattern), ...]。

    kind 为 literal 或 regex。文件不存在时返回空列表——
    词表是可选的，通用规则仍要生效。
    """
    patterns = []
    if not path or not os.path.isfile(path):
        return patterns
    with open(path, encoding='utf-8') as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith('#'):
                continue
            if line.startswith('re:'):
                body = line[3:].strip()
                if not body:
                    continue
                try:
                    patterns.append(('regex', re.compile(body)))
                except re.error as exc:
                    raise SystemExit('词表里的正则不合法：{}（{}）'.format(body, exc))
            else:
                patterns.append(('literal', line))
    return patterns


def find_private_pattern_files(explicit=None):
    """列出实际存在的词表文件。"""
    candidates = []
    if explicit:
        candidates.append(explicit)
    else:
        env = os.environ.get('NEOSETZER_PRIVATE_PATTERNS')
        if env:
            candidates.append(env)
        candidates.extend(DEFAULT_PRIVATE_PATTERNS)
    found = []
    for item in candidates:
        real = os.path.expanduser(item)
        if os.path.isfile(real):
            found.append(real)
    return found


class Scanner(object):
    """按规则扫描单行文本。"""

    def __init__(self, private_patterns=None, extra_allowlist=None,
                 allowed_emails=None, exempt_private=False):
        self.private_patterns = private_patterns or []
        self.extra_allowlist = tuple(extra_allowlist or ())
        self.allowed_emails = frozenset(
            e.lower() for e in (allowed_emails or ()))
        self.exempt_private = exempt_private
        # 字面量词条合成一条正则：逐行做 N 次 in 检查在百万行级别上太慢。
        literals = [p for kind, p in self.private_patterns if kind == 'literal']
        self.private_literal_re = (
            re.compile('|'.join(re.escape(x) for x in literals))
            if literals else None)
        # 首字符字符类：绝大多数代码行一个都碰不到，先用一条正则筛掉，
        # 比直接跑那条几十项的交替正则快一个数量级。
        self.private_first_re = (
            re.compile('[' + re.escape(''.join(sorted(set(x[0] for x in literals)))) + ']')
            if literals else None)
        self.private_regexes = [p for kind, p in self.private_patterns
                                if kind == 'regex']

    def path_allowed(self, path):
        """该路径是否豁免身份类规则（家目录用户名、邮箱）。

        凭据与证件号规则不受影响——那些不是公开署名，任何路径都要拦。
        """
        normalized = path.replace(os.sep, '/')
        if normalized.startswith(SELF_SKIP):
            return True
        for pattern in self.extra_allowlist:
            if fnmatch.fnmatch(normalized, pattern):
                return True
        for prefix in PATH_ALLOWLIST:
            # 既支持目录前缀（po/），也支持通配（*.doap）
            if normalized.startswith(prefix) or fnmatch.fnmatch(normalized, prefix):
                return True
        return False

    def scan_line(self, path, lineno, text):
        hits = []
        # 超长行多半是压缩产物或打包结果：逐行正则代价极高，
        # 而且个人姓名/学号不会写在单行几 MB 的 bundle 里。
        if len(text) > MAX_LINE_CHARS:
            return hits
        normalized = path.replace(os.sep, '/')
        if normalized.startswith(FULL_SKIP):
            return hits
        identity_ok = not self.path_allowed(path)

        if identity_ok and ('/' in text or ':' in text):
            for regex in (POSIX_HOME_RE, MAC_HOME_RE, WIN_HOME_RE):
                for match in regex.finditer(text):
                    name = match.group(1)
                    # 文件名里常带后缀（xxxxx.test.ts），只看第一段
                    if name.lower() in GENERIC_USERNAMES:
                        continue
                    if name.split('.')[0].lower() in GENERIC_USERNAMES:
                        continue
                    if 'xxx' in name.lower():
                        continue
                    # 单字母家目录名基本是占位（/home/a b/ 这类测试路径）
                    if len(name) < 2:
                        continue
                    # 占位写法（/Users/...）不算真实用户名
                    if not any(ch.isalnum() for ch in name):
                        continue
                    # 后面跟代码文件名的，是相对路径不是家目录
                    if CODE_FILENAME_RE.search(name):
                        continue
                    hits.append(Hit(path, lineno, 'HOME_USERNAME', match.group(0),
                                    '家目录里的本机用户名：换成 /home/user/ 之类的通用占位'))

        if _DIGIT_RE.search(text):
            for match in CN_MOBILE_RE.finditer(text):
                digits = match.group(0)
                # 真手机号的 11 位数字里不同数字通常有七八个；
                # 只有三个以内不同数字的多半是 15550001111 这类测试夹具假号码
                if len(set(digits)) <= 3:
                    continue
                hits.append(Hit(path, lineno, 'CN_MOBILE', digits,
                                '疑似国内手机号：换成示例号码或占位符'))

            for match in CN_ID_RE.finditer(text):
                hits.append(Hit(path, lineno, 'CN_ID', match.group(0),
                                '疑似身份证号：换成示例号码或占位符'))

        if identity_ok and '@' in text:
            for match in EMAIL_RE.finditer(text):
                local = match.group(1).lower()
                domain = match.group(2).lower()
                if local in GENERIC_EMAIL_LOCALS:
                    continue
                # 允许清单里是完整地址，要拿整串比，不能只比本地部分
                if match.group(0).lower() in self.allowed_emails:
                    continue
                if domain in ALLOWED_EMAIL_DOMAINS or _is_example_domain(domain):
                    continue
                hits.append(Hit(path, lineno, 'EMAIL', match.group(0),
                                '非白名单邮箱：确认是公开署名，否则换成占位'))

        if _SECRET_TRIGGER_RE.search(text):
            for match in PRIVATE_KEY_RE.finditer(text):
                hits.append(Hit(path, lineno, 'SECRET', match.group(0),
                                '疑似私钥：改用环境变量或密钥库，不要写进仓库'))

            for regex, label in SECRET_RES:
                for match in regex.finditer(text):
                    token = match.group(0).lower()
                    # 测试里常有刻意构造的假 token 来验证脱敏逻辑
                    if any(hint in token for hint in FAKE_TOKEN_HINTS):
                        continue
                    hits.append(Hit(path, lineno, 'SECRET', match.group(0),
                                    '疑似{}：改用环境变量或密钥库，不要写进仓库'.format(label)))

            for match in ASSIGNED_SECRET_RE.finditer(text):
                value = match.group(1)
                if not _looks_like_real_secret(value):
                    continue
                hits.append(Hit(path, lineno, 'SECRET', match.group(0)[:40],
                                '疑似硬编码凭据：改用环境变量或密钥库，不要写进仓库'))

        if self.exempt_private:
            return hits
        if self.private_literal_re is not None and self.private_first_re.search(text):
            for match in self.private_literal_re.finditer(text):
                hits.append(Hit(path, lineno, 'PRIVATE', match.group(0),
                                '命中私密词表：换成合成示例值'))
        for pattern in self.private_regexes:
            for match in pattern.finditer(text):
                hits.append(Hit(path, lineno, 'PRIVATE', match.group(0),
                                '命中私密词表：换成合成示例值'))
        return hits


# --------------------------------------------------------------- 内容来源


def _run_git(repo, args):
    proc = subprocess.run(['git'] + args, cwd=repo, capture_output=True,
                          text=True, errors='replace')
    if proc.returncode != 0:
        raise SystemExit('git {} 失败：{}'.format(' '.join(args), proc.stderr.strip()))
    return proc.stdout


def parse_added_lines(diff_text):
    """从 unified diff 里抽出新增行，产出 (路径, 行号, 内容)。"""
    path = None
    new_ln = 0
    for line in diff_text.splitlines():
        if line.startswith('+++ '):
            target = line[4:].strip()
            if target == '/dev/null':
                path = None
            else:
                path = target[2:] if target.startswith('b/') else target
            continue
        if line.startswith('diff --git') or line.startswith('--- '):
            continue
        if line.startswith('@@'):
            match = re.match(r'@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@', line)
            new_ln = int(match.group(1)) if match else 0
            continue
        if line.startswith('+') and path is not None:
            yield path, new_ln, line[1:]
            new_ln += 1


def iter_staged_lines(repo):
    diff = _run_git(repo, ['diff', '--cached', '--unified=0',
                           '--diff-filter=ACMR', '--no-color'])
    for item in parse_added_lines(diff):
        yield item


def iter_worktree_lines(repo):
    listing = _run_git(repo, ['ls-files', '-z'])
    for path in listing.split('\0'):
        if not path:
            continue
        try:
            full = os.path.join(repo, path)
            # 超大文件多半是二进制或生成物，扫不动也没必要
            if os.path.getsize(full) > MAX_FILE_BYTES:
                continue
            with open(full, encoding='utf-8') as handle:
                content = handle.read()
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            yield path, lineno, line


def iter_history_lines(repo):
    diff = _run_git(repo, ['log', '--all', '-p', '--unified=0', '--no-color'])
    commit = ''
    path = None
    new_ln = 0
    for line in diff.splitlines():
        if line.startswith('commit '):
            commit = line[7:].strip()
            path = None
            continue
        if line.startswith('+++ '):
            target = line[4:].strip()
            path = None if target == '/dev/null' else (
                target[2:] if target.startswith('b/') else target)
            continue
        if line.startswith('diff --git') or line.startswith('--- '):
            continue
        if line.startswith('@@'):
            match = re.match(r'@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@', line)
            new_ln = int(match.group(1)) if match else 0
            continue
        if line.startswith('+') and path is not None:
            yield '{}@{}'.format(path, commit[:8]), new_ln, line[1:]
            new_ln += 1


# ------------------------------------------------------------------- 入口


def repo_has_remote(repo):
    """仓库是否配置了远程。

    纯本地仓库（没绑 remote）没有发布通道，拦提交纯属白添摩擦——
    真要发布时再加 remote，那时起保护自动生效。
    """
    if not repo or not os.path.isdir(repo):
        return False
    try:
        proc = subprocess.run(['git', 'remote'], cwd=repo, capture_output=True,
                              text=True, errors='replace')
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    return bool(proc.stdout.strip())


def repo_is_exempt(repo):
    """整仓豁免：仓库根有 .scan-exempt 文件时，私密词表规则不再生效。

    用于「这个仓库就是本人的私人作业或资料，真名学号本来就该出现」。
    只豁免私密词表；凭据、证件号、手机号规则照常生效。
    """
    if not repo:
        return False
    return os.path.isfile(os.path.join(repo, '.scan-exempt'))


def load_allowed_emails(repo=None):
    """读取「全局允许的邮箱」清单。

    用于「本人已公开的联系方式」这类刻意保留的署名：
    它们出现在打包元数据、署名文件里是有意为之，不该每次都拦。
    """
    candidates = [
        os.path.join('~', '.config', 'personal-info-scan', 'allowed-emails.txt'),
    ]
    if repo:
        candidates.append(os.path.join(repo, 'scripts', 'dev', 'allowed-emails.txt'))
    emails = []
    for item in candidates:
        path = os.path.expanduser(item)
        if not os.path.isfile(path):
            continue
        with open(path, encoding='utf-8') as handle:
            for raw in handle:
                line = raw.strip()
                if line and not line.startswith('#'):
                    emails.append(line)
    return emails


def load_allowlist(repo):
    """读取路径白名单。

    三处来源合并：全机的 ~/.config/personal-info-scan/allowlist.txt、
    仓库内的 scripts/dev/scan-allowlist.txt、仓库根的 .scan-allowlist.txt。
    """
    candidates = [
        os.path.join('~', '.config', 'personal-info-scan', 'allowlist.txt'),
    ]
    if repo:
        candidates.append(os.path.join(repo, 'scripts', 'dev', 'scan-allowlist.txt'))
        candidates.append(os.path.join(repo, '.scan-allowlist.txt'))
    patterns = []
    for item in candidates:
        path = os.path.expanduser(item)
        if not os.path.isfile(path):
            continue
        with open(path, encoding='utf-8') as handle:
            for raw in handle:
                line = raw.strip()
                if line and not line.startswith('#'):
                    patterns.append(line)
    return patterns


def scan(repo, sources, private_files, quiet=False):
    patterns = []
    for item in private_files:
        patterns.extend(load_private_patterns(item))
    scanner = Scanner(patterns, load_allowlist(repo),
                     load_allowed_emails(repo), repo_is_exempt(repo))

    hits = []
    for path, lineno, text in sources:
        hits.extend(scanner.scan_line(path, lineno, text))

    if hits and not quiet:
        print('scan-personal-info：命中 {} 处疑似个人信息'.format(len(hits)))
        print()
        for hit in hits:
            print('  {}'.format(hit))
            print('      → {}'.format(hit.hint))
        print()
        if private_files:
            print('私密词表：{}'.format(', '.join(private_files)))
        else:
            print('未找到私密词表（可选）：~/.config/neosetzer/personal-patterns.txt')
        print('通用规则始终生效；私密词表用于覆盖只有你知道的字符串。')
    return hits


def main(argv=None):
    parser = argparse.ArgumentParser(description='扫描仓库里的疑似个人信息')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--staged', action='store_true',
                       help='扫描暂存区的新增行（pre-commit 用）')
    group.add_argument('--worktree', action='store_true',
                       help='扫描全部受版本控制的文件')
    group.add_argument('--history', action='store_true',
                       help='扫描全部历史提交的新增行')
    parser.add_argument('--patterns', help='私密词表路径（多个用逗号分隔）')
    parser.add_argument('--only-published', action='store_true',
                        help='仓库没配 remote 就跳过（钩子用：没发布通道就不拦）')
    parser.add_argument('--quiet', action='store_true', help='只影响退出码')
    args = parser.parse_args(argv)

    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

    if args.staged and args.only_published and not repo_has_remote(repo):
        print('scan-personal-info：仓库未配置 remote，没有发布通道，跳过')
        return 0

    if args.staged:
        sources = iter_staged_lines(repo)
    elif args.history:
        sources = iter_history_lines(repo)
    else:
        sources = iter_worktree_lines(repo)

    if args.patterns:
        private_files = [os.path.expanduser(item)
                         for item in args.patterns.split(',') if item.strip()]
    else:
        private_files = find_private_pattern_files()

    hits = scan(repo, sources, private_files, quiet=args.quiet)
    return 1 if hits else 0


if __name__ == '__main__':
    sys.exit(main())
