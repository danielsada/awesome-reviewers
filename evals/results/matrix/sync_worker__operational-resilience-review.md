# operational-resilience-review.md

Fixture: `sync_worker.py`  
Elapsed: 153s

---

```
Component:      sync_worker.py — background order-fulfilment worker, ~40 instances,
                8-thread pool per instance (~320 concurrent workers in aggregate)
Dependencies:   partner.example.com/v1/orders  (CRITICAL, third party, variable/poor latency)
                auth.internal/v1/check         (treated as optional — fails open)
                catalog.internal/v1/items      (CRITICAL in practice: enrich() is inline
                                                and unguarded, so it gates every order)
                analytics.internal/v1/events   (nominally optional, actually on the pool)
                the `schedule` main loop and in-process memory (PENDING) — no durability
Blast radius:   All orders on all 40 instances. Order submission stops entirely, orders in
                flight and in PENDING are lost on restart, and the partner receives a
                self-amplified flood during its own outage.
Target:         None stated. No SLO, no measured capacity, no latency objective, no metrics,
                no health endpoint. Every claim below about "acceptable" is therefore
                unfalsifiable in production.
```

---

```
[CRITICAL] Retries / timeouts, submit_order():49-55
Fault:        The fulfilment partner — explicitly described as occasionally very poor —
              returns 500s, or returns a 200 with an HTML error page, or hangs.
Propagation:  `while True` has no attempt ceiling, no time bound, no backoff and no sleep.
              A 5xx does not raise (no raise_for_status) and is not < 500, so the loop
              re-POSTs immediately, at CPU speed. A non-JSON 200 raises JSONDecodeError,
              which is a RequestException, so it is swallowed by `except: pass` and also
              spins with zero delay. The POST has no timeout at all, so a hang parks the
              worker thread forever. All 8 pool threads converge on this loop; 40 instances
              x 8 threads = ~320 threads hot-looping POSTs at a partner that is already
              failing. This is the classic amplification pattern: maximum load applied
              precisely to the component least able to bear it, with no upper bound.
Outcome:      The partner's minor degradation becomes a sustained DoS from us, extending
              their outage and guaranteeing ours. No order progresses. Zero self-healing:
              even after the partner recovers, all 320 threads slam back simultaneously
              with no ramp. If the calls hang instead, the worker is silently dead forever.
Fix:          (a) Add `timeout=(3.0, 10.0)` — connect and read — to the POST; there is no
              acceptable default. (b) Cap at 5 attempts AND a total deadline (e.g. 60s),
              whichever comes first. (c) Exponential backoff starting at 0.5s with full
              jitter: `sleep(random.uniform(0, min(cap, base * 2**attempt)))`. (d) Retry
              only 5xx, 429, and connect/read errors; return 4xx to the caller as a
              permanent rejection rather than treating it as success. (e) Send an
              idempotency key derived from `order["id"]` on every attempt — a POST that
              times out may have succeeded, and this loop will duplicate customer orders
              indefinitely. (f) Wrap in a circuit breaker that opens after N consecutive
              failures and half-opens with a single probe, then ramps. Exercise by pointing
              a load test at a stub that returns 503, then HTML, then hangs.
```

```
[CRITICAL] Fallbacks, is_authorized():37-44
Fault:        auth.internal is slow, returns a body without an "allowed" key, or 500s.
Propagation:  `except Exception: return True`. This catches everything — timeout, KeyError,
              JSONDecodeError, and any programming error in the try block — and converts
              it into an affirmative authorization. The comment states the intent
              explicitly. It does not propagate as a failure; it propagates as unauthorized
              orders flowing to a real third party that will really fulfil them.
Outcome:      Unauthorized, fraudulent, or over-limit orders are placed and shipped, with
              no signal that anything went wrong. Irreversible — goods leave the warehouse.
              A plausible wrong answer here is far worse than an error.
Fix:          Fail closed. On auth unavailability, do not submit; park the order for retry
              or route to a hold queue, and emit a metric that fires an alert. Narrow the
              catch to `requests.RequestException`. Validate the response shape and treat
              a missing/non-boolean "allowed" as a hard failure, not a yes. If a
              fail-open policy is genuinely wanted for availability reasons, it must be an
              explicit, alarmed, rate-limited decision, not a bare `except`.
```

```
[CRITICAL] Steady state / unattended operation, main():94-100 + rebuild_cache():+flush_pending()
Fault:        Any exception escapes a scheduled job — fetch_catalog re-raising after 4
              failed attempts inside rebuild_cache, `known_skus()` raising, or the ack POST
              in flush_pending failing.
Propagation:  `schedule.run_pending()` propagates job exceptions. There is no try/except
              around the `while True` loop, so the exception unwinds out of main() and
              the scheduler thread dies. The ThreadPoolExecutor threads are non-daemon, so
              the process does not exit and no supervisor restarts it. The worker is now a
              zombie: it still processes intake, still appends to PENDING, but flush_pending
              never runs again.
Outcome:      Silent, permanent loss of the ack path. PENDING grows without bound until the
              process is OOM-killed, taking all in-memory orders with it. Absolutely
              requires a human, and nothing signals the condition — the process is "up".
Fix:          Wrap `run_pending()` in a try/except that logs and continues, and wrap each
              job body in its own error boundary. Add a liveness/readiness signal that
              reflects "scheduler ticked within the last N seconds" rather than "process
              exists", so a supervisor restarts it. Run the scheduler on a dedicated thread
              so a long job cannot block the tick loop (today an hour-long flush blocks the
              next tick entirely). Test by making the catalog stub 500 and asserting the
              loop survives.
```

```
[CRITICAL] Steady state / change, PENDING (module global, line 12) + handle():75 + intake():81
Fault:        Any restart — a deploy, an OOM kill, a SIGTERM, a spot reclaim.
Propagation:  PENDING is a plain in-process list with no persistence and no graceful
              shutdown handler. It holds two different things: raw orders appended by
              intake(), and `{"order": id, "result": ...}` records appended by handle().
              flush_pending POSTs both shapes to `/ack`, so raw orders are acked as if they
              were results — a correctness fault independent of the resilience one. On
              shutdown, everything in PENDING and everything queued in POOL is discarded,
              including orders already submitted to the partner but not yet acked.
Outcome:      Orders that were fulfilled are never acknowledged upstream, and orders
              accepted at intake are never submitted at all — silently, with no dead-letter
              record. Reconciliation is manual. Recovery requires a human with a data diff.
Fix:          Move PENDING to durable storage (the upstream queue with explicit ack, or a
              database table) so restart is safe. Separate the intake backlog from the
              result backlog — they are different states and must not share a list. Install
              a SIGTERM handler: stop accepting intake, `POOL.shutdown(wait=True)` with a
              bounded grace period, flush, then exit. Also add a bound to PENDING with
              back-pressure at intake (below). Verify by `kill -9` mid-batch and asserting
              zero lost orders.
```

```
[MAJOR] Overload / back-pressure, intake():78-83 and POOL (line 11)
Fault:        Upstream delivers a large batch, or the partner slows down so completions
              lag arrivals.
Propagation:  intake() appends every order to PENDING and submits every order to POOL with
              no admission control. ThreadPoolExecutor's work queue is unbounded, so
              accepted-but-unstartable work accumulates in memory with no limit. Because
              submit_order can block forever, the 8 workers drain at a rate that can be
              zero while intake continues to accept. Overload is converted into unbounded
              latency and then memory exhaustion, and every queued order becomes stale
              before it is touched.
Outcome:      Latency grows without limit rather than a rejection rate rising; eventually
              OOM, which loses everything (see above). Nothing sheds, nothing signals.
Fix:          Bound the executor's queue explicitly (subclass or use a semaphore sized to,
              say, 4x max_workers) and have intake() refuse or block when full, so
              back-pressure reaches the upstream queue instead of being absorbed. Attach a
              deadline to each order at intake and discard work whose deadline has passed
              before starting it. State a shed policy. Measure queue depth and export it.
```

```
[MAJOR] Isolation, POOL (line 11) shared by handle() and record_analytics():65,73
Fault:        The fulfilment partner is slow (the expected case), or analytics.internal
              hangs.
Propagation:  One 8-thread pool serves the critical path (handle/submit_order) and the
              non-critical path (record_analytics). record_analytics has no timeout, so a
              hung analytics endpoint parks pool threads permanently. handle() also submits
              into the same pool it is executing in, so analytics work competes with — and
              can indefinitely starve — order handling. The returned Future is discarded,
              so any exception is swallowed and never surfaces.
Outcome:      An analytics outage, which should be invisible to customers, stops order
              fulfilment entirely. Non-critical work has taken down the critical path.
Fix:          Give analytics its own small pool (2 threads) with a bounded queue that drops
              on overflow, and a short timeout (`timeout=(1.0, 2.0)`). Never submit
              optional work into the critical pool. Attach a done-callback that logs
              exceptions. Ideally make analytics fire-and-forget to a local buffer.
```

```
[MAJOR] Isolation, SESSION (line 13) shared across all four destinations and all threads
Fault:        The partner becomes slow.
Propagation:  A single requests.Session means a single urllib3 connection pool, default
              pool_maxsize=10, shared by the partner, auth, catalog and analytics across 8
              worker threads plus the scheduler thread. Slow partner connections occupy the
              pool; calls to catalog and auth then contend for connections or churn new
              ones ("Connection pool is full" discards), adding latency to dependencies
              that are perfectly healthy. The bulkhead does not exist: one destination's
              latency is charged to all of them. requests.Session is also not documented as
              thread-safe, and it is being used concurrently from ~9 threads.
Fix:          One Session per destination, each with its own HTTPAdapter sized deliberately
              (`pool_maxsize` >= worker count, `max_retries=0` so urllib3 does not add a
              hidden second retry layer on top of the explicit ones). Confirm thread
              ownership or use thread-local sessions.
```

```
[MAJOR] Retries / timeouts, enrich():58-62 and fetch_catalog():21-34
Fault:        catalog.internal degrades.
Propagation:  enrich() calls fetch_catalog once per line, sequentially, with no cap on line
              count and no overall deadline. fetch_catalog does have backoff and jitter —
              the one genuinely good mechanism here — but it retries on every
              RequestException, and `raise_for_status()` turns a deterministic 404 or 400
              into an HTTPError, which is a RequestException. So a permanently-missing SKU
              costs 4 attempts and ~1.4s of sleeping, per line, purely as amplification.
              Worst case per order is lines x 4 x (3s read timeout + backoff) — minutes of
              a pool thread held for one order, multiplied across 320 threads. A failure
              at the last attempt raises out of handle(), so the order is dropped with no
              dead-letter and no record, while its raw copy sits in PENDING forever and
              gets acked as a bogus result.
Outcome:      Catalog slowness exhausts the pool and stops order submission. Enrichment,
              which is decoration, has become a hard availability dependency.
Fix:          Retry only on 5xx/429/connect/read errors; treat 4xx as terminal. Impose a
              per-order enrichment deadline and degrade — submit the order with
              `detail: None` and a flag — rather than failing it. Batch the lookups into
              one call, or bound concurrency. Catch the terminal failure in handle() and
              route the order to a dead-letter store.
```

```
[MAJOR] Self-inflicted load, main():95-96 — schedule.every().hour.at(":00") and .day.at("00:00")
Fault:        Nothing external. The clock.
Propagation:  All 40 instances run the same two jobs at the same wall-clock instant.
              At :00 every hour, 40 instances simultaneously POST their entire PENDING
              backlog to the partner's /ack endpoint, serially and without timeouts. At
              00:00 daily, 40 instances simultaneously clear their caches and re-fetch the
              full SKU list and then every SKU, each with up to 4 retries — a synchronized
              stampede of 40 x N x 4 requests at an internal service that is sized for
              steady state. `random` is imported and used for retry jitter but not applied
              to any schedule.
Outcome:      A predictable, recurring, self-generated load spike. The catalog service is
              most likely to fail at exactly midnight, which is also when the fewest people
              are watching.
Fix:          Jitter every schedule: offset each instance by
              `random.uniform(0, 3600)` / `random.uniform(0, 1800)` seeded from the instance
              identity, or drive these from a single leader rather than all 40. Never
              schedule fleet-wide work on a fixed minute.
```

```
[MAJOR] Timeouts, record_analytics():66, flush_pending():90, submit_order():51
Fault:        Any of these endpoints accepts the connection and never responds.
Propagation:  Three of the seven outbound calls pass no `timeout`, and requests' default is
              to wait forever. flush_pending's ack POST runs on the scheduler thread, so a
              single hung ack blocks the scheduler permanently — no further flushes, no
              cache rebuild, no tick. This is the leaked-resource failure mode: not an
              error, just a wait that never ends.
Outcome:      Permanent, silent stall of the scheduler and of pool threads. Needs a human.
Fix:          Every one of them gets an explicit `timeout=(connect, read)` tuple derived
              from observed p99, not a round number. Adopt a lint rule or a wrapper that
              makes a timeout-less call impossible to write.
```

```
[MINOR] Overload / correctness, flush_pending():86-91
Fault:        PENDING grows large during any partner slowdown.
Propagation:  `batch = list(PENDING)` copies the whole backlog, then `PENDING.remove(item)`
              scans the list per item — O(n^2) — while other threads concurrently append.
              `remove` matches by value, so two identical entries cause the wrong one to be
              removed. Bulk flush with no batching means one long-running operation rather
              than incremental progress; if it dies halfway, the work already acked is not
              distinguishable from the work not yet acked.
Fix:          Use a bounded queue with `get_nowait()`/`task_done()` semantics, or drain
              under a lock in fixed-size chunks (e.g. 500), acking in bulk where the API
              allows, and remove each item only after its ack is confirmed. Make the flush
              incremental and continuous rather than hourly and monolithic.
```

```
[MINOR] Self-inflicted load, rebuild_cache() + CACHE (module tail)
Fault:        Midnight arrives.
Propagation:  `CACHE.clear()` empties the cache *before* repopulating it, creating a window
              with zero hit rate. It is repopulated serially, so the window is long. It has
              a single fixed lifetime for every entry, so everything expires together —
              there is no staggering and no stampede protection. Separately: fetch_catalog
              never reads CACHE and never writes it. The cache is dead code; every lookup
              already goes to the origin. If it is ever wired up, the system will be
              sized against a cache it cannot survive losing.
Fix:          Build into a new dict and swap atomically, never clear-then-fill. Give entries
              individually jittered TTLs. Add single-flight so concurrent misses on the
              same SKU produce one origin request. Confirm the origin can serve the full
              miss rate before depending on the cache.
```

```
[MINOR] Integration points, known_skus() and all .json() call sites
Fault:        The catalog returns a very large or malformed listing.
Propagation:  `known_skus()` fetches an unpaginated listing sized by data this code does not
              control, into memory, with a 5s timeout and no error handling, then indexes
              `item["sku"]` without validation. `is_authorized` indexes `["allowed"]`,
              `enrich` indexes `["lines"]`, `handle` indexes `["id"]`. A trusted internal
              dependency having a bad day sends bad data, and the resulting KeyError either
              kills the scheduler or is caught by the fail-open handler.
Fix:          Paginate the listing and cap the accepted size. Validate every parsed response
              against a schema before use, and treat a schema violation as a dependency
              failure, not as data.
```

```
[NOTE] Evidence, whole file
There is no circuit breaker, no metric, no structured log, no health or readiness endpoint,
and no test of any degraded path. `import threading` (line 4) is unused — no lock guards
PENDING or CACHE despite ~9 threads touching them, which reads as concurrency that was
intended and then not implemented. Degradation here is entirely invisible: fail-open auth,
swallowed analytics errors, dropped orders, and a dead scheduler all present as a healthy
process.
```

---

```
Survives:      Transient, prompt catalog errors — fetch_catalog is the one call with
               bounded attempts, exponential backoff and jitter, and both connect and read
               timeouts set deliberately. That is the correct shape and should be the
               template for every other call here.

Does not survive:
               - Partner slowness or 5xx: infinite, delay-free, timeout-less retry loop
                 that saturates all threads on all 40 instances and amplifies the partner's
                 incident into a self-inflicted DoS.
               - Partner returning non-JSON 200: identical hot loop, forever.
               - Auth outage: silently ships unauthorized orders.
               - Analytics or catalog slowness: exhausts the shared pool and the shared
                 connection pool, stopping order fulfilment.
               - Any exception in a scheduled job: kills the scheduler permanently while
                 the process stays "up" and PENDING grows to OOM.
               - Any restart: in-flight and pending orders lost with no reconciliation.
               - Midnight and the top of every hour: fleet-synchronized load spikes.

Amplifiers:    Unbounded retry with no backoff aimed at the weakest dependency; 4x retry on
               deterministic catalog 4xx, multiplied by lines per order; a single shared
               connection pool and a single shared thread pool that couple all four
               dependencies together; unbounded executor queue and unbounded PENDING that
               convert overload into memory exhaustion; 40 instances acting in unison on a
               fixed clock; non-idempotent order POSTs retried without a key, so the
               amplification also duplicates real orders.

Needs a human: Scheduler death after an unhandled job exception (no signal, no restart).
               Order loss on restart (manual reconciliation against the partner).
               Duplicate orders created by retried non-idempotent POSTs.
               Unauthorized orders shipped during an auth outage.
               A stalled worker blocked on a timeout-less call — indistinguishable from
               idle, so no alert exists to wake anyone in the first place.

Highest-leverage next steps:
1. Fix submit_order: explicit connect/read timeouts, max 5 attempts under a 60s total
   deadline, exponential backoff with full jitter, retry only 5xx/429/transport errors,
   idempotency key per order, and a circuit breaker with a single half-open probe and a
   gradual ramp. This one function is responsible for the top three failure modes.
2. Make is_authorized fail closed, with the order parked and alarmed rather than shipped.
3. Add a timeout to every remaining outbound call, and wrap the scheduler loop and each job
   in an error boundary so a single exception cannot silently retire the instance.
4. Bound PENDING and the executor queue, apply back-pressure at intake(), and move PENDING
   to durable storage with a SIGTERM handler that drains before exit.
5. Split the thread pool and the HTTP session per dependency so analytics and catalog can
   never consume what order submission needs.
6. Jitter both schedules across the fleet and swap rebuild_cache to build-then-swap.
7. Then prove it: a load test against stubs that are slow, then 503, then hang, then return
   HTML — with the process killed mid-batch — asserting zero duplicates, zero lost orders,
   bounded partner request rate during the outage, and automatic recovery without a human.
```
