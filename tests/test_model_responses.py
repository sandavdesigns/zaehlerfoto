import json
import httpx
import pytest
from app import processing, db
from app.models import Settings
from test_app import client, photo, upload


def mock_model(monkeypatch, responses):
    calls = []
    real_client = httpx.Client
    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'message': {'content': responses[min(len(calls)-1, len(responses)-1)]}})
    monkeypatch.setattr(processing.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    return calls


def test_empty_response_retries_with_json_and_recovers(monkeypatch, tmp_path):
    path = tmp_path / 'photo.jpg'
    path.write_bytes(photo())
    valid = json.dumps({'document_type': 'meter_photo', 'meters': [{'meter_number': '001', 'readings': [{'value': '12', 'unit': 'kWh'}]}]})
    calls = mock_model(monkeypatch, ['{}', valid])
    result, raw = processing.infer(path, Settings())
    assert result.meters[0].readings[0].value == '12'
    assert len(calls) == 2
    assert set(calls[0]['format']['required']) == set(calls[0]['format']['properties'])
    assert calls[1]['format'] == 'json'
    assert calls[1]['messages'][0]['images'] == calls[0]['messages'][0]['images']


@pytest.mark.parametrize('raw', ['{}', '{"document_type":"unknown","meters":[]}', 'not json', '{"notes":"test"}'])
def test_empty_or_invalid_result_fails_with_downloadable_response(client, monkeypatch, raw):
    job_id = upload(client)
    calls = mock_model(monkeypatch, [raw])
    processing.Worker().process_once()
    job = client.get('/api/jobs').json()[0]
    assert job['status'] == 'failed'
    assert 'zwei Versuchen' in job['error']
    assert len(calls) == 2
    assert client.get(f'/api/jobs/{job_id}/model-response').text == raw
    assert 'raw_response' not in job
    assert client.get('/api/jobs/missing/model-response').status_code == 404
