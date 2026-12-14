'use strict';
// Hand-built pages that mirror the structure each site serves. They test this
// app's parsing logic; they are not captures of the live sites.

function kijijiPage() {
  const state = {
    ROOT_QUERY: {
      __typename: 'Query',
      'searchResultsPageByUrl({"url":"/b-apartments-condos/city-of-halifax/c37l1700321"})': {
        __typename: 'SearchResultsPage',
        pagination: { __typename: 'Pagination', offset: 0, limit: 40, totalCount: 2 },
      },
    },
    'StandardListing:1700000001': {
      __typename: 'StandardListing',
      id: '1700000001',
      title: 'Bright 2 Bedroom near Dal &amp; Quinpool',
      description: 'Heat and hot water included. Pets considered.',
      url: '/v-apartments-condos/city-of-halifax/bright-2-bedroom/1700000001',
      imageUrls: ['https://media.kijiji.ca/api/v1/ca-prod-fsbo-ads/images/aa/bb?rule=kijijica-200-jpg'],
      activationDate: '2026-12-13T15:00:00.000Z',
      adSource: 'ORGANIC',
      price: { __typename: 'StandardAmountPrice', type: 'FIXED', amount: 215000 },
      location: {
        __typename: 'ListingLocation',
        id: 1700321,
        name: 'City of Halifax',
        address: '6100 Quinpool Rd, Halifax, NS B3L 1A2',
        coordinates: { __typename: 'Coordinates', latitude: 44.6470, longitude: -63.5990 },
      },
      attributes: {
        __typename: 'ListingAttributes',
        all: [
          { __typename: 'ListingAttribute', canonicalName: 'numberbedrooms', canonicalValues: ['2'] },
          { __typename: 'ListingAttribute', canonicalName: 'numberbathrooms', canonicalValues: ['15'] },
          { __typename: 'ListingAttribute', canonicalName: 'areainfeet', canonicalValues: ['850'] },
          { __typename: 'ListingAttribute', canonicalName: 'petsallowed', canonicalValues: ['limited'] },
        ],
      },
    },
    'StandardListing:1700000002': {
      __typename: 'StandardListing',
      id: '1700000002',
      title: 'Bachelor apartment - Dartmouth',
      description: '',
      url: 'https://www.kijiji.ca/v-apartments-condos/dartmouth/bachelor/1700000002',
      imageUrls: [],
      activationDate: '2026-12-12T10:00:00.000Z',
      adSource: 'ORGANIC',
      price: { __ref: 'Price:2' },
      location: { __ref: 'Loc:2' },
      attributes: { all: [{ canonicalName: 'numberbedrooms', canonicalValues: ['bachelorstudio'] }] },
    },
    'Price:2': { __typename: 'StandardAmountPrice', type: 'FIXED', amount: 125000 },
    'Loc:2': { __typename: 'ListingLocation', name: 'Dartmouth', address: 'Dartmouth, NS', coordinates: { latitude: 44.68, longitude: -63.55 } },
  };
  const next = { props: { pageProps: { __APOLLO_STATE__: state } }, page: '/search' };
  return `<!DOCTYPE html><html><head><title>Kijiji</title></head><body><div id="__next"></div>
<script id="__NEXT_DATA__" type="application/json">${JSON.stringify(next)}</script></body></html>`;
}

function craigslistPage() {
  const ld = {
    '@context': 'https://schema.org',
    '@type': 'ItemList',
    itemListElement: [
      { '@type': 'ListItem', position: '0', item: { '@type': 'Apartment', name: '1BR on Spring Garden &amp; parking', numberOfBedrooms: 1, numberOfBathroomsTotal: 1, latitude: 44.6425, longitude: -63.5790, address: { addressLocality: 'Halifax', addressRegion: 'NS' }, image: ['https://images.craigslist.org/a.jpg'] } },
      // Deliberately out of order relative to the HTML list: must NOT be attached to item 2.
      { '@type': 'ListItem', position: '1', item: { '@type': 'House', name: 'Something else entirely', latitude: 45.36, longitude: -63.28 } },
    ],
  };
  return `<html><body>
<script type="application/ld+json" id="ld_searchpage_results">${JSON.stringify(ld)}</script>
<ol class="cl-static-search-results">
<li class="cl-static-search-result" title="1BR on Spring Garden &amp; parking">
  <a href="https://halifax.craigslist.org/apa/d/halifax-1br-on-spring-garden/7800000001.html">
    <div class="title">1BR on Spring Garden &amp; parking</div>
    <div class="details"><div class="price">$1,795</div><div class="location">Halifax</div></div>
  </a></li>
<li class="cl-static-search-result" title="3 bed house Cole Harbour">
  <a href="https://halifax.craigslist.org/apa/d/cole-harbour-3-bed-house/7800000002.html">
    <div class="title">3 bed house Cole Harbour</div>
    <div class="details"><div class="price">$2,900</div><div class="location">Cole Harbour</div></div>
  </a></li>
</ol></body></html>`;
}

function rentalsCaPage() {
  const state = {
    search: {
      meta: { total: 2 },
      listings: [
        { id: 555, name: 'The Vic Apartments', url: '/halifax/the-vic', address: '1 Main St, Dartmouth', location: { lat: 44.6950, lng: -63.5350 }, rent_range: [1650, 2400], beds_range: [1, 3], baths_range: [1, 2], photo: { url: 'https://rentals.ca/img/1.jpg' } },
        { id: 556, name: '5550 Fenwick St', path: '/halifax/5550-fenwick', location: { lat: 44.6380, lng: -63.5780 }, rent: '$1,450', beds: 0, baths: 1 },
        // Not a listing (no price) and a non-NS coordinate: both ignored.
        { id: 1, name: 'Halifax', location: { lat: 44.65, lng: -63.57 } },
        { id: 2, name: 'Toronto building', location: { lat: 43.65, lng: -79.38 }, rent: 2000, url: '/toronto/x' },
      ],
    },
  };
  return `<html><head><script>window.__INITIAL_STATE__ = ${JSON.stringify(state)};</script></head><body></body></html>`;
}

// Square-ish polygon standing in for HRM in unit tests (the real one is
// downloaded from OpenStreetMap at runtime).
const FAKE_HRM = {
  type: 'Polygon',
  coordinates: [[[-64.05, 44.45], [-62.2, 44.45], [-62.2, 45.25], [-63.45, 45.25], [-63.45, 44.95], [-63.75, 44.95], [-64.05, 44.85], [-64.05, 44.45]]],
};

function zumperPage() {
  const state = {
    listables: {
      items: [
        { listing_id: 9001, building_name: 'Harbour View Towers', address: '5 Ochterloney St', city: 'Dartmouth', lat: 44.6668, lng: -63.5701, min_price: 1795, max_price: 2595, min_bedrooms: 1, max_bedrooms: 2, url: '/apartment-buildings/p9001/harbour-view-dartmouth-ns', image_ids: [] },
        { listing_id: 9002, address: '2 Pinecrest Dr', lat: 44.7701, lng: -63.6812, min_price: 1500, max_price: 1500, min_bedrooms: 0, url: '/apartments-for-rent/9002/pinecrest-lower-sackville-ns' },
        { listing_id: 9003, address: 'Somewhere', lat: 44.70, lng: -63.60, url: '/x' },
      ],
    },
  };
  return `<html><head></head><body><script>window.__PRELOADED_STATE__ = ${JSON.stringify(state)};</script></body></html>`;
}

function rentFasterJson() {
  return JSON.stringify({
    total: 2,
    listings: [
      { ref_id: 600100, id: 600100, title: 'Main floor of house', type: 'Main Floor', price: '1950', beds: '3', baths: '1.5', sq_feet: '1100', address: '18 Cowie Hill Rd', city: 'Halifax', latitude: '44.6260', longitude: '-63.6130', link: '/ns/halifax/rentals/main-floor/3-bedrooms/pet-friendly/600100', thumb2: 'https://cdn.rentfaster.ca/t/600100.jpg' },
      { ref_id: 600101, price: '1200', beds: 'bachelor', latitude: '44.6480', longitude: '-63.5780', link: '/ns/halifax/rentals/apartment/bachelor/600101' },
    ],
  });
}

module.exports = { kijijiPage, craigslistPage, rentalsCaPage, zumperPage, rentFasterJson, FAKE_HRM };
