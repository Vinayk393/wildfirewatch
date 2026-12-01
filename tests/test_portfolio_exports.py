"""Integrity checks on the curated, tracked saved-run evidence."""
import hashlib
import json
from pathlib import Path
from shapely.geometry import shape
ROOT=Path(__file__).resolve().parents[1]/'web-preview'
def test_saved_run_catalog_and_memberships():
    catalog=json.loads((ROOT/'catalog.json').read_text())
    for dataset in catalog['datasets']:
        counts=[]
        for item in dataset['runs']:
            payload=(ROOT/item['file']).read_bytes()
            assert hashlib.sha256(payload).hexdigest()==item['sha256']
            bundle=json.loads(payload); run=bundle['run']
            assert run['detection_count']==len(bundle['detections'])
            assert run['group_count']==len(bundle['groups'])
            assert sum(g['detection_count'] for g in bundle['groups'])==len(bundle['detections'])
            for g in bundle['groups']:
                assert sum(p['group']==g['id'] for p in bundle['detections'])==g['detection_count']
                if run['method']=='bounded_diameter':
                    assert g['diameter_m']<=run['max_distance_m']
                    assert g['time_span_seconds']<=run['max_time_delta_seconds']
            assert all(shape(p['geometry']).is_valid for p in bundle['perimeters'])
            counts.append(run['detection_count'])
        assert len(set(counts))==1
        assert counts[0]==(370 if dataset['id']=='hughes' else 452)

def test_tiny_perimeter_not_rounded_to_zero():
    bundle=json.loads((ROOT/'mixed-connected_components.json').read_text())
    assert any(0<p['acres']<.05 for p in bundle['perimeters'])
    assert shape(json.loads((ROOT/'assets/california.geojson').read_text())['features'][0]['geometry']).is_valid
