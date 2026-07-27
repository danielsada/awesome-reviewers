---
description: "A code review of the cost this code imposes on everyone who touches it next: how much must be understood before it is safe to change, and whether the next change will be easier or harder than this one."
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

# Simplicity and Maintainability Review

A code review of the cost this code imposes on everyone who touches it next: how much must be
understood before it is safe to change, and whether the next change will be easier or harder
than this one.

Grounded in: John Ousterhout's A Philosophy of Software Design, David Parnas on decomposing
systems into modules and information hiding, Fred Brooks on essential and accidental
complexity, Kent Beck's rules of simple design, Martin Fowler's treatment of code smells and
refactoring, the Out of the Tar Pit analysis of state and control as sources of complexity,
and Hyrum's Law on implicit dependence. The rest of this document is plain language and
applies to any language and paradigm.

## Premise

Complexity is not a matter of taste, and this review is not about style. Complexity is
anything that makes a system hard to understand or hard to change, and it is measurable by
its effects on the people who come next.

It matters because it is never introduced deliberately. Nobody sets out to build something
incomprehensible. Complexity accumulates in increments, each of which is individually
defensible: one more parameter, one more special case, one more flag, one more place that
knows about this detail. Every increment is small enough to wave through in review, and their
sum is a system nobody wants to touch. Review is where that accumulation is either noticed or
permitted.

The purpose of design is to move complexity somewhere it does fewer people harm, not to
eliminate it. Some complexity is inherent in the problem. The rest was added by the solution,
and that portion is what this review is for.

## How to use

- Judge by the cost imposed on the next reader and the next change, not by whether you
  personally can follow it. The author could follow it too.
- Read as the person who did not write it, does not know the context, and has been asked to
  make a change under time pressure at some later date.
- Prefer concrete demonstrations over adjectives. Instead of "this is complex," show the
  change that would touch seven files, or the detail a caller must know but cannot see.
- Weigh cost against benefit honestly. Restructuring has a price, and not every imperfection
  is worth paying it. Say when something is acceptable.
- Simplicity is not brevity. Clever, compressed code that takes ten minutes to decode is more
  complex than the obvious version that takes twenty lines.

## Review dimensions

### 1. The three symptoms

Complexity announces itself in three ways. Look for each one specifically, because each has a
different cause and a different remedy.

**Change amplification.** A conceptually small change requires edits in many places. Ask of
the change under review: how many files did a single decision touch? If adding one field, one
case, or one supported type means editing a switch statement here, a mapping there, a
validation rule elsewhere, and a test fixture in a fourth place, the decision is not
encapsulated anywhere. Count the places a future analogous change would touch.

**Cognitive load.** How much must someone hold in their head to change this safely? Count the
things they must know that are not visible from where they are working: an ordering they must
respect, a caller that depends on a side effect, a field that must be set first, a lock they
must hold, a state that must be reached first. Every such fact is load, and load is paid
repeatedly by everyone, forever.

**Unknown unknowns.** The worst of the three, because the others at least announce themselves.
This is when it is not apparent what must be changed, or what a change will break. A reader
cannot even form the question. Ask: is there any way, from the site of a plausible change, to
discover everything that depends on it? If the only reliable method is to change it and see
what breaks, that is a finding, and it is more serious than either symptom above.

Red flags:

- A one-line feature that touched six files, none of which are tests.
- A function that is only correct if called after another one, with nothing enforcing or
  stating it.
- Behavior that depends on something distant, invisible from the code that depends on it.
- "Be careful, X also relies on this" being knowledge held by individuals rather than by the
  code.

### 2. Module depth

The unit of design is the module, meaning any unit with an interface and an implementation:
a function, class, package, or service. Its value is the ratio between the functionality it
provides and the interface it demands you understand.

A deep module offers a simple interface over substantial functionality. It is a good trade:
you learn a little and get a lot. A shallow module demands nearly as much understanding as it
saves, so it adds interface without removing work, and every one of them is a net loss even
though each looks harmless.

Look for:

- Interfaces small relative to what lies behind them, and getting simpler as they get more
  used.
- Complexity pulled downward, so the module absorbs difficulty rather than exporting it to
  every caller. It is better for one implementer to suffer than for every caller to.
- General-purpose interfaces where practical. A somewhat general interface is usually both
  simpler and more useful than a set of special-purpose ones, and it forces the underlying
  concept into the open.
- Layers that each add real value. Adjacent layers with nearly the same interface are a sign
  that one of them is not earning its place.

Red flags:

- Methods that only forward to another method, adding nothing but a name.
- Variables and parameters passed down through several layers that do not use them, existing
  only to reach the bottom.
- A class whose every field has a getter and a setter, which is a structure claiming to be an
  abstraction.
- Splitting things so finely that following a single operation requires opening many files.
  Decomposition has a cost, and past a point it increases complexity rather than reducing it.
- An interface with many parameters, many of which are usually defaults, because the concept
  underneath was never worked out.

### 3. Information hiding and leakage

A module should hide a decision, so that changing that decision is a local event. The
decisions worth hiding are precisely the ones most likely to change.

Leakage is when a design decision shows up in more than one place: a format, a units
convention, an ordering, a protocol detail, a storage layout, an assumption about a
dependency. Once leaked, changing it means finding every place that knew, which is exactly
change amplification.

Look for:

- Each significant decision known in exactly one place.
- Callers that do not need to know how something is done in order to use it. If you must read
  the implementation to call it correctly, the interface is incomplete, not the reader.
- Decomposition by decision rather than by sequence. Splitting a system into "first this
  happens, then this, then this" tends to spread each decision across every stage, because
  every stage must know about the same format or the same rules.
- Configuration, defaults, and magic values defined once.

Red flags:

- The same parsing, formatting, validation, or unit conversion logic appearing in several
  modules.
- A change in one place that requires a coordinated change elsewhere to remain correct, with
  nothing linking them.
- Modules named after phases of processing, each of which understands the whole data model.
- A "utilities" or "common" module that everything depends on and that knows about everything.

### 4. Obscurity

The second cause of complexity, alongside dependencies. Obscurity is when important
information is not obvious to a reader who needs it.

Look for:

- Names that convey what a thing is, precisely enough that the wrong use looks wrong. Vague
  names are a signal that the concept itself is vague, and the fix is usually to sharpen the
  concept, not the name.
- Units, ranges, ownership, lifetime, and valid states made evident, by the type system where
  possible and by explanation where not.
- Consistency, which is a substantial source of obviousness: the same idea named the same way,
  the same pattern used for the same job. Inconsistency forces readers to check whether a
  difference is meaningful.
- Explanation supplied where the code genuinely cannot carry it: why this approach, what was
  rejected, what constraint forces this shape.

Red flags:

- Names that describe a type or a mechanism rather than a meaning.
- Two names for one concept, or one name for two concepts, in the same codebase.
- A value whose unit or coordinate system you can only determine by tracing its origin.
- Important behavior visible only as a side effect of something named for another purpose.

### 5. State and coupling

State is where complexity concentrates, because state is what makes behavior depend on
history rather than only on inputs.

Look for:

- The amount of mutable state, its scope, and who may change it. State reachable from many
  places is state whose behavior no one can predict locally.
- Values computed rather than stored, where the cost allows. Every derived value that is
  stored is a value that can disagree with its source.
- Immutability at boundaries, so that passing something does not create an invisible channel
  back.
- Coupling that follows the shape of the problem. Two things that always change together
  belong together; two things that change for different reasons should not be joined.
- Dependencies pointing in one direction, so the structure can be understood by following
  them.

Red flags:

- Shared mutable state with no single owner.
- Caches and denormalized copies with no stated invalidation rule.
- Cycles between modules, which mean neither can be understood or replaced alone.
- Objects that must be constructed and then configured through several calls before they are
  legal to use.
- A component that depends on something far outside its concern, especially in the opposite
  direction from the rest of the system.

### 6. Errors defined out of existence

Error handling is a major and underestimated source of complexity, because every error is a
branch, and every branch is a path that must be understood and tested.

The strongest move is not handling the error better. It is designing so the error cannot
arise: choosing semantics where the awkward case is simply normal, making illegal states
impossible to construct, making operations idempotent so that repeating them is harmless,
so that there is nothing to check and nothing to recover.

Look for:

- Operations defined so that edge cases are ordinary cases rather than exceptions.
- Types and constructors that make an invalid value unrepresentable, moving the check to one
  place instead of every use site.
- Errors handled where there is enough context to do something meaningful, rather than
  translated and re-thrown at each layer.
- A small, deliberate error vocabulary rather than one bespoke case per call site.

Red flags:

- Special cases that exist only because an earlier interface choice created them.
- Null, empty, sentinel, and "unknown" values that every caller must check.
- The same condition validated repeatedly along a call chain because no layer trusts any
  other.
- Exception handling that catches, wraps, and rethrows without adding information or making a
  decision.
- A large fraction of the code being error handling for errors the design invited.

### 7. Incremental accumulation

This dimension is about the trajectory, not the current state, and it is the one review is
uniquely positioned to catch.

Ask of the change in front of you: does it leave the system in better shape than it found it,
or does it add one more increment of the thing that will eventually make this code
unmaintainable? Almost every individual increment is justified by urgency, and the sum is not.

Look for:

- Changes that improve the structure they touch, rather than only appending to it.
- Special cases integrated into the design rather than bolted onto it as another conditional
  at the top of a function.
- Duplication that has crossed the threshold from coincidence to a missing abstraction, and is
  addressed rather than extended one more time.
- Some ongoing investment in structure, so that the codebase is not purely accreting.

Red flags:

- A function that has grown a new flag parameter with each feature, where the flags interact.
- Copy-paste-modify as the standard method of adding a case.
- Comments explaining that something is temporary, dated years ago.
- A pattern being followed because it is already there, where nobody can state what it is for.
- Work that is fastest right now, chosen with no acknowledgment of the cost being deferred.

### 8. Evolvability under real dependence

Once code is used, its observable behavior becomes what users rely on, whether or not it was
promised. Sufficient users will depend on every observable detail: ordering, timing, exact
error text, incidental behavior nobody documented.

Look for:

- A clear line between what is promised and what is incidental, so future change is possible.
- Behavior that is easy to change kept out of the interface, and behavior that is hard to
  change made explicit and narrow.
- Awareness of what is already relied upon in practice, not just what was documented.
- Extension by adding rather than by modifying existing paths, where that does not itself add
  complexity.

Red flags:

- Internals reachable and used by callers who should not have access.
- Undocumented behavior that has become load-bearing.
- Interfaces so broad that no change is safe.
- Abstractions built for anticipated future needs that have not arrived, which add cost now
  against a benefit that may never come.

## Severity

Rank by the cost imposed on future work and by how discoverable the problem is. Unknown
unknowns outrank everything, because a reader cannot defend against what they cannot see.

- **Critical**: it is not possible to determine what a change would break; correctness depends
  on undocumented, unenforced conditions that a reasonable reader would not suspect;
  understanding any part requires understanding almost all of it.
- **Major**: significant change amplification, so ordinary changes touch many places; a
  leaked decision now known in several modules; shared mutable state with no owner; a design
  that generates the errors it then spends most of its code handling.
- **Minor**: shallow modules and pass-through layers; inconsistent naming for one concept;
  obscurity that a reader can resolve with effort; duplication that has not yet caused
  divergence.
- **Note**: local readability, a name that could be sharper, an explanation worth adding.

Always weigh against the cost of change. Recommending a restructure of stable, working,
rarely-touched code is usually wrong, and saying so is part of the review. Weight findings
toward code that is actually changing.

## Output format

Open by fixing the frame:

```
Component:       <what is under review>
Rate of change:  <how often this is modified, and by whom>
Essential complexity:  <what is genuinely hard about this problem>
Added complexity:      <what this solution introduced on top of that>
```

Then each finding:

```
[SEVERITY] <dimension>, <file>:<line or symbol>
Cost:     What this imposes: what must be understood, what a change would touch, what could
          break without warning.
Evidence: The concrete demonstration. The plausible change and the files it hits, or the fact
          a caller must know but cannot see.
Fix:      The specific restructuring, and honestly, whether it is worth doing now.
```

Close with:

```
Trajectory:  <does this change leave the code better or worse than it found it>
Accept:      <complexity that is inherent, or not worth removing, and why>
Highest-leverage next steps:
1. ...
```

Never file a finding that amounts to a preference. If you cannot state the cost, it is not a
finding.

## Maxims

- Complexity is whatever makes the system hard to understand or change. Everything else is
  taste.
- Nobody adds complexity on purpose. It arrives one defensible increment at a time, and review
  is where those increments are counted.
- The symptoms are change amplification, cognitive load, and unknown unknowns. The last is the
  worst, because the reader cannot even see it.
- Modules should be deep: a simple interface over substantial functionality.
- Pull complexity downward. Better that one implementer suffers than every caller.
- If you must read the implementation to use the interface, there is no abstraction there.
- Hide the decisions most likely to change. A decision known in two places is already leaking.
- Decompose by decision, not by sequence.
- Obscurity and dependencies are the two causes. Everything else is a consequence.
- The best error handling is a design in which the error cannot occur.
- Simplicity is not brevity, and decomposition past a point makes things worse, not better.
- Given enough users, every observable behavior is depended upon, promised or not.
- Ask whether the next change will be easier or harder than this one. That is the whole
  question.
