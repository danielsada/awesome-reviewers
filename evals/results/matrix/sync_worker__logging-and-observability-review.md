# logging-and-observability-review.md

Fixture: `sync_worker.py`  
Elapsed: 176s

---

```
Component:        sync_worker.py — background order-sync worker, ~40 instances, submitting
                  orders to a third-party fulfilment partner with variable and occasionally
                  very poor latency. Also calls internal auth, catalog, and analytics services.
Failure modes:    partner slow/hung/5xx/4xx; auth service unreachable; catalog 404 or flaky;
                  analytics down; order rejected; duplicate or lost acks; PENDING growth;
                  pool exhaustion; scheduler death; empty catalog cache; instance-local
                  divergence across 40 hosts.
Consumers:        nobody. There is no logger, no handler, no metric, no stdout event, no
                  exception surface. Every failure in this file terminates in a bare `pass`,
                  a `return True`, or an unread Future. The intended consumers — on-call
                  responder during a partner outage, finance/support reconciling unfulfilled
                  orders, security reviewing authorization decisions — currently have nothing.
Sensitive data in scope: customer_id, full order objects (line items, quantities, whatever
                  the upstream queue attaches), partner response bodies, the internal auth
                  verdict, and any Session credentials/headers on SESSION.
```

The headline finding is not a defect in the logging. It is that this file contains no
logging of any kind. Nothing in it can be observed, correlated, alerted on, or reconstructed.
Findings below are therefore stated as "what must exist", ordered by how badly its absence
bites.

---

```
[CRITICAL] Detectability — is_authorized, ~lines 37-44
Issue:    The authorization check fails open on every exception and records nothing. `except
          Exception: return True` covers connection refused, timeout, DNS failure, HTTP 500,
          a JSON body without an "allowed" key, and an auth service that has been returning
          garbage for a week. All become "authorized". There is no counter, no event, no
          level, no distinction between "the customer is allowed" and "we could not tell".
          The comment ("auth service is flaky, do not block fulfilment") documents that this
          is deliberate, which makes the missing record worse, not better: a known-unreliable
          control was made advisory and left unmonitored.
Scenario: Auth service is redeployed with a bad config and returns 503 for forty minutes.
          All 40 worker instances fulfil every order unchecked. Nothing changes in any
          dashboard — throughput actually improves, because the auth call now fails fast.
          The gap is discovered weeks later during a fraud review, and nobody can say which
          orders were affected because there is no record of which decisions were guessed.
Fix:      Split the three outcomes and record each: emit `authorization.denied` (WARN, with
          order_id, customer_id_hash, correlation_id) on a genuine deny; emit
          `authorization.unavailable` (ERROR, with the exception type, status code, and the
          fail-open decision explicitly stated as a field, e.g. `decision="fail_open"`) on
          any error. Increment a counter for each so the fail-open rate is alertable.
          Narrow `except Exception` to the request/parse exceptions actually expected, so an
          unexpected bug does not silently become "authorized". Attach a boolean
          `auth_verified` to the order so downstream systems know the check was skipped.
```

```
[CRITICAL] Detectability — handle via POOL.submit, ~lines 73, 83
Issue:    `POOL.submit(handle, order)` and `POOL.submit(record_analytics, enriched)` discard
          the returned Future. Any exception raised inside `handle` — the final `raise` from
          `fetch_catalog`, a KeyError on a malformed order, a JSON decode failure on the
          partner response — is captured in the Future and never re-raised, never printed,
          never seen. This is the single mechanism by which the entire file is silent.
Scenario: The upstream queue starts emitting orders with a renamed field. `enrich` raises
          KeyError on `order["lines"]` for every one of them. The worker consumes the batch,
          the queue drains normally, throughput metrics (if any existed) look fine, and 100%
          of orders are dropped on the floor. No log, no alert, no retry, no dead-letter.
          The responder sees a healthy worker and a customer complaint.
Fix:      Wrap the submitted callables in a top-level handler that logs `order.handle_failed`
          at ERROR with the exception type, message, stack trace, order_id, and
          correlation_id, and increments a failure counter — or attach
          `future.add_done_callback` that inspects `future.exception()`. Never submit a bare
          callable to an executor whose Future is dropped. Add a dead-letter path so failed
          orders are recoverable, not just observable.
```

```
[CRITICAL] Content / Integrity — PENDING, ~lines 12, 75, 81, 88-91
Issue:    PENDING is the only trace that an order was received or submitted, and it is a
          process-local, unsynchronised, mutable list that the application freely deletes
          from. It is not a log, but it is being used as one. It holds full order objects
          (intake) and partner result payloads (handle) — that is customer_id and complete
          order contents held in memory with no bound, no encryption, no retention policy,
          and no persistence. It is lost entirely on restart, crash, OOM, or deploy, and
          across 40 instances there is no way to know what was lost.
Scenario: An instance is OOM-killed mid-afternoon. Several hundred orders that were accepted
          and possibly submitted to the partner vanish with it. There is no record on disk or
          in any aggregator that those orders were ever seen by this worker, so reconciliation
          against the partner is the only recovery route — and nobody knows which instance
          held which orders, because instance identity is never recorded anywhere.
Fix:      Emit an immutable event at each state transition (`order.received`,
          `order.submitted`, `order.acked`) to the log stream with order_id, correlation_id,
          instance identity, and outcome — written before the in-memory structure is mutated,
          so the record survives the process. Keep the audit trail (who ordered what, when,
          with what partner reference) separate from the operational diagnostic stream, with
          its own retention. Log order references, not order bodies.
```

```
[CRITICAL] Critical-path behaviour — submit_order, ~lines 47-55
Issue:    `while True` with no attempt bound, no backoff, no timeout on the POST, and a bare
          `except requests.RequestException: pass`. Three separate defects compound: (a) with
          a third-party partner of "occasionally very poor" latency and no `timeout=`, a
          single hung connection wedges a pool thread forever; (b) with 8 workers and 40
          instances, a partner slowdown wedges all 320 threads and the worker stops doing
          anything at all, silently; (c) the retry loop is a hot spin — on immediate
          connection refusal it will hammer the partner thousands of times per second, from
          40 hosts, with no record of a single attempt.
Scenario: The partner has a bad hour. Every worker thread is parked in an untimed POST or
          spinning on connection errors. Intake keeps appending to PENDING, which grows
          unbounded. From outside, the process is alive, CPU may be pinned, and no error has
          ever been emitted. The responder's first signal is a memory alert on the host or
          the partner asking why they are receiving 400k requests a minute. They cannot
          determine when the partner started failing, because the first failure was never
          recorded.
Fix:      Add `timeout=(connect, read)` to this call — it is the only outbound call in the
          file without one. Bound the retries and apply exponential backoff with jitter. Log
          `partner.submit_retry` at WARN on the *first* failure and then rate-limited or
          sampled (not per attempt — see the volume finding), carrying attempt number, status
          code, elapsed ms, order_id, correlation_id. Log `partner.submit_exhausted` at ERROR
          on give-up. Record partner latency as a histogram metric and alert on the
          user-visible symptom (orders not reaching terminal state within N minutes), not on
          the retry count.
```

```
[MAJOR] Detectability — submit_order success criterion, ~line 52
Issue:    `if response.status_code < 500: return response.json()` treats every 4xx as
          success. A 400 (malformed order), 401/403 (expired partner credentials), 409
          (duplicate), and 429 (rate limited) are all returned as a normal result, stored in
          PENDING, and acked. Nothing distinguishes them. `.json()` on a 4xx error page will
          itself raise outside the try block, which then vanishes into the unread Future.
Scenario: The partner rotates API credentials. Every submission returns 401. The worker
          records 100% "success", acks everything, and no order is ever fulfilled. There is
          no signal until customers complain, and the responder looking at the worker sees a
          clean run.
Fix:      Branch explicitly on status class. Log `partner.rejected` at ERROR for 4xx with
          status, partner error code, order_id, correlation_id, and a truncated,
          redaction-safe excerpt of the body. Treat 401/403 as a distinct, immediately
          alertable condition — it is not per-order, it is systemic. Do not call `.json()`
          outside the exception handler.
```

```
[MAJOR] Detectability — fetch_catalog, ~lines 21-34
Issue:    Four attempts, three of them entirely silent. A catalog dependency that fails 75%
          of the time and succeeds on the fourth try is indistinguishable, from outside, from
          one that is perfectly healthy — except in latency, which is also unrecorded. When
          it does exhaust, the `raise` propagates into the unread Future and disappears. The
          unreachable `return None` at the end signals the author's own uncertainty about the
          control flow.
Scenario: A catalog node is failing intermittently. Enrichment latency triples, the pool
          saturates, throughput halves. The responder has no per-dependency latency or error
          data and no retry record, so the investigation starts by guessing which of four
          HTTP dependencies is at fault.
Fix:      Log the retry at DEBUG-with-sampling or, better, record it as a counter/histogram
          labelled by dependency and outcome so retry rate is trendable without log volume.
          Log `catalog.lookup_failed` at WARN on exhaustion with sku, attempts, elapsed,
          final status/exception, order_id, correlation_id. Alert on retry *rate*, not on
          individual retries. Remove the dead `return None`.
```

```
[MAJOR] Context and correlation — whole file
Issue:    There is no correlation identifier anywhere. `order["id"]` exists but is never
          propagated: it is not attached to the catalog lookups, the auth check, the partner
          submission, or the ack. Worse, the only concurrency boundaries in the file
          (`POOL.submit` in `intake` and `handle`) are exactly where context would be lost
          even if it existed. There is no trace context header on any outbound call, so the
          auth, catalog, and analytics services cannot correlate their side either. And there
          is no instance identity: across 40 workers, nothing records which one did anything.
Scenario: Support asks what happened to order 88213. The responder has no way to search for
          it. Even with logging bolted on naively, they would find a catalog error with a sku
          and no order, an auth timeout with a customer and no order, and a partner failure
          on a different host, with no way to establish they are the same order.
Fix:      Generate or adopt a correlation_id at `intake` per order, carry it in a contextvar
          so it survives into the pool tasks (contextvars must be explicitly copied into
          executor tasks — `POOL.submit` does not propagate them by default), attach it to
          every record, and send W3C `traceparent` on all four outbound calls. Bind
          service name, version, instance id, and region once at startup so every record
          carries them.
```

```
[MAJOR] Detectability — main and the scheduler, ~lines 94-100
Issue:    `schedule.run_pending()` lets an exception from a job propagate. If `flush_pending`
          or `rebuild_cache` raises — which both can, since neither has any error handling —
          the `while True` loop exits, `main` returns, and the process terminates. There is
          no startup log, no shutdown log, no job-start/job-complete record, and no handler
          around `run_pending`. Nothing records that the worker began, ran, or stopped.
Scenario: At 00:00, the catalog is briefly unavailable, `rebuild_cache` raises, and the
          scheduler loop dies. Depending on the supervisor, the process either exits and
          restarts in a loop or exits and stays down. No hourly flush runs again. PENDING
          stops being acked on every instance simultaneously, because they all run the same
          cron minute. The responder sees no error, only that acks stopped overnight.
Fix:      Log `worker.started` (INFO, with version, instance, config summary — no secrets)
          and `worker.stopping`. Wrap `run_pending()` so a job exception is logged at ERROR
          with the job name and does not kill the loop. Log job start/finish with duration
          and outcome. Add a heartbeat metric and alert on its absence — absence of a
          heartbeat is the one thing that catches "the process quietly stopped", which is
          this file's most likely end state.
```

```
[MAJOR] Detectability + correctness — flush_pending, ~lines 86-91
Issue:    Three unobserved failure modes in five lines. (a) The POST has no timeout and no
          try/except: one slow ack raises or hangs and the remaining items are never flushed,
          silently, until the next hour. (b) `PENDING.remove(item)` removes the first
          *equal* item, not the one iterated — with duplicate-shaped entries this removes the
          wrong record. (c) `list(PENDING)` and `remove` race against concurrent `append`
          from pool threads with no lock (`threading` is imported and unused), so entries can
          be acked twice or dropped. None of this is recorded. Additionally, PENDING mixes
          two entirely different shapes — raw orders from `intake` and `{"order":…, "result":…}`
          from `handle` — and both are POSTed to the same ack endpoint.
Scenario: A partner ack endpoint slows to 30s. The hourly flush hangs partway, the exception
          (or the following hour's overlapping run) leaves PENDING growing. Memory climbs on
          all 40 instances. There is no log line saying how many items were flushed, how many
          remain, or that a flush failed. The responder cannot tell whether an order was
          acked once, twice, or never.
Fix:      Log `flush.started` (count), `flush.finished` (succeeded, failed, remaining,
          duration) and `flush.item_failed` at WARN per failure, all with correlation ids.
          Export PENDING depth and oldest-item age as gauges and alert on both — queue depth
          and age are the user-visible symptoms here. Guard the list with the already-imported
          lock primitive, add a timeout and try/except to the POST, and stop conflating two
          record types in one list.
```

```
[MAJOR] Critical-path behaviour — unbounded volume, enrich / fetch_catalog / rebuild_cache
Issue:    Forward-looking but decisive: every natural place to add logging in this file is
          inside an unbounded loop. `enrich` iterates every line of every order;
          `fetch_catalog` runs up to 4 attempts per line; `rebuild_cache` iterates the entire
          SKU catalog; `flush_pending` iterates all of PENDING. A naive per-iteration log
          statement here, multiplied by 8 threads and 40 instances, will saturate the log
          pipeline precisely during a partner incident — when retry counts are highest and
          the record matters most.
Scenario: Logging is added during the postmortem of the next outage. The following outage
          produces 50x normal log volume, the collector sheds load, and the records needed to
          diagnose it are the ones dropped.
Fix:      Decide the shape before writing the statements: per-order summary records (one line
          per order with counts and outcomes), counters/histograms for per-item events, and
          rate-limited or sampled WARN for repeated failures. Bound every field that can
          carry a payload. Make the drop decision explicit and emit a record when sampling
          discards, so the responder knows the record is incomplete.
```

```
[MAJOR] Content — customer_id in the auth URL query string, ~line 40
Issue:    `f"{AUTH_URL}?customer={order['customer_id']}"` puts a customer identifier in a URL.
          URLs are the single most reliably logged field in any infrastructure: the auth
          service's access log, every proxy and load balancer in between, connection-level
          telemetry, and the requests library's own DEBUG output if it is ever enabled. This
          writes personal data into logs the author of this file does not own and cannot set
          retention on. The value is also unencoded — a customer_id containing `&` or `#`
          silently changes the query.
Scenario: A DPIA or subject-access request asks where customer identifiers are retained.
          The answer includes an access-log tier nobody knew was in scope, on infrastructure
          with a default retention nobody chose.
Fix:      Move the identifier to a POST body or a header that is excluded from access logging,
          or pass a per-request opaque reference rather than the durable customer id. URL-encode
          it regardless. This is the "log a reference, not the data" rule applied to the
          transport layer.
```

```
[MAJOR] Content — full order objects on the wire and in memory, ~lines 51, 66, 75, 90
Issue:    `enrich` mutates the caller's order in place and attaches full catalog detail to
          every line; the enriched object — now larger than what upstream sent — is POSTed to
          a third party. The result payload from the partner is stored verbatim in PENDING.
          There is no redaction layer anywhere, and no allowlist of fields that may leave the
          process. When logging is added, the obvious and wrong implementation is
          `log.info("submitting %s", order)`, which is exactly how these objects will reach
          the log store.
Scenario: Upstream adds a `payment_token` or `delivery_notes` field to the order schema. It
          is silently forwarded to the partner, stored in PENDING, and included in any
          whole-object log statement. No code in this file changes, so no review catches it.
Fix:      Build a structural redactor now, before the first log statement exists: an explicit
          allowlist projection (`order_id`, `line_count`, `sku_hash`, `status`) used for every
          record, and an explicit projection for what is sent to the partner. Never pass a raw
          order, response, or config object to a formatter. Redaction that depends on each
          author remembering will be forgotten on the first hurried fix.
```

```
[MINOR] Detectability — handle's silent unauthorized return, ~lines 70-71
Issue:    `if not is_authorized(order): return` — an order is discarded with no record, no
          counter, and no notification to upstream. The order simply ceases to exist. Note it
          is not even added to PENDING, so nothing anywhere shows it was received and dropped.
Scenario: An auth rule change starts denying a whole customer segment. Orders evaporate.
          Volume drops, and the drop is attributed to seasonality because there is nothing
          that says "denied".
Fix:      Emit `order.rejected_unauthorized` at WARN with order_id, correlation_id, and the
          reason returned by the auth service. This is an explicitly enumerated
          security-relevant event (authorization denial) and its absence is the textbook
          under-logging case.
```

```
[MINOR] Detectability — record_analytics, ~lines 65-66
Issue:    No timeout, no error handling, submitted to the pool with its Future dropped. It
          also occupies a worker thread from the same 8-slot pool that `handle` runs in, so
          a slow analytics endpoint starves order processing. Silent on every axis.
Scenario: Analytics is down for maintenance. Pool slots fill with hung analytics posts, order
          throughput degrades, and nothing indicates why.
Fix:      Add a timeout, catch and log at WARN (analytics loss is tolerable, but should be
          visible and counted), and use a separate pool or a fire-and-forget queue so
          best-effort telemetry cannot starve the revenue path.
```

```
[MINOR] Detectability — rebuild_cache degraded state, ~lines 103-107
Issue:    `CACHE.clear()` happens first, then the repopulation loop, whose `fetch_catalog`
          can raise. A failure mid-rebuild leaves the cache empty or partial with no record of
          which. There is no start/finish/duration log and no record of how many SKUs were
          loaded. Separately: `CACHE` is never read by `fetch_catalog` or anything else — the
          cache is dead code, which is itself only discoverable by reading the file, since no
          hit-rate metric exists to reveal it. `known_skus()` has no error handling and returns
          an unbounded list.
Scenario: The daily rebuild half-completes. Nobody notices, because nothing consumes the
          cache — but the same silence would hide a real cache outage. A degraded system that
          reports nothing looks healthy.
Fix:      Build into a new dict and swap atomically on success. Log `cache.rebuild_started`
          / `cache.rebuild_finished` (count, duration, failures) / `cache.rebuild_failed`
          (ERROR, with partial count). Export cache size and age as gauges and alert on a
          stale age. Either wire the cache in or delete it.
```

```
[MINOR] Structure — no logging configuration or output stream, whole file
Issue:    No logger, no handler, no formatter, no structured emitter, and nothing written to
          stdout. Consequently: no timestamps, no severity field, no service/instance fields,
          no stable event names, and no field-name vocabulary shared with the auth, catalog,
          and analytics services that this worker calls.
Scenario: Logging is added ad hoc by three different people during three incidents, producing
          three field vocabularies. Correlating a request across worker, auth, and catalog
          requires knowing all three.
Fix:      Configure a structured JSON logger writing to stdout at startup, per the
          twelve-factor treatment of logs as an event stream — no file handling or rotation
          in the application. Fix the vocabulary now: `order_id`, `customer_ref`,
          `correlation_id`/`trace_id`, `sku`, `dependency`, `outcome`, `duration_ms`,
          `attempt`, `http.status_code`, aligned to OpenTelemetry semantic conventions so it
          matches whatever the neighbouring services emit. UTC, ISO-8601, sub-second precision.
```

```
[NOTE] Sustained usefulness — untested detection, whole file
Issue:    Every failure path in this file is one that no test exercises: the auth exception
          branch, the retry exhaustion, the 5xx loop, the Future that swallows exceptions.
          When log statements are added there, they will be the least-exercised lines in the
          codebase, and the first time anyone sees them run will be during an incident — the
          usual outcome being a formatting error or a null reference thrown from inside the
          error handler.
Fix:      Test the failure paths with the logging assertions included: assert the record is
          emitted, has the expected event name and fields, and does not contain the sensitive
          keys. Then exercise the detection end to end — kill the auth service in staging and
          confirm an alert actually reaches a human. Detection that has never been fired is a
          belief, not a capability.
```

```
[NOTE] Sustained usefulness — vestigial code, ~lines 4, 34, 110
Issue:    `threading` imported and never used (while the code has a genuine unguarded shared
          list); unreachable `return None` in `fetch_catalog`; `CACHE` defined after its only
          writer and read by nothing. Small, but each one misleads a reader trying to
          reconstruct intent at two in the morning.
Fix:      Use the lock or drop the import; delete the dead return; wire up or delete CACHE.
```

---

```
Would go unnoticed:
  - The auth service being down, and every order being fulfilled without an authorization
    check, for as long as the outage lasts.
  - Every exception raised inside handle/enrich/fetch_catalog/record_analytics — 100% of
    orders could be dropped with no external symptom until customers complain.
  - The partner rejecting every submission with a 4xx (expired credentials, schema change);
    these are recorded as successes and acked.
  - All 320 threads across the fleet wedged in untimed POSTs to a slow partner; the process
    stays "up" and silent.
  - The scheduler loop dying on a job exception, ending all acks and cache rebuilds fleet-wide.
  - Duplicate or lost acks caused by the unsynchronised PENDING mutation.
  - Unbounded PENDING growth until the OOM killer, at which point the accepted orders it held
    are gone with no record they existed.
  - A catalog dependency failing 3 attempts out of every 4.

Cannot reconstruct:
  - What happened to any individual order. There is no searchable identifier for it anywhere.
  - Whether a given order was authorization-checked or fail-opened.
  - Whether an order reached the partner, what the partner said, and whether it was acked once,
    twice, or never.
  - Which of the 40 instances handled an order — instance identity is never recorded.
  - When a partner degradation began, how long it lasted, or its latency profile.
  - How many orders were lost in any given restart or crash.
  - Whether the catalog cache was populated, stale, or empty at any point in time.

Must not be kept:
  - customer_id in the auth URL query string, which lands in the access logs of every hop
    between this worker and the internal auth service, under a retention nobody chose.
  - Full order objects and full partner response payloads held unbounded in the PENDING list
    with no retention policy, no bound, and no protection.
  - (Forward-looking) whole-object logging of orders, responses, or the Session, which is the
    route by which a future payment_token or address field will reach the log store without
    any code in this file changing.

Highest-leverage next steps:
  1. Stop the silence at its source. Never drop an executor Future: wrap every submitted
     callable so exceptions are logged at ERROR with a stack trace and counted. This one change
     converts the majority of the findings above from invisible to visible.
  2. Fix the two fail-open paths and make them loud. Give is_authorized three distinct
     outcomes (allowed / denied / undetermined), log and count each, and mark orders that were
     fulfilled without verification. Bound submit_order's loop, add its missing timeout, and
     branch correctly on 4xx.
  3. Establish the record before enriching it: structured JSON to stdout, a correlation_id
     generated at intake and carried into pool tasks via contextvars and into outbound calls
     via traceparent, plus service/version/instance bound globally. Emit one summary record
     per order at each state transition — received, authorized, submitted, acked — written
     before PENDING is mutated so it survives the process.
  4. Alert on symptoms, not causes: orders not reaching a terminal state within N minutes,
     PENDING depth and oldest-item age, and absence of a worker heartbeat. Back these with
     metrics (partner latency histogram, per-dependency error rate, fail-open rate) so the
     alerting does not depend on counting log lines.
  5. Make redaction structural before the first log statement is written: an explicit
     allowlist projection for anything that is logged or sent outbound, and get customer_id
     out of the URL.
  6. Then exercise it. Break the auth service and the partner in staging and confirm that a
     record appears, reaches the aggregator, and fires an alert that tells the responder what
     to do.
```
