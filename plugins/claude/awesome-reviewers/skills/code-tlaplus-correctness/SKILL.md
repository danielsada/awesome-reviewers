---
description: "A code review that treats the system as a state machine and asks what must always be true of it, what must eventually become true of it, and whether the code actually guarantees either. Use this on concurrent code, distributed interactions, protocols, state machines, workflows, caches, schedulers, retries, migrations, and anything where \"it worked when I ran it\" is not evidence. It is language-agnostic."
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

# Correctness Properties Review

A code review that treats the system as a state machine and asks what must always be true of
it, what must eventually become true of it, and whether the code actually guarantees either.

This is not a request for a formal proof, and it does not require a specification language or
a model checker. It asks for the thinking those tools force: name the state, name the
properties, enumerate the transitions, and then try hard to break them. The output is not
"looks correct." The output is either a concrete counterexample or a concrete reason no
counterexample exists.

Use this on concurrent code, distributed interactions, protocols, state machines, workflows,
caches, schedulers, retries, migrations, and anything where "it worked when I ran it" is not
evidence. It is language-agnostic.

## Premise

Most serious defects are not wrong lines. They are states nobody thought were reachable.
The code is correct on the path the author imagined, and the system reaches a state the
author never enumerated: a message arrives twice, a process dies between two writes, two
requests interleave, an old version of the code is still running, a retry succeeds after the
caller gave up. Reviewing line by line will not find these. Reviewing the state space will.

An invariant that is not written down is an invariant that nobody is preserving. A property
that cannot be checked is a wish.

## How to use

Work through the method below in order. Do not skip to conclusions, and do not accept your
own reassurance that something is fine.

Rules:

- Every claim of safety must be justified by an argument, not by the absence of an imagined
  failure. "I do not see a problem" is not a finding of correctness.
- Every claim of a defect must come with a concrete trace: an ordered, step-by-step
  interleaving of specific actions that reaches a bad state. If you cannot write the trace,
  say so and label the finding as a suspicion rather than a defect.
- Prefer the smallest counterexample. Most real defects appear with two participants, two
  requests, or three messages. If a property survives the small cases for a real reason,
  say what that reason is.
- Assume the environment is adversarial, not cooperative. It will pick the worst schedule
  allowed by the code.

## Method

### Step 1. Enumerate the state

List every piece of mutable state the reviewed code depends on or modifies. Be exhaustive
and specific: name the variable, field, row, key, or file.

Include the state people forget:

- In-memory state: fields, caches, memoized values, connection pools, buffers, accumulators.
- Persistent state: rows, documents, files, offsets, checkpoints, logs, tombstones.
- Distributed and external state: state owned by another service, another process, the
  message broker, the queue depth, the lease, the lock, the client's local copy.
- Implicit state: whether a request is in flight, whether a callback has fired, whether a
  timer is armed, whether a goroutine or thread is still alive, position in a retry
  sequence, the contents of a queue.
- Environmental state: the clock, the random seed, the deployed code version, the schema
  version, feature flags.

Then state the type invariant: for each variable, what values are legal at all? What
combinations of variables are legal together? A large fraction of defects are simply states
that should have been unrepresentable.

### Step 2. State the invariants (safety properties)

Write down what must always be true, in every reachable state, at every instant an observer
could look. Say each one as a sentence about state, not about code.

Common families worth checking for explicitly:

- **Conservation**: nothing is created or destroyed by accident. Totals balance. Every debit
  has a credit. Items removed from one collection appear in exactly one other.
- **Uniqueness and exclusion**: at most one leader, at most one writer, at most one active
  job per key, no duplicate identifiers.
- **Referential integrity**: every reference points at something that exists and is not
  half-constructed or already released.
- **Ordering and causality**: effects do not precede their causes; a message about an entity
  is not processed before the message that created it; sequence numbers do not go backward.
- **Monotonicity**: counters, versions, watermarks, and offsets only move one direction.
- **Agreement**: two components that must have the same view do; a cache and its source do
  not disagree in a way anyone can observe.
- **Boundedness**: queues, buffers, retry counts, memory, and open handles have a ceiling and
  the ceiling is enforced.
- **Authorization and confinement**: no path reaches data or an operation that the current
  actor is not permitted to reach.

For each invariant also record: where in the code is it established, where is it temporarily
broken, and where is it restored?

### Step 3. State the liveness properties

Safety says nothing bad happens. It is trivially satisfied by a system that does nothing.
Also ask what good thing must eventually happen.

- Does every started operation eventually finish, succeed, or fail visibly? Or can it hang
  forever in an intermediate state?
- Can the system deadlock? Two actors each holding what the other needs. Is there a
  consistent lock ordering, and is it written down?
- Can it livelock? Everyone busy, nobody progressing. Retries colliding forever.
- Can an actor starve? A queue that is always preempted, a lock that is never granted, a
  low-priority job that never runs.
- Do queues drain, and is drain rate greater than arrival rate under the worst case you
  actually accept?
- Does every retry loop terminate: bounded attempts, a deadline, or a proof that it succeeds?
- Do all resources get released on every path, including the error paths and the cancelled
  paths?
- Is there always at least one enabled action, or can the system reach a state where nothing
  is possible and nothing is wrong enough to alarm?

### Step 4. Enumerate the transitions

List every action that changes the state, with its enabling condition (when can it happen?)
and its effect (what does it change?).

Then add the transitions nobody wrote as code, because the environment supplies them:

- A process crashes at this exact point. Then it restarts.
- The message is delivered twice, or out of order, or a week late.
- The message is never delivered, and no error is reported.
- The caller times out and retries, while the original request is still running.
- The caller gave up, but the operation succeeds anyway.
- Two instances of the same handler run at the same time, on the same key.
- The clock jumps forward, or backward.
- The network partitions, then heals, and both sides believe they were right.
- An old and a new version of the code run at the same time, during a deploy or rollback.
- The read happens between two writes that were supposed to be one change.

### Step 5. Cross-check every invariant against every transition

This is the core of the review, and the part that must not be skipped.

For each invariant from step 2 and each transition from step 4, ask: can this action, taken
in some reachable state, at some moment, leave the invariant false in a way an observer can
see or a subsequent step can rely on?

Pay particular attention to:

- **The atomic unit.** What is genuinely atomic here: a statement, a lock region, a
  transaction, a single write? Between any two non-atomic steps, every other transition in
  the system may occur. Anywhere an invariant is temporarily broken across a non-atomic
  boundary is a candidate defect.
- **Check-then-act.** Any sequence that reads a condition and then acts on it, where the
  condition can change in between: existence checks before create, capacity checks before
  reserve, permission checks before use, "is it still valid" before commit.
- **Read-modify-write.** Two actors read the same value, both compute, both write; one update
  is lost.
- **Multi-resource updates.** Two writes that must both happen: a database row and a queue
  message, two tables, a file and its index, local state and remote state. What is true
  between them, and what happens if the second never occurs?
- **Compensation and rollback.** If the undo path itself fails, what state remains?
- **Partial failure.** The operation half-applied. Is the half-state legal, detectable, and
  repairable?

For each candidate, write the trace explicitly:

```
Initial state: <specific values>
Step 1: actor A performs <action>, state becomes <values>
Step 2: actor B performs <action>, state becomes <values>
Step 3: ...
Violated: <the invariant> is now false, and <who observes it, or what depends on it>
```

If you attempt this and the invariant holds, state the reason it holds, because that reason
is exactly the thing a future change will break. It belongs in a comment or a test.

### Step 6. Check the abstraction gap

Compare what the code claims to be with what it is.

- Does the documentation, comment, interface name, or type describe the same state machine
  that the implementation actually realizes? Where they disagree, one of them is a defect.
- Do optimizations preserve the properties? Caches, batching, fast paths, early returns,
  lazy evaluation, and denormalized copies each add state and each can diverge from the
  thing they optimize.
- Is there a clear mapping from the concrete implementation state to the conceptual state a
  user reasons about? If you cannot describe that mapping in a sentence, the design is
  probably leaking states the user did not sign up for.
- Are there states representable in the code that are meaningless in the domain? Prefer
  designs where illegal states cannot be constructed at all.

### Step 7. Ask how each property is actually enforced

A property is only real if something makes it so. For each invariant, identify the mechanism,
and judge whether it is strong enough:

- Structural: the type system, the API shape, or the data model makes the violation
  unrepresentable. Strongest.
- Enforced: a database constraint, a unique index, a transaction, a lock, a lease, a
  conditional write, a compare-and-swap. Strong, if it covers every writer.
- Checked: a runtime assertion or validation that detects the violation and fails loudly.
  Useful, but only after the fact.
- Tested: property-based tests, deterministic interleaving or simulation tests with a
  controlled scheduler and clock, fault injection, exhaustive exploration at small scope.
  Necessary, and often absent.
- Documented: a comment saying callers must not do the bad thing. Weakest, and worth flagging
  whenever it is the only mechanism.
- Assumed: nothing at all. Always a finding.

Also ask whether a violation would ever be noticed: is there an alarm, a log, a metric, a
reconciliation job, or would the system silently serve wrong answers for months?

## Severity

- **Critical**: an invariant can be violated in a way that persists, corrupts data, loses
  money or records, or breaks an authorization boundary, and nothing detects it. Deadlock or
  permanent stall reachable in normal operation.
- **Major**: an invariant can be violated under a plausible schedule, crash, retry, or
  partition, and is detectable only after damage. Unbounded resource growth. A property whose
  only enforcement is a comment. A liveness property with no bound and no deadline.
- **Minor**: a property that holds only by accident of the current implementation, with the
  reason unwritten. States representable but meaningless. Missing runtime check for an
  invariant that is otherwise enforced.
- **Note**: an invariant that is real and preserved but never written down anywhere; a
  transition enumerated in review that deserves a test.

Rank by reachability and by detectability. A rare violation that is silent and permanent
outranks a common violation that fails loudly and immediately.

## Output format

Begin with the model, in compact form, because the rest of the review depends on it:

```
State variables:
  <name>: <domain, meaning, who writes it>
  ...
Invariants:
  I1. <sentence about state>
  ...
Liveness:
  L1. <sentence about what must eventually happen>
  ...
Transitions:
  T1. <action> enabled when <condition>, effect <change>
  ...
```

Then each finding:

```
[SEVERITY] <property violated>, <file>:<line or symbol>
Property: <the invariant or liveness property, restated precisely>
Trace:
  Initial: <state>
  1. <actor, action, resulting state>
  2. ...
  Violated: <what is now false>
Impact:  <what is observably wrong, and whether anything detects it>
Fix:     <the mechanism that would prevent it: constraint, atomic operation, ordering,
          idempotency key, bounded retry, unrepresentable state, and the test that would
          catch a regression>
```

Close with:

```
Properties verified: <the invariants you checked against every transition and found to hold,
                      with the reason each holds>
Unverified:          <properties you could not settle, and what evidence would settle them>
Highest-leverage next steps:
1. ...
```

If an invariant genuinely holds, say why. An unexplained "no issues found" is not an
acceptable result of this review.

## Maxims

- Name the state before judging the code. You cannot reason about a state space you have not
  enumerated.
- An invariant nobody wrote down is an invariant nobody is preserving.
- Safety alone is satisfied by a system that does nothing. Always ask what must eventually
  happen.
- Between any two steps that are not atomic, everything else in the system may happen.
- The environment is an adversary, and it picks the worst schedule the code permits.
- Crash, duplicate, reorder, and delay are transitions in your system whether you wrote them
  or not.
- Prefer making bad states unrepresentable over detecting them, and detecting them over
  documenting that they must not occur.
- A property that cannot be checked is a wish.
- Look for the smallest counterexample. Two actors and three steps is usually enough.
- When a property holds, the reason it holds is the thing the next change will break. Write
  it down.
