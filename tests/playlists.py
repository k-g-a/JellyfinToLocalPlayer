"""Regression coverage for upstream #200 and failed mpv IPC startup."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from code import data_parser, players
from code.configs import configs


def item(index):
    path = f'/media/{index}.mkv'
    return {'Id': str(index), 'Name': str(index), 'Type': 'Movie', 'ProviderIds': {},
            'Path': path, 'RunTimeTicks': 1000 * 10**7,
            'MediaSources': [{'Id': f'source-{index}', 'Path': path,
                              'RunTimeTicks': 1000 * 10**7, 'MediaStreams': []}]}


def playback(index=259):
    main = item(index)
    return dict(scheme='http', netloc='jellyfin.test', api_key='token', user_id='user',
                device_id='device', play_session_id='session', headers={},
                mount_disk_mode=False, playlist_info=[{'Id': str(i)} for i in range(500)],
                main_ep_info=main, item_id=str(index), media_source_id=f'source-{index}',
                basename=f'{index}.mkv', media_title=f'{index}.mkv', file_path=main['Path'],
                media_path=f'http://jellyfin.test/{index}.mkv', stream_url=f'http://jellyfin.test/{index}.mkv',
                is_strm=False, is_http_source=False, strm_direct=False, is_http_direct_strm=False,
                sub_file=None, sub_inner_idx=None, total_sec=1000, start_sec=0)


class PlaylistTests(unittest.TestCase):
    def setUp(self):
        original = configs.raw
        configs.raw = copy.deepcopy(original)
        configs.raw['dev']['media_title_translate'] = ''
        self.addCleanup(setattr, configs, 'raw', original)

    def test_selected_item_beyond_200_and_server_order(self):
        data = playback()
        # Jellyfin need not return Items in the requested Ids order.
        response = {'Items': [item(i) for i in reversed(range(259, 459))]}
        with patch.object(data_parser, 'requests_urllib', return_value=response) as request:
            episodes = data_parser.list_episodes(data)
        ids = request.call_args.kwargs['params']['Ids'].split(',')
        self.assertEqual(ids, [str(i) for i in range(259, 459)])
        self.assertEqual([ep['item_id'] for ep in episodes], ids)
        mpv = Mock(is_iina=False)
        mpv.command.return_value = []
        with patch.object(players.threading, 'Thread'):
            playlist = players.playlist_add_mpv(mpv, data, episodes)
        self.assertEqual(len(playlist), 200)
        self.assertTrue(playlist[data['media_title']]['is_start_file'])

    def test_playlist_at_end_and_numeric_ids(self):
        data = playback(499)
        data['item_id'] = 499
        with patch.object(data_parser, 'requests_urllib', return_value={'Items': [item(499)]}) as request:
            episodes = data_parser.list_episodes(data)
        self.assertEqual(request.call_args.kwargs['params']['Ids'], '499')
        self.assertEqual(len(episodes), 1)

    def test_missing_selected_id_falls_back_to_current_without_request(self):
        data = playback(999)
        with patch.object(data_parser, 'requests_urllib') as request:
            episodes = data_parser.list_episodes(data)
        request.assert_not_called()
        self.assertEqual(episodes, [data])

    def test_empty_server_response_keeps_current_playback(self):
        data = playback()
        with patch.object(data_parser, 'requests_urllib', return_value={'Items': []}):
            self.assertEqual(data_parser.list_episodes(data), [data])

    def test_mpv_missing_current_item_keeps_monitoring_and_skips_loading(self):
        data = playback()
        other = {**data, 'basename': 'other.mkv', 'media_title': 'other.mkv'}
        mpv = Mock(is_iina=False)
        mpv.command.return_value = []
        with patch.object(players.threading, 'Thread') as thread:
            result = players.playlist_add_mpv(mpv, data, [other])
        self.assertEqual(result, {data['media_title']: data})
        self.assertTrue(data['is_start_file'])
        thread.assert_not_called()

    def test_mpv_ipc_failure_does_not_restore_speed_or_send_commands(self):
        players.mpv_play_speed['movie'] = 1.5
        self.addCleanup(players.mpv_play_speed.pop, 'movie')
        with patch.object(players, 'get_pipe_or_port_str', return_value='test-pipe'), \
                patch.object(players.subprocess, 'Popen', return_value=Mock(pid=1)), \
                patch.object(players, 'activate_window_by_pid'), \
                patch.object(players, 'init_player_instance', return_value=None):
            result = players.mpv_player_start(['mpv', 'file.mkv'], media_title='movie', data={})
        self.assertEqual(result, {'mpv': None})


if __name__ == '__main__':
    unittest.main(verbosity=2)
