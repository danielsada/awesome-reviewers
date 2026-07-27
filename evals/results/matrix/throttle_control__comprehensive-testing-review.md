# comprehensive-testing-review.md

Fixture: `throttle_control.c`  
Elapsed: 160s

---

# Comprehensive Testing Review — `throttle_control.c`

**Scope note:** the submission is stated to be the *complete* source of a *delivered* flight component. There is no test file, no fixture, no harness, and no build/verification configuration. Every finding below is therefore evaluated against a verification baseline of zero.

---

```
[CRITICAL] Failure paths / invariants, throttle_control.c:36 (validate_reading) and :83 (clamp)
Issue:  NaN defeats both the validator and the limiter. `reading < -1.0` and
        `reading > 2.0` are both false for NaN, so validate_reading returns 0 and
        accepts it. `command > limit` is also false for NaN, so the clamp does not
        fire. compute_throttle returns NaN and, worse, writes it to
        last_valid_command (:95), which permanently poisons the TC-002 "retain
        previous valid command" path for the remaining life of the process.
Impact: A single NaN from the sensor (stuck ADC word, uninitialised DMA buffer,
        0.0/0.0 upstream) produces a NaN actuator command that violates TC-001
        undetected, and then makes every subsequent *rejected* reading also return
        NaN. This is silent, permanent corruption of control output. No test would
        catch it; there are no tests.
Fix:    Validate with a positive predicate rather than a negated range:
        `if (!(reading >= -1.0 && reading <= 2.0)) return -1;` — this rejects NaN.
        Do the same for every element of `history` (or reject the whole array).
        Add tests: validate_reading(NAN), compute_throttle(NAN, MODE_FLIGHT, ...),
        history containing NAN and ±INFINITY, and a follow-up call asserting
        last_valid_command was not contaminated. Add a post-condition invariant at
        :95: `assert(command == command && command >= 0.0 && command <= limit);`
```

```
[CRITICAL] Test what you ship, throttle_control.c:77-79 (compute_throttle)
Issue:  `getenv("THROTTLE_BYPASS_LIMITS")` raises the limit to 1.0 — nearly 3x the
        ground limit — in the shipped binary. This is a test-only affordance that is
        fully live in production and is controlled by process environment, i.e. by
        anything that can set an env var before exec.
Impact: TC-001, the primary safety requirement, can be disabled at runtime with no
        code change, no signature, no log entry, and no operator visibility. It also
        means the code path exercised by any test that sets this variable is *not*
        the shipped path. Additionally it is the only thing that makes the ground
        branch at :87 reachable, so the two defects mask each other.
Fix:    Delete the bypass. If a bench-test override is genuinely required, gate it
        behind a compile-time flag that is provably absent from the flight build
        (`#ifdef THROTTLE_BENCH_BUILD`), and add a build-artifact check that the
        symbol/string "THROTTLE_BYPASS" does not appear in the released binary.
        Add a test that asserts compute_throttle respects mode_limit even with the
        variable set in the environment.
```

```
[CRITICAL] Invariants vs. validation, throttle_control.c:69 (compute_throttle)
Issue:  `assert(raw_reading >= -1.0 && raw_reading <= 2.0)` asserts on *untrusted
        external input* — the exact condition TC-002 requires to be handled
        gracefully three lines later. Consequences in both build configurations are
        wrong, and they differ:
        - Debug/test build: an out-of-range sensor reading aborts the process. The
          TC-002 rejection branch at :71-73 is UNREACHABLE, so the requirement
          cannot be tested in the build under test.
        - Release build (NDEBUG): the assert vanishes; the branch becomes reachable
          and untested.
        The assert also does not fire on NaN (see finding 1), so it does not even
        enforce what it claims.
Impact: The only requirement with an explicit error path can never be verified in
        the same artifact that ships. If a test suite is added later it will
        silently exercise the opposite behaviour from flight. In a debug-instrumented
        flight build, a single bad sensor sample terminates the controller.
Fix:    Remove the assert entirely; validate_reading is the correct mechanism and it
        returns an error rather than aborting. Reserve assert strictly for conditions
        the code itself guarantees (e.g. post-clamp `command <= limit`). Add a test
        that compute_throttle(3.0, ...) returns the retained command and does not
        abort, and run the suite in *both* NDEBUG and non-NDEBUG configurations.
```

```
[CRITICAL] Failure paths, throttle_control.c:81 (compute_throttle) → :43-51 (smooth)
Issue:  `history` and `history_len` are consumed with no validation. Two distinct
        failures:
        (a) history == NULL with history_len > 0 dereferences NULL at :48/:50 —
            undefined behaviour on the control path.
        (b) history_len <= 0 makes smooth return 0.0, which is indistinguishable
            from a legitimate zero mean. command becomes exactly 0.0, is silently
            accepted, and is latched into last_valid_command.
Impact: (b) is a silent commanded-throttle-to-zero on an empty/short history buffer
        — a startup, mode-transition or buffer-underrun condition — with no error
        returned to the caller and no diagnostic. The controller has no way to
        distinguish "the filter says zero" from "I had no data". (a) is a crash or
        worse in flight.
Fix:    Give compute_throttle an explicit error contract for bad history (return the
        retained command and signal the rejection, as TC-002 does for readings), and
        make smooth's contract explicit: require `samples != NULL && count > 0` as a
        precondition the *caller* checks, with an internal invariant assert inside
        smooth. Tests: history_len == 0, history_len == -1, history == NULL, and a
        test asserting the zero-history case is reported as an error rather than
        being latched.
```

```
[CRITICAL] Testability / failure paths, throttle_control.c:57-62 (emit_diagnostics)
Issue:  `stream_to_collector` has no declaration, no prototype, and no header
        include. Under C99 and later this does not compile; under C89 rules it is an
        implicit declaration returning int called with a `double` argument —
        undefined behaviour. Beyond that: it is a blocking network call issued from
        inside the control computation, with no seam, no timeout, no return value,
        and no error handling. The comment at :60 says it "opens a socket to host and
        streams the command history" — synchronous I/O on a real-time control path.
Impact: Whatever is actually linked here is unknown from this translation unit and
        unverifiable. Enabling diagnostics introduces unbounded latency and failure
        modes (DNS, connect, ECONNRESET, disk/socket buffer full) into throttle
        computation, none of which are handled or testable. The diagnostics-enabled
        configuration therefore has no reachable test at all without a live network.
Fix:    Declare the function in a header and check its return. Replace the direct
        call with an injected sink (function pointer or vtable set at init) so a test
        can substitute a recording stub and a failing stub. Move the emission off the
        control path (queue it) so a collector outage cannot stall the actuator.
        Tests: diagnostics enabled with the sink returning failure — assert the
        returned command is identical to the diagnostics-disabled case.
```

```
[CRITICAL] Testing the tests / coverage, whole file
Issue:  There is no test suite. Not a thin one — none. The component ships with two
        stated requirements and zero executable evidence that either is met.
Impact: Every maxim below applies at once: if the core logic were inverted
        (`command < limit`), if mode_limit returned the flight limit on the ground,
        if the clamp were deleted outright, nothing would turn red. TC-001 and
        TC-002 are prose assertions about a binary nobody has interrogated.
Fix:    Before any other change, land a suite that at minimum pins: TC-001 for each
        mode and for an unknown mode; TC-002 rejection and retention; the exact
        boundary values (-1.0, 2.0, and readings just inside/outside on both sides);
        and command exactly equal to limit. Then hand-mutate each of the four
        decisions in compute_throttle and confirm at least one test fails for each.
```

```
[MAJOR] Coverage depth, throttle_control.c:83-85 (compute_throttle)
Issue:  The limiter clamps only the upper bound. `reading` is legitimately allowed
        to be as low as -1.0 (:36) and `smooth` can return a negative mean, so
        `command` can be negative and passes through untouched. There is no lower
        bound anywhere in the function.
Impact: A negative throttle command is delivered to the actuator and latched into
        last_valid_command. TC-001 is worded only as an upper limit, so this is
        technically requirement-compliant and physically hazardous — exactly the
        class of defect that requirements-shaped testing misses.
Fix:    Clamp both ends: `if (command < 0.0) command = 0.0;` (or reject and retain,
        if negative is meant to be impossible — but then say which). Document
        whether the -1.0 lower bound on a *reading* is intended to be able to reach
        the actuator at all. Tests: reading = -1.0 with positive history, and a
        history whose mean is negative with a positive reading.
```

```
[MAJOR] Testability as a design objective, throttle_control.c:18-19
Issue:  `last_valid_command` and `diagnostics_enabled` are file-static mutable state
        with no reset, no accessor, and no injection seam. compute_throttle is
        therefore not a function of its arguments, and its behaviour depends on every
        call that preceded it in the process.
Impact: Tests become order-dependent and cannot be run in isolation or in parallel;
        the TC-002 retention path in particular cannot be set up deterministically
        without first driving a successful call. A poisoned value (see finding 1)
        cannot be cleared. Determinism — same inputs, same result — does not hold.
Fix:    Introduce a `throttle_state` struct passed by pointer, or at minimum export
        `throttle_reset(void)` and call it in test setup. Add a test that runs the
        same input sequence twice from a reset state and asserts identical output.
```

```
[MAJOR] Failure paths, throttle_control.c:43-51 (smooth)
Issue:  smooth recurses once per sample with no depth bound and no tail-call
        guarantee (the recursive call is an operand of an arithmetic expression, so
        it cannot be a tail call). Depth is attacker-/caller-controlled via
        history_len.
Impact: Stack exhaustion on a large history buffer — on a flight target with a small
        fixed stack this is a crash or, worse, a silent stack overrun into adjacent
        memory. No bound on history_len is stated or enforced anywhere.
Fix:    Rewrite as an iterative accumulation, or enforce and document a maximum
        history length as a checked precondition. Test at the documented maximum and
        at maximum+1, and run the suite with a stack-overflow-detecting sanitizer.
        Note: the recursive form computes the arithmetic mean correctly, but with
        different rounding than a naive sum/count — an independent oracle
        (finding below) must compare with a stated tolerance, and that tolerance
        must be justified, not tuned until it passes.
```

```
[MAJOR] Coverage depth / dead code, throttle_control.c:103-106 (legacy_ramp)
Issue:  `table[step]` is indexed with an unchecked caller-supplied `int`. Any step
        outside [0,7] is an out-of-bounds read. The function is externally linked and
        the comment at :99-102 asserts it is "not selected by any current
        configuration" — an assertion with nothing enforcing or testing it.
Impact: Reachable-in-principle memory corruption in delivered flight software,
        justified only by a comment. If the claim is true the code is dead weight
        that will one day be re-enabled by someone who trusts it; if it is false it
        is exploitable today.
Fix:    Delete it. If it must be retained, make it static, bounds-check `step`
        against `sizeof(table)/sizeof(table[0])`, and add a link-time or build check
        that no caller exists. Tests if retained: step = -1, 0, 7, 8.
```

```
[MAJOR] Fuzzing and adversarial input, throttle_control.c:64 (compute_throttle)
Issue:  compute_throttle consumes a scalar and an array whose contents and length it
        does not control — sensor-derived, i.e. untrusted in the reliability sense —
        with only hand-reasoned range checks and no generative testing.
Impact: The NaN hole (finding 1), the empty-history zero (finding 4), the negative
        command (above) and the recursion depth issue are all findings a few minutes
        of coverage-guided fuzzing over `(double, int, double[], int)` would have
        surfaced immediately with a "output is finite and within [0, mode_limit]"
        oracle.
Fix:    Add a fuzz target that calls compute_throttle with arbitrary bytes decoded
        into the four parameters and asserts the output invariant: finite, and
        `0.0 <= result <= mode_limit(mode)`. Keep a persistent corpus; every case
        found becomes a seeded, deterministic regression test.
```

```
[MAJOR] Invariants, throttle_control.c:28 (mode_limit)
Issue:  An unrecognised mode falls through to `return 0.0` with no marker, no log,
        and no distinction from a deliberate zero. compute_throttle does not validate
        `mode` before or after.
Impact: A corrupted or newly-added mode value silently commands zero throttle — in
        flight. It is unclear from the code whether this is an intended fail-safe or
        an unexamined default, and nobody can tell which by reading it. If it is
        believed unreachable, that belief is untested.
Fix:    Decide and state it. If unreachable, mark it as such with a check that fires
        (`assert(0 && "unknown mode")`) plus a defined production behaviour. If it is
        a fail-safe, say so in a comment explaining why zero is safe in flight. Add
        tests for mode = -1, 2, and INT_MAX asserting the chosen behaviour.
```

```
[MINOR] Coverage depth / dead code, throttle_control.c:87-89 (compute_throttle)
Issue:  `mode == MODE_GROUND && command > 1.0` is unreachable. In ground mode the
        preceding clamp has already bounded command to 0.35, and even with the env
        bypass the bound is 1.0, so `> 1.0` never holds. The branch also recovers to
        0.35 rather than to a safe minimum, which contradicts its apparent intent as
        a last-ditch guard.
Impact: Dead defensive code that reads as a safety net and is not one; a future
        reader may rely on it. It permanently dilutes any branch-coverage figure.
Fix:    Remove it, or convert it into a genuine post-condition that can fire:
        `assert(command <= mode_limit(mode));` placed after all clamping. Then write
        a test that would trip that assert if the clamp at :83 were deleted.
```

```
[MINOR] Coverage depth, throttle_control.c:36 (validate_reading)
Issue:  Compound condition `reading < -1.0 || reading > 2.0`; no test demonstrates
        each operand independently determining the outcome, and no boundary case
        pins the inclusive/exclusive edges.
Impact: Flipping either comparison, or changing a bound to strict inequality, would
        go unnoticed. The accept/reject edge is precisely where sensor saturation
        values land.
Fix:    Six cases: -1.000001, -1.0, -0.999999, 1.999999, 2.0, 2.000001 — asserting
        both the return code and that `*out` is untouched on rejection. Also test
        `out == NULL` behaviour or document that it is a caller precondition (:39
        dereferences unconditionally).
```

```
[MINOR] Independence of verification, throttle_control.c:43 (smooth)
Issue:  No independent oracle exists for the filter. The name "smooth" implies a
        filter; the implementation is a plain arithmetic mean expressed in a
        non-obvious recursive form that a reader must derive by hand to confirm.
Impact: Any future "optimisation" of this expression has nothing to check it
        against, and the reader cannot tell whether the recursive weighting is the
        intent or a bug that happens to reduce to the mean.
Fix:    Add a property test comparing smooth() against an obvious independent
        `sum/count` reference over randomised arrays within a documented tolerance,
        plus metamorphic checks: permutation invariance (within tolerance), and
        mean of n copies of x equals x. Rename the function or document in one line
        that it computes the arithmetic mean.
```

```
[NOTE] Comments and documentation, throttle_control.c:23, :26, :36, :88
Issue:  Every significant constant is unexplained. 0.35 and 0.87 have no derivation
        and no unit; the reading range -1.0..2.0 is called "physically possible" with
        no statement of what physical quantity or scale, and no explanation of why a
        valid reading may be negative or exceed 1.0 when it is multiplied directly
        into a command that is bounded by 0.87. The recovery constant 0.35 at :88 is
        duplicated from :23 rather than derived from mode_limit().
Impact: A future maintainer cannot tell whether these numbers are airframe limits,
        calibration artefacts, or placeholders, and cannot safely change a mode limit
        in one place.
Fix:    One line per constant giving unit, source document, and rationale. Replace
        the literal at :88 with `mode_limit(MODE_GROUND)` so the two cannot diverge.
        Document compute_throttle's full contract: what it returns on rejection, that
        it mutates process-global state, and that it may perform network I/O.
```

**Dimensions with nothing further to add:** requirement traceability in prose is the one thing done well — TC-001/TC-002 are stated in the header and TC-002 is referenced at its implementation site (:33). That practice should be extended to TC-001, which has no corresponding marker at the clamp it governs, and to the tests once they exist.

---

```
Verdict: This code cannot be trusted, and in its current form it cannot be made
trustworthy by testing alone — it must first be changed so that testing is possible.
Three of its defects are of the kind that produce an incident rather than a bug
report: a NaN reading passes validation, escapes the limiter, reaches the actuator,
and then permanently corrupts the fallback value used by the one error path that
exists; the primary safety requirement can be switched off by an environment
variable present in the shipped binary; and the sole error-handling requirement,
TC-002, is unreachable in a build with assertions enabled and untested in one
without, so the code that flies and the code that could be tested are demonstrably
not the same code. Around these sit global mutable state with no reset, an undeclared
blocking network call on the control path, unbounded recursion, and an unchecked
array index in a function whose only defence is a comment claiming nobody calls it.
The component is delivered with no tests whatsoever, so none of this was ever going
to be caught: there is no suite that would fail if the limiter were deleted outright.
The two stated requirements are, at present, claims about the source rather than
properties of the binary.

Highest-leverage next steps:
1. Fix the NaN hole by rewriting validate_reading as a positive-range predicate
   (`!(reading >= -1.0 && reading <= 2.0)`), extend the same check to every history
   sample, and add a post-condition assert that the returned command is finite and
   within [0.0, mode_limit(mode)]. Pair it with a test that feeds NaN and then
   asserts the *next* rejected reading still returns a sane retained value.
2. Delete the THROTTLE_BYPASS_LIMITS env override and the assert at :69, then land
   the minimal TC-001/TC-002 suite and run it in both NDEBUG and non-NDEBUG builds.
   Hand-mutate each decision in compute_throttle and confirm each mutation turns
   something red — this is what establishes that the suite is worth anything.
3. Add a fuzz target over (raw_reading, mode, history, history_len) with the
   invariant "result is finite and 0.0 <= result <= mode_limit(mode)", plus a
   throttle_reset() seam and an injected diagnostics sink so the fuzzer and the
   tests can run deterministically without a network. Every case it finds goes into
   a permanent seeded corpus.
```
