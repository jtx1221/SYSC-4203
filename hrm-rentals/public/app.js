/* HRM Rentals front end. Plain JS + Leaflet. */
(function () {
  'use strict';

  const SOURCE_COLORS = {
    kijiji: '#6b3fa0', craigslist: '#1f7a4d', rentalsca: '#d9480f', zumper: '#c2255c', padmapper: '#0c8599',
    rentfaster: '#b08800', landlords: '#7c4a1e', facebook: '#1864d8', fbgroups: '#4263eb', manual: '#475467',
  };
  const HRM_CENTER = [44.6700, -63.6000];
  const LS = {
    get(k, d) { try { const v = localStorage.getItem('hrm.' + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('hrm.' + k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  const DEFAULT_FILTERS = {
    q: '', min: '', max: '', beds: [], baths: '', area: '', sources: null, ref: '', customRef: null, km: '',
    hrm: true, unknown: true, noapprox: false, newOnly: false, fav: false, hidden: false, inview: true, sort: 'new',
  };
  let filters = Object.assign({}, DEFAULT_FILTERS, LS.get('filters', {}));
  const favs = new Set(LS.get('favs', []));
  const hidden = new Set(LS.get('hidden', []));
  const seen = new Set(LS.get('seen', []));
  const lastVisit = LS.get('lastVisit', null);
  setTimeout(() => LS.set('lastVisit', new Date().toISOString()), 15000);

  let data = { listings: [], sources: {} };
  let byKey = new Map();
  let markers = new Map();
  let pickingRef = false;
  let refMarker = null;

  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const safeUrl = (u) => (typeof u === 'string' && /^https?:\/\//i.test(u) ? u : null);
  const money = (n) => '$' + Math.round(n).toLocaleString('en-CA');
  const bedsLabel = (b) => (b == null ? null : b === 0 ? 'Studio' : `${b} bd`);
  const bathsLabel = (b) => (b == null ? null : `${b} ba`);
  const srcLabel = (s) => (data.sources[s] && data.sources[s].label) || s;

  function timeAgo(iso) {
    const t = Date.parse(iso);
    if (!t) return '';
    const s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m ago`;
    if (s < 86400) return `${Math.round(s / 3600)}h ago`;
    if (s < 86400 * 30) return `${Math.round(s / 86400)}d ago`;
    return new Date(t).toLocaleDateString('en-CA', { month: 'short', day: 'numeric' });
  }
  function km(a, b, c, d) {
    const r = (x) => (x * Math.PI) / 180;
    const h = Math.sin(r(c - a) / 2) ** 2 + Math.cos(r(a)) * Math.cos(r(c)) * Math.sin(r(d - b) / 2) ** 2;
    return 12742 * Math.asin(Math.min(1, Math.sqrt(h)));
  }
  const hasLoc = (l) => typeof l.lat === 'number' && typeof l.lng === 'number';
  const isNew = (l) => lastVisit && Date.parse(l.firstSeen) > Date.parse(lastVisit);

  // ------------------------------------------------------------------ map
  const savedView = LS.get('view', null);
  const map = L.map('map', { zoomControl: true }).setView(savedView && Array.isArray(savedView.c) ? savedView.c : HRM_CENTER, savedView && savedView.z ? savedView.z : 12);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  const cluster = L.markerClusterGroup({
    showCoverageOnHover: false,
    maxClusterRadius: (z) => (z >= 15 ? 45 : 85),
    spiderfyOnMaxZoom: true,
    disableClusteringAtZoom: 17,
    iconCreateFunction(c) {
      const ms = c.getAllChildMarkers();
      const prices = ms.map((m) => m.options.price).filter((p) => p != null).sort((a, b) => a - b);
      const n = ms.length;
      const sub = prices.length ? `<small>from ${money(prices[0])}</small>` : '';
      return L.divIcon({ html: `<div class="cluster">${n} listings${sub}</div>`, className: 'pin-wrap', iconSize: [0, 0] });
    },
  });
  map.addLayer(cluster);

  fetch('/api/boundary').then((r) => r.json()).then((g) => {
    if (g && g.geometry) {
      L.geoJSON(g, { interactive: false, style: { color: '#0b6e4f', weight: 2, dashArray: '6 5', fill: true, fillOpacity: 0.025 } }).addTo(map);
    }
  }).catch(() => {});

  map.on('moveend', () => {
    LS.set('view', { c: [map.getCenter().lat, map.getCenter().lng], z: map.getZoom() });
    if (filters.inview) renderList();
  });
  map.on('click', (e) => {
    if (!pickingRef) return;
    pickingRef = false;
    map.getContainer().style.cursor = '';
    filters.customRef = [e.latlng.lat, e.latlng.lng];
    filters.ref = 'custom';
    $('#f-ref').value = 'custom';
    saveFilters();
    drawRef();
    render();
  });

  function refPoint() {
    if (filters.ref === 'custom') return filters.customRef;
    if (!filters.ref) return null;
    const [a, b] = filters.ref.split(',').map(Number);
    return Number.isFinite(a) && Number.isFinite(b) ? [a, b] : null;
  }
  function drawRef() {
    if (refMarker) { map.removeLayer(refMarker); refMarker = null; }
    const p = refPoint();
    if (!p) return;
    refMarker = L.marker(p, { icon: L.divIcon({ className: 'pin-wrap', html: '<div class="ref-pin" title="Your reference point">📍</div>', iconSize: [0, 0] }), zIndexOffset: 2000, interactive: false }).addTo(map);
  }

  // ------------------------------------------------------------- filtering
  function matches(l, { ignoreView = false } = {}) {
    if (!filters.hidden && hidden.has(l.key)) return false;
    if (filters.fav && !favs.has(l.key)) return false;
    if (filters.sources && !filters.sources.includes(l.source)) return false;
    if (filters.hrm && l.inHRM === false) return false;
    if (filters.noapprox && l.locPrecision !== 'exact') return false;
    if (filters.newOnly && !isNew(l)) return false;
    const min = Number(filters.min) || 0;
    const max = Number(filters.max) || 0;
    if (l.price == null) { if ((min || max) && !filters.unknown) return false; }
    else { if (min && l.price < min) return false; if (max && l.price > max) return false; }
    if (filters.beds.length) {
      if (l.beds == null) { if (!filters.unknown) return false; }
      else if (!filters.beds.some((b) => (b === 4 ? l.beds >= 4 : Math.floor(l.beds) === b))) return false;
    }
    if (filters.baths) {
      if (l.baths == null) { if (!filters.unknown) return false; }
      else if (l.baths < Number(filters.baths)) return false;
    }
    if (filters.area && l.area !== filters.area) return false;
    const ref = refPoint();
    if (ref && Number(filters.km) > 0) {
      if (!hasLoc(l) || km(ref[0], ref[1], l.lat, l.lng) > Number(filters.km)) return false;
    }
    if (filters.q) {
      const hay = `${l.title} ${l.description || ''} ${l.locationText || ''} ${l.area || ''} ${l.unitType || ''}`.toLowerCase();
      if (!filters.q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => hay.includes(w))) return false;
    }
    if (!ignoreView && filters.inview) {
      if (!hasLoc(l) || !map.getBounds().contains([l.lat, l.lng])) return false;
    }
    return true;
  }

  function sortList(arr) {
    const ref = refPoint();
    const by = {
      new: (a, b) => (Date.parse(b.postedAt || b.firstSeen) || 0) - (Date.parse(a.postedAt || a.firstSeen) || 0),
      'price-asc': (a, b) => (a.price ?? 1e9) - (b.price ?? 1e9),
      'price-desc': (a, b) => (b.price ?? -1) - (a.price ?? -1),
      dist: (a, b) => (ref ? (hasLoc(a) ? km(ref[0], ref[1], a.lat, a.lng) : 1e9) - (hasLoc(b) ? km(ref[0], ref[1], b.lat, b.lng) : 1e9) : 0),
    }[filters.sort] || (() => 0);
    return arr.sort(by);
  }

  // ------------------------------------------------------------ rendering
  function pinHtml(l) {
    const cls = ['pin', 'p-' + l.source];
    if (l.locPrecision !== 'exact') cls.push('approx');
    if (favs.has(l.key)) cls.push('fav');
    if (seen.has(l.key)) cls.push('seen');
    const label = l.price != null ? money(l.price) : (bedsLabel(l.beds) || '?');
    return `<div class="${cls.join(' ')}" data-key="${esc(l.key)}">${esc(label)}</div>`;
  }

  function renderMarkers(list) {
    cluster.clearLayers();
    markers = new Map();
    const ms = [];
    for (const l of list) {
      if (!hasLoc(l)) continue;
      const m = L.marker([l.lat, l.lng], {
        icon: L.divIcon({ className: 'pin-wrap', html: pinHtml(l), iconSize: [0, 0] }),
        price: l.price,
        keyboard: false,
        riseOnHover: true,
      });
      m.bindPopup(() => popupHtml(l), { maxWidth: 290, autoPanPadding: [30, 30] });
      m.on('popupopen', () => { markSeen(l.key); highlight(l.key, true); });
      m.on('mouseover', () => highlight(l.key, false));
      m.on('mouseout', () => unhighlight());
      markers.set(l.key, m);
      ms.push(m);
    }
    cluster.addLayers(ms);
  }

  function metaLine(l) {
    const ref = refPoint();
    return [bedsLabel(l.beds), bathsLabel(l.baths), l.sqft ? `${Math.round(l.sqft)} ft²` : null, l.area,
      ref && hasLoc(l) ? `${km(ref[0], ref[1], l.lat, l.lng).toFixed(1)} km away` : null].filter(Boolean).join(' · ');
  }

  function badges(l) {
    let h = `<span class="badge src-${esc(l.source)}">${esc(srcLabel(l.source))}</span>`;
    for (const o of l.alsoOn || []) {
      const u = safeUrl(o.url);
      h += u ? `<a class="badge src-${esc(o.source)}" href="${esc(u)}" target="_blank" rel="noopener noreferrer" title="Same rent, same bedrooms, within 200 m: probably the same unit">also ${esc(srcLabel(o.source))}</a>` : '';
    }
    if (isNew(l)) h += '<span class="badge new">NEW</span>';
    if (l.locPrecision === 'approx') h += '<span class="badge soft" title="Exact address not given; pin shows the general area">≈ location</span>';
    if (l.locPrecision === 'none') h += '<span class="badge soft">no map location</span>';
    if (l.inHRM === false) h += '<span class="badge warn">outside HRM</span>';
    if (l.priceHistory && l.priceHistory.length) {
      const prev = l.priceHistory[l.priceHistory.length - 1].price;
      if (l.price != null && prev !== l.price) h += `<span class="badge ${l.price < prev ? 'new' : 'soft'}">${l.price < prev ? '▼' : '▲'} was ${esc(money(prev))}</span>`;
    }
    return h;
  }

  function popupHtml(l) {
    const img = safeUrl(l.image);
    const url = safeUrl(l.url);
    return `<div class="pop">
      ${img ? `<img src="${esc(img)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : ''}
      <div class="p-price">${l.price != null ? esc(money(l.price)) + '<span style="font-weight:400;font-size:12px;color:#667085"> /mo</span>' : 'Price not listed'}</div>
      <div class="p-meta">${esc(metaLine(l))}</div>
      <div class="p-title">${esc(l.title)}</div>
      <div class="p-meta">${esc(l.locationText || '')}</div>
      <div class="c-foot">${badges(l)}<span>${esc(timeAgo(l.postedAt || l.firstSeen))}</span></div>
      <div class="p-actions">
        ${url ? `<a class="open" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open on ${esc(srcLabel(l.source))} ↗</a>` : ''}
        <button type="button" data-act="fav" data-key="${esc(l.key)}">${favs.has(l.key) ? '★ Saved' : '☆ Save'}</button>
        <button type="button" data-act="hide" data-key="${esc(l.key)}">${hidden.has(l.key) ? 'Unhide' : 'Hide'}</button>
        <a href="https://www.google.com/maps/dir/?api=1&destination=${l.lat},${l.lng}" target="_blank" rel="noopener noreferrer">Directions</a>
      </div></div>`;
  }

  function cardHtml(l) {
    const img = safeUrl(l.image);
    return `<li class="card${hidden.has(l.key) ? ' hidden-l' : ''}" data-key="${esc(l.key)}">
      <div class="thumb">${img ? `<img src="${esc(img)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : '⌂'}</div>
      <div class="c-body">
        <div class="c-price">${l.price != null ? esc(money(l.price)) + '<small>/mo</small>' : '<small>Price not listed</small>'}</div>
        <div class="c-meta">${esc(metaLine(l)) || '&nbsp;'}</div>
        <div class="c-title" title="${esc(l.title)}">${esc(l.title)}</div>
        <div class="c-foot">${badges(l)}<span>${esc(timeAgo(l.postedAt || l.firstSeen))}</span></div>
      </div>
      <div class="c-actions">
        <button type="button" class="icon-btn${favs.has(l.key) ? ' fav-on' : ''}" data-act="fav" data-key="${esc(l.key)}" title="Save">${favs.has(l.key) ? '★' : '☆'}</button>
        <button type="button" class="icon-btn" data-act="hide" data-key="${esc(l.key)}" title="${hidden.has(l.key) ? 'Unhide' : 'Hide'}">${hidden.has(l.key) ? '↺' : '✕'}</button>
        ${['facebook', 'fbgroups', 'manual'].includes(l.source) ? `<button type="button" class="icon-btn" data-act="delete" data-key="${esc(l.key)}" title="Delete this imported listing">🗑</button>` : ''}
      </div></li>`;
  }

  let currentAll = [];
  function renderList() {
    const inView = sortList(currentAll.filter((l) => matches(l)));
    const LIMIT = 400;
    $('#count').textContent = inView.length.toLocaleString('en-CA');
    $('#count-label').textContent = (inView.length === 1 ? 'listing' : 'listings') + (filters.inview ? ' on the map' : '');
    $('#list').innerHTML = inView.length
      ? inView.slice(0, LIMIT).map(cardHtml).join('') + (inView.length > LIMIT ? `<li class="empty">Showing the first ${LIMIT}. Zoom in or narrow the filters to see the rest.</li>` : '')
      : `<li class="empty">${data.listings.length ? 'No listings match. Try zooming out or loosening the filters.' : 'No listings yet. Press ↻ Refresh, or import from Facebook.'}</li>`;
    const noLoc = currentAll.filter((l) => !hasLoc(l)).length;
    const note = $('#notice');
    if (filters.inview && noLoc) {
      note.hidden = false;
      note.innerHTML = `${noLoc} matching listing${noLoc === 1 ? ' has' : 's have'} no map location. <button type="button" id="show-noloc">Show all in list</button>`;
      $('#show-noloc').onclick = () => { filters.inview = false; $('#f-inview').checked = false; saveFilters(); renderList(); };
    } else note.hidden = true;
  }

  function render() {
    currentAll = data.listings.filter((l) => matches(l, { ignoreView: true }));
    renderMarkers(currentAll);
    renderList();
  }

  function highlight(key, scroll) {
    unhighlight();
    const card = document.querySelector(`.card[data-key="${CSS.escape(key)}"]`);
    if (card) { card.classList.add('hl'); if (scroll) card.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }
    const pin = document.querySelector(`.pin[data-key="${CSS.escape(key)}"]`);
    if (pin) pin.classList.add('hl');
  }
  function unhighlight() {
    document.querySelectorAll('.hl').forEach((e) => e.classList.remove('hl'));
  }

  function markSeen(key) {
    if (seen.has(key)) return;
    seen.add(key);
    LS.set('seen', [...seen].slice(-5000));
  }

  function focusListing(key) {
    const m = markers.get(key);
    const l = byKey.get(key);
    if (!m || !l) { if (l && safeUrl(l.url)) window.open(l.url, '_blank', 'noopener'); return; }
    document.body.classList.add('show-map');
    $('#toggle-view').textContent = 'Show list';
    cluster.zoomToShowLayer(m, () => m.openPopup());
  }

  // ------------------------------------------------------- list / popup actions
  function act(action, key) {
    if (action === 'fav') { favs.has(key) ? favs.delete(key) : favs.add(key); LS.set('favs', [...favs]); }
    if (action === 'hide') { hidden.has(key) ? hidden.delete(key) : hidden.add(key); LS.set('hidden', [...hidden]); map.closePopup(); }
    if (action === 'delete') {
      if (!confirm('Delete this imported listing?')) return;
      fetch('/api/listings/' + encodeURIComponent(key), { method: 'DELETE' }).then(load);
      return;
    }
    render();
  }
  // Leaflet stops clicks inside popups from bubbling, so wire popups directly.
  map.on('popupopen', (e) => {
    const el = e.popup.getElement();
    if (el && !el.dataset.wired) {
      el.dataset.wired = '1';
      el.addEventListener('click', (ev) => {
        const b = ev.target.closest('[data-act]');
        if (b) act(b.dataset.act, b.dataset.key);
      });
    }
  });
  document.addEventListener('click', (e) => {
    if (e.target.closest('.leaflet-popup')) return;
    const b = e.target.closest('[data-act]');
    if (b) { e.stopPropagation(); act(b.dataset.act, b.dataset.key); return; }
    const card = e.target.closest('.card');
    if (card && !e.target.closest('a')) focusListing(card.dataset.key);
  });
  $('#list').addEventListener('mouseover', (e) => {
    const card = e.target.closest('.card');
    if (card) { const pin = document.querySelector(`.pin[data-key="${CSS.escape(card.dataset.key)}"]`); unhighlight(); card.classList.add('hl'); if (pin) pin.classList.add('hl'); }
  });
  $('#list').addEventListener('mouseleave', unhighlight);

  // -------------------------------------------------------------- filter UI
  function saveFilters() { LS.set('filters', filters); }
  function syncFilterUI() {
    $('#f-q').value = filters.q; $('#f-min').value = filters.min; $('#f-max').value = filters.max;
    $('#f-baths').value = filters.baths; $('#f-km').value = filters.km; $('#f-sort').value = filters.sort;
    $('#f-ref').value = filters.ref || '';
    $('#f-hrm').checked = filters.hrm; $('#f-unknown').checked = filters.unknown; $('#f-noapprox').checked = filters.noapprox;
    $('#f-new').checked = filters.newOnly; $('#f-fav').checked = filters.fav; $('#f-hidden').checked = filters.hidden; $('#f-inview').checked = filters.inview;
    document.querySelectorAll('#f-beds button').forEach((b) => b.classList.toggle('on', filters.beds.includes(Number(b.dataset.v))));
  }
  function buildSourceChecks() {
    const box = $('#f-sources');
    box.innerHTML = Object.entries(data.sources).map(([k, s]) =>
      `<label><input type="checkbox" value="${esc(k)}" ${!filters.sources || filters.sources.includes(k) ? 'checked' : ''}><span class="dot" style="background:${SOURCE_COLORS[k] || '#888'}"></span>${esc(s.label)}</label>`).join('');
    box.querySelectorAll('input').forEach((i) => i.addEventListener('change', () => {
      const on = [...box.querySelectorAll('input:checked')].map((x) => x.value);
      filters.sources = on.length === box.querySelectorAll('input').length ? null : on;
      saveFilters(); render();
    }));
    $('#legend').innerHTML = Object.entries(data.sources).map(([k, s]) => `<span><span class="dot" style="background:${SOURCE_COLORS[k] || '#888'}"></span>${esc(s.label)}</span>`).join('') +
      '<span title="Dashed pin = approximate location">┅ approx. location</span>';
  }
  function buildAreas() {
    const areas = [...new Set(data.listings.map((l) => l.area).filter((a) => a && a !== 'Outside HRM'))].sort();
    const sel = $('#f-area');
    sel.innerHTML = '<option value="">All of HRM</option>' + areas.map((a) => `<option ${a === filters.area ? 'selected' : ''}>${esc(a)}</option>`).join('');
  }

  let qTimer;
  $('#f-q').addEventListener('input', (e) => { clearTimeout(qTimer); qTimer = setTimeout(() => { filters.q = e.target.value.trim(); saveFilters(); render(); }, 200); });
  [['#f-min', 'min'], ['#f-max', 'max'], ['#f-km', 'km']].forEach(([id, k]) => $(id).addEventListener('input', (e) => { filters[k] = e.target.value; saveFilters(); render(); }));
  [['#f-baths', 'baths'], ['#f-area', 'area'], ['#f-sort', 'sort']].forEach(([id, k]) => $(id).addEventListener('change', (e) => { filters[k] = e.target.value; saveFilters(); render(); }));
  [['#f-hrm', 'hrm'], ['#f-unknown', 'unknown'], ['#f-noapprox', 'noapprox'], ['#f-new', 'newOnly'], ['#f-fav', 'fav'], ['#f-hidden', 'hidden'], ['#f-inview', 'inview']]
    .forEach(([id, k]) => $(id).addEventListener('change', (e) => { filters[k] = e.target.checked; saveFilters(); render(); }));
  $('#f-beds').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    const v = Number(b.dataset.v);
    filters.beds = filters.beds.includes(v) ? filters.beds.filter((x) => x !== v) : [...filters.beds, v];
    saveFilters(); syncFilterUI(); render();
  });
  $('#f-ref').addEventListener('change', (e) => {
    filters.ref = e.target.value;
    if (filters.ref === 'custom') {
      pickingRef = true;
      map.getContainer().style.cursor = 'crosshair';
      document.body.classList.add('show-map');
      $('#notice').hidden = false;
      $('#notice').textContent = 'Click anywhere on the map to set your reference point.';
    } else {
      if (filters.ref && filters.sort === 'new') { filters.sort = 'dist'; $('#f-sort').value = 'dist'; }
      saveFilters(); drawRef(); render();
    }
  });
  $('#filters').addEventListener('submit', (e) => e.preventDefault());
  $('#btn-reset').addEventListener('click', () => { filters = Object.assign({}, DEFAULT_FILTERS, { beds: [] }); saveFilters(); syncFilterUI(); buildSourceChecks(); buildAreas(); drawRef(); render(); });

  // ------------------------------------------------------------ top bar
  $('#toggle-view').addEventListener('click', () => {
    const on = document.body.classList.toggle('show-map');
    $('#toggle-view').textContent = on ? 'Show list' : 'Show map';
    if (on) setTimeout(() => map.invalidateSize(), 50);
  });
  $('#btn-links').addEventListener('click', (e) => {
    e.stopPropagation();
    const m = $('#links-menu'); m.hidden = !m.hidden; $('#btn-links').setAttribute('aria-expanded', String(!m.hidden));
  });
  document.addEventListener('click', (e) => { if (!e.target.closest('.dropdown')) $('#links-menu').hidden = true; });

  function statusLine() {
    const n = data.listings.length;
    const upd = data.lastRefresh ? `updated ${timeAgo(data.lastRefresh)}` : 'never refreshed';
    $('#status-line').textContent = data.refreshing ? `${n} listings · refreshing… (takes a few minutes)` : `${n} listings · ${upd}`;
    const auto = Object.values(data.sources).filter((s) => s.auto && s.enabled);
    const bad = auto.filter((s) => s.lastRun && (!s.ok || s.error)).length;
    const h = $('#source-health');
    h.className = 'health ' + (!auto.some((s) => s.lastRun) ? '' : bad === 0 ? 'good' : bad < auto.length ? 'warn' : 'bad');
    $('#btn-refresh').disabled = !!data.refreshing;
    $('#btn-refresh').textContent = data.refreshing ? 'Refreshing…' : '↻ Refresh';
  }

  function renderSources() {
    $('#sources-body').innerHTML = Object.entries(data.sources).map(([k, s]) => {
      let st;
      if (!s.auto) st = s.count ? '<span class="ok">imported by you</span>' : 'manual import';
      else if (!s.enabled) st = 'disabled';
      else if (!s.lastRun) st = 'not checked yet';
      else if (s.ok && !s.error) st = '<span class="ok">✓ working</span>';
      else st = `<span class="err">⚠ ${esc(s.error || 'failed')}</span>`;
      const count = data.listings.filter((l) => l.source === k).length;
      return `<tr><td><span class="dot" style="background:${SOURCE_COLORS[k] || '#888'}"></span> ${esc(s.label)}</td><td>${st}</td><td>${count}</td><td>${s.lastRun ? esc(timeAgo(s.lastRun)) : '—'}</td></tr>`;
    }).join('');
    $('#boundary-note').textContent = data.boundary && data.boundary !== 'none'
      ? `“HRM only” uses the official municipal boundary from ${data.boundary} (shown as a dashed green outline on the map).`
      : '⚠ The HRM boundary could not be downloaded yet, so “HRM only” is using an approximate rectangle. It will retry on the next server start.';
  }
  $('#btn-sources').addEventListener('click', () => { renderSources(); $('#dlg-sources').showModal(); });

  let pollTimer = null;
  $('#btn-refresh').addEventListener('click', async () => {
    const r = await fetch('/api/refresh', { method: 'POST' }).then((x) => x.json()).catch(() => null);
    if (r && r.offline) { alert('Server is in OFFLINE mode; refresh is disabled.'); return; }
    data.refreshing = true; statusLine(); poll();
  });
  function poll() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => { await load(); if (data.refreshing) poll(); }, 4000);
  }

  // ------------------------------------------------------------ import dialog
  fetch('/api/bookmarklet').then((r) => r.json()).then((b) => { $('#bookmarklet').setAttribute('href', b.href); });
  $('#bookmarklet').addEventListener('click', (e) => { e.preventDefault(); alert('Drag this button onto your bookmarks bar, then click it while on a Facebook Marketplace page.'); });
  $('#btn-import').addEventListener('click', () => $('#dlg-import').showModal());
  document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((x) => x.classList.toggle('active', x === t));
    $('#tab-fb').hidden = t.dataset.tab !== 'fb';
    $('#tab-manual').hidden = t.dataset.tab !== 'manual';
  }));
  function result(el, msg, ok) { el.textContent = msg; el.className = 'result ' + (ok ? 'ok' : 'err'); }
  $('#btn-fb-import').addEventListener('click', async () => {
    const out = $('#fb-result');
    let parsed;
    // Accept the bookmarklet's output, or JSON pasted from an AI assistant (e.g. Muse),
    // which often wraps it in ```json fences or adds a sentence before/after.
    const raw = $('#fb-paste').value.trim().replace(/```(?:json)?/gi, '');
    const start = raw.search(/[[{]/);
    const end = Math.max(raw.lastIndexOf('}'), raw.lastIndexOf(']'));
    try { parsed = JSON.parse(raw.slice(start, end + 1)); } catch { return result(out, 'Couldn’t read that. Paste the bookmark’s output, or a JSON list of listings.', false); }
    const items = Array.isArray(parsed) ? parsed : parsed.items;
    if (!Array.isArray(items) || !items.length) return result(out, 'No listings found in the pasted text.', false);
    result(out, `Importing ${items.length}… (looking up locations)`, true);
    const r = await fetch('/api/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items }) }).then((x) => x.json()).catch((e) => ({ error: e.message }));
    if (r.error) return result(out, r.error, false);
    result(out, `✓ Imported ${r.imported} listing${r.imported === 1 ? '' : 's'}.`, true);
    $('#fb-paste').value = '';
    load();
  });
  $('#manual-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = Object.fromEntries(new FormData(e.target).entries());
    const item = { url: fd.url, title: fd.title, price: fd.price, beds: fd.beds === '' ? null : fd.beds, baths: fd.baths === '' ? null : fd.baths, address: fd.address, locationText: fd.address, description: fd.description };
    const out = $('#manual-result');
    const r = await fetch('/api/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items: [item] }) }).then((x) => x.json()).catch((er) => ({ error: er.message }));
    if (r.error || !r.imported) return result(out, r.error || 'Could not add (title or link required).', false);
    result(out, '✓ Added', true);
    e.target.reset();
    load();
  });

  // ------------------------------------------------------------------ load
  async function load() {
    try {
      data = await fetch('/api/listings').then((r) => r.json());
    } catch {
      $('#status-line').textContent = 'cannot reach the server, is it running?';
      return;
    }
    byKey = new Map(data.listings.map((l) => [l.key, l]));
    statusLine();
    buildSourceChecks();
    buildAreas();
    render();
    if ($('#dlg-sources').open) renderSources();
    if (data.refreshing) poll();
  }

  syncFilterUI();
  drawRef();
  load();
  setInterval(() => { if (!data.refreshing) load(); }, 5 * 60 * 1000);
})();
