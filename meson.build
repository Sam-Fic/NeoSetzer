project(
  'NeoSetzer',
  version: '92',
  license: 'GPL-3.0-or-later',
)

python = import('python').find_installation()
python_bin = python.full_path()

# configure folders
prefix = get_option('prefix')
bindir = get_option('bindir')
datadir = get_option('datadir')
pymdir = python.get_install_dir()
resourcesdir = join_paths(datadir, 'Setzer')
localedir = get_option('localedir')
mandir = get_option('mandir')

config = configuration_data()
config.set('setzer_version', meson.project_version())
localedir_path_full = join_paths(prefix, localedir)
config.set('localedir_path', localedir_path_full)
config.set('resources_path', join_paths(prefix, resourcesdir, 'resources'))
config.set('app_icons_path', join_paths(prefix, datadir, 'icons'))
config.set('python_path', python_bin)

config_dev = config
# 开发模式 locale 路径：直接用构建目录下的 po/（meson i18n.gettext 生成编译后
# mo 的位置：builddir/po/<lang>/LC_MESSAGES/setzer.mo），`ninja -C builddir`
# 后即可在开发入口生效，无需先 meson install。Windows 同样适用。
config_dev.set('localedir_path', join_paths(meson.current_build_dir(), 'po'))
config_dev.set('resources_path', join_paths(meson.source_root(), 'data', 'resources'))
# 开发模式的图标主题搜索路径指向源码里的 hicolor 布局（data/icons/hicolor），
# 与安装后 share/icons/hicolor 的结构一致；窗口图标按标准 id 查找才能命中，
# 否则开发运行时会退回启动器的图标（Windows 上是 python.exe 的图标）。
config_dev.set('app_icons_path', join_paths(meson.source_root(), 'data', 'icons'))

# install translations
subdir('po')

# install python sources
install_subdir(
  'setzer',
  install_dir: pymdir,
)

# 夜间构建的运行时开关：生成 setzer/_build_info.py，由 helpers/build_info.py
# 读取后决定是否给窗口挂 libadwaita 的 "devel" 样式类（标题栏斜纹）。
# 源码树与 scripts/dev 没有这个模块，按正式版处理。
build_info_config = configuration_data()
if get_option('nightly')
  build_info_config.set('nightly', 'True')
else
  build_info_config.set('nightly', 'False')
endif
configure_file(
  input: 'build_info.py.in',
  output: '_build_info.py',
  configuration: build_info_config,
  install: true,
  install_dir: join_paths(pymdir, 'setzer'),
)

# install resources
install_subdir(
  join_paths('data', 'resources'),
  install_dir: resourcesdir,
)

# 许可证与第三方声明：随所有平台的二进制包一起安装（.deb / Flatpak / Windows
# zip / macOS .app），确保分发二进制时附带 GPL 文本和修改声明。
install_data(
  files('COPYING', 'NOTICE'),
  install_dir: join_paths(datadir, 'doc', 'neosetzer'),
)

# Flatpak/Flathub 约定：应用许可证放在 share/licenses/<app-id>/。
install_data(
  files('COPYING', 'NOTICE'),
  install_dir: join_paths(datadir, 'licenses', 'io.github.sam_fic.NeoSetzer'),
)

# install program data
subdir('data')

# install binary
configure_file(
  input: 'setzer.in',
  output: 'setzer',
  configuration: config,
  install: true,
  install_dir: bindir,
  install_mode: 'rwxr-xr-x',
)

# Windows 上额外安装 .bat 启动器（Unix 的 setzer 脚本无扩展名，cmd/PowerShell 无法直接调用）
if host_machine.system() == 'windows'
  configure_file(
    input: 'setzer.bat.in',
    output: 'setzer.bat',
    configuration: config,
    install: true,
    install_dir: bindir,
  )
endif

# create devel binary
configure_file(
  input: 'setzer.in',
  output: 'setzer_dev.py',
  configuration: config_dev,
)

# run tests
subdir('tests')
