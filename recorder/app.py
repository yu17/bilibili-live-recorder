"""Command line entry point: read the config, run one task per room until interrupted."""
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

logger = logging.getLogger(__name__)

START_STAGGER = (2, 5)
"""Rooms start this many seconds apart, so a long room list does not hit the API all at once."""


async def run_rooms(recorders, start_stagger=START_STAGGER):
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def request_stop():
        logger.info('正在停止，保存录制中的文件...')
        stop.set()
        # A second Ctrl-C falls through to Python's default handling.
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)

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
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for task, result in zip(tasks, results):
            if isinstance(result, Exception):
                logger.error('%s 异常退出', task.get_name(), exc_info=result)
    logger.info('已退出')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Record Bilibili live streams and their danmaku.')
    parser.add_argument('-c', '--config', default='config.json', help='config file (default: config.json)')
    parser.add_argument(
        '--sessdata-fallback', action='store_true',
        help='if no browser is logged in to Bilibili, use "cookies_sessdata" from the config',
    )
    parser.add_argument(
        '--no-browser-cookies', action='store_true',
        help='do not look for a Bilibili login in the Chromium/Chrome profiles',
    )
    parser.add_argument('-v', '--verbose', action='store_true', help='also log debug messages')
    args = parser.parse_args(argv)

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
        cookie_source = CookieSource(
            use_browser=not args.no_browser_cookies,
            sessdata_fallback=args.sessdata_fallback,
        )
        try:
            recorders = [RoomRecorder(cfg, pacer, cookie_source) for cfg in rooms]
        except OSError as e:
            print(f'Cannot create the saving directory: {e}', file=sys.stderr)
            return 2
        await run_rooms(recorders)
        return 0

    try:
        return asyncio.run(amain())
    except KeyboardInterrupt:
        return 130
