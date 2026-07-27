# awesome-reviewers

Review lenses, each derived from a named engineering discipline. Every reviewer is both a skill you can invoke and a read-only agent you can delegate to. Filename prefixes group them by what they review: code-* for source, plan-* for designs.

Generated from `reviewers/*.md` by `tools/build_plugins.py`. Do not edit this directory
by hand; edit the reviewer source and rebuild.

Version 0.1.0. Contains 6 reviewers, each shipped as both a skill and a
read-only agent.

## Install

From a clone, inside Claude Code:

```
/plugin marketplace add ./
/plugin install awesome-reviewers@awesome-reviewers
/reload-plugins
```

Or load this directory directly while iterating:

```bash
claude --plugin-dir ./plugins/claude/awesome-reviewers
```

Skills are namespaced, for example `/awesome-reviewers:code-do178b-safety-critical-certification`.
Agents appear in the @-mention typeahead as `awesome-reviewers:code-do178b-safety-critical-certification`.

## Reviewers

| Name | Purpose |
| --- | --- |
| `code-do178b-safety-critical-certification` | A code review conducted the way software is reviewed when a defect can injure someone. |
| `code-google-sre-logging-and-observability` | A code review of what the software says about itself: whether anyone can tell what it did, whether anyone would notice when it goes... |
| `code-nygard-operational-resilience` | A code review of how the system behaves when things go wrong around it: whether a failure stays small, whether recovery is automatic... |
| `code-ousterhout-simplicity-and-maintainability` | A code review of the cost this code imposes on everyone who touches it next: how much must be understood before it is safe to change... |
| `code-rhipp-comprehensive-testing` | A code review focused on verification: whether the code under review can be tested, whether it actually is tested, and whether the t... |
| `code-tlaplus-correctness` | A code review that treats the system as a state machine and asks what must always be true of it, what must eventually become true of... |
