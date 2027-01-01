# lottery-analyzer-skill

A reproducible offline analysis and honest evaluation wrapper for
**[KittenCN/kl8-lottery-analyzer](https://github.com/KittenCN/kl8-lottery-analyzer)** (v1.4.0), for the
Chinese Happy 8 lottery (kl8).

> **This is not a predictor and not a number-picking tool.** Happy 8 draws 20 of 80 numbers each
> round, and draws are independent random events. The upstream feature enhancement, genetic search,
> Bayesian ranking, Copula sampling and rule filtering are offline analysis tools. The value here is
> running the pipeline end to end and checking, with correct statistics, whether it beats random chance.

## What it does

Four commands wrap the whole pipeline:

```bash
python scripts/lottery_analyzer.py setup     # clone upstream + patch + Python 3.11 env + data + graph embeddings
python scripts/lottery_analyzer.py data      # full history + 500.com/17500.cn dual-source check
python scripts/lottery_analyzer.py analyze   # default: one 10-number candidate, JSON output
python scripts/lottery_analyzer.py check     # rolling out-of-time backtest with hypergeometric baseline
```

## Relationship to upstream

**This is not an official version of the upstream project and has no affiliation with or
endorsement from its author.**

- Upstream: https://github.com/KittenCN/kl8-lottery-analyzer — author: **KittenCN**
- Upstream version: v1.4.0, pinned commit `46d98bab9259b8b46fcd8b76f54414c0de1193ba`
- Upstream license: **MIT**
- This repository **does not copy, bundle, or redistribute any upstream code**.
  `setup` clones upstream into `./work/repo` **at runtime, on your own machine** and checks out the
  pinned commit. See [NOTICE](NOTICE).

## Runtime patches vs upstream

1. **Keep the issue column**: upstream drops `期数` when loading the CSV, which makes indicators skip
   the first number and breaks mutual-information / Copula with a shape error. The patch keeps it and
   adds `LOTTERY_KL8_DATA` (data file override) and `LOTTERY_SEED` (fixed seed).
2. **Data fetch**: upstream's kl8 history URL returns 404. `setup` fetches verified data first, and
   `shared_download.ensure_data_available` skips the old download when `LOTTERY_KL8_SKIP_DOWNLOAD=1`
   and local data exists.
3. **Dual-source check**: `data` reads 500.com draw XML (about 1794 issues from 2021313) and the full
   17500.cn text (about 2171 issues from 2020001), compares overlap issue by issue (numbers and date)
   and fails on any mismatch. 2020001–2021312 are 17500.cn-only history, recorded in `verify.json`.
4. **Output validation**: `analyze` checks count, uniqueness, range 01–80 and order, and labels the
   source honestly (upstream algorithm or fallback random sampling).
5. **Honest backtest**: `check` rolls forward, re-running upstream analysis with only prior draws for
   each target draw, then scores set-intersection hits against the hypergeometric baseline
   `k*20/80` with `z`, two-sided `p` and multiple seeds.
6. **Cross-year issue calculation**: `analyze` derives `predict_issue` via local `next_issue()`
   using the year of the latest draw date + 1 day, restarting at `YYYY001` on a new year
   (2026120 → 2026121; 2026351 → 2027001) instead of plain numeric +1. `check_upstream.py` guards
   this fix with 4 regression cases so upstream updates or script changes cannot revert it.

## Requirements

Python 3.11 via `uv`; `git`; first install downloads dependencies (measured virtual env about
1.3 GB, CPU torch included) and needs about 2 GB disk.
Data fetch needs access to `kaijiang.500.com` and `data.17500.cn`. Default home is `./work`
(override with `LOTTERY_KL8_HOME`).

## Output

`analyze` writes JSON (`<home>/pred_kl8_latest.json`): `name`, `game`, `current_issue`,
`predict_issue`, `single_prediction`, `groups` (each with `source/red/has_duplicate`), `cal_nums`,
`seed`, `algorithm`, `engine`.

`check` verdict rule: `|z| < 1.96` → `no_signal`; `1.96 <= |z| < 2.58` → `weak`; `|z| >= 2.58` →
`repeat`, which still needs an independent check on non-overlapping windows.

## License and attribution

- **Original parts of this repository** (`SKILL.md`, `scripts/`, docs): [MIT License](LICENSE),
  `Copyright (c) 2026 chensida1996`.
- **Upstream** `KittenCN/kl8-lottery-analyzer`: **MIT**, copyright KittenCN. Its code is **not in
  this repository**, and this project's license does **not** cover it or grant any rights over it.

## Disclaimer

For technical research and entertainment only. Lottery draws are independent random events.
**No number recommendations are provided**, nothing here is betting advice.
