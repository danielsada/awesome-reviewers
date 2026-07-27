# logging-and-observability-review.md

Fixture: `reportBuilder.ts`  
Elapsed: 144s

---

```
Component:        reportBuilder.ts — loads, filters, groups, formats and exports
                  per-account financial transaction rows into a pipe-delimited report,
                  a CSV export, and an archive filename.
Failure modes:    DataSource.query throws, hangs, or returns another tenant's rows;
                  empty result; every-row-filtered result; result set too large to
                  hold or join; invalid/absent postedAt; flag combinations that
                  silently do nothing; in-place mutation of the loaded set;
                  delimiter/newline/formula injection via category and accountId.
Consumers:        None. There is not one log statement, metric, or emitted event in
                  this file. The only consumers today are the caller (who gets a
                  string or null) and whoever opens the CSV.
Sensitive data in scope: accountId, tenantId, amountCents, postedAt, category
                  (spending categories are inferential health/legal/personal data),
                  and any derived report body or archive filename. All of it is
                  regulated financial data; none of it may be written to a log
                  verbatim.
```

---

```
[CRITICAL] Content — ReportFormatter.format / ReportWriter.doWrite
Issue:    r.category is concatenated raw into a record whose fields are separated by
          " | " and whose records are separated by "\n". Nothing strips or escapes
          delimiters or control characters. A category value containing a newline or
          a pipe forges arbitrary rows in the output. This is CWE-117 in the exact
          shape the rule describes: attacker-influenced input written unneutralized
          into a delimited record that something downstream parses.
Scenario: A user names a custom category
          "food\n2026-03-01 | refund | -50000.00". The generated report shows a
          refund line that no transaction backs. Reconciliation disagrees with the
          ledger; an analyst investigating trusts the report, because the report is
          the record. Nothing in the pipeline can distinguish the forged row from a
          real one, and there is no per-row identifier to trace it back.
Fix:      Emit structured records instead of a concatenated string — one object per
          row with named fields {postedAt, category, amountCents} serialized as
          JSON/NDJSON. If the pipe format must stay, sanitize at the boundary: strip
          \r, \n, and control chars from category, escape the delimiter, and cap
          field length. Do it in one shared helper, not per call site.
```

```
[CRITICAL] Content — exportCsv
Issue:    Fields are joined with "," with no quoting, no escaping, and no defence
          against leading =, +, -, @. accountId is interpolated raw. A value with a
          comma or newline shifts every subsequent column; a value beginning with "="
          is executed by the spreadsheet that opens it.
Scenario: An export is opened by finance during a dispute. A crafted accountId
          silently misaligns columns, so amounts are attributed to the wrong
          accounts, or a formula payload exfiltrates the sheet. There is no record of
          the export having happened, so no one can even establish which file was
          affected or when.
Fix:      Use a CSV writer that quotes and doubles embedded quotes; prefix any field
          starting with = + - @ with a single quote or reject it. Add a header row so
          column identity is explicit rather than positional.
```

```
[CRITICAL] Detectability — buildReport, exportCsv, archiveName
Issue:    Bulk export of regulated financial data produces no audit record at all.
          No actor, no tenant, no account, no row count, no timestamp, no outcome.
          Data export is a security-relevant event that must be recorded whether it
          succeeds or fails; here neither is.
Scenario: Six months later, a regulator or an insider-threat investigation asks who
          pulled account 4471's full history and when. The answer is unobtainable:
          the code that did it left nothing behind. The same gap means a script
          enumerating every accountId in the tenant runs indefinitely and is never
          noticed, because the volume of exports is not a number anyone has.
Fix:      Emit one audit event per export attempt from buildReport and exportCsv:
          event "report.export", with actor id, tenantId, accountId (or a hashed
          reference), requestId, row count, byte size, variant flags, outcome, and
          duration. Send it to the audit trail, not the diagnostic stream. Never
          include row contents. Emit on failure too.
```

```
[MAJOR] Correlation — ReportLoader.load, ReportFilter.apply, ReportFormatter.format
Issue:    tenantId, requestId and locale are threaded through all three signatures
          and used by none of them. The correlation identifier has been plumbed to
          the exact places it is needed and then discarded. ReportFilter.apply and
          ReportFormatter.format do not reference their tenantId/requestId/locale
          arguments at all.
Scenario: A tenant reports a wrong report. There is no signal to search for, and if
          logging is added later at the caller only, it cannot be joined to anything
          this module did. Meanwhile the unused parameters give the false impression
          the module is correlation-aware, so the gap survives code review.
Fix:      Either use them — attach {requestId, tenantId, traceId, spanId} to every
          event this module emits — or delete them and carry context implicitly from
          the entry point (AsyncLocalStorage or equivalent). Adopt W3C traceparent so
          correlation survives the DataSource call boundary. Do not keep dead
          parameters that look like observability.
```

```
[MAJOR] Detectability — buildReport, early return on getCount() === 0
Issue:    Returning null is the only signal for "no rows", and it is emitted
          silently. It is indistinguishable from every other reason a caller might
          get nothing. There is no try/catch and no event around source.query, so a
          DataSource throw, a timeout, or a silently truncated result set all leave
          this module without comment.
Scenario: The DataSource starts returning an empty array for a whole tenant after a
          schema migration. Every report comes back null. The UI renders "no
          transactions". No error rate moves, no log line appears, no alert fires.
          The first detection is a customer complaint weeks later, and by then there
          is no record of when it started.
Fix:      Distinguish the outcomes in the return type (a result object with an
          explicit reason) and emit an event for each: "report.empty" at info with
          accountId reference and query duration, "report.query_failed" at error with
          the exception type, message, requestId and tenantId. Track empty-result
          rate as a metric and alert on the user-visible symptom (share of reports
          returning nothing), not on the query internals.
```

```
[MAJOR] Detectability — buildReport, flag-combination branches
Issue:    Ten parameters, five of them booleans, resolved by
          `if (groupByCategory && !compact) ... else if (sortDescending &&
          !groupByCategory)`. Several requested combinations are silently ignored:
          groupByCategory with compact does not group; sortDescending with
          groupByCategory and compact neither groups nor sorts; includeHeader with
          compact drops the header. The caller is told nothing. This file is edited
          weekly to add variants, so the matrix grows while the silence stays.
Scenario: A new report variant ships requesting grouped + compact. It renders
          ungrouped. Nobody notices for a release cycle because the output is
          plausible. When it is noticed, the record cannot say which flags were
          actually honoured for any past report, so the blast radius is unknowable.
Fix:      Emit the resolved variant as a structured field on the export event:
          {includeZero, groupByCategory, sortDescending, includeHeader, compact,
          appliedTransform: "grouped"|"sorted"|"none"}. Log a warn-level
          "report.flag_ignored" event naming the flag and the flag that suppressed
          it whenever a requested option is dropped. Better: replace the boolean
          soup with a single named variant enum so the ignored combinations become
          unrepresentable.
```

```
[MAJOR] Detectability — ReportFilter.apply
Issue:    Rows with amountCents === 0 are removed and the count of removed rows is
          never recorded or compared against the input count. This is the
          reconciliation check the review asks for, and it is absent: the component
          believes nothing went wrong while silently changing the result.
Scenario: A currency or unit bug causes a class of real transactions to round to 0
          cents. They vanish from every report. Totals no longer match the ledger.
          Because in == out is never asserted or emitted, the discrepancy is
          invisible until an external reconciliation catches it, and there is no
          historical record of how many rows were dropped on any prior run.
Fix:      Record {rowsIn, rowsOut, rowsDropped, dropReason: "zero_amount"} on the
          export event. Emit a warn "report.high_drop_rate" when rowsDropped/rowsIn
          exceeds a threshold. Track dropped-row ratio as a metric and trend it.
```

```
[MAJOR] Structure — ReportFormatter.format, exportCsv, archiveName (the `stamp` logic)
Issue:    Timestamps are built from getFullYear/getMonth/getDate, which read the
          host's local timezone, and are truncated to date only. No zone, no offset,
          no time component. The identical row renders as a different date on a
          host in UTC+13 than on one in UTC-8, and ordering within a day is
          unrecoverable. The same three-line construction is duplicated in three
          places, so it will drift.
Scenario: Reports are regenerated after a failover to a different region and no
          longer match the originals. A month-boundary transaction moves between
          reporting periods. An investigator comparing an archive to a live report
          cannot tell whether the difference is a data change or a timezone artifact,
          because neither record states the zone it was rendered in.
Fix:      Emit ISO-8601 with explicit offset (toISOString) or an explicit,
          recorded tenant timezone; keep full time resolution in structured output
          and truncate only for human display. Extract one shared formatter. Record
          the timezone used as a field on the export event.
```

```
[MAJOR] Critical-path cost — ReportLoader.load, buildReport, ReportWriter.doWrite
Issue:    The entire result set is materialised into an array, copied by regroup's
          spread, mapped into a second array of strings, and joined into a single
          unbounded string in memory. There is no row limit, no byte cap, no
          pagination, no streaming, and no duration or size measurement anywhere.
Scenario: A large account produces a result set that exhausts the heap during
          join(). The process dies mid-request. There is no event before the death
          and no size or row-count field on any prior successful run, so the
          responder sees an OOM with no indication of which account, tenant, or
          request caused it, and cannot identify the threshold.
Fix:      Impose an explicit maximum row count and maximum output bytes; on breach,
          return a typed error and emit "report.truncated" / "report.too_large" at
          warn with rowCount, byteCount and the account reference. Stream to the
          writer rather than accumulating. Record duration and output size as
          metrics on every run so the ceiling is known before it is hit.
```

```
[MAJOR] Correlation — exportCsv(rows), archiveName(accountId, when)
Issue:    Both are exported entry points that take no requestId, tenantId or trace
          context. Correlation stops dead at the export boundary — the one boundary
          where an audit record matters most.
Scenario: An archive file appears in object storage. Nothing ties it to the request,
          job, or user that produced it. During an incident, "where did this file
          come from" is unanswerable.
Fix:      Accept and propagate the correlation context (or read it from ambient
          context) and stamp requestId/traceId into the export audit event and into
          the archive's metadata.
```

```
[MAJOR] Integrity — archiveName
Issue:    accountId is concatenated raw into a filename. No validation against path
          separators, "..", control characters, or length. The resulting name is the
          identity of an archived record, and it is forgeable and collidable. There
          is also no retention period expressed anywhere for archives that contain
          per-account financial history.
Scenario: An accountId of "../../prod/archive-4471" causes one account's archive to
          overwrite another's, destroying the earlier evidence. No event records
          either the write or the overwrite. Separately, archives accumulate
          indefinitely because nothing states how long they should live.
Fix:      Validate accountId against a strict charset (or use an opaque surrogate id)
          before it reaches a filename; reject otherwise and log the rejection at
          warn with the sanitized value. Write archives to append-only/write-once
          storage. Define and enforce a retention period for archive files, derived
          from the financial-records obligation, not from disk capacity.
```

```
[MINOR] Detectability — RowHolder.getRows / buildReport transformation block
Issue:    getRows returns the live internal array, and buildReport calls
          rows.getRows().sort(...) which sorts that array in place. When includeZero
          is true, `rows` is the same holder as `loaded`, so the loaded set is
          mutated. State changes silently and no record says which transformation was
          applied to which set.
Scenario: A future caller reuses the holder (this file changes weekly) and gets a
          set already reordered by a previous stage. The output is subtly wrong and
          nothing in the record distinguishes "sorted then grouped" from "grouped
          then sorted".
Fix:      Return a copy from getRows and build new arrays rather than mutating; emit
          appliedTransform as a field so the ordering actually used is recoverable
          from the record.
```

```
[MINOR] Content — the `stamp` construction, all three sites
Issue:    An invalid or missing postedAt yields "NaN-NaN-NaN" with no validation and
          no signal. It is written into the report and the CSV as though it were
          data.
Scenario: A parsing change upstream produces Invalid Dates. Reports ship with
          NaN dates. No error path is taken, so nothing is logged and no alert fires.
Fix:      Validate with Number.isNaN(d.getTime()); on failure emit a warn
          "report.invalid_timestamp" with the row's identifier (not its contents) and
          either skip the row with a counted drop reason or fail the report.
```

```
[MINOR] Content — Row, RowHolder, and any future logging in this module
Issue:    There is no redaction mechanism, no toJSON/toString override on Row or
          RowHolder, and no logger wrapper. The first person to debug this file —
          which happens roughly weekly — will reach for logging the row array or the
          holder, and every accountId, amount and category goes to the log store.
          Redaction that depends on remembering will be forgotten.
Fix:      Make it structural before logging is added: give Row a redacting
          serializer that emits {rowId, category: hashed-or-omitted,
          amountBucket} and never the raw amount or accountId; route all output in
          this module through a logger configured with a field-level redaction
          policy. Log a reference to the account, not the account.
```

```
[MINOR] Context — module-wide
Issue:    Nothing attaches service name, version, instance, region or environment to
          any output. The report body itself carries no provenance either — no
          generated-at timestamp, no generator version.
Scenario: Two archives of the same account differ. Nobody can say which build
          produced which, so nobody can say whether a formatting change or a data
          change explains it.
Fix:      Attach service/version/instance/environment automatically to every emitted
          event, and include generatedAt (UTC) and generator version in the report
          header and CSV metadata.
```

```
[NOTE] Sustained usefulness — module-wide
Issue:    No logging convention, no level definitions, no logger abstraction, and no
          test exercising any failure path. There is nothing to decay yet, which is
          the opportunity: the conventions can be set before the weekly edits
          accumulate ten more variants.
Fix:      Write down the level convention, add the logger as a constructor
          dependency so it can be asserted in tests, and add tests that assert the
          audit event is emitted on export and that the query-failure event is
          emitted when DataSource.query throws. Exercise the detection deliberately.
```

```
[NOTE] Structure — centsToMajorUnits, ReportFormatter.format
Issue:    Money is divided by 100 into a float and rendered with toFixed(2). No
          invariant check that the value round-trips, and no record if it does not.
Fix:      Keep cents as integers through the pipeline and format at the edge; if the
          float path stays, assert the round-trip and emit at warn on mismatch.
```

---

```
Would go unnoticed:
  - DataSource.query throwing, timing out, or returning an empty set for an entire
    tenant. No event, no metric, no alert — detected only by customer complaint.
  - Every report silently losing rows to the zero-amount filter after an upstream
    unit bug.
  - Requested report variants being silently ignored by the flag matrix.
  - An enumeration of every accountId in a tenant, exported one CSV at a time.
  - Forged rows injected through a category name containing newlines or pipes.
  - An archive overwriting another account's archive via a crafted accountId.
  - An OOM on a large result set, with no prior size signal to explain it.
  - Invalid dates rendering as NaN-NaN-NaN in delivered reports.

Cannot reconstruct:
  - Who exported which account's data, when, from what request, and how much of it.
  - Whether a given past report was grouped, sorted, headed, or compact.
  - How many rows were loaded versus delivered, and why the difference.
  - Which timezone and which build produced a given report or archive.
  - Whether a discrepancy between two archives is a data change or a formatting one.
  - Which request or tenant any given failure belonged to — requestId and tenantId
    are passed everywhere and recorded nowhere.

Must not be kept:
  - Nothing is written today, so nothing leaks today. The standing liability is that
    Row and RowHolder are the obvious things to log and carry accountId, amountCents
    and category. Fix the redaction structurally before the first log statement, not
    after.
  - Archive filenames embed a raw accountId and therefore leak account identifiers
    into directory listings, backup manifests, and storage access logs — with no
    stated retention.

Highest-leverage next steps:
1. Neutralize input before it enters a delimited record: strip/escape newlines,
   pipes and control characters from category, and quote and formula-guard every
   CSV field. Validate accountId before it reaches a filename.
2. Add one structured audit event per export attempt (success and failure) from
   buildReport and exportCsv, carrying requestId, tenantId, an account reference,
   row counts in/out/dropped, resolved variant flags, byte size, duration and
   outcome — and route it to an append-only audit trail, never with row contents.
3. Stop discarding the correlation context: use the already-threaded requestId and
   tenantId (or adopt W3C trace context and delete the dead parameters), and extend
   it to exportCsv and archiveName.
4. Make failure distinguishable from emptiness: replace `string | null` with a typed
   result, wrap source.query, and emit distinct events for query failure, empty
   result and truncation. Alert on the user-visible symptom — share of report
   requests returning nothing or failing.
5. Bound the work: explicit maximum row count and output byte size, with a warn
   event when either is hit, plus duration and size metrics on every run.
6. Fix timestamps once, in one shared helper: UTC or an explicitly recorded
   timezone, full resolution, validated against Invalid Date.
7. Add a redacting serializer to Row and a logger dependency that can be asserted in
   tests, then write the tests for the failure paths — the paths where the new log
   statements will live and which nothing exercises today.
```
