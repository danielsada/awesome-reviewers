# operational-resilience-review.md

Fixture: `PaymentService.java`  
Elapsed: 115s

---

```
Component:      PaymentService — synchronous card authorization (charge), batch reconciliation
                (reconcile), and bulk retry of failed transactions (retryFailed).
Dependencies:   GatewayClient (external card gateway — CRITICAL, no known timeout, no breaker,
                no bulkhead); LedgerRepository (system of record for money movement — CRITICAL,
                called after the money has already moved); java.util.logging → shared
                multi-team log aggregation platform (treated as fire-and-forget, is in fact a
                synchronous integration point on the critical path and a data egress point);
                Transaction.dump()/serializeFullHistory() (unbounded local/remote work of
                unknown cost).
Blast radius:   Every cardholder transaction on this instance. A slow gateway consumes all
                request threads, so the whole payment path stops. retryFailed against a
                struggling gateway amplifies load onto the one dependency that must recover.
                Separately, cardholder PANs and plaintext passwords are being written into a
                log platform many teams can query — the blast radius there is every person
                with query access, and it is not recoverable by rollback.
Target:         None stated in code. Payment authorization is normally held to a high
                availability objective with a sub-second user-facing latency budget; nothing
                here encodes or enforces either.
```

---

```
[CRITICAL] Integration points / Isolation, PaymentService.charge → gateway.submit + ledger.record
Fault:        gateway.submit succeeds — the card is charged — and then ledger.record throws,
              or the process is killed, or the ledger write times out. This will happen; the
              window between the two calls is unprotected.
Propagation:  The exception is caught by `catch (Exception e)` with an empty body and the
              comment "nothing useful we can do here". Control falls through to
              `PaymentResult.rejected("unknown")`. The caller is told the payment failed.
              The customer's card was charged. No ledger row exists, so reconciliation cannot
              find it either — the transaction is invisible to every downstream repair
              mechanism.
Outcome:      Silent money loss with no record. The user sees a rejection and very likely
              retries, charging the card a second time. Does not self-heal; the only recovery
              is a human comparing gateway settlement files against a ledger that never knew
              the charge existed. This is the "plausible wrong answer is worse than an error"
              case, applied to money.
Fix:          Make the charge idempotent end to end: generate an idempotency key per
              PaymentRequest, pass it to gateway.submit, and write an intent row to the ledger
              *before* submitting. On any post-submit failure, do not report rejection —
              return an indeterminate/pending result and enqueue the reconciliation of that
              idempotency key to a bounded, durable queue. Never swallow the exception: log
              (without PAN) and rethrow or convert to an explicit PENDING state. Exercise this
              by killing the process between submit and record in a test, and by injecting
              ledger failures under load, asserting no charge is ever reported as rejected.
```

```
[CRITICAL] Timeouts, PaymentService.charge → gateway.submit(request) (and ledger.record)
Fault:        The gateway does not return an error; it becomes slow — thirty seconds, or never.
              This is the normal failure mode of a card gateway under stress.
Propagation:  There is no timeout anywhere in this class and no evidence of one being
              configured. Each in-flight charge holds a request thread and a connection for
              the full duration. Under any steady arrival rate, threads accumulate until the
              container's pool is exhausted. At that point requests unrelated to the gateway —
              reconcile, health endpoints, anything else sharing the pool — also stop being
              served. A remote problem has become a local resource shortage.
Outcome:      Total loss of the payment path, and probably of everything colocated with it,
              lasting as long as the gateway is slow plus however long the queue takes to
              drain. Does not self-heal quickly; typically needs a restart.
Fix:          Set an explicit connect and read timeout on GatewayClient derived from observed
              p99 authorization latency (a concrete starting point: 2s connect, 5s read), and
              a shorter timeout on ledger.record. Establish a request deadline at the entry
              point and propagate it inward so each call gets the remaining budget, not a
              fixed value. Define the on-timeout behavior explicitly — for an authorization
              the correct answer is PENDING, not rejected, per the finding above. Verify with
              a fault injector that holds the gateway socket open and asserts thread pool
              occupancy stays bounded.
```

```
[CRITICAL] Retries, PaymentService.retryFailed(List<Transaction>)
Fault:        A gateway incident produces a large batch of failed transactions. retryFailed is
              invoked over that list.
Propagation:  The loop is unbounded in every dimension: no cap on list size, no delay between
              iterations, no backoff, no jitter, no ceiling on total elapsed time, no check of
              gateway health, and no circuit breaker. It fires the entire backlog at the
              gateway as fast as the loop can spin — and the size of the backlog is
              proportional to how badly the gateway was just failing. The worse the outage,
              the harder this hits the dependency during its recovery window. If several
              instances run this concurrently, or if it is on a fixed schedule, every instance
              hits at the same instant. Each iteration also calls serializeFullHistory(), so
              CPU and heap pressure scale with the same backlog.
Outcome:      The gateway is re-downed just as it recovers, or this service is rate-limited or
              blocked by the gateway. The retry storm extends the outage rather than resolving
              it. Actively anti-self-healing: recovery triggers the next failure.
Fix:          Replace the loop with a rate-limited, bounded worker: a hard cap on attempts per
              transaction and a total time bound; exponential backoff with full jitter between
              attempts; a concurrency limit and a requests-per-second limit on the gateway
              call; a circuit breaker consulted before each submit that short-circuits while
              open and ramps traffic gradually on close. Retry only error classes that can
              plausibly succeed on repeat — a deterministic decline must not be retried. Every
              resubmit must carry the original idempotency key. Confirm retry exists at this
              layer *only*; if GatewayClient also retries internally, remove one of them.
              Exercise by replaying a realistic backlog against a gateway stub that fails then
              recovers, asserting the recovery ramp is gradual.
```

```
[CRITICAL] Degradation / data handling, PaymentService.charge, log.info("Authenticating ...")
Fault:        This line executes on every single request. It is not a failure mode; it is the
              steady state.
Propagation:  The full PAN (request.getCardNumber()) and the plaintext password are written at
              INFO into logs shipped to a shared aggregation platform queryable by many teams.
              The preceding line, `log.info("Received payment request: " + request.toString())`,
              very likely repeats the whole payload including CVV depending on toString().
              Propagation here is not resource exhaustion — it is data egress. It spreads to
              every index, every replica, every backup, every downstream export, and every
              person with query access, and it spreads *permanently*: logs cannot be rolled
              back.
Outcome:      Cardholder data and credentials disclosed to a broad internal audience and
              retained for the platform's retention period. This is a reportable compliance
              failure (PCI DSS prohibits storing PAN in logs outright, and CVV/authentication
              data may never be stored post-authorization). Cannot self-heal; remediation
              means log purging across the platform, credential rotation, card reissue, and
              disclosure. Highest-urgency item in this review.
Fix:          Delete both log lines as written. Never log the password at all. If a card
              reference is needed, log only the last four digits or a gateway token, never the
              PAN and never the CVV. Give PaymentRequest a toString() that redacts every
              sensitive field by construction so no future caller can leak it accidentally.
              Add a pre-merge check (static analysis or a unit test asserting the redacted
              toString) so this cannot regress, and scan existing log retention for prior
              exposure. Note that request.getCustomerNote() in the validation-failure log is
              free-text attacker-controlled input — do not log it unescaped either; it is both
              a possible PII carrier and a log-injection vector into the shared platform.
```

```
[MAJOR] Integration points, PaymentService.charge, log.* on the critical path
Fault:        The shared log aggregation platform becomes slow, or its local appender's buffer
              fills, or the disk it writes to fills.
Propagation:  java.util.logging handlers are synchronous by default. Every log call in charge
              becomes a blocking call on the critical path, with no timeout — the same
              mechanism as the gateway finding, via a dependency nobody classified as one.
              Because these calls are string-concatenated at the call site, the cost is paid
              even when the level is disabled.
Outcome:      Payment latency tracks logging-platform latency; in the worst case payments stop
              because logging stopped. Users experience failed payments caused by an
              observability system that is, by any reasonable classification, optional.
Fix:          Treat logging as a non-critical integration point and isolate it: asynchronous
              appender with a *bounded* queue and an explicit drop-on-full policy, so log
              backpressure can never reach the payment path. Ensure a full disk or unreachable
              collector degrades to dropped log lines, not blocked threads. Verify by filling
              the appender queue under load and asserting charge latency is unaffected.
```

```
[MAJOR] Isolation and blast radius, PaymentService.retryFailed / reconcile vs. charge
Fault:        A reconciliation or retry batch runs while live authorizations are being served.
Propagation:  All three methods share the same GatewayClient, the same connection pool, and
              the same thread pool. Bulk background work — which is latency-insensitive and
              whose failure is tolerable — competes for the exact resources the
              latency-critical, revenue-bearing charge path needs. A large retry batch will
              consume every gateway connection, and live charges then queue behind
              non-urgent work.
Outcome:      Live payments fail or time out because of background housekeeping. From the
              user's perspective, an internal batch job caused a checkout outage.
Fix:          Bulkhead the two workloads: separate GatewayClient instances with separate
              connection pools and separate executors, sized so that batch work has a small
              fixed share and can never starve the interactive path. Give batch work its own,
              lower concurrency limit and its own circuit breaker state. Load-test with a
              saturating retry batch running concurrently with live traffic and assert charge
              p99 stays within budget.
```

```
[MAJOR] Overload and back-pressure, PaymentService.reconcile / retryFailed (List parameters)
Fault:        The caller passes a list far larger than expected — a day's backlog, or the
              result of an unbounded query after an incident.
Propagation:  Both methods accept an unbounded List and iterate all of it in one call, holding
              it entirely in memory. reconcile calls t.dump() and retryFailed calls
              t.serializeFullHistory() per element — unbounded string materialization
              proportional to per-transaction history. There is no chunking, no checkpoint, no
              deadline check, and no way to stop partway. Heap pressure grows with backlog
              size, and backlog size grows during incidents.
Outcome:      OutOfMemoryError or GC death spiral during exactly the incident the batch was
              meant to clean up, taking down the payment path colocated in the same JVM. On
              crash, all progress is lost and a restart repeats the same work from the start —
              a non-resumable job that gets larger each time it fails.
Fix:          Stream in bounded pages (cursor or keyset pagination) with an explicit page size;
              checkpoint progress after each page so the job is resumable and safe to re-run;
              check a deadline between pages and stop cleanly; cap the size of any serialized
              dump. Apply a concurrency/rate limit so paging does not simply reintroduce the
              retry storm. Test with a backlog an order of magnitude above the expected worst
              case.
```

```
[MAJOR] Evidence / observability, PaymentService.charge, catch (GatewayException e) and
        catch (Exception e)
Fault:        Any gateway or unexpected failure occurs.
Propagation:  Both handlers discard the exception entirely. GatewayException collapses timeout,
              connection-refused, decline, malformed-response, and auth-failure into the single
              opaque string "gateway error"; the generic handler logs nothing at all. There is
              no signal distinguishing "the gateway is down" from "this card was declined",
              which are opposite conditions requiring opposite responses. Nothing here can
              drive a circuit breaker, an alert, or a retry decision, because the information
              needed to make those decisions is destroyed at the catch site.
Outcome:      An outage is indistinguishable from normal decline volume until customers
              complain. Mean time to detection is measured in customer support tickets.
              Every mechanism recommended elsewhere in this review is unimplementable without
              this classification.
Fix:          Classify errors at the catch site into retryable-transient (timeout, connection
              reset, 5xx) versus terminal (decline, invalid card, 4xx), and return distinct
              results for each. Log the exception with stack trace and a correlation ID — with
              no cardholder data. Emit metrics per outcome class (success, decline, timeout,
              transport error) plus a latency histogram; these are the inputs the breaker and
              the alerting need. Never leave an empty catch block on a money path.
```

```
[MAJOR] Integration points, PaymentService.charge — no validation of GatewayResponse
Fault:        The gateway returns HTTP 200 with a truncated, empty, or malformed body — a
              trusted dependency having a bad day, or a proxy returning an error page.
Propagation:  response is passed straight to ledger.record and
              response.getReference() is returned with no null check and no validation. A null
              reference propagates into the ledger as a corrupt row, or throws NPE — which is
              then swallowed by the empty `catch (Exception e)`, reproducing the CRITICAL
              silent-loss finding.
Outcome:      Corrupt or missing ledger entries for real charges, discovered later during
              financial reconciliation, requiring manual repair.
Fix:          Validate the response before acting on it: non-null reference, expected status,
              amount and currency matching the request. Reject and treat as indeterminate
              (not rejected) if validation fails. Assert on responses from a stubbed gateway
              returning empty, truncated, and mismatched-amount bodies.
```

```
[MINOR] Circuit breaking, PaymentService — no breaker on GatewayClient
Fault:        The gateway is persistently failing or timing out.
Propagation:  charge and retryFailed continue to send traffic at full rate for the entire
              outage. Each call consumes a thread for the full timeout duration before
              failing, so the caller pays the maximum cost for a call it could have known
              would fail. The traffic also delays the gateway's own recovery.
Outcome:      The service fails slowly instead of fast, holding resources it could have
              released, and prolongs the dependency's outage.
Fix:          Wrap GatewayClient in a circuit breaker keyed on transport-level failures only
              (never on declines). Fail fast while open; on half-open, admit a small number of
              probes and ramp traffic gradually rather than restoring full load at the first
              success. Note that per-instance breaker state means the gateway still receives
              the aggregate of every instance's probing — size the probe rate with the fleet
              size in mind. Exercise the open and half-open paths in tests, not only in
              production incidents.
```

```
[MINOR] Self-inflicted load, PaymentService.retryFailed — invocation timing
Fault:        retryFailed is triggered on a fixed schedule, or on a fixed delay after failure,
              across every instance.
Propagation:  Identical intervals across instances converge into a synchronized wave aimed at
              a gateway that is by definition already unhealthy. Combined with the absence of
              jitter inside the loop, everything that failed together comes back together.
Outcome:      Recurring load spikes at predictable moments, each capable of re-downing a
              recovering dependency.
Fix:          Randomize the schedule offset per instance, apply full jitter to all backoff,
              and coordinate the retry budget across instances (a shared token bucket) rather
              than letting each instance independently decide it is a reasonable time to
              retry everything.
```

```
[MINOR] Steady state, PaymentService.retryFailed / reconcile — logging cost per item
Fault:        A large batch runs.
Propagation:  expensiveStateDump(t) → t.serializeFullHistory() is called eagerly for every
              transaction as an argument to log.log, so the full serialization cost is paid
              even if INFO is disabled. reconcile does the same with t.dump(). This inflates
              log volume on the shared platform by a per-transaction history dump — a cost
              borne by every other team on that platform, and a likely carrier of the
              cardholder data the redaction fix above is meant to eliminate.
Fix:          Guard with a level check or use a supplier-based logging API so the dump is never
              computed unless it will be emitted; drop the full dump from routine INFO logging
              entirely and keep it behind an explicit debug flag. Re-audit dump() and
              serializeFullHistory() for cardholder data before they are logged anywhere.
```

```
[NOTE] Degradation, PaymentService — no defined behavior when the gateway is unavailable
Fault:        The gateway is down for an extended period.
Propagation:  There is no store-and-forward path, no defined reduced-functionality mode, and
              no statement of what the user is told. The only behavior is per-request failure.
Fix:          Decide and document the degraded mode: whether authorizations can be durably
              queued for later submission (with the correctness and expiry implications
              stated), what the customer sees, and how the degraded state is surfaced in
              monitoring so nobody mistakes a degraded system for a healthy one.
```

```
[NOTE] Change and deployment, PaymentService — no graceful shutdown handling
Fault:        A deploy or scale-in terminates the process while charges are in flight and a
              retry batch is mid-loop.
Propagation:  In-flight gateway calls are abandoned with no record (see the CRITICAL
              idempotency finding), and the retry loop stops at an arbitrary, unrecorded
              index.
Fix:          Stop accepting new work on shutdown, allow in-flight authorizations a bounded
              drain period, checkpoint batch progress, and ensure correctness does not depend
              on graceful shutdown, because sometimes the process is simply killed. The
              write-intent-first pattern makes the ungraceful case recoverable.
```

```
[NOTE] recordSettlement — the one thing built correctly
Observation:  Stable field names, a structured key=value shape, scalar arguments only, and a
              doc comment that accurately states no cardholder data is included. Contrast this
              with charge(), which does the opposite on every request. This method is the
              pattern the rest of the class should follow. One improvement: currency and
              settlementId are unvalidated free-form strings interpolated into a structured
              line — validate or escape them so a stray delimiter cannot corrupt the finance
              dashboard's parsing.
```

---

```
Survives:      Well-formed invalid input (non-positive amount, null card number) is rejected
               cheaply at the front, before any remote call — correct admission-control
               placement. GatewayException is at least distinguished from success. Settlement
               events are emitted in a stable, non-sensitive, structured form.

Does not survive:
               - A slow (not failing) gateway: no timeouts anywhere, so thread exhaustion
                 stops the entire payment path.
               - A failure between gateway.submit and ledger.record: the customer is charged,
                 told it was rejected, and no record exists anywhere.
               - A gateway outage that produces a backlog: retryFailed re-downs the gateway
                 during recovery.
               - A large or unbounded batch: OOM in the same JVM as live payments, with no
                 resumability.
               - A slow logging platform: logging blocks the payment path.
               - Any current day at all: PANs and plaintext passwords are being written to a
                 shared, broadly queryable log platform on every request.

Amplifiers:    retryFailed's unbounded, unjittered, breaker-less loop, whose intensity scales
               with the severity of the outage it responds to; per-item full-history
               serialization computed eagerly for logs; shared connection and thread pools
               that let batch work starve live traffic; empty catch blocks that hide the
               signal a breaker or an alert would need.

Needs a human: Every charge lost in the submit/record gap — invisible to reconciliation, only
               findable by comparing gateway settlement files to a ledger that never recorded
               it. Thread-pool exhaustion from the untimed gateway call, which typically needs
               a restart. Recovery from the logged PAN/password exposure: log purge across the
               shared platform, credential rotation, card reissue, and compliance disclosure —
               unrecoverable by rollback.

Highest-leverage next steps:
1. Remove the PAN and password from the logs today, redact PaymentRequest.toString() by
   construction, add a regression test, and start the exposure assessment on existing
   retention. This is the only finding whose damage is already accruing and cannot be undone.
2. Make charge idempotent and crash-safe: idempotency key, ledger intent written before
   submit, and never report a rejection for a post-submit failure — return PENDING and enqueue
   for resolution. Delete the empty catch block.
3. Put explicit timeouts on the gateway and ledger calls, propagate a request deadline, and
   verify under an induced slow-dependency test that thread occupancy stays bounded.
4. Rebuild retryFailed as a bounded, jittered, rate-limited, breaker-gated, resumable worker
   on its own isolated pool; page reconcile and retryFailed instead of taking unbounded Lists.
5. Classify gateway errors and emit per-outcome metrics, then add the circuit breaker with
   gradual ramp on top of that classification — and exercise the open, half-open, and fallback
   paths routinely, so their behavior is a property rather than a belief.
```
