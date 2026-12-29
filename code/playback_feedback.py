"""mpv live-report lifecycle, adapted from kjtsune/embyToLocalPlayer@221bc6c.

One instance belongs to one playback manager. Acknowledged start/end reports are
shared with final reporting through each episode's realtime_data dictionary.
"""
import threading
import time

from code.configs import MyLogger

logger = MyLogger()


class PlaybackFeedback:
    interval = 20

    def __init__(self, api):
        self.api = api
        self.stopped = threading.Event()
        self.positions = {}
        self._lock = threading.Lock()
        self._key = None
        self._episode = None
        self._position = 0
        self._reported_position = 0
        self._reported_at = 0
        self._paused = False
        self._speed = 1

    def close(self):
        # Wake the poller and wait only for an in-flight HTTP report. IPC reads
        # happen outside the lock; a delayed IPC reply cannot report after close.
        self.stopped.set()
        with self._lock:
            pass

    def _send(self, episode, position, method, paused=False):
        try:
            # Retry on the next poll rather than blocking shutdown with urllib's
            # default five attempts plus an additional sleep on failure.
            self.api.report_playback(episode, position, method, paused=paused, timeout=3, retry=1)
            return True
        except Exception:
            logger.info(f'live playback {method} report failed; will retry')
            return False

    def update(self, key, episode, position, paused, speed, previous_positions=None):
        with self._lock:
            if self.stopped.is_set():
                return
            self.positions[key] = position
            now = time.monotonic()
            previous = self._episode
            if key != self._key or (previous and previous['realtime_data'].get('end')):
                if previous and not previous['realtime_data'].get('end'):
                    previous_position = (previous_positions or {}).get(self._key, self._position)
                    if previous_position is None:
                        previous_position = self._position
                    if not self._send(previous, previous_position, 'end'):
                        return
                    previous['realtime_data']['end'] = True
                self._key, self._episode = None, None
                # A revisit starts a new lifecycle. Even an unacknowledged start
                # needs final fallback (the server may have received the POST).
                episode['realtime_data'] = {'attempted': True}
                if not self._send(episode, position, 'start', paused):
                    return
                episode['realtime_data'].update(start=True, end=False)
                self._key, self._episode = key, episode
            else:
                self._position = position
                elapsed = now - self._reported_at
                expected = 0 if self._paused else elapsed * self._speed
                seeked = abs(position - self._reported_position - expected) > 5
                changed = paused != self._paused or speed != self._speed
                if not changed and not seeked and elapsed < self.interval:
                    return
                if not self._send(episode, position, 'playing', paused):
                    return
            self._position = self._reported_position = position
            self._reported_at, self._paused, self._speed = now, paused, speed
