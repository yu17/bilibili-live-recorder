import re

import blivedm.models.web as web_models
import pytest

from recorder import lar

START = 1796494700.0
STAMP = re.compile(r'\[(\d+?)\]\[([A-Z]+?)\]\((.+?)\)')

DANMAKU = web_models.DanmakuMessage(
    mode=1, font_size=25, color=16777215, timestamp=1796494741046, msg_type=0,
    msg='1 < 2 & so on', uid=123, uname='观众', admin=0, vip=0, svip=0, urank=10000, uname_color='',
    medal_level=30, medal_name='勋章', runame='主播', medal_room_id=545068, mcolor=2951253, special_medal='',
    user_level=20, ulevel_color=9868950, ulevel_rank='>50000', privilege_type=3,
)
GIFT = web_models.GiftMessage(
    gift_name='辣条', num=3, uname='观众', guard_level=0, uid=123, timestamp=1796494800, gift_id=1,
    gift_type=0, action='投喂', price=100, coin_type='silver', total_coin=300,
)
GUARD = web_models.GuardBuyMessage(
    uid=123, username='观众', guard_level=3, num=1, price=198000, gift_id=10003, gift_name='舰长',
    start_time=1796494900, end_time=1796494900,
)
SUPER_CHAT = web_models.SuperChatMessage(
    price=30, message='two\nlines', start_time=1796495000, end_time=1796495060, time=60, gift_id=12000,
    gift_name='醒目留言', uid=123, uname='观众', guard_level=0, user_level=20,
    background_color='#EDF5FF', background_price_color='#7497CD',
)


class FakeClient:
    room_id = 1000


def test_danmaku_line():
    line = lar.format_danmaku(DANMAKU, START)
    assert line == (
        '[1796494741046][DANMAKU](41.046,1,25,16777215,0)'
        '<123,"观众",20,9868950,&gt;50000,3,0,0,0,10000,>'
        '<勋章,30,545068,"主播",2951253,>1 &lt; 2 &amp; so on\n'
    )


def test_records_stay_on_one_line():
    line = lar.format_super_chat(SUPER_CHAT, START)
    assert line.count('\n') == 1 and line.endswith('>two lines\n')


def test_a_file_starts_with_a_popularity_record_at_time_zero(tmp_path):
    writer = lar.LarWriter(tmp_path / 'a.lar', popularity=7)
    writer.close()
    first = (tmp_path / 'a.lar').read_text(encoding='utf-8').splitlines()[0]
    match = STAMP.match(first)
    assert match.group(2) == 'POP'
    # LAR_analysis.py computes a file's start time from exactly this.
    assert float(match.group(3)) == 0.0
    assert first.endswith(')7')


def test_handler_writes_only_while_a_recording_is_open(tmp_path):
    handler = lar.LarHandler()
    handler._on_danmaku(FakeClient(), DANMAKU)  # no recording: dropped, and no error

    handler.writer = lar.LarWriter(tmp_path / 'a.lar')
    handler._on_heartbeat(FakeClient(), web_models.HeartbeatMessage(popularity=5))
    handler._on_danmaku(FakeClient(), DANMAKU)
    handler._on_gift(FakeClient(), GIFT)
    handler._on_buy_guard(FakeClient(), GUARD)
    handler._on_super_chat(FakeClient(), SUPER_CHAT)
    handler.writer.close()
    handler.writer = None
    handler._on_gift(FakeClient(), GIFT)

    tags = [STAMP.match(line).group(2) for line in (tmp_path / 'a.lar').read_text(encoding='utf-8').splitlines()]
    assert tags == ['POP', 'POP', 'DANMAKU', 'GIFT', 'GUARD', 'SUPERCHAT']
    assert handler.popularity == 5


def test_live_command_reaches_the_recorder():
    notices = []
    handler = lar.LarHandler(on_live=lambda: notices.append(1))
    handler.handle(FakeClient(), {'cmd': 'LIVE', 'roomid': 1000})
    handler.handle(FakeClient(), {'cmd': 'PREPARING', 'roomid': '1000'})
    assert notices == [1]


def test_client_stop_is_reported():
    stops = []
    handler = lar.LarHandler(on_stopped=stops.append)
    error = RuntimeError('init_room() failed')
    handler.on_client_stopped(FakeClient(), error)
    assert stops == [error]


def test_lar_analysis_can_parse_every_record_type():
    pytest.importorskip('matplotlib', reason='needs the "analysis" dependency group')
    pytest.importorskip('numpy', reason='needs the "analysis" dependency group')
    import LAR_analysis

    parser = LAR_analysis.LARParse()
    parser.stats_init(int(START * 1000))
    parse = {'DANMAKU': parser.parse_danmaku, 'GIFT': parser.parse_gift, 'GUARD': parser.parse_guard,
             'SUPERCHAT': parser.parse_sc, 'POP': parser.parse_pop}
    lines = [
        lar.format_popularity(START + 30, START, 9),
        lar.format_danmaku(DANMAKU, START),
        lar.format_gift(GIFT, START),
        lar.format_guard(GUARD, START, START + 200),
        lar.format_super_chat(SUPER_CHAT, START),
    ]
    for line in lines:
        info = parser.stampreg.match(line)
        parse[info.group(2)](int(info.group(1)), info.group(3), line[info.end():])

    danmaku = parser.cache_danmaku[0]
    assert (danmaku.uid, danmaku.guard, danmaku.medal_rid, danmaku.danmaku_text) == (123, 3, '545068', '1 &lt; 2 &amp; so on')
    assert parser.cache_gift_free[0].gift_coin_count == 300
    assert parser.total_guards_l3 == 1
    assert parser.total_income_sc == 30
    assert parser.max_pop == 9
