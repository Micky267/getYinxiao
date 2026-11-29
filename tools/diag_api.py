#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Openverse API 体检：把每次请求的状态码、限流头、返回条数、样例音频地址写成报告。

在 GitHub Actions 里跑（境外直连），结果提交回仓库，方便在本地看。
用法: python tools/diag_api.py [--out diag/latest.txt]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import requests

API = "https://api.openverse.org/v1/audio/"
UA = {"User-Agent": "getYinxiao-diag/0.1 (+https://github.com/Micky267/getYinxiao)"}

PROBES = [
    ("无过滤 q=dog", {"q": "dog", "page_size": 2}),
    ("q=dog bark + source=freesound", {"q": "dog bark", "page_size": 2, "source": "freesound"}),
    ("q=dog bark + source=freesound + license=cc0,by",
     {"q": "dog bark", "page_size": 2, "source": "freesound", "license": "cc0,by"}),
    ("q=dog bark 仅 license=cc0,by", {"q": "dog bark", "page_size": 2, "license": "cc0,by"}),
    ("page_size=100 + source=freesound", {"q": "dog", "page_size": 100, "source": "freesound"}),
    ("空 q + page_size=1", {"q": "", "page_size": 1}),
]

WANT_HEADERS = ["X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset",
                "Retry-After", "Content-Type"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="diag/latest.txt")
    args = ap.parse_args()

    s = requests.Session()
    s.headers.update(UA)
    lines: list[str] = [f"Openverse API 体检 @ {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}", ""]

    sample_url = None
    for label, params in PROBES:
        lines.append(f"### {label}")
        try:
            t0 = time.time()
            r = s.get(API, params=params, timeout=40)
            dt = time.time() - t0
            lines.append(f"  {r.status_code}  {dt:.1f}s  {r.url}")
            for h in WANT_HEADERS:
                if h in r.headers:
                    lines.append(f"  {h}: {r.headers[h]}")
            if r.status_code == 200:
                data = r.json()
                lines.append(f"  count={data.get('count')} result_count={data.get('result_count')} "
                             f"returned={len(data.get('results') or [])}")
                results = data.get("results") or []
                if results:
                    first = results[0]
                    lines.append(f"  keys={sorted(first.keys())[:18]}")
                    lines.append(f"  sample: source={first.get('source')} license={first.get('license')} "
                                 f"duration={first.get('duration')} title={(first.get('title') or '')[:40]!r}")
                    lines.append(f"  url={first.get('url')}")
                    if sample_url is None:
                        sample_url = first.get("url")
            else:
                lines.append(f"  body: {r.text[:400]}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  EXC {type(exc).__name__}: {exc}")
        lines.append("")

    if sample_url:
        lines.append("### 试下载样例音频")
        try:
            r = s.get(sample_url, stream=True, timeout=(20, 60))
            lines.append(f"  {r.status_code} content-type={r.headers.get('Content-Type')} "
                         f"length={r.headers.get('Content-Length')} final={r.url[:120]}")
            got = 0
            for chunk in r.iter_content(64 * 1024):
                got += len(chunk)
                if got >= 256 * 1024:
                    break
            lines.append(f"  已读 {got} 字节")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  EXC {type(exc).__name__}: {exc}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    report = "\n".join(lines) + "\n"
    out.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
