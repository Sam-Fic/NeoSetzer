# 应用图标：所有平台都安装，不能放进下面的 Linux 分支。
#
# Windows 便携包没有 .desktop，窗口 / 任务栏 / Alt-Tab 的图标完全由
# Gtk.Window 的 icon-name 从图标主题按标准 id 查找（见 setzer.in）。GTK 的
# Win32 后端拿的是图标主题解析出来的位图：只有 scalable SVG 时它只查到一张
# 48px 纹理，任务栏 16/32px 小图标靠 Windows 缩放，会明显发糊。因此这里同时
# 安装多尺寸 PNG（hicolor 的尺寸目录，GTK 内置 index.theme 兜底）。
#
# nightly 沿用 Linux 的做法：Devel 图标装成标准 id，desktop / metainfo /
# 窗口 icon-name 都不随构建类型变化。
app_icon = 'io.github.sam_fic.NeoSetzer.svg'
app_icon_png_dir = 'icons/hicolor'
if get_option('nightly')
  app_icon = 'io.github.sam_fic.NeoSetzer.Devel.svg'
  app_icon_png_dir = join_paths('icons', 'devel', 'hicolor')
endif
install_data(
  files(app_icon),
  rename: 'io.github.sam_fic.NeoSetzer.svg',
  install_dir: join_paths(datadir, 'icons', 'hicolor', 'scalable', 'apps'),
)
install_subdir(
  app_icon_png_dir,
  install_dir: join_paths(datadir, 'icons'),
)

# GNOME 桌面集成（.desktop / mime / metainfo / man）仅适用于 Linux。
# Windows 无这些概念，跳过安装以避免 meson 报错或产生无用文件。
if host_machine.system() != 'windows'

  # .desktop file（i18n.merge_file 走 msgfmt --desktop，把 po 里
  # Name/GenericName/Comment/Keywords/Actions 的翻译合并进安装产物）
  desktop_file = i18n.merge_file(
    input:  files('io.github.sam_fic.NeoSetzer.desktop'),
    output: 'io.github.sam_fic.NeoSetzer.desktop',
    type: 'desktop',
    po_dir: join_paths(meson.source_root(), 'po'),
    install: true,
    install_dir: join_paths(datadir, 'applications'),
  )

  # symbolic app icon
  install_data(
    files('resources/icons/hicolor/scalable/apps/io.github.sam_fic.NeoSetzer-symbolic.svg'),
    install_dir: join_paths(datadir, 'icons', 'hicolor', 'scalable', 'apps'),
  )

  # MIME type
  install_data(
    files('io.github.sam_fic.NeoSetzer.mime.xml'),
    install_dir: join_paths(datadir, 'mime', 'packages'),
  )

  # metainfo
  metainfo_file = i18n.merge_file(
    input:  files('io.github.sam_fic.NeoSetzer.metainfo.xml.in'),
    output: 'io.github.sam_fic.NeoSetzer.metainfo.xml',
    type: 'xml',
    po_dir: join_paths(meson.source_root(), 'po'),
    install: true,
    install_dir: join_paths(datadir, 'metainfo'),
  )

  # man page
  config_man = configuration_data()
  config_man.set('VERSION', meson.project_version())

  man_file = configure_file(
    input: files('setzer.1.in'),
    output: 'setzer.1',
    configuration: config_man,
  )

  install_man(
    man_file,
    install_dir: join_paths(mandir, 'man1'),
  )

endif
