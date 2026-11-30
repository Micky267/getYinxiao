#!/usr/bin/env python3
"""按成品文件名重新生成 ATTRIBUTION.md 与 credits.csv。

`sfx_old/ATTRIBUTION.md` 里写的是抓取时的原始文件名，和实际发给用户的
`sfx_new/` 文件名对不上。本脚本用 build_report.json 的映射，把署名清单
改成成品层的路径，保证「清单里的文件名 = 安装包里的文件名」。

用法:
    python tools/make_attribution.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fetch_openverse as f


def load_manifest(path: Path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        lp = rec.get("local_path") or ""
        rows[os.path.basename(lp)] = rec
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--meta", default="sfx_old/manifest.jsonl")
    ap.add_argument("--report", default="sfx_new/build_report.json")
    ap.add_argument("--out", default="sfx_new")
    args = ap.parse_args(argv)

    meta = load_manifest(Path(args.meta))
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))

    records: list[dict] = []
    missing = 0
    for item in report:
        src = item.get("src")
        rec = meta.get(src)
        if not rec:
            missing += 1
            continue
        out_rec = dict(rec)
        out_rec["local_path"] = f"{item['cat']}/{item['out_file']}"
        out_rec["category"] = item["cat"]
        records.append(out_rec)

    f.write_reports(Path(args.out), records)
    f.log(f"清单已按成品文件名重写：{len(records)} 条"
          + (f"，{missing} 条缺元数据（见 backfill_meta.py）" if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
