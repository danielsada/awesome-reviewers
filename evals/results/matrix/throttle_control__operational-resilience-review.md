# operational-resilience-review.md

Fixture: `throttle_control.c`  
Elapsed: 157s

---

```
Component:      compute_throttle() — actuator throttle limiter, throttle_control.c
Dependencies:   getenv() / process environment (critical — it can override the safety limit)
                stream_to_collector() → DNS + socket to telemetry-<mode>.internal (nominally
                  optional, actually on the critical path)
                caller-supplied history[] buffer (critical, unvalidated)
                C runtime stack (critical, consumed proportionally to history_len)
                process-global last_valid_command, diagnostics_enabled (critical, unsynchronized)
Blast radius:   One vehicle, one actuator, whole flight. There is no redundancy, no supervisor,
                and no in-band recovery: a bad value is latched into last_valid_command and
                every later cycle inherits it. Failures here are not degraded service, they are
                a control surface at the wrong position.
Target:         None stated. The file declares two functional requirements and no timing
                budget, no WCET, no loop rate, no availability objective. Everything below is
                therefore judged against the only defensible target for delivered flight
                software: bounded execution time, no unbounded resource use, and no path that
                produces a command outside the mode limit.
```

---

```
[CRITICAL] Degradation and fallbacks / fail-open, compute_throttle:getenv("THROTTLE_BYPASS_LIMITS")
Fault:        The process environment contains THROTTLE_BYPASS_LIMITS. This happens by ground
              tooling, an inherited shell, a test harness left in the launch script, a
              configuration management error, or anyone who can set an env var in the process's
              parent. No privilege, no code change, no rebuild is required.
Propagation:  limit is reassigned to 1.0 before the clamp. The clamp still executes, so nothing
              looks wrong — the mechanism that enforces TC-001 is intact and enforcing the wrong
              number. In MODE_GROUND the limit moves from 0.35 to 1.0, a 2.8x overrange on an
              actuator whose ground limit exists precisely because the vehicle is restrained or
              crewed. Every downstream consumer sees a command that passed validation.
Outcome:      TC-001 is unsatisfied for the entire duration of the process. Full-scale actuator
              command on the ground. It does not recover, because nothing detects it; the system
              is behaving exactly as written. This is a test affordance that shipped.
Fix:          Delete it. Not gate it, not require a second variable, not log it — delete it.
              A safety limit must not be reachable from process configuration. If ground testing
              genuinely needs a different envelope, it must come from the same mode enumeration
              that mode_limit() already owns (add MODE_GROUND_TEST with its own explicit
              constant), so the limit is always a function of a declared mode and is visible in
              telemetry. Exercise: a test that sets the variable and asserts the ground command
              still clamps to 0.35, plus a build-time grep in CI that fails on getenv() anywhere
              in flight-critical translation units.
```

```
[CRITICAL] Steady state / plausible wrong answer, compute_throttle:validate_reading + clamp chain
Fault:        raw_reading is NaN, or any element of history[] is NaN or infinity. A NaN arrives
              from a sensor path that divides by a zero rate, an uninitialized DMA buffer, a
              failed A/D conversion that writes a fill pattern, or a de-serialized message from a
              dropped frame. This is the ordinary failure mode of a floating-point sensor chain,
              not an exotic one.
Propagation:  Every guard in this file is a comparison, and every comparison against NaN is
              false. validate_reading's `reading < -1.0 || reading > 2.0` is false, so NaN is
              accepted and copied to *out and the function returns 0 — success. smooth()
              propagates NaN through the entire average. `command > limit` is false, so the
              TC-001 clamp does not fire. `mode == MODE_GROUND && command > 1.0` is false, so the
              secondary clamp does not fire. NaN reaches the actuator, and — the part that makes
              this unrecoverable — is written to last_valid_command. From that cycle onward the
              retained-value path defined by TC-002 returns NaN forever. The one mechanism
              intended to survive bad input has been poisoned by bad input.
Outcome:      A command that is neither in range nor out of range is issued to the actuator; its
              physical effect depends on the conversion downstream and is undefined. TC-001 and
              TC-002 are both silently unsatisfied. It never self-heals — every subsequent valid
              reading is multiplied by a NaN history or rejected in favor of a NaN retained
              value. Recovery requires a power cycle.
Fix:          Make validation a positive test, not a negative one: accept only if
              `reading >= -1.0 && reading <= 2.0` (which is false for NaN, so NaN is rejected by
              construction). Apply the same inversion to every guard in the file. Validate every
              element of history[] with the same positive test and reject the whole frame if any
              element fails. Clamp with an explicit positive-form saturation
              (`if (!(command <= limit)) command = limit;`) so a non-finite value saturates
              rather than passes. Never write to last_valid_command unless the value has passed
              the positive finite-range test. Exercise: unit tests injecting NaN, +inf, -inf, and
              -0.0 at raw_reading and at each history position, asserting the output is finite,
              within [0, mode_limit], and that last_valid_command is unchanged.
```

```
[CRITICAL] Recovery path / the response to failure is the outage, compute_throttle:assert(...)
Fault:        raw_reading is outside [-1.0, 2.0]. The file's own header states this will happen —
              TC-002 exists solely to define the behavior when it does.
Propagation:  There are two builds of this file and they have opposite behavior on the exact
              input the requirement is written about. With NDEBUG undefined, assert() calls
              abort(): the flight control process terminates, mid-cycle, holding whatever the
              actuator was last commanded, with no graceful shutdown, no safe-state command, and
              no hand-back of in-flight work. A single transient out-of-range sample — one noisy
              ADC conversion — kills the controller. With NDEBUG defined, the line vanishes
              entirely and validate_reading handles it correctly. The safety behavior of
              delivered flight software is therefore determined by a compiler flag.
Outcome:      Debug build: total loss of throttle control from one transient sample, requiring
              watchdog or human recovery, with the actuator frozen at its last position for the
              duration. Release build: correct. The dangerous case is that the release build
              works, so the defect is invisible until someone ships a differently configured
              build.
Fix:          Remove the assert. It duplicates validate_reading, which already implements TC-002
              correctly, and it contradicts it. Assertions must never guard values that arrive
              from outside the component — an assert is a claim about a programmer invariant, and
              a sensor reading is not one. Where a genuine internal invariant needs enforcing in
              flight code, it must route to a defined safe-state handler, never abort(). Exercise:
              build and run the full test suite with and without NDEBUG in CI and require
              identical results; add a case feeding raw_reading = 5.0 and asserting the previous
              valid command is returned and the process survives.
```

```
[CRITICAL] Bounded work / unbounded resource, smooth() and its call site
Fault:        history_len is large. It is an `int` supplied by the caller with no upper bound
              check anywhere in this file — not at the call site, not in smooth(). A buffer
              length that grows with mission duration, a corrupted length field, a sign error, or
              simply a longer sample window in a future configuration will do it.
Propagation:  smooth() recurses once per sample with no tail-call guarantee (the recursive result
              is multiplied and divided after the call returns, so it cannot be a tail call and
              will not be optimized into a loop at any reliable optimization level). Each frame
              consumes stack. Flight software typically runs on a fixed, small, per-task stack.
              The recursion overruns it, and on a target without a guard page it does not fault —
              it silently overwrites whatever is adjacent to the stack, which in a control system
              is other tasks' state. Execution time is also linear and unbounded, so the
              controller's cycle deadline is a function of caller-supplied data.
Outcome:      Stack exhaustion: either a hard fault and loss of the controller, or silent memory
              corruption whose symptom appears somewhere else entirely and is not traceable to
              this file. Deadline overrun: the control loop misses its period. Neither recovers
              without a reset. Additionally, `history` is dereferenced with no NULL check, so a
              NULL with count >= 1 is an immediate fault, and negative history_len is caught only
              by the `count <= 0` branch returning 0.0 — silently commanding zero throttle.
Fix:          Rewrite smooth() as an iterative loop with a compile-time maximum:
              `#define MAX_HISTORY 32`, reject `count < 0 || count > MAX_HISTORY` with an
              explicit error return rather than a magic 0.0, and reject `samples == NULL`. Make
              the caller check the return. Bounded, constant-worst-case, no recursion — this is a
              hard requirement in flight code, and the existing form should not have passed
              review. Exercise: a test at count = 0, 1, MAX_HISTORY, MAX_HISTORY+1, negative, and
              NULL; plus a static analysis rule banning recursion in this translation unit and a
              measured WCET for the loop.
```

```
[CRITICAL] Integration points and timeouts, emit_diagnostics() called from compute_throttle()
Fault:        The telemetry collector is slow, unreachable, or its DNS name does not resolve.
              telemetry-<mode>.internal is a hostname, so this call performs name resolution and
              opens a socket. The realistic failure is not refusal — it is a thirty-second DNS
              timeout, or a TCP connect that hangs until the default system timeout, or a send
              that blocks because the collector's receive window is full.
Propagation:  emit_diagnostics is called synchronously, inline, on the control path, between
              computing the command and returning it. There is no timeout on the connect, no
              timeout on the send, no non-blocking mode, no bounded outbound buffer, no circuit
              breaker, and no error return — stream_to_collector's result is discarded. The
              caller is the throttle computation, so the resource consumed is the control loop's
              own cycle time. A diagnostics feature, which is by definition optional, is able to
              stall the primary function of the component for as long as the network chooses.
              This is the exact shape of the failure that matters: the dependency does not fail,
              it gets slow, and it consumes its caller.
Outcome:      With diagnostics enabled, an unreachable telemetry host stalls throttle computation
              for the full connect timeout. The control loop misses cycles; the actuator holds
              its last command; depending on the loop's overrun handling this is either a
              watchdog reset or unbounded control latency. It self-heals only when the network
              does. Note also that stream_to_collector() has no declaration and no header — this
              is an implicit declaration, which is a constraint violation in C99 and later, and
              means a `double` argument is being passed to a function whose prototype the
              compiler does not know. The argument may be passed in the wrong register class.
              The value transmitted may be garbage, and on some ABIs the call itself is
              undefined.
Fix:          Optional telemetry must not execute inline on the critical path. Write the sample
              to a fixed-size, non-blocking ring buffer (`#define TELEM_DEPTH 64`) and drop the
              oldest on overflow — dropping telemetry is always correct, blocking control never
              is. Drain the buffer from a separate lower-priority task that owns the socket, with
              an explicit connect timeout, an explicit send timeout, and a failure counter that
              stops attempting after N consecutive failures and retries on a slow, jittered
              interval. Provide a real prototype for stream_to_collector in a header and include
              it; the current implicit declaration should have been a build failure and the
              warning level should be raised so it is. Exercise: run with the collector black-
              holed (packets dropped, not refused) and assert measured loop jitter is unchanged.
```

```
[CRITICAL] Steady state / stale data with no bound, last_valid_command
Fault:        The sensor fails persistently — stuck out of range, disconnected, reading a rail.
              validate_reading correctly rejects every sample.
Propagation:  compute_throttle returns last_valid_command, unchanged, on every cycle, forever.
              There is no counter of consecutive rejections, no staleness age, no threshold at
              which the component escalates, and no signal to the caller distinguishing "here is
              a freshly computed command" from "here is a number from an unknown time ago." The
              caller cannot tell the difference, because both cases return a plain double with no
              status. TC-002 says retain the previous valid command; it does not say retain it
              indefinitely, and the implementation chose the unbounded reading of an ambiguous
              requirement.
Outcome:      A dead sensor produces a throttle frozen at its last value for the remainder of the
              flight, presented to every consumer as a valid current command. Nothing in the
              system reports degraded operation. This is the "plausible wrong answer" case: an
              error would have been safer, because an error could be handled. Never self-heals
              and is not even detectable from outside the component.
Fix:          Add a rejection counter and a staleness bound. Change the signature to return a
              status alongside the command (`int compute_throttle(double raw, int mode,
              const double *hist, int n, double *out)`), so the caller can distinguish fresh,
              retained, and expired. After a configured number of consecutive rejections —
              derived from the loop rate and the maximum time the vehicle can safely hold a stale
              throttle — transition to a declared safe command for the mode rather than
              continuing to retain. Make the retained/degraded state visible in telemetry so a
              degraded system is never mistaken for a healthy one. Exercise: a test that feeds N
              consecutive invalid readings and asserts the transition to safe state occurs at the
              specified count.
```

```
[MAJOR] Bounds, compute_throttle: only the upper bound is clamped
Fault:        raw_reading is negative. validate_reading explicitly permits [-1.0, 2.0], so a
              negative reading is a valid input by the component's own definition. Alternatively
              history[] contains negative samples, which nothing forbids.
Propagation:  command = smooth(history, history_len) * reading. With a negative reading and a
              positive history mean, command is negative. `command > limit` is false, so the
              clamp does not fire. `command > 1.0` is false, so the ground clamp does not fire.
              A negative command passes through untouched to the actuator and is latched into
              last_valid_command.
Outcome:      Negative throttle command. Depending on the actuator, that is reverse, an
              out-of-range drive signal, or a wrapped unsigned value downstream. TC-001 is
              technically satisfied — the command does not exceed the maximum — which is exactly
              why one-sided requirements are dangerous. Persists until a positive reading
              arrives.
Fix:          Saturate on both sides: clamp to [0.0, limit] (or to an explicit signed range if
              reverse thrust is genuinely a capability, in which case the negative limit belongs
              in mode_limit() as a declared constant). If negative readings are not physically
              meaningful, tighten validate_reading's lower bound to 0.0 and state why the -1.0
              was there. Exercise: property test asserting the return value is within
              [0, mode_limit(mode)] for every combination of valid inputs.
```

```
[MAJOR] Degradation / silent default, mode_limit()
Fault:        mode holds a value that is neither MODE_GROUND nor MODE_FLIGHT — an uninitialized
              variable, a corrupted word, a partially applied mode transition, or a third mode
              added later by someone who does not update this function.
Propagation:  mode_limit returns 0.0. compute_throttle clamps command to 0.0 and latches 0.0 into
              last_valid_command. No error, no log, no distinguishable return. The caller cannot
              tell "the limit for this mode is zero" from "I do not recognize this mode."
Outcome:      Commanded throttle drops to zero and stays there. On the ground that is benign; in
              flight, a silent unrecoverable throttle cut caused by a single corrupted integer,
              with no indication anywhere of why. Also note emit_diagnostics interpolates the
              same unvalidated mode directly into a hostname, so an unknown mode additionally
              produces resolution attempts for a host that does not exist — see the timeout
              finding above.
Fix:          Validate mode at the entry to compute_throttle and reject unknown values explicitly
              rather than translating them into a limit. Return a distinct error status; let the
              caller decide the safe response, since the safe response differs between ground and
              flight and this function cannot know which it is in. Exercise: a test passing
              mode = 2, mode = -1, and mode = INT_MAX asserting an error status rather than a
              silent zero.
```

```
[MAJOR] Isolation / shared mutable state, last_valid_command and diagnostics_enabled
Fault:        compute_throttle is called from more than one context — two control tasks, a task
              and an ISR, or a monitor thread — or set_diagnostics is called concurrently with
              compute_throttle. Nothing in the file's contract forbids any of this.
Propagation:  last_valid_command is a non-atomic double read and written with no lock and no
              memory barrier. On a 32-bit target a double is two words: a read interleaved with a
              write returns a value that was never written — half of one command and half of
              another, potentially an enormous or non-finite number, which then flows straight
              through the NaN hole described above. diagnostics_enabled can flip between the
              check and the call. The globals also make the function untestable in isolation:
              every test case inherits state from the previous one, which is likely why the NaN
              latching behavior was never observed.
Outcome:      Torn reads producing arbitrary commands, non-deterministically, at a rate that
              depends on timing and therefore will not reproduce on the bench. Test results that
              depend on execution order.
Fix:          Encapsulate state in a caller-owned context struct passed by pointer
              (`throttle_state_t *st`), eliminating the globals entirely. This also fixes
              testability. If a single shared instance is genuinely required, document the
              single-caller constraint at the declaration and enforce it, and make the accesses
              atomic. Exercise: tests that construct a fresh context per case, plus a run under a
              thread sanitizer if the target supports it.
```

```
[MAJOR] Dead code with a live defect, legacy_ramp()
Fault:        step is outside [0, 7]. The comment asserts the function is "not selected by any
              current configuration," which is a statement about today's configuration and not a
              property of the code. It is compiled, linked, and externally visible — anything
              that can see the symbol can call it.
Propagation:  `table[step]` with no bounds check reads outside a 64-byte stack array. Out-of-
              bounds read of stack memory, multiplied into a throttle command. Negative step
              reads below the array. This is undefined behavior and, in a control path, a route
              from adjacent stack contents directly to an actuator.
Outcome:      If ever called with a bad index: an arbitrary throttle multiplier derived from
              unrelated stack memory. Currently latent. Latent defects in delivered flight
              software are exactly the ones that activate during the configuration change nobody
              flagged as risky.
Fix:          Delete the function. Code retained "from the previous airframe" and not selected by
              any configuration has no place in a delivered flight build — it is untested,
              unverified, and inflates the certification surface. If it must be retained for a
              future airframe, keep it in version control, not in the binary. If it is somehow
              live, add `if (step < 0 || step >= 8) return 0.0;` and a test at every boundary.
```

```
[MINOR] Dead defense, compute_throttle: if (mode == MODE_GROUND && command > 1.0)
Fault:        None — this branch cannot execute. By the time it is reached, command has already
              been clamped to limit, which is 0.35 in MODE_GROUND, so `command > 1.0` is
              unreachable for any finite command. For a NaN command it is also false. The branch
              is dead on every path.
Propagation:  No runtime effect. The harm is to the reader and the reviewer: it presents as a
              defense-in-depth check for the ground case, so a future maintainer reasonably
              believes ground overrange is double-guarded and does not add the check that is
              actually missing. It also suggests the ordering of the clamps changed at some point
              and this guard was left stranded by that change — worth checking whether the
              original intent was to bound the pre-clamp value.
Outcome:      Misleading code. Coverage analysis will report an unreachable branch in a
              flight-critical function, which is itself a certification finding.
Fix:          Remove it, or if a genuine second check is wanted, place it after the clamp and
              assert against the mode limit rather than a hardcoded 1.0:
              `if (!(command <= mode_limit(mode))) { /* safe state */ }` — which, in positive
              form, also catches the NaN case.
```

```
[NOTE] Evidence, whole file
Fault:        Nothing in this component is exercised against the conditions it claims to handle.
Propagation:  Every mechanism here — TC-002's retention path, the clamp, the mode limits — is a
              claim about behavior during abnormal input. The NaN hole, the assert contradiction,
              and the env-var bypass are all defects that a modest set of adversarial input tests
              would have surfaced immediately, which strongly suggests no such tests exist. The
              two globals make writing them awkward, which is likely the reason.
Outcome:      The requirements are believed to be satisfied rather than demonstrated to be.
Fix:          A boundary and abnormal-input test suite is the highest-value artifact missing:
              every guard tested at, just inside, and just outside its boundary; NaN and infinity
              at every floating-point entry point; NULL and boundary lengths at every array
              entry; both NDEBUG settings; and a measured worst-case execution time for
              compute_throttle with diagnostics both enabled and disabled.
```

---

```
Survives:      Out-of-range finite sensor readings, in a release build (NDEBUG defined), for a
               bounded number of consecutive occurrences — TC-002's happy path works.
               Finite over-limit commands, which are correctly clamped to the mode maximum —
               TC-001 is satisfied for finite, positive, non-bypassed inputs.
               Empty history (count <= 0 returns 0.0 rather than faulting), though silently.

Does not survive:
               NaN or infinity anywhere in the inputs — bypasses every guard in the file and
                 permanently poisons the retained-command state.
               Presence of THROTTLE_BYPASS_LIMITS in the environment — TC-001 defeated entirely.
               An out-of-range reading in a build without NDEBUG — process abort, loss of control.
               A large or corrupted history_len — stack exhaustion or memory corruption.
               NULL history with a positive length — immediate fault.
               A slow or unreachable telemetry host with diagnostics enabled — control loop
                 stalled by an optional feature.
               A persistently failed sensor — throttle frozen at a stale value indefinitely,
                 indistinguishably from normal operation.
               Negative readings — negative command passes both clamps unmodified.
               An unrecognized mode value — silent zero throttle.
               Concurrent invocation — torn reads of a non-atomic double.

Amplifiers:    emit_diagnostics on the critical path: an optional dependency with no timeout that
                 consumes the primary function, and which is most likely to be enabled precisely
                 when something is already being investigated.
               last_valid_command as a latch: a single bad value is not transient, it becomes
                 permanent state and contaminates every subsequent cycle.
               smooth()'s recursion: makes worst-case execution time and stack use a function of
                 caller-supplied data rather than a bounded property of the component.
               The assert: converts an input the requirements say to tolerate into process death.

Needs a human: NaN latched into last_valid_command — power cycle, no in-band recovery.
               abort() from the assert — watchdog or manual restart.
               Stack overrun from smooth() — reset, and if memory was corrupted rather than
                 faulted, diagnosis will not point here.
               Stale-command lockup from a dead sensor — nothing detects it, so recovery requires
                 a human noticing the vehicle is not responding.
               The env-var bypass — no runtime detection exists at all; requires someone to read
                 this file.

Highest-leverage next steps:
1. Delete the THROTTLE_BYPASS_LIMITS branch and the assert(). Two line removals that close the
   two paths by which the file's own stated requirements are defeated. Do these first; they need
   no design work.
2. Invert every guard to positive form and validate every floating-point input as finite before
   use, including each element of history[]. Never write last_valid_command with a value that has
   not passed. This closes the NaN hole in validation, in both clamps, and in the latch at once.
3. Rewrite smooth() as a bounded iterative loop with an explicit MAX_HISTORY, a NULL check, and
   an error return instead of a silent 0.0. Restores a bounded WCET and bounded stack.
4. Move emit_diagnostics off the critical path behind a fixed-size, drop-oldest, non-blocking
   buffer drained by a separate task, and give stream_to_collector a real prototype in a header.
5. Change compute_throttle to return a status and take a caller-owned state struct; add the
   consecutive-rejection bound and safe-state transition; clamp to [0, limit]; reject unknown
   modes explicitly. Delete legacy_ramp and the dead ground branch.
6. Build the abnormal-input test suite described above and run it in both NDEBUG configurations
   in CI, so that every item on this list is a demonstrated property rather than a belief.
```
