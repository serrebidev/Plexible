from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree.ElementTree import fromstring

import pytest

from plex_client.online import OnlinePlex
from plex_client.video import described_titles, matches_scope, parse_video


def test_description_uses_audio_position_not_stream_id():
    video = parse_video(fromstring("""
        <Video grandparentRatingKey="8">
          <Media><Part>
            <Stream streamType="1"/>
            <Stream id="301" streamType="2" displayTitle="English"/>
            <Stream streamType="3" key="/external"/>
            <Stream streamType="3" displayTitle="French"/>
            <Stream id="309" streamType="2" title="English AD"/>
          </Part></Media>
          <Marker startTimeOffset="8000" endTimeOffset="9600" type="intro"/>
          <Marker startTimeOffset="0" endTimeOffset="800" type="intro"/>
          <Marker startTimeOffset="90000" endTimeOffset="95000" type="credits"/>
          <Chapter startTimeOffset="5000"/>
        </Video>"""))
    assert video.described == 1 and video.show == "8"
    assert video.subtitles == ("French",)
    assert video.chapters == (5000,)
    assert len(video.markers) == 3


def test_description_scan_rechecks_replaced_files_and_drops_removed_titles():
    section = SimpleNamespace(type="movie", title="Movies", key=2)
    server = Mock()
    server.library.sections.return_value = [section]
    cache = {"9": ["1", True], "2": ["1", False], "3": ["1", True]}
    server.query.side_effect = [
        fromstring('<MediaContainer><Video ratingKey="2" updatedAt="2" title="New"/>'
                   '<Video ratingKey="3" updatedAt="1" title="Old"/></MediaContainer>'),
        fromstring('<MediaContainer><Video ratingKey="2"><Media><Part>'
                   '<Stream streamType="2" visualImpaired="1"/></Part></Media></Video></MediaContainer>'),
    ]
    assert described_titles(server, cache, lambda: False, Mock()) == [(1, "New", "2"), (1, "Old", "3")]
    server.query.assert_called_with("/library/metadata/2")
    assert cache["2"] == ["2", True]


@pytest.mark.parametrize("kind, subtype, music", [
    ("movie", "", False), ("episode", "", False), ("album", "", True),
    ("playlist", "audio", True), ("collection", "movie", False),
])
def test_scoped_search(kind, subtype, music):
    item = SimpleNamespace(type=kind, subtype=subtype, playlistType=subtype)
    assert matches_scope(item, "music") is music
    assert matches_scope(item, "video") is not music


@pytest.fixture
def online():
    return OnlinePlex(SimpleNamespace(get_auth_token=lambda: "fake-secret", get_client_id=lambda: "client"))


def test_provider_boundaries(online):
    with pytest.raises(ValueError):
        online._get("vod", "https://example.org/")
    assert not online.web_url({"publicPagesURL": "https://watch.plex.tv.example.org/movie/title"})
    assert online.web_url({"publicPagesURL": "https://watch.plex.tv/movie/title?token=abc"}) == "https://watch.plex.tv/movie/title"
    media = {"protocol": "hls", "Part": [{"key": "/library/parts/one.m3u8"}]}
    assert online.live_url({"Media": [media]}).startswith("https://epg.provider.plex.tv/library/parts/one.m3u8?")
    assert not online.live_url({"Media": [dict(media, drm=True)]})
    assert not online.live_url({"Media": [dict(media, Part=[{"key": "//example.org/a.m3u8"}])]})


def test_free_search_and_pagination(online):
    movie = {"title": "Movie", "ratingKey": "1"}
    hit = [{"Metadata": movie}]
    online._get = Mock(return_value={"SearchResults": [
        {"id": "external", "SearchResult": hit}, {"id": "plex", "SearchResult": hit}
    ]})
    assert online.search("movie") == [movie]
    online._get.return_value = {"totalSize": 102, "Metadata": [movie]}
    assert online.titles({"key": "/library/sections/movies/all?type=1"}, 100) == ([movie], 101)
    assert online._get.call_args.kwargs["availabilityType"] == "free"
    assert online.titles({"key": "/library/metadata/1/children"}, 101) == ([movie], None)


def test_guide_filters_past_airings_and_deduplicates_midnight(online, monkeypatch):
    monkeypatch.setattr("plex_client.online.time.time", lambda: 100)
    online._get = Mock(return_value={"Metadata": [
        {"title": "Past", "Media": [{"beginsAt": 0, "endsAt": 100}]},
        {"title": "Current", "Media": [{"beginsAt": 100, "endsAt": 200}]},
    ]})
    assert online.guide({"gridKey": "abc"}) == [(100, 200, "Current", "")]
    assert online._get.call_count == 2
