import csv
import io
import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import db, processing
from app.main import app
from app.models import Extraction, Settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('DISABLE_WORKER', '1')
    with TestClient(app) as client:
        yield client


def photo(color='white', exif=None):
    output = io.BytesIO()
    Image.new('RGB', (100, 100), color).save(output, 'JPEG', **({'exif': exif} if exif else {}))
    return output.getvalue()


def upload(client, mode='now', content=None, filename='meter.jpg'):
    response = client.post('/api/upload', files={'files': (filename, content or photo(), 'image/jpeg')}, data={'mode': mode})
    assert response.status_code == 200, response.text
    return response.json()['accepted'][0]


def correction(**kwargs):
    return dict(meter_type='electricity', meter_number='0012345',
                readings=[{'register': '1.8.0', 'value': '1234.56', 'unit': 'kWh'}],
                notes='', captured_at=None, confirmed=True, **kwargs)


def mark_review(job_id):
    with db.connect() as connection:
        connection.execute("UPDATE jobs SET status='review' WHERE id=?", (job_id,))


def test_upload_duplicate_invalid_and_original(client):
    content = photo()
    job_id = upload(client, content=content)
    job = client.get('/api/jobs').json()[0]
    assert job['status'] == 'queued'
    assert job['captured_at'] is None
    assert client.get(f'/api/jobs/{job_id}/original').content == content
    assert client.get(f'/api/jobs/{job_id}/image').headers['content-type'] == 'image/jpeg'
    duplicate = client.post('/api/upload', files={'files': ('same.jpg', content)})
    assert duplicate.json()['duplicates'] == ['same.jpg']
    invalid = client.post('/api/upload', files={'files': ('fake.jpg', b'not a photo')})
    assert invalid.json()['rejected'][0]['filename'] == 'fake.jpg'
    assert len(client.get('/api/jobs').json()) == 1


def test_exif_original_timestamp(client):
    exif = Image.Exif()
    exif[0x8769] = {36867: '2026:12:02 16:42:00', 36881: '+01:00'}
    upload(client, content=photo(exif=exif))
    job = client.get('/api/jobs').json()[0]
    assert job['captured_at'] == '2026-12-02T16:42:00+01:00'
    assert job['captured_source'] == 'EXIF'


def test_exif_no_timezone_is_not_invented(client):
    exif = Image.Exif()
    exif[0x8769] = {36867: '2026:12:02 16:42:00'}
    upload(client, content=photo(exif=exif))
    assert client.get('/api/jobs').json()[0]['captured_at'] == '2026-12-02T16:42:00'


def test_settings_validation_and_persistence(client):
    settings = client.get('/api/settings').json()
    settings.update(ollama_url='http://192.168.1.3:11434/', paused=True)
    assert client.put('/api/settings', json=settings).status_code == 200
    db.initialize()
    assert db.settings().paused is True
    assert db.settings().ollama_url == 'http://192.168.1.3:11434'
    for key, value in [('night_start', '99:00'), ('timezone', 'fake/zone'), ('ollama_url', 'file:///etc/passwd'), ('model', '')]:
        assert client.put('/api/settings', json={**settings, key: value}).status_code == 422


@pytest.mark.parametrize('hour,allowed', [(20, False), (21, True), (23, True), (3, True), (5, False)])
def test_night_window(hour, allowed):
    # December: Berlin UTC+1, 22:00–06:00 local.
    assert processing.night_allowed(Settings(), datetime(2026, 12, 3, hour, tzinfo=timezone.utc)) is allowed


def test_worker_success_and_confirmed_export(client, monkeypatch):
    job_id = upload(client)
    result = Extraction(meter_type='electricity', meter_number='0012345', readings=[
        {'register': '1.8.1', 'value': '123.45', 'unit': 'kWh'},
        {'register': '1.8.2', 'value': '678.90', 'unit': 'kWh'}])
    monkeypatch.setattr(processing, 'infer', lambda *_: (result, result.model_dump_json()))
    assert processing.Worker().process_once()
    job = client.get('/api/jobs').json()[0]
    assert job['status'] == 'review'
    assert len(list(csv.reader(io.StringIO(client.get('/api/export.csv').text.lstrip('\ufeff')), delimiter=';'))) == 1
    body = {**result.model_dump(), 'captured_at': None, 'confirmed': True}
    assert client.put(f'/api/jobs/{job_id}', json=body).status_code == 200
    response = client.get('/api/export.csv')
    assert response.content.startswith(b'\xef\xbb\xbf')
    rows = list(csv.DictReader(io.StringIO(response.text.lstrip('\ufeff')), delimiter=';'))
    assert len(rows) == 2
    assert rows[0]['Zählernummer'] == '0012345'
    assert rows[0]['Zählerstand'] == '123,45'
    assert rows[1]['Register'] == '1.8.2'
    assert client.post(f'/api/jobs/{job_id}/retry').status_code == 409


def test_failure_retry_restart_and_pause(client, monkeypatch):
    job_id = upload(client)
    def timeout(*_):
        raise httpx.ReadTimeout('test')
    monkeypatch.setattr(processing, 'infer', timeout)
    worker = processing.Worker()
    assert worker.process_once()
    assert client.get('/api/jobs').json()[0]['status'] == 'failed'
    assert client.post(f'/api/jobs/{job_id}/retry').status_code == 200
    settings = client.get('/api/settings').json()
    client.put('/api/settings', json={**settings, 'paused': True})
    assert worker.process_once() is False
    with db.connect() as connection:
        connection.execute("UPDATE jobs SET status='processing' WHERE id=?", (job_id,))
    assert client.delete(f'/api/jobs/{job_id}').status_code == 409
    db.initialize()
    assert client.get('/api/jobs').json()[0]['status'] == 'queued'


def test_night_queue_does_not_block_immediate_jobs(client, monkeypatch):
    night_id = upload(client, 'night')
    now_id = upload(client, content=photo('blue'))
    monkeypatch.setattr(processing, 'night_allowed', lambda _: False)
    monkeypatch.setattr(processing, 'infer', lambda *_: (Extraction(), '{}'))
    worker = processing.Worker()
    assert worker.process_once()
    jobs = {j['id']: j for j in client.get('/api/jobs').json()}
    assert jobs[now_id]['status'] == 'review'
    assert jobs[night_id]['status'] == 'queued'
    assert worker.process_once() is False
    client.post('/api/queue/start')
    assert worker.process_once()


def test_confirmation_requires_values_and_matching_unit(client):
    job_id = upload(client)
    assert client.put(f'/api/jobs/{job_id}', json=correction()).status_code == 409
    mark_review(job_id)
    body = correction()
    for modification in [{'meter_number': None}, {'readings': []}, {'meter_type': 'gas'}, {'readings': [{'value': '1.234,5', 'unit': 'kWh'}]}]:
        assert client.put(f'/api/jobs/{job_id}', json={**body, **modification}).status_code == 422
    body['readings'][0]['value'] = '1234,56'
    body['captured_at'] = '2026-12-02T10:00:00'
    response = client.put(f'/api/jobs/{job_id}', json=body)
    assert response.status_code == 200
    assert response.json()['captured_source'] == 'Manuell'
    assert response.json()['readings'][0]['value'] == '1234.56'


def test_csv_formula_escaping_and_delete(client):
    job_id = upload(client, filename='=HYPERLINK(x).jpg')
    mark_review(job_id)
    body = correction()
    body['meter_number'] = '=1+2'
    client.put(f'/api/jobs/{job_id}', json=body)
    rows = list(csv.DictReader(io.StringIO(client.get('/api/export.csv').text.lstrip('\ufeff')), delimiter=';'))
    assert rows[0]['Zählernummer'] == "'=1+2"
    assert rows[0]['Dateiname'].startswith("'=")
    assert client.delete(f'/api/jobs/{job_id}').status_code == 200
    assert client.get(f'/api/jobs/{job_id}/image').status_code == 404
    assert list((db.data_dir() / 'photos').iterdir()) == []


def test_foreign_origin_rejected(client):
    assert client.post('/api/queue/start', headers={'Origin': 'http://evil.example'}).status_code == 403
    assert client.post('/api/queue/start', headers={'Origin': 'http://testserver'}).status_code == 200


def test_ollama_payload_validated(monkeypatch, tmp_path):
    path = tmp_path / 'image.jpg'
    path.write_bytes(photo())
    payloads = []
    real_client = httpx.Client
    def handle(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={'message': {'content': json.dumps({'meter_type': 'gas', 'meter_number': '0001', 'readings': [{'value': '123.456', 'unit': 'm³'}], 'notes': ''})}})
    monkeypatch.setattr(processing.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    result, raw = processing.infer(path, Settings())
    assert result.meter_number == '0001'
    assert payloads[0]['stream'] is False
    assert payloads[0]['messages'][0]['images']
    assert payloads[0]['format']['type'] == 'object'


def test_frontend_assets(client):
    assert client.get('/').status_code == 200
    assert client.get('/static/app.js').status_code == 200
    assert client.get('/static/style.css').status_code == 200


def test_batch_of_100_is_durable_and_processes_once(client, monkeypatch):
    ids = []
    for index in range(100):
        stream = io.BytesIO()
        Image.new('RGB', (40, 40), (index, 0, 0)).save(stream, 'PNG')
        ids.append(upload(client, content=stream.getvalue()))
    assert len(set(ids)) == 100
    db.initialize()
    calls = []
    def mock_infer(path, settings):
        calls.append(path.stem)
        result = Extraction(meter_type='gas', meter_number='001', readings=[{'value': '12.3', 'unit': 'm³'}])
        return result, result.model_dump_json()
    monkeypatch.setattr(processing, 'infer', mock_infer)
    worker = processing.Worker()
    for _ in range(100):
        assert worker.process_once()
    assert not worker.process_once()
    assert len(set(calls)) == 100
    assert client.get('/api/stats').json()['review'] == 100


def test_ollama_connection_and_vision_check(client, monkeypatch):
    import app.main as main
    real_client = httpx.Client
    capabilities = ['completion', 'vision']
    def respond(request):
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'qwen3-vl:8b-instruct'}]})
        return httpx.Response(200, json={'capabilities': capabilities})
    monkeypatch.setattr(main.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    assert client.post('/api/ollama/test', json={}).json()['vision'] is True
    capabilities.remove('vision')
    assert client.post('/api/ollama/test', json={}).status_code == 400


def test_invalid_model_output_becomes_failed(client, monkeypatch):
    upload(client)
    def broken(*_):
        return Extraction.model_validate_json('{"readings":[{"value":"maybe 12"}]}'), ''
    monkeypatch.setattr(processing, 'infer', broken)
    assert processing.Worker().process_once()
    job = client.get('/api/jobs').json()[0]
    assert job['status'] == 'failed'
    assert job['readings'] == []


@pytest.mark.parametrize('kind,expected_status,expected_text', [
    ('timeout', 504, '10 Sekunden'),
    ('refused', 502, 'abgelehnt'),
    ('dns', 502, 'aufgelöst'),
    ('not_found', 502, '/api/tags'),
    ('forbidden', 502, 'HTTP 403'),
    ('html', 502, 'keine gültige'),
])
def test_ollama_diagnostics(client, monkeypatch, kind, expected_status, expected_text):
    import socket
    import app.main as main
    real_client = httpx.Client
    def respond(request):
        if kind == 'timeout':
            raise httpx.ReadTimeout('test')
        if kind in ('refused', 'dns'):
            cause = ConnectionRefusedError() if kind == 'refused' else socket.gaierror()
            raise httpx.ConnectError('test') from cause
        if kind == 'not_found':
            return httpx.Response(404)
        if kind == 'forbidden':
            return httpx.Response(403)
        return httpx.Response(200, text='<html>Not Ollama</html>')
    monkeypatch.setattr(main.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    response = client.post('/api/ollama/test', json={})
    assert response.status_code == expected_status
    assert expected_text in response.json()['detail']
