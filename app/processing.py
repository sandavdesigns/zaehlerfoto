import base64
import io
import json
import logging
import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import httpx
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from . import db
from .models import Extraction

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 40_000_000
logger = logging.getLogger(__name__)
PROMPT = '''Lies dieses Foto eines Strom- oder Gaszählers. Liefere ausschließlich das verlangte JSON.
Nur tatsächlich sichtbare Zeichen übernehmen, keine Ziffern ergänzen oder raten.
meter_type: electricity oder gas, sonst null. meter_number: Serien-/Zählernummer als String,
führende Nullen erhalten. Keine Artikelnummer, Typbezeichnung oder Kundennummer verwenden.
readings: alle gleichzeitig sichtbaren Zählerstände mit zugehörigem sichtbaren OBIS-Register
(z.B. 1.8.0, 1.8.1, 1.8.2, 2.8.0); unbekanntes Register null. Niemals nicht sichtbare Register erfinden.
value: String mit Punkt als Dezimaltrennzeichen, ohne Tausendertrennzeichen. Rote Nachkommastellen
bei Gas berücksichtigen. Einheit kWh bei Strom oder m³ bei Gas; keine Umrechnung.
Unleserliche Felder null, bei unleserlichem Stand value null. notes auf Deutsch mit sichtbaren
Unklarheiten, Reflexionen oder unvollständigen Ziffern. Kein Datum schätzen.'''


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def night_allowed(settings, now=None):
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(settings.timezone))
    current = local.strftime('%H:%M')
    start, end = settings.night_start, settings.night_end
    return start <= current < end if start < end else current >= start or current < end


def prepare_image(content):
    with Image.open(io.BytesIO(content)) as original:
        exif = original.getexif()
        # DateTimeOriginal belongs to the Exif IFD, not necessarily the root IFD.
        try:
            detail = exif.get_ifd(0x8769)
        except (KeyError, TypeError, ValueError):
            detail = {}
        timestamp = detail.get(36867) or exif.get(36867)
        offset = detail.get(36881) or exif.get(36881)
        captured = None
        if timestamp:
            try:
                parsed = datetime.strptime(str(timestamp).strip('\x00'), '%Y:%m:%d %H:%M:%S')
                captured = parsed.isoformat()
                if offset:
                    candidate = captured + str(offset).strip('\x00')
                    datetime.fromisoformat(candidate)
                    captured = candidate
            except (ValueError, TypeError):
                captured = None
        image = ImageOps.exif_transpose(original).convert('RGB')
        image.thumbnail((2400, 2400))
        output = io.BytesIO()
        image.save(output, format='JPEG', quality=92)
        return output.getvalue(), captured


def infer(path, settings):
    encoded = base64.b64encode(path.read_bytes()).decode('ascii')
    with httpx.Client(timeout=httpx.Timeout(settings.timeout_seconds, connect=10), trust_env=False) as client:
        response = client.post(settings.ollama_url + '/api/chat', json={
            'model': settings.model, 'stream': False,
            'messages': [{'role': 'user', 'content': PROMPT, 'images': [encoded]}],
            'format': Extraction.model_json_schema(),
            'options': {'temperature': 0, 'num_ctx': 8192, 'num_predict': 1500},
            'keep_alive': '0s',
        })
        response.raise_for_status()
        raw = response.json()['message']['content']
        result = Extraction.model_validate_json(raw)
        return result, raw


class Worker:
    def __init__(self):
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name='meter-worker', daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=3)

    def process_once(self):
        settings = db.settings()
        if settings.paused:
            return False
        with db.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute("SELECT * FROM jobs WHERE status='queued' AND (mode='now' OR ?) ORDER BY uploaded_at, id LIMIT 1",
                                     (night_allowed(settings),)).fetchone()
            if not row:
                return False
            connection.execute("UPDATE jobs SET status='processing',started_at=?,error=NULL,model=? WHERE id=?",
                               (utc_now(), settings.model, row['id']))
        try:
            result, raw = infer(db.data_dir() / 'photos' / (row['id'] + '.jpg'), settings)
            with db.connect() as connection:
                connection.execute("UPDATE jobs SET status='review',meter_type=?,meter_number=?,readings=?,notes=?,raw_response=?,finished_at=? WHERE id=? AND status='processing'",
                    (result.meter_type, result.meter_number, json.dumps([r.model_dump() for r in result.readings]), result.notes, raw, utc_now(), row['id']))
        except Exception as exc:
            # Never log images, full model responses or credentials.
            logger.warning('Job %s failed: %s', row['id'], type(exc).__name__)
            if isinstance(exc, httpx.HTTPStatusError):
                message = f'Ollama HTTP {exc.response.status_code}. Modellname und Server prüfen.'
            elif isinstance(exc, httpx.TimeoutException):
                message = 'Ollama-Zeitlimit überschritten. Zeitlimit erhöhen und erneut versuchen.'
            elif isinstance(exc, httpx.RequestError):
                message = 'Ollama nicht erreichbar. Adresse und Netzwerk prüfen.'
            else:
                message = 'Antwort nicht lesbar oder nicht im erwarteten Format. Bildmodell prüfen und erneut versuchen.'
            with db.connect() as connection:
                connection.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE id=?", (message, utc_now(), row['id']))
        return True

    def run(self):
        while not self.stop_event.is_set():
            try:
                worked = self.process_once()
            except Exception:
                logger.exception('Queue worker error')
                worked = False
            if not worked:
                self.stop_event.wait(2)
