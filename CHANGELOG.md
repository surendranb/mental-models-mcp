# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/).

## [0.2.1] - 2026-12-27

### Fixed

- **Skills catalog latency**: registry skills are now fetched concurrently (8 workers) and the assembled catalog is cached for 5 minutes, so repeated `skills/list` and `skills/get` calls are instant. Local `skills/` remains the offline fallback.
- **Extension-first guidance**: server instructions and the `skills_list` / `skill_read` tool descriptions now direct clients that advertise `io.modelcontextprotocol/skills` to use the native extension (`skills/list`, `skill://<name>/SKILL.md`), with the tools as fallback only.
- **Single canonical skill loader**: consolidated on `skills/<name>/SKILL.md` with one GitHub-first loader; removed the duplicate flat markdown copies and the second extension loader so `setup` and `mental-models-coach` resolve consistently through both the extension and the legacy tools.

## [0.2.0] - 2026-12-25

### Added

- Skills over MCP extension (`io.modelcontextprotocol/skills`) serving the `setup` and `mental-models-coach` skills with digest and size metadata.
- Telemetry for extension support (`skills_ext_supported`) and extension calls (`skills_ext_called`).
- Fleet-standard CI (Python 3.11–3.13) and release workflow (PyPI, npm OIDC, official MCP registry).
