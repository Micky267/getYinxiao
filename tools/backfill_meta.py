#!/usr/bin/env python3
"""补齐 sfx_old 里缺少 manifest 记录的音频元数据。

早期采集时 manifest.jsonl 被 git 操作覆盖过，导致部分已下载的音频没有
对应的许可/作者记录。本脚本按文件名里的 Freesound id 逐个向 Openverse
查询，补回 manifest.jsonl，然后重新生成 ATTRIBUTION.md 与 credits.csv。

用法:
    python tools/backfill_meta.py                 # 全部补齐
    python tools/backfill_meta.py --limit 50      # 只补 50 条（便于分批跑）
    python tools/backfill_meta.py --dry-run       # 只统计还差多少条
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fetch_openverse as f

ID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
AUDIO_EXT = (".mp3", ".ogg", ".wav", ".flac", ".m4a")


def load_manifest(path: Path) -> list[dict]:
    rows: list[dict] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def scan_files(root: Path) -> dict[str, tuple[str, Path]]:
    """id -> (分类, 文件路径)"""
    found: dict[str, tuple[str, Path]] = {}
    for cat_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in sorted(cat_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in AUDIO_EXT:
                m = ID_RE.search(f.name)
                if m:
                    found[m.group(1)] = (cat_dir.name, f)
    return found


def fetch_one(session, sound_id: str, retries: int = 5) -> dict | None:
    url = f"{f.API_BASE}/audio/{sound_id}"
    delay = 2.0
    for attempt in range(retries):
        try:
            resp = session.get(url, timeout=30)
        except Exception as exc:  # 网络抖动
            f.log(f"  ! {sound_id} 请求异常 {exc}，{delay:.0f}s 后重试")
            time.sleep(delay)
            delay = min(delay * 2, 60)
            continue
        if resp.status_code == 200:
            try:
                return resp.json()
            except ValueError:
                return None
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After") or delay)
            f.log(f"  ~ {sound_id} 429，等 {wait:.0f}s")
            time.sleep(min(wait, 120))
            delay = min(delay * 2, 60)
            continue
        if resp.status_code in (404, 410):
            f.log(f"  ! {sound_id} 已下架（{resp.status_code}）")
            return None
        if 400 <= resp.status_code < 500:
            f.log(f"  ! {sound_id} {resp.status_code}: {resp.text[:120]}")
            return None
        time.sleep(delay)
        delay = min(delay * 2, 60)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="sfx_old", help="音频根目录（含分类子目录与 manifest.jsonl）")
    ap.add_argument("--limit", type=int, default=0, help="本次最多补多少条，0 = 全部")
    ap.add_argument("--sleep", type=float, default=0.5, help="每次请求之间的间隔秒数")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    root = Path(args.out).resolve()
    manifest_path = root / "manifest.jsonl"
    rows = load_manifest(manifest_path)
    known = {r.get("id") for r in rows if r.get("id")}
    files = scan_files(root)

    missing = [sid for sid in files if sid not in known]
    f.log(f"manifest {len(rows)} 条，文件 {len(files)} 个，缺元数据 {len(missing)} 条")
    if args.dry_run or not missing:
        return 0

    budget = len(missing) if args.limit <= 0 else min(args.limit, len(missing))
    todo = missing[:budget]

    session = f.make_session()
    added = failed = 0
    with manifest_path.open("a", encoding="utf-8") as fh:
        for i, sid in enumerate(todo, 1):
            item = fetch_one(session, sid)
            if not item:
                failed += 1
                continue
            cat, path = files[sid]
            license_code = (item.get("license") or "").lower()
            if license_code not in {"cc0", "by"}:
                f.log(f"  ! {sid} 许可证 {license_code} 不在允许范围，跳过")
                failed += 1
                continue
            rec = {
                "id": item.get("id") or sid,
                "title": item.get("title"),
                "creator": item.get("creator"),
                "creator_url": item.get("creator_url"),
                "license": item.get("license"),
                "license_version": item.get("license_version"),
                "license_url": item.get("license_url"),
                "source": item.get("source"),
                "provider": item.get("provider"),
                "duration": item.get("duration"),
                "filetype": item.get("filetype"),
                "foreign_landing_url": item.get("foreign_landing_url") or item.get("url"),
                "origin_url": item.get("url"),
                "local_path": f"{cat}/{path.name}",
                "bytes": path.stat().st_size,
                "sha256": f.sha256_of(path),
                "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "attribution": f.attribution_of(item),
                "category": cat,
            }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            added += 1
            if i % 20 == 0:
                f.log(f"  [{i}/{len(todo)}] 已补 {added} 条")
            time.sleep(args.sleep)

    # 去重后再生成清单（同一 local_path 只留一条）
    rows = load_manifest(manifest_path)
    uniq: dict[str, dict] = {}
    for r in rows:
        lp = r.get("local_path") or r.get("id")
        uniq[lp] = r
    manifest_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in uniq.values()),
        encoding="utf-8",
    )
    f.write_reports(root, list(uniq.values()))
    f.log(f"完成：补 {added} 条，失败 {failed} 条，manifest 现有 {len(uniq)} 条")
    return 0 if added or not todo else 3


if __name__ == "__main__":
    sys.exit(main())
