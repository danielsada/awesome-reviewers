# operational-resilience-review.md

Fixture: `sqlite_bitvec_stripped.c`  
Elapsed: 165s

---

```
Component:      Bitvec — fixed-size, self-subdividing bitmap recording which database
                pages have been journalled during a write transaction.
Dependencies:   sqlite3MallocZero / sqlite3_free (critical — Set cannot grow without it);
                sqlite3StackAllocRaw / sqlite3StackFree (critical, and only used on the
                growth path, i.e. under memory pressure); a caller-supplied scratch buffer
                in Clear (critical, unvalidated); the caller's discipline about index range
                (critical, unenforced).
Blast radius:   In-process. A wrong answer here is not a slow page — it is the pager
                believing a page was already journalled when it was not, or vice versa.
                Blast radius is the durability of one database file, plus the address space
                of every connection in the process. It does not self-heal and it is not
                visible until rollback.
Target:         None stated. Implied objective: exact truth for every bit, on every path,
                including the out-of-memory path. There is no partial credit here.
```

---

```
[CRITICAL] Integration points / input validation, sqlite3BitvecSet
Fault:        Set is called with i==0, or with i>p->iSize. Both are documented invariants
              of the caller, and neither is checked. Test checks `i>=p->iSize`; Set checks
              nothing at all. `i--` on i==0 yields 0xFFFFFFFF.
Propagation:  With a small vector, `p->u.aBitmap[i/BITVEC_SZELEM] |= ...` indexes roughly
              536 million elements past a 496-byte union — a wild write into the heap.
              With a subdivided vector, `bin = i/p->iDivisor` exceeds BITVEC_NPTR, so
              `p->u.apSub[bin]` reads a pointer from adjacent heap memory and then writes
              through it. The damage lands in whatever allocation follows, so it surfaces
              as a crash or corruption in unrelated code, arbitrarily later.
Outcome:      Memory corruption. No recovery, no containment, no attribution: the symptom
              appears in a component that did nothing wrong. Upstream this guard exists as
              `assert( i>0 ); assert( i<=p->iSize );` — this version has neither, so the
              only thing standing between a caller bug and heap corruption is the caller.
Fix:          Restore the asserts, and additionally hard-check in release builds:
              `if( i==0 || i>p->iSize ) return SQLITE_MISUSE_BKPT;` at entry to Set, and
              the same guard in Clear (which also does a bare `i--`). An invariant that is
              not checked in the build that runs in production is a comment.

[CRITICAL] Degradation and fallbacks, sqlite3BitvecSet, label bitvec_set_rehash
Fault:        Memory allocation fails partway through a rehash. This will happen: the
              rehash path is the growth path, so it runs precisely when the process is
              consuming memory fastest, and it is the one path that must allocate.
Propagation:  The sequence is destructive before it is fallible. `memcpy` saves aHash to
              scratch, `memset` wipes the union, `iDivisor` is set — the node has now
              irrevocably changed representation and holds zero bits. Only then does the
              loop re-insert the saved values via recursive Set calls, each of which can
              allocate a sub-node and fail. `rc |= ...` accumulates the error, but the
              loop continues and the already-lost values are never restored. The function
              returns SQLITE_NOMEM with the structure live, self-consistent, and silently
              missing an arbitrary subset of previously-set bits.
Outcome:      A false negative from BitvecTest tells the pager a page has not yet been
              journalled. It journals it again — capturing the page as it is *now*,
              already modified. A subsequent rollback replays that image and restores
              modified content in place of the original. The database is corrupted, the
              corruption is silent, and it is discovered long after the OOM that caused
              it. Recovery requires a backup and a human.
              Callers do abort the transaction on SQLITE_NOMEM, which is what makes this
              survivable in practice — but that is the caller's discipline compensating
              for a structure that has no notion of atomic mutation.
Fix:          Make the transformation all-or-nothing. Allocate every sub-node needed
              *before* touching `p->u.aHash`: with nSet <= BITVEC_MXHASH values in hand,
              compute the distinct bins, allocate that many children into a local array,
              and only if all succeed commit the memset/iDivisor/insert sequence. On any
              failure, free the locals and return NOMEM with the node bit-for-bit
              unchanged. Exercise it with an allocation-failure injector that fails the
              1st, 2nd, ... nth allocation inside a rehash and asserts after each that the
              set of set bits is exactly what it was before the call.

[CRITICAL] Integration points, sqlite3BitvecClear, parameter pBuf
Fault:        A caller passes a buffer smaller than sizeof(p->u.aHash), or NULL, or one
              that was sized against a differently-configured build.
Propagation:  `memcpy(aiValues, p->u.aHash, sizeof(p->u.aHash))` writes 496 or 500 bytes
              (LP64 vs ILP32 — the size is not the same across targets) into it
              unconditionally. There is no length parameter, no NULL check, and no
              assertion. The required size is derivable only by the reader reconstructing
              BITVEC_USIZE from BITVEC_SZ and sizeof(Bitvec*).
Outcome:      Stack or heap smash on a path that only executes for large vectors in hash
              representation — i.e. rarely, in the biggest transactions, in production.
Fix:          Take a size argument and check it, or expose the requirement as a public
              constant and assert on it. Note also that Clear reads `sizeof(p->u.aHash)`
              from the union while the caller sized against whatever it believed; couple
              the two explicitly. The design instinct here is right — Clear cannot fail
              because the caller supplies the scratch space — but the contract carrying
              that guarantee is invisible.

[MAJOR] Overload and amplification, sqlite3BitvecSet rehash recursion
Fault:        A rehash triggers a rehash. `sqlite3BitvecSet(p, aiValues[j])` descends into
              a freshly created sub-node whose own iSize may still exceed BITVEC_NBIT; if
              enough of the reinserted values land in the same bin, that node subdivides
              too, while the parent's StackAllocRaw buffer is still held.
Propagation:  Each nesting level holds ~500 bytes of scratch plus a C stack frame, and the
              re-insert loop is O(BITVEC_NINT) at every level. Depth is bounded by the
              divisor chain (about five or six levels for a 32-bit index space), so this
              does not run away — but the peak allocation demand of a single Set call is
              several kilobytes plus up to 62 node allocations, and it occurs at the exact
              moment memory is scarce. The operation with the largest appetite is the one
              triggered by pressure.
Outcome:      Elevated probability of the CRITICAL above, and a worst-case latency for a
              single "set one bit" call that is orders of magnitude above its typical cost.
Fix:          Bound and measure it: assert a maximum recursion depth, and reuse one scratch
              buffer across the whole rehash cascade rather than one per level. Then
              measure the worst-case allocation demand of a single Set and state it.

[MAJOR] Steady state, sqlite3BitvecCreate / sqlite3BitvecSet
Fault:        A transaction touches a large number of widely scattered pages — a bulk
              delete, a vacuum, a random-access update over a large table.
Propagation:  The structure grows without any ceiling and without any accounting the
              caller can consult. Every subdivision allocates 512 bytes per node with
              62-way fanout, and the hash representation spends 4 bytes per *bit set*.
              For sparse-but-numerous sets the tree is dominated by interior nodes that
              hold no data. Nothing measures total footprint, nothing caps it, and nothing
              switches to a flat bitmap when that would be cheaper.
Outcome:      Memory consumption driven entirely by uncontrolled input, discovered as
              allocation failure inside Set — which is the destructive path above. The two
              findings compound: the workload most likely to exhaust memory is the one
              that puts the structure in the state where exhaustion corrupts it.
              The global allocator's soft heap limit provides some back-pressure, which is
              real and worth crediting, but it arrives as failure, not as throttling.
Fix:          Track and expose node count. Define behavior at a limit before the limit is
              reached. Measure footprint for the realistic worst-case transaction and
              write the number down.

[MAJOR] Evidence, entire file
Fault:        None of the above needs to be hypothesised — it needs to be observed, and
              nothing here permits observation. There are no assertions, no built-in test
              entry point, no fault injection hook, and no way to induce the rehash path
              deterministically from a test.
Propagation:  Every claim this code makes — that the linear probe terminates, that the
              divisor chain bottoms out, that indices are in range, that OOM leaves the
              structure usable — is unverified. The rehash-under-OOM path in particular
              may plausibly never have executed outside a production incident, and it is
              the path that corrupts databases.
Outcome:      Faults are found by users, in the form of a corrupt file, with no diagnostic
              trail back to the allocation that failed.
Fix:          A test harness that: drives Set/Clear/Test against a reference bitmap and
              compares exhaustively; forces rehash by construction; injects allocation
              failure at every allocation site in sequence and asserts the no-loss
              invariant after each; and runs the whole thing under a memory sanitizer with
              out-of-range indices to confirm the new guards fire. Upstream this exists;
              here it does not.

[MAJOR] Integration points, sqlite3BitvecSize
Fault:        Called with p==0.
Propagation:  Immediate null dereference. Every other entry point in this file —
              BitvecTest, Set, Clear, Destroy — explicitly tolerates NULL. This one does
              not, so a caller that has learned the API's convention from four functions
              gets a segfault from the fifth.
Outcome:      Process crash. Contained but abrupt, and it kills every other connection in
              the process.
Fix:          `return p ? p->iSize : 0;`, or assert. Consistency across an API is itself a
              resilience property.

[MINOR] Fallbacks / silent defaults, sqlite3BitvecSet
Fault:        `if( p==0 ) return SQLITE_OK;` — Set reports success while recording nothing.
Propagation:  A caller that lost its Bitvec, or never created one, gets no signal. This is
              deliberate upstream (a NULL vector means "tracking not required"), so the
              behavior is probably correct — but the code says nothing about that, and it
              is exactly the shape of a fallback that returns a plausible wrong answer.
Outcome:      If the convention ever stops holding, the failure is silent and the
              consequence is a missed journal entry.
Fix:          One comment stating that NULL means tracking is disabled, so the next reader
              does not have to decide whether this is intent or a swallowed error.

[MINOR] Unbounded loops, sqlite3BitvecSet (collision probe) and sqlite3BitvecClear (reinsert)
Fault:        `while( p->u.aHash[h] ){ h++; ... }` has no iteration bound. It terminates
              only because nSet can never reach BITVEC_NINT — which holds because the
              rehash trigger is BITVEC_MXHASH == BITVEC_NINT/2, keeping the table at most
              half full.
Propagation:  That is a numeric relationship between three macros, stated in no assertion
              and enforced by nothing. Retune BITVEC_SZ, BITVEC_MXHASH, or the element
              type — all of which the comments actively invite ("Setting this to the
              natural word size of your CPU may improve performance") — and the probe
              becomes an infinite loop inside a write transaction.
Outcome:      A hung connection holding a write lock. Requires a human.
Fix:          `assert( BITVEC_MXHASH < BITVEC_NINT );` plus a probe counter bounded by
              BITVEC_NINT that traps if exceeded. A loop that depends on an invariant
              should name the invariant.

[MINOR] Self-inflicted load, BITVEC_HASH
Fault:        The hash is `(X*1)%BITVEC_NINT` — the identity, modulo a constant — combined
              with linear probing. The workload is page numbers, which arrive in runs.
Propagation:  Sequential keys map to sequential slots, so runs cluster into contiguous
              occupied stretches and probe lengths grow. Bounded by the half-full
              invariant, so this is cost, not collapse.
Outcome:      Slower Set/Test on exactly the sequential-scan workloads that matter most.
              The comment claims empirical parity with a *37 multiplier; that claim is not
              reproducible from anything in the tree.
Fix:          Leave it, but record the measurement that justifies it, so the next person to
              "improve" the hash knows what they are arguing against.

[NOTE] Consistency, sqlite3BitvecTestNotNull vs sqlite3BitvecSet vs sqlite3BitvecClear
Fault:        Three descent loops, two conditions. Set uses
              `while((p->iSize > BITVEC_NBIT) && p->iDivisor)`; Test and Clear use
              `while( p->iDivisor )`.
Propagation:  Harmless as constructed, since iDivisor is only ever non-zero on nodes with
              iSize > BITVEC_NBIT. But nothing asserts that, and readers must reconstruct
              the argument to convince themselves the three functions agree about where a
              bit lives. If they ever disagree, Set writes one place and Test reads another.
Fix:          `assert( p->iDivisor==0 || p->iSize>BITVEC_NBIT );` at the top of each loop
              body, and use one condition in all three.

[NOTE] Portability of documented constants, struct Bitvec comments
Fault:        The comments state BITVEC_NINT is 125 and max nSet is 125 "for a BITVEC_SZ of
              512". That is the ILP32 value; on LP64 the union rounds to 496 bytes and
              BITVEC_NINT is 124, with BITVEC_NPTR 62 rather than 125.
Propagation:  A caller sizing Clear's pBuf from the comment rather than the macro is short
              on one target and over on the other. Ties directly to the Clear finding above.
Fix:          Express the documented values as derived expressions, or drop the numbers.
```

---

```
Survives:      Allocation failure at sqlite3BitvecCreate during ordinary descent in Set —
               the structure is left exactly as it was and NOMEM is returned cleanly.
               NULL Bitvec passed to Test, Set, Clear, Destroy.
               Clear cannot fail, because the caller supplies its scratch buffer: the
               removal path allocates nothing, which is the right instinct.
               Destroy releases the whole tree on every path with no leak, and tolerates
               partially-built trees with NULL children.
               Recursion depth and probe length are both bounded in practice.
               Out-of-range reads in Test are rejected by the `i>=p->iSize` check.

Does not survive:
               Allocation failure inside a rehash — bits are silently lost and the
               database can be corrupted on rollback.
               Any caller passing an index of 0 or one past iSize to Set or Clear —
               unchecked heap corruption.
               An undersized or NULL pBuf in Clear — unchecked buffer overflow.
               A NULL vector passed to sqlite3BitvecSize — immediate crash.
               A workload large enough to exhaust memory, which routes straight into the
               first item on this list.

Amplifiers:    The rehash path allocates most when memory is scarcest, and nests, so peak
               demand spikes exactly during pressure.
               The rehash destroys state before it can confirm it can rebuild it, turning
               a recoverable allocation failure into permanent data loss.
               Memory growth is driven entirely by uncontrolled caller input with no cap
               and no accounting, so the workload that triggers OOM is the one that makes
               OOM destructive.
               Removal of the upstream assertions converted every caller bug from a loud,
               localised abort into silent memory corruption attributed elsewhere.

Needs a human: Database corruption from a lost bit — undetectable by the process, requires
               a restore from backup.
               Heap corruption from an out-of-range index — crash, then forensics.
               An infinite probe loop, should the macro constants ever be retuned —
               a hung connection holding a write lock.

Highest-leverage next steps:
1. Make the rehash atomic: pre-allocate every sub-node before the memset, and return NOMEM
   with the node untouched if any allocation fails. This is the only finding here that can
   corrupt a user's data.
2. Restore range and null checking on Set and Clear — asserts for debug builds, and a
   SQLITE_MISUSE return in release. The invariants were always the safety mechanism; they
   were simply deleted.
3. Give Clear a buffer-size parameter and check it.
4. Build the fault-injection test: fail the Nth allocation inside a rehash for every N, and
   assert after each that the set of set bits is unchanged. Until that test exists, item 1
   is a belief rather than a fix.
5. Add the invariant assertions the loops silently depend on — BITVEC_MXHASH < BITVEC_NINT,
   iDivisor implies iSize > BITVEC_NBIT, bounded recursion depth — and fix
   sqlite3BitvecSize to match the NULL-tolerance of the rest of the API.
```
