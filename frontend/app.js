'use strict';
/* BulkMedia frontend. Runs inside pywebview (real downloads) or as a plain
 * page (preview + demo run), so every bridge call is guarded. */

const $ = (id) => document.getElementById(id);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const nf = (n) => Number(n || 0).toLocaleString();
const api = () => (window.pywebview && window.pywebview.api) || null;
const hasBridge = () => !!api();
const plural = (n, one, many) => `${nf(n)} ${n === 1 ? one : (many || one + 's')}`;

function toast(msg, isErr) {
  const d = document.createElement('div');
  d.className = 'toast' + (isErr ? ' err' : '');
  d.textContent = msg;
  $('toasts').appendChild(d);
  setTimeout(() => d.remove(), isErr ? 6000 : 3800);
}
async function copyText(t, okMsg) {
  try { await navigator.clipboard.writeText(t); toast(okMsg || 'Copied.'); }
  catch (e) {
    const ta = Object.assign(document.createElement('textarea'), { value: t });
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast(okMsg || 'Copied.'); } catch (e2) { toast('Copy failed.', true); }
    ta.remove();
  }
}

/* ═════════════ settings (persisted) ═════════════ */
const DEFAULTS = {
  out: 'downloads', folders: 'name',
  kind: 'video', vq: 'best', container: 'mp4', aq: '192',
  embedmeta: true, embedthumb: false, dry: false,
  tmpl: '{shortcode}',
  cookies: '', mode: 'fallback',
  pace: 'balanced',
  loginLimit: '50', proxy: '',
  meta: true, coauthor: 'auto',
};
const S = (() => {
  try { return { ...DEFAULTS, ...JSON.parse(localStorage.getItem('bm.settings') || '{}') }; }
  catch (e) { return { ...DEFAULTS }; }
})();
let savedTimer = 0;
function saveSettings() {
  try { localStorage.setItem('bm.settings', JSON.stringify(S)); } catch (e) { /* private mode */ }
  const n = $('saved-note');
  n.classList.add('show');
  clearTimeout(savedTimer);
  savedTimer = setTimeout(() => n.classList.remove('show'), 1200);
  renderSummary();
}

// segmented controls: <div class="seg" id="f-x"><button data-v>
function bindSeg(id, key, after) {
  const box = $(id);
  const paint = () => $$('button', box).forEach(b => b.classList.toggle('on', b.dataset.v === S[key]));
  box.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-v]');
    if (!b) return;
    S[key] = b.dataset.v; paint(); saveSettings(); after && after();
  });
  paint();
}
function bindCheck(id, key, after) {
  const el = $(id);
  el.checked = !!S[key];
  el.addEventListener('change', () => { S[key] = el.checked; saveSettings(); after && after(); });
}
function bindValue(id, key, after) {
  const el = $(id);
  el.value = S[key];
  if (el.value !== S[key] && el.tagName === 'SELECT') { S[key] = el.value; }
  el.addEventListener('change', () => { S[key] = el.value.trim(); saveSettings(); after && after(); });
}

bindSeg('f-folders', 'folders', renderCollections);
bindSeg('f-kind', 'kind', paintFormat);
bindSeg('f-mode', 'mode', paintModeHint);
bindSeg('f-pace', 'pace', paintPaceHint);
bindValue('f-vq', 'vq'); bindValue('f-container', 'container'); bindValue('f-aq', 'aq');
bindValue('f-coauthor', 'coauthor', paintCoauthor);
bindCheck('f-embedmeta', 'embedmeta'); bindCheck('f-embedthumb', 'embedthumb');
bindCheck('f-dry', 'dry'); bindCheck('f-meta', 'meta', paintCoauthor);
bindValue('f-out', 'out', () => { updateOutAbs(); renderTarget(); });
$('f-out').addEventListener('input', debounce(updateOutAbs, 250));
bindValue('f-cookies', 'cookies', () => paintCookieState());
bindValue('f-loginlimit', 'loginLimit', paintLoginUsage);
bindValue('f-proxy', 'proxy', () => paintProxy());

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

function paintFormat() {
  $('fmt-video').classList.toggle('hidden', S.kind !== 'video');
  $('fmt-audio').classList.toggle('hidden', S.kind !== 'audio');
}
const MODE_HINTS = {
  fallback: 'Tries without logging in first, and only uses your login for posts that need it. If Instagram blocks downloads without login, the run stops and asks you first.',
  always: 'Sends cookies on every request. Every request is tied to your account, which is the riskiest choice.',
  never: 'Ignores the cookies file. Private and age-gated posts will fail.',
};
function paintModeHint() { $('mode-hint').textContent = MODE_HINTS[S.mode] || ''; }
const PACE_HINTS = {
  off: 'Fastest, but Instagram usually starts refusing requests after a few hundred posts.',
  fast: 'Fine for small batches (under ~200 posts).',
  balanced: 'Recommended. Roughly 400–500 posts an hour.',
  gentle: 'For very large archives or an account that was recently throttled.',
};
function paintPaceHint() { $('pace-hint').textContent = PACE_HINTS[S.pace] || ''; }
const COAUTHOR_HINTS = {
  auto: 'Reuses what yt-dlp already downloaded (no extra requests), then falls back to the public page. Your login is only used when Login allows it.',
  ytdlp: 'Never adds a request. Collaborators are only known when yt-dlp already saw them.',
  cookies: 'At most one signed-in request per post that yt-dlp could not cover.',
  web: 'One extra public-page request per post, every time.',
};
function paintCoauthor() {
  $('f-coauthor').disabled = !S.meta;
  $('coauthor-hint').textContent = S.meta ? (COAUTHOR_HINTS[S.coauthor] || '') : 'Details are off, so no co-author lookups run.';
}

function renderSummary() {
  $('sum-out').textContent = shortPath(outAbs || S.out || 'downloads', 3);
  $('sum-out').title = outAbs || S.out || '';
  const q = S.vq === 'best' ? 'best quality' : S.vq;
  $('sum-format').textContent = S.dry ? 'Dry run · metadata only'
    : S.kind === 'audio' ? `Audio · MP3 ${S.aq} kbps`
    : S.kind === 'thumb' ? 'Cover images only'
    : `Video · ${q}${S.container !== 'mp4' ? ' · ' + S.container.toUpperCase() : ''}`;
  $('sum-names').textContent = S.tmpl;
  const sl = $('sum-login');
  if (S.mode === 'never') { sl.textContent = 'Off'; sl.classList.remove('warn'); }
  else if (S.cookies) { sl.textContent = `${baseName(S.cookies)} · ${S.mode === 'always' ? 'always' : 'when needed'}`; sl.classList.remove('warn'); }
  else { sl.textContent = 'No cookies.txt'; sl.classList.add('warn'); }
  $('sum-pace').textContent = { off: 'Off', fast: 'Fast', balanced: 'Balanced', gentle: 'Gentle' }[S.pace] + (S.proxy ? ' · proxy' : '');
}
const baseName = (p) => String(p || '').split(/[\\/]/).pop();

/* ═════════════ views, sheet, shortcuts ═════════════ */
function show(view) {
  $$('.rail-btn[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  $$('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + view));
  if (view === 'library') renderLib();
}
$$('.rail-btn[data-view]').forEach(b => b.addEventListener('click', () => show(b.dataset.view)));

function openSheet(sec) {
  closePeek();
  $('sheet').classList.add('open'); $('sheet').setAttribute('aria-hidden', 'false');
  $('scrim').classList.add('open');
  if (sec) {
    const el = $('sec-' + sec);
    if (el) {
      $('sheet-body').scrollTo({ top: el.offsetTop - 4 });
      el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
    }
  }
  paintSheetNav();
}
function closeSheet() {
  $('sheet').classList.remove('open'); $('sheet').setAttribute('aria-hidden', 'true');
  if (!$('peek').classList.contains('open')) $('scrim').classList.remove('open');
}
$$('[data-sheet]').forEach(b => b.addEventListener('click', () => openSheet(b.dataset.sheet)));
$('sheet-close').addEventListener('click', closeSheet);
$('scrim').addEventListener('click', () => { closeSheet(); closePeek(); });
$('sheet-nav').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-sec]');
  if (b) $('sheet-body').scrollTo({ top: $('sec-' + b.dataset.sec).offsetTop - 4 });
});
function paintSheetNav() {
  const top = $('sheet-body').scrollTop + 40;
  let cur = 'output';
  $$('.sec').forEach(s => { if (s.offsetTop <= top) cur = s.id.slice(4); });
  $$('#sheet-nav button').forEach(b => b.classList.toggle('on', b.dataset.sec === cur));
}
$('sheet-body').addEventListener('scroll', paintSheetNav);

document.addEventListener('keydown', (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable;
  if (e.key === 'Escape') { closeSheet(); closePeek(); return; }
  if ((e.ctrlKey || e.metaKey) && e.key === ',') { e.preventDefault(); openSheet('output'); return; }
  if ((e.ctrlKey || e.metaKey) && e.key === '1') { e.preventDefault(); show('download'); return; }
  if ((e.ctrlKey || e.metaKey) && e.key === '2') { e.preventDefault(); show('library'); return; }
  if (typing) return;
  if (e.key === '/' && $('view-library').classList.contains('active')) { e.preventDefault(); $('q').focus(); }
});

/* ═════════════ bridge boot ═════════════ */
let outAbs = '';
let pollTimer = 0;
function startPolling(fast) {
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try { (await api().get_events() || []).forEach(onEvent); } catch (e) { /* skip tick */ }
  }, fast ? 150 : 700);
}
window.addEventListener('pywebviewready', () => {
  $('bridge-note').textContent = '';
  startPolling(false);
  checkStatus(); updateOutAbs(); scanCookies(false); initTemplates(); refreshLibrary(); paintLoginUsage();
});

/* ═════════════ source: choose / paste / drop ═════════════ */
let src = null;          // detect_source result
let srcPath = null;      // real path (bridge) or file name (preview)
let profileUrl = null;   // single pasted profile/channel/playlist URL
let colls = [];          // [{id, name, custom, count, platform, kind, on}]

$('btn-choose').addEventListener('click', (e) => { e.stopPropagation(); chooseFile(); });
$('drop').addEventListener('click', chooseFile);
$('drop').addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); chooseFile(); } });
$('btn-change').addEventListener('click', resetSource);
const COLLECTOR_URL = 'https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js';
$('btn-collector').addEventListener('click', () =>
  copyText(COLLECTOR_URL, 'Collector link copied. Install Tampermonkey, then open the link in your browser and press Install.'));

async function chooseFile() {
  if (hasBridge()) {
    try { const p = await api().pick_path('urls'); if (p) detectFile(p); }
    catch (e) { toast(String(e), true); }
  } else $('file-src').click();
}
$('file-src').addEventListener('change', (e) => { if (e.target.files[0]) sniffFile(e.target.files[0]); e.target.value = ''; });

// window-wide drop: anywhere on the Download view works
['dragenter', 'dragover'].forEach(t => document.addEventListener(t, (e) => {
  if (!e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return;
  e.preventDefault();
  if ($('view-download').classList.contains('active') && !running) $('drop').classList.add('over');
}));
document.addEventListener('dragleave', (e) => { if (!e.relatedTarget) $('drop').classList.remove('over'); });
document.addEventListener('drop', (e) => {
  if (!e.dataTransfer || !e.dataTransfer.files.length) return;
  e.preventDefault();
  $('drop').classList.remove('over');
  const f = e.dataTransfer.files[0];
  if ($('view-library').classList.contains('active')) { readLogFiles(e.dataTransfer.files); return; }
  if (running) { toast('A run is in progress. Stop it before loading another file.', true); return; }
  // pywebview attaches the real path when a Python drop handler is bound;
  // app.py also queues it as a `file_dropped` event as a backup.
  const full = f.pywebviewFullPath || f.path;
  if (hasBridge() && full) { detectFile(full); return; }
  if (hasBridge()) { pendingDropName = f.name; setTimeout(() => { if (pendingDropName) sniffFile(f); }, 600); return; }
  sniffFile(f);
});
let pendingDropName = null;

$('btn-paste').addEventListener('click', (e) => {
  e.stopPropagation();
  $('paste').classList.remove('hidden'); $('drop').classList.add('hidden');
  $('paste-text').focus();
});
$('btn-paste-cancel').addEventListener('click', () => { $('paste').classList.add('hidden'); $('drop').classList.remove('hidden'); });
$('btn-paste-add').addEventListener('click', addPasted);
$('paste-text').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) addPasted(); });

const PROFILE_RE = /(youtube\.com\/(@[^/?#]+|channel\/|c\/|user\/|playlist\?)|tiktok\.com\/@[^/?#]+\/?$|instagram\.com\/[A-Za-z0-9._]+\/?$)/i;
async function addPasted() {
  const text = $('paste-text').value.trim();
  const urls = [...new Set(text.split(/[\s,]+/).filter(u => /^https?:\/\//i.test(u)))];
  if (!urls.length) { $('paste-hint').textContent = 'No links found. Paste full URLs starting with https://'; return; }
  if (urls.length === 1 && PROFILE_RE.test(urls[0]) && !/instagram\.com/i.test(urls[0])) {
    profileUrl = urls[0];
    const handle = (urls[0].match(/@([^/?#]+)/) || urls[0].match(/list=([^&]+)/) || [, 'profile'])[1];
    acceptSource({ ok: true, kind: 'profile', totalLinks: null, platforms: { [platGuess(urls[0])]: 1 }, collections: [] },
      { name: urls[0], target: handle });
    return;
  }
  if (urls.length === 1 && /instagram\.com\/[A-Za-z0-9._]+\/?$/i.test(urls[0])) {
    $('paste-hint').textContent = 'Instagram profiles need the collector userscript: open the profile in your browser, press Start Scan and load its export here.';
    return;
  }
  if (hasBridge()) {
    try {
      const r = await api().save_pasted_links(urls.join('\n'));
      if (!r.ok) { $('paste-hint').textContent = r.error; return; }
      srcPath = r.path;
      acceptSource(r, { name: `${urls.length} pasted links`, target: 'pasted' });
    } catch (e) { toast(String(e), true); }
  } else {
    srcPath = 'pasted.txt';
    acceptSource({ ok: true, kind: 'urllist', totalLinks: urls.length, platforms: countPlats(urls), collections: [], _urls: urls },
      { name: `${urls.length} pasted links`, target: 'pasted' });
  }
}

async function detectFile(path) {
  pendingDropName = null;
  srcPath = path; profileUrl = null;
  try {
    const info = await api().detect_source(path);
    if (!info.ok) return rejectSource(info.error);
    if (info.kind === 'media_meta') return rejectSource('That is a BulkMedia details file (creators, stats). Open it from the Library instead.');
    acceptSource(info, { name: baseName(path) });
  } catch (e) { rejectSource(String(e)); }
}

function rejectSource(msg) {
  src = null;
  const r = $('reject');
  r.textContent = msg;
  r.classList.remove('hidden');
  $('drop').classList.add('rejected');
  setTimeout(() => $('drop').classList.remove('rejected'), 1600);
}

function acceptSource(info, { name, target } = {}) {
  src = info;
  $('reject').classList.add('hidden');
  $('paste').classList.add('hidden'); $('drop').classList.remove('hidden');
  $('dl-empty').classList.add('hidden');
  $('dl-work').classList.remove('hidden');
  showSetup();

  $('source-name').textContent = name || baseName(srcPath) || 'Source';
  const total = info.actual_total ?? info.totalLinks;
  const kindTxt = { export: 'Collection export', urllist: 'Link list', log: 'Earlier log', profile: 'Profile / channel' }[info.kind] || info.kind;
  const meta = [`<span>${esc(kindTxt)}</span>`];
  if (info.kind === 'export') meta.push(`<span><b>${nf((info.collections || []).length)}</b> collections</span>`);
  if (total != null) meta.push(`<span><b>${nf(total)}</b> links</span>`);
  const plats = Object.entries(info.platforms || {}).filter(([, n]) => n);
  if (plats.length > 1 || (plats[0] && plats[0][0] !== 'instagram')) meta.push(`<span>${plats.map(([p, n]) => `${esc(cap(p))} ${nf(n)}`).join(' · ')}</span>`);
  if (info.exportedAt) meta.push(`<span>saved ${esc(relTime(info.exportedAt))}</span>`);
  $('source-meta').innerHTML = meta.join('');

  const isExport = info.kind === 'export';
  $('coll-card').classList.toggle('hidden', !isExport);
  $('single-card').classList.toggle('hidden', isExport);
  if (isExport) {
    colls = (info.collections || []).map(c => ({
      id: String(c.id), name: (c.name && c.name !== String(c.id)) ? c.name : '', custom: '',
      count: c.count || 0, platform: c.platform || '', kind: c.source_kind || '', on: true,
    }));
    $('coll-search').value = '';
    $('coll-search-wrap').classList.toggle('hidden', colls.length < 8);
    $('btn-resolve').classList.toggle('hidden', !colls.some(c => !c.name && /^\d+$/.test(c.id)));
    colls.forEach(c => { if (!c.name && knownNames[c.id]) c.name = knownNames[c.id]; });
    rememberNames();
    renderCollections();
  } else {
    $('f-target').value = target || folderSafe(baseName(srcPath).replace(/\.(txt|json)$/i, '')) || 'my_saves';
    $('single-hint').textContent = info.kind === 'log'
      ? 'Only links that are not in any earlier log are downloaded.'
      : info.kind === 'profile'
        ? 'Every video on the profile or playlist is expanded and downloaded here.'
        : 'A log with the same name remembers what is done, so re-runs only fetch what is new.';
    renderTarget();
    const sample = (info._urls || []).slice(0, 4);
    $('preview-links').innerHTML = profileUrl ? `<div>${esc(profileUrl)}</div>` : sample.map(u => `<div>${esc(u)}</div>`).join('');
    $('preview-links').classList.toggle('hidden', !profileUrl && !sample.length);
  }
  updateStartLabel();
}
function resetSource() {
  if (running) return;
  src = null; srcPath = null; profileUrl = null; colls = [];
  $('dl-work').classList.add('hidden');
  $('dl-empty').classList.remove('hidden');
  $('paste-text').value = '';
  $('paste-hint').textContent = 'Links are saved to a .txt in the app folder.';
}
function shortPath(p, keep = 2) {
  const str = String(p || '');
  const sep = str.includes('\\') || !str.includes('/') ? '\\' : '/';
  const parts = str.split(/[\\/]/).filter(Boolean);
  return parts.length > keep + 1 ? '…' + sep + parts.slice(-keep).join(sep) : str;
}
const sepOf = (p) => (String(p).includes('/') && !String(p).includes('\\') ? '/' : '\\');
function renderTarget() {
  const full = outAbs || S.out || 'downloads';
  $('target-base').textContent = shortPath(full).replace(/[\\/]?$/, '') + sepOf(full);
  $('target-base').title = full;
}
$('f-target').addEventListener('input', updateStartLabel);

/* preview-only sniffing (no bridge, or drop without a path) */
function sniffFile(f) {
  const r = new FileReader();
  r.onload = () => {
    const text = String(r.result || '');
    srcPath = f.name; profileUrl = null;
    let d = null;
    try { d = JSON.parse(text); } catch (e) { /* not JSON: link list */ }
    if (d && typeof d === 'object') {
      if (typeof d.schema === 'string' && d.schema.startsWith('bulkmedia.media-metadata')) return rejectSource('That is a BulkMedia details file. Open it from the Library instead.');
      if (d.collections && typeof d.collections === 'object' && !Array.isArray(d.collections)) {
        const names = d.collection_names || {}, metaMap = d.collection_meta || {};
        const all = [];
        const cs = Object.entries(d.collections).map(([id, urls]) => {
          const list = (Array.isArray(urls) ? urls : []).map(u => typeof u === 'string' ? u : (u && u.url)).filter(Boolean);
          all.push(...list);
          const pc = countPlats(list);
          return { id, count: list.length, name: names[id] || (metaMap[id] || {}).name || '', platform: Object.keys(pc).sort((a, b) => pc[b] - pc[a])[0] || '', source_kind: (metaMap[id] || {}).source_kind || '' };
        });
        if (!all.length) return rejectSource('Every collection in this export is empty.');
        cs.sort((a, b) => b.count - a.count);
        return acceptSource({ ok: true, kind: 'export', app: d.app, exportedAt: d.exportedAt, actual_total: all.length, platforms: countPlats(all), collections: cs }, { name: f.name });
      }
      if (Array.isArray(d.items)) {
        if (!d.items.length) return rejectSource('This log is empty.');
        return acceptSource({ ok: true, kind: 'log', totalLinks: d.items.length, platforms: countPlats(d.items.map(i => i.url)), collections: [] }, { name: f.name });
      }
      return rejectSource('Unrecognised JSON. Expected a collector export (a "collections" map) or a download log (an "items" list).');
    }
    const urls = text.split(/\r?\n/).map(s => s.trim()).filter(s => /^https?:\/\//i.test(s));
    if (!urls.length) return rejectSource('No links found in this file.');
    acceptSource({ ok: true, kind: 'urllist', totalLinks: urls.length, platforms: countPlats(urls), collections: [], _urls: urls }, { name: f.name });
  };
  r.readAsText(f);
}
function platGuess(u) {
  const s = String(u || '').toLowerCase();
  if (s.includes('instagram.com')) return 'instagram';
  if (s.includes('youtube.com') || s.includes('youtu.be')) return 'youtube';
  if (s.includes('tiktok.com')) return 'tiktok';
  return 'generic';
}
function countPlats(urls) { const c = {}; (urls || []).forEach(u => { const p = platGuess(u); c[p] = (c[p] || 0) + 1; }); return c; }
const cap = (s) => ({ youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram', generic: 'Other' }[s] || s);
function relTime(iso) {
  const d = new Date(iso); if (isNaN(d)) return '';
  const days = Math.round((Date.now() - d) / 86400000);
  return days <= 0 ? 'today' : days === 1 ? 'yesterday' : days < 30 ? `${days} days ago` : d.toLocaleDateString();
}
const folderSafe = (s) => String(s || '').replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ').replace(/\s+/g, ' ').trim().replace(/[. ]+$/, '').slice(0, 80);

/* ═════════════ collections ═════════════ */
const dispName = (c) => c.custom || c.name || c.id;
const PENCIL = '<svg viewBox="0 0 20 20"><path d="M13.5 3.5 16.5 6.5 7 16H4v-3z"/></svg>';

function renderCollections() {
  if (!colls.length) return;
  const q = $('coll-search').value.trim().toLowerCase();
  const max = Math.max(1, ...colls.map(c => c.count));
  const rows = colls.filter(c => !q || dispName(c).toLowerCase().includes(q) || c.id.includes(q));
  const named = S.folders === 'name';
  $('coll-list').innerHTML = rows.length ? rows.map(c => {
    const hasName = !!(c.custom || c.name);
    const sub = hasName ? `<span class="coll-id mono">${esc(named ? c.id : '')}</span>` : '';
    const tag = c.platform && c.platform !== 'instagram' ? `<span class="coll-tag">${esc(cap(c.platform))}</span>` : '';
    const p = runColl[c.id];
    const right = p
      ? `<span class="coll-status ${p.done >= p.total ? (p.fail ? 'fail' : 'ok') : p.live ? 'live' : ''}">${p.done >= p.total ? (p.fail ? `${nf(p.fail)} failed` : 'Done') : `${nf(p.done)} / ${nf(p.total)}`}</span>`
      : `<span class="coll-n">${nf(c.count)}</span><span class="coll-vol"><i style="width:${Math.max(3, c.count / max * 100)}%"></i></span>`;
    const pct = p && p.total ? Math.min(100, p.done / p.total * 100) : 0;
    return `<div class="coll ${c.on ? '' : 'off'} ${p && p.done >= p.total ? 'done' : ''} ${p && p.fail ? 'has-fail' : ''}" data-id="${esc(c.id)}" role="listitem">
      <label class="cbox" onclick="event.stopPropagation()"><input type="checkbox" ${c.on ? 'checked' : ''} aria-label="Include ${esc(dispName(c))}"><span></span></label>
      <span class="coll-main">
        <span class="coll-name ${hasName ? '' : 'unnamed'}" title="${esc(dispName(c))}${named ? ' → folder name' : ''}">${esc(dispName(c))}</span>
        <button class="coll-edit" title="Rename">${PENCIL}</button>${sub}${tag}
      </span>
      <span class="coll-right">${right}</span>
      <i class="coll-prog" style="width:${pct}%"></i>
    </div>`;
  }).join('') : `<div class="coll-empty">No collection matches “${esc(q)}”.</div>`;
  updateCollSum();
}
$('coll-list').addEventListener('click', (e) => {
  if (running) return;
  const row = e.target.closest('.coll'); if (!row) return;
  const c = colls.find(x => x.id === row.dataset.id); if (!c) return;
  if (e.target.closest('.coll-edit')) { startRename(row, c); return; }
  if (e.target.closest('.coll-name[contenteditable]')) return;
  c.on = !c.on;
  row.classList.toggle('off', !c.on);
  row.querySelector('input').checked = c.on;
  updateCollSum();
});
$('coll-list').addEventListener('change', (e) => {
  const row = e.target.closest('.coll'); if (!row) return;
  const c = colls.find(x => x.id === row.dataset.id);
  if (c) { c.on = e.target.checked; row.classList.toggle('off', !c.on); updateCollSum(); }
});
$('coll-list').addEventListener('dblclick', (e) => {
  const row = e.target.closest('.coll'); if (!row || running) return;
  const c = colls.find(x => x.id === row.dataset.id); if (c) startRename(row, c);
});
function startRename(row, c) {
  const el = row.querySelector('.coll-name');
  el.contentEditable = 'true'; el.classList.remove('unnamed'); el.focus();
  document.getSelection().selectAllChildren(el);
  const done = (commit) => {
    el.removeEventListener('blur', onBlur);
    if (commit) { const v = el.textContent.trim(); c.custom = v && v !== c.id && v !== c.name ? v : ''; }
    rememberNames();
    renderCollections();
  };
  const onBlur = () => done(true);
  el.addEventListener('blur', onBlur);
  el.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); el.blur(); }
    if (e.key === 'Escape') { e.stopPropagation(); done(false); }
  });
}
$('coll-all').addEventListener('change', (e) => { colls.forEach(c => c.on = e.target.checked); renderCollections(); });
$('coll-search').addEventListener('input', renderCollections);
function updateCollSum() {
  const sel = colls.filter(c => c.on);
  const links = sel.reduce((a, c) => a + c.count, 0);
  $('coll-sum').innerHTML = sel.length === colls.length
    ? `All <b>${nf(colls.length)}</b> collections · <b>${nf(links)}</b> links`
    : `<b>${nf(sel.length)}</b> of ${nf(colls.length)} collections · <b>${nf(links)}</b> links`;
  const all = $('coll-all');
  all.checked = sel.length === colls.length;
  all.indeterminate = sel.length > 0 && sel.length < colls.length;
  updateStartLabel();
}
$('btn-resolve').addEventListener('click', async () => {
  if (!hasBridge()) { toast('Fetching names needs the desktop app.', true); return; }
  const b = $('btn-resolve'); b.disabled = true; b.textContent = 'Fetching…';
  try {
    const r = await api().resolve_collection_names({ cookies: S.cookies });
    if (r && r.ok) {
      let hit = 0;
      colls.forEach(c => { if (r.names[c.id] && !c.custom) { c.name = r.names[c.id]; hit++; } });
      rememberNames();
      renderCollections();
      toast(`Named ${plural(hit, 'collection')}.`);
      if (!colls.some(c => !c.name && /^\d+$/.test(c.id))) b.classList.add('hidden');
    } else toast('Could not fetch names: ' + ((r && r.error) || 'unknown error'), true);
  } catch (e) { toast(String(e), true); }
  finally { b.disabled = false; b.textContent = 'Fetch names'; }
});

function updateStartLabel() {
  const b = $('btn-start'), note = $('run-note');
  note.classList.remove('bad');
  if (!src) return;
  if (src.kind === 'export') {
    const sel = colls.filter(c => c.on);
    const n = sel.reduce((a, c) => a + c.count, 0);
    b.disabled = !sel.length;
    b.textContent = sel.length ? `Download ${plural(n, 'link')}` : 'Select a collection';
    note.textContent = sel.length ? `${plural(sel.length, 'folder')} · already-saved posts are skipped` : '';
  } else {
    const t = $('f-target').value.trim();
    const bad = t && folderSafe(t) !== t;
    b.disabled = !t || bad;
    b.textContent = src.kind === 'profile' ? 'Download profile' : src.kind === 'log' ? 'Download new links' : `Download ${plural(src.totalLinks || 0, 'link')}`;
    note.textContent = !t ? 'Name the folder first.' : bad ? 'Folder names cannot contain < > : " / \\ | ? *' : 'Already-saved posts are skipped';
    note.classList.toggle('bad', !t || bad);
  }
}

/* ═════════════ start / stop ═════════════ */
let running = false;
let lastOpts = null;
let run = null;            // live counters
let runColl = {};          // per-collection progress (multi)

$('btn-start').addEventListener('click', () => start(false));
$('btn-retry-failed').addEventListener('click', () => start(true));
$('btn-stop').addEventListener('click', async () => {
  if (!run) return;
  run.stopReq = true;
  $('btn-stop').disabled = true; $('btn-stop').textContent = 'Stopping after this post…';
  if (hasBridge()) { try { await api().stop_download(); } catch (e) { toast(String(e), true); } }
  else demoStop = true;
});
$('btn-new-run').addEventListener('click', () => { runColl = {}; showSetup(); renderCollections(); });
$('btn-to-lib').addEventListener('click', () => show('library'));
$('btn-open').addEventListener('click', () => openPath(run && run.openDir || outAbs || S.out));
async function openPath(p) {
  if (!hasBridge()) { toast('Opening folders needs the desktop app.', true); return; }
  try { const r = await api().open_path(p); if (!r.ok) toast(r.error, true); } catch (e) { toast(String(e), true); }
}

function buildOpts(retryOnly) {
  const common = {
    cookies: S.cookies || null,
    cookies_mode: S.mode,
    output_base: S.out || 'downloads',
    filename_template: S.tmpl || '{shortcode}',
    media_format: S.kind === 'audio' ? 'mp3' : 'mp4',
    thumbnail_only: S.kind === 'thumb',
    collect_metadata: S.meta,
    coauthor_source: S.coauthor,
    format_adv: { container: S.container, video_quality: S.vq, audio_quality: S.aq, embed_metadata: S.embedmeta, embed_thumbnail: S.embedthumb },
    dry_run: S.dry,
    retry_failed: retryOnly || $('f-retry').checked,
    pace: S.pace,
    login_limit: +S.loginLimit,
    proxy: S.proxy || null,
    profile_url: profileUrl,
  };
  if (src.kind === 'export') {
    const sel = colls.filter(c => c.on);
    if (colls.length > 1) {
      const renames = {};
      colls.forEach(c => { if (c.custom) renames[c.id] = c.custom; });
      return { ...common, mode: 'multi', export_file: srcPath, collections: sel.map(c => c.id),
        folder_names: S.folders === 'name' ? (Object.keys(renames).length ? renames : true) : null };
    }
    const c = colls[0];
    const folder = S.folders === 'name' ? (folderSafe(dispName(c)) || c.id) : c.id;
    return { ...common, mode: 'single', url_file: srcPath, collection: folder };
  }
  const collection = $('f-target').value.trim();
  if (src.kind === 'log') return { ...common, mode: 'new', source_file: srcPath, url_file: srcPath, collection };
  return { ...common, mode: 'single', url_file: srcPath || profileUrl, collection };
}

async function start(retryOnly, useLogin) {
  if (!src || running) return;
  const opts = retryOnly && lastOpts ? { ...lastOpts, retry_failed: true } : buildOpts(false);
  lastOpts = { ...opts };
  if (useLogin) opts.cookies_mode = 'always'; // this run only, after the user asked for it
  running = true;
  run = { mode: opts.mode, total: 0, ok: 0, fail: 0, skip: 0, t0: 0, processed: 0, stopReq: false,
    openDir: outAbs ? (opts.mode === 'multi' ? outAbs : outAbs.replace(/[\\/]$/, '') + sepOf(outAbs) + opts.collection) : null };
  runColl = {};
  if (opts.mode === 'multi') {
    colls.filter(c => opts.collections.includes(c.id)).forEach(c => { runColl[c.id] = { total: c.count, done: 0, ok: 0, fail: 0 }; });
  }
  showLive();
  $('log').innerHTML = ''; logCount = 0;
  $('activity').classList.remove('hidden');
  log(`Run started · ${opts.mode === 'multi' ? plural(opts.collections.length, 'collection') : opts.collection} · pace ${S.pace}`, 'l-head');
  if (opts.mode === 'multi') renderCollections();
  if (hasBridge()) {
    startPolling(true);
    try {
      const r = await api().start_download(opts);
      if (r && r.error) onEvent({ type: 'error', message: r.error });
    } catch (e) { onEvent({ type: 'error', message: String(e) }); }
  } else demoRun(opts);
}

function showSetup() {
  $('run-setup').classList.remove('hidden'); $('run-live').classList.add('hidden');
  $('dl-work').classList.remove('running');
  updateStartLabel();
}
function showLive() {
  $('run-setup').classList.add('hidden'); $('run-live').classList.remove('hidden');
  $('dl-work').classList.add('running');
  $('run-actions-live').classList.remove('hidden'); $('run-actions-done').classList.add('hidden');
  $('btn-stop').disabled = false; $('btn-stop').textContent = 'Stop';
  $('run-banner').classList.add('hidden');
  $('run-bar').parentElement.classList.remove('done');
  $('rail-run').classList.remove('hidden');
  setState('Downloading', '');
  $('run-now').textContent = 'Starting…'; $('run-eta').textContent = '';
  paintRun();
}
function setState(txt, cls) {
  $('run-state').className = 'run-state ' + (cls || '');
  $('run-state-txt').textContent = txt;
}
function paintRun() {
  const done = run.ok + run.fail + run.skip;
  $('run-done').textContent = nf(done);
  $('run-total').textContent = nf(run.total || 0);
  $('run-ok').textContent = nf(run.ok); $('run-fail').textContent = nf(run.fail); $('run-skip').textContent = nf(run.skip);
  $('run-bar').style.width = (run.total ? Math.min(100, done / run.total * 100) : 0) + '%';
  if (run.t0 && run.processed > 2 && running) {
    const secs = (Date.now() - run.t0) / 1000;
    const left = Math.max(0, (run.total - done) / (run.processed / secs));
    $('run-eta').textContent = left > 5 ? `About ${fmtDur(left)} left` : '';
  }
}
function fmtDur(s) {
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
function banner(html, bad) {
  const b = $('run-banner');
  b.innerHTML = html; b.classList.toggle('bad', !!bad); b.classList.remove('hidden');
}

/* ═════════════ engine events ═════════════ */
let logCount = 0;
function log(msg, cls) {
  const box = $('log');
  const line = document.createElement('div');
  line.className = cls || '';
  line.textContent = msg;
  box.appendChild(line);
  if (box.children.length > 2000) box.firstChild.remove();
  box.scrollTop = box.scrollHeight;
  $('activity-count').textContent = plural(++logCount, 'line');
}
$('btn-copylog').addEventListener('click', (e) => {
  e.preventDefault(); e.stopPropagation();
  copyText($$('#log div').map(d => d.textContent).join('\n'), 'Log copied.');
});

function collProg(ev, kind) {
  const p = runColl[ev.collection];
  if (!p) return;
  p.live = true;
  if (kind === 'skip') p.done += ev.n || 1;
  else { p.done++; if (kind === 'ok') p.ok++; else if (kind === 'fail') p.fail++; }
  throttledColls();
}
const throttledColls = (() => { let t = 0; return () => { if (t) return; t = setTimeout(() => { t = 0; renderCollections(); }, 250); }; })();
// id -> name, remembered across sessions so the Library can show names too
const knownNames = (() => { try { return JSON.parse(localStorage.getItem('bm.names') || '{}'); } catch (e) { return {}; } })();
function rememberNames() {
  colls.forEach(c => { if (c.custom || c.name) knownNames[c.id] = dispName(c); });
  try { localStorage.setItem('bm.names', JSON.stringify(knownNames)); } catch (e) { /* ignore */ }
}
const collLabel = (id) => { const c = colls.find(x => x.id === id); return c ? dispName(c) : (knownNames[id] || id); };

function onEvent(ev) {
  const t = ev.type;
  if (t === 'file_dropped') { if (!running) detectFile(ev.path); return; }
  if (t && t.startsWith('tool_')) return toolEvent(ev);
  if (!run) return;
  switch (t) {
    case 'multi_start':
      run.total = ev.total_links || 0;
      Object.entries(ev.counts || {}).forEach(([id, n]) => { runColl[id] = runColl[id] || { done: 0, ok: 0, fail: 0 }; runColl[id].total = n; });
      break;
    case 'new_start':
      run.total = ev.to_download || 0;
      log(`${nf(ev.to_download)} new of ${nf(ev.source_total)} · ${nf(ev.already_known)} already logged`, 'l-head');
      break;
    case 'start': {
      const skipped = Math.max(0, (ev.total || 0) - (ev.to_process || 0));
      if (run.mode !== 'multi' && !run.total) run.total = ev.total || 0;
      run.skip += skipped;
      if (run.mode === 'multi') {
        if (skipped) collProg({ collection: ev.collection, n: skipped }, 'skip');
        log(`── ${collLabel(ev.collection)} · ${plural(ev.to_process, 'link')} to fetch${skipped ? `, ${nf(skipped)} already done` : ''}`, 'l-head');
      } else if (skipped) log(`${nf(skipped)} already done earlier, skipping`, '');
      if (!run.t0) run.t0 = Date.now();
      break;
    }
    case 'downloading':
      $('run-now').textContent = `${run.mode === 'multi' ? collLabel(ev.collection) + ' · ' : ''}${ev.media_id || ev.shortcode}`;
      if ($('run-state').classList.contains('waiting')) { setState('Downloading', ''); $('run-banner').classList.add('hidden'); }
      return;
    case 'progress': {
      const ok = ev.status === 'ok' || ev.status === 'dry_run';
      if (ok) run.ok++; else if (ev.status === 'failed') run.fail++;
      run.processed++;
      if (run.mode === 'multi') collProg(ev, ok ? 'ok' : 'fail');
      const who = ev.author && ev.author !== '?' ? ev.author : '';
      const tags = (ev.used_cookies ? ' · cookies' : '') + ((ev.creators || []).length > 1 ? ` · ${ev.creators.length} creators` : '');
      if (ok) log(`✓ ${ev.media_id || ev.shortcode}  ${who}${tags}`, 'l-ok');
      else {
        log(`✕ ${ev.media_id || ev.shortcode}  ${ev.error_category || 'failed'}${tags}`, 'l-fail');
        if (ev.error_detail) log(`   ${String(ev.error_detail).slice(0, 160)}`, 'l-fail');
      }
      break;
    }
    case 'skipped_disk':
      run.skip++;
      if (run.mode === 'multi') collProg(ev, 'skip');
      log(`· ${ev.shortcode} already on disk`, '');
      break;
    case 'skip_info':
      return; // counted from the matching `start`
    case 'collection_empty':
      if (runColl[ev.collection]) { runColl[ev.collection].total = 0; throttledColls(); }
      return;
    case 'collection_done': {
      const s = ev.summary || {};
      log(`── ${collLabel(ev.collection)} done · ${nf(s.ok)} saved${s.failed ? `, ${nf(s.failed)} failed` : ''}`, 'l-head');
      const p = runColl[ev.collection];
      if (p) { if (!run.stopReq) p.done = p.total; p.live = false; throttledColls(); }
      return;
    }
    case 'rate_limited':
      setState(`Paused by ${cap(lastPlatform())}`, 'waiting');
      banner(`The site asked us to slow down. Waiting ${ev.wait_seconds} s before retrying (${ev.consecutive}×). A slower <button class="link" data-sheet-open="network">pace</button> helps avoid this.`);
      log(`Throttled (${ev.consecutive}×), waiting ${ev.wait_seconds} s`, 'l-warn');
      return;
    case 'rate_limit_abort':
      run.stopReq = true; run.fail++; run.processed++;
      if (run.mode === 'multi') collProg(ev, 'fail');
      if (ev.anonymous_block) {
        banner('Instagram stopped answering without a login. The run stopped instead of sending the rest through your account. Wait an hour and start again, or <button class="link" data-use-login>continue with my login</button>. That ties every request to your account and counts toward your daily limit.', true);
      } else banner('Still throttled after several waits, so the run stopped. Wait an hour, then start again with a gentler pace. It continues where it stopped.', true);
      log('Stopped: repeated throttling', 'l-fail');
      return;
    case 'login_limit':
      if (ev.stopped) {
        run.stopReq = true;
        banner(`Today's limit of ${nf(ev.limit)} posts with your login is used up, so the run stopped. It continues where it stopped tomorrow. <button class="link" data-sheet-open="login">Change the limit</button>`, true);
      } else banner(`Today's limit of ${nf(ev.limit)} posts with your login is used up. Posts that need it wait for a later run; the rest continues.`);
      log(`Daily login limit reached (${nf(ev.limit)} posts)`, 'l-warn');
      return;
    case 'proxy_failed':
      run.stopReq = true;
      banner('The proxy stopped working, so the run stopped. Your own address was not used. <button class="link" data-sheet-open="network">Check the proxy</button>', true);
      log(`Proxy failed: ${ev.detail || ''}`, 'l-fail');
      return;
    case 'cookie_fallback':
      log(`  ↻ retried ${ev.shortcode} with cookies (${ev.first_error_category})`, 'l-warn');
      return;
    case 'warning':
      log(ev.message, 'l-warn');
      if (/requir\w* login/i.test(ev.message)) banner(`Every post asks for a login. Add a <button class="link" data-sheet-open="login">cookies.txt</button> and run again.`, true);
      return;
    case 'media_metadata':
      log(`Details saved → ${ev.path}`, '');
      return;
    case 'stopped':
      run.stopReq = true;
      return;
    case 'error':
      log(ev.message, 'l-fail');
      finish({ error: ev.message });
      return;
    case 'done':
      // In Multi every collection also sends its own `done`; only the final
      // one carries per_collection.
      if (run.mode === 'multi' && !('per_collection' in ev)) return;
      finish({ summary: ev.summary || {}, stopped: !!(ev.stopped || (ev.summary && ev.summary.stopped) || run.stopReq) });
      return;
    default:
      return;
  }
  paintRun();
}
const lastPlatform = () => (src && src.platforms && Object.keys(src.platforms)[0]) || 'instagram';
document.addEventListener('click', (e) => { const b = e.target.closest('[data-sheet-open]'); if (b) openSheet(b.dataset.sheetOpen); });
$('run-banner').addEventListener('click', (e) => { if (e.target.closest('[data-use-login]') && !running) start(false, true); });

function finish({ summary, stopped, error }) {
  running = false;
  if (hasBridge()) startPolling(false);
  $('rail-run').classList.add('hidden');
  $('run-actions-live').classList.add('hidden'); $('run-actions-done').classList.remove('hidden');
  $('run-eta').textContent = '';
  if (error) {
    setState('Run failed', 'failed');
    banner(esc(error), true);
    $('run-now').textContent = '';
  } else if (stopped) {
    setState('Stopped', 'stopped');
    $('run-now').textContent = `${nf(run.ok)} saved before stopping. Start again to continue where it left off.`;
  } else {
    setState('Done', 'done');
    $('run-bar').parentElement.classList.add('done');
    if (run.total && run.ok + run.fail + run.skip < run.total) run.skip = run.total - run.ok - run.fail;
    const secs = run.t0 ? (Date.now() - run.t0) / 1000 : 0;
    $('run-now').textContent = run.ok + run.fail === 0 ? 'Nothing new to download.' : `Finished in ${fmtDur(Math.max(1, secs))}.`;
  }
  Object.values(runColl).forEach(p => { p.live = false; });
  renderCollections();
  $('btn-retry-failed').classList.toggle('hidden', !run.fail);
  $('btn-retry-failed').textContent = `Retry ${plural(run.fail, 'failed link')}`;
  paintRun();
  log(error ? 'Run failed.' : stopped ? 'Stopped.' : `Done · ${nf(run.ok)} saved, ${nf(run.fail)} failed, ${nf(run.skip)} skipped`, 'l-head');
  refreshLibrary();
  paintLoginUsage();
}

/* ═════════════ demo run (no bridge) ═════════════ */
let demoStop = false;
function demoRun(opts) {
  demoStop = false;
  const ids = opts.mode === 'multi' ? opts.collections : [opts.collection];
  const counts = {}; ids.forEach(id => { counts[id] = Math.min(12, (colls.find(c => c.id === id) || {}).count || src.totalLinks || 6); });
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const q = [];
  if (opts.mode === 'multi') q.push({ type: 'multi_start', total_links: total, counts });
  ids.forEach(id => {
    q.push({ type: 'start', collection: id, total: counts[id], to_process: counts[id] - 1 });
    for (let i = 1; i < counts[id]; i++) {
      const code = Math.random().toString(36).slice(2, 13);
      q.push({ type: 'downloading', collection: id, shortcode: code });
      const fail = Math.random() < .12;
      q.push({ type: 'progress', collection: id, shortcode: code, status: fail ? 'failed' : 'ok', author: 'demo.creator', error_category: fail ? 'private_or_restricted' : null, error_detail: fail ? 'This content is private (preview only)' : '' });
    }
    if (opts.mode === 'multi') q.push({ type: 'collection_done', collection: id, summary: { ok: counts[id] - 1, failed: 0 } });
    q.push({ type: 'done', collection: id, summary: {} });
  });
  if (opts.mode === 'multi') q.push({ type: 'done', summary: {}, per_collection: {}, stopped: false });
  toast('Preview mode: this is a simulated run. Start app.py for real downloads.');
  const step = () => {
    if (!running) return;
    if (demoStop) { onEvent({ type: 'stopped' }); onEvent({ type: 'done', summary: {}, per_collection: {}, stopped: true }); return; }
    const ev = q.shift(); if (!ev) return;
    onEvent(ev);
    setTimeout(step, ev.type === 'progress' ? 160 : 40);
  };
  setTimeout(step, 200);
}

/* ═════════════ output, cookies, engine ═════════════ */
async function updateOutAbs() {
  const base = S.out || 'downloads';
  if (!hasBridge()) { outAbs = ''; $('out-abs').textContent = 'Resolved by the desktop app'; renderSummary(); renderTarget(); return; }
  try {
    const r = await api().resolve_output_path(base);
    outAbs = r.path;
    $('out-abs').textContent = r.path + (r.exists ? '' : '  (will be created)');
    $('out-abs').classList.toggle('bad', !r.writable);
  } catch (e) { outAbs = ''; }
  renderSummary(); renderTarget();
}
$('btn-out').addEventListener('click', async () => {
  if (!hasBridge()) { toast('Browsing needs the desktop app. Type a path instead.'); return; }
  const p = await api().pick_path('output');
  if (p) { S.out = p; $('f-out').value = p; saveSettings(); updateOutAbs(); }
});
$('btn-cookies').addEventListener('click', async () => {
  if (!hasBridge()) { toast('Browsing needs the desktop app. Type a path instead.'); return; }
  const p = await api().pick_path('cookies');
  if (p) { S.cookies = p; $('f-cookies').value = p; saveSettings(); paintCookieState(); }
});
$('btn-cookies-scan').addEventListener('click', () => scanCookies(true));
let cookieScan = null;
async function scanCookies(announce) {
  if (!hasBridge()) { cookieScan = { found: [] }; paintCookieState(); return; }
  try {
    cookieScan = await api().scan_cookies();
    const found = cookieScan.found || [];
    if (found.length && (!S.cookies || announce)) { S.cookies = cookieScan.default; $('f-cookies').value = S.cookies; saveSettings(); }
    if (announce) toast(found.length ? `Found ${found[0].name}` : 'No cookies.txt next to the app.', !found.length);
  } catch (e) { /* leave as is */ }
  paintCookieState();
}
function paintCookieState() {
  const box = $('cookie-state'), txt = $('cookie-state-txt');
  box.classList.remove('ok', 'none');
  if (S.cookies) { box.classList.add('ok'); txt.textContent = `Using ${baseName(S.cookies)}`; }
  else if (cookieScan) {
    box.classList.add('none');
    txt.innerHTML = 'No cookies.txt yet. Export one with a browser extension such as <span class="mono">Get cookies.txt LOCALLY</span> while signed in, then drop it next to the app.';
  }
  renderSummary();
}
async function paintLoginUsage() {
  const limit = +S.loginLimit;
  let used = 0;
  if (hasBridge()) { try { used = (await api().login_usage()).used; } catch (e) { /* show 0 */ } }
  $('login-usage').textContent = (limit ? `${nf(used)} of ${nf(limit)} used today. ` : `${nf(used)} used today. `)
    + (limit ? 'Posts over the limit wait for another day.' : 'Without a limit, a big run can send hundreds of requests from your account.');
}
const PROXY_HINT = $('proxy-hint').textContent;
function paintProxy(msg, bad) {
  const h = $('proxy-hint');
  h.textContent = msg || PROXY_HINT; h.classList.toggle('bad', !!bad);
}
$('btn-proxy').addEventListener('click', async () => {
  const value = $('f-proxy').value.trim();
  if (!value) { paintProxy('Enter a proxy address first.', true); return; }
  if (!hasBridge()) { paintProxy('Testing needs the desktop app.', true); return; }
  const b = $('btn-proxy'); b.disabled = true; paintProxy('Testing…');
  try {
    const r = await api().test_proxy(value);
    paintProxy(r.ok ? 'Works: Instagram can be reached through this proxy.' : `Does not work: ${r.error}`, !r.ok);
  } catch (e) { paintProxy(String(e), true); }
  b.disabled = false;
});
$('btn-clear-coauth').addEventListener('click', async () => {
  if (!hasBridge()) { toast('Needs the desktop app.', true); return; }
  const r = await api().clear_coauthor_cache();
  toast(r && r.removed ? 'Co-author cache cleared.' : 'There was no cache to clear.');
});

function setEng(key, ok, sub) {
  const row = $('st-' + key);
  row.classList.toggle('ok', !!ok); row.classList.toggle('bad', !ok);
  row.querySelector('span').textContent = sub; row.querySelector('span').title = sub;
}
async function checkStatus() {
  const dot = $('health-dot'), lbl = $('health-label');
  if (!hasBridge()) {
    ['ytdlp', 'jsruntime', 'ffmpeg', 'instaloader', 'impersonate'].forEach(k => setEng(k, false, 'desktop app only'));
    $('bridge-note').textContent = 'Running as a plain web page: files can be inspected and a run is simulated. Start app.py for real downloads.';
    dot.className = 'health-dot warn'; lbl.textContent = 'Preview';
    return;
  }
  try {
    const st = await api().system_status();
    const ff = st.ffmpeg || {}, yd = st.ytdlp || {}, il = st.instaloader || {}, im = st.impersonate || {}, js = st.jsruntime || {};
    setEng('jsruntime', js.ok, js.ok ? `${js.name}, ready for YouTube` : `YouTube may fail: ${js.error || 'missing'}`);
    setEng('ytdlp', yd.ok, yd.ok ? `version ${yd.version}${yd.age_days > 45 ? `, ${yd.age_days} days old` : ''}` : (yd.error || 'missing'));
    setEng('ffmpeg', ff.ok, ff.ok ? (ff.source === 'sidecar' ? 'next to the app' : ff.path || 'on PATH') : 'missing: videos may have no sound');
    setEng('instaloader', il.ok, il.ok ? 'ready as a backup for photos' : 'missing: some photo posts may fail');
    setEng('impersonate', im.ok, im.ok ? 'Chrome (curl_cffi)' : (im.error || 'off'));
    toolButton('ffmpeg').classList.toggle('hidden', !!ff.ok);
    toolButton('deno').classList.toggle('hidden', !js.can_download);
    toolButton('ytdlp').classList.toggle('hidden', !yd.can_update);
    if (st.version) $('app-version').textContent = `BulkMedia ${st.version}`;
    const bad = !yd.ok, warn = !ff.ok || !il.ok || !im.ok || !js.ok;
    dot.className = 'health-dot ' + (bad ? 'bad' : warn ? 'warn' : 'ok');
    lbl.textContent = bad ? 'Broken' : warn ? 'Check' : 'Ready';
    $('rail-health').title = bad ? 'yt-dlp is missing' : warn ? 'Something optional is missing' : 'All engine parts ready';
  } catch (e) { /* keep "checking" */ }
}
const TOOLS = { ffmpeg: 'ffmpeg', deno: 'Deno', ytdlp: 'yt-dlp' };
const toolButton = (tool) => document.querySelector(`[data-tool="${tool}"]`);
$$('[data-tool]').forEach(b => b.addEventListener('click', async () => {
  b.disabled = true; $('tool-note').classList.remove('bad'); $('tool-note').textContent = 'Starting…';
  try { await api().install_tool(b.dataset.tool); startPolling(true); }
  catch (e) { b.disabled = false; toast(String(e), true); }
}));
$('btn-restart').addEventListener('click', async () => {
  const r = await api().restart();
  if (r && !r.ok) toast(r.error, true);
});
function toolEvent(ev) {
  const note = $('tool-note'), name = TOOLS[ev.tool], mb = (n) => (n / 1048576).toFixed(1);
  if (ev.type === 'tool_progress') {
    note.textContent = `Downloading ${name}: ${mb(ev.done)}${ev.total ? ` of ${mb(ev.total)}` : ''} MB`;
    return;
  }
  if (ev.type === 'tool_extract') { note.textContent = `Unpacking ${name}…`; return; }
  toolButton(ev.tool).disabled = false;
  note.classList.toggle('bad', ev.type === 'tool_error');
  if (!running) startPolling(false);
  if (ev.type === 'tool_error') {
    note.textContent = `${name}: ${ev.message}`;
  } else if (ev.tool === 'ytdlp') {
    note.textContent = ev.version ? `yt-dlp ${ev.version} is ready. It is used after a restart.` : 'yt-dlp is already up to date.';
    if (ev.version) $('btn-restart').classList.remove('hidden');
  } else {
    note.textContent = `${name} is installed.`;
    checkStatus();
  }
}

/* ═════════════ filename template ═════════════ */
let TAGS = [
  { token: '{shortcode}', label: 'Shortcode', group: 'Identity' }, { token: '{platform}', label: 'Platform', group: 'Identity' },
  { token: '{author}', label: 'Author', group: 'Who' }, { token: '{uploader}', label: 'Uploader', group: 'Who' },
  { token: '{upload_date}', label: 'Upload date', group: 'When' }, { token: '{date}', label: 'Today', group: 'When' },
  { token: '{index:04d}', label: 'Index 0001', group: 'Order' }, { token: '{title}', label: 'Title', group: 'Content' },
  { token: '{resolution}', label: 'Resolution', group: 'Content' }, { token: '{like_count}', label: 'Likes', group: 'Stats' },
];
let SEPS = ['_', '-', ' ', '.'];
let PRESETS = ['{shortcode}', '{author}_{shortcode}', '{upload_date}_{shortcode}', '{author}_{upload_date}_{shortcode}', '{date}_{index:04d}_{author}_{shortcode}'];
const SAMPLE = { shortcode: 'DYFgyOEuIRN', media_id: 'DYFgyOEuIRN', platform: 'instagram', author: 'natgeo', uploader: 'National Geographic',
  channel: 'natgeo', title: 'Sunset over Kyoto', upload_date: '20260318', date: new Date().toISOString().slice(0, 10), index: '7',
  like_count: '29624', comment_count: '81', view_count: '1200000', duration: '15', resolution: '1080x1920' };
let toks = [];
const parseTmpl = (s) => String(s || '').match(/\{[^}]+\}|[^{]/g) || [];

async function initTemplates() {
  if (hasBridge()) {
    try {
      const t = await api().template_tags();
      if (t.tags && t.tags.length) TAGS = t.tags;
      if (t.separators && t.separators.length) SEPS = t.separators;
      if (t.presets && Object.keys(t.presets).length) PRESETS = Object.keys(t.presets);
    } catch (e) { /* keep built-ins */ }
  }
  toks = parseTmpl(S.tmpl);
  $('tmpl-palette').innerHTML = Object.entries(TAGS.reduce((g, t) => ((g[t.group] = g[t.group] || []).push(t), g), {}))
    .map(([g, ts]) => `<div class="pal-group"><span>${esc(g)}</span>${ts.map(t => `<button class="pal" data-tok="${esc(t.token)}" title="${esc(t.hint || t.token)}">${esc(t.label)}</button>`).join('')}</div>`).join('')
    + `<div class="pal-group"><span>Separator</span>${SEPS.map(s => `<button class="pal" data-tok="${esc(s)}">${s === ' ' ? 'space' : esc(s)}</button>`).join('')}</div>`;
  renderTmpl();
}
function renderTmpl() {
  $('tmpl').innerHTML = toks.map((t, i) => {
    const sep = !t.startsWith('{');
    const label = sep ? (t === ' ' ? '␣' : t) : ((TAGS.find(x => x.token === t) || {}).label || t);
    return `<span class="tok ${sep ? 'sep' : ''}" draggable="true" data-i="${i}" title="${esc(t)}">${esc(label)}<button data-x="${i}" aria-label="Remove">×</button></span>`;
  }).join('');
  const joined = toks.join('');
  S.tmpl = joined || '{shortcode}';
  $('f-tmpl').value = S.tmpl;
  $('tmpl-presets').innerHTML = PRESETS.map(p => `<button data-p="${esc(p)}" class="${p === S.tmpl ? 'on' : ''}">${esc(p.replace(/[{}]/g, '').replace(/:04d/, ''))}</button>`).join('');
  let out = S.tmpl.replace(/\{index:(\d+)d\}/g, (_, w) => SAMPLE.index.padStart(+w, '0'));
  Object.entries(SAMPLE).forEach(([k, v]) => { out = out.split(`{${k}}`).join(v); });
  $('tmpl-preview').textContent = out + (S.kind === 'audio' ? '.mp3' : S.kind === 'thumb' ? '.jpg' : '.' + S.container);
  if (!/\{(shortcode|media_id)\}/.test(S.tmpl)) $('tmpl-preview').textContent += '   ⚠ the post id is added at the end, so two posts never share a name';
}
function setTmpl(t) { toks = t; renderTmpl(); saveSettings(); }
$('tmpl-presets').addEventListener('click', (e) => { const b = e.target.closest('[data-p]'); if (b) setTmpl(parseTmpl(b.dataset.p)); });
$('tmpl-palette').addEventListener('click', (e) => {
  const b = e.target.closest('[data-tok]'); if (!b) return;
  const t = b.dataset.tok;
  const last = toks[toks.length - 1];
  const next = [...toks];
  if (t.startsWith('{') && last && last.startsWith('{')) next.push('_'); // auto-separator
  next.push(t); setTmpl(next);
});
$('tmpl').addEventListener('click', (e) => { const x = e.target.closest('[data-x]'); if (x) { const n = [...toks]; n.splice(+x.dataset.x, 1); setTmpl(n); } });
(() => { // drag to reorder
  const box = $('tmpl');
  let from = -1;
  box.addEventListener('dragstart', (e) => { const t = e.target.closest('.tok'); if (!t) return; from = +t.dataset.i; t.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', 'tok'); });
  box.addEventListener('dragend', () => { $$('.tok', box).forEach(t => t.classList.remove('dragging', 'before', 'after')); from = -1; });
  box.addEventListener('dragover', (e) => {
    if (from < 0) return; e.preventDefault(); e.stopPropagation();
    $$('.tok', box).forEach(t => t.classList.remove('before', 'after'));
    const t = e.target.closest('.tok'); if (!t) return;
    const r = t.getBoundingClientRect(); t.classList.add(e.clientX > r.left + r.width / 2 ? 'after' : 'before');
  });
  box.addEventListener('drop', (e) => {
    if (from < 0) return; e.preventDefault(); e.stopPropagation();
    const t = e.target.closest('.tok');
    let to = t ? +t.dataset.i : toks.length;
    if (t && e.clientX > t.getBoundingClientRect().left + t.getBoundingClientRect().width / 2) to++;
    const n = [...toks]; const [tok] = n.splice(from, 1); if (from < to) to--; n.splice(to, 0, tok); setTmpl(n);
  });
})();

/* ═════════════ library ═════════════ */
const PAGE = 100;
let items = [], filtered = [], page = 1, libDirty = true;
let fStatus = '';

async function refreshLibrary() {
  if (!hasBridge()) return;
  try {
    const files = await api().list_logs();
    const next = [];
    for (const f of files || []) {
      const d = await api().load_log(f);
      if (d && Array.isArray(d.items)) {
        const coll = String(f).replace(/\.json$/i, '');
        d.items.forEach(it => { if (it && typeof it === 'object') { if (!it.collection) it.collection = coll; next.push(it); } });
      }
    }
    items = next; dedupe(); libDirty = true;
    if ($('view-library').classList.contains('active')) renderLib();
  } catch (e) { /* keep previous */ }
}
function dedupe() {
  // the same URL in two collections is two separate downloads
  const m = new Map();
  items.forEach(i => m.set(`${i.collection || ''}|${i.url || i.media_id || i.shortcode}`, i));
  items = [...m.values()].sort((a, b) => String(b.timestamp || '').localeCompare(String(a.timestamp || '')));
}
$('btn-load-json').addEventListener('click', () => $('file-logs').click());
$('file-logs').addEventListener('change', (e) => { readLogFiles(e.target.files); e.target.value = ''; });
function readLogFiles(files) {
  Promise.all([...files].map(f => f.text().then(t => [f.name, t]))).then(list => {
    let added = 0;
    list.forEach(([name, t]) => {
      try {
        const d = JSON.parse(t);
        const arr = Array.isArray(d.items) ? d.items : Array.isArray(d.records) ? d.records : null;
        if (!arr) throw 0;
        const coll = name.replace(/(\.media)?\.json$/i, '');
        arr.forEach(it => { if (it && typeof it === 'object') { if (!it.collection) it.collection = coll; items.push(it); added++; } });
      } catch (e) { toast(`${name} is not a download log.`, true); }
    });
    dedupe(); libDirty = true; renderLib();
    if (added) toast(`Loaded ${plural(added, 'entry', 'entries')}.`);
  });
}
function renderLib() {
  const has = items.length > 0;
  $('lib-empty').classList.toggle('hidden', has);
  $('lib-body').classList.toggle('hidden', !has);
  if (!has) return;
  if (libDirty) {
    libDirty = false;
    $('n-all').textContent = nf(items.length);
    $('n-ok').textContent = nf(items.filter(i => i.status === 'ok').length);
    $('n-fail').textContent = nf(items.filter(i => i.status === 'failed').length);
    const keep = $('fq-c').value;
    const cs = [...new Set(items.map(i => i.collection).filter(Boolean))];
    $('fq-c').innerHTML = '<option value="">All collections</option>' + cs.map(c => `<option value="${esc(c)}">${esc(collLabel(c))}</option>`).join('');
    if (cs.includes(keep)) $('fq-c').value = keep;
  }
  applyFilter();
}
$('fq-status').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-v]'); if (!b) return;
  fStatus = b.dataset.v;
  $$('#fq-status button').forEach(x => x.classList.toggle('on', x === b));
  applyFilter();
});
['fq-c', 'fq-t', 'fq-p'].forEach(id => $(id).addEventListener('change', applyFilter));
$('q').addEventListener('input', debounce(applyFilter, 120));
['fq-multi', 'fq-ck'].forEach(id => $(id).addEventListener('click', () => {
  const b = $(id); b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true')); applyFilter();
}));
function applyFilter() {
  const q = $('q').value.trim().toLowerCase();
  const fc = $('fq-c').value, ft = $('fq-t').value, fp = $('fq-p').value;
  const multi = $('fq-multi').getAttribute('aria-pressed') === 'true';
  const ck = $('fq-ck').getAttribute('aria-pressed') === 'true';
  filtered = items.filter(i => {
    if (fStatus && i.status !== fStatus) return false;
    if (fc && i.collection !== fc) return false;
    if (ft && i.media_type !== ft && !(ft === 'image' && i.media_type === 'image_only')) return false;
    if (fp && (i.platform || platGuess(i.url)) !== fp) return false;
    if (multi && (i.creators || []).length <= 1) return false;
    if (ck && !i.used_cookies) return false;
    if (q) {
      const hay = [i.shortcode, i.media_id, i.author, i.username, (i.creators || []).map(c => c.username).join(' '),
        i.caption, i.collection, collLabel(i.collection), i.error_category, i.error_detail, (i.hashtags || []).join(' ')].join(' ').toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  page = 1; renderRows(); renderPager();
  $('count').textContent = filtered.length === items.length ? plural(items.length, 'entry', 'entries') : `${nf(filtered.length)} of ${nf(items.length)}`;
  const nFail = filtered.filter(i => i.status === 'failed').length;
  $('btn-copy-failed').classList.toggle('hidden', !nFail);
  $('btn-copy-failed').textContent = `Copy ${plural(nFail, 'failed link')}`;
}
$('btn-copy-failed').addEventListener('click', () =>
  copyText(filtered.filter(i => i.status === 'failed').map(i => i.url).filter(Boolean).join('\n'), 'Failed links copied. Paste them into a new run.'));

const ICONS = {
  video: '<svg viewBox="0 0 20 20"><rect x="2.8" y="5" width="10.4" height="10" rx="2"/><path d="m13.2 8.6 4-2.3v7.4l-4-2.3"/></svg>',
  carousel: '<svg viewBox="0 0 20 20"><rect x="5.5" y="5.5" width="11" height="11" rx="2"/><path d="M3.5 13.5v-8a2 2 0 0 1 2-2h8"/></svg>',
  image: '<svg viewBox="0 0 20 20"><rect x="3" y="3.5" width="14" height="13" rx="2"/><circle cx="7.5" cy="8" r="1.4"/><path d="m3.5 14.5 4.2-4 3.3 3 2.3-2 3.2 3"/></svg>',
  audio: '<svg viewBox="0 0 20 20"><path d="M7.5 14.5V5l8-1.5v9.5"/><circle cx="5.5" cy="14.5" r="2"/><circle cx="13.5" cy="13" r="2"/></svg>',
  other: '<svg viewBox="0 0 20 20"><path d="M5 2.8h6.5L15.2 6.5v10.7H5z"/></svg>',
};
const typeIcon = (i) => ICONS[i.format === 'mp3' ? 'audio' : i.media_type === 'image_only' || i.media_type === 'thumbnail' ? 'image' : i.media_type] || ICONS.other;
function fmtDate(ts) {
  const d = new Date(ts); if (!ts || isNaN(d)) return '—';
  const same = d.toDateString() === new Date().toDateString();
  return same ? d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: d.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' });
}
function renderRows() {
  const s = (page - 1) * PAGE, slice = filtered.slice(s, s + PAGE);
  $('rows').innerHTML = slice.length ? slice.map((i, k) => {
    const names = (i.creators || []).map(c => c.username).filter(Boolean);
    const who = i.username || i.author || names[0] || (i.media_id || i.shortcode || '?');
    const extra = names.length > 1 ? `<span class="tag" title="${esc(names.join(', '))}">+${names.length - 1}</span>` : '';
    const ck = i.used_cookies ? '<span class="tag">cookies</span>' : '';
    const line2 = i.status === 'failed'
      ? `<span class="sub err" title="${esc(i.error_detail || '')}">${esc(i.error_category || 'failed')}${i.error_detail ? ' · ' + esc(String(i.error_detail).slice(0, 110)) : ''}</span>`
      : i.caption ? `<span class="sub" title="${esc(String(i.caption).slice(0, 400))}">${esc(String(i.caption).slice(0, 140))}</span>`
      : `<span class="sub mono">${esc(i.media_id || i.shortcode || '')}</span>`;
    const st = i.status === 'ok' ? '<span class="st ok">Saved</span>' : i.status === 'failed' ? '<span class="st fail">Failed</span>' : `<span class="st">${esc(String(i.status || '?').replace('_', ' '))}</span>`;
    return `<tr data-i="${s + k}" tabindex="0">
      <td class="c-type"><span class="type-ico">${typeIcon(i)}</span></td>
      <td><span class="who"><strong>${esc(who)}</strong>${extra}${ck}</span>${line2}</td>
      <td class="c-coll"><span class="cell-muted">${esc(collLabel(i.collection) || '—')}</span></td>
      <td class="c-status">${st}</td>
      <td class="c-date"><span class="cell-muted">${fmtDate(i.timestamp)}</span></td></tr>`;
  }).join('') : '<tr><td colspan="5" class="table-empty">Nothing matches these filters.</td></tr>';
}
$('rows').addEventListener('click', (e) => { const tr = e.target.closest('tr[data-i]'); if (tr) openPeek(+tr.dataset.i, tr); });
$('rows').addEventListener('keydown', (e) => {
  const tr = e.target.closest('tr[data-i]'); if (!tr) return;
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPeek(+tr.dataset.i, tr); }
  if (e.key === 'ArrowDown' || e.key === 'j') { e.preventDefault(); (tr.nextElementSibling || tr).focus(); }
  if (e.key === 'ArrowUp' || e.key === 'k') { e.preventDefault(); (tr.previousElementSibling || tr).focus(); }
});
function renderPager() {
  const n = Math.ceil(filtered.length / PAGE), el = $('pager');
  if (n <= 1) { el.innerHTML = ''; return; }
  const set = [...new Set([1, n, page - 1, page, page + 1].filter(p => p >= 1 && p <= n))].sort((a, b) => a - b);
  let h = `<button data-p="${page - 1}" ${page === 1 ? 'disabled' : ''}>‹</button>`;
  set.forEach((p, ix) => { if (ix && p - set[ix - 1] > 1) h += '<span>…</span>'; h += `<button data-p="${p}" class="${p === page ? 'on' : ''}">${p}</button>`; });
  el.innerHTML = h + `<button data-p="${page + 1}" ${page === n ? 'disabled' : ''}>›</button>`;
}
$('pager').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-p]'); if (!b || b.disabled) return;
  page = +b.dataset.p; renderRows(); renderPager(); document.querySelector('.stage').scrollTo({ top: 0 });
});

/* preview drawer */
let peekItem = null;
function fileUrl(p) {
  if (!p) return '';
  const s = String(p).replace(/\\/g, '/');
  // A log can name a network share; only preview those inside the output folder.
  if (s.startsWith('//') && !s.toLowerCase().startsWith(String(outAbs || '\n').replace(/\\/g, '/').toLowerCase())) return '';
  if (/^[a-zA-Z]:\//.test(s)) return 'file:///' + encodeURI(s);
  if (s.startsWith('/')) return 'file://' + encodeURI(s);
  return encodeURI(s);
}
function openPeek(idx, tr) {
  const i = filtered[idx]; if (!i) return;
  peekItem = i;
  $$('#rows tr.sel').forEach(r => r.classList.remove('sel')); if (tr) tr.classList.add('sel');
  $('p-title').textContent = i.media_id || i.shortcode || 'Preview';
  const path = i.saved_path || '', low = path.toLowerCase(), url = fileUrl(path);
  const m = $('p-media');
  if (!path) m.innerHTML = `<span style="padding:30px">${i.status === 'failed' ? 'Not downloaded' : 'No file recorded'}</span>`;
  else if (/\.(jpe?g|png|webp|gif|heic)$/.test(low)) m.innerHTML = `<img src="${esc(url)}" alt="">`;
  else if (/\.(mp3|m4a|ogg|opus|wav)$/.test(low)) m.innerHTML = `<audio controls preload="metadata" src="${esc(url)}"></audio>`;
  else m.innerHTML = `<video controls preload="metadata" src="${esc(url)}"></video>`;
  const media = m.querySelector('img,video,audio');
  if (media) media.addEventListener('error', () => { m.innerHTML = `<span style="padding:30px">Can't preview this file here${hasBridge() ? '' : ' (preview needs the desktop app)'}.</span>`; }, { once: true });

  const failed = i.status === 'failed';
  $('p-err').classList.toggle('hidden', !failed);
  if (failed) { $('p-err-cat').textContent = i.error_category || 'failed'; $('p-err-txt').textContent = i.error_detail || ''; }
  const cs = (i.creators || []).filter(c => c.username || c.id);
  $('p-creators').innerHTML = cs.map(c => `<span class="creator">@${esc(c.username || c.id)}<small>${esc(c.role || '')}</small></span>`).join('')
    + (i.coauthor_check === 'unavailable' ? '<span class="creator"><small>co-authors not verifiable</small></span>' : '');
  $('p-caption').textContent = i.caption || '';
  const rows = [
    ['Collection', collLabel(i.collection)], ['Site', cap(i.platform || platGuess(i.url))], ['Type', i.media_type],
    ['Posted', i.upload_date ? `${String(i.upload_date).slice(0, 4)}-${String(i.upload_date).slice(4, 6)}-${String(i.upload_date).slice(6, 8)}` : ''],
    ['Saved', i.timestamp ? new Date(i.timestamp).toLocaleString() : ''],
    ['Likes', i.like_count != null ? nf(i.like_count) : ''], ['Views', i.view_count != null ? nf(i.view_count) : ''],
    ['Size', i.resolution || ''], ['Login', i.used_cookies ? (i.cookie_fallback ? 'cookies (fallback)' : 'cookies') : ''],
    ['File', path], ['Link', i.url],
  ].filter(([, v]) => v);
  $('p-meta').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  $('p-open-file').classList.toggle('hidden', !path);
  $('peek').classList.add('open'); $('peek').setAttribute('aria-hidden', 'false');
}
function closePeek() {
  $('peek').classList.remove('open'); $('peek').setAttribute('aria-hidden', 'true');
  $$('#p-media video, #p-media audio').forEach(v => v.pause());
  $$('#rows tr.sel').forEach(r => r.classList.remove('sel'));
  if (!$('sheet').classList.contains('open')) $('scrim').classList.remove('open');
}
$('p-close').addEventListener('click', closePeek);
$('p-copy').addEventListener('click', () => copyText(`[${peekItem.error_category}] ${peekItem.error_detail || ''}`, 'Error copied.'));
$('p-open-url').addEventListener('click', () => peekItem && copyText(peekItem.url, 'Link copied.'));
$('p-open-file').addEventListener('click', () => peekItem && openPath(peekItem.saved_path));

/* ═════════════ boot ═════════════ */
paintFormat(); paintModeHint(); paintPaceHint(); paintCoauthor(); renderSummary();
initTemplates(); updateOutAbs();
setTimeout(() => { if (!hasBridge()) { checkStatus(); scanCookies(false); paintLoginUsage(); } }, 400);
