import asyncio
import http.cookiejar
import http.cookies
import time

from recorder import cookies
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


def test_sessdata_from_the_config_needs_the_flag():
    jar, description = resolve(cookies.CookieSource(use_browser=False), cookies_sessdata='manual')
    assert not jar and description == '未登录'

    jar, description = resolve(
        cookies.CookieSource(use_browser=False, sessdata_fallback=True), cookies_sessdata='manual'
    )
    assert jar['SESSDATA'].value == 'manual' and 'SESSDATA' in description


def test_browser_login_wins_over_sessdata_and_is_looked_up_once(monkeypatch):
    calls = []

    def fake_browser(config_home=None):
        calls.append(1)
        return cookies.sessdata_cookie('from-browser'), 'Chromium (Default)'

    monkeypatch.setattr(cookies, 'load_browser_cookies', fake_browser)
    source = cookies.CookieSource(sessdata_fallback=True)

    async def two_rooms():
        return [await source.for_room(RoomConfig(room_id=n, cookies_sessdata='manual')) for n in (1, 2)]

    for jar, description in asyncio.run(two_rooms()):
        assert jar['SESSDATA'].value == 'from-browser' and 'Chromium (Default)' in description
    assert calls == [1]


def test_sessdata_is_the_fallback_when_no_browser_is_logged_in(monkeypatch):
    monkeypatch.setattr(cookies, 'load_browser_cookies', lambda config_home=None: None)
    jar, _ = resolve(cookies.CookieSource(sessdata_fallback=True), cookies_sessdata='manual')
    assert jar['SESSDATA'].value == 'manual'


def test_a_rooms_own_cookie_file_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cookies, 'load_browser_cookies',
        lambda config_home=None: (cookies.sessdata_cookie('from-browser'), 'Chromium (Default)'),
    )
    path = tmp_path / 'cookies.txt'
    expires = int(time.time()) + 3600
    path.write_text(
        '# Netscape HTTP Cookie File\n'
        f'.bilibili.com\tTRUE\t/\tTRUE\t{expires}\tSESSDATA\tfrom-file\n'
        f'.example.org\tTRUE\t/\tFALSE\t{expires}\tunrelated\tx\n'
    )
    jar, description = resolve(cookies.CookieSource(), use_cookies=True, cookies_file=str(path))
    assert list(jar) == ['SESSDATA'] and jar['SESSDATA'].value == 'from-file'
    assert str(path) in description


def test_an_unreadable_cookie_file_falls_through_to_the_next_source(tmp_path, monkeypatch):
    monkeypatch.setattr(cookies, 'load_browser_cookies', lambda config_home=None: None)
    jar, description = resolve(
        cookies.CookieSource(), use_cookies=True, cookies_file=str(tmp_path / 'missing.txt')
    )
    assert not jar and description == '未登录'
