"""Web API and SQLite-backed tracking queue for a single service instance."""
import asyncio
import json
import logging
import os
import signal
import sqlite3
import sys
import time
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.carriers import CARRIER_MAP, get_tracking_url, normalize_container_no
from grabbers.track17 import _token

ROOT = Path(__file__).resolve().parent
DB_FILE = Path(os.environ.get('TRACKER_DB', ROOT / 'data' / 'tracker.sqlite')).resolve()
LIVE = ('maersk', 'msc', 'cosco')
NAMES = {'maersk': 'Maersk Line', 'msc': 'MSC', 'cosco': 'COSCO Shipping',
         'oocl': 'OOCL', 'hapag': 'Hapag-Lloyd', 'one': 'ONE', 'zim': 'ZIM'}
MANUAL = {
    'oocl': 'https://www.oocl.com/eng/ourservices/eservices/cargotracking/Pages/cargotracking.aspx?searchType=cont&SEARCH_NUMBER=',
    'hapag': 'https://www.hapag-lloyd.com/en/online-business/track/track-by-container-solution.html?container=',
    'one': 'https://ecomm.one-line.com/one-ecom/manage-shipment/cargo-tracking?searchType=CONTAINER&searchValue=',
    'zim': 'https://www.zim.com/tools/track-a-shipment?containerNumber=',
}
WORKERS = 2
JOB_TIMEOUT = 140
QUEUE_TIMEOUT = 180
LOGGER = logging.getLogger(__name__)


class Query(BaseModel):
    container: str
    carrier: Literal['auto', 'maersk', 'msc', 'cosco', 'oocl', 'hapag', 'one', 'zim'] = 'auto'


class Note(BaseModel):
    note: str


class Event(BaseModel):
    loc: str = ''
    milestone: str = ''


class TrackingResult(BaseModel):
    container: str
    carrier: str
    manual_url: str | None = None
    from_port: str = ''
    to_port: str = ''
    updated: str = ''
    status: str = ''
    events: list[Event] = Field(default_factory=list)
    cached: bool = False


class Job(BaseModel):
    id: str
    status: Literal['queued', 'running', 'done', 'error']
    result: TrackingResult | None = None
    error: str | None = None


class OfficialLink(BaseModel):
    carrier: str
    url: str


class TrackReply(BaseModel):
    job: Job | None = None
    result: TrackingResult | None = None
    official_links: list[OfficialLink] | None = None


@contextmanager
def database(*, write=False):
    with closing(sqlite3.connect(DB_FILE, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.execute('BEGIN IMMEDIATE')
        yield db


def initialize():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    with database() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript("""
            CREATE TABLE IF NOT EXISTS history (id TEXT PRIMARY KEY, container TEXT,
                carrier TEXT, time TEXT, note TEXT);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, container TEXT, carrier TEXT,
                carrier_name TEXT, candidates TEXT, status TEXT, payload TEXT, error TEXT,
                recorded INTEGER DEFAULT 0, created_at INTEGER);
            CREATE TABLE IF NOT EXISTS cache (cache_key TEXT PRIMARY KEY, payload TEXT, expires_at INTEGER);
        """)
    with database(write=True) as db:
        columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
        for name in ('carrier_name', 'candidates', 'query_key'):
            if name not in columns:
                db.execute(f'ALTER TABLE jobs ADD COLUMN {name} TEXT')
        db.execute('CREATE INDEX IF NOT EXISTS jobs_status_created ON jobs (status, created_at)')
        db.execute('CREATE INDEX IF NOT EXISTS jobs_query_status ON jobs (query_key, status)')
        db.execute("""UPDATE jobs SET status='error', error='服务已重启，请重新查询。'
                      WHERE status='running' OR (status='queued' AND query_key IS NULL)""")
        completed = db.execute("""SELECT id FROM jobs WHERE status='done'
                                  AND recorded=0 AND query_key IS NOT NULL""").fetchall()
    for row in completed:
        finish_job(row['id'])


def history(db):
    return [dict(row) for row in db.execute(
        'SELECT id, container, carrier, time, note FROM history ORDER BY julianday(time) DESC, rowid DESC LIMIT 60'
    )]


def record_history(db, container, carrier):
    row = db.execute('SELECT id FROM history WHERE container=? ORDER BY julianday(time) DESC, rowid DESC LIMIT 1',
                     (container,)).fetchone()
    now = datetime.now(timezone.utc).isoformat()
    if row:
        db.execute('UPDATE history SET carrier=?, time=? WHERE id=?', (carrier, now, row['id']))
    else:
        db.execute('INSERT INTO history VALUES (?, ?, ?, ?, ?)', (uuid4().hex, container, carrier, now, ''))
    db.execute('DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY julianday(time) DESC, rowid DESC LIMIT 60)')


def claim_job():
    with database() as db:
        if not db.execute("SELECT 1 FROM jobs WHERE status='queued' LIMIT 1").fetchone():
            return None
    with database(write=True) as db:
        db.execute("""UPDATE jobs SET status='error', error='任务排队超时，请重新查询。'
                      WHERE status='queued' AND created_at <= ?""", (int(time.time()) - QUEUE_TIMEOUT,))
        row = db.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY created_at, rowid LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (row['id'],))
            return row['id']


def finish_job(job_id):
    with database(write=True) as db:
        job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if job['status'] == 'running':
            db.execute("UPDATE jobs SET status='error', error=? WHERE id=?",
                       ('查询进程未完成，请重新查询。', job_id))
        elif job['status'] == 'done' and not job['recorded']:
            result = json.loads(job['payload'])
            ttl = 86400 if result.get('_source') == '17track' else 43200
            db.execute('INSERT OR REPLACE INTO cache VALUES (?, ?, ?)',
                       (job['query_key'], job['payload'], int(time.time()) + ttl))
            record_history(db, job['container'], result['carrier'])
            db.execute('UPDATE jobs SET recorded=1 WHERE id=?', (job_id,))


async def execute_job(job_id):
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / 'tracker_worker.py'), str(DB_FILE), job_id,
            **({'start_new_session': True} if os.name == 'posix' else {}),
        )
        await asyncio.wait_for(process.wait(), JOB_TIMEOUT)
    except (TimeoutError, OSError):
        pass
    finally:
        if process:
            try:
                if os.name == 'posix':
                    os.killpg(process.pid, signal.SIGKILL)
                elif process.returncode is None:
                    process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        finish_job(job_id)


async def consume_queue():
    while True:
        try:
            if job_id := claim_job():
                await execute_job(job_id)
                continue
        except sqlite3.Error:
            LOGGER.exception('Tracking queue database operation failed')
        await asyncio.sleep(0.5)


@asynccontextmanager
async def lifespan(app):
    initialize()
    tasks = [asyncio.create_task(consume_queue()) for _ in range(WORKERS)]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(lifespan=lifespan)
app.mount('/assets', StaticFiles(directory=ROOT / 'assets'), name='assets')


@app.get('/', include_in_schema=False)
def index():
    return FileResponse(ROOT / 'index.html')


@app.post('/api/track', response_model=TrackReply, response_model_exclude_none=True)
def track(query: Query):
    try:
        container = normalize_container_no(query.container)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    name, key = CARRIER_MAP.get(container[:4], ('自动识别承运商', ''))
    if query.carrier != 'auto':
        key = query.carrier
        name = NAMES[key]
    if key in MANUAL:
        with database(write=True) as db:
            record_history(db, container, name)
        return {'result': {'container': container, 'carrier': name, 'manual_url': MANUAL[key] + container}}
    candidates = [query.carrier]
    if query.carrier == 'auto':
        candidates = list(dict.fromkeys([key, *LIVE])) if key in LIVE else list(LIVE)
        if os.environ.get('TRACK17_ENABLED', '1') != '0' and _token():
            candidates.append('17track')
    official_links = [
        OfficialLink(carrier=NAMES[carrier], url=url)
        for carrier in candidates if (url := get_tracking_url(container, carrier))
    ]
    mode = 'official' if query.carrier == 'auto' and '17track' not in candidates else query.carrier
    query_key = f'v5:{mode}:{container}'
    now = int(time.time())
    with database(write=True) as db:
        cached = db.execute('SELECT payload FROM cache WHERE cache_key=? AND expires_at>?',
                            (query_key, now)).fetchone()
        if cached:
            result = json.loads(cached['payload'])
            record_history(db, container, result['carrier'])
            return {'result': {**result, 'cached': True}}
        active = db.execute("""SELECT id, CASE WHEN status='done' THEN 'running' ELSE status END AS status
            FROM jobs WHERE query_key=? AND (status='running' OR (status='done' AND recorded=0)
                OR (status='queued' AND created_at>?)) LIMIT 1""",
                            (query_key, now - QUEUE_TIMEOUT)).fetchone()
        if active:
            return {'job': Job(**dict(active)), 'official_links': official_links}
        job_id = uuid4().hex
        db.execute("""INSERT INTO jobs (id, container, carrier, carrier_name, candidates, status, created_at, query_key)
                      VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)""",
                   (job_id, container, candidates[0], name, json.dumps(candidates), now, query_key))
        return {'job': Job(id=job_id, status='queued'), 'official_links': official_links}


@app.get('/api/jobs/{job_id}', response_model=Job)
def job_status(job_id: str):
    with database() as db:
        job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, '查询任务不存在。')
    if job['status'] == 'done' and not job['recorded'] and job['query_key']:
        finish_job(job_id)
    return Job(id=job_id, status=job['status'], error=job['error'],
               result=json.loads(job['payload']) if job['payload'] else None)


@app.get('/api/history')
def list_history():
    with database() as db:
        return {'items': history(db)}


@app.patch('/api/history/{item_id}')
def update_note(item_id: str, body: Note):
    with database(write=True) as db:
        db.execute('UPDATE history SET note=? WHERE id=?', (body.note.strip()[:300], item_id))
        return {'items': history(db)}


@app.delete('/api/history/{item_id}')
def delete_history(item_id: str):
    with database(write=True) as db:
        db.execute('DELETE FROM history WHERE id=?', (item_id,))
        return {'items': history(db)}


@app.delete('/api/history')
def clear_history():
    with database(write=True) as db:
        db.execute('DELETE FROM history')
    return {'items': []}
