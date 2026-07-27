# logging-and-observability-review.md

Fixture: `sqlite_idx_rowid.c`  
Elapsed: 97s

---

```
Component:        sqlite3VdbeIdxRowid() — extracts the trailing rowid from an index
                  record read out of a possibly-corrupt (attacker-supplied) database file.
Failure modes:    Corrupt header size; non-integer or reserved serial type for the rowid;
                  record truncated before the rowid; I/O error or OOM while faulting the
                  payload in; violation of the "payload < 2GiB" invariant that this function
                  assumes has already been checked upstream.
Consumers:        The embedding application via the return code; whatever handler (if any)
                  is registered with sqlite3_log(); operators of any service that stores
                  user-supplied or otherwise untrusted SQLite files.
Sensitive data in scope: The index key payload itself (m.z) — arbitrary user row data,
                  potentially regulated or secret, and fully attacker-controlled in the
                  corrupt-file case. None of it may be written to a record.
```

---

```
[MAJOR] Detectability, sqlite3VdbeIdxRowid:  if( rc ){ return rc; }
Issue:    The only failure path in this function that is not corruption produces no signal
          whatsoever. sqlite3VdbeMemFromBtreeZeroOffset() can fail with SQLITE_IOERR_*
          or SQLITE_NOMEM; the code returns rc bare. The corruption paths at least route
          through SQLITE_CORRUPT_BKPT, which logs. This path routes through nothing.
Scenario: A failing disk returns short reads on one index B-tree. Queries begin failing
          intermittently. The application surfaces "disk I/O error" with no origin. The
          responder cannot tell whether the fault is in the journal, the main file, a
          specific index, or the OS layer, because the one frame that knows it was reading
          an index payload emitted nothing.
Fix:      Route this return through the same instrumentation used for corruption — an
          sqlite3_log() at the point of detection carrying the error code and the source
          location, so I/O and OOM failures inside index traversal are as attributable as
          corruption already is.
```

```
[MAJOR] Detectability, sqlite3VdbeIdxRowid:  assert( (nCellKey & SQLITE_MAX_U32)==(u64)nCellKey );
Issue:    Two invariants are enforced only by assert(): cursor validity, and that the
          payload size fits in 32 bits. Both compile out under NDEBUG, which is how this
          ships. The comment explicitly delegates the check to
          sqlite3BtreeParseCellPtr() — a cross-module trust assumption with no runtime
          verification and no record if it is ever wrong.
Scenario: A regression, an unusual page layout, or a corruption pattern that
          ParseCellPtr does not cover lets a >2GiB nCellKey through. The (u32) cast
          truncates silently. The function then reads a wrong-length payload and either
          returns a plausible-looking wrong rowid or faults. Nothing distinguishes this
          from ordinary operation; the first symptom is a wrong query result or a crash
          with no preceding record. This is precisely the "component believes nothing
          went wrong but something did" case.
Fix:      Convert the width invariant into a production-live check that jumps to
          idx_rowid_corruption (it is a corruption condition by the code's own comment),
          so the failure is both handled and recorded in release builds rather than
          being a debug-only belief.
```

```
[MAJOR] Detectability / Integrity, sqlite3VdbeIdxRowid:  return SQLITE_CORRUPT_BKPT;
Issue:    All corruption detection here terminates in sqlite3_log(), whose default handler
          is no handler. Out of the box, every corruption event this function detects is
          discarded. Detection exists; delivery is opt-in and defaults to off.
Scenario: A service accepts uploaded SQLite files. An attacker submits a crafted file. The
          engine correctly detects the malformed index record and rejects the query — a
          security-relevant event, on the failure side, which is the interesting side. The
          operator has configured no log callback. The attack leaves no trace anywhere;
          the attacker learns the boundary of the validator by probing, silently, for as
          long as they like.
Fix:      Not fixable inside this function, and correctly delegated — but it belongs in the
          integrator's checklist as a hard requirement, not a nicety: register an
          sqlite3_config(SQLITE_CONFIG_LOG, ...) handler and treat SQLITE_CORRUPT from it
          as a security event, not a data-quality nuisance.
```

```
[MAJOR] Content / Volume, sqlite3VdbeIdxRowid:  idx_rowid_corruption label
Issue:    No bound on emission. Corruption is a property of stored data, so it recurs on
          every row touched. This function is called per index entry during a scan; a
          corrupt index yields one log record per attempted read, with no rate limiting,
          sampling, or dedup at any layer between here and the handler.
Scenario: A large corrupt index is scanned. Millions of near-identical records are emitted
          in seconds. If the handler ships synchronously to a collector, the corrupt-file
          query now also causes a latency incident; if it writes locally, it fills the disk
          — during the incident it was meant to explain. The genuine first occurrence is
          buried under its own repetitions.
Fix:      Apply rate limiting or first-occurrence-plus-count aggregation in the
          SQLITE_CONFIG_LOG handler, keyed on (errcode, line). Treat the log callback as
          load-bearing production code with a volume ceiling, not as a passthrough.
```

```
[MINOR] Context and correlation, sqlite3VdbeIdxRowid:  return SQLITE_CORRUPT_BKPT;
Issue:    The emitted record carries a source line number and ten characters of source ID.
          It does not carry the database file, the attached-schema name, the page number,
          the cursor, or the connection — despite sqlite3 *db and BtCursor *pCur being in
          scope and otherwise unused for diagnostics.
Scenario: A process has main, temp, and three ATTACHed databases open. A corruption record
          appears. The responder knows which line of SQLite noticed, which is the one thing
          they could already have guessed from the error code, and cannot determine which
          file to take offline, which page to examine, or which tenant is affected.
Fix:      Extend the corruption reporting path to attach the database filename and the page
          number from the cursor. The identity of the damaged object is the single field
          that turns this record from a category into an actionable location.
```

```
[MINOR] Detectability, sqlite3VdbeIdxRowid:  three distinct `goto idx_rowid_corruption`
Issue:    Three genuinely different malformations — header size out of range, serial type
          not an integer type, record too short to hold the declared rowid — converge on
          one label and therefore one __LINE__, producing one indistinguishable record.
Scenario: A fleet-wide uptick in corruption records. Is this a truncating write path
          (short records), a bit-flip in type bytes, or a header-corrupting bug? The
          record cannot say, so the investigation starts from zero on a fault that the
          code had already classified precisely and then discarded the classification.
Fix:      Use three separate labels or three inline SQLITE_CORRUPT_BKPT sites so each
          malformation gets a distinct event identity, preserving the discrimination the
          checks already perform.
```

```
[MINOR] Structure, sqlite3VdbeIdxRowid:  SQLITE_CORRUPT_BKPT event identity
Issue:    The event identity is a source line number rendered into a prose string. Line
          numbers shift with every release, so the stable key for "this specific corruption
          check fired" changes silently between builds; and the record is unstructured text
          requiring regex extraction, with severity implied by the errcode rather than
          carried as a field.
Scenario: A dashboard or alert keyed on the line number of this check goes quiet after an
          engine upgrade. Nobody notices, because a quiet corruption dashboard looks like
          good news. The next incident is detected by a customer.
Fix:      In the log handler, normalize into structured fields (errcode, source_id, line,
          severity) rather than matching on message text, and key any alert on the errcode
          class rather than on the line number, which is a build-local detail and not a
          compatibility surface anyone should depend on.
```

```
[NOTE] Sustained usefulness, sqlite3VdbeIdxRowid:  testcase(...) macros throughout
Issue:    Not a defect — an unusually strong positive worth naming. Every boundary the
          validation logic depends on (szHdr==3, szHdr==m.n, szHdr>0x7fffffff, each
          admissible typeRowid, the exact-fit length case, and m.szMalloc!=0 on the
          corruption path) is registered as a coverage obligation. The corruption paths —
          exactly the paths this review expects to find untested everywhere else — are
          demonstrably exercised.
Scenario: n/a.
Fix:      None. This is the standard the rest of the review asks for: detection that has
          been exercised rather than assumed.
```

```
[NOTE] Content, sqlite3VdbeIdxRowid:  whole function
Issue:    Not a defect. Zero payload bytes reach any record. The corruption reports carry
          only a line number and a truncated build identifier — a reference to the code,
          never the data. There is consequently no log-injection surface (CWE-117) despite
          m.z being wholly attacker-controlled, and no leakage surface (CWE-532) despite
          the buffer containing arbitrary user row data.
Scenario: n/a.
Fix:      None. Preserve this property: any future attempt to add "helpful" diagnostics
          here by dumping the header bytes or the record prefix would convert a clean
          function into a data-exfiltration path fed directly by the attacker.
```

---

```
Would go unnoticed:
  - I/O errors and OOM inside index payload reads: no record at any severity, anywhere.
  - Any breach of the 32-bit payload-size invariant in a release build: silently truncated,
    producing wrong results rather than an error.
  - All corruption detection, in any deployment that has not registered a log callback —
    which is the default configuration.
  - Repeated probing of a service with crafted database files, when the corruption stream
    is either unhandled or so repetitive that it is filtered out.

Cannot reconstruct:
  - Which database file, page, or table the corrupt index entry belongs to.
  - Which of the three distinct malformations was detected.
  - Whether a given error was corruption, I/O failure, or memory exhaustion, from the
    record alone.
  - Whether corruption is new or a long-standing condition being re-encountered, since
    records are unbounded and undeduplicated.

Must not be kept:
  - Nothing. This function records no payload content, no user data, and no
    attacker-controlled bytes. On the liability axis it is clean.

Highest-leverage next steps:
1. Register an SQLITE_CONFIG_LOG handler in every deployment and treat SQLITE_CORRUPT
   from it as a security event. Detection that reaches nobody is not detection.
2. Attach database filename and page number to corruption reporting, so a record names a
   location rather than a category.
3. Give the non-corruption failure return (I/O, OOM) a signal at the point of detection;
   it is currently the only wholly silent path in the function.
4. Bound and deduplicate the corruption stream in the handler before a corrupt file can
   turn a data problem into an availability problem.
5. Promote the 32-bit payload-size assert to a release-build corruption check, so the
   invariant is verified where it matters rather than only where it is convenient.
```
