"""Real Postgres locking and persistence checks; uses an isolated disposable database."""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4
import psycopg
import pytest
from psycopg.rows import dict_row
from fastapi.testclient import TestClient
from wildfirewatch.database import create_schema
from wildfirewatch.importer import parse_firms_csv, parse_calfire_json, load_records
from wildfirewatch.clustering_queue import claim_next_job, recover_expired_jobs
from wildfirewatch.worker import process_claimed_job
from wildfirewatch.main import app

@pytest.fixture(autouse=True)
def database(monkeypatch):
    url=os.environ.get('TEST_DATABASE_URL')
    if not url: pytest.skip('TEST_DATABASE_URL required for real PostGIS integration')
    assert psycopg.conninfo.conninfo_to_dict(url)['dbname'].endswith('_test'), 'disposable _test database required'
    monkeypatch.setenv('DATABASE_URL',url)
    with psycopg.connect(url,row_factory=dict_row) as db:
        create_schema(db)
        db.execute('TRUNCATE clustering_jobs, candidate_groups, clustering_runs, firms_detections, calfire_perimeters, benchmark_detections, benchmark_datasets CASCADE')
    yield url

def connect(url):return psycopg.connect(url,row_factory=dict_row)
def submit(key, distance=1000):
    with TestClient(app) as client:
        return client.post('/clustering/runs',headers={'Idempotency-Key':key},json={'method':'bounded_diameter','max_distance_m':distance,'max_time_delta_seconds':21600})

def test_import_rerun_and_completed_memberships(database):
    rows=parse_firms_csv(Path('tests/fixtures/detections.csv'))
    perimeters=parse_calfire_json(Path('tests/fixtures/perimeter.json'))
    with connect(database) as db:
        assert load_records(db,rows,perimeters).detections_inserted==3
        assert load_records(db,rows,perimeters).detections_inserted==0
    with connect(database) as db:
        geometry=db.execute('SELECT ST_SRID(geom) AS srid, ST_GeometryType(geom) AS kind, ST_IsValid(geom) AS valid FROM calfire_perimeters').fetchall()
        assert len(geometry)==1 and geometry[0]=={'srid':3857,'kind':'ST_MultiPolygon','valid':True}
    job=submit(str(uuid4())).json()
    with connect(database) as db: abandoned=claim_next_job(db,worker_id='abandoned')
    with connect(database) as db: db.execute("UPDATE clustering_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE job_id=%s",(abandoned['job_id'],))
    with connect(database) as db: claimed=claim_next_job(db,worker_id='test')
    assert claimed['attempts']==2
    assert process_claimed_job(claimed,worker_id='test')
    with TestClient(app) as client: result=client.get('/clustering/runs/'+job['job_id']).json()
    assert result['job']['status']=='succeeded'
    assert result['run']['detection_count']==3
    hashes=[h for g in result['candidate_groups'] for h in g['detection_hashes']]
    assert len(hashes)==len(set(hashes))==3
    assert set(hashes)=={r['detection_hash'] for r in rows}
    assert sum(g['detection_count'] for g in result['candidate_groups'])==3
    assert result['run']['group_count']==len(result['candidate_groups'])

def test_concurrent_matching_keys_and_conflict(database):
    key=str(uuid4())
    with ThreadPoolExecutor(2) as pool: results=list(pool.map(lambda _:submit(key),range(2)))
    assert [r.status_code for r in results]==[202,202]
    assert len({r.json()['job_id'] for r in results})==1
    assert sorted(r.json()['duplicate_submission'] for r in results)==[False,True]
    assert submit(key,2000).status_code==409
    with connect(database) as db: assert db.execute('SELECT count(*) AS n FROM clustering_jobs').fetchone()['n']==1

def test_abandoned_claim_and_retry_cap(database):
    job=submit(str(uuid4())).json()
    with connect(database) as db: first=claim_next_job(db,worker_id='stopped')
    with connect(database) as db: db.execute("UPDATE clustering_jobs SET lease_expires_at=clock_timestamp()-interval '1 second'")
    with connect(database) as db: second=claim_next_job(db,worker_id='restarted')
    assert first['job_id']==second['job_id'] and second['attempts']==2
    assert not process_claimed_job(first,worker_id='stopped')
    with connect(database) as db: db.execute("UPDATE clustering_jobs SET lease_expires_at=clock_timestamp()-interval '1 second'")
    with connect(database) as db: third=claim_next_job(db,worker_id='third')
    assert third['attempts']==3
    with connect(database) as db:
        db.execute("UPDATE clustering_jobs SET lease_expires_at=clock_timestamp()-interval '1 second'")
        assert recover_expired_jobs(db)==(0,1)
        assert claim_next_job(db,worker_id='fourth') is None
    with TestClient(app) as client: assert client.get('/clustering/runs/'+job['job_id']).json()['job']['status']=='failed'

def test_skip_locked_claims_are_distinct(database):
    submit(str(uuid4()));submit(str(uuid4()))
    with connect(database) as first,connect(database) as second:
        a=claim_next_job(first,worker_id='a')
        b=claim_next_job(second,worker_id='b')
        assert a['job_id']!=b['job_id']
