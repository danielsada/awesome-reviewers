# logging-and-observability-review.md

Fixture: `inventory.go`  
Elapsed: 180s

---

```
Component:        inventory.Store — in-process stock ledger and reservation registry, shared by
                  many concurrent request handlers, backed by a Database and a Publisher.
                  Plus Counters, the per-SKU reporting accumulator.
Failure modes:    oversell / negative stock (TOCTOU between Available and the decrement);
                  permanently leaked stock (decrement succeeds, SaveReservation fails, no
                  compensation); split-brain between DB, queue and the in-memory map;
                  total process deadlock (Restock takes resMu→stockMu, Sweep takes
                  stockMu→resMu); silent lost updates in Counters.Add; retry storm that
                  re-decrements stock on every attempt; duplicate orderID silently
                  overwriting a live reservation; hard-deleted reservation history.
Consumers:        nobody. There is not one log statement, metric, span, or counter emission in
                  this file. The only signal any operator can receive is an error value
                  returned to a caller that this file cannot see, and a return of `nil`/`0`
                  that is indistinguishable from success.
Sensitive data in scope: OrderID and SKU are caller-supplied, customer-linkable identifiers
                  (order → customer → purchase history). OrderID is untrusted input used as a
                  map key and destined for logs and the `reservations` topic payload. Nothing
                  here is a credential, so the liability is moderate — but the record does not
                  exist yet, and that is the whole problem.
```

The dominant finding is structural rather than per-line: **this file is a stateful, concurrent, money-affecting component with a zero-byte observability surface.** Every finding below is an instance of that. I have ranked by whether a real failure could go unnoticed, per the review's rule that silent failure outranks noisy failure.

---

```
[CRITICAL] Detectability, Store.Reserve — stock decremented, then abandoned on error
Issue:    The decrement (`s.stock[sku] = s.stock[sku] - qty`) is committed under stockMu, and
          then two fallible calls follow. If `db.SaveReservation` returns an error, the
          function returns that error with the stock already gone and no reservation recorded
          anywhere. The units are not restored, not tracked, and not reported. There is no
          log, no counter, no compensating write. The same applies to the `queue.Publish`
          failure, which is worse: the reservation is durable in the DB, absent from the
          in-memory map, unpublished downstream, and the stock is deducted.
Scenario: The reservations table hits a connection-pool timeout for ninety seconds during a
          sale. Four hundred Reserve calls each subtract from `s.stock` and return an error
          the handler maps to a 500. Inventory for those SKUs is now permanently understated
          in memory — Restock cannot recover it, because `s.reservations[orderID]` was never
          written, so Restock takes the `!ok` branch and returns nil. Sweep cannot recover it
          either, for the same reason. The responder sees a spike of 500s and a database
          alert. When the database recovers, the 500s stop and the incident is declared over.
          Nothing tells anyone that several hundred units are now unsellable. It surfaces two
          weeks later as a merchandising complaint that a SKU shows zero while the warehouse
          has stock, and there is no record from which to compute how much was lost, for which
          SKUs, or when.
Fix:      Restore the stock in a deferred compensation on every non-nil return path, and emit
          an ERROR-level structured event on each failure before returning:
          `inventory.reserve.failed` with fields `stage` ("persist"|"publish"), `order_id`,
          `sku`, `qty`, `stock_after`, `compensated` (bool), `error`. If compensation itself
          cannot run, that is a separate CRITICAL event `inventory.stock.leaked` carrying
          `sku` and `qty`, because it names units that no longer exist in the ledger. Emit a
          counter `inventory_stock_leaked_units_total{sku}` alongside it and alert on any
          nonzero value — this is a user-visible symptom (an item cannot be bought) with a
          direct operator action (manual reconciliation).
```

```
[CRITICAL] Detectability, Store.Reserve — check and decrement are not atomic; oversell is invisible
Issue:    `s.Available(sku)` acquires and releases stockMu, then the decrement acquires it
          again. Two concurrent Reserves for the last unit both observe sufficient stock and
          both decrement. The map value can go negative. Nothing in this file ever asserts
          `stock[sku] >= 0`, and `Available` will happily return a negative number to a caller
          that compares it with `< qty` and therefore treats it as "no stock" — the invariant
          violation is laundered into an ordinary ErrOutOfStock and disappears.
Scenario: A flash sale drives concurrent Reserve calls for the same SKU. Six oversells occur
          in a two-minute window. Every one of those requests returns 200 OK; every log line
          the handler emits says the reservation succeeded. Fulfilment discovers the shortfall
          days later. The responder is asked "when did we start overselling and how many
          orders are affected" and cannot answer: there is no record of the concurrent
          decrement, no record of stock crossing zero, and the current negative value has
          since been masked by a Restock. This is precisely the case in dimension 1 where a
          component believes nothing went wrong.
Fix:      Two changes, and both are needed. First, collapse the check and the decrement into a
          single stockMu critical section — this is the correctness fix. Second, and the part
          this review is about: add the invariant check that fires when the correctness fix is
          someday broken again. After the decrement, if the resulting value is negative, emit
          CRITICAL `inventory.invariant.violated` with `invariant="stock_non_negative"`,
          `sku`, `qty_requested`, `stock_after`, and increment
          `inventory_invariant_violations_total{invariant,sku}`. Alert on any occurrence.
          An invariant that is only enforced and never reported tells you nothing about how
          often it was nearly broken.
```

```
[CRITICAL] Detectability, Store.Restock and Store.Sweep — lock-order inversion, total stall, zero signal
Issue:    Restock acquires resMu then stockMu. Sweep acquires stockMu then resMu. The comments
          on both functions state the opposing orders plainly, so the hazard is documented and
          unmitigated. Concurrent execution deadlocks both goroutines permanently. Every
          subsequent Reserve, Available, Restock and Sweep blocks behind the held mutexes.
          The process does not crash, does not exit, and emits nothing. Go's runtime deadlock
          detector will not fire, because other goroutines (request handlers, health checks)
          remain runnable.
Scenario: The nightly sweep job overlaps with an order cancellation. Both goroutines block
          forever. The process keeps its listener open and keeps accepting connections. If the
          health endpoint does not touch Store — and nothing here suggests it does — the load
          balancer sees a healthy instance and keeps routing to it. Every inventory request to
          that instance hangs until the client times out. The responder sees elevated latency
          and client-side timeouts on one instance, with no error logs from the instance
          itself, because a deadlocked goroutine cannot report that it is deadlocked. Diagnosis
          requires someone to think of pulling a goroutine dump from the right pod. Mean time
          to detection here is measured in customer complaints.
Fix:      Fix the ordering (always stockMu then resMu, or hold one lock for both maps). For
          detection, which is what this review demands: replace the raw `Lock()` calls on the
          multi-lock paths with a bounded acquisition — attempt with a timeout (a `TryLock`
          loop or a channel-guarded semaphore) and, on expiry, emit CRITICAL
          `inventory.lock.acquire_timeout` with `function`, `lock`, `held_ms`, and the
          goroutine's correlation ID, then increment
          `inventory_lock_timeouts_total{function}`. Additionally, add Store to the readiness
          check so a stalled instance is removed from rotation. A failure mode that is only
          discovered when a customer reports it is the exact red flag in dimension 1.
```

```
[CRITICAL] Integrity and retention, Store.Restock — audit trail deletable by the application
Issue:    `db.DeleteReservation(orderID)` hard-deletes the reservation record, and Sweep
          removes reservations from memory with no persistence call whatsoever. The
          reservation lifecycle — who claimed what stock, when, and how it ended — is stored
          in the same mutable application store as operating state and is destroyed by ordinary
          application code paths. There is no append-only record of reservation creation,
          release, or expiry.
Scenario: A dispute or a fraud investigation asks whether order X ever held stock on SKU Y and
          when it was released. The row is gone. Sweep's release left no trace at all: it
          returns an integer count, and the individual reservations it reclaimed vanish
          without a single durable record. The responder can state the current stock level and
          nothing about how it got there. This is dimension 7's core failure — evidence that
          the application can delete is not evidence.
Fix:      Separate the operational state from the audit trail. Keep the mutable
          `reservations` row for operation, and additionally append immutable events to a
          write-once destination for every state transition: `reservation.created`,
          `reservation.released` (with `reason`: "restock" | "sweep"), each with `order_id`,
          `sku`, `qty`, `actor`, `occurred_at` in UTC, and the correlation ID. Ship them off
          host promptly. Set an explicit retention period for them derived from the dispute and
          regulatory window, not from disk capacity, and set a distinct, much shorter retention
          for the diagnostic stream. These are different records with different consumers.
```

```
[MAJOR] Detectability, Store.ReserveWithRetry — retries five times in silence, hiding the dependency
Issue:    The loop calls Reserve up to five times, discarding four errors, with no logging, no
          backoff, no jitter, and no distinction between retryable and non-retryable failures.
          `ErrOutOfStock` is retried five times although it can never succeed without an
          intervening Restock. The caller sees one error and cannot tell whether it failed once
          or five times, or why. This is the exact red flag in dimension 1: a retry loop that
          logs nothing until final exhaustion, hiding a dependency that fails most of the time.
Scenario: The database begins failing forty percent of writes. Reserve succeeds on the second
          or third attempt for most orders, so success rates look nearly normal and no alert
          fires. The degradation is completely invisible — there is no record that retries are
          occurring at all, let alone that they are now the common case. Latency creeps up.
          When the database finally fails hard, the responder has no history showing the
          degradation had been building for six hours, and treats a slow-burning failure as a
          sudden one.
          Compounding this: because Reserve decrements stock before the failing DB call and
          never compensates, five retries of a persistently failing SaveReservation deduct
          `qty` five times. The retry helper is a stock-destruction amplifier, and it is
          silent about that too.
Fix:      Emit WARN `inventory.reserve.retry` on each retried attempt with `order_id`, `sku`,
          `qty`, `attempt`, `max_attempts`, `error`, `will_retry`, and increment
          `inventory_reserve_attempts_total{outcome}`. Emit ERROR
          `inventory.reserve.retry_exhausted` on final failure with `attempts` and the last
          error. Alert on the retry *rate* as a trend, not on individual lines. Do not retry
          `ErrOutOfStock` — classify errors and log the classification, so the record shows
          why the loop stopped. Add backoff, and log the total elapsed wait so a responder can
          attribute request latency to retries.
```

```
[MAJOR] Detectability, Store.Restock — the not-found branch returns success
Issue:    `if !ok { return nil }` makes "there was no such reservation" indistinguishable from
          "stock was returned." No record is emitted. This branch is reached by every
          double-cancellation, every cancellation of an order whose Reserve failed after the
          decrement (see the first finding), every cancellation racing a Sweep that already
          reclaimed the reservation, and every cancellation with a mistyped or forged orderID.
          Those are four materially different situations, all reported identically as success.
Scenario: A retry in the order-cancellation service sends Restock twice. The second call
          returns nil. Later, an audit shows stock returned once for a doubly-cancelled order,
          which is correct, but an operator investigating a different discrepancy has no way
          to confirm the second call was a no-op rather than a second credit — the code left
          no trace of either outcome. Separately, a caller passing a wrong orderID gets a
          200 and believes stock was restored; it was not, and nobody finds out.
Fix:      Emit INFO `inventory.restock.completed` on the success path with `order_id`, `sku`,
          `qty`, `stock_after`, and WARN `inventory.restock.no_reservation` on the `!ok`
          branch with `order_id` and correlation ID. Counter
          `inventory_restock_total{outcome="restored"|"not_found"}`. A steady nonzero
          `not_found` rate is exactly the trend that would have exposed the leaked-stock bug
          in the first finding.
```

```
[MAJOR] Detectability, Store.Restock — in-memory state mutated before the durable delete
Issue:    Stock is credited and `delete(s.reservations, orderID)` executes, and only then is
          `s.db.DeleteReservation(orderID)` called, with its error returned raw and unlogged.
          When that call fails, memory and database have diverged permanently: the reservation
          is gone from the process, so nothing will ever retry the delete, and the row will
          outlive it. The stock has been credited and no compensation exists.
Scenario: A transient DB failure during cancellation. The caller receives an error and retries
          Restock; the retry hits the `!ok` branch and returns nil, so the caller believes it
          eventually succeeded. The orphaned row remains forever. On the next process restart,
          if reservations are rehydrated from the database, the orphan reappears as a live
          reservation and Sweep credits its stock a second time. The responder investigating
          the resulting overstatement finds no log tying the two events together — separated by
          days, with no shared identifier and no record of the original failed delete.
Fix:      Emit ERROR `inventory.restock.orphaned_record` with `order_id`, `sku`, `qty`, and
          `error` when the delete fails after in-memory state has already changed, and name the
          divergence explicitly in the message so the reader does not have to infer it. Add a
          reconciliation job that compares the durable reservation set against memory and
          emits `inventory.reconcile.mismatch` per discrepancy — dimension 1 calls for exactly
          this: detection of the case where a component believes nothing went wrong.
```

```
[MAJOR] Context and correlation, every exported method — no context, no correlation identifier
Issue:    Not one function in this file accepts a `context.Context` or any correlation
          identifier, and the `Database` and `Publisher` interfaces do not either. There is
          therefore no mechanism by which a trace or request ID could be attached to a record
          or propagated to the database and queue calls. When logging is added — and it must
          be — every record will be about nothing in particular. Correlation cannot be
          retrofitted at the call site alone, because the interfaces block propagation
          downstream.
Scenario: An oversell is discovered. The responder has an order ID and wants the full path:
          the HTTP request, the Reserve call, the DB write, the queue publish, and the
          downstream consumer's handling. Even with logging added, these appear in five systems
          under five unrelated identifiers with no join key. Reconstructing one order's history
          becomes a manual timestamp-matching exercise across services, which is infeasible
          under concurrency, since interleaved orders for the same SKU are indistinguishable.
Fix:      Add `ctx context.Context` as the first parameter to Reserve, ReserveWithRetry,
          Restock, Sweep, Available, and to both interface methods. Extract W3C Trace Context
          from ctx and attach `trace_id` and `span_id` to every record. Propagate the trace
          context into the published payload so the asynchronous consumer continues the same
          trace — correlation that stops at the queue boundary is the specific red flag in
          dimension 4. Attach service name, version, instance and environment automatically at
          logger construction, not per call site.
```

```
[MAJOR] Detectability, Store.Sweep — a bulk state change reported as a bare integer
Issue:    Sweep can reclaim an unbounded number of reservations, mutating stock for arbitrarily
          many SKUs and deleting arbitrarily many reservations, and reports only `swept int`.
          Which orders, which SKUs, how many units per SKU, and why each was judged stale are
          not recorded anywhere. The `stale` predicate is caller-supplied, so the *reason* for
          every one of these deletions lives outside this file and is never captured with the
          event. Nothing persists the sweep's effect on the database at all — the in-memory
          reservations are deleted with no corresponding `DeleteReservation`, so the durable
          store and memory diverge on every single sweep.
Scenario: A bug in the caller's `stale` closure — a timezone error in a cutoff comparison —
          causes a sweep to reclaim every live reservation. Ten thousand pending orders lose
          their stock claims in one pass. The function returns `10000` to a caller that may or
          may not log it. The responder investigating a wave of fulfilment failures cannot
          determine which orders were swept, when, or under what criterion, because the only
          artifact was an integer. The reservations are gone from memory and their DB rows are
          orphaned.
Fix:      Emit INFO `inventory.sweep.reservation_released` per reclaimed reservation with
          `order_id`, `sku`, `qty`, `reason`, `age_seconds`, capped by sampling or aggregation
          if the count is large; plus a single INFO `inventory.sweep.completed` with
          `swept_count`, `examined_count`, `units_returned`, `skus_affected`,
          `duration_ms`. Alert when `swept_count` exceeds a threshold or a proportion of
          `examined_count` — a mass sweep is a user-visible symptom. And write the durable
          release for each swept reservation.
```

```
[MAJOR] Logging as production code, Store.Sweep — caller-supplied callback invoked under two locks
Issue:    `stale(r)` is an arbitrary caller-provided function called while both stockMu and
          resMu are held. If that callback logs, and the logger writes synchronously to a
          remote collector or a full disk, both of the Store's locks are held for the duration
          of a network round trip or an I/O stall. If the callback touches the Store — calls
          `Available`, for instance, which takes stockMu — it deadlocks immediately. This is
          the reentrancy hazard in dimension 6: the logging path must not take a lock held by
          the code it reports on, and here the code invites exactly that.
Scenario: An engineer adds a debug log inside the `stale` predicate during an incident, to
          understand which reservations are being aged out. The logger is configured to ship
          synchronously because the local collector was bypassed during the same incident.
          Every sweep iteration now holds the entire inventory subsystem's locks across a
          network write. Throughput collapses. The change that was meant to explain the
          incident causes a worse one, and the log statement that would explain *that* cannot
          be emitted, because it is behind the same locks.
Fix:      Snapshot the reservation entries under lock, release both locks, evaluate `stale`
          outside them, then re-acquire to apply the deletions. Document on the exported
          signature that the predicate must not call back into Store and must not block.
          Independently, ensure the logging path is non-blocking with a bounded buffer and an
          explicit, *visible* drop policy — a dropped-records counter, so that silent dropping
          is a deliberate decision that is itself reported rather than an invisible one.
```

```
[MAJOR] Detectability, Counters.Add — the reporting numbers are silently wrong
Issue:    `Add` reads via `c.get(sku)` under the mutex, releases it, then re-acquires to write
          `current + qty`. Two concurrent Adds for the same SKU lose one increment. This is the
          component whose entire purpose is "accumulates per-SKU reservation totals for
          reporting" — the metrics substrate. It undercounts under exactly the load that makes
          the metric worth watching, and it never says so. Corrupted telemetry is worse than
          absent telemetry, because absent telemetry is noticed.
Scenario: A dashboard shows reservation volume per SKU, and an alert threshold is set on it.
          Under peak concurrency the counter loses ten to thirty percent of increments — the
          loss rate rises with contention, so the metric is depressed precisely at peak. A
          demand spike that should trip the threshold does not. Capacity planning uses these
          numbers for a year. Nobody ever suspects the counter, because a counter that returns
          a plausible number is trusted, and there is no self-check, no dropped-increment
          record, and no cross-validation against the reservation map.
Fix:      Perform the read-modify-write in one critical section (or use an atomic type). Then,
          because dimension 2 says metrics are the basis for alerting and trending: replace
          this hand-rolled accumulator with the standard metrics library already required for
          the counters named throughout this review, so that aggregation, labelling, and export
          are not reimplemented per component. Add a periodic consistency check comparing these
          totals against `TotalUnits` over the live reservation set and emit
          `inventory.counters.drift` when they disagree — a counter that is never validated is
          a belief, not a measurement.
```

```
[MAJOR] Detectability, Store.Reserve — duplicate orderID silently overwrites a live reservation
Issue:    `s.reservations[orderID] = r` is an unconditional map assignment. A second Reserve
          for an orderID that already holds a reservation replaces the first, with no check and
          no record. The first reservation's stock was already deducted and is now unreachable
          by both Restock and Sweep, since both are keyed by orderID. The units are lost
          permanently, silently, and with no trace of the collision. Note that
          ReserveWithRetry makes this reachable through ordinary operation: a retry after a
          Publish failure will decrement again and overwrite the map entry from the previous
          attempt.
Scenario: An at-least-once delivery upstream re-delivers an order-placed message. Reserve runs
          twice for the same order. Stock is deducted twice, one reservation is orphaned, and
          both calls return nil. Every log the caller writes says success. The shortfall
          appears in a stock count weeks later with no attributable cause.
Fix:      Reject or make idempotent the duplicate, and emit WARN
          `inventory.reserve.duplicate_order` with `order_id`, `sku`, `existing_qty`,
          `new_qty`, plus counter `inventory_reserve_duplicates_total`. A nonzero rate is
          actionable: it means an upstream producer is not deduplicating.
```

```
[MINOR] Content, Store.Reserve — whole-object publish, and untrusted input bound for the log
Issue:    Two forward-looking hazards, both cheap to close now and expensive later. First,
          `s.queue.Publish("reservations", r)` serialises the entire `*Reservation` to an
          external topic, and `Publisher.Publish` takes `any`. Today `Reservation` holds three
          benign fields; the moment someone adds a customer email, an address, or a payment
          reference to that struct, it is exported to a downstream topic and, by the same
          pattern, into any log statement that follows the same habit — with no log statement
          changing. Whole-object logging is the standard way sensitive fields escape, because
          the escape is caused by a change somewhere else entirely.
          Second, `orderID` and `sku` are caller-supplied strings, never validated, and are
          destined to become log fields in every fix above. An orderID containing newlines or
          JSON delimiters forges log entries or corrupts the parser (CWE-117).
Scenario: A field is added to Reservation for a downstream consumer's convenience. It appears
          in the queue payload and in every log record that serialises the struct. Six months
          of retained logs now contain personal data that no one intended to keep, in a store
          with broad read access, and no log statement was ever edited to make it happen.
Fix:      Publish and log an explicit projection with named fields, never the struct itself.
          Apply redaction structurally — a marshaller on Reservation, or a dedicated
          log-value type — so that a newly added sensitive field is excluded by default rather
          than by someone remembering. Validate `orderID` and `sku` against an expected charset
          at the entry point and reject non-conforming values; rely on a structured encoder
          rather than raw string interpolation so control characters cannot break out of a
          field. Set a retention period for the reservation diagnostic stream.
```

```
[MINOR] Structure and sustained usefulness, whole file — no conventions, no levels, no tests
Issue:    There is no logger, so there is no level convention, no field vocabulary, and no
          stable event identity to be consistent with. Every fix above will invent its own
          unless the vocabulary is fixed first. Separately: this file's error paths — the DB
          failure, the publish failure, the not-found branch, the lock timeout — are where all
          the proposed logging will live, and they are the paths least likely to be exercised
          by tests. Log statements on untested error paths have never been observed to run.
Fix:      Before adding the statements, fix the vocabulary: `order_id`, `sku`, `qty`,
          `stock_after`, `reason`, `outcome`, `trace_id` — one spelling each, used everywhere,
          and treated as a compatibility surface thereafter. Write down what each level means
          behaviourally: ERROR means a human must act, WARN means handled but worth trending,
          INFO is the business record of a stock movement, DEBUG is off in production. Then
          add tests that drive each error path with a failing Database and Publisher and assert
          on the emitted records — the event name and the presence of the correlation and
          identifying fields — so that detection is exercised rather than assumed. Include a
          test where the logging destination itself fails, asserting the request still
          completes.
```

---

```
Would go unnoticed:
  - Stock permanently leaked when SaveReservation or Publish fails after the decrement. No
    log, no metric, no compensation, and unreachable by Restock and Sweep afterwards.
  - Oversell from the non-atomic check-then-decrement. Negative stock is laundered into an
    ordinary ErrOutOfStock and disappears.
  - Total deadlock between Restock and Sweep. The process stays up, keeps accepting
    connections, and reports nothing; a deadlocked goroutine cannot log its own deadlock.
  - Lost increments in Counters.Add, so the reporting metric under-reports most at peak load
    and is trusted anyway.
  - A duplicate orderID orphaning a live reservation and deducting stock twice; both calls
    return nil.
  - A DB failure in Restock leaving an orphaned durable row that no retry will ever clean up,
    because the in-memory entry is already gone.
  - Elevated but succeeding retry rates in ReserveWithRetry — a dependency failing most of the
    time looks identical to one that is healthy.
  - A mass sweep caused by a faulty stale predicate; ten thousand reservations released and the
    only artifact is an integer return value.

Cannot reconstruct:
  - Which orders and SKUs were affected by any of the above, and when.
  - Whether a given unit of stock was returned by Restock, by Sweep, or never returned at all.
  - Why any particular reservation was judged stale — the predicate is external and its reason
    is never captured with the event.
  - The path of a single order across the handler, Store, the database, and the queue: no
    context, no trace, no correlation identifier, and interfaces that cannot carry one.
  - Whether a Restock that returned nil actually restored anything.
  - The history of any reservation after it ends, since the durable record is hard-deleted by
    Restock and simply abandoned by Sweep.
  - Which build, instance, or region produced any observation, since no origin identity is
    attached to anything.

Must not be kept:
  - Nothing today, because nothing is recorded — which is the finding, not a mitigation.
  - Prospectively: the whole-`Reservation` publish and the `Publisher.Publish(topic, any)`
    signature are an open channel for whatever fields that struct acquires later. Close it with
    an explicit projection before it carries something that must not leave.
  - Prospectively: `order_id` is customer-linkable and will appear in every record proposed
    here. It needs a stated retention period distinct from the audit trail's, set now.

Highest-leverage next steps:
1. Make Reserve atomic and self-compensating, and emit an ERROR event plus a leaked-units
   counter on every path where stock was deducted and the reservation did not durably land.
   This single change closes the largest silent-loss channel and gives the first alertable
   symptom in the component.
2. Fix the lock ordering to a single documented sequence (stockMu then resMu), and add bounded
   lock acquisition with a timeout event, plus a readiness check that touches Store — so a
   stalled instance both reports itself and leaves the load balancer rotation.
3. Thread context.Context through every method and both interfaces, and attach trace context,
   order_id, sku and service identity to every record. Do this before writing the statements,
   not after, because retrofitting correlation across the queue boundary is far harder later.
4. Add the invariant check for non-negative stock and a periodic reconciliation between the
   in-memory reservations, the durable reservation set, and the Counters totals, each emitting
   a distinct mismatch event. These detect the failures whose root causes have not been thought
   of yet.
5. Fix Counters.Add's read-modify-write and move the reporting totals onto the standard metrics
   library, so alerting is built on metrics and the logs remain the diagnostic record.
6. Fix the field vocabulary and level semantics, then instrument the failure paths and cover
   them with tests that drive a failing Database and Publisher and assert on the emitted
   records — including a test in which the logging destination itself fails.
```
