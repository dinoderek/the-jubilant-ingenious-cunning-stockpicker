# Stockpicker

> **Owns:** what this repo is and how to start. **Not here:** the rules for working in it (`AGENTS.md`).

A harness for running and comparing AI stock-picking experiments on virtual
portfolios. Deterministic code owns time, market data, fills and the record;
a picker agent only reads a workspace and writes its orders.

## Start

You need `uv` and `git`.

```sh
./dev doctor   # what stops the verbs and lanes running here
./dev test     # every required gate, in parallel
./dev          # the other verbs
uv run sp      # the harness command line
```

Every rule for changing the code, and the index of every doc, is in
`AGENTS.md`.

Market data, research, transcripts and the ledger live in a data directory
outside the repo, at `$STOCKPICKER_DATA` (default `~/stockpicker-data`), and
are never committed.
