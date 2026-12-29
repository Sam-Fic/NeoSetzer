# 贡献指南

感谢你对 NeoSetzer 的关注！本文档说明参与开发的基本流程。

## 许可与版权

- NeoSetzer 以 **GPL-3.0-or-later** 发布。提交贡献即表示你同意在同一许可证下授权你的贡献（inbound = outbound），无需签署 CLA。
- 保留文件中原有的版权与许可证声明；新增源文件建议在文件头写明版权行和 `SPDX-License-Identifier: GPL-3.0-or-later`。
- 引入第三方代码、数据或素材前，请确认许可证与 GPL-3.0-or-later 兼容，并在 [NOTICE](NOTICE) 中补充来源、版权与许可证；同时按需在 [AUTHORS.md](AUTHORS.md) 或对应 `po/*.po` 的 `translator-credits` 中标注贡献者。
- 不要在未更新 `NOTICE` / `AUTHORS.md` 的情况下复制外部项目的大段代码或资源。

## 翻译贡献

NeoSetzer 使用 gettext 进行国际化，翻译文件位于 `po/` 目录，当前支持 7 种语言：de、es、fr、it、pt_BR、zh_CN、zh_TW。

改动可翻译字符串（`_(...)` 文本或 XML 中声明可翻译的属性，目前包括软件包描述）后，必须重新生成 POT 模板，并用 `po/sync-po.sh` 同步 po 文件、提交前运行 `--check`。新增或删除 Python 源文件后运行 `po/generate-potfiles.sh` 更新 `po/POTFILES`。禁止手动运行 `msgmerge`。详细流程见 [po/README.md](po/README.md)。

## 代码贡献

### 开发环境

```bash
meson setup builddir --prefix=/usr
ninja -C builddir
./scripts/dev/setzer.dev
```

运行 GUI 一律用 `./scripts/dev/setzer.dev`：它把仓库源码注入 `sys.path` 并直接指向源码内资源（改 CSS 即时生效）。不要用其它入口——`/usr/lib/python3/dist-packages` 装有系统级旧版 Setzer，`python -I`（隔离模式，忽略 PYTHONPATH）或仓库内 `build/setzer`（不注入 `sys.path`）都会静默导入旧版，表现为「对象没有某方法/属性」的诡异 AttributeError。临时脚本需在文件头部显式 `sys.path.insert(0, <仓库根>)` 再 import。

### 静态检查

项目用 [ruff](https://docs.astral.sh/ruff/) 做静态检查（只启用 pyflakes 规则集），配置在根目录 `ruff.toml`。提交前建议跑一次，要求零告警：

```bash
ruff check . --no-cache
```

`--no-cache` 避免缓存报出已修复文件的旧错误。

两点项目约定已写进配置，不是误报也不是需要绕开的告警：

- `_` / `ngettext` 翻译函数由 `setzer.in` 启动时注入 builtins（`builtins._ = trans.gettext`），各模块直接使用属正常写法，勿改成逐文件 import——那会破坏「界面语言偏好优先于系统语言」的机制；
- 各包 `__init__.py` 里的导入是有意转出口，供其他模块短路径 import。

### 测试

**本机一律用 headless 包装脚本跑测试**，不要直接 `meson test -C builddir`：

```bash
./scripts/dev/test-headless                    # 全部测试
./scripts/dev/test-headless test_persistence   # 只跑指定测试，其余参数同理透传
```

脚本用 `xvfb-run` 起独立虚拟显示，并强制 `GDK_BACKEND=x11`，让需要真实 widget 的用例在里面开窗，不弹到你的桌面。直接 `meson test` 时，本机若为 Wayland 会话（`XDG_SESSION_TYPE=wayland`），那些用例的 `Gdk.Display.get_default() is not None` 守卫会拿到真实显示，窗口直接弹到当前桌面、打断工作。只给 `xvfb-run` 换 `DISPLAY` 而不覆盖后端无效——GTK4 仍会走 Wayland 连回真实桌面，所以 `GDK_BACKEND=x11` 这一步不能省。

CI 是无显示环境，继续走它自己的 `meson test`（无 display 时 GUI 用例自动跳过）；这个脚本是本机开发用的，不进 CI 流程。脚本只包装显示层，其余参数原样传给 `meson test`，下面的 meson 约定照常适用。

几条硬约定（都源于真实事故）：

- **新测试文件必须注册进 `tests/python/meson.build` 的条目表**。`meson test` 只运行已注册的文件——未注册的文件即使提交了也永远不会被执行。`test_project_manifests.py` 会自动检查漏注册、失效条目和测试名不一致。
- **用 `unittest.TestCase` 风格**。套件以 `python3 -m unittest` 运行，pytest 风格的普通类 + `test_` 方法装载不到任何用例、静默跳过。
- 真实 PhiTeX 对拍等慢测试仍须注册，并在缺少外部依赖时跳过；设置 `NEOSETZER_SKIP_SLOW=1` 可显式跳过它们。不要用「不注册」代替慢测试守卫。

测试在无显示环境下运行：GTK 强耦合的逻辑用 `load_method` 按需抽取方法 + 桩命名空间的方式测（范例：`test_frequent_build_ui_feedback.py`），不要在模块级实例化 widget。

需要真实 widget 的用例必须以 `Gdk.Display.get_default() is not None` 作跳过守卫——无显示环境下 `Gtk.init()` 依然成功，但实例化 Python 定义的 widget 子类会直接 SIGSEGV（详见 [docs/dev/gtk-pitfalls.md](docs/dev/gtk-pitfalls.md) 第 6 节；范例：`test_agent_terminal_tabs.py`）。

- **不要用固定 sleep 等布局**：窗口首次分配尺寸与 popover 的 grab 都要等合成器 configure 回来（本机 niri 实测 0.2~2s 不等），并行跑十几套 GUI 用例时固定 `pump(60)` 会读到全 0 的尺寸。改成 `pump_until(predicate)` 轮询，另有 `tests/python/popover_menu_support.py` 提供菜单等待与「激活菜单项」的统一退化路径。
- **能弹真实菜单的用例要写退化路径**：GtkPopover 只有在顶层窗口持有合成器焦点时才 map（无焦点/锁屏/Xvfb 下永不 map，连 `GtkModelButton` 都不会构建）。断言菜单项时从菜单模型取绑定动作激活，再 `popdown()` 走同一条 `closed` → 延迟清理链路，别只钉 `get_mapped()`。
- **要独占显示的套件登记进 `tests/python/meson.build` 的 `exclusive_tests`**（`is_parallel: false`）：量真实分配宽度、popup 真实菜单的用例并行时会互相抢焦点与帧回调。

### 翻译文件 diff 优化

`sync-po.sh` 会重排 po 条目并刷新行号引用，导致 `git diff` 展示数千行噪音。
仓库根目录的 `.gitconfig` 定义了 `po-diff` driver，以 `msgid` 块为边界切 hunk，
把 po 文件的 PR 视图变得可读。

启用（克隆仓库后跑一次）：

```bash
git config include.path ../.gitconfig
```

### 提交规范

提交信息使用 Conventional Commits 格式：

```
type(scope): 简短描述

可选的详细说明。
```

常用 type：`feat`（新功能）、`fix`（修复）、`i18n`（翻译）、`refactor`（重构）、`docs`（文档）。

首行不超过 72 个字符，正文每行不超过 72 个字符，首行之后空一行再写正文。多行提交信息写进仓库根目录下的临时文件（已被 `.gitignore` 覆盖）后用 `git commit -F <文件>`：`-m` 里的 `\n` 会原样留在提交信息里。

### Git 钩子

仓库提供两个钩子（`scripts/dev/git-hooks/`），克隆后跑一次即可启用：

```bash
./scripts/dev/git-hooks/install
```

- `pre-commit`：拦截临时文件、本地工具目录（`.box-agent-scratch/`、`.box-agent/`、`.codebuddy/` 等）、新增代码里的调试残留（`breakpoint()`、`pdb.set_trace()`），以及疑似个人信息（真实项目名、论文标题、家目录用户名、联系方式、私钥与令牌）。
- `commit-msg`：校验上文的 Conventional Commits 格式、行宽和字面量 `\n`。

安装脚本只写仓库本地配置 `core.hooksPath`，不碰 `~/.gitconfig`；停用用 `git config --unset core.hooksPath`。钩子按路径和提交信息判断，正常开发流程（临时 `reset`、`stash`、改写未推送的提交）不受影响。`git commit --no-verify` 会跳过全部钩子，慎用。

注意：git 会静默跳过没有可执行位的钩子。仓库启用了 `core.fileMode`，新增或修改钩子脚本后，确认模式位一并入库（`git update-index --chmod=+x <文件>`），`install` 也会在缺少执行位时报错。

### 个人信息防护

测试夹具和文档示例里不要写真实内容：路径用 `/home/user/…`，项目名用「示例项目」这类中性词，联系方式用 `example.com` 域。仓库提供扫描器拦这类内容：

```bash
python3 scripts/dev/scan_personal_info.py --worktree   # 全仓扫描
python3 scripts/dev/scan_personal_info.py --staged     # 只看暂存区新增行
python3 scripts/dev/scan_personal_info.py --history    # 扫历史提交
```

通用规则（家目录用户名、国内手机号、证件号、非白名单邮箱、私钥与令牌）始终生效；
只有你知道的字符串（真实项目名、论文标题等）写在仓库外的私密词表里。
全机共用一份，放在 `~/.config/personal-info-scan/patterns.txt`（本仓库的钩子也会读它）：

```bash
mkdir -p ~/.config/personal-info-scan
cp scripts/dev/personal-patterns.example.txt ~/.config/personal-info-scan/patterns.txt
```

机器上还装有独立于任何仓库的 `~/.local/bin/scan-personal-info`，可扫描任意目录与全部仓库：

```bash
scan-personal-info --audit ~/Desktop          # 目录下所有 git 仓库
scan-personal-info --path ~/notes             # 任意文件或目录
```

**词表文件本身绝不能提交进仓库**，否则等于把要防的内容直接公开。误报可加进
`scripts/dev/scan-allowlist.txt`（路径 glob，豁免身份类规则）。

钩子调用时带 `--only-published`：**仓库没配 remote 就直接跳过**。纯本地仓库没有
发布通道，拦提交只是白添摩擦；等真的加了 remote 要发布时，保护自动生效。
需要手工检查一个本地仓库时，去掉这个参数即可。

### CI

所有 push 和 PR 会自动运行 [Run unit tests](.github/workflows/test.yml)，包括 ruff 静态检查、单元测试和翻译文件校验。PR 在 CI 通过后方可合入。

个人信息扫描**不在 CI 里跑**，只在本地的 pre-commit 钩子中生效：扫描规则和私密词表都属于本机配置，放到 CI 上既拿不到私密词表，也没有意义。

## 问题反馈

请通过 [NeoSetzer Issues](https://github.com/Sam-Fic/NeoSetzer/issues) 报告 bug 或提出功能建议。

## 行为准则与安全

参与本项目即表示你同意遵守 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)（Contributor Covenant 2.1）。安全问题请不要公开提交 issue，按 [SECURITY.md](SECURITY.md) 私下报告。
