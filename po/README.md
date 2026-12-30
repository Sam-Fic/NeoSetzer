# po 目录说明

本文件记录 po 目录的文件清单和翻译维护流程。代码贡献规范见 [CONTRIBUTING.md](../CONTRIBUTING.md)。

## 文件清单

| 文件 | 用途 |
|------|------|
| `LINGUAS` | 支持的语言代码列表，每行一个 |
| `POTFILES` | Python、desktop 和 metainfo 的源文件清单，由 `generate-potfiles.sh` 生成；latexdb XML 由 `update-pot.sh` 单独提取 |
| `setzer.pot` | 翻译模板，由 `update-pot.sh` 生成并纳入版本控制；CI 校验各 `.po` 的完整性与格式，`test_project_manifests.py` 校验 POT 的 msgid 集合是否最新 |
| `update-pot.sh` | 分两次提取 Python/desktop/metainfo 与软件包 XML，再用 msgcat 合并为 POT |
| `setzer.its` | ITS 规则，让 xgettext 提取 XML 资源文件中的可翻译字符串；当前仅 `package/@description` 仍需提取 |
| `*.po` | 各语言的翻译文件 |
| `sync-po.sh` | po 同步与校验脚本（`--check` 默认对未翻译报错；`--check --allow-untranslated` 只警告，CI 用） |
| `generate-potfiles.sh` | 重新生成 POTFILES 清单 |
| `meson.build` | gettext 安装声明；`_ngettext` 复数 keyword（`--keyword=_ngettext:1,2`）在此定义 |

`setzer` 是 gettext 域名和资源命名前缀，保留该名称以保持既有安装和翻译文件兼容性。

## 更新翻译

当源代码新增或修改了可翻译字符串后，需要同步 `.po` 文件。**请使用 `po/sync-po.sh`，不要手动运行 `msgmerge`**：默认 fuzzy matching 可能把不相关的旧翻译错配到新 msgid，产生难以 review 的 diff；`sync-po.sh` 使用 `--no-fuzzy-matching`、`--sort-by-file`，并自动清理 obsolete 条目。

```bash
# 0. 仅在新增/删除 Python 源文件后重建源文件清单
./po/generate-potfiles.sh

# 1. 生成最新的 pot 模板（自动合并软件包 XML 描述）
./po/update-pot.sh

# 2. 同步全部 po 文件（清理 obsolete、零 fuzzy、稳定排序）
./po/sync-po.sh

# 3. 在 .po 文件中补译新增的未译条目（--check 默认对未翻译条目报错；CI 用 --allow-untranslated 只警告）

# 4. 提交前校验
./po/sync-po.sh --check
```

不要把 `latexdb/commands/*.xml` 或 `languages.xml` 加回提取范围：命令描述目前为空，语言名使用各语言原生自名。只有 `general.xml` 的 `package/@description` 仍由 `LaTeXDB.get_packages_dict()` 调用 `_()` 翻译。若以后新增其他 XML 翻译属性，先确认运行时确实经过 gettext，再在 `update-pot.sh` 中单独增加提取步骤，不要整目录扫描，也不要把 XML 塞进带 `--its` 的同一次 Python 提取调用。

不要运行 `ninja -C builddir setzer-pot` 来代替本脚本：Meson 的该目标只读取 `POTFILES`，会覆盖掉 `update-pot.sh` 合并的软件包 XML 条目。误运行后重新执行 `./po/update-pot.sh` 即可；`test_project_manifests.py` 会发现 POT 缺少这些条目。

只同步或校验一种语言时：

```bash
./po/sync-po.sh es
./po/sync-po.sh --check es
```

提交前确认 `./po/sync-po.sh --check` 通过，并在改动可翻译字符串后运行过 `./po/update-pot.sh`：`--check` 不检查 POT 新鲜度，`test_project_manifests.py` 会检查。CI 使用 `--check --allow-untranslated`：单纯的未翻译条目只打警告、不阻断流水线，fuzzy、obsolete、换行结尾不一致仍报错。译文由 AI agent（大语言模型）直接完成，无需额外的人工校对步骤；禁用传统机器翻译引擎（Google 翻译、DeepL 等）。

## 批量修改译文

脚本或手工批量改 `.po`（msgid 搬家、统一术语等）时注意：po 文件由 `sync-po.sh`（`msgcat --no-wrap --sort-by-file`）产出，行不折行、`#:` occurrence 注释一行一条。

- 用 [polib](https://polib.readthedocs.io/) 时在 `polib.pofile(path, wrapwidth=-1)` 加载阶段传 `wrapwidth=-1`；当前版本的 `POFile.save()` 不接受 `wrapwidth` 关键字。默认 78 会重折行、把多条 occurrence 合并成一行，产生大量 diff 噪音。
- polib 保存后跑 `msgcat --no-wrap --sort-by-file po/X.po -o po/X.po` 归一化格式，再 `msgfmt --check po/X.po` 验证。
- `entry.msgstr_plural` 的键是 **int**（`0` / `1`）不是字符串：用 `forms.get('0')` 会静默取到空串并清空译文。
- 改 msgid 后旧译文可从 `git show HEAD:po/X.po` 解析找回，搬到新 msgid。
- 数未翻译条目：`msgattrib --untranslated --no-obsolete po/X.po | grep '^msgid ' | sed 1d | grep -c '^msgid '`（msgattrib 会把头部条目也输出，`sed 1d` 跳过）。

## 规范形态与归一化

po 的规范形态即 `sync-po.sh` 的产物：`msgcat --sort-by-file --no-wrap`——`#:` occurrence 注释一条一行、msgstr 不折行、条目按源码位置排序。绕过脚本的手改（polib 默认 wrapwidth、裸 `msgmerge`、xgettext 直接产出等）会留下折行漂移，下一次 sync 会把整个文件重排进 diff。

- 2026-11-20 已一次性收敛历史漂移（commit `6fab5ec4`，已登记 [.git-blame-ignore-revs](../.git-blame-ignore-revs)）。此后按「更新翻译」流程走，diff 应当干净；若 po 再次出现大面积格式 diff，先怀疑有人绕过了 `sync-po.sh`。
- 纯格式归一化必须单独成 commit，不与语义改动（改 msgid、改译文）混合，并把提交 hash 登记进根目录 [.git-blame-ignore-revs](../.git-blame-ignore-revs)：GitHub blame 视图自动跳过；本地生效执行 `git config blame.ignoreRevsFile .git-blame-ignore-revs`。

## 新增语言

将 `lang` 替换为语言代码：

```bash
./po/update-pot.sh
cp po/setzer.pot po/lang.po
```

翻译 `po/lang.po` 后，将语言代码加入 `LINGUAS`，再运行 `./po/sync-po.sh --check` 确认通过。

## 测试翻译

Meson 的翻译测试需要先执行临时安装：

```bash
DESTDIR=/tmp/neosetzer-i18n meson install -C builddir
LANGUAGE=lang ./scripts/dev/setzer.dev
```

将 `lang` 替换为要验证的语言代码。完成后可删除 `/tmp/neosetzer-i18n`。

## .po 元数据模板

新建或重置 `.po` 文件头部时可使用以下模板：

```po
msgid ""
msgstr ""
"Project-Id-Version: NeoSetzer\n"
"Report-Msgid-Bugs-To: https://github.com/Sam-Fic/NeoSetzer/issues\n"
"POT-Creation-Date: YEAR-MO-DA HO:MI+ZONE\n"
"PO-Revision-Date: YEAR-MO-DA HO:MI+ZONE\n"
"Last-Translator: FULL NAME <EMAIL@ADDRESS>\n"
"Language-Team: LANGUAGE\n"
"Language: lang\n"
"MIME-Version: 1.0\n"
"Content-Type: text/plain; charset=UTF-8\n"
"Content-Transfer-Encoding: 8bit\n"
```

不要在 `.po` 文件开头新增版权行，以保持历史版权策略一致。
