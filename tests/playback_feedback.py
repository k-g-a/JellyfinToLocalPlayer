"""Live/final reporting regressions without a running player or Jellyfin."""
import copy
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from code import net_tools, player_manager, players
from code.configs import configs
from code.jellyfin_api_thin import JellyfinApiThin
from code.playback_feedback import PlaybackFeedback


def episode(name='a'):
    return dict(scheme='https', netloc='jellyfin.test', api_key='token', user_id='user',
                headers={'Authorization': 'MediaBrowser Client="Web", Token="token", DeviceId="device"'},
                device_id='device', play_session_id='session', item_id=name, media_source_id=f'source-{name}',
                file_path=f'/media/{name}.mkv', basename=f'{name}.mkv', media_title=name,
                total_sec=1000, start_sec=0, sub_file=None, order=0)


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        raw = configs.raw
        configs.raw = copy.deepcopy(raw)
        configs.raw['jellyfin']['update_progress'] = 'yes'
        configs.raw['dev']['playing_feedback_host'] = 'jellyfin.test'
        configs.raw['trakt']['enable_host'] = ''
        configs.raw['simkl']['enable_host'] = ''
        self.addCleanup(setattr, configs, 'raw', raw)
        self.clock = patch('code.playback_feedback.time.monotonic', return_value=0).start()
        self.addCleanup(patch.stopall)
        self.api = Mock()
        self.feedback = PlaybackFeedback(self.api)
        self.a, self.b = episode('a'), episode('b')

    def update(self, time, key, ep, position, paused=False, speed=1, **kwargs):
        self.clock.return_value = time
        self.feedback.update(key, ep, position, paused, speed, **kwargs)

    def methods(self):
        return [(call.args[0]['item_id'], call.args[2])
                for call in self.api.report_playback.call_args_list]

    def test_zero_start_pause_resume_seek_rate_change_and_heartbeat(self):
        self.update(0, 'a', self.a, 0)
        self.update(1, 'a', self.a, 1)
        self.update(5, 'a', self.a, 5, paused=True)
        self.update(6, 'a', self.a, 5)
        self.update(7, 'a', self.a, 6, speed=2)
        self.update(8, 'a', self.a, 300, speed=2)
        self.update(28, 'a', self.a, 340, speed=2)
        self.assertEqual(self.methods(), [('a', 'start')] + [('a', 'playing')] * 5)
        self.assertTrue(self.api.report_playback.call_args_list[1].kwargs['paused'])
        self.assertEqual(self.api.report_playback.call_args_list[-1].args[1], 340)

    def test_long_pause_keeps_session_alive(self):
        self.update(0, 'a', self.a, 42, paused=True)
        self.update(200, 'a', self.a, 42, paused=True)
        self.assertEqual(self.methods(), [('a', 'start'), ('a', 'playing')])
        self.assertTrue(self.api.report_playback.call_args.kwargs['paused'])

    def test_failed_start_is_not_acknowledged_and_retries_before_progress(self):
        self.api.report_playback.side_effect = [ConnectionError(), None]
        self.update(0, 'a', self.a, 0)
        self.assertFalse(self.a['realtime_data'].get('start'))
        self.update(5, 'a', self.a, 5)
        self.assertTrue(self.a['realtime_data']['start'])
        self.assertEqual(self.methods(), [('a', 'start'), ('a', 'start')])

    def test_failed_stop_retries_before_next_episode_start(self):
        self.api.report_playback.side_effect = [None, ConnectionError(), None, None]
        self.update(0, 'a', self.a, 42)
        self.update(5, 'b', self.b, 0, previous_positions={'a': 900})
        self.assertFalse(self.a['realtime_data']['end'])
        self.assertNotIn('realtime_data', self.b)
        self.update(10, 'b', self.b, 5, previous_positions={'a': 900})
        self.assertEqual(self.methods(), [('a', 'start'), ('a', 'end'), ('a', 'end'), ('b', 'start')])
        self.assertEqual(self.api.report_playback.call_args_list[2].args[1], 900)
        self.assertTrue(self.a['realtime_data']['end'])

    def test_failed_progress_does_not_advance_acknowledged_state(self):
        self.api.report_playback.side_effect = [None, ConnectionError(), None]
        self.update(0, 'a', self.a, 42)
        self.update(5, 'a', self.a, 47, paused=True)
        self.update(10, 'a', self.a, 47, paused=True)
        self.assertEqual(self.methods(), [('a', 'start'), ('a', 'playing'), ('a', 'playing')])

    def test_revisit_resets_old_stop_acknowledgement_even_if_start_fails(self):
        self.update(0, 'a', self.a, 42)
        self.update(5, 'b', self.b, 0)
        self.api.report_playback.side_effect = [None, ConnectionError(), None]
        self.update(10, 'a', self.a, 0)
        self.assertFalse(self.a['realtime_data'].get('end'))
        self.update(15, 'a', self.a, 5)
        self.assertTrue(self.a['realtime_data']['start'])
        self.assertEqual(self.methods()[-3:], [('b', 'end'), ('a', 'start'), ('a', 'start')])

    def test_close_serializes_inflight_report_and_rejects_late_samples(self):
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()

        def send(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(2))

        self.api.report_playback.side_effect = send
        worker = threading.Thread(target=self.feedback.update, args=('a', self.a, 42, False, 1))
        worker.start()
        self.assertTrue(entered.wait(2))
        closer = threading.Thread(target=lambda: (self.feedback.close(), closed.set()))
        closer.start()
        try:
            self.assertTrue(self.feedback.stopped.wait(2))
            self.assertFalse(closed.wait(.03))
        finally:
            release.set()
            worker.join(2)
            closer.join(2)
        self.assertTrue(closed.is_set())
        self.assertTrue(self.a['realtime_data']['start'])
        self.feedback.update('a', self.a, 99, False, 1)
        self.assertEqual(self.methods(), [('a', 'start')])

    def test_jellyfin_payload_and_identity_are_shared_by_live_and_final(self):
        api = JellyfinApiThin(self.a)
        api.req = Mock()
        api.report_playback(self.a, 12.5, paused=True)
        call = api.req.call_args
        self.assertEqual(call.args[0], 'https://jellyfin.test/Sessions/Playing/Progress')
        self.assertEqual(call.kwargs['_json']['PositionTicks'], 125000000)
        self.assertTrue(call.kwargs['_json']['IsPaused'])
        self.assertEqual(call.kwargs['_json']['MediaSourceId'], 'source-a')
        self.assertEqual(call.kwargs['headers']['X-Emby-Authorization'], self.a['headers']['Authorization'])
        self.assertEqual(call.kwargs['headers']['X-Emby-Device-Id'], 'device')

    def test_live_then_final_has_no_duplicate_start_or_stop(self):
        data = self.a
        with patch.object(net_tools, 'requests_urllib') as request, \
                patch.object(player_manager.threading, 'Thread'):
            manager = player_manager.PlayerManager(data, player_name='mpv')
            manager.playlist_data = {'a': self.a, 'b': self.b}
            manager.feedback.update('a', self.a, 42, False, 1)
            manager.feedback.update('b', self.b, 0, False, 1, previous_positions={'a': 999})
            manager.playlist_time = {'a': 999, 'b': 5}
            manager.update_playback_for_eps()
        paths = [call.args[0].rsplit('/', 1)[-1] for call in request.call_args_list]
        self.assertEqual(paths, ['Playing', 'Stopped', 'Playing', 'Stopped'])
        self.assertEqual(request.call_args.kwargs['_json']['PositionTicks'], 5 * 10**7)

    def test_short_failed_start_and_zero_position_still_receive_final_fallback(self):
        for position in (0, 5):
            with self.subTest(position=position), patch.object(net_tools, 'requests_urllib') as request, \
                    patch.object(player_manager.threading, 'Thread'):
                data = episode()
                data['realtime_data'] = {'attempted': True}
                manager = player_manager.PlayerManager(data, player_name='mpv')
                manager.playlist_data = {'a': data}
                manager.playlist_time = {'a': position}
                manager.update_playback_for_eps()
                self.assertEqual(request.call_count, 2)

    def test_live_zero_sample_is_finalized_when_monitor_has_no_samples(self):
        with patch.object(net_tools, 'requests_urllib') as request, \
                patch.object(player_manager.threading, 'Thread'):
            manager = player_manager.PlayerManager(self.a, player_name='mpv')
            manager.playlist_data = {'a': self.a}
            manager.feedback.update('a', self.a, 0, False, 1)
            manager.update_playback_for_eps()
        self.assertEqual(request.call_count, 2)
        self.assertTrue(request.call_args.args[0].endswith('/Stopped'))
        self.assertEqual(request.call_args.kwargs['_json']['PositionTicks'], 0)

    def test_mpv_monitor_keeps_zero_position(self):
        mpv = Mock()
        mpv.command.side_effect = ['a', 0, 1, OSError('closed')]
        with patch.object(players.time, 'sleep'), \
                patch.object(players, 'prefetch_data', {'stop_sec_dict': {}}):
            positions, _ = players.stop_sec_mpv(mpv, stop_sec_only=False)
        self.assertEqual(positions, {'a': 0})

    def test_mpc_collects_final_position_without_live_reports(self):
        with patch.object(net_tools, 'requests_urllib') as request, \
                patch.object(player_manager.threading, 'Thread'), \
                patch.dict(player_manager.stop_sec_func_dict,
                           {'mpc': Mock(return_value=({'a': 980}, {'a': 1000}))}):
            manager = player_manager.PlayerManager(self.a, player_name='mpc')
            manager.playlist_data = {'a': self.a}
            manager.realtime_playing_feedback_loop()
            request.assert_not_called()
            manager.update_playlist_time_loop()
            manager.update_playback_for_eps()
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args.kwargs['_json']['PositionTicks'], 978 * 10**7)
        self.assertNotIn('realtime_data', self.a)

    def test_disabled_reporting_and_unknown_runtime_do_not_start_live_session(self):
        for disabled in (True, False):
            with self.subTest(disabled=disabled), patch.object(net_tools, 'requests_urllib') as request:
                data = episode()
                configs.raw['jellyfin']['update_progress'] = 'no' if disabled else 'yes'
                if not disabled:
                    data['total_sec'] = 86400
                manager = player_manager.PlayerManager(data, player_name='mpv')
                manager.player_kwargs = {'mpv': Mock()}
                manager.realtime_playing_feedback_loop()
                request.assert_not_called()

    def test_poller_discards_transition_sample_and_accepts_paused_zero(self):
        with patch.object(net_tools, 'requests_urllib') as request:
            manager = player_manager.PlayerManager(self.a, player_name='mpv')
            mpv = Mock()
            mpv.command.side_effect = [
                'a', 999, 1, False, 'b',  # title changed during this sample
                'a', 0, 1, True, 'a',
                OSError('player closed'),
            ]
            manager.player_kwargs = {'mpv': mpv}
            manager.playlist_data = {'a': self.a}
            with patch.object(manager.feedback.stopped, 'wait', return_value=False):
                manager.realtime_playing_feedback_loop()
        request.assert_called_once()
        payload = request.call_args.kwargs['_json']
        self.assertEqual(payload['PositionTicks'], 0)
        self.assertTrue(payload['IsPaused'])

    def test_cleanup_closes_feedback_when_player_monitor_fails(self):
        manager = player_manager.PlayerManager(self.a, player_name='mpv')
        with patch.object(manager, '_collect_playlist_time', side_effect=RuntimeError('IPC failed')):
            with self.assertRaises(RuntimeError):
                manager.update_playlist_time_loop()
        self.assertTrue(manager.feedback.stopped.is_set())


if __name__ == '__main__':
    unittest.main(verbosity=2)
