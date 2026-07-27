# safety-critical-certification-review.md

Fixture: `sqlite_bitvec.c`  
Elapsed: 414s

---

# Safety Critical Certification Review — SQLite `bitvec.c`

```
Component:              Bitvec — fixed-length sparse/dense bitmap used by the SQLite pager to
                        record which pages have been journalled and which carry "dont-write".

Consequence of failure: A spuriously-set bit causes the pager to believe a page is already
                        journalled and to omit the journal record. A subsequent crash or power
                        loss then leaves an unrecoverable, silently corrupt database. A lost
                        "dont-write" bit permits a write that must not occur. This engine is
                        embedded in medical, automotive, and avionics products; the reachable
                        worst case is permanent loss of durable data in a system a person
                        relies on, with no annunciation at the time of loss.

Assurance level applied: Highest rigor for sqlite3BitvecSet / TestNotNull / Clear and the
                        representation-transition logic, justified by silent, unrecoverable
                        data loss with no downstream detector. Reduced rigor
                        (robustness + isolation only, no MC/DC demand) for
                        sqlite3BitvecBuiltinTest, justified by its being verification
                        scaffolding — except insofar as it is compiled into the delivered
                        library, at which point it inherits the level of what it sits next to.

Evidence available:     Informal prose requirements in the file header and per-function
                        comments; three debug-only assertions; a differential test *engine*
                        (sqlite3BitvecBuiltinTest) that compares Bitvec against a structurally
                        independent linear-array oracle; a self-documented rationale for one
                        derived constant (the *1 hash multiplier).

Evidence absent:        Any requirement document; any trace in either direction; any test
                        *case* (the opcode programs that drive the engine are not in the
                        artifact); any coverage result or gap analysis; any review record; any
                        version identity, build record, or tool-version pin; any stated bound
                        on memory, stack depth, allocation count, or per-call latency; any
                        statement of the supported range of iSize; any declared coding standard.
```

---

```
[CRITICAL] Determinism and bounded resources / requirements range — sqlite3BitvecSet, iDivisor computation
Gap:      p->iDivisor = (p->iSize + BITVEC_NPTR - 1)/BITVEC_NPTR overflows u32 when
          iSize > 2^32 - BITVEC_NPTR. On LP64 (NPTR=62) any iSize in [4294967235, 4294967295]
          wraps the numerator to <= 60, yielding iDivisor == 0. Every descent loop tests
          `p->iDivisor` as its predicate, so the node is not converted at all: the hash has
          just been memset to zero, iDivisor is 0, nSet is NOT reset, and the recursive
          sqlite3BitvecSet(p, i) re-enters the hash path. Values reload until nSet reaches
          BITVEC_NINT-1, at which point the empty-slot test fails, control reaches
          bitvec_set_rehash, and the same zero-divisor conversion is attempted again — with
          identical state. The recursion has no variant and does not terminate.
Hazard:   Unbounded recursion, each frame holding a ~496-byte StackAllocRaw buffer, until the
          stack is exhausted. Process abort mid-transaction on a database of ~4.29 billion
          pages (~2 TB at 512-byte pages — expensive, but not out of reach, and reachable via
          PRAGMA max_page_count up to 0xfffffffe). Recovery is via journal replay, so the
          expected outcome is denial of service rather than corruption; the certification
          objection is that nothing bounds it and nothing detects it.
Evidence: The header states iSize "can be as large as 2 billion", which is inside the safe
          region — so the prose envelope is correct and the arithmetic is correct within it.
          But nothing enforces that envelope: the parameter is u32, sqlite3BitvecCreate accepts
          any value without check or assert, and the struct comment actively claims a maximum
          ("Max iSize is 4,294,967,296") that is both unrepresentable in u32 and outside the
          region where the code works. No test exists at or near this boundary; the builtin
          test takes sz as an int and therefore cannot reach it at all.
Fix:      Write the requirement: "Bitvec shall support iSize in [1, N]" with N stated
          numerically and derived from the overflow limit. Enforce it — reject or clamp in
          sqlite3BitvecCreate, and assert( p->iDivisor > 0 ) immediately after the division so
          a violation is loud rather than silent. Compute the divisor without overflow.
          Add boundary cases at N-1, N, N+1 driven by a test entry point that accepts u32.
```

```
[CRITICAL] Dead and deactivated code — sqlite3BitvecBuiltinTest, guarded by #ifndef SQLITE_UNTESTABLE
Gap:      The default build does not define SQLITE_UNTESTABLE, so this test harness is
          compiled into the delivered library and is activatable through the public
          sqlite3_test_control interface. It is verification scaffolding shipped in the
          product. It takes `int *aOp` with no length parameter and walks it until it happens
          to read a zero, so it *cannot* validate its own input. It computes `i % sz` with no
          guard against sz == 0, and sizes its reference array as (sz+7)/8+1 with no guard
          against negative sz. Its switch routes every opcode outside 0..5 into `default:`,
          silently reinterpreting a malformed program as opcode 3/4 rather than rejecting it.
Hazard:   A test hook with unbounded array traversal, a division by zero, and a signed size
          computation present in the shipped artifact. It does not cross a privilege boundary
          — a caller reaching it already has in-process control — but that mitigation is my
          reasoning, not a recorded analysis, and it is exactly the argument this framework
          requires to be written down and evidenced rather than assumed.
Evidence: The conditional compilation shows the authors considered exclusion and made it
          opt-out rather than opt-in. There is no recorded justification for shipping it by
          default, and no demonstration that it cannot be activated — indeed it demonstrably
          can be.
Fix:      Either invert the guard so the harness is excluded unless explicitly requested, or
          record the deactivation rationale and the analysis showing activation is harmless in
          the delivered configuration. Independently: give the harness a length parameter,
          reject sz <= 0, and make unknown opcodes an error return rather than a silent
          reinterpretation.
```

```
[MAJOR] Testing driven by requirements / isolation and coupling — sqlite3BitvecSet and sqlite3BitvecClear range preconditions
Gap:      Neither function validates i against iSize in the delivered build. Set carries
          `assert( i<=p->iSize )`, which is compiled out under NDEBUG. Clear carries only
          `assert( i>0 )` and its comment states no range precondition at all — the contract
          exists for Set ("the behavior is undefined") and simply does not exist for Clear.
          On violation, `bin = i/p->iDivisor` indexes apSub[] past BITVEC_NPTR and the code
          dereferences whatever it reads as a Bitvec*, or, at a leaf, writes
          aBitmap[i/8] past the union.
Hazard:   Out-of-bounds read of a wild pointer followed by an out-of-bounds write, from a
          caller-supplied index, inside the component that decides whether a page is safe to
          write without journalling. The protection that exists lives only in a build
          configuration that is not the one shipped.
Evidence: sqlite3BitvecTestNotNull *does* range-check at run time and returns 0, and the
          builtin test exercises that path with i=0 and i=sz+1. So the read path's robustness
          is evidenced; the two mutating paths' is not. The builtin test constrains every
          index with `i = (i & 0x7fffffff) % sz` and therefore never presents an out-of-range
          value to Set or Clear — the forbidden input is untested by construction.
Fix:      State Clear's precondition in its header comment, matching Set's. Then either
          promote both to enforced run-time checks (returning without effect, as Test does),
          or record the analysis that enumerates every caller and demonstrates the range is
          guaranteed at each call site. Add the trace from that analysis to the callers, so a
          new caller invalidates it visibly.
```

```
[MAJOR] Structural coverage — sqlite3BitvecSet, `while((p->iSize > BITVEC_NBIT) && p->iDivisor)`
Gap:      This compound decision cannot achieve modified condition/decision coverage. To show
          that `p->iSize > BITVEC_NBIT` independently affects the outcome requires a case with
          that condition false and `p->iDivisor` non-zero. iDivisor is assigned in exactly one
          place, reachable only from the hash representation, which exists only when
          iSize > BITVEC_NBIT; iSize is immutable after creation. The required case is
          unreachable. The same traversal in TestNotNull and Clear is written as
          `while( p->iDivisor )` — without the first condition — which is the evidence that it
          is redundant.
Hazard:   Not a defect by itself: it is an unresolvable coverage gap in the highest-consequence
          function. Under this framework every gap is a missing test, a missing requirement,
          dead code, or deactivated code, and this one is dead logic. Left in place it either
          falsifies a 100% MC/DC claim or forces a standing exclusion that nobody revisits, and
          it invites a reader to believe the two loop forms differ for a reason.
Evidence: The divergence between the three traversal sites is visible in the artifact. No
          justification comment, no exclusion record, no coverage report accompanies it.
Fix:      Delete `(p->iSize > BITVEC_NBIT) &&` so all three traversals are the single
          predicate `p->iDivisor`, or record the deviation with the reachability argument
          above attached to it.
```

```
[MAJOR] Derived requirements — hash table occupancy invariant, sqlite3BitvecSet / TestNotNull / Clear
Gap:      Three probe loops (`while( p->u.aHash[h] )` in TestNotNull, the do/while in Set, the
          rebuild loop in Clear) terminate only because at least one slot is always empty.
          That invariant is produced by the interaction of two constants in two different
          branches: the fast path admits an insert only while nSet < BITVEC_NINT-1, and the
          collision path subdivides once nSet >= BITVEC_MXHASH. Neither constant is annotated
          as load-bearing for termination. Note that the fast path bypasses the MXHASH check
          entirely, so occupancy legitimately reaches BITVEC_NINT-1 — well past the nominal
          half-full threshold — and the BITVEC_NINT-1 guard, not MXHASH, is the actual
          backstop. Nothing asserts this.
Hazard:   If the invariant is ever broken — by retuning MXHASH, by changing BITVEC_SZ, by a
          port that changes BITVEC_NINT, or by corruption of nSet from elsewhere —
          sqlite3BitvecTest spins forever. That is on the read path, executed roughly 100 times
          per set by the file's own account, inside a pager holding locks. A silent hang, the
          failure mode this framework ranks below a loud one.
Evidence: The invariant holds as written; I traced it. There is no comment recording it, no
          assertion enforcing it, and no test that drives occupancy to BITVEC_NINT-1 by
          collision-free inserts — a state the informal 5-to-500-sets workload description
          suggests nobody had in mind.
Fix:      Record the derived requirement ("aHash retains at least one empty slot at all times")
          adjacent to both constants, add assert( p->nSet < BITVEC_NINT ) at the insert site,
          and add a directed test that fills a single node to BITVEC_NINT-1 entirely through
          the non-colliding fast path and then sets one more.
```

```
[MAJOR] Requirements / failure behavior — sqlite3BitvecSet, rehash path under allocation failure
Gap:      The rehash copies aHash to a scratch buffer, zeroes the union, sets iDivisor, then
          reinserts every saved value, accumulating `rc |= sqlite3BitvecSet(...)`. If any
          reinsertion fails to allocate, the function returns an error having already
          destroyed the node's previous contents. Bits that were set before the call are now
          clear. The header comment states only "Return 0 on success and an error code if
          anything goes wrong" — it does not state that the object's prior contents are
          forfeit on failure.
Hazard:   A caller that treats SQLITE_NOMEM as "this one bit did not get set" and continues
          holds a Bitvec that under-reports every previously journalled page in that subtree.
          The mitigating direction is that lost bits cause redundant journalling rather than
          omitted journalling — but the dont-write bitmap loses bits in the direction that
          permits a write. Whether callers abort the transaction is a property of code outside
          this artifact and is not asserted here.
Evidence: The `rc |=` accumulation is additionally sound only under the unstated invariant
          that this function returns nothing but SQLITE_OK and SQLITE_NOMEM_BKPT; OR-ing two
          distinct future error codes would synthesize a third, unrelated one. No test injects
          allocation failure partway through a reinsertion loop.
Fix:      State the postcondition in the function contract: on failure the Bitvec must be
          treated as unusable and destroyed. Replace `rc |=` with first-error-wins. Add a
          fault-injection case that fails the Nth sub-allocation during a rehash and asserts
          the documented postcondition.
```

```
[MAJOR] Isolation and coupling — sqlite3BitvecClear, pBuf parameter
Gap:      The routine memcpy's sizeof(p->u.aHash) bytes — 496 on LP64, 500 on ILP32 — into a
          caller-supplied buffer, on the strength of a comment requiring "at least BITVEC_SZ
          bytes". The size cannot be checked, is not asserted, and BITVEC_SZ is an internal
          macro that varies with pointer size. Additionally, pBuf is dereferenced only in the
          hash branch, so a caller passing NULL is silently correct until the bitmap crosses
          BITVEC_NBIT and then is not.
Hazard:   Silent heap overflow written from the pager's page buffer, in a routine whose
          precondition the receiver structurally cannot validate. The conditional nature of
          the requirement is worse than an unconditional one: it will be satisfied in testing
          and violated in production only on large databases.
Evidence: The one caller in this artifact allocates exactly BITVEC_SZ and is correct. That is
          evidence about that caller, not about the contract.
Fix:      Take a size argument and assert it, or export a named constant the caller must use
          and state unconditionally that pBuf must be non-NULL regardless of representation.
```

```
[MAJOR] Configuration management / trust in tools — the artifact itself
Gap:      This is not the source of record. `#include "sqliteInt.h"` is commented out, and the
          file terminates with a generated banner ("End of bitvec.c"), showing it is a fragment
          extracted by an amalgamation tool. It defines no types it uses — u8, u32, Bitvec,
          SQLITE_PRIVATE, SQLITE_NOMEM_BKPT, sqlite3StackAllocRaw all arrive from a header
          that is not present. The artifact cannot be compiled, executed, or coverage-measured
          on its own, and carries no version, no commit, no build configuration, and no tool
          version for the generator that produced it.
Hazard:   Evidence belongs to a version, and no version is stated. Any coverage or test result
          cited for "bitvec.c" applies to the pre-amalgamation source unless someone has
          established the generator's output is equivalent — and that generator is a trusted
          tool whose defects would become defects of the delivered library. Relatedly,
          `assert( sizeof(*p)==BITVEC_SZ )` is the only check that the 512-byte layout
          assumption holds, and it is absent from the delivered build; on a target where
          padding or alignment differs, the library silently ships a Bitvec whose union no
          longer fills the structure, with BITVEC_NELEM/NINT/NPTR all computed from a size the
          struct does not have.
Evidence: Nothing in the artifact identifies its provenance or its target.
Fix:      Attach a version identity to the artifact. Convert the size assertion to a
          compile-time static assertion so it holds in every configuration. Record the
          amalgamation tool's version alongside any evidence generated from its output, and
          state whether coverage is measured pre- or post-amalgamation.
```

```
[MAJOR] Testing driven by requirements — sqlite3BitvecBuiltinTest, acceptance criterion and reproducibility
Gap:      Three distinct problems in the one artifact that constitutes this module's verification.
          (a) The final check sums four independent results:
          `sqlite3BitvecTest(0,0) + sqlite3BitvecTest(pBitvec,sz+1) + sqlite3BitvecTest(pBitvec,0)
          + (sqlite3BitvecSize(pBitvec)-sz)`. Two defects of opposite sign cancel and the suite
          passes. The last term is also unsigned arithmetic assigned to an int.
          (b) The opcode program is mutated as it runs — `--aOp[pc+1]` and
          `aOp[pc+2] += aOp[pc+3]` — so a failing input cannot be replayed from the same buffer.
          (c) Opcodes 3 and 4 draw indices from sqlite3_randomness with no seed recorded in or
          returned by the function. A failure discovered by a random program cannot be
          reproduced from the test record.
Hazard:   The one piece of real verification evidence this module has produces results that
          cannot be tied to a reproducible input, and an acceptance criterion that can be
          satisfied by compensating errors. A test that cannot fail cleanly, or cannot be
          re-run, is weak evidence regardless of how many times it has passed.
Evidence: The engine's core is genuinely strong and I want to credit it: the linear-array
          oracle is structurally independent of the Bitvec algorithm, the comparison is
          exhaustive over 1..sz, and opcode 5 is a deliberate fault-injection facility that
          verifies the comparison can detect a discrepancy — that last point is real evidence
          that the acceptance criterion is not vacuous. The defect is in aggregation and
          reproducibility, not in the oracle.
Fix:      Check the four conditions separately with distinguishable return values. Take the
          opcode program as const and keep the mutable counters in local state. Accept and
          report a seed so any run can be reproduced exactly.
```

```
[MAJOR] Determinism and bounded resources — memory, stack, and latency across the module
Gap:      No bound is stated or measured for any consumable. Worst-case allocation is
          unstated: for the largest supported iSize a fully dense tree is roughly 62^4 nodes
          of 512 bytes, on the order of gigabytes, reached one 512-byte allocation at a time
          from inside a set operation. Stack depth is unstated: sqlite3BitvecSet recurses
          through rehash, sqlite3BitvecDestroy recurses over the tree, and each rehash frame
          may hold a StackAllocRaw buffer that is alloca-derived or heap-derived depending on
          build configuration. Per-call latency is unstated: a single sqlite3BitvecSet may
          rehash a node and reinsert up to BITVEC_NINT values, each of which may cascade a
          rehash one level down.
Hazard:   Unpredictable pauses and unbounded allocation on the pager's write path. The bounds
          are in fact finite — I derived a tree depth of about five levels from the divisor
          arithmetic — but derivation by a reviewer is not the same as a recorded, enforced,
          and tested bound, and it silently becomes wrong if BITVEC_SZ is retuned.
Evidence: One configuration-dependent consequence is visible in the artifact: when
          sqlite3StackAllocRaw is backed by alloca it cannot return NULL, making the
          `if( aiValues==0 )` branch unreachable in that build and reachable in the other. The
          two builds therefore have different coverage profiles and different stack profiles,
          and evidence from one does not transfer to the other.
Fix:      State and justify the maximum tree depth, maximum node count as a function of iSize,
          and maximum stack consumption per configuration. Test at the depth bound. Record
          which of the two StackAllocRaw configurations the shipped artifact uses and which
          one the coverage evidence was measured against.
```

```
[MINOR] Requirements — sqlite3BitvecCreate, contradictory and unsatisfiable range statements
Gap:      The function comment says it handles "bits between 0 and iSize, inclusive". The file
          header says "Bits are numbered starting with 1", and the code explicitly rejects bit
          0. Two documents of record contradict each other about the interface. Separately,
          the struct comment asserts "Max iSize is 4,294,967,296", a value u32 cannot hold.
          And iSize == 0 is accepted: the resulting object answers every Test with 0 and, in a
          build without assertions, writes out of bounds on the first Set.
Hazard:   Contradictory requirements produce code that satisfies neither, and a reader
          resolving the contradiction the wrong way writes a caller that passes 0 or that
          treats bit 0 as valid.
Evidence: The implementation is self-consistent; only the prose is not.
Fix:      Correct the comment to "1 to iSize inclusive", correct the maximum to the enforced
          value from the Critical finding above, and state whether iSize == 0 is legal —
          rejecting it if not.
```

```
[MINOR] Derived requirements — unjustified constants and unmeasured workload assumptions
Gap:      BITVEC_HASH is `((X)*1) % BITVEC_NINT` — an identity hash — carrying the comment that
          empirical testing showed the *37 multiplier gave no fewer collisions. The claim
          names no workload, no data, no version, and is not reproducible from anything in the
          artifact; the surrounding comment still describes the multiplier as "an arbitrary
          prime" that is no longer there. More broadly, the header's design rationale rests on
          quantitative claims — tests are "about 100 times more common" than sets, clears are
          "exceedingly rare", there are "usually between 5 and 500 set operations" — that are
          load-bearing for the choice of a rebuild-on-every-clear algorithm, yet cite no
          measurement and have no detector if a workload violates them.
Hazard:   An identity hash makes page numbers congruent modulo BITVEC_NINT collide
          systematically; probing is bounded by table size so the effect is bounded, but the
          bound is a side effect of the occupancy invariant rather than a designed one. The
          workload assumptions, if violated, degrade Clear to a full table rebuild per
          operation with nothing reporting it.
Fix:      Record the collision study — workload, date, version — or restate the rationale as
          an assumption pending measurement. Convert the workload claims into stated
          assumptions with the consequence of violation noted.
```

```
[MINOR] Conformance to declared standards — module-wide
Gap:      No coding standard is declared, so there is nothing against which the following can
          be judged deviations rather than choices: goto into a label that is also reached by
          fall-through; reliance on unsigned wraparound as a range test (`i--` at i==0);
          `1 << n` on a signed int to build a mask; writing one union member and reading
          another; and two different idioms for the same modular increment (`(h+1) % NINT` in
          TestNotNull versus `h++; if(h>=NINT) h=0;` in Set and Clear).
Hazard:   Most are benign as written. One is not latent-free: the comment above BITVEC_TELEM
          invites the porter to set it to "the natural word size of your CPU", and doing so
          makes BITVEC_SZELEM 32 or 64, at which point `1 << (i & (BITVEC_SZELEM-1))` shifts a
          signed int by up to 63 — undefined behavior, in the mask that decides whether a page
          is journalled. The artifact documents a configuration change that breaks it.
Fix:      Declare the standard, or at minimum change the literal to `((BITVEC_TELEM)1)` and
          either substantiate the tuning advice with a tested configuration or remove it.
```

```
[MINOR] Conformance / interface consistency — sqlite3BitvecSize
Gap:      Every other entry point in the module tolerates a NULL Bitvec: Test checks it, Set
          returns SQLITE_OK, Clear returns, Destroy returns. sqlite3BitvecSize dereferences p
          unconditionally, with no check and no assert.
Hazard:   A caller who has correctly inferred the module's NULL convention from four of five
          functions crashes on the fifth.
Fix:      Add assert( p!=0 ) to make the differing contract explicit, or make it consistent.
```

```
[NOTE] Documentation accuracy — struct Bitvec comments
Gap:      The numeric values in the comments are ILP32 values: nSet "max is BITVEC_NINT ... for
          BITVEC_SZ of 512, this would be 125" and max iDivisor "34,359,739". On LP64 — the
          dominant target — BITVEC_NINT is 124, BITVEC_NPTR is 62, and max iDivisor is about
          69.3 million. Separately, nSet is left stale when a node converts to the pointer
          representation; the comment correctly scopes it to hash nodes, but the field retains
          a misleading non-zero value afterward.
Fix:      Give both targets' values, or express them symbolically.
```

---

```
Substantiated:
  - The three-representation scheme (bitmap / hash / pointer tree) is internally consistent for
    iSize within the documented 2-billion envelope: I traced index normalization through the
    descent loops and every array index is bounded by its array's extent.
  - The root range check in sqlite3BitvecTestNotNull is correct, including the deliberate
    unsigned wraparound that rejects bit 0, and it is exercised by the builtin test at 0 and
    at sz+1.
  - The hash probe loops terminate, by the occupancy invariant I derived above. Correct as
    written; recorded nowhere (see the Major finding).
  - Sub-bitmaps are created only on demand and every allocation failure on the descent path is
    checked and propagated.
  - sqlite3BitvecDestroy handles NULL, recurses only when iDivisor is set, and frees every node.
  - The builtin test's oracle is structurally independent of the implementation, and opcode 5
    demonstrates the comparison can actually fail — the acceptance criterion is not vacuous.
    This is real independence in substance, which is the harder kind to obtain.

Unsubstantiated:
  - That the code satisfies its requirements. No requirements exist as verifiable statements;
    the comments are prose intent, several clauses of which are unfalsifiable as written.
  - That the tests are adequate. The artifact contains a test engine and zero test cases. What
    the opcode programs cover, who wrote them, and against what criteria are all outside it.
  - Any coverage claim at any depth. No coverage artifact accompanies the code, and one
    compound decision in the highest-consequence function cannot achieve MC/DC at all.
  - That the delivered build behaves as the tested build. Three assertions and one structure-size
    check disappear under NDEBUG; the StackAllocRaw failure branch disappears under alloca; the
    builtin test disappears under SQLITE_UNTESTABLE. Four configurations, no statement of which
    one the evidence belongs to.
  - That the module is safe for iSize above 2 billion, that it is safe with BITVEC_TELEM
    retuned, or that it is safe on a target where sizeof(Bitvec) != 512.
  - That callers honor the range preconditions of Set and Clear, or the buffer-size precondition
    of Clear. Each is asserted by comment and verified by nothing.
  - Reproducibility of any test result: the input program is consumed by execution and the
    random indices are unseeded.

Disproven:
  - "Every condition can be shown to independently affect its decision." The condition
    p->iSize > BITVEC_NBIT in sqlite3BitvecSet's descent loop cannot, on any input.
  - "Max iSize is 4,294,967,296." Not representable in the u32 that holds it, and values within
    61 of the true u32 maximum do not merely fail — they recurse without termination.
  - "Bits between 0 and iSize, inclusive." Bit 0 is explicitly and deliberately rejected.
  - The implication that BITVEC_MXHASH governs when a node subdivides. The collision-free
    insertion path bypasses that check entirely; occupancy routinely exceeds it and the real
    limit is BITVEC_NINT-1.

Highest-leverage next steps:
1. State and enforce the supported range of iSize, and assert iDivisor != 0 immediately after
   it is computed. This closes the only finding here that is an actual defect rather than an
   absence of evidence, and the assertion converts any future arithmetic error in that
   expression from an infinite recursion into a loud failure.
2. Write the derived-requirements record this module is missing: the hash occupancy invariant
   that makes three loops terminate, the tree depth bound, the worst-case node count, the
   assumption that Set returns only OK or NOMEM, and the rationale for the identity hash.
   These are the decisions the implementation invented, and today they exist only in the code
   and in the reader's reconstruction.
3. Document Set's failure postcondition and Clear's range and buffer preconditions, then add
   the fault-injection case that fails an allocation partway through a rehash. Undocumented
   behavior under failure is where this module's remaining risk is concentrated.
4. Resolve the two configuration questions that invalidate transferred evidence: make the
   structure-size check a compile-time assertion, and state which StackAllocRaw and which
   assertion configuration the coverage evidence was measured against.
5. Decide, and record, whether the builtin test harness ships. If it does, give it a length
   parameter and input validation, and write the justification for its presence in the
   delivered artifact.
```
