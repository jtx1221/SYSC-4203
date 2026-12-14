'use strict';
// Rentals.ca (Canada's equivalent of rentals.com; most big HRM landlords such
// as Killam also list here). City pages embed the listing data as JSON for
// the map; parsed with the generic engine in generic.js.

const { parseAny, fetchGeneric } = require('./generic');

const BASE = 'https://rentals.ca';
const URLS = ['halifax', 'dartmouth', 'bedford', 'lower-sackville'].map((p) => `${BASE}/${p}`);

const parseRentalsPage = (textOrJson) => parseAny(textOrJson, 'rentalsca', BASE);
const fetchRentalsCa = ({ delayMs, log } = {}) => fetchGeneric({ source: 'rentalsca', label: 'Rentals.ca', base: BASE, urls: URLS, delayMs, log });

module.exports = { fetchRentalsCa, parseRentalsPage };
