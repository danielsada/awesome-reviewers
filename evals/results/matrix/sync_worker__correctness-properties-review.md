# correctness-properties-review.md

Fixture: `sync_worker.py`  
Elapsed: 205s

---

# Correctness Properties Review — `sync_worker.py`

```
State variables:
  PENDING: list, module-global, heterogeneous. Written by intake() (raw order dicts, from
           main/caller thread) and by handle() (result dicts {"order","result"}, from up to
           8 pool threads). Removed only by flush_pending() (main thread).
  order dicts: mutable, aliased. The SAME object is stored in PENDING by intake() and later
           mutated in place by enrich() in a pool thread.
  POOL: ThreadPoolExecutor(8). Implicit state = 8 thread slots + an UNBOUNDED internal work
           queue. Written by intake() (N submits/batch) and by handle() (1 submit each).
  SESSION: requests.Session, shared by all threads. Implicit state = HTTPAdapter connection
           pool (default pool_connections=10, pool_maxsize=10), cookie jar.
  CACHE: dict, written by rebuild_cache() (main thread). Read by nobody.
  schedule's job registry: next_run timestamps, driven by wall clock. Main thread.
  Implicit: whether a submit_order POST is in flight; whether the partner already accepted an
           order whose response was lost; retry attempt index inside submit_order (unbounded);
           position in flush_pending's iteration.
  External: partner order state (owned by third party), auth service verdict, catalog rows,
           upstream queue offsets, the other ~39 instances' PENDING lists.
  Environmental: wall clock (schedule uses local time, so DST too), deployed code version,
           process liveness.

Type invariant (violated by construction):
  PENDING is declared as one list but holds two disjoint shapes. There is no legal predicate
  satisfied by all its members. flush_pending() treats every member as an ack payload.

Invariants:
  I1. An order is submitted to the fulfilment partner at most once. (Conservation / money.)
  I2. An order is acked upstream at most once, and only after it was actually submitted.
  I3. No order reaches the partner unless the auth service affirmatively allowed it.
  I4. Every element of PENDING is a well-formed ack payload.
  I5. An order that has been acked upstream has a durable record of its result.
  I6. At most one worker (across all ~40 instances) is handling a given order id.
  I7. An analytics event exists for order X only if X was submitted.
  I8. PENDING, the POOL work queue, and open connections are bounded.
  I9. CACHE agrees with the catalog, or is empty; readers never see a partial rebuild.
  I10. An object being serialized to JSON is not concurrently mutated.

Liveness:
  L1. Every order accepted by intake() eventually reaches a terminal state (submitted+acked,
      or visibly failed).
  L2. flush_pending() runs forever, once per hour, for the life of the process.
  L3. Every pool thread is eventually returned to the pool.
  L4. PENDING eventually drains.
  L5. The process eventually exits on shutdown, having flushed or persisted PENDING.

Transitions:
  T1.  intake(orders): always enabled; appends N raw orders to PENDING, submits N handle jobs.
  T2.  handle→is_authorized: returns partner-visible True on ANY exception.
  T3.  handle→enrich: mutates order["lines"][i]["detail"] in place, up to 4 HTTP calls/line.
  T4.  handle→POOL.submit(record_analytics): enqueues from inside a pool thread.
  T5.  handle→submit_order: loops until a <500 response; no timeout, no bound, no delay.
  T6.  handle→PENDING.append(result): only reached if no step above raised.
  T7.  flush_pending: POST ack, then PENDING.remove(item), per item, no error handling.
  T8.  rebuild_cache: CACHE.clear() then N fetch_catalog calls.
  T9.  main loop: run_pending every ~1s; any job exception escapes.
  Environment-supplied transitions (unwritten, but real):
  T10. Process dies (SIGTERM on deploy) at an arbitrary point.
  T11. Upstream redelivers the same order batch (at-least-once queue).
  T12. Partner receives the POST, then the connection breaks before the response.
  T13. Partner returns 429 or 400.
  T14. Auth service returns 403, 500, HTML, or times out.
  T15. Two of the 40 instances handle the same order id concurrently.
  T16. Wall clock jumps (NTP step, DST) forward or backward.
  T17. Old and new code versions both flush at :00 during a rolling deploy.
```

---

```
[CRITICAL] I3 (authorization) is unenforced, is_authorized()
Property: No order is submitted unless the auth service affirmatively returned allowed=true.
Trace:
  Initial: order O for a customer the auth service denies.
  1. Auth service is under load and returns 503 with an HTML error page.
  2. response.json() raises ValueError. `except Exception` catches it.
  3. is_authorized returns True.
  4. handle() submits O to the partner. Fulfilment occurs.
  Violated: I3. Identically for a 403 body without an "allowed" key (KeyError), a timeout,
  a DNS failure, or a partial auth outage. The check has no failure mode that denies.
Impact:  Every order is fulfilled whenever the auth service is unhealthy — which the comment
         states is the normal condition ("auth service is flaky"). This is an authorization
         boundary that fails open, silently, with no log and no metric. Across 40 instances a
         30-second auth blip fulfils every unauthorized order in flight.
Fix:     Fail closed: on any error, do not submit; park the order in a retry/quarantine state
         with a bounded deadline and an alarm. Separate transport failure (retry) from an
         explicit deny (drop) from a malformed response (alarm) — never collapse them into
         one boolean. Check status_code explicitly and parse into a typed result rather than
         indexing a dict. Test: inject 500/timeout/HTML-body/403 and assert zero POSTs to
         FULFILMENT_URL.
```

```
[CRITICAL] I1 (submit at most once) — retry without idempotency, submit_order()
Property: For each order id, the partner records at most one order.
Trace:
  Initial: order O, partner healthy but slow.
  1. Worker POSTs O. The partner accepts and commits it.
  2. The response is lost (partner-side LB timeout, TCP reset, our process's socket dies).
     requests raises RequestException; `pass`.
  3. Loop iterates immediately. Worker POSTs O again, byte-identical, no idempotency key.
  4. Partner commits a second order.
  Violated: I1. The customer is fulfilled and billed twice.
Impact:  Duplicate physical fulfilment and duplicate charges. Nothing in this file could ever
         detect it: PENDING records only the last result, and there is no reconciliation.
         The loop is unbounded, so a partner that accepts-then-times-out repeatedly produces
         unboundedly many duplicates of one order. T11 (upstream redelivery) and T15 (two
         instances, same order) reach the same violation by other routes.
Fix:     Send a stable idempotency key derived from order["id"] (plus an attempt-invariant
         nonce) on every attempt, and require the partner to dedupe on it — this is the only
         mechanism that survives T12. Additionally bound the loop (max attempts + wall-clock
         deadline) and retry only on connect errors/5xx/429. Test: a fake partner that always
         commits and then drops the response; assert exactly one committed order.
```

```
[CRITICAL] I4/I2 — PENDING holds two types; every order is acked twice, once as garbage
Property: Every element of PENDING is an ack payload {"order": id, "result": r}, and each
          order is acked exactly once, after submission.
Trace:
  Initial: PENDING = [].
  1. intake([O]) appends the RAW order dict O. PENDING = [O].
  2. handle(O) runs, submits successfully, appends {"order": O["id"], "result": r}.
     PENDING = [O, {"order":..., "result":...}].
  3. flush_pending() POSTs BOTH to /ack: first the raw order (wrong shape, no result),
     then the real ack.
  Violated: I4 at step 1; I2 at step 3 — the upstream sees two acks for one order, the first
  of which is a malformed payload that was sent before submission even happened.
Impact:  Depending on how upstream parses /ack, either every order is acked twice, or every
         ack is rejected and PENDING-equivalent state upstream never clears. Worse: if the
         raw order is flushed while handle() is still retrying (T5), the upstream is told
         about an order that has not been submitted and may never be.
Fix:     Two structures with two names and two types: an in-flight set (or better, no
         in-memory tracking at all) and an outbox of ack records. Make the illegal state
         unrepresentable — a typed AckRecord class, or separate `PENDING_ACKS` from
         `IN_FLIGHT`. Test: assert every payload posted to /ack validates against the ack
         schema, and assert exactly one ack per order id.
```

```
[CRITICAL] L2/L5 — one exception permanently stops the scheduler and wedges the process
Property: flush_pending runs every hour for the life of the process; the process either makes
          progress or exits.
Trace:
  Initial: process running, PENDING non-empty.
  1. 00:00. rebuild_cache() runs. known_skus() calls SESSION.get with no try/except; the
     catalog service returns 502.
  2. raise_for_status/json() raises. schedule.run_pending() does not catch it. It propagates
     out of main().
  3. The main thread dies. No more run_pending. flush_pending will never run again.
  4. Interpreter shutdown begins. On CPython >= 3.9 ThreadPoolExecutor threads are
     non-daemon and `_python_exit` joins them. A worker sitting in submit_order()'s infinite
     loop never returns.
  Violated: L2 and L5 simultaneously. The process does not exit, does not flush, and its PID
  is still alive.
Impact:  A silently dead worker that a liveness probe based on process existence will call
  healthy. PENDING grows without bound and is never flushed; orders keep being pulled and
  submitted by whatever still calls intake(), and none are ever acked. The same trace starts
  from flush_pending (T7 has no error handling either) or from rebuild_cache's fetch_catalog
  raising after 4 attempts.
Fix:     Wrap every scheduled job body in try/except that logs and increments a failure
         metric; the scheduler loop must be uncrashable. Add a watchdog metric
         (seconds_since_last_successful_flush) and alarm on it. Register a SIGTERM handler
         that stops intake, drains, and flushes. Test: make a scheduled job raise; assert the
         loop survives and the next job still runs.
```

```
[CRITICAL] I2/I5 — orders are acked whose handling silently failed
Property: An ack is sent only for an order that reached a known terminal state.
Trace:
  Initial: PENDING = [O] (raw, from intake).
  1. handle(O) → enrich(O) → fetch_catalog raises on the 4th attempt (catalog down).
  2. The exception propagates out of handle(). It is captured in the Future. Nobody calls
     .result(). Nothing logs it. The order is dropped.
  3. At :00, flush_pending POSTs the raw O to /ack.
  Violated: I2 and I5 — upstream is told the order is done; it was never submitted.
Impact:  Silent, permanent order loss, indistinguishable from success. Same trace via
         submit_order's `response.json()` raising on a non-JSON 4xx body, and via any
         AttributeError/KeyError on a malformed order. This is the highest-ranking class of
         defect by the rare-silent-permanent criterion.
Fix:     Never fire-and-forget a Future. Attach a done-callback (or use a wrapper) that logs
         and routes exceptions to a dead-letter path; an order with no terminal result must
         not be ackable. Structurally: only append to the ack outbox on success, and only
         ack from the outbox — which requires fixing the PENDING type confusion first.
```

```
[CRITICAL] I5 — PENDING is in-memory only; a deploy loses acks and re-submits orders
Property: An order submitted to the partner has a durable record; a restart does not
          re-submit it.
Trace:
  Initial: 14:30. PENDING holds 400 items (last flush 14:00). 30 orders in flight.
  1. Rolling deploy sends SIGTERM. There is no handler; the process dies.
  2. All 400 pending results and all 30 in-flight orders are gone.
  3. Upstream never received acks, so it redelivers the batch (T11).
  4. The new process submits all of them again. With no idempotency key (see above), the
     partner fulfils them a second time.
  Violated: I5, then I1.
Impact:  Duplicate fulfilment on every deploy, proportional to the 1-hour flush window and
         multiplied by 40 instances. Nothing detects it.
Fix:     Persist the outbox (transactional outbox pattern: write the ack record in the same
         transaction/store as the submission record, flush from storage). Failing that, at
         minimum: idempotency keys, a much shorter flush interval, and a SIGTERM drain.
```

```
[CRITICAL] I6 — no mutual exclusion per order across 40 instances
Property: At most one worker is handling a given order id at a time.
Trace:
  Initial: order O visible to the upstream queue; instances A and B poll it.
  1. Upstream redelivers O (at-least-once) or A's lease expires while A is stuck in
     submit_order's infinite loop.
  2. B's intake() receives O. B has no way to know A holds it — there is no lease, no lock,
     no conditional write, no dedupe table.
  3. A and B both POST O to the partner.
  Violated: I6, and therefore I1.
Impact:  Duplicate fulfilment. Undetectable from within this file.
Fix:     A lease or conditional write keyed on order id (unique index on submitted order id,
         or a compare-and-swap on a status column) — an *enforced* mechanism, since 40
         writers make anything weaker useless. Combine with partner-side idempotency keys so
         correctness does not depend on the lease being perfect.
```

```
[MAJOR] L3/I8 — submit_order has no timeout and no bound; the pool starves
Property: Every pool thread is eventually released; the POOL work queue is bounded.
Trace:
  Initial: partner degraded (stated as expected: "occasionally very poor").
  1. SESSION.post(FULFILMENT_URL, json=order) is called with NO timeout. requests' default
     is None — wait forever. A single hung connection pins a worker thread indefinitely.
  2. Eight such orders pin all 8 workers.
  3. intake() keeps calling POOL.submit(). The executor's queue is unbounded; it grows.
  4. record_analytics jobs (T4) submitted by already-running handles queue behind them and
     never run.
  Violated: L3, I8, and L1 for every queued order.
Impact:  Total stall with no error, no timeout, no alarm. Memory grows with the queue.
         Because the retry loop is tight with zero backoff, a partner returning 500 turns
         each of the 8 threads into a hot loop; 40 instances × 8 = 320 threads DoS-ing a
         third party that is already unhealthy, and the retry storm prevents its recovery.
Fix:     Explicit connect+read timeouts on every request in the file (submit_order,
         record_analytics, and the ack POST all have none). Bounded attempts with
         exponential backoff plus jitter and a wall-clock deadline; then dead-letter. A
         bounded work queue with backpressure into intake() instead of an unbounded one, and
         a circuit breaker. Test: fake partner that returns 500 forever — assert the call
         terminates within the deadline and the thread is released.
```

```
[MAJOR] I10 — an order dict is mutated while flush_pending is serializing it
Property: No object is JSON-encoded while another thread mutates it.
Trace:
  Initial: PENDING = [O] where O is the same object intake() appended and handle() will pass
           to enrich(). It is 14:59:59.
  1. Main thread: flush_pending() takes `batch = list(PENDING)` — a shallow copy holding a
     reference to O — and calls SESSION.post(..., json=O). The encoder begins walking O.
  2. Pool thread: enrich(O) executes `line["detail"] = fetch_catalog(...)`, inserting a key
     into a dict the encoder is iterating.
  3. The encoder raises RuntimeError: dictionary changed size during iteration.
  Violated: I10. And the exception escapes flush_pending → escapes run_pending → the
  scheduler dies (the CRITICAL above). Even without the exception, the ack payload is a
  torn read: half-enriched.
Impact:  Rare, schedule-dependent, and it kills the worker permanently when it hits.
Fix:     Never share a mutable object between the outbox and the workers. Deep-copy or, far
         better, put immutable ack records in the outbox and let enrich() build a new object
         instead of mutating in place.
```

```
[MAJOR] I2 — flush_pending's removal is equality-based and abortive
Property: Each acked item is removed exactly once; a failure to ack one item does not
          prevent acking the others.
Trace:
  Initial: PENDING = [A, B] where A == B (two redelivered copies of the same raw order —
           reachable via T11, and A and B are distinct objects).
  1. POST ack for A succeeds. PENDING.remove(A) removes the FIRST equal element. If the
     list order shifted, this can be B's slot; the identity accounting is wrong.
  2. POST ack for B raises (partner blip). The exception escapes; B is never removed and the
     rest of the batch is never acked. Scheduler dies (see CRITICAL above).
  Also: `remove` is O(n) inside an O(n) loop — O(n²). With a missed flush window PENDING
  reaches tens of thousands and the flush itself becomes the bottleneck.
Violated: I2, and L4 (PENDING stops draining).
Impact:  Wrong-item removal is silent; the abort is total.
Fix:     Iterate a drained snapshot: swap in a fresh list under a lock, ack from the
         snapshot, and re-queue only the failures. Track by identity/id, not equality.
         Per-item try/except so one bad item cannot block the batch.
```

```
[MAJOR] I1/I2 — 4xx and 429 are treated as success, submit_order()
Property: A result recorded as the partner's acceptance is in fact an acceptance.
Trace:
  1. 40 instances × 8 threads hit the partner. It returns 429 Too Many Requests.
  2. `response.status_code < 500` is true → return response.json().
  3. handle() records that as the result and acks it upstream.
  Violated: I2 — an order the partner explicitly refused is acked as fulfilled. A 400 from a
  malformed enrichment is likewise recorded as success (or raises on .json() and silently
  drops the order — see the silent-loss CRITICAL).
Impact:  Rate-limited orders are never fulfilled and are reported as done.
Fix:     Classify explicitly: 2xx → success; 429/503 → retry with Retry-After honoured;
         other 4xx → permanent failure, dead-letter with an alarm; 5xx → bounded retry.
```

```
[MAJOR] I7 — the analytics event precedes (and can outlive) the submission
Property: An analytics event for order X exists only if X was submitted.
Trace:
  1. handle() calls POOL.submit(record_analytics, enriched) BEFORE submit_order().
  2. record_analytics fires. Analytics now believes O was sent.
  3. submit_order loops forever against a dead partner, or the process is killed.
  Violated: I7 — causality inverted: the effect is recorded before its cause occurs, and the
  cause may never occur.
Impact:  Analytics permanently over-counts fulfilment; the discrepancy is invisible because
         nothing reconciles the two. record_analytics also has no timeout (pool starvation)
         and no error handling (its exception vanishes into an unread Future, so analytics
         silently under-counts on the other side too — the count is wrong in both directions
         and no bound can be put on the error).
Fix:     Emit the event after a confirmed submission, with the outcome in the payload. Make
         the analytics call non-blocking with a timeout and an explicit drop metric.
```

```
[MAJOR] I8/L4 — PENDING is unbounded and flushes are synchronized across the fleet
Property: PENDING has a ceiling, and drain rate exceeds arrival rate.
Trace:
  1. `schedule.every().hour.at(":00")` — all ~40 instances flush at exactly the same second,
     as does every instance of the old and new version during a rolling deploy (T17).
  2. The ack endpoint sees 40 simultaneous serial-POST bursts, slows, and some flushes take
     longer than an hour.
  3. schedule does not overlap runs, so the next flush is simply skipped; PENDING grows.
     Nothing enforces a ceiling. With a slow partner (stated as expected), arrival exceeds
     drain and the list grows until OOM.
  Violated: I8, L4.
Fix:     Jitter the schedule per instance, or flush on a size/age trigger from a bounded,
         persistent outbox with backpressure. Alarm on outbox depth and age.
```

```
[MAJOR] I9 — CACHE is dead state, rebuilt non-atomically, and can be left partial
Property: CACHE agrees with the catalog, or is empty; no observer sees a partial rebuild.
Trace:
  1. rebuild_cache() calls CACHE.clear(), then repopulates over N network round trips —
     minutes of wall time at 4 retries/sku, during which the cache is empty or partial.
  2. If fetch_catalog raises on sku #500, CACHE is left holding 499 entries forever (until
     the next successful 00:00 run) — and the exception kills the scheduler.
  Violated: I9 — but only vacuously, which is the actual finding: fetch_catalog never reads
  CACHE. Nothing reads CACHE. It is state that is written, scheduled, and load-bearing on
  the scheduler's survival while providing zero value.
Impact:  A daily catalog stampede (40 instances × all SKUs at 00:00, each with up to 4
         retries) against an internal service, in exchange for nothing, with a
         scheduler-killing failure mode.
Fix:     Delete CACHE, rebuild_cache, and known_skus, or wire the cache into fetch_catalog
         and rebuild it by building a new dict and swapping the reference atomically
         (`global CACHE; CACHE = new`) with a TTL rather than a global daily flush.
```

```
[MINOR] enrich() has no aggregate deadline
Property: handle() completes within a bounded time.
Reasoning (no interleaving needed): fetch_catalog's worst case is 4 attempts ×
(1s connect + 3s read) + ~1.4s of sleep ≈ 17s per line, serially per line. A 50-line order
occupies a pool thread for ~14 minutes with only 8 slots. fetch_catalog also retries on 4xx
(raise_for_status raises HTTPError, a RequestException), so a permanently-missing SKU costs
the full retry budget and the sleeps before failing.
Fix: an overall deadline per order, concurrent line lookups, and no retry on 4xx.
```

```
[MINOR] Unrepresentable-in-practice state, fetch_catalog()
`return None` after the loop is unreachable (the loop either returns or raises at attempt 3).
It advertises a None return that callers might defensively handle, widening the contract for
no reason. Remove it, or make the contract explicit.
```

```
[NOTE] Shared Session vs. concurrency level
SESSION is used by 8 workers plus the main thread against 4 hosts. requests.Session is not
guaranteed thread-safe, and the default HTTPAdapter has pool_maxsize=10 with blocking=False,
so under load connections are discarded and rebuilt (silently, apart from a warning). Mount
an adapter sized to the worker count, or use a session per thread.
```

```
[NOTE] Wall-clock dependence
schedule compares against local wall-clock time. An NTP step backward stalls the hourly flush
for the skew; a DST transition duplicates or skips the 00:00 rebuild. Use a monotonic
interval, and make the jobs idempotent so a duplicate run is harmless.
```

---

```
Properties verified:
  - No lost appends to PENDING. list.append is atomic under the CPython GIL, and
    flush_pending only ever runs on the main thread. This holds ONLY because of two unwritten
    facts: (a) CPython's GIL, (b) schedule.run_pending being called from a single thread and
    never from schedule's threaded job runner. Both are exactly the kind of accident the next
    change breaks — the moment anyone wraps a job in run_threaded, two flushes interleave
    over the same list and the remove()-based accounting double-acks. Write this down or
    replace the list with a lock-protected/queue-based outbox.
  - No two flush_pending runs overlap. schedule does not start a job whose previous run is
    still executing; the consequence is not safety but a skipped hour (see the unbounded
    PENDING finding).
  - No deadlock from POOL.submit inside a pool worker. handle() submits record_analytics but
    never calls .result() on it, so there is no thread-pool self-join. This is one Future
    away from a classic pool deadlock; the reason it is safe deserves a comment.
  - fetch_catalog's retry loop terminates: the range(4) bound and the `attempt == 3` re-raise
    are exhaustive, and every path either returns, sleeps-and-continues, or raises. It is the
    only bounded retry in the file.
  - GET retries are semantically safe: fetch_catalog and known_skus retry idempotent reads
    only. submit_order does not have this excuse.

Unverified:
  - Whether the partner deduplicates on any field of the order payload. If it dedupes on
    order id server-side, several duplicate-submission traces are neutralized — but that
    would be an invariant held entirely by a third party, undocumented here, and it must be
    written down and contract-tested. Evidence needed: the partner's idempotency contract.
  - Whether upstream tolerates duplicate or malformed /ack payloads, which determines whether
    the PENDING type-confusion finding is data corruption or merely noise. Evidence: the ack
    endpoint's schema and dedupe behaviour.
  - Who calls intake(), with what concurrency, and whether it is at-least-once. Nothing in
    this file calls it. If it can be called from more than one thread, several appends-plus-
    submits interleave and the analysis widens. Evidence: the caller.
  - Actual arrival rate vs. drain rate. Whether PENDING growth is a slow leak or an hours-to-
    OOM problem needs production numbers.

Highest-leverage next steps:
1. Make is_authorized fail closed, and give every request in the file an explicit timeout.
   These are two small edits that close an authorization bypass and the pool-starvation stall.
2. Add a stable idempotency key to submit_order and bound its retry loop with backoff, jitter,
   and a deadline. This is the only defence against duplicate fulfilment that survives lost
   responses, redelivery, and 40 instances racing on the same order.
3. Split PENDING into a typed, persistent ack outbox written only on confirmed success, and
   stop mutating orders in place. This fixes the double-ack, the ack-before-submit, the
   concurrent-serialization crash, and the deploy-loses-everything trace together.
4. Make the scheduler loop uncrashable (per-job try/except), attach done-callbacks so no
   Future's exception is swallowed, and add the two metrics that would have made all of the
   above visible: seconds_since_last_successful_flush, and outbox depth.
5. Delete CACHE/rebuild_cache/known_skus, or wire them in with an atomic swap and a TTL.
6. Add a deterministic test harness — controlled scheduler and clock, fake partner/auth/
   catalog that can hang, 500, 429, accept-then-drop-the-response, and redeliver — and encode
   each trace above as a regression test. Every finding here is reachable in such a harness;
   none is reachable by running the worker once and watching it work.
```
