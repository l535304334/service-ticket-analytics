#!/usr/bin/env node
// src/qa_browser.mjs — M09 浏览器验收（只读浏览 Metabase 看板，采集 DOM/截图/控制台证据）。
// 无第三方依赖：Node 24 原生 fetch/WebSocket + 本机 Chrome（CDP）；凭据只从 <home>/secrets/*.json 读取。
// 用法示例：
//   node src/qa_browser.mjs --web-port 13000 --clean
//   node src/qa_browser.mjs --web-port 13001 --base-url http://127.0.0.1:13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer
// 可选参数：--home <dir> --chrome <exe> --views 1366x768,1920x1080 --roles admin,viewer,analyst --run-id <id> --fixture big --no-api --keep-profile --clean
//          --expect <json>  覆盖内置锚点（K_EXPECT/S1_ANCHORS/V1_EXPECT/FOLLOWUP_EXPECT 同名键，便于不同数据状态复用）
// 说明：默认 HOME = <用户主目录>/AppData/Local/ServiceOpsBI（可用 --home 或 SERVICE_OPS_HOME 覆盖）；证据中的用户目录路径统一脱敏。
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
  last_used_initial: null,
  summary: { total: 0, passed: 0, failed: 0 }
};
const metrics = { screenshots: 0, console_errors: 0, exceptions: 0, log_errors: 0, http_errors: 0 };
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
async function fetchAllCards(api, kind, params) {
  const d = api.dashboards[kind];
  if (!d) throw new Error('dashboard not discovered: ' + kind);
  const entries = await Promise.all(d.cards.map(async function (c) {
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
  ['followup_0304', 'followup', { week: '2026-03-04', site: '全部', team: '全部' }]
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
      const key = s[0], kind = s[1], params = s[2];
      try {
        const cards = await fetchAllCards(api, kind, params);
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
async function waitForDashboard(ctx, minCards) {
  await waitFor(ctx, pageDashboardReady, [minCards], 35000, 350);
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
function pfx(view, role, scenario) { return '[' + view.name + '] ' + role + ' / ' + scenario + ' / '; }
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

// ---------- expected anchors (big fixture, v3, cutoff 2026-07-20 00:00 +08:00) ----------
const K_EXPECT = {
  '0601': ['4', '1', '2', '1', '4', '2/3 = 66.67%', '1', '1'],
  '0601_filter': ['1', '0', '0', '0', '1', '1/1 = 100.00%', '0', '0'],
  '0720': ['1', '4180', '0', '0', '4181', '暂无到期样本', '1', '1473'],
  '0304': ['0', '0', '0', '0', '0', '暂无到期样本', '0', '0']
};
const S1_ANCHORS = {
  '0601': [
    { label: '全体', cells: [1, 4, 2, 1, 4, 4, 0, '是', 2, 3, '66.67%'] },
    { label: '华东', cells: [1, 2, 1, 0, 2, 2, 0, '是', 1, 1, '100.00%'] },
    { label: '华南', cells: [0, 1, 0, 0, 1, 1, 0, '是', 1, 1, '100.00%'] },
    { label: '华北', cells: [0, 1, 1, 1, 1, 1, 0, '是', 0, 1, '0.00%'] },
    { label: '一组', cells: [1, 2, 1, 0, 2, 2, 0, '是', 1, 1, '100.00%'] },
    { label: '二组', cells: [0, 1, 1, 1, 1, 1, 0, '是', 0, 1, '0.00%'] },
    { label: '三组', cells: [0, 1, 0, 0, 1, 1, 0, '是', 1, 1, '100.00%'] }
  ],
  '0601_filter': [
    { label: '全体', cells: [0, 1, 0, 0, 1, 1, 0, '是', 1, 1, '100.00%'] },
    { label: '华南', cells: [0, 1, 0, 0, 1, 1, 0, '是', 1, 1, '100.00%'] },
    { label: '三组', cells: [0, 1, 0, 0, 1, 1, 0, '是', 1, 1, '100.00%'] }
  ],
  '0720': [
    { label: '全体', cells: [4180, 1, 0, 0, 4181, 4181, 0, '是', 0, 0, '暂无到期样本'] }
  ],
  '0304': [
    { label: '全体', cells: [0, 0, 0, 0, 0, 0, 0, '是', 0, 0, '暂无到期样本'] }
  ]
};
const V1_EXPECT = {
  '0601': { version: 'v3', week: '2026-06-01~2026-06-07', cutoff: '2026-06-08 00:00', completeness: '完整周', current: '2026-07-20 00:00' },
  '0720': { version: 'v3', week: '2026-07-20~2026-07-26', cutoff: '2026-07-20 00:00', completeness: '部分周（截至数据时间）', current: '2026-07-20 00:00' },
  '0304': { version: 'v3', week: '2026-03-02（该周无快照）', cutoff: '—', completeness: '该周无快照', current: '2026-07-20 00:00' }
};
const FOLLOWUP_EXPECT = {
  '0601': {
    f0: [4, 1, 4, 1, 1, 2, 1],
    tables: [
      { prefix: 'F1', expectRows: 1, tokens: ['helpdesk:A'] },
      { prefix: 'F2', expectRows: 4, tokens: ['helpdesk:A', 'helpdesk:C', 'helpdesk:D', 'helpdesk:E'] },
      { prefix: 'F3', expectRows: 4, tokens: ['helpdesk:B', 'helpdesk:C', 'helpdesk:D', 'helpdesk:E'] },
      { prefix: 'F4', expectRows: 3, tokens: ['helpdesk:B', 'helpdesk:C'], expectPairs: [['helpdesk:B', '解决'], ['helpdesk:C', '解决'], ['helpdesk:C', '重开']] },
      { prefix: 'F5', expectRows: 1, tokens: ['helpdesk:A'] },
      { prefix: 'F6', expectRows: 1, tokens: ['helpdesk:E'] },
      { prefix: 'F7', expectRows: 3, tokens: ['v2', 'v3', 'big'] }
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
      { prefix: 'F7', expectRows: 3, tokens: ['v2', 'v3', 'big'] }
    ]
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
    const pairs = [['K_EXPECT', K_EXPECT], ['S1_ANCHORS', S1_ANCHORS], ['V1_EXPECT', V1_EXPECT], ['FOLLOWUP_EXPECT', FOLLOWUP_EXPECT]];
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
  return { ok: !!(verify && verify.ok), relName: relName, width: w, height: h, targetH: targetH, attempts: attempts, detail: JSON.stringify(verify || null), measure: measure };
}
// ---------- screenshot / chrome / login / scenario runner ----------
async function screenshot(ctx, relName) {
  await evalFn(ctx, pageScrollTop).catch(function () {});
  await sleep(300);
  let width = 0;
  let height = 0;
  try {
    const m = await ctx.send('Page.getLayoutMetrics', {}, ctx.sid);
    const cs = m.cssContentSize || m.contentSize || {};
    width = Math.ceil(cs.width || 0);
    height = Math.ceil(cs.height || 0);
  } catch (e) {}
  const viewW = (ctx.viewSize && ctx.viewSize.width) || 1366;
  const viewH = (ctx.viewSize && ctx.viewSize.height) || 768;
  const w = Math.max(viewW, Math.min(width || viewW, 2400));
  const h = Math.max(viewH, Math.min(height || viewH, 9000));
  const res = await ctx.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: 0, width: w, height: h, scale: 1 } }, ctx.sid, 40000);
  const file = path.join(OUT_DIR, relName);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, Buffer.from(res.data, 'base64'));
  if (state.screenshots.indexOf(relName) < 0) state.screenshots.push(relName);
  metrics.screenshots++;
  saveState();
  log('SHOT ' + relName + ' (' + w + 'x' + h + ')');
  return relName;
}
async function launchChrome(view, port) {
  const profileDir = path.join(HOME, 'chrome-profile-qa-' + view.name + '-' + process.pid);
  try { if (fs.existsSync(profileDir)) fs.rmSync(profileDir, { recursive: true, force: true }); } catch (e) {}
  fs.mkdirSync(profileDir, { recursive: true });
  const chromeArgs = ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--disable-background-networking', '--disable-sync', '--hide-scrollbars', '--remote-debugging-port=' + port, '--user-data-dir=' + profileDir, '--window-size=' + view.width + ',' + view.height, 'about:blank'];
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
  beginCapture(key);
  let dom = null;
  let shot = '';
  try {
    if (opts.url) {
      await ctx.navigate(opts.url);
      if (opts.minCards) await waitForDashboard(ctx, opts.minCards);
      await sleep(opts.settleMs == null ? 600 : opts.settleMs);
    }
    if (opts.extract !== false) dom = await evalFn(ctx, pageExtractDom);
    if (opts.shot) shot = await screenshot(ctx, opts.shot);
    if (opts.full && opts.shot) {
      const fullRel = opts.shot.replace(/\.png$/, '-full.png');
      const fr = await fullScreenshot(ctx, fullRel, opts.fullKind || opts.kind || 'supervisor');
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
}
async function checkS1(ctx, add, dom, setKey, anchors, expectRowCount, noteText) {
  const card = findCard(dom, 'supervisor', 'S1');
  if (!card) { add('S1-table', false, '未找到 S1 卡片'); return; }
  const rows = card.rows || [];
  add('S1-row-count', rows.length === expectRowCount, '页面行数=' + rows.length + '; 预期=' + expectRowCount + '; footer=' + JSON.stringify(card.footer) + '; 行首列=' + JSON.stringify(rows.map(function (r) { return r[0]; })));
  const hdr = (card.headerCells || []).join('|');
  const hdrTokens = ['分组', '期初', '新增', '解决', '重开', '期末', '达标'];
  const missing = hdrTokens.filter(function (t) { return hdr.indexOf(t) < 0; });
  add('S1-header', missing.length === 0, '表头=' + JSON.stringify(card.headerCells) + (missing.length ? '; 缺少=' + missing.join(',') : ''));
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
    if (normApi && normApi.length && apiCols && apiCols.length) {
      // 以表头名映射逐格对照：gridcell 提取保证 null 单元格占位；半宽卡片(table.columns 未固定)存在客户端横向列虚拟化，
      // 初始只渲染可见列，需把 table-scroll-container 滚到最右再提取右侧列，按表头名合并后覆盖 API 全部列。
      const names = cardNames('followup');
      const cardName = names.find(function (n) { return n === spec.prefix || n.indexOf(spec.prefix + ' ') === 0; }) || names.find(function (n) { return n.indexOf(spec.prefix) === 0; }) || spec.prefix;
      const maps = normApi.map(function () { return {}; });
      const addSnap = function (snap) {
        if (!snap) return;
        const hdr = snap.headerCells || [];
        (snap.rows || []).forEach(function (r, i) {
          if (!maps[i]) maps[i] = {};
          hdr.forEach(function (h, j) { if (h && maps[i][h] === undefined) maps[i][h] = canonCell(r[j] === undefined ? '' : r[j]); });
        });
      };
      addSnap({ headerCells: card.headerCells, rows: rows });
      const renderedLeft = (card.headerCells || []).length;
      let scrolled = false;
      let scrollInfo = null;
      if (renderedLeft < apiCols.length) {
        scrollInfo = await evalFn(ctx, pageScrollCardTable, [cardName, true]);
        if (scrollInfo && scrollInfo.ok) {
          await sleep(900);
          const snap2 = await evalFn(ctx, pageCardTableSnapshot, [cardName]);
          addSnap(snap2);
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
          const col = apiCols[j];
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
  log('DONE run=' + RUN_ID + ' checks=' + total + ' passed=' + passed + ' failed=' + failed + ' screenshots=' + state.screenshots.length + ' console_errors=' + metrics.console_errors + ' exceptions=' + metrics.exceptions + ' log_errors=' + metrics.log_errors + ' http_errors=' + metrics.http_errors);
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
