# correctness-properties-review.md

Fixture: `inventory.go`  
Elapsed: 192s

---

# Correctness Properties Review — `inventory.go`

```
State variables:
  s.stock[sku]         : int (intended ≥0), units on hand not claimed. Written by Reserve,
                         Restock, Sweep. Read by Available. Guarded by stockMu.
  s.reservations[oid]  : *Reservation, outstanding claims. Written by Reserve, Restock,
                         Sweep. Guarded by resMu.
  *Reservation          : {OrderID, SKU, Qty}. Pointer is aliased into the map, into db, and
                         into the queue payload. No ownership rule stated.
  db rows              : persistent set of reservations. Written by SaveReservation /
                         DeleteReservation. Never read anywhere in this file.
  queue "reservations" : broker-side log of published claims. Append-only, no retraction.
  c.totals[sku]        : int accumulator. Guarded by c.mu.
  Implicit state       : whether stockMu/resMu are held and in what order; retry index i in
                         ReserveWithRetry; whether a db call is in flight; whether the caller
                         has already timed out; whether the process is a fresh restart with an
                         empty (nil-or-new) map while db rows survive.
  Environmental        : process lifetime (maps are in-memory only, no recovery path shown),
                         caller-supplied `stale` closure (arbitrary code run under two locks).

Type invariants (what is even legal):
  qty > 0 — never checked; Reserve(orderID, sku, -5) is representable and passes the guard.
  Reservation.OrderID == the map key — never enforced.
  stock[sku] >= 0 — representable as negative; the code has no way to say it cannot be.

Invariants:
  I1. Conservation, per SKU: stock[sku] + Σ{r.Qty | r ∈ reservations, r.SKU == sku} is
      unchanged by Reserve, Restock and Sweep (units move between the two buckets, never
      appear or vanish).
      Established: nowhere. Broken: Reserve between deduct and map insert; Restock between
      stock increment and map delete. Restored: only on the all-success path.
  I2. stock[sku] >= 0 at every instant. No unit is promised to two orders.
  I3. Uniqueness: at most one live reservation per orderID, and one deduction per reservation.
  I4. Agreement: the in-memory reservation set equals the db reservation set.
  I5. Referential accounting: every unit deducted from stock is recoverable — it is named by
      some reservation reachable by Restock or Sweep.
  I6. Causality/agreement with the broker: every published "reservations" message corresponds
      to a claim that is still held, or is followed by a retraction.
  I7. Counters: totals[sku] == Σ of all qty passed to Add(sku, ·).
  I8. Boundedness: the db reservation set does not grow without bound.

Liveness:
  L1. Every Reserve/Restock/Sweep call terminates.
  L2. The store never reaches a state where no operation can proceed (deadlock freedom).
  L3. Every deducted unit is eventually returned to stock or consumed by a fulfilled order.
  L4. Every db reservation row is eventually deleted.
  L5. ReserveWithRetry terminates and makes progress or fails visibly.

Transitions (code):
  T1. Available(sku)             enabled always; reads stock under stockMu.
  T2. Reserve.check              enabled always; reads stock, releases lock, decides.
  T3. Reserve.deduct             enabled always (no re-check); stock -= qty.
  T4. Reserve.SaveReservation    may fail; on failure returns with T3 already applied.
  T5. Reserve.Publish            may fail; on failure returns with T3+T4 already applied.
  T6. Reserve.insert             reservations[orderID] = r, overwriting any existing entry.
  T7. ReserveWithRetry.loop      re-invokes T2..T6 up to 5× for the same orderID, no backoff,
                                 no error classification, no compensation between attempts.
  T8. Restock                    resMu → stockMu; stock += qty; delete; then db delete (may fail).
  T9. Sweep                      stockMu → resMu; runs caller code `stale` under both locks;
                                 stock += qty; delete; no db delete, no publish.
  T10. Counters.Add              get() under mu, release, re-acquire, write current+qty.

Transitions (environment — supplied whether or not they were written):
  E1. Two handlers run Reserve for the same SKU concurrently.
  E2. Two handlers run Reserve for the same orderID (client retry after timeout).
  E3. Restock and Sweep run concurrently.
  E4. The process crashes between T3 and T6, or between T8's delete and its db delete.
  E5. db call succeeds but the response is lost; caller sees an error and retries.
  E6. The queue consumer acts on a published reservation that was later swept.
  E7. `stale` re-enters the Store, blocks on I/O, or panics.
  E8. Restart: maps are empty, db rows are not.
```

---

```
[CRITICAL] L2 deadlock freedom, Restock (resMu→stockMu) vs Sweep (stockMu→resMu)
Property: The store never reaches a state in which every operation is blocked forever.
Trace:
  Initial: stock{A:5}, reservations{o1:{A,2}}. Goroutines G1, G2.
  1. G1 enters Restock("o1"), acquires resMu.                    held: {G1:resMu}
  2. G2 enters Sweep(f), acquires stockMu.                       held: {G1:resMu, G2:stockMu}
  3. G1 executes s.stockMu.Lock() — blocks, stockMu held by G2.
  4. G2 executes s.resMu.Lock()   — blocks, resMu held by G1.
  Violated: L2. Neither goroutine can proceed. Every subsequent Available, Reserve, Restock
  and Sweep blocks on one of the two mutexes; the entire Store is permanently dead.
Impact: Total, unrecoverable stall of all inventory operations in the process, reachable with
        two goroutines and zero failures — the comments on Restock and Sweep document the
        inverted order without noticing it is an inversion. Detected only as hung requests;
        Go's runtime deadlock detector will NOT fire because other goroutines are runnable.
Fix:    Impose one global order (stockMu before resMu, or collapse to a single mutex covering
        both maps — they are mutated together and there is no demonstrated contention benefit).
        Simplest correct change: delete resMu, guard both maps with one mutex. If two locks are
        kept, encode the order in the type (a lockedStore handle acquired only via a helper
        that takes them in order) rather than in a comment. Regression test: a stress test
        running Restock and Sweep concurrently under `-race` with a watchdog timeout.
```

```
[CRITICAL] I2 non-negativity / I3 one-unit-one-order, Store.Reserve (check-then-act)
Property: stock[sku] >= 0 always, and a unit reserved by one order is not reserved by another.
Trace:
  Initial: stock{A:1}.
  1. G1 calls s.Available("A") → 1; takes stockMu, returns, releases stockMu. 1 >= 1 passes.
  2. G2 calls s.Available("A") → 1; releases stockMu. 1 >= 1 passes.
  3. G1 takes stockMu, stock{A:0}, releases.
  4. G2 takes stockMu, stock{A:-1}, releases.
  Violated: I2 (stock is -1) and I3 (one physical unit is claimed by orders o1 and o2).
Impact: Oversell. Two customers are told their order is reserved; only one unit exists. The
        negative value also poisons the SKU: every later Reserve compares against a negative
        number, so the SKU under-reports availability forever even after restocking. Nothing
        asserts, logs or alarms; the wrong answer is served silently.
Fix:    Make the check and the deduct one atomic region under stockMu:
          s.stockMu.Lock(); if s.stock[sku] < qty { unlock; return ErrOutOfStock };
          s.stock[sku] -= qty; s.stockMu.Unlock()
        Available() must not be used as a precondition by anyone — its result is stale the
        instant it returns. Add `if s.stock[sku] < 0 { panic/alert }` as a cheap checked
        backstop, and a property test asserting stock >= 0 after N concurrent Reserves.
```

```
[CRITICAL] I1 conservation / I5 recoverability, Store.Reserve error paths + ReserveWithRetry
Property: Units removed from stock are always named by a reservation that Restock or Sweep can
          find; no unit is destroyed.
Trace:
  Initial: stock{A:10}, reservations{}, db transiently failing then recovering.
  1. ReserveWithRetry("o1","A",3) attempt 1: check passes; stock{A:7};
     SaveReservation fails → return err. No compensation. reservations still {}.
  2. attempt 2: stock{A:4}; SaveReservation fails → return err.
  3. attempt 3: stock{A:1}; fails.
  4. attempt 4: check 1 >= 3 is false → ErrOutOfStock (the leak now masquerades as scarcity).
  5. attempt 5: same. Returns ErrOutOfStock to the caller.
  Violated: I1 and I5. 9 units have left stock and are named by nothing. The order failed, yet
  the inventory is permanently 9 lower. Variant: if attempt 5 succeeds, 15 units are deducted
  for a 3-unit order and Restock("o1") returns only 3, losing 12 permanently.
Impact: Silent, permanent inventory destruction proportional to transient db/queue error rate,
        amplified 5× by the retry loop. The units are unreachable: Restock finds no map entry,
        Sweep iterates a map that never received them. No reconciliation job exists. This is
        the highest-ranked finding by the rare-silent-permanent rule.
Fix:    (a) Every early return after the deduct must compensate — defer a rollback that is
        cancelled on success, or restructure so stock is deducted only after the durable write
        (reserve-then-commit, or a single transaction owning both). (b) ReserveWithRetry must
        not re-run a partially-applied operation: pass an idempotency key (orderID) and make
        the whole Reserve idempotent, or retry only classified-retryable errors after the state
        is known clean. Also add backoff and a deadline. Test: fault-injecting Database that
        fails k of n calls, asserting stock + Σreservation.Qty is constant across the run.
```

```
[CRITICAL] I3 uniqueness per order, Store.Reserve map insert (T6) with E2/T7
Property: At most one live reservation and at most one stock deduction exist per orderID.
Trace:
  Initial: stock{A:10}, reservations{}.
  1. Client calls Reserve("o1","A",3); it succeeds fully but the HTTP response is lost.
     stock{A:7}, reservations{o1:{A,3}}, db has one row.
  2. Client retries: Reserve("o1","A",3) runs again. stock{A:4}; SaveReservation called again;
     reservations["o1"] is overwritten with the second *Reservation.
  3. Later Restock("o1"): stock{A:7}, one map delete, one db delete.
  Violated: I3 and I1. Six units were deducted, three returned. Three units destroyed, and the
  first reservation object is unreachable garbage. The same trace occurs entirely in-process
  when Publish fails on attempt 1 and succeeds on attempt 2 inside ReserveWithRetry.
Impact: Every duplicate request — retry, at-least-once queue delivery, double-click — silently
        burns stock. Undetected: the map size looks right.
Fix:    Make the reservation the unit of exclusion, not the stock write. Check-and-insert into
        reservations under resMu *before* deducting, rejecting an existing orderID (or return
        the existing reservation unchanged, making Reserve idempotent). Back it with a unique
        index on order_id in the database so the invariant survives a second process. Test: call
        Reserve twice with the same orderID and assert stock decreased exactly once.
```

```
[MAJOR] I4 agreement (memory vs db) / L4, Store.Reserve T4→T6 gap and Store.Restock T8
Property: The in-memory reservation set equals the durable reservation set, and every db row is
          eventually deleted.
Trace A (Reserve):
  Initial: stock{A:10}, reservations{}, db{}.
  1. Reserve("o1","A",2): stock{A:8}.
  2. SaveReservation succeeds → db{o1}.
  3. Publish fails → return err. reservations{} — the map insert never runs.
  4. Caller cleans up: Restock("o1") → map lookup misses → returns nil immediately.
  Violated: I4 (db has o1, memory does not), I5 (2 units deducted, unrecoverable), L4 (the row
  is never deleted; Restock reports success while doing nothing).
Trace B (Restock):
  1. Restock("o1"): stock incremented, map entry deleted.
  2. db.DeleteReservation fails → error returned to caller.
  3. Caller retries Restock("o1") → miss → returns nil, and stock is NOT double-incremented
     (good), but the db row is now orphaned forever and the retry reports success.
  Violated: I4, L4. Also note the retry silently swallows the real failure.
Trace C (crash, E4): process dies between step 2 and step 3 of Trace A, or between the map
  delete and the db delete in Restock. On restart the maps are empty (nothing in this file
  loads reservations from the db), so every surviving db row is orphaned and every in-flight
  reservation's stock deduction is lost along with the map.
Impact: Durable state and memory diverge permanently and in both directions. Because nothing
        ever reads from the Database, the divergence is invisible in-process and only surfaces
        as inventory drift in reports. Restock returning nil on a miss actively hides it.
Fix:    Order the writes so the durable one is the commit point and memory is derived from it;
        make DeleteReservation idempotent and always attempt it even on a map miss (so retries
        converge); return a distinguishable ErrNoReservation rather than nil so callers cannot
        mistake "nothing to do" for "done". Add a recovery path that loads reservations from db
        at startup, and a periodic reconciliation job comparing the two sets that emits a metric.
```

```
[MAJOR] I8 boundedness / I6 broker agreement, Store.Sweep
Property: The db reservation set is bounded, and a claim that has been released is retracted
          from every place it was published.
Trace:
  Initial: reservations{o1:{A,2}}, db{o1}, queue has one "reservations" message for o1.
  1. Sweep(alwaysStale): stock{A:+2}, map entry deleted, swept=1.
  2. No db.DeleteReservation is called. No compensating publish is emitted.
  3. Any later Restock("o1") → map miss → returns nil → db row still never deleted.
  Violated: I8 (db rows accumulate for the lifetime of the system — one per swept reservation,
  forever) and I6 (a downstream consumer of the "reservations" topic still believes o1 holds
  2 units of A, and nothing tells it otherwise).
Impact: Unbounded persistent growth, plus a durable disagreement between the store and every
        consumer of the topic. Sweep's doc comment ("returns stock for any the caller marks
        stale") describes half of what releasing a reservation means.
Fix:    Sweep must perform the same release protocol as Restock — db delete plus a retraction
        publish — for each swept id, and must report per-id failures rather than a bare count.
        Since db/publish calls must not run under the locks, collect the victims under the lock,
        release, then perform the I/O and re-check. Test: sweep, then assert db and topic state.
```

```
[MAJOR] L1/L2 termination, Store.Sweep calls `stale` while holding both locks
Property: No caller-supplied code runs inside a critical section that spans the whole store.
Trace:
  Initial: reservations{o1,...}, Sweep(stale) holding stockMu and resMu.
  1. `stale(r)` calls s.Available(r.SKU) — sync.Mutex is not reentrant → self-deadlock,
     permanent, single goroutine. (Go's detector will not fire if other goroutines exist.)
  Variant: `stale` makes a network call to an "is this order still open?" service which hangs
  for 30s per reservation. Both locks are held for 30s × N; every Reserve, Restock and
  Available in the process blocks behind it.
  Variant: `stale` panics — both deferred unlocks run, so the locks are released, but the map
  is left half-swept with no record of which ids were processed.
  Violated: L1 (Sweep may never return) and L2.
Impact: An entirely reasonable-looking predicate written by a future caller stalls or kills the
        whole store. The signature invites exactly this.
Fix:    Snapshot the reservations under resMu into a slice, release the locks, evaluate `stale`
        outside any lock, then re-acquire and re-validate each victim before releasing its
        stock (the reservation may have been restocked meanwhile — so compare identity, not just
        the key). Document that `stale` must be pure and non-blocking, but rely on the
        structural change, not the documentation.
```

```
[MAJOR] I7 accumulation, Counters.Add (read-modify-write)
Property: totals[sku] equals the sum of all quantities ever passed to Add for that sku.
Trace:
  Initial: totals{A:10}.
  1. G1 c.get("A") → 10; releases c.mu.
  2. G2 c.get("A") → 10; releases c.mu.
  3. G1 takes c.mu, totals{A:10+5=15}, releases.
  4. G2 takes c.mu, totals{A:10+7=17}, releases.
  Violated: I7. Expected 22, actual 17. G1's increment is lost.
Impact: Silently under-counted reporting totals; the error is unbounded under contention and
        will never be noticed because there is nothing to compare against. `-race` will NOT
        flag this — every access is properly locked; the bug is that the critical section is
        the wrong size.
Fix:    One critical section: `c.mu.Lock(); c.totals[sku] += qty; c.mu.Unlock()`. Delete get()
        or make it a lock-free-of-callers internal used only where the whole operation is
        already under the lock. Test: N goroutines × M Adds, assert total == N*M*qty.
```

```
[MINOR] Type invariant qty > 0, Store.Reserve
Property: A reservation quantity is a positive number of units.
Trace:
  1. Reserve("o1","A",-5): Available("A")=0, and 0 < -5 is false, so the out-of-stock guard
     passes. stock{A:0-(-5)=5}. reservations{o1:{A,-5}}.
  2. Restock("o1"): stock{A:5+(-5)=0}.
  Violated: units were conjured from nothing and could have been reserved by another order in
  between; Sweep would likewise mint stock. Also qty==0 creates a reservation that consumes a
  unique orderID slot while holding nothing.
Impact: Reachable only from a caller bug or unvalidated input, but it converts an input error
        into inventory corruption rather than a rejection.
Fix:    Reject qty <= 0 at the top of Reserve, or better, make the argument a type that cannot
        hold a non-positive value.
```

```
[MINOR] Abstraction gap, Store.Available and TotalUnits
Property: A function's name and comment describe the state machine it actually implements.
Detail: `Available` reports a number that is already stale before the caller can branch on it;
        its own use inside Reserve is the source of the oversell above. Any external caller
        doing `if Available(x) >= n { Reserve(...) }` reproduces the same defect, and the name
        gives no warning. `TotalUnits` is documented "Pure helper with no shared state" — it is
        pure in its own writes, but it dereferences *Reservation pointers that are simultaneously
        owned by s.reservations, by db, and by the queue payload; calling it on a slice built
        from the map without holding resMu, or while another component mutates a Reservation,
        is a data race the comment explicitly denies.
Fix:    Rename/restrict Available to a reporting-only API with a comment stating it is advisory,
        and make Reserve self-sufficient. Either deep-copy Reservations handed to db/queue/
        callers, or document and enforce that Reservation is immutable after construction
        (unexported fields + constructor) so the aliasing is safe by structure.
```

```
[NOTE] Zero-value Store panics; no constructor
Detail: s.stock and s.reservations are nil in a zero-value Store. Reads succeed (nil map reads
        return the zero value), so Available and the Reserve guard work, but the first write —
        `s.stock[sku] = ...` — panics on a nil map. The type therefore has a reachable,
        representable state in which it is half-usable. Add a NewStore constructor and unexport
        or otherwise prevent construction of the zero value.
```

```
Properties verified:
  P1. No data race on the stock map. Holds because every read and write of s.stock in this
      file — Available, Reserve, Restock, Sweep — occurs under stockMu, with no exceptions.
      The reason is exhaustive coverage of accessors, which is exactly what a future direct
      access from a new method would break; it deserves a comment on the field.
  P2. No data race on the reservations map. Same argument under resMu.
  P3. Sweep alone preserves I1. Holds because Sweep holds BOTH locks across the entire loop, so
      the stock increment and the map delete are atomic with respect to every other operation
      in this file; no observer can see the intermediate state. The reason it holds is precisely
      the coarse two-lock acquisition that causes the CRITICAL deadlock above — fixing the
      deadlock by narrowing Sweep's locking will silently destroy this property unless the
      snapshot-and-revalidate structure described in the Sweep fix is used.
  P4. Restock's transient I1 violation is unobservable *today*. Between Restock's stockMu.Unlock
      and its map delete, stock has been incremented while the reservation still exists, so
      conservation is momentarily false. No current code observes it: Available reads only stock,
      Reserve reads only stock, and Sweep — the one function that reads both together — cannot
      run because Restock holds resMu for its entire body. This property holds by accident of
      the current method set, not by design. Any new method that reads stock and reservations
      without holding resMu will observe the inflated total.
  P5. Double-Restock does not double-credit. Holds because the map delete and the lookup are both
      under resMu held for the whole body, so the second call misses. (It nonetheless leaks the
      db row — see the MAJOR finding.)
  P6. ReserveWithRetry terminates. Holds trivially: the loop bound is a constant 5 with no
      continue path that skips the increment. It terminates but does not make correct progress.
  P7. Reserve cannot deadlock against itself or others. Holds because Reserve takes stockMu and
      resMu in disjoint, non-overlapping critical sections and never holds both. It is a victim
      of the Restock/Sweep deadlock, not a participant.

Unverified:
  U1. Whether Database.SaveReservation and DeleteReservation are idempotent by orderID. If
      SaveReservation is not, the duplicate-Reserve trace also corrupts the durable set. Evidence
      needed: the implementation, or a documented contract on the interface plus a unique index
      on order_id.
  U2. Whether any restart path repopulates s.reservations from the db. Nothing in this file does.
      If nothing elsewhere does either, every restart silently drops all outstanding reservations
      while their db rows survive — a permanent, total I4 violation. Evidence needed: the caller
      that constructs Store.
  U3. Whether the "reservations" topic consumer is idempotent and tolerates a swept reservation.
      Evidence needed: the consumer, plus whether any retraction event exists.
  U4. Whether the true total (stock + outstanding + shipped) is reconciled against physical or
      accounting reality anywhere. Without it, every leak above is undetectable in production.
      Evidence needed: a reconciliation job or a drift metric.
  U5. Whether Reservation is ever mutated after construction by db or the publisher. Evidence
      needed: those implementations, or immutability enforced by construction.

Highest-leverage next steps:
  1. Fix the lock-order inversion by collapsing stockMu and resMu into a single mutex covering
     both maps. This eliminates the CRITICAL deadlock outright, makes the Reserve check-and-
     deduct trivially atomic, and removes the P3/P4 fragility in one change. There is no
     evidence the two-lock split buys anything.
  2. Move the check and the deduct into one critical section, and reject qty <= 0. Add a
     stock >= 0 assertion that fails loudly, so the oversell class cannot be silent again.
  3. Give Reserve an idempotency contract keyed on orderID — reject-or-return-existing under the
     lock, backed by a unique index in the database — and make every early-return path after the
     deduct compensate. Then make ReserveWithRetry retry only classified-retryable errors, with
     backoff and a deadline.
  4. Make release a single protocol shared by Restock and Sweep: memory, db, and a retraction
     publish, with I/O performed outside the lock via snapshot-then-revalidate, and failures
     surfaced per id rather than swallowed.
  5. Fix Counters.Add to a single locked read-modify-write, and add the concurrent-sum test —
     this one is cheap and `-race` will never find it for you.
  6. Add a deterministic concurrency test harness (controlled interleavings or a stress test
     under -race with a watchdog) that asserts, after every run: stock >= 0, and
     stock[sku] + Σ reservation.Qty == the initial total. Those two assertions catch findings
     2, 3, 4 and 5 as regressions.
```
