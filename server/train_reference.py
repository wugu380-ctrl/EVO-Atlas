"""Offline research candidates. Standard library only. No server or driver imports."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
from itertools import groupby
import json
import os
from pathlib import Path
import re
import sqlite3
from statistics import median
import struct
import tempfile


MIN_ROWS = 30
FORMAT = "atlas-offline-research-v1"
REPORT = "research_candidates.json"
SEGMENTS = 64
SPEED = struct.Struct("<64H")


def _unique_laps(group, rows):
    """Deduplicate on the actual fitting data, even when original throttle traces differed."""
    if not isinstance(group, str) or not re.fullmatch("[0-9a-f]{64}", group):
        raise ValueError("无效的分组")
    samples = {}
    prefix = b"atlas-split-v1\0" + group.encode("ascii")
    for _, ms, speed, brake in rows:
        if (type(ms) is not int or not 1000 <= ms <= 86400000 or type(speed) is not bytes
                or len(speed) != SPEED.size or type(brake) is not bytes or len(brake) != SEGMENTS):
            raise ValueError("圈次记录格式错误")
        v = SPEED.unpack(speed)
        if max(v) > 550 or max(brake) > 100:
            raise ValueError("圈次记录越界")
        key = hashlib.sha256(prefix + ms.to_bytes(4, "little") + speed + brake).digest()
        samples[key] = (ms, v, brake)
    return [samples[key] for key in sorted(samples)]


def _curve(laps):
    return tuple([round(median(row[index][j] for row in laps)) for j in range(SEGMENTS)]
                 for index in (1, 2))


def _fit(training):
    """Fit one robust local constant at the typical pace of the faster training half."""
    times = sorted(row[0] for row in training)
    target = round(median(times[:len(times) // 2]))
    distances = sorted(abs(t - target) for t in times)
    radius = distances[max(9, len(times) // 3) - 1]
    neighbors = [row for row in training if abs(row[0] - target) <= radius]
    return target, _curve(neighbors), _curve(training)


def _errors(curve, holdout):
    # Compare unrounded sums of absolute errors. Both predictions are fixed before scoring.
    return tuple(sum(abs(actual - predicted) for row in holdout
                     for actual, predicted in zip(row[index], values))
                 for index, values in enumerate(curve, start=1))


def _evaluate(group, training, holdout):
    target, proposed, baseline = _fit(training)
    candidate_error = _errors(proposed, holdout)
    base_error = _errors(baseline, holdout)
    if candidate_error == base_error or any(a > b for a, b in zip(candidate_error, base_error)):
        return None

    def mae(errors):
        return dict(speed_kmh=errors[0] / (SEGMENTS * len(holdout)),
                    brake_points=errors[1] / (SEGMENTS * len(holdout)))

    return dict(group=group, train_count=len(training), holdout_count=len(holdout),
                target_ms=target, speed_kmh=proposed[0], brake_percent=proposed[1],
                validation_mae=mae(candidate_error), baseline_mae=mae(base_error))


def _analyze(db):
    report = dict(format=FORMAT, status="complete", candidates=[],
                  rejected={"too_few": 0, "no_improvement": 0})
    rows = db.execute("SELECT group_id, ms, speed, brake FROM laps ORDER BY group_id")
    for group, batch in groupby(rows, key=lambda row: row[0]):
        laps = _unique_laps(group, batch)
        if len(laps) < MIN_ROWS:
            report["rejected"]["too_few"] += 1
            continue
        n = len(laps) // 5
        result = _evaluate(group, laps[n:], laps[:n])
        if result is None:
            report["rejected"]["no_improvement"] += 1
        else:
            report["candidates"].append(result)
    return report


def _replace(path, report):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     prefix=".atlas-research-", delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(report, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def train(database):
    """Rebuild the one managed report beside the source DB. Do not retain previous versions."""
    source = Path(database).absolute()
    output = source.with_name(REPORT)
    if source == output or source.is_symlink() or output.is_symlink():
        raise ValueError("需要本地数据库普通文件")
    if output.exists():
        old = json.loads(output.read_text("utf-8"))
        if not isinstance(old, dict) or old.get("format") != FORMAT:
            raise ValueError("同名文件并非本工具的报告，已停止")
        # Never serve a stale accepted group after withdrawal, including on read failures.
        _replace(output, dict(format=FORMAT, status="incomplete", candidates=[]))
    if not source.is_file():
        raise FileNotFoundError("找不到本地圈速数据库")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA temp_store = MEMORY")
        report = _analyze(db)
    _replace(output, report)
    return report


def main():
    cli = argparse.ArgumentParser(description="离线拟合本机研究候选，仅在数据库同目录生成汇总")
    cli.add_argument("--database", type=Path, default=Path(__file__).with_name("atlas.sqlite3"))
    args = cli.parse_args()
    try:
        result = train(args.database)
    except (OSError, ValueError, sqlite3.Error) as exc:
        cli.exit(1, f"无法生成研究候选（{type(exc).__name__}），请检查本机数据库与目录权限。\n")
    counts = result["rejected"]
    print(f"候选 {len(result['candidates'])} 组，样本不足 {counts['too_few']} 组，"
          f"未优于基准 {counts['no_improvement']} 组。")


if __name__ == "__main__":
    main()
