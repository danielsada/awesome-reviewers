# operational-resilience-review.md

Fixture: `reportBuilder.ts`  
Elapsed: 146s

---

```
Component:      reportBuilder.ts — synchronous report generation pipeline (load → filter →
                group/sort → format → join) plus CSV export and archive naming.
Dependencies:   DataSource.query (critical, and the only one; almost certainly a DB or remote
                service behind a synchronous-looking interface). Implicitly: process heap,
                the JS event loop / request thread, host timezone, ICU collation.
Blast radius:   Every caller of buildReport for every tenant. Because the pipeline is
                synchronous and fully materialized, one large or slow report degrades the
                entire process, not just the requesting user. On Node this is all concurrent
                requests on that instance; multi-tenant, with no per-tenant partitioning.
Target:         None stated in code or types. No deadline, no size limit, no availability or
                latency objective is expressed anywhere, so nothing here can be judged
                against a budget — which is itself the first finding's root cause.
```

---

```
[CRITICAL] Integration points / Timeouts, reportBuilder.ts:ReportLoader.load and
           DataSource.query
Fault:        The data source becomes slow rather than failing — a missing index, a lock wait,
          a network path that hangs, a replica falling behind. It does not return an error;
          it returns after 40 seconds, or not at all.
Propagation:  `query` is declared to return `Row[]` synchronously. There is no timeout
          parameter, no cancellation token, no deadline, and no AbortSignal anywhere in the
          signature chain, so no caller can bound this wait. If the implementation is
          genuinely synchronous I/O, the wait blocks the entire event loop or request thread:
          every unrelated request on the instance stops, health checks stop being answered,
          and the load balancer will conclude the instance is dead. If it is sync-over-async,
          the wait still holds a connection, a request slot, and the full downstream result
          buffer. Either way the caller above has no way to give up, so its own timeout (if
          any) fires while this work continues unobserved, consuming the dependency it is
          already struggling with.
Outcome:      Users see the whole service stall, not just reports. Duration equals the
          dependency's slowness plus whatever the platform's forced-restart timer is.
          Recovery is not automatic — the instance is typically killed and restarted, and
          because every instance calls the same source, they fail together and restart
          together.
Fix:          Make the boundary honest and bounded. Change the interface to
          `query(params, opts: { signal: AbortSignal; deadline: number }): Promise<...>`;
          derive the timeout from measured p99 of the query (state the number — e.g. 2000 ms
          for the interactive path, a separate longer budget for batch export), never from a
          driver default. Propagate a shrinking deadline inward from the HTTP handler.
          Check the deadline before the format/join stage so work nobody is waiting for is
          abandoned rather than completed. Exercise it with a fault-injecting DataSource that
          sleeps past the deadline, in CI, on every build.
```

```
[CRITICAL] Overload and bounded queues, reportBuilder.ts:ReportLoader.load,
           ReportFormatter.format, ReportWriter.doWrite, exportCsv
Fault:        An account, or a tenant, accumulates far more rows than the code's authors
          imagined — a backfill, an import, a busy month, or simply the passage of time,
          since transaction tables only grow.
Propagation:  Nothing in this file bounds the result size. `load` materializes every row.
          `filter` allocates a second full array. `regroup` allocates a third via `[...rows]`.
          `format` allocates a fourth as strings, each larger than the row it came from.
          `join("\n")` then allocates a fifth: one contiguous string holding the entire
          report. Peak resident memory is several multiples of the result set, all live
          simultaneously, all attributed to a single request. Concurrent requests multiply
          this. Two distinct cliffs follow: heap exhaustion, which kills the process and every
          in-flight request with it; and the runtime's maximum string length, at which
          `join` throws a RangeError after all the memory has already been spent. The
          `sort` and `localeCompare` passes are meanwhile O(n log n) CPU on the same thread,
          so even short of the cliff the instance stops serving anything else.
Outcome:      Sporadic, unattributable OOM crashes taking down unrelated traffic, or a hard
          failure on exactly the largest and most important accounts. It does not self-heal:
          the offending account fails identically on every retry, and each attempt costs the
          process. Any client or user retry turns a single bad request into a crash loop.
Fix:          Bound the work at the source and stream the output. Push filtering, grouping and
          sorting into the query (`WHERE amount_cents <> 0`, `ORDER BY`), which removes the
          need to hold rows at all. Add a hard row cap with an explicit, non-silent outcome —
          a `TooLargeError` or an explicitly-marked truncated report, never a quietly short
          one. For legitimate large exports, return an async iterable of lines and write to
          the response or object store incrementally, so peak memory is O(1) in row count.
          Add a per-request concurrency limit for report generation, rejecting at admission
          where rejection is cheap, so N simultaneous large reports cannot co-exist. Test at a
          realistic maximum row count, not a fixture of ten.
```

```
[CRITICAL] Isolation and blast radius, reportBuilder.ts:buildReport (tenantId parameter)
Fault:        One tenant runs reports aggressively, or has one enormous account.
Propagation:  `tenantId` is threaded through `load`, `apply`, and `format` and used by none of
          them — the parameter exists but carries no behavior. There is consequently no
          per-tenant concurrency limit, no per-tenant row budget, no separate resource pool,
          and no partitioning of any kind. Report generation shares the same thread, the same
          heap, and the same connection pool as whatever else the process does, so this
          non-interactive, unbounded, CPU-and-memory-heavy workload sits directly on the
          critical path. One tenant's cost is charged to everyone.
Outcome:      Cross-tenant degradation: a single heavy participant makes the product slow or
          unavailable for unrelated customers, with no signal pointing at the cause.
          Self-heals only when the heavy tenant stops.
Fix:          Either use `tenantId` or delete it — an unused correlation parameter is worse
          than none, because it implies isolation that does not exist. Enforce a per-tenant
          concurrency semaphore and a per-tenant row/byte budget at entry. Move report
          generation off the interactive path entirely: a separate worker pool or process
          with its own connection pool and its own memory ceiling, so exhausting it degrades
          reports only. Confirm the failure domain is real by loading one tenant to its limit
          and observing that another tenant's latency is unchanged.
```

```
[MAJOR] Isolation / degradation (shared mutable state), reportBuilder.ts:RowHolder.getRows,
        buildReport sort branch
Fault:        A report is generated with `includeZero = true`.
Propagation:  `getRows()` returns the internal array by reference, not a copy. With
          `includeZero = true` the filter step is skipped, so `rows` and `loaded` are the same
          holder over the same array — the array handed back by `DataSource.query`.
          `rows.setRows(rows.getRows().sort(...))` then sorts *in place*, mutating that array.
          If the DataSource implementation caches, pools, or otherwise retains what it
          returned — a very ordinary thing for a data layer to do, and nothing in the
          interface forbids it — this reorders a structure other requests are reading. The
          same aliasing lets any caller of `getRows()` mutate a holder's contents from
          outside. Note the asymmetry: `regroup` copies (`[...rows]`), the sibling branch does
          not, so the hazard depends on a flag combination.
Outcome:      Non-deterministic wrong ordering, or torn reads, in requests unrelated to the
          one that caused it. Silently wrong output, not an error — the worst class of
          result for a financial report. Does not self-heal and is close to undebuggable from
          the symptom.
Fix:          Make `RowHolder` immutable at the boundary: return a defensive copy or a
          `readonly Row[]`, and replace `setRows` with construction. Use `toSorted`, or copy
          before `sort`, on every branch. Better, stop passing mutable holders between stages
          and have each stage return a new value. Add a test that asserts the array returned
          by a stub DataSource is unchanged after `buildReport` runs.
```

```
[MAJOR] Degradation and fallbacks, reportBuilder.ts:buildReport return type `string | null`
Fault:        The data source returns an empty array — because there genuinely are no rows,
          or because a replica is empty after a failover, a partition returned nothing, a
          filter was misapplied upstream, or a permission check quietly returned no rows.
Propagation:  All of these collapse into the same `null`. The caller cannot distinguish "this
          account has no transactions this month" from "we could not see this account's
          transactions". Meanwhile there is no `try`/`catch` anywhere: a thrown error from the
          source propagates raw and unclassified, so callers cannot tell a retryable transient
          from a deterministic rejection either, and will either retry everything (pure
          amplification against a struggling dependency) or retry nothing.
Outcome:      A plausible, wrong, empty report is presented to a user as fact. For financial
          data this is materially worse than an error: it looks like a real answer and gets
          acted on. No alarm fires, because from the system's point of view nothing failed.
Fix:          Return a discriminated result — `{ status: 'ok', body } | { status: 'empty' } |
          { status: 'unavailable', retryable: boolean }` — and never conflate them. Classify
          errors at this boundary into retryable and terminal. If a degraded/stale path is
          ever added, bound the staleness, label it in the output, and emit a metric so a
          degraded system is not mistaken for a healthy one. Never fail open to "empty".
```

```
[MAJOR] Change and deployment, reportBuilder.ts:buildReport signature and branch logic
Fault:        The next weekly report variant is added. (Stated: this file changes roughly
          weekly.)
Propagation:  The function takes five positional booleans — `includeZero`, `groupByCategory`,
          `sortDescending`, `includeHeader`, `compact` — which is 32 configurations, plus four
          positional strings of which three are adjacent and unused, making transposed
          arguments type-invisible. The branches interact rather than compose:
          `groupByCategory && !compact` versus `sortDescending && !groupByCategory` means
          `sortDescending` is silently ignored whenever grouping is on, and both are ignored
          when `compact` is set with grouping. `includeHeader` is silently ignored under
          `compact`. Separately, `regroup(rows, descending)` sorts by category and then
          `reverse()`s — that is reverse-category order, not descending amount, so the same
          flag name means two different things on two paths. Most of these 32 combinations
          have never been executed. Most incidents start with a change, and this is a change
          surface with no seams.
Outcome:      Wrong reports for specific flag combinations, discovered by customers rather
          than tests, recurring on roughly the cadence of the edits. Rollback is possible for
          code but not for reports already emailed, exported, or filed.
Fix:          Replace the boolean list with a single validated `ReportOptions` object, and
          reject contradictory combinations explicitly instead of silently dropping one.
          Make ordering an enum (`byCategoryAsc | byCategoryDesc | byAmountDesc`) so the
          `descending` ambiguity cannot be expressed. Add a table-driven test enumerating
          every valid option combination against a golden output — the combination count is
          small enough to cover exhaustively, and that coverage is what makes weekly edits
          safe. Roll new variants out behind a flag with a defined off-behavior and a
          removal date.
```

```
[MAJOR] Circuit breaking and failing fast, reportBuilder.ts:buildReport (whole pipeline)
Fault:        The data source is in a sustained outage or brownout.
Propagation:  There is no breaker, no health gate, and no admission check. Every request
          proceeds straight to `query` at full rate, each one occupying a slot for the full
          (unbounded, per finding 1) duration. The caller's retries — and the user's refresh
          button, which is also a retry loop — land as additional load precisely when the
          dependency has least capacity. Nothing here fails fast; the code cannot fail fast,
          because it has no notion of the dependency's state or of its own deadline.
Outcome:      The caller's resources are consumed waiting, the dependency's recovery is
          delayed by the sustained traffic, and the outage lasts longer than the underlying
          fault. Recovery, when it comes, is simultaneous across all instances and all
          clients, which is how the second outage starts.
Fix:          Wrap `query` in a circuit breaker with a half-open state that admits a small,
          fixed probe rate, and ramp traffic back over tens of seconds rather than instantly.
          Check the remaining deadline before `format`/`join` and abandon doomed work before
          paying for it. If retries are added at any layer, add them at exactly one layer,
          with a bounded attempt count, a bounded total elapsed time inside the caller's
          deadline, exponential backoff with full jitter, and only for retryable
          classifications. Exercise the breaker's open and half-open paths in tests, since
          otherwise they will first run during an incident.
```

```
[MINOR] Steady state and unattended operation, reportBuilder.ts:archiveName
Fault:        Two archives are produced for the same account on the same day; or a report is
          generated near midnight; or the process runs in a different timezone than the one
          it was developed in.
Propagation:  The name is derived from `getFullYear/getMonth/getDate` — host-local time — at
          day granularity, with no run identifier. Same account plus same day yields an
          identical key, so a second write silently overwrites the first if the store is
          last-writer-wins. Host-local time also means the same instant produces different
          names on differently-configured instances, and DST transitions produce a duplicated
          or skipped local day. `requestId` is available and unused, which would have solved
          this. Nothing in this file, or apparently anywhere, expresses a retention policy for
          what is written; archives are a directory that only grows.
Outcome:      Lost archives, silently. Later, storage growth that reaches its limit unattended.
Fix:          Build stamps from UTC (or an explicit tenant timezone, chosen deliberately) via
          a single shared helper, and include `requestId` or a content hash in the name so
          writes are idempotent and collision-free. Prefer conditional/if-not-exists writes.
          Encode retention as a lifecycle rule in code or infrastructure, not in a document.
```

```
[MINOR] Integration points (output correctness), reportBuilder.ts:exportCsv
Fault:        A `category` or `accountId` contains a comma, a quote, a newline, or a leading
          `=`/`+`/`-`/`@`. User- or import-derived strings eventually contain all of these.
Propagation:  Fields are joined with `,` and rows with `\n` with no quoting or escaping, so a
          single field shifts every subsequent column on that row. The corruption is
          structural and silent; downstream parsers accept it as valid CSV with different
          data. Leading formula characters additionally execute on open in spreadsheet
          applications. `exportCsv` also takes a raw `Row[]` and joins the whole thing,
          inheriting the same unbounded-memory profile as finding 2.
Outcome:      Silently mis-attributed financial data in a file a human will trust. Permanent —
          it does not self-heal, and the artifact outlives the bug.
Fix:          Use a CSV encoder that quotes and escapes per RFC 4180 and neutralizes
          formula-leading characters; stream rows rather than joining. Round-trip test with
          adversarial category names.
```

```
[MINOR] Evidence / observability, reportBuilder.ts:requestId and locale parameters, and the
        duplicated date-stamp expression in ReportFormatter.format, exportCsv, archiveName
Fault:        An incident occurs and someone needs to know which tenant, which account, and
          which request caused the memory spike; or a locale-specific formatting bug is
          reported.
Propagation:  `requestId` is passed through three layers and never logged, never attached to
          the query, never used for cancellation or idempotency. `locale` is passed through
          the same three layers and never consulted — dates and amounts are formatted with
          hardcoded ISO-ish and `toFixed(2)` logic regardless. The formatting expression is
          copy-pasted in three places, so on a weekly-edit cadence they will drift and produce
          inconsistent stamps between the report, the CSV, and the archive name.
Outcome:      Incidents are slower to attribute; a whole category of correctness bug is
          invisible because the parameter that would express it is inert.
Fix:          Either use `requestId` (structured log field, query comment/tag, idempotency key)
          and `locale` (`Intl.DateTimeFormat`, `Intl.NumberFormat`), or remove them. Extract
          one `formatStamp(date)` helper and call it from all three sites.
```

```
[NOTE] Evidence that any of this works, whole file
Fault:        n/a — this is the absence of a property.
Propagation:  The only injectable seam is `DataSource`, and because it is synchronous it
          cannot express the failure mode that matters most: slowness. There is no way, with
          the current types, to write a test in which the dependency takes thirty seconds, or
          is cancelled midway, or returns a million rows, or returns rows with a null
          `postedAt`. Every claim about this module's behavior under stress is therefore a
          belief. There is also no validation of what comes back — `postedAt` is assumed to be
          a real `Date` and `amountCents` a real number; a trusted dependency having a bad day
          produces `NaN.NaN` in the output rather than an error.
Outcome:      Failure behavior is discovered in production.
Fix:          Make `DataSource` async so a slow stub is expressible, then add tests for: slow
          past deadline, throws, returns malformed rows, returns a very large result,
          cancelled mid-flight. Validate row shape at the boundary and reject rather than
          format garbage. Add one load test at the largest supported row count and record the
          measured limit as a number.
```

---

```
Survives:      Rows that filter down to nothing (handled explicitly, if ambiguously). Ordinary
               small result sets. A data source that fails fast with a thrown error — the
               error propagates rather than corrupting output. There is no retry logic here,
               which, given the absence of idempotency and backoff, is a genuine mercy: this
               module does not currently amplify load by itself.

Does not survive: A slow data source (finding 1) — unbounded wait, on a synchronous interface,
               with no cancellation, blocking shared execution capacity. A large result set
               (finding 2) — multiple full copies plus one contiguous string, ending in OOM or
               RangeError. A heavy tenant (finding 3) — no partitioning, no limits, shared
               everything. An empty-but-wrong response (finding 5) — reported to the user as a
               legitimately empty financial report.

Amplifiers:    Five full materializations of the result set per report, so cost scales as a
               multiple of the data rather than alongside it. Synchronous execution, which
               converts one request's cost into every request's latency. `null`-on-empty and
               unclassified exceptions, which give callers no way to distinguish retryable
               from terminal and therefore invite blanket retries into the failure. No
               breaker, so full traffic continues throughout a dependency outage. In-place
               sorting of an array owned by the data layer, which can propagate one request's
               state into others.

Needs a human: An account that has grown past the memory or string-length cliff — it fails
               identically forever and requires a code or data change. Overwritten archives
               (finding 8) — the lost file is not recoverable. Silently wrong reports from
               untested flag combinations, from `regroup`'s reverse-category-as-"descending",
               from CSV field corruption, or from cross-request array mutation — none of these
               raise an error, so nothing self-heals because nothing knows it is broken.
               A crash-looping instance caused by a single large report.

Highest-leverage next steps:
1. Make the DataSource boundary async, bounded, and cancellable: a Promise-returning
   `query(params, { signal, deadline })`, a timeout derived from measured p99, and a deadline
   that propagates inward and shrinks. This single change removes the unbounded wait, unblocks
   shared execution capacity, and makes every failure mode below testable.
2. Bound the result set. Push filter, group and sort into the query; add an explicit row cap
   with a loud, typed failure; stream output instead of `join`-ing one contiguous string.
   This removes both memory cliffs and the largest source of self-inflicted load.
3. Isolate the workload: use `tenantId` for a per-tenant concurrency and size budget, and move
   report generation off the interactive path into its own pool. Give the damage somewhere to
   stop.
4. Fix the silent-wrong-answer class: return a discriminated result instead of `string | null`,
   stop returning the internal array by reference and stop sorting in place, and escape CSV
   fields properly.
5. Tame the change surface, since this file is edited weekly: one validated `ReportOptions`
   object, ordering as an enum, exhaustive golden tests over the combinations, and one shared
   UTC date-stamp helper.
6. Prove it. Add a fault-injecting DataSource to CI — slow, throwing, malformed, enormous,
   cancelled — and a single load test that yields a measured row-count limit and a measured
   recovery time, so the numbers above stop being adjectives.
```
