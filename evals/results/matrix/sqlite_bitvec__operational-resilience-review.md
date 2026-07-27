# operational-resilience-review.md

Fixture: `sqlite_bitvec.c`  
Elapsed: 177s

---

```
Component:      sqlite3 Bitvec — fixed-size sparse/dense bitmap (bitvec.c), used by the pager
                to track journalled pages, "dont-write" pages, and savepoint page sets.
Dependencies:   sqlite3MallocZero / sqlite3_malloc64 / sqlite3_free (critical — the only
                integration point; pluggable at runtime via SQLITE_CONFIG_MALLOC),
                sqlite3StackAllocRaw/StackFree (critical on the rehash path; may be alloca),
                sqlite3_randomness (test path only). No I/O, no locks, no network, no threads:
                the object is single-threaded and owned by one Pager.
Blast radius:   In-process, per-connection, per-transaction. A fault fails the current
                statement/transaction with SQLITE_NOMEM and is undone by rollback. A *silent*
                fault (lost or invented bits) would reach durability: a page wrongly believed
                to be journalled is a page not saved, i.e. corruption after a crash.
Target:         None stated in-file. Implicit objectives: bounded, low memory for the common
                5–500-set case; correct and non-crashing up to iSize ≈ 2^31 pages; every
                failure must be in the fail-safe direction and must self-heal via rollback.
```

---

```
[MAJOR] Integration points / degradation, sqlite3BitvecSet — bitvec_set_rehash block
Fault:        Under memory pressure (which is exactly when a large DROP has driven the hash
              level to BITVEC_MXHASH), sqlite3BitvecCreate inside the re-insert loop returns
              NULL. Allocation failure here is not hypothetical; it is the design's expected
              failure and SQLite's own test harness injects it.
Propagation:  The rehash is destructive before it is constructive: aHash is copied out, the
              union is memset as apSub, iDivisor is assigned, and only then are 125 values
              re-inserted. There is no rollback to the old representation. Worse, the loop
              ignores rc and keeps calling BitvecSet — and therefore the allocator — for every
              remaining value after the first NOMEM. That is ~124 further allocation attempts
              aimed at an allocator that has just said no, after the caller's operation has
              already failed. rc is combined with |=, which happens to be harmless only
              because SQLITE_NOMEM_BKPT is the sole possible error today.
Outcome:      The caller gets SQLITE_NOMEM and the pager rolls the transaction back, so it
              self-heals with no human. The important property is direction: a partially
              rebuilt Bitvec can only *lose* bits, never invent them, and for pInJournal a
              lost bit means a page is journalled twice — wasteful, not corrupting. If any
              current or future caller treats a set-bit as "already handled, skip work" and
              ignores the return code, the same partial state becomes silent data loss.
Fix:          Break out of the re-insert loop on the first non-OK rc rather than continuing to
              hammer a failing allocator (`if(rc) break;`), and use an assignment/if rather
              than `|=` so a future second error code cannot compose into a meaningless value.
              Better: pre-allocate the sub-bitvecs needed for the 125 resident values before
              destroying aHash, so the rehash is all-or-nothing and the object survives NOMEM
              unchanged. Exercise it by driving sqlite3_test_control fault injection through a
              forced rehash at every allocation index, asserting the vector still reads back
              exactly the bits set before the failure.
```

```
[MAJOR] Overload / bounded growth, sqlite3BitvecSet — recursive apSub expansion
Fault:        A transaction touches most pages of a very large database (the DROP case the
              header comment calls out). The number of set bits is controlled entirely by the
              workload and the database size, not by this code.
Propagation:  Memory grows to roughly (bits set / 3968) × 512 bytes of leaves plus interior
              nodes once the representation degenerates to dense. At 2^31 pages that is on the
              order of 275 MB from this structure alone, all of it live for the duration of the
              transaction, all of it in the same heap that the page cache, statement, and
              schema allocations draw from. Bitvec exerts no back-pressure and has no bound of
              its own: it allocates on demand until the allocator refuses.
Outcome:      Either the allocator refuses and the transaction rolls back — an acceptable,
              self-healing degradation — or, on a platform where the allocator overcommits and
              the OOM killer resolves the dispute, the process dies mid-transaction. The
              latter is survivable only because SQLite's journal makes crash recovery
              automatic; for the in-memory case there is nothing to recover to.
Fix:          There is no fix inside this file, and that is the point worth recording: the
              only admission control is sqlite3_soft_heap_limit64 / hard heap limit, which must
              actually be configured by the embedder for this to degrade rather than collapse.
              Document the peak-bytes-per-page-count relationship next to the "can be as large
              as 2 billion" comment so the limit is chosen from a number rather than a
              feeling, and test the dense path at a realistic scale under a hard heap limit to
              confirm the failure is a clean SQLITE_NOMEM and not a process death.
```

```
[MINOR] Steady state, sqlite3BitvecClear
Fault:        A long-running transaction sets many pages and then clears them (savepoint
              release/rollback churn).
Propagation:  Clear rebuilds a leaf hash but never frees an emptied sub-bitvec and never
              collapses a dense apSub tree back toward a hash or bitmap. Memory is monotonic
              at the high-water mark for the object's lifetime.
Outcome:      Peak footprint is retained until sqlite3BitvecDestroy. Bounded by transaction
              lifetime, so it is not a leak, but a workload that briefly touches many pages
              pays for them until commit.
Fix:          Accept it deliberately — reclaiming would require allocation-free bookkeeping on
              the clear path, and the clear path is intentionally allocation-free (see
              Survives). If it ever matters, track a per-node set count and free a child when
              it reaches zero. Note the choice in the header comment so it is a decision
              rather than an oversight.
```

```
[MINOR] Change/limits, sqlite3BitvecSet — p->iDivisor = (p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR
Fault:        iSize within BITVEC_NPTR-1 of UINT32_MAX (≈ 4,294,967,235 and above).
Propagation:  The addition wraps, iDivisor computes to 0, and the descent loop
              `while((p->iSize > BITVEC_NBIT) && p->iDivisor)` no longer descends. The node
              keeps using the hash representation with nSet already at MXHASH, so the very next
              rehash trigger re-enters the same branch, recomputes iDivisor as 0 again, and
              recurses without bound. Stack exhaustion, not a returned error.
Outcome:      Process crash rather than a clean SQLITE_NOMEM. Currently unreachable: page
              counts are capped well below this by SQLITE_MAX_PAGE_COUNT and by the 2^31 page
              limit, so this is a latent edge guarded by an invariant that lives in another
              file.
Fix:          Compute in u64 (`(u64)p->iSize + BITVEC_NPTR - 1`) or assert iDivisor != 0 after
              the division so the invariant is enforced where it is relied upon rather than
              where it happens to hold. Cover with a direct BitvecCreate at UINT32_MAX in the
              builtin test.
```

```
[MINOR] Isolation / fail-fast, sqlite3BitvecSet and sqlite3BitvecClear — assert( i<=p->iSize )
Fault:        A caller passes an out-of-range index — the exact class of bug a corrupted page
              count or an arithmetic slip upstream produces.
Propagation:  In a production build asserts are compiled out. Set then does
              `i--; p->u.aBitmap[i/BITVEC_SZELEM] |= ...` with i up to 0xFFFFFFFF, which is an
              out-of-bounds write past a 512-byte heap object. BitvecClear has no upper-bound
              check at all, not even an assert. Only BitvecTestNotNull actually range-checks at
              runtime (`if( i>=p->iSize ) return 0;`).
Outcome:      Heap corruption with unbounded consequences — the antithesis of a small failure.
              The contract is documented ("otherwise the behavior is undefined") and the
              callers are few and in-tree, so the real exposure is low; the concern is that the
              guard exists only in the build where the bug is least likely to occur.
Fix:          Make Set and Clear return early (SQLITE_OK / void) on i==0 || i>p->iSize in all
              builds. The branch is negligible against the surrounding work and converts an
              undefined-behavior fault into a no-op.
```

```
[MINOR] Evidence, sqlite3BitvecSet — sqlite3StackAllocRaw under SQLITE_USE_ALLOCA
Fault:        SQLITE_USE_ALLOCA builds define sqlite3StackAllocRaw as alloca().
Propagation:  `if( aiValues==0 ) return SQLITE_NOMEM_BKPT;` becomes dead code — alloca cannot
              report failure, it can only overflow the stack. The 496-byte frame is taken once
              per tree level, and rehash recursion depth is bounded by tree depth (about 6 at
              BITVEC_NPTR=62 for a 2^32 range), so roughly 3 KB. Safe, but by coincidence of
              the fan-out rather than by an enforced bound.
Outcome:      No observed failure; a configuration in which one arm of the OOM handling is
              never exercised and cannot be tested by fault injection.
Fix:          Note the depth bound explicitly (an assert on recursion depth, or a comment
              deriving it from BITVEC_NPTR) so a future change to BITVEC_SZ or the element
              type cannot quietly turn a 3 KB stack cost into an unbounded one.
```

```
[NOTE] Integration points / timeouts, all allocation call sites
Fault:        The allocator is replaceable at runtime by the embedding application. An
              application-supplied xMalloc may take a global lock, page, or block indefinitely.
Propagation:  Bitvec has no timeout and no way to have one; it inherits whatever latency the
              allocator has, on a path holding pager state. "Slow" rather than "failed" is the
              failure mode that would hurt here, and it is invisible from this file.
Outcome:      A slow custom allocator makes every set operation slow, and the caller above has
              no deadline to check.
Fix:          Nothing actionable here — record it as an inherited property of the allocator
              contract. Embedders shipping custom allocators should treat unbounded blocking
              in xMalloc as forbidden.
```

```
[NOTE] Evidence, sqlite3BitvecBuiltinTest
Fault:        The builtin test never induces an allocation failure. It checks the NULL-Bitvec
              paths, deliberately injects a mismatch via opcode 5 to prove detection works, and
              returns -1 if its own setup allocations fail — but the rehash NOMEM path, which
              is the one destructive path in the file, is only reachable through the external
              sqlite3_test_control fault-injection harness.
Propagation:  Coverage of the file's least-tested and most consequential branch depends
              entirely on a mechanism that lives elsewhere.
Outcome:      The correctness claim for partial-rehash behavior is verified, but not by
              anything in this file.
Fix:          Add an opcode that forces a rehash with allocation failure armed and then
              verifies the reference array still matches for every bit the vector still
              reports, making the fail-safe direction an asserted property rather than an
              inferred one.
```

```
[NOTE] Overload, BITVEC_HASH and the linear-probe loops
Fault:        The hash is the identity function modulo 124; the comment records that a *37
              multiplier tested no better. Page numbers arriving on a stride of 124 within one
              leaf's range all collide in a single bucket.
Propagation:  Probe chains lengthen, but load factor is hard-capped at 50% by the MXHASH
              rehash trigger, and the "is it full?" invariant holds on every path, so neither
              the Test loop, the Set collision loop, nor the Clear rebuild loop can spin
              forever. Worst case is ~62 u32 comparisons in cache-resident memory.
Outcome:      A constant-factor slowdown on pathological strides. No amplification, no
              unbounded work.
Fix:          None warranted. Worth keeping the MXHASH-vs-NINT invariant explicit, since all
              three unguarded `while( aHash[h] )` loops depend on it for termination.
```

```
[NOTE] Isolation, sqlite3BitvecSize
Fault:        Dereferences p with no NULL check, unlike every other entry point in the file,
              all of which tolerate a NULL Bitvec.
Propagation:  Inconsistent contract across a small API; a caller that reasonably assumes the
              file's prevailing NULL-tolerance gets a segfault.
Outcome:      Currently correct — callers hold a live pointer. A trap for a future caller.
Fix:          Add `assert( p!=0 );` to state the differing contract, or return 0 for NULL.
```

---

```
Survives:      Allocation failure at every ordinary point — Create returns NULL and Set/Test/
               Clear/Destroy all tolerate a NULL vector, so an OOM at creation degrades to a
               vector that simply reports nothing set rather than to a crash. Deep trees:
               Destroy recursion and rehash recursion are both bounded by fan-out at roughly
               six levels, so neither is a stack risk. The clear path is deliberately
               allocation-free, taking caller-provided scratch space (pBuf) instead — this is
               the single best resilience decision in the file, because Clear runs during
               rollback, precisely when allocation is least likely to succeed and least
               acceptable to fail. Errors are directional: no failure mode in this code can
               invent a set bit, only lose one, and a lost pInJournal bit costs a redundant
               journal write rather than a lost page. All error paths free aiValues; no leaks,
               no dangling children, and a partially rehashed vector remains safely
               destroyable. The hash can never fill, so no probe loop can hang. There is no
               shared state, no lock, and no background work, so there is nothing to
               synchronize, deadlock, or thunder.

Does not survive:
               Memory exhaustion driven by a transaction that touches most of a very large
               database — bounded only by the process allocator and by whatever heap limit the
               embedder configured, not by anything here. An out-of-contract index in a
               release build, where the only guard is a compiled-out assert. iSize within 62 of
               UINT32_MAX, which produces unbounded recursion rather than an error (currently
               unreachable through supported page limits).

Amplifiers:    The re-insert loop in bitvec_set_rehash keeps calling the allocator ~124 more
               times after the first NOMEM, for an operation that has already failed — small in
               absolute terms, but it is load aimed at the resource that is already exhausted,
               and it is the one place in the file that does more work in response to trouble.
               The destroy-then-rebuild ordering of the rehash is the other amplifier: it turns
               an allocation failure into state loss rather than a rejected operation.

Needs a human: Nothing. Every failure mode here surfaces as SQLITE_NOMEM and is undone by
               transaction rollback, or as a process death that journal-based crash recovery
               repairs automatically on next open. There is no accumulating resource, no lease,
               no queue, and no manual cleanup step: Destroy reclaims the entire tree, and the
               object's lifetime is one transaction.

Highest-leverage next steps:
1. Make the rehash all-or-nothing, or at minimum stop the re-insert loop at the first NOMEM
   and drop the `|=` composition of error codes. This removes the file's only amplifier and
   its only path that destroys valid state before it can guarantee replacing it.
2. Enforce the range contract at runtime in Set and Clear instead of via assert, converting the
   worst available outcome (out-of-bounds heap write) into a rejected call.
3. Add fault-injected allocation failure across the rehash to the builtin test, and assert the
   fail-safe direction explicitly — that after any failed rehash the vector never reports a bit
   that was not set. Today that property is true by construction but untested, which makes it a
   belief.
4. Compute iDivisor in 64-bit and assert it non-zero, so the file's own invariant does not
   depend on a page-count limit enforced in another translation unit.
5. Record the peak-memory-versus-page-count relationship in the header comment, so embedders
   can set a heap limit from a number and get predictable degradation instead of an OOM kill.
```
