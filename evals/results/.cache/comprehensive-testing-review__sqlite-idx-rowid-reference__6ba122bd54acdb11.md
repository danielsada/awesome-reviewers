# Testing Review — `sqlite_idx_rowid.c` / `sqlite3VdbeIdxRowid()`

```
[MAJOR] 1. Testability, sqlite_idx_rowid.c:sqlite3VdbeIdxRowid()
Issue:  The record parser has no seam. Everything from `getVarint32NR((u8*)m.z, szHdr)`
        to `sqlite3VdbeSerialGet()` is pure byte-buffer logic, but it is only reachable
        through a live `BtCursor` positioned on a real b-tree page. There is no entry
        point that accepts `(const u8 *aRec, int nRec, i64 *pRowid)`.
Impact: Every one of the three corruption branches can only be exercised by fabricating
        a corrupt database file, positioning a cursor, and driving the VDBE. That is
        slow, indirect, and makes exhaustive branch and boundary testing (szHdr==2,
        szHdr==m.n, typeRowid==0/7/10, m.n==szHdr+lenRowid-1) impractical, which is
        precisely why those cases are marked with testcase() rather than pinned by an
        assertion in a unit test.
Fix:    Extract the body after the payload fetch into a static pure function
        `vdbeIdxRowidFromRecord(const u8 *a, int n, i64 *pRowid)` returning
        SQLITE_OK/SQLITE_CORRUPT_BKPT, and call it from here. Then add a table-driven
        unit test over hand-built byte arrays covering each rejection branch, and a
        fuzz harness (see finding 3) that calls it directly.

[MAJOR] 3/1. Failure paths, sqlite_idx_rowid.c: `getVarint32NR((u8*)&m.z[szHdr-1], typeRowid)`
Issue:  The guard permits `szHdr == (u32)m.n`, so the varint is decoded starting at the
        final byte of the record. If that byte has bit 7 set (trivially arranged in a
        corrupt file), the decoder continues past the end of the record and reads up to
        four bytes it was never given. The same applies to the first decode,
        `getVarint32NR((u8*)m.z, szHdr)`, which happens before *any* check that `m.n`
        is non-zero — a cell claiming a zero-length payload yields `m.n==0` and a read
        of `m.z[0]`, which is not part of the record at all. In the fast path,
        `sqlite3VdbeMemFromBtreeZeroOffset()` sets `m.z` to an ephemeral pointer
        directly into the page image, so the extra bytes come from adjacent page
        content; only the resize path supplies the trailing 0x00 that terminates the
        decode. Neither the over-read nor the padding guarantee is stated in a comment
        or an assert here.
Impact: Parsing decisions taken on bytes outside the record, with the safe and unsafe
        cases distinguished only by which internal branch the payload fetch happened
        to take. A future change to the fetch routine's buffering silently converts
        this from "reads adjacent page bytes" to "reads past an allocation", and no
        test in this file's vicinity would notice, because the resulting `typeRowid`
        is usually rejected anyway and the function still returns SQLITE_CORRUPT.
Fix:    Add `assert( m.n>0 );` after the fetch and reject `m.n==0` explicitly; tighten
        the header guard to `szHdr >= (unsigned)m.n` (a header with no body cannot
        contain a rowid field to point at) or bound the second decode to the remaining
        bytes. Add an ASAN/MSAN test that drives the ephemeral (non-resize) path with a
        record whose last byte is 0xFF and whose payload ends exactly at the end of the
        usable page area, plus one with a zero-length index cell.

[MAJOR] 7. Fuzzing, sqlite_idx_rowid.c: whole function
Issue:  This function's entire stated purpose is consuming attacker-controlled bytes
        ("pCur might be pointing to text obtained from a corrupt database file"), yet
        the only inputs it can receive during testing are whole database files driven
        through the SQL layer. There is no structure-aware generator for index records
        and no corpus of index-record payloads.
Impact: The interesting input space here is tiny and highly structured — header size
        varint, trailing serial-type varint, record length — and a coverage-guided
        fuzzer over that space would saturate it in seconds. Driving it from the file
        level means the fuzzer spends its budget on the pager and b-tree layers, and
        combinations such as "valid szHdr, multi-byte final serial type, body shorter
        than the declared types" may never be generated at all.
Fix:    Once the pure function of finding 1 exists, add a libFuzzer/AFL entry point
        that feeds it the raw buffer, with the invariant "returns SQLITE_OK or
        SQLITE_CORRUPT, never reads outside [a, a+n), never leaves *pRowid written on
        failure" checked under a sanitizer. Commit every discrepancy found as a seeded,
        deterministic regression case.

[MAJOR] 4. Invariants, sqlite_idx_rowid.c: `assert( (nCellKey & SQLITE_MAX_U32)==(u64)nCellKey )`
Issue:  The comment states that >2GiB entries "must be database corruption" and that
        detection happens in `sqlite3BtreeParseCellPtr()`. The only enforcement at this
        site is an assert, which is compiled out of release builds; the release build
        then performs an unchecked `(u32)nCellKey` truncation. This is an
        input-validation obligation delegated across a module boundary and verified
        only in debug builds. The same pattern applies to
        `assert( sqlite3BtreeCursorIsValid(pCur) )`.
Impact: If the b-tree layer's size check is ever weakened, removed, or bypassed on some
        path, the truncated length causes a short read and the record is parsed against
        the wrong `m.n` — with corrupt-file data. The failure is silent in production
        and invisible to any debug-build test, since the assert fires only where the
        bug does not matter.
Fix:    Either make the size check an active validation here
        (`if( nCellKey>SQLITE_MAX_U32 ) return SQLITE_CORRUPT_BKPT;`) or add a test in
        the b-tree layer that pins the guarantee this assert depends on and would fail
        if that guarantee were removed. At minimum, name the exact check in
        `sqlite3BtreeParseCellPtr()` that is being relied on, so the coupling is
        greppable.

[MINOR] 2. Coverage depth, sqlite_idx_rowid.c: typeRowid validation
Issue:  The compound condition is `typeRowid<1 || typeRowid>9 || typeRowid==7`, but the
        testcase() markers cover only 1,2,3,4,5,6,8,9 — every *accepted* value and no
        rejected one. There is no `testcase( typeRowid==7 )`, no marker at
        `typeRowid==0` (lower operand boundary) and none at `typeRowid==10` (upper
        operand boundary). Similarly, the header guard marks `szHdr==3` and
        `szHdr==(u32)m.n` but not `szHdr==2` or `szHdr==(u32)m.n+1`, so the failing
        side of each boundary is unmarked.
Impact: The third operand (`typeRowid==7`) is the only one that rejects IEEE floats. If
        it were deleted, the code would call `sqlite3VdbeSerialGet()` on a float and
        then read `v.u.i`, type-punning a double's bit pattern into a rowid — and no
        marker demands that a test exist to catch it. Under MC/DC, an operand with no
        case that makes it independently decide the outcome is not covered, whatever
        the branch percentage says.
Fix:    Add `testcase( typeRowid==7 );` and boundary markers for 0 and 10, plus
        `testcase( szHdr==2 );`, and a direct unit case asserting that a record whose
        last serial type is 7 returns SQLITE_CORRUPT and leaves `*rowid` unmodified.

[MINOR] 3. Failure paths, sqlite_idx_rowid.c: `if( rc ){ return rc; }`
Issue:  The single error return from `sqlite3VdbeMemFromBtreeZeroOffset()` bypasses
        `sqlite3VdbeMemReleaseMalloc(&m)`, unlike every other exit. This is correct
        only because that callee releases the Mem itself on the I/O-failure path and
        has nothing allocated on the OOM path — a contract documented at neither site.
        Nothing here asserts the post-failure state of `m`.
Impact: A leak or double-free introduced by a change on the callee side would not be
        caught by any assertion at this call site; it would surface only as a
        valgrind/ASAN report in whichever unrelated OOM-injection test happened to
        reach this line. The distinction between "callee frees" and "caller frees" is
        exactly the sort of coupling that rots.
Fix:    State the contract in a comment ("MemFromBtreeZeroOffset leaves m released on
        error"), and add `assert( m.szMalloc==0 );` before the early return so an
        injected I/O error in an OOM-simulation test trips immediately rather than
        leaking quietly. Confirm the fault-injection suite reaches both the resize and
        the ephemeral paths of that callee.

[MINOR] 5. Independence of verification, sqlite_idx_rowid.c: rowid extraction
Issue:  Two structural assumptions are made with no independent cross-check. First,
        `&m.z[szHdr-1]` assumes the final serial type occupies exactly one byte; if the
        record's last serial type is a multi-byte varint, this decodes only its final
        byte, whose value is necessarily <0x80 and may land in 1..9 — a false accept.
        Second, `&m.z[m.n-lenRowid]` assumes the rowid occupies the last `lenRowid`
        bytes of the record, i.e. that the body contains no trailing slack; the
        preceding checks never verify that the sum of the declared field sizes equals
        `m.n-szHdr`.
Impact: On a corrupt file, both assumptions can be violated simultaneously while every
        guard passes, and the function returns SQLITE_OK with a rowid assembled from
        bytes that are not the rowid field. Callers cannot distinguish that from a
        genuine value. No test compares this fast path against an independent decoder.
Fix:    Add a differential test: for a large generated corpus of records (valid and
        mutated), compare this function's result against a straightforward reference
        that fully walks the header with `sqlite3GetVarint32()`, accumulates field
        offsets, and extracts the last field by computed offset. Any disagreement is
        either a bug here or a case worth documenting as deliberately-tolerated garbage.

[NOTE] 9. Documentation, sqlite_idx_rowid.c: `szHdr<3`, `v`, error contract
Issue:  The constant 3 has no derivation — a reader cannot tell whether it is
        "1 header-length byte + 1 column type + 1 rowid type" or something else, nor
        why 2 is impossible. There is no comment explaining why reading the serial type
        at `szHdr-1` is legitimate (the single-byte-varint assumption above). `Mem v`
        is declared uninitialized and passed to `sqlite3VdbeSerialGet()`, its safety
        resting entirely on the 1..9 range check several lines earlier, with nothing
        saying so. The header comment does not state what happens to `*rowid` on error.
Impact: Each of these is a load-bearing assumption that a future maintainer must
        re-derive, and any of them can be broken by an edit that looks locally correct.
Fix:    One line each: derive the 3; note that serial types 1..9 always encode as a
        single varint byte so the last header byte is the rowid's type; note that `v`
        needs no init or release because only integer serial types reach the call; and
        document that `*rowid` is untouched unless SQLITE_OK is returned.

[NOTE] 8. Test what you ship, sqlite_idx_rowid.c: testcase()/assert() density
Issue:  All the coverage instrumentation (`testcase()`) and all the invariant checks
        (`assert()`) vanish from the release artifact. The build in which coverage is
        measured is therefore not the build that ships, and the shipped build's
        behavior when an assert's condition is violated — notably the `nCellKey`
        32-bit assumption — is a different code path from the one measured.
Impact: A corrupt-file case that aborts loudly in the tested build may truncate
        silently in the shipped one.
Fix:    Ensure the corrupt-database corpus is replayed against an NDEBUG,
        release-optimization build with the same assertions checked externally (exit
        code, returned error, output state), not only against the coverage build.
```

**Well handled, no finding:** the corruption exit is a single labelled path that releases `m` and returns a distinct error code, so there is one place to audit for leaks rather than three; the `testcase()` markers on `szHdr==3`, `szHdr==(u32)m.n` and `(u32)m.n==szHdr+lenRowid` show the boundaries were identified deliberately rather than left to chance — this is above the norm even if the rejected side is under-marked.

```
Verdict: The logic is defensible and clearly written by someone who knew the input was
hostile, and the boundary markers show the dangerous values were consciously enumerated.
But confidence in it rests almost entirely on an external test suite that this file gives
no way to inspect, and on cross-module guarantees (payload buffer padding, 2GiB cell
rejection, callee-frees-on-error) that are asserted in debug builds or not at all. The
code is memory-unsafe-adjacent by construction: two varint decodes can consume bytes
outside the record, and the only thing preventing that from mattering is which internal
branch the payload fetch took. Because there is no seam, none of this can be tested
directly — the corruption branches are reachable only by crafting whole database files,
which is why the file compensates with coverage markers instead of assertions. Trustworthy
in its current, heavily-exercised deployment; fragile against any change to its neighbours,
and not verifiable in isolation.

Highest-leverage next steps:
1. Extract the byte-buffer parsing into a pure `(const u8*, int, i64*)` function and put a
   coverage-guided fuzzer on it under ASAN, with the invariant "never reads outside the
   supplied buffer". This simultaneously fixes the testability gap and is the only thing
   that will settle whether the szHdr==m.n over-read is exploitable.
2. Add the missing negative-boundary cases and markers — typeRowid 0, 7, 10 and szHdr 2 —
   with a test that asserts SQLITE_CORRUPT and an unmodified *rowid, so that deleting the
   `typeRowid==7` operand turns something red.
3. Replace the release-disabled `(nCellKey & SQLITE_MAX_U32)` assert with an active check,
   or add a b-tree-layer test that pins the guarantee it depends on, so the 32-bit
   truncation cannot become silent in a shipped build.
```