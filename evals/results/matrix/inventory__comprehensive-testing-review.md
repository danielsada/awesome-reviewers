# comprehensive-testing-review.md

Fixture: `inventory.go`  
Elapsed: 85s

---

[CRITICAL] 3. Failure paths and fault injection, inventory.go:`Store.Reserve`
Issue:  Stock is decremented before `db.SaveReservation` and `queue.Publish` are called, and both error returns exit without restoring the units or recording the reservation. The reservation exists nowhere in memory, but the stock is gone.
Impact: Every transient DB or broker error permanently destroys `qty` units of sellable inventory. Nothing detects it: `Available` simply reports a lower number forever, and no reservation exists that `Restock` or `Sweep` could use to recover it. This is silent data loss on the most likely failure path in the file.
Fix:    Perform the decrement and the durable write under one recovery scope: on error from either call, re-add `qty` under `stockMu` before returning (or write the reservation first and decrement only after durable success). Add a test with a `Database` stub that fails `SaveReservation`, and a second with a `Publisher` that fails `Publish`, each asserting `Available(sku)` equals the pre-call value *and* `reservations` is empty — assert the residual state, not just the returned error.

[CRITICAL] 3. Failure paths and fault injection, inventory.go:`Store.Restock`
Issue:  In-memory state is mutated (stock incremented, reservation deleted) and only then is `db.DeleteReservation` called. If it fails, the error is returned but the in-memory mutation stands.
Impact: The DB keeps a reservation row that memory no longer knows about — permanent divergence. Worse, a caller that retries `Restock(orderID)` now hits the `!ok` branch and returns `nil`, so the retry reports success while the orphaned row is never removed. The units are also double-counted against any reconciliation driven from the DB.
Fix:    Delete from the DB first, or on DB failure roll back the map delete and the stock increment. Test: stub `DeleteReservation` to fail, assert stock and `reservations[orderID]` are unchanged; then a second test where the retry succeeds, asserting the DB delete actually happened.

[CRITICAL] 1. Testability as a design objective, inventory.go:`Store` fields `db`, `queue`
Issue:  `db` and `queue` are unexported with no constructor, no setter, and no exported injection point. The `Database` and `Publisher` interfaces are declared but nothing outside the package can supply an implementation. There is also no initializer for `stock` or `reservations`.
Impact: No external test can substitute a failing database or broker, so none of the failure paths above can be exercised at all — which is consistent with the fact that they are all broken. A zero-value `Store` also panics with "assignment to entry in nil map" on the first `Reserve`, and `Counters` panics identically on the first `Add`; nothing in the API prevents a caller from constructing one.
Fix:    Add `func NewStore(db Database, q Publisher) *Store` that allocates both maps, and `func NewCounters() *Counters`. Failing that, the failure-injection tests in this review cannot be written without restructuring. Add an invariant check at the top of the mutating methods that the maps are non-nil.

[CRITICAL] 3. Failure paths and fault injection, inventory.go:`Store.Restock` and `Store.Sweep` (lock order)
Issue:  `Restock` takes `resMu` then `stockMu`; `Sweep` takes `stockMu` then `resMu`. The comments state each ordering explicitly, as though the inversion were deliberate.
Impact: Classic AB/BA deadlock. Given the stated concurrency (many handlers, `Reserve`/`Restock`/`Sweep` concurrent), one interleaving wedges both goroutines permanently and, because both mutexes are then held forever, every subsequent `Available`, `Reserve`, `Restock` and `Sweep` blocks — the whole process stops serving. No test would notice: there is no concurrent test and no race/deadlock detector run in evidence.
Fix:    Establish one global lock order (or collapse to a single mutex, which is what the access pattern actually wants) and document it once at the type. Add a test that runs `Restock` and `Sweep` in tight loops from N goroutines for a fixed duration under `-race`, with a watchdog that fails the test if the loops stop making progress.

[CRITICAL] 2/3. Coverage depth and failure paths, inventory.go:`Store.Reserve` (check-then-act)
Issue:  `s.Available(sku) < qty` acquires and *releases* `stockMu`, then the decrement re-acquires it. The check and the mutation are not atomic.
Impact: Two concurrent `Reserve` calls for the last unit both observe sufficient stock and both decrement: oversell, and `stock[sku]` goes negative. Negative stock then makes `Available` return a negative number and lets subsequent `Reserve` calls with `qty <= negative` succeed in undefined ways. A single-threaded test suite will never see this.
Fix:    Do the check and decrement under one `stockMu` acquisition. Add an invariant check `if s.stock[sku] < 0 { panic(...) }` after every mutation — it is cheap and it converts this silent corruption into a loud failure. Test: N goroutines reserving 1 unit each from a stock of N/2, asserting exactly N/2 successes, N/2 `ErrOutOfStock`, and final stock exactly 0.

[MAJOR] 3. Failure paths and fault injection, inventory.go:`Store.ReserveWithRetry`
Issue:  The loop retries all five times on *any* error, including `ErrOutOfStock`, with no back-off, no context, and no idempotency. Combined with the leak in `Reserve`, each failed attempt that got past the stock check burns another `qty` units.
Impact: A persistent DB outage turns one reservation request into five separate decrements — `5*qty` units silently destroyed per request. Retrying `ErrOutOfStock` is pure busy-work that cannot succeed by construction. Retrying a *successful-in-DB but failed-in-publish* attempt writes the same `orderID` again, and the in-memory map overwrite loses the earlier `*Reservation`, so its units can never be restocked.
Fix:    Do not retry non-retryable errors (`errors.Is(err, ErrOutOfStock)` returns immediately); add back-off and a cancellation/context bound; make `Reserve` reject a duplicate `orderID` explicitly. Test: a `Database` stub that fails the first two attempts and succeeds on the third, asserting the final stock equals `initial - qty` exactly once; and a stub that fails all five, asserting stock is fully restored.

[MAJOR] 4. Invariants, inventory.go:`Counters.Add`
Issue:  `Add` calls `c.get(sku)` (which locks and unlocks), then re-locks to write `current + qty`. The read-modify-write spans a lock gap.
Impact: Lost updates under exactly the concurrency the type exists to handle. Reported totals silently undercount, and the drift is unbounded and unreproducible. The comment on `TotalUnits` ("Pure helper with no shared state") shows the author was thinking about shared state; this function got it wrong anyway.
Fix:    Hold `c.mu` across the read and the write (`c.totals[sku] += qty`). Test: 100 goroutines × 100 `Add(sku, 1)`, assert `get(sku) == 10000`, run under `-race`.

[MAJOR] 3. Failure paths, inventory.go:`Store.Sweep`
Issue:  The caller-supplied `stale` callback is invoked while both `stockMu` and `resMu` are held.
Impact: Any callback that touches the `Store` — including the entirely reasonable `func(r *Reservation) bool { return s.Available(r.SKU) == 0 }` — self-deadlocks on a non-reentrant `sync.Mutex`. A slow or blocking callback stalls every handler in the process. This is a contract the doc comment does not state and no test enforces.
Fix:    Snapshot the reservations under lock, evaluate `stale` outside the locks, then re-acquire to apply. At minimum, document "stale must not call back into Store and must not block." Test: a callback that calls `s.Available` and a watchdog asserting the call returns.

[MAJOR] 2. Coverage depth, inventory.go:`Store.Reserve` — input boundaries
Issue:  `qty` is never validated. `qty == 0` succeeds and writes a meaningless reservation; `qty < 0` passes the `Available(sku) < qty` check trivially and *increases* stock via `s.stock[sku] - qty`.
Impact: A negative quantity is a free inventory-creation primitive reachable from any handler that forwards a client-supplied integer. Zero-quantity reservations accumulate in the map and in the DB. Neither boundary has a test.
Fix:    Validate `qty > 0` and return an error — this is untrusted-input validation, so it must be an error return that is always active, not an invariant check that can be compiled out. Test cases: `qty = -1`, `0`, `1`, `Available(sku)`, `Available(sku)+1`.

[MAJOR] 5/6. Independence of verification and testing the tests, whole file
Issue:  There is no test code accompanying this file, and no seams that would let it be written (see the constructor finding). Every claim of correctness here rests on reading the code.
Impact: Nothing would turn red if any of the bugs above were introduced today — because they already are present and nothing is red. Under the standard "untested code is assumed broken," the entire file is broken.
Fix:    Before adding features, land: (a) a `fakeDB`/`fakePublisher` with per-call programmable failure, (b) a table of failure-injection tests that fail call *n* for every *n* up to the number of fallible calls in `Reserve` and `Restock`, each asserting the post-failure invariant `Available(sku) + sum(reservations[].Qty) == initialStock`, and (c) a `-race` concurrency test. Then mutation-check the suite by hand: flip `<` to `<=` in `Reserve`, change `- qty` to `+ qty`, delete the `delete(s.reservations, id)` in `Sweep`, and confirm each one fails something.

[MINOR] 4. Invariants, inventory.go:`Store` — conservation of units
Issue:  The type has one true global invariant — every unit is either in `stock` or held by exactly one live reservation — and it is stated nowhere, in prose or in code.
Impact: Each of the bugs above is a violation of that one invariant, and none of them is caught, because there is no place where it is checked.
Fix:    Write it as a comment on `Store`, and add a test-only `checkInvariant()` that recomputes `sum(stock) + TotalUnits(reservations)` and compares it against a total captured at construction. Call it at the end of every test, including after every injected failure. This single check would have caught the `Reserve` leak, the retry multiplication, and the oversell.

[MINOR] 2. Coverage depth, inventory.go:`Store.Restock`
Issue:  The `!ok` path returns `nil`, conflating "nothing to do" with "success," and is indistinguishable from a real restock by the caller.
Impact: Double-restock protection and the failed-DB-retry case (above) both hinge on this branch, and it is silently untested.
Fix:    Either return a distinct sentinel (`ErrNoReservation`) or document the idempotency guarantee explicitly. Test both `Restock` of an unknown order and a double `Restock` of a known one, asserting stock increased exactly once.

[NOTE] 9. Comments, inventory.go:`Restock` and `Sweep`
Issue:  Both doc comments carefully record the lock acquisition order, which is precisely the information that shows the two are inconsistent. The comments state a fact without stating the *rule*, so a reader learns the order but not that it is wrong.
Impact: The prose actively reassures the reader that locking was considered, making the deadlock less likely to be spotted in review.
Fix:    Replace with a single ordering rule documented on the `Store` type ("stockMu is always acquired before resMu; never the reverse"), and delete the per-method restatements.

[NOTE] 9. Comments, inventory.go:`TotalUnits`
Issue:  Nothing states what happens for a nil element in `rs`; the function dereferences `r.Qty` unconditionally and panics.
Impact: A nil entry — plausible if a map lookup result is ever appended without checking `ok` — crashes the caller rather than returning an error or skipping.
Fix:    Document the precondition and add a cheap internal check, plus a test with an empty slice, a nil slice, and a slice containing a nil pointer.

Dimension 7 (fuzzing) is not applicable: this file parses no untrusted, externally-shaped input. Dimension 8 (test what you ship) cannot be assessed from this file alone; no build tags, test-only flags, or environment-gated paths are present, which is good.

```
Verdict: This code cannot be trusted, and in its current form it cannot be made trustworthy
without restructuring. It has three independent mechanisms for silently destroying inventory
(the un-rolled-back decrement in Reserve, its multiplication by ReserveWithRetry, and the
oversell from the non-atomic check-then-act), a guaranteed process-wide deadlock between
Restock and Sweep under exactly the concurrency the caller describes, and a lost-update race
in the one type whose sole purpose is concurrent accumulation. None of this is detectable by
any test that exists, and none of it is detectable by any test that *could* be written from
outside the package, because Database and Publisher are declared as interfaces but have no
injection point — the testability affordance was designed and then not connected. The
conservation invariant that all of these bugs violate is stated nowhere. The file reads as
though the failure paths were written to satisfy a compiler that demands errors be checked,
rather than because anyone intended to survive them.

Highest-leverage next steps:
1. Add NewStore(db, queue) and a fake Database/Publisher with per-call programmable failure,
   then a checkInvariant() helper asserting sum(stock) + TotalUnits(reservations) is constant.
   This single harness is what makes every finding below testable; without it, nothing else
   can be verified.
2. Fix the lock order (collapse to one mutex) and fix Reserve to hold stockMu across check and
   decrement, with rollback on SaveReservation/Publish failure. Cover with a -race test that
   runs Reserve, Restock and Sweep concurrently with a progress watchdog.
3. Drive failure injection systematically: fail call 1, then call 2, then call 3 in Reserve and
   in Restock, asserting after each that the conservation invariant holds and no orphaned DB
   row remains. Then hand-mutate the fixed code (flip the stock comparison, negate the
   adjustment, drop the map delete) and confirm each mutation turns something red.
```
