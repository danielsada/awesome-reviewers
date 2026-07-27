# Comprehensive Testing Review — `coupon_engine.py`

---

```
[CRITICAL] 6. Testing the tests, coupon_engine.py:test_apply_discount_reduces_price
Issue:  The expected value is produced by calling the function under test:
        `expected = apply_discount(price, percent)`, then the assertion re-calls it and
        compares. The assertion is `f(x) == f(x)`. It cannot fail for any implementation
        that is deterministic, including `return 0`, `return price_cents`, or one that
        adds the discount instead of subtracting it.
Impact: The only test of the money-computing function verifies nothing. A sign flip,
        a `//100` -> `//10` typo, or an off-by-one in rounding ships green. This is the
        entire evidence that discounts are computed correctly.
Fix:    Assert against independently derived constants, not against the function:
          assert apply_discount(10000, 15) == 8500
          assert apply_discount(999, 15) == 850    # 999*15//100 == 149 -> 850
          assert apply_discount(1, 50) == 1        # discount floors to 0
          assert apply_discount(100, 0) == 100
          assert apply_discount(100, 100) == 0
          assert apply_discount(0, 50) == 0
        Then verify the test can fail: change `-` to `+` in `apply_discount` and confirm
        it turns red before landing it.
```

```
[CRITICAL] 6. Testing the tests, coupon_engine.py:test_redeem_returns_discounted_price
Issue:  `result` is bound and never asserted on. The single assertion is
        `store.find.return_value.uses_remaining == 5` — an attribute the test itself set
        on a Mock two lines earlier, which no production code writes to (`decrement` is a
        Mock stub). It asserts that the test's own literal equals itself.
Impact: `redeem` could return `None`, the undiscounted price, or a negative number and
        this test passes. Combined with the finding above, there is no assertion anywhere
        in the suite on the value `redeem` returns — the module's entire purpose is
        unverified. This meets the definition of "the tests would not fail if the core
        logic were broken."
Fix:    Assert the contract:
          assert redeem("SAVE-10-ABCD", 5000, store) == 4500
          store.find.assert_called_once_with("SAVE", "ABCD")
          store.decrement.assert_called_once_with("SAVE", "ABCD")
        Note that `find`/`decrement` are currently never checked for being called with the
        *parsed* campaign and token — a swap of the two arguments is invisible today.
```

```
[CRITICAL] 3. Failure paths, coupon_engine.py:redeem
Issue:  Three of `redeem`'s four error branches — `coupon is None` ("unknown coupon"),
        `is_expired(...)` ("coupon expired"), `uses_remaining <= 0` ("coupon exhausted") —
        have no test. Neither does `parse_coupon_code`'s `raise InvalidCouponError`, nor
        `apply_discount`'s range guard. Every test in the suite drives the same happy path
        with different data; not one error return produced by this module is ever produced
        in a test.
Impact: These are the paths that carry the money. If `uses_remaining <= 0` were written
        `< 0`, coupons would be redeemable forever and nothing turns red. If the `coupon is
        None` check were dropped, an unknown code would raise `AttributeError` (a 500, not
        a 400) and nothing turns red. Revenue loss and unbounded coupon reuse go undetected.
Fix:    Add one test per branch, asserting both the exception type and the message, and
        asserting the state left behind:
          - find returns None -> InvalidCouponError("unknown coupon"), and
            store.decrement.assert_not_called()
          - expires_at in the past -> "coupon expired", decrement not called
          - uses_remaining == 0 and == -1 -> "coupon exhausted", decrement not called
          - "not-a-coupon", "", "save-10-abcd " variants -> "malformed coupon code",
            store.find.assert_not_called()
        The `assert_not_called()` half matters as much as the exception: it is what proves
        no coupon was consumed on a rejected redemption.
```

```
[CRITICAL] 3. Failure paths, coupon_engine.py:redeem (ordering of decrement vs. validation)
Issue:  `COUPON_PATTERN` accepts `(\d{1,3})`, i.e. 0–999, but `apply_discount` rejects
        anything above 100. `redeem` calls `coupon_store.decrement(campaign, token)`
        *before* `apply_discount`. So `redeem("SAVE-999-ABCD", ...)` — an attacker-supplied
        string — passes parsing, finds a live coupon, decrements its remaining uses, and
        only then raises `InvalidCouponError`. There is no rollback, no try/finally, and
        no test. The same window applies to any exception raised after the decrement.
Impact: Silent state corruption on an untrusted input path: the caller sees an error and
        charges full price, while the coupon's use count has been permanently burned. An
        attacker can exhaust every coupon in a campaign by replaying codes with a
        3-digit percent, and the failure is invisible because the request "correctly"
        errored. Repeatable with a single crafted query parameter.
Fix:    Validate before mutating. Move the range check ahead of the decrement — either
        tighten the regex to `(\d{1,2}|100)` *and* keep the guard, or hoist an explicit
        `if not 0 <= percent <= 100: raise InvalidCouponError(...)` above the
        `coupon_store.decrement` call. Then add:
          - test that "SAVE-999-ABCD" raises and `store.decrement.assert_not_called()`
          - test that when `store.decrement` itself raises, `redeem` propagates and leaves
            no partially applied state (inject `store.decrement.side_effect = IOError`)
```

---

```
[MAJOR] 1. Testability as a design objective, coupon_engine.py:is_expired
Issue:  `datetime.now()` is read directly at the point of use, with no injected clock, no
        default parameter, and no seam. The function is also non-deterministic by
        construction. The suite works around this by hard-coding `datetime(2099, 1, 1)`
        as "the future" and `datetime(2000, 1, 1)` as "the past".
Impact: The expiry boundary — the only interesting behavior — cannot be tested at all:
        expires_at exactly equal to now, one microsecond before, one microsecond after.
        `<` vs `<=` is unverifiable. Separately, `datetime.now()` is naive *local* time:
        coupons expire at a different real instant depending on server timezone, and shift
        by an hour across DST. And if `coupon.expires_at` is timezone-aware (which any
        real database driver may return), the comparison raises
        `TypeError: can't compare offset-naive and offset-aware datetimes`, which escapes
        `redeem` as an unhandled 500 rather than an `InvalidCouponError`. None of this is
        reachable from a test, and the 2099 literal means the suite's own behavior changes
        in 2099.
Fix:    Inject the clock and standardize on UTC:
          def is_expired(expires_at, now=None):
              now = now or datetime.now(timezone.utc)
              return expires_at < now
        Thread it through `redeem(raw_code, price_cents, coupon_store, now=None)`. Then
        test: expires_at == now (assert the intended inclusive/exclusive choice),
        now - 1us, now + 1us. Add a test that a tz-aware `expires_at` is handled
        deterministically rather than raising TypeError.
```

```
[MAJOR] 7. Fuzzing and adversarial input, coupon_engine.py:parse_coupon_code
Issue:  The docstring states plainly that "the input arrives directly from an HTTP query
        parameter", and the entire test evidence for this parser is two hand-written valid
        examples. There is no generative testing, no invalid-input test of any kind, and
        no length bound on the input before `.strip().upper()` and the regex run over it.
        Two concrete correctness holes follow from the pattern itself:
        (a) `\d` in Python is Unicode-wide by default. `"SAVE-١٠-ABCD"` (Arabic-Indic
            digits) matches, and `int()` accepts it, yielding 10. Any upstream ASCII-based
            filter, log-based rate limiter, or dedup key is bypassed by a code that this
            parser nonetheless resolves to a real discount.
        (b) `str.upper()` is not a 1:1 mapping. `"ſave-10-abcd"` (U+017F) upper-cases to
            `"SAVE-10-ABCD"`; `"ﬀ"` expands to `"FF"`, changing the string's length and
            therefore which `{2,8}`/`{4,12}` bounds it satisfies. Distinct raw inputs alias
            onto the same coupon.
Impact: A parser of untrusted input whose only verification is that two good strings parse.
        Every rejection path, every alias, and every length boundary is unexercised — and
        as shown in the finding above, a parse that is too permissive is what feeds the
        decrement-before-validation bug.
Fix:    Compile with `re.ASCII` (or write `[0-9]` explicitly) and decide deliberately
        whether Unicode case-folding aliases are acceptable; document the decision.
        Reject inputs over a stated maximum length before normalizing. Add a
        `hypothesis`-driven (or `atheris` coverage-guided) property test asserting that
        `parse_coupon_code` on arbitrary text either returns a tuple satisfying
        `0 <= percent <= 999` and `campaign.isascii()`, or raises `InvalidCouponError` —
        never any other exception. Add a round-trip property: for any parsed
        `(c, p, t)`, `parse_coupon_code(f"{c}-{p}-{t}")` returns the same triple. Commit
        every discovered input to a permanent, seeded regression corpus.
```

```
[MAJOR] 3. Failure paths, coupon_engine.py:redeem (check-then-act on uses_remaining)
Issue:  `redeem` reads `coupon.uses_remaining` from a snapshot returned by `find`, then
        calls `decrement` as a separate operation. The window between them is unguarded,
        the return value of `decrement` is discarded, and there is no adversarial test for
        concurrency, cancellation, or a `decrement` that fails or reports "already zero".
Impact: Two concurrent redemptions of a one-use coupon both observe `uses_remaining == 1`
        and both decrement — the coupon is used twice and the count goes negative. Nothing
        in the code or the tests would notice; the `<= 0` guard is checked against stale
        data. If `decrement` returns a boolean "did I actually decrement", that signal is
        thrown away.
Fix:    Make the decrement conditional and atomic in the store (compare-and-swap /
        `UPDATE ... WHERE uses_remaining > 0` returning rows-affected) and have `redeem`
        treat a zero-rows result as "coupon exhausted". Test it with a fake store whose
        `decrement` returns False, and with one whose `find` is called twice before either
        `decrement` lands. Assert `uses_remaining` never goes negative — this belongs as
        an executable invariant too (see below).
```

```
[MAJOR] 5. Independence of verification, coupon_engine.py:test_redeem_* (bare Mock store)
Issue:  `coupon_store` is a bare `Mock()` with no `spec`/`autospec`, and the coupon object
        is a bare `Mock(expires_at=..., uses_remaining=...)`. A bare Mock answers any
        attribute and any method with a new Mock. The tests therefore verify the mock,
        not the contract: if `redeem` were changed to call `coupon_store.lookup(...)` or
        read `coupon.uses_left`, the mock would happily supply a value and the "passing"
        test would be exercising a store interface that does not exist in production.
Impact: The tests share the implementation's assumptions about the store so completely
        that they can only confirm them. There is no integration-level check that the real
        store implements `find(campaign, token)` and `decrement(campaign, token)` with the
        expected argument order or return conventions — the exact interface where the
        TOCTOU fix above must land.
Fix:    Use `create_autospec(CouponStore, spec_set=True)` against a declared interface, so
        a typo or signature drift fails the test. Better, add a small in-memory fake store
        implementing real semantics (a dict, with `decrement` actually mutating and
        refusing to go below zero) and run the `redeem` suite against it. Keep one
        contract-test suite that runs identically against the fake and the real store.
```

```
[MAJOR] 8. Test what you ship, coupon_engine.py (module structure)
Issue:  The test suite and `from unittest.mock import Mock` live inside the production
        module. `unittest.mock` is imported at production import time, and six `test_*`
        functions are exported from the deployable namespace.
Impact: Test-only affordances are provably *not* disabled in production — they are
        importable and callable there. Any caller can invoke `test_redeem_does_not_explode`
        in a live process. It also guarantees the test collector's view and the shipped
        artifact are the same file, which sounds good but means there is no verification
        of the *packaged* module in isolation, and `unittest.mock` becomes a runtime
        dependency of a billing path.
Fix:    Move the tests to `tests/test_coupon_engine.py`, importing the module under test
        by its public name. Verify the shipped artifact imports without `unittest.mock`
        present.
```

```
[MAJOR] 2. Coverage depth, coupon_engine.py:apply_discount / COUPON_PATTERN
Issue:  No boundary value is deliberately forced anywhere in the suite. The regex bounds
        `{2,8}`, `{1,3}`, `{4,12}` are exercised only by "SAVE"/"SUMMER" (4 and 6),
        "10"/"25" (2 digits), "ABCD"/"XYZ123" (4 and 6). No test sits on either side of
        any bound. `apply_discount` is called with exactly one input pair, and its
        compound guard `percent < 0 or percent > 100` is never taken — neither operand,
        in neither direction.
Impact: A regex edit from `{2,8}` to `{2,7}` (rejecting "CAMPAIGN") or from `{4,12}` to
        `{4,11}` passes the suite. Widening `percent > 100` to `percent > 1000` passes
        the suite. Truncation and off-by-one in the accepted code space are invisible.
Fix:    Table-driven boundary tests. Accept: campaign of 2 and 8 chars, token of 4 and 12,
        percent "0", "00", "100". Reject: campaign of 1 and 9, token of 3 and 13, percent
        "1000", empty string, missing separators, extra separators, embedded "\n" (note
        `$` matches before a trailing newline — assert the intended behavior explicitly).
        For `apply_discount`, exercise each operand of the guard independently: -1 and 101
        must raise, 0 and 100 must not.
```

---

```
[MINOR] 4. Invariants as executable checks, coupon_engine.py:apply_discount / redeem
Issue:  The module contains no runtime invariant checks, and `price_cents` is never
        validated or documented. `apply_discount(-1000, 50)` returns -500: Python's floor
        division rounds toward negative infinity, so `(-1000 * 50) // 100 == -500` and the
        "discount" *raises* the value. A float `price_cents` silently produces a float
        result via `//`. `True` is accepted as a percent (`0 <= True <= 100`).
        Separately, `InvalidCouponError` is raised both for untrusted-input rejection
        (malformed code) and for what is really an internal range violation
        (percent out of range after a successful parse) — two different categories of
        check sharing one channel.
Impact: A negative or non-integer price from an upstream bug propagates into a monetary
        result instead of failing loudly at the boundary. The assumption "price_cents is
        a non-negative int" exists only in the parameter's name.
Fix:    Add executable checks that document the assumptions and can fire:
          assert isinstance(price_cents, int) and price_cents >= 0, price_cents
          assert 0 <= result <= price_cents          # discount never increases the price
        Keep these separate from input validation: untrusted-input rejection stays as a
        returned/raised `InvalidCouponError` that is always active; internal invariants
        may be `assert`. Add tests that trip each check if the surrounding logic regresses.
        Also add the store-side invariant `uses_remaining >= 0` after any decrement.
```

```
[MINOR] 3. Failure paths, coupon_engine.py:normalize_code
Issue:  `normalize_code(None)` raises `AttributeError: 'NoneType' object has no attribute
        'strip'`, as does any non-string. This is the first thing `redeem` does with data
        described as coming straight from an HTTP query parameter, where a missing or
        repeated parameter routinely yields `None` or a list. The tests cover `""` and
        `"   "` but never a non-string.
Impact: A missing `?coupon=` becomes an unhandled `AttributeError` — a 500 and an alert
        — where the caller almost certainly wants `InvalidCouponError` and a 400.
Fix:    Reject non-`str` input explicitly in `parse_coupon_code` with
        `InvalidCouponError("malformed coupon code")`, and test `None`, `b"SAVE-10-ABCD"`,
        `["SAVE-10-ABCD"]`, and `12345`.
```

```
[MINOR] 5. Independence of verification, coupon_engine.py (no property or metamorphic checks)
Issue:  Every assertion in the suite is a single hand-picked example, and the arithmetic
        has properties that are cheap to state and would catch whole classes of defect.
Impact: Rounding direction, monotonicity, and the identity/absorbing cases are only ever
        checked (if at all) at one point.
Fix:    Add properties over generated `(price_cents, percent)`:
          - `apply_discount(p, 0) == p`
          - `apply_discount(p, 100) == 0`
          - `0 <= apply_discount(p, pct) <= p`
          - monotonic: `pct1 <= pct2` implies `apply_discount(p, pct1) >= apply_discount(p, pct2)`
          - differential oracle: compare against an obviously-correct
            `p - int(Decimal(p) * Decimal(pct) / 100)` reference and assert the
            documented rounding rule holds at every disagreement point.
```

---

```
[NOTE] 9. Comments and documentation, coupon_engine.py:apply_discount, redeem, COUPON_PATTERN
Issue:  `apply_discount`'s docstring says "rounding down to the nearest cent", but the
        floor is applied to the *discount*, which rounds the customer's price *up*
        (`apply_discount(999, 15) == 850`, not 849). The prose and the code describe
        opposite behaviors, and the direction matters for revenue reconciliation.
        `redeem`'s docstring — "Look a coupon up, check it, and return the discounted
        price" — omits that it mutates persistent state via `decrement`, omits which
        exceptions it raises, and omits whether the decrement is rolled back on later
        failure (it isn't). The `{2,8}` / `{1,3}` / `{4,12}` bounds and the choice to
        allow 3-digit percents have no derivation or rationale anywhere.
Impact: A future reader implementing a refund or a "reverse a redemption" flow has no
        written statement of the rounding convention or of `redeem`'s side effects, and
        will reasonably assume the docstrings are accurate.
Fix:    State the rounding rule in terms of the final price and give the worked example.
        Document `redeem`'s side effect, its exceptions, and its (current lack of)
        atomicity guarantee. Add one line explaining where the length bounds come from.
```

---

**Well-handled dimensions:** none of the ten are adequately covered. Dimension 10 (machine-generated / copied code) surfaces no specific finding — there is no evidence of a symptom-suppressing fix or an invented algorithm here; the defects are ordinary omissions.

---

```
Verdict: This code cannot be trusted, and the passing test suite is actively misleading
rather than merely thin. Three of the six tests contain assertions that are structurally
incapable of failing — one compares the function under test to itself, one asserts on a
literal the test set on a mock moments earlier, and one has no assertion at all — so the
suite's green status is not evidence about the implementation. No test asserts the value
`redeem` returns; no test produces any of the five error paths the module defines; the
untrusted-input parser is verified by two valid examples. Behind that absence sits at least
one real, exploitable defect: because the regex admits a 3-digit percent while
`apply_discount` rejects anything over 100, and because `redeem` decrements the coupon
before that check runs, an attacker-supplied `CAMPAIGN-999-TOKEN` burns a coupon use and
then errors out, with no rollback — silent state corruption reachable from a query string.
The clock is welded to the call site, so the expiry boundary is untestable and timezone-
sensitive; the uses-remaining check is a check-then-act race; the store is a specless Mock,
so the tests confirm the implementation's own assumptions about an interface nobody has
verified. The component is testable — the seams needed are small (inject the clock, declare
a store interface) — but as it stands, if the core logic were broken, nothing would turn red.

Highest-leverage next steps:
1. Fix the ordering bug in `redeem`: validate `percent` (and everything else) before
   calling `coupon_store.decrement`, and add tests asserting
   `store.decrement.assert_not_called()` on every rejection path. This is the one live
   correctness defect that costs money today.
2. Replace the three no-op tests with real assertions on returned values and on the
   arguments passed to `find`/`decrement`, then mutation-test the module by hand: flip
   `-` to `+` in `apply_discount`, `<=` to `<` in the uses check, `<` to `>` in
   `is_expired`, and widen the percent guard. Each mutation must turn something red
   before you trust any of it.
3. Add a test per error branch — unknown, expired, exhausted, malformed, percent out of
   range — asserting both the exception and the state left behind.
4. Inject the clock into `is_expired`/`redeem` and standardize on timezone-aware UTC,
   then test the expiry boundary at now-1us, now, now+1us, and with a tz-aware
   `expires_at`.
5. Put `parse_coupon_code` under property-based/coverage-guided fuzzing with the
   invariant "returns a well-formed triple or raises InvalidCouponError, never anything
   else", compile the pattern with `re.ASCII`, and start a seeded regression corpus.
6. Move the tests out of the production module and replace the bare `Mock` store with an
   autospecced interface plus an in-memory fake that enforces `uses_remaining >= 0`.
```