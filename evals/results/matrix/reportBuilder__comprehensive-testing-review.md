# comprehensive-testing-review.md

Fixture: `reportBuilder.ts`  
Elapsed: 184s

---

# Comprehensive Testing Review — `reportBuilder.ts`

Findings ordered by severity.

---

[CRITICAL] Testing the tests, `reportBuilder.ts`:whole module
Issue:  No test file accompanies this module. Every exported symbol — `buildReport`, `exportCsv`, `archiveName`, `centsToMajorUnits`, `RowHolder`, and the four collaborator classes — is unverified, in a module the description says is edited weekly.
Impact: Nothing turns red for any of the defects below. A weekly-edited money-formatting module with no suite means each edit is a blind change; the first signal of a regression is a wrong financial report in front of a customer.
Fix:    Land a suite before the next variant is added. Minimum viable first file: a `FakeDataSource` implementing `DataSource` that records its four arguments and returns a scripted `Row[]`, plus a table-driven test over all 32 combinations of the five booleans asserting the structural invariant `outputLines.length === expectedRowCount + (headerEmitted ? 1 : 0)`. That single table would catch most of the flag-interaction bugs below and costs about forty lines.

[CRITICAL] Failure paths, `reportBuilder.ts`:`buildReport` (the `sortDescending && !groupByCategory` branch)
Issue:  `RowHolder.getRows()` returns the internal array by reference, and `ReportLoader.load` stores the exact array object returned by `source.query`. When `includeZero === true`, `rows` is aliased to `loaded`, so `rows.getRows().sort(...)` sorts the `DataSource`'s own array in place.
Impact: Silent corruption of state the caller owns. If the `DataSource` memoizes results, serves them from an identity map or cache, or hands back an array the caller still holds, that array is permanently reordered by a function whose contract is to *build a report*. A second `buildReport` call, or any unrelated consumer of the same rows, then sees different data. Nothing in the current code detects this.
Fix:    Make `RowHolder.getRows()` return a copy (or freeze the array), and replace the in-place sort with `[...rows.getRows()].sort(...)`. Test: a `DataSource` that returns the *same array instance* on every call; invoke `buildReport(..., includeZero=true, groupByCategory=false, sortDescending=true, ...)` twice and assert the second output equals the first, and that the source's array is element-for-element unchanged. Mutation check: delete the `[...rows]` spread in `regroup` and confirm a test goes red.

[CRITICAL] Invariants as executable checks, `reportBuilder.ts`:`ReportFormatter.format` and `ReportFilter.apply`
Issue:  Nothing validates `Row`. `amountCents === NaN` survives the `r.amountCents !== 0` filter and renders as the literal string `"NaN"`. An `Invalid Date` in `postedAt` renders as `"NaN-NaN-NaN"` because `pad(NaN)` takes the `String(n)` branch. A non-integer `amountCents` (e.g. `1234.567`, easily produced by an upstream division) is silently rounded to `"12.35"` by `toFixed(2)`.
Impact: Silent data corruption in a financial artifact. A malformed row does not fail, does not log, and does not abort — it produces a plausible-looking report line containing garbage, or a quietly wrong amount. Downstream reconciliation sees a total that does not match the source.
Fix:    Assert the invariants at the module boundary in `ReportLoader.load`: `Number.isSafeInteger(r.amountCents)` and `!Number.isNaN(r.postedAt.getTime())`, throwing with the offending `accountId`. These are internal-invariant checks (rows come from a trusted `DataSource`), so they may be compiled out in release — but add tests that trip each one: a row with `amountCents: NaN`, one with `amountCents: 12.5`, one with `postedAt: new Date("nope")`, one with `Number.MAX_SAFE_INTEGER + 1`.

[CRITICAL] Fuzzing and adversarial input, `reportBuilder.ts`:`exportCsv`
Issue:  No CSV escaping whatsoever. `accountId` is interpolated raw and joined with commas. An `accountId` containing `,`, `"`, `\r`, or `\n` breaks record structure. A value beginning with `=`, `+`, `-`, or `@` is a spreadsheet formula-injection payload. Large magnitudes render in exponential notation (`String(1e21)` → `"1e+21"`), which no CSV consumer will parse as cents.
Impact: A single account identifier with a comma silently shifts every subsequent column for that row; the importing system attributes amounts to the wrong field with no error on either side. The formula case is a live code-execution vector against whoever opens the file.
Fix:    Quote and double-up embedded quotes per RFC 4180, prefix formula-leading values with `'`, and emit `amountCents` via an integer-safe path. Tests: `accountId` values `a,b`, `a"b`, `a\nb`, `=cmd|'/c calc'!A1`, and `amountCents: 1e21`; assert each output row parses back to exactly one record with the original field values. This is the prime candidate for generative testing — round-trip property: `parse(exportCsv(rows))` deep-equals `rows` for arbitrary generated `accountId` strings.

[CRITICAL] Fuzzing and adversarial input, `reportBuilder.ts`:`archiveName`
Issue:  `accountId` is concatenated straight into what is, by name, a filesystem path component. No rejection of `/`, `\`, `..`, NUL, or leading `-`.
Impact: `archiveName("../../etc/cron.d/x", d)` yields `archive-../../etc/cron.d/x-2026-07-26.csv`. If any caller passes this to a file write, an attacker-controlled account identifier escapes the archive directory and overwrites arbitrary files — data loss, potentially remote execution. The function offers no hint that its output is unsafe to use as a path.
Fix:    Validate `accountId` against a strict allowlist (`/^[A-Za-z0-9_-]{1,64}$/`) and throw otherwise; document in a comment that the return value is a *bare filename* and must never be joined with caller-supplied directories. Tests: `../`, `a/b`, `a\0b`, empty string, and a 10 000-character identifier.

---

[MAJOR] Testability as a design objective, `reportBuilder.ts`:`buildReport` signature
Issue:  Five booleans (`includeZero`, `groupByCategory`, `sortDescending`, `includeHeader`, `compact`) with mutually-suppressing conditions: `groupByCategory && !compact`, `sortDescending && !groupByCategory`, `includeHeader && !compact`. That is 32 states, and the suppression is invisible at the call site. Concretely, with `groupByCategory=true, compact=true, sortDescending=true`, *no ordering is applied at all* — `sortDescending` is silently discarded. The four adjacent positional booleans also make a transposed call site (`sortDescending` and `includeHeader` swapped) type-correct and undetectable.
Impact: New variants land weekly against a design whose behavior space doubles with each flag. No reviewer can hold 32 states in their head, and no reasonably-sized hand-written suite covers them, so combinations like "grouped, compact, descending" ship untested and quietly ignore a caller's instruction.
Fix:    Replace the positional booleans with a single options object (`{ includeZero, grouping, ordering, header, compact }`), which makes transposition impossible and defaults explicit. Then drive the exhaustive 32-case table described in the first finding. At minimum, add a test asserting the currently-lost case: `groupByCategory=true, compact=true, sortDescending=true` — and decide whether silently dropping the sort is intended, or an invariant violation that should throw.

[MAJOR] Test what you ship, `reportBuilder.ts`:`ReportFormatter.format`, `exportCsv`, `archiveName`
Issue:  All three build the date stamp from `getFullYear`/`getMonth`/`getDate`, which read the *host machine's* local timezone. A `postedAt` of `2026-01-01T02:00:00Z` renders as `2026-01-01` in UTC CI and `2025-12-31` on a machine set to `America/Los_Angeles`.
Impact: Tests pass in CI and the production report is off by one day for every transaction near midnight — the classic month-boundary reconciliation failure, where December revenue lands in November. The tested behavior is not the shipped behavior, and nothing in the suite or the build pins `TZ`.
Fix:    Decide the contract (almost certainly UTC) and use `getUTCFullYear`/`getUTCMonth`/`getUTCDate`, or accept an explicit timezone. Add tests that run with `TZ=America/Los_Angeles` and `TZ=Asia/Kathmandu` (a +05:45 offset catches half-hour-zone bugs) asserting identical output, and pin `TZ` explicitly in the test runner config rather than inheriting it.

[MAJOR] Independence of verification, `reportBuilder.ts`:`ReportFormatter.format` vs `exportCsv` vs `archiveName`
Issue:  The date-stamp expression is copy-pasted three times, and the cents-to-major-units conversion exists twice — inline as `r.amountCents / 100` in `format`, and as the exported `centsToMajorUnits`, which `format` does not call. `exportCsv` uses a third representation, `String(r.amountCents)`.
Impact: Fixing the timezone bug above in one copy leaves the other two wrong, and a test of the fixed copy reports success. Because the report rounds to two decimals while the CSV does not, the same input already produces two disagreeing money representations — an outright inconsistency no current test would surface.
Fix:    Extract one `formatStamp(d: Date): string` and use it in all three places; delete the inline division in favour of `centsToMajorUnits` or delete the unused export. Then add a metamorphic test: for the same `Row[]`, the sum of amounts parsed out of `buildReport`'s output must equal the sum parsed out of `exportCsv`'s output. That check is written from the contract, not from the implementation's helpers, so it can find what a shared-helper test cannot.

[MAJOR] Failure paths, `reportBuilder.ts`:`ReportLoader.load` / `buildReport`
Issue:  There is no error handling on any path. `source.query` throwing, returning `null`, returning `undefined`, or returning rows with absent fields all propagate raw or crash in `filter`/`map`. No retry, no partial-failure behavior, no documented contract for what `buildReport` does when the source misbehaves.
Impact: The single realistic production failure — the data source being unavailable or returning a degenerate result — has no defined behavior and no test. A `TypeError: Cannot read properties of null` surfaces to the caller from three frames deep, with no `requestId` attached despite `requestId` being threaded through every function.
Fix:    Define and test the contract. Add a `FakeDataSource` variant that throws, and one that returns `null`; assert `buildReport` either propagates a typed error carrying `requestId` and `tenantId` or returns `null`, and pick one deliberately. This is the fault-injection seam the design already has for free — `DataSource` is injected — and it is currently unused.

[MAJOR] Coverage depth, `reportBuilder.ts`:`load`, `apply`, `format` — the `tenantId`, `requestId`, `locale` parameters
Issue:  `ReportFilter.apply` and `ReportFormatter.format` accept `tenantId`, `requestId`, and `locale` and never read them. `ReportLoader.load` only forwards them. Three same-typed string parameters sit adjacent in every signature.
Impact: Deleting any of them, or transposing `tenantId` and `requestId` at any call site, changes nothing observable — including at `source.query(accountId, tenantId, requestId, locale)`, where a transposition would query the wrong tenant. That is a cross-tenant data-leak shape that no test can currently detect, because the parameters are inert everywhere else and no test asserts what the source receives.
Fix:    Delete the unused parameters from `apply` and `format`. In the `FakeDataSource`, assert the exact four arguments received, so a transposition at the one place they matter turns red. If `locale` is meant to affect formatting, implement it — otherwise its presence is a false promise (see the `localeCompare` finding).

[MAJOR] Testability as a design objective, `reportBuilder.ts`:`regroup` and the `sortDescending` flag
Issue:  Three problems in nine lines. (a) `regroup` does not group — it sorts by category and returns every row; a caller passing `groupByCategory` expecting per-category aggregation gets ungrouped rows and no error. (b) `sortDescending` means "by amount, descending" in one branch and "by category, descending" in the other; one flag, two semantics. (c) `localeCompare` uses the ambient default locale and the runtime's ICU data, not the `locale` parameter the module threads everywhere.
Impact: Ordering is not deterministic across environments: a Node build with small-icu and a full-icu build order accented or non-ASCII categories differently, so the same input produces different reports on CI and in production, and a golden-output test flaps or silently encodes one environment's collation. The name `regroup` will mislead every future reader into believing aggregation happened.
Fix:    Rename to `sortByCategory`, split `sortDescending` into `amountOrder` and `categoryOrder`, and replace `localeCompare` with a fixed-locale comparator (`new Intl.Collator("en", {sensitivity:"variant"})` constructed once, or plain codepoint comparison) so ordering is a property of the code, not the host. Test with categories `["Ä","A","a","Z"]` and assert an exact expected order.

[MAJOR] Testability as a design objective, `reportBuilder.ts`:`buildReport` body
Issue:  `buildReport` constructs `ReportLoader`, `ReportFilter`, `ReportFormatter`, and `ReportWriter` internally. Only `DataSource` is substitutable.
Impact: The write step cannot be made to fail. If `ReportWriter` ever does real I/O — which its name promises and its current implementation does not deliver — there is no seam to inject a disk-full or permission-denied error, and the "report half-written" recovery path will ship untested. Similarly, no test can verify that `buildReport` calls the filter exactly once.
Fix:    Accept the collaborators as optional injected parameters defaulting to the current instances, or take them from an options object. Then add a test with a `ReportWriter` stub that throws, asserting the error carries `requestId` and that no partial output is returned.

---

[MINOR] Coverage depth, `reportBuilder.ts`:`buildReport` return value
Issue:  Two different empties. An empty load returns `null`; a load whose rows are all filtered out returns `""` (from `[].join("\n")`), which is falsy but not `null`. With `includeHeader=true, compact=false` and every row filtered, it returns a header line and nothing else.
Impact: A caller writing `if (!report)` conflates the two; a caller writing `if (report === null)` treats "no data" as a valid empty report and, in the header case, ships a file containing only column names. Neither behavior is documented or tested.
Fix:    Document the three outcomes in a comment on `buildReport` and add three tests: zero rows from the source; one row with `amountCents: 0` and `includeZero=false`; the same with `includeHeader=true`. Assert the exact return value in each.

[MINOR] Coverage depth, `reportBuilder.ts`:`ReportFilter.apply` and the amount comparator
Issue:  Boundary values are unexercised by construction. `amountCents: -0` is dropped by `!== 0` (correct, but undocumented and easy to break). `Number.MAX_SAFE_INTEGER` cents loses precision through `/ 100`. Values at or above `1e21` make `toFixed(2)` emit exponential notation, breaking the `date | category | amount` shape. The comparator `b.amountCents - a.amountCents` returns `NaN` for a `NaN` operand, which `Array.sort` treats as "equal", producing arbitrary order with no signal.
Impact: Each is a wrong-but-plausible line in a financial report rather than an error.
Fix:    Add a boundary table for `amountCents`: `0`, `-0`, `1`, `-1`, `99`, `100`, `101`, `Number.MAX_SAFE_INTEGER`, `1e21`. Assert the exact rendered string for each.

[MINOR] Coverage depth, `reportBuilder.ts`:`pad`
Issue:  `pad` is applied to month and day but never to the year, and it is not exported, so it is only reachable through three public functions.
Impact: A year below 1000 (`new Date("0999-01-05")`) renders `999-01-05`, a nine-character stamp where callers and any downstream fixed-width or lexicographic sort expect ten. Lexicographic ordering of archive filenames breaks.
Fix:    Pad the year to four digits in the single shared `formatStamp` from the earlier finding, and test with years `999` and `10000`.

[MINOR] Testing the tests, `reportBuilder.ts`:`ReportWriter`
Issue:  `write` delegates to a private `doWrite` that adds nothing, and neither writes anything — the class joins strings. There is no trailing newline and no line-ending option.
Impact: Low, but the empty indirection means any test of `ReportWriter` asserts on a pass-through and would keep passing if the class were deleted. A POSIX consumer expecting a final newline gets a truncated last record.
Fix:    Collapse `doWrite` into `write`, or give the class a real output seam. Decide the trailing-newline contract and assert it.

---

[NOTE] Comments and documentation, `reportBuilder.ts`:whole module
Issue:  Not one comment or doc block. Nothing states that `amountCents` is a signed integer count of minor units, whether `postedAt` is UTC or local, what `null` means, what `compact` compacts, why `groupByCategory` is ignored when `compact` is set, or that `archiveName`'s output is a bare filename.
Impact: In a module rewritten weekly by rotating hands, every one of the defects above is a reader having to re-derive an undocumented assumption and guessing wrong. The `compact`/`groupByCategory` interaction in particular reads as a bug to anyone who did not write it.
Fix:    A one-line doc comment per exported symbol stating units, timezone, failure behavior, and ownership; and one comment above the flag block explaining *why* `compact` suppresses grouping and headers. No templates, no restating parameter names.

---

Well-handled dimensions, for the record: `DataSource` is a genuine injected seam, and `archiveName` takes `when: Date` as a parameter instead of reading the clock — both make the module far more testable than it would otherwise be, and both are currently unused by any test.

---

Verdict: This code cannot be trusted, and more importantly it currently cannot be *shown* to be trustworthy. It has no tests, so by the standard applied here it is assumed broken — and inspection bears that out: it mutates its data source's array in place, renders `NaN` and timezone-shifted dates into a financial report without complaint, emits unescaped CSV that a single comma in an account identifier will silently corrupt, and concatenates unvalidated input into a filename. Layered on top is a five-boolean control surface with hidden mutual suppression, edited weekly, where at least one flag combination silently discards a caller's instruction. The redeeming feature is that the seams needed to fix this already exist — `DataSource` is injected and the clock is a parameter — so the gap is entirely one of unwritten verification rather than a design that must be torn down. Until the suite exists, every weekly edit is unguarded.

Highest-leverage next steps:
1. Write the `FakeDataSource` plus the exhaustive 32-combination flag table asserting line counts and ordering. It is cheap, it covers the part of the module that changes most often, and it immediately exposes the `groupByCategory && compact` case that drops `sortDescending`.
2. Fix the aliasing bug — copy in `RowHolder.getRows()` and stop sorting in place — and pin it with a test whose `DataSource` returns the same array instance twice.
3. Extract one `formatStamp` using UTC getters, use it in all three call sites, and run the date tests under at least two non-UTC `TZ` values.
4. Add RFC 4180 escaping plus formula-injection defence to `exportCsv` and an allowlist to `archiveName`, then put both behind a generated-input round-trip property with a seeded, replayable corpus.
5. Add the `Number.isSafeInteger` / valid-`Date` invariant checks in `ReportLoader.load`, with a test per check that trips it.
6. Mutation-check the resulting suite by hand: flip `!==` to `===` in the filter, flip `!compact` to `compact`, and delete the `unshift`. If nothing turns red, the suite is not yet doing its job.
