# GTK4 / libadwaita 实测坑位

本文记录本项目在 GTK 4.22 / PyGObject / libadwaita 1.9 上实测踩过的 API 坑位：每条给出症状、正确写法与代码先例。「什么时候用哪种控件」的设计决策见 [ui-guidelines](../ui-guidelines.md)，本文只回答「怎么写才不会崩」。

| 章节 | 覆盖内容 |
|------|----------|
| 1 弹层与通知 | Banner、ToastOverlay、菜单生命周期、Popover 与锚点的销毁顺序、Adw.Dialog 的 Esc 焦点前提 |
| 2 行与分段控件 | ActionRow、ComboRow、Toggle / ToggleGroup、图标名 |
| 3 顶栏与容器 | HeaderBar reparent、ScrolledWindow 中的卡片 |
| 4 文本与绘制 | TextBuffer / TextTag、滚动判稳、离屏截图 |
| 5 事件与动画 | 手势、FlowBox 丢点击、FrameClock、过渡动画、绑定可用性 |
| 6 无显示环境与测试 | headless SIGSEGV、守卫判据、属性探查 |
| 7 SyncTeX 与预览跳转 | 非 TeX 输入、坐标解析、文本匹配、编译后滚动边界 |
| 8 快捷键解析 | accelerator 字符串书写规则 |
| 9 无障碍与主题状态 | AccessibleProperty / State、高对比度、主题色缓存 |

## 1 弹层与通知

### 1.1 Adw.Banner 没有内置关闭键

属性只有 `button-label` / `revealed` / `title` / `use-markup` 等，没有 close 或 `show-close-button`。想让用户能收掉，只能借 `button-label` 挂一个动作。

- `notify::revealed` 只在程序侧置 `False` 时发出——把它当「用户点了 ✕」永远不会由用户触发。
- 需要可关闭的持续提示，重新考虑用 Toast + 动作按钮（判据见 [ui-guidelines](../ui-guidelines.md) 第 7 章）。

### 1.2 ToastOverlay 包裹必须由内向外一次到位

`Adw.ToastOverlay.set_child()` 断言 child 无 parent，失败只打 CRITICAL、**静默拒绝**——界面渲染成空的 toast_overlay，headerbar/表单全丢，却没有任何异常可捕获。

正确嵌套顺序：

```python
content → toast_overlay → toolbar_view → dialog.set_child(...)
```

给已接线的弹窗「补包一层 ToastOverlay」时最容易踩：先把 `set_child(content)` 写在了 `toolbar_view.set_content(content)` 之后。

### 1.3 GtkPopoverMenu 的 closed 先于动作 activate

菜单项点击后的真实顺序是 `closed → activate`。在 `closed` 回调里立即 `unparent()`，会断开菜单项到父 widget 的 `win.*` 动作组查找；立即清空共享上下文，则会让 activate 回调读到 `None`。两种都会表现为菜单能弹出、点击却无反应。

临时菜单在 `closed` 中只用 `GLib.idle_add` 调度清理；idle 里先 `unparent()` 再清目标，并用 popover 身份防止旧菜单误清新菜单。编辑弹窗也要排在清理之后 present，避免 grab 冲突。先例：[ai_page.py](../../setzer/workspace/sidebar/ai_page/ai_page.py)。持久菜单在 `unmap` 时清理右键专属上下文，避免残留到 F8 菜单或下一次右键。

同步 `popup()` 若因事件序列或 grab 冲突立即关闭，延迟到 `GLib.idle_add` 再弹；该延迟只用于确实冲突的入口，不全局照搬。

### 1.4 Adw.Dialog 的 Esc 不是全局 shortcut，依赖焦点在弹窗内

libadwaita 并没有把 Esc 注册在 `AdwDialog` 类上；同窗口弹出的 dialog 由内部 `AdwFloatingSheet` / `AdwBottomSheet` 在 `sheet_bin` 上加一个 **LOCAL** `Gtk.ShortcutController`（libadwaita 1.9.1 源码确认，`present_as_window` 的独立窗口分支才是 MANAGED scope）。LOCAL 的含义是事件必须经过该 widget：焦点在弹窗子树里时 Esc 正常关闭；焦点仍在编辑器或为空时这条 shortcut 收不到，表现为 Esc 完全没反应。

修法不是在各弹窗里再挂一个 Esc 控制器（`DialogView` 曾在 CAPTURE 阶段这么干，抢先 `close()` 破坏内建关闭流程，第二次 present 后 Esc 彻底失效），而是在承载弹窗的窗口冒泡阶段兜底：没人消费 Esc 时才 `get_visible_dialog().close()`。弹窗内的 `Gtk.SearchEntry`（Esc 退出搜索）、快捷键捕获按钮、向导的 Esc 取消都在更里层先消费，不会被兜底抢走。先例：[dialog_viewgtk.py](../../setzer/dialogs/helpers/dialog_viewgtk.py) 的 `DialogEscapeController`，挂在主窗口；同样承载 `Adw.AlertDialog` 的 Agent 终端窗口也挂了一份。PDF 预览窗口没有弹窗，它的 Esc 是「取消框选/清选区 → 收回侧栏」两级语义，见 [pdf_preview_window.py](../../setzer/workspace/pdf_preview_window/pdf_preview_window.py) 的 `_on_key_pressed`。

`Gtk.SearchEntry` 的 Escape 是**类级绑定**（发 `stop-search` 并返回 TRUE，void 信号按已处理计），焦点在搜索框时连冒泡兜底也收不到。可收起的搜索栏应接 `stop-search` 收起搜索态；**常驻过滤框**没有这个中间态，要显式把 Esc 还原成关闭宿主弹窗/弹层（否则该焦点位置 Esc 完全无效）：弹窗用 `close_dialog_on_stop_search(entry)`，弹层直接 `popdown()`。现役落点：命令面板、文献管理/`@string` 弹窗、新建文档向导的主题与包过滤框、PDF 内查找弹层、文档切换/选择弹层。

### 1.5 不要在菜单展开途中 set_menu_model

`Gtk.MenuButton` 的 `notify::active` 在 popover 打开时发出。此时再
`button.set_menu_model(新模型)` 会替换 popover 正在使用的模型，popover 被拆掉，
但 `active` 已经是 `True`——按钮停在「按下高亮」，菜单永不出现，再点只是把
`active` 置回 `False`。用户看到的现象就是「这个按钮点了没反应」。

症状辨识：截图里按钮呈按下态且没有菜单。代码里则是「在
`notify::active` 里重建模型」。

正确做法是**事件驱动重建**：模型内容随文档/设置变化时刷新，打开菜单只读。

- 静态 `Gio.Menu` 直接原地 `remove_all()` + 重填即可——`GMenu` 会把子模型的
  `items-changed` 向上转发，popover 原地更新。汉堡菜单的 `tail_section`
  就是用这个手法在展开状态下换的标签。
- 需要「动态段 + 固定段」共存时，把两段各自建成 `Gio.Menu`，用
  `append_section(None, 段模型)` 组合成按钮上的模型；之后只改段模型。
- 先例：[shortcutsbar_viewgtk.py](../../setzer/workspace/shortcutsbar/shortcutsbar_viewgtk.py)
  的 `rebuild_static_more_menu` + `shortcutsbar.py` 的
  `latex_interpreter_changed` 连接（历史缺陷：文档菜单在 `notify::active`
  里重建模型，点了没反应）。

### 1.6 Popover 是锚点的子控件：锚点销毁前必须 popdown + unparent

`Gtk.Popover` 通过 `set_parent(widget)` 成为锚点的**子控件**。锚点被销毁时
GTK 不会替你回收它，只在 finalize 时打一条警告：

```
Gtk-WARNING **: Finalizing GtkButton 0x..., but it still has children left:
   - GtkPopover 0x...
```

后果不是「泄漏一点内存」那么温和：**popup 表面留在原地且仍处于 mapped**，
覆盖区域内所有点击都归它，下面的按钮再也点不动（非 autohide 的 hover 气泡
还会一直悬在屏幕上）。符号面板的「点几次只插几个」就是这么来的：每悬停一次
再触发一次列表重建，就多一块吃点击的隐形表面。

正确顺序是先收弹层、再拆锚点：

```python
if popover.get_visible():
    popover.popdown()
if popover.get_parent() is not None:
    popover.unparent()
```

先例：[symbol_preview.py](../../setzer/workspace/sidebar/symbols_page/symbol_preview.py)
的 `release_symbol_popovers()`，由 SymbolsPage 在摘除 Recent / Favorites 条目
前调用。同理，给「上千个按钮」的列表逐项 `set_parent` 一个常驻菜单也是错
的——按需构造，否则退出时逐个刷 warning。

**不要在 `destroy` 里遍历子件做这件事**：实测 GTK 先 finalize 子件、后发父件
的 `destroy`，此时在回调里访问那些子控件的包装对象是踩已释放内存（直接
SIGSEGV）。运行期在「确定要摘掉某个子件」的地方清理，销毁期的回收交给 GTK。

## 2 行与分段控件

### 2.1 Adw.PreferencesRow.activatable 默认 False

`Adw.ActionRow`（及受限行）不显式 `set_activatable(True)` 时，点击整行毫无反应，`activated` 信号永不发出。症状是「功能写好了但点不出来」，极难从代码看出。先例：[structure_widget.py](../../setzer/workspace/sidebar/document_structure_page/structure_widget.py)。

### 2.2 Adw.Toggle 是纯 GObject，不是 Widget

- 没有 `set_visible`——隐藏只能从 `ToggleGroup` 里 `remove`；置灰可用 `enabled` 属性。
- 没有 `update_property` / `set_accessible_role`（调用即 AttributeError）：无障碍名不能补在 model 上。真正进入无障碍树的是 `ToggleGroup` 内部生成的私有 `Adw.ToggleButton`——Typelib 未导出（`Adw.ToggleButton` 取不到），只能用 `get_first_child()` 遍历子件；子件按 `Separator, ToggleButton, Separator, ToggleButton…` 交替排列，与 `get_toggle(i)` 的 model 顺序一一对应。统一走 [helpers/a11y.py](../../setzer/helpers/a11y.py) 的 `label_toggle_group(group)`，增删档位重建后要重新调用。
- `Adw.ToggleGroup` 只有 `add` / `remove` / `remove_all`，**没有 `insert`**：往中间插档位只能 `remove_all` 后按序重建，普通 `add` 一律追加到末尾。动态档位通常只能接受「排在最后」。

### 2.3 动态增删档位必须按 name 定位

索引随档位出现/消失漂移（`set_active(2)` 原本指 help，多一档就指到别处）：

- `get_active()` 无选中返回 `G_MAXUINT`（判界写 `>= get_n_toggles()`，不要写 `< 0`）；
- `get_active_name()` 无选中返回 `None`；
- `set_active_name()` 对未知名字打 CRITICAL 并拒绝赋值——先用 `get_toggle_by_name(name) is None` 降级，再 `set_active_name`。

同步回调里用 `_syncing_*` 标志位压掉程序化触发的回环（设计规范见 [ui-guidelines](../ui-guidelines.md) 6.3）。

### 2.4 ComboRow.set_model 会同步选中第 0 项并触发写回

重建选项时，先读取当前 active 值，再调用 `set_model()`；用 `_rebuilding_combo` 一类守卫包住程序性重建和 `set_selected()`，防止 `notify::selected` / `notify::selected-item` 把临时第 0 项写回设置。顺序应是「读旧值 → 重建并恢复选中项 → 解除守卫」，不要先 `set_model` 再读 active。无头测试未必触发该同步信号，涉及真实 ComboRow 的修改仍需 GUI 验证。正确先例：[page_appearance.py](../../setzer/dialogs/preferences/pages/page_appearance.py) 的 `_rebuild_tool_combo`。

### 2.5 图标名先查主题

图标名不在 Adwaita 主题里时会退化成破图标（如 `changes-prevent-symbolic` 只存在于 breeze / HighContrast）。双栏/对照语义用 `view-dual-symbolic`（Adwaita `symbolic/actions`）。查法：

```bash
find /usr/share/icons/Adwaita -name '<name>-symbolic.svg'
```

### 2.6 不要在 ComboRow 自己的 notify::selected 里重建 model

用户点击下拉项时，`AdwComboRow` 的 `row_activated_cb` 先 `popdown`，再 `set_selected()`；Python 的 `notify::selected` 处理器此时仍处在弹层 `GtkListItem` 的点击/激活信号栈上。在里面 `set_model()` 会销毁并重建整个弹层列表（含正在派发事件的 `GtkListItem`），GTK 回调返回后继续访问该列表项即段错误——终端没有 Python traceback，`flatpak run` 也只静默退出。症状：选中下拉项（尤其非首项）瞬间整个应用消失。

- 选择的持久化只改状态数据，不要顺手重建控件；ComboRow 自己已显示新选中项，模型顺序不必跟着重排。
- 必须刷新模型时（如选项集合真的变了）用 `GLib.idle_add` 推迟到当前事件派发结束之后，并加可重入守卫。
- 先例：[page_general_settings.py](../../setzer/dialogs/document_wizard/pages/page_general_settings.py) 的 `update_languages_list` 只调用 gi-free 的 `move_language_to_front` 改映射，`add_languages_list` 仅用于页面构建/加载预设。

## 3 顶栏与容器

### 3.1 Adw.HeaderBar.pack_end 是栈式插入，且断言 child 无父

后 `pack_end` 的在更左边。把自有控件 reparent 进标题栏必须先 `unparent()`，收回时同样用 `unparent()`——父是 headerbar 内部 end box，`headerbar.remove()` 无效。需要与侧栏左→右顺序一致时，**反向遍历** pack。先例：[agent_terminal_window.py](../../setzer/workspace/agent_terminal_window/agent_terminal_window.py)。

### 3.2 ScrolledWindow 里的 boxed-list 卡片

viewport 会把 child 拉伸到视口高度，背景画在 ListBox 上就会一路铺到底：

- 给 ListBox 设 `set_valign(Gtk.Align.START)` 才只占内容高度（scroller 仍 vexpand）。
- **不要**给装 boxed-list 的 ScrolledWindow 设 `set_overflow(Gtk.Overflow.HIDDEN)` 做「圆角卡片蒙版」：overflow 裁剪子级**全部绘制，包括 `box-shadow`**。
- 阴影被裁的真正原因：`Gtk.ScrolledWindow` 内部包一层 `Gtk.Viewport`，视口把子控件裁到自己的矩形（滚动实现必需，与 `set_overflow` 无关）。libadwaita 的卡片投影（`0 0 0 1px …3%, 0 1px 3px 1px …7%, 0 2px 6px 2px …3%`，左右外扩约 5px）整块落在视口外，只要卡片与视口**同宽**，左右/上边就会被切。
- 官方做法（`Adw.PreferencesPage`）：`preferencespage > scrolledwindow > viewport > clamp > box { margin: 24px 12px }`——**边距留在视口内部**，卡片比视口窄，投影落在视口内的空白里。自己搭滚动列表要照这个结构：margin 加在 ListBox / 内容容器上（viewport 内）；加在 scroller 外面完全无效，视口照样把卡片投影裁掉。
- 不要试图把投影搬到 scroller 上（`overflow` 裁剪、`box-shadow` 搬运、按溢出切类都试过）：溢出时滚动区上下边是视口**裁切内容**的位置，不是卡片边界，在那里画阴影等于谎报「卡片到这儿结束」。投影归 `list.boxed-list` 自己，滚动区不画任何阴影。
- 先例：Git 侧栏 [git_section_viewgtk.py](../../setzer/workspace/sidebar/git/git_section_viewgtk.py) 给两个列表加 `.git-card-list`（ListBox 左右 edge 边距，margin 在 viewport 内），同栏其它控件由 `.git-section-box > *` 补同样的边距，`GitPageView.content_box` 的横向 margin 归零——三者合起来仍是全侧栏 10px 边缘线。
- 代价：视口是方的，列表溢出后滚动的行会走到视口方角处（卡片 12px 圆角只在首尾生效）；卡片左右阴影完整，上下只在未溢出（卡片边界在视口内）时可见。

### 3.3 设有 layout manager 的 widget，其 do_size_allocate vfunc 永不执行

GTK4 中 widget 一旦 `set_layout_manager(...)`，分配走 layout manager 的
`allocate` 路径，widget 子类覆写的 `do_size_allocate` vfunc **被静默跳过**
（PyGObject 3.56.2 + GTK 4.22 实测：连续缩放窗口零次进入）。也不报错、
不警告——写在里面的逻辑等于不存在。同理「measure 由 layout manager
处理」：Gtk.Box 子类覆写 `do_measure` 不生效，须覆写 layout manager 的
`do_measure` / `do_allocate`（`Gtk.BoxLayout.do_measure(self, ...)`
链入默认实现）。

排查信号：某段「每帧/每次分配都要跑」的逻辑从未执行、行为时有时无
（只有别的入口偶然触发时才生效）。先用普通方法打桩计数确认。

- 先例：ShortcutsBar 连续 overflow reflow 钩子曾在 `do_size_allocate`
  里，从不执行 → 窗口缩放不收按钮、按钮被裁一半；修复移入
  `_NoNaturalWidthLayout.do_allocate`（[shortcutsbar_viewgtk.py](../../setzer/workspace/shortcutsbar/shortcutsbar_viewgtk.py)），
  回归测试 [test_shortcutsbar_overflow_reflow.py](../../tests/python/test_shortcutsbar_overflow_reflow.py)。
- 附带口径：layout manager / `do_size_allocate` vfunc 收到的 width 都是
  **扣除 widget 自身 margin 的内容宽度**；`gtk_widget_measure` 的返回值
  **含** widget 自身 margin（overflow 按钮自然宽 40 = 分配 34 + margin_start 6）。

### 3.4 `measure()` 对不可见控件返回 (0, 0)

`Gtk.Widget.measure()` 会跳过 `visible=False` 的控件直接返回 `(0, 0, -1, -1)`，
不报错、不警告。任何「按当前分配宽度决定隐藏哪些子控件」的自适应逻辑，只要
在判定**现场**调 `measure()`，就会读到自己刚隐藏掉的那个子控件的 0 宽度：

- 隐藏 → 总量变小 → 「放得下」成立 → 放回 → 又量到真实宽度 → 再隐藏，逐帧
  ping-pong。表现为拖动窗口/分栏手柄时字段高频闪烁（NeoSetzer 状态栏折叠
  2026-12-10 回归：单调拖窄 700→400 一趟翻转 21 次，每 1~2px 一次）。
- 正确做法：**缓存每个子控件最后一次可见时的宽度**，判定只用缓存；当前可见的
  子控件每轮重量一次刷新缓存。刚放回、还没进缓存的字段要在应用可见性后再迭代
  一轮（跑到不动点），否则会停在「放得下」的错误状态直到下次宽度变化。
- 迟滞带与缓存是两件事，都要有：缓存消除**状态依赖**的 ping-pong，迟滞带
  （放宽阈值比收窄阈值多让若干像素）消除**分配宽度本身抖动**（分栏 fraction
  取整，见 3.3 与 issue #1）导致的阈值打摆。
- 同族约束：父容器（Gtk.Box 等）算 min/nat 时同样忽略不可见子控件，所以
  「隐藏子控件」会改变容器对外的宽度请求。自适应容器必须自己把横向 min/nat
  钉死（见 3.3 的 `_NoNaturalWidthLayout`），否则宽度反馈环叠加这条会震荡。
- 先例：状态栏折叠 `_refresh_width_cache` / `_COLLAPSE_HYSTERESIS`
  （[statusbar_viewgtk.py](../../setzer/document/statusbar/statusbar_viewgtk.py)），
  回归测试 [test_statusbar_narrow_collapse.py](../../tests/python/test_statusbar_narrow_collapse.py)。

### 3.5 `Gtk.Overlay` 不因 child 的 `unparent()` 放手

把面板在「右栏 overlay → 演示层 → 独立窗口」之间搬移时，`unparent()` 只改了
`child.get_parent()`，**overlay 内部仍持有那个 child 的引用**：
`overlay.get_child()` 继续返回它（此时它已挂在别处），而
`overlay.set_child(same_child)` 会被当成「已经有子件」**静默丢弃**——面板变成
孤儿，右栏空白，没有任何 warning（实测 GTK 4.22 / PyGObject）。

- 正确做法：往 overlay 里挂面板前先 `overlay.set_child(None)` 打断残留引用，
  搬走面板时也顺手清空。统一封装在
  [helpers/gtk_containers.py](../../setzer/helpers/gtk_containers.py) 的
  `attach_overlay_child` / `clear_overlay_child`，不要各处手写。
- 判据只能用 `child.get_parent() is overlay`，**不要**用 `overlay.get_child()`
  推断「面板还在右栏」。
- 先例：`workspace_viewgtk.show/hide_preview_presentation`、
  `workspace.pop_out_preview` / `pop_in_preview`；回归测试
  [test_preview_presentation.py](../../tests/python/test_preview_presentation.py)。

## 4 文本与绘制

### 4.1 get_iter_at_line* 返回 (ok, iter) 元组

`Gtk.TextBuffer.get_iter_at_line` / `get_iter_at_line_offset` / `get_iter_at_line_index` 的 PyGObject 绑定保留了 GTK 的 out 参数，返回 `(ok, iter)` 元组，不是迭代器本身——对返回值直接调 `copy()` / `forward_to_line_end()` 会 AttributeError，必须解包。老代码里若没解包，说明那条路径从没被执行过。

### 4.2 select_range 的光标落在第一个参数

`buffer.select_range(ins, bound)` 的 insert mark 落在**第一个**参数上——要让光标停在选区末尾须 `select_range(end, start)`。先例：[actions.py](../../setzer/workspace/actions/actions.py)。

### 4.3 TextTag 的 foreground 只认具体颜色

`'alpha(currentColor, 0.45)'` 这类 CSS 函数会被 GTK 打 WARNING 并忽略；`foreground` 必须是具体颜色值，`background_rgba` 可使用 `Gdk.RGBA`。不要为此写死 `#8a8a8a` 等固定灰值：从 `ColorManager.get_ui_color('view_fg_color')` 等语义色取得颜色，需要 dim 时复制 RGBA 并使用 `ColorManager.OPACITY_DIM`，再用 `foreground_rgba` 设置；主题切换时同步更新标签。编辑器语法高亮使用用户配色方案的 foreground，不属于 UI 灰阶层级。

### 4.4 scroll_to_mark 是渐进生效的，idle 判稳会假稳定

GTK4 `TextView.scroll_to_mark` 的对齐跨多帧逐步逼近（实测滚动值继续漂移 ~100ms / 54px）：

- 低优先级 `GLib.idle_add` 轮询不可靠：idle 在同一帧内可连跑多次，「连续两次采样相等」在漂移开始前就假稳定；按 idle 次数计的上限（如 attempt >= 120）几十 ms 就烧完。
- 正确做法：`widget.add_tick_callback`（真帧节拍）+ 判稳标准「锚点矩形（buffer→widget 坐标）连续 N 帧不变」，**矩形一变即清零计数**（清零制，不是固定帧数），外加目标落入可见区检查；重锚同理，矩形变就 `set_pointing_to` 并清零，连续 ~20 帧不变才停，3s 兜底。
- 重锚的坐标系必须与 `set_pointing_to()` 的父控件一致：popover 挂在 `source_view` 上就用源码 widget 矩形（buffer→widget 换算），只有挂在 PDF 画布上时才用画布矩形。两种模式混用会把画布坐标当源码坐标，弹窗被 GDK 甩到窗口边缘（表现为贴顶边）。
- 换算别再手写：`helpers/text_view_geometry.py` 的 `iter_widget_rect` / `location_widget_rect` 负责「`get_iter_location` 的缓冲坐标 → 控件坐标」（`buffer_to_widget_coords` 优先，回退 `buffer_to_window_coords(WIDGET, …)`，零尺寸字符补 1px）。实测长文档滚到第 120 行时两者差 2160px——直接塞缓冲坐标，弹窗会偏出整屏。`actions.py` / `typst/lsp/ui.py` / `multicursor` / `document_controller` 里的既有手写版本早于该助手，新代码一律走助手。

先例：[actions.py](../../setzer/workspace/actions/actions.py) 的 `_ai_annotate_when_view_settled` / `_ai_reanchor_annotation_popover`；[command_peek.py](../../setzer/document/command_peek/command_peek.py) 的 `_present`（`iter_widget_rect`）、回归测试 [test_text_view_geometry.py](../../tests/python/test_text_view_geometry.py)。

### 4.5 TextBuffer.create_tag 同名不会更新已有 tag

对已存在的 tag 名再次 `create_tag()` 会打 `A tag named 'x' is already in the tag table` WARNING，并返回一个**未加入 tag table** 的新对象（表内仍是旧 tag）；拿它 `apply_tag()` 不可靠。正确做法：tag 只在构造时建一次并保存引用，主题切换时用 `tag.set_property('background-rgba', 新值)` 更新。先例：diff 对话框的 `diff-removed` / `diff-added`（[diff_dialog.py](../../setzer/workspace/sidebar/git/diff_dialog.py)）。

### 4.6 离屏截图

```python
paintable = Gtk.WidgetPaintable.new(widget)
# snapshot → get_renderer().render_texture(node) → save_to_png(...)
```

注意离屏渲染时 `@card_bg_color` 等语义色取浅色值，别据此判断暗色主题观感。

### 4.7 宽度变化后的滚动锚点：字符级 + 校验后再对齐

`GtkTextView` 内部的滚动锚点是 `first_para_mark`（首个可见**逻辑行**）+
`first_para_pixels`。开启自动换行后，列宽变化会重排换行点，逻辑行锚点保不住
视口顶部的**字符**：侧栏反复开合时每次都会偏一点，逐次累积漂移（关掉自动
换行不复现，因为没有重排）。

- 字符级锚点：`vadjustment.value` 与 `gtk_text_layout_get_line_at_y` 同为缓冲
  坐标，可直接作为 `get_iter_at_location(0, value)` 的 y；记录
  `(iter.get_offset(), value - get_iter_location().y)`（后者是字符在其**显示
  行**内被卷掉的像素）。恢复用 `get_iter_location(char).y + 偏移`，再按
  `upper - page_size` 夹取。钩子必须挂在 layout manager 的 `do_allocate`，
  见 3.3。
- 同一帧的恢复不够：`size_allocate` 里的 `validate_onscreen` 会触发
  `changed_handler`，它按 GTK 自己的逻辑行锚点再改一次 `vadjustment`；而且
  `set_value` 本身也会触发一轮校验。恢复循环最多尝试 3 轮（按重试后的几何
  重算，GTK 量化到整像素的 <1px 差异直接接受），并额外安排一次默认优先级
  `GLib.idle_add` 收尾——`GTK_TEXT_VIEW_PRIORITY_VALIDATE` / 重绘都排在它
  前面，收尾时拿到的是校验后的几何。
- `value-changed` 不能一概当用户滚动：分配/收尾期间（含收尾 idle 挂起时）
  GTK 自己的调整必须忽略，否则锚点每帧被清掉、下一帧又按漂移后的位置重新
  捕获，等于没修。
- 先例：[document_viewgtk.py](../../setzer/document/document_viewgtk.py)
  `_EditorBoxLayout` / `_restore_scroll_anchor`，回归测试
  [test_editor_scroll_anchor.py](../../tests/python/test_editor_scroll_anchor.py)。

## 5 事件与动画

### 5.1 手势与修饰键

- 同一手势组内 `GestureDrag` 的 `drag-begin` 先于 `GestureClick` 的 `pressed` 触发；两者可共存，按下时都会收到事件（先例：[gutter.py](../../setzer/document/gutter/gutter.py) 的拖动选行）。
- PyGObject 没有 `Gdk.Event.get_current_event()`；读修饰键用 `controller.get_current_event()` + `event.get_modifier_state()`。
- **触摸板捏合只有 1 个 sequence**：`GtkGestureZoom` 识别触摸板 pinch 时用的是事件自带的 `n_fingers == 2`（`gtk_gesture_zoom_filter_event`），而 `gtk_gesture_get_sequences()` 只登记一个 sequence——Wayland 的 `emit_gesture_pinch_event` 传单个 `GDK_SLOT_TO_EVENT_SEQUENCE(...)`，X11 的 XI2 分支显式传 `NULL`（源码注释 `FIXME make up sequences`）。因此**不要用 `len(gesture.get_sequences()) < 2` 判断「是否双指」**，那会让触摸板捏合恒定被丢弃（先例：ScrollingWidget 的捏合缩放曾因此从未生效）。双指过滤交给手势自己；中心点用 `get_bounding_box_center()`，它对触摸板走 `gtk_gesture_get_point` 返回指针位置，是有效坐标。
- 触摸板与触摸屏手势互斥：`_gtk_gesture_update_point` 在已有另一类设备的点时会直接拒绝新设备，同一次交互内不要混用两套判定。

### 5.2 FrameClock 处理器泄漏

`Gdk.FrameClock::after-paint` 处理器只收 `clock` 一个参数，且 `return False` **不会**断开连接（每帧重入，泄漏）。要自动注销用 `widget.add_tick_callback(cb)`（签名 `(widget, frame_clock)`）。

### 5.3 RevealerTransitionType.NONE 不等于零高度

过渡入口、禁止裸调 `set_transition_type` 及 CI 检查统一见 [ui-guidelines 8.2](../ui-guidelines.md#82-动画)。额外注意：`RevealerTransitionType.NONE` 收起时仍按子控件全高申请尺寸。需要完全收起：Stack 用 `NONE` + duration 0；Revealer 保留滑动 type + duration 0。

### 5.4 系统 GTK 版本号 ≠ PyGObject 绑定可用性

`GtkWidget.set_height_request`（GTK 4.12+）在当前 PyGObject 绑定上不存在（GTK 库 4.22 也没有），调用即 AttributeError。等价写法 `widget.set_size_request(-1, 72)`。**新 widget 方法用前先 `hasattr` 验证。**

同类误判：设置无障碍属性抛 `TypeError` 时先核对调用形状（`update_property` / `update_state` 需要「属性列表 + 值列表」两个序列），不要归因于 PyGObject 版本并用 `except` 吞掉。先例：结构树 `LEVEL` / 展开状态、符号面板名称因此静默失效，实为单值调用。

`Gtk.Widget.translate_coordinates()` 在 PyGObject 上成功返回 `(x, y)` 二元组、失败返回 `None`（gboolean 返回值被折叠成 None），不是 `(ok, x, y)` 三元组；按三元组取 `[2]` 会抛 `tuple index out of range`。先例：[annotation_popover.py](../../setzer/document/ai_annotations/annotation_popover.py) 的 `_adaptive_position`（曾因此崩溃）。

### 5.5 Adw.OverlaySplitView 开合动画会逐帧重排整棵内容子树

Adw 的滑入/滑出不是「只动侧栏」：**侧栏自己保持全宽、被平移并裁剪，但内容列的分配宽度逐帧变化**，于是内容子树每帧重新测量、换行、分配、重绘。1690×990 + 4405 行文档 + PDF 预览实测每帧 update→after-paint 均值 13–15ms（p95 20–40ms），60Hz 勉强、高刷必掉帧；应用自己的 Python 回调只占其中零点几毫秒，**瓶颈是 GTK 的重排，不是 Python**。

**已否决的解法（2026-12-09）：动画期间冻结内容列。** 在 split 与内容之间插一个自定义容器，动画开始前把内容一次性布局成动画结束后的宽度并锚在不动的那条边，水平方向向父级报告最小宽度 0 让 Adw 照旧逐帧分配；每帧工作量确实减半（侧栏 15.2→6.5ms，预览栏 13.3→6.8ms），但**代价是文本不再随动画连续重排，而是在第 0 帧瞬间重排一次**，观感上就是一次明显跳跃（收起时瞬间变宽、展开时瞬间变窄）。冻结与无缝在原理上不可兼得：重排本身是离散的，要省掉逐帧重排就必须把它挪到某一帧集中发生。**要提速只能找不改变观感的减负手段**（例如动画期间抑制 PDF 重渲染这类与文本重排无关的开销），不要动内容列的分配宽度。

若以后仍要尝试类似手法，两个已踩过的坑：`Gtk.Overlay` + `set_size_request` 冻结会产生负宽度分配（`attempt to allocate ... with width -2147481858`），必须自己实现 `do_measure` / `do_size_allocate` 并用 `Gsk.Transform().translate()` 定位子控件；结束判定要用 `add_tick_callback`（见 5.2）加超时兜底，不能只等一帧。

### 5.6 GtkFlowBox 会静默丢弃「指针漂移」的点击

`GtkFlowBox::child-activated` 的判据比想象中严得多，**点击会凭空消失，没有任何日志**：

- `GtkGestureClick` 在指针移动超过 `gtk-dnd-drag-threshold`（默认 **8px**）时调用 `_gtk_gesture_click_stop()` 并发 `stopped`（`gtkgestureclick.c` 的 `gtk_gesture_click_update`）。
- `GtkFlowBox` 的 `stopped` 回调把 `priv->active_child` 置 NULL（`gtk_flow_box_click_gesture_stopped`）。
- `released` 里 `priv->active_child == gtk_flow_box_get_child_at_pos()` 不成立 → **`child-activated` 根本不发**。

对比 `GtkButton`：`click_released_cb` 只判 `gtk_widget_contains(widget, 松手点)`，松手还在按钮上就发 `clicked`，与漂移无关。所以同一根手指点在按钮上，`clicked` 会来、`child-activated` 不来——一个 40px 的图标格子，8px 门槛被越过太容易（触控板轻点、手指抖动、点击时手在移动）。

**写法**：单元格里包着 `GtkButton` 时，用 `GtkButton::clicked` 当鼠标激活主通路，FlowBox 的 `child-activated` 只留给键盘（Space/Enter 走 `gtk_flow_box_child_activate`，与手势无关）。一次干净的点击两条都会来（`GtkButton` 的 `GtkGestureClick` 在 CAPTURE 阶段，先于 FlowBox 的 BUBBLE 阶段手势），必须去重——用极短的（10ms）时间窗把同一次松手合成一次插入。先例：[symbols_page.py](../../setzer/workspace/sidebar/symbols_page/symbols_page.py) 的 `_wire_symbol_button` / `_insert_from_activation`。

同类风险：任何「点击靠 `GtkFlowBox` / `Gtk.ListBox` 的 activated 信号」的入口都会这样丢点击，哪怕子件是按钮也补不回来——要么改走子件自己的 `clicked`，要么接受 8px 门槛。

## 6 无显示环境与测试

### 6.1 无显示时实例化 Python widget 子类会 SIGSEGV

GTK ≥ 4.14 的无显示环境下 `Gtk.init()` **成功**、`Gdk.Display.get_default()` 返回 `None`、`Gtk.is_initialized()` 为 True，但实例化任何 Python 定义的 GTK widget 子类（`class MyBox(Gtk.Box)`）会在 libgtk 内部 SIGSEGV（`g_object_new → g_type_create_instance` 链），不可捕获。纯 `Gtk.Button` 等非 Python 子类实例化不崩——容易误判成业务代码 bug。

- 测试守卫必须写成「`Gtk.init()` 成功 **且** `Gdk.Display.get_default() is not None`」（先例：[test_agent_terminal_tabs.py](../../tests/python/test_agent_terminal_tabs.py)）。CI 无显示器，这类用例跳过属预期。
- 本地复现 CI 行为：`env -u DISPLAY -u WAYLAND_DISPLAY meson test -C builddir`。

### 6.2 无显示环境可以探查 API

真构造 Banner / ToggleGroup 等 widget 需要显示；无显示环境可 `Adw.Banner.list_properties()` / `dir(Adw.ToggleGroup)` 列属性做 API 断言，不需要起显示。UI 目检的替代流程见 [ui-verification.md](ui-verification.md)。

## 7 SyncTeX 与预览跳转

### 7.1 不要给输入文件类型或根文档加额外门控

反向跳转的 `Input:` 可能来自 `.tex`、`.bbl`、`.bib`、代码清单等非 TeX 文件。只要路径非空，就应走统一的打开/跳转流程；同文件直接跳转，跨文件按工作区、显式根文档或文件名解析。不要重新加入「仅限 `.tex`」或「必须已确定 root」的判断。先例：[builder_backward_sync.py](../../setzer/document/build_system/builder/builder_backward_sync.py)。

### 7.2 解析与文本匹配不能丢掉合法结果

- `synctex view` 的 `h` 等坐标可能为负数，正则要允许负号；`Column` / `Offset` 也可能为负。
- 源码行与 PDF 行比较前做 NFKC 标准化，并统一弯引号、破折号等字符。
- PhiTeX 行号成片错位时，可用 [synctex_line_repair.py](../../setzer/helpers/synctex_line_repair.py) 做模糊匹配；必须保留覆盖率、最低得分和领先第二名的要求，重复行或证据不足时放弃修正，不能猜一个位置。
- `.synctex.gz` 可能晚于 PDF 写入；等待同步文件时要校验 mtime，避免复制到上一轮产物。
- `session where --at` 返回的 origins 已是该源码行的字形并集，不能再按 PDF 提取文本二次筛选。
- viewer 的 `origins` 事件是 `{pages, edits}`：`pages` 只列出"应用 edits 增量后答案仍变了"的页，纯字节偏移平移的页不会出现。`edits` 非空时必须整表作废 origins 缓存（或自己平移并处理跨删除区间的字形），只按 `pages` 清会留下过期字节偏移，Ctrl+点击会跳到错行。

### 7.3 编译附带同步只高亮，显式正向同步才滚动

`set_synctex_rectangles(..., scroll=False)` 只显示高亮，不移动视野，也不发出用于抬起独立预览窗口的 `synctex_forward`。手动编译、自动编译和保存并编译都走这一行为；只有 Shift+F7 / 工具栏的显式正向同步使用 `scroll=True`（F7 仅查看 PDF）。空结果、无目标矩形或 `_scroll_to_rectangle()` 失败时也不应抬窗。回归测试：[test_preview_build_no_scroll.py](../../tests/python/test_preview_build_no_scroll.py)。

## 8 快捷键解析

### 8.1 accelerator 字符串解析大小写敏感

GTK4 的 accelerator 解析写错不报错、只是永不触发或渲染成空白。标注规则与数据源见 [ui-guidelines 4.5](../ui-guidelines.md#45-快捷键标注)，书写规则如下：

| 规则 | 正确 | 错误 | 后果 |
|------|------|------|------|
| 功能键 keysym 大写 | `F2`、`<Control>F2` | `f2`、`<Control>f2` | 解析返回 `NULL`：键不生效，快捷键窗口该行渲染成空白 |
| 特殊键不带尖括号 | `Tab`、`<Shift>Tab` | `<Tab>` | 解析失败，菜单该列渲染成空白 |
| 字母键小写 | `<Control>s` | `<Control>S` | 能解析，但与 `accelerator_name` 存储格式不一致，冲突检测漏判 |
| 标点用 keysym 名 | `<Control>slash`、`<Control>period`、`<Control>quotedbl` | `<Control>/` | 解析失败 |

校验：[test_shortcut_display_consistency.py](../../tests/python/test_shortcut_display_consistency.py) 钉住默认键位串语法、无重复绑定、注册表对齐与别名齐备。

## 9 无障碍与主题状态

### 9.1 AccessibleProperty / AccessibleState 的边界

- `LABEL`、`LEVEL`、`VALUE_MIN` / `VALUE_MAX` / `VALUE_NOW` 在 `Gtk.AccessibleProperty`（GTK 4.22 实测存在；`VALUE_*` 较新，取用前用 `getattr` 兜底旧版本）。
- `EXPANDED` 等交互状态在 `Gtk.AccessibleState`，**不在** Property；两者都要求 `update_property` / `update_state` 的序列形式。用 `getattr` 取不到时会得到 None，别让防御分支把「取错枚举」也静默吞掉。
- 自绘可聚焦控件用 `:focus-visible` 画焦点（GTK 4.22 CSS 解析器接受），用 inset `box-shadow` 不改变尺寸。先例：`.split-resize-handle:focus-visible`。

### 9.2 高对比度：GTK 与 libadwaita 是两个开关

- `Adw.StyleManager:high-contrast` **只读**（没有 `set_high_contrast`），由桌面 `org.gnome.desktop.interface:contrast`（GNOME 48+）或 `gtk-theme` 名称决定。
- GTK 侧 `Gtk.Settings:gtk-interface-contrast` 存在且可写（GTK 4.22 实测），应用自定义 CSS 的 `@media (prefers-contrast: more)` 以 GTK 的对比度状态为准。
- 两者可能不一致：实测把 `gtk-interface-contrast` 置 1 时，`Adw.StyleManager.high-contrast` 仍为 False，Adw 组件仍按普通主题渲染。因此「应用自定义 CSS 的 HC 兜底」与「Adw 组件自身的 HC 外观」要分开验证（见 [ui-verification 1.4](ui-verification.md#14-高对比度与无障碍)）。
- 主题色缓存（[ColorManager](../../setzer/app/color_manager.py)）必须同时监听 `notify::dark` 与 `notify::high-contrast`，否则 HC 切换后 Cairo 侧继续用旧色。

## 相关文档

- [ui-guidelines.md](../ui-guidelines.md) — 设计规范（令牌、控件语义、打扰阶梯）
- [ui-verification.md](ui-verification.md) — UI 目检与人工验证流程（Xvfb / niri）
- [CONTRIBUTING.md](../../CONTRIBUTING.md) — 测试注册与无显示约定
