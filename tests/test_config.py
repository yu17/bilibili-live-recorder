import os

import pytest

from recorder.config import ConfigError, parse_config


def test_rooms_inherit_defaults_and_may_override_them():
    rooms = parse_config({
        'default': {'check_interval': 120, 'saving_path': '/data/rec', 'capture_danmaku': False},
        'rooms': [{'room_id': 1}, {'room_id': 2, 'check_interval': 30, 'capture_danmaku': True}],
    })
    assert [(r.room_id, r.check_interval, r.capture_danmaku) for r in rooms] == [(1, 120, False), (2, 30, True)]
    assert all(r.saving_path == '/data/rec' for r in rooms)


def test_settings_are_optional_and_relative_paths_resolve_against_the_working_directory():
    (room,) = parse_config({'rooms': [{'room_id': 5}]})
    assert room.check_interval == 300
    assert room.saving_path == os.path.join(os.getcwd(), 'files')
    assert room.capture_danmaku is True and room.cookies_file == ''


def test_config_files_from_older_versions_still_load():
    # enable_inform / inform_url / use_cookies were removed, the youtube keys were never implemented.
    (room,) = parse_config({
        'default': {'enable_inform': False, 'inform_url': '', 'use_cookies': True, 'capture_from_youtube': False,
                    'youtube_channel_id': '', 'cookies_sessdata': 'abc'},
        'rooms': [{'room_id': 5}],
    })
    assert room.cookies_sessdata == 'abc'


@pytest.mark.parametrize('raw', [
    [],
    {'rooms': []},
    {'rooms': [{}]},
    {'rooms': [{'room_id': '123'}]},
    {'rooms': [{'room_id': 1}, {'room_id': 1}]},
    {'rooms': [{'room_id': 1, 'check_interval': 0}]},
    {'rooms': [{'room_id': 1, 'check_interval': '300'}]},
    {'default': {'capture_danmaku': 'yes'}, 'rooms': [{'room_id': 1}]},
])
def test_invalid_configs_are_rejected(raw):
    with pytest.raises(ConfigError):
        parse_config(raw)
