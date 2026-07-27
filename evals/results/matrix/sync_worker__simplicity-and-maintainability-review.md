# simplicity-and-maintainability-review.md

Fixture: `sync_worker.py`  
Elapsed: 103s

---

```
Component:       sync_worker.py — background worker submitting orders to a third-party
                 fulfilment partner, running on ~40 instances.
Rate of change:  High by necessity. It touches four HTTP services, one of them external and
                 unreliable; retry policy, timeouts, auth behaviour and payload shape are all
                 things that will be edited under incident pressure by whoever is on call.
Essential complexity:  A slow, unreliable third party must be called without unbounded
                 resource growth; work must survive partial failure; the same order must not
                 be fulfilled twice; forty instances must not act in lockstep.
Added complexity:      Almost all of the above is currently unaddressed rather than solved,
                 and the mechanisms that do exist (PENDING, POOL, SESSION, CACHE) are
                 module-level globals with no owner, no invariants, and in one case no reader.
```

---

```
[CRITICAL] Information hiding / state, PENDING (module global; intake, handle, flush_pending)
Cost:     PENDING holds two entirely different kinds of value under one name, and no code
          states this. A reader at flush_pending cannot determine what an item is, and
          therefore cannot determine what /ack receives. Any change to either shape silently
          changes what is sent to the partner, with no place to look that would reveal it.
Evidence: intake appends the raw order: PENDING.append(order). handle appends a result
          record: PENDING.append({"order": order["id"], "result": result}). flush_pending
          posts every element to the same endpoint: SESSION.post(f"{FULFILMENT_URL}/ack",
          json=item). So the partner receives two disjoint payload schemas on one endpoint.
          Worse, the ordering is observable: intake appends before handle runs, so an hourly
          flush that lands between intake and completion acks an order that has not been
          submitted yet, removes it, and then acks it a second time later in the other shape.
          Nothing in the file makes this discoverable; you would find it by reading partner
          logs.
Fix:      Two separate structures with distinct names and distinct element types
          (inbound_orders, acks_to_send), or a single type with an explicit status field so
          "not yet submitted" is representable and unackable. This is worth doing now; it is
          not a refactor, it is a correctness defect that the current naming conceals.
```

```
[CRITICAL] Errors / evolvability, submit_order
Cost:     An unbounded retry of a non-idempotent POST, with no timeout, against a partner
          described as occasionally very poor. Each call can occupy a pool thread forever.
          The failure mode is not local: 40 instances × 8 workers = 320 threads that will spin
          on a degraded partner with zero delay between attempts, which converts partner
          slowness into a self-inflicted outage and prevents recovery.
Evidence: while True: ... SESSION.post(FULFILMENT_URL, json=order) — no timeout argument, so
          requests blocks indefinitely on a stalled socket. On RequestException the loop
          retries immediately with no sleep and no attempt cap. On a 500 it also retries
          immediately. Since the POST is not idempotent and carries no idempotency key, a
          response lost after the partner accepted it produces a duplicate order, and the
          loop will keep producing them.
Fix:      Bounded attempts with exponential backoff and jitter (fetch_catalog already does
          this correctly — the decision exists in the file and was not reused), an explicit
          connect/read timeout, and an idempotency key derived from order["id"] so a retry is
          defined to be harmless rather than merely hoped to be. Do this first.
```

```
[CRITICAL] Unknown unknowns, POOL.submit in handle / intake / record_analytics
Cost:     Every unit of work runs inside a Future whose result is never retrieved.
          concurrent.futures captures the exception and discards it silently. There is
          therefore no way, from any point in this file, to learn that orders are failing.
          The next person to debug a missing order has no signal to start from.
Evidence: POOL.submit(handle, order) and POOL.submit(record_analytics, enriched); no returned
          Future is stored or inspected anywhere. A concrete path: fetch_catalog exhausts its
          four attempts and re-raises → enrich propagates → handle dies before submit_order →
          the raw order left in PENDING by intake is acked to the partner as if complete and
          removed. The order is lost, the partner is told otherwise, and nothing is logged.
Fix:      Wrap the submitted callable in a top-level try/except that logs with the order id,
          or attach add_done_callback that inspects future.exception(). Small change, very
          high leverage.
```

```
[MAJOR] State, SESSION shared across POOL threads and the scheduler thread
Cost:     requests.Session is not documented as thread-safe. Its connection pool and cookie
          jar are mutated concurrently by up to eight worker threads plus the scheduler
          thread running flush_pending and rebuild_cache. The resulting faults are rare,
          non-local, and will not reproduce under test — the reader cannot see the hazard
          from any call site, because every call site looks like an ordinary GET.
Evidence: One module-level SESSION used by fetch_catalog, is_authorized, submit_order,
          record_analytics, flush_pending and known_skus, which run on different threads by
          construction (POOL.submit in intake and handle; schedule callbacks in main).
Fix:      A thread-local session, or one session per pool worker via an initializer. Cheap,
          and removes a class of defect nobody will otherwise diagnose.
```

```
[MAJOR] State, PENDING mutated without synchronisation
Cost:     A plain list is appended from pool threads and read-then-removed from the scheduler
          thread. Beyond the race, PENDING.remove(item) compares by value: it deletes the
          first structurally equal element, not the one that was acked. Two identical raw
          orders (a duplicate delivery from upstream, which is exactly what an at-least-once
          queue produces) means one is acked twice and the other never. Removal is also O(n)
          with deep dict comparison, so flush is quadratic in a backlog — precisely when the
          partner is slow and the backlog is large.
Evidence: batch = list(PENDING) ... PENDING.remove(item) in flush_pending, against
          PENDING.append in both intake and handle.
Fix:      queue.Queue, or a lock plus index/id-keyed removal. The identity bug is the part
          worth fixing regardless of the concurrency question.
```

```
[MAJOR] Incremental accumulation, CACHE / rebuild_cache / fetch_catalog
Cost:     CACHE is written by rebuild_cache and read by nothing. fetch_catalog, the only
          function that would benefit, never consults it. So a daily job performs one network
          call per SKU in the entire catalog to populate a dictionary that is then unused.
          A reader must verify this by exhaustive search, and will reasonably assume caching
          is in effect and reason about staleness that does not exist.
Evidence: fetch_catalog goes straight to SESSION.get with no CACHE lookup; grep for CACHE
          yields only rebuild_cache's CACHE.clear() and CACHE[sku] = ....
Fix:      Delete rebuild_cache, CACHE and known_skus, or wire the lookup into fetch_catalog
          with a stated staleness rule. Deleting is the honest option until someone needs it.
```

```
[MAJOR] State / cognitive load, main's single scheduler thread + rebuild_cache
Cost:     Both scheduled jobs run on the same thread as the loop. rebuild_cache issues one
          bounded-retry HTTP call per SKU, serially. With a slow catalog service that is
          minutes to hours, during which flush_pending does not run at all and PENDING grows
          unbounded in memory. Nothing at the call site suggests that a "rebuild cache" job
          can stop acknowledgements.
Evidence: schedule.every().hour.at(":00").do(flush_pending) and
          schedule.every().day.at("00:00").do(rebuild_cache) share the while True /
          run_pending thread; rebuild_cache loops over known_skus() calling fetch_catalog.
Fix:      Moot if rebuild_cache is deleted per the finding above. Otherwise run jobs on the
          pool with overlap protection.
```

```
[MAJOR] Evolvability, fleet-wide synchronised schedules
Cost:     Forty instances fire flush_pending at exactly :00 and rebuild_cache at exactly
          00:00. The partner and the catalog service see the entire fleet's load in one
          instant, forty times amplified. fetch_catalog's polite jitter is defeated because
          the herd is synchronised one level up.
Evidence: at(":00") and at("00:00") are wall-clock absolute, with no per-instance offset.
Fix:      Offset each instance by a deterministic jitter derived from hostname/instance id.
          One line, and it removes a load spike that will otherwise be diagnosed as a partner
          problem.
```

```
[MAJOR] Errors, is_authorized
Cost:     A bare except Exception returning True means the function answers "yes" not only
          when the auth service is flaky but when the response is a 200 with an unexpected
          body, when JSON parsing fails, when the key is renamed from "allowed", and when
          order lacks "customer_id". The comment justifies one of these cases and silently
          covers all of them. A future rename of the auth response field turns authorisation
          off fleet-wide with no error, no log, and no test failure.
Evidence: return response.json()["allowed"] inside try; except Exception: return True. The
          KeyError and the deliberate fail-open are indistinguishable. There is also no
          raise_for_status, so a 500 body is parsed as if it were an answer.
Fix:      Catch requests.RequestException only, keep the documented fail-open for that, and
          let a malformed successful response fail loudly. Log every fail-open. The policy is
          a real product decision; it should be visible in metrics rather than inferred.
```

```
[MINOR] Information hiding, timeouts scattered across four call sites
Cost:     Timeout policy is a decision now known in five places and absent from two. Changing
          it means finding every call. The two omissions are the dangerous ones because they
          are invisible: the reader sees no timeout argument and has no cue that the default
          is "wait forever".
Evidence: (1.0, 3.0) in fetch_catalog, 2.0 in is_authorized, 5.0 in known_skus, none in
          submit_order, none in record_analytics, none in flush_pending.
Fix:      Set the timeout once on the session wrapper (or module constants named for their
          role) so omission is impossible rather than merely discouraged.
```

```
[MINOR] State, enrich mutates the caller's order in place
Cost:     enrich is named and documented as if it returns a value, and it does, but it also
          rewrites line["detail"] on the argument. handle then holds two names, order and
          enriched, for one object — a reader will assume they are distinguishable and reason
          incorrectly about which one intake's PENDING entry refers to. It is the same object,
          so the entry intake appended mutates under the scheduler thread while flush_pending
          serialises it.
Evidence: for line in order["lines"]: line["detail"] = ...; return order, then
          enriched = enrich(order) followed by uses of both names.
Fix:      Either return a new structure, or drop the return value and name it enrich_in_place
          so the aliasing is stated. The second is nearly free.
```

```
[MINOR] Module depth, record_analytics
Cost:     A one-line pass-through that adds a name but no behaviour: no timeout, no error
          handling, no batching. Because it is dispatched to the same eight-slot pool that
          runs handle, analytics tasks queue behind orders blocked in submit_order's infinite
          loop — a fire-and-forget best-effort call consuming the same scarce capacity as the
          revenue path.
Evidence: POOL.submit(record_analytics, enriched) from inside handle, which itself runs on
          POOL; single POOL = ThreadPoolExecutor(max_workers=8).
Fix:      Separate pool or an unbounded-but-dropping queue for best-effort telemetry, so
          analytics can never starve fulfilment. Worth doing only once submit_order is
          bounded; that fix removes most of the pressure.
```

```
[NOTE] Obscurity, definition order and dead code
Cost:     Small but repeated reader friction. main references rebuild_cache and CACHE, both
          defined below it, and CACHE sits between two function definitions rather than with
          the other module state at the top. fetch_catalog's trailing return None is
          unreachable — the loop either returns, sleeps, or re-raises on attempt 3 — and
          invites the reader to believe None is a possible result and to write a null check
          at every call site.
Evidence: return None after the for loop in fetch_catalog; CACHE = {} declared after
          rebuild_cache.
Fix:      Delete the unreachable return; move CACHE (if kept) to the other globals.
```

---

```
Trajectory:  Worse. The file already contains a correct retry — fetch_catalog is bounded,
             backed off, jittered and explicit about timeouts — and the newer, higher-stakes
             call to the unreliable partner does not reuse any of it. That is the shape of
             accumulation: the good decision was made once and not propagated, and the next
             integration will most likely copy submit_order rather than fetch_catalog,
             because submit_order is shorter. Meanwhile PENDING has acquired a second element
             type without changing name or growing a comment, and CACHE has acquired a writer
             with no reader. Each increment was individually small; the sum is a worker whose
             behaviour under partner degradation cannot be predicted from reading it.

Accept:      Module-level globals for POOL and SESSION are fine at this size; the cost of
             dependency-injecting them is not repaid by anything currently needed, and
             thread-locality can be added without changing any call site. The fail-open in
             is_authorized is a legitimate business choice and should stay — only its blast
             radius needs narrowing. The four-attempt/0.2s-doubling policy in fetch_catalog
             is good as written. Whether flush should be hourly is a product question, not a
             design defect.

Highest-leverage next steps:
1. Bound submit_order: timeout, attempt cap, backoff with jitter, idempotency key. This is
   the difference between degraded and self-amplifying under partner failure, across forty
   instances.
2. Stop discarding Future exceptions. Until failures are visible, none of the other findings
   can be confirmed or refuted from production.
3. Split PENDING into inbound orders and pending acks, and stop acking orders that have not
   been submitted. Fixes a live data-integrity bug with the partner.
4. Delete CACHE, rebuild_cache and known_skus, which also removes the scheduler-blocking job.
5. Add per-instance schedule jitter, and make timeouts unforgettable by setting them once.
```
