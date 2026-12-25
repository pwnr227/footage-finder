/* Pages for sorted pictures. Loaded before app.js, which has the shared helpers. */
const picked = new Set(); let selecting = false, pickPage = {};
const size = b => b > 1e9 ? (b / 1e9).toFixed(1) + ' GB' : b > 1e6 ? Math.round(b / 1e6) + ' MB' : Math.max(1, Math.round(b / 1e3)) + ' KB';
const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many || one + 's'}`;
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
const span = (a, b) => {
  const f = { day: 'numeric', month: 'short', year: 'numeric' }, x = when(a, f), y = when(b, f);
  return x === y ? x : when(a, { year: 'numeric' }) === when(b, { year: 'numeric' }) ? `${when(a, { day: 'numeric', month: 'short' })} – ${y}` : `${x} – ${y}`;
};
async function cards(ids) {                      // cards in the order of ids
  const out = []; for (let i = 0; i < ids.length; i += 300) out.push(...await api('/api/cards', ids.slice(i, i + 300)));
  const by = new Map(out.map(c => [c.id, c])); return ids.map(i => by.get(i)).filter(Boolean);
}
const cover = (fs, href, title, sub) => `<a class="card" href="${href}"><span class="covers n${Math.min(4, fs.length)}">${fs.slice(0, 4).map(f => `<img loading="lazy" alt="" src="/thumb/${f}">`).join('')}</span><b>${esc(title)}</b><small>${esc(sub)}</small></a>`;
const nothing = (h, t) => `<div class="empty"><h1>${h}</h1><p>${t}</p></div>`;

/* ---------- selecting several items ---------- */
function selection(on) {
  selecting = on; picked.clear(); document.body.classList.toggle('selecting', on);
  document.querySelectorAll('.tile.picked').forEach(t => t.classList.remove('picked')); selectBar();
}
function selectBar() {
  const el = $('#selbar'); el.hidden = !selecting; if (!selecting) return;
  const n = picked.size, b = (id, t) => `<button data-do="${id}" ${n ? '' : 'disabled'}>${t}</button>`;
  el.innerHTML = `<b>${n ? plural(n, 'item') + ' selected' : 'Select photos'}</b><button data-do="all">Select all shown</button>${b('album', 'Add to album')}${pickPage.album ? b('unalbum', 'Remove from album') : ''}${b('fav', 'Favorite')}${pickPage.boring ? b('interesting', 'Keep out of Boring') : b('boring', 'Move to Boring')}${b('date', 'Set date')}${b('hide', 'Hide')}${b('export', 'Copy to a folder')}<button data-do="done">Done</button>`;
}
const chosen = async (changes, text) => { await api('/api/many', { ids: [...picked], ...changes }); toast(text); selection(false); route() };
const selectActions = {
  all() { document.querySelectorAll('#main .tile[data-id]').forEach(t => { picked.add(+t.dataset.id); t.classList.add('picked') }); selectBar() },
  fav: () => chosen({ favorite: true }, 'Added to favorites'), hide: () => chosen({ hidden: true }, 'Hidden from the library'),
  boring: () => chosen({ boring: true }, 'Moved to Boring'), interesting: () => chosen({ boring: false }, 'Back in the library'),
  async date() { if (await setDate([...picked])) { selection(false); route() } },
  album: () => addToAlbum([...picked], () => selection(false)),
  async unalbum() { await api('/api/albums/' + pickPage.album, { remove: [...picked] }); selection(false); route() },
  export: () => copyOut([...picked], 'Footage Finder photos'), done: () => selection(false),
};
document.addEventListener('click', e => {
  const act = e.target.closest?.('#selbar [data-do]'); if (act) return selectActions[act.dataset.do]();
  const t = selecting && e.target.closest?.('#main .tile[data-id]'); if (!t) return;
  e.preventDefault(); e.stopPropagation(); const id = +t.dataset.id, on = !picked.has(id);
  on ? picked.add(id) : picked.delete(id); document.querySelectorAll(`#main .tile[data-id="${id}"]`).forEach(x => x.classList.toggle('picked', on)); selectBar();
}, true);

async function setDate(ids, taken) {
  const d = await askText(ids.length > 1 ? `When were these ${ids.length} taken?` : 'When was this taken?', taken == null ? '' : new Date(taken * 1000).toISOString().slice(0, 10), 'date'); if (!d) return false;
  await api('/api/many', { ids, date: d }); toast('Date saved'); return true;
}
const askText = (title, value = '', type = 'text') => new Promise(done => {
  const d = $('#ask'); let out = null;
  d.innerHTML = `<h1>${esc(title)}</h1><form method="dialog"><input name="n" type="${type}" value="${esc(value)}" aria-label="${esc(title)}" autocomplete="off"><button class="primary">OK</button></form><p><button class="link" data-x>Cancel</button></p>`;
  d.querySelector('form').onsubmit = e => { out = e.target.n.value.trim() || null }; d.querySelector('[data-x]').onclick = () => d.close();
  d.addEventListener('close', () => done(out), { once: true }); d.showModal(); if (type === 'text') d.querySelector('input').select();
});
async function addToAlbum(ids, done) {
  const d = $('#ask'), as = await api('/api/albums');
  d.innerHTML = `<h1>Add ${plural(ids.length, 'item')} to an album</h1><form method="dialog"><input name="n" placeholder="New album name" aria-label="New album name" autocomplete="off"><button class="primary">Create</button></form><div class="list">${as.map(a => `<button data-a="${a.id}">${esc(a.name)} <small>${a.count}</small></button>`).join('')}</div><button class="link" data-x>Cancel</button>`;
  const add = async (aid, name) => { await api('/api/albums/' + aid, { add: ids }); d.close(); toast(`Added to ${name}`); done?.() };
  d.querySelector('form').onsubmit = async e => { e.preventDefault(); const n = e.target.n.value.trim(); if (n) add((await api('/api/albums', { name: n })).id, n) };
  d.querySelectorAll('[data-a]').forEach(b => b.onclick = () => add(+b.dataset.a, as.find(a => a.id === +b.dataset.a).name));
  d.querySelector('[data-x]').onclick = () => d.close(); d.showModal();
}
async function copyOut(ids, name) {
  if (!ids.length) return;
  let { path } = await api('/api/setup/pick', {}); if (path === '') return;
  if (path === null) path = await askText('Copy to which folder? Enter its full path'); if (!path) return;
  let s = await api('/api/setup/export', { ids, name, path });
  while (s.running) { toast(`Copying ${s.done} of ${s.total}…`); await new Promise(r => setTimeout(r, 700)); s = await api('/api/setup/export') }
  toast(s.failed.length ? `Copied, but ${plural(s.failed.length, 'file')} failed: ${s.failed[0]}` : `Copied ${plural(s.done, 'file')} to ${s.folder}`); selection(false);
}
async function showInFolder(id) { await api('/api/setup/show/' + id, {}) }

/* ---------- vacations ---------- */
async function trips(p, me) {
  const ts = await api('/api/trips'); if (me !== run) return;
  if (!ts.length) return main.innerHTML = nothing('No vacations found yet', 'A vacation is at least two days of photos, away from home. The app uses photo locations, so trips without any GPS photos can’t be found. In <a class="link" href="#/setup">Setup</a>, check that your home is right.');
  const areas = new Map(); ts.forEach(t => areas.set(t.area, [...(areas.get(t.area) || []), t]));
  main.innerHTML = `<p class="hint">${plural(ts.length, 'trip')} in ${plural(areas.size, 'place')}, found from dates and locations.</p>` + [...areas].map(([a, l]) => `<h2 class="big">${esc(a)}</h2><div class="cards">${l.map(t => cover(t.covers, '#/trip/' + t.id, t.title, `${span(t.start, t.end)} · ${plural(t.count, 'item')}`)).join('')}</div>`).join('');
}
async function trip(id, p, me) {
  const t = await api('/api/trips/' + id); if (me !== run) return;
  const all = t.sections.flatMap(s => s.ids);
  main.innerHTML = `<div class="title"><input value="${esc(t.title)}" aria-label="Trip name"><span class="hint">${span(t.start, t.end)} · ${plural(all.length, 'item')}</span><button data-sel>Select</button><button data-out>Copy to a folder</button><button data-no>Not a vacation</button></div>
    ${t.highlights.length ? '<h2 class="big">Best of this trip</h2><div data-best></div><p><button class="link" data-alb>Save these as an album</button></p>' : ''}
    ${t.sections.map((s, i) => `<h2 class="big">${esc(s.name)} <small>${s.ids.length}</small></h2><div data-s="${i}"></div>${s.ids.length > 60 ? `<button class="link" data-all="${i}">Show all ${s.ids.length}</button>` : ''}`).join('')}`;
  const name = main.querySelector('.title input'); name.onkeydown = e => e.key === 'Enter' && name.blur();
  name.onchange = async () => { await api('/api/trips/' + id, { name: name.value }); toast('Saved') };
  main.querySelector('[data-sel]').onclick = () => selection(true); main.querySelector('[data-out]').onclick = () => copyOut(all, t.title);
  main.querySelector('[data-no]').onclick = async () => { if (confirm('Remove this from Vacations? The photos stay in your library.')) { await api('/api/trips/' + id, { dismissed: true }); location.hash = '#/trips' } };
  if (t.highlights.length) main.querySelector('[data-alb]').onclick = async () => { const a = await api('/api/albums', { name: 'Best of ' + name.value }); await api('/api/albums/' + a.id, { add: t.highlights }); toast('Album saved') };
  const show = async (el, ids, h) => { const c = await cards(ids); if (me === run) grid(el, c, h ? { height: h } : {}) };
  if (t.highlights.length) await show(main.querySelector('[data-best]'), t.highlights, 210);
  main.querySelectorAll('[data-all]').forEach(b => b.onclick = () => { show(main.querySelector(`[data-s="${b.dataset.all}"]`), t.sections[b.dataset.all].ids); b.remove() });
  for (const [i, s] of t.sections.entries()) { if (me !== run) return; await show(main.querySelector(`[data-s="${i}"]`), s.ids.slice(0, 60)) }
}

/* ---------- events and albums ---------- */
const eventName = e => e.name || `${cap(e.kind)}, ${when(e.start, { day: 'numeric', month: 'long', year: 'numeric' })}`;
async function events(p, me) {
  const es = await api('/api/events'); if (me !== run) return;
  if (!es.length) return main.innerHTML = nothing('No events found yet', 'Birthdays, weddings, holidays, concerts, and graduations appear here when there are several photos of one.');
  const kinds = [...new Set(es.map(e => e.kind))];
  main.innerHTML = kinds.map(k => `<h2 class="big">${{ birthday: 'Birthdays', wedding: 'Weddings', holiday: 'Holidays', concert: 'Concerts', graduation: 'Graduations' }[k]}</h2><div class="cards">${es.filter(e => e.kind === k).map(e => cover(e.covers, '#/event/' + e.id, eventName(e), `${span(e.start, e.end)} · ${plural(e.count, 'item')}`)).join('')}</div>`).join('');
}
async function eventPage(id, p, me) {
  const e = (await api('/api/events')).find(e => e.id === id); if (me !== run) return; if (!e) return go('events');
  await library(p, me, { event: id, lead: `<div class="title"><input value="${esc(eventName(e))}" aria-label="Event name"><button data-no>Not an event</button></div>` });
  const i = main.querySelector('.title input'); i.onkeydown = x => x.key === 'Enter' && i.blur(); i.onchange = async () => { await api('/api/events/' + id, { name: i.value }); toast('Saved') };
  main.querySelector('[data-no]').onclick = async () => { await api('/api/events/' + id, { dismissed: true }); location.hash = '#/events' };
}
function namedCards(el, rs, all) {           // albums, vacations, and events that match a search
  if (!rs.length) return;
  const show = all ? rs : rs.slice(0, 4), kind = { album: 'Album', trip: 'Vacation', event: 'Event' };
  el.innerHTML = `<div class="cards">${show.map(x => cover(x.covers, `#/${x.type}/${x.id}`, x.type === 'event' ? eventName(x) : x.name || x.title, `${kind[x.type]} · ${x.start ? span(x.start, x.end) + ' · ' : ''}${plural(x.count, 'item')}`)).join('')}</div>${show.length < rs.length ? `<p><button class="link">Show all ${rs.length}</button></p>` : ''}`;
  if (show.length < rs.length) el.querySelector('button').onclick = () => namedCards(el, rs, true);
}
async function albums(p, me) {
  const as = await api('/api/albums'); if (me !== run) return;
  main.innerHTML = `<p><button id="newalb" class="primary">New album</button></p>` + (as.length ? `<div class="cards">${as.map(a => cover(a.covers, '#/album/' + a.id, a.name, plural(a.count, 'item'))).join('')}</div>` : nothing('No albums yet', 'On any page with photos, choose <b>Select</b>, pick some photos, and then choose <b>Add to album</b>.'));
  $('#newalb').onclick = async () => { const n = await askText('Album name'); if (n) go('album/' + (await api('/api/albums', { name: n })).id) };
}
async function albumPage(id, p, me) {
  const a = (await api('/api/albums')).find(a => a.id === id); if (me !== run) return; if (!a) return go('albums');
  await library(p, me, { album: id, lead: `<div class="title"><input value="${esc(a.name)}" aria-label="Album name"><button data-out>Copy to a folder</button><button data-no>Delete album</button></div>` });
  const i = main.querySelector('.title input'); i.onkeydown = x => x.key === 'Enter' && i.blur(); i.onchange = async () => { await api('/api/albums/' + id, { name: i.value }); toast('Saved') };
  main.querySelector('[data-out]').onclick = async () => { const ids = []; for (;;) { const r = await api(`/api/search?album=${id}&hidden=true&limit=500&offset=${ids.length}`); ids.push(...r.items.map(x => x.id)); if (!r.items.length || ids.length >= r.total) break } copyOut(ids, i.value) };
  main.querySelector('[data-no]').onclick = async () => { if (confirm('Delete this album? The photos stay in your library.')) { await api('/api/albums/' + id, undefined, 'DELETE'); location.hash = '#/albums' } };
}

/* ---------- boring ---------- */
const DOCS = ['receipts', 'documents', 'notes and whiteboards', 'labels', 'menus'];
async function boring(p, me) {
  const [bs, s] = await Promise.all([api('/api/boring'), api('/api/status')]); if (me !== run) return;
  const why = p.get('why') || '', chip = b => `<a class="chip ${why === b.why ? 'on' : ''}" href="#/boring?why=${encodeURIComponent(b.why)}">${esc(cap(b.why))} <small>${b.n}</small></a>`;
  const docs = bs.filter(b => DOCS.includes(b.why)), rest = bs.filter(b => !DOCS.includes(b.why));
  await library(p, me, { kind: 'boring', why, lead: `<p class="hint">Everyday pictures that you probably don’t want to browse. Favorites and pictures of people you know stay in the library.</p>
    <label class="check"><input type="checkbox" id="bs" ${s.boring_in_search ? 'checked' : ''}> Include these in searches</label>
    <p class="chips"><a class="chip ${why ? '' : 'on'}" href="#/boring">Everything</a>${rest.map(chip).join('')}</p>${docs.length ? `<p class="chips"><span class="hint">Documents:</span> ${docs.map(chip).join('')}</p>` : ''}` });
  $('#bs').onchange = async e => { await api('/api/setup/switch', { boring_in_search: e.target.checked }); toast(e.target.checked ? 'Searches now include Boring' : 'Searches skip Boring') };
}

/* ---------- cleanup ---------- */
const CLEAN = { duplicates: ['Duplicates', 'The same photo or video more than once.'], similar: ['Similar shots', 'Photos taken seconds apart that show the same thing.'], bad: ['Blurry or dark', 'Photos that look blurry, very dark, or blank.'], large: ['Large videos', 'The videos that use the most space.'] };
const cleanTabs = what => `<p class="chips">${[...Object.entries(CLEAN).map(([k, [n]]) => [k, n]), ['clocks', 'Wrong camera dates']].map(([k, n]) => `<a class="chip ${k === what ? 'on' : ''}" href="#/cleanup/${k}">${n}</a>`).join('')}</p>`;
async function tidy(what, p, me) {
  what = CLEAN[what] ? what : 'duplicates';
  main.innerHTML = `${cleanTabs(what)}<p class="hint">${CLEAN[what][1]} <span id="sum">Looking…</span></p>
    <p class="hint">The app never deletes files. To delete one, choose <b>Show in folder</b>. If the folder syncs with iCloud, deleting a file there also deletes it from your phone.</p><div id="out"></div><button id="next" hidden>Show more</button>`;
  let n = 0;
  const more = async () => {
    const r = await api(`/api/cleanup/${what}?offset=${n}&limit=${r0}`); if (me !== run) return;
    $('#sum').textContent = r.total ? `${plural(r.total, r.groups ? 'group' : 'item')}, ${size(r.bytes)}${r.groups ? ' in extra copies' : ''}.` : 'Nothing found.';
    const got = r.groups || r.items; n += got.length; $('#next').hidden = !got.length || n >= r.total;
    const fig = (x, keep) => { const f = document.createElement('figure'); f.append(tile(x, 150)); const c = document.createElement('figcaption'); c.innerHTML = `${keep ? '<b>Suggested</b> · ' : ''}${size(x.bytes)}${x.width ? ` · ${x.width} × ${x.height}` : ''}<br><button class="link">Show in folder</button>`; c.querySelector('button').onclick = () => showInFolder(x.id); f.append(c); return f };
    if (r.groups) for (const g of got) {
      const s = document.createElement('section'); s.className = 'group'; const ids = g.items.map(x => x.id);
      g.items.forEach(x => s.append(fig(x, x.id === g.keep)));
      const d = document.createElement('div'); d.innerHTML = `<span class="hint">${what === 'similar' ? when(g.items[0].taken) : g.exact ? 'Exact copies' : 'Same photo, saved differently'}</span><br><button>Hide the others in the app</button> <button class="link">Keep all</button>`;
      const [hide, keep] = d.querySelectorAll('button');
      hide.onclick = async () => { await api('/api/many', { ids: ids.filter(i => i !== g.keep), hidden: true }); s.remove(); n--; toast('Hidden in the app. The files are still there.') };
      keep.onclick = async () => { await api('/api/many', { ids, group_ok: true }); s.remove(); n--; }; s.append(d); $('#out').append(s);
    } else {
      const s = document.createElement('section'); s.className = 'group';
      for (const x of got) { const f = fig(x); if (what === 'bad') { const b = document.createElement('button'); b.className = 'link'; b.textContent = 'Looks fine'; b.onclick = async () => { await api('/api/many', { ids: [x.id], bad_ok: true }); f.remove(); n-- }; const h = document.createElement('button'); h.className = 'link'; h.textContent = 'Hide'; h.onclick = async () => { await api('/api/many', { ids: [x.id], hidden: true }); f.remove(); n-- }; f.lastChild.append(' · ', b, ' · ', h) } s.append(f) }
      $('#out').append(s);
    }
  };
  const r0 = what === 'bad' || what === 'large' ? 60 : 25; $('#next').onclick = more; await more();
}

/* ---------- cameras with a wrong clock ---------- */
const iso = (ts, n = 16) => new Date(ts * 1000).toISOString().slice(0, n);
function shiftText(s) {
  const a = Math.abs(Math.round(s / 60)), d = a / 1440 | 0, h = (a % 1440) / 60 | 0, m = a % 60;
  const t = [d && plural(d, 'day'), h && plural(h, 'hour'), m && plural(m, 'minute')].filter(Boolean).join(', ');
  return t ? `${t} ${s > 0 ? 'later' : 'earlier'}` : 'no change';
}
async function clocks(p, me) {
  const cs = await api('/api/clocks'); if (me !== run) return;
  const c = cs.find(c => c.key === p.get('camera'));
  const fixes = c => c.fixes.map(f => `<li><span>${shiftText(f.shift)}<small>${f.lo == null && f.hi == null ? 'All photos' : `Camera dates ${f.lo == null ? 'up to' : `from ${when(f.lo, { dateStyle: 'medium' })}`}${f.hi == null ? '' : `${f.lo == null ? '' : ' to'} ${when(f.hi - 86400, { dateStyle: 'medium' })}`}`}</small></span><button data-undo="${f.id}">Undo</button></li>`).join('');
  if (!c) return main.innerHTML = cleanTabs('clocks') + `<p class="hint">If a camera’s clock was wrong, all its photos are off by the same amount. Choose the camera, and then correct one photo to fix the rest.</p>` + (cs.length ? `<div class="setup"><ul>${cs.map(c => `<li><span><a class="link" href="#/cleanup/clocks?camera=${encodeURIComponent(c.key)}">${esc(c.name)}</a><small>${plural(c.count, 'item')} · ${span(c.first, c.last)}${c.fixes.length ? ' · corrected' : c.suspect ? ' · <b>dates might be wrong</b>' : ''}</small></span></li>`).join('')}</ul></div>` : nothing('No cameras yet', 'Cameras appear here after photos are added.'));
  const all = await api('/api/clocks?camera=' + encodeURIComponent(c.key)); if (me !== run) return;
  main.innerHTML = `${cleanTabs('clocks')}<h2 class="big">${esc(c.name)} <small>${plural(all.length, 'item')}</small></h2>${c.fixes.length ? `<div class="setup"><ul>${fixes(c)}</ul></div>` : ''}
    <p class="hint">Choose a photo that you know the date of, such as a birthday or a holiday. These are the dates that the camera wrote.</p><div class="group" id="out"></div><button id="next" hidden>Show more</button>`;
  main.querySelectorAll('[data-undo]').forEach(b => b.onclick = async () => { b.disabled = true; b.textContent = 'Undoing…'; await api('/api/clocks/' + b.dataset.undo, undefined, 'DELETE'); toast('Correction removed'); route() });
  let n = 0;
  const more = async () => {
    const part = all.slice(n, n + 60), at = new Map(part), got = await cards(part.map(x => x[0])); if (me !== run) return;
    n += part.length; $('#next').hidden = n >= all.length;
    for (const x of got) {
      const f = document.createElement('figure'), t = tile(x, 150), cap = document.createElement('figcaption'); cap.textContent = when(at.get(x.id));
      t.addEventListener('click', async e => { e.preventDefault(); if (await fixClock(x.id, { ...c, clock: at.get(x.id) }, all)) route() });
      f.append(t, cap); $('#out').append(f);
    }
  };
  $('#next').onclick = more; await more();
}
async function fixClock(id, c, all) {
  all ??= await api('/api/clocks?camera=' + encodeURIComponent(c.key));
  const d = $('#ask'), day = iso(c.clock, 10); let saved = false;
  d.innerHTML = `<h1>When was this photo really taken?</h1><p class="hint">The camera says ${when(c.clock)}.</p><form class="tall"><input name="t" type="datetime-local" value="${iso(c.clock)}" required aria-label="Correct date and time">
    <label class="check"><input type="radio" name="r" value="" checked> All photos from ${esc(c.name)}</label>
    <label class="check"><input type="radio" name="r" value="1"> Only some, by the camera’s dates</label>
    <div class="range" hidden><input name="a" type="date" value="${day}" aria-label="First date"> to <input name="b" type="date" value="${day}" aria-label="Last date"></div>
    <p class="hint" data-sum></p><p class="acts"><button class="primary">Correct dates</button><button type="button" data-x>Cancel</button></p></form>`;
  const f = d.querySelector('form'), ok = f.querySelector('.primary');
  const sum = () => {
    const some = f.r.value === '1', lo = some && f.a.value ? Date.parse(f.a.value + 'T00:00Z') / 1000 : -Infinity, hi = some && f.b.value ? Date.parse(f.b.value + 'T00:00Z') / 1000 + 86400 : Infinity;
    f.querySelector('.range').hidden = !some; const n = all.filter(x => x[1] >= lo && x[1] < hi).length, right = Date.parse(f.t.value + 'Z') / 1000, inside = c.clock >= lo && c.clock < hi;
    ok.disabled = !f.t.value || !inside; f.querySelector('[data-sum]').textContent = !f.t.value ? '' : inside ? `${plural(n, 'item')}: ${shiftText(right - Math.floor(c.clock / 60) * 60)}. Your files don’t change.` : 'The dates must include the photo you chose.';
  };
  f.oninput = sum; sum(); d.querySelector('[data-x]').onclick = () => d.close();
  f.onsubmit = async e => {
    e.preventDefault(); ok.disabled = true; ok.textContent = 'Correcting…'; const some = f.r.value === '1';
    try { await api('/api/clocks', { id, correct: f.t.value.slice(0, 16) + ':' + String(Math.floor(c.clock) % 60).padStart(2, '0'), start: some ? f.a.value : '', end: some ? f.b.value : '' }); saved = true; toast('Dates corrected'); d.close() }
    catch { sum(); ok.textContent = 'Correct dates' }
  };
  return new Promise(done => { d.addEventListener('close', () => done(saved), { once: true }); d.showModal() });
}

/* ---------- places, in Setup ---------- */
async function placesPanel(el, me) {
  const r = await api('/api/places'); if (me !== run) return;
  const all = r.towns.flatMap(t => t.spots), work = all.filter(x => x.workday && !x.mark && x.days >= 8), open = el.querySelector('[data-more]')?.hidden;
  const row = x => `<li class="${x.mark ? 'marked' : ''}"><span class="spot">${x.covers.map(f => `<img alt="" loading="lazy" src="/thumb/${f}">`).join('')}</span>
    <span>${x.mark?.kind === 'boring' ? `<button class="link" data-name="${x.mark.id}" title="Rename">${esc(cap(x.mark.name))}</button>` : x.mark ? '<b>Home</b>' : ''}<small>${x.items ? `${plural(x.items, 'item')} on ${plural(x.days, 'day')}${x.workday ? ' · mostly working hours' : ''}` : 'Few photos here'}</small></span>
    <span class="switch">${[['home', 'Home'], ['boring', 'Boring']].map(([k, n]) => `<button data-i="${all.indexOf(x)}" data-k="${k}" class="${x.mark?.kind === k ? 'on' : ''}" aria-pressed="${x.mark?.kind === k}">${n}</button>`).join('')}</span></li>`;
  const towns = r.towns.map((t, i) => `<div class="town" ${i > 3 && !open && !t.spots.some(x => x.mark) ? 'hidden' : ''}><h2>${esc(t.name)}</h2><ul>${t.spots.map(row).join('')}</ul></div>`), hid = towns.filter(t => t.includes('" hidden')).length;
  el.innerHTML = `<p class="hint">Turn on <b>Boring</b> for your office, and most pictures taken there move to the Boring tab. ${r.home_marked ? '' : r.home_guess ? `Home seems to be near <b>${esc(r.home_guess)}</b>. If that’s wrong, turn on <b>Home</b> for the right place.` : ''}</p>
    ${work.length ? `<p class="suggest"><span>${plural(work.length, 'place looks', 'places look')} like work.</span><button class="primary" data-work>Mark ${work.length === 1 ? 'it' : 'them'} as Boring</button></p>` : ''}
    ${all.length ? towns.join('') : '<p class="hint">Places appear here after photos with a location are indexed.</p>'}${hid ? `<button class="link" data-more>Show ${plural(hid, 'more town')}</button>` : '<span data-more hidden></span>'}`;
  const mark = async (spots, kind) => {
    el.querySelectorAll('button').forEach(b => b.disabled = true);
    try { await api('/api/places', { kind, spots: spots.map(x => ({ lat: x.lat, lon: x.lon })) }); toast(kind ? 'Saved' : 'Removed') } finally { await placesPanel(el, me) }
  };
  el.querySelectorAll('[data-k]').forEach(b => b.onclick = () => { const x = all[b.dataset.i]; mark([x], x.mark?.kind === b.dataset.k ? null : b.dataset.k) });
  el.querySelectorAll('[data-name]').forEach(b => b.onclick = async () => { const n = await askText('Rename this place', b.textContent); if (n) { await api('/api/places/' + b.dataset.name, { name: n }); placesPanel(el, me) } });
  if (work.length) el.querySelector('[data-work]').onclick = () => mark(work, 'boring');
  if (hid) el.querySelector('[data-more]').onclick = e => { el.querySelectorAll('.town').forEach(t => t.hidden = false); e.target.hidden = true };
}
