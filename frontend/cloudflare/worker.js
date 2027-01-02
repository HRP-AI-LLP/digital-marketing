// Cloudflare Worker for HRP Digital Marketing Studio (UAT: uat-dm.hrpai.in, production: dm.hrpai.in).
//
// Serves the React app (static assets, SPA fallback) and forwards the API and the public pages to Cloud Run:
//   /api/*   the REST API (sign-in, studio, OAuth callbacks, signed media links)
//   /r/*     tracked short links            /l/*  link-in-bio pages            /f/*  "follow us" pages
// Every forwarded request carries X-Origin-Verify (Worker secret ORIGIN_VERIFY_SECRET); the API refuses requests
// without it, so its Cloud Run URL can't be used directly.
// To keep the API and the database asleep, public pages (GET /r, /l, /f and signed media) are kept in Cloudflare's
// cache for PUBLIC_CACHE_SECONDS: only the first visit of a day reaches the API. Only /api, /r, /l and /f run this
// Worker at all (wrangler.jsonc run_worker_first); the app's files are served as static assets.
//
// Laptop = the main copy (backend/app/cloud_sync.py). With LAPTOP_ORIGIN (the laptop's tunnel, e.g.
// https://studio.hrpai.in) and the secret LAPTOP_VERIFY_SECRET set, every request goes to the laptop first, so
// people working elsewhere use the laptop's studio (videos and all jobs run there). When the laptop is off (the tunnel
// answers 502/530 or not at all), requests go to the cloud's read-only copy instead, and the laptop isn't tried again
// for LAPTOP_RETRY_SECONDS (so a switched-off laptop costs nothing extra). X-Studio-Copy says which copy answered.

const API_PREFIXES = ["/api/", "/r/", "/l/", "/f/", "/learn/"];

const SECURITY_HEADERS = {
  "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
};

function withHeaders(res, extra) {
  const out = new Response(res.body, res);
  for (const [k, v] of Object.entries({ ...SECURITY_HEADERS, ...extra })) if (!out.headers.has(k)) out.headers.set(k, v);
  return out;
}

function proxyInit(request, url, body) {
  const headers = new Headers(request.headers);
  headers.set("X-Forwarded-Host", url.host);
  headers.set("X-Forwarded-Proto", "https");
  const ip = request.headers.get("CF-Connecting-IP");
  if (ip) headers.set("X-Forwarded-For", ip);
  headers.delete("Host");
  headers.delete("X-Laptop-Verify");
  headers.delete("X-Origin-Verify");
  const init = { method: request.method, headers, redirect: "manual" };
  if (!["GET", "HEAD"].includes(request.method)) init.body = body === undefined ? request.body : body;
  return init;
}

function tagged(res, url, copy) {
  const extra = { "X-Studio-Copy": copy };
  if (url.pathname.startsWith("/api/")) extra["X-Robots-Tag"] = "noindex";
  return withHeaders(res, extra);
}

// The cloud's copy (Cloud Run): read-only while the laptop is the main copy (READ_ONLY=true there).
async function forwardCloud(request, env, url, body, why) {
  const origin = (env.API_ORIGIN || "").replace(/\/+$/, "");
  if (!origin || !env.ORIGIN_VERIFY_SECRET) {
    return new Response("The studio's laptop is off and there is no cloud copy. Please try again later.", { status: 503 });
  }
  const init = proxyInit(request, url, body);
  init.headers.set("X-Origin-Verify", env.ORIGIN_VERIFY_SECRET);
  try {
    const res = tagged(await fetch(origin + url.pathname + url.search, init), url, "cloud");
    // why the laptop didn't answer this one (no secrets in it): for checking the setup from the browser
    if (why) res.headers.set("X-Studio-Laptop-Why", String(why).slice(0, 200));
    return res;
  } catch (e) {
    return new Response("The studio's API didn't answer. Please try again in a moment.", { status: 502 });
  }
}

const LAPTOP_DOWN = new Set([502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 530]);
const DOWN_KEY = "https://laptop-status.invalid/down";
const MAX_BUFFER = 8 * 1024 * 1024; // bodies up to this size are kept, so a sign-in still reaches the cloud copy

async function laptopMarkedDown() {
  return !!(await caches.default.match(DOWN_KEY));
}

function markLaptopDown(env, ctx) {
  const ttl = parseInt(env.LAPTOP_RETRY_SECONDS || "60", 10);
  const res = new Response("down", { headers: { "Cache-Control": `public, max-age=${ttl}` } });
  ctx.waitUntil(caches.default.put(DOWN_KEY, res));
}

async function forward(request, env, url, ctx) {
  const laptop = (env.LAPTOP_ORIGIN || "").replace(/\/+$/, "");
  if (!laptop) return forwardCloud(request, env, url, undefined, "LAPTOP_ORIGIN isn't set");
  if (!env.LAPTOP_VERIFY_SECRET) return forwardCloud(request, env, url, undefined, "LAPTOP_VERIFY_SECRET isn't set");
  if (await laptopMarkedDown()) return forwardCloud(request, env, url, undefined, "laptop marked off for a minute after a failed try");
  let body;
  if (!["GET", "HEAD"].includes(request.method)) {
    const size = parseInt(request.headers.get("Content-Length") || "-1", 10);
    if (size >= 0 && size <= MAX_BUFFER) body = await request.arrayBuffer();
  }
  const init = proxyInit(request, url, body);
  init.headers.set("X-Laptop-Verify", env.LAPTOP_VERIFY_SECRET);
  let res = null;
  let why = "";
  try {
    res = await fetch(laptop + url.pathname + url.search, init);
  } catch (e) {
    res = null;
    why = `couldn't reach ${laptop}: ${(e && e.message) || e}`;
  }
  if (res && !why) why = LAPTOP_DOWN.has(res.status) ? `the laptop's tunnel answered ${res.status}`
    : `answered ${res.status} without the studio's mark (server: ${res.headers.get("server") || "?"})`;
  // Only a reply marked by the laptop's studio counts: anything else (the tunnel's own 404 for a path it doesn't
  // forward, an error page) means the laptop can't serve the studio right now, so the cloud answers instead.
  if (res && !LAPTOP_DOWN.has(res.status) && res.headers.get("X-Studio-Laptop") === "1") return tagged(res, url, "laptop");
  markLaptopDown(env, ctx);
  if (body === undefined && !["GET", "HEAD"].includes(request.method)) {
    const msg = { detail: "The studio's laptop is off. Please try again when it's back on.", read_only: true };
    return new Response(JSON.stringify(msg), { status: 503, headers: { "Content-Type": "application/json", "X-Studio-Copy": "cloud" } });
  }
  return forwardCloud(request, env, url, body, why);
}

const CACHEABLE = /^\/(r|l|f|learn)\/|^\/api\/v1\/media\/public\//;
const CACHE_STATUSES = new Set([200, 301, 302, 303, 307, 308]);

async function forwardCached(request, env, url, ctx) {
  const ttl = parseInt(env.PUBLIC_CACHE_SECONDS || "0", 10);
  if (!ttl || request.method !== "GET" || !CACHEABLE.test(url.pathname)) return forward(request, env, url, ctx);
  const cache = caches.default;
  const key = new Request(url.toString(), { method: "GET" });
  const hit = await cache.match(key);
  if (hit) return hit;
  const res = await forward(request, env, url, ctx);
  if (!CACHE_STATUSES.has(res.status) || res.headers.has("Set-Cookie")) return res;
  const out = new Response(res.body, res);
  out.headers.set("Cache-Control", `public, max-age=${ttl}`);
  ctx.waitUntil(cache.put(key, out.clone()));
  return out;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (API_PREFIXES.some((p) => url.pathname.startsWith(p))) return forwardCached(request, env, url, ctx);
    // Static app: hashed assets are cached for a year, index.html never (so a deploy shows up at once).
    const res = await env.ASSETS.fetch(request);
    const cache = url.pathname.startsWith("/assets/") ? "public, max-age=31536000, immutable" : "no-cache";
    return withHeaders(res, { "Cache-Control": cache });
  },
};
