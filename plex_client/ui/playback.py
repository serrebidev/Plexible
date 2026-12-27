from __future__ import annotations

import ctypes
import hashlib
import importlib
import os
import re
import shutil
import zipfile
import struct
import sys
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Callable, Dict, List, Optional, Tuple

import requests
import wx

from .. import screen_reader
from ..config import ConfigStore
from ..i18n import _
from ..plex_service import PlayableMedia
from .content_panel import (
    DecorativePanel,
    NamedAccessible,
    TransparentContainer,
    name_control,
)
from ..version import APP_USER_AGENT

@dataclass
class QueueNodePayload:
    kind: str
    queue_index: Optional[int] = None


_LIBVLC_BOOTSTRAPPED = False
_PORTABLE_VLC_VERSION = "3.0.24"  # Current stable fallback when the update feed is offline.


def _portable_vlc_version(arch: str) -> str:
    override = os.environ.get("PLEXIBLE_VLC_VERSION")
    if override:
        if not re.fullmatch(r"\d+\.\d+\.\d+", override):
            raise ValueError("PLEXIBLE_VLC_VERSION must contain three numeric version components")
        return override
    try:
        response = requests.get(
            f"https://update.videolan.org/vlc/status-{'win-x64' if arch == 'win64' else 'win'}",
            timeout=5,
        )
        response.raise_for_status()
        version = response.text.splitlines()[0].strip()
        if re.fullmatch(r"\d+\.\d+\.\d+", version):
            return version
    except (requests.RequestException, IndexError):
        pass
    return _PORTABLE_VLC_VERSION


def _portable_vlc_base_dir() -> Path:
    if not sys.platform.startswith("win"):
        return Path()
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "Plexible" / "vlc"
    return Path.home() / ".plexible" / "vlc"


def _locate_extracted_libvlc(root: Path) -> Optional[Path]:
    """Folder of a complete VLC below ``root``; an unpack that was cut short has parts missing."""
    for candidate in root.rglob("libvlc.dll"):
        if (candidate.parent / "libvlccore.dll").exists() and (candidate.parent / "plugins").is_dir():
            return candidate.parent
    return None


def _version_key(name: str) -> Tuple[int, ...]:
    match = re.search(r"vlc-(\d+(?:\.\d+)*)", name)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def _find_portable_vlc(arch: str) -> Optional[Path]:
    """Newest portable VLC already downloaded for ``arch``. No network access."""
    if arch not in ("win32", "win64"):
        return None
    base_dir = _portable_vlc_base_dir()
    arch_dir = base_dir / arch if base_dir else None
    if not arch_dir or not arch_dir.is_dir():
        return None
    for folder in sorted(arch_dir.glob(f"vlc-*-{arch}"), key=lambda p: _version_key(p.name), reverse=True):
        lib_dir = _locate_extracted_libvlc(folder)
        if lib_dir:
            return lib_dir
    return None


def _ensure_portable_vlc(
    arch: str,
    progress: Optional[Callable[[int], None]] = None,
) -> Optional[Path]:
    """Return a portable VLC, downloading it (about 40 MB) if none is there yet.

    This blocks for as long as the download takes: call it from a worker
    thread. ``progress`` receives the percentage downloaded when the server
    gives a size.
    """
    if arch not in ("win32", "win64"):
        return None
    base_dir = _portable_vlc_base_dir()
    if not base_dir:
        return None
    existing = _find_portable_vlc(arch)
    if existing:
        return existing
    version = _portable_vlc_version(arch)
    target_dir = base_dir / arch / f"vlc-{version}-{arch}"
    archive_name = f"vlc-{version}-{arch}.zip"
    work_dir = target_dir.with_name(f"partial-{uuid.uuid4().hex}")
    tmp_zip = work_dir / "vlc.zip"
    try:
        print(f"[LibVLC] Downloading portable VLC ({arch})...")
        work_dir.mkdir(parents=True)
        # The archive comes from a mirror, the checksum from VideoLAN itself.
        with requests.get(
            f"https://download.videolan.org/pub/videolan/vlc/{version}/{arch}/{archive_name}.sha256", timeout=30
        ) as resp:
            resp.raise_for_status()
            expected_hash = resp.text.split()[0].lower()
        hasher = hashlib.sha256()
        with requests.get(
            f"https://get.videolan.org/vlc/{version}/{arch}/{archive_name}", stream=True, timeout=30
        ) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with tmp_zip.open("wb") as fp:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fp.write(chunk)
                    hasher.update(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(min(100, done * 100 // total))
        if hasher.hexdigest() != expected_hash:
            raise ValueError(f"{archive_name} does not match its published SHA-256")
        with zipfile.ZipFile(tmp_zip) as archive:
            archive.extractall(work_dir / "vlc")
        # Renamed only once complete, so a copy found later is never a partial one.
        shutil.rmtree(target_dir, ignore_errors=True)
        (work_dir / "vlc").rename(target_dir)
        return _locate_extracted_libvlc(target_dir)
    except Exception as exc:  # noqa: BLE001
        print(f"[LibVLC] Portable VLC download failed: {exc}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return None


def _windows_arch() -> str:
    return "win64" if struct.calcsize("P") == 8 else "win32"


def _ensure_dll_directory(path: Path) -> None:
    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(str(path))
        except (FileNotFoundError, OSError):
            pass


def _bootstrap_libvlc_environment() -> None:
    global _LIBVLC_BOOTSTRAPPED
    if _LIBVLC_BOOTSTRAPPED:
        return
    existing = os.environ.get("PYTHON_VLC_MODULE_PATH")
    if existing:
        _ensure_dll_directory(Path(existing))
    else:
        candidates: list[Path] = []
        env_vlc = os.environ.get("VLC_PATH")
        if env_vlc:
            p = Path(env_vlc)
            candidates.append(p if p.is_dir() else p.parent)
        if os.name == "nt":
            for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
                base = os.environ.get(env_var)
                if base:
                    candidates.append(Path(base) / "VideoLAN" / "VLC")
        selected_dir: Optional[Path] = None
        for candidate in candidates:
            candidate = candidate.resolve()
            if candidate.is_file():
                candidate = candidate.parent
            if candidate.is_dir() and (
                (candidate / "libvlc.dll").exists()
                or (candidate / "libvlccore.dll").exists()
            ):
                selected_dir = candidate
                break
        if selected_dir is None and os.name == "nt":
            # Only a copy downloaded earlier: this runs while the module is
            # imported, before any window exists, so it must not download
            # (about 40 MB) or even ask videolan.org for the latest version.
            selected_dir = _find_portable_vlc(_windows_arch())
        if selected_dir:
            os.environ.setdefault("PYTHON_VLC_MODULE_PATH", str(selected_dir))
            _ensure_dll_directory(selected_dir)
    _LIBVLC_BOOTSTRAPPED = True


requests.packages.urllib3.disable_warnings()
os.environ.setdefault("VLC_VERBOSE", "-1")

_bootstrap_libvlc_environment()
try:  # pragma: no cover - python-vlc is optional at import time
    import vlc  # type: ignore
except Exception:  # pragma: no cover - handled at runtime
    vlc = None


PlaybackState = dict[str, object]

SEEK_STEP_MS = 10000


def _without_token(url: Optional[str]) -> str:
    """The URL for the log: the token in it gives full access to the account."""
    return re.sub(r"(X-Plex-Token=)[^&]+", r"\1...", url or "")


class PlaybackPanel(TransparentContainer):
    """Playback surface using LibVLC with automatic native fallbacks."""

    def __init__(
        self,
        parent: wx.Window,
        config: ConfigStore,
        *,
        on_queue_activate: Optional[Callable[[int], None]] = None,
        on_skip: Optional[Callable[[int], None]] = None,
        on_user_stop: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.SetAccessible(NamedAccessible(_("Playback Panel"), "pane"))
        self._config = config
        self._current: Optional[PlayableMedia] = None
        self._direct_url: Optional[str] = None
        self._browser_url: Optional[str] = None
        self._mode: str = "stopped"
        self._is_paused: bool = False
        volume = config.get("volume", 80) if isinstance(config, ConfigStore) else 80
        self._volume = volume if type(volume) is int and 0 <= volume <= 100 else 80
        self._muted: bool = False
        self._state_listener: Optional[Callable[[PlaybackState], None]] = None
        self._timeline_callback: Optional[Callable[[PlayableMedia, str, int, int, bool], None]] = None
        self._timeline_timer: Optional[wx.CallLater] = None
        self._last_timeline_state: Optional[str] = None
        self._last_timeline_position: int = 0
        self._resume_offset: int = 0
        self._resume_applied: bool = False
        self._seek_slider_duration: int = 0
        self._updating_seek_slider: bool = False
        self._seek_dragging: bool = False
        self._fullscreen: bool = False
        self._fullscreen_frame: Optional[wx.Frame] = None
        self._fullscreen_video_panel: Optional[wx.Panel] = None
        self._pre_fullscreen_focus: Optional[wx.Window] = None
        self._active_video_window: wx.Window

        self._vlc_instance: Optional["vlc.Instance"] = None
        self._vlc_player: Optional["vlc.MediaPlayer"] = None
        self._vlc_check: Optional[wx.CallLater] = None
        self._vlc_notified_missing = False
        self._vlc_path_cache: Optional[str] = None
        self._libvlc_env_prepared = False
        self._libvlc_warning_shown = False
        self._vlc_download_thread: Optional[threading.Thread] = None
        self._vlc_download_media: Optional[PlayableMedia] = None
        self._vlc_download_spoken = 0
        self._libvlc_candidates: list[str] = []
        self._libvlc_candidate_index = 0
        self._libvlc_check_attempts = 0
        self._libvlc_max_start_checks = 4
        self._vlc_event_manager: Optional["vlc.EventManager"] = None
        self._queue_activate_callback = on_queue_activate
        self._skip_callback = on_skip
        self._user_stop_callback = on_user_stop

        self._header = wx.StaticText(self, label=_("Nothing is playing."))
        self._header.SetName(_("Playback Status"))
        header_font = self._header.GetFont()
        header_font.SetPointSize(header_font.GetPointSize() + 1)
        self._header.SetFont(header_font)

        header_row = wx.BoxSizer(wx.HORIZONTAL)
        header_row.Add(self._header, 1, wx.ALIGN_CENTER_VERTICAL)

        # Subtle separator line between header and controls (decorative, never focusable).
        # SetCanFocus(False) is a no-op on a plain wx.Panel under MSW, which is why
        # this used to appear in the Tab cycle as an unlabelled pane.
        self._header_sep = DecorativePanel(self, size=(-1, 1))
        self._header_sep.SetName(_("Playback Separator"))
        self._header_sep.SetBackgroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_3DLIGHT))

        # Transport controls + volume  (color-coded: green=play, amber=pause, red=stop)
        controls_bar = wx.BoxSizer(wx.HORIZONTAL)
        self._play_btn = wx.Button(self, wx.ID_APPLY, label=_("Play"))
        self._play_btn.SetName(_("Play"))
        self._play_btn.SetBackgroundColour(wx.Colour(46, 125, 50))
        self._play_btn.SetForegroundColour(wx.WHITE)
        self._pause_btn = wx.Button(self, wx.ID_ANY, label=_("Pause"))
        self._pause_btn.SetName(_("Pause"))
        self._pause_btn.SetBackgroundColour(wx.Colour(245, 127, 23))
        self._pause_btn.SetForegroundColour(wx.BLACK)
        self._stop_btn = wx.Button(self, wx.ID_STOP, label=_("Stop"))
        self._stop_btn.SetName(_("Stop"))
        self._stop_btn.SetBackgroundColour(wx.Colour(198, 40, 40))
        self._stop_btn.SetForegroundColour(wx.WHITE)
        self._prev_btn = wx.Button(self, wx.ID_ANY, label=_("⏮ Prev"))
        self._prev_btn.SetName(_("Previous track"))
        self._prev_btn.SetToolTip(_("Previous track"))
        self._next_btn = wx.Button(self, wx.ID_ANY, label=_("Next ⏭"))
        self._next_btn.SetName(_("Next track"))
        self._next_btn.SetToolTip(_("Next track"))
        self._mute_btn = wx.ToggleButton(self, wx.ID_ANY, label=_("Mute"))
        # Without this NVDA announces the wx default name ("check").
        self._mute_btn.SetName(_("Mute"))
        # Consistent minimum widths for transport buttons
        for btn in (self._play_btn, self._pause_btn, self._stop_btn):
            btn.SetMinSize((90, -1))
        self._play_btn.Bind(wx.EVT_BUTTON, self._on_play_clicked)
        self._play_btn.Bind(wx.EVT_CHAR_HOOK, self._handle_play_char)
        self._pause_btn.Bind(wx.EVT_BUTTON, self._on_pause_clicked)
        self._pause_btn.Bind(wx.EVT_CHAR_HOOK, self._handle_pause_char)
        self._stop_btn.Bind(wx.EVT_BUTTON, self._on_stop_clicked)
        self._stop_btn.Bind(wx.EVT_CHAR_HOOK, self._handle_stop_char)
        self._prev_btn.Bind(wx.EVT_BUTTON, self._on_prev_clicked)
        self._next_btn.Bind(wx.EVT_BUTTON, self._on_next_clicked)
        self._mute_btn.Bind(wx.EVT_TOGGLEBUTTON, self._on_mute_toggled)
        self._mute_btn.Bind(wx.EVT_CHAR_HOOK, self._handle_mute_char)
        controls_bar.Add(self._play_btn, 0, wx.RIGHT, 4)
        controls_bar.Add(self._pause_btn, 0, wx.RIGHT, 4)
        controls_bar.Add(self._stop_btn, 0, wx.RIGHT, 4)
        controls_bar.Add(self._prev_btn, 0, wx.RIGHT, 4)
        controls_bar.Add(self._next_btn, 0, wx.RIGHT, 12)
        controls_bar.Add(self._mute_btn, 0, wx.RIGHT, 6)
        vol_label = wx.StaticText(self, label=_("Volume:"))
        vol_label.SetName(_("Volume Label"))
        controls_bar.Add(vol_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self._volume_slider = wx.Slider(self, value=self._volume, minValue=0, maxValue=100, size=(160, -1))
        # Native trackbars ignore SetName for MSAA, so name them properly.
        self._volume_accessible = name_control(self._volume_slider, _("Volume"), "slider")
        self._volume_slider.SetToolTip(_("Volume level"))
        self._volume_slider.Bind(wx.EVT_SLIDER, self._on_volume_slider)
        controls_bar.Add(self._volume_slider, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        self._volume_label = wx.StaticText(self, label="")
        self._volume_label.SetName(_("Volume Level"))
        controls_bar.Add(self._volume_label, 0, wx.ALIGN_CENTER_VERTICAL)
        self._fullscreen_btn = wx.ToggleButton(self, wx.ID_ANY, label=_("Fullscreen"))
        self._fullscreen_btn.SetName(_("Toggle Fullscreen"))
        self._fullscreen_btn.Enable(False)
        self._fullscreen_btn.Bind(wx.EVT_TOGGLEBUTTON, self._on_fullscreen_toggled)
        self._fullscreen_btn.Bind(wx.EVT_CHAR_HOOK, self._handle_fullscreen_char)
        controls_bar.Add(self._fullscreen_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        controls_bar.AddStretchSpacer()

        self._seek_slider = wx.Slider(self, value=0, minValue=0, maxValue=1, style=wx.SL_HORIZONTAL)
        self._seek_accessible = name_control(self._seek_slider, _("Seek"), "slider")
        self._seek_slider.SetToolTip(_("Playback position"))
        seek_label = wx.StaticText(self, label=_("Seek:"))
        seek_label.SetName(_("Seek Label"))
        self._seek_slider.Disable()
        self._seek_slider.Bind(wx.EVT_SCROLL_THUMBTRACK, self._on_seek_slider_track)
        self._seek_slider.Bind(wx.EVT_SCROLL_THUMBRELEASE, self._on_seek_slider_release)
        self._seek_slider.Bind(wx.EVT_SCROLL_CHANGED, self._on_seek_slider_changed)
        self._seek_slider.Bind(wx.EVT_CHAR_HOOK, self._handle_panel_char)

        # The video surface is a bare render target for libvlc — there is nothing
        # to operate there with a keyboard, so it stays out of the Tab cycle.
        # Fullscreen, seek and the transport buttons are the real controls.
        self._video_panel = DecorativePanel(self)
        self._video_panel.SetAccessible(NamedAccessible(_("Video Surface"), "pane"))
        self._video_panel.SetBackgroundColour(wx.BLACK)
        self._active_video_window = self._video_panel

        self._queue_panel = TransparentContainer(self)
        self._queue_panel.SetAccessible(NamedAccessible(_("Queue Panel"), "pane"))
        queue_box_widget = wx.StaticBox(self._queue_panel, label=_("Current Queue"))
        queue_box = wx.StaticBoxSizer(queue_box_widget, wx.VERTICAL)
        self._queue_tree = wx.TreeCtrl(
            queue_box_widget,
            style=wx.TR_HAS_BUTTONS | wx.TR_HIDE_ROOT | wx.TR_SINGLE,
        )
        self._queue_accessible = name_control(self._queue_tree, _("Current Queue"), "tree")
        self._queue_tree.SetMinSize((0, 150))
        self._queue_root = self._queue_tree.AddRoot("Queue Root")
        self._queue_tree.Bind(wx.EVT_TREE_ITEM_ACTIVATED, self._on_queue_item_activated)
        self._queue_tree.Bind(wx.EVT_TREE_SEL_CHANGED, self._on_queue_item_selected)
        self._queue_tree.Bind(wx.EVT_CHAR_HOOK, self._handle_queue_char)
        queue_box.Add(self._queue_tree, 1, wx.EXPAND)
        self._queue_panel.SetSizer(queue_box)
        self._queue_panel.Hide()
        self._queue_items: list[object] = []
        self._queue_index_map: Dict[int, wx.TreeItemId] = {}
        self._queue_selected_index = -1
        self._queue_last_focus_index = 0
        self._queue_suppress_events = False

        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(header_row, 0, wx.ALL | wx.EXPAND, 6)
        layout.Add(self._header_sep, 0, wx.LEFT | wx.RIGHT | wx.EXPAND, 6)
        layout.Add(controls_bar, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 6)
        seek_row = wx.BoxSizer(wx.HORIZONTAL)
        seek_row.Add(seek_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        seek_row.Add(self._seek_slider, 1, wx.ALIGN_CENTER_VERTICAL)
        layout.Add(seek_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 6)
        layout.Add(self._video_panel, 1, wx.EXPAND | wx.ALL, 6)
        layout.Add(self._queue_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        self.SetSizer(layout)

        self.Bind(wx.EVT_CHAR_HOOK, self._handle_panel_char)
        self._video_panel.Bind(wx.EVT_CHAR_HOOK, self._handle_panel_char)

        self._update_controls_enabled()
        self._update_volume_controls()
        self._reset_seek_slider()
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self._notify_state()

    # ------------------------------------------------------------------ Public API

    def transport_controls(self) -> list[wx.Window]:
        """Controls in the order they should be reached with Tab."""
        return [
            self._play_btn,
            self._pause_btn,
            self._stop_btn,
            self._prev_btn,
            self._next_btn,
            self._mute_btn,
            self._volume_slider,
            self._fullscreen_btn,
            self._seek_slider,
            self._queue_tree,
        ]

    def set_state_listener(self, listener: Optional[Callable[[PlaybackState], None]]) -> None:
        self._state_listener = listener
        self._notify_state()

    def get_state(self) -> PlaybackState:
        return {
            "mode": self._mode,
            "has_media": self._current is not None,
            "can_play": self._can_control_transport() and self._is_paused,
            "can_pause": self._can_control_transport() and not self._is_paused,
            "can_stop": self._mode != "stopped" or self._current is not None,
            "can_volume": self._volume_control_available(),
            "can_seek": self._can_control_transport(),
            "muted": self._muted,
            "volume": self._volume,
            "fullscreen": self._fullscreen,
        }

    @staticmethod
    def _start_offset(media: PlayableMedia) -> int:
        """Where this play starts, in milliseconds.

        A music track always starts from the beginning. Its PlayableMedia is
        often reused (the selected item keeps one), and the timeline updates
        write the last position into it, so Stop then Play resumed like a pause.
        Clearing it here also stops the first timeline update from reporting
        that stale position. Movies and episodes still resume.
        """
        if str(getattr(media, "media_type", "") or "").lower() == "track":
            media.resume_offset = 0
            return 0
        return max(0, int(getattr(media, "resume_offset", 0) or 0))

    def play(self, media: PlayableMedia) -> str:
        """Play the provided media using LibVLC with automatic fallbacks."""
        if self._current:
            snapshot_pos = self._current_position()
            snapshot_dur = self._current_duration()
            if snapshot_dur > 0:
                self._notify_timeline_state("stopped", snapshot_pos, snapshot_dur, sync=True)
        self._halt_current_playback()

        self._current = media
        self._last_marker = None
        self._audio_applied = False
        self._direct_url = media.stream_url
        self._browser_url = media.browser_url or media.stream_url
        self._is_paused = False
        self._resume_offset = self._start_offset(media)
        self._resume_applied = self._resume_offset == 0

        print(
            "[Playback] Requested stream -> "
            f"direct={_without_token(self._direct_url)} fallback={_without_token(self._browser_url)}"
        )

        if self._vlc_download_needed():
            self._current = None
            self._direct_url = None
            self._browser_url = None
            self._start_vlc_download(media)
            return "downloading"

        already_warned = self._libvlc_warning_shown
        if self._ensure_libvlc():
            self._libvlc_reset_candidates()
            if self._start_next_source():
                return "libvlc"
        # _ensure_libvlc() explains a missing or wrong VLC in its own message.
        self._fail_playback(show_message=already_warned or not self._libvlc_warning_shown)
        return "none"

    def set_queue_items(
        self,
        items: list[object],
        current_index: int = 0,
        *,
        focus: bool = False,
    ) -> None:
        """Populate the queue tree with grouped entries."""
        self._queue_items = list(items)
        self._queue_index_map.clear()
        if not self._queue_items:
            self.clear_queue()
            return

        self._queue_suppress_events = True
        self._queue_tree.Freeze()
        try:
            self._queue_tree.DeleteChildren(self._queue_root)
            parent_cache: Dict[Tuple[str, ...], wx.TreeItemId] = {}
            for idx, plex_item in enumerate(self._queue_items):
                path = self._queue_path_for_item(plex_item, idx)
                if not path:
                    path = [_("{number:02d}. Item", number=idx + 1)]
                parent = self._queue_root
                prefix: list[str] = []
                for depth, segment in enumerate(path):
                    prefix.append(segment)
                    key = tuple(prefix)
                    node = parent_cache.get(key)
                    is_leaf = depth == len(path) - 1
                    if node is None:
                        payload = QueueNodePayload("item" if is_leaf else "group", idx if is_leaf else None)
                        node = self._queue_tree.AppendItem(parent, segment, data=payload)
                        parent_cache[key] = node
                        if not is_leaf:
                            self._queue_tree.SetItemBold(node, True)
                    elif is_leaf:
                        payload = self._queue_payload(node)
                        if payload:
                            payload.queue_index = idx
                    parent = node
                leaf_key = tuple(path)
                leaf = parent_cache.get(leaf_key)
                if leaf:
                    self._queue_index_map[idx] = leaf
        finally:
            self._queue_tree.Thaw()
            self._queue_suppress_events = False

        if not self._queue_panel.IsShown():
            self._queue_panel.Show()
            sizer = self.GetSizer()
            if sizer:
                sizer.Layout()

        highlight = current_index if 0 <= current_index < len(self._queue_items) else -1
        if (
            not focus
            and 0 <= self._queue_selected_index < len(self._queue_items)
        ):
            highlight = self._queue_selected_index
        elif not focus and self._queue_last_focus_index >= 0:
            highlight = min(self._queue_last_focus_index, len(self._queue_items) - 1)
        if highlight < 0:
            highlight = 0

        if focus:
            self.focus_queue(highlight)
        else:
            self._highlight_queue_index(highlight)

    def clear_queue(self) -> None:
        """Hide and clear the queue tree."""
        self._queue_items.clear()
        self._queue_index_map.clear()
        if hasattr(self, "_queue_tree"):
            self._queue_tree.DeleteChildren(self._queue_root)
        self._queue_selected_index = -1
        self._queue_last_focus_index = 0
        if self._queue_panel.IsShown():
            self._queue_panel.Hide()
            sizer = self.GetSizer()
            if sizer:
                sizer.Layout()

    def highlight_queue_index(self, index: int) -> None:
        """Update the selected item without rebuilding the tree."""
        if not self._queue_items or not self._queue_panel.IsShown():
            return
        self._highlight_queue_index(index)

    def focus_queue(self, index: Optional[int] = None) -> bool:
        """Move focus to the queue tree for keyboard navigation."""
        if not self._queue_items or not self._queue_panel.IsShown():
            return False
        target = index if index is not None else self._queue_selected_index
        if target is None or target < 0 or target >= len(self._queue_items):
            fallback = self._queue_last_focus_index
            if 0 <= fallback < len(self._queue_items):
                target = fallback
            else:
                target = 0
        if self._highlight_queue_index(target):
            self._queue_tree.SetFocus()
            return True
        return False

    def _on_queue_item_activated(self, event: wx.TreeEvent) -> None:
        item = event.GetItem()
        payload = self._queue_payload(item)
        if payload and payload.queue_index is not None and self._queue_activate_callback:
            self._queue_activate_callback(payload.queue_index)
            return
        event.Skip()

    def _handle_queue_char(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            item = self._queue_tree.GetSelection()
            payload = self._queue_payload(item)
            if payload and payload.queue_index is not None and self._queue_activate_callback:
                self._queue_activate_callback(payload.queue_index)
                return
        event.Skip()

    def _on_queue_item_selected(self, event: wx.TreeEvent) -> None:
        if self._queue_suppress_events:
            event.Skip()
            return
        item = event.GetItem()
        payload = self._queue_payload(item)
        if payload and payload.queue_index is not None:
            self._queue_selected_index = payload.queue_index
            self._queue_last_focus_index = payload.queue_index
        else:
            self._queue_selected_index = -1
        event.Skip()

    def _highlight_queue_index(self, index: int) -> bool:
        if not self._queue_items or not self._queue_panel.IsShown():
            return False
        item = self._queue_index_map.get(index)
        if not item or not item.IsOk():
            return False
        self._queue_suppress_events = True
        try:
            self._queue_tree.UnselectAll()
            self._expand_to_item(item)
            self._queue_tree.SelectItem(item)
            self._queue_tree.EnsureVisible(item)
        finally:
            self._queue_suppress_events = False
        self._queue_selected_index = index
        self._queue_last_focus_index = index
        return True

    def _queue_payload(self, item: wx.TreeItemId) -> Optional[QueueNodePayload]:
        if not item or not item.IsOk():
            return None
        data = self._queue_tree.GetItemData(item)
        return data if isinstance(data, QueueNodePayload) else None

    def _expand_to_item(self, item: wx.TreeItemId) -> None:
        parent = self._queue_tree.GetItemParent(item)
        while parent and parent.IsOk() and parent != self._queue_root:
            self._queue_tree.Expand(parent)
            parent = self._queue_tree.GetItemParent(parent)

    def _queue_path_for_item(self, plex_item: object, queue_index: int) -> List[str]:
        media_type = self._coerce_label(getattr(plex_item, "type", "")).lower()
        title = self._coerce_label(getattr(plex_item, "title", "")) or _("Item {number}", number=queue_index + 1)
        path: List[str] = []
        if media_type == "episode":
            show = self._coerce_label(getattr(plex_item, "grandparentTitle", ""))
            if show:
                path.append(show)
            season_value = getattr(plex_item, "parentIndex", None)
            if season_value not in (None, "", "-1"):
                path.append(_("Season {number}", number=self._format_number_label("", season_value)))
            episode_value = getattr(plex_item, "index", None)
            code_parts: List[str] = []
            if season_value not in (None, "", "-1"):
                code_parts.append(self._format_number_label("S", season_value, width=2))
            if episode_value not in (None, "", "-1"):
                code_parts.append(self._format_number_label("E", episode_value, width=2))
            leaf = f"{queue_index + 1:02d}. "
            if code_parts:
                leaf += f"{''.join(code_parts)} - "
            leaf += title
            return path + [leaf]
        if media_type == "track":
            artist = (
                self._coerce_label(getattr(plex_item, "grandparentTitle", ""))
                or self._coerce_label(getattr(plex_item, "parentTitle", ""))
            )
            album = self._coerce_label(getattr(plex_item, "parentTitle", ""))
            if artist:
                path.append(artist)
            if album and album != artist:
                path.append(album)
            path.append(f"{queue_index + 1:02d}. {title}")
            return path
        if media_type == "movie":
            year = getattr(plex_item, "year", None)
            if year not in (None, "", "-1"):
                try:
                    year_text = f"{int(year)}"
                except Exception:
                    year_text = self._coerce_label(year)
                leaf = f"{queue_index + 1:02d}. {title} ({year_text})"
            else:
                leaf = f"{queue_index + 1:02d}. {title}"
            return [leaf]
        if media_type == "clip":
            series = (
                self._coerce_label(getattr(plex_item, "grandparentTitle", ""))
                or self._coerce_label(getattr(plex_item, "parentTitle", ""))
            )
            if series:
                path.append(series)
            path.append(f"{queue_index + 1:02d}. {title}")
            return path
        container = (
            self._coerce_label(getattr(plex_item, "grandparentTitle", ""))
            or self._coerce_label(getattr(plex_item, "parentTitle", ""))
        )
        if container:
            path.append(container)
        path.append(f"{queue_index + 1:02d}. {title}")
        return path

    def _coerce_label(self, value: object) -> str:
        if value is None:
            return ""
        return str(value)

    def _format_number_label(self, prefix: str, value: object, width: Optional[int] = None) -> str:
        try:
            number = int(value)
            if width is not None and number >= 0:
                return f"{prefix}{number:0{width}d}"
            return f"{prefix}{number}"
        except Exception:
            return f"{prefix}{value}"

    def stop(self) -> None:
        # A stop also cancels an item still waiting for the first-run VLC
        # download; otherwise it starts playing once the download finishes.
        self._vlc_download_media = None
        if self._mode == "stopped" and not self._current:
            return
        final_position = self._current_position()
        duration = self._current_duration()
        self._notify_timeline_state("stopped", final_position, duration, sync=True)
        self._finish_stop()

    def _finish_if_current(self, player, ended):
        if self._vlc_player is player and not self._is_destroying():
            self._finish_stop(ended)

    def _finish_stop(self, ended=False) -> None:
        # Announce before clearing _current so we can mention the title
        if self._current and not ended:
            self._announce_accessible(_("Stopped: {title}", title=self._current.title))
        self._halt_current_playback()
        self._current = None
        self._direct_url = None
        self._browser_url = None
        self._is_paused = False
        self._resume_offset = 0
        self._resume_applied = False
        self._pre_fullscreen_focus = None
        self._header.SetLabel(_("Nothing is playing."))
        self._set_mode("stopped")

    def resume(self) -> bool:
        if not self._current or not self._can_control_transport():
            return False
        if self._mode == "libvlc" and self._vlc_player:
            self._vlc_player.set_pause(False)
            self._is_paused = False
            self._header.SetLabel(_("Playing (LibVLC): {title}", title=self._current.title))
            self._start_timeline_poll()
            try:
                position = int(self._vlc_player.get_time())
            except Exception:
                position = 0
            self._notify_timeline_state("playing", position, self._current_duration())
            self._announce_accessible(_("Resumed"))
        else:
            return False
        self._notify_state()
        return True

    def pause(self) -> bool:
        if not self._current or not self._can_control_transport():
            return False
        if self._mode == "libvlc" and self._vlc_player:
            self._vlc_player.set_pause(True)
            self._is_paused = True
            self._header.SetLabel(_("Paused (LibVLC): {title}", title=self._current.title))
            try:
                position = int(self._vlc_player.get_time())
            except Exception:
                position = 0
            self._cancel_timeline_poll()
            self._notify_timeline_state("paused", position, self._current_duration())
            self._announce_accessible(_("Paused"))
        else:
            return False
        self._notify_state()
        return True

    def stop_playback(self) -> bool:
        """Stop because the user asked; stop() alone is also the end of an item."""
        # During the first-run VLC download nothing is playing yet, so stop()
        # is never reached; cancel the waiting item here instead.
        pending_download = self._vlc_download_media is not None
        self._vlc_download_media = None
        active = bool(self._current or self._mode != "stopped")
        if active:
            self.stop()
        elif pending_download:
            self._header.SetLabel(_("Nothing is playing."))
        if self._user_stop_callback:
            self._user_stop_callback()
        return active

    def toggle_mute(self) -> bool:
        self._muted = not self._muted
        applied = False
        if self._mode == "libvlc" and self._vlc_player:
            self._vlc_player.audio_set_mute(self._muted)
            applied = True
        self._update_volume_controls()
        self._notify_state()
        return applied

    def is_fullscreen(self) -> bool:
        return self._fullscreen

    def set_fullscreen(self, desired: bool) -> bool:
        if desired:
            return self._enter_fullscreen()
        return self._exit_fullscreen()

    def adjust_volume(self, delta: int) -> bool:
        return self.set_volume(self._volume + delta)

    def set_volume(self, value: int, update_slider: bool = True) -> bool:
        value = max(0, min(100, value))
        if self._volume != value and isinstance(self._config, ConfigStore):
            self._config.set("volume", value)
        self._volume = value
        if value > 0 and self._muted:
            self._muted = False
        applied = False
        if self._mode == "libvlc" and self._vlc_player:
            self._vlc_player.audio_set_volume(value)
            self._vlc_player.audio_set_mute(self._muted)
            applied = True
        if update_slider:
            self._volume_slider.SetValue(self._volume)
        self._update_volume_controls()
        self._notify_state()
        return applied

    def seek_by(self, delta_ms: int) -> bool:
        if self._mode != "libvlc" or not self._vlc_player or not self._current:
            return False
        current = self._current_position()
        return self.seek_to(current + delta_ms)

    def seek_to(self, position: int) -> bool:
        if self._mode != "libvlc" or not self._vlc_player or not self._current:
            return False
        duration = self._current_duration()
        target = max(0, int(position))
        if duration:
            target = min(target, duration)
        try:
            self._vlc_player.set_time(target)
        except Exception as exc:
            print(f"[LibVLC] seek_to failed: {exc}")
            return False
        self._resume_offset = target
        self._resume_applied = True
        self.force_timeline_snapshot(sync=True, position=target)
        return True

    # ----------------------------------------------------------------- Event handlers

    def _handle_play_char(self, event: wx.KeyEvent) -> None:
        self._handle_button_char(event, self._on_play_clicked, self._play_btn)

    def _handle_pause_char(self, event: wx.KeyEvent) -> None:
        self._handle_button_char(event, self._on_pause_clicked, self._pause_btn)

    def _handle_stop_char(self, event: wx.KeyEvent) -> None:
        self._handle_button_char(event, self._on_stop_clicked, self._stop_btn)

    def _handle_mute_char(self, event: wx.KeyEvent) -> None:
        self._handle_toggle_char(event, self._mute_btn, self._on_mute_toggled)

    def _handle_fullscreen_char(self, event: wx.KeyEvent) -> None:
        self._handle_toggle_char(event, self._fullscreen_btn, self._on_fullscreen_toggled)

    def _on_seek_slider_track(self, event: wx.ScrollEvent) -> None:
        if self._seek_slider.IsEnabled():
            self._seek_dragging = True
        event.Skip()

    def _on_seek_slider_release(self, event: wx.ScrollEvent) -> None:
        self._seek_dragging = False
        self._apply_seek_from_slider()
        event.Skip()

    def _on_seek_slider_changed(self, event: wx.ScrollEvent) -> None:
        if self._seek_dragging:
            event.Skip()
            return
        self._apply_seek_from_slider()
        event.Skip()

    def _apply_seek_from_slider(self) -> None:
        if self._updating_seek_slider or not self._seek_slider.IsEnabled():
            return
        if self._mode != "libvlc":
            return
        target = self._seek_slider.GetValue()
        if not self.seek_to(target):
            wx.Bell()

    def _handle_button_char(self, event: wx.KeyEvent, handler: Callable[[wx.CommandEvent], None], control: wx.Control) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_SPACE, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            evt = wx.CommandEvent(wx.EVT_BUTTON.typeId, control.GetId())
            evt.SetEventObject(control)
            handler(evt)
            return
        event.Skip()

    def _handle_toggle_char(self, event: wx.KeyEvent, control: wx.ToggleButton, handler: Callable[[wx.CommandEvent], None]) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_SPACE, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            control.SetValue(not control.GetValue())
            evt = wx.CommandEvent(wx.EVT_TOGGLEBUTTON.typeId, control.GetId())
            evt.SetInt(1 if control.GetValue() else 0)
            evt.SetEventObject(control)
            handler(evt)
            return
        event.Skip()

    def _handle_panel_char(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        ctrl = event.CmdDown() or event.ControlDown()
        if ctrl:
            if code in (ord("S"), ord("s")):
                if not self.stop_playback():
                    wx.Bell()
                return
            if code == wx.WXK_RIGHT:
                if not self.seek_by(SEEK_STEP_MS):
                    wx.Bell()
                return
            if code == wx.WXK_LEFT:
                if not self.seek_by(-SEEK_STEP_MS):
                    wx.Bell()
                return
        event.Skip()

    def _on_play_clicked(self, _event: wx.CommandEvent) -> None:
        if not self.resume():
            wx.Bell()

    def _on_pause_clicked(self, _event: wx.CommandEvent) -> None:
        if not self.pause():
            wx.Bell()

    def _on_stop_clicked(self, _event: wx.CommandEvent) -> None:
        if not self.stop_playback():
            wx.Bell()

    def _on_prev_clicked(self, _event: wx.CommandEvent) -> None:
        if self._skip_callback:
            self._skip_callback(-1)
        else:
            wx.Bell()

    def _on_next_clicked(self, _event: wx.CommandEvent) -> None:
        if self._skip_callback:
            self._skip_callback(1)
        else:
            wx.Bell()

    def _on_mute_toggled(self, event: wx.CommandEvent) -> None:
        desired = bool(event.IsChecked())
        if desired != self._muted:
            if not self.toggle_mute():
                wx.Bell()
        else:
            self._update_volume_controls()

    def _on_fullscreen_toggled(self, event: wx.CommandEvent) -> None:
        desired = bool(event.IsChecked())
        if not self.set_fullscreen(desired):
            self._fullscreen_btn.SetValue(self._fullscreen)
            wx.Bell()

    def _on_volume_slider(self, _event: wx.CommandEvent) -> None:
        self.set_volume(self._volume_slider.GetValue(), update_slider=False)

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        # wxWindowDestroyEvent is a command event, so it also bubbles up from
        # every child window (message boxes and dir dialogs parented to this
        # panel included). Only tear down when we are the window going away.
        if event.GetWindow() is not self:
            event.Skip()
            return
        self._destroying = True
        self._halt_current_playback(release_instance=True)
        self._cancel_pending_timers()
        self._release_libvlc()
        event.Skip()

    def _is_destroying(self) -> bool:
        """True once EVT_WINDOW_DESTROY for this panel has been handled."""
        return bool(getattr(self, "_destroying", False))

    # ------------------------------------------------------------- Playback helpers

    def _stop_libvlc_only(self, release_instance: bool = False) -> None:
        self._cancel_libvlc_timer()
        if getattr(self, "_marker_timer", None):
            self._marker_timer.Stop()
            self._marker_timer = None
        self._cancel_resume_timer()
        self._detach_libvlc_events()
        player = self._vlc_player
        instance = None
        if release_instance:
            # The instance changes hands here instead of being released by
            # the caller: releasing it while the worker thread is still
            # stopping a player created from it races that stop.
            instance, self._vlc_instance = self._vlc_instance, None
        if player is not None:
            # Stopping a video blocks until VLC has closed its picture in our
            # window, and that window can only answer once this (GUI) thread
            # is free again: stop() called here froze the app for good. The
            # old player is stopped and released on a worker thread instead,
            # and the next playback gets a fresh one.
            self._vlc_player = None
            self._vlc_drawable = None
            threading.Thread(
                target=_stop_and_release_player,
                args=(player, instance),
                name="LibVLCStop",
                daemon=True,
            ).start()
        elif instance is not None:
            try:
                instance.release()
            except Exception:
                pass
        self._libvlc_check_attempts = 0

    def _new_vlc_player(self) -> None:
        try:
            self._vlc_player = self._vlc_instance.media_player_new()  # type: ignore[union-attr]
        except Exception:
            self._vlc_player = None
            return
        self._vlc_drawable = None
        if sys.platform.startswith("win"):
            try:
                self._vlc_player.audio_output_set("directsound")
            except Exception:
                pass
        self._update_vlc_drawable(self._active_video_window)

    def _release_libvlc(self) -> None:
        """Release the player/instance so LibVLC's worker threads shut down."""
        player = self._vlc_player
        instance = self._vlc_instance
        self._vlc_player = None
        self._vlc_instance = None
        self._vlc_drawable = None
        if player is not None:
            try:
                player.stop()
            except Exception:
                pass
            try:
                player.release()
            except Exception:
                pass
        if instance is not None:
            try:
                instance.release()
            except Exception:
                pass

    def _cancel_pending_timers(self) -> None:
        self._cancel_libvlc_timer()
        self._cancel_timeline_poll()
        self._cancel_resume_timer()
        self._cancel_label_restore()

    def _attach_libvlc_events(self) -> None:
        if self._vlc_player is None or vlc is None:
            return
        try:
            manager = self._vlc_player.event_manager()
        except Exception:
            return
        self._detach_libvlc_events()
        self._vlc_event_manager = manager
        player = self._vlc_player

        def on_error(_event: object) -> None:
            # Runs on a LibVLC thread.
            wx.CallAfter(self._handle_libvlc_failure, "LibVLC reported an error while streaming.", player)

        def ended(_event):
            wx.CallAfter(check_end)

        def check_end():
            if self._vlc_player is player and not self._is_destroying() and player.get_state() == vlc.State.Ended:
                self._cancel_timeline_poll()
                self._poll_timeline()

        try:
            manager.event_attach(vlc.EventType.MediaPlayerEncounteredError, on_error)
            manager.event_attach(vlc.EventType.MediaPlayerEndReached, ended)
        except Exception:
            pass

    def _detach_libvlc_events(self) -> None:
        if self._vlc_event_manager and vlc is not None:
            try:
                self._vlc_event_manager.event_detach(vlc.EventType.MediaPlayerEncounteredError)
                self._vlc_event_manager.event_detach(vlc.EventType.MediaPlayerEndReached)
            except Exception:
                pass
        self._vlc_event_manager = None

    def _clear_libvlc_candidates(self) -> None:
        self._libvlc_candidates = []
        self._libvlc_candidate_index = 0

    def _halt_current_playback(self, release_instance: bool = False) -> None:
        self._stop_libvlc_only(release_instance=release_instance)
        self._cancel_timeline_poll()
        self._exit_fullscreen()
        self._notify_timeline_reset()
        self._clear_libvlc_candidates()

    def _libvlc_reset_candidates(self) -> None:
        self._clear_libvlc_candidates()
        self._libvlc_candidates = list(dict.fromkeys(url for url in (self._direct_url, self._browser_url) if url))

    def _start_next_source(self) -> bool:
        """Start the next address of the current item; False when none is left.

        Addresses are not tested first: that took up to 3 s each on the GUI
        thread, and LibVLC reports the same failures through its error event.
        """
        while self._libvlc_candidate_index < len(self._libvlc_candidates):
            source = self._libvlc_candidates[self._libvlc_candidate_index]
            self._libvlc_candidate_index += 1
            if self._start_libvlc(source):
                self._set_mode("libvlc")
                self._handle_playback_start("libvlc")
                return True
        return False

    def _describe_stream_source(self, url: str) -> str:
        return "HLS" if "m3u8" in url.lower() else "Direct"

    def _start_libvlc(self, stream_source: str) -> bool:
        if self._vlc_instance is not None and self._vlc_player is None:
            # A failed candidate was just stopped; retry on a fresh player.
            self._new_vlc_player()
        if self._vlc_instance is None or self._vlc_player is None:
            return False
        descriptor = self._describe_stream_source(stream_source)
        print(f"[LibVLC] Starting {descriptor} stream: {_without_token(stream_source)}")
        media = self._vlc_instance.media_new(stream_source)  # type: ignore[union-attr]
        if "m3u8" in stream_source.lower():
            media.add_option(":network-caching=2000")
        if sys.platform.startswith("win"):
            media.add_option(":audio-output=directsound")
        media.add_option(f":http-user-agent={APP_USER_AGENT}")
        media.add_option(":no-video-title-show")
        media.add_option(":no-osd")
        if self._current and self._current.media_type in ("movie", "episode"):
            if self._current.audio_index is not None:
                media.add_option(f":audio-track={self._current.audio_index}")
            if self._current.subtitle_index is not None:
                media.add_option(f":sub-track={self._current.subtitle_index}")
            else:
                media.add_option(":sub-track=-1")
        if isinstance(self._config, ConfigStore):
            device = self._config.get("audio_device")
            if device:
                self._vlc_player.audio_output_device_set(None, device.encode())
        self._audio_applied = False
        if self._resume_offset:
            resume_seconds = max(0.0, self._resume_offset / 1000.0)
            media.add_option(f":start-time={resume_seconds:.3f}")
        self._vlc_player.set_media(media)  # type: ignore[union-attr]
        # set_media() retains the media; python-vlc never drops our reference,
        # so release it here or every track leaks a libvlc media object.
        try:
            media.release()
        except Exception:
            pass
        self._vlc_player.audio_set_volume(self._volume)  # type: ignore[union-attr]
        self._vlc_player.audio_set_mute(self._muted)  # type: ignore[union-attr]
        header_title = self._current.title if self._current else _("Media")
        if descriptor == "HLS":
            header_label = _("Playing (LibVLC) (HLS): {title}", title=header_title)
        else:
            header_label = _("Playing (LibVLC) (Direct): {title}", title=header_title)
        self._header.SetLabel(header_label)
        self._show_libvlc(True)
        self._resume_applied = self._resume_offset == 0
        self._attach_libvlc_events()
        result = self._vlc_player.play()  # type: ignore[union-attr]
        if result == -1:
            print(f"[LibVLC] Failed to start {descriptor} stream (error code {result}).")
            self._stop_libvlc_only()
            return False
        self._libvlc_check_attempts = 0
        self._schedule_libvlc_check()
        if self._current and self._current.media_type in ("movie", "episode"):
            self._marker_timer = wx.CallLater(300, self._watch_video, self._vlc_player)
        return True

    def _prepare_libvlc_environment(self, force: bool = False) -> None:
        if self._libvlc_env_prepared and not force:
            return
        _bootstrap_libvlc_environment()
        configured_dir: Optional[Path] = None
        if getattr(self, "_config", None):
            configured_value = self._config.get_vlc_path()
            if configured_value:
                configured_dir = Path(configured_value)
                if configured_dir.is_file():
                    configured_dir = configured_dir.parent
        candidates: list[Path] = []
        if configured_dir:
            candidates.append(configured_dir)
        env_module = os.environ.get("PYTHON_VLC_MODULE_PATH")
        if env_module:
            candidates.append(Path(env_module))
        exe_path = self._find_vlc()
        if exe_path:
            candidates.append(Path(exe_path).parent)
        if sys.platform.startswith("win"):
            is_64bit = struct.calcsize("P") == 8
            program_files = os.environ.get("ProgramFiles")
            program_files_x86 = os.environ.get("ProgramFiles(x86)")
            default_dirs: list[Path] = []
            if is_64bit:
                if program_files:
                    default_dirs.append(Path(program_files) / "VideoLAN" / "VLC")
                if program_files_x86:
                    default_dirs.append(Path(program_files_x86) / "VideoLAN" / "VLC")
            else:
                if program_files_x86:
                    default_dirs.append(Path(program_files_x86) / "VideoLAN" / "VLC")
                if program_files:
                    default_dirs.append(Path(program_files) / "VideoLAN" / "VLC")
            for directory in default_dirs:
                if directory and all(directory.resolve() != existing.resolve() for existing in candidates if existing):
                    candidates.append(directory)
        selected_dir: Optional[Path] = None
        for directory in candidates:
            if not directory:
                continue
            directory = directory.resolve()
            if directory.is_file():
                directory = directory.parent
            if not directory.is_dir():
                continue
            dll = directory / "libvlc.dll"
            core = directory / "libvlccore.dll"
            if dll.exists() and core.exists():
                compatible, message = self._is_libvlc_compatible(directory)
                if not compatible:
                    print(f"[LibVLC] Skipping {directory}: {message}")
                    continue
                selected_dir = directory
                break
        if selected_dir is None and sys.platform.startswith("win"):
            # Downloading runs from play() on a worker thread, never here on
            # the GUI thread.
            selected_dir = _find_portable_vlc(_windows_arch())
        if selected_dir:
            os.environ["PYTHON_VLC_MODULE_PATH"] = str(selected_dir)
            exe = selected_dir / "vlc.exe"
            if exe.exists():
                os.environ.setdefault("VLC_PATH", str(exe))
            _ensure_dll_directory(selected_dir)
        self._libvlc_env_prepared = True

    def _ensure_libvlc(self) -> bool:
        global vlc
        self._prepare_libvlc_environment()
        if vlc is None:
            try:
                vlc = importlib.import_module("vlc")
            except Exception:
                return False
        if self._vlc_instance is not None and self._vlc_player is None:
            # Stop hands the previous player to a worker thread; keep the
            # instance (plugins already loaded) and only make a new player.
            self._new_vlc_player()
        if self._vlc_instance is None or self._vlc_player is None:
            try:
                instance_args = ["--no-video-title-show", "--quiet"]
                if sys.platform.startswith("win"):
                    instance_args.append("--aout=directsound")
                self._vlc_instance = vlc.Instance(*instance_args)
                self._vlc_player = self._vlc_instance.media_player_new()
            except Exception:
                self._libvlc_env_prepared = False
                self._prepare_libvlc_environment(force=True)
                try:
                    vlc = importlib.reload(vlc)  # type: ignore[arg-type]
                    instance_args = ["--no-video-title-show", "--quiet"]
                    if sys.platform.startswith("win"):
                        instance_args.append("--aout=directsound")
                    self._vlc_instance = vlc.Instance(*instance_args)
                    self._vlc_player = self._vlc_instance.media_player_new()
                except Exception:
                    if self._prompt_for_vlc_path():
                        return self._ensure_libvlc()
                    if not self._libvlc_warning_shown:
                        wx.MessageBox(
                            _("LibVLC could not be initialised. Install the VLC version matching this Python build (32-bit vs 64-bit) or select the correct VLC folder when prompted."),
                            "Plexible",
                            wx.ICON_WARNING | wx.OK,
                            parent=self,
                        )
                    self._libvlc_warning_shown = True
                    # A partially built instance (media_player_new() failed)
                    # would otherwise leak its worker threads.
                    self._release_libvlc()
                    return False
        if self._vlc_player and sys.platform.startswith("win"):
            try:
                self._vlc_player.audio_output_set("directsound")
            except Exception:
                pass
        self._update_vlc_drawable(self._active_video_window)
        return True

    def _update_vlc_drawable(self, window: Optional[wx.Window]) -> None:
        if self._vlc_player is None or vlc is None or window is None:
            return
        try:
            handle = int(window.GetHandle())
        except Exception:
            return
        if not handle:
            return
        # Re-attaching the surface that is already attached tears the vout down
        # mid-playback (_ensure_libvlc() re-runs this on every fullscreen enter).
        cached = getattr(self, "_vlc_drawable", None)
        if cached is not None and cached[0] is self._vlc_player and cached[1] == handle:
            return
        if sys.platform.startswith("win"):
            self._vlc_player.set_hwnd(handle)  # type: ignore[union-attr]
        elif sys.platform.startswith("linux"):
            self._vlc_player.set_xwindow(handle)  # type: ignore[union-attr]
        elif sys.platform == "darwin":
            self._vlc_player.set_nsobject(handle)  # type: ignore[union-attr]
        self._vlc_drawable = (self._vlc_player, handle)

    def _schedule_libvlc_check(self, delay: int = 3000) -> None:
        self._cancel_libvlc_timer()
        self._vlc_check = wx.CallLater(delay, self._verify_libvlc_start)

    def _cancel_libvlc_timer(self) -> None:
        if self._vlc_check:
            try:
                self._vlc_check.Stop()
            except Exception:
                pass
        self._vlc_check = None

    def _cancel_resume_timer(self) -> None:
        timer = getattr(self, "_resume_timer", None)
        if timer is not None:
            try:
                timer.Stop()
            except Exception:
                pass
        self._resume_timer = None

    def _cancel_label_restore(self) -> None:
        timer = getattr(self, "_label_restore_timer", None)
        if timer is not None:
            try:
                timer.Stop()
            except Exception:
                pass
        self._label_restore_timer = None
        self._label_restore_target = None

    def _verify_libvlc_start(self) -> None:
        self._vlc_check = None
        if self._is_destroying():
            return
        if self._vlc_player is None or vlc is None:
            return
        state = self._vlc_player.get_state()
        if state in (vlc.State.Playing, vlc.State.Paused):
            self._libvlc_check_attempts = 0
            self._handle_playback_start("libvlc", paused=state == vlc.State.Paused)
            return
        if state in (vlc.State.Opening, vlc.State.Buffering, vlc.State.NothingSpecial):
            if self._libvlc_check_attempts < self._libvlc_max_start_checks:
                self._libvlc_check_attempts += 1
                self._schedule_libvlc_check(2000)
                return
        if state == vlc.State.Ended and 0 < self._current_duration() - self._resume_offset <= 15_000:
            # A short clip that is simply over; _poll_timeline() reports its end.
            return
        self._handle_libvlc_failure(f"LibVLC could not start playback (state {state}).", self._vlc_player)

    # ----------------------------------------------------------------- UI helpers

    def _handle_libvlc_failure(self, reason: str, player: object) -> None:
        """Try the next address, or give up. ``player`` is the one that failed."""
        # The error event, the start check and the timeline poll can all report
        # the same failure, also after another item has started.
        if not self._current or player is None or player is not self._vlc_player:
            return
        print(f"[LibVLC] {reason}")
        self._stop_libvlc_only()
        self._resume_offset = max(self._resume_offset, self._last_timeline_position)
        if not self._start_next_source():
            self._fail_playback()

    def _fail_playback(self, show_message: bool = True) -> None:
        if self._last_timeline_position > 0:
            self._notify_timeline_state("stopped", self._last_timeline_position, self._current_duration())
        self._halt_current_playback()
        self._current = None
        self._direct_url = None
        self._browser_url = None
        self._header.SetLabel(_("Unable to start playback for this item."))
        self._set_mode("stopped")
        if show_message:
            wx.MessageBox(
                _("Plexible could not start LibVLC playback for this item."),
                _("Playback Error"),
                wx.ICON_WARNING | wx.OK,
                parent=self,
            )

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        if mode != "libvlc" and self._fullscreen:
            self._exit_fullscreen()
        if mode != "libvlc":
            self._is_paused = False
            self._reset_seek_slider()
        self._update_controls_enabled()
        self._update_volume_controls()
        self._notify_state()

    def _update_controls_enabled(self) -> None:
        can_control = self._can_control_transport()
        can_volume = self._volume_control_available()
        has_media = self._current is not None
        has_queue = bool(self._skip_callback)
        self._play_btn.Enable(can_control)
        self._pause_btn.Enable(can_control and not self._is_paused)
        self._stop_btn.Enable(has_media or self._mode != "stopped")
        self._prev_btn.Enable(has_queue and has_media)
        self._next_btn.Enable(has_queue and has_media)
        self._mute_btn.Enable(can_volume)
        self._volume_slider.Enable(can_volume)
        self._fullscreen_btn.Enable(self._mode == "libvlc")
        self._fullscreen_btn.SetValue(self._fullscreen)

    def _update_volume_controls(self) -> None:
        self._mute_btn.SetValue(self._muted)
        label = _("Muted") if self._muted or self._volume == 0 else _("{volume}%", volume=self._volume)
        self._volume_label.SetLabel(label)
        if not self._volume_control_available():
            self._volume_slider.SetValue(self._volume)

    def _reset_seek_slider(self) -> None:
        if not hasattr(self, "_seek_slider"):
            return
        self._seek_slider_duration = 0
        self._seek_dragging = False
        self._updating_seek_slider = True
        try:
            self._seek_slider.Enable(False)
            self._seek_slider.SetRange(0, 1)
            self._seek_slider.SetValue(0)
        finally:
            self._updating_seek_slider = False

    def _set_seek_slider(self, position: int, duration: int) -> None:
        if not hasattr(self, "_seek_slider"):
            return
        if self._mode != "libvlc" or duration <= 0 or not self._current:
            self._reset_seek_slider()
            return
        clamped_duration = max(1, duration)
        clamped_position = max(0, min(position, clamped_duration))
        self._updating_seek_slider = True
        try:
            # Leave the range alone mid-drag: SetRange() resets the thumb, so the
            # pending EVT_SCROLL_THUMBRELEASE would seek to the wrong position.
            if not self._seek_dragging:
                if self._seek_slider.GetMax() != clamped_duration or self._seek_slider.GetMin() != 0:
                    self._seek_slider.SetRange(0, clamped_duration)
                self._seek_slider.SetValue(clamped_position)
                self._seek_slider_duration = clamped_duration
            self._seek_slider.Enable(True)
        finally:
            self._updating_seek_slider = False

    def _notify_state(self) -> None:
        if not self._state_listener or self._is_destroying():
            return
        state = self.get_state()
        wx.CallAfter(self._state_listener, state)

    def set_timeline_callback(
        self,
        callback: Optional[Callable[[PlayableMedia, str, int, int, bool], None]],
    ) -> None:
        self._timeline_callback = callback

    def _current_duration(self) -> int:
        if not self._current:
            return 0
        duration = 0
        if self._mode == "libvlc" and self._vlc_player:
            try:
                duration = int(self._vlc_player.get_length())
            except Exception:
                duration = 0
        if not duration and getattr(self._current.item, "duration", None):
            try:
                duration = int(getattr(self._current.item, "duration", 0) or 0)
            except Exception:
                duration = 0
        return max(0, duration)

    def _current_position(self) -> int:
        fallback = max(0, self._last_timeline_position)
        if self._mode == "libvlc" and self._vlc_player:
            try:
                vlc_time = int(self._vlc_player.get_time())
            except Exception:
                vlc_time = -1
            if vlc_time >= 0:
                return max(0, vlc_time)
        return fallback

    def force_timeline_snapshot(self, sync: bool = True, position: Optional[int] = None) -> None:
        if not self._current:
            return
        if position is None:
            position = self._current_position()
        duration = self._current_duration()
        state = "paused" if self._is_paused else "playing"
        self._notify_timeline_state(state, max(0, int(position)), duration, sync=sync)

    def _handle_playback_start(self, mode: str, paused: bool = False) -> None:
        if not self._current:
            return
        duration = self._current_duration()
        if mode == "libvlc":
            position = self._resume_offset or 0
            if not position and self._vlc_player:
                try:
                    position = max(0, int(self._vlc_player.get_time()))
                except Exception:
                    position = 0
            self.apply_audio_preference(self._current)
            if paused:
                # The user paused before the start check ran: the start still
                # counts, but Plex hears "paused", not "playing", and the
                # timeline poll stays off.
                self._is_paused = True
                self._cancel_timeline_poll()
                self._notify_timeline_state("paused", position, duration)
            else:
                self._start_timeline_poll()
                self._notify_timeline_state("playing", position, duration)
            self._maybe_seek_to_resume(initial=True)
        else:
            self._cancel_timeline_poll()
            position = 1000 if duration else 0
            self._notify_timeline_state("playing", position, duration)
        # No "Playing:" announcement here: the main window already speaks its
        # "Streaming …" status for the same event, and both would be read.

    def _start_timeline_poll(self, delay_ms: int = 5000) -> None:
        self._cancel_timeline_poll()
        if self._mode != "libvlc":
            return
        self._timeline_timer = wx.CallLater(delay_ms, self._poll_timeline)

    def _maybe_seek_to_resume(self, initial: bool = False) -> None:
        # Any call supersedes a pending retry, and drops the stale reference.
        self._cancel_resume_timer()
        if self._is_destroying():
            return
        if (
            self._resume_applied
            or not self._resume_offset
            or self._mode != "libvlc"
            or self._vlc_player is None
            or vlc is None
        ):
            return
        try:
            state = self._vlc_player.get_state()
        except Exception:
            state = None
        if state not in (vlc.State.Playing, vlc.State.Paused):
            if initial:
                self._resume_timer = wx.CallLater(100, self._maybe_seek_to_resume)
            return
        try:
            current_time = int(self._vlc_player.get_time())
        except Exception:
            current_time = None
        else:
            if current_time is not None and current_time >= 0:
                tolerance = 500
                if current_time + tolerance >= self._resume_offset:
                    self._resume_applied = True
                    return
        try:
            self._vlc_player.set_time(self._resume_offset)
            self._resume_applied = True
            print(f"[LibVLC] Resume offset applied at {self._resume_offset} ms.")
        except Exception as exc:
            print(f"[LibVLC] Failed to apply resume offset: {exc}")
        else:
            self._resume_applied = True

    def _enter_fullscreen(self) -> bool:
        if self._fullscreen:
            return True
        if self._mode != "libvlc" or self._vlc_player is None or vlc is None or not self._current:
            return False
        if not self._ensure_libvlc():
            return False
        self._pre_fullscreen_focus = wx.Window.FindFocus()
        frame = wx.Frame(
            self.GetTopLevelParent(),
            title=self._current.title if self._current else "Plexible",
            style=wx.DEFAULT_FRAME_STYLE,
        )
        frame.SetBackgroundColour(wx.BLACK)
        video_panel = wx.Panel(frame)
        video_panel.SetBackgroundColour(wx.BLACK)
        frame_sizer = wx.BoxSizer(wx.VERTICAL)
        frame_sizer.Add(video_panel, 1, wx.EXPAND)
        frame.SetSizer(frame_sizer)
        frame.Bind(wx.EVT_CLOSE, self._on_fullscreen_close)
        frame.Bind(wx.EVT_CHAR_HOOK, self._on_fullscreen_key)
        frame.ShowFullScreen(True)
        frame.Show()
        frame.Raise()
        frame.SetFocus()
        video_panel.SetFocus()
        # Do NOT re-capture focus here: it would overwrite the pre-fullscreen
        # window saved above with the fullscreen panel we are about to destroy,
        # leaving nothing to restore on exit.
        self._video_panel.Hide()
        self.Layout()
        self._fullscreen_frame = frame
        self._fullscreen_video_panel = video_panel
        self._fullscreen = True
        self._active_video_window = video_panel
        self._update_vlc_drawable(video_panel)
        self._fullscreen_btn.SetValue(True)
        self._update_controls_enabled()
        self._notify_state()
        self._maybe_seek_to_resume()
        return True

    def _exit_fullscreen(self) -> bool:
        if not self._fullscreen:
            return True
        frame = self._fullscreen_frame
        panel = self._fullscreen_video_panel
        self._fullscreen_frame = None
        self._fullscreen_video_panel = None
        self._fullscreen = False
        self._active_video_window = self._video_panel
        self._update_vlc_drawable(self._video_panel)
        self._video_panel.Show()
        restore_focus = getattr(self, "_pre_fullscreen_focus", None)
        # The fullscreen panel/frame are about to be destroyed, so never queue a
        # SetFocus() on them: the CallAfter would run on a deleted C++ object.
        if restore_focus is panel or restore_focus is frame:
            restore_focus = None
        self._pre_fullscreen_focus = restore_focus
        if restore_focus:
            wx.CallAfter(self._restore_focus, restore_focus)
        self.SetFocus()
        self.Layout()
        if panel:
            panel.Destroy()
        if frame:
            try:
                frame.ShowFullScreen(False)
            except Exception:
                pass
            frame.Destroy()
        self._fullscreen_btn.SetValue(False)
        self._update_controls_enabled()
        self._notify_state()
        return True

    def _restore_focus(self, window: wx.Window) -> None:
        """Focus a window that may have been destroyed since it was queued."""
        try:
            if window:
                window.SetFocus()
        except RuntimeError:
            pass

    def _on_fullscreen_close(self, event: wx.CloseEvent) -> None:
        self._exit_fullscreen()
        event.Skip(False)

    def _on_fullscreen_key(self, event: wx.KeyEvent) -> None:
        code = event.GetKeyCode()
        if code in (wx.WXK_ESCAPE, wx.WXK_F11):
            self._exit_fullscreen()
        else:
            event.Skip()

    def _cancel_timeline_poll(self) -> None:
        if self._timeline_timer:
            try:
                self._timeline_timer.Stop()
            except Exception:
                pass
        self._timeline_timer = None

    def _poll_timeline(self) -> None:
        self._timeline_timer = None
        if self._is_destroying():
            return
        if not self._current or self._mode != "libvlc" or self._vlc_player is None or vlc is None:
            return
        try:
            state = self._vlc_player.get_state()
        except Exception:
            state = None
        try:
            position = max(0, int(self._vlc_player.get_time()))
        except Exception:
            position = 0
        duration = self._current_duration()
        if state == vlc.State.Playing:
            self._maybe_seek_to_resume()
            self._notify_timeline_state("playing", position, duration)
            self._start_timeline_poll()
        elif state == vlc.State.Paused:
            self._maybe_seek_to_resume()
            self._notify_timeline_state("paused", position, duration)
            self._start_timeline_poll()
        elif state in (vlc.State.Ended, vlc.State.Stopped):
            ended = state == vlc.State.Ended
            self._notify_timeline_state("stopped", (duration or position) if ended else position, duration)
            if self._current and self._vlc_player:
                wx.CallAfter(PlaybackPanel._finish_if_current, self, self._vlc_player, ended)
        elif state == vlc.State.Error:
            self._handle_libvlc_failure("LibVLC reported an error while streaming.", self._vlc_player)
        else:
            self._start_timeline_poll()

    def _notify_timeline_state(self, state: str, position: int, duration: int, *, sync: bool = False) -> None:
        duration = max(0, duration or self._current_duration())
        position = max(0, position)
        self._set_seek_slider(position, duration)
        if not self._timeline_callback or not self._current:
            return
        if (
            self._last_timeline_state == state
            and abs(position - self._last_timeline_position) < 1500
            and not sync
        ):
            return
        self._last_timeline_state = state
        self._last_timeline_position = position
        try:
            callback = self._timeline_callback
            if sync:
                callback(self._current, state, position, duration, True)
            else:
                wx.CallAfter(callback, self._current, state, position, duration, False)
        except Exception:
            pass

    def _notify_timeline_reset(self) -> None:
        self._last_timeline_state = None
        self._last_timeline_position = 0
        self._reset_seek_slider()

    def _tracks(self, subtitles=False):
        player = self._vlc_player
        if not player or not self._current:
            return []
        tracks = player.video_get_spu_description() if subtitles else player.audio_get_track_description()
        details = self._current.video
        labels = (details.subtitles if subtitles else details.audio) if details else ()
        rows = [(key, name) for key, name in (tracks or []) if key >= 0]
        return [(key, labels[i] if len(labels) == len(rows) else
                 (name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)))
                for i, (key, name) in enumerate(rows)]

    def apply_audio_preference(self, media):
        if not media or media is not self._current or not media.video or self._audio_applied:
            return
        details = media.video
        index = media.audio_index
        if index is None and details.show:
            saved = self._config.get("show_audio", {}).get(self._show_key(details.show))
            if saved in details.audio:
                index = details.audio.index(saved)
        if index is None and self._config.get("prefer_ad", True):
            index = details.described
        if index is None:
            self._audio_applied = True
            return
        tracks = self._tracks()
        if len(tracks) == len(details.audio) and 0 <= index < len(tracks):
            self._audio_applied = self._vlc_player.audio_set_track(tracks[index][0]) == 0
            if self._audio_applied and index == details.described:
                self._announce_accessible(_("Audio described"))

    def _show_key(self, show):
        return f"{self._config.get_selected_server()}:{show}"

    def choose_track(self, subtitles=False):
        tracks = self._tracks(subtitles)
        if not tracks:
            self._announce_accessible(_("No tracks available."))
            return
        player, media = self._vlc_player, self._current
        if subtitles:
            tracks.insert(0, (-1, _("Off")))
        active = player.video_get_spu() if subtitles else player.audio_get_track()
        title = _("Subtitles") if subtitles else _("Audio track")
        with wx.SingleChoiceDialog(self, title, title, [name for key, name in tracks]) as dialog:
            dialog.SetSelection(next((i for i, row in enumerate(tracks) if row[0] == active), 0))
            if dialog.ShowModal() != wx.ID_OK or player is not self._vlc_player or media is not self._current:
                return
            index = dialog.GetSelection()
        key, label = tracks[index]
        result = player.video_set_spu(key) if subtitles else player.audio_set_track(key)
        if not subtitles and result == 0:
            self._audio_applied = True
        self._announce_accessible(label if result == 0 else _("Unable to switch tracks."))

    def choose_device(self):
        if not self._ensure_libvlc() or not self._vlc_player:
            wx.Bell()
            return
        devices = [("", _("System default"))]
        head = self._vlc_player.audio_output_device_enum()
        node = head
        try:
            while node:
                device = node.contents
                if device.device and device.description:
                    devices.append((device.device.decode(), device.description.decode("utf8", "replace")))
                node = device.next
        finally:
            if head:
                vlc.libvlc_audio_output_device_list_release(head)
        title = _("Audio output")
        with wx.SingleChoiceDialog(self, title, title, [label for key, label in devices]) as dialog:
            saved = self._config.get("audio_device")
            dialog.SetSelection(next((i for i, row in enumerate(devices) if row[0] == saved), 0))
            if dialog.ShowModal() == wx.ID_OK:
                key, label = devices[dialog.GetSelection()]
                self._config.set("audio_device", key)
                if self._vlc_player:
                    self._vlc_player.audio_output_device_set(None, key.encode() or None)
                self._announce_accessible(label)

    def _watch_video(self, player):
        # Short markers can fall entirely between the five-second progress reports.
        if self._is_destroying() or player is not self._vlc_player or not self._current:
            return
        if player.get_state() == vlc.State.Playing:
            self.apply_audio_preference(self._current)
            if self._resume_applied:
                self._check_marker(self._current_position())
        self._marker_timer = wx.CallLater(400, self._watch_video, player)

    def _marker(self, position):
        video = self._current.video if self._current else None
        if video:
            return next((row for row in video.markers if row[0] <= position < row[1]), None)

    def _check_marker(self, position):
        marker = self._marker(position)
        if marker == self._last_marker:
            return
        self._last_marker = marker
        if marker:
            if marker[2] == "intro" and self._config.get("skip_intros") and self.seek_to(marker[1]):
                self._announce_accessible(_("Intro skipped."))
            else:
                self._announce_accessible(_("Press Ctrl+K to skip the intro or credits."))

    def jump(self, action):
        media = self._current
        if not media:
            wx.Bell()
            return
        position = self._current_position()
        target = None
        if action == "marker":
            marker = self._marker(position)
            if marker:
                target = marker[1]
        elif action == "chapter" and media.video:
            target = next((t for t in media.video.chapters if t > position + 500), None)
        elif action == "time":
            value = wx.GetNumberFromUser(_("Go to time"), _("Seconds"), "Plexible",
                                         position // 1000, 0, self._current_duration() // 1000, self)
            if value < 0 or media is not self._current:
                return
            target = value * 1000
        if target is None or not self.seek_to(target):
            self._announce_accessible(_("No available seek target."))

    def _announce_accessible(self, message: str) -> None:
        """Speak a transport change (stop, pause, resume) and flash it in the header.

        These answer a key the user just pressed, so they interrupt speech.
        """
        screen_reader.speak(message, interrupt=True)
        # Transient label flash so sighted users see it too. If a flash is
        # already pending, restore to the label it was going to restore to -- the
        # currently displayed text is the previous announcement, not the real state.
        pending_target = getattr(self, "_label_restore_target", None)
        self._cancel_label_restore()
        prev_label = pending_target if pending_target is not None else self._header.GetLabel()
        if prev_label != message:
            self._header.SetLabel(message)
            self._label_restore_target = prev_label
            self._label_restore_timer = wx.CallLater(2500, self._restore_header_label, prev_label, message)

    def _restore_header_label(self, label: str, message: Optional[str] = None) -> None:
        self._label_restore_timer = None
        self._label_restore_target = None
        try:
            current = self._header.GetLabel()
            # Only undo our own flash. If stop(), a new item or a failure has set
            # the header since, that label is authoritative and must not be
            # replaced by the state we flashed over.
            if message is not None:
                if current == message:
                    self._header.SetLabel(label)
            elif current != label:
                self._header.SetLabel(label)
        except Exception:
            pass

    def _show_libvlc(self, visible: bool) -> None:
        self._video_panel.Show(visible)
        self.Layout()

    # -------------------------------------------------------------- Player discovery

    def _find_vlc(self) -> Optional[str]:
        if self._vlc_path_cache is not None:
            return self._vlc_path_cache
        candidates: list[str] = []
        configured = self._config.get_vlc_path() if getattr(self, "_config", None) else None
        if configured:
            path = Path(configured)
            exe = path if path.suffix.lower() == ".exe" else path / "vlc.exe"
            candidates.append(str(exe))
        env_path = os.environ.get("VLC_PATH")
        if env_path:
            candidates.append(env_path)
        which_path = which("vlc")
        if which_path:
            candidates.append(which_path)
        if sys.platform.startswith("win"):
            is_64bit = struct.calcsize("P") == 8
            program_files = os.environ.get("ProgramFiles")
            program_files_x86 = os.environ.get("ProgramFiles(x86)")
            default_paths: list[str] = []
            if is_64bit:
                if program_files:
                    default_paths.append(str(Path(program_files) / "VideoLAN" / "VLC" / "vlc.exe"))
                if program_files_x86:
                    default_paths.append(str(Path(program_files_x86) / "VideoLAN" / "VLC" / "vlc.exe"))
            else:
                if program_files_x86:
                    default_paths.append(str(Path(program_files_x86) / "VideoLAN" / "VLC" / "vlc.exe"))
                if program_files:
                    default_paths.append(str(Path(program_files) / "VideoLAN" / "VLC" / "vlc.exe"))
            for path in default_paths:
                if path not in candidates:
                    candidates.append(path)
        for candidate in candidates:
            if not candidate:
                continue
            path = Path(candidate)
            if not path.exists():
                continue
            valid = True
            message: Optional[str] = None
            try:
                valid, message = self._validate_vlc_directory(path.parent)
            except Exception:
                valid = False
            if not valid:
                if message:
                    print(f"[LibVLC] Skipping {path.parent}: {message}")
                continue
            self._vlc_path_cache = str(path)
            self._vlc_notified_missing = False
            return self._vlc_path_cache
        self._vlc_path_cache = None
        return None

    # ------------------------------------------------------------------ Utility

    def _validate_vlc_directory(self, directory: Path) -> tuple[bool, Optional[str]]:
        dir_path = directory.resolve()
        if dir_path.is_file():
            dir_path = dir_path.parent
        dll = dir_path / "libvlc.dll"
        core = dir_path / "libvlccore.dll"
        if not dll.exists() or not core.exists():
            return False, _("Selected folder does not contain libvlc.dll and libvlccore.dll.")
        python_32 = sys.maxsize <= 2**32
        python_64 = not python_32
        if python_32 and "Program Files (x86)" not in str(dir_path) and "Program Files" in str(dir_path):
            return (
                False,
                _("This Python build is 32-bit. Please select the 32-bit VLC installation (Program Files (x86)\\VideoLAN\\VLC)."),
            )
        if python_64 and "Program Files (x86)" in str(dir_path):
            return (
                False,
                _("This Python build is 64-bit. Please select the 64-bit VLC installation (Program Files\\VideoLAN\\VLC)."),
            )
        return True, None

    # ------------------------------------------------------- First-run VLC download

    def _vlc_download_needed(self) -> bool:
        """True on Windows when no VLC is installed, configured or downloaded yet."""
        if not sys.platform.startswith("win") or vlc is not None:
            return False
        if self._vlc_download_thread is not None and self._vlc_download_thread.is_alive():
            return True
        self._prepare_libvlc_environment()
        return not os.environ.get("PYTHON_VLC_MODULE_PATH")

    def _start_vlc_download(self, media: PlayableMedia) -> None:
        # The item asked for last is the one that plays once VLC is ready.
        self._vlc_download_media = media
        if self._vlc_download_thread is not None and self._vlc_download_thread.is_alive():
            self._announce_accessible(_("VLC is still downloading. Playback will start when it is ready."))
            return
        self._vlc_download_spoken = 0
        self._header.SetLabel(_("Downloading VLC..."))
        self._announce_accessible(
            _(
                "Downloading VLC, which Plexible needs to play media. This happens only once. "
                "Playback will start when it is ready."
            )
        )
        arch = _windows_arch()

        def work() -> None:
            try:
                path = _ensure_portable_vlc(arch, lambda percent: wx.CallAfter(self._on_vlc_download_progress, percent))
            except Exception as exc:  # noqa: BLE001
                print(f"[LibVLC] Portable VLC download failed: {exc}")
                path = None
            wx.CallAfter(self._on_vlc_download_done, path)

        self._vlc_download_thread = threading.Thread(target=work, name="VLCDownload", daemon=True)
        self._vlc_download_thread.start()

    def _on_vlc_download_progress(self, percent: int) -> None:
        if self._is_destroying():
            return
        self._header.SetLabel(_("Downloading VLC... {percent}%", percent=percent))
        # Speak a quarter at a time, without cutting off what is being read.
        step = percent // 25 * 25
        if 0 < step < 100 and step > self._vlc_download_spoken:
            self._vlc_download_spoken = step
            screen_reader.speak(_("VLC {percent}%", percent=step), interrupt=False)

    def _on_vlc_download_done(self, path: Optional[Path]) -> None:
        self._vlc_download_thread = None
        if self._is_destroying():
            return
        media = self._vlc_download_media
        self._vlc_download_media = None
        if path is not None and (path / "libvlc.dll").exists():
            os.environ["PYTHON_VLC_MODULE_PATH"] = str(path)
            _ensure_dll_directory(path)
            self._libvlc_env_prepared = False
            self._announce_accessible(_("VLC is ready."))
            if media is not None and self._current is None:
                self.play(media)
            return
        self._header.SetLabel(_("Nothing is playing."))
        wx.MessageBox(
            _(
                "Plexible could not download VLC, which it needs to play media.\n\n"
                "Check your internet connection and try again, or install VLC from videolan.org."
            ),
            "Plexible",
            wx.ICON_WARNING | wx.OK,
            parent=self,
        )

    def _prompt_for_vlc_path(self) -> bool:
        if self._vlc_notified_missing:
            return False
        dlg = wx.DirDialog(self, _("Select the VLC installation directory"), style=wx.DD_DEFAULT_STYLE)
        try:
            if dlg.ShowModal() == wx.ID_OK:
                path = Path(dlg.GetPath())
                valid, message = self._validate_vlc_directory(path)
                if not valid:
                    wx.MessageBox(message or _("Invalid VLC installation directory."), "Plexible", wx.ICON_WARNING | wx.OK, parent=self)
                    return False
                self._config.set_vlc_path(str(path))
                self._vlc_path_cache = None
                self._libvlc_env_prepared = False
                self._vlc_notified_missing = False
                return True
        finally:
            dlg.Destroy()
        self._vlc_notified_missing = True
        return False

    def _can_control_transport(self) -> bool:
        return self._current is not None and self._mode == "libvlc"

    def _volume_control_available(self) -> bool:
        return self._current is not None and self._mode == "libvlc"

    def _is_libvlc_compatible(self, directory: Path) -> Tuple[bool, Optional[str]]:
        directory = directory.resolve()
        dll = directory / "libvlc.dll"
        core = directory / "libvlccore.dll"
        if not dll.exists() or not core.exists():
            return False, "libvlc.dll/libvlccore.dll not found"
        try:
            ctypes.WinDLL(str(dll))
        except OSError as exc:
            return False, str(exc)
        return True, None


def _stop_and_release_player(player: object, instance: object = None) -> None:
    """Silence, stop and free a LibVLC player off the GUI thread.

    Closing a video read from the middle of a remote file can take ~10 s;
    muting first keeps the old sound from running on meanwhile. The instance,
    when the caller hands it over, is released last: nothing created from it
    is still being torn down by then.
    """
    try:
        player.audio_set_mute(True)  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        player.stop()  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        player.release()  # type: ignore[attr-defined]
    except Exception:
        pass
    if instance is not None:
        try:
            instance.release()  # type: ignore[attr-defined]
        except Exception:
            pass
