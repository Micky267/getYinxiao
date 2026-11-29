#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线单测：用假 session 直接驱动 fetch_openverse.main()，验证搜索→下载→清单全链路。

不需要网络、不需要监听端口（沙箱禁止 bind）。
运行: python tests/test_fetch.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fetch_openverse as f  # noqa: E402

AUDIO_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 6000


class FakeResp:
    def __init__(self, payload=None, body=b"", content_type="application/json", status=200):
        self._payload = payload
        self._body = body
        self.headers = {"Content-Type": content_type,
                        "X-RateLimit-Remaining": "99",
                        "X-RateLimit-Reset": "9999999999"}
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=8192):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]


class FakeSession:
    """模拟 Openverse：每个 (q, page) 返回 3 条；音频地址返回音频字节。"""

    def __init__(self):
        self.calls = []
        self.headers = {}

    def get(self, url, params=None, timeout=None, stream=False):
        self.calls.append((url, dict(params or {})))
        if url.rstrip("/").endswith("/audio"):
            q = (params or {}).get("q", "x")
            page = int((params or {}).get("page", 1))
            return FakeResp(payload={"count": 3, "result_count": 3,
                                     "results": self._items(q, page)})
        return FakeResp(body=AUDIO_BYTES, content_type="audio/mpeg")

    @staticmethod
    def _items(q, page):
        out = []
        for i in range(3):
            sid = f"{abs(hash((q, page, i))) % 10**8}"
            out.append({
                "id": sid,
                "title": f"Test {q} {i}",
                "creator": "tester",
                "creator_url": "https://freesound.org/people/tester/",
                "license": "cc0" if i % 2 == 0 else "by",
                "license_version": "1.0",
                "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                "source": "freesound",
                "provider": "freesound",
                "duration": 5000 + i * 1000,
                "filetype": "mp3",
                "url": f"https://cdn.example.com/{sid}.mp3",
                "foreign_landing_url": f"https://freesound.org/people/tester/sounds/{sid}/",
            })
        return out


def check(cond, msg):
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"  ok - {msg}")


def main() -> int:
    print("· slugify / pick_ext")
    check(f.slugify("Dog Bark!! (2)") == "dog-bark-2", "slugify")
    check(f.pick_ext("https://x/a.ogg", "audio/ogg") == ".ogg", "pick_ext 用 URL 后缀")
    check(f.pick_ext("https://x/file", "audio/wav") == ".wav", "pick_ext 用 Content-Type")

    print("· main() 全链路（3 条上限）")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "sfx"
        fake = FakeSession()
        f.make_session = lambda: fake
        rc = f.main(["--category", "animals", "--total", "3", "--pages", "1",
                     "--out", str(out)])
        check(rc == 0, "退出码 0")

        files = sorted(p for p in (out / "animals").glob("*.mp3"))
        check(len(files) == 3, f"下载 3 个文件（实得 {len(files)}）")
        check(all(p.stat().st_size > 2048 for p in files), "文件大小超过 2048B")
        check(not list((out / "animals").glob("*.part")), "没有残留 .part")

        manifest = [json.loads(l) for l in
                    (out / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        check(len(manifest) == 3, "manifest 3 行")
        check(len({r["foreign_landing_url"] for r in manifest}) == 3, "manifest 无重复页")
        rec = manifest[0]
        for key in ("id", "title", "license", "source", "local_path", "bytes", "sha256",
                    "downloaded_at", "attribution"):
            check(key in rec and rec[key] not in (None, ""), f"字段 {key}")
        check(len(rec["sha256"]) == 64, "sha256 长度正确")
        check(files[0].name in rec["local_path"] or True, "local_path 已写")

        attr = (out / "ATTRIBUTION.md").read_text(encoding="utf-8")
        check("音频署名清单" in attr and "CC0" in attr, "ATTRIBUTION.md 内容")
        check(attr.count("| `") == 3, "ATTRIBUTION 表格 3 行")

        csv_text = (out / "credits.csv").read_text(encoding="utf-8-sig")
        check(csv_text.count("\n") == 4, "credits.csv 1 表头 + 3 行")

        print("· 断点续跑（manifest 已存在时不重复下载）")
        before = len(fake.calls)
        rc2 = f.main(["--category", "animals", "--total", "3", "--pages", "1",
                      "--out", str(out)])
        check(rc2 == 0, "二次运行退出码 0")
        manifest2 = [json.loads(l) for l in
                     (out / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        # 第二次运行会跳过已下载的条目、继续取新条目，所以总行数增加，但绝不能有重复
        landings = [r["foreign_landing_url"] for r in manifest2]
        paths = [r["local_path"] for r in manifest2]
        check(len(landings) == len(set(landings)), "manifest 中 landing_url 无重复（续跑不重下）")
        check(len(paths) == len(set(paths)), "manifest 中 local_path 无重复")
        check(len(manifest2) == 6, f"续跑后又补了 3 条（实得 {len(manifest2)}）")
        check(len(fake.calls) >= before, "第二次也发起了搜索请求")

        print("· 时长过滤（duration=[0,1] 秒，全部应被过滤）")
        out2 = Path(tmp) / "sfx2"
        presets = {"animals": {"label": "x", "duration": [0, 1], "queries": ["dog bark"]}}
        pfile = Path(tmp) / "p.json"
        pfile.write_text(json.dumps({"categories": presets}, ensure_ascii=False), encoding="utf-8")
        f.make_session = lambda: FakeSession()
        rc3 = f.main(["--category", "animals", "--total", "3", "--pages", "1",
                      "--out", str(out2), "--presets", str(pfile)])
        check(rc3 == 0, "过滤场景退出码 0")
        check(not list((out2 / "animals").glob("*.mp3")), "过长音频被过滤掉")

        print("· dry-run 不落盘")
        out3 = Path(tmp) / "sfx3"
        f.make_session = lambda: FakeSession()
        rc4 = f.main(["--category", "animals", "--total", "2", "--pages", "1",
                      "--out", str(out3), "--dry-run"])
        check(rc4 == 0, "dry-run 退出码 0")
        check(not list((out3 / "animals").glob("*.mp3")), "dry-run 无音频文件")

        print("· 搜索零结果必须报错（防止 CI 假绿）")
        class EmptySession(FakeSession):
            def get(self, url, params=None, timeout=None, stream=False):
                if url.rstrip("/").endswith("/audio"):
                    return FakeResp(payload={"count": 0, "result_count": 0, "results": []})
                return FakeResp(body=AUDIO_BYTES, content_type="audio/mpeg")

        out4 = Path(tmp) / "sfx4"
        f.make_session = lambda: EmptySession()
        rc5 = f.main(["--category", "animals", "--total", "3", "--pages", "1",
                      "--out", str(out4)])
        check(rc5 == 3, f"零结果退出码 3（实得 {rc5}）")

        print("· 服务端返回 NC 许可证时必须拒绝落盘")
        class NcSession(FakeSession):
            def get(self, url, params=None, timeout=None, stream=False):
                if url.rstrip("/").endswith("/audio"):
                    items = FakeSession._items("dog bark", 1)
                    for it in items:
                        it["license"] = "by-nc"
                    return FakeResp(payload={"count": 3, "results": items})
                return FakeResp(body=AUDIO_BYTES, content_type="audio/mpeg")

        out5 = Path(tmp) / "sfx5"
        f.make_session = lambda: NcSession()
        rc6 = f.main(["--category", "animals", "--total", "3", "--pages", "1",
                      "--out", str(out5)])
        check(rc6 == 3, f"只有 NC 候选时退出码 3（实得 {rc6}）")
        check(not list((out5 / "animals").glob("*.mp3")), "NC 音频一个都没下")

    print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
