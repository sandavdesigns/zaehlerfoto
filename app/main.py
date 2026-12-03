import csv
import hashlib
import io
import json
import os
import socket
import sqlite3
import uuid
import warnings
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal
from pydantic import BaseModel, Field

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

from . import db
from .models import Correction, Settings
from .metadata import filename_metadata, review_warnings
from .processing import Worker, prepare_image, utc_now

MAX_BYTES = 25 * 1024 * 1024
STATIC = Path(__file__).parent / 'static'


@asynccontextmanager
async def lifespan(app):
    db.initialize()
    worker = Worker()
    if os.environ.get('DISABLE_WORKER') != '1':
        worker.start()
    yield
    if worker.thread.is_alive():
        worker.stop()


app = FastAPI(title='Zählerfoto', lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware('http')
async def local_origin_guard(request: Request, call_next):
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        origin = request.headers.get('origin')
        if origin and urlsplit(origin).netloc != request.headers.get('host'):
            return Response('Fremder Ursprung nicht erlaubt', status_code=403)
        length = request.headers.get('content-length')
        if length and int(length) > 30 * 1024 * 1024:
            return Response('Maximal 30 MB pro Anfrage; Fotos einzeln hochladen', status_code=413)
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    return response


@app.get('/healthz')
def health():
    with db.connect() as connection:
        connection.execute('SELECT 1').fetchone()
    return {'status': 'ok'}


@app.get('/api/settings')
def get_settings():
    return db.settings()


@app.put('/api/settings')
def save_settings(settings: Settings):
    with db.connect() as connection:
        connection.execute('UPDATE settings SET body=? WHERE id=1', (settings.model_dump_json(),))
    return settings


@app.post('/api/ollama/test')
def test_ollama(settings: Settings):
    try:
        with httpx.Client(timeout=10, trust_env=False) as client:
            response = client.get(settings.ollama_url + '/api/tags')
            response.raise_for_status()
            names = [entry['name'] for entry in response.json().get('models', [])]
            show = client.post(settings.ollama_url + '/api/show', json={'model': settings.model})
            if show.status_code == 404:
                raise HTTPException(400, 'Server erreichbar, gewähltes Modell ist nicht installiert. Mit ollama pull auf dem Ollama-Server laden.')
            show.raise_for_status()
            capabilities = show.json().get('capabilities')
            vision = 'vision' in capabilities if capabilities is not None else None
            if vision is False:
                raise HTTPException(400, 'Dieses Modell unterstützt keine Bilder. Ein Vision-Modell auswählen.')
            return {'ok': True, 'models': names, 'vision': vision}
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(504, 'Ollama antwortet nicht innerhalb von 10 Sekunden. Erreichbarkeit vom Docker-Server, Firewall und Port prüfen (Standard: 11434).')
    except httpx.ConnectError as exc:
        causes = []
        cause = exc
        while cause is not None and len(causes) < 10:
            causes.append(cause)
            cause = cause.__cause__ or cause.__context__
        if any(isinstance(c, socket.gaierror) for c in causes):
            detail = 'Der Ollama-Hostname kann im Container nicht aufgelöst werden. IP-Adresse oder DNS-Konfiguration prüfen.'
        elif any(isinstance(c, ConnectionRefusedError) for c in causes):
            detail = 'Verbindung zum Ollama-Port abgelehnt. Läuft Ollama auf diesem Port und lauscht es auf der Netzwerkadresse statt nur auf 127.0.0.1? Standardport: 11434.'
        else:
            detail = 'Keine Verbindung zu Ollama möglich. Vollständige Adresse mit http:// und Port eintragen (Standard: 11434); Netzwerkfreigabe, Firewall und bei HTTPS das Zertifikat prüfen.'
        raise HTTPException(502, detail)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (401, 403):
            detail = f'Server erreichbar, aber Zugriff verweigert (HTTP {code}). Ein vorgeschalteter Proxy verlangt möglicherweise eine Anmeldung.'
        elif code == 404:
            detail = 'Server erreichbar, aber /api/tags wurde nicht gefunden (HTTP 404). Die Adresse muss auf die Ollama-API zeigen, nicht auf Hermes oder eine Weboberfläche.'
        else:
            detail = f'Ollama oder der vorgeschaltete Proxy meldet HTTP {code}. Serverprotokoll prüfen.'
        raise HTTPException(502, detail)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Server erreichbar, aber die Antwort ist keine gültige Ollama-Modellliste. Basisadresse und Port prüfen; keine Weboberfläche als Ziel verwenden.')
    except httpx.HTTPError:
        raise HTTPException(502, 'Verbindung beim Austausch mit Ollama abgebrochen. Netzwerk und Proxy prüfen.')


def require_job(connection, job_id):
    row = connection.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if row is None:
        raise HTTPException(404, 'Foto nicht gefunden')
    return row


@app.get('/api/jobs')
def list_jobs():
    with db.connect() as connection:
        return [db.job_dict(row) for row in connection.execute('SELECT * FROM jobs ORDER BY uploaded_at DESC, id DESC')]


class JobSelection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


class BulkAction(JobSelection):
    action: Literal['retry', 'now', 'night', 'unconfirm', 'delete']


@app.post('/api/jobs/bulk')
def bulk_jobs(selection: BulkAction):
    processed, skipped, deleted = [], [], []
    with db.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        for job_id in dict.fromkeys(selection.ids):
            row = connection.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            reason = None
            if row is None:
                reason = 'Foto nicht gefunden'
            elif row['status'] == 'processing':
                reason = 'Foto wird gerade verarbeitet'
            elif selection.action == 'retry' and row['status'] not in ('review', 'failed'):
                reason = 'Nur fehlerhafte oder noch zu prüfende Fotos können erneut ausgelesen werden'
            elif selection.action in ('now', 'night') and row['status'] != 'queued':
                reason = 'Zeitplanung ist nur für wartende Fotos möglich'
            elif selection.action == 'unconfirm' and row['status'] != 'confirmed':
                reason = 'Foto ist nicht bestätigt'
            if reason:
                skipped.append({'id': job_id, 'reason': reason})
                continue
            if selection.action == 'retry':
                connection.execute("UPDATE jobs SET status='queued',error=NULL,started_at=NULL,finished_at=NULL,warnings_acknowledged=0 WHERE id=?", (job_id,))
            elif selection.action in ('now', 'night'):
                connection.execute('UPDATE jobs SET mode=? WHERE id=?', (selection.action, job_id))
            elif selection.action == 'unconfirm':
                connection.execute("UPDATE jobs SET status='review',warnings_acknowledged=0 WHERE id=?", (job_id,))
            else:
                connection.execute('DELETE FROM jobs WHERE id=?', (job_id,))
                deleted.append(row['id'])
            processed.append(job_id)
    for job_id in deleted:
        for suffix in ('.jpg', '.original'):
            (db.data_dir() / 'photos' / (job_id + suffix)).unlink(missing_ok=True)
    return {'processed': processed, 'skipped': skipped}


@app.get('/api/stats')
def stats():
    counts = dict.fromkeys(('queued', 'processing', 'review', 'confirmed', 'failed'), 0)
    with db.connect() as connection:
        counts.update({r[0]: r[1] for r in connection.execute('SELECT status,COUNT(*) FROM jobs GROUP BY status')})
    return counts


def store_upload(content, filename, mode):
    digest = hashlib.sha256(content).hexdigest()
    with db.connect() as connection:
        if connection.execute('SELECT 1 FROM jobs WHERE sha256=?', (digest,)).fetchone():
            return None
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        preview, captured = prepare_image(content)
    metadata = filename_metadata(filename)
    captured_source = 'EXIF' if captured else ('Dateiname' if metadata['captured_at'] else None)
    captured = captured or metadata['captured_at']
    job_id = uuid.uuid4().hex
    photo = db.data_dir() / 'photos' / (job_id + '.jpg')
    original = db.data_dir() / 'photos' / (job_id + '.original')
    try:
        photo.write_bytes(preview)
        original.write_bytes(content)
        with db.connect() as connection:
            connection.execute('INSERT INTO jobs(id,sha256,filename,status,mode,uploaded_at,captured_at,captured_source,filename_meter_hint,filename_captured_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                (job_id, digest, filename, 'queued', mode, utc_now(), captured, captured_source, metadata['meter_hint'], metadata['captured_at']))
    except BaseException as exc:
        photo.unlink(missing_ok=True)
        original.unlink(missing_ok=True)
        if isinstance(exc, sqlite3.IntegrityError):
            return None
        raise
    return job_id


@app.post('/api/upload')
async def upload(files: list[UploadFile] = File(...), mode: str = Form('now')):
    if mode not in ('now', 'night'):
        raise HTTPException(422, 'Unbekannter Verarbeitungsmodus')
    result = {'accepted': [], 'duplicates': [], 'rejected': []}
    for file in files:
        filename = (file.filename or 'Foto').replace('\\', '/').split('/')[-1][:240]
        try:
            content = await file.read(MAX_BYTES + 1)
            if len(content) > MAX_BYTES:
                raise ValueError('Datei ist größer als 25 MB')
            job_id = await run_in_threadpool(store_upload, content, filename, mode)
            if job_id:
                result['accepted'].append(job_id)
            else:
                result['duplicates'].append(filename)
        except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            result['rejected'].append({'filename': filename, 'error': 'Ungültiges Bild, mehr als 25 MB oder mehr als 40 Megapixel. JPEG, PNG, WebP oder HEIC verwenden.'})
        finally:
            await file.close()
    return result


@app.get('/api/jobs/{job_id}/image')
def job_image(job_id: str):
    with db.connect() as connection:
        require_job(connection, job_id)
    return FileResponse(db.data_dir() / 'photos' / (job_id + '.jpg'), media_type='image/jpeg')


@app.get('/api/jobs/{job_id}/original')
def job_original(job_id: str):
    with db.connect() as connection:
        row = require_job(connection, job_id)
    return FileResponse(db.data_dir() / 'photos' / (job_id + '.original'), filename=row['filename'], media_type='application/octet-stream')


@app.get('/api/jobs/{job_id}/model-response')
def model_response(job_id: str):
    with db.connect() as connection:
        row = require_job(connection, job_id)
    raw = row['raw_response']
    if raw is None:
        content = ('Keine Modellantwort gespeichert.\n'
                   f"Status: {row['status']}\nModell: {row['model'] or 'noch nicht gestartet'}\n"
                   f"Fehler: {row['error'] or 'kein Fehler gespeichert'}\n"
                   'Bei wartenden oder laufenden Aufträgen ist noch kein Ergebnis verfügbar.')
    elif not raw.strip():
        content = ('Ollama hat einen leeren Antworttext geliefert.\n'
                   f"Status: {row['status']}\nModell: {row['model']}\n"
                   f"Fehler: {row['error'] or 'kein Fehler gespeichert'}")
    else:
        content = raw
    return Response(content,
                    media_type='text/plain; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="modellantwort.txt"'})


@app.put('/api/jobs/{job_id}')
def correct(job_id: str, correction: Correction):
    with db.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = require_job(connection, job_id)
        if row['status'] in ('queued', 'processing'):
            raise HTTPException(409, 'Foto wird noch verarbeitet')
        source = row['captured_source'] if correction.captured_at == row['captured_at'] else ('Manuell' if correction.captured_at else None)
        meters = [meter.model_dump() for meter in correction.meters]
        candidate = {**db.job_dict(row), 'meters': meters, 'document_type': correction.document_type,
                     'notes': correction.notes, 'captured_at': correction.captured_at, 'captured_source': source}
        warnings = review_warnings(candidate)
        if correction.confirmed and warnings and not correction.warnings_acknowledged:
            raise HTTPException(422, 'Bitte die Prüfhinweise kontrollieren und ausdrücklich bestätigen: ' + ' '.join(warnings))
        first = meters[0] if meters else {}
        connection.execute('UPDATE jobs SET status=?,meter_type=?,meter_number=?,readings=?,meters=?,document_type=?,notes=?,captured_at=?,captured_source=?,warnings_acknowledged=?,error=NULL WHERE id=?',
            ('confirmed' if correction.confirmed else 'review', first.get('meter_type'), first.get('meter_number'),
             json.dumps(first.get('readings', [])), json.dumps(meters), correction.document_type, correction.notes,
             correction.captured_at, source, int(correction.confirmed and correction.warnings_acknowledged), job_id))
        return db.job_dict(require_job(connection, job_id))


class Rotation(BaseModel):
    degrees: Literal[90, 180, 270]


@app.post('/api/jobs/{job_id}/rotate')
def rotate_job(job_id: str, rotation: Rotation):
    photo = None
    old_bytes = None
    try:
        with db.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = require_job(connection, job_id)
            if row['status'] in ('queued', 'processing'):
                raise HTTPException(409, 'Laufende oder wartende Fotos können nicht gedreht werden. Erst Verarbeitung abwarten.')
            photo = db.data_dir() / 'photos' / (job_id + '.jpg')
            old_bytes = photo.read_bytes()
            with Image.open(io.BytesIO(old_bytes)) as image:
                output = io.BytesIO()
                image.rotate(-rotation.degrees, expand=True).save(output, 'JPEG', quality=95)
            temporary = photo.with_suffix('.rotate.tmp')
            try:
                temporary.write_bytes(output.getvalue())
                os.replace(temporary, photo)
            finally:
                temporary.unlink(missing_ok=True)
            connection.execute("UPDATE jobs SET rotation_clockwise=(rotation_clockwise+?)%360,warnings_acknowledged=0,status=CASE WHEN status='confirmed' THEN 'review' ELSE status END WHERE id=?",
                               (rotation.degrees, job_id))
            result = db.job_dict(require_job(connection, job_id))
        return result
    except Exception:
        # Restore the preview if the database transaction failed; original never changes.
        if photo is not None and old_bytes is not None:
            photo.write_bytes(old_bytes)
        raise


@app.post('/api/jobs/{job_id}/retry')
def retry(job_id: str):
    with db.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = require_job(connection, job_id)
        if row['status'] in ('processing', 'confirmed'):
            raise HTTPException(409, 'Laufende oder bestätigte Fotos können nicht neu erkannt werden. Bestätigung gegebenenfalls zuerst zurücknehmen.')
        connection.execute("UPDATE jobs SET status='queued',error=NULL,started_at=NULL,finished_at=NULL,warnings_acknowledged=0 WHERE id=?", (job_id,))
    return {'ok': True}


@app.delete('/api/jobs/{job_id}')
def delete(job_id: str):
    with db.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = require_job(connection, job_id)
        if row['status'] == 'processing':
            raise HTTPException(409, 'Laufende Verarbeitung zuerst abwarten')
        connection.execute('DELETE FROM jobs WHERE id=?', (job_id,))
    for suffix in ('.jpg', '.original'):
        (db.data_dir() / 'photos' / (job_id + suffix)).unlink(missing_ok=True)
    return {'ok': True}


@app.post('/api/queue/start')
def start_queue():
    with db.connect() as connection:
        connection.execute("UPDATE jobs SET mode='now' WHERE status='queued'")
    return {'ok': True}


def csv_safe(value):
    text = '' if value is None else str(value)
    if text.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', '\n')):
        return "'" + text
    return text


@app.get('/api/export.csv')
def export(confirmed_only: bool = True):
    return export_csv(confirmed_only)


class ExportSelection(JobSelection):
    confirmed_only: bool = False


@app.post('/api/export.csv')
def export_selected(selection: ExportSelection):
    return export_csv(selection.confirmed_only, list(dict.fromkeys(selection.ids)))


def export_csv(confirmed_only=True, ids=None):
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['Foto-ID', 'Dateiname', 'Aufnahmezeit', 'Zeitquelle', 'Uploadzeit', 'Zählertyp', 'Zählernummer', 'Register', 'Zählerstand', 'Einheit', 'Status', 'Hinweise', 'Dokumenttyp', 'Zählerposition', 'Ablesedatum auf Beleg', 'Dateiname-Zählerhinweis', 'Prüfhinweise'])
    with db.connect() as connection:
        conditions, parameters = [], []
        if confirmed_only:
            conditions.append("status='confirmed'")
        if ids is not None:
            conditions.append('id IN (' + ','.join('?' for _ in ids) + ')')
            parameters.extend(ids)
            count = connection.execute('SELECT COUNT(*) FROM jobs WHERE id IN (' + ','.join('?' for _ in ids) + ')', ids).fetchone()[0]
            if count != len(ids):
                raise HTTPException(409, 'Die Auswahl enthält inzwischen gelöschte Fotos. Liste aktualisieren und erneut exportieren.')
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        rows = connection.execute('SELECT * FROM jobs' + where + ' ORDER BY uploaded_at,id', parameters)
        for row in rows:
            job = db.job_dict(row)
            for position, meter in enumerate(job['meters'] or [{}], 1):
                for reading in meter.get('readings', []) or [{}]:
                    notes = ' | '.join(filter(None, [job['notes'], meter.get('notes')]))
                    writer.writerow([csv_safe(v) for v in [row['id'], row['filename'], row['captured_at'], row['captured_source'],
                        row['uploaded_at'], {'gas': 'Gas', 'electricity': 'Strom'}.get(meter.get('meter_type'), ''), meter.get('meter_number'), reading.get('register'),
                        (reading.get('value') or '').replace('.', ','), reading.get('unit'), row['status'], notes,
                        job['document_type'], position, meter.get('reading_date'), job['filename_meter_hint'], ' | '.join(job['warnings'])]])
    return Response('\ufeff' + output.getvalue(), media_type='text/csv; charset=utf-8', headers={'Content-Disposition': 'attachment; filename="zaehlerstaende.csv"'})


app.mount('/static', StaticFiles(directory=STATIC), name='assets')
app.mount('/', StaticFiles(directory=STATIC, html=True), name='static')
