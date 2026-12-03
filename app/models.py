from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re
from pydantic import BaseModel, Field, field_validator, model_validator


class Settings(BaseModel):
    ollama_url: str = 'http://host.docker.internal:11434'
    model: str = 'qwen3-vl:8b'
    timeout_seconds: int = Field(default=180, ge=10, le=1800)
    night_start: str = '22:00'
    night_end: str = '06:00'
    timezone: str = 'Europe/Berlin'
    paused: bool = False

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
    meter_type: Literal['electricity', 'gas'] | None = None
    meter_number: str | None = Field(default=None, max_length=100)
    readings: list[Reading] = Field(default_factory=list, max_length=20)
    notes: str = Field(default='', max_length=4000)


class Correction(Extraction):
    captured_at: str | None = None
    confirmed: bool = False

    @field_validator('captured_at')
    @classmethod
    def captured_time(cls, value):
        if not value:
            return None
        datetime.fromisoformat(value)
        return value

    @model_validator(mode='after')
    def complete_confirmation(self):
        if self.confirmed:
            if not self.meter_type or not self.meter_number or not self.meter_number.strip() or not self.readings:
                raise ValueError('Zum Bestätigen sind Zählertyp, Zählernummer und mindestens ein Stand erforderlich')
            for reading in self.readings:
                expected = 'kWh' if self.meter_type == 'electricity' else 'm³'
                if reading.value is None or reading.unit != expected:
                    raise ValueError('Jeder Stand benötigt einen Wert und die zum Zählertyp passende Einheit')
            registers = [r.register for r in self.readings]
            if len(registers) != len(set(registers)):
                raise ValueError('Register dürfen pro Foto nicht doppelt vorkommen')
        return self
