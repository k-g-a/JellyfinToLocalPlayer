# Selective upstream fixes, December 2026

These changes are adapted from [kjtsune/embyToLocalPlayer](https://github.com/kjtsune/embyToLocalPlayer),
principally [221bc6c](https://github.com/kjtsune/embyToLocalPlayer/commit/221bc6c90fe7accd9d547771c8308cf6bfe88f97)
and [128c56c](https://github.com/kjtsune/embyToLocalPlayer/commit/128c56cdfbd4f02deb7404f7f45d921e53167d5e).
The reporting rationale below is inferred from the code changes; that refactoring has no linked bug report
explaining the author's motivation.

## Live reporting

The old loop read positions from another polling thread, omitted pause state, stopped reporting after a
three-minute pause, and advanced its bookkeeping even after HTTP failure. On episode transitions it marked
an end report successful without knowing whether the request succeeded. Shutdown cleared the position map
while live reporting could still be using it. Final reporting could overlap with live requests and repeat
start/stop reports; the twenty-second short-play filter could also leave an already opened live session
without its final stop.

Upstream improves this by sending pause/resume information, tracking successful start/end requests,
retrying failed starts, and waiting for the live loop before final reporting. However, the new lifecycle
flags are consumed by its Emby final-reporting path only. Its Jellyfin path still checks the obsolete
`update_success` flag. Its shutdown wait polls for up to thirty seconds and then proceeds even on timeout,
while an individual HTTP operation can exceed that wait through retries. A literal backport would not
fully solve Jellyfin's lifecycle/report ordering problems.

Our adaptation keeps the useful design and specializes it:

- `JellyfinApiThin.report_playback` builds the canonical Jellyfin request for live and final reports.
  Both preserve the supplied authentication/device identity and selected media source.
- `PlaybackFeedback` owns the live lifecycle per playback manager. Only acknowledged HTTP requests
  advance start/end state. A failed previous stop is retried before starting the next item. Revisiting
  an episode starts a fresh lifecycle.
- The poller samples position/pause/speed directly from mpv and rejects samples split by a title change.
  Zero is a valid position. The existing position monitor supplies the latest previous-episode position
  when reporting a transition.
- Pause/resume, rate changes and large seeks trigger a report on the next five-second poll. A twenty-second
  wall-clock heartbeat continues during long pauses. This improves reported session state and freshness;
  it does not increase the underlying player's timing resolution.
- An event wakes shutdown immediately. A lock serializes in-flight HTTP work with final reporting;
  the closed worker rejects delayed IPC samples. Live HTTP requests use one attempt with a three-second
  timeout, then retry on a later poll. Final reporting retains the normal HTTP retry policy.
- Final reporting consumes the same lifecycle flags, avoids repeating acknowledged start/end requests,
  and closes even short/zero-position sessions for which live startup was attempted. The existing final
  two-second resume adjustment and non-live short-play filter are retained.
- `[jellyfin] update_progress = no` disables live reporting too. Unknown runtime, ISO and HLS guards remain.

[Jellyfin's PlaybackProgressInfo](https://github.com/jellyfin/jellyfin/blob/master/MediaBrowser.Model/Session/PlaybackProgressInfo.cs)
accepts `IsPaused`, but does not define Emby's `EventName` or `PlaybackRate` fields. We use pause state and
position rather than copying those unsupported fields. Speed is used locally for seek detection.

Live reporting still requires mpv IPC (including mpv.net) and the existing playlist-manager path.
MPC-HC/MPC-BE use `stop_sec_mpc` to accumulate positions and report on close. They benefit from shared
request formatting/identity preservation but receive no live-reporting implementation in this change.
The separation of player sampling, HTTP formatting and lifecycle state makes the adaptation easier to
test and maintain than the old single loop; this is an engineering assessment, not evidence of field reliability.

Tests cover state changes, failed requests, episode transitions/revisits, shutdown races, short playback,
Jellyfin payloads and the MPC fallback. Real playback against a running Jellyfin server remains a manual
Windows check. An HTTP timeout cannot prove whether the server received a request, so retrying an
unacknowledged report can still repeat it; acknowledged reports are the ones we can safely deduplicate.

## Playlists and mpv startup

[Upstream #200](https://github.com/kjtsune/embyToLocalPlayer/issues/200) identifies the large-playlist crash:
only the first 200 IDs were fetched even when the selected item was later in the list. mpv then subtracted
from a missing current index, aborting playlist construction and subsequent monitoring/reporting.

We fetch the selected item plus up to 199 following items, retain requested ordering even if the server
reorders its response, and fall back to the currently playing file when the ID or server data is missing.
mpv also has an independent missing-current guard, so omitted or filtered server items cannot reproduce
the crash. The injector still sends an empty explicit playlist; this repairs the retained backend path
without adding playlist/shuffle UI support.

The mpv IPC-startup guard from upstream 221bc6c is also retained: failed IPC initialization must not attempt
speed restoration or additional commands. No player-lifetime change (`--idle=once`) or Lua-dependent intro
memory is introduced.

## Trakt and omitted changes

[6406161](https://github.com/kjtsune/embyToLocalPlayer/commit/640616141b165209811b283b01285c84b74e24eb)
reduces proactive Trakt refresh from seven days before expiry to one day. Tokens with several days left
can be reused rather than refreshed on every startup. Existing expiry-based refresh remains intact.

Our existing multi-instance ports, callbacks, local URL encoding and CORS support are preserved. The
Windows PATH fix was already backported. Emby/Plex/Bangumi-specific changes, unrestricted URL re-quoting,
and Emby-only `CanDownload` checks are excluded.
