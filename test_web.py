"""Local browser integration test. Install Playwright and its Chromium, or set TRACKER_TEST_CHROME."""
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
FAKE_CLI = """
import json
import sys
import time

container, carrier = sys.argv[1:]
time.sleep(1.8)
ok = carrier == 'msc' or (carrier == 'maersk' and container == 'MSKU7654321')
result = {'container': container, 'carrier': {'msc': 'MSC', 'maersk': 'Maersk Line'}.get(carrier),
          'from_port': '南沙新港', 'events': [{'milestone': '卸船'}]}
print('TRACKER_JSON=' + json.dumps({'ok': ok, 'result': result}))
"""


def exercise(url):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get('TRACKER_TEST_CHROME'))
        context = browser.new_context()
        context.route('https://www.oocl.com/**', lambda route: route.fulfill(body='OOCL'))
        page = context.new_page()
        requests = []
        page.on('request', lambda request: requests.append(request.url))
        page.goto(url)
        page.locator('#history .note').get_by_text('原有备注').wait_for()
        page.locator('#container').fill('MSKU1234567')
        page.locator('#container').press('Enter')
        page.get_by_text('卸船').wait_for()
        assert '南沙新港' in page.locator('main').inner_text()
        polls = [request for request in requests if '/api/jobs/' in request]
        assert len(polls) >= 2 and len(set(polls)) == 1

        page.locator('#history .number').get_by_text('MSKU1234567').click()
        page.get_by_text('本地缓存').wait_for()
        assert '原有备注' in page.locator('#history').inner_text()

        page.locator('#carrier').select_option('maersk')
        page.locator('#track').click()
        page.get_by_role('alert').get_by_text('未找到可查询结果').wait_for()
        assert 'maersk.com/tracking/MSKU1234567' in page.get_by_role('link', name='打开 Maersk Line 官网查询').get_attribute('href')
        page.locator('#track').click()
        page.get_by_role('alert').get_by_text('未找到可查询结果').wait_for()
        assert len(set(request for request in requests if '/api/jobs/' in request)) == 3

        page.locator('#container').fill('OOCU9568230')
        page.locator('#carrier').select_option('auto')
        with page.expect_popup() as popup_info:
            page.locator('#track').click()
        popup_info.value.wait_for_url('https://www.oocl.com/**')
        page.get_by_text('官方查询页已在新窗口打开').wait_for()
        browser.close()


def test_web():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name in ('web_app.py', 'tracker_worker.py', 'index.html'):
            shutil.copy(ROOT / name, root)
        shutil.copytree(ROOT / 'assets', root / 'assets')
        (root / 'tracker_cli.py').write_text(FAKE_CLI, encoding='utf-8')
        with sqlite3.connect(root / 'legacy.sqlite') as db:
            db.execute('CREATE TABLE history (id TEXT PRIMARY KEY, container TEXT, carrier TEXT, time TEXT, note TEXT)')
            db.execute('INSERT INTO history VALUES (?, ?, ?, ?, ?)',
                       ('existing', 'MSKU1234567', 'Maersk Line', '2024-01-01T00:00:00+08:00', '原有备注'))
            db.execute("""CREATE TABLE jobs (id TEXT PRIMARY KEY, container TEXT, carrier TEXT, status TEXT,
                       payload TEXT, error TEXT, recorded INTEGER DEFAULT 0, created_at INTEGER)""")
        with socket.socket() as port_socket:
            port_socket.bind(('127.0.0.1', 0))
            port = port_socket.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        with subprocess.Popen(
            [sys.executable, '-m', 'uvicorn', 'web_app:app', '--host', '127.0.0.1', '--port', str(port)],
            cwd=root, env={**os.environ, 'PYTHONPATH': str(ROOT), 'TRACKER_DB': str(root / 'legacy.sqlite'),
                           'TRACK17_TOKEN': ''},
        ) as server:
            try:
                for _ in range(100):
                    try:
                        with urlopen(url, timeout=1):
                            break
                    except URLError:
                        if server.poll() is not None:
                            raise RuntimeError('Test server exited')
                        time.sleep(0.1)
                else:
                    raise RuntimeError('Test server did not start')
                exercise(url)
            finally:
                server.terminate()


if __name__ == '__main__':
    test_web()
    print('ok')
