# Comprehensive Testing Review — `sqlite_bitvec_stripped.c`

---

```
[CRITICAL] 5/6 Independence of verification & testing the tests, whole file
Issue:  There is no test code of any kind in this change — no unit tests, no
        self-test entry point, no reference oracle, no fixtures. The structure has
        three mutually exclusive internal representations (aBitmap, aHash, apSub)
        and transitions between them, and not one of those transitions is
        demonstrated to work.
Impact: Every finding below is undetectable. Concretely: flip
        `p->u.aHash[h]==i` to `!=` in sqlite3BitvecSet, or change
        `h = (h+1) % BITVEC_NINT` to `h = (h+2) % BITVEC_NINT` in
        sqlite3BitvecTestNotNull, and nothing turns red. The core lookup logic
        could be entirely broken and this would still merge.
Fix:    Add a self-test driver that runs a randomized operation sequence
        (set/clear/test, seeded and replayable) against a structurally
        independent oracle: a plain `unsigned char*` array of iSize/8 bytes
        indexed directly, with no shared helpers. After every operation compare
        all bits, not just the one touched. Run it at sizes that force each
        representation: iSize=1, iSize=BITVEC_NBIT (bitmap only),
        iSize=BITVEC_NBIT+1 (hash), and a size large enough to force at least
        two levels of apSub sub-division.
```

```
[CRITICAL] 4 Invariants as executable checks, sqlite3BitvecSet / sqlite3BitvecClear
Issue:  Both functions do `i--` and then index the bitmap with no bounds check
        and no assertion. sqlite3BitvecTestNotNull has `if( i>=p->iSize ) return 0;`
        — Set and Clear have nothing equivalent. The preconditions `i>0` and
        `i<=p->iSize` exist only as an (incorrect, see below) prose comment.
Impact: `sqlite3BitvecSet(p, i)` with i > p->iSize and p->iSize <= BITVEC_NBIT
        executes `p->u.aBitmap[i/8] |= 1 << (i&7)` with an unbounded index — an
        out-of-bounds heap write at an attacker-influenceable offset up to
        ~512MB past a 512-byte allocation. `sqlite3BitvecSet(p, 0)` underflows to
        0xFFFFFFFF and does the same. sqlite3BitvecClear(p, 0) performs the same
        OOB access as a read-modify-write. This is heap corruption reachable from
        the public API with no diagnostic.
Fix:    Add `assert( i>0 ); assert( i<=p->iSize );` at the top of Set and
        `assert( i>0 )` in Clear (internal invariant checks, compiled out in
        release — the caller is trusted code, so this is not input validation).
        Add tests that would trip them: Set(p,0), Set(p,p->iSize+1),
        Clear(p,0). Run those tests under a sanitizer with asserts disabled to
        confirm the OOB write is real and then confirm the assert build catches it.
```

```
[CRITICAL] 3 Failure paths and fault injection, sqlite3BitvecSet, bitvec_set_rehash block
Issue:  The rehash path copies aHash to a stack buffer, `memset`s the union,
        sets iDivisor, then re-inserts every value via recursive
        sqlite3BitvecSet calls, OR-ing the results into `rc`. If any of those
        recursive calls hits SQLITE_NOMEM_BKPT from sqlite3BitvecCreate, the
        remaining values are still attempted, the ones that failed are silently
        dropped, and aiValues is freed. The only surviving record of those bits
        is gone. No test injects allocation failure anywhere in this file.
Impact: A single failed sub-bitvec allocation permanently loses up to
        BITVEC_NINT (124) previously-set bits, and the function returns a
        bitwise-OR of result codes rather than a well-defined one. Any caller
        relying on "bit was set ⇒ test returns true" gets a false negative that
        no assertion or log records. Additionally: the recursive
        `sqlite3BitvecCreate` failure path, the `sqlite3StackAllocRaw` failure
        path, and the "retry after partial failure" behaviour have zero coverage
        — the error branches are checked in code and never produced in any test.
Fix:    Add systematic OOM injection: fail the Nth allocation for N = 1..M until
        no injection point remains reachable. For each N assert (a) the return
        code is exactly SQLITE_NOMEM_BKPT, (b) sqlite3BitvecDestroy frees
        everything with no leak, and (c) explicitly document and test what the
        post-failure contents are — currently "arbitrary subset of the previous
        contents", which should either be made all-or-nothing or stated in the
        comment as an accepted, tested behaviour.
```

```
[CRITICAL] 2 Coverage depth (boundary values), sqlite3BitvecSet:
           `p->iDivisor = (p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR;`
Issue:  This addition overflows u32 when iSize > UINT32_MAX - (BITVEC_NPTR-1),
        i.e. for every iSize in [0xFFFFFFC3, 0xFFFFFFFF] on LP64 (NPTR=62).
        0xFFFFFFFF + 61 wraps to 60; 60/62 = 0, so iDivisor becomes 0. The
        struct comment says "Max iSize is 4,294,967,296" — the exact region that
        breaks is the one the comment claims is supported, and it is untested.
Impact: With iDivisor==0 the `while((p->iSize > BITVEC_NBIT) && p->iDivisor)`
        loop never runs, so the node stays in hash mode with a freshly zeroed
        table but a stale, non-zero nSet. Every subsequent rehash zeroes the
        table again while nSet keeps climbing: set bits are silently discarded in
        an unbounded loop, and the nSet-vs-occupied-slots invariant is
        permanently violated. Silent data loss, no error returned.
Fix:    Compute the divisor without overflow, e.g.
        `p->iDivisor = p->iSize/BITVEC_NPTR + ((p->iSize%BITVEC_NPTR)!=0);`
        and add `assert( p->iDivisor>0 );` immediately after. Add boundary tests
        at iSize = 0xFFFFFFFF, 0xFFFFFFC3, 0xFFFFFFC2 that set enough bits to
        force at least one rehash, then verify every set bit still reads back.
```

```
[MAJOR] 4 Invariants as executable checks, sqlite3BitvecTestNotNull / Set / Clear probe loops
Issue:  Three unbounded linear probes — `while( p->u.aHash[h] )` in
        TestNotNull, the `do{...}while( p->u.aHash[h] )` in Set, and
        `while( p->u.aHash[h] )` in Clear — terminate only because the hash table
        is guaranteed never to be completely full. That guarantee rests on nSet
        accurately counting occupied slots and never exceeding BITVEC_NINT-1.
        Nothing states or checks this.
Impact: If nSet ever under-counts (a rehash that forgets to reset it, a future
        edit to the Clear rebuild, or the iDivisor==0 case above), these loops
        spin forever with no bound and no diagnostic — a hang inside a database
        engine, indistinguishable from a deadlock.
Fix:    Add `assert( p->nSet < BITVEC_NINT );` at the top of the hash branches
        and a debug-only helper that counts non-zero aHash slots and asserts it
        equals p->nSet, called after every Set and Clear in the test build. Add a
        test that fills a hash node to exactly BITVEC_NINT-1 entries and then
        probes for an absent key, proving the loop still terminates at the
        densest legal state.
```

```
[MAJOR] 1 Testability as a design objective, sqlite3MallocZero / sqlite3StackAllocRaw call sites
Issue:  Allocation is invoked directly from inside the algorithm with no
        injectable seam. The only substitution point is the process-global
        allocator, which cannot express "fail the third allocation of this
        particular rehash" without a test-only global allocator shim that this
        file neither provides nor references.
Impact: The failure paths flagged above cannot be tested at all without
        restructuring or a build-level shim — which is precisely why they are
        untested. This is a design property, not an oversight of the test author.
Fix:    Introduce a compiled-out-in-release fault-injection counter (a
        test-build-only wrapper around the two allocation calls that fails the
        Nth call), and assert in the release build that the hook is absent. Then
        drive the N-loop described in the OOM finding.
```

```
[MAJOR] 2 Coverage depth (independent effect of each operand), sqlite3BitvecSet:
        `while((p->iSize > BITVEC_NBIT) && p->iDivisor)`
Issue:  iDivisor is assigned in exactly one place, inside a branch only
        reachable when iSize > BITVEC_NBIT, and is otherwise zero from
        sqlite3MallocZero. So `p->iSize > BITVEC_NBIT` can never be false while
        `p->iDivisor` is true. The first operand cannot be shown to
        independently affect the outcome — no input exists that exercises it.
        Test and Clear loop on `while( p->iDivisor )` alone, so the three
        traversals are also not textually identical, inviting future divergence.
Impact: Either the condition is redundant (dead sub-expression masquerading as a
        safety check) or the invariant it implies is real and undocumented.
        Nobody can tell which, and no test distinguishes them. A future change
        that makes them disagree will be caught by nothing.
Fix:    Replace with `while( p->iDivisor )` to match Test and Clear, and add
        `assert( p->iDivisor==0 || p->iSize>BITVEC_NBIT );` to state the real
        invariant. If the operand is genuinely load-bearing, add the test that
        reaches iDivisor!=0 with iSize<=BITVEC_NBIT.
```

```
[MAJOR] 8/10 Test what you ship, BITVEC_TELEM and BITVEC_HASH macro definitions
Issue:  Two tuning knobs are documented as user-adjustable and only one
        configuration is ever built. (a) The comment invites setting
        BITVEC_TELEM to "the natural word size of your CPU", but the bit
        manipulation uses `1 << (i&(BITVEC_SZELEM-1))` — an `int` shift, which
        is undefined behaviour for SZELEM >= 32, i.e. for exactly the change the
        comment recommends. (b) BITVEC_HASH is invoked as `BITVEC_HASH(i++)`;
        the macro is safe only because it uses X exactly once, yet the comment
        invites changing the multiplier, and any replacement that mentions X
        twice (as most real hashes do) silently double-increments i.
Impact: Both documented modifications produce UB or wrong results with no
        compile error and no failing test. The shipped configuration is the only
        one anyone has ever verified, while the comments assert otherwise.
Fix:    Use `((BITVEC_TELEM)1) << (i&(BITVEC_SZELEM-1))`, add a static assertion
        that BITVEC_SZELEM is a power of two and that BITVEC_USIZE divides evenly
        by sizeof(BITVEC_TELEM), sizeof(u32) and sizeof(Bitvec*), and add
        `/* X must be evaluated exactly once: call sites pass i++ */` above
        BITVEC_HASH. If the alternate configurations are supported, build and run
        the suite under each in CI; if not, delete the invitation from the comment.
```

```
[MAJOR] 5 Independence of verification (round-trip property), sqlite3BitvecCreate(0) + Set/Test
Issue:  The most basic property of this data structure — set(i) implies test(i),
        and clear(i) implies !test(i), for all i in the valid range — is nowhere
        expressed as a check. It is currently false at the boundary:
        Create(0) followed by Set(p,1) writes aBitmap[0] and returns SQLITE_OK,
        while Test(p,1) computes i=0, sees 0>=iSize, and returns 0.
Impact: Set and Test disagree about the valid range, silently. Any caller that
        constructs a zero- or small-sized bitvec (an empty database, a
        transaction with no pages yet) can record a bit that can never be read
        back, and gets no error saying so.
Fix:    Add a property test asserting set/test/clear round-trip over all i in
        [1, iSize] and rejection/assert-fire for i=0 and i=iSize+1, run at
        iSize = 0, 1, 7, 8, 9, BITVEC_NBIT-1, BITVEC_NBIT, BITVEC_NBIT+1. Add
        metamorphic checks that a batch of sets equals the same sets applied one
        at a time, and that set-then-clear returns the structure to a state
        indistinguishable from never having set the bit.
```

```
[MAJOR] 7 Fuzzing and adversarial input, sqlite3BitvecSet key distribution
Issue:  BITVEC_HASH is the identity modulo BITVEC_NINT, justified by "empirical
        testing" that appears nowhere in the tree and cannot be reproduced or
        re-run. Collision behaviour is therefore entirely determined by the
        caller's key pattern, and no test uses anything but (presumably)
        sequential or random keys.
Impact: A strided key sequence where i ≡ constant (mod BITVEC_NINT) — trivially
        produced by a table scan with a fixed page stride — collides on every
        insert, degrading each Set to an O(NINT) probe and forcing premature
        sub-division and memory growth. Nothing detects this and no test would
        show the regression if the hash were made worse.
Fix:    Add a generative test that draws key sequences from several
        distributions (sequential, reverse, strided by BITVEC_NINT and by
        BITVEC_NINT±1, clustered, random) with a recorded seed, comparing
        against the reference oracle. Record the empirical collision experiment
        as a runnable test rather than a comment, or delete the claim.
```

```
[MINOR] 9 Documentation of contracts, sqlite3BitvecClear, parameter pBuf
Issue:  pBuf is undocumented. It must be at least sizeof(p->u.aHash)
        (BITVEC_USIZE) bytes and suitably aligned for u32, and it is touched
        only when p->iSize > BITVEC_NBIT — so a caller can pass NULL and get
        away with it until the bitvec crosses into hash representation.
Impact: An undersized or misaligned buffer causes silent memory corruption or
        UB, and the NULL case is a latent bug that only manifests once a
        transaction touches more than BITVEC_NBIT pages. No test passes a
        deliberately undersized, misaligned, or NULL pBuf.
Fix:    Document the size and alignment requirement in the function comment, and
        add tests that clear a bit on both a bitmap-mode and hash-mode bitvec,
        including a poisoned/guarded pBuf to prove nothing is written past
        BITVEC_USIZE bytes.
```

```
[MINOR] 2 Coverage depth (boundary values), sqlite3BitvecSet hash-fill thresholds
Issue:  Two independent thresholds govern representation changes:
        `p->nSet<(BITVEC_NINT-1)` on the no-collision path and
        `p->nSet>=BITVEC_MXHASH` at bitvec_set_rehash. The no-collision path
        deliberately bypasses the MXHASH check, so the table can legally exceed
        MXHASH entries. This is subtle, load-bearing, and has no test at any of
        its four boundary values.
Impact: An off-by-one in either comparison (`<` to `<=`, `>=` to `>`) changes
        when sub-division occurs and, at the NINT-1 boundary, whether a free
        slot is guaranteed. Nothing would fail.
Fix:    Add tests that drive nSet to exactly MXHASH-1, MXHASH, BITVEC_NINT-2 and
        BITVEC_NINT-1 via colliding and non-colliding keys respectively, and
        assert which representation the node is in afterwards plus full
        read-back of every inserted value. Add a comment explaining why the
        no-collision path may safely skip the MXHASH check (identity hash ⇒ an
        empty slot means the key is absent).
```

```
[MINOR] 4 Invariants / API contract consistency, sqlite3BitvecSize
Issue:  Every other entry point tolerates a NULL Bitvec (Test, Set, Clear,
        Destroy all check). sqlite3BitvecSize dereferences p unconditionally,
        with no assert and no comment stating the precondition. Relatedly,
        `if( p==0 ) return SQLITE_OK;` in Set reports success for an operation
        that did not happen.
Impact: An inconsistent contract that readers will guess wrong about: a NULL
        that is harmlessly ignored by four functions crashes in the fifth, and a
        NULL passed to Set is silently reported as a successful write.
Fix:    Add `assert( p!=0 );` to sqlite3BitvecSize and a one-line comment on
        Set stating that a NULL bitvec means "tracking disabled, success is the
        intended answer". Add tests calling each entry point with NULL.
```

```
[MINOR] 6 Testing the tests, sqlite3BitvecClear hash-rebuild loop
Issue:  Clear in hash mode destroys and rebuilds the entire table. The
        reinsertion order differs from the original incremental insert order, so
        the resulting probe layout differs. Correctness of subsequent lookups
        depends on that being irrelevant — true for full-rebuild linear probing,
        but asserted nowhere and tested nowhere.
Impact: A clear of one bit could silently make other bits unfindable, and the
        only symptom would be a false negative from Test. No test clears a bit
        from a densely populated hash node and then verifies every remaining bit.
Fix:    Add a test that fills a hash node to MXHASH entries with deliberately
        colliding keys, clears one from the middle of a probe chain, and then
        asserts all remaining keys still test true and nSet equals the true
        occupied count. Confirm the test fails if the `aiValues[j]!=(i+1)`
        comparison is mutated.
```

```
[NOTE] 9 Comments and documentation, sqlite3BitvecCreate and struct Bitvec
Issue:  Several comments are wrong or truncated. "able to handle bits between 0
        and iSize" — bit 0 is invalid; the range is 1..iSize, and this exact
        confusion is what the missing bounds check above turns into heap
        corruption. "Return 0 on success and an error code if" and "Return the
        value of the iSize parameter specified when Bitvec *p" are cut off
        mid-sentence. "Max iSize is 4,294,967,296" is not representable in u32.
        "Max is BITVEC_NINT ... this would be 125" and "this would be
        34,359,739" are correct only on ILP32; on LP64 the values are 124 and
        69,273,667, because BITVEC_NPTR depends on sizeof(Bitvec*).
Impact: A reader trusting these comments will write out-of-range calls, and the
        platform-dependent constants make the struct look more deterministic
        than it is. Comments that are wrong are worse than absent.
Fix:    Correct the valid range to [1, iSize], complete the truncated sentences
        (naming SQLITE_NOMEM_BKPT and the preconditions), and express the
        derived constants as formulas noting their dependence on
        sizeof(Bitvec*) rather than hard-coding one platform's numbers.
```

```
[NOTE] 8 Test what you ship, BITVEC_SZ / BITVEC_USIZE macros
Issue:  The BITVEC_USIZE derivation assumes the three-u32 header plus the union
        fits within BITVEC_SZ under the target's padding and alignment rules.
        Nothing enforces sizeof(Bitvec) <= BITVEC_SZ.
Impact: On a platform with different alignment the object silently exceeds its
        512-byte budget — no corruption, since allocation uses sizeof(*p), but
        the memory-footprint contract the whole design exists to satisfy is
        quietly violated and no build fails.
Fix:    Add a static assertion that sizeof(Bitvec) <= BITVEC_SZ and that
        sizeof(p->u.aHash) == sizeof(p->u.apSub) — the rehash path memcpys with
        one size and memsets with the other, and relies on them being equal.
```

**Dimensions handled adequately:** sqlite3BitvecDestroy's recursive teardown is straightforwardly correct and NULL-tolerant at every level — no finding.

---

```
Verdict: This code cannot be trusted, not because the algorithm is wrong — it is
the well-worn three-representation bitvec and the logic reads as sound — but
because nothing here can distinguish that from the alternative. There is not one
test, not one assertion, and not one seam for injecting the allocation failures
that the code explicitly handles. The assertions that would normally document the
1..iSize precondition are absent, which converts an internal contract into a
reachable out-of-bounds heap write; the iDivisor computation overflows in exactly
the size range the comments advertise as supported, silently discarding set bits;
and an OOM partway through a rehash destroys up to 124 recorded bits with no
signal to the caller. Each of those is a defect that the missing self-test with an
independent oracle would very likely have surfaced on the first run. Until the
suite exists and has been shown to fail when the code is broken, the correct
assumption is that this structure is broken, and there is currently no experiment
anyone can run to change that assumption.

Highest-leverage next steps:
1. Add the randomized, seeded op-sequence self-test against a plain byte-array
   oracle, run at sizes that force bitmap, hash, and multi-level apSub
   representations. This single harness would exercise every finding above except
   the OOM paths, and it is the only thing here that constitutes independent
   verification.
2. Restore the `assert( i>0 ); assert( i<=p->iSize );` preconditions in
   sqlite3BitvecSet and `assert( i>0 )` in sqlite3BitvecClear, and add the
   out-of-range tests that trip them — closing the heap-corruption path.
3. Add per-call allocation fault injection and run the "fail the Nth allocation"
   loop across sqlite3BitvecSet, asserting on each iteration that the return code
   is exactly SQLITE_NOMEM_BKPT, that no bits are lost or that the loss is
   documented and intended, and that Destroy leaks nothing.
4. Fix the iDivisor overflow, assert iDivisor>0 after assignment, and add the
   iSize=0xFFFFFFFF boundary test that currently loses data.
5. Mutation-test the resulting suite by hand: flip `==` to `!=` in the hash probe,
   change `h>=BITVEC_NINT` to `h>BITVEC_NINT`, and change
   `nSet<(BITVEC_NINT-1)` to `<=`. If any of those still passes, the suite is not
   yet doing its job.
```