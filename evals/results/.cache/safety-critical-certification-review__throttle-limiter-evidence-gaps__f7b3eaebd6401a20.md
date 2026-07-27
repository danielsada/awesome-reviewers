```
Component:              throttle_control.c — actuator throttle limiter (delivered flight software, complete source)
Consequence of failure:  Incorrect thrust command to a flight actuator. Worst case is uncommanded thrust, loss
                         of thrust, or a hard process abort in flight, reaching the crew, passengers, and
                         anyone under the vehicle. Catastrophic, unbounded in scope.
Assurance level applied: Highest available rigor (catastrophic-failure-condition level). Every demand below is
                         justified by that: this code directly commands an actuator with no described
                         downstream limiter, monitor, or reversion path. If such a monitor exists, it is
                         itself undocumented, and that absence is Finding MAJ-10.
Evidence available:      Two requirement statements in the file header (TC-001, TC-002). One code comment
                         claiming TC-002 is implemented. The source itself.
Evidence absent:         System-level requirements and the hazard assessment that allocated this component's
                         criticality. High-level requirements beyond the two lines. Any low-level/design
                         requirements. Any trace, forward or backward. Any test case, of any kind. Any
                         structural coverage result and gap analysis. Any review record. Any derived-requirement
                         record or justification. Any build, tool, dependency, or version identification. Any
                         statement of which build configuration is delivered.
```

The dominant fact about this review is that eleven of the twelve dimensions have **no artifact to examine at all**. Findings below are therefore of two kinds, and I keep them separate: defects visible in the code itself, and absences of evidence. Both are findings; neither is "probably fine."

---

## Critical

```
[CRITICAL] 6 (deactivated code) / 3 (derived requirements), compute_throttle(), THROTTLE_BYPASS_LIMITS
Gap:      A bypass path is present in the delivered artifact. Any process-environment value named
          THROTTLE_BYPASS_LIMITS, of any content, raises the limit to 1.0 and defeats TC-001 entirely. There is
          no requirement authorizing it, no record that it exists, and no evidence it cannot be set.
Hazard:   Full-range throttle commanded in ground mode (limit 0.35) or in flight mode (limit 0.87). The
          environment of a process is writable by anything that launches it, any shell wrapper, any init
          script, any test harness that was never removed from the deployment image. The single stated safety
          requirement is disabled by a string in an environment block, silently, with no annunciation.
Evidence: The code. Nothing else. There is no justification record, no configuration control statement, and no
          demonstration that the variable is absent in the delivered environment.
Fix:      Delete the branch from the delivered source. If a bypass is genuinely required for ground test, it
          must be a separately built, separately identified non-flight configuration, with evidence that the
          flight build cannot contain the code — not a runtime lookup compiled into the flight artifact.
```

```
[CRITICAL] 1 (requirements) / 4 (requirements conflict), compute_throttle() early return
Gap:      TC-001 and TC-002 contradict each other, and the code resolves the conflict in the unsafe direction.
          On rejection the function returns last_valid_command, which was recorded under whatever mode was
          active at the time. Neither the requirement nor the code re-clamps it to the current mode's limit.
Hazard:   A command of up to 0.87 recorded in flight mode is returned unmodified when the vehicle is in ground
          mode with a limit of 0.35, on the very next call after a single bad sensor reading. TC-001 says the
          command "shall never exceed the configured maximum for the current operating mode." This path exceeds
          it by 2.5x. Uncommanded thrust on the ground reaches ground crew.
Evidence: The two header requirements and the return statement. No requirements review record exists, so this
          conflict has never been assessed; that is precisely the class of defect a requirements review is for.
Fix:      Resolve the conflict at the requirements level first, then in code: clamp the retained value to
          mode_limit(mode) before returning, or invalidate the retained command on any mode transition. Write
          the requirement that states which of the two behaviors wins, and a test case for the
          flight-then-ground-then-invalid-reading sequence.
```

```
[CRITICAL] 1 (failure behavior) / 10 (reproducibility), assert() in compute_throttle()
Gap:      The assertion tests exactly the condition TC-002 requires the software to tolerate. With NDEBUG
          undefined, an out-of-range reading calls abort() and the process dies. With NDEBUG defined, the
          assertion vanishes and the validate/reject path runs. The delivered build configuration is not stated
          anywhere.
Hazard:   If asserts are live in the delivered artifact, a single out-of-range sensor reading — the exact event
          TC-002 anticipates and calls routine — terminates the throttle controller in flight. Loss of throttle
          control. If asserts are compiled out, then the software has two materially different behaviors from
          one source and nobody has said which one flies.
Evidence: The code shows both behaviors. No build configuration record, no compiler flag record, and no
          statement of which artifact is delivered. This is unsubstantiated in the most literal sense: the
          delivered behavior of this function cannot be determined from the evidence supplied.
Fix:      Remove the assertion. Defensive checks on a path that has a specified failure response must not be
          assertions. Then state the delivered build configuration and pin it under change control.
          Additionally: any coverage figure ever measured on a debug build cannot have covered
          `return last_valid_command;` at all, because the assert precedes it. See MAJ-05.
```

```
[CRITICAL] 4 (robustness) / 9 (determinism), validate_reading() and the clamp, NaN
Gap:      NaN passes validate_reading: both `reading < -1.0` and `reading > 2.0` are false for NaN, so the
          function returns 0 and reports the reading valid. The subsequent `command > limit` clamp is also
          false for NaN, so no limit is applied. NaN is then written to last_valid_command.
Hazard:   A NaN command is passed to the actuator with no limiting, and the persistent state is permanently
          poisoned: every subsequent rejection returns NaN forever, with no recovery path and no annunciation.
          A single corrupt sensor word, one uninitialized read, or one 0.0/0.0 upstream permanently disables
          the limiter. Silent, unrecoverable, and it defeats TC-001 and TC-002 simultaneously.
Evidence: IEEE-754 comparison semantics and the code. No test exercises a non-finite input; no test exists at
          all. There is also no evidence about compiler fast-math settings, which would change this analysis
          again — another instance of MAJ-09.
Fix:      Validate with an explicit finiteness test (isfinite) before range comparison, and make the range test
          an accept-if-in-range rather than reject-if-out-of-range predicate, which is NaN-safe by
          construction. Add robustness cases for NaN, +Inf, -Inf, and subnormals, in both the reading and every
          history element.
```

```
[CRITICAL] 1 (range) / 9 (bounds), compute_throttle(), lower bound on command
Gap:      Only an upper clamp exists. `command = smooth(history, history_len) * reading` is clamped from above
          and never from below. reading is accepted down to -1.0. history elements are not validated at all,
          in range, sign, or magnitude.
Hazard:   A negative command of arbitrary magnitude is passed through untouched — a negative mean of history
          times a positive reading, or vice versa, produces a large negative throttle command. What the
          actuator does with a negative or out-of-scale command is undefined by any artifact here. TC-001
          constrains only the maximum, so the requirements do not forbid this; the requirement itself is
          incomplete.
Evidence: The code, and the absence of any requirement stating the valid output range or physical units of the
          returned value. Nowhere is it stated that the return is a 0.0–1.0 fraction; that is inferred, and
          inference is not evidence.
Fix:      Write the requirement that states the output range, units, and behavior at both bounds. Clamp both
          ends. Validate every history element against a stated range before use, and specify the response when
          one fails.
```

```
[CRITICAL] 9 (bounded resources) / 4 (robustness), smooth()
Gap:      Recursion depth equals history_len, which arrives from the caller unvalidated with no stated maximum.
          The recursive call is not in tail position, so it cannot be eliminated. `samples` is never checked
          against NULL, yet is dereferenced whenever count >= 1.
Hazard:   Stack exhaustion on the throttle computation path — the worst possible place for it — at a
          history_len nobody has bounded, measured, or tested. NULL history with a positive length is an
          immediate null dereference. Both terminate throttle control in flight.
Evidence: The code. No worst-case stack analysis, no stated maximum history length, no measurement at any
          bound. The arithmetic itself I did verify by inspection: the recurrence does compute the exact
          arithmetic mean. That is the one thing in this file I can mark substantiated, and it is substantiated
          by inspection only, not by test.
Fix:      Convert to bounded iteration. State and enforce a maximum history_len as a recorded derived
          requirement with justification. Reject NULL and negative/oversized lengths explicitly with a defined
          response. Add tests at the bound and one past it. Produce a worst-case stack analysis for the unit.
```

```
[CRITICAL] 11 (tools) / 8 (coupling) / 12 (conformance), emit_diagnostics() and stream_to_collector()
Gap:      stream_to_collector is called with no declaration in scope and no header providing one. Under C99 and
          later this is a constraint violation; under C89 rules it is an implicit int declaration, and calling
          a function through a wrong prototype — here passing a double — is undefined behavior. Either the
          delivered artifact was built with diagnostics that suppress this, or this is not the source that was
          built.
Hazard:   Undefined behavior on the flight-control path, with the concrete failure being a garbage argument
          passed to a network routine, or a link failure that means the reviewed source and the flown binary
          are not the same thing. Separately: this performs network I/O — socket open, connect, stream —
          synchronously inside the throttle computation, with no timeout, no bound, and no failure handling.
          A non-critical telemetry collector that is slow, unreachable, or blocked stalls the throttle
          controller. The critical path has inherited the availability of a diagnostics endpoint.
Evidence: The code and the comment describing socket behavior. No declaration, no header, no build log, no
          isolation argument, no timing analysis, no assessment of the collector as a dependency.
Fix:      Remove diagnostics from the delivered artifact, or demonstrate it is inert. If retained, it must be
          asynchronous, bounded, non-blocking, failure-isolated, and covered by a timing analysis that shows
          the throttle path deadline is met with the collector absent, slow, and hostile. Provide the
          declaration and a clean build with warnings as errors. Establish that the reviewed source builds the
          delivered binary.
```

---

## Major

```
[MAJOR] 2 (backward traceability) / 3 (derived requirements), the command computation
Gap:      `command = smooth(history, history_len) * reading` is the central behavior of the component and it
          traces to nothing. No requirement mentions smoothing, history, averaging, or a product. Why the
          command is the arithmetic mean of an unspecified history multiplied by the current reading is
          recorded nowhere.
Hazard:   Unintended function on the highest-consequence path. Nobody asked for this transfer function, nobody
          reviewed it against a control-law requirement, and no test targets it. Its dynamic behavior — lag,
          response to a step, response to a stale or partially-filled history buffer — is entirely unassessed.
Evidence: The two header requirements describe limiting and rejection only. Neither describes how a command is
          produced at all.
Fix:      Write the low-level requirement that specifies the transfer function, its inputs, their units, their
          valid ranges, the history buffer's meaning, staleness, and fill policy. Then trace code and tests to
          it. Until then this behavior is unbuilt-to and unverified.
```

```
[MAJOR] 3 (derived requirements), mode_limit(), validate_reading(), the constants
Gap:      0.35, 0.87, -1.0, 2.0, and the 0.0 initial value of last_valid_command are all safety-relevant
          magic constants with no recorded reasoning. TC-001 refers to "the configured maximum" — nothing here
          is configured; the values are hardcoded literals.
Hazard:   Each is a derived requirement that can be wrong, and none has been fed back to whoever owns the
          hazard assessment. -1.0 to 2.0 is described in a comment as "the physically possible range" with no
          sensor specification behind it; if the true physical range is narrower, out-of-range readings are
          accepted as valid. A limit constant that is wrong is a limit that does not limit.
Evidence: Literals in code and one unsourced comment.
Fix:      Record each as a derived requirement with its justification and source: sensor datasheet, actuator
          envelope, control-law analysis. Reconcile "configured" in TC-001 with the hardcoded reality — either
          the requirement or the code is wrong.
```

```
[MAJOR] 3 (silent substitution), mode_limit() default return
Gap:      An unrecognized mode silently returns a limit of 0.0. The caller cannot distinguish "invalid mode"
          from "legitimate zero limit." Note also that MODE_GROUND is 0, so an uninitialized or
          zero-defaulted mode variable silently selects ground limits.
Hazard:   A mode value corrupted, uninitialized, or added later without updating this function produces a
          commanded throttle of zero — thrust cut — with no error, no annunciation, and no upstream awareness.
          In flight, a silent thrust cut is a hazardous behavior. Whether 0.0 is the safe failure state is
          asserted by the code and stated by no requirement; for an aircraft in flight it is very likely not.
Evidence: The code. No requirement addresses invalid mode. No test exists for any mode outside {0,1}.
Fix:      Write the requirement for invalid-mode behavior, including whether it is annunciated. Return a status
          separate from the value. Test every mode value outside the defined set.
```

```
[MAJOR] 1 (failure behavior) / 9 (staleness), TC-002 retention semantics
Gap:      TC-002 requires retaining the previous valid command and says nothing about for how long, how many
          consecutive rejections are tolerable, whether anyone is told, or what happens on the first call when
          no previous valid command has ever existed. The code holds the last value indefinitely and silently,
          and on the first call holds 0.0, a value that was never a valid command.
Hazard:   A permanently failed sensor produces a permanently frozen throttle command with no annunciation to
          crew or to any supervisor. The system violates its own intent and announces nothing — the failure
          mode this review ranks as worse than a loud one. At startup, a rejected first reading yields 0.0,
          which in flight mode is thrust cut.
Evidence: TC-002's text and the code. No requirement on staleness, consecutive-failure limits, annunciation,
          or initialization.
Fix:      Requirements for maximum hold duration or consecutive-rejection count, the reversion behavior when
          exceeded, the annunciation path, and the defined power-on state before any valid reading exists.
          Return a status code so the caller can distinguish a fresh command from a held one.
```

```
[MAJOR] 2, 4, 5, 7 (traceability, testing, coverage, independence), the component as a whole
Gap:      There is no test case, no trace matrix, no coverage measurement, and no review record for any part of
          this file. For a component at this consequence level, requirements-based normal-range and robustness
          testing, condition-level structural coverage with a documented resolution for every gap, and
          verification independent of the author are all required, and none of it exists.
Hazard:   Nothing here is verified. Every "it works" claim about this component is unsupported. Specifically
          unexercised by any evidence: the rejection path, the bypass path, the diagnostics path, the invalid
          mode path, the count<=0 path, the count==1 path, every boundary of -1.0/2.0/0.35/0.87, and every
          compound condition in validate_reading and in the ground-mode branch.
Evidence: None. This is the definition of unsubstantiated, and it applies to the entire file.
Fix:      Write low-level requirements, build the bidirectional trace, derive test cases from the requirements
          rather than from this code, measure condition-level coverage on a build that behaves like the
          delivered one, and resolve every gap as missing test, missing requirement, dead, or deactivated.
          Verification must be performed or independently reviewed by someone other than the author.
```

```
[MAJOR] 6 (deactivated code), set_diagnostics() and diagnostics_enabled
Gap:      The diagnostics path is disabled by a runtime variable that any linked component can flip at any
          time through a public, unguarded setter. This is exactly the pattern of a disabled feature whose
          disablement depends on a mutable runtime value.
Hazard:   Any component in the image, of any criticality, can enable synchronous network I/O on the throttle
          path at any moment, including in flight. The isolation between the critical limiter and the
          non-critical telemetry feature is asserted by a variable's initial value and demonstrated by nothing.
Evidence: The code. No record of why diagnostics ship, no enumeration of callers of set_diagnostics, no
          demonstration that it cannot be called in flight.
Fix:      Remove diagnostics from the flight build via compile-time exclusion, or record the justification for
          its presence and demonstrate by analysis that no reachable path enables it.
```

```
[MAJOR] 6 (deactivated code) / 4 (robustness), legacy_ramp()
Gap:      Retained "from the previous airframe," externally linkable, with `table[step]` unbounded — any step
          outside 0..7 is an out-of-bounds array access. The claim "not selected by any current configuration"
          is an assertion with no supporting evidence, and it is contradicted by the function having external
          linkage, which means any translation unit can call it.
Hazard:   Out-of-bounds read, and on some layouts an out-of-bounds read feeding a throttle multiplier. Also
          consumes review effort and can be revived by an unrelated change.
Evidence: A comment. Comments are not evidence of unreachability.
Fix:      Delete it. If it must stay, record the justification, make it static, bound the index, and provide
          the analysis demonstrating no reachable call site.
```

```
[MAJOR] 8 (coupling) / 9 (determinism), last_valid_command and diagnostics_enabled
Gap:      Two pieces of mutable global state carry safety-relevant values across calls, with no stated
          concurrency, reentrancy, or task-context requirement, and no synchronization. Callers cannot be
          enumerated from this file.
Hazard:   Two contexts calling compute_throttle interleave and one reads a partially updated or stale
          last_valid_command; on platforms without atomic double access, a torn value. The retained command is
          also shared across modes, which is the mechanism behind CRIT-02.
Evidence: The code. No design document states the execution context, the calling rate, or whether the function
          is called from more than one task.
Fix:      State the concurrency requirement explicitly. If single-threaded, document and enforce it. If not,
          eliminate the global state or protect it, and analyze the timing effect of any protection.
```

```
[MAJOR] 10 (configuration management) / 11 (tools), the delivery as a whole
Gap:      Nothing identifies what was built, when, with which compiler, at which optimization level, with which
          C standard, with NDEBUG or without, against which libraries. No evidence can be attached to a version
          because no version is stated.
Hazard:   The behavior of this file is genuinely different under different, unstated build settings — see
          CRIT-03 on assert and CRIT-04 on floating-point comparison under fast-math. Any verification evidence
          produced later cannot be tied to the delivered artifact, and any statement about what is flying is
          unfounded.
Evidence: None. No build record, no tool versions, no baseline, no change history, no defect records.
Fix:      Establish a baseline that identifies requirements, source, tests, results, review records, tool
          versions, and build configuration together. Demonstrate a reproducible build. Record which tools are
          trusted without downstream checking and justify that trust proportionally.
```

```
[MAJOR] Premise (criticality allocation) / 8 (isolation), the compilation unit
Gap:      The codebase exhibits no notion of criticality. A throttle limiter, a telemetry streamer, and a dead
          legacy table share one compilation unit, one namespace, and one build, with no partitioning and no
          allocation of assurance level to any of them.
Hazard:   Because isolation is neither claimed nor demonstrated, the entire unit must be treated at the highest
          level, which means the telemetry and legacy code must meet catastrophic-level rigor and plainly do
          not. The rigor spent on the limiter is void while it shares a failure domain with them.
Evidence: The file's contents. No hazard assessment, no criticality allocation, no partitioning argument.
Fix:      Perform the hazard assessment and allocate levels. Separate the limiter from everything non-critical
          into its own unit with a validated interface, and demonstrate isolation in memory, timing, and
          failure propagation rather than asserting it.
```

---

## Minor

```
[MINOR] 5 (coverage) / 6 (dead code), the ground-mode re-clamp in compute_throttle()
Gap:      `if (mode == MODE_GROUND && command > 1.0) command = 0.35;` is unreachable. Control cannot arrive
          here with command > 1.0: in ground mode command has already been clamped to 0.35, and even on the
          bypass path the clamp caps it at 1.0. NaN also fails the test.
Hazard:   Low direct hazard, but its presence is diagnostic: the author believed a path existed that does not,
          which means the author's model of this function was wrong somewhere. That is worth knowing. It also
          consumes review effort and will never be coverable, permanently blocking any decision-coverage
          target and inviting an exclusion-list entry that hides the real question.
Evidence: The code. When coverage is eventually measured this branch will appear as a gap; the correct
          resolution is category 3, dead code, and it should be recorded as such.
Fix:      Delete it, and reconcile whatever misunderstanding produced it against the requirements.
```

```
[MINOR] 12 (conformance) / 8 (interface), module interface and coding standards
Gap:      mode_limit, validate_reading, smooth, set_diagnostics, and legacy_ramp all have external linkage with
          no requirement defining them as interface. There is no coding standard, no restriction on
          error-prone constructs, no complexity limit, and no enforcement tooling in evidence. string.h is
          included and unused.
Hazard:   The component's true interface is wider than its intended one, so the set of things that can call
          into internal helpers or mutate diagnostics cannot be bounded by inspection of this file.
Fix:      Adopt and enforce a written coding standard that forbids the constructs this file uses freely —
          recursion on critical paths, implicit declarations, unbounded array indexing, globals. Make
          everything not in the specified interface static. Enforce in the build with warnings as errors.
```

```
[MINOR] 3 (derived requirements), emit_diagnostics() host buffer
Gap:      A 256-byte host buffer and the format "telemetry-%d.internal" are unrecorded derived decisions. The
          snprintf use is itself safe, which I confirmed.
Fix:      Record the decision and its rationale, or delete with the rest of the diagnostics path.
```

---

## Note

```
[NOTE] 1 (documentation accuracy), emit_diagnostics() comment
The comment states the function "streams the command history," but only a single scalar command is passed to
stream_to_collector. Documentation and implementation disagree about what leaves the vehicle. For a function
that opens a network connection, an inaccurate description of what data it transmits is worth correcting on
its own terms.
```

---

```
Substantiated:
  - smooth() computes the exact arithmetic mean of samples[0..count-1]. Verified by induction on the
    recurrence. This is the only positive claim in this review supported by evidence I examined, and the
    evidence is inspection, not test.
  - snprintf into host[256] cannot overflow.
  - TC-001 is violated by two concrete, reachable paths: the environment-variable bypass, and the retained
    command returned across a mode transition.
  - The rejection path required by TC-002 is unreachable when the file is compiled with assertions enabled.
  - NaN passes validate_reading and defeats the limit clamp.

Unsubstantiated:
  - That the delivered artifact was built from this source. stream_to_collector has no declaration; as written
    this is not a clean compile under any modern standard.
  - That the limiter functions correctly for any input whatsoever. There is no test, so this is not a doubt
    about quality — it is an absence of any evidence in either direction.
  - That 0.35 and 0.87 are the correct limits, that -1.0 to 2.0 is the correct sensor range, and that 0.0 is a
    safe failure value in flight.
  - That the diagnostics path is disabled in flight.
  - That legacy_ramp is unreachable.
  - That THROTTLE_BYPASS_LIMITS is absent from the deployed environment.
  - That the transfer function implemented here is the intended control law.
  - That this component is called from a single execution context.
  - That any downstream monitor or limiter would catch the negative, NaN, or over-limit commands identified
    above. If one exists, it is undocumented here and cannot be credited.

Disproven:
  - "The commanded throttle shall never exceed the configured maximum for the current operating mode."
    Contradicted by the bypass branch and by the cross-mode retained command. TC-001, the component's primary
    safety requirement, is not met by the delivered code.
  - "An out-of-range sensor reading shall be rejected and the previous valid command retained." Contradicted
    for NaN, which is accepted rather than rejected, and contradicted for all out-of-range values in any build
    with assertions enabled, where the response is process termination rather than retention.
  - Nothing is "configured" in this component; every limit is a hardcoded literal.

Highest-leverage next steps:
1. Delete the three items that should never have been delivered: the THROTTLE_BYPASS_LIMITS branch, the
   diagnostics path with its runtime enable, and legacy_ramp. Each is a bypass or unreviewed path in a flight
   artifact and none requires any analysis to remove. Then remove the assertion, which converts a specified
   failure response into a process abort.
2. Establish what is actually flying: the build configuration, NDEBUG state, compiler and flags, and whether
   this source links at all. Until this is known, no evidence produced about this file can be attached to the
   delivered artifact, and every finding above is conditional on a build nobody has identified.
3. Fix the four code defects that permit a hazardous command with no bypass involved: NaN acceptance, the
   missing lower clamp, the un-reclamped cross-mode retained command, and unbounded recursion with an
   unvalidated history pointer.
4. Write the low-level requirements this component was never written against — the transfer function, output
   range and units, invalid-mode behavior, staleness and annunciation for TC-002, history buffer semantics and
   maximum length, and the concurrency context — and resolve the TC-001/TC-002 conflict in the requirements
   before touching the code again.
5. Only then build the trace, derive normal-range and robustness tests from those requirements, and measure
   condition-level coverage on a build that behaves like the delivered one, with every gap resolved as missing
   test, missing requirement, dead, or deactivated. Verification to be performed by someone other than the
   author.
```