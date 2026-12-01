const NS = 'http://www.w3.org/2000/svg';
export class MapView {
    constructor(svg) {
        this.svg = svg;
        this.view = [-125, -43, 12, 12];
        this.drag = null;
        svg.addEventListener('pointerdown', e => {
            this.drag = [e.clientX, e.clientY, [...this.view]];
            svg.setPointerCapture(e.pointerId)
        });
        svg.addEventListener('pointerup', () => this.drag = null);
        svg.addEventListener('pointermove', e => {
            if (!this.drag) return;
            const [x, y, v] = this.drag;
            const box = svg.getBoundingClientRect();
            this.view = [v[0] - (e.clientX - x) * v[2] / box.width, v[1] - (e.clientY - y) * v[3] / box.height, v[2], v[3]];
            this.render()
        });
        svg.addEventListener('wheel', e => {
            e.preventDefault();
            this.zoom(e.deltaY > 0 ? 1.2 : 1 / 1.2)
        }, {
            passive: false
        });
        svg.addEventListener('keydown', e => {
            if (['+', '=', '-', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) {
                e.preventDefault();
                if (['+', '=', '-'].includes(e.key)) this.zoom(e.key === '-' ? 1.25 : .8);
                else {
                    this.view[0] += ({
                        'ArrowLeft': -.1,
                        'ArrowRight': .1
                    } [e.key] || 0) * this.view[2];
                    this.view[1] += ({
                        'ArrowUp': -.1,
                        'ArrowDown': .1
                    } [e.key] || 0) * this.view[3];
                    this.render()
                }
            }
        })
    }
    zoom(f) {
        if (this.view[2] * f < .005 || this.view[2] * f > 100) return;
        this.view = [this.view[0] + this.view[2] * (1 - f) / 2, this.view[1] + this.view[3] * (1 - f) / 2, this.view[2] * f, this.view[3] * f];
        this.render()
    }
    fit(bounds) {
        const w = Math.max(.015, bounds.east - bounds.west) * 1.3,
            h = Math.max(.015, bounds.north - bounds.south) * 1.3;
        const size = Math.max(w, h);
        this.view = [(bounds.west + bounds.east - size) / 2, -(bounds.south + bounds.north + size) / 2, size, size];
        this.render()
    }
    node(name, attrs) {
        const el = document.createElementNS(NS, name);
        for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
        return el
    }
    paths(geo, cls) {
        const polygons = geo.type === 'MultiPolygon' ? geo.coordinates : [geo.coordinates];
        for (const rings of polygons) {
            const d = rings.map(r => 'M' + r.map(([x, y]) => `${x},${-y}`).join('L') + 'Z').join('');
            this.svg.append(this.node('path', {
                d,
                class: cls,
                'fill-rule': 'evenodd'
            }))
        }
    }
    render() {
        if (!this.data) return;
        this.svg.replaceChildren();
        this.svg.setAttribute('viewBox', this.view.join(' '));
        for (const f of this.boundary.features) this.paths(f.geometry, 'boundary');
        if (this.showPerimeters)
            for (const p of this.data.perimeters) {
                const g = this.node('g', {}),
                    title = this.node('title', {});
                title.textContent = `${p.name} · ${p.year} · ${p.acres==null?'Unknown acreage':new Intl.NumberFormat('en',{maximumSignificantDigits:6}).format(p.acres)+' acres'}`;
                this.paths(p.geometry, 'perimeter');
                g.append(title);
                this.svg.lastChild?.append(title)
            }
        for (const p of this.data.detections) {
            const selected = this.selected === p.group;
            this.svg.append(this.node('circle', {
                cx: p.lon,
                cy: -p.lat,
                r: this.view[2] * (selected ? .004 : .0027),
                fill: p.group == null ? '#64748b' : this.colorful ? `hsl(${(p.group*137.508+160)%360} 55% 35%)` : selected ? '#0f766e' : '#548b87',
                opacity: this.selected != null && !selected ? .15 : .85,
                stroke: selected ? '#0f172a' : 'none',
                'stroke-width': this.view[2] * .0005
            }))
        }
    }
}
