"""Bilibili live HTTP API, as used by the recorder.

Everything the recorder knows about Bilibili's endpoints lives in this module.
All endpoints are plain GETs on ``https://api.live.bilibili.com`` that answer
``{"code": 0, "message": ..., "data": {...}}``; a non-zero ``code`` is an error
(``-352`` is the risk-control rejection).

Notes verified against the live service in December 2026:

* None of the endpoints below need WBI signing yet. The two that blivedm used to
  rely on (``getInfoByRoom``, ``getDanmuInfo``) do, which is why danmaku is left
  entirely to blivedm.
* Stream quality is capped for anonymous clients: a request for 原画 (qn 10000)
  is answered with 超清 (qn 250) unless a logged-in ``SESSDATA`` cookie is sent,
  even though 10000 is listed as accepted.
* Stream URLs are signed and expire, so a URL is fetched right before each
  connection attempt and never cached.

Every request goes through a :class:`Pacer` shared by all rooms, so the recorder
never sends requests in quick succession no matter how many rooms it watches.
"""
import asyncio
import dataclasses
import logging
import random
from typing import Optional

import aiohttp

logger = logging.getLogger(__name__)

API_BASE = 'https://api.live.bilibili.com'
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/147.0.0.0 Safari/537.36'
)

QN_ORIGINAL = 10000
"""原画. Other common values: 400 蓝光, 250 超清, 150 高清, 80 流畅."""

LIVE_STATUS_OFFLINE = 0
LIVE_STATUS_LIVE = 1
LIVE_STATUS_CAROUSEL = 2
"""轮播: the room replays old videos. Not a live stream, so it is not recorded."""


class ApiError(Exception):
    """The API answered, but with an error code or an unusable payload."""


class Pacer:
    """Spaces requests out: consecutive ones are a random ``min_gap..max_gap`` seconds apart.

    One instance is shared by every room, so the spacing holds for the process as
    a whole. Callers queue up in arrival order.
    """

    def __init__(self, min_gap: float = 1.5, max_gap: float = 4.0):
        self.min_gap = min_gap
        self.max_gap = max_gap
        self._lock = asyncio.Lock()
        self._not_before = 0.0

    async def wait(self):
        async with self._lock:
            loop = asyncio.get_running_loop()
            delay = self._not_before - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            self._not_before = loop.time() + random.uniform(self.min_gap, self.max_gap)


@dataclasses.dataclass(frozen=True)
class RoomInfo:
    room_id: int
    """The real room ID. Config may hold the short ID; API calls want this one."""
    short_id: int
    uid: int
    """The streamer's user ID."""
    title: str
    live_status: int

    @property
    def is_live(self) -> bool:
        return self.live_status == LIVE_STATUS_LIVE


@dataclasses.dataclass(frozen=True)
class StreamInfo:
    urls: tuple
    """Equivalent FLV URLs on different CDN hosts, in the order the API prefers."""
    qn: int
    """The quality actually granted, which may be lower than the one requested."""
    qn_desc: str
    accept_qn: tuple
    """Qualities the room offers. If ``max(accept_qn) > qn`` the stream was capped."""
    source: str
    """Which endpoint produced this, for the log."""


class BilibiliLiveApi:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        pacer: Optional[Pacer] = None,
        base_url: str = API_BASE,
        timeout: float = 15,
    ):
        self._session = session
        self._pacer = pacer or Pacer()
        self._base_url = base_url.rstrip('/')
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _get(self, path: str, params: dict, referer_room: Optional[int] = None) -> dict:
        headers = {
            'User-Agent': USER_AGENT,
            'Referer': f'https://live.bilibili.com/{referer_room or ""}',
        }
        await self._pacer.wait()
        async with self._session.get(
            self._base_url + path, params=params, headers=headers, timeout=self._timeout
        ) as resp:
            if resp.status != 200:
                raise ApiError(f'{path}: HTTP {resp.status}')
            # Bilibili does not always label JSON as application/json.
            body = await resp.json(content_type=None)
        if not isinstance(body, dict) or body.get('code') != 0:
            code = body.get('code') if isinstance(body, dict) else None
            message = (body.get('message') or body.get('msg')) if isinstance(body, dict) else body
            raise ApiError(f'{path}: code={code} message={message}')
        data = body.get('data')
        if not isinstance(data, dict):
            raise ApiError(f'{path}: response has no data')
        return data

    async def get_room_info(self, room_id: int) -> RoomInfo:
        """``GET /room/v1/Room/get_info?room_id=<short or real id>``

        Used fields of ``data``: ``room_id`` (real ID), ``short_id``, ``uid``,
        ``title``, ``live_status`` (0 offline, 1 live, 2 轮播).
        """
        data = await self._get('/room/v1/Room/get_info', {'room_id': room_id}, room_id)
        try:
            return RoomInfo(
                room_id=int(data['room_id']),
                short_id=int(data.get('short_id') or 0),
                uid=int(data.get('uid') or 0),
                title=str(data['title']),
                live_status=int(data['live_status']),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise ApiError(f'get_info: unexpected payload ({e!r})') from e

    async def get_anchor_name(self, room_id: int) -> str:
        """``GET /live_user/v1/UserInfo/get_anchor_in_room?roomid=<real id>``

        ``data.info.uname`` is the streamer's display name.
        """
        data = await self._get('/live_user/v1/UserInfo/get_anchor_in_room', {'roomid': room_id}, room_id)
        try:
            return str(data['info']['uname'])
        except (KeyError, TypeError) as e:
            raise ApiError(f'get_anchor_in_room: unexpected payload ({e!r})') from e

    async def get_stream_info(self, room_id: int, qn: int = QN_ORIGINAL) -> StreamInfo:
        """FLV stream URLs for a live room: the current endpoint first, the legacy one as fallback."""
        try:
            return await self.get_stream_info_v2(room_id, qn)
        except (ApiError, aiohttp.ClientError, TimeoutError) as e:
            logger.warning('room=%s getRoomPlayInfo failed (%s), falling back to playUrl', room_id, e)
            return await self.get_stream_info_v1(room_id, qn)

    async def get_stream_info_v2(self, room_id: int, qn: int = QN_ORIGINAL) -> StreamInfo:
        """``GET /xlive/web-room/v2/index/getRoomPlayInfo``

        The endpoint the web player uses. Parameters:

        * ``room_id``: real room ID
        * ``protocol``: 0 = http_stream, 1 = http_hls (comma-separated list)
        * ``format``: 0 = flv, 1 = ts, 2 = fmp4
        * ``codec``: 0 = avc, 1 = hevc
        * ``qn``: wanted quality
        * ``platform=web``, ``ptype=8``

        Only HTTP-FLV with AVC is requested, because that is what gets written to
        disk unmodified. The answer nests as
        ``data.playurl_info.playurl.stream[].format[].codec[]``; each codec entry has
        ``current_qn``, ``accept_qn``, ``base_url`` and ``url_info[]``, and a full
        URL is ``url_info[i].host + base_url + url_info[i].extra``.
        ``playurl.g_qn_desc[]`` maps qn numbers to names.
        """
        data = await self._get('/xlive/web-room/v2/index/getRoomPlayInfo', {
            'room_id': room_id,
            'protocol': '0',
            'format': '0',
            'codec': '0',
            'qn': qn,
            'platform': 'web',
            'ptype': 8,
        }, room_id)
        try:
            playurl = (data.get('playurl_info') or {}).get('playurl')
            if not playurl:
                raise ApiError(f'getRoomPlayInfo: no playurl (live_status={data.get("live_status")})')
            qn_names = {q['qn']: q['desc'] for q in playurl.get('g_qn_desc') or ()}
            for stream in playurl.get('stream') or ():
                if stream.get('protocol_name') != 'http_stream':
                    continue
                for fmt in stream.get('format') or ():
                    if fmt.get('format_name') != 'flv':
                        continue
                    for codec in fmt.get('codec') or ():
                        if codec.get('codec_name') != 'avc':
                            continue
                        urls = tuple(
                            u['host'] + codec['base_url'] + u['extra'] for u in codec.get('url_info') or ()
                        )
                        if not urls:
                            continue
                        current_qn = int(codec['current_qn'])
                        return StreamInfo(
                            urls=urls,
                            qn=current_qn,
                            qn_desc=qn_names.get(current_qn, str(current_qn)),
                            accept_qn=tuple(codec.get('accept_qn') or ()),
                            source='getRoomPlayInfo',
                        )
        except (KeyError, TypeError, ValueError) as e:
            raise ApiError(f'getRoomPlayInfo: unexpected payload ({e!r})') from e
        raise ApiError('getRoomPlayInfo: no FLV/AVC stream offered')

    async def get_stream_info_v1(self, room_id: int, qn: int = QN_ORIGINAL) -> StreamInfo:
        """``GET /room/v1/Room/playUrl?cid=<real id>&qn=<qn>&platform=web``

        The legacy endpoint the recorder used from 2019 on; still answering.
        Used fields of ``data``: ``durl[].url`` (FLV URLs), ``current_qn``,
        ``quality_description[]`` (``qn``/``desc`` pairs of what the room offers).
        ``accept_quality`` and ``current_quality`` use an older numbering (4 = 原画)
        and are ignored.
        """
        data = await self._get('/room/v1/Room/playUrl', {
            'cid': room_id,
            'qn': qn,
            'platform': 'web',
            'otype': 'json',
        }, room_id)
        try:
            urls = tuple(d['url'] for d in data.get('durl') or ())
            if not urls:
                raise ApiError('playUrl: no stream URL')
            descriptions = {q['qn']: q['desc'] for q in data.get('quality_description') or ()}
            current_qn = int(data.get('current_qn') or 0)
            return StreamInfo(
                urls=urls,
                qn=current_qn,
                qn_desc=descriptions.get(current_qn, str(current_qn)),
                accept_qn=tuple(descriptions),
                source='playUrl',
            )
        except (KeyError, TypeError, ValueError) as e:
            raise ApiError(f'playUrl: unexpected payload ({e!r})') from e
