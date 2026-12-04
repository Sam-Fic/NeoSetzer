i18n = import('i18n')

i18n.gettext(
  'setzer',
  install_dir: localedir,
  args: [
    '--msgid-bugs-address=https://github.com/Sam-Fic/NeoSetzer/issues',
    '--package-version=' + meson.project_version(),
    # 复数包装函数 _ngettext(singular, plural, n)（build_status_text 等处）：
    # xgettext 默认只识别直接的 ngettext 调用，包装名需显式声明参数位。
    '--keyword=_ngettext:1,2',
    # latexdb XML 必须用 update-pot.sh 单独提取；--its 会让同一次调用中的
    # Python 也按 XML 解析，不能直接加到这里。
  ],
)
