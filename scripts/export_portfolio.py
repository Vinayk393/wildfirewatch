"""Create real saved runs and curated comparison bundles from imported observations."""
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from itertools import combinations
import psycopg
from psycopg.rows import dict_row
from shapely.geometry import shape, mapping
from wildfirewatch.clustering import haversine_meters
from wildfirewatch.clustering_runs import run_clustering
from scripts.export_static_demo import read_pages

ROOT = Path(__file__).resolve().parents[1]

def export():
    points = read_pages('http://127.0.0.1:8000', '/detections')
    perimeters = read_pages('http://127.0.0.1:8000', '/perimeters')
    manifest = {'schema_version': 2, 'datasets': []}
    with psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row) as db:
        for name in ('hughes', 'mixed'):
            rows = db.execute('SELECT detection_hash, acquired_at, latitude, longitude, source_file FROM firms_detections ORDER BY acquired_at, detection_hash').fetchall()
            if name == 'hughes':
                rows = [r for r in rows if 'hughes' in r['source_file'].lower()]
            assert len(rows) == (370 if name == 'hughes' else 452)
            dataset = {'id': name, 'label': 'HUGHES · January 22–26, 2025' if name == 'hughes' else 'Mixed historical + recent sample', 'runs': []}
            for method in ('connected_components', 'bounded_diameter'):
                run = run_clustering(db, method=method, max_distance_m=1000, max_time_delta_seconds=21600, detection_rows=rows)
                groups = run.pop('candidate_groups')
                byhash = {r['detection_hash']: r for r in rows}
                memberships = {}
                for index, g in enumerate(groups, 1):
                    members = [byhash[h] for h in g.pop('detection_hashes')]
                    g['id'] = index
                    g['time_span_seconds'] = (g['end_time']-g['start_time']).total_seconds()
                    g['diameter_m'] = max((haversine_meters(a['latitude'], a['longitude'], b['latitude'], b['longitude']) for a,b in combinations(members,2)), default=0)
                    memberships.update({r['detection_hash']: index for r in members})
                run.update(largest_group_share=max(g['detection_count'] for g in groups)/len(rows), max_group_diameter_m=max(g['diameter_m'] for g in groups), max_group_time_span_seconds=max(g['time_span_seconds'] for g in groups), first_acquired_at=min(r['acquired_at'] for r in rows), last_acquired_at=max(r['acquired_at'] for r in rows))
                outlines=[]
                for p in perimeters:
                    if name=='hughes' and p['fire_name']!='HUGHES': continue
                    geom=shape(p['geometry']).simplify(.0005,preserve_topology=True)
                    outlines.append({'name':p['fire_name'] or 'Unnamed perimeter','year':p['fire_year'],'acres':p['gis_acres'],'geometry':mapping(geom)})
                bundle={'schema_version':2,'run':run,'groups':groups,'detections':[{'lon':round(float(r['longitude']),4),'lat':round(float(r['latitude']),4),'group':memberships[r['detection_hash']]} for r in rows],'perimeters':outlines,'provenance':{'selection':'Imported source_file containing hughes for HUGHES; all imported observations for mixed. Source CSV manifests in DATA_SOURCES.md.','exported_at_utc':datetime.now(timezone.utc),'coordinate_decimals':4,'perimeter_simplification_degrees':.0005}}
                filename=f'{name}-{method}.json'
                payload=json.dumps(bundle,default=str,separators=(',',':')).encode()
                (ROOT/'web-preview'/filename).write_bytes(payload)
                dataset['runs'].append({'method':method,'file':filename,'sha256':hashlib.sha256(payload).hexdigest(),'run_id':str(run['run_id']),'summary':run})
            manifest['datasets'].append(dataset)
    (ROOT/'web-preview'/'catalog.json').write_text(json.dumps(manifest,default=str,indent=2)+'\n')
    print([(d['id'],[(r['method'],r['summary']['detection_count'],r['summary']['group_count']) for r in d['runs']]) for d in manifest['datasets']])
if __name__=='__main__': export()
