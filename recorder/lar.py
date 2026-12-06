"""Live Activity Record (``.lar``) files: danmaku, gifts, guards, SuperChats, red pockets, audience counts.

One record per line, parsed by ``LAR_analysis.py``::

    [<unix ms>][<TAG>](<meta>)<payload>

``<meta>`` always starts with the time in seconds since the file was opened,
which is what lines the record up with the video recorded alongside it.

``POP``        ``(rel)popularity``. The site retired the value, it is a constant 1 now. The
               record is kept as a time mark: one opens every file, one follows each heartbeat.
``DANMAKU``    ``(rel,mode,font_size,color,msg_type)``
               ``<uid,"uname",user_level,ulevel_color,ulevel_rank,privilege_type,admin,vip,svip,urank,uname_color>``
               ``<medal_name,medal_level,medal_room_id,"medal_anchor_name",medal_color,special_medal>text``
``GIFT``       ``(rel,gift_name,gift_id,gift_type,num,action,price)<uid,"uname",guard_level>coin_type,total_coin``
``GUARD``      ``(rel,gift_name,gift_id,num,price)<uid,"username",guard_level>start_time,end_time``
``SUPERCHAT``  ``(rel,gift_name,gift_id,color,price_color,start_time,end_time,duration,price)``
               ``<uid,"uname",user_level,guard_level>text``
``REDPOCKET``  ``(rel,gift_name,gift_id,rp_type,num,action,price)<uid,"uname",guard_level>gold,total_coin``
               The layout of ``GIFT``, with prices in gold coins like there.
``WATCHED``    ``(rel)num``. How many people have watched since the stream started ("N人看过").
               Only ever grows during a stream; arrives every few seconds.
``ONLINE``     ``(rel)online_count,count``. People in the room right now, and the length of the
               contribution ranking (高能用户). The two were equal whenever checked. Every few seconds.

``LIKES``      ``(rel)click_count``. Likes given since the stream started.
``FANS``       ``(rel)fans,fans_club``. Followers of the streamer and members of the fan club.
``REDPOCKETDRAW``  ``(rel,lot_id)json``. A red pocket's draw opened: what it hands out (``awards``),
               its ``total_price`` and when it ends.
``REDPOCKETWIN``   ``(rel,lot_id)json``. A draw finished: the winner list as the site sent it.
               The last two carry the command's ``data`` as one line of JSON, XML-escaped like
               all free text, without picture and link fields. The winner list has not been seen
               often enough to rely on a fixed layout, so nothing in it is picked apart here.

Which websocket commands end up in a file, and which are deliberately left out,
is decided by the command table of :class:`LarHandler` at the end of this module.

Free text is XML-escaped (``&``, ``<``, ``>``) so it cannot be mistaken for the
angle-bracket groups. A file always starts with a ``POP`` record at ``rel`` 0;
``LAR_analysis.py`` derives the start time of a file from its first record.
"""
import collections
import json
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


def format_red_pocket(data: dict, start: float) -> str:
    """A red pocket (红包) a viewer paid for: the ``data`` of a ``POPULARITY_RED_POCKET[_V2]_NEW`` command."""
    timestamp = data.get('current_time') or data['start_time']
    num = data.get('num', 1)
    # "price" counts 电池. The V2 command also states it in gold coins, at 100 to one 电池.
    price = data['price_gold'] if 'price_gold' in data else data['price'] * 100
    guard_level = (data.get('medal_info') or {}).get('guard_level', 0)
    return (
        f'[{timestamp * 1000}][REDPOCKET]({timestamp - start:.3f},{_text(data["gift_name"])},{data["gift_id"]},'
        f'{data.get("rp_type", 0)},{num},{_text(data.get("action", ""))},{price})'
        f'<{data["uid"]},"{_text(data["uname"])}",{guard_level}>gold,{price * num}\n'
    )


def format_watched(now: float, start: float, num: int) -> str:
    return f'[{int(now * 1000)}][WATCHED]({now - start:.3f}){num}\n'


def format_online(now: float, start: float, online_count: int, count: int) -> str:
    return f'[{int(now * 1000)}][ONLINE]({now - start:.3f}){online_count},{count}\n'


def format_likes(now: float, start: float, click_count: int) -> str:
    return f'[{int(now * 1000)}][LIKES]({now - start:.3f}){click_count}\n'


def format_fans(now: float, start: float, fans: int, fans_club: int) -> str:
    return f'[{int(now * 1000)}][FANS]({now - start:.3f}){fans},{fans_club}\n'


_BULKY = ('pic', 'url', 'face', 'icon')


def _compact(value):
    """A command's data without picture and link fields, which make up most of its size."""
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items() if not any(word in k for word in _BULKY)}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def format_red_pocket_event(tag: str, now: float, start: float, data: dict) -> str:
    """A ``REDPOCKETDRAW`` or ``REDPOCKETWIN`` record."""
    payload = json.dumps(_compact(data), ensure_ascii=False, separators=(',', ':'))
    return f'[{int(now * 1000)}][{tag}]({now - start:.3f},{data.get("lot_id", 0)}){_text(payload)}\n'


IGNORED_COMMANDS = {
    # Already recorded through another command; writing these as well would count an event twice.
    'GIFT_COMBO': 'combo banner for gifts that also arrive one by one as SEND_GIFT',
    'REVENUE_DISPLAY_EFFECT': 'on-screen effect of a purchase, seen for a guard that also arrived as GUARD_BUY',
    # Rankings and widgets.
    'GUARD_HONOR_THOUSAND': 'the 千舰 honour list changed',
    'RANK_CHANGED': 'position of the room on a site ranking',
    'WIDGET_GIFT_STAR_PROCESS_V2': 'progress of the 礼物星球 widget',
    # Prompts and notices shown to viewers.
    'ANCHOR_LOT_NOTICE': 'hint about the 天选时刻 lottery',
    'COMMON_NOTICE_DANMAKU': 'system notice in the chat',
    'FLOW_REWARD_CARD': 'promotion card for another room',
    'LIKE_GUIDE_USER': 'prompt asking viewers to like the stream',
    # Player and voice link (连麦) state.
    'PLAYURL_RELOAD': 'the player is told to fetch new stream addresses',
    'PLAYURL_RELOAD_MASTER': 'the player is told to fetch new stream addresses',
    'VOICE_JOIN_LIST': 'voice link state',
    'VOICE_JOIN_ROOM_COUNT_INFO': 'voice link state',
    'VOICE_JOIN_SWITCH': 'voice link state',
    'VOICE_JOIN_SWITCH_V2': 'voice link state',
}
"""Commands looked at and found to hold nothing for a ``.lar`` file, with what they are.

blivedm has such a list of its own. A command on neither list is logged once per
run, with its content, as ``unknown cmd``: that is how new ones get noticed.
"""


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
        self._red_pockets = collections.deque(maxlen=64)
        self._red_pocket_events = collections.deque(maxlen=128)

    def _live_callback(self, client, command: dict):
        if self._on_live is not None:
            self._on_live()

    def _red_pocket_callback(self, client, command: dict):
        data = command.get('data') or {}
        # Should one red pocket ever be announced by both commands, it is still one purchase.
        lot_id = data.get('lot_id')
        if lot_id is not None:
            if lot_id in self._red_pockets:
                return
            self._red_pockets.append(lot_id)
        self._write(lambda start: format_red_pocket(data, start))

    def _watched_callback(self, client, command: dict):
        num = (command.get('data') or {}).get('num')
        if isinstance(num, int):
            now = time.time()
            self._write(lambda start: format_watched(now, start, num))

    def _online_callback(self, client, command: dict):
        data = command.get('data') or {}
        count = data.get('count')
        online_count = data.get('online_count', count)
        if isinstance(count, int) and isinstance(online_count, int):
            now = time.time()
            self._write(lambda start: format_online(now, start, online_count, count))

    def _likes_callback(self, client, command: dict):
        click_count = (command.get('data') or {}).get('click_count')
        if isinstance(click_count, int):
            now = time.time()
            self._write(lambda start: format_likes(now, start, click_count))

    def _fans_callback(self, client, command: dict):
        data = command.get('data') or {}
        fans, fans_club = data.get('fans'), data.get('fans_club')
        if isinstance(fans, int) and isinstance(fans_club, int):
            now = time.time()
            self._write(lambda start: format_fans(now, start, fans, fans_club))

    def _red_pocket_event(self, tag: str, command: dict):
        data = command.get('data')
        if not isinstance(data, dict):
            return
        # The old and the V2 command may both report the same draw.
        key = (tag, data.get('lot_id'))
        if key[1] is not None:
            if key in self._red_pocket_events:
                return
            self._red_pocket_events.append(key)
        now = time.time()
        self._write(lambda start: format_red_pocket_event(tag, now, start, data))

    def _red_pocket_draw_callback(self, client, command: dict):
        self._red_pocket_event('REDPOCKETDRAW', command)

    def _red_pocket_winners_callback(self, client, command: dict):
        self._red_pocket_event('REDPOCKETWIN', command)

    # The command table: websocket command -> what to do with it. blivedm's own table covers
    # danmaku, gifts, guards and SuperChats and calls the _on_...() methods below for them.
    _CMD_CALLBACK_DICT = blivedm.BaseHandler._CMD_CALLBACK_DICT.copy()
    # blivedm only logs this one. It is what starts a recording without waiting for the next poll.
    _CMD_CALLBACK_DICT['LIVE'] = _live_callback
    _CMD_CALLBACK_DICT['POPULARITY_RED_POCKET_NEW'] = _red_pocket_callback
    _CMD_CALLBACK_DICT['POPULARITY_RED_POCKET_V2_NEW'] = _red_pocket_callback
    _CMD_CALLBACK_DICT['POPULARITY_RED_POCKET_START'] = _red_pocket_draw_callback
    _CMD_CALLBACK_DICT['POPULARITY_RED_POCKET_V2_START'] = _red_pocket_draw_callback
    _CMD_CALLBACK_DICT['POPULARITY_RED_POCKET_WINNER_LIST'] = _red_pocket_winners_callback
    _CMD_CALLBACK_DICT['POPULARITY_RED_POCKET_V2_WINNER_LIST'] = _red_pocket_winners_callback
    # Counters. blivedm knows these commands but drops them.
    _CMD_CALLBACK_DICT['WATCHED_CHANGE'] = _watched_callback
    _CMD_CALLBACK_DICT['ONLINE_RANK_COUNT'] = _online_callback
    _CMD_CALLBACK_DICT['LIKE_INFO_V3_UPDATE'] = _likes_callback
    _CMD_CALLBACK_DICT['ROOM_REAL_TIME_MESSAGE_UPDATE'] = _fans_callback
    # A callback of None marks a command as known, with nothing to do.
    _CMD_CALLBACK_DICT.update(dict.fromkeys(IGNORED_COMMANDS))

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
