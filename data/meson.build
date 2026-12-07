# GNOME 桌面集成（.desktop / icon / mime / metainfo / man）仅适用于 Linux。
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

  # icon。nightly 只换源文件，安装名仍是标准 id：desktop / metainfo /
  # About 里的 Icon= 都按标准 id 查找，不需要跟着构建类型变化。
  app_icon = 'io.github.sam_fic.NeoSetzer.svg'
  if get_option('nightly')
    app_icon = 'io.github.sam_fic.NeoSetzer.Devel.svg'
  endif
  install_data(
    files(app_icon),
    rename: 'io.github.sam_fic.NeoSetzer.svg',
    install_dir: join_paths(datadir, 'icons', 'hicolor', 'scalable', 'apps'),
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
