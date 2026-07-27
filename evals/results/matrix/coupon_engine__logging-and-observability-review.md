# logging-and-observability-review.md

Fixture: `coupon_engine.py`  
Elapsed: 111s

---

```
Component:        coupon_engine.py — coupon code parsing, validation, and discount
                  application, invoked from an HTTP request path.
Failure modes:    malformed/forged codes; unknown campaign+token; expired coupon; exhausted
                  coupon; store unreachable or erroring; decrement succeeding while the
                  redemption then fails (or vice versa); attacker-chosen discount percent
                  accepted; token brute-force/enumeration; non-string input.
Consumers:        nobody. There is no logger, no metric, no event, and no audit record in
                  this file. Intended consumers would be: on-call for store failures,
                  fraud/finance for redemption abuse, support reconstructing "why was my
                  coupon rejected", and security for enumeration detection.
Sensitive data in scope: the raw coupon code and its token component (a bearer credential —
                  possession of it is authorization to spend money), the campaign name,
                  price/order amounts, and whatever caller identity the HTTP layer holds.
```

---

```
[CRITICAL] Detectability, redeem() — entire function
Issue:    A financial state change (coupon_store.decrement) and every one of its four
          rejection paths produce no record of any kind. There is no logger in the module.
          The only trace of a redemption is the mutated counter in the store.
Scenario: Finance reports that campaign SUMMER issued 40% more discount than budgeted. The
          responder has four raised exceptions, no event stream, and a counter that only
          shows the current value. They cannot say how many redemptions occurred, when, from
          where, by whom, or how many were rejected. There is nothing to reconstruct from.
Fix:      Emit one structured event per outcome at the single exit point of redeem():
          coupon.redemption.succeeded / .rejected, with fields campaign, coupon_ref (see
          below), reason (malformed|unknown|expired|exhausted|percent_out_of_range),
          price_cents, discount_cents, uses_remaining_after, actor_id, trace_id. Success at
          INFO as the business record; rejections at INFO with a reason field, not at ERROR.
```

```
[CRITICAL] Content, parse_coupon_code() / normalize_code(raw)
Issue:    `raw` arrives directly from an HTTP query parameter (stated in the docstring) and
          is the most tempting value to log. It is simultaneously attacker-controlled
          (CWE-117) and a bearer credential (CWE-532). Nothing in the module defines how it
          may be recorded, and the natural first debugging line — log the code that failed —
          is both a credential leak and a log-injection vector.
Scenario: An incident happens; someone adds `log.info("bad coupon %s", raw)`. An attacker
          submits a code containing CRLF and a forged JSON record; the aggregator ingests
          fabricated `coupon.redemption.succeeded` events. Separately, every valid token that
          was fat-fingered once now sits in the log store, readable by anyone with log
          access, spendable by all of them.
Fix:      Make redaction structural before the first logger exists. Never log `raw` or
          `token`. Introduce `coupon_ref = campaign + ":" + sha256(token)[:12]` and log only
          that. For unparseable input log a fingerprint plus `len(raw)` and a character-class
          summary — never the value. If any raw fragment must be logged, escape control
          characters and newlines at the sink, not at the call site.
```

```
[CRITICAL] Integrity, redeem() — coupon_store.decrement(campaign, token)
Issue:    The redemption audit trail and the application's mutable state are the same object.
          The store row that records "this coupon was used" is writable, decrementable, and
          presumably resettable by the same application code. There is no append-only record
          of the act of redeeming.
Scenario: A bug (or an operator, or an attacker with app-level access) resets
          uses_remaining. There is no independent record that the coupon was ever redeemed,
          so the reconciliation between orders and coupon usage cannot be performed at all,
          and the tampering itself leaves no trace.
Fix:      Write an append-only redemption record (event stream or write-once table) shipped
          off-host, separate from the operational diagnostic log and from the counter.
          Retain per finance/legal requirement; state that period explicitly.
```

```
[MAJOR] Detectability, redeem() — percent taken from user input, never compared to the coupon
Issue:    `percent` comes from the code the caller supplied, not from the `coupon` returned by
          the store. Nothing records the requested percent alongside the coupon's authorized
          value, so a caller choosing their own discount is indistinguishable from a normal
          redemption in every downstream system.
Scenario: An attacker who learns any valid campaign+token submits SUMMER-99-XYZ123. It
          validates, decrements, and returns a 99% discount. No alert, no anomalous log line,
          no metric. Discovery happens weeks later via a revenue variance report, and the
          responder still cannot enumerate which orders were affected.
Fix:      Beyond fixing the authorization bug, log both values — `percent_requested` and
          `percent_authorized` — on every redemption, and alert on any record where they
          differ. Emit a counter `coupon.percent_mismatch` and treat nonzero as an incident.
```

```
[MAJOR] Detectability, redeem() — no signal on token enumeration
Issue:    The token is 4–12 alphanumerics and is the entire secret. `coupon is None` (failed
          guess) is silent, as is `malformed coupon code`. Failed authorization attempts are
          not counted, not logged, and not rate-limit-observable.
Scenario: An attacker scripts guesses against a short-token campaign. Millions of failed
          lookups produce zero records. The first evidence is a successful redemption that
          looks exactly like a legitimate one. This is OWASP A09 in its plainest form:
          logging only the successes.
Fix:      Emit `coupon.lookup.failed` with campaign, coupon_ref, source_ip, actor_id.
          Alert on the *symptom* — failure rate per source or per campaign above baseline —
          via a metric, not by counting log lines.
```

```
[MAJOR] Detectability, redeem() — decrement then apply_discount ordering
Issue:    `apply_discount` can raise `percent out of range` (the regex admits `\d{1,3}`, so
          0–999, while apply_discount rejects >100) *after* `coupon_store.decrement` has
          already run. A use is consumed, the caller gets an error, and no record exists of
          the inconsistency. There is also no invariant check anywhere that redemptions
          reconcile with discounts granted.
Scenario: Codes like SAVE-150-ABCD silently burn customers' coupon uses. Support gets
          "my coupon says it's used but I got no discount". The responder has no event
          showing decrement-without-discount, and cannot even count how often it happened.
Fix:      Validate percent before mutating state. Additionally emit
          `coupon.redemption.inconsistent` (WARN, requires trending) whenever a decrement is
          not followed by a completed discount, and add a periodic reconciliation job that
          logs when redemption counts and order discounts disagree.
```

```
[MAJOR] Detectability, redeem() — coupon_store.find / decrement failures unhandled
Issue:    Any exception from the store (unreachable, timeout, serialization error)
          propagates uncaught and unlogged out of redeem(), indistinguishable at this layer
          from InvalidCouponError to anything that catches broadly. No degraded-state signal
          exists. `decrement`'s outcome is never checked — a no-op or failed write returns
          normally and the discount is granted anyway.
Scenario: The coupon store degrades and `decrement` starts silently failing. Every coupon
          becomes infinitely reusable. The system believes nothing is wrong; the dashboard is
          green; discovery is a customer bragging on social media.
Fix:      Catch store errors distinctly, log `coupon.store.unavailable` at ERROR with
          operation, campaign, coupon_ref, duration_ms, and error type (not the raw
          exception text, which may embed a connection string). Verify decrement's effect and
          emit an ERROR if it did not take.
```

```
[MAJOR] Context and correlation, redeem(raw_code, price_cents, coupon_store)
Issue:    No correlation identifier reaches this code. The signature carries no request
          context, and there is no ambient/contextvar mechanism, so any future record here is
          untieable to the HTTP request, the order, the session, or the actor.
Scenario: An order is discounted twice. The responder finds the order in the order service
          and cannot find the corresponding coupon activity, because no shared identifier
          exists between the two. Every question becomes a timestamp-window guess.
Fix:      Establish trace context at the HTTP boundary (W3C traceparent), carry it
          implicitly, and attach trace_id, span_id, actor_id, order_id, service, version, and
          environment to every record emitted here. Do not pass it by hand as a parameter to
          each function.
```

```
[MAJOR] Structure, is_expired() — `datetime.now()`
Issue:    Naive local-time comparison against `coupon.expires_at`. The expiry decision is
          both timezone-ambiguous and unrecorded: nothing captures what "now" was, what
          expires_at was, or which host decided.
Scenario: A customer insists their coupon was valid. Two app hosts in different regions
          disagree about expiry; one accepts, one rejects. With no record of the compared
          values and no zone on the timestamps, the responder cannot determine which host
          decided, or whether the boundary or the clock was at fault. DST transitions produce
          an hour of unexplainable rejections.
Fix:      Use timezone-aware UTC (`datetime.now(timezone.utc)`). On rejection log
          `expires_at` and `evaluated_at` as explicit UTC ISO-8601 fields alongside
          service instance/host, so the decision is reproducible.
```

```
[MAJOR] Content, InvalidCouponError messages returned to the caller
Issue:    The exception message is currently the *only* information the system produces about
          a failure, so it is simultaneously the user-facing response and the diagnostic
          record. It is also differential: "unknown coupon" vs "coupon expired" vs "coupon
          exhausted" tells an attacker which tokens are real.
Scenario: An enumerator distinguishes valid-but-expired tokens from nonexistent ones purely
          from the error text, and support still cannot correlate a user's screenshot to any
          internal record.
Fix:      Return a generic message plus an opaque `incident_ref` to the caller; log the
          detailed reason, campaign, and coupon_ref against that same ref. The user gets a
          reference; the log gets the detail.
```

```
[MINOR] Levels and alerts, module-wide
Issue:    No level convention, no metrics, and no alert definitions exist for a
          revenue-affecting component. There is nothing on which alerting could be built.
Scenario: Redemption failure rate goes from 2% to 90% after a campaign misconfiguration.
          Nothing fires.
Fix:      Document the convention (ERROR = human action required; WARN = handled anomaly
          worth trending; INFO = business record; DEBUG = off in production). Emit counters
          `coupon.redemption.{succeeded,rejected}` labelled by reason and alert on the
          user-visible symptom — rejection rate per campaign — not on internal causes.
```

```
[MINOR] Logging as production code, redeem() and parse_coupon_code()
Issue:    Field sizes are unbounded at the boundary. `raw` is unvalidated in length before
          `normalize_code` and would be unbounded in any record derived from it. A caller
          sending a multi-megabyte query parameter produces a multi-megabyte record.
Scenario: An attacker floods oversized codes; the log pipeline saturates and drops records
          during the very window the attack is happening.
Fix:      Reject/truncate `raw` above a fixed length before any processing, cap all
          string fields at the sink, and rate-limit/aggregate the `coupon.lookup.failed`
          event so a brute-force campaign cannot exhaust log volume.
```

```
[MINOR] Sustained usefulness / detection never exercised — test suite, all six tests
Issue:    The suite does not exercise a single failure path — no test for malformed input,
          unknown coupon, expired coupon, exhausted coupon, out-of-range percent, or store
          error. These are exactly the paths where all the missing records must live, so any
          logging added will be untested code on the critical path. Three tests assert
          nothing meaningful: test_apply_discount_reduces_price compares the function to
          itself; test_redeem_returns_discounted_price discards `result` and asserts on the
          mock's own input attribute; test_redeem_does_not_explode has no assertion. Because
          `coupon_store` is a bare Mock, `find` never returns None and `decrement` can never
          fail, so the None and error branches are unreachable in test.
Scenario: Logging is added to the rejection paths; a null reference or format error inside
          one of those statements is never executed by CI and first throws in production,
          inside the handler for the failure it was meant to report.
Fix:      Add tests per rejection path asserting both the raised error *and* the emitted
          record (event name, reason field, absence of the raw token). Assert
          `redeem(...) == 4500` in the success case. Add a test where the log sink raises,
          asserting the redemption still completes.
```

```
[NOTE] Content, retention
Issue:    No retention period is stated for anything. Redemption records will tie an actor to
          a purchase amount and are personal data in most jurisdictions.
Fix:      Set and document distinct retention for the diagnostic stream (short) and the
          audit trail (per finance/legal), with secure disposal at the end.
```

---

```
Would go unnoticed: Every failure this component can have. Specifically: token
                    enumeration at any volume; a caller choosing their own discount percent;
                    the coupon store silently failing to decrement, making every coupon
                    infinitely reusable; decrement-without-discount burning customers' uses;
                    the store being unreachable; expiry decisions flipping across hosts or
                    DST; a campaign misconfigured so that 100% of redemptions fail. None of
                    these produce a signal that reaches any human or system.

Cannot reconstruct: Whether a given coupon was ever redeemed, when, by whom, from where, and
                    for how much. How many attempts preceded a success. Which request or
                    order a redemption belongs to. Why a specific customer was rejected.
                    Which host or build made an expiry decision, and against what clock.
                    Whether the discount granted matched the discount authorized.

Must not be kept:   The raw coupon code and its token component — a bearer credential and
                    attacker-controlled text, currently undefended by any redaction or
                    neutralization convention because no logging exists yet. This is the one
                    value every future author will reach for first.

Highest-leverage next steps:
1. Add the redemption event at redeem()'s exits — success and all four rejection reasons —
   with campaign, coupon_ref (hashed token), percent_requested, percent_authorized,
   price_cents, discount_cents, actor_id, trace_id. This alone converts every finding above
   from invisible to investigable.
2. Establish the redaction rule structurally *before* the first logger lands: raw code and
   token are never loggable; only coupon_ref is. Enforce it at the sink, not by convention.
3. Propagate W3C trace context from the HTTP boundary into this module implicitly, and stamp
   service/version/instance/environment on every record.
4. Move percent validation ahead of decrement, and alert on the
   percent_requested != percent_authorized counter and on rejection-rate-by-reason.
5. Split the append-only redemption audit trail from the diagnostic stream, ship it off-host,
   and give each an explicit retention period.
6. Add failure-path tests that assert on the emitted records, plus one where the log sink
   itself raises. Then deliberately fire the enumeration alert once to confirm it arrives.
```
