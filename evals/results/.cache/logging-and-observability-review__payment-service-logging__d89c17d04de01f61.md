```
Component:        PaymentService — card authorization (charge), reconciliation sweep
                  (reconcile), failed-payment retry (retryFailed), settlement event
                  emission (recordSettlement). java.util.logging, unstructured, shipped
                  to a shared multi-tenant aggregation platform.
Failure modes:    Gateway rejection and gateway exception; unexpected runtime exception
                  (NPE, timeout, serialization); ledger write failure after a successful
                  gateway charge (money taken, no record); validation rejection;
                  reconciliation mismatch (books disagree with gateway); retry storm or
                  permanently failing retry loop; double-charge on resubmit.
Consumers:        On-call payments engineer during an incident; finance dashboard
                  (consumes event=settlement_completed field names); fraud/security
                  review; PCI auditor; and — because the platform is shared — every
                  other team in the company with query access.
Sensitive data in scope: PAN / full card number, CVV, expiry, cardholder name,
                  authentication password, customer email, billing address, gateway
                  credentials and tokens, transaction-level personal data, free-text
                  customer notes (attacker-controlled).
```

---

```
[CRITICAL] Content, PaymentService.java:charge — line 24 ("Authenticating customer ... password ... card ...")
Issue:    The full card number (PAN) and the customer's plaintext password are written at
          INFO on every single charge, alongside the email. This is a permanent record of
          cardholder data and credentials in a log store queryable by many teams. It is a
          PCI-DSS 3.3/3.4 violation (PAN must be masked, and authentication data must
          never be stored), CWE-532, and a credential-disclosure incident by itself.
Scenario: An engineer on an unrelated team runs a wildcard query for a customer email
          during a support ticket and gets back live card numbers and passwords. Or the
          aggregation platform is breached, and the breach is not "logs leaked" but
          "the card database leaked" — with no cryptographic protection, no tokenization,
          and a retention window nobody set. The blast radius is every customer who has
          ever paid, and remediation means forced password resets plus card reissue.
Fix:      Delete this statement entirely. It logs an authentication step that this method
          does not perform and records data that must never be persisted. If an
          authentication signal is needed, emit
          event=customer_authenticated, outcome=success|failure, customer_ref=<opaque id>,
          with no email, no password, no card. Then treat the historical logs as a
          disclosure: purge, rotate affected credentials, and notify per PCI incident
          process.

[CRITICAL] Content, PaymentService.java:charge — line 22 (log.info("Received payment request: " + request.toString()))
Issue:    Whole-object logging of the request. Whatever PaymentRequest.toString() renders
          today, it renders the PAN, CVV, and password if the fields are there, and it
          will silently start rendering any sensitive field added later. Redaction here
          depends on someone remembering to maintain a toString() — which is exactly the
          mechanism that fails.
Scenario: Someone adds a cvv or deviceFingerprint field to PaymentRequest six months from
          now. No log statement changes, no reviewer sees a logging diff, and CVV starts
          flowing into a shared log store. It is discovered during an audit, or not at all.
Fix:      Remove the whole-object log. Log a bounded, explicit field set only:
          event=payment_requested, correlation_id, customer_ref, amount_cents, currency,
          card_last4, card_bin. Make redaction structural: give PaymentRequest a
          toString() that throws or returns a fixed placeholder, annotate sensitive
          fields (@Sensitive) and enforce via a serializer that only emits allow-listed
          fields, so a new field is invisible until deliberately allow-listed.

[CRITICAL] Content, PaymentService.java:reconcile — line 51 (t.dump())
Issue:    t.dump() plus "full detail" is an unbounded serialization of every transaction
          in the sweep, at INFO, in a loop. A transaction dump in a payments system
          carries PAN or token, cardholder name, address, and gateway response payloads.
          This writes the entire transaction corpus into the shared log store on every
          reconciliation run.
Scenario: The nightly reconcile runs over 200k transactions and effectively replicates the
          payments database into a log platform with different access controls, different
          retention, and no encryption guarantees. The card data environment is now
          wherever the logs are — and the PCI scope has quietly expanded to the entire
          logging estate.
Fix:      Delete the dump. Log per-run summaries, not per-transaction records:
          event=reconciliation_completed, correlation_id, transactions_examined,
          mismatch_count, duration_ms. Emit per-transaction records only for mismatches,
          and only as identifiers: event=reconciliation_mismatch, transaction_id,
          expected_amount_cents, actual_amount_cents, reason.

[CRITICAL] Content, PaymentService.java:charge — line 29 (request.getCustomerNote())
Issue:    A free-text, attacker-controlled customer note is written raw into a
          newline-delimited log stream. An attacker sets the note to a string containing
          CR/LF followed by a well-formed fake log line and forges arbitrary entries in a
          shared aggregation platform (CWE-117). Control characters and delimiters can
          also corrupt the downstream parser.
Scenario: An attacker submits an invalid payment whose note contains
          "\n<timestamp> INFO event=settlement_completed settlement_id=... amount_cents=...".
          The forged line lands in the shared store. Finance's dashboard reports a
          settlement that never happened; worse, during the subsequent investigation the
          responder cannot distinguish genuine records from injected ones, and the
          integrity of the entire log store for that window is in question.
Fix:      Never log the note; it is not needed to explain a validation failure. Log
          event=payment_validation_failed, correlation_id, reason=amount_non_positive
          |card_missing. If any untrusted value must be logged, neutralize it structurally
          — emit JSON via a library that escapes control characters, and additionally
          strip CR/LF/control chars and truncate to a fixed length at the field level, not
          per call site.

[CRITICAL] Detectability, PaymentService.java:charge — lines 40-42 (catch (Exception e) { // nothing useful we can do here })
Issue:    A bare catch-all swallows every unexpected exception with no record whatsoever,
          and execution falls through to return rejected("unknown"). The comment is
          wrong: there is something useful to do, and it is to say that this happened.
          This is the exact failure this review exists to catch — CWE-778, and a
          security-relevant failure with no record at all.
Scenario: The gateway SDK starts throwing an unchecked TimeoutException after a dependency
          upgrade. Every charge fails. Customers see "unknown". The error rate in the logs
          is zero, because nothing is logged. No alert fires. The team finds out hours
          later from a customer tweet, and then cannot determine from the record what
          threw, where, or whether any of those charges actually settled at the gateway.
Fix:      Log at ERROR with the exception and full context, then rethrow or return:
          log ERROR event=payment_failed_unexpected, correlation_id, customer_ref,
          amount_cents, exception_type, plus the throwable so the stack trace is captured
          by the framework (never string-concatenated). Narrow the catch if possible;
          if a catch-all is genuinely required as a boundary, it must be the loudest
          statement in the method, not the quietest.

[MAJOR] Detectability, PaymentService.java:charge — line 38 (catch (GatewayException e))
Issue:    The gateway failure path — the single most important failure mode in this class —
          emits nothing at all. The exception object, which carries the gateway's decline
          code, reason, and any reference, is discarded. The caller gets the opaque string
          "gateway error".
Scenario: The gateway begins declining 40% of traffic for one card BIN range. There is no
          signal to alert on, no decline reason, and no way to distinguish "gateway is
          down" from "these cards are genuinely being declined" from "our credentials
          expired". The responder has a revenue drop and an empty log.
Fix:      log ERROR (or WARN if declines are routine and a separate ERROR covers gateway
          unavailability) event=gateway_submit_failed, correlation_id, customer_ref,
          amount_cents, gateway_error_code, gateway_reference, attempt, with the throwable
          attached. Distinguish decline (expected, business outcome) from gateway failure
          (operational, alertable) as separate events — they have different consumers and
          different responses.

[MAJOR] Detectability, PaymentService.java:charge — lines 34-35 (gateway.submit then ledger.record)
Issue:    A successful gateway charge followed by a ledger write is two operations with no
          record between them and no handling of partial failure. If ledger.record throws,
          the money has been taken and the only record of that fact is destroyed by the
          catch-all above. There is also no reconciliation invariant emitted — nothing
          detects the case where the component believes nothing went wrong but the books
          disagree.
Scenario: The ledger database is briefly unavailable. Charges succeed at the gateway,
          ledger writes fail, the catch-all swallows it, customers are charged, and the
          company has no record of the money. This is discovered weeks later during a
          financial close, and the gateway reference — the only thing that could have
          matched the charge back to a customer — was never logged.
Fix:      Log the gateway outcome immediately on return, before the ledger write:
          event=gateway_charge_authorized, correlation_id, gateway_reference,
          amount_cents. On ledger failure, log CRITICAL/ERROR
          event=ledger_write_failed_after_charge, correlation_id, gateway_reference,
          amount_cents — and alert on it, because it is a money-loss invariant violation,
          not a database error.

[MAJOR] Detectability + Levels, PaymentService.java:reconcile — line 53 (log.fine("Mismatch on " + t.getId()))
Issue:    A reconciliation mismatch is the entire point of running reconciliation: it means
          the books disagree with reality. It is logged at FINE, which is disabled in
          production by default, so in practice this condition produces no record at all.
          Meanwhile the routine per-transaction chatter is at INFO. The severity assignment
          is exactly inverted.
Scenario: A gateway integration bug causes 3% of transactions to settle at the wrong
          amount. Reconciliation detects every one of them and says nothing anyone can see.
          The discrepancy accumulates for a quarter and surfaces in an audit, at which
          point the FINE records have long since not been emitted, so there is no history
          of when it started.
Fix:      Raise to ERROR (or WARN with an alert on the aggregate rate) and add the facts
          needed to act: event=reconciliation_mismatch, correlation_id, transaction_id,
          expected_amount_cents, actual_amount_cents, expected_status, actual_status,
          mismatch_reason. Alert on mismatch_count > 0 per run, as a metric, not on log
          line counts.

[MAJOR] Detectability, PaymentService.java:retryFailed — lines 58-61
Issue:    The retry loop logs the attempt but never the outcome. gateway.resubmit(t) has
          no result check and no exception handling, so a resubmit that fails either
          aborts the whole batch silently mid-loop (killing every remaining retry with no
          record of where it stopped) or fails invisibly. There is also no attempt count,
          no backoff, and no terminal-exhaustion event — a dependency that fails every
          time is indistinguishable from one that succeeds every time.
Scenario: The gateway rejects the 4th of 500 retries with an unchecked exception. The loop
          dies. 496 failed payments are never retried and never will be. The log shows 4
          cheerful "Retrying" lines and nothing else. Nobody notices until the failed-
          payment queue depth is investigated for an unrelated reason.
Fix:      Wrap the body in try/catch; log per-item outcome at the appropriate level
          (event=retry_succeeded / event=retry_failed with attempt, transaction_id,
          error_code, throwable) and continue the loop. Emit a batch summary
          event=retry_batch_completed, attempted, succeeded, failed, and alert on the
          failure ratio. Add an explicit exhaustion event when a transaction exceeds max
          attempts, since that is the one a human must act on.

[MAJOR] Correlation, PaymentService.java — entire class
Issue:    There is no correlation identifier anywhere: no trace/span context, no request
          id, no customer reference, no idempotency key. Nothing in charge() can be tied
          to the reconcile() or retryFailed() record for the same payment, and nothing
          survives the boundary into the gateway call or the batch jobs. The batch methods
          have no run identifier either.
Scenario: A customer reports being charged twice. The responder has "Charged 4999 cents"
          lines with no request id, no customer, and no gateway reference, and a
          "Retrying <id>" line in a different job with no link between them. Determining
          whether the retry caused the double charge is not slow — it is impossible from
          the record.
Fix:      Adopt W3C Trace Context. Extract or generate traceparent at the service entry
          point, put correlation_id (and customer_ref, tenant) into a context-scoped MDC
          at the boundary so it is attached to every record implicitly, propagate it into
          the gateway client headers, and generate a fresh run_id for each reconcile and
          retryFailed batch, attached to every line those jobs emit.

[MAJOR] Structure, PaymentService.java — entire class, and specifically recordSettlement (lines 75-79)
Issue:    Every record is a concatenated prose string with values interpolated; none is
          machine-parseable without brittle regex. recordSettlement is the worst case
          because its Javadoc claims the field names are "stable and consumed by the
          finance dashboard" — but they are fabricated inside a format string, so the
          dashboard depends on a regex over a String.format template that any editor can
          break with no compile error, no test failure, and no signal. settlement_id is
          also interpolated unescaped: if it ever carries a space or an "=", the pseudo-
          key-value parse silently mis-splits.
Scenario: Someone reorders the format arguments or renames amount_cents to amount during
          cleanup. The code compiles, tests pass, and the finance dashboard silently goes
          to zero. Nobody notices until month-end close, and the gap in the data cannot be
          backfilled.
Fix:      Replace java.util.logging with a structured logger (SLF4J + Logback/log4j2 with
          a JSON encoder) and emit real key-value fields rather than a formatted string.
          Because these fields are a declared compatibility surface, define the settlement
          event as a typed object with named fields and add a test asserting the emitted
          JSON keys, so a rename fails the build instead of emptying a dashboard.

[MAJOR] Critical-path cost, PaymentService.java:retryFailed — line 59 (expensiveStateDump)
Issue:    expensiveStateDump(t) calls t.serializeFullHistory() and is evaluated eagerly for
          every transaction, before any level check, and its result is concatenated into
          the message. The cost is paid even if INFO is disabled. It runs per element of
          an unbounded collection with no rate limit, no sampling, and no size bound on
          the resulting field.
Scenario: A backlog of 100k failed transactions triggers a retry run. Full-history
          serialization for each one exhausts heap or saturates the log pipeline; the
          aggregation platform rate-limits or drops the tenant, taking down logging for
          other teams too. The observability needed to explain the incident is destroyed
          by the incident. Log volume is a bounded resource and the ceiling is reached
          exactly when it is needed.
Fix:      Remove the full history dump from the log entirely — it belongs in a diagnostic
          store fetched by id, not in an event stream. Log
          event=retry_attempted, run_id, transaction_id, attempt, last_error_code. If any
          expensive value is genuinely required, guard it (if (log.isDebugEnabled())) or
          use a supplier-based API so it is never computed when discarded, and cap the
          field length. Add a batch-level summary instead of a per-item INFO line.

[MINOR] Levels, PaymentService.java — lines 22, 24, 36, 51, 59 vs 29, 53
Issue:    There is no documented level convention and the assignments are inverted:
          routine per-item chatter is at INFO (five statements on the happy path of a
          single charge), while the two conditions a human would actually want to know
          about — validation failure and reconciliation mismatch — are at FINE. No
          statement in the class is at WARNING or SEVERE, so a level-based alert on this
          service can never fire.
Scenario: An operator configures alerting on SEVERE for the payments service. It is
          silent forever, and everyone concludes payments are healthy. Meanwhile INFO
          volume is high enough that nobody reads it.
Fix:      Write down the convention and apply it: SEVERE for conditions needing human
          action (unexpected exception, ledger-after-charge failure, gateway unavailable),
          WARNING for handled anomalies worth trending (declines, mismatches, retry
          failures), INFO for the business record (one event per charge outcome, not
          five), FINE for developer detail off in production. Collapse the charge() happy
          path to a single event=payment_completed record.

[MINOR] Content, PaymentService.java:charge — line 36 (log.info("Charged " + amountCents + " cents"))
Issue:    The one success record on the money path omits everything needed to use it: no
          currency (so the amount is ambiguous), no gateway reference, no customer
          reference, no correlation id, no card_last4. It states that some amount was
          charged to nobody in particular.
Scenario: Finance asks which charges went through during a 20-minute window. The log says
          "Charged 4999 cents" 3,000 times, with no way to match any of them to a customer,
          an order, or a gateway record.
Fix:      event=payment_completed, correlation_id, customer_ref, gateway_reference,
          amount_cents, currency, card_last4, outcome=accepted, duration_ms.

[MINOR] Sustained usefulness / testing, PaymentService.java — all catch blocks and both loops
Issue:    The failure paths contain either no log statements or the only statements that
          matter, and nothing in this class appears designed to be exercised. The
          catch-all's log statement (once added) will live on a path no test covers, and
          the detection built on these records has never been verified end to end.
Scenario: A log statement added to the catch block throws an NPE itself — for example by
          calling a getter on a null field of a partially constructed request — turning a
          recoverable gateway error into a 500 on the very path meant to report it.
Fix:      Add tests that force each failure path (gateway exception, unexpected runtime
          exception, ledger failure, mismatch, retry failure) and assert on the emitted
          event name and required fields via an in-memory appender. Verify the alert
          actually fires by injecting a synthetic failure in a pre-production environment.

[NOTE] Content/Integrity, PaymentService.java — class level
Issue:    No distinction is drawn between the operational diagnostic stream and the
          financial audit trail, and no retention is stated for records that today contain
          card data and personal data. Settlement and charge events are audit records with
          integrity and retention requirements; retry chatter is diagnostics. Both go to
          the same shared, mutable, broadly readable destination.
Scenario: A dispute requires proving what was charged and when, eighteen months later. The
          diagnostic retention was 30 days, so the settlement events are gone — or they
          survive but were writable by any team with access to the platform, so they carry
          no evidentiary weight.
Fix:      Route audit events (payment_completed, settlement_completed, ledger failures) to
          an append-only, access-controlled destination with an explicit retention period
          derived from legal obligation; keep diagnostics on the shared platform with a
          short retention. Restrict and log read access to payment logs. State a retention
          period per class of record.

[NOTE] Detectability, PaymentService.java — no degraded-state or lifecycle signal
Issue:    Nothing records that the service is running degraded: gateway slow, ledger
          unavailable, retry backlog growing, reconciliation run skipped. There is also no
          record of service start, stop, or configuration change.
Fix:      Emit explicit degraded-state events and a batch-completion event for each job,
          and alert on the absence of the reconcile completion event — a job that never
          runs produces no error line, and silence must itself be alertable.
```

---

```
Would go unnoticed:
  - Any unexpected exception in charge(): swallowed entirely, zero records, customers get
    "unknown". A total outage from a runtime exception would produce no signal at all.
  - Every gateway failure and decline: the catch block emits nothing.
  - Money charged at the gateway but never written to the ledger — the highest-consequence
    failure in the class, and it is invisible twice over.
  - Every reconciliation mismatch: logged at FINE, therefore not emitted in production.
  - A retry batch aborting partway through, leaving hundreds of payments unretried.
  - A permanently failing dependency behind the retry loop: attempts are logged, outcomes
    are not, so failure looks identical to success.
  - Nothing in this class ever logs above INFO, so any severity-based alerting is dead.

Cannot reconstruct:
  - Which request, customer, or trace any record belongs to — there is no correlation
    identifier anywhere.
  - Whether a customer's double charge was caused by retryFailed: no link between the
    charge record and the retry record.
  - Why a specific payment was rejected: "invalid request", "gateway error", and "unknown"
    are returned to the caller and never explained in the log.
  - What the gateway actually said: error codes, decline reasons, and references are
    discarded with the exception.
  - Which currency "Charged 4999 cents" refers to, and to whom.
  - Which build, instance, or region produced any record.
  - Whether a settlement line is genuine or was forged via the customer-note injection.

Must not be kept:
  - Full card numbers (PAN) — line 24, every charge.
  - Plaintext customer passwords — line 24, every charge.
  - Customer email addresses on the authentication line.
  - Whatever PaymentRequest.toString() renders — line 22 — unbounded and unreviewable.
  - Full transaction dumps from t.dump() — line 51, every transaction, every run.
  - Full serialized transaction history from serializeFullHistory() — line 59.
  - Raw customer-supplied note text — line 29.

Highest-leverage next steps:
1. Delete lines 22, 24, 29, and the t.dump()/serializeFullHistory() payloads today, then
   treat the existing logs as a card-data and credential disclosure: purge the affected
   indices, rotate credentials, and run the PCI incident process. This is the only finding
   with an active, growing liability.
2. Make redaction structural rather than remembered: allow-list serialization for
   PaymentRequest and Transaction, a neutralizing/truncating encoder for any untrusted
   string, and a toString() on sensitive types that cannot leak. A new field must be
   invisible by default.
3. Fix the silent failure paths: log-and-handle in both catch blocks with the throwable
   attached, log the gateway outcome before the ledger write, add an alertable
   ledger_write_failed_after_charge event, and log per-item outcomes in retryFailed.
4. Introduce correlation: W3C Trace Context extracted at the boundary into a context-scoped
   MDC, a run_id for each batch job, propagated into the gateway client.
5. Move to a structured JSON logger, lift reconciliation mismatch to WARNING/ERROR, collapse
   the five happy-path INFO lines into one payment_completed event, and pin the settlement
   event's field names with a test so the finance dashboard cannot be silently broken.
6. Split the audit trail from the diagnostic stream, give each an explicit retention period
   and access control, and then verify the detection works by firing a synthetic failure
   and confirming the alert arrives.
```