import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import core.display as display

ENV_NAMES = ('PATH', 'DISPLAY', 'TRACKER_HEADLESS')
FAKE_XVFB = (
    '#!/usr/bin/env python3\n'
    'import os, sys, time\n'
    'os.write(int(sys.argv[2]), b"99\\n")\n'
    'time.sleep(30)\n'
)


def saved_environment():
    return {name: os.environ.get(name) for name in ENV_NAMES}


def restore_environment(saved):
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def install_fake_xvfb(directory):
    fake = Path(directory) / 'Xvfb'
    fake.write_text(FAKE_XVFB, encoding='utf-8')
    fake.chmod(0o755)
    return str(fake)


def test_prepare_starts_private_xvfb():
    with tempfile.TemporaryDirectory() as directory:
        saved = saved_environment()
        os.environ['PATH'] = directory + os.pathsep + saved['PATH']
        install_fake_xvfb(directory)
        os.environ.pop('DISPLAY', None)
        os.environ.pop('TRACKER_HEADLESS', None)
        try:
            with patch.object(sys, 'platform', 'linux'):
                handle = display.prepare()
                assert handle is not None
                assert os.environ['DISPLAY'] == ':99'
                assert os.environ['TRACKER_HEADLESS'] == '0'
                assert handle.process.poll() is None
                handle.stop()
                assert 'DISPLAY' not in os.environ
                assert handle.process.poll() is not None
        finally:
            restore_environment(saved)


def test_stale_display_is_replaced():
    with tempfile.TemporaryDirectory() as directory:
        saved = saved_environment()
        os.environ['PATH'] = directory + os.pathsep + saved['PATH']
        install_fake_xvfb(directory)
        os.environ['DISPLAY'] = ':77'
        os.environ.pop('TRACKER_HEADLESS', None)
        try:
            with patch.object(sys, 'platform', 'linux'), \
                    patch.object(display, '_usable_display', return_value=False):
                handle = display.prepare()
                assert handle is not None
                assert os.environ['DISPLAY'] == ':99'
                handle.stop()
        finally:
            restore_environment(saved)


def test_explicit_headless_is_respected():
    saved = saved_environment()
    os.environ['TRACKER_HEADLESS'] = '1'
    os.environ['DISPLAY'] = ':123'
    try:
        with patch.object(sys, 'platform', 'linux'):
            assert display.prepare() is None
        assert os.environ['DISPLAY'] == ':123'
        assert os.environ['TRACKER_HEADLESS'] == '1'
    finally:
        restore_environment(saved)


def test_missing_xvfb_falls_back_to_headless():
    saved = saved_environment()
    os.environ.pop('DISPLAY', None)
    os.environ.pop('TRACKER_HEADLESS', None)
    try:
        with patch.object(sys, 'platform', 'linux'), \
                patch.object(display.shutil, 'which', return_value=None), \
                patch('sys.stderr'):
            assert display.prepare() is None
        assert os.environ['TRACKER_HEADLESS'] == '1'
        assert 'DISPLAY' not in os.environ
    finally:
        restore_environment(saved)


if __name__ == '__main__':
    for test in (test_prepare_starts_private_xvfb, test_stale_display_is_replaced,
                 test_explicit_headless_is_respected, test_missing_xvfb_falls_back_to_headless):
        test()
    print('ok')
