# operational-resilience-review.md

Fixture: `sqlite_idx_rowid.c`  
Elapsed: 205s

---

```
Component:      sqlite3VdbeIdxRowid() — extracts the trailing rowid from an index record
                read out of a (possibly corrupt) database file.
Dependencies:   BtCursor/pager/page-cache (critical), VFS xRead via overflow-page traversal
                (critical, blocking, unbounded), heap allocator via
                sqlite3VdbeMemFromBtreeZeroOffset (critical), sqlite3SmallTypeSizes and
                sqlite3VdbeSerialGet (in-process, pure), the file contents themselves
                (untrusted input, treated as a dependency here).
Blast radius:   In-process and per-connection. A fault reaches: the current statement, the
                connection's mutex holder, anything blocked on that connection, and — via
                held read locks — checkpointers/writers on the same file. It does not cross
                the process boundary and does not amplify onto any other component.
Target:         None stated. SQLite is a library with no availability objective of its own;
                it inherits whatever the embedder has. That absence is the reason several
                items below are judgement calls rather than violations.
```

---

```
[MAJOR] 1. Integration points / 6. Overload, sqlite3VdbeIdxRowid: nCellKey =
        sqlite3BtreePayloadSize(pCur); sqlite3VdbeMemFromBtreeZeroOffset(pCur,(u32)nCellKey,&m)
Fault:        An index entry declares a payload of up to SQLITE_MAX_LENGTH (1 GiB default,
              2 GiB ceiling per the comment). The size is read from the file, so it is
              attacker- or corruption-controlled. This will happen: it is the ordinary case
              for a fuzzed, truncated, or hostile .db, and the reachable path (OP_IdxRowid,
              OP_Seek, OP_IdxDelete, integrity_check) is on the normal query path.
Propagation:  The function needs at most 9 bytes — the tail of the record — but materializes
              the entire entry. If the payload is not page-local it takes the
              vdbeMemFromBtreeResize branch: one heap allocation of amt+1, plus a walk of the
              whole overflow-page chain, each link a pager fetch that may miss the cache and
              hit the VFS. Resource consumed: heap and page cache, held for the duration of a
              single opcode. Who waits: the connection mutex is held throughout, so every
              other user of that connection blocks; the read transaction's lock is held, so
              WAL checkpoint/truncation and (in rollback mode) writers stall behind it.
Outcome:      Best case, SQLITE_NOMEM and a clean statement abort — a contained, correct
              degradation. Worse case in a memory-constrained embedder (WASM, mobile, a
              server process holding many connections), the allocation succeeds and pushes the
              process into OOM-kill or evicts the page cache wholesale, which is a
              whole-process outage caused by one bad record. Self-heals only in the sense
              that the statement fails; the memory pressure is felt by unrelated work.
Fix:          Read only the tail. The header prefix needed to parse szHdr is at most 5 bytes,
              and the rowid is at most 9 bytes at a known offset, so two bounded
              sqlite3VdbeMemFromBtree reads with offset (or a payload-fetch of
              min(nCellKey, 32) plus an explicit offset read at m.n-lenRowid) removes the
              dependence on record size entirely. Failing that, bound it: reject entries whose
              declared size exceeds a configured ceiling here rather than deferring to
              whatever the allocator does, and exercise it with a corpus entry carrying a
              1 GiB declared payload, asserting a bounded peak RSS rather than only a
              non-crash.
```

```
[MAJOR] 2. Timeouts, sqlite3VdbeIdxRowid: sqlite3VdbeMemFromBtreeZeroOffset(...)
Fault:        The underlying VFS read is slow rather than failing — a network filesystem
              stalls, a FUSE mount hangs, a disk enters a retry storm. This is the failure
              mode the review's premise names: not an error, a wait.
Propagation:  There is no timeout, no deadline, and no cancellation on this call. Crucially,
              sqlite3_interrupt and the progress handler are evaluated in the VDBE main loop
              between opcodes, not inside one; an overflow-chain traversal of a large record
              is a single uninterruptible opcode. So the caller's own cancellation mechanism —
              the one the embedder relies on — does not reach this code. The connection mutex
              and the read lock are held for the whole stall, so the wait is transitive: the
              application thread, any thread sharing the connection, and checkpointing all
              inherit it.
Outcome:      An application-visible hang of unbounded duration on a query that touches an
              index. It does not resolve on its own; it resolves when the storage layer does,
              or when someone kills the process. Explicitly needs a human.
Fix:          Two parts. Push the bound down: this is the VFS's job, and embedders on unreliable
              storage should be documented as needing an xRead with a deadline — but the
              contract should be stated, not assumed. And make the work interruptible: check
              db->u1.isInterrupted (or call sqlite3VdbeCheckFatalError-style logic) between
              overflow-page fetches so a long payload read honours sqlite3_interrupt. Exercise
              with a VFS shim that sleeps 30s in xRead and assert that sqlite3_interrupt
              returns control within a bounded time.
```

```
[MAJOR] 8. Degradation / plausible wrong answers, sqlite3VdbeIdxRowid:
        getVarint32NR((u8*)&m.z[szHdr-1], typeRowid) and
        sqlite3VdbeSerialGet((u8*)&m.z[m.n-lenRowid], typeRowid, &v)
Fault:        A corrupt record whose header is self-consistent enough to pass all three checks
              but whose field layout does not match. Two concrete shapes, both producible by a
              single flipped byte:
              (a) The final serial type is encoded as a multi-byte varint (e.g. 0x81 0x02).
                  The code does not locate the last type by walking the header; it assumes the
                  last type occupies exactly the byte at szHdr-1. It reads 0x02, gets a
                  "valid" typeRowid of 2, and proceeds.
              (b) The declared field sizes do not sum to m.n - szHdr. The rowid is then not
                  at m.n - lenRowid, but the only guard is m.n >= szHdr + lenRowid, which is
                  satisfied by almost any record.
Propagation:  No resource is exhausted and nothing spreads; the damage is in the return value.
              SQLITE_OK is returned with *rowid set from whatever bytes happen to sit at the
              end of the record. Callers treat that as a trustworthy rowid: OP_IdxDelete and
              the DELETE/UPDATE paths seek the table b-tree with it, integrity_check reports
              on it, OP_IdxRowid hands it to the query as a result.
Outcome:      A silently wrong rowid rather than SQLITE_CORRUPT. Users see wrong query results,
              or a write aimed at the wrong row — corruption converted from detected into
              propagated. It self-heals only when the underlying file is repaired.
              Containment argument, stated honestly: the database is already corrupt, so the
              dataset is untrustworthy regardless, and reads scoped to that file are already
              suspect. The reason this still rates Major rather than Note is the maxim: a
              plausible wrong answer is worse than an error, and here the code has already
              committed to detecting corruption — it returns SQLITE_CORRUPT_BKPT for three
              other shapes — so callers reasonably read SQLITE_OK as "this rowid is real".
Fix:          Walk the header. Parse serial types forward from the first byte after the header
              size varint, summing sqlite3VdbeSerialTypeLen for each; require that the walk
              lands exactly on szHdr, that the final type's varint begins at a position the
              walk reached, and that the accumulated body length equals m.n - szHdr. Any
              mismatch goes to idx_rowid_corruption. This is strictly more work per call, so
              if that cost is unacceptable on the hot path, the minimum is a check that the
              byte at szHdr-2 has its high bit clear (proving the last type is a single-byte
              varint), which closes shape (a) for one comparison. Exercise by adding both
              shapes to the corrupt-database fuzz corpus with an assertion that the result is
              SQLITE_CORRUPT, not merely that nothing crashes.
```

```
[MINOR] 9. Steady state / resource release, sqlite3VdbeIdxRowid: if( rc ){ return rc; }
Fault:        sqlite3VdbeMemFromBtreeZeroOffset fails — SQLITE_NOMEM on the resize path, or an
              I/O error from sqlite3BtreePayload after the buffer was already allocated.
Propagation:  This early return is the one exit that does not call
              sqlite3VdbeMemReleaseMalloc(&m). It is correct today only because the callee
              calls sqlite3VdbeMemRelease(pMem) on its own failure paths. That is a real
              invariant, not a bug — but it is an ownership rule held entirely in another
              translation unit, with nothing at this call site recording it. Every other exit
              in this function releases m, which makes the asymmetry read as an oversight to
              anyone modifying either side.
Outcome:      No leak in the current tree. The risk is future: a change to the callee's failure
              handling silently converts this into a per-failed-call heap leak on an error path
              that, by construction, fires under memory pressure — leaking most when memory is
              scarcest.
Fix:          Either route the failure through idx_rowid_corruption-style cleanup (goto a
              common exit that calls sqlite3VdbeMemReleaseMalloc(&m) and returns rc — the call
              is a no-op when szMalloc==0), or state the contract in a comment and back it with
              assert( m.szMalloc==0 ) before returning. Exercise with the existing OOM-injection
              harness, checking allocator balance rather than only the returned code.
```

```
[MINOR] 1. Integration points / input validation, sqlite3VdbeIdxRowid:
        getVarint32NR((u8*)m.z, szHdr)
Fault:        A zero-length or near-zero-length index payload — nCellKey == 0 — so m.n == 0.
Propagation:  The header varint is read before any check on m.n. getVarint32NR dereferences
              m.z[0] and may consume up to nine bytes, all past the end of the logical record.
              The read is in-bounds of the underlying allocation — page-local payloads point
              into a page-cache buffer that is followed by the PgHdr extra region, and the
              resized path allocates amt+1 with a zero terminator that halts any varint within
              one byte — so this is safe, but safe by properties of two other subsystems, not
              by anything visible here. The same applies to the read at &m.z[szHdr-1] when
              szHdr == m.n. The subsequent szHdr<3 || szHdr>m.n test does catch the corruption;
              it just catches it after the read.
Outcome:      No user-visible effect today. The exposure is that a future change to page buffer
              layout or to the resize padding turns a validated-corruption path into an
              out-of-bounds read on attacker-controlled files.
Fix:          Add if( unlikely(m.n<3) ) goto idx_rowid_corruption; before the first varint read
              — three bytes is already the minimum this function accepts via szHdr>=3, so this
              rejects nothing legitimate and costs one branch. Document the padding invariant
              the second read depends on with an assert on the terminator.
```

```
[MINOR] 4. Failing fast, sqlite3VdbeIdxRowid: the idx_rowid_corruption path
Fault:        An index whose entries are systematically corrupt — a damaged page, a truncated
              file — scanned by a query or by PRAGMA integrity_check.
Propagation:  Corruption is rediscovered per entry, and rediscovered only after the full
              payload has been fetched and copied. There is no memory of the previous failure
              at this layer: the expensive work (finding (1), the overflow-chain walk and the
              allocation) is repeated for every entry, and only then is the cheap check run
              that condemns it. This is precisely "work that proceeds through several stages
              before discovering it was doomed at the first."
Outcome:      Bounded in practice, because SQLITE_CORRUPT normally aborts the statement and the
              damage is confined to one query. It becomes visible on integrity_check, which is
              designed to keep going, where a corrupt index turns into a long, allocation-heavy
              scan at the moment an operator is already having a bad day.
Fix:          The cheap validations do not need the whole record. Fetching and validating the
              header prefix first — which falls out of the fix for finding (1) — makes
              rejection cost a few bytes instead of the entry. That is the review's "reject at
              the entrance, where rejection is cheap" applied at record granularity.
```

```
[NOTE] 1. Integration points / cross-module trust, sqlite3VdbeIdxRowid:
       assert( (nCellKey & SQLITE_MAX_U32)==(u64)nCellKey ); ... (u32)nCellKey
Fault:        sqlite3BtreeParseCellPtr fails to reject an oversized payload — a regression, or
              a build path where that check is weakened.
Propagation:  The 32-bit truncation is guarded only by assert(), which is compiled out of every
              shipped build (NDEBUG). The comment is explicit and honest that the invariant is
              enforced elsewhere, which is the right engineering call for a hot path. The
              residual exposure is small: if the invariant broke, the truncation would yield a
              smaller m.n, and every subsequent bound in this function is expressed relative to
              m.n, so the result is a wrong rowid or a corruption return rather than a memory
              error.
Outcome:      No user-visible effect. Recorded because it is a runtime-unchecked assumption
              crossing a module boundary in release builds, which is the kind of thing that
              should be a deliberate, documented decision rather than an inherited one. It is
              documented here — that is why this is a Note.
Fix:          None required. If the belt-and-braces version is wanted, the truncation is
              already free to check: if( nCellKey > SQLITE_MAX_U32 ) goto idx_rowid_corruption.
```

```
[NOTE] 8. Implicit invariants, sqlite3VdbeIdxRowid:
       Mem v; ... sqlite3VdbeSerialGet(..., &v); *rowid = v.u.i;
Fault:        A future relaxation of the typeRowid filter (or a new serial type) reaching
              SerialGet with v uninitialized and unowned.
Propagation:  Today this is correct: typeRowid is constrained to 1..6, 8, 9, every one of
              which SerialGet handles by writing u.i and MEM_Int with no allocation and no
              pointer into the record, so v needs neither initialization nor release. The
              constraint that makes it safe is three lines away and is expressed as a
              corruption check, not as a statement about v's lifetime.
Outcome:      None currently. Flagged because it is an undocumented coupling between a
              validation check and a memory-ownership decision.
Fix:          assert( v.flags & MEM_Int ) after the SerialGet call, or a one-line comment tying
              the typeRowid filter to why v is never released.
```

---

```
Survives:      Malformed headers: szHdr < 3, szHdr beyond the record, a final serial type
               outside 1..9, type 7 (float, which would make v.u.i garbage), and a record too
               short to contain the field it declares — all four are rejected explicitly, with
               unlikely() hints and a single cleanup exit that releases m on every path.
               Corruption is reported as a distinct, non-fatal error code rather than an
               abort, so callers can decide.
               Arithmetic: szHdr + lenRowid cannot wrap, because szHdr is already bounded by
               m.n (a non-negative int) and lenRowid by 8. Checked before the read, not after.
               No amplification of any kind. No retries, no fallback path, no background work,
               no queue, no timer, no shared mutable state, no accumulation. Nothing here can
               make a struggling dependency worse, and there is no recovery path to be
               synchronized across callers — which removes most of this review's failure
               modes by construction rather than by mechanism.
               Evidence, which is unusually strong for dimension 11: testcase() markers sit on
               every boundary value the checks care about (szHdr==3, szHdr==m.n, each valid
               typeRowid, the exact-length case, and m.szMalloc!=0 on the corruption exit),
               which is a machine-verified claim that both sides of each branch and each
               boundary are actually reached by the test suite. The corrupt-input path is
               continuously fuzzed. This is the opposite of "a belief".

Does not survive:
               Storage that is slow rather than broken. The payload read has no deadline and
               is not interruptible mid-opcode, so a hung VFS becomes an unbounded
               application-visible hang with the connection mutex and read lock held.
               A record declaring a very large payload, when the process cannot afford it:
               the whole entry is materialized to read nine bytes.
               A corrupt record with an internally inconsistent field layout: it returns
               SQLITE_OK and a wrong rowid instead of SQLITE_CORRUPT.

Amplifiers:    Modest, and all of the space-amplification kind rather than the load-
               amplification kind. The read-everything-to-use-nine-bytes pattern amplifies a
               small hostile input into a large allocation and a long I/O chain. The
               validate-after-materialize ordering amplifies the cost of rejecting bad data.
               Neither adds load to a struggling dependency, so neither can turn an incident
               into an outage the way a retry loop would.

Needs a human: Only one thing here cannot self-heal: the uninterruptible wait on a hung VFS
               (finding 2). Everything else terminates on its own — corruption returns an
               error, OOM returns an error, and the statement aborts. The wrong-rowid case
               (finding 3) needs a human too, but for a different reason: nothing reports it,
               so it is discovered later, by its consequences.

Highest-leverage next steps:
1. Stop reading the whole record. Fetch the header prefix, then read the rowid at a computed
   offset. This closes the unbounded-allocation exposure (1), makes corruption rejection cheap
   (finding 6), and shortens the window in which locks are held (2) — one change, three
   findings.
2. Make the payload read interruptible: honour sqlite3_interrupt between overflow-page fetches
   so the embedder's existing cancellation actually reaches this code, and state the timeout
   obligation on the VFS contract. Verify with a sleeping-xRead shim.
3. Validate the header layout — walk the serial types and require they sum to the record body —
   so an inconsistent record returns SQLITE_CORRUPT instead of a plausible wrong rowid. If the
   full walk is too costly for this path, take the one-comparison subset that proves the final
   serial type is a single-byte varint.
4. Add m.n<3 as an entry check so no varint is parsed before the length is known, removing the
   dependence on page-buffer padding for memory safety.
5. Make the rc!=0 exit symmetric with the others, or assert the ownership contract it relies
   on, so the error path stops depending on an invariant that is invisible at the call site.
```
