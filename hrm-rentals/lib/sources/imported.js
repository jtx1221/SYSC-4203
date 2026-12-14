'use strict';
// Listings that come from YOU rather than from the server:
//  - Facebook Marketplace, captured with the bookmarklet in your own
//    logged-in browser (Facebook requires login and forbids automated
//    scraping, so the server never contacts Facebook)
//  - anything you add by hand (a link from a friend, a lawn sign, etc.)

const crypto = require('crypto');
const { parsePrice, parseBeds, parseBaths, num, clean } = require('../text');

function hostSource(url) {
  try {
    const h = new URL(url).hostname.replace(/^www\./, '');
    if (/facebook\.com$|fb\.com$/.test(h)) return 'facebook';
    if (/kijiji\.ca$/.test(h)) return 'kijiji';
    if (/craigslist\.org$/.test(h)) return 'craigslist';
    if (/rentals\.ca$/.test(h)) return 'rentalsca';
  } catch {
    /* ignore */
  }
  return null;
}

function normalizeImported(item, fallbackSource = 'manual') {
  if (!item || typeof item !== 'object') return null;
  let url = typeof item.url === 'string' ? item.url.trim() : '';
  if (url && !/^https?:\/\//i.test(url)) url = '';
  if (url) {
    try {
      const u = new URL(url);
      // Facebook item links carry tracking parameters; keep the canonical path.
      if (/facebook\.com$/.test(u.hostname.replace(/^www\./, ''))) url = `https://www.facebook.com${u.pathname.replace(/\/$/, '')}/`;
    } catch {
      url = '';
    }
  }
  const title = clean(item.title || '', 200);
  if (!title && !url) return null;
  const text = `${title} ${item.description || ''} ${item.details || ''}`;
  const fbId = /\/marketplace\/item\/(\d+)/.exec(url)?.[1];
  const source = item.source === 'facebook' || fbId ? 'facebook' : fallbackSource === 'manual' ? 'manual' : fallbackSource;
  const id = fbId || (item.id ? String(item.id) : crypto.createHash('sha1').update(url || title + (item.locationText || '')).digest('hex').slice(0, 16));
  const lat = num(item.lat);
  const lng = num(item.lng);
  return {
    source,
    viaSite: source === 'manual' ? hostSource(url) : null,
    id,
    url: url || null,
    title: title || 'Untitled listing',
    description: clean(item.description || '', 600),
    price: parsePrice(item.price) ?? parsePrice(title),
    beds: num(item.beds) ?? parseBeds(text),
    baths: num(item.baths) ?? parseBaths(text),
    sqft: num(item.sqft),
    image: typeof item.image === 'string' && /^https:\/\//.test(item.image) ? item.image : null,
    postedAt: null,
    lat,
    lng,
    locPrecision: lat != null && lng != null ? 'exact' : 'none',
    locationText: clean(item.locationText || item.address || '', 200) || null,
    address: clean(item.address || '', 200) || null,
  };
}

// The bookmarklet runs on facebook.com in the user's own browser. It reads the
// listing cards currently loaded on the page (scroll first to load more),
// copies them as JSON to the clipboard, and the user pastes them into the app.
// Facebook's security policy blocks sending data directly to localhost, so
// copy/paste is the reliable route.
const BOOKMARKLET_SOURCE = `(function(){
  if(!/facebook\\.com$/.test(location.hostname.replace(/^www\\./,''))){alert('Open a Facebook Marketplace rentals search first, then click this bookmark.');return;}
  var seen={},out=[];
  document.querySelectorAll('a[href*="/marketplace/item/"]').forEach(function(a){
    var m=a.href.match(/\\/marketplace\\/item\\/(\\d+)/);if(!m||seen[m[1]])return;seen[m[1]]=1;
    var lines=(a.innerText||'').split('\\n').map(function(s){return s.trim();}).filter(Boolean);
    var price=null,loc=null,rest=[];
    lines.forEach(function(s){
      if(!price&&/\\$\\s?[\\d,]+/.test(s)){price=s;return;}
      if(!loc&&/,\\s*(NS|Nova Scotia)\\b/i.test(s)){loc=s;return;}
      rest.push(s);
    });
    var img=a.querySelector('img');
    out.push({source:'facebook',url:'https://www.facebook.com/marketplace/item/'+m[1]+'/',id:m[1],price:price,title:rest.join(' · ').slice(0,200),locationText:loc,image:img?img.src:null});
  });
  if(!out.length){alert('No Marketplace listings found on this page. Open a Marketplace rentals search and scroll to load results.');return;}
  var json=JSON.stringify({hrmRentalsImport:1,items:out});
  function done(){alert('Copied '+out.length+' Facebook listings. Now paste them into HRM Rentals \\u2192 Import.');}
  function fallback(){var t=document.createElement('textarea');t.value=json;document.body.appendChild(t);t.select();try{document.execCommand('copy');done();}catch(e){prompt('Copy this text:',json);}t.remove();}
  if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(json).then(done,fallback);}else{fallback();}
})();`;

function bookmarkletHref() {
  const compact = BOOKMARKLET_SOURCE.split('\n').map((l) => l.trim()).join('');
  return 'javascript:' + encodeURIComponent(compact);
}

module.exports = { normalizeImported, bookmarkletHref, BOOKMARKLET_SOURCE, hostSource };
