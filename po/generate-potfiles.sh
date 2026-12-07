#!/bin/sh
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

cd "$(dirname "$(realpath "$0")")/.."

echo "# generated on $(date -u)" > ./po/POTFILES

echo "" >> ./po/POTFILES
echo "./data/io.github.sam_fic.NeoSetzer.metainfo.xml.in" >> ./po/POTFILES
echo "./data/io.github.sam_fic.NeoSetzer.desktop" >> ./po/POTFILES
# XML 不能与 Python 混在同一次带 --its 的 xgettext 调用中，否则 Python
# 也会被当作 XML 解析。latexdb 由 update-pot.sh 单独提取。

echo "" >> ./po/POTFILES
find ./setzer -name '*.py' | sort >> ./po/POTFILES
