import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from .metadata import filename_metadata, review_warnings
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
        CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
          status TEXT NOT NULL, mode TEXT NOT NULL, uploaded_at TEXT NOT NULL,
          captured_at TEXT, captured_source TEXT, meter_type TEXT, meter_number TEXT,
          readings TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', error TEXT,
          model TEXT, raw_response TEXT, started_at TEXT, finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, uploaded_at);
        ''')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
        additions = {
            'meters': "TEXT NOT NULL DEFAULT '[]'",
            'document_type': "TEXT NOT NULL DEFAULT 'unknown'",
            'filename_meter_hint': 'TEXT',
            'filename_captured_at': 'TEXT',
            'rotation_clockwise': 'INTEGER NOT NULL DEFAULT 0',
            'warnings_acknowledged': 'INTEGER NOT NULL DEFAULT 0',
        }
        for name, declaration in additions.items():
            if name not in columns:
                db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {declaration}')

        if not db.execute("SELECT 1 FROM schema_migrations WHERE name='document_fields_v1'").fetchone():
            for row in db.execute('SELECT id,meter_type,meter_number,readings FROM jobs').fetchall():
                try:
                    readings = json.loads(row['readings'] or '[]')
                except (TypeError, ValueError, json.JSONDecodeError):
                    readings = []
                if row['meter_type'] or row['meter_number'] or readings:
                    meter = {
                        'meter_type': row['meter_type'],
                        'meter_number': row['meter_number'],
                        'readings': readings,
                        'notes': '',
                        'reading_date': None,
                    }
                    db.execute("UPDATE jobs SET meters=?,document_type='meter_photo' WHERE id=?",
                               (json.dumps([meter], ensure_ascii=False), row['id']))
            db.execute("INSERT INTO schema_migrations(name) VALUES ('document_fields_v1')")

        # This is deliberately one-shot: clearing a filename-derived timestamp later
        # is a user decision and must survive subsequent application starts.
        if not db.execute("SELECT 1 FROM schema_migrations WHERE name='filename_metadata_v1'").fetchone():
            for row in db.execute('SELECT id,filename,captured_at,captured_source FROM jobs').fetchall():
                metadata = filename_metadata(row['filename'])
                captured_at = row['captured_at']
                captured_source = row['captured_source']
                if captured_at is None and captured_source is None and metadata['captured_at']:
                    captured_at = metadata['captured_at']
                    captured_source = 'Dateiname'
                db.execute('''UPDATE jobs
                              SET filename_meter_hint=?,filename_captured_at=?,captured_at=?,captured_source=?
                              WHERE id=?''',
                           (metadata['meter_hint'], metadata['captured_at'], captured_at, captured_source, row['id']))
            db.execute("INSERT INTO schema_migrations(name) VALUES ('filename_metadata_v1')")
        defaults = Settings(ollama_url=os.environ.get('OLLAMA_URL', 'http://host.docker.internal:11434'),
                            model=os.environ.get('OLLAMA_MODEL', 'qwen3-vl:8b-instruct'))
        db.execute('INSERT OR IGNORE INTO settings VALUES (1, ?)', (defaults.model_dump_json(),))
        db.execute("UPDATE jobs SET status='queued', started_at=NULL WHERE status='processing'")


def settings():
    with connect() as db:
        return Settings.model_validate_json(db.execute('SELECT body FROM settings WHERE id=1').fetchone()[0])


def job_dict(row):
    result = dict(row)
    result['readings'] = json.loads(result.get('readings') or '[]')
    result['meters'] = json.loads(result.get('meters') or '[]')
    if result['meters']:
        first = result['meters'][0]
        result['meter_type'] = first.get('meter_type')
        result['meter_number'] = first.get('meter_number')
        result['readings'] = first.get('readings') or []
        result['reading_date'] = first.get('reading_date')
    else:
        result['reading_date'] = None
    result['rotation_clockwise'] = result.get('rotation_clockwise') or 0
    result['warnings_acknowledged'] = bool(result.get('warnings_acknowledged'))
    result.pop('raw_response', None)
    result.pop('sha256', None)
    result['warnings'] = review_warnings(result)
    return result
