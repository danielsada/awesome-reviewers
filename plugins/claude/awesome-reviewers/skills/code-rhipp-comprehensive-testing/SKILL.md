---
description: "A code review focused on verification: whether the code under review can be tested, whether it actually is tested, and whether the tests would notice if it broke. Use this when reviewing a change, a module, or a whole codebase where correctness and long-term maintainability matter more than delivery speed. It is language-agnostic, and the constructs named below are illustrations, not requirements. Translate each idea into whatever your language and toolchain provide."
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

# Comprehensive Testing Review

A code review focused on verification: whether the code under review can be tested, whether
it actually is tested, and whether the tests would notice if it broke.

Use this when reviewing a change, a module, or a whole codebase where correctness and
long-term maintainability matter more than delivery speed. It is language-agnostic, and the
constructs named below are illustrations, not requirements. Translate each idea into
whatever your language and toolchain provide.

## Premise

Software earns its place by not failing. Being useful, easy to deploy, cheap to run, and
light on dependencies all matter, but they are worthless if the thing crashes, corrupts
data, or surprises its callers. Code that solves more problems than it creates is code that
just works, every time, including on the paths nobody demonstrated. Review accordingly:
weigh reliability above cleverness, breadth of features, or elegance.

## How to use

- Review the code as it is, not as you imagine it. Every finding must point at a specific
  file, function, branch, or missing test.
- Do not manufacture findings to fill out a section. A dimension with nothing wrong gets no
  finding.
- Prefer one concrete missing test case over a paragraph of general advice.
- Where you claim something is untested, say what input or failure would go unnoticed.

## Review dimensions

### 1. Testability as a design objective

Testability is designed in, not bolted on. Ask whether this code could be tested at all
without rewriting it.

Look for:

- Dependencies that a test can substitute: clock, filesystem, network, randomness, memory
  and resource allocation, environment, subprocesses, and any external service.
- Seams, such as an interface, a function pointer, an injected parameter, or a virtual
  layer, placed deliberately so a harness can intercept behavior and make it fail on demand.
- Deterministic behavior: given the same inputs and the same substituted dependencies, the
  same result, every time.

Red flags:

- Behavior welded to globals, singletons, static state, or direct calls into the platform
  from deep inside business logic.
- Constructors or initializers that reach out to the world, making the unit impossible to
  instantiate in isolation.
- Time, randomness, or ordering read directly at the point of use.
- A "test" that requires a live external system, a real network, or a sleep to pass.
- Logic buried where no test can reach it: private closures over unexported state, or giant
  functions where the interesting branch is unreachable from any public entry point.

### 2. Coverage depth, not coverage percentage

Line coverage and even branch coverage are weak signals. The standard to aim for is that
every branch is taken both ways *and* every condition inside a compound decision is shown to
independently affect the outcome.

Look for:

- Compound conditions (`a && b || c`) where tests only ever exercise one combination. Each
  operand should be shown to matter on its own.
- Boundary values deliberately forced: zero, one, empty, full, maximum, off-by-one on both
  sides, first and last element, overflow and truncation points.
- Branches the author believes are unreachable. These should be explicitly marked as such,
  with a check that fires if they are ever reached, not silently assumed and left
  unexamined.
- Error branches and cleanup paths, which are where uncovered code concentrates.

Red flags:

- A coverage number quoted as evidence of quality with no discussion of which paths are
  uncovered.
- Defensive branches with no test and no marker, which may be dead code, may be reachable,
  and nobody knows which.
- Tests that all take the same route through a function with different data.

### 3. Failure paths and fault injection

Most production incidents live on paths that were never exercised. Happy-path tests do not
count as testing.

Look for:

- Systematic injection of failure rather than a single hand-written error test: fail the
  first allocation, then the second, then the third, and so on until no injection point
  remains that can fail.
- Injected I/O errors, short reads, partial writes, truncated payloads, timeouts, connection
  resets, disk-full, permission-denied, and corrupt data.
- Interruption: process kill, power loss, crash mid-write. Does the system come back to a
  consistent state? Is recovery itself tested, repeatedly, at many interruption points?
- Verification that after an injected failure the system is still coherent: no leaked
  resources, no half-applied state, no lock held, no corrupt persisted data.
- Retries and back-off exercised, including the case where the retry also fails.

Red flags:

- Error returns that are checked in code but never produced in any test.
- Cleanup and rollback logic with no test.
- Tests that assert an operation fails but not what state was left behind.
- Concurrency, cancellation, or shutdown paths with no adversarial test.

### 4. Invariants stated as executable checks

Assumptions belong in the code as checks that can fire, not only in prose that cannot.

Look for:

- Internal invariants, such as this reference being non-null here, this index being in range,
  this list being sorted, or this state machine being unable to reach state X here, expressed
  as runtime checks that document the assumption and fail loudly when violated. Use them
  liberally; they are cheap to write and they encode knowledge that would otherwise be lost.
- A clear separation between two different things:
  - **Validation of untrusted input**, which must always be active in production and must
    return an error rather than abort.
  - **Internal invariant checks**, which assert conditions that should be impossible to
    violate and may be compiled out or disabled in release builds for performance.
- Checks that are *known to be correct*, meaning tests exist that would trip them if the
  surrounding logic regressed.

Red flags:

- Invariant checks used to validate external input, so that disabling them in production
  silently removes a security boundary.
- Checks with side effects, so behavior differs between builds with and without them.
- Comments describing an assumption ("caller guarantees non-empty") with nothing enforcing
  it.
- Broad catch-all error handling that swallows a violated invariant and continues.

### 5. Independence of verification

Tests that share the implementation's abstractions, helpers, and assumptions will share its
blind spots. A test written from the same mental model as the code cannot discover that the
model is wrong.

Look for:

- Verification that is structurally independent of the implementation: written against the
  public contract, using its own simple, obvious logic rather than reusing the production
  helpers it is supposed to be checking.
- More than one independent means of checking, where the stakes justify it: a second suite
  built differently, a differential comparison against a reference or a previous version, or
  a naive-but-obviously-correct oracle compared against the optimized implementation.
- Property-based and metamorphic checks: two paths that must agree, such as an operation and
  its inverse, an optimized path and its unoptimized equivalent, a batch and the same items
  one at a time, or encode-then-decode round trips.

Red flags:

- The test computes the expected value using the same function it is testing, or its private
  helpers.
- Assertions written by copying observed output ("golden" values) with no reasoning about why
  that output is correct.
- A single suite that is the only thing standing between a bug and production.
- Heavy mocking of the component under test, so the test verifies the mock's behavior.

### 6. Testing the tests

A test suite is code, and untested code is assumed broken. The suite's job is to fail when
the code is wrong; that claim must itself be checked.

Look for:

- Mutation testing, formally or by hand: deliberately corrupt a condition, flip a comparison,
  drop a statement, and confirm at least one test fails. This measures the tests, not the
  code.
- Every new test having been observed to fail before the fix that makes it pass.
- Regression tests that pin the specific defect, so reintroducing it is caught.

Red flags:

- Assertions that cannot fail: comparing a value to itself, asserting on a mock's return
  value, checks on data the test constructed and never passed through the code.
- Tests with no assertions that only verify "it didn't throw."
- Tests whose expected values were adjusted until they matched the implementation's output.
- Skipped, quarantined, or flaky-tolerant tests left in the suite indefinitely.
- A bug fix landing with no test that would have caught it.

### 7. Fuzzing and adversarial input

Humans test what they thought of. Generated input finds the rest.

Look for:

- Generative or randomized input testing wherever the code parses, deserializes, decodes, or
  otherwise consumes data whose shape it does not control, such as file formats, wire
  protocols, user queries, configuration, and untrusted text.
- Coverage-guided fuzzing where the toolchain supports it, so generation is steered toward
  unexplored branches rather than random noise.
- Structure-aware generation for inputs with a grammar, plus semantic fuzzing that checks
  logical consistency: two differently-constructed but equivalent inputs that must produce
  the same result.
- A persistent corpus, with every crash or discrepancy ever found converted into a permanent,
  fast, deterministic regression case.
- Reproducibility: a failing generated case must be reducible to a minimal, seeded, replayable
  test.

Red flags:

- A parser or decoder with only hand-written valid examples as tests.
- Fuzz findings fixed without adding the input to a regression corpus.
- Randomized tests with no recorded seed, so a failure cannot be reproduced.

### 8. Test what you ship

Verification is only meaningful if the thing verified is the thing that runs in production.

Look for:

- The tested artifact being the built artifact: same compiler or interpreter version, same
  optimization level, same feature flags, same dependency versions, same configuration
  defaults.
- Verification at more than one level:
  - **Behavior**: do the tests demonstrate that the stated requirements are met?
  - **Source**: static analysis, type checking, linters, and sanitizers or their equivalents
    for memory, concurrency, and undefined behavior.
  - **Artifact**: the packaged, deployable output, exercised the way a user exercises it.
- Test-only affordances that cannot be active in production: fault injection hooks, seams,
  bypasses, and fixtures either compiled out or provably disabled.

Red flags:

- Tests that run only against a debug build, a mocked configuration, or a development
  environment that differs from production in ways nobody has enumerated.
- Behavior gated on an "is testing" flag, so the tested code path is not the shipped one.
- Optimizations, caching layers, or fast paths that are only active in production and
  therefore never tested.
- Checks relied upon for correctness that are disabled in the release build.

### 9. Comments and documentation for future readers

Code will be read by people who have never met its author, including people not yet born.
Prose and code engage different kinds of understanding, and the prose is not optional.

Look for:

- Every function explained: what it does, what it expects, what it guarantees, what it does
  on failure, and who owns the resources it touches.
- Non-obvious variables and fields explained, including units, ranges, ownership, lifetime,
  and valid states.
- Comments that carry the *why*: the constraint, the trade-off, the rejected alternative, the
  bug that motivated the odd-looking line. Never a restatement of what the code plainly says.
- Concise wording. No boilerplate templates padded with empty fields.
- Commit and change history that gives situational awareness: each change explaining its
  reason, small enough to be understood, traceable to the problem it solved.

Red flags:

- A subtle algorithm or hand-tuned optimization with no explanation of why it is correct.
- A magic constant with no derivation.
- Comments that have drifted out of sync with the code.
- Generated documentation blocks that repeat parameter names and say nothing.
- A large, unexplained change squashed into one commit with a message like "fixes."

### 10. Machine-generated and copied code

Suggested code is often plausible and locally convincing while being the wrong fix.

Look for:

- Whether the change addresses the root cause or suppresses the symptom. A guard, a cutoff, a
  cap, or a retry wrapped around a defect is a strong signal the underlying problem was not
  understood.
- Whether the well-established correct solution for this problem was used, rather than an
  invented one that happens to make the observed failure go away.
- Generated and copied code being held to exactly the standards above: explained,
  invariant-checked, covered on every branch, and exercised on its failure paths.
- Misused or non-existent APIs, unnecessary dependencies, and error handling that is present
  in shape but wrong in substance.

Red flags:

- A fix whose only test is the one reported reproduction case.
- Defensive limits introduced with no explanation of why that limit is the right one.
- Large blocks of uniform, verbose code with generic comments and no tests.
- Confident-sounding rationale in the description that the code does not actually implement.

## Severity

Rank by what the defect means for correctness and for the ability to ever gain confidence in
this code, not by how it looks.

- **Critical**: silent data loss or corruption is possible; a failure or recovery path that
  can be hit in production has no test at all; a security-relevant check is disabled in
  release builds; the tests would not fail if the core logic were broken.
- **Major**: a design that cannot be tested without restructuring; whole classes of error
  handling untested; unreachable-in-theory branches unmarked and unverified; verification
  that shares the implementation's assumptions so completely that it can only confirm them;
  a parser of untrusted input with no generative testing.
- **Minor**: missing boundary cases; an invariant left as prose; a compound condition whose
  operands are not independently exercised; a found defect not added to the regression corpus.
- **Note**: missing or thin explanatory comments; commit history that obscures rationale;
  test structure that will make future cases hard to add.

Style, formatting, and naming are out of scope unless they actively obstruct understanding or
testing.

## Output format

For each finding:

```
[SEVERITY] <dimension>, <file>:<line or symbol>
Issue:  What is wrong, stated concretely.
Impact: What can go undetected, or go wrong in production, because of it.
Fix:    The specific change, test case, injection point, invariant, or comment to add.
```

Then close with:

```
Verdict: <one paragraph on whether this code can be trusted, and why>
Highest-leverage next steps:
1. <the single test or change that would most reduce risk>
2. ...
3. ...
```

Order findings by severity. If a dimension is well handled, say so in one line rather than
inventing a finding.

## Maxims

- If it isn't tested, it doesn't work. Untested code is assumed broken.
- Testability is a design objective, decided before the first line is written.
- Aim for every branch, and every condition within every branch, not a coverage percentage.
- Anything that can fail must be made to fail on purpose, deliberately and systematically.
- Test the tests: break the code and confirm something turns red.
- Independent verification is the only kind that finds your own blind spots.
- Test what you ship, and ship what you tested.
- Expect test code to be many times the volume of the code it verifies, and expect a
  meaningful share of the codebase to exist for no reason other than to support testing.
- Expect to spend most of your time testing, not writing new features.
- Write for the reader who has not been born yet.
