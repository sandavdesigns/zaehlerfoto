from datetime import date, datetime
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Settings(BaseModel):
    ollama_url: str = 'http://host.docker.internal:11434'
    model: str = 'qwen3-vl:8b-instruct'
    timeout_seconds: int = Field(default=180, ge=10, le=1800)
    night_start: str = '22:00'
    night_end: str = '06:00'
    timezone: str = 'Europe/Berlin'
    paused: bool = False
    auto_rotate: bool = True

    @field_validator('ollama_url')
    @classmethod
    def valid_url(cls, value):
        value = value.strip().rstrip('/')
        url = urlsplit(value)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('HTTP(S)-Adresse ohne Zugangsdaten, Query oder Fragment erforderlich')
        if url.path not in ('', '/'):
            raise ValueError('Basisadresse ohne /api oder anderen Pfad verwenden')
        return value

    @field_validator('model')
    @classmethod
    def model_name(cls, value):
        if not value.strip() or len(value) > 200:
            raise ValueError('Modellname erforderlich (maximal 200 Zeichen)')
        return value.strip()

    @field_validator('night_start', 'night_end')
    @classmethod
    def time_string(cls, value):
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
            raise ValueError('Zeit muss HH:MM sein')
        return value

    @field_validator('timezone')
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError('Unbekannte Zeitzone')
        return value

    @model_validator(mode='after')
    def distinct_window(self):
        if self.night_start == self.night_end:
            raise ValueError('Start und Ende des Nachtfensters müssen verschieden sein')
        return self


class Reading(BaseModel):
    model_config = ConfigDict(extra='forbid')

    register: str | None = Field(default=None, max_length=50)
    value: str | None = Field(default=None, max_length=50)
    unit: Literal['kWh', 'm³'] | None = None

    @field_validator('value')
    @classmethod
    def decimal_string(cls, value):
        if value is None or value.strip() == '':
            return None
        value = value.strip().replace(',', '.')
        if not re.fullmatch(r'\d{1,20}(?:\.\d{1,8})?', value):
            raise ValueError('Stand als nichtnegative Zahl ohne Tausendertrennzeichen eingeben')
        return value


class Extraction(BaseModel):
    model_config = ConfigDict(extra='forbid')

    meter_type: Literal['electricity', 'gas'] | None = None
    meter_number: str | None = Field(default=None, max_length=100)
    readings: list[Reading] = Field(default_factory=list, max_length=20)
    notes: str = Field(default='', max_length=4000)
    reading_date: str | None = None

    @field_validator('reading_date')
    @classmethod
    def visible_reading_date(cls, value):
        if not value:
            return None
        return date.fromisoformat(value).isoformat()


class DocumentExtraction(BaseModel):
    model_config = ConfigDict(extra='forbid')

    document_type: Literal['meter_photo', 'reading_form', 'other', 'unknown'] = 'unknown'
    meters: list[Extraction] = Field(default_factory=list, max_length=20)
    notes: str = Field(default='', max_length=4000)
    rotation_clockwise: Literal[0, 90, 180, 270] = 0


class Correction(DocumentExtraction):
    captured_at: str | None = None
    confirmed: bool = False
    warnings_acknowledged: bool = False

    # Explicit compatibility fields for the original single-meter request body.
    meter_type: Literal['electricity', 'gas'] | None = None
    meter_number: str | None = Field(default=None, max_length=100)
    readings: list[Reading] = Field(default_factory=list, max_length=20)
    reading_date: str | None = None

    @model_validator(mode='before')
    @classmethod
    def normalize_legacy_meter(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        legacy_keys = ('meter_type', 'meter_number', 'readings', 'reading_date')
        legacy_present = any(key in data for key in legacy_keys)
        if legacy_present and not data.get('meters'):
            data.setdefault('document_type', 'meter_photo')
            data['meters'] = [{
                'meter_type': data.get('meter_type'),
                'meter_number': data.get('meter_number'),
                'readings': data.get('readings') or [],
                'notes': '',
                'reading_date': data.get('reading_date'),
            }]
        return data

    @field_validator('captured_at')
    @classmethod
    def captured_time(cls, value):
        if not value:
            return None
        datetime.fromisoformat(value)
        return value

    @field_validator('reading_date')
    @classmethod
    def legacy_reading_date(cls, value):
        if not value:
            return None
        return date.fromisoformat(value).isoformat()

    @model_validator(mode='after')
    def complete_confirmation(self):
        for meter in self.meters:
            registers = [reading.register for reading in meter.readings if reading.register]
            if len(registers) != len(set(registers)):
                raise ValueError('Register dürfen innerhalb eines Zählers nicht doppelt vorkommen')
        if self.confirmed:
            if not self.meters:
                raise ValueError('Zum Bestätigen ist mindestens ein Zähler erforderlich')
            for meter in self.meters:
                if not meter.meter_type or not meter.meter_number or not meter.meter_number.strip() or not meter.readings:
                    raise ValueError('Jeder bestätigte Zähler benötigt Typ, Zählernummer und mindestens einen Stand')
                expected = 'kWh' if meter.meter_type == 'electricity' else 'm³'
                for reading in meter.readings:
                    if reading.value is None or reading.unit != expected:
                        raise ValueError('Jeder Stand benötigt einen nichtnegativen Wert und die zum Zählertyp passende Einheit')

        if self.meters:
            first = self.meters[0]
            self.meter_type = first.meter_type
            self.meter_number = first.meter_number
            self.readings = first.readings
            self.reading_date = first.reading_date

        return self
