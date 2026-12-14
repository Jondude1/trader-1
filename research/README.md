# research/

- `splits.json`: the locked dates. **Train** is everything before `validation_start`,
  **validation** runs to the day before `test_start`, and **test** is everything after.
  The command line refuses to touch the test period unless you pass `--final`, and warns
  every time after the first. Don't move these dates once you've started.
- `log.jsonl`: one line per run, written automatically. Commit it.
- `IDEAS.md`: your hypotheses, written before each test.
