# simplicity-and-maintainability-review.md

Fixture: `PaymentService.java`  
Elapsed: 60s

---

```
Component:       PaymentService — synchronous card charge, reconciliation, and retry paths,
                 plus a settlement event emitter.
Rate of change:  Payment integration code with a gateway dependency and a finance-facing
                 event contract; changes arrive whenever the gateway, the ledger, or a
                 compliance requirement moves. Touched by more than one team, since the
                 settlement event has downstream consumers.
Essential complexity:  Money must move exactly once against a remote system that can fail
                 partially; a charge that succeeded at the gateway but failed to record
                 locally is a genuinely hard problem. Reconciliation exists because that
                 problem is real.
Added complexity:      A logging layer that has become an undeclared, unbounded export
                 interface for the entire request object; a control flow in charge() with
                 an unreachable-looking tail and a swallowed branch; validation and error
                 vocabulary spread thin enough that no caller can tell the difference
                 between failure modes.
```

---

```
[CRITICAL] Information hiding / leakage, PaymentService.charge:20-24
Cost:     Cardholder data, a plaintext password, and the full request object are written to
          a log stream shipped to a shared aggregation platform queryable by many teams.
          The consequence is not only a compliance breach; it is that the log becomes an
          interface nobody declared. Every field of PaymentRequest is now observable by
          arbitrary consumers, so no future change to PaymentRequest is safe, and nobody
          can enumerate who depends on the current shape. This is the unknown-unknowns
          symptom in its strongest form: from the site of a change to PaymentRequest, there
          is no way to discover what breaks.
Evidence: `log.info("Received payment request: " + request.toString())` exports whatever
          toString() happens to render — a decision made in a different file, by a different
          author, with no awareness that it feeds a shared log platform. Adding a field to
          PaymentRequest silently widens the export. The explicit line below it logs
          `getPassword()` and `getCardNumber()` directly, so the leak does not even depend
          on toString(). Note the contrast with recordSettlement below, whose comment
          asserts "No cardholder data is included" — the class holds two contradictory
          policies about what logging is for.
Fix:      Delete both statements. Log a correlation identifier and nothing derived from the
          request. If request identity is needed for debugging, introduce a
          `request.getCorrelationId()` and make PaymentRequest.toString() non-rendering for
          sensitive fields so the mistake cannot be made again — that is the
          errors-defined-out-of-existence move, and it is the one worth paying for. Do this
          now; it is not a refactor, it is a deletion, and the existing data already emitted
          needs a separate remediation conversation.
```

```
[CRITICAL] Errors defined out of existence, PaymentService.charge:31-42
Cost:     A charge that succeeds at the gateway but throws while recording to the ledger is
          caught by the bare `catch (Exception e)`, discarded silently, and reported to the
          caller as `rejected("unknown")`. The customer's card has been charged and the
          system believes it has not. No log line, no stack trace, no signal of any kind.
          A reader cannot form the question "what happened to that money," because there is
          no evidence it happened. The comment "nothing useful we can do here" states a
          conclusion that is false: the useful thing is to record that money moved.
Evidence: `ledger.record(response)` sits inside the try after `gateway.submit`. Any
          RuntimeException from the ledger — connection pool exhaustion, constraint
          violation, serialization failure — lands in the bare catch. `rejected("unknown")`
          is the only trace. Reconciliation exists precisely to catch this class of drift,
          which means the design generates the discrepancy that another method spends its
          time hunting.
Fix:      Separate the two failure domains. `gateway.submit` failing means no money moved,
          which is a clean rejection. `ledger.record` failing means money moved and must be
          recorded or escalated; it deserves its own catch that logs at SEVERE with the
          gateway reference, and either retries or raises. Remove the bare `catch
          (Exception)` entirely, or at minimum log it. Worth doing now — this is a
          correctness defect in money handling, not a structural preference.
```

```
[MAJOR] Obscurity, PaymentService.charge:31-45
Cost:     The control flow does not say what it means. After the try/catch, `return
          PaymentResult.rejected("unknown")` is reachable only via the swallowed catch, but
          a reader must trace all three branches to establish that. The result is that the
          most dangerous path in the method is the one that looks like dead code.
Evidence: Three exits with different meanings — accepted, rejected("gateway error"),
          rejected("unknown") — and the third is expressed as a fallthrough rather than as
          a decision. A reader asking "when does 'unknown' happen?" must reason about the
          absence of a return in the catch block.
Fix:      Return explicitly from each catch. The tail return should not exist. Cheap, and it
          makes the finding above visible to the next reader without them having to
          reconstruct it.
```

```
[MAJOR] State and coupling, PaymentService.retryFailed:59-63
Cost:     `expensiveStateDump` calls `serializeFullHistory()` on every transaction
          unconditionally, before the logger decides whether the level is enabled. The
          method name announces the cost, and the code pays it regardless. On a large retry
          batch this is the difference between a retry sweep completing and a retry sweep
          becoming an incident. Worse, the caller of retryFailed cannot see this cost from
          the call site — it is invisible load carried by anyone who decides how large a
          batch to pass.
Evidence: String concatenation inside `log.log(Level.INFO, ...)` is evaluated eagerly. The
          same pattern appears at line 51 with `t.dump()` in reconcile, and there the
          serialized detail is also a leakage concern: `dump()` on a Transaction in a
          payments system is very likely to contain the same cardholder fields flagged
          above, exported to the same shared platform.
Fix:      Guard with a level check or use a supplier-based log call so the serialization is
          conditional. For `t.dump()` in reconcile, the correct fix is the same as the first
          finding: log the transaction id and nothing else. Worth doing now; both are
          one-line changes.
```

```
[MINOR] Module depth, PaymentService.isValid:69-71
Cost:     Validation checks amount and non-null card number and returns a boolean, so every
          failure collapses to the single string "invalid request". The caller cannot
          distinguish a zero-amount request from a missing card, which means support
          questions about rejections are unanswerable from the response and must be answered
          from logs — logs that, per the first finding, cannot safely carry the request.
Evidence: `return PaymentResult.rejected("invalid request")` for both conditions. The
          `log.fine` above it logs `getCustomerNote()`, a free-text customer-supplied field,
          which identifies nothing useful and is itself a log-injection vector since it is
          concatenated unescaped into a shared log stream.
Fix:      Return a reason from validation and pass it through to the rejection. Replace the
          customer-note log with the correlation id. Worth doing when the rejection reasons
          next need to grow; the log line should be fixed now regardless.
```

```
[MINOR] Evolvability under real dependence, PaymentService.recordSettlement:78-85
Cost:     The comment correctly identifies that field names are load-bearing for the finance
          dashboard, which is exactly the right instinct. But nothing enforces it. The format
          string is assembled inline, so any edit to it is a silent breaking change to a
          consumer in another team's system, detectable only when their dashboard goes blank.
Evidence: `String.format("event=settlement_completed settlement_id=%s ...")`. There is no
          test asserting the field names, and no type carrying the contract. `settlementId`
          is interpolated unescaped; a value containing a space would corrupt the key-value
          parse downstream.
Fix:      Move the event into a small structured-event type whose field names are asserted by
          a test. That converts a comment into an enforced contract. Moderate cost, real
          benefit given a named external consumer — worth doing, but after the two criticals.
```

```
[NOTE] Obscurity, PaymentService — class-level
Cost:     The class holds three responsibilities with different rates of change and different
          callers: synchronous charging, batch reconciliation, and batch retry. They share
          only the gateway field. A reader opening the file to change charge() must first
          establish that the batch methods are unrelated.
Fix:      Splitting is defensible but not urgent, and this is stable working code apart from
          the defects above. Leave it; note it if the batch paths grow.
```

---

```
Trajectory:  Worse. The logging in this class is not a fixed quantity of harm — it is a
             pattern being followed. Four separate statements log whatever object is nearest,
             which means the next method added to this class will log whatever object is
             nearest to it. The recordSettlement comment shows someone knew the rule; the
             rest of the file shows the rule was not enforceable, and an unenforceable rule
             is one that decays. Meanwhile the swallowed exception is the kind of increment
             that is individually defensible ("nothing useful we can do") and collectively
             produces a system whose ledger nobody trusts.

Accept:      The gateway/ledger split and the existence of reconcile() are inherent. A remote
             payment authorization followed by local persistence cannot be made atomic, so
             drift detection is essential complexity, not added. The constructor injection is
             fine. The class-level split is not worth paying for today.

Highest-leverage next steps:
1. Delete the request, password, card number, customer note, and t.dump() logging. Then make
   PaymentRequest.toString() and Transaction.dump() incapable of rendering sensitive fields,
   so the deletion holds. Treat the already-emitted data as a separate remediation item —
   the logs are on a shared platform and the exposure predates this review.
2. Split the catch blocks so a post-authorization ledger failure is loud, distinguishable
   from a gateway failure, and never reported as "unknown". Remove the bare catch and the
   tail return.
3. Make the expensive serialization in retryFailed conditional on log level.
4. Pin the settlement event field names with a test, since an external consumer is already
   depending on them.
```
