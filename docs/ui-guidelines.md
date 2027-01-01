# UI 规范

本文适用于所有 NeoSetzer UI 改动。与 GNOME HIG / libadwaita 默认样式冲突时以官方规范为准；确实需要偏离时，在改动说明中给出理由。

| 章节 | 覆盖内容 |
|------|----------|
| 1 设计原则（强制） | 决策优先级、原生组件优先、少写自定义 |
| 2 设计令牌 | 不透明度、间距 |
| 3 排版与色彩 | 字号、颜色层级、图标、描边、高对比度、长文本省略、内容高亮、列表搜索命中高亮 |
| 4 控件规范 | 输入框、窗口失焦、无障碍名称、选择控件语义、快捷键标注 |
| 5 布局与容器 | 通用布局、限宽、状态反馈、侧栏、滚动与响应式、Diff 审阅、时间序列列表 |
| 6 弹窗与浮层 | 弹窗、HeaderBar 按钮、分段控件、偏好行 |
| 7 轻反馈与打断 | 打扰阶梯、节流与静默 |
| 8 工程约定 | 翻译调用时机、动画、文案、界面缩放、路径展示 |

## 1 设计原则（强制）

- 所有 UI 改动遵循 GNOME HIG 与 Adwaita：优先复用 libadwaita 原生组件、标准样式类和语义色，尽量少写自定义控件与自定义样式。
- 取值优先级（从高到低）：原生组件默认行为与属性 → 标准样式类 / 语义色 → 设计令牌 → 自定义 CSS 或自绘（必须注释说明前三级为何不适用）。
- 用户可见的概念必须是用户概念。内部实现（会话快照、缓存、索引、临时文件）不升格为可命名、可管理的对象：需要持久化的状态默认自动处理（启动即恢复上次的文档与面板状态）；只有可跨机器复用的东西才以普通文件类型出现，入口走「打开文件」与命令面板，不进主菜单、不另设应用内最近列表（现行例子：`.stzs` 工作区文件）。

### 1.1 原生组件优先（libadwaita 1.9）

出现对应需求时先按下表选原生组件；写自定义控件或自定义 CSS 前，先确认 libadwaita 1.9 与 GTK 4 都没有现成能力，并注释说明为什么原生组件不适用。以下组件均在项目最低依赖（libadwaita 1.9+）内：

| 场景 | 原生组件 | 说明 |
|------|----------|------|
| 底部可展开面板（peek / expanded） | `Adw.BottomSheet`（`content` / `sheet` / `bottom-bar`，1.6+） | 不要用 `Gtk.Revealer` + 手写拖拽自搭；先例：构建日志宿主 |
| 页面 / 模式切换绑定到页面集合 | `Adw.ViewStack` + `Adw.InlineViewSwitcher`（分段，1.7+）或 `Adw.ViewSwitcher`（标题栏，图标+文字） | `InlineViewSwitcher` 与 `ViewStack` 自动双向同步，支持 `.flat` / `.round` 与 `display-mode`（ICONS / LABELS / BOTH）；页面 `visible` 自动隐藏对应档位，`needs-attention` / `badge-number` 直接产生原生未读圆点 / 数字徽标 |
| 侧栏导航（图标+文字、分组、筛选、空态） | `Adw.ViewSwitcherSidebar`（1.9，控制 `Adw.ViewStack`） | 列表式侧栏导航优先用它，`activated` 信号配合抽屉开合；平铺分组列表仍用 `Adw.Sidebar`，两者都不必手写行规格（§5.5） |
| 卡片 / 表单内整行动作（导出、导入、恢复、重置、删除等单一动作） | `Adw.ButtonRow`（1.6+） | 行本身就是按钮，支持 start/end 图标与 `.suggested-action`；替代 `Adw.ActionRow` + 后缀按钮 + `set_activatable_widget()` 的组合（§4.4、§6.4） |
| 非网格的流式换行容器（标签、chip、按钮带） | `Adw.WrapBox`（1.7+） | 固定格子且需要键盘网格导航时仍用 `Gtk.FlowBox`（符号面板、配色方案平铺） |
| 文档标签页 / 多页导航 | `Adw.TabView` + `Adw.TabBar`、`Adw.NavigationView` + `Adw.NavigationPage` | 不自造标签条或平面 Stack 页面关系（§6.2） |
| 顶栏、弹窗、行控件、反馈 | `Adw.HeaderBar` + `Adw.ToolbarView`、`Adw.Dialog` / `Adw.PreferencesDialog` / `Adw.AlertDialog`、§6.4 行组件、`Adw.StatusPage` / `Adw.Spinner` / `Adw.Toast` / `Adw.Banner` | 只读快捷键用 `Adw.ShortcutLabel`；菜单用 `Gtk.PopoverMenu` + `Gio.Menu`（§6.6） |

## 2 设计令牌

### 2.1 不透明度

可复用的颜色与不透明度只在 [style_gtk.css](../data/resources/style_gtk.css) 顶部定义一次；CSS 规则和 Python 代码都引用名字，不写裸数值。

| 类别 | 令牌 | 数值 | 用途 |
|------|------|------|------|
| 表面 / 状态 | `fill` | 0.06 | 通用浅填充（缩略图底等非输入框场景；输入框不用它） |
| 表面 / 状态 | `overlay-accent` | 0.10 | 强调色提示浮层（拖放高亮） |
| 表面 / 状态 | `overlay-error` | 0.10 | 错误色提示浮层（拖放拒绝） |
| 表面 / 状态 | `accent-subtle` | 0.12 | 当前项（列表无焦点） |
| 表面 / 状态 | `accent-selected` | 0.25 | 选中项 |
| 表面 / 状态 | `focus-ring` | 0.60 | 强调色 60% 环（Cairo 框选描边等；输入框聚焦环不用它） |
| 阴影 | `soft` | 0.03 | 环境层 |
| 阴影 | `medium` | 0.07 | 中间层 |
| 阴影 | `edge` | 0.12 | 浮层描边层 |
| 阴影 | `strong` | 0.16 | 浮层主层 |
| 阴影 | `deep` | 0.25 | 徽标等深投影 |

令牌按**颜色角色**组织而非按 alpha 值去重：同值不同底色（如 `overlay-accent` 选中色 / `overlay-error` 错误色，均 0.10）是不同角色，不合并。次要文字的 dim 档不占颜色令牌，且有两套来源：CSS 组件直接用 libadwaita 的 `.dimmed` 样式类（官方 `--dim-opacity`，高对比度下自动增强）；自绘 CSS 与 Cairo 用 `--setzer-opacity-dim` / `ColorManager.OPACITY_DIM`。两者视觉层级一致，但变量来源不同，不要互相混写。

- 颜色优先 libadwaita 语义色（`@window_bg_color` 等）；半透明表面与状态色只用 `@setzer_*` 令牌，例如 `@setzer_input_fill`、`@setzer_focus_ring`、`@setzer_accent_selected`、`@setzer_shadow_strong`。
- 新增半透明样式时先复用现有令牌；确需新档位时在令牌区扩展并同步本表，不在使用处写 `alpha(..., 0.xx)` 或 `opacity: 0.xx`。
- **`accent-subtle` 与 `accent-selected` 的分工**：列表的「当前项」底色一律用 `accent-subtle`（0.12）——命令面板 `.command-palette-list`、弹窗列表 `.accent-selection`、Open Documents `row.accent` 三者同值；`accent-selected`（0.25）只留给**键盘即时选择**的补全弹层（编辑器代码补全与 Chat `@` 提及补全共用 `.autocomplete-widget`，选中行即回车/Tab 接受项）。弹窗里选中只是当前项指示，焦点随时会移到别处，用 0.25 会把一行实底糊在文字下。
- 0/1 的 `opacity` 不属于半透明档位：仅用于显隐/淡入淡出动画（先例：搜索历史删除按钮 hover 淡入、拖放时欢迎页 `.dnd-blank` 淡出），不受上条约束。
- Python 侧（Cairo 绘制）使用 `ColorManager.OPACITY_DIM` 等常量，与 CSS 层级保持一致。

### 2.2 间距

统一使用六档标度（定义在 [style_gtk.css](../data/resources/style_gtk.css) 的 `--setzer-spacing-*`）：

| 档位 | 值 | 用途 |
|------|----|------|
| xs | 4px | 图标与文字微间隙、紧凑控件内部 |
| edge | 10px | 侧栏内容边缘线：工具栏/搜索框/列表行/内容卡片的水平边缘（Python 侧 `set_margin_*` 写 10 并注释 `--setzer-spacing-edge`） |
| sm | 6px | 弹层/菜单内部段间距、工具栏按钮间距、行内间隙 |
| md | 12px | 对话框内容外边距、卡片间距、内容块间距、列间距 |
| lg | 18px | 页面内大分区间距 |
| xl | 24px | 页面级外边距（欢迎页、引导页） |

- 对话框（`Adw.Dialog`）内容外边距统一 12。
- 弹层/菜单的外围留白由 Adw 自带 `popover > contents` 内边距提供，不要再给子容器叠加 `set_margin_*()`；内部段间距用 6，承载表单或卡片的弹层可用 12。
- 侧栏所有页面的内容水平边缘统一压到 edge 档 10px，与 `.sidebar-toolbar` / `.sidebar-search-bar` 同一条线；libadwaita 默认值与此冲突时覆写（`.navigation-sidebar` 行 6px、preferences clamp 12px 均已覆写，见 style_gtk.css 注释）。
- `Gtk.Box` 的 spacing 无法用 CSS 设置，Python 中只写 4/6/10/12/18/24，并在注释中标注对应档位。
- 布局间距只取上表档位。1–3px 及个别光学对齐值（如 pill 按钮水平内边距 10px——该值按圆角半径推导，与 edge 档无关、色块留白 9px）必须写注释说明对齐锚点；不得无注释地出现 7/8/9/11/13/14/16/20 等非标值。
- 同一界面内等价区块使用同一档位；嵌套容器不要重复叠加外边距，优先由父级统一控制。

## 3 排版与色彩

### 3.1 字号

只使用 libadwaita / GNOME HIG 的标准文字样式，不写 `font-size` / `font-weight` 数值。

| 场景 | 样式类 |
|------|--------|
| 正文 | `body` |
| 分组 / 窗口标题 | `heading` |
| 附属小字 | `caption` |
| 小号加粗 | `caption-heading` |
| 展示型标题 | `title-3` / `title-4` |
| 超大欢迎语 | `large-title`（GTK 基础样式，随 libadwaita 的 gtk.css 提供） |
| 等宽文本 | `monospace` |
| 数字对齐 | `numeric` |

组件内部已自带排版，不重复覆盖：

| 组件 | 已有排版 |
|------|----------|
| `Adw.PreferencesGroup` 标题 | `heading` |
| `Adw.StatusPage`（`.compact`）标题 / 描述 | `title-2` / `body` |
| `Adw.ActionRow` 副标题 | 最小号 + dim |

- 禁止新增裸 `font-size` / `font-weight`；唯一例外是非文字字形尺寸（如 `.sidebar-open-dot` 的圆点），必须注释说明。
- 编辑器内容字体（用户可配置的文档/等宽字体）属于内容渲染，不受本节约束。

### 3.2 颜色层级

| 用途 | 语义色 |
|------|--------|
| 主窗口与普通窗口表面 | `@window_bg_color` |
| 侧栏导航表面 | `@sidebar_bg_color` |
| 对话框 | `@dialog_bg_color` |
| 编辑器 / 预览内容区 | `@view_bg_color` |
| 卡片 | `@card_bg_color` |
| 浮层 / 悬浮控件 | `@popover_bg_color` |

- 不新增自定义表面色。上表按控件实际使用的 Adwaita 表面变量填写；若某个具体表面要刻意与 `window_bg_color` 统一，必须在选择器或 libadwaita 变量层显式覆盖，并同步核对对应的 backdrop 变量，不能只改其中一张颜色表。
- 次要文字只用 `.dimmed`（libadwaita 1.7 起替代废弃的 `dim-label`；底层官方 `--dim-opacity`，高对比度下自动增强）这一级；不再出现 0.6 / 0.85 / 0.9 等临时透明度或自造灰字。
- 分隔线、描边统一用 `@borders`；禁止 `#e3e3e3`、`rgba(128,128,128,…)`、`alpha(currentColor,…)` 这类固定灰值。
- 强调色与语义色（错误、警告、diff 红绿、批注高亮）不属于灰阶层级，可保留；但不要为浅色/深色主题各写一套固定灰值，主题自适应交给语义色。
- Cairo / 自定义绘制的浮层同样遵守：文字最多「正常 + dim」两级（dim 用 `ColorManager.OPACITY_DIM`，见 §2.1），描边复用 `@borders`，不再叠加多套描边色。
- 绘制侧的语义色一律经 [ColorManager](../setzer/app/color_manager.py) 取主题色（diff：add=`success_color`、del=`destructive_color`、moved=`accent_color`、change=`warning_color`；AI 批注高亮=`warning_color`），不写死 RGB。需要改 alpha 时用 `ColorManager.get_ui_color_copy(name, alpha)` 取副本——`get_ui_color` 返回共享缓存引用，直接改会污染全局。页面上的选择、搜索命中、Diff 块、AI 批注等叠层高亮的专用分工见 §3.7。
- 主题敏感绘制的缓存 key 必须包含取到的颜色与 alpha（先例：预览 diff overlay、diff 对话框的行底色 tag）。主题/高对比度切换不会改变几何 key，否则旧颜色会被缓存复用。
- 改动颜色后需确认浅色/深色两套主题下的可读性与对比度。

### 3.3 图标

应用自行指定的图标尺寸只用 HIG 允许的 16 / 32 / 64 / 128（行号区小图标另设字号档，见下）；libadwaita 组件的内建档位（`Adw.StatusPage`、`Adw.Spinner` 等）不受此限，也不要为凑档去覆盖它们：

| 尺寸 | 用途 |
|------|------|
| 16 | 行内图标、按钮图标 |
| 32 | 需要更大视觉重量的独立图标 |
| 64 | 空状态等占位图形（紧凑侧栏；替代 48） |
| 128 | 超大展示场景 |

- `Adw.StatusPage` 官方图标档位（样式表实测）：普通 128 / `.compact` 96 / `.spinner` 64；紧凑侧栏在 `.compact` 基础上覆写到 64，但不要用 48。
- 不使用 14 / 18 / 28 / 48 等中间尺寸（`set_pixel_size()` 与 `-gtk-icon-size` 都算），避免高 DPI 下模糊。
- **行号区小图标专用档（字号档）**：行号栏里的 symbolic 小图标——自动换行续行符号、代码折叠箭头、书签——属编辑器内容渲染，尺寸统一取编辑器字体 em 像素值的 0.9 倍（`FontManager.get_gutter_icon_size()`，四舍五入到整数 px；默认 11pt ≈ 13px），随字号、DPI 与编辑器 Ctrl+滚轮缩放等比变化。三者共用同一个值，不再按行高比例各自计算（旧 0.45 / 0.62 比例已废除），也不套 16 / 32 / 64 / 128 固定档。先例：`document/gutter/gutter.py` 的 `gutter_icon_size`、`git/diff_dialog.py` 的 `_gutter_icon_size`。
- UI 图标一律用 symbolic 图标，颜色交给语义色，不写死。
- **三点菜单按钮一律用竖向 `view-more-symbolic`（⋮），不用横向 `view-more-horizontal-symbolic`（…）**：三点按钮在全应用只表达「打开更多操作菜单」，竖向是应用自带图标资产，横向依赖系统主题且会与 §8.3.3 的动作省略号、§3.6 的文本截断省略号混淆。`open-menu-symbolic`（三横线）仅用于主窗口标题栏的主菜单。
- 自定义 symbolic 图标从 GNOME Icon Library（[gitlab.gnome.org/GNOME/icon-library](https://gitlab.gnome.org/GNOME/icon-library) 的 icon-development-kit 集合；本机克隆路径只是缓存位置）挑选，复制到 `data/resources/icons/hicolor/scalable/actions/`（gresource 自动打包）；缺图标先向用户确认来源，不自造。
- 符号面板网格中的符号字形（按原始宽高等比渲染）与悬停放大预览属内容渲染，不受本节尺寸档约束；悬停预览常量仍对齐档位取值（先例：`PREVIEW_PIXEL_SIZE = 64`）。

### 3.4 描边

默认不画描边：层级优先用表面底色差、间距和组件自带投影表达。只允许以下语义描边：

| 场景 | 做法 |
|------|------|
| 焦点 / 选中态 | 输入框聚焦内环、配色方案选中环 |
| 状态反馈 | 拖放高亮、错误色 |
| 浮在不可控内容上的控件 | PDF 页边、页码 pill、主题色块——去掉轮廓会与背景融合 |
| 边界兜底 | 确实无法用底色差区分时 |
| 页面内容高亮 / 叠层标记 | 按 §3.7：默认只填充；对象边界、当前项或待定状态才加同色描边 |

- 不给卡片、列表、输入框勾 1px `@borders`；浮层用阴影而不是描边。
- PDF 页面边缘的 3px 纸边属于内容渲染，不受本节约束。
- 页面高亮的描边只画在标记自身矩形边界上（不向外扩一圈外框，也不叠外发光/投影）；浮在页面上的胶囊、角标属于控件，按“表面色 + 阴影”处理，不要把控件外描边套到内容高亮上。

### 3.5 高对比度

- 自定义表面必须能在 `prefers-contrast: more` 下辨认边界；「去线」只针对普通主题。
- 兜底统一用 inset `box-shadow`（`inset 0 0 0 1px @borders` / `inset 0 -1px @borders`），不用 `border`，避免改变 46px 工具栏等精确高度。
- 高对比度下聚焦环提升为不透明 `@theme_selected_bg_color`；相关规则集中在 [style_gtk.css](../data/resources/style_gtk.css) 末尾与 [text_input_card.py](../setzer/helpers/text_input_card.py) 的 `_CSS`。
- 主题色缓存必须同时监听 `Adw.StyleManager` 的 `dark` **和** `high-contrast`：只监听 dark 时，开启高对比度后 Cairo 侧（gutter、预览高亮、diff 标记）会一直用旧色，直到用户手动翻一次明暗。
- 高对比度下约 20% 的半透明填充在纸面上不可辨：提高 alpha 而不是换色（先例：diff 填充 0.20→0.30、描边 0.65→0.95；AI 批注底色 0.25→0.35）。
- 语义色本身由 libadwaita 按主题给出（含高对比度主题），应用只负责取色与透明度，不要自己为 HC 另写一套固定色。

### 3.6 长文本省略

省略号放哪里取决于「尾部信息是否同样重要」，不取决于控件类型。

| 内容类型 | 省略方式 | 例子 |
|----------|----------|------|
| 路径、目录、文件名、分支名等需要保留头尾的内容 | `Pango.EllipsizeMode.MIDDLE`（单行：`set_wrap(False)` + `set_lines(1)`） | 欢迎页最近文档的目录、文档切换器、打开对话框、标题栏文档路径、include bibtex 文件名、git 文件/分支名 |
| 正文摘录、错误描述、日志行等只需开头信息的内容 | `Pango.EllipsizeMode.END`；需要完整阅读时保持多行换行、不省略 | build log 底部摘要、AI 片段摘录、状态栏/预览提示；build log 错误描述与帮助搜索结果保持换行 |

- **必须给 tooltip**：中间省略会藏起路径中段，行/按钮的 tooltip 要给出完整文本（`row.set_tooltip_text(filename)`），否则用户无法确认是哪个文件。
- **状态栏等「一排短字段」窄宽度：先折叠、后省略**。只靠省略号会让整排字段塌成一串 `…`，逐个 hover 才知道是哪个，等于信息全丢。口径：宽度不足时按优先级**整个隐藏**字段，保证显示出来的字段永远读得完整；连最高优先级字段都放不下时才退化为省略号，tooltip 兜全文（先例：[statusbar_viewgtk.py](../setzer/document/statusbar/statusbar_viewgtk.py) 的 `_COLLAPSE_ORDER`：Todos → Labels → Zoom → 缩进 → 编码 → 语言，行/列永不隐藏；回归测试 [test_statusbar_narrow_collapse.py](../tests/python/test_statusbar_narrow_collapse.py)）。两个实现约束：折叠钩子必须挂在 layout manager 的 `do_allocate`（不是 widget 的 `do_size_allocate`，见 [gtk-pitfalls.md](dev/gtk-pitfalls.md) 3.3）；该容器横向 min/nat 必须返回 0，否则「折叠 → 侧栏变宽 → 内容列变窄 → 再折叠」会经 `Adw.OverlaySplitView` 的宽度封顶级联下去（同 ShortcutsBar 的正反馈环）。另两条防闪烁约束见 [gtk-pitfalls.md](dev/gtk-pitfalls.md) 3.4：隐藏字段的宽度取缓存（`measure()` 对不可见控件返回 0），放宽阈值比收窄阈值多让一个迟滞带。
- **Adw.ActionRow / Adw.WindowTitle 的标题与副标题默认只能结尾省略**：它们的 `title-lines` / `subtitle-lines` 属性不支持中间省略，必须取出模板内部的 `.title` / `.subtitle` 标签再设置。统一走 [ellipsize.py](../setzer/helpers/ellipsize.py)：`ellipsize_row(row)`（标题+副标题）、`ellipsize_row_title(row)`、`ellipsize_row_subtitle(row)`、`ellipsize_window_title(title_widget)`、`ellipsize_window_title_subtitle(title_widget)`、`ellipsize_middle(label)`。不要在业务代码里复制递归查找标签的逻辑。
- **重新写入标题/副标题不会丢设置**：`set_title()` / `set_subtitle()` 只改标签文本，之前设置的 `wrap` / `ellipsize` 仍然生效；只有改 `title-lines` / `subtitle-lines` 或显式重设标签属性才会影响省略是否可见。因此行在创建时设置一次即可。
- `Adw.SidebarItem` 的标题/副标题由 libadwaita 内部渲染，没有可取的标签，无法改中间省略——侧栏条目保持默认结尾省略，靠 tooltip 兜底。
- 只对**单行**控件做中间省略。允许换行的多行标签（`set_wrap(True)`）不要设置 ellipsize，两者互斥。

### 3.7 内容高亮与叠层标记

PDF 页面上的高亮叠加在不可控的纸面、文字和图片上，不是装饰。新增一种高亮前，先按本节归入语义角色、填充层级和描边规则；不要为单个功能新造颜色或默认加描边。

#### 3.7.1 颜色角色：蓝选择、琥珀关注、红删除、绿新增

| 语义角色 | 主题色 | 负责表达 | 典型场景 | 不用于 |
|----------|--------|----------|----------|--------|
| 选择 / 定位 | `accent_color`（`highlight_tag_preview`、`setzer_overlay_accent`、`setzer_accent_selected`、`setzer_focus_ring` 同属 accent 家族） | 当前选择、命中对象、跳转定位、位置移动 | 文字选择、块选择、AI 框选、SyncTeX 定位、diff `moved` | 搜索命中、待处理、警告、删除 |
| 关注 / 待处理 | `warning_color` | 需要查看或处理、但不是错误 | 搜索全部/当前命中、AI 批注源文本高亮、diff `change`、待定角标（空心） | 普通选择、删除、错误 |
| 删除 / 失败 | `destructive_color`（删除）、`error_color`（错误提示） | 删除的内容、真正失败 | diff `del`、构建/加载失败提示 | 搜索命中、AI 批注、待办/待定、普通警告 |
| 新增 | `success_color` | 新增的内容 | diff `add`、明确的成功/新增状态 | 普通状态、选择 |
| 中性浮层 / 边界 | `@popover_bg_color`、`@borders`、`@setzer_shadow_*` | 承载浮层和边界，不表达内容语义 | 查找胶囊、页码胶囊、编号角标、阴影 | 作为页面高亮的填充色 |

- **红与琥珀严格分工**：红色（`destructive_color` / `error_color`）只表示删除或真正失败；搜索命中、AI 批注、diff `change`/待定一律用 `warning_color` 琥珀，不因为“显眼”而升成红色。
- **Diff 四类语义固定**：add=`success_color`、del=`destructive_color`、moved=`accent_color`、change=`warning_color`；颜色只表达变更类别，不表达作者。颜色之外必须有编号、文字、图标或详情标签（见 §5.7）。
- 颜色不是唯一信息通道：每种高亮至少同时使用填充强度、描边、编号/计数或文字说明之一，保证色弱与高对比度下可辨。
- 兜底固定色只在 `ColorManager.main_window` 尚未初始化时使用，且色相与主题语义色一致；正常运行一律经 `ColorManager` 取色，不在绘制代码写死 RGB。

#### 3.7.2 填充层级与描边基准

| 场景 | 语义色 | 填充 alpha（普通 / 高对比度） | 描边（普通 / 高对比度） | 生命周期 |
|------|--------|------------------------------|--------------------------|----------|
| 文字选择 | accent | 0.30（沿用） | 无 | 选区存在期间 |
| SyncTeX 定位 | accent | 0.30 × 淡出系数（MULTIPLY） | 无 | 瞬时，约 1.75 秒淡出 |
| 搜索普通命中 | warning | 0.22 / 0.32 | 无 | 查找胶囊打开期间 |
| 搜索当前命中 | warning | 0.50 / 0.68 | 1.5px 同色，0.95 / 1.0 | 当前导航项 |
| 块选择（AI 选块） | accent | 0.25（沿用） | 1px 同色，0.80 | 对象命中期间 |
| AI 框选区域 | accent 家族令牌 | 外框 0.16，命中对象 0.30 | 1px `setzer_focus_ring`，0.80 | 框选/完成选择期间 |
| Diff add / del / moved / change | success / destructive / accent / warning | 0.20 / 0.30 | 1px 同色，0.65 / 0.95 | diff 视图；固定不淡出 |
| AI 批注源文本高亮 | warning | 0.25 / 0.35 | 无 | 批注存在期间（源码文本 tag） |

- **基础填充**：普通主题 0.20–0.30，高对比度提高到约 0.30–0.35；高对比度只提高 alpha，不换色（见 §3.5）。
- **当前项**：必须同时提高填充（约 0.50，高对比度约 0.68）并加同色描边；只有当前项允许比同类普通项更重，不能把全部命中都画成当前项强度。
- **描边线宽**：页面矩形默认 1px（CSS px，随 device 密度换算），只有多条同类命中中的“当前搜索命中”用 1.5px 以拉开层级；描边不改变几何命中区域或布局。
- **透明度集中管理**：`preview_presenter.py` 顶部按功能集中声明 `_*_ALPHA` 常量，框选等跨模块值集中在 `ColorManager.OPACITY_AREA_*`；绘制函数内不写裸 alpha 数值。主题敏感 overlay 缓存 key 必须包含取到的颜色与 alpha（§3.2）。
- 新增通道若暂不单设高对比度变体，普通档必须仍能读出边界：纯文本填充不低于 0.30（文字选择属此基线），对象命中填充不低于 0.25 且配同色描边（块选择属此基线）；仅作范围提示的框选外框可用更低填充（0.16）但必须配较浓同色描边（0.80，AI 框选属此）。新增的轻填充（<0.25）除框选外框外必须提供高对比度档。

#### 3.7.3 什么时候只填充，什么时候加描边

**默认只填充、不加描边**：

- 字形/文本级选择与命中：文字选择、搜索普通命中、AI 批注源文本高亮。轮廓贴着字形会形成密密麻麻的网格线，干扰阅读，填充已经足够表达状态。
- 同一类命中成批出现时，除当前项外的其余命中不加描边（搜索普通命中即是基准）。
- 瞬时定位（SyncTeX）不加描边：描边读作“持久对象边界”，瞬时闪烁不应伪装成常驻标记。

**加同色描边（例外，且只加在标记自身边界）**：

- 独立矩形/对象边界需要被辨认：块选择、AI 框选外框、diff 改动块（相邻块仅靠半透明填充分不清边界）。
- 当前项要从同色多条/多块中跳出来：搜索当前命中（浓填充 + 1.5px 描边）、当前 diff 项（角标正常着色，其余压暗）。
- 多色或多层叠加：diff 四类颜色、框选框与命中对象需要同色描边收口，避免相互渗色。
- 用空心态代替填充表达“待定”：diff 待定角标用 warning 空心 1px 描边，不用实心填充冒充已确认状态。

**不画外描边、外发光或投影**：

- 页面高亮不向外扩一圈外框，也不叠加多层描边/外发光/阴影；描边只用与填充相同的语义色。
- 浮在页面上的控件（查找胶囊、页码胶囊、缩放胶囊、编号角标）按 §3.4：常态用表面色 + 阴影，不画外围描边；聚焦时画内环，高对比度用 inset `@borders` 兜底。编号角标的 inset 描边属于控件与纸面的边界，不是页面内容高亮的外描边。

#### 3.7.4 通道隔离、叠放顺序与绘制约定

- **持久与瞬时分开**：搜索命中、选择框、diff 块、AI 批注是持久叠层，生命周期跟随各自功能开关；只有 SyncTeX 正向同步允许瞬时淡出。不要把持久高亮塞进瞬时通道（会被淡出循环清掉），也不要用同一数组同时承载两种生命周期。
- **叠放顺序（由底到顶）**：页面纹理 → SyncTeX 定位 → 搜索命中（先普通后当前）→ diff 改动块 → 文字选择 → 块选择 → AI 框选。上层标记不得遮死下层文字；当前/选中项靠强度与描边而非覆盖顺序取胜。
- **合成模式**：默认 `OVER`；`MULTIPLY` 仅保留给单层瞬时 SyncTeX accent 淡出。diff 多色多层和搜索/选择叠层使用 `OVER`，避免 MULTIPLY 叠加后越叠越黑、颜色失真。
- **对齐机制**：所有页面高亮栅格化进与页面纹理同尺寸的 device surface，再用与页面纹理逐字相同的映射绘制（分数缩放下才与文字严格对齐）；纹理未就绪时才允许短暂回退矢量矩形。缓存 key 同时包含几何、颜色与 alpha。
- 新增/修改高亮后，按本节逐项核对：角色色是否正确、基础/当前层级是否分清、描边是否只出现在该出现的地方、高对比度是否可辨、是否与既有叠层通道冲突。

### 3.8 列表搜索命中高亮

带搜索/过滤框的**结果列表**（`Adw.ActionRow` / `Adw.SwitchRow`）除了隐藏未命中行，还必须把**显示文本里的命中部分加粗 `<b>`**，让用户一眼看出为什么这条结果留在列表里。

- **适用范围**：命令面板、文档切换器（Open Documents）、Insert Snippet 弹窗、偏好设置片段库、文献管理 Library、拼写检查词典页、文档向导的 Beamer 主题/宏包过滤、帮助面板搜索结果行、文档结构大纲、构建日志面板。新加带搜索框的列表默认遵循本节。
- **例外与不适用**：
  - 编辑器正文与 PDF 页面里的搜索命中属于**内容叠层高亮**，按 §3.7 用 `warning_color` 琥珀填充，不用 `<b>`；两者的区分是「正文命中看色块、结果列表命中看粗体」。
  - 原生 `Adw.PreferencesDialog` 设置搜索、`Adw.ShortcutsDialog` 快捷键窗口用 libadwaita 内建搜索，不自绘高亮。
  - 符号面板是字形图标网格（`Gtk.FlowBox` + `Gtk.Image`，非文字标签）与 `Adw.SidebarItem`（库内部纯文本渲染）不做 `<b>` 高亮。
  - 代码自动补全只加粗「已输入前缀」（模糊命中不硬加粗，先例 `autocomplete_widget_viewgtk.py`）。
- **视觉只用 `<b>`**：不叠加前景/背景色、`underline`、`font-weight` CSS 或图标变色。结果行选中态已有 `accent-subtle` 底色，再叠色块会糊成一团，也违反 §3.7.1 的颜色角色分工。
- **按过滤语义选 helper（统一来自 [search_highlight.py](../setzer/widgets/search_highlight.py)，不手写正则拼 `<b>`）**：

| 过滤匹配方式 | 使用的 helper | 参数口径 | 先例 |
|--------------|---------------|----------|------|
| 单子串匹配（`needle in text.lower()`） | `highlight(text, needle)` | `needle` 取与过滤器一致的 `query.strip()`；`query` 为空时自动返回纯转义文本 | 构建日志、文档结构大纲、文献管理、拼写词典、Beamer 主题与宏包过滤 |
| 多词 AND 分词匹配（各词可命中不同字段） | `highlight_words(text, query_terms(query))` | `query_terms()` 统一 `casefold`、去重并按长度降序，避免短词（如 `sea`）吃掉长词（`search`）前缀；**不要**直接传未排序的 `query.split()` 而不管长度顺序 | 帮助面板搜索结果行、Insert Snippet、偏好片段库 |
| 归一化分词匹配（去重音/标点，如命令打分） | `highlight_words(text, 规范化词表)` | 词表与过滤器同源（命令面板用 `catalog.highlight_query_words`） | 命令面板 |
| 模糊子序列匹配（跳字命中） | `highlight_fuzzy(text, query)` | 传原始 `query`，过滤匹配器与它保持同一子序列规则 | 文档切换器 |
| 文本自带 HTML 实体（手册索引 `&amp;` 等） | `highlight_words(text, words, unescape_html=True)` | 先 `html.unescape` 再转义并插 `<b>`，避免把 `&amp;` 二次转义成字面 `&amp;` | 帮助面板、命令面板的手册行 |

- **Markup 与转义纪律**（配合 [gtk-pitfalls §4.8](dev/gtk-pitfalls.md)）：
  - 显式 `row.set_use_markup(True)`。`highlight` / `highlight_words` / `highlight_fuzzy` **内部已经调用 `escape_markup`** 转义 `& < >`，外层直接传原文；不要再包一层 `escape_markup`，也不要传已转义串。
  - **不强造高亮**：若结果靠关键词、别名或未显示字段命中（如命令面板搜 `search` 命中关键词为 `search` 的 `Find`，或 bib 条目只命中 `entry_type`），标题/副标题不含该子串时显示纯转义原文即可，绝不为了加粗改显示文案。字段若在独立子控件展示（如文献行右侧引用键徽标 `Gtk.Label`），可用 `label.set_markup(highlight(...))` 一并加粗。
  - **过滤与业务反查一律用原文，不用 `get_title()`**：`row.get_title()` / `row.get_subtitle()` 在 `set_title(markup)` 后返回的是**含 `<b>` 标签和 HTML 实体的 markup 串**（实测 `'<b>War</b>saw &amp; Co'` 原样返回）。
    - 拿它做过滤比对会出现「`A & B` 搜不到、`amp` 反而误命中」（结构大纲已踩，过滤必须用 `_title_text` 等原文缓存）；拿它反查字典键会查出 `preview_images.get('<b>War</b>saw')` 这种空值。反查标识在创建行时另存属性（如 `row.theme_name = name`、`row.package_label = label`）或用 `name -> row` 字典映射。
    - 更新高亮必须**回到原文重拼**再 `set_title()`，不能在上一轮返回的 markup 上重复包裹；查询清空时 helper 返回纯转义文本，`<b>` 随之清除。
- **测试**：纯 helper 行为进无显示单元测试；行 markup 断言可测 `row.get_title()` 字符串或内部 `Gtk.Label.get_text()`（注意前者含 `<b>`，断言别拿纯文本期望值去比对过滤态标题）。`test_row_markup_escape.py` 维护「含用户/磁盘文本的行必须经 `escape_markup` 或 `highlight*` 转义」的调用点清单，改 setter 形式时同步更新。

## 4 控件规范

### 4.1 输入框

**全局统一口径：所有用户可编辑的输入框（单行与多行）外观、聚焦行为与展示方式一律对齐原生 `Gtk.Entry`**。单行输入优先直接用原生 `Gtk.Entry` / `Gtk.SearchEntry` / `Adw.EntryRow`；多行输入（`Gtk.TextView`）必须走下方统一的自绘多行输入样式，逐项复刻 `Gtk.Entry` 的外观，不再另造卡片式输入框样式。libadwaita 1.9 / GTK 4 没有原生多行输入组件（`Adw.EntryRow` 与 `Gtk.Entry` 都只支持单行），所以多行输入才允许按本节统一包装 `Gtk.TextView`；若上游出现原生多行输入组件，应迁移替换 `text_input_card.py`。

| 类型 | 做法 |
|------|------|
| 原生 `Gtk.Entry` / `Gtk.SearchEntry` / `Gtk.SpinButton` / `Adw.EntryRow` | **首选**。沿用 Adwaita / GTK 主题内建外观，不覆盖背景、圆角、边框或聚焦样式，避免与主题、高对比模式冲突 |
| 多行输入（`Gtk.TextView`） | 统一调用 [text_input_card.py](../setzer/helpers/text_input_card.py) 的 `create_text_input_card()`，外观类 `.setzer-text-input-scroll` 只挂在外层 `ScrolledWindow`（内层 `TextView` 不挂外观类），**不得**再挂 `.card`、`.boxed-list` 或各写一份背景/圆角 CSS |

**自绘多行输入框的样式参数（与原生 `Gtk.Entry` 完全同源）**：

| 属性 | 统一取值 | 说明 |
|------|----------|------|
| 常态底色 | `var(--setzer-entry-fill)`（`color-mix(in srgb, currentColor 10%, transparent)`，即 10% 前景色填充） | 定义在 `style_gtk.css` 的 `window` 变量中，与 libadwaita 内建 `entry` 底色公式一致 |
| 常驻描边 | 无（`border: none`） | 不画 1px `@borders` 边框（高对比度例外见 §3.5） |
| 圆角 | **9px**（基准值，随界面缩放由 `zoom_css` 镜像放大） | 对齐 Adwaita / GTK 默认输入框圆角；**禁止** 12px（卡片圆角）、6px 或直角 |
| 聚焦内环 | 外框聚焦（`:focus-within`）时画 `inset 0 0 0 2px var(--setzer-entry-focus-ring)`（50% `var(--accent-color)`） | 只在外层 ScrolledWindow 画一圈，未聚焦不画环；颜色用 `var(--setzer-entry-focus-ring)`，不用 `@setzer_focus_ring`（60%）或硬编码色 |
| 文字内缩 | 默认 `text_margin=9`（四边 9px，与原生 Entry 左右 `padding: 0 9px` 对齐） | 调用方应尽量用默认值（不传 `text_margin`）；窄表单行内后缀、宽屏代码输入等确需偏离时可显式传值（左右优先对齐 9px 或其整数关系），但禁止改成与相邻原生输入框明显错位的值。占位文字/状态提示左缘与文字内缩一致 |
| 高对比度兜底 | `prefers-contrast: more` 下常态 `inset 0 0 0 1px @borders`，聚焦 `inset 0 0 0 2px @theme_selected_bg_color` | 已在 `text_input_card.py` 与 `style_gtk.css` 末尾统一实现 |

**绘制结构（避免圆角被盖住的关键）**：

- 多行输入框把 `.setzer-text-input-scroll`（含背景、圆角、聚焦环）挂在外层 **`Gtk.ScrolledWindow`** 上，并设 `overflow = HIDDEN`；内层 `TextView` 不挂 `.setzer-text-input-scroll`，其自身与 `> text` 节点背景必须透明、`border: none`、`box-shadow: none`（内层若再画 `:focus` 聚焦环会与外层叠成两圈）。把圆角样式直接挂在 `TextView` 上时，其直角背景或滚动视口背景会溢出圆角外框。
- 多行输入框的 **占位文字（placeholder）**：原生 `Gtk.Entry` 自带 `set_placeholder_text()` 与聚焦时占位隐藏行为；`Gtk.TextView` 无原生 placeholder，如业务确需占位提示，叠在 `Gtk.Overlay` 中并使用 `.dimmed` 标签，设 `set_can_target(False)` 让点击直接落到输入框上，并随 buffer 非空隐藏。非必要不添加额外工具提示条。
- **行为与展示**：
  - 点击输入框任意空白处（含占位文字区域）即聚焦并显示光标；获焦时出现 2px accent 内环，失焦恢复纯填充。
  - 多行输入默认支持回车换行、自动换行（`WrapMode.WORD_CHAR`）、文字超出最大高度后在框内垂直滚动（不出现横向滚动条，代码预览等 `hscroll=True` 场景除外）；Tab 键默认离开输入框切换焦点（`set_accepts_tab(False)`），除非该输入框专门用于代码/缩进编辑。
  - 需要回车提交的场景（如单行聊天发送）用原生 `Gtk.Entry` 的 `activate` 信号；多行输入（如 Git commit message）保留回车换行，用 `Ctrl+Enter` 提交并在按钮 tooltip 标明快捷键。

**自绘输入框清单（新增自绘输入框必须先归入本表）**：

| 场景 | 位置 |
|------|------|
| 多行输入统一入口（AI prompt、批注正文、评论输入、Commit/片段正文、信函地址、BibTeX 额外字段等） | [text_input_card.py](../setzer/helpers/text_input_card.py) `create_text_input_card()` |
| Git commit message（多行，引用同一 `--setzer-entry-*` 变量） | `scrolledwindow.git-commit-message` |
| 胶囊内嵌输入框（预览页码、PDF 查找胶囊） | `.preview-page-entry` / `.preview-search-entry`：底色由外层胶囊承载、圆角 999px 保持胶囊内圆形按钮形态，**聚焦环颜色仍统一用 `var(--setzer-entry-focus-ring)`** |
| 只读预览块（LaTeX / BibTeX / 代码预览） | 复用 `create_text_input_card()` 外框视觉以保持一致，但 `set_editable(False)` + `set_cursor_visible(False)`，不视为输入框语义 |

- 禁止给输入框单独指定其他灰底（固定 hex、自造灰值、`@card_bg_color`、`@view_bg_color`、按明暗主题各写一套）；也禁止复用 PDF/编辑器卡片的 `.card` / `.preview-card` / `.editor-card` 作为输入框样式。
- 语义状态（`.error` / `.warning` 校验失败）优先走 libadwaita 原生状态类，不自造红色背景或红框。
- 检查测试：新增/改动自绘输入框后，用 headless 测试核对样式类挂在 `ScrolledWindow` 外层而非 `TextView` 上，并跑 `test_project_manifests`。

### 4.2 窗口失焦（backdrop）

失焦视觉全部交给 libadwaita 的 `:backdrop`，全应用不写自定义 `:backdrop` 规则。

| 区域 | 失焦行为（官方） |
|------|------------------|
| `Adw.HeaderBar` / `Adw.ToolbarView` 顶栏 | 内容 `opacity: 0.5`，底色切到 backdrop 变体 |
| `.sidebar-pane` | 背景切到 `sidebar_backdrop_color` |
| 非 `.inline` 的 tabbar、searchbar、actionbar、banner | 按官方规则变暗 |
| `tabbar.inline` | 明确不变暗 |
| 内容区、编辑器卡片、快捷工具栏、列表选中态、输入框聚焦环 | 保持原样（官方行为） |

- 内容区与选中态不变暗是官方行为，不要额外补「变暗」。
- 主窗口标题栏是透明的：`headerbar { background-color: transparent }`。两个主题下 `headerbar_backdrop_color` 恰好等于 `window_bg_color`，因此失焦时可见的变化只有**标题栏自身内容** 50% 变暗；内容区、编辑器、预览保持原样。改标题栏底色时必须同时确认失焦态。
- 新增窗口优先用 `Adw.HeaderBar` + `Adw.ToolbarView`；自绘顶栏不会被自动变暗，也不要把普通内容伪装成 headerbar 来获得失焦效果。

### 4.3 无障碍名称

- 所有纯图标按钮都必须显式给出无障碍名称（`a11y.label_widget(widget, _('…'))`）。主窗口标题栏控件还应有 tooltip；其他区域只在确有补充价值时提供，不把 tooltip 当必需项，也不依赖它传达关键信息。已有 tooltip 时，无障碍名直接复用同一文案（**大小写也一致**），避免拆成两条 msgid；同一容器内若一个控件提供 tooltip，其余同类控件也应提供。**tooltip 不会成为无障碍名**——GTK4 不从 tooltip 推导 name，只有 LABEL 会被朗读。
- 无障碍属性属于规格，不是 best-effort：不要用裸 `except: pass` 吞掉设置失败（先例：结构树 `LEVEL` / 展开状态、符号面板 `Insert \xxx` 都曾因此静默失效）。统一走 [a11y.py](../setzer/helpers/a11y.py) 的包装，失败返回 False 交给测试断言。
- `update_property` / `update_state` 必须传两个**序列**（属性列表 + 值列表）；单值形式在 GTK 4 抛 TypeError。统一走 `a11y.update_property` / `a11y.update_state` / `a11y.label_widget`，[test_a11y_api_signatures.py](../tests/python/test_a11y_api_signatures.py) 会静态拦截单值调用。
- `Adw.Toggle` 自 libadwaita 1.7 起是 **model 而非 Widget**，没有 `update_property`；纯图标档位在构建/重建 `Adw.ToggleGroup` 后调用 `a11y.label_toggle_group(group)`，由它把 `label`（退回 `tooltip`）补到内部生成的按钮子件上（内部结构见 [gtk-pitfalls 2.2](dev/gtk-pitfalls.md)）。改用 `Adw.ViewStack` + `Adw.InlineViewSwitcher` 时，无障碍角色与名称由原生切换器（tab-list / tab，取自页面 title）提供，不需要再手工补。
- 自绘可点击控件必须保证同一操作有键盘路径，不能只依赖鼠标手势：文档结构展开器用方向键展开/收起；`SplitResizeHandle` 支持 Tab 聚焦 + 左右方向键调宽（Shift 为 1px 精调），聚焦时由 `.split-resize-handle:focus-visible` 画出 2px accent 内描边。
- 工具图标开关（`Gtk.ToggleButton`）同样属于图标按钮，必须给出无障碍名称，并用按下态表达「开」。
- 按钮不得用 `set_can_focus(False)` 关闭键盘可达；要避免点击抢焦点用 `set_focus_on_click(False)`，两者作用不同（先例：构建日志面板按钮显式 `set_can_focus(True)`）。

### 4.4 选择控件语义

| 场景 | 控件 | 约束 |
|------|------|------|
| 立即生效的二元设置 | `Adw.SwitchRow`（列表/弹窗内）、`Gtk.Switch`（工具栏） | 切换即生效，无确认步骤 |
| 2–5 个互斥可见选项 | 单选组：`Gtk.CheckButton` + `set_group()`，或 `Adw.ComboRow` | 选项一屏可见时优先可见单选 |
| 6 个及以上互斥选项 | `Adw.ComboRow` | 避免一长串单选行 |
| 视图 / 面板 / 模式切换 | `Adw.ViewStack` + `Adw.InlineViewSwitcher`（绑定页面时）；否则 `Adw.ToggleGroup` | 恒有一档激活，规则见 6.3 |
| 工具栏独立开关 | `Gtk.ToggleButton`（flat + symbolic 图标） | 配 tooltip 与无障碍 LABEL，见 4.3 |
| 多选列表 | 行前缀 `Gtk.CheckButton`（`Adw.ActionRow.add_prefix`） | 行内不要改用开关 |
| 单选 / 主从列表 | `Gtk.ListBox` 的 `SelectionMode.SINGLE` / `BROWSE` | 不再叠复选框 |
| 行内动作列表（增 / 删 / 移除等重复动作） | `Adw.ActionRow` 右侧 flat 图标按钮（`add_suffix`），列表用 `SelectionMode.NONE` | 动作就在被操作的那一行上，不配「选中 + 列表下方动作按钮」；不逐行刷红（见 6.2），配 tooltip 与无障碍 LABEL（见 4.3）；单动作行整行可点（见 4.6） |
| 卡片 / 偏好组内的整行动作（导出 / 导入 / 恢复 / 重置等单一动作） | `Adw.ButtonRow` | 行本身就是按钮，支持 start/end 图标与 `.suggested-action`；不要再包成 `Adw.ActionRow` + 后缀按钮 + `set_activatable_widget()` |
| 纯展示列表 | `SelectionMode.NONE` | 行内不放开关 / 复选框；行内动作按钮见上一行 |
| 菜单中的独立开关项 | 布尔 `Gio.SimpleAction`（stateful） | GTK 自动渲染为对勾，不要手写符号 |
| 菜单中的互斥项 | 非布尔 stateful action + target | GTK 自动渲染为单选圆点 |
| 一次性动作 | 普通 action | 不加任何选中指示符 |

禁止：

- 用开关表达多选，或用开关表达需要确认后才生效的选项（对话框例外见下）。
- 用互斥的 `Gtk.ToggleButton` 组替代 `Adw.InlineViewSwitcher` / `Adw.ToggleGroup`。
- 在菜单里用两条文案相反的普通项表达同一开关（如 Pin / Unpin），应改为单一勾选项。
- 手动给菜单项拼 `✓`、`•` 等字符；选中态交给 stateful action。
- 在同一个列表行里同时放复选框和开关表达同一种选择。

例外（保持现状，改动前先更新本节）：

| 场景 | 位置 | 理由 |
|------|------|------|
| 确认式对话框（Insert / Save / Apply）中的二元选项使用 `Adw.SwitchRow` | `insert_image`、`insert_table`、`document_wizard`、`project_build_configuration`、`document_properties`、`include_bibtex_file`、`page_snippets`（片段编辑器 Enabled） | HIG 总体更推荐开关，并未规定「需确认才生效」必须用复选框；项目统一使用 Adw 行组件，与偏好页样式一致。若标签无法清楚表达开关两态，改用复选框或单选按钮 |
| 预览「适合宽度」用 `Gtk.ToggleButton` 表示四档 fit 模式中的一档 | [preview_panel_viewgtk.py](../setzer/workspace/preview_panel/preview_panel_viewgtk.py) | 常用档位快捷入口 + 缩放菜单完整档位；presenter 仅在 `fit_to_width` 时置按下 |
| 构建日志过滤器用 `Gtk.ToggleButton` + 手写 popover | [build_log_panel_viewgtk.py](../setzer/workspace/build_log/build_log_panel_viewgtk.py) | 规避 `Gtk.MenuButton` 在底部面板 / `Adw.Dialog` 内无法二次点击关闭的已知问题。按下态只表达弹层开合，过滤生效另用非 `flat` 表达（见 5.3）。 |
| 主题选择器用 `Gtk.CheckButton` + `set_group()` 模拟单选并 CSS 重绘为色块 | [theme_selector.py](../setzer/popovers/theme_selector/theme_selector.py) | 自定义主题色块需要 CheckButton 的选中态；已设 `set_focus_on_click(False)` |

### 4.5 快捷键标注

凡是能把某个动作按出来的地方，都要在**同一行右侧**给出该动作当前的快捷键；不能按出来的地方，不要凭空标注。

**唯一数据源**

- 标注文本一律从 `settings['keyboard_shortcuts']` 现取，**禁止在视图里写键位字面量**。用户在偏好页改键后，菜单、tooltip、命令面板、快捷键窗口必须同时跟随，不需要重启或重开文档。
- 需要在菜单、tooltip、快捷键窗口或冲突检测中展示的应用级固定键，只能登记在 [shortcut_accels.py](../setzer/keyboard_shortcuts/shortcut_accels.py) 的 `ACTION_ALIASES`（跟随某个动作的额外别名）、`FIXED_ACCELS`（有 application accel 但不进偏好页的键）或 `FIXED_SHORTCUTS`（在偏好页与快捷键窗口**只读**展示的不可改绑键）。**不要**在视图里直接写死。Escape、文本编辑控制器等局部按键由相应事件处理路径管理，但同样不能在界面上凭空标注。
- 三个消费面（菜单 / tooltip / 快捷键窗口）必须能查到同一份答案，任一面对不上即为缺陷。
- **Keyboard 偏好页是全应用快捷键的唯一地图**：`keyboard_shortcuts` 里的每个键都要出现在 `SHORTCUT_CATEGORIES` 的某个分类里（可改绑，按钮式行）；不可改绑的键出现在 `FIXED_SHORTCUTS` 驱动的「固定键」只读组（`Adw.ShortcutLabel` 键帽后缀，不给捕获按钮；与命令面板、片段列表同款）。两者都不许遗漏——遗漏的键用户既看不见也改不掉。系统通用惯例（Ctrl+C 复制、PgUp/PgDn 翻页、Esc 关闭）不进只读组，它们只会把页面稀释成键盘说明书。

**三条渲染通道的分工**

| 键的宿主 | 菜单怎么标 | 备注 |
|----------|------------|------|
| application accel（`SETTINGS_KEY_TO_ACTION` 覆盖的动作） | **不要**传 `accel` 属性 | `Gtk.PopoverMenu` 自动按 application accel 渲染，改键即跟随；手动再写一遍会与真实键漂移 |
| document / LaTeX 层控制器（剪贴板、行操作、书签、插入类） | **必须**显式传 `accel`，值从 settings 现取 | 这些键不在 application accel 里，popover 渲染不出来 |
| 快捷键窗口 | `Adw.ShortcutsItem(accelerator=…)` | 空 accelerator 会渲染成空行，未绑定的条目不要追加 |

**格式化入口唯一**

- 纯文本显示统一走 `shortcut_tooltips.format_shortcut()`（tooltip / 对话框正文 / 引导文案 / 错误提示同源），或直接 `Gtk.accelerator_get_label(keyval, mods)`；能放控件的只读位置用 `Adw.ShortcutLabel`（见下）。
- `Gtk.accelerator_get_label` **必须传两个参数** `(keyval, mods)`。只传 accelerator 字符串会抛 `TypeError`；若外层还包了宽泛的 `except`，就会把 `'<Control>period'` 这类源码写法原样漏给用户（先例：首次引导页）。
- 修饰符书写顺序交给 GTK（它输出 `Shift+Ctrl+Z`），不要手拼、不要自行重排；`_normalize_shortcut` 仅供字符串比较，不用于显示。

**只读展示用键帽**

- 不可编辑的快捷键展示（只读固定键组、导入预览的冲突键、命令面板、片段列表、Insert Snippet 弹窗）统一用 `Adw.ShortcutLabel(accelerator=…)` 渲染成键帽（libadwaita 原生，与快捷键窗口同款），不要用 `Gtk.Label` + `format_shortcut()` 拼纯文本。可改绑的捕获按钮仍用 `Gtk.Button(label=format_shortcut(...))`：按钮外观表示可点改键，键帽外观表示只读。
- 只在 accelerator 能被 `Gtk.accelerator_parse()` 解析出有效 keyval 时使用 `Adw.ShortcutLabel`；解析失败的原始串留在副标题里连同原因展示（如 `Invalid key combination`），不要交给 `Adw.ShortcutLabel`（会渲染成空白并留 warning）。
- 同一行既有只读键帽又有操作按钮时，键帽先 `add_suffix`、操作按钮后 `add_suffix`（先展示再操作，与片段列表一致）；`set_activatable_widget()` 只绑操作控件，键帽本身不可交互。
- 放不下控件的纯文本位置（tooltip、`Adw.AlertDialog` 正文、说明句内嵌的键名、错误提示）继续用 `shortcut_tooltips.format_shortcut()`，不为键帽拆散句子或改译文。

**键位串书写规则**

accelerator 字符串对大小写和 keysym 名敏感，写错不报错、只是键不生效或渲染成空白（功能键 keysym 大写、特殊键不带尖括号、字母小写、标点用 keysym 名）。完整规则表与后果见 [dev/gtk-pitfalls.md](dev/gtk-pitfalls.md) 8.1。

**空值与一对多**

- 未绑定时**整条不显示**标注：不留空白后缀、不留空括号、不留占位符。
- 一对多（`Ctrl+G` / `F3` 同为「查找下一个」）各占一行并在标题里说明是额外别名，不要塞进同一行的括号里。

**同一物理键的多个 keysym 必须补别名**

判断依据不是「字符看起来一样」，而是 keysym / keyval 是否相同。同名操作要按键面补全，否则用户最自然的那次按键会静默无效：

| 操作 | 主绑定 | 必须补的别名 | 原因 |
|------|--------|--------------|------|
| 放大 | `<Control>plus` | `<Control>equal`、`<Control>KP_Add` | 不带 Shift 的那个键产生 `equal`（61），`plus` 是 43；小键盘是 `KP_Add` |
| 缩小 | `<Control>minus` | `<Control>KP_Subtract` | 小键盘是另一个 keysym |
| 查找下一个 | `<Control>g` | `F3` | 独立功能键 |

别名走 `ACTION_ALIASES`（附加到 settings 主绑定同一个动作的 accel 数组），因此偏好页改主键后别名仍保留，冲突检测也能看到它们。**不要**为别名再造一个 settings 键——那会变成两个可改绑的绑定，用户改了一个另一个还在生效。

**上下文键**

只在特定控件内生效的键（如补全弹窗的触发键与导航键）也放在 Keyboard shortcuts 页，但用**独立分组**，读写 `preferences` 段：它们随该页 `Reset to defaults` 重置，但不参与全局快捷键的导入/导出与夺键冲突检测。不要把这类键并入 `keyboard_shortcuts` 注册表——否则会被误当成全局绑定，既会误报冲突，导入时还可能把全局动作的键「夺走」清空。

**访问键（mnemonic / Alt+字母）**

- 访问键与可自定义的应用快捷键是两套机制：按钮、复选框、单选按钮、带标签输入控件和菜单项按 HIG 提供访问键；不要把它们登记进 `keyboard_shortcuts`，也不要求在右侧显示 `Alt+X` 标注。
- 标签使用 `_` 标记助记字符，并启用相应的 `use-underline`；同一窗口/菜单内避免重复。优先选用标签首字母或发音显著的辅音，翻译可按各语言习惯调整助记字母。
- 没有可见标签的纯图标按钮、动态内容或会产生歧义的控件不强行添加访问键；改用 tooltip、无障碍名称和既有快捷键保证可发现性。

**校验**

`tests/python/test_shortcut_display_consistency.py` 钉住上述规则：默认键位串的语法、默认值无重复绑定、注册表与默认值互相对齐、命令面板有键必显示、书签三键大小写与迁移、缩放别名齐备、偏好页分类覆盖全部可配置键、固定键表与实际注册互相对齐。新增快捷键时先跑它。

### 4.6 列表行整行点击

`Adw.ActionRow` 上只有一个可交互后缀或前缀控件（按钮、菜单按钮、文件选择器、链接、复选框 / 单选框等）时，用 `row.set_activatable_widget(widget)` 把整行设为点击热区，不要收窄到只点控件本身。此规则适用于全应用的偏好页、普通对话框、侧栏面板与弹层，不只是设置页。先例：快捷键页的导出 / 导入 / 重置行、首启引导的单按钮提示行、构建日志过滤弹层的类型复选行、导入预览的冲突策略单选行。

- 鼠标落在标题、副标题或行内空白处都触发同一个动作；视觉反馈交给 libadwaita 行激活态，不写自定义 hover CSS。
- 只在「行 = 单一动作」时使用。以下情况不设 `set_activatable_widget`：行内带开关、滑块、输入框（`Adw.SwitchRow` / `Adw.EntryRow` / 后缀为 `Gtk.Scale` 的 `Adw.ActionRow`），或行内有多个动作控件（编辑 + 删除、Pull + Push、Choose + Clear），避免整行点击与控件自身交互或动作选择冲突。
- 例外：行内唯一动作是立即生效的破坏性图标（如移除项目文件夹的 ×、删除预设的垃圾桶）时，保持只有图标可点，避免误触；破坏性动作本身有确认对话框的行（如 Clear / Reset）仍可整行可点。
- 新增或改造单按钮行时同时补上 `set_activatable_widget`；测试可直接断言 `row.get_activatable_widget() is button`。
- **整行动作优先 `Adw.ButtonRow`**：偏好页/卡片列表中唯一动作就是整行本身（导出、导入、恢复、重置等，不需要保留子控件外观）时，新实现直接用 `Adw.ButtonRow`（§6.4），不要再用 `Adw.ActionRow` + 后缀按钮 + `set_activatable_widget()` 拼。`ActionRow + set_activatable_widget` 保留给需要保留复选框、文件选择器、链接等子控件，或带副标题的行。现有 ActionRow 写法在下次改动该界面时迁移。

## 5 布局与容器

### 5.1 通用布局

- 圆角、间距、按钮尺寸使用组件默认值，不手写固定数值；同一界面内等价区块的间距保持一致。
- 自绘输入类控件的圆角**统一对齐原生 `Gtk.Entry`（9px）**，不再随相邻卡片取 12px（见 §4.1）；原生组件的主题默认圆角不显式覆盖。
- **圆角卡片内的内容不得露出直角**：带圆角背景的容器（`.card`、`boxed-list`、`.editor-card`、`.preview-card`、`.diff-card`、`.agent-terminal-card`）只负责画圆角底，子控件自己画的不透明底色/图像（`Gtk.TextView` / `GtkSourceView`、`ScrolledWindow` / `Viewport`、`Gtk.Picture`、WebView、`DrawingArea` 等）默认是直角，会盖住或溢出父级圆角，使四角看起来是方的。必须二选一处理：
  - 由容器裁剪：`container.set_overflow(Gtk.Overflow.HIDDEN)`，把子级绘制整体裁进圆角（先例 `.editor-card` / `.preview-card` / `.diff-card` / `.agent-terminal-card`）；`Gtk.Picture` 挂圆角必须同时设 `overflow = HIDDEN`，图像不会自动贴圆角（先例 `.ai-annotation-thumb` / `.ai-annotation-preview`）。
  - 由外层承载外观、子件透明：不能裁或需要保留子件自身圆角/焦点环时，把底色与 `border-radius` 画在外层容器上，内层视图及 `viewport` / `> text` 背景设透明、`border: none`、`box-shadow: none`（先例 `create_text_input_card()` 的 `.setzer-text-input-scroll`、`.git-commit-message`、`.git-output-card`）。
  - 禁止把裸 `Gtk.TextView` / `Gtk.Picture` 直接塞进带圆角的容器而在两者上都不做上述处理；多行文本输入/只读预览一律走 §4.1 的 `create_text_input_card()`。此条只约束单个卡片容器，包裹 boxed-list 的滚动容器**不要**加 overflow 裁剪投影（见 §5.5、[dev/gtk-pitfalls.md](dev/gtk-pitfalls.md) 3.2）。
- 纯说明文字不要包在卡片/带底框的容器里，避免制造可交互的错觉。
- 文本密集区不引入带边框的普通按钮；轻量入口用 flat 按钮 + `dimmed`。
- 底部可展开面板（peek / expanded）用 `Adw.BottomSheet`（`content` / `sheet` / `bottom-bar`），不要用 `Gtk.Revealer` 与手写拖拽自搭；先例：构建日志宿主（`document/document_viewgtk.py`、`preview_panel/preview_panel_viewgtk.py` 的 `build_log_host`）。
- 流式换行的容器（标签、chip、按钮带）用 `Adw.WrapBox`（1.7+）；需要固定格子与键盘网格导航时仍用 `Gtk.FlowBox`（符号面板、配色方案平铺）。
- 按钮尺寸与交互反馈遵循 Adwaita 默认规范，不手工硬编码尺寸或关闭原生点击动画。

### 5.2 内容限宽（Adw.Clamp）

在**更宽的固定容器**里给 preferences 风格的内容（`Adw.PreferencesGroup` + boxed-list、表单）限宽居中，避免列表横向铺满变成长条：可拖拽的主窗口内容区（welcome 页）、宽于内容弹窗（wizard 840 里夹 760、preamble 600 里夹 400）。`Adw.Dialog` 天生不可拖拽、宽度就是 `set_content_width`，**没有滚动层的表单弹窗**宽=内容宽时 clamp 是空转，不要加。

- **默认值不手设**：`Adw.Clamp()` 不设属性即官方默认 `maximum_size=600` / `tightening_threshold=400`（`adw-clamp-layout.c`），与 `Adw.PreferencesPage` 内建 clamp 一致。走 `Adw.PreferencesPage` 的页面自动享受，不用再包。
- **结构**：`ScrolledWindow → Adw.Clamp → 内容`（先例：wizard `wrap_content`、preamble_assistant）。
- **滚动列表表面固定带这一层默认 clamp**：分组卡片列表的滚动内容一律走 `ScrolledWindow → Adw.Clamp() → 内容盒`（先例：命令面板、Add / Remove Packages）。M 档 600 弹窗里 clamp 上限恰好等于内容宽，当下看不出变化，仍照写：这一层把「内容宽度」与「弹窗宽度」解耦，弹窗改档或将来加宽（并排双列、加侧栏）时限宽自动接管，不必逐处补。
- **非默认值收三档**：通用档位常量在 [helpers/clamp.py](../setzer/helpers/clamp.py)——`NARROW` 400/300（紧凑列表/弹层，锚定 libadwaita demo 的 Boxed Lists 页）、`WIDE` 760/520（并排双列布局，由并排算术推导）。官方默认不用常量，`Adw.Clamp()` 空构造即 600/400。
- **锚点驱动的特殊值仍就地手写并注释**，不硬塞进档位（例：welcome 页 520 的操作行与最近文档内容限宽）。不做无注释魔法数。
- **限宽值不是间距 token**：它属于内容宽度锚点（同标题栏 46px 基线一族），不进 `--setzer-spacing-*` 六档标度，Python 侧直接写数字。
- **不该用的地方**：双栏编辑器布局（project_search_replace——拉宽是有意设计）、侧栏整体（宽度走 fraction + 10px 边缘线体系，见 5.5）、宽度跟随内容的 MessageDialog。

### 5.3 空状态与状态反馈

面板/列表无内容时用 `Adw.StatusPage`（icon + 标题，可选说明文字），不留白板。同一界面还可能出现加载、失败、缺依赖等非内容状态，统一按下面的矩阵选择表现：

| 状态 | 表现 | 先例 |
|------|------|------|
| 首次无内容 | `Adw.StatusPage`：说明原因，有下一步时给动作按钮；窄侧栏加 `.compact` + `.sidebar-empty-state`（见 5.5） | [agent_terminal_viewgtk.py](../setzer/ai_fix/agent_terminal_viewgtk.py) |
| 全局加载 | 整窗空白 + 居中 `Adw.Spinner`，加载全部在后台完成；overlay 层 `set_can_target(False)` 不拦截输入 | [workspace_viewgtk.py](../setzer/workspace/workspace_viewgtk.py) `_loading_overlay` |
| 局部加载 | 只占相关区域的 `Adw.Spinner` + 一句状态文字 | [preview_viewgtk.py](../setzer/document/preview/preview_viewgtk.py) |
| 已有内容刷新 | 保留旧内容，轻量「Updating…」或 stale 提示；不整页换 Spinner、不踢走当前视图 | [preview_panel_viewgtk.py](../setzer/workspace/preview_panel/preview_panel_viewgtk.py) |
| 操作失败 | 说明发生了什么 + 下一步；保留旧结果并给日志等入口（先例：预览面板构建失败提示、Diff 排版失败的空状态原因 + 一次性 toast） | [preview_panel_viewgtk.py](../setzer/workspace/preview_panel/preview_panel_viewgtk.py)、[preview_panel_presenter.py](../setzer/workspace/preview_panel/preview_panel_presenter.py) |
| 缺少可选依赖 | 明确缺什么、影响范围、安装或替代路径；不伪装成普通「无内容」 | [web_preview.py](../setzer/typst/preview/web_preview.py)、agent terminal 不可用页 |
| 前置条件不满足 | 与「没有改动」区分，各给原因与入口（如 Diff 的无基线与无改动是两种状态） | [diff_review.py](../setzer/document/diff_view/diff_review.py) |

- 同一状态只用一种反馈通道，不在 Spinner、局部持续状态、Toast、模态框之间重复播报（通道选择见 §7）。
- Spinner 只用于无法立即显示现有内容、且确实需要等待的加载；可能在极短时间内完成的操作应延迟显示或不显示，避免一闪而过。已有内容刷新时优先保留旧内容。整窗空白加载层只用于启动、会话恢复等阻塞性初始化，不用于普通保存、构建或面板切换。
- `Adw.Spinner` 没有 `start()` / `stop()`，可见性即播放开关：隐藏状态层，不要让静止 spinner 留在页面上。尺寸按具体加载层级选择，不为凑图标档位覆盖；当前全局 48px、预览/更新等局部 32px 是既有视觉锚点（Spinner 尺寸走 `set_size_request` 的容器锚点，不属于 §3.3 图标档；不要把 48px 推广到 symbolic 图标）。
- **收起入口后仍生效的裁剪必须让入口可辨**：筛选条件在 popover 收起后继续裁剪列表时，入口按钮要留下可见差异，不得改用「关闭即清空」掩盖不可见状态——条件是用户刻意设置的。先例：Build Log 的 filter 按钮在非默认过滤生效时脱离 `flat`（同 welcome 页折叠按钮的 `flat` / 非 `flat` 约定），按下态仍只表达弹层开合；样式由 `BuildLogPanelPresenter._sync_filter_indicator` 在每次过滤值变更后回写，不另存一份状态。
- 状态文案遵守 §8.3。

### 5.4 文本密集区的轻量入口

状态栏等文本密集区域的可点击入口用 flat `Gtk.Button` 包 `caption` + `dimmed` 的子 label（先例：状态栏磁盘变更提示），CSS 上收敛按钮内边距与相邻 label 的视觉密度一致（见 `.editor-statusbar > button`），不引入带边框的普通按钮。例外：构建结果指示用彩色胶囊（`.build-status-pill`），仅警告为黄、有错误为红；颜色之外始终带图标与文字，且不增加状态栏高度。

### 5.5 侧栏

应用最大的自绘界面区域，有独立于弹窗/页面的节奏体系。实现锚点（46px 构成、行规格逐条数值）记录在 [style_gtk.css](../data/resources/style_gtk.css) 注释里，本节只放决策性规则。

**容器形态**

- **帮助不是右栏的一页**：LaTeX 手册是与当前文档无关的参考资料，右栏三档（PDF / TikZ / Diff）却都是同一份源码的投影——并进同一个分段控件会在概念上撒谎，还会带来两个真实缺陷（查手册顶掉正在看的预览；帮助显隐跟着文档走，没有 LaTeX 文档时 F1 直接失效）。现在它是独立单例窗口（`setzer/workspace/help_window/help_window.py`，`Adw.Window` + `Adw.ToolbarView`，`set_transient_for(main_window)` 且非模态，关窗只隐藏以保留 WebView 历史/搜索词/几何），`show-help` 动作常驻启用、不受文档前提限制。入口：F1 / 汉堡菜单 / 命令面板（`Open Help` 与手册页结果）、以及编辑器里 Shift+F1 的光标处速查（`setzer/document/command_peek/`）。application accel 不进独立顶层窗口，窗口内的 Ctrl+F 由它自己的 `Gtk.ShortcutController`（GLOBAL 作用域）接管。
- **侧栏导航优先原生切换器**：图标+文字的列表式侧栏导航（可带分组、筛选、空态、未读点/徽标）用 `Adw.ViewSwitcherSidebar`（libadwaita 1.9，控制 `Adw.ViewStack`，`activated` 信号配合抽屉开合）；左栏顶部的紧凑图标分段切换器与各页子视图切换器，迁移方向是 `Adw.ViewStack` + `Adw.InlineViewSwitcher`（`display-mode=ICONS`）——原生切换器自动与页面同步，`ViewStackPage.set_visible()` 控制档位显隐、`needs-attention` / `badge-number` 直接产生未读圆点/数字徽标，不再维护镜像 `ToggleGroup`、`_syncing_*` 标志与整组重建。现有手写切换器在改动对应界面时随迁移。
- 左侧栏（结构/AI/git/协作四页）= `sidebar_split`，右栏（只有 PDF 预览一个面板）= `preview_split`，均为 `Adw.OverlaySplitView`。右侧预览在窗口窄于「三栏平铺最小总宽」时折叠为浮层抽屉；左侧栏更积极让位：右侧内联时，若保留左侧会让编辑器低于 `WINDOW_MIN_WIDTH` 的可用宽度，左侧先折叠为限宽抽屉（`left_sidebar_should_collapse`）；窗口再窄到连三栏最低配置都放不下时两侧都折叠。三栏阈值不是固定像素：由左栏工具栏最小宽 + 编辑器列最小宽（`EDITOR_MIN_WIDTH`）+ 右栏工具栏最小宽实时算出，字体/DPI/缩放变化后重算（`breakpoint.set_condition`），避免在已塞不下三列的宽度上继续挤压。
- **两栏都打开时不让右栏被压窄**：右栏最小宽按「与折叠状态无关的最坏情况」测量（含返回按钮、面板工具栏里的窗口按钮），既作为 `preview_split` 的折叠阈值，也写进 `preview_split` 的 `min-sidebar-width`（PX 单位，仅内联时；折叠为全宽抽屉时重置为 1）。Adw 会按它把侧栏放宽到内容最小宽，编辑器先让位，因此不会出现右栏工具栏/PDF 被裁切。总宽仍不够时由左侧先让位、再整体折叠为抽屉。
- **抽屉的退出入口**：`Adw.OverlaySplitView` 折叠时忽略 `sidebar-width-fraction`，直接使用 `max-sidebar-width`（宽窗为了允许大比例拖动设为 4000）。左栏在 `_update_left_collapse` 折叠时把 `max-sidebar-width` 收到 `SIDEBAR_NARROW_MAX_WIDTH`（320sp），抽屉不再铺满整窗，点击抽屉外即可收起；整窗另有 `WINDOW_MIN_WIDTH`（480px）下限，避免折叠后单栏编辑器被卡片/正文边距与行号槽裁切；右栏预览需要完整宽度（表格/PDF），保留全宽抽屉，靠工具栏行首的返回按钮退出（`setzer/widgets/panel_back_button.py`，`go-previous-symbolic`，文案复用既有 `Back`）。返回按钮只在该 split view 的 `collapsed` 为真时显示（显隐由 `workspace_viewgtk._sync_preview_back_buttons` 同步），并在收起动画期间保持可见，避免工具栏控件在滑动途中跳位。
- **窄窗下两个标题栏侧栏开关是单击动作**：覆盖抽屉是浮在内容上的临时视觉层（左侧的开/关状态仍按普通开关持久化），按钮只表达「点一下开抽屉 / 再点一下关抽屉」，不保留按下态——折叠时恒为未按下（`workspace_presenter._sync_sidebar_toggle` / `_sync_preview_toggle` 强制），否则只显示编辑器时按钮却显示按下。开/关判断只看 `split.get_show_sidebar()`（抽屉真实显隐，点击外部后为 False），不看被强制熄灭的按钮；抽屉开合由 `workspace_controller._toggle_narrow_sidebar` / `_toggle_narrow_preview` 处理，点击后立即 `set_active(False)`（带 `_setzer_syncing` 抑制回写）。右侧折叠/展开由 presenter 监听 `notify::collapsed`：折叠强制关闭抽屉并按快照恢复；左侧折叠只切换内联/覆盖，显隐沿用折叠前的状态（开着的侧栏继续以覆盖态显示，不先收起要求再点开）。窄窗里用户点外部/Esc 收起左侧抽屉时，`notify::show-sidebar` 会把关闭意图写回 workspace，窗口再拉宽也不会重新出现。
- **全局窄窗只冻结右侧预览**：右侧进入折叠时快照进入前的 preview 显隐（`workspace_presenter._enter_narrow_mode`），这段时间只有预览开关改动不写 `window_state`（`workspace.set_pane_state_transient(..., side='preview')`），右侧退出折叠时按快照恢复（`_leave_narrow_mode_if_expanded`）。左侧栏不进入快照：它按普通开关语义保留开/关，开着的折叠后继续以覆盖态显示，用户收起后窗口拉宽也不再出现；左侧的偏好变更照常持久化。切文档等自动路径只在抽屉关着时保持关闭，不会把已打开的抽屉弹开或悄悄收起。
- **缩放时侧栏不能闪一帧**：`Adw.OverlaySplitView` 默认在 collapsed 变化时自动 show/hide 侧栏；展开时自动 show 会让“宽窗本来关着”的侧栏在覆盖→平铺瞬间先出现再被恢复流程收起。两个 split 都设 `pin-sidebar=True`，显隐完全由 presenter 的 `animation_prefs.set_show_sidebar` 控制（点外部/Esc/滑动手势仍改变 show-sidebar，不受影响）；`workspace_presenter._apply_snapshot_visibility_immediately` 仍在 `notify::collapsed` 的同一调用栈按快照兜底隐藏右侧预览（只隐藏、不显示，避免顶开覆盖抽屉）。折叠阈值本身也留死区：`_update_narrow_breakpoint` 变化小于 16px 不更新，折叠期间不把阈值降到当前窗宽 +16 以下；左侧让位判断有 24px 迟滞——都是为了不让返回/窗口按钮随折叠换位造成的几像素测量差在边界上反复折叠。
- **组件事实：`Adw.OverlaySplitView` 没有原生可拖拽分隔条**（只有触屏边缘滑动手势，宽度由 `sidebar-width-fraction` 控制，min/max 只是钳制首选值）。NeoSetzer 在左右分栏边缘另加了透明应用级热区 `SplitResizeHandle`，把鼠标水平拖动换算成 fraction；这不是 Adw 原生分隔条，也不会绘制额外分隔线。
- 左栏拖动范围为 10%–45%，右栏（预览）为 15%–85%，与偏好设置外观页滑杆共用 `helpers/split_widths.py` 的范围常量；Adw 仍按侧栏与内容的最小宽度做最终分配钳制。`collapsed` 抽屉状态下热区禁用，避免影响窄窗触屏滑动和点击外部关闭。
- 拖动与滑杆都修改同一个 fraction；`notify::sidebar-width-fraction` 负责防抖持久化，已打开的偏好页滑杆由 `settings_changed` 回填。不要另建像素宽度或第二份比例状态。
- 拖动只是鼠标快捷方式，等价的键盘入口必须存在：`SplitResizeHandle` 可 Tab 聚焦，左右方向键调宽（Shift 为 1px 精调，见 §4.3），偏好页滑杆是另一条可达路径。拖动换算（含 RTL 镜像、NaN/无穷防护、边界钳制）统一走 [split_widths.py](../setzer/helpers/split_widths.py)，新增拖动入口不得绕过该模块。
- **宽度下限按顶部工具栏自适应**：左右栏都不写死像素下限。`MainWindow` 在样式生效后测量各栏顶部 `.sidebar-toolbar` 的最小宽度——左栏取各页（含第二行子视图/分类行）最大值，右栏取预览工具栏的值——再作为该栏的 `set_size_request` 下限；实宽仍随 fraction 走。字体、DPI、缩放变化时重新测量。中间列下限由标题栏（`document_stack_overlay` 的 measure-overlay，只取 minimum）与 `DocumentView` 的 200px 兜底共同决定。

**宽度策略：不用 Clamp**

- 侧栏宽度 = fraction（边缘拖动 / 滑杆调节 + 持久化），内容横向对齐走 10px 边缘线（§2.2 edge 档）；Clamp 的居中钉宽与边缘线体系冲突，侧栏整体不用（§5.2 豁免）。

**46px 垂直基线**

- `.sidebar-toolbar` = 6px 顶 + ≥34px 内容 + 6px 底 = 46px，与主窗口 `.setzer-headerbar`（覆写 libadwaita 默认 47px：对称 6px 内边距 + min-height 46px）等高，保证编辑器列/标签条/预览卡片顶边对齐；改任何侧栏工具栏高度前先读 style_gtk.css `.sidebar-toolbar` 注释。
- 第二行（子视图切换器行）顶距归零，行间空隙由第一行的 6px 底距承担；`.sidebar-tree` 列表顶距同理归零，不叠加官方 navigation-sidebar 自带的 6px padding-top（会出 12px 空档）。

**预览页头三段式**

- 预览面板工具栏与左侧栏互为镜像——常驻控件在左、档位/面板切换在右，不把所有按钮堆到行尾（先例：Git 页 Changes/Commits 在左、面板切换器在右）。行序为：常驻工具（放大镜 / 区域选择 / 演示 / 弹出窗口）→ 当前档位专属控件（Pending/Accepted 切换、Refresh Diff）→ 居中状态文本 → 模式切换档位 → More 收纳；主窗口再 prepend 返回按钮、append 窗口控制组占住行首与行尾。
- 行序集中在 `preview_panel_viewgtk` 构造末尾的一处 append 块声明，不在各控件的构造点分散 `toolbar.append()`——构造顺序不表达布局意图，读布局只需要看那一处。
- 常驻工具排在档位专属控件**之前**：进入 Diff 档多出切换器与刷新按钮时，常驻按钮的位置不平移。
- 中段空白由 `stale_label` / `diff_count_label` 之一占据 hexpand 弹簧（`_sync_center_spring` 二选一），构建失败提示与 Diff 计数都在工具组与档位切换之间居中；弹簧同时是 `Gtk.WindowHandle` 下的拖动热区（issue #15），不要让任何一行被按钮铺满。
- 弹出为独立窗口时按同一切分迁移：工具与状态文本进 HeaderBar 左组，模式切换与 More 进右组，标题仍按窗口全宽居中；两枚状态文本在独立窗口内取消 hexpand，收回主窗口还原。

**行规格**

- 结构页三列表用 `Adw.Sidebar`（官方行规格）；文件树手写但统一走 `.sidebar-tree` / `.navigation-sidebar` 样式：行高 36px、row 本体 padding 0（覆写官方 0 8px）、行内盒 14px padding 不动。
- 普通列表行密度用 `.compact-rows`（先例：git 历史列表、build log 的 boxed-list + compact-rows 范式）。

**空状态**

- **左侧栏专属**：`Adw.StatusPage` + `.compact` + `.sidebar-empty-state`（min-height 220px），图标 64px——HIG 图标档位 16/32/64/128，空状态属「占位图形」取 64，禁 48（§3.3）。左栏空间窄，缩小空态避免喧宾夺主。
- **右栏（预览）用默认尺寸**：右栏一般足够宽，不缺 StatusPage 默认那档呼吸感，空态只挂 `.compact`，不加 `.sidebar-empty-state`。紧凑空态不外溢到右栏。
- `Adw.Sidebar` 过滤后为空时用其内建 placeholder 机制接管空态，不另摆 StatusPage。

**滚动**

- 长内容（git 文件列表等）包 `ScrolledWindow`：窗口变矮时滚动区压缩到面板高度，不得把页面撑出窗口。
- 列表容器**不要**加 overflow 圆角裁剪：那会连 boxed-list 的卡片投影一起裁掉。要投影完整，边距必须留在**滚动视口内部**（参照官方 `PreferencesPage` 的 `clamp > box { margin }`，加到 ListBox/内容容器上；加在 ScrolledWindow 外面无效）。详见 [dev/gtk-pitfalls.md](dev/gtk-pitfalls.md) 3.2。

### 5.6 滚动与响应式

- 一个表面只有一个主纵向滚动层：弹窗、面板、偏好页不嵌套 `ScrolledWindow`。`Adw.PreferencesPage` 自带滚动，再包一层滚动容器会形成双滚动条——偏好内容直接用 `Adw.PreferencesGroup` 装进普通容器（先例：外观设置页）。
- **同一弹窗里的多个列表共用这一个滚动层**：先例 Add / Remove Packages——可用 / 已安装两段分组卡片排在同一个 `ScrolledWindow` 内，不再各套一个固定 200px 的滚动区。逐列表套滚动区有两个实际代价：一是把两层纵向滚动嵌进同一个表面，二是固定高度几乎不可能是行高的整数倍，段末永远露出被截成半行的条目。
- 改成单滚动层后，**动作按钮要跟着挪到行右侧**（选型见 4.4 行内动作列表）：列表不再被截成固定高度，段末的「选中一项 + Add / Remove 按钮」会被推到几百像素之外，用户点不到自己刚选的那一行。行右侧 flat 图标按钮让动作始终落在被操作的那一行上。
- 顶栏（HeaderBar / ToolbarView）、搜索栏、底部操作区固定，只有内容区滚动。
- 短列表按内容自然高度（滚动视口内首行 `set_valign(START)`，见 [dev/gtk-pitfalls.md](dev/gtk-pitfalls.md) 3.2），长列表在**该表面的那一个**滚动区里滚动：不得把窗口或弹窗顶出屏幕，也不得压缩到不可见。固定高度加在滚动区上，不加在单个列表上（见上两条）。
- 窄窗降级优先用 `Adw.Breakpoint` 调整**结构**，不靠缩小字号或间距硬塞。普通内容区按钮遵守 HIG「图标或文字二选一」；标题栏工具按钮、分段控件，以及图标承载状态/对象身份而非装饰的 chip（如文献引用条目）属于例外，可用 `Adw.ButtonContent` 同时呈现图标与文字。例外中的文字设 `can-shrink`，圆形菜单按钮保持自然宽度。先例：侧栏低于三栏平铺阈值（实测动态条件）折叠为抽屉（[workspace_viewgtk.py](../setzer/workspace/workspace_viewgtk.py)）、向导自适应布局（[test_wizard_adaptive_layout.py](../tests/python/test_wizard_adaptive_layout.py)）。欢迎页与首次引导的胶囊主按钮使用纯文字，不再添加装饰图标。
- 6.5 的双栏宽弹窗（project_search_replace）依赖桌面宽度，是有意设计；若确需窄窗支持，加 breakpoint 切换单栏视图，而不是缩窄 `set_content_width`。
- 响应式检查覆盖两个维度：窄**宽度**（折叠、单栏切换）与矮**高度**（滚动区压缩、顶栏与操作区不丢失）。

### 5.7 Diff 审阅

Diff 面板（PDF 矩形高亮与文本详情共用一套管线）按「审阅状态」设计，先例 [diff_review.py](../setzer/document/diff_view/diff_review.py)、[preview_presenter.py](../setzer/document/preview/preview_presenter.py)：

- 变更语义四类：add / del / moved / change。颜色用语义色（success 绿、destructive 红、accent 蓝、warning 琥珀），填充/描边 alpha 与高对比度变体收敛在 presenter 常量里，不在各处手写；颜色与描边遵循 §3.7（普通 diff 块用 1px 同色描边区分边界，不用外发光），颜色之外必须有文字、图标或详情标签（先例：[diff_change_dialog.py](../setzer/document/preview/diff_change_dialog.py) 的分类标签），保证色弱与高对比度下可辨。
- **不区分作者**：不要重新加入 All / Agent / You 过滤片、归属色带或归属徽章——这是刻意移除的设计，工具栏只显示改动数。
- **结果通知只靠未读圆点，不发成功 toast**：基线里的 agent 归属是累计标签，不代表本轮是谁改的；按它弹「agent 改了 N 处」会在用户后续手改时反复误报。未在 Diff 档查看的新结果由档位图标右上角的未读圆点（`set_diff_unread` / `_sync_diff_unread`）表达，进 Diff 档即消；toast 只保留给 diff 排版失败，且按**失败链只弹一次**（`_diff_failed_toast_shown` 锁到成功或清空为止，不靠 8s 时间节流重复提醒），持久失败原因连同首条 TeX 错误详情显示在 Diff 空状态页，toast 只给短文案 + `Details` 按钮跳转过去。预览面板的 ToastOverlay 挂在 `PreviewPanelView.content_frame` 最外层（包住 `stack_overlay` 的页码/缩放胶囊），由 `PreviewPanelPresenter` 注入各 `PreviewView`，toast 不压在任何胶囊下面。
- 「接受」只改变审阅状态（收起高亮、退出导航与计数），不修改文档；「撤销」才写回旧文本。已接受块的内容再次变化时重新出现。
- **改动导航与编号**：工具栏只保留改动数与全量/已接受切换；上一处 / 接受当前 / 下一处是 PDF 画布右缘竖排的悬浮胶囊按钮组（外层 6px 内距胶囊承载 `@popover_bg_color` + 软阴影，内层 34px 圆按钮，与下方缩放胶囊同范式；不占工具栏、不参与窄栏 More 折叠）。每处改动高亮左上角挂编号角标（与 AI 批注角标同一锚点），几何复用 AI 批注角标（20px pill、强调色）；编号取 compare 改动号 `n`（与详情弹窗、排版裁剪一致），接受后不重排。当前项角标颜色正常，其余用 `--setzer-opacity-dim` 压暗、悬停恢复。

- **待定与批量接受**：「待定」是待审块上的标记，不改变文档，入口只放在点击改动打开的详情弹窗里（`Undecided` 切换按钮），不塞进右侧悬浮胶囊。待定块的角标改为空心琥珀描边（`.undecided-badge`），仍参与导航与计数。右侧胶囊上方另挂一枚独立胶囊按钮：无待定块时显示 `Accept All`，有待定块时显示 `Accept Others (N)` 且跳过它们；即使没有待定项也始终显示。批量接受弹出带 `Undo` 的 toast 恢复接受/待定集合。
- **Accepted 视图**：不再生成合成临时 PDF，而是在完整 diff PDF 上把叠加层反向过滤为只显示已接受块；点击已接受块打开同一详情弹窗，提供 `Restore` 取回，取回后自动切回 Full 并定位到该块。
- 更新中保留旧结果（状态表现见 5.3）；Git 基线在检测到新提交后自动前移；未跟踪文件的「整篇新增」必须解释原因，不能只显示一片红。
- 结果码要区分：identical（无改动）、no-baseline（无基线）、queued（等待结果）、引擎不可用——不能都显示成「没有改动」。

### 5.8 时间序列列表（最新在最上）

按时间追加的列表与消息流统一**最新在最上、最旧在最下**（同 `git log` 的默认顺序）：新条目从顶部插入，初始滚动位置与自动跟随都朝顶部。

- **输入区在列表上方**：消息流的输入行（含引用 / 提及按钮与 `@` 补全弹层）固定在消息列表**上方**，不放在页面底部——发送后输入框与刚发出的消息同屏可见。补全弹层从输入框下沿展开，避免展开时把输入框顶离原位。
- **适用范围**：Chat 消息流、Git Commits 列表、History 与 Labels 时间线，以及后续新增的按时间追加的动态 / 通知 / 消息列表。先例：[chat_panel.py](../setzer/workspace/sidebar/collab_page/chat_panel.py)（输入区 → 消息列表，最新置顶）。
- **不适用**：按名称、路径、行号等稳定键排序的列表保持自然顺序（如 Comments 按未解决优先、路径、行号排序）；持续追加的日志 / 终端输出（构建日志、Agent 终端）是「流」，保持旧在上、新在下并自动滚到底，便于按阅读顺序追读。
- **自动跟随**：新条目到达时，只有用户已停在顶部（正在看最新内容附近）才自动滚回顶部；用户向下翻阅较早消息时不打断其位置。新条目只插入顶部，不移动旧条目的相对顺序。

## 6 弹窗与浮层

### 6.1 弹窗组件

使用 `Adw.Dialog`、`Adw.PreferencesDialog` 等弹窗组件时，禁止同时保留系统默认右上角关闭按钮（右上角 X）和手动添加的 Close/Cancel 按钮。自建 `Adw.HeaderBar` 的弹窗（`Adw.Dialog` + headerbar 内容）必须在该 **`Adw.HeaderBar`** 上调用 `set_show_end_title_buttons(False)` 禁用默认关闭按钮，仅保留单一手动关闭入口——这是 HeaderBar 的 API，`Adw.Dialog` 本身没有；`Adw.PreferencesDialog` 自带标题栏结构，不适用本条。

例外：无手动关闭按钮的弹窗不调用本 API——默认 X 就是唯一的关闭入口，禁用它会移除唯一的入口（先例：Add / Remove Packages、检查更新）。检查更新是状态页型弹窗（`Adw.StatusPage` + 按钮列，没有 Cancel/Close 文字按钮），右上角 X 即唯一入口，Esc 由 `Adw.Dialog` 原生处理。

### 6.2 HeaderBar 按钮布局

| 位置 | 控件 | 约束 |
|------|------|------|
| start 侧（LTR 为左） | 返回上级：`go-previous-symbolic` 图标按钮；关闭独立弹窗：Cancel / Close | 多页同窗口导航用单一返回箭头；Cancel / Close 文字按钮最多 2 个文字按钮中的 1 个 |
| 中间 | 次要操作 | 统一降级为 flat 图标按钮并配套 tooltip |
| end 侧（LTR 为右） | 主确认按钮 | 通常带 `suggested-action`；与破坏性响应并存时按下方唯一性规则取舍 |

即 HIG 的 action dialog 形态：标题栏两颗主按钮，Cancel 在 start、肯定按钮在 end，由 GTK 按文字方向镜像。肯定按钮用具体动词（Insert / Save / Include），禁用 OK / Done 这类泛化标签。Cancel 不加 `.flat`——官方样式里 headerbar 只有图标按钮默认扁平，文字按钮自带淡底就是官方长相。

- **返回上级用 Back 箭头，不用 Cancel 按钮**：同一弹窗内多页上下级跳转（先例：文献管理 Library → Entry → Insert Citations / Edit Entry）的左上角一律用 flat 的 `go-previous-symbolic` 图标按钮（tooltip「Go Back」），语义是回到上一级、弹窗仍然存在，且草稿守卫照常生效。`Cancel` 文字按钮只用于独立弹窗中「点一下整个弹窗就消失」的取消语义（与 Close 同义）；不要用 Cancel 表示页面内返回，也不要用返回箭头去关闭整个弹窗。
- **上下级切换用 NavigationView，不用平面 Stack 滑动**：同窗口多页导航（根页 + 二级页/三级页）用 `Adw.NavigationView` + `Adw.NavigationPage`（每页设稳定 tag，全部 `add()` 持久持有），进入下级 `push_by_tag()`、返回上级 `pop_to_tag()`，由 libadwaita 提供与设置页子页相同的原生入栈/出栈动画与层级阴影（新页从前进方向滑入，返回时原路滑出）。不要用 `Gtk.Stack` 的 `SLIDE_LEFT_RIGHT` 自己伪造页面关系——它只有平面平推、无层级阴影，且按子页索引决定方向，无法准确表达前进/返回。弹窗内要保留 Esc = 关闭弹窗语义时设 `set_pop_on_escape(False)`，返回按钮仍由自己维护以经过草稿守卫。
- **标题栏搜索框**：会过滤列表/偏好内容的搜索框放进 `Adw.HeaderBar`，采用 libadwaita `Adw.PreferencesDialog` 搜索的原生模式（先例：文献管理 Library 页）：
  - start 侧放 `Gtk.ToggleButton` 搜索按钮（`edit-find-symbolic`，tooltip「Search」）；若该页已有标题栏主按钮（如加号），搜索按钮紧随其后，主按钮仍占最左位。
  - 标题区用 `Gtk.Stack` 在「页面标题/来源切换器 ↔ 搜索框」间切换；搜索框仍经 `Adw.Clamp` 取 `NARROW` 推荐限宽 400/300 并居中，激活时聚焦。
  - 搜索框是标题栏内 34px 高控件，由 46px 单行标题栏自然垂直居中，上下各留 6px（`sm` 档）；不要再把它拆成标题栏下方独立内容行，也不要给搜索框上下叠加 12px 内容外边距。列表内容直接从标题栏下方开始，按对话框统一 `md` 档留 12px。
  - 该模式有明确退出态：Esc（`stop-search`）或再次点击搜索按钮退出搜索、清空过滤并还原原标题，不关闭弹窗；没有可搜索来源时搜索按钮置为 insensitive。仅当搜索框是「常驻过滤框且无退出搜索态」时才按 §6.2 Esc 条款用 `close_dialog_on_stop_search()` 还原关闭弹窗。

行为细则（HIG dialogs / buttons 页口径）：

- **Return 键**：确认弹窗创建主按钮后调用 `Adw.Dialog.set_default_widget(主按钮)`（libadwaita 1.5+）。两个例外：破坏性主操作不绑，防误触（先例：project_search_replace 的 Apply All）；已有自己的 Return 语义的不重复绑（先例：wizard 的 EventControllerKey 处理 Return → Next/Create）。表单类弹窗给 `Adw.EntryRow` 加 `set_activates_default(True)`，行内 Return 直通主按钮（先例：外观页 AI 工具表单）。
- **insensitive 直到可确认**：必选项未定时主按钮 `set_sensitive(False)`，选完置 True；此时 default widget 的 Return 自然无动作，不必再写守卫（先例：insert_image、bibliography save）。
- **强强调每视图至多一个**：HIG 的口径是同一个视图中，`suggested-action` 与 `destructive-action` 合计至多一个。普通 action dialog 的唯一主确认按钮可用 suggested；删除/丢弃/还原磁盘版本等破坏性或不可恢复操作可用 destructive，此时同一对话框内的 Save / Restore / Apply 等安全动作不再加 suggested。内容区 / 行内的重复动作按钮（添加、设为激活等）用默认样式；列表中重复出现的 Delete / Reset 也不逐行刷红，改用普通或 flat 图标按钮，在确认对话框中再将唯一的最终破坏性响应标红。构建按钮在 idle / building 两态间切换 suggested / destructive 是同一位置的互斥状态，不算两个并存按钮；任何强强调动作都不绑定危险的默认 Return。
- Esc 关闭由 Adw.Dialog 原生处理，语义即 Cancel（见 [dialog_viewgtk.py](../setzer/dialogs/helpers/dialog_viewgtk.py) 注释），不要在单个弹窗里拦截。原生 Esc 是挂在 floating / bottom sheet 的 `sheet_bin` 上的 LOCAL shortcut，只有焦点在弹窗子树里才生效；焦点在编辑器或为空时（典型：后台事件弹出确认框）由承载窗口的 `DialogEscapeController` 在冒泡阶段兜底关闭 `visible-dialog`。`Gtk.SearchEntry` 还会先消费 Esc（`stop-search`），焦点在搜索框时上述两条都失效：可收起的搜索栏接 `stop-search` 收起搜索态，常驻过滤框用 `close_dialog_on_stop_search()` 还原「关闭弹窗」，弹层里的搜索框直接 `popdown()`。
- **标题相对整个 HeaderBar（即窗口全宽）居中**，不随两侧按钮宽度浮动。官方 Adw.HeaderBar 内部是 GtkCenterBox，GtkCenterLayout 全宽居中、仅在标题会被某侧按钮压住时才往内推；两侧按钮宽度不等（Cancel 宽于 Close、Next 换 Create）是常态，标题钉在窗口正中不动——这是刻意设计，否则按钮一变宽标题就跳。不为凑居中去平衡两侧按钮宽度；确有严格真居中需求的特例用 `Adw.HeaderBar:centering-policy=STRICT`（size group 强制两侧等宽）。空间不够时标题先压缩省略（Adw 设 shrink-center-last=FALSE），按钮组保宽。

### 6.3 分段控件（Adw.InlineViewSwitcher / Adw.ToggleGroup）

面板/模式切换统一用 libadwaita 原生切换组件，不用互斥 `Gtk.ToggleButton` 组。

- **绑定页面的档位优先用 `Adw.ViewStack` + `Adw.InlineViewSwitcher`**（1.7+）：`InlineViewSwitcher` 就是分段控件形态（支持 `.flat` / `.round`、`display-mode` 取 `ICONS` / `LABELS` / `BOTH`），与 `ViewStack` 自动双向同步；页面 `set_visible()` 会自动隐藏对应档位，无障碍角色为 tab-list / tab。`needs-attention` / `badge-number` 的原生圆点 / 数字徽标目前只有 `Adw.ViewSwitcher` / `Adw.ViewSwitcherBar` 呈现（1.9.1 的 `InlineViewSwitcher` 内部 `Adw.Toggle` 没有这两个属性）。已迁移先例：侧栏面板切换器（`setzer/workspace/sidebar/sidebar_viewgtk.py`）、文档结构页子视图（`document_structure_page.py`）、Collaboration 子视图（`collab_page.py`）、AI 页 Annotations/Agent、Git 页 Changes/Commits；新增页面绑定档位一律用这套组合。`InlineViewSwitcher` 不暴露逐档 tooltip 入口：图标档位的 tooltip 与无障碍名统一经 `setzer/helpers/view_switcher.py` 的 `set_page_tooltip()` 补到内部按钮上，不要在各处直接摸 `get_first_child()`。
- **标题栏里的视图切换用 `Adw.ViewSwitcher`**（图标+文字，`policy` 控制横排 / 竖排），窄窗可用 `Adw.ViewSwitcherBar` + `Adw.Breakpoint` 降级；先例：协作讨论窗（`discuss_window.py`）。
- 只有档位不绑定 `Adw.ViewStack` 页面（或需要非页面状态同步）时才单独用 `Adw.ToggleGroup` 手动绑定；此时仍按下方规则维护双向同步。先例：预览工具栏 PDF/TikZ/Diff 与待审/已接受切换（PDF 与 Diff 共用同一个 `PreviewView`，档位不对应独立页面，2026-12 评估后保留 `ToggleGroup`）、To-Dos 的 This Document/All Documents、Comments 过滤 Open/All、AI 页 Current/History、符号页分类档。
- **一档一个「当前文档的投影」**：预览工具栏的档位是同一份源码的三种呈现（PDF / TikZ 片段 / Diff），因此可以并列；与当前文档无关的资料（LaTeX 手册）不属于任何一档——帮助曾是第四档，2026-12 改为独立参考资料窗口（`setzer/workspace/help_window/help_window.py`），因为它与文档无关，且查手册会顶掉正在看的预览。
- **胶囊（`.round`）只给「紧凑二元开关」，不给多档或满宽分段**：判据是档位数与布局形态，不是单纯的「两档」。两档、短标签或图标、不 `hexpand` 的紧凑开关用 libadwaita 内置 `add_css_class('round')`（底槽 `border-radius: 17px`、选中档 `14px`，不写自定义 CSS），与常规圆角矩形分段形成层次区分。先例：Git 页 Changes/Commits、AI 页 Annotations/Agent（均为 `.round` `InlineViewSwitcher`，见 `setzer/workspace/sidebar/git/git_page_viewgtk.py`、`setzer/workspace/sidebar/ai_page/ai_page_viewgtk.py`）、协作讨论窗 Open/All（`.round` `ToggleGroup`，`setzer/collab/discuss_window.py`）。反例同样是两档但 `hexpand=True` 满宽等分的：AI 页 Current/History、Todos 的 This Document/All Documents、Diff 的 Pending/Accepted——胶囊端头拉满一行会变形，保持默认形态；三档及以上（预览 PDF/TikZ/Diff、侧栏面板切换）自然用默认圆角矩形。
- 单独使用 `Adw.ToggleGroup` 时：恒有一档激活。`get_active()` 是 guint 索引，未选中时返回 `G_MAXUINT` 而非负数，兜底判断必须写 `active >= group.get_n_toggles()`，不要写 `active < 0`（永不成立）。
- 单独使用 `Adw.ToggleGroup` 时，程序化 `set_active` 触发的回调（以及与 `Gtk.Stack` 的镜像同步）用 `_syncing_*` 标志位压掉，防止同步循环；绑定页面的档位改用 `Adw.ViewStack` + `Adw.InlineViewSwitcher` 后不需要手写这层同步（若保留标志，仅限区分「程序化写入 vs 用户点击」，注释要写明该用途）。

### 6.4 偏好项行组件

偏好设置页统一用 Adw 行组件，不用裸 `Gtk.Switch` / `Gtk.ComboBox` 拼装：

| 设置类型 | 行组件 |
|----------|--------|
| 开关 | `Adw.SwitchRow` |
| 单选 / 下拉 | `Adw.ComboRow` |
| 数值 | `Adw.SpinRow` |
| 文本输入 | `Adw.EntryRow` |
| 整行动作（导出 / 导入 / 恢复 / 重置等） | `Adw.ButtonRow` |
| 折叠的高级选项 | `Adw.ExpanderRow` |

确认式对话框（Insert / Save / Apply）同样使用上表行组件；开关选型的理由见 4.4，不再援引「确认后生效必须用复选框」的旧说法。

- `Adw.ActionRow` 用于需要副标题、后缀控件（开关 / 下拉 / 输入 / 按钮）或自定义内容的应用；整行动作优先 `Adw.ButtonRow`，不要把裸 `Gtk.Button` 直接加进 `Adw.PreferencesGroup`（会浮在卡片外）。
- 整行动作行的 `Adw.ButtonRow` 本身就是点击热区，不需要再配后缀按钮或 `set_activatable_widget()`。

### 6.5 弹窗默认尺寸与可调性

`Adw.Dialog` 宽度收三档加特例，对齐 §5.2 的 clamp 锚点；`set_content_width` 必须取档或写注释锚点：

| 档 | 宽 | 适用 | 先例 |
|----|-----|------|------|
| S | 400 | 选择器/窄工具 | include_latex、include_bibtex、document_switcher/chooser |
| M | 600 | preferences 风格、表单、列表、面板（默认档） | palette、insert_image 等 |
| L | 760 | 带大网格/大预览的构建器 | insert_table（= clamp `WIDE`） |
| 特例 | — | 档位装不下的有锚点布局 | wizard 840（并排算术）、diff_change 480（预览浮层）、project_search_replace 720（并排双栏，§5.2 豁免的有意拉宽） |

- M 档与 clamp 默认值（600）重合：preferences 风格弹窗的内容宽与 clamp 上限完全咬合，不再出现「窗口 640/680、内容 600」的隐性错位。
- **高度不设档**：内容驱动，取自然高或按内容定值；修改尺寸时在行内写一句内容依据（如 project_build_configuration 的「560：设置页内容 + 头尾控件」）。
- **可调性是组件天性，不手动设置**：`Adw.Dialog` / `Adw.PreferencesDialog` 从设计上**不可拖拽**（libadwaita 内部对承载窗口 `gtk_window_set_resizable(FALSE)`，也没有 `set_resizable` API），`set_content_width/height` 即设计尺寸，改值即改设计；`Adw.Window` 查看器窗口才可调。禁止给任何 Adw 弹窗写 `set_resizable`——PyGObject 上直接 AttributeError。
- `Adw.Window` 查看器（git diff、PDF 预览、Agent 终端）**豁免档位**：`default_size` 按内容身份设值并写注释（git diff 980×620 代码审阅横向优先、PDF 520×720 纸张竖版比例、终端 720×520 常规窗口比例）。

### 6.6 右键菜单

右键菜单统一使用原生 `Gtk.PopoverMenu` + `Gio.Menu`，不手写 `Gtk.Popover`/`ListBox` 仿菜单；菜单项排版、分隔线、键盘导航交给 Adwaita。§4.4 已登记的例外优先，新增菜单不得照抄例外实现。

例外：`Adw.Sidebar` 与 `Adw.TabView` 通过 `menu-model/setup-menu` 托管的菜单由 libadwaita 内部创建，应用不自定义其宽度、箭头或光标定位；动作分组、目标上下文与关闭清理仍须符合本章。若必须使用本章的光标角点定位，应改为自定义 `Gtk.PopoverMenu` 实现。

**组件与定位**

- 调用 `set_has_arrow(False)`，不显示指向箭头。
- 标准菜单设置 `set_size_request(288, -1)`；288 是**最小宽度**，不是固定宽度，长文案或动态内容仍可撑宽。
- `set_pointing_to()` 的矩形必须使用**实际接收右键事件的 widget 坐标系**，popover 也挂在同一 widget 上；不能挂到外层容器，否则会引入 gutter、padding 或布局偏移。
- 矩形取光标处的 `1×1` 区域：`x=int(x)`、`y=int(y)`、`width=height=1`。
- 光标默认对齐菜单**左上角**，不是顶边中点。对自建 `Gtk.PopoverMenu` 调用 `set_halign(Gtk.Align.START)`，让 GTK 使用 `SOUTH_WEST → NORTH_WEST` 锚点；RTL 由 GTK 自动镜像。不要用 `set_offset(菜单宽度 / 2, 0)` 抵消默认居中，也不要手算屏幕坐标；纵向空间不足时由 GTK 翻转，横向空间不足时由 GTK 滑动贴边。
- 大尺寸锚定弹窗（如 AI 批注输入框）不能只依赖 GTK 翻转：下方放不下时它会翻到锚点上方，锚点靠上时结果会贴住窗口顶边。弹窗前按窗口内锚点上下可用高度主动 `set_position()`，下方更宽裕就选 `Gtk.PositionType.BOTTOM`。先例：[annotation_popover.py](../setzer/document/ai_annotations/annotation_popover.py) 的 `_adaptive_position`。
- 菜单宽度可以随上下文变化，角点锚定不依赖宽度，因此不需要在 popup 前 `measure()`，也不需要缓存实际宽度后重锚。GTK4 的 `Gtk.Widget` 没有 `allocation` 属性，`notify::allocation` 不是可用的宽度变化通知。

参考实现：[Document Structure](../setzer/workspace/sidebar/document_structure_page/structure_viewgtk.py)、[源码右键菜单](../setzer/workspace/context_menu/context_menu.py)、[PDF 右键菜单](../setzer/document/preview/context_menu/context_menu.py)。

**内容与动作**

- 按语义使用 `Gio.Menu.append_section()` 分组；危险操作单独成段并放在末尾，不混入常用操作。
- 菜单项使用真实 `GAction`，通常注册到最近窗口并采用 `win.*` 动作名；弹出前记录被右键的目标对象，激活时读取该目标，不把模型对象塞进动作参数。
- 动作复用既有业务链路，不为右键入口另写一套实现；启用态每次弹出前按当前目标刷新。惰性注册必须幂等。
- 开关、互斥选择与快捷键标注分别遵循 §4.4、§4.5，不在视图里手拼勾选符号或键位字面量。

**事件与生命周期**

- 列表行右键使用 secondary `Gtk.GestureClick`，在 `CAPTURE` 阶段 `CLAIMED`，避免顺带激活该行；双击第二下不重复弹菜单。正文等已有 secondary controller 的区域不重复挂手势。
- popup 后 `map` 时 `grab_focus()`，保证键盘可立即导航；不能用 `set_can_focus(False)` 代替。
- `closed → activate` 的清理顺序、临时菜单解挂与同步 `popup()` 冲突重试属于 GTK 生命周期陷阱，实现细节统一见 [dev/gtk-pitfalls.md](dev/gtk-pitfalls.md) 1.3。设计层只要求：清理不得影响动作执行，持久菜单不残留右键上下文到 F8 菜单或下一次右键。

## 7 轻反馈与打断（非必要不打扰）

打扰阶梯（从轻到重）：

| 层级 | 组件 | 适用 |
|------|------|------|
| 最轻 | 状态栏 / 行内标记 / 相关区域的持续状态 | 界面本身已能表达结果，或状态只属于某个面板 |
| 轻 | `Adw.Toast` | 非模态的事件反馈（复制成功、已加入信任目录等），可带一个直接相关的动作 |
| 重 | `Adw.AlertDialog` | 用户明确操作后需要做出决定的场景，遵守 6.1 |
| 最重 | 模态弹窗 | 用户主动触发的不可逆 / 有后果操作确认；不得用于未经用户操作就弹出的后台事件 |

- 反馈默认落在能表达清楚的最轻一档。
- **不新增窗口级全局 `Adw.Banner`**：主窗口的 Shortcutsbar 使全局提示条的位置和节奏难以协调，不在顶栏/快捷栏附近插入横贯窗口的 Banner。此为项目对 HIG 的明确布局例外，不是 Banner 组件本身不可用。
- **内容视图内部的持续状态可以保留**：PDF 预览、文献管理等具体视图顶部、只影响该内容的 `Adw.Banner` 或等价持续状态不属于窗口级全局 Banner（先例：外部 PDF 变更、文献库外部修改）。新实现优先复用所属面板已有的状态区，不把局部提示提升到主窗口层。
- **局部持续状态与 Toast 的判据**：提示消失后用户会不会失去关键状态或唯一入口？会，且状态只属于某个内容视图 → 放在该视图内部持续显示；若无法提供合适的局部状态区，可用 `timeout=0` 的 Toast 保留到用户处理，但不得重复堆叠。不会、入口已由持久控件表达 → 普通 Toast + 动作按钮（[toast.py](../setzer/helpers/toast.py) 支持 `button_label` / `on_button_clicked`）。
- **严重错误不能一概用短 Toast**：简单、非关键错误才用自动消失的 Toast。保存失败、打印失败等若可能造成内容丢失、需要重试/另存/选择处理方式，应使用所属文档或面板内的持续错误状态、可重试的 `timeout=0` Toast，或在用户点击「查看/重试」后打开对话框；不得用几秒消失的提示替代关键错误信息。
- **编程式打开文档一律静默**（synctex 跳转、侧栏 include、结构树、build log、AI 映射等）：`open_document_by_filename` 保持默认 `notify_if_already_open=False`，只有用户显式发起的打开（文件选择器、最近文档）才传 True。
- **例行成功不提示**：界面本身已可见的结果不再另发 toast——保存后标题/标签已变化、导出完成即文件选择器关闭、面板切换本身可见、构建结果由按钮区常驻的 Success!/Failed(N)! 与构建日志 BottomSheet（peek/expanded）表达，不再发结果 toast。
- **弹窗与 toast 不叠加**：同一结果已经由模态框或 BottomSheet 展示时，不再补 toast；只有弹窗被开关抑制、且没有其他界面展现时，才用 toast 承担反馈（且同一条失败只提示一次）。
- **重复事件必须收敛**：同一原因反复触发的提示走 [toast.py](../setzer/helpers/toast.py) 的 key 节流（先例：预览失败 8s、换行环绕提示）；构建结果（成功/失败、自动或手动）一律不发 toast；一次性告警用 one-shot 标志位（先例：`auto_build._untitled_warned`、`workspace._persistence_warning_shown`）。
- **打断的边界**：对话框只作为用户明确操作的直接结果出现。外部文件变化、自动恢复、后台构建/保存等未经当前用户操作触发的事件，不直接抢焦点或弹出模态框；优先使用相关文档/面板内的持续状态、非模态 Toast（必要时 `timeout=0`）或系统通知。确实必须由用户立即决定否则无法继续的安全场景，先在本节登记具体例外并说明为什么非模态入口不足；节流只能防止连环弹窗，不能把意外弹窗变成合规交互。
  - 已迁移：单个文档的外部磁盘变更/删除显示在所属文档状态栏，用户点击后才打开决策对话框；不使用全局 Banner。
  - 已迁移：启动时的崩溃恢复不再弹模态框——残留条目挂成窗口内非模态入口：有所属文档的条目常驻显示在该文档状态栏（与外部磁盘变更同一范式），其余在欢迎页列出，主菜单另有永远可达的兜底项；用户点击入口后才打开恢复/丢弃决策对话框。用户做出选择之前，恢复副本与清单条目一律保留，正常退出也不清理，下次启动继续提供入口。未处理异常的开发诊断弹窗是另一项现有例外，仍须节流并提供日志出口（先例：`exception_handler` 30s 窗口）。

## 8 工程约定

### 8.1 翻译调用的时机

`_` / `ngettext` 由 setzer.in 启动时注入 builtins。类体在模块导入时求值，过早调用 `_` 会 NameError——翻译调用必须推迟到 `_build_ui()` 等运行时路径（先例：theme_selector 的 THEME_MODES 存原文）。gi-free 且需单测的模块，用 builtins 委托 + 回退的包装函数（先例：[build_status_text.py](../setzer/helpers/build_status_text.py)，其复数包装 `_ngettext` 已在 po/meson.build 声明 keyword）。

- **丢弃式解包会破坏注入**：任何模块里写 `_, x = ...` 会把 str 写进模块全局 `_`、遮蔽 builtins 查找，此后该模块所有 `_(…)` 报 `TypeError: 'str' object is not callable`。丢弃项必须用具名变量接（任何名为 `_` 的赋值都会中招）。

### 8.2 动画

所有 Stack / Revealer 过渡统一经 [animation_prefs.py](../setzer/helpers/animation_prefs.py) 的 `set_transition()` 设置，**禁止裸调 `set_transition_type`**——CI 的 AST 检查会拦截（[test_animation_prefs.py](../tests/python/test_animation_prefs.py)），保证「减弱动画」偏好一处生效。

- `Gtk.Revealer` 的曲线固定为 ease-out-cubic；需要别的缓动（如链接目标提示条改用 ease-out-quad）时，用 `Gtk.Widget` 自绘缓动容器（先例：`preview_viewgtk.TargetBarRevealer`）。入口仍必须读 `animation_prefs.is_reduced()` 直接跳末值，同样不得裸调 `set_transition_type/duration`；卡片/容器不要再用 CSS 过渡去配合它，两套时钟不同步会读成“先顶起再回落”。

- `RevealerTransitionType.NONE` 收起时仍按子控件全高申请尺寸；需要完全收起用 Stack `NONE` + duration 0，Revealer 保留滑动 type + duration 0。
- 减弱动画有两个来源：应用偏好 `reduce_animations` **或** 系统 `gtk-enable-animations=False`（GNOME 无障碍「减少动画」）。[animation_prefs.py](../setzer/helpers/animation_prefs.py) 已取或合并并监听变化，业务代码只读 `is_reduced()`，不要自己读系统设置。
- 临时翻转 `gtk-enable-animations` 只能经 `animation_prefs.no_transition()`：它会在翻转期间抑制自身的 notify 回调，避免把临时改动记成系统偏好。禁止在别处直接改这个全局开关——那会连带关掉窗口/对话框动画。

### 8.3 界面文案

依据 [GNOME HIG · Writing Style](https://developer.gnome.org/hig/guidelines/writing-style.html)。与本节冲突时以 HIG 为准；确需偏离时在改动说明里给出理由。

#### 8.3.1 总体

- 文案短、准、可扫读；优先用用户熟悉的领域词，不用底层实现术语。
- 指代界面部件时用 GNOME 标准术语（如 pointer / window），不另造词。
- 英文源文案用美式英语拼写（color、behavior），专有名词与 API 名保持原样。
- 保持中性口吻，避免「你 / 我的」；确需指代用户所属物时用「你的」。
- 不要把一句话拆到多个控件里；避免 `i.e.` / `e.g.` 等拉丁缩写，改写成「即 / 例如」。
- 省略号统一用 `…`，不用三个英文句点 `...`。

#### 8.3.2 大小写

- **header capitalization**：用于标题、分组、窗口/对话框标题、标签页/视图标题、状态页标题，以及不构成完整句子的短控件标签（按钮、开关、菜单项、工具提示）。
  - 这里的「菜单项」只指真菜单——主菜单、次级菜单、右键菜单（`GtkPopoverMenu` / `Gio.Menu`），出处 [HIG · Menus](https://developer.gnome.org/hig/patterns/controls/menus.html)：*"Label menu items with verbs for commands and adjectives for settings, using header capitalization."* `Adw.ComboRow` 展开后虽然长得像菜单，**不按这条走**，见下。
  - 偏好行必须按控件类型判断，不能给所有 `Adw.*Row` 一刀切：`Adw.SwitchRow` 的标题用 header；`Adw.ComboRow`、`Adw.EntryRow`、`Adw.SpinRow` 以及其他下拉、输入、字段标签用 sentence；普通 `Adw.ActionRow` / `Adw.ExpanderRow` 的标题按标题短语处理，副标题与说明文字用 sentence。
  - 首末词、四字母及以上单词、动词与名词、连字符各段均大写。
  - 冠词（a/an/the）、连词（and/but/or/nor/for/so/yet）与不超过 3 个字母的介词（as/at/by/in/of/off/on/per/to/up/via）小写。
  - 专有名词、缩写、文件扩展名与 LaTeX 命令（`\ref`、`\end` 等）保持原样。
- **sentence capitalization**：用于正文、说明文字，以及会读成句子或接续其他内容的控件标签（复选框、单选按钮、滑块、文本输入、字段标签、下拉框标签）。只大写首词和专有名词。
  - **下拉框的条目也用 sentence**：`Adw.ComboRow` 的 `Gtk.StringList`、`Gtk.DropDown`、以及文件选择器里 `Gtk.FileFilter` 的显示名。出处是模式页而非 writing-style——[HIG · Drop-Down Lists](https://developer.gnome.org/hig/patterns/controls/drop-downs.html)：*"Label drop-down lists using sentence capitalization"* 与 *"Use sentence capitalization for drop-down list items."*
  - [writing-style 页](https://developer.gnome.org/hig/guidelines/writing-style.html)只说了 combobox 的**标签**用 sentence，对**条目**未置词；不要拿它那句 "menu items → header" 去反推下拉条目，那会得出与模式页相反的结论。判断下拉条目大小写时以模式页为准。
- **heading style**：普通标题写成短语，省略助动词与冠词（「Three Documents Updated」，不是「Three Documents Have Been Updated」）。
- **informal heading style**：Toast、Banner 等反馈标题可以写成保留冠词、助动词的完整句子，但必须使用 sentence capitalization；不要同时套用普通标题的省略规则和 header case。示例：`File has changed on disk`、`Save failed`、`App is potentially unsafe`。

#### 8.3.3 标点与省略号

- 单句文案结尾不加句号；只有多句段落才在句间和句末保留句号。
- 省略号语义：执行动作前还需要用户进一步输入、选择或确认，例如 `Save As…`、`Find…`、`Delete…`。确认框里最终立即执行的按钮（`Delete`、`Save`）不加；`Properties` / `Preferences` 这类只打开窗口、标签本身不表示动作的入口也不加。
- `Building…`、`Starting Preview…` 等进行中状态不是动作按钮：省略号表示等待中的持续状态，不与命令入口的「尚需输入/确认」混为一条判定。能明确给出进度或结果时优先写具体状态，避免长期停留在空泛的省略号。

#### 8.3.4 错误与空状态

- 写「发生了什么 + 下一步能做什么」，不写裸 `Failed`，也不把异常堆栈或内部术语当主要说明。
- 缺少依赖的提示可包含包名（如 `gir1.2-webkit-6.0`），但安装命令交给帮助与文档，不塞进弹窗正文。

#### 8.3.5 警告与提示语

依据 [GNOME HIG · Writing Style](https://developer.gnome.org/hig/guidelines/writing-style.html)、[Banners](https://developer.gnome.org/hig/patterns/feedback/banners.html)、[Dialogs](https://developer.gnome.org/hig/patterns/feedback/dialogs.html)、[Toasts](https://developer.gnome.org/hig/patterns/feedback/toasts.html)。HIG 没有单独的「警告文案」条目：严重度由组件、`dialog-warning-symbolic` 与语义色承担，文字只遵守通用写作规范。

- **选组件**（沿用 §7 打扰阶梯）：解释性说明用 dimmed 正文或 `Adw.PreferencesGroup` 的 description；风险警告用行内警告；持续状态用所属视图内的 `Adw.Banner`；破坏性后果需用户决定用 `Adw.AlertDialog` 确认框；一次性非关键反馈用 `Adw.Toast`。
- **行内警告统一组件**：[inline_warning.py](../setzer/widgets/inline_warning.py) 的 `InlineWarning`（`dialog-warning-symbolic` + `.warning` 色 + 可换行 label，默认字号，不加 `caption`）。不要只染警告色而不带图标，也不要写无图标的纯文字警告。设置项相关的警告放在被警示控件之前；输入区实时校验的警告放在输入区下方。
- **不加严重度前缀**：图标和警告色已经表达严重度，正文不再写 `Warning:` / `注意：` / `Please note:`。直接写「后果 + 触发条件 + 可采取的动作」。
- **口吻**：中性，避免 `you` / 「你」；不用 `Please`，用命令式（`Save the document first`，不是 `Please save the document first`）。
- **标点**：单句文案结尾不加句号；只有包含两句及以上时，句间和句末保留句号。`…` 只表示还需用户输入/确认（§8.3.3）。
- **Banner**：标题用 informal heading style（单句不加句号），尽量短；确需补充原因时最多再跟一句，长解释放行内说明或组描述。成功反馈走 Toast，不要与错误/警告共用同一个无区分的 Banner。
- **中文译文**：避免「它可以在…时导致」这类直译腔；按中文语序重写，不保留英文的代词与句式。

### 8.4 界面缩放

应用支持整体 UI 缩放（Ctrl+加减/0），机制见 [ui_zoom.py](../setzer/app/ui_zoom.py)，新增界面时遵守：

- 标准控件文字与 `pt` / `em` / `%` 字号由 GTK DPI 设置（`gtk-xft-dpi`）驱动，自动跟随缩放；**不要**再给 `pt` / `em` / `%` 乘 UI 倍率，否则会双重放大（实测 11pt 在 96→144 dpi 下宽 90→130px，0.9em 随默认字体 ×1.5）。
- CSS 的 `px` 不随 DPI 变化：自定义 `-gtk-icon-size` 的 px 由 [zoom_css.py](../setzer/helpers/zoom_css.py) 按倍率生成镜像样式表跟随缩放，其余 `px` 几何量由 `scale_css_lengths` 整表缩放；新增图标声明必须能被其解析，改动后跑 [test_zoom_css.py](../tests/python/test_zoom_css.py)。
- 编辑器字号是独立的 FontManager 链路（用户配置 pt × 编辑器 Ctrl+滚轮缩放），随 `gtk-xft-dpi` 自动放大，不要再乘 UI 倍率（`font_manager.propagate_font_setting` 只写基准字号）。`line_spacing` 偏好与编辑器左右内边距是像素增量，按 `UIZoomManager.scale_px` 换算。
- `set_pixel_size()` 是固定像素，不随 UI 缩放（镜像样式表只重写 CSS 声明）：需要跟随缩放的 UI 图标用 CSS `-gtk-icon-size` 档位；内容渲染或有意固定的尺寸（先例：符号面板字形预览、数学预览）才用 `set_pixel_size()` 并注明理由。
- Windows 分数缩放（125% / 150% / 175%）由 `UIZoomManager.system_scale` 补偿 GTK4 Win32 后端 floor 掉的小数部分，见 [win_dpi.py](../setzer/helpers/win_dpi.py)：实际生效的总倍率是 **用户 zoom_level × system_scale**（`get_zoom_level()` / `get_effective_level()`）。渲染方读取倍率应走 `get_zoom_level()`，不要直接用 `zoom_level`；界面百分比、reset 判定与快捷键仍相对系统默认（100% = 系统缩放），不要读 `system_scale` 参与显示。
- 分数缩放下不仅文字/图标要放大，按钮高度、内边距、圆角、标题栏、列表行等**几何量**也要同比：`zoom_css.scale_css_lengths()` 把 libadwaita 主题（`/org/gnome/Adwaita/styles/gtk.css`）与自研 `style_gtk.css` 的 **`px`** 字面值整表乘有效倍率（`pt` 已随 dpi，不动），由 `UIZoomManager` 以更高优先级 provider 装载（主题 750、自研 801、图标 900；有效倍率 1 时全部卸载）。自研镜像必须比原表（USER=800）高 1：原表在 `WorkspaceView` 创建时才装载，晚于 `UIZoomManager.init`，同优先级会被原表反向覆盖回 1×。缩放副本剔除 `@define-color`（颜色仍由原主题/动态强调色决定），主题相对 `url("assets/...")` 改写成 gresource 绝对 URI。模板 CSS 管不到的 Python 几何量（`Gtk.Box(spacing=…)`、`set_margin_*`、measurement 预算、固定行高/缩进、编辑器行距/内边距等）用 `UIZoomManager.scale_px(value)` 换算；图标尺寸优先用 CSS `-gtk-icon-size`（会被图标镜像自动放大），不要 `set_pixel_size` 写死（会绕过缩放）。新增样式若依赖 `em`/`rem`/`%` 作几何量，它们只随字号而非几何倍率放大，需按视觉核对；新增纯几何尺寸用 `px`。
- 弹窗、浮层与独立辅助窗口的固定尺寸（`set_content_width/height`、`set_default_size`、`set_size_request`、`set_min/max_content_*`）同样以 100% 设计稿基准值传给 `UIZoomManager.scale_px()`，保证 150% 等分数缩放下字体与窗口比例一致、100% 下与 Linux 基准完全相同；由字体/内容/字体测量推导出的动态尺寸不要再乘，避免重复缩放。libadwaita 内建的 `Adw.Clamp` 限宽（`Adw.PreferencesDialog` 默认 640 宽、`PreferencesPage`/`StatusPage` 的 600/400 及标题栏搜索框 400/300）来自 C 默认值，不走 CSS 镜像，必须用 `helpers.clamp` 的 `scale_adw_clamps()` / `scale_preferences_dialog_on_map()` 等比换算：否则弹窗本身随缩放放大后，内容列仍被 100% 的 Clamp 卡住，Windows 上会明显比 Linux 窄。

### 8.5 路径展示

凡是**展示给用户**的文件/目录路径（最近文档副标题、文档切换器、HeaderBar 副标题、缺失文档列表、偏好里的项目目录与信任位置、Diff 窗口路径等），用户主目录前缀必须缩写成 `~`，不得露出 `/home/<user>` 这类系统账号路径；统一调用 [path.py](../setzer/helpers/path.py) 的 `collapse_home()`，禁止各处手写 `replace(os.path.expanduser('~'), '~')` 之类的内联替换。

- **相对化裁公共前缀时保留 `~`**：同名文件消歧等场景以公共目录为基准取相对路径（`os.path.relpath`），若公共目录是主目录或其祖先，裁掉的正是 `/home/<user>`，标题会以 `Desktop/` 裸开头甚至露出 `home/<user>`。此类场景用 [path.py](../setzer/helpers/path.py) 的 `display_relpath()`：主目录内的文件改从 `~` 起展示（先例：标签页标题）。
- **tooltip 一并缩写**：tooltip 也面向用户展示，与标题/副标题同样调用 `collapse_home()`；悬停确认「选的是哪个同名文件」看的是目录段，不需要露出主目录。**动作回调不受约束**：删除、信任判断等必须传完整路径——只缩写展示文本，不改传参。
- **进 Pango markup 前先转义**：路径里的 `&` / `<` / `>` 会吞掉整行文本（gtk-pitfalls §4.8），顺序是 `escape_markup(collapse_home(path))`。
- 路径本身不翻译，`~` 与省略规则（§3.6）组合使用：头尾保留、中间省略。
