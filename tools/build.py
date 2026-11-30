"""从 sfx_old/ 生成成品 sfx_new/。

唯一入口：
  python tools/build.py            # 生成 sfx_new/
  python tools/build.py --dry-run  # 只打印统计，不写文件

规则（2026-11-30 定稿）：
  animals
    - 有效时长 < 0.8s：重复 2 次，两次之间静音 0.2s
    - 有效时长 > 6s  ：取能量最强的 6s（前后各 30ms 淡入淡出）
    - 其余           ：只砍掉首尾静音
  其他四个分类（traffic / life / ambience / human）
    - 有效时长 > 10s ：取前 10s
    - 其余           ：只砍掉首尾静音
  所有成品：16k 单声道重新编码 128k mp3，名字改成「标题_源站-ID」，
  原始层 sfx_old 保持抓取时的文件名，方便和 manifest 对照。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio_utils as au  # noqa: E402

CATS = ("animals", "traffic", "life", "ambience", "human")
TINY_MAX = 0.8
TINY_REPS = 2
TINY_GAP = 0.2
ANIMAL_CUT = 6.0
OTHER_CAP = 10.0


def repeat(core: bytes, reps: int, gap_sec: float) -> bytes:
    gap = b"\x00\x00" * int(au.RATE * gap_sec)
    piece = au.fade_in_out(core)
    out = piece
    for _ in range(reps - 1):
        out += gap + piece
    return out


def out_name(name: str) -> str:
    """freesound-<uuid>__<slug>.mp3 -> <slug>_freesound-<uuid>_.mp3"""
    p = Path(name)
    if "__" not in p.stem:
        return name
    head, slug = p.stem.split("__", 1)
    return f"{slug}_{head}_{p.suffix}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", default="sfx_old")
    ap.add_argument("--new", default="sfx_new")
    ap.add_argument("--bitrate", default="128k")
    ap.add_argument("--ffmpeg", default=None)
    ap.add_argument("--ffprobe", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ffmpeg = au.find_exe("ffmpeg", args.ffmpeg)
    ffprobe = au.find_exe("ffprobe", args.ffprobe)
    old, new = Path(args.old), Path(args.new)
    if not old.is_dir():
        sys.exit(f"找不到原始目录 {old}")

    files = [(cat, p) for cat in CATS for p in sorted((old / cat).glob("*"))
             if p.is_file() and p.suffix.lower() in au.AUDIO_EXT]
    if not files:
        sys.exit(f"{old} 下没有音频")

    stats: dict[str, int] = {}
    report = []
    for i, (cat, src) in enumerate(files, 1):
        pcm = au.decode(ffmpeg, src)
        if not pcm:
            stats["fail"] = stats.get("fail", 0) + 1
            print(f"[{i}/{len(files)}] FAIL 解码 {cat}/{src.name}")
            continue
        start, end = au.loud_span(pcm)
        audible = (end - start) / 2 / au.RATE
        raw = au.probe_duration(ffprobe, src)
        core = pcm[start:end]

        if cat == "animals":
            if audible < TINY_MAX:
                out, action = repeat(core, TINY_REPS, TINY_GAP), "repeat2"
            elif audible > ANIMAL_CUT:
                out, action = au.best_window(core, ANIMAL_CUT), "cut6"
            else:
                out, action = core, ("trim" if raw - audible > 0.05 else "keep")
        else:
            if audible > OTHER_CAP:
                out, action = core[: int(OTHER_CAP * au.RATE) * 2], "cut10"
            else:
                out, action = core, ("trim" if raw - audible > 0.05 else "keep")

        out = au.fade_in_out(out)
        total = len(out) / 2 / au.RATE
        stats[action] = stats.get(action, 0) + 1
        name = out_name(src.name)
        report.append({"cat": cat, "src": src.name, "out_file": name,
                       "audible": round(audible, 2), "raw": round(raw, 2),
                       "out": round(total, 2), "action": action})
        print(f"[{i}/{len(files)}] {action:<7} {cat}/{src.name}  有效 {audible:.2f}s -> {total:.2f}s")
        if args.dry_run:
            continue
        dst = new / cat / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not au.encode(ffmpeg, out, dst, args.bitrate):
            stats["fail"] = stats.get("fail", 0) + 1
            print(f"[{i}/{len(files)}] FAIL 编码 {cat}/{name}")

    print("\n== 统计 ==")
    for k in sorted(stats):
        print(f"  {k}: {stats[k]}")
    if not args.dry_run:
        new.mkdir(parents=True, exist_ok=True)
        (new / "build_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"明细: {new}/build_report.json")
    return 0 if not stats.get("fail") else 1


if __name__ == "__main__":
    raise SystemExit(main())
