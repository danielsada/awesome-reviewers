# safety-critical-certification-review.md

Fixture: `sqlite_bitvec_stripped.c`  
Elapsed: 298s

---

# Safety Critical Certification Review — `sqlite_bitvec_stripped.c`

```
Component:              Bitvec — fixed-length page bitmap recording which database pages
                        have already been journalled during a write transaction.
                        (Create / Test / Set / Clear / Destroy / Size, plus the macro
                        family that fixes the structure's geometry.)

Consequence of failure: Two distinct hazards, both severe and both silent.
                        (1) Integrity: a bit that reads set when the page was not
                        journalled causes the pager to skip saving that page's original
                        content. A crash or rollback then leaves a partially-updated
                        database that reports success and is permanently, silently
                        corrupt. This reaches every end user of every application
                        embedding this engine, and it reaches them after the fact, with
                        no announcement.
                        (2) Memory safety: three of the five entry points index a
                        512-byte heap object with a caller-supplied 32-bit value under an
                        unwritten, unenforced precondition. Violating it is an
                        out-of-bounds write at an attacker-influenceable offset of up to
                        ~512 MB, or a wild pointer dereference. In a process that embeds
                        this library, that is a memory-corruption primitive.

Assurance level applied: Severe-major (DO-178B Level B equivalent), justified as follows:
                        failure produces permanent, undetected loss of user data plus a
                        memory-safety exposure, but does not by itself directly injure a
                        person. At this level I am demanding: written high-level and
                        low-level requirements including failure, range and capacity
                        clauses; bidirectional trace; requirements-based normal-range AND
                        robustness testing; statement and decision coverage across the
                        component with condition-level (MC/DC-equivalent) evidence on the
                        compound rehash and probe conditions, because that is where a
                        false-positive bit can be born; verification independent of the
                        author; and analytical bounds on recursion, stack and loop
                        termination.
                        If this component is deployed inside a system where the corrupted
                        database drives a safety function (avionics, automotive, infusion
                        pump, rail), restate this as Level A and treat every Major below
                        as Critical. The file itself contains nothing that would let a
                        reader determine which case applies. That is finding MAJOR-7.

Evidence available:     The source text and its comments. Nothing else. I examined the
                        macro arithmetic, the descent invariant, the hash insertion and
                        probing paths, the rehash path, and the recursion structure, and
                        I derived what is stated below directly from the code.

Evidence absent:        No requirements document of any kind. No design description. No
                        trace matrix in either direction. No test cases — not one, at any
                        level. No coverage measurement and therefore no coverage-gap
                        analysis. No review records. No defect history. No build or
                        baseline identification, no tool or toolchain versions, no target
                        ABI declaration. No coding standard and no enforcement of one.
                        Not a single executable assertion: the file contains zero runtime
                        checks of its own invariants.
                        The correct verdict for this component is therefore
                        UNSUBSTANTIATED as a whole. Everything below refines that.
```

---

## Findings

```
[CRITICAL] 4 (robustness) / 1 (requirements), sqlite3BitvecSet()
Gap:      The function performs no validation of `i` whatsoever. It executes `i--` and
          then uses the result to index memory. There is no `i>0` check, no `i<=p->iSize`
          check, and no assertion. Two concrete failures:
          (a) i==0 → `i--` wraps to 0xFFFFFFFF. With iDivisor==0 and iSize<=BITVEC_NBIT
              the code executes `p->u.aBitmap[4294967295/8] |= ...`, a write roughly
              536 MB past a 512-byte heap allocation.
          (b) i>iSize with iDivisor!=0 → `bin = i/p->iDivisor` is no longer provably
              less than BITVEC_NPTR, so `p->u.apSub[bin]` reads a pointer from outside
              the union and then either dereferences it or overwrites it with a freshly
              allocated pointer.
          By contrast sqlite3BitvecTestNotNull() does check `if( i>=p->iSize ) return 0;`.
          The three entry points therefore disagree about their own contract, and nothing
          records which one is right.
Hazard:   Heap corruption at a caller-controlled offset, from a value that in the real
          system is derived from a page number and thus ultimately from file content.
          Reaches the whole hosting process. Silent: nothing detects or reports it.
Evidence: The descent arithmetic IS safe once the index is in range — I verified that
          bin = i/iDivisor < NPTR whenever i < iSize, because iDivisor*NPTR >= iSize by
          construction of `(iSize+NPTR-1)/NPTR`, and that each child is created with
          iSize == parent's iDivisor so the invariant holds inductively down to the leaf.
          That establishes safety *conditional on the precondition*. It establishes
          nothing about whether the precondition holds, because the precondition has
          never been written down.
Fix:      (1) Write the low-level requirement: "sqlite3BitvecSet shall be called only
          with 1 <= i <= p->iSize; the behaviour for any other value is undefined."
          (2) Enforce it in the delivered build, not only in a debug build: reject
          out-of-range i and return an error, or make the range check unconditional. A
          precondition enforced only by `assert` is not enforced in the artifact you
          ship, and this is a Level B path.
          (3) Add robustness test cases at i==0, i==1, i==iSize, i==iSize+1, i==UINT32_MAX
          for each of the three internal representations (bitmap, hash, subdivided).
```

```
[CRITICAL] 8 (data coupling) / 3 (derived requirements), sqlite3BitvecClear()
Gap:      The signature takes `void *pBuf` and the comment says only "Clear the i-th bit."
          The function then does `memcpy(aiValues, p->u.aHash, sizeof(p->u.aHash))` into
          it. There is a hard, unwritten obligation on the caller — supply a writable
          buffer of at least BITVEC_USIZE bytes (496 on LP64, 500 on ILP32) — that
          appears in no comment, no signature, no assertion and no check. pBuf is not
          even checked against NULL, and it is only touched on the hash branch, so a
          caller that passes a short buffer or NULL will work perfectly until the bitvec
          happens to exceed BITVEC_NBIT bits.
          Compounding it: Clear, like Set, performs no range check on `i` at all — not
          even the root `i>=p->iSize` check that Test has. Clear(p,0) is a wild write.
Hazard:   A caller-supplied undersized buffer produces a stack or heap overflow of up to
          ~496 bytes with data the attacker partially controls, on a code path that only
          activates for larger transactions — i.e. it will pass every small-scale test
          and fail in production. The unchecked index is a second, independent wild write.
Fix:      (1) Write the requirement into the interface: state the minimum buffer size in
          terms of the same macro the memcpy uses, so the two cannot drift.
          (2) Better: remove the coupling. Have Clear allocate or use a member buffer, or
          pass an explicit length and validate it.
          (3) Add the same precondition and range enforcement as CRITICAL-1.
          (4) Test case: Clear on a hash-representation bitvec with a buffer of exactly
          the required size, guarded by a redzone, and a case at the size boundary.
```

```
[CRITICAL] 4 (requirements-based testing) / 5 (structural coverage), whole component
Gap:      There is no test evidence of any kind, and therefore no coverage evidence, for
          a state machine with three internal representations (bitmap / hash / recursive
          subdivision) and two transitions between them (bitmap→hash by size at Create,
          hash→subdivided by the rehash path). The transition logic is the only place in
          this component where a *false positive* bit can be created, and a false positive
          is the data-loss hazard. It is the least reachable code in the file: it requires
          a bitvec larger than BITVEC_NBIT bits plus a specific density of set bits before
          `bitvec_set_rehash` executes at all.
Hazard:   A defect in the rehash path — a value dropped, a value duplicated into the
          wrong subtree, an index off by one across the 1-based/0-based boundary that this
          code crosses four times (`i++` inside BITVEC_HASH, `aiValues[j]-1`,
          `aiValues[j]!=(i+1)`) — silently changes which pages the pager believes are
          journalled. A dropped bit costs performance. An added or misplaced bit costs the
          user their database, without any error being raised.
Evidence: None. The code is plausible and internally consistent, and I found no defect in
          the rehash arithmetic by reading it. That is not evidence. Reading confirms my
          own model of the code, which is exactly the failure mode dimension 7 exists to
          prevent.
Fix:      Build a differential oracle: a trivially-correct reference bitmap (a plain byte
          array) driven by the same pseudo-random operation sequence as the Bitvec, with
          full comparison after each operation. Drive it with sequences chosen to force
          each representation and each transition — in particular sizes just below and
          just above BITVEC_NBIT, and set-densities that cross BITVEC_MXHASH — and with
          adversarial patterns (strictly sequential, strictly stride-NINT, and reverse)
          because the hash function is the identity and linear probing degenerates under
          exactly those. Then measure coverage against it and analyse every gap.
```

```
[CRITICAL] 7 (independence of verification), whole component
Gap:      There is no evidence that any person other than the author has examined this
          code against stated criteria, and no criteria are stated. Additionally, every
          executable statement of intent has been removed: the file contains not one
          assertion. The invariants this code depends on for memory safety —
          `1 <= i <= iSize`, `iDivisor != 0 implies the union holds apSub`,
          `nSet == number of occupied slots in aHash` — exist only in the head of whoever
          wrote it.
Hazard:   The defect class that survives here is precisely the one a single author cannot
          catch: a wrong shared assumption, which shapes the code and the test identically.
          At Level B this component requires verification independent of the author.
Fix:      Record the invariants as assertions, so they are checked rather than believed.
          Have the requirements-based tests specified by someone who has not read this
          implementation, from the requirements alone. Produce a review record naming what
          was examined and against which criteria — approval alone is not a record.
```

```
[MAJOR] 3 (derived requirements), header comments on struct Bitvec
Gap:      The recorded bounds are wrong for a 64-bit target, and nothing in the file
          declares which target the numbers describe. With BITVEC_SZ 512:
            ILP32 (4-byte pointer): USIZE=500, NPTR=125, NINT=125, NBIT=4000, MXHASH=62
            LP64  (8-byte pointer): USIZE=496, NPTR=62,  NINT=124, NBIT=3968, MXHASH=62
          The comments assert "nSet ... Max is BITVEC_NINT. For BITVEC_SZ of 512, this
          would be 125" and "Max iDivisor is max(u32)/BITVEC_NPTR + 1 ... would be
          34,359,739". Both are the ILP32 values. On LP64 the corresponding numbers are
          124 and 69,273,666. The derived requirements were computed once, for a
          configuration that is no longer the common one, and never revisited.
Hazard:   These constants are the documented capacity limits of a safety-relevant data
          structure. Anyone sizing, analysing or reviewing against them is reasoning about
          a build that is not the delivered build. The subdivision fan-out differs by a
          factor of two between targets, which also changes tree depth and therefore
          worst-case stack usage.
Fix:      Delete the hard-coded numbers or generate them; state the bounds symbolically.
          Add a static assertion that sizeof(Bitvec) == BITVEC_SZ — currently the central
          geometric assumption of the whole file is checked by nothing. Re-derive and
          record the bounds per supported ABI, and state which ABIs are supported.
```

```
[MAJOR] 3 (derived requirements) / 1 (testable requirements), sqlite3BitvecSet(), fast path
Gap:      BITVEC_MXHASH is documented as "Maximum number of entries in hash table before
          sub-dividing and re-hashing" = BITVEC_NINT/2 = 62. The code does not implement
          that. When the initial probe finds an empty slot AND nSet < BITVEC_NINT-1,
          control jumps straight to `bitvec_set_end`, incrementing nSet without ever
          consulting BITVEC_MXHASH. A collision-free insertion sequence therefore drives
          nSet to BITVEC_NINT-1 (123 on LP64), twice the documented ceiling, and the
          table runs at ~99% occupancy with linear probing and an identity hash.
Hazard:   The documented load-factor bound is not the enforced one. Any timing or
          capacity analysis based on the comment is invalid: insertion cost near full
          occupancy is O(NINT) per operation, not amortised constant. This is a
          performance cliff on the pager's hot path, reached by exactly the workload
          (sequential page numbers, since BITVEC_HASH is `X*1`) that a real transaction
          produces.
Evidence: Read directly from the two `goto` targets. This is not a suspicion; the
          documented invariant and the code disagree.
Fix:      Decide which is the requirement — the 50% ceiling or the 99% one — write it
          down, and make the code match. Add a test that asserts the maximum observed
          nSet before subdivision, so the two cannot silently diverge again.
```

```
[MAJOR] 4 (failure behaviour), sqlite3BitvecSet(), rehash path
Gap:      Two defects in the failure path, neither covered by any requirement.
          (a) `rc |= sqlite3BitvecSet(p, aiValues[j]);` combines status codes with bitwise
              OR. The result of OR-ing two distinct non-zero status values is a third
              value that may name a different error or no error at all.
          (b) The rehash copies the hash table out, zeroes the union, sets iDivisor, and
              then re-inserts. If any re-insertion fails on allocation, the loop
              *continues*, the remaining values are attempted, and the function returns
              an error having already destroyed the old representation. Bits that were
              set before the call may now be clear, and there is no rollback and no
              record of which ones.
Hazard:   The caller sees an error code that may not be the error that occurred, applied
          to a structure that is now in a state neither the caller nor the requirements
          describe. If any caller treats the failure as recoverable and continues, the
          lost bits mean pages are re-journalled (benign) — but the state is
          unsubstantiated in the other direction too, and nothing verifies it.
Fix:      Return the first error rather than OR-ing. Write the requirement for behaviour
          under allocation failure during subdivision, stating explicitly what the caller
          may assume about the bitvec afterwards. Test it with a fault-injecting
          allocator that fails the Nth allocation, for N across the rehash loop.
```

```
[MAJOR] 9 (bounded resources), sqlite3BitvecSet() / sqlite3BitvecDestroy()
Gap:      Both functions recurse, and no bound on depth or stack consumption is stated,
          justified or measured. By analysis the depth is finite — iDivisor strictly
          decreases by a factor of BITVEC_NPTR per level, giving roughly
          ceil(32/log2(NPTR)) ≈ 6 levels on LP64 for a full u32 range — but that number
          appears nowhere and depends on the ABI (see MAJOR-5). Worse, each rehash frame
          holds a `sqlite3StackAllocRaw` buffer of sizeof(aHash) = ~496 bytes, which in
          some build configurations is a stack allocation, and rehashes can nest as a
          parent's re-insertions fill and subdivide a child.
Hazard:   Unmeasured stack growth on a path taken during a write transaction. On a
          constrained target — an embedded controller, a deeply nested call from a
          host application, a thread with a small stack — this is a stack overflow, which
          on many platforms is memory corruption rather than a clean fault.
Fix:      Compute and record the worst-case depth and worst-case stack per level for each
          supported ABI and each relevant build configuration. Test at the bound: build a
          bitvec spanning the full u32 range and force subdivision at every level while
          measuring stack high-water mark. State the requirement as a number.
```

```
[MAJOR] 9 (determinism) / 5 (coverage), hash probe loops
Gap:      Three loops iterate on the contents of aHash with no independent bound:
          `do {...} while( p->u.aHash[h] )` in Set, `while( p->u.aHash[h] )` in Test, and
          the re-insertion probe in Clear. Each terminates only because at least one slot
          is always empty, which holds only if `nSet` exactly equals the number of
          occupied slots at all times. That accounting is spread across three functions
          (incremented in Set, reset and rebuilt in Clear, memset in the rehash) and is
          asserted nowhere.
Hazard:   If the accounting is ever wrong by one in the unsafe direction, Set and Test
          spin forever inside a database write. That is a hang, not a crash: no error, no
          diagnostic, no recovery. Under my own maxim that loud failure beats silent
          failure, this ranks above a comparable crash.
Fix:      Assert the invariant where it is established and where it is relied upon. Give
          each probe loop a hard iteration bound of BITVEC_NINT with a defined, loud
          failure when it is exceeded. Add a test that drives the hash to maximum
          occupancy (nSet == BITVEC_NINT-1) and then performs Test, Set and Clear on
          both present and absent keys.
```

```
[MAJOR] 2 (traceability), whole file
Gap:      Traceability does not exist in either direction, so no statement about what is
          verified can be made at all. Concretely visible symptoms:
          - sqlite3BitvecSize() dereferences p with no NULL guard, while Test, Set, Clear
            and Destroy all guard. Either the guard is required and this is a defect, or
            it is not required and four functions contain unrequired code. Nothing in the
            file lets a reviewer decide which.
          - sqlite3BitvecSet's descent condition is `(p->iSize > BITVEC_NBIT) &&
            p->iDivisor` while Test's and Clear's is `p->iDivisor` alone. This encodes an
            invariant ("iDivisor != 0 implies iSize > BITVEC_NBIT") that is documented
            nowhere; the asymmetry is either redundancy or a latent difference in
            behaviour, and no artifact says which was intended.
          - `pBuf` in Clear traces to no stated requirement (see CRITICAL-2).
Hazard:   Untraceable code in a component at this assurance level is unintended function:
          nobody asked for it, no test targets it, and a future change cannot be impact-
          assessed because the intent it serves is unrecorded.
Fix:      Write the low-level requirements for the five public functions, including the
          null-pointer contract for each, and the representation invariant relating
          iDivisor, iSize and the active union member. Then trace every line to one of
          them, and mark whatever does not trace as derived, with justification.
```

```
[MAJOR] 10 (configuration management), whole file
Gap:      The file carries no baseline identity: no version, no target ABI declaration, no
          compiler or option record, no statement of which configuration any future
          evidence would apply to. Because BITVEC_USIZE is defined in terms of
          sizeof(Bitvec*), the number of hash slots, the fan-out, the tree depth and the
          set of reachable branches all change with the target.
Hazard:   Coverage or test evidence produced on x86-64 does not transfer to a 32-bit
          target, because the branch structure being covered is not the same branch
          structure. A team can hold a green coverage report for a build that is not the
          build they ship, which is the specific way this evidence class fails silently.
Fix:      Identify the artifact and its baseline. State the supported ABIs. Produce and
          retain verification evidence per supported configuration, and record which
          evidence applies to which delivered binary.
```

```
[MAJOR] 1 (testable requirements), all interface comments
Gap:      The only requirement-like artifacts in the file are comments, and several are
          truncated mid-sentence, so they do not state a complete obligation:
            "Create a new bitmap object able to handle bits between 0 and iSize,"
            "Set the i-th bit.  Return 0 on success and an error code if"
            "Return the value of the iSize parameter specified when Bitvec *p"
          "an error code if" — if what? The failure behaviour of the only function in this
          file that can fail is a sentence fragment.
          Related: "Create ... bits between 0 and iSize" contradicts the implementation,
          which is 1-based (`i--` on entry to every accessor), so bit 0 does not exist and
          bit iSize does. And "Max iSize is 4,294,967,296" names a value not representable
          in the u32 field that holds it.
Hazard:   The index base is the single most defect-prone aspect of this component — the
          code converts between 1-based and 0-based representations at five separate
          points — and the only written statement of it is wrong. A caller reading these
          comments and passing bit 0 triggers CRITICAL-1.
Fix:      Replace the comments with complete requirements: index domain, error codes and
          the exact condition producing each, null-pointer behaviour, buffer obligations,
          and the capacity ceiling as an expression rather than a decimal literal.
```

```
[MINOR] 6 (dead code) / 11 (trust in evidence), BITVEC_HASH
Gap:      `#define BITVEC_HASH(X) (((X)*1)%BITVEC_NINT)` retains a multiply by one, kept
          alive by a comment claiming "Empirical testing showed that the *37 multiplier
          ... provided no fewer collisions than the no-op *1." The testing is cited as the
          justification for a design decision on a hot path; the record of it does not
          exist in anything I was given.
Hazard:   Low by itself. But this is the file's only appeal to empirical evidence, and it
          is unbacked — the decision cannot be re-assessed when the workload changes, and
          an identity hash with linear probing has a known degenerate case (dense
          sequential keys, which is exactly what page numbers are) that the cited testing
          may or may not have exercised.
Fix:      Either attach the collision measurement as a retained artifact naming the input
          distribution used, or remove the claim. Delete the `*1`.
```

```
[MINOR] 12 (conformance), sqlite3BitvecTestNotNull() and control flow in Set
Gap:      No coding standard is declared or enforced. Two specific constructs that a
          standard for this assurance level would exclude:
          (a) `u32 h = BITVEC_HASH(i++);` passes a side-effecting expression as a
              function-like macro argument. It is correct today only because BITVEC_HASH
              happens to evaluate X exactly once. Restoring the `*37` variant keeps that
              property; a future guard, cast or mask does not. The correctness of a
              memory-indexing expression rests on the current text of an unrelated macro.
          (b) `bitvec_set_rehash:` is entered by fall-through from the collision loop and
              by `goto` from inside the fast path, and `bitvec_set_end:` likewise. The
              function has multiple returns, two labels, nested branches and a recursive
              call. It is at the edge of what can be fully reviewed and fully covered as
              a unit, with no complexity limit declared against which to judge that.
Fix:      Declare a coding standard, enforce it with tooling in the pipeline rather than
          by reviewer attention, and record each deviation with a rationale. Remove the
          side effect from the macro argument. Consider splitting the hash-insert logic
          out of Set so that each unit is independently coverable.
```

```
[MINOR] 3 (derived requirements), BITVEC_SZ and struct comments
Gap:      Unjustified derived decisions: BITVEC_SZ = 512 is a magic constant with no
          recorded reasoning (page size? cache line? allocator bucket?), and the whole
          geometry depends on it. `sqlite3BitvecCreate` accepts iSize == 0 and never
          validates its argument. The struct comment "Should >=0 for apSub element" states
          a condition that is vacuously true for an unsigned type — an acceptance
          criterion that cannot fail, presumably intending "> 0".
Fix:      Record the rationale for 512 and the consequences of changing it. Define and
          enforce the valid domain of iSize. Correct or delete the vacuous constraint.
```

```
[NOTE] 1 / 12, naming and comment hygiene
Gap:      `nSet` is documented as "Number of bits that are set - only valid for aHash
          element", which is true but easy to misread as a global population count; the
          bitmap and subdivided representations maintain no such count. `BITVEC_TELEM` is
          described as something a tuner "may" change for performance, inviting a
          modification that alters BITVEC_NBIT and therefore the representation-transition
          threshold, with no note that doing so invalidates all existing verification
          evidence.
Fix:      Note the tuning parameters explicitly as configuration items whose change
          requires re-verification.
```

---

```
Substantiated:   - Given an in-range index, the descent in Test, Set and Clear cannot
                   index outside the union. I verified this: bin = i/iDivisor is provably
                   < BITVEC_NPTR because iDivisor is computed as ceil(iSize/NPTR), and
                   each child is created with iSize equal to the parent's iDivisor, so
                   i < iSize holds inductively at every level and i/BITVEC_SZELEM <
                   BITVEC_NELEM at the leaf. This is a genuine positive property of the
                   design — and it is entirely conditional on a precondition that the
                   code neither documents nor enforces (CRITICAL-1, CRITICAL-2).
                 - Recursion terminates. iDivisor strictly decreases with depth, so both
                   the Set rehash recursion and the Destroy recursion are finite.
                 - The hash probe loops terminate, provided nSet exactly tracks occupancy.
                   The design does keep at least one slot free: the fast path refuses to
                   increment past BITVEC_NINT-1 and diverts to rehash.
                 - Destroy recurses only when iDivisor != 0 and tolerates NULL children,
                   so it frees the tree without a null dereference — again conditional on
                   the unasserted invariant that iDivisor != 0 implies the union holds
                   apSub.

Unsubstantiated: - That Set, Test and Clear agree on any behaviour whatsoever. There is no
                   test, no oracle, and no requirement to compare them against.
                 - That the rehash path preserves the set of set bits. It looks correct.
                   Looking is not evidence, and this is the path where a false-positive
                   bit — the data-corruption hazard — would be created.
                 - That the three internal representations and the transitions between
                   them are ever exercised at all in any build.
                 - That the 1-based/0-based conversions, of which there are five, are
                   consistent at every boundary.
                 - That worst-case stack, recursion depth and per-operation latency are
                   within any budget, since no budget exists and nothing has been measured.
                 - That the component behaves correctly on any ABI other than the one
                   nobody has declared.
                 - That anyone other than the author has ever read this code closely.

Disproven:       - "Maximum number of entries in hash table before sub-dividing and
                   re-hashing" = BITVEC_NINT/2. The collision-free fast path reaches
                   BITVEC_NINT-1 (123 on LP64) without consulting BITVEC_MXHASH at all.
                 - "nSet ... Max is BITVEC_NINT.  For BITVEC_SZ of 512, this would be 125."
                   On LP64, BITVEC_NINT is 124 and the attainable maximum is 123.
                 - "Max iDivisor is max(u32)/BITVEC_NPTR + 1 ... For a BITVEC_SZ of 512,
                   this would be 34,359,739." On LP64, BITVEC_NPTR is 62, giving
                   69,273,666. The recorded bounds describe a 32-bit build.
                 - "Create a new bitmap object able to handle bits between 0 and iSize."
                   The implementation is 1-based; bit 0 is not merely absent, it is a
                   memory-corruption trigger in Set and Clear.
                 - "Max iSize is 4,294,967,296." Not representable in the u32 field.
                 - "iDivisor should >= 0" — vacuous for an unsigned type; states nothing.

Highest-leverage next steps:
1. Write the interface contract for the five public functions — index domain, error
   semantics, null-pointer behaviour, and the pBuf size obligation — and enforce the index
   preconditions in the *delivered* build, not only under assert. This closes both
   CRITICAL memory-safety findings and gives everything else something to trace to.
2. Build the differential oracle described in CRITICAL-3: a naive reference bitmap, driven
   by randomised and adversarial operation sequences sized to force all three
   representations and both transitions, with full comparison after every operation. This
   is the single artifact that converts the largest block of "unsubstantiated" into
   evidence, and it is independent of the implementation by construction.
3. Measure coverage against that suite, at decision level throughout and at condition level
   on the rehash and probe conditions, then classify every remaining gap as missing test,
   missing requirement, dead code, or deactivated code — and resolve each. Do not add tests
   to chase lines.
4. Reconcile BITVEC_MXHASH with the code, add a static assertion on sizeof(Bitvec), and
   re-derive the documented capacity bounds per supported ABI. Declare which ABIs are
   supported and identify the baseline that any evidence belongs to.
5. Bound the resources: record worst-case recursion depth and stack per configuration,
   give every probe loop a hard iteration limit with loud failure, and define the
   behaviour on allocation failure mid-rehash.
```
