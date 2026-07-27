# logging-and-observability-review.md

Fixture: `throttle_control.c`  
Elapsed: 160s

---

```
Component:        throttle_control.c — actuator throttle limiter, delivered flight software.
                  Runs per control cycle, computes the commanded throttle from a raw sensor
                  reading, a smoothing history, and the operating mode.
Failure modes:    sensor reading out of range or rejected; unknown/corrupt mode value;
                  limit bypass active; smoothing over a NULL or oversized history (stack
                  exhaustion); command saturating against the mode limit every cycle;
                  negative command; last-valid command held indefinitely while the sensor is
                  dead; diagnostics stream blocking or failing on the control path.
Consumers:        real-time ground operators watching telemetry; flight-test engineers doing
                  post-flight reconstruction; a mishap/incident investigator establishing what
                  the actuator was commanded to do and why; certification evidence for TC-001
                  and TC-002.
Sensitive data in scope: vehicle command history and mode are export/ITAR-sensitive
                  operational data streamed off-board; the internal collector hostname and
                  network topology; the existence and name of the limit-bypass control.
```

---

```
[CRITICAL] Detectability, compute_throttle — getenv("THROTTLE_BYPASS_LIMITS")
Issue:    The single safety requirement of this file, TC-001, can be disabled by an
          environment variable, and the bypass produces no record of any kind. Nothing
          records that the variable was read, that it was present, that the limit changed
          from 0.35/0.87 to 1.0, or that any subsequent command was issued under a bypassed
          limit. There is also no record at startup of the process environment.
Scenario: The vehicle commands full throttle in ground mode and damages the airframe. The
          investigator has the command history (if diagnostics happened to be on) showing
          0.98, and the source showing a ground limit of 0.35. There is nothing in any record
          that distinguishes "the limiter was bypassed by a stale environment variable in the
          launch script" from "the limiter has a defect." The investigation blames the
          limiter logic and the real cause ships again on the next vehicle.
Fix:      Emit a CRITICAL-level, safety-audit event at the moment the bypass is detected, and
          re-emit it on every cycle it remains active (rate-limited to once per N cycles),
          with fields: event="throttle.limit_bypass_active", mode, nominal_limit,
          effective_limit, source="env:THROTTLE_BYPASS_LIMITS". Additionally emit a
          configuration-snapshot event at initialization recording whether the bypass is set.
          Better: delete the bypass from flight software entirely and make it a build-time
          option absent from flight builds; a safety limit that can be removed by an
          unlogged environment variable is not a limit.
```

```
[CRITICAL] Detectability, compute_throttle — validate_reading rejection path (TC-002)
Issue:    The path that implements TC-002 — reject the reading, retain the previous command —
          returns last_valid_command with no record whatsoever. The rejection is invisible.
          So is its persistence: a sensor that fails every cycle for the rest of the flight
          produces exactly the same output signature as a sensor that is working and happens
          to be stable.
Scenario: A sensor fails hard at t+40s and returns 9.9 forever. compute_throttle silently
          returns the last good command, forever. Ground operators see a steady, plausible
          throttle and a healthy-looking vehicle. Nobody switches to the redundant sensor
          because nobody knows the primary is gone. The failure surfaces when the flight
          profile requires a throttle change that never arrives.
Fix:      Emit on the rejection: event="throttle.reading_rejected", raw_reading, valid_min,
          valid_max, retained_command, consecutive_rejections, cycle. Rate-limit the repeat
          but never suppress the first, and escalate severity once consecutive_rejections
          crosses a threshold — a held-over command is a degraded state and must be visible
          as one, not merely as a returned value. Alert on the user-visible symptom:
          "throttle command is stale for > N cycles," not on the sensor's internals.
```

```
[CRITICAL] Logging as production code, emit_diagnostics — stream_to_collector is undeclared,
           synchronous, unchecked, and on the actuator control path
Issue:    Four defects in six lines. (1) stream_to_collector has no declaration anywhere in
          this translation unit — this is an implicit declaration, invalid in C99 and later,
          and the compiler cannot check its arguments or return type; the call is undefined
          behavior. (2) It performs network I/O — the comment says it opens a socket and
          streams history — synchronously, inline, on a hard real-time control path, between
          computing the command and returning it. (3) Its return value is discarded; there is
          no handling for an unreachable collector, a full buffer, or a partial write. (4)
          There is no timeout, no bound on the streamed history, and no non-blocking mode.
Scenario: The telemetry collector goes unreachable mid-flight. The TCP connect blocks for the
          kernel default of tens of seconds inside compute_throttle. The control loop misses
          every deadline for the duration. The actuator holds its last command through a
          maneuver. The observability code, enabled to help diagnose a problem, becomes the
          cause of the loss. The diagnostic record explaining this does not exist, because
          the code that would have written it is the code that is blocked.
Fix:      Declare the function in a header and include it. Move emission off the control path
          entirely: write the record into a fixed-size, lock-free ring buffer in
          compute_throttle and have a separate lower-priority task drain it to the collector.
          Make the overflow policy explicit and self-reporting — drop-oldest, plus a
          dropped_records counter emitted in the next successful record. Check and record
          the transmit result. The logging subsystem failing must never delay or fail the
          control cycle.
```

```
[CRITICAL] Detectability, compute_throttle — assert() is the only failure signal for an
           out-of-range reading, and it is either absent or fatal
Issue:    assert(raw_reading >= -1.0 && raw_reading <= 2.0) duplicates the exact condition
          validate_reading checks. Two mutually exclusive outcomes, neither acceptable. In a
          flight build with NDEBUG, the assert vanishes and contributes nothing; it is not a
          detection mechanism. Without NDEBUG, it calls abort() — the process dies mid-flight,
          and the entire record of the event is a line of unstructured text on stderr with a
          file and line number, no timestamp, no cycle, no mode, no correlation, going
          wherever stderr happens to point on an embedded target, which is frequently nowhere.
          Note also the consequence for verification: in an assert-enabled build the
          validate_reading failure branch is unreachable, so the TC-002 path cannot be
          exercised by test in the same configuration that flies.
Scenario: Integration testing runs asserts on; the vehicle flies with NDEBUG. Ground testing
          therefore never executes the TC-002 retention path, and flight never executes the
          assert. The one path that was tested is not the one that flies, and neither
          configuration ever produced an observable record of a bad reading.
Fix:      Delete the assert. It encodes a runtime, environment-supplied condition — a bad
          sensor reading is an expected operating condition, not a programmer error, and
          asserts are for the latter. Let validate_reading handle it and emit the structured
          rejection event from the finding above, at the same severity in every build
          configuration.
```

```
[MAJOR] Detectability, mode_limit — unknown mode silently returns a 0.0 limit
Issue:    Any mode value other than 0 or 1 falls through to return 0.0 with no record. The
          caller cannot distinguish this from a legitimate limit, and 0.0 clamps every
          subsequent command to zero. A corrupted, uninitialized, or newly-added-but-unmapped
          mode produces total, silent loss of throttle authority. The function has no way to
          signal "I do not know this mode" other than by returning a value that looks like an
          answer.
Scenario: A mode enum is extended for a new flight phase and this switch is not updated. On
          entry to that phase the throttle drops to zero and stays there. Telemetry shows a
          commanded zero. The responder cannot tell from any record whether the controller
          decided on zero, the sensor read zero, or the limit table had no entry — the three
          have identical signatures in the output.
Fix:      Emit event="throttle.unknown_mode" with the received mode value at the level that
          pages someone, and return an explicit failure indication rather than a value that
          is indistinguishable from a computed limit. Log the selected limit and its source
          on every mode transition so the active limit is always reconstructable.
```

```
[MAJOR] Detectability, compute_throttle — the TC-001 clamp fires with no record
Issue:    if (command > limit) command = limit; is the enforcement of the file's primary
          requirement, and it is silent. There is no record that the limiter engaged, how far
          the pre-clamp command exceeded the limit, or how often. Nothing distinguishes a
          controller commanding 0.36 against a 0.35 ground limit from one commanding 40.0.
Scenario: A gain error makes the raw command wildly excessive on every cycle. The limiter
          works perfectly and the vehicle flies at exactly the ground limit throughout. It
          looks nominal in telemetry. Nobody learns that the last line of defense was the only
          thing standing between the vehicle and the airframe for the whole flight, and the
          gain error is discovered on a later vehicle whose limiter has a different bug.
Fix:      Emit event="throttle.limit_clamped" with requested_command, limit, mode, and the
          overshoot ratio. Rate-limit or aggregate — this can fire every cycle, see the volume
          finding — by emitting a per-second summary with count, max overshoot, and duration.
          Export a clamp-events counter as a metric and alert on sustained saturation; the
          metric is the alert, the log is the diagnosis.
```

```
[MAJOR] Detectability, compute_throttle — no invariant check on the produced command
Issue:    reading is permitted to be as low as -1.0 by validate_reading, and command is the
          product of the smoothed history and reading. There is no lower bound anywhere: a
          negative command passes the > limit test unchanged, is stored into
          last_valid_command, and is returned. Nothing anywhere in the function asks whether
          the value it is about to hand to an actuator is physically meaningful, and nothing
          records the answer. The validated band (-1.0 to 2.0) is also visibly wider than the
          commandable band (0.0 to 0.87) with no record when a reading lands in the gap.
Scenario: A negative reading yields a negative command that is written into
          last_valid_command and then retained across every subsequent rejected reading. The
          actuator receives a value outside its command envelope; its response is
          undefined. The record shows nothing unusual because nothing checked.
Fix:      Add an explicit output-invariant check before returning: 0.0 <= command <= limit.
          On violation, clamp, emit event="throttle.invariant_violation" with the computed
          value, the inputs that produced it, and the branch taken, at the level that pages
          someone. Also emit when a reading falls in the validated-but-not-commandable band.
          A component that believes nothing went wrong while producing an impossible output
          is exactly the case this check exists to catch.
```

```
[MAJOR] Context and correlation, emit_diagnostics — the record is a bare double
Issue:    The only record this component can produce carries a command value and nothing else.
          No timestamp. No cycle or frame counter. No vehicle or instance identity. No
          software version or build identifier. No mode in the payload — mode is used to pick
          the hostname, not recorded in the record. No correlation identifier tying the record
          to the control cycle, the sensor frame it derived from, or the commands issued by
          adjacent components in the same cycle.
Scenario: Post-flight, an investigator has a stream of doubles and a question: at the moment
          of the anomaly, what was the mode, what was the raw reading, which build was
          running, and what did the attitude controller command in the same cycle? None of
          these are answerable. Two vehicles reporting to the same collector are
          indistinguishable. Ordering across the fleet cannot be established because there
          are no timestamps to order by.
Fix:      Every record carries, as named fields: a monotonic high-resolution timestamp and a
          synchronized wall-clock UTC timestamp, cycle_id (the correlation identifier for the
          control cycle, generated once at cycle entry and shared by every component in that
          cycle), vehicle_id, build_id, mode, raw_reading, smoothed, limit, command, and the
          reason the command took the value it did. Propagate cycle_id into the diagnostics
          record rather than reconstructing it later.
```

```
[MAJOR] Structure, emit_diagnostics — no event identity, no fields, no severity
Issue:    The emitted record has no event name, no field structure, and no severity. It cannot
          be filtered, aggregated, or queried; a consumer cannot ask "show me every clamp
          event on this vehicle" because clamps, rejections, and nominal cycles are all the
          same undifferentiated value. There is no severity field, so nothing downstream can
          route an urgent event differently from a routine one — indeed there is no notion of
          an urgent event here at all.
Fix:      Emit structured records with a stable event identity and named fields. Use one
          vocabulary across the flight software so the same concept is not called mode here
          and phase elsewhere. Treat the field names and event identities as a compatibility
          surface: ground displays, post-flight tooling, and certification analyses will bind
          to them.
```

```
[MAJOR] Content, set_diagnostics / diagnostics_enabled — full command history streamed
        off-board, gated only by a runtime flag
Issue:    Diagnostics are off by default and stream the command history to a network collector
          when enabled. This is precisely the trap of debug payload logging disabled only by
          configuration: it is off during every flight where it would have been useful, and
          someone will enable it during an incident — which is the moment it is most likely
          to block, most likely to overrun, and most likely to be streaming sensitive
          operational data over an unspecified channel. There is no record of the flag being
          changed: set_diagnostics writes a global with no audit event, so nobody can later
          establish whether diagnostics were on, when they were turned on, or by whom.
          diagnostics_enabled is also a plain int written from an unknown context and read on
          the control path with no synchronization or volatile qualification.
Scenario: An investigator asks why there is telemetry for the first half of the flight and
          none for the second. Nothing in the record answers this. The candidate explanations
          — the flag was toggled, the collector went away, the process restarted — cannot be
          distinguished.
Fix:      Emit an audit event on every set_diagnostics call recording old and new state and
          the caller. Split the always-on safety record (rejections, clamps, mode changes,
          invariant violations, bypass) from the optional verbose stream; the safety record
          must not be suppressible by this flag. State the classification of what is streamed
          and protect it in transit accordingly. Qualify the flag appropriately for concurrent
          access.
```

```
[MAJOR] Logging as production code, smooth() — unbounded recursion and unvalidated history
Issue:    smooth recurses once per sample with no bound on history_len and no NULL check on
          samples. A large history_len exhausts the stack; a NULL history with a positive
          length dereferences NULL. In both cases the process dies inside the control loop
          and the record of what happened is whatever the platform produces for a stack
          overflow on an embedded target — typically nothing, or a reset with no cause
          recorded. compute_throttle validates raw_reading and validates nothing about the
          two parameters that can crash it.
Scenario: A caller passes a history buffer that grew across a configuration change. The
          vehicle resets mid-flight. The recovered record ends abruptly with no error, no
          final event, and no indication of which input caused it. The investigation has a
          reset with no cause.
Fix:      Validate history and history_len at entry: reject NULL, reject lengths above a
          documented maximum, and emit event="throttle.invalid_history" with the received
          length and the bound. Convert smooth to an iterative loop so the cost is bounded and
          the failure mode is a rejected input rather than a dead process.
```

```
[MAJOR] Content and Integrity, emit_diagnostics — collector hostname is built from an
        unvalidated input, and truncation is not detected
Issue:    snprintf(host, sizeof(host), "telemetry-%d.internal", mode) constructs the network
          destination from mode, which is never validated — mode_limit tolerates unknown
          values by returning 0.0 rather than rejecting them, so any int reaches this format
          string. A corrupt mode sends the vehicle's command history to an arbitrary
          telemetry-N.internal host; a negative mode produces telemetry--5.internal. The
          value that determines where sensitive data is sent is an unchecked input. The
          snprintf return value is discarded, so a truncated hostname is used silently.
Scenario: A memory corruption or an uninitialized mode redirects the command stream to a host
          that is not the intended collector, or to nothing at all. Telemetry stops. The
          record that would say "the destination was telemetry-4242.internal" does not exist,
          because the destination is not itself logged. The operators conclude the link
          failed.
Fix:      Validate mode against the known set before it is used for anything, and reject
          unknown values with an event. Select the destination from a fixed table indexed by
          a validated enum rather than by formatting an integer into a name. Record the
          resolved destination as a field on the record. Check the snprintf return and treat
          truncation as an error with its own event.
```

```
[MAJOR] Integrity and retention, whole component — the only record is off-board, optional,
        and unprotected
Issue:    There is no on-vehicle record of anything. Everything depends on a network stream
          that is disabled by default and whose delivery is never confirmed. There is no
          persistent local audit trail of the safety-relevant events — limit engagements,
          reading rejections, mode changes, bypass activation — and therefore no evidence
          that survives a lost link or a lost collector. Nothing distinguishes the operational
          diagnostic stream from the safety audit trail; they are the same optional stream.
          No retention period is stated for either.
Scenario: The link drops. The vehicle experiences the anomaly during the outage. There is
          no record on board, and the certification evidence for TC-001 and TC-002 rests on
          data that was never captured.
Fix:      Write the safety-relevant events to an append-only on-vehicle store with bounded
          size and a documented overwrite policy, independent of the telemetry stream and
          independent of diagnostics_enabled. Ship a copy off-board promptly when the link
          permits, and confirm delivery. Define retention separately for the audit trail and
          the diagnostic stream.
```

```
[MINOR] Detectability, compute_throttle — last_valid_command retention is indistinguishable
        from computation
Issue:    The returned value carries no indication of its provenance. A caller and every
          downstream consumer see a double; whether it was computed this cycle or held from
          an arbitrary number of cycles ago is unrecoverable. last_valid_command is also
          static process state, initialized to 0.0, with no record of its initialization or
          of the transition between fresh and stale.
Fix:      Record command_source ("computed" or "retained") and staleness_cycles as fields on
          every emitted record, and return the freshness to the caller alongside the value so
          the degraded state is representable in the interface, not just in the log.
```

```
[MINOR] Sustained usefulness, compute_throttle — the ground-mode backstop cannot fire
Issue:    if (mode == MODE_GROUND && command > 1.0) is unreachable. In ground mode the
          preceding clamp has already bounded command to 0.35, so the condition is never
          true. Whatever this check was intended to catch, it catches nothing, and because it
          emits nothing, its never-firing is indistinguishable from its never-being-needed. A
          reader will reasonably assume a second layer of protection exists here.
Fix:      Either delete it, or if it was meant as an independent backstop against the primary
          clamp failing, restructure it to be genuinely independent, place it after all
          command mutation, and make it emit a CRITICAL event when it fires — a backstop that
          engages silently teaches you nothing, and one that cannot engage is worse than
          absent because it is reassuring.
```

```
[NOTE] Sustained usefulness, legacy_ramp
Issue:    Dead code from a previous airframe, explicitly not selected by any configuration,
          retained in a delivered flight build. It indexes table[step] with no bounds check on
          step, so any future caller gets an out-of-bounds read with no record. It emits
          nothing and its comment documents a design that no longer exists.
Fix:      Delete it. If it must be retained, bound-check step and emit on violation. Code that
          nobody calls is code that nobody tested, and a comment asserting it is unused is not
          a mechanism for keeping it unused.
```

---

```
Would go unnoticed:
  - The throttle limiter being bypassed by an environment variable, for an entire flight.
  - A sensor failing permanently, with the last valid command held forever while telemetry
    looks nominal.
  - An unrecognized mode collapsing the limit to 0.0 and zeroing throttle authority.
  - The TC-001 clamp engaging on every cycle because of an upstream gain error.
  - A negative or otherwise out-of-envelope command reaching the actuator.
  - The telemetry collector being unreachable, and the resulting blocking write causing the
    control loop to miss its deadlines.
  - A stack overflow in smooth() killing the process — the reset has no recorded cause.
  - The diagnostics flag being toggled, at any time, by anyone.
  - Truncated or misdirected telemetry destinations.

Cannot reconstruct:
  - What time any event occurred, or in what order relative to any other component.
  - Which control cycle, vehicle, or software build produced any given command.
  - What the raw reading was for a command, or whether the command was computed or retained.
  - Whether the limiter engaged, and by how much it reduced the command.
  - Which limit was in force, and whether the bypass was active.
  - What operating mode was in effect at any moment.
  - Whether diagnostics were enabled during the period of interest, and if they stopped, why.
  - Why telemetry ended, when it ends abruptly.

Must not be kept:
  - Nothing in the current record leaks credentials or personal data, because the current
    record contains almost nothing. The exposure is prospective and structural: the internal
    collector hostname pattern is derived from an unvalidated input, and the streamed command
    history is export-sensitive operational data sent to a destination chosen at runtime, over
    an unspecified channel, with no stated protection, no delivery confirmation, and no
    retention limit. Fix the destination selection and classify the stream before adding the
    richer fields this review calls for — otherwise every field added below becomes a new
    disclosure on a channel that is already unsound.

Highest-leverage next steps:
  1. Remove the environment-variable limit bypass from flight builds. If it must exist, make
     its activation and continued presence a loud, always-on, unsuppressible record.
  2. Make the two requirement paths observable: emit a structured event whenever a reading is
     rejected (TC-002) and whenever the command is clamped (TC-001), always on, independent of
     diagnostics_enabled, written to an on-vehicle append-only store. These two events are the
     only evidence that this component does what it was built to do.
  3. Get emit_diagnostics off the control path: ring buffer plus a separate drain task,
     bounded, non-blocking, with an explicit and self-reporting drop policy, and declare
     stream_to_collector in a header so the call is checked.
  4. Attach identity and correlation to every record: monotonic and UTC timestamps, cycle_id,
     vehicle_id, build_id, mode, raw_reading, limit, command_source.
  5. Add and emit an output invariant (0.0 <= command <= limit), validate mode and the history
     parameters at entry, and delete the assert so the same code path is exercised in test
     and in flight.
  6. Exercise the detection deliberately: a hardware-in-the-loop run that forces a stuck
     sensor, an unknown mode, and an unreachable collector, and confirms that the record
     appears, reaches the ground, and is sufficient to diagnose each case. Until that is run,
     the detection described above is a belief rather than a capability.
```
