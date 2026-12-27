# Plexible and Bellbuoy TV

Reviewed December 27, 2026. Bellbuoy's [public repository](https://github.com/rockoutloud11/Bellbuoy/tree/acefad5c8a2a70df6bc2e87df834019564907ed5) contained only README.md. The [1.0.37 portable release](https://github.com/rockoutloud11/Bellbuoy/releases/tag/v1.0.37) includes the detailed README.txt guide. This comparison uses that guide and release notes. It cannot establish how Bellbuoy implements features internally.

## What works in Plexible

- **Sign-in.** Browser authorization remains the default. File also offers a four-character link code. That option copies the code to the clipboard. New Windows sign-ins use the current user's Windows data protection. Older plain-text tokens still load. Other platforms retain the file-based token.
- **Server access.** Server discovery, server switching, retries, global search and per-server progress already existed. Remote video quality now offers a bitrate limit. The original-quality setting uses direct play first and asks Plex for an alternative if needed. VLC seeks on the full timeline.
- **Personal libraries.** The Plex menu adds video and music searches, Christmas title searches, watched state for movies and episodes, summary reading and a copyable Plex Web link. Ctrl+F keeps the combined search.
- **Video.** Shift+Enter opens audio, embedded subtitles and start position choices. Per-show audio preferences match track names. Described audio is preferred by default. The scanner checks movies and episodes in batches, caches results by account, server and update time and offers a full rescan. It lists episodes individually. Ctrl+K skips the active intro or credits marker. Automatic skipping applies only to intros. Chapters come from Plex.
- **Audio.** Albums and artists now use play queues. Shuffle starts a new shuffled queue. Repeat cycles between off, one item and queue. Ctrl+U inserts into an existing queue. Ctrl+Shift+U adds a movie, episode or track to a compatible editable Plex playlist or creates one. The volume and audio output selection persist.
- **Live TV.** Channel list, favorites, program guide, in-session reminders and channel switching work inside Plexible. Press Ctrl+D on a channel, Tab for details and Enter on a future program for a reminder. Delete cancels an entry in Reminders. The guide requests today's and tomorrow's UTC listings and presents the next 24 hours in local time. Unprotected HLS uses VLC. Channels needing Plex's web player use an embedded view.
- **Free movies and shows.** Plexible provides search, continue watching, featured collections, genres, pagination, seasons and episodes. Backspace returns to the previous list. Playback opens the official Plex page inside Plexible. Choose Watch Free in that view. Plex supplies its own ads, account prompts, controls and content protection. Close the player to return to the selected row.
- **Keyboard.** F1 lists the main window's shortcuts. The Plex menu shows the new commands. Existing transport shortcuts are preserved.

## Remaining differences and testing limits

- The embedded player can require a separate Plex web sign-in. It does not receive the app's token. Web playback depends on the platform web engine, licensing, title and region. Plexible's VLC keys, audio preferences, progress tracking and automatic next episode do not drive this view.
- VLC still switches streams between music tracks. Preparing the next item early and handling the end event shortens the pause. This does not guarantee sample-accurate gapless playback. Shuffle does not restore the original order mid-queue.
- No cross-service queues, global system hotkeys, custom sound cues, full seasonal hub aggregation, combined server and free catalog search or curated live TV rows. The description list lacks show grouping and badges throughout the tree. External subtitle files are excluded from pre-play options.
- Tested with the Windows source client, the required PlexAPI fork, a live Plex account and read-only server metadata. A silent two-track fixture exercised VLC audio selection, marker seeking and end handling. The embedded view loaded a real movie page and offered Watch Free. Protected video rendering, playback through ad breaks, actual gap duration, physical audio devices, remote bandwidth and NVDA/Braille output still need hands-on verification.

## GitHub implementation references

- [Python PlexAPI](https://github.com/pushingkarmaorg/python-plexapi/tree/faa3bdccfc61a9b19824c98553e0b9f5dbb58dd0/plexapi) defines queue creation, playlist changes, the visual impairment stream flag and both sign-in modes.
- [Plex for Kodi](https://github.com/plexinc/plex-for-kodi/tree/master/lib/_included_packages/plexnet), [Plex MPV Shim](https://github.com/iwalton3/plex-mpv-shim/blob/master/plex_mpv_shim/media.py) and [Plex TUI](https://github.com/so1omon563/plex-tui) distinguish server stream identifiers, player track positions and transcode parameters.
- [PlexAutoSkip](https://github.com/mdhiggins/PlexAutoSkip) and [PlexKodiConnect's multiple-marker report](https://github.com/croneter/PlexKodiConnect/issues/1859) informed handling of multiple independently timed markers.
- [KPTV FAST](https://github.com/kpirnie/kptv-fast/blob/HEAD/providers/plex_provider.py) identifies the hosted channel lineup. Plexible uses the signed-in account's real region.
- [Plex's React Lightning example](https://github.com/plexinc/react-lightning/blob/44095d108ccc0d8df0bf0976769bdee802600bc0/apps/react-lightning-example/src/api/useHubsData.ts), [Plex on Demand for Kodi](https://github.com/Breezyslasher/Kodi-Addons/blob/0a935d287396ede5844d2908da596304f7acdd82/plugin.video.plexondemand/lib/api.py) and [Pietato](https://github.com/frogCaller/Pietato/blob/HEAD/pitato/plexfree.py) helped identify the provider, search filters, continue-watching feed and show hierarchy. These are undocumented endpoints that can change.
- [Microsoft WebView2 feedback](https://github.com/MicrosoftEdge/WebView2Feedback/issues/4828) documents protected playback limitations. Successful page loading alone does not prove a given movie plays.

## Quick keyboard test

1. Press F1. Check that NVDA reads each shortcut and returns focus after Escape.
2. Select an episode and press Shift+Enter. Choose audio, subtitles and a starting position. Check that Ctrl+Shift+A announces elapsed time.
3. Open Live TV. Move down several channels. Press Ctrl+D and verify the guide matches the highlighted channel. Tab to its description.
4. Search Free movies and shows. Open a series, season and episode. Close the player and check that the selected episode remains highlighted.
