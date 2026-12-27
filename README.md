# Plexible

Plexible is a desktop Plex client built with wxPython and the latest [`python-plexapi`](https://github.com/pushingkarmaorg/python-plexapi) fork. It supports browser-based authentication, browsing any Plex library, and streaming video or audio through an embedded VLC.

[![Join SerrebiProjects on Telegram](https://img.shields.io/badge/Telegram-SerrebiProjects-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/SerrebiProjects)

**Questions, bugs, or release news?** Join the [SerrebiProjects Telegram group](https://t.me/SerrebiProjects), the fastest place to get help.

More serrebi projects: [projects.serrebiradio.com](https://projects.serrebiradio.com)

## Features
- Plex account sign-in using the official browser PIN flow.
- Automatic discovery of your Plex servers and libraries.
- Lazy-loaded navigation tree for large libraries (movies, shows, music, photos, and collections).
- Metadata viewer with quick playback controls.
- Embedded playback surface powered by LibVLC.
- The **Plex** menu includes live TV, favorites, program guides, reminders and free movies and shows. On-demand titles open in Plexible's embedded Plex player. On Windows this requires WebView2. Plex may ask you to sign in again in that view.
- Press **F1** for keyboard commands. **Shift+Enter** opens video options, **Ctrl+K** skips an intro or credits, and **Ctrl+D** opens a live channel's guide.
- Play an album or artist as a queue. **Ctrl+H** starts a shuffled queue, **Ctrl+R** changes repeat, **Ctrl+U** adds to the current queue and **Ctrl+Shift+U** adds to a saved playlist.
- See the [Plex feature comparison and keyboard test](docs/plex-comparison.md) for coverage and limitations.
- Global search across all Plex libraries with `Ctrl+F`, plus quick server switching from the File menu.
- Available in English and French (follows the system language, or pick one under **Help > Language**).

## Getting Started

1. Run the application:
   ```bash
   py -3.14 main.py
   ```
   Missing dependencies are installed automatically on first launch. The script invokes `python -m pip install -r requirements.txt` under the hood and may restart itself once installation completes.

   > **Note:** wxPython and the custom `python-plexapi` fork both require build tools on some systems. Refer to their documentation if installation fails.

2. (Optional) Install dependencies manually if you prefer to control the environment:
   ```bash
   python -m pip install -r requirements.txt
   ```

3. Use **File > Sign In...** to launch the Plex browser login. After approving the request your libraries appear on the left.
4. Control playback using the toolbar above the video surface or the **Player** menu (play/pause, stop, volume slider, mute, and player selection). Use **File > Global Search...** (`Ctrl+F`) to find content quickly, or **File > Change Server...** to switch Plex servers.

## Development Notes
- Configuration and the Plex authentication token are stored in `config.json` next to `main.py` (or next to `Plexible.exe`). If that folder is read-only, Plexible uses `%APPDATA%\Plexible` on Windows, `~/Library/Application Support/Plexible` on macOS and `$XDG_CONFIG_HOME/Plexible` (normally `~/.config/Plexible`) on Linux. `PLEXIBLE_CONFIG_DIR` overrides all of these.
- A damaged `config.json` is kept as `config.json.bad` and replaced with a fresh one.
- The client id persists between runs to avoid repeated approval prompts.
- New Windows sign-ins store the token using Windows account protection. Sign in again after moving a protected profile to a different computer or Windows user. Older plain-text tokens remain readable. The link-code sign-in option copies the short code to the clipboard.
- Playback uses the Plex stream URLs directly. Depending on codecs installed locally, videos may sometimes fall back to Plex's transcoding pipeline.

## Languages
Plexible follows the Windows display language by default. Use **Help > Language** to pick English or Français instead; Plexible offers to restart so the change applies right away. Setting the `PLEXIBLE_LANGUAGE` environment variable (`en`, `fr`) overrides both.

To add or fix a translation:
- User-facing text stays in English in the code, wrapped in `_()` from `plex_client/i18n.py`. Use named placeholders, never f-strings: `_("Connecting to {name}...", name=name)`. Use `ngettext()` for text that depends on a count and `N_()` for module-level constants.
- Translations live in `plex_client/locales/<code>.py` as a `MESSAGES` dict mapping the English text to the translation. A new language also needs an entry in `SUPPORTED_LANGUAGES`.
- `tests/test_i18n.py` fails if a wrapped string has no French translation, if placeholders differ, or if the catalog has unused entries.

## Troubleshooting
- If playback does not start, confirm that the stream URL opens in your default browser. Some file types may require additional codecs in Windows.
- LibVLC playback requires a local VLC installation that Python can discover. Install [VLC](https://www.videolan.org/vlc/) and, if needed, set `VLC_PATH` (for the desktop app) or `PYTHON_VLC_MODULE_PATH` to point at the VLC installation directory.
- If Plex cannot be reached at startup, you stay signed in and Plexible keeps trying. Press `F5` to try again at once.
- Signing out clears the cached token. If your token expires, simply sign out and sign back in.

### Building
To build a standalone executable (directory-based for better compatibility):

**Using the build script:**
```batch
build_exe.bat build
```

**Using PyInstaller directly:**
```bash
py -3.14 -m PyInstaller plexible.spec
```
The output will be in the `dist/Plexible` folder. Run `Plexible.exe` from that directory.

### Releases
The build script now supports automated releases and update metadata generation.

**Prerequisites**
- Python 3.14 installed. The batch script prefers `py -3.14`; set `PLEXIBLE_PYTHON` if you need to point at a specific Python 3.14 executable.
- Git and GitHub CLI (`gh`) installed and authenticated (`gh auth login`).
- Windows SDK signtool available (defaults to `C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\signtool.exe`).
- Code signing certificate installed and accessible by signtool.
- Optional: set `SIGNTOOL_PATH` to override the default signtool location.
- Optional: set `SIGN_CERT_THUMBPRINT` to force signtool to use a specific cert hash (self-signed is supported for testing/public builds).
- Optional: set `SIGN_CERT_STORE` (default `MY`) and `SIGN_CERT_MACHINE=1` for LocalMachine certs.
- Optional: set `PLEXIBLE_TRUSTED_SIGNING_THUMBPRINTS` (comma-separated) to allow additional update signatures during testing.

**Commands**
```batch
build_exe.bat release
```
Runs end-to-end: computes the next version, updates `plex_client/version.py`, builds via `plexible.spec`, signs `Plexible.exe`, zips the `dist\Plexible` folder, generates `Plexible-update.json`, commits the version bump, tags, pushes, and creates a GitHub release with the zip + manifest attached.

```batch
build_exe.bat build
```
Builds, signs, zips, and generates update metadata locally (no git tag or GitHub release).

```batch
build_exe.bat dry-run
```
Prints the actions without modifying git or creating releases.

```batch
build_exe.bat
```
Legacy behavior (clean + build only).

### Updater
Plexible checks GitHub Releases for the latest tag and reads `Plexible-update.json` from the release assets.
It compares versions semver-style, downloads the release zip, validates its SHA-256 hash, and verifies the Authenticode signature before installing.
Updates are applied by a helper script that waits for Plexible to exit, swaps files with a staged copy, keeps a backup for rollback, and restarts the app.
For self-signed certificates, the updater accepts the pinned signing thumbprint if the OS trust chain is not available.
The updater requires a pinned publisher and rejects invalid signatures. The manifest's `signing_thumbprint` is informational and cannot add a trusted publisher. For self-signed certificates reported as `UnknownError`, Windows must confirm that the error is an untrusted root, rather than a damaged or expired signature.

**Controls**
- **Help > Check for Updates...** triggers a manual check.
- **Help > Automatically Check for Updates** toggles the startup auto-check (default on).

### Test Plan (Manual)
1) Build an older version (or edit `plex_client/version.py` to `1.37.0`) and run the app from `dist\Plexible\Plexible.exe`.
2) Publish a release using `build_exe.bat release` (ensures a newer version exists on GitHub).
3) In the older build, open **Help > Check for Updates...**, accept the update prompt, and confirm Plexible restarts on the new version.
4) Validate that the update folder is created under `%LOCALAPPDATA%\Plexible\updates` and that the new exe is signed.

## License

This project is provided without an explicit license. Adapt it to your needs or reach out if you require formal licensing terms.

##Submit bugs in issues, or join my Telegram group!
(https://t.me/SerrebiProjects)

## Credits

See [CREDITS.md](CREDITS.md) for where the ideas behind this project came from, and the third-party projects it builds on.
