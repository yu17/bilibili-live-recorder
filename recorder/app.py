"""Command line entry point: read the config, run one task per room until interrupted.

Signals: ``SIGINT`` and ``SIGTERM`` finish the files being written and exit.
A second Ctrl-C quits at once. A repeated ``SIGTERM`` changes nothing, because
one stop request can arrive twice: a service manager signals every process of
the service, and a launcher such as ``uv run`` passes its own copy on as well.
``SIGUSR1`` checks the logins right away (see :mod:`recorder.watch`). It is not
``SIGHUP``, the usual choice for "reload", because a closing terminal sends
that one too, and a recorder started by hand should end with its terminal.
"""
import argparse
import asyncio
import logging
import random
import signal
import sys

from . import api as bili
from .config import ConfigError, load_config
from .cookies import CookieSource
from .room import RoomRecorder
from .watch import LoginWatcher

logger = logging.getLogger(__name__)

START_STAGGER = (2, 5)
FORCE_QUIT_AFTER = 1.0
"""A Ctrl-C this long after the first one means "quit now"; an earlier one is the same keypress
arriving twice."""
"""Rooms start this many seconds apart, so a long room list does not hit the API all at once."""


async def run_rooms(recorders, start_stagger=START_STAGGER, watcher=None):
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    watching = None
    if watcher is not None:
        watching = asyncio.create_task(watcher.run(), name='login-watcher')
        # Stays installed to the very end: unhandled, this signal would kill the process.
        loop.add_signal_handler(signal.SIGUSR1, watcher.check_now)

    def request_stop():
        if stop.is_set():
            return
        logger.info('正在停止，保存录制中的文件...')
        stop.set()
        # From then on a Ctrl-C falls through to Python's default handling.
        loop.call_later(FORCE_QUIT_AFTER, loop.remove_signal_handler, signal.SIGINT)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, request_stop)

    tasks = []
    delay = 0.0
    for recorder in recorders:
        tasks.append(asyncio.create_task(recorder.run(delay), name=f'room-{recorder.cfg.room_id}'))
        delay += random.uniform(*start_stagger)

    stopper = asyncio.create_task(stop.wait())
    try:
        # Room tasks only end by being cancelled; if one does end, that is a bug worth stopping for.
        await asyncio.wait([stopper, *tasks], return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopper.cancel()
        if watching is not None:
            watching.cancel()
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for task, result in zip(tasks, results):
            if isinstance(result, Exception):
                logger.error('%s 异常退出', task.get_name(), exc_info=result)
    logger.info('已退出')


def build_parser():
    parser = argparse.ArgumentParser(description='Record Bilibili live streams and their danmaku.')
    parser.add_argument('-c', '--config', default='config.json', help='config file (default: config.json)')
    group = parser.add_argument_group(
        'login cookies',
        'By default every source is tried in this order: browser, cookie file, SESSDATA. '
        'Naming one or more sources here restricts the search to those.',
    )
    group.add_argument(
        '--cookies-browser', dest='cookie_sources', action='append_const', const='browser',
        help='use the Bilibili login of a local Chromium or Chrome profile',
    )
    group.add_argument(
        '--cookies-file', dest='cookie_sources', action='append_const', const='file',
        help='use the cookie file named by "cookies_file" in the config',
    )
    group.add_argument(
        '--cookies-sessdata', dest='cookie_sources', action='append_const', const='sessdata',
        help='use "cookies_sessdata" from the config',
    )
    parser.add_argument('-v', '--verbose', action='store_true', help='also log debug messages')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='[%(asctime)s] %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    try:
        rooms = load_config(args.config)
    except ConfigError as e:
        print(f'Config error: {e}', file=sys.stderr)
        return 2

    async def amain():
        pacer = bili.Pacer()
        cookie_source = CookieSource(args.cookie_sources)
        try:
            recorders = [RoomRecorder(cfg, pacer, cookie_source) for cfg in rooms]
        except OSError as e:
            print(f'Cannot create the saving directory: {e}', file=sys.stderr)
            return 2
        await run_rooms(recorders, watcher=LoginWatcher(cookie_source, recorders, args.config))
        return 0

    try:
        return asyncio.run(amain())
    except KeyboardInterrupt:
        return 130
