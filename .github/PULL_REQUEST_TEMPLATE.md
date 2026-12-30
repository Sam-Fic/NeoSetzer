## 变更说明 / Description

<!-- 简要描述本次 PR 的目的和改动内容 -->
<!-- Briefly describe the purpose of this PR and what it changes -->

## 检查清单 / Checklist

- [ ] CI 全部通过（Run unit tests）/ All CI checks pass (Run unit tests)
- [ ] 如涉及 `.po` 翻译文件改动 / If `.po` translation files are changed:
  - [ ] 已运行 `./po/sync-po.sh` 同步至最新模板 / Ran `./po/sync-po.sh` to sync with the latest template
  - [ ] `./po/sync-po.sh --check` 全部通过 / `./po/sync-po.sh --check` passes
  - [ ] `po/setzer.pot` 已同步至最新（如改动了可翻译字符串）/ `po/setzer.pot` is up to date (if translatable strings changed)
  - [ ] 翻译由 AI agent（大语言模型）直接完成，无需人工校对；未使用传统机器翻译引擎（Google 翻译、DeepL 等）/ Translations were made directly by an AI agent (LLM), no human proofreading needed; no traditional machine translation engine was used (Google Translate, DeepL, etc.)
- [ ] 如涉及代码改动 / If code is changed:
  - [ ] 新增/修改的功能已测试 / New or changed features are tested
  - [ ] 提交信息遵循 Conventional Commits 格式 / Commit messages follow the Conventional Commits format
