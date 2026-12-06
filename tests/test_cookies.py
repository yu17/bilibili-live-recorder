import asyncio
import http.cookiejar
import http.cookies
import time

import pytest

from recorder import cookies
from recorder.app import build_parser
from recorder.config import RoomConfig


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'')


def test_every_chromium_and_chrome_profile_is_found(tmp_path):
    touch(tmp_path / 'chromium' / 'Default' / 'Cookies')
    touch(tmp_path / 'chromium' / 'Profile 2' / 'Network' / 'Cookies')
    touch(tmp_path / 'google-chrome' / 'Default' / 'Network' / 'Cookies')
    touch(tmp_path / 'google-chrome' / 'Default' / 'Cookies')  # the stale copy must not be preferred
    touch(tmp_path / 'google-chrome' / 'System Profile' / 'Cookies')  # not a user profile
    found = cookies.find_browser_cookie_files(str(tmp_path))
    assert [(label, loader) for label, loader, _ in found] == [
        ('Chromium (Default)', 'chromium'),
        ('Chromium (Profile 2)', 'chromium'),
        ('Chrome (Default)', 'chrome'),
    ]
    assert found[2][2].endswith('google-chrome/Default/Network/Cookies')


def test_nothing_is_found_without_browsers(tmp_path):
    assert cookies.find_browser_cookie_files(str(tmp_path)) == []
    assert cookies.load_browser_cookies(str(tmp_path)) is None


def make_cookie(name, value, domain, expires=None):
    return http.cookiejar.Cookie(
        0, name, value, None, False, domain, True, domain.startswith('.'), '/', True, True,
        expires, False, None, None, {},
    )


def test_only_usable_cookies_of_the_site_are_kept():
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(make_cookie('SESSDATA', 'abc%2C123', '.bilibili.com', int(time.time()) + 3600))
    jar.set_cookie(make_cookie('LIVE_BUVID', 'x', 'live.bilibili.com'))
    jar.set_cookie(make_cookie('old', 'x', '.bilibili.com', int(time.time()) - 10))
    jar.set_cookie(make_cookie('empty', '', '.bilibili.com'))
    jar.set_cookie(make_cookie('other', 'x', '.notbilibili.com'))
    jar.set_cookie(make_cookie('lookalike', 'x', 'bilibili.com.example.org'))
    kept = cookies._from_cookiejar(jar)
    assert sorted(kept) == ['LIVE_BUVID', 'SESSDATA']
    assert kept['SESSDATA'].value == 'abc%2C123'
    assert kept['SESSDATA']['domain'] == 'bilibili.com'


def resolve(source, **settings):
    cfg = RoomConfig(room_id=1, **settings)
    return asyncio.run(source.for_room(cfg))


def write_cookie_file(path, value='from-file', name='SESSDATA'):
    expires = int(time.time()) + 3600
    path.write_text(
        '# Netscape HTTP Cookie File\n'
        f'.bilibili.com\tTRUE\t/\tTRUE\t{expires}\t{name}\t{value}\n'
        f'.example.org\tTRUE\t/\tFALSE\t{expires}\tunrelated\tx\n'
    )
    return str(path)


@pytest.fixture
def browser(monkeypatch):
    """Stands in for the browser lookup. Set ``browser.login`` to make a profile logged in,
    ``browser.error`` to make it unreadable, and change ``browser.stamp`` to "write" to its database."""
    class Browser:
        login = None
        error = None
        stamp = 0
        calls = 0

        def load(self, config_home=None, errors=None):
            self.calls += 1
            if self.error:
                errors['Chromium (Default)'] = self.error
                return None
            return self.login and (cookies.sessdata_cookie(self.login), 'Chromium (Default)')

    fake = Browser()
    monkeypatch.setattr(cookies, 'load_browser_cookies', fake.load)
    monkeypatch.setattr(cookies, 'browser_stamp', lambda: fake.stamp)
    return fake


def test_default_order_is_browser_then_file_then_sessdata(tmp_path, browser):
    everything = dict(cookies_file=write_cookie_file(tmp_path / 'cookies.txt'), cookies_sessdata='manual')

    browser.login = 'from-browser'
    jar, description = resolve(cookies.CookieSource(), **everything)
    assert jar['SESSDATA'].value == 'from-browser' and 'Chromium (Default)' in description

    browser.login = None
    jar, description = resolve(cookies.CookieSource(), **everything)
    assert list(jar) == ['SESSDATA'] and jar['SESSDATA'].value == 'from-file'
    assert everything['cookies_file'] in description

    jar, description = resolve(cookies.CookieSource(), cookies_sessdata='manual')
    assert jar['SESSDATA'].value == 'manual' and 'SESSDATA' in description

    jar, description = resolve(cookies.CookieSource())
    assert not jar and description == '未登录'


@pytest.mark.parametrize('selected, expected', [
    (['browser'], 'from-browser'),
    (['file'], 'from-file'),
    (['sessdata'], 'manual'),
    (['sessdata', 'file'], 'from-file'),  # the order of the flags does not matter
    (['sessdata', 'browser'], 'from-browser'),
])
def test_only_the_selected_sources_are_used(tmp_path, browser, selected, expected):
    browser.login = 'from-browser'
    jar, _ = resolve(
        cookies.CookieSource(selected),
        cookies_file=write_cookie_file(tmp_path / 'cookies.txt'), cookies_sessdata='manual',
    )
    assert jar['SESSDATA'].value == expected
    assert browser.calls == (1 if 'browser' in selected else 0)


def test_a_selected_source_without_a_login_does_not_fall_back_to_the_others(tmp_path, browser, caplog):
    jar, description = resolve(
        cookies.CookieSource(['browser']),
        cookies_file=write_cookie_file(tmp_path / 'cookies.txt'), cookies_sessdata='manual',
    )
    assert not jar and description == '未登录'
    assert any(r.levelname == 'WARNING' for r in caplog.records)


def test_the_browser_is_looked_up_once_for_all_rooms(browser):
    browser.login = 'from-browser'
    source = cookies.CookieSource()

    async def two_rooms():
        return [await source.for_room(RoomConfig(room_id=n)) for n in (1, 2)]

    for jar, _ in asyncio.run(two_rooms()):
        assert jar['SESSDATA'].value == 'from-browser'
    assert browser.calls == 1


@pytest.mark.parametrize('make_file', [
    lambda path: str(path),  # missing
    lambda path: write_cookie_file(path, name='buvid3'),  # readable, but not a login
])
def test_an_unusable_cookie_file_falls_through_and_is_reported_once(tmp_path, browser, caplog, make_file):
    source = cookies.CookieSource()
    settings = dict(cookies_file=make_file(tmp_path / 'cookies.txt'), cookies_sessdata='manual')
    for _ in range(2):
        jar, _ = resolve(source, **settings)
        assert jar['SESSDATA'].value == 'manual'
    assert len([r for r in caplog.records if r.levelname == 'WARNING']) == 1


def test_unset_sources_are_skipped_quietly_by_default(browser, caplog):
    jar, description = resolve(cookies.CookieSource())
    assert not jar and description == '未登录'
    assert not caplog.records


def test_unknown_sources_are_rejected():
    with pytest.raises(ValueError):
        cookies.CookieSource(['firefox'])


@pytest.mark.parametrize('argv, expected', [
    ([], None),
    (['--cookies-sessdata'], ['sessdata']),
    (['--cookies-file', '--cookies-browser'], ['file', 'browser']),
])
def test_command_line_flags_select_the_sources(argv, expected):
    assert build_parser().parse_args(argv).cookie_sources == expected


@pytest.mark.parametrize('flag', ['--sessdata-fallback', '--no-browser-cookies'])
def test_the_previous_flags_are_gone(flag, capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args([flag])


def test_the_stamp_follows_writes_to_the_cookie_databases(tmp_path):
    database = tmp_path / 'chromium' / 'Default' / 'Cookies'
    assert cookies.browser_stamp(str(tmp_path)) == ()
    touch(database)
    first = cookies.browser_stamp(str(tmp_path))
    assert first and first == cookies.browser_stamp(str(tmp_path))
    database.write_bytes(b'more')
    second = cookies.browser_stamp(str(tmp_path))
    assert second != first
    touch(tmp_path / 'chromium' / 'Default' / 'Cookies-journal')
    assert cookies.browser_stamp(str(tmp_path)) != second


def test_the_browser_is_read_again_only_when_its_cookies_were_written(browser):
    browser.login = 'first'
    source = cookies.CookieSource()

    async def scenario():
        assert await source.refresh()  # the first look finds a login
        assert not await source.refresh() and browser.calls == 1
        browser.login = 'renewed'
        assert not await source.refresh() and browser.calls == 1  # nothing was written, nothing is read
        browser.stamp += 1
        assert await source.refresh() and browser.calls == 2
        jar, _ = await source.for_room(RoomConfig(room_id=1))
        assert jar['SESSDATA'].value == 'renewed' and browser.calls == 2
        browser.stamp += 1  # a write that leaves the login as it is
        assert not await source.refresh() and browser.calls == 3
        assert not await source.refresh(force=True) and browser.calls == 4

    asyncio.run(scenario())


def test_an_unreadable_profile_is_retried_and_reported_once(browser, caplog):
    caplog.set_level('INFO')
    browser.error = 'keyring is locked'
    source = cookies.CookieSource(retry_after=0)

    async def scenario():
        for _ in range(3):
            jar, description = await source.for_room(RoomConfig(room_id=1, cookies_sessdata='manual'))
            assert jar['SESSDATA'].value == 'manual'
        assert browser.calls == 3  # no write to the database, yet it keeps trying
        browser.error, browser.login = None, 'from-browser'
        assert await source.refresh()
        jar, description = await source.for_room(RoomConfig(room_id=1, cookies_sessdata='manual'))
        assert jar['SESSDATA'].value == 'from-browser'
        assert not await source.refresh() and browser.calls == 4  # readable again: back to waiting for writes

    asyncio.run(scenario())
    assert [r.levelname for r in caplog.records] == ['WARNING', 'INFO']
    assert 'keyring is locked' in caplog.records[0].getMessage()


def test_retries_of_an_unreadable_profile_are_spaced_out(browser):
    browser.error = 'keyring is locked'
    source = cookies.CookieSource(retry_after=3600)
    for _ in range(3):
        resolve(source)
    assert browser.calls == 1


def test_a_login_is_kept_while_its_profile_cannot_be_read(browser):
    browser.login = 'from-browser'
    source = cookies.CookieSource(retry_after=0)

    async def scenario():
        await source.refresh()
        browser.error = 'database is locked'
        browser.stamp += 1
        assert not await source.refresh()
        jar, _ = await source.for_room(RoomConfig(room_id=1, cookies_sessdata='manual'))
        assert jar['SESSDATA'].value == 'from-browser'
        browser.error, browser.login = None, None  # readable again, and logged out
        assert await source.refresh()
        jar, _ = await source.for_room(RoomConfig(room_id=1, cookies_sessdata='manual'))
        assert jar['SESSDATA'].value == 'manual'

    asyncio.run(scenario())
