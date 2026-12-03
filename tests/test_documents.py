import io
import json
import sqlite3

import pytest
from PIL import Image

from test_app import client, photo, upload, mark_review, correction
from app import db, processing
from app.metadata import filename_metadata
from app.models import DocumentExtraction

FILENAME = 'X_100_S1TEST0000000099_S2DEMO02_T_0_MZE_0_MZE_20261122_132849.jpg'


def meter(number='00123', value='123.45', register='1.8.0'):
    return {'meter_type': 'electricity', 'meter_number': number,
            'readings': [{'register': register, 'value': value, 'unit': 'kWh'}],
            'notes': '', 'reading_date': None}


def document(meters=None, **changes):
    return {'document_type': 'meter_photo', 'meters': meters if meters is not None else [meter()],
            'notes': '', 'captured_at': None, 'confirmed': False, 'warnings_acknowledged': False, **changes}


def test_filename_date_validated_and_hint_separate():
    result = filename_metadata(FILENAME)
    assert result['captured_at'] == '2026-11-22T13:28:49'
    assert result['meter_hint'] == '1TEST0000000099'
    assert filename_metadata('photo_20260230_120000.jpg')['captured_at'] is None
    assert filename_metadata('photo_20261122_256199.jpg')['captured_at'] is None
    assert filename_metadata('random123456789.jpg')['meter_hint'] is None


def test_filename_fallback_and_exif_precedence(client):
    upload(client, filename=FILENAME)
    job = client.get('/api/jobs').json()[0]
    assert job['captured_at'] == '2026-11-22T13:28:49'
    assert job['captured_source'] == 'Dateiname'
    assert job['filename_meter_hint'] == '1TEST0000000099'
    assert job['meter_number'] is None
    exif = Image.Exif()
    exif[0x8769] = {36867: '2026:11:23 10:11:12', 36881: '+01:00'}
    upload(client, content=photo(exif=exif), filename=FILENAME)
    job = client.get('/api/jobs').json()[0]
    assert job['captured_at'] == '2026-11-23T10:11:12+01:00'
    assert job['captured_source'] == 'EXIF'


def test_multiple_meters_csv_does_not_mix_values(client):
    job_id = upload(client)
    mark_review(job_id)
    first = meter('000111', '4810', 'HT')
    first['readings'].append({'register': 'NT', 'value': '7632', 'unit': 'kWh'})
    first['reading_date'] = '2026-11-25'
    second = {'meter_type': 'gas', 'meter_number': '000222', 'readings': [{'register': None, 'value': '58179.47', 'unit': 'm³'}], 'notes': 'Handschrift', 'reading_date': None}
    body = document([first, second], document_type='reading_form', confirmed=True, warnings_acknowledged=True)
    response = client.put(f'/api/jobs/{job_id}', json=body)
    assert response.status_code == 200, response.text
    job = response.json()
    assert len(job['meters']) == 2
    assert job['meters'][0]['readings'][1]['register'] == 'NT'
    import csv
    rows = list(csv.DictReader(io.StringIO(client.get('/api/export.csv').text.lstrip('\ufeff')), delimiter=';'))
    assert len(rows) == 3
    assert [r['Zählernummer'] for r in rows] == ['000111', '000111', '000222']
    assert [r['Zählerstand'] for r in rows] == ['4810', '7632', '58179,47']
    assert rows[0]['Ablesedatum auf Beleg'] == '2026-11-25'
    assert rows[2]['Einheit'] == 'm³'


def test_conflicting_hint_requires_acknowledgement_and_never_overwrites(client):
    job_id = upload(client, filename=FILENAME)
    mark_review(job_id)
    body = document([meter('OTHER123')], captured_at='2026-11-22T13:28:49')
    saved = client.put(f'/api/jobs/{job_id}', json=body)
    assert saved.status_code == 200
    assert saved.json()['meters'][0]['meter_number'] == 'OTHER123'
    assert saved.json()['warnings']
    body['confirmed'] = True
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 422
    body['warnings_acknowledged'] = True
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 200


def test_cropped_reading_and_missing_number_cannot_be_confirmed(client):
    job_id = upload(client)
    mark_review(job_id)
    incomplete = meter(number=None, value=None)
    body = document([incomplete], confirmed=False)
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 200
    body.update(confirmed=True, warnings_acknowledged=True)
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 422


def test_register_scope_per_meter_and_reading_date_validation(client):
    job_id = upload(client)
    mark_review(job_id)
    body = document([meter('001'), meter('002')], confirmed=True, warnings_acknowledged=True)
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 200
    body['meters'][0]['readings'].append(body['meters'][0]['readings'][0].copy())
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 422
    body = document([meter()], confirmed=False)
    body['meters'][0]['reading_date'] = '2026-02-31'
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 422


def test_manual_rotation_preserves_original_and_values(client):
    output = io.BytesIO()
    Image.new('RGB', (80, 40), 'blue').save(output, 'JPEG')
    content = output.getvalue()
    job_id = upload(client, content=content)
    assert client.post(f'/api/jobs/{job_id}/rotate', json={'degrees': 90}).status_code == 409
    mark_review(job_id)
    assert client.put(f'/api/jobs/{job_id}', json=correction()).status_code == 200
    response = client.post(f'/api/jobs/{job_id}/rotate', json={'degrees': 90})
    assert response.status_code == 200
    assert response.json()['status'] == 'review'
    assert response.json()['rotation_clockwise'] == 90
    assert response.json()['meters'][0]['meter_number'] == '0012345'
    assert Image.open(io.BytesIO(client.get(f'/api/jobs/{job_id}/image').content)).size == (40, 80)
    assert client.get(f'/api/jobs/{job_id}/original').content == content
    assert client.post(f'/api/jobs/{job_id}/rotate', json={'degrees': 45}).status_code == 422


def test_auto_rotation_runs_once_and_preserves_original(client, monkeypatch):
    output = io.BytesIO()
    Image.new('RGB', (80, 40), 'green').save(output, 'JPEG')
    content = output.getvalue()
    job_id = upload(client, content=content)
    calls = []
    def fake_infer(*args):
        calls.append(args)
        result = DocumentExtraction(document_type='meter_photo', meters=[meter()], rotation_clockwise=90 if len(calls) == 1 else 0)
        return result, result.model_dump_json()
    monkeypatch.setattr(processing, 'infer', fake_infer)
    assert processing.Worker().process_once()
    assert len(calls) == 2
    job = client.get('/api/jobs').json()[0]
    assert job['status'] == 'review'
    assert job['rotation_clockwise'] == 90
    assert Image.open(io.BytesIO(client.get(f'/api/jobs/{job_id}/image').content)).size == (40, 80)
    assert client.get(f'/api/jobs/{job_id}/original').content == content


def test_auto_rotation_can_be_disabled(client, monkeypatch):
    job_id = upload(client)
    settings = client.get('/api/settings').json()
    settings['auto_rotate'] = False
    client.put('/api/settings', json=settings)
    calls = []
    def fake_infer(*args):
        calls.append(args)
        result = DocumentExtraction(document_type='meter_photo', meters=[meter()], rotation_clockwise=90)
        return result, result.model_dump_json()
    monkeypatch.setattr(processing, 'infer', fake_infer)
    processing.Worker().process_once()
    assert len(calls) == 1
    assert client.get('/api/jobs').json()[0]['rotation_clockwise'] == 0


def test_legacy_db_migration_preserves_confirmations(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    connection = sqlite3.connect(tmp_path / 'meters.sqlite3')
    connection.execute('''CREATE TABLE jobs (id TEXT PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
        status TEXT NOT NULL, mode TEXT NOT NULL, uploaded_at TEXT NOT NULL, captured_at TEXT, captured_source TEXT,
        meter_type TEXT, meter_number TEXT, readings TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', error TEXT,
        model TEXT, raw_response TEXT, started_at TEXT, finished_at TEXT)''')
    connection.execute("INSERT INTO jobs(id,sha256,filename,status,mode,uploaded_at,meter_type,meter_number,readings) VALUES (?,?,?,?,?,?,?,?,?)",
        ('legacy', 'abc', FILENAME, 'confirmed', 'night', '2026-11-22T14:00:00+00:00', 'electricity', '00123', json.dumps(meter()['readings'])))
    connection.commit()
    connection.close()
    db.initialize()
    with db.connect() as connection:
        job = db.job_dict(connection.execute('SELECT * FROM jobs').fetchone())
        assert job['status'] == 'confirmed'
        assert job['meters'][0]['meter_number'] == '00123'
        assert job['captured_source'] == 'Dateiname'
        assert job['captured_at'] == '2026-11-22T13:28:49'
        connection.execute('UPDATE jobs SET captured_at=NULL,captured_source=NULL')
    db.initialize()
    with db.connect() as connection:
        job = db.job_dict(connection.execute('SELECT * FROM jobs').fetchone())
        assert job['captured_at'] is None
        assert len(job['meters']) == 1


def test_number_comparison_ignores_printed_spacing_and_gas_register():
    from app.metadata import review_warnings
    job = {'document_type': 'meter_photo', 'filename_meter_hint': '1TEST000099',
           'meters': [meter('1 TEST 0000 99')], 'captured_source': 'EXIF'}
    assert not review_warnings(job)
    job['meters'] = [{'meter_type': 'gas', 'meter_number': '1TEST000099',
                      'readings': [{'register': None, 'value': '12', 'unit': 'm³'}]}]
    assert not review_warnings(job)


def test_failed_second_rotation_keeps_first_reading_and_preview(client, monkeypatch):
    job_id = upload(client)
    before = client.get(f'/api/jobs/{job_id}/image').content
    calls = []
    def fake_infer(*args):
        calls.append(args)
        if len(calls) == 2:
            raise TimeoutError('synthetic timeout')
        result = DocumentExtraction(document_type='meter_photo', meters=[meter()], rotation_clockwise=90)
        return result, result.model_dump_json()
    monkeypatch.setattr(processing, 'infer', fake_infer)
    processing.Worker().process_once()
    job = client.get('/api/jobs').json()[0]
    assert job['status'] == 'review'
    assert job['meters'][0]['readings'][0]['value'] == '123.45'
    assert job['rotation_clockwise'] == 0
    assert job['warnings']
    assert client.get(f'/api/jobs/{job_id}/image').content == before
