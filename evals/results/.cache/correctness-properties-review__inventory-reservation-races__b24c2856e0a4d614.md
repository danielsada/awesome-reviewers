```
State variables:
  s.stock: map[string]int, per-SKU free units. Written by Reserve (decrement), Restock
           (increment), Sweep (increment). Read by Available. Guarded by stockMu.
  s.reservations: map[orderID]*Reservation, outstanding claims. Written by Reserve (insert),
           Restock (delete), Sweep (delete). Guarded by resMu.
  *Reservation: {OrderID, SKU, Qty}. Constructed in Reserve; the same pointer is aliased into
           the map, into db.SaveReservation, into queue.Publish, and handed to the caller's
           `stale` callback. No lock protects its fields.
  db rows: external persistent set of reservations, keyed by orderID. Written by
           SaveReservation / DeleteReservation. Not read anywhere in this file.
  queue: external append-only log on topic "reservations". Written by Publish.
  c.totals: map[sku]int, monotone accumulator. Guarded by c.mu.
  Implicit state:
    - "in-flight Reserve": a decrement has happened but reservations[orderID] does not yet
      exist. Nothing names this state; it is invisible to Restock and Sweep.
    - retry index i in ReserveWithRetry: 0..4, and the side effects already committed by
      earlier iterations.
    - lock-held set per goroutine (stockMu, resMu) — the ordering is stated in comments only.
  Environmental:
    - the caller-supplied `stale` predicate: arbitrary code executed while both locks are held.
    - process lifetime: memory maps are lost on restart; db rows are not.

Type invariants (what values are legal at all):
  stock[sku] ∈ [0, ∞). The declared type is int, so negative is representable.
  Qty ∈ [1, ∞). The declared type is int, so 0 and negative are representable.
  reservations[oid].OrderID == oid.
  s.stock and s.reservations must be non-nil. No constructor in this file establishes that.

Invariants:
  I1. Conservation: for every sku, stock[sku] + Σ{r.Qty : r ∈ reservations, r.SKU == sku}
      equals the total physical inventory of sku, at every instant an observer could look
      (or at least across every completed operation).
  I2. Non-negativity: stock[sku] >= 0. Units promised never exceed units held.
  I3. Agreement (memory ↔ db): reservations contains exactly the set of orderIDs that have a
      live row in db.
  I4. Uniqueness / at-most-once release: each orderID has at most one reservation, and the
      stock for a given reservation is returned to the pool at most once and at least once.
  I5. Referential integrity of the publish stream: every message on "reservations" corresponds
      to a reservation that is (or will be) live; a consumer acting on it will not act on a
      claim that was never recorded.
  I6. Counters: totals[sku] == Σ of all qty values ever passed to Add for that sku.
  I7. Lock ordering: there exists a single global order over {stockMu, resMu} that every
      goroutine respects.
  I8. Boundedness: len(reservations) is bounded; every entry is eventually removed.

Liveness:
  L1. Every Reserve, Restock and Sweep call eventually returns.
  L2. Every reservation is eventually either confirmed, restocked, or swept — no claim is held
      forever, and no decremented stock is stranded with no owner.
  L3. The store never reaches a state where no goroutine can make progress (no deadlock).
  L4. Every retry loop terminates.
  L5. Any divergence between memory, db and queue is eventually detected or repaired.

Transitions (code):
  T1.  Available(sku) — always enabled; reads stock under stockMu.
  T2.  Reserve step A: read Available(sku), compare to qty. Releases stockMu on return.
  T3.  Reserve step B: stock[sku] -= qty, under stockMu.
  T4.  Reserve step C: db.SaveReservation(r) — may fail, may succeed slowly, may succeed after
       the caller believes it failed.
  T5.  Reserve step D: queue.Publish(...) — may fail, may duplicate.
  T6.  Reserve step E: reservations[orderID] = r, under resMu.
  T7.  ReserveWithRetry: repeat T2–T6 up to 5 times with no rollback between attempts.
  T8.  Restock: acquire resMu; lookup; acquire stockMu; stock += r.Qty; release stockMu;
       delete map entry; db.DeleteReservation (still holding resMu).
  T9.  Sweep: acquire stockMu; acquire resMu; for each entry call stale(r); if true,
       stock += r.Qty and delete entry. No db or queue write.
  T10. Counters.Add: get() under mu, release, then write under mu.

Transitions (environment — supplied whether or not they were written):
  T11. Two Reserve calls for the same SKU interleave arbitrarily between T2 and T3.
  T12. Restock and Sweep run concurrently.
  T13. db.SaveReservation or db.DeleteReservation returns an error, or blocks for seconds.
  T14. queue.Publish returns an error after the broker actually accepted the message.
  T15. The `stale` callback calls back into Store, blocks, panics, or mutates r.
  T16. The process crashes between T3 and T6, or between the map delete and the db delete.
  T17. The process restarts; memory maps are empty, db rows are not.
  T18. A consumer of "reservations" receives the same payload twice.
  T19. Reserve is called with qty <= 0.
  T20. A cancel handler calls Restock for an order whose Reserve is still in flight.
```

---

```
[CRITICAL] I7 lock ordering / L3 no deadlock, inventory.go:Restock and Sweep
Property: Every goroutine acquires stockMu and resMu in one consistent global order.
Trace:
  Initial: stock{"A":0}, reservations{"o1": {o1,A,3}}. No locks held.
  1. Goroutine R calls Restock("o1"): acquires resMu. Holds {resMu}.
  2. Goroutine S calls Sweep(pred): acquires stockMu. Holds {stockMu}.
  3. R executes s.stockMu.Lock() — blocks, waiting on S.
  4. S executes s.resMu.Lock() — blocks, waiting on R.
  Violated: I7 is false by construction — the two comments on Restock and Sweep state
  opposite orders and are therefore a written record of the bug. L3 is violated: R and S are
  permanently blocked, and because stockMu is now held forever, every subsequent Available,
  Reserve and Sweep blocks too. The whole store is wedged.
Impact: Total, permanent stall of all inventory operations in the process, reachable with two
  goroutines and three steps under completely normal operation (a cancellation arriving while
  a sweep runs). Nothing detects it; the process stays up, health checks that do not touch
  the store keep passing, and requests pile up until the process is killed. There is no
  timeout on a sync.Mutex, so it never resolves.
Fix: Impose one order and make it structural rather than documented. Either always take
  stockMu before resMu (change Restock), or — better — collapse the two mutexes into one
  `mu sync.Mutex` guarding both maps, since every non-trivial operation already needs both
  and the finer granularity buys nothing here. Remove the two ordering comments; a comment is
  the weakest possible enforcement of a lock order and here it is demonstrably wrong. Test:
  a deterministic test that starts Restock and Sweep concurrently against the same order,
  with a channel-based hook forcing the interleaving above, asserted to complete within a
  deadline; plus run the package under `go test -race` and a deadlock detector in CI.
```

```
[CRITICAL] I2 non-negativity / I1 conservation, inventory.go:Reserve (check-then-act)
Property: stock[sku] >= 0 always; the sum of units reserved never exceeds units held.
Trace:
  Initial: stock{"A":5}, reservations{}.
  1. G1 Reserve("o1","A",5): calls Available → locks stockMu, reads 5, unlocks. 5 < 5 is
     false, so it proceeds. Lock released; state unchanged.
  2. G2 Reserve("o2","A",5): calls Available → locks stockMu, reads 5, unlocks. Proceeds.
  3. G1: locks stockMu, stock["A"] = 5-5 = 0, unlocks.
  4. G2: locks stockMu, stock["A"] = 0-5 = -5, unlocks.
  5. Both goroutines save, publish, and record reservations.
  Violated: I2 (stock["A"] == -5) and I1 (10 units promised against 5 held).
Impact: Oversell. Two orders are confirmed for stock that does not exist, both are persisted
  and both are published downstream to fulfilment. Nothing checks the sign, so the negative
  value simply sits in the map; later Reserve calls fail with ErrOutOfStock for a SKU that
  physically has zero units, which looks like ordinary depletion and hides the incident. The
  discrepancy is only discovered in the warehouse.
Fix: The check and the decrement must be one atomic step. Hold stockMu across both:
      s.stockMu.Lock()
      if s.stock[sku] < qty { s.stockMu.Unlock(); return ErrOutOfStock }
      s.stock[sku] -= qty
      s.stockMu.Unlock()
  Do not call Available from Reserve — its value is stale the instant it returns, and its
  existence invites exactly this bug at every call site. Additionally make the bad state
  harder to represent: store stock as a type whose decrement returns an error on underflow,
  and add an assertion that panics or alarms if any write would make stock negative. Test:
  N goroutines each reserving 1 unit from a stock of N/2, asserting exactly N/2 successes and
  final stock == 0; run under -race and with GOMAXPROCS > 1.
```

```
[CRITICAL] I1 conservation, inventory.go:Reserve (error paths after the decrement)
Property: Units removed from stock are held by exactly one live reservation; on failure the
  units return to stock.
Trace:
  Initial: stock{"A":10}, reservations{}, db empty.
  1. G1 Reserve("o1","A",3): capacity check passes.
  2. G1: stock["A"] = 7.
  3. G1: db.SaveReservation returns a timeout error.
  4. G1: `return err`. No compensating increment. reservations has no "o1".
  Violated: I1 — stock["A"] + Σ reservations = 7 + 0 = 7, but 10 units are physically held.
  Three units have leaked out of the accounting with no owner.
Impact: Permanent, silent inventory loss. The units cannot be recovered by any code path in
  this file: Restock("o1") finds no map entry and returns nil, and Sweep only iterates the
  reservations map, which never contained the entry. Every failed save or publish shaves
  units off the sellable pool forever; the SKU slowly becomes unsellable while the warehouse
  is full. There is no reconciliation job, no metric, and no log. This is the worst class of
  defect in the severity ranking: rare-ish, silent, permanent.
  The identical hole exists on the Publish failure path at the next statement.
Fix: Make the decrement and the durable record one atomic unit, or make the compensation
  unconditional. Concretely: write the reservation to the db first in a `pending` state,
  decrement stock only after it is durable, and on any error from Save or Publish execute a
  deferred rollback that re-adds qty under stockMu (and is itself retried/logged if it
  fails). Better still, hold the reservation in the map *before* the I/O, in a pending state,
  so that the units always have a named owner and Sweep can reclaim them. Test: inject a
  Database whose SaveReservation always fails and a Publisher that always fails, call Reserve
  in a loop, and assert Available(sku) is unchanged after every failure.
```

```
[CRITICAL] I1/I2, inventory.go:ReserveWithRetry
Property: A single reservation request removes qty units from stock at most once.
Trace:
  Initial: stock{"A":10}, reservations{}.
  1. ReserveWithRetry("o1","A",3), i=0: check passes, stock=7, SaveReservation succeeds
     (row for o1 now durable), Publish fails (broker timeout) → returns err.
  2. i=1: check passes, stock=4, Save succeeds again (second write for o1), Publish fails.
  3. i=2: stock=1. 4. i=3: stock=-2. 5. i=4: stock=-5, Publish fails, loop ends, returns err.
  Violated: I1 (15 units removed for a 3-unit order) and I2 (stock == -5). Zero reservations
  are recorded in memory, so none of it is reclaimable.
  Variant, worse because it looks like success: if the Publish succeeds on the fifth attempt,
  the function returns nil with stock reduced by 15 and reservations["o1"] recording 3. A
  later Restock("o1") returns 3 units. Twelve units are lost permanently and the caller was
  told everything worked.
Impact: The retry loop turns the non-atomic Reserve into a multiplier for the leak above, and
  amplifies every transient broker or database blip by 5x. It also retries ErrOutOfStock,
  which is a permanent condition, burning four pointless iterations with no backoff — a tight
  spin against a failing dependency during exactly the incident when that dependency is
  overloaded. The doc comment ("retries a reservation until it succeeds") also does not
  describe the code, which gives up after five attempts.
Fix: Retry is only safe over an idempotent operation. Give Reserve an idempotency key
  (orderID is already one): make the db write a conditional insert keyed on orderID, and make
  the whole reserve a single transaction so a retry of a partially-applied attempt is a
  no-op rather than a second decrement. Classify errors — never retry ErrOutOfStock or any
  other terminal error — and add bounded exponential backoff with jitter plus an overall
  deadline. Fix the doc comment. Test: a Publisher that fails the first k calls, asserting
  that after ReserveWithRetry returns, stock has decreased by exactly qty regardless of k,
  and that the db saw at most one effective insert for the orderID.
```

```
[MAJOR] I1 conservation / I4 at-most-once release, inventory.go:Reserve step E vs Restock
Property: While units are removed from stock on behalf of an order, that order's claim is
  visible to every path that can release it.
Trace:
  Initial: stock{"A":10}, reservations{}.
  1. G1 Reserve("o1","A",3): stock["A"] = 7.
  2. G1 blocks inside db.SaveReservation (slow database, 3 seconds).
  3. G2 handles a cancellation and calls Restock("o1"): takes resMu, `reservations["o1"]` is
     absent, `return nil`. The caller is told the cancellation succeeded.
  4. G1 unblocks: Save and Publish both succeed; it inserts reservations["o1"].
  Violated: I1 for the cancelled order — 3 units are held by a reservation belonging to an
  order that has been cancelled and acknowledged as cancelled. I4's "at least once release"
  never happens.
Impact: An orphaned claim plus a false success returned to the cancel path. The units are
  only recoverable if the `stale` predicate passed to Sweep happens to classify it as stale,
  which depends on a timestamp the Reservation does not carry. The same window means the
  reservation is invisible to Sweep for the entire duration of the db and queue I/O, so
  arbitrarily many in-flight reservations can hold stock that no operation can see.
  Restock's `return nil` on a missing key is the compounding defect: it makes "already
  restocked", "never existed" and "exists but not yet visible" indistinguishable.
Fix: Insert the reservation into the map (in a pending state) before performing the I/O, so
  the claim always has an owner; transition it to confirmed after the I/O and remove it on
  failure. Make Restock distinguish the three cases — return a typed error for "unknown
  order" and handle "pending" explicitly (mark it cancelled so the in-flight Reserve rolls
  itself back when it completes). Test: a Database whose SaveReservation blocks on a channel,
  with Restock called during the block, asserting final stock == initial stock and that the
  reservation is gone.
```

```
[MAJOR] I3 agreement between memory and db, inventory.go:Restock and inventory.go:Sweep
Property: reservations contains exactly the orderIDs with a live row in db.
Trace A (Restock):
  Initial: reservations{"o1":{o1,A,3}}, db{o1}, stock{"A":0}.
  1. Restock("o1"): stock["A"] = 3.
  2. delete(reservations, "o1"). Memory now disagrees with db.
  3. db.DeleteReservation("o1") returns an error. Restock returns that error.
  4. The caller retries Restock("o1"): the key is absent, so it returns nil — success.
  Violated: I3. The db row for o1 survives forever; the retry that should have repaired it is
  silently converted into a no-op by the missing-key early return.
Trace B (Sweep):
  1. Sweep(pred) with pred true for o1: stock += 3, delete(reservations,"o1"), swept=1.
  Violated: I3 unconditionally, for every swept entry — Sweep never calls
  db.DeleteReservation and never publishes a release. The db row leaks by design.
Impact: The db accumulates rows for reservations that no longer exist. Because nothing in
  this file ever reads from the db, the divergence is invisible during normal operation and
  becomes damaging exactly at recovery time (T17): any process that rebuilds the in-memory
  maps from the db resurrects released reservations and double-counts their stock. Downstream
  consumers of "reservations" likewise never learn that a swept claim was released, so their
  view drifts from the store's forever.
Fix: Perform the state change and the durable change as one unit — delete the row first (or
  in the same transaction as the stock update) and only mutate memory once it is durable; on
  failure leave memory untouched so the retry is meaningful. Give Sweep the same db and queue
  responsibilities Restock has; a release path that skips persistence is not a release. Make
  Restock idempotent but honest: return a distinguishable `ErrNoSuchReservation`, and add a
  reconciliation job that compares db rows against the map and alarms on any difference, so
  I3 is checked rather than merely hoped for.
```

```
[MAJOR] L1/L3, inventory.go:Sweep (arbitrary callback under two held locks)
Property: Every call into the store terminates, and no path can re-enter the store while
  holding its locks.
Trace:
  Initial: reservations{"o1":{o1,A,3}}.
  1. G1 calls Sweep(pred) where pred logs the current level: `func(r *Reservation) bool
     { return s.Available(r.SKU) == 0 }`. Sweep acquires stockMu, then resMu.
  2. pred is invoked and calls s.Available, which executes s.stockMu.Lock().
  Violated: L3 — sync.Mutex is not reentrant, so G1 blocks on a lock it holds itself.
  Permanent self-deadlock, and stockMu is now held forever, wedging the entire store.
  A weaker but more likely variant: pred performs a database or network lookup to decide
  staleness. Both locks are then held for the duration of that I/O, so every Reserve,
  Restock and Available in the process is blocked behind it (L1 degraded without bound), and
  a hung dependency becomes a full store outage.
Impact: Sweep's signature invites the caller to supply a predicate that consults the world,
  and nothing in the type or the comment says it must be pure, non-blocking and
  non-reentrant. The `stale` callback also receives the live *Reservation pointer, so it can
  mutate r.Qty under the lock and break I1 directly, and a panic inside pred unwinds through
  the deferred unlocks leaving the maps half-swept.
Fix: Do not call unknown code while holding locks. Snapshot the candidate reservations under
  the lock (copying values, not pointers), release the locks, evaluate `stale` on the copies,
  then re-acquire and apply the deletions, re-validating that each entry is unchanged before
  releasing its stock (check-then-act must not reappear here). If the callback must stay
  inline, document and enforce purity by passing a value copy rather than a pointer. Test: a
  Sweep whose predicate calls Available, asserted to complete within a deadline.
```

```
[MAJOR] I6 counter totals, inventory.go:Counters.Add (read-modify-write across two locks)
Property: totals[sku] equals the sum of every qty ever passed to Add for that sku.
Trace:
  Initial: totals{"A":10}.
  1. G1 Add("A",5): calls get("A") → locks mu, reads 10, unlocks. current = 10.
  2. G2 Add("A",2): calls get("A") → locks mu, reads 10, unlocks. current = 10.
  3. G1: locks mu, totals["A"] = 10+5 = 15, unlocks.
  4. G2: locks mu, totals["A"] = 10+2 = 12, unlocks.
  Violated: I6 — the total is 12; it should be 17. G1's increment is lost, and the counter
  moved backwards, which also breaks the monotonicity a "running total" implies.
Impact: Silently wrong reporting, biased downward, with the error growing under exactly the
  load the reports are meant to measure. Because the mutex is held during each individual map
  access, `go test -race` will not report this — it is a lost update, not a data race, and
  the locking looks superficially correct. Nothing detects it; the numbers are merely wrong
  forever.
Fix: The read, the add and the write are one atomic operation and must be inside one critical
  section:
      c.mu.Lock(); c.totals[sku] += qty; c.mu.Unlock()
  Delete `get` or make it clearly a snapshot-only accessor that Add does not use. This is the
  same defect shape as Reserve's check-then-act; both come from a helper that takes the lock,
  releases it, and returns a value the caller then acts on. Test: 100 goroutines each calling
  Add("A",1) 100 times, asserting totals["A"] == 10000.
```

```
[MAJOR] I5 / idempotency of the published stream, inventory.go:Reserve step D and T14/T18
Property: A downstream consumer that acts on a "reservations" message acts once per real
  reservation, on a reservation the store agrees exists.
Trace:
  Initial: stock{"A":10}, reservations{}.
  1. Reserve("o1","A",3): stock=7, Save succeeds, Publish sends the message; the broker
     accepts and persists it, but the acknowledgement is lost and Publish returns an error.
  2. Reserve returns err. reservations["o1"] is never inserted (and, per the finding above,
     the stock is never restored).
  3. The consumer receives the message and begins fulfilling order o1.
  Violated: I5 — a claim was published for a reservation the store does not have. Under
  ReserveWithRetry the same message is published up to five times (T18), so the consumer may
  fulfil the same order repeatedly.
Impact: The store, the database and the message stream can hold three mutually inconsistent
  views of the same order, and no component reconciles them. Publish is also the last thing
  gating the map insert, so a broker outage converts every reservation into a leaked-stock
  event.
Fix: Publish must not be part of the critical path for local state. Use the outbox pattern:
  write the reservation and the outbound message in the same database transaction, and let a
  separate relay publish with at-least-once semantics. Give the payload a stable idempotency
  key (orderID plus a monotonically increasing version) so duplicate delivery is a no-op for
  the consumer, and document at-least-once delivery on the topic. Test: a Publisher that
  returns an error after recording the payload, asserting that the store's state matches
  whatever the consumer can observe.
```

```
[MINOR] Type invariant on Qty and on the maps, inventory.go:Reserve
Property: Qty >= 1; s.stock and s.reservations are non-nil.
Trace:
  Initial: stock{"A":0}.
  1. Reserve("o1","A",-5): Available returns 0; `0 < -5` is false, so the guard passes.
  2. stock["A"] = 0 - (-5) = 5.
  Violated: I1 — five units of inventory were created from nothing by a request, and a
  reservation with Qty -5 is persisted and published. Restock of that order then subtracts
  them again, and TotalUnits reports a negative total.
  Second, related trace: `var s Store` (there is no constructor in this file) leaves both
  maps nil. Available and Restock read a nil map harmlessly, so the object looks usable, but
  the first write — `s.stock[sku] = ...` in Reserve, reachable via a qty <= 0 call — panics
  with "assignment to entry in nil map" while holding stockMu, wedging the store.
Impact: Depends on whether every caller validates qty; nothing here does, and the signature
  advertises that any int is acceptable. The nil-map path is a latent panic that the type
  system would otherwise have caught.
Fix: Reject qty <= 0 with an explicit error at the top of Reserve, and prefer making it
  unrepresentable — a `Qty` type with a constructor that refuses non-positive values, so the
  check exists once rather than at every call site. Add a `NewStore` constructor that
  initialises both maps and make the zero value unusable (unexported field requirement) so
  callers cannot construct a half-built Store. Test: table-driven cases for qty of -1, 0 and
  1, asserting stock is unchanged for the first two.
```

```
[MINOR] Reservation aliasing, inventory.go:Reserve / Sweep / TotalUnits
Property: A Reservation's fields are immutable after construction, so reading them outside
  resMu is safe.
Trace: no counterexample within this file — no code here writes to r.OrderID, r.SKU or r.Qty
  after construction, which is the only reason Restock's `r.SKU`/`r.Qty` reads, the db and
  queue handoffs, and TotalUnits' unsynchronised iteration are free of data races.
  But the pointer escapes to three places that are outside this file's control: the Database,
  the Publisher, and the caller's `stale` callback. Any of them writing r.Qty produces a data
  race against Restock and Sweep, and silently rewrites the conservation accounting.
Impact: Currently benign; the property holds by accident of the current implementation, and
  the reason is written nowhere. The next change — a Reservation that gains a mutable
  ExpiresAt or Status field — breaks it invisibly.
Fix: Write the immutability rule down as a comment on the struct, and enforce it structurally
  by passing copies (or an unexported read-only view) across every boundary that leaves the
  package. Test: -race coverage with a Database implementation that reads r concurrently.
```

```
[NOTE] I8 boundedness / L2, inventory.go:Store
Property: len(reservations) is bounded and every entry is eventually removed.
Trace: nothing in this file ever expires a reservation. Removal happens only if a caller
  invokes Restock for that order, or invokes Sweep with a predicate that returns true for it.
  Sweep is never scheduled here, and Reservation carries no creation timestamp, so a correct
  staleness predicate cannot even be written by a caller using only what this API exposes.
Impact: If the caller forgets to schedule Sweep, or writes a predicate that can never be true
  for lack of a timestamp, the map grows without bound and abandoned orders hold stock
  forever — L2 fails silently while the store reports itself out of stock.
Fix: Add a CreatedAt (or Deadline) field to Reservation so expiry is expressible, run the
  sweep on an owned internal ticker rather than relying on the caller, and export metrics for
  len(reservations), oldest reservation age, and swept-per-interval so the property is
  observable. Test: assert a reservation older than the TTL is reclaimed without an explicit
  Restock.
```

---

```
Properties verified:
  Mutual exclusion on each map individually. Every read and write of s.stock (Available,
    Reserve, Restock, Sweep) occurs under stockMu, and every read and write of
    s.reservations (Reserve, Restock, Sweep) occurs under resMu. There is no path that
    touches either map outside its mutex, and neither map is exposed to callers. So there is
    no data race on the map structures themselves. This is precisely why the defects above
    are dangerous rather than obvious: the code passes -race, and every individual access is
    correctly locked. The bugs are all in the gaps *between* correctly locked regions.
  I4's uniqueness half (at most one in-memory reservation per orderID). Guaranteed
    structurally by keying the map on orderID — a second insert for the same order cannot
    create a second entry. Note this is the map's doing, not the code's, and it converts the
    duplicate into a silent overwrite that loses the earlier reservation's Qty rather than
    into a detectable error. The at-least-once and at-most-once *release* halves of I4 do not
    hold, per the findings above.
  Monotonicity of Counters.totals given a correct Add. If Add were atomic, totals would be
    non-decreasing for qty >= 0, since no code path ever decrements or deletes from totals.
    The lost update currently breaks this; fixing Add restores it.
  L4 termination of ReserveWithRetry. The loop is bounded by the literal 5 with no continue
    or reset, so it always terminates. It terminates having done unbounded damage, but it
    terminates. Worth stating because the doc comment claims "until it succeeds", which
    would not terminate — the comment describes a different, non-terminating function than
    the one implemented.
  TotalUnits purity. It reads only its argument and touches no shared state, so it is
    race-free for any slice whose elements are not concurrently mutated. Its correctness
    depends entirely on the Reservation-immutability assumption noted above, and it will
    panic on a nil element, which nothing prevents.
  Sweep's internal consistency. Within a single Sweep call, the stock increment and the map
    delete happen under both locks with no intervening release, so I1 is never observably
    broken by Sweep alone — the release is atomic with respect to other Store operations.
    This is the one place in the file where a multi-map update is done correctly, and it is
    also the reason Sweep participates in the deadlock. The atomicity and the lock-order
    violation are the same decision.

Unverified:
  Whether Reserve's callers validate qty before calling. Settled by grepping the call sites,
    or removed as a question by validating inside Reserve.
  Whether Database and Publisher implementations are idempotent, and whether Publish can
    return an error after the broker has committed the message. This determines whether the
    retry finding is "amplified stock leak" or "amplified stock leak plus duplicate
    downstream fulfilment". Settled by reading the concrete implementations and the broker's
    delivery guarantees.
  Whether anything reconstructs Store's maps from the db at startup. If it does, every I3
    divergence above becomes a stock-corruption bug at every deploy; if nothing does, all
    reservations are silently lost on restart and their stock is permanently unreclaimable,
    which is its own critical finding. Settled by finding the startup path.
  Whether Sweep is scheduled at all, and with what predicate. Settled by finding the caller.
  Whether Store is truly single-process. If more than one process runs this code against the
    same database, the mutexes protect nothing across instances and every check-then-act
    above becomes a distributed race that no amount of local locking fixes; the guards must
    move into the database as conditional updates.

Highest-leverage next steps:
1. Fix the lock-order inversion between Restock and Sweep before anything else — it is a
   reachable total outage with two goroutines. Merge the two mutexes into one; the split
   buys no measurable concurrency and is the root of the inversion.
2. Make Reserve atomic end to end: check-and-decrement inside a single stockMu region, and
   compensate the decrement on every error path (or, preferably, restructure so the durable
   write happens before the decrement). This kills the oversell and the silent permanent
   stock leak together.
3. Fix Counters.Add to a single locked read-modify-write, and audit the codebase for the
   same shape — a helper that locks, reads, unlocks, returns, and whose result is then acted
   upon. It appears twice in this one file (Add/get and Reserve/Available), which suggests
   it is a habit rather than an accident.
4. Give reservations an idempotency key and move the queue write into an outbox, so
   ReserveWithRetry becomes safe to retry rather than a damage multiplier; classify errors
   and stop retrying ErrOutOfStock.
5. Add a reconciliation job comparing the in-memory map, the db rows, and the stock totals
   against a known physical inventory, alarming on any mismatch. Every finding above is
   currently silent; the single highest-value change for detectability is making I1 and I3
   checkable at all rather than merely intended.
6. Add a deterministic concurrency test harness with a controlled scheduler that can force
   the specific interleavings traced above, so each fix has a regression test that fails
   before it and passes after. Run the package under -race with GOMAXPROCS > 1 in CI.
```