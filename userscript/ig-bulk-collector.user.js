// ==UserScript==
// @name         IG Bulk Collector
// @namespace    https://github.com/doncezart/IGbulkCollector
// @version      2.11.0
// @description  Load and collect Instagram post URLs (API-first with scroll fallback)
// @author       doncezart
// @license      MIT
// @homepageURL  https://github.com/doncezart/bulkmedia
// @supportURL   https://github.com/doncezart/bulkmedia/issues
// @updateURL    https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js
// @downloadURL  https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js
// @match        https://www.instagram.com/*
// @grant        none
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  // NOTE: keep @name and @namespace as they are. Userscript managers identify an
  // installed script by them; changing either breaks updates for everyone.
  //
  // NOTE: @grant none is mandatory.
  //
  // Any other @grant value causes Tampermonkey on Chromium to run the script in
  // Chrome's ISOLATED content-script world. In that world, `window` is a sandbox
  // proxy - NOT the page's window. With @grant none the script runs in the MAIN
  // world (same as console code), so document.body is the real body and location
  // is always current.
  //
  // @run-at document-idle guarantees document.body exists before we touch it.
  // A setInterval polls for URL changes because Instagram's SPA router updates
  // location.href via pushState - no real page navigation ever happens.

  function onTargetPage() {
    const p = location.pathname;
    // Block single-post views, stories, DMs, and account pages
    if (/^\/(p|reel|stories|direct|accounts|login|logout|privacy|legal|terms)(\/|$)/i.test(p)) return false;
    // Show on explore, the reels tab, and any user profile / profile sub-tab
    return /^\/(explore|reels|[^/]+)(\/|$)/.test(p);
  }

  // ── Constants ─────────────────────────────────────────────────────────────
  let TICK_MS           = 100; // ms between scroll ticks (slider-adjustable)
  let SCROLL_DOWN       = 1; // fraction of viewport to scroll down per tick (slider-adjustable)
  const SCROLL_UP       = 0.40; // fraction of viewport to scroll up when bouncing
  const IDLE_STOP_MS    = 2000; // ms of near-bottom idle before auto-stop (recalculated per tick so slider changes take effect)
  const AT_BOTTOM_PX    = 300;  // px from bottom that counts as "at the bottom"
  // Optional /<username>/ prefix handles profile-page hrefs like /natgeo/p/CODE/
  const LINK_RE         = /instagram\.com\/(?:[^/]+\/)?(p|reel)\/([A-Za-z0-9_-]+)/;
  // Relative-path form used inside embedded JSON relay blocks
  const JSON_LINK_RE    = /\/(p|reel)\/([A-Za-z0-9_-]{5,})\//g;

  // ── API source (preferred for /saved/ pages) ────────────────────────────
  // Private resumable index in IndexedDB: each fetched page is stored as it
  // arrives, so a reload never loses progress and repeat runs only fetch
  // what's new (top-up). Posts you unsave or move between collections are only
  // noticed by a full rescan (Clear, then Start Scan).
  const API_DB      = 'ig-bulk-collector';
  const API_STORE   = 'cache';
  const API_META    = 'meta';
  const API_HEAD    = 'head';
  const API_SAVED   = '/api/v1/feed/saved/posts/';
  const API_CFG = {
    FEED_COUNT: 50,
    PAGES_PER_RUN: 2000,  // safety stop for one run (~100,000 posts); Start Scan continues
    STALE_DAYS: 30,       // suggest a full rescan when the index is older than this
    RETRIES: 3,
  };
  // Every scan request carries the user's login, so it is paced like someone
  // scrolling: an uneven pause after each page and a longer rest now and then.
  // There is no setting for this: going faster only risks the account.
  const PACE = { page: [2000, 4500], restEvery: [20, 30], rest: [20000, 45000] };
  const THROTTLE_WAITS = [30000, 60000]; // after "slow down" (429); then the scan stops
  const between = ([lo, hi]) => lo + Math.random() * (hi - lo);
  let pagesToRest = Math.round(between(PACE.restEvery));
  // Waits in short steps, so Stop works during a long rest too.
  async function waitUnlessStopped(ms) {
    const until = Date.now() + ms;
    while (!api.aborted && Date.now() < until) await sleepMs(Math.min(250, until - Date.now()));
  }
  async function apiPace() {
    pagesToRest -= 1;
    if (pagesToRest > 0) return waitUnlessStopped(between(PACE.page));
    pagesToRest = Math.round(between(PACE.restEvery));
    const ms = between(PACE.rest);
    logStep(`Resting ${Math.round(ms / 1000)} s so Instagram does not see a burst of requests.`);
    return waitUnlessStopped(ms);
  }
  // True when api.buffer already mirrors the store (loaded on page boot):
  // re-reading it on Start is the "waiting for cache that's already there" bug.
  let cacheFresh = false;
  // Pacing diagnostics: real per-call cost + how often IG throttled us.
  let lastCallS = 0, rateLimited = 0;
  // Export toggle: 'total' = everything collected, 'new' = Scan New results only.
  let exportTarget = 'total';
  // Previews (off by default): keep the link of a small picture per post, so
  // BulkMedia can show the posts before anything is downloaded. The links come
  // with the saved feed, so this costs no extra requests. They expire after a
  // few days.
  const PREVIEWS_KEY = '__igbdl_previews__';
  let previews = false;
  try { previews = localStorage.getItem(PREVIEWS_KEY) === '1'; } catch {}
  const apiPageKey = (n) => `p:${String(n).padStart(4, '0')}`;
  const api = {
    buffer: [], head: [], cursor: undefined, done: false,
    born: 0, // when the current index was started from zero
    pages: 0, promise: null, countSupported: true, aborted: false,
    seen: new Set(), // post ids already indexed: boundary pages re-fetched after
                     // new top saves shifted the feed are dropped here, not stored twice
  };
  let APP_ID = null;
  // User choice: 'api' (recommended) | 'scroll'
  let sourceMode = 'api';
  // Run mode: 'single' = this view only (scroll fits), 'multi' = all saved
  // collections grouped by folder (needs API). Multi is the default: it's the
  // only mode that gives you the per-folder export.
  let runMode = 'multi';

  // ── State ─────────────────────────────────────────────────────────────────
  const collected  = new Set();
  const newSet     = new Set(); // "differences": new since baseline (latest new-scan)
  const collMap    = {};        // collection id -> Set(urls); 'uncategorized' for folder-less saves
  const thumbs     = new Map(); // shortcode -> preview link
  const collNames  = {};        // collection id -> human name (learned from URL slugs, persisted)
  let intervalId       = null;
  let wiggle           = false;
  let wiggleSteps      = 1;
  let wiggleIntervalMs = 0;
  let wiggleWaitLeft   = 0;
  let scrollDir        = 'down';
  let upStepsLeft      = 0;
  let skipBottomCheck  = false;
  let lastScrollH      = 0;
  let heightIdle       = 0;

  // ── Link collection ───────────────────────────────────────────────────────
  function collectVisible() {
    const before = collected.size;
    // 1) Standard anchor links (saved pages, explore, etc.)
    document.querySelectorAll('a[href]').forEach(a => {
      const m = a.href.match(LINK_RE);
      if (m) collected.add(`https://www.instagram.com/${m[1]}/${m[2]}/`);
    });
    // 2) Embedded JSON relay/hydration blocks - profile grid items are often
    //    rendered as <div> rows with no <a> tags; Instagram still embeds the
    //    shortcodes in <script type="application/json"> tags for Relay hydration.
    document.querySelectorAll('script[type="application/json"]').forEach(s => {
      for (const m of s.textContent.matchAll(JSON_LINK_RE)) {
        collected.add(`https://www.instagram.com/${m[1]}/${m[2]}/`);
      }
    });
    return collected.size - before;
  }

  // Count-only DOM scan (no writes): used to cross-check the runner's number
  // against what's actually in the page. Separate anchor vs JSON counts help
  // tell "grid unloaded items" apart from "regex missed items".
  function countDomCandidates() {
    const all = new Set();
    let anchors = 0, jsonCodes = 0;
    document.querySelectorAll('a[href]').forEach(a => {
      const m = a.href.match(LINK_RE);
      if (m) { anchors++; all.add(`https://www.instagram.com/${m[1]}/${m[2]}/`); }
    });
    document.querySelectorAll('script[type="application/json"]').forEach(s => {
      for (const m of (s.textContent || '').matchAll(JSON_LINK_RE)) {
        jsonCodes++; all.add(`https://www.instagram.com/${m[1]}/${m[2]}/`);
      }
    });
    return { anchors, jsonCodes, unique: all.size, urls: all };
  }

  // Buckets visible-page links under the open folder (or 'page'), so even
  // pure-scroll runs produce a per-folder export instead of nothing.
  function fileDomBucket() {
    const ctx = getSavedContext();
    const bucket = (ctx.mode === 'single' && ctx.collectionId) ? ctx.collectionId : 'page';
    const dom = countDomCandidates();
    let n = 0;
    dom.urls.forEach((u) => {
      const set = collMap[bucket] || (collMap[bucket] = new Set());
      if (!set.has(u)) { set.add(u); n++; }
    });
    if (n) updateCollCount();
  }

  // ── API helpers (preferred source for /saved/ pages) ──────────────────────
  // One connection, kept open for the whole page: opening the store for every
  // single page was most of the "cache is slow" problem.
  let dbPromise = null;
  const OWNER_KEY = 'owner';
  // The signed-in account's numeric id (a plain cookie, not the login itself).
  const accountId = () => (document.cookie.match(/(?:^|;\s*)ds_user_id=(\d+)/) || [])[1] || '';
  function openNamed(name) {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(name, 2);
      req.onupgradeneeded = () => {
        const db = req.result;
        // v1 stored full media objects; v2 stores slim cards - drop the old fat store.
        if (db.objectStoreNames.contains('cache')) db.deleteObjectStore('cache');
        if (!db.objectStoreNames.contains(API_STORE)) db.createObjectStore(API_STORE);
      };
      req.onerror = () => reject(req.error);
      req.onsuccess = () => resolve(req.result);
    });
  }
  // Each account gets its own index, otherwise switching accounts would mix two
  // people's saves. The original database belongs to the first account seen.
  async function openForAccount() {
    const main = await openNamed(API_DB);
    const me = accountId();
    if (!me) return main;
    const owner = await new Promise((resolve, reject) => {
      const tx = main.transaction(API_STORE, 'readwrite');
      const store = tx.objectStore(API_STORE);
      const req = store.get(OWNER_KEY);
      let who = me;
      req.onsuccess = () => { if (req.result) who = req.result; else store.put(me, OWNER_KEY); };
      tx.oncomplete = () => resolve(who);
      tx.onerror = () => reject(tx.error);
    });
    if (owner === me) return main;
    main.close();
    return openNamed(`${API_DB}-${me}`);
  }
  function openDb() {
    if (!dbPromise) dbPromise = openForAccount().catch((e) => { dbPromise = null; throw e; });
    return dbPromise;
  }
  function withStore(mode, run) {
    return openDb().then((db) => new Promise((resolve, reject) => {
      let out;
      try {
        const tx = db.transaction(API_STORE, mode);
        out = run(tx.objectStore(API_STORE));
        tx.oncomplete = () => resolve(out && 'result' in out ? out.result : out);
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
      } catch (e) { reject(e); }
    }));
  }
  const apiMetaGet = () => withStore('readonly', (s) => s.get(API_META));
  const apiMetaSet = (m) => withStore('readwrite', (s) => s.put(m, API_META));
  const apiHeadGet = () => withStore('readonly', (s) => s.get(API_HEAD));
  const apiHeadSet = (items) => withStore('readwrite', (s) => s.put(items, API_HEAD));
  // Page + bookmark in ONE trip instead of two (was half the per-page waiting).
  const apiSavePage = (n, items, meta) => withStore('readwrite', (s) => {
    s.put(items, apiPageKey(n));
    return s.put(meta, API_META);
  });
  // Forget the stored index. Folder names and the account stamp stay: they are
  // not part of the index and are slow to collect again.
  const apiWipeIndex = () => withStore('readwrite', (s) => {
    s.delete(API_META);
    s.delete(API_HEAD);
    return s.delete(IDBKeyRange.bound('p:', 'p:\uffff'));
  });
  const apiMetaNow = () => ({
    at: Date.now(), born: api.born, cursor: api.cursor, done: api.done, pages: api.pages,
    version: 'collector-2.9',
  });
  function apiLoadPages(count) {
    return withStore('readonly', (s) => s.getAll(IDBKeyRange.bound(apiPageKey(0), apiPageKey(count))));
  }
  // Slim card: the 4 fields we actually use, instead of the full media object
  // (image lists, user blobs, …). ~10-50x smaller = fast cache load.
  // {k: media id, c: shortcode, r: 1=reel, s: [collection ids], t: preview link}
  function slimOf(it) {
    if (!it) return null;
    if (typeof it.k === 'string' || typeof it.c === 'string') return it; // already slim
    const m = (it.media || it.media_or_ad || it) || {};
    const ids = m.saved_collection_ids;
    const t = previews ? previewOf(m) : '';
    return {
      k: String(m.pk || m.id || it.pk || it.id || ''),
      c: m.code || it.code || '',
      r: (m.product_type === 'clips' || m.media_type === 2) ? 1 : 0,
      s: Array.isArray(ids) ? ids.map(String) : [],
      ...(t ? { t } : {}),
    };
  }
  // The smallest picture that still looks sharp in a grid. Posts with several
  // slides keep theirs on the first slide.
  function previewOf(m) {
    const first = Array.isArray(m.carousel_media) ? m.carousel_media[0] : null;
    const sizes = [m, first].map((x) => ((x || {}).image_versions2 || {}).candidates)
      .find((c) => Array.isArray(c) && c.length);
    if (!sizes) return '';
    const usable = sizes.filter((c) => c && typeof c.url === 'string').sort((a, b) => a.width - b.width);
    return (usable.find((c) => c.width >= 300) || usable[usable.length - 1] || {}).url || '';
  }
  // Preview links carry their end date as a hex timestamp.
  const previewAlive = (url) => {
    const end = parseInt((url.match(/[?&]oe=([0-9a-f]+)/i) || [])[1], 16);
    return !end || end * 1000 > Date.now();
  };
  // {shortcode: link} for the exported posts. Posts scanned while the option was
  // off have none.
  function previewsFor(collections) {
    const out = {};
    new Set(Object.values(collections).flat()).forEach((u) => {
      const code = u.split('/')[4], pic = thumbs.get(code);
      if (pic && previewAlive(pic)) out[code] = pic;
    });
    return out;
  }
  const appId = () => (APP_ID ||= (
    document.documentElement.innerHTML.match(/"APP_ID":"(\d+)"/) || [, '936619743392459']
  )[1]);
  const sleepMs = (ms) => new Promise((r) => setTimeout(r, ms));
  const apiIdOf = (it) => String((it && (it.k || (it.media || it).pk || it.pk || it.id)) || '');
  const apiMediaOf = (it) => (it && (it.media || it.media_or_ad || it)) || {};
  const apiCollIds = (it) => {
    if (!it) return [];
    if (Array.isArray(it.s)) return it.s;
    const ids = apiMediaOf(it).saved_collection_ids;
    return Array.isArray(ids) ? ids.map(String) : [];
  };
  const apiCodeOf = (it) => (it && (it.c || apiMediaOf(it).code || it.code)) || '';

  // Which saved view are we on? /<user>/saved/all-posts/ = all,
  // /<user>/saved/<name>/<numericId>/ = single collection.
  function getSavedContext() {
    const p = location.pathname;
    if (!p.includes('/saved/')) return { isSaved: false, collectionId: null, mode: null };
    const m = p.match(/\/saved\/(?:[^/]+\/)?(\d{5,})\/?/);
    if (m) return { isSaved: true, collectionId: m[1], mode: 'single' };
    return { isSaved: true, collectionId: null, mode: 'all' };
  }
  function apiItemUrl(it) {
    if (!it) return null;
    const m = apiMediaOf(it);
    const code = apiCodeOf(it);
    if (!code) return null;
    const isReel = (typeof it.r === 'number')
      ? it.r === 1
      : (m.product_type === 'clips' || m.media_type === 2 || m.product_type === 'igtv');
    return `https://www.instagram.com/${isReel ? 'reel' : 'p'}/${code}/`;
  }

  async function apiFetchRaw(path) {
    let last = 0;
    for (let a = 1; a <= API_CFG.RETRIES; a += 1) {
      if (api.aborted) throw new Error('aborted');
      const res = await fetch(path, {
        headers: { 'X-IG-App-ID': appId(), 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'include',
      });
      if (res.ok) return res;
      if (res.status !== 429 && res.status < 500) return res;
      // 429/5xx: Instagram telling us to slow down - count it so the status
      // can show the REAL reason for multi-second gaps (not the slider).
      last = res.status;
      rateLimited++;
      if (a === API_CFG.RETRIES) break;
      const ms = res.status === 429 ? THROTTLE_WAITS[a - 1] : 2000 * (2 ** (a - 1));
      logStep(`Instagram answered ${res.status}. Waiting ${Math.round(ms / 1000)} s.`);
      await waitUnlessStopped(ms);
    }
    if (last === 429) {
      throw Object.assign(new Error('Instagram asked us to slow down'), { throttled: true });
    }
    throw new Error(`${API_SAVED} failed after ${API_CFG.RETRIES} tries (last ${last})`);
  }
  async function apiFetchPage() {
    const t0 = performance.now();
    const url = new URL(API_SAVED, location.origin);
    if (api.cursor) url.searchParams.set('max_id', api.cursor);
    if (API_CFG.FEED_COUNT && api.countSupported) url.searchParams.set('count', String(API_CFG.FEED_COUNT));
    const res = await apiFetchRaw(url.pathname + url.search);
    if (!res.ok && api.countSupported && API_CFG.FEED_COUNT) {
      api.countSupported = false;
      return apiFetchPage();
    }
    if (!res.ok) throw new Error(`${API_SAVED} -> ${res.status}`);
    const json = await res.json();
    const raw = Array.isArray(json.items) ? json.items : [];
    // Slim at ingest: buffer + store only ever hold small cards.
    const items = raw.map(slimOf).filter((it) => it && (it.k || it.c));
    // Drop repeats of posts already indexed (feed shifted since the bookmark).
    const freshItems = items.filter((it) => !it.k || !api.seen.has(it.k));
    freshItems.forEach((it) => { if (it.k) api.seen.add(it.k); });
    const idx = api.pages;
    api.buffer.push(...freshItems);
    // Never let a missing cursor destroy the last good bookmark: without it,
    // no future run can ever check past this page again.
    if (json.next_max_id) api.cursor = json.next_max_id;
    api.pages += 1;
    api.done = !json.more_available || !json.next_max_id || raw.length === 0;
    await apiSavePage(idx, freshItems, apiMetaNow()).catch(() => {});
    if (!api.done) await apiPace();
    lastCallS = +((performance.now() - t0) / 1000).toFixed(1);
    return freshItems;
  }
  async function apiResume() {
    try {
      const meta = await apiMetaGet();
      if (!meta || !meta.pages) return false;
      const pages = await apiLoadPages(meta.pages);
      const head = (await apiHeadGet().catch(() => null)) || [];
      const items = head.concat(pages.flat());
      if (!items.length) return false;
      api.head = head; api.buffer = items;
      api.cursor = meta.cursor; api.done = !!meta.done; api.pages = meta.pages;
      api.born = meta.born || meta.at || 0;
      cacheFresh = true;
      return true;
    } catch { return false; }
  }
  // One saved-feed page at an explicit cursor. Unlike apiFetchPage this touches
  // no shared state (no api.cursor / buffer / store writes), so the top-up walk
  // can't disturb a resumed index. Carries the same count-rejection fallback as
  // the crawl: an account that refuses count= must not kill the top-up silently.
  async function apiPageAt(cursor) {
    const url = new URL(API_SAVED, location.origin);
    if (cursor) url.searchParams.set('max_id', cursor);
    if (API_CFG.FEED_COUNT && api.countSupported) url.searchParams.set('count', String(API_CFG.FEED_COUNT));
    const res = await apiFetchRaw(url.pathname + url.search);
    if (!res.ok && api.countSupported && API_CFG.FEED_COUNT) {
      api.countSupported = false;
      return apiPageAt(cursor);
    }
    return res;
  }
  // Top walk: newest-first until the first already-known post. Nothing is stored
  // unless the walk gets there: a partial result would leave a gap that later
  // runs could not see, because they stop at the first post they know.
  // A page that fails (400/401/429/5xx) THROWS instead of ending the walk: the
  // old "!res.ok -> break" returned zero new items, which the caller read as
  // "checked, nothing new" - the fake "done, 0 new" after a silent pause.
  async function apiTopUp(onProgress) {
    const known = new Set(api.buffer.map((it) => it.k || apiIdOf(it)));
    const fresh = [];
    let cursor = null, sawKnown = false;
    for (let pg = 0; pg < API_CFG.PAGES_PER_RUN; pg += 1) {
      const res = await apiPageAt(cursor);
      if (!res.ok) throw new Error(`${API_SAVED} -> ${res.status}`);
      const json = await res.json();
      const items = Array.isArray(json.items) ? json.items : [];
      const slimmed = items.map(slimOf).filter((it) => it && (it.k || it.c));
      const novos = slimmed.filter((it) => !known.has(it.k));
      fresh.push(...novos);
      if (novos.length < slimmed.length) { sawKnown = true; break; }
      if (!json.more_available || !json.next_max_id) { sawKnown = true; break; }
      cursor = json.next_max_id;
      onProgress && onProgress(`checking for new saves: page ${pg + 2}, ${fresh.length} new so far…`);
      await apiPace();
    }
    if (!sawKnown) throw new Error('too many new posts for one run');
    // The walk finished without a failed page, so the top of the index really
    // was verified: refresh the stamp.
    api.freshTop = fresh; // what this run pulled from the top = the new saves
    const meta = await apiMetaGet().catch(() => null);
    if (meta && meta.pages) await apiMetaSet({ ...meta, at: Date.now() }).catch(() => {});
    if (!fresh.length) return;
    api.head = fresh.concat(api.head || []);
    api.buffer = fresh.concat(api.buffer);
    fresh.forEach((it) => { if (it.k) api.seen.add(it.k); });
    await apiHeadSet(api.head).catch(() => {});
  }
  // New-since-baseline walk: newest-first from the top, stops at the first
  // post already in the baseline. Needs a baseline (cache snapshot or file),
  // otherwise use Start for a full scan.
  async function apiScanNew(baseline, onFresh, onProgress) {
    const fresh = [];
    let cursor = null, pages = 0, stopped = false;
    while (pages < API_CFG.PAGES_PER_RUN) {
      if (api.aborted) throw new Error('aborted');
      const url = new URL(API_SAVED, location.origin);
      if (cursor) url.searchParams.set('max_id', cursor);
      if (API_CFG.FEED_COUNT && api.countSupported) url.searchParams.set('count', String(API_CFG.FEED_COUNT));
      const res = await apiFetchRaw(url.pathname + url.search);
      if (!res.ok && api.countSupported && API_CFG.FEED_COUNT) { api.countSupported = false; continue; }
      if (!res.ok) throw new Error(`${API_SAVED} -> ${res.status}`);
      const json = await res.json();
      const items = (Array.isArray(json.items) ? json.items : []).map(slimOf).filter((it) => it && (it.k || it.c));
      if (!items.length) break;
      const pageFresh = [];
      for (const it of items) {
        if ((it.k && baseline.pks.has(it.k)) || (it.c && baseline.codes.has(it.c))) { stopped = true; break; }
        pageFresh.push(it);
        fresh.push(it);
      }
      pages++;
      if (pageFresh.length && onFresh) onFresh(pageFresh);
      onProgress && onProgress(`New-scan: page ${pages} - ${fresh.length} new so far…`);
      if (stopped) break;
      if (!json.more_available || !json.next_max_id) break;
      cursor = json.next_max_id;
      await apiPace();
    }
    if (fresh.length) {
      fresh.forEach((it) => { if (it.k) api.seen.add(it.k); });
      api.head = fresh.concat(api.head || []);
      api.buffer = fresh.concat(api.buffer);
      await apiHeadSet(api.head).catch(() => {});
      await apiMetaSet(apiMetaNow()).catch(() => {});
    }
    return { fresh, pages, stopped };
  }
  function apiEnsureIndex(onProgress, onPage) {
    if (api.promise) return api.promise;
    api.promise = (async () => {
      // Boot already loaded the store into memory: don't deserialize it again.
      const resumed = (cacheFresh && api.buffer.length) ? true : await apiResume();
      if (!resumed) {
        // Fresh crawl: drop any stale in-memory state from a previous run,
        // otherwise old items + new pages mix and counts lie.
        api.buffer = []; api.head = [];
        api.cursor = undefined; api.done = false; api.pages = 0;
        api.countSupported = true;
        api.seen = new Set();
        api.born = Date.now();
        await apiWipeIndex().catch(() => {}); // leftovers would be counted twice later
      } else {
        api.seen = new Set(api.buffer.map((it) => it.k).filter(Boolean));
      }
      // Self-heal: an older run may have stamped the index "complete" on a
      // transient empty page or a missing cursor. If a bookmark exists, one
      // probe past it proves whether the end is real. A false "done" flips
      // back to false and the crawl below continues on its own.
      api.probeNote = '';
      api.topUpNote = '';
      api.freshTop = [];
      if (api.done && api.cursor && !api.aborted) {
        logStep(`verifying the end of the index (${api.buffer.length} saved)…`);
        onProgress && onProgress(`verifying the end of the index (${api.buffer.length} saved)…`);
        try {
          const probe = await apiFetchPage();
          if (probe && probe.length && onPage) onPage(probe);
          if (!api.done) { logStep('bookmark was stale - continuing where it really stopped…'); onProgress && onProgress('bookmark was stale - continuing where it really stopped…'); api.probeNote = 'ending re-verified, then resumed'; }
          else { api.probeNote = 'ending verified with a probe page'; logStep(api.probeNote); }
        } catch (e) { if (api.aborted || e.throttled) throw e; api.probeNote = 'ending probe failed - trusted the old flag'; logStep(api.probeNote); }
      } else if (api.done && !api.cursor) {
        api.probeNote = 'no bookmark to check past - ending unverified (Clear forces a from-zero check)';
        logStep(api.probeNote);
      }
      if (api.done) {
        logStep(`cache: ${api.buffer.length} saved - checking the top for new saves…`);
        onProgress && onProgress(`cache: ${api.buffer.length} saved`);
        // A failed top-up must never read as "checked, nothing new": keep the
        // cached result but say out loud that the newest saves went unverified.
        try { await apiTopUp(onProgress); }
        catch (e) { if (api.aborted || e.throttled) throw e; api.topUpNote = `top-up failed (${e.message}) - the newest saves were NOT checked`; }
        if (onPage) {
          // Feed the cached items through in chunks so UI fills even on cache hit
          for (let i = 0; i < api.buffer.length; i += 200) onPage(api.buffer.slice(i, i + 200));
        }
        if (api.topUpNote) { logStep(`⚠ ${api.topUpNote}`); onProgress && onProgress(`⚠ ${api.topUpNote}`); }
        return;
      }
      if (resumed) {
        // Unfinished run + new saves on top since: walk the top until the first
        // known post (no small cap here), THEN continue from the bookmark.
        // Boundary repeats from the shift are thrown away by the seen-set.
        logStep(`unfinished index (${api.buffer.length} saved) - walking the top for new saves…`);
        try { await apiTopUp(onProgress); }
        catch (e) { if (api.aborted || e.throttled) throw e; api.topUpNote = `top-up failed (${e.message}) - new saves on top may be missing`; }
        api.buffer.forEach((it) => { if (it.k) api.seen.add(it.k); });
        if (onPage && api.head.length) onPage(api.head);
        if (api.topUpNote) { logStep(`⚠ ${api.topUpNote}`); onProgress && onProgress(`⚠ ${api.topUpNote}`); }
      }
      let lastCursor = api.cursor;
      let repeatCount = 0;
      const stopAt = api.pages + API_CFG.PAGES_PER_RUN;
      while (!api.done && api.pages < stopAt) {
        if (api.aborted) throw new Error('aborted');
        const pageItems = await apiFetchPage();
        if (onPage && pageItems && pageItems.length) onPage(pageItems);
        // Guard: same cursor twice = server looping, break instead of duplicating to cap
        if (api.cursor === lastCursor) {
          repeatCount += 1;
          if (repeatCount >= 2) { api.done = true; break; }
        } else { repeatCount = 0; lastCursor = api.cursor; }
        onProgress && onProgress(`API: ${api.buffer.length} saved (page ${api.pages})`);
        // One log line every 10 pages: the full sequence stays readable without
        // drowning it in 172 near-identical lines.
        if (api.pages % 10 === 0) logStep(`API crawl: ${api.buffer.length} saved (page ${api.pages})`);
      }
      if (!api.done) logStep(`Paused after ${api.pages} pages (${api.buffer.length} saved) - press Start Scan to continue.`);
    })().finally(() => { api.promise = null; });
    return api.promise;
  }
  async function apiClearCache() {
    api.aborted = true;
    api.promise = null;
    api.buffer = []; api.head = [];
    api.cursor = undefined; api.done = false; api.pages = 0;
    api.countSupported = true;
    api.seen = new Set();
    cacheFresh = false;
    await apiWipeIndex();
  }
  // Quick probe: is the saved API reachable right now?
  async function checkApiAvailable() {
    try {
      const url = new URL(API_SAVED, location.origin);
      url.searchParams.set('count', '3');
      const res = await fetch(url.pathname + url.search, {
        headers: { 'X-IG-App-ID': appId(), 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'include',
      });
      return res.ok;
    } catch { return false; }
  }

  // ── Retry button auto-click ───────────────────────────────────────────────
  // Instagram shows a "Retry" button when its infinite-scroll load fails.
  // If not clicked the feed breaks and the user must refresh the page.
  function clickRetryIfPresent() {
    for (const el of document.querySelectorAll('button, [role="button"]')) {
      const t = el.textContent.trim().toLowerCase();
      if (t === 'retry' || t === 'try again') { el.click(); return true; }
    }
    return false;
  }

  // ── Instagram loading detector ─────────────────────────────────────────────
  // Instagram renders a spinner inside div[data-visualcompletion="loading-state"]
  // while fetching the next batch of posts. We use this to avoid stopping early.
  function isInstagramLoading() {
    return !!document.querySelector('[data-visualcompletion="loading-state"]');
  }

  // ── Scroll step ───────────────────────────────────────────────────────────
  function scrollStep() {
    if (wiggle) {
      if (wiggleWaitLeft > 0) { wiggleWaitLeft--; return; }

      const atBottom = !skipBottomCheck &&
        window.scrollY + window.innerHeight >= document.body.scrollHeight - AT_BOTTOM_PX;

      if (atBottom && scrollDir === 'down') {
        scrollDir   = 'up';
        upStepsLeft = wiggleSteps;
      }

      if (scrollDir === 'up' && upStepsLeft > 0) {
        window.scrollBy({ top: -window.innerHeight * SCROLL_UP, behavior: TICK_MS < 400 ? 'instant' : 'smooth' });
        upStepsLeft--;
        if (upStepsLeft === 0) {
          scrollDir       = 'down';
          skipBottomCheck = true;
          wiggleWaitLeft  = Math.round(wiggleIntervalMs / TICK_MS);
        }
        return;
      }
    }

    scrollDir = 'down';
    skipBottomCheck = false;
    window.scrollBy({ top: window.innerHeight * SCROLL_DOWN, behavior: TICK_MS < 400 ? 'instant' : 'smooth' });
  }

  // ── Tick (called each interval) ───────────────────────────────────────────
  function tick() {
    const retryClicked = clickRetryIfPresent();

    const h          = document.body.scrollHeight;
    const nearBottom = window.scrollY + window.innerHeight >= h - AT_BOTTOM_PX * 2;
    const loading    = isInstagramLoading();

    // Count idle only when near bottom AND Instagram isn't actively fetching
    if (h > lastScrollH + 50)       { lastScrollH = h; heightIdle = 0; }
    else if (nearBottom && !loading) { heightIdle++; }
    else                             { heightIdle = 0; }

    const newLinks = collectVisible();
    if (newLinks > 0) { updateCount(); fileDomBucket(); }

    const idleThreshold = Math.max(5, Math.ceil(IDLE_STOP_MS / TICK_MS));

    if (retryClicked)                      setStatus('↺ Clicked Retry - resuming…');
    else if (loading && nearBottom)        setStatus(`⟳ Loading more… ${collected.size} links`);
    else if (newLinks > 0)                 setStatus(`+${newLinks} new - ${collected.size} total`);
    else if (nearBottom && heightIdle > 0) setStatus(`Scanning… ${collected.size} links - idle ${heightIdle}/${idleThreshold}`);
    else                                   setStatus(`Scanning… ${collected.size} links`);

    if (heightIdle >= idleThreshold) {
      stop();
      // Verification: final sweep catches batches that rendered after the last tick.
      // If the runner said "Done" but the list still grows, flag it instead of
      // silently exporting a short file.
      const beforeFinal = collected.size;
      const stragglers = collectVisible();
      fileDomBucket();
      const dom = countDomCandidates();
      let missingInList = 0;
      dom.urls.forEach((u) => { if (!collected.has(u)) missingInList++; });
      updateCount();
      let msg = `✓ Done - ${collected.size} links (anchors ${dom.anchors}, json ${dom.jsonCodes}). Export below.`;
      if (stragglers > 0) msg += ` ⚠ Runner stopped early: final sweep added +${stragglers}.`;
      if (missingInList > 0) msg += ` ⚠ MISMATCH: page shows ${missingInList} links missing from list.`;
      logStep(msg);
      return;
    }

    scrollStep();
  }

  // ── Controls ──────────────────────────────────────────────────────────────
  function startScrollMode() {
    if (intervalId) clearInterval(intervalId);
    heightIdle      = 0;
    lastScrollH     = document.body.scrollHeight;
    scrollDir       = 'down';
    upStepsLeft     = 0;
    skipBottomCheck = false;
    wiggleWaitLeft  = 0;
    setRunning(true);
    collectVisible(); updateCount(); updateScope(); fileDomBucket();
    logStep(`── run: scroll · tick ${TICK_MS}ms · step ${Math.round(SCROLL_DOWN * 100)}%${wiggle ? ' · bounce on' : ''} ──`);
    setStatus('Collecting links (scroll)…');
    intervalId = setInterval(tick, TICK_MS);
  }

  async function startApiMode() {
    if (intervalId) clearInterval(intervalId);
    api.aborted = false;
    api.promise = null;
    setRunning(true);
    newSet.clear(); updateNewCount();
    clearCollMap();
    const ctx = getSavedContext();
    const wantId = (runMode === 'single' && ctx.mode === 'single' && ctx.collectionId) ? String(ctx.collectionId) : null;
    const matches = (it) => {
      if (!wantId) return true;
      return apiCollIds(it).some((x) => x === wantId);
    };
    const hadAtStart = new Set(collected);
    const scopeTxt = wantId ? `collection ${wantId}` : (runMode === 'multi' ? 'all collections' : 'all saved');
    let added = 0;
    // Live feed: every page lands in the export set immediately,
    // so Export / Copy work mid-run and Stop keeps a partial result.
    // collMap is always fully built (all folders), whatever the view filter is.
    const onPage = (chunk) => {
      if (api.aborted) return;
      chunk.forEach((it) => {
        const u = apiItemUrl(it);
        if (u) addToCollMap(it, u);
        if (!matches(it)) return;
        if (u && !collected.has(u)) { collected.add(u); added++; }
      });
      updateCount(); updateCollCount();
      const rate = `(${api.buffer.length} scanned, ${lastCallS}s/call${rateLimited ? `, throttled ×${rateLimited}` : ''})`;
      setStatus(`API [${scopeTxt}]: page ${api.pages} - ${collected.size} matching links ${rate}… Export works now.`);
    };
    try {
      logStep(`── run: ${runMode} · ${scopeTxt} · API · ${api.buffer.length} in cache · 2-4.5 s between pages ──`);
      setStatus((cacheFresh && api.buffer.length)
        ? `API: index already loaded (${api.buffer.length} saved) - checking for new…`
        : 'API: reading cache…');
      await apiEnsureIndex((m) => setStatus(m), onPage);
      if (api.aborted) { logStep(`Stopped - ${collected.size} links kept. Export below.`); return; }
      // Reconcile: items restored from cache (pre-reload) never passed through
      // onPage - only newly fetched pages did. Reload wipes the in-memory list,
      // so without this pass Export would miss everything cached. Re-feeding is
      // safe: onPage only adds URLs not already present.
      onPage(api.buffer);
      // Also merge anything already rendered in DOM. File it into collMap too:
      // the exports read collMap, so DOM-only links would otherwise inflate the
      // panel total and then silently vanish from every export.
      const domNew = collectVisible();
      if (domNew > 0) { updateCount(); fileDomBucket(); }
      // Difference reporting: apiTopUp already knows exactly which items it
      // pulled from the top of the feed this run - those are the ones saved
      // since the last scan. Start Scan used to leave the New counter at 0 even
      // after adding dozens of links, because only Scan New ever filled it.
      (api.freshTop || []).forEach((it) => {
        if (!matches(it)) return;
        const u = apiItemUrl(it);
        if (u) newSet.add(u);
      });
      if (newSet.size) updateNewCount();
      // Single pass with CLOSED arithmetic: every scanned post lands in exactly
      // one bucket - in this view / in other collections / no shortcode - so
      // inView + otherColl + noCode always equals scanned. If it doesn't, that's
      // a real bug and gets flagged; a small view-count on a big scan is normal
      // on a single-collection page (the rest live in other collections).
      let inView = 0, otherColl = 0, noCode = 0, withCode = 0;
      const usableUnique = new Set();
      for (const it of api.buffer) {
        if (apiCodeOf(it)) withCode++;
        if (!matches(it)) { otherColl++; continue; }
        const u = apiItemUrl(it);
        if (!u) { noCode++; continue; }
        inView++;
        usableUnique.add(u);
      }
      const expectedNew = [...usableUnique].filter((u) => !hadAtStart.has(u)).length;
      const actualNew = added + domNew;
      try {
        console.log('[ig-collector debug]',
          `scope=${scopeTxt} pages=${api.pages} done=${api.done} scanned=${api.buffer.length}`,
          `usableUnique=${usableUnique.size} noCode=${noCode}`,
          `added=${added} domNew=${domNew} collected=${collected.size}`,
          `inView=${inView} otherColl=${otherColl} withCode=${withCode}`,
          `topUp=${api.topUpNote || 'ok'} cacheFresh=${cacheFresh}`,
          'sample=', api.buffer[0] ? JSON.stringify(api.buffer[0]).slice(0, 120) : '(empty)');
      } catch {}
      let warn = '';
      if (api.topUpNote) warn += ` ⚠ ${api.topUpNote}.`;
      if (noCode > 0) warn += ` ⚠ ${noCode} items had no shortcode (ads/unavailable) and can't be exported.`;
      if (actualNew < expectedNew) warn += ` ⚠ MISMATCH: runner saw ${expectedNew} new unique links but list grew by ${actualNew} - missing ${expectedNew - actualNew}.`;
      if (inView + otherColl + noCode !== api.buffer.length) warn += ` ⚠ COUNT BUG: ${inView}+${otherColl}+${noCode}≠${api.buffer.length} scanned - paste console output.`;
      updateScope();
      const unnamed = namedCount();
      if (unnamed.known < unnamed.total) await fetchNamesFromApi().catch(() => 0);
      // Say the delta out loud: "8467 links, 0 new" was unreadable when the
      // index had grown - the run now names what the top-up actually pulled.
      const newNote = ` ${newSet.size} new since the last scan (${api.freshTop.length} pulled from the top).`;
      if (wantId) {
        logStep(`✓ API done - ${collected.size} links in collection ${wantId} = ${inView} in view + ${otherColl} in other collections + ${noCode} no shortcode (scanned ${api.buffer.length}, pages ${api.pages}, done=${api.done}).${newNote} Export below.${warn} [end check: ${api.probeNote || 'crawled live'}]`);
      } else {
        logStep(`✓ API done - ${collected.size} links (scanned ${api.buffer.length}: ${inView} in view + ${otherColl} out of scope + ${noCode} no shortcode, pages ${api.pages}, done=${api.done}).${newNote} Export below.${warn} [end check: ${api.probeNote || 'crawled live'}]`);
      }
    } catch (e) {
      if (String(e && e.message) === 'aborted') { logStep(`Stopped - ${collected.size} links kept. Export below.`); return; }
      onPage(api.buffer); // everything indexed so far can still be exported
      logStep(e && e.throttled
        ? `Stopped: Instagram asked us to slow down. ${collected.size} links kept. Wait an hour, then press the same button to continue.`
        : `API failed (${e.message}) - ${collected.size} links kept, try Scroll.`);
    } finally {
      setRunning(false);
      refreshCacheStats();
    }
  }

  // ── New-since-baseline scan ───────────────────────────────────────────────
  // Baseline = your own file if loaded, else the index from the last scan.
  // Walks newest-first, stops at the first already-known post. Differences go
  // to newSet (Export new / Copy new); everything lands in the main list.
  async function startNewScan() {
    if (intervalId) clearInterval(intervalId);
    const ctx = getSavedContext();
    if (sourceMode === 'scroll' || !ctx.isSaved) {
      logStep('New-scan needs API mode on a /saved/ page - switch to API or open a saved page.');
      return;
    }
    api.aborted = false;
    api.promise = null;
    setRunning(true);
    const wantId = (runMode === 'single' && ctx.mode === 'single' && ctx.collectionId) ? String(ctx.collectionId) : null;
    const matches = (it) => {
      if (!wantId) return true;
      return apiCollIds(it).some((x) => x === wantId);
    };
    const scopeTxt = wantId ? `collection ${wantId}` : 'all saved';
    try {
      logStep(`── run: new-scan · ${scopeTxt} · API ──`);
      setStatus('New-scan: loading baseline from last scan…');
      if (!(cacheFresh && api.buffer.length)) await apiResume().catch(() => false);
      const pks = new Set(), codes = new Set();
      api.buffer.forEach((it) => { if (it.k) pks.add(it.k); if (it.c) codes.add(it.c); });
      const src = `last scan (${codes.size} links)`;
      if (!pks.size && !codes.size) {
        logStep('New-scan needs a baseline: press Start Scan once first.');
        return;
      }
      newSet.clear();
      const onFresh = (chunk) => {
        chunk.forEach((it) => {
          const u = apiItemUrl(it);
          if (u) { addToCollMap(it, u); }
          if (!matches(it)) return;
          if (u && !collected.has(u)) { collected.add(u); newSet.add(u); }
        });
        updateCount(); updateNewCount(); updateCollCount();
      };
      setStatus(`New-scan [${scopeTxt}]: comparing against ${src}…`);
      const { pages, stopped } = await apiScanNew({ pks, codes }, onFresh, (m) => setStatus(`New-scan [${scopeTxt}]: ${m} (baseline: ${src})`));
      if (api.aborted) { logStep(`Stopped - ${newSet.size} new kept. Export below.`); return; }
      const tail = stopped
        ? `stopped at first known post after ${pages} page(s)`
        : `reached the end of the feed after ${pages} page(s) - everything is new`;
      logStep(`✓ New-scan done - +${newSet.size} new [${scopeTxt}], ${collected.size} total (${tail}, baseline: ${src}). Export new, or Export everything.`);
    } catch (e) {
      if (String(e && e.message) === 'aborted') { logStep(`Stopped - ${newSet.size} new kept. Export below.`); return; }
      logStep(`New-scan failed (${e.message}).${e.throttled ? ' Wait an hour, then try again.' : ''}`);
    } finally {
      setRunning(false);
      refreshCacheStats();
    }
  }

  // (Plain per-session .txt export was replaced by the Total/New toggle +
  // per-folder formats below.)
  function copyNew() {
    if (!newSet.size) { logStep('No new links yet - run Scan new first.'); return; }
    navigator.clipboard.writeText([...newSet].join('\n') + '\n')
      .then(() => logStep(`Copied ${newSet.size} new links (${collected.size} total).`))
      .catch(() => logStep('Copy failed - try Export new instead.'));
  }

  // ── Export: one master JSON, one entry per folder ────────────────────────
  // The Total/New toggle only decides WHICH links go in; the shape is the same.
  // Folder ids stay the keys (names can repeat); names travel next to them.
  function collSnapshot() {
    const onlyNew = exportTarget === 'new';
    if (onlyNew && !newSet.size) return null;
    const out = {};
    Object.keys(collMap).sort().forEach((id) => {
      const urls = onlyNew ? [...collMap[id]].filter((u) => newSet.has(u)) : [...collMap[id]];
      if (urls.length) out[id] = urls;
    });
    return out;
  }

  function paintExportToggle() {
    paintToggle(expTotalBtn, exportTarget === 'total', '#3b82f6');
    paintToggle(expNewBtn, exportTarget === 'new', '#3b82f6');
  }

  function setExportTarget(t) {
    exportTarget = t;
    paintExportToggle();
  }

  // "natgeo" for a profile, "explore" or "reels" for those pages.
  const pageName = () => (location.pathname.split('/').filter(Boolean)[0] || 'this page');

  function downloadJson() {
    const collections = collSnapshot();
    if (!collections || !Object.keys(collections).length) {
      logStep(exportTarget === 'new' ? 'No new links yet - run Scan New first.' : 'No collections yet - run Start Scan first.');
      return;
    }
    const n = Object.keys(collections).length;
    const count = Object.values(collections).reduce((a, l) => a + l.length, 0);
    const names = {}, meta = {};
    Object.keys(collections).forEach((id) => {
      const name = id === 'uncategorized' ? 'Uncategorized' : id === 'page' ? pageName() : collNames[id];
      if (name) names[id] = name;
      meta[id] = { ...(name ? { name } : {}), platform: 'instagram', source_kind: id === 'page' ? 'page' : 'saved' };
    });
    const pics = previews ? previewsFor(collections) : {};
    const withPics = Object.keys(pics).length;
    const data = {
      app: 'bulkmedia-collector',
      exportedAt: new Date().toISOString(),
      flavor: exportTarget === 'new' ? 'new' : (n === 1 ? 'single' : 'total'),
      version: 2,
      platform: 'instagram',
      totalLinks: count,
      collections,
      collection_names: names,
      collection_meta: meta,
      ...(withPics ? { previews: pics } : {}),
    };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const a = Object.assign(document.createElement('a'), {
      href: URL.createObjectURL(blob),
      download: `instagram_collections_${Date.now()}.json`,
    });
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(a.href);
    logStep(`Downloaded JSON: ${n} collections, ${count} links${exportTarget === 'new' ? ' (new only)' : ''}${previews ? `, ${withPics} with a preview` : ''}.`);
    const posts = new Set(Object.values(collections).flat()).size;
    if (previews && withPics < posts) logStep(`${posts - withPics} posts have no preview, or theirs has expired. For all of them: Clear, then Start Scan.`);
  }

  function startAuto() {
    // Start respects the API / Scroll radio; API only works on /saved/ pages
    if (sourceMode === 'scroll') { startScrollMode(); return; }
    const ctx = getSavedContext();
    if (!ctx.isSaved) {
      // Multi can only be read through the API on a /saved/ page. Don't quietly
      // downgrade to a scroll run that could only ever see this one view.
      if (runMode === 'multi') { logStep('Multi reads every folder through the API - open your /saved/ page first.'); return; }
      startScrollMode(); return;
    }
    startApiMode();
  }

  function stop() {
    api.aborted = true;
    if (intervalId !== null) {
      clearInterval(intervalId);
      intervalId = null;
      setRunning(false);
    } else if (running()) {
      // An API run ends at its next check. Start stays off until then, so two
      // runs can never overlap.
      stopBtn.disabled = true;
      stopBtn.style.opacity = '0.4';
      setStatus('Stopping…');
    }
  }

  function copyLinks() {
    if (!collected.size) { logStep('Nothing to copy yet.'); return; }
    navigator.clipboard.writeText([...collected].join('\n') + '\n')
      .then(() => logStep(`Copied ${collected.size} links to clipboard.`))
      .catch(() => logStep('Copy failed - try Export instead.'));
  }

  // Clear wipes the session AND the cache - behind a styled in-panel confirm.
  function clearAll() {
    if (!confirmEl) return;
    confirmEl.style.display = 'block';
  }

  // The "clear cache" link in the stats line is the narrow one: it drops the
  // stored index (so the next scan crawls from zero) and leaves the links
  // already collected on screen alone. ✕ Clear is the one that wipes both.
  async function clearCacheOnly() {
    if (running()) { logStep('Stop the scan first - clearing the index mid-run would abort it.'); return; }
    await apiClearCache().catch(() => {});
    refreshCacheStats();
    logStep('Cache cleared - the index is empty. The links on screen are untouched; the next scan crawls from zero.');
  }

  async function doClear() {
    if (confirmEl) confirmEl.style.display = 'none';
    stop();
    while (running()) await sleepMs(100); // let a stopping run finish first
    collected.clear();
    newSet.clear();
    clearCollMap();
    await apiClearCache().catch(() => {});
    updateCount(); updateNewCount();
    refreshCacheStats();
    logStep('Cleared - cache wiped. Next scan starts from zero.');
  }

  // ── UI helpers ────────────────────────────────────────────────────────────
  // The status area is a run LOG, not a single line. setStatus() drives the live
  // line at the bottom (progress that overwrites itself); logStep() appends a
  // timestamped line to the history and drops the live line. That way the steps
  // of a run stay readable - and selectable/copyable - after they've scrolled
  // past, instead of every message wiping the previous one.
  const LOG_MAX = 200;
  let liveEl = null;
  // Sticky-to-end: follow new lines while you're at the bottom, stop following
  // the moment you scroll up to read or copy something.
  let stickEnd = true;
  const hhmmss = () => new Date().toTimeString().slice(0, 8);
  function logTrimScroll() {
    while (logEl.childElementCount > LOG_MAX) {
      if (logEl.firstElementChild === liveEl) break;
      logEl.removeChild(logEl.firstElementChild);
    }
    if (stickEnd) logEl.scrollTop = logEl.scrollHeight;
  }
  function setStatus(msg) {
    if (!logEl) return;
    if (!liveEl || liveEl.parentNode !== logEl) {
      liveEl = document.createElement('div');
      liveEl.style.color = '#c6c6c6';
      logEl.appendChild(liveEl);
    }
    liveEl.textContent = msg;
    logTrimScroll();
  }
  // A step is permanent: timestamped history line, live line retired. The stamp
  // is a dim span so the message itself stays the thing you read.
  function logStep(msg) {
    if (!logEl) return;
    if (liveEl && liveEl.parentNode === logEl) { logEl.removeChild(liveEl); liveEl = null; }
    const el = document.createElement('div');
    const stamp = document.createElement('span');
    stamp.textContent = `${hhmmss()}  `;
    stamp.style.color = '#484848';
    el.appendChild(stamp);
    el.appendChild(document.createTextNode(msg));
    logEl.appendChild(el);
    logTrimScroll();
  }

  function updateCount() {
    countEl.innerHTML = `<strong>${collected.size}</strong> links total`;
  }

  function updateNewCount() {
    if (!newCountEl) return;
    newCountEl.innerHTML = `<strong>${newSet.size}</strong> new posts`;
  }

  // 'uncategorized' (saved but in no folder) and 'page' (DOM-only, scroll mode)
  // are buckets, not real folders - they never need a name, so they're excluded
  // from the "named x/y" figure and always count as valid entries.
  const isPseudoColl = (id) => id === 'uncategorized' || id === 'page';
  const namedCount = () => {
    const ids = Object.keys(collMap).filter((id) => !isPseudoColl(id));
    return { known: ids.filter((id) => collNames[id]).length, total: ids.length };
  };

  function updateCollCount() {
    if (!collCountEl) return;
    const ids = Object.keys(collMap);
    collCountEl.innerHTML = `<strong>${ids.length}</strong> collection${ids.length !== 1 ? 's' : ''}`;
    if (namedEl) {
      const { known, total } = namedCount();
      namedEl.textContent = total ? `(${known}/${total} named)` : '';
      namedEl.style.color = (total && known >= total) ? '#4b7a52' : '#555';
      namedEl.title = 'of the folders in this scan, how many have a name read from your /saved/ menu - uncategorized never needs one';
    }
    paintCollPopup();
  }

  const escHtml = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  // Folder breakdown, shown in the centred overlay opened by the "list" button.
  // Folder ids are noise: they stay a dim grey, the name carries the row.
  let collSort = 'count'; // 'count' (biggest first) | 'name' (A-z)
  function collLabelHtml(id) {
    if (isPseudoColl(id)) return `<span>${escHtml(collLabel(id))}</span>`;
    const name = collNames[id];
    return name
      ? `<span>${escHtml(name)} <span style="color:#5f5f5f">(${escHtml(id)})</span></span>`
      : `<span style="color:#5f5f5f">${escHtml(id)} <span style="color:#7a5a1e">(no name)</span></span>`;
  }
  function sortedCollIds() {
    const ids = Object.keys(collMap);
    if (collSort === 'name') {
      ids.sort((a, b) => (collNames[a] || a).toLowerCase().localeCompare((collNames[b] || b).toLowerCase()));
    } else {
      ids.sort((a, b) => collMap[b].size - collMap[a].size || String(a).localeCompare(String(b)));
    }
    return ids;
  }
  function paintSortButtons() {
    const paint = (btn, on) => {
      if (!btn) return;
      btn.style.background = on ? '#2f2f2f' : '#1f1f1f';
      btn.style.color = on ? '#ddd' : '#777';
      btn.style.borderColor = on ? '#3a3a3a' : '#2b2b2b';
    };
    paint(sortNameBtn, collSort === 'name');
    paint(sortCountBtn, collSort === 'count');
  }
  function paintCollPopup() {
    if (!collPopListEl) return;
    const ids = sortedCollIds();
    const { known, total } = namedCount();
    // Names can exist for folders that hold no posts in this scan (a folder you
    // opened once, or an emptied folder). They're stored names, not part of the
    // x/y figure, so they're listed separately instead of inflating the count.
    const extra = Object.keys(collNames).filter((id) => !collMap[id] && !isPseudoColl(id));
    if (collPopTitleEl) {
      collPopTitleEl.textContent = ids.length
        ? `${ids.length} collections · ${total ? `named ${known}/${total}` : 'no named folders'}`
        : 'collections';
    }
    paintSortButtons();
    if (!ids.length) {
      collPopListEl.innerHTML = '<div style="color:#666">no folders yet - run a scan</div>';
      return;
    }
    collPopListEl.innerHTML = ids.map((id) => (
      `<div style="display:flex;justify-content:space-between;gap:10px;padding:2px 0;border-bottom:1px solid #1e1e1e">` +
      `${collLabelHtml(id)}<strong>${collMap[id].size}</strong></div>`
    )).join('') + (extra.length
      ? `<div style="margin-top:7px;color:#666;font-size:10px;line-height:1.5">+${extra.length} stored name${extra.length !== 1 ? 's' : ''} for folders with no posts in this scan: ${extra.map((id) => escHtml(collNames[id])).join(', ')}</div>`
      : '');
  }

  function clearCollMap() {
    thumbs.clear();
    Object.keys(collMap).forEach((k) => delete collMap[k]);
    updateCollCount();
  }

  // One post can sit in several folders: file its link under each of them.
  function addToCollMap(it, u) {
    if (it.t && it.c) thumbs.set(it.c, it.t);
    const ids = apiCollIds(it);
    if (!ids.length) {
      (collMap.uncategorized || (collMap.uncategorized = new Set())).add(u);
    } else {
      ids.forEach((id) => { (collMap[id] || (collMap[id] = new Set())).add(u); });
    }
  }

  // The saved API returns folder IDs but never names. The one reliable name
  // source is the page URL itself: /<user>/saved/<folder-slug>/<id>/.
  // Learned names persist in the store next to the index.
  const NAMES_KEY = 'names';
  const namesGet = () => withStore('readonly', (s) => s.get(NAMES_KEY));
  const namesSet = (m) => withStore('readwrite', (s) => s.put(m, NAMES_KEY));
  // Folder slug -> readable name. Shared by the URL learner and the menu scraper
  // so both produce identical labels.
  const slugToName = (slug) => { try { return decodeURIComponent(slug).replace(/[-_]+/g, ' ').trim(); } catch { return ''; } };
  function learnCollName() {
    try {
      const m = location.pathname.match(/\/saved\/([^/]+)\/(\d{5,})\/?/);
      if (!m) return;
      const id = m[2];
      const slug = slugToName(m[1]);
      if (slug && !collNames[id]) {
        collNames[id] = slug;
        namesSet({ ...collNames }).catch(() => {});
      }
    } catch {}
  }

  // Instagram's /saved/ page renders a sidebar of folders as
  // /<user>/saved/<slug>/<id>/ links - the only place the names exist, since
  // the API hands back IDs only. Read every one off the page and persist them.
  function scrapeNamesFromDom() {
    let n = 0;
    document.querySelectorAll('a[href]').forEach((a) => {
      const m = (a.getAttribute('href') || '').match(/\/saved\/([^/]+)\/(\d{5,})(?:\/|$)/);
      if (!m) return;
      const name = slugToName(m[1]);
      if (!name || collNames[m[2]] === name) return;
      collNames[m[2]] = name;
      n += 1;
    });
    // Some builds render the menu as <div>s with JS navigation, so no anchors to
    // read. The same paths still sit in the page's relay JSON (escaped as
    // \/saved\/<slug>\/<id>\/), so sweep the raw markup as a fallback.
    if (!n) {
      for (const m of (document.documentElement.innerHTML || '').matchAll(/\\?\/saved\\?\/([A-Za-z0-9%_.-]+)\\?\/(\d{5,})/g)) {
        const name = slugToName(m[1]);
        if (!name || collNames[m[2]] === name) continue;
        collNames[m[2]] = name;
        n += 1;
      }
    }
    if (n) { namesSet({ ...collNames }).catch(() => {}); updateCollCount(); }
    return n;
  }

  // The folder menu can be taller than its box, and Instagram only renders the
  // rows that are in view - so the scraper has to walk the list itself.
  function menuScroller() {
    for (const a of document.querySelectorAll('a[href]')) {
      if (!/\/saved\/[^/]+\/\d{5,}/.test(a.getAttribute('href') || '')) continue;
      for (let el = a.parentElement; el && el !== document.body; el = el.parentElement) {
        const oy = getComputedStyle(el).overflowY;
        if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 24) return el;
      }
    }
    return null;
  }

  // The real names, with their capitals, accents and emoji. URL slugs lose those.
  // Returns how many folders were named; 0 sends the caller to the page instead.
  async function fetchNamesFromApi() {
    let n = 0, cursor = '';
    for (let pg = 0; pg < 50; pg += 1) {
      const q = new URLSearchParams({
        collection_types: '["ALL_MEDIA_AUTO_COLLECTION","MEDIA"]', include_public_only: '0',
      });
      if (cursor) q.set('max_id', cursor);
      const res = await fetch(`/api/v1/collections/list/?${q}`, {
        headers: { 'X-IG-App-ID': appId(), 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'include',
      });
      if (!res.ok) break;
      const json = await res.json();
      (Array.isArray(json.items) ? json.items : []).forEach((c) => {
        const id = String((c && c.collection_id) || '');
        const name = String((c && c.collection_name) || '').trim();
        if (/^\d{5,}$/.test(id) && name) { collNames[id] = name; n += 1; }
      });
      if (!json.more_available || !json.next_max_id) break;
      cursor = json.next_max_id;
      await apiPace();
    }
    if (n) { await namesSet({ ...collNames }).catch(() => {}); updateCollCount(); }
    return n;
  }

  // Names button: read the saved page's folder menu. Already on a saved page =
  // read it now; anywhere else = hop to /<user>/saved/ with a flag that survives
  // the navigation, and the boot code below finishes the job there.
  const NAMES_FLAG = 'igbdl:scrape-names';
  async function scrapeCollectionNames() {
    const got = await fetchNamesFromApi().catch(() => 0);
    const after = namedCount();
    if (got && after.known >= after.total) {
      logStep(`⟳ names done: ${got} folder names read from your account.`);
      return;
    }
    if (!getSavedContext().isSaved) {
      const seg = (location.pathname.match(/^\/([^/]+)/) || [])[1] || '';
      if (!seg || /^(explore|reels|p|reel|stories|direct|accounts|saved|login|logout|privacy|legal|terms)$/i.test(seg)) {
        logStep('⟳ names: open your own profile once so I know which account\'s saved folders to read.');
        return;
      }
      try { sessionStorage.setItem(NAMES_FLAG, '1'); } catch {}
      logStep(`⟳ names: opening /${seg}/saved/ to read the folder menu…`);
      location.href = `/${seg}/saved/`;
      return;
    }
    const start = namedCount();
    logStep(`⟳ names: reading the saved menu (${start.total} folders in the index)…`);
    let box = null, prev = -1, stalls = 0;
    for (let step = 0; step < 80; step += 1) {
      scrapeNamesFromDom();
      const { known, total } = namedCount();
      setStatus(`⟳ names: ${known}/${total} folders named (step ${step + 1}${box ? '' : ', looking for the menu'}…)`);
      if (total && known >= total) { stalls = 3; break; }  // nothing left to learn
      if (known <= prev) stalls += 1; else stalls = 0;
      prev = known;
      if (stalls >= 3) break;                              // the menu stopped growing
      // The menu hydrates late and grows as it renders: re-find its scroll box.
      if (step % 4 === 0 || !box) box = menuScroller();
      if (box) {
        const before = box.scrollTop;
        box.scrollTop = Math.min(before + box.clientHeight * 0.85, box.scrollHeight);
        if (box.scrollTop === before) stalls += 1;         // already at the bottom
      }
      await sleepMs(400);
    }
    if (box) box.scrollTop = 0;                            // put the menu back
    const { known, total } = namedCount();
    if (Object.keys(collNames).length) {
      logStep(`⟳ names done: ${known}/${total} folders named${known >= total && total ? '' : ' - some rows never rendered, press ⟳ names again'}.`);
    } else {
      logStep('⟳ names: nothing read - the folder menu was not rendered on this page.');
    }
  }
  function collLabel(id) {
    if (id === 'uncategorized') return 'uncategorized';
    if (id === 'page') return 'this page';
    return collNames[id] ? `${collNames[id]} (${id})` : id;
  }

  // Always-visible label for what the numbers refer to, so "66 links" next to
  // "400 scanned" reads as "66 in this collection" instead of a contradiction.
  function updateScope() {
    if (!scopeEl) return;
    if (runMode === 'multi') { scopeEl.textContent = 'mode: multi - all collections'; return; }
    const ctx = getSavedContext();
    scopeEl.textContent = ctx.mode === 'single' && ctx.collectionId
      ? `mode: single - view: collection ${ctx.collectionId}`
      : ctx.isSaved ? 'mode: single - view: all saved' : 'mode: single - view: this page';
  }

  let busy = false;
  function running() { return busy; }

  function setRunning(r) {
    busy = r;
    startBtn.disabled = r;
    newScanBtn.disabled = r;
    modeSingleBtn.disabled = r;
    modeMultiBtn.disabled = r;
    srcApiBtn.disabled = r;
    srcScrollBtn.disabled = r || runMode === 'multi';
    stopBtn.disabled  = !r;
    startBtn.style.opacity = r ? '0.4' : '1';
    newScanBtn.style.opacity = r ? '0.4' : '1';
    stopBtn.style.opacity  = r ? '1'   : '0.4';
    paintModes(); paintSrc();
  }

  function paintToggle(btn, on, color) {
    if (!btn) return;
    if (btn.disabled) { btn.style.background = '#2a2a2a'; btn.style.opacity = '0.3'; return; }
    btn.style.background = on ? color : '#2a2a2a';
    btn.style.opacity = on ? '1' : '0.6';
  }

  function paintModes() {
    paintToggle(modeSingleBtn, runMode === 'single', '#22c55e');
    paintToggle(modeMultiBtn, runMode === 'multi', '#0ea5e9');
  }

  function paintSrc() {
    const apiOn = sourceMode === 'api';
    paintToggle(srcApiBtn, apiOn, '#0ea5e9');
    srcScrollBtn.disabled = running() || runMode === 'multi';
    paintToggle(srcScrollBtn, !apiOn, '#6366f1');
    if (srcDescEl) {
      srcDescEl.textContent = apiOn
        ? 'API reads your saved feed directly - complete even when the grid is broken. Best for Multi.'
        : (runMode === 'multi'
          ? 'Scroll is off in Multi mode - only API can group every folder.'
          : 'Scroll moves the page like you would and grabs visible links - fastest for one Single view.');
    }
    paintSettings();
  }

  // Picking a mode suggests its source (user can still override when idle).
  // Scroll is force-disabled in Multi: it can only ever see one view.
  function setRunMode(m) {
    if (running()) { setStatus('Stop the scan first to change mode.'); return; }
    runMode = m;
    sourceMode = (m === 'multi') ? 'api' : 'scroll';
    paintModes(); paintSrc();
    updateScope();
  }

  function setSource(m) {
    if (running()) { setStatus('Stop the scan first to change scan mode.'); return; }
    if (m === 'scroll' && runMode === 'multi') { setStatus('Scroll is off in Multi mode - only API sees every folder.'); return; }
    sourceMode = m;
    paintSrc();
  }

  // Stats: how much the cache already holds - read on page load, no Start needed.
  async function refreshCacheStats() {
    if (!cacheEl) return;
    try {
      const saved = await namesGet().catch(() => null);
      if (saved) Object.assign(collNames, saved);
      learnCollName();
      const resumed = await apiResume().catch(() => false);
      if (resumed) {
        cacheEl.innerHTML = `<strong>${api.buffer.length}</strong> in cache`;
      } else {
        cacheEl.innerHTML = '0 in cache';
      }
    } catch {
      cacheEl.innerHTML = 'cache unreadable';
    }
  }

  // ── Build panel ───────────────────────────────────────────────────────────
  const CSS = {
    panel: [
      'position:fixed', 'top:12px', 'right:14px', 'z-index:2147483647',
      'background:#0f0f0f', 'color:#e8e8e8', 'border:1px solid #2a2a2a',
      'border-radius:12px', 'padding:12px 14px 10px', 'width:262px',
      'font:12px/1.5 ui-monospace,monospace',
      'box-shadow:0 12px 40px rgba(0,0,0,.8)', 'user-select:none',
      'max-height:calc(100vh - 24px)', 'overflow-y:auto',
    ].join(';'),
    step:  'display:flex;gap:10px;margin-bottom:11px',
    num:   'flex-shrink:0;width:18px;height:18px;border-radius:50%;background:#1e1e1e;color:#666;font-size:10px;display:flex;align-items:center;justify-content:center;margin-top:1px',
    label: 'font-size:11px;color:#aaa;margin-bottom:3px',
    desc:  'font-size:10px;color:#555;margin-bottom:6px;line-height:1.45',
    row:   'display:flex;gap:6px;flex-wrap:wrap',
  };

  function mkBtn(id, label, bg, dimmed) {
    return `<button id="${id}" style="background:${bg};color:#fff;border:none;border-radius:6px;` +
      `padding:4px 10px;cursor:pointer;font:11px ui-monospace,monospace;` +
      `opacity:${dimmed ? '0.4' : '1'}" ${dimmed ? 'disabled' : ''}>${label}</button>`;
  }

  const panel = document.createElement('div');
  panel.id = '__igbdl__';
  panel.style.cssText = CSS.panel;

  // One subtle scrollbar for every scrollable thing in the panel (the log box,
  // the folder list, the panel itself on a short screen). WebKit needs the
  // pseudo-element rules, Firefox the two scrollbar-* properties.
  const scrollCss = document.createElement('style');
  scrollCss.textContent = [
    '#__igbdl__ *::-webkit-scrollbar{width:8px;height:8px}',
    '#__igbdl__ *::-webkit-scrollbar-track{background:transparent}',
    '#__igbdl__ *::-webkit-scrollbar-thumb{background:#2f2f2f;border:2px solid transparent;border-radius:8px;background-clip:content-box}',
    '#__igbdl__ *::-webkit-scrollbar-thumb:hover{background:#454545;background-clip:content-box}',
    '#__igbdl__ *::-webkit-scrollbar-corner{background:transparent}',
    '#__igbdl__ *{scrollbar-width:thin;scrollbar-color:#2f2f2f transparent}',
  ].join('\n');
  document.head.appendChild(scrollCss);

  panel.innerHTML = `
    <div id="__igbdl_hdr__" style="display:flex;align-items:center;justify-content:space-between;margin-bottom:11px">
      <strong style="font-size:13px;letter-spacing:.3px">IG Link Collector</strong>
      <div style="display:flex;gap:4px;align-items:center">
        <button id="__igbdl_top__" title="Jump to top" style="background:#2a2a2a;color:#fff;border:none;border-radius:4px;padding:0 8px;height:22px;line-height:22px;cursor:pointer;font:10px ui-monospace,monospace">⬆ TOP</button>
        <button id="__igbdl_min__" title="Minimise" style="background:#2a2a2a;color:#fff;border:none;border-radius:4px;width:22px;height:22px;padding:0;cursor:pointer;font:bold 12px/22px ui-monospace,monospace;text-align:center">-</button>
      </div>
    </div>

    <div id="__igbdl_body__">

      <div style="${CSS.label}">Mode</div>
      <div style="display:flex;gap:6px;margin-bottom:6px">
        <button id="__igbdl_mode_single__" style="flex:1;background:#2a2a2a;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace;opacity:0.6">Single</button>
        <button id="__igbdl_mode_multi__" style="flex:1;background:#0ea5e9;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">Multi</button>
      </div>
      <div style="${CSS.desc}">Whether you want to save a single collection or all of them</div>

      <div style="${CSS.label};margin-top:10px">Scan <a id="__igbdl_settings_link__" title="Show or hide the scroll settings" style="color:#777;text-decoration:underline;cursor:pointer">(settings)</a></div>
      <div style="display:flex;gap:6px;margin-bottom:6px">
        <button id="__igbdl_src_api__" style="flex:1;background:#0ea5e9;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">API Calls</button>
        <button id="__igbdl_src_scroll__" style="flex:1;background:#2a2a2a;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace;opacity:0.6">Auto Scroll</button>
      </div>
      <div id="__igbdl_src_desc__" style="${CSS.desc}">API reads your saved feed directly - complete even when the grid is broken. Best for Multi.</div>

      <div id="__igbdl_settings__" style="display:none;border-top:1px solid #1a1a1a;padding:8px 0 6px">
        <div style="${CSS.label}">Settings</div>
        <div id="__igbdl_scroll_settings__">
        <div style="display:flex;align-items:center;gap:6px;margin-bottom:5px">
          <span style="font-size:10px;color:#555;width:40px;flex-shrink:0">Speed</span>
          <input type="range" id="__igbdl_speed__" min="100" max="4000" step="100" value="${TICK_MS}" style="flex:1;accent-color:#6366f1;cursor:pointer">
          <span id="__igbdl_speed_val__" style="font-size:10px;color:#555;width:28px;text-align:right">${(TICK_MS/1000).toFixed(1)}s</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px">
          <span style="font-size:10px;color:#555;width:40px;flex-shrink:0">Scroll</span>
          <input type="range" id="__igbdl_dist__" min="20" max="150" step="5" value="${Math.round(SCROLL_DOWN*100)}" style="flex:1;accent-color:#6366f1;cursor:pointer">
          <span id="__igbdl_dist_val__" style="font-size:10px;color:#555;width:28px;text-align:right">${Math.round(SCROLL_DOWN*100)}%</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;margin-top:5px">
          <input type="checkbox" id="__igbdl_wiggle__" style="accent-color:#6366f1;cursor:pointer;margin:0;flex-shrink:0">
          <span style="font-size:10px;color:#555">Bounce scroll</span>
        </div>
        <div id="__igbdl_wiggle_opts__" style="display:none;margin-top:4px;padding-left:18px">
          <div style="display:flex;align-items:center;gap:6px;margin-bottom:4px">
            <span style="font-size:10px;color:#555;width:40px;flex-shrink:0">Steps</span>
            <input type="range" id="__igbdl_wsteps__" min="1" max="5" step="1" value="1" style="flex:1;accent-color:#6366f1;cursor:pointer">
            <span id="__igbdl_wsteps_val__" style="font-size:10px;color:#555;width:28px;text-align:right">1</span>
          </div>
          <div style="display:flex;align-items:center;gap:6px">
            <span style="font-size:10px;color:#555;width:40px;flex-shrink:0">Pause</span>
            <input type="range" id="__igbdl_wint__" min="0" max="3000" step="100" value="0" style="flex:1;accent-color:#6366f1;cursor:pointer">
            <span id="__igbdl_wint_val__" style="font-size:10px;color:#555;width:28px;text-align:right">0s</span>
          </div>
        </div>
        </div>
      </div>

      <div style="display:flex;gap:6px;margin:8px 0 6px">
        <button id="__igbdl_start__" style="flex:1;background:#22c55e;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">▶ Start Scan</button>
        <button id="__igbdl_newscan__" style="flex:1;background:#0ea5e9;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">∪ Scan New</button>
      </div>
      <div style="display:flex;gap:6px;margin-bottom:6px">
        <button id="__igbdl_stop__" disabled style="flex:1;background:#ef4444;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace;opacity:0.4">■ Stop</button>
        <button id="__igbdl_clear__" style="flex:1;background:#2a2a2a;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">✕ Clear</button>
      </div>
      <div style="${CSS.desc}">Scan New only scans for posts until it hits one that's already saved, then stops. Start Scan keeps going regardless.</div>
      <div id="__igbdl_prev_box__" style="margin-top:8px">
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer;margin-bottom:4px">
          <input type="checkbox" id="__igbdl_prev__" style="accent-color:#0ea5e9;cursor:pointer;margin:0;flex-shrink:0">
          <span style="${CSS.label};margin:0">Include previews</span>
        </label>
        <div style="${CSS.desc}">See the pictures in BulkMedia before you download. Turn it on before you scan. Previews work for a few days.</div>
      </div>

      <div style="border-top:1px solid #1a1a1a;padding-top:8px;margin-top:2px">
        <div style="${CSS.label}">Stats</div>
        <div style="display:flex;align-items:baseline;gap:5px;flex-wrap:wrap;${CSS.label}">
          <span id="__igbdl_count__"><strong>0</strong> links total</span>
          <span style="font-size:10px;color:#555">(<span id="__igbdl_cache__">reading cache…</span><a id="__igbdl_clearcache__" title="Clear the stored index - the links already collected stay on screen" style="color:#5b7fa6;cursor:pointer;text-decoration:none"> - clear cache</a>)</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;${CSS.label}">
          <span id="__igbdl_collcount__" title="Show the folder breakdown" style="cursor:pointer;text-decoration:underline"><strong>0</strong> collections</span>
          <span id="__igbdl_named__" style="font-size:10px;color:#555"></span>
          <button id="__igbdl_names__" title="Fetch the name of every collection from your saved screen" style="background:#181818;color:#666;border:1px solid #262626;border-radius:4px;padding:0 5px;height:15px;line-height:13px;cursor:pointer;font:9px ui-monospace,monospace;opacity:.85">fetch names</button>
        </div>
        <div id="__igbdl_newcount__" style="${CSS.label}"><strong>0</strong> new posts</div>
      </div>

      <div style="border-top:1px solid #1a1a1a;padding-top:8px;margin-top:2px">
        <div style="${CSS.label}">Export</div>
        <div style="display:flex;gap:6px;margin-bottom:6px">
          <button id="__igbdl_exp_total__" style="flex:1;background:#3b82f6;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">Total</button>
          <button id="__igbdl_exp_new__" style="flex:1;background:#2a2a2a;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace;opacity:0.6">New</button>
        </div>
        <button id="__igbdl_export_json__" style="display:block;width:100%;background:#8b5cf6;color:#fff;border:none;border-radius:6px;padding:5px 0;margin-bottom:6px;cursor:pointer;font:11px ui-monospace,monospace">⤓ Download JSON</button>
        <div style="display:flex;gap:6px;margin-bottom:6px">
          <button id="__igbdl_copy__" style="flex:1;background:#0d9488;color:#fff;border:none;border-radius:6px;padding:5px 0;cursor:pointer;font:11px ui-monospace,monospace">Copy total</button>
          <button id="__igbdl_copy_new__" style="flex:1;background:#0d9488;color:#fff;border:none;border-radius:6px;padding:5px 0;cursor:pointer;font:11px ui-monospace,monospace">Copy new</button>
        </div>
      </div>

      <div style="border-top:1px solid #1a1a1a;padding-top:8px;margin-top:2px">
        <div id="__igbdl_log__" style="height:64px;min-height:32px;overflow-y:auto;background:#0a0a0a;border:1px solid #1f1f1f;border-radius:8px;padding:6px 8px;font:10px/1.55 ui-monospace,monospace;color:#8d8d8d;user-select:text;cursor:text;white-space:pre-wrap;word-break:break-word"></div>
      </div>

    </div>

    <div id="__igbdl_collpop__" style="display:none;position:absolute;inset:0;background:rgba(10,10,10,.5);backdrop-filter:blur(5px);-webkit-backdrop-filter:blur(5px);border-radius:12px;z-index:2147483647;padding:12px;align-items:center;justify-content:center">
      <div style="width:100%;max-height:50%;margin:auto;display:flex;flex-direction:column;background:#141414;border:1px solid #2a2a2a;border-radius:10px;overflow:hidden;font:11px/1.55 ui-monospace,monospace;color:#e8e8e8">
        <div style="display:flex;align-items:center;gap:6px;padding:6px 9px;border-bottom:1px solid #232323;background:#181818">
          <span id="__igbdl_collpop_title__" style="flex:1;min-width:0;font-size:10px;color:#999;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">collections</span>
          <button id="__igbdl_sort_name__" title="Sort by name" style="background:#1f1f1f;color:#777;border:1px solid #2b2b2b;border-radius:4px;padding:0 6px;height:17px;line-height:15px;cursor:pointer;font:9px ui-monospace,monospace">A-z</button>
          <button id="__igbdl_sort_count__" title="Sort by post count" style="background:#1f1f1f;color:#777;border:1px solid #2b2b2b;border-radius:4px;padding:0 6px;height:17px;line-height:15px;cursor:pointer;font:9px ui-monospace,monospace">count</button>
          <button id="__igbdl_collpop_close__" title="Close" style="background:#232323;color:#aaa;border:none;border-radius:4px;width:18px;height:18px;padding:0;cursor:pointer;font:bold 11px/16px ui-monospace,monospace;text-align:center">×</button>
        </div>
        <div id="__igbdl_collpop_list__" style="overflow-y:auto;min-height:0;padding:6px 9px;user-select:text"></div>
      </div>
    </div>

    <div id="__igbdl_confirm__" style="display:none;position:absolute;inset:0;background:rgba(0,0,0,.6);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);border-radius:12px;padding:18px 14px;font:11px/1.6 ui-monospace,monospace;color:#e8e8e8;z-index:2147483647">
      <div style="font-size:12px;margin-bottom:6px"><strong>Wipe everything?</strong></div>
      <div style="color:#aaa;margin-bottom:12px">This deletes the collected links AND the saved cache on this device. The next scan downloads all pages again from scratch.</div>
      <div style="display:flex;gap:6px">
        <button id="__igbdl_confirm_yes__" style="flex:1;background:#ef4444;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">Yes, wipe it</button>
        <button id="__igbdl_confirm_no__" style="flex:1;background:#2a2a2a;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">Cancel</button>
      </div>
    </div>

    <div id="__igbdl_namesconfirm__" style="display:none;position:absolute;inset:0;background:rgba(0,0,0,.6);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);border-radius:12px;padding:18px 14px;font:11px/1.6 ui-monospace,monospace;color:#e8e8e8;z-index:2147483647">
      <div style="font-size:12px;margin-bottom:6px"><strong>Fetch collection names?</strong></div>
      <div style="color:#aaa;margin-bottom:12px">Reads the name of every collection from your account. If Instagram doesn't answer, it opens your saved screen and reads the names there.</div>
      <div style="display:flex;gap:6px">
        <button id="__igbdl_namesconfirm_ok__" style="flex:1;background:#0ea5e9;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">Ok</button>
        <button id="__igbdl_namesconfirm_no__" style="flex:1;background:#2a2a2a;color:#fff;border:none;border-radius:6px;padding:6px 0;cursor:pointer;font:11px ui-monospace,monospace">Cancel</button>
      </div>
    </div>
  `;

  // ── Wire up references ────────────────────────────────────────────────────
  const startBtn    = panel.querySelector('#__igbdl_start__');
  const stopBtn     = panel.querySelector('#__igbdl_stop__');
  const copyBtn     = panel.querySelector('#__igbdl_copy__');
  const clearBtn    = panel.querySelector('#__igbdl_clear__');
  const newScanBtn  = panel.querySelector('#__igbdl_newscan__');
  const copyNewBtn  = panel.querySelector('#__igbdl_copy_new__');
  const newCountEl  = panel.querySelector('#__igbdl_newcount__');
  const minBtn      = panel.querySelector('#__igbdl_min__');
  const bodyEl      = panel.querySelector('#__igbdl_body__');
  const countEl     = panel.querySelector('#__igbdl_count__');
  const scopeEl      = null; // scope line removed from stats (kept out of the way)
  const logEl        = panel.querySelector('#__igbdl_log__');
  const topBtn       = panel.querySelector('#__igbdl_top__');
  const hdrEl        = panel.querySelector('#__igbdl_hdr__');
  const speedSlider  = panel.querySelector('#__igbdl_speed__');
  const distSlider   = panel.querySelector('#__igbdl_dist__');
  const wiggleChk    = panel.querySelector('#__igbdl_wiggle__');
  const previewChk   = panel.querySelector('#__igbdl_prev__');
  const previewBox   = panel.querySelector('#__igbdl_prev_box__');
  const wiggleOptsEl = panel.querySelector('#__igbdl_wiggle_opts__');
  const wStepsSlider = panel.querySelector('#__igbdl_wsteps__');
  const wIntSlider   = panel.querySelector('#__igbdl_wint__');
  const speedValEl   = panel.querySelector('#__igbdl_speed_val__');
  const distValEl    = panel.querySelector('#__igbdl_dist_val__');
  const wStepsValEl  = panel.querySelector('#__igbdl_wsteps_val__');
  const wIntValEl    = panel.querySelector('#__igbdl_wint_val__');
  const modeSingleBtn = panel.querySelector('#__igbdl_mode_single__');
  const modeMultiBtn  = panel.querySelector('#__igbdl_mode_multi__');
  const srcApiBtn     = panel.querySelector('#__igbdl_src_api__');
  const srcScrollBtn  = panel.querySelector('#__igbdl_src_scroll__');
  const srcDescEl     = panel.querySelector('#__igbdl_src_desc__');
  const cacheEl       = panel.querySelector('#__igbdl_cache__');
  const settingsEl   = panel.querySelector('#__igbdl_settings__');
  const settingsLink = panel.querySelector('#__igbdl_settings_link__');
  const clearCacheLink = panel.querySelector('#__igbdl_clearcache__');
  const collCountEl  = panel.querySelector('#__igbdl_collcount__');
  const namesBtn     = panel.querySelector('#__igbdl_names__');
  const namesConfirmEl = panel.querySelector('#__igbdl_namesconfirm__');
  const namesOkBtn   = panel.querySelector('#__igbdl_namesconfirm_ok__');
  const namesCancelBtn = panel.querySelector('#__igbdl_namesconfirm_no__');
  const namedEl      = panel.querySelector('#__igbdl_named__');
  const exportJsonBtn = panel.querySelector('#__igbdl_export_json__');
  const expTotalBtn  = panel.querySelector('#__igbdl_exp_total__');
  const expNewBtn    = panel.querySelector('#__igbdl_exp_new__');
  const confirmEl    = panel.querySelector('#__igbdl_confirm__');
  const confirmYesBtn = panel.querySelector('#__igbdl_confirm_yes__');
  const confirmNoBtn = panel.querySelector('#__igbdl_confirm_no__');
  const collPopEl    = panel.querySelector('#__igbdl_collpop__');
  const collPopListEl = panel.querySelector('#__igbdl_collpop_list__');
  const collPopTitleEl = panel.querySelector('#__igbdl_collpop_title__');
  const collPopCloseBtn = panel.querySelector('#__igbdl_collpop_close__');
  const sortNameBtn = panel.querySelector('#__igbdl_sort_name__');
  const sortCountBtn = panel.querySelector('#__igbdl_sort_count__');

  topBtn.addEventListener('click', () => window.scrollTo({ top: 0, behavior: 'smooth' }));
  startBtn.addEventListener('click', () => { window.scrollTo(0, 0); startAuto(); });
  stopBtn.addEventListener('click',  stop);
  copyBtn.addEventListener('click',     copyLinks);
  clearBtn.addEventListener('click',    clearAll);
  newScanBtn.addEventListener('click', () => { window.scrollTo(0, 0); startNewScan(); });
  copyNewBtn.addEventListener('click',   copyNew);
  expTotalBtn.addEventListener('click', () => setExportTarget('total'));
  expNewBtn.addEventListener('click', () => setExportTarget('new'));
  confirmYesBtn.addEventListener('click', doClear);
  confirmNoBtn.addEventListener('click', () => { confirmEl.style.display = 'none'; });
  clearCacheLink.addEventListener('click', () => { clearCacheOnly().catch(() => {}); });
  // The settings block is scroll-only now: the API call pace is fixed, so in API
  // mode the "(settings)" link has nothing to open and stays inert.
  let settingsOpen = false;
  const settingsUsable = () => sourceMode === 'scroll';
  function paintSettings() {
    const usable = settingsUsable();
    if (!usable) settingsOpen = false;
    settingsEl.style.display = (usable && settingsOpen) ? '' : 'none';
    settingsLink.style.color = usable ? (settingsOpen ? '#b4b4b4' : '#777') : '#444';
    settingsLink.style.cursor = usable ? 'pointer' : 'default';
    previewBox.style.display = sourceMode === 'api' ? '' : 'none'; // scrolling sees links only
  }
  settingsLink.addEventListener('click', () => {
    if (!settingsUsable()) return;
    settingsOpen = !settingsOpen;
    paintSettings();
  });
  // Folder list is a centred overlay opened by the underlined collections count.
  function openCollPopup() {
    learnCollName();
    paintCollPopup();
    collPopEl.style.display = 'flex';
  }
  function closeCollPopup() { collPopEl.style.display = 'none'; }
  collCountEl.addEventListener('click', openCollPopup);
  collPopCloseBtn.addEventListener('click', closeCollPopup);
  sortNameBtn.addEventListener('click', () => { collSort = 'name'; paintCollPopup(); });
  sortCountBtn.addEventListener('click', () => { collSort = 'count'; paintCollPopup(); });
  // Follow the log while the reader is at the bottom; let go when they scroll up.
  logEl.addEventListener('scroll', () => {
    stickEnd = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 24;
  });
  // "fetch names" explains itself first: it leaves this page for the saved
  // screen and scrolls it, which is worth a confirm.
  namesBtn.addEventListener('click', () => { namesConfirmEl.style.display = 'block'; });
  namesOkBtn.addEventListener('click', () => {
    namesConfirmEl.style.display = 'none';
    scrapeCollectionNames().catch(() => {});
  });
  namesCancelBtn.addEventListener('click', () => { namesConfirmEl.style.display = 'none'; });
  // Click the dimmed area (not the list itself) to dismiss.
  collPopEl.addEventListener('click', (e) => { if (e.target === collPopEl) closeCollPopup(); });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    closeCollPopup();
    namesConfirmEl.style.display = 'none';
    confirmEl.style.display = 'none';
  });
  modeSingleBtn.addEventListener('click', () => setRunMode('single'));
  modeMultiBtn.addEventListener('click', () => setRunMode('multi'));
  srcApiBtn.addEventListener('click', () => setSource('api'));
  srcScrollBtn.addEventListener('click', () => setSource('scroll'));
  exportJsonBtn.addEventListener('click', downloadJson);

  // Availability probe: is the saved API reachable right now?
  async function refreshApiCheck() {
    const ctx = getSavedContext();
    if (!ctx.isSaved) {
      if (srcDescEl && sourceMode === 'api') srcDescEl.textContent = 'API only works on /saved/ pages - Scroll handles this page.';
      return;
    }
    if (srcDescEl) srcDescEl.textContent = 'API: checking…';
    const ok = await checkApiAvailable();
    paintSrc();
    if (!ok && sourceMode === 'api' && !running() && runMode === 'single') {
      sourceMode = 'scroll';
      paintSrc();
      logStep('API unreachable - switched to Scroll.');
    } else if (!ok && sourceMode === 'api' && !running()) {
      logStep('API unreachable - Multi needs API. Try again later.');
    }
  }

  speedSlider.addEventListener('input', () => {
    TICK_MS = +speedSlider.value;
    speedValEl.textContent = (TICK_MS / 1000).toFixed(1) + 's';
    if (intervalId !== null) {
      clearInterval(intervalId);
      intervalId = setInterval(tick, TICK_MS);
    }
  });
  distSlider.addEventListener('input', () => {
    SCROLL_DOWN = +distSlider.value / 100;
    distValEl.textContent = distSlider.value + '%';
  });
  previewChk.checked = previews;
  previewChk.addEventListener('change', () => {
    previews = previewChk.checked;
    try { localStorage.setItem(PREVIEWS_KEY, previews ? '1' : '0'); } catch {}
    if (previews && api.buffer.length && !api.buffer.every((it) => it.t)) {
      logStep('Previews are kept for posts scanned from now on. For all posts: Clear, then Start Scan.');
    }
  });
  wiggleChk.addEventListener('change', () => {
    wiggle = wiggleChk.checked;
    wiggleOptsEl.style.display = wiggle ? '' : 'none';
  });
  wStepsSlider.addEventListener('input', () => {
    wiggleSteps = +wStepsSlider.value;
    wStepsValEl.textContent = wiggleSteps;
  });
  wIntSlider.addEventListener('input', () => {
    wiggleIntervalMs = +wIntSlider.value;
    wIntValEl.textContent = (wiggleIntervalMs / 1000).toFixed(1) + 's';
  });

  // ── Minimise toggle ───────────────────────────────────────────────────────
  let minimised = true;
  bodyEl.style.display     = 'none';
  hdrEl.style.marginBottom = '0';
  minBtn.textContent   = '+';
  minBtn.addEventListener('click', () => {
    minimised = !minimised;
    bodyEl.style.display      = minimised ? 'none' : '';
    hdrEl.style.marginBottom  = minimised ? '0' : '11px';
    minBtn.textContent        = minimised ? '+' : '-';
  });

  // ── Draggable panel ───────────────────────────────────────────────────────
  let dragging = false, ox = 0, oy = 0;
  panel.addEventListener('mousedown', e => {
    if (['BUTTON', 'SPAN', 'A', 'INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
    // Overlays (folder list, clear confirm) cover the panel: a click there is a
    // click, not the start of a panel drag.
    if ((collPopEl && collPopEl.contains(e.target)) || (confirmEl && confirmEl.contains(e.target))
      || (namesConfirmEl && namesConfirmEl.contains(e.target))) return;
    dragging = true;
    const r = panel.getBoundingClientRect();
    ox = e.clientX - r.left;
    oy = e.clientY - r.top;
    e.preventDefault();
  });
  document.addEventListener('mousemove', e => {
    if (!dragging) return;
    panel.style.right = 'auto';
    panel.style.left  = `${e.clientX - ox}px`;
    panel.style.top   = `${e.clientY - oy}px`;
  });
  document.addEventListener('mouseup', () => { dragging = false; });

  // ── Inject panel + SPA URL polling ───────────────────────────────────────
  document.body.appendChild(panel);
  panel.style.display = onTargetPage() ? '' : 'none';
  paintModes(); paintSrc(); paintExportToggle(); paintSettings();
  refreshApiCheck();
  updateScope();
  learnCollName();
  refreshCacheStats().then(() => logStep(
    api.buffer.length
      ? `ready - ${api.buffer.length} saved in cache · ${Object.keys(collNames).length} folder names stored (matched against the data after a scan)`
      : 'ready - cache empty, the first Start Scan will crawl everything'
  )).then(() => {
    const days = api.buffer.length && api.born ? Math.floor((Date.now() - api.born) / 86400000) : 0;
    if (days >= API_CFG.STALE_DAYS) logStep(`The index was started ${days} days ago. New saves are still found, but posts you moved or unsaved need Clear + Start Scan.`);
  }).catch(() => {});

  // A ⟳ names click made on another page finishes here: the flag survives the
  // navigation, so one click = go to /saved/ and read the folder names.
  (async () => {
    let want = null;
    try { want = sessionStorage.getItem(NAMES_FLAG); } catch {}
    if (!want || !getSavedContext().isSaved) return;
    try { sessionStorage.removeItem(NAMES_FLAG); } catch {}
    await scrapeCollectionNames();
  })();

  let lastUrl = location.href;
  setInterval(() => {
    // Re-inject if Instagram's SPA navigation removed us from the DOM
    if (!document.body.contains(panel)) document.body.appendChild(panel);
    const url = location.href;
    if (url !== lastUrl) {
      lastUrl = url;
      panel.style.display = onTargetPage() ? '' : 'none';
      if (!onTargetPage() && intervalId) stop();
      if (onTargetPage()) { refreshApiCheck(); updateScope(); learnCollName(); updateCollCount(); }
    }
  }, 500);

})();
