# safety-critical-certification-review.md

Fixture: `coupon_engine.py`  
Elapsed: 227s

---

# Safety Critical Certification Review — `coupon_engine.py`

```
Component:              coupon_engine.py — coupon parsing, expiry/usage authorization,
                        and discount computation. Input arrives directly from an HTTP
                        query parameter (stated in the module's own docstring).
Consequence of failure: Uncontrolled financial loss to the operator, automatable by an
                        anonymous remote party; and incorrect amounts charged to
                        customers. Not life-safety, not injury. Loss is bounded only by
                        transaction volume, and every failure mode found below is silent
                        — the system completes normally and reports success.
Assurance level applied: Moderate rigor, justified by consequence: this is an
                        authorization decision on money, reachable from untrusted input,
                        with no human in the loop. That buys: written and testable
                        requirements, bidirectional traces, requirements-based robustness
                        testing, and decision coverage with every gap resolved. It does
                        NOT buy: MC/DC across the module, independent re-implementation,
                        or formal analysis — those would be unjustified here and I do not
                        demand them. I make one exception: MC/DC on the compound guard in
                        apply_discount and on the authorization sequence in redeem, being
                        the decisions that gate the money.
Evidence available:     The source of six functions. Six test functions in the same file.
                        A verbal report that the suite passes and that the team considers
                        the component tested.
Evidence absent:        Requirements at any altitude. Any trace, forward or backward. Any
                        coverage measurement or coverage configuration. Any review record.
                        Any version identifier binding the tests to the code. Any statement
                        of the coupon_store contract. Any statement of what the software
                        must do with input it forbids. Any criticality designation
                        distinguishing this module from cosmetic code — that absence is
                        itself the first finding, and it is why the defects below were
                        allowed to ship next to tests that cannot detect them.
```

---

```
[CRITICAL] Dimension 3 (derived requirements / unintended function), redeem() +
           parse_coupon_code(), lines defining COUPON_PATTERN through redeem()
Gap:      The discount percentage is read out of the attacker-supplied string and used
          verbatim. `parse_coupon_code` extracts `percent` from group 2 of the caller's
          input; `redeem` looks the coupon up by `(campaign, token)` only, and then calls
          `apply_discount(price_cents, percent)` with the value from the URL. The stored
          coupon object is consulted for `expires_at` and `uses_remaining` and for nothing
          else. No requirement states that the percentage is authoritative from the store,
          and no code reconciles the two. This is a derived design decision — "the code
          carries its own discount" — that was never recorded, never justified, and never
          sent to anyone assessing risk.
Hazard:   A party holding any single valid coupon, or who guesses one, edits the middle
          field. `SAVE-10-ABCD` becomes `SAVE-100-ABCD` and the price becomes zero. The
          store's expiry and usage checks all pass, because they are keyed on campaign and
          token, which are unchanged. The redemption is recorded as legitimate. There is no
          log line, no exception, and no anomaly to detect after the fact: the order simply
          settles at the wrong amount. Loss scales with the attacker's willingness to
          repeat it.
Evidence: `test_redeem_does_not_explode` passes `SAVE-50-TOKEN123` and
          `test_redeem_returns_discounted_price` passes `SAVE-10-ABCD` to the *same* mock
          coupon, and both succeed. The suite therefore demonstrates the vulnerability and
          records it as correct behavior. Nothing establishes that percent was ever meant
          to be client-supplied.
Fix:      Write the requirement: "The discount percentage applied SHALL be the percentage
          stored against the coupon record retrieved from the coupon store. A percentage
          present in the submitted code SHALL be ignored, or, if present and unequal to the
          stored percentage, SHALL cause rejection with InvalidCouponError." Then take
          `percent` from `coupon`, not from `parse_coupon_code`. Add a test that submits
          `SAVE-100-ABCD` against a stored 10% coupon and asserts the result is 90% of
          price, or an InvalidCouponError — and assert on the returned value.
```

```
[CRITICAL] Dimension 4 (requirements-based testing), the three tests covering the money path
Gap:      The tests that appear to verify the discount and the redemption cannot fail.
          `test_apply_discount_reduces_price` computes `expected = apply_discount(price,
          percent)` and then asserts `apply_discount(price, percent) == expected`: it
          compares the implementation to itself and would pass if the function returned the
          price unchanged, returned zero, or returned a negative number.
          `test_redeem_returns_discounted_price` binds `result` and never examines it; its
          sole assertion is `store.find.return_value.uses_remaining == 5`, which reads back
          an attribute the test itself set on a Mock two lines earlier and which no
          production code writes. `test_redeem_does_not_explode` asserts nothing at all.
          The correct discounted values — 8500 and 4500 — appear nowhere in the file.
Hazard:   The team's stated belief that this component is tested is false, and the false
          belief is what permits the CRITICAL finding above to remain in the product. A
          suite of tautologies is worse than no suite, because no suite invites scrutiny
          and a green suite suppresses it. Any future change to `apply_discount` or
          `redeem` — including one that zeroes every price — lands green.
Evidence: The suite reportedly passes. I examined what it asserts, and the assertions are
          either self-referential or about test-owned data. This establishes that the code
          imports and runs without raising on two happy-path inputs. It establishes nothing
          about any computed value.
Fix:      Delete all three and rewrite from the requirement, not from the code. Assert
          literal expected values derived by hand from the stated rounding rule:
          `apply_discount(10000, 15) == 8500`, `redeem("SAVE-10-ABCD", 5000, store) ==
          4500`. Assert the collaborator interaction: `store.find.assert_called_once_with(
          "SAVE", "ABCD")` and `store.decrement.assert_called_once_with("SAVE", "ABCD")`.
          Institute the rule that no expected value may be produced by calling the function
          under test.
```

```
[CRITICAL] Dimension 9 (determinism and bounded resources) + Dimension 8 (coupling), redeem()
Gap:      `redeem` reads `coupon.uses_remaining`, decides, and then calls
          `coupon_store.decrement` as a separate operation. Between the read and the
          decrement there is no lock, no conditional update, no transaction, and no
          documented atomicity guarantee from the store. `decrement` is fire-and-forget:
          its return value is discarded, so a decrement that failed or that hit zero is
          indistinguishable from one that succeeded. No requirement states that a coupon's
          use count is a bound that must hold under concurrency.
Hazard:   N concurrent requests carrying the same single-use coupon all observe
          `uses_remaining == 1`, all pass the guard, and all receive the discount. The
          "single-use" property that the entire feature exists to enforce is not enforced
          at all under the one condition — simultaneous submission — that an attacker
          controls trivially and will find first. The redemption cap is therefore unbounded
          in practice while appearing bounded in code.
Evidence: The mock in both redeem tests returns a fixed `uses_remaining` that never
          changes, so no test observes the counter's behavior across calls, let alone
          across concurrent calls. Nothing establishes what the real store does.
Fix:      State the requirement: "A coupon with N uses remaining SHALL be redeemed at most
          N times in total, under any interleaving of concurrent requests." Replace the
          read-then-decrement with a single atomic conditional decrement that returns
          whether it succeeded, and drive the authorization off that return value. Add a
          concurrency test that fires K parallel redemptions of a 1-use coupon and asserts
          exactly one success. Until that exists, this bound is asserted, not demonstrated.
```

```
[MAJOR] Dimension 5 (structural coverage), whole module
Gap:      No coverage is measured, no coverage tool is configured, and no gap analysis
          exists. By inspection, every error-handling branch in the module is unexercised:
          the `raise InvalidCouponError("malformed coupon code")` in parse_coupon_code; the
          `raise InvalidCouponError("percent out of range")` in apply_discount; and all
          three rejection branches in redeem — `coupon is None`, expired, and exhausted.
          Five guards exist to prevent loss, and not one of them has ever been shown to
          fire. The compound decision `percent < 0 or percent > 100` has neither condition
          independently exercised, so MC/DC on the one decision that gates the money is
          zero.
Hazard:   Each unexercised guard is a guard that may be inverted, unreachable, or raising
          the wrong type without anyone noticing. A validation routine that has never
          rejected anything is not known to reject anything. Every one of these gaps falls
          into category 1 of the four explanations — a missing test — and none has been
          classified.
Evidence: Six test functions, all supplying well-formed inputs to a permissive mock. The
          claim "this component is tested" rests on execution of the happy path only.
Fix:      Configure coverage measurement on the delivered code path and report decision
          coverage. Then add requirements-based cases for each branch: malformed codes
          (empty, lowercase-only, wrong separator count, over-length campaign, 4-digit
          percent, 3-char token, 13-char token, embedded null, leading/trailing junk);
          `store.find` returning None; an expiry in the past; `uses_remaining` of 0 and of
          -1. Resolve every remaining uncovered line as missing test, missing requirement,
          dead, or deactivated — and record which.
```

```
[MAJOR] Dimension 4 (robustness), parse_coupon_code() tested only with valid input
Gap:      `test_parse_coupon_code_accepts_valid_codes` supplies two well-formed codes and
          stops. The function's entire reason to exist is to reject the input it forbids,
          and no test gives it anything it forbids. What this software does with hostile
          input is a requirement in its own right, and that requirement is neither written
          nor tested.
Hazard:   The parser is the trust boundary for a value arriving from an HTTP query
          parameter. If its rejection path is wrong — wrong exception type, exception
          escaping as a 500, or a pattern that admits more than intended — the failure
          surfaces first in production, on an input chosen by someone who is looking for
          it. A malformed-input crash on this path is an availability defect; a
          malformed-input *acceptance* is the financial one.
Evidence: Two positive cases. `test_normalize_code_strips_and_uppercases` does at least
          probe empty and whitespace-only strings, but only against `normalize_code`, and
          never carries them through to `parse_coupon_code`.
Fix:      Write the negative requirement — "Input not matching the coupon grammar SHALL be
          rejected with InvalidCouponError, and no other exception type SHALL escape
          parse_coupon_code" — and add a table-driven robustness case covering values just
          past every limit in the grammar: campaign of 1 and 9 characters, percent of 0
          and 4 digits, token of 3 and 13 characters, plus None, bytes, int, and a 10 MB
          string.
```

```
[MAJOR] Dimension 3 (derived requirements), ordering of decrement and validation in redeem()
Gap:      `coupon_store.decrement(campaign, token)` executes before `apply_discount`
          performs the `percent > 100` range check. The regex admits `\d{1,3}`, i.e. values
          up to 999, so the range check is genuinely reachable — `SAVE-999-ABCD` parses
          successfully, finds the coupon, passes expiry and usage checks, decrements the
          counter, and only then raises. Nothing compensates the decrement.
Hazard:   A remote party can burn down any coupon's remaining uses without ever receiving
          a discount, by submitting it repeatedly with an out-of-range percentage. Legitimate
          customers are then told the coupon is exhausted. The failure is silent from the
          operator's side: the counter simply reaches zero. This is a denial-of-discount
          primitive that costs the attacker nothing.
Evidence: The two accepted range bounds (0–100) and the grammar bound (0–999) disagree, and
          nothing records why they differ or which is authoritative. No test submits a
          percentage in the gap.
Fix:      Validate the full parsed input before any state is mutated: move the range check
          into `parse_coupon_code`, or narrow the pattern so the grammar and the range agree.
          State the requirement that no observable state change SHALL occur on a rejected
          redemption. Add the test for `SAVE-999-ABCD` asserting InvalidCouponError *and*
          `store.decrement.assert_not_called()`.
```

```
[MAJOR] Dimension 1 (requirements) + Dimension 8 (data coupling), normalize_code()
Gap:      `normalize_code` calls `.strip().upper()` on whatever it is handed. There is no
          type check and no length bound. Given `None`, a `bytes` object, or an `int` — all
          reachable from a query-string layer that may omit the parameter or supply a list
          for a repeated key — it raises `AttributeError`, not `InvalidCouponError`. No
          requirement states the accepted input type or the maximum accepted length.
Hazard:   Two distinct outcomes, both bad. An `AttributeError` escapes the module's declared
          error contract, so callers that catch `InvalidCouponError` to render "invalid
          coupon" will instead surface an unhandled server error. And an unbounded input is
          copied twice, by `strip` and by `upper`, before the anchored pattern rejects it —
          a memory amplification an attacker controls for the cost of one request.
Evidence: The normalize tests pass `""` and `"   "`, which establishes behavior for empty
          strings and nothing about non-strings. No test supplies a non-str.
Fix:      Requirement: "Input SHALL be of type str and SHALL NOT exceed N characters; any
          other input SHALL be rejected with InvalidCouponError." Justify N from the
          grammar's own maximum (8 + 1 + 3 + 1 + 12 = 25, plus a stated whitespace
          allowance) rather than picking a round number. Enforce and test at N and N+1.
```

```
[MAJOR] Dimension 12 (conformance) + Dimension 1, Unicode aliasing in normalize_code()
Gap:      `str.upper()` applies full Unicode case mapping, and `\d` in a Python `str`
          pattern matches Unicode decimal digits, not just ASCII. Neither behavior is
          stated, constrained, or tested. Consequently, inputs that are not equal as
          received become equal after normalization: `"ſave-10-abcd"` (U+017F LATIN SMALL
          LETTER LONG S) uppercases to `"SAVE-10-ABCD"`; `"ı"` (U+0131) uppercases to
          `"I"`; `"ﬀ"` expands to `"FF"`, so normalization can make a string *longer* than
          it arrived; and Arabic-Indic digits satisfy `\d{1,3}` and are accepted by `int()`.
Hazard:   Any upstream control keyed on the raw string — a rate limiter, a duplicate-
          submission check, an abuse blocklist, a log-based alert, a WAF rule — sees a
          value different from the one this module resolves to a coupon. The controls are
          bypassed while appearing to function. Separately, a length check applied upstream
          on the raw input does not bound the post-normalization length, defeating the
          bound proposed in the previous finding.
Evidence: The normalize tests exercise ASCII only. Nothing establishes the intended
          character repertoire.
Fix:      Declare the repertoire in a requirement: input SHALL consist solely of ASCII
          characters; non-ASCII SHALL be rejected before normalization. Enforce with an
          explicit ASCII check, and add `re.ASCII` to the pattern so `\d` means `[0-9]`.
          Test with `ſave-10-abcd`, `SAVE-١٠-ABCD`, and an `ﬀ`-bearing campaign.
```

```
[MAJOR] Dimension 9 (determinism), is_expired()
Gap:      `is_expired` calls `datetime.now()` — a naive, local-timezone reading of a clock
          the tests cannot control — and compares it to `coupon.expires_at`, whose type,
          timezone-awareness, and timezone are specified nowhere. Comparing a naive to an
          aware datetime raises `TypeError` in Python; comparing two naive datetimes from
          different zones silently yields the wrong answer.
Hazard:   If the store returns timezone-aware timestamps, every redemption raises TypeError
          from inside the guard — an outage, loud but uncontrolled. If it returns naive UTC
          while the server runs in a non-UTC zone, expiry shifts by the offset: coupons
          honored for hours after they expire, or rejected before, and both drift twice a
          year at DST transitions. The second mode is silent and is the more expensive one.
          A non-injectable clock also means the boundary — `expires_at == now` — can never
          be tested deterministically.
Evidence: `test_is_expired_past_date` asserts a year-2000 date is expired. That establishes
          the comparison's direction and nothing else: not the future case in isolation, not
          the boundary, not the aware/naive contract. The redeem tests hard-code year 2099,
          which will pass regardless of any timezone defect.
Fix:      Requirement: "expires_at SHALL be a timezone-aware UTC datetime; a coupon SHALL be
          expired when the current UTC instant is greater than or equal to expires_at."
          Inject the clock as a parameter defaulting to `datetime.now(timezone.utc)`. Test
          one second before, exactly at, and one second after the boundary, and test that a
          naive expires_at is rejected rather than compared.
```

```
[MAJOR] Dimension 8 (coupling), the coupon_store dependency
Gap:      `coupon_store` is an untyped, undocumented duck-typed collaborator. The module
          requires it to expose `find(campaign, token)` and `decrement(campaign, token)`,
          and requires the returned object to carry `expires_at` and `uses_remaining` of
          appropriate types — none of which is written down, and none of which is validated
          at the boundary. There is no timeout, no retry policy, and no handling for the
          store raising, hanging, or returning a malformed record.
Hazard:   The high-consequence authorization path inherits every weakness of the store. A
          record whose `uses_remaining` is `None` makes `None <= 0` raise TypeError; a
          missing attribute raises AttributeError; a hung store hangs the request thread
          with no bound. More insidiously, `Mock()` auto-creates any attribute accessed, so
          if the real store's methods were renamed to `lookup`/`consume`, every test in this
          file would still pass while production fails on first call. The tests are
          structurally incapable of detecting a broken contract.
Evidence: Both redeem tests use a bare `Mock()` whose `find` returns a `Mock` with two
          attributes set by the test. No assertion is made about how `find` or `decrement`
          was called. This establishes only that redeem calls *something*.
Fix:      Write the store contract as a Protocol or ABC and type the parameter. Use
          `Mock(spec=CouponStore)` and `Mock(spec=CouponRecord)` so misspelled or renamed
          members fail loudly. Validate `expires_at` and `uses_remaining` on receipt. State
          a timeout requirement for the store call and test store-raises and store-returns-
          garbage paths.
```

```
[MAJOR] Dimension 6 (deactivated code) + Dimension 10, tests shipped inside the module
Gap:      The six test functions and `from unittest.mock import Mock` are part of
          `coupon_engine.py` itself. The delivered artifact therefore imports the mocking
          library at module load and carries test scaffolding into production. There is no
          record of why the tests live here, and no evidence that anything strips them.
Hazard:   Test code in the delivered artifact is code that ships without being subject to
          the product's own review and coverage rules, and it is code an unrelated change
          can promote into a reachable path. It also makes coverage measurement dishonest:
          the test functions are themselves lines in the module under measurement, inflating
          any percentage reported. `unittest.mock` in the production dependency graph is a
          test hook in the shipped build.
Evidence: The file as given. Nothing establishes a packaging step that excludes them.
Fix:      Move the suite to `test_coupon_engine.py`. If there is a reason to co-locate, it
          must be recorded as a deliberate deactivation with evidence that the test symbols
          cannot be invoked in the delivered configuration.
```

```
[MAJOR] Dimension 10 (configuration management), the evidence as a whole
Gap:      Nothing binds the reported passing result to a version of this code. There is no
          version identifier on the module, no record of the Python version or `re` behavior
          the results were obtained under, no pinned toolchain, no test-run record, and no
          change history stating what was re-verified when the module last changed.
Hazard:   "The suite passes" is a claim about an unidentified artifact at an unidentified
          time. It cannot be relied on for the code actually deployed, and after any change
          nobody can say which prior evidence the change invalidated. Given that the suite
          in question is composed largely of tautologies, this compounds: an unreliable
          claim about an unidentified version.
Evidence: A verbal report of a passing suite.
Fix:      Record test results against a commit SHA and an interpreter version. Pin the
          toolchain. Require every change touching this module to state which requirements
          and which test cases it re-verifies.
```

```
[MAJOR] Dimension 1 (failure behavior), distinguishable rejection messages in redeem()
Gap:      redeem returns three distinguishable messages — "unknown coupon", "coupon
          expired", "coupon exhausted" — for three different states of a *valid* coupon
          identifier, and a fourth, "malformed coupon code", for a bad one. No requirement
          states what a rejection may disclose, and no bound exists on redemption attempts
          per client.
Hazard:   The differing responses form an oracle: a guesser learns that `SAVE-10-WXYZ`
          named a real coupon merely because the message changed from "unknown" to
          "expired". The token space is as small as 36^4 ≈ 1.7M for a 4-character token,
          which is enumerable in hours if attempts are unbounded. Whether attempts *are*
          bounded is unsubstantiated — no rate limiting is visible in this module and I have
          no evidence about upstream.
Evidence: The four message strings. No test asserts any message, so even the current
          disclosure is not pinned by the suite.
Fix:      Requirement: "All redemption rejections SHALL return a single indistinguishable
          error to the caller; the specific cause SHALL be recorded only in server-side
          logs." Establish and test an attempt bound per client. If an upstream limiter
          exists, cite it — its existence is currently an assumption.
```

```
[MINOR] Dimension 3 (derived requirements), unjustified constants throughout
Gap:      Every bound in the module was invented by the implementation and justified
          nowhere: campaign 2–8 characters, percent 1–3 digits, token 4–12 characters,
          percent range 0–100, and the choice to floor the discount. Each is a real
          requirement that can be wrong, and none was fed back to whoever owns the
          commercial risk.
Hazard:   Individually small; collectively they define what coupons can exist and how much
          money each can move. The 1–3 digit percent field is the one that already
          contradicts the 0–100 range check, producing the decrement defect above — which
          is exactly how an unrecorded local decision becomes a global failure.
Evidence: The literals in COUPON_PATTERN and in apply_discount. No rationale anywhere.
Fix:      Record each as a derived requirement with its reason, and reconcile the two
          percent bounds so a single authority defines the range.
```

```
[MINOR] Dimension 1 (testable requirements), apply_discount() specification
Gap:      The docstring says "rounding down to the nearest cent", but the implementation
          floors the *discount* — `price - (price * percent) // 100` — which rounds the
          *price paid* up. For price 999 at 10%, the discount is 99 and the price is 900,
          not 899. The docstring and the behavior describe different rules. Separately,
          nothing states the permitted domain of `price_cents`: a negative price yields a
          larger (less negative) result, and a float price silently produces a float.
Hazard:   A one-cent systematic bias in the operator's favor across all transactions is a
          consumer-pricing and accounting exposure, not merely cosmetic, and it is exactly
          the kind of discrepancy that surfaces in reconciliation months later. Negative and
          non-integer prices are undefined behavior on a money path.
Evidence: The tautological discount test cannot distinguish either rounding rule, and no
          test exercises a price where the two rules differ or a price outside the natural
          numbers.
Fix:      State the rounding rule unambiguously and in whose favor, correct the docstring or
          the code to agree, and require `price_cents` to be a non-negative int. Test the
          cases where the two rules diverge: (999, 10), (1, 50), (0, 100).
```

```
[MINOR] Dimension 7 (independence of verification), process
Gap:      Code and tests occupy the same file and were plainly produced together by one
          author. There is no review record showing what was examined against what criteria.
          The tests are not merely written by the same person — they are derived from the
          implementation's shape, which is why they assert what the code happens to do
          rather than what it ought to do.
Hazard:   This is the mechanism behind the CRITICAL findings above. The author who believed
          the percentage could come from the URL wrote tests that pass it in the URL. No
          amount of care from that author would surface the defect, because the same
          misunderstanding authored both artifacts.
Evidence: The file. No review record was offered.
Fix:      Have someone other than the author write the requirements-based cases from the
          written requirements alone, without reading this implementation. Record what the
          review examined, not merely that it approved.
```

```
[NOTE] Dimension 12 (conformance), COUPON_PATTERN anchoring
Gap:      The pattern ends in `$`, which in Python matches immediately before a trailing
          newline as well as at end of string, and the code uses `re.match` rather than
          `re.fullmatch`. `"SAVE-10-ABCD\n"` would therefore match. It does not do so today
          only because `normalize_code` strips the newline first.
Hazard:   None currently. The safety of the parser depends on an undocumented coincidence
          between two functions, so a future change to normalize_code's stripping behavior
          silently widens the accepted grammar.
Evidence: The pattern and the strip call. No test covers trailing whitespace reaching the
          pattern.
Fix:      Use `\Z` instead of `$`, or `re.fullmatch`, so the pattern is correct independently
          of its caller.
```

---

```
Substantiated:
  - The module imports and executes without raising on two well-formed inputs against a
    permissive mock. This I verified from the tests as written.
  - The discount percentage applied by redeem() is taken from caller-supplied input and is
    never compared to any stored value. This is visible directly in the data flow from
    parse_coupon_code's return through to apply_discount, and the existing tests exercise
    two different caller-supplied percentages against one identical mock coupon.
  - The percent range check (0–100) executes after coupon_store.decrement, and the grammar
    admits percentages up to 999, so the gap between the two bounds is reachable.
  - Three of the six tests contain no assertion capable of failing.
  - Five error-handling branches exist and none is exercised by any test.

Unsubstantiated (these may well be true; nothing here establishes them):
  - That the coupon store's decrement is atomic, or that redemption caps hold under
    concurrency.
  - That anything upstream bounds redemption attempts per client, or validates the coupon
    parameter's type or length before this module sees it.
  - That expires_at is UTC, timezone-aware, or a datetime at all.
  - That the rounding direction currently implemented is the one the business intends.
  - That any packaging step removes the test suite and the unittest.mock import from the
    delivered artifact.
  - That the reported passing run corresponds to the source reviewed here.
  - That apply_discount and parse_coupon_code behave correctly on any input they are
    required to reject — no such input has ever been given to them.

Disproven:
  - "This component is tested." The suite executes roughly the happy path and asserts
    almost nothing about it. Its three most important tests are tautologies, and it passes
    unchanged in the presence of the total-discount defect.
  - The docstring claim that apply_discount rounds "down to the nearest cent" — it rounds
    the discount down, which rounds the price paid up.
  - The implied claim that the coupon grammar and the accepted percent range agree — they
    do not, and the disagreement is exploitable.

Highest-leverage next steps:
  1. Take the discount percentage from the stored coupon record, not from the submitted
     code. Everything else on this list is secondary to this one change; until it lands,
     the component permits an anonymous party to set any price.
  2. Delete the three assertion-free tests and rewrite them from hand-computed expected
     values, including assert_called_once_with on both store methods. Then re-run and see
     what else turns red — the current green is carrying no information.
  3. Write the requirements. Six functions need perhaps twenty sentences covering accepted
     input type and repertoire, the grammar, the authority of the stored percentage, the
     expiry contract and its timezone, the atomicity of the usage cap, the rounding rule,
     and — separately and explicitly — the required behavior for every input the software
     forbids. Nothing further can be verified until these exist, because there is currently
     nothing to verify against.
  4. Make validation complete before any state mutation, and prove it with a test asserting
     store.decrement was not called on every rejection path.
  5. Turn on coverage measurement, then resolve each remaining gap explicitly as missing
     test, missing requirement, dead, or deactivated — and record the classification rather
     than the percentage.
```
