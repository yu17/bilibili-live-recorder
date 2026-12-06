"""Where a room's Bilibili login cookies come from.

A login matters twice: without one the stream is capped below 原画, and danmaku
arrive with masked user names and a UID of 0. Sources, in the order tried:

1. ``browser``: every Chromium profile, then every Chrome profile, is checked
   for a Bilibili login and the first one found is used. The browser keeps its
   cookies fresh by itself, so this needs no maintenance.
2. ``file``: the cookie file named by ``cookies_file`` in the config.
3. ``sessdata``: ``cookies_sessdata`` from the config. A hand-copied SESSDATA
   expires silently, hence last.

The first source that yields a login (a ``SESSDATA`` cookie) wins; with none the
recorder runs anonymously. The ``--cookies-browser``, ``--cookies-file`` and
``--cookies-sessdata`` flags restrict the search to the sources named.

Reading a browser's cookies needs the key the browser stored in the desktop
keyring (GNOME Keyring or KWallet), so it only works where that keyring is
reachable and unlocked: in the desktop session or a systemd user service, not
from a bare SSH login or a system service. A failure is logged and treated as
"no browser cookies" until a later attempt succeeds.

Logins change while the recorder runs: the browser renews its cookies, somebody
logs in or out, a keyring gets unlocked, a cookie file is replaced. The browser
lookup is therefore cached only for as long as the cookie databases stay
untouched (see :func:`browser_stamp`), and :mod:`recorder.watch` checks all
sources regularly so that a change reaches the rooms without waiting for their
next recording.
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


def file_stamp(path: str):
    """Changes whenever the file at ``path`` is written, replaced, created or removed."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def browser_stamp(config_home: Optional[str] = None):
    """Changes whenever a browser writes to one of its cookie databases, or a profile comes or goes.

    Costs a few ``stat`` calls, so it can be compared often; the databases are
    only read again when it differs.
    """
    return tuple(
        # SQLite may hold recent writes in a journal next to the database.
        (label, path, file_stamp(path), file_stamp(path + '-wal'), file_stamp(path + '-journal'))
        for label, _, path in find_browser_cookie_files(config_home)
    )


def load_browser_cookies(config_home: Optional[str] = None, errors: Optional[dict] = None):
    """The first browser profile that is logged in to Bilibili, as ``(cookies, label)``, or ``None``.

    Profiles that could not be read are logged, or, when ``errors`` is given,
    recorded there as ``label -> message`` for the caller to report.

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
            if errors is None:
                logger.warning('无法读取 %s 的cookies: %s', label, e)
            else:
                errors[label] = str(e) or type(e).__name__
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


SOURCES = ('browser', 'file', 'sessdata')
"""All cookie sources, in the order they are tried."""


class CookieSource:
    """Resolves the cookies for a room. The browser lookup is shared by all rooms and cached.

    :param sources: the sources to consider. ``None`` means all of them, quietly
        skipping those a room has no setting for. Naming sources explicitly (the
        command line flags do) also makes it worth a warning when one of them
        turns out not to be configured.
    :param max_age: the browser is read again after this many seconds even if
        its cookie databases look untouched, so that expired cookies drop out.
    :param retry_after: while a profile cannot be read (a locked keyring, say),
        the lookup is repeated no more often than this.
    """

    def __init__(self, sources=None, max_age: float = 1800, retry_after: float = 20):
        unknown = set(sources or ()) - set(SOURCES)
        if unknown:
            raise ValueError(f'unknown cookie source: {sorted(unknown)}')
        self.explicit = bool(sources)
        self.sources = tuple(s for s in SOURCES if not sources or s in sources)
        self.max_age = max_age
        self.retry_after = retry_after
        self._lock = asyncio.Lock()
        self._browser_result = None
        self._browser_checked_at: Optional[float] = None
        self._browser_stamp = None
        self._browser_errors = {}
        self._warned = set()

    def _warn_once(self, message: str, *args):
        """These lookups repeat before every recording; say each thing only once."""
        if (message, args) not in self._warned:
            self._warned.add((message, args))
            logger.warning(message, *args)

    def _browser_is_stale(self, stamp) -> bool:
        if self._browser_checked_at is None:
            return True
        age = time.monotonic() - self._browser_checked_at
        if age >= self.max_age or (self._browser_errors and age >= self.retry_after):
            return True
        return stamp != self._browser_stamp

    async def _browser_cookies(self, force: bool = False):
        async with self._lock:
            # Taken before reading: a write that lands during the read shows up as a change next time.
            stamp = browser_stamp()
            if force or self._browser_is_stale(stamp):
                errors = {}
                try:
                    result = await asyncio.to_thread(load_browser_cookies, None, errors)
                except Exception as e:
                    logger.exception('读取浏览器cookies时出错')
                    result = None
                    errors['浏览器'] = str(e) or type(e).__name__
                self._report_browser_errors(errors)
                held = self._browser_result
                if result is None and held is not None and (held[1] in errors or '浏览器' in errors):
                    # The profile our login came from could not be looked at, which is not the
                    # same as "logged out": a database caught mid-write or a keyring locked
                    # again does not make the login we hold invalid.
                    result = held
                self._browser_result = result
                self._browser_stamp = stamp
                self._browser_checked_at = time.monotonic()
            return self._browser_result

    def _report_browser_errors(self, errors: dict):
        """The lookup repeats while it fails, so only say what changed."""
        for label, message in errors.items():
            if self._browser_errors.get(label) != message:
                logger.warning('无法读取 %s 的cookies: %s', label, message)
        for label in self._browser_errors.keys() - errors.keys():
            logger.info('%s 的cookies已恢复可读', label)
        self._browser_errors = errors

    async def refresh(self, force: bool = False) -> bool:
        """Look at the browser again if anything suggests its cookies changed (or ``force``).

        Returns whether the login found there is a different one than before.
        Cookie files and config settings are read on every :meth:`for_room` call
        and need no refreshing.
        """
        if 'browser' not in self.sources:
            return False
        before = self._browser_result
        return await self._browser_cookies(force) != before

    async def for_room(self, cfg):
        """``(cookies, description of the source)``. The cookies are empty when running anonymously."""
        for source in self.sources:
            found = await getattr(self, f'_from_{source}')(cfg)
            if found is not None:
                return found
        return http.cookies.SimpleCookie(), '未登录'

    async def _from_browser(self, cfg):
        browser = await self._browser_cookies()
        if browser is None:
            if self.explicit:
                self._warn_once('没有在 Chromium / Chrome 中找到B站的登录信息')
            return None
        cookies, label = browser
        return cookies, f'浏览器 {label}'

    async def _from_file(self, cfg):
        if not cfg.cookies_file:
            if self.explicit:
                self._warn_once('直播间 %s 没有配置 cookies_file', cfg.room_id)
            return None
        try:
            cookies = load_cookie_file(cfg.cookies_file)
        except Exception as e:
            self._warn_once('读取cookies文件 %s 失败: %s', cfg.cookies_file, str(e))
            return None
        if LOGIN_COOKIE not in cookies:
            self._warn_once('cookies文件 %s 中没有有效的登录信息（SESSDATA 缺失或已过期）', cfg.cookies_file)
            return None
        return cookies, f'cookies文件 {cfg.cookies_file}'

    async def _from_sessdata(self, cfg):
        if not cfg.cookies_sessdata:
            if self.explicit:
                self._warn_once('直播间 %s 没有配置 cookies_sessdata', cfg.room_id)
            return None
        return sessdata_cookie(cfg.cookies_sessdata), '配置文件中的 SESSDATA'
