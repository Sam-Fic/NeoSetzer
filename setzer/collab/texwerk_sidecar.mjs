// Copyright (C) 2026-present Sam-Fic
// SPDX-License-Identifier: GPL-3.0-or-later
//
// WebSocket provider logic is modeled on TeXWerk's src/shared/provider.ts
// (MIT License, Copyright (c) 2026 Vincent Sitzmann,
// https://github.com/vsitzmann/texwerk). See the repository NOTICE file.
//
// NeoSetzer <-> TeXWerk live sync sidecar (Node.js >= 22.18).
//
// Protocol: newline-delimited JSON on stdin/stdout. Logs go to stderr only.
// - Connects to TeXWerk's native /ws endpoint WITHOUT bridge=1 so this desktop
//   user is a real person, not an "agent" mirror.
// - Loads yjs / y-protocols / lib0 from the user's own TeXWerk checkout so
//   NeoSetzer ships no npm runtime dependencies.
// - Never creates/deletes keys in doc.getMap('text') (server-only operation);
//   only edits the contents of existing Y.Text instances.
// - Offsets on the wire are Unicode code points (Python/GTK coordinates);
//   conversions to/from Yjs UTF-16 indices happen right here.

import path from 'node:path';
import readline from 'node:readline';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const MSG_SYNC = 0;
const MSG_AWARENESS = 1;
const LOCAL_ORIGIN = Symbol('neosetzer-local-origin');

function argValue(flag) {
  const i = process.argv.indexOf(flag);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : '';
}

const texwerkDir = argValue('--texwerk-dir');
if (!texwerkDir) {
  process.stderr.write('usage: texwerk_sidecar.mjs --texwerk-dir <dir>\n');
  process.exit(2);
}

const require = createRequire(path.join(texwerkDir, 'package.json'));

async function loadDep(name, probeKey) {
  const mod = await import(pathToFileURL(require.resolve(name)).href);
  if (mod && mod[probeKey] !== undefined) return mod;
  if (mod && mod.default && mod.default[probeKey] !== undefined) return mod.default;
  throw new Error(`cannot load dependency ${name}`);
}

const Y = await loadDep('yjs', 'Doc');
const syncProtocol = await loadDep('y-protocols/sync', 'writeSyncStep1');
const awarenessProtocol = await loadDep('y-protocols/awareness', 'Awareness');
const encoding = await loadDep('lib0/encoding', 'createEncoder');
const decoding = await loadDep('lib0/decoding', 'createDecoder');

function emit(msg) {
  process.stdout.write(`${JSON.stringify(msg)}\n`);
}

function cpLength(text) {
  let n = 0;
  for (const _ch of text) n++;
  return n;
}

function cpToU16(text, cpIndex) {
  if (cpIndex <= 0) return 0;
  let cp = 0;
  let u16 = 0;
  for (const ch of text) {
    if (cp >= cpIndex) break;
    u16 += ch.length;
    cp++;
  }
  return u16;
}

function u16ToCp(text, u16Index) {
  if (u16Index <= 0) return 0;
  let cp = 0;
  let u16 = 0;
  for (const ch of text) {
    const next = u16 + ch.length;
    if (next > u16Index) break;
    u16 = next;
    cp++;
  }
  return cp;
}

// Convert a Y.Text delta (UTF-16 units, relative to oldText) into non-overlapping,
// ascending code-point replacement ranges against oldText.
function deltaToEdits(oldText, delta) {
  const edits = [];
  let u16Pos = 0;
  let pending = null;
  const flush = () => {
    if (!pending) return;
    if (pending.deleteLen > 0 || pending.insert) {
      edits.push({
        from: u16ToCp(oldText, pending.u16Start),
        to: u16ToCp(oldText, pending.u16Start + pending.deleteLen),
        text: pending.insert,
      });
    }
    pending = null;
  };
  for (const op of delta || []) {
    if (op.retain !== undefined) {
      flush();
      u16Pos += op.retain;
    } else if (op.delete !== undefined) {
      if (!pending) pending = { u16Start: u16Pos, deleteLen: 0, insert: '' };
      pending.deleteLen += op.delete;
      u16Pos += op.delete;
    } else if (op.insert !== undefined) {
      if (!pending) pending = { u16Start: u16Pos, deleteLen: 0, insert: '' };
      pending.insert += op.insert;
    }
  }
  flush();
  return edits;
}

const doc = new Y.Doc();
const awareness = new awarenessProtocol.Awareness(doc);
awareness.setLocalState(null);

const textsMap = doc.getMap('text');
const commentsMap = doc.getMap('comments');

const attached = new Map(); // path -> {ytext, lastText, um, observer}
let myUser = null;
let localPresence = { file: null, cursor: null };

let ws = null;
let url = '';
let closed = false;
let helloSeen = false;
let epoch = null;
let synced = false;
let backoff = 300;
let reconnectTimer = null;

function sendBinary(bytes) {
  if (ws && ws.readyState === 1 && helloSeen) {
    ws.send(bytes);
  }
}

doc.on('update', (update, origin) => {
  if (origin === providerOrigin) return;
  const enc = encoding.createEncoder();
  encoding.writeVarUint(enc, MSG_SYNC);
  syncProtocol.writeUpdate(enc, update);
  sendBinary(encoding.toUint8Array(enc));
});

awareness.on('update', ({ added, updated, removed }, origin) => {
  if (origin === providerOrigin) return;
  const changed = added.concat(updated, removed);
  const enc = encoding.createEncoder();
  encoding.writeVarUint(enc, MSG_AWARENESS);
  encoding.writeVarUint8Array(enc, awarenessProtocol.encodeAwarenessUpdate(awareness, changed));
  sendBinary(encoding.toUint8Array(enc));
});

// Marker object used as Yjs transaction origin for updates received from the server.
const providerOrigin = { name: 'neosetzer-ws-provider' };

const localDeviceId = (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
  ? crypto.randomUUID()
  : `ns-${Math.random().toString(36).slice(2, 14)}`;

function pushLocalPresence() {
  if (!myUser) return;
  awareness.setLocalState({
    user: {
      name: myUser.name,
      color: myUser.color,
      colorLight: `${myUser.color}33`,
      device: localDeviceId,
    },
    file: localPresence.file || null,
    cursor: localPresence.cursor || null,
  });
}

function sendAwarenessSnapshot() {
  const out = [];
  const states = awareness.getStates();
  for (const [clientId, state] of states.entries()) {
    if (clientId === doc.clientID || !state || !state.user) continue;
    const name = state.user.name || 'Anonymous';
    const item = {
      clientId,
      name,
      color: state.user.color || '#3584e4',
      device: (typeof state.user.device === 'string' && state.user.device.trim())
        ? state.user.device.trim().slice(0, 80) : null,
      file: state.file || null,
      anchor: null,
      head: null,
      lastUpdated: awareness.meta.get(clientId)?.lastUpdated ?? 0,
      agent: Boolean(state.user.agent) || / · agent$/.test(name),
    };
    const cursor = state.cursor;
    if (cursor && (state.file || cursor.file)) {
      const f = state.file || cursor.file;
      const ytext = textsMap.get(f);
      if (ytext) {
        item.file = f;
        try {
          if (cursor.head) {
            const absHead = Y.createAbsolutePositionFromRelativePosition(
              Y.createRelativePositionFromJSON(cursor.head), doc);
            if (absHead && absHead.type === ytext) {
              item.head = u16ToCp(ytext.toString(), absHead.index);
            }
          }
          if (cursor.anchor) {
            const absAnchor = Y.createAbsolutePositionFromRelativePosition(
              Y.createRelativePositionFromJSON(cursor.anchor), doc);
            if (absAnchor && absAnchor.type === ytext) {
              item.anchor = u16ToCp(ytext.toString(), absAnchor.index);
            }
          }
        } catch (_err) {
          // Stale cursor relative to an old type: leave offsets null.
        }
      }
    }
    if (item.head !== null) {
      if (item.anchor === null) item.anchor = item.head;
      out.push(item);
    } else if (item.file !== null || state.user) {
      // Keep presence entries without a cursor too (member list).
      out.push(item);
    }
  }
  emit({ type: 'awareness', peers: out });
}

let awarenessTimer = null;
awareness.on('change', () => {
  if (awarenessTimer) return;
  awarenessTimer = setTimeout(() => {
    awarenessTimer = null;
    sendAwarenessSnapshot();
  }, 40);
});

// Comment threads & chat: both already live in this Y.Doc via /ws sync.
// Only the TeXWerk server mutates them (clients POST /api/comments, /api/chat),
// so snapshots here are read-only. Offsets are converted to Python/GTK code
// points right here (same convention as text_edits).
const chatArray = doc.getArray('chat');
const commentPromptsMap = doc.getMap('commentPrompts');

function resolveRelOffset(ytext, json) {
  if (!json || !ytext) return null;
  try {
    const abs = Y.createAbsolutePositionFromRelativePosition(
      Y.createRelativePositionFromJSON(json), doc);
    if (!abs || abs.type !== ytext || typeof abs.index !== 'number') return null;
    return abs.index;
  } catch (_err) {
    return null;
  }
}

function collectDiscussSnapshot() {
  const textCache = new Map(); // path -> { raw, lineStarts } (code-point line starts)
  const infoFor = (path) => {
    if (textCache.has(path)) return textCache.get(path);
    const ytext = textsMap.get(path);
    const raw = ytext ? ytext.toString() : '';
    const lineStarts = [0];
    let idx = 0;
    for (const ch of raw) {
      idx += 1;
      if (ch === '\n') lineStarts.push(idx);
    }
    const entry = { ytext, raw, lineStarts, cpLen: idx };
    textCache.set(path, entry);
    return entry;
  };
  const cpToLine = (cpOffset, lineStarts) => {
    let lo = 0;
    let hi = lineStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (lineStarts[mid] <= cpOffset) lo = mid;
      else hi = mid - 1;
    }
    return lo + 1; // 1-based
  };

  const threads = [];
  for (const [id, t] of commentsMap) {
    const path = String(t.get('path') ?? '');
    const info = infoFor(path);
    const fromU16 = resolveRelOffset(info.ytext, t.get('start'));
    const toU16 = resolveRelOffset(info.ytext, t.get('end'));
    let from = null;
    let to = null;
    if (info.ytext && fromU16 !== null && toU16 !== null) {
      from = u16ToCp(info.raw, fromU16);
      to = u16ToCp(info.raw, toU16);
      if (to <= from) { from = null; to = null; }
    }
    const line = from !== null ? cpToLine(from, info.lineStarts) : null;
    const messagesArr = t.get('messages');
    const messages = messagesArr ? messagesArr.toArray().map((m) => ({
      id: String(m?.id ?? ''),
      author: String(m?.author ?? ''),
      login: String(m?.login ?? ''),
      ts: Number(m?.ts ?? 0),
      text: String(m?.text ?? ''),
    })) : [];
    threads.push({
      id: String(id),
      path,
      from,
      to,
      line,
      quote: String(t.get('quote') ?? ''),
      author: String(t.get('author') ?? ''),
      login: String(t.get('login') ?? ''),
      createdAt: Number(t.get('createdAt') ?? 0),
      resolved: Boolean(t.get('resolved')),
      resolvedBy: t.get('resolvedBy') ?? null,
      resolvedAt: t.get('resolvedAt') ?? null,
      messages,
    });
  }
  // Match TeXWerk sortThreads: open first (path, from), resolved last (resolvedAt desc).
  threads.sort((a, b) => {
    if (a.resolved !== b.resolved) return a.resolved ? 1 : -1;
    if (a.resolved) return (b.resolvedAt || 0) - (a.resolvedAt || 0);
    if (a.path !== b.path) return a.path.localeCompare(b.path);
    return (a.from === null ? 1e15 : a.from) - (b.from === null ? 1e15 : b.from);
  });
  const chat = chatArray.toArray().map((m) => ({
    id: String(m?.id ?? ''),
    author: String(m?.author ?? ''),
    login: String(m?.login ?? ''),
    agent: Boolean(m?.agent),
    ts: Number(m?.ts ?? 0),
    text: String(m?.text ?? ''),
    mentions: Array.isArray(m?.mentions) ? m.mentions.map(String) : [],
    ...(m?.ref && typeof m.ref === 'object' ? { ref: m.ref } : {}),
  }));
  const promptPresets = [];
  for (const [id, raw] of commentPromptsMap) {
    if (!raw || typeof raw !== 'object') continue;
    const name = String(raw.name ?? '').trim();
    const template = String(raw.template ?? '');
    if (!name || !template.trim()) continue;
    promptPresets.push({
      id: String(id),
      name,
      template,
      author: String(raw.author ?? ''),
      login: String(raw.login ?? ''),
      createdAt: Number(raw.createdAt ?? 0),
      updatedAt: Number(raw.updatedAt ?? 0),
    });
  }
  promptPresets.sort((a, b) => a.name.localeCompare(b.name));
  return { threads, chat, promptPresets };
}

function emitDiscussSnapshot() {
  const { threads, chat, promptPresets } = collectDiscussSnapshot();
  emit({ type: 'discuss', comments: threads, chat, promptPresets });
}

let discussTimer = null;
function scheduleDiscussSnapshot(delay) {
  if (discussTimer) clearTimeout(discussTimer);
  discussTimer = setTimeout(() => {
    discussTimer = null;
    emitDiscussSnapshot();
  }, delay);
}

commentsMap.observeDeep(() => {
  scheduleDiscussSnapshot(80);
});

chatArray.observe(() => {
  scheduleDiscussSnapshot(40);
});

commentPromptsMap.observeDeep(() => {
  scheduleDiscussSnapshot(60);
});

// Also keep line numbers honest while people edit text above open comments.
textsMap.observeDeep(() => {
  if (!commentsMap.size) return;
  scheduleDiscussSnapshot(1500);
});

// ----------------------------------------------------- NeoSetzer AI annotations
// Stored in top-level Y.Maps (`aiAnnotations`: key -> plain JSON entry with
// Y.RelativePosition start/end; `aiAnnotationMeta`: presets, aiEnabled,
// command from WebUI, result from host). NeoSetzer is the owner of the local
// AiAnnotations models; snapshots below give Python code-point offsets.
const aiAnnotationsMap = doc.getMap('aiAnnotations');
const aiMetaMap = doc.getMap('aiAnnotationMeta');

function emitAiSnapshot() {
  const cache = new Map();
  const infoFor = (path) => {
    if (cache.has(path)) return cache.get(path);
    const ytext = textsMap.get(path);
    const text = ytext ? ytext.toString() : '';
    const lineStarts = [0];
    let cp = 0;
    for (const ch of text) {
      cp++;
      if (ch === '\n') lineStarts.push(cp);
    }
    const entry = { ytext, text, lineStarts, cpLen: cp };
    cache.set(path, entry);
    return entry;
  };
  const lineAt = (offsetCp, lineStarts) => {
    let lo = 0;
    let hi = lineStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (lineStarts[mid] <= offsetCp) lo = mid;
      else hi = mid - 1;
    }
    return lo + 1;
  };

  const out = [];
  for (const [id, raw] of aiAnnotationsMap) {
    if (!raw || typeof raw !== 'object') continue;
    const path = String(raw.path ?? '');
    if (!path) continue;
    const info = infoFor(path);
    const fromU16 = resolveRelOffset(info.ytext, raw.start);
    const toU16 = resolveRelOffset(info.ytext, raw.end);
    let from = null;
    let to = null;
    if (info.ytext && fromU16 !== null && toU16 !== null) {
      from = u16ToCp(info.text, fromU16);
      to = u16ToCp(info.text, toU16);
      if (to <= from) { from = null; to = null; }
    }
    const line = from !== null ? lineAt(from, info.lineStarts) : null;
    const endLine = from !== null ? lineAt(Math.max(from, to - 1), info.lineStarts) : null;
    out.push({
      id: String(id),
      path,
      from,
      to,
      line,
      endLine,
      number: Number(raw.number ?? 0),
      quote: from !== null ? info.text.slice(fromU16, toU16) : String(raw.quote ?? ''),
      comment: String(raw.comment ?? ''),
      preset: raw.preset ? String(raw.preset) : null,
      sent: Boolean(raw.sent),
      author: String(raw.author ?? ''),
      login: String(raw.login ?? ''),
      createdAt: Number(raw.createdAt ?? 0),
      updatedAt: Number(raw.updatedAt ?? 0),
    });
  }
  emit({ type: 'ai_annotations', annotations: out });
}

let aiTimer = null;
function scheduleAiSnapshot(delay) {
  if (aiTimer) clearTimeout(aiTimer);
  aiTimer = setTimeout(() => {
    aiTimer = null;
    try {
      emitAiSnapshot();
    } catch (err) {
      process.stderr.write(`ai snapshot error: ${err?.stack || err}\n`);
    }
  }, delay);
}

aiAnnotationsMap.observeDeep(() => scheduleAiSnapshot(60));
textsMap.observeDeep(() => {
  if (aiAnnotationsMap.size) scheduleAiSnapshot(1200);
});

let lastAiCommandCid = null;
aiMetaMap.observe((ev) => {
  if (!ev.keysChanged.has('command')) return;
  if (!synced) return; // Ignore persisted commands replayed during initial sync.
  const cmd = aiMetaMap.get('command');
  if (!cmd || typeof cmd !== 'object') return;
  const cid = String(cmd.cid ?? '');
  if (!cid || cid === lastAiCommandCid) return;
  lastAiCommandCid = cid;
  const ts = Number(cmd.ts ?? 0);
  if (ts && Date.now() - ts > 60_000) return; // Never run stale send requests.
  emit({
    type: 'ai_command',
    cid,
    action: String(cmd.action ?? ''),
    ids: Array.isArray(cmd.ids) ? cmd.ids.map(String) : [],
    by: String(cmd.by ?? ''),
    ts,
  });
});

function publishAiFromHost(msg) {
  const items = Array.isArray(msg.items) ? msg.items : [];
  const presets = Array.isArray(msg.presets) ? msg.presets : [];
  const aiEnabled = msg.aiEnabled !== false;
  // 写不进 Y.Map 的项：不改「丢弃」行为（不在共享工程里的文件确实不该同步），
  // 但必须留痕并回传给主机，否则主机以为已经发布、网页端其实看不到。
  const skipped = [];
  doc.transact(() => {
    if (JSON.stringify(aiMetaMap.get('presets') ?? null) !== JSON.stringify(presets)) {
      aiMetaMap.set('presets', presets);
    }
    if (Boolean(aiMetaMap.get('aiEnabled') ?? true) !== aiEnabled) {
      aiMetaMap.set('aiEnabled', aiEnabled);
    }
    if (!aiMetaMap.has('hostTs')) aiMetaMap.set('hostTs', Date.now());
    for (const item of items) {
      if (!item || !item.id || !item.path) {
        skipped.push({ id: String(item?.id ?? ''), path: String(item?.path ?? ''), reason: 'malformed' });
        continue;
      }
      const key = String(item.id);
      const ytext = textsMap.get(String(item.path));
      if (!ytext) {
        skipped.push({ id: key, path: String(item.path), reason: 'not-attached' });
        continue;
      }
      const text = ytext.toString();
      const fromCp = Math.max(0, Math.min(Number(item.from ?? 0), cpLength(text)));
      const toCp = Math.max(fromCp, Math.min(Number(item.to ?? 0), cpLength(text)));
      if (toCp <= fromCp) {
        skipped.push({ id: key, path: String(item.path), reason: 'collapsed', from: fromCp, to: toCp });
        continue;
      }
      const u16From = cpToU16(text, fromCp);
      const u16To = cpToU16(text, toCp);
      const prev = aiAnnotationsMap.get(key) || {};
      // Field LWW: a web edit newer than Python's last model change wins for
      // text fields, while Python's marks stay authoritative for positions.
      const itemUpd = Number(item.updatedAt || 0);
      const prevUpd = Number(prev.updatedAt || 0);
      const webNewer = prev.comment !== undefined && prevUpd > itemUpd;
      const next = {
        path: String(item.path),
        start: Y.relativePositionToJSON(Y.createRelativePositionFromTypeIndex(ytext, u16From, 0)),
        end: Y.relativePositionToJSON(Y.createRelativePositionFromTypeIndex(ytext, u16To, -1)),
        number: Number(item.number ?? 0),
        quote: String(item.quote ?? ''),
        comment: webNewer ? String(prev.comment ?? '') : String(item.comment ?? ''),
        preset: webNewer ? (prev.preset ? String(prev.preset) : null) : (item.preset ? String(item.preset) : null),
        sent: webNewer ? Boolean(prev.sent) : Boolean(item.sent),
        author: String(prev.author || item.author || 'NeoSetzer'),
        login: String(prev.login || item.login || 'neosetzer'),
        createdAt: Number(prev.createdAt || item.createdAt || Date.now()),
        updatedAt: webNewer ? prevUpd : Math.max(itemUpd, prevUpd),
      };
      if (JSON.stringify(prev) !== JSON.stringify(next)) aiAnnotationsMap.set(key, next);
    }
    if (Array.isArray(msg.remove)) {
      for (const id of msg.remove) {
        const key = String(id);
        if (aiAnnotationsMap.has(key)) aiAnnotationsMap.delete(key);
      }
    }
  }, LOCAL_ORIGIN);
  if (skipped.length) {
    const detail = skipped.map((s) => s.id + '@' + s.path + ':' + s.reason).join(', ');
    process.stderr.write('ai publish skipped ' + skipped.length + ' annotation(s): ' + detail + '\n');
    emit({ type: 'ai_publish_skipped', items: skipped });
  }
}

textsMap.observe((ev) => {
  const added = [];
  const removed = [];
  for (const [key, change] of ev.changes.keys.entries()) {
    if (change.action === 'add') added.push(key);
    else if (change.action === 'delete') removed.push(key);
  }
  if (added.length || removed.length) emit({ type: 'files_changed', added, removed });
});

function sendUndoState(path, entry) {
  emit({
    type: 'undo_state',
    path,
    can_undo: entry.um.canUndo(),
    can_redo: entry.um.canRedo(),
  });
}

// Y.UndoManager updates its stacks in afterTransaction (after per-type
// observers run). Deferring to a 0ms timer makes canUndo/canRedo reflect the
// edit that just fired the observer; coalesces bursts of edits into one emit.
const undoStateTimers = new Map();
function scheduleUndoState(path, entry) {
  if (undoStateTimers.has(path)) clearTimeout(undoStateTimers.get(path));
  const timer = setTimeout(() => {
    undoStateTimers.delete(path);
    if (attached.get(path) === entry) sendUndoState(path, entry);
  }, 0);
  undoStateTimers.set(path, timer);
}

function attachText(filePath) {
  if (attached.has(filePath)) {
    const entry = attached.get(filePath);
    emit({ type: 'attached', path: filePath, text: entry.lastText, exists: true });
    return;
  }
  const ytext = textsMap.get(filePath);
  if (!ytext || !(ytext instanceof Y.Text)) {
    emit({ type: 'attach_missing', path: filePath });
    return;
  }
  const entry = { ytext, lastText: ytext.toString(), um: null, observer: null };
  entry.um = new Y.UndoManager(ytext, {
    trackedOrigins: new Set([LOCAL_ORIGIN]),
    captureTimeout: 500,
  });
  entry.observer = (ev) => {
    const origin = ev.transaction.origin;
    const isLocal = origin === LOCAL_ORIGIN;
    if (!isLocal) {
      const edits = deltaToEdits(entry.lastText, ev.delta || []);
      entry.lastText = ytext.toString();
      emit({
        type: 'text_edits',
        path: filePath,
        edits,
        origin: origin === entry.um ? 'undo' : 'remote',
      });
    } else {
      entry.lastText = ytext.toString();
    }
    scheduleUndoState(filePath, entry);
  };
  ytext.observe(entry.observer);
  attached.set(filePath, entry);
  emit({ type: 'attached', path: filePath, text: entry.lastText, exists: true });
}

function detachText(filePath) {
  const entry = attached.get(filePath);
  if (!entry) return;
  if (undoStateTimers.has(filePath)) {
    clearTimeout(undoStateTimers.get(filePath));
    undoStateTimers.delete(filePath);
  }
  try { entry.ytext.unobserve(entry.observer); } catch (_err) { /* ignore */ }
  entry.um.destroy();
  attached.delete(filePath);
}

function handleBinary(data) {
  try {
    const dec = decoding.createDecoder(data);
    const type = decoding.readVarUint(dec);
    if (type === MSG_SYNC) {
      const enc = encoding.createEncoder();
      encoding.writeVarUint(enc, MSG_SYNC);
      const kind = syncProtocol.readSyncMessage(dec, enc, doc, providerOrigin);
      if (encoding.length(enc) > 1) sendBinary(encoding.toUint8Array(enc));
      if (kind === syncProtocol.messageYjsSyncStep2 && !synced) {
        synced = true;
        emit({ type: 'synced' });
        emitDiscussSnapshot();
      }
    } else if (type === MSG_AWARENESS) {
      awarenessProtocol.applyAwarenessUpdate(
        awareness, decoding.readVarUint8Array(dec), providerOrigin);
    }
  } catch (err) {
    process.stderr.write(`bad sync frame: ${err?.message || err}\n`);
  }
}

function startSync() {
  const enc = encoding.createEncoder();
  encoding.writeVarUint(enc, MSG_SYNC);
  syncProtocol.writeSyncStep1(enc, doc);
  sendBinary(encoding.toUint8Array(enc));
  pushLocalPresence();
}

function connect(targetUrl) {
  url = targetUrl || url;
  if (!url || closed) return;
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  emit({ type: 'status', status: 'connecting' });
  const sock = new WebSocket(url);
  ws = sock;
  sock.binaryType = 'arraybuffer';
  helloSeen = false;

  sock.onopen = () => {
    backoff = 300;
    emit({ type: 'status', status: 'connected' });
  };
  sock.onmessage = (message) => {
    if (ws !== sock) return;
    if (typeof message.data === 'string') {
      let ev;
      try { ev = JSON.parse(message.data); } catch (_err) { return; }
      if (ev.t === 'hello') {
        if (epoch !== null && ev.epoch !== epoch) {
          closed = true;
          if (ws === sock) ws = null;
          sock.close();
          emit({ type: 'reset', epoch: ev.epoch });
          emit({ type: 'status', status: 'closed', detail: 'epoch_changed' });
          return;
        }
        epoch = ev.epoch;
        helloSeen = true;
        if (ev.you) myUser = ev.you;
        emit({ type: 'hello', event: ev });
        startSync();
        return;
      }
      emit({ type: 'event', event: ev });
      return;
    }
    if (!helloSeen) return;
    handleBinary(new Uint8Array(message.data));
  };
  sock.onclose = (event) => {
    if (ws === sock) ws = null;
    synced = false;
    helloSeen = false;
    awarenessProtocol.removeAwarenessStates(
      awareness,
      Array.from(awareness.getStates().keys()).filter((id) => id !== doc.clientID),
      providerOrigin,
    );
    if (closed) return;
    emit({ type: 'status', status: 'disconnected', detail: event.reason || '', code: event.code });
    if (event.code === 4403 || event.code === 4404 || event.code === 4400 || event.code === 4401) {
      closed = true;
      emit({ type: 'status', status: 'closed', detail: `ws_${event.code}` });
      return;
    }
    reconnectTimer = setTimeout(() => connect(url), backoff);
    backoff = Math.min(backoff * 2, 5000);
  };
  sock.onerror = () => { /* onclose follows */ };
}

function applyLocalReplace(msg) {
  const entry = attached.get(msg.path);
  if (!entry) return;
  const from = Math.max(0, Number(msg.from) || 0);
  const to = Math.max(from, Number(msg.to ?? from) || from);
  const text = typeof msg.text === 'string' ? msg.text : '';
  // Clamp against current lastText so stale offsets can never throw.
  const curCpLen = cpLength(entry.lastText);
  const f = Math.min(from, curCpLen);
  const t = Math.min(to, curCpLen);
  const u16From = cpToU16(entry.lastText, f);
  const u16To = cpToU16(entry.lastText, t);
  doc.transact(() => {
    if (u16To > u16From) entry.ytext.delete(u16From, u16To - u16From);
    if (text) entry.ytext.insert(u16From, text);
  }, LOCAL_ORIGIN);
  entry.lastText = entry.ytext.toString();
  // Update python-side mirror expectation implicitly via next ack; also let
  // Python know exact Y.Text length if it wants to sanity-check.
  emit({ type: 'local_ack', path: msg.path, seq: msg.seq || 0 });
}

function setPresence(msg) {
  localPresence.file = msg.path || null;
  if (msg.path && msg.head !== null && msg.head !== undefined) {
    const ytext = textsMap.get(msg.path);
    if (ytext) {
      const text = ytext.toString();
      const headU16 = cpToU16(text, Math.min(msg.head, cpLength(text)));
      const anchorCp = msg.anchor !== null && msg.anchor !== undefined ? msg.anchor : msg.head;
      const anchorU16 = cpToU16(text, Math.min(anchorCp, cpLength(text)));
      localPresence.cursor = {
        anchor: Y.relativePositionToJSON(Y.createRelativePositionFromTypeIndex(ytext, anchorU16)),
        head: Y.relativePositionToJSON(Y.createRelativePositionFromTypeIndex(ytext, headU16)),
      };
    } else {
      localPresence.cursor = null;
    }
  } else {
    localPresence.cursor = null;
  }
  pushLocalPresence();
}

function handleCommand(msg) {
  switch (msg.cmd) {
    case 'connect':
      closed = false;
      connect(msg.url);
      break;
    case 'attach':
      attachText(msg.path);
      break;
    case 'detach':
      detachText(msg.path);
      break;
    case 'local_replace':
      applyLocalReplace(msg);
      break;
    case 'local_batch': {
      // Several replacements in one transaction (e.g. initial buffer merge).
      const entry = attached.get(msg.path);
      if (!entry) break;
      const ops = Array.isArray(msg.edits) ? msg.edits.slice() : [];
      doc.transact(() => {
        for (const op of ops.reverse()) {
          const curText = entry.ytext.toString();
          const f = Math.min(Math.max(0, op.from || 0), cpLength(curText));
          const t = Math.min(Math.max(f, op.to || 0), cpLength(curText));
          const u16From = cpToU16(curText, f);
          const u16To = cpToU16(curText, t);
          if (u16To > u16From) entry.ytext.delete(u16From, u16To - u16From);
          if (op.text) entry.ytext.insert(u16From, op.text);
        }
      }, LOCAL_ORIGIN);
      entry.lastText = entry.ytext.toString();
      break;
    }
    case 'undo': {
      const entry = attached.get(msg.path);
      if (entry) {
        entry.um.undo();
        entry.lastText = entry.ytext.toString();
      }
      break;
    }
    case 'redo': {
      const entry = attached.get(msg.path);
      if (entry) {
        entry.um.redo();
        entry.lastText = entry.ytext.toString();
      }
      break;
    }
    case 'awareness':
      setPresence(msg);
      break;
    case 'request_awareness':
      if (awarenessTimer) { clearTimeout(awarenessTimer); awarenessTimer = null; }
      sendAwarenessSnapshot();
      break;
    case 'request_discuss':
      if (discussTimer) { clearTimeout(discussTimer); discussTimer = null; }
      // 同步完成前 Y.Doc 里的评论/聊天还不可信；收到 sync step2 时会自动推一次完整快照。
      if (synced) emitDiscussSnapshot();
      break;
    case 'request_ai_annotations':
      if (aiTimer) { clearTimeout(aiTimer); aiTimer = null; }
      emitAiSnapshot();
      break;
    case 'publish_ai':
      publishAiFromHost(msg);
      break;
    case 'ai_result':
      aiMetaMap.set('result', {
        cid: String(msg.cid || ''),
        ok: msg.ok !== false,
        message: String(msg.message || ''),
        ts: Date.now(),
      });
      break;
    case 'flush_barrier': {
      // Prior stdin commands (local_replace/local_batch) already ran and their
      // doc.on('update') handlers queued WS frames. Wait for the WS send buffer
      // to drain, plus a short settle window for the server to process frames
      // and run transactions, then notify Python so persistAll() sees them.
      const barrierId = msg.id;
      const checkDrained = () => {
        if (ws && ws.readyState === 1) {
          if (ws.bufferedAmount === 0) {
            setTimeout(() => emit({ type: 'barrier', id: barrierId }), 40);
          } else {
            setTimeout(checkDrained, 10);
          }
        } else {
          emit({ type: 'barrier', id: barrierId });
        }
      };
      checkDrained();
      break;
    }
    case 'close':
      shutdown();
      break;
    default:
      break;
  }
}

function shutdown() {
  if (closed && ws === null) process.exit(0);
  closed = true;
  if (reconnectTimer) clearTimeout(reconnectTimer);
  for (const path of Array.from(attached.keys())) detachText(path);
  awarenessProtocol.removeAwarenessStates(awareness, [doc.clientID], 'destroy');
  try { ws?.close(1000, 'bye'); } catch (_err) { /* ignore */ }
  ws = null;
  setTimeout(() => process.exit(0), 200).unref();
}

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', (line) => {
  if (!line.trim()) return;
  let msg;
  try { msg = JSON.parse(line); } catch (_err) { return; }
  try {
    handleCommand(msg);
  } catch (err) {
    process.stderr.write(`command error (${msg.cmd}): ${err?.stack || err}\n`);
    emit({ type: 'command_error', cmd: msg.cmd, detail: String(err?.message || err) });
  }
});
rl.on('close', () => shutdown());
