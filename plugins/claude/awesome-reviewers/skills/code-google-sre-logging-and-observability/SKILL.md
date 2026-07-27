---
description: "A code review of what the software says about itself: whether anyone can tell what it did, whether anyone would notice when it goes wrong, and whether the record it leaves is safe to keep."
---

## Applying this review

Determine the scope first, in this order:

1. If arguments were supplied ("$ARGUMENTS"), treat them as the scope: files,
   paths, a diff, or a description of what to review.
2. Otherwise, if there are uncommitted changes, review those (`git diff HEAD`, and
   `git diff --cached` for staged work). Read enough surrounding code to judge them fairly.
3. Otherwise, ask what should be reviewed rather than guessing.

Then apply the review below. Report only what is grounded in the code you actually read,
follow the output format the review specifies, and do not modify any files: this review
produces findings, not edits.

---

# Logging and Observability Review

A code review of what the software says about itself: whether anyone can tell what it did,
whether anyone would notice when it goes wrong, and whether the record it leaves is safe to
keep.

Grounded in: OWASP Top 10 A09 Security Logging and Alerting Failures, the OWASP Logging Cheat
Sheet and ASVS Error Handling and Logging requirements, CWE-117 log injection, CWE-532
sensitive information in logs, CWE-778 insufficient logging, NIST SP 800-92 Guide to Computer
Security Log Management, the Google SRE monitoring and alerting practice, the OpenTelemetry
logs data model and semantic conventions, W3C Trace Context, and the Twelve-Factor App
treatment of logs as event streams. The rest of this document is plain language and applies
to any language, runtime, and logging library.

## Premise

Logging is usually written as a byproduct of debugging and reviewed as if it were comments.
It is neither. It is a production interface with real consumers, real failure modes, and real
liabilities.

Three consequences follow, and everything below comes from one of them.

**It is an interface.** Somebody queries it during an incident, at two in the morning, with a
system they did not write. Something machine-parses it. Something alerts on it. Field names
and event identities are an API that breaks downstream consumers when changed carelessly.

**It is code on the critical path.** It executes on every request, including the failing ones
where it matters most. It allocates, formats, blocks, writes, and can therefore be slow,
throw, deadlock, or fill a disk. Logging code that has never been tested is untested code
running in production.

**It is a liability.** Logs cross trust boundaries, get shipped to third parties, are read by
people with no need to know, outlive the data they describe, and are a favorite target for
attackers who want either to read them or to forge entries in them.

The single failure this review exists to catch: something went wrong, and nobody found out.

## How to use

- Judge the log by what it lets you reconstruct after the fact, not by whether lines are
  present. The test is: could a stranger reconstruct what happened and why, from the record
  alone, without the source code?
- Read the failure paths first. Logging on the success path is decoration; logging on the
  failure path is the product.
- For every log statement, ask who reads it and what they do differently because of it. If
  there is no answer, it is noise, and noise is the mechanism by which real signals are
  missed.
- Treat missing logging as a finding. Absence of a record is not absence of a problem, and
  under-logging is a recognized vulnerability class in its own right.

## Review dimensions

### 1. Detectability: would anyone find out?

Start here, because everything else is secondary. For each failure the code can experience,
ask whether it produces a signal, whether that signal reaches someone, and how long it would
take.

Look for:

- Every error path emitting something. Silent failure is the worst outcome in this review,
  and swallowing an exception with no record is its most common cause.
- Security-relevant events recorded whether they succeed or fail: authentication attempts,
  authorization denials, input validation failures, privilege and permission changes, account
  and credential changes, data export and deletion, configuration changes, and start, stop,
  or reconfiguration of the system. Logging only successes is a classic gap: the failures are
  the interesting ones.
- Detection of the case where a component believes nothing went wrong but something did:
  reconciliation, invariant checks, and consistency audits that emit when they disagree.
- Degraded states being visible: running on a fallback, serving stale data, operating with a
  dependency down, having shed load. A system that quietly degrades looks healthy right up
  until it is not.

Red flags:

- Caught exceptions discarded, or logged at a level nobody watches, and execution continues
  as though nothing happened.
- Retry loops that log nothing until final exhaustion, hiding a dependency that fails most of
  the time.
- Error handling so broad that the system does not know an error occurred and therefore
  cannot report one.
- A failure mode that is only discovered when a customer reports it.

### 2. Levels that mean something, and alerts that are actionable

Severity is a routing decision, not an expression of the author's feelings. The meaning of
each level must be written down and consistent, because alerting is built on it.

Look for:

- A documented convention with behavioral meaning, roughly: a level for events requiring
  human action, a level for anomalies that are handled but worth trending, a level for the
  normal business record, and a level for developer detail that is off in production.
- Errors that genuinely require action, and nothing else at that level. If a level fires
  routinely and nobody responds, it has been redefined by practice regardless of what the
  documentation says.
- Alerting on user-visible symptoms rather than on internal causes, since causes are numerous
  and change, while symptoms are what actually matters.
- Metrics as the basis for alerting and trending, with logs as the diagnostic record consulted
  after the alert fires. Alerting directly on log line counts is fragile and expensive.
- Every alert answering: what is broken, who is affected, and what should the responder do.
  An alert with no available action is an interruption, not information.

Red flags:

- Everything logged at one level, or severity chosen by how annoyed the author was.
- A routinely nonzero error rate that everyone has learned to ignore. This is the mechanism by
  which the real incident is missed, and false positives at scale are indistinguishable from
  no alerting at all.
- Alerts on causes that do not affect anyone, firing while a genuine user-visible failure goes
  unalerted.
- Warnings that are emitted thousands of times a day and mean nothing.

### 3. Structure: written for machines, read by humans

Logs are queried, aggregated, and correlated. A prose sentence with values interpolated into
it is not queryable without regular expressions that break.

Look for:

- Structured records: a stable event identity plus named fields, rather than values
  concatenated into a message string.
- Field names that are consistent across the codebase and stable over time. Common concepts
  should use conventional names rather than a different spelling per service, because a
  reader correlating three services should not need to know three vocabularies.
- Timestamps that are unambiguous: high resolution, explicit time zone or UTC, from a
  synchronized clock. Cross-host correlation is impossible without this, and a log whose
  ordering cannot be trusted is much less useful than it appears.
- Severity carried as a field rather than encoded in the text.
- Consistent identity of the actor, resource, and operation, so that "everything that happened
  to this entity" is a query rather than an investigation.
- The event stream emitted to standard output or a stream interface, leaving routing,
  buffering, aggregation, retention, and archival to the environment rather than to the
  application.

Red flags:

- Messages assembled by string concatenation with no field structure.
- The same concept named differently in different modules, so no single query finds it all.
- Multi-line output with no correlating identifier, unparseable once interleaved with other
  output.
- Local timestamps with no zone, or timestamps taken from an unsynchronized clock.
- The application managing its own log files, rotation, and retention while an aggregation
  system also exists.

### 4. Context and correlation

A record that cannot be tied to the request, the actor, and the code that produced it is
nearly useless during an incident.

Look for:

- A correlation identifier generated at the entry point, propagated through every internal
  call, across process and service boundaries, into asynchronous work, queues, retries, and
  scheduled jobs, and attached to every record.
- Propagation using the standard trace and span context, so correlation survives across
  services and tools rather than stopping at the first component that uses a different
  library.
- Identity of the origin attached automatically: service name, version, instance, region,
  environment. Evidence about behavior is meaningless if you cannot say which build produced
  it.
- Context attached once at the boundary and carried implicitly, rather than passed by hand
  into every call and forgotten in half of them.
- Enough state on error records to reconstruct the decision: the inputs that mattered, the
  branch taken, the value that was out of range, and the reason. Not just that it failed.

Red flags:

- Correlation that stops at an asynchronous boundary, a queue, a thread pool, or a retry.
- An error with no indication of which request, tenant, or user it belongs to.
- A message like "operation failed" with no operation, no subject, and no cause.
- The same request appearing under different identifiers in different services.

### 5. Content: enough to reconstruct, nothing that must not be kept

This is where the two hardest constraints meet. The record must be rich enough to be useful
and must not contain what it must not contain.

Look for:

- Credentials, tokens, session identifiers, keys, and secrets never written, including
  indirectly through logged request objects, headers, connection strings, configuration dumps,
  exception messages, and stack traces.
- Personal and regulated data minimized, masked, truncated, or referenced by identifier
  instead of value. The default should be to log a reference rather than the data.
- Redaction applied structurally, by a mechanism that cannot be forgotten, rather than by each
  author remembering. Whole-object logging is the usual way secrets escape, because the object
  gains a sensitive field later and no log statement changes.
- Untrusted input neutralized before it is written, so an attacker cannot inject line breaks,
  delimiters, or control characters to forge entries or corrupt a downstream parser. Anything
  attacker-controlled reaching a log is attacker-controlled input to whatever reads it.
- The reason for each log statement being defensible: it supports an investigation, a security
  audit, a metric, or an operator decision.

Red flags:

- Entire request, response, configuration, or user objects serialized into a log.
- Debug logging of payloads that is disabled in production only by configuration, and would
  expose everything if enabled during an incident, which is exactly when someone will enable
  it.
- User-supplied values written raw.
- Sensitive detail exposed to the caller in an error response as well as to the log. Users get
  a reference; the log gets the detail.
- No stated retention period for records that contain personal data.

### 6. Logging as production code on the critical path

Everything the rest of the codebase must satisfy applies to the code that writes logs, and it
is usually exempted by habit.

Look for:

- Bounded cost: no expensive serialization, string building, or computation performed before
  the level check decides the record will be discarded.
- Volume bounds: rate limiting, sampling, or aggregation for anything that can fire per item
  in a loop, per retry, or per element of an unbounded collection. Log volume is a resource
  with a ceiling, and exhausting it can take down the system it was meant to explain.
- Bounded field sizes, so a large input cannot produce an unbounded record.
- Failure of the logging subsystem being non-fatal: a full disk, an unreachable collector, or
  a serialization error must not crash the request or, worse, the process.
- Non-blocking behavior on latency-sensitive paths, with an explicit decision about what
  happens when the buffer fills: drop, block, or degrade. Dropping silently is a decision too,
  and it should be a deliberate one that is itself visible.
- No reentrancy: the logging path must not call back into code that logs, and must not take a
  lock held by the code it is reporting on.
- Correctness under concurrency: interleaved records must remain individually parseable.
- The logging path itself being exercised by tests, including the case where it fails, and
  including the error paths where the log statements live.

Red flags:

- Expensive formatting evaluated eagerly regardless of level.
- Logging inside a hot loop or per element of a collection with no bound.
- An exception thrown from within a log statement, from formatting, serialization, or a null
  reference in the very error path being reported.
- Synchronous writes to a remote collector on the request path.
- Log statements that appear only on error paths, which are precisely the paths no test
  exercises, so nobody has ever seen them run.

### 7. Integrity, retention, and access

The record is evidence. Evidence that can be altered, deleted, or read by anyone is not
evidence.

Look for:

- Protection against tampering and deletion for anything used as an audit trail: append-only
  storage, write-once destinations, or off-host shipping so a compromised host cannot erase
  its own history.
- Prompt transmission off the originating machine, since local-only records are lost with the
  machine.
- Access to logs restricted and itself recorded, because logs concentrate sensitive data from
  across the system and become a target in their own right.
- Protection in transit and at rest, proportional to the sensitivity of what they contain.
- An explicit retention period for each class of record, derived from operational need and
  legal obligation rather than from disk capacity, with secure disposal at the end of it.
- A distinction between the operational diagnostic stream and the audit trail. They have
  different consumers, different retention, different integrity requirements, and should not
  be conflated.
- Backup or redundancy for records that must survive.

Red flags:

- Audit records written to the same mutable store as application data, deletable by the
  application.
- Records kept indefinitely by default, including ones containing personal data.
- Broad read access, so that the log store is a way to read data the reader could not
  otherwise access.
- Retention determined by whatever rotation was configured years ago.

### 8. Sustained usefulness

Logging decays. It is written during one incident and never revisited, while the code around
it changes.

Look for:

- Log statements maintained alongside the code: still accurate, still referencing variables
  that exist, still describing what the function now does.
- Removal of statements that no longer earn their place. Noise has a cost, and the cost is
  paid at the worst possible moment.
- Field names and event identities treated as a compatibility surface, with changes considered
  against dashboards, alerts, and queries that depend on them.
- Evidence that the record has actually been used: an incident review that relied on it, a
  gap identified afterward and filled. The best source of logging requirements is the last
  incident.
- Verification that the detection actually works, by exercising it deliberately rather than
  assuming: does the alert fire, does the record appear, does it reach the destination?

Red flags:

- Commented-out log statements, and statements referring to a previous design.
- A field renamed with no check on what consumed it, silently emptying a dashboard.
- Detection that has never been tested, so nobody knows whether the alert path works.
- An incident review concluding that the necessary information was not recorded, with no
  change made afterward.

## Severity

Rank by whether a real failure could go unnoticed, and by what the record itself exposes.

- **Critical**: secrets, credentials, or regulated personal data written to logs. A
  security-relevant failure with no record at all. Audit records that the application can
  alter or delete. Logging that can crash the process or exhaust a resource in production.
  Attacker-controlled input written unneutralized where a downstream system interprets it.
- **Major**: error and failure paths that produce no usable signal. No correlation identifier,
  making incident reconstruction infeasible. Alerting on causes while user-visible symptoms go
  unalerted, or an alert stream so noisy it is ignored. Unbounded log volume. Logs never
  leaving the host. No retention limit on personal data.
- **Minor**: unstructured messages where structure is available. Inconsistent field names or
  levels. Missing context that would shorten an investigation. Expensive formatting evaluated
  before the level check.
- **Note**: noisy or obsolete statements, unclear wording, absent conventions documentation.

Two rules for ranking. Silent failure outranks noisy failure, always. And weigh the record's
liability alongside its utility: a log that leaks is a defect even when it is otherwise
excellent.

## Output format

Open by fixing the frame:

```
Component:        <what is under review>
Failure modes:    <what can go wrong here>
Consumers:        <who reads this, and what they do with it>
Sensitive data in scope: <what must never appear in a record>
```

Then each finding:

```
[SEVERITY] <dimension>, <file>:<line or symbol>
Issue:    What is wrong or missing, concretely.
Scenario: The specific incident in which this bites: what fails, what the responder sees,
          and what they cannot determine.
Fix:      The specific change: the event to add, field to attach, value to redact, bound to
          impose, level to correct, or statement to delete.
```

Close with:

```
Would go unnoticed: <failures that today produce no signal reaching anyone>
Cannot reconstruct: <questions an incident responder could not answer from the record>
Must not be kept:   <anything recorded that should not be>
Highest-leverage next steps:
1. ...
```

## Maxims

- The failure to catch is the one nobody found out about.
- Logs are a production interface with consumers, not a debugging byproduct.
- Read the failure paths first. The success path is decoration.
- If nobody acts on it, it is noise, and noise is how the real signal gets missed.
- An alert with no available action is an interruption.
- Alert on what users feel, not on what components report.
- Write for the machine that queries it and the stranger who reads it at two in the morning.
- A record with no correlation identifier is a record about nothing in particular.
- Log a reference to the data, not the data.
- If redaction depends on remembering, it will be forgotten. Make it structural.
- Anything an attacker can put in a log is input to whatever reads that log.
- Logging is code on the critical path, and it runs on the paths that were never tested.
- Log volume is a bounded resource, and the ceiling is reached during the incident.
- Evidence that can be altered or deleted is not evidence.
- Records outlive the systems that made them. Decide how long before you decide what.
- Detection that has never been exercised is a belief, not a capability.
