#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""getYinxiao —— Openverse 音效采集器

只采集允许商用与再分发的授权（默认 CC0 + CC-BY），下载后自动生成
manifest.jsonl / ATTRIBUTION.md / credits.csv，随产品分发时可直接引用。

用法:
    python fetch_openverse.py --all --total 400
    python fetch_openverse.py --category animals --per-query 10
    python fetch_openverse.py --category ambience --dry-run
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

API_BASE = os.environ.get("OPENVERSE_API_BASE", "https://api.openverse.org/v1").rstrip("/")
TOKEN_URL = f"{API_BASE}/auth_tokens/token/"
UA = {"User-Agent": "getYinxiao/0.1 (+https://github.com/Micky267/getYinxiao)"}
EXT_BY_TYPE = {"audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/ogg": ".ogg",
               "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/flac": ".flac",
               "audio/mp4": ".m4a", "audio/aac": ".aac"}


def log(msg: str) -> None:
    print(msg, flush=True)


def slugify(text: str, limit: int = 48) -> str:
    text = (text or "sound").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text[:limit].strip("-") or "sound")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_presets(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("categories", data)


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(UA)
    return s


def auth(session: requests.Session, client_id: str, client_secret: str) -> str | None:
    """用 client_credentials 换 token；失败不影响匿名搜索（只是额度低）。"""
    try:
        r = session.post(TOKEN_URL, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        }, timeout=30)
        r.raise_for_status()
        token = r.json()["access_token"]
        session.headers["Authorization"] = f"Bearer {token}"
        log("· 已获取 Openverse token（额度提升）")
        return token
    except Exception as exc:  # noqa: BLE001
        log(f"! 获取 token 失败，使用匿名额度: {exc}")
        return None


def maybe_throttle(resp: requests.Response) -> None:
    remaining = resp.headers.get("X-RateLimit-Remaining")
    reset = resp.headers.get("X-RateLimit-Reset")
    if remaining is None or reset is None:
        return
    try:
        left, reset_at = int(remaining), float(reset)
    except ValueError:
        return
    if left <= 3:
        wait = reset_at - time.time()
        if 0 < wait < 300:
            log(f"· 接近限流，等待 {wait:.0f}s")
            time.sleep(wait + 1)


class ApiError(Exception):
    """请求被 API 明确拒绝（4xx），重试没意义。"""


def effective_page_size(session: requests.Session, wanted: int) -> int:
    """匿名请求 page_size 上限是 20（超了直接 401），带 token 才能到 500。"""
    if session.headers.get("Authorization"):
        return max(1, min(int(wanted), 500))
    if wanted > 20:
        log(f"· 匿名额度下 page_size 上限为 20，已从 {wanted} 调整为 20")
    return max(1, min(int(wanted), 20))


def search(session: requests.Session, query: str, *, license_codes: str,
           source: str, page_size: int, page: int) -> dict:
    params = {
        "q": query,
        "license": license_codes,
        "source": source,
        "page_size": page_size,
        "page": page,
        "mature": "false",
    }

    for attempt in range(5):
        try:
            r = session.get(f"{API_BASE}/audio/", params=params, timeout=40)
            if r.status_code == 429:
                wait = r.headers.get("Retry-After") or ""
                try:
                    delay = float(wait)
                except (TypeError, ValueError):
                    delay = min(60.0 * (attempt + 1), 300.0)
                log(f"  ! 被限流 429，等待 {delay:.0f}s（第{attempt + 1}次）")
                time.sleep(min(max(delay, 1.0), 300.0))
                continue
            if r.status_code >= 400:
                log(f"  ! HTTP {r.status_code} {r.url} :: {r.text[:300]}")
                if r.status_code != 429 and r.status_code < 500:
                    raise ApiError(f"HTTP {r.status_code}: {r.text[:200]}")
                r.raise_for_status()
            maybe_throttle(r)
            return r.json()
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            if attempt == 4:
                raise
            log(f"! 搜索失败（{query}, 第{attempt + 1}次）: {exc}")
            time.sleep(2 * (attempt + 1))
    return {}


def pick_ext(url: str, content_type: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in {".mp3", ".ogg", ".wav", ".flac", ".m4a", ".aac", ".opus"}:
        return suffix
    return EXT_BY_TYPE.get(content_type.split(";")[0].strip().lower(), ".mp3")


def download(session: requests.Session, url: str, dest_stem: Path,
             retries: int = 4) -> tuple[Path, int] | None:
    """流式下载到 <stem><ext>，先写 .part，成功后原子改名。"""
    for attempt in range(retries):
        try:
            with session.get(url, stream=True, timeout=(20, 120)) as r:
                r.raise_for_status()
                ctype = r.headers.get("Content-Type", "")
                if "text/html" in ctype.lower():
                    raise ValueError("返回了 HTML 而不是音频")
                dest = dest_stem.with_suffix(pick_ext(url, ctype))
                part = dest.with_name(dest.name + ".part")
                size = 0
                with part.open("wb") as f:
                    for chunk in r.iter_content(64 * 1024):
                        if chunk:
                            f.write(chunk)
                            size += len(chunk)
                if size < 2048:
                    part.unlink(missing_ok=True)
                    raise ValueError(f"文件过小 ({size}B)")
                part.replace(dest)
                return dest, size
        except Exception as exc:  # noqa: BLE001
            if attempt == retries - 1:
                log(f"  × 下载失败: {exc}")
                return None
            time.sleep(2 ** attempt)
    return None


def attribution_of(item: dict) -> str:
    text = (item.get("attribution") or "").strip()
    if text:
        return re.sub(r"\s+", " ", text)
    title = item.get("title") or "Untitled"
    creator = item.get("creator") or "Unknown"
    lic = (item.get("license") or "").upper()
    url = item.get("foreign_landing_url") or item.get("url") or ""
    return f'"{title}" by {creator} — {lic} — {url}'


def license_label(code: str) -> str:
    return {
        "cc0": "CC0 1.0（公共领域贡献，可自由商用与再分发）",
        "pdm": "Public Domain Mark（公有领域）",
        "by": "CC BY（需署名）",
        "by-sa": "CC BY-SA（需署名并以相同许可共享）",
    }.get((code or "").lower(), (code or "").upper())


def write_reports(out_dir: Path, records: list[dict]) -> None:
    by_license: dict[str, list[dict]] = {}
    for rec in records:
        by_license.setdefault((rec["license"] or "").lower(), []).append(rec)

    lines = [
        "# 音频署名清单 / Attribution",
        "",
        "本文件由 `fetch_openverse.py` 自动生成，请勿手改。",
        "把本目录的音频随产品分发时，**必须**保留本文件（CC0 除外，但建议保留）。",
        "",
        f"共 {len(records)} 条音效。",
        "",
    ]
    for code in sorted(by_license, key=lambda c: (c not in ("cc0", "pdm"), c)):
        items = by_license[code]
        lines += [f"## {license_label(code)}（{len(items)} 条）", "",
                  "| 文件 | 标题 | 作者 | 原始页面 |", "|---|---|---|---|"]
        for rec in sorted(items, key=lambda r: r["local_path"]):
            title = (rec["title"] or "").replace("|", "/")
            creator = (rec["creator"] or "Unknown").replace("|", "/")
            lines.append(f"| `{rec['local_path']}` | {title} | {creator} | "
                         f"[{rec['source']}]({rec['foreign_landing_url']}) |")
        lines.append("")

    (out_dir / "ATTRIBUTION.md").write_text("\n".join(lines), encoding="utf-8")

    with (out_dir / "credits.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["file", "title", "creator", "license", "license_url",
                         "source", "source_page"])
        for rec in sorted(records, key=lambda r: r["local_path"]):
            writer.writerow([rec["local_path"], rec["title"], rec["creator"],
                             rec["license"], rec["license_url"], rec["source"],
                             rec["foreign_landing_url"]])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Openverse 音效采集器")
    parser.add_argument("--all", action="store_true", help="采集 presets 里所有分类")
    parser.add_argument("--category", action="append", default=[],
                        help="只采集某个分类，可重复")
    parser.add_argument("--total", type=int, default=400, help="全局下载上限")
    parser.add_argument("--per-query", type=int, default=None,
                        help="每个关键词最多取几条（默认按 total 自动分配）")
    parser.add_argument("--license", default="cc0,by",
                        help="Openverse 许可证代码，逗号分隔")
    parser.add_argument("--source", default="freesound",
                        help="音频来源，默认 freesound（真正的音效库）")
    parser.add_argument("--pages", type=int, default=2, help="每个关键词翻几页")
    parser.add_argument("--page-size", type=int, default=20,
                        help="每页返回条数（匿名最多 20，带 token 最多 500）")
    parser.add_argument("--out", default="sfx_old", help="输出目录")
    parser.add_argument("--presets", default="presets.json")
    parser.add_argument("--dry-run", action="store_true", help="只搜不下")
    args = parser.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    presets = load_presets(Path(args.presets))

    if args.all or not args.category:
        chosen = list(presets)
    else:
        unknown = [c for c in args.category if c not in presets]
        if unknown:
            log(f"! 未知分类: {unknown}，可用: {list(presets)}")
            return 2
        chosen = args.category

    manifest_path = out_dir / "manifest.jsonl"
    existing: list[dict] = []
    seen: set[str] = set()
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                existing.append(rec)
                seen.add(rec.get("foreign_landing_url", ""))

    session = make_session()
    cid, secret = os.environ.get("OPENVERSE_CLIENT_ID"), os.environ.get("OPENVERSE_CLIENT_SECRET")
    if cid and secret:
        auth(session, cid, secret)

    budget = max(1, args.total // len(chosen))
    allowed_licenses = {c.strip().lower() for c in args.license.split(",") if c.strip()}
    page_size = effective_page_size(session, args.page_size)
    saved = 0
    previewed = 0
    found = 0
    skipped_license = 0
    failed = 0
    manifest_fh = manifest_path.open("a", encoding="utf-8")
    try:
        for cat in chosen:
            conf = presets[cat]
            queries = conf.get("queries", [])
            duration = conf.get("duration")
            per_query = args.per_query or max(1, round(budget / max(1, len(queries))))
            cat_dir = out_dir / cat
            cat_dir.mkdir(parents=True, exist_ok=True)
            cat_saved = 0
            log(f"\n== {cat} ({conf.get('label', cat)}) 每词 {per_query} 条 ==")

            for query in queries:
                if saved >= args.total:
                    break
                got = 0
                for page in range(1, args.pages + 1):
                    if got >= per_query or saved >= args.total:
                        break
                    try:
                        data = search(session, query, license_codes=args.license,
                                      source=args.source, page_size=page_size, page=page)
                    except Exception as exc:  # noqa: BLE001
                        log(f"  ! {query} 第{page}页搜索失败: {exc}")
                        break

                    results = data.get("results") or []
                    if not results:
                        break
                    for item in results:
                        found += 1
                        if got >= per_query or saved >= args.total:
                            break
                        # 兜底：不相信服务端过滤，许可不对的绝不落盘
                        if (item.get("license") or "").lower() not in allowed_licenses:
                            skipped_license += 1
                            continue
                        landing = item.get("foreign_landing_url") or item.get("url")
                        if not landing or landing in seen:
                            continue
                        url = item.get("url")
                        if not url:
                            continue
                        # duration 单位是毫秒，按预设的秒数做客户端过滤
                        if duration:
                            ms = item.get("duration") or 0
                            if ms and not (duration[0] * 1000 <= ms <= duration[1] * 1000):
                                continue
                        seen.add(landing)
                        title = item.get("title") or "sound"
                        stem = cat_dir / f"{item.get('source', 'x')}-{item.get('id', '0')}__{slugify(title)}"

                        if args.dry_run:
                            log(f"  · {query}: {title[:50]} ({item.get('license')})")
                            got += 1
                            previewed += 1
                            continue

                        result = download(session, url, stem)
                        if not result:
                            failed += 1
                            continue
                        path, size = result
                        rec = {
                            "id": item.get("id"),
                            "title": title,
                            "creator": item.get("creator"),
                            "creator_url": item.get("creator_url"),
                            "license": item.get("license"),
                            "license_version": item.get("license_version"),
                            "license_url": item.get("license_url"),
                            "source": item.get("source"),
                            "provider": item.get("provider"),
                            "duration": item.get("duration"),
                            "filetype": item.get("filetype"),
                            "foreign_landing_url": landing,
                            "origin_url": url,
                            "local_path": str(path).replace("\\", "/"),
                            "bytes": size,
                            "sha256": sha256_of(path),
                            "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "attribution": attribution_of(item),
                        }
                        manifest_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        manifest_fh.flush()
                        got += 1
                        cat_saved += 1
                        saved += 1
                        log(f"  ✓ [{saved}/{args.total}] {cat}/{path.name} ({size // 1024}KB)")
    except KeyboardInterrupt:
        log("\n! 手动中断，已下载的内容与 manifest 会保留")
    finally:
        manifest_fh.close()

    records: list[dict] = []
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    # 同一文件只保留一条
    uniq = {r["local_path"]: r for r in records}
    write_reports(out_dir, list(uniq.values()))

    if args.dry_run:
        log(f"\n预览完成：{previewed} 条可下载（未落盘），失败 {failed} 条")
        return 0
    if saved == 0 and (failed or found == 0 or (skipped_license and skipped_license == found)):
        # 有候选却全部下载失败、一条都没搜到、或候选全被许可证挡掉 —— 都说明链路/前提有问题，必须让 CI 红
        log(f"\n! 一条都没下到（候选 {found} 条，失败 {failed} 条）。排查顺序：")
        log("  1) 先 --dry-run 看搜索有没有结果")
        log("  2) 看上面日志里有没有 429 / 403 / 4xx 及响应体")
        log("  3) 配 OPENVERSE_CLIENT_ID/SECRET 提高额度")
        log("  4) 看仓库里 diag/latest.txt 的 API 体检报告")
        return 3
    if saved == 0:
        log(f"\n没有新增：搜到 {found} 条候选，但都被时长/去重过滤掉了（这不算故障）")

    log(f"\n完成：新增 {saved} 条，失败 {failed} 条，累计 {len(uniq)} 条"
        f"（候选 {found} 条，因许可证不符跳过 {skipped_license} 条）")
    log(f"清单：{out_dir / 'ATTRIBUTION.md'}  |  {out_dir / 'credits.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
