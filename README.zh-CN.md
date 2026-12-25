# NeoSetzer

<div align="center">
  <img src="data/io.github.sam_fic.NeoSetzer.svg" alt="NeoSetzer" width="128" height="128">
</div>

[English](README.md)

---

一款简单但功能完整的 LaTeX 编辑器，支持 Linux、Windows 和 macOS，遵循 GNOME HIG。

> 这是 [Setzer](https://github.com/cvfosammmm/Setzer) 的一个 fork，原作者为 Robert Griesel（[@cvfosammmm](https://github.com/cvfosammmm)）。
> 原项目官网 <https://www.cvfosammmm.org/setzer/>，基于 GPL-3.0-or-later 许可证。

![截图](data/screenshot.png)

欢迎通过本仓库的 GitHub Issue 提供关于设计、代码架构、错误报告和功能请求的反馈。

在原项目的基础上遵循 GNOME HIG 重新设计，现代且美观。

全面优化的 UI/UX 设计，希望你能感受到我打磨的各处细节: )

## 功能特性

NeoSetzer 保留 Setzer 熟悉的「编辑—构建—预览」工作流，同时加入现代化的 GNOME 界面，以及大量写作、诊断与 AI 辅助工具。依赖外部程序的功能（PhiTeX、chktex、Git、AI Agent CLI）均为可选项；未安装时应用会正常降级，不影响基本使用。

### 新增功能

| 方面 | 亮点 |
|------|------|
| 界面 | 基于 GTK 4 / libadwaita 全面遵循 GNOME HIG 重新设计，原生 Adwaita |
| 命令查找 | 内置**命令面板**（`Ctrl+.`），支持模糊搜索、分类、关键词与最近使用命令 |
| AI 辅助 | 源码选区或 PDF 区域的 **AI 批注**、针对构建错误的 **AI Fix**、内嵌 **Agent 终端**，适配 opencode / claude / codex / gemini / aider / pi / codebuddy，并可显示 AI 编辑后的 PDF diff |
| 实时编译 | **PhiTeX** 快速增量编译与实时预览、双向精确 SyncTeX |
| 实时预览 | **TikZ 片段预览**、**数学公式悬停预览**、PDF 搜索、文字选择、放大镜工具栏、独立预览窗口、外部修改监控 |
| Git | 行号栏改动标记、**Changes / Commits** 侧栏、暂存/提交/推送，文件 diff |
| 结构化写作 | 文档向导、用户文档模板、支持 CSV/TSV 导入的插入表格、矩阵对话框、插入图片、文献管理器与文献格式化、导言区助手 |
| 编辑 | 多光标与列选择、代码折叠、粘性滚动、代码片段、智能引号、上下标自动花括号、列表续行、括号补全、书签、带词表管理的拼写检查 |
| Typst | 使用外部 `typst` 命令行编辑、构建并预览 `.typ` 文档；语法高亮、结构大纲，以及可选的 [Tinymist](https://github.com/Myriad-Dreamin/tinymist) 语言服务带来的实时诊断、悬停与跳转定义 |
| 实时协作 | 基于 **TeXWerk**（NeoSetzer fork）的浏览器实时共编：编译仍由本机 **PhiTeX** 掌控，链接与二维码分享弹窗，源码/PDF **AI 批注同步与网页触发发送**，以及双向实时评论与聊天 |

### 实时协作（TeXWerk WebUI）

NeoSetzer 可以借助 [TeXWerk NeoSetzer fork](https://github.com/Sam-Fic/texwerk)（上游：[vsitzmann/texwerk](https://github.com/vsitzmann/texwerk)）的本地 checkout 把项目共享给浏览器端协作者。项目目录**零移动**、文件不会上传到任何第三方服务：协作者的浏览器直接连接你本机启动的 TeXWerk 服务。

- **运行要求与配置（Linux）：** Node.js **22.18+**、用于沙箱隔离运行的 `bubblewrap`（`bwrap`），以及**已构建**的 TeXWerk fork checkout（执行过 `npm install` 和构建、生成 `dist/client/index.html`）。在「偏好设置 → 构建系统 → TeXWerk Live Collaboration」里把「TeXWerk Checkout Folder」指向该目录即可。NeoSetzer 自身绝不下载或安装 TeXWerk；该分组里的「复制安装提示词给 AI Agent」按钮可一键复制安装提示词，交给你的 Agent 完成克隆与构建。
- **启动与分享入口：** 主**汉堡菜单 → Share Project…**（主标题栏快捷分享按钮默认隐藏，可在上述偏好设置分组勾选 *Show Share Button in Header Bar* 开启）。居中共享弹窗内提供链接与**二维码**，可选三种监听范围：**局域网（LAN）**、**Tailscale** 或**仅本机（`127.0.0.1`）**。所有模式只绑定具体 IPv4 地址，绝不绑定 `0.0.0.0`；请勿将服务直接暴露到公网。
- **编译完全由本机接管：** 网页端运行在外部编译（host-compile）模式，编译只由本机 NeoSetzer 用 **PhiTeX** 执行。「网页编译」策略（`auto` / `ask` / `deny`，默认 `auto`）决定协作者点击网页编译按钮时本机如何处理。首次打开网页会直接看到 NeoSetzer 已有的 PDF，不必先等一次重编；你自己打开浏览器时通过 `?name=` 自动带上协作名免输用户名（复制给协作者的链接和二维码不带 `name`，避免同名）。
- **支持任意项目目录：** 项目可以位于磁盘任意位置，不要求放在 TeXWerk 根目录下（通过 `--project-map` 映射）；外部目录项目禁止网页端重命名/移动/删除。文档处于协作会话托管期间，由 TeXWerk 服务端把 Y.Text 原子写回磁盘，本地保存、编译和撤销/重做快捷键自动路由到会话；本地 auto-build 与 mtime 轮询重载自动让位，避免与远端编辑竞争。
- **网页端 AI 批注：** 网页右栏的 **AI** Tab 与 NeoSetzer 原生 **AI 批注**模型实时双向同步——一致的编号（`AI #N`）、取自本机偏好设置的预设列表、指令、源码琥珀色高亮与 gutter 角标、PDF 引脚以及「Sent / History」历史分组。在网页编辑器框选源码点击 **✨ AI**（`Ctrl+Alt+A`）即可新建批注；点 **Send / Send All** 会调用你桌面上真实的 `AnnotationSender` Agent 流程发送（未信任的目录仍需在 NeoSetzer 弹窗确认），发送回执与 `sent` 状态同步回网页。只读协作者可草拟批注，但不能触发发送。
- **评论与聊天双端同步：** 网页端的 Comments / Chat 与 NeoSetzer 原生 **Comments & Chat** 非模态窗口（共享弹窗内点 **Open Comments & Chat** 打开）双向实时同步。未解决的评论会高亮在本地编辑器源码上，讨论窗口未聚焦对应标签页时收到新消息或提及会弹 toast 提醒。

## 平台支持

| 平台 | 运行时栈 |
|------|----------|
| Linux（Ubuntu 26.04+、Debian 14+、Fedora、Arch 等） | 系统 GTK4 + libadwaita 1.9+ |
| Linux（Flatpak，x86_64） | `org.gnome.Platform//51` + TeX Live SDK 扩展 |
| Windows 10/11（x86_64） | 便携式 MSYS2 UCRT64 GTK4 栈 |
| macOS Apple Silicon（ARM64） | 自包含 `.app` 发布包 |
| WSL（Windows Subsystem for Linux） | WSL 内的 Linux 发行版 |

## 安装

1. **Debian 系软件包**——预编译的 `.deb` 包已发布在本 fork 的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 中。请在那里查看最新构建版本。deb 包名是 `neosetzer`（顶替 Debian 官方仓库里上游的 `setzer` 包），安装后的命令仍是 `setzer`。
2. **Flatpak bundle**——同一个 Releases 页面里的 `NeoSetzer-<版本号>-x86_64.flatpak`。见[在 Flatpak 上运行 NeoSetzer](#在-flatpak-上运行-neosetzer)；注意包里**不含** TeX Live。
3. **Windows 便携 zip**——本 fork 的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 中的 `setzer_<版本号>_windows_x64.zip`。解压到任意目录后运行 `ucrt64\bin\setzer.exe` 即可，无需 MSYS2、无需安装程序。详见[使用便携 zip](#使用便携-zip)。
4. **macOS Apple Silicon 应用包**——下载 `setzer_<版本号>_macos_arm64.zip` 并解压 `NeoSetzer.app`；当前 Gatekeeper 与签名状态见 [macOS 打包说明](docs/packaging/macos.md)。
5. **从源码构建**（见下文）——适用于任何 Linux 发行版或 Windows（通过 MSYS2），只要依赖可用。

> **未上架 Flathub。** 本 fork 仅通过本仓库的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 分发。Flatpak 版是挂在 Release 上的普通 `.flatpak` 文件，不是 Flathub 上的条目。

## 在 Debian/Ubuntu 上运行 NeoSetzer

NeoSetzer 在 Ubuntu 上开发和测试。

> **支持的发行版：** 预编译 `.deb` 需要 **GTK 4.10+**、**libadwaita 1.9+**（GNOME 50 或更新；应用还使用了 `Adw.ToggleGroup`、`Adw.Spinner`、`Adw.ShortcutsDialog`、`Adw.Sidebar`）和 **Python 3.10+**，这些版本约束已写入包的 `Depends`，因此适用于 **Ubuntu 26.04 及以上**、**Debian 14（forky）及以上**。更旧的发行版不满足约束：apt 会直接拒绝安装（Ubuntu 24.04 自带 libadwaita 1.5、Ubuntu 25.10 自带 1.8），从源码运行也不行（上述 GI 绑定在导入时就要求对应版本），请升级系统。
>
> `gir1.2-webkit-6.0` 和 `gir1.2-vte-3.91` 都是**可选**依赖（Recommends）。WebKit 用于帮助窗口内嵌浏览器和 Typst Web 预览的内嵌显示：缺少时帮助页与 Typst 预览都改用系统浏览器（装上 `gir1.2-webkit-6.0` 即可内嵌）。VTE 用于 AI 内嵌终端：缺少时 AI 发送回退到外部终端 + 剪贴板。两者都不影响应用正常启动。

1. 运行以下命令安装前置软件包：

   ```bash
   # 在 Linux 终端中执行
   apt-get install meson ninja-build python3-gi gir1.2-gtk-4.0 gir1.2-gtksource-5 gir1.2-pango-1.0 gir1.2-poppler-0.18 gir1.2-soup-3.0 gettext python3-cairo python3-gi-cairo gir1.2-adw-1 python3-numpy gir1.2-xdp-1.0
   ```

   可选的 WebKit/VTE 集成：

   ```bash
   apt-get install gir1.2-webkit-6.0 gir1.2-vte-3.91
   ```

   > 注：`gir1.2-xdp-1.0`（libportal 的 GIR）仅用于 Linux/Flatpak 检测。Windows 不使用这些 apt 包名；WebKit/VTE 在对应 GI 绑定时仍为可选功能，缺失时按上文说明降级（见下文）。

2. 从 GitHub 克隆 NeoSetzer 仓库：

   ```bash
   # 在 Linux 终端中执行
   git clone https://github.com/Sam-Fic/NeoSetzer.git
   ```

3. 进入 NeoSetzer 目录：

   ```bash
   # 在 Linux 终端中执行
   cd NeoSetzer
   ```

4. 运行 meson：

   ```bash
   # 在 Linux 终端中执行
   meson setup builddir
   ```

   > 注意：某些发行版可能不包含未从发行版软件包安装的 Python 模块的系统级安装。在这种情况下，你需要将 NeoSetzer 安装到主目录中，使用 `meson setup builddir --prefix=~/.local`。

5. 使用以下命令安装 NeoSetzer：

   ```bash
   # 在 Linux 终端中执行
   ninja install -C builddir
   ```

   或本地运行：

   ```bash
   # 在 Linux 终端中执行
   ./scripts/dev/setzer.dev
   ```

## 在 Flatpak 上运行 NeoSetzer

Flatpak 版以单文件 bundle 的形式挂在本 fork 的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 上，未上架 Flathub。Flathub 仍然要用，但只是作为运行时的来源：

```bash
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user ./NeoSetzer-<版本号>-x86_64.flatpak
```

**包里不含 TeX Live。** 装好 TeX 之前什么也编译不了，需要自行安装 TeX Live SDK 扩展——下载 3–4 GB，而且分支号必须与运行时的 freedesktop-sdk 底座一致：

```bash
flatpak install flathub org.freedesktop.Sdk.Extension.texlive//26.08
```

找不到解释器时，偏好设置里显示的也是这条命令。扩展是只读挂载，`tlmgr` 写不进去，额外宏包放进 `~/texmf`。

**从旧 app id（`org.cvfosammmm.NeoSetzer`）的版本升级？** Flatpak 把新 id 当成另一个应用，沙盒里的设置不会自动继承。先退出新旧两版，拷一次：

```bash
old="$HOME/.var/app/org.cvfosammmm.NeoSetzer"; new="$HOME/.var/app/io.github.sam_fic.NeoSetzer"
mkdir -p "$new/config/neosetzer" "$new/data/io.github.sam_fic.NeoSetzer"
cp -a "$old/config/neosetzer/." "$new/config/neosetzer/"
cp -a "$old/data/org.cvfosammmm.NeoSetzer/." "$new/data/io.github.sam_fic.NeoSetzer/"
```

确认新版正常后用 `flatpak uninstall org.cvfosammmm.NeoSetzer` 删掉旧应用。`.deb` 和源码运行不需要这一步：配置目录名没变，用户模板目录由应用启动时自动迁移。

从 `.deb` 版切过来之前值得知道的差异：

- WebKit 不在运行时里，帮助页与 Typst 预览改为在系统浏览器中打开，不再内嵌。
- 打印到物理打印机不受支持；导出 PDF 仍然可以。
- 沙盒默认可读 Documents、Downloads、Desktop，以及只读的 `~/texmf`。其他位置的工程用菜单里的 **Open a Folder…** 打开：文件选择器会把整个目录树交给沙盒，且授权跨重启保留。必须不经选择器直接使用的路径（自定义 `TEXMFHOME`、固定的外部资源目录）需要 Flatseal 或 `flatpak override`；首次引导里有可复制的命令（偏好设置 ▸ 通用 ▸ Flatpak 设置与疑难解答 可重开）。另外仍申请 `org.freedesktop.Flatpak` 总线权限，因为外部 PDF 查看器、Typst/Tinymist、PhiTeX、Git 都直接调用宿主自己的工具。

更新方式是下载新 bundle 覆盖安装：

```bash
flatpak install --user --reinstall ./NeoSetzer-<版本号>-x86_64.flatpak
```

## 在 Windows 上运行 NeoSetzer

NeoSetzer 原生支持 Windows。GTK4 运行时栈由 **MSYS2** 提供（这是 Windows 上获取最新 GTK4 / libadwaita / GtkSourceView 5 / Poppler 二进制文件的唯一可靠来源）。

有两种使用方式：

- **便携 zip** —— 最省事，无需安装 MSYS2。见下文。
- **从源码构建** —— 适合开发或需要修改 NeoSetzer 的场景。见第 1 步及以后。

### 使用便携 zip

`setzer_<版本号>_windows_x64.zip` 是一个自包含的构建产物（约 128 MB，解压后约 349 MB），已打包 Python、GTK4 以及全部运行时依赖。无需安装任何东西，也不会写注册表。

1. 从 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 页面下载 `setzer_<版本号>_windows_x64.zip`。

2. 解压到**任意目录**——U 盘、`D:\Apps\NeoSetzer`、桌面都可以，没有固定的安装路径要求。

   > 在资源管理器里右键 →「全部解压缩」即可。也可以用 PowerShell：
   >
   > ```powershell
   > Expand-Archive setzer_74_windows_x64.zip -DestinationPath D:\Apps\NeoSetzer
   > ```

3. 运行解压目录下的 **`ucrt64\bin\setzer.exe`**——在资源管理器里双击，或从 cmd / PowerShell 调用。它不打开控制台窗口，任务栏与资源管理器里的图标都是 NeoSetzer。

   > **PowerShell 注意：** 运行时**不要加引号**，或者在前面加调用运算符（`& "…\setzer.exe"`）。只加引号的路径会被当作字符串回显，不会执行。

   > 排错需要控制台输出时，改运行同目录的 `setzer.bat`，它会保留控制台并打印 traceback。

4. 想固定到任务栏或开始菜单，给 `setzer.exe` 创建一个快捷方式即可（右键 →「发送到」→「桌面快捷方式」）。

卸载时直接删除该文件夹即可。个人设置保存在 `%LOCALAPPDATA%\setzer`（即 `C:\Users\<你的用户名>\AppData\Local\setzer`），跨版本保留——想彻底清理的话把这个目录一并删掉。

> **还需要装 MSYS2 吗？** 不需要，所有依赖都已打包。另外**不要**把解压出来的 `ucrt64\bin` 加进系统 `PATH`——如果你机器上同时装了 MSYS2，两套 GTK4 运行时会互相遮蔽，引发很难排查的 DLL 报错。
>
> **LaTeX 仍需单独安装。** zip 里只有编辑器，不含 LaTeX 发行版，参见下文「在 Windows 上安装 LaTeX 发行版」。

### 从源码构建（Windows）

在 Windows 上从源码构建，需先安装 [MSYS2](https://www.msys2.org/)，然后按 [docs/packaging/windows.md](docs/packaging/windows.md) 中的依赖安装和构建步骤操作。

## 安装 LaTeX 发行版

NeoSetzer 是编辑器，不自带 TeX 引擎。构建文档前请先按你的平台安装发行版；解释器需在 `PATH` 中（也可在「偏好设置 → 构建系统」里指定自定义路径）。

- **Windows：** `winget install -e --id MiKTeX.MiKTeX`，或从 <https://miktex.org/download> 下载 MiKTeX 安装程序。MiKTeX 可按需自动安装缺失的宏包。
- **macOS：** `brew install --cask mactex`，或从 <https://tug.org/mactex/> 下载 MacTeX。想要更小的下载体积可用 `brew install --cask basictex`，再用 `tlmgr` 按需补装宏包。
- **Linux（Debian/Ubuntu）：** `sudo apt install texlive-latex-base`（XeLaTeX 和更多宏包再加 `texlive-xetex` / `texlive-latex-extra`）。Fedora：`sudo dnf install texlive-scheme-medium`。Arch：`sudo pacman -S texlive-core`。
- **Flatpak：** 运行 `flatpak install org.freedesktop.Sdk.Extension.texlive//26.08` 安装 TeX Live SDK 扩展，然后重启 NeoSetzer。宿主系统上安装的 TeX 也会被检测到。

## 在应用内构建文档

要指定构建命令，请打开"偏好设置"对话框，在"LaTeX 解释器"下选择你想要的命令。

推荐使用一款新的快速编译器 [PhiTeX](https://phitex.org/)，本应用为其做了适配。

### Typst 文档

Typst 支持使用官方 `typst` 命令行编译器。请从
<https://github.com/typst/typst/releases>（或发行版包管理器）安装并确保它在
`PATH` 中；也可以在「偏好设置 → 构建系统 → Typst」里指定自定义路径。
打开或新建 `.typ` 文件后，用与 LaTeX 相同的构建按钮编译。PDF 会写在源文件
旁边（用于导出与打印），预览面板则内嵌 Tinymist 自带的实时网页预览——
点击预览里的文字会跳到编辑器对应行。

预览与可选的语言功能（补全、悬停、跳转定义与实时诊断）由
[Tinymist](https://github.com/Myriad-Dreamin/tinymist) 语言服务器提供。
安装 `tinymist` 并放入 `PATH`（或在偏好设置中填写路径），保持「使用 Tinymist
语言服务器」开启即可。未安装时 Typst 文档仍可正常构建，`typst` 命令的编译
错误会显示在编辑器和构建日志中，预览面板会提示需要 Tinymist。

> **关于定位。** 这里的 Typst 支持是给 LaTeX 编辑器附加的便捷支持：编译、
> 语言服务、预览面板。如果 Typst 是你的主要写作方式，建议改用
> [Typesetter](https://flathub.org/apps/net.trowell.typesetter)——专为 Typst
> 做的编辑器（Rust + GTK，源码在
> [Codeberg](https://codeberg.org/haydn/typesetter)）。

## 联系方式

本 fork 的开发和讨论在 GitHub 上进行，地址为 [https://github.com/Sam-Fic/NeoSetzer](https://github.com/Sam-Fic/NeoSetzer "项目地址")。
关于原上游项目，请参见 [https://github.com/cvfosammmm/setzer](https://github.com/cvfosammmm/setzer)。

## 致谢

NeoSetzer 是 [Setzer](https://github.com/cvfosammmm/Setzer) 的 fork，原作者为 Robert Griesel 及其贡献者。上游项目的代码贡献者与译者已在 [AUTHORS.md](AUTHORS.md) 和应用内“关于”对话框中标注。

NeoSetzer 从其他 LaTeX 编辑器中汲取了一些灵感。例如，侧边栏中的符号大多与 LaTeXila 中的相同、自动补全建议大多与 Texmaker 相同。语法高亮方案基于 GtkSourceView 中的 Tango 方案和 Gnome Builder 方案。

源码树和二进制包中包含的第三方组件（GtkSourceView 语言定义、来自 Typesetter 的 `typst.lang`、LaTeX2e 非官方参考手册、源自 TeXstudio 的 LaTeX 命令数据、Adwaita 图标主题与 GNOME Icon Library，以及随包分发的运行库）及其许可证均列在 [NOTICE](NOTICE) 中；各文件内部的许可证声明优先。

图标：[Icon Library](https://gitlab.gnome.org/World/design/icon-library)

用户界面部分设计参考：[GNOME Text Editor](https://gitlab.gnome.org/GNOME/gnome-text-editor)

AI 批注功能的参考项目：[Papilot](https://papilot.ai/)

快速的 LaTeX 编译器：[PhiTeX](https://phitex.org/)

Typst 编译器：[Typst](https://typst.app/)

Typst 语言服务器：[Tinymist](https://github.com/Myriad-Dreamin/tinymist)

实时协作与 WebUI：[TeXWerk](https://github.com/vsitzmann/texwerk)（作者 Vincent Sitzmann，MIT 许可证），通过 [NeoSetzer fork](https://github.com/Sam-Fic/texwerk) 集成。`setzer/collab/texwerk_sidecar.mjs` 中的 WebSocket provider 逻辑参照 TeXWerk 实现，网页端编辑器与 PDF 评论基础设施同样来自 TeXWerk；MIT 许可证全文已收录于 [NOTICE](NOTICE)。

CRDT 协同模型：[Yjs](https://github.com/yjs/yjs)（作者 Kevin Jahns 及贡献者，MIT 许可证），在 TeXWerk 中承担共享文本、相对位置锚点、评论、聊天与 AI 批注同步。

共享弹窗二维码编码：[libqrencode](https://github.com/fukuchi/libqrencode)（作者 Kentaro Fukuchi，LGPL-2.1-or-later），运行时动态加载系统库。

## 参与贡献

欢迎参与贡献。开发流程见 [CONTRIBUTING.md](CONTRIBUTING.md)，社区行为规范见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 许可证

NeoSetzer 是自由软件：你可以依据自由软件基金会发布的 GNU 通用公共许可证（GPL）第 3 版或更高版本的条款重新分发和/或修改它。完整许可证文本见 [COPYING](COPYING)。

NeoSetzer 是 Setzer 的修改版本。本 fork 创建于 2026 年 7 月，修改内容记录在 [CHANGELOG.md](CHANGELOG.md) 与 Git 历史中。第三方组件及其许可证见 [NOTICE](NOTICE)，贡献者名单见 [AUTHORS.md](AUTHORS.md)。
