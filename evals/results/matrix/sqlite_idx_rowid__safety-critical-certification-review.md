# safety-critical-certification-review.md

Fixture: `sqlite_idx_rowid.c`  
Elapsed: 190s

---

# Safety Critical Certification Review

```
Component:            sqlite3VdbeIdxRowid() — extracts the trailing rowid from an index
                      record read from a B-tree cursor. Input is a byte string from a file
                      that the function's own contract declares untrustworthy.

Consequence of failure: Two distinct consequences, and they must be separated because they
                      buy different amounts of rigor.
                      (a) Memory safety. Every byte this function parses is attacker- or
                          corruption-controlled, in a language with no bounds checking, in a
                          library linked into browsers, mobile OSes, embedded devices and
                          aircraft-adjacent systems. A one-byte misjudgement here is a heap
                          over-read at minimum: information disclosure, crash, or a step in
                          an exploit chain. It reaches anyone who can hand the process a
                          database file or a blob that lands in one.
                      (b) Value correctness on corrupt input. A wrong-but-in-bounds rowid is
                          returned with SQLITE_OK. The caller uses it to seek, delete, or
                          update a table row. Consequence: silent operation on the wrong
                          record — data loss or wrong answers, without an error.

Assurance level applied: Highest available rigor for property (a): bounds, aliasing, and
                      allocation must be established by argument, not by inspection, and
                      every guard must hold in the *shipped* build configuration. This is
                      justified because the input is hostile by the function's own admission
                      and the failure is memory-unsafe.
                      One level lower for property (b): a wrong rowid from a corrupt file is
                      a data-integrity failure, not a memory-safety failure, and SQLite's
                      project-level position is plausibly that "garbage in, garbage out, but
                      never a crash" is the accepted contract. That position is not stated
                      anywhere in this artifact, which is itself a finding.
                      Style, naming, and micro-optimisation: cosmetic, not reviewed.

Evidence available:   The header comment, which states an obligation ("the content cannot be
                      trusted") and a return contract. Three explicit corruption checks with
                      a common exit path. Nine testcase() markers, which are a real
                      coverage-instrumentation discipline and evidence that boundary values
                      were consciously enumerated. Four assert() preconditions. Consistent
                      use of a single cleanup label. Deliberate exclusion of serial type 7.
                      This is visibly more defensive than ordinary C.

Evidence absent:      No requirement document for this function beyond the comment. No trace
                      from any check to a stated requirement. No test cases in the artifact.
                      No coverage report. No review record. No version identifier for the
                      excerpt, so none of the evidence below can be attached to a baseline.
                      Critically: no statement anywhere in the artifact of the invariants
                      this function *imports* from its callees — and the memory safety of
                      the function rests entirely on those imported invariants.
```

---

```
[MAJOR] Isolation and coupling / derived requirements — both getVarint32NR() call sites

Gap:      The memory safety of both varint reads depends on an allocation property of
          sqlite3VdbeMemFromBtreeZeroOffset() that is stated nowhere in this file.
          Read 1: getVarint32NR((u8*)m.z, szHdr) executes before anything has established
          that m.n >= 1. If the index entry has a zero-length payload, this dereferences
          m.z[0] of a zero-length record.
          Read 2: getVarint32NR((u8*)&m.z[szHdr-1], typeRowid) is permitted to start at
          offset m.n-1 (the case szHdr==m.n passes the preceding check, and is explicitly
          marked with testcase()). A varint decoder consumes bytes while the continuation
          bit is set, so a 0xFF byte at m.z[m.n-1] sends the decoder past the end of the
          payload.
Hazard:   Heap over-read of attacker-influenced length at both sites, from a byte string
          the function is specifically documented to distrust. Reaches any process that
          opens a hostile file.
Evidence: Both reads are almost certainly safe in the real system: SQLite's MemFromBtree
          family over-allocates by two bytes and zero-fills them, which both terminates a
          runaway varint and makes the zero-length case decode as szHdr==0 and fall into
          the szHdr<3 rejection. But that is knowledge I brought to the artifact, not
          evidence the artifact contains. The function under review asserts m.n>=0 — which
          admits n==0 — and then reads m.z[0] regardless. Nothing here records that the
          buffer is over-allocated, why it is over-allocated by exactly two, or that this
          function depends on it.
Fix:      Record the imported invariant as a derived requirement at the boundary: "callee
          guarantees m.z is allocated with at least two readable zero bytes at m.z[m.n] and
          m.z[m.n+1]; this function relies on that guarantee for varint termination at the
          two sites below." Add assert() at both call sites tying the read to the
          guarantee. Add a requirements-derived test with a zero-length index payload and
          one with 0xFF in the final header byte at szHdr==m.n, and confirm under a memory
          sanitiser rather than by inspection. Until the invariant is written down, a future
          change to the allocator silently converts this into an over-read with no test and
          no reviewer able to see the dependency.
```

```
[MAJOR] Determinism / conformance — assert( m.n>=0 ) guarding the cast (unsigned)m.n

Gap:      The bounds check szHdr>(unsigned)m.n is only a bounds check if m.n is
          non-negative. m.n is a signed int. Its non-negativity is enforced by an assert(),
          which is compiled out of the delivered build.
Hazard:   In the shipped configuration, a negative m.n converts to a very large unsigned
          value, the check passes for any szHdr, and m.z[szHdr-1] is read at an arbitrary
          offset up to 2GiB from the buffer. The guard that stands between hostile input
          and an arbitrary-offset read is absent from the artifact that ships.
Evidence: The assert documents the author's awareness of exactly this hazard, which is to
          its credit. What it does not do is enforce it where it matters. There is no
          evidence in the artifact that m.n cannot be negative — again it is an imported
          property of the callee.
Fix:      Either change the type so the property is structural (an unsigned length), or
          promote the check to a runtime rejection that survives NDEBUG and routes to
          idx_rowid_corruption. If the project's position is that callee post-conditions
          make this unreachable, that position is a derived requirement and needs recording
          with the argument attached — not an assert.
```

```
[MAJOR] Requirements / testing — assert( (nCellKey & SQLITE_MAX_U32)==(u64)nCellKey )

Gap:      This is an acceptance criterion that cannot fail. nCellKey receives the return of
          sqlite3BtreePayloadSize(), a 32-bit quantity, widened into an i64. The masked
          comparison is therefore tautological. The safety argument in the comment above it
          — "only index entries of less than 2GiB are supported; anything larger must be
          database corruption; any corruption is detected in sqlite3BtreeParseCellPtr()" —
          is a claim about a *different* function, discharged here by a check that is
          incapable of detecting its violation.
Hazard:   The size then flows into an allocation of nCellKey+2 bytes in the callee. If the
          remote check in ParseCellPtr ever fails to hold — a regression, a different call
          path, a build without that path — the local defence is a no-op, and the +2 can
          wrap at the 32-bit boundary, producing an undersized buffer for a large declared
          payload: a heap overflow rather than an over-read.
Evidence: The comment is a trace, informally written, to a remote check. That trace is
          asserted, never demonstrated: nothing in this artifact verifies that
          ParseCellPtr's rejection covers every path that reaches here.
Fix:      Write the precondition as a real requirement on this function ("nCellKey shall be
          in [0, 2^31)"), trace it forward to the ParseCellPtr check that establishes it,
          and back from this call site. Replace the tautology with a check of the actual
          bound. Add a robustness test that presents a payload size at and just past the
          2GiB boundary through this entry point, and record whether the +2 overflow case
          is reachable at all.
```

```
[MAJOR] Requirements / testing — the rowid is located by arithmetic, not by parsing

Gap:      The rowid value is fetched from &m.z[m.n - lenRowid] — the tail of the record —
          rather than from the offset the record's own header implies. The function
          validates that the *header* declares an integer as its last serial type, and that
          the record is long enough to hold it. It never validates that the header's
          declared field sizes actually sum to m.n - szHdr. A corrupt record whose header is
          internally inconsistent with its body therefore yields SQLITE_OK and a rowid
          assembled from whatever bytes happen to occupy the last lenRowid positions. Serial
          types 8 and 9 have size zero, so those cases return rowid 0 or 1 having read no
          payload at all.
Hazard:   Silent return of an attacker-chosen 64-bit rowid to a caller that has no way to
          distinguish it from a valid one. Downstream, that rowid is used to seek and to
          modify table rows: the wrong row is read, deleted, or updated, and no error is
          raised anywhere. By the ranking rule that silent failure outranks loud failure,
          this is the most consequential *behavioural* gap in the function, even though it
          is memory-safe.
Evidence: In-bounds is established: szHdr>=3 and m.n>=szHdr+lenRowid together guarantee
          m.n-lenRowid lands inside the buffer. So this is not a memory-safety finding. What
          is entirely absent is any statement of what the function promises about the
          *value* when the record is malformed but passes the three structural checks.
Fix:      State the contract explicitly, whichever way the project wants it: either
          (a) "on a structurally valid record the returned rowid may be arbitrary if the
          record body is inconsistent with its header; callers shall not assume validity" —
          in which case say so in the header comment, since the current comment's "do
          appropriate checks on the content" reads as a stronger promise than the code
          delivers; or (b) validate the header's field sizes against m.n and reject the
          mismatch. Add robustness tests for a header whose sizes under- and over-run the
          body, and for serial types 8 and 9 specifically.
```

```
[MAJOR] Configuration management / determinism — the early error return

Gap:      The rc!=0 path returns without calling sqlite3VdbeMemReleaseMalloc(&m). Both other
          exits call it. Whether that asymmetry is correct depends on a post-condition of
          sqlite3VdbeMemFromBtreeZeroOffset on failure — that it retains no allocation —
          which is stated nowhere here.
Hazard:   If the post-condition does not hold on every failure path (OOM part-way through a
          resize being the case of interest), this leaks on the exact path taken under
          memory pressure, which is the worst time to leak.
Evidence: The other two exits are careful, and idx_rowid_corruption even carries
          testcase( m.szMalloc!=0 ), which is real evidence that the allocation state at
          cleanup was consciously exercised. No equivalent marker exists on the early
          return, so there is no evidence that its allocation state was ever considered or
          exercised.
Fix:      Record the callee's failure post-condition as an imported invariant, and add a
          testcase()/assert on the early return demonstrating m holds nothing. If the
          invariant cannot be established, make the exit symmetric and route it through the
          cleanup label.
```

```
[MAJOR] Determinism and bounded resources — reading the entire index entry

Gap:      To obtain at most eight bytes at the tail, the function materialises the complete
          index entry into memory, at a size chosen by the file being read, bounded only by
          the ~2GiB limit inherited from elsewhere. No requirement states a bound; no test
          measures behaviour at one.
Hazard:   Attacker-controlled allocation of up to 2GiB per call, on a path that exists
          specifically to handle untrusted and corrupt files. Memory exhaustion, and on
          constrained or hard-real-time targets an unbounded and unmeasured latency on a
          path a caller may be holding a lock across.
Evidence: The allocation size is transitively bounded, but the bound is 2GiB, which is a
          bound in the same sense that "the disk is finite" is a bound. Nothing in the
          artifact justifies it as the right ceiling for this use, and nothing measures the
          worst case.
Fix:      Either justify the ceiling explicitly as a derived requirement with the reasoning
          attached, or bound the read to the region actually needed. Add a resource test at
          the declared bound and record the measured worst-case allocation and latency.
```

```
[MINOR] Structural coverage — testcase() markers on the rejecting conditions

Gap:      The compound condition typeRowid<1 || typeRowid>9 || typeRowid==7 has three
          conditions. The nine testcase() markers cover the eight *accepted* values. There
          is no marker for typeRowid==0, ==10, or ==7 — that is, no recorded evidence that
          each of the three rejecting conditions has been shown to independently drive the
          outcome. The same applies to the szHdr check: testcase() marks szHdr==3 and
          szHdr==(u32)m.n, the passing boundaries, with no marker for szHdr==2 or
          szHdr==m.n+1.
Hazard:   At the assurance level this function warrants, a rejection clause never
          demonstrated to fire is a rejection clause that may not fire. A defect in one
          disjunct is masked by the others being true in every test that reaches it.
Evidence: The marker discipline here is genuinely good and clearly deliberate — including
          testcase( szHdr>0x7fffffff ), which targets the sign hazard precisely. That makes
          the asymmetry informative rather than incidental: the accepted side was
          enumerated, the rejected side was not.
Fix:      Add markers for each rejecting value at each boundary, and satisfy them from tests
          derived from the corruption requirement rather than from reading this code.
```

```
[MINOR] Requirements — untestable language and an unstated output contract

Gap:      "Do appropriate checks on the content" is not verifiable as written: no observation
          proves it satisfied or violated. Separately, the contract says nothing about
          *rowid on the failure paths — it is left untouched — so a caller that reads it
          after a non-OK return consumes an indeterminate value, and nothing forbids that.
Hazard:   The first means no reviewer can say whether the three checks present are the
          complete set. The second permits a caller-side use of an uninitialised i64, with
          the defect located in the caller and the missing requirement located here.
Fix:      Replace with enumerated, observable clauses: header size in [3, m.n]; last serial
          type in {1..6,8,9}; record length at least szHdr+lenRowid; and an explicit
          statement that *rowid is unmodified unless SQLITE_OK is returned.
```

```
[MINOR] Derived requirements — the exclusion of serial type 7, and Mem v

Gap:      v is declared uninitialised and passed to sqlite3VdbeSerialGet, then read as
          v.u.i. That read is well-defined only because type 7 (IEEE float) was excluded,
          so the union is always written through its integer member. The rejection of 7 is
          coded but its rationale — type punning of the union, not merely "must be an
          integer" — is not recorded.
Hazard:   Low today. The rationale being unrecorded is what makes it a finding: a future
          relaxation of the type check that looks locally harmless reintroduces reading a
          double's bit pattern as an i64.
Fix:      Record the reason alongside the check, and add a negative test asserting
          SQLITE_CORRUPT for typeRowid==7.
```

```
[NOTE] Independence of verification / configuration management — the artifact itself

Gap:      No version identifier, no review record, no test suite, no coverage report
          accompanies this code. Nothing here allows a claim of the form "this function, at
          this revision, was verified by these tests to this coverage depth."
Evidence: SQLite's project-level verification is, by reputation, exceptionally strong and
          the testcase() markers are a visible trace of it. But reputation is not evidence,
          and the evidence it points to is not attached to what I was given.
Fix:      Attach the baseline: revision identifier, the test cases that exercise each
          testcase() marker, the coverage result at the depth claimed, and the review record.
```

---

```
Substantiated:   Three structural corruption checks exist and are correctly ordered, each
                 with a defined rejection path to a single cleanup label.
                 Given szHdr>=3 and m.n>=szHdr+lenRowid, the index m.n-lenRowid is
                 in-bounds; the final read cannot leave the payload.
                 Serial type 7 is excluded, which is what makes the read of v.u.i
                 type-correct.
                 The corruption exit releases the Mem allocation, and the szMalloc!=0 state
                 at that exit was consciously exercised.
                 Boundary values on the accepting side of both range checks were
                 deliberately enumerated.

Unsubstantiated: That the first varint read is safe when the payload length is zero.
                 That the second varint read cannot run past the payload when szHdr==m.n.
                 That m.n is never negative in the shipped build, where the assert is gone.
                 That nCellKey is genuinely bounded below 2GiB on every path reaching here.
                 That the early error return leaks nothing.
                 That each rejecting condition in the two compound checks has ever fired.
                 That the returned rowid is meaningful for any record that passes the three
                 checks — the code establishes only that it is in-bounds.
                 Every one of these may well be true. None is established by the artifact.

Disproven:       The assert on nCellKey does not verify the 2GiB property it appears to
                 defend; given a 32-bit payload size it is tautological.
                 The header comment's implication that content checks make the result
                 trustworthy: the checks are structural only, and a self-inconsistent record
                 returns SQLITE_OK with an arbitrary rowid.

Highest-leverage next steps:
1. Write down the invariants this function imports from sqlite3VdbeMemFromBtreeZeroOffset —
   the two-byte zero-filled tail, m.n non-negative, no allocation retained on failure — as
   derived requirements at the boundary, with assertions tying each dependent read to the
   guarantee it relies on. This single artifact converts the three largest unsubstantiated
   claims into substantiated ones and protects them against future change.
2. Make the m.n non-negativity and the 2GiB bound hold in the delivered build, not only
   under NDEBUG-off. A guard that ships absent is not a guard.
3. State the value contract for structurally-valid-but-inconsistent records, and either
   document that the rowid may be arbitrary or validate the header against the body. Silent
   return of a wrong rowid to a caller that will act on it is the sharpest edge here.
4. Extend the testcase() markers to the rejecting side of both compound conditions, and
   supply the cases from the corruption requirement rather than from this source.
5. Attach a baseline: revision, tests, coverage depth, review record. Without it, none of
   the above can be claimed for the artifact actually running in production.
```
