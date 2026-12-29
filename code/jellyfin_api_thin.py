class JellyfinApiThin:
    def __init__(self, data=None, *, host='', api_key='', user_id=''):
        from code.net_tools import requests_urllib

        self.req = requests_urllib
        if not data and not all([host, api_key, user_id]):
            raise ValueError('JellyfinApiThin: data or host api_key required')
        self.host = host.rstrip('/').split('/web/index')[0]
        self.api_key = api_key
        self.user_id = user_id
        if data:
            self.host = f"{data['scheme']}://{data['netloc']}"
            self.api_key = data['api_key']
            self.user_id = data.get('user_id', '')
        self.headers = {
            'Referer': f'{self.host}/web/index.html',
            'X-Emby-Authorization': f'MediaBrowser Client="JellyfinToLocalPlayer",Token="{self.api_key}"',
            'Authorization': f'MediaBrowser Client="JellyfinToLocalPlayer",Token="{self.api_key}"',
        }
        # Preserve the web client's device/session identity for playback reports.
        if data:
            self.headers.update(data.get('headers') or {})
            auth = self.headers.get('Authorization')
            if (data.get('headers') or {}).get('X-Emby-Authorization'):
                auth = data['headers']['X-Emby-Authorization']
            self.headers['X-Emby-Authorization'] = auth
            self.headers['Authorization'] = auth
            if data.get('device_id'):
                self.headers['X-Emby-Device-Id'] = data['device_id']

    def api_url(self, path):
        return f'{self.host}/{path.lstrip("/")}'

    def get(self, path, params=None, get_json=True, timeout=5):
        params = params or {'X-Emby-Token': self.api_key}
        params.update(
            {
                'X-Emby-Token': self.api_key,
                'Authorization': f'MediaBrowser Client="JellyfinApi",Token="{self.api_key}"',
            }
        )
        url = self.api_url(path)
        res = self.req(url, params=params, get_json=get_json, headers=self.headers, timeout=timeout)
        return res

    def get_playback_info(self, item_id, timeout=15):
        # For Jellyfin strm, media info can be scanned out during reporting; this should be the result produced by this request.
        res = self.get(f'Items/{item_id}/PlaybackInfo', timeout=timeout)
        return res

    def post(self, path, data, timeout=5, retry=5):
        return self.req(self.api_url(path), _json=data, method='POST',
                        headers=self.headers, timeout=timeout, retry=retry)

    def report_playback(self, data, position, method='playing', paused=False, timeout=5, retry=5):
        path = {
            'start': 'Sessions/Playing',
            'playing': 'Sessions/Playing/Progress',
            'end': 'Sessions/Playing/Stopped',
        }[method]
        payload = {
            'ItemId': data['item_id'],
            'MediaSourceId': data['media_source_id'],
            'PlaySessionId': data['play_session_id'],
            'PositionTicks': int(position * 10 ** 7),
        }
        if method != 'end':
            # Jellyfin uses IsPaused; Emby's EventName/PlaybackRate fields are not
            # part of Jellyfin's PlaybackProgressInfo contract.
            payload.update(IsPaused=paused, CanSeek=True, PlayMethod='DirectStream', RepeatMode='RepeatNone')
        self.post(path, payload, timeout=timeout, retry=retry)

    def get_resume_items(self):
        params = {
            'Fields': 'MediaStreams,PremiereDate,Path',
            'MediaTypes': 'Video',
            'Limit': '12',
        }
        res = self.get(f'Users/{self.user_id}/Items/Resume', params=params)
        return res
