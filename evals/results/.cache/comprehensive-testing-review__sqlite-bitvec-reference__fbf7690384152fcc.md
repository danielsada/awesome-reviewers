# Comprehensive Testing Review — `sqlite_bitvec.c`

Scope note: I review only what is in this file. SQLite's external harnesses (`bitvec.test`, the OOM/`test_malloc` simulator) are not visible here, so "untested" below means "not reachable from any verification present in this file." Where an external harness is the natural home for the fix, I say so.

---

```
[CRITICAL] 3. Failure paths and fault injection, sqlite_bitvec.c:sqlite3BitvecSet (bitvec_set_rehash block)
Issue:  The rehash destroys the node's state before it can guarantee it can rebuild it. It
        memcpy's aHash into aiValues, memset's apSub to zero (obliterating the hash), sets
        iDivisor, then re-inserts each value via a recursive call that allocates. If any of
        those sub-allocations fails, the loop keeps going, `rc` collects SQLITE_NOMEM, and the
        function returns with a node that has silently dropped an arbitrary subset of the bits
        it previously held. Nothing anywhere states what a caller may assume about the object
        after a failed Set, and no test in this file ever produces that state: the builtin test
        does `if( sqlite3BitvecSet(pBitvec, i+1) ) goto bitvec_end;` — on failure it abandons the
        run and returns -1 without comparing the Bitvec against the reference array even once.
Impact: Every NOMEM return in this file (the two in Set, and the StackAllocRaw failure) is
        checked by callers but never produced by any verification here, so nobody has ever
        observed the resulting object. A dropped bit in `Pager.pInJournal` means the pager
        believes a page has not been journalled and journals it a second time, mid-transaction;
        a rollback then replays the later image last. That is the silent-corruption class of
        defect, and it is invisible to every test in this file.
Fix:    (a) Document in the Set header comment exactly what the caller may assume on
        SQLITE_NOMEM — currently the comment only says allocation is "the only that can go
        wrong", not what survives. (b) Add a test mode that fails the Nth allocation for
        N = 1..k and, after each injected failure, asserts a stated property: for every bit set
        before the failure, sqlite3BitvecTest still returns true (if that is the contract), and
        sqlite3BitvecDestroy runs clean. (c) If bits may be lost, make that explicit and have
        the pager's error path documented as depending on it; if they may not, rebuild into a
        freshly allocated shadow node and swap only on full success.
```

```
[MAJOR] 4. Invariants stated as executable checks, sqlite_bitvec.c:sqlite3BitvecClear
Issue:  Clear has `assert( i>0 )` but no upper-bound check of any kind — no `assert( i<=p->iSize )`,
        no runtime guard, and no precondition in its header comment (contrast Set, which both
        asserts and documents "The calling function must ensure ... that the value for i is
        within range"). Every branch is memory-unsafe for an out-of-range i: with iDivisor==0 and
        iSize<=BITVEC_NBIT, `p->u.aBitmap[i/BITVEC_SZELEM] &= ...` writes past the 512-byte
        allocation; with iDivisor!=0, `bin = i/p->iDivisor` can exceed BITVEC_NPTR and reads a
        wild pointer out of `u.apSub[]`, which is then dereferenced.
Impact: A caller bug (or a page number derived from a corrupt header) becomes an out-of-bounds
        heap write rather than a loud failure, in release builds and in debug builds alike. The
        assumption exists only in the reviewer's head; there is not even a comment enforcing it.
Fix:    Add `assert( i<=p->iSize );` immediately after `assert( i>0 );`, and state the range
        precondition in the header comment as Set does. Then add a debug-build test that
        confirms the assert actually fires for i==p->iSize+1 and for i==0 — an invariant nobody
        has tripped on purpose is an invariant of unknown correctness.
```

```
[MAJOR] 4. Invariants stated as executable checks, sqlite_bitvec.c:sqlite3BitvecTestNotNull and sqlite3BitvecSet (hash probe loops)
Issue:  Three unbounded probe loops — `while( p->u.aHash[h] )` in Test, the `do{...}while(
        p->u.aHash[h] )` in Set, and the rebuild loop in Clear — terminate only because the
        table is never completely full. That property is not obvious and is not written down
        anywhere. It emerges from the interaction of two separate branches: the empty-slot path
        inserts only when `p->nSet<(BITVEC_NINT-1)`, and the collision path can only reach
        bitvec_set_end when `p->nSet<BITVEC_MXHASH`. Together they cap nSet at BITVEC_NINT-1,
        leaving exactly one free slot as the loop guard. There is no assert expressing this.
        Related: the struct comment claims nSet's "Max is BITVEC_NINT ... this would be 125",
        which is both the wrong value (the real cap is BITVEC_NINT-1) and computed for 32-bit
        pointers only.
Impact: If that cap were ever broken — by a future edit to either branch, or via the stale-nSet
        path in the next finding — the failure mode is an infinite loop inside
        sqlite3BitvecTest, i.e. a hang in the single hottest read path in this file ("Test
        operations are about 100 times more common"), with no assertion, no timeout, and no
        diagnostic. A one-slot safety margin protecting an unbounded loop deserves an executable
        check.
Fix:    Add `assert( p->nSet<BITVEC_NINT );` before each probe loop, and a comment on nSet
        stating the real bound and why it guarantees termination. Add deterministic tests at the
        exact boundary rather than relying on random programs to stumble into it: on a
        Bitvec(4000), set bits 1..BITVEC_NINT-1 (all distinct buckets under the identity hash, so
        nSet reaches BITVEC_NINT-1 with no collision), then set one more bit to drive the
        `nSet>=BITVEC_NINT-1` rehash entry; separately, set bit 1 then bit BITVEC_NINT+1 to drive
        the collision-triggered rehash. Those are two distinct paths into bitvec_set_rehash and
        nothing here exercises either on purpose.
```

```
[MAJOR] 2. Coverage depth, sqlite_bitvec.c:sqlite3BitvecSet — `p->iDivisor = (p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR;`
Issue:  This addition overflows u32 when iSize is within BITVEC_NPTR-1 of UINT32_MAX. At
        iSize==0xFFFFFFFF the sum wraps to a small value and iDivisor computes to 0. The node
        then has iDivisor==0 with apSub already memset to zero and, critically, nSet never reset
        — so it is treated as a hash node again with a stale, near-threshold nSet, and the next
        rehash recomputes iDivisor to 0 once more. That is unbounded recursion between Set and
        itself, each frame potentially holding a BITVEC_SZ StackAllocRaw buffer. The struct
        comment asserts "Max iDivisor is max(u32) / BITVEC_NPTR + 1" but no code enforces or
        checks it, and the author has evidently reasoned about the top of the range without
        leaving a test or a marker behind.
Impact: Practically unreachable today (it needs a database of ~4.29 billion pages), which is
        exactly the profile of a branch that is assumed-unreachable but neither marked nor
        verified. If SQLITE_MAX_PAGE_COUNT or the caller's sizing ever changes, the failure mode
        is stack exhaustion, not a clean error. Separately, the stale nSet across a
        hash-to-apSub conversion is a live trap independent of the overflow: nSet is documented
        "only valid for aHash element" but is never zeroed at the transition.
Fix:    Compute the divisor without overflow, e.g. `iSize/NPTR + (iSize%NPTR ? 1 : 0)`, and add
        `assert( p->iDivisor>0 );` after the assignment so a zero divisor is loud rather than
        recursive. Reset `p->nSet = 0` when the node converts to the apSub representation. Add a
        test constructing a Bitvec at iSize==0xFFFFFFFF (and 0xFFFFFFFF-1) that forces at least
        two rehash levels; today no test in this file ever creates a Bitvec near the top of the
        u32 range.
```

```
[MAJOR] 7. Fuzzing and adversarial input, sqlite_bitvec.c:sqlite3BitvecBuiltinTest (opcodes 3 and 4)
Issue:  The only generative testing here draws indices from `sqlite3_randomness(sizeof(i), &i)`.
        The seed is not an input, is not recorded, and is not returned. The function's return
        value on mismatch is the index of the first differing bit — not the sequence of
        operations that produced it.
Impact: A failure discovered by a random program cannot be replayed, cannot be minimized, and
        cannot be converted into a permanent regression case. The randomized half of this suite
        can tell you that something is broken but not what to fix or how to prove you fixed it,
        which is precisely the failure mode that makes teams disable randomized tests.
Fix:    Replace sqlite3_randomness with a small deterministic PRNG seeded from a value carried in
        the aOp program (an extra operand on opcodes 3/4, or a new opcode that sets the seed),
        so any run is a replayable opcode program. On mismatch, return or log enough to
        reconstruct the program. Every seed that has ever failed then becomes a fast,
        deterministic, permanent test case.
```

```
[MINOR] 2. Coverage depth, sqlite_bitvec.c:sqlite3BitvecSet — `while((p->iSize > BITVEC_NBIT) && p->iDivisor)`
Issue:  The first operand of this compound condition cannot independently affect the outcome.
        iDivisor is assigned non-zero only in the rehash block, which is unreachable unless
        iSize>BITVEC_NBIT (the aBitmap path returns first). So `p->iDivisor` true implies
        `p->iSize > BITVEC_NBIT` true. No test can exist that distinguishes the two operands.
        Test and Clear write the same descent as plain `while( p->iDivisor )`.
Impact: An MC/DC-unsatisfiable condition, and an inconsistency between three functions that must
        agree on how the tree is walked. A reader cannot tell whether the extra guard defends
        against a real state or is vestigial, which makes it hazardous to change any of the three.
Fix:    Either drop the redundant operand to match Test and Clear, or keep it and add a comment
        stating that it is defensive and provably redundant given that iDivisor!=0 implies
        iSize>BITVEC_NBIT — a marked assumed-unreachable condition rather than a silent one.
```

```
[MINOR] 2. Coverage depth, sqlite_bitvec.c:BITVEC_NBIT / representation switch
Issue:  Nothing in this file pins the representation boundaries. The three representations switch
        at iSize<=BITVEC_NBIT, iSize>BITVEC_NBIT with iDivisor==0, and iDivisor!=0, and
        BITVEC_NBIT is 3968 on 64-bit builds and 4000 on 32-bit builds. The builtin test is
        driven entirely by whatever sz and program the external caller supplies; no boundary is
        expressed in terms of the macros themselves.
Impact: A bug at exactly BITVEC_NBIT, BITVEC_NBIT+1, iSize==1, bit 1, or bit iSize goes unnoticed
        unless an external test happens to have hardcoded the right number for the right pointer
        size. A test hardcoded for one ABI silently tests the interior of the range on the other.
Fix:    Add fixed test cases parameterized on the macros, not on literals: sz = BITVEC_NBIT,
        BITVEC_NBIT+1, 1, and 0-adjacent; and within each, set/test/clear bit 1 and bit sz.
```

```
[MINOR] 2. Coverage depth, sqlite_bitvec.c:BITVEC_HASH
Issue:  The hash is the identity function modulo BITVEC_NINT. Its worst case is fully determined
        and trivially constructible: any arithmetic progression with stride BITVEC_NINT maps every
        value to the same bucket, turning insert and test into a linear scan of up to
        BITVEC_NINT-1 slots. Nothing exercises it. The comment defends the choice of multiplier
        against *37 but never states the workload assumption (page numbers are dense and mostly
        sequential) that makes an identity hash acceptable.
Impact: The degenerate clustering case is untested, so its cost and its interaction with the
        rehash thresholds are unmeasured. Because BITVEC_NINT is 124 or 125 depending on
        sizeof(Bitvec*), a test written with a literal stride hits the pathological case on one
        ABI and the benign case on the other, without anyone noticing.
Fix:    Add a program of the form "set N bits from S with increment BITVEC_NINT" using the macro,
        not a literal — e.g. opcode `1 BITVEC_MXHASH 1 BITVEC_NINT` — on a Bitvec sized above
        BITVEC_NBIT, and record the assumption about sequential page numbers in the BITVEC_HASH
        comment.
```

```
[MINOR] 8. Test what you ship, sqlite_bitvec.c:sqlite3BitvecSet — sqlite3StackAllocRaw failure branch
Issue:  `aiValues = sqlite3StackAllocRaw(0, sizeof(p->u.aHash))` returns stack memory under
        SQLITE_USE_ALLOCA and heap memory otherwise. The `if( aiValues==0 ) return
        SQLITE_NOMEM_BKPT;` branch is therefore statically unreachable in one build
        configuration and reachable in the other.
Impact: A build that is tested is not necessarily the build that ships: an alloca-configured
        build can never exercise that error return, and a heap-configured build takes a
        different allocation path with different failure behavior at the same source line.
        Neither configuration is identified anywhere as the one under test.
Fix:    State in a comment which configurations make this branch live, and ensure the OOM
        injection suite runs against a non-alloca build so the branch is actually produced at
        least once. (The `else` after the `return` is also dead structure and obscures that the
        two arms are not symmetric.)
```

```
[MINOR] 1. Testability as a design objective, sqlite_bitvec.c: allocation sites
Issue:  Every allocation is a direct call to a global — sqlite3MallocZero in BitvecCreate,
        sqlite3StackAllocRaw in the rehash, sqlite3_malloc64 and sqlite3MallocZero in the builtin
        test. There is no per-object or per-call seam.
Impact: Fault injection must be process-global, so a test cannot say "fail the third allocation
        made by *this* Bitvec while leaving the harness's own allocations alone" — note that the
        builtin test itself allocates pV and pTmpSpace from the same allocator it would need to
        poison. That makes the systematic "fail allocation N, for every N" discipline awkward
        to apply precisely here, which is very likely why the failure-path coverage described in
        the Critical finding is missing.
Fix:    Not a restructure of the production API — instead give sqlite3BitvecBuiltinTest an opcode
        that arms the global allocation-failure simulator at a counter offset measured *after*
        its own setup allocations, so the injection window covers only Bitvec's allocations.
```

```
[MINOR] 6. Testing the tests, sqlite_bitvec.c:sqlite3BitvecBuiltinTest — `i = (i & 0x7fffffff)%sz;`
Issue:  sz is an int taken directly from the caller and is never validated. sz==0 is an integer
        division by zero. sz<0 makes `(sz+7)/8 + 1` negative (the allocation fails, so the
        function exits -1 by luck rather than by design) and, had it not, would produce a
        negative i and an out-of-bounds SETBIT. This entry point is reachable from application
        code via sqlite3_test_control(SQLITE_TESTCTRL_BITVEC_TEST,...) in any build that does not
        define SQLITE_UNTESTABLE.
Impact: The test harness crashes on its own degenerate input, and the sz<0 case is "safe" only
        as a side effect of an allocation failing — a property no test asserts and any future
        edit to the allocation size could remove.
Fix:    `if( sz<=0 ) return -1;` at the top, and a test case that passes sz==0 and sz==-1 and
        expects a clean rejection.
```

```
[MINOR] 6. Testing the tests, sqlite_bitvec.c:sqlite3BitvecBuiltinTest — opcode dispatch
Issue:  The `switch( op )` folds cases 3 and 4 together with `default:`, so any opcode outside
        0..5 is silently reinterpreted as a random operation whose set-versus-clear behavior then
        falls out of `op & 1`. The aOp array is also walked with no bound: operand fetches at
        pc+1..pc+3 and the `while( (op = aOp[pc])!=0 )` terminator assume a well-formed,
        zero-terminated program.
Impact: A malformed test program does not fail; it runs something else and reports success. A
        test that cannot reject its own bad input cannot be trusted to report on the code it
        drives, and a truncated program reads off the end of the caller's array.
Fix:    Make `default:` an explicit error return, keep 3 and 4 as named cases, and take a program
        length so the walk can be bounds-checked.
```

```
[MINOR] 4. Invariants stated as executable checks, sqlite_bitvec.c:sqlite3BitvecSize
Issue:  This is the only function in the file that dereferences p with neither a NULL check nor
        an assert. BitvecTest, BitvecSet, BitvecClear and BitvecDestroy all explicitly tolerate
        p==0; BitvecTestNotNull documents its precondition with `assert( p!=0 )`.
Impact: An inconsistent, undocumented contract in a family of functions that otherwise share one.
        A caller that has learned "these functions tolerate NULL" gets a segfault here.
Fix:    Add `assert( p!=0 );`, matching sqlite3BitvecTestNotNull.
```

```
[MINOR] 8. Test what you ship, sqlite_bitvec.c:sqlite3BitvecCreate — `assert( sizeof(*p)==BITVEC_SZ );`
Issue:  This checks a purely compile-time property at runtime, on every object creation, and only
        in builds with assertions enabled. The property it guards is real and non-obvious: the
        BITVEC_USIZE rounding math is what keeps the struct at exactly 512 bytes, and it depends
        on sizeof(Bitvec*) and on struct padding.
Impact: A port to a platform where the padding works out differently produces a struct of the
        wrong size, and the mistake is caught — if at all — at runtime in a debug build, rather
        than at compile time in every build including the release build that ships.
Fix:    Convert to a static assertion (a negative-array-size or _Static_assert idiom) so the
        constraint is enforced by the compiler in every configuration, and keep the runtime
        assert only if it costs nothing to leave.
```

```
[NOTE] 9. Comments and documentation, sqlite_bitvec.c: multiple
Issue:  Several comments are wrong or stale rather than merely thin.
        - sqlite3BitvecCreate: "able to handle bits between 0 and iSize, inclusive" — bit 0 is
          invalid; Set asserts i>0 and Test rejects it. The valid range is 1..iSize.
        - struct Bitvec: "Max iSize is 4,294,967,296" — not representable in a u32; the max is
          4,294,967,295.
        - struct Bitvec: nSet "Max is BITVEC_NINT ... this would be 125" and iDivisor "For a
          BITVEC_SZ of 512, this would be 34,359,739" are computed for 4-byte pointers only. On
          a 64-bit build BITVEC_NPTR is 62 and BITVEC_NINT is 124, so both numbers are wrong for
          the majority of shipped builds. The nSet figure is additionally off by one against the
          real cap (see the probe-loop finding).
        - iDivisor: "Should >=0 for apSub element" is vacuous for an unsigned type.
        - Typos that impede reading: "Usually only a few pages are meet either condition", "Test
          operations are about 100 times more common that set operations", "is the only that can
          go wrong", "normalized to hold deal with values".
Impact: A reader sizing a change against the documented bounds will reason with 32-bit numbers on
        a 64-bit build. The Create comment actively misdescribes the API's valid input range.
Fix:    Correct the range in the Create comment, express the derived limits in terms of the
        macros (or give both the 32- and 64-bit values and say which is which), and fix the
        vacuous iDivisor line.
```

```
[NOTE] 9. Comments and documentation, sqlite_bitvec.c:sqlite3BitvecSet — the "no collision" fast path
Issue:  `if( !p->u.aHash[h] ){ if (p->nSet<(BITVEC_NINT-1)) goto bitvec_set_end; ... }` lets a
        node grow to BITVEC_NINT-1 entries when inserts do not collide, while a single collision
        forces a split at BITVEC_MXHASH — barely half that. The comment above it ("if there
        wasn't a hash collision, and this doesn't completely fill the hash, then just add it
        without worrying about sub-dividing and re-hashing") restates the code and omits the
        reason, which is that under the identity hash a dense run of sequential page numbers
        occupies distinct buckets, so a node can absorb nearly BITVEC_NINT sequential pages
        before splitting. That asymmetry is the whole point of the design.
Impact: The two thresholds look arbitrary and inconsistent to a later reader, who may "simplify"
        them and destroy the dense-workload behavior described in the file header — with no test
        that would notice, since correctness is unaffected.
Fix:    One sentence recording why the collision-free path uses a different, much higher
        threshold, plus the derivation of BITVEC_MXHASH = BITVEC_NINT/2.
```

```
[NOTE] 9. Comments and documentation, sqlite_bitvec.c:sqlite3BitvecTestNotNull — `i--; if( i>=p->iSize ) return 0;`
Issue:  Correctness here rests on deliberate unsigned wraparound: i==0 decrements to UINT32_MAX,
        which the `>=` then rejects — including in the extreme case iSize==UINT32_MAX, where the
        comparison is equal and the rejection survives by exactly one value. Nothing says so.
Impact: The line looks like an ordinary bounds check, and the obvious "cleanup" of hoisting the
        range test above the decrement, or switching to `>`, silently reintroduces an
        out-of-bounds read for bit 0.
Fix:    A one-line comment stating that the decrement is intended to wrap for i==0 and that `>=`
        (not `>`) is required for iSize==UINT32_MAX. The builtin test already calls
        sqlite3BitvecTest(pBitvec, 0) — reference that as the guarding case.
```

```
[NOTE] 4. Invariants stated as executable checks, sqlite_bitvec.c:sqlite3BitvecClear — pBuf
Issue:  "pBuf must be a pointer to at least BITVEC_SZ bytes of temporary storage" is a prose-only
        contract on a raw void*, enforced by nothing. The code memcpy's sizeof(p->u.aHash) bytes
        into it.
Impact: A caller passing a too-small buffer gets a silent heap overflow with no diagnostic in any
        build.
Fix:    At minimum, take the buffer size as a parameter and assert it, or in debug builds write a
        guard pattern past the required length and verify it before returning.
```

---

**Dimensions handled well** (no finding manufactured):

- **5. Independence of verification** — genuinely strong. `sqlite3BitvecBuiltinTest` checks the Bitvec against a plain linear byte array using its own SETBIT/CLEARBIT/TESTBIT macros, which share no code, no helper, and no representation with the implementation. This is a proper independent oracle, not a restatement of the implementation's own logic.
- **6. Testing the tests** — opcode 5 exists solely to set a bit in the reference array but *not* in the Bitvec, deliberately injecting a discrepancy to prove the final comparison loop is capable of failing. That is hand-rolled mutation testing built into the harness, and it is exactly the right instinct.
- **8. Test what you ship (test-only affordances)** — the entire test entry point is inside `#ifndef SQLITE_UNTESTABLE` and is compiled out; no production code path is gated on an "is testing" flag, and the shipped algorithm is the tested algorithm.
- **4. Validation versus assertion (the split itself)** — correctly separated. `sqlite3BitvecTest` performs a real runtime range check that survives NDEBUG, while `sqlite3BitvecSet` uses asserts for a caller contract it explicitly documents. No security- or correctness-relevant check is delegated to an assert that disappears in release. The one gap is Clear, filed above.
- **Boundary probes in the harness** — `sqlite3BitvecTest(0,0)`, `sqlite3BitvecTest(pBitvec, sz+1)`, `sqlite3BitvecTest(pBitvec, 0)` and the size check are deliberate out-of-range and NULL-argument cases folded into the return value, and the explicit `sqlite3BitvecSet(0,1)` / `sqlite3BitvecClear(0,1,pTmpSpace)` NULL probes are there on purpose. That is more boundary discipline than most code of this age carries.

---

```
Verdict: The happy path of this code is trustworthy and unusually well verified for its
vintage — it has a real independent oracle, a built-in mutation check, and deliberate
NULL/out-of-range probes, and its structure (pure logic over a self-contained 512-byte node,
no clock, no I/O, no globals other than the allocator) is inherently testable. Its failure
paths are not trustworthy in the same way. Every error return in the file is an allocation
failure, and the only verification present here cannot produce one: the builtin test abandons
the run the instant a Set fails, so the state of a Bitvec after a failed rehash — a state in
which bits are demonstrably dropped, because the hash is cleared before the reinsertions are
known to succeed — has never been observed by any check in this file, and the contract for it
is written down nowhere. Around that sit three unbounded probe loops whose termination depends
on a one-slot margin that no assert expresses, a Clear that will write out of bounds for an
out-of-range index with neither a check nor a documented precondition, and an iDivisor
computation that overflows into unbounded recursion at the top of the u32 range with no marker
saying anyone considered it. The pattern is consistent: what the author expected to happen is
well tested; what the author expected never to happen is neither checked nor marked. The
comments compound this by documenting derived limits that are wrong on 64-bit builds, so the
next reader will reason from bad numbers.

Highest-leverage next steps:
1. Make the OOM path in sqlite3BitvecSet produce, deliberately and repeatedly, the state it can
   produce in production: fail allocation N for every N across a rehash, and after each failure
   assert a stated property about the surviving object (every previously-set bit still readable,
   or an explicit documented allowance that bits are lost) plus a clean Destroy. This is the one
   change that converts an entire untested failure class into a verified one.
2. Add the three missing executable invariants — assert( i<=p->iSize ) in sqlite3BitvecClear,
   assert( p->nSet<BITVEC_NINT ) before each hash probe loop, and assert( p->iDivisor>0 ) after
   the divisor is computed (with the overflow-free computation) — then write a test for each that
   confirms it actually fires when violated. Cheap to add, and they encode knowledge currently
   held by nobody.
3. Replace sqlite3_randomness in opcodes 3 and 4 with a seeded, replayable PRNG whose seed rides
   in the opcode program, so that the generative half of this suite produces reproducible,
   permanently-archivable regression cases instead of unrepeatable one-off failures.
4. Add deterministic boundary programs expressed in terms of the macros rather than literals:
   sz at BITVEC_NBIT and BITVEC_NBIT+1, nSet driven to exactly BITVEC_NINT-2 and BITVEC_NINT-1 to
   hit both distinct entries into bitvec_set_rehash, and a stride-BITVEC_NINT program to exercise
   the identity hash's worst case on both pointer sizes.
```