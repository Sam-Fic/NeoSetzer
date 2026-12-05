# Security policy

## Supported versions

Security fixes are prepared for the latest release. Older releases are not
supported; please reproduce the issue on the latest version before reporting.

## Reporting a vulnerability

Please do **not** open a public issue for a security problem.

Use GitHub's private vulnerability reporting for this repository if it is
available (Security → Advisories → Report a vulnerability). If that is not
available, email the maintainer at <samfic@foxmail.com>, or open a minimal
public issue asking for a private channel, without including exploit details,
and wait for a reply.

Please include:

- the NeoSetzer version (`setzer --version`) and how it was installed
  (distribution package, Flatpak bundle, Windows portable zip, macOS app, or
  source);
- the operating system and desktop session;
- steps to reproduce, the observed impact, and any proof of concept;
- whether the issue also affects upstream Setzer.

The maintainer aims to acknowledge reports within seven days and will agree on
a disclosure timeline with the reporter.

## Scope

NeoSetzer is a desktop application that starts external programs (LaTeX
engines, `typst`, `tinymist`, Git, AI agent CLIs and the host shell on
Flatpak). Reports about those external tools should go to their own projects
unless NeoSetzer invokes them in an unsafe way.

The Windows portable build and the macOS application bundle ship third-party
runtime libraries; vulnerabilities in those libraries should also be reported
upstream, but we still want to know if NeoSetzer exposes them.