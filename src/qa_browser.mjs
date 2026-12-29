#!/usr/bin/env node
// src/qa_browser.mjs — M09 浏览器验收（只读浏览 Metabase 看板，采集 DOM/截图/控制台证据）。
// 无第三方依赖：Node 24 原生 fetch/WebSocket + 本机 Chrome（CDP）；凭据只从 <home>/secrets/*.json 读取。
// 用法示例：
//   node src/qa_browser.mjs --web-port 13000 --clean
//   node src/qa_browser.mjs --web-port 13001 --base-url http://127.0.0.1:13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer
// 可选参数：--home <dir> --chrome <exe> --views 1366x768,1920x1080 --roles admin,viewer,analyst --run-id <id> --fixture big --no-api --keep-profile --clean
//          --expect <json>  覆盖内置锚点（K_EXPECT/S1_ANCHORS/V1_EXPECT/FOLLOWUP_EXPECT 同名键，便于不同数据状态复用）
// 说明：默认 HOME = %LOCALAPPDATA%/ServiceOpsBI（可用 --home 或 SERVICE_OPS_HOME 覆盖）；证据中的用户目录路径统一脱敏。
// 截图（DEF-01，2026-12-28）：普通截图直接 fromSurface 截当前视口（不再用 captureBeyondViewport+clip，避免 Metabase 内部滚动 SPA 白屏/内容缺失）；
//   全看板 -full 图先临时扩高 Emulation 视口再 fromSurface 截取；每张截图（含 -full）均用 Chrome canvas 做主内容区非白像素断言，
//   非白像素占比 < 0.5% 判 FAIL 并计入 checks；结果写入 browser-qa.json 的 screenshot_analysis / screenshot_health。
import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';
import os from 'node:os';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(SCRIPT_DIR, '..');

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith('--')) continue;
    const eq = a.indexOf('=');
    if (eq > 0) { out[a.slice(2, eq)] = a.slice(eq + 1); continue; }
    const key = a.slice(2);
    const next = argv[i + 1];
    if (next === undefined || next.startsWith('--')) out[key] = true;
    else { out[key] = next; i++; }
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const HOME = path.resolve(String(args.home || process.env.SERVICE_OPS_HOME || path.join(os.homedir(), 'AppData', 'Local', 'ServiceOpsBI')));
const WEB_PORT = Number(args['web-port'] || 13000);
const BASE_URL = String(args['base-url'] || ('http://127.0.0.1:' + WEB_PORT)).replace(/\/+$/, '');
const OUT_DIR = args.out ? path.resolve(REPO_ROOT, String(args.out)) : path.join(REPO_ROOT, 'evidence', 'M09');
const CHROME = String(args.chrome || 'C:/Program Files/Google/Chrome/Application/chrome.exe');
const FIXTURE = String(args.fixture || 'big');
const VIEWS = String(args.views || '1366x768,1920x1080').split(',').map(function (s) { return s.trim(); }).filter(Boolean).map(function (s) {
  const parts = s.toLowerCase().split('x');
  const w = Number(parts[0]);
  const h = Number(parts[1]);
  return { name: w + 'x' + h, width: w, height: h };
});
if (!VIEWS.length || !VIEWS[0].width || !VIEWS[0].height) { console.error('invalid --views'); process.exit(1); }
const ROLES = String(args.roles || 'admin,viewer,analyst').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
const API_ENABLED = !args['no-api'];
const KEEP_PROFILE = !!args['keep-profile'];
const RUN_ID = String(args['run-id'] || ('M09-' + new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)));
const OUT_REL = path.relative(REPO_ROOT, OUT_DIR).replace(/\\/g, '/');

// ---------- credentials (never logged / never written to evidence) ----------
const SECRETS_DIR = path.join(HOME, 'secrets');
function readJsonFile(p) { return JSON.parse(fs.readFileSync(p, 'utf8')); }
let CREDS;
let SECRET_VALUES = [];
try {
  const adminCred = readJsonFile(path.join(SECRETS_DIR, 'metabase_admin.json'));
  const usersRaw = readJsonFile(path.join(SECRETS_DIR, 'metabase_users.json'));
  const pickUser = function (k) {
    const u = usersRaw[k] || {};
    return { email: u.email, password: u.password };
  };
  CREDS = { admin: { email: adminCred.email, password: adminCred.password }, viewer: pickUser('viewer'), analyst: pickUser('analyst') };
  SECRET_VALUES = [CREDS.admin.password, CREDS.viewer.password, CREDS.analyst.password].filter(function (x) { return !!x; });
} catch (e) {
  console.error('failed to read credentials from <home>/secrets: ' + String(e.message || e));
  process.exit(1);
}
function sanitize(input) {
  let s = typeof input === 'string' ? input : JSON.stringify(input);
  if (s == null) return '';
  const userHome = os.homedir();
  for (const p of [HOME, HOME.replace(/\\/g, '/'), HOME.replace(/\//g, '\\'), userHome, userHome.replace(/\\/g, '/'), userHome.replace(/\//g, '\\')]) {
    if (p && p.length > 3) s = s.split(p).join('<home>');
  }
  s = s.replace(/[A-Za-z]:[\\/]Users[\\/][^\s"'<>]+/g, '<USERPROFILE>');
  s = s.replace(/[\\/]?Users[\\/][^\s"'<>\\/]+/g, '<USERPROFILE>');
  for (const pw of SECRET_VALUES) { if (pw && pw.length >= 3) s = s.split(pw).join('***'); }
  return s;
}

// ---------- state / evidence ----------
const state = {
  run_id: RUN_ID,
  fixture: FIXTURE,
  base_url: BASE_URL,
  chrome_version: '',
  started_at: '',
  finished_at: '',
  viewports: VIEWS.map(function (v) { return v.name; }),
  checks: [],
  console_errors: {},
  screenshots: [],
  screenshot_analysis: [],
  screenshot_health: null,
  table_layout: [],
  layout_health: null,
  scalar_fit: [],
  card_fit: [],
  fit_health: null,
  last_used_initial: null,
  summary: { total: 0, passed: 0, failed: 0 }
};
const metrics = { screenshots: 0, console_errors: 0, exceptions: 0, log_errors: 0, http_errors: 0 };
// ---------- screenshot pixel audit（DEF-01，2026-12-28）：主内容区非白像素断言 ----------
// 标定（旧 48 张截图实测）：页面底色 #F8F8F8=248（视为白）；顶部 App Bar y=0..50、底边线 y=51 → 主内容区取 y>=52；
// 左侧 x=0 有 1px 竖边线 → 行内非白像素 >= 5 才计为内容行，否则最后内容行会误判到图底；正常截图非白占比最小 0.65%（1920 viewer admin-route），-full 为 3.2%~5.4%。
const SHOT_PIXEL = { topBarPx: 52, whiteLum: 245, darkLum: 160, rowMinInkPx: 5, minNonWhiteRatio: 0.005, fullBottomWhiteMaxPx: 260 };
// 非看板页截图（集合页、被拒/重定向页）：同样做非白断言，但单独统计；看板页截图（40 张 = 30 常规 + 10 全看板）单列统计。
const NON_DASHBOARD_SHOTS = ['collection-5', 'admin-route', 'admin-settings-route'];
const logFile = path.join(OUT_DIR, 'run.log');
if (args.clean) {
  const evidenceRoot = path.join(REPO_ROOT, 'evidence') + path.sep;
  if (OUT_DIR.indexOf(evidenceRoot) === 0) {
    try { fs.rmSync(OUT_DIR, { recursive: true, force: true }); } catch (e) {}
  } else {
    console.error('--clean 仅允许清理 evidence/ 下的输出目录: ' + OUT_DIR);
    process.exit(1);
  }
}
fs.mkdirSync(OUT_DIR, { recursive: true });
fs.mkdirSync(path.join(OUT_DIR, 'screenshots'), { recursive: true });
fs.writeFileSync(logFile, '', 'utf8');

function log(msg) {
  const line = '[' + new Date().toISOString() + '] ' + sanitize(String(msg));
  console.log(line);
  try { fs.appendFileSync(logFile, line + '\n', 'utf8'); } catch (e) {}
}
function note(msg) {
  state.notes = state.notes || [];
  state.notes.push(sanitize(String(msg)));
  saveState();
}
function saveState() {
  state.summary = { total: state.checks.length, passed: state.checks.filter(function (c) { return c.ok; }).length, failed: state.checks.filter(function (c) { return !c.ok; }).length };
  fs.mkdirSync(OUT_DIR, { recursive: true });
  fs.writeFileSync(path.join(OUT_DIR, 'browser-qa.json'), JSON.stringify(state, null, 2) + '\n', 'utf8');
}
function writeConsoleEvidence() {
  fs.writeFileSync(path.join(OUT_DIR, 'console-errors.json'), JSON.stringify({ run_id: RUN_ID, generated_at: new Date().toISOString(), metrics: metrics, entries: state.console_errors }, null, 2) + '\n', 'utf8');
}
function addCheck(c) {
  const item = {
    name: sanitize(String(c.name || '')),
    ok: !!c.ok,
    detail: sanitize(String(c.detail == null ? '' : c.detail)).slice(0, 3000),
    role: c.role || '',
    viewport: c.viewport || '',
    url: sanitize(String(c.url || '')),
    screenshot: c.screenshot || ''
  };
  state.checks.push(item);
  saveState();
  if (item.ok) log('PASS ' + item.name);
  else log('FAIL ' + item.name + ' :: ' + item.detail.slice(0, 500));
}

// ---------- capture (console / exceptions / log errors / http >= 400) ----------
let captured = null;
function beginCapture(key) { captured = { key: key, data: { console: [], exceptions: [], log_errors: [], http_errors: [] } }; }
const CSP_NOISE_RE = /Executing inline event handler violates|Content Security Policy directive/;
// 已知非应用级噪声（如实保留在 console-errors.json 原始条目中，另在 analysis.benign 计数并从 console-clean 判定中排除）：
// 1) Metabase 前端自带的 CSP inline event handler 日志（role=log，error 级；每个页面都会出现）；
// 2) 非管理员（viewer/analyst）无 setting 权限，/api/setting/version-info 返回 403 → 控制台 "Object"/Failed to load resource，属权限设计而非页面故障；
// 3) 登录页在建立会话前探测 /api/user/current 返回 401（Metabase 正常鉴权探测）→ 控制台 "Object" + Failed to load resource 401。
function analyzeCapture(d) {
  const raw = d || {};
  const consoleRaw = raw.console || [];
  const logRaw = raw.log_errors || [];
  const httpRaw = raw.http_errors || [];
  const benignHttp = httpRaw.filter(function (e) {
    if (!e) return false;
    const u = e.url || '';
    return (e.status === 403 && /\/api\/setting\/version-info/.test(u)) || (e.status === 401 && /\/api\/user\/current/.test(u));
  });
  const benignConsole = benignHttp.length ? consoleRaw.filter(function (c) { return c && /^Object$/.test(c.text || ''); }) : [];
  const benignLog = logRaw.filter(function (e) {
    const t = (e && e.text) || '';
    return CSP_NOISE_RE.test(t) || (benignHttp.length > 0 && /Failed to load resource: the server responded with a status of (401|403)/i.test(t));
  });
  const unexpConsole = consoleRaw.filter(function (c) { return benignConsole.indexOf(c) < 0; });
  const unexpLog = logRaw.filter(function (e) { return benignLog.indexOf(e) < 0; });
  const unexpHttp = httpRaw.filter(function (e) { return benignHttp.indexOf(e) < 0; });
  return {
    benign: { console: benignConsole.length, log: benignLog.length, http: benignHttp.length },
    unexpected: { console: unexpConsole.length, exceptions: (raw.exceptions || []).length, log: unexpLog.length, http: unexpHttp.length },
    benign_console_texts: benignConsole.map(function (c) { return c.text; }),
    benign_http_list: benignHttp.map(function (e) { return e.status + ' ' + e.url; })
  };
}
function endCapture() {
  if (!captured) return;
  const key = captured.key;
  const d = captured.data;
  d.analysis = analyzeCapture(d);
  state.console_errors[key] = d;
  metrics.console_errors += d.console.length;
  metrics.exceptions += d.exceptions.length;
  metrics.log_errors += d.log_errors.length;
  metrics.http_errors += d.http_errors.length;
  captured = null;
  saveState();
  writeConsoleEvidence();
}
function captureData() { return captured ? captured.data : { console: [], exceptions: [], log_errors: [], http_errors: [] }; }
function cut(s, n) { s = String(s == null ? '' : s); return s.length > n ? s.slice(0, n) + '…' : s; }
function onCdpEvent(method, params, view) {
  if (!captured) return;
  const d = captured.data;
  if (method === 'Runtime.consoleAPICalled' && (params.type === 'error' || params.type === 'assert')) {
    const text = (params.args || []).map(function (a) {
      if (a.value !== undefined) return typeof a.value === 'string' ? a.value : JSON.stringify(a.value);
      return a.description || a.type || '';
    }).join(' ');
    const t = cut(sanitize(text), 1400);
    const hit = d.console.find(function (x) { return x.type === params.type && x.text === t; });
    if (hit) hit.count = (hit.count || 1) + 1;
    else d.console.push({ type: params.type, text: t, count: 1 });
  } else if (method === 'Runtime.exceptionThrown') {
    const ed = params.exceptionDetails || {};
    const item = { text: cut(sanitize(ed.text || ''), 500), description: cut(sanitize((ed.exception && ed.exception.description) || ''), 1800), url: sanitize(ed.url || ''), line: ed.lineNumber };
    const hitE = d.exceptions.find(function (x) { return x.text === item.text && x.description === item.description; });
    if (hitE) hitE.count = (hitE.count || 1) + 1;
    else d.exceptions.push(item);
  } else if (method === 'Log.entryAdded') {
    const e = params.entry || {};
    if (e.level === 'error') {
      const t = cut(sanitize(e.text || ''), 1200);
      const hitL = d.log_errors.find(function (x) { return x.text === t; });
      if (hitL) hitL.count = (hitL.count || 1) + 1;
      else d.log_errors.push({ source: e.source || '', text: t, url: sanitize(e.url || ''), count: 1 });
    }
  } else if (method === 'Network.responseReceived') {
    const r = params.response || {};
    if (r.status >= 400) {
      const u = sanitize(r.url || '');
      const hitH = d.http_errors.find(function (x) { return x.status === r.status && x.url === u; });
      if (hitH) hitH.count = (hitH.count || 1) + 1;
      else d.http_errors.push({ status: r.status, url: u, count: 1 });
    }
  }
}

// ---------- API helpers (discovery + cross-check; read-only) ----------
let apiInfo = null;
async function httpJson(url, opts) {
  const res = await fetch(url, opts);
  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch (e) { body = { raw: text.slice(0, 400) }; }
  if (!res.ok) {
    const err = new Error('HTTP ' + res.status + ' ' + url.replace(BASE_URL, ''));
    err.status = res.status;
    err.body = body;
    throw err;
  }
  return body;
}
async function apiSession(creds) {
  return await httpJson(BASE_URL + '/api/session', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ username: creds.email, password: creds.password }) });
}
function apiHeaders(token) { return { 'x-metabase-session': token, 'content-type': 'application/json' }; }
async function discoverApi(creds) {
  const session = await apiSession(creds);
  const token = session.id;
  if (!token) throw new Error('no session token from /api/session');
  const H = { headers: apiHeaders(token) };
  let collectionId = null;
  let items = [];
  const root = await httpJson(BASE_URL + '/api/collection/root/items', H).catch(function () { return null; });
  const rootData = root && (root.data || root) || [];
  const col = (Array.isArray(rootData) ? rootData : []).find(function (x) { return x && x.name === '运营验收'; });
  if (col && col.id != null) collectionId = col.id;
  if (collectionId == null) {
    const all = await httpJson(BASE_URL + '/api/collection', H).catch(function () { return null; });
    const c = (Array.isArray(all) ? all : []).find(function (x) { return x && x.name === '运营验收'; });
    if (c && c.id != null) collectionId = c.id;
  }
  if (collectionId != null) {
    const resp = await httpJson(BASE_URL + '/api/collection/' + collectionId + '/items', H);
    items = (resp && resp.data) || [];
  }
  const findDash = function (name) {
    const it = items.find(function (x) { return x && x.name === name && (x.model === 'dashboard' || x.type === 'dashboard' || x.dashboard_count !== undefined); });
    if (it) return it.id;
    const any = items.find(function (x) { return x && x.name === name; });
    return any ? any.id : null;
  };
  const supervisorId = findDash('主管周报');
  const followupId = findDash('跟进清单');
  const dashboards = {};
  for (const pair of [['supervisor', supervisorId], ['followup', followupId]]) {
    const kind = pair[0];
    const id = pair[1];
    if (id == null) continue;
    const d = await httpJson(BASE_URL + '/api/dashboard/' + id, H);
    dashboards[kind] = {
      id: d.id,
      name: d.name,
      parameters: (d.parameters || []).map(function (p) { return { id: p.id, slug: p.slug, default: p.default, type: p.type }; }),
      cards: (d.dashcards || []).map(function (dc) { return { dashcardId: dc.id, cardId: dc.card_id, name: dc.card.name, mappings: dc.parameter_mappings || [] }; })
    };
  }
  return { token: token, collectionId: collectionId, supervisorId: supervisorId, followupId: followupId, dashboards: dashboards };
}
async function queryDashcard(api, kind, dashcardId, cardId, params) {
  const d = api.dashboards[kind];
  const dc = d.cards.find(function (c) { return c.dashcardId === dashcardId; });
  const parameters = [];
  for (const m of (dc && dc.mappings) || []) {
    const p = d.parameters.find(function (x) { return x.id === m.parameter_id; });
    if (!p) continue;
    const val = params && params[p.slug] !== undefined ? params[p.slug] : p.default;
    parameters.push({ type: p.type || 'category', target: m.target, value: val, id: p.id });
  }
  const resp = await httpJson(BASE_URL + '/api/dashboard/' + d.id + '/dashcard/' + dashcardId + '/card/' + cardId + '/query', { method: 'POST', headers: apiHeaders(api.token), body: JSON.stringify({ parameters: parameters }) });
  if (resp && resp.data) {
    return {
      rows: Array.isArray(resp.data.rows) ? resp.data.rows : [],
      cols: Array.isArray(resp.data.cols) ? resp.data.cols.map(function (c) { return c.display_name || c.name || ''; }) : []
    };
  }
  if (resp && Array.isArray(resp.rows)) return { rows: resp.rows, cols: [] };
  return { rows: [], cols: [] };
}
async function fetchAllCards(api, kind, params, only) {
  const d = api.dashboards[kind];
  if (!d) throw new Error('dashboard not discovered: ' + kind);
  const picked = only && only.length ? d.cards.filter(function (c) { return only.some(function (p) { return c.name === p || c.name.indexOf(p + ' ') === 0; }); }) : d.cards;
  const entries = await Promise.all(picked.map(async function (c) {
    try {
      const q = await queryDashcard(api, kind, c.dashcardId, c.cardId, params);
      return [c.name, { rows: q.rows, cols: q.cols, dashcardId: c.dashcardId, cardId: c.cardId }];
    } catch (e) {
      return [c.name, { error: String((e && e.message) || e), dashcardId: c.dashcardId, cardId: c.cardId }];
    }
  }));
  const out = {};
  for (const e of entries) out[e[0]] = e[1];
  return out;
}
async function roleApiEvidence(creds) {
  try {
    const session = await apiSession(creds);
    const H = { headers: { 'x-metabase-session': session.id } };
    const cur = await httpJson(BASE_URL + '/api/user/current', H);
    const col = apiInfo && apiInfo.collectionId != null ? await httpJson(BASE_URL + '/api/collection/' + apiInfo.collectionId, H).catch(function (e) { return { error: String(e.message || e) }; }) : null;
    const d2 = apiInfo && apiInfo.dashboards.supervisor ? await httpJson(BASE_URL + '/api/dashboard/' + apiInfo.dashboards.supervisor.id, H).catch(function (e) { return { error: String(e.message || e) }; }) : null;
    const d3 = apiInfo && apiInfo.dashboards.followup ? await httpJson(BASE_URL + '/api/dashboard/' + apiInfo.dashboards.followup.id, H).catch(function (e) { return { error: String(e.message || e) }; }) : null;
    return {
      email: cur.email,
      group_ids: cur.group_ids,
      is_superuser: cur.is_superuser,
      is_data_analyst: cur.is_data_analyst,
      collection_can_write: col && col.can_write !== undefined ? col.can_write : null,
      dashboard_supervisor_can_write: d2 && d2.can_write !== undefined ? d2.can_write : null,
      dashboard_followup_can_write: d3 && d3.can_write !== undefined ? d3.can_write : null,
      supervisor_last_used_param_values: d2 && d2.last_used_param_values ? d2.last_used_param_values : null,
      followup_last_used_param_values: d3 && d3.last_used_param_values ? d3.last_used_param_values : null
    };
  } catch (e) {
    return { error: String((e && e.message) || e) };
  }
}
// viewer 写权限实测（lead 2026-12-28 指示）：读回 can_write + 一次必然被拒的创建尝试（POST /api/collection 根/共享集合）。
// 若意外返回 2xx（权限缺陷），立即用 admin 会话归档清理并在 detail 记录，避免污染数据。
async function viewerWriteProbe() {
  const out = { can_write: null, dashboard_supervisor_can_write: null, dashboard_followup_can_write: null, post_status: null, post_body: null, cleaned: null };
  try {
    const s = await apiSession(CREDS.viewer);
    const col = await httpJson(BASE_URL + '/api/collection/' + COLLECTION_ID, { headers: { 'x-metabase-session': s.id } });
    const d12 = await httpJson(BASE_URL + '/api/dashboard/' + SUP_ID, { headers: { 'x-metabase-session': s.id } });
    const d13 = await httpJson(BASE_URL + '/api/dashboard/' + FU_ID, { headers: { 'x-metabase-session': s.id } });
    out.can_write = col.can_write === undefined ? null : col.can_write;
    out.dashboard_supervisor_can_write = d12.can_write === undefined ? null : d12.can_write;
    out.dashboard_followup_can_write = d13.can_write === undefined ? null : d13.can_write;
    const probeName = 'qa-viewer-write-probe-' + Date.now();
    const res = await fetch(BASE_URL + '/api/collection', { method: 'POST', headers: apiHeaders(s.id), body: JSON.stringify({ name: probeName, description: 'qa browser permission probe (auto-cleanup if created)' }) });
    out.post_status = res.status;
    const txt = await res.text();
    try { out.post_body = JSON.parse(txt); } catch (e) { out.post_body = { raw: txt.slice(0, 300) }; }
    if (res.status === 200 || res.status === 201) {
      try {
        const admin = await apiSession(CREDS.admin);
        const del = await fetch(BASE_URL + '/api/collection/' + out.post_body.id, { method: 'PUT', headers: apiHeaders(admin.id), body: JSON.stringify({ archived: true }) });
        out.cleaned = out.post_body.id + ' (PUT archived HTTP ' + del.status + ')';
      } catch (e) { out.cleaned = 'cleanup-error: ' + String((e && e.message) || e); }
    }
  } catch (e) { out.error = String((e && e.message) || e); }
  return out;
}
const API_SETS = [
  ['supervisor_0601_all', 'supervisor', { week: '2026-06-01', site: '全部', team: '全部' }],
  ['supervisor_0601_south3', 'supervisor', { week: '2026-06-01', site: '华南站点', team: '实施三组' }],
  ['supervisor_0720_all', 'supervisor', { week: '2026-07-20', site: '全部', team: '全部' }],
  ['supervisor_0304', 'supervisor', { week: '2026-03-04', site: '全部', team: '全部' }],
  ['followup_0601_all', 'followup', { week: '2026-06-01', site: '全部', team: '全部' }],
  ['followup_0304', 'followup', { week: '2026-03-04', site: '全部', team: '全部' }],
  // R2：07-20 的 F1/F2 有 1473/4181 行，API 对照只取 F0（摘要）与 F7（发布记录），避免把 4000+ 行数据写入证据 JSON
  ['followup_0720_all', 'followup', { week: '2026-07-20', site: '全部', team: '全部' }, ['F0', 'F7']]
];
async function collectApiCrosscheck() {
  if (!API_ENABLED) { note('API 对照已禁用 (--no-api)'); return; }
  try {
    const api = await discoverApi(CREDS.admin);
    apiInfo = { token: api.token, collectionId: api.collectionId, dashboards: api.dashboards };
    state.api_crosscheck = state.api_crosscheck || {};
    state.api_discovery = { collection_id: api.collectionId, dashboards: {} };
    for (const k of Object.keys(api.dashboards)) {
      state.api_discovery.dashboards[k] = { id: api.dashboards[k].id, name: api.dashboards[k].name, cards: api.dashboards[k].cards.map(function (c) { return c.name; }) };
    }
    saveState();
    note('API 发现: collection=' + api.collectionId + ', 主管周报=' + (api.dashboards.supervisor ? api.dashboards.supervisor.id : '未找到') + ', 跟进清单=' + (api.dashboards.followup ? api.dashboards.followup.id : '未找到'));
    for (const s of API_SETS) {
      const key = s[0], kind = s[1], params = s[2], only = s[3] || null;
      try {
        const cards = await fetchAllCards(api, kind, params, only);
        state.api_crosscheck[key] = { kind: kind, params: params, cards: cards };
      } catch (e) {
        state.api_crosscheck[key] = { kind: kind, params: params, error: String((e && e.message) || e), cards: {} };
        note('API 对照失败 ' + key + ': ' + String((e && e.message) || e));
      }
      saveState();
    }
    state.api_crosscheck.role_permissions = { admin: await roleApiEvidence(CREDS.admin), viewer: await roleApiEvidence(CREDS.viewer), analyst: await roleApiEvidence(CREDS.analyst) };
    const rp = state.api_crosscheck.role_permissions;
    state.last_used_initial = {
      admin: { supervisor: rp.admin.supervisor_last_used_param_values || null, followup: rp.admin.followup_last_used_param_values || null },
      viewer: { supervisor: rp.viewer.supervisor_last_used_param_values || null, followup: rp.viewer.followup_last_used_param_values || null },
      analyst: { supervisor: rp.analyst.supervisor_last_used_param_values || null, followup: rp.analyst.followup_last_used_param_values || null }
    };
    note('last_used_param_values 初始（API 读取，Metabase 0.66 按用户/看板记录并覆盖默认值）: ' + JSON.stringify(state.last_used_initial).slice(0, 1200));
    note('API 角色权限: viewer collection_can_write=' + rp.viewer.collection_can_write + ', analyst collection_can_write=' + rp.analyst.collection_can_write + ', analyst groups=' + JSON.stringify(rp.analyst.group_ids) + ', viewer groups=' + JSON.stringify(rp.viewer.group_ids));
    saveState();
  } catch (e) {
    note('API 发现/对照失败（浏览器继续使用默认 ID 2/3/5）: ' + String((e && e.message) || e));
  }
}

// ---------- CDP (raw WebSocket) ----------
class CdpPage {
  constructor(wsUrl, view) {
    this.wsUrl = wsUrl;
    this.view = view;
    this.nextId = 1;
    this.pending = new Map();
    this.sid = null;
    this.ws = null;
  }
  async connect() {
    const self = this;
    this.ws = new WebSocket(this.wsUrl);
    await new Promise(function (resolve, reject) {
      const timer = setTimeout(function () { reject(new Error('WebSocket connect timeout')); }, 15000);
      self.ws.addEventListener('open', function () { clearTimeout(timer); resolve(); }, { once: true });
      self.ws.addEventListener('error', function () { clearTimeout(timer); reject(new Error('WebSocket connect error')); }, { once: true });
    });
    this.ws.addEventListener('message', function (ev) {
      let msg;
      try { msg = JSON.parse(String(ev.data)); } catch (e) { return; }
      if (msg.id !== undefined) {
        const p = self.pending.get(msg.id);
        if (p) {
          self.pending.delete(msg.id);
          clearTimeout(p.timer);
          if (msg.error) p.reject(new Error('CDP error: ' + (msg.error.message || JSON.stringify(msg.error))));
          else p.resolve(msg.result);
        }
        return;
      }
      if (msg.method) {
        try { onCdpEvent(msg.method, msg.params || {}, self.view); } catch (e) {}
      }
    });
  }
  send(method, params, sessionId, timeoutMs) {
    const self = this;
    params = params || {};
    const id = this.nextId++;
    const msg = { id: id, method: method, params: params };
    if (sessionId) msg.sessionId = sessionId;
    return new Promise(function (resolve, reject) {
      const timer = setTimeout(function () {
        self.pending.delete(id);
        reject(new Error('CDP timeout: ' + method + ' (' + (timeoutMs || 25000) + 'ms)'));
      }, timeoutMs || 25000);
      self.pending.set(id, { resolve: resolve, reject: reject, timer: timer });
      try { self.ws.send(JSON.stringify(msg)); } catch (e) { clearTimeout(timer); self.pending.delete(id); reject(e); }
    });
  }
  async init() {
    await this.connect();
    const created = await this.send('Target.createTarget', { url: 'about:blank' });
    this.targetId = created.targetId;
    const attached = await this.send('Target.attachToTarget', { targetId: this.targetId, flatten: true });
    this.sid = attached.sessionId;
    for (const m of ['Page.enable', 'Runtime.enable', 'Log.enable', 'Network.enable']) await this.send(m, {}, this.sid);
  }
  async evaluate(expression, awaitPromise) {
    const res = await this.send('Runtime.evaluate', { expression: expression, returnByValue: true, awaitPromise: awaitPromise !== false, userGesture: true }, this.sid, 35000);
    if (res && res.exceptionDetails) {
      const ed = res.exceptionDetails;
      throw new Error('page function error: ' + ((ed.exception && ed.exception.description) || ed.text || 'unknown'));
    }
    return res && res.result ? res.result.value : undefined;
  }
  async navigate(url) {
    await this.send('Page.navigate', { url: url }, this.sid, 30000);
    await waitFor(this, pageDocumentReady, [], 25000, 200).catch(function () {});
    await sleep(350);
  }
  close() { try { if (this.ws) this.ws.close(); } catch (e) {} }
}

// ---------- generic helpers ----------
function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }
async function evalFn(ctx, fn, args) {
  const a = (args || []).map(function (x) { return JSON.stringify(x === undefined ? null : x); }).join(',');
  return await ctx.evaluate('(' + fn.toString() + ')(' + a + ')', true);
}
async function waitFor(ctx, fn, args, timeout, interval) {
  const t0 = Date.now();
  let lastErr = null;
  while (Date.now() - t0 < (timeout || 20000)) {
    try {
      const v = await evalFn(ctx, fn, args || []);
      if (v) return v;
    } catch (e) { lastErr = e; }
    await sleep(interval || 300);
  }
  throw new Error('waitFor timeout (' + (timeout || 20000) + 'ms): ' + (fn.name || 'fn') + (lastErr ? ' lastErr=' + lastErr.message : ''));
}
async function waitForDashboard(ctx, minCards, timeoutMs) {
  await waitFor(ctx, pageDashboardReady, [minCards], timeoutMs || 35000, 350);
  let prev = '';
  for (let i = 0; i < 30; i++) {
    const sig = await evalFn(ctx, pageDashboardSignature);
    if (sig && sig === prev) break;
    prev = sig;
    await sleep(350);
  }
  await sleep(700);
}
function canonCell(v) {
  if (v === null || v === undefined) return '';
  let s = String(v).replace(/\u00a0/g, ' ').trim();
  if (/^-?\d{1,3}(,\d{3})+(\.\d+)?$/.test(s)) s = s.replace(/,/g, '');
  return s;
}
function normRows(rows) { return (rows || []).map(function (r) { return (r || []).map(canonCell); }); }
function rowsEqual(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (!a[i] || !b[i] || a[i].length !== b[i].length) return false;
    for (let j = 0; j < a[i].length; j++) if (a[i][j] !== b[i][j]) return false;
  }
  return true;
}
function apiSet(key) { return state.api_crosscheck && state.api_crosscheck[key] ? state.api_crosscheck[key] : null; }
function apiCardEntry(setKey, prefix) {
  const set = apiSet(setKey);
  if (!set || !set.cards) return null;
  const names = Object.keys(set.cards);
  let name = names.find(function (n) { return n === prefix || n.indexOf(prefix + ' ') === 0; });
  if (!name) name = names.find(function (n) { return n.indexOf(prefix) === 0; });
  if (!name) return null;
  return set.cards[name] || null;
}
function rowsFromApi(setKey, prefix) {
  const entry = apiCardEntry(setKey, prefix);
  return entry && Array.isArray(entry.rows) ? entry.rows : null;
}
function colsFromApi(setKey, prefix) {
  const entry = apiCardEntry(setKey, prefix);
  return entry && Array.isArray(entry.cols) ? entry.cols : null;
}
function dashUrl(dashId, params) {
  const sp = new URLSearchParams();
  if (params && params.week !== undefined) sp.set('week', params.week);
  if (params && params.site !== undefined) sp.set('site', params.site);
  if (params && params.team !== undefined) sp.set('team', params.team);
  const q = sp.toString();
  return BASE_URL + '/dashboard/' + dashId + (q ? '?' + q : '');
}
function urlParams(url) {
  try {
    const u = new URL(url);
    const out = {};
    u.searchParams.forEach(function (v, k) { out[k] = v; });
    return { pathname: u.pathname, params: out };
  } catch (e) { return { pathname: '', params: {} }; }
}
function paramsMatch(url, expected) {
  const info = urlParams(url);
  for (const k of Object.keys(expected)) {
    if (info.params[k] !== expected[k]) return { ok: false, key: k, expected: expected[k], actual: info.params[k], params: info.params };
  }
  return { ok: true, params: info.params };
}
function filterValues(dom) { return (dom.filterInputs || []).map(function (i) { return String(i.value == null ? '' : i.value).trim(); }); }
function filterValuesOk(dom, required) {
  const vals = filterValues(dom);
  const missing = required.filter(function (r) { return vals.indexOf(r) < 0; });
  return { ok: missing.length === 0, values: vals, missing: missing };
}
function pfx(view, role, scenario) { const vn = (view && view.name) || (typeof view === 'string' ? view : ''); return '[' + vn + '] ' + role + ' / ' + scenario + ' / '; }
function makeAdder(view, role, name, dom, shot) {
  return function (label, ok, detail) {
    addCheck({ name: pfx(view, role, name) + label, ok: !!ok, detail: detail, role: role, viewport: view.name, url: (dom && dom.url) || '', screenshot: shot || '' });
  };
}
function getFreePort(port) { return checkPortFree(port); }
function checkPortFree(port) {
  return new Promise(function (resolve) {
    const srv = net.createServer();
    srv.once('error', function () { resolve(false); });
    srv.once('listening', function () { srv.close(function () { resolve(true); }); });
    srv.listen(port, '127.0.0.1');
  });
}
async function findFreePort(start) {
  for (let p = start; p < start + 120; p++) if (await checkPortFree(p)) return p;
  throw new Error('no free port near ' + start);
}
// ---------- in-page functions (serialized via Function.prototype.toString, no closures) ----------
function pageDocumentReady() { return document.readyState === 'complete' || document.readyState === 'interactive'; }
function pageScrollTop() { window.scrollTo(0, 0); return true; }
function pagePathname() { return location.pathname + location.search; }
function pagePathIncludes(part) { return location.pathname.indexOf(part) >= 0; }
function pageLoginReady() { return !!document.querySelector('input[name=username]') && !!document.querySelector('input[name=password]'); }
function pageFillLogin(email, password) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const u = document.querySelector('input[name=username]');
  const p = document.querySelector('input[name=password]');
  if (!u || !p) return false;
  u.focus();
  setter.call(u, email);
  u.dispatchEvent(new Event('input', { bubbles: true }));
  u.dispatchEvent(new Event('change', { bubbles: true }));
  p.focus();
  setter.call(p, password);
  p.dispatchEvent(new Event('input', { bubbles: true }));
  p.dispatchEvent(new Event('change', { bubbles: true }));
  return true;
}
function pageClickSubmit() {
  const b = document.querySelector('button[type=submit]');
  if (!b) return false;
  b.click();
  return true;
}
async function pageLoggedIn(email) {
  if (location.pathname.indexOf('/auth/login') === 0) return false;
  try {
    const r = await fetch('/api/user/current');
    if (!r.ok) return false;
    const u = await r.json();
    return !!(u && u.email === email);
  } catch (e) { return false; }
}
async function pageFetchCurrent(colId, dashId) {
  try {
    const r = await fetch('/api/user/current');
    if (!r.ok) return null;
    const u = await r.json();
    let collection_can_write = null;
    let dashboard_can_write = null;
    let dashboard_last_used = null;
    if (colId != null) {
      try { const rc = await fetch('/api/collection/' + colId); if (rc.ok) { const c = await rc.json(); collection_can_write = c.can_write; } } catch (e) {}
    }
    if (dashId != null) {
      try { const rd = await fetch('/api/dashboard/' + dashId); if (rd.ok) { const d = await rd.json(); dashboard_can_write = d.can_write; dashboard_last_used = d.last_used_param_values || null; } } catch (e) {}
    }
    return { email: u.email, group_ids: u.group_ids, is_superuser: u.is_superuser, is_data_analyst: u.is_data_analyst, collection_can_write: collection_can_write, dashboard_can_write: dashboard_can_write, dashboard_last_used: dashboard_last_used, pathname: location.pathname, search: location.search };
  } catch (e) { return null; }
}
function pageDashboardReady(minCards) {
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  if (cards.length < minCards) return false;
  const bodyText = document.body ? document.body.innerText : '';
  if (/正在加载|Loading\.\.\./i.test(bodyText)) return false;
  if (document.querySelector('[data-testid=loading-indicator], [data-testid=loading-spinner]')) return false;
  return cards.every(function (dc) {
    const text = (dc.innerText || '').trim();
    if (!text) return false;
    if (/正在加载|Loading/i.test(text)) return false;
    const hasScalar = !!dc.querySelector('[data-testid=scalar-value]');
    const hasTable = !!dc.querySelector('[data-testid=table-root]');
    const hasViz = !!dc.querySelector('svg, canvas');
    const hasEmpty = /无结果|暂无|所有数据点都超出范围|No results/i.test(text);
    return hasScalar || hasTable || hasViz || hasEmpty;
  });
}
function pageDashboardSignature() {
  return Array.from(document.querySelectorAll('[data-testid=dashcard]')).map(function (dc) {
    const key = dc.getAttribute('data-dashcard-key') || '';
    const text = (dc.innerText || '').trim();
    const scalars = Array.from(dc.querySelectorAll('[data-testid=scalar-value]')).map(function (e) { return (e.innerText || '').trim(); }).join(',');
    const rows = dc.querySelectorAll('[data-testid=table-body] [role=row]').length;
    const svgs = dc.querySelectorAll('svg').length;
    return key + ':' + text.length + ':' + scalars + ':' + rows + ':' + svgs;
  }).join('|');
}
function pageExtractDom() {
  const norm = function (s) { return (s == null ? '' : String(s)).replace(/\u00a0/g, ' ').trim(); };
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]')).map(function (dc) {
    const key = dc.getAttribute('data-dashcard-key') || '';
    const scalars = Array.from(dc.querySelectorAll('[data-testid=scalar-value]')).map(function (e) { return norm(e.innerText); });
    const headerCells = Array.from(dc.querySelectorAll('[data-testid=table-header] [data-testid=header-cell]')).map(function (e) { return norm(e.innerText); });
    const rows = Array.from(dc.querySelectorAll('[data-testid=table-body] [role=row]')).map(function (r) {
      // 必须用 [role=gridcell]：null 单元格没有 [data-testid=cell-data]（渲染为 body-cell-container + emptyCell 且文本为空），
      // 用 cell-data 会丢掉空单元格造成列错位；gridcell 保证每行格数 = 列数（含空串占位）。
      return Array.from(r.querySelectorAll('[role=gridcell]')).map(function (c) { return norm(c.innerText); });
    });
    const footerEl = dc.querySelector('[data-testid=table-footer]');
    const footer = footerEl ? norm(footerEl.innerText) : '';
    const text = norm(dc.innerText);
    return { key: key, text: text, title: text.split('\n')[0] || '', scalars: scalars, headerCells: headerCells, rows: rows, footer: footer, svg: dc.querySelectorAll('svg').length, canvas: dc.querySelectorAll('canvas').length, hasTable: !!dc.querySelector('[data-testid=table-root]'), hasMenu: !!dc.querySelector('[data-testid=dashcard-menu]') };
  });
  const headerEl = document.querySelector('[data-testid=fixed-width-dashboard-header]');
  const editBtn = document.querySelector('[data-element-id=EDIT_DASHBOARD]');
  const rawButtons = Array.from(document.querySelectorAll('button, [role=button], a[role=button]'));
  const buttons = rawButtons.map(function (b) {
    const r = b.getBoundingClientRect();
    return { text: norm(b.innerText), aria: b.getAttribute('aria-label') || '', testid: b.getAttribute('data-testid') || '', visible: r.width > 0 && r.height > 0, inMenu: !!b.closest('[role=menu], [role=dialog], [data-testid=popover]'), href: b.getAttribute('href') || '' };
  }).filter(function (b) { return b.visible || b.aria || b.text; });
  const filterInputs = Array.from(document.querySelectorAll('[data-testid=parameter-widget] input, [data-testid=fixed-width-filters] input')).map(function (i) {
    return { value: i.value, aria: i.getAttribute('aria-label') || '', placeholder: i.getAttribute('placeholder') || '' };
  });
  const modalTexts = Array.from(document.querySelectorAll('[role=menu], [role=dialog], [data-testid=popover]')).map(function (e) { return norm(e.innerText); }).filter(Boolean);
  return {
    url: location.href,
    pathname: location.pathname,
    title: document.title,
    bodyText: norm(document.body ? document.body.innerText : ''),
    cards: cards,
    headerText: headerEl ? norm(headerEl.innerText) : '',
    editDashboard: !!editBtn,
    editDashboardText: editBtn ? norm(editBtn.innerText) : '',
    buttons: buttons,
    filterInputs: filterInputs,
    modalTexts: modalTexts
  };
}
function pageScanErrors(patterns) {
  const text = document.body ? (document.body.innerText || '') : '';
  const hits = [];
  for (let i = 0; i < patterns.length; i++) if (text.indexOf(patterns[i]) >= 0) hits.push(patterns[i]);
  const eb = document.querySelector('[data-testid=error-boundary], .error-boundary');
  if (eb) {
    const t = (eb.innerText || '').trim();
    if (t) hits.push('error-boundary: ' + t.slice(0, 200));
  }
  return { hits: hits, textLength: text.length };
}
function pageLocateScalar(prefix) {
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  const dc = cards.find(function (c) { return (c.innerText || '').indexOf(prefix) >= 0; });
  if (!dc) return { ok: false, reason: 'card not found: ' + prefix };
  const el = dc.querySelector('[data-testid=scalar-value]');
  if (!el) return { ok: false, reason: 'scalar-value not found in card: ' + prefix };
  el.scrollIntoView({ block: 'center', inline: 'center' });
  const r = el.getBoundingClientRect();
  return { ok: true, x: r.left + r.width / 2, y: r.top + r.height / 2, width: r.width, height: r.height, tag: el.tagName, text: (el.innerText || '').trim() };
}
function pageJsClickScalar(prefix) {
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  const dc = cards.find(function (c) { return (c.innerText || '').indexOf(prefix) >= 0; });
  if (!dc) return false;
  const el = dc.querySelector('[data-testid=scalar-value]');
  if (!el) return false;
  el.click();
  return true;
}
function pageClickButtonByAria(aria) {
  const els = Array.from(document.querySelectorAll('button, [role=button]'));
  const matches = els.filter(function (e) { return (e.getAttribute('aria-label') || '') === aria || (e.innerText || '').trim() === aria || (e.getAttribute('title') || '') === aria; });
  const el = matches.find(function (e) { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
  if (!el) return { ok: false, count: matches.length };
  el.click();
  return { ok: true, count: matches.length, text: (el.innerText || '').trim(), aria: el.getAttribute('aria-label') || '' };
}
function pageClickDashcardMenu(index) {
  const menus = Array.from(document.querySelectorAll('[data-testid=dashcard-menu]'));
  const el = menus[index || 0];
  if (!el) return { ok: false, count: menus.length };
  el.click();
  return { ok: true, count: menus.length };
}
function pageOpenMenus() {
  return Array.from(document.querySelectorAll('[role=menu], [role=dialog], [data-testid=popover]')).map(function (e) { return (e.innerText || '').trim(); }).filter(Boolean);
}
function pageClickSafeBlank() { if (document.body) document.body.click(); return true; }
function pageCardTableSnapshot(name) {
  const norm = function (s) { return (s == null ? '' : String(s)).replace(/\u00a0/g, ' ').trim(); };
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  const hay = function (c) { return (c.innerText || '') + '\n' + (c.textContent || ''); };
  let dc = cards.find(function (c) { return hay(c).indexOf(name) >= 0; });
  if (!dc) {
    const esc = String(name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp('(^|\\n)\\s*' + esc + '[\\s\u3000]');
    dc = cards.find(function (c) { return re.test(hay(c)); });
  }
  if (!dc) return null;
  const headerCells = Array.from(dc.querySelectorAll('[data-testid=table-header] [data-testid=header-cell]')).map(function (e) { return norm(e.innerText); });
  const rows = Array.from(dc.querySelectorAll('[data-testid=table-body] [role=row]')).map(function (r) {
    return Array.from(r.querySelectorAll('[role=gridcell]')).map(function (c) { return norm(c.innerText); });
  });
  const sc = dc.querySelector('[data-testid=table-scroll-container]');
  return { headerCells: headerCells, rows: rows, scrollLeft: sc ? sc.scrollLeft : null, scrollWidth: sc ? sc.scrollWidth : null, clientWidth: sc ? sc.clientWidth : null };
}
function pageScrollCardTable(name, toRight) {
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  // 截图(captureBeyondViewport)后，折叠线以下卡片的 innerText 可能为空，故同时匹配 textContent，并按标题正则兜底
  const hay = function (c) { return (c.innerText || '') + '\n' + (c.textContent || ''); };
  let dc = cards.find(function (c) { return hay(c).indexOf(name) >= 0; });
  if (!dc) {
    const esc = String(name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp('(^|\\n)\\s*' + esc + '[\\s\u3000]');
    dc = cards.find(function (c) { return re.test(hay(c)); });
  }
  if (!dc) return { ok: false, reason: 'card not found: ' + name, cardCount: cards.length };
  const sc = dc.querySelector('[data-testid=table-scroll-container]');
  if (!sc) return { ok: false, reason: 'no table-scroll-container', cardCount: cards.length };
  sc.scrollLeft = toRight ? sc.scrollWidth : 0;
  sc.dispatchEvent(new Event('scroll', { bubbles: true }));
  return { ok: true, scrollLeft: sc.scrollLeft, scrollWidth: sc.scrollWidth, clientWidth: sc.clientWidth };
}
function pageDashcardMenuCount() { return document.querySelectorAll('[data-testid=dashcard-menu]').length; }
// DEF-05 表格布局量测（2026-12-28）：量测单张表格卡在 table-scroll-container 内的横向几何——
// 容器 clientWidth/scrollWidth/overflowX、每个表头与单元格的 left/right 是否完整落在容器可视区（±1.5px 容差）、
// 末列位置、各列水平范围。用于 1366 下 S1「首响达标率」/F2 关键列/F3–F6 全宽表无右侧裁切的断言。
function pageCardTableLayout(prefix, name) {
  const norm = function (s) { return (s == null ? '' : String(s)).replace(/\u00a0/g, ' ').trim(); };
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  const hay = function (c) { return (c.innerText || '') + '\n' + (c.textContent || ''); };
  let dc = null;
  if (name) dc = cards.find(function (c) { return hay(c).indexOf(name) >= 0; });
  if (!dc) {
    const esc = String(prefix).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp('(^|\\n)\\s*' + esc + '[\\s\u3000]');
    dc = cards.find(function (c) { return re.test(hay(c)); });
  }
  if (!dc) return { ok: false, reason: 'card not found: ' + prefix, cardCount: cards.length };
  const sc = dc.querySelector('[data-testid=table-scroll-container]');
  const root = dc.querySelector('[data-testid=table-root]');
  const cardRect = dc.getBoundingClientRect();
  const cont = sc || root || dc;
  const cr = cont.getBoundingClientRect();
  const rd = function (v) { return Math.round(v * 10) / 10; };
  // DEF-05（lead 2026-12-28 批准）：可见区=内容区 [contentLeft, contentRight]。table-scroll-container 为 scrollbar-gutter:stable，rect.right 含 15px 预留滚动条槽，不能当可见右边界。
  const contentLeft = rd(cr.left);
  const contentRight = rd(cr.left + ((cont.clientWidth && cont.clientWidth > 0) ? cont.clientWidth : cr.width));
  const tol = 1.5;
  const vis = function (r) { return r.width > 0.5 && r.height > 0.5 && r.right <= contentRight + tol && r.left >= contentLeft - tol; };
  const headerEls = Array.from(dc.querySelectorAll('[data-testid=table-header] [data-testid=header-cell]'));
  const headers = headerEls.map(function (e, j) {
    const r = e.getBoundingClientRect();
    return { index: j, text: norm(e.innerText), left: rd(r.left), right: rd(r.right), width: rd(r.width), visible: vis(r) };
  });
  const rowEls = Array.from(dc.querySelectorAll('[data-testid=table-body] [role=row]'));
  const rows = rowEls.map(function (row) {
    return Array.from(row.querySelectorAll('[role=gridcell]')).map(function (cell, j) {
      const r = cell.getBoundingClientRect();
      return { index: j, text: norm(cell.innerText), left: rd(r.left), right: rd(r.right), visible: vis(r) };
    });
  });
  const columnExtents = headers.map(function (h, j) {
    let minL = h.left, maxR = h.right, allCells = true;
    rows.forEach(function (r) {
      if (!r[j]) { allCells = false; return; }
      minL = Math.min(minL, r[j].left); maxR = Math.max(maxR, r[j].right);
      if (!r[j].visible) allCells = false;
    });
    return { index: j, text: h.text, left: minL, right: maxR, headerVisible: h.visible, cellsAllVisible: allCells, visible: h.visible && allCells };
  });
  const clippedCells = [];
  rows.forEach(function (r, i) { r.forEach(function (c, j) { if (!c.visible) clippedCells.push('r' + i + 'c' + j + ':' + (c.text || '(空)') + ' right=' + c.right); }); });
  const title = norm(dc.innerText || '').split('\n')[0] || '';
  const sw = sc ? sc.scrollWidth : (root ? root.scrollWidth : null);
  const cw = sc ? sc.clientWidth : (root ? root.clientWidth : null);
  return {
    ok: true, prefix: prefix, cardTitle: title.slice(0, 90),
    viewport: { w: window.innerWidth, h: window.innerHeight },
    doc: { scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth, overflowX: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth) },
    card: { left: Math.round(cardRect.left), right: Math.round(cardRect.right), width: Math.round(cardRect.width), height: Math.round(cardRect.height) },
    container: { testid: sc ? 'table-scroll-container' : (root ? 'table-root' : 'dashcard'), left: rd(cr.left), right: rd(cr.right), contentLeft: contentLeft, contentRight: contentRight, gutter: rd(cr.right - contentRight), width: rd(cr.width), scrollLeft: sc ? Math.round(sc.scrollLeft) : null, scrollWidth: sw, clientWidth: cw, overflowX: Math.max(0, (sw || 0) - (cw || 0)), hasHScrollbar: sw != null && cw != null ? sw > cw + 2 : false },
    headers: headers, headerTexts: headers.map(function (h) { return h.text; }),
    clippedHeaders: headers.filter(function (h) { return !h.visible; }).map(function (h) { return h.text; }),
    rows: rows, rowCount: rows.length, cellCount: rows.reduce(function (n, r) { return n + r.length; }, 0),
    clippedCells: clippedCells, columnExtents: columnExtents,
    lastColumn: columnExtents.length ? columnExtents[columnExtents.length - 1] : null,
    colCounts: { headers: headers.length, firstRow: rows.length ? rows[0].length : 0 }
  };
}
// R2 K6 零分母不截断量测（2026-12-28）：量测标量卡（K6「首响达标率」→"暂无到期样本"）的渲染文本、元素/祖先链滚动尺寸、
// ellipsis/overflow 样式、卡片与视口内几何，用于断言文本完整无省略号/无截断（8 列宽 K1-K6 布局下）。
function pageCardScalarFit(name, prefix) {
  const norm = function (s) { return (s == null ? '' : String(s)).replace(/\u00a0/g, ' ').trim(); };
  const rd = function (v) { return Math.round(v * 10) / 10; };
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  const hay = function (c) { return (c.innerText || '') + '\n' + (c.textContent || ''); };
  let dc = null;
  if (name) dc = cards.find(function (c) { return hay(c).indexOf(name) >= 0; });
  if (!dc) {
    const esc = String(prefix).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp('(^|\\n)\\s*' + esc + '[\\s\u3000]');
    dc = cards.find(function (c) { return re.test(hay(c)); });
  }
  if (!dc) return { ok: false, reason: 'card not found: ' + (name || prefix), cardCount: cards.length };
  const el = dc.querySelector('[data-testid=scalar-value]');
  if (!el) return { ok: false, reason: 'scalar-value not found', cardTitle: norm(dc.innerText).split('\n')[0].slice(0, 80) };
  const cardRect = dc.getBoundingClientRect();
  const er = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  const chain = [];
  let node = el;
  let guard = 0;
  while (node && node !== document.documentElement && guard++ < 30) {
    const r = node.getBoundingClientRect();
    const c = getComputedStyle(node);
    chain.push({
      tag: node.tagName.toLowerCase(), testid: node.getAttribute('data-testid') || '', cls: String(node.className || '').slice(0, 100),
      left: rd(r.left), right: rd(r.right), top: rd(r.top), bottom: rd(r.bottom), width: rd(r.width), height: rd(r.height),
      clientWidth: node.clientWidth, scrollWidth: node.scrollWidth, clientHeight: node.clientHeight, scrollHeight: node.scrollHeight,
      overflowX: c.overflowX, overflowY: c.overflowY, textOverflow: c.textOverflow, whiteSpace: c.whiteSpace, display: c.display, fontSize: c.fontSize, lineHeight: c.lineHeight,
      isCard: node === dc
    });
    if (node === dc) break;
    node = node.parentElement;
  }
  const truncated = [];
  const ellipsisStyled = [];
  const all = Array.from(dc.querySelectorAll('*'));
  for (let i = 0; i < all.length; i++) {
    const e = all[i];
    const c = getComputedStyle(e);
    const t = e.innerText || '';
    const leaf = e.children.length === 0 && t.length > 0;
    const er2 = e.getBoundingClientRect();
    const base = { tag: e.tagName.toLowerCase(), testid: e.getAttribute('data-testid') || '', text: norm(t).slice(0, 80), clientWidth: e.clientWidth, scrollWidth: e.scrollWidth, clientHeight: e.clientHeight, scrollHeight: e.scrollHeight, overflowX: c.overflowX, overflowY: c.overflowY, textOverflow: c.textOverflow, whiteSpace: c.whiteSpace, right: rd(er2.right), isScalar: e === el };
    const clipX = c.overflowX === 'hidden' || c.overflowX === 'clip';
    const clipY = c.overflowY === 'hidden' || c.overflowY === 'clip';
    if (clipX && c.textOverflow === 'ellipsis') {
      ellipsisStyled.push(base);
      if (e.scrollWidth > e.clientWidth + 1) truncated.push(Object.assign({ axis: 'x' }, base, { text: norm(t).slice(0, 80) || '(empty)', scrollWidth: e.scrollWidth, clientWidth: e.clientWidth }));
    } else if ((clipX || clipY) && leaf) {
      if (clipX && e.scrollWidth > e.clientWidth + 1) truncated.push(Object.assign({ axis: 'x' }, base));
      if (clipY && e.scrollHeight > e.clientHeight + 1) truncated.push(Object.assign({ axis: 'y' }, base));
    }
  }
  const chainTrunc = chain.filter(function (n) {
    if (n.tag === 'html' || n.tag === 'body') return false;
    const clipX = n.overflowX === 'hidden' || n.overflowX === 'clip' || n.overflowX === 'auto' || n.overflowX === 'scroll';
    return clipX && n.scrollWidth > n.clientWidth + 1;
  });
  return {
    ok: true, cardTitle: norm(dc.innerText || '').split('\n')[0].slice(0, 90),
    viewport: { w: window.innerWidth, h: window.innerHeight },
    text: norm(el.innerText), textContent: norm(el.textContent), titleAttr: el.getAttribute('title') || '',
    hasEllipsisChar: /\u2026|\.\.\./.test((el.innerText || '') + ' ' + (el.textContent || '')),
    card: { left: rd(cardRect.left), right: rd(cardRect.right), top: rd(cardRect.top), bottom: rd(cardRect.bottom), width: rd(cardRect.width), height: rd(cardRect.height) },
    cardInViewportX: cardRect.left >= -1 && cardRect.right <= window.innerWidth + 1,
    scalar: { tag: el.tagName.toLowerCase(), left: rd(er.left), right: rd(er.right), top: rd(er.top), bottom: rd(er.bottom), width: rd(er.width), height: rd(er.height), clientWidth: el.clientWidth, scrollWidth: el.scrollWidth, clientHeight: el.clientHeight, scrollHeight: el.scrollHeight, offsetWidth: el.offsetWidth, overflowX: cs.overflowX, overflowY: cs.overflowY, textOverflow: cs.textOverflow, whiteSpace: cs.whiteSpace, fontSize: cs.fontSize, fontWeight: cs.fontWeight, lineHeight: cs.lineHeight, inViewport: er.width > 0 && er.height > 0 && er.left >= -1 && er.right <= window.innerWidth + 1 && er.top >= -1 && er.bottom <= window.innerHeight + 1, withinCardX: er.left >= cardRect.left - 0.5 && er.right <= cardRect.right + 0.5, withinCardY: er.top >= cardRect.top - 0.5 && er.bottom <= cardRect.bottom + 0.5 },
    chain: chain, ellipsisStyled: ellipsisStyled, truncated: truncated, chainTrunc: chainTrunc
  };
}
// R2 F0 摘要卡容纳量测（2026-12-28）：F0 加高为 4 行（24x4）后，7 项摘要须完整容纳：无多余纵向滚动、无纵向裁切、
// 无横向溢出、全部表头/单元格在内容区可见、最右「重开次数」表头与值完整可见且不被卡片右缘裁切。
function pageCardFit(name, prefix) {
  const norm = function (s) { return (s == null ? '' : String(s)).replace(/\u00a0/g, ' ').trim(); };
  const rd = function (v) { return Math.round(v * 10) / 10; };
  const cards = Array.from(document.querySelectorAll('[data-testid=dashcard]'));
  const hay = function (c) { return (c.innerText || '') + '\n' + (c.textContent || ''); };
  let dc = null;
  if (name) dc = cards.find(function (c) { return hay(c).indexOf(name) >= 0; });
  if (!dc) {
    const esc = String(prefix).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp('(^|\\n)\\s*' + esc + '[\\s\u3000]');
    dc = cards.find(function (c) { return re.test(hay(c)); });
  }
  if (!dc) return { ok: false, reason: 'card not found: ' + (name || prefix), cardCount: cards.length };
  const sc = dc.querySelector('[data-testid=table-scroll-container]') || dc.querySelector('[data-testid=table-root]');
  if (!sc) return { ok: false, reason: 'no table-scroll-container', cardTitle: norm(dc.innerText || '').split('\n')[0].slice(0, 90) };
  const cardRect = dc.getBoundingClientRect();
  const sr = sc.getBoundingClientRect();
  const csSc = getComputedStyle(sc);
  const contentLeft = rd(sr.left);
  const contentRight = rd(sr.left + (sc.clientWidth || sr.width));
  const tol = 1.5;
  const vis = function (r) { return r.width > 0.5 && r.height > 0.5 && r.right <= contentRight + tol && r.left >= contentLeft - tol; };
  const all = [dc].concat(Array.from(dc.querySelectorAll('*')));
  const vScrollables = [];
  const vClipped = [];
  for (let i = 0; i < all.length; i++) {
    const e = all[i];
    let c = null;
    try { c = getComputedStyle(e); } catch (err) { continue; }
    const oy = c.overflowY;
    if ((oy === 'auto' || oy === 'scroll' || oy === 'overlay') && e.scrollHeight > e.clientHeight + 2) {
      vScrollables.push({ tag: e.tagName.toLowerCase(), testid: e.getAttribute('data-testid') || '', cls: String(e.className || '').slice(0, 80), clientHeight: e.clientHeight, scrollHeight: e.scrollHeight, offsetHeight: e.offsetHeight, scrollTop: e.scrollTop, overflowY: oy, scrollbarGutter: c.scrollbarGutter || '', top: rd(e.getBoundingClientRect().top), bottom: rd(e.getBoundingClientRect().bottom) });
    } else if ((oy === 'hidden' || oy === 'clip') && e.scrollHeight > e.clientHeight + 2 && (e.innerText || '').length > 0) {
      vClipped.push({ tag: e.tagName.toLowerCase(), testid: e.getAttribute('data-testid') || '', cls: String(e.className || '').slice(0, 80), clientHeight: e.clientHeight, scrollHeight: e.scrollHeight, overflowY: oy, top: rd(e.getBoundingClientRect().top), bottom: rd(e.getBoundingClientRect().bottom) });
    }
  }
  const headers = Array.from(dc.querySelectorAll('[data-testid=table-header] [data-testid=header-cell]')).map(function (e, j) {
    const r = e.getBoundingClientRect();
    return { index: j, text: norm(e.innerText), left: rd(r.left), right: rd(r.right), top: rd(r.top), bottom: rd(r.bottom), width: rd(r.width), height: rd(r.height), visible: vis(r) };
  });
  const rowEls = Array.from(dc.querySelectorAll('[data-testid=table-body] [role=row]'));
  const rows = rowEls.map(function (row) {
    return Array.from(row.querySelectorAll('[role=gridcell]')).map(function (cell, j) {
      const r = cell.getBoundingClientRect();
      return { index: j, text: norm(cell.innerText), left: rd(r.left), right: rd(r.right), top: rd(r.top), bottom: rd(r.top + r.height), width: rd(r.width), height: rd(r.height), visible: vis(r) };
    });
  });
  const cellsFlat = [];
  rows.forEach(function (r, i) { r.forEach(function (c, j) { cellsFlat.push(Object.assign({ row: i, col: j }, c)); }); });
  const lastIdx = headers.length - 1;
  const lastHeader = headers[lastIdx] || null;
  const lastCells = cellsFlat.filter(function (c) { return c.col === lastIdx; }).map(function (c) { return { row: c.row, text: c.text, left: c.left, right: c.right, top: c.top, bottom: c.bottom, visible: c.visible }; });
  const lastValue = rows.length && rows[0][lastIdx] ? { row: 0, col: lastIdx, text: rows[0][lastIdx].text, left: rows[0][lastIdx].left, right: rows[0][lastIdx].right, top: rows[0][lastIdx].top, bottom: rows[0][lastIdx].bottom, visible: rows[0][lastIdx].visible } : null;
  return {
    ok: true, prefix: prefix, cardTitle: norm(dc.innerText || '').split('\n')[0].slice(0, 90),
    viewport: { w: window.innerWidth, h: window.innerHeight },
    card: { left: rd(cardRect.left), right: rd(cardRect.right), top: rd(cardRect.top), bottom: rd(cardRect.bottom), width: rd(cardRect.width), height: rd(cardRect.height), clientHeight: dc.clientHeight, scrollHeight: dc.scrollHeight },
    container: { testid: sc.getAttribute('data-testid') || '', left: rd(sr.left), right: rd(sr.right), contentLeft: contentLeft, contentRight: contentRight, gutter: rd(sr.right - contentRight), width: rd(sr.width), top: rd(sr.top), bottom: rd(sr.bottom), height: rd(sr.height), clientWidth: sc.clientWidth, scrollWidth: sc.scrollWidth, clientHeight: sc.clientHeight, scrollHeight: sc.scrollHeight, offsetWidth: sc.offsetWidth, offsetHeight: sc.offsetHeight, scrollTop: sc.scrollTop, overflowX: csSc.overflowX, overflowY: csSc.overflowY, scrollbarGutter: csSc.scrollbarGutter || '', hasHScrollbar: sc.scrollWidth > sc.clientWidth + 2, hasVScrollbar: sc.scrollHeight > sc.clientHeight + 2, hOverflowPx: Math.max(0, sc.scrollWidth - sc.clientWidth), vOverflowPx: Math.max(0, sc.scrollHeight - sc.clientHeight) },
    vScrollables: vScrollables, vClipped: vClipped,
    headers: headers, headerTexts: headers.map(function (h) { return h.text; }), rows: rows, rowCount: rows.length, cellCount: cellsFlat.length,
    clippedHeaders: headers.filter(function (h) { return !h.visible; }).map(function (h) { return h.text; }),
    clippedCells: cellsFlat.filter(function (c) { return !c.visible; }).map(function (c) { return 'r' + c.row + 'c' + c.col + ':' + (c.text || '(空)') + ' right=' + c.right; }),
    lastColumn: { index: lastIdx, text: lastHeader ? lastHeader.text : '', header: lastHeader, value: lastValue, cells: lastCells },
    cardBottomVsLastCell: lastValue ? rd(cardRect.bottom - lastValue.bottom) : null,
    cardRightVsLastCell: lastValue ? rd(cardRect.right - lastValue.right) : null
  };
}
// 截图像素审计（DEF-01）：在页面内用 canvas 2D 解码 PNG 并统计主内容区（y>=topPx）非白像素/深色墨迹/最后内容行/底部留白。
// 不依赖 PIL 或系统编码（cp932 等）；整幅图仅 ~200 万像素，单次解码 < 1s（1920 全看板 ~600 万像素）。
function pageAnalyzePng(b64, topPx, whiteLum, rowMinInk, darkLum) {
  return new Promise(function (resolve, reject) {
    var img = new Image();
    img.onload = function () {
      try {
        var w = img.naturalWidth || img.width;
        var h = img.naturalHeight || img.height;
        var top = Math.min(Math.max(0, topPx | 0), h);
        var rh = h - top;
        var cv = document.createElement('canvas');
        cv.width = w;
        cv.height = rh;
        var g = cv.getContext('2d', { willReadFrequently: true });
        g.fillStyle = '#ffffff';
        g.fillRect(0, 0, w, rh);
        g.drawImage(img, 0, top, w, rh, 0, 0, w, rh);
        var data = g.getImageData(0, 0, w, rh).data;
        var nonWhite = 0;
        var darkInk = 0;
        var lastInkRow = -1;
        for (var y = 0; y < rh; y++) {
          var rowNonWhite = 0;
          var base = y * w * 4;
          for (var x = 0; x < w; x++) {
            var i = base + x * 4;
            var lum = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
            if (lum < whiteLum) rowNonWhite++;
            if (lum < darkLum) darkInk++;
          }
          if (rowNonWhite >= rowMinInk) lastInkRow = y;
          nonWhite += rowNonWhite;
        }
        var total = w * rh;
        resolve({ width: w, height: h, top: top, region_w: w, region_h: rh, non_white_px: nonWhite, dark_ink_px: darkInk, non_white_ratio: total ? nonWhite / total : 0, last_content_y: lastInkRow >= 0 ? top + lastInkRow : -1, bottom_white_px: lastInkRow >= 0 ? (rh - 1 - lastInkRow) : rh, white_lum: whiteLum, dark_lum: darkLum, row_min_ink: rowMinInk, decode: 'chrome-canvas-2d-getImageData' });
      } catch (e) { reject(new Error('canvas decode failed: ' + (e && e.message ? e.message : String(e)))); }
    };
    img.onerror = function () { reject(new Error('image decode failed')); };
    img.src = 'data:image/png;base64,' + b64;
  });
}

// ---------- expected anchors (big fixture, v3, cutoff 2026-07-20 00:00 +08:00) ----------
const K_EXPECT = {
  '0601': ['4', '1', '2', '1', '4', '2/3 = 66.67%', '1', '1'],
  '0601_filter': ['1', '0', '0', '0', '1', '1/1 = 100.00%', '0', '0'],
  '0720': ['1', '4180', '0', '0', '4181', '暂无到期样本', '1', '1473'],
  '0304': ['0', '0', '0', '0', '0', '暂无到期样本', '0', '0']
};
// DEF-05（2026-12-28）：S1 由 12 列精简为 10 列（去掉 计算期末、差异；其余原列名不变），6 张 F 表去掉 团队 等列以适配 1366 全宽。
const S1_HEADERS = ['分组', '期初', '新增', '解决次数', '重开次数', '期末', '是否通过', '达标分子', '到期分母', '首响达标率'];
const S1_ANCHORS = {
  '0601': [
    { label: '全体', cells: [1, 4, 2, 1, 4, '是', 2, 3, '66.67%'] },
    { label: '华东', cells: [1, 2, 1, 0, 2, '是', 1, 1, '100.00%'] },
    { label: '华南', cells: [0, 1, 0, 0, 1, '是', 1, 1, '100.00%'] },
    { label: '华北', cells: [0, 1, 1, 1, 1, '是', 0, 1, '0.00%'] },
    { label: '一组', cells: [1, 2, 1, 0, 2, '是', 1, 1, '100.00%'] },
    { label: '二组', cells: [0, 1, 1, 1, 1, '是', 0, 1, '0.00%'] },
    { label: '三组', cells: [0, 1, 0, 0, 1, '是', 1, 1, '100.00%'] }
  ],
  '0601_filter': [
    { label: '全体', cells: [0, 1, 0, 0, 1, '是', 1, 1, '100.00%'] },
    { label: '华南', cells: [0, 1, 0, 0, 1, '是', 1, 1, '100.00%'] },
    { label: '三组', cells: [0, 1, 0, 0, 1, '是', 1, 1, '100.00%'] }
  ],
  '0720': [
    { label: '全体', cells: [4180, 1, 0, 0, 4181, '是', 0, 0, '暂无到期样本'] }
  ],
  '0304': [
    { label: '全体', cells: [0, 0, 0, 0, 0, '是', 0, 0, '暂无到期样本'] }
  ]
};
const V1_EXPECT = {
  '0601': { version: 'v3', week: '2026-06-01~2026-06-07', cutoff: '2026-06-08 00:00', completeness: '完整周', current: '2026-07-20 00:00' },
  '0720': { version: 'v3', week: '2026-07-20~2026-07-26', cutoff: '2026-07-20 00:00', completeness: '部分周（截至数据时间）', current: '2026-07-20 00:00' },
  '0304': { version: 'v3', week: '2026-03-02（该周无快照）', cutoff: '—', completeness: '该周无快照', current: '2026-07-20 00:00' }
};
// R2（2026-12-28）：F7 发布与版本记录断言。002_followup_views.sql 修复后 from_version 为 NULL 的首行应输出
// 「PUBLISH 初始发布 -> v1」（不得出现 "v-" 占位）；首行仍为最新 PUBLISH v2 -> v3（big 夹具，当前指针=是）。
const F7_SPEC = {
  prefix: 'F7', expectRows: 3, tokens: ['初始发布', 'v2', 'v3', 'big'], forbidTokens: ['v-'],
  // R2：F7 列显示名精简为「时间」「目标数据截至」（见 sql/cards/F7_publish_log.sql），7 列在 1366 全宽卡内不溢出
  expectedCols: ['时间', '动作', '目标数据截至', '夹具', '操作者', '说明', '当前指针'],
  initialPublish: { actionCol: '动作', contains: '初始发布', target: '-> v1', exactly: 1, firstRowContains: 'PUBLISH v2 -> v3' }
};
const FOLLOWUP_EXPECT = {
  '0601': {
    f0: [4, 1, 4, 1, 1, 2, 1],
    tables: [
      { prefix: 'F1', expectRows: 1, tokens: ['helpdesk:A'], expectedCols: ['工单代号', '站点', '优先级', '创建时间', '到期时间', '积压时长', '超时长度', '是否已响应', '最后状态'] },
      { prefix: 'F2', expectRows: 4, tokens: ['helpdesk:A', 'helpdesk:C', 'helpdesk:D', 'helpdesk:E'], expectedCols: ['工单代号', '站点', '优先级', '创建时间', '是否已响应', '最后状态', '积压时长', '是否超时未响应', '是否待定'] },
      { prefix: 'F3', expectRows: 4, tokens: ['helpdesk:B', 'helpdesk:C', 'helpdesk:D', 'helpdesk:E'], expectedCols: ['工单代号', '站点', '优先级', '创建时间', '到期时间', '首响时间', '是否已响应', '首响结果', '期末状态'] },
      { prefix: 'F4', expectRows: 3, tokens: ['helpdesk:B', 'helpdesk:C'], expectPairs: [['helpdesk:B', '解决'], ['helpdesk:C', '解决'], ['helpdesk:C', '重开']], expectedCols: ['工单代号', '站点', '优先级', '事件类型', '发生时间（北京时间）', '事件编号', '引入版本'] },
      { prefix: 'F5', expectRows: 1, tokens: ['helpdesk:A'], expectedCols: ['工单代号', '站点', '优先级', '创建时间', '到期时间', '周初已积压', '是否已响应', '期末状态', '是否超时未响应'] },
      { prefix: 'F6', expectRows: 1, tokens: ['helpdesk:E'], expectedCols: ['工单代号', '站点', '优先级', '创建时间', '到期时间', '积压时长', '距到期剩余', '是否已响应', '最后状态'] },
      F7_SPEC
    ]
  },
  '0304': {
    f0: [0, 0, 0, 0, 0, 0, 0],
    tables: [
      { prefix: 'F1', expectRows: 0, empty: true },
      { prefix: 'F2', expectRows: 0, empty: true },
      { prefix: 'F3', expectRows: 0, empty: true },
      { prefix: 'F4', expectRows: 0, empty: true },
      { prefix: 'F5', expectRows: 0, empty: true },
      { prefix: 'F6', expectRows: 0, empty: true },
      F7_SPEC
    ]
  },
  // R2（2026-12-28）：07-20 部分周。F0 以 API 实测为准（postgres/ops_report 视图）：
  // 期末开放 4181 / 超时未响应 1473 / 本周新增 1 / 待定 1 / 期初结转 4180 / 解决次数 0 / 重开次数 0。
  // 只查 F0 摘要与 F7 发布记录（F1/F2 为 1473/4181 行，逐格对照会生成巨大证据且非本项整改范围）。
  '0720': {
    f0: [4181, 1473, 1, 1, 4180, 0, 0],
    tables: [F7_SPEC]
  }
};
// 可选 --expect <json>：同键覆盖内置锚点（不同数据状态/恢复演练复用脚本）；也兼容 README/验收命令写法 `--expect big`（数据状态名，等同使用内置 big 锚点）
let EXPECT_OVERRIDE = null;
if (args.expect) {
  const rawExpect = String(args.expect);
  if (rawExpect === FIXTURE || rawExpect === 'big' || rawExpect === 'built-in') {
    // 数据状态名：FIXTURE 默认即 big，直接使用内置 big 锚点（expected_mode 由启动日志/JSON 统一记录）
  } else {
    const ep = path.resolve(process.cwd(), rawExpect);
    if (!fs.existsSync(ep)) { console.error('--expect file not found: ' + ep + ' (use a JSON file path, or a fixture name such as big)'); process.exit(1); }
    try { EXPECT_OVERRIDE = JSON.parse(fs.readFileSync(ep, 'utf8')); } catch (e) { console.error('--expect invalid JSON: ' + String(e.message || e)); process.exit(1); }
    const pairs = [['K_EXPECT', K_EXPECT], ['S1_ANCHORS', S1_ANCHORS], ['S1_HEADERS', S1_HEADERS], ['V1_EXPECT', V1_EXPECT], ['FOLLOWUP_EXPECT', FOLLOWUP_EXPECT]];
    for (const pr of pairs) { if (EXPECT_OVERRIDE[pr[0]] && typeof EXPECT_OVERRIDE[pr[0]] === 'object') Object.assign(pr[1], EXPECT_OVERRIDE[pr[0]]); }
  }
}
const ERROR_PATTERNS = ['显示此图表时出现问题', 'There was a problem displaying this chart', 'An error occurred', 'Something went wrong', 'Unexpected error', 'Error loading', '加载失败', '出错了', '无法显示', 'Uncaught', 'Stack trace', '堆栈', 'TypeError:', 'ReferenceError:'];
const FALLBACK_NAMES = {
  supervisor: ['K1 本周新增', 'K2 期初积压', 'K3 解决次数', 'K4 重开次数', 'K5 期末积压', 'K6 首响达标率', 'K7 待定工单数', 'K8 超时未响应数', 'T1 最近八周新增与积压趋势', 'T2 最近八周首响达标率趋势', 'S1 站点/团队守恒校验表', 'V1 数据截至与发布版本'],
  followup: ['F0 清单摘要', 'V1 数据截至与发布版本', 'F1 超时未响应清单', 'F2 期末开放工单', 'F3 本周新增明细', 'F4 本周解决与重开明细', 'F5 期初结转明细', 'F6 待定工单（未到期）', 'F7 发布与版本记录']
};
function cardNames(kind) {
  if (apiInfo && apiInfo.dashboards && apiInfo.dashboards[kind]) return apiInfo.dashboards[kind].cards.map(function (c) { return c.name; });
  return FALLBACK_NAMES[kind] || [];
}
function findCard(dom, kind, prefix) {
  const names = cardNames(kind);
  const name = names.find(function (n) { return n === prefix || n.indexOf(prefix + ' ') === 0; }) || names.find(function (n) { return n.indexOf(prefix) === 0; });
  if (name) {
    const c = (dom.cards || []).find(function (x) { return (x.text || '').indexOf(name) >= 0; });
    if (c) return c;
  }
  const re = new RegExp('(^|\\n)' + prefix + '[\\s　]');
  return (dom.cards || []).find(function (x) { return re.test(x.text || ''); }) || null;
}

// ---------- 截图像素审计（DEF-01，2026-12-28）：全部截图（含 -full）主内容区非白断言 ----------
function pngSize(buf) {
  if (buf && buf.length >= 24 && buf.toString('ascii', 12, 16) === 'IHDR') return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
  return { width: 0, height: 0 };
}
function shotParseName(relName) {
  const m = /^screenshots\/([0-9]+x[0-9]+)-([a-z]+)-(.+)\.png$/.exec(String(relName || ''));
  if (!m) return null;
  return { view: m[1], role: m[2], scenario: m[3] };
}
function refreshShotHealth() {
  const items = state.screenshot_analysis || [];
  const isDash = function (r) { return NON_DASHBOARD_SHOTS.indexOf(r.scenario) < 0; };
  const dash = items.filter(isDash);
  const nonDash = items.filter(function (r) { return !isDash(r); });
  const full = dash.filter(function (r) { return r.full; });
  const reg = dash.filter(function (r) { return !r.full; });
  const countOk = function (arr) { return arr.filter(function (r) { return r.ok; }).length; };
  const ratioOf = function (r) { return typeof r.non_white_ratio === 'number' ? r.non_white_ratio : Infinity; };
  let minRec = null;
  for (const r of items) { if (!minRec || ratioOf(r) < ratioOf(minRec)) minRec = r; }
  let maxBottomFull = null;
  for (const r of full) { if (r.bottom_white_px != null && (maxBottomFull == null || r.bottom_white_px > maxBottomFull)) maxBottomFull = r.bottom_white_px; }
  const fullBottomPass = full.filter(function (r) { return r.reaches_bottom_ok === true; }).length;
  state.screenshot_health = {
    definitions: {
      main_region: '主内容区 = 截图中 y >= ' + SHOT_PIXEL.topBarPx + 'px（排除顶部 App Bar 与 y=51 底边线）；页面底色 #F8F8F8(248) 视为白',
      non_white: '亮度 lum=0.299R+0.587G+0.114B < ' + SHOT_PIXEL.whiteLum + ' 记为非白像素',
      threshold: '主内容区非白像素占比 >= ' + (SHOT_PIXEL.minNonWhiteRatio * 100).toFixed(1) + '% 判 PASS；< 0.5% 判 FAIL（白屏/空白/内容未渲染）',
      content_row: '行内非白像素 >= ' + SHOT_PIXEL.rowMinInkPx + ' 才计为内容行（排除左侧 1px 竖边线）',
      full_bottom: '全看板截图还需满足 底部留白 <= ' + SHOT_PIXEL.fullBottomWhiteMaxPx + 'px（内容到达图底），否则判内容未到图底',
      decode: 'Chrome canvas 2D getImageData（脚本内 pageAnalyzePng），不依赖 PIL/系统编码',
      dashboard_screenshots: '看板页截图 = 除 collection-5 / admin-route / admin-settings-route 之外的全部截图（常规 + -full）；其余页面截图同样做非白断言并单独统计'
    },
    analyzed: items.length,
    non_blank: { pass: countOk(items), fail: items.length - countOk(items) },
    dashboard: { total: dash.length, pass: countOk(dash), fail: dash.length - countOk(dash), regular_total: reg.length, regular_pass: countOk(reg), regular_fail: reg.length - countOk(reg), full_total: full.length, full_pass: countOk(full), full_fail: full.length - countOk(full) },
    full_content_reaches_bottom: { total: full.length, pass: fullBottomPass, fail: full.length - fullBottomPass, max_bottom_white_px: maxBottomFull, threshold_px: SHOT_PIXEL.fullBottomWhiteMaxPx },
    non_dashboard: { total: nonDash.length, pass: countOk(nonDash), fail: nonDash.length - countOk(nonDash) },
    min_non_white_ratio: minRec ? ratioOf(minRec) : null,
    min_non_white_screenshot: minRec ? minRec.screenshot : null,
    threshold_ratio: SHOT_PIXEL.minNonWhiteRatio
  };
}
async function analyzeScreenshotPng(ctx, relName, b64, meta) {
  meta = meta || {};
  const full = !!meta.full;
  const viewSize = (ctx && ctx.viewSize) || { width: 1366, height: 768 };
  const parsed = shotParseName(relName) || {};
  const viewName = (ctx && ctx.view && ctx.view.name) || parsed.view || (viewSize.width + 'x' + viewSize.height);
  const role = (ctx && ctx.currentRole) || parsed.role || 'system';
  const scenarioRaw = parsed.scenario || (ctx && ctx.currentScenario) || 'screenshot';
  const scenario = full ? scenarioRaw.replace(/-full$/, '') : scenarioRaw;
  let pathname = '';
  try { pathname = await evalFn(ctx, pagePathname); } catch (e) { pathname = ''; }
  const url = /^https?:\/\//.test(String(pathname || '')) ? pathname : (BASE_URL + (pathname || ''));
  const tag = full ? 'full-screenshot' : 'screenshot';
  let res = null;
  let decodeErr = '';
  const t0 = Date.now();
  for (let attempt = 1; attempt <= 2; attempt++) {
    try {
      res = await evalFn(ctx, pageAnalyzePng, [String(b64 || ''), SHOT_PIXEL.topBarPx, SHOT_PIXEL.whiteLum, SHOT_PIXEL.rowMinInkPx, SHOT_PIXEL.darkLum]);
      if (res && res.width > 0) break;
    } catch (e) { decodeErr = String((e && e.message) || e); res = null; await sleep(600); }
  }
  if (!res || !(res.width > 0)) {
    const recFail = { screenshot: relName, full: full, viewport: viewName, role: role, scenario: scenario, url: url, ok: false, reaches_bottom_ok: full ? false : null, error: 'decode failed: ' + decodeErr, decode: 'chrome-canvas-2d-getImageData', analyzed_at: new Date().toISOString() };
    state.screenshot_analysis.push(recFail);
    refreshShotHealth();
    saveState();
    addCheck({ name: pfx(viewName, role, scenario) + tag + '-non-blank', ok: false, detail: '截图像素审计解码失败（已重试 2 次）: ' + decodeErr + '; 截图=' + relName + '（无法证明非白屏，按 FAIL 记录）', role: role, viewport: viewName, url: url, screenshot: relName });
    if (full) addCheck({ name: pfx(viewName, role, scenario) + 'full-screenshot-content-reaches-bottom', ok: false, detail: '解码失败，无法判断内容是否到达图底; 截图=' + relName, role: role, viewport: viewName, url: url, screenshot: relName });
    return recFail;
  }
  const expW = viewSize.width;
  const expH = viewSize.height;
  const ratio = res.non_white_ratio || 0;
  const ratioOk = ratio >= SHOT_PIXEL.minNonWhiteRatio;
  const dimOk = res.width === expW && (full ? res.height >= expH : res.height === expH);
  const ok = ratioOk && dimOk;
  const bottomOk = full ? (res.bottom_white_px <= SHOT_PIXEL.fullBottomWhiteMaxPx) : null;
  const rec = {
    screenshot: relName, full: full, viewport: viewName, role: role, scenario: scenario, url: url,
    width: res.width, height: res.height, expected_viewport: expW + 'x' + expH,
    main_region: { y_from: res.top, y_to: res.height - 1, width: res.region_w, height: res.region_h },
    non_white_px: res.non_white_px, region_px: res.region_w * res.region_h, non_white_ratio: Number(ratio.toFixed(6)), dark_ink_px: res.dark_ink_px,
    last_content_y: res.last_content_y, bottom_white_px: res.bottom_white_px,
    threshold_ratio: SHOT_PIXEL.minNonWhiteRatio, ratio_ok: ratioOk, dim_ok: dimOk, ok: ok,
    reaches_bottom_ok: full ? !!bottomOk : null, full_bottom_white_max_px: SHOT_PIXEL.fullBottomWhiteMaxPx,
    decode: res.decode || 'chrome-canvas-2d-getImageData', analyze_ms: Date.now() - t0, analyzed_at: new Date().toISOString()
  };
  state.screenshot_analysis.push(rec);
  refreshShotHealth();
  saveState();
  const pct = (ratio * 100).toFixed(2);
  const dimNote = dimOk ? ('尺寸符合预期（' + expW + 'x' + expH + (full ? '，全看板高 ' + res.height + ' >= 视口高' : '') + '）') : ('尺寸不符预期（预期 ' + expW + 'x' + expH + '，实际 ' + res.width + 'x' + res.height + '）');
  let detail = '截图=' + relName + '; 尺寸=' + res.width + 'x' + res.height + '; ' + dimNote + '; 主内容区 y=' + res.top + '..' + (res.height - 1) + '（' + res.region_w + 'x' + res.region_h + '=' + (res.region_w * res.region_h) + 'px）; 非白(亮度<' + res.white_lum + ')像素=' + res.non_white_px + '，占比=' + pct + '%（阈值>=' + (SHOT_PIXEL.minNonWhiteRatio * 100).toFixed(1) + '%，' + (ratioOk ? '达标' : '低于阈值→疑似白屏/空白') + '）; 深色墨迹(亮度<' + res.dark_lum + ')=' + res.dark_ink_px + 'px; 最后内容行=y' + res.last_content_y + '; 底部留白=' + res.bottom_white_px + 'px; 解码=' + rec.decode + '（' + rec.analyze_ms + 'ms）';
  if (full) detail += '; 全看板底部留白阈值<=' + SHOT_PIXEL.fullBottomWhiteMaxPx + 'px（' + (bottomOk ? '内容到达图底' : '内容未到图底→疑似下半部空白/白屏') + '）';
  addCheck({ name: pfx(viewName, role, scenario) + tag + '-non-blank', ok: ok, detail: detail, role: role, viewport: viewName, url: url, screenshot: relName });
  if (full) addCheck({ name: pfx(viewName, role, scenario) + 'full-screenshot-content-reaches-bottom', ok: !!bottomOk, detail: '截图=' + relName + '; 图幅=' + res.width + 'x' + res.height + '; 最后内容行=y' + res.last_content_y + '; 底部留白=' + res.bottom_white_px + 'px（阈值<=' + SHOT_PIXEL.fullBottomWhiteMaxPx + 'px）; ' + (bottomOk ? '内容到达图底' : '内容未到图底，疑似下半部空白/白屏'), role: role, viewport: viewName, url: url, screenshot: relName });
  return rec;
}

// ---------- 全看板截图（lead 2026-12-28 要求：SPA 仪表板为内部滚动，需临时扩展视口高度到内容高度后截全图，截完恢复） ----------
function pageMeasureFullHeight(minH) {
  const vh = window.innerHeight || minH || 768;
  const doc = Math.max(document.documentElement.scrollHeight || 0, document.body ? document.body.scrollHeight : 0);
  const cands = [];
  document.querySelectorAll('div,main,section').forEach(function (el) {
    try {
      const cs = getComputedStyle(el);
      if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 40 && el.clientHeight > 200) {
        cands.push({ testid: el.getAttribute('data-testid') || '', cls: String(el.className || '').slice(0, 60), sh: el.scrollHeight, ch: el.clientHeight });
      }
    } catch (e) {}
  });
  cands.sort(function (a, b) { return (b.sh - b.ch) - (a.sh - a.ch); });
  const top = cands[0] || null;
  let target = Math.max(vh, doc + 20);
  if (top) target = Math.max(target, vh + (top.sh - top.ch) + 80);
  return { target: Math.min(target, 8000), vh: vh, docSH: doc, innerH: window.innerHeight, containers: cands.slice(0, 6) };
}
function pageVerifyFull(kind) {
  const vh = window.innerHeight;
  const txt = (document.body.innerText || '').replace(/\s+/g, ' ');
  const cards = Array.prototype.slice.call(document.querySelectorAll('[data-testid="dashcard"]'));
  const bottoms = cards.map(function (c) { const r = c.getBoundingClientRect(); return Math.round(r.bottom); });
  const maxBottom = bottoms.length ? Math.max.apply(null, bottoms) : 0;
  const cells = document.querySelectorAll('[role="gridcell"]').length;
  const viz = document.querySelectorAll('svg, canvas').length;
  const out = { kind: kind, vh: vh, cards: cards.length, maxBottom: maxBottom, cells: cells, viz: viz, docH: document.documentElement.scrollHeight, bodyH: document.body.scrollHeight, missing: [] };
  if (kind === 'followup') {
    ['F0', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7'].forEach(function (p) { if (txt.indexOf(p) < 0) out.missing.push(p); });
    out.ok = cards.length >= 9 && maxBottom <= vh + 8 && cells >= 15 && out.missing.length === 0;
  } else {
    ['K1', 'K2', 'K3', 'K4', 'K5', 'K6', 'K7', 'K8', 'S1', 'T1', 'T2', 'V1'].forEach(function (p) { if (txt.indexOf(p) < 0) out.missing.push(p); });
    out.ok = cards.length >= 12 && maxBottom <= vh + 8 && viz >= 2 && cells >= 20 && out.missing.length === 0;
  }
  return out;
}
async function fullScreenshot(ctx, relName, kind) {
  const viewW = (ctx.viewSize && ctx.viewSize.width) || 1366;
  const viewH = (ctx.viewSize && ctx.viewSize.height) || 768;
  let measure = { target: viewH };
  let targetH = viewH;
  let verify = null;
  let w = viewW;
  let h = viewH;
  let attempts = 0;
  let shotB64 = null;
  try {
    for (attempts = 1; attempts <= 2; attempts++) {
      try { measure = await evalFn(ctx, pageMeasureFullHeight, [viewH]); } catch (e) {}
      targetH = Math.max(viewH, Math.min((measure && measure.target) || viewH, 8000));
      await ctx.send('Emulation.setDeviceMetricsOverride', { width: viewW, height: targetH, deviceScaleFactor: 1, mobile: false }, ctx.sid);
      await sleep(2000);
      verify = await evalFn(ctx, pageVerifyFull, [kind || 'supervisor']);
      if (verify && verify.ok) break;
      // 仍不够高：按实际卡片底部/滚动区域再扩一次
      const need = Math.max((verify && verify.maxBottom ? verify.maxBottom + 140 : 0), targetH + 300);
      measure = { target: Math.min(Math.max(need, targetH + 300), 8000), prev: targetH };
    }
    if (verify && verify.ok) {
      // 注意：不能再用 captureBeyondViewport+clip：实测 Metabase SPA（内部滚动容器）下该组合会按原始 768 视口布局截取，导致整幅图下半部为空白（2026-12-28 15:23 首轮全量暴露：图幅 1366x1542 但内容仅到 y≈637）；此处已把 Emulation 视口高度临时扩到 targetH，直接截当前视口即得全看板（synthetic 内部滚动页 + 实机验证）
      w = viewW;
      h = Math.ceil(Math.max(viewH, targetH));
      try { await evalFn(ctx, pageScrollTop); } catch (e) {}
      await sleep(500);
      const res = await ctx.send('Page.captureScreenshot', { format: 'png', fromSurface: true }, ctx.sid, 60000);
      shotB64 = res.data;
      const file = path.join(OUT_DIR, relName);
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file, Buffer.from(res.data, 'base64'));
      if (state.screenshots.indexOf(relName) < 0) state.screenshots.push(relName);
      metrics.screenshots++;
      saveState();
      log('FULLSHOT ' + relName + ' (' + w + 'x' + h + ') verify=' + JSON.stringify(verify));
    }
  } finally {
    await ctx.send('Emulation.setDeviceMetricsOverride', { width: viewW, height: viewH, deviceScaleFactor: 1, mobile: false }, ctx.sid).catch(function () {});
    await sleep(1000);
    try { await evalFn(ctx, pageScrollTop); } catch (e) {}
    await sleep(300);
  }
  // 像素审计放在视口恢复之后（此时页面仍是同一看板，URL 不变）；解码失败也按 FAIL 计入 checks，不吞掉
  if (shotB64) {
    try { await analyzeScreenshotPng(ctx, relName, shotB64, { full: true, kind: kind }); }
    catch (e) { addCheck({ name: pfx(viewW + 'x' + viewH, (ctx && ctx.currentRole) || 'system', String(relName).replace(/^screenshots\/[0-9]+x[0-9]+-[a-z]+-/, '').replace(/-full\.png$/, '')) + 'full-screenshot-non-blank', ok: false, detail: '全看板截图像素审计异常: ' + String((e && e.message) || e) + '; 截图=' + relName, role: (ctx && ctx.currentRole) || 'system', viewport: viewW + 'x' + viewH, url: BASE_URL, screenshot: relName }); }
  }
  return { ok: !!(verify && verify.ok), relName: relName, width: w, height: h, targetH: targetH, attempts: attempts, detail: JSON.stringify(verify || null), measure: measure };
}
// ---------- screenshot / chrome / login / scenario runner ----------
async function screenshot(ctx, relName) {
  await evalFn(ctx, pageScrollTop).catch(function () {});
  await sleep(300);
  const viewW = (ctx.viewSize && ctx.viewSize.width) || 1366;
  const viewH = (ctx.viewSize && ctx.viewSize.height) || 768;
  // DEF-01 修复（2026-12-28 lead 指示）：不再使用 captureBeyondViewport + clip。
  // Metabase SPA 为内部滚动布局，该组合实测按原始视口截取/整幅白屏（DEF-01）；与 fullScreenshot 一致，直接 fromSurface:true 截当前视口（全看板另走 fullScreenshot 临时扩高视口）。
  const res = await ctx.send('Page.captureScreenshot', { format: 'png', fromSurface: true }, ctx.sid, 40000);
  const buf = Buffer.from(res.data, 'base64');
  const file = path.join(OUT_DIR, relName);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, buf);
  const dims = pngSize(buf);
  if (state.screenshots.indexOf(relName) < 0) state.screenshots.push(relName);
  metrics.screenshots++;
  saveState();
  log('SHOT ' + relName + ' (' + dims.width + 'x' + dims.height + '; fromSurface viewport=' + viewW + 'x' + viewH + ')');
  // 每张截图立即做主内容区非白像素断言（FAIL 也写入 checks，不吞）
  try { await analyzeScreenshotPng(ctx, relName, res.data, { full: false }); }
  catch (e) { addCheck({ name: pfx((ctx && ctx.view) || (viewW + 'x' + viewH), (ctx && ctx.currentRole) || 'system', (ctx && ctx.currentScenario) || 'screenshot') + 'screenshot-non-blank', ok: false, detail: '截图像素审计异常: ' + String((e && e.message) || e) + '; 截图=' + relName, role: (ctx && ctx.currentRole) || 'system', viewport: viewW + 'x' + viewH, url: BASE_URL, screenshot: relName }); }
  return relName;
}
async function launchChrome(view, port) {
  const profileDir = path.join(HOME, 'chrome-profile-qa-' + view.name + '-' + process.pid);
  try { if (fs.existsSync(profileDir)) fs.rmSync(profileDir, { recursive: true, force: true }); } catch (e) {}
  fs.mkdirSync(profileDir, { recursive: true });
  const chromeArgs = ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--disable-background-networking', '--disable-sync', '--remote-debugging-port=' + port, '--user-data-dir=' + profileDir, '--window-size=' + view.width + ',' + view.height, 'about:blank'];
  const proc = spawn(CHROME, chromeArgs, { stdio: 'ignore' });
  let version = null;
  for (let i = 0; i < 80; i++) {
    await sleep(250);
    try {
      const r = await fetch('http://127.0.0.1:' + port + '/json/version');
      if (r.ok) { version = await r.json(); break; }
    } catch (e) {}
    if (proc.exitCode !== null) throw new Error('Chrome exited early, code=' + proc.exitCode);
  }
  if (!version) { try { proc.kill(); } catch (e) {} throw new Error('Chrome DevTools endpoint not ready on port ' + port); }
  return { proc: proc, profileDir: profileDir, wsUrl: version.webSocketDebuggerUrl, version: version.Browser || '' };
}
async function closeChrome(launch) {
  try { spawnSync('taskkill', ['/PID', String(launch.proc.pid), '/T', '/F'], { stdio: 'ignore', timeout: 15000 }); } catch (e) {}
  try { launch.proc.kill(); } catch (e) {}
  if (!KEEP_PROFILE) {
    for (let i = 0; i < 12; i++) {
      try { fs.rmSync(launch.profileDir, { recursive: true, force: true }); break; } catch (e) { await sleep(400); }
    }
  }
}
async function closeMenus(ctx) {
  for (const type of ['keyDown', 'keyUp']) {
    try { await ctx.send('Input.dispatchKeyEvent', { type: type, key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 }, ctx.sid, 5000); } catch (e) {}
  }
  try { await evalFn(ctx, pageClickSafeBlank); } catch (e) {}
  await sleep(450);
}
async function browserLogin(ctx, view, role, creds) {
  const key = view.name + '/' + role + '/login';
  beginCapture(key);
  try {
    // 必须在页面 session 上清 cookie（browser 级无 sessionId 的调用实测无效，会导致下一角色停留在上一角色会话）
    await ctx.send('Network.clearBrowserCookies', {}, ctx.sid, 10000).catch(function () {});
    await ctx.navigate(BASE_URL + '/auth/login');
    try {
      await waitFor(ctx, pageLoginReady, [], 15000, 300);
    } catch (e) {
      // 上一角色会话未清干净时：先访问退出路由并再次清 cookie，再回登录页
      await ctx.navigate(BASE_URL + '/auth/logout').catch(function () {});
      await sleep(1200);
      await ctx.send('Network.clearBrowserCookies', {}, ctx.sid, 10000).catch(function () {});
      await ctx.navigate(BASE_URL + '/auth/login');
      await waitFor(ctx, pageLoginReady, [], 20000, 300);
    }
    await sleep(500);
    await evalFn(ctx, pageFillLogin, [creds.email, creds.password]);
    await sleep(300);
    await evalFn(ctx, pageClickSubmit);
    await waitFor(ctx, pageLoggedIn, [creds.email], 30000, 350);
    await sleep(1200);
    const cur = await evalFn(ctx, pageFetchCurrent, [COLLECTION_ID, SUP_ID]);
    state.session_users = state.session_users || {};
    state.session_users[role] = { email: cur.email, group_ids: cur.group_ids, is_superuser: cur.is_superuser, is_data_analyst: cur.is_data_analyst, collection_can_write: cur.collection_can_write, dashboard_can_write: cur.dashboard_can_write, dashboard_last_used: cur.dashboard_last_used };
    addCheck({ name: pfx(view, role, 'login') + 'authenticated', ok: !!(cur && cur.email === creds.email), detail: '登录成功: ' + cur.email + '; group_ids=' + JSON.stringify(cur.group_ids) + '; is_superuser=' + cur.is_superuser + '; is_data_analyst=' + cur.is_data_analyst + '; collection_can_write=' + cur.collection_can_write + '; dashboard_can_write=' + cur.dashboard_can_write + '; supervisor_last_used=' + JSON.stringify(cur.dashboard_last_used), role: role, viewport: view.name, url: (cur && cur.pathname) || '/', screenshot: '' });
    const d = captureData();
    const an = analyzeCapture(d);
    addCheck({ name: pfx(view, role, 'login') + 'console-clean', ok: an.unexpected.exceptions === 0 && an.unexpected.console === 0 && an.unexpected.log === 0, detail: 'console.error(原始)=' + d.console.length + '（已知良性=' + an.benign.console + '，登录前 /api/user/current 401 探测产生的 "Object" 日志）, exception=' + d.exceptions.length + ', log.error(原始)=' + d.log_errors.length + '（已知良性=' + an.benign.log + '：Metabase CSP inline-handler 日志 / 401·403 资源加载日志）, http>=400=' + d.http_errors.length + '（已知良性=' + an.benign.http + '：' + JSON.stringify(an.benign_http_list) + '）; unexpected: console=' + an.unexpected.console + ', exception=' + an.unexpected.exceptions + ', log=' + an.unexpected.log + ', http=' + an.unexpected.http + (an.unexpected.console ? ' | unexpected console: ' + JSON.stringify(d.console).slice(0, 700) : '') + (an.unexpected.log ? ' | unexpected log: ' + JSON.stringify(d.log_errors).slice(0, 700) : '') + (d.exceptions.length ? ' | exceptions: ' + JSON.stringify(d.exceptions).slice(0, 700) : ''), role: role, viewport: view.name, url: BASE_URL + '/auth/login', screenshot: '' });
  } finally { endCapture(); }
}
async function runScenario(ctx, opts, body) {
  const view = opts.view;
  const role = opts.role;
  const name = opts.name;
  const key = view.name + '/' + role + '/' + name;
  ctx.currentRole = role;
  ctx.currentScenario = name;
  ctx.lastFull = null;
  ctx.currentShot = '';
  beginCapture(key);
  let dom = null;
  let shot = '';
  try {
    if (opts.url) {
      await ctx.navigate(opts.url);
      if (opts.minCards) await waitForDashboard(ctx, opts.minCards, opts.waitForTimeout);
      await sleep(opts.settleMs == null ? 600 : opts.settleMs);
    }
    if (opts.extract !== false) dom = await evalFn(ctx, pageExtractDom);
    if (opts.shot) { shot = await screenshot(ctx, opts.shot); ctx.currentShot = shot; }
    if (opts.full && opts.shot) {
      const fullRel = opts.shot.replace(/\.png$/, '-full.png');
      const fr = await fullScreenshot(ctx, fullRel, opts.fullKind || opts.kind || 'supervisor');
      ctx.lastFull = { kind: opts.fullKind || opts.kind || 'supervisor', scenario: name, targetH: fr.targetH, height: fr.height, ok: !!fr.ok };
      addCheck({ name: pfx(view, role, name) + 'full-page-screenshot', ok: !!fr.ok, detail: '全看板截图 ' + fullRel + ' (' + fr.width + 'x' + fr.height + '，尝试 ' + fr.attempts + ' 次): ' + (fr.ok ? '视口高度临时扩展到内部滚动内容高度并已恢复；' : '截图前 DOM 校验未通过；') + '校验=' + fr.detail + '; 量测=' + JSON.stringify(fr.measure), role: role, viewport: view.name, url: (dom && dom.url) || opts.url || '', screenshot: fr.ok ? fullRel : '' });
    }
    await body({ dom: dom, shot: shot, key: key });
  } catch (err) {
    const msg = sanitize(String((err && err.message) || err));
    addCheck({ name: pfx(view, role, name) + 'scenario-completed', ok: false, detail: '场景执行失败: ' + msg, role: role, viewport: view.name, url: (dom && dom.url) || opts.url || '', screenshot: shot || '' });
    try {
      const base = opts.shot || ('screenshots/' + view.name + '-' + role + '-' + name + '.png');
      const failShot = await screenshot(ctx, base.replace(/\.png$/, '-failed.png'));
      addCheck({ name: pfx(view, role, name) + 'failure-screenshot', ok: false, detail: '失败现场截图: ' + failShot, role: role, viewport: view.name, url: (dom && dom.url) || opts.url || '', screenshot: failShot });
    } catch (e2) {}
  } finally {
    endCapture();
  }
}
async function addHygieneChecks(ctx, view, role, name, dom, shot) {
  const add = makeAdder(view, role, name, dom, shot);
  const d = captureData();
  const an = analyzeCapture(d);
  let scan = { hits: [], textLength: 0 };
  try { scan = await evalFn(ctx, pageScanErrors, [ERROR_PATTERNS]); } catch (e) { scan = { hits: ['scan-error: ' + e.message], textLength: 0 }; }
  add('no-visible-error-text', scan.hits.length === 0, scan.hits.length ? '命中错误文本: ' + scan.hits.join(' | ') : '未命中 ' + ERROR_PATTERNS.length + ' 个错误文本模式（' + ERROR_PATTERNS.join(' / ') + '）; 页面文本长度=' + scan.textLength);
  add('no-uncaught-exception', d.exceptions.length === 0, d.exceptions.length ? d.exceptions.map(function (e) { return (e.text || '') + ' ' + (e.description || ''); }).join(' || ').slice(0, 1600) : '0 个未捕获异常');
  add('console-clean', an.unexpected.console === 0 && an.unexpected.exceptions === 0 && an.unexpected.log === 0, 'console.error(原始)=' + d.console.length + '（已知良性=' + an.benign.console + '）, exception=' + d.exceptions.length + ', log.error(原始)=' + d.log_errors.length + '（已知良性=' + an.benign.log + '：Metabase CSP inline-handler 日志 / 良性 401·403 资源加载日志）, http>=400=' + d.http_errors.length + '（已知良性=' + an.benign.http + '：' + JSON.stringify(an.benign_http_list) + '；网络 4xx 仅记录）; unexpected: console=' + an.unexpected.console + ', exception=' + an.unexpected.exceptions + ', log=' + an.unexpected.log + ', http=' + an.unexpected.http + (an.unexpected.console ? ' | unexpected console: ' + JSON.stringify(d.console).slice(0, 800) : '') + (d.exceptions.length ? ' | exceptions: ' + JSON.stringify(d.exceptions).slice(0, 800) : '') + (an.unexpected.log ? ' | unexpected log: ' + JSON.stringify(d.log_errors).slice(0, 600) : ''));
}

// R2（2026-12-28）：K6 零分母不截断断言 + F0 摘要卡容纳断言。
// 背景：NEW-02 整改后 K1–K6 各为 8x4（K6「首响达标率」显示 "暂无到期样本"），需确认 1366/1920 下不被省略号/裁切；
// F0 加高为 4 行（24x4）后 7 项摘要须完整容纳（无多余纵向滚动、最右「重开次数」值不被卡片右缘裁切）。
function refreshFitHealth() {
  const sf = state.scalar_fit || [];
  const cf = state.card_fit || [];
  const grp = function (rows, kind) {
    const m = {};
    for (const r of rows) {
      const vp = r.viewport || 'unknown';
      if (!m[vp]) m[vp] = { checked: 0, passed: 0, failed: 0, items: [] };
      m[vp].checked++;
      if (r.ok) m[vp].passed++; else m[vp].failed++;
      m[vp].items.push({ kind: kind, check: r.check, scenario: r.scenario, role: r.role, ok: r.ok, detail: r.detail });
    }
    return m;
  };
  state.fit_health = {
    scalar_fit: { total: sf.length, passed: sf.filter(function (r) { return r.ok; }).length, failed: sf.filter(function (r) { return !r.ok; }).length, by_viewport: grp(sf, 'scalar_fit') },
    card_fit: { total: cf.length, passed: cf.filter(function (r) { return r.ok; }).length, failed: cf.filter(function (r) { return !r.ok; }).length, by_viewport: grp(cf, 'card_fit') }
  };
}
async function checkK6Fit(ctx, add, dom, expectedText) {
  const vp = (ctx && ctx.view) || '';
  const role = (ctx && ctx.currentRole) || '';
  const name = (ctx && ctx.currentScenario) || '';
  const shot = (ctx && ctx.currentShot) || '';
  const url = (dom && dom.url) || '';
  const card = findCard(dom, 'supervisor', 'K6');
  const pageText = card && card.scalars.length ? canonCell(card.scalars[0]) : null;
  let fit = null;
  let fitErr = '';
  for (let i = 0; i < 3; i++) {
    try { fit = await evalFn(ctx, pageCardScalarFit, ['K6 首响达标率', 'K6']); } catch (e) { fitErr = String((e && e.message) || e); fit = null; }
    if (fit && fit.ok) break;
    await sleep(500);
  }
  const exp = canonCell(expectedText);
  const fitText = fit && fit.ok ? canonCell(fit.text) : null;
  const fitTextContent = fit && fit.ok ? canonCell(fit.textContent) : null;
  const truncated = (fit && fit.truncated) || [];
  const chainTrunc = (fit && fit.chainTrunc) || [];
  const ellipsisChars = !!(fit && fit.hasEllipsisChar);
  const scalar = fit && fit.scalar ? fit.scalar : null;
  const cardR = fit && fit.card ? fit.card : null;
  const scalarSelfOverflow = scalar ? Math.max(0, scalar.scrollWidth - scalar.clientWidth) : null;
  const ok = pageText === exp && !!fit && !!fit.ok && fitText === exp && fitTextContent === exp && !ellipsisChars && truncated.length === 0 && chainTrunc.length === 0 && !!scalar && scalar.inViewport === true && scalar.withinCardX === true && scalar.withinCardY === true && fit.cardInViewportX === true && scalarSelfOverflow === 0;
  const detail = '页面 K6 文本=' + JSON.stringify(pageText) + '; 预期=' + JSON.stringify(exp) + (fit && fit.ok
    ? '; 标量文本=' + JSON.stringify(fit.text) + '; textContent=' + JSON.stringify(fit.textContent) + '; 含省略号字符=' + ellipsisChars + '; 省略号样式元素=' + (fit.ellipsisStyled || []).length + '; 截断元素=' + JSON.stringify(truncated.slice(0, 4)) + '; 祖先链横向溢出=' + JSON.stringify(chainTrunc.slice(0, 4)) + '; 标量 rect=' + JSON.stringify({ left: scalar.left, right: scalar.right, top: scalar.top, bottom: scalar.bottom, width: scalar.width, height: scalar.height }) + '; 卡片 rect=' + JSON.stringify(cardR) + '; 视口内=' + scalar.inViewport + '; 卡片内X=' + scalar.withinCardX + '; 卡片内Y=' + scalar.withinCardY + '; 标量 scrollWidth/clientWidth=' + scalar.scrollWidth + '/' + scalar.clientWidth + ' (溢出=' + scalarSelfOverflow + 'px), scrollHeight/clientHeight=' + scalar.scrollHeight + '/' + scalar.clientHeight + '; 样式=' + JSON.stringify({ overflowX: scalar.overflowX, overflowY: scalar.overflowY, textOverflow: scalar.textOverflow, whiteSpace: scalar.whiteSpace, fontSize: scalar.fontSize, fontWeight: scalar.fontWeight, lineHeight: scalar.lineHeight }) + '; title 属性=' + JSON.stringify(fit.titleAttr)
    : '; 量测失败=' + JSON.stringify(fitErr || (fit && fit.reason) || 'unknown'));
  const add2 = makeAdder({ name: vp }, role, name, dom, shot);
  add2('K6-no-truncation', ok, detail);
  state.scalar_fit.push({ check: 'K6', scenario: name, role: role, viewport: vp, url: url, ok: ok, expected: exp, page_text: pageText, fit_text: fitText, has_ellipsis_char: ellipsisChars, ellipsis_styled_count: fit && fit.ellipsisStyled ? fit.ellipsisStyled.length : null, truncated: truncated, chain_trunc: chainTrunc, scalar: scalar, card: cardR, self_overflow_px: scalarSelfOverflow, detail: detail.slice(0, 1600) });
  refreshFitHealth();
  saveState();
}
async function checkF0Fit(ctx, add, dom, expectedF0, mode) {
  const vp = (ctx && ctx.view) || '';
  const role = (ctx && ctx.currentRole) || '';
  const name = (ctx && ctx.currentScenario) || '';
  const shot = (ctx && ctx.currentShot) || '';
  const url = (dom && dom.url) || '';
  const card = findCard(dom, 'followup', 'F0');
  const exp = (expectedF0 || []).map(canonCell);
  const f0Rows = (card && card.rows) || [];
  const pageRow = f0Rows.length ? f0Rows[0].map(canonCell) : [];
  const hdr = (card && card.headerCells) || [];
  let fit = null;
  let fitErr = '';
  for (let i = 0; i < 3; i++) {
    try { fit = await evalFn(ctx, pageCardFit, ['F0 清单摘要', 'F0']); } catch (e) { fitErr = String((e && e.message) || e); fit = null; }
    if (fit && fit.ok) break;
    await sleep(500);
  }
  const container = fit && fit.container ? fit.container : null;
  const fitRows = (fit && fit.rows) || [];
  const fitFlat = fitRows.map(function (r) { return r.map(function (c) { return canonCell(c.text); }); });
  const lastCol = (fit && fit.lastColumn) || null;
  const lastCell = lastCol && lastCol.value ? lastCol.value : null;
  const lastHdrText = lastCol ? canonCell(lastCol.text) : '';
  const vScrollables = (fit && fit.vScrollables) || [];
  const vClipped = (fit && fit.vClipped) || [];
  const clippedHeaders = (fit && fit.clippedHeaders) || [];
  const clippedCells = (fit && fit.clippedCells) || [];
  const lastVisible = !!(lastCol && lastCol.header && lastCol.header.visible && lastCol.cells && lastCol.cells.length === 1 && lastCol.cells[0].visible && lastCell && lastCell.visible);
  const rightOk = !!(fit && fit.cardRightVsLastCell != null && fit.cardRightVsLastCell >= 0 && lastCell && container && lastCell.right <= container.contentRight + 1.5);
  const bottomOk = !!(fit && fit.cardBottomVsLastCell != null && fit.cardBottomVsLastCell >= 0);
  const cardInVp = !!(fit && fit.card && fit.card.left >= -1 && fit.card.right <= fit.viewport.w + 1);
  const rowsOk = fitFlat.length === 1 && fitFlat[0].length === 7 && rowsEqual(fitFlat, [exp]) && rowsEqual([pageRow], [exp]);
  const hdrOk = !!(fit && fit.headerTexts && fit.headerTexts.length === 7 && lastHdrText === canonCell('重开次数') && fit.headerTexts.map(canonCell).join('|') === ['期末开放', '超时未响应', '本周新增', '待定', '期初结转', '解决次数', '重开次数'].join('|'));
  const noVScroll = !!container && container.vOverflowPx <= 2 && container.hasVScrollbar === false && vScrollables.length === 0 && vClipped.length === 0;
  const noHScroll = !!container && container.hOverflowPx <= 2 && container.scrollWidth <= container.clientWidth + 2 && clippedHeaders.length === 0 && clippedCells.length === 0;
  const ok = !!fit && !!fit.ok && rowsOk && hdrOk && noVScroll && noHScroll && lastVisible && rightOk && bottomOk && cardInVp;
  const detail = '页面 F0=' + JSON.stringify(pageRow) + '; 预期=' + JSON.stringify(exp) + (fit && fit.ok
    ? '; 表头=' + JSON.stringify(fit.headerTexts) + '; 卡片 rect=' + JSON.stringify(fit.card) + '; 容器=' + JSON.stringify({ testid: container.testid, contentRight: container.contentRight, clientWidth: container.clientWidth, scrollWidth: container.scrollWidth, clientHeight: container.clientHeight, scrollHeight: container.scrollHeight, offsetHeight: container.offsetHeight, hOverflowPx: container.hOverflowPx, vOverflowPx: container.vOverflowPx, hasVScrollbar: container.hasVScrollbar, hasHScrollbar: container.hasHScrollbar, scrollbarGutter: container.scrollbarGutter }) + '; 卡片内纵向可滚动区=' + JSON.stringify(vScrollables) + '; 纵向裁切=' + JSON.stringify(vClipped) + '; 裁切表头=' + JSON.stringify(clippedHeaders) + '; 裁切单元格=' + JSON.stringify(clippedCells) + '; 末列表头=' + JSON.stringify(lastHdrText) + ' 末列值=' + JSON.stringify(lastCell ? lastCell.text : null) + ' 末列可见=' + lastVisible + ' 末列 right=' + (lastCell ? lastCell.right : null) + ' 内容区右=' + (container ? container.contentRight : null) + ' 卡片右缘-末列右=' + fit.cardRightVsLastCell + ' 卡片底-末行底=' + fit.cardBottomVsLastCell + ' 卡片高=' + fit.card.height + ' 列数=' + fit.headerTexts.length + ' 行数=' + fit.rowCount + ' 单元格数=' + fit.cellCount
    : '; 量测失败=' + JSON.stringify(fitErr || (fit && fit.reason) || 'unknown'));
  const add2 = makeAdder({ name: vp }, role, name, dom, shot);
  add2('F0-fit', ok, detail);
  state.card_fit.push({ check: 'F0', mode: mode || '', scenario: name, role: role, viewport: vp, url: url, ok: ok, expected: exp, page_row: pageRow, fit_row: fitFlat.length ? fitFlat[0] : null, headers: fit && fit.headerTexts ? fit.headerTexts : null, container: container, card: fit && fit.card ? fit.card : null, v_scrollables: vScrollables, v_clipped: vClipped, clipped_headers: clippedHeaders, clipped_cells: clippedCells, last_column: lastCol ? { index: lastCol.index, text: lastCol.text, value: lastCell, visible: lastVisible } : null, card_right_vs_last_cell: fit ? fit.cardRightVsLastCell : null, card_bottom_vs_last_cell: fit ? fit.cardBottomVsLastCell : null, detail: detail.slice(0, 1600) });
  refreshFitHealth();
  saveState();
}


// ---------- card-level checks ----------
async function checkKpis(ctx, add, dom, setKey, expectedK, noteText) {
  const labels = ['K1', 'K2', 'K3', 'K4', 'K5', 'K6', 'K7', 'K8'];
  const apiAvail = !!rowsFromApi(setKey, 'K1');
  for (let i = 0; i < 8; i++) {
    const p = labels[i];
    const card = findCard(dom, 'supervisor', p);
    const actual = card && card.scalars.length ? canonCell(card.scalars[0]) : null;
    const apiRow = apiAvail ? rowsFromApi(setKey, p) : null;
    const apiVal = apiRow && apiRow[0] ? canonCell(apiRow[0][0]) : null;
    const exp = canonCell(expectedK[i]);
    const ok = actual !== null && actual === exp && (!apiAvail || (apiVal !== null && apiVal === actual));
    let detail = '页面=' + JSON.stringify(actual) + '; 预期锚点=' + JSON.stringify(exp);
    if (apiAvail) detail += '; admin API=' + JSON.stringify(apiVal);
    if (card) detail += '; 卡片标题=' + JSON.stringify(card.title.slice(0, 50));
    else detail += '; 未找到 ' + p + ' 卡片';
    if (!ok && apiAvail && actual !== null && apiVal !== null && apiVal !== exp && actual === apiVal) detail += '; 注意: 页面与 API 一致但锚点不同，以实际值为准并记为差异';
    if (noteText) detail += '; ' + noteText;
    add(p + '-value', ok, detail);
  }
  // R2：零分母周（K6 显示 "暂无到期样本"）时额外断言文本完整不被省略号/裁切（1366 的 8 列布局 + 1920）。
  if (canonCell(expectedK[5]) === '暂无到期样本') await checkK6Fit(ctx, add, dom, canonCell(expectedK[5]));
}
async function checkS1(ctx, add, dom, setKey, anchors, expectRowCount, noteText) {
  const card = findCard(dom, 'supervisor', 'S1');
  if (!card) { add('S1-table', false, '未找到 S1 卡片'); return; }
  const rows = card.rows || [];
  add('S1-row-count', rows.length === expectRowCount, '页面行数=' + rows.length + '; 预期=' + expectRowCount + '; footer=' + JSON.stringify(card.footer) + '; 行首列=' + JSON.stringify(rows.map(function (r) { return r[0]; })));
  const hdr = (card.headerCells || []).join('|');
  const hdrTokens = ['分组', '期初', '新增', '解决', '重开', '期末', '达标'];
  const missing = hdrTokens.filter(function (t) { return hdr.indexOf(t) < 0; });
  const hdrActual = (card.headerCells || []).map(canonCell);
  const hdrExp = S1_HEADERS.map(canonCell);
  const hdrExact = rowsEqual([hdrActual], [hdrExp]);
  add('S1-header', missing.length === 0 && hdrExact, '表头=' + JSON.stringify(card.headerCells) + (missing.length ? '; 缺少=' + missing.join(',') : '') + '; 期望列(' + S1_HEADERS.length + '列)=' + JSON.stringify(S1_HEADERS) + (hdrExact ? '; 列清单与期望完全一致' : '; 列清单与期望不一致: 实际列数=' + hdrActual.length + ', 期望列数=' + hdrExp.length));
  for (const a of anchors) {
    const row = rows.find(function (r) { return canonCell(r[0]).indexOf(a.label) >= 0; });
    if (!row) { add('S1-row-' + a.label, false, '未找到行: ' + a.label + '; 实际行首列=' + JSON.stringify(rows.map(function (r) { return r[0]; }))); continue; }
    const actualCells = row.slice(1).map(canonCell);
    const expCells = a.cells.map(canonCell);
    const ok = rowsEqual([actualCells], [expCells]);
    const apiRows = rowsFromApi(setKey, 'S1');
    const apiRow = apiRows ? apiRows.find(function (r) { return canonCell(r[0]).indexOf(a.label) >= 0; }) : null;
    const apiCells = apiRow ? apiRow.slice(1).map(canonCell) : null;
    const okFinal = ok && (!apiCells || rowsEqual([apiCells], [expCells]));
    let detail = '行=' + JSON.stringify(row[0]) + '; 页面=' + JSON.stringify(actualCells) + '; 预期=' + JSON.stringify(expCells);
    if (apiCells) detail += '; admin API=' + JSON.stringify(apiCells);
    if (noteText) detail += '; ' + noteText;
    add('S1-row-' + a.label, okFinal, detail);
  }
  const apiRows = rowsFromApi(setKey, 'S1');
  if (apiRows) {
    const eq = rowsEqual(normRows(rows), normRows(apiRows));
    add('S1-page-vs-api', eq, '页面 ' + rows.length + ' 行 vs admin API ' + apiRows.length + ' 行; ' + (eq ? '完全一致' : '页面=' + JSON.stringify(normRows(rows)).slice(0, 900) + '; API=' + JSON.stringify(normRows(apiRows)).slice(0, 900)));
  } else add('S1-page-vs-api', true, 'admin API 对照不可用（--no-api 或该组查询失败），仅校验锚点');
}
async function checkV1(ctx, add, dom, kind, setKey, exp) {
  const card = findCard(dom, kind, 'V1');
  if (!card) { add('V1-version-info', false, '未找到 V1 卡片'); return; }
  const rows = card.rows || [];
  if (!rows.length) { add('V1-version-info', false, 'V1 表无数据行; text=' + (card.text || '').slice(0, 200)); return; }
  const r = rows[0].map(canonCell);
  const fields = [['当前版本', 0, exp.version], ['数据周', 1, exp.week], ['数据截至', 2, exp.cutoff], ['完整性', 3, exp.completeness], ['当前数据截止点', 5, exp.current]];
  const mismatches = [];
  for (const f of fields) { if (r[f[1]] !== canonCell(f[2])) mismatches.push(f[0] + ': 页面=' + JSON.stringify(r[f[1]]) + ' 预期=' + JSON.stringify(canonCell(f[2]))); }
  const publishTimeOk = !!r[4] && /\d{4}-\d{2}-\d{2}/.test(r[4]);
  const apiRows = rowsFromApi(setKey, 'V1');
  let apiNote = '';
  let apiOk = true;
  if (apiRows && apiRows.length) {
    apiOk = rowsEqual(normRows(rows), normRows(apiRows));
    apiNote = '; admin API=' + JSON.stringify(normRows(apiRows)[0] || null) + (apiOk ? '（与页面一致）' : '（与页面不一致）');
  } else apiNote = '; admin API 对照不可用';
  const ok = mismatches.length === 0 && publishTimeOk && apiOk;
  add('V1-version-info', ok, '行=' + JSON.stringify(r) + '; 表头=' + JSON.stringify(card.headerCells) + (mismatches.length ? '; 不符: ' + mismatches.join(' | ') : '') + (publishTimeOk ? '' : '; 快照发布时间缺失/格式异常') + apiNote + '; footer=' + JSON.stringify(card.footer));
}
async function checkTrends(ctx, add, dom, mode) {
  const errRe = /显示此图表时出现问题|There was a problem displaying this chart|An error occurred|无法显示/;
  const is0601 = mode === '0601';
  const isEmpty = mode === 'empty';
  const defs = [
    { name: 'T1-trend-rendered', prefix: 'T1', tokens: isEmpty ? [] : (is0601 ? ['新增工单', '期末积压', '周起始'] : ['新增', '积压']) },
    { name: 'T2-trend-rendered', prefix: 'T2', tokens: isEmpty ? [] : (is0601 ? ['首响达标率', '66.67'] : ['首响达标率']) }
  ];
  for (const d of defs) {
    const card = findCard(dom, 'supervisor', d.prefix);
    if (!card) { add(d.name, false, '未找到 ' + d.prefix + ' 卡片'); continue; }
    const viz = (card.svg || 0) + (card.canvas || 0);
    const text = card.text || '';
    const missing = d.tokens.filter(function (t) { return text.indexOf(t) < 0; });
    const errHit = errRe.test(text);
    let ok;
    let detail;
    if (isEmpty) {
      const emptyText = text.indexOf('所有数据点都超出范围') >= 0;
      ok = viz > 0 && emptyText && !errHit;
      detail = 'svg=' + card.svg + ', canvas=' + card.canvas + '; 空态文本=' + (emptyText ? '含"所有数据点都超出范围"' : '未含"所有数据点都超出范围"');
    } else {
      ok = viz > 0 && missing.length === 0 && !errHit;
      detail = 'svg=' + card.svg + ', canvas=' + card.canvas + '; 关键词缺失=' + (missing.length ? missing.join(',') : '无') + '; 文本长度=' + text.length;
    }
    if (errHit) detail += '; 命中图表错误文本';
    detail += '; 文本片段=' + JSON.stringify(text.slice(0, 260));
    add(d.name, ok, detail);
  }
}
async function checkFollowupTables(ctx, add, dom, setKey, mode, expected) {
  const f0 = findCard(dom, 'followup', 'F0');
  if (!f0) add('F0-summary', false, '未找到 F0 卡片');
  else {
    const rows = f0.rows || [];
    const hdrTokens = ['期末开放', '超时未响应', '本周新增', '待定', '期初结转', '解决次数', '重开次数'];
    const hdr = (f0.headerCells || []).join('|');
    const missing = hdrTokens.filter(function (t) { return hdr.indexOf(t) < 0; });
    const exp = expected.f0.map(canonCell);
    const actual = rows.length ? rows[0].map(canonCell) : [];
    const apiRows = rowsFromApi(setKey, 'F0');
    const apiCells = apiRows && apiRows.length ? apiRows[0].map(canonCell) : null;
    const ok = rows.length === 1 && rowsEqual([actual], [exp]) && missing.length === 0 && (!apiCells || rowsEqual([apiCells], [exp]));
    add('F0-summary', ok, '表头=' + JSON.stringify(f0.headerCells) + (missing.length ? '; 缺列=' + missing.join(',') : '') + '; 页面=' + JSON.stringify(actual) + '; 预期=' + JSON.stringify(exp) + (apiCells ? '; admin API=' + JSON.stringify(apiCells) : '') + '; footer=' + JSON.stringify(f0.footer));
    // R2：F0 加高为 4 行后 7 项摘要完整容纳（无多余纵向滚动、最右「重开次数」值不被裁切、无横向溢出）。
    await checkF0Fit(ctx, add, dom, expected.f0, mode);
  }
  for (const spec of expected.tables) {
    const card = findCard(dom, 'followup', spec.prefix);
    if (!card) { add(spec.prefix + '-table', false, '未找到 ' + spec.prefix + ' 卡片'); continue; }
    const rows = card.rows || [];
    const apiRows = rowsFromApi(setKey, spec.prefix);
    const apiCols = colsFromApi(setKey, spec.prefix);
    const normPage = normRows(rows);
    const normApi = apiRows ? normRows(apiRows) : null;
    const parts = ['页面行数=' + rows.length, 'footer=' + JSON.stringify(card.footer), '表头=' + JSON.stringify(card.headerCells).slice(0, 240), '页面前两列=' + JSON.stringify(rows.map(function (r) { return r.slice(0, 2); })).slice(0, 500)];
    let ok = true;
    if (spec.expectedCols && spec.expectedCols.length) {
      const hdrActual = (card.headerCells || []).map(canonCell);
      const hdrExp = spec.expectedCols.map(canonCell);
      const hdrOk = rowsEqual([hdrActual], [hdrExp]);
      ok = ok && hdrOk;
      parts.push('期望列(' + spec.expectedCols.length + '列)=' + JSON.stringify(spec.expectedCols) + (hdrOk ? '; 列清单完全一致' : '; 列清单不一致: 实际列数=' + hdrActual.length + ' 实际=' + JSON.stringify(card.headerCells)));
    }
    if (spec.expectRows !== undefined) { ok = ok && rows.length === spec.expectRows; parts.push('预期行数=' + spec.expectRows); }
    if (spec.empty) {
      const emptyTextOk = /无结果|暂无记录|暂无数据/.test(card.text || '');
      ok = ok && rows.length === 0 && emptyTextOk;
      parts.push('空态文本=' + (emptyTextOk ? '含"无结果/暂无记录"' : '未含空态文本'));
    }
    if (spec.tokens && spec.tokens.length) {
      const flat = rows.map(function (r) { return r.map(canonCell).join(' '); }).join(' || ');
      const missing = spec.tokens.filter(function (t) { return flat.indexOf(t) < 0; });
      ok = ok && missing.length === 0;
      parts.push('关键词缺失=' + (missing.length ? missing.join(',') : '无'));
    }
    if (spec.expectPairs) {
      for (const pair of spec.expectPairs) {
        const hit = rows.some(function (r) { const flat = r.map(canonCell).join(' '); return pair.every(function (t) { return flat.indexOf(t) >= 0; }); });
        if (!hit) { ok = false; parts.push('缺少行组合=' + pair.join('+')); }
      }
    }
    // R2：F7 首行文案断言——动作列 must 含「初始发布 -> v1」且恰 1 行、全表不得出现 "v-" 占位、首行仍为最新 PUBLISH v2 -> v3。
    if (spec.forbidTokens && spec.forbidTokens.length) {
      const flatAll = rows.map(function (r) { return r.map(canonCell).join(' '); }).join(' || ');
      const hit = spec.forbidTokens.filter(function (t) { return flatAll.indexOf(t) >= 0; });
      ok = ok && hit.length === 0;
      parts.push('禁止词=' + JSON.stringify(spec.forbidTokens) + (hit.length ? '; 命中禁止词=' + JSON.stringify(hit) : '; 未命中'));
    }
    if (spec.initialPublish) {
      const ip = spec.initialPublish;
      const hdrArr = (card.headerCells || []).map(canonCell);
      const actionCol = hdrArr.indexOf(canonCell(ip.actionCol || '动作'));
      const col = actionCol >= 0 ? actionCol : 1;
      const curCol = hdrArr.indexOf(canonCell('当前指针'));
      const acts = rows.map(function (r) { return canonCell(r[col] === undefined ? '' : r[col]); });
      const curs = rows.map(function (r) { return curCol >= 0 ? canonCell(r[curCol] === undefined ? '' : r[curCol]) : null; });
      const initRows = [];
      acts.forEach(function (t, i) { if (t.indexOf(ip.contains) >= 0 && t.indexOf(ip.target) >= 0) initRows.push({ i: i, action: t, pointer: curs[i] }); });
      const vMinusActs = acts.filter(function (t) { return t.indexOf('v-') >= 0; });
      const firstRowOk = !ip.firstRowContains || (acts.length > 0 && acts[0].indexOf(ip.firstRowContains) >= 0);
      const countOk = initRows.length === ip.exactly;
      const pointerOk = curCol < 0 || (curs.length > 0 && curs[0] === '是' && initRows.length === 1 && initRows[0].pointer === '否');
      const rowOk = countOk && firstRowOk && vMinusActs.length === 0 && pointerOk;
      ok = ok && rowOk;
      parts.push('动作列=' + JSON.stringify(ip.actionCol || '动作') + '(列' + col + '); 全部动作=' + JSON.stringify(acts) + '; 含"' + ip.contains + '"且含"' + ip.target + '"行=' + JSON.stringify(initRows) + '（期望 ' + ip.exactly + ' 行）; 首行含"' + ip.firstRowContains + '"=' + firstRowOk + '; 含"v-"动作=' + JSON.stringify(vMinusActs) + '; 当前指针=' + JSON.stringify(curs) + '（首行应为"是"、初始发布行应为"否"）=' + pointerOk);
    }
    if (normApi && normApi.length && apiCols && apiCols.length) {
      // 以表头名映射逐格对照：gridcell 提取保证 null 单元格占位；半宽卡片(table.columns 未固定)存在客户端横向列虚拟化，
      // 初始只渲染可见列，需把 table-scroll-container 滚到最右再提取右侧列，按表头名合并后覆盖 API 全部列。
      const names = cardNames('followup');
      const cardName = names.find(function (n) { return n === spec.prefix || n.indexOf(spec.prefix + ' ') === 0; }) || names.find(function (n) { return n.indexOf(spec.prefix) === 0; }) || spec.prefix;
      const maps = normApi.map(function () { return {}; });
      // 表头名→API 列名映射：显示列标题可能被 visualization_settings.column_settings 缩短（API 列名/行序不变），
      // 若表头与 API 列名不能逐字匹配，则按列序对齐（左快照=前缀列，右快照=后缀列；列虚拟化时左右快照有重叠）。
      const apiColNames = apiCols.map(canonCell);
      const addSnap = function (snap, side) {
        if (!snap) return;
        const hdr = (snap.headerCells || []).map(canonCell);
        if (!hdr.length) return;
        const byName = hdr.map(function (h) { return apiColNames.indexOf(h); });
        const nameMatched = byName.filter(function (i) { return i >= 0; }).length;
        const useName = nameMatched === hdr.length;
        const offset = side === 'right' ? Math.max(0, apiColNames.length - hdr.length) : 0;
        (snap.rows || []).forEach(function (r, i) {
          if (!maps[i]) maps[i] = {};
          hdr.forEach(function (h, j) {
            const ai = useName ? byName[j] : (offset + j);
            if (ai < 0 || ai >= apiColNames.length) return;
            const col = apiColNames[ai];
            if (maps[i][col] === undefined) maps[i][col] = canonCell(r[j] === undefined ? '' : r[j]);
          });
        });
      };
      addSnap({ headerCells: card.headerCells, rows: rows }, 'left');
      const renderedLeft = (card.headerCells || []).length;
      let scrolled = false;
      let scrollInfo = null;
      if (renderedLeft < apiCols.length) {
        scrollInfo = await evalFn(ctx, pageScrollCardTable, [cardName, true]);
        if (scrollInfo && scrollInfo.ok) {
          await sleep(900);
          const snap2 = await evalFn(ctx, pageCardTableSnapshot, [cardName]);
          addSnap(snap2, 'right');
          scrolled = true;
          await evalFn(ctx, pageScrollCardTable, [cardName, false]);
          await sleep(400);
        }
      }
      let checked = 0;
      const mismatches = [];
      const missingCols = [];
      if (rows.length !== normApi.length) mismatches.push('行数 页面=' + rows.length + ' API=' + normApi.length);
      for (let i = 0; i < normApi.length; i++) {
        for (let j = 0; j < apiCols.length; j++) {
          const col = apiColNames[j];
          const pageVal = maps[i] ? maps[i][col] : undefined;
          if (pageVal === undefined) { if (missingCols.indexOf(col) < 0) missingCols.push(col); continue; }
          checked++;
          if (pageVal !== normApi[i][j]) mismatches.push('r' + i + '.' + col + ' 页面=' + JSON.stringify(pageVal) + ' API=' + JSON.stringify(normApi[i][j]));
        }
      }
      const fullCoverage = missingCols.length === 0;
      const eq = mismatches.length === 0 && fullCoverage;
      // lead 2026-12-28 指示：右侧列属横向滚动区域；若自动滚动补抓未成功，但行数/已渲染格全一致，按 PASS 记录并注明未覆盖列名。
      const partialOk = !scrolled && rows.length === normApi.length && mismatches.length === 0 && renderedLeft > 0 && checked > 0;
      ok = ok && (eq || partialOk);
      parts.push('API 对照: ' + normApi.length + ' 行 × ' + apiCols.length + ' 列; 页面初始渲染 ' + renderedLeft + ' 列' + (renderedLeft < apiCols.length ? '; 横向滚动补抓=' + JSON.stringify(scrollInfo) + (scrolled ? '（半宽卡片列虚拟化，已滚动到最右补抓右侧列并按表头名合并）' : '（未成功补抓，cardName=' + JSON.stringify(cardName) + '）') : '') + '; 逐格核对=' + checked + ' 格, 不一致=' + mismatches.length + (mismatches.length ? ': ' + mismatches.slice(0, 8).join(' | ') : '') + (fullCoverage ? '' : '; 未覆盖列=' + missingCols.join(',')) + (eq ? '; 页面与 admin API 全列逐格一致' : (partialOk ? '; 行数/已渲染列与 admin API 完全一致，未渲染列属横向滚动区域（非数据缺失）' : '')));
    } else if (normApi) {
      const eq = rowsEqual(normPage, normApi);
      ok = ok && eq;
      parts.push('admin API=' + normApi.length + ' 行' + (eq ? '，页面与 API 完全一致' : '，页面与 API 不一致; API行=' + JSON.stringify(normApi).slice(0, 700)));
    } else parts.push('admin API 对照不可用');
    if (spec.expectRows !== undefined && rows.length === spec.expectRows && card.footer) {
      if (card.footer.indexOf(rows.length + ' 行') < 0) { ok = false; parts.push('footer 与行数不符'); }
    }
    add(spec.prefix + '-table', ok, parts.join('; '));
  }
}
// ---------- DEF-05 1366 布局断言（2026-12-28）----------
// 目的：1366x768 下 S1 末列「首响达标率」与 F2 关键列「是否超时未响应/是否待定」完整可见且不被裁切；
// F3–F6 改为全宽堆叠后无横向滚动、无表头/单元格被容器裁切；同时把每张表的 clientWidth/scrollWidth/末列 right 落盘供调标题。
// 判定口径：表头/单元格矩形完整落在 table-scroll-container 可视区（left/right 边界 ±1.5px 容差）；
// 「无横向滚动」= scrollWidth <= clientWidth + 2；关键列还要求列头与每行单元格均可见；S1/F2 末列必须是关键列。
const LAYOUT_SPEC = {
  supervisor: [
    { prefix: 'S1', title: 'S1 站点/团队守恒校验表', needNoHScroll: true, keyRe: /达标率|首响达标/, requireLastKey: true, desc: '无横向滚动 + 末列「首响达标率」表头与每行单元格完整可见' }
  ],
  followup: [
    // lead 2026-12-28 批准：F0/V1/F1/F7 一并纳入（全宽无横向滚动 + 全部列表头/单元格完整可见 = 无列/格裁切）
    { prefix: 'F0', title: 'F0 清单摘要', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'V1', title: 'V1 数据截至与发布版本', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'F1', title: 'F1 超时未响应清单', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'F2', title: 'F2 期末开放工单', needNoHScroll: true, keyRe: /超时未响应|待定/, requireLastKey: true, desc: '全宽无横向滚动 + 关键列「是否超时未响应/是否待定」（含末列）表头与每行单元格完整可见' },
    { prefix: 'F3', title: 'F3 本周新增明细', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'F4', title: 'F4 本周解决与重开明细', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'F5', title: 'F5 期初结转明细', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'F6', title: 'F6 待定工单（未到期）', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' },
    { prefix: 'F7', title: 'F7 发布与版本记录', needNoHScroll: true, keyRe: null, requireLastKey: false, desc: '全宽无横向滚动、全部列可见、无列/格裁切' }
  ]
};
function refreshLayoutHealth() {
  const rows = state.table_layout || [];
  const viewports = {};
  for (const r of rows) {
    // full 阶段的 viewport 标签带高度（如 '1366x768@full(1542)'），归并到 '<视口>@full' 组，便于按视口汇总
    const vp = r.full ? (String(r.base_viewport || r.viewport || 'unknown').split('@')[0] + '@full') : (r.viewport || 'unknown');
    if (!viewports[vp]) viewports[vp] = { viewport: vp, tables: 0, passed: 0, failed: 0, items: [] };
    viewports[vp].tables++;
    if (r.check_ok) viewports[vp].passed++; else viewports[vp].failed++;
    viewports[vp].items.push({ table: r.table, ok: !!r.check_ok, full: !!r.full, full_height: r.full_height || null, client_width: r.container ? r.container.clientWidth : null, scroll_width: r.container ? r.container.scrollWidth : null, overflow_x: r.container ? r.container.overflowX : null, last_column: r.lastColumn ? r.lastColumn.text : null, last_column_right: r.lastColumn ? r.lastColumn.right : null, content_right: r.container ? r.container.contentRight : null, container_right: r.container ? r.container.right : null, clipped_headers: r.clippedHeaders, clipped_cells: (r.clippedCells || []).length });
  }
  state.layout_health = { measured: rows.length, assert_viewports: ['1366x768', '1920x1080'], tolerance_px: 1.5, hscroll_tolerance_px: 2, viewports: viewports };
}
async function checkTableLayoutPass(ctx, add, view, role, name, dom, shot, kind, setKey, viewportLabel, phase, fullH) {
  const specs = LAYOUT_SPEC[kind] || [];
  for (const spec of specs) {
    const names = cardNames(kind);
    const cardName = names.find(function (n) { return n === spec.prefix || n.indexOf(spec.prefix + ' ') === 0; }) || names.find(function (n) { return n.indexOf(spec.prefix) === 0; }) || '';
    let lay = null;
    try { lay = await evalFn(ctx, pageCardTableLayout, [spec.prefix, cardName]); } catch (e) { lay = { ok: false, reason: 'eval error: ' + String((e && e.message) || e) }; }
    const apiCols = colsFromApi(setKey, spec.prefix) || [];
    const checkName = spec.prefix + '-table-layout' + (phase === 'full' ? '-full' : '');
    if (!lay || !lay.ok) {
      const ent = { table: spec.prefix, title: spec.title, viewport: viewportLabel, base_viewport: view.name, role: role, scenario: name, url: dom && dom.url ? dom.url : '', measured_at: new Date().toISOString(), ok: false, check_ok: false, full: phase === 'full', full_height: phase === 'full' ? fullH : null, reason: (lay && lay.reason) || 'no layout data', api_cols: apiCols, clippedHeaders: [], clippedCells: [], defects: ['layout not readable'] };
      state.table_layout = state.table_layout || []; state.table_layout.push(ent); refreshLayoutHealth(); saveState();
      add(checkName, false, '未能读取 ' + spec.prefix + ' 布局: ' + JSON.stringify(lay) + '; 卡片名=' + JSON.stringify(cardName) + '; url=' + ((dom && dom.url) || ''));
      continue;
    }
    const headers = lay.headerTexts || [];
    const lastIdx = headers.length - 1;
    const keyIdx = [];
    if (spec.keyRe) headers.forEach(function (h, j) { if (spec.keyRe.test(h)) keyIdx.push(j); });
    const defects = [];
    if (!headers.length) defects.push('未渲染任何表头');
    if (spec.needNoHScroll && lay.container && lay.container.overflowX > 2) defects.push('存在横向滚动: scrollWidth=' + lay.container.scrollWidth + ' > clientWidth=' + lay.container.clientWidth + ' (+' + lay.container.overflowX + 'px)');
    if ((lay.clippedHeaders || []).length) defects.push('表头被裁切: ' + JSON.stringify(lay.clippedHeaders));
    if ((lay.clippedCells || []).length) defects.push('单元格被裁切: ' + JSON.stringify(lay.clippedCells.slice(0, 12)) + ((lay.clippedCells || []).length > 12 ? ' …共' + lay.clippedCells.length + '格' : ''));
    if (spec.keyRe) {
      if (!keyIdx.length) defects.push('未找到关键列（匹配 ' + String(spec.keyRe) + '）; 实际表头=' + JSON.stringify(headers));
      for (const j of keyIdx) {
        const ce = lay.columnExtents[j];
        if (!ce || !ce.visible) defects.push('关键列「' + headers[j] + '」未完整可见: 列范围 left=' + (ce && ce.left) + ' right=' + (ce && ce.right) + '; 内容区=' + (lay.container.contentLeft != null ? lay.container.contentLeft : lay.container.left) + '..' + (lay.container.contentRight != null ? lay.container.contentRight : lay.container.right) + '; 表头可见=' + (ce && ce.headerVisible) + ', 单元格全可见=' + (ce && ce.cellsAllVisible));
      }
      if (spec.requireLastKey) {
        if (lastIdx < 0 || !spec.keyRe.test(headers[lastIdx] || '')) defects.push('末列表头「' + (lastIdx >= 0 ? headers[lastIdx] : '') + '」不是关键列（应匹配 ' + String(spec.keyRe) + '）; 全部表头=' + JSON.stringify(headers));
        else { const lc = lay.lastColumn; if (!lc || !lc.visible) defects.push('末列「' + headers[lastIdx] + '」未完整可见: right=' + (lc && lc.right) + ' vs 内容区 right=' + (lay.container.contentRight != null ? lay.container.contentRight : lay.container.right) + ' 或表头/单元格被裁切（headerVisible=' + (lc && lc.headerVisible) + ', cellsAllVisible=' + (lc && lc.cellsAllVisible) + '）'); }
      }
    }
    if (apiCols.length && headers.length !== apiCols.length) defects.push('页面渲染列数=' + headers.length + ' ≠ API 列数=' + apiCols.length + '（可能列被隐藏/未渲染）');
    if (lay.doc && lay.doc.overflowX > 2) defects.push('页面级横向溢出: documentElement.scrollWidth=' + lay.doc.scrollWidth + ' > clientWidth=' + lay.doc.clientWidth);
    const lc = lay.lastColumn || null;
    const ok = defects.length === 0;
    const ent = {
      table: spec.prefix, title: spec.title, viewport: viewportLabel, base_viewport: view.name, role: role, scenario: name, url: (dom && dom.url) || '', measured_at: new Date().toISOString(),
      ok: ok, check_ok: ok, full: phase === 'full', full_height: phase === 'full' ? fullH : null, desc: spec.desc, api_cols: apiCols,
      card: lay.card, doc: lay.doc, container: lay.container,
      headers: headers, clippedHeaders: lay.clippedHeaders, clippedCells: lay.clippedCells,
      rowCount: lay.rowCount, cellCount: lay.cellCount, colCounts: lay.colCounts,
      lastColumn: lc ? { index: lc.index, text: lc.text, left: lc.left, right: lc.right, headerVisible: lc.headerVisible, cellsAllVisible: lc.cellsAllVisible, visible: lc.visible, content_right: lay.container.contentRight != null ? lay.container.contentRight : lay.container.right, right_gap_to_content: Math.round(((lay.container.contentRight != null ? lay.container.contentRight : lay.container.right) - lc.right) * 10) / 10, container_rect_right: lay.container.right } : null,
      keyColumns: keyIdx.map(function (j) { const ce = lay.columnExtents[j]; return { index: j, text: headers[j], left: ce.left, right: ce.right, headerVisible: ce.headerVisible, cellsAllVisible: ce.cellsAllVisible, visible: ce.visible, content_right: lay.container.contentRight != null ? lay.container.contentRight : lay.container.right, right_gap_to_content: Math.round(((lay.container.contentRight != null ? lay.container.contentRight : lay.container.right) - ce.right) * 10) / 10, container_rect_right: lay.container.right }; }),
      columnExtents: lay.columnExtents,
      defects: defects
    };
    state.table_layout = state.table_layout || []; state.table_layout.push(ent); refreshLayoutHealth(); saveState();
    const detail = '视口=' + viewportLabel + '（DEF-05 断言' + (phase === 'full' ? '，-full 临时扩高状态' : '') + '）; 表头(' + headers.length + '列)=' + JSON.stringify(headers) + (apiCols.length ? '; API列数=' + apiCols.length : '') + '; 容器[table-scroll-container] contentLeft=' + (lay.container.contentLeft != null ? lay.container.contentLeft : lay.container.left) + ', contentRight=' + (lay.container.contentRight != null ? lay.container.contentRight : lay.container.right) + ' (rect.right=' + lay.container.right + ', gutter=' + lay.container.gutter + '), clientWidth=' + lay.container.clientWidth + ', scrollWidth=' + lay.container.scrollWidth + ', overflowX=' + lay.container.overflowX + '; 卡片宽=' + lay.card.width + '; 末列=' + JSON.stringify(lc ? { text: lc.text, left: lc.left, right: lc.right, headerVisible: lc.headerVisible, cellsAllVisible: lc.cellsAllVisible } : null) + '; 关键列=' + JSON.stringify(ent.keyColumns.map(function (k) { return { text: k.text, right: k.right, visible: k.visible }; })) + '; 行数=' + lay.rowCount + ', 单元格数=' + lay.cellCount + '; 页面级横向溢出=' + (lay.doc ? lay.doc.overflowX : 'n/a') + 'px; 裁切表头=' + ((lay.clippedHeaders || []).length ? JSON.stringify(lay.clippedHeaders) : '无') + '; 裁切单元格=' + ((lay.clippedCells || []).length ? lay.clippedCells.length + '格 ' + JSON.stringify(lay.clippedCells.slice(0, 8)) : '无') + (defects.length ? '; 不合格: ' + defects.join(' | ') : '; 符合：' + spec.desc);
    add(checkName, ok, detail);
  }
}
// 两阶段断言：① 当前视口（1366x768 / 1920x1080）；② 若本场景刚做过 -full 全看板截图（视口临时扩到内容高，页面滚动条可能消失 → 卡片变宽 15px），再按同一 LAYOUT_SPEC 断言一次。
async function checkTableLayout(ctx, add, view, role, name, dom, shot, kind, setKey) {
  await checkTableLayoutPass(ctx, add, view, role, name, dom, shot, kind, setKey, view.name, 'normal', null);
  const full = ctx.lastFull;
  const viewW = (ctx.viewSize && ctx.viewSize.width) || 1366;
  const viewH = (ctx.viewSize && ctx.viewSize.height) || 768;
  if (full && full.kind === kind && full.targetH && full.targetH > viewH) {
    const fh = Math.ceil(full.targetH);
    try {
      await ctx.send('Emulation.setDeviceMetricsOverride', { width: viewW, height: fh, deviceScaleFactor: 1, mobile: false }, ctx.sid);
      await sleep(2000);
      await checkTableLayoutPass(ctx, add, view, role, name, dom, shot, kind, setKey, view.name + '@full(' + fh + ')', 'full', fh);
    } finally {
      await ctx.send('Emulation.setDeviceMetricsOverride', { width: viewW, height: viewH, deviceScaleFactor: 1, mobile: false }, ctx.sid).catch(function () {});
      await sleep(1000);
      try { await evalFn(ctx, pageScrollTop); } catch (e) {}
    }
  }
  refreshLayoutHealth();
}
async function clickScalarAndWait(ctx, prefix, followupId, supervisorId) {
  const info = await evalFn(ctx, pageLocateScalar, [prefix]);
  if (!info.ok) return { ok: false, method: 'none', error: info.reason };
  await sleep(500);
  const info2 = await evalFn(ctx, pageLocateScalar, [prefix]);
  if (!info2.ok) return { ok: false, method: 'none', error: info2.reason };
  await ctx.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: info2.x, y: info2.y, button: 'none' }, ctx.sid);
  await sleep(120);
  await ctx.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: info2.x, y: info2.y, button: 'left', buttons: 1, clickCount: 1 }, ctx.sid);
  await sleep(80);
  await ctx.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: info2.x, y: info2.y, button: 'left', buttons: 0, clickCount: 1 }, ctx.sid);
  let method = 'cdp-mouse-trusted';
  let moved = false;
  for (let i = 0; i < 30; i++) {
    await sleep(300);
    const p = await evalFn(ctx, pagePathname);
    if (p.indexOf('/dashboard/' + followupId) >= 0) { moved = true; break; }
  }
  if (!moved) {
    await evalFn(ctx, pageJsClickScalar, [prefix]);
    method = 'js-click-fallback';
    for (let i = 0; i < 30; i++) {
      await sleep(300);
      const p = await evalFn(ctx, pagePathname);
      if (p.indexOf('/dashboard/' + followupId) >= 0) { moved = true; break; }
    }
  }
  if (!moved) return { ok: false, method: method, error: '点击后未跳转到 /dashboard/' + followupId + '（当前 ' + (await evalFn(ctx, pagePathname)) + '）', text: info2.text };
  await waitFor(ctx, pagePathIncludes, ['/dashboard/' + followupId], 20000, 300);
  await waitForDashboard(ctx, 9);
  return { ok: true, method: method, x: info2.x, y: info2.y, text: info2.text };
}
// ---------- scenario builders ----------
let SUP_ID = 12;
let FU_ID = 13;
let COLLECTION_ID = 5;
function shotName(view, role, name) { return 'screenshots/' + view.name + '-' + role + '-' + name + '.png'; }

function editWriteControls(dom) {
  // 真实写入口（编辑/保存/新增/删除/复制/移动）。排除修订历史提示按钮 revision-history-button（"由 X 于 ... 编辑" 是历史版本入口，非编辑控件）。
  const hits = [];
  const excludedRev = [];
  (dom.buttons || []).forEach(function (b) {
    if (!b.visible) return;
    const txt = String(b.text || '').trim();
    const aria = String(b.aria || '').trim();
    const testid = String(b.testid || '');
    if (testid === 'revision-history-button' || /^由\s*.+?\s*于\s*.+?\s*编辑$/.test(txt)) { excludedRev.push({ text: b.text, aria: b.aria, testid: b.testid }); return; }
    // 看板工具栏"更多选项"按钮：aria-label 为 Metabase 固定文案"移动、移至回收站等…"；实测 viewer 点开菜单仅含 重置所有筛选器/进入全屏/自动刷新/事件/复制 等只读动作（另有 toolbar-overflow-menu-readonly 检查），非写入口 → 排除
    if (testid === 'toolbar-button' && /移动、移至回收站/.test(aria)) { excludedRev.push({ text: b.text, aria: b.aria, testid: b.testid, kind: 'dashboard-overflow-menu' }); return; }
    if (/编辑|保存|新增|添加卡片|删除|复制|移动|Edit|Save|Add a card|Delete|Duplicate|Move/i.test(txt + ' ' + aria)) hits.push({ text: b.text, aria: b.aria, testid: b.testid });
  });
  return { hits: hits, excludedRev: excludedRev };
}
async function checkViewerReadOnly(ctx, view, role, name, dom, shot, add) {
  const ew = editWriteControls(dom);
  add('no-edit-save-buttons', !dom.editDashboard && ew.hits.length === 0, 'EDIT_DASHBOARD=' + dom.editDashboard + '; 真实写入口(编辑/保存/新增/删除/复制/移动)=' + JSON.stringify(ew.hits) + '; 已排除的非写入口钮(revision-history-button 修订历史提示 / toolbar-button 看板工具栏更多选项)=' + JSON.stringify(ew.excludedRev) + '; 说明：页面仅存在"由 运营 管理员 于 ... 编辑"的修订历史提示按钮与工具栏只读更多选项，不提供编辑/保存能力；无编辑/保存/新建仪表板控件');
  const newBtns = dom.buttons.filter(function (b) { return b.visible && /^(新建|New|创建)/.test((b.text || b.aria || '').trim()); });
  await waitFor(ctx, pageDashcardMenuCount, [], 8000, 300).catch(function () {});
  const menuClicked = await evalFn(ctx, pageClickDashcardMenu, [0]);
  await sleep(900);
  const menuTexts = await evalFn(ctx, pageOpenMenus);
  await closeMenus(ctx);
  const menuAll = menuTexts.join('\n');
  add('dashcard-menu-readonly', menuClicked.ok && menuAll.indexOf('下载结果') >= 0 && !/编辑问题|移动|复制|删除|Edit|Move|Duplicate|Delete/i.test(menuAll), 'dashcard-menu 数量=' + menuClicked.count + '; 菜单文本=' + JSON.stringify(menuAll.slice(0, 500)) + '; 期望仅"下载结果"，无编辑/移动/复制/删除');
  const tbClicked = await evalFn(ctx, pageClickButtonByAria, ['移动、移至回收站等…']);
  await sleep(900);
  const tbMenus = await evalFn(ctx, pageOpenMenus);
  await closeMenus(ctx);
  const tbAll = tbMenus.join('\n');
  add('toolbar-overflow-menu-readonly', tbClicked.ok && /进入全屏/.test(tbAll) && /自动刷新/.test(tbAll) && !/编辑|保存|移动至|回收站|删除|重命名|Edit|Save|Move|Trash|Delete/i.test(tbAll), '看板工具栏更多选项按钮（aria="移动、移至回收站等…"，Metabase 固定文案）：点击=' + JSON.stringify(tbClicked) + '; 菜单文本=' + JSON.stringify(tbAll.slice(0, 400)) + '; 仅含只读动作（重置筛选器/进入全屏/自动刷新/事件/复制），无编辑/移动/回收站/保存项');
  const clickedNew = await evalFn(ctx, pageClickButtonByAria, ['新建']);
  await sleep(900);
  const newMenu = await evalFn(ctx, pageOpenMenus);
  await closeMenus(ctx);
  const nm = newMenu.join('\n');
  if (!clickedNew.ok) add('new-button-scope', true, '页面未出现 aria/text="新建" 的按钮（符合严格无新建预期）；可见"新建/创建"按钮=' + JSON.stringify(newBtns.map(function (b) { return { text: b.text, aria: b.aria }; })));
  else add('new-button-scope', /仪表板/.test(nm) && /文档/.test(nm) && !/集合|Collection|数据库|SQL|设置|管理员|Admin/i.test(nm), '可见"新建"按钮=' + JSON.stringify(newBtns.map(function (b) { return { text: b.text, aria: b.aria }; })) + '; 点击后菜单=' + JSON.stringify(nm.slice(0, 300)) + '; 说明：全局导航存在"新建"按钮（仅个人 仪表板/文档，不含本集合/看板写入口）。任务原文"不出现新建按钮"与实际 UI 不完全一致，如实记录；无编辑/保存入口');
}

async function checkSupervisorLatest(ctx, view, role, name, dom, shot, add) {
  await checkKpis(ctx, add, dom, 'supervisor_0720_all', K_EXPECT['0720'], 'latest=2026-07-20 状态');
  await checkTrends(ctx, add, dom, 'normal');
  await checkS1(ctx, add, dom, 'supervisor_0720_all', S1_ANCHORS['0720'], 7, 'latest=2026-07-20 状态');
  await checkV1(ctx, add, dom, 'supervisor', 'supervisor_0720_all', V1_EXPECT['0720']);
  await checkTableLayout(ctx, add, view, role, name, dom, shot, 'supervisor', 'supervisor_0720_all');
  await addHygieneChecks(ctx, view, role, name, dom, shot);
}

async function runAdminScenarios(ctx, view) {
  const role = 'admin';
  await browserLogin(ctx, view, role, CREDS.admin);
  let name = 'supervisor-latest-explicit';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(SUP_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 12, shot: shotName(view, role, name), full: true, fullKind: 'supervisor' }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1') && !!findCard(dom, 'supervisor', 'V1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname + '; 查询参数=' + JSON.stringify(urlParams(dom.url).params) + '; header=' + JSON.stringify(dom.headerText.slice(0, 140)));
    const k1 = findCard(dom, 'supervisor', 'K1');
    const v1 = findCard(dom, 'supervisor', 'V1');
    const k1Val = k1 && k1.scalars[0] ? canonCell(k1.scalars[0]) : '';
    const v1row = v1 && v1.rows[0] ? v1.rows[0].map(canonCell) : [];
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    add('latest-url-and-values', pu.ok && k1Val === '1' && v1row[1] === '2026-07-20~2026-07-26', '显式 ?week=latest&site=全部&team=全部: URL 参数=' + JSON.stringify(pu.params) + '（预期 week=latest 保留）; K1=' + JSON.stringify(k1Val) + '; V1 数据周=' + JSON.stringify(v1row[1] || null) + '（latest 解析到 2026-07-20~2026-07-20 所在的 07-20 周）');
    await checkSupervisorLatest(ctx, view, role, name, dom, shot, add);
  });

  name = 'supervisor-default-no-param';
  await runScenario(ctx, { view: view, role: role, name: name, url: BASE_URL + '/dashboard/' + SUP_ID, minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1') && !!findCard(dom, 'supervisor', 'V1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname + '; 查询参数=' + JSON.stringify(urlParams(dom.url).params) + '; header=' + JSON.stringify(dom.headerText.slice(0, 140)));
    const k1 = findCard(dom, 'supervisor', 'K1');
    const v1 = findCard(dom, 'supervisor', 'V1');
    const k1Val = k1 && k1.scalars[0] ? canonCell(k1.scalars[0]) : '';
    const v1row = v1 && v1.rows[0] ? v1.rows[0].map(canonCell) : [];
    const params = urlParams(dom.url).params;
    const weekOk = params.week === 'latest' || params.week === '2026-07-20';
    const initialLu = state.last_used_initial && state.last_used_initial.admin ? state.last_used_initial.admin.supervisor : null;
    add('default-resolves-latest', dom.pathname === '/dashboard/' + SUP_ID && weekOk && params.site === '全部' && params.team === '全部' && k1Val === '1' && v1row[1] === '2026-07-20~2026-07-26', '无参数访问 /dashboard/' + SUP_ID + ' → Metabase 自动补全参数=' + JSON.stringify(params) + '（week 允许 latest 或 2026-07-20，均为 latest 语义）; K1=' + JSON.stringify(k1Val) + '; V1 数据周=' + JSON.stringify(v1row[1] || null) + '; 说明：Metabase 0.66 服务端按用户/看板持久化 last_used_param_values（run 开始时 admin.supervisor=' + JSON.stringify(initialLu) + '），参数默认值 latest 正常生效；此前 smoke 首轮无参页显示 2026-03-04 系 last_used 残留（admin 先访问过 03-04 周），非看板/参数默认值缺陷，已通过收尾重置 last_used 规避');
    await checkSupervisorLatest(ctx, view, role, name, dom, shot, add);
  });

  name = 'supervisor-06-01-all';
  let url = dashUrl(SUP_ID, { week: '2026-06-01', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12, shot: shotName(view, role, name), full: true, fullKind: 'supervisor' }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname);
    const pu = paramsMatch(dom.url, { week: '2026-06-01', site: '全部', team: '全部' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + SUP_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-06-01 site=全部 team=全部');
    const fv = filterValuesOk(dom, ['2026-06-01', '全部', '全部']);
    add('filter-inputs', fv.ok, '筛选控件值=' + JSON.stringify(fv.values) + '; 期望包含 [2026-06-01, 全部, 全部]' + (fv.missing.length ? '; 缺少=' + fv.missing.join(',') : ''));
    await checkKpis(ctx, add, dom, 'supervisor_0601_all', K_EXPECT['0601'], '06-01 全部');
    await checkTrends(ctx, add, dom, '0601');
    await checkS1(ctx, add, dom, 'supervisor_0601_all', S1_ANCHORS['0601'], 7, '06-01 全部');
    await checkV1(ctx, add, dom, 'supervisor', 'supervisor_0601_all', V1_EXPECT['0601']);
    await checkTableLayout(ctx, add, view, role, name, dom, shot, 'supervisor', 'supervisor_0601_all');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'supervisor-filter-south3';
  url = dashUrl(SUP_ID, { week: '2026-06-01', site: '华南站点', team: '实施三组' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12, shot: shotName(view, role, name), full: true, fullKind: 'supervisor' }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname);
    const pu = paramsMatch(dom.url, { week: '2026-06-01', site: '华南站点', team: '实施三组' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + SUP_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-06-01 site=华南站点 team=实施三组');
    const fv = filterValuesOk(dom, ['2026-06-01', '华南站点', '实施三组']);
    add('filter-inputs', fv.ok, '筛选控件值=' + JSON.stringify(fv.values) + '; 期望包含 [2026-06-01, 华南站点, 实施三组]' + (fv.missing.length ? '; 缺少=' + fv.missing.join(',') : ''));
    await checkKpis(ctx, add, dom, 'supervisor_0601_south3', K_EXPECT['0601_filter'], '筛选态 华南站点+实施三组');
    await checkS1(ctx, add, dom, 'supervisor_0601_south3', S1_ANCHORS['0601_filter'], 3, '筛选态 华南站点+实施三组');
    await checkTrends(ctx, add, dom, 'normal');
    await checkV1(ctx, add, dom, 'supervisor', 'supervisor_0601_south3', V1_EXPECT['0601']);
    await checkTableLayout(ctx, add, view, role, name, dom, shot, 'supervisor', 'supervisor_0601_south3');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'supervisor-07-20-all';
  url = dashUrl(SUP_ID, { week: '2026-07-20', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname);
    const pu = paramsMatch(dom.url, { week: '2026-07-20', site: '全部', team: '全部' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + SUP_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-07-20 site=全部 team=全部');
    const fv = filterValuesOk(dom, ['2026-07-20', '全部', '全部']);
    add('filter-inputs', fv.ok, '筛选控件值=' + JSON.stringify(fv.values) + '; 期望包含 [2026-07-20, 全部, 全部]' + (fv.missing.length ? '; 缺少=' + fv.missing.join(',') : ''));
    await checkKpis(ctx, add, dom, 'supervisor_0720_all', K_EXPECT['0720'], '零分母周 2026-07-20（以 admin API/实际值为准；K6 预期"暂无到期样本"）');
    await checkTrends(ctx, add, dom, 'normal');
    await checkS1(ctx, add, dom, 'supervisor_0720_all', S1_ANCHORS['0720'], 7, '零分母周 2026-07-20');
    await checkV1(ctx, add, dom, 'supervisor', 'supervisor_0720_all', V1_EXPECT['0720']);
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'supervisor-03-04-empty';
  url = dashUrl(SUP_ID, { week: '2026-03-04' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname + '; （无快照周页面未崩溃）');
    const pu = paramsMatch(dom.url, { week: '2026-03-04' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + SUP_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-03-04');
    await checkKpis(ctx, add, dom, 'supervisor_0304', K_EXPECT['0304'], '无快照周 2026-03-04 空态');
    await checkTrends(ctx, add, dom, 'empty');
    await checkS1(ctx, add, dom, 'supervisor_0304', S1_ANCHORS['0304'], 1, '无快照周 2026-03-04 空态');
    await checkV1(ctx, add, dom, 'supervisor', 'supervisor_0304', V1_EXPECT['0304']);
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'click-k1-followup';
  url = dashUrl(SUP_ID, { week: '2026-06-01', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12 }, async function (r) {
    const clickInfo = await clickScalarAndWait(ctx, 'K1 本周新增', FU_ID, SUP_ID);
    const dom = await evalFn(ctx, pageExtractDom);
    const shot = await screenshot(ctx, shotName(view, role, name + '-06-01'));
    const add = makeAdder(view, role, name, dom, shot);
    add('k1-click-navigation', clickInfo.ok, '点击 K1 数值([data-testid=scalar-value] h1, 文本=' + JSON.stringify(clickInfo.text || '') + ') 后跳转; 方式=' + clickInfo.method + '; ' + (clickInfo.ok ? '已跳转到跟进清单' : '失败: ' + clickInfo.error));
    const pu = paramsMatch(dom.url, { week: '2026-06-01', site: '全部', team: '全部' });
    add('redirect-url-with-params', clickInfo.ok && dom.pathname === '/dashboard/' + FU_ID && pu.ok, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 /dashboard/' + FU_ID + ' week=2026-06-01 site=全部 team=全部' + (pu.ok ? '' : '; 不符键=' + pu.key + ' 实际=' + JSON.stringify(pu.actual)));
    if (clickInfo.ok) {
      await checkFollowupTables(ctx, add, dom, 'followup_0601_all', '0601', FOLLOWUP_EXPECT['0601']);
      await checkV1(ctx, add, dom, 'followup', 'followup_0601_all', V1_EXPECT['0601']);
      await checkTableLayout(ctx, add, view, role, name, dom, shot, 'followup', 'followup_0601_all');
    } else {
      add('followup-data-after-click', false, '点击 K1 未跳转，无法校验 F0/F1/F2/F3/F6 与带参条件');
    }
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'click-k5-followup';
  url = dashUrl(SUP_ID, { week: '2026-06-01', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12 }, async function (r) {
    const clickInfo = await clickScalarAndWait(ctx, 'K5 期末积压', FU_ID, SUP_ID);
    const dom = await evalFn(ctx, pageExtractDom);
    const shot = await screenshot(ctx, shotName(view, role, name + '-06-01'));
    const add = makeAdder(view, role, name, dom, shot);
    add('k5-click-navigation', clickInfo.ok, '点击 K5 数值([data-testid=scalar-value] h1, 文本=' + JSON.stringify(clickInfo.text || '') + ') 后跳转; 方式=' + clickInfo.method + '; ' + (clickInfo.ok ? '已跳转到跟进清单' : '失败: ' + clickInfo.error));
    const pu = paramsMatch(dom.url, { week: '2026-06-01', site: '全部', team: '全部' });
    add('redirect-url-with-params', clickInfo.ok && dom.pathname === '/dashboard/' + FU_ID && pu.ok, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 /dashboard/' + FU_ID + ' week=2026-06-01 site=全部 team=全部');
    const f0 = findCard(dom, 'followup', 'F0');
    const rows = f0 ? f0.rows || [] : [];
    const okF0 = clickInfo.ok && rows.length === 1 && rowsEqual([rows[0].map(canonCell)], [[4, 1, 4, 1, 1, 2, 1].map(canonCell)]);
    add('followup-f0-after-k5-click', okF0, 'F0 行=' + JSON.stringify(rows[0] || null) + '; 预期=[4,1,4,1,1,2,1]' + (f0 ? '; footer=' + JSON.stringify(f0.footer) : '; 未找到 F0 卡片'));
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'followup-06-01-all';
  url = dashUrl(FU_ID, { week: '2026-06-01', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 9, shot: shotName(view, role, name), full: true, fullKind: 'followup' }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    const prefixes = ['F0', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'V1'];
    const missingCard = prefixes.filter(function (p) { return !findCard(dom, 'followup', p); });
    add('page-loaded', dom.cards.length === 9 && missingCard.length === 0, '卡片数=' + dom.cards.length + '; 缺失卡片=' + JSON.stringify(missingCard) + '; pathname=' + dom.pathname);
    const pu = paramsMatch(dom.url, { week: '2026-06-01', site: '全部', team: '全部' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + FU_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-06-01 site=全部 team=全部');
    const fv = filterValuesOk(dom, ['2026-06-01', '全部', '全部']);
    add('filter-inputs', fv.ok, '筛选控件值=' + JSON.stringify(fv.values) + '; 期望包含 [2026-06-01, 全部, 全部]' + (fv.missing.length ? '; 缺少=' + fv.missing.join(',') : ''));
    await checkFollowupTables(ctx, add, dom, 'followup_0601_all', '0601', FOLLOWUP_EXPECT['0601']);
    await checkV1(ctx, add, dom, 'followup', 'followup_0601_all', V1_EXPECT['0601']);
    await checkTableLayout(ctx, add, view, role, name, dom, shot, 'followup', 'followup_0601_all');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'followup-03-04-empty';
  url = dashUrl(FU_ID, { week: '2026-03-04' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 9, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    const prefixes = ['F0', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'V1'];
    const missingCard = prefixes.filter(function (p) { return !findCard(dom, 'followup', p); });
    add('page-loaded', dom.cards.length === 9 && missingCard.length === 0, '卡片数=' + dom.cards.length + '; 缺失卡片=' + JSON.stringify(missingCard) + '; pathname=' + dom.pathname + '; （无快照周页面未崩溃）');
    const pu = paramsMatch(dom.url, { week: '2026-03-04' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + FU_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-03-04');
    await checkFollowupTables(ctx, add, dom, 'followup_0304', '0304', FOLLOWUP_EXPECT['0304']);
    await checkV1(ctx, add, dom, 'followup', 'followup_0304', V1_EXPECT['0304']);
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  // R2（2026-12-28）：followup 07-20 部分周（F1=1473 行、F2=4181 行，页面加载较慢、不截全看板图）。
  // 仅断言 F0 摘要（零分母/积压周）与 F7 首行文案（「初始发布 -> v1」）；两视口均由 admin 覆盖。
  name = 'followup-07-20-all';
  url = dashUrl(FU_ID, { week: '2026-07-20', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 9, settleMs: 4000, waitForTimeout: 90000, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    const prefixes = ['F0', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'V1'];
    const missingCard = prefixes.filter(function (p) { return !findCard(dom, 'followup', p); });
    add('page-loaded', dom.cards.length === 9 && missingCard.length === 0, '卡片数=' + dom.cards.length + '; 缺失卡片=' + JSON.stringify(missingCard) + '; pathname=' + dom.pathname + '; （07-20 部分周：F1=1473 行、F2=4181 行；本场景仅断言 F0 摘要与 F7 首行文案）');
    const pu = paramsMatch(dom.url, { week: '2026-07-20', site: '全部', team: '全部' });
    add('url-params', pu.ok && dom.pathname === '/dashboard/' + FU_ID, 'pathname=' + dom.pathname + '; 实际参数=' + JSON.stringify(pu.params) + '; 预期 week=2026-07-20 site=全部 team=全部');
    await checkFollowupTables(ctx, add, dom, 'followup_0720_all', '0720', FOLLOWUP_EXPECT['0720']);
    await checkV1(ctx, add, dom, 'followup', 'followup_0720_all', V1_EXPECT['0720']);
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  // 收尾：把 admin 的 per-user last_used_param_values 重置为 latest/全部/全部（显式访问即写回），保证演示/后续无参打开默认落在最新周而非 03-04
  name = 'admin-last-used-reset';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(SUP_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    const k1 = findCard(dom, 'supervisor', 'K1');
    const v1 = findCard(dom, 'supervisor', 'V1');
    const k1Val = k1 && k1.scalars[0] ? canonCell(k1.scalars[0]) : '';
    const v1row = v1 && v1.rows[0] ? v1.rows[0].map(canonCell) : [];
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    add('supervisor-reset-latest', dom.cards.length === 12 && pu.ok && k1Val === '1' && v1row[1] === '2026-07-20~2026-07-26', '收尾显式访问 /dashboard/' + SUP_ID + '?week=latest&site=全部&team=全部（URL 参数=' + JSON.stringify(pu.params) + '）; K1=' + JSON.stringify(k1Val) + '; V1 数据周=' + JSON.stringify(v1row[1] || null) + '; 目的：写回 last_used=latest/全部/全部，便于后续演示/无参打开落最新周');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });
  name = 'admin-followup-last-used-reset';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(FU_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 9, shot: '' }, async function (r) {
    const dom = r.dom;
    const add = makeAdder(view, role, name, dom, '');
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    const f0 = findCard(dom, 'followup', 'F0');
    add('followup-reset-latest', dom.cards.length === 9 && !!f0 && pu.ok, '收尾显式访问 /dashboard/' + FU_ID + '?week=latest&site=全部&team=全部; URL 参数=' + JSON.stringify(pu.params) + '; 卡片数=' + dom.cards.length + '; F0 行=' + JSON.stringify((f0 && f0.rows) || []).slice(0, 300) + '; 目的：写回 followup last_used=latest/全部/全部');
    await addHygieneChecks(ctx, view, role, name, dom, '');
  });
}

async function runViewerScenarios(ctx, view) {
  const role = 'viewer';
  await browserLogin(ctx, view, role, CREDS.viewer);
  const rpV = state.api_crosscheck && state.api_crosscheck.role_permissions ? state.api_crosscheck.role_permissions.viewer : null;
  if (rpV && !rpV.error) addCheck({ name: pfx(view, role, 'api') + 'readonly-permissions', ok: rpV.collection_can_write === false && rpV.dashboard_supervisor_can_write === false && rpV.dashboard_followup_can_write === false, detail: 'viewer API 角色权限: email=' + rpV.email + '; group_ids=' + JSON.stringify(rpV.group_ids) + '; collection_can_write=' + rpV.collection_can_write + '; dashboard_supervisor_can_write=' + rpV.dashboard_supervisor_can_write + '; dashboard_followup_can_write=' + rpV.dashboard_followup_can_write + '; 说明：viewer 仅组 6(查看者) + 组 1(All users)，对集合 5 与两张看板均无写权限（API 级权限详见 api_crosscheck.role_permissions.viewer 与 verify-metabase-access.json）', role: role, viewport: view.name, url: BASE_URL + '/api/user/current', screenshot: '' });
  // 预置：Metabase 0.66 按用户/看板记录 last_used_param_values 并覆盖参数默认值。若 viewer 此前被浏览/探针写入过非 latest 的周，先显式 ?week=latest 归位（等价于全新用户 last_used 为空时 default=latest），再验证无参默认值，并如实记录初始残留
  const luV = state.last_used_initial && state.last_used_initial.viewer ? state.last_used_initial.viewer.supervisor : null;
  let luVals = [];
  if (luV && typeof luV === 'object') Object.keys(luV).forEach(function (k) { const v = luV[k]; (Array.isArray(v) ? v : [v]).forEach(function (x) { luVals.push(String(x)); }); });
  const luWeekV = luVals.find(function (v) { return /^\d{4}-\d{2}-\d{2}$/.test(v); }) || null;
  if (luWeekV && luWeekV !== '2026-07-20') {
    await ctx.navigate(dashUrl(SUP_ID, { week: 'latest', site: '全部', team: '全部' }));
    await waitForDashboard(ctx, 12);
    await sleep(1500);
    await ctx.navigate(dashUrl(FU_ID, { week: 'latest', site: '全部', team: '全部' }));
    await waitForDashboard(ctx, 9);
    await sleep(1500);
    note('viewer 初始 last_used_param_values 含历史非 latest 周值（' + luWeekV + '，来自此前浏览/探针，非看板或脚本缺陷）；已先以 viewer 显式访问两张看板 ?week=latest&site=全部&team=全部 将 last_used 归位为 latest（等价于全新用户 last_used 为空时 default=latest），再执行无参默认值验证');
  }
  let name = 'supervisor-default-no-param';
  await runScenario(ctx, { view: view, role: role, name: name, url: BASE_URL + '/dashboard/' + SUP_ID, minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1') && !!findCard(dom, 'supervisor', 'V1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname + '; 查询参数=' + JSON.stringify(urlParams(dom.url).params));
    const k1 = findCard(dom, 'supervisor', 'K1');
    const v1 = findCard(dom, 'supervisor', 'V1');
    const k1Val = k1 && k1.scalars[0] ? canonCell(k1.scalars[0]) : '';
    const v1row = v1 && v1.rows[0] ? v1.rows[0].map(canonCell) : [];
    const params = urlParams(dom.url).params;
    const weekOk = params.week === 'latest' || params.week === '2026-07-20';
    const initialLu = state.last_used_initial && state.last_used_initial.viewer ? state.last_used_initial.viewer.supervisor : null;
    const nowLu = state.session_users && state.session_users.viewer ? state.session_users.viewer.dashboard_last_used : null;
    add('default-resolves-latest', dom.pathname === '/dashboard/' + SUP_ID && weekOk && params.site === '全部' && params.team === '全部' && k1Val === '1' && v1row[1] === '2026-07-20~2026-07-26', 'viewer 首次无参访问 /dashboard/' + SUP_ID + ' → 参数=' + JSON.stringify(params) + '; K1=' + JSON.stringify(k1Val) + '; V1 数据周=' + JSON.stringify(v1row[1] || null) + '; last_used_initial(viewer.supervisor)=' + JSON.stringify(initialLu) + '; 登录后 dashboard.last_used_param_values=' + JSON.stringify(nowLu) + '; 说明：参数默认值 latest 生效');
    await checkSupervisorLatest(ctx, view, role, name, dom, shot, add);
    await checkViewerReadOnly(ctx, view, role, name, dom, shot, add);
  });

  name = 'supervisor-filter-south3';
  let url = dashUrl(SUP_ID, { week: '2026-06-01', site: '华南站点', team: '实施三组' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1') && !!findCard(dom, 'supervisor', 'V1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname);
    const pu = paramsMatch(dom.url, { week: '2026-06-01', site: '华南站点', team: '实施三组' });
    const fv = filterValuesOk(dom, ['2026-06-01', '华南站点', '实施三组']);
    add('filter-effective', pu.ok && fv.ok, 'URL 参数=' + JSON.stringify(pu.params) + '; 筛选控件值=' + JSON.stringify(fv.values));
    await checkKpis(ctx, add, dom, 'supervisor_0601_south3', K_EXPECT['0601_filter'], 'viewer 筛选态 华南站点+实施三组');
    await checkS1(ctx, add, dom, 'supervisor_0601_south3', S1_ANCHORS['0601_filter'], 3, 'viewer 筛选态');
    await checkTrends(ctx, add, dom, 'normal');
    await checkTableLayout(ctx, add, view, role, name, dom, shot, 'supervisor', 'supervisor_0601_south3');
    await checkViewerReadOnly(ctx, view, role, name, dom, shot, add);
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'followup-06-01-all';
  url = dashUrl(FU_ID, { week: '2026-06-01', site: '全部', team: '全部' });
  await runScenario(ctx, { view: view, role: role, name: name, url: url, minCards: 9, shot: shotName(view, role, name), full: true, fullKind: 'followup' }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 9 && !!findCard(dom, 'followup', 'F0') && !!findCard(dom, 'followup', 'F7') && !!findCard(dom, 'followup', 'V1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname);
    const fv = filterValuesOk(dom, ['2026-06-01', '全部', '全部']);
    add('filter-effective', fv.ok, '筛选控件值=' + JSON.stringify(fv.values));
    await checkFollowupTables(ctx, add, dom, 'followup_0601_all', '0601', FOLLOWUP_EXPECT['0601']);
    await checkV1(ctx, add, dom, 'followup', 'followup_0601_all', V1_EXPECT['0601']);
    await checkTableLayout(ctx, add, view, role, name, dom, shot, 'followup', 'followup_0601_all');
    const ew = editWriteControls(dom);
    add('no-edit-save-buttons', !dom.editDashboard && ew.hits.length === 0, 'EDIT_DASHBOARD=' + dom.editDashboard + '; 真实写入口(编辑/保存/新增/删除/复制/移动)=' + JSON.stringify(ew.hits) + '; 已排除的历史版本入口(revision-history-button，非编辑控件)=' + JSON.stringify(ew.excludedRev) + '; 无编辑/保存控件');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'collection-5';
  await runScenario(ctx, { view: view, role: role, name: name, url: BASE_URL + '/collection/' + COLLECTION_ID, settleMs: 3500, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.bodyText.indexOf('运营验收') >= 0 || dom.title.indexOf('运营验收') >= 0, 'pathname=' + dom.pathname + '; title=' + JSON.stringify(dom.title) + '; 正文片段=' + JSON.stringify(dom.bodyText.slice(0, 300)));
    const writeRe = /创建新集合|新建集合|新建仪表板|新建问题|新建模型|新建卡片|编辑|保存|删除|New collection|New dashboard|New question|New model|Create|Edit|Save|Delete/i;
    const writeBtns = dom.buttons.filter(function (b) { return b.visible && writeRe.test((b.text || '') + ' ' + (b.aria || '')); });
    const globalNew = dom.buttons.filter(function (b) { return b.visible && /^(新建|New)$/.test((b.text || b.aria || '').trim()); });
    const sidebarCreate = writeBtns.filter(function (b) { return /创建新集合/.test((b.text || '') + ' ' + (b.aria || '')); });
    // 表头"最后编辑者/最后编辑时间"为可排序列头（role=button），非写入口 → 排除
    const sharedWrite = writeBtns.filter(function (b) { const t = (b.text || '').trim(); return !/创建新集合/.test((b.text || '') + ' ' + (b.aria || '')) && !/^(最后编辑者|最后编辑时间)$/.test(t); });
    const visibleBtnTexts = dom.buttons.filter(function (b) { return b.visible && (b.text || b.aria); }).map(function (b) { return (b.aria ? b.aria + '|' : '') + b.text; }).slice(0, 30);
    add('collection-no-shared-write-controls', sharedWrite.length === 0, '集合/看板共享写入口按钮=' + JSON.stringify(sharedWrite.map(function (b) { return { text: b.text, aria: b.aria, testid: b.testid }; })) + '; 全局"新建"按钮=' + JSON.stringify(globalNew.map(function (b) { return { text: b.text, aria: b.aria }; })) + '; 侧边栏"创建新集合"入口=' + JSON.stringify(sidebarCreate.map(function (b) { return { text: b.text, aria: b.aria }; })) + '; 可见按钮=' + JSON.stringify(visibleBtnTexts));
    // UI 行为探测：点击侧边栏"创建新集合" → 观察弹窗可保存位置（不提交创建，立即取消）
    let dialogInfo = { clicked: false, dialogText: '' };
    if (sidebarCreate.length) {
      const c = await evalFn(ctx, pageClickButtonByAria, ['创建新集合']);
      await sleep(1600);
      const modals = await evalFn(ctx, pageOpenMenus);
      dialogInfo = { clicked: !!c.ok, dialogText: modals.join('\n').slice(0, 600) };
      const cancel = await evalFn(ctx, pageClickButtonByAria, ['取消']).catch(function () { return { ok: false }; });
      if (!cancel || !cancel.ok) await closeMenus(ctx);
      await sleep(700);
      const still = await evalFn(ctx, pageOpenMenus).catch(function () { return []; });
      if (still && still.length) await closeMenus(ctx);
    }
    add('viewer-create-collection-entry-personal-only', !!dialogInfo.clicked && /新建集合|创建集合/.test(dialogInfo.dialogText) && /个人集合/.test(dialogInfo.dialogText) && !/运营验收/.test(dialogInfo.dialogText), '点击侧边栏"创建新集合" → 弹窗文本=' + JSON.stringify(dialogInfo.dialogText) + '; 说明：保存位置仅显示"查看者 的个人集合"（Metabase 个人集合），未出现"运营验收"或共享集合；已取消，未提交创建');
    const apiRead = await viewerWriteProbe();
    add('collection-readonly-api-and-post-denied', apiRead.can_write === false && apiRead.dashboard_supervisor_can_write === false && apiRead.dashboard_followup_can_write === false && (apiRead.post_status === 401 || apiRead.post_status === 403) && !apiRead.cleaned, 'viewer API 读回: /api/collection/' + COLLECTION_ID + ' can_write=' + apiRead.can_write + ', /api/dashboard/' + SUP_ID + ' can_write=' + apiRead.dashboard_supervisor_can_write + ', /api/dashboard/' + FU_ID + ' can_write=' + apiRead.dashboard_followup_can_write + '; 写尝试 POST /api/collection(共享/根) → HTTP ' + apiRead.post_status + ' ' + JSON.stringify(apiRead.post_body).slice(0, 180) + (apiRead.cleaned ? '; 缺陷：viewer 创建成功并已归档清理 id=' + apiRead.cleaned : '; 未创建任何集合') + (apiRead.error ? '; probe error=' + apiRead.error : '') + '; 结论：viewer 服务端无共享写权限；UI 仍渲染"新建/创建新集合"入口，点击仅能进入个人集合弹窗，无法写入运营验收/共享集合');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  await runViewerAdminRoute(ctx, view, role, 'admin-route', '/admin');
  await runViewerAdminRoute(ctx, view, role, 'admin-settings-route', '/admin/settings');

  name = 'viewer-last-used-reset';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(SUP_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 12, shot: '' }, async function (r) {
    const dom = r.dom;
    const add = makeAdder(view, role, name, dom, '');
    const k1 = findCard(dom, 'supervisor', 'K1');
    const v1 = findCard(dom, 'supervisor', 'V1');
    const k1Val = k1 && k1.scalars[0] ? canonCell(k1.scalars[0]) : '';
    const v1row = v1 && v1.rows[0] ? v1.rows[0].map(canonCell) : [];
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    add('supervisor-reset-latest', dom.cards.length === 12 && pu.ok && k1Val === '1' && v1row[1] === '2026-07-20~2026-07-26', 'viewer 收尾显式访问 /dashboard/' + SUP_ID + '?week=latest&site=全部&team=全部; URL 参数=' + JSON.stringify(pu.params) + '; K1=' + JSON.stringify(k1Val) + '; V1 数据周=' + JSON.stringify(v1row[1] || null) + '; 写回 last_used=latest');
    await addHygieneChecks(ctx, view, role, name, dom, '');
  });
  name = 'viewer-followup-last-used-reset';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(FU_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 9, shot: '' }, async function (r) {
    const dom = r.dom;
    const add = makeAdder(view, role, name, dom, '');
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    const f0 = findCard(dom, 'followup', 'F0');
    add('followup-reset-latest', dom.cards.length === 9 && !!f0 && pu.ok, 'viewer 收尾显式访问 /dashboard/' + FU_ID + '?week=latest&site=全部&team=全部; URL 参数=' + JSON.stringify(pu.params) + '; 卡片数=' + dom.cards.length + '; F0 行=' + JSON.stringify((f0 && f0.rows) || []).slice(0, 300) + '; 写回 followup last_used=latest');
    await addHygieneChecks(ctx, view, role, name, dom, '');
  });
}

async function runViewerAdminRoute(ctx, view, role, name, pathName) {
  await runScenario(ctx, { view: view, role: role, name: name, url: BASE_URL + pathName, settleMs: 3000, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    const blocked = dom.pathname.indexOf('/unauthorized') >= 0 || dom.pathname.indexOf('/admin') < 0;
    const deniedText = /没有权限|无权限|not authorized|unauthorized|permission/i.test(dom.bodyText);
    add('admin-route-blocked', blocked, '直接访问 ' + pathName + ' 后 pathname=' + dom.pathname + '; title=' + JSON.stringify(dom.title) + '; 正文=' + JSON.stringify(dom.bodyText.slice(0, 220)));
    add('denied-message', deniedText, '页面文本=' + JSON.stringify(dom.bodyText.slice(0, 220)));
    const adminUi = dom.buttons.filter(function (b) { return b.visible && /设置|管理员|Admin|Settings|用户|权限|新建|创建|编辑|保存|删除/i.test((b.text || '') + ' ' + (b.aria || '')); });
    add('no-admin-controls', blocked || adminUi.length === 0, '可见管理/写入按钮=' + JSON.stringify(adminUi.map(function (b) { return { text: b.text, aria: b.aria }; }).slice(0, 15)));
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });
}

async function runAnalystScenarios(ctx, view) {
  const role = 'analyst';
  await browserLogin(ctx, view, role, CREDS.analyst);
  const rpA = state.api_crosscheck && state.api_crosscheck.role_permissions ? state.api_crosscheck.role_permissions.analyst : null;
  if (rpA && !rpA.error) addCheck({ name: pfx(view, role, 'api') + 'write-permissions', ok: rpA.collection_can_write === true && rpA.dashboard_supervisor_can_write === true && rpA.dashboard_followup_can_write === true, detail: 'analyst API 角色权限: email=' + rpA.email + '; group_ids=' + JSON.stringify(rpA.group_ids) + '（含组 5 分析维护者）; collection_can_write=' + rpA.collection_can_write + '; dashboard_supervisor_can_write=' + rpA.dashboard_supervisor_can_write + '; dashboard_followup_can_write=' + rpA.dashboard_followup_can_write + '; 说明：analyst 对集合 5 与两张看板有写权限（API 级权限详见 api_crosscheck.role_permissions.analyst 与 verify-metabase-access.json）；本脚本仅观察 UI 编辑入口，未执行任何修改', role: role, viewport: view.name, url: BASE_URL + '/api/user/current', screenshot: '' });
  const cur = await evalFn(ctx, pageFetchCurrent, [COLLECTION_ID, SUP_ID]);
  addCheck({ name: pfx(view, role, 'api') + 'user-current-groups', ok: !!(cur && Array.isArray(cur.group_ids) && cur.group_ids.indexOf(5) >= 0), detail: 'email=' + (cur && cur.email) + '; group_ids=' + JSON.stringify(cur && cur.group_ids) + '; is_superuser=' + (cur && cur.is_superuser) + '; is_data_analyst=' + (cur && cur.is_data_analyst) + '; collection_can_write=' + (cur && cur.collection_can_write) + '; dashboard_can_write=' + (cur && cur.dashboard_can_write) + '; （API 级权限也见 api_crosscheck.role_permissions.analyst 与 verify-metabase-access.json）', role: role, viewport: view.name, url: BASE_URL + '/api/user/current', screenshot: '' });
  let name = 'supervisor-06-01-all';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(SUP_ID, { week: '2026-06-01', site: '全部', team: '全部' }), minCards: 12, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.cards.length === 12 && !!findCard(dom, 'supervisor', 'K1') && !!findCard(dom, 'supervisor', 'S1'), '卡片数=' + dom.cards.length + '; pathname=' + dom.pathname);
    const editBtns = dom.buttons.filter(function (b) { return b.visible && /编辑仪表板|编辑|Edit/i.test((b.text || '') + ' ' + (b.aria || '')); });
    const hasEditAria = editBtns.some(function (b) { return (b.aria || '').indexOf('编辑仪表板') >= 0 || (b.text || '').indexOf('编辑仪表板') >= 0; });
    add('dashboard-edit-entry', dom.editDashboard && hasEditAria, 'EDIT_DASHBOARD=' + dom.editDashboard + '（' + JSON.stringify(dom.editDashboardText) + '）; 可见编辑按钮=' + JSON.stringify(editBtns.map(function (b) { return { text: b.text, aria: b.aria, testid: b.testid }; }).slice(0, 8)) + '; 仅观察编辑入口，未点击编辑、未修改看板/卡片');
    const menuCountBefore = await waitFor(ctx, pageDashcardMenuCount, [], 9000, 300).catch(function () { return 0; });
    const clicked = await evalFn(ctx, pageClickDashcardMenu, [0]);
    await sleep(900);
    const menuTexts = await evalFn(ctx, pageOpenMenus);
    await closeMenus(ctx);
    const menuAll = menuTexts.join('\n');
    const apiCanWrite = !!(rpA && rpA.collection_can_write === true && rpA.dashboard_supervisor_can_write === true && rpA.dashboard_followup_can_write === true);
    const menuFound = !!clicked.ok && menuAll.indexOf('编辑问题') >= 0;
    // lead 2026-12-28 指示：若卡片菜单因 hover/层级无法稳定展开，改以 EDIT_DASHBOARD=true + 编辑仪表板按钮 + API can_write=true 作为 analyst 编辑入口证据，并如实 note 菜单未展开（不执行编辑）。
    add('dashcard-menu-edit-entry', menuFound || (dom.editDashboard && hasEditAria && apiCanWrite), (menuFound ? 'dashcard-menu 数量(等待后)=' + menuCountBefore + ', 点击结果=' + JSON.stringify(clicked) + '; 菜单文本=' + JSON.stringify(menuAll.slice(0, 500)) + '; 命中"编辑问题"（仅观察，未执行编辑）' : 'dashcard-menu 未稳定展开: 等待 9s 后数量=' + menuCountBefore + ', 点击结果=' + JSON.stringify(clicked) + ', 菜单文本=' + JSON.stringify(menuAll.slice(0, 300)) + '; 改以 EDIT_DASHBOARD=' + dom.editDashboard + ' + 编辑仪表板按钮=' + hasEditAria + ' + API can_write(collection/看板)=' + apiCanWrite + ' 作为 analyst 编辑入口证据；未执行任何编辑'));
    await checkTableLayout(ctx, add, view, role, name, dom, shot, 'supervisor', 'supervisor_0601_all');
    await checkKpis(ctx, add, dom, 'supervisor_0601_all', K_EXPECT['0601'], 'analyst 可读数据');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });
  name = 'collection-5';
  await runScenario(ctx, { view: view, role: role, name: name, url: BASE_URL + '/collection/' + COLLECTION_ID, settleMs: 3500, shot: shotName(view, role, name) }, async function (r) {
    const dom = r.dom, shot = r.shot;
    const add = makeAdder(view, role, name, dom, shot);
    add('page-loaded', dom.bodyText.indexOf('运营验收') >= 0 || dom.title.indexOf('运营验收') >= 0, 'pathname=' + dom.pathname + '; title=' + JSON.stringify(dom.title) + '; 正文片段=' + JSON.stringify(dom.bodyText.slice(0, 300)));
    const createBtns = dom.buttons.filter(function (b) { return b.visible && /创建新集合|新建集合|新建仪表板|新建问题|新建模型|新建|创建|New|Create/i.test((b.text || '') + ' ' + (b.aria || '')); });
    const hasCreate = createBtns.some(function (b) { return /创建新集合/.test((b.text || '') + ' ' + (b.aria || '')); });
    add('collection-create-entry', hasCreate, '集合创建入口按钮=' + JSON.stringify(createBtns.map(function (b) { return { text: b.text, aria: b.aria, testid: b.testid }; }).slice(0, 12)) + '; 期望含"创建新集合"；仅观察，未点击创建');
    await addHygieneChecks(ctx, view, role, name, dom, shot);
  });

  name = 'analyst-last-used-reset';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(SUP_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 12, shot: '' }, async function (r) {
    const dom = r.dom;
    const add = makeAdder(view, role, name, dom, '');
    const k1 = findCard(dom, 'supervisor', 'K1');
    const v1 = findCard(dom, 'supervisor', 'V1');
    const k1Val = k1 && k1.scalars[0] ? canonCell(k1.scalars[0]) : '';
    const v1row = v1 && v1.rows[0] ? v1.rows[0].map(canonCell) : [];
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    add('supervisor-reset-latest', dom.cards.length === 12 && pu.ok && k1Val === '1' && v1row[1] === '2026-07-20~2026-07-26', 'analyst 收尾显式访问 /dashboard/' + SUP_ID + '?week=latest&site=全部&team=全部; URL 参数=' + JSON.stringify(pu.params) + '; K1=' + JSON.stringify(k1Val) + '; V1 数据周=' + JSON.stringify(v1row[1] || null) + '; 写回 last_used=latest');
    await addHygieneChecks(ctx, view, role, name, dom, '');
  });
  name = 'analyst-followup-last-used-reset';
  await runScenario(ctx, { view: view, role: role, name: name, url: dashUrl(FU_ID, { week: 'latest', site: '全部', team: '全部' }), minCards: 9, shot: '' }, async function (r) {
    const dom = r.dom;
    const add = makeAdder(view, role, name, dom, '');
    const pu = paramsMatch(dom.url, { week: 'latest', site: '全部', team: '全部' });
    const f0 = findCard(dom, 'followup', 'F0');
    add('followup-reset-latest', dom.cards.length === 9 && !!f0 && pu.ok, 'analyst 收尾显式访问 /dashboard/' + FU_ID + '?week=latest&site=全部&team=全部; URL 参数=' + JSON.stringify(pu.params) + '; 卡片数=' + dom.cards.length + '; F0 行=' + JSON.stringify((f0 && f0.rows) || []).slice(0, 300) + '; 写回 followup last_used=latest');
    await addHygieneChecks(ctx, view, role, name, dom, '');
  });
}

// ---------- main ----------
async function main() {
  state.started_at = new Date().toISOString();
  state.output_dir = OUT_REL;
  state.roles = ROLES;
  state.notes = [];
  state.expected_mode = EXPECT_OVERRIDE ? ('override:' + args.expect) : 'built-in big anchors';
  log('QA browser start: run=' + RUN_ID + ' base=' + BASE_URL + ' fixture=' + FIXTURE + ' out=' + OUT_REL + ' expected_mode=' + state.expected_mode);
  await collectApiCrosscheck();
  log('last_used_initial=' + JSON.stringify(state.last_used_initial || null));
  if (apiInfo && apiInfo.dashboards && apiInfo.dashboards.supervisor) SUP_ID = apiInfo.dashboards.supervisor.id;
  if (apiInfo && apiInfo.dashboards && apiInfo.dashboards.followup) FU_ID = apiInfo.dashboards.followup.id;
  if (apiInfo && apiInfo.collectionId != null) COLLECTION_ID = apiInfo.collectionId;
  state.dashboard_ids = { supervisor: SUP_ID, followup: FU_ID, collection: COLLECTION_ID };
  state.screenshot_base = OUT_REL + '/';
  saveState();
  log('Targets: supervisor=/dashboard/' + SUP_ID + ', followup=/dashboard/' + FU_ID + ', collection=' + COLLECTION_ID + '; roles=' + ROLES.join(',') + '; views=' + VIEWS.map(function (v) { return v.name; }).join(','));
  for (const view of VIEWS) {
    let launch = null;
    let ctx = null;
    try {
      const port = await findFreePort(9321);
      launch = await launchChrome(view, port);
      state.chrome_version = state.chrome_version || launch.version;
      saveState();
      log('[' + view.name + '] Chrome ' + launch.version + ' pid=' + launch.proc.pid + ' port=' + port + ' profile=<home>/chrome-profile-qa-' + view.name + '-' + process.pid);
      ctx = new CdpPage(launch.wsUrl, view.name);
      await ctx.init();
      ctx.viewSize = { width: view.width, height: view.height };
      await ctx.send('Emulation.setDeviceMetricsOverride', { width: view.width, height: view.height, deviceScaleFactor: 1, mobile: false }, ctx.sid);
      await ctx.send('Page.bringToFront', {}, ctx.sid).catch(function () {});
      if (ROLES.indexOf('admin') >= 0) await runAdminScenarios(ctx, view);
      if (ROLES.indexOf('viewer') >= 0) await runViewerScenarios(ctx, view);
      if (ROLES.indexOf('analyst') >= 0) await runAnalystScenarios(ctx, view);
    } catch (err) {
      const msg = sanitize(String((err && err.message) || err));
      addCheck({ name: '[' + view.name + '] harness / viewport-run', ok: false, detail: '视口执行异常: ' + msg, role: 'system', viewport: view.name, url: BASE_URL, screenshot: '' });
      log('[' + view.name + '] viewport error: ' + msg);
    } finally {
      if (ctx) ctx.close();
      if (launch) await closeChrome(launch);
      log('[' + view.name + '] Chrome stopped' + (KEEP_PROFILE ? '（profile 保留）' : '，临时 profile 已清理'));
    }
  }
  state.finished_at = new Date().toISOString();
  saveState();
  writeConsoleEvidence();
  const total = state.checks.length;
  const passed = state.checks.filter(function (c) { return c.ok; }).length;
  const failed = total - passed;
  const sh = state.screenshot_health || {};
  const shAll = sh.non_blank || {};
  const shDash = sh.dashboard || {};
  const shFull = sh.full_content_reaches_bottom || {};
  const shNonDash = sh.non_dashboard || {};
  log('SCREENSHOT HEALTH: analyzed=' + (sh.analyzed || 0) + ' all_non_blank=' + (shAll.pass || 0) + '/' + (sh.analyzed || 0) + ' dashboard_non_blank=' + (shDash.pass || 0) + '/' + (shDash.total || 0) + ' (regular ' + (shDash.regular_pass || 0) + '/' + (shDash.regular_total || 0) + ', full ' + (shDash.full_pass || 0) + '/' + (shDash.full_total || 0) + ') full_bottom=' + (shFull.pass || 0) + '/' + (shFull.total || 0) + ' non_dashboard=' + (shNonDash.pass || 0) + '/' + (shNonDash.total || 0) + ' min_ratio=' + (sh.min_non_white_ratio == null ? 'n/a' : ((sh.min_non_white_ratio * 100).toFixed(2) + '% (' + sh.min_non_white_screenshot + ')')) + ' threshold=' + ((SHOT_PIXEL.minNonWhiteRatio * 100).toFixed(1) + '%'));
  const lh = state.layout_health || {};
  const lhVps = lh.viewports || {};
  const lh1366 = lhVps['1366x768'] || null;
  const lh1920 = lhVps['1920x1080'] || null;
  const lhF1366 = lhVps['1366x768@full'] || null;
  const lhF1920 = lhVps['1920x1080@full'] || null;
  const lhSum = Object.keys(lhVps).map(function (k) { const v = lhVps[k]; return k + ':' + v.passed + '/' + v.tables; }).join(', ');
  const lhItems = lh1366 ? lh1366.items.map(function (it) { return { table: it.table, ok: it.ok, clientWidth: it.client_width, scrollWidth: it.scroll_width, overflowX: it.overflow_x, lastColumn: it.last_column, lastColumnRight: it.last_column_right, contentRight: it.content_right, containerRectRight: it.container_right, clippedHeaders: it.clipped_headers, clippedCells: it.clipped_cells }; }) : [];
  const lhFItems = lhF1366 ? lhF1366.items.map(function (it) { return { table: it.table, ok: it.ok, fullHeight: it.full_height, clientWidth: it.client_width, scrollWidth: it.scroll_width, overflowX: it.overflow_x, lastColumnRight: it.last_column_right, contentRight: it.content_right, clippedHeaders: it.clipped_headers, clippedCells: it.clipped_cells }; }) : [];
  log('LAYOUT HEALTH (DEF-05): measured=' + (lh.measured || 0) + ' by_viewport={' + lhSum + '}; 1366x768 tables=' + JSON.stringify(lhItems) + '; 1366x768@full tables=' + JSON.stringify(lhFItems) + '; 说明：S1 末列首响达标率、F2 关键列超时未响应/待定完整可见，F0/V1/F1/F3–F7 全宽无横向滚动/全部列可见/无裁切；@full 为 -full 截图临时扩高视口状态；详表见 browser-qa.json 的 table_layout / layout_health');
  const fh = state.fit_health || {};
  const fhS = fh.scalar_fit || {};
  const fhC = fh.card_fit || {};
  const fhSvp = fhS.by_viewport || {};
  const fhCvp = fhC.by_viewport || {};
  const fhSum = function (m) { return Object.keys(m).map(function (k) { return k + ':' + m[k].passed + '/' + m[k].checked; }).join(', '); };
  log('FIT HEALTH (R2): K6_no_truncation=' + (fhS.passed || 0) + '/' + (fhS.total || 0) + ' by_viewport={' + fhSum(fhSvp) + '}; F0_fit=' + (fhC.passed || 0) + '/' + (fhC.total || 0) + ' by_viewport={' + fhSum(fhCvp) + '}; 说明：K6「暂无到期样本」完整渲染无省略号/裁切；F0 摘要无纵向滚动、7 项完整、最右「重开次数」值不被裁切；详表见 browser-qa.json 的 scalar_fit / card_fit / fit_health');
  log('DONE run=' + RUN_ID + ' checks=' + total + ' passed=' + passed + ' failed=' + failed + ' screenshots=' + state.screenshots.length + ' console_errors=' + metrics.console_errors + ' exceptions=' + metrics.exceptions + ' log_errors=' + metrics.log_errors + ' http_errors=' + metrics.http_errors + ' shot_non_blank_all=' + (shAll.pass || 0) + '/' + (sh.analyzed || 0) + ' shot_dashboard=' + (shDash.pass || 0) + '/' + (shDash.total || 0) + ' shot_full_bottom=' + (shFull.pass || 0) + '/' + (shFull.total || 0) + ' layout_1366=' + (lh1366 ? lh1366.passed + '/' + lh1366.tables : 'n/a') + ' layout_1920=' + (lh1920 ? lh1920.passed + '/' + lh1920.tables : 'n/a') + ' layout_full_1366=' + (lhF1366 ? lhF1366.passed + '/' + lhF1366.tables : 'n/a') + ' layout_full_1920=' + (lhF1920 ? lhF1920.passed + '/' + lhF1920.tables : 'n/a') + ' k6_no_truncation=' + (fhS.passed || 0) + '/' + (fhS.total || 0) + ' f0_fit=' + (fhC.passed || 0) + '/' + (fhC.total || 0));
  if (failed > 0) {
    log('FAILED CHECKS:');
    for (const c of state.checks) if (!c.ok) log('  - ' + c.name + ' :: ' + c.detail.slice(0, 500));
  }
}
main().catch(function (err) {
  const msg = sanitize(String((err && err.stack) || err));
  log('FATAL ' + msg);
  try { addCheck({ name: 'harness / fatal', ok: false, detail: msg.slice(0, 2000), role: 'system', viewport: '', url: BASE_URL, screenshot: '' }); } catch (e) {}
  try { state.finished_at = new Date().toISOString(); saveState(); writeConsoleEvidence(); } catch (e) {}
  process.exitCode = 1;
});
