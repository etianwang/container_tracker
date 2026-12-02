import json
import sqlite3
import tempfile
from pathlib import Path

import tracker_worker


class Attempts:
    """Track how many times each carrier has been launched."""

    def __init__(self):
        self.calls = []

    def start(self, carrier):
        attempt = self.calls.count(carrier)
        self.calls.append(carrier)
        return attempt


def prepare_job(directory, candidates):
    db_path = Path(directory) / 'jobs.sqlite'
    db = sqlite3.connect(db_path)
    db.execute('CREATE TABLE jobs (id TEXT, container TEXT, carrier TEXT, carrier_name TEXT, '
               'candidates TEXT, status TEXT, payload TEXT, error TEXT)')
    db.execute('INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
               ('job', 'TEST1234567', candidates[0], '自动轮询承运商',
                json.dumps(candidates), 'queued', None, None))
    db.commit()
    db.close()
    return db_path


def read_job(db_path):
    db = sqlite3.connect(db_path)
    row = db.execute('SELECT status, carrier_name, payload, error FROM jobs WHERE id="job"').fetchone()
    db.close()
    return row


def ok(carrier):
    return 'TRACKER_JSON=' + json.dumps({'ok': True, 'result': {'carrier': carrier, 'events': []}})


def fail(message):
    return 'TRACKER_JSON=' + json.dumps({'ok': False, 'error': message})


def run_with(fake_process, db_path):
    original = tracker_worker.subprocess.Popen
    tracker_worker.subprocess.Popen = fake_process
    try:
        tracker_worker.main(str(db_path), 'job')
    finally:
        tracker_worker.subprocess.Popen = original


def test_queries_maersk_before_other_carriers():
    with tempfile.TemporaryDirectory() as directory:
        db_path = prepare_job(directory, ['maersk', 'msc', '17track'])
        attempts = Attempts()
        collected = []

        class FakeProcess:
            def __init__(self, command, **_):
                self.carrier = command[-1]
                self.attempt = attempts.start(self.carrier)
                if self.carrier == 'msc':
                    assert collected == ['maersk']

            def poll(self):
                return 0

            def communicate(self, **_):
                collected.append(self.carrier)
                return (ok('MSC') if self.carrier == 'msc' else fail('官网拒绝访问。')), ''

            def terminate(self):
                pass

            def kill(self):
                pass

        run_with(lambda command, **kwargs: FakeProcess(command, **kwargs), db_path)
        row = read_job(db_path)
        assert attempts.calls == ['maersk', 'msc']
        assert row[:2] == ('done', 'MSC') and json.loads(row[2])['_source'] == 'msc'


def test_retries_maersk_after_http_403():
    delay = tracker_worker.MAERSK_RETRY_DELAY
    tracker_worker.MAERSK_RETRY_DELAY = 0
    try:
        with tempfile.TemporaryDirectory() as directory:
            db_path = prepare_job(directory, ['maersk', 'msc'])
            attempts = Attempts()

            class FakeProcess:
                def __init__(self, command, **_):
                    self.carrier = command[-1]
                    self.attempt = attempts.start(self.carrier)

                def poll(self):
                    return 0

                def communicate(self, **_):
                    if self.attempt == 0:
                        return fail('Maersk 官网拒绝了查询请求（HTTP 403）。'), ''
                    return ok('Maersk Line'), ''

                def terminate(self):
                    pass

                def kill(self):
                    pass

            run_with(lambda command, **kwargs: FakeProcess(command, **kwargs), db_path)
            row = read_job(db_path)
            assert attempts.calls == ['maersk', 'maersk']
            assert row[:2] == ('done', 'Maersk Line') and json.loads(row[2])['_source'] == 'maersk'
    finally:
        tracker_worker.MAERSK_RETRY_DELAY = delay


def test_gives_up_after_maersk_retry():
    delay = tracker_worker.MAERSK_RETRY_DELAY
    tracker_worker.MAERSK_RETRY_DELAY = 0
    try:
        with tempfile.TemporaryDirectory() as directory:
            db_path = prepare_job(directory, ['maersk'])
            attempts = Attempts()

            class FakeProcess:
                def __init__(self, command, **_):
                    self.carrier = command[-1]
                    self.attempt = attempts.start(self.carrier)

                def poll(self):
                    return 0

                def communicate(self, **_):
                    return fail('Maersk 官网拒绝了查询请求（HTTP 403）。'), ''

                def terminate(self):
                    pass

                def kill(self):
                    pass

            run_with(lambda command, **kwargs: FakeProcess(command, **kwargs), db_path)
            row = read_job(db_path)
            assert attempts.calls == ['maersk', 'maersk']
            assert row[0] == 'error' and 'HTTP 403' in row[3]
    finally:
        tracker_worker.MAERSK_RETRY_DELAY = delay


if __name__ == '__main__':
    for test in (test_queries_maersk_before_other_carriers, test_retries_maersk_after_http_403,
                 test_gives_up_after_maersk_retry):
        test()
    print('ok')
