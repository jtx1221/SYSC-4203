'use strict';
// Kijiji: public search result pages. Kijiji renders with Next.js and embeds
// every result (title, price, coordinates, attributes) as Apollo cache JSON in
// <script id="__NEXT_DATA__">. We read that instead of scraping markup.
//
// Location 80010 = Kijiji's "Halifax" region (City of Halifax, Dartmouth,
// Bedford, Cole Harbour, ...). Category 37 = Long Term Rentals,
// 36 = Room Rentals & Roommates. (IDs as used by the kijiji-scraper project.)

const { getPage } = require('../http');
const { scriptById, tryJson, parsePrice, parseBeds, parseBaths, num, clean, absUrl, sleep } = require('../text');

const BASE = 'https://www.kijiji.ca';
const HALIFAX_REGION = 80010;
const CATEGORIES = { long_term: 37, rooms: 36 };

function findApolloState(nextData) {
  const direct = nextData?.props?.pageProps?.__APOLLO_STATE__;
  if (direct && typeof direct === 'object') return direct;
  // Search a few levels deep in case Kijiji moves it.
  const stack = [[nextData, 0]];
  while (stack.length) {
    const [node, depth] = stack.pop();
    if (!node || typeof node !== 'object' || depth > 6) continue;
    for (const [k, v] of Object.entries(node)) {
      if ((k === '__APOLLO_STATE__' || k === 'apolloState') && v && typeof v === 'object') return v;
      if (v && typeof v === 'object') stack.push([v, depth + 1]);
    }
  }
  return null;
}

function makeDeref(state) {
  return (v) => (v && typeof v === 'object' && typeof v.__ref === 'string' ? state[v.__ref] : v);
}

function attributeMap(ad, deref) {
  const out = {};
  let attrs = deref(ad.attributes);
  if (attrs && !Array.isArray(attrs)) attrs = deref(attrs.all) || attrs.list || [];
  if (!Array.isArray(attrs)) return out;
  for (const raw of attrs) {
    const a = deref(raw);
    if (!a || typeof a !== 'object') continue;
    const name = String(a.canonicalName || a.machineKey || a.name || '').toLowerCase();
    let vals = a.canonicalValues || a.values || (a.value != null ? [a.value] : []);
    if (!Array.isArray(vals)) vals = [vals];
    if (name) out[name] = vals.map((x) => (x && typeof x === 'object' ? x.value ?? x.name : x)).filter((x) => x != null);
  }
  return out;
}

function pickAttr(attrs, re) {
  for (const [k, v] of Object.entries(attrs)) if (re.test(k) && v.length) return String(v[0]);
  return null;
}

function kijijiPrice(ad, deref) {
  const p = deref(ad.price);
  if (p == null) return null;
  if (typeof p === 'number') return p >= 10000 ? Math.round(p / 100) : p;
  if (typeof p === 'string') return parsePrice(p);
  const type = String(p.type || '').toUpperCase();
  if (type && !['FIXED', 'OBO', ''].includes(type) && p.amount == null) return null;
  const amount = num(p.amount ?? p.value);
  if (amount == null || amount <= 0) return null;
  // Kijiji stores amounts in cents (185000 = $1,850).
  const dollars = amount / 100;
  return Math.round(dollars < 100 && amount >= 100 ? amount : dollars);
}

/** Parse one Kijiji results page. Returns { listings, total, offset, limit }. */
function parseResultsPage(html) {
  const raw = scriptById(html, '__NEXT_DATA__');
  if (!raw) throw new Error('Kijiji page did not contain __NEXT_DATA__ (layout changed or blocked).');
  const next = tryJson(raw);
  if (!next) throw new Error('Kijiji __NEXT_DATA__ was not valid JSON.');
  const state = findApolloState(next);
  if (!state) throw new Error('Kijiji listing data (__APOLLO_STATE__) not found; Kijiji may have changed its site.');
  const deref = makeDeref(state);

  let pagination = null;
  for (const v of Object.values(state.ROOT_QUERY || {})) {
    const pg = v && typeof v === 'object' ? deref(v.pagination) : null;
    if (pg && pg.totalCount != null) {
      pagination = pg;
      break;
    }
  }

  const listings = [];
  for (const [key, ad] of Object.entries(state)) {
    if (!ad || typeof ad !== 'object') continue;
    const typename = String(ad.__typename || key.split(':')[0]);
    if (!/listing$/i.test(typename) || /price|location|attribute/i.test(typename)) continue;
    if (!ad.id || !ad.url || !ad.title) continue;

    const attrs = attributeMap(ad, deref);
    const loc = deref(ad.location) || {};
    const coords = deref(loc.coordinates) || loc;
    const lat = num(coords.latitude ?? coords.lat);
    const lng = num(coords.longitude ?? coords.lng ?? coords.lon);
    const address = clean(loc.address || '');
    const locationText = clean([loc.name, address].filter(Boolean).join(' — ')) || null;

    const text = `${ad.title} ${ad.description || ''}`;
    let beds = num(pickAttr(attrs, /bedroom/));
    if (beds == null) {
      const b = pickAttr(attrs, /bedroom/);
      beds = b && /bachelor|studio/i.test(b) ? 0 : parseBeds(text);
    }
    let baths = num(pickAttr(attrs, /bathroom/));
    if (baths != null && baths >= 10) baths = baths / 10; // Kijiji encodes 1.5 baths as "15"
    if (baths == null) baths = parseBaths(text);
    const sqft = num(pickAttr(attrs, /area|sqft|size/));
    const images = ad.imageUrls || ad.images || [];
    const image = typeof ad.imageUrl === 'string' ? ad.imageUrl : typeof images[0] === 'string' ? images[0] : images[0]?.url || null;

    listings.push({
      source: 'kijiji',
      id: String(ad.id),
      url: absUrl(ad.url, BASE),
      title: clean(ad.title, 200),
      description: clean(ad.description || '', 600),
      price: kijijiPrice(ad, deref),
      beds,
      baths,
      sqft: sqft && sqft > 50 ? sqft : null,
      image,
      postedAt: ad.activationDate || ad.sortingDate || null,
      lat,
      lng,
      // Kijiji uses the exact address when the poster gives one, otherwise a
      // general area. Treat it as exact only if the address has a street number.
      locPrecision: lat != null && lng != null ? (/^\s*\d+/.test(address) ? 'exact' : 'approx') : 'none',
      locationText: locationText || address || null,
      address: address || null,
      pets: pickAttr(attrs, /petfriendly|petsallowed|pets/),
      furnished: pickAttr(attrs, /furnished/),
      unitType: pickAttr(attrs, /unittype/),
    });
  }
  return {
    listings,
    total: pagination ? num(pagination.totalCount) : null,
    offset: pagination ? num(pagination.offset) : null,
    limit: pagination ? num(pagination.limit) : null,
  };
}

function pageUrl(firstUrl, n) {
  if (n <= 1) return firstUrl;
  const u = new URL(firstUrl);
  const parts = u.pathname.split('/');
  const last = parts.pop();
  const cleaned = parts.filter((p) => !/^page-\d+$/.test(p));
  u.pathname = [...cleaned, `page-${n}`, last].join('/');
  return u.toString();
}

async function fetchKijiji({ categories = ['long_term'], maxPages = 8, delayMs = 3000, log = () => {} } = {}) {
  const all = new Map();
  for (const cat of categories) {
    const catId = CATEGORIES[cat] ?? cat;
    // b-search.html redirects to the canonical SEO results URL.
    let first = await getPage(`${BASE}/b-search.html?categoryId=${catId}&locationId=${HALIFAX_REGION}`);
    if (/b-search\.html/.test(first.url)) {
      // No redirect happened: use the ID-based results URL, which paginates as /page-N/.
      first = await getPage(`${BASE}/b-for-rent/halifax/c${catId}l${HALIFAX_REGION}`);
    }
    let page = parseResultsPage(first.text);
    let n = 1;
    for (;;) {
      let added = 0;
      for (const l of page.listings) if (!all.has(l.id)) (all.set(l.id, l), added++);
      log(`[kijiji] category ${catId} page ${n}: ${page.listings.length} listings (${added} new)`);
      const done =
        added === 0 ||
        n >= maxPages ||
        (page.total != null && page.offset != null && page.limit != null && page.offset + page.limit >= page.total);
      if (done) break;
      n++;
      await sleep(delayMs + Math.random() * 1500);
      page = parseResultsPage((await getPage(pageUrl(first.url, n))).text);
    }
    await sleep(delayMs);
  }
  return [...all.values()];
}

module.exports = { fetchKijiji, parseResultsPage, pageUrl, HALIFAX_REGION, CATEGORIES };
