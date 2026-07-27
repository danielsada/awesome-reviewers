# logging-and-observability-review.md

Fixture: `sqlite_bitvec.c`  
Elapsed: 161s

---

```
Component:        sqlite3 Bitvec — fixed-length sparse/dense bitmap (bitvec.c). Records which
                  database pages have been journalled or marked "dont-write" during a
                  transaction. Three representations (direct bitmap, open-addressed hash,
                  recursive sub-bitmaps) with automatic promotion between them.
Failure modes:    Allocation failure creating a sub-bitmap; allocation failure of the rehash
                  scratch buffer; partial failure part-way through a rehash, leaving some
                  previously-set bits unrecorded; contract violation by the caller (i==0 or
                  i>iSize) reaching memory access; non-terminating linear probe if the hash
                  table ever becomes completely full; NULL dereference in sqlite3BitvecSize.
Consumers:        No human reads this file's output — it has none. Its only "record" is the
                  int return value consumed by the pager, which converts it to an SQLite
                  result code surfaced to the application, and the int returned by
                  sqlite3BitvecBuiltinTest, consumed by the TCL/fuzz test harness. Second-
                  order consumer: anyone diagnosing a rollback that restored the wrong pages.
Sensitive data in scope: None. The module handles page indices only — no keys, no row data,
                  no user input, no strings. Nothing here can leak content, and nothing here
                  writes to a log, a file, or a stream. The liability dimension of this review
                  is genuinely empty, and that is the correct outcome for this layer.
```

A framing note before the findings, because it determines what counts as a defect here. This
is a leaf data structure on the hottest path in the pager — the header states test operations
outnumber sets ~100:1. Adding log statements to it would be a defect, not a fix. Every finding
below is therefore about the *only* signal channel this module has: its return values, its
asserts, and its post-conditions. "Under-logged" here means "a failure that the caller cannot
distinguish, or that produces no return value at all."

---

```
[MAJOR] Detectability, sqlite3BitvecTestNotNull — `while( p->u.aHash[h] )` probe loop;
        same pattern in sqlite3BitvecSet's collision `do{...}while( p->u.aHash[h] )` and in
        sqlite3BitvecClear's rebuild `while( p->u.aHash[h] )`
Issue:    All three linear probes are unbounded and terminate only because an empty slot is
          guaranteed to exist. That guarantee rests on an invariant that is never asserted and
          never stated: nSet can only reach BITVEC_NINT-1, because the no-collision fast path
          gates on `p->nSet<(BITVEC_NINT-1)` and every other path routes through the
          BITVEC_MXHASH rehash. The invariant is load-bearing for termination, it is enforced
          in one place, and it is checked in none. There is no `assert( p->nSet<BITVEC_NINT )`
          before any probe.
Scenario: A future change to the promotion thresholds, to BITVEC_MXHASH, or to the fast-path
          condition allows the table to fill completely. sqlite3BitvecTest is then called for
          a bit that is not present. The process spins in an infinite loop inside a leaf
          function, holding whatever the pager holds. The responder sees a hung connection
          with no error, no log line, no result code, and no counter — the single worst
          outcome this review exists to catch, because the failure emits nothing at all. A
          stack sample eventually points at bitvec.c, but nothing in the record says why the
          table was full, how it got there, or which representation the object was in.
Fix:      Add `assert( p->nSet<BITVEC_NINT );` immediately before each of the three probe
          loops, so the invariant is documented at the site that depends on it and violation
          is caught loudly in every assert-enabled build and by the existing fuzz harness.
          Additionally bound each probe by BITVEC_NINT iterations so that in a production
          build the failure degrades to a wrong-but-terminating answer rather than a hang;
          a hang is undiagnosable, a wrong return at least reaches the pager's existing
          error paths.
```

```
[MAJOR] Detectability, sqlite3BitvecSet — the `bitvec_set_rehash:` block, specifically
        `rc = sqlite3BitvecSet(p, i); for(j...){ if( aiValues[j] ) rc |= sqlite3BitvecSet(p, aiValues[j]); }`
Issue:    Two distinct problems share one line. First, if any of the re-insertions fails with
          SQLITE_NOMEM, the object is left in a state where a strict subset of the previously
          recorded bits are present — bits that were successfully set earlier in the
          transaction are now silently absent. The single int return is the only evidence that
          this happened, and it does not distinguish "this one set failed" from "this object
          has silently forgotten an unknown number of earlier sets." Second, `rc |=`
          bit-ORs result codes. It is safe today only because SQLITE_NOMEM is the sole
          possible failure; the moment a second code can be returned, the OR produces a value
          that is not a valid result code at all, and that fabricated code is what propagates
          to the application and into whatever the embedder logs.
Scenario: Memory pressure during a large DROP, exactly the dense-bitmap case the header
          comment calls out. The rehash partially fails. If any caller in the chain ever
          treats a Bitvec set failure as recoverable and continues the transaction, the
          journal bitmap now under-reports journalled pages; a subsequent rollback skips
          restoring pages it believes were never journalled, and the database is silently
          corrupted. The responder investigating the corruption sees a clean log, a completed
          transaction, and no record anywhere that the bitmap lost entries — the loss is not
          representable in the return value's vocabulary.
Fix:      Replace `rc |= ` with a first-error-wins assignment (`if( rc==SQLITE_OK ) rc = ...`,
          or `int rc2 = ...; if( rc2 ) rc = rc2;`) so the returned code is always a real
          result code. Document at the function contract, in the comment block above
          sqlite3BitvecSet, that a non-OK return from the rehash path leaves the object with
          an unspecified subset of prior bits and that the object must be treated as
          unusable — making the destructive nature of the failure part of the interface
          rather than something a reader must derive from the loop body.
```

```
[MAJOR] Detectability, sqlite3BitvecSet:1-3 — `if( p==0 ) return SQLITE_OK;`
Issue:    Setting a bit on a NULL bitmap reports success. The operation did not happen. This
          is deliberate — the pager legitimately calls with a NULL pInJournal — but the
          function's own header comment says "Return 0 on success and an error code if
          anything goes wrong," and nothing in it mentions that NULL is an accepted input
          meaning "discard." The success return is indistinguishable from a real set, both to
          a caller and to anyone reasoning about a trace after the fact.
Scenario: A new caller acquires its Bitvec from a path that can yield NULL under an error
          condition it did not anticipate. Every set silently succeeds, every subsequent test
          returns false, and the behavior is a plausible-looking "no pages were journalled."
          Nothing fails, nothing is recorded, and the divergence is only discovered when a
          rollback produces wrong data.
Fix:      Document the NULL-tolerant contract explicitly in the comment block ("If p is NULL
          the operation is a no-op and SQLITE_OK is returned; callers that require the bit to
          be recorded must ensure p is non-NULL"), matching how sqlite3BitvecTest's comment
          already spells out its NULL behavior. This is the only signal available at this
          layer, so the contract has to carry it.
```

```
[MAJOR] Detectability, sqlite3BitvecSet — `assert( i>0 ); assert( i<=p->iSize );`
Issue:    Range validation on the write path exists only as asserts, which are compiled out of
          the shipping build. sqlite3BitvecTestNotNull, by contrast, performs a real runtime
          check (`if( i>=p->iSize ) return 0;`). The read path is guarded in production; the
          write path is not. An out-of-range i in a production build indexes past aBitmap or
          aHash, or drives the apSub descent with a bin beyond BITVEC_NPTR.
Scenario: A caller passes a page number from a corrupted or hostile database header that the
          pager's own validation missed. In the assert-enabled test build this aborts
          immediately with a precise location — excellent detection. In the shipping build it
          writes outside the 512-byte structure and produces heap corruption whose eventual
          symptom is a crash somewhere unrelated, with no record connecting it to bitvec.c.
          The responder gets a stack trace pointing at an innocent allocation.
Fix:      The asymmetry between the guarded read path and the unguarded write path should be
          deliberate and stated. Either add a production range check returning
          SQLITE_CORRUPT_BKPT to match Test's defensive posture, or record in the comment
          block why the caller is trusted here and the read path is not — so the next reader
          can tell that the absence of a check is a decision rather than an omission.
```

```
[MINOR] Detectability, sqlite3BitvecClear — `p = p->u.apSub[bin]; if (!p) { return; }`
Issue:    Clearing a bit whose sub-bitmap was never allocated returns silently, with no return
          value at all (the function is void). "The bit was already clear" and "the structure
          is not in the shape the caller believes" are the same observable event: nothing.
Scenario: A traversal bug or a promotion that did not complete leaves apSub[bin] NULL while
          bits are believed set. Every Clear against that subtree is a no-op. Subsequent Tests
          return values inconsistent with the caller's model, and the first evidence is a
          behavioral discrepancy far downstream. The responder cannot ask the structure
          whether the clear took effect, because the API cannot express the answer.
Fix:      Add `assert( p->iDivisor==0 || p->u.apSub[bin]!=0 || <expected-absent condition> )`
          if an invariant exists here, or a comment stating that a missing sub-bitmap is a
          normal encoding of "no bits set in this range" — which is what it appears to be.
          The cost of the ambiguity is entirely borne by the next person reading this during
          an incident.
```

```
[MINOR] Detectability, sqlite3BitvecSize — `return p->iSize;`
Issue:    Unconditional dereference. sqlite3BitvecTest, sqlite3BitvecSet, sqlite3BitvecClear
          and sqlite3BitvecDestroy all tolerate NULL; this one does not, and its comment does
          not say so. Within the file, the built-in test only ever calls it after a NULL check.
Scenario: A caller reasonably infers from the four NULL-tolerant siblings that the module's
          convention is NULL-safety, and calls Size on a bitmap whose creation failed under
          memory pressure. The process segfaults. The record of the original allocation
          failure — the actual root cause — was never emitted, so the crash is attributed to
          the Size call.
Fix:      Add `assert( p!=0 );` to make the contract explicit and catch violations in test
          builds, matching the `assert( p!=0 );` already present at the top of
          sqlite3BitvecTestNotNull.
```

```
[MINOR] Content / reconstruction, sqlite3BitvecBuiltinTest — the rc computation:
        `rc = sqlite3BitvecTest(0,0) + sqlite3BitvecTest(pBitvec, sz+1) + sqlite3BitvecTest(pBitvec, 0) + (sqlite3BitvecSize(pBitvec) - sz);`
Issue:    Four independent checks are summed into one integer. A nonzero result does not say
          which check failed, and because the terms are summed rather than combined
          disjointly, two simultaneous failures can cancel — `(sqlite3BitvecSize(pBitvec)-sz)`
          evaluating to -1 against a spurious +1 from a boundary test yields a clean 0. This is
          the module's own detection mechanism reporting on itself.
Scenario: A regression breaks both the sz+1 out-of-range test and iSize accounting. The suite
          passes. Or one of them breaks alone, the suite fails with rc==1, and rc==1 is also
          exactly what the per-bit comparison loop below returns for a mismatch at bit 1 — so
          the maintainer cannot tell from the returned value whether bit 1 diverged or a
          boundary condition regressed, and must bisect by hand.
Fix:      Give each check a distinct, non-overlapping code (e.g. sum of powers of two, or
          early return with a check-specific negative value), and move the per-bit mismatch
          into a numeric range that cannot collide with the boundary checks. The value
          returned here is the entire record this test produces; it should identify what
          failed, not merely that something did.
```

```
[MINOR] Detectability, sqlite3BitvecBuiltinTest — `if( sqlite3BitvecSet(pBitvec, i+1) ) goto bitvec_end;`
Issue:    Jumping to bitvec_end with rc still at its initial -1 makes a mid-program set failure
          indistinguishable from the up-front allocation failures at the top of the function,
          which use the same -1 via the same label. The header comment documents -1 as "a
          memory allocation error occurs," which happens to remain true today only because
          SQLITE_NOMEM is the only failure sqlite3BitvecSet can return.
Scenario: sqlite3BitvecSet gains a second failure mode (see the rehash finding above). The
          test harness reports -1, the maintainer reads the documented meaning, and
          investigates memory allocation for a failure that had nothing to do with it.
Fix:      Use a distinct sentinel for a set failure during program execution, or capture the
          actual return code and surface it, so the harness's output names the failure it saw
          instead of the failure it assumes.
```

```
[NOTE] Sustained usefulness, file header and macro comments
Issue:    Several comments no longer describe the code. The BITVEC_HASH comment discusses a
          "*37 multiplier (an arbitrary prime)" in a macro that now multiplies by 1 — a
          statement about a previous design, exactly the decay pattern this dimension exists
          to catch. The iSize field comment claims "Max iSize is 4,294,967,296" while the
          `i--` / `i>=p->iSize` logic makes the addressable maximum 4,294,967,295. The iDivisor
          comment reads "Should >=0 for apSub element," which is vacuous for an unsigned type.
          The header prose contains "Usually only a few pages are meet either condition" and
          "normalized to hold deal with values."
Scenario: Someone tuning hash performance during an incident reads the comment, believes a
          prime multiplier is in use, and spends their time on a hypothesis the code
          contradicts. The comment is the only explanation of a non-obvious choice, so when
          it is wrong it actively misleads rather than merely failing to help.
Fix:      Rewrite the BITVEC_HASH comment to state what the macro does now and why the *1
          no-op was retained (empirical parity with *37), correct the iSize maximum to
          4,294,967,295, drop or fix the iDivisor line, and repair the two garbled sentences.
```

```
[NOTE] Robustness of the detection mechanism, sqlite3BitvecBuiltinTest — `i = (i & 0x7fffffff)%sz;`
Issue:    sz==0 divides by zero. sz arrives from the test harness, so this is not a production
          exposure, but it is the module's verification path crashing rather than reporting.
Scenario: A fuzzer or a hand-written test passes sz==0. The harness dies with SIGFPE instead
          of returning a code, and the run reports an infrastructure crash rather than a test
          result.
Fix:      Guard sz<1 at entry and return a distinct error code.
```

---

**What this file does right, and it is worth stating explicitly**, because the correct
observability posture for a hot leaf data structure is easily mistaken for under-instrumentation:

- No logging on a path executed on every page test is the right call. Instrumentation of
  journalling behavior belongs at the pager layer, where request-scoped context (database
  file, transaction, page count) already exists and where the cost is amortized. Adding log
  statements here would be an unbounded-volume defect under exactly the dense-bitmap workload
  the header describes.
- Allocation failures are propagated, never swallowed — every `sqlite3MallocZero` and
  `sqlite3StackAllocRaw` failure yields SQLITE_NOMEM_BKPT, and the `_BKPT` suffix is a
  deliberate breakpoint hook, i.e. a debugger-attachable signal on the failure path.
- sqlite3BitvecBuiltinTest opcode 5 exists solely to induce a fault and confirm that error
  detection actually fires. That is detection being exercised rather than assumed, which is
  the practice most codebases lack.
- Asserts are placed at contract boundaries and carry real invariants. In assert-enabled
  builds this file's detectability is strong; the findings above are about what survives into
  the shipping build.

---

```
Would go unnoticed:
  - A completely full hash table producing a non-terminating probe in Test, Set, or Clear.
    The process hangs inside a leaf function and emits nothing — no return, no code, no
    counter. This is the only failure here with literally zero signal.
  - Loss of previously-set bits during a partially failed rehash. The returned SQLITE_NOMEM
    reports the immediate allocation failure, not the destruction of prior state, so a caller
    that recovers from NOMEM proceeds against a bitmap that has silently forgotten entries.
  - Out-of-range i on the write path in a production build: heap corruption whose symptom
    surfaces far from bitvec.c, with no record linking the two.
  - A set against a NULL Bitvec, which returns SQLITE_OK and looks exactly like success.

Cannot reconstruct:
  - Which of the four boundary checks in sqlite3BitvecBuiltinTest failed, given a nonzero rc,
    or whether two of them failed and cancelled.
  - Whether a -1 from the built-in test came from an up-front allocation failure or from a
    sqlite3BitvecSet failure mid-program.
  - After a partially failed rehash: how many bits were lost, or which ones. The information
    is destroyed by the memset of apSub before the re-insertion loop, and the scratch buffer
    is freed on the way out.
  - Which representation (bitmap / hash / recursive) an object was in when it misbehaved, and
    what nSet was — nothing captures the state at the point of failure.

Must not be kept:
  - Nothing. This module records page indices only, writes no output, and cannot leak
    credentials, personal data, or attacker-controlled strings. The retention, redaction, and
    log-injection dimensions of this review are inapplicable, and no change is needed to keep
    them that way.

Highest-leverage next steps:
1. Assert the termination invariant (`assert( p->nSet<BITVEC_NINT );`) before all three linear
   probe loops, and bound the probes so that a violated invariant degrades to a terminating
   wrong answer instead of a silent hang. A hang is the one failure mode here that reaches
   nobody.
2. Replace `rc |= sqlite3BitvecSet(...)` in the rehash loop with first-error-wins, and
   document in sqlite3BitvecSet's header that a failed rehash leaves the object with an
   unspecified subset of prior bits and must be treated as unusable. The destructiveness of
   that path is currently invisible in both the code contract and the return value.
3. Make the built-in test's four boundary checks individually identifiable and
   non-cancelling, and give a mid-program set failure a sentinel distinct from the allocation
   failure. This is the module's own detection channel; it should name what broke.
4. Add `assert( p!=0 );` to sqlite3BitvecSize and document the NULL contract of
   sqlite3BitvecSet, so the module's NULL-handling convention is uniform and stated rather
   than inferred per function.
5. Correct the stale BITVEC_HASH multiplier comment, the iSize maximum, and the two garbled
   sentences in the header — low cost, and they are the only explanation a stranger has for
   non-obvious choices in this file.
```
