#!/bin/bash
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later
#
# update-pot.sh — 重新生成 po/setzer.pot
#
# Python/desktop/metainfo 与 latexdb XML 必须分两次调用 xgettext：
# --its 会让同一次调用中的 .py 也按 XML 解析。随后用 msgcat 合并。
# 本脚本只更新 POT，不修改各语言 .po；之后运行 ./po/sync-po.sh。
#
set -euo pipefail

cd "$(dirname "$0")/.."

VERSION=$(sed -n "s/^  version: '\([^']*\)',/\1/p" meson.build)
if [ -z "$VERSION" ]; then
    echo "无法从 meson.build 读取项目版本" >&2
    exit 1
fi

TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

COMMON_ARGS=(
    --from-code=UTF-8
    --package-name=NeoSetzer
    --package-version="$VERSION"
    --msgid-bugs-address=https://github.com/Sam-Fic/NeoSetzer/issues
)

xgettext "${COMMON_ARGS[@]}" \
    --keyword=_ \
    --keyword=_ngettext:1,2 \
    --files-from=po/POTFILES \
    --directory=. \
    --output="$TMPDIR/sources.pot"

# 只提取仍由 LaTeXDB.get_packages_dict() 经 gettext 翻译的软件包描述。
# 命令描述目前为空，语言名使用原生自名，不要扩大为整个 latexdb 目录。
xgettext "${COMMON_ARGS[@]}" \
    --its=po/setzer.its \
    data/resources/latexdb/packages/general.xml \
    --output="$TMPDIR/latexdb.pot"

msgcat "$TMPDIR/sources.pot" "$TMPDIR/latexdb.pot" \
    --output-file=po/setzer.pot

# xgettext/msgcat 会写入无效的 Plural-Forms 占位符；msgfmt --check 会因此
# 对 POT 报 invalid nplurals value。
sed -i '/^"Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;/d' po/setzer.pot

echo "已更新 po/setzer.pot；下一步：./po/sync-po.sh"
