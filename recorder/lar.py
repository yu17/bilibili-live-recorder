"""Live Activity Record (``.lar``) files: danmaku, gifts, guards and SuperChats.

One record per line, parsed by ``LAR_analysis.py``::

    [<unix ms>][<TAG>](<meta>)<payload>

``<meta>`` always starts with the time in seconds since the file was opened,
which is what lines the record up with the video recorded alongside it.

``POP``        ``(rel)popularity``
``DANMAKU``    ``(rel,mode,font_size,color,msg_type)``
               ``<uid,"uname",user_level,ulevel_color,ulevel_rank,privilege_type,admin,vip,svip,urank,uname_color>``
               ``<medal_name,medal_level,medal_room_id,"medal_anchor_name",medal_color,special_medal>text``
``GIFT``       ``(rel,gift_name,gift_id,gift_type,num,action,price)<uid,"uname",guard_level>coin_type,total_coin``
``GUARD``      ``(rel,gift_name,gift_id,num,price)<uid,"username",guard_level>start_time,end_time``
``SUPERCHAT``  ``(rel,gift_name,gift_id,color,price_color,start_time,end_time,duration,price)``
               ``<uid,"uname",user_level,guard_level>text``

Free text is XML-escaped (``&``, ``<``, ``>``) so it cannot be mistaken for the
angle-bracket groups. A file always starts with a ``POP`` record at ``rel`` 0;
``LAR_analysis.py`` derives the start time of a file from its first record.
"""
import logging
import time
import xml.sax.saxutils as xmlutil
from typing import Callable, Optional

import blivedm
import blivedm.models.web as web_models

logger = logging.getLogger(__name__)


def _text(value) -> str:
    """Escape free text and keep it on one line."""
    return xmlutil.escape(str(value)).replace('\r', ' ').replace('\n', ' ')


def format_popularity(now: float, start: float, popularity: int) -> str:
    return f'[{int(now * 1000)}][POP]({now - start:.3f}){popularity}\n'


def format_danmaku(m: web_models.DanmakuMessage, start: float) -> str:
    rel = m.timestamp / 1000 - start
    return (
        f'[{m.timestamp}][DANMAKU]({rel:.3f},{m.mode},{m.font_size},{m.color},{m.msg_type})'
        f'<{m.uid},"{_text(m.uname)}",{m.user_level},{m.ulevel_color},{_text(m.ulevel_rank)},'
        f'{m.privilege_type},{m.admin},{m.vip},{m.svip},{m.urank},{m.uname_color}>'
        f'<{_text(m.medal_name)},{m.medal_level},{m.medal_room_id},"{_text(m.runame)}",{m.mcolor},{m.special_medal}>'
        f'{_text(m.msg)}\n'
    )


def format_gift(m: web_models.GiftMessage, start: float) -> str:
    return (
        f'[{m.timestamp * 1000}][GIFT]({m.timestamp - start:.3f},{m.gift_name},{m.gift_id},{m.gift_type},'
        f'{m.num},{m.action},{m.price})'
        f'<{m.uid},"{m.uname}",{m.guard_level}>{m.coin_type},{m.total_coin}\n'
    )


def format_guard(m: web_models.GuardBuyMessage, start: float, now: float) -> str:
    return (
        f'[{int(now * 1000)}][GUARD]({now - start:.3f},{m.gift_name},{m.gift_id},{m.num},{m.price})'
        f'<{m.uid},"{_text(m.username)}",{m.guard_level}>{m.start_time},{m.end_time}\n'
    )


def format_super_chat(m: web_models.SuperChatMessage, start: float) -> str:
    color = int(m.background_color[1:], 16)
    price_color = int(m.background_price_color[1:], 16)
    return (
        f'[{m.start_time * 1000}][SUPERCHAT]({m.start_time - start:.3f},{m.gift_name},{m.gift_id},{color},'
        f'{price_color},{m.start_time},{m.end_time},{m.time},{m.price})'
        f'<{m.uid},"{_text(m.uname)}",{m.user_level},{m.guard_level}>{_text(m.message)}\n'
    )


class LarWriter:
    """An open ``.lar`` file. Relative times count from the moment it was opened."""

    def __init__(self, path, popularity: int = 0):
        self.path = path
        self.start = time.time()
        self.records = 0
        self._file = open(path, 'a', encoding='utf-8')
        self._file.write(format_popularity(self.start, self.start, popularity))
        self._file.flush()

    def write(self, line: str):
        self._file.write(line)
        # A record is small and a crash should not lose the ones already received.
        self._file.flush()
        self.records += 1

    def close(self):
        self._file.close()


class LarHandler(blivedm.BaseHandler):
    """blivedm message handler for one room.

    The danmaku connection stays open for the whole run. Records are written only
    while ``writer`` is set, which the recorder does for the duration of a
    recording. Independently of that, a ``LIVE`` command (the streamer went live)
    is passed to ``on_live`` so the recorder does not have to wait for its next poll.
    """

    def __init__(
        self,
        on_live: Optional[Callable[[], None]] = None,
        on_stopped: Optional[Callable[[Optional[Exception]], None]] = None,
    ):
        self.writer: Optional[LarWriter] = None
        self.popularity = 0
        self._on_live = on_live
        self._on_stopped = on_stopped

    def _live_callback(self, client, command: dict):
        if self._on_live is not None:
            self._on_live()

    # blivedm only logs these two; LIVE is the one worth acting on.
    _CMD_CALLBACK_DICT = blivedm.BaseHandler._CMD_CALLBACK_DICT.copy()
    _CMD_CALLBACK_DICT['LIVE'] = _live_callback

    def on_client_stopped(self, client, exception: Optional[Exception]):
        if self._on_stopped is not None:
            self._on_stopped(exception)

    def _write(self, make_line):
        writer = self.writer
        if writer is None:
            return
        try:
            writer.write(make_line(writer.start))
        except Exception:
            # One odd message or a full disk must not take the connection down.
            logger.exception('failed to write a record to %s', writer.path)

    def _on_heartbeat(self, client, message: web_models.HeartbeatMessage):
        self.popularity = message.popularity
        now = time.time()
        self._write(lambda start: format_popularity(now, start, message.popularity))

    def _on_danmaku(self, client, message: web_models.DanmakuMessage):
        self._write(lambda start: format_danmaku(message, start))

    def _on_gift(self, client, message: web_models.GiftMessage):
        self._write(lambda start: format_gift(message, start))

    def _on_buy_guard(self, client, message: web_models.GuardBuyMessage):
        now = time.time()
        self._write(lambda start: format_guard(message, start, now))

    def _on_super_chat(self, client, message: web_models.SuperChatMessage):
        self._write(lambda start: format_super_chat(message, start))
