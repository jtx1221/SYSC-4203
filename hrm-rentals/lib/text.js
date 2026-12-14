'use strict';
// Small, dependency-free helpers for pulling data out of HTML pages and
// turning free text ("2 bed / 1 bath - $1,850/mo") into structured values.

const NAMED_ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', '#39': "'" };

function decodeEntities(str) {
  if (!str) return '';
  return String(str).replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, code) => {
    if (code[0] === '#') {
      const n = code[1] === 'x' || code[1] === 'X' ? parseInt(code.slice(2), 16) : parseInt(code.slice(1), 10);
      return Number.isFinite(n) && n > 0 && n < 0x110000 ? String.fromCodePoint(n) : m;
    }
    const v = NAMED_ENTITIES[code.toLowerCase()];
    return v === undefined ? m : v;
  });
}

function stripTags(html) {
  return decodeEntities(String(html || '').replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]*>/g, ' '))
    .replace(/[ \t ]+/g, ' ')
    .replace(/\s*\n\s*/g, '\n')
    .trim();
}

/** Every <script> tag in the document: [{ attrs, body }] */
function scripts(html) {
  const out = [];
  const re = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
  let m;
  while ((m = re.exec(html))) out.push({ attrs: m[1] || '', body: m[2] || '' });
  return out;
}

function attr(attrs, name) {
  const m = new RegExp(`\\b${name}\\s*=\\s*("([^"]*)"|'([^']*)'|([^\\s>]+))`, 'i').exec(attrs);
  return m ? (m[2] ?? m[3] ?? m[4]) : null;
}

function scriptById(html, id) {
  const s = scripts(html).find((x) => attr(x.attrs, 'id') === id);
  return s ? s.body.trim() : null;
}

function tryJson(text) {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

/**
 * Given text and the index of an opening { or [, return the substring up to
 * the matching close bracket (string-aware), or null.
 */
function balancedSlice(text, start) {
  const open = text[start];
  if (open !== '{' && open !== '[') return null;
  const stack = [];
  let inStr = null;
  for (let i = start; i < text.length; i++) {
    const c = text[i];
    if (inStr) {
      if (c === '\\') i++;
      else if (c === inStr) inStr = null;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') inStr = c;
    else if (c === '{' || c === '[') stack.push(c);
    else if (c === '}' || c === ']') {
      const top = stack.pop();
      if ((c === '}' && top !== '{') || (c === ']' && top !== '[')) return null;
      if (stack.length === 0) return text.slice(start, i + 1);
    }
  }
  return null;
}

/**
 * Every JSON value we can find embedded in a page: JSON script tags
 * (application/json, ld+json, __NEXT_DATA__) and `something = {...}`
 * assignments inside ordinary scripts.
 */
function embeddedJson(html) {
  const out = [];
  for (const s of scripts(html)) {
    const type = (attr(s.attrs, 'type') || '').toLowerCase();
    const body = s.body.trim();
    if (!body) continue;
    if (type.includes('json')) {
      const v = tryJson(body);
      if (v !== undefined) out.push(v);
      continue;
    }
    if (type && !type.includes('javascript') && type !== 'module') continue;
    const re = /=\s*(JSON\.parse\(\s*)?([{[])/g;
    let m;
    let guard = 0;
    while ((m = re.exec(body)) && guard++ < 200) {
      const start = m.index + m[0].length - 1;
      const slice = balancedSlice(body, start);
      if (!slice || slice.length < 20) continue;
      const v = tryJson(slice);
      if (v !== undefined) {
        out.push(v);
        re.lastIndex = start + slice.length;
      }
    }
    // JSON.parse("...escaped json...")
    const re2 = /JSON\.parse\(\s*(["'])((?:\\.|(?!\1)[\s\S])*)\1\s*\)/g;
    while ((m = re2.exec(body))) {
      const inner = tryJson(`"${m[2].replace(/"/g, '\\"').replace(/\\'/g, "'")}"`);
      if (typeof inner === 'string') {
        const v = tryJson(inner);
        if (v !== undefined) out.push(v);
      }
    }
  }
  return out;
}

// ---------------------------------------------------------------- parsing

/** "$1,850.00/month" -> 1850. Returns null when no believable price. */
function parsePrice(value) {
  if (value == null) return null;
  if (typeof value === 'number') return Number.isFinite(value) && value > 0 ? Math.round(value) : null;
  const s = String(value).replace(/ /g, ' ');
  let m = /\$\s*([\d,]+(?:\.\d{1,2})?)\s*(k)?\b/i.exec(s);
  if (!m) m = /^\s*(?:CA|CAD|C)?\s*([\d,]+(?:\.\d{1,2})?)\s*(k)?\s*(?:\/|per|a|$)/i.exec(s);
  if (!m) return null;
  let n = parseFloat(m[1].replace(/,/g, ''));
  if (m[2]) n *= 1000;
  return Number.isFinite(n) && n > 0 ? Math.round(n) : null;
}

const WORD_NUM = { one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, single: 1 };

/** Bedrooms from free text. 0 = bachelor/studio. null = unknown. */
function parseBeds(text) {
  if (!text) return null;
  const s = String(text).toLowerCase();
  let m = /(\d+(?:\.5)?)\s*(?:\+\s*den\s*)?(?:-|\s)?(?:bed(?:room)?s?|bdrms?|bdr|brs?|bds?)\b/.exec(s);
  if (m) return parseFloat(m[1]);
  m = /\b(one|two|three|four|five|six|single)[\s-]*(?:bed(?:room)?s?|br)\b/.exec(s);
  if (m) return WORD_NUM[m[1]];
  if (/\b(bachelor|studio|bach)\b/.test(s)) return 0;
  return null;
}

function parseBaths(text) {
  if (!text) return null;
  const s = String(text).toLowerCase();
  let m = /(\d+(?:\.5)?)\s*(?:-|\s)?(?:full\s+)?(?:bath(?:room)?s?|ba)\b/.exec(s);
  if (m) return parseFloat(m[1]);
  m = /\b(one|two|three|four)[\s-]*(?:full\s+)?bath(?:room)?s?\b/.exec(s);
  if (m) return WORD_NUM[m[1]];
  return null;
}

function num(v) {
  if (v == null || v === '') return null;
  const n = typeof v === 'number' ? v : parseFloat(String(v).replace(/,/g, ''));
  return Number.isFinite(n) ? n : null;
}

function clean(s, max = 0) {
  if (s == null) return '';
  let t = stripTags(String(s)).replace(/\s+/g, ' ').trim();
  if (max && t.length > max) t = t.slice(0, max - 1).trimEnd() + '…';
  return t;
}

function absUrl(u, base) {
  if (!u || typeof u !== 'string') return null;
  try {
    return new URL(u, base).toString();
  } catch {
    return null;
  }
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

module.exports = {
  decodeEntities,
  stripTags,
  scripts,
  scriptById,
  attr,
  tryJson,
  balancedSlice,
  embeddedJson,
  parsePrice,
  parseBeds,
  parseBaths,
  num,
  clean,
  absUrl,
  sleep,
};
