"""Keeping the rooms' logins current while the recorder runs.

A login can change in four places: the browser's cookie databases (renewed
cookies, logging in or out, a keyring that becomes readable), a cookie file, the
login settings in the config file, and the keyring. :class:`LoginWatcher` looks
at all of them every :data:`CHECK_INTERVAL` seconds. Looking is cheap and purely
local: it compares file modification times, and only reads a file again when
its time changed (or, for the browser, while the last attempt failed, which is
how an unlocked keyring gets noticed). Nothing is sent to Bilibili unless a
room's login really changed.

A check can also be asked for at any time with ``SIGUSR1`` (``systemctl reload``
when run as a service, see the README). That one re-reads everything regardless
of modification times and reports the logins in use.

From the config file only the login settings (``cookies_file`` and
``cookies_sessdata``) are taken over. Rooms and all other settings are read once,
at startup.
"""
import asyncio
import collections
import dataclasses
import logging
from typing import Optional

from .config import ConfigError, load_config
from .cookies import CookieSource, file_stamp

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 30.0

LOGIN_SETTINGS = ('cookies_file', 'cookies_sessdata')
"""The config settings that are applied while running."""


class LoginWatcher:
    """
    :param recorders: the rooms. Each needs ``cfg``, ``refresh_login()`` and ``login_description``.
    :param config_path: the config file to follow, if any.
    """

    def __init__(
        self,
        source: CookieSource,
        recorders,
        config_path: Optional[str] = None,
        interval: float = CHECK_INTERVAL,
    ):
        self._source = source
        self._recorders = list(recorders)
        self._config_path = config_path
        self._interval = interval
        self._wake = asyncio.Event()
        # Taken now, before the rooms look their login up for the first time, so that
        # nothing written between their lookup and our first check goes unnoticed.
        self._stamps = self._file_stamps()

    def _file_stamps(self) -> dict:
        paths = set()
        if self._config_path:
            paths.add(self._config_path)
        if 'file' in self._source.sources:
            paths.update(r.cfg.cookies_file for r in self._recorders if r.cfg.cookies_file)
        return {path: file_stamp(path) for path in paths}

    def check_now(self):
        """Ask for a full check right away. Meant to be called from a signal handler of the event loop."""
        self._wake.set()

    async def run(self):
        while True:
            try:
                async with asyncio.timeout(self._interval):
                    await self._wake.wait()
            except TimeoutError:
                pass
            requested = self._wake.is_set()
            self._wake.clear()
            try:
                await self.check(requested)
            except Exception:
                logger.exception('检查登录信息时出错')

    async def check(self, requested: bool = False) -> bool:
        """One round. Returns whether the rooms were told to look their login up again.

        :param requested: somebody asked for this check: read everything again
            whether or not it looks changed, and report the outcome.
        """
        if requested:
            logger.info('收到信号，重新检查登录信息')
        stamps = self._file_stamps()
        touched = {path for path in stamps.keys() | self._stamps.keys() if stamps.get(path) != self._stamps.get(path)}
        self._stamps = stamps
        changed = bool(touched - {self._config_path})
        if self._config_path and (requested or self._config_path in touched):
            if self._reload_config():
                changed = True
                self._stamps = self._file_stamps()  # the rooms may name other cookie files now
        if await self._source.refresh(force=requested):
            changed = True
        if changed or requested:
            for recorder in self._recorders:
                await recorder.refresh_login()
        if requested:
            logins = collections.Counter(r.login_description or '尚未查询' for r in self._recorders)
            logger.info('当前登录信息: %s', '；'.join(f'{login}（{n} 个直播间）' for login, n in logins.items()))
        return changed

    def _reload_config(self) -> bool:
        """Take the login settings over from the config file. Returns whether any room's changed."""
        try:
            rooms = {cfg.room_id: cfg for cfg in load_config(self._config_path)}
        except ConfigError as e:
            logger.warning('配置文件有改动但无法读取，继续使用原有设置: %s', e)
            return False
        updated, other_changes = 0, False
        for recorder in self._recorders:
            old = recorder.cfg
            new = rooms.pop(old.room_id, None)
            if new is None:
                other_changes = True
                continue
            login = {name: getattr(new, name) for name in LOGIN_SETTINGS}
            with_new_login = dataclasses.replace(old, **login)
            if with_new_login != new:
                other_changes = True
            if with_new_login != old:
                recorder.cfg = with_new_login
                updated += 1
        if rooms:
            other_changes = True
        if updated:
            logger.info('已应用配置文件中新的登录设置（%d 个直播间）', updated)
        if other_changes:
            logger.warning('配置文件中登录设置以外的改动（房间列表、其它设置）要重启程序后才生效')
        return updated > 0
