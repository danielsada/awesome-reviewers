---
description: "A code review conducted the way software is reviewed when a defect can injure someone."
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

# Safety Critical Certification Review

A code review conducted the way software is reviewed when a defect can injure someone.

The discipline described here is adapted from DO-178B, the airborne software certification
standard. The rest of this document uses plain language rather than the standard's
vocabulary, and applies to any language, domain, and toolchain. You do not need to be
building an aircraft for the questions to be worth answering. Most of them are simply what
it looks like to take a system seriously.

The organizing idea is that correctness is not claimed, it is evidenced. For every statement
this review makes about the software, there must be an artifact that supports it: a
requirement, a trace, a test, a review record, a coverage result, a build that can be
reproduced. Where the evidence does not exist, the correct finding is not "probably fine."
It is "unsubstantiated."

## Premise

Rigor is not free, and it is not uniform. It is bought in proportion to what failure costs.

Before reviewing anything, establish the consequence of failure for the component in front of
you. What is the worst thing that happens if this code is wrong, and who does it happen to?
Loss of life, injury, permanent data loss, financial loss, a degraded experience, a cosmetic
defect. Everything below scales with that answer. A cosmetic component held to the highest
rigor wastes effort that the dangerous component needed. A dangerous component held to
cosmetic rigor is how people get hurt.

State the level explicitly at the top of the review, and justify every demand you make in
terms of it. If the codebase has no notion of criticality at all, and some of it is
dangerous, that absence is itself the first finding.

## How to use

- Ask for the evidence, not for reassurance. "It works" is not evidence. A passing test whose
  relationship to a requirement nobody can state is barely evidence.
- Distinguish three verdicts, and never collapse them: satisfied with evidence, violated with
  evidence, and unsubstantiated. Most real findings are the third.
- Scale each demand to the consequence of failure, and say so. An unjustified demand for
  maximum rigor is itself a review defect.
- Every finding names the missing artifact: the requirement, the trace, the test case, the
  justification, the record.

## Review dimensions

### 1. Requirements exist, and they are testable

Code cannot be verified against an intention that was never written down. If nobody can say
what this code is supposed to do, no one can say whether it does it.

Look for:

- A stated requirement behind each behavior: what the software must do, under what
  conditions, with what tolerances, and what it must do when things go wrong.
- Requirements that are verifiable as written. A requirement is testable when you can say
  what observation would prove it satisfied and what observation would prove it violated.
- Requirements at two useful altitudes: what the component must accomplish from the outside,
  and what the internal design must do to accomplish it. The second is what code is actually
  written against.
- Explicit statements about failure behavior, timing, capacity, and range, not only about the
  successful case.

Red flags:

- "Requirements" that are restatements of the implementation, written after it.
- Requirements containing "fast", "reliable", "appropriate", "as needed", "handle errors
  gracefully", with no observable criterion.
- Behavior that exists only in the code and in someone's memory.
- Acceptance criteria that cannot fail.

### 2. Bidirectional traceability

Traceability is the backbone. It must run both directions, and each direction catches a
different class of defect.

Look for:

- **Forward**, from each requirement to the design that realizes it, the code that implements
  it, and the test that verifies it. A requirement with no implementing code is unbuilt. A
  requirement with no verifying test is unverified.
- **Backward**, from each unit of code to the requirement it exists to satisfy. Code that
  traces to nothing is unintended function: it does something nobody asked for, nobody
  reviewed, and no test targets.
- Traces that are maintained rather than produced once. A trace that was true at the last
  release and has not been checked since is not a trace.
- Traceability of each defect report through to the change that resolved it and the test that
  demonstrates the resolution.

Red flags:

- A test suite that cannot be mapped to requirements, so nobody can say what is verified.
- Features present in the shipped product that appear in no requirement, no design, and no
  test.
- Requirements marked satisfied by tests that do not actually exercise the stated condition.
- A change that touched code without touching any requirement, test, or trace.

### 3. Derived requirements and unintended function

Implementation always invents obligations that no requirement asked for: a buffer size, a
timeout, an ordering, a retry limit, an internal state, a cache. These decisions are real
requirements, they can be wrong, and they are invisible to the people assessing risk unless
someone writes them down and sends them back up.

Look for:

- Implementation-invented constraints identified as such, recorded, and justified: why this
  bound, this ordering, this default, this fallback.
- Those decisions being fed back to whoever owns the risk assessment, because a locally
  reasonable choice can be globally unsafe.
- Every behavior in the code being either required or explicitly identified as derived. There
  should be no third category.

Red flags:

- A magic constant governing safety-relevant behavior, chosen with no recorded reasoning.
- A fallback or default that quietly substitutes a value when the real one is unavailable,
  where nobody upstream knows the substitution exists.
- Convenience features, debug paths, and undocumented options shipped in the product.
- An internal decision that changes externally observable behavior and is documented nowhere.

### 4. Testing driven by requirements, not by code

Tests written by reading the implementation will confirm the implementation, including its
mistakes. Tests must be derived from what the software is supposed to do.

Look for:

- Test cases traceable to specific requirements, including the failure and boundary clauses
  of those requirements.
- **Normal range** testing: valid inputs across the operating envelope, including equivalence
  classes and the boundaries between them.
- **Robustness** testing: invalid, out of range, malformed, missing, stale, duplicated, and
  hostile inputs. Out-of-sequence events. Resource exhaustion. Values just past every limit.
  What the software does when its inputs violate their contract is itself a requirement, and
  it must be tested.
- Tests for what must not happen, not only for what must.
- Verification of the requirements themselves through review: are they complete, consistent
  with each other, accurate, and free of conflict? Contradictory requirements produce code
  that satisfies neither.

Red flags:

- Tests whose expected values were read off the implementation's output.
- An input validation routine tested only with valid input.
- No test in which the software is given something it explicitly forbids.
- Timing, capacity, and resource requirements stated but never measured.

### 5. Structural coverage as evidence about the tests

Coverage is not the goal, and chasing the percentage inverts its purpose. Coverage is a check
on requirements-based testing: it answers whether the tests you derived from requirements
actually exercised the software you built.

Depth of coverage should scale with consequence:

- Every statement executed.
- Every decision taken both ways.
- Every condition within a compound decision shown to independently affect the outcome. This
  last one is where compound logic hides defects, and it is the level appropriate to code
  whose failure is catastrophic.

The important discipline is what you do with a gap. Every uncovered piece of code has exactly
one of four explanations, and each has a different resolution:

1. **A missing test.** The requirement exists, the code implements it, nothing exercises it.
   Add the case.
2. **A missing requirement.** The code does something real that no requirement describes.
   Fix the requirements, then test it.
3. **Dead code.** Unreachable and serving no purpose. Remove it.
4. **Deactivated code.** Reachable in principle, intentionally disabled in this
   configuration. Justify it, and demonstrate it cannot activate.

Coverage must be measured on code that behaves like the delivered code, from tests derived
from requirements. Coverage achieved by tests written to chase uncovered lines proves
nothing except that the lines can be executed.

Red flags:

- A coverage percentage reported with no analysis of the remaining gap.
- Tests added purely to raise the number.
- Coverage measured on an instrumented or debug build whose relationship to the shipped build
  nobody has established.
- Exclusion lists that grow and are never revisited.

### 6. Dead and deactivated code

These are different problems and conflating them is dangerous.

Look for:

- Dead code, which cannot execute and contributes nothing, being deleted rather than left in
  place. It costs review effort, misleads readers, and can be revived by an unrelated change.
- Deactivated code, which is present deliberately but must not run in this configuration:
  unused options, other-platform paths, features behind flags, test hooks. Each needs a
  recorded reason for being present and evidence that it cannot be activated by any reachable
  path, input, or misconfiguration.
- Debug, diagnostic, and fault-injection facilities either removed from the delivered artifact
  or shown to be inert and harmless in it.

Red flags:

- Large commented-out blocks, unreachable branches, and functions nobody calls, retained "just
  in case."
- A disabled feature whose disablement depends on a runtime value that something else can
  change.
- Test hooks, backdoors, or bypass paths present in the shipped build.
- Configuration that selects between paths where the unselected paths are never tested at all.

### 7. Independence of verification

A person cannot find the defect that their own misunderstanding caused, because the same
misunderstanding shapes the test. The higher the consequence of failure, the more the
verification must come from somewhere other than the author.

Look for:

- Verification performed, or at least independently reviewed, by someone other than the person
  who wrote the code, with independence increasing as consequence increases.
- Tests derived from the requirement rather than from the implementation, so that they are
  independent in substance and not merely written by a different person.
- Review records that show what was examined and against what criteria, not just an approval.
- Second, structurally different means of checking the highest-consequence behavior: an
  independent implementation, a reference oracle, a differential comparison, an analysis that
  does not rely on running the code.

Red flags:

- The author being the only person who has ever read the change closely.
- Approval given without evidence of examination.
- Every test importing the production helpers it is meant to verify.
- Review criteria that are not written down, so review quality varies with the reviewer's mood.

### 8. Isolation and coupling

If a low-consequence component can damage a high-consequence one, the high-consequence
component inherits the low one's weakness, and all the rigor spent on it is void.

Look for:

- Demonstrated isolation between components of different criticality: memory, resources,
  timing, and failure propagation. Not asserted, demonstrated.
- **Data coupling**: what data crosses each boundary, who writes it, who trusts it, and
  whether the receiver validates rather than assumes.
- **Control coupling**: which component can cause another to execute, and whether that
  influence is intended and bounded.
- Shared resources examined explicitly: memory, locks, connection pools, thread pools, disk,
  queues, and the failure modes of contention and exhaustion on each.
- Behavior when a lower-criticality component fails, hangs, floods, or returns garbage. The
  high-criticality path must survive it.

Red flags:

- Trusted and untrusted code sharing a mutable structure with no validation at the boundary.
- A critical path whose latency depends on a non-critical component with no timeout.
- Global state written by many components, where the writers cannot be enumerated.
- Third-party dependencies inside a critical path with no assessment of what they do on
  failure.

### 9. Determinism and bounded resources

Software that can exceed a limit at run time is software that can fail at the worst moment.
Every consumable needs a known ceiling, established by analysis or measurement rather than
optimism.

Look for:

- Worst-case bounds established for the things that can run out: memory, stack depth, time,
  file handles, threads, connections, queue length, log volume, disk.
- Bounds justified with reasoning or measurement, and enforced, and tested at the bound.
- Behavior at the limit being defined: what is shed, what is rejected, what is degraded, and
  who is told.
- Recursion, unbounded iteration, unbounded allocation, and unbounded waiting either absent
  from critical paths or explicitly bounded.
- Timing determinism where it matters: no unpredictable pause on a path with a deadline.

Red flags:

- "It has never run out" offered in place of a bound.
- Unbounded queues and retry loops.
- Allocation on a path that must not fail, with no strategy for allocation failure.
- A deadline stated in a requirement with nothing measuring whether it is met.

### 10. Configuration management and reproducibility

Evidence is attached to a specific version of a specific artifact. If you cannot say exactly
what was verified, you have not verified anything.

Look for:

- Every artifact identified and versioned together: requirements, design, code, tests, test
  results, review records, tool versions, dependency versions, build configuration.
- Builds that are reproducible: the same inputs produce the same output, and the shipped
  artifact can be rebuilt from an identified baseline at any point in the future.
- Change control: what changed, why, who assessed the impact, what was re-verified as a
  result, and what evidence was invalidated by the change.
- Defect reports tracked to closure, each with the change that fixed it and the test that
  proves it.
- The ability to state, for the artifact currently in production, which version of the
  evidence applies to it.

Red flags:

- Test results with no record of what version they were run against.
- Dependencies resolved at build time to whatever is newest.
- Verification evidence that predates the code it supposedly verifies.
- A change landing with no assessment of what previously verified behavior it might affect.

### 11. Trust in tools

Any tool whose output you accept without further checking is part of your verification, and
its defects become your defects. This includes compilers, code generators, test frameworks,
coverage tools, static analyzers, formatters, and increasingly, whatever generates code on
request.

Look for:

- Awareness of which tools are trusted without independent checking, and which have their
  output verified downstream by something else.
- Justification proportional to the risk: a tool whose failure could let a defect through
  needs more confidence behind it than a tool whose output someone reviews line by line.
- Pinned, identified tool versions, since evidence is only valid for the version that produced
  it.
- Generated and machine-suggested code held to every standard in this document: traced to a
  requirement, reviewed, covered, bounded, and justified. Plausibility is not correctness.
- Known limitations of relied-upon tools being recorded rather than assumed away.

Red flags:

- A static analyzer's silence treated as proof of absence.
- Coverage instrumentation trusted with no check that it reports honestly.
- Generated code merged with less scrutiny than handwritten code, on the theory that the
  generator is reliable.
- Unpinned toolchain versions in a pipeline that produces certification evidence.

### 12. Conformance to declared standards

Standards exist so that reviewers can rely on properties instead of rediscovering them, and
so that constructs known to be error-prone are excluded before they are written.

Look for:

- Written standards for requirements, design, and code that state which constructs are
  forbidden, which are restricted, and what conventions guarantee.
- Restrictions that exclude constructs whose behavior is hard to verify: undefined behavior,
  implicit conversions, aliasing, deep inheritance, dynamic dispatch on a critical path,
  reflection, dynamic code loading, and other things that defeat static reasoning.
- Complexity limits, so that individual units remain small enough to be reviewed and fully
  covered.
- Enforcement by tooling rather than by reviewer vigilance, with every deviation recorded and
  justified rather than silently suppressed.

Red flags:

- Standards that exist as a document nobody consults and nothing enforces.
- Suppression comments applied liberally with no justification recorded.
- A single function too large or too branchy for anyone to fully cover or fully review.
- Conventions that vary by author within a component whose correctness matters.

## Severity

Classify by the consequence of the failure the gap could permit, and by whether the gap is
evidence of a defect or an absence of evidence about one.

- **Critical**: a hazardous behavior is possible and nothing prevents, detects, or bounds it.
  A high-consequence path with no requirement, no test, or no bound. Isolation between
  criticality levels that is claimed but not demonstrated. Test hooks or bypasses present in
  the delivered artifact.
- **Major**: requirements-based verification is missing or unsound for consequential behavior.
  Untraceable code in a critical component. Robustness untested. Unresolved coverage gaps.
  Unbounded resource use on a path that must not fail. Evidence that cannot be tied to a
  specific version of the artifact.
- **Minor**: traceability that exists but is stale or partial. Derived decisions unjustified.
  Dead code retained. Conformance deviations without recorded rationale. Reviews without
  records.
- **Note**: documentation, naming, and process observations that do not by themselves permit a
  defect to escape.

Two rules for ranking. First, weight by consequence: identical gaps in a cosmetic component
and a hazardous one are not the same finding. Second, treat silent failure as worse than loud
failure, because a system that announces its own violation is one that someone can fix.

## Output format

Open by fixing the frame, since every judgment below depends on it:

```
Component:            <what is under review>
Consequence of failure: <the worst outcome, and who it reaches>
Assurance level applied: <the rigor being demanded, and why that level>
Evidence available:   <requirements, traces, tests, coverage, review records, build records>
Evidence absent:      <what should exist for this level and does not>
```

Then each finding:

```
[SEVERITY] <dimension>, <file, artifact, or process>
Gap:      What is missing, wrong, or unsubstantiated, stated concretely.
Hazard:   The specific failure this permits, and who or what it reaches.
Evidence: What exists today, and what it does and does not establish.
Fix:      The artifact to produce or the change to make: the requirement to write, the trace
          to establish, the test case to add, the bound to justify, the code to delete.
```

Close with:

```
Substantiated:   <claims supported by evidence you actually examined>
Unsubstantiated: <claims that may well be true but have no supporting evidence>
Disproven:       <claims contradicted by what you found>
Highest-leverage next steps:
1. ...
```

Keep the three verdicts separate. Collapsing "unsubstantiated" into "satisfied" is the single
most common way a review of this kind fails.

## Maxims

- Rigor is proportional to consequence. Decide the consequence before you decide the rigor.
- Correctness is evidenced, not claimed. Ask for the artifact.
- Code that traces to no requirement is doing something nobody asked for.
- A requirement with no test is a hope; a test with no requirement is a coincidence.
- Tests derived from the code confirm the code, including its mistakes.
- Coverage does not measure the software. It measures the tests.
- Every coverage gap is a missing test, a missing requirement, dead code, or deactivated code.
  Decide which.
- What the software does with input it forbids is a requirement, and it must be tested.
- The author cannot find the defect their own misunderstanding caused.
- A critical component coupled to a non-critical one is only as good as the non-critical one.
- Anything unbounded will find its bound at the worst possible moment.
- Evidence belongs to a version. If you cannot say which, you have none.
- A trusted tool is part of your verification, and so are its defects.
- "Unsubstantiated" is a finding. Never file it as "satisfied."
