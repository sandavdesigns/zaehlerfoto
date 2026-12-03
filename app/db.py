import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from .models import Settings


def data_dir():
    return Path(os.environ.get('DATA_DIR', '/data'))


@contextmanager
def connect():
    connection = sqlite3.connect(data_dir() / 'meters.sqlite3', timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize():
    (data_dir() / 'photos').mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
          status TEXT NOT NULL, mode TEXT NOT NULL, uploaded_at TEXT NOT NULL,
          captured_at TEXT, captured_source TEXT, meter_type TEXT, meter_number TEXT,
          readings TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', error TEXT,
          model TEXT, raw_response TEXT, started_at TEXT, finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, uploaded_at);
        ''')
        defaults = Settings(ollama_url=os.environ.get('OLLAMA_URL', 'http://host.docker.internal:11434'),
                            model=os.environ.get('OLLAMA_MODEL', 'qwen3-vl:8b'))
        db.execute('INSERT OR IGNORE INTO settings VALUES (1, ?)', (defaults.model_dump_json(),))
        db.execute("UPDATE jobs SET status='queued', started_at=NULL WHERE status='processing'")


def settings():
    with connect() as db:
        return Settings.model_validate_json(db.execute('SELECT body FROM settings WHERE id=1').fetchone()[0])


def job_dict(row):
    result = dict(row)
    result['readings'] = json.loads(result['readings'])
    result.pop('raw_response', None)
    result.pop('sha256', None)
    return result
