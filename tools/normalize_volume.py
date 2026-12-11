#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把一个文件夹里的音频峰值统一调到指定 dBFS。

做法是两遍 ffmpeg：
  1. volumedetect 读出每个文件的 max_volume（采样峰值）
  2. 算出增益，用 volume 滤镜整体放大/衰减，再编码回原格式

用法：
    # 先看会怎么处理，不写任何文件
    python tools/normalize_volume.py "D:\\音频目录" --target -1 --dry-run

    # 原地改（默认先备份到 _volume_backup/）
    python tools/normalize_volume.py "D:\\音频目录" --target -1

    # 只把偏小的提上来，偏大的不动
    python tools/normalize_volume.py "D:\\音频目录" --target -1 --only-raise

    # 输出到新目录，保留原目录不动
    python tools/normalize_volume.py "D:\\音频目录" --target -1 --out "D:\\音频目录_norm"

target 是 dBFS，0 是数字满刻度，必须 <= 0；推荐 -1.0（留 1 dB 余量），
要再转码/后期就 -1.5。不要把 target 设成 0，MP3/AAC 编码后容易削波。
注意 target 指编码前的采样峰值；MP3/AAC 重编码后实测会差 0~0.5 dB
（一般偏低，反而更安全），要确认就加 --verify。

判断"响度够不够"用的是峰值，不是人耳响度（LUFS）。对点读 TTS 这种
峰值和响度基本同步的素材够用；如果素材里有突然的爆音/口水音，峰值会被
单个尖峰带偏，那种情况更适合按 LUFS 归一化。
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import statistics
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

AUDIO_EXT = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma"}
PEAK_RE = re.compile(r"max_volume:\s*(-?inf|-?\d+(?:\.\d+)?)\s*dB", re.I)
SILENCE_DB = -90.0          # 低于这个当作静音，不处理
MIN_GAIN_DB = 0.05          # 增益小于这个就不重编码，避免无意义损失


def find_exe(name: str, explicit: str | None) -> str:
    if explicit:
        p = Path(explicit)
        if not p.exists():
            sys.exit(f"指定的 {name} 不存在：{explicit}")
        return str(p)
    exe = shutil.which(name)
    if exe:
        return exe
    sys.exit(
        f"找不到 {name}。\n"
        f"  1) 确认已安装 ffmpeg 并重开了终端\n"
        f"  2) 或用 --ffmpeg / --ffprobe 指定完整路径，例如\n"
        f"     --ffmpeg \"D:/ffmpeg/bin/ffmpeg.exe\""
    )


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True)


def measure_peak(ffmpeg: str, path: Path) -> float | None:
    """返回采样峰值 dBFS；静音返回 None。"""
    r = run([
        ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
        "-vn", "-af", "volumedetect", "-f", "null", "-",
    ])
    text = r.stderr.decode("utf-8", "ignore")
    if r.returncode != 0:
        raise RuntimeError(text.strip()[-200:] or "ffmpeg 读取失败")
    m = PEAK_RE.search(text)
    if not m or m.group(1).lower() == "-inf":
        return None
    return float(m.group(1))


def probe_bitrate(ffprobe: str, path: Path) -> int:
    r = run([
        ffprobe, "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=bit_rate", "-of", "default=nw=1:nk=1",
        str(path),
    ])
    try:
        return int(r.stdout.decode().strip())
    except (ValueError, AttributeError):
        return 0


def codec_args(path: Path, src_bitrate: int) -> list[str]:
    ext = path.suffix.lower()
    if ext == ".mp3":
        kbps = src_bitrate // 1000 if src_bitrate >= 48000 else 0
        kbps = min(max(kbps, 64), 320) if kbps else 128
        return ["-c:a", "libmp3lame", "-b:a", f"{kbps}k"]
    if ext == ".wav":
        return ["-c:a", "pcm_s16le"]
    if ext == ".flac":
        return ["-c:a", "flac"]
    if ext == ".m4a":
        kbps = src_bitrate // 1000 if src_bitrate >= 64000 else 192
        return ["-c:a", "aac", "-b:a", f"{min(kbps, 320)}k"]
    if ext == ".aac":
        return ["-c:a", "aac", "-b:a", "192k"]
    if ext == ".ogg":
        return ["-c:a", "libvorbis", "-q:a", "5"]
    if ext == ".opus":
        return ["-c:a", "libopus", "-b:a", "96k"]
    if ext == ".wma":
        return ["-c:a", "wmav2", "-b:a", "192k"]
    return []


def encode_with_gain(ffmpeg: str, ffprobe: str, src: Path, dst: Path,
                     gain_db: float) -> tuple[bool, str]:
    """把 src 按 gain_db 调整后写到 dst（原子替换）。"""
    tmp = dst.with_name(f"{dst.stem}.{uuid.uuid4().hex[:8]}.tmp{dst.suffix}")
    cmd = [
        ffmpeg, "-hide_banner", "-nostats", "-loglevel", "error", "-y",
        "-i", str(src),
        "-map", "0:a:0", "-map_metadata", "0",
        "-af", f"volume={gain_db:.3f}dB",
        *codec_args(dst, probe_bitrate(ffprobe, src)),
        str(tmp),
    ]
    try:
        r = run(cmd)
        if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            err = r.stderr.decode("utf-8", "ignore").strip()[-300:]
            return False, err or "ffmpeg 没有生成输出文件"
        tmp.replace(dst)
        return True, ""
    finally:
        tmp.unlink(missing_ok=True)


def collect_files(root: Path, recursive: bool,
                  exclude: list[Path]) -> list[Path]:
    it = root.rglob("*") if recursive else root.glob("*")
    files = []
    for p in it:
        try:
            if not p.is_file() or p.suffix.lower() not in AUDIO_EXT:
                continue
            rp = p.resolve()
            if any(rp == e or e in rp.parents for e in exclude):
                continue
            if p.stat().st_size == 0:
                continue
            files.append(p)
        except OSError:
            continue
    return sorted(files)


def process_one(ffmpeg: str, ffprobe: str, src: Path, rel: Path,
                args, out_root: Path | None, backup_root: Path | None) -> dict:
    rec = {"file": rel.as_posix(), "peak_before": "", "gain_db": "",
           "peak_after": "", "status": "", "note": ""}
    peak = measure_peak(ffmpeg, src)
    if peak is None:
        rec["status"] = "silence"
        rec["note"] = "峰值 -inf，按静音跳过"
        return rec
    if peak < SILENCE_DB:
        rec["status"] = "silence"
        rec["note"] = f"峰值 {peak:.1f} dBFS，过低，跳过"
        return rec

    gain = args.target - peak
    rec["peak_before"] = f"{peak:.2f}"
    rec["gain_db"] = f"{gain:+.2f}"

    if args.only_raise and gain <= MIN_GAIN_DB:
        rec["status"] = "skipped_louder"
        rec["note"] = "已达到或超过目标（--only-raise）"
        return rec
    if abs(gain) < MIN_GAIN_DB:
        rec["status"] = "already_ok"
        rec["note"] = "已在目标附近"
        return rec
    if gain > args.max_gain:
        rec["status"] = "skipped_too_quiet"
        rec["note"] = f"需要 +{gain:.1f} dB，超过 --max-gain {args.max_gain:g}"
        return rec

    rec["status"] = "would_change" if args.dry_run else "changed"
    if args.dry_run:
        return rec

    if out_root is not None:
        dst = out_root / rel
    else:
        dst = src
    dst.parent.mkdir(parents=True, exist_ok=True)

    if backup_root is not None and dst == src:
        bak = backup_root / rel
        if not bak.exists():
            bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, bak)

    ok, err = encode_with_gain(ffmpeg, ffprobe, src, dst, gain)
    if not ok:
        rec["status"] = "failed"
        rec["note"] = err
        return rec

    if args.verify:
        after = measure_peak(ffmpeg, dst)
        rec["peak_after"] = "" if after is None else f"{after:.2f}"
    return rec


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, OSError):
        pass

    ap = argparse.ArgumentParser(
        description="批量把音频峰值调到指定 dBFS（默认 -1.0）")
    ap.add_argument("folder", nargs="?", default=".", help="音频根目录，默认当前目录")
    ap.add_argument("--target", type=float, default=-1.0,
                    help="目标峰值 dBFS，<=0，默认 -1.0")
    ap.add_argument("--only-raise", action="store_true",
                    help="只提升偏小的，偏大的不动")
    ap.add_argument("--out", default=None, help="输出目录（保留原文件）")
    ap.add_argument("--backup", default="_volume_backup",
                    help="原地改时的备份子目录名，默认 _volume_backup")
    ap.add_argument("--no-backup", action="store_true", help="原地改且不备份")
    ap.add_argument("--no-recursive", action="store_true", help="只处理当前层")
    ap.add_argument("--max-gain", type=float, default=30.0,
                    help="最大提升量 dB，超过则跳过，默认 30")
    ap.add_argument("--verify", action="store_true", help="改完再测一次峰值")
    ap.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 4),
                    help="并行数，默认 4")
    ap.add_argument("--csv", default=None, help="把明细写到 CSV")
    ap.add_argument("--dry-run", action="store_true", help="只测量，不写文件")
    ap.add_argument("--ffmpeg", default=None)
    ap.add_argument("--ffprobe", default=None)
    args = ap.parse_args()

    if not (-60.0 <= args.target <= 0.0):
        sys.exit("--target 必须在 -60 ~ 0 dBFS 之间（推荐 -1.0）")
    if args.target > -0.1:
        print("警告：target 太接近 0 dBFS，有损编码后可能削波；建议 -1.0 或更低。")

    ffmpeg = find_exe("ffmpeg", args.ffmpeg)
    ffprobe = find_exe("ffprobe", args.ffprobe)
    root = Path(args.folder).resolve()
    if not root.is_dir():
        sys.exit(f"目录不存在：{root}")

    out_root = Path(args.out).resolve() if args.out else None
    if out_root is not None and out_root == root:
        sys.exit("--out 不能和输入目录相同；要原地改请去掉 --out")

    backup_root = None
    if out_root is None and not args.no_backup and args.backup:
        backup_root = root / args.backup

    exclude: list[Path] = []
    for p in (out_root, backup_root):
        if p is not None and (p == root or root in p.parents):
            exclude.append(p)

    files = collect_files(root, not args.no_recursive, exclude)
    if not files:
        sys.exit(f"{root} 下没有找到音频（{', '.join(sorted(AUDIO_EXT))}）")

    print(f"目录：{root}")
    print(f"目标峰值：{args.target:g} dBFS"
          + ("（只提升）" if args.only_raise else "")
          + ("  [dry-run]" if args.dry_run else ""))
    print(f"文件数：{len(files)}，并行：{args.workers}")
    if args.dry_run:
        print("写入：不会写文件（dry-run）")
    elif out_root is not None:
        print(f"输出：{out_root}")
    elif backup_root is not None:
        print(f"备份：{backup_root}")
    else:
        print("备份：无（原地覆盖）")
    print("-" * 72)

    records: list[dict] = []
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {
            ex.submit(process_one, ffmpeg, ffprobe, p, p.relative_to(root),
                      args, out_root, backup_root): p
            for p in files
        }
        for fut in as_completed(futs):
            done += 1
            src = futs[fut]
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001 - 单个文件失败不拖垮整批
                rec = {"file": src.relative_to(root).as_posix(),
                       "peak_before": "", "gain_db": "", "peak_after": "",
                       "status": "failed", "note": f"{type(e).__name__}: {e}"}
            records.append(rec)
            tag = rec["status"]
            if tag in ("changed", "would_change"):
                msg = (f"{rec['gain_db']} dB  {rec['peak_before']} -> "
                       f"{args.target:g} dBFS")
                if rec["peak_after"]:
                    msg += f"（实测 {rec['peak_after']}）"
            elif tag == "skipped_louder":
                msg = f"跳过（已达标 {rec['peak_before']} dBFS）"
            elif tag == "already_ok":
                msg = f"跳过（{rec['peak_before']} dBFS 已接近目标）"
            elif tag == "skipped_too_quiet":
                msg = "跳过（" + rec["note"] + "）"
            elif tag == "silence":
                msg = "跳过（静音）"
            else:
                msg = "失败：" + rec["note"]
            print(f"[{done:>{len(str(len(files)))}}/{len(files)}] {msg}  {rec['file']}")

    stats: dict[str, int] = {}
    for rec in records:
        stats[rec["status"]] = stats.get(rec["status"], 0) + 1
    gains = [float(r["gain_db"]) for r in records
             if r["status"] in ("changed", "would_change")]

    print("-" * 72)
    print("== 统计 ==")
    labels = [
        ("changed", "已处理"), ("would_change", "将处理"),
        ("already_ok", "已在目标附近"), ("skipped_louder", "已达标未动"),
        ("skipped_too_quiet", "过轻跳过"), ("silence", "静音跳过"),
        ("failed", "失败"),
    ]
    for key, label in labels:
        if stats.get(key):
            print(f"  {label}: {stats[key]}")
    if gains:
        print(f"  增益范围: {min(gains):+.2f} ~ {max(gains):+.2f} dB，"
              f"中位数 {statistics.median(gains):+.2f} dB")

    if args.csv:
        csv_path = Path(args.csv)
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["file", "peak_before", "gain_db",
                                              "peak_after", "status", "note"])
            w.writeheader()
            w.writerows(sorted(records, key=lambda r: r["file"]))
        print(f"  明细：{csv_path}")

    return 1 if stats.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
