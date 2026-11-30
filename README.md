# getYinxiao · Openverse 音效采集器

给产品内置一批**免费、可商用、可随产品分发**的音效素材。

- 数据源：[Openverse](https://openverse.org) 音频 API（自动带上作者、许可证、原始页面）
- 只采集 **CC0 / CC-BY**（默认），排除 NC（禁商用）和 ND（禁改编）
- 下载完成自动生成 `ATTRIBUTION.md` 与 `credits.csv`，随产品一起发布即可满足署名要求

> 说明：许可是**作品本身**的授权，不是 Openverse 授予的。CC0 / CC-BY 无论来自哪里都允许再分发；选 Openverse 是因为它是索引，许可证字段最规范、最好批量核对。

仓库分两层，**不要手工改音频**：

| 目录 | 是什么 | 谁生成 |
|---|---|---|
| `sfx_old/` | 原始素材（抓取时的文件名与时长） | GitHub Actions 自动提交 |
| `sfx_new/` | 成品（按规格裁剪、统一编码、标题在前命名） | 本地 `python tools/build.py` |

两层都进 Git，`.gitignore` 只忽略中间产物。想调整规格就改 `tools/build.py` 再重跑，原始层永远保持干净。

## 为什么走 GitHub Actions

`api.openverse.org` 在国内多地 DNS 被污染（解析到无关 IP），本机直连会超时。
GitHub Actions 跑在境外，可以直连，而且跑完能把文件直接提交回仓库，本地 `git pull` 就行。

## 用法

### 1. 触发采集

打开仓库 **Actions → fetch-sfx → Run workflow**，填写：

| 参数 | 说明 | 默认 |
|---|---|---|
| categories | `all` 或 `animals,traffic,life,ambience,human` | all |
| total | 总条数 | 400 |
| per_query | 每个关键词最多几条，留空自动分配 | 自动 |
| licenses | Openverse 许可证代码 | `cc0,by` |

跑完会按分类逐个提交到 `sfx_old/`（提交信息 `chore: fetch sfx <分类> (...)`），每类跑完立刻提交，所以随时能 `git pull` 看到进度。`animals` 单独给更大预算（默认 260 条），因为物种关键词最多。

> `presets.json` / `fetch_openverse.py` / workflow 自身有改动被 push 时也会自动跑一次。

### 2. 本地生成成品

需要 `ffmpeg` 与 `ffprobe`（Windows 用 [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) 的 release build，解压后把 `bin` 目录传进来即可）：

```powershell
python tools/build.py --ffmpeg "D:\ffmpeg\bin\ffmpeg.exe" --ffprobe "D:\ffmpeg\bin\ffprobe.exe" --dry-run
python tools/build.py --ffmpeg "D:\ffmpeg\bin\ffmpeg.exe" --ffprobe "D:\ffmpeg\bin\ffprobe.exe"
```

`--dry-run` 只打印每条会怎么处理，不写文件；真跑约 4 分钟（1200 多条）。

生成成品后再跑一次清单重建，把署名清单里的文件名换成成品层的名字：

```powershell
python tools/make_attribution.py
```

## 成品规格（2026-11-30 定稿）

先按 -40 dB 门限砍掉首尾静音，得到「有效时长」，再按分类处理：

**animals**
- 有效时长 < 0.8s：重复 2 次，中间静音 0.2s
- 有效时长 > 6s：取能量最强的 6s
- 其余：只砍首尾静音

**其他四个分类（traffic / life / ambience / human）**
- 有效时长 > 10s：取前 10s
- 其余：只砍首尾静音

所有成品统一 16 kHz 单声道、128 kbps mp3，文件名改成「标题_源站-ID」：

```text
freesound-856405__raining-in-bangkok.mp3   →   raining-in-bangkok_freesound-856405_.mp3
```

标题在前，找东西时不用记 ID；ID 留在名字和 `manifest.jsonl` 里，用于溯源和署名。

明细写在 `sfx_new/build_report.json`：每条的原时长、有效时长、成品时长、走了哪条规则。

## 输出结构

```text
sfx_old/                     原始层（Actions 提交）
├── animals/   freesound-<uuid>__<slug>.mp3
├── traffic/
├── life/
├── ambience/
├── human/
├── manifest.jsonl           每条记录的完整元数据（含 sha256、原始 URL、许可证）
├── ATTRIBUTION.md           按许可证分组、可直接贴进「关于/版权」页
└── credits.csv              表格版署名清单

sfx_new/                     成品层（build.py 生成）
├── animals/   <slug>_freesound-<uuid>_.mp3
├── traffic/  life/  ambience/  human/
└── build_report.json        每条的处理方式与时長
```

## 合规要点

1. **只分发 CC0 / CC-BY**。CC-BY 必须在产品的「关于/版权」页（或随包文档）里保留署名，直接引用 `ATTRIBUTION.md`。
2. **不要单独售卖音效文件本身**，作为产品功能的一部分分发没问题。
3. 保留 `manifest.jsonl`：它是每条音效的来源凭证，被质疑时可逐条回溯。
4. 排除项：NC（禁止商用）、ND（禁止改编）、来源站点要求登录的素材（脚本会跳过下载失败的）。

## 扩充关键词

编辑 `presets.json` 里的 `queries`（英文关键词效果最好，Openverse 对中文支持一般），提交后 Actions 会自动按新关键词补齐，已下载的不会重复（按 `foreign_landing_url` 去重）。

## 本地直连调试（需要能访问 Openverse）

```powershell
python -m pip install -r requirements.txt
python fetch_openverse.py --all --total 400 --dry-run   # 只看会下什么
python fetch_openverse.py --all --total 400
```

常用参数：

```text
--category animals        只跑某个分类，可重复
--per-query 10            每个关键词最多 10 条
--total 400               全局上限
--license cc0,by          许可证白名单
--source freesound        音频来源，默认 freesound（真正的音效库，别用 jamendo，那是音乐）
--pages 2                 每个关键词翻几页
--page-size 20            每页条数（匿名最多 20，带 token 最多 500；超了 API 直接 401）
--out sfx_old             输出目录
--dry-run                 只搜不下载
```

退出码：`0` 正常；`3` 说明「有候选但全下载失败」或「一个关键词都没搜到」——CI 会因此变红，不会假绿。

## 出问题了先跑体检

```text
python tools/diag_api.py --out diag/latest.txt   # 在能连 Openverse 的机器上
```

它会打印 6 组请求的状态码、`X-RateLimit-*`、返回条数、样例音频地址和试下载结果。
在 Actions 里由 `diag-api` 工作流自动跑，报告提交到 `diag/latest.txt`——**日志要登录才能看，
报告提交回仓库后本地 `git pull` 就能读**。

## 补缺失的元数据

早期采集时 `manifest.jsonl` 被 workflow 的 `git pull --autostash` 覆盖过，导致一部分
已下载的音频没有作者/许可证记录。`tools/backfill_meta.py` 会按文件名里的 ID 逐条回查
Openverse 详情接口补回记录，并重新生成 `ATTRIBUTION.md` 与 `credits.csv`：

```powershell
python tools/backfill_meta.py --dry-run          # 先看还差多少条
python tools/backfill_meta.py --limit 120        # 分批补，方便中断续跑
```

仓库里的 `backfill-meta` 工作流会自动跑它（每 120 条提交一次，中断不丢进度），也可以
**Actions → backfill-meta → Run workflow** 手动触发。抓取脚本本身已同步修正：workflow
的 wip 提交现在会把 `manifest.jsonl` 一起提交，不会再丢记录。

## 提升额度（可选）

匿名额度很低。到 <https://openverse.org> 注册后申请 API client，在仓库
**Settings → Secrets and variables → Actions** 里加：

- `OPENVERSE_CLIENT_ID`
- `OPENVERSE_CLIENT_SECRET`

脚本会自动走 `client_credentials` 换 token。

## 目录约定

本仓库只做「采集 + 生成成品」，不承担播放与业务逻辑。接入产品时把 `sfx_new/` 复制到主项目
（例如 `assets/sfx/`，主项目 `desktop/backend/build_sidecar.ps1` 会把整个 `assets/` 打进 MSI），
或直接用 `manifest.jsonl` 生成索引。
