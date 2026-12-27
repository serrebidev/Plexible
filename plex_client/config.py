import base64
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Optional


def _windows_data(data: bytes, *, protect: bool) -> bytes:
    """Use Windows account protection without adding a runtime dependency."""
    import ctypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("ptr", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buffer))
    target = Blob()
    api = ctypes.windll.crypt32
    operation = api.CryptProtectData if protect else api.CryptUnprotectData
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.ptr, target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(target.ptr))


class ConfigStore:
    """Handles reading and writing lightweight configuration for the client."""

    CONFIG_FILENAME = "config.json"
    LEGACY_DIR = Path.home() / "AppData" / "Roaming" / "PlexWxClient"

    def __init__(self) -> None:
        self._config_dir = self._resolve_config_dir()
        self._config_path = self._config_dir / self.CONFIG_FILENAME
        self._data: Dict[str, Any] = {}
        self._loaded = False
        # Set when an existing file could not be read: saving would replace it with defaults.
        self._save_blocked = False
        # The store is written from background threads (auth, playback progress,
        # server connect) as well as the UI thread, so serialise the dict and the
        # shared temp file used by _save_to_disk.
        self._lock = threading.RLock()
        self._migrate_legacy_config()

    def _resolve_config_dir(self) -> Path:
        override = os.environ.get("PLEXIBLE_CONFIG_DIR")
        if override:
            # An explicit profile must not silently load another account's file.
            directory = Path(override).resolve()
            directory.mkdir(parents=True, exist_ok=True)
            return directory
        app_dirs = list(self._iter_candidate_dirs())
        writable = [folder for folder in app_dirs if self._is_writable(folder)]
        user_dir = self._user_dir()
        for folder in [*writable, user_dir]:
            if (folder / self.CONFIG_FILENAME).exists():
                return folder
        if writable:
            return writable[0]
        # An installed copy under Program Files or /opt sits in a folder the user
        # cannot write to, so settings then live in the user's own folder.
        if not self._is_writable(user_dir):
            return Path.cwd()
        for folder in app_dirs:
            # Settings from a run that could write there, for example as administrator.
            try:
                existing = (folder / self.CONFIG_FILENAME).read_bytes()
                (user_dir / self.CONFIG_FILENAME).write_bytes(existing)
                break
            except OSError:
                continue
        return user_dir

    @staticmethod
    def _user_dir() -> Path:
        home = Path.home()
        if sys.platform == "win32":
            return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "Plexible"
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Plexible"
        return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Plexible"

    @staticmethod
    def _is_writable(folder: Path) -> bool:
        """Try it: mkdir() succeeds on an existing folder that cannot be written to."""
        probe = folder / f".plexible-{uuid.uuid4().hex}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe.touch()
            probe.unlink()
        except OSError:
            return False
        return True

    def _iter_candidate_dirs(self) -> Iterable[Path]:
        script_path = self._script_directory()
        if script_path:
            yield script_path
        package_dir = Path(__file__).resolve().parent.parent
        yield package_dir

    def _script_directory(self) -> Optional[Path]:
        try:
            if getattr(sys, "frozen", False):  # support PyInstaller-style bundles
                return Path(sys.executable).resolve().parent
            if sys.argv:
                return Path(sys.argv[0]).resolve().parent
        except Exception:
            return None
        return None

    def _migrate_legacy_config(self) -> None:
        if os.environ.get("PLEXIBLE_CONFIG_DIR"):
            return
        legacy_path = self.LEGACY_DIR / self.CONFIG_FILENAME
        if not legacy_path.exists():
            return
        if self._config_path.exists():
            return
        try:
            legacy_data = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeError):
            return
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._config_path.write_text(json.dumps(legacy_data, indent=2), encoding="utf-8")

    @property
    def data(self) -> Dict[str, Any]:
        with self._lock:
            if not self._loaded:
                self._data = self._load_from_disk()
                self._loaded = True
            return self._data

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self.data[key] = value
            self._save_to_disk()

    def clear(self, key: str) -> None:
        with self._lock:
            if key in self.data:
                del self.data[key]
                self._save_to_disk()

    def _default_config(self) -> Dict[str, Any]:
        return {
            "client_id": uuid.uuid4().hex,
            "auth_token": None,
            "selected_server": None,
            "selected_server_name": None,
            "preferred_servers": [],
            "vlc_path": None,
            "pending_progress": {},
            "auto_check_updates": True,
        }

    def _load_from_disk(self) -> Dict[str, Any]:
        text = self._read_config_file()
        if text is None:
            return self._default_config()
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, UnicodeError):
            data = None
        if not isinstance(data, dict):
            # Damaged, or valid JSON that is not an object (e.g. "null"). The next
            # save replaces the file, so keep the damaged one next to it.
            try:
                self._config_path.replace(self._config_path.with_name(self.CONFIG_FILENAME + ".bad"))
            except OSError:
                self._save_blocked = True
            return self._default_config()
        if "client_id" not in data or not data["client_id"]:
            data["client_id"] = uuid.uuid4().hex
        return data

    def _read_config_file(self) -> Optional[str]:
        """Contents of config.json, or None when there is none or it stays unreadable."""
        for attempt in range(5):
            try:
                return self._config_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except UnicodeError:
                return ""
            except OSError as exc:
                # A virus scanner or a sync tool can hold the file for a moment.
                error = exc
                time.sleep(0.1 * (attempt + 1))
        print(f"[Config] Unable to read {self._config_path}: {error}. Changes will not be saved in this session.")
        self._save_blocked = True
        return None

    def _save_to_disk(self) -> None:
        with self._lock:
            if self._save_blocked:
                return
            tmp_path = self._config_path.with_suffix(".tmp")
            for attempt in range(5):
                try:
                    self._config_dir.mkdir(parents=True, exist_ok=True)
                    tmp_path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
                    tmp_path.replace(self._config_path)
                    return
                except OSError as exc:
                    error = exc
                    time.sleep(0.05 * (attempt + 1))
            # The value stays in memory and the next save writes it.
            print(f"[Config] Unable to save {self._config_path}: {error}")

    def description_cache(self, server, account):
        # Keep thousands of scan results out of every playback progress write.
        import hashlib
        profile = hashlib.sha256(f"{server}:{account}".encode()).hexdigest()
        return self._config_dir / f"audio-description-{profile}.json"

    def get_client_id(self) -> str:
        client_id = self.get("client_id")
        if not client_id:
            client_id = uuid.uuid4().hex
            self.set("client_id", client_id)
        return client_id

    def get_auth_token(self) -> Optional[str]:
        token = self.get("auth_token")
        if not isinstance(token, str) or not token:
            return None
        if not token.startswith("dpapi:"):
            return token
        if os.name != "nt":
            return None
        try:
            data = base64.b64decode(token[6:], validate=True)
            return _windows_data(data, protect=False).decode()
        except (OSError, ValueError):
            return None

    def set_auth_token(self, token: Optional[str]) -> None:
        if token:
            if os.name == "nt":
                data = _windows_data(token.encode(), protect=True)
                token = "dpapi:" + base64.b64encode(data).decode("ascii")
            self.set("auth_token", token)
        else:
            self.clear("auth_token")

    def get_selected_server(self) -> Optional[str]:
        return self.get("selected_server")

    def set_selected_server(self, identifier: Optional[str]) -> None:
        if identifier:
            self.set("selected_server", identifier)
        else:
            self.clear("selected_server")

    def get_selected_server_name(self) -> Optional[str]:
        name = self.get("selected_server_name")
        if isinstance(name, str) and name.strip():
            return name.strip()
        return None

    def set_selected_server_name(self, name: Optional[str]) -> None:
        if name and str(name).strip():
            self.set("selected_server_name", str(name).strip())
        else:
            self.clear("selected_server_name")

    def get_preferred_servers(self) -> list[str]:
        stored = self.get("preferred_servers", [])
        if not isinstance(stored, list):
            return []
        result: list[str] = []
        for entry in stored:
            if isinstance(entry, str):
                trimmed = entry.strip()
                if trimmed and trimmed not in result:
                    result.append(trimmed)
        return result

    def promote_preferred_server(self, primary: Optional[str], alias: Optional[str] = None) -> None:
        # Read-modify-write: hold the lock so a concurrent update is not lost.
        with self._lock:
            tokens = self.get_preferred_servers()
            ordered: list[str] = []

            def add_token(token: Optional[str]) -> None:
                if not isinstance(token, str):
                    return
                trimmed = token.strip()
                if trimmed and trimmed not in ordered:
                    ordered.append(trimmed)

            add_token(primary)
            add_token(alias)
            for existing in tokens:
                add_token(existing)
            self.set("preferred_servers", ordered)

    def get_vlc_path(self) -> Optional[str]:
        return self.get("vlc_path")

    def set_vlc_path(self, path: Optional[str]) -> None:
        if path:
            self.set("vlc_path", path)
        else:
            self.clear("vlc_path")

    def _pending_by_server(self) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """Positions the server has not confirmed yet: {server id: {rating key: entry}}.

        Rating keys repeat between servers, so an entry is only valid on its own.
        Versions up to 1.42.0 stored entries without a server; the inner check
        drops those, because nothing tells where they belong.
        """
        stored = self.get("pending_progress", {})
        if not isinstance(stored, dict):
            return {}
        return {
            str(server): {str(key): dict(entry) for key, entry in entries.items() if isinstance(entry, dict)}
            for server, entries in stored.items()
            if isinstance(entries, dict)
        }

    def get_pending_progress(self, server_id: str) -> Dict[str, Dict[str, Any]]:
        return self._pending_by_server().get(server_id, {})

    def get_auto_check_updates(self) -> bool:
        stored = self.get("auto_check_updates", True)
        return bool(stored)

    def set_auto_check_updates(self, enabled: bool) -> None:
        self.set("auto_check_updates", bool(enabled))

    def get_music_label_style(self) -> str:
        """Returns 'emoji', 'text', or 'none' for music tree label prefixes."""
        value = self.get("music_label_style", "none")
        if value in ("emoji", "text", "none"):
            return value
        return "none"

    def set_music_label_style(self, style: str) -> None:
        if style in ("emoji", "text", "none"):
            self.set("music_label_style", style)

    def get_ui_theme(self) -> str:
        """Returns 'light' or 'dark' for the UI colour theme."""
        value = self.get("ui_theme", "light")
        return "dark" if value == "dark" else "light"

    def set_ui_theme(self, theme: str) -> None:
        if theme in ("light", "dark"):
            self.set("ui_theme", theme)

    def get_language(self) -> str:
        """Returns 'auto' (follow the system) or a language code such as 'fr'."""
        value = self.get("language", "auto")
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
        return "auto"

    def set_language(self, language: str) -> None:
        if isinstance(language, str) and language.strip():
            self.set("language", language.strip().lower())

    def get_pending_entry(self, server_id: str, rating_key: str) -> Dict[str, Any]:
        return self.get_pending_progress(server_id).get(str(rating_key), {})

    def upsert_pending_progress(
        self, server_id: str, rating_key: str, position: int, duration: int, state: str = "playing"
    ) -> None:
        # Read-modify-write: hold the lock so a concurrent update is not lost.
        with self._lock:
            progress = self._pending_by_server()
            progress.setdefault(server_id, {})[str(rating_key)] = {
                "position": int(max(0, position)),
                "duration": int(max(0, duration)),
                "state": state,
            }
            self.set("pending_progress", progress)

    def remove_pending_progress(
        self, server_id: str, rating_key: str, *, expected: Optional[Dict[str, Any]] = None
    ) -> bool:
        with self._lock:
            progress = self._pending_by_server()
            entries = progress.get(server_id, {})
            key = str(rating_key)
            if key in entries and (expected is None or entries[key] == expected):
                del entries[key]
                self.set("pending_progress", progress)
                return True
            return False
