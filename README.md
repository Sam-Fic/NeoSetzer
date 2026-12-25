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
| Typst | Edit, build and preview `.typ` documents with the external `typst` CLI; syntax highlighting, structure outline, live diagnostics, hover and go-to-definition through an optional [Tinymist](https://github.com/Myriad-Dreamin/tinymist) language server |
| Live collaboration | Browser-based real-time co-editing powered by **TeXWerk** (NeoSetzer fork): compilation stays with local **PhiTeX**, share link & QR code dialog, source/PDF AI annotation sync, and live comments & chat |

### Live collaboration (TeXWerk WebUI)

NeoSetzer can host a project for browser-based collaborators through a checkout of the [NeoSetzer fork of TeXWerk](https://github.com/Sam-Fic/texwerk) (upstream: [vsitzmann/texwerk](https://github.com/vsitzmann/texwerk)). Your local project directory never moves and no files are uploaded to a third-party service: browsers connect directly to the TeXWerk server started on your machine.

- **Requirements & setup (Linux):** Node.js **22.18+**, `bubblewrap` (`bwrap`) for sandboxed serving, and a **built** checkout of the TeXWerk fork (`npm install` and build producing `dist/client/index.html`). Point **Preferences → Build System → TeXWerk Live Collaboration → TeXWerk Checkout Folder** at that checkout. NeoSetzer never downloads or installs TeXWerk itself; use the **Copy installation prompt for your AI Agent** button in that preferences group to hand the install/build task to your agent.
- **Starting & sharing:** open the main **hamburger menu → Share Project…** (the optional header-bar share button is hidden by default and can be enabled via *Show Share Button in Header Bar* in the same preferences group). The centered dialog shows the share URL and a **QR code**, and lets you choose the bind scope: **LAN**, **Tailscale**, or **Local only** (`127.0.0.1`). It always binds a specific IPv4 address, never `0.0.0.0`. Only browsers on a network you can reach (or Tailscale) can join; TeXWerk is not meant to be exposed to the public internet.
- **Compilation stays on your machine:** the web UI runs in host-compile mode, so compilation is owned by NeoSetzer with **PhiTeX**. The *Web compile* policy (`auto` / `ask` / `deny`, default `auto`) controls what happens when someone clicks Build in a browser. A first-time visitor immediately sees the PDF NeoSetzer already produced instead of waiting for a fresh build. Your chosen collaboration name is prefilled for your own browser via `?name=` (share links omit it so guests pick their own names).
- **Any project directory:** projects can live anywhere on disk (not only inside a TeXWerk root directory); external project directories are protected from web-side rename/move/delete. While a document is managed by a live session, TeXWerk's server writes Y.Text changes atomically to disk and undo/redo and save/compile shortcuts route through the session; local auto-build and mtime reload checks step aside.
- **AI annotations in the browser:** the web UI's right sidebar has an **AI** tab synchronized in real time with NeoSetzer's native **AI annotations** model — same numbering (`AI #N`), presets from your preferences, instructions, source highlights, gutter badges, PDF pins, and a *Sent / History* group. Select source text in the browser and click **✨ AI** (`Ctrl+Alt+A`) to draft an annotation. **Send / Send All** dispatches the annotations through NeoSetzer's real agent workflow (`AnnotationSender`) on your desktop (untrusted directories still ask for confirmation in NeoSetzer); viewers can draft notes, only editors can trigger sending.
- **Comments & chat everywhere:** web UI comments and chat sync live in both directions with NeoSetzer's native **Comments & Chat** window (*Share Project* dialog → **Open Comments & Chat**). Open comments are highlighted in the local editor, and new chat messages / mentions trigger toasts when the window is not focused on that tab.

## Platform Support

| Platform | Runtime stack |
|----------|---------------|
| Linux (Ubuntu 26.04+, Debian 14+, Fedora, Arch, ...) | System GTK4 + libadwaita 1.9+ |
| Linux (Flatpak, x86_64) | `org.gnome.Platform//51` + TeX Live SDK extension |
| Windows 10/11 (x86_64) | Portable MSYS2 UCRT64 GTK4 stack |
| macOS Apple Silicon (ARM64) | Self-contained `.app` release package |
| WSL (Windows Subsystem for Linux) | Linux distribution inside WSL |

## Installation

1. **Debian/Ubuntu package** — Prebuilt `.deb` packages are published in the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this fork. Check there for the latest build. The package name is `neosetzer` (it replaces the upstream `setzer` package from the Debian repositories); the installed command stays `setzer`.
2. **Flatpak bundle** — `NeoSetzer-<version>-x86_64.flatpak` in the same Releases page. See [Running NeoSetzer on Flatpak](#running-neosetzer-on-flatpak); note that TeX Live is not bundled.
3. **Windows portable zip** — `setzer_<version>_windows_x64.zip` in the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this fork. Extract anywhere and run `ucrt64\bin\setzer.exe`; no MSYS2 or installer needed. See [Using the portable zip](#using-the-portable-zip).
4. **macOS Apple Silicon application** — Download `setzer_<version>_macos_arm64.zip`, extract `NeoSetzer.app`, and see [macOS packaging notes](docs/packaging/macos.md) for the current Gatekeeper and signing status.
5. **Build from source** (see below) — works on any Linux distribution or Windows (via MSYS2) with the dependencies available.

> **Nightly builds (testing only).** Linux `.deb`/Flatpak, Windows x64 and macOS arm64 artifacts are rebuilt from `master` daily and attached to the [nightly pre-release](https://github.com/Sam-Fic/NeoSetzer/releases/tag/nightly). They can break at any time and are not the recommended installation source; the Windows and macOS packages are unsigned.

> **Not on Flathub.** This fork is distributed from the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this repository only. The Flatpak build is a plain `.flatpak` file attached to those releases, not a Flathub listing.

## Running NeoSetzer on Debian/Ubuntu

NeoSetzer is developed and tested on Ubuntu.

> **Supported distributions:** The prebuilt `.deb` requires **GTK 4.10+**, **libadwaita 1.9+** (GNOME 50 or newer; the app also uses `Adw.ToggleGroup`, `Adw.Spinner`, `Adw.ShortcutsDialog` and `Adw.Sidebar`) and **Python 3.10+**; these constraints are declared in its `Depends`, so it targets **Ubuntu 26.04 or newer** and **Debian 14 (forky) or newer**. Older releases do not satisfy the constraints: apt refuses the install (e.g. Ubuntu 24.04 ships libadwaita 1.5, Ubuntu 25.10 ships 1.8), and building from source does not help either (the GI bindings above are resolved at import time). Upgrade the system instead.
>
> `gir1.2-webkit-6.0` and `gir1.2-vte-3.91` are **optional** dependencies (Recommends). WebKit powers the help window's embedded browser and the embedded Typst web preview: without it, help pages and the Typst preview both open in the system browser (install `gir1.2-webkit-6.0` to embed them). VTE powers the embedded AI agent terminal: without it, AI sending falls back to an external terminal plus the clipboard. The app starts normally without either.

1. Run the following command to install prerequisite packages:

   ```bash
   # Run in a Linux terminal
   apt-get install meson ninja-build python3-gi gir1.2-gtk-4.0 gir1.2-gtksource-5 gir1.2-pango-1.0 gir1.2-poppler-0.18 gir1.2-soup-3.0 gettext python3-cairo python3-gi-cairo gir1.2-adw-1 python3-numpy gir1.2-xdp-1.0
   ```

   Optional WebKit/VTE integration:

   ```bash
   apt-get install gir1.2-webkit-6.0 gir1.2-vte-3.91
   ```

   > Note: `gir1.2-xdp-1.0` (the libportal GIR) is only used for Linux/Flatpak detection. Windows does not use these apt package names; WebKit/VTE remain optional there and degrade according to whether their GI bindings are available (see below).

2. Clone the NeoSetzer repository from GitHub:

   ```bash
   # Run in a Linux terminal
   git clone https://github.com/Sam-Fic/NeoSetzer.git
   ```

3. Change into the NeoSetzer folder:

   ```bash
   # Run in a Linux terminal
   cd NeoSetzer
   ```

4. Run meson:

   ```bash
   # Run in a Linux terminal
   meson setup builddir
   ```

   > Note: Some distributions may not include systemwide installations of Python modules which aren't installed from distribution packages. In this case, you want to install NeoSetzer in your home directory with `meson setup builddir --prefix=~/.local`.

5. Install NeoSetzer with:

   ```bash
   # Run in a Linux terminal
   ninja install -C builddir
   ```

   Or run it locally:

   ```bash
   # Run in a Linux terminal
   ./scripts/dev/setzer.dev
   ```

## Running NeoSetzer on Flatpak

The Flatpak build ships as a single-file bundle attached to the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this fork; it is not published on Flathub. Flathub is still useful as the source of the runtime:

```bash
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user ./NeoSetzer-<version>-x86_64.flatpak
```

**TeX Live is not bundled.** Nothing compiles until you install the TeX Live SDK extension yourself — it is a 3–4 GB download, and the branch must match the runtime's freedesktop-sdk base:

```bash
flatpak install flathub org.freedesktop.Sdk.Extension.texlive//26.08
```

Preferences shows the same command when no interpreter is found. `tlmgr` cannot write into the extension (it is mounted read-only), so install extra packages into `~/texmf`.

**Upgrading from a build with the old app ID (`org.cvfosammmm.NeoSetzer`)?** Flatpak treats the new ID as a separate app, so sandboxed settings are not inherited. Quit both builds and copy them once:

```bash
old="$HOME/.var/app/org.cvfosammmm.NeoSetzer"; new="$HOME/.var/app/io.github.sam_fic.NeoSetzer"
mkdir -p "$new/config/neosetzer" "$new/data/io.github.sam_fic.NeoSetzer"
cp -a "$old/config/neosetzer/." "$new/config/neosetzer/"
cp -a "$old/data/org.cvfosammmm.NeoSetzer/." "$new/data/io.github.sam_fic.NeoSetzer/"
```

Then remove the old app with `flatpak uninstall org.cvfosammmm.NeoSetzer`. `.deb` and source builds do not need this: the config directory name is unchanged and user templates are migrated automatically.

Differences from the `.deb` build worth knowing before you switch:

- WebKit is not part of the runtime, so help pages and the Typst preview open in your system browser instead of being embedded.
- Printing to physical printers is not supported; the PDF can still be exported.
- The bundle can read Documents, Downloads and Desktop, plus `~/texmf` read-only. Projects elsewhere open through **Open a Folder…**: the file chooser hands the whole folder tree to the sandbox, and that grant survives restarts. Paths the app must use without a picker (a custom `TEXMFHOME`, a fixed external resource directory) need Flatseal or `flatpak override`; the first-run guide has a copyable command (reopen it from Preferences → General → Flatpak setup and troubleshooting). It also asks for `org.freedesktop.Flatpak` bus access because external viewers, Typst/Tinymist, PhiTeX and Git run as the host's own tools.

To update, download the newer bundle and reinstall it:

```bash
flatpak install --user --reinstall ./NeoSetzer-<version>-x86_64.flatpak
```

## Running NeoSetzer on Windows

NeoSetzer supports Windows natively. The GTK4 runtime stack is provided by **MSYS2** (the only reliable source of up-to-date GTK4 / libadwaita / GtkSourceView 5 / Poppler binaries on Windows).

There are two ways to get it running:

- **Portable zip** — the easy way, no MSYS2 required. See directly below.
- **Build from source** — for development or if you want to modify NeoSetzer. See Step 1 onwards.

### Using the portable zip

`setzer_<version>_windows_x64.zip` is a self-contained build (~128 MB, ~349 MB extracted) that bundles Python, GTK4 and every other runtime dependency. Nothing needs to be installed and nothing is written to the registry.

1. Download `setzer_<version>_windows_x64.zip` from the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) page.

2. Extract it **anywhere you like** — a USB stick, `D:\Apps\NeoSetzer`, your desktop. There is no fixed installation path.

   > Right-click → "Extract All…" in File Explorer works. So does PowerShell:
   >
   > ```powershell
   > Expand-Archive setzer_74_windows_x64.zip -DestinationPath D:\Apps\NeoSetzer
   > ```

3. Run **`ucrt64\bin\setzer.exe`** inside the extracted folder — double-click it in File Explorer, or call it from cmd / PowerShell. It starts without a console window and shows the NeoSetzer icon in the taskbar and in File Explorer.

   > **PowerShell note:** run it *without* quotes, or prefix it with the call operator (`& "…\setzer.exe"`). A bare quoted path is treated as a string and only echoed, not executed.

   > Need the console output for troubleshooting? Run `setzer.bat` in the same folder instead; it keeps a console and prints tracebacks.

4. To pin it to the taskbar or Start menu, create a shortcut to `setzer.exe` (right-click → "Send to" → "Desktop (create shortcut)").

To uninstall, just delete the folder. Your settings live in `%LOCALAPPDATA%\setzer` (i.e. `C:\Users\<you>\AppData\Local\setzer`) and are kept across versions — remove that folder too if you want a completely clean state.

> **Do I still need MSYS2?** No. Everything is bundled. Do **not** add the extracted `ucrt64\bin` to your system `PATH` — if you also have MSYS2 installed, the two GTK4 stacks can shadow each other and cause hard-to-diagnose DLL errors.
>
> **LaTeX is still a separate install.** The zip contains the editor, not a LaTeX distribution — see [Installing a LaTeX distribution](#installing-a-latex-distribution) below.

### Build from source (Windows)

To build from source on Windows, install [MSYS2](https://www.msys2.org/), then follow the dependency installation and build steps in [docs/packaging/windows.md](docs/packaging/windows.md).

## Installing a LaTeX distribution

NeoSetzer is an editor; it does not bundle a TeX engine. Install a distribution for your platform before building documents. The interpreter must be on `PATH` (a custom path can be set in Preferences → Build System).

- **Windows:** `winget install -e --id MiKTeX.MiKTeX`, or download the MiKTeX installer from <https://miktex.org/download>. MiKTeX can install missing packages on the fly.
- **macOS:** `brew install --cask mactex`, or download MacTeX from <https://tug.org/mactex/>. For a smaller download use `brew install --cask basictex` and add packages with `tlmgr` as needed.
- **Linux (Debian/Ubuntu):** `sudo apt install texlive-latex-base` (add `texlive-xetex` / `texlive-latex-extra` for XeLaTeX and extra packages). Fedora: `sudo dnf install texlive-scheme-medium`. Arch: `sudo pacman -S texlive-core`.
- **Flatpak:** install the TeX Live SDK extension with `flatpak install org.freedesktop.Sdk.Extension.texlive//26.08`, then restart NeoSetzer. Host-installed TeX is also detected.

## Building your documents from within the app

To specify a build command open the "Preferences" dialog and choose the command you want to use under "LaTeX Interpreter".

It is recommended to use the new fast compiler [PhiTeX](https://phitex.org/)—this application has been adapted for it.

### Typst documents

Typst support uses the official `typst` command-line compiler. Install it from
<https://github.com/typst/typst/releases> (or your distribution's package
manager) and make sure it is on `PATH`; a custom path can be set in
Preferences → Build system → Typst. Open or create a `.typ` file, then build it
with the same build button as LaTeX. The PDF is written next to the source file
(for export and printing), while the preview panel embeds Tinymist's own live
web preview in a WebKit view — clicking text in the preview jumps to the
corresponding line in the editor.

The preview and the optional language features (completion, hover,
go-to-definition and live diagnostics) are provided by the
[Tinymist](https://github.com/Myriad-Dreamin/tinymist) language server. Install
`tinymist`, keep it on `PATH` (or set its path in Preferences), and leave
“Use Tinymist language server” enabled. Without it, Typst documents still build
and the compile errors from the `typst` command are shown in the editor and
build log; the preview panel asks for Tinymist.

> **A note on scope.** Typst support here is a convenience on top of a LaTeX
> editor: compiling, language-server features and a preview panel. If Typst is
> your main writing workflow, use
> [Typesetter](https://flathub.org/apps/net.trowell.typesetter) instead — a
> dedicated Typst editor in Rust + GTK (source on
> [Codeberg](https://codeberg.org/haydn/typesetter)).

## Getting in touch

Development and discussion for this fork take place on GitHub at [https://github.com/Sam-Fic/NeoSetzer](https://github.com/Sam-Fic/NeoSetzer "project url").
For the original upstream project, see [https://github.com/cvfosammmm/setzer](https://github.com/cvfosammmm/setzer).

## Acknowledgements

NeoSetzer is a fork of [Setzer](https://github.com/cvfosammmm/Setzer) by Robert Griesel and contributors. The original project, its code contributors and its translators are credited in [AUTHORS.md](AUTHORS.md) and in the in-app About dialog.

NeoSetzer draws some inspiration from other LaTeX editors. For example the symbols in the sidebar are mostly the same as in LaTeXila, the autocomplete suggestions are mostly the same as in Texmaker. Syntax highlighting schemes are based on the Tango scheme in GtkSourceView and the Gnome Builder Scheme.

Third-party components included in the source tree or in the binary packages — GtkSourceView language specifications, the `typst.lang` file from Typesetter, the LaTeX2e unofficial reference manual, LaTeX command data derived from TeXstudio, the Adwaita icon theme and GNOME Icon Library, plus the bundled runtime libraries — are listed with their licenses in [NOTICE](NOTICE). The license notices inside those files take precedence.

Icons: [Icon Library](https://gitlab.gnome.org/World/design/icon-library)

UI Design Reference: [GNOME Text Editor](https://gitlab.gnome.org/GNOME/gnome-text-editor)

Reference Project for AI Annotations Feature: [Papilot](https://papilot.ai/)

Fast LaTeX Compiler: [PhiTeX](https://phitex.org/)

Typst Compiler: [Typst](https://typst.app/)

Typst language server: [Tinymist](https://github.com/Myriad-Dreamin/tinymist)

Real-time collaboration & WebUI: [TeXWerk](https://github.com/vsitzmann/texwerk) by Vincent Sitzmann (MIT), via the [NeoSetzer fork](https://github.com/Sam-Fic/texwerk). The WebSocket provider logic in `setzer/collab/texwerk_sidecar.mjs` is modeled on TeXWerk's provider, and the web editor/PDF comment infrastructure comes from TeXWerk; full MIT license text is in [NOTICE](NOTICE).

CRDT synchronization model: [Yjs](https://github.com/yjs/yjs) by Kevin Jahns and contributors (MIT), used inside TeXWerk for shared text, relative-position anchors, comments, chat, and AI annotation sync.

QR code encoding in the share dialog: [libqrencode](https://github.com/fukuchi/libqrencode) by Kentaro Fukuchi (LGPL-2.1-or-later), loaded dynamically from the system library.

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community expectations. Security issues should be reported privately as described in [SECURITY.md](SECURITY.md).

## License

NeoSetzer is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. See [COPYING](COPYING) for the full license text.

NeoSetzer is a modified version of Setzer. The fork was created in July 2026; the modifications are documented in [CHANGELOG.md](CHANGELOG.md) and the Git history. Third-party components and their licenses are listed in [NOTICE](NOTICE). Contributors are listed in [AUTHORS.md](AUTHORS.md).
