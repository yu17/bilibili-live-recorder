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


# Trimmed to the fields that are used, from commands seen in production (names and IDs replaced).
RED_POCKET = {
    'lot_id': 1, 'start_time': 1796494900, 'current_time': 1796494900, 'uname': '观众', 'uid': 123,
    'action': '送出', 'num': 1, 'gift_name': '红包', 'gift_id': 13000, 'price': 1000,
    'medal_info': {'medal_level': 19, 'guard_level': 3}, 'rp_type': 0,
}
RED_POCKET_V2 = {
    'lot_id': 2, 'start_time': 1796494950, 'current_time': 1796494950, 'uname': 'a < b', 'uid': 456,
    'action': '送出', 'num': 1, 'gift_name': '电池红包', 'gift_id': 13000, 'price': 20, 'price_gold': 2000,
    'medal_info': None, 'rp_type': 3,
}


# The draw of RED_POCKET_V2 opening, as seen in production, and a winner list. No winner list has
# been captured yet, so that one only stands for "some JSON the site sent".
RED_POCKET_DRAW = {
    'lot_id': 2, 'sender_uid': 456, 'sender_name': 'a < b', 'sender_face': 'https://example.org/face.webp',
    'end_time': 1796495250, 'h5_url': 'https://example.org/draw?id=2',
    'awards': [{'gift_id': 0, 'gift_name': '电池红包', 'gift_pic': 'https://example.org/gift.png', 'num': 10}],
    'total_price': 2000, 'rp_type': 3, 'icon_url': 'https://example.org/icon.png',
}
RED_POCKET_WINNERS = {'lot_id': 2, 'total_num': 1, 'winner_info': [[789, '观众 (a)', 5, 0]]}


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
    lines = [
        lar.format_danmaku(DANMAKU, START),
        lar.format_gift(GIFT, START),
        lar.format_guard(GUARD, START, START + 200),
        lar.format_super_chat(SUPER_CHAT, START),
        lar.format_red_pocket(RED_POCKET, START),
        lar.format_popularity(START + 600, START, 1),
    ]
    for line in lines:
        info = parser.stampreg.match(line)
        parser.parse_record(info, line)

    danmaku = parser.cache_danmaku[0]
    assert (danmaku.uid, danmaku.guard, danmaku.medal_rid, danmaku.danmaku_text) == (123, 3, '545068', '1 &lt; 2 &amp; so on')
    assert parser.cache_gift_free[0].gift_coin_count == 300
    assert parser.total_guards_l3 == 1
    assert parser.total_income_sc == 30
    # A red pocket is reported on its own, not as income.
    assert parser.total_redpocket == 100
    assert parser.total_income == 30
    # The popularity value is no longer used, but its record still extends the timeline.
    assert parser.abstime == int((START + 600) * 1000)


def test_the_public_chart_is_drawn_without_a_popularity_axis(tmp_path):
    pytest.importorskip('matplotlib', reason='needs the "analysis" dependency group')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import LAR_analysis

    path = tmp_path / 'a.lar'
    path.write_text(
        lar.format_popularity(START, START, 1)
        + lar.format_danmaku(DANMAKU, START)
        + lar.format_red_pocket(RED_POCKET, START)
        + lar.format_watched(START + 70, START, 1500)
        + lar.format_online(START + 71, START, 800, 790)
        + lar.format_watched(START + 250, START, 2600)
        + lar.format_online(START + 251, START, 950, 950)
        + lar.format_likes(START + 60, START, 2444)
        + lar.format_likes(START + 240, START, 8763)
        + lar.format_fans(START + 65, START, 1262574, 6002)
        + lar.format_fans(START + 245, START, 1262578, 6040)
        + lar.format_red_pocket_event('REDPOCKETDRAW', START + 100, START, RED_POCKET_DRAW)
        + lar.format_red_pocket_event('REDPOCKETWIN', START + 280, START, RED_POCKET_WINNERS)
        + lar.format_popularity(START + 300, START, 1),
        encoding='utf-8',
    )
    parser = LAR_analysis.LARParse()
    parser.report_generation_flag = 1 | 2 | 4
    parser.parse([str(path)])
    labels = [axis.get_ylabel() for figure in map(plt.figure, plt.get_fignums()) for axis in figure.axes]
    plt.close('all')
    assert '弹幕（条/分）' in labels and '看过（人）' in labels and '人气' not in labels
    assert (tmp_path / 'a.clipguide.png').stat().st_size > 0
    report = (tmp_path / 'a.sensitive.txt').read_text()
    assert '红包,100.0千金瓜子' in report and '人气' not in report
    assert '看过人数,2600人' in report and '最高在线人数,950人' in report
    assert '点赞数,8763' in report
    assert '粉丝数,1262578人（+4）' in report and '粉丝团,6040人（+38）' in report
    assert '红包抽奖,1次开奖,1份中奖名单' in report
    # The red pocket events come back as the data that was recorded, minus pictures and links.
    assert parser.redpocket_draws == [(2, {
        'lot_id': 2, 'sender_uid': 456, 'sender_name': 'a < b', 'end_time': 1796495250,
        'awards': [{'gift_id': 0, 'gift_name': '电池红包', 'num': 10}], 'total_price': 2000, 'rp_type': 3,
    })]
    assert parser.redpocket_wins == [(2, {'lot_id': 2, 'total_num': 1, 'winner_info': [[789, '观众 (a)', 5, 0]]})]
    # One value per minute: nothing before the first count, then the latest one, repeated through quiet minutes.
    watched = parser.trend_watched
    assert watched[0] != watched[0] and watched[1:] == [1500, 1500, 1500, 2600, 2600]


def test_files_without_a_watched_count_get_a_chart_without_that_axis(tmp_path):
    pytest.importorskip('matplotlib', reason='needs the "analysis" dependency group')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import LAR_analysis

    path = tmp_path / 'old.lar'
    path.write_text(
        lar.format_popularity(START, START, 1) + lar.format_danmaku(DANMAKU, START)
        + lar.format_popularity(START + 120, START, 1),
        encoding='utf-8',
    )
    parser = LAR_analysis.LARParse()
    parser.report_generation_flag = 1
    parser.parse([str(path)])
    labels = [axis.get_ylabel() for figure in map(plt.figure, plt.get_fignums()) for axis in figure.axes]
    plt.close('all')
    assert '弹幕（条/分）' in labels and '看过（人）' not in labels


def test_audience_counts_are_recorded(tmp_path):
    handler = lar.LarHandler()
    handler.writer = lar.LarWriter(tmp_path / 'a.lar')
    # As sent by the site.
    handler.handle(FakeClient(), {'cmd': 'WATCHED_CHANGE', 'data': {
        'num': 1074, 'text_small': '1074', 'text_large': '1074人看过'}})
    handler.handle(FakeClient(), {'cmd': 'ONLINE_RANK_COUNT', 'data': {
        'count': 848, 'count_text': '848', 'online_count': 851, 'online_count_text': '851'}})
    handler.handle(FakeClient(), {'cmd': 'ONLINE_RANK_COUNT', 'data': {'count': 9}})  # the older form
    handler.handle(FakeClient(), {'cmd': 'WATCHED_CHANGE', 'data': {'text_small': '1.2万'}})  # nothing usable
    handler.writer.close()
    records = (tmp_path / 'a.lar').read_text(encoding='utf-8').splitlines()[1:]
    assert [(STAMP.match(r).group(2), r[STAMP.match(r).end():]) for r in records] == [
        ('WATCHED', '1074'), ('ONLINE', '851,848'), ('ONLINE', '9,9'),
    ]


def test_red_pocket_prices_are_written_in_gold_coins():
    # "price" counts 电池, worth 100 gold coins each.
    assert lar.format_red_pocket(RED_POCKET, START) == (
        '[1796494900000][REDPOCKET](200.000,红包,13000,0,1,送出,100000)<123,"观众",3>gold,100000\n'
    )
    # The newer command states the gold price itself.
    assert lar.format_red_pocket(RED_POCKET_V2, START) == (
        '[1796494950000][REDPOCKET](250.000,电池红包,13000,3,1,送出,2000)<456,"a &lt; b",0>gold,2000\n'
    )


def test_a_red_pocket_is_recorded_once(tmp_path):
    handler = lar.LarHandler()
    handler.writer = lar.LarWriter(tmp_path / 'a.lar')
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_NEW', 'data': RED_POCKET})
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_V2_NEW', 'data': RED_POCKET})  # same lot_id
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_V2_NEW', 'data': RED_POCKET_V2})
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_V2_NEW', 'data': {'lot_id': 3}})  # malformed
    handler.writer.close()
    tags = [STAMP.match(line).group(2) for line in (tmp_path / 'a.lar').read_text(encoding='utf-8').splitlines()]
    assert tags == ['POP', 'REDPOCKET', 'REDPOCKET']


def test_reviewed_commands_are_not_reported_as_unknown(caplog):
    handler = lar.LarHandler()
    for cmd in lar.IGNORED_COMMANDS:
        handler.handle(FakeClient(), {'cmd': cmd, 'data': {}})
    assert not caplog.records
    handler.handle(FakeClient(), {'cmd': 'SOMETHING_BILIBILI_ADDS_NEXT_YEAR', 'data': {'x': 1}})
    assert 'unknown cmd=SOMETHING_BILIBILI_ADDS_NEXT_YEAR' in caplog.text


def test_counters_are_recorded(tmp_path):
    handler = lar.LarHandler()
    handler.writer = lar.LarWriter(tmp_path / 'a.lar')
    # As sent by the site.
    handler.handle(FakeClient(), {'cmd': 'LIKE_INFO_V3_UPDATE', 'data': {'click_count': 2444}})
    handler.handle(FakeClient(), {'cmd': 'ROOM_REAL_TIME_MESSAGE_UPDATE', 'data': {
        'roomid': 1000, 'fans': 1262574, 'red_notice': -1, 'fans_club': 6002}})
    handler.handle(FakeClient(), {'cmd': 'LIKE_INFO_V3_UPDATE', 'data': {}})  # nothing usable
    handler.handle(FakeClient(), {'cmd': 'ROOM_REAL_TIME_MESSAGE_UPDATE', 'data': {'fans': 5}})
    handler.writer.close()
    records = (tmp_path / 'a.lar').read_text(encoding='utf-8').splitlines()[1:]
    assert [(STAMP.match(r).group(2), r[STAMP.match(r).end():]) for r in records] == [
        ('LIKES', '2444'), ('FANS', '1262574,6002'),
    ]


def test_red_pocket_draws_and_winner_lists_are_kept_as_json(tmp_path):
    handler = lar.LarHandler()
    handler.writer = lar.LarWriter(tmp_path / 'a.lar')
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_V2_START', 'data': RED_POCKET_DRAW})
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_START', 'data': RED_POCKET_DRAW})  # same draw
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_WINNER_LIST', 'data': RED_POCKET_WINNERS})
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_V2_WINNER_LIST', 'data': RED_POCKET_WINNERS})
    handler.handle(FakeClient(), {'cmd': 'POPULARITY_RED_POCKET_V2_WINNER_LIST', 'data': None})
    handler.writer.close()
    draw, winners = (tmp_path / 'a.lar').read_text(encoding='utf-8').splitlines()[1:]
    match = STAMP.match(draw)
    assert match.group(2) == 'REDPOCKETDRAW' and match.group(3).endswith(',2')
    payload = draw[match.end():]
    # One line, nothing that could be taken for an angle-bracket group, and no pictures or links.
    assert '<' not in payload and 'a &lt; b' in payload and 'example.org' not in payload
    assert '"awards":[{"gift_id":0,"gift_name":"电池红包","num":10}]' in payload
    match = STAMP.match(winners)
    assert match.group(2) == 'REDPOCKETWIN'
    assert winners[match.end():] == '{"lot_id":2,"total_num":1,"winner_info":[[789,"观众 (a)",5,0]]}'
