'use strict';
// Zumper and PadMapper (same company, overlapping but not identical
// inventory). Their city pages are server-rendered with the map's listings
// embedded as JSON, parsed with the generic engine in generic.js. Duplicates
// between the two (and other sites) are flagged by the aggregator.

const { parseAny, fetchGeneric } = require('./generic');

const ZUMPER = 'https://www.zumper.com';
const PADMAPPER = 'https://www.padmapper.com';
const CITIES = ['halifax-ns', 'dartmouth-ns', 'bedford-ns'];

const fetchZumper = ({ delayMs, log } = {}) =>
  fetchGeneric({
    source: 'zumper',
    label: 'Zumper',
    base: ZUMPER,
    urls: [...CITIES.map((c) => `${ZUMPER}/apartments-for-rent/${c}`), `${ZUMPER}/apartments-for-rent/halifax-ns?page=2`],
    delayMs,
    log,
  });

const fetchPadMapper = ({ delayMs, log } = {}) =>
  fetchGeneric({ source: 'padmapper', label: 'PadMapper', base: PADMAPPER, urls: CITIES.map((c) => `${PADMAPPER}/apartments/${c}`), delayMs, log });

module.exports = {
  fetchZumper,
  fetchPadMapper,
  parseZumperPage: (t) => parseAny(t, 'zumper', ZUMPER),
  parsePadMapperPage: (t) => parseAny(t, 'padmapper', PADMAPPER),
};
