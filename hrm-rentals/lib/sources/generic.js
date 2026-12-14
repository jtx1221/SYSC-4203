'use strict';
// Generic "find the listings in this page" engine, shared by sources whose
// sites publish no API documentation (Rentals.ca, Zumper, PadMapper,
// RentFaster, landlord websites). Map-based rental sites embed their listings
// as JSON so the map can draw pins. We scan every JSON blob in the page (or a
// JSON API response) for objects shaped like a listing: Nova Scotia
// coordinates + a monthly rent + a link or id.
//
// If a site changes and nothing listing-shaped is found, the source reports a
// clear error rather than inventing data.

const { getPage } = require('../http');
const { embeddedJson, tryJson, parsePrice, parseBeds, parseBaths, num, clean, absUrl, sleep } = require('../text');

const LAT_KEYS = ['lat', 'latitude', 'Lat', 'Latitude'];
const LNG_KEYS = ['lng', 'lon', 'long', 'longitude', 'Lng', 'Lon', 'Longitude'];
const PRICE_KEYS = [
  'rent_range', 'rentRange', 'price_range', 'priceRange', 'min_price', 'minPrice', 'price_min', 'priceMin',
  'min_rent', 'minRent', 'rent', 'price', 'monthly_rent', 'monthlyRent', 'rents', 'rate', 'amount',
];
const RANGE_PRICE_KEYS = ['rent_range', 'rentRange', 'price_range', 'priceRange'];
const MAX_PRICE_KEYS = ['max_price', 'maxPrice', 'price_max', 'priceMax', 'max_rent', 'maxRent'];
const BED_KEYS = ['beds_range', 'bedsRange', 'bed_range', 'min_bedrooms', 'minBedrooms', 'bedrooms_min', 'beds', 'bedrooms', 'bedroom', 'num_beds', 'bed'];
const BATH_KEYS = ['baths_range', 'bathsRange', 'bath_range', 'min_bathrooms', 'minBathrooms', 'baths', 'bathrooms', 'num_baths', 'bath'];
const LINK_KEYS = ['url', 'path', 'link', 'permalink', 'href', 'listing_url', 'listingUrl', 'detail_url', 'detailUrl', 'pb_url', 'canonical_url'];
const NAME_KEYS = ['name', 'title', 'building_name', 'buildingName', 'headline', 'intro'];
const IMG_KEYS = ['photo', 'image', 'thumbnail', 'thumb', 'thumb2', 'image_url', 'imageUrl', 'photo_url', 'main_photo', 'picture', 'photos', 'images', 'media', 'image_ids'];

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
  const c = tryObj(o) || tryObj(o.location) || tryObj(o.coordinates) || tryObj(o.geo) || tryObj(o.position) || tryObj(o.point) || tryObj(o.address) || tryObj(o.geocode);
  // Only accept coordinates in the Nova Scotia area.
  return c && c.lat > 43 && c.lat < 47.5 && c.lng > -67 && c.lng < -59 ? c : null;
}

function minOf(v) {
  if (v == null || v === '') return null;
  if (Array.isArray(v)) {
    const ns = v.map((x) => (typeof x === 'number' ? x : parsePrice(x) ?? num(x))).filter((x) => x != null);
    return ns.length ? Math.min(...ns) : null;
  }
  if (typeof v === 'object') return minOf([v.min ?? v.from ?? v.low ?? v.amount ?? v.value]);
  return typeof v === 'number' ? v : parsePrice(v) ?? num(v);
}

function priceOf(o) {
  for (const k of PRICE_KEYS) {
    if (o[k] != null) {
      const p = minOf(o[k]);
      if (p != null && p >= 200 && p < 30000) return Math.round(p);
    }
  }
  return null;
}

function maxPriceOf(o) {
  for (const k of MAX_PRICE_KEYS) {
    const p = minOf(o[k]);
    if (p != null && p >= 200 && p < 30000) return Math.round(p);
  }
  for (const k of RANGE_PRICE_KEYS) {
    if (Array.isArray(o[k]) && o[k].length > 1) {
      const ns = o[k].map((x) => (typeof x === 'number' ? x : parsePrice(x) ?? num(x))).filter((x) => x != null);
      if (ns.length) return Math.max(...ns);
    }
  }
  return null;
}

function smallNum(o, keys) {
  for (const k of keys) {
    if (o[k] == null) continue;
    if (typeof o[k] === 'string' && /studio|bachelor/i.test(o[k])) return 0;
    const raw = o[k];
    const v = typeof raw === 'number' ? raw : typeof raw === 'string' ? num(raw) : Array.isArray(raw) ? (raw.map(num).filter((x) => x != null).sort((a, b) => a - b)[0] ?? null) : minOf(raw);
    if (v != null && v >= 0 && v < 20) return v;
  }
  return null;
}

function linkOf(o) {
  for (const k of LINK_KEYS) if (typeof o[k] === 'string' && o[k].length > 1 && !/^(javascript|mailto|tel):/i.test(o[k])) return o[k];
  return null;
}

function firstImage(o) {
  for (const k of IMG_KEYS) {
    let v = o[k];
    if (Array.isArray(v)) v = v[0];
    if (v && typeof v === 'object') v = v.url || v.src || v.href || v.large || v.medium || v.small || Object.values(v).find((x) => typeof x === 'string' && /^(https?:)?\/\//.test(x));
    if (typeof v === 'string' && /^(https?:)?\/\//.test(v)) return v.startsWith('//') ? `https:${v}` : v;
  }
  return null;
}

function looksLikeListing(o) {
  if (!o || typeof o !== 'object' || Array.isArray(o)) return false;
  if (!coordsOf(o)) return false;
  return priceOf(o) != null && (o.id != null || o.listing_id != null || o.ref_id != null || linkOf(o) != null);
}

/** Find listing-shaped objects anywhere inside arbitrary JSON. */
function findListings(root, limit = 5000) {
  const found = [];
  const seen = new Set();
  const stack = [root];
  let visited = 0;
  while (stack.length && visited++ < 400000 && found.length < limit) {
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

function toListing(o, source, base) {
  const c = coordsOf(o);
  const id = o.id ?? o.listing_id ?? o.ref_id ?? o.listingId;
  const link = linkOf(o);
  const url = absUrl(link || (id != null ? `/${id}` : '/'), base);
  const addrObj = typeof o.address === 'object' && o.address ? o.address : null;
  const address = clean(
    typeof o.address === 'string'
      ? o.address
      : addrObj
        ? [addrObj.street || addrObj.line1 || addrObj.address || addrObj.streetAddress, addrObj.city || addrObj.addressLocality].filter(Boolean).join(', ')
        : o.street_address || o.streetAddress || o.address1 || ''
  );
  const nameKey = NAME_KEYS.find((k) => typeof o[k] === 'string' && o[k].trim());
  const name = clean((nameKey && o[nameKey]) || address || 'Rental listing', 200);
  const price = priceOf(o);
  const maxPrice = maxPriceOf(o);
  const isFrom = maxPrice != null && maxPrice > price;
  const text = `${name} ${o.description || ''}`;
  return {
    source,
    id: String(id ?? url),
    url,
    title: isFrom ? `${name} (from $${price.toLocaleString('en-CA')})` : name,
    description: clean(o.description || o.summary || o.intro || '', 600),
    price,
    priceIsFrom: isFrom,
    beds: smallNum(o, BED_KEYS) ?? parseBeds(text),
    baths: smallNum(o, BATH_KEYS) ?? parseBaths(text),
    sqft: num(o.sq_feet ?? o.sqft ?? o.square_feet ?? o.squareFeet) || null,
    image: firstImage(o),
    postedAt: o.updated || o.updated_at || o.created || o.created_at || o.listed_on || o.date_posted || null,
    lat: c.lat,
    lng: c.lng,
    locPrecision: address && /^\s*\d+/.test(address) ? 'exact' : 'approx',
    locationText: address || clean(o.city || o.neighbourhood || o.neighborhood || o.community || '') || null,
    address: address || null,
  };
}

/** Parse an HTML page (string) or an already-parsed JSON value. */
function parseAny(textOrJson, source, base) {
  let blobs;
  if (typeof textOrJson === 'string') {
    const asJson = tryJson(textOrJson.trim());
    blobs = asJson !== undefined ? [asJson] : embeddedJson(textOrJson);
  } else blobs = [textOrJson];
  const map = new Map();
  for (const b of blobs) {
    for (const o of findListings(b)) {
      const l = toListing(o, source, base);
      if (l.price != null && !map.has(l.id)) map.set(l.id, l);
    }
  }
  return [...map.values()];
}

/**
 * Fetch a list of URLs (pages or JSON endpoints) and collect listings.
 * Throws only if every URL failed or nothing at all was found.
 */
async function fetchGeneric({ source, label, base, urls, delayMs = 3000, log = () => {} }) {
  const all = new Map();
  const errors = [];
  for (const u of urls) {
    try {
      const page = await getPage(u, { accept: /\/api\/|\.json/.test(u) ? 'application/json,text/html;q=0.8' : undefined });
      const found = parseAny(page.text, source, base);
      log(`[${source}] ${u}: ${found.length} listings`);
      for (const l of found) all.set(l.id, l);
    } catch (e) {
      errors.push(`${u.replace(/^https?:\/\//, '')}: ${e.message}`);
      log(`[${source}] ${u} failed: ${e.message}`);
    }
    await sleep(delayMs);
  }
  if (!all.size) {
    throw new Error(errors.length ? errors.join(' | ') : `No listing data found on ${label} (their site may load listings differently now).`);
  }
  return [...all.values()];
}

module.exports = { parseAny, findListings, toListing, coordsOf, fetchGeneric };
