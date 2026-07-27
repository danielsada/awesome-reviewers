# operational-resilience-review.md

Fixture: `coupon_engine.py`  
Elapsed: 142s

---

```
Component:      coupon_engine.py — coupon parsing, validation, and discount application on the
                purchase path (redeem() is called with a code taken straight from an HTTP query
                parameter).
Dependencies:   coupon_store (critical, remote — find() and decrement() are network/database
                calls behind an injected object); the system clock via datetime.now()
                (critical, implicit); the caller's HTTP layer for input (untrusted).
                No dependency here is optional: if coupon_store is unreachable, redeem() has
                no defined behavior at all.
Blast radius:   Every checkout that carries a coupon code, and — because coupon_store calls are
                unbounded and share the caller's request-handling resources — every checkout
                behind the same worker pool, coupon or not. Money is directly affected: the
                discount percentage is attacker-controlled.
Target:         None stated. No latency budget, no availability objective, no measured capacity
                for coupon_store. Every judgement below about "acceptable" is therefore
                unanchored, which is itself a finding.
```

---

```
[CRITICAL] Integration points / Timeouts, coupon_engine.py:redeem (coupon_store.find,
           coupon_store.decrement)
Fault:        coupon_store gets slow rather than failing. A table scan on a hot campaign, a
              connection-pool queue on the database, a failover that leaves TCP connections
              established but unanswered. find() takes 30 seconds or never returns.
Propagation:  There is no timeout argument on either call and no deadline anywhere in this
              module. The calling thread/worker blocks for as long as the store cares to take.
              Checkout requests carrying coupons accumulate on the same worker pool that serves
              every other request in the process. Once the pool is consumed, requests with no
              coupon at all stop being served. A defect in an optional promotional feature has
              become a total checkout outage.
Outcome:      Users see checkout hang and then fail, including users who never touched a coupon.
              Duration equals the duration of the store problem plus however long the queue
              takes to drain; with no shedding, latency keeps climbing and it does not self-heal
              while load continues. Recovery requires the dependency to recover, and probably a
              restart to clear the backlog.
Fix:          Pass an explicit per-call deadline into redeem() and down into the store client:
              connect timeout 200ms, read timeout 500ms for find(), 500ms for decrement(),
              derived from measured p99 rather than round numbers, and strictly smaller than the
              checkout handler's own budget so the caller is never the one that gives up first.
              Cancel on expiry so the connection is released rather than orphaned. Give coupon
              lookups their own small connection/worker pool (see the isolation finding) so
              exhausting it cannot exhaust checkout. Exercise it with a fault-injecting store
              double that sleeps past the deadline, asserted as a test, not as a belief.
```

```
[CRITICAL] Degradation and fallbacks / Integration points, coupon_engine.py:parse_coupon_code
           and redeem (percent flows from input, never from the store)
Fault:        A user submits "SAVE-99-ABCD" instead of "SAVE-10-ABCD". This is not exotic; it is
              the first thing anyone tries.
Propagation:  percent is parsed out of the untrusted string and carried directly into
              apply_discount(). The coupon object returned by the store is consulted only for
              expires_at and uses_remaining. Its own discount value — if it has one — is never
              read and never compared. The token is a 4-to-12 character shared secret, so any
              leaked or published code becomes a blank cheque at any percentage up to 100.
Outcome:      Orders complete at arbitrary discounts, including free (percent=100), and they
              look entirely legitimate: valid code, valid campaign, successful redemption,
              decremented use. Nothing is user-visible as an error, which is exactly the problem.
              This does not self-heal and is not detected by any check in this file; it is found
              in the revenue reconciliation, days later.
Fix:          Treat the input percent as an assertion to verify, not a value to use. Read the
              authoritative percent from the stored coupon and discount with that. If the
              submitted percent disagrees, reject with InvalidCouponError and emit a metric —
              disagreement is a strong signal of tampering. This is the "plausible wrong answer
              is worse than an error" case, and it involves money, so it should fail closed.
              Add tests that assert a mismatched percent is rejected and that the stored value
              wins.
```

```
[CRITICAL] Retries / Idempotency, coupon_engine.py:redeem (uses_remaining check followed by
           decrement)
Fault:        decrement() times out after the store has already applied it. Or the user
              double-clicks "Apply". Or the load balancer retries an idempotent-looking POST. Or
              two requests for the same coupon arrive concurrently.
Propagation:  The check (`uses_remaining <= 0`) and the mutation (`decrement`) are two separate
              round trips with no atomicity, no conditional update, and no idempotency key.
              Concurrent callers all read uses_remaining=1 and all proceed. A retried decrement
              cannot be distinguished from a first attempt, so it decrements again. The human is
              a retry loop too: a hung checkout that the user refreshes consumes a use per
              refresh while returning an error each time.
Outcome:      Two failure directions, both bad and both silent. Over-redemption: a single-use
              coupon is redeemed by many users concurrently, unbounded by anything, with direct
              financial cost. Over-consumption: a user is charged full price while their coupon
              uses are burned by retries, generating support tickets that no log explains. No
              self-healing; correcting the counts needs a human with database access.
Fix:          Replace check-then-act with a single conditional atomic operation —
              `UPDATE ... SET uses_remaining = uses_remaining - 1 WHERE ... AND uses_remaining > 0`
              — and treat "zero rows affected" as exhausted. Carry a caller-supplied idempotency
              key (order id) so a repeat of the same logical redemption is a no-op returning the
              original result. Only then is decrement safe to retry at all; retry it at most
              twice, exponential backoff with full jitter, bounded by the remaining request
              deadline, and only for transport-level errors. Test with a store double that
              reports success after signalling a timeout.
```

```
[MAJOR] Circuit breaking and failing fast, coupon_engine.py:redeem (no handling of store errors)
Fault:        coupon_store raises — connection refused, pool exhausted, DNS failure, malformed
              response. This is the ordinary case, not the edge case.
Propagation:  redeem() catches nothing. The store's exception type escapes this module unchanged
              and unclassified. Callers almost certainly map InvalidCouponError to a 4xx and
              everything else to a 5xx, so a dependency outage is reported as an internal server
              error on checkout. Meanwhile every request continues to call the failing store at
              full rate for the entire outage, consuming caller resources on calls that are
              known to fail and denying the store the idle time it needs to recover.
Outcome:      Checkout returns 500 for every couponed request for the full duration of the store
              outage, and the store is held down by the traffic. Recovery is entirely dependent
              on the store; nothing here shortens it, and the sustained load lengthens it.
Fix:          Wrap store access in a circuit breaker keyed by dependency, opening after a failure
              ratio over a rolling window, half-opening with a small probe budget and ramping
              traffic back gradually rather than all at once. Decide the open-circuit behavior
              explicitly and write it down: either reject the coupon with a distinct
              "coupons temporarily unavailable" error that the UI can show while the purchase
              proceeds at full price, or block the purchase — but decided, not defaulted to a
              stack trace. Distinguish "coupon is invalid" (a user error, cheap, fail fast at the
              front) from "we cannot tell whether it is valid" (a system error). Exercise the
              open state routinely, not only during incidents.
```

```
[MAJOR] Circuit breaking and failing fast / ordering, coupon_engine.py:redeem →
        apply_discount (percent range validated after the use is consumed)
Fault:        A code like "SAVE-999-ABCD" arrives. The regex accepts `\d{1,3}`, so 101 through
              999 parse successfully; apply_discount rejects anything above 100.
Propagation:  redeem() performs the full sequence — parse, remote find, expiry check, exhaustion
              check, remote decrement — and only then calls apply_discount, which raises. The
              decrement has already been committed remotely. There is no compensating action, no
              try/finally, no saga. The same shape of hazard exists for anything that fails after
              redeem() returns: payment declines, the order is abandoned, the process is killed
              between decrement and response — the use is gone either way.
Outcome:      Coupon uses silently leak. Users who did nothing wrong find a coupon exhausted;
              users probing the endpoint can drain a campaign's uses without ever completing a
              purchase. It never self-heals; the counter only goes down.
Fix:          Validate everything derivable from the input before spending any remote work or
              committing any state: reject an out-of-range percent at parse time and tighten the
              regex so the two bounds agree rather than disagreeing across two functions.
              Then make consumption follow the money — reserve the use with a short-lived hold
              and confirm it once the order succeeds, or decrement only after payment, keyed by
              the idempotency key so it is safe under retry. Add an expiry-driven release for
              abandoned holds so a crashed checkout returns the use without a human.
```

```
[MAJOR] Isolation and blast radius / Overload, coupon_engine.py:redeem (no admission control
        on an unauthenticated, guessable lookup)
Fault:        Someone enumerates tokens. The keyspace is 4 to 12 characters of [A-Z0-9], and the
              short end is trivially brute-forced. Or a campaign goes out by email at 09:00 and
              every recipient submits the same code within the same minute.
Propagation:  Every submitted string that matches the regex — valid or not — becomes a round trip
              to coupon_store.find(). There is no rate limit, no per-user or per-IP budget, no
              concurrency cap, and no cache. A single actor drives unbounded read load against a
              store that is shared by all tenants and all campaigns, and those lookups occupy the
              same unbounded, untimed calls described above. The announcement case concentrates
              legitimate load into one second of one minute on a single hot key.
Outcome:      Coupon-store saturation degrades checkout for everyone, driven by one participant
              or one marketing send. Latency grows without limit rather than the rejection rate
              rising. Recovery waits for the attacker to stop or for someone to block them.
Fix:          Admission control at the entrance, where rejection is cheap: per-IP and per-account
              rate limits on redeem attempts, plus a global concurrency cap on outstanding store
              calls that sheds load with a fast rejection when full. Bound the coupon path to its
              own small pool so its saturation cannot reach the primary checkout path. Cache
              negative lookups briefly to blunt enumeration, and guard the hot-key case with
              single-flight so a thousand simultaneous lookups of one code become one store call.
              Add jitter to any client-side retry of a failed redemption so the announcement
              crowd does not re-converge.
```

```
[MAJOR] Evidence that any of this works, coupon_engine.py: the entire test block
Fault:        The suite is reported as passing and the component is considered tested. It is not.
              The tests assert almost nothing about behavior.
Propagation:  test_apply_discount_reduces_price computes `expected = apply_discount(price,
              percent)` and then asserts apply_discount equals it — a tautology that passes for
              any implementation, including one that returns the price unchanged or negates it.
              test_redeem_returns_discounted_price discards `result` entirely and asserts that a
              Mock attribute the test itself set is still what it set; it would pass if redeem()
              returned None or never called the store. test_redeem_does_not_explode asserts
              nothing whatsoever. Because store is a bare Mock, store.find() returns a truthy
              Mock automatically, so the "unknown coupon" branch is unreachable in these tests
              and would be equally unreachable in production if the real store ever returned
              something non-None-but-empty. Nothing tests: expiry rejection, exhaustion
              rejection, malformed input, out-of-range percent, that decrement is called exactly
              once, store raising, store hanging, or concurrent redemption.
Outcome:      Every resilience property claimed for this component is unverified, and the green
              suite actively suppresses the suspicion that would otherwise prompt someone to
              check. The critical percent-from-input defect above sits in code that the team
              believes is covered.
Fix:          Replace the tautologies with fixed expected values (`apply_discount(10000, 15) ==
              8500`), assert on redeem()'s return value, and assert call counts on the store.
              Add explicit cases for each rejection branch, including `find` returning None.
              Then add the tests that matter here: a store double that raises, one that sleeps
              past the deadline, one that times out and then reports the write succeeded, and a
              concurrency test that two simultaneous redemptions of a single-use coupon yield
              exactly one success. Induce these conditions routinely, not during incidents.
```

```
[MINOR] Steady state / correctness, coupon_engine.py:is_expired
Fault:        expires_at arrives timezone-aware from the store while datetime.now() is naive
              local time. Comparing them raises TypeError. Or they are both naive, the server
              runs in a non-UTC zone, and the boundary moves twice a year.
Propagation:  The TypeError escapes redeem() uncaught, taking the same unclassified path to a 500
              as store errors do. In the merely-skewed case there is no error at all: coupons
              expire hours early or late, consistently and invisibly, and differently across
              hosts whose clocks or zones differ.
Outcome:      Either every redemption for that campaign 500s, or the expiry boundary is quietly
              wrong — coupons honored after expiry, or rejected while still valid, generating
              support load nobody can reproduce.
Fix:          Use timezone-aware UTC throughout (datetime.now(timezone.utc)), and validate on the
              way in that expires_at is aware. Inject the clock so expiry is testable at the
              boundary rather than only via a hardcoded year 2000. Test one second either side.
```

```
[MINOR] Integration points, coupon_engine.py:normalize_code and redeem (no validation of
        inbound input or of the store's response)
Fault:        raw is None, or bytes, or a two-megabyte query string. Separately, the store
              returns a row where expires_at or uses_remaining is NULL, or a truncated object
              from a partially-migrated schema.
Propagation:  normalize_code calls .strip().upper() with no type guard and no length bound —
              None raises AttributeError, and a huge string is copied twice before the regex
              rejects it, letting a client drive memory and CPU cheaply. On the response side,
              `coupon.expires_at < datetime.now()` and `coupon.uses_remaining <= 0` both assume
              well-formed, non-null fields; a trusted dependency having a bad day sends bad data,
              and here that is an unhandled TypeError on the checkout path.
Outcome:      500s on inputs and data shapes that should produce a clean 4xx or a clean internal
              rejection, mixed into the same undifferentiated error bucket as genuine outages,
              which makes the real incident harder to see.
Fix:          Reject non-string input and anything longer than the maximum legal code (25
              characters) before touching it. Validate the store's response explicitly — required
              fields present, correct types, uses_remaining non-negative — and treat a violation
              as an internal error distinct from an invalid coupon.
```

```
[NOTE] Degradation visibility, coupon_engine.py: module-wide
Fault:        Everything above happens and nothing is measured.
Propagation:  There is no metric, no structured log, and no distinguishing signal between the six
              reasons redeem() can fail. Malformed code, unknown coupon, expired, exhausted,
              store down, and store slow are indistinguishable to an operator, and all of them
              collapse into one exception type or an escaped stack trace.
Outcome:      A degraded coupon system looks like a healthy one until revenue or support notices.
              Time-to-detect is measured in hours and time-to-diagnose in more.
Fix:          Emit a counter per rejection reason, a latency histogram per store call, and a
              distinct signal when the breaker opens or load is shed. Watch the ratio of
              "unknown coupon" to total as an enumeration detector, and the percent-mismatch
              counter from the critical finding above as a tamper detector.
```

---

```
Survives:      Syntactically malformed coupon codes — the regex is anchored with bounded
               quantifiers, so it rejects them cheaply and is not vulnerable to catastrophic
               backtracking. Expired and exhausted coupons are rejected when the store answers
               promptly with well-formed data. Negative and above-100 percentages cannot produce
               a discount (though see the ordering finding for what they cost first).
               Integer arithmetic in apply_discount rounds down and cannot produce a fractional
               cent.

Does not survive: A slow coupon_store — no timeout anywhere, so it consumes the caller and takes
               checkout down with it, including checkouts using no coupon. A failing
               coupon_store — the exception escapes unclassified as a 500, with no breaker, no
               degraded mode, and no defined policy. A user who edits the percentage in the URL —
               the discount is whatever they type, up to free, silently. Any retry or
               double-click of a redemption — non-idempotent decrement, no key, no atomicity.
               Two concurrent redemptions of a single-use coupon — check-then-act, both succeed.
               Token enumeration or a synchronized campaign launch — no rate limit, no shedding,
               no single-flight.

Amplifiers:    Unbounded blocking calls on a shared worker pool, which converts the store's
               problem into the whole process's problem. Absence of any breaker, so full traffic
               is sustained against a struggling dependency for the entire outage. Absence of
               rate limiting, so a single client sets the store's load. The human retry loop:
               each user refresh of a hung checkout is another untimed store call and another
               potential decrement. And the passing test suite, which is an amplifier of a
               different kind — it converts "we have not checked" into "we have checked," so
               none of the above gets looked at.

Needs a human: Coupon-use counts corrupted by double decrements or by uses burned on requests
               that then failed — no expiry, no reconciliation, no compensating path; the counter
               only goes down. Over-redemption of a single-use coupon by concurrent callers, and
               the financial exposure from attacker-chosen percentages — both discovered in
               reconciliation and unwound manually. A worker pool exhausted by hung store calls,
               which will need a restart even after the store recovers.

Highest-leverage next steps:
1. Take the discount percent from the stored coupon, not from the user's string, and reject
   mismatches. This is the one defect that is currently costing money on every request that
   exploits it, and the fix is a few lines.
2. Put an explicit deadline on every coupon_store call and give the coupon path its own bounded
   pool. This is what stops a promotional feature from being able to take checkout down, and it
   is the single change with the largest blast-radius reduction.
3. Make redemption atomic and idempotent: one conditional decrement keyed by order id, with the
   consumption tied to a successful purchase rather than to an unfinished request. This closes
   over-redemption, double-consumption, and the leak on the doomed-request path at once.
4. Wrap the store in a circuit breaker with gradual ramp-back, and decide and document what
   checkout does when coupons are unavailable — degrade to full price, or block. Then rehearse
   that path so it is not first executed during the incident.
5. Rewrite the test suite so it asserts behavior, then add the fault-injection cases: store
   raises, store hangs past the deadline, decrement times out after succeeding, two concurrent
   redemptions of one use. Until these exist, every claim in this review's "Fix" lines is a
   belief rather than a property.
```
