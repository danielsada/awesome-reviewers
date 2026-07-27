```
[CRITICAL] 3. Failure paths / 2. Coverage depth, coupon_engine.py:redeem
Issue:  The discount `percent` is taken from the caller-supplied string (`parse_coupon_code`
        returns it out of the HTTP query parameter) and is never compared against anything on
        the coupon record fetched from `coupon_store.find`. The stored coupon is consulted only
        for `expires_at` and `uses_remaining`. Nothing in the module or the suite asserts that
        the percent a caller asked for is the percent the campaign authorised.
Impact: A user who knows any valid campaign/token pair can submit `SAVE-99-ABCD` instead of
        `SAVE-10-ABCD` and receive a 99% discount. The suite would not notice: every redeem test
        supplies its own percent and asserts nothing about it.
Fix:    Read the percent from the stored coupon and treat the parsed percent as, at most, a
        cross-check (`if coupon.percent != percent: raise InvalidCouponError`). Add a test
        `test_redeem_rejects_percent_not_matching_stored_coupon` using a fake store that returns
        a coupon with `percent=10` and a code of `SAVE-90-ABCD`, asserting `InvalidCouponError`
        and that `decrement` was never called.

[CRITICAL] 3. Failure paths, coupon_engine.py:redeem (ordering of decrement vs. apply_discount)
Issue:  `coupon_store.decrement(...)` is called before `apply_discount`, and `apply_discount` can
        raise. The regex permits `\d{1,3}`, so `SAVE-150-ABCD` parses successfully with
        `percent=150`; the coupon is decremented and *then* `InvalidCouponError("percent out of
        range")` is raised. There is no rollback and no test.
Impact: Silent, permanent loss of a coupon use with no discount granted, triggerable at will by
        an external caller with a crafted code. Same class of loss occurs if `apply_discount` or
        anything downstream fails for any other reason.
Fix:    Validate `percent` (and everything else that can reject the redemption) before mutating
        the store; make the decrement the last thing that happens, or make decrement-and-apply
        atomic. Add `test_redeem_out_of_range_percent_does_not_consume_a_use`: assert
        `InvalidCouponError` is raised *and* `store.decrement.assert_not_called()`.

[CRITICAL] 6. Testing the tests, coupon_engine.py:test_apply_discount_reduces_price
Issue:  `expected = apply_discount(price, percent)` computes the expected value with the function
        under test, then compares it to itself. The assertion is structurally incapable of
        failing.
Impact: `apply_discount` is entirely unverified. Replacing its body with `return price_cents`,
        or flipping the operator to `price_cents + (price_cents * percent) // 100`, leaves the
        whole suite green. There is no evidence anywhere that a discount is ever actually applied.
Fix:    Assert against hand-computed literals derived from the specification, not from the code:
        `assert apply_discount(10000, 15) == 8500`, `assert apply_discount(999, 33) == 670`
        (999 - 329), `assert apply_discount(1, 50) == 1`, `assert apply_discount(100, 0) == 100`,
        `assert apply_discount(100, 100) == 0`.

[CRITICAL] 6. Testing the tests, coupon_engine.py:test_redeem_returns_discounted_price
Issue:  `result` is bound and then discarded. The only assertion,
        `store.find.return_value.uses_remaining == 5`, checks an attribute the test itself set on
        a Mock it itself created; `redeem` never writes to it. The assertion is true before
        `redeem` is called.
Impact: The return value of `redeem` — the money the customer is charged — is not checked by any
        test in the suite. `redeem` could return `None`, the undiscounted price, or a negative
        number and nothing turns red.
Fix:    `assert redeem("SAVE-10-ABCD", 5000, store) == 4500` and
        `store.decrement.assert_called_once_with("SAVE", "ABCD")`. Delete the tautological
        `uses_remaining` assertion.

[CRITICAL] 6. Testing the tests, coupon_engine.py:test_redeem_does_not_explode
Issue:  A test with no assertions. It verifies only that no exception escaped.
Impact: Contributes coverage without contributing verification, and its name advertises that
        this is intentional. It makes the coverage figure for `redeem` look complete while the
        function's actual contract is unexercised.
Fix:    Either give it an assertion on the returned price and on the store interaction
        (`redeem("SAVE-50-TOKEN123", 2500, store) == 1250`), or delete it.

[CRITICAL] 3. Failure paths, coupon_engine.py:redeem (all four rejection branches)
Issue:  None of `redeem`'s error branches has a test: unknown coupon (`find` returns `None`),
        expired coupon, exhausted coupon (`uses_remaining <= 0`), and malformed code. Likewise
        `parse_coupon_code`'s `raise InvalidCouponError("malformed coupon code")` and
        `apply_discount`'s range check are never produced by any test.
Impact: Deleting the `is_expired` check entirely leaves the suite green — expired coupons would
        be redeemable forever and no test would notice. Same for the `find is None` check, which
        would become an `AttributeError` (a 500 rather than a clean rejection) instead of
        `InvalidCouponError`.
Fix:    Add four tests, each asserting the exception type *and* that `decrement` was not called:
        `find` returning `None`; `expires_at` in the past; `uses_remaining == 0`;
        `raw_code="not a coupon"`. Also `uses_remaining == -1` for the negative side of the
        boundary.

[MAJOR] 1. Testability, coupon_engine.py:is_expired
Issue:  `datetime.now()` is read directly at the point of use. There is no injected clock, no
        `now` parameter, no seam. The only test, `test_is_expired_past_date`, pins a date 26
        years in the past and depends on real wall-clock time to pass.
Impact: The expiry boundary — `expires_at == now`, one microsecond before, one microsecond
        after — cannot be tested at all without restructuring. Nobody has verified whether a
        coupon expiring exactly now is honoured or rejected. Timezone and DST behaviour is
        equally untestable.
Fix:    `def is_expired(expires_at, now=None): now = now or datetime.now(timezone.utc)`, then
        test all three boundary positions with an explicitly supplied `now`. Thread the same
        `now` through `redeem` so a single redemption sees one consistent instant.

[MAJOR] 1. Testability / 3. Failure paths, coupon_engine.py:is_expired (naive vs. aware)
Issue:  `datetime.now()` returns a naive datetime. `coupon.expires_at` comes from a store that in
        practice will be a database; a `timestamptz` column through most ORMs yields an
        *aware* datetime. `aware < naive` raises `TypeError: can't compare offset-naive and
        offset-aware datetimes`. Every test supplies a naive `datetime(2099, 1, 1)`, so the
        mismatch is invisible.
Impact: Every redemption in production could fail with an uncaught `TypeError` — a 500, not an
        `InvalidCouponError` — while the suite reports the component as tested. This is precisely
        the "test what you ship" gap: the fixture's datetime is not the production datetime.
Fix:    Standardise on timezone-aware UTC throughout, assert the invariant explicitly
        (`assert expires_at.tzinfo is not None`), and add a test passing an aware `expires_at`.

[MAJOR] 5. Independence of verification, coupon_engine.py:test_redeem_* (Mock-based store)
Issue:  The store is a bare `Mock()`. `Mock` fabricates any attribute or method on demand, so the
        tests assert nothing about the store's real contract: not the arity or argument order of
        `find(campaign, token)`, not the name of `decrement`, not the field names on the coupon
        record. The tests would pass unchanged against a store that does not implement this
        interface.
Impact: A rename in the real store (`decrement` → `consume`, `uses_remaining` →
        `remaining_uses`) breaks production and leaves the suite green. There is no contract test
        anywhere binding this module to a real implementation.
Fix:    Replace the Mocks with a small in-memory `FakeCouponStore` implementing the same
        interface as the production store, holding a dict of coupons, and recording decrements.
        Run the same contract test suite against both the fake and the real store.

[MAJOR] 3. Failure paths, coupon_engine.py:redeem (check-then-act on uses_remaining)
Issue:  `if coupon.uses_remaining <= 0` and `coupon_store.decrement(...)` are two separate,
        non-atomic operations against a store that will be shared. Nothing in the code or the
        tests addresses concurrent redemption. `decrement`'s own failure mode is also untested —
        if it raises, the exception propagates and no discount is returned; if it silently
        no-ops, the coupon is infinitely reusable.
Impact: Two simultaneous requests for a single-use coupon both observe `uses_remaining == 1`,
        both pass the check, and both receive the discount. Financial loss with no trace.
Fix:    Make consumption a single conditional operation in the store
        (`decrement_if_available(campaign, token) -> bool`) and branch on its result. Add a test
        where `decrement` raises, asserting the caller sees an error and no discount; and a test
        where `decrement_if_available` returns `False`, asserting `InvalidCouponError`.

[MAJOR] 7. Fuzzing and adversarial input, coupon_engine.py:parse_coupon_code / COUPON_PATTERN
Issue:  This function's docstring states the input "arrives directly from an HTTP query
        parameter", and its entire test coverage is two hand-written valid examples. There is not
        one invalid input, one boundary-length input, or any generated input.
Impact: Every rejection decision the parser makes is unverified. Untested boundaries include:
        campaign of 1 and 9 characters, percent of 0 / 100 / 999 / `"007"`, token of 3 and 13
        characters, embedded separators, empty string, and lowercase input reaching the parser
        (the `normalize_code`-inside-`parse` path is never exercised). Non-string input — `None`,
        `bytes`, or the list many frameworks yield for a repeated query parameter — raises
        `AttributeError` from `normalize_code`, not `InvalidCouponError`, producing a 500.
Fix:    Add a table-driven rejection test covering each boundary above, plus a `hypothesis`
        property test asserting that `parse_coupon_code` on arbitrary text either returns a
        well-formed triple or raises `InvalidCouponError` — never any other exception. Add a
        round-trip property: for any generated valid triple, formatting then parsing returns the
        original.

[MAJOR] 4. Invariants, coupon_engine.py (module-wide)
Issue:  There is not a single executable check in the module. `apply_discount`'s range check is
        the only guard, and it conflates two distinct roles: it is the sole validation of
        untrusted input *and* it is placed where it fires only after state has been mutated.
        Nothing asserts the postcondition that matters — that the returned price is in
        `[0, price_cents]`.
Impact: A regression in the arithmetic (operator precedence, sign, or an int/float mix) could
        return a negative price or a price above the original, and neither the code nor the tests
        would object.
Fix:    Add `assert 0 <= result <= price_cents` as a postcondition in `apply_discount`, and
        `assert price_cents >= 0` as a precondition. Add a mutation check: flip `-` to `+` and
        confirm a test fails.

[MINOR] 2. Coverage depth, coupon_engine.py:apply_discount (compound condition and boundaries)
Issue:  `if percent < 0 or percent > 100` is a compound decision; neither operand is exercised at
        all, let alone shown to matter independently. The `//` floor division is untested at the
        points where it matters.
Impact: Off-by-one at the guard (`> 100` vs `>= 100`) goes undetected. Rounding is unverified
        for prices where the discount is not a whole number of cents — e.g. `apply_discount(999,
        33)`. For a negative `price_cents`, floor division rounds toward negative infinity and the
        discount is *larger* than intended, contradicting the docstring; nothing prevents or
        tests this.
Fix:    Test `percent` at -1, 0, 1, 99, 100, 101 and assert which raise. Test rounding at
        `(999, 33)`, `(1, 99)`, `(0, 50)`. Decide and test the behaviour for negative
        `price_cents`.

[MINOR] 2. Coverage depth, coupon_engine.py:normalize_code (Unicode case folding)
Issue:  `.upper()` is Unicode-aware: `"ſ".upper() == "S"`, `"ﬁ".upper() == "FI"`. The tests use
        ASCII only.
Impact: Distinct raw inputs collapse onto the same coupon code, and a code containing `ſ` passes
        a regex that appears to permit only `[A-Z]`. Whether this is acceptable has never been
        considered, and no test would reveal it.
Fix:    Either restrict to ASCII explicitly (`raw.strip().encode("ascii", "strict").decode()
        .upper()`, rejecting non-ASCII) or add a test documenting the folding behaviour as
        intended. Include non-ASCII in the fuzz corpus.

[NOTE] 8. Test what you ship, coupon_engine.py:test_redeem_* (2099 fixtures)
Issue:  Two tests use `datetime(2099, 1, 1)` as a "far future" date and depend on the real system
        clock to mean "not expired". `test_is_expired_past_date` depends on it to mean "expired".
Impact: The suite's meaning changes with the machine it runs on and expires in 2099. A CI box
        with a skewed clock produces inexplicable failures.
Fix:    Resolved by the injected clock in the `is_expired` finding above: pass an explicit `now`
        and use dates relative to it.

[NOTE] 9. Comments and documentation, coupon_engine.py:apply_discount / redeem docstrings
Issue:  `apply_discount`'s "rounding down to the nearest cent" is ambiguous and, as written,
        wrong from the customer's perspective: the *discount* is floored, so the *price* is
        rounded up. `redeem`'s docstring does not mention that it mutates the store, that it
        consumes a use even on some failure paths, what exceptions it raises, or — the critical
        omission — where the discount percent comes from.
Impact: The one piece of prose that could have flagged the trust-the-caller's-percent bug
        instead describes the function in terms that make it sound safe.
Fix:    State the rounding direction and who it favours; document each raised exception and the
        store mutation, including whether a use is consumed when the call fails.

Well handled: nothing in dimension 10 (machine-generated / copied code) stands out — there are no
symptom-suppressing guards, invented algorithms, or unexplained defensive limits in this module.
```

```
Verdict: This component is not tested; it is decorated with six functions whose names begin
with `test_`. Three of the six contain no assertion capable of failing — one compares the
function under test to itself, one asserts on data the test constructed and never routed
through the code, and one asserts nothing at all. Every error path in the module is
unexercised, so the entire expiry check, the exhaustion check, the unknown-coupon check and
the malformed-input check could be deleted and the suite would stay green. Behind that
false signal sit two live defects the suite is structurally unable to see: the discount
percentage is taken from the untrusted request string and never reconciled with the stored
coupon, and the coupon is consumed before the percentage is validated, so a crafted code
burns a use and returns an error. Add to that a clock read at the point of use — which makes
the expiry boundary untestable and hides a naive-versus-aware `TypeError` that would fire on
every production redemption against a `timestamptz` column — and a store represented only by
a `Mock` that will agree to any interface it is asked about. The team's belief that this is
tested is the most dangerous thing in the file.

Highest-leverage next steps:
1. Take the discount percentage from the stored coupon, not from the request, and validate
   everything before calling `decrement`. Pin both with tests that assert `decrement` was not
   called on the rejection paths.
2. Delete or repair the three assertion-free tests, then run a manual mutation pass: return
   `price_cents` unchanged from `apply_discount`, delete the `is_expired` call, delete the
   `decrement` call. Each must turn something red before this suite may be called passing.
3. Inject the clock into `is_expired` and `redeem`, standardise on timezone-aware UTC, and
   test the expiry boundary on both sides plus an aware `expires_at`.
4. Replace the `Mock` store with an in-memory fake implementing the real interface, and add
   the four missing `redeem` rejection tests plus a `hypothesis` property test asserting
   `parse_coupon_code` raises only `InvalidCouponError` on arbitrary input.
```