'use strict';
// Polite page fetching for the listing sites: browser-like headers, a timeout,
// and clear errors when a site blocks us.

const BROWSER_HEADERS = {
  'User-Agent':
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
  Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
  'Accept-Language': 'en-CA,en;q=0.9',
};

class BlockedError extends Error {}

async function getPage(url, { accept, timeoutMs = 25000 } = {}) {
  let res;
  try {
    res = await fetch(url, {
      headers: accept ? { ...BROWSER_HEADERS, Accept: accept } : BROWSER_HEADERS,
      redirect: 'follow',
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (e) {
    const why = e.name === 'TimeoutError' ? 'timed out' : e.cause?.code || e.cause?.message || e.message;
    throw new Error(`Could not reach ${new URL(url).host} (${why}). Check your internet connection.`);
  }
  if (res.status === 403 || res.status === 429) {
    throw new BlockedError(`${new URL(url).host} refused the request (HTTP ${res.status}). The site is probably rate-limiting or blocking automated access; try again later.`);
  }
  if (!res.ok) throw new Error(`HTTP ${res.status} from ${url}`);
  return { url: res.url || url, text: await res.text(), contentType: res.headers.get('content-type') || '' };
}

module.exports = { getPage, BlockedError, BROWSER_HEADERS };
