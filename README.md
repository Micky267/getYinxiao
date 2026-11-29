# getYinxiao · Openverse 音效采集器

给产品内置一批**免费、可商用、可随产品分发**的音效素材。

- 数据源：[Openverse](https://openverse.org) 音频 API（自动带上作者、许可证、原始页面）
- 只采集 **CC0 / CC-BY**（默认），排除 NC（禁商用）和 ND（禁改编）
- 下载完成自动生成 `ATTRIBUTION.md` 与 `credits.csv`，随产品一起发布即可满足署名要求

> 说明：许可是**作品本身**的授权，不是 Openverse 授予的。CC0 / CC-BY 无论来自哪里都允许再分发；选 Openverse 是因为它是索引，许可证字段最规范、最好批量核对。

## 为什么走 GitHub Actions

`api.openverse.org` 在国内多地 DNS 被污染（解析到无关 IP），本机直连会超时。
GitHub Actions 跑在境外，可以直连，而且跑完能把文件直接提交回仓库，本地 `git pull` 就行。

## 用法

### 1. 推送本仓库

```powershell
cd getYinxiao
git add -A
git commit -m "feat: openverse sfx fetcher"
git push -u origin main
```

### 2. 触发采集

打开仓库 **Actions → fetch-sfx → Run workflow**，填写：

| 参数 | 说明 | 默认 |
|---|---|---|
| categories | `all` 或 `animals,traffic,life,ambience,human` | all |
| total | 总条数 | 400 |
| per_query | 每个关键词最多几条，留空自动分配 | 自动 |
| licenses | Openverse 许可证代码 | `cc0,by` |

跑完会自动把音频提交到 `sfx/` 目录（提交信息 `chore: fetch sfx (...)`），同时上传一份 artifact。
本地执行 `git pull` 即可拿到全部文件。

> 首次 push 时如果 `presets.json` 或脚本有变化，workflow 也会自动跑一次。

### 3. 本地运行（需要能访问 Openverse）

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
--out sfx                 输出目录
--dry-run                 只搜不下载
```

退出码：`0` 正常；`3` 说明「有候选但全下载失败」或「一个关键词都没搜到」——CI 会因此变红，不会假绿。

### 4. 出问题了先跑体检

```text
python tools/diag_api.py --out diag/latest.txt   # 在能连 Openverse 的机器上
```

它会打印 6 组请求的状态码、`X-RateLimit-*`、返回条数、样例音频地址和试下载结果。
在 Actions 里由 `diag-api` 工作流自动跑，报告提交到 `diag/latest.txt`——**日志要登录才能看，
报告提交回仓库后本地 `git pull` 就能读**。

### 5. 提升额度（可选）

匿名额度很低。到 <https://openverse.org> 注册后申请 API client，在仓库
**Settings → Secrets and variables → Actions** 里加：

- `OPENVERSE_CLIENT_ID`
- `OPENVERSE_CLIENT_SECRET`

脚本会自动走 `client_credentials` 换 token。

## 输出结构

```text
sfx/
├── animals/   freesound-856405__raining-in-bangkok.mp3
├── traffic/
├── life/
├── ambience/
├── human/
├── manifest.jsonl     每条记录的完整元数据（含 sha256、原始 URL、许可证）
├── ATTRIBUTION.md     按许可证分组、可直接贴进"关于/版权"页
├── credits.csv        表格版署名清单
└── failed 记录在日志里，重跑会自动跳过已下载文件
```

文件命名：`<来源>-<id>__<标题slug>.<扩展名>`，天然去重，重跑不会重复下载。

## 合规要点

1. **只分发 CC0 / CC-BY**。CC-BY 必须在产品的"关于/版权"页（或随包文档）里保留署名，直接引用 `ATTRIBUTION.md`。
2. **不要单独售卖音效文件本身**，作为产品功能的一部分分发没问题。
3. 保留 `manifest.jsonl`：它是每条音效的来源凭证，被质疑时可逐条回溯。
4. 排除项：NC（禁止商用）、ND（禁止改编）、来源站点要求登录的素材（脚本会跳过下载失败的）。

## 扩充关键词

编辑 `presets.json` 里的 `queries`（英文关键词效果最好，Openverse 对中文支持一般），
提交后 Actions 会自动按新关键词补齐，已下载的不会重复。

## 目录约定

本仓库只做"采集 + 生成清单"，不承担音频编辑。素材接入产品时，把 `sfx/` 复制到
主项目（例如 `assets/sfx/`），或直接用 `manifest.jsonl` 生成索引。
