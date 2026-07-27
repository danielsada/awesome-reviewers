# comprehensive-testing-review.md

Fixture: `sync_worker.py`  
Elapsed: 160s

---

# Comprehensive Testing Review — `sync_worker.py`

There is no test suite, no seam through which one could be written, and no assertion anywhere in the file. Findings below are ordered by severity.

---

```
[CRITICAL] 3. Failure paths / 4. Invariants, sync_worker.py:is_authorized
Issue:  A bare `except Exception` returns True. Every failure mode — connection error,
        timeout, 500, HTML error page (ValueError from .json()), missing "allowed" key
        (KeyError), auth service returning {"allowed": false} but with a schema change —
        collapses into "authorized". The comment ("do not block fulfilment") documents the
        choice but not its consequence: the check is not a check.
Impact: When the auth service is down, all 40 instances fulfil every order unconditionally,
        including ones auth would have denied. Nothing distinguishes "allowed" from "could
        not ask". No test exists that would notice if the deny path stopped working — you
        could delete the request entirely and `return True` and no signal would change.
Fix:    Separate the outcomes: return a tri-state (ALLOWED / DENIED / UNAVAILABLE) and let
        the caller decide, defaulting to deny-and-queue rather than fulfil. Tests required:
        (a) service returns {"allowed": false} → order not submitted; (b) connect timeout →
        order not submitted, retried or dead-lettered; (c) 200 with body `<html>` → not
        treated as allowed; (d) 200 with {} → not treated as allowed. Test (d) currently
        passes as "authorized" and is the one that will happen during a partner API change.
```

```
[CRITICAL] 3. Failure paths, sync_worker.py:submit_order
Issue:  `while True` with no attempt cap, no sleep, no backoff, and — critically — no
        `timeout=` on the POST. `requests` has no default timeout, so a single stalled
        socket to a partner with "variable and occasionally very poor" latency blocks that
        thread forever. On a 5xx the loop spins with zero delay. The POST is not idempotent
        and carries no idempotency key, yet it is retried.
Impact: Three separate production failures, none detectable by any current test:
        (1) permanent thread loss — 8 pool workers, so 8 slow orders halt the instance and
        `handle` stops running with no error anywhere;
        (2) a hot retry loop hammering a partner that is already failing, from 40 instances
        simultaneously — the classic outage amplifier;
        (3) duplicate order submission whenever the partner processed the request but the
        response was lost (reset, timeout, 502 from an intermediary after the write landed).
        Duplicate fulfilment is silent: nothing in this file can detect it.
        Also: `response.json()` on a non-JSON 4xx body raises, and whether that is caught
        depends on the installed `requests` version (see the "test what you ship" finding).
Fix:    Bound the loop (max attempts + total deadline), add `timeout=(connect, read)`, add
        exponential backoff with jitter, send a caller-generated idempotency key derived
        from order["id"], and raise a typed error on exhaustion. Tests: inject a socket that
        never responds and assert the call returns within the deadline; inject 500,500,200
        and assert exactly three attempts with increasing sleeps against a fake clock;
        inject a connection reset after the request is written and assert the retry carries
        the same idempotency key; inject a 400 with body "Bad Request" and assert a typed
        error, not a ValueError escaping to a swallowed future.
```

```
[CRITICAL] 3. Failure paths / 2. Coverage depth, sync_worker.py:PENDING, intake, handle, flush_pending
Issue:  `PENDING` is a plain list holding two incompatible record shapes. `intake` appends
        raw orders; `handle` appends `{"order": id, "result": result}`. `flush_pending`
        POSTs everything in it to `/ack` without discriminating, and removes with
        `PENDING.remove(item)`, which deletes the *first value-equal* element, not the one
        just acked. It is mutated concurrently by up to 8 pool threads while the scheduler
        thread iterates a snapshot, with no lock. Nothing ever removes the raw order
        appended by `intake`, so every order is acked twice: once as a raw order (before it
        has been submitted) and once as a result.
Impact: Silent data corruption. Orders are acknowledged upstream before — or instead of —
        being submitted to the partner. With duplicate-valued dicts, `remove` drops the
        wrong entry and a genuine result is discarded unacked. The unsynchronised
        append/remove will also drop or double-count entries under load, which is precisely
        the condition under which it matters. All of this is invisible: no assertion, no
        reconciliation, no counter.
Fix:    Use one record type with an explicit state field, or two separate queues. Replace
        the list with `queue.Queue` or guard it with a lock, and remove by identity/key, not
        equality. State the invariant executably: assert every item reaching `/ack` has a
        non-null result and a state of SUBMITTED. Tests: (a) two orders with identical
        payloads → assert both are acked and neither is lost; (b) run `intake` and
        `flush_pending` concurrently under a stress loop and assert
        `len(acked) == len(submitted)` with no duplicates; (c) assert an order that has not
        yet been submitted is never posted to `/ack`.
```

```
[CRITICAL] 3. Failure paths, sync_worker.py:main, flush_pending, rebuild_cache
Issue:  `schedule.run_pending()` propagates exceptions from jobs by default. `flush_pending`
        does an untimed POST with no error handling; `rebuild_cache` calls `fetch_catalog`,
        which is documented to `raise` after four attempts, and `known_skus`, which handles
        nothing. Any one of these — a single 500 on `/ack`, one unavailable SKU at midnight
        — escapes into `main`'s `while True`, terminating the loop.
Impact: The worker process exits, or worse, stays alive with the scheduler dead: the
        `while True` is gone, so nothing runs again, but the process may not exit non-zero
        in a way the supervisor notices. `PENDING` is in-memory only and grows unbounded
        until the process is killed, at which point every unacked result is lost with no
        record. This is unrecoverable data loss triggered by an ordinary transient error.
Fix:    Wrap each scheduled job in a top-level handler that logs and continues; persist
        `PENDING` to durable storage (or re-derive it) so a restart does not lose it; add a
        SIGTERM handler that stops intake, drains in-flight work, flushes, and shuts down
        `POOL` — deploys across 40 instances are routine and currently drop data every time.
        Tests: (a) `/ack` returns 500 → assert the scheduler survives and retries next tick;
        (b) `fetch_catalog` raises inside `rebuild_cache` → assert the loop continues;
        (c) kill the process between submit and ack, restart, and assert the result is still
        acked exactly once — recovery must be tested at multiple interruption points, not
        assumed.
```

```
[CRITICAL] 6. Testing the tests / 3. Failure paths, sync_worker.py:handle, record_analytics, intake
Issue:  `POOL.submit(handle, order)` and `POOL.submit(record_analytics, enriched)` discard
        the returned Future. `concurrent.futures` stores the exception on the Future and
        never surfaces it if nobody calls `.result()`. There is no logging anywhere in the
        file.
Impact: Every failure inside `handle` — auth exception, enrich failure, a `ValueError` from
        `submit_order`'s `.json()` — vanishes completely. An order is dropped with no
        exception, no log line, no metric, no entry in `PENDING`. The system's failure mode
        is "orders silently stop being fulfilled", which is undetectable from inside the
        process and probably from outside it too.
Fix:    Attach a done-callback that calls `.result()` inside a try/except and logs with the
        order id, or collect futures and check them. Emit a counter for submitted vs.
        completed vs. failed. Test: make `enrich` raise for one order in a batch of three
        and assert the failure is recorded and the other two still complete — today that
        test would pass whether or not the error is handled, which is exactly the assertion
        that cannot fail.
```

```
[MAJOR] 1. Testability as a design objective, sync_worker.py (whole module)
Issue:  Every dependency is a module-level global bound at import: `SESSION`, `POOL`,
        `PENDING`, `CACHE`, four hard-coded URLs. `time.sleep` and `random.uniform` are
        called at the point of use. `main` owns the scheduler and an infinite loop. There is
        no parameter, interface, or constructor through which a test can substitute the
        transport, the clock, the randomness, or the executor.
Impact: The code cannot be tested without monkeypatching module globals, which is
        order-dependent and leaks between tests. Fault injection — the thing this module
        most needs, given it is entirely I/O against a flaky third party — is not possible
        at all: there is no injection point where a caller can make the network fail on the
        second call but not the first. The backoff in `fetch_catalog` cannot be verified
        without real wall-clock sleeps, so it will never be tested.
Fix:    Restructure into a class or a set of functions taking an injected client, clock,
        sleeper, and RNG (`Worker(session, clock, sleeper, rng, pool, store)`), with URLs as
        configuration. Then add a fake transport that can be scripted per-call: fail call 1
        with a timeout, call 2 with a 503, call 3 succeeds — and assert the resulting attempt
        count, elapsed logical time, and final state. Without this seam, none of the retry,
        backoff, or recovery findings above can be regression-tested.
```

```
[MAJOR] 3. Failure paths, sync_worker.py:record_analytics, flush_pending, submit_order
Issue:  Three of the five outbound calls have no `timeout=`. `record_analytics` also has no
        error handling whatsoever.
Impact: `record_analytics` runs on the shared 8-thread pool. An unresponsive analytics host
        parks pool threads indefinitely and starves `handle`; order fulfilment stops because
        of a failure in a non-critical telemetry call. An exception there is swallowed by the
        orphaned Future (previous finding), so the only symptom is that throughput goes to
        zero.
Fix:    Set an explicit connect/read timeout on every request in the module — make it a
        constant with a comment deriving the value. Isolate analytics onto its own bounded
        executor, or make it fire-and-forget with its own short timeout and a swallowed,
        *logged* error. Test: point analytics at a socket that accepts and never replies,
        and assert order throughput is unaffected.
```

```
[MAJOR] 2. Coverage depth / 8. Test what you ship, sync_worker.py:fetch_catalog
Issue:  `raise_for_status()` raises `HTTPError`, a `RequestException`, so the retry loop
        treats permanent 4xx identically to transient failures: a deleted SKU costs four
        requests and ~1.4s of sleep, every time, for every line of every order. `return None`
        after the loop is unreachable — the loop either returns or raises on attempt 3 — and
        is neither marked nor verified. Separately, whether `response.json()` on a malformed
        body is caught depends on the `requests` version: since 2.27 it raises
        `JSONDecodeError`, which subclasses `RequestException`; on older versions it raises a
        plain `ValueError` that escapes. No version pin is visible.
Impact: `rebuild_cache` iterates the full SKU list; a handful of 404s turns the midnight job
        into a long, retry-amplified hammering of the catalog service from 40 instances at
        once. And the module's behaviour on corrupt catalog responses differs between the
        environment it is tested in and the one it ships in — the caught-vs-escaping
        distinction is the difference between "returns None" and "kills the scheduler".
Fix:    Retry only on connection errors, timeouts, 429, and 5xx; fail fast on 4xx. Delete
        the unreachable `return None` or replace it with an assertion that fires if reached.
        Pin `requests` and add an explicit test for a 200 response whose body is not JSON,
        asserting the exact exception type crossing the function boundary. Boundary tests
        needed: success on attempt 1, 2, 3, and 4; failure on all four; 404 → one attempt.
```

```
[MAJOR] 5. Independence of verification / 7. Adversarial input, sync_worker.py (all response handling)
Issue:  Every response body from three external services is consumed as trusted, correctly
        shaped JSON: `response.json()["allowed"]`, `[item["sku"] for item in ...json()]`,
        `line["detail"] = fetch_catalog(...)`, `order["lines"]`, `order["customer_id"]`,
        `order["id"]`. There is no schema validation and no generative testing of any of it.
Impact: A partner or internal service that returns a JSON object where a list was expected,
        a null, a paginated envelope, or an error document produces a `TypeError`/`KeyError`
        deep inside a pool thread, where it is swallowed. Upstream order payloads are equally
        untrusted: an order missing "lines" kills `enrich` silently. These are the shapes
        that actually occur during a partner incident, and none are exercised.
Fix:    Validate at the boundary — a schema check or explicit key access with typed errors —
        and add property-based tests generating malformed/partial JSON bodies for each
        endpoint, asserting the worker degrades to a recorded failure rather than a silent
        drop. Keep every discovered case as a fast deterministic regression fixture. Also
        add a metamorphic check for `enrich`: enriching a batch and enriching each line
        individually must produce identical output.
```

```
[MAJOR] 3. Failure paths, sync_worker.py:enrich, handle
Issue:  `enrich` mutates the caller's dict in place and returns it. `handle` then hands that
        same object to `record_analytics` on another thread while continuing to serialize it
        in `submit_order` on this thread.
Impact: Two threads serialize a shared mutable dict concurrently. Behaviour depends on
        timing and is not reproducible; the analytics payload may capture a half-enriched
        order. Any future retry that re-enriches will double-apply. Nothing detects this.
Fix:    Make `enrich` return a new object and leave the input untouched. Test: assert the
        input dict is unchanged after `enrich`, and assert `enrich(enrich(x)) == enrich(x)`.
```

```
[MAJOR] 8. Test what you ship, sync_worker.py:main
Issue:  `schedule.every().hour.at(":00")` and `.day.at("00:00")` fire at the same wall-clock
        instant on all ~40 instances, with no per-instance jitter or sharding.
Impact: A synchronised burst of `/ack` traffic every hour and a full catalog rebuild from 40
        instances simultaneously at midnight, against services already described as having
        variable and occasionally very poor latency. This is a self-inflicted thundering
        herd, and it is untestable at the single-instance level — no test in a normal suite
        would ever reveal it.
Fix:    Add per-instance jitter to the schedule offset, or shard by instance id. Comment the
        derivation. At minimum, document the aggregate request rate at :00 so the next reader
        understands the constraint.
```

```
[MINOR] 2. Coverage depth, sync_worker.py:rebuild_cache, CACHE, fetch_catalog
Issue:  `CACHE` is written by `rebuild_cache` and read by nothing. `fetch_catalog` never
        consults it. `rebuild_cache` also clears first and repopulates over a long sequence
        of network calls; if it raises partway, the cache is left partially filled.
Impact: Either the cache is dead code doing a full catalog crawl nightly for no benefit, or
        a read path was lost in a refactor and every lookup is silently going to the network.
        Both are bad and the code does not say which is intended. No test asserts a cache hit
        avoids a request, so nobody would notice.
Fix:    Delete `CACHE` and `rebuild_cache`, or wire the read path and add the test that
        proves it: prime the cache, call `fetch_catalog`, assert zero HTTP calls. If kept,
        build into a new dict and swap atomically so a failure leaves the old cache intact.
```

```
[MINOR] 2. Coverage depth, sync_worker.py:intake, enrich, flush_pending
Issue:  No boundary cases are addressed anywhere: empty `orders` batch, an order with an
        empty `lines` list, an order whose `lines` key is absent, `flush_pending` on an empty
        `PENDING`, a batch larger than the pool.
Fix:    Add the five corresponding cases. The absent-`lines` case is the one that will fire
        first in production and currently disappears into an unread Future.
```

```
[MINOR] 4. Invariants, sync_worker.py:is_authorized
Issue:  `f"{AUTH_URL}?customer={order['customer_id']}"` interpolates an unvalidated field
        directly into a query string with no encoding.
Impact: A customer id containing `&` or `#` alters the request the auth service receives.
        Given this call already fails open, a crafted id that produces a malformed request is
        a path to unconditional authorization.
Fix:    Use `params={"customer": ...}`. Test with ids containing `&`, `=`, `#`, spaces, and
        non-ASCII, asserting the server receives the exact original value.
```

```
[NOTE] 9. Comments and documentation, sync_worker.py:fetch_catalog, is_authorized, submit_order
Issue:  `fetch_catalog`'s docstring claims "Bounded and retried politely" — it retries
        permanent failures and its politeness is undocumented. `submit_order` says "Send an
        order" and omits that it retries forever. `is_authorized` says it checks
        authorization; it returns True when it cannot. The magic values — 8 workers, 4
        attempts, 0.2s base, (1.0, 3.0), 2.0, 5.0 — have no derivation, no units in the
        names, and no explanation of what they were tuned against. The one comment that
        carries a "why" ("auth service is flaky") omits the trade-off it is making and the
        conditions under which it should be revisited.
Fix:    State each function's failure contract explicitly, name the constants with units, and
        record where the numbers came from. Docstrings that contradict the code are worse
        than none: a reader trusts "bounded" and does not check.
```

```
[NOTE] 1. Testability / structure, sync_worker.py:intake, module layout
Issue:  `intake` has no caller in this file — nothing connects the upstream queue to the
        worker. `CACHE` is defined below the function that uses it and `rebuild_cache` is
        referenced in `main` before its definition; both work at runtime but obscure the
        module's actual entry points and initialisation order.
Fix:    Wire or remove `intake`; group globals and configuration at the top. A reader cannot
        currently determine from this file how an order enters the system.
```

**Well handled:** nothing in the module rises to this. `fetch_catalog` is the only function that bounds its retries and applies jitter, and the only one with a connect/read timeout split — that instinct is right, and is the pattern the other four call sites should copy.

---

```
Verdict: This code cannot be trusted, and in its present shape it cannot be made trustworthy
by adding tests — it must first be restructured so tests can reach it. Every dependency is a
module-level global, so there is no seam at which a harness can make the network fail on
purpose; for a module that is essentially nothing but I/O against a third party with
acknowledged latency problems, that is a disqualifying design property, not an inconvenience.
On top of that sit several defects that cause silent, unrecoverable loss: an authorization
check that returns True on any error, an unbounded untimed retry of a non-idempotent POST
that both duplicates orders and permanently consumes pool threads, a shared list that mixes
two record types and acknowledges orders upstream before they have been submitted, and a
scheduler loop that a single 500 will terminate while every unacked result lives only in
process memory. Because all worker exceptions are discarded into unread Futures and there is
no logging, the system's characteristic failure is to stop working quietly. Multiplied across
forty instances that all fire their scheduled jobs on the same second, the failure modes
amplify each other. No test exists; if one did, and the core logic were broken, it would not
fail.

Highest-leverage next steps:
1. Put a timeout, an attempt bound, backoff, and an idempotency key on submit_order, and
   introduce an injectable session/clock/sleeper so that a scripted fake transport can prove
   it — this single change removes the duplicate-order risk, the thread-exhaustion risk, and
   the retry-storm risk, and creates the seam every other test needs.
2. Make failures visible: retrieve every Future's result, log with the order id, and add
   submitted/completed/failed counters. Until this exists, no other fix can be confirmed to
   work in production.
3. Fix the PENDING lifecycle — one record type, a real queue or a lock, removal by key,
   durable storage, and a SIGTERM drain — then write the crash-recovery test that kills the
   process between submit and ack at several points and asserts exactly-once acknowledgement.
4. Replace the fail-open in is_authorized with an explicit tri-state and test the deny path,
   the unavailable path, and the malformed-response path separately.
5. Wrap every scheduled job so an exception cannot kill main's loop, and add the test that
   asserts the scheduler survives a 500 on /ack and a raising fetch_catalog at midnight.
```
