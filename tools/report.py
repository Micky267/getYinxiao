#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""体检报告：读 sfx/manifest.jsonl，输出条数、许可证分布、时长、体积、重复项。

用法: python tools/report.py [--out sfx]
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="sfx")
    args = ap.parse_args()

    root = Path(args.out)
    manifest = root / "manifest.jsonl"
    if not manifest.exists():
        print(f"没有找到 {manifest}")
        return 1

    recs = [json.loads(l) for l in manifest.read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"总数: {len(recs)}")

    by_cat = Counter()
    by_lic = Counter()
    by_src = Counter()
    dur = defaultdict(list)
    total_bytes = 0
    missing = 0

    for r in recs:
        path = Path(r["local_path"])
        cat = path.parts[1] if len(path.parts) > 2 else "(root)"
        by_cat[cat] += 1
        by_lic[(r.get("license") or "?").lower()] += 1
        by_src[r.get("source") or "?"] += 1
        total_bytes += int(r.get("bytes") or 0)
        if r.get("duration"):
            dur[cat].append(int(r["duration"]) / 1000)
        if not path.exists():
            missing += 1

    print(f"体积: {total_bytes / 1024 / 1024:.1f} MB")
    print(f"缺失文件: {missing}")
    print("\n分类:")
    for cat, n in sorted(by_cat.items(), key=lambda kv: -kv[1]):
        ds = dur.get(cat) or [0]
        avg = sum(ds) / len(ds)
        print(f"  {cat:<10} {n:>4}  平均时长 {avg:5.1f}s  最短 {min(ds):5.1f}s  最长 {max(ds):6.1f}s")
    print("\n许可证:")
    for lic, n in sorted(by_lic.items(), key=lambda kv: -kv[1]):
        print(f"  {lic:<8} {n:>4}")
    print("\n来源:")
    for src, n in sorted(by_src.items(), key=lambda kv: -kv[1]):
        print(f"  {src:<12} {n:>4}")

    dup = Counter(r.get("sha256") for r in recs)
    dupes = {k: v for k, v in dup.items() if v > 1 and k}
    if dupes:
        print(f"\n! 内容重复 {len(dupes)} 组（同一音频多个落地页）")
    else:
        print("\n无内容重复")

    bad = [r for r in recs if not r.get("creator")]
    if bad:
        print(f"! 缺作者字段 {len(bad)} 条（CC BY 需署名）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
