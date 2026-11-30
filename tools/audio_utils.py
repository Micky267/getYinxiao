#!/usr/bin/env python
"""把 sfx/ 下的音效统一成 3 秒规格。

规则：
  * 有效时长 2~5 秒 —— 原样跳过
  * 有效时长 < 2 秒 —— 循环补足到 3 秒（接缝 10ms 交叉淡化）
  * 有效时长 > 5 秒 —— 取能量最强的 3 秒窗口（两端 30ms 淡入淡出）
  所有被处理的文件都会先砍掉首尾静音（治"假三秒"：声音 3 秒、后面挂 2 秒静音）。

用法：
    python tools/normalize_3s.py --dir sfx --dry-run    # 只看会怎么处理
    python tools/normalize_3s.py --dir sfx              # 真正改写（原文件备份到 sfx/_orig）

ffmpeg 不在 PATH 时可以显式指定：
    python tools/normalize_3s.py --dir sfx \
        --ffmpeg "D:/ffmpeg/ffmpeg-9.1-essentials_build/bin/ffmpeg.exe" \
        --ffprobe "D:/ffmpeg/ffmpeg-9.1-essentials_build/bin/ffprobe.exe"
"""

from __future__ import annotations

import argparse
import audioop
import json
import shutil
import subprocess
import sys
from pathlib import Path

RATE = 16000                  # 分析用采样率
TARGET = 3.0                  # 目标时长（秒）
SKIP_LO, SKIP_HI = 2.0, 5.0   # 这个区间不处理
TINY = 0.5                    # 短于这个的素材循环到 2 秒，否则循环到 3 秒
TINY_TARGET = 2.0
LOOP_MIN = 1.8                # 有效时长不到这个才循环（留出淡入淡出的余量，避免重复跑越拼越长）
SILENCE_DB = -40.0            # 相对峰值的静音门限
FADE = 0.03                   # 30ms 淡入淡出
CROSS = 0.01                  # 循环接缝 10ms 交叉
AUDIO_EXT = (".mp3", ".wav", ".ogg")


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
        f"  1) 确认已装 ffmpeg 并重开了终端\n"
        f"  2) 或用 --ffmpeg / --ffprobe 指定完整路径，例如\n"
        f"     --ffmpeg \"D:/ffmpeg/ffmpeg-9.1-essentials_build/bin/ffmpeg.exe\""
    )


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True)


def probe_duration(ffprobe: str, path: Path) -> float:
    r = run([ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)])
    try:
        return float(r.stdout.decode().strip())
    except (ValueError, AttributeError):
        return 0.0


def decode(ffmpeg: str, path: Path) -> bytes:
    r = run([ffmpeg, "-v", "error", "-i", str(path), "-ac", "1",
             "-ar", str(RATE), "-f", "s16le", "-"])
    return r.stdout


def loud_span(pcm: bytes) -> tuple[int, int]:
    """返回有效声音的 (起, 止) 字节位置，砍掉首尾静音。"""
    frame = int(RATE * 0.02) * 2
    if len(pcm) < frame:
        return 0, len(pcm)
    levels = []
    for i in range(0, len(pcm) - frame + 1, frame):
        levels.append((i, audioop.rms(pcm[i:i + frame], 2)))
    peak = max(lv for _, lv in levels) or 1
    thresh = max(30, int(peak * (10 ** (SILENCE_DB / 20.0))))
    loud = [i for i, lv in levels if lv >= thresh]
    if not loud:
        return 0, len(pcm)
    start = max(0, loud[0] - frame)
    end = min(len(pcm), loud[-1] + frame * 2)
    return start, end


def fade_in_out(pcm: bytes, fade_sec: float = FADE) -> bytes:
    n = int(RATE * fade_sec) * 2
    if n < 4 or len(pcm) < n * 2:
        return pcm
    half = n // 2
    ramp = b"".join(audioop.mul(pcm[i:i + 2], 2, (i // 2) / half)
                    for i in range(0, n, 2))
    ts = len(pcm) - n
    tail = b"".join(audioop.mul(pcm[ts + i:ts + i + 2], 2, 1.0 - (i // 2) / half)
                    for i in range(0, n, 2))
    return ramp + pcm[n:ts] + tail


def best_window(pcm: bytes, seconds: float) -> bytes:
    win = int(RATE * seconds) * 2
    if len(pcm) <= win:
        return pcm
    hop = int(RATE * 0.1) * 2
    best_i, best_v = 0, -1
    for i in range(0, len(pcm) - win + 1, hop):
        v = audioop.rms(pcm[i:i + win], 2)
        if v > best_v:
            best_i, best_v = i, v
    return pcm[best_i:best_i + win]


def loop_to(pcm: bytes, seconds: float) -> bytes:
    need = int(RATE * seconds) * 2
    if len(pcm) >= need:
        return pcm[:need]
    if not pcm:
        return b"\x00" * need
    out = bytearray(pcm)
    cross = int(RATE * CROSS) * 2
    while len(out) < need:
        if cross and len(out) > cross:
            tail = bytes(out[-cross:])
            head = pcm[:cross]
            out[-cross:] = audioop.add(audioop.mul(tail, 2, 0.5),
                                       audioop.mul(head, 2, 0.5), 2)
            out.extend(pcm[cross:])
        else:
            out.extend(pcm)
    return bytes(out[:need])


def encode(ffmpeg: str, pcm: bytes, out_path: Path, bitrate: str) -> bool:
    tmp = out_path.with_name(out_path.name + ".tmp.mp3")
    r = subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-f", "s16le", "-ar", str(RATE), "-ac", "1",
         "-i", "-", "-codec:a", "libmp3lame", "-b:a", bitrate, str(tmp)],
        input=pcm, capture_output=True)
    if r.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        sys.stderr.write(r.stderr.decode("utf-8", "ignore")[-400:] + "\n")
        return False
    tmp.replace(out_path)
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="sfx", help="音频根目录")
    ap.add_argument("--backup", default="_orig", help="备份子目录名，留空不备份")
    ap.add_argument("--bitrate", default="128k")
    ap.add_argument("--ffmpeg", default=None)
    ap.add_argument("--ffprobe", default=None)
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个（调试用）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ffmpeg = find_exe("ffmpeg", args.ffmpeg)
    ffprobe = find_exe("ffprobe", args.ffprobe)
    root = Path(args.dir)
    if not root.exists():
        sys.exit(f"目录不存在：{root}")
    files = sorted(p for p in root.rglob("*")
                   if p.suffix.lower() in AUDIO_EXT and args.backup not in p.parts)
    if args.limit:
        files = files[:args.limit]
    if not files:
        sys.exit(f"{root} 下没有音频")

    stats = {"skip": 0, "trim": 0, "loop": 0, "cut": 0, "too_short_kept": 0, "fail": 0}
    log = []
    for i, path in enumerate(files, 1):
        rel = path.relative_to(root)
        raw = probe_duration(ffprobe, path)
        pcm = decode(ffmpeg, path)
        if not pcm:
            stats["fail"] += 1
            print(f"[{i}/{len(files)}] FAIL 解码失败 {rel}")
            continue

        start, end = loud_span(pcm)
        audible = (end - start) / 2 / RATE
        rec = {"file": str(rel).replace("\\", "/"), "raw": round(raw, 2),
               "audible": round(audible, 2)}

        if audible < LOOP_MIN:
            if audible < 0.2:
                stats["too_short_kept"] += 1
                rec["action"] = "too_short_kept"
                log.append(rec)
                print(f"[{i}/{len(files)}] 太短  {rel}  有效 {audible:.2f}s（无法循环，原样保留）")
                continue
            core = pcm[start:end]
            target = TINY_TARGET if audible < TINY else TARGET
            out = loop_to(core, target)
            action = f"loop{target:g}s"
            stats["loop"] += 1
        elif audible <= SKIP_HI:
            if raw - audible <= 0.5:
                stats["skip"] += 1
                rec["action"] = "skip"
                log.append(rec)
                print(f"[{i}/{len(files)}] skip  {rel}  原始 {raw:.2f}s 有效 {audible:.2f}s")
                continue
            # 时长本来就合适，但首尾挂着静音：只砍静音，长度不动
            out = pcm[start:end]
            action = "trim"
            stats["trim"] += 1
        else:
            core = pcm[start:end]
            out = best_window(core, TARGET)
            action = "cut"
            stats["cut"] += 1
        out = fade_in_out(out)
        rec["action"] = action
        rec["out"] = round(len(out) / 2 / RATE, 2)
        log.append(rec)

        if args.dry_run:
            print(f"[{i}/{len(files)}] {action:<7} {rel}  原始 {raw:.2f}s 有效 {audible:.2f}s"
                  f" -> {len(out) / 2 / RATE:.2f}s")
            continue

        if args.backup:
            bak = path.parent / args.backup / path.name
            bak.parent.mkdir(parents=True, exist_ok=True)
            if not bak.exists():
                shutil.copy2(path, bak)
        if not encode(ffmpeg, out, path, args.bitrate):
            stats["fail"] += 1
            rec["action"] = "fail"
            print(f"[{i}/{len(files)}] FAIL 编码失败 {rel}")
            continue
        print(f"[{i}/{len(files)}] {action:<7} {rel}  原始 {raw:.2f}s 有效 {audible:.2f}s"
              f" -> {len(out) / 2 / RATE:.2f}s")

    report = root / "normalize_report.json"
    if not args.dry_run:
        report.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n== 统计 ==")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    if not args.dry_run:
        print(f"  明细: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
