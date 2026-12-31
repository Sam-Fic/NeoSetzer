# Installing NeoSetzer

[简体中文](INSTALL.zh-CN.md)

Detailed installation instructions for all supported platforms. For features and project overview, see the [main README](../README.md).

> **Not on Flathub.** This fork is distributed from the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this repository only. The Flatpak build is a plain `.flatpak` file attached to those releases, not a Flathub listing.

> **Nightly builds (testing only).** Linux `.deb`/Flatpak, Windows x64 and macOS arm64 artifacts are rebuilt from `master` daily and attached to the [nightly pre-release](https://github.com/Sam-Fic/NeoSetzer/releases/tag/nightly). They can break at any time and are not the recommended installation source; the Windows and macOS packages are unsigned.

## Installation overview

1. **Debian/Ubuntu package** — Prebuilt `.deb` packages are published in the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this fork. Check there for the latest build. The package name is `neosetzer` (it replaces the upstream `setzer` package from the Debian repositories); the installed command stays `setzer`.
2. **Flatpak bundle** — `NeoSetzer-<version>-x86_64.flatpak` in the same Releases page. See [Running NeoSetzer on Flatpak](#running-neosetzer-on-flatpak); note that TeX Live is not bundled.
3. **Windows portable zip** — `setzer_<version>_windows_x64.zip` in the [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) of this fork. Extract anywhere and run `ucrt64\bin\setzer.exe`; no MSYS2 or installer needed. See [Using the portable zip](#using-the-portable-zip).
4. **macOS Apple Silicon application** — Download `setzer_<version>_macos_arm64.zip`, extract `NeoSetzer.app`, and see [macOS packaging notes](packaging/macos.md) for the current Gatekeeper and signing status.
5. **Build from source** — see [Debian/Ubuntu](#running-neosetzer-on-debianubuntu) or [Windows](#build-from-source-windows); works on any Linux distribution or Windows (via MSYS2) with the dependencies available.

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

   > Note: `gir1.2-xdp-1.0` (the libportal GIR) is only used for Linux/Flatpak detection. Windows does not use these apt package names; WebKit/VTE remain optional there and degrade according to whether their GI bindings are available.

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
- **Build from source** — for development or if you want to modify NeoSetzer. See [Build from source (Windows)](#build-from-source-windows).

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
> **LaTeX is still a separate install.** The zip contains the editor, not a LaTeX distribution — see [Installing a LaTeX distribution](#installing-a-latex-distribution).

### Build from source (Windows)

To build from source on Windows, install [MSYS2](https://www.msys2.org/), then follow the dependency installation and build steps in [docs/packaging/windows.md](packaging/windows.md).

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
"Use Tinymist language server" enabled. Without it, Typst documents still build
and the compile errors from the `typst` command are shown in the editor and
build log; the preview panel asks for Tinymist.

> **A note on scope.** Typst support here is a convenience on top of a LaTeX
> editor: compiling, language-server features and a preview panel. If Typst is
> your main writing workflow, use
> [Typesetter](https://flathub.org/apps/net.trowell.typesetter) instead — a
> dedicated Typst editor in Rust + GTK (source on
> [Codeberg](https://codeberg.org/haydn/typesetter)).

## Setting up real-time collaboration (TeXWerk)

NeoSetzer supports browser-based real-time co-editing, comments/chat, and shared PDF viewing through [TeXWerk](https://github.com/Sam-Fic/texwerk) (the NeoSetzer fork of [vsitzmann/texwerk](https://github.com/vsitzmann/texwerk)). **NeoSetzer never downloads or installs TeXWerk**: you clone and build the fork yourself, then point NeoSetzer at that checkout. Your project folder stays where it is — NeoSetzer launches the server on demand inside a bubblewrap sandbox that maps the original folder, and stops it when the session ends. Compilation stays on the host with local NeoSetzer / PhiTeX; browsers only collaborate.

Use the **NeoSetzer fork** (`Sam-Fic/texwerk`), not upstream TeXWerk: the fork adds `src/server/hostCompile.ts` and `--external-compile`, so the server never invokes `latexmk` itself and instead forwards compile requests to NeoSetzer. Without that file, NeoSetzer cannot run host-controlled compilation.

### Prerequisites

- **Node.js 22.18 or newer** and npm (`node --version`). NeoSetzer automatically searches `PATH`, the host `PATH` (for Flatpak), and common version managers (fnm, nvm, Volta); if none satisfies the version requirement, set a custom Node.js executable path in Preferences → Build System → TeXWerk Live Collaboration.
- **bubblewrap (`bwrap`) on Linux** — required to isolate the shared project directory. Install it with your package manager, e.g. `sudo apt install bubblewrap` (Debian/Ubuntu), `sudo dnf install bubblewrap` (Fedora), `sudo pacman -S bubblewrap` (Arch). Because the sandbox relies on `bwrap`, live collaboration is currently **Linux-only**: Windows and macOS builds report "Live collaboration is only available on Linux". On Windows, use **WSL2** instead — install and run the Linux build of NeoSetzer (along with Node.js, bubblewrap and the TeXWerk checkout built above) inside a WSL2 distribution, then follow this section to start sharing.
- **Optional:** [Tailscale](https://tailscale.com/) if you want to share over a Tailscale network instead of the LAN, and [PhiTeX](https://phitex.org/) as the host compiler.

### Build the TeXWerk checkout

Clone the fork into a permanent, user-owned directory (not `/tmp` or another location that gets cleaned up), install its npm dependencies and build the web client:

```bash
git clone https://github.com/Sam-Fic/texwerk
cd texwerk
npm install
npm run build
```

`npm run build` generates `dist/client/index.html`. Do **not** use `npm run serve`, and do not leave a permanent TeXWerk daemon running — NeoSetzer starts and stops the server per session. Verify the checkout contains all of:

- `package.json`
- `src/server/main.ts`
- `src/server/hostCompile.ts` (host-controlled compilation / PhiTeX mode)
- `dist/client/index.html` (built web UI)
- `node_modules/`

### Configure and share

1. Open **Preferences → Build System → TeXWerk Live Collaboration** and set **TeXWerk checkout folder** to the built checkout root (or paste its absolute path). The status indicator probes the folder and Node.js immediately and reports the exact missing piece if anything is wrong.
   - Alternatively, open **Share Project…** from the main menu (or enable **Show Share Button in Header Bar** first): the share dialog has the same folder field plus a **Get TeXWerk** link and a button to copy an installation prompt for your AI Agent.
2. Optionally set a **Collaboration display name**, the **Share link reachability** (`LAN (same network)`, `Tailscale network (LAN fallback)`, or `This computer only`), and the **Web Compile Requests** policy (`Auto: NeoSetzer Compiles`, `Ask Me Before Compiling`, or `Disabled: Host NeoSetzer Only`). The compiler is always NeoSetzer on this computer.
3. With a saved document open, choose **Share Project…** from the main menu and copy the share link / QR code. Open the link in a browser on a reachable device to co-edit. The server binds a single specific IPv4 address (never `0.0.0.0`) on a free port; if no LAN or Tailscale address is detected, the scope falls back to `127.0.0.1`.

### Troubleshooting

| Status message | Cause / fix |
|---|---|
| `Folder not found` / `This does not look like a TeXWerk checkout` | Point to the root of the cloned `Sam-Fic/texwerk` repository containing `package.json`. |
| `TeXWerk server entry (src/server/main.ts) is missing` | Wrong directory or incomplete checkout. |
| `TeXWerk web client is not built yet` | Run `npm run build` (not `npm run serve`) in the checkout. |
| `TeXWerk npm dependencies are not installed yet` | Run `npm install` in the checkout. |
| `bubblewrap (bwrap) is required` | Install `bubblewrap`; collaboration is Linux-only. |
| `Live collaboration is only available on Linux` | Windows / macOS are not supported; on Windows, run the Linux build of NeoSetzer inside WSL2. |
| `Node.js 22.18 or newer is required` / `Node.js >= 22.18 was not found` | Upgrade Node.js or configure a custom Node.js path in Preferences. |
| `Fork ready for PhiTeX host compilation` not shown | You are using upstream TeXWerk without `src/server/hostCompile.ts`; switch to the NeoSetzer fork to get host-controlled compilation. |
