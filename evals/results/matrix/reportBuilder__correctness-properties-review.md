# correctness-properties-review.md

Fixture: `reportBuilder.ts`  
Elapsed: 252s

---

# Correctness Properties Review — `reportBuilder.ts`

```
State variables:
  RowHolder.rows            : Row[]; the working set; written by setRows, *aliased out* by getRows.
                              Written by: ReportLoader.load, ReportFilter.apply, buildReport (2 sites).
  <array returned by source.query> : owned by DataSource, not by this module; lifetime and sharing unknown.
  Row.postedAt              : Date (mutable object, aliased from source into formatter output).
  Row.amountCents           : number. Intended domain: finite integer. Nothing enforces it.
  Row.accountId, .category  : string. Intended domain: unknown; no charset/length constraint.
  buildReport locals        : loaded, rows (may be *the same holder* as loaded), lines.
  Flags                     : includeZero, groupByCategory, sortDescending, includeHeader, compact
                              — 5 booleans = 32 reachable configurations, 1 code path shape.
  Environmental (implicit, unnamed, and decisive):
    host timezone           : read by getFullYear/getMonth/getDate in ReportFormatter, exportCsv, archiveName.
    host default locale/ICU : read by String.prototype.localeCompare in regroup.
    max string length       : ceiling on ReportWriter.doWrite's join.
    JS single-threadedness  : the reason buildReport is currently atomic. Not stated anywhere.
  Threaded-but-dead state   : tenantId, requestId, locale are parameters on 6 signatures and are read
                              by exactly one of them (source.query). They are state in the type
                              signature only.

Type invariant (what *should* be unrepresentable):
  amountCents ∈ ℤ, finite.  postedAt is an instant, and the rendered date must be derived from a
  stated timezone, so (postedAt) alone is an insufficient input to the formatter.
  (groupByCategory ∧ compact), (includeHeader ∧ compact), (sortDescending ∧ groupByCategory ∧ compact)
  are all constructible and all mean something the code does not do.

Invariants:
  I1  Confinement: every row in the output belongs to tenantId, and to accountId.
  I2  Input immutability: the pipeline does not mutate state owned by DataSource or by the caller.
  I3  Conservation: |output lines| = |rows surviving the filter| (+1 iff a header was emitted), and
      the multiset of rows is preserved by every reordering step.
  I4  Rendering determinism: identical (rows, flags) produce byte-identical output on every host,
      every process, every deploy.
  I5  Date fidelity: the stamp printed for a row denotes the calendar day the row actually posted,
      under one stated timezone, and is the same day every other component assigns to it.
  I6  CSV structure: every record emitted by exportCsv has exactly 3 fields, and field i round-trips
      to input field i.
  I7  Result totality: buildReport's return value distinguishes "no report" from "empty report" from
      "report", and does so injectively.
  I8  Ordering semantics: the meaning of sortDescending does not depend on unrelated flags.
  I9  Boundedness: memory and output size have a ceiling and the ceiling is enforced.
  I10 Path confinement: archiveName produces a filename inside its intended directory, and two
      distinct archives never receive the same name.
  I11 Comparator totality: every comparator passed to sort is a total order on its input domain.

Liveness:
  L1  Every buildReport call terminates, returning a value or throwing visibly.
  L2  A violation of any of I1–I11 is eventually detected by something.

Transitions:
  T1  load          — enabled always; effect: holder.rows := <array from source.query> (reference).
  T2  filter        — enabled when !includeZero; effect: new holder, fresh array (filter allocates).
  T3  regroup       — enabled when groupByCategory ∧ !compact; effect: permutation, on a copy.
  T4  sort-in-place — enabled when sortDescending ∧ !groupByCategory; effect: permutation, IN PLACE
                      on whatever array the holder currently references.
  T5  format        — enabled always; effect: fresh string[] (map allocates).
  T6  unshift       — enabled when includeHeader ∧ !compact.
  T7  join          — enabled always; effect: one string of size Σ|lines|.
  Environment-supplied transitions (unwritten, but real):
  T8  the same DataSource serves a second, unrelated caller from the same array.
  T9  the host's timezone differs between two machines in the fleet, or crosses a DST boundary.
  T10 the host's default locale/ICU version differs between two machines or two Node releases.
  T11 accountId or category contains ",", "\"", "\n", "/", "..", or a leading "=".
  T12 source.query returns NaN / non-integer / null-coerced amountCents.
  T13 an archive file with the computed name already exists.
  T14 someone makes DataSource.query async — a weekly-edit-sized change that converts buildReport
      from atomic to interleavable.
```

---

```
[CRITICAL] I1 (confinement) is enforced by nothing, ReportLoader.load / ReportFilter.apply / ReportFormatter.format
Property: every Row reaching ReportWriter satisfies row.tenant == tenantId ∧ row.accountId == accountId.
Trace:
  Initial: a DataSource implementation with a per-account cache — the natural next edit to this file,
           and one whose shape this module already models: `query(accountId, tenantId, ...)` where
           tenantId is accepted and unused, exactly as ReportFilter and ReportFormatter accept and
           discard it.
  1. Tenant T1 calls buildReport(accountId="A", tenantId="T1"). Source populates cache["A"] = T1's rows.
  2. Tenant T2 calls buildReport(accountId="A", tenantId="T2"). Cache hit on key "A". Returns T1's rows.
  3. ReportFilter.apply(holder, "T2", ...) — parameter bound, never read. Passes all rows.
  4. ReportFormatter.format(holder, "T2", ...) — parameter bound, never read. Renders all rows.
  5. ReportWriter emits T1's transactions to T2.
  Violated: I1, at every layer simultaneously, with each layer holding the value that would have
            falsified it.
Impact:  Cross-tenant financial data disclosure. Nothing in this module can detect it: no layer ever
         compares a row against the tenantId it was handed. Note that the presence of tenantId in the
         signature is itself the proof that accountId is not globally unique — otherwise the parameter
         would be redundant. So accountId alone is known-insufficient as a key, and this module hands
         accountId-scoped data to tenant-scoped callers without a single check.
Fix:     Either (a) delete tenantId/requestId/locale from every signature that does not read them, so
         the code stops advertising an enforcement that does not exist, or (b) make the boundary
         structural: give Row a tenantId field and have load assert `rows.every(r => r.tenantId ===
         tenantId)`, throwing on mismatch. (a) is honest; (b) is safe; the present state — parameters
         that look like scoping and do nothing — is the worst of both, because it makes reviewers
         believe the check exists. Test: a DataSource stub that deliberately returns a foreign-tenant
         row must cause buildReport to throw, not to render.
```

```
[CRITICAL] I2 (input immutability), buildReport → `rows.getRows().sort(...)`
Property: buildReport does not mutate any array it does not own.
Trace:
  Initial: source.query returns a stored array by reference — e.g. `return this.cache[accountId]`,
           or `return this.loadedRows`. cache["A"] = [r1(500c, Jan), r2(100c, Feb), r3(900c, Mar)],
           chronological, as every other consumer expects.
  1. buildReport(..., includeZero=true, groupByCategory=false, sortDescending=true, ...).
  2. T1: loaded.rows === cache["A"] (setRows stores the reference; there is no copy anywhere in load).
  3. T2 is NOT enabled (includeZero=true), so `rows` is never rebound: `rows === loaded`, and
     rows.getRows() === cache["A"].
  4. T4: `rows.getRows().sort(...)` sorts cache["A"] IN PLACE → [r3(900), r1(500), r2(100)].
  5. T8: any other consumer of that DataSource reads cache["A"] and gets amount-descending order.
  Violated: I2, and whatever ordering guarantee the source published. The corruption outlives the
            call and is written into shared state.
Impact:  Silent, persistent, and cross-request. Worse, it is *flag-conditional*: with
         includeZero=false, T2 runs, `filter` allocates a fresh array, and the same line is harmless.
         So the defect is invisible to any test that exercises the common flag configuration, and
         appears only for callers who ask to include zero-amount rows — a combination nobody
         associates with sorting.
Fix:     `rows.setRows([...rows.getRows()].sort(...))`, matching what regroup already does correctly.
         Better, structurally: make RowHolder immutable (constructor-injected rows, no setRows,
         getRows returns `readonly Row[]` or a copy) so no consumer can ever mutate the held array.
         Best: have every stage return a new holder, as ReportFilter already does. Test: a DataSource
         stub returning a frozen array (Object.freeze) — the current code throws in strict mode
         under exactly one of the 32 flag combinations, which is the point.
```

```
[CRITICAL] I10 (path confinement + archive uniqueness), archiveName
Property: archiveName(accountId, when) yields a filename that stays inside its target directory and
          never collides with a distinct archive.
Trace A (confinement):
  Initial: accountId = "../../var/spool/cron/crontabs/root" (an accountId is an opaque string from a
           datastore; nothing in Row or in this signature constrains its charset).
  1. archiveName → "archive-../../var/spool/cron/crontabs/root-2026-07-26.csv"
  2. Caller does writeFile(join(archiveDir, name), csv).
  Violated: the write escapes archiveDir. Attacker-influenced accountId ⇒ arbitrary file write.
Trace B (collision / record loss):
  Initial: archive for 2026-07-26 exists as "archive-A-2026-07-26.csv". Host is UTC-7.
  1. Nightly job runs at 2026-07-27T02:00:00Z, passing that instant as `when`.
  2. when.getDate() is evaluated in local time → 26. Name = "archive-A-2026-07-26.csv".
  3. T13: the file exists. The write overwrites yesterday's archive.
  Violated: I10 uniqueness. The 26th's archive is gone and the 27th's is misnamed.
Impact:  Trace A is an authorization-boundary break. Trace B is silent permanent record loss — the
         file count stays plausible, so nothing alarms. Both are reachable in normal operation; B
         additionally fires spontaneously at every DST transition and at every deploy to a host with
         a different TZ.
Fix:     Validate accountId against a strict charset (or hash/encode it) before interpolation; derive
         the stamp in UTC (toISOString().slice(0,10)); make the write O_EXCL so a collision fails
         loudly instead of overwriting. Test: property test over accountIds containing "/", "..",
         NUL, and a test asserting archiveName is TZ-invariant for a fixed instant.
```

```
[MAJOR] I4, I5 (rendering determinism, date fidelity), ReportFormatter.format, exportCsv, archiveName
Property: the calendar day printed for a row is a pure function of (postedAt, a stated timezone), and
          is identical on every host.
Trace:
  Initial: row.postedAt = 2026-08-01T02:00:00Z. Report requested for August.
  1. Host X (TZ=UTC): getFullYear=2026, getMonth()+1=8, getDate()=1 → "2026-08-01".
  2. Host Y (TZ=America/Los_Angeles, same fleet, same deploy): getMonth()+1=7, getDate()=31
     → "2026-07-31".
  Violated: I4 — two hosts render the same input differently. I5 — the row is attributed to July on
            host Y, so a July report double-counts it and an August report that filters on the
            printed day omits it.
Impact:  Financial period misattribution at every month and year boundary, and non-reproducible
         reports. Row *counts* are identical on both hosts, so every count-based check passes; only
         the money moves. Undetectable without comparing two hosts' byte output.
         The same defect is duplicated verbatim in exportCsv and archiveName — three copies of an
         eight-token expression, in a file edited weekly, which guarantees they will drift.
Fix:     One shared `formatDay(instant, timeZone)` using an explicit IANA zone (Intl.DateTimeFormat
         with timeZone, or UTC), taking the zone as data rather than reading it from the host. Delete
         the other two copies. Test: run the formatter under TZ=UTC and TZ=Pacific/Kiritimati and
         assert identical output.
```

```
[MAJOR] I4 (determinism), regroup → localeCompare; and the dead `locale` parameter
Property: grouping order is a function of the request's locale, which the API accepts on six signatures.
Trace:
  Initial: rows with categories ["Öl", "Ost", "Zebra"].
  1. regroup calls a.category.localeCompare(b.category) with NO locale argument. It reads the host's
     default locale from the environment.
  2. Host X (en-US ICU): "Öl" < "Ost". Host Y (sv-SE): "Ö" sorts after "Z". Different order.
  3. The `locale` parameter threaded through load/apply/format is read by none of them.
  Violated: I4. Also the abstraction gap of Step 6: the interface claims locale-awareness that no
            implementation provides, while the actual locale dependency is an unnamed ambient input.
Impact:  Same input, different report, depending on host env and ICU version (which changes across
         Node upgrades — so output changes on a dependency bump, silently). Amount rendering has the
         mirror defect: `(cents/100).toFixed(2)` is hard-coded to a "." decimal separator regardless
         of the locale the caller passed.
Fix:     Pass locale explicitly: `localeCompare(b.category, locale)` and Intl.NumberFormat(locale,
         {style:'currency'}) — or delete the parameter everywhere. A parameter that is accepted and
         ignored is worse than an absent one: it silences the reviewer who looks for it.
```

```
[MAJOR] I7 (result totality), buildReport
Property: buildReport returns null iff there is no report, and a string iff there is one.
Trace:
  Initial: source returns [{amountCents: 0, ...}, {amountCents: 0, ...}].
  1. loaded.getCount() === 2 ≠ 0 → the null guard does not fire. It tests the *loaded* count, not the
     *surviving* count.
  2. includeZero=false → T2 → rows = [].
  3. T5 → lines = [].
  4a. includeHeader=true, compact=false → T6 → lines = ["date | category | amount"].
      T7 → returns a header-only report describing zero rows.
  4b. includeHeader=false → T7 → returns "".
  Violated: I7. One domain state ("this account has no reportable activity") maps to three distinct
            return values: null, "", and a header string. Conversely null and "" are both falsy, so
            they are indistinguishable to the idiomatic caller.
Impact:  A caller doing `if (report === null) return;` emails a header with no rows, or writes a
         zero-byte file. A caller doing `if (!report) return;` cannot tell "account not found" from
         "account had no activity" — different business meanings, one branch.
Fix:     Return a discriminated result — `{kind:'empty'} | {kind:'report', body:string}` — so the
         caller cannot conflate them, and move the emptiness test after filtering. Test: three cases —
         no rows loaded, all rows filtered out, one row surviving — asserting three distinct kinds.
```

```
[MAJOR] I6 (CSV structure), exportCsv
Property: every emitted record has exactly 3 comma-separated fields and round-trips.
Trace:
  Initial: row = { accountId: 'ACME, Inc', amountCents: 150000, postedAt: <any> }.
  1. exportCsv joins with "," and no quoting → "2026-07-26,ACME, Inc,150000".
  2. Any importer reads 4 fields; the amount column now contains " Inc".
  Violated: I6. With an accountId containing "\n", one record becomes two and the row count changes.
Impact:  Silent corruption of downstream ingestion — the file parses, it is just wrong, and the error
         surfaces in whatever system consumes it, far from here. Additionally: an accountId or
         category beginning with "=", "+", "-", or "@" is executed as a formula when the CSV is opened
         in a spreadsheet (CSV injection), which is a code-execution path from database content.
Fix:     Use a CSV encoder, or quote every field and double embedded quotes; prefix a "'" to fields
         starting with a formula character. Note also that exportCsv emits (date, accountId, amount)
         while ReportFormatter emits (date, category, amount) — two renderers of "the report" that
         disagree on the columns, with no shared definition. Test: round-trip property test over
         accountIds containing "," "\"" "\n".
```

```
[MAJOR] I8 (ordering semantics) + unrepresentable-state failure, buildReport flag block
Property: each flag has one meaning, and every accepted flag combination has an effect.
Trace (silent no-op):
  Initial: caller requests grouping and descending order in compact mode:
           groupByCategory=true, sortDescending=true, compact=true.
  1. `groupByCategory && !compact` → false. T3 not enabled.
  2. `else if (sortDescending && !groupByCategory)` → false. T4 not enabled.
  3. No ordering is applied at all. Source order is emitted.
  Violated: I8, silently. The caller asked for two orderings and received neither; the return value is
            a well-formed report and no error is raised.
Trace (meaning shift):
  1. sortDescending=true, groupByCategory=false → descending by *amount*.
  2. sortDescending=true, groupByCategory=true, compact=false → regroup sorts ascending by *category*
     then reverses the whole array — so it means reverse-lexicographic *category*, and additionally
     reverses row order *within* each category, which is not what "group by category" implies.
  Violated: one parameter name, two incompatible state machines, selected by an unrelated flag.
Impact:  5 booleans = 32 configurations over one path; `compact` silently suppresses both grouping and
         the header, coupling three concepts. Nothing rejects a contradictory request. In a file
         edited weekly to add variants, each new flag doubles this space and no test suite will
         cover it.
Fix:     Replace the boolean pile with an explicit variant type — `{ ordering: 'none' | 'amountDesc' |
         {byCategory: 'asc'|'desc'}, header: boolean, density: 'full'|'compact' }` — so contradictory
         requests are unrepresentable rather than silently ignored, and reverse only the category key
         in regroup rather than the whole array (sort with an inverted comparator, which also
         preserves intra-group order). Test: assert every constructible request produces output that
         differs from at least one other request.
```

```
[MAJOR] I9 (boundedness), ReportLoader.load → ReportWriter.doWrite
Property: peak memory and output size have an enforced ceiling.
Trace:
  Initial: an account with 20M rows. No LIMIT, offset, cursor, or timeout is passed to source.query,
           and none exists in the DataSource interface.
  1. T1 materializes 20M Row objects.
  2. T2 allocates a second array; T3 allocates a third; T5 allocates 20M strings.
  3. T7: join produces a single string > 2^29 chars → RangeError: Invalid string length, thrown from
     doWrite after all the work is done and after the memory peak.
  Violated: I9. There is no ceiling anywhere and no back-pressure.
Impact:  OOM or a late RangeError that no caller expects from a function typed `string | null`. A
         single large account can take down the process for every tenant on it.
Fix:     Put a row limit (and a timeout) in the DataSource contract and enforce it in load; stream the
         output rather than joining, so size is bounded by the sink. Test: a stub source returning
         limit+1 rows must fail fast with a typed error at load, not at join.
```

```
[MINOR] I11 (comparator totality) + I3 (conservation), buildReport sort comparator, ReportFormatter
Property: amountCents is a finite integer, so `b.amountCents - a.amountCents` is a total order and
          (cents/100).toFixed(2) is exact.
Trace:
  Initial: source maps a SQL NULL to NaN (or a divided/prorated amount to 1050.5).
  1. The filter `r.amountCents !== 0` passes NaN (NaN !== 0 is true).
  2. The comparator returns NaN for every pair involving it — not "equal", but *inconsistent*. V8's
     sort then produces an arbitrary permutation of the whole array, not merely an unstable placement
     of the bad element.
  3. Formatting yields "NaN" in a financial report.
  Violated: I11; and for non-integer cents, I3 — displayed values are individually rounded, so the sum
            of printed amounts no longer equals the printed sum computed elsewhere.
Impact:  Garbage rows and a globally scrambled order from one bad value. No validation, no assertion.
Fix:     Validate at the boundary in load — `Number.isSafeInteger(r.amountCents)` — and throw. That is
         the only place a type invariant on external data can be cheaply enforced. Test: a stub
         source returning NaN must throw at load.
```

```
[MINOR] I2 enabling weakness, RowHolder.getRows / setRows
Property: an encapsulating holder does not hand out a mutable handle to its own state.
Trace:  getRows returns `this.rows` by reference; setRows stores the caller's array by reference.
        Therefore holder.getRows().push(x) mutates the holder, and after setRows(a), a.length = 0
        empties it. This is not itself the bug — it is the mechanism that made the CRITICAL aliasing
        finding above possible, and it will make the next one possible too.
Impact:  RowHolder's name and its private field claim encapsulation; it provides none. getCount() is
         the only method that cannot be used to corrupt it.
Fix:     `getRows(): readonly Row[]`, drop setRows in favour of constructor injection. This makes the
         CRITICAL finding a compile error rather than a review finding — the strongest available
         mechanism (structural) instead of the weakest (nobody noticed).
```

```
[NOTE] T14 — atomicity is load-bearing and undocumented, buildReport
Property: buildReport observes no interleaving, so its check-then-act sequences (getCount() then
          filter; getRows() then setRows) are safe.
Reason it currently holds: buildReport contains no await and DataSource.query is synchronous, so the
          entire function is atomic with respect to all other JS on the isolate.
Why it belongs in writing: the moment someone makes query async — the single most likely edit to a
          data-access interface, in a file edited weekly — every read-modify-write in this function
          becomes interleavable against every other in-flight report, and the aliased source array of
          the CRITICAL finding becomes shared across concurrent calls. The safety of this code depends
          entirely on a property of the *language runtime* that no comment, type, or test records.
Fix:     A comment at the DataSource interface stating that query must be synchronous and must return
          a freshly allocated array, plus the immutability fixes above so that neither assumption is
          load-bearing.
```

---

```
Properties verified:
  P1  lines.unshift(header) never corrupts a shared array — holds because Array.prototype.map always
      allocates a fresh array, and format's result is stored in exactly one local. Genuinely safe, but
      only by that allocation; if format is ever optimized to reuse a buffer (a plausible "compact"
      optimization), unshift begins mutating shared state. Reason unwritten — it belongs in a comment
      on format's return type.
  P2  regroup does not mutate its input — holds because `[...rows]` copies before both sort and
      reverse. This is the correct pattern, and its existence three lines above the incorrect T4
      in-place sort is what makes that defect a genuine oversight rather than a design choice.
  P3  I3 (multiset conservation through reordering) holds: sort and reverse are permutations, and
      filter→map is 1:1 on survivors, so |lines| = |survivors| (+1 for the header). Nothing can
      duplicate or drop a row. This is the one invariant with a real structural argument.
  P4  No cross-call in-memory state inside this module: every collaborator is either stateless
      (ReportFilter, ReportFormatter, ReportWriter, pad, regroup) or freshly constructed per call
      (new ReportLoader, new RowHolder). Two concurrent buildReport calls therefore cannot interfere
      through module state. The only shared mutable state reachable from here is owned by DataSource —
      which is precisely where the CRITICAL aliasing defect lands. The absence of shared state
      everywhere else is what makes that one site so easy to miss.
  P5  L1 (termination) holds within the module: no loops beyond bounded array iteration, no retries,
      no locks, no waits — so deadlock, livelock, and starvation are all unreachable here. The sole
      unbounded step is source.query, which has no timeout and is outside this module's control but
      inside its obligation.

Unverified:
  U1  Whether source.query returns a freshly allocated array. This single fact decides whether the
      CRITICAL aliasing finding is a live data-corruption bug or a latent one. Evidence that would
      settle it: the DataSource implementations. Note that the fix is the same either way, because
      the interface does not promise freshness and cannot be relied upon not to change.
  U2  Whether tenant scoping is enforced inside DataSource. Evidence: the query implementation and its
      cache key. Until then, I1 is enforced by assumption, which is always a finding.
  U3  Whether archiveName's result is used as a filesystem path (Trace A severity depends on it) and
      whether writes are O_EXCL (Trace B).
  U4  Whether any caller distinguishes null from "". Evidence: callers of buildReport.
  U5  Whether amountCents can be NaN or non-integer. Evidence: the column type and the row mapper.
  U6  Row volume per account, which decides how reachable I9's ceiling is.

Highest-leverage next steps:
1. Make RowHolder immutable — constructor-injected rows, getRows(): readonly Row[], delete setRows.
   This converts the CRITICAL aliasing defect into a compile error and prevents the whole class of
   defect in a file that is edited weekly. Highest leverage by a wide margin: one structural change
   retires an entire category.
2. Enforce the boundary in ReportLoader.load: assert tenant/account ownership of every returned row,
   assert Number.isSafeInteger(amountCents), and copy the array. One function, three invariants, at
   the only place untrusted external state enters the module.
3. Extract one formatDay(instant, timeZone) taking an explicit zone, delete the three duplicated
   local-time expressions, and thread a real timezone instead of a locale nobody reads.
4. Replace the five booleans with an explicit variant type so contradictory requests are
   unrepresentable rather than silently ignored — this is the change that keeps the weekly edits from
   compounding.
5. Add a deterministic golden test run under two timezones and two default locales; it would have
   caught findings 4 and 5 mechanically and will catch their regressions.
```
