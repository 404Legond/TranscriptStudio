// Transcript Studio UI. All transcript/user text is set via textContent or text nodes only.
'use strict';
(() => {
const $ = id => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
let src = 'youtube', cur = null, status = {}, marks = [], mi = -1;

const SRC = {youtube: 'YouTube', ramsey: 'Ramsey', collegeboard: 'AP Classroom'};
const METH = {captions: 'Captions', auto_captions: 'Auto-captions', whisper: 'Whisper'};
const srcLabel = x => SRC[x.source_kind] || 'unknown';
const chipLabel = x => srcLabel(x) + ' · ' + methLabel(x);
const methLabel = x => (METH[x.method_kind] || 'unknown') + (x.method_kind === 'whisper' && typeof x.engine === 'string' && x.engine ? ' (' + x.engine + ')' : '');
const HINT = {youtube: "Uses the video's captions when available. Otherwise the audio is transcribed on this computer.",
              ramsey: 'Sign in to your Ramsey account in the window that opens',
              collegeboard: 'Uses the video\'s captions when available. Otherwise sign in to your College Board account in the window that opens'};

function fmt(sec) { sec = Math.floor(sec || 0); const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0'); }
// Single choke point for every /api call; add auth headers (e.g. X-TS-Token) here only.
const TS_TOKEN = (document.querySelector('meta[name="ts-token"]') || {}).content || '';
function apiHeaders(json) { const h = {'X-TS-Token': TS_TOKEN}; if (json) h['Content-Type'] = 'application/json'; return h; }
async function api(path, body) {
  const r = await fetch(path, body ? {method: 'POST', headers: apiHeaders(true), body: JSON.stringify(body)} : {headers: apiHeaders(false)});
  const j = await r.json(); if (!r.ok) throw new Error(j.error || r.statusText); return j; }
function toast(m) { const t = $('toast'); t.textContent = m; t.classList.add('on'); clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.remove('on'), 2600); }
function err(m, warn) { const e = $('err'); e.className = 'alert ' + (warn ? 'w' : 'e') + (m ? '' : ' hidden'); e.textContent = m || ''; }
function busy(on, msg) { $('prog').classList.toggle('hidden', !on); $('goBtn').disabled = on || !$('url').value.trim(); $('url').disabled = on; if (msg) $('pmsg').textContent = msg; }

function isYT(u) { return /^(https?:\/\/)?((www|m|music)\.)?(youtube\.com\/(watch\?|shorts\/|live\/|embed\/)|youtu\.be\/)\S+$/i.test(u) || /^[A-Za-z0-9_-]{11}$/.test(u); }
// Keep in sync with core.RAMSEY_HOSTS.
const RAMSEY_HOSTS = ['ramseysolutions.com', 'ramseyplus.com', 'financialpeace.com', 'ramseyclassroom.com'];
function isRamsey(u) { try { const x = new URL(u); const h = x.hostname.toLowerCase();
  return (x.protocol === 'https:' || x.protocol === 'http:') && !x.username && !x.password && RAMSEY_HOSTS.some(d => h === d || h.endsWith('.' + d)); } catch { return false; } }
// Keep in sync with core.COLLEGEBOARD_HOSTS.
const COLLEGEBOARD_HOSTS = ['apclassroom.collegeboard.org'];
function isCollegeBoard(u) { try { const x = new URL(u); const h = x.hostname.toLowerCase();
  return (x.protocol === 'https:' || x.protocol === 'http:') && !x.username && !x.password && COLLEGEBOARD_HOSTS.some(d => h === d || h.endsWith('.' + d)); } catch { return false; } }
function linkOk() { const u = $('url').value.trim(); return src === 'youtube' ? isYT(u) : src === 'ramsey' ? isRamsey(u) : isCollegeBoard(u); }
const BAD_LINK = {youtube: "That doesn't look like a YouTube link.", ramsey: "That doesn't look like a Ramsey lesson link. Paste the address from Ramsey Classroom, e.g. https://www.ramseyclassroom.com/#/enrollment/…", collegeboard: "That doesn't look like an AP Classroom link. Paste the address from AP Classroom, e.g. https://apclassroom.collegeboard.org/30/home?apd=…&unit=2"};
let linkErrShown = false;
// The button stays clickable whenever there is text; an unrecognized link gets an inline error instead of a dead button.
function valid() { const u = $('url').value.trim(); $('goBtn').disabled = !u || !$('prog').classList.contains('hidden');
  if (u && !linkOk()) { err(BAD_LINK[src]); linkErrShown = true; } else if (linkErrShown) { err(''); linkErrShown = false; } }
const PLACE = {youtube: 'https://www.youtube.com/watch?v=…', ramsey: 'https://www.ramseyclassroom.com/#/enrollment/…', collegeboard: 'https://apclassroom.collegeboard.org/30/home?apd=…&unit=2'};
const GO_LABEL = {youtube: 'Get transcript', ramsey: 'Open lesson', collegeboard: 'Get transcript'};
function pick(s) { src = s;
  if (ramseyStop) { if (s === 'ramsey') err(ramseyStop, true); else if ($('err').textContent === ramseyStop) err(''); }
  if (cbStop) { if (s === 'collegeboard') err(cbStop, true); else if ($('err').textContent === cbStop) err(''); }
  $('sYT').classList.toggle('on', s === 'youtube'); $('sRA').classList.toggle('on', s === 'ramsey'); $('sCB').classList.toggle('on', s === 'collegeboard');
  $('url').placeholder = PLACE[s];
  $('hint').textContent = HINT[s]; $('goBtn').textContent = GO_LABEL[s] || 'Get transcript';
  $('oaiWrap').classList.toggle('hidden', status.openai !== true || s !== 'youtube'); if (status.openai !== true) $('oai').checked = false; valid(); }

async function go() {
  if ($('goBtn').disabled) return; const u = $('url').value.trim();
  if (!linkOk()) { linkErrShown = true; return err(BAD_LINK[src]); } err(''); linkErrShown = false;
  if (src === 'ramsey') {
    if (!window.pywebview) return err('Ramsey sign-in needs the desktop app.');
    const r = await window.pywebview.api.open_ramsey(u); if (r.error) return err(r.error);
    return busy(true, 'Waiting for you to play the lesson in the Ramsey window…'); }
  if (src === 'collegeboard') {
    busy(true, 'Looking for captions…');
    try {
      const j = await api('/api/collegeboard', {url: u});
      if (j.id) return trackJob(j.id);
      if (j.need_signin) return openCbWindow(u);
    } catch (e) { busy(false); return err(e.message); }
    return openCbWindow(u); }
  busy(true, 'Looking for captions…');
  try { const j = await api('/api/youtube', {url: u, engine: $('oai').checked ? 'openai' : 'local'}); trackJob(j.id); }
  catch (e) { busy(false); err(e.message); } }

// Called from main.py via evaluate_js.
window.trackJob = async id => { busy(true);
  for (;;) { let j; try { j = await api('/api/job/' + encodeURIComponent(id)); } catch (e) { busy(false); return err(e.message); }
    $('pmsg').textContent = j.msg || ''; $('pbar').classList.toggle('ind', j.pct == null);
    $('pbar').firstElementChild.style.width = (j.pct || 0) + '%'; $('ppct').textContent = j.pct == null ? '' : Math.round(j.pct) + '%';
    if (j.state === 'done') {
      if (src === 'ramsey' && window.pywebview) {
        try { await window.pywebview.api.close_ramsey(); } catch (_) { /* window may already be closed */ }
      }
      busy(false); $('url').value = ''; valid(); await loadHist(); return openT(j.result);
    }
    if (j.state === 'error') {
      if (src === 'collegeboard' && /transcribe the audio|open it in the app|no apd=/i.test(String(j.error||''))) {
        err(j.error, true); return openCbWindow($('url').value.trim()); }
      busy(false); return err(j.error); }
    await new Promise(r => setTimeout(r, 500)); } };
// Called from main.py via evaluate_js with a decide() reason; message text is fixed, shown via textContent.
let ramseyStop = null;   // stop notice belongs to the Ramsey tab only
let cbStop = null;
window.showRamseyStop = reason => { busy(false); if (cur) home(); pick('ramsey');
  ramseyStop = window.ramseyStopMessage(reason); err(ramseyStop, true); };
window.showDrm = () => window.showRamseyStop('drm');   // legacy hook used by main.py today
window.showCollegeBoardStop = reason => { busy(false); if (cur) home(); pick('collegeboard');
  cbStop = window.collegeBoardStopMessage(reason); err(cbStop, true); };
async function openCbWindow(u) {
  if (!window.pywebview) { busy(false); return err("To transcribe this video's audio, use the desktop app and sign in to College Board."); }
  const r = await window.pywebview.api.open_collegeboard(u); if (r.error) { busy(false); return err(r.error); }
  return busy(true, 'Waiting for you to play the video in the AP Classroom window…'); }

async function loadHist() {
  const box = $('hist'); let h = [];
  try { h = await api('/api/history'); } catch (e) { /* leave empty */ }
  box.replaceChildren();
  if (!h.length) { box.append(el('div', 'hempty', 'Transcripts you make are saved here.')); return; }
  for (const x of h) {
    const b = el('button', 'hi' + (cur && cur.id === x.id ? ' on' : '')); b.type = 'button'; b.setAttribute('role', 'listitem');
    b.append(el('b', null, x.title || 'Untitled'),
      el('small', null, [chipLabel(x),
        new Date(x.created * 1000).toLocaleDateString(), (x.words || 0).toLocaleString() + ' words'].join(' · ')));
    b.addEventListener('click', () => openT(x.id)); box.append(b); } }

async function openT(id) {
  try { cur = await api('/api/transcript/' + encodeURIComponent(id)); } catch (e) { return toast(e.message); }
  $('vHome').classList.add('hidden'); $('vT').classList.remove('hidden'); $('tTitle').textContent = cur.title;
  const w = cur.segments.reduce((a, s) => a + s.text.split(/\s+/).filter(Boolean).length, 0), d = cur.segments.length ? cur.segments.at(-1).end : 0;
  const m = $('tMeta'); m.replaceChildren(el('span', 'pill', chipLabel(cur)), el('span', null, w.toLocaleString() + ' words · ' + fmt(d)));
  if (cur.language) m.append(el('span', 'pill', cur.language));
  if (/^https:\/\//.test(cur.url)) { const a = el('span', 'urlpill', cur.url.replace(/^https:\/\//, '')); a.title = cur.url; m.append(a); }
  if (cur.note) m.append(el('span', null, cur.note));
  $('q').value = ''; render(); loadHist(); }

function paras() {
  if ($('stamps').checked) return cur.segments.map(s => ({t: s.start, x: s.text}));
  const o = []; let c = [], t0 = 0;
  for (const s of cur.segments) { if (!c.length) t0 = s.start; c.push(s.text); const L = c.join(' ').length;
    if (L > 600 || (/[.?!]$/.test(s.text) && L > 350)) { o.push({t: t0, x: c.join(' ')}); c = []; } }
  if (c.length) o.push({t: t0, x: c.join(' ')}); return o; }

function render() {
  const q = $('q').value.trim(), st = $('stamps').checked, box = $('tText'); box.replaceChildren(); marks = []; mi = -1;
  const ql = q.toLowerCase();
  for (const p of paras()) {
    const para = el('p'); if (st) para.append(el('span', 't', fmt(p.t)));
    if (!q) { para.append(document.createTextNode(p.x)); box.append(para); continue; }
    const low = p.x.toLowerCase(); let i = 0, k;
    while ((k = low.indexOf(ql, i)) !== -1) { para.append(document.createTextNode(p.x.slice(i, k)));
      const mk = el('mark', null, p.x.slice(k, k + q.length)); marks.push(mk); para.append(mk); i = k + q.length; }
    para.append(document.createTextNode(p.x.slice(i))); box.append(para); }
  if (!cur.segments.length) box.append(el('p', 'empty', 'This transcript has no text.'));
  $('prevBtn').disabled = $('nextBtn').disabled = marks.length === 0;
  if (marks.length) step(1, true); else $('cnt').textContent = q ? 'No matches' : ''; }

function step(dir, first) {
  if (!marks.length) return; if (mi >= 0) marks[mi].classList.remove('cur');
  mi = first ? 0 : (mi + dir + marks.length) % marks.length; const m = marks[mi]; m.classList.add('cur');
  m.scrollIntoView({block: 'center', behavior: first ? 'auto' : 'smooth'});
  $('cnt').textContent = (mi + 1) + ' of ' + marks.length; }

function plain() { const st = $('stamps').checked; return paras().map(p => (st ? '[' + fmt(p.t) + '] ' : '') + p.x).join('\n\n'); }
async function copyAll() { try { await navigator.clipboard.writeText(plain()); toast('Transcript copied'); } catch { toast('Copy failed'); } }
function closeMenu() { $('ddS').classList.remove('open'); }
async function save(f) { closeMenu(); const st = $('stamps').checked;
  try { const r = window.pywebview ? await window.pywebview.api.save_dialog(cur.id, f, st) : await api('/api/export', {id: cur.id, fmt: f, stamps: st});
    if (r) { toast('Saved: ' + r.path); if (window.pywebview) window.pywebview.api.reveal(r.path); } } catch (e) { toast(e.message); } }
async function share() { closeMenu();
  try { const r = await api('/api/export', {id: cur.id, fmt: 'pdf', stamps: $('stamps').checked});
    if (window.pywebview) { await window.pywebview.api.share_email(r.path, cur.title); toast('PDF ready. Drag it from the folder into your email.'); }
    else toast('Saved: ' + r.path); } catch (e) { toast(e.message); } }
async function del() { closeMenu(); if (!confirm('Delete this transcript?')) return;
  try { await api('/api/delete', {id: cur.id}); } catch (e) { return toast(e.message); } home(); }
function home() { cur = null; $('vT').classList.add('hidden'); $('vHome').classList.remove('hidden'); err(''); ramseyStop = null; cbStop = null; loadHist(); }

$('newBtn').addEventListener('click', home);
$('sYT').addEventListener('click', () => pick('youtube')); $('sRA').addEventListener('click', () => pick('ramsey')); $('sCB').addEventListener('click', () => pick('collegeboard'));
$('url').addEventListener('input', valid); $('url').addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
$('goBtn').addEventListener('click', go);
$('copyBtn').addEventListener('click', copyAll);
$('saveBtn').addEventListener('click', e => { e.stopPropagation(); $('ddS').classList.toggle('open'); });
document.addEventListener('click', e => { if (!$('ddS').contains(e.target)) closeMenu(); });
document.querySelectorAll('#ddS [data-fmt]').forEach(b => b.addEventListener('click', () => save(b.dataset.fmt)));
$('shareBtn').addEventListener('click', share); $('delBtn').addEventListener('click', del);
$('q').addEventListener('input', render);
$('q').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); step(e.shiftKey ? -1 : 1); } else if (e.key === 'Escape') { $('q').value = ''; render(); } });
$('prevBtn').addEventListener('click', () => step(-1)); $('nextBtn').addEventListener('click', () => step(1));
$('stamps').addEventListener('change', render);
document.addEventListener('keydown', e => { if ((e.ctrlKey || e.metaKey) && e.key === 'f' && cur) { e.preventDefault(); $('q').focus(); $('q').select(); } });

pick('youtube');
api('/api/status').then(s => { status = s; pick(src); }).catch(() => {});
// First run (packaging lane, transcriber/deps.py): download + verify ffmpeg, deno and the speech model.
const mb = b => b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.round(b / 1e6) + ' MB';
const eta = s => s < 60 ? 'under a minute' : s < 3600 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1) + ' h';
const STEP = {model: 'Preparing speech model, one-time', ffmpeg: 'Preparing audio tools, one-time', deno: 'Preparing YouTube helper, one-time'};
const stepName = j => STEP[j.dep] || 'Preparing components, one-time';
function setupText(j) {   // size first, then time left
  let t = (typeof j.msg === 'string' && j.msg) ? j.msg : 'Setting up…';
  if (j.total_bytes) { t += ' · ' + mb(j.done_bytes || 0) + ' of ' + mb(j.total_bytes); if (j.eta_s != null) t += ' · about ' + eta(j.eta_s) + ' left'; }
  return t; }
function setupUi(on) { $('setupCancel').classList.toggle('hidden', !on); if (!on) $('pstep').textContent = ''; }
function setupFail(m) { busy(false); setupUi(false); valid(); err(m); $('setupRetry').classList.remove('hidden'); }
async function setupDeps(force) {
  $('setupRetry').classList.add('hidden');
  let d = await api('/api/deps').catch(() => null); if (!d || !d.deps) return;
  if (Object.values(d.deps).every(x => x.installed)) return;
  try { if (force || !d.job || d.job.state !== 'running') { err(''); await api('/api/deps/install', {}); } }
  catch (e) { return setupFail('Setup failed: ' + e.message); }
  busy(true, 'Setting up (one-time download)…'); setupUi(true);
  for (;;) {
    try { d = await api('/api/deps'); } catch (e) { return setupFail('Setup failed: ' + e.message); }
    const j = d.job || {};
    $('pstep').textContent = stepName(j);
    $('pmsg').textContent = setupText(j); $('pbar').classList.toggle('ind', j.pct == null);
    $('pbar').firstElementChild.style.width = (j.pct || 0) + '%'; $('ppct').textContent = j.pct == null ? '' : Math.round(j.pct) + '%';
    if (j.state === 'done') { busy(false); setupUi(false); valid(); return; }
    if (j.state === 'cancelled') return setupFail('Setup was cancelled. Transcripts need these components; finished downloads are kept.');
    if (j.state === 'error') return setupFail('Setup failed: ' + String(j.error) + ' Finished downloads are kept.');
    await new Promise(r => setTimeout(r, 500)); } }
$('setupCancel').addEventListener('click', () => { $('setupCancel').disabled = true;
  api('/api/deps/cancel', {}).catch(e => toast(e.message)).finally(() => { $('setupCancel').disabled = false; }); });
$('setupRetry').addEventListener('click', () => setupDeps(true));
window.__setupText = setupText;
if (!location.hash) setupDeps();
if (location.hash.startsWith('#job=')) window.trackJob(location.hash.slice(5));
if (location.hash.startsWith('#t=')) openT(location.hash.slice(3));
loadHist();
})();
