"""Where a room's Bilibili login cookies come from.

A login matters twice: without one the stream is capped below 原画, and danmaku
arrive with masked user names and a UID of 0. Sources, in the order tried:

1. The room's own cookie file, if ``use_cookies`` is set in the config.
2. The local browser: every Chromium and Chrome profile is checked for a
   Bilibili login, and the first one found is used. This is the default, since
   the browser keeps its cookies fresh by itself.
3. ``cookies_sessdata`` from the config, but only when the recorder was started
   with ``--sessdata-fallback``. A hand-copied SESSDATA expires silently.
4. Nothing: the recorder runs anonymously.

Reading a browser's cookies needs the key the browser stored in the desktop
keyring (GNOME Keyring or KWallet), so it only works in a session where that
keyring is reachable. From a bare SSH or systemd context it fails, which is
logged and treated as "no browser cookies".
"""
import asyncio
import glob
import http.cookiejar
import http.cookies
import logging
import os
import time
from typing import Optional

logger = logging.getLogger(__name__)

COOKIE_DOMAIN = 'bilibili.com'
LOGIN_COOKIE = 'SESSDATA'

BROWSERS = (
    # (name for the log, config directory under $XDG_CONFIG_HOME, browser_cookie3 loader)
    ('Chromium', 'chromium', 'chromium'),
    ('Chrome', 'google-chrome', 'chrome'),
)


def _belongs_to_site(domain: str) -> bool:
    domain = domain.lstrip('.').lower()
    return domain == COOKIE_DOMAIN or domain.endswith('.' + COOKIE_DOMAIN)


def _from_cookiejar(jar) -> http.cookies.SimpleCookie:
    """Keep the usable ``bilibili.com`` cookies of a :mod:`http.cookiejar` jar."""
    cookies = http.cookies.SimpleCookie()
    now = time.time()
    for cookie in jar:
        if not _belongs_to_site(cookie.domain) or not cookie.value:
            continue
        if cookie.expires and cookie.expires < now:
            continue
        try:
            cookies[cookie.name] = cookie.value
        except http.cookies.CookieError:
            continue
        cookies[cookie.name]['domain'] = cookie.domain.lstrip('.')
        cookies[cookie.name]['path'] = cookie.path or '/'
    return cookies


def find_browser_cookie_files(config_home: Optional[str] = None) -> list:
    """Cookie databases of all Chromium and Chrome profiles: ``(label, loader, path)`` tuples."""
    config_home = config_home or os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    found = []
    for name, directory, loader in BROWSERS:
        root = os.path.join(config_home, directory)
        profiles = [os.path.join(root, 'Default')] + sorted(glob.glob(os.path.join(glob.escape(root), 'Profile *')))
        for profile in profiles:
            # Newer versions keep the database in Network/, older ones in the profile itself.
            for relative in (os.path.join('Network', 'Cookies'), 'Cookies'):
                path = os.path.join(profile, relative)
                if os.path.isfile(path):
                    found.append((f'{name} ({os.path.basename(profile)})', loader, path))
                    break
    return found


def load_browser_cookies(config_home: Optional[str] = None):
    """The first browser profile that is logged in to Bilibili, as ``(cookies, label)``, or ``None``.

    Blocking: reads SQLite files and talks to the desktop keyring.
    """
    candidates = find_browser_cookie_files(config_home)
    if not candidates:
        logger.debug('no Chromium or Chrome profile found')
        return None
    import browser_cookie3
    for label, loader, path in candidates:
        try:
            jar = getattr(browser_cookie3, loader)(cookie_file=path, domain_name=COOKIE_DOMAIN)
        except Exception as e:  # BrowserCookieError, sqlite3.Error, keyring trouble...
            logger.warning('无法读取 %s 的cookies: %s', label, e)
            continue
        cookies = _from_cookiejar(jar)
        if LOGIN_COOKIE in cookies:
            return cookies, label
        logger.debug('%s is not logged in to Bilibili', label)
    return None


def load_cookie_file(path: str) -> http.cookies.SimpleCookie:
    """Cookies from a Netscape/Mozilla ``cookies.txt`` export."""
    jar = http.cookiejar.MozillaCookieJar(path)
    jar.load(ignore_discard=True)
    return _from_cookiejar(jar)


def sessdata_cookie(value: str) -> http.cookies.SimpleCookie:
    cookies = http.cookies.SimpleCookie()
    cookies[LOGIN_COOKIE] = value
    cookies[LOGIN_COOKIE]['domain'] = COOKIE_DOMAIN
    cookies[LOGIN_COOKIE]['path'] = '/'
    return cookies


class CookieSource:
    """Resolves the cookies for a room. The browser lookup is shared by all rooms and cached."""

    def __init__(self, use_browser: bool = True, sessdata_fallback: bool = False, max_age: float = 1800):
        self.use_browser = use_browser
        self.sessdata_fallback = sessdata_fallback
        self.max_age = max_age
        self._lock = asyncio.Lock()
        self._browser_result = None
        self._browser_checked_at: Optional[float] = None
        self._hinted_about_flag = False

    async def _browser_cookies(self):
        if not self.use_browser:
            return None
        async with self._lock:
            now = time.monotonic()
            if self._browser_checked_at is None or now - self._browser_checked_at >= self.max_age:
                try:
                    self._browser_result = await asyncio.to_thread(load_browser_cookies)
                except Exception:
                    logger.exception('读取浏览器cookies时出错')
                    self._browser_result = None
                self._browser_checked_at = now
            return self._browser_result

    async def for_room(self, cfg):
        """``(cookies, description of the source)``. The cookies are empty when running anonymously."""
        if cfg.use_cookies:
            try:
                cookies = load_cookie_file(cfg.cookies_file)
                if cookies:
                    return cookies, f'cookies文件 {cfg.cookies_file}'
                logger.warning('cookies文件 %s 中没有可用的 bilibili.com cookies', cfg.cookies_file)
            except Exception as e:
                logger.warning('读取cookies文件 %s 失败: %s', cfg.cookies_file, e)

        browser = await self._browser_cookies()
        if browser is not None:
            cookies, label = browser
            return cookies, f'浏览器 {label}'

        if cfg.cookies_sessdata:
            if self.sessdata_fallback:
                return sessdata_cookie(cfg.cookies_sessdata), '配置文件中的 SESSDATA'
            if not self._hinted_about_flag:
                self._hinted_about_flag = True
                logger.warning('没有找到浏览器登录信息。配置文件中的 cookies_sessdata 只在加上 --sessdata-fallback 时才会使用。')

        return http.cookies.SimpleCookie(), '未登录'
