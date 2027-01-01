#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上游变更检查：对比 upstream.lock.json 与本项目依赖的 KittenCN/kl8-lottery-analyzer HEAD。

退出码：
    0   上游无变化
    10  上游有新提交（需要人工/Agent 判断是否适配）
    1   检查失败（网络、git、锁文件损坏等）

用法：
    python scripts/check_upstream.py            # 只检查
    python scripts/check_upstream.py --json     # 机器可读输出
    python scripts/check_upstream.py --update   # 检查通过后把新 HEAD 写回锁文件
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lottery_analyzer import PATCHES, PINNED_SHA, REPO_URL, UPSTREAM_BRANCH  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "upstream.lock.json"
API = "https://api.github.com/repos/KittenCN/kl8-lottery-analyzer"
RAW = "https://raw.githubusercontent.com/KittenCN/kl8-lottery-analyzer"

# 这些文件一变，我们就要重新评估：补丁目标、依赖栈、配置
WATCHED = (
    "src/analysis/kl8_analysis.py",
    "src/analysis/shared_download.py",
    "src/analysis/copula_sampler.py",
    "src/analysis/feature_enhancer.py",
    "src/analysis/mutual_information.py",
    "src/analysis/rule_miner.py",
    "src/analysis/shared_utils.py",
    "src/analysis/analysis_metrics.py",
    "src/config.py",
    "src/data_fetcher.py",
    "src/common.py",
    "config/config.yaml",
    "requirements.txt",
    "scripts/train_graph_embeddings.py",
    "scripts/get_data.py",
)

EXIT_OK, EXIT_ERROR, EXIT_CHANGED = 0, 1, 10


def log(msg: str) -> None:
    print(msg, flush=True)


def remote_head() -> str:
    try:
        out = subprocess.run(
            ["git", "ls-remote", "--heads", REPO_URL, UPSTREAM_BRANCH],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout.strip()
        if out:
            return out.split()[0]
    except (subprocess.SubprocessError, OSError):
        pass
    req = urllib.request.Request(f"{API}/commits/{UPSTREAM_BRANCH}", headers={"User-Agent": "lottery-analyzer-skill"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)["sha"]


def fetch(url: str, attempts: int = 3) -> bytes:
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "lottery-analyzer-skill"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i + 1 < attempts:
                time.sleep(2 * (i + 1))
    raise last  # type: ignore[misc]


def compare(old: str, new: str) -> dict:
    data = json.loads(fetch(f"{API}/compare/{old}...{new}").decode("utf-8", "replace"))
    commits = [
        {
            "sha": c["sha"][:7],
            "date": c["commit"]["committer"]["date"],
            "message": (c["commit"]["message"] or "").splitlines()[0],
        }
        for c in data.get("commits", [])
    ]
    files = [f["filename"] for f in data.get("files", [])]
    return {"commits": commits, "files": files}


def load_lock() -> dict:
    return json.loads(LOCK.read_text(encoding="utf-8"))


def check_cross_year_fix() -> dict:
    """回归守卫：next_issue 跨年修复必须存在且通过 4 个用例（上游更新或脚本改动不得回退）。"""
    try:
        from lottery_analyzer import next_issue

        cases = [
            ("2026351", "2026-12-31", "2027001"),
            ("2026350", "2026-12-30", "2026351"),
            ("2026151", "2026-12-31", "2027001"),
            ("2025120", "2025-12-31", "2026001"),
        ]
        for latest_issue, latest_date, expected in cases:
            got = next_issue(latest_issue, latest_date)
            if got != expected:
                return {
                    "ok": False,
                    "error": f"next_issue({latest_issue}, {latest_date}) = {got}，应为 {expected}",
                }
        src = Path(__file__).with_name("lottery_analyzer.py").read_text(encoding="utf-8")
        if "predict_issue = next_issue(latest_issue, latest_date)" not in src:
            return {
                "ok": False,
                "error": "lottery_analyzer.py 的 cmd_analyze 未调用 next_issue(latest_issue, latest_date)",
            }
        return {"ok": True, "cases": len(cases)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args()

    guard = check_cross_year_fix()
    if not guard["ok"]:
        print(f"跨年 next_issue 修复校验失败：{guard['error']}", file=sys.stderr)
        return EXIT_ERROR

    lock = load_lock()
    pinned = lock.get("sha") or PINNED_SHA
    head = remote_head()
    result: dict = {
        "checked_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "upstream": REPO_URL,
        "branch": UPSTREAM_BRANCH,
        "pinned": pinned,
        "remote_head": head,
        "changed": head != pinned,
        "exit_code": EXIT_OK,
        "cross_year_fix": guard,
    }
    if head == pinned:
        if args.json:
            log(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            log(f"上游无变化：{head[:7]}")
        return EXIT_OK

    result["exit_code"] = EXIT_CHANGED
    try:
        diff = compare(pinned, head)
        result["compare"] = diff
        changed = set(diff["files"])
        result["watched_touched"] = sorted(changed & set(WATCHED))
        result["patch_targets_touched"] = sorted(
            {p[0] for p in PATCHES if p[0] in changed}
        )
    except Exception as exc:  # noqa: BLE001
        result["compare_error"] = str(exc)

    if args.update:
        lock["sha"] = head
        lock["checked_at"] = result["checked_at"]
        LOCK.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result["lock_updated"] = True
    if args.json:
        log(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        log(f"上游有新提交：{pinned[:7]} → {head[:7]}")
        for c in result.get("compare", {}).get("commits", []):
            log(f"  {c['sha']} {c['date']} {c['message']}")
        if result.get("watched_touched"):
            log("触及关注文件：" + ", ".join(result["watched_touched"]))
        if result.get("patch_targets_touched"):
            log("触及补丁目标（需重新评估）：" + ", ".join(result["patch_targets_touched"]))
        if args.update:
            log(f"已把 upstream.lock.json 更新为 {head}")
    return EXIT_CHANGED


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"检查失败：{exc}", file=sys.stderr)
        raise SystemExit(EXIT_ERROR)
