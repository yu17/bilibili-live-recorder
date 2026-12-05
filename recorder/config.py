"""Loading and validating the JSON config file.

The file has two objects: ``default`` holds settings shared by every room, and
``rooms`` is a list of rooms, each with a ``room_id`` and optional overrides.
"""
import dataclasses
import json
import logging
import os

logger = logging.getLogger(__name__)


class ConfigError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class RoomConfig:
    room_id: int
    check_interval: float = 300
    saving_path: str = 'files'
    cookies_file: str = ''
    cookies_sessdata: str = ''
    capture_danmaku: bool = True


_SETTINGS = {f.name: f for f in dataclasses.fields(RoomConfig) if f.name != 'room_id'}
_RESERVED = {'capture_from_youtube', 'youtube_channel_id'}
"""Accepted for compatibility with existing config files; not implemented."""
_OBSOLETE = {
    'use_cookies': 'no longer needed, "cookies_file" is used whenever it is set',
}
"""Settings of earlier versions, with what to tell the user about them."""


def _check_type(name, value, where):
    expected = _SETTINGS[name].type
    if expected is bool:
        ok = isinstance(value, bool)
    elif expected is float:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    else:
        ok = isinstance(value, str)
    if not ok:
        raise ConfigError(f'{where}: "{name}" must be a {expected.__name__}, got {value!r}')


def _pick_settings(obj, where):
    if not isinstance(obj, dict):
        raise ConfigError(f'{where} must be an object')
    settings = {}
    for name, value in obj.items():
        if name == 'room_id' or name in _RESERVED:
            continue
        if name in _OBSOLETE:
            logger.warning('%s: "%s" is ignored: %s', where, name, _OBSOLETE[name])
            continue
        if name not in _SETTINGS:
            logger.warning('%s: ignoring unknown setting "%s"', where, name)
            continue
        _check_type(name, value, where)
        settings[name] = value
    return settings


def parse_config(raw) -> list:
    """Turn the decoded JSON document into one :class:`RoomConfig` per room."""
    if not isinstance(raw, dict):
        raise ConfigError('the config file must contain a JSON object')
    defaults = _pick_settings(raw.get('default', {}), 'default')
    rooms = raw.get('rooms')
    if not isinstance(rooms, list) or not rooms:
        raise ConfigError('"rooms" must be a non-empty list')

    result = []
    seen = set()
    for index, room in enumerate(rooms):
        where = f'rooms[{index}]'
        if not isinstance(room, dict):
            raise ConfigError(f'{where} must be an object')
        room_id = room.get('room_id')
        if not isinstance(room_id, int) or isinstance(room_id, bool) or room_id <= 0:
            raise ConfigError(f'{where}: "room_id" must be a positive integer, got {room_id!r}')
        if room_id in seen:
            raise ConfigError(f'{where}: room {room_id} is listed twice')
        seen.add(room_id)

        cfg = RoomConfig(room_id=room_id, **{**defaults, **_pick_settings(room, where)})
        if cfg.check_interval <= 0:
            raise ConfigError(f'{where}: "check_interval" must be positive')
        # Relative paths are relative to the directory the recorder is started from.
        cfg = dataclasses.replace(cfg, saving_path=os.path.abspath(cfg.saving_path))
        result.append(cfg)
    return result


def load_config(path) -> list:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except OSError as e:
        raise ConfigError(f'cannot read {path}: {e.strerror}') from e
    except json.JSONDecodeError as e:
        raise ConfigError(f'{path} is not valid JSON: {e}') from e
    return parse_config(raw)
