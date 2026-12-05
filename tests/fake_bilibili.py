"""A local stand-in for the Bilibili API and a stream CDN, so tests never touch the real service."""
import asyncio
import contextlib

from aiohttp import web

ROOM_ID = 1000
SHORT_ID = 7


class FakeBilibili:
    def __init__(self):
        self.live = False
        self.title = 'test/title'
        self.info_code = 0
        self.v2_code = 0
        self.accept_qn = [10000, 250]
        self.qn_cap = 10000
        """Highest quality this client is allowed, e.g. 250 for an anonymous one."""
        self.qn_requests = []
        self.stream_paths = ['/stream/a.flv']
        self.failing_hosts = set()
        self.streams = {}
        """path -> async handler(request, response) that writes the stream body"""
        self.requests = []
        self.base_url = None
        self._runner = None

    @contextlib.asynccontextmanager
    async def running(self):
        app = web.Application()
        app.router.add_get('/room/v1/Room/get_info', self._get_info)
        app.router.add_get('/xlive/web-room/v2/index/getRoomPlayInfo', self._play_info_v2)
        app.router.add_get('/room/v1/Room/playUrl', self._play_url_v1)
        app.router.add_get('/stream/{name}', self._stream)
        # Stream handlers that hang on purpose must not hold up the shutdown.
        self._runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.base_url = f'http://127.0.0.1:{port}'
        try:
            yield self
        finally:
            await self._runner.cleanup()

    def count(self, path):
        return sum(1 for p in self.requests if p == path)

    async def _get_info(self, request):
        self.requests.append(request.path)
        if self.info_code != 0:
            return web.json_response({'code': self.info_code, 'message': str(self.info_code), 'data': None})
        return web.json_response({'code': 0, 'msg': 'ok', 'message': 'ok', 'data': {
            'room_id': ROOM_ID, 'short_id': SHORT_ID, 'uid': 42, 'title': self.title,
            'live_status': 1 if self.live else 0,
        }})

    async def _play_info_v2(self, request):
        self.requests.append(request.path)
        if self.v2_code != 0:
            return web.json_response({'code': self.v2_code, 'message': str(self.v2_code), 'data': None})
        requested = int(request.query['qn'])
        self.qn_requests.append(requested)
        # Like the real service: grant what was asked for, up to what this client is allowed.
        granted = max(q for q in self.accept_qn if q <= min(requested, self.qn_cap))
        return web.json_response({'code': 0, 'message': '0', 'data': {
            'room_id': ROOM_ID, 'live_status': 1,
            'playurl_info': {'playurl': {
                'g_qn_desc': [{'qn': 20000, 'desc': '4K'}, {'qn': 10000, 'desc': '原画'}, {'qn': 250, 'desc': '超清'}],
                'stream': [{'protocol_name': 'http_stream', 'format': [{'format_name': 'flv', 'codec': [{
                    'codec_name': 'avc', 'current_qn': granted, 'accept_qn': self.accept_qn,
                    'base_url': self.stream_paths[0],
                    'url_info': [
                        {'host': self.base_url.replace('127.0.0.1', h), 'extra': '?sign=x'}
                        # "127.0.0.1" and "localhost" stand in for two CDN hosts.
                        for h in ('127.0.0.1', 'localhost')
                    ],
                }]}]}],
            }},
        }})

    async def _play_url_v1(self, request):
        self.requests.append(request.path)
        return web.json_response({'code': 0, 'message': '0', 'data': {
            'current_qn': min(self.qn_cap, 10000),
            'quality_description': [{'qn': 10000, 'desc': '原画'}, {'qn': 250, 'desc': '超清'}],
            'durl': [{'url': self.base_url + p + '?sign=x', 'order': i + 1}
                     for i, p in enumerate(self.stream_paths)],
        }})

    async def _stream(self, request):
        host = request.host.split(':')[0]
        self.requests.append(f'{host}{request.path}')
        handler = self.streams.get(request.path)
        if handler is None or host in self.failing_hosts:
            return web.Response(status=404)
        response = web.StreamResponse(headers={'Content-Type': 'video/x-flv'})
        await response.prepare(request)
        with contextlib.suppress(ConnectionError, asyncio.CancelledError):
            await handler(request, response)
        return response


def sends(*chunks, then_hang=False, on_done=None):
    """A stream handler that writes the given chunks, then closes (or hangs)."""
    async def handler(request, response):
        for chunk in chunks:
            await response.write(chunk)
            await asyncio.sleep(0.01)
        if on_done is not None:
            on_done()
        if then_hang:
            await asyncio.sleep(3600)
    return handler
