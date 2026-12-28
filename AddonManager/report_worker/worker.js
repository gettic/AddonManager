// Guide reports for All-in-One Guide (Cloudflare Worker + D1). Public on purpose: this is
// everything the server does with a report.
//
// A player who found a wrong guide step presses Send on the addon's Report page (the Addon
// Manager sends it later) or pastes the report line into the web page below. This Worker
// checks the line and files it as a GitHub issue, so players need no GitHub account.
//
//   POST /report  {"v": 1, "a": "AllinOneGuide", "r": "AOGR2 rid=...;ck=..."}   (Addon Manager)
//     201 filed, 202 saved (GitHub was busy: posted later by the cron), 400 not a report,
//     409 already received, 413 too big, 429 today's cap reached or too fast, 503 try later.
//   GET  /  or /report   the web page (a form; Cloudflare Turnstile against bots)
//   POST /report  (form: r, agree, cf-turnstile-response)                         (web page)
//   POST /data    game data pages (Addon Manager; see "game data" below; private D1 DATA)
//
// Checks: size, the "AOGR2 " start, the allowed characters, the field names (unknown short ones
// are kept as plain codes, see EXTRA_*; the realm rl is dropped), the Adler-32
// checksum (the same as the addon's), the note's length, one issue per report id (D1), a
// daily cap (REPORT_CAP). Names: a "Name-Realm" in the note is removed (the line is rebuilt
// with a new checksum) and the issue gets the needs-review label; so does a note with a
// rude word. The issue body is written here from the checked line, inside code blocks, so
// nothing in it can mention anyone, link or load an image.
//
// Stored (D1): per report id the day, the way it came (app / web), the state and the issue
// number; the line itself only while it waits for GitHub. Never stored or logged: the IP
// address, headers, request.cf (location). The IP is only used, never kept, as the key of the
// optional rate limit. No console.log.
//
// Settings (wrangler.toml [vars]): REPO, REPORT_CAP, TURNSTILE_SITE_KEY (public).
// Secrets (npx wrangler secret put ...; never in a file): GITHUB_TOKEN, TURNSTILE_SECRET.
// Bindings: D1 database as DB (schema.sql), optional rate limit REPORT_LIMIT.

const MAX_BODY = 4096;
const MAX_LEN = 1500;
const NOTE_MAX = 200;
const ADDONS = new Set(["AllinOneGuide"]);
const LINE_RE = /^AOGR2 rid=([a-z0-9]{1,16});[A-Za-z0-9 .,:_\/+()'!?\-%=;]*;ck=([0-9a-f]{8})$/;
// The fields of the line (DB\Serializer.lua kind R2), in order.
const FIELDS = ["rid", "v", "c", "st", "lang", "ab", "pk", "pv", "fv", "rt", "sid", "sh", "inc", "qs",
  "cnd", "lv", "xp", "fa", "ra", "cl", "hc", "map", "x", "y", "r", "d", "noloc", "npc", "ki", "cf", "l3",
  "ss", "ty", "pos", "dt", "bg", "ts", "qo", "pre", "ql", "qi", "it", "aw", "ah", "av", "ay", "br", "fc",
  "nd", "ps", "rl", "sp", "set",
  "eng", "note"];
const FIELD_SET = new Set(FIELDS);
// The newer known fields (short codes): checked for a Name-Realm like unknown fields.
const NEW_FIELDS = new Set(["ss", "ty", "pos", "dt", "bg", "ts", "qo", "pre", "ql", "qi", "it", "aw", "ah",
  "av", "ay", "br", "fc", "nd", "ps", "rl", "sp", "set"]);
// Never on a public issue (or in D1): the player's realm.
const PRIVATE_FIELDS = ["rl"];
// Fields a newer addon may add before this list knows them: kept when short and plain, else
// that one field is dropped (the report is never refused for it).
const EXTRA_KEY_RE = /^[a-z][a-z0-9]{0,5}$/;
const EXTRA_VALUE_RE = /^[A-Za-z0-9.,:_\/+\-]{0,80}$/;   // the raw value: no %XX bytes, no spaces
const EXTRA_MAX = 16;
// Unknown field names that would carry the realm: always dropped.
const EXTRA_BLOCKED = new Set(["ck", "realm", "rlm", "rn"]);
const TYPES = {
  coords: "Wrong place on the map", order: "Wrong order", missing: "Quest isn't there",
  notick: "Step doesn't tick", text: "Text is wrong", danger: "Dangerous spot", other: "Something else",
};
// A character name with its realm, the way the game writes it ("Name-Realm"), maybe with
// accents; realms may have no space ("ArgentDawn") and may end in digits ("Area52"). No \b here: it
// only knows A-Z, so it would miss a name or realm that starts or ends with an accented letter.
const NAME_REALM_RE = /(?<![\p{L}\p{N}_])\p{Lu}\p{Ll}{1,11}-\p{Lu}\p{L}[\p{L}\p{N}']{1,23}(?![\p{L}\p{N}_])/gu;
// A basic list (English and Danish) for the needs-review label; nothing is removed for these.
const RUDE = ["fuck", "fucking", "shit", "cunt", "bitch", "asshole", "bastard", "dick", "pussy",
  "whore", "slut", "nigger", "nigga", "faggot", "fag", "retard", "kys", "kill yourself",
  "lort", "fisse", "luder", "kælling", "pik", "røvhul", "spasser", "bøsserøv"];

// ---------------------------------------------------------------- the line
export function adler32(text) {
  let a = 1, b = 0;
  for (const byte of new TextEncoder().encode(text)) {
    a = (a + byte) % 65521;
    b = (b + a) % 65521;
  }
  return b.toString(16).padStart(4, "0") + a.toString(16).padStart(4, "0");
}

// The addon's strict escaping (DB\Serializer.lua StrictEscape): every byte outside a small
// plain set becomes %XX.
export function strictEscape(text) {
  let out = "";
  for (const byte of new TextEncoder().encode(text)) {
    const c = String.fromCharCode(byte);
    out += /[A-Za-z0-9 .,:_\/+()'!?-]/.test(c) ? c : "%" + byte.toString(16).toUpperCase().padStart(2, "0");
  }
  return out;
}

function unescapeValue(v) {
  const bytes = [];
  for (let i = 0; i < v.length; i++) {
    if (v[i] === "%" && /^[0-9A-Fa-f]{2}$/.test(v.slice(i + 1, i + 3))) {
      bytes.push(parseInt(v.slice(i + 1, i + 3), 16));
      i += 2;
    } else {
      bytes.push(v.charCodeAt(i));
    }
  }
  return new TextDecoder().decode(new Uint8Array(bytes));
}

// The checked fields ({rid, ab, note, ...} as plain text) and the order they came in, or null.
// extra = unknown fields kept; dropped = unknown fields left out (droppedKeys: their names when
// plain). null only for a broken line: never for a newer field.
export function parseLine(line) {
  if (typeof line !== "string" || line.length > MAX_LEN) return null;
  const m = LINE_RE.exec(line);
  if (!m) return null;
  const body = line.slice(0, -";ck=".length - 8);
  if (adler32(body) !== m[2]) return null;
  const fields = {};
  const order = [];
  const extra = [];
  const droppedKeys = [];
  const seen = new Set();
  let dropped = 0;
  for (const part of body.slice("AOGR2 ".length).split(";")) {
    const eq = part.indexOf("=");
    if (eq < 1) return null;
    const key = part.slice(0, eq);
    if (seen.has(key)) return null;
    seen.add(key);
    const raw = part.slice(eq + 1);
    if (!FIELD_SET.has(key)) {
      const plainKey = EXTRA_KEY_RE.test(key) && !EXTRA_BLOCKED.has(key);
      if (!plainKey || !EXTRA_VALUE_RE.test(raw) || extra.length >= EXTRA_MAX) {
        dropped++;
        if (plainKey) droppedKeys.push(key);
        continue;
      }
      extra.push(key);
    }
    fields[key] = unescapeValue(raw);
    order.push(key);
  }
  if (fields.rid !== m[1]) return null;
  if (fields.note !== undefined && [...fields.note].length > NOTE_MAX) return null;
  return { fields, order, extra, dropped, droppedKeys };
}

// The line again from fields (after a name was removed), with a new checksum.
export function buildLine(fields, order) {
  const body = "AOGR2 " + order.filter((k) => fields[k] !== undefined)
    .map((k) => k + "=" + strictEscape(String(fields[k]))).join(";");
  return body + ";ck=" + adler32(body);
}

// Removes Name-Realm from the note (and drops a newer/unknown field holding one); drops the
// realm (rl); rounds x / y and the arrow's map target (aw) to whole percent; flags rude words.
// Issues show no time of day either: the only date kept is the day (D1) and none goes in the body.
// -> {line, fields, removed, rude, extra, dropped, droppedKeys}
const NAME_REALM_ONE = new RegExp(NAME_REALM_RE.source, "u");
const AW_PLACE_RE = /^([a-z]+:\d+,)(\d{1,3}(?:\.\d+)?),(\d{1,3}(?:\.\d+)?)$/;

export function cleanReport(parsed) {
  const fields = { ...parsed.fields };
  let removed = false;
  let rude = false;
  const extraSet = new Set(parsed.extra || []);
  // The realm (rl) is dropped; so is any newer / unknown field holding it (3+ letters, any case).
  const realm = typeof fields.rl === "string" && fields.rl.trim().length >= 3 ? fields.rl.trim().toLowerCase() : "";
  for (const k of PRIVATE_FIELDS) delete fields[k];
  for (const k of Object.keys(fields)) {
    if ((NEW_FIELDS.has(k) || extraSet.has(k)) &&
        (NAME_REALM_ONE.test(fields[k]) || (realm && fields[k].toLowerCase().includes(realm)))) {
      delete fields[k];
      removed = true;
    }
  }
  const extra = (parsed.extra || []).filter((k) => fields[k] !== undefined);
  if (fields.note) {
    const cleaned = fields.note.replace(NAME_REALM_RE, () => {
      removed = true;
      return "[name removed]";
    });
    if (removed) fields.note = cleaned;
    const low = " " + fields.note.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ") + " ";
    rude = RUDE.some((w) => low.includes(" " + w + " "));
  }
  // Public issues get a vaguer place: the map x / y rounded to whole percent.
  for (const k of ["x", "y"]) {
    if (fields[k] !== undefined && /^\d{1,3}(\.\d+)?$/.test(fields[k])) fields[k] = String(Math.round(Number(fields[k])));
  }
  // The arrow's target as a map place ("ext:1429,41.2,65.0"): the same whole percent.
  const aw = fields.aw !== undefined ? AW_PLACE_RE.exec(fields.aw) : null;
  if (aw) fields.aw = aw[1] + Math.round(Number(aw[2])) + "," + Math.round(Number(aw[3]));
  return {
    line: buildLine(fields, parsed.order), fields, removed, rude,
    extra, dropped: parsed.dropped || 0, droppedKeys: parsed.droppedKeys || [],
  };
}

// ---------------------------------------------------------------- the issue
function plain(text, max) {
  // one line, only harmless characters (titles)
  return String(text || "").replace(/[^A-Za-z0-9 ._\/:-]/g, "").slice(0, max);
}

function fenced(text) {
  // inside a code block nothing renders; backticks are swapped so the block can't be closed
  return "````text\n" + String(text).replace(/`/g, "'") + "\n````";
}

export function issueFor(clean, via, repo) {
  const f = clean.fields;
  const what = TYPES[f.ab] || TYPES.other;
  const title = `[Report] ${plain(f.pk || "?", 40)}/${plain(f.sid || "?", 40)}: ${what}`;
  const labels = ["guide-report", "needs-triage", "type:" + (TYPES[f.ab] ? f.ab : "other"),
    via === "web" ? "via-web" : "via-app"];
  if (clean.removed || clean.rude) labels.push("needs-review");
  const parts = [
    "### Report line", "", fenced(clean.line), "",
    "### What is wrong?", "", what, "",
    "### Anything else?", "",
    f.note ? fenced(f.note) : "_No response_", "",
    "### Licence", "",
    "- [X] I agree that what I report here may be used to fix the guides under the addon's licence " +
      "(GNU GPL, version 3 or later).", "",
    "---",
    via === "web"
      ? "_Sent through the report web page (no GitHub account needed). There is no reporter to ask; decide from the line._"
      : "_Sent by the Addon Manager (no GitHub account needed). There is no reporter to ask; decide from the line._",
  ];
  // field names here are a-z / 0-9 only (EXTRA_KEY_RE): nothing in them can render
  if (clean.extra && clean.extra.length) {
    parts.push(`_Newer fields this server doesn't list yet: ${clean.extra.join(", ")} (decide from the line)._`);
  }
  if (clean.dropped) {
    const names = clean.droppedKeys.length ? ": " + clean.droppedKeys.join(", ") : "";
    parts.push(`_Left out by the server (too long or not plain): ${clean.dropped} field(s)${names}._`);
  }
  if (clean.removed) parts.push("_A character name was removed from the report before posting._");
  if (clean.rude) parts.push("_The note may hold a rude word: check it before replying._");
  return { title, body: parts.join("\n"), labels, repo };
}

async function fileIssue(env, issue) {
  // -> issue number, or null (GitHub busy / down: try later)
  if (!env.GITHUB_TOKEN) return null;
  const res = await fetch(`https://api.github.com/repos/${issue.repo}/issues`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "aog-report-worker",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ title: issue.title, body: issue.body, labels: issue.labels }),
  });
  if (res.status !== 201) return null;
  const data = await res.json();
  return typeof data.number === "number" ? data.number : null;
}

// ---------------------------------------------------------------- storing and filing
function today() {
  return new Date().toISOString().slice(0, 10);
}

// The whole path for one checked line: dedupe, cap, file (or keep for the cron).
// -> {status, issue?}
export async function take(env, line, via) {
  const parsed = parseLine(line);
  if (!parsed) return { status: 400 };
  const clean = cleanReport(parsed);
  const rid = parsed.fields.rid;
  const day = today();
  const cap = Number.parseInt(env.REPORT_CAP || "30", 10) || 30;
  const repo = env.REPO || "gettic/All-in-One-Guide";
  try {
    if (await env.DB.prepare("SELECT 1 FROM reports WHERE rid = ?1").bind(rid).first()) return { status: 409 };
    const n = await env.DB.prepare("SELECT COUNT(*) AS n FROM reports WHERE day = ?1").bind(day).first("n");
    if ((n || 0) >= cap) return { status: 429 };
    // claim the id first (a second copy at the same moment gets 409)
    const ins = await env.DB.prepare(
      "INSERT OR IGNORE INTO reports (rid, day, via, state, line, tries) VALUES (?1, ?2, ?3, 'pending', ?4, 0)"
    ).bind(rid, day, clean.removed ? via + REVIEW : via, clean.line).run();
    if (ins.meta && ins.meta.changes === 0) return { status: 409 };
  } catch {
    return { status: 503 };
  }
  let number = null;
  try {
    number = await fileIssue(env, issueFor(clean, via, repo));
  } catch {
    number = null;
  }
  try {
    if (number) {
      await env.DB.prepare("UPDATE reports SET state = 'filed', issue = ?2, line = NULL, via = replace(via, '+review', '') WHERE rid = ?1")
        .bind(rid, number).run();
      return { status: 201, issue: number, repo };
    }
    await env.DB.prepare("UPDATE reports SET tries = tries + 1 WHERE rid = ?1").bind(rid).run();
  } catch {
    // the row stays pending; the cron files it
  }
  return { status: 202 };
}

// Kept behind via while a report waits for GitHub: its stored line is already cleaned, so
// retry() couldn't tell any more that a name was removed (label "needs-review").
const REVIEW = "+review";

// Cron: files reports GitHub didn't take at once (at most 10 a run; gives up after 20 tries).
export async function retry(env) {
  const repo = env.REPO || "gettic/All-in-One-Guide";
  const rows = await env.DB.prepare(
    "SELECT rid, via, line FROM reports WHERE state = 'pending' AND line IS NOT NULL ORDER BY day LIMIT 10"
  ).all();
  for (const row of rows.results || []) {
    const parsed = parseLine(row.line);
    if (!parsed) {
      await env.DB.prepare("UPDATE reports SET state = 'dropped', line = NULL WHERE rid = ?1").bind(row.rid).run();
      continue;
    }
    let number = null;
    try {
      const clean = cleanReport(parsed);
      if (row.via.endsWith(REVIEW)) clean.removed = true;
      number = await fileIssue(env, issueFor(clean, row.via.replace(REVIEW, ""), repo));
    } catch {
      number = null;
    }
    if (number) {
      await env.DB.prepare("UPDATE reports SET state = 'filed', issue = ?2, line = NULL, via = replace(via, '+review', '') WHERE rid = ?1")
        .bind(row.rid, number).run();
    } else {
      await env.DB.prepare(
        "UPDATE reports SET tries = tries + 1, state = CASE WHEN tries + 1 >= 20 THEN 'dropped' ELSE state END, " +
        "line = CASE WHEN tries + 1 >= 20 THEN NULL ELSE line END WHERE rid = ?1"
      ).bind(row.rid).run();
      break; // GitHub is still down: the rest waits for the next run
    }
  }
}

// ---------------------------------------------------------------- game data (POST /data)
// All-in-One Guide's sealed "AOGD1" pages, sent by the Addon Manager (am\gather.py) while WoW
// is closed. Stored in a PRIVATE D1 database (binding DATA, data_schema.sql): rid, sid, page and
// the UTC day only. Never published: only merged facts go into the guide packs. Raw pages are
// deleted after 75 days (cleanUp, from the cron). No IP, headers, user agent or request.cf.
//
//   POST /data  {"v": 1, "sid": "<12 a-z0-9>", "pages": ["AOGD1 rid=...", ...]}  (<= 30 pages)
//     200 {"took": [...], "dup": [...], "bad": [...], "over": [...]}  (page ids)
//     400 not a request, 413 too big, 429 too fast / today's total cap, 503 try later.
//   "over" = this sender code's daily limit (DATA_SID_CAP): the app sends them the next day.
//   A blocked sender code (blocked_sids) gets every page as "bad".
const DATA_MAX_BODY = 110 * 1024;
const PAGE_MAX = 3000;
const PAGES_MAX = 30;
const PAGE_RE = /^AOGD1 rid=([a-z0-9]+);h=1;[A-Za-z0-9 .,:_\/+()'!?\-%=;]+ AOGD1 ck=([0-9a-f]{8})$/;
const SID_RE = /^[a-z0-9]{12}$/;
const KEEP_DAYS = 75;   // raw game data pages only (2000 a day x 3 KB x 75 = ~450 MB, under the free 500 MB)
// The page's field names: All-in-One Guide's DB\Serializer.lua kinds.D1 (keep the same).
export const D1_KEYS = new Set([
  "rid", "h", "ad", "v", "b", "fac", "cls", "race", "realm", "loc", "day", "cnt", "k", "q", "npc", "obj", "ins", "from", "m",
  "x", "y", "c", "n", "xp", "mo", "pl", "ql", "it", "loot", "got", "cu", "sh", "gray", "cloth", "herb", "ore", "pk", "s",
  "t", "fn", "tn", "sec", "lo", "hi", "cl", "fa", "gain", "sp", "sk", "lv", "dif", "tries", "ups", "sv", "rc", "sup",
  "min", "boss", "qs", "pz", "pn", "dd", "gs", "gx", "rt", "gph",
  "e", "st", "skp", "und", "nd", "bk", "spc", "ns", "hs", "fl", "wk", "hr", "mt", "sw", "ft", "dev", "pct", "rd", "kv",
  "ms", "rf", "uk", "on", "fe", "msg", "at", "stk", "tt", "nq", "oi", "why", "ch", "sz", "ct", "cf", "ml", "hc", "cn",
  "cb", "eq", "stt", "am", "qcu", "vcu", "dcu", "mcu", "gv", "sks", "re", "ca", "ea", "pv", "af",
  // rev 8 (Data\GatherFacts.lua and more: walk paths, doors, vendors, trainers, talents, ...)
  "ed", "cs", "its", "sps", "rg", "tnd", "pa", "pb", "zb", "dz", "ma", "mb", "ia", "ib", "wt", "hp", "db", "ps", "sb", "av",
  "ac", "tg", "el", "gz", "rp", "fq", "ot", "aq", "en", "od", "ty", "lid", "iq", "tr", "pt", "nn", "rk", "cy", "ni", "vi",
  "vt", "ap", "ev", "wn", "hon", "dc", "rsd", "rsw", "ck",
]);
// Header-only keys and the exact values they may hold (anywhere else, or another value = the
// whole page is refused): ad = which addon recorded the page ("h" = the All-in-One Guide Data
// Helper; missing = the guide); rsd = the daily reset hour (UTC 0-23); rsw = the weekly reset
// "weekday:hour" (UTC, weekday 0 = Sunday .. 6).
const HOUR = "(?:[0-9]|1[0-9]|2[0-3])";
const HEADER_ONLY = {
  ad: /^h$/,
  rsd: new RegExp(`^${HOUR}$`),
  rsw: new RegExp(`^[0-6]:${HOUR}$`),
};
const VALUE_RE = /^[A-Za-z0-9 .,:_\/+()'!?\-%]*$/;

// The page's id when it is a whole, unchanged page with known fields only; else null.
export function checkPage(page) {
  if (typeof page !== "string" || page.length > PAGE_MAX) return null;
  const m = PAGE_RE.exec(page);
  if (!m) return null;
  const core = page.slice(0, -(" AOGD1 ck=".length + 8));
  if (adler32(core) !== m[2]) return null;
  // header + records, each "AOGD1 key=value;key=value"
  const parts = core.split(" AOGD1 ");
  parts[0] = parts[0].slice("AOGD1 ".length);
  for (let i = 0; i < parts.length; i++) {
    const seen = new Set();
    for (const field of parts[i].split(";")) {
      const eq = field.indexOf("=");
      if (eq < 1) return null;
      const key = field.slice(0, eq);
      if (!D1_KEYS.has(key) || key === "ck" || seen.has(key) || !VALUE_RE.test(field.slice(eq + 1))) return null;
      if (Object.hasOwn(HEADER_ONLY, key) && (i !== 0 || !HEADER_ONLY[key].test(field.slice(eq + 1)))) return null;
      seen.add(key);
    }
  }
  return m[1];
}

// -> {status, body?}
export async function takeData(env, data) {
  if (!data || typeof data !== "object" || Array.isArray(data) || data.v !== 1) return { status: 400 };
  if (Object.keys(data).sort().join(",") !== "pages,sid,v") return { status: 400 };
  if (typeof data.sid !== "string" || !SID_RE.test(data.sid)) return { status: 400 };
  if (!Array.isArray(data.pages) || data.pages.length === 0 || data.pages.length > PAGES_MAX) return { status: 400 };
  const out = { took: [], dup: [], bad: [], over: [] };
  const good = [];
  const seen = new Set();
  for (const page of data.pages) {
    const rid = checkPage(page);
    if (!rid) {
      const m = typeof page === "string" ? /^AOGD1 rid=([a-z0-9]{1,16});/.exec(page) : null;
      if (m) out.bad.push(m[1]);
      continue;
    }
    if (seen.has(rid)) continue;
    seen.add(rid);
    good.push([rid, page]);
  }
  const day = today();
  const sidCap = Number.parseInt(env.DATA_SID_CAP || "120", 10) || 120;
  const cap = Number.parseInt(env.DATA_CAP || "2000", 10) || 2000;
  try {
    if (await env.DATA.prepare("SELECT 1 FROM blocked_sids WHERE sid = ?1").bind(data.sid).first()) {
      out.bad.push(...good.map(([rid]) => rid));
      return { status: 200, body: out };
    }
    if (!good.length) return { status: 200, body: out };
    const total = (await env.DATA.prepare("SELECT COUNT(*) AS n FROM gather_pages WHERE day = ?1").bind(day).first("n")) || 0;
    if (total >= cap) return { status: 429 };
    let mine = (await env.DATA.prepare("SELECT COUNT(*) AS n FROM gather_pages WHERE sid = ?1 AND day = ?2")
      .bind(data.sid, day).first("n")) || 0;
    for (const [rid, page] of good) {
      if (await env.DATA.prepare("SELECT 1 FROM gather_pages WHERE rid = ?1").bind(rid).first()) {
        out.dup.push(rid);
        continue;
      }
      if (mine >= sidCap) {
        out.over.push(rid);
        continue;
      }
      const ins = await env.DATA.prepare(
        "INSERT OR IGNORE INTO gather_pages (rid, sid, page, day) VALUES (?1, ?2, ?3, ?4)"
      ).bind(rid, data.sid, page, day).run();
      if (ins.meta && ins.meta.changes === 0) {
        out.dup.push(rid);
      } else {
        out.took.push(rid);
        mine += 1;
      }
    }
  } catch {
    return { status: 503 };
  }
  return { status: 200, body: out };
}

// Raw pages older than KEEP_DAYS (75) are deleted. Run by the cron once a UTC day (the first
// run after 03:00); merged guide data lives elsewhere and is kept.
export const CLEAN_SQL = `DELETE FROM gather_pages WHERE day < date('now', '-${KEEP_DAYS} days')`;
export async function cleanUp(env, when) {
  if (!env.DATA) return false;
  const d = new Date(when);
  if (d.getUTCHours() !== 3 || d.getUTCMinutes() >= 30) return false;
  await env.DATA.prepare(CLEAN_SQL).run();
  return true;
}

async function dataLimited(env, request) {
  // optional per-IP limit; the IP is only the key, never stored
  if (!env.DATA_LIMIT) return false;
  const ip = request.headers.get("cf-connecting-ip") || "none";
  try {
    const { success } = await env.DATA_LIMIT.limit({ key: ip });
    return !success;
  } catch {
    return false;
  }
}

async function dataRoute(request, env) {
  if (request.method !== "POST") return reply(405);
  if (!env.DATA) return reply(503);
  if (Number(request.headers.get("content-length") || "0") > DATA_MAX_BODY) return reply(413);
  const type = (request.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  if (type !== "application/json") return reply(415);
  const text = await request.text();
  if (text.length > DATA_MAX_BODY) return reply(413);
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    return reply(400);
  }
  if (await dataLimited(env, request)) return reply(429);
  const result = await takeData(env, data);
  if (!result.body) return reply(result.status);
  return new Response(JSON.stringify(result.body), {
    status: result.status, headers: { "Content-Type": "application/json" },
  });
}

// ---------------------------------------------------------------- the web page
function esc(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

const STYLE = `body{font:16px/1.5 system-ui,sans-serif;background:#16181d;color:#e6e6e6;margin:0}
main{max-width:640px;margin:0 auto;padding:24px}h1{font-size:1.5em;margin:0 0 12px}
ol{padding-left:1.3em}textarea{width:100%;box-sizing:border-box;min-height:9em;font:14px monospace;
background:#0e1014;color:#e6e6e6;border:1px solid #444;border-radius:6px;padding:8px}
.warn{background:#3a1d1d;border-left:4px solid #d9534f;padding:8px 12px;border-radius:4px}
.ok{background:#1d3a24;border-left:4px solid #4caf50;padding:8px 12px;border-radius:4px}
button{font-size:1.1em;padding:10px 28px;border:0;border-radius:6px;background:#f0b232;color:#111;cursor:pointer}
label{display:block;margin:12px 0}small{color:#9aa0a6}a{color:#7ab7ff}`;

function page(title, inner, siteKey) {
  const script = siteKey
    ? '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>'
    : "";
  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>${esc(title)}</title><style>${STYLE}</style>${script}</head><body><main>${inner}</main></body></html>`;
}

// What a public report shows (form page and thanks page; the same as cleanReport leaves in).
export const PUBLIC_HOLDS = "What the public issue shows: the guide, the step and its state, your quest progress " +
  "and quest log (quest numbers), the arrow's target and distance, your level, class, race, spec and faction, " +
  "the game language and the game and addon version, the number of the NPC you targeted, your note, and where " +
  "you stood, rounded to whole percent (unless you ticked \"Leave out my location\" in the game). " +
  "Never your name, realm, account or guild: a name is removed and your realm is left out.";

export function formPage(env, message) {
  const siteKey = env.TURNSTILE_SITE_KEY || "";
  const widget = siteKey ? `<div class="cf-turnstile" data-sitekey="${esc(siteKey)}" data-theme="dark"></div>` : "";
  const note = message ? `<p class="warn">${esc(message)}</p>` : "";
  return page("Report a mistake: All-in-One Guide", `
<h1>Report a mistake in All-in-One Guide</h1>
<p>No GitHub account needed. Have the Addon Manager? Then just press <b>Send</b> on the report page in the game instead.</p>
${note}
<ol>
<li>In the game, type <b>/aog report</b>, pick what is wrong and which step.</li>
<li>Press <b>Copy the report</b>, then Ctrl+C.</li>
<li>Paste it below with Ctrl+V and press <b>Send</b>.</li>
</ol>
<p class="warn">Reports are public on GitHub. Don't write names in the note.</p>
<form method="post" action="/report">
<label>Report line (starts with AOGR2)<textarea name="r" required maxlength="1600" spellcheck="false"></textarea></label>
<label><input type="checkbox" name="agree" value="1" required> I agree that what I report may be used to fix the guides under the addon's licence (GNU GPL, version 3 or later).</label>
${widget}
<p><button type="submit">Send</button></p>
</form>
<p><small>We keep no IP address and no logs. ${esc(PUBLIC_HOLDS)}</small></p>`, siteKey);
}

function donePage(env, result) {
  if (result.status === 201) {
    const url = `https://github.com/${result.repo}/issues/${result.issue}`;
    return page("Thanks", `<h1>Thanks!</h1><p class="ok">Your report is in: <a href="${esc(url)}">issue #${esc(result.issue)}</a>.</p><p><small>${esc(PUBLIC_HOLDS)}</small></p>`);
  }
  if (result.status === 202) return page("Thanks", `<h1>Thanks!</h1><p class="ok">Your report is saved and goes up on GitHub soon.</p><p><small>${esc(PUBLIC_HOLDS)}</small></p>`);
  if (result.status === 409) return page("Already in", `<h1>Already in</h1><p class="ok">We already have this report. Thanks!</p>`);
  const why = {
    400: "That isn't a whole report line. Copy it again in the game (it starts with AOGR2) and paste all of it.",
    403: "The check against bots didn't pass. Please try again.",
    429: "We got a lot of reports today. Please try again tomorrow.",
  }[result.status] || "Something went wrong on our side. Please try again later.";
  return formPage(env, why);
}

function html(body, status) {
  return new Response(body, {
    status,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; " +
        "script-src https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; " +
        "connect-src https://challenges.cloudflare.com; form-action 'self'; base-uri 'none'",
      "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function reply(status) {
  return new Response(null, { status });
}

async function turnstileOk(env, token) {
  // no secret set up: the web page refuses (tests set ALLOW_NO_TURNSTILE = "1")
  if (!env.TURNSTILE_SECRET) return env.ALLOW_NO_TURNSTILE === "1";
  if (!token || token.length > 2048) return false;
  try {
    const res = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", {
      method: "POST",
      body: new URLSearchParams({ secret: env.TURNSTILE_SECRET, response: token }),
    });
    const data = await res.json();
    return data.success === true;
  } catch {
    return false;
  }
}

async function limited(env, request) {
  // optional per-IP limit; the IP is only the key, never stored
  if (!env.REPORT_LIMIT) return false;
  const ip = request.headers.get("cf-connecting-ip") || "none";
  try {
    const { success } = await env.REPORT_LIMIT.limit({ key: ip });
    return !success;
  } catch {
    return false;
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/data") return dataRoute(request, env);
    if (url.pathname !== "/" && url.pathname !== "/report") return reply(404);
    if (request.method === "GET") return html(formPage(env), 200);
    if (request.method !== "POST" || url.pathname !== "/report") return reply(405);
    if (Number(request.headers.get("content-length") || "0") > MAX_BODY) return reply(413);
    const text = await request.text();
    if (text.length > MAX_BODY) return reply(413);
    const type = (request.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();

    if (type === "application/json") {
      // the Addon Manager
      let data;
      try {
        data = JSON.parse(text);
      } catch {
        return reply(400);
      }
      if (!data || typeof data !== "object" || Array.isArray(data) || data.v !== 1) return reply(400);
      if (Object.keys(data).sort().join(",") !== "a,r,v") return reply(400);
      if (typeof data.a !== "string" || !ADDONS.has(data.a) || typeof data.r !== "string") return reply(400);
      if (await limited(env, request)) return reply(429);
      const result = await take(env, data.r, "app");
      return reply(result.status);
    }

    if (type === "application/x-www-form-urlencoded") {
      // the web page
      const form = new URLSearchParams(text);
      if (form.get("agree") !== "1") return html(formPage(env, "Please tick the box to agree, then send it again."), 400);
      if (await limited(env, request)) return html(donePage(env, { status: 429 }), 429);
      if (!(await turnstileOk(env, form.get("cf-turnstile-response")))) return html(donePage(env, { status: 403 }), 403);
      const line = String(form.get("r") || "").trim();
      const result = await take(env, line, "web");
      return html(donePage(env, result), result.status === 201 || result.status === 202 || result.status === 409 ? 200 : result.status);
    }
    return reply(415);
  },

  async scheduled(event, env) {
    try {
      await retry(env);
    } catch {
      // next run
    }
    try {
      await cleanUp(env, event && event.scheduledTime ? event.scheduledTime : Date.now());
    } catch {
      // next day
    }
  },
};
