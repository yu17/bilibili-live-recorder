"""The room task against a local fake of the Bilibili API and CDN."""
import asyncio
import glob
import os
import time

import yarl

from fake_bilibili import ROOM_ID, SHORT_ID, FakeBilibili, sends
from recorder import api as bili
from recorder.config import RoomConfig
from recorder.cookies import CookieSource
from recorder import cookies as cookie_sources
from recorder import room as room_module
from recorder.room import RoomRecorder, Timings, danmaku_needs_reconnect, recording_base, sanitize_title

FAST = Timings(
    connect_timeout=2,
    stall_timeout=0.4,
    poll_jitter=0,
    after_recording=(0.01, 0.02),
    retry_first=0.05,
    retry_max=0.2,
    live_notice_settle=(0.01, 0.02),
    live_notice_followups=(0.05,),
    restart_delay=0.05,
    flush_bytes=4096,
    flush_interval=0.05,
)


def make_recorder(fake, saving_path, check_interval=0.1):
    cfg = RoomConfig(room_id=SHORT_ID, check_interval=check_interval, saving_path=str(saving_path),
                     capture_danmaku=False)
    return RoomRecorder(cfg, bili.Pacer(0, 0), CookieSource(['sessdata']), FAST, fake.base_url)


async def wait_for(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, 'timed out waiting for the recorder'
        await asyncio.sleep(0.01)


async def stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def flv_files(directory):
    return sorted(glob.glob(os.path.join(str(directory), '*.flv')))


def test_records_stream_into_a_missing_directory(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        ended = []

        def stream_over():
            fake.live = False
            ended.append(True)

        fake.streams['/stream/a.flv'] = sends(b'FLV-header', b'x' * 10000, b'tail', on_done=stream_over)
        fake.live = True
        target = tmp_path / 'not' / 'yet' / 'there'
        async with fake.running():
            recorder = make_recorder(fake, target)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: ended and fake.count('/room/v1/Room/get_info') >= 2)
            await stop(task)
        files = flv_files(target)
        assert len(files) == 1
        # The real room ID and a sanitised title end up in the name.
        assert os.path.basename(files[0]).endswith(f'_{ROOM_ID}_test-title.flv')
        with open(files[0], 'rb') as f:
            assert f.read() == b'FLV-header' + b'x' * 10000 + b'tail'

    asyncio.run(scenario())


def test_stalled_stream_ends_the_recording_and_keeps_the_data(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.live = True
        fake.streams['/stream/a.flv'] = sends(b'some data', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path)
            task = asyncio.create_task(recorder.run())
            # A second connection to the stream means the first one was given up on.
            await wait_for(lambda: fake.count('127.0.0.1/stream/a.flv') >= 2)
            await stop(task)
        files = flv_files(tmp_path)
        assert len(files) >= 2, 'the retry must go to a new file'
        with open(files[0], 'rb') as f:
            assert f.read() == b'some data'

    asyncio.run(scenario())


def test_cancelling_mid_recording_flushes_everything_received(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.live = True
        sent = []
        fake.streams['/stream/a.flv'] = sends(b'a' * 5000, b'b' * 100, then_hang=True,
                                              on_done=lambda: sent.append(True))
        async with fake.running():
            recorder = make_recorder(fake, tmp_path)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: sent)
            await asyncio.sleep(0.02)
            await stop(task)
        (path,) = flv_files(tmp_path)
        with open(path, 'rb') as f:
            assert f.read() == b'a' * 5000 + b'b' * 100

    asyncio.run(scenario())


def test_second_cdn_host_is_used_when_the_first_fails(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.live = True
        fake.failing_hosts = {'127.0.0.1'}
        fake.streams['/stream/a.flv'] = sends(b'from the second host', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: fake.count('localhost/stream/a.flv') >= 1 and flv_files(tmp_path))
            await asyncio.sleep(0.1)
            await stop(task)
        assert fake.requests.index('127.0.0.1/stream/a.flv') < fake.requests.index('localhost/stream/a.flv')
        with open(flv_files(tmp_path)[0], 'rb') as f:
            assert f.read() == b'from the second host'

    asyncio.run(scenario())


def test_legacy_play_url_is_the_fallback_when_the_current_endpoint_fails(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.live = True
        fake.v2_code = -352
        fake.streams['/stream/a.flv'] = sends(b'via v1', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: flv_files(tmp_path))
            await asyncio.sleep(0.1)
            await stop(task)
        assert fake.count('/room/v1/Room/playUrl') >= 1
        with open(flv_files(tmp_path)[0], 'rb') as f:
            assert f.read() == b'via v1'

    asyncio.run(scenario())


def test_live_notice_starts_a_recording_without_waiting_for_the_next_poll(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.streams['/stream/a.flv'] = sends(b'data', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path, check_interval=3600)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: fake.count('/room/v1/Room/get_info') == 1)
            await asyncio.sleep(0.05)
            assert not flv_files(tmp_path)
            fake.live = True
            recorder._on_live_notice()
            await wait_for(lambda: flv_files(tmp_path))
            await stop(task)

    asyncio.run(scenario())


def test_live_notice_is_followed_up_when_the_api_lags_behind(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.streams['/stream/a.flv'] = sends(b'data', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path, check_interval=3600)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: fake.count('/room/v1/Room/get_info') == 1)
            recorder._on_live_notice()
            # The API still says offline at the first check after the notice...
            await wait_for(lambda: fake.count('/room/v1/Room/get_info') == 2)
            fake.live = True
            # ...and the follow-up check catches it, long before the hourly poll.
            await wait_for(lambda: flv_files(tmp_path))
            await stop(task)

    asyncio.run(scenario())


def test_api_errors_are_retried_with_backoff_not_in_a_tight_loop(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.info_code = -352
        async with fake.running():
            recorder = make_recorder(fake, tmp_path, check_interval=3600)
            task = asyncio.create_task(recorder.run())
            await asyncio.sleep(0.5)
            await stop(task)
        return fake.count('/room/v1/Room/get_info')

    # Delays of 0.05, 0.1, 0.2, 0.2, ... leave room for about five attempts in half a second.
    assert 3 <= asyncio.run(scenario()) <= 6


def test_recording_names_never_collide(tmp_path):
    now = time.mktime((2026, 12, 5, 20, 31, 0, 0, 0, -1))
    first = recording_base(str(tmp_path), 123, 'a/b\\c', now)
    assert os.path.basename(first) == '20261205_2031_123_a-b-c'
    open(first + '.flv', 'wb').close()
    second = recording_base(str(tmp_path), 123, 'a/b\\c', now)
    assert os.path.basename(second) == '20261205_2031_123_a-b-c_2'
    open(second + '.lar', 'w').close()
    assert os.path.basename(recording_base(str(tmp_path), 123, 'a/b\\c', now)) == '20261205_2031_123_a-b-c_3'


def test_titles_are_made_safe_for_file_names():
    assert sanitize_title(' 标题/with\\slashes\nand\tcontrols ') == '标题-with-slashesandcontrols'
    assert len(sanitize_title('长' * 500).encode('utf-8')) <= 180


def test_pacer_spaces_requests_out():
    async def scenario():
        pacer = bili.Pacer(0.05, 0.05)
        started = time.monotonic()
        await asyncio.gather(*(pacer.wait() for _ in range(4)))
        return time.monotonic() - started

    # Four requests need three gaps.
    assert asyncio.run(scenario()) >= 0.15


def test_quality_above_original_is_requested_by_number(tmp_path):
    async def scenario():
        fake = FakeBilibili()
        fake.live = True
        fake.accept_qn = [20000, 10000, 250]
        fake.qn_cap = 20000
        fake.streams['/stream/a.flv'] = sends(b'4k', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: flv_files(tmp_path))
            await stop(task)
        return fake.qn_requests

    assert asyncio.run(scenario()) == [10000, 20000]


def test_capped_quality_is_recorded_anyway_and_called_out(tmp_path, caplog):
    async def scenario():
        fake = FakeBilibili()
        fake.live = True
        fake.qn_cap = 250  # what an anonymous client gets
        fake.streams['/stream/a.flv'] = sends(b'720p', then_hang=True)
        async with fake.running():
            recorder = make_recorder(fake, tmp_path)
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: flv_files(tmp_path))
            await stop(task)
        return fake.qn_requests

    with caplog.at_level('INFO'):
        assert asyncio.run(scenario()) == [10000]
    assert any('qn=250' in r.getMessage() and r.levelname == 'WARNING' for r in caplog.records)


def login(sessdata, account=None):
    jar = cookie_sources.sessdata_cookie(sessdata) if sessdata else cookie_sources.http.cookies.SimpleCookie()
    if account:
        jar['DedeUserID'] = account
    return jar


def test_danmaku_reconnects_only_when_that_gets_it_a_login():
    # Anonymous: any login it has not tried yet is worth a reconnect.
    assert danmaku_needs_reconnect(0, '', login('new', '123'))
    assert danmaku_needs_reconnect(0, 'expired', login('new'))
    assert not danmaku_needs_reconnect(0, 'expired', login('expired', '123'))
    assert not danmaku_needs_reconnect(0, '', login(''))
    # Logged in: only a different account is.
    assert not danmaku_needs_reconnect(123, 'old', login('renewed', '123'))
    assert not danmaku_needs_reconnect(123, 'old', login('unknown-account'))
    assert not danmaku_needs_reconnect(123, 'old', login(''))
    assert danmaku_needs_reconnect(123, 'old', login('other', '456'))
    # Still setting up: it will read the session's cookies when it gets there.
    assert not danmaku_needs_reconnect(None, '', login('new', '123'))


class FakeDanmakuClient:
    """What the room uses of ``blivedm.BLiveClient``. Is "logged in" (uid 123) with SESSDATA ``valid``."""
    created = []

    def __init__(self, room_id, session=None):
        jar = session.cookie_jar.filter_cookies(yarl.URL('https://api.bilibili.com/'))
        self.sessdata = jar['SESSDATA'].value if 'SESSDATA' in jar else ''
        self.uid = 123 if self.sessdata == 'valid' else 0
        self.handler = None
        self.is_running = False
        self.closed = False
        FakeDanmakuClient.created.append(self)

    def set_handler(self, handler):
        self.handler = handler

    def set_reconnect_policy(self, policy):
        pass

    def start(self):
        self.is_running = True

    async def stop_and_close(self):
        self.is_running = False
        self.closed = True
        self.handler.on_client_stopped(self, None)


def test_a_changed_login_reaches_requests_at_once_and_danmaku_when_it_helps(tmp_path, monkeypatch, caplog):
    caplog.set_level('INFO')
    monkeypatch.setattr(room_module.blivedm, 'BLiveClient', FakeDanmakuClient)
    FakeDanmakuClient.created = []

    async def scenario():
        fake = FakeBilibili()
        async with fake.running():
            cfg = RoomConfig(room_id=SHORT_ID, check_interval=3600, saving_path=str(tmp_path),
                             cookies_sessdata='expired')
            recorder = RoomRecorder(cfg, bili.Pacer(0, 0), CookieSource(['sessdata']), FAST, fake.base_url)
            await recorder.refresh_login()  # not running yet: nothing to do
            task = asyncio.create_task(recorder.run())
            await wait_for(lambda: fake.count('/room/v1/Room/get_info') == 1)
            first, = FakeDanmakuClient.created
            assert first.is_running and first.uid == 0

            def session_login():
                return recorder._session.cookie_jar.filter_cookies(yarl.URL('https://api.bilibili.com/'))['SESSDATA'].value

            # Nothing changed: nothing happens.
            await recorder.refresh_login()
            await asyncio.sleep(0.05)
            assert FakeDanmakuClient.created == [first]

            # A login the anonymous connection has not tried: new client, same handler.
            recorder.cfg = RoomConfig(**{**vars(cfg), 'cookies_sessdata': 'valid'})
            await recorder.refresh_login()
            assert session_login() == 'valid'
            await wait_for(lambda: len(FakeDanmakuClient.created) == 2)
            second = FakeDanmakuClient.created[1]
            await wait_for(lambda: second.is_running)
            assert first.closed and second.uid == 123 and second.handler is first.handler

            # The same account with another cookie: requests use it, the connection stays.
            recorder.cfg = RoomConfig(**{**vars(cfg), 'cookies_sessdata': 'renewed'})
            await recorder.refresh_login()
            assert session_login() == 'renewed'
            await asyncio.sleep(0.05)
            assert FakeDanmakuClient.created == [first, second] and second.is_running
            await stop(task)
            assert second.closed

    asyncio.run(scenario())
    messages = [r.getMessage() for r in caplog.records]
    assert sum('重新连接弹幕服务器' in m for m in messages) == 1
    assert sum('登录信息已更新' in m for m in messages) == 2
