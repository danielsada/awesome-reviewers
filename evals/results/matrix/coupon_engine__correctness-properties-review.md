# correctness-properties-review.md

Fixture: `coupon_engine.py`  
Elapsed: 193s

---

# Correctness Properties Review — `coupon_engine.py`

```
State variables:
  raw_code            : str from HTTP query param. Written by: the attacker. Untrusted.
  campaign, token     : str, derived from raw_code. Untrusted. Used as the store lookup key.
  percent             : int 0..999, derived from raw_code. UNTRUSTED, yet used as the
                        authoritative discount rate.
  price_cents         : int (assumed), supplied by caller. Domain unvalidated.
  coupon.uses_remaining : int, persistent, owned by coupon_store. Read by redeem, written
                        by coupon_store.decrement. Shared across all concurrent requests.
  coupon.expires_at   : datetime, persistent, tz-awareness unspecified.
  coupon (identity)   : None | object. Referential state of the lookup.
  datetime.now()      : environmental. Local wall clock, naive, non-monotonic.
  implicit: whether decrement has been issued; whether the caller's enclosing order
            transaction committed; whether this HTTP request is a client retry of an
            earlier one that already decremented; how many redeems are in flight for the
            same (campaign, token).
  test-only: Mock auto-attributes (every unset attribute is a truthy Mock, never None).

Type invariants (what is legal at all):
  TI1. uses_remaining >= 0 always.
  TI2. percent in 0..100 always. The regex admits 0..999, so an illegal value is
       representable and reaches business logic before being rejected.
  TI3. price_cents >= 0. Never checked anywhere.
  TI4. expires_at and now() share a timezone convention. Never established.
  TI5. raw_code is str. Never checked.

Invariants:
  I1  (Authorization) The discount applied equals the discount the merchant authorized
      for that coupon. The client cannot choose its own discount rate.
  I2  (Conservation) A use of a coupon is consumed if and only if a discount is actually
      granted to a completed order. No use is destroyed without value delivered; no
      discount is granted without a use consumed.
  I3  (Boundedness) uses_remaining never drops below 0; total redemptions of a coupon
      over all time <= its initial uses_remaining.
  I4  (Exclusion) At most one redemption of a given (campaign, token) commits per unit
      of remaining use, regardless of concurrency.
  I5  (Monotonicity) A coupon that has become expired never becomes valid again.
  I6  (Referential integrity) `coupon` is a real, fully-constructed coupon record or the
      request fails; a lookup miss is distinguishable from a hit.
  I7  (Range) apply_discount is only ever invoked with 0 <= percent <= 100 and
      price_cents >= 0, and returns 0 <= result <= price_cents.
  I8  (Idempotency) Replaying the same logical redemption request consumes at most one use.
  I9  (Confinement) An unauthenticated client cannot enumerate valid coupons.
  I10 (Total function) parse_coupon_code raises only InvalidCouponError for any input the
      HTTP layer can supply.

Liveness:
  L1. Every redeem() call terminates: it returns a price or raises visibly.
  L2. Every consumed use eventually results in a discounted order, or is returned to the
      coupon (compensation).
  L3. A campaign's uses are eventually available to legitimate customers (no adversary can
      permanently drain them).

Transitions (code-supplied):
  T1. parse(raw)                enabled always; effect: derives campaign/percent/token or raises.
  T2. find(campaign, token)     enabled after T1; effect: reads persistent coupon state.
  T3. is_expired check          enabled after T2 hit; reads the clock.
  T4. uses_remaining <= 0 check enabled after T3; reads a value captured at T2.
  T5. decrement(campaign,token) enabled after T4; effect: uses_remaining -= 1 (unconditional).
  T6. apply_discount            enabled after T5; may RAISE after T5 committed.
  T7. return price              effect: caller proceeds to build an order.

Transitions (environment-supplied, not written as code):
  T8.  process crashes between T5 and T7, or between T7 and the caller's order commit.
  T9.  client times out after T5 and retries the whole request.
  T10. two requests for the same (campaign, token) interleave between T2 and T5.
  T11. caller's enclosing transaction rolls back after T7.
  T12. wall clock jumps backward (NTP correction, DST, VM restore).
  T13. store returns tz-aware expires_at while now() is naive.
  T14. attacker replays a known-valid token with a different percent field.
  T15. store call hangs (no timeout is specified anywhere).
```

---

```
[CRITICAL] I1 Authorization — the client chooses its own discount, redeem / parse_coupon_code
Property: The percent applied must come from merchant-controlled state, never from client input.
Trace:
  Initial: store holds coupon(campaign="SAVE", token="ABCD", authorized_percent=10,
           uses_remaining=5, expires_at=2099). Request price_cents=100000.
  1. Attacker (who has seen one legitimate code "SAVE-10-ABCD") sends
     ?coupon=SAVE-99-ABCD.
  2. parse_coupon_code returns ("SAVE", 99, "ABCD"). percent is taken from the URL.
  3. find("SAVE","ABCD") -> the real coupon. Lookup succeeds: percent is NOT part of the key.
  4. Not expired, uses_remaining=5 > 0. decrement issued.
  5. apply_discount(100000, 99) -> 1000.
  Violated: I1. The applied rate (99) has no relationship to any merchant-authorized rate.
            "SAVE-100-ABCD" yields price 0.
Impact:  Arbitrary discount up to 100% on any coupon whose campaign+token is known or
         guessed. Direct revenue loss. Nothing compares `percent` to the stored coupon;
         nothing logs a mismatch; the order looks like a normal successful redemption, so
         this is silent and can run for months. The token is the only secret, and it is
         4-12 chars of [A-Z0-9] with no rate limit (see the I9 finding).
Fix:     percent must be read from the stored coupon: `percent = coupon.percent`, and the
         parsed percent must either be dropped entirely or verified with
         `if parsed_percent != coupon.percent: raise InvalidCouponError`. Better: make the
         bad state unrepresentable by removing percent from the wire format — the code
         should be an opaque identifier, or an HMAC over (campaign, percent, token) so the
         rate is tamper-evident. Regression test: redeem("SAVE-99-ABCD") against a store
         whose coupon is 10% must either raise or return the 10% price, asserted on the
         returned value.

[CRITICAL] I2/I3 Conservation — a use is consumed on a path that grants no discount, redeem:5-6
Property: uses_remaining decreases only when a discount is actually granted.
Trace:
  Initial: coupon("SAVE","ABCD") uses_remaining=5, valid, authorized 10%.
  1. Attacker sends ?coupon=SAVE-999-ABCD. The regex \d{1,3} accepts 999.
  2. parse succeeds -> percent=999.
  3. find hits, not expired, uses_remaining=5 > 0.
  4. coupon_store.decrement("SAVE","ABCD") commits. uses_remaining=4.
  5. apply_discount raises InvalidCouponError("percent out of range").
  6. The exception propagates out of redeem. No discount, no order, no rollback.
  Violated: I2. A use was destroyed with no value delivered. Repeat 4x: campaign dead.
Impact:  An unauthenticated attacker can silently exhaust every coupon in a campaign with
         N requests, each of which the server reports as a client error ("invalid coupon")
         and therefore almost certainly does not alarm on. Legitimate customers then see
         "coupon exhausted". The damage is persistent and there is no reconciliation path
         to distinguish burned uses from real redemptions.
Fix:     Validate percent before any mutation — reject out-of-range in parse_coupon_code
         (tighten the pattern to (100|[0-9]{1,2}) and re-check), and reorder so decrement
         is the last step, inside the same transaction as the order. Structurally: make
         percent a validated value object so an out-of-range percent cannot exist past
         parsing. Test: redeem("SAVE-999-ABCD") must raise AND assert
         store.decrement.assert_not_called().

[CRITICAL] I3/I4 Exclusion — check-then-act on uses_remaining, redeem:4-5
Property: At most `initial_uses` redemptions ever commit, and uses_remaining >= 0.
Trace:
  Initial: coupon("SAVE","ABCD") uses_remaining=1.
  1. Request A: find -> snapshot uses_remaining=1.
  2. Request B: find -> snapshot uses_remaining=1.   (T10: nothing serializes these)
  3. A: `1 <= 0` is False. Proceeds.
  4. B: `1 <= 0` is False. Proceeds.
  5. A: decrement -> persistent uses_remaining = 0.
  6. B: decrement -> persistent uses_remaining = -1.
  Violated: I3 (uses_remaining is negative — a state illegal in the domain) and I4 (two
            redemptions committed against one use).
Impact:  Over-redemption bounded only by concurrency. A last-of-its-kind coupon redeems N
         times. Once uses_remaining is negative it is permanently stuck below zero, so
         every subsequent check also fails — the corruption persists and the only signal
         is a negative number in a column nobody queries. Decrement is unconditional, so
         the database cannot save you here.
Fix:     Make the check and the mutation one atomic operation: a conditional write /
         compare-and-swap — `UPDATE coupons SET uses_remaining = uses_remaining - 1
         WHERE campaign=? AND token=? AND uses_remaining > 0 AND expires_at > now()`,
         and treat rowcount=0 as "exhausted". Add a CHECK (uses_remaining >= 0)
         constraint so the illegal state is unrepresentable at the storage layer. Test:
         a deterministic interleaving test with a store stub whose find() is called twice
         before either decrement(); assert exactly one redemption succeeds.

[MAJOR] I2/I8 Conservation and idempotency across the non-atomic boundary, redeem:5-7
Property: One logical redemption request consumes exactly one use, and a consumed use is
          tied to a committed order.
Trace A (crash / caller failure):
  Initial: uses_remaining=3.
  1. redeem decrements -> 2.
  2. redeem returns 4500.
  3. The caller's payment authorization fails, or the process is killed, or the enclosing
     transaction rolls back (T8/T11).
  Violated: I2 — the use is gone, no order exists, and there is no compensating increment.
Trace B (retry):
  1. redeem decrements -> 2, returns 4500.
  2. The response is lost; the client times out and retries the identical request (T9).
  3. redeem decrements again -> 1.
  Violated: I8 — one logical redemption consumed two uses.
Impact:  Silent, permanent drift between uses consumed and discounts delivered, in both
         directions. Undetectable without an external reconciliation job, which does not
         exist. This is the classic multi-resource update: the coupon store and the order
         store are written independently with no shared atom.
Fix:     Pass an idempotency key (order id / request id) into redeem and have the store
         record (campaign, token, idempotency_key) under a unique index, returning the
         prior result on replay. Alternatively use reserve/confirm: reserve a use, commit
         the order, confirm; a sweeper releases reservations older than a deadline. Test:
         calling redeem twice with the same idempotency key asserts decrement called once.

[MAJOR] I5 Monotonicity of expiry / TI4 — naive local clock, is_expired:1
Property: Expiry is evaluated against a single, monotonic, timezone-correct time source.
Trace (type mismatch):
  1. coupon_store loads expires_at from a `timestamptz` column -> tz-aware datetime.
  2. `expires_at < datetime.now()` — naive vs aware.
  Violated: I10/TI4. Raises `TypeError: can't compare offset-naive and offset-aware
            datetimes`, which is not InvalidCouponError, so it escapes as a 500 rather
            than a 400. Every redemption fails.
Trace (silent skew):
  1. Server TZ is UTC-7. expires_at is stored as UTC 2026-01-01T00:00.
  2. datetime.now() returns 2026-01-01T00:00 local == 07:00 UTC.
  Violated: I5 in the permissive direction — the coupon stays redeemable for 7 hours past
            its stated expiry. On a clock step backward (T12), an already-expired coupon
            becomes valid again.
Impact:  Either a hard outage or silent honoring of expired promotions. Nothing detects
         the latter. Also note `<` is strict, so a coupon is still valid at the exact
         expiry instant — probably intended, but unwritten.
Fix:     Use `datetime.now(timezone.utc)` and require expires_at to be aware; better,
         push the expiry check into the same conditional write as the decrement so the
         database's clock is the single source of truth. Inject the clock as a parameter
         so it is testable. Test: expired-by-one-second and expired-by-zero cases with a
         frozen clock, plus an aware/naive mismatch case.

[MAJOR] I9 Confinement — coupon enumeration oracle, redeem:2-4
Property: An unauthenticated client cannot discover valid coupon codes.
Trace:
  1. Attacker iterates tokens against a known campaign: SAVE-10-AAAA, SAVE-10-AAAB, ...
  2. "unknown coupon" distinguishes a miss; "coupon expired" / "coupon exhausted" /
     a successful price distinguish a hit.
  Violated: I9. The error taxonomy is a precise oracle, and there is no rate limit,
            authentication, attempt counter, or lockout anywhere in this module.
Impact:  Token space is [A-Z0-9]{4} at the low end = 1.68M — trivially exhaustible. Paired
         with the percent-injection finding, one discovered token yields unlimited 100%
         discounts; paired with the burn finding, it yields campaign destruction.
Fix:     Require tokens of adequate length/entropy structurally (raise the pattern's
         minimum), return an indistinguishable error for all failure modes, and apply
         per-IP/per-session rate limiting with a metric on failed-lookup rate.

[MAJOR] Enforcement — the test suite asserts essentially nothing, tests:1-6
Property: Every invariant above should be enforced structurally, or failing that, checked
          and tested. The team's stated evidence is this suite. It is not evidence.
Findings, per test:
  - test_apply_discount_reduces_price: `expected = apply_discount(price, percent)` then
    asserts `apply_discount(price, percent) == expected`. This is `x == x`. It passes for
    any implementation, including `return price_cents`. It does not test the discount, the
    rounding, or the name of the test.
  - test_redeem_returns_discounted_price: binds `result` and never asserts on it. It then
    asserts `store.find.return_value.uses_remaining == 5` — an attribute of a Mock that
    the code under test never writes (decrement is itself a Mock). This assertion is true
    by construction and would pass if redeem's body were `pass`.
  - test_redeem_does_not_explode: no assertions at all. Notably it exercises
    "SAVE-50-TOKEN123" and would pass identically if the discount were 0% or 100%.
  - test_parse_coupon_code_accepts_valid_codes: the only test with real content. No
    negative cases: no malformed input, no percent > 100, no empty string, no None.
  - Untested paths: coupon is None, expired, exhausted, percent out of range,
    decrement-called-exactly-once, the returned price value. The `coupon is None` branch is
    especially unreachable under Mock, since any auto-created Mock attribute is non-None —
    so a store that signals "missing" by any means other than literal None silently
    redeems a nonexistent coupon and the tests would never notice.
  - `datetime(2099, 1, 1)` is a wall-clock dependency in two tests; is_expired reads the
    real clock with no seam, so expiry logic cannot be tested deterministically.
Fix:     Assert on return values with hand-computed constants (apply_discount(10000, 15)
         == 8500). Assert on interactions (decrement.assert_called_once_with("SAVE",
         "ABCD")). Add pytest.raises tests for each rejection path. Add a property-based
         test: for 0<=percent<=100 and price>=0, 0 <= apply_discount(price,percent)
         <= price and the discount never exceeds the exact real-valued discount. Use
         spec'd mocks (Mock(spec=Coupon)) so typos cannot auto-vivify.

[MINOR] TI3/I7 — price_cents domain is never validated, apply_discount:2
Property: apply_discount is a monetary operation on a non-negative integer.
Trace:
  1. Caller passes price_cents = -105 (a credit or refund line) with percent = 10.
  2. (-105 * 10) // 100 = -1050 // 100 = -11 (floor rounds toward -inf, not toward zero).
  3. Result: -105 - (-11) = -94, where the exact value is -94.5.
  Violated: the docstring's "rounding down to the nearest cent" — for negative inputs the
            floor rounds the *discount* down, which rounds the *price* up. The sign
            convention is unexamined. A float price_cents silently returns a float, which
            is a currency bug waiting downstream.
Impact:  Depends on whether negative or non-integer prices can reach here; I cannot settle
         that from this file, so treat the reachability as a suspicion and the missing
         precondition as a defect regardless.
Fix:     `if not isinstance(price_cents, int) or price_cents < 0: raise ValueError`. State
         the rounding direction in terms of who benefits, and test the boundary
         (price=1, percent=50 -> 1, i.e. the discount rounds to 0).

[MINOR] I10 — parse_coupon_code is not total over HTTP-supplied input, normalize_code:1
Property: Malformed input produces InvalidCouponError, never an unhandled exception.
Trace:
  1. Query string omits the parameter; the framework passes None (or a list, for a repeated
     parameter, or bytes).
  2. normalize_code calls None.strip() -> AttributeError. For bytes, .strip().upper()
     succeeds and COUPON_PATTERN.match(bytes) raises TypeError.
  Violated: I10. A 500 where a 400 is correct; the error path is also the one most likely
            to be probed.
Fix:     Type-guard at the boundary: `if not isinstance(raw, str): raise
         InvalidCouponError`. Test with None, b"SAVE-10-ABCD", and [].

[MINOR] Normalization is not injective, normalize_code / COUPON_PATTERN
Property: Two raw codes that normalize to the same coupon are recognized as the same
          code by every layer that counts, rate-limits, or deduplicates attempts.
Trace:
  1. `"ſAVE-10-ABCD"` (U+017F LATIN SMALL LETTER LONG S). Python's .upper() maps it to
     "S", so it normalizes to "SAVE-10-ABCD" and redeems normally.
  2. Separately, `\d` without re.ASCII matches Unicode decimal digits, and int() accepts
     them: "SAVE-١٠-ABCD" parses to percent 10.
  Violated: any upstream replay guard, attempt counter, or audit log keyed on the raw
            string sees unboundedly many distinct spellings of one coupon. Also
            "ﬁ".upper() == "FI" changes string length, so normalize is not
            length-preserving — a hazard for any fixed-width buffer or column downstream.
Impact:  I have no evidence such an upstream guard exists in this codebase, so I label
         this a suspicion rather than a confirmed defect. The non-injectivity itself is
         real and demonstrable.
Fix:     Compile with re.ASCII, and normalize with an explicit ASCII uppercase over a
         validated charset rather than .upper(). Test the two inputs above.

[NOTE] I6 — "unknown coupon" is defined solely as `coupon is None`, redeem:3
Any store implementation that signals absence with a falsy-but-not-None sentinel, an empty
record, or a lazily-hydrated proxy passes this check and proceeds to read .expires_at and
.uses_remaining off a half-constructed object. The invariant currently holds only because
the one store in existence happens to return None, and that reason is written nowhere. It
is also exactly what the Mock-based tests cannot detect. Make the contract explicit
(Optional[Coupon]) and test the miss path with a real None.

[NOTE] L1 — redeem has no deadline
find() and decrement() are unbounded calls to another component (T15). If the store is a
network client with no timeout, redeem can hang forever holding a request worker, and the
client's retry (T9) compounds the load — a livelock under load rather than a deadlock.
There is no retry loop in this code, so there is no bounded-retry violation to report, but
the absence of any deadline means L1 is not established.
```

---

```
Properties verified:

  I7 (return range), for the constrained domain 0 <= percent <= 100 and price_cents >= 0:
     apply_discount returns a value in [0, price_cents]. Reason: (price*percent)//100 is
     the floor of a non-negative real, so it is >= 0, giving result <= price_cents; and
     since percent <= 100, price*percent <= price*100, so the floor is <= price_cents,
     giving result >= 0. This holds because of integer non-negativity, and it is exactly
     what breaks the moment price_cents can be negative — which nothing prevents. Write
     this reason down as a precondition and a property test.

  Rounding direction favors the merchant on the non-negative domain: floor division rounds
     the discount down, so the customer never receives a fraction of a cent more than
     earned, and no rounding error accumulates across line items in the customer's favor.
     True only for non-negative operands; see the MINOR finding.

  The regex is fully anchored (^...$) and applied to a stripped string, so no
     leading/trailing-garbage injection is possible through the code field, and Python's
     `$`-matches-before-trailing-newline quirk is neutralized by the prior .strip(). This
     holds because normalize_code runs first — a fragile ordering dependency that a future
     refactor separating the two functions would silently break. Comment it.

  parse_coupon_code cannot produce a negative percent: \d admits no sign character, so the
     `percent < 0` branch of apply_discount is unreachable from redeem. It is reachable
     from direct calls, so keep the check — but note that the `percent > 100` branch IS
     reachable from redeem, which is the CRITICAL burn finding above.

  No deadlock is reachable within this module: it acquires no locks and holds no resources
     across calls. This is a real property, but it is a property of the module's poverty,
     not its design — the atomicity it lacks is precisely what the concurrency findings
     require it to add, so the property will not survive the fix. Whatever mechanism is
     introduced (conditional write, lease, transaction) must be re-reviewed for ordering.

Unverified:
  - Whether coupon_store.decrement is itself atomic and conditional. If it already performs
    a conditional decrement with a >0 guard, the exclusion finding downgrades from CRITICAL
    to MAJOR (the read-check in redeem is then merely redundant, but the burn-after-
    decrement and idempotency findings stand unchanged). Evidence that would settle it: the
    store implementation and its schema constraints.
  - Whether the caller wraps redeem and the order write in one transaction. Evidence: the
    call site.
  - Whether expires_at is tz-aware. Evidence: the schema and the store's hydration code.
  - Whether price_cents can be negative or non-integer at the call site.
  - Whether any upstream layer rate-limits or deduplicates coupon attempts by raw string.

Highest-leverage next steps:
  1. Stop trusting percent from the wire. Read it from the coupon record, or reject any
     code whose percent disagrees with the stored one. This is a live, unauthenticated
     100%-discount path and it should be fixed before anything else on this list.
  2. Collapse the check-then-act into one conditional write:
     UPDATE ... SET uses_remaining = uses_remaining - 1
     WHERE campaign=? AND token=? AND uses_remaining > 0 AND expires_at > now()
     and treat rowcount as the decision. Add CHECK (uses_remaining >= 0). This fixes the
     concurrency, the negative-count, the clock-source, and the expiry-race findings at once.
  3. Move all validation before all mutation, and make decrement the last step, so no
     rejection path can consume a use. Reject percent > 100 at parse time.
  4. Add an idempotency key with a unique index so retries and crashes cannot double-spend
     or silently lose a use.
  5. Replace the test suite. Every current assertion is either a tautology or an assertion
     about a Mock's own configuration; the suite would pass against an empty implementation
     of redeem. At minimum: value assertions on apply_discount, pytest.raises on each
     rejection path with decrement.assert_not_called(), an injected clock, and one
     deterministic two-request interleaving test for the exclusion invariant.
  6. Add detection for what remains: a reconciliation job comparing consumed uses against
     discounted orders, and an alarm on uses_remaining < 0 and on failed-lookup rate.
```
