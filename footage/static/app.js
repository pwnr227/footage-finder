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
  a.className = 'tile' + (picked.has(m.id) ? ' picked' : ''); a.dataset.id = m.id; a.href = `#/item/${m.id}` + (m.t ? `?t=${m.t.toFixed(1)}` : '');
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
async function library(p, me, v = {}) {
  const text = p.get('q') || ''; q.value = text;
  const person = p.get('person_id'), title = p.get('name');
  const kind = v.kind || (v.album || v.event ? '' : ui.kind);
  main.innerHTML = `${v.lead || ''}<div class="tools"><label><input type="checkbox" id="newest" ${ui.newest ? 'checked' : ''}> Newest first</label>
    <label><input type="checkbox" id="hid" ${ui.hidden ? 'checked' : ''}> Include hidden</label>
    <label><input type="checkbox" id="fav" ${ui.favorite ? 'checked' : ''}> Favorites</label><span id="count"></span><button id="select">Select</button>
    <div class="seg end">${[['', 'All'], ['photo', 'Photos'], ['video', 'Videos'], ['screenshot', 'Screenshots'], ...(autohide || ui.kind === 'unreal' ? [['unreal', 'Auto-hidden']] : [])].map(([k, n]) => `<button data-k="${k}" class="${ui.kind === k ? 'on' : ''}">${n}</button>`).join('')}</div>
    <input type="range" id="size" min="90" max="340" value="${ui.height}" aria-label="Thumbnail size"></div>
    <div id="chips"></div><div id="named"></div><div id="boards"></div><div id="grid"></div><div id="more" style="height:1px"></div>`;
  $('#newest').parentElement.hidden = !text; main.querySelector('.seg').hidden = !!(v.kind || v.album || v.event);
  $('#select').onclick = () => selection(!selecting); pickPage = { album: v.album, boring: v.kind === 'boring' };
  let items = [], total = 0, busy = false, done = false;
  if (text) $('#count').textContent = 'Searching…';
  if (text && !p.get('literal') && !v.kind && !v.album && !v.event) api('/api/named?q=' + encodeURIComponent(text)).then(r => { if (me === run) namedCards($('#named'), r) }).catch(() => {});
  const draw = () => grid($('#grid'), items, { days: !text || ui.newest });
  const load = async () => {
    if (busy || done) return; busy = true;
    const a = new URLSearchParams({ q: text, offset: items.length, limit: 120, newest: ui.newest, hidden: ui.hidden, favorite: ui.favorite });
    if (kind) a.set('kind', kind); for (const k of ['why', 'event', 'album']) if (v[k]) a.set(k, v[k]); if (person) a.set('person_id', person); if (p.get('literal')) a.set('literal', 'true');
    try {
      const r = await api('/api/search?' + a); if (me !== run) return;
      const first = !items.length; items.push(...r.items); total = r.total; done = !r.items.length || items.length >= total;
      if (first) {
        $('#count').textContent = `${total.toLocaleString()} ${total === 1 ? 'item' : 'items'}`;
        $('#chips').innerHTML = (person ? `<span class="who"><input id="pname" value="${title === 'Unnamed person' ? '' : esc(title)}" placeholder="Add a name" aria-label="Name of this person"></span>` : '') + r.filters.map(f => `<span class="chip">${{ person: 'Person', place: 'Place', year: 'Year' }[f.type]}: ${esc(f.value)}</span>`).join('') + (r.filters.length ? '<button class="link" id="lit">Search as plain words instead</button>' : '');
        if ($('#pname')) naming($('#pname'), +person, r => { if (r.merged) go('', { person_id: r.id, name: r.name }) });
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
  if (!text && !person && !v.kind && !v.album && !v.event) boards(me);
}
async function empty(text) {
  const s = await api('/api/status');
  $('#grid').className = '';
  $('#grid').innerHTML = `<div class="empty">${!s.total ? '<h1>Nothing is indexed yet</h1><p>Choose the folders that hold your photos and videos.</p><p><a class="primary" href="#/setup">Open Setup</a></p>' : text ? '<h1>No matches</h1><p>Try describing what the shot looks like, such as “person running in a forest”.</p>' : '<h1>Nothing here</h1><p>No pictures match. New photos are sorted when indexing finishes.</p>'}</div>`;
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
let offline = true, autohide = false, world;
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
    <div class="path">${{ mtime: 'Date comes from the file, so it might be wrong. ', unknown: 'This file doesn’t say when it was taken. ', estimate: 'Estimated from the photos numbered before and after. ', sequence: 'Based on the photos numbered before and after. ', pair: 'Date comes from the matching photo. ', manual: 'You set this date. ', name: 'Date comes from the file name. ' }[m.taken_src] || ''}${m.taken_src === 'camera' && m.camera_clock && m.camera_clock.clock !== m.taken ? 'Corrected for this camera’s clock. ' : ''}<button class="link" id="date">Change date</button>${m.camera_clock ? ' · <button class="link" id="clk">Camera clock was wrong</button>' : ''}</div>
    <div class="path">${esc(m.path)}</div><div class="path">${[m.camera, m.width && `${m.width} × ${m.height}`, m.duration && clock(m.duration)].filter(Boolean).map(esc).join(' · ')}</div>
    ${m.unreal ? `<p class="hint">${m.real_ok ? 'You marked this as a real photo.' : `Looks like a ${esc(m.unreal)}${autohide ? ', so it’s hidden automatically' : ''}.`} <button class="link" id="real">${m.real_ok ? 'Undo' : 'This is a real photo'}</button></p>` : ''}
    ${m.is_boring ? `<p class="hint">In Boring${m.boring && m.boring_user == null ? `: ${esc(m.boring)}` : ''}.</p>` : ''}
    ${m.caption ? `<p>${esc(m.caption)}</p>` : ''}
    <h2>${m.loc_src === 'guess' ? `Maybe here${m.loc_conf ? ` <small>${Math.round(m.loc_conf * 100)}% sure</small>` : ''}` : 'Place'}</h2>
    ${m.lat != null ? `<div>${esc(m.place || `${m.lat.toFixed(3)}, ${m.lon.toFixed(3)}`)}</div>
      ${m.loc_src === 'guess' ? `<div class="path">No GPS in this file. ${m.loc_from ? `<a class="link" href="#/item/${m.loc_from.id}">${esc(m.loc_from.name)}</a> was taken ${m.loc_gap < 1 ? 'less than an hour' : m.loc_gap < 1.5 ? 'about an hour' : m.loc_gap < 36 ? `about ${Math.round(m.loc_gap)} hours` : `about ${Math.round(m.loc_gap / 24)} days`} apart.${m.loc_gap >= 36 ? ' Photos before and after were in the same area.' : ''}` : ''}</div>` : ''}
      <div class="minimap"></div>` : `<div class="path">Unknown${m.match != null && m.match < .5 ? `. This camera’s date is only ${Math.round(m.match * 100)}% likely to be right, so the app didn’t guess a place.` : ''}</div>`}
    <div class="acts">${m.loc_src === 'guess' ? '<button id="yes">Correct</button><button id="no">Not here</button>' : ''}${m.loc_src === 'gps' ? '' : `<button id="move">${m.lat != null ? 'Move' : 'Set place'}</button>`}</div>
    <div class="acts"><button id="alb">Add to album</button><button id="bor">${m.is_boring ? 'Keep out of Boring' : 'Move to Boring'}</button><button id="show">Show in folder</button><button id="copy">Copy path</button><button id="dl">Download</button><button id="hide">${m.hidden ? 'Unhide' : 'Hide'}</button></div>
    ${m.people.length ? '<h2>People</h2>' + m.people.map(x => `<div class="who"><a href="#/?person_id=${x.id}&name=${encodeURIComponent(x.name || 'Unnamed person')}" title="Show everything with this person"><img alt="" src="/face/${x.face}"></a><input data-person="${x.id}" value="${esc(x.name)}" placeholder="Add a name" aria-label="Name of this person"><button data-hide="${x.id}" title="Move to Hidden people">Not relevant</button></div>`).join('') : ''}
    <h2>Your keywords</h2><div>${kw.map(k => `<span class="chip">${esc(k)}<button data-kw="${esc(k)}" aria-label="Remove ${esc(k)}">×</button></span>`).join('')}</div>
    <form id="kw"><input placeholder="Add a keyword" aria-label="Add a keyword" style="border:0;border-bottom:1px solid var(--line);background:none;padding:4px 0;width:100%"></form>
    ${sec('Actions', m.tags.action)}${sec('In the picture', [...new Set([...(m.tags.detail || []), ...(m.tags.picture || [])])])}${sec('Sounds', m.tags.sound)}
    ${m.speech.length ? '<h2>Said</h2><div class="said">' + m.speech.map(s => `<p data-t="${s.t}"><time>${clock(s.t)}</time>${esc(s.text)}</p>`).join('') + '</div>' : ''}`;
  el.querySelectorAll('[data-person]').forEach(i => naming(i, +i.dataset.person, async () => side(await api('/api/media/' + id), player)));
  el.querySelectorAll('[data-hide]').forEach(b => b.onclick = async () => { await api(`/api/people/${b.dataset.hide}/hidden`, { hidden: true }); toast('Moved to Hidden people'); side(await api('/api/media/' + id), player) });
  if ($('#real')) $('#real').onclick = () => save({ real: !m.real_ok });
  $('#date').onclick = async () => { if (await setDate([id], m.taken)) side(await api('/api/media/' + id), player) };
  if ($('#clk')) $('#clk').onclick = async () => { if (await fixClock(id, m.camera_clock)) side(await api('/api/media/' + id), player) };
  $('#heart').onclick = () => save({ favorite: !m.favorite });
  $('#bor').onclick = () => save({ boring: !m.is_boring }); $('#show').onclick = () => showInFolder(id); $('#alb').onclick = () => addToAlbum([id]);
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
function naming(input, id, done) {          // saves on Enter, or when you leave the box
  let saved = input.value.trim(), busy = false;
  const save = async () => {
    const name = input.value.trim(); if (busy || name === saved) return; busy = true;
    try { const r = await api('/api/people/' + id, { name }); saved = name; toast(r.merged ? `Merged with ${r.name}` : name ? `Saved as ${name}` : 'Name removed'); done?.(r) }
    catch { } finally { busy = false }
  };
  input.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); save() } };
  input.onblur = save;
}
async function people(p, me) {
  q.value = '';
  const hidden = p.get('hidden') === '1';
  const [ps, other] = await Promise.all([api('/api/people?hidden=' + hidden), hidden ? [] : api('/api/people?hidden=true')]); if (me !== run) return;
  const link = n => `<a class="link" href="#/people?hidden=1">Hidden people (${n})</a>`; let count = other.length;
  main.innerHTML = hidden
    ? `<p><a class="link" href="#/people">‹ All people</a></p><p class="hint">${ps.length ? 'These people don’t appear elsewhere in the app. Their photos stay in your library.' : 'No one is hidden.'}</p><div class="faces"></div>`
    : `<p class="hint">${ps.length ? 'Name someone to search for them. Give two groups the same name to merge them. To name someone who appears only once, open the photo.' : 'People appear here when the same face turns up more than once. To name someone who appears only once, open the photo.'}</p><p id="hiddenlink">${count ? link(count) : ''}</p><div class="faces"></div>`;
  for (const x of ps) {
    const d = document.createElement('div'); d.className = 'person';
    d.innerHTML = `<a href="#/?person_id=${x.id}&name=${encodeURIComponent(x.name || 'Unnamed person')}"><img loading="lazy" alt="${esc(x.name || 'Unnamed person')}" src="/face/${x.face}"></a>${hidden ? `<div>${esc(x.name || 'Unnamed')}</div>` : `<input value="${esc(x.name)}" placeholder="Add a name" aria-label="Name">`}<small>${x.items} ${x.items === 1 ? 'item' : 'items'}</small><button class="rel">${hidden ? 'Show again' : 'Not relevant'}</button>`;
    if (!hidden) naming(d.querySelector('input'), x.id, r => r.merged && route());
    d.querySelector('.rel').onclick = async () => {
      await api(`/api/people/${x.id}/hidden`, { hidden: !hidden }); d.remove(); toast(hidden ? 'Back in People' : 'Moved to Hidden people');
      if (!hidden && $('#hiddenlink')) $('#hiddenlink').innerHTML = link(++count);
    };
    $('.faces').append(d);
  }
}

/* ---------- setup ---------- */
async function setup(p, me) {
  q.value = '';
  let s = await api('/api/setup'); if (me !== run) return;
  main.innerHTML = `<div class="setup">
    <section><h1>Folders</h1><p class="hint">The app looks in these folders and everything inside them. It never changes your files.</p>
      <ul id="folders"></ul><button id="addf">Add folder…</button></section>
    <section><h1>Indexing</h1><div id="run"></div><label class="check"><input type="checkbox" data-sw="auto_check"> Check for new photos when the app opens, and every 30 minutes</label></section>
    <section><h1>Quality</h1>
      <div class="opt"><label for="s-search">Search model</label><select id="s-search"><option value="standard">Standard: fast</option><option value="best">Best: more accurate, slower, 4.5 GB download</option></select></div>
      <div class="opt"><label for="s-speech">Speech in videos</label><select id="s-speech"><option value="off">Off</option><option value="standard">Standard</option><option value="better">Better: slower, 0.5 GB download</option></select></div>
      <div class="opt"><label for="s-describe">Written descriptions</label><select id="s-describe"><option value="off">Off</option><option value="videos">Videos only</option><option value="all">Photos and videos: slowest, most detail</option></select></div>
      <div class="opt" id="modelrow"><label for="s-model">Description model</label><select id="s-model"></select></div>
      <div id="ollama" class="hint"></div><div id="effect" class="hint"></div><button id="save" class="primary">Save</button></section>
    <section><h1>Clean up</h1><label class="check"><input type="checkbox" id="unreal"> Hide screenshots, memes, drawings, and graphics automatically</label>
      <p class="hint" id="unrealnote"></p>
      <label class="check"><input type="checkbox" data-sw="sort_boring"> Move everyday pictures, such as receipts and menus, to Boring</label>
      <label class="check"><input type="checkbox" data-sw="boring_in_search"> Include Boring in searches</label></section>
    <section><h1>Home and work</h1><div id="places"></div></section>
    <section id="errs"></section>
    <details><summary>Details</summary><p class="hint" id="comp"></p><pre id="log"></pre></details></div>
    <dialog id="pick"><h1>Add a folder</h1><form id="pathf"><input id="path" aria-label="Folder path" placeholder="Paste a path, or choose below" autocomplete="off" spellcheck="false"></form><div id="list"></div>
      <div class="acts"><button id="use" class="primary">Add this folder</button><button id="cancel">Cancel</button></div></dialog>`;
  const custom = (el, v) => { if (![...el.options].some(o => o.value === v)) el.add(new Option(v === 'custom' ? 'Custom (from config.toml)' : v, v)); el.value = v };
  const F = { search: $('#s-search'), speech: $('#s-speech'), describe: $('#s-describe'), story_model: $('#s-model') };
  for (const n of ['qwen3-vl:4b-instruct', 'qwen3-vl:8b-instruct']) F.story_model.add(new Option(n === 'qwen3-vl:4b-instruct' ? 'Qwen3-VL 4B: suits 8 GB graphics cards' : 'Qwen3-VL 8B: more detail, suits 12 GB or more', n));
  const fill = () => { for (const k in F) custom(F[k], s.settings[k]); changed() };
  const dirty = () => Object.keys(F).some(k => F[k].value !== s.settings[k]);
  const changed = () => {
    $('#modelrow').hidden = $('#ollama').hidden = F.describe.value === 'off'; $('#save').disabled = !dirty() || s.running;
    $('#effect').textContent = F.search.value !== s.settings.search ? 'Changing the search model analyzes everything again. Names, favorites, and keywords are kept.' : '';
  };
  for (const k in F) F[k].onchange = changed;
  const act = async (path, body = {}) => { try { s = await api('/api/setup' + path, body); if (me === run) draw(); return true } catch { return false } };
  $('#unreal').onchange = async e => {
    e.target.disabled = true; $('#unrealnote').textContent = 'Checking your pictures…';
    await act('/hide-unreal', { on: e.target.checked }); autohide = s.hide_unreal; e.target.disabled = false; draw();
  };
  main.querySelectorAll('[data-sw]').forEach(c => { c.checked = s[c.dataset.sw]; c.onchange = async () => { await act('/switch', { [c.dataset.sw]: c.checked }); toast('Saved') } });
  placesPanel($('#places'), me);
  let sig = '';
  const draw = () => {
    if (!$('#unreal').disabled) {
      $('#unreal').checked = s.hide_unreal;
      const note = s.hide_unreal ? `${s.unreal.toLocaleString()} hidden. <button class="link" id="seeun">Check them</button> and rescue any real photos. Files stay where they are.` : 'Pictures with camera or GPS details are kept, unless they’re screenshots. You can check what was hidden.';
      if ($('#unrealnote').dataset.h !== note || !$('#unrealnote').innerHTML || $('#unrealnote').textContent.startsWith('Checking')) { $('#unrealnote').innerHTML = note; $('#unrealnote').dataset.h = note; if ($('#seeun')) $('#seeun').onclick = () => { ui.kind = 'unreal'; go('') } }
    }
    const fs = JSON.stringify([s.folders, s.running]);
    if (fs !== sig) {
      sig = fs;
      $('#folders').innerHTML = s.folders.map((f, i) => `<li><span><b>${esc(f.path)}</b><small>${esc(folderNote(f))}</small></span><button data-i="${i}" ${s.running ? 'disabled' : ''}>Remove</button></li>`).join('') || '<li class="hint">No folders yet.</li>';
      $('#folders').querySelectorAll('button').forEach(b => b.onclick = () => { const f = s.folders[b.dataset.i]; if (confirm(`Remove ${f.path} from the app?\n\nYour files stay where they are. The app forgets their index, favorites, and keywords.`)) act('/folders/remove', { path: f.path }) });
    }
    const c = s.counts, pr = s.progress, last = (s.log.at(-1) || '').replace(/^\d\d:\d\d:\d\d\s+/, ''), cu = s.current;
    const left = pr && (pr.left > 5400 ? `about ${Math.round(pr.left / 3600)} hours left` : pr.left > 90 ? `about ${Math.round(pr.left / 60)} minutes left` : 'almost done');
    const title = s.running ? s.pausing ? 'Pausing…' : pr ? `${pr.step === 'Story' ? 'Writing descriptions' : 'Analyzing'}: ${pr.done.toLocaleString()} of ${pr.total.toLocaleString()}` : 'Getting ready…'
      : s.failed ? s.failed : s.paused && s.folders.length ? 'Paused. Finished photos are saved.' : !s.folders.length ? 'Add a folder to begin.' : c.waiting || !c.total ? 'Ready to start.' : 'Up to date. Start again to check for new photos.';
    const html = `<p class="now">${esc(title)}</p>${s.running ? `<progress ${pr ? `value="${pr.done}" max="${pr.total}"` : ''}></progress><p class="hint">${pr ? left : esc(last)}${cu ? `<br>Working on ${esc(cu.name)}${cu.seconds > 20 ? ` for ${cu.seconds < 90 ? Math.round(cu.seconds / 5) * 5 + ' seconds' : Math.round(cu.seconds / 60) + ' minutes'}. Long videos take a while` : ''}` : ''}</p>` : s.failed ? `<p class="hint">${esc(last)}</p>` : ''}
      <p class="hint">${c.photos.toLocaleString()} photos, ${c.videos.toLocaleString()} videos${c.waiting ? `, ${c.waiting.toLocaleString()} waiting` : ''}${c.described ? `, ${c.described.toLocaleString()} described` : ''}${c.undescribed && s.settings.describe !== 'off' ? `, ${c.undescribed.toLocaleString()} without a description` : ''}.${s.rebuild && !s.running ? ' The new search model is used the next time you start.' : ''}${s.download.length && !s.running ? ' Starting goes online once to download the models you chose. Nothing about your photos is sent.' : ''}</p>
      ${s.running ? `<button id="pause" ${s.pausing ? 'disabled' : ''}>Pause</button>` : `<button id="start" class="primary" ${s.folders.length ? '' : 'disabled'}>${s.paused || (c.waiting && c.total > c.waiting) ? 'Continue' : 'Start'}</button>`}`;
    if ($('#run').dataset.h !== html) { $('#run').innerHTML = html; $('#run').dataset.h = html; }
    if ($('#start')) $('#start').onclick = async () => { if (dirty() && !await save()) return; act('/start') };
    if ($('#pause')) $('#pause').onclick = () => act('/pause');
    const eh = s.errors.length ? `<h1>${s.errors.length} ${s.errors.length === 1 ? 'file' : 'files'} couldn’t be read</h1><ul class="errs">${s.errors.map(e => `<li>${esc(e.path)}<small>${esc(e.error)}</small></li>`).join('')}</ul><button id="retry" ${s.running ? 'disabled' : ''}>Try these again</button>` : '';
    if ($('#errs').dataset.h !== eh) { $('#errs').innerHTML = eh; $('#errs').dataset.h = eh; if ($('#retry')) $('#retry').onclick = () => act('/start', { retry: true }) }
    const lg = $('#log'), text = s.log.join('\n');
    if (lg.textContent !== text) {              // stay on the newest line, unless you scrolled up to read
      const end = lg.scrollHeight - lg.scrollTop - lg.clientHeight < 30; lg.textContent = text; if (end) lg.scrollTop = lg.scrollHeight;
    }
    changed();
    if (gotModel && !s.running) { gotModel = false; computer() }
  };
  let gotModel = false;
  const save = async () => { const ok = await act('/settings', Object.fromEntries(Object.keys(F).filter(k => F[k].value !== 'custom').map(k => [k, F[k].value]))); if (ok) { fill(); toast('Saved. Start indexing to use the new settings.'); computer() } return ok };
  $('#save').onclick = save;
  const computer = async () => {
    const c = await api('/api/setup/computer'); if (me !== run) return;
    c.models.filter(n => !/cloud$/.test(n)).forEach(n => { if (![...F.story_model.options].some(o => o.value === n)) F.story_model.add(new Option(n, n)) });
    $('#comp').textContent = `Graphics card: ${c.gpu || 'none found, so the processor is used'}. Index: ${s.index_folder}`;
    $('#ollama').innerHTML = !c.ollama ? 'Descriptions need Ollama, a free app that runs the model on this computer. Install it from ollama.com, open it, and then <button class="link" id="again">check again</button>.' : c.problem ? 'Ollama is running, but this model isn’t downloaded. <button class="link" id="getm">Download it</button>' : 'Ollama is ready.';
    if ($('#again')) $('#again').onclick = computer;
    if ($('#getm')) $('#getm').onclick = async () => { if (dirty() && !await save()) return; if (await act('/get-story-model')) gotModel = true };
  };
  const added = () => { if (s.running) toast('Folder added. Select Start again when this run finishes'); else { toast('Folder added. Looking for photos…'); act('/start') } };
  const folderNote = f => {
    const c = f.scan;
    if (!f.found) return 'Not found. Is the drive connected?';
    const cloud = c?.cloud ? `${c.cloud.toLocaleString()} more are only in the cloud. To include them, right-click the folder in File Explorer and choose “Always keep on this device”.` : '';
    if (f.items) return `${f.items.toLocaleString()} ${f.items === 1 ? 'item' : 'items'}${cloud ? '. ' + cloud : ''}`;
    if (cloud) return cloud.replace(' more', ' photos and videos');
    if (!c) return s.running ? 'Not checked yet' : 'Not checked yet. Select Start to look for photos.';
    if (c.errors.length) return `Windows couldn’t open this folder: ${c.errors[0]}`;
    if (!c.files) return 'This folder is empty. If it’s a cloud folder, check that the photos have finished syncing to this computer.';
    return `No photos or videos the app can read. Other files found: ${c.files.toLocaleString()}${c.other.length ? ` (${c.other.join(', ')})` : ''}.`;
  };
  main.querySelector('details').ontoggle = () => { $('#log').scrollTop = $('#log').scrollHeight };
  /* folder picker */
  const pick = $('#pick'); let at = '';
  const open = async path => {
    let r; try { r = await api('/api/setup/browse?path=' + encodeURIComponent(path)) } catch { return }
    at = r.path; $('#path').value = at; $('#use').disabled = !at; $('#list').replaceChildren();
    const row = (t, to) => { const b = document.createElement('button'); b.type = 'button'; b.textContent = t; b.onclick = () => open(to); $('#list').append(b) };
    if (r.parent !== null) row('‹ Up', r.parent); r.folders.forEach(f => row(f.name, f.path)); $('#list').scrollTop = 0;
  };
  $('#addf').onclick = async () => {
    const r = await api('/api/setup/pick', {}).catch(() => ({ path: null }));     // null: no system dialog here
    if (r.path === null) { pick.showModal(); return open('') }
    if (r.path && await act('/folders', { path: r.path })) { added() }
  };
  $('#path').oninput = () => { $('#use').disabled = !$('#path').value.trim() };
  $('#pathf').onsubmit = e => { e.preventDefault(); open($('#path').value.trim().replace(/^"|"$/g, '')) };
  $('#cancel').onclick = () => pick.close();
  $('#use').onclick = async () => { if (await act('/folders', { path: $('#path').value })) { pick.close(); added() } };
  fill(); draw(); computer();
  let polling = false;
  const timer = setInterval(async () => { if (polling || document.hidden) return; polling = true; try { const n = await fetch('/api/setup').then(r => r.ok ? r.json() : null); if (n && me === run) { s = n; draw() } } catch { } finally { polling = false } }, 1500);
  cleanup.push(() => clearInterval(timer));
}

/* ---------- routing ---------- */

function route() {

  cleanup.splice(0).forEach(f => f()); mini?.remove(); mini = null; const me = ++run;
  const [path, qs] = location.hash.slice(2).split('?'), p = new URLSearchParams(qs), [page, id] = path.split('/');
  if (selecting) selection(false); pickPage = {};
  $('#back').hidden = !location.hash || location.hash === '#/';
  document.querySelectorAll('nav a').forEach(a => a.classList.toggle('on', a.getAttribute('href') === '#/' + ({ item: '-', trip: 'trips', event: 'events', album: 'albums' }[page] ?? page)));
  scrollTo(0, 0);
  Promise.resolve(page === 'item' ? item(+id, p, me) : page === 'map' ? mapPage(p, me) : page === 'people' ? people(p, me) : page === 'setup' ? setup(p, me)
    : page === 'trips' ? trips(p, me) : page === 'trip' ? trip(+id, p, me) : page === 'events' ? events(p, me) : page === 'event' ? eventPage(+id, p, me)
    : page === 'albums' ? albums(p, me) : page === 'album' ? albumPage(+id, p, me) : page === 'boring' ? boring(p, me) : page === 'cleanup' ? (id === 'clocks' ? clocks(p, me) : tidy(id, p, me))
    : ['landscapes', 'pets', 'food'].includes(page) ? library(p, me, { kind: { landscapes: 'landscape', pets: 'animals', food: 'food' }[page] }) : library(p, me)).catch(e => console.error(e));
}
$('#form').onsubmit = e => { e.preventDefault(); go('', { q: q.value.trim() }) };
q.oninput = () => { if (!q.value && location.hash.includes('q=')) go('') };
$('#back').onclick = () => history.back();
addEventListener('hashchange', route);
api('/api/status').then(s => { offline = s.offline; autohide = s.hide_unreal }).finally(route);
