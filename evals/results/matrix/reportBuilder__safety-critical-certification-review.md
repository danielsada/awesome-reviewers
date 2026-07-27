# safety-critical-certification-review.md

Fixture: `reportBuilder.ts`  
Elapsed: 221s

---

```
Component:              reportBuilder.ts — transaction report assembly, CSV export, and archive
                        naming for a multi-tenant, per-account financial dataset.
Consequence of failure: Incorrect monetary figures or dates in a document a customer or an
                        accountant relies on; disclosure of one tenant's or account's
                        transactions to another; corrupted or misplaced archive files.
                        Reaches end customers, finance staff, and (via tenant crossover)
                        regulators. Not life-safety; no physical hazard; no irreversible
                        harm beyond bad decisions made on wrong numbers and a privacy breach.
Assurance level applied: Moderate-high. Money and tenant confidentiality, so I demand written
                        requirements, requirement-to-test traceability, robustness testing at
                        every trust boundary, statement + decision coverage including an
                        explicit truth table over the flag matrix, deterministic output, and
                        a documented contract for every exported symbol. I do NOT demand
                        MC/DC, dual independent implementation, formal timing analysis, or
                        stack-depth analysis; the consequence does not buy those, and
                        demanding them here would divert effort from the tenant-isolation and
                        input-validation gaps that actually matter.
Evidence available:     The source of one module. Type declarations for `Row` and
                        `DataSource`. Nothing else was presented.
Evidence absent:        Requirements (functional, failure-behavior, range, or capacity) for
                        any exported symbol. Any trace from code to a requirement. Any test
                        case. Any coverage result. Any review record. Any build, version, or
                        dependency record. Any statement of the trust relationship with
                        `DataSource`. Any recorded rationale for the ten-parameter interface
                        or the flag precedence rules. Whether these artifacts exist elsewhere
                        in the project is unknown to me; I can report only that none were
                        presented, and every verdict below is bounded by that.
```

---

```
[CRITICAL] Isolation and coupling — buildReport / ReportLoader / DataSource boundary
Gap:      `tenantId` and `accountId` are passed into `source.query()` and are then never
          used again. Nothing checks that the returned rows belong to the requested tenant or
          account. `Row.accountId` is carried on every row and is never compared to the
          `accountId` argument. The module trusts an injected interface completely and
          validates nothing at the boundary.
Hazard:   A defective, misconfigured, or cache-poisoned `DataSource` implementation returns
          rows for the wrong tenant, and this module formats them into a finished report and
          hands them to the caller with no error, no log, and no visible anomaly. Silent
          cross-tenant disclosure of financial transactions. Silence is the aggravating
          factor: there is no path by which the system announces its own violation.
Evidence: The type signature establishes that the identifiers reach `query`. It establishes
          nothing about what comes back. No presented requirement states whether this module
          is entitled to trust the source, and no test presented exercises a source that
          returns foreign rows.
Fix:      Write the trust requirement explicitly ("all rows returned SHALL satisfy
          row.accountId === accountId; a violating row SHALL abort the report with an error
          identifying requestId"). Implement the check. Add a robustness test whose fake
          `DataSource` returns one foreign row and asserts the report is refused, not
          filtered — filtering would hide the upstream defect.
```

```
[CRITICAL] Testing / requirements — ReportFormatter.format, exportCsv, archiveName
Gap:      No field of `Row` is validated before use. `postedAt` is trusted to be a valid
          `Date`; `amountCents` is trusted to be a finite integer. Neither is checked, and
          TypeScript's guarantee ends at the `DataSource` boundary, which is exactly where
          the data enters.
Hazard:   An invalid `Date` (a JSON round-trip, a null date column, an unparseable string)
          makes `getFullYear()` return NaN, `pad(NaN + 1)` return the string "NaN", and the
          line render as `NaN-NaN-NaN | groceries | 12.50`. A NaN or non-integer
          `amountCents` renders as `NaN`. Neither throws. A financial report is produced,
          written, and archived containing corrupt values that no code path detects. If
          `postedAt` arrives as a string rather than a `Date` — the common outcome of
          deserializing this exact interface from JSON — `d.getFullYear` is not a function
          and a raw TypeError escapes `map` uncaught, from inside a formatter, with no
          context identifying the offending row or the requestId.
Evidence: The declared types assert the contract. Nothing enforces it at runtime. There is no
          presented requirement stating what this module must do with input that violates its
          contract, and per the maxim that is itself a requirement that must exist and be
          tested.
Fix:      Write the contract-violation requirement for each field, including the required
          reaction (reject the report, name the row, name the requestId). Add validation at
          the point rows enter — `Number.isSafeInteger(amountCents)` and
          `!Number.isNaN(postedAt?.getTime?.())`. Add robustness test cases: invalid Date,
          date-as-string, NaN amount, missing field, null row, empty category.
```

```
[CRITICAL] Derived requirements / data coupling — archiveName, exportCsv
Gap:      `archiveName` concatenates a caller-supplied `accountId` directly into what the
          `.csv` suffix and the name announce is a filesystem path component, with no
          sanitization or documented contract. `exportCsv` joins fields with commas and
          newlines with no quoting, no escaping, and no neutralization of leading `=`, `+`,
          `-`, or `@`.
Hazard:   An accountId of `../../etc/cron.d/x` or containing a path separator directs an
          archive write outside its intended directory. An accountId or category containing a
          comma, quote, or newline silently shifts every subsequent column, corrupting a
          financial file in a way that reconciles as plausible rather than failing. A field
          beginning with `=` becomes a live formula when the CSV is opened in a spreadsheet —
          the ordinary consumer of a file named `archive-*.csv` — which is remote code
          execution against a finance user's workstation.
Evidence: The functions are exported, so their callers are outside what I can see. That is
          the point: no documented precondition tells a caller that `accountId` must be
          pre-sanitized, so no caller can be held to it, and no reviewer of a caller can be
          expected to discover it.
Fix:      State the precondition on `accountId` as a requirement and enforce it in
          `archiveName` (allowlist pattern, reject otherwise) rather than delegating it to
          hope. Implement RFC 4180 quoting in `exportCsv` and prefix-neutralize formula
          characters. Add test cases: accountId with `/`, `..`, and a newline; a category
          containing `","`; a field beginning with `=`.
```

```
[MAJOR] Requirements are not testable / unintended function — buildReport flag precedence
Gap:      `sortDescending` has two incompatible meanings and one silent disappearance.
          With `groupByCategory && !compact`, it reverses a category-name sort. With
          `sortDescending && !groupByCategory`, it sorts by amount descending. With
          `groupByCategory && compact`, neither branch runs and the flag is silently ignored.
          No requirement states the intended precedence, so there is nothing against which to
          call any of these three behaviors correct or incorrect.
Hazard:   A caller requesting a grouped, compact, descending report receives source-order
          rows and cannot tell. A caller requesting a grouped descending report receives
          reverse-alphabetical categories with rows *within* each category also reversed
          relative to input order, which is not what either the flag name or the amount-sort
          branch implies. Wrong ordering in a financial statement is read as a factual claim
          about sequence.
Evidence: The code is the only statement of intent, and it makes three different statements.
          Per the maxim, tests derived from this code would confirm all three.
Fix:      Write the precedence as a requirement table over the five flags before touching the
          code, then make the code match it. Replace the ten positional parameters with a
          single options object so each variant is named at the call site.
```

```
[MAJOR] Isolation and coupling — RowHolder.getRows / setRows, buildReport ordering branch
Gap:      `getRows()` returns the internal array by reference and `setRows()` stores the
          caller's array without copying. `RowHolder` provides the appearance of encapsulation
          and none of the substance. In `buildReport`, when `includeZero` is true, `rows` is
          the same object as `loaded`, whose array is the exact array object returned by
          `source.query`. `rows.getRows().sort(...)` therefore sorts the data source's own
          array in place.
Hazard:   A `DataSource` that returns a cached or shared array has that cache silently
          reordered by report generation. Subsequent readers of that cache — possibly other
          tenants' requests, possibly code with a correctness dependency on insertion order —
          observe mutated data with no causal link to the report that mutated it. Worse, the
          mutation occurs only when `includeZero` is true; when false, `.filter()` produces a
          fresh array and the aliasing vanishes. The defect is conditional on a flag, which is
          how it survives testing.
Evidence: Standard `Array.prototype.sort` semantics (in place, returns the same reference)
          plus the reference-returning accessors establish this by construction. No test was
          presented that asserts the source array is unmodified.
Fix:      Copy on both boundaries (`return [...this.rows]`, `this.rows = [...rows]`) or delete
          `RowHolder` and pass `readonly Row[]`. Add a test that holds a reference to the
          array given to the loader and asserts deep equality after `buildReport` returns,
          run across the `includeZero` true and false cases.
```

```
[MAJOR] Determinism and reproducibility — regroup (localeCompare), all three date stamps
Gap:      `a.category.localeCompare(b.category)` is called with no `locales` argument, so it
          resolves against the host's default locale and the runtime's ICU build. Every date
          stamp uses `getFullYear`/`getMonth`/`getDate`, which resolve against the host's
          local timezone. Neither dependency is declared, bounded, or justified. The `locale`
          parameter threaded through four layers is not passed to the one call that would
          legitimately consume it.
Hazard:   The same input produces different output on a developer machine, a CI container,
          and a production host: different category ordering under a different ICU build or
          `LANG`, and — more seriously — a transaction posted at 23:30 UTC is dated one day
          earlier or later depending on the server's timezone. Month-end transactions land in
          the wrong reporting period. Evidence gathered in CI does not describe the artifact
          running in production, which voids the tests as evidence regardless of their content.
Fix:      Write the requirement: which timezone defines a posting date (almost certainly UTC
          or a tenant-configured zone, never the host's), and which collation defines category
          order. Use `toISOString()`-derived UTC components or an explicit zone, and pass an
          explicit locale and `sensitivity` to `localeCompare`. Add a test that runs under at
          least two `TZ` values and asserts identical output.
```

```
[MAJOR] Determinism and bounded resources — ReportLoader.load, buildReport
Gap:      No bound on the number of rows `source.query` may return, no timeout on the call,
          no error handling around it, and no bound on the size of the resulting string. The
          full result set is held as objects, then again as formatted strings, then again as a
          single joined string — roughly three concurrent copies at peak.
Hazard:   An unfiltered account, a date-range defect upstream, or a hostile request produces a
          result set that exhausts heap and takes down the process serving every other
          tenant's requests. A hung `DataSource` hangs the report path indefinitely with no
          deadline. A throwing `DataSource` propagates an unhandled exception through
          `buildReport`. A critical path whose latency and memory are governed entirely by an
          injected dependency, with no timeout and no cap, is bounded only by optimism.
Evidence: No capacity or timing requirement was presented, and none is inferable from the
          code. "It has never run out" is not available to me and would not be evidence if it
          were.
Fix:      State and justify a maximum row count and a query deadline as derived requirements,
          enforce both, and define the behavior at the bound (reject with a named error, or
          paginate — not truncate silently). Add a test at the limit and one past it.
```

```
[MAJOR] Requirements / silent failure — buildReport return value
Gap:      Three distinct outcomes collapse into two indistinguishable values. Zero rows loaded
          returns `null`. Rows loaded but all filtered out returns `""` — or, with
          `includeHeader && !compact`, a string containing only the header row. No requirement
          states what the caller is supposed to conclude from each.
Hazard:   A caller that checks only for `null` writes an empty file, or a header-only file,
          and presents it as a complete report for the period. "No transactions exist" and
          "all transactions were excluded by your filters" are materially different financial
          statements and the API cannot distinguish them.
Evidence: The `string | null` return type is the entire specification, and it is ambiguous by
          construction.
Fix:      Write the requirement for each terminal state and return a discriminated result
          (`{ status: 'no-data' | 'all-filtered' | 'ok', body? }`). Add a test for each of the
          three states, including the header-only case.
```

```
[MAJOR] Configuration management — buildReport signature, given weekly variant additions
Gap:      Ten positional parameters, five of them `boolean`. The stated change cadence is
          weekly, driven by new report variants, and this shape means each new variant adds a
          parameter and doubles the reachable configuration space, which currently stands at
          32 combinations. No presented evidence identifies which combinations are supported,
          which are meaningless, or which have ever been executed.
Hazard:   Two adjacent booleans transposed at a call site is a change TypeScript accepts
          silently and review is unlikely to catch, producing a compact report where a headed
          one was requested — or the reverse — for as long as nobody reads the output closely.
          Under weekly modification, every change potentially invalidates evidence about all
          32 states, and there is no presented basis for deciding what to re-verify.
Evidence: The signature is the evidence. The absence of a supported-combination matrix is the
          finding.
Fix:      Replace the boolean list with a named options object. Produce the truth table of
          supported combinations, mark the rest unsupported and reject them explicitly, and
          make that table the source of the decision-coverage test set. This is the change
          that makes every subsequent weekly edit reviewable.
```

```
[MAJOR] Unintended function — `locale` parameter, ReportFilter, ReportFormatter
Gap:      `locale` is accepted by `load`, `apply`, `format`, and `buildReport`, and is used by
          none of them. Amounts are formatted with `(cents / 100).toFixed(2)` — a fixed
          decimal point, no thousands separator, no currency symbol, no negative-number
          convention. Dates are formatted `YYYY-MM-DD` unconditionally. `tenantId` and
          `requestId` are likewise inert in `ReportFilter` and `ReportFormatter`.
Hazard:   The interface promises localization that does not occur. A caller passing `de-DE`
          receives `1234.50` and reasonably believes the module handled it; the report reaches
          a reader for whom `.` is a thousands separator, and `1234.50` is read as one
          thousand two hundred thirty-four point five — or, for a value like `1.500`, as
          fifteen hundred. Misreadable money. The unused `requestId` also means no correlation
          identifier is ever emitted, so a report cannot be traced back to the request that
          produced it.
Evidence: The parameters are present in four signatures and appear in no expression.
Fix:      Either implement locale-aware formatting via `Intl.NumberFormat` with an explicit
          currency (and add the requirement stating which currency `amountCents` denotes —
          currently unstated, and a report of mixed-currency rows would be silently wrong), or
          delete the parameter from every signature. Do not leave it accepted and ignored.
```

```
[MAJOR] Traceability / duplication — three copies of the date stamp; two row projections
Gap:      The identical seven-line date-stamp expression appears in `ReportFormatter.format`,
          `exportCsv`, and `archiveName`. Separately, `buildReport` projects a row as
          date/category/amount while `exportCsv` projects it as date/accountId/amount — the
          CSV omits category, the report omits accountId, and no requirement reconciles them.
Hazard:   Under weekly edits, a timezone or format correction applied to one copy and not the
          others yields an archive whose filename date disagrees with the dates inside it, or
          a CSV that disagrees with the report it was exported from. Reconciliation failures
          of this kind are typically discovered by the customer.
Evidence: Textual triplication is direct evidence. The projection mismatch is visible in the
          two `map` bodies.
Fix:      Extract one `formatStamp(d: Date): string` with a stated timezone requirement and
          call it from all three sites. Write the requirement stating what a row is in each
          output artifact and why they differ, or make them agree.
```

```
[MAJOR] Derived requirements — centsToMajorUnits, amountCents range
Gap:      `centsToMajorUnits` is exported, is called nowhere in this module, traces to no
          presented requirement, and converts an integer money value into a binary
          floating-point number. No requirement bounds `amountCents`; nothing checks
          `Number.isSafeInteger`.
Hazard:   An exported float-money primitive invites downstream accumulation — summing its
          results over many rows produces drift with no stated bound, and the drift lands in a
          total that someone reconciles against a bank statement. Above 2^53 cents, integer
          identity is lost before the division even happens. Because the function is exported,
          its callers are outside this module's review scope, so the hazard is unbounded by
          construction.
Evidence: The function body and the absence of any internal caller. Whether external callers
          aggregate its output is unknown — which is precisely why the primitive should not be
          offered without a documented contract.
Fix:      Either delete it (it traces to nothing here) or document it as
          display-only-never-summed and add the `Number.isSafeInteger` precondition. Add the
          range requirement for `amountCents` and a boundary test at the safe-integer limit.
```

```
[MINOR] Conformance / naming — regroup, the `compact` flag
Gap:      `regroup` performs no grouping: it sorts by category and returns a flat array with
          no group boundaries, headers, or subtotals. `compact` implements no compact format;
          its entire effect is to suppress grouping and the header.
Hazard:   A maintainer adding the twelfth report variant reads `groupByCategory` and
          reasonably assumes grouped output with subtotals exists, or reads `compact` and
          assumes a formatting mode exists to extend. Names that overstate behavior mislead
          exactly the reader whose change depends on understanding it — a live risk at weekly
          cadence.
Evidence: The two function bodies.
Fix:      Rename to `sortByCategory` and `suppressDecoration`, or implement what the names
          claim and write the requirement first.
```

```
[MINOR] Dead code and review cost — ReportWriter.doWrite, ReportLoader, ReportFilter, pad
Gap:      `write` exists only to call `doWrite`, which exists only to call `join`.
          `ReportLoader` and `ReportFilter` are stateless classes instantiated once at the
          point of use and discarded. `ReportFilter.apply` accepts three parameters it never
          reads. `pad` has no documented contract and misbehaves outside 0–99: negative input
          yields `-5`, and `getFullYear()` is not padded, so year 999 renders `999-01-02`.
Hazard:   None of these permits a defect on its own. Collectively they enlarge the surface a
          reviewer must read each week and create indirection that hides where behavior
          actually lives. The unused parameters also suggest that no lint rule
          (`noUnusedParameters`) is enforced, which would be a tooling finding if confirmed.
Evidence: Direct reading. The lint inference is unsubstantiated — no configuration was
          presented.
Fix:      Inline `doWrite`. Convert the stateless classes to functions. Delete unread
          parameters. Document `pad`'s domain or replace it with `padStart`.
```

```
[MINOR] Observability — requestId, whole module
Gap:      `requestId` is threaded through four signatures and never emitted anywhere. The
          module produces no log, no metric, and no audit record of report generation.
Hazard:   When a customer disputes a report's contents, there is no record of which request
          produced it, which flags were set, how many rows were loaded, or how many the filter
          removed. Every defect in this module is diagnosed by guesswork after the fact.
Evidence: The parameter exists; no emission site exists.
Fix:      Emit one structured record per report: requestId, tenantId, accountId, flag set,
          rows loaded, rows after filter, output byte length. This also gives the
          tenant-isolation check of the first finding somewhere to report violations.
```

```
[NOTE] Configuration management — no declared standard, no module contract
Gap:      No file-level documentation states what this module is for, which exported symbols
          are public API versus internal, what the trust relationship with `DataSource` is, or
          which coding standard applies. No complexity limit is declared; `buildReport` has
          seven decision points across a ten-argument signature.
Evidence: Absence in the presented source.
Fix:      Add a module contract block and adopt an enforced complexity and parameter-count
          limit so the weekly variant additions have something to push back against.
```

---

```
Substantiated:
  - The module compiles as a self-contained unit: every referenced symbol (`Row`,
    `DataSource`, `pad`, `regroup`) is declared within it.
  - `buildReport` returns `null` on an empty load, so callers cannot dereference an absent
    report. This is the one failure mode the code handles deliberately.
  - `regroup` copies before sorting (`[...rows]`), so the grouped path does not mutate its
    input. The amount-sort path does; the inconsistency is Finding 5.
  - `ReportFilter` builds a new holder from `.filter()`, so the `includeZero === false` path
    does not alias the source array.
  - `pad` is correct over its actual operating range for months (1–12) and days (1–31).
  - The aliasing, flag-precedence, `null`-versus-`""`, `localeCompare`, and timezone findings
    are established by construction from the code itself, not inferred from missing evidence.
    These are violations with evidence, not merely unsubstantiated claims.

Unsubstantiated (may well be true; nothing presented supports it):
  - That any requirement exists for any behavior in this module.
  - That any test exercises any of it, at any coverage level, in any flag combination.
  - That the `DataSource` implementations honor the `Row` types at runtime, in particular that
    `postedAt` is always a real, valid `Date`.
  - That `amountCents` is always a finite safe integer, and that all rows in one report share
    one currency.
  - That callers of `archiveName` and `exportCsv` sanitize `accountId` before passing it.
  - That the flag combinations reachable from real call sites are a subset small enough to
    have been tested.
  - That the ordering, filtering, and formatting choices here match what any consumer of these
    reports actually expects.
  - That anyone other than the author has reviewed this module against written criteria.
  - That CI and production agree on timezone and ICU build, which is a precondition for any
    test result about this module to describe the shipped artifact.

Disproven:
  - That `RowHolder` encapsulates its rows. It returns and stores live references.
  - That the `locale` parameter localizes anything. It is unread in all four signatures.
  - That `sortDescending` has one meaning. It has two, and a third case where it is ignored.
  - That `regroup` groups. It sorts.
  - That `compact` selects a compact format. No such format exists.
  - That `tenantId` provides tenant isolation within this module. It is forwarded once and
    never enforced.
  - That an empty report is always distinguishable from a fully filtered one. It is not.

Highest-leverage next steps:
1. Enforce the tenant/account invariant on returned rows and fail loudly on violation
   (Finding 1). This is the only gap here whose worst case is a disclosure rather than a
   wrong number, and it is roughly ten lines plus a test.
2. Validate `Row` fields at the `DataSource` boundary and define the required reaction to
   contract-violating input (Finding 2). This converts the module's current silent-corruption
   failure mode into a loud one, which is the single change that makes every other defect
   here discoverable in production.
3. Write the flag-precedence truth table and replace the ten positional parameters with a
   named options object (Findings 4 and 9). Do this before the next weekly variant lands; it
   is the change that stops the configuration space from doubling again and gives the test
   suite a specification to trace to.
4. Fix the determinism dependencies — explicit timezone for dates, explicit locale and
   sensitivity for collation (Finding 6). Until this is done, no test result gathered in CI is
   valid evidence about the artifact running in production, so it gates the worth of all
   testing work that follows.
5. Sanitize `accountId` in `archiveName` and implement RFC 4180 quoting plus formula-prefix
   neutralization in `exportCsv` (Finding 3).
6. Then, and only then, measure statement and decision coverage against the requirement-based
   tests, and classify every remaining gap as missing test, missing requirement, dead code, or
   deactivated code. Coverage measured before steps 1–5 would only describe the tests that
   exist to confirm the current behavior, including its mistakes.
```
