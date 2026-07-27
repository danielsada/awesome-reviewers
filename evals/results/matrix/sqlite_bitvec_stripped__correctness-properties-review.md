# correctness-properties-review.md

Fixture: `sqlite_bitvec_stripped.c`  
Elapsed: 457s

---

# Correctness Properties Review — `sqlite_bitvec_stripped.c`

All constants below are for LP64 (`sizeof(Bitvec*)==8`): `BITVEC_USIZE`=496, `BITVEC_NELEM`=496, `BITVEC_NBIT`=3968, `BITVEC_NINT`=124, `BITVEC_MXHASH`=62, `BITVEC_NPTR`=62. On ILP32 they are 500/500/4000/125/62/125. The in-file comments quote the ILP32 numbers; that discrepancy matters below.

```
State variables:
  p->iSize     : u32. Max legal 1-based bit index for this node. Written once by
                 sqlite3BitvecCreate. Never mutated afterwards. For a sub-node it equals the
                 parent's iDivisor, not the user's size.
  p->nSet      : u32. Claimed count of occupied slots in u.aHash. Written by Set
                 (increment at bitvec_set_end) and by Clear (recomputed). NOT reset when the
                 node converts to apSub.
  p->iDivisor  : u32. 0 => leaf node; nonzero => node is an apSub interior node and each
                 apSub[k] covers iDivisor bits. Written only in the rehash block.
  p->u.aBitmap : u8[496]. Live iff iDivisor==0 && iSize<=NBIT.
  p->u.aHash   : u32[124], 1-based bit values, 0 == empty slot, open addressing with linear
                 probing and identity hash. Live iff iDivisor==0 && iSize>NBIT.
  p->u.apSub   : Bitvec*[62]. Live iff iDivisor!=0. Owning pointers; freed only by Destroy.
  Implicit / environmental:
    - the discriminator itself: there is no tag; representation is *derived* from
      (iDivisor, iSize) and each function derives it with a slightly different expression.
    - the allocator: sqlite3MallocZero / sqlite3StackAllocRaw may fail at any call.
    - the caller-owned scratch buffer pBuf passed to Clear: size, lifetime and aliasing are
      not expressed anywhere.
    - the recursion stack of Set (rehash re-enters Set) and of Destroy.
    - the caller's concurrency discipline. Nothing in this file constrains it.
    - the compile-time knobs BITVEC_SZ, BITVEC_TELEM, BITVEC_HASH, which the comments
      explicitly invite the reader to change.

Type invariant (what the code assumes but never states):
  TI1. Exactly one union member is live, per the (iDivisor,iSize) rule above.
  TI2. iDivisor != 0  =>  iSize > BITVEC_NBIT  and  iDivisor == ceil(iSize/BITVEC_NPTR) >= 1.
  TI3. In hash representation, nSet == #{k : aHash[k] != 0}.
  TI4. Every call arrives with 1 <= i <= p->iSize.  Enforced by nothing in this file.

Invariants:
  I1  (Conservation / round trip) After Set(p,i) returns SQLITE_OK, Test(p,i)==1, until a
      matching Clear(p,i) or Destroy. Set never loses a previously set bit.
  I2  (Confinement) Every load and store lands inside the 512-byte allocation of some live
      Bitvec node: aBitmap index < NELEM, aHash index < NINT, apSub index < NPTR.
  I3  (Uniqueness) Each set bit is stored exactly once: at most one aHash slot holds a given
      value; each bit index maps to exactly one leaf node and one bit position.
  I4  (Free-slot) A hash node always has at least one zero slot. This is what makes the
      probe loops in Test, Set and Clear terminate.
  I5  (Referential integrity) Every non-NULL apSub[k] points at a fully constructed Bitvec
      owned solely by this node; Destroy frees each exactly once.
  I6  (Well-foundedness) For a sub-node, child.iSize == parent.iDivisor < parent.iSize, so
      the tree has finite depth.
  I7  (Boundedness) nSet <= NINT; tree depth <= ~5; total allocation bounded by iSize/NBIT
      nodes.
  I8  (Atomicity of Set) Set either fully applies the bit or leaves the structure exactly as
      it was.

Liveness:
  L1. Every Test, Set and Clear call terminates.
  L2. Every Set either records the bit or returns a non-OK code; it never returns OK while
      silently dropping the bit.
  L3. Every allocated node is eventually freed (by Destroy).

Transitions:
  T1. Test(p,i)          enabled always; reads only. Descends while iDivisor!=0.
  T2. Set(p,i) leaf-bitmap  enabled when iDivisor==0 && iSize<=NBIT; sets one bit.
  T3. Set(p,i) leaf-hash    enabled when iDivisor==0 && iSize>NBIT && (slot free || value
                            present || nSet<NINT-1); writes aHash[h], nSet++.
  T4. Set rehash            enabled when nSet>=MXHASH on a hash leaf; copies aHash out,
                            zeroes the union, sets iDivisor, re-enters Set 1+124 times.
  T5. Set descend/create    enabled when iSize>NBIT && iDivisor!=0; may allocate apSub[bin].
  T6. Clear(p,i)            descends while iDivisor!=0; clears a bitmap bit, or rebuilds the
                            whole hash table into caller-supplied pBuf and back.
  T7. Destroy(p)            frees the subtree.
  Environment-supplied transitions (not written as code, but real):
  T8.  malloc / sqlite3StackAllocRaw returns NULL, at any of T4/T5.
  T9.  Two threads execute T2/T3/T4/T5/T6 concurrently on the same node.
  T10. A caller passes i==0 or i>iSize (a Pgno from a corrupt header, an off-by-one, a
       stale page number). Test rejects it; Set and Clear do not.
  T11. Someone changes BITVEC_SZ, BITVEC_TELEM or BITVEC_HASH as the comments suggest.
  T12. iSize is close to 2^32 (SQLITE_MAX_PAGE_COUNT is 4294967294).
```

---

```
[CRITICAL] I2 Confinement, sqlite3BitvecSet (apSub descent, "u32 bin = i/p->iDivisor")
Property: for every executed access apSub[bin], bin < BITVEC_NPTR.
Trace:
  Initial: p = BitvecCreate(5000). iSize=5000 (>NBIT), iDivisor=0, hash representation,
           nSet=0, aHash all zero.
  1. Caller: Set(p, 6000)  -- index out of range; Set has no range check.
     i-- -> 5999. iDivisor==0 so no descent. iSize>NBIT so hash path.
     h = 5999 % 124 = 47, i becomes 6000, slot free, nSet(0) < 123 -> aHash[47]=6000,
     nSet=1. Returns SQLITE_OK. Nothing is wrong yet; no memory is touched out of bounds.
  2. Caller sets 123 more in-range bits normally. nSet reaches 123. Table holds 6000.
  3. Caller: Set(p, 42). Slot free but nSet==123 -> bitvec_set_rehash. nSet>=62, so:
     aiValues = copy of aHash (contains 6000); union zeroed;
     iDivisor = (5000+61)/62 = 81. Node is now apSub.
  4. Reinsertion loop reaches aiValues[j]==6000 -> Set(p,6000):
     i-- -> 5999; iSize(5000)>NBIT and iDivisor(81)!=0 ->
     bin = 5999/81 = 74.  BITVEC_NPTR is 62.
     p->u.apSub[74] is at byte offset 16 + 74*8 = 608 of a 512-byte allocation.
  Violated: I2. The code reads 8 bytes 96 bytes past the end of the block and, if that
     garbage is zero, stores a freshly malloc'd pointer there.
Impact:  Silent heap corruption, or a wild pointer dereference on the next Test/Set that
     descends bin 74. It detonates long after the offending call, so the stack at the crash
     names an innocent caller. Nothing detects it: no bounds check, no canary, and the
     asserts that upstream relies on (assert(i>0); assert(i<=p->iSize)) are absent from this
     file, so even a debug build is silent. Note that Test *does* range-check, so the bad
     value is invisible to reads while it sits in the hash table.
Fix:     Validate at the API boundary, not with an assert: in Set and Clear, `if(i==0 ||
     i>p->iSize) return SQLITE_MISUSE_BKPT;` (Clear needs an early return). Belt and braces:
     `assert(bin < BITVEC_NPTR)` before the apSub access so the invariant is stated where it
     is relied on. Regression test: BitvecCreate(5000); Set(1..124); Set(6000) at any point;
     run under ASan. Add a property test that Set of any i>iSize is rejected and does not
     alter the structure.
```

```
[CRITICAL] I2 Confinement, sqlite3BitvecSet / sqlite3BitvecClear ("i--" with no lower bound)
Property: aBitmap index i/BITVEC_SZELEM < BITVEC_NELEM on every store.
Trace:
  Initial: p = BitvecCreate(100). iSize=100 <= NBIT, bitmap representation.
  1. Caller: Set(p, 0). (Page number 0 from a corrupt header, or an already-decremented
     index passed in by mistake.)
     i-- -> 0xFFFFFFFF. `iSize > NBIT` is false, so no descent.
     `iSize <= NBIT` is true: aBitmap[0xFFFFFFFF/8] |= 1<<7, i.e. a store 536,870,911 bytes
     past the start of the union.
  Violated: I2, catastrophically. Identical trace for Clear(p,0), which does `&= ~bit`.
     A milder variant with the same root cause: Set(p,5000) on iSize=100 writes
     aBitmap[624] with BITVEC_NELEM==496 -> 128 bytes past a 512-byte block.
Impact:  Immediate wild write. Test(p,0) is safe (0xFFFFFFFF >= iSize), so the asymmetry is
     easy to miss in review and in testing: reads are hardened, writes are not.
Fix:     Same as above. The three entry points must agree on one validation rule; today Test
     enforces it, Set and Clear assume it, and Size ignores it. Test: fuzz Set/Clear with
     i==0 and i in [iSize+1, iSize+10000] under ASan.
```

```
[CRITICAL] I6 Well-foundedness + L1 termination, sqlite3BitvecSet rehash
           ("p->iDivisor = (p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR")
Property: after the rehash block, iDivisor >= 1, so the node is a genuine interior node and
     the recursive Set(p,i) makes progress.
Trace:
  Initial: p = BitvecCreate(0xFFFFFFFF). (The header comment says "Max iSize is
     4,294,967,296", which is already 1 more than a u32 can hold; SQLITE_MAX_PAGE_COUNT's
     ceiling is 4294967294, inside the dangerous window.)
     iSize=0xFFFFFFFF > NBIT -> hash representation. nSet=0.
  1. Caller sets bits 1..123. Identity hash mod 124 gives no collisions for consecutive
     values, so every insert takes the fast path, which never consults MXHASH. nSet=123,
     123 slots occupied.
  2. Caller: Set(p, 124). Slot free, but nSet(123) is not < 123 -> bitvec_set_rehash.
     nSet(123) >= MXHASH(62), so: union zeroed;
     iDivisor = (0xFFFFFFFF + 61) mod 2^32 = 60; 60/62 = 0.  iDivisor == 0.
  3. rc = sqlite3BitvecSet(p, 124): iDivisor==0 so no descent; iSize>NBIT so hash path;
     table is empty so the slot is free; nSet is still 123 (rehash never resets it) and
     123 is not < 123 -> goto bitvec_set_rehash -> nSet>=62 -> rehash again -> iDivisor
     overflows to 0 again -> recursive Set(p,124) in exactly the state of step 3.
  Violated: I6 (child divisor is 0, the node is simultaneously "subdivided" and a hash
     leaf), TI2, TI3, and L1: the recursion is unbounded and identical at every level.
Impact:  Unbounded recursion, each frame holding a 496-byte scratch allocation -> stack
     exhaustion and process death, at best. Before the hang, the node is in a state no
     function's discriminator describes correctly. Reachable only for
     iSize >= 0xFFFFFFC3 (0xFFFFFF83 on ILP32), i.e. only for absurd or attacker-supplied
     page counts -- but reachable is reachable, and it is a remote-input-driven crash.
Fix:     Compute without overflow and assert the result:
     `p->iDivisor = p->iSize/BITVEC_NPTR + ((p->iSize % BITVEC_NPTR) != 0);`
     plus `assert(p->iDivisor > 0)`; or reject iSize > some enforced maximum in
     BitvecCreate. Separately, reset `p->nSet = 0` on conversion so the field cannot be
     read in a state where it is meaningless. Test: unit test at iSize = UINT32_MAX,
     UINT32_MAX-1, and 0xFFFFFFC2/0xFFFFFFC3, inserting NINT distinct values.
```

```
[MAJOR] I4 Free-slot / L1 termination, sqlite3BitvecTest and sqlite3BitvecSet probe loops
Property: a hash node always has at least one zero slot, so
     `while(p->u.aHash[h])` and `do{...}while(p->u.aHash[h])` terminate.
     Enforcement: the guard `if (p->nSet<(BITVEC_NINT-1))` plus TI3 (nSet exact). That is
     the entire mechanism, and it is written nowhere.
Trace (two threads, three steps -- the smallest counterexample):
  Initial: hash node, 122 slots occupied, nSet=122. Threads A and B call
     Set(p, x) and Set(p, y), x != y, hashing to two distinct free slots.
  1. A reads nSet (122), sees 122 < 123, jumps to bitvec_set_end, reads nSet into a
     register.
  2. B reads nSet (122), sees 122 < 123, jumps to bitvec_set_end, executes nSet++ -> 123,
     stores aHash[hb] = y. Occupancy 123.
  3. A resumes: writes back 123 (the lost update), stores aHash[ha] = x. Occupancy 124.
  Violated: TI3 (nSet=123, occupancy=124) and I4: the table is completely full.
  4. Any thread calls Test(p, z) for an absent z: every slot is nonzero, none equals z,
     `h = (h+1) % BITVEC_NINT` cycles forever.
Impact:  Permanent hang inside the pager, holding whatever mutex the caller holds. Also,
     independently, concurrent T5 (`if(p->u.apSub[bin]==0) apSub[bin]=BitvecCreate(...)`)
     is a textbook check-then-act: two threads both see NULL, both allocate, one pointer is
     overwritten and leaked (violating I5/L3) and every bit set through the losing node is
     lost (violating I1) with SQLITE_OK returned to both callers (violating L2).
     Nothing in this file -- not a comment, not an assert, not a mutex -- says the structure
     is single-writer. This is "Assumed", the weakest possible enforcement.
Fix:     If the owner (the pager mutex) really does serialise all access, say so with
     `assert(sqlite3_mutex_held(...))` at every entry point, or at minimum a header comment,
     and make the free-slot argument explicit:
     `/* nSet is exact and capped at NINT-1, therefore a free slot always exists and the
         probe loop terminates. */` next to both probe loops, plus a bounded probe
     (`for(n=0;n<BITVEC_NINT;n++)`) so that a future TI3 violation degrades to a wrong
     answer rather than a hang. Test: a deterministic-interleaving test that drives two
     Set calls through the read-modify-write of nSet; a single-threaded test that asserts
     occupancy never exceeds NINT-1 across a million random Set/Clear operations.
```

```
[MAJOR] I8 Atomicity of Set / I1 Conservation, sqlite3BitvecSet rehash block
Property: Set either applies the bit or leaves the structure unchanged; it never destroys
     bits that were already recorded.
Trace:
  Initial: hash node with 62 recorded values v1..v62, nSet=62.
  1. Caller: Set(p, x) with a collision -> falls into bitvec_set_rehash. nSet>=MXHASH.
  2. aiValues = copy of aHash (succeeds). memset zeroes the union. iDivisor is set.
     At this instant the node claims to be an apSub node with 62 NULL children: every
     recorded bit is unreadable. The only copy of the data is on the scratch buffer.
  3. rc = Set(p,x) succeeds. The reinsertion loop runs; at j==40, T8 fires: the
     BitvecCreate for a new bin returns NULL -> that call returns SQLITE_NOMEM and
     `rc |= ` records it. The loop does not stop; it keeps going.
  4. Set returns SQLITE_NOMEM. The scratch buffer is freed.
  Violated: I8 and I1. The bit aiValues[40] (and any other that failed) is permanently
     gone. There is no undo path, and the surviving state is a legal-looking apSub tree, so
     nothing can tell it is incomplete.
Impact:  The caller learns only "an allocation failed somewhere". If the error is handled
     anywhere short of tearing the whole Bitvec down -- and the API gives no way to
     distinguish "the new bit failed" from "the structure is now lossy" -- the bitvec
     silently under-reports, i.e. Test returns 0 for a bit the caller was told was set.
     Undetectable after the fact.
Fix:     Make the failure mode explicit and safe: on any failure inside the reinsertion
     loop, either (a) continue and mark the whole Bitvec permanently poisoned so that later
     Test calls conservatively return 1 rather than 0, or (b) pre-allocate all needed child
     nodes before the destructive memset so the conversion is all-or-nothing. Document
     whichever direction of error is safe for the caller -- that reasoning exists in the
     pager, not here, which is exactly the problem. Test: fault injection on the Nth
     allocation during a rehash, then assert every previously set bit still reads back.
     Minor, same site: `rc |= sqlite3BitvecSet(...)` bitwise-ORs error codes; it happens to
     be harmless only because the code set is {SQLITE_OK, SQLITE_NOMEM}. Nothing says so.
```

```
[MAJOR] Undeclared precondition on pBuf, sqlite3BitvecClear
Property: pBuf points to writable, non-aliasing storage of at least sizeof(p->u.aHash)
     bytes (496, or 500 on ILP32) whenever the located leaf is in hash representation.
Trace:
  Initial: p = BitvecCreate(5000). A caller that only ever uses small bitvecs elsewhere
     passes pBuf = a 256-byte scratch buffer, or NULL, because the doc comment is
     "Clear the i-th bit." and the signature says `void *`.
  1. Clear(p, 7) -> leaf has iSize 5000 > NBIT -> hash branch ->
     memcpy(pBuf, p->u.aHash, 496).
  Violated: I2, in the caller's memory. With pBuf==NULL it is a null-page write.
Impact:  Silent corruption of unrelated caller memory. The bug is dormant for every bitvec
     with iSize <= 3968 and for every apSub path that terminates in a bitmap leaf, so it
     appears only once a database grows past ~3968 pages -- the classic "worked in test,
     failed in production" shape. Note also the unstated no-aliasing requirement: passing a
     buffer that overlaps p->u.aHash makes the memcpy undefined.
Fix:     Change the signature to carry the size (`void *pBuf, int nBuf`) and check it, or
     better, remove the parameter and make the rebuild in place without a scratch copy, or
     let Clear allocate as Set does. If the parameter must stay, at minimum state the
     contract in the comment and `assert`. Test: call Clear on a hash-representation node
     with a guard-page-backed buffer of exactly BITVEC_USIZE bytes.
```

```
[MAJOR] L2 / I1, sqlite3BitvecSet returns SQLITE_OK for indices it does not record
Property: Set returns SQLITE_OK only if a subsequent Test returns 1.
Trace:
  Initial: p = BitvecCreate(10). Bitmap representation (10 <= 3968).
  1. Caller: Set(p, 20). i=19. No descent. aBitmap[2] |= 1<<3. In bounds, no crash.
     Returns SQLITE_OK.
  2. Caller: Test(p, 20). i=19; `19 >= p->iSize(10)` -> return 0.
  Violated: I1/L2. Set reported success; the bit is unreadable. Worse, step 1 set the bit
     that index 20 would occupy, which is *inside* the same node's bitmap -- so a
     hypothetical future widening of iSize would resurrect a bit nobody set.
Impact:  A caller using this to track "which pages have been journalled" gets a confident
     OK and a lost record. The write direction and the read direction of the same API
     disagree about the domain, with no diagnostic on either side.
Fix:     One validation rule shared by Test, Set and Clear. Either all three silently
     ignore out-of-range indices, or all three reject them; today it is one of each and
     nothing documents which. Test: property test asserting
     `Set(i)==OK  =>  Test(i)==1` for arbitrary i including out-of-range.
```

```
[MAJOR] Null contract asymmetry, sqlite3BitvecSize
Property: the API tolerates p==0 (Test, Set, Clear and Destroy all check explicitly).
Trace: Size(0) dereferences NULL. One step.
Impact:  Every other entry point teaches callers that NULL is a valid Bitvec meaning "empty";
     this one crashes. BitvecCreate can return NULL on OOM, which is precisely how a caller
     ends up holding one.
Fix:     `return p ? p->iSize : 0;` or an explicit assert plus a documented precondition.
     Note the second, quieter problem: for a sub-node, iSize is the parent's divisor, so
     Size() is only meaningful on a root. Nothing in the type distinguishes roots from
     sub-nodes.
```

```
[MINOR] Abstraction gap: three different discriminators for one untagged union
Property: TI1 -- exactly one union member is live, and every function agrees which.
     Test  descends on `while(p->iDivisor)`.
     Clear descends on `while(p->iDivisor)`.
     Set   descends on `while((p->iSize > BITVEC_NBIT) && p->iDivisor)`.
     A node with iDivisor!=0 and iSize<=NBIT would be read as apSub by Test/Clear and
     written as aBitmap by Set: type confusion, pointers overwritten with bit patterns,
     Destroy then calling free() on them.
Why it holds today: iDivisor is assigned in exactly one place, guarded by `iSize > NBIT`,
     and is never reset to 0 -- so iDivisor!=0 implies iSize>NBIT. That argument is written
     down nowhere, and the extra clause in Set's loop condition actively suggests the
     author was not sure.
Fix:     Add an explicit tag (or a single `static int bitvecRep(Bitvec*)` helper used by all
     four functions) so the three sites cannot drift, and assert TI2 on entry.
```

```
[MINOR] BITVEC_MXHASH does not do what its name and comment claim
Property (claimed): "Maximum number of entries in hash table before sub-dividing and
     re-hashing" is 62.
Reality: the collision-free fast path checks only `nSet < BITVEC_NINT-1` and never consults
     MXHASH, so a workload of consecutive indices -- the overwhelmingly common case for
     page numbers, with an identity hash -- fills the table to 123 of 124 before any
     subdivision. MXHASH only bites after the first collision. The documented state machine
     and the implemented one differ by a factor of two in occupancy, and the load factor at
     which linear probing degrades is exactly what MXHASH was supposed to bound.
Fix:     Either check MXHASH on the fast path too, or correct the comment to say what the
     two thresholds actually are and why NINT-1 (not NINT, not MXHASH) is the load-bearing
     constant for loop termination.
```

```
[MINOR] Latent UB in the documented tuning knobs (T11)
  (a) `h = BITVEC_HASH(i++)` passes an argument with a side effect to a macro. It is safe
      only because the current expansion `(((X)*1)%BITVEC_NINT)` uses X exactly once. The
      comment directly above invites editing that macro (it discusses a *37 variant). A
      hash of the form `((X)^((X)>>3))%NINT` would evaluate i++ twice: undefined behaviour,
      and a silently wrong hash. Fix: `h = BITVEC_HASH(i); i++;`.
  (b) The comment on BITVEC_TELEM says "Setting this to the natural word size of your CPU
      may improve performance." Taking that advice sets BITVEC_SZELEM to 64, after which
      `1 << (i&63)` shifts an `int` by up to 63 -- undefined -- and `~(1 << 31)` is already
      implementation-defined at 32. The knob is documented as safe and is not.
      Fix: use `((BITVEC_TELEM)1) << ...` and add a static assertion tying SZELEM to
      sizeof(BITVEC_TELEM)*CHAR_BIT.
```

```
[MINOR] Meaningless representable states
  - nSet is not zeroed when a node converts to apSub, so it survives as a stale count. It
    is harmless only because iDivisor is never cleared back to 0 -- an unwritten reason,
    and the exact thing the iDivisor-overflow finding above turns into a crash.
  - The last sub-node covers bits up to NPTR*iDivisor, which exceeds iSize whenever iSize
    is not a multiple of NPTR. Those bits are settable (Set does not range-check) and
    unreadable (Test range-checks at the root). Illegal states that the design permits to
    be constructed.
  - Fix direction: prefer making them unrepresentable -- a tagged union, and range
    validation at the single public entry point rather than at each leaf.
```

```
[NOTE] Unstated compile-time assumptions
  - The rehash does `memcpy(aiValues, p->u.aHash, sizeof(p->u.aHash))` and then
    `memset(p->u.apSub, 0, sizeof(p->u.apSub))`. Zeroing the union through a *different*
    member is correct only because sizeof(apSub) == sizeof(aHash) == BITVEC_USIZE. That
    equality follows from USIZE being a multiple of both sizeof(Bitvec*) and sizeof(u32),
    which is true on every mainstream ABI and asserted nowhere. If aHash were the larger,
    stale bit values would be reinterpreted as child pointers and passed to free().
  - The upstream `assert(sizeof(*p)==BITVEC_SZ)` in Create is absent here, so a padding or
    alignment change silently alters NBIT, NINT and NPTR with no signal.
  - The struct comments quote ILP32 values (nSet max 125, iDivisor max 34,359,739) that are
    wrong on LP64 (124 and 69,273,666), and "Max iSize is 4,294,967,296" is one more than a
    u32 holds -- in exactly the range where the iDivisor overflow lives. Comments used as
    bounds documentation should be either derived or removed.
  - Clear never frees a sub-node that has become empty, so memory is monotonically
    non-decreasing for the lifetime of the Bitvec. Bounded (I7) but by iSize/NBIT * 512
    bytes, ~550MB at the extreme, with no accounting of its own.
```

---

```
Properties verified:
  I2 within a *well-formed* call (1 <= i <= iSize). Bitmap: at a leaf, i < iSize <= NBIT,
     so i/8 <= 495 < NELEM = 496 -- tight but correct. apSub: with
     iDivisor = ceil(iSize/NPTR) we have iDivisor*NPTR >= iSize, so
     bin = floor((iSize-1)/iDivisor) <= NPTR-1. Hash: h is always reduced mod NINT at every
     step in all three functions. All of this collapses the moment the precondition is
     violated, which is the first two findings.
  I3 Uniqueness in the hash. Every insertion path either finds the value already present
     (`if(p->u.aHash[h]==i) return SQLITE_OK`) or probes to a zero slot; linear probing from
     a deterministic start with no deletions in place means the value is found iff present.
     Clear rebuilds the table wholesale rather than punching a hole, which is what keeps
     probe chains unbroken -- deleting in place would silently break I3, and no comment
     warns a future maintainer.
  I4 Free-slot, single-threaded only. Occupancy is capped at NINT-1 = 123 because the only
     unconditional insert is guarded by `nSet < BITVEC_NINT-1`, and every other path to
     bitvec_set_end has just probed to a zero slot. bitvec_set_rehash can never fall through
     to bitvec_set_end with an occupied h: it is reached from the fast path only when
     nSet >= 123 >= MXHASH, which always takes the rehash branch. It fails under T9
     (concurrency), as traced.
  I6 Well-foundedness, except under T12. Rehash requires iSize > 3968, so
     iDivisor = ceil(iSize/62) >= 65 and, for any iSize < 2^32-61, iDivisor < iSize
     strictly. Tree depth is therefore <= 5 for the full u32 range, which also bounds
     Destroy's recursion (L3) and the nesting of rehash-inside-Set.
  1-based encoding across the rehash. `h = BITVEC_HASH(i++)` leaves i holding the 1-based
     value again, which is exactly what the recursive `sqlite3BitvecSet(p, i)` and the
     stored aHash entries require, and what `aiValues[j]!=(i+1)` in Clear compares against.
     This is correct and entirely load-bearing on a post-increment buried inside a macro
     argument. It is the single most fragile correct line in the file.
  Test(p,0) is safe: i-- wraps to 0xFFFFFFFF which is >= any u32 iSize, so it returns 0
     rather than descending. Safe by wraparound, not by intent -- and the identical wrap in
     Set and Clear is finding #2.

Unverified:
  - Whether callers actually guarantee 1 <= i <= iSize. This file is where that would be
    checked and it is not; settling it requires auditing every call site, which is

```
Unverified (continued):
  - Whether callers actually guarantee 1 <= i <= iSize. This file is where that would be
    checked and it is not; settling it requires auditing every call site, which is precisely
    the audit that a single boundary check would make unnecessary. Evidence that would
    settle it: a build with the range check promoted to a hard `SQLITE_MISUSE_BKPT` return,
    run against the full caller test suite under ASan. If nothing fires, the precondition
    holds today and the check costs two comparisons; if something fires, we have found the
    real bug.
  - Whether callers serialise access. Nothing in this file constrains T9, and nothing in it
    would tell you if the constraint were dropped. Evidence: an ownership assertion
    (`assert(mutex_held)`) at each entry point, or a ThreadSanitizer run of the caller's
    concurrent workload. Until then the free-slot property (I4) and the apSub check-then-act
    are unproven, and their failure mode is a silent hang rather than a crash.
  - Whether the SQLITE_NOMEM return from a partially completed rehash is handled by every
    caller as "discard this Bitvec entirely". If any caller treats it as recoverable and
    keeps using the structure, finding #5 is Critical rather than Major. Evidence: the error
    path of each Set call site.
  - Whether iSize can ever reach the 0xFFFFFFC3..0xFFFFFFFF window that overflows iDivisor.
    It is bounded by the caller's page count, which is bounded by a value read from a
    database header. Evidence: the clamping applied to that value before it reaches
    BitvecCreate. Until that is shown, treat the window as reachable from untrusted input.
  - Behaviour on ILP32, where NBIT, NINT and NPTR all differ (4000/125/125). Every bound in
    this review was computed twice for that reason; no test in evidence exercises both. A
    32-bit CI target would settle it.
  - Whether Clear's pBuf is ever aliased with the Bitvec itself, or sized below
    BITVEC_USIZE. Evidence: the type and size of the buffer at each Clear call site.

Highest-leverage next steps:
1. Add the range check to Set and Clear as a real runtime check, not an assert:
   `if( i==0 || i>p->iSize )` -> return SQLITE_MISUSE_BKPT / return. This single change
   removes both Critical memory-safety findings and the silent-lost-bit finding, and it
   makes the confinement argument for aBitmap, aHash and apSub true unconditionally rather
   than conditionally on an unwritten caller contract.
2. Fix the iDivisor computation to be overflow-free
   (`iSize/NPTR + (iSize%NPTR != 0)`), assert the result is nonzero, and reset nSet to 0 on
   conversion to apSub. This removes the unbounded recursion and eliminates the only state
   in which the union's discriminator lies.
3. Write down the two invariants the code silently depends on, next to the code that
   depends on them: (a) "occupancy <= BITVEC_NINT-1, therefore every probe loop terminates"
   above each of the three probe loops, and (b) "iDivisor != 0 implies iSize > BITVEC_NBIT,
   therefore Test/Clear may discriminate on iDivisor alone" above the three descent loops.
   Then bound the probe loops anyway, so a future violation degrades to a wrong answer
   rather than a hang.
4. State the concurrency contract in this file. If the caller's mutex is the mechanism, an
   `assert(sqlite3_mutex_held(...))` at each entry turns an assumption into a checked
   property; without it the read-modify-write on nSet and the check-then-act on apSub[bin]
   are unenforced by anything at all.
5. Decide and document the rehash failure semantics, then make the code implement the
   decision: either pre-allocate the children before the destructive memset so conversion is
   atomic, or mark the Bitvec poisoned so a lossy structure cannot be read as authoritative.
6. Build the test scaffold that would have caught all of the above: a model-based test that
   runs random Set/Clear/Test sequences (including out-of-range and zero indices) against a
   plain reference bitset, across sizes that straddle the 3968/4000 boundary and up to
   UINT32_MAX, with allocation fault injection at the Nth allocation and an ASan build. Add
   invariant checks after every operation: occupancy == nSet, occupancy <= NINT-1,
   iDivisor != 0 implies iSize > NBIT, and every stored hash value in range.
7. Fix the two documentation defects that a reviewer will otherwise keep trusting: the
   struct comments quote ILP32 constants, and "Max iSize is 4,294,967,296" overstates the
   u32 range by one in exactly the window where finding #3 lives.
```

**Summary of severities:** 3 Critical (unvalidated index → out-of-bounds write, both immediate and delayed via rehash; iDivisor overflow → unbounded recursion), 4 Major (unenforced single-writer assumption → full hash table → non-terminating probe loop; non-atomic rehash losing bits on OOM; undeclared `pBuf` contract; `SQLITE_OK` returned for unrecorded bits; plus the `BitvecSize` null asymmetry), 4 Minor and 1 Note. Every Critical finding traces to one root cause class: **preconditions that upstream expresses as assertions are absent here, so in this file they are enforced by nothing.**
