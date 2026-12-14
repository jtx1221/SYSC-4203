'use strict';
// Rentals.ca (Canada's equivalent of rentals.com). Its city pages embed the
// listing data as JSON for the map. Rentals.ca publishes no API documentation,
// so rather than hard-code one structure we scan every embedded JSON blob for
// objects that look like listings (have coordinates + a rent/price + a link
// or id). If Rentals.ca changes its site, this reports 0 listings with an
// explanatory error instead of producing junk.

const { getPage } = require('../http');
const { embeddedJson, tryJson, parsePrice, parseBeds, parseBaths, num, clean, absUrl, sleep } = require('../text');

const BASE = 'https://rentals.ca';
const CITY_PATHS = ['halifax', 'dartmouth', 'bedford', 'lower-sackville'];

const LAT_KEYS = ['lat', 'latitude'];
const LNG_KEYS = ['lng', 'lon', 'long', 'longitude'];

function coordsOf(o) {
  const tryObj = (x) => {
    if (!x || typeof x !== 'object') return null;
    if (Array.isArray(x.coordinates) && x.coordinates.length === 2 && x.type === 'Point') {
      return { lat: num(x.coordinates[1]), lng: num(x.coordinates[0]) };
    }
    const lat = LAT_KEYS.map((k) => num(x[k])).find((v) => v != null);
    const lng = LNG_KEYS.map((k) => num(x[k])).find((v) => v != null);
    return lat != null && lng != null ? { lat, lng } : null;
  };
  const c = tryObj(o) || tryObj(o.location) || tryObj(o.coordinates) || tryObj(o.geo) || tryObj(o.position) || tryObj(o.point) || tryObj(o.address);
  // Only accept coordinates in the Nova Scotia area.
  return c && c.lat > 43 && c.lat < 47.5 && c.lng > -67 && c.lng < -59 ? c : null;
}

function minOf(v) {
  if (v == null) return null;
  if (Array.isArray(v)) {
    const ns = v.map((x) => (typeof x === 'number' ? x : parsePrice(x) ?? num(x))).filter((x) => x != null);
    return ns.length ? Math.min(...ns) : null;
  }
  if (typeof v === 'object') return minOf([v.min ?? v.from ?? v.low ?? v.amount ?? v.value]);
  return typeof v === 'number' ? v : parsePrice(v) ?? num(v);
}

function priceOf(o) {
  for (const k of ['rent_range', 'rentRange', 'price_range', 'priceRange', 'rent', 'price', 'min_rent', 'minRent', 'monthly_rent', 'monthlyRent', 'rents']) {
    if (o[k] != null) {
      const p = minOf(o[k]);
      if (p != null && p >= 100 && p < 50000) return Math.round(p);
    }
  }
  return null;
}

function rangeOf(o, keys) {
  for (const k of keys) if (o[k] != null) {
    const v = minOf(o[k]);
    if (v != null && v >= 0 && v < 20) return v;
  }
  return null;
}

function firstImage(o) {
  for (const k of ['photo', 'image', 'thumbnail', 'thumb', 'image_url', 'imageUrl', 'photos', 'images', 'media']) {
    let v = o[k];
    if (Array.isArray(v)) v = v[0];
    if (v && typeof v === 'object') v = v.url || v.src || v.href || v.large || v.medium || v.small || Object.values(v).find((x) => typeof x === 'string' && /^https?:\/\//.test(x));
    if (typeof v === 'string' && /^(https?:)?\/\//.test(v)) return v.startsWith('//') ? `https:${v}` : v;
  }
  return null;
}

function looksLikeListing(o) {
  if (!o || typeof o !== 'object' || Array.isArray(o)) return false;
  const c = coordsOf(o);
  if (!c) return false;
  const link = o.url || o.path || o.link || o.permalink;
  return priceOf(o) != null && (o.id != null || typeof link === 'string');
}

/** Find listing-shaped objects anywhere inside arbitrary JSON. */
function findListings(root, limit = 5000) {
  const found = [];
  const seen = new Set();
  const stack = [root];
  let visited = 0;
  while (stack.length && visited++ < 300000 && found.length < limit) {
    const node = stack.pop();
    if (!node || typeof node !== 'object' || seen.has(node)) continue;
    seen.add(node);
    if (looksLikeListing(node)) {
      found.push(node);
      continue;
    }
    for (const v of Array.isArray(node) ? node : Object.values(node)) if (v && typeof v === 'object') stack.push(v);
  }
  return found;
}

function toListing(o) {
  const c = coordsOf(o);
  const link = o.url || o.path || o.link || o.permalink;
  const url = absUrl(typeof link === 'string' ? link : `/${o.id}`, BASE);
  const addrObj = typeof o.address === 'object' && o.address ? o.address : null;
  const address = clean(typeof o.address === 'string' ? o.address : addrObj ? [addrObj.street || addrObj.line1 || addrObj.address, addrObj.city].filter(Boolean).join(', ') : o.street_address || '');
  const name = clean(o.name || o.title || o.building_name || address || 'Rentals.ca listing', 200);
  const price = priceOf(o);
  const text = `${name} ${o.description || ''}`;
  const beds = rangeOf(o, ['beds_range', 'bedsRange', 'bed_range', 'beds', 'bedrooms', 'bedroom', 'num_beds']) ?? parseBeds(text);
  const baths = rangeOf(o, ['baths_range', 'bathsRange', 'bath_range', 'baths', 'bathrooms', 'num_baths']) ?? parseBaths(text);
  const hasRange = ['rent_range', 'rentRange', 'price_range', 'priceRange'].some((k) => Array.isArray(o[k]) && o[k].length > 1 && o[k][0] !== o[k][1]);
  return {
    source: 'rentalsca',
    id: String(o.id ?? url),
    url,
    title: hasRange ? `${name} (from $${price.toLocaleString('en-CA')})` : name,
    description: clean(o.description || o.summary || '', 600),
    price,
    priceIsFrom: hasRange,
    beds,
    baths,
    sqft: null,
    image: firstImage(o),
    postedAt: o.updated || o.updated_at || o.created || o.created_at || null,
    lat: c.lat,
    lng: c.lng,
    locPrecision: address && /^\s*\d+/.test(address) ? 'exact' : 'approx',
    locationText: address || clean(o.city || o.neighbourhood || o.neighborhood || '') || null,
    address: address || null,
  };
}

function parseRentalsPage(textOrJson) {
  const blobs = typeof textOrJson === 'string' ? embeddedJson(textOrJson) : [textOrJson];
  const map = new Map();
  for (const b of blobs) for (const o of findListings(b)) {
    const l = toListing(o);
    if (l.price != null && !map.has(l.id)) map.set(l.id, l);
  }
  return [...map.values()];
}

async function fetchRentalsCa({ delayMs = 3000, log = () => {} } = {}) {
  const all = new Map();
  const errors = [];
  for (const p of CITY_PATHS) {
    try {
      const page = await getPage(`${BASE}/${p}`);
      let found = parseRentalsPage(page.text);
      if (!found.length && page.contentType.includes('json')) found = parseRentalsPage(tryJson(page.text));
      log(`[rentals.ca] /${p}: ${found.length} listings`);
      for (const l of found) all.set(l.id, l);
    } catch (e) {
      errors.push(`/${p}: ${e.message}`);
      log(`[rentals.ca] /${p} failed: ${e.message}`);
    }
    await sleep(delayMs);
  }
  if (!all.size) {
    throw new Error(errors.length ? errors.join(' | ') : 'No listing data found in Rentals.ca pages (their site may load listings differently now).');
  }
  return [...all.values()];
}

module.exports = { fetchRentalsCa, parseRentalsPage, findListings };
