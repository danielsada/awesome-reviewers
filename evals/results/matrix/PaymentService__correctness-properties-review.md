# correctness-properties-review.md

Fixture: `PaymentService.java`  
Elapsed: 220s

---

# Correctness Properties Review — `PaymentService.java`

```
State variables:
  G[ref]      : gateway-side charge records (authoritative for money movement).
                Written by gateway.submit / gateway.resubmit. Never read by this code
                except via the single GatewayResponse returned in-band.
  L[ref]      : ledger rows. Written by ledger.record. Read by nothing here.
  A           : log aggregation platform contents. Durable, append-only, multi-tenant
                readable, long retention. Written by every log.* call in this file.
                This is persistent distributed state, not a side channel.
  R           : PaymentResult handed to the caller = caller's belief about G and L.
  i           : loop position in retryFailed / reconcile. Lives only on the stack;
                lost on throw, on crash, on redeploy.
  failed[]    : caller-supplied set of "failed" transactions. Defined by client-observed
                failure, not by G.
  t.state     : Transaction state owned elsewhere; matches() compares G vs L for one t.
  env         : JUL level config (default INFO ⇒ every log.fine here is suppressed),
                gateway timeout, client HTTP timeout, deployed version, clock.
  in-flight   : implicit — whether a submit whose caller timed out is still executing.

Type invariant (as written):
  amountCents ∈ 1 .. Long.MAX_VALUE          (only lower bound enforced)
  cardNumber  ≠ null                          (no format/length/Luhn constraint)
  PaymentResult ∈ {accepted(ref), rejected(reason)} where reason ∈ {"invalid request",
                "gateway error", "unknown"}. "unknown" is representable and has no
                defined relationship to G — it means "the money may or may not have moved."
  There is no state in the type system distinguishing "not charged" from
  "charged but unrecorded". That absence is the root of findings 2 and 3.

Invariants:
  I1. Conservation: every record in G has exactly one corresponding row in L, and the
      amounts agree.
  I2. Uniqueness: for a given payer intent, at most one record exists in G.
  I3. Confinement: no PAN, CVV, expiry, password, or other credential ever enters A.
  I4. Agreement: R is accepted(ref) iff ref ∈ G; R is rejected iff the intent produced
      no record in G.
  I5. Referential integrity: accepted(ref) ⇒ ref ≠ null and ref ∈ G ∩ L.
  I6. Validation precedes side effect: no request failing isValid reaches the gateway.
  I7. Boundedness: retry attempts per transaction have a ceiling; log volume per request
      has a ceiling.
  I8. Detectability: any violation of I1 or I2 is surfaced to a human or a repair job.
  I9. Log integrity: one emitted event = one logical event; fields are not forgeable by
      request-controlled data.

Liveness:
  L1. Every charge() terminates with an R that either agrees with G or leaves durable
      evidence sufficient to reconstruct G.
  L2. Every transaction in failed[] eventually reaches a terminal state (settled or
      abandoned), exactly once.
  L3. Every record in G eventually appears in L (eventual conservation), via some repair
      path that exists.

Transitions (written):
  T1. validate       enabled always; effect: R := rejected, or proceed.
  T2. gateway.submit enabled after T1; effect: G += {ref}. NOT atomic with T3.
  T3. ledger.record  enabled after T2 returns; effect: L += {ref}.
  T4. log emit       enabled always; effect: A += line.
  T5. resubmit       enabled for every t in failed[], unconditionally; effect: G += {ref'}.
Transitions (supplied by the environment, not written):
  T6.  crash / OOM / SIGKILL / pod eviction between T2 and T3.
  T7.  ledger.record throws an unchecked exception.
  T8.  gateway.submit times out client-side after the gateway has already captured.
  T9.  caller times out and retries while the first charge() is still inside T2.
  T10. two handlers run T2 concurrently for the same payer intent.
  T11. retryFailed throws at i=k, aborting k+1..n; operator re-runs from i=0.
  T12. JUL level is changed to FINE, or an appender defaults to ALL.
  T13. settlementId contains a newline or an `=`-delimited token.
```

---

```
[CRITICAL] I3 Confinement violated unconditionally, PaymentService.charge
Property: no credential or cardholder datum is ever written to A.
Trace:
  Initial: A = {}, request r with password="hunter2", cardNumber="4111111111111111".
  1. charge(r) executes log.info("Received payment request: " + r.toString()).
     A now contains whatever PaymentRequest.toString() renders — by default for a DTO,
     every field, including the PAN and password.
  2. charge(r) executes the second log.info, which concatenates getPassword() and
     getCardNumber() explicitly. No level guard, no redaction, no sampling.
     A += "Authenticating customer a@b.com with password hunter2 card 4111111111111111".
  3. A is shipped to a platform many teams can query. Retention is months.
  Violated: I3, on every single successful and unsuccessful request, at INFO.
Impact: cleartext account passwords and full PANs are now in a shared, long-retention,
  broadly-readable store. This is a reportable PCI DSS 3.x breach (PAN storage after
  authorization / unreadable-storage requirements) and a credential compromise for every
  customer who transacted since deploy. Nothing detects it; log pipelines do not alarm on
  their own contents. The blast radius is every reader of the aggregation platform plus
  every backup of it. Note the same exposure via t.dump() in reconcile and
  t.serializeFullHistory() in retryFailed, and via free-text getCustomerNote().
Fix: delete both log.info credential/PAN emissions now; treat existing log data as
  compromised (purge indices, rotate affected passwords). Then make it unrepresentable
  rather than merely removed: wrap the PAN in a `Pan` value type whose toString() returns
  "****1111" and which has no accessor returning the raw digits except at the gateway
  boundary; do the same for `Secret` around the password; override
  PaymentRequest.toString() to emit only id + last4 + amount, and pin it with a test.
  Add a scrubbing appender as defence in depth, not as the primary control.
  Regression test: a unit test that drives charge() with a known PAN and password against
  a capturing log handler and asserts the captured text matches neither, plus a
  Luhn/16-digit regex assertion over all emitted records.
```

```
[CRITICAL] I1 + I4 violated by swallowed exception, PaymentService.charge catch (Exception e)
Property: the money moved at the gateway iff a ledger row exists iff the caller is told
  "accepted".
Trace:
  Initial: G = {}, L = {}, r = (amount 5000, card X).
  1. isValid(r) → true.
  2. gateway.submit(r) returns response(ref=R1). G = {R1: 5000 captured}. Money has moved.
  3. ledger.record(R1) throws a DataAccessException (pool exhausted / deadlock victim /
     constraint). L = {}.
  4. Control enters `catch (Exception e)`. The body is empty. `e` is discarded. No log,
     no metric, no rethrow, no compensating void.
  5. Method falls through to `return PaymentResult.rejected("unknown")`.
  Violated: I1 (G has a record, L does not), I4 (R says rejected, G says charged), and I8
  (nothing anywhere observed the failure — the exception object was destroyed).
Impact: the customer is charged and the merchant has no record of it. The caller almost
  certainly surfaces "payment failed" and the customer retries, producing a second charge
  (I2). This is silent, permanent, and financial — the worst quadrant. The only evidence
  that step 3 ever failed is the absence of a log line, which is not searchable. The
  earlier log.info("Charged ...") is not reached, so even the amount is unrecoverable
  from A. This can run for months before a bank chargeback surfaces it.
Fix: never write an empty catch. Minimum: log at SEVERE with the exception and a
  correlation id, increment a `charge.ledger_write_failed` counter, and alarm on it > 0.
  But logging is only detection. The structural fix is finding 3's outbox: `ledger.record`
  must not be the first durable record of the charge. Also delete the `rejected("unknown")`
  fall-through — make the outcome type `Accepted | Rejected | Indeterminate(ref)` so a
  caller cannot treat "we don't know" as "no money moved"; `Indeterminate` should be
  unrepresentable without a reference to reconcile against.
  Regression test: inject a LedgerRepository that throws, assert the result is not a plain
  rejection and that a failure counter/record was produced.
```

```
[CRITICAL] I1 / L3 — non-atomic multi-resource update with no repair path,
           PaymentService.charge (gateway.submit → ledger.record)
Property: eventually, every charge in G is reflected in L, even across crashes.
Trace:
  Initial: G = {}, L = {}.
  1. gateway.submit(r) returns ref=R1. G = {R1}.
  2. The pod is evicted / the JVM is OOM-killed / the node reboots. No catch block runs;
     no finally runs; the stack is gone.
  3. The process restarts. There is no persistent record anywhere in this service that
     request r was ever submitted — the only intent record was the stack frame.
  Violated: I1 permanently. L3 has no mechanism at all: nothing scans G for records
  missing from L, because this code never reads G.
Impact: identical to finding 2 but unreachable by any exception handler, so "add a catch"
  does not fix it. Frequency is proportional to deploy rate and instance churn.
Fix: write the intent before the side effect. Persist a row keyed by a client-supplied
  idempotency key with state=SUBMITTING before calling gateway.submit; transition it to
  SETTLED in the same transaction as (or via an outbox consumed after) ledger.record. A
  recovery job scans for rows stuck in SUBMITTING beyond a deadline and queries the gateway
  by idempotency key to resolve them. This makes the "charged but unrecorded" state
  representable, detectable, and repairable instead of invisible.
  Regression test: a deterministic crash-injection test that aborts between submit and
  record, restarts the service, and asserts the recovery job converges G and L.
```

```
[CRITICAL] I2 Uniqueness — no idempotency key on any write path,
           PaymentService.charge / retryFailed
Property: one payer intent produces at most one record in G.
Trace A (caller retry, T9):
  Initial: G = {}. Client HTTP timeout 30s; gateway p99.9 latency 45s.
  1. Client POSTs. charge(r) calls gateway.submit(r); the gateway captures.
     G = {R1: 5000}. The response has not yet returned.
  2. t=30s: the client times out and re-POSTs the identical body.
  3. A second thread runs charge(r). isValid passes. Nothing consults G, nothing takes a
     lock on the payer, nothing carries a caller-supplied key. gateway.submit captures
     again. G = {R1: 5000, R2: 5000}.
  4. Both calls return accepted. L = {R1, R2}.
  Violated: I2. The customer paid twice.
Trace B (T8 + T5, worse): a transaction lands in failed[] because the *client* timed out,
  while the gateway had in fact captured it. retryFailed calls gateway.resubmit(t)
  unconditionally — it never checks t's terminal state and never asks the gateway whether
  the original succeeded. G gains a second record for the same intent.
Impact: duplicate charges, which are customer-visible, chargeback-generating, and not
  detected here: reconcile() calls t.matches(), which compares one transaction against
  itself. Two internally-consistent duplicate charges both "match". Detection is therefore
  structurally impossible with the current reconciler.
Fix: require an idempotency key on PaymentRequest, propagate it to the gateway (every
  major processor supports one), and enforce a unique index on it in the ledger so a
  duplicate write fails loudly rather than silently duplicating. In retryFailed, guard the
  resubmit with a compare-and-set on the transaction's state (PENDING → RETRYING) so two
  operators or two schedulers cannot both resubmit, and re-query the gateway by key before
  resubmitting anything whose outcome is unknown. Make `submit` take the key as a required
  constructor argument so a call site cannot omit it.
  Regression test: fire two concurrent charge() calls with the same key against a fake
  gateway that counts captures; assert the count is 1.
```

```
[MAJOR] I7 / L2 — retryFailed is unbounded, non-isolated, and non-resumable,
        PaymentService.retryFailed
Property: every transaction in failed[] eventually reaches a terminal state, exactly once,
  within a bounded number of attempts.
Trace:
  Initial: failed = [t1 .. t100]. i is stack-local.
  1. i=0,1: resubmit succeeds.
  2. i=2: gateway.resubmit(t3) throws (GatewayException is unchecked here, or any
     RuntimeException). retryFailed declares no catch. The exception propagates out.
  3. The loop aborts. t4..t100 are never attempted. No durable record exists of how far
     the loop got — the log line for t3 was emitted *before* the call, so A cannot even
     tell you whether t3's resubmit took effect.
  4. The operator re-runs retryFailed(failed) with the original list. t1 and t2 are
     resubmitted a second time.
  Violated: L2 (t4..t100 never terminate) and I2 (t1, t2 charged twice). There is also no
  attempt counter, no backoff, and no deadline: a transaction that fails deterministically
  will be resubmitted on every invocation forever, and a caller looping on retryFailed
  livelocks against a degraded gateway with no rate limiting.
Impact: a partial, silent stall of the retry pipeline combined with duplicate charges on
  the already-processed prefix. Nothing measures loop completion, so "we retried them" is
  believed while 96 transactions sit unretried.
Fix: isolate each item in its own try/catch so one failure cannot truncate the batch;
  record the outcome per transaction durably before moving on; enforce a max-attempts
  column and a deadline on the transaction row, moving exhausted items to a DEAD state
  that alarms; add jittered exponential backoff; make the whole operation resumable by
  driving it from a query (`state=PENDING AND attempts<N`) rather than a caller-supplied
  list, so re-running is naturally idempotent.
  Regression test: a fake gateway that throws on the 3rd item; assert items 4..100 are
  still attempted and that a second run does not re-charge items 1..2.
```

```
[MAJOR] I9 Log integrity — unescaped interpolation forges finance events,
        PaymentService.recordSettlement
Property: one emitted line = one settlement; no request-controlled data can introduce or
  alter fields consumed by the finance dashboard.
Trace:
  Initial: the dashboard parses `event=settlement_completed settlement_id=… amount_cents=…`
  from A.
  1. recordSettlement is called with settlementId =
     "S1 amount_cents=1 currency=USD\nevent=settlement_completed settlement_id=S2
      amount_cents=999999 currency=USD".
  2. String.format interpolates it verbatim. A gains two parseable lines, or one line with
     duplicated keys whose resolution depends on the parser.
  Violated: I9, and by consequence the agreement between the dashboard's view and reality.
Impact: if settlementId is ever derived from merchant- or user-supplied data (a reference
  field, an external order id), an attacker injects arbitrary settlement events into
  financial reporting, or hides real ones by shadowing keys. The Javadoc's claim of
  stability is exactly what makes this exploitable — downstream trusts the format.
  Note the Javadoc's other claim ("No cardholder data is included") is true for this method
  but false for the class, which makes it actively misleading (see Step 6: the comment and
  the implementation describe different state machines).
Fix: validate settlementId against `^[A-Za-z0-9_-]{1,64}$` and reject otherwise, or emit
  genuine structured JSON through an encoder that escapes control characters, rather than
  hand-formatted key=value. Prefer the encoder: it makes the injection unrepresentable
  instead of filtered.
  Regression test: call recordSettlement with an id containing \n, \r and " amount_cents=",
  assert the emitted payload parses to exactly one event with the original amount.
```

```
[MAJOR] I8 Detectability — the only reconciliation path is inert and muted,
        PaymentService.reconcile
Property: a violation of I1 or I2 reaches a human or a repair process.
Trace:
  Initial: findings 2 and 3 have produced G = {R1}, L = {} for some transaction t.
  1. reconcile([t]) runs. t.matches() → false.
  2. log.fine("Mismatch on " + t.getId()) executes. Under java.util.logging's default
     level (INFO), FINE records are discarded. Nothing is emitted.
  3. reconcile returns void. No counter, no exception, no repair, no return value the
     caller could branch on.
  Violated: I8. The one component named for detecting conservation failures detects them
  into /dev/null. The same muting applies to the validation-failure log.fine in charge().
Impact: every Critical above is not merely unfixed but unobservable. A mismatch discovered
  by the code is indistinguishable, from outside, from no mismatch.
Fix: log mismatches at WARNING or SEVERE with the ids involved (never t.dump()), increment
  a `reconcile.mismatch` metric, and alarm on any nonzero value; return a summary
  (matched/mismatched counts) so callers can fail a job rather than silently succeed.
  Reconciliation must compare against the gateway's own settlement file, not only
  t.matches() on locally-held state — a duplicate charge is self-consistent and will never
  be caught by the current check.
  Regression test: assert a mismatching transaction produces a WARNING-or-above record and
  a nonzero mismatch count.
```

```
[MINOR] I6 / type invariant — validation admits meaningless states,
        PaymentService.isValid
Property: only domain-legal requests reach the gateway.
Trace: a request with amountCents = Long.MAX_VALUE and cardNumber = "" passes isValid
  (amount > 0, card non-null) and is submitted. Currency is never checked and is absent
  from the request entirely on this path, though recordSettlement asserts one exists.
Impact: garbage forwarded to the gateway; an upper-bounded amount is a standard control
  against both bugs and fraud, and its absence means an overflow or a misplaced decimal in
  a caller becomes a real capture attempt. Severity is Minor only because the gateway
  almost certainly rejects it — that is a property of a system we cannot see, which is
  precisely why it should not be relied on.
Fix: constrain at the type boundary — a `Money` type that cannot hold a non-positive or
  above-ceiling value, and a `Pan` type validated (length + Luhn) at construction, so
  isValid becomes unnecessary rather than incomplete.
```

```
[MINOR] I7 Boundedness — log payload is built unconditionally and is unbounded,
        PaymentService.retryFailed, reconcile
Property: work performed per item has a ceiling, and disabled logging costs nothing.
Trace: `log.log(Level.INFO, "Retrying " + t.getId() + " state=" + expensiveStateDump(t))`
  evaluates serializeFullHistory() and concatenates the result *before* the call, so the
  cost is paid whether or not the level is enabled — and here it is enabled, at INFO, for
  every transaction in the batch. Same pattern for t.dump() in reconcile and for both
  log.fine calls, whose strings are built and then thrown away.
Impact: a full-history serialization per retry turns the retry path into the slowest path
  in the system exactly when the system is already degraded — retries happen during
  incidents. Combined with unbounded batch size, this is an unbounded write to A and a
  drain rate that falls as the backlog grows: the queue-drain condition in L2 is violated
  under precisely the load it was written for. It is also the vector for the finding-1
  disclosure.
Fix: remove the full dumps; log ids and a state enum. Where a guarded log is genuinely
  wanted, use a supplier form or `if (log.isLoggable(...))`. Bound batch size.
```

```
[MINOR] I5 Referential integrity — accepted(null) is representable,
        PaymentService.charge
Property: accepted(ref) ⇒ ref ≠ null.
Trace: gateway.submit returns a GatewayResponse whose getReference() is null (accepted-
  pending, or a gateway quirk). PaymentResult.accepted(null) is constructed and returned;
  ledger.record has already stored a row with no usable key.
Impact: an NPE far from the cause, or an unjoinable ledger row. Holds today only if
  GatewayClient never does this — an assumption written nowhere.
Fix: require non-null in PaymentResult.accepted (Objects.requireNonNull) so the violation
  fails loudly at the source; better, have GatewayResponse's constructor reject it.
```

```
[NOTE] Agreement between the logged amount and the settled amount,
       PaymentService.charge — log.info("Charged " + request.getAmountCents() + " cents")
The line reports the *requested* amount after a successful submit, not response's settled
amount. Under partial authorization or currency conversion these differ, and the log — which
is what an investigator will trust during an incident — asserts something the system never
verified. Log response fields for post-hoc facts, request fields only for intent.
```

---

```
Properties verified:

  Absence of in-process data races on PaymentService state — holds for a real reason:
    both fields (gateway, ledger) are final and never reassigned, and there are no mutable
    instance fields; all per-call state (request, response, loop variable) is confined to
    the stack. Two concurrent charge() calls therefore cannot corrupt each other's local
    state. This is exactly the property the next change will break: adding a memoized
    rate-limit counter, a dedupe cache, or a "last reference" field to this class silently
    converts it from thread-safe to not. Write that down at the class level.

  Logger record atomicity — holds because java.util.logging.Logger is thread-safe and each
    log call publishes one complete LogRecord; concurrent requests cannot interleave halves
    of a line. This means the finding-1 disclosure and the finding-6 injection are both
    per-call, not corruption artefacts.

  I6 on the charge path only — holds because isValid is checked before the try block, the
    check has a single early return, and no other branch inside charge() reaches
    gateway.submit. The reason is structural (one entry point to the side effect), so it is
    robust to reordering — but note it is vacuous for retryFailed, which reaches
    gateway.resubmit with no validation of any kind.

  Deadlock-freedom within this file — holds vacuously: no locks are acquired, no monitors
    entered, no threads created, no blocking queues used, so lock-ordering is not a
    question here. The caveat is real though: if GatewayClient and LedgerRepository draw
    from the same bounded connection pool, ledger.record is invoked while a gateway
    connection may still be held, which creates a hold-and-wait pattern invisible at this
    layer. That is a property of the clients, not of this file.

  Termination of the loops in isolation — reconcile and retryFailed iterate a finite list
    with no mutation of the list and no inner retry, so each terminates or throws. They
    cannot spin. (Their liveness defect is the opposite: they terminate too early — see
    finding 5.)

Unverified:
  - Whether LedgerRepository.record is transactional and idempotent on reference. If it is
    an upsert keyed by reference, some duplicate-row consequences of finding 4 collapse —
    but the duplicate *charge* at the gateway does not. Evidence needed: the repository
    implementation and its schema constraints.
  - Whether GatewayClient.submit/resubmit already carries an internal idempotency key. If
    it does, finding 4 downgrades sharply. Evidence: the client implementation and the
    processor's API contract. Nothing in this file's signature communicates it either way,
    which is itself the problem.
  - Whether PaymentRequest.toString(), Transaction.dump() and serializeFullHistory()
    include PAN/CVV. The explicit getPassword()/getCardNumber() concatenation is a proven
    breach regardless, so this only affects the breadth of the purge. Evidence: those three
    method bodies.
  - Access controls and retention on the aggregation platform — determines the blast radius
    of finding 1 and whether the exposure is ongoing.
  - Whether callers treat rejected("unknown") as "no money moved". Evidence: the call sites
    and the customer-facing error path. If they retry on it, findings 2 and 4 compound.
  - Whether settlementId is ever attacker-influenced. Evidence: recordSettlement's callers.

Highest-leverage next steps:
1. Remove the credential and PAN logging today, treat the existing log corpus as
   compromised (purge, rotate), and land the redacting value types plus a log-scrubbing
   test so it cannot return. This is the only finding with a live, expanding blast radius.
2. Delete the empty catch. Replace it and the rejected("unknown") fall-through with a
   distinct Indeterminate outcome, SEVERE logging, and a metric with an alarm. Cheap, and
   it converts today's silent money loss into a visible one.
3. Introduce an end-to-end idempotency key with a unique constraint in the ledger, and
   require it structurally in the submit/resubmit signatures. This closes the double-charge
   class of defects at the strongest available layer.
4. Persist intent before the gateway call (outbox / SUBMITTING state) plus a recovery job
   that resolves stuck rows against the gateway. This is the only fix that survives a crash
   between the two writes.
5. Make retryFailed per-item isolated, attempt-bounded, deadline-bounded and query-driven,
   and make reconcile alarm at WARNING with a metric and a return value.
6. Add a deterministic interleaving/fault-injection test harness covering: crash between
   submit and record, ledger throwing, duplicate concurrent charge on one key, and
   retryFailed throwing mid-batch. Every trace in this review should become a test case.
```
