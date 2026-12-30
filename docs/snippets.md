# 用户片段：格式、导入与分享

本文说明 NeoSetzer 用户片段的存储格式、可分享的导入格式、字段映射与已知取舍。实现见 `setzer/snippets/`：

| 模块 | 职责 |
|------|------|
| `user_snippets.py` | 本机片段库（`index.json`）、校验、批量导入合并 |
| `importers.py` | 各外部格式的纯解析（无 GTK 依赖，可 headless 测试） |
| `placeholders.py` | 片段正文的占位符解析 |
| `snippet_expansion.py` | 触发器命中规则 |
| `dialogs/preferences/pages/page_snippets.py` | 偏好设置里的增删改、导入预览、导出 |

## 1 本机片段库

| 项 | 值 |
|----|-----|
| 路径 | `<配置目录>/snippets/index.json`，即 `~/.config/neosetzer/snippets/index.json`（Flatpak 下为沙箱内同名配置目录；配置目录名迁移见 `helpers/config_dir_migration.py`） |
| 权限 | 目录 `0700`、文件 `0600` |
| 顶层结构 | `{"version": 1, "snippets": [...]}` |
| 记录字段 | `id`（UUID v4）、`name`、`trigger`、`body`、`created_at`、`updated_at`、`shortcut`、`enabled` |

`enabled` 是本机启用开关（布尔，默认 `true`）；旧版索引缺少该字段时按 `true` 读取，非布尔值按损坏记录丢弃。禁用中的片段仍占用其触发器与快捷键唯一性（避免重新启用时撞车），但不参与 Tab 展开、专属快捷键、补全提案与 Insert Snippet 选择器；覆盖导入保留已有记录的 `enabled`。禁用状态只属于本机，**不写入导出文件**。

写入一律「临时文件 + `os.replace`」原子替换；读取时单条损坏只丢该条，不会连累整个库。**这是本机索引，不要直接拿来分享**——里面的 UUID 和时间戳只对这台机器有意义。

## 2 可分享格式（导出）

偏好设置 → 编辑 → LaTeX 片段 → 导出，产出：

```json
{
  "format": "neosetzer-snippets",
  "version": 1,
  "snippets": [
    {
      "name": "Enumerate",
      "trigger": "enum",
      "body": "\\begin{enumerate}[label=(\\roman*)]\n\t\\item $1\n\\end{enumerate}\n$0",
      "shortcut": "<Shift><Alt>e"
    }
  ]
}
```

- 只写 `name` / `trigger` / `body` / `shortcut` 四个字段；`shortcut` 为空时整个键省略。
- 导出与导入都是 `format: neosetzer-snippets` 的**唯一契约**。加字段属于格式变更，必须同时抬 `version` 并让 `_parse_native_records` 保持向下兼容（未知字段忽略，缺失字段用默认值，不得因新字段整体拒收）。
- 导出文件与片段库一样先写同目录临时文件再 `os.replace`：覆盖已有分享文件时中途失败不会留下半截 JSON。
- 片段库二级页顶部带搜索框（按名称 / 触发器 / 正文模糊匹配），片段变多后不必逐行翻找。

## 3 支持的导入格式

`parse_import(text, filename)` 按扩展名 + 内容嗅探依次判定：

| 来源 | 判定 | 触发器 | 快捷键 | 正文 |
|------|------|--------|--------|------|
| NeoSetzer JSON | `.json` / `{`、`[` 开头且含 `snippets` 数组 | `trigger` | `shortcut` | `body`（数组按行拼接） |
| VS Code / `.code-snippets` | 同上，记录含 `prefix` | `prefix`（多个各生成一条） | 无 | `body` |
| Raycast | 数组记录含 `keyword` + `text` | `keyword` | 无 | `text` |
| Gummi | `.cfg`，或首条非注释行形如 `snippet a,b,c` | 逗号前第 1 段 | 逗号第 2 段 | 后续以 Tab 开头的行 |
| snipMate / UltiSnips | `.snippets` 或含 `endsnippet` | `snippet <trigger>` | 无 | `endsnippet` 之前的行（`textwrap.dedent`） |
| yasnippet | 含 `# key:` 与 `# --` | `# key:` 的每个词 | 无 | `# --` 之后 |

导入结果分 `errors` 与 `warnings` 两类：`errors` 是整条无法解析的记录；`warnings` 是能导入、但按字面插入后可能与预期不符的构造。目前会警告：

- VS Code 常用变量（`$TM_FILENAME`、`$CURRENT_YEAR` 等）与 UltiSnips 的 `$VISUAL`：没有求值环境，原样进正文；
- 嵌套占位符（`${1:${2:inner}}`）：默认值不递归解析，内层会留在正文里；
- UltiSnips 动态插值（`` `!p ``、`` `!v ``、`${VISUAL}`）：不支持，原样进正文。

这些警告只出现在导入预览里，不会阻止导入。LaTeX 的 `\$` 不参与变量识别；本项目自己支持的 `$SELECTED_TEXT` 也不会被误报。手动新建/编辑片段时，编辑器复用同一组正则（`literal_only_constructs`）提示「Inserted literally without evaluation」，同样不阻塞保存。

### 3.1 Gummi `snippets.cfg` 细节

```
snippet <trigger>,<accelerator>,<name>
<TAB>正文第一行
<TAB>正文第二行
```

- 正文每行必须以 Tab 开头；只剥一层 Tab，内层缩进保留。
- **空行即片段结束**，正文里不能出现空行。
- 快捷键是 GDK keysym 名，书写规则同 [gtk-pitfalls 8.1](dev/gtk-pitfalls.md#81-accelerator-字符串解析大小写敏感)：字母小写、标点用 keysym 名（`semicolon`、`percent`、`colon`、`asterisk`、`underscore`、`equal`），非 ASCII 键同样用 keysym 名（`adiaeresis`、`odiaeresis`）。`<Control>/` 这种写法解析失败，任何导入都救不回来。
- Gummi 的 `$FILENAME` / `$BASENAME` 常量**不支持**，会按字面插入并在预览中警告；正文里的 `$SELECTED_TEXT` 会保留到展开阶段，按本项目的选区占位符处理（见 §5）。

## 4 校验与冲突

单条记录在写入前逐条校验，失败计入 `invalid` 并给出行号级错误：

| 字段 | 规则 |
|------|------|
| `name` | 非空、≤80 字符、不含控制字符（`/`、`\` 允许：名称只用于展示，不作路径） |
| `trigger` | `\command`（`\[A-Za-z][A-Za-z0-9@]*`）或纯字母数字词，纯词长 **2–24**；总长 ≤80 |
| `body` | 非空、≤128 KiB、合法 UTF-8 |
| `shortcut` | GTK accelerator；必须含 Control / Alt / Super，或为 F1–F12；Tab / Return / Escape / 方向键 / Home / End / BackSpace / Delete / space 不可用；存储前再用 `Gtk.accelerator_parse` 校验并归一成 `accelerator_name` 的写法（`<Control>S` → `<Control>s`，`<Control>/`、`<Control>f2` 因解析失败被拒） |

导入是**合并**，默认不覆盖：

| 情况 | 行为 |
|------|------|
| 触发器已存在（**区分大小写**） | 默认跳过；可选「覆盖」 |
| 同一文件内触发器重复 | 同上，按已存在处理 |
| 快捷键与已有片段 / 应用动作冲突 | **丢弃快捷键、保留正文**，计入 `dropped_shortcuts` |
| 快捷键本身不合法 | 同上 |

触发器按**原样**比较，不折叠大小写：`pi` 与 `Pi`、`vert` 与 `Vert` 是两条独立片段，可以共存。理由很实际——LaTeX 自己也区分大小写，`\pi`/`\Pi`、`\gamma`/`\Gamma`、`\vert`/`\Vert` 都是不同命令；折叠大小写会让「定义 `pi` → `\pi`，敲 `Pi` + Tab」静默插入 `\pi`，错得不留痕迹。代价是敲错大小写就不展开，但这个失败是看得见的。

同一个规则贯穿四处：Tab 匹配（`snippet_expansion.find_trigger_at_cursor`）、唯一性校验（`_validate_unique_trigger`）、导入合并（`import_snippets`）、补全候选前缀（`proposals_for`）。**例外是片段搜索框**（`snippet_search`），它按名字/触发器/正文模糊搜，必须不区分大小写。

导入对话框在用户确认**之前**会用 `import_snippets(..., dry_run=True)` 跑一遍同样的合并逻辑（不写库），把将要丢弃的快捷键连同占用者一起列出来。占用者标签通过 `action_owners(..., label_resolver=get_action_title)` 与 `completion_owners(..., completion_owner_label)` 解析成**具体动作名 / 补全键名**（如 `\left`、`\right`），不再用笼统的 “another NeoSetzer action”。预览按「跳过已存在」的口径统计——选「覆盖」时被覆盖的旧记录会按新记录重算快捷键冲突，实际丢弃数可能略多，导入后的 toast 报的是真实结果。

导入预览用独立的 `ImportPreviewDialog`（`setzer/dialogs/preferences/pages/import_preview_dialog.py`）：`Adw.Dialog`（宽 M 档 600、高 640 锚点）+ `HeaderBar`（左 Cancel、右主确认按钮，默认 suggested）+ `Adw.PreferencesPage` 单滚动层。不用 `Adw.AlertDialog` 塞大型 `extra_child`——实测在矮窗口下 AlertDialog 会把宽行组压成约 300px 的窄列、按钮堆叠盖住正文。各分区自上而下：

- **Import Summary**：组描述展示解析/重复/无效/丢弃快捷键计数与错误、字面插入警告（`escape_markup` 后交给组描述）。丢弃快捷键提示保留正文与触发器。
- **Existing Snippets**（仅存在重复触发器时）：可见单选行（`Gtk.CheckButton` 单选组，`set_activatable_widget` 整行可点、`a11y.label_widget` 补无障碍名）选「Skip Existing」或「Overwrite Existing」，主确认按钮文案随单选联动，点确认后关闭弹窗并走 `_perform_import`。无重复时直接「Import」。关闭不再走 `choose_finish` / `_pending_import` 中间态。
- **Shortcut Details**：列出最多 6 条被丢弃快捷键的明细（超出的合并计数）；占用者是可改绑的应用动作或补全键时附「Open Keyboard Shortcuts」按钮。点击后弹窗自行关闭、`PreferencesDialog.reveal_page('shortcuts')` 切到快捷键页，并调用 `PageShortcuts.focus_shortcut_target(kind, identifier)`（处理 `ACTION_ALIAS_OWNERS` 别名解析与 `GLib.idle_add` 聚焦捕获按钮）。同时弹出带「Resume Import」按钮的持续 toast（`timeout=0`），点一下即用原 `import_result` 重新跑 dry-run 回到最新预览。
- **Insertion Preview**：展示前 10 条片段的展开预览（由 `setzer/snippets/preview.py` 的 `render_snippet_preview` 生成）。`⟨n⟩` 只在预览里标记光标停靠位置（同位置的多个编号写成连续的 `⟨n⟩⟨m⟩`），不会写进文档；片段含 `$SELECTED_TEXT` 时用示例词 `selected text` 代替当前选区。预览文本用可选中的等宽 `Gtk.Label` 直接放进 `PreferencesPage` 的主滚动层，不嵌套 `TextView` 滚动框。

冲突检测是双向的：应用动作、补全导航键与片段共用 `setzer/keyboard_shortcuts/reserved_shortcuts.py` 的同一份占用登记。在偏好设置 → 键盘快捷键里给动作或补全键改键时，同一张表会报出片段占用；确认「从片段中移除」后只清掉该片段的快捷键，正文与触发器保留。这样不会出现「动作与片段同键、谁生效取决于焦点」的静默覆盖。

## 5 正文占位符

| 语法 | 含义 |
|------|------|
| `$1`、`${1}` | 第 1 个跳转点，同号镜像 |
| `${1:default}` | 带默认值的跳转点 |
| `${1\|first,second\|}` | 选择项，取第一个 |
| `$0` | 最终光标位置 |
| `•` | 旧式零宽跳转点，不进正文。纯 `•` 序列按出现顺序编号；与 `$n` 混用时排在**所有显式数字之后**（`$1 • $2` 里 `•` 编号为 3，Tab 顺序是 `1 → 2 → 3 → 0`，而源码位置是 `⟨1⟩ ⟨3⟩ ⟨2⟩`） |
| `$SELECTED_TEXT` | 插入时替换为当前选区**原始文本**（不参与占位符解析与缩进 / Tab 转换）；没有选区时替换为空串，不会把 token 写进 `.tex` |
| `\$` | 字面美元符（LaTeX 转义不被吞） |
| `$...$`、`$$...$$` | LaTeX 数学定界符：同一行内成对、花括号配平时按原文保留，里面的 `$n` 不再解析 |

`$SELECTED_TEXT` 让片段承担「包裹选区」的职责（`\textbf{$SELECTED_TEXT}`、`\begin{itemize}…`）。选区文本按原文插入：其中的 `$1`、`${1:…}`、`•`、`\$` 都不会被当成片段语法（不会变成跳转点、不会消失，也不会与正文里的 `$` 拼成数学区间或镜像占位符）；选区里的花括号也不会影响外层 `${1:…}` 的括号配平，因此 `${1:$SELECTED_TEXT}` 会得到一个以选区为默认值的跳转点。缩进与「Tab 换空格」只作用于片段正文，不改写选区本身。它只在片段选择器或**显式快捷键**展开时拿到选区：Tab 展开在有选区时本来就交给缩进，不会触发片段。正文不含该 token 的片段即使绑了快捷键也不会吞掉选区。

裸 `$n` 与行内公式共用 `$`，所以「`$1$` 是数学还是跳转点」必须有一条确定规则——否则 `$1$`、`$2x$` 会被当成 tabstop，数字被静默吃掉，正文只剩一个 `$`。判定按下面顺序进行（`placeholders._math_dollar_positions`）：

1. `\$` 是 LaTeX 的转义美元符，原样保留，永不当作占位符；正因为它表示「美元符号」而不是数学定界符，不能用它来转义公式的 `$`。
2. `$` 后紧跟 `{` 一律按 `${n}` / `${n:默认值}` / `${n|a,b|}` 占位符解析。
3. `$` 后接数字时，向后找**同一行内**的闭合 `$`，且要求两者之间的花括号配平；找到就按数学处理，两端的 `$` 和内容全部原样保留。`$1$`、`$2x$`、`$$1$$`、`$1{,}000$`、`$1 + 2$` 都属于这一档。
4. 闭合 `$` 后紧跟数字或 `{` 时它自己就是下一个占位符的开头，不算闭合——`$1$0` 是「跳转点 1 + 最终光标」，而不是数学 `$1$` 后面跟一个字面 `0`。
5. 找不到闭合 `$`（或跨了行、花括号不配平）才按 `$n` 占位符解析。因此 `\tau$0` 里的 `$0` 仍是最终光标，`\frac{$1}{$2}` 里两个美元符之间是 `1}{`、不可能是公式，两个 `$n` 也都是跳转点。

因为规则 3/4，数学里要放跳转点就别写 `$n`：用零宽的 `•`（`$•$` → 行内公式里的跳转点），或花括号形式（`$${1}$` → `$` + 跳转点 1 + `$`）。写 `$1$` 得到的是字面公式 `$1$`。

内置插入动作走 `parse_template_body`，**完全不解析 `$`**，不受上述规则影响（通用 `\begin{•}` 补全模板是唯一例外，见 5.1）。

片段编辑器的提醒都是非阻塞的：正文里出现无法闭合的 `${` 或字面插入构造（外部变量、嵌套默认值、动态插值）时显示警告（插入时仍按字面保留），表单有未保存改动（含 `enabled` 与快捷键）时按 Cancel / Esc 会先确认是否丢弃。

编辑器与导入预览共用 `render_snippet_preview`：它调用 `parse_snippet_body_with_selected_text` 渲染文本，并从 `occurrences` 推导出与 `SnippetSession` 完全一致的停靠顺序（去重后的正编号升序 + 末尾隐式或显式 `0`）与镜像编号（同一正编号出现 ≥2 次）。编辑器实时显示 `Stops (Tab order)`、镜像提示、`⟨n⟩` 图例（放在预览框上方，避免被折到首屏外）和带 `⟨n⟩` 标记的只读预览；弹窗内容包在单个 `Gtk.ScrolledWindow` 里（高 700 为表单 + 正文 + 预览的设计锚点，正文卡片限高 140–180、预览卡片限高 80–130）。

所有用户片段入口（触发词 Tab 展开、片段专属快捷键、片段选择器、补全弹窗接受片段提案）都汇聚到 `Document.insert_snippet_text`。插入时正文的后续行会自动补上插入行的行首空白（`indent_text_with_whitespace_at_iter`，触发词展开取 `start_offset` 所在位置之前的行首空白）；「Tab 换空格」开启（`spaces_instead_of_tabs`）时正文里的 Tab 一并按 `tab_width` 转成空格。此外，**多行用户片段**还会按下面的规则决定是否自动补环境层级缩进（`_indent_snippet_environments`）：

1. **正文已自带相对缩进 → 原样保留**。只要任意非空行以空格或 Tab 开头，就视为用户已在片段里写好相对缩进（含手工 `&` 对齐、只缩进了部分行），不再按环境深度增删任何前导空白，只做上述「补插入行基础缩进 + Tab 换空格」。所以下面这种写法与旧版结果完全一致：

   ```
   \begin{equation*}
   	\begin{split}
   	$1
   	\end{split}
   \end{equation*}
   $0
   ```

2. **正文各行均无相对缩进 → 按环境深度加相对缩进**。若所有非空行都不以空格/Tab 开头（例如从 Gummi 剥掉外层 Tab 后各行顶格的片段），逐行计算 LaTeX 环境深度并在行首补上 `深度 × 缩进单位`：

   - 缩进单位与「Tab 换空格」读同一组偏好键：`spaces_instead_of_tabs=True` 时为 `tab_width` 个空格（默认 4），`False` 时为 1 个 `\t`。第一行基础相对深度恒为 0，落点就是插入位置本身的基础缩进。
   - 普通/嵌套行深度 = 本行之前未闭合的环境层数；以 `\end{` 开头的行先减 1 级再缩进（最低到 0），行末净深度按 `max(0, depth + \begin 数 - \end 数)` 推进。因此 `$1`、`$2` 落在内部深度，而紧跟在 `\end{equation*}` 后独立一行、位于环境外的 `$0` 深度为 0：相对缩进为 0，只落在插入行基础缩进处，不额外留下相对缩进空格。
   - 单行内成对的 `\begin` 与 `\end`（如 `\begin{pmatrix}a & b\end{pmatrix}`）净增量为 0，不会让后续行深度漂移；环境名匹配字符集与 `begin_end_match` / `parser_latex` 一致。
   - 注释与字面环境不改深度也不加相对缩进：行注释与字面上下文判据直接复用 `is_in_line_comment`、`DocumentView` 自动缩进的 `_line_is_literal` 与 `Document.is_in_literal_context`（基于项目 `latex.lang` 的 `code-context`，在临时 buffer 上解析，不写真实文档 buffer）。注释里的 `\begin{...}`（整行 `% \begin{...}` 或行尾注释）不影响后续行深度；`\verb|...|` 里的 `\end`、奇数反斜杠转义的 `\\begin` 同样跳过；`verbatim` / `lstlisting` 等字面块内的行保留原文不加相对缩进，其内部 `\begin`/`\end` 也不改变块外深度。插入点本身在注释或字面环境里时整体不做环境自动缩进（与 `DocumentView.on_insert_text` 一致）。
   - 空行（含纯空白行）不补相对缩进空白。非 LaTeX 文档、单行片段也不走这条自动环境缩进。

   以 Gummi 导入后正文各行为 `\begin{equation*}`、`\begin{split}`、`$1`、`= \; &`、`$2`、`\end{split}`、`\end{equation*}`、`$0`（全部顶格）为例，默认设置下展开即得（在插入行基础缩进之上）：

   ```
   \begin{equation*}
       \begin{split}
           $1
           = \; &
           $2
       \end{split}
   \end{equation*}
   $0
   ```

   （上面展示的是源码形态；`$1`/`$2`/`$0` 实际为零宽停靠点，光标分别落在对应缩进之后。）

**`$SELECTED_TEXT` 与占位符偏移**：相对缩进先加在片段正文自身的源码行上，随后才交给 `parse_snippet_body_with_selected_text` 替换 `$SELECTED_TEXT`。选区原文依旧单独拼接、遮罩扫描，不经过任何缩进或 Tab 转换，选区里的 `$1`、`•` 也不会变成停靠点；选区内部的换行和 `\begin`/`\end` 同样不参与片段正文的深度推算。因为缩进在占位符解析**之前**完成，`_render_tokens` 算出的 `occurrences` 就是最终插入文本上的精确偏移，`_insert_parsed_body` 插入文本后再建 `SnippetSession` marks，Tab / Shift+Tab 落点不依赖插入后补救平移。

**内置模板不受影响**：`insert_template_text`（见 5.1，含内置插入动作、环境补全、Wrap in Environment、符号面板等）不经过 `_indent_snippet_environments`，只保留原有的「补插入行基础缩进 + Tab 换空格」。内置模板正文（如 `\begin{itemize}\n\t•\n\end{itemize}`）本身已带 `\t` 相对缩进，再叠一层环境深度会变成双重缩进。

插入期间仍会显式关掉编辑器视图的 `\begin` 自动缩进（`_suppress_auto_indent`）。那条自动缩进会对插入块内每一行链式校正（紧跟 `\begin` 的行 +1 级），而片段正文已由 `_indent_snippet_environments` 和 `indent_text_with_whitespace_at_iter` 按深度与插入点对齐过，放任自动缩进再跑一遍会把 `\begin` 后的正文行叠出多一级——正是当年「split 那块缩进不对」的成因。

### 5.1 内置插入动作

Insert 菜单、`<Alt><Shift>F`（`\frac{•}{•}`）、`<Alt><Shift>L/R`（`\left •` / `\right •`）、符号面板、表格/矩阵对话框，以及 beamer 菜单的 `\usetheme{•}` 都走 `Document.insert_template_text`：正文里的 `•` 按出现顺序成为 tabstop，末尾由 `SnippetSession` 补隐式 `$0`。因此 Tab 能依次填完占位符再跳出插入文本——`\frac` 填完分母按 Tab 落到 `}` 之后，不再卡在分母里（旧实现只有 `•` 搜索，最后一个 `•` 之后没有停靠点）。

这条路径**不解析 `$`**（`parse_template_body`）：内置插入的文本和调用时选中的文本都可能含数学 `$`，`$1$` 若按片段语法解析会被当成 tabstop 吞掉。

`•` 是**零宽跳转点**，解析出来只是 `ParsedSnippet.occurrences` 里的一个空区间（`start == end`），不写字形进 buffer。以前它按可见文本插入，代价是三重的：`\frac{•}{•}` 不填就把 `•` 留在正文里、保存时原样写进 `.tex`（pdflatex 直接报 "Unicode character • not set up for use with LaTeX"）；`select_next_placeholder` 靠文本搜 `•` 找跳转点，用户手打的 `abc • def` 会被 Tab 选中并静默替换；零宽化之后「这段是不是本程序写的」只能靠活着的 `SnippetSession` 判断，不再从字形猜（见 5.2）。

没有 session 的文本（手打的 `\frac{1}{2}`、自己敲出来的 `)`）走另一条出口：Tab 落到 `DocumentController.jump_over_closing_bracket`，光标紧邻 `}` `)` `]` 或 `\}` `\)` `\]` 就直接移到其后，否则才交给 GtkSourceView 插缩进。括号是**自动补出的还是手打的**不再是条件——旧实现要求括号带 BracketCompletion 的 completion mark，结果手打 `\frac{1}{2}` 在分母后按 Tab 只会插四个空格。偏好「用 Tab 跳过闭合括号」（`tab_jump_brackets`）控制这条路径。

环境补全（`\begin{fig` + 补全弹窗 / 手动补全输入 `beg` 等普通前缀）的 `_complete_begin_environment` 分两种情况：

- **具体环境名**（`\begin{figure}` 等 `\end` 已写死名字的提案）：把 `\begin{名}`、必填参数、正文 `•` 与配对的 `\end{名}` 一次性拼成模板交给 `Document.insert_template_text`（`parse_template_body`），所以 Tab 能依次走过每个参数与正文，最后跳出 `\end`，不多出环境名停靠点。
- **通用 `\begin{•}`**（`is_generic_environment_name` 为真，如手动补全 `beg` 的第 0 个默认候选）：走 `get_environment_snippet_body` + `Document.insert_snippet_text`（`parse_snippet_body`），用片段语法的 `$1` 镜像而不是三个互不相干的 `•`。模板里 `\begin{$1}` 与 `\end{$1}` 共享停靠号 `1`，参数与正文的 `•` 由解析器排在 `$1` 之后编号（2、3…），末尾由 `SnippetSession` 补隐式 `$0`（在 `\end{...}` 之后）。因此：
  1. 第 1 个停靠点在 `\begin{|}` 里（环境名位置），敲名字时 `SnippetSession._mirror` 用 mark 对把同名实时镜像到 `\end{}`（Tab 前也会先 `_flush_pending_mirror` 冲刷，快打不留半个名字）；敲名字时光标与后方停靠点 mark 随文本长度变化自动移动；
  2. Tab 直接落到正文停靠点（中间没有 `\end` 名字停靠点）；
  3. 正文后再按 Tab 落到 `\end{figure}` **之后**并 `finish()` 结束会话；
  4. 从正文 Shift+Tab（`previous_stop`）回到环境名停靠点（已填名字会被选中，重打即整体替换并再次镜像）。

  缓冲区里已经填了实参（如 `\begin{array}{cc}` 接受 `\begin{•}`）时同样按「已填实参优先」保留 `{cc}`，不额外补 `{}`。镜像会话带 `SnippetSession.has_mirrors()`，`bracket_completion._sync_env_name_at_cursor` 对这类会话直接让路（不重命名、不改写 `\item` 或 `{}`），由会话自身的镜像与停靠点接管。

打字补出配对 `\end` 的那条路径（`bracket_completion.complete_environment_on_open`，受 `enable_environment_autocomplete` 控制、默认关闭）起点也是模板：`\begin{` 触发时插入 `{}` + 正文跳转点 + `\end{}`，并以 `activate_session=False` 建 session —— 首个停靠点不抢光标，光标留在 `{}` 里等环境名。之后按环境名收敛：无必填参数的普通环境第一次 Tab 落到正文、第二次 Tab 越过 `\end{名}`；`_ENVIRONMENT_ARGUMENTS` 里有必填参数的环境（如 `tabular`、`tabularx`）还会由下面的幂等同步补上 `{}` 参数停靠点，Tab 依次走 每个必填参数 → 正文 → 越过 `\end{名}`。

参数来自两方面，按优先级取：

1. **被接受的提案自身带的参数串**（`environment_templates.parse_environment_command`）。静态命令库里有 `\begin{array}[•]{•}`、`\begin{minipage}[•][•]{•}`、`\begin{table}[•]`、`\begin{enumerate}\item` 这些带参变体，弹窗里 `•` 显示为 `pos`/`cols` 之类的名字。用户点的是哪一条，插入的就是哪一条的参数——否则弹窗写着 `[pos]{cols}`、插进去只有 `{cols}`，选中的东西被悄悄丢掉。`\item` 这类正文前缀同样带过来，且不会和 `enumerate` 的默认 `\item` 叠加。

参数组的**形状**不止 `[...]` 与 `{...}`：静态库还用 beamer 的 overlay 说明 `<2->` 和 `picture` 的 `(w,h)`。`_ARGUMENT_GROUP` 把这四种都算参数；漏掉一种，提案里的参数就会被当成正文前缀塞进正文行，得到 `\begin{picture}\n\t()\n\end{picture}` 这种编不过的源码（`_ENVIRONMENT_TAIL_RE` 同步支持四种，否则带这类参数的自动尾巴认不出来，接受提案时会再插一份 `\end`）。

2. **必填参数表**（`_ENVIRONMENT_ARGUMENTS`），仅在提案本身没写参数时兜底（环境名列表里的裸 `\begin{array}`）。`array`/`tabular`/`longtable`/`minipage`/`thebibliography`/`column` 的 `{•}`，`tabularx`/`tabular*`/`tabulary`/`wrapfigure` 的 `{•}{•}`，`alignat` 的 `{•}`。

列表环境（`enumerate`/`itemize`/`description`）的正文默认带 `\item `：没有它，插入的模板填完就编译失败（"perhaps a missing \item"）；右键菜单「Wrap in Environment」的三条列表模板同样在 `before` 末尾补了 `\item `。

打字路径的列表 `\item`：`\begin{` 自动补出的尾巴在环境名敲成列表环境之后，由 `bracket_completion._ensure_list_item` 从 `\begin` 起整段重写（换成带 `\item` 的正文并新建 `activate_session=False` 的 session）。之所以连 `\begin{名}` 一起重写而不是只改尾巴，是因为 `SnippetSession` 只在自己区间包含光标时存活，而这时光标还在环境名里——只替换尾巴会让 session 立刻结束，Tab 落到括号跳转/缩进，正文那一停就没了。重写前后 `\begin{名}` 逐字节相同，光标 offset 显式还原。

打字路径的必填 `{}` 参数（`_ensure_environment_arguments` + `required_arguments_update` + `SnippetSession.sync_tabstops`）仿照 `\item` 的幂等同步模式，但采用**外科式原位编辑 + 原地换 marks**，不重写 `\begin{name}`：

- **触发时机与归属**：只在 `enable_environment_autocomplete=True`、光标位于 `\begin{...}` 环境名内、尾巴匹配 `match_environment_tail` 且会话区间覆盖（`_auto_tail_is_ours`）、会话非镜像会话时运行，紧跟在 `\end` 改名与 `_ensure_list_item` 之后。弹窗路径不受影响（接受时一次性写好参数）；`enable_environment_autocomplete=False`（默认）完全不介入。
- **何时不碰参数区**：`required_arguments_update` 在参数已含实参（`arguments_have_content`，如 `{cc}`、`{p{2cm}}`）、含非 `{}` 组（如 `[]`）、或有未闭合/嵌套花括号导致尾巴不匹配时返回 `None`——一律不改参数文字也不动光标。用户在自动补出的 `{}` 里敲了内容后，已有参数停靠点 marks 会随文字膨胀覆盖用户内容，重同步只读不写。
- **空 `{}` 的幂等收敛**：参数区全是空 `{}` 时，把空 `{}` 的数量收敛到 `get_environment_arguments` 要求的个数（`tabular` 1 个，`tabularx`/`tabular*` 等 2 个；`tabularx` 敲到 `tabular` 时先有 1 个，补 `x` 后追加第 2 个；退格删短环境名时删掉多余空 `{}`；半名如 `ta` 不在表里，从不插 `{}`）。只增删光标之后的 `{}` 字符、不动 `\begin{name}`，所以光标 offset 稳定，`completion_marks` 也不会因整段删除重插而塌陷。
- **停靠点原地对齐**：文字已是目标形态后（或完成增删后），按当前 buffer 实际文本与 `match_environment_tail` 的正文位置构造 `ParsedSnippet`（第 1…k 号对应各 `{}` 内部，第 k+1 号对应正文，隐式 `$0` 在 `\end` 之后），交给 `SnippetSession.sync_tabstops`：所有停靠点已在期望 offset 时直接短路，否则只换 marks 不换会话对象，光标不动。`tabular` 从环境名按 Tab 依次进 `{|}` → 正文 → `\end{tabular}` 之后并结束会话；`tabularx` 依次进两个参数再正文再跳出。敲环境名的 `}` 跳过闭合括号时（`handle_autoclosing_bracket_overwrite`），若必填 `{}` 仍为空则落进第一个 `{}` 内（会话随即采用该参数停靠点，后续 Tab 顺序与上面一致），已填实参则直接落正文。
- **与列表环境互不干扰**：列表环境不在 `_ENVIRONMENT_ARGUMENTS` 里，`_ensure_environment_arguments` 不会给它们加 `{}`，`\item` 仍由 `_ensure_list_item` 保证恰好一个。

参数优先级总原则不变：缓冲区里已经填了实参（`{cc}`、`[t]`）时以用户内容为准，补全只在参数仍是空跳转点/空括号时替换。要加必填环境只改 `_ENVIRONMENT_ARGUMENTS` 那张表，尾部识别（`_ENVIRONMENT_TAIL_RE`）已经允许参数组出现在正文跳转点之前。

### 5.2 谁是「自动插入的」

跳转点零宽之后，手写的空环境和自动补出的尾巴在**文本上完全同形**：`\begin{fig}\n\n\end{fig}` 两种来源长得一模一样。所有靠「文本里有 `•`」当证据的判断都失效了，改成两条明确判据：

- **`\end{}` 的归属**（`bracket_completion._auto_tail_is_ours`）：写尾巴/环境模板的路径都汇聚到 `Document._insert_parsed_body`（`insert_template_text` 或 `insert_snippet_text`），而它一定会建 `SnippetSession`。所以「会话区间覆盖这个 `}`」就是「这段是本程序写的」的证据；不覆盖就不改名、不吞用户内容。
- **接受提案时复用还是重插 `\end`**（`autocomplete._complete_begin_environment`）：同样要求 `tail_match` 与 `session_covers(document, close_offset - 1)` 同时成立。缺后者时，用户在 `\begin{fig}` 里手写的空环境会被当成自动尾巴，`\end{document}` 这类内容会被改写。

两条判据都问**区间覆盖**（`SnippetSession.covers` / 模块级 `session_covers`），而不是「有没有会话」。区别在别处插入留下的活跃会话：光标离开区间会结束会话，所以两者通常等价，但那是一条不相干的规则——把它当归属证据，等于让会话生命周期一变就误改手写的 `\end`。`session_covers` 对没有区间信息的测试替身回退为「有会话就算」，真实会话总有 `covers`。

`_ENVIRONMENT_TAIL_RE` 的正文捕获组从「吃掉 `•` 字形」改成零宽捕获（`()`），`start(1)` 语义不变，各调用处（`dot_offset` 计算、`region_end`、`\item` 判定、必填参数同步的正文偏移计算）都依赖这一约定。

### 5.3 占位符看得见吗

零宽之后光标本身就是位置指示器：停在 `\frac{}` 的括号里、停在正文空行上，位置一目了然；带默认值的跳转点（`${1:env}`）照旧选中默认值。光标表达不了的是**顺序**——「这是一个待填序列、现在第几个、还有几个、怎么走下一个」。这部分交给状态栏：会话存活且有活跃停靠点时显示 `占位符 2/3`（tooltip 写明 `Tab` / `Shift+Tab` / `Esc`），会话一结束立刻消失。

实现上 `Document.snippet_session` 是属性，四个写入点（构造清空、插入建立、显式结束、会话自己结束）都经过它，setter 发 `snippet_session_changed` 通知状态栏；会话内换停靠点不改文本也不换会话，靠 `cursor_position_changed` 刷新。状态栏这一格走右侧「固定项」通道（与选区行数、构建结果同档），**不参与窄宽度折叠**——它在会话期间是唯一的位置提示，被折叠掉就等于没有。

## 6 Tab 展开的命中边界

触发器必须**整词**结束于光标前：前一个字符不能是**拉丁字母**、数字、`_`、`@`、`\`。因此 `data` 不会命中 `ta`，`\ta` 也不会被普通 `ta` 抢走。只有拉丁字母和数字算「词内字符」，CJK、假名、谚文等非拉丁文字视为词边界——中文里直接敲 `ta` 是常态，不该被迫在中文和触发词之间补一个空格，所以 `中文ta`、`中文\tau` 都会命中。这条规则挡不住「`in` → `\infty` 在正文里误触」这类短词冲突——那是配置本身的风险，写片段时用长触发器或改用快捷键。

Tab 展开还会避开 verbatim / `lstlisting` / `minted` 等字面环境（与自动补全共用 `code-context` 语法类）：那里 `\tau` 只是要显示的文本，展开成模板会写坏代码块。显式快捷键不受此限制——那是用户主动要求插入。注释不算字面环境，注释里的纯文本片段仍可用。

片段选择器的空状态提供「Manage Snippets」按钮，直接打开偏好设置；若库内片段全部被禁用，空状态显示「All Snippets Are Disabled」并同样给出去偏好设置的入口。Insert/Object 菜单也有 Snippet 入口，与 Table、Matrix 并列。片段 Tab / 快捷键展开、补全提案与选择器只在 LaTeX 文档挂载（`document.py` 的 `_latex_features_ready` 分支），偏好页说明为 “every LaTeX document”。

## 7 应用内指引与示例片段

- **Snippet Guide**：片段库二级页顶栏右侧的「Guide」按钮打开 `setzer/dialogs/preferences/pages/snippet_guide.py` 的 `SnippetGuideDialog`（`Adw.Dialog` + `Adw.PreferencesPage`，默认右上角 X 为唯一关闭入口）。分五组说明：四种插入方式与当前补全唤出/接受键（从 settings 现取）、全部占位符与 Tab / Shift+Tab / Esc 规则、`$` 与数学公式消歧及公式内 `$•$` / `$${1}$` 写法、触发器与多行缩进规则、导入格式与 Gummi / 外部变量限制。副标题统一经 `escape_markup` 后再交给 `Adw.ActionRow`，防止 `<Alt>` 之类文本被当 Pango 标签吞掉。
- **示例片段包**：`setzer/snippets/starter_pack.py` 的 `starter_snippets()` 返回 6 条核心 LaTeX 片段（`frac`、`env` 镜像环境名、`enum`、`sqrt`、`ta`、`wrapb` 包裹选区），**全部不绑快捷键**、不依赖 `enumitem` 等额外宏包。片段库底部的「Example Snippets」行点「Add」走 `store.import_snippets(..., overwrite=False)`：新触发器直接入库，已存在的同名触发器跳过、不覆盖用户改动；全部已存在时发一条说明 toast，新增成功时列表本身已可见、不重复发成功 toast。
