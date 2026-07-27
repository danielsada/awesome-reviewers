# safety-critical-certification-review.md

Fixture: `inventory.go`  
Elapsed: 198s

---

# Safety Critical Certification Review — `inventory.go`

```
Component:              package inventory — Store (stock ledger + reservation ledger),
                        Counters, TotalUnits. Shared, concurrently accessed by many
                        request handlers in one process.

Consequence of failure: Three distinct outcomes, ranked:
                        (1) Process-wide availability loss — a two-lock cycle between
                            Restock and Sweep hangs every handler goroutine that touches
                            Store. Reaches every user of the service, not just the order
                            involved.
                        (2) Permanent financial and contractual loss — overselling
                            (stock committed twice), stock inflation (units created that
                            do not exist), and stock leak (units destroyed). Reaches
                            customers, fulfilment, and the books. Money is the unit of
                            damage, and the corruption is silent and cumulative.
                        (3) Ledger divergence between memory and the durable store —
                            orphaned reservations that no code path can ever clear.
                        No path to physical injury. This is not flight software.

Assurance level applied: High-integrity, non-hazardous. Concretely, I demand for this
                        component: written and testable requirements including the
                        concurrency invariant; requirements-based tests with normal-range,
                        boundary, and robustness cases; decision coverage with every gap
                        resolved into one of the four categories; race-detector evidence;
                        demonstrated (not asserted) lock-ordering discipline; bounded
                        waiting on every external call; and independent review of the
                        concurrency design. I do not demand independent-condition
                        coverage of every compound decision, formal proof of the locking
                        protocol, or an independent second implementation — the
                        consequence is money and uptime, not life, and that rigor would
                        be spent where it is not bought.
                        Where a demand below exceeds "ordinary careful Go", I justify it
                        in the finding.

Evidence available:     The source file. Doc comments on each exported symbol. Two
                        comments that explicitly state lock-acquisition order. Nothing
                        else was supplied.

Evidence absent:        Requirements of any kind. Any statement of the ledger invariant.
                        Any trace from behavior to requirement. Any test case. Any
                        coverage measurement. Any race-detector run. Any review record.
                        Any version identity for the artifact or its evidence. Any
                        constructor establishing the type's initialization contract. Any
                        contract on Database or Publisher (latency, blocking, idempotency,
                        error taxonomy). Any coding standard governing lock ordering, and
                        any tooling enforcing one.
```

---

## Findings

```
[CRITICAL] 8. Isolation and coupling / 9. Determinism — Restock and Sweep, lock ordering
Gap:      Restock acquires resMu then stockMu. Sweep acquires stockMu then resMu. This is
          a textbook lock-order inversion (an AB-BA cycle). Both comments state their
          order plainly, so the contradiction is visible in the source and was still
          shipped. There is no written lock-ordering rule for the package and nothing
          enforces one.
Hazard:   A Restock concurrent with a Sweep deadlocks both goroutines permanently. Both
          locks are then held forever, so every subsequent Available, Reserve, Restock and
          Sweep blocks too. The failure is not degradation, it is total and unrecoverable
          seizure of the inventory subsystem, reaching every request handler in the
          process. It requires no unusual input — only the concurrency the component is
          specified to operate under.
Evidence: The two doc comments establish the orders and therefore establish the cycle.
          Nothing establishes that the two functions are mutually excluded by some outer
          protocol; the problem statement asserts the opposite.
Fix:      Write the lock-ordering standard (dimension 12) and enforce it: for this data
          the correct answer is one mutex covering both maps, because stock and
          reservations are two halves of a single invariant (see [CRITICAL] below) and
          splitting them buys no measurable concurrency. If two locks are retained,
          declare a total order, make every acquisition follow it, and add a test that
          runs Restock and Sweep concurrently under `go test -race` with a deadlock
          watchdog. Requirement to write: "No two lock acquisitions in this package may
          occur in an order other than <declared order>."
```

```
[CRITICAL] 1./4. Requirements and robustness — Reserve, check-then-act on stock
Gap:      Reserve calls s.Available(sku), which takes stockMu, reads, and releases it.
          The lock is then re-acquired to perform the decrement. The check and the act are
          not atomic. Between them any number of other Reserve calls may pass the same
          check against the same stock.
Hazard:   Overselling. N concurrent Reserve calls for the last unit all observe
          Available >= qty and all decrement, driving stock negative and committing the
          business to fulfil orders it cannot fulfil. Stock silently goes negative and
          stays negative — nothing checks for or reports the violated floor, so the defect
          accumulates invisibly. This is the component's single most important obligation
          and it is unmet.
Evidence: The code path is unambiguous. There is no requirement stating that stock must
          never go negative, no assertion enforcing it, and no test exercising concurrent
          reservation of the last unit.
Fix:      Write the requirement: "Under any interleaving of concurrent operations,
          stock[sku] shall never be negative, and Reserve shall return ErrOutOfStock
          rather than reduce stock below zero." Then implement the check and decrement
          under a single held lock (do not call the locking accessor from inside the
          critical section). Add a requirements-based test: K goroutines reserving 1 unit
          against a stock of N, asserting exactly N successes and K-N ErrOutOfStock, run
          under -race.
```

```
[CRITICAL] 4. Robustness — Reserve, no validation of qty
Gap:      qty is never validated. A negative qty passes the Available check trivially
          (any stock >= a negative number), and `stock[sku] - qty` then *increases* stock.
          A zero qty creates a reservation that reserves nothing and occupies the orderID
          slot. An unknown sku is silently treated as stock zero rather than as an error.
Hazard:   Stock inflation: units that do not physically exist are created in the ledger by
          an input the API accepts without complaint. Downstream this authorizes sales
          that cannot be fulfilled, and the discrepancy surfaces only at the warehouse. If
          qty reaches this function from any request-derived value, this is also a
          direct fraud and abuse vector. What the software does with input it forbids is
          itself a requirement, and here neither the prohibition nor the behavior exists.
Evidence: No guard in the source. No requirement stating the valid domain of qty. No test
          supplies an invalid value — no test supplies any value.
Fix:      Write the input-domain requirement ("qty shall be an integer >= 1; Reserve shall
          reject any other value with ErrInvalidQty and shall not modify any state") and
          the unknown-SKU requirement. Implement the guard before any mutation. Add
          robustness cases at and just past every boundary: qty = MinInt, -1, 0, 1, and
          a value exceeding available stock.
```

```
[CRITICAL] 8. Isolation and coupling — Sweep, untrusted callback under two held locks
Gap:      Sweep invokes the caller-supplied `stale` function while holding both stockMu
          and resMu, and passes it a live *Reservation pointer that other code paths
          mutate. The callback is arbitrary code from outside the package: it may block on
          I/O, take locks of its own, panic, run for an unbounded time, call back into
          Store (self-deadlock on non-reentrant mutexes), or mutate r.Qty and r.SKU.
Hazard:   The critical path's latency and liveness are inherited from an unknown,
          unreviewed, lower-assurance component — exactly the coupling that voids rigor
          spent elsewhere. A slow callback stalls all inventory operations process-wide.
          A callback that touches Store deadlocks. A callback that mutates r.Qty between
          the `stale(r)` call and the `+ r.Qty` addition corrupts the stock count. A panic
          in the callback unwinds through the deferred unlocks leaving the ledger
          half-swept, with some reservations deleted and their stock returned and others
          not, and no record of where it stopped.
Evidence: The signature `stale func(*Reservation) bool` and its call site inside the
          locked region. No documented contract on the callback whatsoever.
Fix:      Snapshot the candidate set (by value, not by pointer) under lock, release the
          locks, evaluate `stale` outside them, then re-acquire and apply the deletions
          after re-validating each reservation still exists unchanged. Pass Reservation by
          value or a defensive copy. Document the callback contract as a derived
          requirement: must not block, must not call back into Store, must be pure. Test
          with a callback that panics, one that blocks, and one that mutates its argument.
```

```
[MAJOR] 1./8. Requirements and coupling — the ledger invariant is unstated and unenforceable
Gap:      The component's real invariant is that for every SKU, stock[sku] plus the sum of
          Qty over all outstanding reservations for that SKU equals the physical on-hand
          count. That invariant spans both maps. The design places the two maps under two
          independent mutexes, which makes it structurally impossible to observe or
          maintain them atomically outside of Sweep. Reserve mutates stock and
          reservations in two separate critical sections with two external I/O calls in
          between.
Hazard:   Every other stock defect in this review is a symptom of this one. There is a
          real window in every Reserve where stock has been decremented and no
          reservation exists to account for the missing units; a concurrent Sweep or an
          audit reading both maps sees a ledger that does not balance and cannot tell a
          transient from a corruption. The invariant is not merely unverified, it is
          unrepresentable.
Evidence: The two-mutex structure. The doc comment claims Store "coordinates stock levels
          and outstanding reservations"; nothing in the code coordinates them.
Fix:      Write the invariant as the component's top-level requirement. Protect both maps
          with one lock, or introduce an explicit two-phase reservation state so the
          intermediate condition is a defined state rather than an unaccounted gap. Add an
          invariant-check helper and assert it in every concurrency test after quiescence.
```

```
[MAJOR] 3. Derived requirements — Reserve, no compensation on partial failure
Gap:      Reserve decrements stock, then calls db.SaveReservation, then queue.Publish,
          then records the in-memory reservation. Any of the two external calls may fail.
          On failure Reserve returns the error and leaves the decrement in place with no
          in-memory reservation recorded.
Hazard:   Stock leak. The units are gone from Available and no reservation exists that
          Restock or Sweep could ever find, because both key off the reservations map.
          The loss is permanent and silent, and it compounds with every failure of a
          downstream dependency — precisely when the system is already degraded. In the
          Publish-fails case the durable store also holds a reservation row the in-memory
          map does not, so the two ledgers disagree and no code reconciles them.
Evidence: The unbalanced early returns. No compensating action, no defer-based rollback,
          no outbox or transactional pattern. No test injects a failing Database or
          Publisher.
Fix:      Decide and record the failure semantics as an explicit requirement: either
          Reserve is atomic (restore stock on any downstream failure, ideally by recording
          the reservation in memory first and unwinding on error) or it is not, in which
          case the compensating reconciliation path must exist and be tested. Add fault
          injection tests for each failure point, asserting the invariant holds after the
          error return.
```

```
[MAJOR] 3./9. Derived requirements and bounds — ReserveWithRetry
Gap:      Three distinct defects. (a) It retries on *every* error, including ErrOutOfStock,
          which is a terminal business outcome, and including invalid-input errors. (b)
          Because Reserve is not atomic, each retry that fails after the decrement
          decrements again — five attempts can remove up to 5*qty units while reporting a
          single failure. (c) The retry count 5 is a magic constant with no recorded
          reasoning, there is no delay or backoff between attempts, and no idempotency key
          protects against the same orderID being reserved twice.
Hazard:   A downstream outage converts each order into a fivefold stock deduction — the
          retry amplifies the leak from the finding above by 5x, and hammers a failing
          dependency with a tight spin loop, deepening the outage it is reacting to. On
          the ErrOutOfStock path it burns four pointless attempts under lock contention to
          return the answer it already had. The doc comment "retries until it succeeds" is
          false in both directions: it does not retry indefinitely, and it can "succeed"
          only after having corrupted stock.
Evidence: The loop body. No classification of errors as retryable. No justification for 5,
          for the absence of backoff, or for the absence of a context/deadline.
Fix:      Record the retry policy as a derived requirement with its rationale: which error
          classes are retryable, the attempt bound and why that number, the backoff
          schedule, the overall deadline, and the idempotency guarantee. Return terminal
          errors immediately. Make Reserve idempotent per orderID before any retry wrapper
          is permitted to exist. Test: retry with a Database that fails N times then
          succeeds, asserting exactly one net stock deduction.
```

```
[MAJOR] 8. Data coupling — duplicate orderID silently overwrites a live reservation
Gap:      Reserve executes `s.reservations[orderID] = r` unconditionally. If a reservation
          already exists for that orderID, the prior *Reservation is discarded.
Hazard:   The stock for the discarded reservation was already deducted and can now never
          be returned — Restock and Sweep will only ever see the replacement. Permanent,
          silent stock destruction triggered by an ordinary duplicate request, a client
          retry, or the ReserveWithRetry loop above. No error is returned; the caller is
          told the operation succeeded.
Evidence: The unguarded map assignment. No requirement stating whether orderID is unique
          or what Reserve must do on a repeat.
Fix:      Write the uniqueness requirement and the required behavior on collision (reject
          with ErrDuplicateOrder, or return the existing reservation idempotently — pick
          one and state it). Guard the assignment. Test the duplicate-orderID case
          explicitly, and assert the invariant afterwards.
```

```
[MAJOR] 8./9. Coupling and bounds — unbounded blocking on Database and Publisher
Gap:      Neither interface takes a context. No call has a timeout, deadline, or
          cancellation path. Restock calls db.DeleteReservation *while holding resMu*.
          Neither interface documents whether it blocks, retries internally, or is
          idempotent.
Hazard:   A slow or hung database makes every Restock hold resMu for the duration, which
          blocks Reserve's final phase and blocks Sweep entirely, converting a dependency's
          latency into a package-wide stall — the critical path's liveness is owned by a
          third-party component with no bound on it. Anything unbounded finds its bound at
          the worst moment; here that is a database incident, when order volume and retry
          traffic are already elevated.
Evidence: The interface definitions and the call site inside Restock's deferred-unlock
          region. No timing or capacity requirement is stated anywhere.
Fix:      Add context.Context to both interfaces and to the exported Store methods; state
          the deadline as a requirement with its rationale. Move all I/O out of every
          locked region. Measure the worst-case hold time for each lock and test at the
          bound with a deliberately slow fake.
```

```
[MAJOR] 8. Data coupling — live *Reservation pointers escape the lock
Gap:      The same *Reservation is stored in the map, handed to db.SaveReservation, handed
          to queue.Publish as `any`, and handed to the Sweep callback. Any of those may
          retain the pointer and read or write it later, outside resMu.
Hazard:   Unsynchronized concurrent access to Reservation fields — a data race with
          undefined behavior, not merely a stale read. A Publisher that serializes
          asynchronously may observe a Qty mutated by someone else, publishing a message
          that describes a reservation that never existed. Nobody can enumerate the
          writers, because the boundary passes ownership without saying so.
Evidence: The pointer is shared across four boundaries with no documented ownership rule
          and no copy at any of them.
Fix:      State the ownership rule as a derived requirement. Pass copies across every
          boundary, or make Reservation immutable after construction and say so. Run the
          concurrency suite under -race, which is the cheapest available evidence here and
          currently is not being collected at all.
```

```
[MAJOR] 4. Robustness — Restock, ordering of durable and in-memory deletion
Gap:      Restock increments stock and deletes the in-memory reservation, and only then
          calls db.DeleteReservation, returning its error. If the database call fails, the
          in-memory state is already committed.
Hazard:   The durable store retains a reservation row that no longer exists in memory. A
          retry of Restock takes the `!ok` branch and returns nil — success — so the
          orphaned row is never cleaned up by any reachable path, and the caller is told
          the problem is resolved. Worse, a naive caller that retries on the returned error
          gets a false success, and the stock increment is not repeated only by luck of the
          early return. The system announces a failure once and then permanently denies it.
Evidence: The statement ordering and the unconditional `return nil` on the not-found path.
          No requirement defines Restock's atomicity or its idempotency.
Fix:      Define and record the required ordering and atomicity. Perform the durable
          delete first, or record the compensating cleanup path. Distinguish "no such
          reservation" from "already restocked" in the return. Test the DB-failure case
          and then assert a subsequent Restock still converges the two ledgers.
```

```
[MAJOR] 4. Requirements-based testing — Counters.Add is not atomic
Gap:      Add calls c.get(sku), which takes and releases c.mu, then re-acquires c.mu and
          writes `current + qty`. The read-modify-write spans two separate critical
          sections. This is the identical check-then-act defect as Reserve, in a second
          location, which indicates the pattern is not understood rather than overlooked.
Hazard:   Lost updates under concurrency. Reported per-SKU totals silently undercount, and
          the amount of the undercount scales with contention, so the numbers are least
          trustworthy exactly when volume is highest. Consequence is reporting-grade
          rather than ledger-grade — hence Major and not Critical — but the figures are
          presented as authoritative and nothing signals their unreliability.
Evidence: The two-phase locking in Add. The doc comment claims it "increments the running
          total", which is untrue under the concurrency this package is specified for.
Fix:      Perform the read and write in one critical section, or use atomic types. Add a
          concurrent test: N goroutines each adding 1, asserting the total is exactly N,
          under -race.
```

```
[MAJOR] 12. Conformance — no constructor, nil maps, uninitializable-by-accident type
Gap:      Store and Counters have unexported map fields and no New* function. A
          zero-valued Store or Counters is syntactically valid and compiles, and any write
          to its nil map panics. Nothing in the type or its documentation states the
          initialization contract, and nothing enforces it.
Hazard:   A panic on first write in a request handler. If unrecovered, the process dies,
          taking every in-flight order with it; if recovered per-request, the caller sees
          an opaque failure. The failure mode is loud and early, which is why this is Major
          rather than Critical, but the invariant "these maps are non-nil" is currently
          held only in the memory of whoever writes the construction site.
Evidence: The struct definitions. No constructor, no lazy initialization, no documented
          contract.
Fix:      Add NewStore(db Database, q Publisher) *Store and NewCounters(), initializing
          both maps and the dependencies. Test that the constructor's product satisfies
          the invariant, and consider making the zero value unusable by construction.
```

```
[MAJOR] 1./2./4./5. Requirements, traceability, testing, coverage — no evidence exists
Gap:      There are no requirements, so no behavior in this file traces to anything. There
          is no test suite, so nothing is verified. There is no coverage measurement, so
          nothing is known about what any future tests reach. Every line of this component
          is, in the strict sense, unintended function: it does something nobody wrote
          down, nobody independently reviewed against a criterion, and no test targets.
Hazard:   None of the defects above would have been caught, and none of the fixes above
          can be shown to work. More importantly, the correctness of the *fixes* will be
          unevidenced too: a repaired Reserve with no concurrent test is exactly as
          unsubstantiated as the broken one, and looks the same in review.
Evidence: The doc comments describe intent in prose, which is the closest thing to a
          requirement present. They are not testable as written and, as noted under
          Disproven, several of them are false — which is itself instructive: prose that
          nobody tests drifts away from the code and nothing notices.
Fix:      Write the requirement set: the ledger invariant, the domain and failure
          behavior of each exported function, the concurrency contract, the lock ordering,
          the retry policy, and the callback contract. Build the test suite from those
          requirements — not from this implementation, whose behavior is wrong and would
          be baked in by any test written by reading it. Then measure decision coverage and
          resolve each gap into one of the four categories. Every concurrency test runs
          under -race in CI, and -race in CI is the single highest-value artifact this
          package can acquire.
```

```
[MAJOR] 10. Configuration management — no version identity for any claim
Gap:      No version, baseline, or build identity accompanies the artifact; there is no
          record of what has been reviewed or tested, and the Database and Publisher
          implementations behind the interfaces are unidentified and unversioned.
Hazard:   Any statement made about this component — including this review — cannot be
          attached to a specific artifact, so it cannot be known later whether it still
          applies. When the fixes above land, nothing will record which previously
          examined behavior they invalidate.
Evidence: The file alone was supplied, with no baseline reference.
Fix:      Place requirements, code, tests, results, and review records under one
          identified baseline. Pin dependency and toolchain versions. Record, for each
          change, what was re-verified and what evidence it invalidated.
```

```
[MINOR] 7. Independence of verification — no review record, no criteria
Gap:      There is no evidence that anyone other than the author has examined this
          concurrency design, and no written criteria against which such a review would be
          conducted. The lock-order inversion is visible in two adjacent doc comments,
          which is strong circumstantial evidence that no independent reader with a
          concurrency checklist has ever passed over this file.
Hazard:   Concurrency defects are precisely the class the author cannot find, because the
          same mental model that produced the interleaving bug produces the test that
          misses it. Left as-is, the fixes above get reviewed to the same standard that
          approved the original.
Evidence: Absence of records; the surviving inversion.
Fix:      Write concurrency review criteria (lock ordering, I/O under locks, check-then-act,
          callback contracts, pointer escape) and require a second reader against them for
          changes to this package, recording what was examined.
```

```
[MINOR] 3. Derived requirements — unjustified constants and untyped payload
Gap:      Retry bound 5; topic string "reservations" as a bare literal; Publish payload
          typed `any`, so the wire contract between Store and every consumer is invisible
          to the compiler and to the reader.
Hazard:   The retry bound governs failure amplification and is unreasoned. The `any`
          payload means a change to Reservation's shape silently changes the published
          message with no compile-time signal to consumers.
Evidence: The literals and the signature.
Fix:      Name the constants with their rationale recorded. Define an explicit published
          message type and state its compatibility rules.
```

```
[MINOR] 1./8. Requirements — Available is a TOCTOU-inviting API
Gap:      Available returns a value that is stale the instant the lock is released. Its
          doc comment says it "reports the current stock level", inviting exactly the
          check-then-act misuse that Reserve itself commits.
Hazard:   Every present and future caller is led into the same defect. The API's shape is
          the reason the Critical finding above exists.
Evidence: Reserve's own misuse of it is the proof of the hazard.
Fix:      Document it as advisory-only and non-authoritative for decisions, and provide the
          atomic operation callers actually need. Never call it from inside the package.
```

```
[MINOR] 4. Robustness — TotalUnits contract unstated
Gap:      Dereferences each element with no nil check and sums into an int with no
          overflow consideration. Its contract (may the slice contain nil? may it be nil?)
          is unwritten.
Hazard:   Panic on a nil element. Low consequence given a well-formed caller, but the
          caller's obligation is nowhere stated, so "well-formed" is unenforced.
Evidence: The loop body; the doc comment states no precondition.
Fix:      State the precondition or handle nil. One boundary test each: nil slice, empty
          slice, nil element.
```

```
[NOTE] 6. Dead and deactivated code
Gap:      No dead or deactivated code, no debug hooks, and no bypass paths were found in
          the delivered file. Recorded so the absence is on the record rather than
          silently assumed.
Evidence: Every function is reachable from the exported surface. This is a genuine
          positive, established by reading the whole file.
Fix:      None.
```

```
[NOTE] 11. Trust in tools
Gap:      No toolchain evidence was supplied: no linter, no vet configuration, no
          race-detector usage, no pinned versions. Go's race detector is the one tool that
          would have found several findings above mechanically, and there is no indication
          it has been run.
Evidence: Absence.
Fix:      Pin the toolchain; run `go vet` and `go test -race` in CI as gating checks;
          record what each tool does and does not detect (notably, the race detector finds
          only races that actually occur in the executed interleavings — its silence is
          not proof of absence, and the deadlock in particular it will not find at all).
```

---

## Closing

```
Substantiated (verified against the source I examined):
  - Restock and Sweep acquire the two mutexes in opposite orders; the cycle is real.
  - Reserve's stock check and stock decrement are in separate critical sections.
  - Reserve does not validate qty; a negative qty increases stock.
  - Reserve leaves stock decremented with no reservation recorded on any downstream error.
  - Reserve unconditionally overwrites an existing reservation for the same orderID.
  - ReserveWithRetry retries all errors including terminal ones, up to 5 times, with no
    delay and no idempotency.
  - Restock holds resMu across a database call and commits memory state before durable state.
  - Sweep invokes an arbitrary caller-supplied function while holding both locks.
  - Counters.Add performs a read-modify-write across two separate lock acquisitions.
  - Neither Store nor Counters has a constructor; both zero values panic on first write.
  - No context, deadline, or cancellation exists on any external call.
  - No dead or deactivated code is present.

Unsubstantiated (may well be true; no evidence either way was available to me):
  - That any of this has ever been executed under the race detector.
  - That Database and Publisher implementations are idempotent, bounded in latency, or
    safe for concurrent use — the interfaces state none of this and I saw no implementation.
  - That callers of Reserve pass only positive qty, or that qty is not request-derived.
  - That the deadlock has not already occurred in production and been misattributed to
    something else.
  - That stock values are currently non-negative anywhere this has run.
  - That anyone other than the author has reviewed this file.
  - That the intended behavior in every case above is what I inferred from the doc comments.
    I am reviewing against inferred intent, which is itself the top finding.

Disproven (claims made in the artifact that the code contradicts):
  - "Store coordinates stock levels and outstanding reservations." The two maps are under
    independent locks and are mutated in separate critical sections; nothing coordinates
    them, and the balance invariant is unrepresentable.
  - "ReserveWithRetry retries a reservation until it succeeds." It retries at most five
    times, may never succeed, and each failed attempt can deduct stock again.
  - "Restock ... clears any reservation for the order" — only from memory reliably; the
    durable record may survive, and no later call will remove it.
  - "Add increments the running total for a SKU." Concurrent Adds lose updates.
  - "TotalUnits sums a reservation slice. Pure helper with no shared state." The slice
    holds pointers to Reservations that other code paths mutate under resMu, which this
    function does not hold. It reads shared mutable state without synchronization.
  - The two lock-order comments, taken together, disprove any claim that this package's
    locking is safe. They are the clearest evidence in the file, and they document the bug.

Highest-leverage next steps:
  1. Collapse stockMu and resMu into a single mutex covering both maps. This eliminates the
     deadlock outright, makes the ledger invariant representable, and costs concurrency
     that was never measured to be needed. Everything else gets easier afterwards.
  2. Make Reserve atomic under that one lock: validate qty, check stock, decrement, and
     record the reservation as one indivisible step, with the external I/O moved outside
     the critical section and a defined compensation path on its failure.
  3. Write down the ledger invariant and the per-function contracts (domain of qty, orderID
     uniqueness, failure semantics, callback contract, lock ordering) as testable
     requirements. Nothing after this point can be evidenced without them.
  4. Turn on `go test -race` in CI and add requirements-derived concurrency tests: the
     last-unit oversell test, the concurrent Restock/Sweep deadlock watchdog, the
     lost-update test for Counters, and fault injection on Database and Publisher. Derive
     the expected values from the requirements in step 3, never from this implementation.
  5. Fix Counters.Add, add constructors for both types, and hoist the callback in Sweep
     out of the locked region.
  6. Measure decision coverage once tests exist, and resolve every gap explicitly into
     missing test, missing requirement, dead, or deactivated.
```
