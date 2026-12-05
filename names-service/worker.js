/**
 * OpenFist Names (REQUIREMENTS.md 11l).
 *
 * Gives every OpenFist install a name under BASE_DOMAIN that resolves ONLY to a private LAN
 * address, and answers the ACME DNS challenge for it so the install's own Caddy can obtain a
 * Let's Encrypt certificate. The install's private key never leaves the install. What this
 * service learns about an install: a random id and a private IPv4 address. Nothing else.
 *
 * API (acme-dns compatible, so Caddy's `dns acmedns` provider speaks it unchanged):
 *   POST /register                      -> {username, password, fulldomain, subdomain, allowfrom}
 *   POST /update   X-Api-User/X-Api-Key {subdomain, txt}  -> sets TXT _acme-challenge.<id>.<base>
 *   POST /address  X-Api-User/X-Api-Key {ip}             -> sets A <id>.<base> -> ip (private only)
 *   GET  /health
 */

const PRIVATE_V4 = /^(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)$/;
const ID_RE = /^[a-z0-9]{10}$/;
const REGISTER_LIMIT_PER_HOUR = 20;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function randomId(len) {
  const alphabet = "abcdefghjkmnpqrstuvwxyz23456789"; // no 0/o/1/l/i: people type these
  const bytes = crypto.getRandomValues(new Uint8Array(len));
  return Array.from(bytes, (b) => alphabet[b % alphabet.length]).join("");
}

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

// ---------------------------------------------------------------- Cloudflare DNS (the zone)
// `wrangler secret put` on Windows has delivered one character of a pasted token, and a token
// piped from a file arrives with a BOM, CRLF, quotes or spaces (2026-09-06). Take the 40-char
// token out of whatever was stored.
function apiToken(env) {
  // Whitespace, BOM and quotes are stripped; the token itself is used whole. (Token formats
  // change -- a 53-char token with an underscore was valid on 2026-09-06 and a "take 40
  // chars" rule broke it.)
  return String(env.CF_API_TOKEN || "").replace(/^\uFEFF/, "").trim().replace(/^["']|["']$/g, "").trim();
}

async function cf(env, path, init = {}) {
  // Content-Type only when there is a body: the API answers a bodiless GET that carries
  // "application/json" with an empty 400 (2026-09-06).
  const headers = { authorization: `Bearer ${apiToken(env)}`, ...(init.headers || {}) };
  if (init.body) headers["content-type"] = "application/json";
  const resp = await fetch(`https://api.cloudflare.com/client/v4${path}`, { ...init, headers });
  const text = await resp.text();
  let data = {};
  try { data = JSON.parse(text); } catch (_) { data = { raw: text.slice(0, 200) }; }
  if (!resp.ok || data.success === false) {
    throw new Error(`cloudflare ${path}: ${resp.status} ${JSON.stringify(data.errors || data).slice(0, 300)}`);
  }
  return data.result;
}

async function zoneId(env) {
  // ZONE_ID configured: no zone listing needed, so the token can be DNS-edit only (the
  // "Edit zone DNS" template has no Zone:Read; the lookup below answered 400 on 2026-09-06).
  if (env.ZONE_ID) return env.ZONE_ID;
  const cached = await env.NAMES.get("zone:id");
  if (cached) return cached;
  const zones = await cf(env, `/zones?name=${encodeURIComponent(env.ZONE_NAME)}`);
  if (!zones || !zones.length) throw new Error(`zone ${env.ZONE_NAME} not visible to this token`);
  await env.NAMES.put("zone:id", zones[0].id, { expirationTtl: 86400 });
  return zones[0].id;
}

async function upsertRecord(env, type, name, content, ttl = 120) {
  const zone = await zoneId(env);
  const existing = await cf(env, `/zones/${zone}/dns_records?type=${type}&name=${encodeURIComponent(name)}`);
  const body = { type, name, content, ttl, proxied: false };
  if (existing && existing.length) {
    if (existing[0].content === content) return "unchanged";
    await cf(env, `/zones/${zone}/dns_records/${existing[0].id}`, { method: "PUT", body: JSON.stringify(body) });
    return "updated";
  }
  await cf(env, `/zones/${zone}/dns_records`, { method: "POST", body: JSON.stringify(body) });
  return "created";
}

// ---------------------------------------------------------------- auth
async function authenticate(request, env) {
  const user = (request.headers.get("x-api-user") || "").trim().toLowerCase();
  const key = (request.headers.get("x-api-key") || "").trim();
  if (!ID_RE.test(user) || !key) return null;
  const record = await env.NAMES.get(`install:${user}`, { type: "json" });
  if (!record) return null;
  if ((await sha256Hex(key)) !== record.keyHash) return null;
  return { id: user, record };
}

async function rateLimited(env, ip) {
  const bucket = `rl:${ip}:${Math.floor(Date.now() / 3600000)}`;
  const count = parseInt((await env.NAMES.get(bucket)) || "0", 10) + 1;
  await env.NAMES.put(bucket, String(count), { expirationTtl: 3700 });
  return count > REGISTER_LIMIT_PER_HOUR;
}

// ---------------------------------------------------------------- handlers
async function handleRegister(request, env) {
  const ip = request.headers.get("cf-connecting-ip") || "unknown";
  if (await rateLimited(env, ip)) return json({ error: "too many registrations from this address; try later" }, 429);
  let id;
  for (let attempt = 0; attempt < 5; attempt++) {
    id = randomId(10);
    if (!(await env.NAMES.get(`install:${id}`))) break;
    id = null;
  }
  if (!id) return json({ error: "could not allocate an id" }, 500);
  const password = randomId(40);
  await env.NAMES.put(`install:${id}`, JSON.stringify({ keyHash: await sha256Hex(password), created: new Date().toISOString() }));
  return json({
    username: id,
    password,
    fulldomain: `_acme-challenge.${id}.${env.BASE_DOMAIN}`,
    subdomain: id,
    allowfrom: [],
    name: `${id}.${env.BASE_DOMAIN}`,
  }, 201);
}

// acme-dns keeps the last TWO TXT values rather than replacing: a validator that cached the
// previous value still finds a match, and a wildcard+base order needs two at once. Replacing
// produced "Incorrect TXT record found" from Let's Encrypt on 2026-09-06.
async function appendTxtKeepingTwo(env, name, txt) {
  const zone = await zoneId(env);
  const existing = (await cf(env, `/zones/${zone}/dns_records?type=TXT&name=${encodeURIComponent(name)}&per_page=50`)) || [];
  if (existing.some((r) => r.content === txt || r.content === `"${txt}"`)) return "unchanged";
  await cf(env, `/zones/${zone}/dns_records`, { method: "POST", body: JSON.stringify({ type: "TXT", name, content: txt, ttl: 60 }) });
  const stale = existing.sort((a, b) => (a.modified_on < b.modified_on ? -1 : 1)).slice(0, Math.max(0, existing.length - 1));
  for (const r of stale) await cf(env, `/zones/${zone}/dns_records/${r.id}`, { method: "DELETE" });
  return existing.length ? "rotated" : "created";
}

async function handleUpdate(request, env) {
  const auth = await authenticate(request, env);
  if (!auth) return json({ error: "unauthorized" }, 401);
  const body = await request.json().catch(() => ({}));
  const txt = String(body.txt || "");
  if ((body.subdomain || auth.id) !== auth.id) return json({ error: "subdomain does not match the credentials" }, 403);
  if (!/^[A-Za-z0-9_-]{20,}$/.test(txt)) return json({ error: "txt must be a base64url ACME key authorization digest" }, 400);
  try {
    const result = await appendTxtKeepingTwo(env, `_acme-challenge.${auth.id}.${env.BASE_DOMAIN}`, txt);
    return json({ txt, result });
  } catch (err) {
    return json({ error: String(err.message || err) }, 502);
  }
}

async function handleAddress(request, env) {
  const auth = await authenticate(request, env);
  if (!auth) return json({ error: "unauthorized" }, 401);
  const body = await request.json().catch(() => ({}));
  const ip = String(body.ip || "").trim();
  // Only private addresses: this service names things inside people's houses, never on the internet.
  if (!PRIVATE_V4.test(ip)) return json({ error: "ip must be a private IPv4 address (10/8, 172.16/12, 192.168/16)" }, 400);
  try {
    const result = await upsertRecord(env, "A", `${auth.id}.${env.BASE_DOMAIN}`, ip, 300);
    await env.NAMES.put(`install:${auth.id}`, JSON.stringify({ ...auth.record, ip, updated: new Date().toISOString() }));
    return json({ name: `${auth.id}.${env.BASE_DOMAIN}`, ip, result });
  } catch (err) {
    return json({ error: String(err.message || err) }, 502);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      // ?verify=1: owner diagnostics -- is the DNS token accepted by Cloudflare? Reveals status
      // and error codes only, never the token.
      let token = undefined;
      if (url.searchParams.get("verify") === "1") {
        try {
          const resp = await fetch("https://api.cloudflare.com/client/v4/user/tokens/verify", {
            headers: { authorization: `Bearer ${apiToken(env)}` },
          });
          const text = await resp.text();
          let body = {}; try { body = JSON.parse(text); } catch (_) { body = { raw: text.slice(0, 120) }; }
          token = { http: resp.status, status: body.result && body.result.status, errors: body.errors,
                    stored_length: (env.CF_API_TOKEN || "").length, used_length: apiToken(env).length,
                    // structure only: letters -> a, digits -> 0, anything else literal (JSON-escaped)
                    stored_shape: String(env.CF_API_TOKEN || "").replace(/[A-Za-z]/g, "a").replace(/[0-9]/g, "0"),
                    zone_id_set: Boolean(env.ZONE_ID) };
        } catch (err) { token = { error: String(err.message || err) }; }
      }
      return json({ service: "openfist-names", base_domain: env.BASE_DOMAIN, ok: true, token });
    }
    if (request.method !== "POST") return json({ error: "method not allowed" }, 405);
    switch (url.pathname) {
      case "/register": return handleRegister(request, env);
      case "/update": return handleUpdate(request, env);
      case "/address": return handleAddress(request, env);
      default: return json({ error: "not found" }, 404);
    }
  },
};
