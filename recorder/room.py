"""One room: wait for it to go live, record the stream and its danmaku, repeat.

Each room is a single asyncio task. While it runs it owns:

* one HTTP session, used for the API, the stream download and danmaku alike, so
  all three share the same login cookies (see :mod:`recorder.cookies`);
* optionally one danmaku connection, open the whole time. Its records go to a
  ``.lar`` file only while a recording is in progress, and its ``LIVE`` notice
  wakes the poll loop so the start of a stream is not missed between polls.

The login is looked up again before every recording and whenever
:mod:`recorder.watch` reports a change. HTTP requests use the new cookies at
once. The danmaku connection is tied to the account it authenticated with, so
it is reconnected when that would get it a login it does not have (see
:func:`danmaku_needs_reconnect`).

A recording is one HTTP response written to one ``.flv`` file. When the response
ends, for whatever reason, the room is checked again; if it is still live a new
file is started. Files are never appended to or overwritten.
"""
import asyncio
import collections
import concurrent.futures
import contextlib
import dataclasses
import logging
import os
import random
import time
from typing import Optional

import aiohttp
import blivedm

from . import api as bili
from . import lar
from .config import RoomConfig
from .cookies import LOGIN_COOKIE, CookieSource

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Timings:
    """Every wait in the recorder, in seconds. Tests shrink them."""
    connect_timeout: float = 15
    stall_timeout: float = 30
    """A stream that delivers nothing for this long is treated as ended."""
    poll_jitter: float = 0.1
    """Poll intervals vary by this fraction either way, so polls are not strictly periodic."""
    after_recording: tuple = (3, 6)
    """Pause before re-checking a room whose stream just ended."""
    retry_first: float = 10
    """Delay after the first failure. It doubles with every further one."""
    retry_max: float = 300
    live_notice_settle: tuple = (2, 4)
    """Pause between a LIVE notice and the status check, to let the API catch up."""
    live_notice_followups: tuple = (10, 20, 30)
    """Further checks after a LIVE notice while the API still says offline."""
    danmaku_reconnect: tuple = (3, 10, 120)
    """First delay, increment and ceiling for reconnecting a dropped danmaku socket."""
    danmaku_restart_first: float = 60
    """Delay before restarting a danmaku client that gave up. Doubles, up to the ceiling."""
    danmaku_restart_max: float = 900
    restart_delay: float = 30
    """Delay before a room that hit an unexpected error is set up again."""
    flush_bytes: int = 1 << 20
    flush_interval: float = 2
    """Stream data is handed to the disk when either limit is reached."""


def sanitize_title(title: str, max_bytes: int = 180) -> str:
    """Make a room title safe to use inside a file name."""
    cleaned = ''.join('-' if c in '/\\' else c for c in title if c.isprintable()).strip()
    while len(cleaned.encode('utf-8')) > max_bytes:
        cleaned = cleaned[:-1]
    return cleaned


def recording_base(saving_path: str, room_id: int, title: str, now: Optional[float] = None) -> str:
    """Path without extension for a new recording: ``<dir>/<YYYYmmdd_HHMM>_<room>_<title>``.

    If files with that name exist (a second recording within the same minute),
    ``_2``, ``_3``, ... is appended.
    """
    stamp = time.strftime('%Y%m%d_%H%M', time.localtime(now))
    base = os.path.join(saving_path, f'{stamp}_{room_id}_{sanitize_title(title)}')
    candidate, n = base, 1
    while os.path.exists(candidate + '.flv') or os.path.exists(candidate + '.lar'):
        n += 1
        candidate = f'{base}_{n}'
    return candidate


def danmaku_needs_reconnect(uid: Optional[int], tried: str, cookies) -> bool:
    """Whether a danmaku connection should be rebuilt for a new set of login cookies.

    :param uid: the account the connection authenticated as: 0 for anonymous,
        ``None`` while it is still setting up.
    :param tried: the ``SESSDATA`` it was set up with ('' for none).
    :param cookies: the login cookies now in effect.

    Reconnecting costs a second or two of danmaku and a few API requests, so it
    only happens when there is something to gain:

    * an anonymous connection (never logged in, or set up with a login that had
      expired) reconnects when a login it has not tried yet turns up;
    * a logged-in connection reconnects only for a different account. A renewed
      cookie of the same account changes nothing for a connection that is
      already authenticated, and a login that went away is no reason to give up
      a connection that still works.
    """
    sessdata = cookies[LOGIN_COOKIE].value if LOGIN_COOKIE in cookies else ''
    if not sessdata or sessdata == tried or uid is None:
        return False
    if uid == 0:
        return True
    # The browser and cookie files name the account; a bare SESSDATA from the config does not.
    account = cookies['DedeUserID'].value if 'DedeUserID' in cookies else ''
    return bool(account) and account != str(uid)


class _RoomLog(logging.LoggerAdapter):
    def process(self, msg, kwargs):
        return f'[直播间: {self.extra["recorder"].room_id}] {msg}', kwargs


class StreamUnavailable(Exception):
    """A stream URL did not deliver any data."""


class RoomRecorder:
    def __init__(
        self,
        cfg: RoomConfig,
        pacer: Optional[bili.Pacer] = None,
        cookie_source: Optional[CookieSource] = None,
        timings: Timings = Timings(),
        api_base: str = bili.API_BASE,
    ):
        self.cfg = cfg
        self.room_id = cfg.room_id
        """Shown in the log and in file names. Replaced by the real room ID once known."""
        self.log = _RoomLog(logger, {'recorder': self})
        self._pacer = pacer or bili.Pacer()
        self._cookie_source = cookie_source or CookieSource()
        self._cookie_names = set()
        self._cookie_description: Optional[str] = None
        self._sessdata = ''
        self._t = timings
        self._api_base = api_base

        if not os.path.isdir(cfg.saving_path):
            self.log.warning('保存目录不存在，正在创建: %s', cfg.saving_path)
            os.makedirs(cfg.saving_path, exist_ok=True)

        self._session: Optional[aiohttp.ClientSession] = None
        self._api: Optional[bili.BilibiliLiveApi] = None
        self._wake = asyncio.Event()
        self._followups = collections.deque()
        self._recording = False

        self._handler: Optional[lar.LarHandler] = None
        self._client: Optional[blivedm.BLiveClient] = None
        self._danmaku_closing = False
        self._danmaku_started_at = 0.0
        self._danmaku_failures = 0
        self._danmaku_restart_handle: Optional[asyncio.TimerHandle] = None
        self._danmaku_sessdata = ''
        self._danmaku_reconnect: Optional[asyncio.Task] = None

    @property
    def login_description(self) -> Optional[str]:
        """Where the login in use comes from, as shown in the log. ``None`` before the first lookup."""
        return self._cookie_description

    # ------------------------------------------------------------------ lifecycle

    async def run(self, start_delay: float = 0):
        """Watch the room until cancelled. An unexpected error rebuilds everything and carries on."""
        await asyncio.sleep(start_delay)
        while True:
            try:
                await self._run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.log.exception('监听出错，%d 秒后重新开始', self._t.restart_delay)
            await asyncio.sleep(self._t.restart_delay)

    async def _run_once(self):
        async with contextlib.AsyncExitStack() as stack:
            # trust_env: honour HTTP(S)_PROXY and friends, like any command line tool.
            self._session = await stack.enter_async_context(aiohttp.ClientSession(
                trust_env=True,
                # Send cookie values exactly as the browser stored them.
                cookie_jar=aiohttp.CookieJar(quote_cookie=False),
            ))
            self._cookie_names = set()
            self._cookie_description = None
            self._sessdata = ''
            await self._apply_cookies()
            self._api = bili.BilibiliLiveApi(
                self._session, self._pacer, self._api_base, timeout=self._t.connect_timeout
            )
            if self.cfg.capture_danmaku:
                self._start_danmaku()
                stack.push_async_callback(self._stop_danmaku)
            await self._monitor()

    async def refresh_login(self):
        """Look the login up again now. Called when something suggests it changed."""
        if self._session is not None and not self._session.closed:
            await self._apply_cookies()

    async def _apply_cookies(self):
        """Put the room's login cookies into the session. Called again before every recording,
        because browser cookies get renewed and a login may appear or disappear while we run."""
        cookies, description = await self._cookie_source.for_room(self.cfg)
        stale = self._cookie_names - set(cookies)
        if stale:
            self._session.cookie_jar.clear(lambda morsel: morsel.key in stale)
        self._session.cookie_jar.update_cookies(cookies)
        self._cookie_names = set(cookies)
        sessdata = cookies[LOGIN_COOKIE].value if LOGIN_COOKIE in cookies else ''
        if description != self._cookie_description:
            self.log.info('登录信息: %s', description)
            self._cookie_description = description
        elif sessdata != self._sessdata:
            self.log.info('登录信息已更新: %s', description)
        self._sessdata = sessdata

        client = self._client
        if client is not None and danmaku_needs_reconnect(client.uid, self._danmaku_sessdata, cookies):
            # Remember it even if the reconnect fails: one attempt per login is enough.
            self._danmaku_sessdata = sessdata
            if self._danmaku_reconnect is None or self._danmaku_reconnect.done():
                self._danmaku_reconnect = asyncio.create_task(self._reconnect_danmaku())

    # ------------------------------------------------------------------ polling

    async def _monitor(self):
        failures = 0
        while True:
            try:
                info = await self._api.get_room_info(self.cfg.room_id)
                self.room_id = info.room_id
                if info.is_live:
                    if await self._record(info):
                        failures = 0
                        delay = random.uniform(*self._t.after_recording)
                    else:
                        failures += 1
                        delay = self._retry_delay(failures)
                        self.log.warning('没有录到数据，%d 秒后重试', delay)
                else:
                    failures = 0
                    self.log.info('等待开播')
                    delay = self._idle_delay()
            except (bili.ApiError, aiohttp.ClientError, OSError) as e:
                failures += 1
                delay = self._retry_delay(failures)
                self.log.error('Error: %s（%d 秒后重试）', e or type(e).__name__, delay)
            await self._sleep(delay)

    def _jitter(self, seconds: float) -> float:
        return seconds * random.uniform(1 - self._t.poll_jitter, 1 + self._t.poll_jitter)

    def _retry_delay(self, failures: int) -> float:
        return self._jitter(min(self._t.retry_first * 2 ** (failures - 1), self._t.retry_max))

    def _idle_delay(self) -> float:
        if self._followups:
            return self._jitter(self._followups.popleft())
        return self._jitter(self.cfg.check_interval)

    async def _sleep(self, delay: float):
        """Sleep, unless a LIVE notice arrives first."""
        try:
            async with asyncio.timeout(delay):
                await self._wake.wait()
        except TimeoutError:
            return
        self._wake.clear()
        await asyncio.sleep(random.uniform(*self._t.live_notice_settle))

    def _on_live_notice(self):
        if self._recording:
            return
        if not self._wake.is_set():
            self.log.info('收到开播通知')
        self._followups = collections.deque(self._t.live_notice_followups)
        self._wake.set()

    # ------------------------------------------------------------------ recording

    async def _record(self, info: bili.RoomInfo) -> bool:
        """Record one stream connection. Returns whether any data was written."""
        await self._apply_cookies()
        stream = await self._api.get_stream_info(info.room_id)
        best = max(stream.accept_qn, default=stream.qn)
        if best > max(stream.qn, bili.QN_ORIGINAL):
            # The room offers something above 原画 (2K, 4K, ...), which has to be asked for by number.
            stream = await self._api.get_stream_info(info.room_id, best)
        self.log.info('%s  画质: %s (qn=%d)', info.title, stream.qn_desc, stream.qn)
        if best > stream.qn:
            self.log.warning(
                '直播间提供更高画质 (最高 qn=%d)，但只取得 qn=%d。未登录或账号权限不足时B站会限制画质，录制原画需要有效的登录信息。',
                best, stream.qn,
            )

        base = recording_base(self.cfg.saving_path, info.room_id, info.title)
        self._recording = True
        try:
            for index, url in enumerate(stream.urls):
                if index:
                    # Only the retries are spaced out; the first connection should not lose time.
                    await self._pacer.wait()
                try:
                    return await self._download(url, base, info.title) > 0
                except (StreamUnavailable, aiohttp.ClientError, TimeoutError) as e:
                    self.log.warning(
                        '直播流地址 %d/%d 不可用: %s', index + 1, len(stream.urls), e or type(e).__name__
                    )
            return False
        finally:
            self._recording = False
            # A LIVE notice that raced with this recording has been acted on already.
            self._wake.clear()
            self._followups.clear()

    async def _download(self, url: str, base: str, title: str) -> int:
        """Connect to a stream URL and copy it to ``<base>.flv``. Returns the bytes written.

        Raises if the URL fails before delivering anything, so the caller can try
        the next one. Once data has arrived, any failure just ends the recording.
        """
        headers = {
            'User-Agent': bili.USER_AGENT,
            'Referer': 'https://live.bilibili.com/',
            'Accept-Encoding': 'identity',
        }
        timeout = aiohttp.ClientTimeout(
            total=None,
            connect=self._t.connect_timeout,
            sock_connect=self._t.connect_timeout,
            sock_read=self._t.stall_timeout,
        )
        async with self._session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                raise StreamUnavailable(f'HTTP {resp.status}')
            chunks = resp.content.iter_any()
            try:
                first = await anext(chunks)
            except StopAsyncIteration:
                raise StreamUnavailable('empty response') from None
            return await self._copy(first, chunks, base, title)

    async def _copy(self, first: bytes, chunks, base: str, title: str) -> int:
        loop = asyncio.get_running_loop()
        flv_path = base + '.flv'
        name = os.path.basename(flv_path)
        flv = open(flv_path, 'xb')
        # Disk writes run on this thread so a slow disk cannot stall the other rooms.
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix=f'flv-{self.room_id}')
        writer = self._open_lar(base + '.lar')
        self.log.info('√ 正在录制... %s', name)

        pending = bytearray(first)
        total = len(first)
        started = last_flush = last_report = loop.time()
        reason = '直播流结束'
        try:
            try:
                async for chunk in chunks:
                    pending += chunk
                    total += len(chunk)
                    now = loop.time()
                    if len(pending) >= self._t.flush_bytes or now - last_flush >= self._t.flush_interval:
                        data, pending = bytes(pending), bytearray()
                        await self._write(executor, flv, data)
                        last_flush = now
                    if now - last_report >= self.cfg.check_interval:
                        self.log.info('%s  录制中，已写入 %.1f MB', title, total / 1e6)
                        last_report = now
            except TimeoutError:
                reason = f'{self._t.stall_timeout:g} 秒内没有收到数据'
            except aiohttp.ClientError as e:
                reason = f'连接中断 ({e or type(e).__name__})'
        finally:
            try:
                if pending:
                    flv.write(pending)
            finally:
                flv.close()
                executor.shutdown(wait=True)
                if writer is not None:
                    if self._handler is not None:
                        self._handler.writer = None
                    writer.close()
                self.log.info(
                    '录制完成 %s（%.1f MB，%d 秒，%s）',
                    name, total / 1e6, loop.time() - started,
                    reason if not asyncio.current_task().cancelling() else '程序退出',
                )
        return total

    @staticmethod
    async def _write(executor, file, data: bytes):
        job = executor.submit(file.write, data)
        try:
            await asyncio.wrap_future(job)
        except asyncio.CancelledError:
            # Shutting down mid-write. This block must reach the file before the
            # caller appends whatever it still holds, so finish it right here.
            if job.cancel():
                file.write(data)
            else:
                job.result()
            raise

    def _open_lar(self, path: str) -> Optional[lar.LarWriter]:
        if self._handler is None:
            return None
        try:
            writer = lar.LarWriter(path, self._handler.popularity)
        except OSError as e:
            self.log.error('无法创建弹幕文件 %s: %s', path, e)
            return None
        self._handler.writer = writer
        return writer

    # ------------------------------------------------------------------ danmaku

    def _start_danmaku(self):
        self._danmaku_closing = False
        self._handler = lar.LarHandler(on_live=self._on_live_notice, on_stopped=self._on_danmaku_stopped)
        self._connect_danmaku()

    def _connect_danmaku(self):
        """Start a client for the handler. A client works out who it is logged in as once, when it
        first connects, from the cookies the session holds at that moment."""
        self._danmaku_sessdata = self._sessdata
        self._client = blivedm.BLiveClient(self.cfg.room_id, session=self._session)
        self._client.set_handler(self._handler)
        first, step, ceiling = self._t.danmaku_reconnect
        self._client.set_reconnect_policy(
            lambda retry, _total: self._jitter(min(first + (retry - 1) * step, ceiling))
        )
        self._danmaku_started_at = asyncio.get_running_loop().time()
        self._client.start()

    def _on_danmaku_stopped(self, exception: Optional[Exception]):
        """blivedm reconnects dropped sockets itself but gives up when room setup fails. Start it again later."""
        if self._danmaku_closing or exception is None:
            return
        loop = asyncio.get_running_loop()
        if loop.time() - self._danmaku_started_at > self._t.danmaku_restart_max:
            self._danmaku_failures = 0
        self._danmaku_failures += 1
        delay = self._jitter(min(
            self._t.danmaku_restart_first * 2 ** (self._danmaku_failures - 1), self._t.danmaku_restart_max
        ))
        self.log.warning('弹幕连接已停止 (%r)，%d 秒后重新连接', exception, delay)
        self._danmaku_restart_handle = loop.call_later(delay, self._restart_danmaku)

    def _restart_danmaku(self):
        self._danmaku_restart_handle = None
        if self._danmaku_closing or self._client is None or self._client.is_running:
            return
        self._danmaku_started_at = asyncio.get_running_loop().time()
        self._client.start()

    async def _reconnect_danmaku(self):
        """Replace the client by a new one, which logs in with the cookies the session holds now.
        The handler stays, so a ``.lar`` file being written simply continues after the gap."""
        # Rooms that share a login all get here at the same moment; the pacer spreads them out.
        await self._pacer.wait()
        client = self._client
        if self._danmaku_closing or client is None:
            return
        self.log.info('登录信息已变化，重新连接弹幕服务器')
        if self._danmaku_restart_handle is not None:
            self._danmaku_restart_handle.cancel()
            self._danmaku_restart_handle = None
        self._client = None
        try:
            # Stopping on purpose reports no exception, so _on_danmaku_stopped stays out of it.
            await client.stop_and_close()
        finally:
            # Whatever happened to the old client, the room must not be left without one.
            if not self._danmaku_closing:
                self._connect_danmaku()

    async def _stop_danmaku(self):
        self._danmaku_closing = True
        if self._danmaku_reconnect is not None:
            self._danmaku_reconnect.cancel()
            await asyncio.gather(self._danmaku_reconnect, return_exceptions=True)
            self._danmaku_reconnect = None
        if self._danmaku_restart_handle is not None:
            self._danmaku_restart_handle.cancel()
            self._danmaku_restart_handle = None
        client, self._client, self._handler = self._client, None, None
        if client is not None:
            await client.stop_and_close()
