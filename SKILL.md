---
name: lottery-analyzer
description: 快乐8（kl8）离线分析、候选组合生成与诚实回测。当用户提到「快乐8分析」「快乐8号码」「kl8」「快乐8选十」「快乐8离线分析」「kl8-lottery-analyzer」「快乐8回测」时使用。基于 KittenCN/kl8-lottery-analyzer，不是预测器。
---

# 快乐8离线分析与诚实回测（KittenCN/kl8-lottery-analyzer）

把开源项目 [KittenCN/kl8-lottery-analyzer](https://github.com/KittenCN/kl8-lottery-analyzer)（MIT，v1.4.0）变成可复现的离线分析流程：一条命令建环境，一条命令抓全量数据并双源核验，再跑上游组合生成，用 `check` 做**滚动时间外**的诚实回测。

## 使用前必须知道的事

1. **这不是预测器。** 快乐8 每期从 80 个号码里开出 20 个，开奖是独立随机事件。上游算法（特征增强、遗传算法、贝叶斯、Copula 采样、关联规则过滤）是离线分析/候选组合生成工具，不保证中奖。
2. **上游组合生成实测会回退。** 上游 `check_rate` 的约束（与历史重复率/冷热号/奇偶/连号/和值比较）在当前数据下会拒绝高级候选，最终由 `random.sample` 兜底；输出的 `source` 会如实写成 `kl8_analysis.py:fallback_random_sample(...)`，`algorithm.advanced_solution_count` 为 0、`fallback_count` 为 1。
3. **数据格式**：`data/kl8/data.csv` 为 `期数,红球_1..红球_20`（期号 7 位，降序，号码升序两位补零），与上游 `kl8_analysis.py` 读取格式一致（上游需保留期号列，见补丁）。

## 环境要求

- `uv`（已验证可用），需要 `git`
- 首次安装拉 Python 3.11，装 numpy / pandas / scipy / scikit-learn / requests / bs4 / lxml / tqdm / loguru / pyyaml / joblib / matplotlib，并安装 **CPU 版 torch**（上游 `src/common.py` 与图嵌入脚本 import torch）
- 磁盘约 1–2 GB；抓数需要能访问 `kaijiang.500.com` 与 `data.17500.cn`

工作目录默认 `./work`（可用环境变量 `LOTTERY_KL8_HOME` 覆盖），里面放 `repo/`（克隆的上游）、`.venv/`、`logs/`、`data/kl8/data.csv`、`data_cache/graph_embeddings.npz`、`runs/`。

## 一条命令跑通

```bash
# 1. 建环境：克隆上游锁定提交 → 打补丁 → 建 py3.11 venv → 装依赖 → 抓数 → 训练图嵌入缓存
python scripts/lottery_analyzer.py setup

# 2. 抓全量历史数据（500.com XML + 17500.cn 文本双源核验）
python scripts/lottery_analyzer.py data

# 3. 生成候选组合（默认 1 组 10 码“选十”，advanced_mode=2 + hybrid，固定种子 42）
python scripts/lottery_analyzer.py analyze --cal-nums 10 --groups 1 --mode hybrid --seed 42

# 4. 诚实回测：滚动时间外（每期只用该期之前的数据重新分析，再与该期真实开奖做集合交集）
python scripts/lottery_analyzer.py check --draws 5 --seeds 42,43,44
```

参数覆盖：`analyze` 支持 `--cal-nums 1–20`、`--groups 1–20`、`--mode hybrid|momentum|cooccurrence`、`--advanced-mode 0|1|2`、`--seed`、`--limit-line`、`--json-out`；`check` 支持 `--draws`、`--seeds`、`--cal-nums`、`--mode`、`--advanced-mode`、`--limit-line`、`--json-out`。

## 数据抓取与补丁

`setup` 在运行时克隆 `KittenCN/kl8-lottery-analyzer` 的锁定提交（见 `upstream.lock.json`），并自动打以下补丁：

| 缺陷 | 现象 | 修复 |
| --- | --- | --- |
| 上游 `kl8_analysis.py` 读数据时丢掉期号列 | `ori_numpy` 只有 20 列，指标跳过首号，互信息/Copula 直接报「需含期号+20个号码列」 | 改为保留期号列（`ori_numpy` 21 列），并支持 `LOTTERY_KL8_DATA` 指定数据文件、`LOTTERY_SEED` 固定随机种子 |
| 上游 `data_fetcher` 的 kl8 历史地址已 404 | `train-graph` 与自动下载会失败 | `setup` 先抓本地双源核验数据；补丁让 `shared_download.ensure_data_available` 在 `LOTTERY_KL8_SKIP_DOWNLOAD=1` 且本地有数据时跳过旧下载 |
| 上游只有 500.com 单源，且该源只覆盖 2021313 起 1794 期 | 缺 2020–2021 年数据；最新期无交叉核验 | 数据命令同时抓 500.com XML（1794 期）与 17500.cn 全量文本（2171 期），重叠区间逐期比对号码/日期，不一致直接报错 |

## 输出怎么读

`analyze` 输出 JSON（默认 `<home>/pred_kl8_latest.json`）：

```json
{
  "name": "kl8",
  "game": "快乐8",
  "current_issue": "2026350",
  "predict_issue": "2026351",
  "single_prediction": { "红球_1": 2, "红球_2": 4, "...": 0 },
  "groups": [
    { "group": 1, "source": "kl8_analysis.py:fallback_random_sample(...)", "red": ["02", "04", "..."], "has_duplicate": false }
  ],
  "cal_nums": 10,
  "seed": 42,
  "algorithm": { "advanced_mode": 2, "feature_mode": "hybrid", "rule_filter": "soft", "copula_mode": "force", "advanced_solution_count": 0, "fallback_count": 1, "rule_dropped_count": 0 },
  "engine": "KittenCN/kl8-lottery-analyzer@46d98ba"
}
```

- 号码做合法性校验：`cal_nums` 个不重复、范围 01–80、升序。
- `source` 如实标注上游算法或回退随机采样；`advanced_solution_count` / `fallback_count` 记录高级候选是否被上游 `check_rate` 接受。
- `predict_issue` 由 `next_issue()` 按最新开奖日期 +1 天所在年份推算：跨年从 `YYYY001` 重新开始（如 2026351 的下一期为 2027001），不再做纯数字 +1；`check_upstream.py` 内置 4 个跨年用例做回归守卫，防止上游更新或脚本改动回退该修复。

`check` 是**滚动时间外**回测（默认最近 5 期，每期只用该期之前的历史重新跑上游分析，预测后与该期真实开奖做集合交集）：

- 随机基线用超几何分布：每期选 `k` 码与 20 个开奖号的重叠期望 `k×20/80`，方差 `k×p×(1−p)×(80−k)/79`；
- 报告每种子每期命中、均值、`z`、双侧 `p`；多种子合并时 `z` 以目标期数 `draws` 计（同一种子共用同一批目标期，不能当独立样本）；
- 判断规则：`|z| < 1.96`（p > 0.05）→ 与随机不可区分（`no_signal`）；`1.96 ≤ |z| < 2.58` → `weak`；`|z| ≥ 2.58` → `repeat`，也必须在互不重叠时间窗口独立复验。

## 已知限制

- 上游 `check_rate` 实测拒绝所有高级候选（彩研小莹回归：201 个候选 0 个通过），输出实为兜底随机采样；`source` 字段已如实标注。
- `--limit-line 50` 小于 Copula 所需 `min_draws=180`，Copula 采样会被上游跳过（日志有 WARNING）；需要 Copula 时用 `--limit-line 200` 以上。
- 500.com XML 只覆盖 2021313 起；2020001–2021312 为 17500.cn 单源历史，已在 `verify.json` 如实标注。
- 阈值（`|z|` 判定）未做多重比较校正；结论按「无信号」理解。

## 排错

| 症状 | 原因与处理 |
| --- | --- |
| `上游代码不在` | 先跑 `python scripts/lottery_analyzer.py setup` |
| `还没有数据` | 先跑 `python scripts/lottery_analyzer.py data` |
| `双源号码不一致` / `最新期不一致` | 两站数据尚未同步，稍后重试 |
| `补丁目标未找到` | 上游可能已改代码，运行 `python scripts/check_upstream.py` 核对补丁锚点 |
| `analyze 输出: 号码个数` | 上游结果列数与 `--cal-nums` 不符，检查日志 |
| 装依赖卡住或 wheel 不兼容 | 确认走的是 `work/.venv` 的 Python 3.11，不是系统 Python |
