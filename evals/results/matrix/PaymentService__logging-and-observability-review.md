# logging-and-observability-review.md

Fixture: `PaymentService.java`  
Elapsed: 111s

---

```
Component:        PaymentService — card authorization, ledger recording, reconciliation, retry, settlement events
Failure modes:    Gateway failure/timeout, ledger write failure, validation rejection, reconciliation mismatch,
                  repeated retry failure, unexpected runtime exceptions (NPE, serialization), partial state where
                  the gateway charged but the ledger did not record
Consumers:        Incident responders on the shared aggregation platform (many teams, broad read access),
                  the finance dashboard (settlement events), fraud/security review, PCI DSS auditors
Sensitive data in scope: PAN, CVV, expiry, cardholder name, customer password, customer email, free-text
                  customer notes, gateway credentials/tokens, full transaction history dumps
```

---

```
[CRITICAL] Content, PaymentService.charge:21 — log.info("Received payment request: " + request.toString())
Issue:    The entire PaymentRequest is serialized at INFO into a shared, multi-team log platform. Whatever
          toString() renders today, it will render PAN, CVV, expiry, and any field added later, with no log
          statement changing. This is the canonical whole-object leak.
Scenario: A PCI assessor or a curious engineer on an unrelated team queries the aggregation platform and
          reads live cardholder data. The log store is now in PCI scope, the retention clock has already run
          for months, and remediation means purging an aggregation platform you do not own.
Fix:      Delete this statement. Replace with a structured event carrying references only:
          event=payment_request_received, request_id, customer_id (surrogate, not email), amount_cents,
          currency, card_last4, card_bin, card_token. Make PaymentRequest.toString() itself redacting so the
          object cannot leak through any other call site.
```

```
[CRITICAL] Content, PaymentService.charge:23-25 — "Authenticating customer ... with password ... card ..."
Issue:    A cleartext password and a full PAN are written at INFO. This is not an accidental object dump;
          it is a deliberate concatenation of two of the most regulated values the system handles.
Scenario: Every authentication attempt writes a reusable credential and a chargeable card number to storage
          read by many teams and shipped to third-party tooling. A single compromised aggregation account, or
          one exported dashboard, is a mass credential and PAN disclosure. Every password logged must now be
          treated as breached and forcibly rotated; every PAN must be reported.
Fix:      Delete the statement outright. If an authentication record is needed, emit
          event=customer_auth_attempted with customer_id, outcome, source_ip, request_id — no credential, no
          PAN, ever, at any level. Add a redacting serializer or field-annotation mechanism so getPassword()
          and getCardNumber() cannot reach a log formatter structurally, not by author discipline.
```

```
[CRITICAL] Content, PaymentService.reconcile:47 — "full detail " + t.dump()
Issue:    An unbounded, unredacted full-object dump of every transaction, at INFO, in a loop. t.dump() is by
          name a debug-everything method; it will carry cardholder data and unbounded size.
Scenario: A nightly reconciliation over 200k transactions writes 200k unbounded records containing card data.
          It leaks at scale and simultaneously exhausts the log budget (see the volume finding below).
Fix:      Remove t.dump() from the log. Emit event=transaction_reconciled with transaction_id, expected_cents,
          actual_cents, match=true|false. Bound any diagnostic field to a fixed length.
```

```
[CRITICAL] Content / CWE-117, PaymentService.charge:28 — request.getCustomerNote() written raw
Issue:    An attacker-controlled free-text field is concatenated into a log line with no neutralization. Newlines,
          delimiters, and control characters pass straight through into a shared parser.
Scenario: An attacker submits a note containing a newline followed by a well-formed forged record —
          e.g. a fake settlement_completed event or a fake auth-success line for another user. The forged entry
          lands in the shared platform, corrupts the finance dashboard, and poisons the audit trail during the
          investigation of the attacker's own activity. Downstream, if any consumer renders log lines in a web
          console, the same field is a stored-XSS vector into the operations tooling.
Fix:      Never write the note. Log event=validation_failed with request_id and a validation reason code. If any
          untrusted value must be recorded, emit it as a JSON-encoded field value with control characters escaped
          and length capped — structurally, in the logging layer, not per call site.
```

```
[CRITICAL] Detectability, PaymentService.charge:38-40 — catch (Exception e) { // nothing useful we can do here }
Issue:    Every unexpected exception — NPE, ledger write failure, serialization error, runtime fault — is
          silently discarded. The stack trace is destroyed and the method falls through to a generic
          "unknown" rejection. This is the exact failure this review exists to catch, and it sits on the
          money path.
Scenario: The gateway succeeds and charges the customer; ledger.record() then throws. The customer's card is
          debited, no ledger row exists, the caller sees "unknown", and no record of the exception exists
          anywhere. The discrepancy surfaces days later as a customer complaint or a finance reconciliation
          break, with nothing in the log to explain which requests were affected or how many.
Fix:      log.log(Level.SEVERE, ...) a structured event=payment_unexpected_failure with request_id, customer_id,
          amount_cents, exception class, message, and the throwable itself (pass e as the Throwable argument so
          the stack trace is retained). Then rethrow or return a distinguishable result. Separately, split the
          gateway call and the ledger write so the charged-but-unrecorded state is its own logged, alertable
          event.
```

```
[MAJOR] Detectability, PaymentService.charge:36-37 — catch (GatewayException e) with no logging
Issue:    The primary, expected failure of the primary dependency produces no record at all. The exception,
          its message, and the gateway's decline/error code are dropped on the floor.
Scenario: The gateway starts failing 40% of authorizations at 03:00. Revenue drops, customers see "gateway
          error", and the service log is silent. The responder cannot tell whether the gateway is down, whether
          credentials expired, whether one card issuer is declining, or whether it is a timeout versus a
          rejection — because the distinguishing detail was in the exception that was never written.
Fix:      log.log(Level.WARNING, "event=gateway_failure ...", e) with request_id, gateway error code, retryable
          flag, latency_ms, and the throwable. Increment a gateway_failure counter and alert on the
          user-visible symptom — authorization success rate — rather than on this line's count.
```

```
[MAJOR] Detectability, PaymentService.retryFailed:53-57
Issue:    Retries are logged at INFO before each attempt and the outcome is never logged. gateway.resubmit(t)
          has no result check and no exception handling — a throw on any element aborts the entire batch,
          silently leaving the remainder unprocessed.
Scenario: A batch of 500 failed transactions is retried. Item 12 throws; items 13-500 are never attempted and
          nothing records that the batch terminated early. The log shows 12 cheerful "Retrying" lines and
          stops. Nobody notices that 488 payments are permanently stuck, because "the retry job ran" looks
          identical to "the retry job succeeded".
Fix:      Wrap each resubmit in try/catch; log outcome per item at the appropriate level and continue. Emit a
          batch summary event: event=retry_batch_completed with attempted, succeeded, failed, aborted counts.
          Alert on a nonzero stuck-transaction backlog — the symptom — not on line counts.
```

```
[MAJOR] Detectability + level misuse, PaymentService.reconcile:48-49 — mismatch logged at FINE
Issue:    A reconciliation mismatch is the single highest-value signal this class produces: it is the detection
          of the case where the system believes nothing went wrong but money does not add up. It is emitted at
          FINE, which is off in production. The same misuse appears at line 28 for validation failures.
Scenario: A gateway bug causes 0.3% of charges to settle at the wrong amount. Reconciliation detects every
          one of them and writes them at a level that is disabled, so zero records reach the platform. The
          discrepancy is found months later by an external auditor. The responder asks "when did this start"
          and the record cannot answer, because it was never emitted.
Fix:      Emit mismatches at WARNING as event=reconciliation_mismatch with transaction_id, expected_cents,
          actual_cents, delta_cents, source. Drive a mismatch-count metric and alert on it. Document the level
          convention for the codebase so severity is a routing decision rather than an author's mood.
```

```
[MAJOR] Context and correlation, whole file
Issue:    No correlation identifier exists anywhere. No request id, no trace/span context, no tenant, no
          service/version/instance/region fields. reconcile and retryFailed have no batch or job identifier.
          Nothing ties a charge to its retry, its ledger write, or its later settlement.
Scenario: Finance reports that one customer was charged twice. The responder has "Charged 4999 cents" lines
          with no request id, no customer id, and no card reference, spread across many instances of a service
          that does not stamp its own name or build. Determining which two log lines correspond to the two
          charges — or even which deployment produced them — is impossible from the record.
Fix:      Accept or generate a request id at the entry point, propagate W3C trace context (traceparent) into
          the gateway call and into the retry/reconcile jobs, and attach trace_id, span_id, request_id,
          customer_id, service.name, service.version, deployment.environment to every record via MDC/context
          rather than by hand at each call site.
```

```
[MAJOR] Logging as critical-path code, PaymentService.retryFailed:54 — expensiveStateDump eagerly evaluated
Issue:    t.serializeFullHistory() is invoked and the string concatenated before log.log is called, so the
          full cost is paid unconditionally regardless of whether INFO is enabled or the record is discarded.
          It is also unbounded in size and, being a full history serialization, near-certain to contain
          cardholder data — making this a content finding as well.
Scenario: A large backlog triggers a retry batch of 100k transactions. Full-history serialization per item
          drives GC pressure and latency, the log volume ceiling is hit, records are dropped, and the very
          incident the operator is trying to observe becomes invisible at the moment observability is needed.
Fix:      Delete expensiveStateDump from the log path entirely. Log transaction_id, attempt_number,
          last_error_code. If a deep dump is ever justified, guard it behind isLoggable(Level.FINE) with a
          supplier, cap its length, and redact it.
```

```
[MAJOR] Logging as critical-path code, reconcile:46-50 and retryFailed:53-56 — unbounded per-element volume
Issue:    Both methods log at INFO once per element of a caller-supplied, unbounded collection, with no rate
          limiting, sampling, or aggregation.
Scenario: A backlog day produces a list of a million transactions. The service floods the shared aggregation
          platform, exhausts the team's ingestion quota, and causes sampling or outright rejection of records
          from other teams' services during the same window. Log volume is a bounded shared resource, and this
          consumes it fastest precisely when things are going worst.
Fix:      Log a start event with the batch size, per-item records only for anomalies (mismatch, failure), and
          a summary event with counts at the end. Rate-limit or sample any per-item success record.
```

```
[MAJOR] Logging as critical-path code, PaymentService.charge:21-25 and reconcile:47
Issue:    The log statements themselves can throw. request.toString() on a partially constructed request,
          t.dump(), and t.serializeFullHistory() are all application code invoked inside a log expression, and
          string concatenation of a null field is silently wrong while a throwing toString() propagates out of
          the logging call. Line 21 executes before any validation has run.
Scenario: A malformed request arrives; toString() throws an NPE at line 21 before the method has done anything.
          The failure occurs inside the observability code, produces no record of itself, and the request fails
          with an exception that appears to come from the payment path. Logging that has never been exercised
          on the error path is untested code running in production.
Fix:      Log only pre-extracted, null-safe scalar fields. Never invoke arbitrary application serialization
          inside a log call. Add tests that exercise the failure paths — the gateway-exception, unexpected-
          exception, and mismatch branches — so the log statements on them have actually been observed to run.
```

```
[MINOR] Structure, whole file (java.util.logging with string concatenation)
Issue:    Every record except recordSettlement is a prose sentence with values interpolated. There is no
          stable event identity, no named fields, no severity-as-field, no structured output. JUL's default
          formatter also emits multi-line records (message and stack trace on separate lines) with no
          correlating identifier, which interleave unparseably under concurrency.
Scenario: A responder wants "every charge for customer X in the last hour" and must write a regular expression
          against "Charged 4999 cents" — a line that contains neither the customer nor the currency nor the
          request. The regex breaks the next time someone rewords the message.
Fix:      Move to a structured JSON logger (SLF4J + Logback/log4j2 with a JSON encoder, or an OpenTelemetry
          appender) emitting to stdout, and let the platform handle routing and retention. Use OpenTelemetry
          semantic-convention field names so the vocabulary matches other services.
```

```
[MINOR] Structure, PaymentService.charge:33 — log.info("Charged " + amountCents + " cents")
Issue:    The one business-record event on the success path omits currency, customer, card reference, gateway
          reference, and request id. "Charged 4999 cents" of what currency, for whom, against which
          authorization, is unanswerable.
Scenario: Finance asks which authorization corresponds to a disputed charge. The reference returned to the
          caller (response.getReference()) is never logged, so the log cannot be joined to the gateway's
          record or the ledger's.
Fix:      event=payment_charged with request_id, customer_id, amount_cents, currency, card_last4,
          gateway_reference, ledger_id, duration_ms.
```

```
[MINOR] Structure, PaymentService.recordSettlement:71-75 — hand-formatted key=value string
Issue:    The docstring's claims are correct today — the fields are stable, the names are consistent, and no
          cardholder data is present — and this is the best statement in the file. But the stability is
          maintained by a String.format template, and the finance dashboard parses it as text. settlement_id is
          also unvalidated input concatenated into a key=value line, so a value containing a space or an equals
          sign silently corrupts the parse.
Scenario: Someone reorders the format arguments or a settlement_id arrives containing whitespace. The finance
          dashboard silently shows zero or wrong values; nothing errors, and the breakage is noticed at
          month-end close.
Fix:      Emit the same event through the structured logger as real fields, so field identity is enforced by
          the encoder rather than by a format string. Add a test asserting the emitted field names, since they
          are a compatibility surface with a known downstream consumer.
```

```
[MINOR] Detectability, PaymentService.charge:42 — return PaymentResult.rejected("unknown")
Issue:    An unreachable-looking terminal return that is in fact the sole outcome of the swallowed generic
          exception, with no record distinguishing it from any other rejection.
Scenario: Support sees a cluster of "unknown" rejections and asks what caused them. There is no answer in the
          record, because the branch that produces this return is the one that logs nothing at all.
Fix:      Covered by adding logging to the generic catch; the result string should also carry a distinct
          reason code so caller-side metrics can separate it from validation rejections.
```

```
[NOTE] Integrity and retention, whole file
Issue:    The ledger write and the log stream are conflated as the record of what happened; there is no
          distinct, tamper-resistant audit trail for money movement and authentication events, no stated
          retention period for records that (today) contain PAN and passwords, and access to the shared
          platform is broad by design.
Scenario: An investigation needs to establish what a compromised service did. The only account is in a mutable,
          widely readable store with retention set by whatever rotation the platform defaults to.
Fix:      Separate the audit trail (payment authorization, auth attempts, settlement) from the operational
          diagnostic stream: append-only destination, restricted access that is itself logged, explicit
          retention driven by PCI DSS and privacy obligation, and secure disposal at expiry.
```

---

```
Would go unnoticed:
  - Every GatewayException: gateway outage, expired credentials, issuer-wide declines. No record at all.
  - Every unexpected exception, including a ledger write failing after the card was successfully charged —
    the customer is debited with no ledger row and no log line anywhere.
  - Every reconciliation mismatch, because it is emitted at a level disabled in production. Money not adding
    up produces zero signal.
  - Every validation rejection, same reason.
  - A retry batch aborting partway through, leaving the remainder of the transactions permanently stuck.
  - Retry outcomes generally: the log records intent to retry, never the result.
  - There is no alerting surface here at all — no metrics, no counters, nothing a user-visible symptom
    (authorization success rate, settlement lag, mismatch count) could be alerted on.

Cannot reconstruct:
  - Which request any given line belongs to; there is no correlation identifier of any kind.
  - Which service instance, build, or region produced a record.
  - Which authorization corresponds to a disputed or duplicated charge; the gateway reference is returned to
    the caller but never logged.
  - Why a payment was rejected: "invalid request", "gateway error", and "unknown" are indistinguishable in
    the record, and the underlying exception detail was discarded.
  - Whether a charge was recorded in the ledger, since the ledger call has no success or failure event.
  - How a retry attempt ended.
  - Ordering across hosts, given no guarantee of synchronized, zoned, high-resolution timestamps.

Must not be kept:
  - Cleartext customer passwords (charge:24). Treat every one as breached; force rotation.
  - Full card numbers (charge:22-25, and via request.toString() at :21).
  - Whatever else PaymentRequest.toString(), Transaction.dump(), and serializeFullHistory() render — CVV,
    expiry, cardholder name, and anything added to those types in future.
  - Customer email as the identity key; use a surrogate customer id.
  - Raw customer-supplied note text (charge:28), which is both PII and a log-injection vector.

Highest-leverage next steps:
1. Delete lines 21-25 today, and delete t.dump() and expensiveStateDump from the log paths. Then treat the
   existing aggregation platform contents as a live PAN and credential exposure: scope it, purge it, rotate
   affected passwords, and notify per PCI DSS obligation. This is an incident, not a backlog item.
2. Make redaction structural, not remembered: a redacting serializer or field-level annotation so PAN, CVV,
   and password cannot reach a log formatter through any object, present or future — including types that
   gain a sensitive field later.
3. Fill the two silent catches. The generic catch must log SEVERE with the throwable; the GatewayException
   catch must log WARNING with the gateway error code. Separate the gateway call from the ledger write so
   charged-but-unrecorded is its own alertable event.
4. Introduce correlation: request id plus W3C trace context propagated into gateway calls, reconcile, and
   retry jobs, attached implicitly via context, alongside service name, version, and environment.
5. Move to structured JSON logging on stdout with stable event names and OpenTelemetry field conventions;
   convert every statement in this file, and pin recordSettlement's field names with a test since the finance
   dashboard depends on them.
6. Raise reconciliation mismatch and validation failure to levels that are actually enabled, back them with
   counters, and alert on the user-visible symptoms — authorization success rate, mismatch count, stuck-retry
   backlog — rather than on log line counts.
7. Bound the batch methods: start event, anomaly-only per-item records, summary event with counts, and a cap
   on any diagnostic field length.
8. Test the failure paths, including the log statements on them, and deliberately exercise the resulting
   alerts end to end. Detection that has never been fired is a belief, not a capability.
```
