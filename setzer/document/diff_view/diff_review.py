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

'''Diff：把 `phitex session compare` 的结果接到预览，供逐处审阅。

名字里不再有 "AI"：这个视图回答的是「文档相对基线变了什么」，改动可能来自
agent，也可能来自用户自己。原始的 "AI Diff" 只服务"agent 改完看一眼"这一个
场景，于是它同时产生了三个体验问题——分不清谁改的、出现时机不可预测、关掉
之后再无入口。本模块按三层组织这三件事：

* **baseline（比什么）**：一个引用（git 快照 sha 或旧主文件副本路径）+ 武装
  时刻的正文。来源有三种：AI 发送前自动取、git HEAD、用户手动「Set
  baseline」。基线**不随视图关闭而丢弃**——这是"关掉之后还能再看"的前提；
  只有显式 Clear baseline 或新一轮取基线才换掉它。
* **result（算出了什么）**：compare 产出的 diff PDF 路径 + changes + 归属。
  只由构建门控驱动更新，与用户是否正在看无关。
* **view（此刻看不看）**：由预览面板的档位表达。档位对可编译的 LaTeX
  文档常驻：进入时按 result 决定显示 diff PDF 还是空状态页。

数据链：基线就绪 → agent 改磁盘 → 周期重载 → 自动构建 → BuildSystem 在
PhiTeX live 构建成功后调 diff_after_build → 后台线程跑
`session compare <引用> --json` → 解析成矩形 + change 列表 → GLib.idle_add
交付 preview.set_diff_result。

与 ChangeHighlight 同一套线程纪律（lock/_running/_stale/_shutdown）：查询
在子进程里（首跑要 prime + 重排标记文本，秒级），而 PhiTeX 增量构建间隔
只有十几毫秒，不防堆积就会线程雪崩。compare 复用同一个 JOB-diff 旁路
session（PhiTeX 语义：第二次 compare 是对上次标记文本的一次编辑），所以
成功后**不**调 compare_stop——停了反而丢掉复用，下一轮要重新 fork。

已知边界：compare 的 REV 传主文件快照路径时只有主文件文本被替换，
\\input/\\include 子文件读当前版——多文件文档的子文件改动看不出来
（compare.rs 的 OldCopy 语义）。要覆盖子文件得走 git rev。

Git 页的文件 diff 复用同一管线：REV 直接传 'HEAD'（工作区 vs HEAD，
子文件盲区天然消除），交付走同一 set_diff_result / set_mode('diff')；
结果 dict 带 source='git'，且发起前解除武装（baseline_ref=None）防止
后续自动构建的 AI compare 覆盖该结果。
'''

import os
import shutil
import tempfile
import time

import threading

from gi.repository import GLib

from setzer.document.build_system.phitex_session.phitex_session import PhitexSession
from setzer.document.diff_view import blocks
from setzer.document.diff_view import compare_backend
from setzer.document.diff_view.provenance import ProvenanceLedger
from setzer.helpers import phitex_compare

# compare 的首跑要 prime（定义构建）+ 重排标记文本，大文档远超普通 6ms
# 子命令；给一个宽裕上限，超时视为本轮放弃（横幅不亮，不假装成功）。
COMPARE_TIMEOUT_S = 600

# 自动构建后的实时 compare 不在构建一结束就立刻发起，而是等正文再静止
# 一段时间。PhiTeX 的 `session compare` 在 watch 主循环上同步构建 diff 文档
# （见 phitex watch.rs 的 Ask::Compare），首次/大改时可达数十秒；若每次
# 150ms 停顿触发的自动构建后都立刻 compare，用户接下一键时自动构建的
# `session wait` 就会被排在 compare 后面，界面一直计时、正式 PDF 迟迟不更新。
# 静止窗口内的新键入会取消待发的 compare，只在新一轮构建完成后重新计时。
AUTO_COMPARE_QUIET_MS = 1000
# compare 本身很慢（大文档/首次 prime）时，下一轮要求更长的静止窗口，尽量
# 避免用户很快就会继续编辑时把它叫醒、占住 watch。
AUTO_COMPARE_SLOW_S = 3.0
AUTO_COMPARE_SLOW_QUIET_MS = 2500

# 基线来源。'ai' = AI 发送前自动快照；'git' = 对比 HEAD；'manual' = 用户
# 在 Diff 空状态里显式取基线。三者只影响文案与归属推断的初始假设，不影响
# compare 本身。
BASELINE_AI = 'ai'
BASELINE_GIT = 'git'
BASELINE_MANUAL = 'manual'

# 基线来源的偏好顺序：Diff 的本义是"相对上一次提交改了什么"，所以只要文档
# 在 git 仓库里，默认就拿 HEAD 当基线——人与 agent 的改动都会出现，而不是
# 只在"有 AI 任务"的时候才有东西看。这个顺序用于"懒取默认基线"。

# diff_after_build 的结果码。手动刷新（空状态里的 Refresh）需要据此给反馈：
# 什么都不做也要说一声，否则用户只会觉得按钮坏了。
DIFF_STARTED = 'started'          # 已发起 compare（结果稍后送达）
DIFF_IDENTICAL = 'identical'      # 正文与基线一致，没有可比较的改动
DIFF_NO_BASELINE = 'no-baseline'  # 还没取基线
DIFF_NO_SESSION = 'no-session'    # 没有可用的 compare 后端
DIFF_MANUAL_ONLY = 'manual-only'  # 通用后端只在手动触发时运行
DIFF_ACCEPTED_QUEUED = 'accepted-queued'  # 临时预览激活，全量比较让位、临时视图自行重排

# "AI 任务可能正在写文件"的时间窗。三个发送入口调用 mark_agent_activity()
# 开窗；窗内磁盘上的改动算 agent，窗外算人。取 30 分钟是因为一次 agent 任务
# 跑十几分钟很常见，而"人在发送后恰好手工改同一个文件"的误判代价很低
# （只影响 compare 结果 owners 里的归属标注，不影响 diff 内容与通知——
# 通知早已不读归属，见 preview_presenter.on_diff_state_changed）。
AGENT_ACTIVITY_WINDOW_S = 30 * 60

# 整棵源码树指纹的复用窗口。增量构建每十几毫秒跑一轮门控，而
# source_fingerprint 要读主文件 + 递归 include 的全文并 sha256；主文件没动
# （典型是编辑 \input 子文件）时在这个窗口内直接复用旧值（详见
# _project_signature）。自动 compare 本身还要等 1s 静止窗口，1s 的指纹滞后
# 不会让结果更晚出现，却把子文件编辑时的整树读盘从每 150ms 一次降到每秒一次。
PROJECT_FINGERPRINT_TTL_S = 1.0


class DiffReview(object):
    '''每文档一个；由 BuildSystem 在构建成功后调用。'''

    def __init__(self, document, build_system):
        self.document = document
        self.build_system = build_system
        # 基线引用（None = 没有基线，构建后什么都不做）：
        # git 通道是私有快照 sha，文件通道是旧主文件副本路径——compare 两种
        # 都收，diff 粒度不同（git 全量、文件只主文件）。
        self.baseline_ref = None
        # 武装时刻的正文快照："正文变没变"的判定基准（buffer 直比，两条
        # 通道同一逻辑，不再回头读文件）。
        self.baseline_text = None
        # 基线来源（BASELINE_*）。决定空状态与通知的措辞。
        self.baseline_source = None
        # 基线武装时刻的文件名与文档目录：会话恢复时据此判断基线还能不能
        # 用（文档被另存为/移动后，旧快照指向的是另一个文件）。
        self.baseline_filename = None
        # 用户显式清过基线（Clear baseline）：此后**不再**自动取 HEAD。
        # 没有它，用户刚按下"清除基线"，下一次进出 Diff 档位就被
        # ensure_default_baseline 悄悄重新武装，显式意图被覆盖。
        # 显式 arm_baseline（Set baseline / AI 发送 / 对比 HEAD）会复位它。
        self._auto_baseline_suppressed = False
        self._lock = threading.Lock()
        self._running = False
        # 手动触发挂起标记（通用后端）：正式 PDF 还没出来时先记下，等本轮
        # 构建完成由 diff_after_build 消费并跑一次比较。
        self._pending_manual_compare = False
        # 当前在途后端（stop_compare 要拿它杀子进程/停 JOB-diff）。
        self._active_backend = None
        # 已被新后端替换的旧通用后端：等新结果交付后再清它们的临时目录，
        # 避免编译期间把正在显示的旧 diff PDF 删掉。
        self._stale_backends = []
        # 外部调用方（Git 页 PDF diff）占用 JOB-diff session 的占位标记。
        # 见 begin_external_compare / end_external_compare。
        self._external_compare = False
        # compare 比构建慢时，在跑的查询结束后补一次。
        self._stale = False
        # 基线代次：arm/clear/disarm 时自增，在途 compare 完成时据此丢弃
        # 旧基线算出的结果（否则会覆盖新基线并写错 _last_compared_text）。
        self._compare_generation = 0
        # 在途/排队查询是否由手动触发（非实时后端补跑不能丢掉 manual 标记）。
        self._running_manual = False
        self._stale_manual = False
        # 已排定但尚未发起的自动实时 compare：(backend, signature, pdf, source_id)。
        self._pending_auto_compare = None
        self._pending_auto_source = None
        # 上一次 compare 的耗时（秒）：用于慢文档拉长自动 compare 的静止窗口。
        self._last_compare_duration_s = 0.0
        self._shutdown = False
        # 上次成功 compare 时的正文 hash：同一文本不重复查询（自动构建会
        # 在 AI 编辑后连着跑好几轮，没有这条守卫每轮都白跑一次 compare）。
        self._last_compared_text = None
        # 最近一次查询是否请求级失败（latexdiff 崩溃/超时等）。失败不能
        # 写成 _last_compared_text，也不能在 UI 上被说成"零改动"。
        self.last_compare_failed = False
        self.last_compare_errors = []
        self.last_compare_backend = None
        # 整棵源码树指纹的缓存：(stat 键, 指纹, 采样时刻)。见
        # _project_signature。
        self._project_signature_cache = None
        # 全量结果的独立缓存：临时预览会再跑一次 compare，而 PhiTeX 的
        # JOB-diff.pdf 是固定路径、会被覆写。_full_result 里的 pdf 必须
        # 是复制到系统临时目录的副本，切回 Full 时才能和矩形一起还原。
        self._full_result = None
        self._full_signature = None
        self._full_pdf_copy = None
        # 仍被 preview.diff_result 引用的旧临时 PDF：延迟到结果替换后再删。
        self._deferred_pdf_copies = []
        # 全量 PDF 是否已安全复制。为 False 时绝不能跑合成 compare：它会把
        # 固定 JOB-diff.pdf 覆写掉，而 Full 缓存还指着同一个文件。
        self._full_pdf_preserved = True
        # 临时预览状态。generation 每次请求/离开自增，后台结果按它丢弃。
        self._accepted_preview_active = False
        self._accepted_generation = 0
        self._accepted_pending = False
        self._accepted_pdf_filename = None
        self._accepted_reference = None
        self._accepted_reference_is_temp = False
        # 已交付的临时预览请求键 (签名, 接受集合)。相同请求不重排——没有它，
        # 切回 Full 再切回来（或构建重跑）会重复跑一次合成 compare。
        self._accepted_delivered_key = None
        # 归属账本：记录"哪些行是谁改的"，见 provenance.py。仅用于给
        # compare 的 changes 标注 owner，不参与"要不要 compare"。
        self.ledger = ProvenanceLedger()
        # AI 活动时间窗的截止时刻（monotonic）。见 mark_agent_activity()。
        self._agent_active_until = 0.0
        # 基线对应的提交里没有这个文件（未跟踪/新建）：整篇都算新增。
        # 只用于在 UI 上解释这一现象，不影响 diff 本身。
        self.baseline_file_untracked = False
        # 用户键入 → 账本。Document 只负责广播（它不持有账本），连接归
        # 本对象；关文档时摘掉，避免账本被销毁后仍被回调。
        try:
            document.connect('diff_typed_lines', self._on_typed_lines)
        except (AttributeError, TypeError):
            # 测试桩 / 精简 Document 没有 Observable 接口：账本退化为
            # 只按外部写入记账（归属会偏向 unknown，不会标错人）。
            pass

    # ---- 归属 ----

    def _on_typed_lines(self, document, line_range):
        '''Document 发出的一次真实键入（0-based 闭区间）。'''
        if self._shutdown or self.baseline_ref is None:
            return
        # 新键入说明用户还在编辑：撤掉还没来得及发起的自动 compare，等这次
        # 构建完成、正文再次静止后由 diff_after_build 重新排。
        self._cancel_pending_auto_compare()
        try:
            start, end = line_range
        except (TypeError, ValueError):
            return
        self.ledger.note_typed(start, end)

    def mark_agent_activity(self):
        '''记一次"AI 任务正在进行"的时间戳。

        三个发送入口在取基线时顺带调用。归属账本据此决定"磁盘上冒出来的
        改动算谁的"：在时间窗内算 agent，窗外算人。

        为什么用时间窗而不是严格的起止事件：agent 是用户自己终端里的进程，
        NeoSetzer 拿不到它的退出信号；而"发送后的一段时间内文件被改"已经
        足够区分人自己保存和模型写盘。
        '''
        self._agent_active_until = time.monotonic() + AGENT_ACTIVITY_WINDOW_S

    def agent_in_flight(self):
        '''当前是否处于"AI 任务可能正在写文件"的时间窗内。'''
        return time.monotonic() < self._agent_active_until

    # ---- 基线 ----

    @property
    def has_baseline(self):
        return self.baseline_ref is not None

    def ensure_default_baseline(self):
        '''还没基线时，若文档在 git 仓库里就以 **HEAD** 为基线。

        这是"Diff 跟着 Git 版本一起动"的落点：用户不需要先按任何按钮，
        只要打开 Diff 档，看到的就是"相对上一次提交改了什么"——其中包括
        自己手改的内容，而不只是 agent 改的。

        注意用 HEAD 而不是 write_git_snapshot：后者是把**当前工作区**存成
        一个提交（"此刻的磁盘"），拿它当基线等于"和自己比"，diff 恒空。

        懒求值：只在用户真的要看（进档位）时调用一次，取 HEAD 正文要起
        一次 git 子进程。

        返回 True 表示这次真的取到了默认基线。
        '''
        if self._shutdown or self.baseline_ref is not None:
            return False
        if not self._git_integration_enabled():
            return False
        if getattr(self, '_auto_baseline_suppressed', False):
            # 用户显式清过基线：不要悄悄替他重新武装（见 __init__）。
            # 想回到"跟着 Git 动"就显式按一次 Set baseline / 对比 HEAD。
            return False
        filename = self.document.get_filename()
        if not filename:
            return False
        try:
            from setzer.vcs.git_repository import GitRepository
            if GitRepository.get_for_path(filename) is None:
                return False
        except Exception:
            # 没有 git 可执行文件 / 探测失败：当作"不在仓库"，静默回退到
            # 手动基线（空状态页会给入口）。
            return False
        from setzer.helpers import phitex_compare
        directory = os.path.dirname(filename)
        if not phitex_compare.has_head_commit(directory):
            # 空仓库（还没有任何提交）：HEAD 不存在，退到"当前工作区快照"
            # 没有意义（恒空 diff），直接留给用户手动取基线。
            return False
        # 基线钉成**具体提交 sha**，不写 'HEAD'：'HEAD' 会随提交前移，而
        # baseline_text 是取基线那一刻的快照，两者脱节就会在用户提交之后
        # 继续显示"已经提交过的改动"。钉成 sha 后"比的是哪次提交"是确定的；
        # 提交后要不要跟着前进，由 refresh_git_baseline() 明确决定。
        commit = phitex_compare.head_commit(directory)
        if not commit:
            return False
        text = phitex_compare.rev_file_text(directory, commit, filename)
        # 文件不在该提交里（新建/未跟踪）：整个文件都是新增，基线正文记空串，
        # compare 会把全部内容标成 add——这正是想要的语义（一个本该被跟踪的
        # .tex 反而被排除在外，本身就不是 diff 需要纠正的状况）。这里只记一
        # 个标记，让 UI 能把"整篇都是新增"解释出来，而不是让人以为数据显示坏了。
        self.baseline_file_untracked = text is None
        if text is None:
            text = ''
        self.arm_baseline(commit, text, source=BASELINE_GIT)
        return True

    def _git_integration_enabled(self):
        '''Git 总开关关闭时，默认 HEAD 基线与提交后跟随都不得启动 git。
        优先读文档持有的设置（与 Document 同时构造），延迟导入只用于
        脱离文档的调用/测试。'''
        settings = getattr(getattr(self, 'document', None), 'settings', None)
        if settings is not None:
            try:
                enabled = settings.get_value('preferences', 'git_integration')
                if isinstance(enabled, bool):
                    return enabled
                # 测试替身常返回 Mock；未显式给出布尔值时保持 Git 可用。
                return True
            except Exception:
                return True
        try:
            from setzer.app.service_locator import ServiceLocator
            enabled = ServiceLocator.get_settings().get_value(
                'preferences', 'git_integration')
            return enabled if isinstance(enabled, bool) else True
        except Exception:
            # 独立使用 DiffReview 的工具没有设置服务：保持原有 Git 行为。
            return True

    def refresh_git_baseline(self):
        """跟随 git 基线在提交后前移。

        语义：用户 commit 了，就一定期待 Diff 里的内容随之变化——那些改动
        已经进了提交，不该再作为"待审阅的改动"挂着。

        只在基线本身就是 git 通道时才动：手动基线 / AI 任务快照各有自己的
        起点含义，不能被一次提交悄悄改掉。

        返回 True 表示基线被前移了。
        """
        if (self._shutdown or self.baseline_source != BASELINE_GIT
                or not self._git_integration_enabled()):
            return False
        filename = self.document.get_filename()
        if not filename:
            return False
        from setzer.helpers import phitex_compare
        directory = os.path.dirname(filename)
        commit = phitex_compare.head_commit(directory)
        if not commit or commit == self.baseline_ref:
            return False
        text = phitex_compare.rev_file_text(directory, commit, filename)
        untracked = text is None
        if text is None:
            text = ''
        # 这里**故意不清** diff_accepted_blocks：块指纹是
        # sha1(kind + old_text + new_text + occurrence)，基线前移后受影响的
        # 块 old_text 变了，指纹自然失效（重新出现）；没受影响的块指纹不变，
        # 用户对它们的审阅进度该保住。全量清空会把"跟这次提交无关、用户已
        # 看过"的块重新弹出来，逼人再审一遍。孤儿 ID（改动已进提交、块消失）
        # 无害：split_accepted 只认当前结果里的块，load/dump 会去重。
        self.arm_baseline(commit, text, source=BASELINE_GIT)
        # arm_baseline 对 git 通道不重算这个标记；用取文本时的判断结果，
        # 而不是 text == ''（文件本身就是空的时候不该被说成"未跟踪"）。
        self.baseline_file_untracked = untracked
        return True

    def matches_current_text(self):
        '''当前正文是否与基线逐字相同。

        空状态页据此区分"没有改动"与"还在等构建"：用户撤销掉所有改动后
        两者看起来一样（都没有结果），但该说的话完全不同。
        '''
        if self.baseline_ref is None:
            return False
        try:
            return phitex_compare.baseline_matches(
                self.document.get_all_text(), self.baseline_text)
        except Exception:
            # 文档正在销毁等边缘路径：当作"不确定"，不要谎称没有改动。
            return False

    def arm_baseline(self, ref, text, source=BASELINE_AI):
        '''换上新基线（AI 发送 / Set baseline / 对比 HEAD 都走这里）。

        旧的 diff_result 故意保留：agent 可能跑几分钟，期间用户仍可翻看
        上一轮的审阅结果；新结果送达时自然覆盖。_last_compared_text 归零
        ——它是"本轮已出过结果"的标记，新一轮审阅重新计数；归属账本也
        重置（新基线是新起点）。

        注意：这里**不**清 diff_result。基线换了之后旧结果确实过期，但清
        空是 Preview 端的状态（会连带把用户正在看的视图踢回正式 PDF），
        由 Preview.set_diff_result(None) 统一收口。
        '''
        if source != BASELINE_GIT:
            # 非 git 通道没有"文件是否在提交里"这回事。
            self.baseline_file_untracked = False
        # 显式武装（Set baseline / AI 发送 / 对比 HEAD）：解除"别自动取基线"。
        self._auto_baseline_suppressed = False
        self.baseline_ref = ref
        self.baseline_text = text
        self.baseline_source = source
        self.baseline_filename = self.document.get_filename()
        self._cancel_pending_auto_compare()
        self._compare_generation = getattr(self, '_compare_generation', 0) + 1
        self._last_compared_text = None
        self.last_compare_failed = False
        self.last_compare_errors = []
        self.last_compare_backend = None
        self._discard_full_result()
        self._cleanup_accepted_reference()
        self._accepted_generation = getattr(self, '_accepted_generation', 0) + 1
        self._accepted_pending = False
        self._accepted_delivered_key = None
        self.ledger.reset(text)
        # 基线换新后，临时预览缓存已作废。是否立即重排由 presenter 的统一
        # 刷新路径决定（arm_baseline 的调用方都会踢一次刷新），这里不再
        # 自己排队，避免 accepted 模式下同一个请求跑两遍。

    def end_review(self):
        '''关闭 Diff 视图时调用：只停 JOB-diff，**不丢基线**。

        与旧实现的区别：以前这里连 baseline 一起清掉，于是"关掉之后再也
        看不出任何东西"——入口消失只是表象，根因是基线没了。现在基线
        的生命周期独立于视图，重开 Diff 会直接复用。
        '''
        self.stop_compare()

    def clear_baseline(self):
        '''显式丢弃基线（工具栏 Clear baseline / 文档不再适用时）。

        只清本对象的状态；diff_result 由 Preview.end_diff_review 统一清并
        广播，保证档位/视图/结果一处收口。
        '''
        ref = self.baseline_ref
        self.baseline_ref = None
        self.baseline_text = None
        self.baseline_source = None
        self.baseline_filename = None
        self.baseline_file_untracked = False
        # 显式清除：此后不再自动取 HEAD，直到用户显式武装一次基线。
        self._auto_baseline_suppressed = True
        self._cancel_pending_auto_compare()
        self._pending_manual_compare = False
        self._compare_generation = getattr(self, '_compare_generation', 0) + 1
        self._last_compared_text = None
        self.last_compare_failed = False
        self.last_compare_errors = []
        self.last_compare_backend = None
        self._discard_full_result()
        self._accepted_preview_active = False
        self._accepted_generation += 1
        self._accepted_pending = False
        self._accepted_delivered_key = None
        self._cleanup_accepted_reference()
        self.ledger.reset(None)
        if isinstance(ref, str) and os.path.isabs(ref):
            phitex_compare.clear_baseline(os.path.dirname(ref), os.path.basename(ref))
        self.stop_compare()

    def disarm(self):
        '''静默解除武装：不碰 JOB-diff、不删快照文件。

        Git 页的「工作区 vs HEAD」diff 复用同一个 JOB-diff 旁路 session：
        发起前必须解除武装，否则后续自动构建的 AI compare 会把 git diff
        结果覆盖掉（两者共用 preview 的 diff 槽位）。与 end_review 的
        区别：这里不能 stop_compare——那会打断紧接着要跑的 git compare；
        也不清快照（git 通道是 sha；文件通道留着无害，下次发送即覆盖）。
        '''
        self.baseline_ref = None
        self.baseline_text = None
        self.baseline_source = None
        self.baseline_filename = None
        self.baseline_file_untracked = False
        self._cancel_pending_auto_compare()
        self._pending_manual_compare = False
        self._compare_generation = getattr(self, '_compare_generation', 0) + 1
        self._last_compared_text = None
        self.last_compare_failed = False
        self.last_compare_errors = []
        self.last_compare_backend = None
        self._discard_full_result()
        self._accepted_preview_active = False
        self._accepted_generation += 1
        self._accepted_pending = False
        self._accepted_delivered_key = None
        self._cleanup_accepted_reference()
        self.ledger.reset(None)
        # Git 页的 PDF diff 换了一套新 changes：旧文档的接受/待定块指纹
        # 不能再沿用到新结果上，否则相同指纹的块会被直接隐藏。
        preview = getattr(self.document, 'preview', None)
        if preview is not None:
            accepted = getattr(preview, 'diff_accepted_blocks', None)
            if accepted:
                accepted.clear()
            undecided = getattr(preview, 'diff_undecided_blocks', None)
            if undecided:
                undecided.clear()
            if getattr(preview, 'diff_show_accepted', False):
                setter = getattr(preview, 'set_diff_show_accepted', None)
                if callable(setter):
                    setter(False)

    def capture_external_state(self):
        '''Git 页 PDF diff 发起前保存基线状态（disarm 之前调用）。

        失败兜底文本 diff 时原样恢复：disable 不能把用户已有的基线永久
        丢掉，否则点了一次没排出来的 git diff，原本的 Diff 视图就废了。
        '''
        preview = getattr(self.document, 'preview', None)
        accepted = getattr(preview, 'diff_accepted_blocks', None)
        undecided = getattr(preview, 'diff_undecided_blocks', None)
        return {
            'baseline_ref': self.baseline_ref,
            'baseline_text': self.baseline_text,
            'baseline_source': self.baseline_source,
            'baseline_filename': self.baseline_filename,
            'baseline_file_untracked': getattr(self, 'baseline_file_untracked', False),
            '_auto_baseline_suppressed': getattr(self, '_auto_baseline_suppressed', False),
            '_last_compared_text': getattr(self, '_last_compared_text', None),
            '_full_result': getattr(self, '_full_result', None),
            '_full_signature': getattr(self, '_full_signature', None),
            '_full_pdf_copy': getattr(self, '_full_pdf_copy', None),
            '_full_pdf_preserved': getattr(self, '_full_pdf_preserved', True),
            'accepted_blocks': (set(accepted)
                                if isinstance(accepted, (set, frozenset,
                                                         list, tuple))
                                else set()),
            'undecided_blocks': (set(undecided)
                                 if isinstance(undecided, (set, frozenset,
                                                           list, tuple))
                                 else set()),
            'diff_show_accepted': bool(getattr(preview, 'diff_show_accepted', False)),
        }

    def restore_external_state(self, state):
        '''Git 页 PDF diff 失败后恢复 disarm 前保存的基线状态。'''
        if not isinstance(state, dict):
            return False
        if self.baseline_ref is not None:
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is not None:
            if 'accepted_blocks' in state:
                preview.diff_accepted_blocks = set(
                    state.get('accepted_blocks') or ())
            if 'undecided_blocks' in state:
                preview.diff_undecided_blocks = set(
                    state.get('undecided_blocks') or ())
            if state.get('diff_show_accepted'):
                setter = getattr(preview, 'set_diff_show_accepted', None)
                if callable(setter):
                    setter(True)
        baseline_ref = state.get('baseline_ref')
        if baseline_ref is None:
            self._compare_generation = getattr(self, '_compare_generation', 0) + 1
            return False
        self.baseline_ref = baseline_ref
        self.baseline_text = state.get('baseline_text')
        self.baseline_source = state.get('baseline_source')
        self.baseline_filename = state.get('baseline_filename')
        self.baseline_file_untracked = state.get(
            'baseline_file_untracked', False)
        self._auto_baseline_suppressed = state.get(
            '_auto_baseline_suppressed', False)
        self._last_compared_text = state.get('_last_compared_text')
        self._full_result = state.get('_full_result')
        self._full_signature = state.get('_full_signature')
        self._full_pdf_copy = state.get('_full_pdf_copy')
        self._full_pdf_preserved = state.get('_full_pdf_preserved', True)
        copy_path = self._full_pdf_copy
        deferred = getattr(self, '_deferred_pdf_copies', None)
        if copy_path and deferred:
            self._deferred_pdf_copies = [
                path for path in deferred if path != copy_path]
        self._compare_generation = getattr(self, '_compare_generation', 0) + 1
        return True

    def baseline_restorable(self):
        '''会话恢复后，磁盘上的基线引用是否还指向本文档。

        git sha 是内容对象，永远可读（除非被 gc）；文件通道的快照是
        `.neosetzer/ai-baseline/` 下的副本，文档另存为/移动后就对不上号。
        保存的 filename 与当前 filename 不一致时判为失效——宁可让用户重取
        基线，也不要拿另一个文件的快照diff 出满屏假的改动。
        '''
        if self.baseline_ref is None:
            return False
        if self.baseline_ref and not os.path.isabs(self.baseline_ref):
            return True
        filename = self.document.get_filename()
        if filename is None or self.baseline_filename is None:
            return False
        return os.path.abspath(filename) == os.path.abspath(self.baseline_filename)

    # ---- 构建门控 ----

    def diff_after_build(self, pdf_filename=None, manual=False):
        '''构建成功后（主线程）决定要不要跑 compare。

        pdf_filename 是本次构建的正式 PDF（build_system 传进来），仅用于
        诊断与日志；**不再**在正式 PDF 上闪改动位置——那套矩形闪烁与
        ChangeHighlight（增量编译的改动高亮）抢同一视觉通道，用户分不清
        哪一层是谁，已移除。改动位置只在 diff 视图里表达。

        diff 语义（持续视图）：diff 永远是"基线 → 当前正文"——不管中间的
        改动来自 agent 还是用户的手修。曾冻结过一版（手改即停），但旧 diff
        停在 AI 的版本上，只看 diff 视图的人会误以为人工的修改还没发生——
        错误的存量比混合的增量更误导。

        归属不再用「有没有出现过手改」这个布尔量判断，而是由账本逐行记账；
        本方法只负责把"上次观察到的正文 → 当前正文"的差异记进账本（外部
        编辑 = agent 的磁盘写入），再决定要不要 compare。

        注意调用顺序：本方法必须在 ChangeHighlight.highlight_after_build
        **之前**调用——账本要在脏行被消费之前取走（take_dirty_line_ranges
        之后 ChangeHighlight 就拿不到了，两者共用同一个队列）。
        '''
        if self._shutdown:
            return
        if self.baseline_ref is None:
            # 没有基线时账本不记账：arm_baseline 会 reset 掉此前所有观察
            # （新基线是新起点），预观察的结果一行也留不下，却要付一整轮
            # 全文 difflib。键入侧同理（_on_typed_lines 无基线时直接返回）。
            return DIFF_NO_BASELINE
        # 账本记账必须在 ChangeHighlight 消费脏行之前取走（见 docstring）。
        text = self.document.get_all_text()
        self.ledger.observe(text, agent_in_flight=self.agent_in_flight())
        if (self._is_phitex_document()
                and not PhitexSession.supports_compare()):
            # 没有排版级 compare 就**不提供** Diff：档次位在 UI 侧已经置灰，
            # 这里再兜一层（引擎可能刚被切走）。
            self._end_refresh()
            return DIFF_NO_SESSION
        backend = self._compare_backend()
        if backend is None:
            # 没有可用后端（PhiTeX 常驻 watch 没起来 / latexdiff 或引擎缺失）
            self._end_refresh()
            return DIFF_NO_SESSION
        if (not backend.realtime and not manual
                and not self._pending_manual_compare):
            # 通用后端（latexdiff）不是实时的：自动构建钩子一律不跑，只在
            # 用户手动 Refresh / 取基线 / 对比 HEAD 时出结果。
            self._end_refresh()
            return DIFF_MANUAL_ONLY
        manual_request = bool(manual or self._pending_manual_compare)
        if manual_request:
            self._pending_manual_compare = False
        if self._accepted_preview_active:
            # 临时预览也要跟上自动构建：正文/PDF 已经更新，旧快照继续显示
            # 会把"刚改的东西"藏起来。这里不跑全量 compare（那会立刻覆写
            # 临时 PDF），而是排一轮 accepted 重算；全量结果会在重算里
            # 按需刷新并单独缓存。
            self.request_accepted_preview(pdf_filename)
            return DIFF_ACCEPTED_QUEUED
        # 签名计算：非 git 基线只需主文件 hash；git 基线的项目树指纹要读
        # 整棵源码树并 sha256。打字期间主文件 hash 每轮自动构建都变，此时
        # 不必在主线程算项目指纹——必然不等于上次已比内容；完整签名改为
        # compare 线程完成时补算（见 _query_and_show）。
        base_signature = self._hash_text(text)
        if self._baseline_is_git_rev():
            last = self._last_compared_text
            last_base = last[0] if isinstance(last, tuple) else last
            if last is not None and base_signature == last_base:
                signature = (base_signature, self._project_signature())
            else:
                signature = (base_signature, None)
        else:
            signature = base_signature
        # 文件通道基线（绝对路径快照）只替换主文件文本，主文件没变即可
        # 断定没有改动；git rev 基线（无论是 git 来源还是 AI/手动取的私有
        # 快照）比的是整个项目树，主文件相等不能排除 \input/\include 子文件
        # 的变化，必须交给 compare 判断。判据看引用形态而不是来源标签：
        # snapshot_diff_baseline 在仓库里也会为 AI/手动基线写 git 快照。
        if (not self._baseline_is_git_rev()
                and phitex_compare.baseline_matches(text, self.baseline_text)):
            preview = getattr(self.document, 'preview', None)
            if (self._last_compared_text is not None
                    or getattr(preview, 'diff_result', None) is not None):
                self._clear_result()
            self._end_refresh()
            return DIFF_IDENTICAL
        if self._last_compared_text is not None and signature == self._last_compared_text:
            # 正文与上次比较时一致：结果已经在眼前，不必重算。
            self._end_refresh()
            return DIFF_IDENTICAL
        if backend.realtime and not manual_request:
            self._schedule_auto_query(backend, signature, pdf_filename)
        else:
            self._spawn_query(backend, signature, pdf_filename, manual_request)
        return DIFF_STARTED

    def mark_manual_compare_pending(self):
        '''记一笔"用户要求手动比较"，等下次构建完成由 diff_after_build 消费。'''
        if not self._shutdown:
            self._pending_manual_compare = True

    def request_manual_compare(self, pdf_filename=None):
        '''用户手动触发（Refresh / 取基线 / 对比 HEAD）：绕过自动钩子门控。

        正式 PDF 还不存在时由调用方先触发构建并调 mark_manual_compare_pending，
        本轮构建完成后 diff_after_build 会自动补跑。
        '''
        if self._shutdown:
            return DIFF_NO_SESSION
        return self.diff_after_build(pdf_filename, manual=True)

    def _baseline_is_git_rev(self):
        '''当前基线是不是 git rev（全项目树通道）。

        文件通道快照永远传绝对路径；git rev（sha / HEAD~N）不是绝对路径。
        来源标签（ai / manual / git）不决定通道——AI 与手动基线在仓库里也
        会取私有 git 快照。'''
        return phitex_compare.looks_like_rev(self.baseline_ref)

    def compared_without_visible_changes(self):
        '''当前正文已比较过，但排版级 compare 没产出任何改动。

        典型是只改了注释、空白或导言区命令：源码相对基线确实变了，但 PDF
        排版结果一致，compare 返回空 changes。空状态与 Refresh 反馈据此
        区分"相对基线没改动"与"改了但排版看不出来"，避免把已完成的比较
        说成"等待构建"或谎称"没有改动"。'''
        if (self._shutdown or self.baseline_ref is None
                or self.last_compare_failed):
            return False
        signature = getattr(self, '_full_signature', None)
        if signature is None or getattr(self, '_full_result', None) is not None:
            return False
        try:
            return self._signature_matches_text(
                signature, self.document.get_all_text())
        except Exception:
            return False

    def _is_phitex_document(self):
        return compare_backend.is_phitex_document(
            getattr(self, 'build_system', None))

    def is_realtime_diff(self):
        '''本档位的 compare 是否实时跟随构建（PhiTeX live）。'''
        return self._is_phitex_document()

    def _compare_backend(self, session=None):
        '''按文档编译链挑 compare 后端；不可用时返回 None。'''
        build_system = getattr(self, 'build_system', None)
        if self._is_phitex_document():
            if session is None:
                session = self._get_session()
            if session is None:
                return None
            return compare_backend.PhiTexCompareBackend(session)
        config = compare_backend.latexdiff_backend_config(build_system)
        if config is None:
            return None
        backend = compare_backend.LatexdiffCompareBackend(config)
        if not backend.available():
            backend.cleanup()
            return None
        return backend

    def get_compare_backend(self):
        '''当前可用的 compare 后端（Git 页 PDF diff 也走同一套选择逻辑）。'''
        return self._compare_backend()

    def typeset_diff_support(self):
        '''(available, reason)：Diff 档位是否可用、不可用原因（UI 用）。'''
        try:
            return compare_backend.backend_support(
                self.document, getattr(self, 'build_system', None))
        except Exception:
            return False, None

    def _compare_signature(self, text, include_project=True):
        '''判断"是否已经比过同一份内容"的签名。

        主文件正文之外，git 基线还要把递归 ``\\input``/``\\include`` 与
        ``\\bibliography`` 的文件内容算进去——否则只改子文件时主文件 hash
        不变，第二轮自动构建会把刚该出现的 diff 直接跳过。
        非 git 基线只比主文件（文件通道的已知边界）。

        include_project=False 时跳过项目树指纹（返回 (base, None) 占位）；
        调用方在 compare 线程里再补成完整签名，把文件 I/O 移出打字热路径。
        '''
        base = self._hash_text(text)
        if not self._baseline_is_git_rev():
            return base
        if not include_project:
            return (base, None)
        return (base, self._project_signature())

    def _signature_matches_text(self, signature, text):
        '''当前正文是否仍匹配给定签名（git 项目指纹只在主文件 hash 相同时算）。'''
        if isinstance(signature, tuple):
            base = self._hash_text(text)
            if base != signature[0]:
                return False
            if signature[1] is None:
                return True
            return self._project_signature() == signature[1]
        return self._hash_text(text) == signature

    def _project_signature(self, main=None):
        '''整棵源码树的内容指纹（git 基线用），带 (mtime, 尺寸, TTL) 缓存。

        source_fingerprint 要读主文件 + 递归 include 的全文并 sha256，而
        增量构建每十几毫秒就跑一轮门控——每轮都读整棵树太贵。主文件没动
        且距上次计算不足 PROJECT_FINGERPRINT_TTL_S 时直接复用旧值：子文件
        的改动最多晚一个 TTL 才被签名捕获，而签名只影响"这一轮要不要
        compare"，下一轮构建就会补上。

        main 允许由调用方在后台线程预先传入主文件名，避免在 compare 线程
        里再经 workspace 解析预览目标。
        '''
        if main is None:
            main = self._main_filename()
        if not main:
            return None
        now = time.monotonic()
        try:
            stat = os.stat(main)
            key = (main, stat.st_mtime_ns, stat.st_size)
        except OSError:
            key = (main, None, None)
        cached = self._project_signature_cache
        if (cached is not None and cached[0] == key
                and now - cached[2] < PROJECT_FINGERPRINT_TTL_S):
            return cached[1]
        try:
            from setzer.document.build_system.shadow_synctex.shadow_synctex import (
                source_fingerprint)
            project = source_fingerprint(main)
        except Exception:
            project = None
        self._project_signature_cache = (key, project, now)
        return project

    def _end_refresh(self):
        '''撤掉预览上的"刷新中"提示（compare 不会发生时也要撤）。

        文档正在销毁时（shutdown 之后）不碰 preview：这条路径会从后台线程
        的收尾分支被调用，而 preview 随文档一起拆掉，回调里动已销毁的
        widget 是段错误级别的事故。shutdown 之后那行提示本来也没有读者。
        '''
        if self._shutdown:
            return
        preview = getattr(self.document, 'preview', None)
        if preview is not None:
            preview.end_diff_refresh()

    def _auto_compare_quiet_ms(self):
        '''自动 compare 前的静止窗口（毫秒）：慢 compare 后收紧。'''
        if AUTO_COMPARE_QUIET_MS <= 0:
            return 0
        if self._last_compare_duration_s >= AUTO_COMPARE_SLOW_S:
            return max(AUTO_COMPARE_QUIET_MS, AUTO_COMPARE_SLOW_QUIET_MS)
        return AUTO_COMPARE_QUIET_MS

    def _cancel_pending_auto_compare(self):
        '''取消尚未发起的自动 compare（新键入/新基线/手动刷新/关闭文档）。'''
        source_id = getattr(self, '_pending_auto_source', None)
        self._pending_auto_source = None
        self._pending_auto_compare = None
        if source_id is None:
            return
        try:
            GLib.Source.remove(source_id)
        except Exception:
            pass

    def _schedule_auto_query(self, session, signature, pdf_filename):
        '''把自动实时 compare 延后到正文静止之后再真正占用 watch。'''
        self._cancel_pending_auto_compare()
        self._pending_auto_compare = (session, signature, pdf_filename)
        delay = self._auto_compare_quiet_ms()
        if delay <= 0:
            pending = self._pending_auto_compare
            self._pending_auto_compare = None
            self._spawn_query(pending[0], pending[1], pending[2], manual=False)
            return
        self._pending_auto_source = GLib.timeout_add(
            delay, self._run_pending_auto_compare)

    def _run_pending_auto_compare(self):
        '''静止窗口到期：正文没再变才发起 compare（一次性 timeout 回调）。'''
        pending = getattr(self, '_pending_auto_compare', None)
        self._pending_auto_source = None
        self._pending_auto_compare = None
        if self._shutdown or pending is None:
            return False
        backend, signature, pdf_filename = pending
        # 撤销/外部写入等没有经过 diff_typed_lines 的正文变化也要挡住：
        # 签名对不上就交给下一次构建重新决定。打字期间排队的是
        # (base, None) 轻量签名，这里只比主文件 hash，不在主线程读项目树。
        try:
            matches = self._signature_matches_text(
                signature, self.document.get_all_text())
        except Exception:
            matches = True
        if not matches:
            return False
        self._spawn_query(backend, signature, pdf_filename, manual=False)
        return False

    def _spawn_query(self, session, text_hash, pdf_filename, manual=False):
        if manual:
            self._cancel_pending_auto_compare()
        with self._lock:
            if self._running or self._external_compare:
                self._stale = True
                if manual:
                    self._stale_manual = True
                return
            self._running = True
            self._running_manual = bool(manual)
            generation = getattr(self, '_compare_generation', 0)
            self._remember_backend_locked(session)
        main_filename = None
        if (isinstance(text_hash, tuple) and text_hash[1] is None
                and self._baseline_is_git_rev()):
            # 项目树指纹放到查询线程里补算；主文件名必须在主线程取。
            main_filename = self._main_filename()
        threading.Thread(target=self._query_and_show,
                         args=(session, text_hash, pdf_filename, generation,
                               main_filename),
                         daemon=True).start()

    def _remember_backend_locked(self, backend):
        '''换上新后端时把旧的通用后端记为待清理（须持 compare 锁调用）。'''
        old = getattr(self, '_active_backend', None)
        if (old is not None and old is not backend
                and getattr(old, 'name', None) == 'latexdiff'):
            self._stale_backends.append(old)
        self._active_backend = backend

    def _cleanup_stale_backends(self):
        stale = list(getattr(self, '_stale_backends', []) or ())
        self._stale_backends = []
        for backend in stale:
            try:
                backend.cleanup()
            except Exception:
                pass

    def adopt_external_backend(self, backend):
        '''接管外部调用方（Git 页）创建的非实时后端。

        接管后旧后端的临时目录进入待清理队列，由 cleanup_replaced_backends()
        在新结果真正交付、旧 PDF 不再被使用时回收；文档关闭时 shutdown()
        也会统一清理当前后端与队列。
        '''
        if backend is None or getattr(backend, 'realtime', False):
            return
        with self._lock:
            self._remember_backend_locked(backend)

    def discard_external_backend(self, backend):
        '''丢弃未被采用的外部后端（失败/取消/过期），立即回收临时目录。'''
        if backend is None:
            return
        with self._lock:
            if getattr(self, '_active_backend', None) is backend:
                self._active_backend = None
            stale = list(getattr(self, '_stale_backends', []) or ())
            self._stale_backends = [item for item in stale if item is not backend]
        try:
            backend.stop()
        except Exception:
            pass
        try:
            backend.cleanup()
        except Exception:
            pass

    def cleanup_replaced_backends(self):
        '''结果已替换，回收不再被显示的旧后端临时目录。'''
        self._cleanup_stale_backends()

    def begin_external_compare(self):
        '''外部调用方（Git 页的「工作区 vs HEAD」PDF diff）要占用 JOB-diff。

        这个 session 是共用的：并发 compare 会互相污染，所以占位期间
        is_query_running() 报 True（别人不会并发发起），且 stop_compare()
        不动作（否则关 Diff 视图 / 关文档会把在途的 git compare 掐掉，git
        页只拿到一个失败结果再兜底文本 diff）。

        返回 False 表示当前已有在途查询，调用方必须放弃（走兜底）。
        配对调用 end_external_compare()，否则占位永久不释放。
        '''
        with self._lock:
            if self._running or self._external_compare:
                return False
            self._external_compare = True
        return True

    def end_external_compare(self):
        '''释放 begin_external_compare() 的占位（幂等），并补跑被挡住的那轮。

        被占位挡下的请求都记在 _stale / _accepted_pending 里；不补跑的话它们
        要等下一次自动构建才有机会重算（合成预览尤其明显：键没变就永远不
        重排）。补跑走 idle，且此时基线已被 disarm，不会覆盖 Git 页的结果。
        '''
        with self._lock:
            if not self._external_compare:
                return
            self._external_compare = False
            deferred = self._stale or self._accepted_pending
            deferred_manual = self._stale_manual
            self._stale = False
            self._stale_manual = False
            self._accepted_pending = False
        if deferred and not self._shutdown:
            GLib.idle_add(self._retry_after_build, self._accepted_pdf_filename,
                          deferred_manual)

    def is_query_running(self):
        '''是否有在途 compare 查询（主线程读）。

        Git 页的 PDF diff（REV='HEAD'）复用同一个 JOB-diff session——该
        session 语义下并发 compare 互相污染，故 git 路径发起前先查此标志，
        在途时兜底文本 diff。begin_external_compare() 的占位也算在途。

        注意 _running 由后台线程在 finally 里写、主线程在发起前写：这里是
        跨线程读，没有锁保护（加锁会让每帧状态查询都抢一次互斥锁）。它只被
        用作"要不要走兜底"的启发式判断，最坏情况是 git 页多跑一次文本 diff
        或少跑一次——两者都有正确兜底，不存在改坏文档的路径。'''
        return self._running or self._external_compare

    def stop_compare(self):
        '''结束 PhiTeX 的 JOB-diff 旁路构建（用户关闭视图 / 文档关闭）。

        后台线程跑：compare_stop 是一条子进程调用，不该卡主线程；watch
        可能已经死了，PhiTeX 对"没在 diff"返回 exit 0，无脑调安全。

        外部占位（begin_external_compare）期间不动作：那道 compare 不是
        本对象发的，掐掉它只会让 Git 页拿到一个假失败。
        '''
        if self._shutdown or self._external_compare:
            return
        backend = getattr(self, '_active_backend', None)
        if backend is None:
            backend = self._compare_backend()
        if backend is None:
            return
        threading.Thread(target=backend.stop, daemon=True).start()

    def shutdown(self):
        '''文档关闭：放弃在途查询，并顺手停掉 JOB-diff。'''
        self._shutdown = True
        self._stale = False
        self._running_manual = False
        self._stale_manual = False
        self._pending_manual_compare = False
        self._cancel_pending_auto_compare()
        self._compare_generation = getattr(self, '_compare_generation', 0) + 1
        self._accepted_preview_active = False
        self._accepted_generation += 1
        self._accepted_pending = False
        self._accepted_delivered_key = None
        self._discard_full_result()
        self._cleanup_accepted_reference()
        try:
            self.document.disconnect('diff_typed_lines', self._on_typed_lines)
        except (AttributeError, TypeError):
            pass
        try:
            active = getattr(self, '_active_backend', None)
            if active is not None and not active.realtime:
                active.stop()
                active.cleanup()
                self._active_backend = None
            elif not self._external_compare:
                self.stop_compare()
            self._cleanup_stale_backends()
            self._cleanup_deferred_pdf_copies()
        except Exception:
            # shutdown 路径不允许任何异常外泄（文档正在销毁）。
            pass

    # ---- 查询 ----

    def _get_session(self):
        '''PhiTeX 常驻 session 在 latex builder 上（每文档一个）。'''
        builder = self.build_system.builders.get('build_latex')
        if builder is None:
            return None
        session = getattr(builder, 'phitex_session', None)
        if session is None or session.pid is None:
            return None
        return session

    def _hash_text(self, text):
        return hash(text)

    def _main_filename(self):
        '''产出整篇 PDF 的那份主文件（多文件工程里是 root，不是当前章节）。'''
        filename = self.document.get_filename()
        try:
            from setzer.app.service_locator import ServiceLocator
            # is_initialized() 先判，避免 get_workspace() 在启动早期/单测里
            # 发 RuntimeWarning（那是用来抓 init-order bug 的信号，不是给
            # 本模块的正常分支用的）。
            if ServiceLocator.is_initialized():
                target = ServiceLocator.get_workspace().get_preview_target_document()
                if target is not None and target.get_filename():
                    return target.get_filename()
        except Exception:
            # 没有 workspace（单测/启动早期）：回退文档自己的文件名。
            pass
        return filename

    def _project_files(self):
        '''当前工程里已打开的文件名集合（子文件归属的辅助信息）。'''
        filenames = set()
        try:
            from setzer.app.service_locator import ServiceLocator
            if ServiceLocator.is_initialized():
                for document in ServiceLocator.get_workspace().get_all_documents():
                    name = document.get_filename()
                    if name:
                        filenames.add(name)
        except Exception:
            pass
        return filenames

    def _query_and_show(self, session, text_hash, pdf_filename, generation=None,
                        main_filename=None):
        compared = False
        result = None
        started = time.monotonic()
        try:
            result, compared = self._full_compare(session)
        finally:
            self._last_compare_duration_s = time.monotonic() - started
            with self._lock:
                self._running = False
                manual_running = self._running_manual
                self._running_manual = False
                retry = self._stale and not self._shutdown
                retry_manual = retry and self._stale_manual
                self._stale = False
                self._stale_manual = False
        if (generation is not None
                and generation != getattr(self, '_compare_generation', 0)):
            # 基线在查询期间换过：这份结果属于旧基线，绝不能写进已比签名或
            # 交付给预览（否则新基线永远被旧结果盖住）。还有基线就补跑一轮。
            if not self._shutdown and self.baseline_ref is not None:
                GLib.idle_add(self._retry_after_build, pdf_filename,
                              retry_manual or manual_running)
            else:
                self._end_refresh()
            return
        if not self._shutdown:
            if compared:
                if (isinstance(text_hash, tuple) and text_hash[1] is None
                        and self._baseline_is_git_rev()):
                    # 打字期间省掉的项目指纹在这里（后台线程）补齐，保证
                    # 下一次"主文件没变但子文件变了"仍能触发 compare。
                    text_hash = (text_hash[0],
                                 self._project_signature(main_filename))
                self.last_compare_failed = False
                self.last_compare_errors = []
                self.last_compare_backend = None
                self._last_compared_text = text_hash
                self._cache_full_result(result, text_hash)
            else:
                # 请求级失败（比较器崩溃/超时等）：不能记成"已比较过"，
                # 否则下一次同内容 Refresh 会被当成零改动直接跳过。
                self.last_compare_failed = True
                self._last_compared_text = None
            # 只在交付成功时才撤销"刷新中"：本方法末尾的 GLib.idle_add 回调
            # 里也会撤，但那条要等主循环；请求级失败（结果是 None）那条路径
            # 走 _show(None) 也会撤。两条都通，留一处也够——但这里不撤，
            # 让主线程统一决策。
            GLib.idle_add(self._show, result)
        else:
            # 文档已关：没有主线程回调可等，直接收尾（_end_refresh 自己会
            # 因 _shutdown 而不碰 preview）。
            self._end_refresh()
        if retry:
            if self._accepted_preview_active:
                # 全量结果只进缓存，由 _show 切换到临时重算；这里不能走
                # diff_after_build（accepted 模式会被冻结）。
                self._accepted_pending = True
            else:
                # 补跑必须回主线程：diff_after_build 会读 GtkTextBuffer
                # （get_all_text）并可能触发 preview 的 widget 回调，在子线程
                # 里做这些是未定义行为。compare 首跑秒级、增量构建十几毫秒，
                # 这条分支基本每轮都会走到。
                GLib.idle_add(self._retry_after_build, pdf_filename,
                              retry_manual)

    def _retry_after_build(self, pdf_filename, manual=False):
        '''idle 回调里补跑一次构建门控（恒返回 False：一次性回调）。

        不能直接把 diff_after_build 交给 idle_add——它返回的是结果码字符串
        （'started' / 'identical' …），truthy 会被 GLib 当成"继续重复调用"，
        于是每一轮主循环都再跑一次 compare。

        manual=True 时走 request_manual_compare：非实时后端的手动刷新在途
        时又排了一轮，补跑必须保留手动标记，否则会被自动门控丢弃。
        '''
        if self._shutdown:
            return False
        if manual:
            self.request_manual_compare(pdf_filename)
        else:
            self.diff_after_build(pdf_filename)
        return False

    def _full_compare(self, session, reference=None):
        '''跑一次全量 compare；返回 (result, compared)。零改动时 result=None。'''
        reference = self.baseline_ref if reference is None else reference
        payload = self._parse_payload(session, reference)
        if payload is None:
            self.last_compare_errors = list(
                getattr(session, 'last_errors', None) or [])
            backend_name = getattr(session, 'name', None)
            if backend_name:
                self.last_compare_backend = backend_name
            return None, False
        changes = self._prepare_changes(payload.get('changes'))
        if not changes:
            return None, True
        return self._make_result(payload, changes, reference), True

    @staticmethod
    def _parse_payload(session, reference):
        # 正式路径传后端对象；仍有老调用/单测直接传 PhitexSession 形状的
        # 对象（compare 返回 (rc, stdout)），两种都兼容。
        if isinstance(session, (compare_backend.PhiTexCompareBackend,
                                compare_backend.LatexdiffCompareBackend)):
            payload = session.compare(reference, timeout=COMPARE_TIMEOUT_S)
            if payload is None or phitex_compare.compare_failed(payload):
                return None
            return payload
        result = session.compare(reference, timeout=COMPARE_TIMEOUT_S)
        if isinstance(result, tuple) and len(result) == 2:
            returncode, stdout = result
            payload = phitex_compare.parse_compare_json(stdout)
            if payload is None or phitex_compare.compare_failed(payload):
                return None
            return payload
        if isinstance(result, dict):
            if phitex_compare.compare_failed(result):
                return None
            return result
        return None

    @staticmethod
    def _prepare_changes(changes):
        changes = changes or []
        if changes:
            # 移动配对：PhiTeX 的 diff 引擎没有移动检测，被挪走的段落会变成
            # 一对 del+add——配成 moved（蓝色）语义才对。
            phitex_compare.pair_moves(changes)
            # 块指纹：逐块接受/撤销靠它。必须在排序稳定之后再打（这里
            # changes 已是最终顺序），且对 del/add 配对后的 moved 也生效。
            blocks.fingerprint_changes(changes)
        return changes

    def _make_result(self, payload, changes, reference, temporary=False):
        if changes:
            # 归属判定在主线程之外做：纯 CPU、只读账本快照。
            owners = self.ledger.owners_for_changes(
                changes, self._main_filename(), self._project_files(),
                self.agent_in_flight())
        else:
            owners = {}
        rectangles = phitex_compare.changes_to_rectangles(changes)
        # diff 构建自己编译失败：pdf 缺失，或有 change 但定位全 null（TeX
        # 错误时 phitex 仍给出非空 pdf 路径，changes 序列化后 page/bbox 全空）。
        # 没有可看的排版就按失败处理，绝不能当成功交付空矩形。
        failed = (payload.get('pdf') is None
                  or (bool(changes) and not rectangles
                      and (not temporary or bool(payload.get('errors')))))
        return {
            'rectangles': rectangles,
            'changes': changes,
            'pdf': payload.get('pdf'),
            'pages': payload.get('pages'),
            'change_count': len(changes),
            'errors': payload.get('errors') or [],
            'failed': failed,
            'owners': owners,
            'baseline_source': self.baseline_source,
            'reference': reference,
            'temporary_preview': bool(temporary),
            'accepted_view': bool(temporary),
            'backend': payload.get('backend') or 'phitex',
            'synctex': payload.get('synctex'),
        }

    def _cache_full_result(self, result, signature):
        '''缓存最近一次全量结果，并把 PDF 复制到独立路径。

        PhiTeX 的 JOB-diff.pdf 是固定路径；临时预览的 compare 会覆写它。
        不复制的话，切回 Full 会得到"全量矩形 + 合成 PDF"的错位画面。
        返回 False 表示"有 PDF 但没能复制"：调用方必须放弃合成 compare，
        否则 Full 缓存会被下一次 compare 覆写。
        '''
        if self._shutdown:
            return False
        preserved = True
        new_copy = None
        if result is not None:
            source = result.get('pdf')
            if source and os.path.isfile(source):
                destination = None
                try:
                    handle, destination = tempfile.mkstemp(
                        prefix='neosetzer-full-diff-', suffix='.pdf')
                    os.close(handle)
                    shutil.copyfile(source, destination)
                except OSError:
                    if destination:
                        try:
                            os.remove(destination)
                        except OSError:
                            pass
                    destination = None
                if destination:
                    result['pdf'] = destination
                    self._preserve_full_synctex(result, source, destination)
                    new_copy = destination
                else:
                    preserved = False
            result.setdefault('reference', self.baseline_ref)
        previous_copy = getattr(self, '_full_pdf_copy', None)
        self._full_pdf_copy = new_copy
        self._full_result = result
        self._full_signature = signature
        self._full_pdf_preserved = preserved
        # 旧副本在新副本就绪、状态已切换后才回收（preview 仍引用时延迟）。
        if previous_copy and previous_copy != new_copy:
            self._release_pdf_copy(previous_copy)
        return preserved

    @staticmethod
    def _preserve_full_synctex(result, source_pdf, destination_pdf):
        '''把 diff PDF 的 SyncTeX 数据复制到缓存旁边，避免临时目录回收后失效。'''
        synctex = result.get('synctex')
        if not isinstance(synctex, dict):
            return
        source = synctex.get('pdf') or source_pdf
        source_dir = synctex.get('directory') or os.path.dirname(source)
        gz_name = os.path.splitext(os.path.basename(source))[0] + '.synctex.gz'
        source_gz = os.path.join(source_dir, gz_name)
        if not os.path.isfile(source_gz):
            return
        destination_gz = os.path.splitext(destination_pdf)[0] + '.synctex.gz'
        try:
            shutil.copyfile(source_gz, destination_gz)
        except OSError:
            try:
                os.remove(destination_gz)
            except OSError:
                pass
            return
        synctex['pdf'] = destination_pdf
        synctex['directory'] = os.path.dirname(destination_pdf)

    @staticmethod
    def _remove_pdf_copy_files(path):
        for candidate in (path,
                          os.path.splitext(path)[0] + '.synctex.gz'):
            try:
                os.remove(candidate)
            except OSError:
                pass

    def _preview_references_pdf(self, path):
        preview = getattr(self.document, 'preview', None)
        result = getattr(preview, 'diff_result', None)
        return isinstance(result, dict) and result.get('pdf') == path

    def _discard_full_pdf_copy(self):
        path = getattr(self, '_full_pdf_copy', None)
        self._full_pdf_copy = None
        self._release_pdf_copy(path)

    def _release_pdf_copy(self, path):
        if not path:
            return
        if self._preview_references_pdf(path):
            # preview.diff_result 仍指向这份副本（例如 arm_baseline 故意保留
            # 旧结果）：现在删会让下次重载直接失败，等结果被替换后再回收。
            deferred = getattr(self, '_deferred_pdf_copies', None)
            if deferred is None:
                deferred = []
                self._deferred_pdf_copies = deferred
            deferred.append(path)
            return
        self._remove_pdf_copy_files(path)

    def _cleanup_deferred_pdf_copies(self):
        deferred = getattr(self, '_deferred_pdf_copies', None) or []
        if not deferred:
            return
        remaining = []
        for path in deferred:
            if self._preview_references_pdf(path):
                remaining.append(path)
            else:
                self._remove_pdf_copy_files(path)
        self._deferred_pdf_copies = remaining

    def _discard_full_result(self):
        self._full_result = None
        self._full_signature = None
        self._full_pdf_preserved = True
        self._discard_full_pdf_copy()

    def full_result(self):
        '''最近一次全量结果（没有/零改动时 None）；切回 Full 时用。'''
        return self._full_result

    def full_result_ready(self):
        return self._full_signature is not None

    def _show(self, result):
        if self._shutdown:
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False
        if result is None and self.last_compare_failed:
            # 请求级失败：交付一个 failed 结果让预览侧弹失败提示并展示原因，
            # 绝不走"零改动"的空状态文案。
            result = self._request_failure_result()
        # 本轮 compare 结束（有结果或没有结果）：撤掉"刷新中"提示。
        # 放在 set_diff_result 之前——后者在 diff 视图里会重载页面并自行
        # 清这个标记，先撤一次能保证"无结果"的路径（result=None）也收掉。
        preview.end_diff_refresh()
        if self._accepted_preview_active:
            # 全量结果在此期间只进缓存，不能覆盖临时视图。等这轮结束再
            # 重新生成 accepted 结果。
            self._accepted_pending = True
            GLib.idle_add(self._start_accepted_from_idle)
            return False
        preview.set_diff_result(result)
        self._cleanup_stale_backends()
        self._cleanup_deferred_pdf_copies()
        return False

    def _clear_result(self):
        self._last_compared_text = None
        self.last_compare_failed = False
        self.last_compare_errors = []
        self.last_compare_backend = None
        self._discard_full_result()
        preview = getattr(self.document, 'preview', None)
        if preview is not None:
            preview.set_diff_result(None)
        self._cleanup_deferred_pdf_copies()

    def _request_failure_result(self):
        return {
            'rectangles': [],
            'changes': [],
            'pdf': None,
            'pages': None,
            'change_count': 0,
            'errors': list(self.last_compare_errors or ()),
            'failed': True,
            'owners': {},
            'baseline_source': self.baseline_source,
            'reference': self.baseline_ref,
            'temporary_preview': False,
            'accepted_view': False,
            'backend': self.last_compare_backend or 'phitex',
        }

    # ---- 已接受状态临时预览 ----

    def set_accepted_preview_active(self, active):
        active = bool(active)
        if active == self._accepted_preview_active:
            return
        self._accepted_preview_active = active
        self._accepted_generation += 1
        self._accepted_pending = False
        # 开关状态变了：上一次交付的键不再对应当前请求，必须重新排一次。
        self._accepted_delivered_key = None
        if not active:
            self._cleanup_accepted_reference()

    def request_accepted_preview(self, pdf_filename=None):
        '''主线程：按当前 accepted 集合生成一份临时 diff 预览。'''
        if self._shutdown or not self._accepted_preview_active:
            return False
        if self.baseline_ref is None:
            return False
        if pdf_filename:
            self._accepted_pdf_filename = pdf_filename
        self._accepted_generation += 1
        return self._start_accepted_preview(self._accepted_generation)

    def _start_accepted_from_idle(self):
        if self._shutdown or not self._accepted_preview_active:
            return False
        self._accepted_generation += 1
        self._start_accepted_preview(self._accepted_generation)
        return False

    def _start_accepted_preview(self, generation):
        if (self._shutdown or not self._accepted_preview_active
                or generation != self._accepted_generation
                or self.baseline_ref is None):
            return False
        # 签名前置到加锁之前：_compare_signature 在 git 基线下要读整棵源码树，
        # 不该在持有 compare 互斥锁时做。
        text = self.document.get_all_text()
        signature = self._compare_signature(text)
        accepted = self.accepted_blocks()
        key = (signature, frozenset(accepted))
        if key == self._accepted_delivered_key:
            # 正文与接受集合都没变：上一份合成结果仍然有效。自动构建连着跑
            # 时 diff_after_build 每轮都会排队一次重排，而合成 compare 是秒级
            # 子进程（git 通道还要 write_git_snapshot 的一串 git 调用），
            # 重排出一份一模一样的结果纯属浪费。
            return False
        with self._lock:
            if self._running or self._external_compare:
                # 已有 compare（全量或临时）在跑：结束后由结果回调补一轮。
                # 外部占位（Git 页 PDF diff）同理：JOB-diff session 不能并发。
                self._accepted_pending = True
                return False
            self._running = True
        pdf_filename = self._accepted_pdf_filename
        backend = self._compare_backend()
        self._remember_backend_locked(backend)
        preview = getattr(self.document, 'preview', None)
        if preview is not None:
            preview.begin_diff_refresh()
            preview.add_change_code('diff_state_changed')
        threading.Thread(
            target=self._accepted_query_and_show,
            args=(generation, signature, accepted, pdf_filename, key, backend),
            daemon=True).start()
        return True

    def _accepted_query_and_show(self, generation, text_hash, accepted,
                                 pdf_filename, key=None, backend=None):
        result = None
        reference = None
        reference_is_temp = False
        failure = None
        try:
            session = backend
            if session is None:
                session = self._get_session()
            if session is None:
                failure = 'no-session'
            else:
                result, reference, reference_is_temp, failure = (
                    self._build_accepted_result(session, text_hash, accepted,
                                                pdf_filename))
        except Exception:
            failure = 'error'
        finally:
            with self._lock:
                self._running = False
                pending = self._accepted_pending
                self._accepted_pending = False
        if self._shutdown:
            if reference_is_temp and reference:
                self._remove_file(reference)
            self._end_refresh()
            return
        if failure:
            if reference_is_temp and reference:
                self._remove_file(reference)
            GLib.idle_add(self._show_accepted_failure, generation, failure)
        else:
            GLib.idle_add(self._show_accepted, generation, result,
                          reference, reference_is_temp, key)
        if pending and self._accepted_preview_active:
            GLib.idle_add(self._start_accepted_from_idle)

    def _build_accepted_result(self, session, text_hash, accepted, pdf_filename):
        '''返回 (result, reference, reference_is_temp, failure)。'''
        if self._shutdown:
            return None, None, False, 'shutdown'
        if (self._full_signature != text_hash
                or not getattr(self, '_full_pdf_preserved', True)):
            # 缓存缺失，或上次 PDF 复制失败（缓存里的 pdf 指向随时会被覆写的
            # JOB-diff.pdf）：两种情况都重跑一次全量 compare，后者顺便重试
            # 复制。只判 signature 会让"复制失败"变成永久死局——合成预览
            # 每次都失败，直到正文再变。
            full_result, compared = self._full_compare(session)
            if not compared:
                return None, None, False, 'compare'
            if not self._cache_full_result(full_result, text_hash):
                # PDF 没能复制：缓存里的 full_result 指向的是随时会被下一次
                # compare 覆写的 JOB-diff.pdf，不能留着当"已就绪"。同时不能
                # 记 _last_compared_text——否则 Full 路径会一直认为"这轮已出过
                # 结果"而不再重试，用户再也拿不回可用的全量 diff。
                self._discard_full_result()
                return None, None, False, 'pdf-copy'
            self._last_compared_text = text_hash
        else:
            full_result = self._full_result
        if self._shutdown:
            return None, None, False, 'shutdown'
        full_changes = (full_result or {}).get('changes') or []
        pending = [change for change in full_changes
                   if change.get('block_id') not in accepted]
        if pending:
            texts, error = self._accepted_state_texts(pending)
            if error:
                return None, None, False, error
            reference, reference_is_temp, error = self._synthetic_reference(texts)
            if error:
                return None, None, False, error
            payload = self._parse_payload(session, reference)
            if payload is None:
                if reference_is_temp:
                    self._remove_file(reference)
                return None, None, False, 'compare'
            changes = payload.get('changes') or []
            if changes:
                phitex_compare.pair_moves(changes)
                if blocks.rebind_block_ids(changes, pending) is None:
                    if reference_is_temp:
                        self._remove_file(reference)
                    return None, None, False, 'mismatch'
            if len(changes) != len(pending):
                if reference_is_temp:
                    self._remove_file(reference)
                return None, None, False, 'mismatch'
            result = self._make_result(payload, changes, reference,
                                       temporary=True)
        else:
            # 全部已接受：拿"当前 → 当前"的 compare 排一份无标记 PDF。
            reference, reference_is_temp, error = self._synthetic_reference({})
            if error:
                return None, None, False, error
            payload = self._parse_payload(session, reference)
            if payload is None:
                if reference_is_temp:
                    self._remove_file(reference)
                return None, None, False, 'compare'
            changes = payload.get('changes') or []
            if changes:
                if reference_is_temp:
                    self._remove_file(reference)
                return None, None, False, 'mismatch'
            result = self._make_result(payload, [], reference, temporary=True)
        if result.get('failed'):
            # 临时 compare 没排出 PDF：优先退回当前正式 PDF（无标记），
            # 否则明确失败。不能把 failed 结果交给 set_diff_result——
            # 那会清空 diff 并把人踢回 pdf。
            if pdf_filename and os.path.isfile(pdf_filename):
                result['pdf'] = pdf_filename
                result['failed'] = False
            else:
                if reference_is_temp:
                    self._remove_file(reference)
                return None, None, False, 'pdf'
        return result, reference, reference_is_temp, None

    def _accepted_state_texts(self, pending):
        '''把待审改动从当前磁盘正文里反向撤掉，返回 {绝对路径: 新文本}。'''
        main = self._main_filename()
        base_dir = os.path.dirname(main) if main else None
        originals = {}
        edits = {}
        for order, change in enumerate(pending):
            try:
                resolved = ProvenanceLedger._resolve_change_path(
                    change.get('file'), base_dir)
            except Exception:
                resolved = None
            if not resolved:
                return None, 'not-locatable'
            if resolved not in originals:
                try:
                    with open(resolved, 'r', encoding='utf-8', newline='') as handle:
                        originals[resolved] = handle.read()
                except OSError:
                    return None, 'not-locatable'
            edit = blocks.synthetic_change_edit(change, originals[resolved])
            if edit is None:
                return None, 'not-locatable'
            start, end = edit
            edits.setdefault(resolved, []).append(
                (start, end, change.get('old_text') or '', order))
        texts = {}
        for path, path_edits in edits.items():
            texts[path] = blocks.apply_reverse_edits(
                path_edits, originals[path])
        return texts, None

    def _synthetic_reference(self, texts):
        '''返回 (reference, reference_is_temp, failure)。'''
        if self.baseline_source == BASELINE_GIT and self._git_integration_enabled():
            main = self._main_filename()
            directory = os.path.dirname(main) if main else None
            sha = phitex_compare.write_git_snapshot(
                directory, overrides=texts, whole_repo=True)
            if not sha:
                return None, False, 'snapshot'
            return sha, False, None
        main = self._main_filename()
        if not main:
            return None, False, 'snapshot'
        text = texts.get(os.path.normpath(os.path.abspath(main)))
        if text is None:
            try:
                with open(main, 'r', encoding='utf-8', newline='') as handle:
                    text = handle.read()
            except OSError:
                return None, False, 'snapshot'
        handle, path = tempfile.mkstemp(prefix='neosetzer-accepted-',
                                        suffix='.tex')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='') as out:
                out.write(text)
        except OSError:
            self._remove_file(path)
            return None, False, 'snapshot'
        return path, True, None

    def _show_accepted(self, generation, result, reference, reference_is_temp,
                       key=None):
        if (self._shutdown or not self._accepted_preview_active
                or generation != self._accepted_generation):
            if reference_is_temp and reference:
                self._remove_file(reference)
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            if reference_is_temp and reference:
                self._remove_file(reference)
            return False
        preview.end_diff_refresh()
        self._cleanup_accepted_reference()
        self._accepted_reference = reference if reference_is_temp else None
        self._accepted_reference_is_temp = bool(reference_is_temp)
        # 记下这份结果对应的 (签名, 接受集合)：相同请求不再重排。
        self._accepted_delivered_key = key
        anchor = self._visible_block_id(preview)
        preview.set_diff_result(result)
        self._cleanup_stale_backends()
        self._cleanup_deferred_pdf_copies()
        # 新结果的列表少/多一块：按原锚块把导航下标找回来，避免接受最后
        # 一处后 show_diff_pdf 把下标重置到第一处。
        reanchor = getattr(preview, 'reanchor_diff_change', None)
        if callable(reanchor) and anchor:
            reanchor(anchor)
        return False

    def _show_accepted_failure(self, generation, reason):
        if (self._shutdown or not self._accepted_preview_active
                or generation != self._accepted_generation):
            return False
        # 失败不记"已交付"：下一次请求必须真的重试。
        self._accepted_delivered_key = None
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False
        preview.end_diff_refresh()
        presenter = getattr(getattr(preview, 'view', None), 'presenter', None)
        handler = getattr(presenter, 'on_accepted_preview_failed', None)
        if callable(handler):
            handler(reason)
        return False

    def _cleanup_accepted_reference(self):
        path = getattr(self, '_accepted_reference', None)
        is_temp = getattr(self, '_accepted_reference_is_temp', False)
        self._accepted_reference = None
        self._accepted_reference_is_temp = False
        if path and is_temp:
            self._remove_file(path)

    @staticmethod
    def _remove_file(path):
        try:
            os.remove(path)
        except OSError:
            pass

    # ---- 逐块处置 ----

    def accepted_blocks(self):
        '''当前接受集合（只读副本，给持久化与 UI 用）。'''
        preview = getattr(self.document, 'preview', None)
        accepted = getattr(preview, 'diff_accepted_blocks', None) if preview else None
        return set(accepted or ())

    def restore_accepted_blocks(self, raw):
        '''从文档状态恢复接受集合（启动/会话恢复时调用）。'''
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return
        preview.diff_accepted_blocks = blocks.load_accepted(raw)

    def undecided_blocks(self):
        '''当前待定（Undecided）集合（只读副本）。'''
        preview = getattr(self.document, 'preview', None)
        undecided = (getattr(preview, 'diff_undecided_blocks', None)
                     if preview else None)
        return set(undecided or ())

    def restore_undecided_blocks(self, raw):
        '''从文档状态恢复待定集合（启动/会话恢复时调用）。'''
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return
        preview.diff_undecided_blocks = blocks.load_accepted(raw)

    def set_block_undecided(self, block_id, undecided=True):
        '''标记/取消待定：只改审阅状态与重绘，不动文档。

        待定块仍是待审块（高亮、角标、导航都在），唯一区别是「全部接受」
        会跳过它——适合"大部分直接接受、少数拿不准留到最后"的用法。
        '''
        if not block_id:
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False
        marks = getattr(preview, 'diff_undecided_blocks', None)
        if marks is None:
            marks = set()
            preview.diff_undecided_blocks = marks
        if undecided:
            if block_id in marks:
                return False
            # 待定只针对待审块；已接受的块须先取回。
            accepted = getattr(preview, 'diff_accepted_blocks', None) or set()
            if block_id in accepted:
                return False
            marks.add(block_id)
        else:
            if block_id not in marks:
                return False
            marks.discard(block_id)
        self._refresh_block_views()
        return True

    def restore_accepted_block(self, block_id):
        '''把一块从已接受移回待审（Accepted 视图里的「取回」）。'''
        if not block_id:
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False
        accepted = getattr(preview, 'diff_accepted_blocks', None)
        if not accepted or block_id not in accepted:
            return False
        anchor = self._visible_block_id(preview)
        accepted.discard(block_id)
        self._refresh_block_views()
        reanchor = getattr(preview, 'reanchor_diff_change', None)
        if callable(reanchor):
            reanchor(anchor)
        return True

    def accept_blocks_except_undecided(self):
        '''一键接受所有待审块，跳过待定块。返回实际接受的数量。

        用于"大部分接受、少量留待定"的主流程：先把少数块在弹窗里标成
        待定，再点一次「全部接受 / 接受其余」，其余全部收起。
        '''
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return 0
        result = getattr(preview, 'diff_result', None) or {}
        changes = result.get('changes') or ()
        accepted = getattr(preview, 'diff_accepted_blocks', None)
        if accepted is None:
            accepted = set()
            preview.diff_accepted_blocks = accepted
        undecided = getattr(preview, 'diff_undecided_blocks', None) or set()
        to_accept = []
        for change in changes:
            if not isinstance(change, dict):
                continue
            block_id = change.get('block_id')
            if (not block_id or block_id in accepted
                    or block_id in undecided):
                continue
            to_accept.append(block_id)
        if not to_accept:
            return 0
        anchor = self._visible_block_id(preview)
        accepted.update(to_accept)
        self._refresh_block_views()
        reanchor = getattr(preview, 'reanchor_diff_change', None)
        if callable(reanchor):
            reanchor(anchor)
        return len(to_accept)

    def review_snapshot(self):
        '''批量操作前的快照（供 toast 撤销）。'''
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return (set(), set())
        return (set(getattr(preview, 'diff_accepted_blocks', None) or ()),
                set(getattr(preview, 'diff_undecided_blocks', None) or ()))

    def restore_review_snapshot(self, snapshot):
        '''恢复 review_snapshot 保存的接受/待定集合（批量接受撤销）。'''
        preview = getattr(self.document, 'preview', None)
        if preview is None or snapshot is None:
            return False
        accepted, undecided = snapshot
        preview.diff_accepted_blocks = set(accepted or ())
        preview.diff_undecided_blocks = set(undecided or ())
        self._refresh_block_views()
        reanchor = getattr(preview, 'reanchor_diff_change', None)
        if callable(reanchor):
            reanchor(None)
        return True

    def accept_block(self, block_id):
        """接受一块改动：不再标记、不再计数，但**不改文档**。

        语义是**审阅进度**（已与使用者确认，不要改成"终态确认"）：
        "这块我看过了"，而不是"这个结论我认了"。所以块内容之后再被改动时
        指纹会变，这块会自动重新出现——否则用户会看不到自己后来又改了什么，
        那种"被旧记录遮住"的失效比重复审阅更糟。

        接受是显示层的决定，只动集合与重绘；文档内容一个字节都不变。
        """
        if not block_id:
            return False
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False
        accepted = getattr(preview, 'diff_accepted_blocks', None)
        if accepted is None:
            accepted = set()
            preview.diff_accepted_blocks = accepted
        if block_id in accepted:
            return False
        anchor = self._visible_block_id(preview)
        accepted.add(block_id)
        undecided = getattr(preview, 'diff_undecided_blocks', None)
        if undecided:
            undecided.discard(block_id)
        self._refresh_block_views()
        # 接受会从可见列表里移除一块：若当前锚块还在，把下标拨回它；
        # 若接受的就是当前块，下标自然落到下一处（列表已左移），不需要再
        # step(+1)——那会跳过一处。
        reanchor = getattr(preview, 'reanchor_diff_change', None)
        if callable(reanchor):
            reanchor(anchor)
        if getattr(self, '_accepted_preview_active', False):
            # 临时预览按 accepted 集合生成：接受一块后必须重排，否则 PDF
            # 里这块的 diff 样式会一直留着。
            self.request_accepted_preview()
        return True

    @staticmethod
    def _visible_block_id(preview):
        '''当前导航器所指、且仍在可见列表里的块指纹（用于接受后重锚）。'''
        try:
            index = preview.diff_change_index
            visible = preview.visible_diff_rectangles()
            if isinstance(index, int) and 0 <= index < len(visible):
                return visible[index].get('block_id')
        except Exception:
            pass
        return None

    def _target_document_for(self, resolved_path, main):
        """把要改的文件解析成 (document, text, on_disk)。

        * 主文件 → 本对象持有的文档，走 buffer（可 Ctrl+Z）；
        * 子文件已在编辑器里打开 → 那个文档，走它的 buffer（同样可撤销）；
        * 子文件没打开 → 直接读写磁盘，不可撤销，调用方必须说明。

        (None, None, ...) 表示无法处理。
        """
        if main and resolved_path == os.path.normpath(os.path.abspath(main)):
            return self.document, self.document.get_all_text(), False
        target = None
        try:
            from setzer.app.service_locator import ServiceLocator
            if ServiceLocator.is_initialized():
                target = ServiceLocator.get_workspace().get_document_by_filename(
                    resolved_path)
        except Exception:
            target = None
        if target is not None:
            try:
                return target, target.get_all_text(), False
            except Exception:
                return None, None, False
        try:
            with open(resolved_path, 'r', encoding='utf-8') as handle:
                return None, handle.read(), True
        except OSError:
            return None, None, False

    def describe_revert(self, change):
        """撤销这一块会动哪里、能不能撤销（弹窗据此决定按钮与提示）。

        返回 dict：
          * 'available': 定位得到、可以撤销；
          * 'target': 'main' | 'subfile-open' | 'subfile-disk'；
          * 'undoable': 是否支持 Ctrl+Z（磁盘直写为 False）；
          * 'path': 哪个文件（给提示用，短名）；
          * 'reason': 不可用时的原因码（file-unresolved / target-unreadable /
            not-locatable / invalid-change），弹窗据此在窗口内解释。

        这里只做预判（读文件/查已打开文档），不写任何东西。
        """
        from setzer.document.diff_view import blocks as blocks_module
        info = {'available': False, 'target': None, 'undoable': False,
                'path': None, 'reason': None}
        if not isinstance(change, dict):
            info['reason'] = 'invalid-change'
            return info
        main = self._main_filename()
        try:
            from setzer.document.diff_view.provenance import ProvenanceLedger
            resolved = ProvenanceLedger._resolve_change_path(
                change.get('file'), os.path.dirname(main) if main else None)
        except Exception:
            resolved = None
        if not resolved:
            info['reason'] = 'file-unresolved'
            return info
        info['path'] = os.path.basename(resolved)
        target, text, on_disk = self._target_document_for(resolved, main)
        if text is None:
            info['reason'] = 'target-unreadable'
            return info
        if blocks_module.rejection_edit(change, text) is None:
            info['reason'] = 'not-locatable'
            return info
        info['available'] = True
        if main and resolved == os.path.normpath(os.path.abspath(main)):
            info['target'] = 'main'
            info['undoable'] = True
        elif on_disk:
            info['target'] = 'subfile-disk'
        else:
            info['target'] = 'subfile-open'
            info['undoable'] = True
        return info

    def revert_block(self, change):
        """撤销一块改动：把旧文本写回。返回 (ok, reason)。

        支持子文件（input/include 引入的章节）：已在编辑器里打开就走它的
        buffer（可 Ctrl+Z 撤销），没打开就直接写磁盘，此时不可撤销——调用方
        必须把这点告诉用户。

        两条"宁可不做"的守卫，任一不满足就拒绝并说明：
          * 该块的 new_text 必须在目标文件当前内容里唯一命中；
          * 文本与 buffer 的字符数一致（避免增补平面字符导致偏移错位）。

        reason 为 'on-disk' 时表示"已写盘但不可撤销"。
        """
        from setzer.document.diff_view import blocks as blocks_module
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return False, 'no-preview'
        if not isinstance(change, dict):
            return False, 'bad-change'
        main = self._main_filename()
        try:
            from setzer.document.diff_view.provenance import ProvenanceLedger
            resolved = ProvenanceLedger._resolve_change_path(
                change.get('file'), os.path.dirname(main) if main else None)
        except Exception:
            return False, 'other-file'
        if not resolved:
            return False, 'other-file'
        target, text, on_disk = self._target_document_for(resolved, main)
        if text is None:
            return False, 'not-locatable'
        edit = blocks_module.rejection_edit(change, text)
        if edit is None:
            return False, 'not-locatable'
        start, end, replacement = edit
        if on_disk:
            if self._revert_on_disk(resolved, text, start, end, replacement):
                return True, 'on-disk'
            return False, 'not-editable'
        buffer = getattr(target, 'source_buffer', None)
        if buffer is None:
            return False, 'not-editable'
        try:
            if len(text) != buffer.get_char_count():
                return False, 'not-locatable'
        except AttributeError:
            pass
        try:
            with target.user_action_group():
                buffer.delete(buffer.get_iter_at_offset(start),
                              buffer.get_iter_at_offset(end))
                if replacement:
                    buffer.insert(buffer.get_iter_at_offset(start), replacement)
        except Exception:
            return False, 'not-editable'
        return True, None

    @staticmethod
    def _revert_on_disk(path, text, start, end, replacement):
        """把编辑写回磁盘文件（子文件没打开时的路径）。

        先核对文件内容仍是刚读到的版本再写，避免期间被别处改过而覆盖。
        不可撤销：没有 buffer 就没有 undo 栈。
        """
        new_text = text[:start] + replacement + text[end:]
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                if handle.read() != text:
                    return False
        except OSError:
            return False
        # 原子替换：就地截断写入中途 ENOSPC 或断电会把用户的子文件截掉半截，
        # 而这条路径没有 buffer、也没有撤销余地。保留原文件权限位。
        from setzer.helpers.persistence import atomic_write_user_file
        try:
            atomic_write_user_file(path, new_text.encode('utf-8'))
        except OSError:
            return False
        return True

    def _refresh_block_views(self):
        '''接受/恢复之后同步预览的绘制与计数。'''
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return
        if preview.layout is not None:
            preview.layouter.update_diff_rectangles(preview.layout)
        preview.add_change_code('diff_position_changed')
        preview.add_change_code('diff_state_changed')
