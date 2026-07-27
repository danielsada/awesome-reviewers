# simplicity-and-maintainability-review.md

Fixture: `reportBuilder.ts`  
Elapsed: 95s

---

```
Component:       reportBuilder.ts — loads account rows, filters/orders them, renders a text
                 report, plus CSV export and archive naming helpers.
Rate of change:  ~weekly, by whoever is fulfilling the latest "can we get a variant that…"
                 request. This is the hottest kind of code for this review: every finding
                 below is paid again within days.
Essential complexity:  Fetch rows for an account within a tenant/request context; drop rows
                 that don't belong; impose an order; render dates and money in a stable text
                 form; support more than one output shape (report, CSV, filename).
Added complexity:      Report variants encoded as five interacting boolean parameters rather
                 than as data; a four-class pipeline whose stages are sequence steps, not
                 decisions, each demanding context it never uses; a mutable row container
                 handed out by reference and mutated in place mid-pipeline; date rendering
                 decided in three separate places; emptiness expressed as `null` in one case
                 and `""` in another.
```

---

```
[CRITICAL] State and coupling, buildReport (`let rows = loaded` … `rows.setRows(...)`,
           `rows.getRows().sort(...)`) with RowHolder.getRows
Cost:     buildReport silently reorders an array it does not own. There is no way, from the
          call site or from RowHolder's interface, to discover this. A reader must know:
          (a) RowHolder stores the array by reference and getRows returns that same reference,
          (b) Array.prototype.sort mutates in place, (c) when includeZero is true, `rows` is
          the *same object* as `loaded`, which holds the *same array* DataSource returned.
          None of those three facts is visible where the damage occurs. If any DataSource
          implementation returns a cached, shared, or memoized array — an entirely reasonable
          thing to do, and nothing forbids it — calling buildReport permanently reorders it
          for every other consumer. The failure surfaces somewhere else, later, as "the rows
          came back in a weird order."
Evidence: `holder.setRows(this.source.query(...))` stores the caller's array; `getRows()`
          hands it straight back; `rows.getRows().sort((a,b) => b.amountCents - a.amountCents)`
          sorts it in place. The ReportFilter path escapes this by accident only because
          `.filter()` allocates a new array — so the bug's presence depends on the value of
          `includeZero`, a flag chosen by the caller for an unrelated reason. Two call sites
          differing only in `includeZero` will behave differently in a way neither can see.
Fix:      Stop passing mutable containers through the pipeline. Make each stage take `Row[]`
          and return a new `Row[]`; use `[...rows].sort(...)` as `regroup` already correctly
          does. Delete `setRows` entirely so there is no mid-pipeline mutation to reason
          about. Worth doing now, before the next variant lands — this is a live correctness
          bug, not a structural preference, and the fix is under an hour.
```

```
[MAJOR] Incremental accumulation, buildReport signature and body
Cost:     Five booleans with documented-nowhere interactions: `compact` silently disables
          both `groupByCategory` and `includeHeader`; `sortDescending` is honoured on its own,
          reinterpreted as "reverse the category order" when grouping, and ignored entirely
          when `compact` is set with `groupByCategory`. That is 32 nominal combinations, of
          which an unknown number are reachable and a smaller unknown number are intended. A
          reader asked to add `includeRunningTotal` cannot determine which existing flags it
          must defer to without re-deriving the whole conditional cascade. The next variant
          makes this strictly worse: the sixth flag doubles the space again.
Evidence: `if (groupByCategory && !compact)` … `else if (sortDescending && !groupByCategory)`.
          A caller passing `{groupByCategory: true, sortDescending: true, compact: true}`
          gets no grouping and no sorting, and nothing tells them why. Also note the ten
          positional parameters, six of which are same-typed booleans: transposing any two at
          a call site type-checks cleanly and silently produces a different report.
Fix:      Replace the boolean set with an explicit options object, then push further: model
          ordering as a single value (`ordering: 'byAmountDesc' | 'byCategory' | 'none'`) and
          presentation as another, so the illegal combinations become unrepresentable rather
          than resolved by precedence rules. Given the weekly change rate, this is the single
          highest-value change here and pays for itself within a month.
```

```
[MAJOR] Information hiding, ReportFormatter.format / exportCsv / archiveName
Cost:     The decision "how a date is rendered" is known in three places. Any change to it —
          ISO-8601 with time, timezone correctness, locale-aware formatting — must find all
          three, and nothing links them. Worse, this is a decision that *will* change: the
          code already accepts a `locale` parameter, which is a standing promise that date
          and money formatting is going to become locale-dependent.
Evidence: The identical four-line `d.getFullYear() + "-" + pad(...)` expression appears
          verbatim in `format`, `exportCsv`, and `archiveName`. This is past the coincidence
          threshold: three occurrences of a literal duplicate, in a file edited weekly, is a
          missing function. Note also that all three use local-time getters, so the same row
          renders as a different date depending on server timezone — a decision nobody appears
          to have made, now baked in triplicate.
Fix:      One `formatDate(d: Date): string`, called from all three. Trivial, do it now. While
          there, decide explicitly whether these are local or UTC dates and say so in the
          name or the type.
```

```
[MAJOR] Module depth, ReportLoader.load / ReportFilter.apply / ReportFormatter.format
Cost:     `tenantId`, `requestId`, and `locale` are threaded through `ReportFilter.apply` and
          `ReportFormatter.format`, which use none of them. They are pure pass-through: they
          exist so that a reader cannot tell, without checking each body, whether filtering is
          tenant-sensitive or whether formatting is localized. It currently is not — but the
          signature says it might be, so every reader checks. Adding one more context field
          (currency, say) means editing `DataSource.query`, `ReportLoader.load`,
          `ReportFilter.apply`, `ReportFormatter.format`, `buildReport`'s signature, and every
          call site: six edits for one decision.
Evidence: `apply(holder, tenantId, requestId, locale)` — the body is
          `holder.getRows().filter((r) => r.amountCents !== 0)`. Three of its four parameters
          are dead. Same for `format`, which discards `locale` and hardcodes `toFixed(2)`.
Fix:      Two changes. First, group the context into a single `RequestContext` object so
          adding a field is one edit, not six. Second, and more important, stop passing it to
          stages that don't consume it — a parameter that is never read is a false claim about
          what the module depends on. Worth doing when you next touch these signatures.
```

```
[MAJOR] Errors defined out of existence, buildReport return type `string | null`
Cost:     Every caller must branch on null, forever. And the branch does not mean what it
          looks like: `null` is returned only when the *source* returned zero rows, whereas a
          query that returns rows which are all filtered away (`includeZero: false`, all
          amounts zero) returns `""`. So "no data" has two representations, distinguished by
          a detail of where in the pipeline the emptying happened. A caller writing
          `if (report === null) showEmptyState()` has a bug it will not find in testing.
Evidence: `if (loaded.getCount() === 0) return null;` sits before the filter; nothing after
          the filter checks emptiness. The `includeHeader` path compounds it — an empty report
          with a header is a non-empty string containing only a header row.
Fix:      Return `string` always, and let the empty report be the empty string, or the header
          alone if a header was requested. The awkward case becomes the ordinary case and the
          null check disappears from every call site. If callers genuinely need to distinguish
          "no matching rows," return `{lines, rowCount}` — but do it once, in the type, not by
          overloading the return value. Worth doing; it is a small change that deletes a
          branch from every consumer.
```

```
[MINOR] Module depth, RowHolder and ReportWriter
Cost:     `RowHolder` is a class whose entire interface is a getter, a setter, and
          `rows.length`. It hides nothing and adds a layer that every reader must open to
          confirm it does nothing — while actively *causing* the CRITICAL finding above by
          making the shared array look like it is owned. `ReportWriter.write` forwards to
          `private doWrite`, which calls `join("\n")`: two names and a class wrapping one
          library call. `ReportLoader.load` wraps one `query` call. These are shallow modules;
          following one report from source to string requires reading five declarations to
          learn that four of them do nothing.
Evidence: `write(lines) { return this.doWrite(lines); }` — a method whose only job is to call
          another method with the same arguments.
Fix:      Delete `RowHolder` (use `Row[]`), delete `ReportWriter` (use `lines.join("\n")`),
          and collapse `ReportLoader` into the one `source.query` call. This falls out of the
          CRITICAL fix almost for free — do it in the same change rather than as separate work.
```

```
[MINOR] Obscurity, centsToMajorUnits vs. ReportFormatter.format / exportCsv
Cost:     One concept, two expressions. `centsToMajorUnits` exists and is exported, but
          `format` writes `(r.amountCents / 100).toFixed(2)` inline and `exportCsv` emits raw
          cents with no conversion at all. A reader cannot tell whether the CSV's unit
          difference is deliberate or an oversight, and must ask someone. If it is deliberate,
          nothing records that; if it is a bug, nothing reveals it.
Evidence: Three money renderings, three different answers: `centsToMajorUnits` (number, no
          rounding), `(amountCents / 100).toFixed(2)` (2-dp string), `String(r.amountCents)`
          (integer cents).
Fix:      One `formatMoney(cents)` for display, used by both renderers; keep raw cents in CSV
          only if that is an intentional machine-readable contract, and name the column or the
          function so it says so. Cheap, and worth doing alongside the date fix.
```

```
[MINOR] Evolvability under real dependence, ReportFormatter.format and the header literal
Cost:     The output format — `" | "` as separator, the exact header text
          `"date | category | amount"`, column order, two-decimal amounts — is the real
          contract, and none of it is stated as such. Downstream consumers will parse this;
          some already may. Any future change to spacing or column order is
          indistinguishable, from inside this file, from a safe cosmetic tweak.
Evidence: The separator string is written literally in `format`, and the header is written
          literally in `buildReport` — so the header and the rows encode the same column
          decision in two places, and can silently disagree. Add a column to `format` and the
          header is now wrong, with nothing to catch it.
Fix:      Derive the header from the same column definition the rows use, so they cannot
          diverge. Whether to formally version the text format depends on who consumes it —
          worth a five-minute conversation, not necessarily a restructure.
```

```
[NOTE] Obscurity, regroup(rows, descending)
Cost:     `descending` does not mean what a reader arriving from `buildReport`'s
          `sortDescending` parameter will assume. At the call site it reads as "sort amounts
          descending"; inside `regroup` it reverses a category-sorted list, which reverses
          category order *and* the within-category row order, since `.reverse()` undoes the
          stability of the preceding sort. One name is doing two jobs across a single call.
Evidence: `const sorted = [...rows].sort(byCategory); return descending ? sorted.reverse() : sorted;`
Fix:      Name the parameter for what it does (`reverseCategoryOrder`), or better, fold it
          into the single `ordering` value proposed in the flags finding, where the two
          meanings become two distinct named cases and cannot be confused.
```

---

```
Trajectory:  Worse. The four-class pipeline is decomposed by sequence (load → filter →
             format → write), which is exactly the decomposition that spreads every decision
             across every stage: all four stages know about the row shape, three know about
             the request context they don't use, and none of them owns a decision. Meanwhile
             the actual variant logic — the part that changes weekly — has bypassed the
             classes entirely and accumulated as boolean flags in one function. The classes
             absorb none of the change; they only add surface that each change must cross.
             Every past week added one flag and one conditional. On current trend the next
             six months add six more flags, and the interaction table becomes something
             nobody can hold in their head, if it isn't already.

Accept:      Genuinely inherent here: needing tenant/request context to query at all;
             supporting more than one output shape; storing money as integer cents (correct,
             keep it). `pad` is fine. `regroup`'s `[...rows]` copy is the one place ownership
             was handled correctly. And the shallow classes, in isolation, are not worth a
             dedicated refactor — they become worth deleting only because the CRITICAL fix
             requires touching them anyway, and because their weekly edit cost is real.

Highest-leverage next steps:
1. Fix the in-place mutation of the borrowed array. Pipeline stages take and return `Row[]`;
   copy before sorting; delete `setRows` so the mutation cannot reappear. This is a live
   correctness bug whose blast radius is invisible from any call site.
2. Replace the five booleans with an options object, and collapse the mutually-exclusive
   ones into single-valued `ordering` and presentation fields, so the contradictory
   combinations stop being resolvable-by-precedence and start being unrepresentable. This is
   what makes next week's variant a small change instead of another conditional.
3. Extract one `formatDate` and one `formatMoney`, used by all three renderers, and decide
   local-vs-UTC explicitly while you are there.
4. Make `buildReport` return `string`, not `string | null`, so "no rows" has one
   representation and every caller loses a branch.
5. Then, and only then, delete `RowHolder`, `ReportWriter`, and `ReportLoader` — by that point
   they will have nothing left to hold.
```
