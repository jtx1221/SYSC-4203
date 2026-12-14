# HRM Rentals

A personal apartment finder for **Halifax Regional Municipality (Nova Scotia)**.
It collects rental listings from several sites into one list with a map, in the
style of PadMapper or Zillow: price pins, clustering, and a list that follows the map.

## Quick start

You need [Node.js](https://nodejs.org) 18 or newer. There is nothing else to install (no `npm install` needed).

```bash
cd hrm-rentals
npm start
```

Then open **http://localhost:3000**. The first refresh starts on its own and takes
a few minutes, because the app deliberately loads pages slowly so it doesn't
hammer any site. After that it refreshes every hour while it's running.

## Where listings come from

| Source | How | Notes |
|---|---|---|
| **Kijiji** | Automatic | "Long Term Rentals" in Kijiji's Halifax region (up to 25 pages ≈ 1,000 newest ads). Add `KIJIJI_CATEGORIES=long_term,rooms` for room rentals. |
| **Craigslist** (halifax.craigslist.org) | Automatic | Apartments/housing for rent. Add `CRAIGSLIST_CATEGORIES=apartments,rooms` for rooms. |
| **Rentals.ca** | Automatic, best effort | Canada's equivalent of rentals.com. Most big HRM landlords and property managers list here. |
| **Zumper** | Automatic, best effort | Halifax, Dartmouth and Bedford pages. |
| **PadMapper** | Automatic, best effort | Same company as Zumper, with overlapping listings; duplicates are flagged. |
| **RentFaster** | Automatic, best effort | Halifax, Dartmouth and Bedford. |
| **Landlord websites** | Automatic, best effort | Listed in [`landlords.json`](landlords.json). It starts with Killam (largest HRM landlord); add any property manager's "available units" page there. |
| **Facebook Marketplace** | **Bookmarklet, one click in your own browser** | Facebook has **no public API** for Marketplace, requires login, and blocks automated access, so the server never contacts Facebook. **Import / Add → Facebook** gives you a bookmark: open Marketplace → Property Rentals, scroll, click the bookmark, and paste into the app. |
| **Facebook Groups** | **Same bookmarklet** | Open a Halifax rentals group, scroll, click the bookmark. It keeps rental posts with a price or rental wording, skips "looking for a place" posts, and doesn't copy anyone's name. |
| **Anything else** | **Import / Add → Add one manually** | For a link from a friend, a lawn sign, etc. |

"Best effort" means the site publishes no API or documentation. The app reads the
map data the site embeds in its own pages, which is how the site draws its own map.
If a site changes that, the **Sources** panel shows an error for that site only.

The **Search sites** menu has direct links to each site's Halifax rental search.

## Features

- **Map** with price pins, coloured by source. Nearby pins merge into clusters showing the lowest price. A dashed pin means the exact address wasn't given, so the pin shows the general area.
- **HRM only:** listings are checked against the *official HRM boundary* (downloaded from OpenStreetMap on first run and cached; drawn as a dashed green outline). This removes Truro, Windsor, Elmsdale and similar places that appear in "Halifax" searches.
- **Area labels** (Clayton Park, North End, Bedford West, Cole Harbour, …) and an area filter.
- **Filters:** price, bedrooms (Studio/1/2/3/4+), baths, keyword ("parking", "pets", "heat included"), source, area, "only what's on the map".
- **Distance** from Dal, SMU, MSVU, NSCC Ivany, QEII, IWK, downtown, the ferry, Burnside or Bayers Lake, or any point you click. This is straight-line distance, so you can sort by it or set a maximum.
- **Duplicates across sites** are flagged ("also on Craigslist") when rent, bedrooms and location match within 200 m.
- **Price drops** are shown ("▼ was $1,950").
- **★ Save**, **Hide**, **NEW since last visit**, and a faded pin once you've opened a listing. These are stored in your browser.
- Works on phones (list/map toggle).

## Being straight about limitations

- **Scraping can break.** Any of the automatic sites can change their pages or block automated requests at any time. When that happens the app doesn't quietly show you less. The **Sources** button turns orange or red and says which site failed and why. The other sources keep working.
- **These sites' terms discourage automated access.** This tool is meant for personal use at low volume: about one pass an hour, with several seconds between page loads. Don't crank up the refresh rate or run it as a public website.
- **Locations:** Kijiji gives coordinates (exact when the poster entered a street address, otherwise the area). Craigslist uses the poster's map pin. Facebook only says the town, so FB listings are placed at the neighbourhood named in the title, or else at the town centre, and marked approximate. Addresses without coordinates are looked up with OpenStreetMap's free geocoder (at most 1 request per second, cached).
- **Always confirm details on the original listing** (click "Open on …"). And watch for rental scams: never send a deposit for a place you haven't seen in person.
- Listings that vanish from a site are removed after 2 days. Facebook and manual imports are kept for 30 days, or until you delete them (🗑).

## Settings (environment variables)

```bash
PORT=3000                       # web port
REFRESH_MINUTES=60              # 0 = only when you press Refresh
SOURCES=kijiji,craigslist,rentalsca,zumper,padmapper,rentfaster,landlords
KIJIJI_CATEGORIES=long_term     # long_term, rooms
CRAIGSLIST_CATEGORIES=apartments  # apartments, rooms
KIJIJI_MAX_PAGES=25
CONTACT_EMAIL=you@example.com   # optional; OpenStreetMap's geocoder asks heavy users to identify themselves
```

Example (macOS/Linux): `REFRESH_MINUTES=30 KIJIJI_CATEGORIES=long_term,rooms npm start`
Windows PowerShell: `$env:KIJIJI_CATEGORIES="long_term,rooms"; npm start`

Data is stored in `hrm-rentals/data/`. Delete that folder to start fresh.

## Tests

```bash
npm test
```

The unit tests cover the price, bedroom and bath parsers, each site's page parser
(against sample pages built in each site's format), the HRM boundary logic, area
labels, imports and the refresh/merge/expiry logic.

## Files

```
server.js                 web server + scheduler
lib/aggregator.js         merging, geocoding, HRM check, duplicates, expiry
lib/geo.js                HRM boundary, communities, geocoding
lib/sources/kijiji.js     Kijiji
lib/sources/craigslist.js Craigslist
lib/sources/rentalsca.js  Rentals.ca
lib/sources/zumper.js     Zumper + PadMapper
lib/sources/rentfaster.js RentFaster
lib/sources/landlords.js  landlord websites (configured in landlords.json)
lib/sources/generic.js    shared "find listings in embedded map data" engine
lib/sources/imported.js   Facebook bookmarklet + manual entries
public/                   the web page (Leaflet map, bundled in public/vendor)
```

Map data © OpenStreetMap contributors. Leaflet (BSD-2) and Leaflet.markercluster (MIT) are bundled in `public/vendor`.
