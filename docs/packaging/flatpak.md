# NeoSetzer Flatpak 打包与分发

Flatpak 版**不上架 Flathub**。发布物是挂到 GitHub Release 上的单文件 bundle，用户手动装：

```bash
flatpak install --user ./NeoSetzer-<version>-x86_64.flatpak
```

`--runtime-repo` 已指向 Flathub，所以 `org.gnome.Platform//50`（约 391 MiB）会在安装时自动拉取。

## 一、TeX 不在包里

这是 Flatpak 版与 `.deb` 版最大的差别，必须在发布说明里写清楚：

```bash
flatpak install flathub org.freedesktop.Sdk.Extension.texlive//25.08
```

- 扩展装完 3–4 GB（full texmf + 自带 perl + biber），首装耗时可观。
- 扩展是**只读挂载**，`tlmgr install` 写不进去。用户自装宏包只能放 `~/texmf`（`TEXINPUTS` 已含该目录）。
- manifest 里给扩展加了 `no-autodownload`：装 bundle 时不会顺带拖 GB 级扩展，装不装由用户决定。缺扩展时应用照常启动，编译时按「找不到 LaTeX 解释器」提示，并打印上面那条命令（`page_build_system.py` 的 `no_interpreter_note`）。

### 分支号是底座版本，不是 TeX Live 年份

四个版本号互不相同，混用必炸：

| 字段 | 值 | 含义 |
|---|---|---|
| `runtime-version` | `50` | GNOME 运行时发布线（GNOME 50） |
| freedesktop-sdk 底座 | `25.08` | GNOME 50 底下那层 SDK，提供 glibc / libstdc++ / freetype / icu |
| `add-extensions.…texlive.version` | `25.08` | **必须等于上一行**：用哪个底座编的，就用哪个分支 |
| TeX Live 发行年份 | `2026` | 扩展内部打的上游 TeX；`25.08` 与 `26.08` 两个分支打的都是 texlive-20260301 |

判据来源：gnome-build-meta 的 `gnome-50` 分支里 `elements/freedesktop-sdk.bst` 钉的是 `freedesktop-sdk-25.08.20`。

写错分支的两种失败：

1. **ref 对不上**——用户按别的分支装了扩展，`/app/texlive` 不挂载，应用正常启动但永远报「找不到解释器」。4 GB 白下。
2. **ABI 不匹配**——硬把 `26.08` 挂上去，`pdflatex` 会报 `symbol lookup error` 或 `GLIBC_2.4x not found`；而 `latexmk`（perl 脚本，perl 自带在扩展里）可能版本回话正常，一编译就崩，极具误导性。

`test_app_identity.py::test_flatpak_texlive_branch_matches_preferences_hint` 把 manifest 的版本号与首选项里那条命令钉在一起，改一边不改另一边会红。

## 二、沙盒里的权限模型

`finish-args` 里两条关键权限：

- `--filesystem=host`：项目文件任意路径可读写。等价于「沙盒基本不隔离」——这是与 `.deb` 行为一致的前提。若收紧成 `home`，用户放在 `/srv`、`/media` 的项目直接打不开。
- `--talk-name=org.freedesktop.Flatpak`：允许 `flatpak-spawn --host`。没有它，AI 终端、宿主工具探测（typst / tinymist / phitex / git）、外部终端全部静默失败。

不要为「更安全」删掉这两条——删了就是功能缺失，不是加固。

## 三、沙盒内 / 宿主上的能力划分

判据只有一条（`setzer/helpers/sandbox.py::spawn_argv`）：`argv[0]` 在沙盒文件系统里存不存在。存在＝沙盒内工具，直接起；不存在＝宿主路径，前面加 `flatpak-spawn --host`。

| 在沙盒里跑 | 在宿主上跑（`flatpak-spawn --host`） |
|---|---|
| `latexmk`、`pdflatex` / `xelatex` / `lualatex`、`biber`、`chktex`、`texcount`、`synctex`（来自 texlive 扩展） | `typst`、`tinymist`（Typst 编译与 LSP） |
| 应用自身的 Python / GTK / numpy / poppler | `phitex`（PhiTeX 快速编译，宿主装了就自动可用） |
| 内嵌终端（VTE，随包编译）、拼写检查（hunspell + enchant + pyenchant + 10 种词典） | `git`（版本控制面板）、终端模拟器、宿主浏览器 / PDF 查看器 / 文件管理器（走 portal） |
| | `tectonic`（构建命令走 `host_fallback_argv`：沙盒内有同名工具就用沙盒的，没有才去宿主） |

TeX 引擎那一列有意做成「沙盒优先」：用户机器上同时装了发行版 TeX Live 时，构建走扩展里那份，不会一会儿宿主一会儿沙盒。

好处：Typst / PhiTeX / git 与 `.deb` 版行为完全一致——宿主装了什么就能用什么，不需要往包里塞 190 MB 的 Rust 二进制。

PhiTeX 的 `systemd-run` scope 在 Flatpak 下被主动关掉（`_scope_runner` 返回 `None`）：宿主 `systemd-run` 得把整条 watch 一起转到宿主，沙盒内的 `systemd-run` 又连不上用户 manager。退回直接启动 watch，功能不变，只是应用退出后 watch 随之结束。

## 四、构建

CI：`.github/workflows/build-flatpak.yml`，`v*` tag 触发，产物随 Release 上传。只做 `x86_64`——aarch64 在 GitHub runner 上要走 QEMU，构建时间翻三倍，而字体渲染 / PDF 预览 / 编译时延在模拟环境下没有代表性。

本地验证：

```bash
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user flathub org.gnome.Platform//50 org.gnome.Sdk//50
flatpak-builder --user --force-clean --disable-rofiles-fuse \
  --repo=flatpak-repo --install-deps-from=flathub flatpak-build \
  org.cvfosammmm.NeoSetzer.json
flatpak build-bundle --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo \
  flatpak-repo /tmp/NeoSetzer-test.flatpak org.cvfosammmm.NeoSetzer
```

- manifest 刻意**不列** `sdk-extensions`：构建期没有任何模块需要 TeX 二进制，列上去每次构建要多拉 2 GB。运行时挂载靠 `add-extensions`，两者互不依赖。
- **实测**（GitHub runner，runtime 缓存命中）：整轮 9 分钟，产出 `NeoSetzer-91-x86_64.flatpak` = **23.6 MiB**。真正在编译的只有 poppler / vte / hunspell / enchant 四个，其余是拷贝。
- 完全冷启动（runtime 也要下载）再加 3–5 分钟。CI 缓存键跟着 manifest 走。
- CI 有一道冒烟：装 bundle 后在沙盒里 `import setzer` 并逐个 `require_version` Gtk / Adw / GtkSource / Poppler / Vte，能抓住 typelib 缺失和 python 依赖没进 `/app/lib` 的问题。

## 五、拼写检查

三件套全自带，运行时不依赖宿主：

| 组件 | 来源 | 作用 |
|---|---|---|
| `hunspell` | 源码（git，钉 commit） | 词典引擎库 |
| `enchant` | 源码（meson，`--libdir=lib`） | provider 层，`libenchant-2.so.2` |
| `pyenchant` | 源码（pip，`--no-build-isolation`） | 应用的 ctypes 绑定 |
| `hunspell-dictionaries` | `wooorm/dictionaries`（git，钉 commit） | 10 种 `<lang>_<REGION>.aff/.dic` |

> 实测：装好 bundle 后在沙盒里跑 `enchant.list_languages()` 能列出约 190 个 tag——除自带的 10 种，`org.gnome.Platform` 运行时自己也带一批 hunspell 词典。上表那 10 种是「确保一定有」的兜底集合，不是全集。

两个关键点：

- **词典目录不需要环境变量**。enchant 的 hunspell provider 用
  `g_get_system_data_dirs()` 逐项拼 `/hunspell` 搜索，而 flatpak 把
  `XDG_DATA_DIRS` 设成 `/app/share:/usr/share`，所以装进 `/app/share/hunspell`
  就能被 `enchant.list_languages()` 枚举到。不要再加 `DICPATH`——那是 myspell 的旧约定，enchant2 不读。
- **`PYENCHANT_LIBRARY_PATH=/app/lib/libenchant-2.so.2`**。pyenchant 用
  `ctypes.util.find_library()` 找库，沙盒里没有 ldconfig 缓存时它会找不到，必须给绝对路径。

用户想加别的语言，把 `<tag>.aff` / `<tag>.dic` 放进
`~/.local/share/enchant/hunspell/`（enchant 的 user dict dir）即可，不用改包。

验证（装好 bundle 后）：

```bash
# 列出 enchant 能看到的词典 tag，应出现 en_US / de_DE / … 共 10 项
flatpak run --command=enchant-lsmod-2 org.cvfosammmm.NeoSetzer -list-dicts
# 确认 pyenchant 能加载词典（应用侧的真实路径）
flatpak run --command=python3 org.cvfosammmm.NeoSetzer -c \
  "import enchant; print(enchant.list_languages()); print(enchant.Dict('en_US').check('document'))"
```

> `enchant-lsmod-2` 若不在 PATH（个别构建只装库），改用上面的 python 那条。

## 六、已知差距（相对 `.deb`）

| 项 | 状态 | 说明 |
|---|---|---|
| TeX 来源 | 差异 | 需用户手动装 GB 级扩展；`tlmgr` 不可用 |
| **打印到物理打印机** | **缺失** | 打印走 `Gtk.PrintUnixDialog` + `Gtk.PrintJob` 直连 libcups（为绕开 Ubuntu 26.04 / GNOME 50 上 portal 打印被静默丢弃的问题，见 `preview_presenter.print_pdf` 注释）。Flatpak 沙盒里没有 CUPS socket，打印机列表会是空的；导出 PDF 仍可用。要修就得在 `is_flatpak()` 时改走 portal 路径，并承担那个已知的 Papers 服务坑 |
| 拼写检查 | **已支持** | 随包编译 hunspell → enchant → pyenchant，并带 10 种词典（`en_US` `en_GB` `de_DE` `fr_FR` `es_ES` `it_IT` `pt_PT` `nl_NL` `pl_PL` `ru_RU`）。见下面「拼写检查」一节 |
| Typst 预览 | 降级 | WebKitGTK 不在 `org.gnome.Platform` 里。`HAS_WEBKIT=False` 时不内嵌：预览区给一个「Open preview in browser」按钮，把 Tinymist 的 `127.0.0.1:<port>` 页面交给宿主浏览器（flatpak 默认与宿主共享网络命名空间，能直连）。**实时刷新与「点预览跳源码」都保留**；丢的是内嵌显示、翻页/缩放工具栏与页码记忆。Flatpak 下额外推荐专用 Typst 编辑器（见下） |
| 帮助面板内嵌浏览器 | 降级 | 内容区换成占位说明；搜索仍可用，点结果用系统浏览器打开 HTML；后退/前进/上一级/主页按钮禁用 |
| （可选）把 WebKit 编进包 | 未做 | 能一次补齐上面两项，代价是 +130–160 MB 与每次构建多 30–40 分钟。当前不值得 |
| 终端窗口聚焦 | 降级 | `wmctrl` 在宿主，沙盒内探测不到；不影响终端本身启动 |
| 自动更新 | 与 deb 同级 | 下载新 bundle 后 `flatpak install --reinstall` 覆盖 |

### Typst 重度用户：直接用专用编辑器

本应用的 Typst 支持是附带功能（编译 + Tinymist LSP + Web 预览），不是主战场。Flatpak 版没有 WebKit，内嵌预览只能外挂浏览器。重度使用 Typst 的话，推荐 **[Typesetter](https://flathub.org/apps/net.trowell.typesetter)**（Rust + GTK，原生 Typst 编辑器，自带自动预览、点击跳转、参考文献管理与模板；源码在 <https://codeberg.org/haydn/typesetter>）。

Flatpak 构建里的降级提示会带一个指向它的链接——这不是客套，是「为附带功能编 150 MB WebKit 不划算」的实际取舍。deb / 发行版构建里缺 WebKit 属于「装个包就好」，提示里只写 `gir1.2-webkit-6.0`，不推荐外部应用。

## 七、维护清单

- **升 `runtime-version` 时必须同步改 `add-extensions…texlive.version`**，并在首选项文案里同步分支号；只改一个必炸，测试会拦文案那一半。
- texlive 扩展在 Flathub 上升级大版本（如 `26.08`）后，`25.08` 分支会被保留但不再更新；等运行时换代再跟。
- 新增宿主侧工具（新编译器、新的外部 CLI）时，走 `sandbox.which_on_host()` + `sandbox.spawn_argv()`，不要直接 `shutil.which` + `Popen`——沙盒里那条路永远返回「未安装」。

## 八、排障

| 症状 | 原因 | 处理 |
|---|---|---|
| 装了扩展仍报「找不到 LaTeX 解释器」 | 扩展分支与 manifest 的 ref 不一致 | `flatpak list --app --columns=application,branch` 核对是 `//25.08` |
| `pdflatex: symbol lookup error` / `GLIBC_2.4x not found` | 扩展分支的底座比运行时新 | 同上，改回与 runtime 同底座的版本 |
| Typst / Git 面板显示未安装 | 宿主没装，或漏了 `--talk-name=org.freedesktop.Flatpak` | 先确认宿主 `which typst`；再看 finish-args |
| 外部 PDF 查看器 / 打开文件夹无反应 | 走了 `Gio.AppInfo` 而不是 portal | 检查调用点是否都改用了 `setzer/helpers/uri_launcher.py` |
| 首次构建卡在 `texlive` 模块 | 该模块只是 `install -d /app/texlive` 造挂载点，卡住通常是后续模块在编译 | 看 `flatpak-builder` 日志定位真实模块 |
| `build-export` 报 `…-symbolic.svg is not a valid icon: Format not recognized` | SVG 的 `<svg>` 标签前面夹了 XML 注释/多余内容：`flatpak build-export` 用 `flatpak-validate-icon` 校验，而它靠 `gdk_pixbuf_get_file_info()` 嗅探格式，只看文件开头几个字节，前置换行注释会让它认不出 SVG（图标本身完全合法）。把注释挪进 `<svg>` 元素内部即可 | 
| 打印对话框里一台打印机都没有 | 沙盒内没有 CUPS socket，`Gtk.PrintUnixDialog` 枚举不到宿主队列 | 当前不支持；只能「打印到文件」导出 PDF |

## 九、许可证与第三方声明

Flatpak bundle 会把 poppler、hunspell、词典、VTE、libportal 等第三方组件编进 `/app`，等同于在分发它们；因此每个模块都必须把许可证文本装进 `/app/share/licenses/<module>/`。NeoSetzer 自身的 `COPYING` / `NOTICE` 由 meson 安装到 `/app/share/licenses/org.cvfosammmm.NeoSetzer/`。

实现方式是 manifest 里每个模块的 `post-install`：

| 模块 | 安装位置 |
|---|---|
| `boost` | `share/licenses/boost/LICENSE_1_0.txt` |
| `poppler` | `share/licenses/poppler/COPYING` |
| `popplerdata` | `share/licenses/poppler-data/COPYING{,.adobe,.gpl2,.gpl3}` |
| `numpy` | `share/licenses/numpy/`（从 wheel 的 `dist-info/licenses` 复制） |
| `hunspell` | `share/licenses/hunspell/`（COPYING、COPYING.LESSER、COPYING.MPL、license.*） |
| `enchant` | `share/licenses/enchant/COPYING.LIB` |
| `python3-pyenchant` | `share/licenses/pyenchant/LICENSE.txt` |
| `hunspell-dictionaries` | `share/licenses/hunspell-dictionaries/<lang>.txt`（逐语言许可证） |
| `vte` | `share/licenses/vte/COPYING.{LGPL3,GPL3,XTERM,CC-BY-4-0}` |
| `libportal` | `share/licenses/libportal/COPYING` |

注意 `poppler` / `popplerdata` 开了 `builddir: true`，`post-install` 的工作目录是 `_flatpak_build`，所以源文件路径用 `../COPYING`。

没有使用 `license-files` 键：Ubuntu 24.04 仓库里的 flatpak-builder 低于 1.4.5，不支持该键；且 1.4.5–1.4.7 的 `license-files` 有 CVE-2026-39977。升级到 1.4.8+ 后可以把常见文件简化为 `license-files`，但词典的小写 `license` 文件仍要单独处理。

`build-flatpak.yml` 的 smoke test 会列出 `/app/share/licenses` 并逐项断言，缺文件直接失败。新增或升级模块时同步更新那份断言列表。

`vte` 和 `libportal` 的源码同时钉了 `tag` 与 `commit`：tag 可移动，`commit` 保证可复现并便于许可证溯源。
