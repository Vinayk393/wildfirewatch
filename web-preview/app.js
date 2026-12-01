import {
    MapView
} from './map.js';
const $ = id => document.getElementById(id),
    map = new MapView($('map'));
let catalog, bundles = [],
    dataset, run;
const names = {
    connected_components: 'Connected components',
    bounded_diameter: 'Bounded diameter'
};
const fmt = (n, d = 1) => Number(n).toLocaleString('en', {
    maximumFractionDigits: d
});
async function json(file) {
    const r = await fetch(new URL(file, import.meta.url));
    if (!r.ok) throw Error('Saved data unavailable');
    return r.json()
}

function select(id) {
    map.selected = id;
    $('fit').disabled = id == null;
    for (const button of $('groups').children) button.setAttribute('aria-pressed', String(Number(button.dataset.id) === id));
    const g = run.groups.find(g => g.id === id);
    $('details').textContent = g ? `Group ${g.id} · ${g.detection_count} detections. ${new Date(g.start_time).toISOString()} to ${new Date(g.end_time).toISOString()} (${fmt(g.time_span_seconds/3600,2)} h). Bounds W/S/E/N: ${['west','south','east','north'].map(k=>fmt(g.bounds[k],4)).join(', ')}. Diameter ${fmt(g.diameter_m)} m.` : 'Select a group to inspect its bounds and acquisition time span.';
    map.render()
}

function display() {
    run = bundles.find(b => b.run.method === $('method').value);
    map.data = run;
    map.showPerimeters = $('perimeters').checked;
    map.colorful = $('colors').checked;
    const r = run.run;
    $('summary').replaceChildren();
    for (const [label, value] of [
            ['Detections', r.detection_count],
            ['Candidate groups', r.group_count],
            ['Singletons', r.singleton_count],
            ['Distance', '1,000 m'],
            ['Time limit', '6 h']
        ]) {
        const d = document.createElement('div');
        d.className = 'stat';
        const s = document.createElement('span');
        s.textContent = label;
        const b = document.createElement('strong');
        b.textContent = value;
        d.append(s, b);
        $('summary').append(d)
    }
    $('groups').replaceChildren();
    for (const g of [...run.groups].sort((a, b) => b.detection_count - a.detection_count || a.id - b.id)) {
        const b = document.createElement('button');
        b.dataset.id = g.id;
        b.textContent = `Group ${g.id} · ${g.detection_count} detections`;
        b.onclick = () => select(g.id);
        $('groups').append(b)
    }
    select(null);
    map.fit(dataset.id === 'hughes' ? {
        west: -118.75,
        south: 34.35,
        east: -118.4,
        north: 34.7
    } : {
        west: -125,
        south: 32,
        east: -114,
        north: 42
    });
    $('status').textContent = `${dataset.label} · ${r.first_acquired_at} – ${r.last_acquired_at} · ${r.algorithm_version} · saved run ${r.run_id}`
}
async function load() {
    try {
        $('status').textContent = 'Loading saved runs…';
        $('method').disabled = true;
        dataset = catalog.datasets.find(d => d.id === $('dataset').value);
        bundles = await Promise.all(dataset.runs.map(r => json(r.file)));
        $('comparison').replaceChildren();
        for (const b of bundles) {
            const r = b.run,
                tr = document.createElement('tr');
            for (const v of [names[r.method], r.group_count, r.singleton_count, fmt(r.largest_group_share * 100, 2) + '%', fmt(r.max_group_diameter_m) + ' m', fmt(r.max_group_time_span_seconds / 3600, 2) + ' h']) {
                const td = document.createElement('td');
                td.textContent = v;
                tr.append(td)
            }
            $('comparison').append(tr)
        }
        display();
        $('method').disabled = false
    } catch (e) {
        $('status').textContent = 'Could not load saved data. Reload to retry; the API and database are not required.';
        map.data = null;
        map.svg.replaceChildren();
        $('groups').replaceChildren();
        $('summary').replaceChildren();
        $('details').textContent = 'Group details unavailable.';
        $('fit').disabled = true
    }
}
$('dataset').onchange = load;
$('method').onchange = display;
$('colors').onchange = () => {
    map.colorful = $('colors').checked;
    map.render()
};
$('perimeters').onchange = () => {
    map.showPerimeters = $('perimeters').checked;
    map.render()
};
$('reset').onclick = () => {
    map.fit({
        west: -125,
        south: 32,
        east: -114,
        north: 42
    })
};
$('fit').onclick = () => map.fit(run.groups.find(g => g.id === map.selected).bounds);
$('zoom-in').onclick = () => map.zoom(.7);
$('zoom-out').onclick = () => map.zoom(1 / .7);
try {
    [catalog, map.boundary] = await Promise.all([json('catalog.json'), json('assets/california.geojson')]);
    for (const d of catalog.datasets) $('dataset').add(new Option(d.label, d.id));
    for (const m of Object.keys(names)) $('method').add(new Option(names[m], m));
    await load()
} catch (e) {
    $('status').textContent = 'Could not load the saved-run catalog or California boundary. Reload to retry.';
    $('dataset').disabled = true;
    $('method').disabled = true
}
