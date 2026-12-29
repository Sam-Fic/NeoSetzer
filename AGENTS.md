# AGENTS.MD

本文件是 AI 协作索引。遇到对应场景时，先查阅指向的文档再动手。

| 场景 | 查阅文档 |
|------|----------|
| 改动了可翻译字符串、新增/删除 Python 源文件或 XML 翻译属性 | [po/README.md](po/README.md) |
| po 大面积格式 diff / blame 被归一化污染 | [po/README.md](po/README.md)「规范形态与归一化」 |
| 创建或修改 UI / 设计（弹窗、颜色、间距、组件等） | [docs/ui-guidelines.md](docs/ui-guidelines.md) |
| 写 GTK / libadwaita 代码（API 坑位、崩溃、静默失败）；改 PDF 正向/反向 SyncTeX 跳转或编译后滚动行为 | [docs/dev/gtk-pitfalls.md](docs/dev/gtk-pitfalls.md) |
| UI 目检 / 人工验证（Xvfb、niri 桌面、截图、无障碍树） | [docs/dev/ui-verification.md](docs/dev/ui-verification.md) |
| 发版（版本号、CHANGELOG、tag） | [docs/RELEASE.md](docs/RELEASE.md) |
| 打包（Debian / Flatpak / Windows / macOS） | [docs/packaging/](docs/packaging/) |
| 运行测试（`meson test`、`python -m unittest`） | [CONTRIBUTING.md](CONTRIBUTING.md)「代码贡献」；**在本机跑一律用 `./scripts/dev/test-headless`，禁止直接 `meson test`（GUI 用例会弹窗到用户桌面）** |
| 静态检查（ruff，`_`/`ngettext` 注入约定） | [CONTRIBUTING.md](CONTRIBUTING.md)「静态检查」 + [ruff.toml](ruff.toml) |
| 写提交信息、新增或修改 git 钩子 | [CONTRIBUTING.md](CONTRIBUTING.md)「提交规范」「Git 钩子」 + `scripts/dev/git-hooks/` |
| 写/改用户片段、新增导入格式、改导出格式或导入冲突策略 | [docs/snippets.md](docs/snippets.md) |
| 示例项目结构与 Magic Comment | [data/resources/example_project/README.md](data/resources/example_project/README.md) |
| 写测试夹具/示例内容，怀疑个人信息进了仓库 | [scripts/dev/scan_personal_info.py](scripts/dev/scan_personal_info.py)；私密词表见 [scripts/dev/personal-patterns.example.txt](scripts/dev/personal-patterns.example.txt) |

## 协作纪律

- **删除或改调用前全量核对引用**：使用 `grep -rc` 或全量输出，不能用 `head` 截断后的非空输出判断仍有调用者；删代码前必须确认真零。
- **收尾检查清单**：新增/删除/重命名测试后同步 `tests/python/meson.build`；新增/删除 Python 源文件后运行 `po/generate-potfiles.sh`；改动可翻译字符串后运行 `po/update-pot.sh` 并同步 po（不要用 `ninja setzer-pot` 代替）；发版时同时更新 `meson.build`、CHANGELOG、metainfo `<release>` 与 tag。`test_project_manifests.py` 会拦住测试和 POTFILES 漏注册。
- **丢弃项必须具名**：禁止 `_, x = ...` 式解包。`_` 是 builtins 注入的翻译函数，元组丢弃项会把 str 写进模块全局遮蔽它，此后该模块的 `_(...)` 全部报 TypeError（详见 [docs/ui-guidelines.md](docs/ui-guidelines.md) 8.1）。
- **多行提交信息写 `/tmp/msg_*.txt` 后 `git commit -F`**：`-m` 里的 `\n` 会留字面量。
- **纯格式变更单独成 commit，并登记 [.git-blame-ignore-revs](.git-blame-ignore-revs)**：归一化、批量重排不与语义改动混提，避免 blame 污染（po 详见 [po/README.md](po/README.md)「规范形态与归一化」）。
- **在本机跑测试一律用 `./scripts/dev/test-headless`**：它用 Xvfb + `GDK_BACKEND=x11` 隔离显示，避免 GUI 用例弹窗到用户桌面；禁止直接 `meson test`（Wayland 会话下会弹窗打断用户）。工具参数原样透传，如 `./scripts/dev/test-headless test_persistence`。CI 的无显示环境不受此约束。
- **不要在真实桌面上用模拟输入操作程序**：禁止模拟鼠标点击、键盘输入、触摸或浏览器自动化等输入行为；其余需要人工 UI 交互验证的场景交给用户操作。
- **界面验证只在用户明确允许后进行**：用虚拟显示器（如 Xvfb）开窗口、截图等界面验证，须用户明确允许，且不得让窗口出现在用户的主显示器上；`./scripts/dev/test-headless` 跑测试属常规开发流程，不受此限。
- **重新运行 `meson`/`ninja` 构建需用户明确要求**：纯 Python 源码改动用 `./scripts/dev/setzer.dev` 直接跑，无需构建。
- **写代码不必顺手补翻译**：新代码实现、功能开发时不负责翻译补充（补译各语言 po、打磨译文）；新增字符串保持未翻译状态即可，由用户或单独流程处理。上面的 pot 生成/同步机制仍照常执行，用户明确要求补译时再做。
- **测试夹具一律用合成值**：路径用 `/home/user/…`，项目名用「示例项目」这类中性词；不要把真实项目名、论文标题、本机用户名写进用例。`scripts/dev/scan_personal_info.py` 会在 pre-commit 时拦下这类内容，私密词表（真实字符串）在仓库外 `~/.config/personal-info-scan/patterns.txt`（全机共用，改一处全机生效），**词表本身绝不能进仓库**。钩子带 `--only-published`：仓库没配 remote（纯本地）就跳过，不添摩擦。
- **禁止代用户回复 issue**
