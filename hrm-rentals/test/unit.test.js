'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');

const T = require('../lib/text');
const { Geo, inGeometry, validateBoundary } = require('../lib/geo');
const { parseResultsPage, pageUrl } = require('../lib/sources/kijiji');
const { parseSearchPage } = require('../lib/sources/craigslist');
const { parseRentalsPage } = require('../lib/sources/rentalsca');
const { normalizeImported, BOOKMARKLET_SOURCE, bookmarkletHref } = require('../lib/sources/imported');
const { Aggregator } = require('../lib/aggregator');
const { parseZumperPage, parsePadMapperPage } = require('../lib/sources/zumper');
const { parseRentFasterPage } = require('../lib/sources/rentfaster');
const { loadLandlords } = require('../lib/sources/landlords');
const F = require('./fixtures');

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'hrm-'));

test('price parsing', () => {
  assert.equal(T.parsePrice('$1,850/month'), 1850);
  assert.equal(T.parsePrice('CA$2,100'), 2100);
  assert.equal(T.parsePrice('$1.8k'), 1800);
  assert.equal(T.parsePrice('1450'), 1450);
  assert.equal(T.parsePrice('Please contact'), null);
  assert.equal(T.parsePrice('Free'), null);
  assert.equal(T.parsePrice(''), null);
});

test('bed / bath parsing', () => {
  assert.equal(T.parseBeds('Bright 2 bedroom near Dal'), 2);
  assert.equal(T.parseBeds('3BR house'), 3);
  assert.equal(T.parseBeds('2 beds 1 bath · Apartment'), 2);
  assert.equal(T.parseBeds('Two bedroom flat'), 2);
  assert.equal(T.parseBeds('Bachelor suite downtown'), 0);
  assert.equal(T.parseBeds('Studio apt'), 0);
  assert.equal(T.parseBeds('$1500 2 bed'), 2);
  assert.equal(T.parseBeds('Nice apartment'), null);
  assert.equal(T.parseBaths('2 beds 1.5 bath'), 1.5);
  assert.equal(T.parseBaths('2 bachelor units'), null);
});

test('embedded JSON extraction handles assignments and strings with braces', () => {
  const html = '<script>var x = 1; window.__S__ = {"a":"}{","b":[1,2,{"c":"]"}]};</script><script type="application/ld+json">{"k":1}</script>';
  const blobs = T.embeddedJson(html);
  assert.deepEqual(blobs.find((b) => b.a), { a: '}{', b: [1, 2, { c: ']' }] });
  assert.deepEqual(blobs.find((b) => b.k), { k: 1 });
});

test('Kijiji results page parsing', () => {
  const r = parseResultsPage(F.kijijiPage());
  assert.equal(r.total, 2);
  assert.equal(r.listings.length, 2);
  const a = r.listings.find((l) => l.id === '1700000001');
  assert.equal(a.price, 2150);
  assert.equal(a.beds, 2);
  assert.equal(a.baths, 1.5);
  assert.equal(a.sqft, 850);
  assert.equal(a.title, 'Bright 2 Bedroom near Dal & Quinpool');
  assert.equal(a.url, 'https://www.kijiji.ca/v-apartments-condos/city-of-halifax/bright-2-bedroom/1700000001');
  assert.equal(a.lat, 44.647);
  assert.equal(a.locPrecision, 'exact');
  const b = r.listings.find((l) => l.id === '1700000002');
  assert.equal(b.price, 1250);
  assert.equal(b.beds, 0);
  assert.equal(b.locPrecision, 'approx');
  assert.throws(() => parseResultsPage('<html>blocked</html>'), /__NEXT_DATA__/);
});

test('Kijiji pagination URLs', () => {
  const u = 'https://www.kijiji.ca/b-apartments-condos/city-of-halifax/c37l80010';
  assert.equal(pageUrl(u, 1), u);
  assert.equal(pageUrl(u, 3), 'https://www.kijiji.ca/b-apartments-condos/city-of-halifax/page-3/c37l80010');
  assert.equal(pageUrl('https://www.kijiji.ca/b-x/halifax/page-2/c37l80010?sort=dateDesc', 4), 'https://www.kijiji.ca/b-x/halifax/page-4/c37l80010?sort=dateDesc');
});

test('Craigslist parsing pairs map data only when titles match', () => {
  const { listings } = parseSearchPage(F.craigslistPage());
  assert.equal(listings.length, 2);
  const [a, b] = listings;
  assert.equal(a.id, '7800000001');
  assert.equal(a.title, '1BR on Spring Garden & parking');
  assert.equal(a.price, 1795);
  assert.equal(a.beds, 1);
  assert.equal(a.lat, 44.6425);
  assert.equal(b.id, '7800000002');
  assert.equal(b.price, 2900);
  assert.equal(b.beds, 3);
  assert.equal(b.lat, null, 'must not borrow coordinates from a different listing');
  assert.equal(b.locationText, 'Cole Harbour');
});

test('Rentals.ca generic parsing', () => {
  const ls = parseRentalsPage(F.rentalsCaPage());
  assert.equal(ls.length, 2);
  const vic = ls.find((l) => l.id === '555');
  assert.equal(vic.price, 1650);
  assert.equal(vic.priceIsFrom, true);
  assert.equal(vic.beds, 1);
  assert.equal(vic.url, 'https://rentals.ca/halifax/the-vic');
  assert.equal(vic.image, 'https://rentals.ca/img/1.jpg');
  const f = ls.find((l) => l.id === '556');
  assert.equal(f.price, 1450);
  assert.equal(f.beds, 0);
  assert.equal(f.url, 'https://rentals.ca/halifax/5550-fenwick');
});

test('geometry and HRM checks', () => {
  assert.equal(validateBoundary(F.FAKE_HRM), null);
  assert.equal(inGeometry(44.6488, -63.5752, F.FAKE_HRM), true);
  assert.equal(inGeometry(45.3656, -63.2797, F.FAKE_HRM), false);
  const multi = { type: 'MultiPolygon', coordinates: [F.FAKE_HRM.coordinates] };
  assert.equal(inGeometry(44.6488, -63.5752, multi), true);
  assert.match(validateBoundary({ type: 'Polygon', coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]] }), /not inside/);

  const geo = new Geo({ dataDir: tmp(), userAgent: 'test', offline: true, log: () => {} });
  // Fallback mode (no boundary): rectangle minus known non-HRM towns.
  assert.equal(geo.inHRM(44.65, -63.58, '1500 Windsor St, Halifax'), true, 'Windsor Street in Halifax is in HRM');
  assert.equal(geo.inHRM(44.99, -64.13, 'Windsor, NS'), false);
  assert.equal(geo.inHRM(45.36, -63.28, ''), false, 'Truro is outside the box');
  assert.equal(geo.inHRM(null, null), null);
  geo.boundary = F.FAKE_HRM;
  assert.equal(geo.inHRM(44.6488, -63.5752), true);
  assert.equal(geo.areaFor(44.6470, -63.5990), 'West End Halifax');
  assert.equal(geo.areaFor(44.6720, -63.4800), 'Cole Harbour');
  assert.equal(geo.areaFor(44.99, -62.5), 'Rural HRM');
  assert.equal(geo.communityFromText('Dartmouth Crossing area').name, 'Burnside / Dartmouth Crossing');
  assert.equal(geo.communityFromText('Bedford, NS').name, 'Bedford');
  assert.equal(geo.communityFromText('Toronto'), null);
});

test('offline geocode uses community centres and marks them approximate', async () => {
  const geo = new Geo({ dataDir: tmp(), userAgent: 'test', offline: true, log: () => {} });
  const r = await geo.geocode('Clayton Park, NS');
  assert.equal(r.precision, 'approx');
  assert.ok(Math.abs(r.lat - 44.6585) < 1e-6);
});

test('Facebook / manual import normalisation', () => {
  const fb = normalizeImported({ source: 'facebook', url: 'https://www.facebook.com/marketplace/item/123456789/?ref=search&tracking=x', price: 'CA$1,900', title: '2 beds 1 bath · Apartment', locationText: 'Halifax, NS' });
  assert.equal(fb.source, 'facebook');
  assert.equal(fb.id, '123456789');
  assert.equal(fb.url, 'https://www.facebook.com/marketplace/item/123456789/');
  assert.equal(fb.price, 1900);
  assert.equal(fb.beds, 2);
  assert.equal(fb.baths, 1);
  const m = normalizeImported({ title: 'Basement suite', price: '1200', address: '12 Main St, Dartmouth', url: 'javascript:alert(1)' });
  assert.equal(m.source, 'manual');
  assert.equal(m.url, null, 'non-http URLs are dropped');
  assert.equal(normalizeImported({}), null);
});

test('bookmarklet is valid JavaScript', () => {
  assert.doesNotThrow(() => new Function(BOOKMARKLET_SOURCE));
  const compact = decodeURIComponent(bookmarkletHref().slice('javascript:'.length));
  assert.doesNotThrow(() => new Function(compact));
});

test('aggregator: merge, HRM flagging, cross-site duplicates, stale removal, failures', async () => {
  const dir = tmp();
  let kijijiRound = 0;
  const geo = new Geo({ dataDir: dir, userAgent: 'test', offline: true, log: () => {} });
  geo.boundary = F.FAKE_HRM;
  geo.boundarySource = 'test';
  const agg = new Aggregator({
    dataDir: dir,
    geo,
    log: () => {},
    sources: ['kijiji', 'craigslist', 'rentalsca'],
    fetchers: {
      kijiji: async () => {
        kijijiRound++;
        const ls = parseResultsPage(F.kijijiPage()).listings;
        return kijijiRound === 1 ? ls : ls.filter((l) => l.id === '1700000001').map((l) => ({ ...l, price: 2050 }));
      },
      craigslist: async () => [
        { source: 'craigslist', id: '9', url: 'https://halifax.craigslist.org/apa/9.html', title: 'Same unit', price: 2150, beds: 2, lat: 44.6472, lng: -63.5992, locPrecision: 'approx' },
        { source: 'craigslist', id: '10', url: 'https://halifax.craigslist.org/apa/10.html', title: 'Truro apt', price: 1000, beds: 1, lat: 45.3656, lng: -63.2797, locPrecision: 'approx' },
        { source: 'craigslist', id: '11', url: 'https://halifax.craigslist.org/apa/11.html', title: 'Sackville', price: 1500, beds: 1, locationText: 'Lower Sackville', locPrecision: 'none', lat: null, lng: null },
      ],
      rentalsca: async () => {
        throw new Error('HTTP 403');
      },
    },
  });
  await agg.refresh();
  let snap = agg.snapshot();
  const k1 = snap.listings.find((l) => l.key === 'kijiji:1700000001');
  assert.equal(k1.inHRM, true);
  assert.deepEqual(k1.alsoOn.map((x) => x.source), ['craigslist']);
  assert.equal(snap.listings.find((l) => l.key === 'craigslist:10').inHRM, false);
  const sack = snap.listings.find((l) => l.key === 'craigslist:11');
  assert.equal(sack.area, 'Lower Sackville');
  assert.equal(sack.locPrecision, 'approx');
  assert.equal(snap.sources.rentalsca.ok, false);
  assert.match(snap.sources.rentalsca.error, /403/);
  assert.equal(snap.sources.kijiji.ok, true);

  // Second round: listing 2 vanished (but is not yet stale), listing 1 dropped its price.
  await agg.refresh();
  snap = agg.snapshot();
  assert.ok(snap.listings.find((l) => l.key === 'kijiji:1700000002'), 'kept until stale');
  const k1b = snap.listings.find((l) => l.key === 'kijiji:1700000001');
  assert.equal(k1b.price, 2050);
  assert.equal(k1b.priceHistory[0].price, 2150);
  assert.equal(k1b.alsoOn.length, 0, 'prices now differ, so no longer flagged as duplicate');

  // Make listing 2 old, refresh again: removed.
  agg.state.listings['kijiji:1700000002'].lastSeen = new Date(Date.now() - 3 * 86400000).toISOString();
  await agg.refresh();
  assert.equal(agg.snapshot().listings.find((l) => l.key === 'kijiji:1700000002'), undefined);

  // Persistence
  const again = new Aggregator({ dataDir: dir, geo, log: () => {}, fetchers: {} });
  assert.ok(again.snapshot().listings.length >= 4);

  // Imports and delete rules
  const imp = await agg.importItems([{ source: 'facebook', url: 'https://www.facebook.com/marketplace/item/42/', price: '$1,700', title: '1 bed', locationText: 'Bedford, NS' }]);
  assert.equal(imp.length, 1);
  assert.equal(imp[0].area, 'Bedford');
  const imp2 = await agg.importItems([{ source: 'facebook', url: 'https://www.facebook.com/marketplace/item/43/', price: '$1,400', title: 'Bachelor in Clayton Park', locationText: 'Halifax, NS' }]);
  assert.equal(imp2[0].area, 'Clayton Park', 'neighbourhood in title beats generic "Halifax, NS"');
  assert.equal(imp2[0].locPrecision, 'approx');
  assert.equal(agg.remove('kijiji:1700000001'), false, 'scraped listings cannot be deleted');
  assert.equal(agg.remove('facebook:42'), true);
});

test('Zumper / PadMapper parsing', () => {
  const ls = parseZumperPage(F.zumperPage());
  assert.equal(ls.length, 2, 'listing without a price is ignored');
  const a = ls.find((l) => l.id === '9001');
  assert.equal(a.source, 'zumper');
  assert.equal(a.price, 1795);
  assert.equal(a.priceIsFrom, true);
  assert.match(a.title, /Harbour View Towers \(from \$1,795\)/);
  assert.equal(a.beds, 1);
  assert.equal(a.url, 'https://www.zumper.com/apartment-buildings/p9001/harbour-view-dartmouth-ns');
  const b = ls.find((l) => l.id === '9002');
  assert.equal(b.beds, 0);
  assert.equal(b.priceIsFrom, false);
  assert.equal(parsePadMapperPage(F.zumperPage())[0].url.startsWith('https://www.padmapper.com/'), true);
});

test('RentFaster parsing (JSON response)', () => {
  const ls = parseRentFasterPage(F.rentFasterJson());
  assert.equal(ls.length, 2);
  const a = ls.find((l) => l.id === '600100');
  assert.equal(a.price, 1950);
  assert.equal(a.beds, 3);
  assert.equal(a.baths, 1.5);
  assert.equal(a.sqft, 1100);
  assert.equal(a.lat, 44.626);
  assert.equal(a.url, 'https://www.rentfaster.ca/ns/halifax/rentals/main-floor/3-bedrooms/pet-friendly/600100');
  assert.equal(a.image, 'https://cdn.rentfaster.ca/t/600100.jpg');
  assert.equal(a.locPrecision, 'exact');
  assert.equal(ls.find((l) => l.id === '600101').beds, 0);
});

test('landlords.json is valid', () => {
  const list = loadLandlords();
  assert.ok(list.length >= 1);
  for (const l of list) for (const u of l.urls) assert.doesNotThrow(() => new URL(u));
});

test('Facebook group posts', () => {
  const g = normalizeImported({ source: 'fbgroups', url: 'https://www.facebook.com/groups/halifaxrentals/posts/987654321/?comment_id=1', title: 'Sunny 2 bedroom available Jan 1', description: 'Sunny 2 bedroom available Jan 1 in the North End. $1,850/month, $925 damage deposit.' });
  assert.equal(g.source, 'fbgroups');
  assert.equal(g.id, '987654321');
  assert.equal(g.url, 'https://www.facebook.com/groups/halifaxrentals/posts/987654321/');
  assert.equal(g.price, 1850, 'first $ amount is the rent, deposit ignored');
  assert.equal(g.beds, 2);
  const cheap = normalizeImported({ source: 'fbgroups', url: 'https://www.facebook.com/groups/x/posts/5/', title: 'Room', description: 'Room, $50 key deposit' });
  assert.equal(cheap.price, null, 'implausible rent is dropped rather than shown');
});
