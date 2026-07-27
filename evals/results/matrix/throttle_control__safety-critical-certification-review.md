# safety-critical-certification-review.md

Fixture: `throttle_control.c`  
Elapsed: 170s

---

# Safety Critical Certification Review — `throttle_control.c`

```
Component:              throttle_control.c — actuator throttle limiter (commanded
                        throttle computation and limiting), delivered flight software.
Consequence of failure: Uncommanded thrust, loss of thrust, or an unbounded/negative
                        actuator command in flight. Reaches: aircraft occupants, crew,
                        and people on the ground. Worst outcome is loss of life.
Assurance level applied: Highest available rigor (catastrophic-consequence). Demanded:
                        requirements with defined failure/range behavior, bidirectional
                        traceability, requirements-based normal-range and robustness
                        testing, condition-level coverage with every gap resolved,
                        independent verification, demonstrated isolation, proven
                        resource bounds, reproducible builds. This level is justified
                        solely by the consequence above; nothing in this review is
                        demanded for its own sake.
Evidence available:     Two requirement sentences in a source comment (TC-001, TC-002).
                        One code comment asserting legacy_ramp is "not selected by any
                        current configuration." The source itself.
Evidence absent:        Everything else. No requirements artifact outside the comment,
                        no derived-requirements record, no design description, no
                        forward or backward traces, no test cases, no test results, no
                        coverage data, no coverage-gap analysis, no review records, no
                        independence evidence, no build/version identification, no
                        toolchain pinning, no interface control for the external
                        collector, no isolation or timing analysis, no resource bounds,
                        no coding-standard declaration or enforcement record.
```

The absence of any criticality designation on a component that commands a flight actuator is itself the first finding, and it is why nothing below can be filed as "satisfied."

---

## Findings

```
[CRITICAL] Dead/deactivated code + derived requirements — compute_throttle(), getenv("THROTTLE_BYPASS_LIMITS")
Gap:      A limit-bypass path is present in the delivered artifact. An environment
          variable raises the mode limit to 1.0, disabling TC-001 outright. No
          requirement authorizes it, no record justifies its presence, and nothing
          demonstrates it cannot activate.
Hazard:   Ground mode is limited to 0.35; with the variable set, the command may reach
          1.0 — 2.9× the ground limit — with the aircraft on the ground and personnel
          near the actuator. In flight it defeats the only stated safety limit.
Evidence: The code establishes that the bypass exists and is reachable from process
          environment. Nothing establishes that the environment is controlled, that the
          variable is scrubbed at startup, or that anyone knows it is there.
Fix:      Delete the branch from the delivered source. If a bypass is genuinely
          required for test, it must be a separate non-delivered build configuration
          with evidence that the delivered binary does not contain the branch, plus a
          negative test asserting the variable has no effect on the shipped build.
```

```
[CRITICAL] Requirements / testing — TC-001 violated on the TC-002 rejection path
Gap:      When validate_reading fails, compute_throttle returns last_valid_command
          without re-applying mode_limit(mode). last_valid_command was limited against
          the mode in force when it was computed, not the current mode.
Hazard:   Sequence: compute in MODE_FLIGHT yielding 0.87; transition to MODE_GROUND;
          supply an out-of-range reading. The function returns 0.87 while the ground
          limit is 0.35. TC-001 ("shall never exceed the configured maximum for the
          current operating mode") is violated, and the violation is silent. This is
          the disproven claim, not an unsubstantiated one.
Evidence: Reading the two requirements together against the code is sufficient to
          prove the violation; no test exists that would have caught it, because no
          test exists at all.
Fix:      Clamp the retained value to the current mode limit before returning, or hold
          the retained value per mode. Write the requirement clause that states what
          the retained command means across a mode transition, and add the test case
          "invalid reading immediately following a flight-to-ground transition."
```

```
[CRITICAL] Robustness / testing — NaN is accepted, propagates, and permanently poisons state
Gap:      validate_reading rejects only via ordered comparisons. Every comparison
          against NaN is false, so NaN passes validation. In compute_throttle, "command
          > limit" is also false for NaN, so the clamp does not fire. NaN is then stored
          into last_valid_command, where it becomes the value returned by every future
          rejected reading, forever.
Hazard:   A NaN actuator command with no limiting, followed by unrecoverable corruption
          of the fallback value that TC-002 exists to protect. The failure is silent and
          persistent; there is no path that clears it short of a restart.
Evidence: The code shows validation is comparison-only. Nothing establishes the sensor
          cannot produce NaN, nothing establishes history cannot contain NaN or Inf
          (history is never validated at all), and no test exercises it.
Fix:      Validate with an explicit finiteness check before range checks, on
          raw_reading and on every history element. State the required behavior for
          non-finite input as a requirement clause. Add robustness cases: NaN, +Inf,
          -Inf, and -0.0, on both inputs.
```

```
[CRITICAL] Conformance / configuration management — assert() on the flight path duplicates and contradicts TC-002
Gap:      assert(raw_reading >= -1.0 && raw_reading <= 2.0) encodes the same condition
          that validate_reading is required to handle by rejection. The two are in
          direct conflict, and which one governs depends on whether NDEBUG was defined
          in the delivered build. That is not recorded anywhere.
Hazard:   If NDEBUG is not defined, an out-of-range reading calls abort() — the control
          function terminates the process instead of retaining the previous command,
          which is precisely the hazard TC-002 was written to prevent. If NDEBUG is
          defined, the assert vanishes and verification performed on the debug build
          measured different code than the code that flies. Also: NaN fails this assert,
          so the debug build aborts on exactly the input the release build silently
          accepts.
Evidence: No build configuration record exists, so the delivered behavior cannot be
          stated. This alone invalidates any test evidence that might later be offered.
Fix:      Remove the assert. Handling of out-of-range input is a stated requirement and
          must be implemented by the requirement's mechanism, not by a construct that
          compiles differently between builds. Record the delivered build's macro
          definitions as configuration items.
```

```
[CRITICAL] Determinism and bounded resources — smooth() is unbounded recursion over untrusted inputs
Gap:      smooth recurses once per sample with no depth bound. history_len is supplied
          by the caller and never checked; history is never checked for NULL. No
          worst-case stack depth is stated, justified, or measured.
Hazard:   Stack exhaustion inside the throttle computation on a large history_len,
          producing a fault at the moment of command generation. A NULL history with
          history_len > 0 dereferences NULL. Neither has a defined behavior.
Evidence: "It has not overflowed" is not available here, because there is no test
          evidence of any kind. There is no stated maximum history length anywhere.
Fix:      Rewrite as bounded iteration. Write the derived requirement stating the
          maximum supported history length and justify the number. Reject NULL and
          out-of-range lengths explicitly, with a defined return. Test at the bound,
          at the bound plus one, at zero, at negative, and with NULL.
```

```
[CRITICAL] Isolation and coupling — blocking network I/O on the control path, enabled by global state
Gap:      emit_diagnostics streams to a network collector from inside compute_throttle.
          It is gated by diagnostics_enabled, a file-scope global that set_diagnostics
          lets any component in the process turn on at any time. There is no timeout, no
          error handling, no bound on duration, and stream_to_collector has no
          declaration in this translation unit or any included header.
Hazard:   A non-critical diagnostics component — or any caller of set_diagnostics —
          can insert an unbounded blocking call into the throttle command path. A slow,
          unreachable, or hung collector stalls throttle computation for an unbounded
          time. The critical path inherits the reliability of the telemetry network.
          Separately, the missing declaration means the compiler assumes a return type
          and argument conventions; the call is not type-checked and its behavior is
          undefined under the current C standards.
Evidence: The code establishes the coupling. Nothing establishes isolation, nothing
          bounds the call's duration, and no interface control document for
          stream_to_collector exists.
Fix:      Remove diagnostics from the control path entirely — publish to a bounded
          non-blocking queue drained by a lower-criticality task. Declare the external
          interface in a header and place it under configuration control. Enumerate and
          bound every caller of set_diagnostics, or delete the setter.
```

```
[CRITICAL] Requirements — no lower bound on the command; negative and unvalidated history are permitted
Gap:      TC-001 bounds the command above only. validate_reading accepts readings down
          to -1.0. history elements are never validated. command = mean(history) *
          reading, and only the upper clamp exists. A negative reading, or a negative
          history mean, produces a negative command that passes through unmodified and
          unbounded in magnitude.
Hazard:   A negative or large-magnitude-negative actuator command with no limiting.
          Whether that means reverse actuation or an invalid hardware command is
          undetermined, because no requirement states the valid command range or the
          actuator's contract.
Evidence: The clamp in the code establishes an upper bound only. There is no artifact
          stating the commanded throttle's valid domain or units.
Fix:      Write the requirement stating the commanded throttle's full valid range and
          units, clamp both ends, and validate history elements against a stated range.
          Test at and just past both bounds and across the sign change.
```

```
[CRITICAL] Derived requirements — silent zero-thrust fallbacks with no annunciation
Gap:      mode_limit returns 0.0 for any unrecognized mode, and smooth returns 0.0 for
          count <= 0. Both then yield a zero command, stored as last_valid_command and
          returned. Neither behavior is required, recorded as derived, justified, or
          reported to anything.
Hazard:   A corrupted, uninitialized, or newly added mode value, or an empty history,
          silently commands zero throttle in flight, and additionally overwrites the
          retained valid command with zero — destroying the fallback TC-002 depends on.
          Nothing upstream learns that the substitution occurred. Silent failure on a
          thrust path is the worst class of failure this system can have.
Evidence: The returns are visible in the code. No requirement describes an unknown
          mode. No mechanism exists to report the substitution.
Fix:      Define the required behavior for an unrecognized mode and for an empty
          history as explicit requirement clauses, distinguish "no command computable"
          from "command is zero" in the return contract, annunciate the condition, and
          do not update last_valid_command on a substituted value.
```

```
[MAJOR] Traceability, backward — the core computation traces to no requirement
Gap:      command = smooth(history, history_len) * reading is the actual control law,
          and no requirement in existence describes it. Why a mean, why this history,
          why multiplication, what history represents, what units either operand
          carries, and what the product means are all unstated.
Hazard:   Unintended function on the primary command path: behavior nobody specified,
          nobody reviewed against an intention, and no test can target, because there is
          nothing to derive a test from. Defects here are undetectable by review.
Evidence: TC-001 and TC-002 are both about limiting and rejection. Neither describes
          command generation. The computation exists only in this code.
Fix:      Write the high-level requirement for the commanded throttle as a function of
          sensor input and history, and the low-level requirements the implementation
          is written against. Then trace this line to them and derive tests from them —
          not from the current output.
```

```
[MAJOR] Testing and coverage — no requirements-based verification exists for any behavior
Gap:      There are no test cases, no test results, no coverage measurement, and no
          coverage-gap analysis for a component whose failure is catastrophic. Even the
          two stated requirements are unverified: nothing demonstrates TC-001 holds at
          the boundary, and TC-002 is, as shown above, demonstrably violated on the very
          path it names.
Hazard:   Every behavior in this file is unsubstantiated. The specific defects found in
          this review are the ones visible by inspection; the class of defect that only
          testing finds is entirely unaddressed.
Evidence: Nothing was offered and nothing is referenced in the source.
Fix:      Derive test cases from each requirement clause including its failure clause:
          normal range across each mode, boundaries at 0.35 and 0.87 exactly and either
          side, rejection at -1.0, 2.0 and just beyond, retention across mode change,
          first-call-with-no-prior-valid-command. Then measure condition-level coverage
          and classify every remaining gap as missing test, missing requirement, dead,
          or deactivated. The dead branch and legacy_ramp below are the first two.
```

```
[MAJOR] Derived requirements — every safety-relevant constant is unjustified
Gap:      0.35, 0.87, -1.0, 2.0, and the eight legacy_ramp table values are implementation-
          invented constraints governing actuator authority and input acceptance. None
          is recorded as a derived requirement, none carries a rationale, and none has
          been fed back to whoever owns the hazard assessment.
Hazard:   A limit that is wrong — too high to be safe, or too low to be flyable — is
          indistinguishable from a limit that is right, because no reasoning exists to
          check against. The -1.0/2.0 window is labelled "physically possible range" with
          no source for that claim; if the true sensor range is narrower, invalid
          readings are accepted as valid.
Evidence: The values exist. Their provenance does not.
Fix:      Record each as a derived requirement with its justification and source
          (actuator authority analysis, sensor datasheet range), and submit them to the
          system-level safety assessment.
```

```
[MAJOR] Dead and deactivated code — legacy_ramp() is retained, externally linkable, and unsafe
Gap:      legacy_ramp is a non-static function retained from a previous airframe.
          table[step] performs no bounds check on step; any value outside 0–7 reads out
          of bounds. The claim that it is "not selected by any current configuration" is
          a comment, not evidence, and external linkage means any translation unit can
          call it.
Hazard:   Out-of-bounds read producing an arbitrary multiplier applied to a throttle
          command, if the function is ever called — including by a future change or an
          unrelated component, which nothing prevents. It also consumes review effort
          and misleads readers about what the component does.
Evidence: The comment establishes intent. Nothing establishes unreachability.
Fix:      Delete it. If it must be retained, record the justification, make it static,
          demonstrate by call-graph analysis that no reachable path invokes it, and
          bounds-check step regardless.
```

```
[MAJOR] Isolation and coupling — unsynchronized mutable global state with unenumerable writers
Gap:      last_valid_command and diagnostics_enabled are file-scope mutable state.
          compute_throttle is therefore non-reentrant and not thread-safe. No requirement
          states the calling context, the concurrency model, or the initialization
          obligation. getenv is additionally called on the critical path, which is not
          guaranteed reentrant and depends on process-wide state any component may alter.
Hazard:   Torn or interleaved reads/writes of last_valid_command under concurrent
          invocation, yielding a returned command that was never computed by any single
          call. Diagnostics can be enabled asynchronously mid-computation.
Evidence: No concurrency requirement, no locking, no documented calling contract.
Fix:      State the calling context as a requirement. If single-threaded, state and
          enforce it. If not, encapsulate the state behind an explicit context object
          passed by the caller, and remove getenv from the path entirely.
```

```
[MAJOR] Configuration management and reproducibility — nothing here is identified or reproducible
Gap:      No version identification for the source, the requirements, or any evidence.
          An undeclared external dependency (stream_to_collector) with no interface
          control. No toolchain pinning. Floating-point results depend on optimization
          level, expression contraction, and evaluation precision, and the recursive
          mean is evaluation-order dependent — so the numeric behavior of the delivered
          binary cannot be tied to any analysis performed on another build.
Hazard:   Any future verification evidence cannot be attached to the artifact that
          flies. A limit that holds under one compiler configuration may not under
          another, and no one could tell.
Fix:      Baseline requirements, source, tests, results, and tool versions together.
          Pin compiler and flags, disable contraction where determinism is required,
          and record the interface contract for the collector.
```

```
[MAJOR] Independence of verification — no evidence of any review or independent check
Gap:      For catastrophic-consequence code, verification must originate independently
          of the author, and the highest-consequence behavior (the limit) warrants a
          structurally different second check. There is no review record, no reviewer
          identity, no written review criteria, and no independent analysis.
Hazard:   Defects rooted in the author's own model of the system — of which this file
          contains several, including the belief encoded in the dead ground-mode branch
          — are exactly the defects the author cannot find.
Fix:      Independent requirements-based test derivation, a recorded review against
          written criteria, and an independent means (analysis or reference oracle) of
          confirming the limit invariant holds on every return path.
```

```
[MINOR] Dead code — unreachable ground-mode branch in compute_throttle()
Gap:      "if (mode == MODE_GROUND && command > 1.0) command = 0.35;" cannot execute.
          Immediately above, command is clamped to limit, which is 0.35 in ground mode
          and at most 1.0 under the bypass; NaN fails both comparisons. The branch is
          unreachable in every configuration.
Hazard:   Directly, none — it cannot run. Indirectly, it is informative: the author
          believed the preceding clamp might not hold in ground mode, which is a signal
          worth resolving rather than deleting silently. It will also appear as a
          coverage gap that must be correctly classified as dead, not papered over.
Fix:      Delete it, and record in the review that the classification was "dead," not
          "missing test." Confirm the author's underlying concern was the bypass path
          (Critical, above) and not a further unstated case.
```

```
[MINOR] Conformance — no declared coding standard; unnecessary external linkage; unused includes
Gap:      mode_limit, validate_reading, smooth, set_diagnostics, and legacy_ramp all
          have external linkage though only compute_throttle appears to be the intended
          interface. <string.h> is unused. No standard is declared that forbids
          recursion, unchecked array indexing, or undeclared functions — all of which
          appear here and all of which a standard for this criticality would exclude.
Hazard:   Enlarged coupling surface: any component can call the helpers directly and
          bypass compute_throttle's limiting entirely. Absence of an enforced standard
          is why the recursion and the undeclared call were not caught mechanically.
Fix:      Declare a coding standard forbidding recursion, unchecked indexing, implicit
          declarations, and asserts on delivered paths; enforce it in the build with
          warnings as errors. Make internal functions static. Remove unused includes.
```

```
[NOTE] Requirements management — TC-001/TC-002 live only in a source comment
Gap:      The requirements are in the file they constrain, unversioned, unreviewed, and
          with no identifier scheme, ownership, or change history. TC-002's phrase
          "the previous valid command" is also underspecified: it does not say what is
          returned when no previous valid command has yet existed. Today that is the
          static initializer 0.0, an undocumented derived decision.
Fix:      Move requirements into a managed artifact, define the first-call behavior
          explicitly, and trace both requirements forward to code and tests.
```

---

```
Substantiated:
  - The component performs an upper clamp of the computed command against a per-mode
    limit on the success path. This much of TC-001 is implemented on that one path.
  - validate_reading rejects finite readings outside [-1.0, 2.0] and returns -1, and
    compute_throttle returns without updating state on that rejection. The rejection
    mechanism of TC-002 exists.
  - legacy_ramp is unreferenced within this translation unit.
  - The ground-mode "> 1.0" branch is unreachable in all configurations.
  - smooth computes the arithmetic mean correctly for the recursion it performs, in
    exact arithmetic.

Unsubstantiated:
  - That TC-001 holds. It is unverified by any test, and it is defeated by an
    environment variable, by NaN input, by any negative product, and by the retained-
    command path.
  - That the delivered build defines NDEBUG, and therefore that the delivered behavior
    on out-of-range input is rejection rather than abort.
  - That the [-1.0, 2.0] window corresponds to the sensor's actual physical range.
  - That 0.35 and 0.87 are the correct authority limits.
  - That legacy_ramp cannot be invoked from outside this file.
  - That history is non-NULL, finite, bounded in length, and validated by its producer.
  - That compute_throttle is only ever called from a single thread.
  - That stream_to_collector returns, and returns promptly.
  - That the diagnostics path is disabled in the delivered configuration.
  - That any of this was reviewed by anyone other than its author.

Disproven:
  - "The commanded throttle shall never exceed the configured maximum for the current
    operating mode" (TC-001). The rejection path returns last_valid_command without
    re-limiting it against the current mode: a value of 0.87 computed in flight mode is
    returned unmodified in ground mode, where the maximum is 0.35.
  - "An out-of-range sensor reading shall be rejected" (TC-002). NaN and Inf are
    out of range and are accepted, unclamped, and stored. Under a build without NDEBUG,
    an out-of-range reading aborts the process rather than being rejected.
  - The implicit claim that the limit governs the command. THROTTLE_BYPASS_LIMITS
    overrides it from the process environment.

Highest-leverage next steps:
1. Delete the THROTTLE_BYPASS_LIMITS branch and the assert, and establish and record
   what the delivered build actually is. Until the delivered configuration is
   identified, no evidence produced about this file means anything.
2. Fix the two disproven requirement violations: re-limit the retained command against
   the current mode on the rejection path, and reject non-finite values explicitly in
   validate_reading and across history. Add the specific regression tests that
   demonstrate each — mode transition with invalid reading, and NaN/Inf injection.
3. Replace the recursion in smooth with bounded iteration, validate the history pointer
   and length, and write the derived requirement that states and justifies the maximum
   history length.
4. Remove the diagnostics call from the control path and delete legacy_ramp; make the
   remaining helpers static so the limiting logic cannot be bypassed by a direct call.
5. Write the missing requirements — the control law, the command's full valid range and
   units, unknown-mode behavior, empty-history behavior, first-call behavior — then
   derive tests from them, measure condition-level coverage, and classify every gap.
   Have a person other than the author derive the tests.
```
