#!/usr/bin/env python3
"""Start the recorder: uv run run.py [-c CONFIG_FILE]"""
import sys

from recorder.app import main

if __name__ == '__main__':
    sys.exit(main())
