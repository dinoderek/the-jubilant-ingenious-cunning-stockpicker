# Picker inputs

> **Owns:** what a picker is served from a package, and how its orders fill at the open. **Not here:** the package, price set, fill-price and research-set records (`pipeline.md`), the research products (`research.md`), the `sp` commands (`runbook.md`).

## From a package

`load_inputs` in `src/stockpicker/collector/inputs.py` serves a picker from a package
and nothing else; the run's briefing and notes are the only other inputs. Its result
is a function of the package alone, so two runs at one package, whatever their
portfolios, are served the same bytes. No fill price is read, so none reaches a picker.

- **Interface.** The package is adapted to the picker interface. `prices` holds
  the last closes, which pickers that price by them (the baselines) read;
  `Research.files` is the research directory and `Research.prices` the prices
  directory, both rendered text.
- **Prices.** The prices directory holds the price set's bars and a summary whose
  `last_close`, not a fill price, is each symbol's latest close.
- **Research.** The index file lists every file with the instant it was
  assembled for and its age at the package's instant, then the gaps (product,
  subject, instant, outcome; never a reason). Each feed and company file is headed
  by its instant. Layout: `src/stockpicker/collector/inputs.py`.
- **Withheld symbols** are absent from every file, the briefing's universe and the
  gaps. **Held symbols** the universe has dropped stay in the prices, so every run sees
  one set of files, but only a run holding one may trade it: the briefing's universe
  is the served members plus the run's holdings.
- **Briefing.** `package_briefing` in `src/stockpicker/runner/briefing.py` values the
  run at the last closes; `now` and `prices_as_of` are the package's instant.
- **Protocol.** `PROTOCOL` in `src/stockpicker/pickers/workspace.py` tells
  the picker orders fill at the next open, at prices it cannot see. A picker's
  dry run prices at the last closes.
- **Model sessions.** Claude reads the protocol and experiment prompt from
  its workspace. Codex gets the protocol before the work prompt and uses
  workspace Read and Write tools. Both retry a crashed or timed-out decision
  in a fresh session. The repair phase receives the rejected orders and
  original validation problems. Codex gets one repair launch and holds on a
  turn or tool limit. A hold keeps the run's prior notes.

## Fills at the open

`execute_at_open` in `src/stockpicker/broker/execute.py` fills at a tick's saved
opening prices: weights are fractions of the value at the opens, costs included. A symbol with no opening price is rejected as
`no_opening_price` while the others fill. A holding with none has no value at the
open, so every target is rejected as an unpriced holding.
