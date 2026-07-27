# operational-resilience-review.md

Fixture: `inventory.go`  
Elapsed: 147s

---

```
Component:      inventory.Store — in-process stock ledger and reservation registry, shared by many
                concurrent request handlers (Reserve, Restock, Sweep, Available), plus Counters.
Dependencies:   Database (SaveReservation, DeleteReservation) — critical, synchronous, on the write
                path; Publisher (Publish "reservations") — treated as critical, almost certainly
                meant to be optional; the caller-supplied `stale` callback in Sweep — an unbounded,
                unowned dependency invoked under two locks; process memory for two unbounded maps.
Blast radius:   Every request handler in the process. The locks are process-global and per-Store,
                not per-SKU or per-tenant, so any stall or deadlock stops all inventory traffic for
                all SKUs and all customers. Corruption is worse than downtime here: stock is money.
Target:         None stated. No latency budget, no context/deadline plumbing, no availability
                objective, no metrics. Every number below is therefore a recommendation, not a
                measurement.
```

---

```
[CRITICAL] 5. Isolation and blast radius, inventory.go: Restock vs Sweep (lock ordering)
Fault:        Restock takes resMu then stockMu. Sweep takes stockMu then resMu. Both are documented
              as doing so, in comments, in opposite orders. A Restock and a Sweep overlapping — the
              problem statement says they can — is not a rare interleaving; it is the normal case
              under load.
Propagation:  Classic ABBA deadlock. Restock holds resMu waiting for stockMu; Sweep holds stockMu
              waiting for resMu. Neither ever yields; Go mutexes have no timeout and no deadlock
              detection. Both locks are now permanently held. Available blocks. Reserve blocks at
              its decrement and at its map insert. Every handler goroutine that touches inventory
              parks forever, holding its request, its connection, and whatever the caller upstream
              is waiting on. The goroutine count climbs until the process OOMs or the load balancer
              declares it dead — assuming the health check touches inventory at all, which nothing
              here suggests it does.
Outcome:      Total, permanent loss of inventory function in that process. Zero self-healing: the
              deadlock cannot break, and the only exit is killing the process. In-flight reservations
              in the window between stock decrement and map insert are lost, leaking stock.
Fix:          Impose one global lock order and state it in the type doc: stockMu is always acquired
              before resMu, never the reverse; invert Restock to match Sweep. Better, given that
              stock and reservations are one invariant and are never usefully locked independently:
              collapse to a single sync.Mutex guarding both maps, and hold it only for pure in-memory
              work. Exercise it with `go test -race` running Reserve/Restock/Sweep concurrently on
              overlapping SKUs, plus a long soak; add a CI lock-order assertion or a `go vet`-style
              check so the ordering cannot silently regress.
```

```
[CRITICAL] 2. Timeouts / 5. Isolation, inventory.go: Restock — s.db.DeleteReservation under resMu
Fault:        The database becomes slow rather than failing: a lock wait, a failover, a saturated
              connection pool, thirty seconds with no error returned. This is the ordinary failure
              mode of a database, not an exotic one.
Propagation:  `defer s.resMu.Unlock()` means the reservation lock is held across the entire remote
              call. One slow DeleteReservation stalls every other Restock, every Sweep, and the map
              insert at the end of every Reserve. The remote latency is converted directly into a
              local lock hold, and the lock is the one resource every code path needs. Callers queue
              on resMu with no bound and no timeout — sync.Mutex cannot be acquired with a deadline —
              so the queue is unbounded and the wait is unbounded.
Outcome:      A degraded dependency becomes a fully unavailable inventory service. Latency grows
              without limit rather than the system rejecting work. It recovers only if and when the
              database recovers, and the backlog of queued goroutines then stampedes.
Fix:          Never call across a boundary while holding a lock. Mutate the maps under the lock,
              release it, then perform the DB call. Add `context.Context` to every Database and
              Publisher method and give each call a deadline derived from the inbound request
              deadline (e.g. 250ms for a single-row delete), shrinking as it propagates inward.
              Verify with a fault-injecting fake Database that sleeps 30s, asserting Reserve and
              Sweep still complete.
```

```
[CRITICAL] 1. Integration points, inventory.go: Reserve — stock decremented before the DB write
Fault:        SaveReservation returns an error, or Publish returns an error. Both will happen.
Propagation:  Stock has already been decremented in memory. On the error path there is no
              compensating increment and no reservation record is inserted into the map. The units
              are now referenced by nothing: Restock cannot find the orderID and returns nil; Sweep
              cannot see it because it never entered the map. The stock is gone from the ledger with
              no record anywhere that it ever existed.
Outcome:      Permanent, silent inventory shrinkage that accumulates with every dependency error.
              The system reports ErrOutOfStock for goods physically on the shelf. Users cannot buy;
              the business loses revenue quietly. This never self-heals — it requires a human to
              reconcile against the real world.
Fix:          Structure the write as compensate-on-failure: on any error after the decrement, take
              the lock and add qty back before returning. Better, insert the reservation into the
              in-memory map inside the same critical section as the decrement, so every decrement is
              always accounted for by a record Sweep can reclaim, and treat the DB row as the
              durable follow-up (transactional outbox) rather than the commit point. Downgrade
              Publisher to optional: a failed publish must not fail the reservation — enqueue to a
              bounded outbox with a documented drop policy and a metric. Test with a Database that
              fails 100% and assert Available(sku) is unchanged after N failed Reserves.
```

```
[CRITICAL] 3. Retries, inventory.go: ReserveWithRetry
Fault:        Any transient DB or queue error, which is exactly when this loop engages.
Propagation:  The loop has no backoff, no jitter, no total time bound, and no deadline check — five
              attempts fire back-to-back at machine speed at the dependency that just failed. Every
              client that failed at the same instant retries in the same microsecond and again on
              each subsequent pass, arriving as a synchronised wave. It retries every error class
              indiscriminately, including ErrOutOfStock, which is deterministic and cannot succeed on
              repeat: five guaranteed-useless attempts, pure amplification. Worst of all, Reserve is
              not idempotent — each attempt that gets past the stock check decrements stock again.
              Combined with the finding above, one call can leak 5×qty. If the DB write actually
              succeeded but the response timed out, the retry writes a second reservation under the
              same orderID and overwrites the map entry, orphaning the first decrement forever.
Outcome:      A small dependency wobble becomes 5× load on a struggling database plus multiplied,
              permanent stock loss. Load rises fastest precisely when capacity is lowest. No
              self-healing; the leaked stock stays leaked.
Fix:          Retry only errors classified as retryable — never ErrOutOfStock, never validation
              errors. Add exponential backoff with full jitter (e.g. base 50ms, cap 1s,
              sleep = rand(0, min(cap, base*2^i))), a total elapsed bound, and a
              `ctx.Err() != nil` check before each attempt so nothing continues after the caller has
              given up. Make Reserve idempotent on orderID — reject or return the existing
              reservation if orderID is already present, and pass orderID as the idempotency key to
              SaveReservation with a unique constraint. Confirm retries exist at this layer only:
              if the Database implementation or its driver already retries, this loop multiplies it.
```

```
[CRITICAL] 9. Steady state, inventory.go: Reserve, Restock — Unlock without defer
Fault:        A nil `stock` map (there is no constructor; the zero-value Store is usable-looking and
              fatal) panics on `s.stock[sku] = ...`. So does any future panic inside these critical
              sections. A handler that recovers panics — the normal pattern in an HTTP server — turns
              this from one failed request into a permanent one.
Propagation:  `s.stockMu.Lock()` … `s.stockMu.Unlock()` with no defer means a panic between them
              leaves stockMu locked forever. The recover happens up in the handler; the mutex has no
              owner and no reclamation. Every subsequent Reserve, Available and Sweep blocks
              permanently on a lock nobody holds.
Outcome:      One malformed request permanently disables inventory for the whole process. Requires a
              restart.
Fix:          Use `defer` for every Unlock, scoping the critical section with a small closure or
              helper method where the deferred unlock would otherwise span too much. Add a
              `NewStore(db, queue)` constructor that initialises both maps and validates that db and
              queue are non-nil, and make the zero value unusable or safe. Validate inputs at the
              front: reject qty <= 0 (today a negative qty passes the stock check and *increases*
              stock — free money) and reject an empty orderID.
```

```
[MAJOR] 8. Degradation / correctness, inventory.go: Reserve — check-then-act on stock
Fault:        Two concurrent Reserves for the same SKU. Guaranteed under any real traffic.
Propagation:  `s.Available(sku)` takes and releases stockMu, then the decrement takes it again. Two
              callers both observe stock 1, both pass the check, both decrement. Stock goes to -1.
              There is no floor and no re-check inside the critical section.
Outcome:      Overselling. Stock goes negative, which then makes every subsequent check fail, so the
              SKU is stuck unsellable until a Restock or Sweep pushes it back above zero. This is the
              plausible-wrong-answer case: the system confidently sells goods that do not exist, and
              the damage lands on order fulfilment, not on this process.
Fix:          One critical section: lock, re-read, compare, decrement, insert the reservation record,
              unlock. Reject if `s.stock[sku] < qty` inside the lock. Add a defensive invariant check
              that stock never goes negative, with a metric so a violation is visible. Prove it with
              a race-detector test: 1000 goroutines reserving 1 unit from a stock of 500 must yield
              exactly 500 successes and a final stock of 0.
```

```
[MAJOR] 5. Isolation and blast radius, inventory.go: Sweep — caller callback invoked under two locks
Fault:        The `stale` func is supplied by the caller and is completely unbounded: it may query a
              database for order status, call a clock service, take another lock, block, or panic.
              It is called once per reservation, with both stockMu and resMu held.
Propagation:  The entire store is frozen for the duration of a full scan multiplied by whatever the
              callback does. With 100k reservations and a 1ms callback, that is 100 seconds of total
              inventory unavailability. If the callback touches anything that itself touches the
              Store, it self-deadlocks. If it panics, the deferred unlocks run but the sweep is
              half-finished, with no record of where it stopped.
Outcome:      Periodic, self-inflicted full outages whose duration grows with total reservation count
              rather than with the amount of stale work to do — the bulk-cleanup antipattern.
Fix:          Snapshot candidate reservations under the lock, release it, evaluate `stale` outside
              any lock, then re-acquire briefly to reclaim only the entries still present and
              unchanged. Process in bounded batches (e.g. 500) with a yield between them, and bound
              the total sweep duration with a context deadline so cleanup is incremental rather than
              a stop-the-world event. Restrict the callback contract in the doc comment to a pure,
              non-blocking predicate.
```

```
[MAJOR] 6. Overload / 9. Steady state, inventory.go: Store.reservations, Store.stock
Fault:        Reservations are only ever removed by Restock (caller-driven) or Sweep (caller-driven,
              with a caller-supplied staleness rule). If the caller forgets to schedule Sweep, or its
              predicate is conservative, or Sweep starts failing to keep up, nothing bounds the map.
Propagation:  Unbounded map growth in a long-lived process: memory climbs, and — because Sweep scans
              the whole map under both locks — every sweep gets slower, holding the locks longer,
              which slows Reserve and Restock, which lets the backlog grow further. The feedback loop
              runs the wrong way.
Outcome:      Gradual latency degradation ending in OOM, unattended, at whatever hour the map crosses
              the limit. Requires a restart, after which the in-memory maps are empty but the DB rows
              persist — see the divergence finding below.
Fix:          Own the lifecycle inside the Store rather than delegating it: give Reservation a
              CreatedAt and an explicit TTL, run an internal incremental reaper on a jittered ticker,
              and cap the number of outstanding reservations with fast rejection at admission once
              the cap is reached — rejecting a new reservation is far cheaper than dying. Emit map
              size as a gauge and alert well before the limit.
```

```
[MAJOR] 1. Integration points, inventory.go: Restock — in-memory mutation before DeleteReservation
Fault:        DeleteReservation fails or times out after the in-memory state has already been
              updated.
Propagation:  Stock has been credited and the map entry deleted, but the durable row remains. The
              error returns to the caller, who — reasonably — retries Restock. The second call finds
              no map entry and returns nil: a silent success that leaves the DB row orphaned forever.
              Memory and durable store now disagree permanently, and nothing will ever reconcile
              them.
Outcome:      Ghost reservations in the database. After a restart or a rebuild-from-DB, they
              reappear and double-count against stock. Silently wrong data on the money path, needing
              a human and a reconciliation job to fix.
Fix:          Make the durable delete the authoritative step: delete (idempotently, so a repeat is a
              no-op returning success), then apply the in-memory credit; or record the intent in an
              outbox and apply it asynchronously with retries. Ensure DeleteReservation is idempotent
              and that Restock is safe to call twice with the same orderID without double-crediting
              stock — today the map-entry check is the only guard, and it is destroyed by the first
              attempt.
```

```
[MAJOR] 5. Isolation, inventory.go: Store — single global lock for every SKU and tenant
Fault:        Any operation that holds stockMu even briefly serialises all inventory traffic; one hot
              SKU during a flash sale contends with every unrelated SKU.
Propagation:  There is no partitioning by SKU, tenant, or customer. A single heavy participant, or a
              single slow path holding the lock (Sweep, Restock's DB call), degrades every other user
              of the process. There is nowhere for the damage to stop.
Outcome:      Latency spikes and lock convoys that affect all customers rather than the one driving
              the load.
Fix:          Shard by SKU hash into N independent lock-and-map stripes (256 is a reasonable start)
              so contention and any future stall are confined to 1/N of the keyspace. Add per-tenant
              and per-SKU concurrency limits so one participant cannot consume the whole store. Load
              test with a deliberately skewed key distribution to confirm the isolation is real.
```

```
[MAJOR] 8. Degradation, inventory.go: Counters.Add
Fault:        Two goroutines call Add for the same SKU concurrently — the normal case for a counter.
Propagation:  `get` locks, reads, and unlocks; Add then re-locks and writes `current + qty`. The gap
              between the read and the write is unprotected, so the second writer's read is stale and
              the first writer's increment is lost. The mutex creates an appearance of safety while
              providing none. `totals` is also a nil map with no constructor, so the first Add panics
              on a zero-value Counters.
Outcome:      Reporting totals silently drift low under load, and the drift is worst exactly when
              traffic is highest — when the numbers matter most. Nobody notices, because a plausible
              wrong number raises no alarm.
Fix:          Perform the read-modify-write in a single critical section: lock, `c.totals[sku] += qty`,
              unlock, with the lock deferred. Initialise the map in a constructor or lazily under the
              lock. Verify with `go test -race` and a determinism test (1000 goroutines × 100 adds
              must total exactly 100000).
```

```
[MINOR] 1. Integration points, inventory.go: Reserve — visibility window between decrement and insert
Fault:        Reserve decrements stock, then makes two network calls, then inserts into the
              reservations map. That window is as long as the slowest dependency.
Propagation:  During the window, the reservation is invisible to both Restock (returns nil, silently)
              and Sweep (cannot see it, so cannot reclaim it). Stock is missing from the ledger with
              no owner. A cancellation arriving in this window is silently ignored and the units are
              stranded until someone notices.
Outcome:      Intermittent, load-correlated stock leakage that is very hard to attribute, because it
              only appears when the database is slow.
Fix:          Insert the reservation record into the map in the same critical section as the
              decrement, before any I/O, so every decrement is always reclaimable. Mark it pending
              and confirm it after the durable write.
```

```
[NOTE] 11. Evidence, inventory.go: whole file
Fault:        None of the behaviour above is observable or tested.
Propagation:  No metrics, no logging, no error classification, no context plumbing, and no health
              signal that distinguishes "inventory is wedged" from "process is alive". The deadlock
              in the first finding produces no signal at all until goroutines exhaust memory.
Outcome:      Incidents are detected by customers rather than by the system.
Fix:          Export counters for reservations created/failed/compensated, sweep duration and swept
              count, lock wait time, map sizes, and DB/queue error rates by class. Add a readiness
              check that attempts a bounded operation against the Store so a wedged lock fails the
              instance out of the load balancer. Then run `go test -race` across all three concurrent
              entry points, plus fault injection (slow DB, failing DB, failing publisher, panicking
              `stale` callback) as routine CI, so these paths are exercised outside of incidents.
```

---

```
Survives:      Very little, honestly. It survives a SKU that is genuinely out of stock, provided
               only one goroutine is asking. TotalUnits is correct and stateless. Reserve does at
               least make its DB call outside the stock lock, which is the one place the file gets
               the boundary right.
Does not survive: Concurrent Restock and Sweep — permanent process-wide deadlock. Concurrent Reserve
               on the same SKU — overselling and negative stock. Any Database or Publisher error —
               permanent silent stock loss. A slow Database — total inventory unavailability via the
               lock held across the call in Restock. A nil map or any panic in a critical section —
               a permanently locked mutex. Concurrent Counters.Add — lost updates.
Amplifiers:    ReserveWithRetry is the standout: no backoff, no jitter, no deadline, retries
               deterministic errors, and each attempt leaks stock because the operation is not
               idempotent. It multiplies load onto a struggling dependency *and* multiplies data
               corruption. Sweep's whole-map scan under both locks amplifies backlog into longer
               outages into more backlog. The single global lock ensures every local problem becomes
               a global one.
Needs a human: The ABBA deadlock (restart). A mutex orphaned by a panic (restart). Every unit of
               stock lost to a failed SaveReservation or Publish (manual reconciliation against
               physical inventory). Orphaned DB rows left by a failed DeleteReservation. Negative
               stock from oversell. None of these self-heal; several are invisible until the money
               does not add up.
Highest-leverage next steps:
1. Fix the lock ordering — invert Restock to take stockMu before resMu, or collapse to a single
   mutex. This alone removes the most likely total-outage mechanism, and it is a five-line change.
2. Make Reserve one atomic critical section: check, decrement, and record under a single lock, with
   all I/O outside it and a compensating increment on every error path. This fixes the oversell and
   the stock leak together.
3. Move every remote call out from under a lock, and add context.Context with deadlines to Database
   and Publisher so no wait is unbounded.
4. Rewrite ReserveWithRetry: retryable-error classification, exponential backoff with full jitter,
   a total time bound, a deadline check, and idempotency keyed on orderID — or delete it until
   Reserve is idempotent, because right now it is strictly more dangerous than no retry at all.
5. Add `defer` to every Unlock, a NewStore constructor that initialises the maps, and input
   validation rejecting qty <= 0.
6. Restructure Sweep to snapshot-then-evaluate outside the locks, in bounded batches, and give the
   Store an internal jittered TTL reaper plus a cap on outstanding reservations.
7. Put `go test -race` with concurrent Reserve/Restock/Sweep and a fault-injecting Database into CI,
   so none of the above can silently regress.
```
