# logging-and-observability-review.md

Fixture: `sqlite_bitvec_stripped.c`  
Elapsed: 143s

---

```
Component:        Bitvec — fixed-size page-index bitmap used by the pager to record which
                  database pages have been journalled during a transaction (bitmap /
                  open-addressed hash / recursive sub-bitvec, switching by density).
Failure modes:    Allocation failure at create and at rehash; index out of range (i==0 or
                  i>iSize) producing out-of-bounds writes; caller-supplied scratch buffer
                  absent or undersized; partial rehash losing already-set bits; NULL bitvec
                  treated as success; structural corruption (nSet disagreeing with aHash,
                  iDivisor disagreeing with iSize); unbounded recursion.
Consumers:        The pager, via return codes only. Beyond that: the SQLite error log
                  callback (sqlite3_log / SQLITE_CONFIG_LOG), which a DBA or embedder
                  actually reads, and a developer holding a core dump. Nothing here writes
                  to any of them. A corrupted or under-populated bitvec surfaces to a human
                  as "database disk image is malformed" or a hot journal replaying the wrong
                  pages, hours later and in a different subsystem.
Sensitive data in scope: bit indices are database page numbers; the aHash contents are the
                  page-access pattern of a live transaction; apSub holds heap pointers.
                  Page numbers are acceptable in an operator-facing log; a raw dump of the
                  union is not (pointer values defeat ASLR, and the access pattern is a
                  side channel into user data layout).
```

---

```
[CRITICAL] Detectability, sqlite3BitvecSet — entry, and the aBitmap branch
Issue:    Set performs no range check whatsoever. `i--` on i==0 yields 0xFFFFFFFF; with
          iSize<=BITVEC_NBIT that reaches `p->u.aBitmap[0x1FFFFFFF] |= ...`, a wild write
          roughly half a gigabyte past the struct. The same holds for any i>iSize. Test has
          `if( i>=p->iSize ) return 0;`. Set has nothing. Upstream this contract is carried
          by `assert( i>0 ); assert( i<=p->iSize );` — those are the only detectors this
          function ever had, and this file has no assert at all.
Scenario: A caller computes a page number off by one (a zero page number from a truncated
          header, a Pgno arithmetic slip). The write lands in unrelated heap. Nothing
          returns non-OK. The process continues and dies minutes later somewhere else, or
          does not die and silently corrupts a neighbouring allocation. The responder gets a
          core dump whose stack has no connection to Bitvec, and no log line places the
          bitvec anywhere near the fault.
Fix:      Restore `assert( i>0 ); assert( i<=p->iSize );` at the top of Set, and add a
          non-debug guard that reports rather than executes:
          `if( i==0 || i>p->iSize ){ sqlite3_log(SQLITE_MISUSE, "BitvecSet: index %u out of
          range 1..%u", i, p->iSize); return SQLITE_MISUSE_BKPT; }`. Range violation must be
          a distinct, recorded outcome — never an unchecked memory operation.
```

```
[CRITICAL] Content / Detectability, sqlite3BitvecClear — `u32 *aiValues = pBuf;`
Issue:    pBuf is dereferenced by memcpy with no NULL check and no size argument. The
          function requires a caller-supplied buffer of sizeof(p->u.aHash); nothing in the
          signature, the code, or the comment ("Clear the i-th bit.") states that, and
          nothing verifies it. A NULL or short buffer is a segfault or a heap overwrite,
          reached only on the hash branch — that is, only once the bitvec is dense.
Scenario: A new caller passes NULL because the parameter is undocumented. It works in every
          test, because small bitvecs take the aBitmap branch and never touch pBuf. In
          production, under a large transaction, the same call path crashes. The record
          contains nothing about pBuf, nothing about which branch was taken, and the crash
          is attributed to memory pressure.
Fix:      `assert( pBuf!=0 );` plus a live guard that logs and returns without writing when
          pBuf is NULL. Document the required size in the comment above the function and in
          the header declaration. Better: take the buffer size as a parameter and log a
          mismatch, so the requirement cannot be met by accident.
```

```
[MAJOR] Detectability, sqlite3BitvecSet — `if( p==0 ) return SQLITE_OK;`
Issue:    A NULL bitvec makes "record this page as journalled" a no-op that reports success.
          This is the pathway by which a failed sqlite3BitvecCreate — which returns NULL and
          logs nothing — becomes invisible. The allocation failure and every subsequent lost
          Set are all reported as SQLITE_OK.
Scenario: Create fails under memory pressure. The pager proceeds believing pages are being
          tracked. Every Set returns OK; every Test returns 0. On recovery the journal is
          replayed against a set of pages that was never recorded. The responder sees
          corruption after a crash, with an error log that shows no allocation failure, no
          bitvec error, and no indication that tracking was disabled for the whole
          transaction.
Fix:      Two changes. In sqlite3BitvecCreate, on allocation failure emit the OOM signal at
          the point of failure — `sqlite3_log(SQLITE_NOMEM, "BitvecCreate failed, iSize=%u",
          iSize)` — rather than returning a bare NULL. In Set, keep tolerating NULL only if
          the caller contract genuinely permits it; if it does not, return SQLITE_MISUSE_BKPT
          and log once. Silently succeeding at work not done is the exact failure this
          review exists to catch.
```

```
[MAJOR] Detectability, sqlite3BitvecSet — rehash block, `rc |= sqlite3BitvecSet(p, aiValues[j]);`
Issue:    The rehash copies the hash out, zeroes the union, subdivides, then reinserts every
          value. Each reinsertion can fail with SQLITE_NOMEM_BKPT. Results are combined with
          bitwise OR, which is not a meaningful operation on error codes — OR-ing two
          distinct codes yields a third, possibly valid, unrelated code. Worse, the loop
          continues after a failure and the buffer is then freed, so any value that failed to
          reinsert is gone permanently. The bitvec now reports fewer bits set than were set
          before the call, and the return value says only "something failed" — not how many
          bits were dropped, nor which.
Scenario: Memory runs short exactly as a large transaction crosses the rehash threshold.
          Thirty page numbers vanish from the journal record. The caller sees one NOMEM and
          may retry or roll back; if any path treats the bitvec as still authoritative, those
          thirty pages are never journalled. Afterwards nobody can determine whether bits
          were lost, how many, or which, because that information was in a buffer that has
          been freed.
Fix:      Break out on first failure rather than continuing to OR. Before returning, log the
          extent of the damage while it is still known:
          `sqlite3_log(SQLITE_NOMEM, "Bitvec rehash aborted at j=%u of %u, iSize=%u,
          iDivisor=%u; %u values not reinserted", j, BITVEC_NINT, p->iSize, p->iDivisor,
          nLost)`. Return the first error code unmodified. A partially applied structural
          transformation must announce itself.
```

```
[MAJOR] Context and correlation, all of sqlite3BitvecSet / Clear / Create
Issue:    The only signal this module can produce is a bare return code. It carries no
          identity of the bitvec, no bit index, no recursion depth, no iSize, no iDivisor, no
          representation in use. SQLITE_NOMEM_BKPT from the root allocation and from a
          fourth-level sub-bitvec during a rehash are byte-identical.
Scenario: Production reports intermittent SQLITE_NOMEM under load. The responder cannot
          determine whether the failure is a 512-byte leaf allocation (suggesting genuine
          exhaustion) or a rehash storm creating hundreds of sub-bitvecs (suggesting a
          pathological page-number distribution and a fixable workload). Those have opposite
          remediations and the record does not distinguish them.
Fix:      Attach the state that identifies the decision to each failure signal: iSize,
          iDivisor, nSet, recursion depth, and the bit index being set. Emit through
          sqlite3_log so it reaches the configured error-log callback rather than being
          discarded into a return code.
```

```
[MAJOR] Detectability, whole file — no invariant checks, no self-test
Issue:    The structure has strong invariants that nothing verifies: nSet must equal the
          number of non-zero aHash slots; iDivisor must be zero exactly when the union holds
          a bitmap or hash; iDivisor*BITVEC_NPTR must cover iSize; the hash must never be
          completely full or the probe loop `while( p->u.aHash[h] )` in the collision path
          never terminates. Upstream this module ships a built-in test harness
          (sqlite3BitvecBuiltinTest) that runs the Bitvec against a plain reference bit array
          and reports the first divergence. It is absent here, along with every assert.
Scenario: A refactor or a compiler-dependent macro evaluation makes BITVEC_MXHASH and the
          `p->nSet<(BITVEC_NINT-1)` guard inconsistent. The hash fills completely. The next
          collision spins forever inside the do/while. The responder sees a hung process
          pinning a core with no log output at all — the last record is whatever the pager
          wrote before the call.
Fix:      Reinstate the reference-comparison self-test and run it in CI. Add
          `assert( p->nSet<BITVEC_NINT )` before the collision probe loops in both Set and
          Clear, so the non-terminating condition is caught at the moment it becomes
          possible rather than never. Detection that has never been exercised is a belief.
```

```
[MINOR] Detectability, sqlite3BitvecTestNotNull / sqlite3BitvecTest / sqlite3BitvecClear
Issue:    Four distinct conditions all produce the identical answer "bit is not set": the bit
          is genuinely clear; i is out of range; a sub-bitvec pointer is NULL (region never
          written); the whole bitvec is NULL. Clear likewise returns silently for a NULL
          bitvec and for a missing sub-bitvec, so clearing a bit in a region that was never
          allocated is indistinguishable from clearing one that was.
Scenario: An investigator is trying to establish whether page N was journalled. Test returns
          0. That is compatible with correct operation and with a bitvec that was never
          created because an allocation failed twenty minutes earlier. The record cannot
          separate them, so the investigation stalls on the one question that matters.
Fix:      Keep the fast path unchanged, but make the anomalous cases distinguishable under a
          diagnostic build: `testcase( i>=p->iSize )` and a logged event for out-of-range
          queries. Out-of-range is a caller bug, not an answer, and should never be reported
          as "clear".
```

```
[MINOR] Levels and metrics, whole file
Issue:    There is no instrumentation of any kind: no counter for rehashes performed, for
          sub-bitvecs allocated, for peak recursion depth, for hash load factor, or for bytes
          held. Representation transitions (bitmap → hash → subdivided) are the module's
          entire performance story and they are completely invisible.
Scenario: A workload with sparse, high-numbered page indices drives continuous subdivision.
          Memory consumed by the bitvec tree grows by orders of magnitude and every Set walks
          a deeper tree. Users feel elevated write latency. Nothing in the system attributes
          any of it to Bitvec, because Bitvec reports nothing, so investigation goes to the
          disk and the page cache first.
Fix:      Increment cheap counters (rehash count, apSub allocations, max depth) exposed
          through the existing sqlite3_status/db-status mechanism. Metrics are the right
          instrument on a per-page hot path; per-event logging here is not affordable. Alert
          on the user-visible symptom — write latency — and use these counters to explain it.
```

```
[MINOR] Logging as production code, prospective — sqlite3BitvecSet / Clear / Test
Issue:    Note for whoever adds instrumentation next: these functions execute once per page
          per transaction and are called from within pager critical sections. Set recurses
          into itself during rehash, and Clear runs a BITVEC_NINT-iteration loop. Any log
          statement placed inside those loops is unbounded in volume, and any that allocates
          is reentrant with the allocator whose failure it is reporting.
Scenario: Someone adds a per-bit trace line to diagnose a corruption report. It is enabled in
          production during the next incident — exactly when it will be. A single large
          transaction emits millions of lines, the log volume becomes the outage, and the
          rehash-path logging calls malloc while handling SQLITE_NOMEM.
Fix:      Confine instrumentation to per-transition events (rehash, subdivision, first
          allocation failure) rather than per-bit. Any diagnostic in this file must be
          allocation-free and behind a compile-time flag, not a runtime one.
```

```
[NOTE] Detectability, sqlite3BitvecSize — `return p->iSize;`
Issue:    Unconditional dereference, while every other entry point in the file explicitly
          tolerates a NULL p. The inconsistency invites a caller to assume NULL is safe here
          too.
Scenario: Crash with no record, in a function whose only job is to read a field.
Fix:      `assert( p!=0 );` at minimum; match the NULL-tolerance convention of the
          neighbouring functions or document loudly why this one differs.
```

```
[NOTE] Sustained usefulness, comment headers throughout
Issue:    Several comments are truncated mid-sentence and no longer describe the code:
          "Return 0 on success and an error code if" (if what?); "Create a new bitmap object
          able to handle bits between 0 and iSize," — the object handles bits 1..iSize, not 0,
          and the 0 case is precisely the out-of-bounds write in the first finding above.
          "Return the value of the iSize parameter specified when Bitvec *p". The iDivisor
          field comment "Should >=0 for apSub element" is vacuous for an unsigned type. The
          BITVEC_HASH comment documents a `*37` multiplier that the code does not use.
Scenario: The next author reads "bits between 0 and iSize", passes 0, and triggers the wild
          write. The comment is not decoration here; it is the reason the bug gets written.
Fix:      Correct the range to 1..iSize, complete the truncated sentences, state the pBuf
          size contract on Clear, and either restore the *37 or fix the comment to match the
          *1 that ships.
```

---

```
Would go unnoticed:
  - Out-of-range Set (i==0 or i>iSize) performing an out-of-bounds write. No check, no
    assert, no log, no non-OK return. This is the single most serious gap in the file.
  - Allocation failure in sqlite3BitvecCreate, which returns NULL silently and is then
    laundered into SQLITE_OK by `if( p==0 ) return SQLITE_OK` in Set — an entire transaction
    can run with page tracking disabled and every call reporting success.
  - Bits permanently lost by a rehash that fails partway through. The caller learns only
    that "something" returned NOMEM.
  - A NULL or undersized pBuf in Clear, until the bitvec is dense enough to take the hash
    branch — which is to say, never in testing and only in production.
  - A completely full hash table causing a non-terminating probe loop: a hang with zero
    output.
  - Runaway subdivision: memory growth and latency with no counter, no event, and no
    attribution.

Cannot reconstruct:
  - Was page N ever recorded, or was the bitvec absent? Test returns 0 for both.
  - How many bits, and which, were dropped by a failed rehash? The buffer holding them is
    freed before the function returns.
  - At what depth, and on which bitvec, did an SQLITE_NOMEM originate? Every allocation
    failure in the file returns the same undecorated constant.
  - Which representation was in use when a fault occurred — bitmap, hash, or subdivided?
    Nothing records the transition.
  - Which return code was the real one after `rc |=` merged several together.

Must not be kept:
  - Nothing is currently written, so nothing currently leaks — the one dimension on which
    this file is clean, and worth stating so it stays that way. Constraints for whoever
    instruments it: page numbers are acceptable in the error log; a raw dump of the union
    is not, because apSub exposes heap pointers, and aHash exposes the full page-access
    pattern of a live transaction.
  - Bit indices reaching a log are integers, not strings, so there is no injection surface
    today. Preserve that: format them with %u, never route caller-supplied text through
    here.

Highest-leverage next steps:
1. Restore the range contract on Set — `assert( i>0 ); assert( i<=p->iSize );` plus a
   logged, non-fatal rejection in release builds. This closes an unchecked out-of-bounds
   write and costs two comparisons on a path that already does a division.
2. Stop reporting success for work not done: make sqlite3BitvecCreate announce its
   allocation failure at the point of failure, and revisit `if( p==0 ) return SQLITE_OK`.
3. Fix the rehash failure path — break on first error, return the first code unmodified
   instead of OR-ing, and log how many values were lost while that number is still known.
4. Reinstate the reference-comparison self-test and run it in CI, with cases that force the
   hash branch and at least two levels of subdivision. Every finding above that is invisible
   in testing is invisible because the tests never leave the aBitmap branch.
5. Add the pBuf contract to Clear — assert, guard, and document the required size.
6. Add transition counters (rehashes, sub-bitvec allocations, max depth) to the existing
   status mechanism, so the module's dominant performance behaviour stops being invisible.
```
