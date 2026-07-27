# simplicity-and-maintainability-review.md

Fixture: `inventory.go`  
Elapsed: 112s

---

```
Component:       inventory.Store — in-process stock ledger with reservations, plus Counters
                 and TotalUnits helpers. Shared by many concurrent request handlers.
Rate of change:  High. This is the kind of type that grows a method per new order flow
                 (holds, partial cancels, backorders, multi-SKU baskets). Reserve /
                 ReserveWithRetry / Sweep already look like three generations of the same
                 idea, each added by a different person under deadline.
Essential complexity:  Stock and reservations are two views of one conserved quantity, and
                 that quantity must stay conserved across concurrent mutation and across a
                 process boundary (Database, Publisher) that can fail independently. Keeping
                 an in-memory ledger consistent with a durable one is genuinely hard.
Added complexity:      The conservation invariant was split across two mutexes and four
                 methods, none of which states it. Two locks were introduced where the
                 problem has one invariant, so every method now has to invent its own lock
                 order, and two of them chose opposite orders. Durability was bolted on as a
                 sequence of unwound-nothing steps inside Reserve, which converts every
                 remote failure into permanent silent stock loss. The result is a type where
                 the only way to find out what a change breaks is to run it in production.
```

---

```
[CRITICAL] State and coupling, Store.Restock and Store.Sweep
Cost:     These two methods take the same two locks in opposite orders. Any interleaving
          where Restock holds resMu and Sweep holds stockMu deadlocks the pair permanently,
          and because both locks are package-private and held by handlers, it takes the
          whole process with it — Available, Reserve and every other caller block behind
          them forever. Nothing in the type system, the tests, or a single-method reading
          reveals this. Each method is individually correct and individually well
          commented; the defect exists only in the relationship between them, which is
          exactly the unknown unknown a reader cannot form a question about.
Evidence: Restock: `s.resMu.Lock()` then `s.stockMu.Lock()`. Sweep: `s.stockMu.Lock()` then
          `s.resMu.Lock()`. The doc comments on both methods state their lock order in
          prose — which is proof the authors knew ordering mattered, and proof that prose
          did not carry the constraint. The next person to add, say, `CancelAll` or
          `Transfer` has two documented and contradictory precedents to copy from, and
          whichever they copy, they are 50% likely to deepen the problem. There is no
          place to look that lists the ordering rule; it is distributed across the comments
          of the methods that violate it.
Fix:      Delete resMu. One mutex owns stock and reservations together, because they are
          one invariant — units are either in stock or in a reservation, never both,
          never neither. Two locks cannot protect one invariant; that is what this bug is.
          Make every public method take `s.mu` once at the top and call unexported
          `xxxLocked` helpers underneath. This removes the deadlock, removes the need for
          any ordering rule, and removes the ordering comments. Worth doing now, before
          any other change to this file: it is a small edit and it is a prerequisite for
          fixing everything below.
```

```
[CRITICAL] Errors defined out of existence, Store.Reserve
Cost:     Reserve decrements stock, then performs two fallible remote calls, then records
          the reservation. On failure of either remote call it returns early with the stock
          already gone and no reservation recorded. Those units are now unrecoverable: they
          are not in `stock`, and neither Restock nor Sweep can find them, because both
          work exclusively from the `reservations` map. The inventory silently shrinks every
          time the database or the queue hiccups, and nothing in the system can observe or
          repair it. A reader of Reserve sees three `return err` statements that look like
          ordinary, responsible error propagation; the leak is in what is *not* written.
Evidence: `s.stock[sku] = s.stock[sku] - qty` followed by `if err := s.db.SaveReservation(r);
          err != nil { return err }` with no compensating increment. Plausible change: an
          operator asks "why does the ledger disagree with the warehouse count by 40 units
          a week?" There is no log, no metric, and no record of the lost quantity anywhere.
          The only recovery path is a full recount.
Fix:      Record the reservation in memory in the *same* critical section as the decrement,
          so units are always in exactly one of the two maps and the invariant is total.
          Then do the remote calls, outside the lock, and on failure re-acquire and undo
          both — or better, mark the reservation pending and let Sweep reclaim it, which
          defines the failure out of existence rather than handling it. Also note the
          Publish failure path is almost certainly wrong even with compensation: a queue
          publish should not be able to fail an already-durable reservation. Worth doing
          now; this is silent data loss.
```

```
[CRITICAL] Unknown unknowns, Store.Sweep
Cost:     Sweep invokes the caller-supplied `stale` callback while holding both locks. The
          callback is written by someone at a call site who has no way to know this. If it
          calls any method on the same Store — `s.Available(r.SKU)` is the obvious and
          natural thing to want, to decide whether a reservation is worth keeping — the
          process self-deadlocks on the non-reentrant stockMu. The signature
          `func(*Reservation) bool` actively invites arbitrary logic and communicates no
          restriction whatsoever. This is worse than the ordering bug because it can be
          introduced by a change in a *different package* that never touches this file.
Evidence: `for id, r := range s.reservations { if stale(r) {` sits inside two deferred
          unlocks. A predicate like `func(r *Reservation) bool { return time.Since(r.At) >
          h && s.Available(r.SKU) == 0 }` is a reasonable thing for a handler author to
          write and hangs the process on first call. Additionally the callback receives
          `*Reservation`, a live pointer into the map, under lock — a callback that stores
          or mutates it escapes the lock's protection entirely, and nothing says it may not.
Fix:      Snapshot under lock, evaluate outside it, re-acquire and apply — checking each
          reservation is still present and unchanged before returning its stock. Pass
          `Reservation` by value, not by pointer, so the callback cannot reach back in.
          Worth doing now, and the value-copy part is nearly free.
```

```
[CRITICAL] State and coupling, Store.Reserve (check-then-act)
Cost:     `s.Available(sku)` acquires and *releases* stockMu, then the decrement acquires it
          again. Between those two acquisitions any number of concurrent Reserves can pass
          the same check. The result is oversell and negative stock — and because
          `Available` returns a plain int with no indication it is a stale snapshot, no
          caller can defend against this either. The comment on `Available` says "reports
          the current stock level," which is true for approximately zero nanoseconds.
Evidence: N handlers calling Reserve("a", "sku", 1) against a stock of 1 can all observe
          1 and all decrement, ending at 1-N. Nothing anywhere clamps at zero or reports
          the condition, so the negative value then propagates into Restock and Sweep
          arithmetic and into whatever reads Available for display.
Fix:      Fold the check and the decrement into a single critical section — with one mutex
          (finding 1) this is four lines and the race is gone. Separately, consider whether
          `Available` should be exported at all: as a public read it is a trap, since its
          only correct use is display, and its obvious use is exactly the check-then-act
          above. If it must stay, its comment should say the value is advisory and must not
          be used to gate a Reserve. Worth doing now.
```

```
[MAJOR] Incremental accumulation, Store.ReserveWithRetry
Cost:     This is the clearest example in the file of one defensible increment making the
          system worse. It retries a call that is not idempotent and not safely repeatable.
          Combined with the Reserve failure path above, five attempts against a flaky
          database decrement stock five times and record nothing, multiplying the silent
          loss by five. Even on the success path, retrying with the same orderID overwrites
          `s.reservations[orderID]`, orphaning the earlier decrement permanently. It also
          spins on ErrOutOfStock — a condition that will never change within a tight
          five-iteration loop with no delay — burning CPU to produce the same answer.
Evidence: `for i := 0; i < 5; i++ { lastErr = s.Reserve(...) }` with no error
          classification, no backoff, and no idempotency key check inside Reserve. The
          method's doc says "retries a reservation until it succeeds," which describes an
          intent the body does not implement (it gives up after five) and which is unsafe
          for the operation it wraps.
Fix:      Make Reserve idempotent on orderID first — an existing reservation for the same
          orderID and SKU returns success without touching stock. That single change makes
          retry safe and makes this whole class of bug impossible rather than handled.
          Then retry only classified-transient errors, with backoff, and never
          ErrOutOfStock. If idempotency is not added, this method should be deleted rather
          than fixed: it is a loud amplifier attached to a quiet bug. Worth doing now.
```

```
[MAJOR] State and coupling, Counters.Add
Cost:     Add reads through `c.get` (which takes and releases the lock), then takes the lock
          again to write the value it computed while unlocked. Concurrent Adds lose updates.
          The counter is described as "for reporting," which is precisely why this will
          survive for years: the numbers are merely wrong, never obviously broken, and
          nobody can tell a lost increment from a genuine one. Anyone reading Add sees a
          mutex, sees a lock around each access, and reasonably concludes it is safe.
Evidence: `current := c.get(sku)` — lock/unlock — then `c.mu.Lock(); c.totals[sku] =
          current + qty`. Two threads adding 1 to a total of 5 can both read 5 and both
          write 6.
Fix:      One critical section: lock, `c.totals[sku] += qty`, unlock. Delete `get`, or keep
          it only as an unexported read used by an exported `Total`. Trivial, do it now.
          The general lesson applies to Reserve too: a read-modify-write that releases the
          lock in the middle is not synchronised, and this file does it twice.
```

```
[MAJOR] Module depth, Store as a whole
Cost:     Store is shallow relative to what it demands. To use it correctly a caller must
          know: that Available must not gate Reserve; that Reserve may consume stock and
          still return an error; that Restock returns nil for an order that does not exist;
          that a Sweep callback must not touch the Store; that Restock and Sweep must not
          be called concurrently. Not one of these facts is visible from the interface, and
          three of them are not written down anywhere at all. The interface saves the caller
          almost nothing while requiring them to have read the implementation — which is the
          definition of an absent abstraction.
Evidence: Every finding above is a fact a caller must know but cannot see. Concretely: a new
          handler author writing "reserve, and if it fails show out-of-stock" writes the
          obvious three lines and introduces a stock leak, and no reviewer reading their
          diff would catch it, because the bug is not in their diff.
Fix:      Pull the complexity downward. Reserve should be the single entry point that
          atomically validates, decrements, records, persists, and compensates — returning
          only ErrOutOfStock or a genuine infrastructure error, with the guarantee that a
          non-nil error means nothing changed. That one guarantee eliminates most of the
          list above. This is the same work as findings 1, 2 and 4, not extra work.
```

```
[MAJOR] State and coupling, Store has no constructor
Cost:     `stock` and `reservations` are nil in the zero value. Reading through a nil map
          works, so `Available` on an unconstructed Store returns 0 quite happily; the
          first write panics. `db` and `queue` are unexported with no way for another
          package to set them. So the type cannot be constructed correctly from outside,
          and can be constructed incorrectly from inside, with the failure deferred to the
          first write at runtime.
Evidence: `var s Store; s.Available("x")` → 0. `s.Reserve("o","x",1)` → panic: assignment
          to entry in nil map, after the Available check has already passed.
Fix:      `func NewStore(db Database, q Publisher) *Store` that initialises both maps.
          Cheap, and it makes the illegal state unrepresentable rather than checked.
```

```
[MINOR] Information hiding, Store.Restock
Cost:     Two distinct problems share one return value. An unknown orderID returns nil,
          identical to a successful restock, so a caller cannot distinguish "already
          restocked," "never existed," and "restocked just now" — which matters exactly when
          a retry or a double-cancel is in flight. Separately, the in-memory delete happens
          before `s.db.DeleteReservation`, and its error is returned after the memory has
          already been mutated: on failure, memory and database disagree, permanently, with
          no reconciliation path. This is the same shape as the Reserve bug, in a second
          place, which is what makes it a pattern rather than an oversight.
Evidence: `if !ok { return nil }`, and `delete(s.reservations, orderID); return
          s.db.DeleteReservation(orderID)`. After a failed delete, the reservation is gone
          from memory but present in the database; the next process restart that loads from
          the database resurrects a reservation whose stock has already been returned,
          double-counting it.
Fix:      Decide deliberately whether Restock is idempotent (then document that nil means
          "no reservation outstanding, either now or before") and order the durable write
          before the in-memory mutation, or use the same pending-state approach as Reserve.
          Worth doing as part of the Reserve fix, since it is the same decision.
```

```
[NOTE] Obscurity, TotalUnits
Cost:     Dereferences `r.Qty` without a nil check on a `[]*Reservation`. The comment "Pure
          helper with no shared state" is accurate and useful, but the pointer element type
          admits a nil that panics.
Fix:      Take `[]Reservation`, consistent with the value-copy suggested for Sweep. This is
          the one function in the file that is genuinely well designed — deep enough,
          honest about itself, no state — and it costs nothing to make it total.
```

---

```
Trajectory:  Worse, and accelerating. The file shows three layers of accretion: a core
             Reserve/Restock pair, a Sweep added later with its own lock order, and a
             ReserveWithRetry wrapper added later still that papers over failures the
             design creates. Each was individually reasonable. Together they have produced
             a type with a latent deadlock, two lost-update races, and a silent stock leak,
             none of which is visible from any single method — and, critically, the two
             ordering comments show that the accumulated constraints have already outgrown
             what the code can express. The next method added to this type will have to
             choose a lock order from contradictory precedent and will have no way to know
             about the callback reentrancy rule. The next change is harder than this one.

Accept:      The Database and Publisher interfaces are the right shape — narrow, two and
             one methods, hiding the storage and transport decisions completely. Keep them.
             The split between an in-memory ledger and durable storage is essential
             complexity, not added; the failure modes between them are inherent and must be
             designed for, not designed away. TotalUnits is fine as it is. `ErrOutOfStock`
             as a single sentinel is the right size of error vocabulary. The two-mutex
             structure was a defensible attempt at reducing contention; it is wrong here
             only because the two maps share one invariant, and I would not raise it at all
             if they did not.

Highest-leverage next steps:
1. Collapse stockMu and resMu into a single mutex, with unexported *Locked helpers. This
   deletes the deadlock, the ordering rule, the ordering comments, and the check-then-act
   race in one edit, and it is a precondition for everything else.
2. Make Reserve atomic and all-or-nothing: decrement and record in one critical section,
   remote calls outside it, compensate or mark pending on failure. Guarantee that a
   non-nil error means nothing changed, and say so in the doc comment.
3. Make Reserve idempotent on orderID, then either fix ReserveWithRetry to classify errors
   and back off, or delete it.
4. Fix Counters.Add to a single locked read-modify-write, and snapshot Sweep's callback
   evaluation outside the locks with Reservation passed by value.
5. Add NewStore, and write the concurrency test that fails on today's code: N goroutines
   reserving against a stock of 1, plus Restock and Sweep in parallel, under -race. The
   absence of that test is why all of this is still here.
```
