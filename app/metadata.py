import re
from datetime import datetime


_TIMESTAMP = re.compile(r'_(\d{8})_(\d{6})(?=\.[^.]+$)', re.IGNORECASE)
_METER_HINT = re.compile(r'_S([^_]+)_S2[^_]*(?:_|\.)', re.IGNORECASE)


def filename_metadata(filename: str) -> dict[str, str | None]:
    """Extract conservative hints from a filename without assigning them to a meter."""
    name = (filename or '').replace('\\', '/').rsplit('/', 1)[-1]
    captured_at = None
    match = _TIMESTAMP.search(name)
    if match:
        try:
            captured_at = datetime.strptime(''.join(match.groups()), '%Y%m%d%H%M%S').isoformat()
        except ValueError:
            pass

    hint_match = _METER_HINT.search(name)
    meter_hint = hint_match.group(1) if hint_match else None
    return {'captured_at': captured_at, 'meter_hint': meter_hint}


def review_warnings(job: dict) -> list[str]:
    """Return current review warnings; never persist stale warning text."""
    warnings: list[str] = []
    meters = job.get('meters') or []
    hint = job.get('filename_meter_hint')
    detected_numbers = [str(m.get('meter_number')).strip() for m in meters if m.get('meter_number')]

    normalized = lambda value: re.sub(r'[^A-Z0-9]', '', str(value).upper())
    normalized_numbers = [normalized(number) for number in detected_numbers]
    if hint and detected_numbers and normalized(hint) not in normalized_numbers:
        warnings.append('Zählernummer im Dateinamen weicht von der Erkennung ab.')
    if not meters:
        warnings.append('Kein Zähler erkannt.')

    for index, meter in enumerate(meters, 1):
        prefix = f'Zähler {index}'
        if not meter.get('meter_type'):
            warnings.append(f'{prefix}: Zählertyp fehlt.')
        if not str(meter.get('meter_number') or '').strip():
            warnings.append(f'{prefix}: Zählernummer fehlt.')
        readings = meter.get('readings') or []
        if not readings:
            warnings.append(f'{prefix}: Zählerstand fehlt.')
        for reading_index, reading in enumerate(readings, 1):
            reading_prefix = f'{prefix}, Stand {reading_index}'
            if meter.get('meter_type') == 'electricity' and not str(reading.get('register') or '').strip():
                warnings.append(f'{reading_prefix}: Register fehlt.')
            if str(reading.get('register') or '').strip().upper() in ('L1', 'L2', 'L3'):
                warnings.append(f'{reading_prefix}: Phasenanzeige als Register erkannt; am Foto korrigieren.')
            if reading.get('value') in (None, ''):
                warnings.append(f'{reading_prefix}: Wert fehlt.')
            if not reading.get('unit'):
                warnings.append(f'{reading_prefix}: Einheit fehlt.')

    if job.get('document_type') in ('other', 'unknown', None, ''):
        warnings.append('Dokumenttyp ist nicht sicher erkannt.')
    duplicates = {number for number in normalized_numbers if normalized_numbers.count(number) > 1}
    if duplicates:
        warnings.append('Dieselbe Zählernummer kommt mehrfach im Dokument vor.')
    if job.get('captured_source') == 'Dateiname':
        warnings.append('Aufnahmezeit stammt ungeprüft aus dem Dateinamen.')

    notes = ' '.join([str(job.get('notes') or '')] + [str(m.get('notes') or '') for m in meters])
    if re.search(r'\b(?:unleserlich|unsicher|unklar|abgeschnitten|reflexion)\w*\b', notes, re.IGNORECASE):
        warnings.append('Hinweise enthalten Erkennungsunsicherheiten.')
    return warnings
