#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lottery-analyzer 驱动：克隆 KittenCN/kl8-lottery-analyzer → 打补丁 → 建 py3.11 环境 → 抓数/分析/诚实回测。

用法：
    python lottery_analyzer.py setup
    python lottery_analyzer.py data
    python lottery_analyzer.py analyze --cal-nums 10 --groups 1 --mode hybrid --seed 42
    python lottery_analyzer.py check --draws 5 --seeds 42,43,44
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path

REPO_URL = "https://github.com/KittenCN/kl8-lottery-analyzer.git"
UPSTREAM_BRANCH = "main"
PINNED_SHA = "46d98bab9259b8b46fcd8b76f54414c0de1193ba"
UPSTREAM_NAME = "KittenCN/kl8-lottery-analyzer"

SKILL_DIR = Path(__file__).resolve().parent.parent
LOCK_FILE = SKILL_DIR / "upstream.lock.json"
HOME = Path(os.environ.get("LOTTERY_KL8_HOME") or (SKILL_DIR / "work")).expanduser().resolve()
REPO = HOME / "repo"
VENV = HOME / ".venv"
LOGS = HOME / "logs"
RUNS = HOME / "runs"
DATA_DIR = HOME / "data" / "kl8"
DATA_FILE = DATA_DIR / "data.csv"
VERIFY_FILE = DATA_DIR / "verify.json"
DATA_CACHE = HOME / "data_cache"
GRAPH_CACHE = DATA_CACHE / "graph_embeddings.npz"
PYTHON = VENV / "bin" / "python"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 默认轻量参数（命令行可覆盖）
DEFAULT_CAL_NUMS = 10
DEFAULT_GROUPS = 1
DEFAULT_MODE = "hybrid"
DEFAULT_ADVANCED_MODE = 2
DEFAULT_SEED = 42
DEFAULT_LIMIT_LINE = 50
DEFAULT_DRAWS = 5
DEFAULT_SEEDS = "42,43,44"

KL8_POPULATION = 80
KL8_DRAW_COUNT = 20
KEEP_COLUMNS = [f"红球_{i}" for i in range(1, KL8_DRAW_COUNT + 1)]

# ---------------------------------------------------------------------------
# 上游缺陷修复：(文件, 旧片段, 新片段, 说明)
# 所有补丁都在运行时 clone 下来的本机副本上应用，不把上游源码放进技能仓库。
# ---------------------------------------------------------------------------
PATCHES = [
    (
        "src/analysis/kl8_analysis.py",
        '''ori_data = pd.read_csv("{}{}".format(name_path[name]["path"], data_file_name))
ori_numpy = ori_data.drop(ori_data.columns[0], axis=1).to_numpy()''',
        '''_kl8_data_path = os.environ.get("LOTTERY_KL8_DATA") or "{}{}".format(name_path[name]["path"], data_file_name)
ori_data = pd.read_csv(_kl8_data_path)
ori_numpy = ori_data.to_numpy()
_seed_raw = os.environ.get("LOTTERY_SEED")
if _seed_raw:
    import numpy as _np
    random.seed(int(_seed_raw))
    _np.random.seed(int(_seed_raw))''',
        "保留期号列（上游丢弃期号导致指标跳过首号、Copula/互信息直接失败）；支持 LOTTERY_KL8_DATA 数据覆盖与 LOTTERY_SEED 固定种子",
    ),
    (
        "src/analysis/shared_download.py",
        '''    if download_flag != 1:
        return
    # 兼容脚本直跑的相对/绝对导入''',
        '''    if download_flag != 1:
        return
    if __import__("os").environ.get("LOTTERY_KL8_SKIP_DOWNLOAD") == "1":
        _root = Path(__file__).resolve().parents[2]
        if (_root / "data" / name / "data.csv").exists():
            return
    # 兼容脚本直跑的相对/绝对导入''',
        "train-graph 复用本地已双源核验的数据，不触发上游旧抓取流程（上游 data_fetcher 的 kl8 历史地址已 404）",
    ),
]


def now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def next_issue(latest_issue: str, latest_date: str | None = None) -> str:
    """推算下一期期号：年份取自最新开奖日期+1天（缺失时用北京时间当前年份），跨年从 YYYY001 重新开始。"""
    if not (latest_issue.isdigit() and len(latest_issue) == 7):
        raise ValueError(f"期号格式异常：{latest_issue}")
    year = int(latest_issue[:4])
    seq = int(latest_issue[4:])
    next_year: int | None = None
    if latest_date:
        try:
            d = datetime.strptime(latest_date[:10], "%Y-%m-%d").date()
            next_year = (d + timedelta(days=1)).year
        except ValueError:
            next_year = None
    if next_year is None:
        now = datetime.now(timezone(timedelta(hours=8)))
        next_year = now.year if now.year > year else year
    if next_year > year:
        return f"{next_year}001"
    if seq >= 999:
        raise ValueError(f"期号序号异常：{latest_issue}")
    return f"{year}{seq + 1:03d}"


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def die(msg: str, code: int = 1) -> "NoReturn":  # type: ignore[name-defined]
    print(f"错误：{msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


def run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 600,
    quiet: bool = False,
) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    merged["PYTHONIOENCODING"] = "utf-8"
    if env:
        merged.update(env)
    if not quiet:
        log("$ " + " ".join(cmd))
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=merged,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def apply_patches() -> list[str]:
    applied = []
    for rel, old, new, desc in PATCHES:
        path = REPO / rel
        if not path.exists():
            die(f"补丁目标不存在：{rel}（上游可能已改版）")
        text = path.read_text(encoding="utf-8")
        if new in text:
            continue
        if old not in text:
            die(f"补丁目标未找到：{rel} —— {desc}；请运行 scripts/check_upstream.py 核对上游变动")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
        applied.append(f"{rel}: {desc}")
    return applied


def ensure_repo() -> None:
    if not (REPO / ".git").exists():
        if REPO.exists():
            shutil.rmtree(REPO)
        HOME.mkdir(parents=True, exist_ok=True)
        r = run(["git", "clone", REPO_URL, str(REPO)], timeout=600)
        if r.returncode != 0:
            die(f"克隆上游失败：{r.stderr.strip()[-400:]}")
    head = run(["git", "-C", str(REPO), "rev-parse", "HEAD"], quiet=True).stdout.strip()
    if head != PINNED_SHA:
        r = run(["git", "-C", str(REPO), "fetch", "--depth", "1", "origin", PINNED_SHA], quiet=True)
        if r.returncode != 0:
            run(["git", "-C", str(REPO), "fetch", "origin"], quiet=True)
        r = run(["git", "-C", str(REPO), "checkout", "--force", PINNED_SHA], quiet=True)
        if r.returncode != 0:
            die(f"切换上游提交 {PINNED_SHA[:7]} 失败：{r.stderr.strip()[-400:]}")
    head = run(["git", "-C", str(REPO), "rev-parse", "HEAD"], quiet=True).stdout.strip()
    if head != PINNED_SHA:
        die(f"上游副本提交不是锁定的 {PINNED_SHA[:7]}，实际 {head[:7]}")


def ensure_dirs() -> None:
    for p in (HOME, LOGS, RUNS, DATA_DIR, HOME / "results", DATA_CACHE):
        p.mkdir(parents=True, exist_ok=True)
    # 让上游仓库内相对路径指向 HOME 下共享目录
    for name, target in (("data", "data"), ("results", "results"), ("logs", "logs"), ("data_cache", "data_cache")):
        link = REPO / name
        dst = HOME / target
        if link.is_symlink():
            if link.resolve() != dst.resolve():
                link.unlink()
                link.symlink_to(Path("..") / target, target_is_directory=True)
        elif link.exists():
            if link.is_dir() and not any(link.iterdir()):
                link.rmdir()
                link.symlink_to(Path("..") / target, target_is_directory=True)
        else:
            link.symlink_to(Path("..") / target, target_is_directory=True)


def cmd_setup(args: argparse.Namespace) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    ensure_repo()
    applied = apply_patches()
    ensure_dirs()

    if not (VENV / "bin" / "python").exists():
        r = run(["uv", "venv", "--python", "3.11", str(VENV)], timeout=300)
        if r.returncode != 0:
            die(f"创建 Python 3.11 虚拟环境失败（需要 uv）：{r.stderr.strip()[-400:]}")

    r = run(
        ["uv", "pip", "install", "--python", str(PYTHON), "-r", str(REPO / "requirements.txt")],
        timeout=900,
    )
    if r.returncode != 0:
        die(f"安装上游依赖失败：{r.stderr.strip()[-500:]}")
    r = run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(PYTHON),
            "--index-url",
            "https://download.pytorch.org/whl/cpu",
            "torch",
        ],
        timeout=900,
    )
    if r.returncode != 0:
        die(f"安装 CPU 版 torch 失败：{r.stderr.strip()[-500:]}")

    # 与 make setup 等价：建 data/kl8、results、logs 等目录（上面 ensure_dirs 已建）
    if not DATA_FILE.exists():
        log("本地还没有快乐8数据，先抓取全量并双源核验…")
        fetch_data()

    # 与 make train-graph 等价：训练共现图嵌入缓存
    if not GRAPH_CACHE.exists():
        log("训练共现图嵌入缓存（train-graph）…")
        r = run(
            [
                str(PYTHON),
                "scripts/train_graph_embeddings.py",
                "--lottery",
                "kl8",
                "--output",
                str(GRAPH_CACHE),
            ],
            cwd=REPO,
            env={"LOTTERY_KL8_SKIP_DOWNLOAD": "1"},
            timeout=1800,
        )
        if r.returncode != 0:
            die(f"train-graph 失败：{(r.stderr or r.stdout).strip()[-500:]}")
        (LOGS / "train_graph.log").write_text(r.stdout + "\n" + r.stderr, encoding="utf-8")

    versions = run(
        [
            str(PYTHON),
            "-c",
            "import json, numpy, pandas, scipy, sklearn, torch, yaml; "
            "print(json.dumps({'python': __import__('sys').version.split()[0], 'numpy': numpy.__version__, "
            "'pandas': pandas.__version__, 'scipy': scipy.__version__, 'sklearn': sklearn.__version__, "
            "'torch': torch.__version__, 'pyyaml': yaml.__version__}))",
        ],
        quiet=True,
    )
    info = {
        "repo": REPO_URL,
        "commit": PINNED_SHA,
        "home": str(HOME),
        "repo_dir": str(REPO),
        "python": str(PYTHON),
        "patches_applied_now": applied,
        "data_file": str(DATA_FILE),
        "data_exists": DATA_FILE.exists(),
        "graph_cache": str(GRAPH_CACHE),
        "graph_cache_exists": GRAPH_CACHE.exists(),
        "versions": json.loads(versions.stdout) if versions.returncode == 0 else versions.stderr.strip(),
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# 数据抓取与双源核验
# ---------------------------------------------------------------------------
def http_get(url: str, referer: str, timeout: int = 45, retries: int = 4) -> str:
    last = None
    for i in range(retries):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": referer,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return raw.decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i + 1 < retries:
                time.sleep(3 * (i + 1))
    raise RuntimeError(f"请求失败 {url}: {last}")


def _validate_numbers(nums: list[int], where: str, expected_count: int = KL8_DRAW_COUNT) -> list[int]:
    if len(nums) != expected_count:
        raise ValueError(f"{where}: 号码个数 {len(nums)} != {expected_count}")
    if len(set(nums)) != len(nums):
        raise ValueError(f"{where}: 号码有重复")
    if any(n < 1 or n > KL8_POPULATION for n in nums):
        raise ValueError(f"{where}: 号码超出 01-80")
    return sorted(nums)


def fetch_500_xml() -> dict[str, dict]:
    url = "https://kaijiang.500.com/static/info/kaijiang/xml/kl8/list.xml"
    text = http_get(url, "https://kaijiang.500.com/", timeout=60)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise RuntimeError(f"500.com XML 解析失败：{exc}") from exc
    out: dict[str, dict] = {}
    for row in root.findall(".//row"):
        issue = (row.get("expect") or "").strip()
        code = (row.get("opencode") or "").strip()
        if not issue.isdigit() or len(issue) != 7 or not code:
            continue
        nums = _validate_numbers([int(x) for x in code.split(",")], f"500.com {issue}")
        out[issue] = {"numbers": nums, "date": (row.get("opentime") or "")[:10]}
    if not out:
        raise RuntimeError("500.com XML 未解析到任何期号")
    return out


def fetch_17500() -> tuple[dict[str, dict], str]:
    errors = []
    for url in (
        "https://data.17500.cn/kl8_asc.txt",
        "https://data.17500.cn/kl8_desc.txt",
        "https://kl8.17500.cn/data/kl81000.txt",
    ):
        try:
            text = http_get(url, "https://www.17500.cn/", timeout=90)
            out: dict[str, dict] = {}
            for line in text.splitlines():
                parts = line.split()
                if len(parts) < 22 or not parts[0].isdigit() or len(parts[0]) != 7:
                    continue
                nums = _validate_numbers([int(x) for x in parts[2:22]], f"17500.cn {parts[0]}")
                out[parts[0]] = {"numbers": nums, "date": parts[1]}
            if len(out) >= 1000:
                return out, url
            errors.append(f"{url}: 仅解析到 {len(out)} 期")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
    raise RuntimeError("17500.cn 全量数据抓取失败：" + "；".join(errors))


def fetch_data(out_path: Path | None = None) -> dict:
    out_path = out_path or DATA_FILE
    log("抓取 500.com 快乐8开奖 XML…")
    d500 = fetch_500_xml()
    log(f"500.com 解析到 {len(d500)} 期（{min(d500)}–{max(d500)}）")
    log("抓取 17500.cn 快乐8全量历史文本…")
    d175, url175 = fetch_17500()
    log(f"17500.cn 解析到 {len(d175)} 期（{min(d175)}–{max(d175)}）")

    latest175 = max(d175)
    latest500 = max(d500)
    if latest175 not in d500:
        raise RuntimeError(
            f"最新期无法双源核验：17500.cn 最新 {latest175}，500.com 最新 {latest500}（请稍后重试，两边尚未同步）"
        )
    if latest500 != latest175:
        raise RuntimeError(f"两站最新期不一致：500.com={latest500} / 17500.cn={latest175}")

    common = sorted(set(d500) & set(d175))
    only500 = sorted(set(d500) - set(d175))
    only175 = sorted(set(d175) - set(d500))
    num_diff, date_diff = [], []
    for issue in common:
        if d500[issue]["numbers"] != d175[issue]["numbers"]:
            num_diff.append({"issue": issue, "500": d500[issue]["numbers"], "17500": d175[issue]["numbers"]})
        if d500[issue]["date"] and d175[issue]["date"] and d500[issue]["date"] != d175[issue]["date"]:
            date_diff.append({"issue": issue, "500": d500[issue]["date"], "17500": d175[issue]["date"]})
    if num_diff:
        raise RuntimeError(f"双源号码不一致 {len(num_diff)} 期，示例：{num_diff[:3]}")
    if only500:
        raise RuntimeError(f"500.com 有而 17500.cn 缺少的期号 {len(only500)} 个，示例：{only500[:5]}")
    oldest_common = min(common)
    unexpected_only175 = [i for i in only175 if i >= oldest_common]
    if unexpected_only175:
        raise RuntimeError(f"17500.cn 在双源重叠区间内多出期号：{unexpected_only175[:5]}")

    merged = {**d175, **d500}
    rows = sorted(merged.items(), key=lambda kv: int(kv[0]), reverse=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["期数", *KEEP_COLUMNS])
        for issue, item in rows:
            w.writerow([issue, *[f"{n:02d}" for n in item["numbers"]]])
    tmp.replace(out_path)

    latest = rows[0]
    meta = {
        "fetched_at": now_iso(),
        "sources": {
            "500": "https://kaijiang.500.com/static/info/kaijiang/xml/kl8/list.xml",
            "17500": url175,
        },
        "total_issues": len(rows),
        "range": [rows[-1][0], rows[0][0]],
        "latest": {
            "issue": latest[0],
            "date": latest[1]["date"],
            "numbers": [f"{n:02d}" for n in latest[1]["numbers"]],
        },
        "overlap_verified": len(common),
        "overlap_range": [min(common), max(common)],
        "number_differences": len(num_diff),
        "date_differences": len(date_diff),
        "only_500": len(only500),
        "only_17500_older_single_source": len(only175),
        "only_17500_range": [min(only175), max(only175)] if only175 else None,
        "date_diff_examples": date_diff[:10],
        "note": "重叠区间逐期比对期号、20 个号码与开奖日期；仅 17500.cn 有的更早期号属于单源历史，已在报告中如实标注。",
        "data_file": str(out_path),
    }
    VERIFY_FILE.parent.mkdir(parents=True, exist_ok=True)
    VERIFY_FILE.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    download_meta = {
        "code": "kl8",
        "total_issues": len(rows),
        "saved_path": str(out_path),
        "timestamp": meta["fetched_at"],
    }
    (out_path.parent / "download_meta.json").write_text(
        json.dumps(download_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return meta


def cmd_data(args: argparse.Namespace) -> None:
    out_path = Path(args.out).expanduser().resolve() if args.out else DATA_FILE
    meta = fetch_data(out_path)
    print(json.dumps(meta, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# 上游分析调用
# ---------------------------------------------------------------------------
def read_draws(path: Path) -> list[tuple[str, list[int]]]:
    rows: list[tuple[str, list[int]]] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header or header[0] != "期数" or len(header) < 21:
            raise ValueError(f"数据文件表头不符合 KittenCN 快乐8格式：{path}")
        for row in reader:
            if not row or not row[0].strip():
                continue
            issue = row[0].strip()
            nums = [int(x) for x in row[1:21]]
            rows.append((issue, _validate_numbers(nums, f"data {issue}")))
    if not rows:
        raise ValueError(f"数据文件为空：{path}")
    return rows


def _write_slice(path: Path, rows: list[tuple[str, list[int]]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["期数", *KEEP_COLUMNS])
        for issue, nums in rows:
            w.writerow([issue, *[f"{n:02d}" for n in nums]])


def _parse_result_csv(path: Path, cal_nums: int) -> list[list[int]]:
    rows: list[list[int]] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header or len(header) != cal_nums:
            raise ValueError(f"结果文件列数异常：{path}")
        for row in reader:
            if not row:
                continue
            nums = [int(x) for x in row if x.strip() != ""]
            if len(nums) != cal_nums:
                continue
            if len(set(nums)) != cal_nums or any(n < 1 or n > KL8_POPULATION for n in nums):
                raise ValueError(f"上游输出号码非法：{nums}")
            rows.append(sorted(nums))
    return rows


def run_upstream(
    *,
    data_path: Path,
    cal_nums: int,
    groups: int,
    mode: str,
    advanced_mode: int,
    seed: int,
    limit_line: int,
    timeout: int,
    tag: str,
) -> dict:
    if not PYTHON.exists():
        die("还没建好运行环境：先运行 python scripts/lottery_analyzer.py setup")
    script = REPO / "src" / "analysis" / "kl8_analysis.py"
    if not script.exists():
        die("上游代码不在：先运行 python scripts/lottery_analyzer.py setup")

    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    run_dir = RUNS / f"run_{tag}_{ts}_{os.getpid()}"
    run_dir.mkdir(parents=True, exist_ok=True)
    if DATA_CACHE.exists():
        try:
            (run_dir / "data_cache").symlink_to(DATA_CACHE, target_is_directory=True)
        except FileExistsError:
            pass
    results_dir = run_dir / f"results_{tag}"
    log_path = LOGS / f"{tag}_{ts}.log"

    cmd = [
        str(PYTHON),
        str(script),
        "--name", "kl8",
        "--download", "0",
        "--cal_nums", str(cal_nums),
        "--total_create", str(groups),
        "--limit_line", str(limit_line),
        "--advanced_mode", str(advanced_mode),
        "--feature_mode", mode,
        "--rule_filter", "soft",
        "--rule_support", "0.08",
        "--rule_confidence", "0.7",
        "--copula_mode", "force",
        "--copula_samples", "64",
        "--copula_shrinkage", "0.1",
        "--copula_seed", str(seed),
        "--simple_mode", "0",
        "--analysis_history", "1",
        "--path", tag,
    ]
    env = os.environ.copy()
    env.update(
        {
            "LOTTERY_SEED": str(seed),
            "LOTTERY_KL8_DATA": str(data_path),
            "LOTTERY_KL8_SKIP_DOWNLOAD": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONHASHSEED": str(seed),
        }
    )
    t0 = time.time()
    try:
        with log_path.open("w", encoding="utf-8") as logf:
            proc = subprocess.run(
                cmd,
                cwd=str(run_dir),
                env=env,
                stdout=logf,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
        duration = round(time.time() - t0, 2)
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            tail = re.sub(r"\r", "\n", log_text)[-800:]
            die(f"上游分析失败（exit={proc.returncode}），日志：{log_path}\n{tail}")
        csv_files = sorted(results_dir.glob("result_*.csv")) if results_dir.exists() else []
        if not csv_files:
            die(f"上游分析没有产出结果 CSV，日志：{log_path}")
        rows = _parse_result_csv(csv_files[0], cal_nums)
        if len(rows) < groups:
            die(f"上游只产出 {len(rows)} 组，少于请求的 {groups} 组；日志：{log_path}")
        advanced_count = len(re.findall(r"Advanced:\s*\[", log_text))
        rule_dropped = len(re.findall(r"规则过滤淘汰", log_text))
        return {
            "rows": rows[:groups],
            "duration_seconds": duration,
            "advanced_solution_count": min(advanced_count, groups),
            "rule_dropped_count": rule_dropped,
            "log": str(log_path),
        }
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def _source_label(advanced_mode: int, mode: str, advanced_used: int) -> str:
    if advanced_mode <= 0:
        return "kl8_analysis.py:standard"
    if advanced_used >= 1:
        return f"kl8_analysis.py:advanced_mode={advanced_mode}+feature_mode={mode}"
    return (
        f"kl8_analysis.py:fallback_random_sample"
        f"(advanced_mode={advanced_mode}+feature_mode={mode} 候选被上游 check_rate 拒绝)"
    )


def cmd_analyze(args: argparse.Namespace) -> None:
    if not (1 <= args.cal_nums <= 20):
        die("--cal-nums 需在 1–20 之间")
    if args.groups < 1 or args.groups > 20:
        die("--groups 需在 1–20 之间")
    if not DATA_FILE.exists():
        die(f"还没有数据：{DATA_FILE}；先运行 python scripts/lottery_analyzer.py data")

    draws = read_draws(DATA_FILE)
    latest_issue, _ = draws[0]
    latest_date = None
    if VERIFY_FILE.exists():
        try:
            verify_meta = json.loads(VERIFY_FILE.read_text(encoding="utf-8"))
            latest_meta = verify_meta.get("latest") or {}
            if str(latest_meta.get("issue")) == latest_issue:
                latest_date = latest_meta.get("date")
        except Exception:
            latest_date = None
    predict_issue = next_issue(latest_issue, latest_date)
    tag = f"analyze_{args.seed}_{os.getpid()}"
    result = run_upstream(
        data_path=DATA_FILE,
        cal_nums=args.cal_nums,
        groups=args.groups,
        mode=args.mode,
        advanced_mode=args.advanced_mode,
        seed=args.seed,
        limit_line=args.limit_line,
        timeout=args.timeout,
        tag=tag,
    )
    rows = result["rows"]
    for nums in rows:
        _validate_numbers(nums, "analyze 输出", args.cal_nums)
    first = rows[0]
    single = {f"红球_{i + 1}": int(n) for i, n in enumerate(first)}
    advanced_used = result["advanced_solution_count"]
    source_label = _source_label(args.advanced_mode, args.mode, advanced_used)
    groups = []
    for idx, nums in enumerate(rows, start=1):
        groups.append(
            {
                "group": idx,
                "source": source_label,
                "red": [f"{n:02d}" for n in nums],
                "has_duplicate": False,
            }
        )
    payload = {
        "name": "kl8",
        "game": "快乐8",
        "current_issue": latest_issue,
        "predict_issue": predict_issue,
        "single_prediction": single,
        "groups": groups,
        "cal_nums": args.cal_nums,
        "seed": args.seed,
        "algorithm": {
            "advanced_mode": args.advanced_mode,
            "feature_mode": args.mode,
            "rule_filter": "soft",
            "rule_support": 0.08,
            "rule_confidence": 0.7,
            "copula_mode": "force",
            "copula_samples": 64,
            "copula_shrinkage": 0.1,
            "limit_line": args.limit_line,
            "advanced_solution_count": advanced_used,
            "fallback_count": args.groups - advanced_used,
            "rule_dropped_count": result["rule_dropped_count"],
        },
        "engine": f"{UPSTREAM_NAME}@{PINNED_SHA[:7]}",
        "generated_at": now_iso(),
        "duration_seconds": result["duration_seconds"],
        "note": "号码完全来自上游 kl8_analysis.py 输出，未人工修改；仅作离线分析与娱乐，不构成投注建议。",
    }
    out_path = Path(args.json_out).expanduser().resolve() if args.json_out else (HOME / "pred_kl8_latest.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# 诚实回测：滚动时间外
# ---------------------------------------------------------------------------
def hypergeom_stats(cal_nums: int, population: int = KL8_POPULATION, successes: int = KL8_DRAW_COUNT) -> tuple[float, float]:
    p = successes / population
    mean = cal_nums * p
    var = cal_nums * p * (1 - p) * (population - cal_nums) / (population - 1)
    return mean, var


def _z_p(mean_obs: float, n: int, baseline_mean: float, baseline_var: float) -> tuple[float, float]:
    se = math.sqrt(baseline_var / n)
    z = (mean_obs - baseline_mean) / se if se > 0 else 0.0
    p = math.erfc(abs(z) / math.sqrt(2.0))
    return round(z, 4), round(p, 6)


def cmd_check(args: argparse.Namespace) -> None:
    if not (1 <= args.cal_nums <= 20):
        die("--cal-nums 需在 1–20 之间")
    if not DATA_FILE.exists():
        die(f"还没有数据：{DATA_FILE}；先运行 python scripts/lottery_analyzer.py data")
    seeds = [int(x) for x in args.seeds.split(",") if x.strip() != ""]
    if not seeds:
        die("--seeds 至少给一个整数种子")
    if args.draws < 1:
        die("--draws 至少为 1")
    draws = read_draws(DATA_FILE)
    if len(draws) < args.draws + args.limit_line + 5:
        die(f"历史数据太少（{len(draws)} 期），不足以做 {args.draws} 期滚动检验")

    baseline_mean, baseline_var = hypergeom_stats(args.cal_nums)
    base_sd = math.sqrt(baseline_var)
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    work = RUNS / f"check_{ts}_{os.getpid()}"
    work.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    per_seed: list[dict] = []
    t0 = time.time()
    try:
        for seed in seeds:
            seed_hits: list[int] = []
            for idx in range(args.draws):
                target_issue, actual = draws[idx]
                history = draws[idx + 1 :]  # 严格早于目标期
                slice_path = work / f"slice_{target_issue}.csv"
                _write_slice(slice_path, history)
                log(
                    f"[check] seed={seed} 目标期={target_issue} 训练期数={len(history)} "
                    f"（只用该期之前数据）…"
                )
                tag = f"check_{target_issue}_{seed}_{os.getpid()}"
                res = run_upstream(
                    data_path=slice_path,
                    cal_nums=args.cal_nums,
                    groups=1,
                    mode=args.mode,
                    advanced_mode=args.advanced_mode,
                    seed=seed,
                    limit_line=args.limit_line,
                    timeout=args.timeout,
                    tag=tag,
                )
                pred = res["rows"][0]
                hits = len(set(pred) & set(actual))
                seed_hits.append(hits)
                records.append(
                    {
                        "seed": seed,
                        "target_issue": target_issue,
                        "history_issues": len(history),
                        "predicted": [f"{n:02d}" for n in pred],
                        "actual": [f"{n:02d}" for n in actual],
                        "hits": hits,
                        "duration_seconds": res["duration_seconds"],
                    }
                )
            mean_hits = sum(seed_hits) / len(seed_hits)
            z, p = _z_p(mean_hits, len(seed_hits), baseline_mean, baseline_var)
            per_seed.append(
                {
                    "seed": seed,
                    "n": len(seed_hits),
                    "hits": seed_hits,
                    "mean_hits": round(mean_hits, 4),
                    "baseline_mean": round(baseline_mean, 4),
                    "z": z,
                    "p_two_sided": p,
                }
            )
        all_hits = [r["hits"] for r in records]
        mean_all = sum(all_hits) / len(all_hits)
        # 同一种子共用同一批目标期，跨种子不能当独立样本；总体 z 以目标期数 n=draws 计
        z_all, p_all = _z_p(mean_all, args.draws, baseline_mean, baseline_var)
        az = abs(z_all)
        if az < 1.96:
            verdict = "no_signal"
        elif az < 2.58:
            verdict = "weak"
        else:
            verdict = "repeat"
        payload = {
            "name": "kl8",
            "game": "快乐8",
            "protocol": "rolling_time_out",
            "cal_nums": args.cal_nums,
            "draws": args.draws,
            "seeds": seeds,
            "n_predictions": len(records),
            "baseline": {
                "method": "hypergeometric",
                "formula": f"{args.cal_nums}*20/80",
                "mean_hits": round(baseline_mean, 4),
                "variance": round(baseline_var, 4),
                "sd": round(base_sd, 4),
            },
            "mean_hits": round(mean_all, 4),
            "z": z_all,
            "p_two_sided": p_all,
            "verdict": verdict,
            "verdict_rule": "|z|<1.96 → no_signal；1.96≤|z|<2.58 → weak；|z|≥2.58 → repeat（仍需互不重叠时间窗口独立复验）",
            "per_seed": per_seed,
            "records": records,
            "algorithm": {
                "advanced_mode": args.advanced_mode,
                "feature_mode": args.mode,
                "limit_line": args.limit_line,
            },
            "engine": f"{UPSTREAM_NAME}@{PINNED_SHA[:7]}",
            "generated_at": now_iso(),
            "duration_seconds": round(time.time() - t0, 2),
            "note": "每一期只用该期之前的历史数据重新运行上游分析，再与该期真实开奖做集合交集；随机基线为超几何分布（均值 k×20/80）；多随机种子看分布，不挑最好看的一次。",
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out_path = Path(args.json_out).expanduser().resolve() if args.json_out else (HOME / "check_kl8_latest.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="快乐8（kl8）离线分析与诚实回测（KittenCN/kl8-lottery-analyzer）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("setup", help="克隆上游、打补丁、建 py3.11 环境、抓数并训练图嵌入缓存")

    pd = sub.add_parser("data", help="抓取快乐8全量历史数据并双源核验")
    pd.add_argument("--out", default=None, help="输出 CSV 路径，默认 <home>/data/kl8/data.csv")

    pa = sub.add_parser("analyze", help="运行上游分析并输出候选组合 JSON")
    pa.add_argument("--cal-nums", type=int, default=DEFAULT_CAL_NUMS, help="每组号码个数，默认 10")
    pa.add_argument("--groups", type=int, default=DEFAULT_GROUPS, help="输出组数，默认 1")
    pa.add_argument("--mode", default=DEFAULT_MODE, choices=["hybrid", "momentum", "cooccurrence"], help="上游 feature_mode，默认 hybrid")
    pa.add_argument("--advanced-mode", type=int, default=DEFAULT_ADVANCED_MODE, choices=[0, 1, 2], help="上游 advanced_mode，默认 2")
    pa.add_argument("--seed", type=int, default=DEFAULT_SEED, help="随机种子，默认 42")
    pa.add_argument("--limit-line", type=int, default=DEFAULT_LIMIT_LINE, help="上游统计历史期数，默认 50")
    pa.add_argument("--json-out", default=None, help="JSON 输出路径，默认 <home>/pred_kl8_latest.json")
    pa.add_argument("--timeout", type=int, default=900, help="单次上游分析超时秒数")

    pc = sub.add_parser("check", help="滚动时间外诚实回测（集合交集 + 超几何基线 + z/p + 多种子）")
    pc.add_argument("--draws", type=int, default=DEFAULT_DRAWS, help="最近多少期做检验，默认 5")
    pc.add_argument("--seeds", default=DEFAULT_SEEDS, help="逗号分隔的随机种子，默认 42,43,44")
    pc.add_argument("--cal-nums", type=int, default=DEFAULT_CAL_NUMS, help="每组号码个数，默认 10")
    pc.add_argument("--mode", default=DEFAULT_MODE, choices=["hybrid", "momentum", "cooccurrence"], help="上游 feature_mode，默认 hybrid")
    pc.add_argument("--advanced-mode", type=int, default=DEFAULT_ADVANCED_MODE, choices=[0, 1, 2], help="上游 advanced_mode，默认 2")
    pc.add_argument("--limit-line", type=int, default=DEFAULT_LIMIT_LINE, help="上游统计历史期数，默认 50")
    pc.add_argument("--json-out", default=None, help="JSON 输出路径，默认 <home>/check_kl8_latest.json")
    pc.add_argument("--timeout", type=int, default=900, help="单次上游分析超时秒数")
    return p


def main() -> None:
    args = build_parser().parse_args()
    if args.cmd == "setup":
        cmd_setup(args)
    elif args.cmd == "data":
        cmd_data(args)
    elif args.cmd == "analyze":
        cmd_analyze(args)
    elif args.cmd == "check":
        cmd_check(args)
    else:  # pragma: no cover
        die(f"未知命令：{args.cmd}")


if __name__ == "__main__":
    main()
