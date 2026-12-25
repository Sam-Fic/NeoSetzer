# Changelog

## v94 — 2026-12-26

### 主要改进

- **TeXWerk 实时协作**：分享弹窗改用 HeaderBar 开关，展示协作者头像列表与评论/未读数量角标；PhiTeX 接管编译，网页端 AI 批注与评论实时同步回编辑器，光标名牌优化。安装指南补充 TeXWerk 配置与前置依赖，示例项目新增浏览器实时协作图册与截图。
- **本地 Agent 与编辑器镜像**：分享弹窗新增「Agent / 本地编辑器」入口，可直接在本机项目文件夹启动已配置的 Agent CLI（无需复制项目、无需命令行或路径设置），也可把会话镜像到本地文件夹供外部编辑器或另一台计算机使用；网页聊天里写 `@agent` 即可把消息转发给宿主 Agent，它用 `tw say` 回复。
- **PDF 查找与页码**：查找改为悬浮胶囊并支持全文档命中导航，页码指示器改为左下角悬浮胶囊并适配窄宽，预览工具栏按三段式行序对齐独立窗口；侧栏动画与分隔线拖动期间冻结预览和编辑器画面，选区叠层与框选路径局部重绘。
- **Diff 更好用**：改动带编号角标与右缘悬浮导航，支持待定与批量接受；diff PDF 支持源码正向跳转与点击反查，并保持视野、补齐空状态反馈；成功 diff 不再弹 toast，改用未读圆点提醒。
- **界面与文档管理**：侧栏新增书签页；文献管理器改为多页导航与内联引用编辑；Add / Remove Packages 对话框重做；Typst 支持设置根文档并新增 Typst 帮助页；搜索结果命中词加粗，标签右键新增文件路径动作。
- **AI 与输入法**：AI 批注可附加图片并引用到提示词，顶栏发送态只统计未发送批注；弹层搜索框与预览快捷键在输入法组字期间让位输入法。
- **同步与稳定性**：反向同步滚动改为水平居中避免行首被裁，整行高亮回跳按区间居中；只读刷新与快照不再触发外来仓库 hooks，PhiTeX live 自动构建热路径开销降低；Windows 分数缩放补偿、UI 倍率缩放与原生 CSD 阴影圆角描边恢复。

### Improvements

- **feat**: Integrate TeXWerk live collaboration with a share dialog HeaderBar switch, collaborator avatars, comment and unread badges, PhiTeX-driven builds, and live sync of web AI annotations and chat.
- **feat**: Add a Local Agent / Editor mirror entry to the share dialog. Launch your configured AI agent CLI directly in the live project folder (no copy, no command line or path setup), or mirror the session to a local folder for an external editor or another computer; `@agent` in web chat forwards messages to the host agent, which replies with `tw say`.
- **feat**: Turn PDF find into a floating capsule with document-wide hit navigation, move the page indicator to a bottom-left capsule that adapts to narrow widths, and align the preview toolbar in a three-group row across detached windows. Freeze preview and editor rendering during sidebar animation and divider dragging, and repaint selection overlays and marquee paths locally.
- **feat**: Upgrade Diff with numbered change badges, a floating right-edge navigator, and pending/batch accept; diff PDF supports forward source navigation and click-to-source while keeping its viewport and refreshing empty states; successful diffs now show an unread dot instead of a toast.
- **feat**: Add a bookmarks sidebar page, a multipage bibliography manager with inline citation editing, a redesigned Add / Remove Packages dialog, Typst root document support with a help page, bold search hits, and a file-path action in the tab context menu.
- **feat**: Let AI annotations attach images and reference them in prompts, count only unsent annotations in the header status, and yield popup search and preview shortcuts to the input method while composing.
- **fix**: Center reverse sync scrolling horizontally so line starts are not clipped, center whole-line highlight jumps by range, stop read-only refreshes and snapshots from triggering foreign repository hooks, and cut PhiTeX live build hot-path overhead; restore native CSD shadows and rounded borders and add Windows fractional scaling compensation and UI scale multipliers.

---

## v93 — 2026-12-17

### 主要改进

- **帮助迁出右栏，改为独立的资料窗口**：帮助此前和 PDF 预览并列在右栏分段控件里，但它并不描述当前文档，和「当前文档的投影」不是同级视图，放在一起既让三档分段控件多出一档非文档页，也让帮助被「有没有打开 LaTeX 文档」这条闸门卡住。现在按 F1 打开独立的单例窗口，导航、搜索、JS 提示都在窗口自己的标题栏里；关窗只隐藏，浏览位置、搜索词与窗口尺寸都留着，再按 F1 回到原处。右栏因此收敛为单一内容：只有 PDF 预览（PDF / 片段 / Diff 三档不变）。

- **命令面板可搜帮助手册**：命令面板的搜索框同时检索手册页，新增「帮助页面」分组，回车直接跳到对应页面；查询与某页标题整体对齐时该页置顶，避免搜 `\tabular` 先给出同一章里的相邻符号。索引仍按需懒加载，从不搜帮助的会话不产生磁盘开销。

- **Shift+F1 速查光标处的命令**：光标停在控制词或 `\begin{...}` 环境里按 Shift+F1，编辑器内就地弹出该命令的手册条目（命令名作标题，章节只在与之不同的时候显示），可一键跳到完整页面（定位到确切那一页，而非模糊命中的第一条）。光标处没有命令、或手册里查不到时给出提示；弹出层随编辑与滚动自动收起，焦点回到编辑器。

- **输入法组字期间不再抢键**：智能引号、自动上下标、括号自动配对、多光标逐点插入、`\begin`/`\end` 名字同步、补全的 Tab 接受与 typst 的 Ctrl+Space 都挂在按键捕获相位，早于编辑器把键交给输入法，于是中文/日文用户组字时敲 `"` 会被换成 ``` `` ```、敲 `(` 只出半角 `()`、拼音字母被插进每一个光标。现在这些规则在检测到输入法正在组字时一律让路（含 Backspace / Enter / Tab / Esc / 方向键这些被输入法用于删改、选词、翻页的键，裸 Esc 不再顺手清掉多光标），Ctrl/Alt 组合仍归编辑器所以组字中照样能保存与撤销；组字状态提升到文档级，typst、bibtex 文档同样受保护；输入法漏发结束信号时的残留也会自行校正。**已知限制**：多光标已经激活时**新起**的组字仍进不了输入法（要改成语法层镜像提交文本，属后续重构）；中文输入法「英文标点」开关下直接提交的符号没有组字过程，无从判定。

- **注释与 verbatim 里不再弹命令补全**：`\begin{verbatim}`、`\verb`、`\url`、`lstlisting`、`minted`、`\begin{comment}` 以及行内 `%` 注释里的 `\foo` 只是原文，之前补全窗照样弹，接受后把 `\section{•}` 写进注释或原文。现在激活与手动 Ctrl+Space 都查这层上下文，弹窗存活期间把光标挪进注释也会自动收起。判据与括号自动配对用的是同一套（`%` 按文本判、其余问 `code-context`），数学区与正文的补全不受影响。

- **撤销回原文就不再算「未保存」**：标题栏的 `*` 之前完全跟着 `Gtk.TextBuffer` 的 modified 走，而它的判定是「当前撤销栈位置是否等于 `set_modified(False)` 那刻记录的栈位」——保存之后应用还会给正文施加构建诊断、代码折叠、搜索高亮、批注与拼写波浪线这些标签改动，打字又被合并成一个 500 ms 的用户动作组，栈位一旦错开，Ctrl+Z 回到与磁盘一字不差的正文，`*` 仍然挂着：关标签、退出、关闭全部照旧弹「未保存的更改」，AutoSave 还持续给这份没改动的内容写崩溃恢复副本。gtksourceview 5 拿不到撤销栈深度（`GtkSource.UndoManager` 没导出到 GI，Buffer 只有 can-undo / can-redo），没法按「距保存点几步」纠正，于是改为按内容判定：文档在成功写盘 / 读盘时记下缓冲区全文作为保存点基线，在撤销重做收尾与打字停顿时比对（先按字符数 O(1) 预筛，打字热路径不取全文），一致才清 modified——顶栏、文档切换器、关闭与退出确认、保存-即-构建、git 侧栏都只读这一个标志，全线自动跟随。标签页同时第一次有了未保存标记（`Adw.TabPage` 的 indicator 圆点，固定标签居中显示）。未命名文档没有磁盘对照物，编辑后保持脏直到首次保存；文件被外部删除、外部改动后选「保留当前版本」、恢复副本写入、换行符目标改变这几种「缓冲区与磁盘本就不一致」的情形作废基线，不会被误判成已保存——反过来，同一个栈位判定也敢在这些情况下自行把标志清掉（撤销只要回到它记录的栈位就认为干净），所以判定是双向的：相等才清脏，无从证明就补脏。

- **「上/下方添加光标」改到 Alt+Shift+↑/↓，把 Ctrl+Shift+↑/↓ 还给段落选择**：Ctrl+Shift+↑/↓ 是 GtkTextView 内建的「按段落扩展选区」（GTK 在注册 Ctrl+↑/↓ 段落移动时连带注册了 Shift 扩展版），多光标占着它，键盘用户就没法整段选取正文；同时按键处理器里还硬编码过一份 Ctrl+Alt+↑/↓ 的同功能分支——它不出现在快捷键设置页、快捷键窗口和冲突检测里，改绑也关不掉。现在添加光标的默认键是 Alt+Shift+↑/↓（箭头键里唯一未被桌面与编辑器占用的组合，代价是 GtkSourceView 的 Alt+Shift+↑/↓ 滚动视口被让出），Ctrl+Shift+↑/↓ 恢复原生段落扩展选择，硬编码分支删除；老配置里仍等于两代旧默认（Ctrl+Alt、Ctrl+Shift）的键位自动迁到新默认，用户自定义的键位保留。快捷键窗口与偏好设置同步显示新键，并补上「按键处理器主张的组合键必须在键位地图上可见」的门禁测试。

- **保存不再可能写坏文件，混合换行符不再整篇改写**：文档保存此前是就地截断覆盖（`open(filename, 'wb')`），磁盘满、配额耗尽或断电落在写入中途，`.tex` 就只剩半份甚至空文件；现在改走「同目录临时文件 + fsync + 原子改名」，并保留目标文件原有的权限位与属组（项目级搜索替换与文献管理对话框此前用 `mkstemp` 直接换掉文件，会把用户的 `.tex`/`.bib` 静默降成 0600，一并修掉）。内容一字未改的 Ctrl+S 直接跳过落盘，不再换 inode、不再刷新 mtime 去点燃 `latexmk -pvc` 这类外部轮询。换行符判定从「文件里出现过一处 CRLF 就算 CRLF 文件」改为按终止符**多数表决**（平票 LF > CRLF > CR）：2003 行里混进 1 行 Windows 换行的文件不再被整篇改写成 CRLF——git 管理的工程里那就是整篇 diff 加 blame 全线漂移，现在只动那一行。同时把它摊开给用户看：文档属性的「行尾格式」显示磁盘上的实际构成（`2002 LF, 1 CRLF`），命令面板新增两条显式转换（统一为 LF / CRLF）。

- **构建配置里选到项目外的路径不再被悄悄清空**：根文档与输出目录的文件选择器允许选任意位置，但存进 `build.json` 的路径必须留在项目内（这条限制让相对路径保持可移植，同时挡掉目录穿越与逃逸链接）。此前项目外的绝对路径在保存时被归一化成「未设置」——也就是「跟随全局偏好」——对话框照常关闭，用户只看到自己刚选的路径没生效，看不到任何原因。现在保存前就地校验：非法路径在对应输入行下方以红字持续报错（改动字段即清除），对话框保持打开不关闭，文件选择器选完当场就能看到提示，不必等到点保存才知情；根文档还必须是 `.tex` 文件。合法路径照旧归一为项目内相对路径保存。

- **启动崩溃恢复不再弹窗打断**：上次崩溃留下的未保存副本此前会在启动时直接弹出模态框，询问是否恢复——用户还没看清应用状态就得先做决定。现在改为窗口内的非模态恢复入口：副本归到哪个文档，就常驻显示在那个文档的状态栏（与「外部磁盘变更」同一范式）；没有对应文档的在欢迎页列出，主菜单另有永远可达的兜底项；点开入口才出现「恢复 / 丢弃」的决策对话框。用户做出选择之前，恢复副本与清单条目一律保留，正常退出也不清理，下次启动继续提供入口——恢复数据不会因为一次没弹出的窗而丢掉。

- **全窗口 PDF 预览演示层**：预览可以弹出为覆盖整个窗口的演示层（进入时预览面板从右栏重挂到窗口级 overlay，退出时挂回），缩放四件套悬浮到内容区右下角，进出用截图交叉淡变过渡；独立窗口的系统全屏与「弹出 / 全屏 / 演示」三种互斥布局跨会话保留。窄窗下预览折叠为全宽抽屉时，工具栏行首补上返回按钮。

- **页码指示器跟着滚动实时更新**：滚动时 `position_changed` 每帧触发，原来走纯 debounce——滚动全程一次都不刷新，停手后才跳到最终页，观感像失灵。现在按 100ms 节流：首次事件立即刷新、滚动中跟随、停下补一次尾刷新；页码总数文本没变时不再重设，避免触发工具栏窄宽重排。同时 PDF 单击选中元素改为可选偏好（默认开启），页面底色与描边改用与纹理同一映射绘制（深色主题不再发灰），并修掉零页文档与多矩形文本搜索结果的处理。

- **搜索与替换更可控**：在选区中搜索改用 TextMark 保存边界，选区被编辑后作用域不再失效，并新增自动策略设置；正则非法时在对话框内提示；项目替换支持撤销（写回前校验所有目标仍是本次替换写入的内容）并说明扫描范围；替换文本的反向引用与部分失败也会报告。

- **片段库**：新增 Tabstop 会话与 `SELECTED_TEXT` 选区占位符（展开时用当前选区替换）；支持多格式导入、导出可分享 JSON、导入前干跑预览快捷键冲突；片段库支持搜索，状态栏显示 Tab Stop n/m 进度；占位序号超长或非 ASCII 时拒绝并兜底 JSON 解析异常。

- **快捷键更统一**：F8/F9/F12 按 GNOME 约定重排（F9 左侧栏、F8 次级菜单）；跳转行 Ctrl+L 提升为可配置键并新增 `pdf_goto_page`；快捷键窗口与冲突检测统一按键位查询动作、补全与片段的归属，多光标上/下键位进入同一份表，冲突重分配只移除被占用的别名。

- **Diff 支持 latexdiff**：非 PhiTeX 文档改用 latexdiff 排版 diff；Diff 总开关独立于 AI 总开关，基线可来自 Git 提交或手动快照，并贯通预览档位、动作与快捷键。

- **AI 批注更可靠**：预设改用稳定 ID 引用，重命名或删除后新建同名项不再串项；直发前必须选择仍可用的任务，否则提示并中止；侧栏新增工具箱（撤销删除、重发上次、查看上次 prompt）；批注随文档状态持久化并按内容锚点重锚；编号在工作区内单调递增不回收；区分待发送与历史并提供 Toast 撤销。

- **AI 提交信息与可信位置**：Git 侧栏 AI 按钮改为 SplitButton，一次生成提交信息并回填输入框；上下文附带未跟踪文件内容（单文件与总量各有字节上限，二进制与符号链接只给元数据），副作用推迟到确认后，生成过程可取消。可信项目位置支持精确与递归匹配，并按操作分离授权（AI 修复 / 批注发送 / Git 写操作各自独立）。

- **构建日志成为底部面板**：从弹窗重构为常驻底部面板，自动弹出改为按构建路径的独立四档阈值；解析 Biber 日志并单独呈现阶段；AI 修复按构建根文档组装上下文。

- **打开与文档生命周期**：打开失败时说明原因并给出重试或复制路径入口；外部修改与「替换解码后保存」需要用户确认；打开文件夹能识别 Typst 与嵌套主文档；退出保存改为串行队列，MRU 切换与 F7 View PDF 重排。

- **界面细节**：主菜单重排（Close/Quit 前移到文档操作组，模板与打印收进 Document 子菜单）；最近文档支持右键菜单；用户词典与搜索历史支持搜索并改用分组卡片列表；插入图片按真实格式落盘并避免覆盖；新增脏标记与对错状态图标；智能引号按前置反斜杠奇偶识别转义，`\begin`/`\end` 同步配对。

- **书签与折叠**：书签按内容锚点跨重载持久化；sticky 标题条点击跳转对应章节；新增 `reveal_line` / `reveal_cursor` 定位漏斗，折叠区内跳转先展开目标行。

- **首次启动与语言**：首次引导改分页式，Flatpak 下兼作安装与排障入口；首次启动按屏幕推导窗口尺寸；界面语言默认跟随系统并一次性迁移旧的 `'en'`；LaTeX 与终端安装指引按宿主系统生成。

- **同步与稳定性**：前向同步改走 PhiTeX origins，synctex 降级为兜底；Typst LSP 消息投递到主线程并处理进程退出；ptyxis 打开终端时新建窗口以应用工作目录；异常线程不再弹窗，畸形日志或配置不再中断处理。

- **项目导出**：导出前提示未保存文档与缺失依赖，缺失依赖记入 `MANIFEST.json` 但不打包。

### Improvements

- **fix**: **Saving can no longer damage the file, and a mixed-line-ending file is no longer rewritten wholesale.** A save used to be an in-place truncating `open(filename, 'wb')`, so ENOSPC, a full quota or a power cut mid-write left the `.tex` half-written or empty. The write now goes through a temp file in the same directory with fsync and an atomic rename, and keeps the destination's permission bits and group (project search & replace and the bibliography dialog had been silently downgrading user `.tex`/`.bib` files to 0600, which is fixed here too). A Ctrl+S whose bytes are unchanged now skips the write entirely, so it no longer swaps the inode or bumps mtime to wake `latexmk -pvc` and friends. Line-ending detection takes a majority vote over the terminators (ties go LF > CRLF > CR) instead of "any CRLF seen means the whole file is CRLF", so one stray Windows line in a 2003-line file no longer rewrites all 2003 lines into a wall of diff and blame drift — and the file's actual composition is now visible: Document Properties reports `2002 LF, 1 CRLF`, and the command palette gained explicit "Change Line Endings to LF / to CRLF".

- **feat**: Help leaves the right sidebar for its own reference window. It used to sit next to the PDF preview in the sidebar's segmented control, but it does not describe the current document, so it is not the same class of view as the preview; keeping it there also added a non-document segment to a three-way switch and gated help behind "a LaTeX document is open". F1 now opens a singleton window that owns its navigation, search and JS notices in its own header bar. Closing it only hides it, so the page, the search term and the window geometry are still there when F1 brings it back. The right sidebar is consequently a single surface: the PDF preview only (the PDF / Snippet / Diff segments are unchanged).

- **feat**: The command palette searches the reference manual alongside commands. Pages appear under a "Help Pages" group and open on Enter; a page whose title matches the query as a whole is pinned to the top, so searching for `\tabular` no longer surfaces neighbouring symbols from the same chapter first. The index is still loaded lazily, so a session that never searches help pays nothing on disk.

- **feat**: **Smart typing no longer steals keys from an input method.** Smart quotes, automatic sub/superscripts, bracket pairing, per-caret insertion with multiple carets, `\begin`/`\end` name syncing, completion acceptance with Tab and the Typst Ctrl+Space trigger all listen at the capture phase, before the editor hands the key to the input method — so while composing, Chinese and Japanese users got ``` `` ``` instead of `"`, half-width `()` instead of the full-width bracket, and pinyin letters typed into every caret. Each of these rules now yields while the input method is composing, including Backspace, Enter, Tab, Escape and the plain arrow keys that the input method uses to edit, pick and page through candidates — a bare Escape no longer clears the extra carets mid-composition — while Ctrl/Alt shortcuts stay with the editor so saving and undo still work while composing. The composing state moved to the document level, so Typst and BibTeX documents are covered too, and a stale flag left by a missing end signal corrects itself. **Known limitation**: starting a *new* composition while multiple carets are already active still cannot reach the input method — that needs the committed text to be mirrored to the secondary carets instead of typed at capture, which is a separate change; symbols an engine commits directly (the "ASCII punctuation" switch) have no composition to detect.

- **feat**: No more command completion inside comments and verbatim text. A `\foo` typed in `\begin{verbatim}`, `\verb`, `\url`, `lstlisting`, `minted`, `\begin{comment}` or after an inline `%` is literal text, yet the popup used to appear and accepting it wrote `\section{•}` into the comment. Both automatic activation and the manual Ctrl+Space now check that context, and a popup that is still open when the caret moves into a comment closes itself. The check is the same one bracket pairing already uses (`%` detected textually, everything else through the `code-context` syntax class), so math and ordinary prose keep completing.

- **feat**: **Add cursor above/below moves to Alt+Shift+↑/↓ so Ctrl+Shift+↑/↓ selects paragraphs again.** Ctrl+Shift+↑/↓ is GtkTextView's built-in "extend selection by paragraph" (GTK registers the Shift-extending twin whenever it binds Ctrl+↑/↓ for paragraph movement); with the multi-cursor action sitting on it, keyboard users could not select a paragraph at all. The key handler also carried a second, hardcoded Ctrl+Alt+↑/↓ branch for the same action — absent from the Keyboard preferences page, the shortcuts window and conflict detection, so rebinding it did nothing and the hidden one kept firing. Adding a cursor now defaults to Alt+Shift+↑/↓, the only arrow chord no desktop shortcut and no editor primitive is holding (the trade is GtkSourceView's Alt+Shift+↑/↓ viewport scroll), Ctrl+Shift+↑/↓ falls back through to native paragraph selection, and the hardcoded branch is gone. Saved settings still equal to either previous default (Ctrl+Alt, then Ctrl+Shift) migrate to the new key; anything the user chose by hand is left alone. The shortcuts window and preferences page show the new chord, and a guard test now fails on any key a capture-phase handler claims without it appearing on the shortcut map.

- **feat**: **Shift+F1 peeks at the command under the cursor.** With the caret inside a control word or a `\begin{...}` environment, Shift+F1 opens the matching manual entry right in the editor (the command as the title, the section only when it differs), with a button that opens the full page at the exact page rather than the first fuzzy hit. A caret with no command, or a command the manual does not cover, reports that instead; the popover closes itself on edits and scrolling and hands focus back to the editor.

- **fix**: **Undoing back to saved text is no longer reported as unsaved.** The title bar `*` followed `Gtk.TextBuffer`'s modified flag, which really means "the undo position is not the position recorded when `set_modified(FALSE)` was called" — and the app keeps touching the buffer after a save with tags (build diagnostics, code folding, search highlights, AI annotations, spellcheck squiggles) while typing is coalesced into one 500 ms user-action group. Once the stack position drifts past the recorded one, Ctrl+Z back to text that is byte-identical to the file still shows `*`, still prompts on tab close / close-all / quit, and still makes AutoSave write crash-recovery copies of content nobody changed. gtksourceview 5 cannot correct this by counting steps: `GtkSource.UndoManager` is not exposed in the GI typelib and `GtkSource.Buffer` only answers can-undo / can-redo, so there is no stack depth to read. The save point is now defined by content instead: the document records the buffer text at every successful write and every load, and compares against it when an undo/redo settles and when typing pauses (a character-count check short-circuits the comparison, so the typing hot path never materialises the buffer). Clearing the flag is all the rest of the app needs, since the header bar, the document switcher, the close and quit prompts, save-before-build and the git sidebar all read that one flag — and the tab bar finally gets its own unsaved marker, an `Adw.TabPage` indicator dot that also shows on pinned tabs. An untitled document stays dirty after its first edit until the first real save, because there is nothing on disk to compare against, and the baseline is dropped whenever the buffer and the file genuinely disagree (file deleted on disk, "keep the current version" after an external change, a recovered AutoSave copy, a changed line-ending target). The same stack-position rule also misreports in the *other* direction — undoing back to the recorded position makes GTK clear the flag even when nothing proves the buffer matches the file — so the check is bidirectional: clear only when the content equals the baseline, and re-mark dirty when cleanliness cannot be established at all.

- **fix**: A path outside the project is no longer silently cleared in the build configuration. The file chooser lets you pick any root document or output directory, but the path stored in `build.json` has to stay inside the project — that restriction keeps the relative paths portable and blocks directory traversal and escaping symlinks. An absolute path outside the project used to be normalised into "not set", i.e. "follow the global default", and the dialog closed as if nothing was wrong, so the user only saw that the path they had just picked had no effect and never learned why. The paths are now validated before saving: an invalid one reports itself in red under its own input row (and clears as soon as the field is edited), the dialog stays open instead of closing, and the message appears right after the pick rather than only at save time; the root document also has to be a `.tex` file. Valid paths are still normalised to project-relative form and saved as before.

- **feat**: Crash recovery no longer interrupts startup with a modal dialog. Unsaved copies left behind by the previous crash used to trigger a modal question at startup, so the user had to decide before they had even seen the app. Recovery is now a non-modal entry inside the window: a copy that belongs to a document stays in that document's status bar (the same pattern as "changed on disk"), the rest are listed on the welcome page, and the main menu keeps a fallback that is always reachable; the restore/discard decision dialog only opens after the user asks for it. Until the user decides, the recovery copies and their manifest entries are all kept — a normal quit does not clean them up either, and the next start offers them again, so no recovery data is lost to a dialog that never appeared.

- **feat**: **A presentation layer for the PDF preview.** The preview can pop out over the whole window: the panel is re-parented from the sidebar into a window-level overlay and put back on exit, the zoom controls float in the bottom-right corner of the content area, and entering and leaving cross-fades through a screenshot. A detached window's system fullscreen and the three mutually exclusive layouts (popped out / fullscreen / presentation) persist across sessions, and a narrow window's full-width preview drawer gained a back button at the start of its toolbar row.

- **feat**: **The page indicator now follows the scroll in real time.** `position_changed` fires every frame while scrolling, and the label used a plain debounce — nothing refreshed during the scroll and the page only jumped once the user stopped, which read as broken. It is now throttled at 100 ms: the first event refreshes immediately, the label keeps up while scrolling and one trailing refresh lands the final page; the "of N" text is not reset when it has not changed, so it no longer triggers a toolbar reflow. Clicking the PDF to select an element became an optional preference (on by default), the page background and border are drawn through the same mapping as the texture (no more washed-out grey in dark themes), and zero-page documents and multi-rectangle text search results are handled.

- **fix**: **Search and replace give you more control.** Search in selection stores its bounds in TextMarks, so editing inside the selection no longer loses the scope, and a new automatic strategy setting picks it for you. An invalid regex reports itself inside the dialog. Project-wide replace can be undone (the write-back verifies every target still holds the text this run wrote) and states what it scanned; back-references in the replacement and partial failures are reported too.

- **feat**: **Snippet library.** Tabstop sessions and a `SELECTED_TEXT` placeholder replace the placeholder with the current selection on expansion. Snippets import from several formats, export to a shareable JSON, and an import dry run previews shortcut conflicts. The library is searchable, the status bar shows the Tab Stop n/m progress, and placeholder indices that are too long or non-ASCII are rejected with the JSON parsing exceptions caught.

- **feat**: **Keyboard shortcuts are more consistent.** F8/F9/F12 are rearranged to the GNOME convention (F9 left sidebar, F8 secondary menu); Go to Line moves to a configurable Ctrl+L and `pdf_goto_page` is new. The shortcuts window and conflict detection now resolve ownership of a chord through one table covering actions, completion and snippets, the add-cursor above/below chords live in that same table, and reassigning a conflicting chord only drops the aliases actually taken.

- **feat**: **Diff gains a latexdiff backend.** Documents that are not built by PhiTeX are diffed with latexdiff. The Diff master switch is independent of the AI switch — baselines can come from a Git commit or a manual snapshot — and is wired through the preview segments, actions and shortcuts.

- **feat**: **More reliable AI annotations.** Presets are referenced by a stable ID, so renaming one or creating a new preset with a deleted preset's name no longer cross-links them. Direct send requires a task that still exists, otherwise it reports and stops. A toolbox in the sidebar undoes a deletion, resends the last send and shows the last prompt. Annotations persist with the document and re-anchor by content, their numbering only ever increases within a workspace, and sent annotations are separated from pending ones with a Toast to undo.

- **feat**: **AI commit messages and trusted locations.** The Git sidebar's AI button is now a SplitButton that generates a commit message into the input box in one go. The context includes the contents of untracked files (with per-file and total byte limits; binaries and symlinks contribute metadata only), side effects wait for confirmation, and generation can be cancelled. Trusted project locations match exactly or recursively, and trust is granted per operation (AI fix, annotation sending and Git writes are separate).

- **feat**: **The build log is a bottom panel.** It moved from a dialog to a persistent bottom panel, and auto-open became four independent thresholds per build path. Biber log output is parsed and presented as its own stage, and AI fix assembles its context from the build's root document.

- **fix**: **Opening documents and their lifecycle.** A document that fails to open now says why and offers retry or copy-path, an external change and "save after decoding a replacement" ask for confirmation, opening a folder recognizes Typst and nested root documents, and quitting saves through a serial queue; MRU switching and F7 View PDF are rearranged.

- **feat**: **Interface details.** The main menu is rearranged (Close/Quit move into the document group, templates and printing into a Document submenu), recent documents gained a context menu, the personal dictionary and search history are searchable and use grouped card lists, inserted images are written with their real format and no longer overwrite, dirty-state and check/cross icons are new, and smart quotes honour backslash escapes while `\begin`/`\end` stay paired.

- **feat**: **Bookmarks and folding.** Bookmarks persist across reloads by content anchor, the sticky heading bar navigates to its section, and a `reveal_line` / `reveal_cursor` funnel expands folded regions before jumping into them.

- **feat**: **First start and language.** The first-run guide is paginated and doubles as the Flatpak install and troubleshooting entry; the first window sizes itself from the screen, the interface language follows the system by default (migrating the old `'en'`), and LaTeX and terminal install hints are generated for the host system.

- **fix**: **Sync and robustness.** Forward sync goes through PhiTeX origins with synctex as the fallback, Typst LSP messages are dispatched on the main thread and process exit is handled, ptyxis opens a new window so the working directory applies, and a failing thread no longer raises a dialog while malformed logs or configuration no longer interrupt processing.

- **feat**: **Project export.** Export warns about unsaved documents and missing dependencies; a missing dependency is recorded in `MANIFEST.json` but not packaged.

---

## v92 — 2026-12-06

### 主要改进

- **会话日志与诊断信息**：`stderr` 自动镜像到缓存目录（上次会话轮转为 `.1`，超过上限停止写文件，避免长期运行啃盘），未处理异常既进终端也进日志，写入失败再回退 `sys.__stderr__`；新增统一的诊断信息构建（平台、GTK / Adw / GtkSourceView 版本、会话类型、是否 Flatpak、locale），关于对话框的「故障排除」直接复用，纯文本标签便于贴进 issue 检索。
- **应用标识符改为 `org.cvfosammmm.NeoSetzer`**：app id 由 `org.cvfosammmm.Setzer` 改名，以解决与上游 Setzer 的**功能性冲突**——两者同装一台机器时会抢同一个 D-Bus 名字（点 NeoSetzer 图标弹出的会是上游 Setzer）、覆盖同一个图标文件、抢占 `.stzs` 会话文件的 MIME 归属。同步改动的还有 `.desktop` / metainfo / MIME / 图标文件名、Flatpak manifest id、macOS bundle identifier，以及 D-Bus 对象路径（`--new-document` 的远程激活依赖它与 app id 一致）。反向域名中的 `cvfosammmm` 保留——它指向上游作者，是 fork 溯源关系的一部分。
- **Debian 包名改为 `neosetzer`**：Debian 官方仓库里有上游 Setzer 的包（包名 `setzer`，由 Debian Science Maintainers 维护，stable/testing/unstable 均有），两者都提供 `/usr/bin/setzer`，同名会让 dpkg 报文件冲突而**装不上**。本包因此改用 `neosetzer` 作包名，并声明 `Conflicts: setzer` + `Replaces: setzer`，使 apt 装本包时能直接顶替上游那个。安装后的命令仍是 `setzer`，资产文件名与 Python 模块名也不变。本 fork 不上架 Flathub / Debian 官方仓库，用户从 GitHub Release 下载 .deb 手动安装。
- **用户目录迁移**（**破坏性变更**）：配置目录由 `~/.config/setzer/` 改为 `~/.config/neosetzer/`，用户数据目录随 app id 由 `~/.local/share/org.cvfosammmm.Setzer/` 改为 `~/.local/share/org.cvfosammmm.NeoSetzer/`。首次启动时自动迁移设置、工作区状态、自动保存副本、用户代码片段、自定义配色方案、用户拼写词典与自定义 LaTeX 源模板。迁移采用**复制而非移动**，旧目录保留为备份，用户确认无误后可自行删除；新目录已存在时不合并，避免覆盖用户数据。
- **应用内检查更新**：启动时后台检查 GitHub Releases（最多每 24 小时一次，失败后 1 小时重试），发现新版本时把菜单入口标为「Update Available」，并弹一次带按钮的 toast；点击入口打开独立更新页面，展示检查中、有新版、已是最新或失败状态，可跳转 Release 页面或跳过该版本。应用内不下载安装包。
- **Diff 文档变更审阅**：原「AI Diff」改为通用的 Diff 视图，将比较基线、比较结果和当前视图分离。支持 AI 任务前快照、Git 提交和手动基线；Git 仓库中默认与上次提交比较，基线固定为具体 commit SHA，空状态提供比较、刷新和设置基线入口。相关动作接入命令面板，Diff 档默认快捷键为 F9；原 `ai_diff_display` 设置迁移为 `diff_view_enabled`。
- **提交后自动跟随**：检测到提交后，Git 基线自动前移到新的提交并重新计算，无需手动刷新。未跟踪文件会明确提示整篇显示为新增；私有 Git 快照排除 `.neosetzer/` 和 `.phitex/`，不再把基线快照嵌套进比较或弄脏用户仓库。
- **逐块接受 / 撤销**：每处改动可单独接受或撤销。接受只收起高亮、导航和计数，不修改文档；内容再次变化时会重新出现。撤销才写回旧文本，主文件中的整块替换可通过 Ctrl+Z 还原，并经过唯一匹配、可编辑和文件范围检查。`\input` / `\include` 子文件也支持撤销；未打开的子文件直接写盘前会再次核对内容，并明确提示该操作无法用编辑器撤销。
- **审阅状态跨重启保留**：基线与已接受块的内容指纹随文档状态保存；基线失效后仍尽可能保留接受记录。Diff 结果在未查看时通过档位未读角标提示，同一结果重复送达不会反复点亮。
- **反馈收敛**：构建期间停留在 Diff 档不会被踢回 PDF，只显示正在更新；切走档位即保留结果与基线，不再提供「关闭 Diff」按钮。移除按作者筛选、归属色带和归属徽章，工具栏只显示改动数；toast 仅在检测到 agent 写入时出现，并不再闪烁与增量高亮竞争的矩形。
- **可用条件与修复**：Diff 档仅在 PhiTeX `session compare` 可用时启用，不提供已移除的文本降级路径。修复了未保存内容导致基线凭空包含改动、全部撤销后的空状态语义、无操作时刷新反馈以及快照引用失效等问题。
- **最近文档跨重启保留**：欢迎页的最近文档列表随 `workspace.json` 持久化，退出重启后原样回来（含置顶项与各自的时间戳）。修复了三处会把它清空的路径：`on_startup='empty'`（空白工作区启动）整段跳过恢复，导致历史既显示不出来、又在下一次保存时被空列表覆盖；单个文档恢复失败会中断后续的历史载入；进程还没读回历史就保存时，拿内存里的空列表覆盖了磁盘上的旧记录。置顶集合同时按最近列表收敛，已消失的文件名不再永久滞留。
- **欢迎页可收起最近文档**：标题行右侧新增展开/收起开关（上/下箭头，带 tooltip 与无障碍名称），收起后列表、空状态与「Clear All」一并隐藏，标题行保留以便再展开；状态记在 `preferences.show_recent_documents`，跨重启生效。隐藏只影响展示，历史照常采集，重新展开即全部回来。
- **预览工具栏精简**：主题重着色（Match theme colors）与「在外部 PDF 查看器中打开」两个低频按钮移出 PDF 预览工具栏，改为预览区右键菜单项（原 Invert Colors 一并更名为 Match theme colors）；工具栏只保留缩放、放大镜、区域选择、弹出窗口等常用操作。
- **预览右键菜单语义修正**：Copy 现在复制当前文字选区，没有选区时置灰，与 Ctrl+C 一致；原先实际渲染整页的 Copy Image / Save Image As… 更名为 Copy Page as Image / Save Page as Image…，明确页级语义；AI 批注两项在没有文字/块/区域选区时置灰，不再点后才提示先选择内容。
- **构建停止与进程收尾**：停止按钮、新构建取代旧构建、关闭文档三条路径都会收掉整个进程组（latexmk 会派生 pdflatex），不再留下继续往项目目录写中间文件的孤儿进程；新构建启动前会等待上一轮正在终止的进程退出，避免新旧 TeX 同时写同一批文件。顺带修掉停止信号被 job 重新入队后空转至 100% CPU 的循环。
- **构建阶段进度**：每个 job 开始前把阶段事件派发回主线程，job 名与序号在派发时绑定（而非闭包延迟取值），多遍 LaTeX / BibTeX 串行构建时界面能正确显示当前阶段。
- **预览误判修复**：构建产物首次加载失败时做一次性重试，避免「我加载过的版本」停在上一版、把自家刚写完的 PDF 判成外部修改而多余重载；新增 `NEOSETZER_PDF_MONITOR_DEBUG=1` 把目录监控事件、已接受签名与构建状态打到 stderr，用于区分误报与漏报。
- **Flatpak 发布**：新增单文件 `.flatpak` bundle（仅 x86_64），随 GitHub Release 分发，不上架 Flathub。为让沙盒内外行为与 `.deb` 版一致，统一了宿主侧工具的探测与启动（Typst、Tinymist、PhiTeX、Git 走 `flatpak-spawn --host`，沙盒内可见的 latexmk / pdflatex 直接执行），`Gio.AppInfo` 换成走 portal 的 `Gtk.UriLauncher`（外部 PDF 查看器、打开文件夹、打开链接共六处），并为侧栏内嵌 AI 终端补上 `vte` 模块与 `--talk-name=org.freedesktop.Flatpak` 权限。**TeX 不在包里**：用户需自行安装 `org.freedesktop.Sdk.Extension.texlive//25.08`（3–4 GB），首选项里的提示命令已带分支号，并与 manifest 由测试钉死。拼写检查随包提供（hunspell + enchant + pyenchant + 10 种词典）；WebKit 不在运行时里，Typst 预览改为在预览区提供「Open preview in browser」，把 Tinymist 的本地预览页交给系统浏览器（实时刷新与点击跳源码保留），并顺带推荐专用 Typst 编辑器 Typesetter。

- **Flatpak 解释器提示**：装好 Flatpak 后第一次构建，弹窗原本教用户 `apt install texlive-latex-base` / `dnf` / `pacman` —— 沙盒里没有这些包管理器。现按环境分支：Flatpak 下直接给出 `flatpak install org.freedesktop.Sdk.Extension.texlive//25.08`，并说明装完要重启（扩展是 no-autodownload，运行中装的不会挂载）。沙盒判据统一成 `sandbox.is_flatpak()`，不再依赖可选的 Xdp typelib。
- **Flatpak 下的宿主工具探测**：`flatpak-spawn --host` 会把沙盒的 `PATH`（`/app/bin:…`）原样带给宿主，于是装在 `~/.local/bin`（`cargo install` 的默认落点）或 `/usr/local/bin` 的 phitex / typst / tinymist 被判成「未安装」。改为经宿主登录 shell 取真实 PATH，失败再退回 `which`。

### Improvements

- **feat**: `stderr` is mirrored into the cache directory (the previous session is rotated to `.1`, and writing stops past a size cap so a long-running session cannot eat the disk); unhandled exceptions now reach both the terminal and the log, falling back to `sys.__stderr__` if the log write fails. One diagnostics builder collects platform, GTK / Adw / GtkSourceView versions, session type, Flatpak state and locale as plain-text labels for issue reports, and the About dialog's troubleshooting section reuses it.
- **feat**: The application id becomes `org.cvfosammmm.NeoSetzer` (was `org.cvfosammmm.Setzer`). This resolves a real conflict with upstream Setzer, which claims the same id: both installed on one machine would fight over the same D-Bus name (clicking the NeoSetzer icon would raise upstream Setzer), overwrite the same icon file, and fight over the `.stzs` session MIME type. The desktop entry, metainfo, MIME definition, icon filenames, Flatpak manifest id, macOS bundle identifier and the D-Bus object path all follow the rename; the last one matters because `--new-document` remote activation depends on it matching the application id. The `cvfosammmm` reverse-domain part is kept: it identifies the upstream author and is part of the fork's attribution chain.
- **feat**: The Debian package is renamed to `neosetzer`. The Debian repositories already carry upstream Setzer's package (named `setzer`, maintained by the Debian Science Maintainers, available in stable/testing/unstable); both packages ship the same `/usr/bin/setzer`, so the same name makes dpkg fail with a file conflict and the package **cannot be installed**. This package therefore uses `neosetzer` and declares `Conflicts: setzer` together with `Replaces: setzer`, so apt can replace the upstream package directly. The installed command stays `setzer`, and neither the asset filenames nor the Python module name change. This fork is not published on Flathub or the Debian repositories; users install the .deb downloaded from GitHub Releases.
- **feat**: User directories migrate (**breaking change**). The configuration directory moves from `~/.config/setzer/` to `~/.config/neosetzer/`, and the user data directory follows the application id from `~/.local/share/org.cvfosammmm.Setzer/` to `~/.local/share/org.cvfosammmm.NeoSetzer/`. On first start the settings, workspace state, autosave copies, user snippets, custom colour schemes, user spell-checking dictionary and custom LaTeX source templates are migrated automatically. Migration **copies rather than moves**, so the old directories remain as backups the user can delete once they are satisfied; nothing is merged when the new directory already exists, so user data is never overwritten. 
- **feat**: In-app update checks query GitHub Releases at startup (at most once per 24 hours, retrying after an hour on failure). A new release turns the menu entry into "Update Available" and shows a one-time toast with a button; the entry opens a dedicated update page with checking, update-available, up-to-date and failure states, and can open the Release page or skip that version. Installation packages are never downloaded inside the app.
- **feat**: The former "AI Diff" is now a general **Diff** review view with separate baseline, result and view state. Baselines can be a pre-AI-task snapshot, a Git commit or a manual snapshot; repositories default to the last commit, pinned by a concrete SHA. The empty state offers comparison, refresh and baseline actions, commands are available in the command palette, and the Diff segment defaults to F9. `ai_diff_display` migrates to `diff_view_enabled`.
- **feat**: The Git baseline advances and recomputes automatically after a commit. Untracked files explain why the whole document appears as added, and private Git snapshots exclude `.neosetzer/` and `.phitex/` so baseline data is neither nested into comparisons nor left as user-visible repository pollution.
- **feat**: **Per-block Accept / Revert.** Accept hides a block from highlights, navigation and counts without changing the document, and the block reappears if its content changes. Revert writes the old text back; main-file replacements are one undoable step guarded by unique-match, editable and file-scope checks. `\input` / `\include` sub-files are supported too: unopened files are re-checked before a direct disk write, and the UI warns that this path cannot be undone from the editor.
- **feat**: Baselines and accepted-block fingerprints persist across restarts, with accepted records retained where possible after a baseline becomes invalid. An unread dot appears on the Diff segment only for results the user has not viewed.
- **refactor**: Builds no longer bounce the user out of Diff, and leaving the segment preserves the result and baseline instead of requiring a separate Close action. Author filters, owner ribbons and badges are removed in favour of a simple change count; toasts are limited to detected agent writes, and competing synctex rectangle flashes are gone.
- **fix**: Diff is enabled only when PhiTeX `session compare` is available; the removed text-fallback path is not offered. Also fixes dirty-buffer baselines containing phantom changes, the empty state after reverting every edit, silent Refresh with nothing to do, and invalid persisted snapshot references.
- **refactor**: The PDF preview toolbar is trimmed. Theme recoloring ("Match theme colors", renamed from "Invert Colors") and "Open in external PDF viewer" move from the toolbar into the preview context menu, leaving zoom, magnifier, area selection and the detach button in the toolbar.
- **fix**: Stopping a build — whether through the stop button, a newer build taking over, or closing the document — now tears down the whole process group (latexmk spawns pdflatex), so no orphan keeps writing intermediate files into the project. A new build waits for the previous one to finish terminating, so two TeX runs never write the same files at once. The stop signal also no longer spins at 100% CPU when a builder re-queues its job.
- **feat**: Each job dispatches its phase to the main thread before running, with the job name and index bound at dispatch time, so multi-pass LaTeX / BibTeX builds show the correct stage.
- **fix**: A build artifact whose first load fails is retried once, so the "version I already loaded" marker no longer stays on the previous file and makes the editor treat a freshly built PDF as an external change. `NEOSETZER_PDF_MONITOR_DEBUG=1` dumps directory-monitor events, accepted signatures and build state to stderr to tell false positives from missed updates.
- **feat**: Recent documents in the start page persist across restarts. The list lives in `workspace.json` together with pinned entries and their timestamps. Three paths that used to wipe it are fixed: `on_startup='empty'` (start with a blank workspace) skipped the restore entirely, so the history was neither shown nor kept -- the next save overwrote it with an empty list; a single failing document restore aborted the history load that came after it; and a save issued before the history had been read back overwrote the on-disk list with the empty in-memory one. Pinned names are also pruned against the restored list instead of lingering forever.
- **feat**: The Recent documents section can be collapsed from the start page. An expander toggle (pan-up / pan-down, with tooltip and accessible name) sits at the right of the heading; collapsing hides the list, the empty state and "Clear All" while the heading stays clickable to bring them back. The state is stored in `preferences.show_recent_documents` and survives restarts. Hiding only affects presentation -- history keeps being recorded and comes back when the section is expanded again.
- **feat**: **Flatpak releases.** A single-file `.flatpak` bundle (x86_64 only) ships with each GitHub Release; the fork is not published on Flathub. Host tools are detected and launched uniformly so the sandbox behaves like the `.deb` build (Typst, Tinymist, PhiTeX and Git run through `flatpak-spawn --host`, while sandboxed latexmk / pdflatex run directly); `Gio.AppInfo` is replaced by the portal-backed `Gtk.UriLauncher` on all six open-PDF / open-folder / open-link paths, and the embedded AI terminal gets a bundled `vte` module plus the `--talk-name=org.freedesktop.Flatpak` permission. **TeX is not bundled**: users install `org.freedesktop.Sdk.Extension.texlive//25.08` themselves (3-4 GB); the hint in Preferences now carries the branch number and a test pins it to the manifest. Spell checking ships in the bundle (hunspell + enchant + pyenchant with ten dictionaries). WebKit is absent from the runtime, so the Typst preview offers an "Open preview in browser" action that hands Tinymist's local preview page to the system browser (live refresh and click-to-source are preserved). The same message points users who write Typst seriously at Typesetter, a dedicated Typst editor.
- **fix**: In Flatpak the "LaTeX interpreter is missing" dialog suggested `apt install texlive-latex-base` / `dnf` / `pacman`, none of which exist inside the sandbox. It now prints `flatpak install org.freedesktop.Sdk.Extension.texlive//25.08` and asks for a restart (the extension is not auto-downloaded). Flatpak detection is unified on `sandbox.is_flatpak()` instead of the optional Xdp typelib.
- **fix**: Host tool discovery under Flatpak. `flatpak-spawn --host` forwards the sandbox `PATH` (`/app/bin:…`), so phitex / typst / tinymist installed in `~/.local/bin` (the default for `cargo install`) or `/usr/local/bin` were reported as missing. Detection now asks the host through a login shell and falls back to `which`.

## v91 — 2026-11-19

### 主要改进

- **PhiTeX viewer WS 三条数据通道**：PhiTeX 的 watch 除 CLI 外还带一个 viewer WebSocket（`session start` 输出里的 `viewer http://127.0.0.1:PORT/TOKEN/`），逐页内容 hash 与逐字形源码映射（origins）只在它上面——`status --json` 拿不到。零新依赖接入（libsoup 3 已在 GTK 栈里）：每轮 live 构建用 `session status` 的 viewer 字段对齐 URL（变了自动重连，退避 1s→2s→3s、最多 8 次，watch 死了等下一轮构建再踢起来），`settled` 后重拉页 hash 表，origins 按页按需（未做好的页回 `pending`，4ms→100ms 轮询、单页上限 10s；`origins` 事件按页作废缓存）。协议纯逻辑（endpoint 换算 / hash 比对 / base64 小端解码 / 最近字形 / 字节偏移→行号 / where 解析）全在 gi-free 的 `helpers/viewer_protocol.py`，传输薄壳在 `phitex_session/viewer_socket.py`。

- **页级渲染缓存**：纹理条目带页内容 hash 标签，增量构建换 PDF 版本时某页 hash 未变就续用旧纹理——62 页文档 agent 改一段话只重画那页。配对可靠性有硬保证：hash 表只在 `load_pdf` 换 Poppler 文档那一刻与 `pdf_version` 成对提交（`notify_page_hashes` 只寄存 pending），提交前核对 PDF mtime（收表后又被构建写过就作废，表落后一轮时宁可不猜）——于是"标签相等 ⇔ 页内容跨两代相同"恒成立；表不可用时判定退化为原来的"版本变即重渲"。

- **Ctrl+点击反查的 origins 快路径**：反查先走 viewer 的逐字形源码映射（每个字形自带源文件与 UTF-8 字节偏移，最近字形按 viewer 的代价公式 dx²+9·dy²+合成字形罚 400 线性扫），命中即精确到字符（列号走既有 pdf_line_offset 精修通道），且**不需要**等影子 synctex重建——origins 由 watch 从构建数据现做，"Sync data is being updated" 的拦截对它不适用。同步等待用嵌套 GLib 主上下文泵（实测首查 4ms、缓存命中 0ms）；未连接 / 页未做好 / 无命中字形 / diff 视图一律原样落回 synctex 子进程路径，exact 落点自动跳过专治 synctex 行号失真的修复链。

- **label 直查与裁图（右键菜单）**：`\ref{...}` 右键新增「在 PDF 中显示」（`session where`：watch 直接给出 label 标注对象的页码与盒——图/表/公式/章节都准，而 synctex 对 `\label` 只给周围段落盒）与「复制为 PNG」（`session png --label`：字形边界自动收边的裁剪图直接进剪贴板，可粘进幻灯片）。两项仅在 PhiTeX live 构建时出现。

- **修复快捷键捕获与项目构建配置两处必崩**：快捷键捕获对话框按下任意键即抛 `AttributeError`——`Gtk.KEY_Escape` 常量在 GTK4 不存在（应为 `Gdk.KEY_Escape`），Preferences → Keyboard Shortcuts 的改键功能整体失效；项目构建配置的「选择根文档 / 输出目录」把 `Adw.Dialog` 当 `Gtk.Window` 传给 `Gtk.FileDialog`，点击即抛 `TypeError`——改传 `self.main_window`，并给根文档选择补上 `.tex` 过滤器。

- **Git 侧栏列表可滚动**：Changes 档的改动文件列表与 Commits 档的历史列表此前被直接 append 进 `Gtk.Box`，文件/提交一多，整段内容超出侧栏就被裁掉且滚不动（窗口变矮时还会把 Commit 按钮顶出面板）。两者改套 `Gtk.ScrolledWindow`（`vexpand` + 垂直 `AUTOMATIC`）——列表短时仍是原本的 boxed-list 卡片高度（ListBox 设 `valign START`，避免 viewport 把它拉成一张通到面板底部的大卡片），长时在面板内滚动；滚动容器带 12px 圆角裁剪，滚动的行不会糊出卡片圆角；面板内容区底部留白由 24px 收到 12px，滚到底时卡片下沿到窗口底的距离与左右侧边距一致。

- **搜索/替换历史弹窗复用圆角卡片蒙版**：历史条目超过 460px 后滚动的列表改用与 Git 侧栏相同的「圆角卡片蒙版」（`set_overflow(HIDDEN)` + `.list-card-scroll`），整个滚动显示区落在 boxed-list 的 12px 圆角卡片内，滚动时行不再糊出圆角；两处列表共用同一个 CSS 类（原 `.git-list-scroll` 更名，避免类名把通用样式锁死在 Git 页）。

- **圆角卡片蒙版再覆盖三处名单列表**：参考文献管理器的条目列表、崩溃恢复对话框的文档列表、Add / Remove Packages 的可用 / 已安装包列表同样套上 `.list-card-scroll`，条目溢出时滚动内容裁进 boxed-list 卡片内。包列表原有的 18px 底部留白从 ListBox 移到滚动容器上——卡片必须铺满滚动区，四角才能与蒙版重合（否则底部会露出 18px 空档）。

- **桌面 Action「New Document」落地**：desktop 文件补 `GenericName`、`Comment`、`StartupNotify`、`SingleMainWindow` 与 `new-document` 桌面 Action。`--new-document` 必须经 `add_main_option` 注册进 GApplication（实测未注册选项会被 `run()` 以 "Unknown option" 拒绝、整个启动失败），主实例冷启动直接新建；应用已在运行时由二次进程在 `run()` 返回后经 `org.freedesktop.Application.ActivateAction` 转交主实例（`SEND_ENVIRONMENT` 不会同步主实例 `os.environ`，环境变量转发方案不可行，已实测排除）。desktop 文件同时改走 `i18n.merge_file`，Name/GenericName/Comment/Keywords 的 7 语言翻译合并进安装产物。

- **GNOME HIG 规范批次**：主窗口标题随活动文档同步到 WM（任务栏/alt-tab/读屏可见，悬浮 HeaderBar 不会自动同步）；头栏与面板工具栏按钮恢复键盘可达（删除按钮级 `set_can_focus(False)`，Tab 现在能进入头栏）；汉堡菜单收尾段重排为 HIG 标准的 Preferences → Keyboard Shortcuts → Help → About，新增 Help 项（行为与 F1 完全一致）；`About` → `About NeoSetzer`、`Save Document` → `Save`；项目查找替换弹窗自建 HeaderBar（单一关闭入口，Preview 降级 flat 图标）；include-latex-file 路径类型切换迁移 `Adw.ToggleGroup`；快捷键窗口补录 Print/书签/多光标/AI 等 13 个已注册却未列出的快捷键并统一 sentence case；`select_all` 死配置显式注册（此前改绑形同虚设）；快捷键冲突检测补上 F3/Ctrl+L/Ctrl+Y/Insert 等固定键——此前绑上去改了却不生效且无任何警告。

- **「非必要不打扰」落地**（docs/ui-guidelines.md 新增打扰阶梯：状态栏 > Banner > Toast > AlertDialog > 模态）：自动构建（任何引擎）的成功/失败 toast 一律静默——按钮区常驻 Success!/Failed(N)! 与行内波浪线已是完整反馈，成功仅在从已播报失败恢复时补一条，手动构建失败保留 toast；删除 6 处例行成功 toast（导出 PDF、导出工程包、创建示例项目、添加包建议、git init、保存构建日志——文件选择器关闭/面板切换/内容变化本身即确认）；打印失败从模态 AlertDialog 降为节流 toast；全局异常弹窗 30s 节流，后台线程异常风暴不再连环堆叠模态框；保存失败与字体钳制 toast 走 `helpers.toast` key 节流；通知性 AlertDialog 的泛化 OK 标签改动词短语，语言重启对话框默认响应改安全侧 Cancel，Reset all 补 destructive 外观，git 初始化/信任对话框补安全默认响应。

- **测试套件补全**：13 个已提交却从未注册进 meson 套件的测试文件（AI 批注、git 仓库、标签页集成等）全部入册；`test_git_repository.py` 从 pytest 风格类转为 `unittest.TestCase`（此前在 unittest 套件里是哑文件），18 个用例复活。套件现为 129 个 python 测试模块 + 2 个桌面元数据校验器。

- **metainfo 与静态检查**：补 release 84–90 七条（此前软件中心只显示到 83）并将全部日期零填充为 ISO 8601；新增 `<icon>` 与 `<categories>`（后者是 `appstreamcli --pedantic` 在有 `<icon>` 时的硬性要求）；`ruff check .` 全仓清零（含 `setzer.in` 既有的 cairo noqa 标注、死导入与死赋值）；删除偏好页 Gtk.CheckButton 时代的 6 个无调用者处理器；向导 Back 按钮降级 flat 图标。

- **并排 diff 改为标准窗口**：Git 并排 diff 从 `Adw.Dialog` 改为标准 `Adw.Window`，带真实标题栏、窗口标题/完整路径副标题与 Esc 关闭，模块级引用持有窗口避免提前回收；两栏复用编辑器的 GtkSource 配色与自动换行偏好，行号画进 view 左内缩的叠层（而非另起占位列造成竖线），按原始文件行号显示、换行续行画折行图标，滚动按视口顶对齐行双向同步，卡片顶部留白清零直顶标题栏。

- **独立预览窗口与界面收尾修复**：Detach Preview 后的窗口此前 reparent 时未断开旧父控件、且 map 后才补布局，结果是只露出卡片底色的空白窗口——现在 reparent 前先 `unparent()`，present 与 map 后强制重排，layout 缺失时重新初始化。Git 侧栏的「工作区干净 / 无历史」空状态换用与文档结构页同规格的 `Adw.StatusPage` 并垂直居中；Files 侧栏子条目的竖线树形指示符改为纯缩进，消除突兀的竖线。

- **无显示环境不再因量字体段错误**：偏好默认值设置时为量系统字体构造 `Gtk.TextView`，在 CI 等无显示环境直接 SIGSEGV（`Gtk.is_initialized()` 此时仍为真，挡不住）；改用 `Gdk.Display.get_default()` 判据，无显示时回退 `'monospace 11'`，并把批注锚点等待链的测试同步到新的判稳契约，CI 恢复全绿。

- **文档整理与规范沉淀**：新增 `docs/dev/gtk-pitfalls.md`（GTK4 / libadwaita 实测 API 坑位清单）与 `docs/dev/ui-verification.md`（Xvfb headless / 本机 niri 两套 UI 目检流程），AGENTS.md 索引同步扩展并新增协作纪律节；ui-guidelines 沉淀圆角取邻居、按钮键盘可达、图标来源、Banner/Toast 判据、编程式打开静默、丢弃式解包禁令、动画中枢与省略号约定，并修正 overlay 令牌名与实际 CSS 定义一致；CONTRIBUTING 补 dev 启动入口陷阱与测试守卫判据；po/README 补批量修改译文技术并补齐文件清单；RELEASE 补 promote-artifact workflow 说明；修复 packaging 两处锚点链接，macOS 打包补排队失败的重跑指引；删除过期的上游 issue 快照与各 AI 工具目录遗留的已完成计划/日志。

### Improvements

- **fix**: Shortcut capture no longer crashes on any keypress (`Gtk.KEY_Escape` → `Gdk.KEY_Escape`); Preferences → Keyboard Shortcuts rebinds work again.
- **fix**: Project build configuration's root-document / output-directory pickers pass the main window (not the `Adw.Dialog`) to `Gtk.FileDialog`, and root-document selection is filtered to `.tex` files.
- **fix**: The Git sidebar's changes and history lists now sit in vertically scrolling `Gtk.ScrolledWindow`s. They were appended straight into a `Gtk.Box`, so anything beyond the panel height was clipped with no way to scroll (a short window could also push the Commit button out of the panel). Short lists keep their natural boxed-list card height (`valign START`), long ones scroll inside the panel, and the scrollers clip to the 12 px card radius. The panel's bottom margin drops from 24 px to 12 px so a fully scrolled card sits as far from the window bottom as from its sides.
- **feat**: The search / replace history popover reuses the same rounded-card mask as the Git sidebar lists (`set_overflow(HIDDEN)` + `.list-card-scroll`), keeping its scrolling area inside the boxed-list card's 12 px radius. Both lists share one CSS class (the former `.git-list-scroll` was renamed so the generic style is no longer tied to the Git page).
- **feat**: The rounded-card mask now also covers the bibliography manager's entry list, the crash-recovery document list and both package lists in Add / Remove Packages. The package lists' 18 px bottom padding moved from the ListBox onto the scroller, so the card fills the scroll area and its corners line up with the mask.
- **feat**: Desktop Action "New Document" — the desktop file gains GenericName, Comment, StartupNotify, SingleMainWindow and a `new-document` action. `--new-document` is registered via `add_main_option` (unregistered options are rejected by `GApplication.run()`, verified); a cold start creates the document directly, and when the app is already running the second process forwards the app action over `org.freedesktop.Application.ActivateAction` (`SEND_ENVIRONMENT` does not propagate into the primary's `os.environ` — ruled out empirically). The desktop file is installed through `i18n.merge_file`, merging all seven translations of Name/GenericName/Comment/Keywords.
- **refactor**: GNOME HIG sweep — the window title now syncs with the active document; header-bar and panel toolbar buttons are keyboard-reachable again; the primary menu's end matter is Preferences → Keyboard Shortcuts → Help → About with a new Help item; the project search & replace dialog builds its own HeaderBar (single close entry, flat icon Preview); the include-latex-file path-type switcher moved to `Adw.ToggleGroup`; the shortcuts window lists 13 previously missing registered shortcuts in sentence case; the dead `select_all` setting is actually registered; shortcut conflict detection now also guards fixed keys (F3 / Ctrl+L / Ctrl+Y / Insert) that could silently shadow a rebind.
- **refactor**: "Don't interrupt unless necessary" (docs/ui-guidelines.md gains an interruption ladder) — build result toasts are silent for auto-builds on every engine (recovery from an announced failure still announces; manual build failures keep their toast); six routine success toasts removed (PDF export, project package export, example project, package suggestions, git init, build log save); printing failure demoted from a modal alert to a throttled toast; the global exception dialog is throttled (30 s) so background-thread exception storms no longer stack modals; save-failure and font-clamp toasts go through the keyed throttle; generic "OK" alert labels become verb phrases, the restart dialog defaults to Cancel, Reset gains the destructive appearance, and the git init / trust dialogs get safe default responses.
- **docs**: metainfo gains releases 84–90 with ISO 8601 dates, an `<icon>` tag and `<categories>` (the latter is required by `appstreamcli --pedantic` once an `<icon>` is present); `ruff check .` is clean repo-wide; six dead Gtk.CheckButton-era preference handlers removed; the wizard Back button is now a flat icon button.
- **test**: 13 previously committed but unregistered test files are now part of the meson suite (AI annotations, git repository, tab integration, …); `test_git_repository.py` was converted from pytest-style classes (silent no-ops under the unittest runner) to `unittest.TestCase`, reviving 18 cases. Suite now runs 129 python test modules + 2 desktop metadata validators.
- **i18n**: po synced across all seven languages; desktop entries now merge translations at install time.
- **feat**: Side-by-side Git diff opens in a standard `Adw.Window` with a real headerbar, window/path title and Esc-to-close, keeping a module-level reference so GTK does not collect it early. Both panes reuse the editor's GtkSource scheme and wrapping preference; line numbers are drawn into the view's own left margin instead of a separate placeholder column (which produced a stray vertical rule), use original file line numbers and show a fold icon on wrapped continuations, and the two scrollers stay synced by the line at the viewport top.
- **fix**: A detached preview window no longer opens blank — reparenting unparents the panel first, forces a relayout after present/map and rebuilds the page layout when it is missing. Git sidebar clean/history-empty states move to `Adw.StatusPage`, and Files sidebar child rows use plain indentation instead of vertical tree bars.
- **fix**: No-display environments no longer segfault while measuring the default font for preference defaults. `Gtk.is_initialized()` stays true without a display on GTK ≥ 4.14, so the guard now checks `Gdk.Display.get_default()` and falls back to `monospace 11`; the annotation-settle tests were updated to the new contract, restoring a green CI.
- **docs**: Add `docs/dev/gtk-pitfalls.md` (GTK4 / libadwaita API pitfalls) and `docs/dev/ui-verification.md` (Xvfb headless / local niri visual-verification flows); AGENTS.md gains index entries and a collaboration-discipline section. ui-guidelines absorbs recent conventions (neighbor-matched radii, keyboard reachability, icon sources, Banner-vs-Toast criteria, silent programmatic opens, no `_`-shadowing unpack, animation_prefs, `…` ellipsis) and aligns the overlay token names with the CSS definitions; CONTRIBUTING documents the dev launcher trap and the headless test guard; po/README gains bulk-edit techniques and completes its file listing; RELEASE.md documents the promote-artifact workflow; two packaging anchor links fixed and the macOS runner queuing failure gains a rerun guide; the stale upstream issue snapshot and leftover AI-tool plans/logs were removed.

---

## v90 — 2026-11-18

### 主要改进

- **内嵌 Agent 终端**：AI Agent 终端新增内嵌形态——基于 VTE 的终端卡片，圆角与边距与整体设计统一，显示状态持久化到设置，关闭应用时停止 Agent 会话子进程避免资源泄露。Debian 包新增推荐依赖 `gir1.2-vte-3.91`，文档补充 VTE 跨平台兼容策略，Windows 便携包注明内嵌终端不可用时的自动回退行为。独立 Agent 终端窗口同步改为单层标题栏：agent 名与会话状态写进 `Adw.WindowTitle`（标题/副标题），结束会话、新会话、收回侧栏三个按钮并入 HeaderBar 右侧，内容区不再单独占一行的迷你工具栏，收回侧栏时复原。

- **AI 编辑后的 PDF diff 显示（PhiTeX session compare）**：三个 AI 发送入口（批注 / Build Log Fix / 顶栏终端按钮，统一走 `workspace.snapshot_ai_baseline`）发送时快照正文到 `.neosetzer/ai-baseline/`；PhiTeX 增量构建成功后若正文相对快照有变，后台线程跑 `phitex session compare <快照> --json`——复用常驻 watch 的 JOB-diff 旁路构建（首跑 prime 后每轮代价≈一次编辑），latexdiff 标记排版 PDF 与每个 change 的页码/矩形（PhiTeX 字形 origins 直接给出）一次拿到。完成后弹一条 toast 通知「AI 已编辑此文档：N 处改动」（带「查看 Diff」动作按钮，5 秒窗口内合并 agent 的多轮结果；不用横幅是因为可重复查看的入口已经由档位持久表达，而 agent 逐轮迭代时横幅会反复把整块 PDF 往下推）；切换查看 diff 排版走预览工具栏分段控件新增的 diff 档——与结果同生命周期（有结果才出现，结果清掉即消失），按 name 而非索引定位以免增删档位后错位，help 面板那组同款控件一并改为 name 定位；diff 视图以覆盖方式加载 diff PDF，不碰构建状态与外部 PDF 监控，切走再切回结果仍在；零改动的 compare 结果（只动注释/空白）不亮档位也不通知；diff 构建自身编译失败（pdf 缺失）按失败处理——toast 报「AI diff 排版失败」，绝不出"截断的成功"；正式 PDF 上还会把 compare 的 file:line 反查成矩形闪一下（复用 ChangeHighlight 的 synctex 管线，上限 6 处、失败静默），不切视图也能看到改动落在哪；用户手改不再结束审阅轮——那会把 AI 改了十处、用户只修一处时其余九处的审阅一起收走。diff 是**持续视图**：始终比对「基线 → 当前正文」，人工修改也如实出现在里面（只看 diff 视图的人不会误以为 AI 的版本还是现状；曾试过「手改即冻结」，但停在 AI 旧版本上的 diff 比混合视图更误导）。手改只切换通知措辞（「自 AI 任务以来文档有变化：N 处改动」，与「AI 已编辑此文档」区分，不把用户的修改记到 AI 头上）。工具栏新增「结束 AI 审阅」按钮（与 diff 档同生命周期，含排版失败的结果也可手动清），这是除"新一轮 AI 发送"外唯一的显式退出；点击弹窗嵌入 diff 构建的排版裁剪图（`session png --compare --change N`，后台线程取图，失败自动让位）；因 bbox 是 diff PDF 的坐标（插入会推移正式 PDF 的页面），高亮画在 diff 视图而非正式 PDF——按 add 绿 / del 红 / change 琥珀 fill+stroke 持久高亮（复用预览 device 叠层管线，固定 alpha 不淡出），点击矩形弹窗显示前后文本。多处不连续的改动由工具栏**改动导航器**逐处走：diff 档专用「2/9」计数 + 上一处/下一处按钮，两端不循环（审阅有终点）；进入 diff 视图自动落到当前/第一处（布局未就绪时挂起到建好补跳），点击高亮会把计数器拨到对应处；导航器出现时工具栏收起放大镜 / 主题重着色 / 外部查看器 / detach 四个与逐处审阅无关的按钮腾位置（重着色还会涂掉 latexdiff 的红绿语义）。状态机用 Document 脏行（只记真实键入，磁盘重载/撤销不算）区分用户手改与 agent 磁盘编辑（只切换通知措辞，不影响 compare），agent 连续编辑期间每轮重载送来渐进 diff；同一正文不重复 compare，自动构建连跑只查一次。基线走双通道：文档在 git 仓库里时发"私有快照"提交（papilot 的做法——临时 index + write-tree + commit-tree，用户的 HEAD/staging 一概不碰，提交不可达只以 sha 存在），多文件全量 diff、\input/\include 子文件改动可见；不在仓库时回退主文件副本（子文件改动看不见的 OldCopy 边界保留）。compare 结果后处理配对移动段落：PhiTeX 的 diff 引擎没有移动检测，被挪走的文字会变成一红一绿两块——按 papilot 的规则（指纹相等，或 ≥20 字母数字且相似度 ≥0.85）把 del+add 配成 moved，diff 视图画蓝色、弹窗标「已移动」；需 phitex ≥ 1.0.3（`session compare` 子命令，启动时版本探测），旧版/其他引擎静默不做；偏好新增「以 Diff 预览显示 AI 编辑」开关。附 105 个单测（JSON 解析 / bbox→矩形坐标换算 / 门控状态机 / 分段档位模式切换 / 改动导航 / 接线守护）。

- **Git 面板改版：侧栏线性历史，提交与推送拆分为独立操作**：`GitRepository` 新增 `parse_log_history()`，refresh 时一次 `git log` 同时提供最近提交与历史，并新增 git remote 探测；写操作拆分为 `commit()`（add → commit）与 `push()`（无 upstream 时自动 `--set-upstream`，不再写死 origin），移除 commit_and_push。侧栏 Git 面板改 Gtk.Stack 双模式（仓库 / 未初始化）：Pull · Commit · Push 三按钮，历史列表沿用侧栏 boxed-list + ActionRow 范式；无仓库时提供快捷 `git init`（确认对话框含完整路径，自建仓库自动记为已信任，不再重复弹信任确认）；Push 仅在「有远程且领先或未建 upstream」时可点，Pull 仅在已有 upstream 时可点，tooltip 说明原因；错误分类先判缺远程，避免误报凭据问题；提交对话框只提交（顺带修掉原先误显示的 "Commit && Push" 双 &）。空状态统一 Adw.StatusPage，未初始化仓库占位改用新增的 xsi-git-symbolic 图标。

- **关闭「Enable AI agent」时各入口直接消失**：总开关关闭后，AI 入口不再置灰或点后弹提示，而是直接从界面消失，切换开关即时生效（无需重启）——顶栏「在终端中打开 Agent」按钮、侧栏 AI Agent 面板档位、Build Log 顶栏 Fix All 与行尾修复按钮、源码右键与 PDF 预览右键的批注/直发 section 全部隐藏；已弹出的独立 Agent 终端窗口自动收回；快捷键与命令面板动作静默失效；会话恢复的 show_ai_agent 一并压平，关闭时若正停在 AI 页则回落 Document Structure。新增 `ai_fix/availability.py::is_ai_agent_enabled` 作为唯一查询点（无 GTK 依赖，取不到 settings 时按启用处理）；Adw.Toggle 没有 set_visible，档位显隐用 ToggleGroup remove/add 实现，增删期间抑制 notify::active 回环并重对齐高亮。

- **PDF 点击定位改用字形视觉矩形，正文点击吸附源码段落**：synctex 对表格/显示数学的正向盒不可靠（行盒错位、末行记录混入后续段落/标题、数学内容无记录），edit 反查也常落邻块，点击框错位或无框。改为字形盒聚行，点击种子按「垂直间隙 ≤ 10pt 且水平重叠」连通扩展出视觉 band 作为块矩形（主线程预提取 glyph_rects 传入后台线程）；源块归属用 band 上方最近可靠锚行（edit 反查 + view 盒几何校验）按源码/页面顺序步进对应，失配交回反查行与空间降级兜底。普通正文点击在 band 不归属视觉块时吸附源码段落（连续非空/非注释/非边界/非无输出行），PDF 高亮该段字形行并集（反查失真行用匹配行垂直跨度夹逼补洞）；edit 失真落块内时用点击行几何扫描（±60 行 view 记录）找回真实文本行；锚行校验与几何扫描排除 `\label` 等无输出行——其 view 记录是全页 mega 盒，几何吻合会误认锚导致步进脱轨；空间降级对视觉块候选只认步进对应，失配不猜。附 22 个单测。

- **修复嵌套公式双向跳转与 PDF 选区高亮对齐**：边界行/无输出行（`\label`、`\nonumber` 等）重定向到块内最近内容行，符号命令行（`\vdots` 等）保留为合法目标；块矩形跳过 `\label` 行（其 synctex 记录是周围段落盒，会污染块矩形）；带编号数学环境并入 end 行全宽盒，公式编号区点击可吸附；显示数学环境水平放宽接受（同表格特例），降级搜索窗口 40 → 120 行；选区高亮按字形行墨迹轮廓收缩（只缩不扩），消除无降部字母时高亮条偏下约 2pt。附 38 个单测。

- **AI 批注弹窗等视图滚动/布局真正稳定后再弹，弹出后逐帧重锚**：跨文件跳转后批注弹窗位置错乱，根因是映射跳转刚 `select_range` + `scroll_cursor_to_center` 时视图可能未完成分配、滚动被 GTK 推迟到布局完成才生效并随后被夹紧，立即弹 popover 锚点错位。现在低优先级 idle 轮询「视图已分配、滚动值连续两帧不变、选区末尾已落入可见区（buffer 坐标比较，容差一行高）」三道门槛才弹，兜底时限 2s；分配尺寸另加连续两帧不变的稳定门槛（新激活视图先拿小分配再长到最终尺寸，仅查滚动值会提前弹）；popover 弹出后逐帧重算锚点最多 4 帧，修正残余布局位移；等待期间用户切换/关闭目标文档则静默放弃（批注不会落到别的文档），settle 基准随链传参隔离并行等待链，连续批注重用 popover 加代际序号防旧链覆盖。顺带修掉重锚的 `Gdk.FrameClock` after-paint 信号泄漏（处理器签名不符每帧抛 TypeError 且信号永不断开），改用 `add_tick_callback`（返回 False 自动注销）。

- **多文件工程同步与预览目标统一**：反查跳转先 `set_active_document` 切到目标标签页——`jump_to_synctex_position` 拿到的是预览所属文档（多文件工程里是 root），用户可能正停在子文件标签页，旧代码只挪光标不切页，表现为「点了没反应」；跨文件分支删掉 `(not root_is_set or is_root)` 恒 False 门控（显式 root 工程里子文件跳转整条被静默丢弃），synctex 已给出目标文件与行号，按文件是否存在决定即可。正向 Ctrl+点击准入改为 `get_preview_target_document()`，与 Actions.forward_sync 取同一目标（magic root 工程里子文件 can_sync 恒 False，原先误报「没有 PDF」）；预览目标统一解析 magic root，跳子文件后预览/同步/缩放/打印仍跟随 root，渲染器激活同步跟随；预览右键菜单敏感度改跟预览目标文档（跨文件跳转后 Copy / AI 批注 / 直发不再整片灰置）；PDF 添加批注改为先同步选中源码区间再走统一入口。附预览目标解析 16 例与批注 wiring 8 例、跳转 4 例单测。

- **PhiTeX 报错不再打断实时编译**：`phitex watch` 模式下编译报错只是用户输入的中间态（刚敲了半个 `\textbf{` 就是一次失败），但此前一次报错能让实时编译彻底停住，只能手动 F5 恢复。根因是构建状态的唯一出口没有异常保护——worker 抛异常、结果解析或它同步触发的 UI 渲染抛异常时，`_on_query_done` / `parse_result` 走不到末尾的收尾，`build_state` 永久停在 `building_in_progress`，之后每一轮自动编译都被判成「文档正忙」，重试 10 次后连同那次编辑一起丢弃。现在 worker 用 `try/finally` 保证必被调度、`parse_result` 以 `finally` 收尾、新增 `recover_if_stalled()` 按「状态说在构建但没有任何 query 拥有它」这一不变式自愈僵尸态；`AutoBuild` 在 PhiTeX 下永不放弃 pending 编译（超过重试阈值只退避到 1s 继续排队，不再弹「Auto-build skipped」）；引擎层把「文档有错」与「引擎不可用」分开——`wait` 的 0/1 都算构建完成，`problems` 读不到时用同一次 `status` 兜底并保留 session，只有 watch 真的死了才重启一次、仍不行才回退一次性 `phitex build`。报错期也零打扰：不弹模态构建失败框、失败 toast 不再随错误数跳动连发、预览的「构建失败」横幅不再按 150ms 闪烁（行内波浪线、gutter 色条与按钮区失败计数仍在）。手动构建与其它引擎行为不变。附八类韧性回归测试，并用真实 `phitex 1.0.2` 验证报错后同一个 watch 继续增量构建。

- **修复 PhiTeX 实时预览误报「PDF changed on disk」**：预览区顶部那条「PDF 已被外部更改 / Reload Preview」横幅，在 PhiTeX 常驻模式下会偶发弹出，用户点 Reload 也换不来新内容。根因是这份 PDF 的唯一写者本就是自己的构建链：`--exact` 每轮增量都把整份 PDF 重新落盘，而外部更改监控只靠 `building_in_progress → idle` 这一段抑制窗口挡自家写盘，监控的 400ms 去抖又是异步的——只要两者之间有一条缝（例如同一文件因会话恢复与命令行各开了一次，存在第二个 Preview 在跟同一路径），它就会拿一个早已过期的已接受签名去比磁盘上的新签名，判成「外部更改」。现在常驻 session 下把 PDF 监控事件直接归为自家产物：不排去抖、不发布 CHANGED，同时把已接受签名追平（避免之后退出 live 时第一次事件又拿旧签名比出假横幅）。真实外部改动在普通引擎与手动构建下照旧提示。用真实 App + 真实 `phitex watch` 在 Xvfb 里程序化打字复现并回归：修复前每轮 120 次构建出现 2–3 次误报，修复后 0 次。附三条监控集成测试。

- **预览两处像素级修复**：系统分数缩放（如 1.664X）下选区高亮条与文字错位且随页码漂移——高亮矢量矩形与页面纹理在 GSK 分数缩放下像素对齐/过滤不一致，且纹理 int 截断带来拉伸偏差；高亮改为栅格化进与纹理同尺寸的 device surface，用与 `draw_rendered_page` 逐字相同的映射绘制，叠层按 (rects, size, scale) 缓存，layout/PDF 变化时清空。预览卡片左右 6px margin 使 allocated_width 比视口宽 12px，绘制端与点击→页面坐标反算基准不一致，水平 margin 绘制改取滚动视口宽度，消除点击命中 6px 水平偏移。

- **界面规范化**：多行文本输入框统一为圆角卡片组件 `create_text_input_card()`（卡片底色 + 1px 边框 + 8px 圆角 + 内缩文字，CSS provider 全局只注册一次）——AI 批注 popover、「发送到 AI Agent」弹窗、片段编辑器正文、BibTeX 额外字段、文档向导信封地址行等可编辑输入，以及插入表格/矩阵 LaTeX 预览、文档向导模板预览、BibTeX 详情、项目查找替换预览一并接入（不再复用会回归给 PDF 预览的 `.preview-card`）；AI 页预设下拉框由 Gtk.DropDown 改为 Gtk.MenuButton，与文档结构章节菜单样式一致（Gio.Menu 动态生成 + SimpleAction 勾选状态）；文档结构与符号页 section 菜单文字颜色与箭头图标统一；headerbar 兜底高度 46 → 47px 对齐卡片/标签顶边，AI 页去掉 24px 上边距，新建会话按钮图标改 chat-message-new。

- **修复 AI 空工具列表时自动回退内置预设**：异常落盘或旧实例回写可能导致工具列表为空，工具选择阶段检测到空列表时回退默认内置预设，偏好设置中空列表时自动保存默认工具配置，保证不返回 None；顺带修正页面标签取消固定状态时的接口调用。

- **AI Agent 适配 pi 与 Codebuddy CLI，新增内置工具升级补全**：pi 内置预设此前已在列表里，但从未对过真实 CLI——本次用本机 pi 1.1.0 把两条链路实测并回填核实记录：有头模板 `pi -- "{prompt}"` 中 `--` 结束选项解析，其后位置参数即初始 message，TUI 打开即自动提交，多行不会逐行误拆；内嵌终端多行注入依赖的 bracketed paste pi TUI 自身开启（ESC[?2004h），批注 prompt 按单条消息处理，裸启动 `pi` 即进交互 TUI。新增 Codebuddy 内置预设：本机 CodeBuddy Code 2.184.0 实测 `codebuddy "{prompt}"` 位置参数即初始 prompt（与 claude 同款），首次进目录弹信任确认（回车选默认「Trust folder only」），确认后初始 prompt 自动发送、TUI 开启 bracketed paste，别名 cbc 同用法。发送/会话机制（模板渲染、bracketed paste 注入、信任门、预览确认）本就工具无关，无需改动。真正的缺口在升级路径：ai_fix_tools 一旦持久化就会被原样读回，旧版本 settings.json 升级后永远看不到后来加入内置清单的工具（内置预设又不可经 UI 删除，用户只能整体重置）——现在加载时按内置清单补齐缺失项，同名以已保存版本为准（不覆盖用户改过的模板），自定义工具与顺序不动，无变更不落盘，与此前的「空列表自愈」互补。附预设形态与补全行为的回归测试。

- **反查跳转边界加固**：反查在后台线程查 synctex（≤5s 超时）后经 idle 投递，期间预览所属文档可能已被关闭——僵尸对象不再被 `set_active_document`（否则活动文档指向已关闭的标签页），落到按文件名重开/激活的分支（文件还在就重开并定位，没了就静默忽略）；同文件分支补 `build_system` 判空（会话恢复的轻量文档尚未挂工具链时仍切页 + 滚动，与跨文件分支对称）；路径比较升级 normcase（Windows 大小写盘符）+ realpath（symlink 段），synctex 返回链接形式路径时不再把已打开的文件开出第二个标签页；synctex 查询失败（无 .synctex.gz / 超时 / 解析不出）不再发 synctex_backward——独立预览窗口监听该码 present 主窗口，没有落点就不该抢焦点。synctex 1.5 实测 Input 恒为绝对路径（可能带 `./` 段，gz 复制到独立缓存目录后经 -d 查询仍按编译目录解析），以真实输出 fixture 钉住契约。附 8 例跳转/投递与 2 例解析契约单测；补注册 test_synctex_edit_parse / test_preview_target_document / test_source_blocks 三个存量未注册测试。

- **翻译**：修复 zh_CN 约 100 条挂错 msgid 的译文（「PDF exported to」译成「无法打开」、「Toggle Fullscreen」译成「切换预览」、「Graphics」译成「书写体」等），含被截断成单词的 tooltip、丢失第二段（Article/Beamer 类说明）与丢失 {} 占位符的条目；转义损坏 8 条（fr « \nocite »、it 「\\n」被 gettext 解析成换行、zh_CN 6 条 \ref/\todo/\textwidth 解析成 CR/TAB）改为正确转义；补译 Agent 终端 7 条 × 7 语言，术语与各语言既有译法对齐；恢复丢失的助记符（de _Anwenden 等）；7 种语言全部达 100%。源码侧：向导 margin tooltip 运行时拼接改 {title} 模板（原译文永不生效），search 绕回提示的中文 msgid 改英文，occurence 拼写修正。

### Improvements

- **feat**: Embedded AI agent terminal — a VTE-based inline terminal card with unified rounded styling, persisted visibility, and the Agent session subprocess stopped on app close. Debian gains a `gir1.2-vte-3.91` recommendation; the Windows portable package documents the automatic fallback when the inline terminal is unavailable. The standalone agent window switches to a single-layer headerbar: agent name and session state live in `Adw.WindowTitle`, with stop-session / new-session / retract buttons packed into the HeaderBar.
- **feat**: PDF diff display for AI edits via `phitex session compare` — the three AI send paths snapshot the document into `.neosetzer/ai-baseline/`; after a PhiTeX live build with changes on disk, a background compare (the watch's own JOB-diff fork, incremental per round) yields a latexdiff-typeset PDF plus each change's page and bbox straight from PhiTeX's glyph origins. A toast reports the change count with a "Show Diff" action (throttled over 5 s so iterating agents do not stack notifications; no banner — the persistent affordance is the segment, and a banner would shove the whole page down on every round) — switching is a new diff segment in the preview toolbar, living and dying with the result and addressed by toggle name rather than index so adding/removing it cannot shift the other segments (the help panel's twin switch was converted the same way); it loads the diff PDF as an override (the build pipeline and the external-PDF monitor keep watching the real PDF), leaving and returning keeps the result, a compare with zero changes (comments/whitespace only) neither shows the segment nor notifies, a failed diff build (missing PDF) is reported as a failure toast instead of an empty segment, the result PDF flashes the changes' file:line positions via the ChangeHighlight synctex pipeline (capped at 6, silent on lookup failure), user typing no longer ends the review round — that swept away nine unseen changes because the user fixed one; the diff is a **continuous view** (always baseline → current text, so human edits show up too — a frozen stale diff misleads more than a mixed one; an earlier freeze-on-edit design was reverted) and typing only switches the toast wording ("Document changed since the AI task" vs "AI edited this document", so the user's fixes are not attributed to the AI), with a new "End AI review" toolbar button (same lifecycle as the diff segment, also clearing failed results) as the only explicit exit besides a new AI send, and the change dialog embeds the diff build's typeset crop (`session png --compare --change N`, fetched on a background thread, degrading to text only), changes are highlighted persistently in the diff view (add green / del red / change amber, device-overlay pipeline, fixed alpha), and clicking a highlight opens a before/after dialog. Since bboxes live on the diff PDF's pages, highlights draw in the diff view, not the result PDF. Multiple scattered changes are walked with a diff-only toolbar **change navigator** ("2/9" counter plus previous/next, no wrapping — review has an end; entering the diff view lands on the current/first change, deferring across a layout rebuild, and clicking a highlight moves the counter to that change), and while it is visible the toolbar drops four buttons irrelevant to per-change review — magnifier, theme recolor (which would paint over latexdiff's red/green semantics), external viewer and detach — to make room. The state machine distinguishes user typing (buffer dirty lines, which exclude disk reloads and undo) from agent disk edits (wording only), agent edit bursts stream progressive diffs, and the same text is never compared twice. The baseline has two channels: when the document lives in a git repository, a private snapshot commit is created papilot-style (temp index + write-tree + commit-tree — the user's HEAD, staging and worktree are never touched; the commit is unreachable and exists only as a sha), giving whole-project diffs where changes in \input/\include sub-files are visible; without a repository it falls back to the main-file copy (the OldCopy limitation stays). Compare results are post-processed for moved passages: PhiTeX's diff engine has no move detection, so relocated text arrives as a red/green del+add pair — pairs are matched by papilot's rule (equal fingerprint, or ≥20 alphanumerics at ≥0.85 similarity) into `moved`, drawn blue in the diff view and labeled Moved in the dialog. Needs phitex ≥ 1.0.3 (the `session compare` subcommand, probed at startup) and is silently inert otherwise; new "Show AI edits as a diff preview" preference. Adds 105 unit tests (JSON parsing / bbox→rectangle conversion / gating state machine / segment mode switching / change navigation / wiring guards).
- **feat**: Three data channels over PhiTeX's viewer WebSocket — besides its CLI a watch serves a viewer WS (`viewer http://127.0.0.1:PORT/TOKEN/` in `session start`'s output) carrying per-page content hashes and per-glyph source origins that `status --json` cannot provide. Zero new dependencies (libsoup 3 is already in the GTK stack): each live build aligns the endpoint from `session status`'s viewer field (auto-reconnect, 1s→2s→3s backoff, 8 attempts, revived by the next build), page hashes are re-fetched after `settled`, and origins are fetched per page on demand (not-yet-made pages answer `pending`; 4ms→100ms polling under a 10s cap, `origins` events evict per page). The protocol logic (endpoint mapping / hash diffing / base64 LE decoding / nearest glyph / byte→line / where parsing) is gi-free in `helpers/viewer_protocol.py`; the transport shell is `phitex_session/viewer_socket.py`.
- **feat**: Page-level render cache — textures carry a page-content-hash label, so an incremental build keeps a page's old texture when its hash is unchanged (one edited paragraph repaints one page of a 62-page document, not all). Pairing is hard-guaranteed: the hash table is committed atomically with `pdf_version` inside `load_pdf` (`notify_page_hashes` only stashes a pending copy) and verified against the PDF mtime, so a one-build-lagging table is discarded rather than guessed — "label equal ⇔ content equal" always holds. Without the table the decision degrades to the previous version-only check.
- **feat**: Origins fast path for Ctrl+click reverse lookup — the viewer's per-glyph source map (each glyph carries its file and UTF-8 byte offset; nearest found with the viewer's own cost dx²+9·dy²+400·synth) lands character-accurately through the existing pdf_line_offset refinement and without waiting for the shadow synctex rebuild (origins come from the watch's build data and match the latest settled — the "sync data is updating" gate does not apply). The wait pumps the nested GLib main context (measured 4ms first query, 0ms cached); anything unavailable falls back to the synctex subprocess path, and exact landings skip the synctex line-repair chain.
- **feat**: Label lookup and cropping (context menu) — a `\ref{...}` right-click gains "Show in PDF" (`session where`: the exact page/box of what the label tags — synctex only reports the surrounding paragraph box for a `\label`) and "Copy as PNG" (`session png --label`: a tight glyph-bounded crop straight to the clipboard). Both appear only under live PhiTeX builds.
- **feat**: Git panel overhaul — the sidebar shows linear history and commit/push are split into independent operations. `GitRepository` parses history in one `git log` and detects remotes; `commit()` (add → commit) and `push()` (auto `--set-upstream` instead of hardcoding origin) replace commit_and_push. The panel is a dual-mode `Gtk.Stack` (repository / uninitialized) with Pull · Commit · Push buttons whose sensitivity explains itself via tooltips (Push needs a remote and being ahead or missing an upstream; Pull needs an upstream), a boxed-list history, quick `git init` with a path-confirming dialog (self-created repos are auto-trusted), error classification that checks for a missing remote before suspecting credentials, and a commit dialog that only commits (also fixing the bogus "Commit && Push" label). New xsi-git-symbolic icon for uninitialized repos.
- **feat**: Turning "Enable AI agent" off now removes every AI entry point from the UI immediately (no restart) instead of graying them out — the top-bar open-in-terminal button, the sidebar AI tab, Build Log Fix All / fix-line buttons and the source/PDF context-menu annotation sections; an open standalone agent window retracts, shortcuts and command-palette actions fail silently, and session restore no longer lands on the AI page. New `availability.py` as the single query point; since `Adw.Toggle` has no set_visible, tab visibility uses ToggleGroup remove/add with the notify loop suppressed.
- **fix**: PDF click targeting rebuilt on glyph-based visual rectangles — synctex forward boxes are unreliable for tabular/display math (misplaced line boxes, last-line records bleeding into following paragraphs, no records for math content) and edit reverse lookups often land on neighboring blocks. Glyph boxes are grouped into lines and flood-expanded into a visual band (vertical gap ≤ 10 pt, horizontal overlap); the source block is attributed by sequential stepping from the nearest reliable anchor line above the band, falling back to the reverse-lookup line and spatial degradation. Plain body-text clicks snap to the source paragraph when no visual block claims the band; anchor validation and geometric scanning exclude no-output lines such as `\label`, whose view records are full-page mega-boxes that derail stepping; the spatial fallback only accepts stepping-matched candidates instead of guessing. Adds 22 unit tests.
- **fix**: Nested display-math bidirectional sync and selection-highlight alignment — boundary/no-output lines (`\label`, `\nonumber`, …) redirect to the nearest content line in the block, block rectangles skip `\label` rows, numbered math environments extend the end line to a full-width box so clicking the equation number snaps, display math accepts horizontal relaxation (like tables), the fallback search window grows 40 → 120 lines, and selection highlights shrink to the glyph ink outline (never expand), fixing a ~2 pt downward offset for letters without descenders. Adds 38 unit tests.
- **fix**: AI annotation popovers wait for the view to settle, then re-anchor per frame. The popover appeared immediately after the mapping jump while the view was still unallocated and the pending scroll was applied (and clamped) later by GTK, putting the anchor in the wrong place. It now polls at idle until the view is allocated, the scroll value is stable for two consecutive frames and the selection end is inside the viewport (one-line tolerance, 2 s fallback), re-anchors for up to 4 frames after popping to absorb residual layout shifts, gives up silently when the target document is switched or closed, isolates state between parallel waiting chains, and stamps reused popovers with a generation counter so an old chain cannot overwrite a new popover. Also fixes a Gdk.FrameClock after-paint leak (mismatched handler signature raised a TypeError every frame and never disconnected) by switching to `add_tick_callback`.
- **fix**: Multi-file project sync consistency — reverse sync switches to the target tab first (the cursor used to move in a background document, looking like a dead click) and an always-false root gating that silently dropped child-file jumps is removed; forward Ctrl+click admission is unified with the preview target (child files in magic-root projects no longer report "no PDF"); the preview target consistently resolves the magic root so preview/sync/zoom/print keep following the root after jumping into a child file; the preview context menu's sensitivity follows the previewed document so Copy / AI annotation / send-to-agent no longer gray out; PDF annotation reuses the unified source-selection entry point.
- **fix**: PhiTeX compile errors no longer interrupt live rebuilding — in `phitex watch` mode an error is usually just the half-typed command of the moment, yet a single failure could stall auto-build until F5. The build state's only exit (`_on_query_done` → `parse_result`) had no exception protection: a worker exception, or one raised while parsing the result or while rendering the UI it triggers, left `build_state` at `building_in_progress` forever, so every later auto-build was judged "document busy" and dropped after ten retries. The worker now schedules its completion callback from a `finally`, `parse_result` ends in a `finally`, and a new `recover_if_stalled()` heals zombie states by the invariant "the state claims a build but no query owns it". `AutoBuild` never gives up a pending build for PhiTeX (past the retry threshold it backs off to 1 s instead of showing "Auto-build skipped"), and the engine layer separates "the document has errors" from "the engine is unusable" — `wait` exit codes 0/1 both mean the build finished, a missing `problems` list falls back to the same `status` while keeping the session, and only a genuinely dead watch is restarted once before falling back to a one-shot `phitex build`. Error feedback stays quiet too: no modal failure dialog, failure toasts no longer fire as the error count flickers, and the preview's "build failed" banner no longer blinks every 150 ms (inline squiggles, gutter bars and the button's error count remain). Manual builds and other engines are unchanged. Adds eight resilience regression tests and was verified against a real `phitex 1.0.2`, where the same watch keeps building incrementally after an error.
- **fix**: PhiTeX live preview no longer reports a bogus "PDF changed on disk" banner. That PDF has exactly one writer — our own build chain (`--exact` rewrites the whole file on every increment) — but the external-change monitor only suppresses events during `building_in_progress → idle`, while its 400 ms debounce is asynchronous. Any gap between the two (for instance a second `Preview` tracking the same path when a file ends up opened twice, via session restore plus the command line) made it compare a long-stale accepted signature with the freshly written file and publish CHANGED; the Reload button could not even help, since it raced the running watch. Live-session monitor events are now absorbed as our own output — no debounce, no CHANGED state — and the accepted signature is re-synced so leaving live mode later cannot surface a late false banner. Real external changes still prompt for other engines and manual builds. Reproduced and regression-tested with the real app plus a real `phitex watch` under Xvfb with scripted typing: 2–3 false banners per ~120 builds before, zero after. Adds three monitor integration tests.
- **fix**: Two pixel-level preview fixes — fractional-scale (e.g. 1.664×) selection highlights are rasterized into a device surface sharing the page texture's exact int(css)/scale mapping, fixing misalignment that drifted with the page number; the drawing side uses the scroll viewport width, removing a 6 px horizontal hit-testing offset caused by the preview card margins.
- **refactor**: Multi-line text inputs are unified into one rounded card component (AI annotation popover, send-to-agent dialog, snippet editor, BibTeX fields, wizard address lines, insert-table/matrix LaTeX previews, find-replace preview); the AI preset dropdown becomes a Gtk.MenuButton matching the document-structure menus; headerbar fallback height 46 → 47 px, the AI page drops its top margin, and the new-session button gets a chat-message-new icon.
- **fix**: An empty AI tool list (from a corrupted settings write or an old instance) now falls back to the built-in default preset and saves it automatically.
- **feat**: The pi coding agent and Codebuddy CLI are verified as first-class AI agents. pi's headed template `pi -- "{prompt}"` passes the prompt as the initial message after `--`, which the TUI submits automatically (verified against a real pi 1.1.0), and pi's TUI enables bracketed paste — so the embedded terminal's multi-line annotation prompts arrive as one message instead of line-by-line submits; bare `pi` enters the interactive TUI. A new Codebuddy built-in preset ships too: `codebuddy "{prompt}"` passes the prompt positionally (claude-style; verified against CodeBuddy Code 2.184.0, which shows a first-run-per-directory trust dialog — Enter picks the default "Trust folder only" — then auto-submits the initial prompt with bracketed paste enabled; `cbc` works the same). The send/session machinery is tool-agnostic and needed no changes. The real gap was the upgrade path: once persisted, `ai_fix_tools` is loaded verbatim, so a settings.json written by an older version never received built-in presets added later (built-ins cannot be deleted via the UI, leaving users to reset everything). Missing built-ins are now appended at load time — user-edited templates win by name, custom tools and ordering are untouched, and nothing is written back unless something changed. Adds regression tests for the preset shapes and the merge behavior.
- **fix**: Reverse-sync edge cases hardened. The reverse lookup queries synctex in a background thread (≤5 s timeout) and delivers via idle, so the previewed document can be closed meanwhile: a zombie document is no longer activated (the active document would point at a closed tab) — the file is instead reopened/activated by name (silently ignored if it no longer exists). The same-file branch now guards `build_system` like the cross-file branch (session-restored lightweight documents still switch and scroll without positioning). Path comparison upgrades to normcase (Windows case variants) plus realpath (symlink segments), so a link-form synctex result no longer opens a duplicate tab for an already-open file; and a failed synctex query (missing .synctex.gz / timeout / unparsable) no longer emits `synctex_backward`, which the detached preview window listens to for presenting the main window — no focus steal without a landing point. Verified against real synctex 1.5 that Input is always absolute (possibly with `./` segments, resolved against the compile directory even when the gz sits in a separate cache directory via `-d`), pinned by a real-output fixture. Adds 8 jump/delivery unit tests and 2 parse-contract tests, and registers three previously unregistered test files (test_synctex_edit_parse / test_preview_target_document / test_source_blocks).
- **i18n**: Fixed ~100 zh_CN translations attached to the wrong msgid (e.g. "PDF exported to" translated as "unable to open", "Toggle Fullscreen" as "switch preview"), 8 broken escapes (fr/it/zh_CN `\n`, `\ref` parsed as newline/control characters), translated the agent-terminal strings in all seven languages (now 100%), restored lost mnemonics, and templated a wizard tooltip whose runtime concatenation made translations never apply.

---

## v89 — 2026-11-17

### 主要改进

- **接入 PhiTeX 常驻 session 增量编译与实时预览**：PhiTeX 的增量依赖图活在进程内存里，单独起 `phitex build` 每次都冷启动——实测 62 页文档改一行要 1250 ms，反而比 pdflatex 的 258 ms 慢；而同一文档的常驻 watch 只要 18 ms，还能报出改动落在哪一页。所以适配的关键不是换一条命令，而是换进程生命周期：一次 start，之后每轮只做 wait 加取结果，复用既有的 worker/query/parse_result 链路，不新造异步管道。顺带处理三件被这个节奏暴露出来的事——预览闪白（`load_pdf` 原先每次构建都置 `layout=None`，18 ms 一次就是持续闪烁，改为几何没变就沿用现有布局）；高频反馈（结果 toast 与构建日志面板按来源抑制自动构建刷屏，失败 toast 改按错误数去重）；反向同步失效（synctex 的 Input 带 `./` 段，裸字符串比较永远不成立且静默 return，界面表现为「点了没反应」，规整化后修复——这条 pdflatex 同样会中招，只是实时预览让它常被用到）。新增每文档一个常驻 watch 的控制面、改动行级 diff 接 synctex 的荧光高亮（只闪不跳，改动全在视口外才平移）、`% !TEX program` 顶掉引擎选择时的迁移提示（lualatex 与 pdfps 两个否决项下不出现）、PhiTeX 未安装时可复制给 AI Agent 的安装说明（应用自身不下载、不执行远程脚本）。PhiTeX 是独立第三方二进制（AGPL-3.0-only），只按 PATH 探测，不打包进应用。附适配回归测试。

- **偏好设置露出版本与更新入口**：PhiTeX 的 update-check 默认关闭，它自己不会提醒有新版，NeoSetzer 此前在界面上也没有任何入口。新增一个 PhiTeX 组（仅检测到该引擎时出现）：版本读本地 `phitex --version`（零网络）；「允许检查更新」写 PhiTeX 的用户级配置，只在用户点击时发生；「升级到最新版」二次确认后跑 `phitex upgrade -y`。三个刻意的边界——不自己联网（下载、SHA256 校验、替换自身全部由用户装的那个二进制完成，有测试禁止本模块出现 urllib/requests/http.client/api.github.com）；必须带 `-y`（源码里写明非终端环境下 `phitex upgrade` 什么都不问、也什么都不装，stdout 是管道，少了 `-y` 会「界面报成功而二进制没变」）；不自己改它的 toml（键写法、注释保留、项目级覆盖的优先级都是 PhiTeX 的职责，走 `phitex config update-check on|off`）。升级成功后结束所有文档的常驻 session（它们跑的是旧二进制），并 toast 说明。

- **构建计时器改三态可关，auto 改按时长判定**：计时器表达的是「还要等多久」，PhiTeX 增量一轮约 18 ms、每 150 ms 触发一次，一秒一跳的数字只会抖成噪音。偏好里新增 auto（默认）/ always / never 三态——auto 下计时器到 1000 ms 才现身（不足一秒的构建里那个数字永远停在 0:00，本来就不含信息），现身时从真实已用时起算，第一格就是 0:01；构建中途改开关立即生效，不必等下一次构建。auto 判定从「PhiTeX 隐藏、其它显示」改为只看时长本身：改启动期参数会重启 session 走全量、`phitex clean` 之后同样是全量，这些冷编译都要等好几秒，旧规则反而判成「不显示」。副作用是传统引擎那些 0.3 秒左右的构建也不再闪一个转瞬即逝的 0:00，要恢复「立刻显示」仍有 always 可选。

- **荧光高亮把同一行的碎片并成横带**：synctex 按排版片段返回矩形，实测两处改动给出 40 个盒子——一行文字被拆成好几个，各自半透明叠着画，既像糊了又像没涂满，每帧还要做 40 次填充。只并「垂直区间重叠或间隙小于 2pt」的，那是同一行输出的碎片，合起来才是荧光笔一笔划过的观感；不跨行并——跨行取并集会把行间距和相邻未改动文字一起涂进去，反而更像糊了一大块。实测 40 → 16 条横带，12pt 行距的相邻行仍是各自独立的带。

- **每文档引擎只留一个入口，菜单显示生效引擎与来源**：文档属性页的 LaTeX Interpreter 下拉与侧栏「文档」菜单的引擎子菜单是同一份选择的两个入口，两处状态还会漂移（属性页的 Apply 写 DocumentSettings 覆盖，菜单读 build_system.latex_interpreter）。属性页改为只读行，显示当前生效引擎及来源（注释 / 本文档 / 项目配置 / 偏好）；菜单子菜单标题带出生效引擎（如「Build Interpreter: XeLaTeX」），顶部说明行给出取值来源；菜单模型是构建时快照，改为每次展开前按当前文档重建。BuildSystem 抽出 `describe_interpreter()` 统一返回 (引擎, 来源)，避免为显示再实现一遍优先链。

- **行号拖动与 Shift+点击扩展选区**：按住行号纵向拖动时连续选中经过的整行，支持上下两个方向，指针靠近视口边缘时自动滚动并继续扩展；Shift+点击行号从锚点行扩展选区到点击行，光标移动时作废过期锚点；单击行号仍保持原有单行选择，书签与折叠行为不变。附无界面回归测试。

- **修复每文档引擎选择被丢弃**：文档菜单里选的 Build Interpreter 存在 `build_system.latex_interpreter`（菜单写入）与 DocumentSettings 覆盖容器（文档属性写入）两处，菜单这条的恢复被塞进了 `_restore_build_log_state`——那个方法只在「.tex 自上次构建后没改过」时才恢复诊断行号，于是引擎选择被同一个 mtime 门控连带丢弃（构建后改过文件、或从未构建过，选择都回到默认），下一次 save_document_state 还会把 None 写回存档，选择永久消失。改为独立恢复 `restore_interpreter_override`：只看文档是否是 LaTeX、工具链是否已挂接，不看构建日志。

- **修复打开偏好页把引擎选择重置为第一个可用引擎**：检测线程回调里先 `set_model` 再读当前值——`Adw.ComboRow.set_model` 会把选中项重置到第 0 项并发出 notify::selected，回调把这个重置写回设置，随后读到的是刚被覆盖的值。结果是每个会话第一次打开偏好页，保存的引擎都被换成 xelatex。改为先读保存值，回填期间断开 notify，仅在所选引擎未检测到时才回退。

- **修复按 PDF 文本纠正 PhiTeX 的 synctex 行号**：PhiTeX 1.0.2 的 `--synctex` 会把大段标题、列表项成片记到后面某个章节命令的行号上（h/v 却是准的），双向跳转于是落在错误位置。反查用点击处的 PDF 文本行回源码匹配，替换明显不符的行号，并按 PDF 行内字符偏移定位光标；正查记录光标所在行文字，在 PDF 里找到对应文本行并构造矩形，匹配不到时回退 synctex 结果。顺带：synctex view 解析允许负 h（列表项的正查结果不再被整条丢弃）；反查不再限定 `.tex`，`\lstinputlisting` 引入的 `.m`/`.py` 也能跳转；未显式设置根文档时也允许跳入被 include 的文件；复制 synctex 前等待其 mtime 追平 PDF，避免拿到上一轮的行号。

- **修复放大镜在图片页卡顿/空白与倍率退化**：放大镜改页级瓦片缓存，按需渲染并缓存页面瓦片，图片页不再整页重绘；附倍率回归测试。顺带修掉深浅色切换瞬间配色网格 tile 变两倍高的布局问题。

- **配色方案网格改白名单**：原先全量列出 StyleSchemeManager 的所有方案（本机 26 个 id），其中 iotas-* 家族 17 个变体预览几乎无差别，选择负担远大于收益。改为白名单：浅色 classic / kate / tango / Yaru / solarized-light，深色 cobalt / oblivion / Yaru-dark / solarized-dark，浅色在前深色在后；「跟随系统主题」tile 仍居首，网格从 ~25 tile 缩到 10 个。用户自定义方案兜底——白名单外且 manager 可解析的自定义方案仍追加列出；已保存的白名单外 id 行为不变，编辑器继续沿用原配色，仅网格中无选中标记。

- **翻译**：补齐版本与更新入口、构建计时器三态、PhiTeX 相关条目在 7 种语言中的翻译。

### Improvements

- **feat**: PhiTeX integration via a persistent per-document watch session — incremental builds now run 18 ms instead of a 1250 ms cold start (measured on a 62-page document), reusing the existing worker/query/parse_result pipeline. Also fixes preview flashing (`load_pdf` reset `layout=None` on every build), toast/log-panel spam from 150 ms auto-builds (suppressed by source, failure toasts deduplicated by error count), and forward-sync silently no-oping on `./`-prefixed synctex Input paths. Adds a per-document watch control surface, line-level diff-driven synctex highlight, a `% !TEX program` migration hint (not shown for lualatex/pdfps), and copyable PhiTeX installation instructions for AI agents when the binary is missing.
- **feat**: Preferences → PhiTeX group (shown only when the engine is detected) exposes version, "Allow update checks" (writes PhiTeX's user config) and "Upgrade to latest" (`phitex upgrade -y` after confirmation). The app itself never goes online — downloading, SHA256 verification and self-replacement are all left to the user's installed binary.
- **feat**: Build timer is now a tri-state (auto / always / never); auto shows it only once a build exceeds 1000 ms, counting from real elapsed time. Previously auto keyed on the engine, which misjudged cold full builds after session restarts and `phitex clean`.
- **feat**: Preview diff highlight merges same-line synctex fragments into horizontal bands (40 boxes → 16 bands) so a highlighter looks like one stroke instead of stacked translucent rectangles.
- **feat**: One interpreter entry per document — the document-properties page now shows the effective engine and its source (comment / document / project / preferences) as a read-only row, and the "Document" menu submenu title carries the engine name. The menu model is rebuilt before each expansion.
- **feat**: Dragging the line numbers vertically extends a whole-line selection in both directions with auto-scroll near the viewport edges; Shift+click extends from an anchor line; single-click selection, bookmarks and folding are unchanged.
- **fix**: Per-document interpreter choice was lost when the `.tex` file changed after the last build or had never been built — restore was gated by `_restore_build_log_state`'s mtime check, and a later save wrote `None` back to the archive. Restoration is now independent (`restore_interpreter_override`).
- **fix**: Opening Preferences no longer resets the saved interpreter to the first available engine — `Adw.ComboRow.set_model` fires before the saved value is read back.
- **fix**: PhiTeX synctex line numbers are corrected against the PDF text — PhiTeX 1.0.2 records long headings/list items under a later sectioning command's line number (h/v are correct), so both jump directions landed on the wrong line. Forward lookup now builds a rectangle from the source line's text; reverse lookup is no longer limited to `.tex`, accepts negative `h`, and waits for the synctex mtime to catch up with the PDF.
- **perf**: Preview magnifier switched to per-page tile caching, fixing stutter/blank pages on image documents and a magnification regression.
- **refactor**: Color scheme grid uses a whitelist (light: classic/kate/tango/Yaru/solarized-light, dark: cobalt/oblivion/Yaru-dark/solarized-dark) instead of listing all 26 system schemes; custom schemes still appear as a fallback and saved out-of-whitelist ids keep working.
- **i18n**: Translated the version/update entry points, build-timer tri-state and PhiTeX-related strings in all seven languages.

---

## v88 — 2026-11-14

### 主要改进

- **修复含未命名文档的会话启动必崩**：untitled 会话恢复与自动恢复对话框未设 `_loading_from_disk` 就直写 `set_text`，`insert-text` 触发撤销分组逻辑开用户组并挂 500ms 定时器，`end_irreversible_action` 随即清空撤销栈；定时器触发时 `end_user_action` 在空撤销栈上取队尾条目，GTK 解引用 NULL 段错误。整篇写入收敛到 `Document.set_buffer_content`（自带守卫、还原旧值可嵌套），文件载入 / 会话恢复 / 自动恢复三处统一走该入口。

- **修复命令面板执行命令后整窗输入失效**：面板与目标弹窗（如 Preamble Assistant）都是模态 `Adw.Dialog`，旧代码先激活命令再关闭面板，libadwaita 的 modal/input-grab 状态被破坏，面板残影留在屏幕上且整窗对鼠标键盘无响应。改为先关面板、GLib idle 等关闭流程走完后再激活命令。

- **修复 Ctrl+/ 注释快捷键失效**：旧配置里 `toggle_comment` 残留历史默认值 Ctrl+K，Ctrl+/ 落到 GtkTextView 内置全选，「没注释反而全选」。启动时把仍等于旧默认值的 Ctrl+K 迁移到 Ctrl+/（自定义键位保留）；快捷键设置变化时重建已打开文档的文档级控制器，改键即时生效。附迁移回归测试。

- **行号拖动扩展选区**：按住行号纵向拖动时连续选中经过的整行，支持上下两个方向，指针靠近视口边缘时自动滚动并继续扩展；单击行号仍保持原有单行选择，书签与折叠行为不变。附无界面回归测试。

- **补全全部语言的向导语言名称翻译**：语言选择器中向导语言名称在各语言下全部完成翻译。

- **弹窗与列表 UI 规范化**：文档标签右键菜单迁移到 `Adw.TabView` 原生 menu-model；文档结构、Recently opened 等三处列表改用 boxed-list/ActionRow 标准范式；Preamble Assistant 建议区改用 boxed-list 并精简弹窗；git 提交弹窗迁移 `Adw.ToolbarView` 顶栏范式；片段编辑器与 git 提交弹窗禁用 headerbar 默认关闭按钮，统一为单一关闭入口。

- **修复「减弱动画」下预览链接提示栏仍带过渡**：开启减弱动画后停掉链接提示栏卡片的底边距过渡。

### Improvements

- **fix**: Startup segfault when the restored session contains untitled documents — `set_text` written outside the `_loading_from_disk` guard opened a user action whose 500ms close timer ran after `end_irreversible_action` had emptied the undo stack, and GTK dereferenced NULL in `end_user_action`. All programmatic full-buffer writes (file load, session restore, autosave recovery) now go through `Document.set_buffer_content`.
- **fix**: Command palette commands now run after the panel has closed (via idle), fixing the whole window going unresponsive when the activated command presents another modal `Adw.Dialog`.
- **fix**: Ctrl+/ toggles comments again — a stale historical Ctrl+K default is migrated to Ctrl+/ on startup (custom bindings preserved), and open documents rebuild their document-level controllers immediately after shortcut changes.
- **feat**: Dragging the line numbers vertically extends a whole-line selection in both directions, with auto-scroll near the viewport edges; single-click line selection is unchanged.
- **i18n**: Wizard language names are now translated in all languages.
- **refactor**: Tab context menus moved to `Adw.TabView`'s native menu-model; three lists and the Preamble Assistant suggestion area use the boxed-list/ActionRow pattern; the git commit dialog moved to an `Adw.ToolbarView` header; the snippet editor and git commit dialog hide the default headerbar close button for a single close entry.
- **fix**: With "Reduce animations" enabled, the preview link hint bar no longer animates its card's bottom margin.

---

## v87 — 2026-11-13

### 主要改进

- **修复选中文字时预览侧栏宽度跳变**：`Adw.OverlaySplitView` 分配侧栏宽度用的是 `MIN(总宽 × 占比, 总宽 − 内容最小宽)`，内容即编辑器列。选中文字时状态栏出现「N lines selected」、搜索栏的「在选区中搜索」按钮显隐，都会改变编辑器列的最小宽度，预览侧栏因此被压到设置占比以下（实测 589px → 570px），取消选中后又弹回。另外 `GtkSearchBar` 收起时内部 Revealer 只在竖直方向收起，水平方向仍按整条查找行的最小宽度参与布局，默认 1020px 窗口下 50% 的预览实际只有约 39%。改为：状态栏标签启用 ellipsize（最小宽度固定为「…」，不随文本与可见性变化）、搜索栏收起时隐藏整个控件（打开前显示、收起动画结束后再隐藏）、「在选区中搜索」按钮常驻占位只切换 sensitive；新增无界面回归测试锁住这些约束。

- **补全候选图标细化分类**：补全弹窗按候选项类型显示对应图标——章节/标题命令与文档结构侧栏同源，`\ref` 系列、`\cite` 系列、`\begin`/`\end` 环境（列表、图表、数学、表格、抄录等）各自使用合适的图标，无法归类时回落通用列表图标。

- **修复「减弱动画」下收起的替换行仍占高度**：GTK4 的 `Gtk.Revealer` 在 `NONE` 过渡下语义是「不裁剪子控件」，`reveal_child=False` 时仍按子控件完整高度申请尺寸，会在搜索栏收起后留下一块空白。改为保留原来的滑动类型、只把过渡时长置 0，做到零动画且收起后不占高。

- **界面图标更新**：首次运行向导与快捷栏改用 `document-template-symbolic`；Beamer 按钮改为 `presentation-symbolic`；「更多」按钮改为 `view-more-symbolic`；AI 相关图标统一为 `ai-slop-symbolic`；符号页的 library / quotes / regex / tag / text / uppercase 及向导图标更新为 Grappa 格式。

### Improvements

- **fix**: Preview sidebar no longer jumps when text is selected. `Adw.OverlaySplitView` sizes the sidebar as `MIN(width × fraction, width − content metric)`, and selecting text changed the editor column's minimum width (the "N lines selected" status label and the search-in-selection toggle), squeezing the preview below its configured fraction. A closed `GtkSearchBar` also kept reporting the full find row's minimum width (50% preview rendered as ~39% in the default 1020px window). Status bar labels are now ellipsized, the search bar widget is hidden while closed (shown before opening, hidden after the close animation), and the search-in-selection toggle stays in the layout and only flips sensitivity. Headless regression tests added.
- **feat**: Autocomplete popup now picks icons by item kind — sectioning commands (shared with the document structure sidebar), `\ref` family, `\cite` family, and `\begin`/`\end` environments (lists, figures, math, tables, verbatim) each get a dedicated icon, falling back to a generic list icon.
- **fix**: With "Reduce animations" enabled, a collapsed replace row no longer leaves blank space behind — `Gtk.Revealer` keeps its slide transition type and only the duration is set to 0, since `NONE` means "don't clip the child" in GTK4.
- **chore**: Icon updates — first-run wizard and shortcuts bar now use `document-template-symbolic`, Beamer uses `presentation-symbolic`, the overflow button uses `view-more-symbolic`, AI actions share `ai-slop-symbolic`, and the symbols page (library, quotes, regex, tag, text, uppercase) and wizard icons were redrawn in Grappa format.

---

## v86 — 2026-10-29

### 主要改进

- **新增「减弱动画」偏好开关**：偏好设置 → 外观新增「动画 / 减弱动画」（默认关闭，保持既有观感）。开启后关掉侧栏与预览栏的滑入滑出、各处淡入淡出与列表展开、侧栏目录跳转的滚动动画，以及 SyncTeX 双向跳转的高亮淡出。窗口与对话框自身的打开/关闭动画不受影响——`Adw.OverlaySplitView` 没有过渡时长属性，只能在同步的显隐调用期间临时关掉 `gtk-enable-animations` 并在返回后立即还原。

- **修复开关侧栏时的卡顿、行号慢一拍与行号短暂消失**：开侧栏走 inline 动画，每帧改编辑器列宽；开着自动换行时整篇文档重排。行号滞后源于 gutter 覆盖层自身分配不变、GTK4 直接复用上一帧的 render node；行号消失源于整块重建的 surface 在绘制前就入缓存，以及重排期间按未验证的估计顶 y 平移把 surface 推出可视区。改为尺寸观察者驱动，gutter 缓存加几何指纹、覆盖守卫与「画完才发布」。顺带修掉一个静默失效的坑：GTK4 的 `GtkWidget` 没有 `width`/`height` 属性，`connect('notify::width', ...)` 不报错但永不触发，sticky scroll 与多光标原本挂的就是这样两条死连接。

- **消除输入/预览/侧栏热路径上的冗余重算与重绘**：拼写检查改为按块增量重扫；预览淡出只在高亮矩形变化时标脏；页面尺寸加缓存、渲染结果改由回调投递以消除轮询唤醒；文档结构页订阅收窄到当前与根文档；侧栏统计在面板隐藏时挂起定时刷新；用户片段库按 mtime 缓存并让 revision 纳入补全缓存键；预览悬停移动不再连带重绘整页。

- **新增状态栏构建结果指示**：右下角以纯文字显示根文档最近一次构建结果（如「构建成功」/「2 个错误，3 个警告」），点击打开构建日志弹窗；尚未构建过时隐藏，关闭文档时断开信号连接避免阻碍 GC。

- **补齐积压翻译**：`{n} error(s)` / `{n} warning(s)` 及 v84/v85 新功能、改写后的 latexdb 宏包描述共 160 余条，在 7 种语言中全部补译；各语言未译条目降至 44 条，即语言选择器中按设计保持原语言的语言名。POTFILES 此前陈旧，顺带补进 81 个从未提取的字符串。

- **Windows 便携包构建环境迁移到 MSYS2 UCRT64**：MSYS2 自 2026-10 起逐步撤下 leaf 包的 MINGW64 构建，gtk4、libadwaita、gtksourceview5 等已无 mingw64 版本，构建因此切到官方建议的 UCRT64。便携包顶层目录随之由 `mingw64` 变为 `ucrt64`，启动方式变为 `ucrt64\bin\setzer.bat`，README 与打包文档同步更新。

- **测试**：新增 20 余个无界面回归测试模块/用例覆盖上述动画偏好、gutter 缓存、滚动节流与热路径调度，并加入源码扫描守卫防止 `notify::width` 死连接写法回流。

### Improvements

- **feat**: Add a "Reduce animations" preference (Preferences → Appearance, off by default). It turns off sidebar and preview sliding, crossfades, revealer expands, the sidebar list-scroll jump animation and the SyncTeX highlight fades. Window and dialog open/close animations are untouched — `Adw.OverlaySplitView` exposes no transition duration, so `gtk-enable-animations` is only flipped for the duration of the synchronous show/hide call and restored immediately.
- **fix**: Sidebar toggle no longer stutters, and gutter line numbers no longer lag one frame behind the text or briefly disappear. The gutter overlay was being served a stale render node, its surface cache could publish a half-drawn block, and mid-reflow offsets were estimated. Also fixes silently dead `notify::width`/`::height` connections (GTK4 widgets have no such properties) that kept sticky scroll and multi-cursor overlays from ever recomputing.
- **perf**: Removed redundant recomputation and repainting on typing/scrolling hot paths — incremental per-block spellchecking, preview fade only redraws on change, page-size caching with callback delivery instead of polling, narrowed structure-page and stats refresh scope, mtime-cached user snippets.
- **feat**: Status bar now shows the last build result of the root document as plain text and opens the build log on click.
- **i18n**: Translated 160+ backlog entries across all seven languages; untranslated count per language is now 44 (the language-picker autonyms, untranslated by design). POTFILES was stale and had never extracted 81 strings.
- **Windows portable build moved to MSYS2 UCRT64**: MSYS2 has been dropping MINGW64 builds of leaf packages since 2026-10, and gtk4, libadwaita and gtksourceview5 no longer ship a mingw64 variant, so the build now uses the recommended UCRT64 environment. The portable package's top-level directory changes from `mingw64` to `ucrt64`; the launcher is now `ucrt64\bin\setzer.bat`. README and packaging docs updated accordingly.
- **test**: Added headless regression coverage for the animation preference, gutter cache, scroll throttling and hot-path scheduling, plus a source-scan guard against the dead `notify::width` pattern.

---

## v85 — 2026-10-02

### 主要改进

- **修复多处运行时崩溃**：本批崩溃均由新引入的静态检查流程发现，属单元测试覆盖不到的 GTK 运行路径——偏好设置快捷键捕获按下任意键即崩（缺 Gdk 导入）；构建日志行右键菜单弹出即崩（`GdkRectangle` 不是 PyGObject 暴露的名字，应为 `Gdk.Rectangle`）；取消「保存构建日志」对话框即崩（`except GLib.Error` 未导入 GLib）；AI 修复发送后执行阶段崩（`agent_runner` 为函数局部导入不跨方法共享，提升为模块级导入）。

- **修复解释器缺失弹窗无法操作**：latexmk 缺失时弹窗没有任何按钮也无法可靠关闭；现两个分支共用「取消 / 前往偏好设置」响应组。

- **修复预览分段控件全灭态判断**：`Adw.ToggleGroup` 未选中时 `get_active()` 返回 `G_MAXUINT` 而非负数，原来的 `active < 0` 兜底永不成立；改为按档位数判界，恒有一档亮着。

- **恢复失焦时关闭 undo 分组**：document controller 中 `_on_focus_leave` 被后置的空占位实现静默覆盖，删除占位后「切走再切回时 Ctrl+Z 不再作用于上一段连续输入」的行为恢复生效。

- **代码清理**：93 个文件清理未使用导入与未用局部变量；测试中行内 `open()` 改 with 语句消除 ResourceWarning，文档字符串加 r 前缀消除 SyntaxWarning；全仓库通过 `ruff check` 零告警。

### Improvements

- **fix**: Preference shortcut capture no longer crashes on any keypress (missing `Gdk` import).
- **fix**: Build log crashes fixed — row context menu popup (`GdkRectangle` → `Gdk.Rectangle`), cancelling "Save log" (unimported `GLib.Error`), and the AI-fix execute step (`agent_runner` hoisted to a module-level import).
- **fix**: Interpreter-missing dialog shares its Cancel / Go-to-Preferences responses across both branches; the latexmk branch previously produced a buttonless dialog that could not reliably be closed.
- **fix**: Preview segmented control now handles the "no active toggle" state (`G_MAXUINT`, not negative) by falling back per toggle count.
- **fix**: Focus-leave closes the undo group again (an empty stub overriding the real implementation was removed).
- **refactor**: Removed unused imports and locals across 93 files; tests use with-open and raw docstrings (no more ResourceWarning/SyntaxWarning); the repo passes `ruff check` with zero warnings.

---

## v84 — 2026-09-28

### 主要改进

- **新增 TikZ 片段实时预览**：预览面板新增「片段预览」模式，实时渲染选中的 TikZ 代码；整篇 PDF 预览与片段预览通过工具栏分段控件一键切换。

- **新增数学公式悬停预览**：在编辑器中悬停数学公式即可看到渲染预览，并修复了悬停时的闪烁、改用同心圆角并以 2 倍清晰度显示。

- **新增 chktex 实时 lint 集成**：编辑时实时检查 LaTeX 常见语法与排版问题，即时提示。

- **新增智能引号与上下标自动花括号**：输入引号、上下标时自动补全/包裹花括号，减少手误。

- **新增固定/取消固定文档标签页**：可固定常用文档标签页，便于在多文档间切换时保持常用文件常驻。

- **新增标签页未使用/重复 label 检查**：侧栏可检测文档中未引用或重复的 `\label`，帮助清理。

- **预览与侧栏面板切换统一为分段控件**：预览/帮助两工具栏与侧栏 Document Structure / Symbols 面板切换，全面改用 libadwaita `Adw.ToggleGroup` 图标档位（当前档高亮、单击直达），移除原先「图标显示目标面板」的互斥单按钮；默认侧栏面板改为 Document Structure。

- **Fit to Width 按钮按下态**：预览 fit_to_width 模式下该按钮显示按下态，状态更直观。

- **修复点击 PDF 目录跳到下一页**：修正 PDF 目录跳转目标偏移一页的问题。

- **修复行号列顶部细亮条**：消除行号列顶部未绘制的细亮条瑕疵。

- **构建系统回退提示**：latexmk 缺失时自动回退构建并给出针对性提示，便于排查环境。

- **图标与资源精简**：替换多处按钮图标、精简 SVG 资源并调整渐变透明度。

- **翻译与 About 完善**：include-bibtex 样式选择改用分段控件（样式名明确不翻译）；About 页面补全贡献者署名并修复 po 数据损坏。

### Improvements

- **feat**: TikZ snippet live preview in the preview panel, switchable with full-PDF preview via a segmented control.
- **feat**: Math formula hover preview in the editor (flicker-free, concentric rounded corners, 2× display).
- **feat**: Real-time chktex lint integration while editing.
- **feat**: Smart quotes and automatic braces around sub/superscripts.
- **feat**: Pin/unpin document tabs.
- **feat**: Detect unused or duplicate `\label` entries in the sidebar.
- **refactor**: Unified preview/help and sidebar panel switching onto libadwaita `Adw.ToggleGroup` segmented controls (active state highlighted, one-click navigation), replacing the old mutually-exclusive single button; default sidebar page is now Document Structure.
- **feat**: Fit to Width button shows a pressed state in fit_to_width mode.
- **fix**: PDF table-of-contents links jumping to the next page.
- **fix**: Thin bright line at the top of the line-number gutter.
- **fix**: Build system falls back gracefully with a targeted hint when latexmk is missing.
- **style**: Replaced several button icons, trimmed SVG assets, adjusted gradient opacity.
- **i18n**: Include-BibTeX style selection moved to a segmented control (style names explicitly untranslated); About page contributor credits completed and corrupted po data fixed.

---

## v83 — 2026-09-18

### 主要改进

- **全语言翻译补全至事实上的 100%**：zh_CN（43 条）、zh_TW 与 de/es/fr/it/pt_BR（各 57 条）补全 v82 引入却遗漏翻译的字符串，覆盖 appdata 元数据与 fork 更新日志（23 条）、LaTeX 宏包描述（`general.xml` 片段如 amsfonts/braket/geometry，19 条）、AI 报错与设置文案以及整应用缩放（14 条）三类；`\url{..}` 的双反斜杠变体一并补译。各语言用词跟随该语言 po 既有术语风格（如 zh_TW 的「偏好設定/建置/重設」、pt_BR 的 Preferências、it 的 Impostazioni），44 条语言名 autonym 按设计保持原语言不译。

- **应用图标书页边缘接缝修复**：修正 `data/org.cvfosammmm.Setzer.svg` 中书页边缘出现的浅色接缝，图标在小尺寸与深色背景下过渡更平滑。

### Improvements

- **i18n**: Filled in the strings introduced by v82 that had been left untranslated — zh_CN gained 43 entries and zh_TW plus de/es/fr/it/pt_BR 57 each — covering appdata metadata and the fork changelog (23), LaTeX package descriptions from `general.xml` such as amsfonts/braket/geometry (19), and AI error/settings text along with app-level zoom strings (14). The double-backslash `\url{..}` variant was translated as well. Wording follows each language's existing po terminology (e.g. zh_TW's 偏好設定/建置/重設, pt_BR's Preferências, it's Impostazioni); the 44 language-name autonyms stay untranslated by design, so all 7 languages are now effectively at 100%.

- **fix**: Removed the light seam along the page edges of the application icon (`data/org.cvfosammmm.Setzer.svg`), so it blends cleanly at small sizes and on dark backgrounds.

---

## v82 — 2026-09-17

### 主要改进

- **应用级界面缩放（Ctrl+加/减/0）**：三个快捷键由「仅缩放编辑器字号」升级为整个应用界面缩放，走 `gtk-xft-dpi`（与 GNOME 文本缩放同源机制），菜单、标签、按钮、编辑器等全部文字随动，跨重启持久化；新增离散阶梯纯逻辑模块（1.1^k，约 51%–236%，in/out 索引互逆，杜绝浮点漂移）与恰好 100% 时不触碰系统设置的接管语义。图标与编辑器字号同步随动：新增 `helpers/zoom_css.py` 按倍率生成镜像样式表（穷举 libadwaita/libgtk 全部 `-gtk-icon-size` 字面值，运行时自动抽取自研样式），帮助页 WebKit 注入样式同步乘入倍率；编辑器字号缩放保留给 Ctrl+滚轮，与应用缩放两轴正交可叠加。另为 `UIZoomManager` 增加惰性自举机制，修复入口脚本陈旧时缩放功能静默失效。

- **全新应用图标与符号图标体系**：应用图标更换为更贴合应用定位的书籍造型新设计（整体缩放到 93% 并保持 128×128 画布尺寸）；新增按 HIG 自主图标提炼的 16×16 `org.cvfosammmm.Setzer-symbolic.svg`（圆盘 + 菱形镂空 + 后方方块，支持主题着色），欢迎页空状态图标随之更换。

- **SyncTeX 反向同步跳转对齐视口居中**：按住 Ctrl 从 PDF 点回源码时，目标行由「最小可见化滚动」改为垂直居中对齐，跳转位置更醒目（文档首尾由 Gtk 自动夹紧）。

- **稳定性与内存优化**：修复文档统计侧栏空闲时持续刷新的循环；构建完成后延迟 3 秒调用 `malloc_trim` 归还 glibc 空闲页，解决构建后 RSS 居高不下；预览侧栏动画期间保留旧纹理作占位、新尺寸渲染完成后再替换，消除白屏；子进程输出解码改为 UTF-8 → 系统 preferred encoding → `errors='replace'` 三级容错，修复中文 Windows 上 SyncTeX 出错走 cp936 代码页导致的后台线程崩溃。

- **AI Fix 错误提示与工具选择修复**：拆分「未配置 executable」与「系统上不可用」两类错误提示并分别指引去 Preferences 配置或检查 PATH；新增 `resolve_tool_config` 共享工具选择逻辑（优先 active tool，不可用时自动挑选首个可探测工具），修复第一个工具不可用时仍被选中、组装完 prompt 才报错的问题，标题栏终端按钮与 Build Log 入口同步受益。

- **翻译质量与语言切换修复**：新增 `po/sync-po.sh` 同步脚本（`--no-fuzzy-matching` 杜绝 fuzzy 错配、`--check` 模式接入 CI 校验），es/it 补译至 100%，修正 zh_CN 存量 fuzzy 错配与未译条目，全部 7 种语言达 100% 翻译率、零 fuzzy、零 obsolete；修复开发模式下界面语言切换不生效（locale 查找路径改为指向构建目录 `po/`，无需先 `meson install`）。

### Improvements

- **feat/fix**: App-level UI zoom on Ctrl+Plus/Minus/0 via `gtk-xft-dpi` (same mechanism as GNOME text scaling): all text — menus, tabs, buttons, editor — scales together and persists across restarts. New discrete 1.1^k ladder (~51%–236%) with invertible in/out indices to eliminate float drift, and takeover semantics that leave system settings untouched at exactly 100%. Icons and editor font now follow the zoom via a generated mirror stylesheet (`helpers/zoom_css.py`, exhaustively covering libadwaita/libgtk `-gtk-icon-size` literals and auto-mirroring custom styles); the WebKit help panel multiplies the factor into its injected style sheet. Editor font zoom moves to Ctrl+wheel and stays orthogonal to app zoom. A lazy bootstrap in `UIZoomManager` fixes zoom silently failing with a stale entry script.

- **feat/style**: Brand-new book-style application icon (scaled to 93% within the 128×128 canvas) plus a new HIG-derived 16×16 symbolic app icon (disc + diamond cutout + backing square, theme-tintable); the welcome screen's empty state now uses it.

- **feat**: SyncTeX reverse sync (PDF → source) now centers the target line in the editor viewport instead of minimally scrolling it into view.

- **fix/perf**: Stop the idle refresh loop of the document-stats sidebar; call `malloc_trim` after builds (3 s delay) so glibc returns free pages, keeping RSS down after long compile sessions; keep the previous preview texture during sidebar resize animations to eliminate white frames; and decode build/sync subprocess output with a three-tier fallback (UTF-8 → preferred encoding → `errors='replace'`), fixing a background-thread crash on Chinese Windows where synctex errors arrive in cp936/GBK.

- **fix**: AI Fix now distinguishes "no executable configured" from "not available on this system" with targeted guidance for each, and a shared `resolve_tool_config` helper picks the first available agent tool instead of blindly defaulting to `tools[0]`.

- **i18n/fix**: New `po/sync-po.sh` workflow (no-fuzzy merging, stable ordering, `--check` mode wired into CI) brings all 7 languages to 100% translation with zero fuzzy/obsolete entries — es and it filled in manually, zh_CN mismatched fuzzy translations corrected; dev-mode language switching now works by pointing gettext at the build directory's compiled `.mo` files, no install step required.

---

## v81 — 2026-08-31

### 主要改进

- **预览面板文字选择与放大镜工具栏**：预览画布新增文字拖选高亮（光标变 I-beam，拖选自动归整到 glyph 边界，复用 GTK 文本复制流程），并在画布浮层基于浮点字形框精修消除与文字的错位；工具栏新增放大镜开关（Gtk.Fixed 定位修复画布 margin 溢出，画布侧支持打开后跟随真实 PDF、编译期间保持显示上一次编译结果）。预览渲染管线同步引入 draft 低分辨率兜底：单个耗时 > 200 ms 或有更高优先级构建在飞时自动降级到 draft，单帧端到端耗时 ~1650 ms → ~120 ms。

- **多光标编辑转正与列选拖动体验收紧**：多光标编辑从实验性开关移除，改用分级门控（列选拖动阈值收紧、补齐 drag-end 抖动点击兜底，回归测试覆盖取消/拖出窗口/未触发修饰键三条边界），并修复多光标模式下的快捷键与交互残留问题。

- **AI 设置整合与「在终端中打开 Agent」快速入口**：AI 相关设置从独立页迁移到 General 页并更名为 AI Settings（含重排各页设置分组顺序、修复重置取消路径 NameError、阻止 ComboRow 重建冲掉用户保存的 active agent tool）。主窗口标题栏新增「在终端中打开 Agent」快速入口（裸启动 AI Fix 配置的 Agent CLI，不预填 prompt，工作目录 = 活动 LaTeX 文档所在目录），welcome 模式下隐藏避免空文档误操作。

- **Git 集成：行级 diff 标记与侧栏面板（#216 #443）**：编辑器 gutter 实时显示当前文件的增删行标记，Git 侧栏面板提供仓库状态浏览，配合已有的提交流程形成完整回路；偏好页 Git 面板 subtitle 裸 `&` 改为 Pango 实体 `&amp;`，翻译文件同步更新（git 信任对话框 msgstr 结尾换行对齐）。

- **标签页 / 工作区关闭协议回归与编辑器稳定性收尾**：关闭协议增加视图成员检测与 TabView `page_belongs_to_this_view` 契约修复，幽灵标签页与 `Adwaita-CRITICAL` 警告消除；未保存标签页的 Cancel/Esc 不会再误关；标题栏预览按钮跟随面板真实状态；旧 worker 被新构建取代后不再继续执行残留任务；搜索 Replace 按钮判定统一由 `_current_match` 提供并适配 `GtkSource` SearchContext 四元组返回值；预览期间避免文字选择高亮与文字错位。

### Improvements

- **feat**: Preview canvas gains native text selection (I-beam cursor, drag-to-select snapped to glyph rectangles, GTK copy on highlight) and the canvas overlay is repositioned via `Gtk.Fixed` to stop margin overflow. The preview toolbar now has a magnifier toggle; the canvas keeps showing the previous build while a new compile is running. The render pipeline adds a draft low-resolution fallback — frames slower than 200 ms or with a higher-priority build in flight automatically downgrade to draft, taking end-to-end per-frame from ~1650 ms down to ~120 ms.

- **feat/refactor**: Multi-cursor editing is promoted out of the experimental gate into a tiered-gating default. The column-select drag threshold is tightened, a drag-end jitter-click fallback is added, and regression coverage now includes cancel / drag-out-of-window / missing-modifier edge cases. Latent shortcut and interaction glitches in multi-cursor mode are fixed.

- **feat/refactor/fix**: AI settings move from a dedicated page into General under the new name "AI Settings"; preference group order is rebalanced across all pages, the reset-cancel `NameError` is fixed, and `ComboRow` rebuilds no longer wipe the user's saved active agent tool. A new "Open AI agent in terminal" entry appears in the main headerbar (bare-launch of the AI-Fix-configured agent CLI with no pre-filled prompt, working directory = active LaTeX document), and is hidden on the welcome page so an empty document can't trigger it.

- **feat/fix/i18n**: Git integration adds per-line diff markers in the editor gutter and a sidebar repository panel, completing the loop with the existing commit flow alongside #216 / #443. The Git preferences panel's subtitle now escapes a bare `&` as Pango entity `&amp;`; the trust-dialog msgstr trailing newlines are aligned, and translation files are refreshed.

- **fix**: The tab-close protocol grows view-membership detection plus the `page_belongs_to_this_view` TabView contract fix, killing ghost tabs and the `Adwaita-CRITICAL` warnings. Cancel/Esc on unsaved tabs no longer accidentally dismisses them; the headerbar preview button now follows the panel's real state; superseded build workers stop running leftover tasks. The search Replace button is sourced from `_current_match` and adapted to `GtkSource`'s 4-tuple `SearchContext` return; text-selection overlays in the preview no longer drift off the glyphs.

---

## v80 — 2026-08-27

### 主要改进

- **修复全套件运行时 5 个实时持久化测试的既有污染失败**：`test_settings_realtime_persistence.py` / `test_workspace_realtime_persistence.py` 假设 `conftest_stub` 的伪 GLib 生效，但 pytest 收集阶段字母序靠前的测试（test_cite_optional_arg、test_code_folding_programmatic_load、test_latex_db_error_flag、test_matrix_generator）会先加载真实 gi，使桩让位——被测代码经真实 `timeout_add` 登记的 source id 与测试重置的假 `_sources` 字典对不上，产生 `KeyError`。现两个测试文件不再依赖环境中 GLib 的身份：新增 `conftest_stub.make_glib_stub()` 工厂，setUp 构建独立桩实例并注入调用点（settings 经 `patch.object(settings_module, 'GLib', …)`；workspace 注入 AST 提取函数共享的 globals 字典），断言同步指向私有桩。全套件从 574 passed + 5 failed 恢复为 **579 passed**。

- **Include BibTeX file 对话框标准化为 libadwaita 组件**：两个样式选择器由 linked `Gtk.ToggleButton` 组改为 `Adw.ComboRow`；natbib 选项由 `Gtk.CheckButton` 改为 `Adw.SwitchRow`（外包 `Adw.PreferencesGroup` boxed list）；标题栏裸 `Gtk.Label` 换成标准 `Adw.WindowTitle`。控制器信号相应迁移：`toggled` → `notify::selected` / `notify::active`（编程式 set 同样触发、且仅在值变化时触发，语义对齐）。顺带修复重构中样式预览图丢失的问题——`Gtk.Stack` 未填充任何 `Gtk.Picture` 子项，`set_visible_child_name()` 会告警且预览区空白，现于视图构造时按内部样式 id 顺序补齐（5 + 4 张）。AI Fix 发送前预览弹窗同步处理：「此项目不再提示」复选框 → `Adw.SwitchRow`（说明文字从 tooltip 移至标准 `subtitle` 槽位，属性更名 `dont_ask_check` → `dont_ask_switch`）。

- **文献管理器条目编辑表单标准化为 libadwaita 组件**：由手拼「`<b>`粗体 Label + `Gtk.Entry`」竖排堆叠 ×23 字段改为 `Adw.PreferencesGroup`（boxed list）+ `Adw.EntryRow`（原 placeholder 提示语转 tooltip 保留），与同文件 Insert Citations 区及偏好页行风格一致；多行自由字段编辑器按本文件 chips_row 惯例嵌入 `Adw.PreferencesRow`；底部 Cancel/Save 按钮改用标准 `Gtk.ActionBar`；删除失效的 `_labeled_widget()` 帮助方法。右键字段菜单的 target 判定从 `Gtk.Entry` 放宽到 `Gtk.Editable`（覆盖 EntryRow），并顺带修复两个存量 bug：`_field_replace_text` 误把区间终点当长度传给 `delete_text()`（选区起点非 0 时少删字符、残留中间文本）；无选区时 `Adw.EntryRow.get_selection_bounds()` 返回空元组导致解包崩溃（旧 `Gtk.Entry` 返回 `None`，现统一按真值判断）。

- **项目构建设置对话框全面标准化为 libadwaita 组件**：由 `Adw.Window` + 手拼头部/底部按钮条改为 `Adw.Dialog`（复用 `DialogView` 基类：`Adw.HeaderBar` + `Adw.ToolbarView`，Cancel/Save 入标题栏）；表单行改用 `Adw.EntryRow` / `Adw.SwitchRow` / `Adw.ComboRow`（新增 `TextComboRow`/`IdComboRow` 两个薄适配子类，保持控制器侧 ComboBoxText 风格 API 不变）；三个确认弹窗从已废弃的 `Adw.MessageDialog` 迁移到 `Adw.AlertDialog`。顺带修复未配置过的项目打开该对话框即崩溃的问题（`load_profiles()` 的全 None 占位 profile 触发 `tuple(None)`）。

### Improvements

- **refactor**: Standardize the Include BibTeX file dialog on libadwaita widgets — both style pickers move from linked `Gtk.ToggleButton` groups to `Adw.ComboRow`s; the natbib option becomes an `Adw.SwitchRow` inside an `Adw.PreferencesGroup` boxed list; the bare headerbar `Gtk.Label` title becomes a standard `Adw.WindowTitle`. Controller wiring migrates from `toggled` to `notify::selected` / `notify::active`, which fire on programmatic updates and only on actual value changes — semantics fully aligned. Also fixes preview pictures lost in the rework: the `Gtk.Stack`s had no `Gtk.Picture` children, so `set_visible_child_name()` warned and the preview area stayed blank; they are now populated at view construction in internal style-id order (5 + 4 images). The AI Fix send-preview dialog gets the same treatment: the "Don't ask again" check button becomes an `Adw.SwitchRow` (explanation moved from tooltip to the standard `subtitle` slot; attribute renamed `dont_ask_check` → `dont_ask_switch`).

- **fix**: Make the two realtime-persistence test files immune to GLib identity in the environment. They assumed the `conftest_stub` fake GLib was active, but during full-suite collection, alphabetically earlier tests (`test_cite_optional_arg`, `test_code_folding_programmatic_load`, `test_latex_db_error_flag`, `test_matrix_generator`) load the real gi first, so the stub stands down — production code then registered timers via real `timeout_add` while assertions looked into a freshly reset fake `_sources` dict, raising `KeyError`. Both files now build an isolated stub per test via the new `conftest_stub.make_glib_stub()` factory and inject it at the call site (`patch.object(settings_module, 'GLib', …)` for Settings; the AST-extracted methods' shared globals dict for Workspace), with assertions pointed at the private stub. Full suite goes from 574 passed + 5 failed to **579 passed**.

- **refactor**: Rebuild the bibliography manager's entry-edit form on standard libadwaita widgets — the hand-built stack of bold labels + `Gtk.Entry` (×23 fields) is now an `Adw.PreferencesGroup` boxed list of `Adw.EntryRow`s (former placeholder hints kept as tooltips), matching the Insert Citations section and the preferences pages; the multi-line extra-fields editor follows the file's existing chips-row convention inside an `Adw.PreferencesRow`; bottom Cancel/Save buttons move to a standard `Gtk.ActionBar`; the dead `_labeled_widget()` helper is removed. The field right-click menu now targets `Gtk.Editable` (covers EntryRow), which also surfaces two latent fixes: `_field_replace_text` passed an interval length where `delete_text()` expects an end offset (under-deleted when a selection didn't start at 0), and no-selection `get_selection_bounds()` on `Adw.EntryRow` returns `()` instead of `None`, which crashed unpacking (now handled by truthiness check).

- **refactor**: Rebuild the project build configuration dialog on standard libadwaita widgets — `Adw.Dialog` via the shared `DialogView` base (`Adw.HeaderBar` + `Adw.ToolbarView` with Cancel/Save in the titlebar), `Adw.EntryRow`/`Adw.SwitchRow`/`Adw.ComboRow` form rows (thin `TextComboRow`/`IdComboRow` adapters keep the controller's legacy combo API unchanged), and `Adw.AlertDialog` replacing the deprecated `Adw.MessageDialog`. Also fixes a crash when opening the dialog for projects without an existing `build.json` (all-None placeholder profile hit `tuple(None)`).

---

## v79 — 2026-08-25

### 主要改进

- **修复新建文档 / 打开文件 / 会话恢复卡顿数秒的真正元凶**：每个 LaTeX 文档构造时都会重复注册 16 个窗口级全局快捷键加速器（实测每次注册阻塞 20-90ms，合计 0.6-2s，会话恢复 N 个文档重复 N 遍）。现改为应用启动时一次性注册，键位偏好变更时重新注册并即时全局生效（旧实现中已打开文档从不跟随新键位）。实测：`add_document` 从 ~1540ms 降至 ~1ms；连续打开 7 个文件（含一个 380KB 文档）共 ~220ms。
- **大幅优化打开文件 / 新建文档 / 会话恢复的加载耗时**（此前大文档可达数秒）：
  - 消灭双重全文解析：程序化读盘时抑制 parser 防抖调度，`set_text` + 显式 `initial_parse` 只触发一次 `finished_parsing`，所有下游观察者（代码折叠、粘性滚动、结构侧栏等）不再各执行两遍。
  - 修复代码折叠展开风暴：解析更新后只对真正失配且处于折叠态的区域做展开操作，批量路径合并为一次 `folding_state_changed` 通知，消除 O(B²) 的逐区域全表扫描；程序化整篇载入（`last_edit=None`）显式走"原偏移匹配"分支——修复重载时用陈旧偏移平移导致折叠丢失/静默崩溃的问题，同内容重载现在完整保留折叠。
  - 新增回归测试 `test_code_folding_programmatic_load.py`（覆盖 last_edit=None 首开与同内容重载场景，headless 环境自动跳过）。
  - 粘性滚动章节可见性改为排序 + 栈式扫描一次预计算（含同行嵌套命令的平局语义），替代每章节沿父链全量回溯的 O(n²) 实现。
  - `.bib` 文献解析改用轻量正则提取条目 key，移除 bibtexparser 依赖：3000 条目实测从 ~4100ms 降至 <5ms，且不再在主线程 idle 中长时间冻结 UI。
  - 编码检测改用 chardet UniversalDetector 增量喂入、高置信度提前退出：检测结果与全量 detect 一致，超大非 UTF-8 文件实测 3MB 从 ~3200ms 降至 ~140ms。
  - 新增打开路径基准（benchmarks H5）：覆盖单次解析断言、打开端到端耗时随规模趋势、全折叠后重解析的折叠保留率。

### Improvements

- **perf**: Register LaTeX document-level global accels once at startup instead of per document (each registration blocked 20-90ms; ~0.6-2s per new/opened/restored document). `add_document` drops from ~1540ms to ~1ms; opening 7 files including a 380KB one takes ~220ms in total. Re-register on keybinding preference changes so all documents update immediately.
- **perf**: Eliminate double full-document parse on open/session-restore — suppress parser debounce scheduling during programmatic disk loads so `set_text` + explicit `initial_parse` emit exactly one `finished_parsing`; all downstream observers run once instead of twice.
- **perf**: Fix code-folding unfold storm — only actually-folded mismatched regions are unfolded, bulk operations batch a single `folding_state_changed`, removing the O(B²) rescan; programmatic whole-file loads (`last_edit=None`) now take an explicit offset-preserving match path, fixing silent crashes and fold-state loss on reload.
- **perf**: Precompute sticky-scroll section visibility with a sort + stack sweep (identical tie-breaking for same-line nesting), replacing the per-section O(n²) parent-chain walk.
- **perf**: Replace bibtexparser with a lightweight regex entry-key extractor (~4100ms → <5ms for 3000 entries) and drop the dependency from packaging, CI, and docs; also make `LaTeXDB.get_file_dict` reachable as a static method.
- **perf**: Feed chardet via UniversalDetector with early exit at high confidence — identical results to full detection, 3MB non-UTF-8 detection ~3200ms → ~140ms.
- **bench**: Add open-path benchmark (H5) covering single-parse assertion, end-to-end open scaling, and fold-state preservation across reparse.

---

## v78 — 2026-08-24

### 主要改进

- **新增矩阵创建对话框（#152）**：仿照插入表格对话框实现，提供 pmatrix、bmatrix、Bmatrix、vmatrix、Vmatrix、matrix、matrix* 共 7 种 amsmath/mathtools 矩阵环境；支持自定义行数/列数（1–20）、matrix* 对齐方式（居中/左/右）；空单元格渲染为编辑器占位符，插入后可通过 Tab 键依次填写。所需 amsmath / mathtools 包会自动添加到文档中。入口包括对象菜单、命令面板和可配置快捷键。
- **新增原生命令面板**：基于 GTK4 构建，支持 Ctrl+Period 快捷键唤起；可搜索全部菜单命令、显示最近使用和可用快捷键；通过键盘选择结果并直接执行。
- **新增 LaTeX 实时拼写检查与词表管理**：支持防抖式实时检查、拼写错误波浪线提示、替换建议、会话忽略和用户词典持久化；能够识别 LaTeX 命令、数学环境、引用与路径，避免误报。
- **新增原生 LaTeX 表格生成器**：提供完整的表格对话框，支持多行多列网格编辑、单元格合并与拆分、表格样式（Plain rules / Booktabs）、长表格（longtable）跨页支持、导入/粘贴 TSV/CSV 数据；插入后可自动添加所需宏包。
- **新增用户自定义 LaTeX 代码片段**：允许用户创建、编辑和删除自定义的 LaTeX 片段，在命令面板和符号面板中可搜索并插入。
- **新增文献管理器**：支持创建和管理 `.bib` 文件，提供条目类型选择、字段编辑和导入/导出功能。
- **新增文献格式化（#229）**：文献管理器对话框新增 "Format Bibliography" 按钮，可将 `.bib` 文件中的所有条目重写为统一风格——字段按规范顺序排列、等号对齐、缩进统一；注释、`@string`/`@preamble`、条目顺序及所有条目外内容逐字节保留；裸宏值（如 `month = jun`）保持原样不被加大括号。改写前需确认，文件在 Setzer 中打开时可通过撤销栈回退。
- **新增插入图片对话框**：支持从文件或剪贴板插入图片，保存常用设置，并为关键控件补充工具提示；未保存文档会先提示保存以获取目标目录。
- **增强文档向导**：改进文档类型页面布局与模板选择器；新增 scrlttr2 信头字段、KOMA 信函模板选项（#170）和 Beamer 主题搜索功能；支持窄窗口自适应布局；新增用户自定义文档模板；在文档创建前显示待确认信息。
- **增强文档大纲**：显示章节编号，支持附录和计数器，新增 Beamer 帧导航；修复嵌套章节标题解析和短文档块保护。
- **增强导航与粘性滚动**：为诊断信息目标（标签、引用、待办）保留上下文并居中显示；修复粘性滚动标题下方的上下文保留和阅读边距。
- **优化编辑器滚动、行号栏与粘性滚动**：以 FrameClock 驱动惯性滚动；改进行号栏离屏缓存、HiDPI/分数缩放下的文字与图标清晰度，以及粘性滚动的行高和绘制一致性。
- **新增直接打印功能**：替换打印对话框为直接调用 Gtk.PrintJob 打印，简化打印流程。
- **新增预览 PDF 外部监控**：当 PDF 文件在外部被修改时自动检测并更新预览。
- **支持 TeX 魔术注释**：允许通过魔术注释指定编译引擎和命令。
- **刷新首次运行教程**：重新设计初次运行引导界面，提供更好的入门体验。
- **新增交互式示例项目**：提供可写的示例项目副本和高级功能导图，方便新用户快速了解编辑器功能。
- **继续列表项输入**：按 Enter 时自动插入新 `\item`，无需手动输入。
- **改善常用交互与界面细节**：打开文件时默认定位到当前活动文档目录；优化自动补全背景、预览菜单、搜索展开图标和光标滚动行为。
- **修复构建、同步与文档处理稳定性问题**：修复正向/反向同步与构建中止冲突、非 LaTeX 文档导致的属性错误和构建挂起，以及文本编辑后的迭代器失效问题。
- **修复预览面板样式**：调整预览卡片宽度、圆角和间距以保持视觉一致性。
- **修复自动保存恢复**：在恢复的文件名中转义 Markup 字符，防止 XML 解析错误。
- **修复编辑器折叠**：调整折叠符号居中逻辑和图标尺寸。
- **修复命令面板样式**：使用扁平列表样式并修复空状态显示。
- **修复自动补全**：修复 preamble 过滤未生效问题并预计算命令基础名；修复补全弹窗背景透明问题。
- **修复插入图片对话框**：在粘贴图片前先提示保存未保存文档。
- **修复 LaTeX 数据库崩溃**：修复未初始化文件的解析崩溃。
- **建立跨平台打包与发布支持**：新增 Debian、Windows x64 和 macOS Apple Silicon 自动打包；Windows 与 macOS 包内置 Adwaita symbolic 图标主题，保证非 GNOME 平台上的图标一致性；同时加入持续集成测试。
- **重构偏好设置**：将 LaTeX 代码片段折叠到编辑器页面；将实验性功能设置移至编辑器页面。
- **重构构建日志对话框**：替换 GLib 排序为 Python 内置排序，添加错误/警告/badbox 类型过滤器，优化行激活跳转逻辑。
- **更新翻译与文档**：补全中文、德语、西班牙语及繁体中文翻译；更新 README 项目名称与仓库引用；更新版权声明。

### Improvements

- **feat**: Add Insert Matrix dialog (#152) — 7 amsmath/mathtools matrix environments (pmatrix, bmatrix, Bmatrix, vmatrix, Vmatrix, matrix, matrix*), adjustable rows/columns (1–20), column alignment for matrix*. Empty cells render as • placeholder for Tab navigation. Required packages added automatically.
- **feat**: Add native GTK4 command palette — Ctrl+Period to invoke, searchable across all menu commands, shows recently used and available shortcuts, keyboard-selectable results.
- **feat**: Add real-time LaTeX-aware spellchecking with debounced diagnostics, replacement suggestions, session ignore, persistent user dictionaries, and exclusions for commands, math, citations, and file paths.
- **feat**: Add native LaTeX table generator dialog — full grid editing, cell merges, plain/booktabs styles, longtable support, TSV/CSV import/paste.
- **feat**: Add user-defined LaTeX snippets — create, edit, and delete custom snippets searchable in the command palette and symbols panel.
- **feat**: Add bibliography manager for creating and managing .bib files with entry type selection, field editing, and import/export.
- **feat**: Add bibliography formatting (#229) — a "Format Bibliography" button in the manager dialog rewrites all entries in a .bib file to a canonical style: fields in a consistent order, aligned equals signs, uniform indentation. Comments, @string/@preamble, entry order, and everything outside entries are preserved byte-for-byte; bare macro values (e.g. month = jun) stay unbraced. Requires confirmation and remains undoable via the undo stack when the file is open in Setzer.
- **feat**: Add insert-image dialog with file and clipboard support, saved defaults, and improved control tooltips; prompt to save unsaved documents before pasting images.
- **feat**: Improve document wizard — better document-class page layout and template choosers, scrlttr2 letterhead fields, KOMA letter template options (#170), Beamer theme search, narrow-window adaptation, user document templates, and pending document creation confirmation.
- **feat**: Improve document outline — show section numbers, support appendices and counters, add Beamer frame navigation; fix nested section title parsing and guard against short blocks.
- **feat**: Improve navigation and sticky scrolling — preserve context for label, reference, and todo jumps with centering; fix sticky scroll reading margin and context below sticky headers.
- **perf**: Drive inertial scrolling with FrameClock; improve gutter off-screen caching, HiDPI/fractional-scaling text and icon rendering, and sticky-scroll line-height and drawing consistency.
- **feat**: Replace print dialog with direct Gtk.PrintJob printing.
- **feat**: Monitor externally changed PDFs for automatic preview updates.
- **feat**: Support TeX magic comments for specifying compile engine and command.
- **feat**: Refresh first-run tutorial with improved onboarding.
- **feat**: Add interactive example project with writable copies and advanced feature map.
- **feat**: Auto-continue LaTeX list items on Enter.
- **improvements**: Open the file chooser in the active document directory; refine autocomplete backgrounds, preview context menus, search disclosure icons, and cursor scrolling behavior.
- **fix**: Resolve forward/backward SyncTeX and build-cancellation conflicts, non-LaTeX document property errors and build hangs, and invalid iterators after text-buffer edits.
- **fix**: Match preview card width, rounded corners, and spacing.
- **fix**: Escape markup in autosave recovery file names.
- **fix**: Adjust gutter fold symbol centering and icon size; fix HiDPI/fractional-scaling line number and icon blurriness; fix gutter off-screen cache blank on upward scroll.
- **fix**: Use flat list style and fix empty state in command palette.
- **fix**: Fix preamble filtering not applying and precompute command base names in autocomplete; fix autocomplete popup background transparency.
- **fix**: Prompt to save unsaved documents before pasting images.
- **fix**: Fix LaTeX database parse crash on uninitialized files.
- **ci**: Add automated Debian, Windows x64, and macOS Apple Silicon packaging with continuous tests; bundle Adwaita symbolic icon theme for non-GNOME platforms.
- **refactor**: Fold LaTeX snippets into Editor page; move experimental feature settings into Editor page.
- **refactor**: Replace GLib sorting with Python built-in sorting in build log dialog; add error/warning/badbox type filter checkboxes; optimize row activation jump logic.
- **i18n/docs**: Complete all bundled translations (zh_CN, de, es, zh_TW); update README project name and repository references; update copyright notices.

---

## v77 — 2026-08-21

### 主要改进

- **更名为 NeoSetzer 并更新应用图标**：完成项目名称、仓库引用与版权信息迁移；重绘应用图标，简化图形结构并更新配色，使其在各类桌面环境中更清晰易辨。
- **新增 LaTeX 实时拼写检查与词表管理**：支持防抖式实时检查、拼写错误波浪线提示、替换建议、会话忽略和用户词典持久化；能够识别 LaTeX 命令、数学环境、引用与路径，避免误报。
- **新增插入图片对话框**：支持从文件或剪贴板插入图片，保存常用设置，并为关键控件补充工具提示。
- **补全 Ctrl+V 直接粘贴图片生成 figure（#439）**：编辑器内 Ctrl+V 探测到剪贴板图片时自动弹出插入对话框，默认包装完整 `figure` 环境并确保 `graphicx`；未保存文档会先提示保存以获取目标目录，避免插入崩溃。
- **优化编辑器滚动、行号栏与粘性滚动**：以 FrameClock 驱动惯性滚动；改进行号栏离屏缓存、HiDPI/分数缩放下的文字与图标清晰度，以及粘性滚动的行高和绘制一致性。
- **修复构建、同步与文档处理稳定性问题**：修复正向/反向同步与构建中止冲突、非 LaTeX 文档导致的属性错误和构建挂起，以及文本编辑后的迭代器失效问题。
- **改善常用交互与界面细节**：打开文件时默认定位到当前活动文档目录；优化自动补全背景、预览菜单、搜索展开图标和光标滚动行为。
- **建立跨平台打包与发布支持**：新增 Debian、Windows x64 和 macOS Apple Silicon 自动打包；Windows 与 macOS 包内置 Adwaita symbolic 图标主题，保证非 GNOME 平台上的图标一致性；同时加入持续集成测试。
- **更新翻译与文档**：同步中文、德语、西班牙语及繁体中文翻译，并更新项目说明与版权信息。

### Improvements

- **branding**: Rename the project to NeoSetzer; update repository references and copyright notices; redesign the application icon with a simplified structure and refreshed palette for clearer desktop presentation.
- **feat**: Add real-time LaTeX-aware spellchecking with debounced diagnostics, replacement suggestions, session ignore, persistent user dictionaries, and exclusions for commands, math, citations, and file paths.
- **feat**: Add an insert-image dialog with file and clipboard support, saved defaults, and improved control tooltips.
- **perf**: Drive inertial scrolling with FrameClock; improve gutter off-screen caching, HiDPI/fractional-scaling text and icon rendering, and sticky-scroll line-height and drawing consistency.
- **fix**: Resolve forward/backward SyncTeX and build-cancellation conflicts, non-LaTeX document property errors and build hangs, and invalid iterators after text-buffer edits.
- **improvements**: Open the file chooser in the active document directory; refine autocomplete backgrounds, preview context menus, search disclosure icons, and cursor scrolling behavior.
- **ci**: Add automated Debian, Windows x64, and macOS Apple Silicon packaging with continuous tests; bundle the Adwaita symbolic icon theme in Windows and macOS packages for consistent non-GNOME icon rendering.
- **i18n/docs**: Refresh Simplified Chinese, German, Spanish, and Traditional Chinese translations; update project documentation and copyright information.

---

## v76 — 2026-08-03

### 主要改进

- **重构构建日志对话框**：替换 GLib 排序为 Python 内置排序，添加错误/警告/badbox 类型过滤器，优化行激活跳转逻辑
- **新增主题快速切换器**：在汉堡菜单顶部添加主题切换控件，支持跟随系统/浅色/深色三种主题
- **重构自动补全弹窗**：替换 libadwaita boxed-list 为自定义样式，新增图标列与详情列，优化内边距与圆角
- **优化 gutter 绘制**：修复空白字符显示不生效、行号偏移与图标对齐问题，滚动时立即重绘消除帧滞后
- **重构弹窗与全屏逻辑**：统一弹窗调用方法，移除冗余轮询，新增全屏加载指示器，优化长操作用户体验
- **修复 Flatpak 配置**：修正 JSON 格式与安装路径配置
- **更新构建脚本**：规范 setzer.in 换行符，为安装脚本添加权限设置

### Improvements

- **refactor**: Replace GLib sorting with Python built-in sorting in build log dialog; add error/warning/badbox type filter checkboxes; optimize row activation jump logic
- **feat**: Add theme quick switcher to hamburger menu with system/light/dark modes
- **refactor**: Replace libadwaita boxed-list with custom CSS in autocomplete popup; add icon and detail columns; optimize padding and corner radius
- **fix**: Fix whitespace rendering not working, line number offset and icon alignment in gutter; immediate redraw during scroll to eliminate frame lag
- **refactor**: Unify popover call methods; remove redundant polling logic; add fullscreen loading indicator for long operations
- **fix**: Fix Flatpak manifest JSON formatting and libdir installation path
- **chore**: Normalize line endings in setzer.in; add install_mode permissions to setzer script

## v75 — 2026-07-31

### 主要改进

- **新增 Windows 平台原生支持**：移除 `pexpect` 依赖（Unix PTY 专用），改用跨平台 `subprocess` + 线程监控实现 LaTeX 构建进程管理；Windows 上自动设 `CREATE_NO_WINDOW` 避免弹出控制台窗口
- **修复路径解析跨平台兼容性**：将 6 处 `rsplit('/', 1)` 路径切分改为 `os.path.splitext(os.path.basename(...))`，修复 Windows 反斜杠路径下文件名提取失败；将 `+ '/' +` 字符串拼接改为 `os.path.join`；将 `BIBINPUTS` 环境变量分隔符从硬编码 `:` 改为 `os.pathsep`（Windows 用 `;`）
- **修复构建系统 GNOME 桌面集成的平台条件化**：`meson.build` 在 Windows 上跳过 `.desktop`/mime/metainfo/man 安装；新增 `setzer.bat.in` 启动器模板和 `scripts/setzer.dev.bat` 开发启动脚本
- **修复硬编码 Unix 路径**：`setzer.in` 中 `/usr/share/locale` 回退改为平台感知；`ai_fix/agent_runner.py` 中 `_which_on_host` 新增 Windows `Program Files` 路径探测，`TERMINAL_CHAIN` 新增 `wt`/`powershell`/`cmd` 终端支持
- **更新文档**：README（中英文）新增 Windows 安装/运行/打包章节、平台支持矩阵；移除已不再需要的 `python3-pexpect` 依赖声明

### Improvements

- **feat**: Add native Windows support — replace pexpect with cross-platform subprocess + thread-based process monitoring, add CREATE_NO_WINDOW flag on Windows to suppress console popups, add setzer.bat launcher and setzer.dev.bat dev script
- **fix**: Replace 6 `rsplit('/', 1)` path splits with `os.path.splitext(os.path.basename(...))` for Windows backslash path compatibility; replace `+ '/' +` string concatenation with `os.path.join`; replace hardcoded `:` BIBINPUTS separator with `os.pathsep`; make GNOME desktop integration (.desktop/mime/metainfo/man) conditional on non-Windows in meson.build; make hardcoded `/usr/share/locale` fallback platform-aware in setzer.in
- **feat**: Add Windows terminal support (wt/powershell/cmd) to TERMINAL_CHAIN in agent_runner.py; add Windows Program Files path probing in `_which_on_host`; replace `start_new_session=True` with `CREATE_NEW_PROCESS_GROUP` on Windows
- **docs**: Update README.md and README.zh-CN.md with Windows installation (MSYS2), running, and packaging sections; add platform support matrix; remove `python3-pexpect` from dependency list (no longer used)

---

## v74 — 2026-07-31

### 主要改进

- **重构构建系统与GTK4适配**：重构构建流程支持阶段追踪与UI展示，适配GTK4剪贴板API；修复构建误报成功、预览spinner卡死、子工具链错误未检测等问题
- **新增编译诊断高亮与会话恢复**：在编辑器边栏与整行背景显示编译错误/警告，支持悬停查看详情；会话恢复时校验诊断行号新鲜度避免错位
- **增强预览面板交互**：支持Ctrl+点击打开URI链接并添加悬停提示；新增逐页布局与页码徽章按钮，支持不等高页面精准跳转；修复深色模式页码徽章不可见、滚动条溢出圆角等问题
- **重构高亮与样式系统**：优化begin/end语法高亮透明度处理，避免污染缓存颜色；调整高亮颜色透明度防止过度饱和
- **新增撤销深度上限与构建日志按钮**：允许配置撤销步数上限避免撤销栈无界增长；新增标题栏构建日志副本按钮
- **新增文档语法高亮**：支持LaTeX \begin/\end语法高亮
- **修复符号页、侧边栏与编辑器问题**：移除收藏菜单项星号前缀；修复右键菜单与悬停预览冲突、侧边栏菜单无法点击、字体缩放锁死、文档切换样式残留等问题
- **更新文档、示例与翻译**：更新README与打包文档；调整示例文档日期排版与字体配置；更新截图资源与翻译文件

### Improvements

- **feat**: Add build stage tracking/UI display, build diagnostics highlighting with hover details and session restore freshness, Ctrl+click URI opening with toast, per-page layout with page indicator buttons, undo depth limit preference, headerbar build log toggle button, and LaTeX begin/end syntax highlight
- **fix**: Fix build false positive success, preview spinner stuck in building state, dark mode page badge invisible, scrollbar overflow rounded corners, symbol hover preview conflicting with context menu, sidebar context menu unclickable/open folder failed, font zoom percentage stuck, document switch style residue, and GTK4 API compatibility in multicursor/document controller
- **refactor**: Restructure build system with thread pool + idle callbacks; adapt GTK4 clipboard, multicursor, and document controller APIs; optimize highlight alpha and cache color handling
- **style**: Adjust highlight color alpha values to fix over-saturation
- **docs**: Update README and deb build docs for webkitgtk dependency; update example document date layout and remove monospace font config; add highlight alpha constant comments
- **chore**: Ignore .codebuddy directory; update translations; update screenshots

---

## v73 — 2026-07-30

### 主要改进

- **重构构建流程与剪贴板适配**：改用线程池+idle回调替换轮询模式，新增构建中止提示；适配GTK4剪贴板API
- **修复预览滚动与布局问题**：添加预览窗口垂直边距，修复页面贴边问题；调整PDF预览边框和背景配色逻辑
- **修复撤销重做与构建日志问题**：修复undo组异常和日志表头样式；修复重载文件后未触发自动构建的问题
- **新增撤销深度上限偏好**：允许用户配置 GtkSource.Buffer 的撤销步数上限（默认 200，0 为不限），避免超大文档撤销栈无界增长
- **修复GTK4控件兼容性**：修复打印对话框和文档属性对话框的GTK4 API调用
- **修复滚动事件重复处理**：消费滚动事件避免ScrolledWindow重复执行平移操作
- **新增文档属性构建选项覆盖开关**：统一控制单个文档的构建设置是否使用全局默认值
- **新增首次运行教程打开示例文档按钮**：匹配欢迎页面入口
- **AI修复提示词增强**：在提示词中包含LaTeX引擎信息
- **更新示例文档**：新增AI相关功能说明，优化代码块显示样式
- **更新翻译文件**

### Improvements

- **refactor**: Restructure build system with thread pool + idle callbacks; adapt GTK4 clipboard API
- **fix**: Add vertical padding to document preview layout; adjust PDF preview border and background color logic
- **fix**: Fix undo group exception and build log header style; fix auto-build not triggering after file reload
- **feat**: Add undo depth limit preference (default 200, 0 = unlimited) to cap GtkSource.Buffer's undo stack for large documents
- **fix**: Fix GTK4 control API compatibility in print and document properties dialogs
- **fix**: Consume scroll events to prevent duplicate handling in ScrolledWindow
- **feat**: Add build option override master switch in document properties
- **feat**: Add open example document button in first-run tutorial
- **feat**: Include LaTeX engine info in AI fix prompts
- **docs**: Update example document with AI feature descriptions
- **chore(i18n)**: Update translations

---

## v72 — 2026-07-30

### 主要改进

- **新增全局异常处理器**：覆盖主线程(sys.excepthook)、子线程(threading.excepthook)与 GLib 回调，避免未捕获异常导致静默崩溃
- **新增首次运行教程**：首次启动时自动展示引导界面，帮助新用户快速上手
- **新增导出 PDF 功能**：支持将构建后的 PDF 另存到其他位置（仅副本，不修改源文件关联）
- **新增书签系统**：支持切换、跳转（上一个/下一个）和清除书签，提升长文档导航效率
- **新增代码折叠操作**：支持一键折叠/展开全部代码块
- **新增缩进控制**：支持增加/减少缩进（Indent/Outdent）
- **新增多光标编辑**：支持选择下一个/所有匹配项、添加上下光标等高级编辑能力
- **增强预览面板交互**：支持右键菜单进行旋转、复制文本/图片、保存图片、PDF 内搜索、显示源码、重新着色、打印等操作
- **增强标签页右键菜单**：支持跳转到定义、复制引用标签、查找所有引用
- **新增全屏模式切换**：通过动作切换全屏状态
- **重构构建系统**：简化架构，移除冗余查询循环与轮询逻辑；修复构建日志无法持久化的问题（恢复 parse_result 方法）
- **构建日志增加阶段标识**：区分 LaTeX 与 BibTeX 阶段的错误/警告/坏盒子条目
- **修正窗口状态保存**：改为保存 surface 实际宽高而非默认尺寸，确保窗口大小变更后能被正确恢复
- **修复日期时间本地化**：显式设置 LC_TIME，使时间戳（如日志、文件属性）跟随界面语言本地化
- **完善全屏编辑器顶部间距逻辑**：修复全屏隐藏快捷键栏时编辑器顶边紧贴窗口的问题
- **修复帮助面板搜索框问题**：清空搜索框时不再显示旧结果
- **更新翻译文件**：修复多项翻译条目，统一引号格式，补充缺失翻译

### Improvements

- **feat**: Add global exception handler covering main thread, threading, and GLib callbacks
- **feat**: Add first-run tutorial shown on first application launch
- **feat**: Add "Export PDF As..." action to save built PDF to a different location
- **feat**: Add bookmark system with toggle, navigation (next/previous), and clear actions
- **feat**: Add code folding actions (fold all / unfold all)
- **feat**: Add indent/outdent actions
- **feat**: Add multi-cursor editing (select next/all occurrences, add cursor above/below)
- **feat**: Add preview panel context menu (rotate, copy text/image, save image, search PDF, show source, recolor, print)
- **feat**: Add label context menu for references (jump-to-definition, copy-ref, find-all-refs)
- **feat**: Add toggle-fullscreen action
- **refactor**: Restructure build system architecture; restore parse_result to fix build log persistence
- **feat**: Show build log stage (LaTeX/BibTeX) per item
- **fix**: Save actual surface width/height instead of default size for window state
- **fix**: Set LC_TIME locale for localized date/time format in logs/file properties
- **fix**: Refine fullscreen editor top spacing logic when shortcut bar is hidden
- **fix**: Fix help panel search box retaining stale results when cleared
- **chore(i18n)**: Update translations, unify quotation marks, fix python-brace-format placeholders, add missing entries

---

## v71 — 2026-07-29

### 主要改进

- **新增 PDF 预览分离窗口**：支持独立窗口查看 PDF 预览，提升多任务编辑体验
- **增强文档向导功能**：为文档向导添加新配置选项和流程改进
- **集成 AI 代码修复**：新增构建日志行内和批量 AI 修复功能，提升开发效率
- **添加周期快照与会话恢复**：支持自动保存会话状态，崩溃后可恢复工作状态
- **改进构建按钮与预览缩放体验**：优化构建流程和预览交互操作
- **调整注释快捷键默认值**：注释/取消注释快捷键默认由 Ctrl+K 改为更通用的 Ctrl+/（仍可在偏好设置中自定义）
- **新增环境自动补 \\end{}（默认关闭）**：输入 \\begin{ 时自动补出配对 \\end{}（含内容占位符，可用 Tab 跳转）；因可选参数环境存在限制，默认不启用，偏好设置中可手动开启

### Improvements

- **feat**: Add PDF preview detached window feature
- **feat**: Enhance document wizard functionality and add new configuration options
- **feat**: Integrate AI code fix feature with inline and batch build log fix support
- **feat**: Add periodic snapshot and session restore with crash recovery
- **feat**: Improve build button and preview zoom interaction experience
- **change**: Set comment/uncomment default shortcut to Ctrl+/ instead of Ctrl+K (still customizable)

---

## v70 — 2026-07-27

### 主要改进

- **实现 PDF 点击精确定位到源码字符**：在 PDF 预览中点击即可跳转到对应源码位置
- **合并搜索/替换工具栏**：将搜索与替换功能整合到统一工具栏，新增保留大小写选项
- **重构偏好设置配色模块**：优化配色方案选择逻辑，恢复自由组合主题能力
- **优化面板切换逻辑与 UI 细节体验**：改进面板切换动画和界面细节

### Improvements

- **feat**: Implement PDF click-to-source character navigation
- **refactor**: Merge search/replace toolbar with case-sensitive option
- **refactor**: Restructure preferences color scheme selection logic and restore theme combination support
- **refactor**: Optimize panel switching logic and UI detail experience

---

## v69 — 2026-07-26

### 主要改进

- **重构侧边栏和预览帮助面板的交互逻辑**：提升侧边栏和帮助面板的操作流畅度
- **添加 PDF 页面跳转输入框和优化预览工具栏**：在预览面板中快速跳转到指定页
- **合并编辑器设置到外观页，新增自动重载配置**：简化设置界面，新增配置自动重载
- **修复深色模式下搜索栏边框问题**：优化搜索栏视觉表现

### Improvements

- **refactor**: Refactor sidebar and preview help panel interaction logic for smoother operation
- **feat**: Add PDF page jump input box and optimize preview toolbar
- **refactor**: Merge editor settings into appearance page with auto-reload configuration
- **fix**: Fix search bar border issue under dark mode

---

## v68 — 2026-07-25

### 主要改进

- **新增 Debian 打包文档**：添加完整的 `.deb` 包构建流程说明
- **添加代码折叠行号符号**：在行号 gutter 中显示换行符号标识
- **优化欢迎页与页眉栏样式**：改进空状态视图和顶部工具栏视觉效果
- **重构行号渲染逻辑**：移除行号垂直偏移配置，统一行号与折叠图标渲染

### Improvements

- **docs**: Add Debian packaging build documentation
- **feat(add)**: Add newline symbol indicator in gutter for wrapped lines
- **refactor(style)**: Optimize welcome page and header bar styles with fixed-height empty state
- **refactor(gutter)**: Remove vertical offset config and unify line number and fold icon rendering