'use strict';
const fs = require('fs');
const path = require('path');
const { Geo, haversineKm, validCoord } = require('./geo');
const { fetchKijiji } = require('./sources/kijiji');
const { fetchCraigslist } = require('./sources/craigslist');
const { fetchRentalsCa } = require('./sources/rentalsca');
const { fetchZumper, fetchPadMapper } = require('./sources/zumper');
const { fetchRentFaster } = require('./sources/rentfaster');
const { fetchLandlords } = require('./sources/landlords');
const { normalizeImported } = require('./sources/imported');

const SOURCE_INFO = {
  kijiji: { label: 'Kijiji', auto: true },
  craigslist: { label: 'Craigslist', auto: true },
  rentalsca: { label: 'Rentals.ca', auto: true },
  zumper: { label: 'Zumper', auto: true },
  padmapper: { label: 'PadMapper', auto: true },
  rentfaster: { label: 'RentFaster', auto: true },
  landlords: { label: 'Landlord sites', auto: true },
  facebook: { label: 'FB Marketplace', auto: false },
  fbgroups: { label: 'FB Groups', auto: false },
  manual: { label: 'Added by you', auto: false },
};
const ALL_AUTO = Object.keys(SOURCE_INFO).filter((k) => SOURCE_INFO[k].auto);

const DAY = 24 * 3600 * 1000;

class Aggregator {
  constructor(opts = {}) {
    this.dataDir = opts.dataDir || path.join(__dirname, '..', 'data');
    fs.mkdirSync(this.dataDir, { recursive: true });
    this.file = path.join(this.dataDir, 'listings.json');
    this.log = opts.log || ((m) => console.log(`${new Date().toISOString()} ${m}`));
    this.opts = {
      sources: opts.sources || ALL_AUTO,
      kijijiCategories: opts.kijijiCategories || ['long_term'],
      craigslistCategories: opts.craigslistCategories || ['apartments'],
      kijijiMaxPages: opts.kijijiMaxPages || 8,
      delayMs: opts.delayMs ?? 3000,
      staleDays: opts.staleDays || 2,
      importedMaxAgeDays: opts.importedMaxAgeDays || 30,
      maxGeocodesPerRun: opts.maxGeocodesPerRun || 200,
    };
    this.fetchers = opts.fetchers || {
      kijiji: () => fetchKijiji({ categories: this.opts.kijijiCategories, maxPages: this.opts.kijijiMaxPages, delayMs: this.opts.delayMs, log: this.log }),
      craigslist: () => fetchCraigslist({ categories: this.opts.craigslistCategories, delayMs: this.opts.delayMs, log: this.log }),
      rentalsca: () => fetchRentalsCa({ delayMs: this.opts.delayMs, log: this.log }),
      zumper: () => fetchZumper({ delayMs: this.opts.delayMs, log: this.log }),
      padmapper: () => fetchPadMapper({ delayMs: this.opts.delayMs, log: this.log }),
      rentfaster: () => fetchRentFaster({ delayMs: this.opts.delayMs, log: this.log }),
      landlords: () => fetchLandlords({ delayMs: this.opts.delayMs, log: this.log }),
    };
    this.geo = opts.geo || new Geo({ dataDir: this.dataDir, userAgent: opts.userAgent || 'hrm-rentals-personal-aggregator/1.0', email: opts.email, log: this.log, offline: opts.offline });
    this.state = { listings: {}, sources: {}, lastRefresh: null };
    this.refreshing = null;
    try {
      const s = JSON.parse(fs.readFileSync(this.file, 'utf8'));
      if (s && s.listings) this.state = { listings: s.listings, sources: s.sources || {}, lastRefresh: s.lastRefresh || null };
    } catch {
      /* first run */
    }
  }

  async init() {
    await this.geo.loadBoundary();
    // Re-evaluate HRM membership in case the boundary was just downloaded.
    for (const l of Object.values(this.state.listings)) this.locate(l);
    this.save();
  }

  save() {
    const tmp = this.file + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(this.state));
    fs.renameSync(tmp, this.file);
  }

  locate(l) {
    if (validCoord(l.lat, l.lng)) {
      l.inHRM = this.geo.inHRM(l.lat, l.lng, `${l.locationText || ''} ${l.title || ''}`);
      l.area = l.inHRM === false ? 'Outside HRM' : this.geo.areaFor(l.lat, l.lng);
    } else {
      l.lat = null;
      l.lng = null;
      l.locPrecision = 'none';
      l.inHRM = null;
      l.area = null;
    }
  }

  async geocodeMissing(list, budget) {
    let used = 0;
    for (const l of list) {
      if (validCoord(l.lat, l.lng) || l.geocodeTried) continue;
      const q = l.address || l.locationText;
      // Facebook often gives only "Halifax, NS"; a neighbourhood named in the
      // title ("Bachelor in Clayton Park") is more precise than that.
      const generic = !q || /^\s*(halifax|dartmouth|hrm|halifax regional municipality)\s*(,\s*(ns|nova scotia))?\s*$/i.test(q);
      const fromTitle = generic ? this.geo.communityFromText(`${l.title} ${l.description || ''}`) : null;
      if (fromTitle && !['Halifax', 'Dartmouth'].includes(fromTitle.name)) {
        Object.assign(l, { lat: fromTitle.lat, lng: fromTitle.lng, locPrecision: 'approx', geocoded: true, geocodeTried: true });
        continue;
      }
      if (!q) continue;
      if (used >= budget) break;
      const before = this.geo.lastCall;
      const r = await this.geo.geocode(q);
      if (this.geo.lastCall !== before) used++;
      l.geocodeTried = true;
      if (r) {
        l.lat = r.lat;
        l.lng = r.lng;
        l.locPrecision = r.precision;
        l.geocoded = true;
      }
    }
  }

  merge(incoming, now) {
    const key = `${incoming.source}:${incoming.id}`;
    const prev = this.state.listings[key];
    const l = { ...incoming, key, firstSeen: prev?.firstSeen || now, lastSeen: now };
    // Keep a previous geocode result when the source still gives no coordinates.
    if (!validCoord(l.lat, l.lng) && prev && validCoord(prev.lat, prev.lng) && (prev.address || prev.locationText) === (l.address || l.locationText)) {
      Object.assign(l, { lat: prev.lat, lng: prev.lng, locPrecision: prev.locPrecision, geocoded: prev.geocoded, geocodeTried: true });
    }
    if (prev && prev.price != null && l.price != null && prev.price !== l.price) {
      l.priceHistory = [...(prev.priceHistory || []), { price: prev.price, until: now }].slice(-10);
    } else if (prev?.priceHistory) l.priceHistory = prev.priceHistory;
    this.state.listings[key] = l;
    return l;
  }

  refresh() {
    if (!this.refreshing) {
      this.refreshing = this._refresh().finally(() => {
        this.refreshing = null;
      });
    }
    return this.refreshing;
  }

  async _refresh() {
    const started = Date.now();
    const now = new Date().toISOString();
    if (!this.geo.boundary) {
      await this.geo.loadBoundary();
      if (this.geo.boundary) for (const l of Object.values(this.state.listings)) this.locate(l);
    }
    for (const name of this.opts.sources) {
      const fetcher = this.fetchers[name];
      if (!fetcher) continue;
      const t0 = Date.now();
      const status = { ok: false, count: 0, error: null, lastRun: now, durationMs: 0, lastSuccess: this.state.sources[name]?.lastSuccess || null };
      try {
        const got = (await fetcher()).filter((l) => l && l.id && l.url);
        const merged = got.map((l) => this.merge(l, now));
        await this.geocodeMissing(merged, this.opts.maxGeocodesPerRun);
        merged.forEach((l) => this.locate(l));
        status.ok = true;
        status.count = got.length;
        status.lastSuccess = now;
        if (got.length === 0) status.error = 'Source returned 0 listings (blocked or site changed?)';
        // Remove listings that disappeared from a healthy source.
        if (got.length > 0) {
          const cutoff = Date.now() - this.opts.staleDays * DAY;
          for (const [k, l] of Object.entries(this.state.listings)) {
            if (l.source === name && Date.parse(l.lastSeen) < cutoff) delete this.state.listings[k];
          }
        }
      } catch (e) {
        status.error = e.message;
        this.log(`[${name}] failed: ${e.message}`);
      }
      status.durationMs = Date.now() - t0;
      this.state.sources[name] = status;
      this.save();
    }
    const importedCutoff = Date.now() - this.opts.importedMaxAgeDays * DAY;
    for (const [k, l] of Object.entries(this.state.listings)) {
      if (!SOURCE_INFO[l.source]?.auto && Date.parse(l.firstSeen) < importedCutoff) delete this.state.listings[k];
    }
    this.state.lastRefresh = now;
    this.save();
    this.log(`refresh done in ${Math.round((Date.now() - started) / 1000)}s, ${Object.keys(this.state.listings).length} listings stored`);
    return this.snapshot();
  }

  async importItems(items, fallbackSource = 'manual') {
    const now = new Date().toISOString();
    const accepted = [];
    for (const raw of items.slice(0, 2000)) {
      const n = normalizeImported(raw, fallbackSource);
      if (!n) continue;
      accepted.push(this.merge(n, now));
    }
    await this.geocodeMissing(accepted, 300);
    accepted.forEach((l) => this.locate(l));
    for (const src of ['facebook', 'fbgroups']) {
      if (accepted.some((l) => l.source === src)) {
        this.state.sources[src] = { ok: true, count: Object.values(this.state.listings).filter((l) => l.source === src).length, error: null, lastRun: now, lastSuccess: now };
      }
    }
    this.save();
    return accepted;
  }

  remove(key) {
    const l = this.state.listings[key];
    if (!l || SOURCE_INFO[l.source]?.auto) return false; // only imported/manual entries can be deleted
    delete this.state.listings[key];
    this.save();
    return true;
  }

  /** Flag likely duplicates across sites: same rent, same beds, within 200 m. */
  static crossLink(listings) {
    const byPrice = new Map();
    for (const l of listings) {
      l.alsoOn = [];
      if (l.price == null || !validCoord(l.lat, l.lng)) continue;
      if (!byPrice.has(l.price)) byPrice.set(l.price, []);
      byPrice.get(l.price).push(l);
    }
    for (const group of byPrice.values()) {
      for (let i = 0; i < group.length; i++) {
        for (let j = i + 1; j < group.length; j++) {
          const a = group[i];
          const b = group[j];
          if (a.source === b.source) continue;
          if (a.beds != null && b.beds != null && a.beds !== b.beds) continue;
          if (haversineKm(a.lat, a.lng, b.lat, b.lng) > 0.2) continue;
          a.alsoOn.push({ source: b.source, url: b.url, key: b.key });
          b.alsoOn.push({ source: a.source, url: a.url, key: a.key });
        }
      }
    }
    return listings;
  }

  snapshot() {
    const listings = Object.values(this.state.listings).map((l) => ({ ...l }));
    Aggregator.crossLink(listings);
    return {
      generatedAt: new Date().toISOString(),
      lastRefresh: this.state.lastRefresh,
      refreshing: !!this.refreshing,
      boundary: this.geo.boundarySource,
      sources: Object.fromEntries(
        Object.entries(SOURCE_INFO).map(([k, v]) => [k, { ...v, ...(this.state.sources[k] || {}), enabled: !v.auto || this.opts.sources.includes(k) }])
      ),
      listings,
    };
  }
}

module.exports = { Aggregator, SOURCE_INFO, ALL_AUTO };
