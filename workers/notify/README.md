# PinhOS Launch Notification Worker (`workers/notify`)

First-party Cloudflare Worker for the **Notify at launch** form on `https://pinhos.cloud/`.

## Features
- **KV storage (`NOTIFY_KV`)**: Stores `{ email, created_at, source }` under `sub:<email>`.
- **Honeypot (`botcheck`)**: Silently ignores automated submissions without writing to KV.
- **Per-IP rate limiting**: Limits each client IP (`CF-Connecting-IP`) to 5 requests per 15-minute window via KV TTL.
- **Input validation**: Enforces JSON body <= 1 KB and validates email syntax and length (<= 254 chars).
- **Strict CORS**: Allows only `https://pinhos.cloud`.

## Setup & Deployment (manual, not deployed by CI)

```bash
cd workers/notify
npx wrangler kv namespace create NOTIFY_KV
# Copy the returned namespace id into workers/notify/wrangler.toml
npx wrangler deploy
```

Attach `notify.pinhos.cloud` as a Custom Domain in Cloudflare Workers (matching `site.notifyEndpoint` in `docs/portal-preview/pinhos-landing/assets/site-data.json`).
