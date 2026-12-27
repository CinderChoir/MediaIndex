/* The Stats page: fetches one tab's figures and draws them.
 *
 * Everything is built with el(), which sets text through textContent, so
 * tags, file names and user names need no escaping. Charts are plain SVG
 * and HTML; each one has its numbers beside it or in a table below it.
 */
(function () {
    const root = document.getElementById('stats');
    const page = document.body.dataset;
    const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
    const SVG = 'http://www.w3.org/2000/svg';

    // Fixed per type and per direction, so a colour always means the same.
    const TYPE_SERIES = [
        { key: 'image', label: 'Images', color: 'var(--s1)' },
        { key: 'video', label: 'Videos', color: 'var(--s2)' },
        { key: 'gif', label: 'GIFs', color: 'var(--s3)' },
    ];
    const DATA_SERIES = [
        { key: 'sent', label: 'Downloaded', color: 'var(--s1)' },
        { key: 'received', label: 'Uploaded', color: 'var(--s2)' },
    ];
    const KINDS = {
        media: 'Photos and videos', thumb: 'Thumbnails', upload: 'Uploads',
        page: 'Pages', static: 'Styles, scripts, icons', webdav: 'WebDAV',
        other: 'Actions and API calls',
    };
    const DEVICES = {
        desktop: 'Computers', mobile: 'Phones and tablets',
        tool: 'Bots, WebDAV and scripts',
    };
    const STATUSES = {
        2: 'Answered', 3: 'Redirected or unchanged',
        4: 'Refused or not found', 5: 'Server error',
    };
    const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    const HEAT = ['#1a2030', '#332d66', '#4b3fa0', '#6655d8', '#8d7fff', '#bdb4ff'];

    /* ── Formatting ───────────────────────────────────────────────────── */
    const num = n => Number(n).toLocaleString('en');
    const count = (n, word) => num(n) + ' ' + word + (n === 1 ? '' : 's');
    const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

    function unitOf(n) {
        let i = 0;
        while (n >= 1024 && i < UNITS.length - 1) { n /= 1024; i++; }
        return i;
    }
    function bytes(n) {
        const i = unitOf(n);
        return (i ? (n / 1024 ** i).toFixed(1) : Math.round(n)) + ' ' + UNITS[i];
    }
    // Dates arrive as local times without a zone; read as UTC and shown as
    // UTC they stay what they are.
    function date(iso, options) {
        const full = iso.length === 7 ? iso + '-01' : iso;
        return new Date(full.length === 10 ? full : full + 'Z')
            .toLocaleString('en-GB', { timeZone: 'UTC', ...options });
    }
    const DAY = { day: 'numeric', month: 'short', year: 'numeric' };
    const COLUMN_LABELS = {
        hour: [{ hour: '2-digit', minute: '2-digit' },
               { weekday: 'short', hour: '2-digit', minute: '2-digit' }],
        day: [{ day: 'numeric', month: 'short' }, { weekday: 'short', ...DAY }],
        month: [{ month: 'short', year: '2-digit' }, { month: 'long', year: 'numeric' }],
    };

    /* ── DOM ──────────────────────────────────────────────────────────── */
    function el(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const k in attrs || {}) {
            if (attrs[k] === undefined || attrs[k] === false) continue;
            if (k === 'style') node.style.cssText = attrs[k];
            else node.setAttribute(k, attrs[k]);
        }
        node.append(...children.flat(Infinity).filter(c => c !== null && c !== undefined));
        return node;
    }
    function svg(tag, attrs, text) {
        const node = document.createElementNS(SVG, tag);
        for (const k in attrs || {}) node.setAttribute(k, attrs[k]);
        if (text !== undefined) node.textContent = text;
        return node;
    }

    /* ── Tooltip ──────────────────────────────────────────────────────── */
    const tip = el('div', { class: 'stats-tip', role: 'status', hidden: '' });
    document.body.append(tip);

    function showTip(x, y, title, rows) {
        tip.replaceChildren(el('div', {}, title), ...rows.map(r => el('div', {},
            r.color ? el('i', { style: 'background:' + r.color }) : null,
            el('strong', {}, r.value), r.label ? ' ' + r.label : '')));
        tip.hidden = false;
        const box = tip.getBoundingClientRect();
        const left = x + 14 + box.width > innerWidth ? x - 14 - box.width : x + 14;
        tip.style.left = Math.max(6, left) + 'px';
        tip.style.top = Math.max(6, Math.min(y - box.height - 10,
                                             innerHeight - box.height - 6)) + 'px';
    }
    function hideTip() { tip.hidden = true; }
    window.addEventListener('scroll', hideTip, { passive: true });

    /* ── Pieces ───────────────────────────────────────────────────────── */
    function tiles(list) {
        return el('div', { class: 'stats-tiles' }, list.map(([value, label]) =>
            el('div', { class: 'stat-card' },
                el('div', { class: 'stat-num' }, value),
                el('div', { class: 'stat-label' }, label))));
    }
    function card(title, sub, wide, ...content) {
        return el('section', { class: 'stats-card' + (wide ? ' is-wide' : '') },
            el('h2', {}, title), el('p', { class: 'stats-sub' }, sub || ''), content);
    }
    function grid(...cards) { return el('div', { class: 'stats-grid' }, cards); }

    function legend(series) {
        return el('div', { class: 'stats-legend' }, series.map(s => el('span', {},
            el('span', { class: 'stats-key', style: 'background:' + s.color }), s.label)));
    }
    function tableView(head, rows) {
        return el('details', { class: 'stats-table' }, el('summary', {}, 'Show as table'),
            el('div', {}, el('table', {},
                el('thead', {}, el('tr', {}, head.map(h => el('th', { scope: 'col' }, h)))),
                el('tbody', {}, rows.map(r => el('tr', {}, r.map(c => el('td', {}, c))))))));
    }
    function facts(rows) {
        return el('dl', { class: 'stats-facts' }, rows.map(([k, v]) =>
            el('div', {}, el('dt', {}, k), el('dd', {}, v))));
    }

    /* A bar per row with its numbers beside it. `rows` are {name, bar, cells}
     * and optionally href, with `blank` to open it in a new tab. */
    function bars(head, rows) {
        if (!rows.length) return el('p', { class: 'stats-note' }, 'Nothing yet.');
        const max = Math.max(...rows.map(r => r.bar), 1);
        return el('table', { class: 'stats-bars' + (head.length > 3 ? ' is-dense' : '') },
            el('thead', {}, el('tr', {}, el('th', { scope: 'col' }, head[0]),
                el('td', { class: 'bar' }),
                head.slice(1).map(h => el('th', { scope: 'col' }, h)))),
            el('tbody', {}, rows.map(r => el('tr', {},
                el('td', { title: r.name },
                    r.href ? el('a', { href: r.href, target: r.blank ? '_blank' : undefined,
                                       rel: r.blank ? 'noopener' : undefined }, r.name)
                           : el('span', {}, r.name)),
                el('td', { class: 'bar', 'aria-hidden': 'true' }, r.bar
                    ? el('span', { class: 'stats-bar', style: 'width:' + r.bar / max * 100 + '%' })
                    : null),
                r.cells.map((c, i) => el('td', { class: 'num' + (i ? '' : ' is-main') }, c))))));
    }

    function split(label, parts, format) {
        const total = parts.reduce((sum, p) => sum + p.value, 0);
        const shown = parts.filter(p => p.value > 0);
        return [el('div', { class: 'stats-split-label' }, label),
            el('div', { class: 'stats-split', role: 'img',
                        'aria-label': shown.map(p => p.label + ' ' + format(p.value)).join(', ') },
                shown.map(p => {
                    const part = el('span', { style: 'flex:' + p.value / total + ' 1 0;background:' + p.color });
                    part.addEventListener('pointermove', ev => showTip(ev.clientX, ev.clientY, p.label,
                        [{ value: format(p.value), label: '(' + (p.value / total * 100).toFixed(1) + '%)' }]));
                    part.addEventListener('pointerleave', hideTip);
                    return part;
                }))];
    }

    /* ── Axis ─────────────────────────────────────────────────────────── */
    function ticks(max, isBytes) {
        const unit = isBytes ? 1024 ** unitOf(max) : 1;
        const top = max / unit || 1;
        const power = 10 ** Math.floor(Math.log10(top / 4));
        let step = [1, 2, 2.5, 5, 10].map(m => m * power).find(s => s >= top / 4);
        if (!isBytes) step = Math.max(1, Math.ceil(step));
        const list = [];
        for (let i = 0; ; i++) {
            list.push(+(i * step).toFixed(6) * unit);
            if (i * step >= top) break;
        }
        const suffix = isBytes ? ' ' + UNITS[unitOf(max)] : '';
        return { list, label: v => v === 0 ? '0' : num(+(v / unit).toFixed(3)) + suffix };
    }

    /* A chart over time. `data` is one object per point, `series` the keys
     * to draw: stacked columns, or with `line` one line over a light fill.
     * `labels` gives each point's short (axis) and long (tooltip) name. */
    function plot({ name, data, series, labels, format, isBytes, line }) {
        const HEIGHT = 210, TOP = 10, BOTTOM = 24;
        const box = el('div', { class: 'stats-plot' });
        const totals = data.map(d => series.reduce((sum, s) => sum + d[s.key], 0));
        const max = Math.max(...totals, 0);
        const axis = ticks(max, isBytes);
        const top = axis.list[axis.list.length - 1];
        const names = axis.list.map(axis.label);
        const left = Math.max(...names.map(n => n.length)) * 6.3 + 10;
        let active = -1, mark = null, width = 0;

        const y = v => TOP + (HEIGHT - TOP - BOTTOM) * (1 - v / top);
        const slot = () => (width - left) / data.length;
        const centre = i => line && data.length > 1
            ? left + 5 + (width - left - 10) * i / (data.length - 1)
            : left + slot() * (i + .5);

        const chart = svg('svg', { height: HEIGHT, tabindex: 0, role: 'img',
            'aria-label': name + '. Left and right arrow keys read the values.' });
        box.append(chart);

        function column(x, w, y0, y1, round, color) {
            const r = round ? Math.min(4, w / 2, y0 - y1) : 0;
            return svg('path', { style: 'fill:' + color, d:
                `M${x},${y0}V${y1 + r}q0,${-r} ${r},${-r}H${x + w - r}q${r},0 ${r},${r}V${y0}Z` });
        }

        function draw() {
            width = box.clientWidth;
            if (!width) return;
            chart.setAttribute('viewBox', `0 0 ${width} ${HEIGHT}`);
            chart.replaceChildren();
            axis.list.forEach((v, i) => {
                const at = Math.round(y(v)) + .5;
                chart.append(svg('line', { class: i ? 'grid' : 'axis', x1: left, x2: width, y1: at, y2: at }),
                    svg('text', { x: left - 7, y: at + 3.5, 'text-anchor': 'end' }, names[i]));
            });
            mark = svg('g');
            chart.append(mark);
            const every = Math.ceil(data.length / Math.max(1, Math.floor((width - left) / 62)));
            data.forEach((d, i) => {
                // Counted from the newest, whose label matters most.
                if ((data.length - 1 - i) % every) return;
                const x = Math.min(Math.max(centre(i), left + 14), width - 20);
                chart.append(svg('text', { x, y: HEIGHT - 6, 'text-anchor': 'middle' }, labels[i][0]));
            });
            if (line) {
                const points = data.map((d, i) => `${centre(i)},${y(totals[i])}`).join('L');
                chart.append(
                    svg('path', { d: `M${points}L${centre(data.length - 1)},${y(0)}L${centre(0)},${y(0)}Z`,
                                  style: `fill:${series[0].color};opacity:.1` }),
                    svg('path', { d: 'M' + points, style: `fill:none;stroke:${series[0].color};` +
                                  'stroke-width:2;stroke-linejoin:round;stroke-linecap:round' }));
                dot(chart, data.length - 1);
            } else {
                const w = Math.max(1, Math.min(24, slot() - 2));
                data.forEach((d, i) => {
                    const parts = series.filter(s => d[s.key] > 0);
                    let sum = 0;
                    parts.forEach((s, n) => {
                        const y0 = y(sum) - (n && y(sum) - y(sum + d[s.key]) > 3 ? 2 : 0);
                        sum += d[s.key];
                        // A value too small to see still shows as a line.
                        const y1 = Math.min(y(sum), y0 - 1);
                        chart.append(column(centre(i) - w / 2, w, y0, y1, n === parts.length - 1, s.color));
                    });
                });
            }
            if (active >= 0) highlight(active);
        }

        function dot(parent, i) {
            parent.append(svg('circle', { cx: centre(i), cy: y(totals[i]), r: 5,
                style: `fill:${series[0].color};stroke:var(--surface);stroke-width:2` }));
        }

        function highlight(i) {
            active = i;
            mark.replaceChildren();
            if (i < 0) return;
            if (line) {
                mark.append(svg('line', { class: 'cross', x1: centre(i), x2: centre(i), y1: TOP, y2: y(0) }));
                dot(mark, i);
            } else {
                mark.append(svg('rect', { class: 'band', x: left + slot() * i, width: slot(), y: TOP, height: y(0) - TOP }));
            }
        }

        function read(i, clientY) {
            highlight(i);
            const area = chart.getBoundingClientRect();
            const rows = series.map(s => ({ color: s.color, value: format(data[i][s.key]), label: s.label }));
            if (series.length > 1) rows.push({ value: format(totals[i]), label: 'in total' });
            showTip(area.left + centre(i), clientY ?? area.top + 40, labels[i][1], rows);
        }

        chart.addEventListener('pointermove', ev => {
            const x = ev.clientX - chart.getBoundingClientRect().left;
            const i = line && data.length > 1
                ? Math.round((x - left - 5) / (width - left - 10) * (data.length - 1))
                : Math.floor((x - left) / slot());
            read(Math.max(0, Math.min(data.length - 1, i)), ev.clientY);
        });
        const leave = () => { highlight(-1); hideTip(); };
        chart.addEventListener('pointerleave', leave);
        chart.addEventListener('blur', leave);
        chart.addEventListener('keydown', ev => {
            const step = { ArrowLeft: -1, ArrowRight: 1 }[ev.key];
            if (!step) return;
            ev.preventDefault();
            const from = active < 0 ? (step > 0 ? -1 : data.length) : active;
            read(Math.max(0, Math.min(data.length - 1, from + step)));
        });
        new ResizeObserver(() => { if (box.clientWidth !== width) draw(); }).observe(box);

        const head = ['', ...series.map(s => s.label)];
        return [series.length > 1 ? legend(series) : null, box,
            tableView(head, data.map((d, i) => [labels[i][1], ...series.map(s => format(d[s.key]))]).reverse())];
    }

    /* 168 values, Monday 0:00 first. */
    function heatmap(name, values, word) {
        const max = Math.max(...values);
        const step = v => v ? 1 + Math.min(4, Math.floor((v - 1) / max * 5)) : 0;
        const hours = h => String(h).padStart(2, '0') + ':00–' + String(h + 1).padStart(2, '0') + ':00';
        const box = el('div', { class: 'stats-heat', tabindex: '0', role: 'img',
            'aria-label': name + '. Arrow keys read the values.' });
        const cells = values.map(v => el('span', { class: 'cell', style: 'background:' + HEAT[step(v)] }));
        WEEKDAYS.forEach((day, d) => {
            box.append(el('span', { class: 'day' }, day), ...cells.slice(d * 24, d * 24 + 24));
        });
        box.append(el('span'), ...[0, 6, 12, 18].map(h => el('span', { class: 'hour' }, h + ':00')));
        let active = -1;
        function read(i, x, y) {
            if (active >= 0) cells[active].classList.remove('is-on');
            active = i;
            if (i < 0) return hideTip();
            cells[i].classList.add('is-on');
            const at = cells[i].getBoundingClientRect();
            showTip(x ?? at.right, y ?? at.top, WEEKDAYS[Math.floor(i / 24)] + ' ' + hours(i % 24),
                [{ value: count(values[i], word) }]);
        }
        box.addEventListener('pointermove', ev => read(cells.indexOf(ev.target), ev.clientX, ev.clientY));
        box.addEventListener('pointerleave', () => read(-1));
        box.addEventListener('blur', () => read(-1));
        box.addEventListener('keydown', ev => {
            const move = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -24, ArrowDown: 24 }[ev.key];
            if (!move) return;
            ev.preventDefault();
            const next = active < 0 ? 0 : active + move;
            if (next >= 0 && next < 168) read(next);
        });
        return [box, tableView(['', ...WEEKDAYS], Array.from({ length: 24 }, (_, h) =>
            [hours(h), ...WEEKDAYS.map((_, d) => num(values[d * 24 + h]))]))];
    }

    /* ── Library ──────────────────────────────────────────────────────── */
    function drawLibrary(d) {
        const t = d.totals, r = d.records;
        if (!t.items) {
            return [el('p', { class: 'stats-note' }, 'No items yet. Upload something and come back.'),
                    d.server ? serverCards(d.server) : null];
        }
        const labels = d.months.map(m => [date(m.month, COLUMN_LABELS.month[0]),
                                          date(m.month, COLUMN_LABELS.month[1])]);
        let items = 0, size = 0;
        const growth = d.months.map(m => ({ items: items += m.image + m.video + m.gif,
                                            bytes: size += m.bytes }));
        const typeOf = Object.fromEntries(d.types.map(x => [x.name, x]));
        const part = key => TYPE_SERIES.map(s => ({ ...s, value: typeOf[s.key][key] }));
        const simple = rows => rows.map(x => ({ name: x.name, bar: x.count, cells: [num(x.count)] }));
        const sized = rows => rows.map(x => ({ name: x.name, bar: x.count,
                                               cells: [num(x.count), bytes(x.bytes)] }));
        const share = n => (n / t.items * 100).toFixed(0) + '%';

        return [
            tiles([
                [num(t.items), 'Items'],
                [bytes(t.bytes), 'Storage'],
                [num(typeOf.image.count), 'Images'],
                [num(typeOf.video.count), 'Videos'],
                [num(typeOf.gif.count), 'GIFs'],
                [num(t.private), 'Your private items'],
                [num(t.tags), 'Different tags'],
                [t.tags_per_item.toFixed(1), 'Tags per item'],
                [num(t.untagged), 'Without a tag (' + share(t.untagged) + ')'],
                [num(t.last_7_days), 'Added in 7 days'],
                [num(t.last_30_days), 'Added in 30 days'],
                [bytes(r.average_bytes), 'Average file'],
            ]),
            grid(
                card('Added per month', 'By upload date', true, plot({
                    name: 'Items added per month', data: d.months, series: TYPE_SERIES, labels, format: num })),
                card('Items over time', 'Items that exist today, by upload date', false, plot({
                    name: 'Items over time', data: growth, labels, format: num, line: true,
                    series: [{ key: 'items', label: 'items', color: 'var(--s1)' }] })),
                card('Storage over time', 'Files that exist today, by upload date', false, plot({
                    name: 'Storage over time', data: growth, labels, format: bytes, isBytes: true, line: true,
                    series: [{ key: 'bytes', label: 'stored', color: 'var(--s1)' }] })),
                card('Types', 'Share of the items and of the storage', false,
                    legend(TYPE_SERIES), split('Items', part('count'), num), split('Storage', part('bytes'), bytes),
                    tableView(['', 'Items', 'Storage'], TYPE_SERIES.map(s =>
                        [s.label, num(typeOf[s.key].count), bytes(typeOf[s.key].bytes)]))),
                card('Uploaders', '', false, bars(['User', 'Items', 'Storage'], sized(d.uploaders))),
                card('When uploads happen', 'Items by weekday and hour, in your time zone', true,
                    heatmap('Uploads by weekday and hour', d.weekhours, 'item')),
                card('Top tags', 'Without the automatic user and type tags', false, bars(['Tag', 'Items'],
                    d.top_tags.map(x => ({ name: x.name, bar: x.count, cells: [num(x.count)],
                        href: page.indexUrl + '?search=' + encodeURIComponent(x.name) })))),
                card('Largest files', '', false, bars(['File', 'Size'], d.largest.map(x =>
                    ({ name: x.name, href: x.url, blank: true, bar: x.bytes, cells: [bytes(x.bytes)] })))),
                card('File formats', '', false, bars(['Format', 'Items', 'Storage'], sized(d.formats))),
                card('File sizes', '', false, bars(['Size', 'Items'], simple(d.sizes))),
                d.measured ? card('Resolution', 'Shorter side. Known for ' + num(d.measured) + ' of ' + num(t.items) +
                    ' items, measured by the duplicate scan', false,
                    bars(['Resolution', 'Items'], simple(d.resolutions))) : null,
                d.measured ? card('Shape', 'Known for ' + num(d.measured) + ' of ' + num(t.items) + ' items', false,
                    bars(['Shape', 'Items'], simple(d.shapes))) : null,
                card('Records', '', true, facts([
                    ['First upload', date(r.first_day, DAY)],
                    ['Busiest day', date(r.busiest_day, DAY) + ' (' + count(r.busiest_count, 'item') + ')'],
                    ['Days with uploads', num(r.active_days)],
                    ['Most upload days in a row', num(r.longest_streak)],
                    ['Median file size', bytes(r.median_bytes)],
                ]))),
            d.server ? serverCards(d.server) : null,
        ];
    }

    function serverCards(s) {
        const used = s.disk_used / s.disk_total * 100;
        return grid(
            card('Disk', 'Only admins see this. The disk holding the media files, everything on it included', false,
                el('div', { class: 'stats-split-label' }, bytes(s.disk_used) + ' of ' + bytes(s.disk_total) +
                    ' used (' + used.toFixed(0) + '%)'),
                el('div', { class: 'stats-meter', 'aria-hidden': 'true' }, el('span', { style: 'width:' + used + '%' })),
                facts([['Free', bytes(s.disk_free)], ['Media files', bytes(s.media_bytes)],
                       ['Thumbnails', bytes(s.thumb_bytes) + ' (' + count(s.thumbs, 'file') + ')'],
                       ['Database', bytes(s.database_bytes)]])),
            card('Whole index', 'Only admins see this. Counts everyone’s private items too', false, facts([
                ['Users', num(s.users)], ['Items', num(s.items)],
                ['Waiting in WebDAV inboxes', num(s.inbox)],
                ['Duplicates in quarantine', num(s.quarantined)],
                ['Banned IP addresses', num(s.banned)]])));
    }

    /* ── Traffic ──────────────────────────────────────────────────────── */
    function drawTraffic(d) {
        const t = d.totals;
        const started = new Date(d.started);
        document.getElementById('statsSince').textContent = 'Counting since ' +
            started.toLocaleString('en-GB', { ...DAY, hour: '2-digit', minute: '2-digit' });
        if (!t.requests) return [el('p', { class: 'stats-note' }, 'Nothing counted in this time.')];

        const [short, long] = COLUMN_LABELS[d.unit];
        const labels = d.columns.map(c => [date(c.start, short), date(c.start, long)]);
        const per = { hour: 'Per hour', day: 'Per day', month: 'Per month' }[d.unit];
        const byData = (rows, names) => rows
            .map(x => ({ name: names ? names[x.key] || x.key : x.key, bar: x.sent + x.received,
                         cells: [bytes(x.sent), bytes(x.received), num(x.requests)] }))
            .sort((a, b) => b.bar - a.bar);
        const DATA_HEAD = ['Downloaded', 'Uploaded', 'Requests'];

        return [
            tiles([
                [bytes(t.sent), 'Downloaded'],
                [bytes(t.received), 'Uploaded'],
                [num(t.requests), 'Requests'],
                [num(t.pages), 'Pages opened'],
                [num(t.items), 'Different items loaded'],
                t.wait_ms === null ? null : [num(t.wait_ms) + ' ms', 'Average time to answer'],
                [num(t.errors), 'Server errors'],
                d.everyone ? [num(t.users), 'Active users'] : null,
                d.everyone ? [num(t.signed_out), 'Requests not signed in'] : null,
            ].filter(Boolean)),
            grid(
                card('Data', per + '. A video closed early can count for more than arrived', true, plot({
                    name: 'Data downloaded and uploaded', data: d.columns, series: DATA_SERIES, labels,
                    format: bytes, isBytes: true })),
                card('Requests', per, true, plot({
                    name: 'Requests', data: d.columns, labels, format: num,
                    series: [{ key: 'requests', label: 'requests', color: 'var(--s1)' }] })),
                card('What was transferred', 'The bars show both directions together', false, bars(['Kind', ...DATA_HEAD], byData(d.kind, KINDS))),
                d.users ? card('Users', 'The bots use an account of their own', false,
                    bars(['User', ...DATA_HEAD], byData(d.users))) : null,
                card('Devices', '', false, bars(['Device', ...DATA_HEAD], byData(d.device, DEVICES))),
                card('Answers', '', false, bars(['Outcome', 'Requests'], d.status.map(x =>
                    ({ name: STATUSES[x.key] || x.key, bar: x.requests, cells: [num(x.requests)] })))),
                card('Busiest hours', 'Requests by weekday and hour, in your time zone', true,
                    heatmap('Requests by weekday and hour', d.weekhours, 'request')),
                card('Items with the most traffic', 'Among those you can see. The feed also loads the next items ahead',
                    !d.signins, bars(['File', 'Downloaded', 'Requests'], d.items.map(x =>
                        ({ name: x.name, href: x.url, blank: true, bar: x.sent,
                           cells: [bytes(x.sent), num(x.requests)] })))),
                d.signins ? card('Sign-ins', 'In the same time, from the security log', false, facts([
                    ['Signed in', num(d.signins.logins)],
                    ['Failed attempts', num(d.signins.failed)],
                    ['Addresses with failed attempts', num(d.signins.addresses)],
                    ['Addresses banned', num(d.signins.bans)]])) : null),
        ];
    }

    /* ── Loading ──────────────────────────────────────────────────────── */
    let latest = 0;
    function load(range) {
        const turn = ++latest;
        const query = new URLSearchParams({ tz: TZ });
        if (range) query.set('range', range);
        root.classList.add('is-loading');
        hideTip();
        fetch(page.statsUrl + '?' + query, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
            .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
            .then(d => {
                if (turn !== latest) return;
                const parts = page.statsTab === 'traffic' ? drawTraffic(d) : drawLibrary(d);
                root.replaceChildren(...parts.filter(Boolean));
            })
            .catch(err => {
                if (turn !== latest) return;
                console.error(err);
                root.replaceChildren(el('p', { class: 'stats-note' },
                    'The figures could not be loaded. Reload the page to try again.'));
            })
            .finally(() => { if (turn === latest) root.classList.remove('is-loading'); });
    }

    const buttons = document.querySelectorAll('[data-action="stats-range"]');
    function choose(range) {
        buttons.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.range === range)));
        load(range);
    }
    MI.on('stats-range', function (button) {
        history.replaceState(null, '', '?range=' + button.dataset.range);
        choose(button.dataset.range);
    });

    if (page.statsTab === 'traffic') {
        const wanted = new URLSearchParams(location.search).get('range');
        const known = Array.from(buttons).find(b => b.dataset.range === wanted)
            || document.querySelector('[data-action="stats-range"][aria-pressed="true"]');
        choose(known.dataset.range);
    } else {
        load();
    }
})();
