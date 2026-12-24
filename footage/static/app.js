const $ = s => document.querySelector(s), main = $('#main'), q = $('#q');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt()};`);
const clock = s => { s = Math.floor(s || 0); const h = s / 3600 | 0, m = (s / 60 | 0) % 60, x = String(s % 60).padStart(2, '0'); return h ? `${h}:${String(m).padStart(2, '0')}:${x}` : `${m}:${x}` };
const when = (ts, o = { dateStyle: 'medium', timeStyle: 'short' }) => ts == null ? 'Unknown date' : new Intl.DateTimeFormat(undefined, { ...o, timeZone: 'UTC' }).format(ts * 1000);
const keep = (k, d) => { try { return JSON.parse(localStorage[k]) ?? d } catch { return d } };
const ui = { kind: '', newest: keep('newest', false), hidden: false, favorite: false, height: keep('height', 170) };
let run = 0, cleanup = [];

async function api(path, body, method) {
  const r = await fetch(path, body !== undefined ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { method });
  if (!r.ok) { const t = await r.json().catch(() => ({})); toast(t.detail || `Something went wrong (${r.status})`); throw Error(r.status) }
  return r.json();
}
function toast(t) { const e = $('#toast'); e.textContent = t; e.classList.add('on'); clearTimeout(toast.t); toast.t = setTimeout(() => e.classList.remove('on'), 3000) }
const go = (path, params = {}) => { const p = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null && v !== false)); location.hash = '#/' + path + (p.size ? '?' + p : '') };

/* ---------- tiles ---------- */
function tile(m, h, w) {
  const a = document.createElement('a'), ratio = Math.min(3, Math.max(.45, (m.width || 4) / (m.height || 3)));
  a.className = 'tile'; a.href = `#/item/${m.id}` + (m.t ? `?t=${m.t.toFixed(1)}` : '');
  a.style.height = h + 'px'; a.style.width = (w || h * ratio) + 'px';
  a.title = [m.note, m.said && `“${m.said}”`, m.name, m.place].filter(Boolean).join('\n');
  a.innerHTML = `<img loading="lazy" alt="${esc(m.name)}" src="/thumb/${m.frame}">` + (m.kind === 'video' ? `<span class="len">${clock(m.duration)}</span>` : '') + (m.favorite ? '<span class="fav">♥</span>' : '');
  if (m.frames?.length > 1) {            // move the pointer across a clip to scrub through it
    const img = a.firstChild; let bar;
    a.onpointermove = e => {
      if (e.pointerType === 'touch') return;
      const r = a.getBoundingClientRect(), f = Math.min(.999, Math.max(0, (e.clientX - r.left) / r.width));
      img.src = '/thumb/' + m.frames[f * m.frames.length | 0];
      if (!bar) { bar = document.createElement('span'); bar.className = 'bar'; bar.innerHTML = '<i></i>'; a.append(bar) }
      bar.firstChild.style.width = f * 100 + '%';
    };
    a.onpointerleave = () => { img.src = '/thumb/' + m.frame; bar?.remove(); bar = null };
  }
  return a;
}
function grid(el, items, { days = false, height = ui.height } = {}) {   // rows that fill the width
  el.className = 'grid'; el.replaceChildren();
  const W = el.clientWidth, gap = 5; let row = [], sum = 0, day;
  const flush = full => {
    if (!row.length) return;
    const space = W - gap * (row.length - 1) - 1, h = full ? space / sum : Math.min(height, space / sum);
    row.forEach(([m, r]) => el.append(tile(m, Math.floor(h), Math.floor(h * r * 100) / 100))); row = []; sum = 0;
  };
  for (const m of items) {
    const d = days && when(m.taken, { month: 'long', year: 'numeric' });
    if (days && d !== day) { flush(false); day = d; const e = document.createElement('div'); e.className = 'day'; e.textContent = d; el.append(e) }
    const r = Math.min(3, Math.max(.45, (m.width || 4) / (m.height || 3)));
    row.push([m, r]); sum += r;
    if (sum * height + gap * (row.length - 1) >= W) flush(true);
  }
  flush(false);
}
function onResize(f) { let t, w = innerWidth; const h = () => { if (innerWidth === w) return; w = innerWidth; clearTimeout(t); t = setTimeout(f, 120) }; addEventListener('resize', h); cleanup.push(() => { clearTimeout(t); removeEventListener('resize', h) }) }

/* ---------- library and search ---------- */
async function library(p, me) {
  const text = p.get('q') || ''; q.value = text;
  const person = p.get('person_id'), title = p.get('name');
  main.innerHTML = `<div class="tools"><label><input type="checkbox" id="newest" ${ui.newest ? 'checked' : ''}> Newest first</label>
    <label><input type="checkbox" id="hid" ${ui.hidden ? 'checked' : ''}> Include hidden</label>
    <label><input type="checkbox" id="fav" ${ui.favorite ? 'checked' : ''}> Favorites</label><span id="count"></span>
    <div class="seg end">${[['', 'All'], ['photo', 'Photos'], ['video', 'Videos'], ['screenshot', 'Screenshots']].map(([k, n]) => `<button data-k="${k}" class="${ui.kind === k ? 'on' : ''}">${n}</button>`).join('')}</div>
    <input type="range" id="size" min="90" max="340" value="${ui.height}" aria-label="Thumbnail size"></div>
    <div id="chips"></div><div id="boards"></div><div id="grid"></div><div id="more" style="height:1px"></div>`;
  $('#newest').parentElement.hidden = !text;
  let items = [], total = 0, busy = false, done = false;
  if (text) $('#count').textContent = 'Searching…';
  const draw = () => grid($('#grid'), items, { days: !text || ui.newest });
  const load = async () => {
    if (busy || done) return; busy = true;
    const a = new URLSearchParams({ q: text, offset: items.length, limit: 120, newest: ui.newest, hidden: ui.hidden, favorite: ui.favorite });
    if (ui.kind) a.set('kind', ui.kind); if (person) a.set('person_id', person); if (p.get('literal')) a.set('literal', 'true');
    try {
      const r = await api('/api/search?' + a); if (me !== run) return;
      const first = !items.length; items.push(...r.items); total = r.total; done = !r.items.length || items.length >= total;
      if (first) {
        $('#count').textContent = `${total.toLocaleString()} ${total === 1 ? 'item' : 'items'}`;
        $('#chips').innerHTML = (title ? `<span class="chip">${esc(title)}</span>` : '') + r.filters.map(f => `<span class="chip">${{ person: 'Person', place: 'Place', year: 'Year' }[f.type]}: ${esc(f.value)}</span>`).join('') + (r.filters.length ? '<button class="link" id="lit">Search as plain words instead</button>' : '');
        if ($('#lit')) $('#lit').onclick = () => go('', { q: text, literal: 1 });
        if (!total) return empty(text);
      }
      draw();
    } finally { busy = false }
    if (!done && me === run && $('#more').getBoundingClientRect().top < innerHeight + 800) load();
  };
  main.querySelectorAll('.seg button').forEach(b => b.onclick = () => { ui.kind = b.dataset.k; route() });
  $('#newest').onchange = e => { localStorage.newest = ui.newest = e.target.checked; route() };
  $('#hid').onchange = e => { ui.hidden = e.target.checked; route() };
  $('#fav').onchange = e => { ui.favorite = e.target.checked; route() };
  $('#size').oninput = e => { localStorage.height = ui.height = +e.target.value; draw() };
  const io = new IntersectionObserver(e => e[0].isIntersecting && load(), { rootMargin: '800px' }); io.observe($('#more')); cleanup.push(() => io.disconnect());
  onResize(draw);
  if (!text && !person) boards(me);
}
async function empty(text) {
  const s = await api('/api/status');
  $('#grid').className = '';
  $('#grid').innerHTML = `<div class="empty">${!s.total ? '<h1>Nothing is indexed yet</h1><p>On the computer that runs this app, enter:</p><p><code>footage index /path/to/your/photos</code></p>' : text ? '<h1>No matches</h1><p>Try describing what the shot looks like, such as “person running in a forest”.</p>' : '<h1>Nothing here</h1><p>No items match these filters.</p>'}</div>`;
}
async function boards(me) {
  const [bs, s] = await Promise.all([api('/api/pins'), api('/api/status')]); if (me !== run) return;
  if (s.progress) $('#chips').innerHTML = `<span class="chip">${esc(s.progress.step)}: ${s.progress.done.toLocaleString()} of ${s.progress.total.toLocaleString()}, about ${s.progress.left > 5400 ? Math.round(s.progress.left / 3600) + ' h' : Math.ceil(s.progress.left / 60) + ' min'} left</span>`;
  const el = $('#boards');
  for (const b of bs.filter(b => b.items.length)) {
    const s = document.createElement('section');
    s.innerHTML = `<div class="head"><h2>${esc(b.title)}</h2><button>Remove</button></div><div></div>`;
    s.querySelector('button').onclick = async () => { await api('/api/pins/' + b.id, undefined, 'DELETE'); s.remove() };
    el.append(s); grid(s.lastChild, b.items);
  }
}

/* ---------- one item ---------- */
let offline = true, world;
const tiles = () => offline ? outline() : L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '© OpenStreetMap contributors' });
function outline() {   // built-in map: country outlines, nothing downloaded
  const g = L.geoJSON(null, { interactive: false, attribution: 'Natural Earth', style: { color: '#8a877d', weight: 1, fillColor: '#b9b5a8', fillOpacity: .35 } });
  (world ??= fetch('/static/vendor/world.json').then(r => r.json())).then(d => g.addData(d)); return g;
}
async function item(id, p, me) {
  const m = await api('/api/media/' + id); if (me !== run) return;
  const video = m.kind === 'video', t = +p.get('t') || 0;
  main.innerHTML = `<div class="item"><div><div class="stage"></div>
    ${video ? '<h2>Moments</h2><div class="strip" id="moments"></div>' : ''}
    <h2>From this folder</h2><div class="strip" id="folder"></div><h2>Similar</h2><div class="strip" id="similar"></div></div>
    <aside class="side"></aside></div>`;
  const stage = $('.stage'); let player;
  if (video) {
    player = document.createElement('video'); player.controls = true; player.preload = 'metadata'; player.poster = m.frames.length ? '/thumb/' + m.frames.reduce((a, b) => Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a).id : '';
    let converted = false;
    const convert = () => {
      if (converted) return; converted = true;
      stage.insertAdjacentHTML('beforeend', '<div class="note">This browser can’t play the original. Making a copy it can play…</div>');
      const at = player.currentTime || t; player.src = `/proxy/${id}`;
      player.onloadedmetadata = () => { player.currentTime = at; stage.querySelector('.note')?.remove() };
      player.onerror = () => { const n = stage.querySelector('.note'); if (n) n.textContent = 'This video can’t be converted. Download it to watch.' };
    };
    player.onerror = convert;
    player.onloadedmetadata = () => { if (!player.videoWidth) return convert(); if (t) player.currentTime = t };
    player.src = `/file/${id}`; stage.append(player);
    cleanup.push(() => { player.onerror = null; player.pause(); player.removeAttribute('src'); player.load() });
    const seek = s => { player.currentTime = s; player.play().catch(() => { }) };
    m.frames.forEach(f => { const a = tile({ id, kind: 'photo', frame: f.id, width: m.width, height: m.height, name: clock(f.t) }, 84); a.href = '#'; a.title = clock(f.t); a.onclick = e => { e.preventDefault(); seek(f.t) }; $('#moments').append(a) });
    item.seek = seek;
  } else {
    const im = new Image(); im.alt = m.name; stage.append(im);
    im.src = /\.(jpe?g|png|webp|gif|avif)$/i.test(m.name) ? `/file/${id}` : `/frame/${id}?size=2560`;
  }
  side(m, player);
  const r = await api(`/api/media/${id}/around`); if (me !== run) return;
  for (const k of ['folder', 'similar']) {
    const el = $('#' + k); r[k].forEach(x => { const a = tile(x, 84); if (x.id === id) a.classList.add('on'); el.append(a) });
    if (!r[k].length) el.innerHTML = '<span style="color:var(--dim)">Nothing yet</span>';
    const on = el.querySelector('.on'); if (on) el.scrollLeft = on.offsetLeft - el.offsetLeft - el.clientWidth / 2;
  }
  const i = r.folder.findIndex(x => x.id === id);
  const keys = e => {
    if (/INPUT|VIDEO|SELECT/.test(e.target.tagName) || e.metaKey || e.ctrlKey || e.altKey) return;
    const n = e.key === 'ArrowLeft' ? r.folder[i - 1] : e.key === 'ArrowRight' ? r.folder[i + 1] : null;
    if (n) location.replace('#/item/' + n.id); else if (e.key === 'Escape') history.back();
  };
  addEventListener('keydown', keys); cleanup.push(() => removeEventListener('keydown', keys));
}
let mini;
function side(m, player) {
  const el = $('.side'), id = m.id, save = async b => { const n = await api('/api/media/' + id, b); side(n, player); return n };
  mini?.remove(); mini = null;
  const chips = xs => xs.map(x => `<a class="chip" href="#/?q=${encodeURIComponent(x)}">${esc(x)}</a>`).join('');
  const sec = (t, xs) => xs?.length ? `<h2>${t}</h2>${chips(xs)}` : '';
  const kw = m.tags.keyword || [];
  el.innerHTML = `<div class="head"><h1>${when(m.taken)}</h1><button id="heart" aria-label="Favorite" aria-pressed="${!!m.favorite}" style="font-size:20px;margin-left:auto;color:${m.favorite ? '#d6336c' : ''}">${m.favorite ? '♥' : '♡'}</button></div>
    ${m.taken_src === 'mtime' ? '<div class="path">Date comes from the file, so it might be wrong.</div>' : ''}
    <div class="path">${esc(m.path)}</div><div class="path">${[m.camera, m.width && `${m.width} × ${m.height}`, m.duration && clock(m.duration)].filter(Boolean).map(esc).join(' · ')}</div>
    ${m.caption ? `<p>${esc(m.caption)}</p>` : ''}
    <h2>${m.loc_src === 'guess' ? 'Maybe here' : 'Place'}</h2>
    ${m.lat != null ? `<div>${esc(m.place || `${m.lat.toFixed(3)}, ${m.lon.toFixed(3)}`)}</div>
      ${m.loc_src === 'guess' ? `<div class="path">No GPS in this file. ${m.loc_from ? `<a class="link" href="#/item/${m.loc_from.id}">${esc(m.loc_from.name)}</a> was taken ${m.loc_gap < 1 ? 'less than an hour' : m.loc_gap < 1.5 ? 'about an hour' : `about ${Math.round(m.loc_gap)} hours`} apart, the same day.` : ''}</div>` : ''}
      <div class="minimap"></div>` : '<div class="path">Unknown</div>'}
    <div class="acts">${m.loc_src === 'guess' ? '<button id="yes">Correct</button><button id="no">Not here</button>' : ''}${m.loc_src === 'gps' ? '' : `<button id="move">${m.lat != null ? 'Move' : 'Set place'}</button>`}</div>
    <div class="acts"><button id="copy">Copy path</button><button id="dl">Download</button><button id="hide">${m.hidden ? 'Unhide' : 'Hide'}</button></div>
    ${m.people.length ? '<h2>People</h2>' + m.people.map(x => `<a class="who" href="#/?person_id=${x.id}&name=${encodeURIComponent(x.name || 'Unnamed person')}"><img alt="" src="/face/${x.face}">${esc(x.name || 'Unnamed')}</a>`).join('') : ''}
    <h2>Your keywords</h2><div>${kw.map(k => `<span class="chip">${esc(k)}<button data-kw="${esc(k)}" aria-label="Remove ${esc(k)}">×</button></span>`).join('')}</div>
    <form id="kw"><input placeholder="Add a keyword" aria-label="Add a keyword" style="border:0;border-bottom:1px solid var(--line);background:none;padding:4px 0;width:100%"></form>
    ${sec('Actions', m.tags.action)}${sec('In the picture', [...new Set([...(m.tags.detail || []), ...(m.tags.picture || [])])])}${sec('Sounds', m.tags.sound)}
    ${m.speech.length ? '<h2>Said</h2><div class="said">' + m.speech.map(s => `<p data-t="${s.t}"><time>${clock(s.t)}</time>${esc(s.text)}</p>`).join('') + '</div>' : ''}`;
  $('#heart').onclick = () => save({ favorite: !m.favorite });
  $('#hide').onclick = async () => { await save({ hidden: !m.hidden }); toast(m.hidden ? 'Visible again' : 'Hidden from the library') };
  $('#dl').onclick = () => { location.href = `/file/${id}?download=true` };
  $('#copy').onclick = async () => { try { await navigator.clipboard.writeText(m.path); toast('Path copied') } catch { prompt('Path', m.path) } };
  $('#kw').onsubmit = e => { e.preventDefault(); const v = e.target.firstChild.value.trim(); if (v) save({ keywords: [...kw, v] }) };
  el.querySelectorAll('[data-kw]').forEach(b => b.onclick = () => save({ keywords: kw.filter(k => k !== b.dataset.kw) }));
  el.querySelectorAll('[data-t]').forEach(e => e.onclick = () => item.seek?.(+e.dataset.t));
  if ($('#yes')) $('#yes').onclick = () => save({ location: 'right' });
  if ($('#no')) $('#no').onclick = () => save({ location: 'wrong' });
  const box = $('.minimap');
  if (box) { mini = L.map(box, { zoomControl: false, maxZoom: 18 }).setView([m.lat, m.lon], offline ? 5 : 10); tiles().addTo(mini); (m.loc_src === 'guess' ? L.circle([m.lat, m.lon], { radius: 6000 }) : L.circleMarker([m.lat, m.lon], { radius: 8 })).addTo(mini) }
  if ($('#move')) $('#move').onclick = () => {
    let b = box; if (!b) { b = document.createElement('div'); b.className = 'minimap'; $('#move').parentElement.before(b); mini = L.map(b, { maxZoom: 18 }).setView([25, 0], 1); tiles().addTo(mini) }
    b.style.height = '320px'; b.style.cursor = 'crosshair'; mini.invalidateSize(); toast('Click the map to set the place');
    mini.once('click', e => save({ location: [e.latlng.lat, e.latlng.lng] }));
  };
}

/* ---------- map ---------- */
async function mapPage(p, me) {
  q.value = '';
  main.innerHTML = `<div class="tools"><div class="seg">${[['', 'All'], ['photo', 'Photos'], ['video', 'Videos']].map(([k, n]) => `<button data-k="${k}">${n}</button>`).join('')}</div>
    <label>From <input type="date" id="from"></label><label>To <input type="date" id="to"></label>
    <select id="guess" aria-label="Guessed places"><option value="true">With maybes</option><option value="false">No maybes</option></select><span id="count" class="end"></span></div>
    <div class="mapwrap"><div id="map"></div><div id="here"></div></div>`;
  const map = L.map('map', { worldCopyJump: true, maxZoom: 18 }).setView([25, 0], 2); tiles().addTo(map); cleanup.push(() => map.remove());
  let kind = '', group, all = [], first = true, n = 0;
  const here = async () => {
    const b = map.getBounds(), me2 = ++n, ids = all.filter(x => b.contains([x[1], x[2]])).map(x => x[0]);
    const c = ids.length ? await api('/api/cards', ids.slice(0, 300)) : []; if (me !== run || me2 !== n) return;
    $('#here').innerHTML = `<h2 style="margin-top:0">${ids.length.toLocaleString()} ${ids.length === 1 ? 'item' : 'items'} here${ids.length > 300 ? ', showing 300' : ''}</h2><div></div>`;
    grid($('#here').lastChild, c, { height: 100 });
  };
  const load = async () => {
    const a = new URLSearchParams({ guesses: $('#guess').value }); if (kind) a.set('kind', kind);
    if ($('#from').value) a.set('start', Date.parse($('#from').value) / 1000); if ($('#to').value) a.set('end', Date.parse($('#to').value) / 1000 + 86400);
    main.querySelectorAll('.seg button').forEach(b => b.classList.toggle('on', b.dataset.k === kind));
    all = await api('/api/map?' + a); if (me !== run) return;
    $('#count').textContent = `${all.length.toLocaleString()} on the map`;
    group?.remove();
    group = L.markerClusterGroup({ chunkedLoading: true, showCoverageOnHover: false, iconCreateFunction: c => { const k = c.getChildCount(), s = 30 + Math.min(20, Math.log2(k) * 3); return L.divIcon({ html: k, className: 'cluster', iconSize: [s, s] }) } });
    all.forEach(x => group.addLayer(L.marker([x[1], x[2]], { icon: L.divIcon({ html: x[3] ? '?' : '1', className: 'cluster', iconSize: [26, 26] }) }).on('click', () => { location.hash = '#/item/' + x[0] })));
    map.addLayer(group); if (first && all.length) { map.fitBounds(all.map(x => [x[1], x[2]]), { padding: [40, 40], maxZoom: offline ? 6 : 12, animate: false }); first = false } here();
  };
  map.on('moveend', here);
  main.querySelectorAll('.seg button').forEach(b => b.onclick = () => { kind = b.dataset.k; load() });
  for (const s of ['#from', '#to', '#guess']) $(s).onchange = load;
  load();
}

/* ---------- people ---------- */
async function people(p, me) {
  q.value = '';
  const ps = await api('/api/people'); if (me !== run) return;
  main.innerHTML = ps.length ? '<p style="color:var(--dim)">Name someone to search for them. Give two groups the same name to merge them.</p><div class="faces"></div>' : '<div class="empty"><h1>No people yet</h1><p>People appear here after the faces step finds the same face more than once.</p></div>';
  for (const x of ps) {
    const d = document.createElement('div'); d.className = 'person';
    d.innerHTML = `<a href="#/?person_id=${x.id}&name=${encodeURIComponent(x.name || 'Unnamed person')}"><img loading="lazy" alt="${esc(x.name || 'Unnamed person')}" src="/face/${x.face}"></a><input value="${esc(x.name)}" placeholder="Add a name" aria-label="Name"><small>${x.items} ${x.items === 1 ? 'item' : 'items'}</small>`;
    const i = d.querySelector('input'); i.onkeydown = e => e.key === 'Enter' && i.blur();
    i.onchange = async () => { const r = await api('/api/people/' + x.id, { name: i.value }); toast(r.merged ? `Merged with ${r.name}` : 'Saved'); if (r.merged) route() };
    $('.faces').append(d);
  }
}

/* ---------- routing ---------- */

function route() {

  cleanup.splice(0).forEach(f => f()); mini?.remove(); mini = null; const me = ++run;
  const [path, qs] = location.hash.slice(2).split('?'), p = new URLSearchParams(qs), [page, id] = path.split('/');
  $('#back').hidden = !location.hash || location.hash === '#/';
  document.querySelectorAll('nav a').forEach(a => a.classList.toggle('on', a.getAttribute('href') === '#/' + (page === 'item' ? '-' : page)));
  scrollTo(0, 0);
  Promise.resolve(page === 'item' ? item(+id, p, me) : page === 'map' ? mapPage(p, me) : page === 'people' ? people(p, me) : library(p, me)).catch(e => console.error(e));
}
$('#form').onsubmit = e => { e.preventDefault(); go('', { q: q.value.trim() }) };
q.oninput = () => { if (!q.value && location.hash.includes('q=')) go('') };
$('#back').onclick = () => history.back();
addEventListener('hashchange', route);
api('/api/status').then(s => offline = s.offline).finally(route);
