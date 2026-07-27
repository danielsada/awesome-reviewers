---
description: "A code review of how the system behaves when things go wrong around it: whether a failure stays small, whether recovery is automatic, and whether the response to trouble makes trouble worse."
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

# Operational Resilience Review

A code review of how the system behaves when things go wrong around it: whether a failure
stays small, whether recovery is automatic, and whether the response to trouble makes trouble
worse.

Grounded in: Michael Nygard's Release It! and its stability patterns and antipatterns, the
Google SRE practice on cascading failures, overload handling, and service objectives, the
Amazon Builders' Library on timeouts, retries with backoff and jitter, workload isolation, and
the hazards of fallback, the AWS Well-Architected reliability guidance, and the principles of
chaos engineering. The rest of this document is plain language and applies to any language,
runtime, and architecture.

## Premise

Most systems are designed for the case where their dependencies work. That case takes care of
itself. The interesting behavior is what happens the first time something downstream gets slow
and does not have the courtesy to fail outright.

Three facts shape everything below.

**Every integration point will eventually fail**, and the worst way it fails is not by
returning an error, which is easy to handle. It is by becoming slow, which converts a remote
problem into a local resource shortage as callers pile up waiting.

**Failures propagate along the paths that couple components together.** A single slow
dependency exhausts a thread pool, which makes the caller slow, which exhausts the caller's
caller. The originating fault is often trivial. The outage is the propagation.

**The response to failure is frequently the cause of the outage.** Retries multiply load onto
an already struggling dependency. Clients that recover simultaneously arrive as a
synchronized wave. Fallbacks run code that has never been exercised. A system with no
protection degrades; a system whose reactions are unbounded collapses.

The question this review answers is not whether the system can fail. It is how far a failure
travels, how long it lasts, and whether anyone has to be woken up.

## How to use

- For every external interaction, assume the worst realistic behavior: not an error, but a
  response that takes thirty seconds, or never arrives at all.
- Trace propagation. For each failure, follow it outward: what resource does it consume here,
  who waits on that resource, and what happens to them.
- Examine the recovery path as adversarially as the failure path. Ask what happens if every
  client does this at the same moment.
- Distinguish faults from failures. A fault is a local defect, a failure is a user-visible
  outage, and resilience is entirely about preventing the first from becoming the second.
- Weigh by blast radius: how many users, how much data, how long, and whether it self-heals.

## Review dimensions

### 1. Integration points

Every boundary the code calls across is a place the system can be hurt: services, databases,
caches, queues, object stores, third parties, DNS, the filesystem, and anything behind a
library that turns out to make a network call.

Look for:

- An enumeration of what this code depends on, including the dependencies hidden inside
  libraries and inside other dependencies.
- Each dependency classified as critical or optional, with the optional ones actually
  survivable rather than nominally so. A dependency the system cannot run without is part of
  the system's availability, and availability multiplies down the chain.
- Explicit handling for each of the ways a call can go wrong: refused, reset mid-response,
  slow, hung, returning a malformed body, returning success with wrong content, returning far
  more data than expected.
- Validation of what comes back. A trusted dependency having a bad day sends bad data.
- Connection and resource acquisition treated as failure points too, not just the request.

Red flags:

- Error handling that assumes failures are prompt and clean.
- A dependency added for a peripheral feature that can now take down the main path.
- Response parsing that assumes the response is well formed.
- Unbounded results: a query, listing, or fetch that returns everything, sized by data the
  code does not control.
- No idea how many network calls one user request makes.

### 2. Timeouts

Every wait must be bounded. An unbounded wait is not a slow operation, it is a leaked
resource, and it is the single most common mechanism by which one component's problem becomes
everyone's problem.

Look for:

- A timeout on every remote call, every lock acquisition, every queue read, every connection
  attempt, and every wait for another task.
- Timeouts set deliberately from what the operation should take, rather than inherited from a
  library default that is often minutes or infinite.
- Timeout budgets that make sense in composition. If a caller waits five seconds and its
  dependency waits thirty, the caller's timeout is the only one that matters and the
  downstream work continues unobserved. Deadlines should propagate inward and shrink.
- Cancellation that actually stops the work, releases the resources, and does not leave an
  orphaned operation still holding a connection.
- A defined behavior on timeout: fail, degrade, or use a cached value, decided rather than
  defaulted.

Red flags:

- Any blocking call with no timeout argument and no default anyone has checked.
- Timeouts longer than the patience of the caller above, so work continues that nobody is
  waiting for.
- A retry whose total elapsed time exceeds the caller's deadline, so every attempt after the
  first is wasted effort against a dependency in trouble.
- Timeouts chosen as round numbers with no relationship to observed latency.

### 3. Retries

Retries are the most dangerous tool in this review. They convert a partial failure into a
multiplied load on the component least able to bear it, and they do so automatically, at
machine speed, from every client at once.

Look for:

- A bounded number of attempts, and a total time bound, not just an attempt count.
- Exponential backoff between attempts, with randomization added. Without randomization,
  clients that failed together retry together, and the dependency is hit by a synchronized
  wave every time it tries to come back.
- Retries only for errors that could plausibly succeed on repeat. Retrying a rejection that
  is deterministic is pure amplification.
- Idempotency, or an idempotency key, for anything retried that has an effect. Otherwise a
  timeout on a request that actually succeeded will duplicate it.
- Retry at one layer only. When each of four layers retries three times, one user action
  becomes eighty-one requests, and load grows fastest exactly when capacity is lowest.
- Awareness that the human is also a retry loop. Users refresh, and clients reconnect.

Red flags:

- Retry loops with no backoff, no jitter, or no ceiling.
- Retrying every error class indiscriminately.
- Retries layered at multiple levels of the stack, usually because nobody looked.
- A retry on a non-idempotent write.
- Retry logic that continues after the caller has already given up.

### 4. Circuit breaking and failing fast

When a dependency is unhealthy, continuing to send it traffic wastes the caller's resources
and delays the dependency's recovery. It is better to fail immediately than to fail slowly.

Look for:

- Some mechanism that stops calling a dependency that is persistently failing, and probes
  cautiously before resuming.
- Careful recovery: when the breaker reopens, traffic should return gradually. Sending the
  full load back at the first success knocks the dependency straight down again.
- Fast rejection when the system already knows the request cannot succeed: a missing
  prerequisite, a full queue, an exhausted budget. Detect it at the front rather than after
  the expensive work.
- Deadline checks before starting expensive work whose result nobody will wait for.

Red flags:

- Calls to a dependency continuing at full rate throughout an outage.
- All-or-nothing recovery with no gradual ramp.
- Work that proceeds through several stages before discovering it was doomed at the first.
- A breaker whose state is per-instance in a way that means the dependency still receives the
  aggregate of everyone's probing.

### 5. Isolation and blast radius

Resilience is largely about making sure the damage stops somewhere. Partition resources so
that consuming all of one pool does not consume all of them.

Look for:

- Separate resource pools for work of different criticality or different destinations, so one
  slow dependency cannot consume every worker, connection, or thread the process has.
- The critical path protected from the non-critical. A reporting query, a webhook, an
  analytics write, or an optional enrichment must not be able to exhaust what the primary
  function needs.
- Failure domains that are actually independent, not sharing a single database, cache,
  coordination service, or configuration source that reintroduces the coupling.
- Limits per tenant, per user, and per key, so one heavy participant cannot degrade everyone.
  Partitioning workloads so that any single bad actor affects only a subset is far better than
  a shared pool where one affects all.
- The unit of failure being small: an instance, a shard, a partition, rather than the whole
  service.

Red flags:

- One shared pool of connections, threads, or workers serving every purpose.
- Optional functionality executing inline on the critical path.
- Redundancy that shares a dependency, so all replicas fail together for the same reason.
- Multi-tenant systems with no per-tenant limits.
- Deploying everywhere at once, so a bad change has a global blast radius.

### 6. Overload, back-pressure, and bounded queues

Under sufficient load, every system fails. The choice is whether it degrades predictably or
collapses. Systems collapse when they accept work faster than they can complete it.

Look for:

- Every queue, buffer, and backlog bounded. An unbounded queue does not prevent overload, it
  converts it into unbounded latency and eventual memory exhaustion, while quietly making
  every queued item useless because the requester has already left.
- Back-pressure: refusing or slowing intake when downstream cannot keep up, rather than
  absorbing it indefinitely.
- Deliberate load shedding, with a stated policy about what gets dropped first. Serving most
  requests well beats serving all of them too slowly to matter.
- Admission control at the entrance, where rejection is cheap, rather than after resources are
  committed.
- Discarding queued work whose deadline has already passed instead of processing it.
- Rate limits and concurrency limits on anything a client can drive.

Red flags:

- Unbounded queues or channels.
- Latency that grows without limit under load, instead of a rising rejection rate.
- Rejection that costs nearly as much as serving the request.
- Autoscaling as the only overload response, given that it is slower than the collapse.
- Work accepted with no check on whether it can be completed within its useful lifetime.

### 7. Self-inflicted load and synchronization

A large share of outages are caused by the system doing something to itself, usually because
many independent actors happened to act at the same instant.

Look for:

- Randomization on anything periodic: scheduled jobs, polls, refreshes, health checks, cache
  expiries, token renewals, reconnections. Identical intervals across many clients converge
  into a spike.
- Protection against many callers simultaneously recomputing the same missing value, so a
  single expired entry does not produce a stampede of identical work on the origin.
- Cache expiry that does not occur for everything at once, and cache misses that do not exceed
  the origin's capacity. Systems that depend on a cache to survive normal load will not
  survive losing the cache.
- Awareness of restart behavior: everything reconnecting, everything re-warming, and everything
  replaying at once after a deploy or a network blip.
- Notifications, marketing events, and scheduled announcements that direct a synchronized
  crowd at the system.

Red flags:

- A cron expression on a fixed minute running on every instance.
- A cache with a fixed lifetime populated at startup, so it all expires together.
- Recovery behavior that is identical and immediate across all clients.
- Load that is fine in aggregate but arrives in one second of each minute.

### 8. Degradation and fallbacks

Partial service usually beats none, but the fallback path deserves more suspicion than it
normally receives, because it is the least tested code in the system and it runs only during
incidents.

Look for:

- Reduced functionality defined for each dependency being unavailable: what still works, what
  is disabled, what serves stale data, and what the user is told.
- Stale data preferred over no data where correctness allows, with the staleness bounded and
  visible.
- Fallback paths exercised routinely rather than reserved for emergencies. A path that only
  runs during an outage will fail during the outage, when it is needed and when nobody can
  debug it.
- Fallbacks that do not themselves depend on something likely to be broken at the same time,
  and that do not create a load spike on an alternative that lacks the capacity.
- Honesty about correctness: a fallback that returns a plausible but wrong answer can be worse
  than an error, especially for anything involving money, permissions, or safety.
- Degradation that is visible in monitoring, so nobody mistakes a degraded system for a
  healthy one.

Red flags:

- A fallback with no test and no routine exercise.
- Falling back to a component that has no capacity for the redirected load.
- Silently substituting a default when the real value is unavailable, where the caller cannot
  tell.
- Permission or authorization checks that fail open.
- Complex, multi-level fallback chains whose combined behavior nobody has reasoned about.

### 9. Steady state and unattended operation

Anything that requires regular human attention will eventually not get it, at the worst
possible time. Anything that grows without limit will reach its limit unattended, usually at
three in the morning.

Look for:

- Every accumulating thing having a cleanup mechanism: logs, temporary files, caches, sessions,
  completed jobs, dead-letter queues, audit rows, soft-deleted records, metrics cardinality.
- Cleanup that is incremental rather than a periodic bulk operation large enough to be its own
  outage.
- Resources released reliably on every path, especially the failure and cancellation paths:
  connections, file handles, locks, leases, memory, subscriptions.
- Bounded growth in memory, on disk, and in any table that only ever gets inserts.
- No routine manual intervention required to keep running: no periodic restart, no manual
  cache clear, no weekly cleanup someone remembers.
- Behavior at the limit being defined before the limit is reached.

Red flags:

- A table or directory that only grows.
- Scheduled restarts compensating for a leak nobody has fixed.
- Cleanup jobs whose runtime grows with total data rather than with new data.
- Leases and locks with no expiry, so a crashed holder blocks progress permanently.
- Retention that exists in a document rather than in code.

### 10. Change, deployment, and recovery

Most incidents begin with a change. Resilience includes the ability to undo one quickly.

Look for:

- A rollback path that works, is practiced, and is not blocked by something irreversible that
  shipped alongside.
- Schema and data changes that are backward compatible, so old and new code can run
  simultaneously during deploy and rollback, which they will.
- Migrations and backfills that are incremental, resumable, and safe to run twice, with an
  understanding of what a half-finished one leaves behind.
- Gradual exposure: staged rollout with an observation period, so a bad change is caught with
  a small blast radius rather than a total one.
- Graceful shutdown: stop accepting new work, finish or hand back what is in flight, release
  leases, then exit. And correct behavior when shutdown is not graceful, because sometimes the
  process is simply killed.
- Startup that is safe: no requests accepted before readiness, dependencies not assumed
  available at boot, and no thundering start when many instances launch together.
- Health signals that distinguish "not ready yet" from "permanently broken", and that reflect
  real capacity rather than merely that the process is alive.
- Feature flags with a defined behavior when the flag system itself is unavailable, and a
  practice of removing them.

Red flags:

- A deploy that cannot be reversed once data has been written in the new shape.
- Migrations that lock, or that run as one transaction over a large table.
- A health check that returns success while the instance cannot serve traffic, or that fails
  the instance because a non-critical dependency is down.
- In-flight work dropped on shutdown with no way to recover it.
- Flags accumulating with no owner, multiplying the number of untested configurations.

### 11. Evidence that any of this works

Every mechanism above is a claim about behavior under conditions that do not normally occur.
An untested claim is a belief.

Look for:

- Failure conditions actually induced: dependencies made slow, made to fail, made to return
  garbage, and processes killed abruptly, with the system's response observed rather than
  assumed.
- Testing under load, since most of these behaviors only appear near capacity, and behavior at
  a scale of one tells you very little about behavior at a scale of a thousand.
- Verification that recovery is automatic and complete: after the fault is removed, does the
  system return to normal without help, and how long does it take?
- Known limits: measured capacity, measured recovery time, and a stated objective for
  availability that makes it possible to decide how much of this is warranted.
- Exercises in an environment resembling production, with a hypothesis stated in advance and
  a blast radius controlled.
- A practice of feeding incidents back into these mechanisms.

Red flags:

- Circuit breakers, fallbacks, and shed-load paths that have never been triggered outside
  production incidents.
- Capacity described in adjectives rather than numbers.
- Recovery procedures documented but never rehearsed.
- The same failure mode recurring, with the remedy being a runbook entry rather than a change.

## Severity

Rank by blast radius, duration, and whether recovery needs a human.

- **Critical**: a single dependency's slowness can take down the whole system; unbounded
  retries or unbounded queues can amplify a small fault into total collapse; the system cannot
  recover without manual intervention; a change cannot be rolled back; a fallback fails open on
  authorization or returns silently wrong data.
- **Major**: no timeout on a remote call; retries without backoff, jitter, or idempotency; no
  isolation between critical and non-critical work; no load shedding, so the system degrades
  into unbounded latency; unbounded growth that will eventually stop the system; fallback paths
  never exercised.
- **Minor**: timeouts present but poorly chosen or not composed; periodic work unrandomized;
  breaker recovery not gradual; cleanup that is bulk rather than incremental; health checks
  that do not distinguish readiness from liveness.
- **Note**: missing documentation of degradation behavior; limits known informally; flags with
  no removal plan.

Two rules. Weight amplification heavily, because mechanisms that increase load during failure
turn incidents into outages. And weight self-healing heavily, because a failure that recovers
on its own is categorically different from one that requires a person.

## Output format

Open by fixing the frame:

```
Component:      <what is under review>
Dependencies:   <everything it calls, and which are critical>
Blast radius:   <who is affected when this fails, and how badly>
Target:         <the availability or latency objective this is held to, if one exists>
```

Then each finding:

```
[SEVERITY] <dimension>, <file>:<line or symbol>
Fault:        The triggering condition, stated as something that will actually happen.
Propagation:  How it spreads: the resource exhausted, who waits on it, and how far it reaches.
Outcome:      What users experience, for how long, and whether it recovers by itself.
Fix:          The specific mechanism: the timeout value, the bound, the isolation, the
              back-pressure, the idempotency key, and how it will be exercised.
```

Close with:

```
Survives:      <failures this component already handles well>
Does not survive: <failures that become user-visible outages>
Amplifiers:    <anything that makes a failure worse rather than contained>
Needs a human: <failures that cannot self-heal>
Highest-leverage next steps:
1. ...
```

## Maxims

- Every integration point will eventually fail. Slow is the failure mode that hurts, because
  it consumes the caller instead of informing it.
- An unbounded wait is a leaked resource. Every wait needs a timeout, and the timeouts must
  compose.
- Retries are load amplification aimed precisely at whatever is already struggling.
- Without jitter, everything that failed together comes back together.
- Retry at one layer. Multiplied retries turn one request into a hundred.
- If it can be retried, it must be idempotent.
- Fail fast. Failing slowly consumes the caller and delays the recovery of the callee.
- Bring traffic back gradually. Instant full recovery is how the second outage starts.
- An unbounded queue converts overload into unbounded latency and then into a crash.
- Serving most requests well beats serving all of them too slowly to be useful.
- Partition everything so that the damage has somewhere to stop.
- The fallback path only runs during incidents, so it is the least tested code you own.
- A plausible wrong answer can be worse than an error.
- Anything that grows without limit reaches its limit unattended.
- Anything needing routine human attention will not get it during the incident.
- Most incidents start with a change, so the ability to undo one is a resilience feature.
- Resilience you have never exercised is a belief, not a property.
