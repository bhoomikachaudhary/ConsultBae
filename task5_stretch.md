# Task 5 — Stretch: Launching to 5,000 Gig Workers Over a Weekend

## What breaks first

**1. The database connection itself (highest confidence — I hit this today)**
This app currently connects to a single free-tier Aiven MySQL instance that
auto-powers-off during inactivity and needs to "rebuild" back to life,
taking several minutes. At 5,000 workers submitting over a weekend, the
service would never be idle long enough to sleep, but the underlying
capacity (1 CPU / 1GB RAM / 1GB storage, no read replica on free tier)
would be the real ceiling — a burst of concurrent submissions would
exhaust connections or storage almost immediately. **Fix**: move to a
paid tier with connection pooling (e.g. PgBouncer/ProxySQL in front),
enough storage headroom, and a read replica for the submissions list view
so reads don't compete with writes.

**2. Local file storage for audio**
Right now audio files save to a local `uploads/` folder on whatever
machine runs the Flask app. This doesn't survive a server restart on most
free hosts, doesn't scale past one server, and has no redundancy — one
disk failure loses every recording. **Fix**: object storage (S3 or
equivalent) from day one, with the app generating a pre-signed upload URL
so audio uploads bypass the app server entirely rather than routing
through it.

**3. Synchronous audio processing blocking the request**
`extract_audio_features()` runs `librosa.load()` and spectral analysis
inline, in the same request that's saving the file and writing to MySQL.
For a single test user this is instant; for 5,000 people uploading over a
weekend (likely concentrated around specific hours, not evenly spread),
this becomes a queue of blocking requests — each one holding a worker
thread until audio processing finishes. **Fix**: accept the upload
quickly, return success immediately, and process audio features
asynchronously in a background job queue (Celery + Redis, or a simple SQS
worker) — matches the same shape as today's n8n rate-limiting problem:
synchronous chains don't survive real concurrency.

**4. Duplicate/retry submissions**
Mobile networks drop connections. If a worker's upload times out and they
hit submit again, there's currently nothing preventing two rows for the
same recording. **Fix**: idempotency key generated client-side (or a
short debounce + duplicate-detection window server-side) before insert.

**5. No file-type/size validation**
The current upload accepts anything the browser sends with no size cap or
strict format check — one large or malformed file could either fill disk
storage fast, or hang `librosa.load()` trying to parse something invalid.
**Fix**: enforce a max file size and validate the format before
processing, reject anything else with a clear error.

**6. Third-party rate limits (I hit this today, with n8n + Gemini)**
Any downstream automation reading this data (like the Task 2 skill-tagging
flow) will hit free-tier API rate limits almost instantly at this volume
— I saw this firsthand today: Gemini's free tier capped at 5 requests/min
on one model, then a daily quota on another. At 5,000 people, any
per-record LLM call needs either a paid tier with real throughput, request
batching, or a proper queue with backoff — not a simple per-item loop.

## Cost considerations
- Object storage (S3): audio files at scale add up — a 5-second clip is
  small, but 5,000 of them plus any duplicates/retries is real storage
  cost over time, versus effectively free on a local disk during
  development.
- A paid DB tier and a background job queue both cost real money — the
  free-tier setup used for this assignment does not translate to a
  free-tier production launch.
- LLM API calls at 5,000-worker scale, even at cents each, become a
  real line item — worth batching or caching rather than calling per
  record.

## What I'd change before launch, in priority order
1. Move audio storage to S3 (or equivalent) instead of local disk.
2. Move the DB to a paid tier with pooling and a read replica.
3. Make audio processing asynchronous (background queue), not inline.
4. Add basic upload validation (size/type) and idempotency handling for
   retries.
5. Add monitoring/alerting on queue depth and DB connection count, so a
   backlog is visible before workers start reporting "my submission
   didn't go through" en masse.
