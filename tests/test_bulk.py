import csv
import io
import pytest
from app import db
from test_app import client, photo, upload, correction, mark_review


def seed(client):
    jobs = {}
    for i, status in enumerate(('queued', 'processing', 'review', 'confirmed', 'failed')):
        job_id = upload(client, filename=f'{status}.jpg', content=photo(color=(i*35, 0, 0)))
        with db.connect() as connection:
            connection.execute('UPDATE jobs SET status=?,warnings_acknowledged=1 WHERE id=?', (status, job_id))
        jobs[status] = job_id
    return jobs


@pytest.mark.parametrize('action,eligible', [('retry', {'review', 'failed'}), ('now', {'queued'}), ('night', {'queued'}), ('unconfirm', {'confirmed'}), ('delete', {'queued','review','confirmed','failed'})])
def test_bulk_mixed_states_and_duplicates(client, action, eligible):
    jobs = seed(client)
    ids = list(jobs.values()) + [jobs['queued'], 'missing']
    response = client.post('/api/jobs/bulk', json={'ids': ids, 'action': action})
    assert response.status_code == 200
    result = response.json()
    assert set(result['processed']) == {jobs[s] for s in eligible}
    assert len(result['processed']) == len(eligible)
    assert len(result['skipped']) == 6 - len(eligible)
    current = {j['id']: j for j in client.get('/api/jobs').json()}
    assert current[jobs['processing']]['status'] == 'processing'
    for status in eligible:
        job_id = jobs[status]
        if action == 'delete':
            assert job_id not in current
            assert not (db.data_dir()/'photos'/f'{job_id}.original').exists()
        elif action == 'retry':
            assert current[job_id]['status'] == 'queued'
            assert not current[job_id]['warnings_acknowledged']
        elif action == 'unconfirm':
            assert current[job_id]['status'] == 'review'
            assert not current[job_id]['warnings_acknowledged']
        else:
            assert current[job_id]['mode'] == action


@pytest.mark.parametrize('body', [{'ids': [], 'action':'delete'}, {'ids':['x']*1001,'action':'delete'}, {'ids':['x'],'action':'confirm'}])
def test_bulk_rejects_invalid_selection(client, body):
    assert client.post('/api/jobs/bulk', json=body).status_code == 422


def test_selected_export_scope_and_multimeter_rows(client):
    a = upload(client, filename='selected.jpg')
    b = upload(client, filename='unselected.jpg', content=photo(color='red'))
    mark_review(a)
    payload = {'document_type':'reading_form','meters':[
        {'meter_type':'electricity','meter_number':'0001','readings':[{'register':'HT','value':'12','unit':'kWh'},{'register':'NT','value':'34','unit':'kWh'}]},
        {'meter_type':'gas','meter_number':'0002','readings':[{'value':'56.789','unit':'m³'}]}], 'confirmed': True}
    assert client.put(f'/api/jobs/{a}', json=payload).status_code == 200
    response = client.post('/api/export.csv', json={'ids':[a,a], 'confirmed_only':False})
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text.lstrip('\ufeff')), delimiter=';'))
    assert len(rows) == 3
    assert {r['Foto-ID'] for r in rows} == {a}
    assert rows[-1]['Zählerstand'] == '56,789'
    only_confirmed = client.post('/api/export.csv', json={'ids':[a,b], 'confirmed_only':True})
    assert len(list(csv.DictReader(io.StringIO(only_confirmed.text.lstrip('\ufeff')),delimiter=';'))) == 3
    assert client.post('/api/export.csv', json={'ids':['missing']}).status_code == 409
    assert client.post('/api/export.csv', json={'ids':[]}).status_code == 422
