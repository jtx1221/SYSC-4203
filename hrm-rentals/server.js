'use strict';
// HRM Rentals: a personal rental-listing aggregator for Halifax Regional
// Municipality. Run with `npm start`, then open http://localhost:3000
//
// Environment variables (all optional):
//   PORT=3000                 port to listen on
//   HOST=127.0.0.1            interface (keep local unless you know why)
//   REFRESH_MINUTES=60        automatic refresh interval (0 = manual only)
//   SOURCES=kijiji,craigslist,rentalsca,zumper,padmapper,rentfaster,landlords
//   KIJIJI_CATEGORIES=long_term            (add ",rooms" for room rentals)
//   CRAIGSLIST_CATEGORIES=apartments       (add ",rooms" for room rentals)
//   KIJIJI_MAX_PAGES=25       40 listings per page
//   CONTACT_EMAIL=you@x.com   sent to OpenStreetMap's geocoder, as their usage policy asks
//   DATA_DIR=./data
//   OFFLINE=1                 never contact any website (for testing)

const http = require('http');
const fs = require('fs');
const path = require('path');
const { Aggregator, ALL_AUTO } = require('./lib/aggregator');
const { bookmarkletHref } = require('./lib/sources/imported');

const PORT = Number(process.env.PORT) || 3000;
const HOST = process.env.HOST || '127.0.0.1';
const REFRESH_MINUTES = process.env.REFRESH_MINUTES != null ? Number(process.env.REFRESH_MINUTES) : 60;
const list = (v, d) => (v ? v.split(',').map((s) => s.trim()).filter(Boolean) : d);

const agg = new Aggregator({
  dataDir: process.env.DATA_DIR ? path.resolve(process.env.DATA_DIR) : path.join(__dirname, 'data'),
  sources: list(process.env.SOURCES, ALL_AUTO),
  kijijiCategories: list(process.env.KIJIJI_CATEGORIES, ['long_term']),
  craigslistCategories: list(process.env.CRAIGSLIST_CATEGORIES, ['apartments']),
  kijijiMaxPages: Number(process.env.KIJIJI_MAX_PAGES) || 25,
  email: process.env.CONTACT_EMAIL,
  offline: process.env.OFFLINE === '1',
});

const PUBLIC = path.join(__dirname, 'public');
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.json': 'application/json',
  '.txt': 'text/plain; charset=utf-8',
};

function send(res, status, body, type = 'application/json') {
  const data = typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body);
  res.writeHead(status, { 'Content-Type': type, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
  res.end(data);
}

function readBody(req, limit = 8 * 1024 * 1024) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (c) => {
      size += c.length;
      if (size > limit) {
        reject(new Error('Request too large'));
        req.destroy();
      } else chunks.push(c);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

// Only accept state-changing requests from this app's own pages.
function sameOrigin(req) {
  const origin = req.headers.origin;
  if (!origin) return true;
  try {
    return new URL(origin).host === req.headers.host;
  } catch {
    return false;
  }
}

function serveStatic(req, res, pathname) {
  const rel = pathname === '/' ? 'index.html' : decodeURIComponent(pathname).replace(/^\/+/, '');
  const file = path.resolve(PUBLIC, rel);
  if (!file.startsWith(PUBLIC + path.sep)) return send(res, 403, 'Forbidden', 'text/plain');
  fs.readFile(file, (err, buf) => {
    if (err) return send(res, 404, 'Not found', 'text/plain');
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-cache' });
    res.end(buf);
  });
}

const server = http.createServer(async (req, res) => {
  const { pathname } = new URL(req.url, 'http://localhost');
  try {
    if (pathname.startsWith('/api/')) {
      if (req.method !== 'GET' && !sameOrigin(req)) return send(res, 403, { error: 'Cross-origin request refused' });

      if (pathname === '/api/listings' && req.method === 'GET') return send(res, 200, agg.snapshot());

      if (pathname === '/api/boundary' && req.method === 'GET') {
        return send(res, 200, agg.geo.boundary ? { type: 'Feature', properties: { source: agg.geo.boundarySource }, geometry: agg.geo.boundary } : null);
      }

      if (pathname === '/api/bookmarklet' && req.method === 'GET') return send(res, 200, { href: bookmarkletHref() });

      if (pathname === '/api/refresh' && req.method === 'POST') {
        if (process.env.OFFLINE === '1') return send(res, 200, { started: false, offline: true });
        agg.refresh().catch((e) => agg.log(`refresh error: ${e.message}`));
        return send(res, 202, { started: true });
      }

      if (pathname === '/api/import' && req.method === 'POST') {
        const body = JSON.parse(await readBody(req));
        const items = Array.isArray(body) ? body : Array.isArray(body.items) ? body.items : [body];
        const accepted = await agg.importItems(items, 'manual');
        return send(res, 200, { imported: accepted.length });
      }

      const del = /^\/api\/listings\/(.+)$/.exec(pathname);
      if (del && req.method === 'DELETE') {
        const ok = agg.remove(decodeURIComponent(del[1]));
        return send(res, ok ? 200 : 400, ok ? { removed: true } : { error: 'Only listings you imported or added can be deleted. Use “Hide” for others.' });
      }
      return send(res, 404, { error: 'Unknown endpoint' });
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') return send(res, 405, 'Method not allowed', 'text/plain');
    return serveStatic(req, res, pathname);
  } catch (e) {
    return send(res, 400, { error: e.message });
  }
});

async function main() {
  await agg.init();
  server.listen(PORT, HOST, () => {
    agg.log(`HRM Rentals running at http://${HOST === '0.0.0.0' ? 'localhost' : HOST}:${PORT}`);
    agg.log(`HRM boundary: ${agg.geo.boundarySource === 'none' ? 'NOT loaded (approximate fallback in use)' : agg.geo.boundarySource}`);
  });
  if (process.env.OFFLINE !== '1') {
    const stale = !agg.state.lastRefresh || Date.now() - Date.parse(agg.state.lastRefresh) > 10 * 60 * 1000;
    if (stale) agg.refresh().catch((e) => agg.log(`refresh error: ${e.message}`));
    if (REFRESH_MINUTES > 0) setInterval(() => agg.refresh().catch((e) => agg.log(`refresh error: ${e.message}`)), REFRESH_MINUTES * 60 * 1000);
  }
}

if (require.main === module) main();
module.exports = { server, agg };
