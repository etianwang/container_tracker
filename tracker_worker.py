"""Run the carrier lookups for one tracking job."""
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from core.display import prepare as prepare_display

try:
    import fcntl
except ImportError:  # Windows has no flock; the web service always runs on Linux.
    fcntl = None

OFFICIAL_TIMEOUT = 45
FALLBACK_TIMEOUT = 22
PROCESS_EXIT_GRACE = 3
MAERSK_LOCK_TIMEOUT = 20
MAERSK_RETRY_DELAY = 3
MAERSK_RETRY_DEADLINE = 25
MAERSK_RETRY_MARKERS = ('HTTP 403', 'HTTP 429')


@contextlib.contextmanager
def maersk_slot():
    """Only one Maersk browser at a time, even across worker processes."""
    if fcntl is None:
        yield
        return
    lock_file = Path(tempfile.gettempdir()) / 'container-tracker-maersk.lock'
    try:
        handle = lock_file.open('a+')
    except OSError:
        yield
        return
    try:
        deadline = time.monotonic() + MAERSK_LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    print('等待其他 Maersk 查询超时，继续执行。', file=sys.stderr)
                    break
                time.sleep(.3)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def retry_maersk(carriers, failed, started):
    """A blocked or rate-limited Maersk request usually clears with a fresh browser."""
    return (carriers == ['maersk']
            and time.monotonic() - started < MAERSK_RETRY_DEADLINE
            and any(marker in failure for failure in failed for marker in MAERSK_RETRY_MARKERS))


def update(db, job_id, status, payload=None, error=None):
    db.execute('UPDATE jobs SET status=?, payload=?, error=? WHERE id=?',
               (status, json.dumps(payload, ensure_ascii=False) if payload else None, error, job_id))
    db.commit()


def log_failure(container, carrier, started, error, stderr):
    directory = Path(__file__).with_name('data') / 'logs'
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / 'tracker.log'
    if log.exists() and log.stat().st_size > 1048576:
        log.replace(log.with_suffix('.log.1'))
    detail = stderr.strip().replace('\n', ' ')[:1000]
    log.open('a', encoding='utf-8').write(
        f'{time.strftime("%Y-%m-%dT%H:%M:%S")} carrier={carrier} container={container} '
        f'elapsed={time.monotonic() - started:.1f}s error={error} stderr={detail}\n'
    )


def run_group(container, carriers, timeout):
    """Run a carrier group concurrently and return its first valid payload."""
    env = {**os.environ, 'TRACKER_TIMEOUT_SECONDS': str(timeout)}
    env.setdefault('TRACKER_HEADLESS', '0' if sys.platform in {'darwin', 'win32'} else '1')
    processes = {
        carrier: subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name('tracker_cli.py')), container, carrier],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env,
        ) for carrier in carriers
    }
    deadline = time.monotonic() + timeout + PROCESS_EXIT_GRACE
    failures, stderr = [], ''
    try:
        while processes and time.monotonic() < deadline:
            for carrier, process in list(processes.items()):
                if process.poll() is None:
                    continue
                stdout, error = process.communicate()
                del processes[carrier]
                stderr += error
                line = next((line[13:] for line in stdout.splitlines() if line.startswith('TRACKER_JSON=')), '')
                try:
                    payload = json.loads(line) if line else {}
                except json.JSONDecodeError:
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                result = payload.get('result')
                if payload.get('ok') and isinstance(result, dict) and result.get('carrier'):
                    result['_source'] = carrier
                    return result, failures, stderr
                reason = payload.get('error') or '查询进程未返回有效结果。'
                failures.append(f'{carrier}（{reason}）')
            time.sleep(.1)
        failures.extend(f'{carrier}（查询超时。）' for carrier in processes)
        return None, failures, stderr
    finally:
        for process in processes.values():
            process.terminate()
        for process in processes.values():
            try:
                process.communicate(timeout=PROCESS_EXIT_GRACE)
            except subprocess.TimeoutExpired:
                process.kill()


def main(db_path, job_id):
    db = sqlite3.connect(db_path)
    display = prepare_display()
    row = None
    started = time.monotonic()
    stderr = ''
    try:
        row = db.execute('SELECT container, carrier, candidates FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            return
        update(db, job_id, 'running')
        candidates = json.loads(row[2]) if row[2] else [row[1]]
        failures = []
        official = [carrier for carrier in candidates if carrier != '17track']
        # Let Maersk-priority searches complete without other Chrome instances competing.
        if official[:1] == ['maersk'] and len(official) > 1:
            groups = [(['maersk'], OFFICIAL_TIMEOUT), (official[1:], OFFICIAL_TIMEOUT)]
        else:
            groups = [(official, OFFICIAL_TIMEOUT)]
        if '17track' in candidates:
            groups.append((['17track'], FALLBACK_TIMEOUT))
        for carriers, timeout in groups:
            if not carriers:
                continue
            failed = []
            for attempt in range(2):
                slot = maersk_slot() if carriers == ['maersk'] else contextlib.nullcontext()
                with slot:
                    payload, failed, output = run_group(row[0], carriers, timeout)
                stderr += output
                if payload:
                    db.execute('UPDATE jobs SET carrier_name=? WHERE id=?',
                               (payload.get('carrier', carriers[0]), job_id))
                    db.commit()
                    update(db, job_id, 'done', payload)
                    return
                if attempt or not retry_maersk(carriers, failed, started):
                    break
                time.sleep(MAERSK_RETRY_DELAY)
            failures.extend(failed)
        raise RuntimeError('未找到可查询结果：' + ', '.join(failures))
    except Exception as exc:
        if row:
            update(db, job_id, 'error', error=str(exc))
            log_failure(row[0], row[1], started, traceback.format_exc().splitlines()[-1], stderr)
    finally:
        if display:
            display.stop()
        db.close()


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
