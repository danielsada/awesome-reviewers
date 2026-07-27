# simplicity-and-maintainability-review.md

Fixture: `coupon_engine.py`  
Elapsed: 101s

---

Component:       `coupon_engine.py` — coupon code parsing, validation, redemption, and its unit tests
Rate of change:  High. Promotion logic is marketing-driven: new campaigns, new eligibility rules, stacking, per-user limits. This file will be edited by people who did not write it, under deadline.
Essential complexity:  A coupon is a claim about an entitlement made by an untrusted party, redeemed against a shared, finite, mutable resource, under a clock. That is genuinely hard: trust boundary, concurrency, and time.
Added complexity:      The design puts the discount rate on the untrusted side of the trust boundary, splits validation across three places with a state mutation in the middle, reads the clock from ambient global state, and ships a test suite whose assertions are tautologies — so none of the above is detectable by running it.

---

```
[CRITICAL] Information hiding / errors defined out of existence, redeem() + parse_coupon_code()
```
Cost:     The discount percentage is read out of the string the customer typed, and never reconciled with the coupon record the store returned. Two sources of truth for one decision — "how much is this coupon worth" — and the code trusts the one the attacker controls. A reader of `redeem` cannot see this: the flow reads as "parse, look up, validate, apply," and the lookup *appears* to authorize the discount. The `coupon` object is fetched, interrogated about expiry and uses, and then discarded. Nothing about the shape of the code announces that `percent` never came from it.

Evidence: `coupon_store.find(campaign, token)` is keyed on `(campaign, token)` only. A customer holding the legitimate code `SAVE-10-ABCD` sends `SAVE-99-ABCD`. It normalizes, matches the pattern, and `find("SAVE", "ABCD")` returns the same live coupon. Expiry passes, uses pass, and `apply_discount(price_cents, 99)` returns 1% of the price. The test suite exercises exactly this shape (`test_redeem_does_not_explode` redeems `SAVE-50-TOKEN123`) and reports success.

Fix:      Take `percent` from the coupon record: `return apply_discount(price_cents, coupon.percent)`. The percent in the code string becomes either decoration or a checksum to verify (`if int(percent) != coupon.percent: raise`), and `parse_coupon_code` should then return `(campaign, token)` — the untrusted value should not be in the tuple that flows into arithmetic at all. Worth doing now; this is a few lines and it removes the decision from the caller's reach permanently.

---

```
[CRITICAL] Unknown unknowns, test block, lines under "# Tests"
```
Cost:     The team believes this component is tested. It is not. Four of six tests cannot fail for any implementation of the functions they name, so the suite provides no signal about what a change breaks. This is the worst category: the next engineer will make a change, see green, and ship. The only remaining detector of a regression is a customer or a finance reconciliation. Every finding below this line is invisible for the same reason.

Evidence: Concrete, per test:
- `test_apply_discount_reduces_price` binds `expected = apply_discount(price, percent)` and then asserts `apply_discount(price, percent) == expected`. It asserts a function is deterministic. Replace the body of `apply_discount` with `return price_cents` and this test passes. Nothing in the file pins the discount arithmetic.
- `test_redeem_returns_discounted_price` discards `result` and asserts `store.find.return_value.uses_remaining == 5` — a value the test set itself, on a `Mock`, that `redeem` never touches (`decrement` is a mock no-op). It asserts `5 == 5`. The name promises the one thing it does not check.
- `test_redeem_does_not_explode` has no assertion. It passes if `redeem` returns anything at all, including a wrong price.
- No test covers: unknown coupon, expired coupon, exhausted coupon, malformed code, percent out of range, or that `decrement` was called exactly once. Every error branch in `redeem` is unexecuted.

Additionally, bare `Mock()` auto-vivifies attributes, so the store contract is unpinned: rename `uses_remaining` to `remaining_uses` in the real store and these tests still pass while production raises. `Mock(spec=Coupon)` would make that a failure.

Fix:      Rewrite the suite against behavior: assert `apply_discount(10000, 15) == 8500` with literals, assert `redeem(...) == 4500`, assert `store.decrement.assert_called_once_with("SAVE", "ABCD")`, and add a `pytest.raises(InvalidCouponError)` case per branch. Use `spec=` on the store and coupon mocks. This is the highest-leverage work in the file and must precede any restructuring — right now there is no safety net under the changes recommended above.

---

```
[MAJOR] State and coupling, redeem() — decrement happens before the last validation
```
Cost:     `redeem` performs a check-then-act on shared, finite state with no transaction boundary, and then can still fail *after* mutating it. A reader must know that a raised `InvalidCouponError` does not imply "nothing happened" — that fact is stated nowhere and is contradicted by the function's shape, which puts all the raises above the mutation except one that hides inside `apply_discount`.

Evidence: Two concrete failures.
1. `\d{1,3}` admits percent up to 999. `apply_discount` rejects >100 — but it is called *after* `coupon_store.decrement(...)`. Submitting `SAVE-999-ABCD` burns a use off a stranger's coupon and returns an error. Repeat it N times and the coupon is dead. The percent range is known in two places (the regex and `apply_discount`) and the gap between them is precisely this bug.
2. `if coupon.uses_remaining <= 0` and `decrement` are separate round-trips. Two concurrent requests both read `1` and both decrement. Whether that is contained depends entirely on the store implementation, which this file neither specifies nor documents.

Fix:      Validate percent at parse time — tighten the regex to `(100|\d{1,2})` or range-check inside `parse_coupon_code` — so `apply_discount` becomes total and nothing after the mutation can raise. Then make consumption atomic: have the store expose `try_consume(campaign, token) -> Coupon | None` that decrements conditionally in one operation, replacing the find/check/decrement triple. That collapses three interface calls into one, removes the race, and deletes the "exhausted" branch by making the awkward case a normal return. Worth doing; it is a smaller interface than the one it replaces.

---

```
[MAJOR] Obscurity, is_expired() — ambient clock and unstated time zone
```
Cost:     `is_expired` takes one argument but depends on two inputs; the second is a process-global. Behavior depends on history rather than inputs, so the function cannot be tested at a boundary, and every test that touches it is dated. Worse, `datetime.now()` is naive local time while `coupon.expires_at` comes from a store — almost certainly UTC, possibly timezone-aware. Nothing in the signature, the name, or the docstring tells a reader which coordinate system either value is in.

Evidence: If the store returns an aware datetime, `expires_at < datetime.now()` raises `TypeError: can't compare offset-naive and offset-aware datetimes` — an unhandled exception type that `redeem`'s callers are not expecting alongside `InvalidCouponError`. If it returns naive UTC and the server runs at UTC+9, coupons expire nine hours early. Neither case is covered: `test_is_expired_past_date` uses year 2000 and the redeem tests use year 2099, margins wide enough that any timezone bug passes. To determine the units of `expires_at` you must leave this file and read the store.

Fix:      `def is_expired(expires_at, now)` — pass the clock in from `redeem`, which takes it as a defaulted parameter. Use `datetime.now(timezone.utc)` and require aware datetimes. Cheap, and it makes boundary tests (one second before, one second after) possible for the first time.

---

```
[MINOR] Evolvability, InvalidCouponError — one type for five distinct conditions
```
Cost:     Malformed, unknown, expired, exhausted, and out-of-range all raise the same class. A caller that needs to distinguish them — different HTTP status, different customer-facing copy, different metrics — has exactly one lever: matching on the message string. Per Hyrum's Law, the moment one caller does that, `"coupon expired"` is a public API, and the next person to improve that wording breaks a checkout page with nothing linking the two.

Evidence: The strings are already the only discriminator, and no test asserts on any of them, so the constraint is entirely undocumented and unenforced.

Fix:      Subclass: `MalformedCoupon`, `UnknownCoupon`, `ExpiredCoupon`, `ExhaustedCoupon`, all inheriting `InvalidCouponError` so existing catch sites keep working. Small, additive, no migration. Do it when the first caller needs to branch — but note that if callers are already string-matching, that has already happened.

---

```
[MINOR] Obscurity, apply_discount() — docstring contradicts the arithmetic
```
Cost:     The docstring says "rounding down to the nearest cent." The code floors the *discount*, which rounds the *price up*. On a 999-cent item at 10%, the discount is 99 not 99.9, and the customer pays 900. A reader implementing a related calculation elsewhere will follow the docstring and produce off-by-one divergence in a money path, which is the kind of defect found by accounting rather than by tests.

Evidence: `price_cents - (price_cents * percent) // 100`. No test pins any arithmetic result (see the CRITICAL finding above), so the direction of rounding is undocumented, untested, and — given enough transactions — already depended upon downstream.

Fix:      Correct the docstring to say the discount is floored, in the merchant's favour, and add the literal-valued test. One line each.

---

```
[NOTE] Obscurity, normalize_code() — case folding can change identity
```
Cost:     `.upper()` on non-ASCII input can map distinct strings onto the same code (`ﬁ` → `FI`, U+212A KELVIN SIGN → `K`), so two different raw inputs can normalize to one valid coupon. Low impact given `find` still has to match a stored token, but it means the code a customer holds and the code the system matched are not necessarily the same string, which will confuse the first support ticket about it.

Fix:      Not worth restructuring. Worth one line in the docstring stating that normalization is ASCII-intent only.

---

```
Trajectory:  Worse. The functions are small, well named, and individually easy to read, which is
             exactly why this is dangerous: the file presents as clean, so the next increment will
             be appended in the same style — another check bolted into redeem(), another
             assertion-free test in the same shape as the four already there. The test block is the
             load-bearing problem. It has established a local convention that "a test is a function
             that calls the code and doesn't crash," and conventions are copied. Every future
             change to this file will be made without feedback.

Accept:      normalize_code() is a shallow one-line module, and that is fine — it names a concept,
             it is used at the single point where untrusted input enters, and inlining it would
             hide the trust boundary rather than clarify it. The regex-based format is reasonable
             and self-contained. redeem()'s role as a thin orchestrator over parse / look-up /
             apply is the right decomposition; the problem is not that it coordinates, it is what
             it trusts and the order in which it mutates. Do not split it further.

Highest-leverage next steps:
1. Replace the test suite with assertions that can fail — literal expected values for
   apply_discount and redeem, one raises-case per error branch, decrement.assert_called_once,
   and spec= on both mocks. Nothing else in this list is safe to attempt first.
2. Source percent from the coupon record instead of the customer-supplied string, and drop it
   from parse_coupon_code's return value so it cannot be reintroduced.
3. Replace find / check / decrement with a single atomic try_consume on the store, and move the
   percent range check to parse time so no error can be raised after the coupon is consumed.
4. Pass the clock into is_expired and require timezone-aware datetimes.
```
