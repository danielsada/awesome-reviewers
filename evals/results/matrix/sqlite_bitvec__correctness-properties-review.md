# correctness-properties-review.md

Fixture: `sqlite_bitvec.c`  
Elapsed: 420s

---

# Correctness Properties Review — `sqlite_bitvec.c`

Constants assumed for a 64‑bit build (`sizeof(Bitvec*)==8`, `sizeof(u32)==4`):
`BITVEC_USIZE=496`, `BITVEC_NBIT=3968`, `BITVEC_NINT=124`, `BITVEC_MXHASH=62`, `BITVEC_NPTR=62`.
(32‑bit: `USIZE=500`, `NBIT=4000`, `NINT=125`, `MXHASH=62`, `NPTR=125`. Both are checked below where it matters.)

```
State variables:
  p->iSize     : u32, max legal bit index for this node. Written once by BitvecCreate. Never mutated.
  p->nSet      : u32, count of occupied slots in u.aHash. Written by Set (++), Clear (recompute).
                 Read only by Set. Meaningless (dead) when iDivisor!=0.
  p->iDivisor  : u32, 0 => leaf (bitmap or hash); >0 => interior, bits per apSub[] child.
                 Written only in the bitvec_set_rehash block. Monotone 0 -> nonzero, never back.
  p->u.aBitmap : BITVEC_NELEM u8. Active iff iSize<=BITVEC_NBIT.
  p->u.aHash   : BITVEC_NINT u32, 1-based values, 0 == empty slot, open addressing / linear probe.
                 Active iff iSize>BITVEC_NBIT && iDivisor==0.
  p->u.apSub   : BITVEC_NPTR Bitvec*. Active iff iDivisor!=0. NULL child == "no bits set below".
  aiValues     : caller- or stack-allocated shadow copy of aHash during rehash (Set) and during
                 rebuild (Clear, via caller's pBuf). Implicit, transient, aliases nothing.
  Implicit     : recursion depth of Set/Destroy; whether the rehash window is open (object
                 destabilized); the allocator's success/failure; ownership (which thread/mutex).
  Absent       : there is no persistent, cross-process, or replicated image of this state.

Type invariant (legal states):
  TI1. exactly one union member is active, selected by (iSize<=NBIT) and (iDivisor!=0).
  TI2. iDivisor!=0  =>  iSize>BITVEC_NBIT  and  iDivisor==ceil(iSize/BITVEC_NPTR)  and  iDivisor>0.
  TI3. iDivisor!=0  =>  apSub[k]==NULL or apSub[k]->iSize==iDivisor, for k<BITVEC_NPTR.
  TI4. hash rep     =>  nSet == #{h : aHash[h]!=0}  and  every stored value v satisfies 1<=v<=iSize.
  TI5. hash rep     =>  nSet <= BITVEC_NINT-1  (at least one empty slot always exists).

Invariants (safety):
  I1  (agreement)      Test(p,i) == (i in S), where S is the abstract set of set bits, for all
                       1<=i<=iSize, after any completed Set/Clear.
  I2  (idempotence)    Set(p,i) twice == Set(p,i) once; S is a set, not a multiset.
  I3  (uniqueness)     no value appears twice in one aHash, and no bit is represented in two
                       different nodes.
  I4  (probe chain)    for every stored value v, the slots from BITVEC_HASH(v-1) forward to v's
                       slot are all non-empty. (This is what makes lookup complete.)
  I5  (confinement)    every array subscript is in range: i/BITVEC_SZELEM < BITVEC_NELEM,
                       h < BITVEC_NINT, bin < BITVEC_NPTR.
  I6  (index descent)  at every level of the walk, i < p->iSize.
  I7  (conservation)   a widening (rehash) neither creates nor destroys members of S.
  I8  (monotone rep)   representation only ever moves bitmap -> hash -> tree; never back.
  I9  (boundedness)    memory is O(iSize/8 + nodes); nSet is bounded; tree depth is bounded.
  I10 (mirror)         pager-level: the set of pages recorded here is exactly the set of pages
                       written to the rollback journal.

Liveness:
  L1. every probe loop (Test, Set collision scan, Clear rebuild) terminates.
  L2. every Set terminates: the rehash recursion has a bound and each level makes progress.
  L3. Destroy terminates and frees every allocated node (no leak, no double free).
  L4. every Set either sets the bit or returns a non-OK code visible to the caller.

Transitions:
  T1.  Create(n)            always enabled; new node, all zero, iSize=n. May fail -> NULL.
  T2.  Set leaf-bitmap      enabled iSize<=NBIT; OR one bit into aBitmap.
  T3.  Set hash fast path   enabled aHash[home]==0 && nSet<NINT-1; nSet++, store.
  T4.  Set hash probe hit   enabled aHash[home]!=0, value found; no state change.
  5T.  Set hash probe miss  -> free slot found; then T6 or T3'.
  T6.  Set rehash           enabled nSet>=MXHASH (or nSet>=NINT-1 via fast path); copy out,
                            wipe union, set iDivisor, re-insert 1+nSet values recursively.
  T7.  Set descend/create   enabled iSize>NBIT && iDivisor; allocate missing child, recurse.
  T8.  Clear leaf-bitmap / Clear hash rebuild / Clear descend (NULL child => no-op).
  T9.  Destroy              recursive free.
  T10. Environment: allocation failure at T1 or at the StackAllocRaw in T6.
  T11. Environment: two threads execute T2..T8 concurrently on the same node.
  T12. Environment: caller violates a precondition (i>iSize, i==0, pBuf too small, p==NULL).
  T13. Environment: allocator re-entry during T6's StackAllocRaw (soft-heap-limit reclaim).
  T14. Environment: process crash. Note: T14 is *total* for this module — the state is purely
       volatile, so crash-mid-write, duplicate delivery, reorder, delay, partition, and
       mixed-version transitions have no image here and cannot produce a torn Bitvec.
       They can only break I10, which this file cannot enforce (see NOTE-6).
```

---

```
[MAJOR] TI2 / I7 / L2 violated by u32 overflow in the divisor computation,
        sqlite3BitvecSet: "p->iDivisor = (p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR;"
Property: TI2 — after a rehash, iDivisor must be nonzero and equal to ceil(iSize/BITVEC_NPTR).
          L2 — Set terminates.
Trace (64-bit; NPTR=62, NINT=124, MXHASH=62):
  Initial: p->iSize = 4294967235 (>NBIT so hash rep), iDivisor = 0, nSet = 62,
           aHash holds 62 distinct values. Caller does Set(p, v) with v not present.
  1. Home slot occupied -> probe finds a free slot -> falls into bitvec_set_rehash.
  2. nSet(62) >= MXHASH(62), so: aiValues = copy of aHash; union memset to 0.
  3. iDivisor = (4294967235 + 61)/62.  4294967235+61 == 2^32, which wraps to 0 in u32.
     iDivisor = 0/62 = 0.   <-- TI2 broken, and the union has just been wiped.
  4. Recursive Set(p, v): the descend loop `(iSize>NBIT) && iDivisor` is skipped because
     iDivisor==0, so we re-enter the *hash* path on the wiped table. aHash[h]==0 and
     nSet is still 62 (rehash never resets it), 62<123, so store; nSet=63.
  5. The j-loop re-inserts the 62 saved values; nSet climbs 63,64,...  On the 60th of them
     nSet reaches 123.
  6. Next insert: aHash[h]==0 but `nSet<(BITVEC_NINT-1)` is 123<123 == false -> rehash again.
  7. nSet(123) >= MXHASH -> copy out, wipe union again, iDivisor overflows to 0 again,
     recursive Set sees an empty table and nSet==123 -> rehash -> step 7.
  Violated: TI2 (iDivisor==0 on a node that just discarded its hash), I7 (every stored bit
     is destroyed by the repeated memset), L2 (step 7 is an unbounded self-recursion; each
     level also holds a live StackAllocRaw buffer that is never freed).
  Note this is not schedule-dependent: entering the rehash requires nSet>=62 and by TI4 there
  are nSet values to re-insert, so the post-rehash count is always 2*nSet+1 >= 125 > NINT-1.
  The overflow therefore *always* leads to the non-terminating loop, never to a benign outcome.
Impact:  stack exhaustion (or heap exhaustion, with the heap-backed sqlite3StackAllocRaw) and
         process death, preceded by total, silent loss of the node's contents. Nothing detects
         the intermediate wrong state; there is no assert on iDivisor>0. Reachability is the
         only mitigation: iSize must be in [2^32-61, 2^32-1] on a 64-bit build
         ([2^32-124, 2^32-1] on 32-bit), i.e. a database of ~4.29e9 pages. That is inside the
         u32 API contract and inside the hard max_page_count ceiling, but far outside any
         realistic file. I rate it MAJOR on reachability; the consequence is Critical-class.
Fix:     compute in 64-bit: `p->iDivisor = (u32)(((u64)p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR);`
         and add `assert( p->iDivisor>0 );` immediately after, plus `p->nSet = 0;` (see MINOR-1)
         so that the dead field cannot resurrect. Test: a unit test that constructs a Bitvec with
         iSize = 0xFFFFFFFF and drives >MXHASH sets — it needs no memory proportional to iSize,
         so it is cheap; sqlite3BitvecBuiltinTest cannot reach this because its `sz` is an int
         and it allocates sz/8 bytes for the reference array.
```

```
[MAJOR] I7 (conservation) violated by partial failure of the widening,
        sqlite3BitvecSet, bitvec_set_rehash block
Property: I7 — a rehash must not remove members from S. Stated positively: if Set returns any
          value, every bit that was set before the call is still set afterward.
Trace:
  Initial: leaf p, iSize=1_000_000 (hash rep), nSet=62, S={b1..b62}. Caller: Set(p, b63).
  1. StackAllocRaw succeeds; aiValues := aHash; union wiped; iDivisor := 16130.
     (The object is now destabilized: S lives only in aiValues, a local.)
  2. Recursive Set(p,b63) -> apSub[bin]==0 -> BitvecCreate fails -> returns SQLITE_NOMEM.
  3. j-loop: each re-insert of aiValues[j] likewise needs a child allocation; under sustained
     memory pressure all 62 fail. rc |= SQLITE_NOMEM each time.
  4. StackFree; return SQLITE_NOMEM.
  Violated: I7 — S is now empty. Test(p,b1)==0 although b1 was set and never cleared.
     Also I1: the object reports "not set" for bits the caller believes it set.
Impact:  the caller is told "this one Set failed"; it is not told "and I discarded the other 62".
         The header comment ("Failing to get the memory needed ... is the only thing that can go
         wrong with an insert") describes a much weaker failure than the code performs. In the
         pager this is currently benign only because pager_write propagates the return code and
         the transaction is abandoned; any caller that logs-and-continues on SQLITE_NOMEM turns
         this into a rollback journal whose page set no longer matches pInJournal (I10) — i.e.
         pages not journalled but believed journalled, which is silent database corruption on
         the subsequent rollback. Nothing in this file detects or reports the truncation.
Fix:     make the widening all-or-nothing: pre-allocate the required children (at most
         min(nSet+1, NPTR) of them) into the stack buffer *before* wiping the union, and abort
         with the object untouched if any allocation fails; or, cheaper, keep the old union
         contents and restore them on any failure from the re-insert loop. At minimum, document
         that a non-OK return from Set invalidates the whole object. Test: fault-injection over
         the Nth allocation (SQLite already has sqlite3_test_control OOM injection) asserting
         that after a failed Set every previously-set bit still tests true — or that the caller
         contract explicitly permits loss.
```

```
[MAJOR] I5/I6 (confinement) are enforced by assert only in Set and by nothing at all in Clear,
        sqlite3BitvecClear and sqlite3BitvecSet
Property: I5 — no subscript leaves its array. I6 — i < p->iSize at every level.
Trace (Clear, release build, NDEBUG):
  Initial: leaf p, iSize=100 (<=NBIT, bitmap rep). Caller passes i = 100000.
  1. `assert(i>0)` compiles away; there is no `i<=p->iSize` assert and no range test.
  2. i-- = 99999; iDivisor==0 so the descend loop is skipped.
  3. iSize<=NBIT -> `p->u.aBitmap[99999/8] &= ~(1<<7)` -> write at byte offset 12499 of a
     512-byte object.
  Violated: I5. An out-of-bounds write clears one bit ~12KB past the allocation.
Second trace (interior node):
  Initial: p with iSize=10_000_000, iDivisor=161291 (NPTR=62). Caller: Clear(p, 2^32-1).
  1. bin = 4294967294/161291 = 26629 >> BITVEC_NPTR(62).
  2. `p = p->u.apSub[26629]` reads a pointer 200KB past the object, then dereferences
     p->iDivisor.
  Violated: I5, then an arbitrary read through a garbage pointer.
Impact:  heap corruption or a wild dereference. Note the asymmetry that makes this easy to hit:
         Test *does* range-check (`if( i>=p->iSize ) return 0;`), so a caller that has verified
         its index by calling Test has no signal that Clear and Set are far less forgiving. Set
         at least documents the precondition and asserts it; Clear's comment mentions only pBuf
         and says nothing about the legal range, so the strongest enforcement for Clear is
         "nobody wrote it down". Same class: pBuf's required size (BITVEC_SZ) is a file-private
         macro that callers cannot see, and NULL/short pBuf is unchecked on the hash path.
Fix:     add `assert( i<=p->iSize );` to sqlite3BitvecClear to match Set, and state the range
         precondition in its header comment along with the pBuf size. Structurally better:
         export the required scratch size, or have Clear take the range check that Test has so
         that all three entry points agree on out-of-range behaviour. Test: an assert-enabled
         run of BitvecBuiltinTest extended with deliberately out-of-range Clear/Set calls.
```

```
[MINOR-1] TI4/nSet is left stale across a rehash, sqlite3BitvecSet, bitvec_set_rehash
Property: TI4 — nSet equals the number of occupied aHash slots.
Trace:  after any successful rehash, nSet retains its pre-rehash value (>=62) while aHash has
        been wiped and reinterpreted as apSub.
Impact: benign *today*, and only for one reason: iDivisor is guaranteed nonzero after a rehash,
        so no code path ever reads nSet on that node again (Set's descend loop always leaves p
        at a node with iDivisor==0, Clear/Test never read nSet). That guarantee is exactly what
        the overflow in the first finding destroys — the stale nSet is what converts an
        arithmetic slip into non-termination. This is the textbook case of "the reason a property
        holds is the thing the next change will break", and it is written down nowhere.
Fix:    `p->nSet = 0;` alongside the memset, plus a comment stating that nSet is dead state once
        iDivisor!=0, plus `assert( p->iDivisor>0 || p->nSet==count_of_nonzero(aHash) )` in a
        debug-only validator.
```

```
[MINOR-2] L4 / I1: Set on a NULL Bitvec reports success but sets nothing,
          sqlite3BitvecSet: "if( p==0 ) return SQLITE_OK;"
Property: L4 — Set(p,i) returning SQLITE_OK implies Test(p,i)!=0 afterwards.
Trace:  p==NULL; Set(NULL,i) -> SQLITE_OK; Test(NULL,i) -> 0. Violated immediately, no schedule
        needed. sqlite3BitvecBuiltinTest deliberately exercises this ("NULL pBitvec tests").
Impact: a caller that lost its Bitvec to an earlier OOM gets silent no-ops instead of an error.
        Sound only because the pager treats a NULL pInJournal as "no journal is required", i.e.
        the invariant is preserved by a convention held entirely outside this file. Nothing
        detects a caller that does not share that convention.
Fix:    if the NULL-tolerant contract is intended, say so in the header comment of Set/Clear/
        Destroy/Test and say why OK (not NOMEM) is the right answer. If it is not intended,
        assert( p!=0 ) as TestNotNull already does.
```

```
[MINOR-3] Abstraction gap: the comments describe a different machine than the code implements.
Property: Step 6 — documentation and implementation must denote the same state machine.
Findings, all check-by-reading:
  a. sqlite3BitvecCreate: "able to handle bits between 0 and iSize, inclusive". Bit 0 does not
     exist: Test(p,0) underflows to 0xFFFFFFFF and returns 0; Set(p,0) trips assert(i>0) and,
     in a release build, walks off the array (see the MAJOR confinement finding). The struct
     comment correctly says 1..iSize. One of the two comments is a defect.
  b. struct Bitvec, nSet: "Max is BITVEC_NINT. For BITVEC_SZ of 512, this would be 125."
     On a 64-bit build BITVEC_NINT is 124, not 125, and the true reachable maximum is
     BITVEC_NINT-1 (123), enforced by `nSet<(BITVEC_NINT-1)`. Read literally, the comment says
     the table may become completely full — which would make the unguarded probe loops in
     Test and Clear non-terminating. The comment contradicts the invariant the code relies on.
  c. iSize: "Max iSize is 4,294,967,296" — not representable in u32; the max is 2^32-1, and
     values near it are precisely the ones that break iDivisor.
  d. iDivisor: "Should >=0 for apSub element" is vacuous for an unsigned type; the real
     requirement is >0, and it is unasserted.
Fix:    correct (a)-(d) and state TI5 explicitly next to nSet, since TI5 is the termination
        argument for three separate loops.
```

```
[MINOR-4] The three tree walkers do not agree on the descent condition.
          Set: `while( (p->iSize > BITVEC_NBIT) && p->iDivisor )`
          Test/Clear: `while( p->iDivisor )`
Property: I8/TI2 — iDivisor!=0 implies iSize>BITVEC_NBIT, so the extra conjunct is redundant.
Why it holds: iDivisor is written in exactly one place, reachable only from the hash branch,
          which is guarded by iSize>BITVEC_NBIT. Children are created with iSize=iDivisor and
          only widen themselves under the same guard.
Impact:   no defect today. But if TI2 is ever broken (the overflow finding breaks a neighbouring
          clause of it), Set stops descending while Test and Clear keep descending, and the two
          disagree about where a bit lives — a divergence that produces wrong answers rather
          than a crash. A redundant guard applied in one of three places is worse than in zero
          or three, because it hides the failure asymmetrically.
Fix:      drop the conjunct and replace it with `assert( p->iSize>BITVEC_NBIT );` inside the
          loop body, so all three walkers share one condition and one stated reason.
```

```
[NOTE-1] `rc |= sqlite3BitvecSet(p, aiValues[j]);` composes error codes with bitwise OR.
This is correct only because SQLITE_NOMEM(_BKPT) is the sole possible non-zero return from this
call, so OR is idempotent. If Set ever returns a second error code, OR silently synthesizes a
third, meaningless one (e.g. 7|10 == 15). Replace with `if( rc==SQLITE_OK ) rc = ...;` and
write down the reason. Deserves a test only in the sense that a new error code should break it.
```

```
[NOTE-2] The hash fast path skips the duplicate check, and is correct only because of I4.
`if( !p->u.aHash[h] )` inserts without scanning, on the reasoning that if the home slot is empty
the value cannot be present anywhere. That follows from I4, which in turn holds only because
Clear removes by *full rebuild* rather than by tombstoning: no deletion ever punches a hole in a
probe chain. Any future "optimize Clear to not rebuild" change silently breaks I2 and I3 —
duplicates enter the table, nSet double-counts, the table fills, and Test's probe loop
(`while( p->u.aHash[h] )`, no bound) spins forever. This reason belongs in a comment at the
fast path, not just at Clear.
```

```
[NOTE-3] Thread-safety is assumed, unenforced, and undocumented in this file.
T11 makes almost everything in section I fail with two actors and three steps, e.g.:
  Initial: interior p, apSub[k]==NULL.  1. thread A reads apSub[k]==0.  2. thread B reads
  apSub[k]==0.  3. A allocates and stores X; B allocates and stores Y, overwriting X.
  Violated: I3 (bits recorded in X are unreachable), I9 (X is leaked).
Equally, the `p->nSet++; p->u.aHash[h]=i;` pair is a read-modify-write and a non-atomic
two-field update. This is sound in SQLite only because a Bitvec is owned by one Pager and every
entry point runs under the connection (or shared-cache) mutex. That ownership rule is the entire
enforcement mechanism and it appears nowhere in this file. One sentence in the header comment
would make it checkable by reviewers.
```

```
[NOTE-4] The rehash window is a non-atomic region, and the code is ordered well — say so.
Between the `memset(p->u.apSub,...)` and the completion of the re-insert loop, the object claims
to be a tree but contains nothing; an observer in that window sees S as empty. The only outward
call that can occur inside the window is a child BitvecCreate. The one call that could plausibly
re-enter (the allocator, via a soft-heap-limit reclaim in StackAllocRaw) is deliberately placed
*before* the window opens, and the reclaim path (pcache purge) does not touch pInJournal. That
ordering is load-bearing and unremarked; moving the StackAllocRaw one line later would be a
plausible-looking refactor that reintroduces re-entrancy against a half-built object.
```

```
[NOTE-5] sqlite3BitvecSize dereferences p unconditionally while every sibling function tolerates
NULL. Not a defect at current call sites, but an inconsistent contract in a five-function API.
```

```
[NOTE-6] I10 is unenforceable from inside this file, and that is the real risk surface.
The Bitvec is a volatile mirror of durable state (the set of pages present in the rollback
journal). T14 (crash) therefore cannot tear this structure — but it also means there is no
reconciliation path: after a crash, recovery reads the journal, not the Bitvec, so a divergence
between the two is invisible until a rollback restores the wrong page set. The MAJOR
partial-failure finding above is the one place in this file that can create such a divergence.
There is no metric, assertion, or reconciliation that would notice.
```

```
[NOTE-7] sqlite3BitvecBuiltinTest destroys its own input program (`aOp[pc+2] += aOp[pc+3]`,
`--aOp[pc+1]`), so a test program is not re-runnable and cannot be replayed after a failure.
It also divides by `sz` without checking sz>0, and it cannot reach any iSize above INT_MAX
(it allocates a reference array of sz/8 bytes), which is precisely why the divisor-overflow
region is untested. The SETBIT/CLEARBIT/TESTBIT macros do not parenthesize their arguments;
all current call sites happen to pass `i` or `(i+1)` already parenthesized.
```

---

```
Properties verified (checked against every transition, with the reason each holds):

I1/I2 (agreement, idempotence), leaf representations — Bitmap: set/clear/test use the same
  index decomposition (i/8, 1<<(i&7)); OR and AND-NOT are idempotent. Hash: Set returns early on
  an exact match found during the probe, and on the fast path the value is provably absent by
  I4, so no duplicate can be created. Holds for all schedules permitted by NOTE-3's ownership
  rule; fails under T11.

I3 (uniqueness) — a bit lives in exactly one node because the descent (bin, i%iDivisor) is a
  bijection from i onto (child, offset), and iDivisor never changes once nonzero (I8). If
  iDivisor could be recomputed, previously stored bits would be misrouted; it cannot, because
  the only write to iDivisor is inside the rehash, which is unreachable once iDivisor!=0
  (Set's loop descends past that node first).

I4 (probe chain), including across Clear's rebuild — Clear rebuilds from an empty table in
  array-index order rather than insertion order. This preserves I4 for any order: each value is
  placed at the first empty slot from its home, and no slot is ever emptied during the rebuild,
  so the chain from any value's home to its slot is unbroken. Deletion by rebuild also means
  there are no tombstones (see NOTE-2).

I5/I6 (confinement, descent range) — *given* the caller precondition 1<=i<=iSize, which Test
  enforces itself and Set/Clear do not (see the MAJOR finding). Under that precondition the
  descent is safe by induction: iDivisor==ceil(iSize/NPTR) implies NPTR*iDivisor>=iSize>i, hence
  bin=i/iDivisor < NPTR; and i%iDivisor < iDivisor, which is exactly the child's iSize. The base
  case, i<iSize<=NBIT=NELEM*8, gives i/8 < NELEM. The hash index is masked by %BITVEC_NINT on
  every write, including the wraparound `if(h>=BITVEC_NINT) h=0`.

TI5 and L1 (probe termination) — the table can never be completely full, because the only
  unconditional insert (bitvec_set_end) is reachable only with nSet<=BITVEC_NINT-2, leaving at
  least one empty slot after the increment. Both unbounded probe loops — `while(p->u.aHash[h])`
  in Test and in Clear's rebuild — depend entirely on that single `<(BITVEC_NINT-1)` comparison.
  Clear's rebuild inserts at most nSet<=NINT-1 values into an empty table, so it too always finds
  a hole. This is the most important undocumented invariant in the file.

Union sizing — `memset(p->u.apSub, 0, sizeof(p->u.apSub))` must cover all of aHash. It does,
  exactly: BITVEC_USIZE is by construction a multiple of sizeof(Bitvec*), which is a multiple of
  4 on every supported platform, so sizeof(apSub)==sizeof(aHash)==BITVEC_USIZE. The
  `assert( sizeof(*p)==BITVEC_SZ )` in Create is the structural check that keeps this true after
  a layout change. (It does assume a null pointer is all-bits-zero, which is not guaranteed by C
  but is true everywhere SQLite runs.)

I8/I9/L2/L3 (bounded depth and memory) — the tree cannot be deep: a node only widens when
  iSize>BITVEC_NBIT (3968), and each level divides iSize by BITVEC_NPTR (62), so iDivisor>=65
  always and depth <= ceil(log62(2^32/3968)) ~= 4. Hence Set's rehash recursion, Destroy's
  recursion, and the per-level StackAllocRaw of 496 bytes are all bounded (~2KB of scratch worst
  case) — *except* in the overflow case of the first finding, where the depth bound is exactly
  what fails. Destroy frees every node because iDivisor!=0 is the same predicate that selects
  apSub as the active union member, and Destroy tolerates NULL children.

L4/T10 (failure visibility) — every allocation failure returns SQLITE_NOMEM_BKPT to the caller;
  there is no path that swallows an OOM. The defect is not visibility, it is that the returned
  error understates the damage (MAJOR #2).

T14 family (crash, duplicate, reorder, delay, partition, mixed-version) — vacuous for this
  module. The state is process-local and non-durable, has no external writer, and is reachable
  only through five synchronous functions. No counterexample exists in this family because
  there is no interface across which a duplicate or a reordering could arrive.
```

```
Unverified:
  - The exact set of callers' preconditions. Everything in the MAJOR confinement finding hinges
    on whether any caller can pass i>iSize or a pBuf smaller than BITVEC_SZ. Settled by an
    audit of pager.c call sites plus assert-enabled fuzzing; the file itself cannot settle it.
  - Whether SQLITE_NOMEM from Set is propagated by *every* caller to a transaction abort.
    Settled by inspecting each `sqlite3BitvecSet(` call site for a checked return.
  - Whether sqlite3StackAllocRaw's allocator can re-enter any code that touches this Bitvec
    (NOTE-4). Settled by inspecting the soft-heap-limit / memory-alarm reclaim path.
  - The real-world reachability of iSize >= 2^32-61. Settled by the hard max_page_count cap and
    whether any caller other than the pager constructs a Bitvec.

Highest-leverage next steps:
1. Fix the divisor computation in 64-bit arithmetic, add `assert( p->iDivisor>0 )` and
   `p->nSet = 0;` in the rehash block. Three lines; removes an unbounded recursion and a
   silent total-loss state.
2. Make the widening all-or-nothing (or document loudly that a failed Set invalidates the
   object), and add OOM fault injection at the rehash boundary asserting that previously-set
   bits survive.
3. Add `assert( i<=p->iSize )` to sqlite3BitvecClear and document its range and pBuf-size
   preconditions, so all three entry points state the same contract.
4. Write down TI5 ("nSet<=BITVEC_NINT-1, therefore aHash always has a free slot, therefore
   every probe loop terminates") and NOTE-2's no-tombstone reasoning as comments next to the
   loops that depend on them, and correct the nSet/iSize/bit-0 comments they contradict.
5. Extend sqlite3BitvecBuiltinTest with a large-iSize mode that exercises the rehash path
   without allocating a proportional reference array (e.g. compare against a sorted set of the
   values actually inserted), so the tree representation and its boundary conditions are
   covered at all.
```
