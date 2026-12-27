"""Plex video details, read on workers without triggering PlexAPI lazy reloads."""
from dataclasses import dataclass
import re

from .i18n import _


@dataclass(frozen=True)
class VideoDetails:
    audio: tuple[str, ...]
    subtitles: tuple[str, ...]
    described: int | None
    markers: tuple[tuple[int, int, str], ...]
    chapters: tuple[int, ...]
    show: str


def matches_scope(item, scope):
    kind = getattr(item, "type", "")
    if kind in ("playlist", "collection"):
        subtype = getattr(item, "playlistType" if kind == "playlist" else "subtype", "")
        if not subtype:
            return scope == "video"
        kind = subtype
    if scope == "music":
        return kind in {"artist", "album", "track", "audio"}
    return kind in {"movie", "show", "season", "episode", "video", "clip"}


def parse_video(node):
    audio, subtitles, markers = [], [], []
    described = None
    part = node.find("./Media/Part")
    for stream in part.findall("Stream") if part is not None else ():
        label = ", ".join(dict.fromkeys(filter(None, (stream.get("title"), stream.get("displayTitle")))))
        if stream.get("streamType") == "2":
            if stream.get("visualImpaired") == "1" or re.search(
                r"\b(?:AD|audio[- ]?descri(?:ption|bed)|descriptive audio|described video|visually impaired)\b",
                label, re.I,
            ):
                if described is None:
                    described = len(audio)
                label = _("Audio described") + " " + label
            audio.append(label or str(len(audio) + 1))
        elif stream.get("streamType") == "3" and not stream.get("key"):
            subtitles.append(label or str(len(subtitles) + 1))
    for marker in node.findall("Marker"):
        start, end = int(marker.get("startTimeOffset", 0)), int(marker.get("endTimeOffset", 0))
        if marker.get("type") in ("intro", "credits") and 0 <= start < end:
            markers.append((start, end, marker.get("type")))
    chapters = tuple(sorted(int(c.get("startTimeOffset", 0)) for c in node.findall("Chapter")))
    return VideoDetails(tuple(audio), tuple(subtitles), described, tuple(markers), chapters,
                        node.get("grandparentRatingKey", ""))


def video_details(server, key):
    data = server.query(f"/library/metadata/{int(key)}?includeMarkers=1&includeChapters=1")
    return parse_video(data[0])


def described_titles(server, cache, cancelled, progress):
    """Recheck changed files only. Never return cached titles outside the current library."""
    found = []
    for section in server.library.sections():
        if section.type not in ("movie", "show"):
            continue
        kind = 1 if section.type == "movie" else 4
        start = 0
        while not cancelled():
            page = server.query(f"/library/sections/{int(section.key)}/all?type={kind}"
                                f"&X-Plex-Container-Start={start}&X-Plex-Container-Size=500")
            if not len(page):
                break
            pending = {}
            for item in page.findall("Video"):
                key = str(int(item.get("ratingKey")))
                stamp = item.get("updatedAt")
                if not stamp or cache.get(key, [None])[0] != stamp:
                    pending[key] = stamp
            keys = list(pending)
            for pos in range(0, len(keys), 40):
                if cancelled():
                    return []
                batch = keys[pos:pos + 40]
                for item in server.query("/library/metadata/" + ",".join(batch)).findall("Video"):
                    key = item.get("ratingKey")
                    if key in pending:
                        cache[key] = [pending[key], parse_video(item).described is not None]
            for item in page.findall("Video"):
                key = item.get("ratingKey")
                if cache.get(key, [None, False])[1]:
                    name = item.get("title", key)
                    if kind == 4:
                        name = (f"{item.get('grandparentTitle', '')} "
                                f"S{item.get('parentIndex', '0')} E{item.get('index', '0')} {name}")
                    found.append((kind, name, key))
            start += len(page)
            progress(section.title, start)
            if start >= int(page.get("totalSize", start)):
                break
    return sorted(found, key=lambda row: (row[0], row[1].casefold()))
