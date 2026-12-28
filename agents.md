# Agent Knowledge Base - Plexible

## Project Overview
Plexible is a lightweight, wxPython-based Plex client for Windows. It provides a native interface for browsing Plex libraries, managing watch queues (Continue Watching/Up Next), and playing media via LibVLC.

## Key Technical Insights

### Dependency Management
- **Core Dependencies**: `wxPython`, `plexapi` (custom fork), `python-vlc`, `requests`.
- **Bootstrap Mechanism**: `main.py` contains a `_evaluate_runtime_requirements` function that checks for missing modules at startup and attempts to auto-install them via `pip` if they are missing or broken.

### VLC Integration & Playback
- **LibVLC Bootstrapping**: `plex_client/ui/playback.py` looks for local VLC installations or downloads the current stable portable VLC from VideoLAN's update feed to `LOCALAPPDATA/Plexible/vlc`. `PLEXIBLE_VLC_VERSION` overrides discovery; 3.0.24 is the offline fallback. The download must match VideoLAN's published SHA-256 and is unpacked in a temporary folder, then renamed.
- **Playback Modes**: Primarily uses `libvlc` for integrated playback within the UI. It handles both HLS and Direct streams.
- **Fallback Sources**: LibVLC tries the candidate stream URLs in turn (direct, then fallback/HLS), also when one fails during playback. There is no pre-flight probing and no external player.

### Configuration & Persistence
- **ConfigStore**: Managed in `plex_client/config.py`. `PLEXIBLE_CONFIG_DIR` wins, then the project root or exe folder, then the per-user folder when that one is read-only.
- **Pending progress**: Unsent positions are stored per server (`{server_id: {rating_key: entry}}`), because rating keys repeat between servers. Send them only to the server they were recorded on.
- **GUI thread**: No Plex call may run on it: the screen reader goes silent. Use `MainFrame._play_in_background` for anything that ends in playback; `tests/test_main_window.py` fails on GUI-thread calls.
- **Authentication**: Uses a Plex PIN OAuth flow via `AuthManager` (`plex_client/auth.py`). Tokens are stored in `config.json`.

### Build System (PyInstaller)
- **Spec File**: `plexible.spec` is the source of truth for builds.
- **Distribution Mode**: Switched from `--onefile` to directory-based builds (`--onedir`) to resolve execution issues on some user systems.
- **Submodule Collection**: Use `collect_submodules` for `plexapi`, `plex_client`, `wx`, `requests`, `urllib3`, and `vlc`.
- **wxPython Issues**: Collecting all submodules for `wx` ensures UI stability but may trigger deprecation warnings (e.g., `wx.lib.pubsub`). These are expected and don't halt the build.
- **Hidden Imports**: Standard libraries like `concurrent.futures`, `urllib3`, and `ctypes`, plus `requests` dependencies (`certifi`, `idna`, `charset_normalizer`) should be explicitly listed to ensure they are available in the frozen bundle.

## Build & Release
- Recovery only: a local `build_exe.bat release` (see BUILD.md) does every platform. Windows builds locally; then `tools/release_other_platforms.py` dispatches `.github/workflows/macos-release.yml` (macOS on a GitHub runner), builds Linux over `ssh wsl-build` (local WSL Ubuntu, Docker) with `tools/build_linux_remote.sh` (throwaway ubuntu:24.04 container, launch check; `LINUX_BUILD_HOST` overrides), uploads it and waits for the macOS asset. If that half fails after publishing, rerun `python tools/release_other_platforms.py vX.Y.Z`. Never run it while cloud-release.yml runs.
- Publish every release with `.github/workflows/cloud-release.yml`, from any machine. It builds every platform on GitHub runners. Windows runs the same `build_exe.bat release`, signed from the `WINDOWS_CODESIGN_PFX`/`WINDOWS_CODESIGN_PASSWORD` secrets (thumbprint `FB99DDCECA07B170E0A950F0C780AD899D28D770`, pinned in `plex_client/updater.py`); the job fails unless `Plexible.exe` is signed by that cert. macOS (`Plexible-vX.Y.Z-macos.zip`) and Linux (`Plexible-vX.Y.Z-linux-x86_64.tar.gz`) then build the tag with `build.sh` and attach. Both need VLC installed by the user. `gh workflow run cloud-release.yml -f dry_run=true` builds all three as artifacts, publishes nothing; `-f dry_run=false` is real; `-f release_tag=vX.Y.Z` only builds macOS and Linux for an existing release and attaches them. Watch: `gh run watch <id> --exit-status`. Never run it while `build_exe.bat release` runs (both bump from the latest tag). It replaced the old `codex-release.yml`, which signed with a throwaway cert.
- `wx.Accessible` exists only on Windows; `content_panel.py` turns `SetAccessible`/`NamedAccessible` into no-ops elsewhere (GTK raised NotImplementedError at startup). Test Linux over `ssh wsl-build` (Debian 13, distro `python3-wxgtk4.0` in a `--system-site-packages` venv, `xvfb-run`).

## Instructions for Future Agents
- **Build Quality**: Always fix any warnings, bugs, or errors encountered during the build process when possible. Do not ignore or skip over them.
- **Testing**: When adding features, test within the frozen environment context (check `sys.frozen`) as path resolution for `config.json` and assets changes.
- **VLC Pathing**: If playback fails in a build, verify the `PYTHON_VLC_MODULE_PATH` environment variable which is set dynamically by the app.
- **PlexAPI**: Always ensure the `plexapi` fork from `pushingkarmaorg` is used, as it contains specific fixes or features relied upon by the service layer.

## Agent skills

### Issue tracker

Issues are tracked in this repo's GitHub Issues, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
