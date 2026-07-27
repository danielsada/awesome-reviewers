# correctness-properties-review.md

Fixture: `sqlite_idx_rowid.c`  
Elapsed: 264s

---

# Correctness Properties Review — `sqlite3VdbeIdxRowid()`

```
State variables:
  pCur                : BtCursor. Position + pCur->info.nPayload. Written by btree layer, read here.
  page bytes behind pCur : attacker-controlled octets (corrupt file). Owned by pager/pcache.
                        Aliased by m.z on the "local payload" path.
  m                   : Mem {z, n, flags, szMalloc, db}. Written by MemInit / MemFromBtreeZeroOffset /
                        MemReleaseMalloc. Two legal representations only:
                          (a) MEM_Ephem, z -> page buffer, szMalloc==0
                          (b) MEM_Blob,  z -> heap block of n+2 bytes, z[n]==z[n+1]==0, szMalloc>0
  v                   : Mem, uninitialized on entry; only u.i and flags written, by sqlite3VdbeSerialGet.
  *rowid              : caller-owned output.
  nCellKey (i64), szHdr, typeRowid, lenRowid (u32) : locals.
  db->mallocFailed, lookaside : mutated indirectly by T2/T8.
  sqlite3SmallTypeSizes[] : immutable global; index domain 0..127.

Type invariants:
  m.n in [0, INT_MAX]; m.z != NULL whenever rc==SQLITE_OK; m is never MEM_Dyn / MEM_Agg
  (so ReleaseMalloc, not MemRelease, is the correct destructor).
  typeRowid at point of use in {1,2,3,4,5,6,8,9}; lenRowid in {0,1,2,3,4,6,8}.

Invariants:
  I1. Every byte dereferenced lies inside the buffer m.z refers to.
  I2. On every return path, m owns no heap allocation.
  I3. When m is MEM_Ephem, the aliased page remains resident and unmodified until the last read.
  I4. *rowid is written iff SQLITE_OK is returned, and only from an initialized v.u.i.
  I5. Any record from which a rowid cannot be safely extracted yields SQLITE_CORRUPT, never OK.
  I6. The function mutates no database, cursor, or page state: it is pure w.r.t. the engine and
      therefore idempotent and safely retryable.
  I7. m.n == payload size; 3 <= szHdr <= m.n; szHdr + lenRowid <= m.n.

Liveness:
  L1. Terminates in a bounded number of steps (no loop, no retry, no wait).
  L2. Every resource acquired is released on every path, including error paths.
  L3. No lock/lease acquired here, so no deadlock or starvation is introduced.

Transitions:
  T1. MemInit(&m, db, 0)                 always; effect flags=0, szMalloc=0 (precondition of T2).
  T2. MemFromBtreeZeroOffset(pCur,nCellKey,&m)  always; effect m := (a) alias of page when the whole
      payload is page-local, else (b) heap copy padded with two zero bytes. May fail NOMEM/CORRUPT/IOERR.
  T3. varint read at m.z[0]              unconditional; reads 1..9 bytes from offset 0.
  T4. reject szHdr<3 || szHdr>(u32)m.n.
  T5. varint read at m.z[szHdr-1]        reads 1..9 bytes from offset szHdr-1.
  T6. reject typeRowid outside {1..6,8,9}; reject (u32)m.n < szHdr+lenRowid.
  T7. SerialGet(&m.z[m.n-lenRowid], typeRowid, &v); *rowid = v.u.i.
  T8. ReleaseMalloc(&m); return.

Environment transitions (not written as code):
  E1. Page bytes are arbitrary and adversarially chosen.
  E2. The cell payload ends exactly at pPage->aDataEnd (no trailing slack in the page image).
  E3. T2 fails after partially constructing m.
  E4. Payload size >= 2^31 survives cell parsing.
  E5. Caller invokes with a cursor in the "requires restore" state.
  E6. Another connection/thread touches the same page between T2 and T7.
```

---

```
[MINOR] I1 (memory safety of varint decode), sqlite3VdbeIdxRowid:getVarint32NR(&m.z[szHdr-1])
Property: every octet dereferenced lies within [m.z, m.z + m.n).
Trace:
  Initial: a corrupt index cell whose payload is entirely page-local and ends exactly at
           pPage->aDataEnd (E1 + E2). Payload = 05 01 01 01 FF, so m.n == 5.
  1. T2 takes the ephemeral branch (amt <= available): m.z -> page byte 0, m.n = 5, szMalloc = 0.
     No zero padding is written, because the resize/copy branch was not taken.
  2. T3 decodes szHdr = 5 from m.z[0].
  3. T4 passes: 5 >= 3 and 5 <= m.n (the code deliberately admits szHdr == m.n; see
     testcase( szHdr==(u32)m.n )).
  4. T5 evaluates getVarint32NR(&m.z[4]): the first byte is 0xFF >= 0x80, so sqlite3GetVarint32
     is entered and dereferences m.z[5], and while continuation bits keep being set, m.z[6]..m.z[12].
  Violated: I1. Bytes m.z[5..12] are outside the record and outside the page's usable area.
Impact: the decoded value is necessarily >= 0x80, so T6 rejects it and SQLITE_CORRUPT is returned;
  no wrong answer is ever produced. The only effect is the read of up to 8 adjacent octets. This is
  harmless only because page buffers are over-allocated (pcache1 appends szExtra == ROUND8(sizeof(MemPage))
  plus the header after the page image), so the read stays inside the same malloc block. That
  guarantee is load-bearing here and is stated nowhere at this call site. Nothing detects a violation;
  a sanitizer would only flag it if page images were ever allocated exactly.
  The same shape occurs at T3 with m.n == 0 (a corrupt cell declaring zero payload): m.z[0..8] are
  read before T4 can reject, since neither m.n > 0 nor szHdr <= m.n has been established yet.
Fix: establish the read window before reading. Either (a) require m.n >= 1 before T3 and
  szHdr <= m.n - 1 ... but that does not bound the multi-byte case; better (b) read a single octet
  and reject >= 0x80 outright, since every legal rowid serial type and every legal header size that
  passes the subsequent checks is single-byte at that position:
      typeRowid = ((u8*)m.z)[szHdr-1]; if( typeRowid>=0x80 ) goto idx_rowid_corruption;
  and symmetrically guard T3 with `if( m.n<3 ) goto idx_rowid_corruption;` before the first decode.
  Regression test: an exhaustive small-scope fuzz over index payloads of length 0..12 with the last
  header byte in {0x00..0xFF}, run under ASAN with a pcache that allocates page images exactly
  szPage bytes with a guard page after.
```

```
[NOTE] I2 (no leak) depends on an unstated callee postcondition, at `if( rc ){ return rc; }`
Property: on every return path m owns no heap allocation.
Trace attempt:
  Initial: m initialized by T1 (szMalloc == 0).
  1. T2 (E3) fails. The early return runs no destructor.
  Violated: nothing, provided sqlite3VdbeMemFromBtreeZeroOffset guarantees that on failure m is
  either untouched or already released. vdbeMemFromBtreeResize does call sqlite3VdbeMemRelease on
  the sqlite3BtreePayload error path, and returns before allocating on the ClearAndResize error path,
  so the property holds today.
Impact: none today. This is the reason-it-holds that a future change will break: any new failure
  mode in the fetch path that leaves a buffer attached silently leaks it here, and a leak in a
  corrupt-file path is exactly the case least likely to be covered by tests.
Fix: route the failure through the existing label (`if( rc ) goto idx_rowid_corruption_rc;` releasing
  m before returning rc) so that correctness is local, or assert( m.szMalloc==0 ) before the return.
```

```
[MINOR] I7/I1 (m.n >= 0) is enforced only by an assert that checks the wrong bound
Property: m.n, an int, is non-negative, so that (unsigned)m.n is a faithful upper bound in T4 and
  m.n - lenRowid in T7 is a non-negative offset.
Trace:
  Initial: E4 — a cell whose parsed payload size is 0x80000000.
  1. nCellKey = 0x80000000. The assert `(nCellKey & SQLITE_MAX_U32)==(u64)nCellKey` PASSES: it checks
     that the value fits in 32 bits, while the comment above it and all downstream arithmetic require
     it to fit in 31. In a release build the assert is absent in any case.
  2. T2 sets m.n = (int)0x80000000 = INT_MIN.
  3. T4 compares szHdr > (unsigned)m.n == 0x80000000 — effectively no bound at all.
  4. T7 indexes m.z[INT_MIN - lenRowid].
  Violated: I1, catastrophically.
Impact: out-of-bounds read at an arbitrary negative displacement. Unreachable in practice because
  sqlite3BtreeParseCellPtr and SQLITE_MAX_LENGTH cap payloads far below 2GiB — but that is the
  comment's claim, not a mechanism visible here, and the local assert does not actually check it.
Fix: make the assert match the invariant it is standing in for:
  assert( nCellKey>=0 && nCellKey<=0x7fffffff ); and prefer carrying the length as u32 so that
  the negative state is unrepresentable rather than merely improbable.
```

```
[NOTE] I5 is weaker than the function's name suggests: a well-formed-looking corrupt record yields a
       silently wrong rowid with SQLITE_OK. Symbol: the T6 length check.
Property (as implemented): "the record is long enough that reading lenRowid bytes off its tail is
  in bounds" — NOT "the last field of the record is the integer at offset szHdr-1".
Trace:
  Initial: corrupt payload 05 01 01 01 09, m.n == 5.
  1. szHdr = 5 == m.n, accepted.
  2. typeRowid = m.z[4] = 9, accepted. lenRowid = sqlite3SmallTypeSizes[9] = 0.
  3. T6: (u32)m.n < szHdr + 0 is false, so the check passes even though the record has an empty body.
  4. T7 forms the pointer &m.z[m.n-0] == m.z + m.n (one past the end; legal to form, and never
     dereferenced only because SerialGet cases 8 and 9 synthesize 0/1 without touching buf), and
     returns *rowid = 1 with SQLITE_OK.
  Violated: nothing in I1 (by a subtle, unwritten reason). I5's *intent* is violated: a record whose
  header declares three fields and whose body is empty is accepted as valid.
Impact: caller (OP_IdxRowid, OP_Seek, deferred FK and index repair paths) proceeds against rowid 1.
  On a corrupt file this is within SQLite's stated contract — corrupt input may give wrong answers,
  it must not crash — so this is deliberate, not a bug. It is recorded here because two facts the
  code depends on are written down nowhere: (i) lenRowid can be 0, so the T6 check degenerates;
  (ii) safety at step 4 rests entirely on sqlite3VdbeSerialGet not dereferencing buf for types 8/9.
Fix: none required for safety; add the comment "lenRowid may be 0 for serial types 8 and 9; the
  pointer formed below is then one-past-the-end and must not be dereferenced — sqlite3VdbeSerialGet
  guarantees this for those two types," plus an assert( lenRowid>0 || typeRowid>=8 ).
```

```
[NOTE] I3 holds only because of what is absent between T2 and T7.
Property: while m is MEM_Ephem, m.z aliases a live, pinned, unmodified page buffer.
Reason it holds: between the fetch and the last dereference the code calls only getVarint32NR,
  an array lookup, and sqlite3VdbeSerialGet. None of these enter the pager, move the cursor, allocate
  in a way that could trigger cache spill, or release the page reference; and the connection mutex
  plus btree table locks exclude E6. Consequently no reordering or eviction is possible.
Impact: none today. The hazard is that this is a property of *omission*: inserting any error-reporting,
  logging, sqlite3VdbeMemMakeWriteable, OOM-handling, or btree call into this window turns m.z into a
  dangling or stale alias, and the failure would be silent and load-dependent.
Fix: a one-line comment marking the region ("m.z may alias the page image; no btree/pager call may be
  made before the final read"), and a debug-build guard (e.g. incrementing a pager "no-reentry" counter
  around the region) so that a future insertion trips an assert rather than corrupting a read.
```

```
[NOTE] E5: the cursor-validity precondition is enforced only by an assert.
Property: pCur is positioned and does not require sqlite3VdbeCursorRestore before
  sqlite3BtreePayloadSize is meaningful.
Reason it holds: every in-tree caller restores the cursor first. Mechanism class: Documented +
  debug-only Checked. In a release build a caller violating it reads a stale pCur->info.nPayload and
  a stale page alias, which then flows straight into T2. Nothing would detect it.
Fix: no change proposed for a hot path; recorded so that the precondition is at least enumerated.
```

---

```
Properties verified:
  I2 — holds on all four return paths. Success and both corruption paths call
       sqlite3VdbeMemReleaseMalloc; the early rc path holds only via the callee postcondition
       documented in the [NOTE] above. ReleaseMalloc (rather than MemRelease) is sufficient
       because m can only ever be MEM_Ephem (szMalloc==0, nothing owned) or a plain heap Blob;
       no path can attach an xDel destructor or an aggregate context to m, so no destructor is skipped.
  I4 — *rowid is assigned on exactly one path, after typeRowid has been narrowed to {1..6,8,9}.
       Every one of those cases in sqlite3VdbeSerialGet writes both u.i and MEM_Int before returning,
       so v.u.i is never read uninitialized. Types 0, 7, 10, 11 — the ones that would leave u.i
       undefined or non-integral — are exactly the ones rejected. v is never released, and correctly
       so: no integer case allocates.
  I6 — the function performs no write to any database, cursor, page, or shared structure. It is pure
       apart from the transient allocation. Therefore duplicate invocation, invocation after a caller
       timeout, retry after an aborted statement, and concurrent invocation on distinct cursors are
       all equivalent to a single invocation. Crash at any point loses only stack state. This is why
       none of the crash/duplicate/reorder/partial-failure transitions produce a finding: there is no
       multi-write sequence and no persistent state to leave half-applied.
  I7 (szHdr bound) — szHdr>(unsigned)m.n is rejected, and szHdr+lenRowid cannot overflow u32 since
       szHdr <= m.n <= INT_MAX and lenRowid <= 8. The subtraction m.n-lenRowid is non-negative given
       m.n >= szHdr+lenRowid >= lenRowid.
  L1, L3 — straight-line code, no loop, no retry, no blocking primitive, no allocation retry loop.
       Bounded by a constant number of steps. Cannot deadlock, livelock, or starve, and introduces no
       lock-ordering obligation.
  Array indexing of sqlite3SmallTypeSizes — index is bounded to <= 9 before use, well inside the table.

Unverified:
  1. Whether m.z[m.n .. m.n+7] is always inside a live allocation on the ephemeral path. This decides
     whether finding 1 is [MINOR] (benign over-read into the page's trailing extra area) or [MAJOR]
     (heap over-read). Settled by: reading pcache1Alloc/sqlite3PagerSetPagesize to confirm every page
     image is followed by at least 8 bytes of same-block slack in every build configuration
     (including SQLITE_ENABLE_MEMORY_MANAGEMENT, custom sqlite3_pcache_methods2 implementations
     supplied by an application, and pages backed by SQLITE_CONFIG_PAGECACHE memory). An
     application-supplied pcache that allocates exactly szPage+szExtra with no slack after the page
     image is the case to check.
  2. Whether sqlite3BtreeParseCellPtr rejects nPayload == 0 for index cells, i.e. whether the m.n == 0
     variant of finding 1 is reachable at all. Settled by reading btreeParseCellPtrIndex.
  3. Whether any caller can reach this function with a payload size >= 2^31 (finding 3). Settled by
     confirming the cell-size clamp in btreeInitPage/btreeParseCellPtr against page-count limits.

Highest-leverage next steps:
  1. Replace the getVarint32NR at szHdr-1 with a single-octet read plus an explicit >= 0x80 rejection,
     and add an m.n >= 3 guard before the first decode. This removes both over-read shapes without
     changing any accepted input, and makes the function's memory safety self-contained rather than
     dependent on page-buffer padding.
  2. Fix the range assert to assert( nCellKey>=0 && nCellKey<=0x7fffffff ) so it checks the 31-bit
     bound the comment claims and the code requires, not the 32-bit one.
  3. Write down the three unwritten reasons this code is safe: lenRowid may be 0 and SerialGet types
     8/9 do not dereference; no btree or pager call may appear between the fetch and the final read
     while m is ephemeral; the fetch releases its own buffer on failure. Each is a comment plus,
     where cheap, an assert.
  4. Add a small-scope exhaustive test: for payload lengths 0..12 and all values of the byte at
     szHdr-1, assert the function returns without any read outside [m.z, m.z+m.n), using a debug
     pcache that guards the byte after the page image.
```
