# NeoSetzer

<div align="center">
  <img src="data/io.github.sam_fic.NeoSetzer.svg" alt="NeoSetzer" width="128" height="128">
</div>

[简体中文](README.zh-CN.md)

---

Simple yet full-featured LaTeX editor for Linux, Windows, and macOS, adhering to the GNOME HIG.

> This is a fork of [Setzer](https://github.com/cvfosammmm/Setzer) by Robert Griesel ([@cvfosammmm](https://github.com/cvfosammmm)).
> The original project site is <https://www.cvfosammmm.org/setzer/>, licensed under GPL-3.0-or-later.

![Screenshot](data/screenshot.png)

Feedback on design, code architecture, bugs, and feature requests is welcome through this repository's issue tracker.

The application has been redesigned based on the original project to comply with the GNOME HIG—offering a modern and visually polished interface.

The UI/UX design has been thoroughly optimized; I hope you’ll appreciate the meticulous details I’ve crafted :)

## Features

NeoSetzer keeps Setzer's familiar edit–build–preview workflow while adding a modern GNOME interface and a large set of authoring, diagnostic, and AI-assisted tools. Features that depend on external programs (PhiTeX, chktex, Git, an AI agent CLI) are optional and degrade gracefully when the tool is not installed.

### What this fork adds beyond upstream Setzer

| Area | Highlights |
|------|------------|
| Interface | Full GNOME HIG redesign on GTK 4 / libadwaita, native Adwaita |
| Command discovery | Built-in **Command Palette** (`Ctrl+.`) with fuzzy search, categories, keywords, and recent commands |
| AI assistance | **AI annotations** on source selections or PDF regions, **AI Fix** for build errors, an embedded **agent terminal**, adapters for opencode / claude / codex / gemini / aider / pi / codebuddy, and a PDF diff of AI edits |
| Live compilation | **PhiTeX** fast incremental compilation with live preview, and precise SyncTeX in both directions |
| Live preview | **TikZ snippet preview**, **math preview on hover**, PDF search, text selection, magnifier toolbar, independent preview window, and external-change monitoring |
| Git | Gutter change marks, a **Changes / Commits** sidebar, stage / commit / push actions, and file diffs |
| Structured authoring | Document Wizard, user document templates, Insert Table with CSV/TSV import, matrix dialog, image insertion, bibliography manager and formatting, Preamble Assistant |
| Editing | Multi-cursor and column selection, code folding, sticky scroll, snippets, smart quotes, automatic braces for sub/superscripts, list continuation, bracket completion, bookmarks, spell checking with a managed word list |
| Live collaboration | Browser-based real-time co-editing powered by **TeXWerk** (NeoSetzer fork): compilation stays with local **PhiTeX**, share link & QR code dialog, source/PDF AI annotation sync, and live comments & chat |
| Typst | Edit, build and preview `.typ` documents with the external `typst` CLI; syntax highlighting, structure outline, live diagnostics, hover and go-to-definition through an optional [Tinymist](https://github.com/Myriad-Dreamin/tinymist) language server |

## Platform Support

| Platform | Runtime stack |
|----------|---------------|
| Linux (Ubuntu 26.04+, Debian 14+, Fedora, Arch, ...) | System GTK4 + libadwaita 1.9+ |
| Linux (Flatpak, x86_64) | `org.gnome.Platform//51` + TeX Live SDK extension |
| Windows 10/11 (x86_64) | Portable MSYS2 UCRT64 GTK4 stack |
| macOS Apple Silicon (ARM64) | Self-contained `.app` release package |
| WSL (Windows Subsystem for Linux) | Linux distribution inside WSL |

## Installation

Prebuilt packages are published on [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases): Debian/Ubuntu `.deb`, a Flatpak bundle, a Windows portable zip, and a macOS Apple Silicon `.app`. Building from source is also supported on Linux and Windows (via MSYS2).

See the [installation guide](docs/INSTALL.md) for prerequisites, platform-specific steps, LaTeX distribution setup, and optional Typst/Tinymist and TeXWerk collaboration setup ([简体中文](docs/INSTALL.zh-CN.md)).

To build documents, choose a LaTeX interpreter in Preferences → Build System; [PhiTeX](https://phitex.org/) is recommended.

## Getting in touch

Development and discussion for this fork take place on GitHub at [https://github.com/Sam-Fic/NeoSetzer](https://github.com/Sam-Fic/NeoSetzer "project url").
For the original upstream project, see [https://github.com/cvfosammmm/setzer](https://github.com/cvfosammmm/setzer).

## Acknowledgements

NeoSetzer is a fork of [Setzer](https://github.com/cvfosammmm/Setzer) by Robert Griesel and contributors. The original project, its code contributors and its translators are credited in [AUTHORS.md](AUTHORS.md) and in the in-app About dialog.

NeoSetzer draws some inspiration from other LaTeX editors. For example the symbols are mostly the same as in LaTeXila, the autocomplete suggestions are inspired by Texmaker and largely derived from TeXstudio's completion files. Syntax highlighting schemes are based on the Tango scheme in GtkSourceView and the Gnome Builder Scheme.

Third-party components included in the source tree or in the binary packages — GtkSourceView language specifications, the `typst.lang` file from Typesetter, the LaTeX2e unofficial reference manual, LaTeX command data derived from TeXstudio, the Adwaita icon theme and GNOME Icon Library, plus the bundled runtime libraries — are listed with their licenses in [NOTICE](NOTICE). The license notices inside those files take precedence.

Icons: [Icon Library](https://gitlab.gnome.org/World/design/icon-library)

UI Design Reference: [GNOME Text Editor](https://gitlab.gnome.org/GNOME/gnome-text-editor)

Reference Project for AI Annotations Feature: [Papilot](https://papilot.ai/)

Fast LaTeX Compiler: [PhiTeX](https://phitex.org/)

Typst Compiler: [Typst](https://typst.app/)

Typst language server: [Tinymist](https://github.com/Myriad-Dreamin/tinymist)

Real-time collaboration & WebUI: [TeXWerk](https://github.com/vsitzmann/texwerk)

CRDT synchronization model: [Yjs](https://github.com/yjs/yjs)

QR code encoding in the share dialog: [libqrencode](https://github.com/fukuchi/libqrencode)

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community expectations. Security issues should be reported privately as described in [SECURITY.md](SECURITY.md).

## License

NeoSetzer is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. See [COPYING](COPYING) for the full license text.

NeoSetzer is a modified version of Setzer. The fork was created in July 2026; the modifications are documented in [CHANGELOG.md](CHANGELOG.md) and the Git history. Third-party components and their licenses are listed in [NOTICE](NOTICE). Contributors are listed in [AUTHORS.md](AUTHORS.md).
