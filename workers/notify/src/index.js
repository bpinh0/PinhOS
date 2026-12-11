// PinhOS Launch Notification Worker (workers/notify/src/index.js)
// Stores signups in Cloudflare KV with honeypot check, per-IP rate limiting,
// strict email validation, and CORS restricted to https://pinhos.cloud.

const ALLOWED_ORIGIN = "https://pinhos.cloud";
const RATE_LIMIT_MAX = 5;
const RATE_LIMIT_WINDOW_S = 900; // 15 minutes
const EMAIL_RE = /^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/i;

function corsHeaders(origin) {
  const allowed = origin === ALLOWED_ORIGIN ? ALLOWED_ORIGIN : "";
  const headers = {
    "Vary": "Origin",
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
  };
  if (allowed) {
    headers["Access-Control-Allow-Origin"] = allowed;
    headers["Access-Control-Allow-Methods"] = "POST, OPTIONS";
    headers["Access-Control-Allow-Headers"] = "Content-Type, Accept";
    headers["Access-Control-Max-Age"] = "86400";
  }
  return headers;
}

function jsonResponse(body, status, origin) {
  return new Response(JSON.stringify(body), {
    status,
    headers: corsHeaders(origin),
  });
}

export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin") || "";

    if (request.method === "OPTIONS") {
      if (origin !== ALLOWED_ORIGIN) {
        return new Response(null, { status: 403 });
      }
      return new Response(null, { status: 204, headers: corsHeaders(origin) });
    }

    if (request.method !== "POST") {
      return jsonResponse({ ok: false, error: "Method not allowed" }, 405, origin);
    }

    if (origin && origin !== ALLOWED_ORIGIN) {
      return jsonResponse({ ok: false, error: "Origin not allowed" }, 403, origin);
    }

    const url = new URL(request.url);
    if (url.pathname !== "/" && url.pathname !== "/subscribe") {
      return jsonResponse({ ok: false, error: "Not found" }, 404, origin);
    }

    // Per-IP rate limit using Cloudflare KV
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const rlKey = `rl:${ip}`;
    const currentCount = parseInt((await env.NOTIFY_KV.get(rlKey)) || "0", 10);
    if (currentCount >= RATE_LIMIT_MAX) {
      return jsonResponse({ ok: false, error: "Too many requests. Please try again later." }, 429, origin);
    }
    await env.NOTIFY_KV.put(rlKey, String(currentCount + 1), {
      expirationTtl: RATE_LIMIT_WINDOW_S,
    });

    let payload;
    try {
      const raw = await request.text();
      if (raw.length > 1024) {
        return jsonResponse({ ok: false, error: "Payload too large" }, 413, origin);
      }
      payload = JSON.parse(raw);
    } catch {
      return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400, origin);
    }

    // Honeypot field: silently succeed without writing to KV if filled by a bot
    if (payload && payload.botcheck) {
      return jsonResponse({ ok: true, message: "Registered." }, 200, origin);
    }

    const email = String((payload && payload.email) || "").trim().toLowerCase();
    if (!email || email.length > 254 || !EMAIL_RE.test(email)) {
      return jsonResponse({ ok: false, error: "Please enter a valid email address." }, 400, origin);
    }

    const record = {
      email,
      created_at: new Date().toISOString(),
      source: "pinhos.cloud",
    };
    await env.NOTIFY_KV.put(`sub:${email}`, JSON.stringify(record));

    return jsonResponse({ ok: true, message: "Registered for launch notifications." }, 200, origin);
  },
};
