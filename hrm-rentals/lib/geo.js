'use strict';
// Geography for Halifax Regional Municipality (HRM):
//  - the official municipal boundary (downloaded once from OpenStreetMap and
//    cached), with point-in-polygon tests
//  - community labels (nearest known community centre)
//  - free-text geocoding through OpenStreetMap Nominatim (rate limited,
//    cached on disk) for listings that only give an address or area name.

const fs = require('fs');
const path = require('path');
const { sleep } = require('./text');

// Generous rectangle around HRM. Only used as a coarse pre-check and as a
// clearly-flagged fallback if the real boundary cannot be downloaded.
const HRM_BBOX = { minLat: 44.4, maxLat: 45.3, minLng: -64.15, maxLng: -62.0 };
// Geocoder search area: all of mainland Nova Scotia around HRM.
const NS_VIEWBOX = '-64.6,45.5,-61.8,44.3';

// Sanity points used to validate a downloaded boundary before trusting it.
const MUST_BE_INSIDE = [
  ['Downtown Halifax', 44.6488, -63.5752],
  ['Downtown Dartmouth', 44.6658, -63.5669],
  ['Bedford', 44.7325, -63.6563],
  ['Lower Sackville', 44.7756, -63.6775],
];
const MUST_BE_OUTSIDE = [
  ['Truro', 45.3656, -63.2797],
  ['Windsor', 44.9925, -64.1381],
  ['Wolfville', 45.0918, -64.3646],
  ['Moncton', 46.0878, -64.7782],
];

// Approximate centres of HRM communities / neighbourhoods. Used to label
// listings with an area name and to place listings that only say e.g.
// "Clayton Park" on the map (those are flagged as approximate locations).
const COMMUNITIES = [
  ['Downtown Halifax', 44.6476, -63.5728, ['downtown halifax', 'halifax downtown']],
  ['South End Halifax', 44.6345, -63.5795, ['south end', 'south end halifax']],
  ['North End Halifax', 44.6595, -63.5960, ['north end', 'north end halifax', 'hydrostone']],
  ['West End Halifax', 44.6455, -63.6050, ['west end', 'west end halifax', 'quinpool']],
  ['Fairview', 44.6615, -63.6300, ['fairview']],
  ['Clayton Park', 44.6585, -63.6545, ['clayton park']],
  ['Clayton Park West', 44.6520, -63.6760, ['clayton park west', 'parkland']],
  ['Rockingham / Wentworth', 44.6790, -63.6390, ['rockingham', 'wentworth estates', 'princeton']],
  ['Armdale', 44.6345, -63.6215, ['armdale', 'chebucto road']],
  ['Spryfield', 44.6115, -63.6105, ['spryfield']],
  ['Purcells Cove', 44.6125, -63.5730, ['purcells cove', "purcell's cove"]],
  ['Herring Cove', 44.5700, -63.5600, ['herring cove']],
  ['Bayers Lake', 44.6440, -63.6640, ['bayers lake']],
  ['Beechville / Lakeside', 44.6390, -63.7000, ['beechville', 'lakeside']],
  ['Timberlea', 44.6700, -63.7480, ['timberlea']],
  ['Tantallon', 44.6900, -63.8800, ['tantallon', 'upper tantallon', 'glen haven']],
  ['Hammonds Plains', 44.7250, -63.7350, ['hammonds plains', 'kingswood']],
  ['Bedford West / Larry Uteck', 44.6990, -63.6790, ['bedford west', 'larry uteck', 'bedford south', 'paper mill lake']],
  ['Bedford', 44.7300, -63.6560, ['bedford']],
  ['Lower Sackville', 44.7720, -63.6780, ['lower sackville', 'sackville']],
  ['Middle Sackville', 44.7930, -63.7100, ['middle sackville', 'upper sackville']],
  ['Beaver Bank', 44.8350, -63.6900, ['beaver bank', 'beaverbank']],
  ['Windsor Junction', 44.8020, -63.6370, ['windsor junction']],
  ['Fall River', 44.8160, -63.6120, ['fall river']],
  ['Waverley', 44.7840, -63.6010, ['waverley']],
  ['Wellington / Grand Lake', 44.8700, -63.6080, ['wellington', 'grand lake', 'oakfield']],
  ['Downtown Dartmouth', 44.6665, -63.5680, ['downtown dartmouth', 'dartmouth downtown', 'alderney']],
  ['North Dartmouth', 44.6910, -63.5530, ['north dartmouth', 'dartmouth north', 'highfield park']],
  ['Burnside / Dartmouth Crossing', 44.7050, -63.5800, ['burnside', 'dartmouth crossing']],
  ['Woodside', 44.6500, -63.5450, ['woodside']],
  ['Southdale / Manor Park', 44.6610, -63.5500, ['southdale', 'manor park']],
  ['Woodlawn / Portland Estates', 44.6720, -63.5170, ['woodlawn', 'portland estates', 'portland hills']],
  ['Westphal / Montague', 44.6850, -63.4980, ['westphal', 'montague']],
  ['Dartmouth', 44.6710, -63.5450, ['dartmouth']],
  ['Cole Harbour', 44.6720, -63.4800, ['cole harbour']],
  ['Eastern Passage', 44.6110, -63.4900, ['eastern passage']],
  ['Lawrencetown', 44.6550, -63.3500, ['lawrencetown', 'east lawrencetown']],
  ['Porters Lake', 44.7400, -63.3000, ['porters lake', "porter's lake"]],
  ['Musquodoboit Harbour', 44.7920, -63.1500, ['musquodoboit harbour']],
  ['Sambro', 44.4800, -63.6000, ['sambro']],
  ['Halifax', 44.6488, -63.5752, ['halifax', 'city of halifax', 'halifax regional municipality', 'hrm', 'halifax peninsula', 'peninsula']],
];

// Places inside the coarse HRM_BBOX that are NOT in HRM. Used only in the
// fallback mode (when the real boundary is unavailable).
const NOT_HRM_NAMES = [
  'windsor', 'falmouth', 'hantsport', 'elmsdale', 'lantz', 'milford', 'mount uniacke', 'shubenacadie',
  'chester', 'hubbards', 'stewiacke', 'truro', 'wolfville', 'kentville', 'mahone bay', 'lunenburg',
  'bridgewater', 'brooklyn', 'nine mile river',
];

function haversineKm(lat1, lng1, lat2, lng2) {
  const R = 6371;
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLng = toRad(lng2 - lng1);
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}

function inBbox(lat, lng, b = HRM_BBOX) {
  return lat >= b.minLat && lat <= b.maxLat && lng >= b.minLng && lng <= b.maxLng;
}

function validCoord(lat, lng) {
  return Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180 && !(lat === 0 && lng === 0);
}

// Ray casting. ring = [[lng, lat], ...]
function inRing(lat, lng, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    if (yi > lat !== yj > lat && lng < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function inPolygon(lat, lng, rings) {
  if (!rings.length || !inRing(lat, lng, rings[0])) return false;
  for (let k = 1; k < rings.length; k++) if (inRing(lat, lng, rings[k])) return false; // hole
  return true;
}

function inGeometry(lat, lng, geom) {
  if (!geom) return false;
  if (geom.type === 'Polygon') return inPolygon(lat, lng, geom.coordinates);
  if (geom.type === 'MultiPolygon') return geom.coordinates.some((p) => inPolygon(lat, lng, p));
  return false;
}

function validateBoundary(geom) {
  if (!geom || (geom.type !== 'Polygon' && geom.type !== 'MultiPolygon')) return 'not a polygon';
  for (const [name, la, ln] of MUST_BE_INSIDE) if (!inGeometry(la, ln, geom)) return `${name} not inside`;
  for (const [name, la, ln] of MUST_BE_OUTSIDE) if (inGeometry(la, ln, geom)) return `${name} wrongly inside`;
  return null;
}

class Geo {
  constructor({ dataDir, userAgent, email, log = console.log, offline = false }) {
    this.dataDir = dataDir;
    this.userAgent = userAgent;
    this.email = email || '';
    this.log = log;
    this.offline = offline;
    this.boundary = null; // GeoJSON geometry
    this.boundarySource = 'none';
    this.cacheFile = path.join(dataDir, 'geocode-cache.json');
    this.boundaryFile = path.join(dataDir, 'hrm-boundary.geojson');
    this.cache = {};
    this.lastCall = 0;
    this.queue = Promise.resolve();
    try {
      this.cache = JSON.parse(fs.readFileSync(this.cacheFile, 'utf8'));
    } catch {
      this.cache = {};
    }
  }

  saveCache() {
    const tmp = this.cacheFile + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(this.cache));
    fs.renameSync(tmp, this.cacheFile);
  }

  /** Nominatim usage policy: max 1 request/second, identifying User-Agent. */
  async nominatim(pathAndQuery) {
    const run = async () => {
      const wait = this.lastCall + 1100 - Date.now();
      if (wait > 0) await sleep(wait);
      this.lastCall = Date.now();
      const sep = pathAndQuery.includes('?') ? '&' : '?';
      const url = `https://nominatim.openstreetmap.org/${pathAndQuery}${this.email ? `${sep}email=${encodeURIComponent(this.email)}` : ''}`;
      const res = await fetch(url, {
        headers: { 'User-Agent': this.userAgent, 'Accept-Language': 'en-CA,en' },
        signal: AbortSignal.timeout(20000),
      });
      if (!res.ok) throw new Error(`OpenStreetMap geocoder HTTP ${res.status}`);
      return res.json();
    };
    const p = this.queue.then(run, run);
    this.queue = p.catch(() => {});
    return p;
  }

  async loadBoundary() {
    try {
      const g = JSON.parse(fs.readFileSync(this.boundaryFile, 'utf8'));
      if (!validateBoundary(g)) {
        this.boundary = g;
        this.boundarySource = 'OpenStreetMap (cached)';
        return;
      }
    } catch {
      /* not cached yet */
    }
    if (this.offline) return;
    try {
      const fc = await this.nominatim(
        'search?q=Halifax%20Regional%20Municipality%2C%20Nova%20Scotia%2C%20Canada&format=geojson&polygon_geojson=1&polygon_threshold=0.0005&limit=10'
      );
      for (const f of fc.features || []) {
        const bad = validateBoundary(f.geometry);
        if (!bad) {
          this.boundary = f.geometry;
          this.boundarySource = 'OpenStreetMap';
          fs.writeFileSync(this.boundaryFile, JSON.stringify(f.geometry));
          this.log('[geo] HRM boundary downloaded and validated');
          return;
        }
      }
      this.log('[geo] Could not find a valid HRM boundary polygon; using approximate fallback');
    } catch (e) {
      this.log(`[geo] Boundary download failed (${e.cause?.code || e.message}); using approximate fallback for now`);
    }
  }

  /** true / false, or null when unknown (no coordinates). */
  inHRM(lat, lng, text = '') {
    if (!validCoord(lat, lng)) return null;
    if (!inBbox(lat, lng)) return false;
    if (this.boundary) return inGeometry(lat, lng, this.boundary);
    // Fallback: rectangle minus known non-HRM towns named in the text.
    const t = String(text).toLowerCase();
    const notStreet = '(?!\\s+(?:st|street|rd|road|ave|avenue|dr|drive|junction|ct|court|lane|ln|cres|crescent|blvd|terrace|way|place|pl)\\b)';
    if (NOT_HRM_NAMES.some((n) => new RegExp(`\\b${n}\\b${notStreet}`).test(t))) return false;
    return true;
  }

  /** Nearest community label (within 6 km), otherwise "Rural HRM". */
  areaFor(lat, lng) {
    if (!validCoord(lat, lng)) return null;
    let best = null;
    let bestD = Infinity;
    for (const [name, la, ln] of COMMUNITIES) {
      if (name === 'Halifax' || name === 'Dartmouth') continue; // generic labels; prefer specific ones
      const d = haversineKm(lat, lng, la, ln);
      if (d < bestD) {
        bestD = d;
        best = name;
      }
    }
    return bestD <= 6 ? best : 'Rural HRM';
  }

  /** Match free text against known community names (no network). */
  communityFromText(text) {
    if (!text) return null;
    const t = ` ${String(text).toLowerCase().replace(/[^a-z' ]+/g, ' ').replace(/\s+/g, ' ')} `;
    let best = null;
    for (const c of COMMUNITIES) {
      for (const alias of c[3]) {
        if (t.includes(` ${alias} `) && (!best || alias.length > best.alias.length)) best = { name: c[0], lat: c[1], lng: c[2], alias };
      }
    }
    return best;
  }

  /**
   * Geocode free text. Returns { lat, lng, precision: 'exact'|'approx' } or null.
   * Street-level / building matches are 'exact'; anything coarser is 'approx'.
   */
  async geocode(text) {
    const q = String(text || '').replace(/\s+/g, ' ').trim();
    if (q.length < 3) return null;
    const key = q.toLowerCase();
    if (key in this.cache) return this.cache[key];
    // Bare community names never need the network.
    const comm = this.communityFromText(q);
    const looksLikeAddress = /\d+\s+[a-z]/i.test(q) || /\b[A-Z]\d[A-Z]\s?\d[A-Z]\d\b/i.test(q);
    if (comm && !looksLikeAddress) {
      const r = { lat: comm.lat, lng: comm.lng, precision: 'approx' };
      this.cache[key] = r;
      return r;
    }
    if (this.offline) return comm ? { lat: comm.lat, lng: comm.lng, precision: 'approx' } : null;
    let result = null;
    try {
      const query = /nova scotia|\bns\b/i.test(q) ? q : `${q}, Nova Scotia`;
      const arr = await this.nominatim(
        `search?q=${encodeURIComponent(query)}&format=jsonv2&limit=1&countrycodes=ca&viewbox=${NS_VIEWBOX}&bounded=1`
      );
      if (Array.isArray(arr) && arr[0]) {
        const lat = parseFloat(arr[0].lat);
        const lng = parseFloat(arr[0].lon);
        if (validCoord(lat, lng)) result = { lat, lng, precision: arr[0].place_rank >= 28 && looksLikeAddress ? 'exact' : 'approx' };
      }
      if (!result && comm) result = { lat: comm.lat, lng: comm.lng, precision: 'approx' };
      this.cache[key] = result; // cache misses too, so we don't hammer the service
      this.saveCache();
    } catch (e) {
      this.log(`[geo] geocode failed for "${q}": ${e.message}`);
      return comm ? { lat: comm.lat, lng: comm.lng, precision: 'approx' } : null; // transient: don't cache
    }
    return result;
  }
}

module.exports = { Geo, COMMUNITIES, HRM_BBOX, haversineKm, inGeometry, validateBoundary, validCoord, inBbox };
