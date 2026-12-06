"""The login watcher: what makes the rooms look their login up again."""
import asyncio
import json
import os
import signal
import time

import pytest

from recorder import cookies
from recorder.app import run_rooms
from recorder.config import load_config
from recorder.watch import LoginWatcher


class Room:
    """What the watcher uses of a room."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.refreshed = 0

    async def refresh_login(self):
        self.refreshed += 1

    @property
    def login_description(self):
        return '配置文件中的 SESSDATA' if self.cfg.cookies_sessdata else '未登录'

    async def run(self, delay=0):
        try:
            await asyncio.sleep(3600)
        finally:
            await asyncio.sleep(self.closing_takes)  # stands for writing out a recording
            self.closed = True

    closing_takes = 0
    closed = False


@pytest.fixture
def browser(monkeypatch):
    class Browser:
        login = None
        stamp = 0
        calls = 0

        def load(self, config_home=None, errors=None):
            self.calls += 1
            return self.login and (cookies.sessdata_cookie(self.login), 'Chromium (Default)')

    fake = Browser()
    monkeypatch.setattr(cookies, 'load_browser_cookies', fake.load)
    monkeypatch.setattr(cookies, 'browser_stamp', lambda: fake.stamp)
    return fake


def write_config(path, rooms=(1, 2), **defaults):
    # Make sure the modification time moves even on a coarse clock.
    previous = cookies.file_stamp(str(path))
    path.write_text(json.dumps({'default': defaults, 'rooms': [{'room_id': n} for n in rooms]}))
    if previous is not None and cookies.file_stamp(str(path))[0] == previous[0]:
        os.utime(path, ns=(previous[0] + 1_000_000, previous[0] + 1_000_000))
    return str(path)


def setup(tmp_path, **defaults):
    config = write_config(tmp_path / 'config.json', **defaults)
    rooms = [Room(cfg) for cfg in load_config(config)]
    return config, rooms, LoginWatcher(cookies.CookieSource(), rooms, config)


def refreshed(rooms):
    return [room.refreshed for room in rooms]


def test_rooms_are_told_only_when_something_changed(tmp_path, browser):
    cookie_file = tmp_path / 'cookies.txt'
    config, rooms, watcher = setup(tmp_path, cookies_file=str(cookie_file))

    async def scenario():
        assert not await watcher.check() and refreshed(rooms) == [0, 0]
        # The cookie file appears.
        cookie_file.write_text('# Netscape HTTP Cookie File\n')
        assert await watcher.check() and refreshed(rooms) == [1, 1]
        assert not await watcher.check() and refreshed(rooms) == [1, 1]
        # The browser gets a login.
        browser.login = 'from-browser'
        browser.stamp += 1
        assert await watcher.check() and refreshed(rooms) == [2, 2]
        # The browser writes other cookies: read again, but the login is the same.
        browser.stamp += 1
        calls = browser.calls
        assert not await watcher.check() and refreshed(rooms) == [2, 2] and browser.calls == calls + 1
        # The cookie file goes away.
        cookie_file.unlink()
        assert await watcher.check() and refreshed(rooms) == [3, 3]

    asyncio.run(scenario())


def test_login_settings_are_taken_over_from_the_config_file(tmp_path, browser, caplog):
    caplog.set_level('INFO')
    config, rooms, watcher = setup(tmp_path, cookies_sessdata='old', check_interval=60)

    async def scenario():
        write_config(tmp_path / 'config.json', cookies_sessdata='new', check_interval=60)
        assert await watcher.check() and refreshed(rooms) == [1, 1]
        assert [room.cfg.cookies_sessdata for room in rooms] == ['new', 'new']
        assert not any(r.levelname == 'WARNING' for r in caplog.records)

        # Anything else in the file is left alone, and said to need a restart.
        write_config(tmp_path / 'config.json', rooms=(1, 3), cookies_sessdata='new', check_interval=5)
        assert not await watcher.check() and refreshed(rooms) == [1, 1]
        assert [(room.cfg.room_id, room.cfg.check_interval) for room in rooms] == [(1, 60), (2, 60)]
        assert sum('重启' in r.getMessage() for r in caplog.records) == 1

        # A file that cannot be used keeps the settings in effect.
        (tmp_path / 'config.json').write_text('{"rooms": [')
        assert not await watcher.check()
        assert [room.cfg.cookies_sessdata for room in rooms] == ['new', 'new']
        assert '无法读取' in caplog.records[-1].getMessage()

    asyncio.run(scenario())


def test_a_requested_check_reads_everything_again_and_reports(tmp_path, browser, caplog):
    caplog.set_level('INFO')
    config, rooms, watcher = setup(tmp_path, cookies_sessdata='manual')

    async def scenario():
        await watcher.check()
        calls = browser.calls
        assert not await watcher.check(requested=True)
        assert browser.calls == calls + 1 and refreshed(rooms) == [1, 1]

    asyncio.run(scenario())
    assert '配置文件中的 SESSDATA（2 个直播间）' in caplog.records[-1].getMessage()


def test_sigusr1_asks_for_a_check_and_does_not_stop_the_recorder(tmp_path, browser):
    config, rooms, _ = setup(tmp_path)

    async def scenario():
        watcher = LoginWatcher(cookies.CookieSource(), rooms, config, interval=3600)
        running = asyncio.create_task(run_rooms(rooms, start_stagger=(0, 0), watcher=watcher))
        await asyncio.sleep(0.05)
        os.kill(os.getpid(), signal.SIGUSR1)
        deadline = time.monotonic() + 5
        while refreshed(rooms) != [1, 1]:
            assert time.monotonic() < deadline and not running.done()
            await asyncio.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(running, 5)

    asyncio.run(scenario())


def test_a_replaced_cookie_file_reaches_a_running_room(tmp_path):
    """The real room and the real watcher together, against the local fake API."""
    import yarl

    from fake_bilibili import SHORT_ID, FakeBilibili
    from recorder import api as bili
    from recorder.config import RoomConfig
    from recorder.room import RoomRecorder
    from test_room import FAST, stop, wait_for

    def write_cookie_file(value):
        expires = int(time.time()) + 3600
        (tmp_path / 'cookies.txt').write_text(
            f'# Netscape HTTP Cookie File\n.bilibili.com\tTRUE\t/\tTRUE\t{expires}\tSESSDATA\t{value}\n'
        )

    async def scenario():
        fake = FakeBilibili()
        async with fake.running():
            write_cookie_file('first')
            cfg = RoomConfig(room_id=SHORT_ID, check_interval=3600, saving_path=str(tmp_path / 'files'),
                             cookies_file=str(tmp_path / 'cookies.txt'), capture_danmaku=False)
            source = cookies.CookieSource(['file'])
            recorder = RoomRecorder(cfg, bili.Pacer(0, 0), source, FAST, fake.base_url)
            watcher = LoginWatcher(source, [recorder], interval=0.05)
            tasks = [asyncio.create_task(recorder.run()), asyncio.create_task(watcher.run())]

            def session_login():
                jar = recorder._session.cookie_jar.filter_cookies(yarl.URL('https://api.bilibili.com/'))
                return jar['SESSDATA'].value if 'SESSDATA' in jar else None

            await wait_for(lambda: fake.count('/room/v1/Room/get_info') == 1)
            assert session_login() == 'first'
            write_cookie_file('second, longer')
            await wait_for(lambda: session_login() == 'second, longer')
            (tmp_path / 'cookies.txt').unlink()
            await wait_for(lambda: session_login() is None)
            assert recorder.login_description == '未登录'
            for task in tasks:
                await stop(task)

    asyncio.run(scenario())


def test_a_stop_request_that_arrives_twice_still_lets_the_rooms_finish(tmp_path, browser, caplog):
    caplog.set_level('INFO')
    config, rooms, _ = setup(tmp_path)
    for room in rooms:
        room.closing_takes = 0.3

    async def scenario():
        running = asyncio.create_task(run_rooms(rooms, start_stagger=(0, 0)))
        await asyncio.sleep(0.05)
        # Under systemd both the service manager and "uv run" deliver the signal.
        os.kill(os.getpid(), signal.SIGTERM)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.1)
        os.kill(os.getpid(), signal.SIGTERM)  # and once more while the rooms are closing
        os.kill(os.getpid(), signal.SIGINT)  # a doubled Ctrl-C, too
        await asyncio.wait_for(running, 5)

    asyncio.run(scenario())
    assert all(room.closed for room in rooms)
    assert sum('正在停止' in r.getMessage() for r in caplog.records) == 1
