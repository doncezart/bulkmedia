'use strict';
/* BulkMedia frontend. Runs inside pywebview (real downloads) or as a plain
 * page (preview + demo run), so every bridge call is guarded. */

const $ = (id) => document.getElementById(id);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const nf = (n) => Number(n || 0).toLocaleString('en-US');
const plural = (n, one, many) => `${nf(n)} ${n === 1 ? one : (many || one + 's')}`;
const api = () => (window.pywebview && window.pywebview.api) || null;
const hasBridge = () => !!api();
const hide = (el, on) => (typeof el === 'string' ? $(el) : el).classList.toggle('hidden', !!on);
const store = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* storage off */ } };
const stored = (key, fallback) => { try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch (e) { return fallback; } };
const baseName = (p) => String(p || '').split(/[\\/]/).pop();
const sepOf = (p) => (String(p).includes('/') && !String(p).includes('\\') ? '/' : '\\');
function shortPath(p) {
  const parts = String(p).split(/[\\/]/).filter(Boolean);
  return parts.length > 3 ? ['…', ...parts.slice(-2)].join(sepOf(p)) : String(p);
}
const folderSafe = (s) => String(s || '').replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ').replace(/\s+/g, ' ').trim().replace(/[. ]+$/, '').slice(0, 80);
const cap = (s) => ({ youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram', generic: 'Other' }[s] || s);
const mb = (bytes) => (bytes / 1048576).toFixed(1);
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
function throttle(fn, ms) { let t = 0; return () => { if (!t) t = setTimeout(() => { t = 0; fn(); }, ms); }; }
function fmtDur(s) {
  if (s < 90) return plural(Math.max(1, Math.round(s)), 'second');
  if (s < 5400) return `${Math.round(s / 60)} minutes`;
  return `${(s / 3600).toFixed(1).replace('.0', '')} hours`;
}

function toast(msg, isErr) {
  const d = document.createElement('div');
  d.className = 'toast' + (isErr ? ' err' : '');
  d.textContent = msg;
  $('toasts').appendChild(d);
  setTimeout(() => d.remove(), isErr ? 6000 : 3800);
}
async function copyText(t, okMsg) {
  try { await navigator.clipboard.writeText(t); toast(okMsg || 'Copied'); }
  catch (e) {
    const ta = Object.assign(document.createElement('textarea'), { value: t });
    document.body.appendChild(ta); ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e2) { /* stays false */ }
    ta.remove();
    toast(ok ? okMsg || 'Copied' : 'Could not copy', !ok);
  }
}
const appOnly = () => toast('This needs the desktop app.', true);
async function openPath(p) {
  if (!hasBridge()) return appOnly();
  try { const r = await api().open_path(p); if (!r.ok) toast(r.error, true); } catch (e) { toast(String(e), true); }
}
async function openLink(url) {
  if (!hasBridge()) { if (/^https?:\/\//i.test(url)) window.open(url, '_blank', 'noopener'); return; }
  try { const r = await api().open_link(url); if (!r.ok) toast(r.error || 'Could not open your browser.', true); } catch (e) { toast(String(e), true); }
}
const REPO = 'https://github.com/doncezart/bulkmedia';
const LINKS = {
  collector: 'https://raw.githubusercontent.com/doncezart/bulkmedia/main/userscript/ig-bulk-collector.user.js',
  tampermonkey: 'https://www.tampermonkey.net/',
  cookies: REPO + '/blob/main/docs/cookies.md',
};

/* ═════════════ settings ═════════════
 * Every setting lives here once. The Download panel and the Settings page are
 * both drawn from it, so they can never disagree. */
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
const S = { ...DEFAULTS, ...stored('bm.settings', {}) };
const OPT = {
  kind: [['video', 'Media'], ['audio', 'Audio'], ['thumb', 'Cover']],
  vq: [['best', 'Best'], ['1080p', '1080p'], ['720p', '720p'], ['480p', '480p']],
  aq: [['192', '192 kbps'], ['256', '256 kbps'], ['320', '320 kbps']],
  container: [['mp4', 'MP4'], ['mkv', 'MKV'], ['webm', 'WebM']],
  folders: [['name', 'Collection name'], ['id', 'Number']],
  mode: [
    ['fallback', 'Only if needed', 'Public posts download without your account. Private and age-restricted posts use it.'],
    ['always', 'Always', 'Every post is downloaded with your account. The riskiest choice for it.'],
    ['never', 'Never', 'Private and age-restricted posts are skipped. The safest choice for your account.']],
  pace: [
    ['off', 'No pause', 'Instagram usually blocks this after a few hundred posts.', 0],
    ['fast', 'Fast', 'Waits 0.5 to 1.5 seconds between posts. For small batches.', 1],
    ['balanced', 'Balanced', 'Waits 2 to 5 seconds between posts. Fine for most downloads.', 3.5],
    ['gentle', 'Gentle', 'Waits 5 to 12 seconds between posts. Best for big batches.', 8.5]],
  loginLimit: [['25', '25 posts a day'], ['50', '50 posts a day'], ['100', '100 posts a day'], ['250', '250 posts a day'], ['0', 'No limit']],
  coauthor: [
    ['auto', 'Automatic', 'Uses what was already downloaded first, then the public page. Your login is only used when Login allows it.'],
    ['ytdlp', 'No extra requests', 'Only finds co-authors that came along with the post.'],
    ['cookies', 'With my login', 'Up to one extra request with your login per post.'],
    ['web', 'From the public page', 'One extra request without your login per post.']],
};
const opt = (key, v = S[key]) => OPT[key].find(o => o[0] === v) || OPT[key][0];
Object.keys(OPT).forEach(k => { S[k] = opt(k)[0]; }); // forget values that no longer exist

const seg = (k) => `<div class="seg" data-seg="${k}"></div>`;
const pick = (k) => `<span class="pick"><select data-sel="${k}"></select></span>`;
const toggle = (k) => `<button class="switch" data-sw="${k}" role="switch"></button>`;
const cards = (k) => `<div class="cards" data-cards="${k}"></div>`;
const act = (name, label) => `<button class="btn" data-act="${name}">${label}</button>`;

/* One row: [title, explanation, control, setting key(s), full width] */
const SECTIONS = [
  ['saving', 'Saving', [
    ['Folder', 'Where your downloads go. Each collection gets its own folder inside.<br><span class="mono" data-out-full></span>',
      '<div class="field-row"><input class="field" data-in="out" spellcheck="false" aria-label="Folder"><button class="btn" data-browse="output">Change</button></div>'],
    ['Name collection folders by', 'Changing this does not download anything twice.', seg('folders'), 'folders'],
    ['File names', 'Click parts to add them, or type your own text. Drag them to change the order.', '<div class="build open" data-build></div>', 'tmpl', true],
    ['Saved previews', 'Small pictures from collector files, so you can look before you download. <span id="prev-info"></span>', act('clearprev', 'Clear')],
  ]],
  ['format', 'Format', [
    ['Save posts as', 'Media saves videos and photos. Audio saves MP3 files. Cover saves only the preview picture.', seg('kind'), 'kind'],
    ['Highest video quality', 'Lower quality saves disk space.', pick('vq'), 'vq'],
    ['Video file type', 'MP4 plays everywhere.', seg('container'), 'container'],
    ['MP3 quality', 'For posts saved as audio.', seg('aq'), 'aq'],
    ['Write title, creator and date into the file', 'Other apps can then show them.', toggle('embedmeta'), 'embedmeta'],
    ['Add the cover picture to the file', '', toggle('embedthumb'), 'embedthumb'],
    ['Test run', 'Checks the posts but downloads nothing.', toggle('dry'), 'dry'],
  ]],
  ['login', 'Login', [
    ['Login file', '<span id="cookie-state"></span>', '<span class="btns" id="cookie-btns"></span>'],
    ['When may BulkMedia use your login?', '', cards('mode'), 'mode', true],
    ['Daily limit', '<span id="login-usage"></span><span class="use" id="login-bar"><i></i></span>', pick('loginLimit'), 'loginLimit'],
  ]],
  ['speed', 'Speed and network', [
    ['Speed', 'Slower is safer. Instagram blocks fast, regular downloads.', cards('pace'), 'pace', true],
    ['Proxy', '<span id="proxy-hint"></span>',
      '<div class="field-row"><input class="field" data-in="proxy" placeholder="socks5://host:port" spellcheck="false" autocomplete="off" aria-label="Proxy address"><button class="btn" data-act="proxy">Test</button></div>'],
  ]],
  ['details', 'Post details', [
    ['Save details about each post', 'Creators, likes, place and tagged people. You can search them in the Library.', toggle('meta'), 'meta'],
    ['Find co-authors', '<span id="coauthor-hint"></span>', pick('coauthor'), 'coauthor'],
    ['Saved co-author results', 'BulkMedia remembers them so it never asks twice.', act('coauth', 'Forget them')],
  ]],
  ['tools', 'Updates and tools', [
    ['<span data-tool-name="ytdlp">yt-dlp</span>', '<span data-tool-state="ytdlp"></span> If many downloads start to fail, update this first.',
      '<button class="btn hidden" data-tool="ytdlp">Check for update</button><button class="btn go hidden" data-act="restart" id="btn-restart">Restart now</button>'],
    ['ffmpeg', '<span data-tool-state="ffmpeg"></span> Needed for the best video quality and MP3.', '<button class="btn hidden" data-tool="ffmpeg">Install ffmpeg</button>'],
    ['<span data-tool-name="deno">Deno</span>', '<span data-tool-state="deno"></span> YouTube needs it.', '<button class="btn hidden" data-tool="deno">Install Deno</button>'],
    ['instaloader', '<span data-tool-state="instaloader"></span> Backup for photo posts.', ''],
    ['Browser look-alike', '<span data-tool-state="impersonate"></span> Makes requests look like they come from Chrome.', ''],
    ['<span id="app-version">BulkMedia</span>', 'Free and open source.', act('bug', 'Copy info for a bug report')],
  ]],
];
const text = (html) => html.replace(/<[^>]*>/g, ' ');
$('set-nav').innerHTML = SECTIONS.map(([id, name]) => `<button data-sec="${id}">${name}</button>`).join('');
$('set-secs').innerHTML = SECTIONS.map(([id, name, rows]) => `<section class="sec" id="sec-${id}"><h2>${name}</h2>${rows.map(([title, why, ctl, key, wide]) => `
  <div class="set ${wide ? 'wide' : ''}" data-find="${esc(text(`${name} ${title} ${why}`).toLowerCase() + (key && OPT[key] ? ' ' + OPT[key].map(o => o[1]).join(' ').toLowerCase() : ''))}">
    <div><b>${title}</b>${why ? `<p>${why}</p>` : ''}${key ? `<span class="chg hidden" data-chg="${key}">Changed<button class="link" data-reset="${key}">Use the default</button></span>` : ''}</div>
    ${wide ? ctl : `<div class="ctl">${ctl}</div>`}</div>`).join('')}</section>`).join('');

// the controls are built once; draw() only changes what is selected
$$('[data-seg]').forEach(box => { box.innerHTML = OPT[box.dataset.seg].map(([v, l]) => `<button data-set="${box.dataset.seg}" data-v="${v}">${l}</button>`).join(''); });
$$('[data-cards]').forEach(box => { box.innerHTML = OPT[box.dataset.cards].map(([v, l, why]) => `<button class="card" data-set="${box.dataset.cards}" data-v="${v}"><i></i><b>${l}</b><small>${why}</small></button>`).join(''); });
$$('[data-sel]').forEach(sel => { if (OPT[sel.dataset.sel]) sel.innerHTML = OPT[sel.dataset.sel].map(([v, l]) => `<option value="${v}">${l}</option>`).join(''); });
$$('.set').forEach(row => { const b = row.querySelector('b'); $$('.switch, select', row).forEach(c => c.setAttribute('aria-label', b.textContent)); });

let savedTimer = 0;
function setting(key, value) {
  if (S[key] === value) return draw();
  S[key] = value;
  store('bm.settings', S);
  $('saved-note').textContent = 'Saved';
  $('saved-note').classList.add('show');
  clearTimeout(savedTimer);
  savedTimer = setTimeout(() => $('saved-note').classList.remove('show'), 1400);
  if (key === 'out') updateOutAbs();
  if (key === 'loginLimit') loadLoginUsage();
  if (key === 'proxy') proxyNote = null;
  if (key === 'folders') loadProgress();
  draw();
}

let loginUsed = 0, proxyNote = null, outAbs = '', outBad = false;
const needsFile = () => !S.cookies && S.mode !== 'never';
function draw() {
  $$('[data-set]').forEach(b => { const on = S[b.dataset.set] === b.dataset.v; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
  $$('[data-sw]').forEach(b => b.setAttribute('aria-checked', !!S[b.dataset.sw]));
  $$('[data-sel]').forEach(s => { s.value = S[s.dataset.sel]; });
  $$('[data-in]').forEach(i => { if (i !== document.activeElement) i.value = i.dataset.in === 'out' ? shortPath(outAbs || S.out) : S[i.dataset.in]; });
  $$('[data-chg]').forEach(c => hide(c, S[c.dataset.chg] === DEFAULTS[c.dataset.chg]));
  $$('[data-for]').forEach(e => hide(e, e.dataset.for !== S.kind));
  $$('[data-tmpl-sample]').forEach(e => { e.textContent = sampleName(); e.title = e.textContent; });
  $$('[data-out-full]').forEach(e => { e.textContent = outAbs; });
  $$('[data-out-note]').forEach(e => { e.textContent = 'This folder cannot be written to.'; hide(e, !outBad); });

  // Download panel
  const why = $('why-login');
  why.innerHTML = needsFile()
    ? 'No login file added yet, so private posts will be skipped. <button class="link" data-act="cookies">Add login file</button>'
    : esc(opt('mode')[2]) + (S.mode === 'fallback' && +S.loginLimit ? ` Up to ${nf(S.loginLimit)} a day.` : '');
  why.classList.toggle('warn', needsFile() || S.mode === 'always');
  $('why-pace').textContent = opt('pace')[2];
  $('why-pace').classList.toggle('warn', S.pace === 'off');
  hide('proxy-on', !S.proxy);
  hide('dry-note', !S.dry);

  // Settings page
  $('cookie-state').innerHTML = S.cookies
    ? `<span class="good">${esc(baseName(S.cookies))} added.</span> It stays on this computer.`
    : '<span class="warn">Not added yet.</span> Without it, only public posts can be downloaded.';
  $('cookie-state').title = S.cookies;
  $('cookie-btns').innerHTML = S.cookies
    ? act('nocookies', 'Remove') + act('cookies', 'Choose another')
    : act('cookiehelp', 'How to get it') + act('cookies', 'Add login file');
  const limit = +S.loginLimit;
  $('login-usage').textContent = limit
    ? `${nf(loginUsed)} of ${nf(limit)} used today. Instagram posts that need your login wait until tomorrow once it is reached.`
    : `${nf(loginUsed)} used today. Without a limit, a big download can send hundreds of requests from your account.`;
  hide('login-bar', !limit);
  $('login-bar').classList.toggle('full', loginUsed >= limit);
  $('login-bar').firstChild.style.width = (limit ? Math.min(100, loginUsed / limit * 100) : 0) + '%';
  const ph = $('proxy-hint');
  ph.textContent = proxyNote ? proxyNote.text : 'Only for downloads without your login. If it stops working, the download stops instead of using your own address. It does not protect your account.';
  ph.className = proxyNote ? (proxyNote.ok ? 'good' : 'warn') : '';
  document.querySelector('[data-sel="coauthor"]').disabled = !S.meta;
  $('coauthor-hint').textContent = S.meta ? opt('coauthor')[2] : 'Off, because details are not saved.';
  drawStart();
}

/* every click on a setting or shared button, wherever it is drawn */
const ACTIONS = {
  cookies: pickCookies,
  nocookies: () => setting('cookies', ''),
  cookiehelp: () => openLink(LINKS.cookies),
  proxy: testProxy,
  coauth: clearCoauthors,
  restart: async () => { const r = await api().restart(); if (r && !r.ok) toast(r.error, true); },
  bug: copyBugInfo,
  clearprev: clearPreviews,
  names: () => openBuilder(!$('p-build').classList.contains('open')),
  uselogin: () => start({ ...lastOpts, cookies_mode: 'always' }), // this run only, after the user asked for it
};
document.addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  const d = b.dataset;
  if (d.set) setting(d.set, d.v);
  else if (d.sw) setting(d.sw, !S[d.sw]);
  else if (d.off) setting(d.off, false);
  else if (d.reset) { setting(d.reset, DEFAULTS[d.reset]); if (d.reset === 'tmpl') renderTmpl(); }
  else if (d.browse) pickOutput();
  else if (d.act) ACTIONS[d.act]();
  else if (d.view) show(d.view);
  else if (d.settings) show('settings', d.settings);
});
document.addEventListener('change', (e) => {
  const d = e.target.dataset;
  if (d.sel) setting(d.sel, e.target.value);
  else if (d.in) setting(d.in, e.target.value.trim() || DEFAULTS[d.in]);
});
// the folder is shown short, and in full while you edit it
document.addEventListener('focusin', (e) => { if (e.target.dataset.in === 'out') { e.target.value = outAbs || S.out; e.target.select(); } });
document.addEventListener('focusout', (e) => { if (e.target.dataset.in) setTimeout(draw); });
document.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.dataset && e.target.dataset.in) e.target.blur(); });

/* The outline that shows where you are is for people who move with Tab. Without
 * this, any key press leaves it behind on the next thing you click. */
document.addEventListener('keydown', (e) => { if (e.key === 'Tab') document.documentElement.classList.add('tabbing'); }, true);
document.addEventListener('pointerdown', () => document.documentElement.classList.remove('tabbing'), true);

/* ═════════════ screens and shortcuts ═════════════ */
let view = 'download';
function show(name, section) {
  view = name;
  const screen = name !== 'download' ? name : run ? 'run' : src ? 'setup' : 'empty';
  $$('.view').forEach(v => v.classList.toggle('on', v.id === 'view-' + screen));
  $$('.top [data-view]').forEach(b => { b.classList.toggle('on', b.dataset.view === name); b.toggleAttribute('aria-current', b.dataset.view === name); });
  if (name !== 'library') stopPreview();
  if (name === 'library') renderLib();
  if (name === 'settings') {
    $('set-sub').textContent = running ? 'A download is running. Changes are used from the next one.' : 'Changes are saved right away';
    loadPreviewInfo();
    if (section) { $('set-q').value = ''; findSetting(); jumpTo(section); }
    else markSection();
  }
}
function jumpTo(id) {
  $('set-main').scrollTop = $('sec-' + id).offsetTop - $('set-main').offsetTop;
  markSection(id);
}
function markSection(id) {
  const top = $('set-main').scrollTop + $('set-main').offsetTop + 80;
  if (!id) { id = 'saving'; $$('.sec').forEach(s => { if (!s.classList.contains('hidden') && s.offsetTop <= top) id = s.id.slice(4); }); }
  $$('#set-nav button').forEach(b => b.classList.toggle('on', b.dataset.sec === id));
}
$('set-nav').addEventListener('click', (e) => { const b = e.target.closest('button'); if (!b) return; $('set-q').value = ''; findSetting(); jumpTo(b.dataset.sec); });
$('set-main').addEventListener('scroll', () => markSection());
$('set-q').addEventListener('input', findSetting);
function findSetting() {
  const words = $('set-q').value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  $$('.set').forEach(r => hide(r, !words.every(w => r.dataset.find.includes(w))));
  $$('.sec').forEach(s => hide(s, !$$('.set:not(.hidden)', s).length));
  hide('set-none', $$('.sec:not(.hidden)').length);
}

document.addEventListener('keydown', (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT|OPTION)$/.test(e.target.tagName) && e.target.type !== 'checkbox';
  if (e.key === 'Escape') { if (!typing) { if (view === 'download' && peek) closePeek(); else closeInfo(); } return; }
  if (e.ctrlKey || e.metaKey) {
    const to = { 1: 'download', 2: 'library', ',': 'settings' }[e.key];
    if (to) { e.preventDefault(); show(to); }
    return;
  }
  if (typing) return;
  if (e.key === '/') {
    const box = view === 'library' ? $('q') : view === 'settings' ? $('set-q') : null;
    if (box) { e.preventDefault(); box.focus(); }
  }
});

/* ═════════════ bridge ═════════════ */
let pollTimer = 0;
function startPolling(fast) {
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try { (await api().get_events() || []).forEach(onEvent); } catch (e) { /* skip tick */ }
  }, fast ? 150 : 700);
}
window.addEventListener('pywebviewready', () => {
  startPolling(false);
  checkStatus(); updateOutAbs(); scanCookies(); initTemplates(); refreshLibrary(); loadLoginUsage();
});

/* ═════════════ pictures ═════════════
 * Covers are the downloaded files themselves. They are only loaded while they
 * are on screen, because a library can hold thousands of videos. */
const ICONS = {
  video: '<svg viewBox="0 0 20 20"><rect x="2.8" y="5" width="10.4" height="10" rx="2"/><path d="m13.2 8.6 4-2.3v7.4l-4-2.3"/></svg>',
  carousel: '<svg viewBox="0 0 20 20"><rect x="5.5" y="5.5" width="11" height="11" rx="2"/><path d="M3.5 13.5v-8a2 2 0 0 1 2-2h8"/></svg>',
  image: '<svg viewBox="0 0 20 20"><rect x="3" y="3.5" width="14" height="13" rx="2"/><circle cx="7.5" cy="8" r="1.4"/><path d="m3.5 14.5 4.2-4 3.3 3 2.3-2 3.2 3"/></svg>',
  audio: '<svg viewBox="0 0 20 20"><path d="M7.5 14.5V5l8-1.5v9.5"/><circle cx="5.5" cy="14.5" r="2"/><circle cx="13.5" cy="13" r="2"/></svg>',
  other: '<svg viewBox="0 0 20 20"><path d="M5 2.8h6.5L15.2 6.5v10.7H5z"/></svg>',
};
const RE_IMAGE = /\.(jpe?g|png|webp|gif|avif)$/i, RE_AUDIO = /\.(mp3|m4a|aac|ogg|opus|wav|flac)$/i, RE_VIDEO = /\.(mp4|webm|mov|m4v|mkv)$/i;
const typeIcon = (i) => ICONS[i.format === 'mp3' || RE_AUDIO.test(i.saved_path || '') ? 'audio' : /^(image_only|thumbnail)$/.test(i.media_type) ? 'image' : i.media_type] || ICONS.other;
function fileUrl(p) {
  if (!p) return '';
  const s = String(p).replace(/\\/g, '/');
  // A log can name a network share; only preview those inside the output folder.
  if (s.startsWith('//') && !s.toLowerCase().startsWith(String(outAbs || '\n').replace(/\\/g, '/').toLowerCase())) return '';
  const url = encodeURI(s).replace(/#/g, '%23').replace(/\?/g, '%3F');
  return /^[a-zA-Z]:\//.test(s) ? 'file:///' + url : s.startsWith('/') ? 'file://' + url : url;
}
function cover(path, fallback = '') {
  const url = fileUrl(path);
  if (url && RE_IMAGE.test(path)) return `<img data-src="${esc(url)}" alt="">`;
  if (url && RE_VIDEO.test(path)) return `<video data-src="${esc(url)}#t=0.1" muted preload="metadata" tabindex="-1"></video>`;
  return fallback;
}
const watcher = new IntersectionObserver((entries) => entries.forEach(({ target, isIntersecting }) => {
  if (isIntersecting) { if (!target.getAttribute('src')) target.src = target.dataset.src; }
  else if (target.tagName === 'VIDEO' && target.getAttribute('src')) { target.removeAttribute('src'); target.load(); }
}), { rootMargin: '200px' });
const watchCovers = (root) => $$('[data-src]', root).forEach(m => {
  watcher.observe(m);
  m.addEventListener('error', () => { if (m.getAttribute('src')) m.replaceWith(Object.assign(document.createElement('span'), { className: 'ph', innerHTML: m.tagName === 'IMG' ? ICONS.image : ICONS.video })); });
});
const clock = (s) => (s ? `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}` : '');

/* ═════════════ source: choose, paste, drop ═════════════ */
let src = null;          // detect_source result
let srcPath = null;      // real path (bridge) or file name (preview)
let srcName = '';
let profileUrl = null;   // single pasted channel, playlist or user
let colls = [];          // [{id, name, custom, count, platform, on}]
let progress = null;     // {collection id, or '' for a single folder: {new, saved, failed, covers}}
let pendingDropName = null;

$('btn-choose').addEventListener('click', (e) => { e.stopPropagation(); chooseFile(); });
$('drop').addEventListener('click', (e) => { if (!e.target.closest('button')) chooseFile(); });
$('btn-change').addEventListener('click', resetSource);
$('btn-collector').addEventListener('click', () => openLink(LINKS.collector));
$('btn-tamper').addEventListener('click', () => openLink(LINKS.tampermonkey));

async function chooseFile() {
  if (!hasBridge()) { $('file-src').click(); return; }
  try { const p = await api().pick_path('urls'); if (p) detectFile(p); } catch (e) { toast(String(e), true); }
}
$('file-src').addEventListener('change', (e) => { if (e.target.files[0]) sniffFile(e.target.files[0]); e.target.value = ''; });

// a file can be dropped anywhere in the window
const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
['dragenter', 'dragover'].forEach(t => document.addEventListener(t, (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  $('drop').classList.add('over');
}));
document.addEventListener('dragleave', (e) => { if (!e.relatedTarget) $('drop').classList.remove('over'); });
document.addEventListener('drop', (e) => {
  if (!e.dataTransfer || !e.dataTransfer.files.length) return;
  e.preventDefault();
  $('drop').classList.remove('over');
  const f = e.dataTransfer.files[0];
  if (view === 'library') { readLogFiles(e.dataTransfer.files); return; }
  if (running) { toast('A download is running. Stop it before opening another file.', true); return; }
  // pywebview attaches the real path when a Python drop handler is bound;
  // app.py also queues it as a `file_dropped` event as a backup.
  const full = f.pywebviewFullPath || f.path;
  if (hasBridge() && full) { detectFile(full); return; }
  if (hasBridge()) { pendingDropName = f.name; setTimeout(() => { if (pendingDropName) sniffFile(f); }, 600); return; }
  sniffFile(f);
});

const PASTE_HINT = 'One link per line is easiest, but any text with links works.';
function showPaste(on) {
  hide('paste', !on); hide('drop', on); hide('reject', true);
  $('paste-hint').textContent = PASTE_HINT;
  if (on) $('paste-text').focus();
}
$('btn-paste').addEventListener('click', (e) => { e.stopPropagation(); showPaste(true); });
$('btn-paste-cancel').addEventListener('click', () => showPaste(false));
$('btn-paste-add').addEventListener('click', addPasted);
$('paste-text').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) addPasted();
  if (e.key === 'Escape') showPaste(false);
});

const PROFILE_RE = /(youtube\.com\/(@[^/?#]+|channel\/|c\/|user\/|playlist\?)|tiktok\.com\/@[^/?#]+\/?$)/i;
async function addPasted() {
  const urls = [...new Set($('paste-text').value.split(/[\s,]+/).filter(u => /^https?:\/\//i.test(u)))];
  const hint = $('paste-hint');
  if (!urls.length) { hint.textContent = 'No links found. Paste whole links that start with https://'; return; }
  if (urls.length === 1 && PROFILE_RE.test(urls[0])) {
    const url = urls[0];
    const handle = (url.match(/@([^/?#]+)/) || url.match(/list=([^&]+)/) || [, 'channel'])[1];
    acceptSource({ ok: true, kind: 'profile', totalLinks: null, platforms: { [platGuess(url)]: 1 } }, { name: url, target: folderSafe(handle), path: null, profile: url });
    return;
  }
  if (urls.length === 1 && /instagram\.com\/[A-Za-z0-9._]+\/?$/i.test(urls[0])) {
    hint.textContent = 'For an Instagram profile, open it in your browser, press Start Scan in the collector and open its file here.';
    return;
  }
  const name = plural(urls.length, 'pasted link');
  if (!hasBridge()) {
    acceptSource({ ok: true, kind: 'urllist', totalLinks: urls.length, platforms: countPlats(urls), _urls: urls }, { name, target: 'pasted', path: 'pasted.txt' });
    return;
  }
  try {
    const r = await api().save_pasted_links(urls.join('\n'));
    if (r.ok) acceptSource({ ...r, _urls: urls }, { name, target: 'pasted', path: r.path });
    else hint.textContent = r.error;
  } catch (e) { toast(String(e), true); }
}

async function detectFile(path) {
  pendingDropName = null;
  try {
    const info = await api().detect_source(path);
    if (!info.ok) return rejectSource(info.error);
    if (info.kind === 'media_meta') return rejectSource('That file only holds post details. Open it from the Library instead.');
    acceptSource(info, { name: baseName(path), path });
  } catch (e) { rejectSource(String(e)); }
}

function rejectSource(msg) {
  if (src) { toast(msg, true); show('download'); return; } // keep what is loaded
  show('download');
  showPaste(false);
  $('reject').textContent = msg;
  hide('reject', false);
}

function acceptSource(info, { name, target, path, profile }) {
  if (running) { toast('A download is running. Stop it before opening another file.', true); return; }
  closePeek();
  src = info; srcPath = path; srcName = name; profileUrl = profile || null; progress = null; run = null; editing = null;
  colls = info.kind !== 'export' ? [] : (info.collections || []).map(c => ({
    id: String(c.id), name: c.name && c.name !== String(c.id) ? c.name : knownNames[c.id] || '', custom: '',
    count: c.count || 0, platform: c.platform || '', on: true, urls: c.urls,
  }));
  rememberNames();
  $('f-retry').checked = false;
  $('btn-change').textContent = profileUrl || info._urls ? 'Change links' : 'Change file';
  $('coll-search').value = '';
  hide('coll-search', colls.length < 8);
  hide('btn-resolve', !hasBridge() || !colls.some(unnamed));
  hide('coll-box', !colls.length);
  hide('single-box', colls.length);
  if (!colls.length) {
    $('f-target').value = target || folderSafe(baseName(path).replace(/\.(txt|json)$/i, '')) || 'my_saves';
    $('single-note').textContent = {
      log: 'Only links that are in none of your earlier downloads are downloaded.',
      profile: 'Every video of this channel, playlist or user is downloaded here.',
    }[info.kind] || 'Keep the same folder name next time, and only new posts are downloaded.';
    const sample = profileUrl ? [profileUrl] : (info._urls || []).slice(0, 5);
    const more = (info._urls || []).length - sample.length;
    $('preview-links').innerHTML = sample.map(u => `<div>${esc(u)}</div>`).join('') + (more > 0 ? `<div>and ${nf(more)} more</div>` : '');
  }
  show('download');
  renderCollections(); draw(); drawTools(); loadProgress(); loadPreviews();
}
function resetSource() {
  if (running) return;
  closePeek();
  src = null; srcPath = null; profileUrl = null; colls = []; progress = null; run = null;
  $('paste-text').value = '';
  showPaste(false); drawTools();
  show('download');
}

/* what is new, saved and failed, from the logs */
let progressAsk = 0;
async function loadProgress() {
  if (!src || src.kind === 'profile') return;
  if (!hasBridge()) { // the page on its own: nothing is saved yet
    if (!colls.length) return;
    progress = Object.fromEntries(colls.map(c => {
      const fresh = c.urls.filter(u => !leftIn(c.id).has(u));
      return [c.id, { new: fresh.length, saved: 0, failed: 0, left_out: c.count - fresh.length, covers: [], next: fresh.slice(0, 3).map(codeOf) }];
    }));
    renderCollections(); drawStart();
    return;
  }
  const ask = ++progressAsk;
  try {
    const r = await api().source_progress({ path: srcPath, log_name: singleFolder(), all_logs: src.kind === 'log', leave_out: leaveOut() });
    if (ask !== progressAsk || !src) return;
    progress = r.ok ? r.collections : null;
  } catch (e) { progress = null; }
  renderCollections(); drawStart();
}

/* reading a file in the page (preview, or a drop without a path) */
function sniffFile(f) {
  f.text().then((raw) => {
    const at = { name: f.name, path: f.name };
    let d = null;
    try { d = JSON.parse(raw); } catch (e) { /* not JSON: a list of links */ }
    if (d && typeof d === 'object') {
      if (typeof d.schema === 'string' && d.schema.startsWith('bulkmedia.media-metadata')) return rejectSource('That file only holds post details. Open it from the Library instead.');
      if (d.collections && typeof d.collections === 'object' && !Array.isArray(d.collections)) {
        const names = d.collection_names || {}, meta = d.collection_meta || {};
        const all = [];
        const cs = Object.entries(d.collections).map(([id, urls]) => {
          const list = (Array.isArray(urls) ? urls : []).map(u => (typeof u === 'string' ? u : u && u.url)).filter(Boolean);
          all.push(...list);
          const pc = countPlats(list);
          return { id, urls: list, count: list.length, name: names[id] || (meta[id] || {}).name || '', platform: Object.keys(pc).sort((a, b) => pc[b] - pc[a])[0] || '' };
        }).sort((a, b) => b.count - a.count);
        if (!all.length) return rejectSource('Every collection in this file is empty.');
        return acceptSource({ ok: true, kind: 'export', exportedAt: d.exportedAt, actual_total: all.length, platforms: countPlats(all), collections: cs, previews: Object.keys(d.previews || {}).length, _previews: d.previews }, at);
      }
      if (Array.isArray(d.items)) {
        if (!d.items.length) return rejectSource('This log is empty.');
        return acceptSource({ ok: true, kind: 'log', totalLinks: d.items.length, platforms: countPlats(d.items.map(i => i.url)) }, at);
      }
      return rejectSource('This file is neither from the collector nor a log from BulkMedia.');
    }
    const urls = raw.split(/\r?\n/).map(s => s.trim()).filter(s => /^https?:\/\//i.test(s));
    if (!urls.length) return rejectSource('No links found in this file.');
    return acceptSource({ ok: true, kind: 'urllist', totalLinks: urls.length, platforms: countPlats(urls), _urls: urls }, at);
  });
}
function platGuess(u) {
  const s = String(u || '').toLowerCase();
  if (s.includes('instagram.com')) return 'instagram';
  if (s.includes('youtube.com') || s.includes('youtu.be')) return 'youtube';
  return s.includes('tiktok.com') ? 'tiktok' : 'generic';
}
function countPlats(urls) { const c = {}; (urls || []).forEach(u => { const p = platGuess(u); c[p] = (c[p] || 0) + 1; }); return c; }
function relTime(iso) {
  const d = new Date(iso); if (isNaN(d)) return '';
  const days = Math.round((Date.now() - d) / 86400000);
  return days <= 0 ? 'today' : days === 1 ? 'yesterday' : days < 30 ? `${days} days ago` : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

/* ═════════════ collections ═════════════ */
// id -> name, remembered so the Library can show names too
const knownNames = stored('bm.names', {});
const unnamed = (c) => !c.name && !c.custom && /^\d+$/.test(c.id);
const collName = (c) => c.custom || c.name || c.id;
const collLabel = (id) => { const c = colls.find(x => x.id === id); return c ? collName(c) : knownNames[id] || id || ''; };
function rememberNames() {
  colls.forEach(c => { if (c.custom || c.name) knownNames[c.id] = collName(c); });
  store('bm.names', knownNames);
}
const stateOf = (c) => (progress && progress[c.id]) || null;
let editing = null; // collection being renamed

function renderCollections() {
  if (!colls.length || editing) return;
  const q = $('coll-search').value.trim().toLowerCase();
  const rows = colls.filter(c => !q || collName(c).toLowerCase().includes(q) || c.id.includes(q));
  const pics = new Map(colls.map(c => [c, rowPics(c)]));
  const bare = ![...pics.values()].some(list => list.length);
  $('coll-list').classList.toggle('bare', bare);
  $('coll-list').innerHTML = rows.map(c => {
    const p = stateOf(c);
    const facts = [c.platform && c.platform !== 'instagram' ? cap(c.platform) : '',
      p ? (p.saved ? `${nf(p.saved)} already saved` : 'Nothing saved yet') : plural(c.count, 'post'), p && p.failed ? `${nf(p.failed)} failed` : '', p && p.left_out ? `${nf(p.left_out)} left out` : ''];
    const n = p ? p.new : c.count;
    const covers = bare ? '' : `<span class="covers">${[0, 1, 2].map(k => pics.get(c)[k] || '<span></span>').join('')}</span>`;
    return `<div class="row ${c.on ? '' : 'off'}" data-id="${esc(c.id)}">
      <label class="check"><input type="checkbox" ${c.on ? 'checked' : ''}><i></i>${covers}<span class="nm"><b title="${esc(collName(c))}">${esc(collName(c))}</b><small>${esc(facts.filter(Boolean).join(' · '))}</small></span></label>
      <button class="edit link">Rename</button>${src.previews ? '<button class="look link">Choose posts</button>' : ''}<span class="n ${n ? '' : 'none'}">${n ? (p ? `${nf(n)} new` : nf(n)) : p && p.left_out ? 'None chosen' : 'Up to date'}</span></div>`;
  }).join('') || `<p class="sub">No collection is called “${esc(q)}”.</p>`;
  watchCovers($('coll-list'));
}
$('coll-list').addEventListener('change', (e) => {
  const row = e.target.closest('.row'), c = row && colls.find(x => x.id === row.dataset.id);
  if (!c || e.target.type !== 'checkbox') return;
  c.on = e.target.checked; row.classList.toggle('off', !c.on); drawStart();
});
$('coll-list').addEventListener('click', (e) => {
  const row = e.target.closest('.row');
  if (e.target.closest('.edit')) startRename(row);
  else if (e.target.closest('.look') || (src.previews && e.target.closest('.covers'))) { e.preventDefault(); openPeek(colls.find(c => c.id === row.dataset.id)); }
});
function startRename(row) {
  const c = colls.find(x => x.id === row.dataset.id);
  editing = c;
  const input = Object.assign(document.createElement('input'), { className: 'field', value: collName(c), maxLength: 80 });
  input.setAttribute('aria-label', 'Collection name');
  row.querySelector('.check').replaceWith(input);
  hide(row.querySelector('.edit'), true);
  input.focus(); input.select();
  const done = (keep) => {
    if (editing !== c) return;
    editing = null;
    const v = input.value.trim();
    if (keep) c.custom = v && v !== c.id && v !== c.name ? v : '';
    rememberNames(); renderCollections();
    if (keep && colls.length === 1) loadProgress(); // its folder and log follow the name
  };
  input.addEventListener('blur', () => done(true));
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') done(true); if (e.key === 'Escape') done(false); });
}
$('coll-all').addEventListener('change', (e) => { colls.forEach(c => { c.on = e.target.checked; }); renderCollections(); drawStart(); });
$('coll-search').addEventListener('input', renderCollections);
$('btn-resolve').addEventListener('click', async () => {
  const b = $('btn-resolve'); b.disabled = true; b.textContent = 'Getting names…';
  try {
    const r = await api().resolve_collection_names({ cookies: S.cookies });
    if (r && r.ok) {
      let hit = 0;
      colls.forEach(c => { if (r.names[c.id] && !c.custom) { c.name = r.names[c.id]; hit++; } });
      rememberNames(); renderCollections(); loadProgress();
      toast(`Found the names of ${plural(hit, 'collection')}`);
      hide(b, !colls.some(unnamed));
    } else toast('Could not get the names: ' + ((r && r.error) || 'unknown error'), true);
  } catch (e) { toast(String(e), true); }
  b.disabled = false; b.textContent = 'Get collection names';
});

/* ═════════════ choosing posts by picture ═════════════
 * A collector file can carry a small picture per post. The app keeps them as
 * files, because the links only work for a few days. */
let previews = {};       // {shortcode: file, or link when the page runs on its own}
let previewsTotal = 0, previewsDone = true, previewsNote = '';
let peek = null;         // {c, posts: [{url, code, state, file}], show, last}
const RE_PREVIEW = /^https:\/\/[a-z0-9.-]+\.(cdninstagram\.com|fbcdn\.net)\//i;
const codeOf = (u) => (String(u).match(/\/(?:p|reel|reels|tv)\/([\w-]+)/) || [])[1] || '';
const picOf = (code) => (!previews[code] ? '' : hasBridge() ? cover(previews[code]) : `<img data-src="${esc(previews[code])}" alt="">`);

// posts the user unticked, remembered per collection: {id: Set of links}
const leftOut = Object.fromEntries(Object.entries(stored('bm.leftout', {})).map(([id, urls]) => [id, new Set(urls)]));
const leftIn = (id) => leftOut[id] || new Set();
const leaveOut = () => Object.fromEntries(colls.filter(c => leftIn(c.id).size).map(c => [c.id, [...leftIn(c.id)]]));
const storeLeftOut = debounce(() => store('bm.leftout', Object.fromEntries(Object.entries(leftOut).filter(([, s]) => s.size).map(([id, s]) => [id, [...s]]))), 200);

function rowPics(c) {
  const p = stateOf(c);
  return p ? [...p.covers.map(f => cover(f)), ...(p.next || []).map(picOf)].filter(Boolean).slice(0, 3) : [];
}

async function loadPreviews() {
  previews = {}; previewsTotal = src.previews || 0; previewsDone = true; previewsNote = '';
  drawPreviewNote();
  if (!hasBridge()) {
    Object.entries(src._previews || {}).forEach(([code, url]) => { if (RE_PREVIEW.test(url)) previews[code] = url; });
    renderCollections();
    return;
  }
  if (!previewsTotal) { try { await api().stop_previews(); } catch (e) { /* nothing was running */ } return; }
  const path = srcPath;
  try {
    const r = await api().load_previews({ path, log_name: singleFolder(), proxy: S.proxy || null });
    if (path !== srcPath) return;
    if (!r.ok) { previewsNote = 'Previews could not be loaded'; drawPreviewNote(); return; }
    Object.assign(previews, r.ready);
    previewsTotal = r.total;
    if (Object.keys(previews).length < r.total) previewsDone = false;
  } catch (e) { return; }
  drawPreviewNote(); renderCollections();
}
function previewEvent(ev) {
  if (ev.path !== srcPath) return;
  if (ev.type === 'previews') {
    Object.assign(previews, ev.ready);
    if (peek) Object.keys(ev.ready).forEach(code => $$(`#peek [data-code="${code}"] .ph`).forEach(ph => {
      const tile = ph.parentNode;
      ph.outerHTML = picOf(code); watchCovers(tile);
    }));
    if (colls.some(c => ((stateOf(c) || {}).next || []).some(code => ev.ready[code]))) renderCollections();
  } else {
    previewsDone = true;
    const none = !Object.keys(previews).length;
    previewsNote = ev.error || ev.blocked ? 'Some previews could not be loaded'
      : ev.expired ? `${none ? 'The previews in this file' : plural(ev.expired, 'preview')} ${!none && ev.expired === 1 ? 'has' : 'have'} expired. Scan again to get new ones.` : '';
  }
  drawPreviewNote();
}
function drawPreviewNote() {
  const text = previewsDone ? previewsNote : `Getting previews, ${nf(Object.keys(previews).length)} of ${nf(previewsTotal)}`;
  $$('[data-prev-note]').forEach(e => { e.textContent = text; });
}

async function openPeek(c) {
  if (!c) return;
  let posts;
  if (hasBridge()) {
    const r = await api().source_posts({ path: srcPath, collection: c.id, log_name: singleFolder() });
    if (!r.ok) { toast(r.error, true); return; }
    posts = r.posts.map(([url, code, state, file]) => ({ url, code, state, file }));
  } else posts = c.urls.map(url => ({ url, code: codeOf(url), state: 'new' }));
  peek = { c, posts, show: posts.some(p => p.state === 'new') ? 'new' : 'all', last: -1 };
  $('peek-name').textContent = collName(c);
  hide('coll-box', true); hide('peek-box', false);
  renderPeek();
  $('peek-rows').scrollTop = 0;
}
function closePeek() {
  if (!peek) return;
  peek = null;
  $('peek').innerHTML = '';
  hide('peek-box', true); hide('coll-box', !colls.length);
}
function renderPeek() {
  const left = leftIn(peek.c.id), tag = { saved: 'Saved', failed: 'Failed' };
  $$('[data-peek]').forEach(b => { b.classList.toggle('on', b.dataset.peek === peek.show); b.setAttribute('aria-pressed', b.dataset.peek === peek.show); });
  $('peek').innerHTML = peek.posts.map((p, k) => {
    if (peek.show === 'new' && p.state !== 'new') return '';
    const pic = (p.file && cover(p.file)) || picOf(p.code) || `<span class="ph">${ICONS.image}${esc(p.code)}</span>`;
    return p.state === 'new'
      ? `<button class="tile peek" role="checkbox" aria-checked="${!left.has(p.url)}" aria-label="${esc(p.code)}" data-k="${k}" data-code="${esc(p.code)}">${pic}<i></i></button>`
      : `<span class="tile past" data-code="${esc(p.code)}">${pic}<em>${tag[p.state]}</em></span>`;
  }).join('') || '<p class="sub">Nothing new in this collection.</p>';
  watchCovers($('peek'));
  drawPeek();
}
function drawPeek() {
  const fresh = peek.posts.filter(p => p.state === 'new'), left = leftIn(peek.c.id);
  const on = fresh.filter(p => !left.has(p.url)).length, box = $('peek-all');
  $('peek-sum').textContent = fresh.length ? `${nf(on)} of ${plural(fresh.length, 'new post')} chosen` : 'Nothing new';
  box.checked = on > 0 && on === fresh.length;
  box.indeterminate = on > 0 && on < fresh.length;
  box.disabled = !fresh.length;
}
function choosePosts(posts, on) {
  const id = peek.c.id, left = leftOut[id] || (leftOut[id] = new Set());
  posts.forEach(p => { if (p.state === 'new') { if (on) left.delete(p.url); else left.add(p.url); } });
  storeLeftOut();
  $$('#peek .peek').forEach(t => t.setAttribute('aria-checked', !left.has(peek.posts[+t.dataset.k].url)));
  const p = stateOf(peek.c), off = peek.posts.filter(x => x.state === 'new' && left.has(x.url)).length;
  if (p) { p.new = peek.posts.filter(x => x.state === 'new').length - off; p.left_out = off; }
  drawPeek(); drawStart(); progressSoon();
}
$('btn-peek-back').addEventListener('click', () => { closePeek(); renderCollections(); });
$('peek-box').addEventListener('click', (e) => {
  const b = e.target.closest('[data-peek]'), t = e.target.closest('.peek');
  if (b) { peek.show = b.dataset.peek; peek.last = -1; renderPeek(); }
  if (!t) return;
  const k = +t.dataset.k, on = t.getAttribute('aria-checked') !== 'true';
  // Shift also takes everything between this and the last one
  const from = e.shiftKey && peek.last >= 0 ? Math.min(k, peek.last) : k, to = e.shiftKey && peek.last >= 0 ? Math.max(k, peek.last) : k;
  choosePosts(peek.posts.slice(from, to + 1), on);
  peek.last = k;
});
$('peek-all').addEventListener('change', (e) => choosePosts(peek.posts, e.target.checked));

async function loadPreviewInfo() {
  if (!hasBridge()) return;
  try { const r = await api().previews_info(); $('prev-info').textContent = r.count ? `Now ${nf(r.count)}, ${mb(r.bytes)} MB.` : 'None saved now.'; } catch (e) { /* only information */ }
}
async function clearPreviews() {
  if (!hasBridge()) return;
  const r = await api().clear_previews();
  if (!r.ok) { toast(r.error, true); return; }
  previews = {}; previewsDone = true; drawPreviewNote(); renderCollections(); loadPreviewInfo();
  if (peek) renderPeek();
  toast('Previews cleared. Your downloads are still there.');
}

/* headline, totals and the Download button */
const singleFolder = () => {
  if (colls.length > 1) return null;
  if (!colls.length) return $('f-target').value.trim();
  return S.folders === 'name' ? folderSafe(collName(colls[0])) || colls[0].id : colls[0].id;
};
function drawStart() {
  if (!src) return;
  const parts = colls.length ? colls : [{ id: '', on: true, count: src.totalLinks || 0 }];
  const state = (c) => stateOf(c) || { new: c.count, saved: 0, failed: 0, left_out: 0 };
  const sum = (list, key) => list.reduce((a, c) => a + state(c)[key], 0);
  const on = parts.filter(c => c.on);
  const fresh = sum(parts, 'new'), failed = sum(on, 'failed'), profile = src.kind === 'profile';

  $('head').textContent = profile ? 'Ready to download'
    : !fresh ? (parts.some(c => state(c).left_out) ? 'No new posts chosen' : 'Everything is already saved')
      : sum(parts, 'left_out') ? `${nf(fresh)} of ${plural(fresh + sum(parts, 'left_out'), 'new post')} chosen`
        : `${plural(fresh, 'new post')}${sum(parts, 'saved') ? ' since last time' : ''}`;
  const plats = Object.entries(src.platforms || {}).filter(([, n]) => n);
  $('source-meta').textContent = [
    profile ? srcName : `From ${srcName}`,
    src.kind === 'export' ? plural(colls.length, 'collection') : src.kind === 'log' ? 'earlier log' : '',
    plats.length > 1 ? plats.map(([p, n]) => `${cap(p)} ${nf(n)}`).join(', ') : '',
    src.exportedAt ? `scanned ${relTime(src.exportedAt)}` : ''].filter(Boolean).join(' · ');
  $('coll-sum').textContent = `${nf(on.length)} of ${plural(colls.length, 'collection')} selected`;
  $('coll-all').checked = on.length === colls.length;
  $('coll-all').indeterminate = on.length > 0 && on.length < colls.length;

  hide('retry-box', !failed);
  $('retry-txt').textContent = `Also try the ${plural(failed, 'post')} that failed last time`;
  const n = sum(on, 'new') + (failed && $('f-retry').checked ? failed : 0);
  const name = $('f-target').value.trim();
  const problem = colls.length ? (on.length ? '' : 'Tick a collection on the left')
    : !name ? 'Give the folder a name first' : folderSafe(name) !== name ? 'A folder name cannot contain < > : " / \\ | ? *' : '';
  const b = $('btn-start'), note = $('start-note');
  b.disabled = !!problem || (!n && !profile);
  const verb = S.dry ? 'Check' : 'Download';
  b.textContent = problem ? verb : profile ? `${verb} everything` : n ? `${verb} ${plural(n, 'post')}` : 'Nothing new to download';
  const secs = n * (3 + opt('pace')[3]);
  note.textContent = problem || (profile ? 'Posts you already have are skipped' : n ? `Takes about ${secs < 90 ? 'a minute' : fmtDur(secs)}` : failed ? 'You can try the failed posts again' : 'Posts you already have are skipped');
  note.classList.toggle('warn', !!problem);
  const full = outAbs || S.out;
  $('target-base').textContent = baseName(full.replace(/[\\/]+$/, '')) + sepOf(full);
  $('target-base').title = full;
}
$('f-retry').addEventListener('change', drawStart);
const progressSoon = debounce(loadProgress, 300);
$('f-target').addEventListener('input', () => { drawStart(); progressSoon(); });

/* ═════════════ running ═════════════ */
let running = false, lastOpts = null;
let run = null;   // counters of the run on screen; null once the user goes back

$('btn-start').addEventListener('click', () => start(buildOpts()));
$('btn-stop').addEventListener('click', async () => {
  if (!run) return;
  run.stop = true;
  $('btn-stop').disabled = true; $('btn-stop').textContent = 'Stopping after this post';
  if (hasBridge()) { try { await api().stop_download(); } catch (e) { toast(String(e), true); } } else demoStop = true;
});
$('btn-new-run').addEventListener('click', () => { run = null; show('download'); loadProgress(); });
$('btn-to-lib').addEventListener('click', () => { libView = ''; show('library'); });
$('btn-open').addEventListener('click', () => openPath((run && run.folder) || outAbs || S.out));
['btn-log', 'btn-log2'].forEach(id => $(id).addEventListener('click', () => showLog($('log-box').classList.contains('hidden'))));
function showLog(on) {
  hide('log-box', !on); hide('sheet-box', on);
  ['btn-log', 'btn-log2'].forEach(id => { $(id).textContent = on ? 'Show posts' : 'Show log'; $(id).setAttribute('aria-pressed', on); });
  $('log').scrollTop = $('log').scrollHeight;
}

function commonOpts() {
  return {
    cookies: S.cookies || null, cookies_mode: S.mode, login_limit: +S.loginLimit,
    output_base: S.out || 'downloads', filename_template: S.tmpl || '{shortcode}',
    media_format: S.kind === 'audio' ? 'mp3' : 'mp4', thumbnail_only: S.kind === 'thumb',
    format_adv: { container: S.container, video_quality: S.vq, audio_quality: S.aq, embed_metadata: S.embedmeta, embed_thumbnail: S.embedthumb },
    collect_metadata: S.meta, coauthor_source: S.coauthor,
    dry_run: S.dry, pace: S.pace, proxy: S.proxy || null,
  };
}
function buildOpts() {
  const common = { ...commonOpts(), retry_failed: !$('retry-box').classList.contains('hidden') && $('f-retry').checked, profile_url: profileUrl };
  const planOf = (c) => { const p = stateOf(c); return p ? p.new + (common.retry_failed ? p.failed : 0) : c.count; };
  if (colls.length > 1) {
    const on = colls.filter(c => c.on), renames = {};
    colls.forEach(c => { if (c.custom || c.name) renames[c.id] = collName(c); });
    return { ...common, mode: 'multi', export_file: srcPath, collections: on.map(c => c.id), plan: Object.fromEntries(on.map(c => [c.id, planOf(c)])),
      folder_names: S.folders === 'name' ? renames : null, leave_out: leaveOut() };
  }
  const collection = singleFolder();
  const one = { ...common, collection, leave_out: colls.length ? [...leftIn(colls[0].id)] : null, plan: { [collection]: planOf(colls[0] || { id: '', count: src.totalLinks || 0 }) } };
  if (src.kind === 'log') return { ...one, mode: 'new', source_file: srcPath, url_file: srcPath };
  return { ...one, mode: 'single', url_file: srcPath || profileUrl };
}
/* download chosen posts again: {collection: [url]} */
function retryPosts(posts, carryOn) {
  const names = {};
  Object.keys(posts).forEach(id => { if (knownNames[id]) names[id] = knownNames[id]; });
  start({ ...commonOpts(), mode: 'retry', posts, collection_names: names, folder_names: S.folders === 'name' ? names : null,
    plan: Object.fromEntries(Object.entries(posts).map(([id, urls]) => [id, urls.length])) }, carryOn);
}
/* private posts the user allowed while the run was going: same run, same totals */
function retryWithLogin() {
  const posts = run.login;
  Object.entries(posts).forEach(([id, urls]) => {
    run.fail -= urls.length; run.parts[id].done -= urls.length;
    run.failed[id] = run.failed[id].filter(u => !urls.includes(u));
    $$('#sheet .bad').forEach(t => { if (urls.includes(t.dataset.url)) hide(t, true); });
  });
  run.login = {}; run.allowLater = false; run.withLogin = true;
  run.rateFrom = Date.now(); run.rated = 0; // the login pass has its own, slower speed
  log(`── ${plural(count(posts), 'private post')} again, with your login`, 'l-head');
  retryPosts(posts, true);
}

async function start(opts, carryOn) {
  if (running) { toast('A download is already running.', true); return; }
  lastOpts = opts;
  running = true;
  if (carryOn) { run.opts = opts; send(opts); return; }
  closePeek(); // its ticks are out of date after the run
  run = { opts, ok: 0, fail: 0, onDisk: 0, processed: 0, t0: 0, rated: 0, rateFrom: 0, stop: false, now: '', paused: false, failed: {}, login: {}, allowLater: false,
    parts: Object.fromEntries(Object.entries(opts.plan).map(([id, n]) => [id, { total: n, done: 0 }])),
    folder: opts.collection && outAbs ? outAbs.replace(/[\\/]$/, '') + sepOf(outAbs) + opts.collection : outAbs };
  $('log').innerHTML = ''; logCount = 0; $('sheet').innerHTML = '';
  showLog(false);
  hide('run-banner', true); hide('run-live', false); hide('run-done', true); hide('nav-live', false);
  $('btn-stop').disabled = false; $('btn-stop').textContent = 'Stop';
  $('run-prog').classList.remove('done');
  run.now = 'Starting';
  log(`Started · ${plural(Object.keys(run.parts).length, 'collection')} · speed ${opts.pace} · login ${opts.cookies ? opts.cookies_mode : 'no file'}`, 'l-head');
  show('download'); drawRun(); send(opts);
}
async function send(opts) {
  if (!hasBridge()) { demoRun(opts); return; }
  startPolling(true);
  try { const r = await api().start_download(opts); if (r && r.error) onEvent({ type: 'error', message: r.error }); }
  catch (e) { onEvent({ type: 'error', message: String(e) }); }
}

const runTotal = () => Object.values(run.parts).reduce((a, p) => a + p.total, 0);
function drawRun() {
  if (!run) return;
  const total = runTotal(), done = run.ok + run.fail + run.onDisk;
  $('run-n').textContent = nf(run.ok);
  $('run-of').textContent = total ? `of ${nf(total)} ${run.opts.dry_run ? 'checked' : 'saved'}` : run.opts.dry_run ? 'checked' : 'saved';
  const parts = Object.values(run.parts).filter(p => p.total);
  const bar = $('run-prog');
  if (bar.children.length !== parts.length) bar.innerHTML = parts.map(() => '<span><i></i></span>').join('');
  parts.forEach((p, k) => { bar.children[k].style.flexGrow = p.total; bar.children[k].firstChild.style.width = Math.min(100, p.done / p.total * 100) + '%'; });
  $('run-now').innerHTML = run.now;
  $('run-set').innerHTML = `Login <b>${run.opts.cookies ? esc(opt('mode', run.opts.cookies_mode)[1].toLowerCase()) : 'no file added'}</b>, speed <b>${esc(opt('pace', run.opts.pace)[1].toLowerCase())}</b>`;
  $('run-fail').textContent = [run.fail ? `${nf(run.fail)} not saved` : '', run.onDisk ? `${nf(run.onDisk)} were already in the folder` : ''].filter(Boolean).join(', ');
  let left = '';
  if (running && !run.paused && run.rated > 2) {
    const secs = (total - done) / (run.rated / ((Date.now() - run.rateFrom) / 1000));
    if (secs > 5) left = `About ${fmtDur(secs)} left`;
  }
  $('run-eta').textContent = left;
  drawAsk();
}
const count = (groups) => Object.values(groups).reduce((a, u) => a + u.length, 0);
/* the amber box: what is being skipped, and the button that changes it */
function drawAsk() {
  const n = count(run.login), box = $('run-ask');
  let html = '';
  if (n && run.allowLater && running) {
    html = `<div><b>${plural(n, 'private post')} will be tried again at the end</b><p>They use your login then.</p></div>`;
  } else if (n && !S.cookies) {
    html = `<div><b>${plural(n, 'private post')} skipped</b><p>They need your login, and no login file is added yet.</p></div><button class="btn" data-settings="login">Add login file</button>`;
  } else if (n && (run.opts.cookies_mode === 'never' || !run.opts.cookies)) {
    html = `<div><b>${plural(n, 'private post')} skipped</b><p>${run.opts.cookies ? 'Your login is set to Never. You can allow it for private posts only.' : 'You have added a login file since this download started.'}</p></div>
      <button class="btn" data-run="allow">${running ? 'Allow it for private posts' : 'Try them with my login'}</button>`;
  } else if (run.fail) {
    html = `<div><b>${plural(run.fail, 'post')} could not be saved</b><p>${running ? 'The rest carries on.' : 'The Library shows why.'}</p></div>${running ? '' : '<button class="btn" data-run="again">Try again</button>'}<button class="btn" data-run="show">Show them</button>`;
  }
  if (box.dataset.html !== html) { box.dataset.html = html; box.innerHTML = html; }
  hide(box, !html);
}
$('run-ask').addEventListener('click', (e) => {
  const what = (e.target.closest('[data-run]') || { dataset: {} }).dataset.run;
  if (what === 'show') { libView = '!'; if (running) refreshLibrary(); show('library'); }
  if (what === 'again') retryPosts(run.failed);
  if (what === 'allow') {
    if (S.mode === 'never') setting('mode', 'fallback');
    if (running) { run.allowLater = true; drawAsk(); } else retryPosts(run.login);
  }
});
function banner(html) { $('run-banner').innerHTML = `<span>${html}</span>`; hide('run-banner', false); }

const TILES = 120;
const WHY = { private_or_restricted: 'Private post', login_limit: 'Waits for tomorrow', deleted_or_not_found: 'Deleted', network_error: 'No connection', rate_limited: 'Slowed down', parse_error: 'Not readable', unsupported_url: 'Link not supported' };
function addTile(ev) {
  const t = document.createElement('div'), ok = ev.status !== 'failed';
  t.className = 'tile' + (ok ? '' : ' bad');
  if (!ok) t.dataset.url = ev.url || '';
  t.title = [ev.author !== '?' && ev.author, ev.media_id || ev.shortcode, ev.error_detail].filter(Boolean).join('\n');
  t.innerHTML = ok ? cover(ev.saved_path, `<span class="ph">${typeIcon(ev)}${esc(ev.author && ev.author !== '?' ? ev.author : ev.shortcode)}</span>`) + (ev.duration ? `<span class="dur">${clock(ev.duration)}</span>` : '')
    : esc(WHY[ev.error_category] || 'Could not be saved');
  const now = $('sheet').querySelector('.now');
  if (now) now.after(t); else $('sheet').prepend(t);
  watchCovers(t);
  while ($('sheet').children.length > TILES) $('sheet').lastChild.remove();
}
function nowTile(on) {
  const now = $('sheet').querySelector('.now');
  if (!on && now) now.remove();
  if (on && !now) $('sheet').insertAdjacentHTML('afterbegin', '<div class="tile now"></div>');
}

let logCount = 0;
function log(msg, cls) {
  const box = $('log'), line = document.createElement('div');
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  line.className = cls || ''; line.textContent = msg;
  box.appendChild(line);
  if (box.children.length > 2000) box.firstChild.remove();
  if (atEnd) box.scrollTop = box.scrollHeight;
  $('log-n').textContent = plural(++logCount, 'line');
}
$('btn-copylog').addEventListener('click', () => copyText($$('#log div').map(d => d.textContent).join('\n'), 'Log copied'));

const part = (ev) => (run.parts[ev.collection] = run.parts[ev.collection] || { total: 0, done: 0 });
const addTo = (groups, ev) => { if (ev.url) (groups[ev.collection] = groups[ev.collection] || []).push(ev.url); };
function onEvent(ev) {
  const t = ev.type;
  if (t === 'file_dropped') { if (!running && view !== 'library') detectFile(ev.path); return; }
  if (t && t.startsWith('tool_')) { toolEvent(ev); return; }
  if (t === 'previews' || t === 'previews_done') { previewEvent(ev); return; }
  if (!run || !running) return;
  switch (t) {
    case 'new_start':
      log(`${nf(ev.to_download)} new of ${nf(ev.source_total)}, ${nf(ev.already_known)} known from earlier`, 'l-head');
      break;
    case 'start': {
      if (!run.withLogin) part(ev).total = ev.to_process || 0;
      const skipped = (ev.total || 0) - (ev.to_process || 0);
      log(`── ${collLabel(ev.collection)} · ${plural(ev.to_process, 'post')} to do${skipped > 0 ? `, ${nf(skipped)} done earlier` : ''}`, 'l-head');
      if (!run.t0) run.t0 = run.rateFrom = Date.now();
      break;
    }
    case 'downloading':
      run.now = run.withLogin ? 'Now the private posts, slower to protect your account' : `Now in <b>${esc(collLabel(ev.collection))}</b>`;
      if (run.paused) { run.paused = false; hide('run-banner', true); }
      nowTile(true);
      break;
    case 'progress': {
      const ok = ev.status !== 'failed', id = ev.media_id || ev.shortcode;
      run.processed++; run.rated++; part(ev).done++;
      const tags = (ev.used_cookies ? ' · with login' : '') + ((ev.creators || []).length > 1 ? ` · ${ev.creators.length} creators` : '');
      if (ok) { run.ok++; log(`✓ ${id}  ${ev.author && ev.author !== '?' ? ev.author : ''}${tags}`); }
      else {
        run.fail++; addTo(run.failed, ev);
        if (ev.error_category === 'private_or_restricted' && !ev.used_cookies) addTo(run.login, ev);
        log(`✕ ${id}  ${ev.error_category || 'failed'}${tags}`, 'l-fail');
        if (ev.error_detail) log(`   ${String(ev.error_detail).slice(0, 200)}`, 'l-fail');
      }
      addTile(ev);
      break;
    }
    case 'skipped_disk':
      run.onDisk++; part(ev).done++;
      log(`· ${ev.shortcode} is already in the folder`);
      break;
    case 'collection_empty':
      part(ev).total = 0;
      break;
    case 'collection_done':
      log(`── ${collLabel(ev.collection)} finished · ${nf((ev.summary || {}).ok)} saved${(ev.summary || {}).failed ? `, ${nf(ev.summary.failed)} failed` : ''}`, 'l-head');
      break;
    case 'rate_limited':
      run.paused = true; run.now = 'Waiting';
      banner(`The site asked us to slow down. Trying again in ${fmtDur(ev.wait_seconds)}. A slower <button class="link" data-settings="speed">speed</button> helps next time.`);
      log(`Slowed down by the site (${ev.consecutive}), waiting ${ev.wait_seconds} s`, 'l-warn');
      break;
    case 'rate_limit_abort':
      run.stop = true; run.fail++; part(ev).done++;
      banner(ev.anonymous_block
        ? 'Instagram stopped answering without a login. The download stopped instead of sending the rest through your account. Wait an hour and start again, or <button class="link" data-act="uselogin">continue with my login</button>. That ties every request to your account and counts toward your daily limit.'
        : 'The site still refuses after several waits, so the download stopped. Wait an hour, then start again at a slower speed. It continues where it stopped.');
      log('Stopped: the site keeps refusing', 'l-fail');
      break;
    case 'login_limit':
      if (ev.stopped) run.stop = true;
      banner(`Today's limit of ${nf(ev.limit)} posts with your login is reached. ${ev.stopped ? 'The download continues where it stopped when you start it tomorrow.' : 'Posts that need it wait for tomorrow. The rest carries on.'} <button class="link" data-settings="login">Change the limit</button>`);
      log(`Daily login limit reached (${nf(ev.limit)} posts)`, 'l-warn');
      break;
    case 'proxy_failed':
      run.stop = true;
      banner('The proxy stopped working, so the download stopped. Your own address was not used. <button class="link" data-settings="speed">Check the proxy</button>');
      log(`Proxy failed: ${ev.detail || ''}`, 'l-fail');
      break;
    case 'cookie_fallback':
      log(`  ${ev.shortcode} needs a login (${ev.first_error_category}), tried again with it`, 'l-warn');
      break;
    case 'warning':
      log(ev.message, 'l-warn');
      break;
    case 'media_metadata':
      log(`Details saved: ${ev.path}`);
      break;
    case 'stopped':
      run.stop = true;
      break;
    case 'error':
      log(ev.message, 'l-fail');
      finish({ error: ev.message });
      return;
    case 'done':
      // With several collections each one also sends its own `done`; only the
      // final one carries per_collection.
      if (/multi|retry/.test(run.opts.mode) && !('per_collection' in ev)) return;
      finish({ stopped: !!(ev.stopped || (ev.summary && ev.summary.aborted) || run.stop) });
      return;
    default:
      return;
  }
  drawSoon();
}
const drawSoon = throttle(() => drawRun(), 80);

function finish({ stopped, error }) {
  running = false;
  if (hasBridge()) startPolling(false);
  nowTile(false);
  if (run.allowLater && count(run.login) && !stopped && !error) { retryWithLogin(); return; }
  hide('nav-live', true); hide('run-live', true); hide('run-done', false);
  const took = run.t0 ? ` in ${fmtDur((Date.now() - run.t0) / 1000)}` : '';
  if (error) { run.now = 'The download failed'; banner(esc(error)); }
  else if (stopped) run.now = 'Stopped. Start again to continue where it left off.';
  else {
    run.now = !run.processed ? 'Nothing new to download' : run.opts.dry_run ? `Test run finished${took}. Nothing was downloaded.` : `Finished${took}`;
    $('run-prog').classList.add('done');
  }
  log(error ? 'Failed' : `${stopped ? 'Stopped' : 'Finished'} · ${nf(run.ok)} saved, ${nf(run.fail)} failed, ${nf(run.onDisk)} already there`, 'l-head');
  drawRun(); refreshLibrary(); loadLoginUsage(); loadProgress();
}

/* a simulated run for the plain web page */
let demoStop = false;
function demoRun(opts) {
  demoStop = false;
  const q = [];
  Object.entries(opts.plan).forEach(([id, plan]) => {
    const n = Math.min(12, plan || 6);
    q.push({ type: 'start', collection: id, total: n, to_process: n });
    for (let i = 0; i < n; i++) {
      const code = Math.random().toString(36).slice(2, 13), url = `https://www.instagram.com/p/${code}/`;
      const fail = i % 7 === 4 && opts.mode !== 'retry';
      q.push({ type: 'downloading', collection: id, url, shortcode: code });
      q.push({ type: 'progress', collection: id, url, shortcode: code, status: fail ? 'failed' : 'ok', author: 'demo.creator', media_type: i % 3 ? 'video' : 'image', duration: i % 3 ? 12 + i : 0,
        error_category: fail ? 'private_or_restricted' : null, error_detail: fail ? 'This post is private (simulated)' : '' });
    }
  });
  q.push({ type: 'done', summary: {}, per_collection: {}, stopped: false });
  toast('This is a simulated download. The desktop app does the real ones.');
  const step = () => {
    if (!running) return;
    if (demoStop) { onEvent({ type: 'done', summary: {}, per_collection: {}, stopped: true }); return; }
    const ev = q.shift(); if (!ev) return;
    setTimeout(step, ev.type === 'downloading' ? 200 : 40);
    onEvent(ev);
  };
  setTimeout(step, 200);
}

/* ═════════════ folder, login file, proxy, tools ═════════════ */
async function updateOutAbs() {
  if (hasBridge()) {
    try { const r = await api().resolve_output_path(S.out || 'downloads'); outAbs = r.path; outBad = !r.writable; } catch (e) { outAbs = ''; }
  }
  draw();
}
async function pickPath(kind) {
  if (!hasBridge()) { appOnly(); return null; }
  try { return await api().pick_path(kind); } catch (e) { toast(String(e), true); return null; }
}
async function pickOutput() { const p = await pickPath('output'); if (p) setting('out', p); }
async function pickCookies() { const p = await pickPath('cookies'); if (p) { setting('cookies', p); drawRun(); } }
async function scanCookies() {
  if (S.cookies) return;
  try { const r = await api().scan_cookies(); if (r.default) setting('cookies', r.default); } catch (e) { /* none */ }
}
async function loadLoginUsage() {
  if (hasBridge()) { try { loginUsed = (await api().login_usage()).used; } catch (e) { /* keep the last number */ } }
  draw();
}
async function testProxy() {
  if (!S.proxy) { proxyNote = { text: 'Enter a proxy address first.' }; draw(); return; }
  if (!hasBridge()) { appOnly(); return; }
  const value = S.proxy;
  proxyNote = { text: 'Testing…', ok: true }; draw();
  let r;
  try { r = await api().test_proxy(value); } catch (e) { r = { ok: false, error: String(e) }; }
  if (S.proxy !== value) return; // edited meanwhile
  proxyNote = r.ok ? { ok: true, text: 'It works: Instagram can be reached through this proxy.' } : { text: `It does not work: ${r.error}` };
  draw();
}
async function clearCoauthors() {
  if (!hasBridge()) { appOnly(); return; }
  const r = await api().clear_coauthor_cache();
  toast(r && r.removed ? 'Co-author results forgotten' : 'There was nothing to forget');
}

const TOOL_NAMES = { ffmpeg: 'ffmpeg', deno: 'Deno', ytdlp: 'yt-dlp' };
let tools = null, toolNotes = {};
async function checkStatus() {
  if (!hasBridge()) return;
  try { tools = await api().system_status(); } catch (e) { return; }
  drawTools();
}
function drawTools() {
  const st = tools || {}, yt = st.ytdlp || {}, js = st.jsruntime || {}, noDeno = /missing/i.test(js.error || 'missing');
  const state = (name, ok, good, bad) => {
    const el = document.querySelector(`[data-tool-state="${name}"]`), note = toolNotes[name];
    el.textContent = note ? note.text : !tools ? 'Only checked in the desktop app.' : ok ? good : bad;
    el.className = note ? (note.bad ? 'warn' : 'good') : !tools ? '' : ok ? 'good' : 'warn';
  };
  state('ytdlp', yt.ok && !(yt.age_days > 45), 'Up to date enough.', yt.ok ? `${yt.age_days} days old.` : 'Missing.');
  if (yt.ok && !toolNotes.ytdlp && !(yt.age_days > 45)) document.querySelector('[data-tool-state="ytdlp"]').textContent = yt.age_days >= 0 ? `From ${yt.age_days ? plural(yt.age_days, 'day') + ' ago' : 'today'}.` : 'Installed.';
  state('ffmpeg', (st.ffmpeg || {}).ok, 'Installed.', 'Missing. Videos may have no sound.');
  state('deno', js.ok, 'Installed.', noDeno ? 'Missing.' : `Not ready, ${js.error}.`);
  state('instaloader', (st.instaloader || {}).ok, 'Installed.', 'Missing. Some photo posts may fail.');
  state('impersonate', (st.impersonate || {}).ok, 'Installed.', 'Missing. Instagram may refuse requests.');
  if (yt.ok) document.querySelector('[data-tool-name="ytdlp"]').textContent = `yt-dlp ${yt.version}`;
  if (js.ok && js.name) document.querySelector('[data-tool-name="deno"]').textContent = js.name === 'deno' ? 'Deno' : js.name;
  if (st.version) $('app-version').textContent = `BulkMedia ${st.version}`;
  const btn = (name) => document.querySelector(`[data-tool="${name}"]`);
  hide(btn('ytdlp'), !yt.can_update); hide(btn('ffmpeg'), !tools || (st.ffmpeg || {}).ok); hide(btn('deno'), !js.can_download);
  const wantsYoutube = !!(src && (src.platforms || {}).youtube); // no need to worry anyone else
  const missing = !tools ? [] : [!yt.ok && 'yt-dlp', !(st.ffmpeg || {}).ok && 'ffmpeg', wantsYoutube && !js.ok && (noDeno ? 'Deno' : 'YouTube support'), !(st.instaloader || {}).ok && 'instaloader', !(st.impersonate || {}).ok && 'curl_cffi'].filter(Boolean);
  $('health').textContent = missing.length > 1 ? `${missing.length} tools are missing` : `${missing[0]} is missing`;
  hide('health', !missing.length);
}
$$('[data-tool]').forEach(b => b.addEventListener('click', async () => {
  b.disabled = true; toolNotes[b.dataset.tool] = { text: 'Starting…' }; drawTools();
  try { await api().install_tool(b.dataset.tool); startPolling(true); }
  catch (e) { b.disabled = false; toolNotes[b.dataset.tool] = { text: String(e), bad: true }; drawTools(); }
}));
function toolEvent(ev) {
  const name = TOOL_NAMES[ev.tool];
  const note = (text, bad) => { toolNotes[ev.tool] = { text, bad }; drawTools(); };
  if (ev.type === 'tool_progress') { note(`Downloading: ${mb(ev.done)}${ev.total ? ` of ${mb(ev.total)}` : ''} MB.`); return; }
  if (ev.type === 'tool_extract') { note('Unpacking…'); return; }
  document.querySelector(`[data-tool="${ev.tool}"]`).disabled = false;
  if (!running) startPolling(false);
  if (ev.type === 'tool_error') { note(`Did not work: ${ev.message}`, true); return; }
  if (ev.tool === 'ytdlp') {
    note(ev.version ? `yt-dlp ${ev.version} is ready. It is used after a restart.` : 'Already up to date.');
    if (ev.version) hide('btn-restart', false);
    return;
  }
  delete toolNotes[ev.tool];
  toast(`${name} is installed`);
  checkStatus();
}
function copyBugInfo() {
  const st = tools || {}, ok = (t) => (t && t.ok ? 'yes' : 'no');
  copyText([`BulkMedia ${st.version || '(web page)'}`, `System: ${(navigator.userAgent.match(/\(([^)]*)\)/) || [, '?'])[1]}`,
    `yt-dlp: ${(st.ytdlp || {}).version || 'missing'}`, `ffmpeg: ${ok(st.ffmpeg)}, JavaScript runtime: ${ok(st.jsruntime)}, instaloader: ${ok(st.instaloader)}, curl_cffi: ${ok(st.impersonate)}`,
    `Settings: ${S.kind}, speed ${S.pace}, login ${S.mode}, login file ${S.cookies ? 'yes' : 'no'}, proxy ${S.proxy ? 'yes' : 'no'}`].join('\n'), 'Copied. It holds no names, links or folders.');
}

/* ═════════════ file names ═════════════ */
let TAGS = [
  { token: '{shortcode}', label: 'Post ID', group: 'Identity' }, { token: '{author}', label: 'Creator', group: 'Who' },
  { token: '{upload_date}', label: 'Post date', group: 'When' }, { token: '{date}', label: 'Download date', group: 'When' },
  { token: '{index:04d}', label: 'Number', group: 'Order' }, { token: '{title}', label: 'Title', group: 'Content' },
];
let SEPS = ['_', '-', ' ', '.', ',', '+', '=', '~', '#', '@', '&', '!', '(', ')', '[', ']'];
let PRESETS = [['{shortcode}', 'Post ID'], ['{author}_{shortcode}', 'Creator, post ID'], ['{upload_date}_{shortcode}', 'Post date, post ID']];
const SAMPLE = { shortcode: 'DYFgyOEuIRN', media_id: 'DYFgyOEuIRN', id: 'DYFgyOEuIRN', platform: 'instagram', author: 'some.creator', uploader: 'Some Creator',
  channel: 'some.creator', title: 'Sunset over Kyoto', upload_date: '20260318', date: new Date().toISOString().slice(0, 10), index: '7',
  like_count: '29624', comment_count: '81', view_count: '1200000', duration: '15', resolution: '1080x1920' };
let toks = [];
// tags, typed words, and every other character on its own
const parseTmpl = (s) => String(s || '').match(/\{[^}]+\}|[\p{L}\p{N}]+(?: [\p{L}\p{N}]+)*|[^{]/gu) || [];
const hasId = () => !S.tmpl || /\{(shortcode|media_id|id)\}/.test(S.tmpl);
const NOT_IN_NAMES = /[\\/:*?"<>|{}%\u0000-\u001f]/g;
function sampleName() {
  let out = (S.tmpl || DEFAULTS.tmpl).replace(/\{index:(\d+)d\}/g, (_, w) => SAMPLE.index.padStart(+w, '0'));
  Object.entries(SAMPLE).forEach(([k, v]) => { out = out.split(`{${k}}`).join(v); });
  return out + (hasId() ? '' : '_' + SAMPLE.shortcode) + (S.kind === 'audio' ? '.mp3' : S.kind === 'thumb' ? '.jpg' : '.' + S.container);
}
async function initTemplates() {
  if (hasBridge()) {
    try {
      const t = await api().template_tags();
      if (t.tags && t.tags.length) TAGS = t.tags;
      if (t.separators && t.separators.length) SEPS = t.separators;
      if (t.presets && Object.keys(t.presets).length) PRESETS = Object.entries(t.presets);
    } catch (e) { /* keep the built-in ones */ }
  }
  const groups = TAGS.reduce((g, t) => { (g[t.group] = g[t.group] || []).push(t); return g; }, {});
  const group = (name, buttons, cls = '') => `<div class="pal-group ${cls}"><span>${esc(name)}</span><div>${buttons.join('')}</div></div>`;
  const html = Object.entries(groups).map(([g, ts]) => group(g, ts.map(t => `<button class="pal" draggable="true" data-tok="${esc(t.token)}" title="${esc(t.hint || t.token)}">${esc(t.label)}</button>`))).join('')
    + group('Characters', SEPS.map(s => `<button class="pal char" draggable="true" data-tok="${esc(s)}">${s === ' ' ? 'space' : esc(s)}</button>`))
    + group('Ready-made', PRESETS.map(([v, l]) => `<button class="pal" data-preset="${esc(v)}">${esc(l)}</button>`), 'ready');
  $$('[data-build] .palette').forEach(p => { p.innerHTML = html; });
  renderTmpl(); draw();
}
function renderTmpl() {
  toks = parseTmpl(S.tmpl);
  const html = toks.map((t, i) => {
    const own = !t.startsWith('{');
    const label = own ? (t === ' ' ? 'space' : t) : (TAGS.find(x => x.token === t) || { label: t }).label;
    return `<span class="tok ${own ? 'own' : ''}" draggable="true" data-i="${i}">${esc(label)}<button data-x="${i}" aria-label="Remove ${esc(label)}">×</button></span>`;
  }).join('');
  $$('[data-build]').forEach(b => {
    b.querySelector('.toks').innerHTML = html;
    b.querySelector('input').placeholder = toks.length ? 'Type here' : 'Click a part below, or type';
    hide(b.querySelector('.warn'), hasId());
    b.querySelector('.bad').textContent = '';
  });
}
function setTmpl(t) { setting('tmpl', t.join('').replace(/\.{2,}/g, '.')); renderTmpl(); }
// two tags next to each other get a _ between them
const addTok = (t, at = toks.length) => {
  const n = [...toks], tag = (x) => !!x && x.startsWith('{');
  n.splice(at, 0, ...(tag(t) && tag(n[at - 1]) ? ['_'] : []), t, ...(tag(t) && tag(n[at]) ? ['_'] : []));
  setTmpl(n);
};
function openBuilder(on) {
  $('p-build').classList.toggle('open', on);
  $('btn-names').textContent = on ? 'Done' : 'Change';
  const panel = $('p-build').closest('.opts');
  if (on) panel.scrollTop += $('p-build').parentNode.getBoundingClientRect().top - panel.getBoundingClientRect().top - 12;
}

// drawn twice, in the Download panel and in Settings; both show the same pattern
$$('[data-build]').forEach((box) => {
  box.innerHTML = `<div class="tmpl"><span class="toks"></span><input type="text" spellcheck="false" autocomplete="off" aria-label="Type your own text"></div>
    <p class="note mono" data-tmpl-sample></p><p class="note warn hidden">The post ID is added at the end, so two posts never get the same name.</p><p class="note bad"></p><div class="palette"></div>`;
  const strip = box.querySelector('.tmpl'), input = box.querySelector('input');
  box.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (b && b.dataset.x) setTmpl(toks.filter((_, i) => i !== +b.dataset.x));
    else if (b && b.dataset.tok) addTok(b.dataset.tok);
    else if (b && b.dataset.preset) setTmpl([b.dataset.preset]);
    else if (e.target.closest('.tmpl')) input.focus();
  });
  input.addEventListener('focus', () => { if (box.id === 'p-build') openBuilder(true); });
  const typed = () => {
    const clean = input.value.replace(NOT_IN_NAMES, ''), refused = clean !== input.value;
    input.value = '';
    if (clean) setTmpl([...toks, clean]);
    if (refused) box.querySelector('.bad').textContent = 'File names cannot contain \\ / : * ? " < > | { } %';
  };
  input.addEventListener('input', (e) => { if (!e.isComposing) typed(); });
  input.addEventListener('compositionend', typed);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') input.blur();
    if (e.key !== 'Backspace' || !toks.length) return;
    const last = toks[toks.length - 1], rest = toks.slice(0, -1);
    setTmpl(last.startsWith('{') ? rest : [...rest, [...last].slice(0, -1).join('')]);
  });

  let drag = null; // {tok, from}: from is empty for a part that comes from the list below
  const clear = () => $$('.tok', box).forEach(t => t.classList.remove('before', 'after'));
  const after = (t, e) => { const r = t.getBoundingClientRect(); return e.clientX > r.left + r.width / 2; };
  box.addEventListener('dragstart', (e) => {
    const t = e.target.closest('.tok, .pal[data-tok]'); if (!t) return;
    drag = t.dataset.tok ? { tok: t.dataset.tok } : { tok: toks[+t.dataset.i], from: +t.dataset.i };
    t.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'copyMove'; e.dataTransfer.setData('text/plain', 'tok');
  });
  box.addEventListener('dragend', () => { clear(); $$('.dragging', box).forEach(t => t.classList.remove('dragging')); drag = null; });
  strip.addEventListener('dragover', (e) => { if (!drag) return; e.preventDefault(); e.stopPropagation(); clear(); const t = e.target.closest('.tok'); if (t) t.classList.add(after(t, e) ? 'after' : 'before'); });
  strip.addEventListener('drop', (e) => {
    if (!drag) return; e.preventDefault(); e.stopPropagation();
    const t = e.target.closest('.tok');
    let to = t ? +t.dataset.i + (after(t, e) ? 1 : 0) : toks.length;
    if (drag.from === undefined) { addTok(drag.tok, to); return; }
    const n = [...toks]; n.splice(drag.from, 1); if (drag.from < to) to--; n.splice(to, 0, drag.tok); setTmpl(n);
  });
});

/* ═════════════ library ═════════════ */
const PAGE = 60;
let items = [], filtered = [], shown = 0, picked = null;
let libView = '';       // '' everything, '!' failed, else a collection id
const hidden = new Set(stored('bm.hidden', []));
const itemKey = (i) => `${i.collection || ''}|${i.url || i.media_id || i.shortcode}`;
const isFailed = (i) => i.status === 'failed';

async function refreshLibrary() {
  if (!hasBridge()) return;
  try {
    const next = [];
    for (const f of await api().list_logs() || []) {
      const d = await api().load_log(f);
      if (d && Array.isArray(d.items)) addItems(next, d.items, f.replace(/(\.log)?\.json$/i, ''));
    }
    items = next; sortItems();
    if (view === 'library') renderLib(true);
  } catch (e) { /* keep what is shown */ }
}
function addItems(list, entries, coll) {
  entries.forEach(it => { if (it && typeof it === 'object') { if (!it.collection) it.collection = coll; list.push(it); } });
}
function sortItems() {
  // the same link in two collections is two downloads
  items = [...new Map(items.map(i => [itemKey(i), i])).values()].sort((a, b) => String(b.timestamp || '').localeCompare(String(a.timestamp || '')));
}
$('btn-load-json').addEventListener('click', () => $('file-logs').click());
$('file-logs').addEventListener('change', (e) => { readLogFiles(e.target.files); e.target.value = ''; });
async function readLogFiles(files) {
  const before = items.length;
  for (const f of [...files]) {
    try {
      const d = JSON.parse(await f.text()), list = Array.isArray(d.items) ? d.items : d.records;
      if (!Array.isArray(list)) throw new Error('no items');
      addItems(items, list, f.name.replace(/(\.media|\.log)?\.json$/i, ''));
    } catch (e) { toast(`${f.name} is not a BulkMedia log.`, true); }
  }
  sortItems(); renderLib();
  if (items.length > before) toast(`Added ${plural(items.length - before, 'post')}`);
}

$('lib-type').innerHTML = `<option value="">Everything</option>
  <optgroup label="Type"><option value="t:video">Videos</option><option value="t:image">Pictures</option><option value="t:carousel">Several slides</option><option value="t:audio">Audio</option></optgroup>
  <optgroup label="Site"><option value="p:instagram">Instagram</option><option value="p:youtube">YouTube</option><option value="p:tiktok">TikTok</option><option value="p:generic">Other sites</option></optgroup>
  <optgroup label="More"><option value="collab">Several creators</option><option value="login">Used my login</option></optgroup>`;
const typeOf = (i) => (i.format === 'mp3' ? 'audio' : /^(image_only|thumbnail)$/.test(i.media_type) ? 'image' : i.media_type);

function renderLib(keepPlace) {
  const any = items.length > 0, fails = libView === '!';
  hide('lib-empty', any); hide('lib-grid', !any || fails); hide('lib-fail', !any || !fails);
  if (!any) { closeInfo(); $('lib-nav').innerHTML = '<button class="on">Everything</button>'; return; }
  const groups = {};
  items.forEach(i => { if (!isFailed(i)) groups[i.collection] = (groups[i.collection] || 0) + 1; });
  if (libView && !fails && !groups[libView]) libView = '';
  const bad = items.filter(i => isFailed(i) && !hidden.has(itemKey(i))).length;
  const btn = (id, label, n, cls = '') => `<button data-lib="${esc(id)}" class="${cls} ${libView === id ? 'on' : ''}"><b title="${esc(label)}">${esc(label)}</b><span>${nf(n)}</span></button>`;
  $('lib-nav').innerHTML = btn('', 'Everything', Object.values(groups).reduce((a, n) => a + n, 0)) + (bad || fails ? btn('!', 'Failed', bad, bad ? 'warn' : '') : '')
    + '<h3>Collections</h3>' + Object.entries(groups).map(([id, n]) => [id, collLabel(id) || 'No collection', n]).sort((a, b) => a[1].localeCompare(b[1])).map(g => btn(...g)).join('');
  if (fails) { closeInfo(); renderFails(); } else applyFilter(keepPlace);
}
$('lib-nav').addEventListener('click', (e) => { const b = e.target.closest('[data-lib]'); if (b) { libView = b.dataset.lib; closeInfo(); renderLib(); } });
['lib-sort', 'lib-type'].forEach(id => $(id).addEventListener('change', () => applyFilter()));
$('q').addEventListener('input', debounce(() => applyFilter(), 120));
const haystack = (i) => [i.shortcode, i.media_id, i.author, i.username, i.title, (i.creators || []).map(c => `${c.username} ${c.full_name || ''}`).join(' '),
  i.caption, collLabel(i.collection), (i.hashtags || []).join(' '), (i.location || {}).name].join(' ').toLowerCase();

function applyFilter(keepPlace) {
  const words = $('q').value.trim().toLowerCase().split(/\s+/).filter(Boolean), type = $('lib-type').value, sort = $('lib-sort').value;
  const inView = items.filter(i => !isFailed(i) && (!libView || i.collection === libView));
  filtered = inView.filter(i => {
    if (type.startsWith('t:') && typeOf(i) !== type.slice(2)) return false;
    if (type.startsWith('p:') && (i.platform || platGuess(i.url)) !== type.slice(2)) return false;
    if (type === 'collab' && (i.creators || []).length < 2) return false;
    if (type === 'login' && !i.used_cookies) return false;
    if (!words.length) return true;
    const hay = haystack(i);
    return words.every(w => hay.includes(w));
  });
  if (sort === 'old') filtered.reverse();
  if (sort === 'posted') filtered.sort((a, b) => String(b.upload_date || '').localeCompare(String(a.upload_date || '')));
  if (sort === 'likes') filtered.sort((a, b) => (b.like_count || 0) - (a.like_count || 0));
  $('lib-count').textContent = filtered.length === inView.length ? plural(inView.length, 'post') : filtered.length ? `${nf(filtered.length)} of ${plural(inView.length, 'post')}` : 'Nothing matches. Try fewer words or another filter.';
  const want = keepPlace ? Math.max(shown, PAGE) : PAGE;
  $('grid').innerHTML = ''; shown = 0;
  if (!keepPlace) $('lib-grid').scrollTop = 0;
  while (shown < Math.min(want, filtered.length)) moreTiles();
  if (picked) { const at = filtered.findIndex(i => itemKey(i) === itemKey(picked)); if (at < 0) closeInfo(); else mark(at); }
}
function moreTiles() {
  if (shown >= filtered.length) return;
  const box = document.createElement('template');
  box.innerHTML = filtered.slice(shown, shown + PAGE).map((i, k) => {
    const who = i.username || i.author || ((i.creators || [])[0] || {}).username || i.media_id || i.shortcode || '';
    const label = i.status === 'dry_run' ? 'Test run' : who;
    return `<button class="tile" data-i="${shown + k}" title="${esc(who)}" aria-label="${esc(who)}">${cover(i.saved_path, `<span class="ph">${typeIcon(i)}${esc(label)}</span>`)}${i.duration ? `<span class="dur">${clock(i.duration)}</span>` : ''}</button>`;
  }).join('');
  shown += Math.min(PAGE, filtered.length - shown);
  watchCovers(box.content);
  $('grid').append(box.content);
}
new IntersectionObserver((e) => { if (e[0].isIntersecting && view === 'library') moreTiles(); }, { root: $('lib-grid'), rootMargin: '600px' }).observe($('grid-more'));
$('lib-grid').addEventListener('scroll', throttle(() => { const g = $('lib-grid'); if (g.scrollHeight - g.scrollTop - g.clientHeight < 800) moreTiles(); }, 100));
$('grid').addEventListener('click', (e) => { const t = e.target.closest('.tile'); if (t) openInfo(+t.dataset.i); });
$('grid').addEventListener('keydown', (e) => {
  const t = e.target.closest('.tile'); if (!t) return;
  const cols = getComputedStyle($('grid')).gridTemplateColumns.split(' ').length;
  const by = { ArrowRight: 1, j: 1, ArrowLeft: -1, k: -1, ArrowDown: cols, ArrowUp: -cols }[e.key];
  if (!by) return;
  e.preventDefault();
  const at = +t.dataset.i + by;
  while (at >= shown && shown < filtered.length) moreTiles();
  const next = $('grid').children[at];
  if (next) { next.focus(); if (picked) openInfo(at); }
});

/* details on the right */
const mark = (at) => $$('#grid .sel').concat($('grid').children[at] || []).forEach(t => t.classList.toggle('sel', +t.dataset.i === at));
const niceDate = (ymd) => { const s = String(ymd || ''); return s.length === 8 ? new Date(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6)).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' }) : ''; };
function openInfo(at) {
  const i = filtered[at]; if (!i) return;
  picked = i; mark(at);
  const path = i.saved_path || '', url = esc(fileUrl(path)), m = $('p-media');
  const names = (i.creators || []).map(c => c.username || c.id).filter(Boolean);
  if (!url) m.innerHTML = `<span>${i.status === 'dry_run' ? 'Test run: nothing was downloaded' : 'No file known'}</span>`;
  else if (RE_IMAGE.test(path)) m.innerHTML = `<img src="${url}" alt="">`;
  else if (RE_AUDIO.test(path)) m.innerHTML = `<audio controls preload="metadata" src="${url}"></audio>`;
  else m.innerHTML = `<video controls preload="metadata" src="${url}"></video>`;
  const media = m.querySelector('img,video,audio');
  if (media) media.addEventListener('error', () => { m.innerHTML = '<span>This file cannot be shown here. It may have been moved or deleted.</span>'; }, { once: true });
  $('p-who').textContent = names.join(', ') || i.username || i.author || i.title || i.media_id || i.shortcode || '';
  $('p-caption').textContent = i.caption || i.title || '';
  $('p-meta').innerHTML = [
    ['Collection', collLabel(i.collection)], ['Posted', niceDate(i.upload_date)],
    ['Saved', i.timestamp && !isNaN(new Date(i.timestamp)) ? new Date(i.timestamp).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' }) : ''],
    ['Likes', i.like_count != null ? nf(i.like_count) : ''], ['Views', i.view_count != null ? nf(i.view_count) : ''],
    ['Size', i.resolution || ''], ['Place', (i.location || {}).name], ['Site', cap(i.platform || platGuess(i.url))],
    ['Used my login', i.used_cookies ? 'Yes' : 'No'],
    ['Co-authors', i.coauthor_check === 'unavailable' ? 'Could not be checked' : ''], ['File', baseName(path)],
  ].filter(([, v]) => v).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  hide('p-open-file', !path); hide('p-open-url', !i.url); hide('p-copy', !i.url);
  hide('info', false);
}
function stopPreview() { $$('#p-media video, #p-media audio').forEach(v => v.pause()); }
function closeInfo() { stopPreview(); $('p-media').innerHTML = ''; picked = null; mark(-1); hide('info', true); }
$('p-close').addEventListener('click', closeInfo);
$('p-open-file').addEventListener('click', () => openPath(picked.saved_path));
$('p-open-url').addEventListener('click', () => openLink(picked.url));
$('p-copy').addEventListener('click', () => copyText(picked.url, 'Link copied'));

/* failed posts, grouped by what can be done about them */
const REASONS = [
  ['login', 'Private or age-restricted', ['private_or_restricted', 'login_limit']],
  ['network', 'Connection problem', ['network_error', 'rate_limited', 'parse_error']],
  ['gone', 'Deleted or not found', ['deleted_or_not_found']],
  ['other', 'Something else', []],
];
const reasonOf = (i) => (REASONS.find(r => r[2].includes(i.error_category)) || REASONS[3])[0];
function renderFails() {
  const all = items.filter(isFailed), list = all.filter(i => !hidden.has(itemKey(i))), limit = +S.loginLimit;
  $('fail-head').textContent = list.length ? `${plural(list.length, 'post')} could not be saved` : 'No failed posts';
  $('fail-sub').innerHTML = (list.length ? 'Grouped by what you can do about them.' : 'Everything else was saved.') + (all.length > list.length ? ` <button class="link" data-fix="unhide">Show ${nf(all.length - list.length)} hidden</button>` : '');
  const how = {
    login: !S.cookies ? ['These need your login, and no login file is added yet.', 'Add login file', 'cookies']
      : S.mode === 'never' ? ['Your login is set to Never, so these were skipped.', 'Allow my login and try again', 'allow']
        : limit && loginUsed >= limit ? [`These need your login. Today's limit of ${nf(limit)} posts is reached.`, 'Change the limit', 'limit']
          : ['These need your login. Your account can only open posts of people you follow.', 'Try again with my login', 'again'],
    network: ['The site did not answer, or asked to slow down.', 'Try again', 'again'],
    gone: ['The creator probably removed these.', 'Hide them', 'hide'],
    other: ['Updating yt-dlp in Settings sometimes helps.', 'Try again', 'again'],
  };
  const open = new Set($$('#fails details[open]').map(d => d.closest('.fail').dataset.why));
  $('fails').innerHTML = REASONS.map(([id, name]) => {
    const of = list.filter(i => reasonOf(i) === id);
    if (!of.length) return '';
    const [why, label, fix] = how[id];
    return `<div class="fail" data-why="${id}"><div><strong>${nf(of.length)}</strong><span><b>${name}</b><p class="note">${why}</p></span><button class="btn" data-fix="${fix}">${label}</button></div>
      <details ${open.has(id) ? 'open' : ''}><summary>Show posts</summary><ul>${of.slice(0, 200).map(i => `<li><span title="${esc(i.error_detail || '')}">${esc(i.username || i.author || i.media_id || i.shortcode)} · ${esc(collLabel(i.collection))} · ${esc(i.error_detail || i.error_category || '')}</span><button class="link" data-url="${esc(i.url)}">Open post</button></li>`).join('')}
      ${of.length > 200 ? `<li><span>and ${nf(of.length - 200)} more</span></li>` : ''}</ul><button class="link" data-fix="copy">Copy all links</button></details></div>`;
  }).join('');
}
$('lib-fail').addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.url) { openLink(b.dataset.url); return; }
  const fix = b.dataset.fix; if (!fix) return;
  if (fix === 'unhide') { hidden.clear(); store('bm.hidden', []); renderLib(); return; }
  if (fix === 'cookies' || fix === 'limit') { show('settings', 'login'); return; }
  const id = b.closest('.fail').dataset.why;
  const of = items.filter(i => isFailed(i) && !hidden.has(itemKey(i)) && reasonOf(i) === id);
  if (fix === 'copy') { copyText(of.map(i => i.url).filter(Boolean).join('\n'), 'Links copied'); return; }
  if (fix === 'hide') { of.forEach(i => hidden.add(itemKey(i))); store('bm.hidden', [...hidden]); renderLib(); return; }
  if (running) { toast('Wait until the current download is done.', true); return; }
  if (fix === 'allow') setting('mode', 'fallback');
  const posts = {};
  of.forEach(i => addTo(posts, i));
  retryPosts(posts);
});

/* ═════════════ boot ═════════════ */
showPaste(false); show('download'); drawTools(); draw(); initTemplates();
