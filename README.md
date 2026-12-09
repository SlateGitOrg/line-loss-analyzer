# line-loss-analyzer

[![CI](https://github.com/SlateGitOrg/line-loss-analyzer/actions/workflows/ci.yml/badge.svg)](https://github.com/SlateGitOrg/line-loss-analyzer/actions/workflows/ci.yml)

![line-loss-analyzer](assets/hero.png)

line-loss-analyzer computes packaging-line OEE in DuckDB SQL as a closed loss tree. PLC state events, planned downtime, shift calendars and production orders are cut into elementary intervals so that every second of calendar time has exactly one cause. Counter deltas, with reset handling, turn run time into performance and quality losses. For every line, shift, order and day the losses plus fully productive time add up to planned production time, and OEE equals availability x performance x quality. A per-second Python labeller checks the SQL labels second by second. All data is synthetic.

## The problem

Continuous-improvement engineers at a beverage co-packer track OEE on four bottling and canning lines from a MES summary that adds up downtime per reason code. The summary breaks in four ways:

- A breakdown that runs into a planned break is counted twice: once as downtime and once as a break.
- An event that spans a shift change is booked wholly to the shift it started in.
- A PLC counter reset inflates output, because the new, small reading is subtracted from the old, large one.
- The losses never sum back to planned production time, so meetings argue about the numbers instead of the biggest loss.

line-loss-analyzer replaces the summary with intervals that tile the timeline and a tree whose arithmetic closes.

## How it works

```mermaid
flowchart TD
    A[PLC state events<br/>planned downtime<br/>shift and order calendars] --> B[20 state intervals<br/>full event duration kept]
    B --> C[30 elementary intervals<br/>cut at every boundary<br/>one category by one precedence]
    D[Counter reads] --> E[40 counter deltas<br/>reset handling<br/>attributed to t minus 1 s]
    C --> F[50 closed loss tree<br/>per line x shift, order and day]
    E --> F
    F --> G[Availability, performance,<br/>quality and OEE]
    F --> H[60 anomalies<br/>ideal rate, counter resets,<br/>changeover overruns]
    C --> I[sql/assertions<br/>tiling, closure, OEE product]
    F --> I
    C -.second by second.-> J[oracle.py<br/>per-second labeller]
```

Layer by layer, in `src/line_loss_analyzer/sql/`:

1. `20_state_intervals`: `LEAD` turns events into `[start, end)` per line. A stop keeps its full event duration.
2. `30_elementary`: the union of every boundary per line (state changes, planned downtime edges, shift edges, order edges) is cut into elementary intervals. Each interval gets its state, reason, planned kind, shift and order, and one category by this precedence: planned downtime, then an unplanned stop by reason category, then idle outside planned downtime (`idle_unplanned`), then running. A stop whose full event is shorter than `micro_stop_seconds` (default 120) is a `minor_stop`, which is a performance loss.
3. `40_counts`: the delta of each 60 s read is attributed to the elementary interval containing `t - 1 s`. A negative delta means the counter restarted, so the delta is the new reading.
4. `50_loss_tree`: calendar time, planned downtime, planned production time (PPT), the six availability losses, run time, performance loss (minor stops plus speed loss), quality loss and fully productive time, plus A, P, Q and OEE.

```text
calendar time
  planned downtime
  planned production time
    availability losses: breakdown, changeover, adjustment, starved, blocked, idle_unplanned
    run time = PPT - availability losses
      performance loss = run time - total count x ideal cycle
        minor stops, speed loss
      net run time = total count x ideal cycle
        quality loss = rejects x ideal cycle
        fully productive time
```

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"

line-loss-analyzer generate                                  # 42 days, 4 lines, writes data/
line-loss-analyzer run                                       # load, run SQL layers, check assertions
line-loss-analyzer tree --line L3 --date 2025-01-06          # production day, 06:00 to 06:00; --shift A for one shift
line-loss-analyzer pareto --line L2 --weeks 4
line-loss-analyzer anomalies
line-loss-analyzer microstop-sensitivity --line L2
pytest
```

`line-loss-analyzer run` writes `data/line-loss-analyzer.duckdb`; you can open it with any DuckDB client and query `elementary`, `loss_tree` and the other tables directly.

## Example output

`line-loss-analyzer generate` and `line-loss-analyzer run` on the default 42-day plant:

```text
wrote data/
  lines: 4
  days: 42
  state_events: 67,233
  counter_reads: 241,924
  orders: 496
  skus: 12
  breakdowns_overlapping_breaks: 30
line         A       P       Q     OEE
L1      0.8358  0.8231  0.9881  0.6797
L2      0.8424  0.6745  0.9799  0.5568
L3      0.8477  0.8624  0.9850  0.7201
L4      0.8467  0.8509  0.9900  0.7133
assertions: 6/6 passed
```

`line-loss-analyzer tree --line L3 --date 2025-01-06`. A day here is a production day: 06:00 to 06:00, keyed by the date its first shift starts, so calendar time of 86,400 s for 2025-01-06 runs from Monday 06:00 to Tuesday 06:00. Seconds are rounded for display. This Monday's changeovers run long, and a SKU with a low master-data ideal rate ran, which the note flags:

```text
L3  2025-01-06  all shifts
                                             seconds % of cal
Calendar time                                 86,400   100.0%
  Planned downtime                             5,400     6.2%
  Planned production time                     81,000    93.8%
    Availability losses                        9,656    11.2%
      breakdown                                1,469     1.7%
      changeover                               4,312     5.0%
      adjustment                                 868     1.0%
      starved                                    803     0.9%
      blocked                                  2,204     2.6%
      idle_unplanned                               0     0.0%
    Run time                                  71,344    82.6%
      Performance loss                         8,673    10.0%
        minor stops                            9,371    10.8%
        speed loss                              -698    -0.8%
      Net run time (count x ideal cycle)      62,671    72.5%
        Quality loss (rejects)                   923     1.1%
        Fully productive time                 61,748    71.5%

Availability 0.8808  Performance 0.8784  Quality 0.9853  OEE 0.7623
Units 332,263 counted, 4,876 rejected
Note: this row ran a SKU whose ideal rate is flagged as too low.
```

`line-loss-analyzer pareto --line L2 --weeks 4`:

```text
L2  loss pareto, 2025-01-20 to 2025-02-16 (4 weeks)
 #  loss                hours  % of PPT  cumulative
 1  minor stops         147.4     23.7%       53.1%
 2  changeover           33.4      5.4%       65.1%
 3  speed loss           25.4      4.1%       74.2%
 4  idle unplanned       20.2      3.3%       81.5%
 5  breakdown            14.2      2.3%       86.6%
 6  blocked              10.9      1.8%       90.5%
 7  starved               9.7      1.6%       94.0%
 8  adjustment            9.5      1.5%       97.5%
 9  quality loss          7.0      1.1%      100.0%
    planned production time 622.0 h
```

`line-loss-analyzer microstop-sensitivity --line L2`. The threshold moves time between availability and performance; OEE does not change:

```text
L2  micro-stop threshold sensitivity (hours over the whole window)
threshold  avail loss  perf loss   minor   speed       A       P     OEE
     60 s       285.3      117.6    80.3    37.3  0.6942  0.8185  0.5568
    120 s       147.0      255.8   218.5    37.3  0.8424  0.6745  0.5568
    300 s       137.0      265.9   228.6    37.3  0.8532  0.6660  0.5568
OEE is unchanged: the threshold moves time between availability and performance.
```

`line-loss-analyzer anomalies`:

```text
Counter resets (a read lower than the one before it)
  L1  2025-01-22 10:42:00  reject 25,478 -> 1
  L1  2025-01-22 10:42:00  total  2,792,524 -> 96

Ideal-rate anomalies (count x ideal cycle above run time)
  CAN-355-SPK  performance 106.4%

Changeover overruns (weekday average 5+ min above the line's other days)
  L3  Monday  37.7 min vs 25.1 min (+12.6, 19 changeovers)
```

## Design decisions

- **Cut at every boundary, then apply one precedence.** Subtracting overlapping intervals from each other needs a rule for every pair of overlaps. Cutting the timeline at every boundary leaves intervals that never overlap, so one `CASE` decides the category and every second is counted once. The cost is more rows (about 13,000 to 28,000 elementary intervals per line for 42 days, most on the micro-stop-heavy L2), which DuckDB handles in seconds.
- **A stop is judged by its full event.** The micro-stop rule uses the length of the PLC event, not the length of the piece left after cutting. A 60 s stop that starts 30 s before a break is a minor stop for its 30 unplanned seconds, and a long breakdown that runs into a break stays a breakdown. The threshold only moves time between availability and performance, so OEE is the same at 60, 120 and 300 s; a test asserts this to 1e-12.
- **Performance comes from counts, not from state.** Run time is PPT minus availability losses. Performance loss is run time minus count x ideal cycle; minor stops are the part of it that the state data explains, and speed loss is the remainder. Ideal cycles are `DECIMAL(18,6)` seconds so the closure is checked with exact arithmetic. A speed loss that goes negative is the signature of an ideal rate that is too low, so `60_anomalies` flags SKUs whose count x ideal cycle exceeds their run time and the assertions allow performance above 100% only on rows that ran a flagged SKU.
- **Counter resets are handled by the read, not by guessing.** A read lower than the previous one is treated as a restart right after the previous read, so the delta is the new reading. If a restart happens mid-minute, the units counted before it are lost; this cannot be detected from reads alone. Resets are reported by `line-loss-analyzer anomalies`.
- **Attribution to `t - 1 s` is exact only when calendar edges fall on read boundaries.** A 60 s delta lands wholly in one elementary interval. Shift and order edges that fall between reads move up to one minute of units across the edge; the synthetic calendars use minute-aligned edges, so shift, order and day totals are exact, and `a6_inputs` checks that no counted unit is lost. State edges are not minute-aligned, so a minute that straddles a stop is booked to one side: on the default plant `interval_counts` puts about 2.7 million units in `minor_stop` intervals and about 19,000 in `breakdown` intervals. Use counts per shift, order or day, not per category or per elementary interval.
- **Weekdays follow the shift date.** A changeover that starts at 02:00 on Tuesday belongs to Monday's shift C. The generator plants the Monday overrun and `changeover_weekday` measures it by the same shift date, so the +12.6 min above is not biased by calendar-day edges.
- **Two independent checks, not one.** The generator paints every second itself and writes the true seconds per category and the true unit counts to `truth.json`, and a test compares them with the SQL result for all 504 line-shifts. `oracle.py` is a separate brute-force labeller over the same input tables that is compared with the SQL labels on the hand fixtures and on a sampled line-day. The assertions in `sql/assertions/` are plain queries that return violating rows, so the same checks run in the CLI and in tests.

## Testing

```bash
pytest
```

88 tests, about a minute and a half. They cover:

- the worked shift (06:00-14:00, break, breakdown, changeover, micro-stops: A 0.9222, P 0.9398, Q 0.9872, OEE 0.8556)
- a breakdown split across a shift change, counter resets, and `t - 1 s` attribution
- the micro-stop boundary
- each of the 25 problem codes in `sql/assertions/` firing on a table corrupted to trigger it
- every SQL file parsing with sqlglot
- truth recovery on the full plant, the planted patterns, and the CLI

The seeded plant uses NumPy's `Generator` streams, which NumPy only keeps stable within a minor release, so `pyproject.toml` pins `numpy>=2.5.5,<2.6` and the example numbers above (and exact-count tests such as the 30 overlapping breakdowns) hold for that range.

## Project layout

```text
src/line_loss_analyzer/
  sql/                 10_inputs, 20_state_intervals, 30_elementary, 40_counts,
                       50_loss_tree, 60_anomalies, assertions/a1..a6
  synth.py             seeded plant generator and truth.json
  pipeline.py          load inputs, run layers, evaluate assertions
  oracle.py            per-second brute-force labeller
  report.py            tree, pareto, anomalies and sensitivity text
  cli.py               Typer CLI
tests/                 hand fixtures, full plant, SQL and assertions, CLI
```

## License

MIT. See `LICENSE`.
