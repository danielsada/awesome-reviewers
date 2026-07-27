```
Component:       reportBuilder.ts — loads, filters, orders, formats and serializes account
                 transaction rows into a text report, plus CSV export and archive naming.
Rate of change:  Weekly. New report variants are the recurring reason to edit it, and the
                 established method of adding one is a new boolean parameter on buildReport.
Essential complexity:  Rows must be fetched per account/tenant, optionally restricted,
                 optionally ordered or grouped, rendered with a date and a money amount, and
                 joined. Money is integer cents and must not be rendered lossily. Different
                 outputs (report, CSV, archive name) genuinely need the same date convention.
Added complexity:      A four-stage pipeline decomposed by processing phase rather than by
                 decision, so no stage owns anything; a mutable holder that hands out its
                 internal array; five interacting boolean flags whose combinations are
                 silently meaningless; a date convention copied into three places; and a
                 null return that pushes a special case onto every caller.
```

---

```
[CRITICAL] State and coupling, buildReport + RowHolder.getRows
Cost:     buildReport mutates arrays it does not own, and the mutation is invisible from both
          ends. Nothing at the call site or in any signature says that calling buildReport can
          reorder data the caller still holds. A reader cannot form the question; the only way
          to discover it is to hit the bug in production.
Evidence: Three separate aliases collapse onto one array.
          (a) getRows() returns the private `rows` reference, not a copy.
          (b) ReportLoader.load stores the exact array returned by source.query. If a
              DataSource caches or reuses that array — a perfectly reasonable implementation,
              and nothing forbids it — then
              `rows.getRows().sort((a, b) => b.amountCents - a.amountCents)` sorts the
              DataSource's own cache in place. A second call for a different report, or any
              other consumer of that cache, now sees reordered data.
          (c) When includeZero is true, ReportFilter is skipped and `rows = loaded` is the same
              object, so `rows.setRows(...)` writes through to the holder the loader returned.
              The `let rows` / `loaded` split reads like two values and is one.
          Concretely: a DataSource that memoizes per (accountId, tenantId) and a caller that
          renders both a sorted and an unsorted report will get a nondeterministic second
          result, and the diff that caused it is in neither the DataSource nor the caller.
Fix:      Stop exposing mutable internals: return `[...this.rows]` from getRows, or delete
          RowHolder entirely (see below) and pass `readonly Row[]`, replacing `.sort(...)` with
          `[...rows].sort(...)`. Marking the pipeline's row arrays `readonly Row[]` makes the
          compiler enforce it, which is the durable version of this fix. Worth doing now — it
          is a few lines and it removes a class of bug that cannot be found by reading.
```

```
[CRITICAL] Incremental accumulation, buildReport signature and flag body
Cost:     Ten positional parameters, five of them adjacent booleans, with pairwise
          interactions encoded as conditions in the body. To add the next variant safely you
          must reason about its interaction with all existing flags — 32 combinations today,
          64 after the next weekly change. Several current combinations silently do nothing,
          and there is no way to tell from the outside which.
Evidence: `groupByCategory && !compact`, `sortDescending && !groupByCategory`,
          `includeHeader && !compact`. Therefore:
          - groupByCategory=true, compact=true → no grouping *and* no sorting. Both requested
            behaviours are dropped, silently.
          - sortDescending=true, groupByCategory=true, compact=true → nothing happens at all.
          A call site reads `buildReport(src, a, t, r, l, true, false, true, false, false)`.
          Transposing any two of those five booleans type-checks cleanly and produces a
          different report. `compact` does not make anything compact; it suppresses grouping
          and the header, so the name describes neither the intent nor the effect.
Fix:      Replace the boolean tail with a single options object with named, defaulted fields —
          `buildReport(source, { accountId, tenantId, requestId, locale, ordering, header })`.
          That alone kills the transposition risk. Then collapse the three ordering flags into
          one value: `ordering: 'none' | 'amountDesc' | 'category' | 'categoryDesc'`, which
          makes the impossible combinations unrepresentable rather than silently ignored.
          Worth doing now, and it is the highest-value change in the file: this is the exact
          axis the code is edited along every week, so the cost is repaid immediately.
```

```
[MAJOR] Obscurity, buildReport + regroup(rows, descending)
Cost:     One parameter name means two unrelated things depending on another parameter. A
          reader who sets sortDescending expecting largest-amount-first gets reverse
          alphabetical categories instead, with amounts in arbitrary order, and nothing in the
          signature, the name, or the call site hints at the switch.
Evidence: With groupByCategory=false, sortDescending sorts by `b.amountCents - a.amountCents`.
          With groupByCategory=true, the same flag reaches `regroup`, which sorts by
          `category.localeCompare` and then `.reverse()` — descending *category*. Worse,
          `.reverse()` on a category-sorted list does not merely reverse the group order; it
          also reverses row order *within* each category, an incidental behavior nobody chose
          and which will be depended upon the moment someone eyeballs the output.
Fix:      Folded into the `ordering` enum above: 'amountDesc' and 'categoryDesc' become
          distinct, named things, and regroup loses its boolean. If reversing groups is the
          intent, sort by category descending rather than reversing the array, so intra-group
          order stays stable.
```

```
[MAJOR] Information hiding, ReportFormatter.format / exportCsv / archiveName
Cost:     The date convention — YYYY-MM-DD, zero-padded, in the process's local timezone — is
          a single decision written out in three places. Changing it (to ISO, to UTC, to
          locale-aware) means finding all three, and nothing links them. Divergence here is
          silent: an archive named for one day containing rows stamped another.
Evidence: The identical five-line `d.getFullYear() + "-" + pad(...)` expression appears in
          format, exportCsv, and archiveName. All three use local-time getters, so the same
          row stamps differently depending on the server's TZ, and a row posted at 23:30 UTC
          lands on the previous day in a US deployment. Nothing states which timezone is
          intended. A `locale` parameter is threaded through the entire module and never
          consulted, which actively misleads a reader into believing localization is handled.
Fix:      One exported `function formatDate(d: Date): string`, called from all three sites,
          with the timezone decision stated in it (and made explicit — `getUTCFullYear` et al.
          if UTC is intended). Cheap, mechanical, and it converts the next timezone bug from a
          three-site hunt into a one-line change. Same treatment for money: `centsToMajorUnits`
          already exists, is exported, and is used nowhere — the formatter open-codes
          `r.amountCents / 100` and adds `.toFixed(2)`, so the rounding decision is leaked too.
```

```
[MAJOR] Module depth, ReportLoader / ReportFilter / ReportFormatter signatures
Cost:     tenantId, requestId and locale are accepted by ReportFilter and ReportFormatter and
          used by neither. They exist only to be passed. Every future signature change on this
          axis amplifies across the file, and every reader must check each method to discover
          that three of its four parameters are inert.
Evidence: Adding one more context value — say a `correlationId` — touches DataSource.query,
          ReportLoader.load, ReportFilter.apply, ReportFormatter.format, buildReport's
          signature, and every call site: six edits for one field that only the DataSource
          reads. That is change amplification with no offsetting benefit, on a file edited
          weekly.
Fix:      Drop the unused parameters from ReportFilter and ReportFormatter. If the context
          genuinely needs to travel, make it one `RequestContext` object owned by the loader,
          which is the only thing that uses it. Worth doing now; it is deletion, and it makes
          the next context field a one-place change.
```

```
[MAJOR] Errors defined out of existence, buildReport return type `string | null`
Cost:     Every caller, forever, must distinguish null from a string, and must decide what
          null means. It does not mean failure — it means the account had no rows, which is an
          ordinary outcome. The design manufactured a branch and then exported it to everyone.
Evidence: `if (loaded.getCount() === 0) return null;`. Note also that this checks emptiness
          *before* filtering, so an account whose rows are all zero-amount returns `""` (empty
          lines joined) rather than null — two different representations of "nothing to
          report", produced by the same function, distinguishable only by reading the order of
          statements. Any caller doing `report ?? "No data"` handles one case and not the
          other.
Fix:      Return `string` always; an empty report is the empty string (or a header-only
          string, if includeHeader was requested — which is arguably the more correct
          behavior and is currently unreachable). Removes the early return, removes the
          inconsistency, removes a check from every call site.
```

```
[MINOR] Module depth, RowHolder / ReportWriter / ReportLoader / ReportFilter
Cost:     Four classes that together add interface without removing work. A reader tracing one
          report must open all of them to discover that they do almost nothing, and the
          indirection is what conceals the aliasing bug in the first finding.
Evidence: RowHolder is a getter, a setter, and `length` over an array — a structure claiming
          to be an abstraction, and its setter is what allows the pipeline to mutate shared
          state. ReportWriter.write forwards to private doWrite, which is `lines.join("\n")`:
          a class, two methods, and a name, over one call. ReportLoader.load is one call to
          source.query with the arguments unchanged. ReportFilter.apply is one `.filter`.
          Adjacent layers with the same interface — RowHolder in, RowHolder out — are the
          signature of layers not earning their place.
Fix:      Delete RowHolder in favour of `readonly Row[]`; delete ReportWriter in favour of
          `lines.join("\n")` at the one call site; make ReportLoader/ReportFilter/
          ReportFormatter plain functions. This is not a rewrite — the surviving logic is
          about fifteen lines. Do it opportunistically alongside the aliasing fix, since
          removing RowHolder.getRows is what makes that bug structurally impossible.
```

```
[MINOR] Information hiding, buildReport header literal
Cost:     The header string `"date | category | amount"` encodes the column order and the
          separator, both of which are actually decided inside ReportFormatter. Change the
          formatter's separator or column order and the header silently lies. Nothing connects
          the two sites.
Evidence: Formatter emits `stamp + " | " + r.category + " | " + amount`; buildReport
          independently unshifts a matching literal. Two places know one layout.
Fix:      Move the header onto the formatter — it owns the layout — and have buildReport ask
          for it rather than spell it. Small, but it is the same leak as the date convention
          and worth fixing in the same pass.
```

```
[NOTE] Evolvability, exportCsv
Cost:     No escaping. An accountId containing a comma or quote produces a malformed row that
          downstream parsers will misread rather than reject.
Evidence: `[stamp, r.accountId, String(r.amountCents)].join(",")`. accountId is a free-form
          string as far as this module knows. Also note exportCsv drops `category` while the
          text report includes it, and emits raw cents where the report emits major units —
          two "the same data" outputs that disagree on both content and units, with nothing
          stating that this is intentional.
Fix:      Quote fields, or state in a comment that accountId is constrained upstream. Low
          urgency unless accountId is externally supplied — in which case raise it.
```

```
[NOTE] Evolvability, module exports
Cost:     RowHolder, ReportLoader, ReportFilter, ReportFormatter and ReportWriter are all
          exported. Given enough users, each becomes load-bearing, and the cleanup described
          above stops being local.
Evidence: These are pipeline internals; only buildReport, exportCsv, archiveName, Row and
          DataSource look like an intended interface.
Fix:      Un-export the pipeline classes before they acquire external callers. Doing this
          *first* is what makes the other refactors cheap later.
```

---

```
Trajectory:  Worse. The file's stated rate of change is a new variant every week, and the
             established mechanism for adding one is another boolean on a ten-parameter
             function whose flags already interact in ways that silently discard requested
             behavior. Each such increment is individually defensible and takes ten minutes;
             the sum is a function where nobody can say what a given call will produce without
             simulating the flag matrix. The next change will be harder than this one, and the
             one after that harder still — and the file will keep looking well-structured,
             because the four-class pipeline gives the appearance of decomposition while
             owning no decision.

Accept:      The pipeline shape itself — load, restrict, order, render, join — is inherent to
             the problem; the objection is that it is decomposed by *stage* rather than by
             *decision*, not that the stages exist. Integer cents with late division is
             correct and should stay. `archiveName` is small, stable and rarely touched; apart
             from adopting the shared formatDate it needs nothing. The absence of streaming or
             pagination is fine until row counts justify it — do not build for it now.

Highest-leverage next steps:
1. Replace the five booleans with an options object and a single `ordering` union. This is the
   axis the file changes along weekly, so it pays back on the next edit, and it converts the
   currently-silent flag combinations into states that cannot be expressed.
2. Stop handing out mutable internals: `readonly Row[]` through the pipeline, copy before
   sort. This closes the only finding a reader cannot discover by reading.
3. Extract `formatDate` (deciding and stating the timezone) and use the existing
   `centsToMajorUnits`; move the header literal into the formatter. Three leaked decisions,
   each reduced to one site.
4. Delete RowHolder and ReportWriter, demote the remaining classes to functions, and
   un-export the internals — after step 2, since removing getRows is what makes the aliasing
   fix permanent.
5. Return `string` rather than `string | null`, so the empty report is an ordinary report and
   the two current representations of "nothing" become one.
```