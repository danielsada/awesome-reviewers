# safety-critical-certification-review.md

Fixture: `PaymentService.java`  
Elapsed: 206s

---

# Safety Critical Certification Review

```
Component:              com.example.payments.PaymentService — synchronous card authorization,
                        settlement event emission, reconciliation, and retry of failed
                        transactions. Production. Handles cardholder data (PAN) and
                        customer credentials.

Consequence of failure: Two distinct hazards, both realized rather than hypothetical.
                        (a) Permanent, irrevocable disclosure of primary account numbers and
                        cleartext customer passwords to every engineer, contractor, and
                        service account with query access to the shared log aggregation
                        platform, plus its backups, replicas, and retention archives.
                        Reaches: cardholders (fraud, credential-stuffing against their reuse
                        of that password elsewhere), the issuer, and the operator (PCI DSS
                        Req. 3.3/3.4/8.3 breach, forensic investigation, card-brand fines,
                        loss of the ability to process cards at all).
                        (b) Financial loss and money-state divergence: customers charged
                        without a ledger record, charged twice, or told a payment failed
                        when it succeeded. Reaches: individual cardholders directly, and the
                        operator's books.
                        No loss of life or injury. This is not flight software.

Assurance level applied: High-but-not-catastrophic. Concretely: requirements-based testing
                        with normal-range and robustness cases, statement and decision
                        coverage with every gap resolved, bidirectional traceability,
                        independent review of the data-handling and money-handling paths,
                        and demonstrated bounds on the paths that must not fail.
                        MC/DC and independent reimplementation are NOT demanded here and
                        would be a review defect to demand — the decisions in this file are
                        simple and failure is recoverable financially, not physically.
                        The level is set by (a): disclosure is the one consequence that
                        cannot be undone by a compensating transaction. Everything below is
                        justified against that.

Evidence available:     The source of one class. That is the entire evidentiary record
                        supplied. One Javadoc comment making a substantive safety claim.
                        One inline comment recording a decision.

Evidence absent:        Requirements (system or low-level) for charge, reconcile,
                        retryFailed, recordSettlement, or isValid. Any statement of what
                        constitutes a valid PaymentRequest. Any statement of required
                        behavior on gateway failure, ledger failure, or partial completion.
                        Any trace from code to requirement or requirement to test. Any test
                        case. Any coverage measurement. Any review record. Any logging or
                        data-classification standard, and any tooling that enforces one. Any
                        redaction/masking filter, appender configuration, or log retention
                        and access policy. Any timeout, retry bound, or resource bound.
                        Any build, version, or dependency baseline. Any static analysis
                        result. In this review, absence of evidence is reported as
                        unsubstantiated, not as a pass — except where the code itself
                        disproves the claim, which it does in several places below.
```

---

## Findings

```
[CRITICAL] Isolation and coupling / data classification — charge(), lines logging
           customer email, password, and card number
Gap:      Cleartext PAN and cleartext customer password are written to the application log
          at INFO. There is no masking, no truncation, no tokenization, and no evidence of
          any downstream redaction filter. The destination is stated to be a shared
          aggregation platform queried by many teams — i.e. the data crosses a boundary from
          a high-criticality component into a low-criticality, broadly-readable one, and the
          receiver neither validates nor protects it. All rigor spent on the payment path is
          void the moment the data lands there.
Hazard:   Every logged PAN is compromised for the life of the log retention window plus every
          backup of it. Passwords are worse: they are not rotatable by the operator, they are
          typically reused by the cardholder on other services, and their disclosure is not
          detectable by the victim. Reaches cardholders directly and every downstream service
          where they reused that credential. Log data is also, by design, replicated and
          hard to recall — this is a disclosure that cannot be walked back once the line is
          emitted.
Evidence: The three concatenations are unconditional and precede all validation. No
          counter-evidence of a masking layer was supplied; the Javadoc at the bottom of the
          file asserting "No cardholder data is included" for a *different* method is weak
          evidence that the author knew the distinction mattered and did not apply it here.
Fix:      Delete these two log statements outright. There is no redacted version of them worth
          keeping: the email is at best low value, the password has zero legitimate reason to
          exist in a log under any transformation, and the PAN must never appear. Replace with
          a correlation identifier (see the correlation-ID finding). Then: write the low-level
          requirement "PaymentService shall not emit cardholder data, authentication
          credentials, or customer free-text to any log sink"; add a robustness test that
          drives charge() with a known sentinel PAN and password and asserts the captured log
          output contains neither; enforce with a static rule or an appender-level pattern
          deny-list so the property is held by tooling rather than reviewer vigilance. Treat
          existing logs as a breach: scope the retention window, purge, and follow incident
          process.
```

```
[CRITICAL] Determinism and failure behavior — charge(), catch (Exception e) with the comment
           "nothing useful we can do here"
Gap:      A generic Exception is caught, discarded without being logged, rethrown, or counted,
          and the method falls through to rejected("unknown"). The exception variable is bound
          and never read. This block sits downstream of both gateway.submit() and
          ledger.record(), so it swallows failures of two operations with completely different
          money semantics. The comment is a derived decision — an implementation-invented
          policy that partial completion shall be silently discarded — recorded as an
          assertion with no justification and never fed back to whoever owns the financial
          risk.
Hazard:   The specific realizable sequence: gateway.submit() succeeds and the customer's card
          is charged; ledger.record() throws (database down, constraint violation, serializer
          fault); the exception is swallowed; the caller receives rejected("unknown"); the
          customer is told the payment failed. The money has moved and no record of it exists
          in this system. Nobody is paged, nothing is alerted, no log line is written — the
          failure is completely silent, which is the worst class of failure because there is
          no signal anyone could act on. Reconciliation cannot repair it because reconcile()
          works from transactions this system knows about, and it does not know about this
          one. If the caller retries on "unknown", the customer is charged twice.
Evidence: The catch block's body is a single comment. There is no log call, no metric, no
          rethrow. The fall-through return is textually present and reachable only via this
          path.
Fix:      Delete the blanket catch. Let unexpected exceptions propagate to a boundary that can
          record them, or catch narrowly and record loudly. Then address the underlying design
          defect, which the catch is masking: write a requirement distinguishing three outcomes
          — "definitely not charged", "definitely charged and recorded", and "charged, ledger
          write failed" — and give the third one a real disposition (durable outbox / write the
          gateway reference to a recovery queue before acknowledging, and alert). Add test
          cases: ledger.record() throws after a successful submit; gateway.submit() throws;
          ledger.record() times out. Assert on the observable outcome for each. This is the
          finding to fix first among the money-handling ones.
```

```
[CRITICAL] Requirements / robustness — isValid()
Gap:      The entire input contract for a payment is `getAmountCents() > 0 &&
          getCardNumber() != null`. No requirement states what a valid PaymentRequest is, so
          there is nothing to verify this against — but even absent a requirement, the check
          is disprovably insufficient. It admits: any non-null string as a card number
          (empty, "hello", 400 characters, containing newlines); amounts up to Long.MAX_VALUE;
          null customer, null currency, null email; expired or absent expiry; absent CVV.
          There is no upper bound on amount at all.
Hazard:   Malformed PANs are forwarded to the gateway and, before that, written to the log
          (see the disclosure finding — an attacker-controlled "card number" is an
          attacker-controlled log injection vector). An unbounded amount means a defect or a
          malicious caller upstream can submit an arbitrarily large charge with no ceiling
          this service enforces; "amount is positive" is not a business rule, it is the
          absence of one. Reaches cardholders (incorrect charges) and the operator (gateway
          rejection rates, chargebacks, and in the unbounded-amount case, direct loss).
Evidence: The method body is two conjuncts. It is a decision with two conditions and no test
          demonstrating either condition independently affecting the outcome, which at this
          assurance level is acceptable for MC/DC purposes but not for the substantive gap:
          nothing establishes that these two conjuncts are the correct set.
Fix:      Write the low-level requirement enumerating every field, its permitted range, and
          its rejection behavior — including an explicit maximum amount with a recorded
          justification for the figure chosen. Implement structural PAN validation (length,
          digits-only, Luhn) and a currency/amount bound. Add robustness test cases per the
          "input validation routine tested only with valid input" red flag: null request,
          null and empty and non-numeric card number, amount 0, amount -1, amount 1,
          amount Long.MAX_VALUE, amount at bound and bound+1, missing currency. An input
          validator with no invalid-input tests is unverified by construction.
```

```
[MAJOR] Isolation and coupling / determinism — gateway.submit() and gateway.resubmit()
Gap:      A third-party dependency sits on the synchronous critical path with no timeout, no
        circuit breaker, no bulkhead, and no assessment of its failure modes. The critical
        path's latency is entirely determined by a component this file does not control.
Hazard:   A hung or slow gateway holds the calling thread indefinitely. Under load this
          exhausts the request thread pool and the failure propagates outward: the payment
          service stops serving *all* requests, including ones that would have succeeded.
          There is no deadline stated anywhere and therefore nothing measuring whether one is
          met. Reaches all customers simultaneously, not just the one whose gateway call hung.
Evidence: No timeout is visible at this call site. Whether GatewayClient imposes one
          internally is unsubstantiated — it may, but no artifact establishes it, and a
          property this important should not rest on an unexamined assumption about a
          collaborator.
Fix:      Establish and document the worst-case time bound for a charge, justified by the
          gateway's published SLA. Enforce it with an explicit timeout at or around this call.
          Define and test the behavior at the bound — which specifically means deciding
          whether a timed-out submit is "not charged" or "unknown", because it is the latter.
          Add a test that drives a gateway stub which never returns and asserts the call
          terminates within the bound.
```

```
[MAJOR] Determinism and bounded resources — retryFailed()
Gap:      Unbounded iteration over a caller-supplied list, calling an external service, with
          no retry count, no backoff, no per-item error handling, and no cap on list size.
          gateway.resubmit(t) is not wrapped: the first throw aborts the loop, leaving the
          remaining transactions silently unprocessed with no record of where it stopped.
          Nothing in the code or in any requirement establishes that a transaction cannot be
          passed to retryFailed() repeatedly, or that resubmit is idempotent.
Hazard:   Two failure modes. First, duplicate charges: if resubmit is not idempotent and a
          transaction is retried after a submit that actually succeeded, the cardholder is
          charged again — real money, real chargebacks, reaching individual customers.
          Second, retry amplification: an unbounded retry loop against a degraded gateway is
          the classic mechanism for converting a partial outage into a total one, and for
          getting the operator's traffic throttled or blocked by the gateway. A mid-loop
          exception additionally produces a silent partial completion.
Evidence: The loop has no bound and no try/catch. No idempotency key is passed. Whether
          Transaction carries one is unsubstantiated.
Fix:      State and justify a maximum retry count and a maximum batch size; enforce both.
          Add backoff. Require and pass an idempotency key on every resubmit, and write the
          requirement that makes gateway-side deduplication mandatory rather than hoped-for.
          Handle per-item failure so one bad transaction does not abandon the rest, and record
          which items were and were not processed. Add tests at the bound: batch of size
          limit, limit+1, a middle item throwing, the same transaction submitted twice.
```

```
[MAJOR] Trust in tools / determinism — retryFailed(), expensiveStateDump(t), and every other
        string-concatenated log argument
Gap:      expensiveStateDump() calls t.serializeFullHistory() and the result is concatenated
          into the message *before* log.log() is invoked. The work is unconditional: it
          executes at full cost even when the level is disabled, because argument evaluation
          precedes the level check. The same eager-evaluation defect applies to the two
          log.fine() calls, whose concatenations are performed on every invocation despite
          FINE being disabled under any normal production configuration. The method name
          documents that the author knew the call was expensive and shipped it on the hot
          path anyway.
Hazard:   Unbounded, unmeasured CPU and allocation on the retry path — precisely the path that
          runs during an incident, when the system is already degraded and the batch is
          largest. "Full history" serialization is O(transaction age) with no stated ceiling.
          This is a latency and memory-pressure amplifier that activates exactly when it can
          do the most harm. It also means the FINE-level lines cost money in production while
          producing no output.
Evidence: Java evaluates arguments before the call; no supplier/lambda form and no
          isLoggable() guard is used anywhere in the file.
Fix:      Use the Supplier-based log overloads (log.log(Level.FINE, () -> ...)) or guard with
          isLoggable(). Establish and enforce a bound on serializeFullHistory() output size.
          Then reconsider whether a full history dump belongs in a log line at all — see the
          unbounded-log-volume finding.
```

```
[MAJOR] Isolation and coupling — reconcile(), "full detail " + t.dump(), and
        charge(), "Received payment request: " + request.toString()
Gap:      Two calls emit an entire object's serialized state into the log with no declared
          contract about what those objects contain. PaymentRequest is known from the same
          method to carry a PAN and a password; request.toString() therefore very likely
          re-emits both, and does so on the first line of the method. What Transaction.dump()
          contains is unsubstantiated — and that is the finding, because a log statement whose
          content is defined by a method on another class has no reviewable data
          classification. A future field added to either class silently becomes a new log
          field, with no change to this file, no review, and no test failure.
Hazard:   Uncontrolled disclosure with an open-ended future: the set of data reaching the
          shared aggregation platform is defined by whoever last edited PaymentRequest or
          Transaction, not by anyone reviewing the logging. This is how PANs return after
          being removed. Reaches the same broad internal audience as the primary disclosure
          finding, and additionally defeats any future audit, since no one can enumerate what
          is in the logs by reading the logging code.
Evidence: Both call sites delegate content entirely to an unreviewed toString/dump. No
          contract, annotation, or test constrains either.
Fix:      Never log whole domain objects on a path that touches cardholder data. Log an
          explicit, enumerated field list. If a dump is genuinely needed for reconciliation,
          route it to a restricted sink with its own access control and retention, and write
          the requirement that fixes which fields it may contain plus a test asserting the
          serialized form against a golden field set so that adding a sensitive field breaks
          the build.
```

```
[MAJOR] Determinism and bounded resources — reconcile() and retryFailed(), log volume
Gap:      Both methods emit at least one unbounded-size log line per element of an
          unbounded-size input list, at INFO. Log volume is a consumable with a real ceiling
          — disk, ingest quota, aggregation-platform rate limits, and cost — and no bound is
          established, enforced, or measured here.
Hazard:   A large reconciliation batch can saturate the log pipeline. The consequence is not
          merely cost: when the ingest quota is exhausted, *other* teams' logs are dropped,
          including the ones someone is using to diagnose an unrelated incident. A
          low-criticality concern (verbose reconciliation output) damages a shared resource
          that higher-criticality operations depend on. Back-pressure from a synchronous
          appender can additionally stall the reconciliation thread itself.
Evidence: Per-element INFO logging with no sampling, no aggregation, no batch-size limit.
Fix:      Log per-batch summaries at INFO and per-element detail at DEBUG behind a guard, or
          sample. State the maximum batch size and the maximum expected log volume per run,
          justify both, and test at the bound.
```

```
[MAJOR] Requirements / silent failure — charge(), catch (GatewayException e)
Gap:      A gateway failure returns rejected("gateway error") and logs nothing. The exception
          — which carries the gateway's decline code, error detail, and whatever diagnostic
          context exists — is discarded. The caller receives an opaque three-word string with
          no way to distinguish a hard decline from a network fault from a malformed request
          from an authentication failure against the gateway.
Hazard:   Operationally blind failure. A gateway misconfiguration that declines 100% of
          traffic produces the same observable output as normal decline traffic: no error
          logs, no distinguishable signal. Nobody is alerted, and the first indication is a
          revenue report. Additionally the caller cannot make a correct retry decision,
          because "gateway error" does not say whether retrying is safe — which feeds
          directly into the duplicate-charge hazard in retryFailed().
Evidence: The catch block returns without logging. Compare with the success path, which logs
          at INFO — the code is more observable when it works than when it fails, which is
          inverted.
Fix:      Log the exception (the throwable, not its message string) at WARNING or SEVERE with
          the correlation ID. Write the requirement enumerating the failure taxonomy the
          caller must be able to distinguish, and give PaymentResult a typed reason. Add a
          test asserting that a GatewayException produces both the correct result and a
          recorded diagnostic.
```

```
[MAJOR] Requirements / traceability — the whole file
Gap:      No requirement exists for any of the four public methods, therefore no trace exists
          in either direction, therefore no test can be shown to verify anything, therefore
          coverage — if it were measured, and no evidence says it is — would measure nothing
          meaningful. Every behavior in this file is currently in the third category the
          instructions say should not exist: neither required nor identified as derived.
Hazard:   This is the finding that makes all the others harder to fix and easier to
          reintroduce. Without a requirement stating "no cardholder data in logs", the
          disclosure defect is a matter of opinion between reviewers and will return with the
          next edit. Without a requirement stating the partial-completion behavior, the
          swallowed exception will be re-added by someone who also concludes there is nothing
          useful to do.
Evidence: One Javadoc block, on the least consequential method in the file. Nothing else.
Fix:      Write low-level requirements for charge (success, decline, gateway failure, ledger
          failure, partial completion, validation failure), for isValid (the full field
          contract), for retryFailed (bound, idempotency, per-item failure), for reconcile
          (what a mismatch obliges), and a cross-cutting data-handling requirement covering
          logging. Then build the trace from each to a test case. Do this before adding
          tests, so that the tests are derived from the requirements rather than read off
          this implementation — tests written against the current code would encode the
          disclosure and the silent swallow as expected behavior.
```

```
[MAJOR] Conformance / robustness — recordSettlement(), and the Javadoc claim attached to it
Gap:      Two problems, one of them the Javadoc itself. (1) settlementId is interpolated
          unescaped into a key=value structured log line that the finance dashboard parses.
          If settlementId can contain a space, an equals sign, or a newline, a caller can
          inject or forge fields — e.g. an ID ending in "x amount_cents=999999" produces a
          line the dashboard parses with an attacker-chosen amount, and a newline produces an
          entire fabricated settlement_completed event. Nothing here validates it. (2) The
          Javadoc asserts "No cardholder data is included" as a flat statement of fact. That
          is a safety claim with no enforcing artifact behind it: no validation, no test, no
          type constraint. It is true only as long as every future caller happens to pass a
          settlementId that is not a PAN. A comment is not a control.
Hazard:   Forged or corrupted settlement records in the finance dashboard — financial
          reporting that is wrong in an attacker-influenced or defect-influenced direction,
          with the log line looking entirely well-formed to its consumer. The Javadoc's
          hazard is subtler and worth naming separately: it is a claim a future reviewer will
          rely on instead of re-deriving, which is exactly the failure mode the "correctness
          is evidenced, not claimed" maxim addresses. The comment currently makes the file
          *less* safe than no comment would, because it discourages the check.
Evidence: String.format with no escaping and no precondition. A Javadoc sentence asserting a
          property that nothing enforces.
Fix:      Validate settlementId against a strict pattern (or use a real structured-logging API
          that escapes field values) and reject or sanitize anything outside it. Convert the
          Javadoc claim into a low-level requirement plus a test: pass a sentinel PAN and a
          newline-bearing ID as settlementId and assert the emitted line is rejected or
          escaped. Then the comment describes an evidenced property rather than a hope.
```

```
[MINOR] Requirements / robustness — charge(), log.fine("Validation failed for request from "
        + request.getCustomerNote())
Gap:      The sole diagnostic for a rejected payment is emitted at FINE — invisible under
        normal production configuration — and identifies the request by a customer-supplied
        free-text note rather than by any stable identifier. The note is unvalidated
        attacker-controlled text being concatenated into a log record.
Hazard:   Two effects. Diagnostically, validation rejections are unobservable in production:
          a change that starts rejecting all traffic produces silence. Security-wise, a
          free-text field written verbatim into a log gives the submitter control over log
          content — CRLF injection to forge adjacent log records, or oversized notes to bloat
          them — in the same shared platform other teams trust. Also note this line records
          *that* validation failed but not *which* check failed, so even when enabled it does
          not support diagnosis.
Evidence: Level.FINE, customer-controlled field, no sanitization, no identification of the
          failing condition. Severity is Minor rather than Major only because isValid()
          currently has just two conditions and the request is rejected before reaching the
          gateway; it rises with the fix to isValid().
Fix:      Raise to INFO or WARNING, replace getCustomerNote() with the correlation ID, and
          include which validation clause failed. Never log customer free-text; if it must be
          logged, escape control characters and truncate to a stated maximum length.
```

```
[MINOR] Traceability / observability — the whole file
Gap:      No correlation identifier, transaction ID, or request ID appears in any log line in
          charge(). The lines are currently correlatable only by the PAN and password they
          contain — which is to say, removing the disclosure defect (correctly) would leave
          the charge path with no way to tie its log lines together at all.
Hazard:   Incidents cannot be reconstructed. A specific customer's failed payment cannot be
          traced through the service, so the partial-completion and duplicate-charge hazards
          above become undiagnosable as well as unalerted. This finding must be fixed
          *together with* the disclosure finding, not after it.
Evidence: No MDC, no context object, no ID parameter on any log statement.
Fix:      Thread a correlation ID through charge/reconcile/retryFailed and include it in every
          log line. Make it the primary key of the log record.
```

```
[MINOR] Requirements — reconcile(), the !t.matches() branch
Gap:      A detected reconciliation mismatch — the condition this method exists to find —
          results in one FINE-level log line and no other action. No return value, no
          counter, no exception, no alert. The method returns void, so a caller cannot learn
          that any mismatch occurred.
Hazard:   Reconciliation runs, finds a discrepancy between the ledger and reality, and
          discards the finding. At the default log level the discovery is not even recorded.
          A method whose entire purpose is detecting money-state divergence is currently
          incapable of reporting it — this is silent failure of a control, and controls that
          fail silently are worse than absent controls because their presence is taken as
          assurance.
Evidence: The branch body is a single log.fine call. The method signature returns void.
Fix:      Write the requirement stating what a mismatch obliges (return a result set, raise a
          counter/alert, or fail the batch), implement it, and add a test with a
          deliberately mismatched transaction asserting the obligation is discharged.
```

```
[MINOR] Derived requirements — the fall-through `return PaymentResult.rejected("unknown")`
Gap:      A third result string, distinct from "invalid request" and "gateway error", reachable
        only via the swallowed generic exception. No requirement describes it, no caller
        contract defines how to handle it, and its existence is an artifact of the control
        flow rather than a decision anyone made. The three reason strings are untyped
        free-form literals with no enumeration.
Hazard:   Callers must string-match to branch on outcome, and one of the three values means
          "an unspecified thing went wrong at an unspecified point, possibly after the money
          moved". A caller that treats "unknown" as safe-to-retry causes double charges;
          one that treats it as terminal loses a real payment. Both are defensible readings
          of the code, which is the defect.
Evidence: Three bare string literals; no enum, no documented contract; the "unknown" path
          exists only because the catch block above it returns nothing.
Fix:      Replace with a typed outcome enum whose members are enumerated in a requirement.
          The "unknown" member should be eliminated by the fix to the swallowed-exception
          finding, not merely renamed.
```

```
[NOTE] Conformance to declared standards — java.util.logging with manual concatenation
Gap:      Every log call builds its message by string concatenation into an unstructured line.
        There is no structured logging API, no field-typed API, and no interception point at
        which a redaction or classification policy could be enforced centrally. The one
        method that attempts structure (recordSettlement) does it by hand with String.format,
        which is why it is injectable.
Hazard:   No direct hazard on its own; it is the substrate that makes the disclosure findings
          easy to commit and hard to prevent. With concatenation there is nothing for a
          linter or appender to inspect and no place to attach a "this field is sensitive"
          marker.
Evidence: All eight log call sites use concatenation or String.format.
Fix:      Adopt a structured logging API with typed key/value fields and a central redaction
          filter, so that "no cardholder data in logs" becomes a property enforced by
          tooling rather than by every future author remembering.
```

```
[NOTE] Configuration management and reproducibility — the review scope itself
Gap:      This review can be attached to no version. No commit, no build identifier, no
        dependency baseline, and no tool versions were supplied. GatewayClient,
        LedgerRepository, PaymentRequest, PaymentResult, and Transaction are unversioned
        collaborators whose contracts several findings above depend on.
Hazard:   The findings cannot be marked resolved against an identified artifact, and any
          future claim that "this was reviewed" will not be able to say what was reviewed.
Evidence: A single file, presented without provenance.
Fix:      Record the commit SHA this review applies to, and re-verify against the collaborator
          contracts once they are available.
```

---

```
Substantiated:
  - Cleartext PAN and cleartext password are written to a log at INFO on every charge
    attempt, before validation. Read directly from the source; no inference required.
  - A generic exception is caught and discarded with no logging, rethrow, or metric, and
    control falls through to a generic rejection. Read directly from the source.
  - GatewayException is caught and discarded without logging.
  - isValid() enforces exactly two conditions: amount strictly positive, card number
    non-null. No upper bound on amount exists.
  - expensiveStateDump() is evaluated unconditionally regardless of log level; both
    log.fine() calls likewise perform their concatenation unconditionally.
  - retryFailed() has no retry bound, no backoff, no per-item error handling, and no
    idempotency key at the call site.
  - reconcile() and retryFailed() emit one unbounded log line per element of an unbounded
    list.
  - settlementId is interpolated into a parsed key=value log line with no escaping or
    validation.
  - No correlation identifier exists in any log statement.
  - Customer-supplied free text (getCustomerNote) is concatenated into a log record
    unsanitized.
  - A detected reconciliation mismatch produces only a FINE log line and is not reported to
    the caller.

Unsubstantiated (may well be true; no evidence was supplied either way — filed as findings,
not as passes):
  - That any test exists for this class.
  - That any coverage has ever been measured on it, at any depth.
  - That anyone other than the author has reviewed the payment path, or that any review
    record exists.
  - That a log redaction, masking, or tokenization filter exists downstream and would catch
    the PAN and password before ingest. If such a filter exists it changes the *likelihood*
    of the disclosure finding but not its severity, because nothing in this component
    depends on it, references it, or tests it — the property would be held by an unexamined
    external control.
  - That GatewayClient imposes an internal timeout on submit/resubmit.
  - That gateway.resubmit() is idempotent, or that Transaction carries an idempotency key.
  - What Transaction.dump() and Transaction.serializeFullHistory() actually contain, and
    whether either includes cardholder data. Given that this is a payments Transaction, the
    prudent assumption is that they do.
  - What PaymentRequest.toString() emits — though given the fields accessed three lines
    later, PAN and password are the likely content.
  - That ledger.record() is transactional with respect to gateway.submit(), or that any
    recovery mechanism exists for the partial-completion case.
  - That log retention, access control, and geographic residency for the shared aggregation
    platform are compatible with holding cardholder data. (They are almost certainly not,
    but no artifact was examined.)
  - That any coding, logging, or data-classification standard applies to this repository, or
    that any tooling enforces one.

Disproven:
  - "Authenticating customer ... with password ..." — the log line asserts an authentication
    step that the method does not perform. No credential is checked, compared, or passed to
    any authenticator; the password is read solely in order to be logged. The code's own
    narration of itself is false, and a reader relying on this line would believe an
    authorization control exists where none does. The field is pure liability with zero
    functional use.
  - "No cardholder data is included" (recordSettlement Javadoc) — not disproven for that
    method as currently called, but disproven as a property of the class: the same class
    logs cardholder data unconditionally forty lines earlier. Nothing constrains
    settlementId, so the claim is unenforced even locally. Filed as disproven-as-stated
    because it reads as a class-level assurance and is relied upon as one.
  - The implicit claim that charge() reports payment outcomes accurately to its caller — the
    ledger-failure path returns a rejection for a payment that succeeded.

Highest-leverage next steps:
  1. Delete the two log statements containing the password, PAN, and email, and the
     request.toString() line. Immediately. This is a one-line-per-statement change that
     removes the only irreversible consequence in the file. Then treat existing logs as a
     disclosure incident: determine the retention window, purge, and assess whether
     notification is required.
  2. Remove the blanket catch(Exception) and define the partial-completion behavior. The
     silent swallow between gateway.submit() and ledger.record() is the one defect here that
     silently loses customer money with no signal to anyone.
  3. Add a correlation ID through all three public paths and log the two failure paths
     (validation, gateway) at an enabled level. Do this in the same change as step 1, so the
     service does not pass through a state where it is neither leaking nor observable.
  4. Write the low-level requirements — data handling in logs, the isValid field contract,
     the charge outcome taxonomy, the retry bound and idempotency obligation — before
     writing tests, so the tests are derived from intent rather than from this
     implementation. Tests written against the current code would ratify every finding above
     as expected behavior.
  5. Enforce the logging property with tooling: a structured logging API with central
     redaction, plus a test that drives charge() with sentinel credentials and asserts the
     captured output contains neither. Reviewer vigilance already failed once here.
  6. Bound the unbounded: timeout on gateway calls, retry limit and backoff in retryFailed,
     batch-size limit and lazy evaluation on the reconcile and retry log paths. Justify each
     figure in writing and test at the bound.
```
