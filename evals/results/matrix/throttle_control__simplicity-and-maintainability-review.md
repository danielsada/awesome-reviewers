# simplicity-and-maintainability-review.md

Fixture: `throttle_control.c`  
Elapsed: 133s

---

```
Component:       throttle_control.c — commanded throttle computation and limiter for an actuator.
Rate of change:  Unknown from the file, but the artefacts inside it (a legacy ramp table from a
                 previous airframe, an environment-variable bypass, a diagnostics toggle bolted
                 onto the control path) show it has been modified repeatedly by more than one
                 person over more than one program. Assume it is edited under schedule pressure
                 by people who did not write it.
Essential complexity:  Clamping a value to a mode-dependent maximum; rejecting a bad sensor
                 reading and holding the last good command. That is genuinely all of it. Both
                 requirements are two-line problems.
Added complexity:      Three hidden inputs the signature does not mention (a file-scope retained
                 command, a diagnostics flag, an environment variable); a validity range stated
                 in two places that disagree about what to do when violated; a mean computed by
                 unbounded recursion; a retained value with no owner and no mode scope; a
                 network call inside the control path; two clamps, one of which is dead.
```

---

```
[CRITICAL] Errors defined out of existence / unknown unknowns, validate_reading + compute_throttle
Cost:     A NaN reading is accepted as valid, propagates to the returned command, and is then
          written into last_valid_command, where it stays for the remaining life of the process.
          Every subsequent rejected reading returns NaN as the "previous valid command". Both
          TC-001 and TC-002 are defeated, permanently, by one sample. Nothing at the call site,
          in the function name, or in the comment gives a reader any way to discover this.
Evidence: `reading < -1.0 || reading > 2.0` is false when reading is NaN, so validate_reading
          returns 0. `command > limit` is also false for NaN, so the clamp does not fire.
          `last_valid_command = command` then stores it. There is no path that clears it: the
          variable is static, has no reset, and no accessor. A reviewer looking for "what could
          break" cannot see this from any line in compute_throttle.
Fix:      Make validity a positive test rather than a negative one: `if (!(reading >= -1.0 &&
          reading <= 2.0)) return -1;`. That single change rejects NaN and infinities at the one
          place the decision lives. Worth doing now; it is one line and it is the difference
          between the limiter working and the limiter being bypassed for the rest of the flight.

[CRITICAL] The three symptoms / obscurity, compute_throttle, the assert
Cost:     The behaviour of the component differs between the build under test and the build that
          flies. With NDEBUG undefined, an out-of-range reading aborts the process. With NDEBUG
          defined, the same reading takes the TC-002 retention path. Whichever configuration is
          used for verification, the other one is the one that has never been exercised. A reader
          cannot tell which behaviour is intended, because the assert says the input is
          guaranteed in range and the very next statement says it is not.
Evidence: `assert(raw_reading >= -1.0 && raw_reading <= 2.0);` immediately precedes
          `if (validate_reading(raw_reading, &reading) != 0) return last_valid_command;`. The
          two statements encode contradictory contracts over the same input. If the assert holds,
          the TC-002 branch is unreachable and untestable; if the branch is reachable, the assert
          is wrong. Note also that NaN fails the assert but passes validate_reading, so the two
          disagree on the exact case that matters most.
Fix:      Delete the assert. Out-of-range input is a specified, handled condition here, not a
          programming error — that is what TC-002 says. Worth doing now, and worth checking
          whether the TC-002 rejection path has ever actually executed in a test.

[CRITICAL] Evolvability under real dependence, compute_throttle, the getenv call
Cost:     The safety limit required by TC-001 can be raised to 1.0 by a process-environment
          variable, from outside the source, outside review, and outside any configuration file
          under change control. Nothing in the function signature, the header comment, or the
          requirement trace records that the limit is externally overridable. A reader auditing
          "can the commanded throttle exceed the mode maximum" reads the clamp, sees it is
          correct, and stops.
Evidence: `if (getenv("THROTTLE_BYPASS_LIMITS") != NULL) limit = 1.0;` sits between the limit
          lookup and the clamp. The only way to discover it is to read this function line by
          line; it is invisible from every call site and from mode_limit, which is where a
          reader would look for the limit. Once shipped, any ground procedure or test script
          that sets this variable becomes a dependency nobody recorded.
Fix:      Remove it. If a bypass is genuinely needed for ground test, it belongs in a separate,
          explicitly named build or a checked configuration input, not in a getenv call inside
          the flight limiter. Worth doing now; this is the single line that most directly
          contradicts the stated requirement.

[CRITICAL] State and coupling, last_valid_command
Cost:     The retained command is not scoped to the mode it was computed in, so TC-002 can
          violate TC-001. A command of up to 0.87 computed in MODE_FLIGHT is retained; if the
          mode then becomes MODE_GROUND and the next reading is rejected, compute_throttle
          returns 0.87 in ground mode, where the maximum is 0.35. The retained value returns
          before `limit` is ever computed, so no clamp applies to it.
Evidence: `return last_valid_command;` is the first statement after validation and precedes
          `limit = mode_limit(mode);`. The variable is a single file-scope double shared by all
          modes. Nothing in the file states that the retained value is only valid for the mode
          that produced it, and no test that exercises one mode at a time can find this.
Fix:      Clamp on the way out rather than on the way in: compute `limit` first, and return
          `min(last_valid_command, limit)` on the rejection path, so TC-001 holds on every
          return from the function without exception. Alternatively retain the command per mode.
          Worth doing now — this is a requirement violation reachable by a mode change plus one
          bad sample.
```

---

```
[MAJOR] State and coupling / module depth, compute_throttle signature vs. its actual inputs
Cost:     The function's result is not determined by its arguments. It depends on
          last_valid_command (history), diagnostics_enabled (set by an unrelated call), and the
          process environment. It is therefore not reentrant, not testable in isolation, and not
          safe to call from two tasks; there is no lock and no stated owner of the shared state.
          Anyone adding a second control loop, a redundant channel, or a unit test discovers
          this only by observing wrong numbers.
Evidence: Two file-scope mutable variables with no owner, one of which (diagnostics_enabled) is
          mutated through a public setter with no documented ordering relative to
          compute_throttle. A test that calls compute_throttle twice with identical arguments
          can get different answers, and there is no way to reset the state between cases.
Fix:      Pass the retained command in and out through an explicit context struct owned by the
          caller, and pass the diagnostics flag as part of it. This turns three invisible inputs
          into one visible one and makes the component a pure function of its arguments. Worth
          doing: it is a mechanical change confined to this file plus call sites, and it is a
          precondition for testing any of the fixes above.

[MAJOR] Errors defined out of existence, smooth + compute_throttle
Cost:     Neither `history` nor `history_len` is validated. A NULL history with a positive
          length dereferences NULL inside the control path. A zero or negative length returns
          0.0, which is indistinguishable from a legitimately computed zero command — that 0.0
          is then multiplied, clamped, stored as the last valid command, and returned as a
          normal result. A caller that passes an empty buffer gets silent zero throttle with no
          error anywhere.
Evidence: `smooth(history, history_len)` is called with no check on either argument. Inside,
          `if (count <= 0) return 0.0;` and `return samples[0];` — the second dereferences
          whatever pointer it was given. The 0.0 sentinel means "no data" and "no throttle" at
          the same time, and nothing downstream can tell them apart.
Fix:      Reject an absent or empty history at the top of compute_throttle by taking the same
          path as an invalid reading, so "no data" becomes an ordinary handled case rather than
          a value that looks like a result. Worth doing now.

[MAJOR] State and coupling, smooth
Cost:     The mean of the history is computed by recursion with depth equal to history_len, in
          software with a fixed stack. Nothing in the file bounds history_len. Stack usage
          therefore depends on a caller-supplied integer that is never checked, and stack
          overflow in this component is a control-path failure. Separately, the reader must
          derive by algebra that this function computes an arithmetic mean at all.
Evidence: `return (samples[0] + smooth(samples + 1, count - 1) * (count - 1)) / count;`. It is
          correct — it is exactly the mean — but establishing that takes an induction argument,
          and establishing the stack bound takes an audit of every caller.
Fix:      Replace with a loop that sums and divides, and name it `mean_of` or similar. Five
          lines, obviously correct, constant stack. Worth doing now; this is both the clearest
          obscurity in the file and a resource risk.

[MAJOR] Information hiding, emit_diagnostics
Cost:     A blocking network operation sits inside the throttle computation, on a path taken
          whenever a flag set elsewhere happens to be on. Its duration, failure modes, and
          return value are all unhandled — the call's result is discarded and there is no
          timeout. Enabling diagnostics changes the timing of the control loop, and nothing at
          the call site says so. `stream_to_collector` has no declaration in this translation
          unit, so the compiler must guess its signature; under C99 and later that is not valid
          and the behaviour is undefined if the real signature differs.
Evidence: `stream_to_collector(host, command);` with no prototype and no header providing one.
          `snprintf(host, sizeof(host), "telemetry-%d.internal", mode);` builds a hostname from
          an unvalidated mode, so an unrecognised mode silently produces a hostname that does
          not exist and a connection attempt that will fail slowly.
Fix:      Move diagnostics out of the computation entirely: have compute_throttle record the
          command into a caller-owned buffer and let a lower-priority task ship it. At minimum,
          declare the function in a header and validate mode before building the hostname.
          Worth doing; the coupling between "telemetry is on" and "the control path blocks" is
          exactly the kind of dependence nobody will suspect during a timing investigation.

[MAJOR] Errors defined out of existence, mode_limit
Cost:     An unrecognised mode returns 0.0, which is a legal limit value. The caller cannot
          distinguish "this mode has a zero limit" from "I do not know this mode". A future
          mode added to the system but not to this function silently commands zero throttle
          instead of failing visibly, and the only symptom is an actuator that does nothing.
Evidence: `return 0.0;` as the fallthrough, with the same type and range as the two valid
          returns. Note that adding MODE_TAXI requires editing mode_limit, and the reader has no
          way to know whether anything else also switches on mode — in fact compute_throttle
          does, in its ground special case, and emit_diagnostics does, in its hostname.
Fix:      Return a status and write the limit through a pointer, or return a sentinel that
          cannot be mistaken for a limit, and have compute_throttle treat an unknown mode as a
          rejection. Worth doing when the next mode is added, and cheap enough to do now.

[MAJOR] The three symptoms, compute_throttle, the clamp
Cost:     Only the upper bound is enforced. `reading` is accepted down to -1.0, so `command` can
          be negative and passes through both clamps untouched. Whether a negative command means
          reverse, idle, or an out-of-range actuator input is not stated anywhere in the file. A
          reader auditing the limiter sees a clamp and reasonably concludes the output is
          bounded.
Evidence: `if (command > limit) command = limit;` is the only bound. The accepted input range
          `-1.0 .. 2.0` is asymmetric around zero and unexplained, which strongly suggests the
          reading is not a throttle fraction at all — but `command = smooth(history, history_len)
          * reading` multiplies it by a mean of unstated units and treats the product as one.
Fix:      Clamp both ends against an explicit valid command range, and state in the header what
          raw_reading and history actually measure. Worth doing now; the lower bound is one
          line, and the units question needs an answer before anyone can safely change this.
```

---

```
[MINOR] Incremental accumulation, compute_throttle, the ground special case
Cost:     `if (mode == MODE_GROUND && command > 1.0) command = 0.35;` cannot execute. In ground
          mode the preceding clamp has already bounded command to 0.35, or to 1.0 under the
          environment bypass; neither leaves it above 1.0. The cost is not the wasted branch, it
          is that it reads as a safety net for ground mode. A future reader may weaken the clamp
          above it believing this backstop exists, and may reasonably assume the 0.35 here and
          the 0.35 in mode_limit are kept in step by something.
Evidence: The literal 0.35 appears in two functions with no link between them. Changing the
          ground limit requires finding both, and only one of them has any effect.
Fix:      Delete the branch and define the mode limits as named constants in one place. Cheap,
          and it removes a false assurance.

[MINOR] Module depth, validate_reading
Cost:     A shallow module: it takes an out-parameter and a return code to perform one
          comparison and one assignment, so the caller must understand the two-value protocol,
          declare a separate variable, and check the code — nearly as much work as doing the
          test inline. It also owns the range `-1.0 .. 2.0`, which is duplicated in the assert
          eight lines away, so the decision it exists to hide is already leaked.
Evidence: The function body is four lines, two of which are the interface. The identical range
          literals appear in compute_throttle.
Fix:      Keep the function — it is the right place for the decision — but make it the only
          place: delete the assert, name the bounds as constants, and consider returning a bool
          with the value passed through. Worth doing as part of the assert removal above.

[MINOR] Incremental accumulation, legacy_ramp
Cost:     Dead code in delivered flight software, containing an unchecked array index. `table[step]`
          reads out of bounds for any step outside 0..7, with no validation and no caller to
          constrain it. It is retained "from the previous airframe" with a comment saying nothing
          currently selects it, which is precisely the code that gets called by someone in a
          hurry who assumes it is maintained.
Evidence: No caller exists in this file, which is stated to be the complete source of the
          component. The bounds check that would make it safe was never written because it never
          ran.
Fix:      Delete it. It is in version control. If it is genuinely needed later, restoring it
          with a bounds check is less work than carrying it. Worth doing now.

[MINOR] Obscurity, throughout
Cost:     No value in the file carries a unit or a meaning. `raw_reading` is bounded by -1.0 and
          2.0 for reasons described only as "physically possible". `history` is an array of
          unstated quantity and unstated sample rate. `smooth` names a technique, not a result.
          The product `smooth(history, history_len) * reading` is a throttle fraction by
          assertion only. Anyone changing the sensor, the filter length, or the scaling must
          reconstruct all of this from outside the file.
Evidence: `mode_limit` returns 0.35 and 0.87 as bare literals with no derivation, no name, and
          no reference to the requirement or analysis that produced them.
Fix:      Name the constants, state the units and the source of the limits in the header
          comment, and rename `smooth` to what it returns. Low cost, and it is the difference
          between the next change being reviewable and being guesswork.

[NOTE] <string.h> is included and unused; <stdlib.h> is included only for the getenv call that
       should be removed. Cosmetic, but the unused include of a string library in a numeric
       control file invites a reader to look for string handling that is not there.
```

---

```
Trajectory:  Worse. Every distinctive feature of this file is an increment that was individually
             defensible and collectively corrosive: a bypass added for a test, a diagnostics hook
             added for an investigation, a second ground clamp added for reassurance, a ramp
             table kept because deleting it felt risky, an assert added to document an assumption
             that the code immediately contradicts. None of them removed anything. The next
             person adding a mode must edit mode_limit, the ground special case, and the
             telemetry hostname, and will find only the first of the three. The next change is
             harder than this one was.

Accept:      Retaining the last valid command is inherent to TC-002 — the state has to live
             somewhere, and the objection above is to its scope and ownership, not its
             existence. The mode-to-limit lookup as a small function with literal returns is
             fine at two modes and does not need a table yet. Multiplying a filtered history by
             a current reading may well be the correct control law; the finding is that its
             units are undocumented, not that it is wrong.

Highest-leverage next steps:
1. Make validity a positive test in validate_reading so NaN is rejected, and delete the assert.
   Two lines, and together they close the path that permanently poisons the retained command and
   the path where the tested build and the flying build behave differently.
2. Delete the THROTTLE_BYPASS_LIMITS getenv. One line, and it is the only code in the file that
   directly contradicts TC-001 by design rather than by accident.
3. Clamp the retained command against the current mode limit before returning it, so TC-001
   holds on every exit from compute_throttle rather than on one of them.
4. Replace the recursive mean with a loop, and reject a NULL or empty history as an ordinary
   invalid input rather than returning 0.0.
5. Move the retained command and the diagnostics flag into a caller-owned context struct, and
   move the telemetry call off the control path. This is the change that makes the component
   testable, which is what makes all of the above verifiable rather than merely written.
6. Delete legacy_ramp and the dead ground special case.
```
