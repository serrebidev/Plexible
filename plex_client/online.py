"""Plex-hosted catalogs. Account tokens must never go to a library server or a web link."""
from datetime import datetime, timedelta, timezone
import re
import time
from urllib.parse import urlencode, urlsplit

import requests


class OnlinePlex:
    def __init__(self, config):
        self.headers = {
            "Accept": "application/json",
            "X-Plex-Product": "Plexible",
            "X-Plex-Client-Identifier": config.get_client_id(),
            "X-Plex-Token": config.get_auth_token(),
        }

    def _get(self, provider, path, **params):
        if provider not in ("epg", "vod", "discover") or not path.startswith("/") or path.startswith("//"):
            raise ValueError("Invalid Plex provider path")
        response = requests.get(f"https://{provider}.provider.plex.tv{path}", headers=self.headers,
                                params=params, timeout=15, allow_redirects=False)
        response.raise_for_status()
        return response.json()["MediaContainer"]

    def channels(self):
        rows = self._get("epg", "/lineups/plex/channels")["Channel"]
        return sorted((row for row in rows if not row.get("hidden") and row.get("gridKey")),
                      key=lambda row: row["title"].casefold())

    def guide(self, channel):
        now = time.time()
        today = datetime.fromtimestamp(now, timezone.utc).date()
        entries = {}
        for day in (today, today + timedelta(days=1)):
            data = self._get("epg", "/grid", channelGridKey=channel["gridKey"], date=day.isoformat())
            for item in data.get("Metadata", []):
                title = " — ".join(filter(None, (item.get("grandparentTitle"), item.get("title"))))
                for airing in item.get("Media", []):
                    start, end = airing["beginsAt"], airing["endsAt"]
                    if end > now and start < now + 86400:
                        entries[start] = (start, end, title, item.get("summary", ""))
        return sorted(entries.values())

    def live_url(self, channel):
        for media in channel.get("Media", []):
            if media.get("drm") or media.get("protocol") != "hls":
                continue
            for part in media.get("Part", []):
                key = part.get("key", "")
                if not part.get("drm") and re.fullmatch(r"/library/parts/[\w.-]+\.m3u8", key):
                    params = {k: v for k, v in self.headers.items() if k.startswith("X-Plex-")}
                    return "https://epg.provider.plex.tv" + key + "?" + urlencode(params)
        return None

    def categories(self):
        return [row for row in self._get("vod", "/hubs", count=3)["Hub"]
                if row.get("title") and row.get("key", "").startswith("/hubs/")]

    def genres(self, kind):
        return self._get("vod", "/library/sections/movies/genre", type=kind)["Directory"]

    def search(self, query):
        data = self._get("discover", "/library/search", query=query, searchTypes="movies,tv",
                         searchProviders="discover,plexAVOD", includeMetadata=1, limit=100)
        return [hit["Metadata"] for section in data.get("SearchResults", []) if section.get("id") == "plex"
                for hit in section.get("SearchResult", []) if hit.get("Metadata", {}).get("ratingKey")]

    def resume(self):
        data = self._get("vod", "/hubs/continueWatching")
        return [item for group in [data, *data.get("Hub", [])] for item in group.get("Metadata", [])]

    def titles(self, category, start=0):
        key = category["key"]
        params = {"X-Plex-Container-Start": start, "X-Plex-Container-Size": 100}
        if key.startswith("/library/sections/"):
            params["availabilityType"] = "free"
        data = self._get("vod", key, **params)
        items = data.get("Metadata", [])
        end = start + len(items)
        return items, end if items and end < data.get("totalSize", end) else None

    def details(self, item):
        return self._get("vod", "/library/metadata/" + item["ratingKey"])["Metadata"][0]

    @staticmethod
    def web_url(item):
        url = item.get("publicPagesURL", "")
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.netloc == "watch.plex.tv":
            return "https://watch.plex.tv" + parts.path
        return None
