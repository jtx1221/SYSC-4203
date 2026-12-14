'use strict';
// Craigslist Halifax: the search page ships two copies of the results that
// work without JavaScript:
//   1. <li class="cl-static-search-result"> items: URL, title, price, area
//   2. <script id="ld_searchpage_results"> JSON-LD: name, lat/lng, beds, baths
// They are in the same order. We pair them by position AND require the titles
// to match, so a coordinate is never attached to the wrong listing.

const { getPage } = require('../http');
const { scriptById, tryJson, decodeEntities, parsePrice, parseBeds, parseBaths, num, clean, sleep } = require('../text');

const BASE = 'https://halifax.craigslist.org';
const PATHS = { apartments: '/search/apa', rooms: '/search/roo' };

const norm = (s) => decodeEntities(String(s || '')).toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

function parseStatic(html) {
  const out = [];
  const re = /<li\b[^>]*class="[^"]*cl-static-search-result[^"]*"[^>]*>([\s\S]*?)<\/li>/gi;
  let m;
  while ((m = re.exec(html))) {
    const block = m[1];
    const href = /<a\b[^>]*href="([^"]+)"/i.exec(block)?.[1];
    const title = /<div\b[^>]*class="[^"]*\btitle\b[^"]*"[^>]*>([\s\S]*?)<\/div>/i.exec(block)?.[1];
    const price = /<div\b[^>]*class="[^"]*\bprice\b[^"]*"[^>]*>([\s\S]*?)<\/div>/i.exec(block)?.[1];
    const loc = /<div\b[^>]*class="[^"]*\blocation\b[^"]*"[^>]*>([\s\S]*?)<\/div>/i.exec(block)?.[1];
    if (!href) continue;
    out.push({ href: decodeEntities(href), title: clean(title), price: parsePrice(clean(price)), location: clean(loc) });
  }
  return out;
}

function parseLd(html) {
  const raw = scriptById(html, 'ld_searchpage_results');
  const data = raw ? tryJson(raw) : null;
  const items = data?.itemListElement;
  return Array.isArray(items) ? items.map((x) => x?.item || x) : [];
}

function parseSearchPage(html) {
  const stat = parseStatic(html);
  const ld = parseLd(html);
  const listings = [];
  for (let i = 0; i < stat.length; i++) {
    const s = stat[i];
    const idMatch = /\/(\d{6,})\.html/.exec(s.href);
    if (!idMatch) continue;
    const item = ld[i] && norm(ld[i].name) === norm(s.title) ? ld[i] : null;
    const addr = item?.address || {};
    const lat = num(item?.latitude ?? item?.geo?.latitude);
    const lng = num(item?.longitude ?? item?.geo?.longitude);
    const locationText = clean([s.location, addr.streetAddress, addr.addressLocality].filter(Boolean).join(', ')) || null;
    const image = Array.isArray(item?.image) ? item.image[0] : typeof item?.image === 'string' ? item.image : null;
    listings.push({
      source: 'craigslist',
      id: idMatch[1],
      url: new URL(s.href, BASE).toString(),
      title: s.title || clean(item?.name),
      description: '',
      price: s.price,
      beds: num(item?.numberOfBedrooms) ?? parseBeds(s.title),
      baths: num(item?.numberOfBathroomsTotal) ?? parseBaths(s.title),
      sqft: null,
      image,
      postedAt: null,
      lat,
      lng,
      // Craigslist coordinates come from the poster's map pin, which posters
      // may place on a nearby intersection: treat as approximate.
      locPrecision: lat != null && lng != null ? 'approx' : 'none',
      locationText,
      address: addr.streetAddress || null,
    });
  }
  return { listings, staticCount: stat.length, ldCount: ld.length };
}

async function fetchCraigslist({ categories = ['apartments'], delayMs = 3000, log = () => {} } = {}) {
  const all = new Map();
  for (const cat of categories) {
    const path = PATHS[cat];
    if (!path) continue;
    const page = await getPage(`${BASE}${path}`);
    const { listings, staticCount, ldCount } = parseSearchPage(page.text);
    if (staticCount === 0 && !/cl-static-search-result|ld_searchpage_results/.test(page.text)) {
      throw new Error('Craigslist page had no recognizable results (layout changed or blocked).');
    }
    log(`[craigslist] ${cat}: ${listings.length} listings (${ldCount} with map data)`);
    for (const l of listings) all.set(l.id, l);
    await sleep(delayMs);
  }
  return [...all.values()];
}

module.exports = { fetchCraigslist, parseSearchPage };
