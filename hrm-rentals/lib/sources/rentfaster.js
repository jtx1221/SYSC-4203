'use strict';
// RentFaster.ca. Its city pages and its map endpoint carry listings as JSON
// (ref_id, price, beds, baths, latitude, longitude, link); parsed with the
// generic engine in generic.js.

const { parseAny, fetchGeneric } = require('./generic');

const BASE = 'https://www.rentfaster.ca';
const URLS = [`${BASE}/ns/halifax/rentals/`, `${BASE}/ns/dartmouth/rentals/`, `${BASE}/ns/bedford/rentals/`];

const fetchRentFaster = ({ delayMs, log } = {}) => fetchGeneric({ source: 'rentfaster', label: 'RentFaster', base: BASE, urls: URLS, delayMs, log });

module.exports = { fetchRentFaster, parseRentFasterPage: (t) => parseAny(t, 'rentfaster', BASE) };
