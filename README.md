# lottery-analyzer-skill

把开源项目 **[KittenCN/kl8-lottery-analyzer](https://github.com/KittenCN/kl8-lottery-analyzer)**（v1.4.0）的快乐8（kl8）离线分析与候选组合生成，变成一条可复现、可诚实回测的流程。

> **这不是预测器，也不是选号工具。** 快乐8 每期从 80 个号码里开出 20 个，开奖是独立随机事件。上游的特征增强、遗传算法、贝叶斯、Copula 采样、关联规则过滤是离线分析工具；本项目的价值是把它跑通，并用正确的统计口径看它到底有没有超出随机水平。

---

## 这是什么

一个技能（Skill）包 + 命令行驱动，把「建环境 → 抓全量历史数据并双源核验 → 生成候选组合 → 滚动时间外诚实回测」串成四条命令：

```bash
python scripts/lottery_analyzer.py setup     # 克隆上游 + 打补丁 + 建 Python 3.11 环境 + 抓数 + 训练图嵌入缓存
python scripts/lottery_analyzer.py data      # 抓取快乐8全量历史并双源核验
python scripts/lottery_analyzer.py analyze   # 默认 1 组 10 码「选十」候选，输出 JSON
python scripts/lottery_analyzer.py check     # 滚动时间外诚实回测（集合交集 + 超几何基线 + z/p + 多种子）
```

---

## 与上游的关系（重要）

**本项目不是上游的官方版本，与上游作者无关，也未获得其背书。**

| 项目 | 说明 |
| --- | --- |
| 上游仓库 | https://github.com/KittenCN/kl8-lottery-analyzer |
| 上游作者 | KittenCN |
| 上游版本 | v1.4.0（锁定提交 `46d98bab9259b8b46fcd8b76f54414c0de1193ba`） |
| 上游许可证 | **MIT** |
| 本项目性质 | 独立的外层编排、补丁与统计评估工具，**不包含上游代码** |

本项目**不复制、不打包、不再分发**上游的任何源码或数据。`setup` 命令在你本机**运行时**用 `git clone` 从上游地址拉一份副本到 `./work/repo`，并切换到锁定提交，那份副本只存在于你的机器上。详见 [NOTICE](NOTICE)。

---

## 与上游的差异（运行时补丁）

**1. 保留期号列**
上游 `kl8_analysis.py` 读数据时丢掉期号列，导致指标跳过首号、互信息与 Copula 直接报「需含期号+20个号码列」。补丁保留期号列，并支持 `LOTTERY_KL8_DATA` 指定数据文件、`LOTTERY_SEED` 固定随机种子。

**2. 修复数据抓取与自动下载**
上游 `data_fetcher` 的 kl8 历史地址已 404，`train-graph` 与自动下载会失败。`setup` 先抓本地双源核验数据；补丁让 `shared_download.ensure_data_available` 在 `LOTTERY_KL8_SKIP_DOWNLOAD=1` 且本地有数据时跳过旧下载。

**3. 双源数据核验**
`data` 同时抓 500.com 开奖 XML（覆盖 2021313 起约 1794 期）与 17500.cn 全量文本（约 2171 期，2020001 起），重叠区间逐期比对期号、20 个号码与开奖日期，不一致直接报错；2020001–2021312 为 17500.cn 单源历史，在 `verify.json` 中如实标注。

**4. 输出合法性校验**
`analyze` 校验 `cal_nums` 个号码不重复、范围 01–80、升序，并如实标注上游算法或回退随机采样。

**5. 诚实回测**
`check` 做滚动时间外检验：按时间顺序取最近 N 期，每期只用该期之前的历史重新跑上游分析，再与该期真实开奖做集合交集；随机基线为超几何分布（均值 `k×20/80`），给出 `z`、双侧 `p` 与多种子分布。

**6. 跨年期号推算**
`analyze` 的 `predict_issue` 由本地 `next_issue()` 按最新开奖日期 +1 天所在年份推算，跨年从 `YYYY001` 重新开始（如 2026351 → 2027001），不做纯数字 +1；`check_upstream.py` 内置 4 个跨年用例做回归守卫，防止上游更新或脚本改动回退该修复。

---

## 环境要求

- Python 3.11（由 `uv` 自动拉取）
- [`uv`](https://docs.astral.sh/uv/) 与 `git`
- 首次安装需下载依赖（实测虚拟环境约 1.3 GB，含 CPU 版 torch）
- 磁盘预留约 2 GB
- 抓数据需要能访问 `kaijiang.500.com`、`data.17500.cn`

工作目录默认 `./work`，可用环境变量 `LOTTERY_KL8_HOME` 覆盖，里面放 `repo/`、`.venv/`、`logs/`、`data/kl8/data.csv`、`data_cache/graph_embeddings.npz`、`runs/`。

---

## 安装与使用

```bash
git clone <本仓库地址>
cd lottery-analyzer-skill

python scripts/lottery_analyzer.py setup
python scripts/lottery_analyzer.py data
python scripts/lottery_analyzer.py analyze --cal-nums 10 --groups 1 --mode hybrid --seed 42
python scripts/lottery_analyzer.py check --draws 5 --seeds 42,43,44
```

`analyze` 输出 JSON（默认 `<home>/pred_kl8_latest.json`）：`name`、`game`、`current_issue`、`predict_issue`、`single_prediction`、`groups`（每组含 `source/red/has_duplicate`）、`cal_nums`、`seed`、`algorithm`、`engine`。

`check` 的结论规则：`|z| < 1.96`（p > 0.05）→ 与随机不可区分（`no_signal`）；`1.96 ≤ |z| < 2.58` → `weak`；`|z| ≥ 2.58` → `repeat`，也必须在互不重叠时间窗口独立复验。

---

## 目录结构

```
lottery-analyzer-skill/
├── SKILL.md
├── scripts/
│   ├── lottery_analyzer.py
│   ├── check_upstream.py
│   └── schedule-checks/
│       └── lottery-analyzer-skill.mjs
├── upstream.lock.json
├── README.md
├── README.en.md
├── LICENSE
├── NOTICE
└── .gitignore
```

运行时产生的 `work/` 全部被 `.gitignore` 排除，不会进入版本库。

---

## 跟踪上游更新

```bash
python scripts/check_upstream.py           # 检查：无变化退出 0，有变化退出 10
python scripts/check_upstream.py --json    # 机器可读
python scripts/check_upstream.py --update  # 确认兼容后把新 HEAD 写回锁文件
```

---

## 许可证与归属

- **本项目原创部分**（`SKILL.md`、`scripts/`、文档）：[MIT License](LICENSE)，`Copyright (c) 2026 chensida1996`。
- **上游** `KittenCN/kl8-lottery-analyzer`：**MIT**，版权归原作者 KittenCN 所有。其代码**不在本仓库内**，本项目许可**不覆盖、也不授予对上游代码的任何权利**。

---

## 免责声明

本项目仅用于**技术研究与娱乐**。彩票开奖是独立随机事件，历史数据不包含可用于预测未来的信息。本项目不提供号码推荐，也不构成任何投注建议。
