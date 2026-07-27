# comprehensive-testing-review.md

Fixture: `coupon_engine.py`  
Elapsed: 158s

---

# Comprehensive Testing Review — `coupon_engine.py`

---

```
[CRITICAL] Coverage depth / Independence of verification, coupon_engine.py:redeem
Issue:  The discount percentage is taken from the user-supplied string, not from the
        stored coupon. `parse_coupon_code` extracts `percent` from the HTTP-supplied
        code, `coupon_store.find(campaign, token)` looks the coupon up by campaign and
        token only, and the returned `coupon` object is never consulted for its own
        percent. Nothing cross-checks the two. No test passes a code whose percent
        differs from the stored coupon's.
Impact: A customer holding any legitimate coupon "SAVE-10-ABCD" can send
        "SAVE-100-ABCD" and receive the item for zero. The lookup succeeds, expiry and
        uses pass, `apply_discount(price, 100)` returns 0. This is silent revenue loss
        that no existing test would notice, and the suite actively obscures it because
        `test_redeem_does_not_explode` redeems a 50% code against a mock that has no
        percent at all.
Fix:    Take `percent` from `coupon.percent` and use the parsed percent only as a
        cross-check (reject with InvalidCouponError on mismatch), or drop it from the
        code format. Add tests: (a) parsed percent > stored percent is rejected;
        (b) parsed percent < stored percent is rejected; (c) the returned price is
        derived from the stored coupon when the two disagree.
```

```
[CRITICAL] Testing the tests, coupon_engine.py:test_apply_discount_reduces_price
Issue:  The assertion cannot fail. `expected = apply_discount(price, percent)` then
        `assert apply_discount(price, percent) == expected` compares the function to
        itself. It would pass if `apply_discount` returned `price_cents` unchanged,
        returned `0`, or returned the price *increased* by the percentage.
Impact: The only test of the arithmetic that computes money verifies nothing. Every
        mutation of the discount formula — `+` for `-`, `*` for `//`, `100` for `10`,
        dropping the subtraction entirely — leaves the suite green.
Fix:    Replace with hand-computed literals reasoned from the contract, not from
        observed output: `apply_discount(10000, 15) == 8500`, `apply_discount(999, 10)
        == 900` (discount 99.9 floors to 99, so the *price* rounds up),
        `apply_discount(100, 0) == 100`, `apply_discount(100, 100) == 0`,
        `apply_discount(0, 50) == 0`, `apply_discount(1, 50) == 1`. Then hand-mutate the
        formula and confirm each new case turns red.
```

```
[CRITICAL] Testing the tests, coupon_engine.py:test_redeem_returns_discounted_price
Issue:  The test binds `result` and never asserts on it. Its single assertion,
        `store.find.return_value.uses_remaining == 5`, checks a value the test itself
        set on a Mock and that `redeem` never writes to — `redeem` calls
        `coupon_store.decrement(...)`, which on a Mock is a no-op. The assertion is a
        restatement of the test's own setup.
Impact: The named behaviour — "returns discounted price" — is unverified. `redeem`
        could return `None`, the undiscounted price, or a negative number and this test
        passes. Combined with the tautology above, no test in the suite would fail if
        the entire discount pipeline were broken.
Fix:    `assert result == 4500` for a 10% code on 5000 cents, plus
        `store.find.assert_called_once_with("SAVE", "ABCD")` and
        `store.decrement.assert_called_once_with("SAVE", "ABCD")`. The argument
        assertions matter: today, swapping `find(campaign, token)` to
        `find(token, campaign)` is invisible to every test.
```

```
[CRITICAL] Failure paths and fault injection, coupon_engine.py:redeem
Issue:  `coupon_store.decrement(campaign, token)` is executed before
        `apply_discount(price_cents, percent)`, which can raise `InvalidCouponError`
        for `percent > 100`. That is reachable from untrusted input: the regex accepts
        `(\d{1,3})`, i.e. 0–999, while `apply_discount` rejects anything above 100.
        There is no try/except, no rollback, and no test that submits a code such as
        "SAVE-500-ABCD".
Impact: A request with an out-of-range percent burns one redemption from a valid
        coupon and returns an error. Repeating it exhausts the coupon entirely — a
        remote, unauthenticated way to destroy every coupon in a campaign whose tokens
        are known or guessable. State is half-applied and never repaired.
Fix:    Validate `percent` immediately after parsing, before any store mutation, and
        reconcile the two ranges (regex `\d{1,3}` vs. the 0–100 check) so no value can
        pass one and fail the other. Add tests: "SAVE-500-ABCD" raises *and*
        `store.decrement.assert_not_called()`; and a fault-injection test where
        `store.decrement` itself raises, asserting no discount is returned and no
        partial state is observable.
```

```
[MAJOR] Testability as a design objective, coupon_engine.py:is_expired
Issue:  `datetime.now()` is read at the point of use with no injectable clock, and it
        is naive. `redeem` has no way to accept a time. The tests work around this by
        hard-coding `datetime(2099, 1, 1)` as "far future".
Impact: Three consequences. (1) The false branch of `is_expired` (not expired) is only
        ever exercised incidentally, and boundary behaviour — expiry exactly equal to
        now, one microsecond either side — cannot be tested at all. (2) The suite is a
        time bomb: it changes meaning as the clock advances and fails outright in 2099.
        (3) If any caller stores a timezone-aware `expires_at`, the naive comparison
        raises `TypeError` out of `redeem`, not `InvalidCouponError` — an unhandled
        500 rather than a rejected coupon. Nothing tests aware datetimes.
Fix:    Add a `now` parameter (defaulting to a module-level clock function) threaded
        from `redeem`, and test expiry at `now - 1µs`, exactly `now`, and `now + 1µs`
        with a fixed injected instant. Separately, decide and document naive-vs-aware,
        and add a test asserting an aware `expires_at` produces `InvalidCouponError`
        or is handled correctly rather than crashing.
```

```
[MAJOR] Failure paths and fault injection, coupon_engine.py:redeem, parse_coupon_code,
        apply_discount
Issue:  Every error branch in the module is checked in code and produced by no test.
        Untested: `parse_coupon_code` raising on a malformed code; `find` returning
        `None` ("unknown coupon"); `is_expired` returning True inside `redeem`
        ("coupon expired"); `uses_remaining <= 0` ("coupon exhausted"); `apply_discount`
        rejecting an out-of-range percent. Five of the module's six failure exits have
        zero coverage.
Impact: The guard clauses are unverified. Inverting `if coupon is None` to
        `if coupon is not None`, changing `<= 0` to `< 0` (allowing one redemption past
        exhaustion), or reversing `is_expired`'s comparison all leave the suite green.
        The `<= 0` boundary in particular is exactly where an off-by-one silently
        grants free redemptions.
Fix:    One test per exit, each asserting both the exception type/message and that
        `store.decrement` was not called: malformed code; `find` returns None; expired
        coupon; `uses_remaining` of 0 and of -1; and `uses_remaining` of exactly 1
        succeeding (the boundary on the passing side).
```

```
[MAJOR] Fuzzing and adversarial input, coupon_engine.py:COUPON_PATTERN,
        parse_coupon_code
Issue:  This is a parser of input that arrives "directly from an HTTP query parameter",
        and its entire test corpus is two hand-written valid strings. There is no
        generative testing, and two concrete normalization defects follow from that.
        (1) `\d` on a `str` pattern is Unicode-aware, so "SAVE-٣٥-ABCD" (Arabic-Indic
        digits) matches and `int()` yields 35, while `[A-Z]` and `[A-Z0-9]` are ASCII —
        the code is accepted through a mixed-alphabet path no ASCII-oriented upstream
        filter, log, or rate-limiter will have seen in the same form. (2) `.upper()`
        performs Unicode case mapping, so "ſave-10-abcd" (U+017F) normalizes to
        "SAVE-10-ABCD", and the ligature "ﬁ" expands to "FI" — distinct raw inputs
        collapse onto the same coupon, defeating any dedup or abuse counter keyed on
        the raw string.
Impact: Undetected: alternate encodings of the same coupon bypass per-code abuse
        controls, and log entries cannot be correlated with redemptions. Also
        untested: `parse_coupon_code(None)` and any non-`str` raise `AttributeError`
        from `normalize_code`, not `InvalidCouponError`, so a missing query parameter
        crashes the handler instead of being rejected.
Fix:    Use `[0-9]` (or compile with `re.ASCII`), reject any input containing
        non-ASCII before normalizing, and use `\Z` rather than `$`. Add a
        property-based test asserting `parse_coupon_code` either returns a tuple whose
        parts re-serialize to the normalized input or raises `InvalidCouponError` —
        never any other exception — over generated bytes, Unicode strings, `None`, and
        oversized inputs. Every case found must land in a permanent seeded regression
        list.
```

```
[MAJOR] Independence of verification, coupon_engine.py:test_redeem_returns_discounted_price,
        test_redeem_does_not_explode
Issue:  Both redeem tests are built on bare `Mock()` objects with auto-created
        attributes. A `Mock` answers any attribute and any call signature, so the
        "coupon" in these tests satisfies every contract by construction. The tests
        encode the same mental model as the implementation and can only confirm it.
Impact: Renaming `uses_remaining` to `uses_left` in `redeem`, swapping `find`'s
        argument order, calling `decrement` twice, or calling a method that does not
        exist on the real store — all pass. The tests verify the mock, not the code.
        There is also no test against a real (or simple in-memory) store, so nothing
        checks that the production store's interface matches what `redeem` calls.
Fix:    Replace the mocks with a small hand-written in-memory store (a dict plus a
        real `Coupon` dataclass with an explicit `percent` field) whose `decrement`
        actually mutates state, and assert on the observable end state:
        `store.get(...).uses_remaining == 4` after one successful redemption. Use
        `Mock(spec=...)` only where an interception point is genuinely needed. Add a
        metamorphic check: redeeming N times succeeds exactly `uses_remaining` times
        and fails thereafter.
```

```
[MAJOR] Failure paths and fault injection, coupon_engine.py:redeem
Issue:  `redeem` performs check-then-act: it reads `coupon.uses_remaining`, then calls
        `coupon_store.decrement` as a separate unconditional operation. There is no
        conditional/atomic decrement, no returned count checked, and no test that
        exercises interleaving.
Impact: Two concurrent requests for a coupon with `uses_remaining == 1` both observe 1,
        both decrement, and both receive the discount — the coupon is over-redeemed and
        the stored count goes negative. This is the classic production incident for
        this exact shape of code and nothing in the suite would surface it.
Fix:    Make `decrement` a conditional atomic operation that returns whether it
        succeeded, and treat a false return as "coupon exhausted". Add a test whose
        store fixture simulates a lost update (decrement returns failure because
        another actor consumed the last use) and asserts the discount is refused.
```

```
[MAJOR] Test what you ship, coupon_engine.py (module scope)
Issue:  The test suite lives inside the production module, so `from unittest.mock
        import Mock` executes on every production import and the `test_*` functions are
        part of the shipped, importable public surface.
Impact: Test-only machinery is provably *not* disabled in production; a caller doing
        `from coupon_engine import *` pulls in test functions, and the payment path
        carries a test-framework import. There is also no evidence of any verification
        beyond behaviour: no static analysis, no type checking, no test of the packaged
        artifact, and no type annotations on money-handling functions.
Fix:    Move the tests to a separate module that is excluded from the deployed package.
        Add type annotations and a type checker to the pipeline — `price_cents: int`
        would catch the float defect noted below at the boundary rather than in a
        ledger.
```

```
[MINOR] Invariants stated as executable checks, coupon_engine.py:apply_discount, redeem
Issue:  `apply_discount` validates `percent` but places no constraint on `price_cents`.
        A negative price yields a nonsense result, and a float (`19.99`) silently
        propagates: `19.99 - (19.99 * 10) // 100 == 18.99`, a float amount of money
        flowing onward. No invariant asserts the result satisfies
        `0 <= result <= price_cents`. Nothing enforces the docstring's implicit
        contract that `price_cents` is a non-negative integer.
Impact: Currency represented as a float, or a negative total, escapes into whatever
        consumes `redeem`'s return value with no test and no check to stop it.
Fix:    Assert `isinstance(price_cents, int) and price_cents >= 0` on entry (an
        internal invariant, distinct from the untrusted-input validation of `percent`),
        and assert `0 <= result <= price_cents` on exit. Add tests for negative and
        float inputs. Keep the untrusted-input validation of `percent` as a raised
        error, never as a disable-able assertion.
```

```
[MINOR] Coverage depth, coupon_engine.py:COUPON_PATTERN
Issue:  Boundary values of the grammar are entirely untested. Untested on the accepting
        side: 2- and 8-character campaigns, 4- and 12-character tokens, 1- and
        3-digit percents. Untested on the rejecting side: 1- and 9-character campaigns,
        3- and 13-character tokens, empty string, missing separators, lowercase-only
        input reaching the pattern, and leading-zero percents ("SAVE-007-ABCD", which
        parses to 7 and produces a second distinct code for the same coupon).
Impact: Every quantifier bound in the regex could be off by one in either direction and
        the suite would not notice — either silently rejecting valid campaign codes or
        silently widening the accepted alphabet.
Fix:    A table-driven test with the six accepting boundary strings and the matching
        rejecting strings one character either side of each bound, plus a case pinning
        the leading-zero behaviour so it is a decision rather than an accident.
```

```
[MINOR] Testing the tests, coupon_engine.py:test_redeem_does_not_explode
Issue:  The test has no assertions; it verifies only that no exception escaped. Its
        name states its own weakness.
Impact: `redeem` could return the undiscounted price, decrement the wrong coupon, or
        decrement three times, and this test still passes. It contributes coverage
        numbers and no verification.
Fix:    Either delete it or give it a purpose — this is the natural home for the
        percent-mismatch case in the first finding: a 50% code against a stored 10%
        coupon must raise.
```

```
[MINOR] Coverage depth, coupon_engine.py:apply_discount
Issue:  `if percent < 0 or percent > 100` is a compound condition whose operands are
        never independently exercised — neither side is ever taken. `percent < 0` is in
        fact unreachable through `redeem`, because the regex cannot produce a negative,
        but this is neither documented nor asserted.
Impact: The lower bound may be dead code protecting against nothing, or it may be the
        only guard for a direct caller of `apply_discount`. Nobody can tell which, and
        no test distinguishes them.
Fix:    One test for `percent = -1` and one for `percent = 101`, each raising, plus 0
        and 100 passing. If the negative branch is genuinely unreachable from the
        public path, mark it as such with a comment explaining why.
```

```
[NOTE] Comments and documentation, coupon_engine.py:apply_discount, redeem
Issue:  `apply_discount`'s docstring says "rounding down to the nearest cent"; the code
        rounds the *discount* down, which rounds the *price paid* up — the customer
        always pays the extra partial cent. The stated behaviour and the actual
        behaviour are opposite in effect, and the choice has no rationale recorded.
        `redeem`'s docstring says "Look a coupon up, check it, and return the
        discounted price" without mentioning that it mutates persistent state or which
        exceptions it raises. The `100` cap in `apply_discount` has no derivation — is
        100% a deliberate policy limit, or an untested accident?
Impact: A future reader "fixing" the rounding to favour the customer, or reordering
        `redeem`'s body, has no way to know either is load-bearing. The rounding
        direction is a finance decision with no test pinning it.
Fix:    State the rounding direction in terms of what the customer pays, with the
        reason. Document `redeem`'s side effect and its full exception contract. Add a
        rounding test with a price whose discount is fractional (`apply_discount(999,
        10) == 900`) so the direction is pinned.
```

**Well handled:** `normalize_code` is pure and deterministic, and
`test_normalize_code_strips_and_uppercases` is the one test in the file with real,
independently-derived assertions, including the empty and whitespace-only boundaries.

---

```
Verdict: This code cannot be trusted, and the suite that reports it as tested is the
more serious problem of the two. Of six tests, one is a tautology comparing a function
to itself, one asserts on data the test constructed and the code never touches, one has
no assertions at all, and two more depend on a hard-coded year-2099 date. Break the
discount formula, invert any guard clause, swap the store's arguments, or rename the
field `redeem` reads, and every test still passes — so the suite provides no signal
about the code, only about itself. Behind that, the module has a live discount-fraud
defect: the percentage is taken from the attacker-controlled string while the coupon is
looked up by campaign and token alone, so any valid coupon can be rewritten to 100% off.
Alongside it sit a coupon-destruction path (decrement before the percent range check),
an unseamed clock, an over-redemption race, five untested error exits, and a parser of
untrusted HTTP input tested with two hand-written valid strings. The passing status of
this suite is actively misleading and should be treated as a defect in its own right.

Highest-leverage next steps:
1. Fix the percent-source defect: derive the discount from the stored coupon, treat the
   parsed percent as a cross-check only, and add the mismatch test. Nothing else matters
   while an unauthenticated request can set its own discount.
2. Rewrite the three non-assertions — hand-computed values for apply_discount, an
   assertion on redeem's return value plus assert_called_once_with on find and
   decrement — then hand-mutate the discount formula and each guard clause and confirm
   something turns red. Until this is done, no other test added here can be trusted to
   fail.
3. Move the percent range check ahead of coupon_store.decrement, and add a test
   asserting decrement is not called for "SAVE-500-ABCD".
4. Inject the clock as a parameter through redeem, delete the 2099 literals, and test
   expiry at, just before, and just after the injected instant.
5. Add the five missing error-exit tests (malformed, unknown, expired, exhausted at 0
   and -1, plus success at exactly 1), each also asserting no state was mutated.
6. Add property-based testing to parse_coupon_code asserting it only ever returns a
   valid tuple or raises InvalidCouponError, and fix `\d` to `[0-9]` and the
   `.upper()` Unicode collisions the first generated cases will expose.
```
