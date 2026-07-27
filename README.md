# awesome-reviewers

Code review prompts based on how people I respect in the industry review their own code.

## Why

I am bad developer. I want the good practices to review me, I do not know how to think of all of this at once, having an initial pass by AI is great. Added evals for the memes.


## The reviewers

In `reviewers/`, named `<what>-<source>-<topic>.md`.

| Reviewer | Based on |
| --- | --- |
| `code-rhipp-comprehensive-testing` | Richard Hipp's talk on how SQLite is tested |
| `code-tlaplus-correctness` | TLA+ habits: name the state, name the invariants, look for a counterexample |
| `code-do178b-safety-critical-certification` | DO-178B, the airborne software standard |
| `code-google-sre-logging-and-observability` | OWASP A09, NIST SP 800-92, Google SRE, OpenTelemetry |
| `code-nygard-operational-resilience` | Nygard's *Release It!*, the Amazon Builders' Library |
| `code-ousterhout-simplicity-and-maintainability` | Ousterhout's *A Philosophy of Software Design*, Parnas |

Plain markdown. Paste one into any assistant or read it
yourself as a checklist.

The `code-` prefix is there because I want to add `plan-` reviewers for designs later.

## Using them

```bash
# Copilot CLI
copilot plugin marketplace add danielsada/awesome-reviewers
copilot plugin install awesome-reviewers@awesome-reviewers
```

```
# Claude Code, from inside a session
/plugin marketplace add danielsada/awesome-reviewers
/plugin install awesome-reviewers@awesome-reviewers
```

Both accept a local path if you've cloned it. Each reviewer installs as a skill and as a
read-only agent.

## Evals

`evals/` has fixtures with planted defects, an answer key for each, and a runner that sends
reviewer + fixture to a headless model and grades the output. It scores two things: how many
planted defects were found, and how many decoys got flagged anyway.

It also includes unmodified SQLite source and a copy with the asserts and test harness
stripped out. If a reviewer complains equally about both, it's not reading anything.

```
uv run evals/run_evals.py            # graded
uv run evals/run_evals.py --matrix   # every reviewer on every fixture, ungraded
uv run tools/build_plugins.py        # rebuild the plugins
```

## Excerpts

On a worker that retries a fulfilment call in `while True`:

> `while True` has no attempt ceiling, no time bound, no backoff and no sleep. A 5xx does
> not raise (no `raise_for_status`) and is not `< 500`, so the loop re-POSTs immediately, at
> CPU speed. [...] All 8 pool threads converge on this loop; 40 instances x 8 threads = ~320
> threads hot-looping POSTs at a partner that is already failing.

The logging reviewer on a SQLite bitmap that writes no logs:

> Nothing here can leak content, and nothing here writes to a log, a file, or a stream. The
> liability dimension of this review is genuinely empty, and that is the correct outcome for
> this layer.

> This is a leaf data structure on the hottest path in the pager. Adding log statements to
> it would be a defect, not a fix.

The correctness reviewer found a u32 overflow in SQLite's bitvec divisor:

> `4294967235 + 61 == 2^32`, which wraps to 0 in u32. `iDivisor = 0/62 = 0.` <-- TI2 broken,
> and the union has just been wiped.

> I rate it MAJOR on reachability; the consequence is Critical-class.

You'd need a database of ~4.29 billion pages to hit it. I compiled the arithmetic; it's real.

## Caveats

Output is long. These are for code that matters, not every PR. Running all six on one file
is usually pointless.

They contradict each other. SQLite's built-in test harness ships in the default build. The
testing reviewer calls that good design. The safety-critical reviewer calls it a test hook in
a delivered artifact. Both are right under their own rules.

## License

MIT.
