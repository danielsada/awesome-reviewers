```
Component:      sync_worker.py — background worker syncing orders to a third-party fulfilment partner
Dependencies:   partner.example.com/v1/orders (third party, CRITICAL, variable and occasionally very poor latency)
                partner.example.com/v1/orders/ack (third party, CRITICAL for result flush)
                catalog.internal (nominally optional, CRITICAL in practice — enrich() is inline and blocking)
                auth.internal (declared optional; currently a no-op because it fails open)
                analytics.internal (optional, but shares the only thread pool and has no timeout)
                upstream queue feeding intake(), DNS, TLS, and the process's own memory
Blast radius:   ~40 instances, all identically configured, all scheduled on the same wall-clock
                minute. Every failure mode below occurs on all 40 simultaneously. Orders are held
                only in process memory, so the blast radius includes silent order loss.
Target:         None stated. No SLO, no measured capacity, no latency budget, no observability
                of any kind — no logging, no metrics, no health endpoint.
```

---

```
[CRITICAL] Retries, sync_worker.py:submit_order
Fault:        The fulfilment partner becomes slow or returns 5xx — stated as expected behavior
              for this dependency.
Propagation:  `while True` with no attempt cap, no total-time bound, no backoff, no jitter, and
              no timeout on the POST. requests defaults to waiting forever. A hung partner
              parks the worker thread permanently; a 5xx partner is hammered in a tight loop at
              the speed of the network. There are 8 worker threads per instance and ~40
              instances: up to 320 threads spinning retries at maximum rate against a
              dependency that is already failing. This is the classic amplification pattern —
              load rises fastest exactly when partner capacity is lowest, guaranteeing the
              partner cannot recover while the fleet is running.
Outcome:      Total, indefinite outage of order submission. The pool fills with stuck handle()
              tasks, intake() silently accumulates work that will never run, and the partner is
              held down by the fleet. Does not self-heal — recovery requires the partner to
              survive 320 concurrent hot loops.
Fix:          Bound it: max 5 attempts AND a hard 30s total budget. Full-jitter exponential
              backoff (`sleep(random.uniform(0, min(cap, base * 2**attempt)))`). Set
              `timeout=(2.0, 10.0)` on the POST. Retry only on connect errors, read timeouts,
              429, and 502/503/504 — never on 500 from a non-idempotent write without an
              idempotency key. Exercise by pointing a test instance at a proxy that returns 503
              for 10 minutes and asserting request rate stays flat, not rising.
```

```
[CRITICAL] Retries / idempotency, sync_worker.py:submit_order
Fault:        A POST to the partner succeeds server-side but the response is lost — a read
              timeout, a reset mid-response, or a 502 from an intermediary. This is routine with
              a slow third party.
Propagation:  The loop retries. There is no idempotency key on the order and no deduplication.
              Each retry creates another order. Combined with the unbounded loop above, a single
              slow response can produce an unbounded number of duplicate fulfilments.
Outcome:      Customers receive duplicate shipments and duplicate charges. Silent, permanent,
              and not visible in any monitoring because nothing is logged. Requires manual
              reconciliation with the partner.
Fix:          Generate a stable idempotency key per order (`Idempotency-Key: order["id"]`) and
              require the partner to honour it; if the partner does not support one, do not retry
              the POST — record the ambiguous outcome and reconcile via a read-back. Test by
              killing the connection after the request is sent and asserting exactly one order
              exists.
```

```
[CRITICAL] Degradation and fallbacks, sync_worker.py:is_authorized
Fault:        auth.internal is slow, returns a malformed body, or omits the "allowed" key.
Propagation:  `except Exception: return True` catches everything — timeouts, connection errors,
              JSON decode failures, KeyError on a valid-but-changed response — and returns
              authorized. The authorization check fails open. A 4-second stall (timeout=2.0
              applies to connect and read separately) is enough. Note this also fires on a
              *successful* response whose shape changed, so a routine deploy of auth.internal
              disables authorization fleet-wide.
Outcome:      Unauthorized orders are submitted to the partner and fulfilled. Not user-visible
              as an outage, which is worse: nothing alerts, and the damage is real goods shipped
              against orders that should have been refused. Recovery requires clawback.
Fix:          Fail closed. Distinguish "denied" from "cannot determine". On a determination
              failure, either reject or park the order for later evaluation — never proceed.
              Catch `requests.RequestException` specifically, validate the response body, and
              treat a missing "allowed" key as an error. If availability of auth is genuinely the
              constraint, add a short-TTL cached prior decision per customer with a bounded
              staleness, not a blanket True. Add a test that asserts a 500 from auth results in
              zero submitted orders.
```

```
[CRITICAL] Overload / self-inflicted load, sync_worker.py:flush_pending + main
Fault:        An ack POST to the partner hangs or raises. Both are certain given the stated
              partner behavior.
Propagation:  Two separate collapses from one call. (a) The POST has no timeout, so it waits
              forever — and it runs on the single-threaded scheduler loop. One hung ack freezes
              `main()` permanently: no further flushes, no cache rebuild, no scheduled work ever
              again. The process stays alive and looks healthy. (b) If it raises instead,
              `schedule.run_pending()` propagates the exception through `main()`'s unguarded
              `while True` and the process exits. Because every instance is scheduled at `:00`
              with no jitter, all ~40 instances hit the same partner endpoint in the same second
              and all ~40 die or freeze together.
Outcome:      Fleet-wide halt from a single partner hiccup. Everything in PENDING and everything
              in flight in the pool is in memory only and is lost on exit. Needs a human to
              restart, and the lost orders are unrecoverable.
Fix:          `timeout=(2.0, 10.0)` on the ack POST. Wrap every scheduled job body in a
              try/except that logs and continues. Move flush off the scheduler thread. Jitter the
              schedule: run every hour at a per-instance random offset within the hour, seeded by
              instance identity. Persist PENDING durably (see below) so a crash is not data loss.
```

```
[CRITICAL] Steady state / correctness, sync_worker.py:PENDING, intake, handle, flush_pending
Fault:        Normal concurrent operation. No fault required.
Propagation:  PENDING is a module-level list mutated from the pool threads (intake appends raw
              orders, handle appends `{"order": ..., "result": ...}` result records) and from the
              scheduler thread (flush_pending removes). Three defects compound: (1) it holds two
              incompatible shapes, so flush_pending POSTs raw order bodies to `/ack` as though
              they were acks; (2) `list(PENDING)` snapshot followed by `PENDING.remove(item)`
              matches by dict *equality*, so it removes the first equal element, not the one
              acked — with duplicate-looking records it removes the wrong entry, and if the entry
              is already gone `remove` raises ValueError, which kills the process per the finding
              above; (3) it is unbounded and never trimmed on the failure path, so it grows for
              the full hour between flushes and forever once flushes start failing.
Outcome:      Wrong data sent to the partner's ack endpoint, acks lost or double-sent, steady
              memory growth ending in OOM on all 40 instances, and process death from ValueError.
              Does not self-heal.
Fix:          Replace with a bounded, durable, keyed store — a queue with a maximum size and
              records keyed by order id, or an external durable queue. Separate the intake
              backlog from the results backlog; they are different things. Guard all access with
              a lock or use `queue.Queue(maxsize=N)`. Remove by key after a confirmed 2xx ack,
              never by value. Make ack idempotent so a redelivery is harmless.
```

```
[MAJOR] Isolation and blast radius, sync_worker.py:POOL, handle, intake, record_analytics
Fault:        The partner is slow (expected), or catalog.internal is slow.
Propagation:  One `ThreadPoolExecutor(max_workers=8)` serves everything: order handling, and
              optional analytics writes. `handle()` runs on the pool and submits *to the same
              pool* — a self-feeding pattern that starves the pool under load. Once 8 handle()
              tasks are stuck in submit_order's infinite loop, nothing else executes. The
              executor's internal work queue is unbounded, so `intake()` accepts an unlimited
              batch and enqueues it all with no back-pressure and no rejection: overload becomes
              unbounded latency and unbounded memory rather than a visible rejection rate. The
              optional analytics call — no timeout, no error handling, its Future never read so
              its exception is swallowed — can itself consume all 8 workers indefinitely if
              analytics.internal hangs, taking down order submission entirely.
Outcome:      A slow *optional* dependency stops the critical path. Intake appears to succeed
              while nothing progresses. Memory grows until OOM. No signal anywhere.
Fix:          Separate pools sized per destination: partner submission, catalog enrichment, and
              analytics each get their own bounded pool with a bounded work queue
              (`queue.Queue(maxsize=...)` in front, or a semaphore per destination). Reject in
              `intake()` when the queue is full and let the upstream queue retain the work —
              back-pressure at the entrance, where rejection is cheap. Never submit to the pool
              you are running on. Give analytics a 1s timeout and a fire-and-forget path that
              cannot block order flow.
```

```
[MAJOR] Timeouts / integration points, sync_worker.py:enrich + fetch_catalog
Fault:        catalog.internal degrades, or an order arrives with 500 lines.
Propagation:  `enrich` makes one network call per line, serially, on the critical path, with no
              cap on line count and no batch endpoint. Each call is up to 4 attempts of
              (1s connect + 3s read) plus backoff sleeps — roughly 17s worst case per line, and
              the sleeps are held on a pool thread. A 50-line order can occupy a worker for over
              14 minutes. Nobody knows how many network calls one order makes; it is chosen by
              data the code does not control. There is no overall deadline, so enrichment can
              still be running long after any upstream caller has given up.
Outcome:      Pool exhaustion from catalog latency alone, with the partner perfectly healthy.
Fix:          Batch the lookup into one call per order, or cap concurrency and total enrichment
              time with a per-order deadline (e.g. 10s) that is checked before each call and
              shrinks as it is consumed. Cap lines per order and reject beyond it. Treat catalog
              detail as optional: on deadline, submit the order without `detail` and mark it
              degraded, rather than blocking fulfilment on an enrichment.
```

```
[MAJOR] Circuit breaking, sync_worker.py — absent throughout
Fault:        The partner has a sustained outage.
Propagation:  Nothing anywhere stops calling a persistently failing dependency. Every task
              continues to attempt full-rate submission for the duration. There is no fast
              rejection: `handle()` runs the auth check and the full enrichment — potentially
              minutes of catalog calls — before discovering that submission is impossible.
Outcome:      The caller's resources are consumed producing work that is discarded, and the
              partner's recovery is delayed by the sustained fleet load.
Fix:          A circuit breaker per destination, tripping on error rate over a rolling window,
              with half-open probing limited to a small number of requests and a *gradual* ramp
              back to full rate — not all-or-nothing, which knocks the partner straight back
              down. Because state is per-instance across 40 instances, cap probe concurrency
              (e.g. one probe per instance per 30s with jitter) so the aggregate probe load is
              bounded. Check the breaker at the top of `handle()` before doing any enrichment
              work.
```

```
[MAJOR] Self-inflicted load, sync_worker.py:rebuild_cache, known_skus, main
Fault:        Midnight arrives.
Propagation:  `schedule.every().day.at("00:00")` fires on all ~40 instances in the same second.
              Each clears its cache and then serially re-fetches every SKU, each fetch carrying
              its own 4-attempt retry policy. `known_skus()` is an unbounded listing with no
              pagination, sized by catalog data. The result is a synchronized fleet-wide
              stampede against catalog.internal with a simultaneously cold cache on every
              instance — a cache-clear-then-refill is the textbook way to exceed the origin's
              capacity. If catalog is slow, the rebuild's retries amplify it, and because
              rebuild runs on the scheduler thread it also blocks `flush_pending`.
              Compounding this: `fetch_catalog` never reads CACHE, so the cache is written and
              never used. All of this load is for nothing.
Outcome:      A nightly catalog brown-out, plus a stalled flush loop, recurring every 24 hours.
Fix:          Delete CACHE and rebuild_cache, or make fetch_catalog actually read it. If kept:
              refresh incrementally with per-key randomized TTLs rather than clearing wholesale;
              stagger the schedule with a per-instance random offset; paginate `known_skus`;
              add single-flight so concurrent misses for the same SKU produce one origin call;
              and run it off the scheduler thread. Verify the system still meets its latency
              target with the cache empty — if it cannot, the cache is load-bearing and needs to
              be treated as a critical dependency.
```

```
[MAJOR] Change and recovery, sync_worker.py — no shutdown or startup handling
Fault:        A deploy, a scale-in, or an OOM kill. Deploys happen; this is the most likely
              event in the list.
Propagation:  No signal handler, no `POOL.shutdown(wait=True)`, no draining. On SIGTERM the
              process exits with orders sitting in the executor's queue, orders mid-flight in
              `handle()`, and results sitting in PENDING — all memory-only, all lost with no
              record and no way to identify what was lost. On the other side, all instances
              start together, immediately open connections and begin work with no readiness
              gate and no startup jitter.
Outcome:      Silent order loss on every deploy, proportional to backlog depth. There is no
              health signal distinguishing "not ready" from "wedged", so the frozen-scheduler
              state described above is indistinguishable from healthy.
Fix:          Install a SIGTERM handler: stop accepting from intake, drain the pool with a
              bounded grace period, flush PENDING, then exit. Make the work durable so an
              ungraceful kill is recoverable — the process will sometimes just be killed.
              Add a readiness endpoint reflecting queue depth and breaker state, and a liveness
              check that fails when the scheduler loop has not ticked recently.
```

```
[MINOR] Timeouts, sync_worker.py:is_authorized, known_skus, fetch_catalog
Fault:        Any of the internal services is slow.
Propagation:  `timeout=2.0` and `timeout=5.0` are scalars, which requests applies separately to
              connect and read — the real bound is roughly double the stated number. The values
              are round numbers with no visible relationship to observed latency. There is no
              composition: no request-level deadline is established at intake and propagated
              inward, so each call's budget is independent and the total per order is the sum of
              every leaf timeout multiplied by every retry.
Fix:          Use tuple timeouts everywhere. Derive values from measured p99 latency. Establish
              a deadline at intake, pass it down, and shrink each call's timeout to the remaining
              budget; abandon work whose deadline has already passed instead of starting it.
```

```
[MINOR] Integration points / response validation, sync_worker.py:submit_order, is_authorized, known_skus
Fault:        A dependency returns HTML from a load balancer, an empty body, or a JSON shape that
              changed.
Propagation:  `response.json()` is called with no content-type or schema check in four places.
              In `submit_order`, any status below 500 — including 400 and 404 — is treated as
              success and its body returned as a result, so a rejected order is recorded as
              fulfilled. `is_authorized` indexes `["allowed"]` directly, and the resulting
              KeyError is swallowed into the fail-open path.
Fix:          Validate status explicitly (2xx is success; 4xx is a terminal failure that must be
              recorded as such, not returned as a result). Validate the parsed body against an
              expected shape before use, and treat a shape violation as an error.
```

```
[NOTE] Evidence, sync_worker.py — whole file
There is no logging, no metrics, no tracing, and no test. Every failure path here is silent:
`except Exception: return True`, `except requests.RequestException: pass`, and an unread Future
for analytics. Degradation is indistinguishable from health. None of the resilience behavior in
this file has ever been observed, because none of it exists; the mechanisms added in response to
this review will be equally unverified until they are deliberately triggered.
Fix: instrument request rate, error rate, and latency per destination, plus queue depth and
breaker state. Then induce each fault — partner returning 503, partner hanging, catalog slow,
auth returning garbage, SIGTERM mid-batch — in a load test at fleet scale, with a hypothesis
stated in advance, and confirm recovery is automatic and bounded in time.
```

---

```
Survives:      Transient catalog.internal errors — fetch_catalog is the one competent function
               here: bounded attempts, exponential backoff, real jitter, tuple timeout, and it
               re-raises rather than inventing an answer. A clean 4xx from the partner also
               terminates rather than looping.

Does not survive:
               A slow or erroring fulfilment partner — the stated, expected condition. It
               produces an unbounded retry loop with no timeout, pool exhaustion, memory growth,
               and duplicate orders.
               A hung or throwing ack call — freezes or kills all 40 instances at :00 together.
               A slow analytics.internal — an optional dependency that can consume the entire
               shared pool and stop order submission.
               A slow catalog.internal — inline serial per-line enrichment blocks the critical
               path with no deadline.
               An auth.internal outage or response-shape change — authorization silently
               disabled fleet-wide.
               Any deploy — in-flight and pending orders are lost with no record.
               Midnight — synchronized fleet-wide cache stampede.

Amplifiers:    `while True` retry with no backoff, no jitter, no cap, and no timeout, running on
               up to 320 threads, aimed at the least healthy component.
               Retry stacking: 4 catalog attempts per line × unbounded lines per order, inside an
               unbounded submission retry.
               Unbounded intake with an unbounded executor queue — no back-pressure, no shedding.
               Unbounded PENDING list.
               Fixed-minute schedules across 40 identical instances with no jitter.
               Cache clear-and-refill against a single origin, simultaneously, everywhere.

Needs a human: Process death from ValueError in flush_pending or an unhandled scheduler exception.
               A wedged process hung forever on the timeout-less ack POST — alive, silent, doing
               nothing.
               OOM from PENDING growth.
               Reconciliation of duplicate orders created by non-idempotent retries.
               Reconstruction of orders lost on shutdown, which is likely impossible.
               Reversal of anything fulfilled while authorization was failing open.

Highest-leverage next steps:
1. Put a timeout on every request in the file. Four of the seven calls have none, and each is a
   path from "partner is slow" to "worker is dead". This is a one-line change per call site with
   the largest single reduction in blast radius.
2. Replace submit_order's `while True` with bounded attempts, a total time budget, full-jitter
   backoff, retry only on retryable classes, and an idempotency key. This removes both the
   amplification and the duplicate-order correctness bug.
3. Make is_authorized fail closed and stop catching bare Exception. A permission check that
   fails open is not a resilience trade-off, it is an absent control.
4. Bound the queues and split the pools: a maxsize-bounded intake queue that rejects when full,
   and separate bounded pools for partner, catalog, and analytics, so optional work cannot
   consume the critical path.
5. Make PENDING durable, keyed, bounded, and lock-guarded, with a single record shape; wrap
   scheduled jobs so an exception cannot kill main(); add a SIGTERM drain.
6. Jitter every schedule per instance and fix or delete the unused CACHE and its midnight
   rebuild.
7. Add a circuit breaker per destination with gradual ramp-back, then instrument and deliberately
   induce each failure above under load to confirm any of this actually works.
```