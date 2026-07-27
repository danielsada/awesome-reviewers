# correctness-properties-review.md

Fixture: `throttle_control.c`  
Elapsed: 270s

---

# Correctness Properties Review — `throttle_control.c`

```
State variables:
  last_valid_command : double, file-static, module-global. Meaning: "the last command
      the system committed." Written unconditionally at the tail of compute_throttle();
      read on the TC-002 rejection path. Zero-initialized at load. NOT persisted.
      Carries no record of which mode it was computed under.
  diagnostics_enabled : int, file-static. Written by set_diagnostics() from an unknown
      actor at an unknown time; read mid-computation by compute_throttle().
  reading, limit, command : automatic, per-invocation. `reading` is left
      INDETERMINATE on the validate-fail path.
  history[0..history_len-1] : caller-owned buffer. Read by smooth(). Never validated.
      Aliasing, lifetime, and NaN-freedom are all caller obligations, unstated.
  mode : caller-supplied int, domain nominally {0,1}, actual domain all of int.
  table[8] : automatic in legacy_ramp; indexed by caller-supplied `step`, unvalidated.
  host[256] : automatic in emit_diagnostics.

Implicit / environmental state (the state people forget):
  NDEBUG : compile-time. Selects between two DIFFERENT state machines (see C2).
  THROTTLE_BYPASS_LIMITS : process environment, mutable by any thread via setenv/putenv,
      inherited from whatever launched the process. Read every control cycle.
  Call-stack depth : consumed linearly by smooth(); bounded only by history_len.
  Collector socket / network : opened inside the control path by stream_to_collector();
      connection state, blocking behaviour, and timeout are all unknown and undeclared.
  Process lifetime : last_valid_command's meaning depends on "have we restarted?", a
      state variable the code does not have.

Type invariant (what SHOULD be unrepresentable):
  mode ∈ {MODE_GROUND, MODE_FLIGHT} — not enforced; any int is accepted.
  command ∈ [0.0, mode_limit(mode)] — only the upper half is enforced, and only on one
      of the two return paths.
  last_valid_command must be a value that was legal for the CURRENT mode — the type
      cannot express this, because mode is not stored alongside it.
  reading ∈ [-1.0, 2.0] ∪ {NaN} — NaN is representable and passes validation.

Invariants:
  I1. (TC-001) Every value returned by compute_throttle() is <= mode_limit(mode) for the
      mode passed in that call. Established: the `command > limit` clamp. Restored:
      nowhere on the rejection path.
  I2. Every value returned is >= 0.0. Established: nowhere.
  I3. Every value returned is a finite real number (not NaN, not infinity).
      Established: nowhere; validate_reading's range test is NaN-blind.
  I4. (TC-002) An out-of-range reading causes the previous valid command to be returned
      and the committed state to be unchanged. Established: validate_reading + early
      return. Pre-empted by the assert() above it.
  I5. last_valid_command always holds a command that was legal under the mode in force
      at the moment it is next read. Established: nowhere.
  I6. last_valid_command is read and written atomically. Established: nowhere. A double
      store is not atomic on 32-bit targets.
  I7. Array accesses are in bounds: table[step], samples[0]. Established: for table[],
      only by a comment.
  I8. compute_throttle() has no unbounded side effects and no I/O in the control path.
      Violated by construction.

Liveness:
  L1. compute_throttle() returns within a bounded, known time on every path.
  L2. A persistently failing sensor is eventually surfaced to an operator; the system
      does not hold a stale command indefinitely and silently.
  L3. Stack usage is bounded by a constant independent of caller input.
  L4. After a restart, the system converges to a correct command without a discontinuity.

Transitions:
  T1.  compute_throttle(valid reading) — commits last_valid_command, returns clamped cmd.
  T2.  compute_throttle(out-of-range reading) — returns stored value, no commit.
  T3.  compute_throttle(NaN reading, or history containing NaN/inf) — see C3.
  T4.  set_diagnostics(1) — arms blocking network I/O inside T1.
  T5.  mode changes between calls (weight-on-wheels, mode command, mode fault).
  T6.  Build with assertions enabled / disabled — swaps the state machine.
  T7.  Environment contains THROTTLE_BYPASS_LIMITS (set by launcher, test harness,
       inherited shell, or another thread calling setenv concurrently).
  T8.  Two invocations interleave (two threads, ISR pre-emption, reentrant call).
  T9.  Process crashes / is watchdogged / is restarted between two calls.
  T10. stream_to_collector() blocks forever, or aborts, or corrupts the stack via its
       missing prototype.
  T11. Caller passes history=NULL with history_len>0, or a very large history_len.
  T12. Caller passes mode ∉ {0,1} (uninitialized, corrupted, or a future mode).
```

---

```
[CRITICAL] I1 (TC-001) violated via the TC-002 path, compute_throttle:80 (`return last_valid_command;`)
Property: every value returned by compute_throttle(r, mode, ...) is <= mode_limit(mode),
          for the mode supplied in THAT call.
Trace:
  Initial: last_valid_command = 0.0, vehicle in MODE_FLIGHT.
  1. compute_throttle(1.0, MODE_FLIGHT, history mean 1.0): command = 1.0, clamped to
     0.87, last_valid_command = 0.87. Returns 0.87. Legal.
  2. Vehicle transitions to MODE_GROUND (touchdown / weight-on-wheels). No code in this
     module observes the transition; last_valid_command is untouched.
  3. compute_throttle(5.0, MODE_GROUND, ...): validate_reading returns -1, function
     returns last_valid_command = 0.87.
  Violated: I1. mode_limit(MODE_GROUND) = 0.35 and the returned command is 0.87 —
     2.5x the ground maximum, delivered on the ground.
Impact:  The requirement the file exists to satisfy is not satisfied. The rejection path
         is the ONLY return that never passes through the clamp. Nothing detects it: the
         return value is a bare double with no status, no log, no metric. The same trace
         with mode ∉ {0,1} is worse — mode_limit returns 0.0 and the function returns
         0.87 against a limit of zero.
Fix:     The retained state is under-typed. Either store the pair (command, mode) and
         return the stored command only when the mode matches, or — simpler and
         structurally correct — route BOTH exits through one clamp:
           command = (validate ? last_valid_command : computed);
           if (command > limit) command = limit;
           if (command < 0.0) command = 0.0;
         with the limit computed before the branch. Regression test: assert that for
         every (mode, reading) pair including the reject path, the return is within
         [0, mode_limit(mode)] — a property test over the full input cross-product, not
         an example test.
```

```
[CRITICAL] I4 (TC-002) violated by the assertion that guards it, compute_throttle:74
Property: an out-of-range sensor reading is rejected and the previous valid command
          retained — i.e. the function returns.
Trace:
  Initial: binary built without NDEBUG (assertions live). last_valid_command = 0.40,
           MODE_FLIGHT.
  1. Sensor returns 2.7 (out of range — exactly the case TC-002 names).
  2. assert(raw_reading >= -1.0 && raw_reading <= 2.0) fails.
  3. abort() raises SIGABRT. The process dies. No command is returned at all.
  Violated: I4, and L1 with it. The mandated behaviour is "retain"; the actual behaviour
     is "terminate the flight software."
Impact:  Two different programs ship from one source file. With NDEBUG the reject path
         runs; without it, the reject path in validate_reading is DEAD CODE and can
         never be exercised — so any test suite built with assertions on has zero
         coverage of TC-002's implementation while appearing to test it. Which program
         is in the vehicle depends on a build flag, not on the source.
         Secondarily: the bounds -1.0/2.0 are duplicated between the assert and
         validate_reading with no single source of truth; the next range change will
         update one of them.
Fix:     Delete the assert. A precondition assertion and a runtime rejection of the same
         condition are contradictory specifications: either the caller may pass an
         out-of-range value (then it is not a precondition) or it may not (then TC-002
         is unimplementable). TC-002 says it may. If a debug-time signal is wanted, log
         and count the rejection — do not abort. Test: build the suite both with and
         without NDEBUG and require identical observable behaviour.
```

```
[CRITICAL] I3 — NaN defeats both the validator and the limiter, validate_reading:36 and compute_throttle:88
Property: the value handed to the actuator is a finite number within [0, limit].
Trace A (NaN reading):
  Initial: last_valid_command = 0.20.
  1. Upstream conversion produces NaN (0.0/0.0, uninitialized read, failed ADC).
  2. validate_reading(NaN): `NaN < -1.0` is false, `NaN > 2.0` is false. Both IEEE-754
     comparisons with NaN are false. Returns 0 — ACCEPTED as valid.
  3. command = smooth(...) * NaN = NaN.
  4. `if (command > limit)` is false for NaN. No clamp applied.
  5. `if (mode == MODE_GROUND && command > 1.0)` — also false. No clamp.
  6. last_valid_command = NaN. Returns NaN to the actuator.
  7. Next call, reading out of range: returns NaN again. And again, indefinitely.
  Violated: I3, and I1 vacuously — the limit check silently no-ops on the exact input
     class where limiting matters most.
Trace B (NaN from history, no bad reading required):
  1. history = {+INFINITY, 1.0}, raw_reading = 0.0 — a perfectly in-range reading.
  2. smooth returns +inf; command = inf * 0.0 = NaN. Same outcome as A from step 4.
     Note validate_reading is never applied to history samples at all, though they are
     sensor readings subject to TC-002 by any honest reading of the requirement.
Impact:  A non-number reaches the actuator, and the poisoned value latches into the
         retained state where it is served on every subsequent rejection. Nothing
         detects it: NaN compares false against every threshold, so every downstream
         range check will also pass it. In a non-NDEBUG build the assert catches NaN by
         accident (both comparisons false) and aborts instead — again, two programs.
Fix:     Make the validator a whitelist, not a blacklist: `if (!(reading >= -1.0 &&
         reading <= 2.0)) return -1;` — the negated-conjunction form rejects NaN by
         construction. Apply the same validation to every history sample before use, or
         reject the whole window. Add a final `if (!(command >= 0.0 && command <=
         limit)) command = SAFE_DEFAULT;` as a checked backstop. Test: explicit NaN and
         ±inf cases for reading and for each history position.
```

```
[CRITICAL] I1 has a runtime off-switch, compute_throttle:84 (`getenv("THROTTLE_BYPASS_LIMITS")`)
Property: the mode limit is enforced on every invocation, unconditionally.
Trace:
  Initial: MODE_GROUND, limit 0.35. Process environment contains
           THROTTLE_BYPASS_LIMITS=<anything, including the empty string>.
  1. compute_throttle(2.0, MODE_GROUND, history mean 1.0).
  2. limit = 0.35, then immediately overwritten with 1.0 because getenv returned
     non-NULL. Note the value is not inspected — "0", "false", and "" all enable it.
  3. command = 2.0, clamped to 1.0.
  Violated: I1. Ground throttle 1.0 against a specified maximum of 0.35.
Concurrent variant (T8 + T7): getenv is not thread-safe against setenv/putenv. Any
  thread modifying the environment concurrently can make getenv return a dangling
  pointer into a reallocated environ block — undefined behaviour inside the control loop.
Impact:  A safety requirement is disableable by a string in the process environment,
         inherited from whatever launched the binary, with no audit, no log, no
         attestation, and no indication in the return value. This is not a bug in the
         limiter; it is a deliberate bypass of the limiter that shipped. It is also
         evaluated on every control cycle, making a linear scan of environ part of the
         real-time path.
Fix:     Delete it. If a test bypass is genuinely needed, it must be a compile-time
         option excluded from the flight build by the build system, guarded by #error
         when combined with the flight configuration — never a runtime environment read.
         Test: a build-configuration test asserting the symbol is absent from the flight
         binary.
```

```
[CRITICAL] I5, I6 — unsynchronized, non-atomic global state, `last_valid_command`:17
Property: last_valid_command is read and written as an indivisible unit, and a reader
          observes a value some writer actually wrote.
Trace (torn read, 32-bit target — typical flight hardware):
  Initial: last_valid_command = 0.0 (bits 0x0000000000000000).
  1. Thread A (flight control loop) begins storing 0.87 = 0x3FEBD70A3D70A3D7.
     It writes the low word: state is 0x000000003D70A3D7 — a denormal, ~1e-315.
  2. Thread B (a redundant lane, a telemetry task, or an ISR) takes T2 on an
     out-of-range reading and reads last_valid_command: it observes 1e-315.
  3. Thread A completes the high word.
  Violated: I6. Thread B returned a value that was never a valid command. With the
     words reversed, or with different operands, the observable torn value can equally
     be a large number or NaN — the intermediate bit pattern is unconstrained.
Trace (lost/leaked update, even with atomic doubles):
  1. Lane A computes 0.30 in MODE_GROUND, is pre-empted just before its store.
  2. Lane B computes 0.87 in MODE_FLIGHT and stores it.
  3. Lane A stores 0.30. B's committed state is destroyed; a later rejection in
     MODE_FLIGHT returns 0.30 — a 66% unexplained throttle drop.
  Violated: I5.
Impact:  Silent, non-reproducible, schedule-dependent wrong commands. Nothing detects
         it. Note there is no documentation anywhere in this file stating that
         compute_throttle is single-threaded and non-reentrant — so the property is not
         even at "documented" strength; it is assumed.
Fix:     Preferred: remove the mutable global entirely. Pass a caller-owned context
         struct { double command; int mode; unsigned long seq; } * so the state's
         ownership and lifetime are structural and the function becomes pure and
         testable. If the global must stay, it needs a documented single-caller
         contract enforced by the build (one caller, verified) or a proper lock/atomic
         with the mode carried alongside. Test: a deterministic-scheduler interleaving
         test over two callers on the two return paths.
```

```
[MAJOR] L3, I7 — unbounded recursion and no null check, smooth:47
Property: stack consumption is bounded by a constant, and every dereference is valid.
Trace:
  1. Caller passes history_len = 100000 (corrupted length field, oversized ring buffer,
     or simply a long window). smooth recurses 100000 frames deep; it is not
     tail-recursive (the result is multiplied and divided after the call returns), so no
     compiler is obliged to eliminate the frames.
  Violated: L3. Stack overflow inside the control loop. On a system without a guard
     page this silently corrupts adjacent memory rather than faulting.
  2. Separately: history = NULL with history_len = 1 reaches `return samples[0]` and
     dereferences NULL. `count <= 0` is the only guard, and it does not cover this.
Impact:  Crash or memory corruption driven by a caller-supplied integer. The recursion
         also makes worst-case execution time a function of untrusted input, which is
         disqualifying for a hard-real-time control path independent of the overflow.
Fix:     Rewrite as a loop with an explicit MAX_HISTORY bound, reject count > MAX and
         samples == NULL, and return a status rather than an in-band 0.0. Test: assert
         bounded stack/WCET for the maximum accepted count and rejection above it.
```

```
[MAJOR] I8, L1 — blocking network I/O and an undeclared function in the control path, emit_diagnostics:63
Property: compute_throttle completes in bounded time and performs no I/O.
Trace:
  1. An operator calls set_diagnostics(1) — from any context, at any time, with no
     synchronization against an in-flight compute_throttle.
  2. The next compute_throttle reaches emit_diagnostics, which "opens a socket and
     streams the command history" to telemetry-1.internal.
  3. The collector is unreachable / the DNS resolver hangs / the TCP connect is in
     SYN-SENT. The call blocks for the OS default connect timeout — minutes — or
     forever.
  Violated: L1. The throttle control loop is stalled on a name lookup. Note also the
     ordering: the I/O happens BEFORE `last_valid_command = command`, so if the call
     aborts or the task is watchdogged here, the commit never occurs and the retained
     state silently reverts to the previous cycle's value.
Separately, and independently serious: `stream_to_collector` is declared nowhere in this
  file and no header providing it is included. Under C99 and later this is a constraint
  violation; where it compiles at all, the compiler must guess the signature. If the
  real function does not take (char*, double) — or returns non-int — the call has
  undefined behaviour: wrong argument registers, corrupted stack, garbage streamed.
  This is a missing prototype in a delivered flight binary.
Also: `mode` is interpolated into the hostname unvalidated, so T12 produces requests for
  hosts like "telemetry--1.internal".
Impact:  Unbounded stall of a control loop, plus an ABI-unsafe call.
Fix:     Remove I/O from the control path entirely: write the sample to a bounded,
         lock-free ring buffer and let a separate low-priority task drain it, dropping
         on overflow. Declare stream_to_collector in a header and include it; enable
         -Werror=implicit-function-declaration -Werror=missing-prototypes in the build.
         Test: a build-flag test, and a WCET test with the collector black-holed.
```

```
[MAJOR] I2 — no lower bound on the command, compute_throttle:88-98
Property: the returned command is >= 0.0.
Trace:
  Initial: MODE_FLIGHT. history mean = 0.5 (legal). 
  1. raw_reading = -1.0 — accepted, since validate_reading's range is [-1.0, 2.0].
  2. command = 0.5 * -1.0 = -0.5.
  3. `command > limit` (-0.5 > 0.87) is false — no clamp. The ground clamp is also
     false. Returns -0.5.
  Violated: I2. A negative throttle is commanded. Whether that is reverse thrust, an
     actuator wrap-around, or a rejected command depends on hardware this file cannot
     see — but the module's own limiter has no opinion about it at all.
Impact:  Half the specified command envelope is unguarded. The asymmetry is invisible
         because TC-001 mentions only a maximum, and the code implements exactly and
         only the sentence in the requirement rather than the property the requirement
         is a partial statement of. Combined with T12 (unknown mode → limit 0.0), the
         function will happily return arbitrarily negative values against a zero limit.
Fix:     Clamp both ends against an explicit [min, max] per mode, and make mode_limit
         return a status for unrecognized modes rather than a magic 0.0 that is
         indistinguishable from a legitimate zero limit. Test: property test asserting
         the output is in range for the full input cross-product.
```

```
[MAJOR] L2 — rejection is silent and unbounded in duration, compute_throttle:79-81
Property: a persistently failing sensor is eventually surfaced, and a stale command is
          not held indefinitely.
Trace:
  Initial: last_valid_command = 0.87, MODE_FLIGHT.
  1. The sensor fails hard and returns 99.0 on every cycle, forever.
  2. Every call takes T2 and returns 0.87. No counter is incremented, no log emitted, no
     status returned, no staleness timer started.
  3. This continues for the rest of the flight.
  Violated: L2. The system holds a fixed throttle indefinitely on the strength of a
     reading that stopped being true at step 1, and it looks exactly like nominal
     operation from outside.
Impact:  The distinguishing feature of a dangerous defect — silent and persistent. Also
         note the degenerate initial case: if the FIRST reading is invalid, the function
         returns 0.0, which is "previous valid command" only by the accident of static
         zero-initialization. There is no "never initialized" state.
Fix:     Return a status code alongside the command (or via an out-parameter), count
         consecutive rejections, and define the behaviour when the count exceeds a
         threshold (degrade to a safe command, fail over to a redundant sensor, alarm).
         Represent "no valid command yet" explicitly rather than as 0.0. Test: assert a
         rejection counter and a mode transition after N consecutive rejects.
```

```
[MAJOR] L4 — retained state does not survive restart, `last_valid_command`:17
Property: after a restart, the retained command is the one in force before the restart.
Trace:
  Initial: MODE_FLIGHT, last_valid_command = 0.87, actuator at 0.87.
  1. The process is watchdogged and restarted (or crashes at T10 above).
  2. Statics are zero-initialized: last_valid_command = 0.0.
  3. The first post-restart reading is out of range (plausible — the sensor path is also
     re-initializing). The function returns 0.0.
  Violated: L4. A full throttle chop in flight, presented as a valid command.
Impact:  A restart is a transition this module does not model. Its only state is
         volatile, and the reset value 0.0 is a legal-looking command rather than a
         detectable "unknown".
Fix:     Either persist (command, mode, timestamp) to non-volatile storage on commit and
         validate staleness on load, or represent the uninitialized state distinctly and
         require the caller to seed it during initialization. Test: kill-and-restart
         test asserting the first post-restart command is either the retained value or an
         explicit "not initialized" status — never a silent 0.0.
```

```
[MAJOR] I7 — out-of-bounds read reachable through an exported symbol, legacy_ramp:110
Property: table[step] is accessed only for step ∈ [0,7].
Trace:
  1. Any translation unit links against legacy_ramp — it is external, and its guard is
     the comment "Not selected by any current configuration."
  2. legacy_ramp(0.5, 8) reads one double past the end of a stack array and multiplies
     the command by whatever was there.
  Violated: I7. Out-of-bounds read; the garbage becomes a throttle multiplier.
Impact:  The enforcement mechanism here is a comment about the current configuration —
         the weakest category. "Not selected by any current configuration" is a claim
         about a file this reviewer cannot see, is invalidated by any future config
         change, and is not checkable from the code. Dead code that is linkable is not
         dead.
Fix:     Delete it — it is retained from a different airframe and has no caller. If it
         must stay, bound-check step and make it static. Test: a link-map assertion that
         the symbol is absent from the flight binary.
```

```
[MINOR] Unreachable clamp encodes a false belief, compute_throttle:94
Property: the ground-specific clamp is reachable.
Reason it is dead: by line 94, command <= limit for all non-NaN command. limit is at
  most 0.35 in MODE_GROUND (or 1.0 under the bypass), so `command > 1.0` is false in
  every reachable non-NaN state; for NaN it is also false. The branch can never execute.
Impact:  Harmless today, but it is evidence that the author did not believe the first
         clamp covered ground mode — and it silently sets 0.35 rather than the limit,
         so if the preceding clamp is ever changed this becomes a second, divergent
         source of truth for the ground maximum. It also inflates apparent coverage of
         the ground path in any structural-coverage metric.
Fix:     Delete, or convert to an assertion/checked backstop that fails loudly rather
         than silently substituting a hardcoded constant.
```

```
[MINOR] Empty history is indistinguishable from a commanded zero, smooth:44 / compute_throttle:88
Property: "no data available" and "the correct command is zero" are distinguishable.
Trace: history_len = 0 (ring buffer not yet filled, or a startup transient) →
  smooth returns 0.0 → command = 0.0 regardless of a perfectly good reading → committed
  to last_valid_command and returned.
Impact:  An in-band error value in the numeric domain of the result. Startup and
         buffer-underrun conditions produce a legitimate-looking zero command with no
         signal.
Fix:     Return a status from smooth; require history_len >= some minimum before
         producing a command at all.
```

```
[MINOR] Clamp target is a decimal literal, mode_limit:22-27
Property: the returned command does not exceed the specified maximum.
Reason for the caveat: 0.87 and 0.35 are not exactly representable in binary64. The
  compiler substitutes the nearest double, which may lie fractionally ABOVE the
  specified decimal value. `command = limit` then yields a command one ULP above the
  number the requirement names. Whether that matters depends on the actuator's
  resolution and on how strictly "never exceed" is read — but in flight software the
  question should be answered in writing, not left implicit.
Fix:     Document the representation and, if TC-001 is to be read strictly, choose
         limit constants that are exactly representable or round-down at the clamp.
```

```
[MINOR] Helpers are externally linkable with no prototypes, mode_limit / validate_reading / smooth / legacy_ramp
Property: the module's interface is the set of functions intended to be its interface.
Impact:  Four of six functions have external linkage; only the two variables are static.
         No header is included that declares them, so every caller is free to invent a
         signature, and the compiler cannot check a single call site. The abstraction the
         file presents ("a throttle limiter") is not the abstraction it exports.
Fix:     Make everything not in the public interface static; declare the rest in a header
         that this file includes, so declaration and definition are checked against each
         other.
```

```
[NOTE] validate_reading's documentation overstates what it implements, validate_reading:31
Property: "Implements TC-002."
It implements the detection half. The retention half lives in compute_throttle, and is
pre-empted entirely by the assert above it (C2). The comment invites a reader to verify
TC-002 by inspecting this function, where the actual defect is not.
Fix: state the split explicitly, or move the whole requirement into one place.
```

---

```
Properties verified:

P1. smooth() computes the exact arithmetic mean of samples[0..count-1] for count >= 1.
    Reason it holds: by induction. Base count==1 returns s0. For count==n, the recursive
    call returns the mean of the n-1 element tail; multiplying by (n-1) exactly undoes
    that call's divisor and recovers the tail's SUM, so the numerator is
    s0 + sum(tail) = sum(all) and the divisor is n. The multiplier and the recursive
    divisor are a matched pair. This is precisely the kind of correctness that the next
    change will break — anyone converting this to a weighted or exponential average, or
    "simplifying" the (count-1) factor, silently changes the result with no test to
    catch it. It is unwritten and untested. (Floating-point rounding differs from a
    naive sum/n but is not a correctness defect.)

P2. snprintf into host[256] cannot overflow. Reason: "telemetry-" (10) + at most 11
    characters for a 32-bit int including sign + ".internal" (9) + NUL = 31 bytes, well
    under 256; and snprintf truncates rather than overflows regardless of the format
    result. This holds structurally, not by accident. It is the one bound in the file
    that is genuinely safe.

P3. The upper clamp is exact for all non-NaN inputs. Reason: IEEE-754 comparison of two
    finite doubles is exact, and the assignment `command = limit` cannot produce a value
    above limit. The clamp's only failure mode is inputs it does not compare against —
    NaN (C3) and the path that skips it (C1).

P4. validate_reading never writes through `out` on the reject path, so `reading` remains
    indeterminate. Reason it is currently safe: compute_throttle returns immediately on
    -1 and never reads `reading` afterward. This holds only by control-flow adjacency;
    inserting any statement between the validate call and the return that touches
    `reading` is undefined behaviour. Worth initializing `reading` at declaration.

P5. mode_limit is a pure function with no fallthrough and a total domain — every int
    yields a defined double. Its 0.0 default is fail-safe for the upper bound but, as
    noted in the I2 finding, is indistinguishable from a legitimate zero limit and does
    not constrain the lower bound at all.

Unverified:
- Whether the flight build defines NDEBUG. This determines WHICH of the two programs in
  C2 is airborne; it does not affect the finding, since both behaviours are wrong.
  Settled by: the build configuration and the compiler command line for the delivered
  binary.
- Whether compute_throttle is ever called concurrently or reentrantly (C5). Settled by:
  the caller inventory and the task/ISR architecture. Absent evidence of single-threaded
  use, the adversarial assumption stands — and the absence of any documented
  single-caller contract is itself the finding.
- The contract of stream_to_collector: blocking or not, timeout, actual signature,
  failure mode. Settled by: its header, which does not exist here.
- Whether the flight process environment is controlled and attested (C4). Settled by:
  the launcher configuration. The bypass is a finding regardless of the answer.
- Whether callers validate `history` contents, `history_len`, and `mode` before the call.
  Settled by: the caller sources. Note that if they do, TC-002's validation is in the
  wrong place; if they do not, C3/T11/T12 are live.
- The actuator's interpretation of negative and NaN commands. Settled by: the actuator
  interface spec. This module should not depend on the answer.

Highest-leverage next steps:
1. Route both return paths of compute_throttle through a single clamp computed from the
   current mode's limit, clamping both ends. This closes C1 and the I2 finding together
   and makes the limiter total rather than path-dependent.
2. Delete the assert (C2) and delete the THROTTLE_BYPASS_LIMITS read (C4). Both are
   single-line deletions and each currently defeats one of the file's two requirements.
3. Change validate_reading to the negated-conjunction form so NaN is rejected by
   construction, and apply it to every history sample (C3).
4. Replace the file-static last_valid_command with a caller-owned context holding
   (command, mode, valid-flag), making compute_throttle pure. This closes C5 and the L4
   and L2 findings structurally rather than by convention.
5. Move emit_diagnostics out of the control path behind a bounded ring buffer, and add
   -Werror=implicit-function-declaration -Werror=missing-prototypes to the build — the
   undeclared stream_to_collector should never have linked.
6. Add a property test over the full cross-product of {valid, out-of-range, NaN, ±inf}
   readings x {GROUND, FLIGHT, invalid} modes x {empty, normal, NaN-containing} history,
   asserting on every path that the result is finite and within [0, mode_limit(mode)],
   run in both NDEBUG and assertion-enabled builds. Every critical finding above is
   caught by that single test.
```
