'use strict';
// Property-management / landlord websites. The list lives in landlords.json
// (project root) so you can add any landlord's "available units" page
// without touching code. Each page is scanned with the generic engine; a
// page that doesn't embed map data is reported in the Sources panel.

const fs = require('fs');
const path = require('path');
const { parseAny, fetchGeneric } = require('./generic');

const CONFIG = path.join(__dirname, '..', '..', 'landlords.json');

function loadLandlords(file = CONFIG) {
  try {
    const list = JSON.parse(fs.readFileSync(file, 'utf8'));
    return (Array.isArray(list) ? list : []).filter((x) => x && x.name && Array.isArray(x.urls) && x.urls.length && x.enabled !== false);
  } catch (e) {
    throw new Error(`landlords.json could not be read: ${e.message}`);
  }
}

async function fetchLandlords({ delayMs, log = () => {}, file } = {}) {
  const landlords = loadLandlords(file);
  if (!landlords.length) throw new Error('No landlords configured in landlords.json.');
  const all = [];
  const errors = [];
  for (const ll of landlords) {
    try {
      const base = new URL(ll.urls[0]).origin;
      const found = await fetchGeneric({ source: 'landlords', label: ll.name, base, urls: ll.urls, delayMs, log });
      for (const l of found) {
        l.id = `${ll.name}:${l.id}`;
        l.landlord = ll.name;
        if (!l.title.toLowerCase().includes(ll.name.toLowerCase())) l.title = `${ll.name}: ${l.title}`;
        all.push(l);
      }
    } catch (e) {
      errors.push(`${ll.name}: ${e.message}`);
    }
  }
  if (!all.length) throw new Error(errors.join(' | '));
  if (errors.length) log(`[landlords] some failed: ${errors.join(' | ')}`);
  return all;
}

module.exports = { fetchLandlords, loadLandlords, parseLandlordPage: (t, base) => parseAny(t, 'landlords', base) };
