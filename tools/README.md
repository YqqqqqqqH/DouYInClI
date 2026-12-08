# tools

几个读自己抖音数据的小工具，都只用 Python 3.9+ 标准库。dy_probe、dy_digest、dy_mcp 基于官方 `douyin-open-cli`；dy_brain 和 dy_retention 经 [huashu-chrome](https://github.com/alchaincyf/huashu-chrome) 走你自己已登录的 Chrome（共用 [dy_chrome.py](dy_chrome.py)）。

| 工具 | 用途 | 对应 brainstorm |
| --- | --- | --- |
| [dy_brain.py](dy_brain.py) | **收藏夹第二大脑**：把收藏的视频变成能检索的笔记库（AI 摘要、章节、智能文稿），Claude Code 能直接查 | F 完整版、第 3 节 |
| [dy_probe.py](dy_probe.py) | 能力探针：每天检查哪些能力可用，变化时提醒 | G |
| [dy_digest.py](dy_digest.py) | 作品 / 收藏 → Markdown 知识库和复盘表 | A、F |
| [dy_mcp.py](dy_mcp.py) | MCP server：把我的作品、文稿、收藏和 dy_brain 的笔记库做成 Claude Code 工具 | D |
| [dy_retention.py](dy_retention.py) | 留存曲线 × 字幕（实验性，见该节的局限） | 新 |

前提：用官方 CLI 的工具需要已安装 `douyin-open-cli` 并扫码登录（见仓库根目录 README），CLI 不在 PATH 时用 `--cli <路径>` 指定。dy_brain 和 dy_retention 不需要它，需要的是 huashu-chrome（见下文）。

---

## dy_brain — 收藏夹第二大脑

官方 CLI 12-05 之后最大的损失是**看不到别人视频的内容**：`video text` 只答自己的作品。但网页版的视频详情接口里，抖音自己生成的 **AI 摘要和带时间戳的章节**还在（一分钟以上的视频几乎都有），一部分视频还有整篇的 **AI 智能文稿**。dy_brain 把这些为你收藏过的每条视频拿下来，存成本地笔记库。

```powershell
python tools/dy_brain.py sync                 # 同步收藏（增量），完了自动生成笔记和 library.html
python tools/dy_brain.py sync --likes         # 把「喜欢」也收进来
python tools/dy_brain.py search 找实习         # 在收藏里搜（标题、话题、摘要、章节要点、文稿都搜）
python tools/dy_brain.py show 7559919022591249722
python tools/dy_brain.py build                # 不联网，从缓存重新生成笔记和页面
```

输出在 `out/brain/`（已被 `.gitignore` 排除，`--dir` 或 `DY_BRAIN_DIR` 可改）：

- `library.html`：单文件笔记库。即时全文检索，按文本档位 / 话题 / 作者 / 视频或图文筛选，点开看摘要、章节时间轴、智能文稿，一键跳回原视频
- `notes/*.md`：每条一篇 Markdown，带 frontmatter，Obsidian 直接打开
- `items/<id>.json`：每条一份缓存，永久保留；`covers/`：封面缩略图（CDN 链接会过期）
- 接进 Claude Code：dy_mcp 里的 `search_saved_videos`、`get_saved_video`、`list_saved_videos` 读的就是这份缓存，可以问「我收藏的那个讲找实习的视频，具体是哪几步？」

### 每条能拿到多少内容

| 档位 | 内容 | 我的 68 条收藏（2026-12-08） |
| --- | --- | --- |
| 智能文稿 | 抖音 AI 改写的整篇口播要点（Markdown），外加摘要和章节 | 3 |
| AI 摘要和章节 | 一段摘要 + 带时间戳的章节，部分章节下面还有分点细节 | 28 |
| 只有标题和简介 | 一分钟及以下的视频和图文都没有 AI 内容 | 37 |

按时长看：一分钟以上的视频 40 条里 31 条有 AI 内容（78%）；一分钟及以下的 19 条和图文 9 条一条都没有。

这些都是抖音的 AI 生成的，**不是逐字稿**；笔记和页面里都会注明，引用前回原视频核对。想要逐字稿只能下载视频再做语音识别，dy_brain 不做这件事。

### 怎么同步

1. 收藏列表：`POST /aweme/v1/web/aweme/listcollection/`（每页 20 条，游标是收藏时间）；`--likes` 再读 `GET /aweme/v1/web/aweme/favorite/`
2. 每条**新**视频一次详情 `GET /aweme/v1/web/aweme/detail/`：标题、作者、互动、时长、话题、摘要、章节
3. 详情里 `douyin_pc_video_extra_seo.ai_smartdoc` 非 0 的，再取一次智能文稿 `/aweme/v1/web/solution/anchor/deepcontent/`
4. `--comments N`：每条再取一页评论，留前 N 条高赞（默认不取）

请求都是从一个 www.douyin.com 后台标签页里发的同源 XHR，用页面自己的签名，工具不计算、不伪造签名。每次最多 `--max-requests`（默认 100）次请求，用完就停，下次接着来；已经缓存的视频不再请求。第一次会把收藏列表翻到底，以后遇到一整页都已同步过就停（`--full` 强制翻到底）。我的 68 条收藏从零同步一共 76 次请求、约 5 分钟（每次请求间隔 1.3 秒）；之后的增量同步，没有新收藏时只要 1 次列表请求。

失效的视频（作者删了或设了私密）记在 `state.json` 的 `missing` 里，不再重试。

**不碰搜索**：搜索接口一个会话搜几次就会弹验证码，dy_brain 从不调用它。遇到验证码或一直拿到空响应时，工具会停下（退出码 2），在 Chrome 里打开抖音手动过一下再跑。

### 前提

和 dy_retention 一样：装好 huashu-chrome 和它的 Chrome 扩展（`npx -y huashu-chrome install`），Chrome 里登录 www.douyin.com。新开的后台标签页要等签名脚本加载好（大约 5～30 秒），工具会自己等。

## dy_probe — 能力探针

命令还在，不等于能力能用（12-05 时分身命令都在，调用全部返回 `28001056`）。探针每次运行做四件事：

1. **读帮助树**（不联网）：逐层运行 `--help`，记下当前有哪些命令和参数。恢复的命令、全新的命令都会自动出现
2. **调用读能力**：每个已知读能力调一次，用最小参数（如 `--count 1`），然后分类
3. **只查写命令是否存在**：上传、投稿、发评论、回评论、分身创建和设置等**从不调用**
4. **对比上次**：保存快照，与上次已知状态对比，追加 `CHANGELOG.md`，生成 `latest.md`

```powershell
python tools/dy_probe.py                       # 默认状态目录 out/probe
python tools/dy_probe.py --offline             # 只看帮助树和版本，不发任何网络请求
python tools/dy_probe.py --state-dir probe-log # 换个目录
```

### 状态含义

| 状态 | 含义 |
| --- | --- |
| ✅ 可用 | 调用成功（或接口可用，只是这条作品没有数据） |
| 🔒 只能查自己 | 如 `video text` 查他人作品报 `28001007 只能查自己的视频` |
| ⛔ 服务端已下线 | 命令在，服务端返回 `28001056 该能力API已下线` |
| 🔑 需要重新授权 | 缺新 scope：重新 `auth login` 才能用 |
| ❓ 参数待确认 | 命令在，但参数和探针预设的不同（例如必填参数改名），看 `latest.md` 里的报错 |
| 📝 写命令存在 | 写命令出现在帮助里，探针不会调用 |
| ➖ 命令不存在 | 当前版本没有这条命令 |
| ⏭ / 🔑 需要登录 / ⚠️ 出错 | 本次没能确认，**不算变化**，报告里附「上次已知」状态 |

### 输出与退出码

- `out/probe/latest.md`：当前能力表和本次变化
- `out/probe/CHANGELOG.md`：每次有变化就追加一节，是一份能力变化时间线
- `out/probe/snapshots/*.json`：每次的快照，只含命令、参数、状态和错误码，**不含你的作品、收藏或 token**
- 退出码：`0` 无变化 · `3` 有变化 · `2` 需要登录 · `127` 找不到 CLI

第一次运行会记录基线。之后一旦有变化，就会出现类似下面的条目：

```text
- CLI 版本：1.0.12 → 1.1.0
- 新增 21 条命令，其中不在已知清单里的：`video stats`
- 他人作品的文稿（`video text`）：🔒 只能查自己 → ✅ 可用
- 搜索视频（`search video`）：➖ 命令不存在 → ✅ 可用
- AI 分身人设（`avatar profile get`）：➖ 命令不存在 → ⛔ 服务端已下线
```

### 每天自动跑

Windows 用 [`run_probe.cmd`](run_probe.cmd)：它切到仓库根目录运行探针，输出追加到 `out\probe\run.log`，**有变化时自动打开 `latest.md`**。用任务计划每天调用它（以当前用户身份运行，才能读到 DPAPI 里的登录态）：

```powershell
schtasks /Create /SC DAILY /ST 09:30 /TN "douyin-cli-probe" /TR "C:\path\to\DouYInClI\tools\run_probe.cmd"
```

- 默认用 PATH 里的 `python`；要指定解释器，设环境变量 `DY_PYTHON`
- 「只在用户登录时运行」：运行时会闪一下命令行窗口
- 查看 / 立即运行 / 删除：`schtasks /Query /TN douyin-cli-probe`、`schtasks /Run /TN douyin-cli-probe`、`schtasks /Delete /TN douyin-cli-probe /F`

macOS / Linux 用 cron：`30 9 * * * cd ~/DouYInClI && python3 tools/dy_probe.py`

每次约 4–17 个请求，间隔 1.5 秒（`--sleep`），一天一次就够。扫码登录约 1 天有效，过期时探针退出码为 `2`，需要重新扫码。

### 想公开分享能力时间线？

把 `--state-dir` 指到仓库里一个**不被忽略**的目录（例如 `probe-log/`）再提交即可，快照里没有个人数据。提交前仍建议看一眼 `latest.md` 的「说明」列，确认错误信息里没有意外内容。

---

## dy_digest — 作品 / 收藏 → Markdown 知识库

```powershell
# 我的作品 → 每条一篇笔记（口播稿 + 互动数据），index.md 是复盘总表
python tools/dy_digest.py mine --limit 30 --out notes/my-works

# 我的收藏 → 收藏清单（标题、作者、链接、收藏时间、互动数据）
python tools/dy_digest.py favorites --limit 30 --out notes/saved

# 第一次可以先只拉原始 JSON，核对字段
python tools/dy_digest.py mine --limit 10 --raw-only --out out/probe-raw
```

把 `--out` 指到 Obsidian vault 里的某个文件夹，就能直接在 Obsidian 里浏览和做双链。

### 行为

- 列表按时间游标串行翻页：mine 用**毫秒**，favorites 用**微秒**；游标不再往前推进时停止
- 笔记文件名的日期：发布日期；如果接口给出单条收藏时间（`ItemTimeMap`，1.0.12 没有），收藏改用收藏日期
- 翻页不会因为「某页没有详情」而停：只要这页列出了 ID、`HasMore` 为 true 且游标在往前走，就继续翻；最多 50 页
- 每条作品调用一次 `video text --data -`，作品 ID 通过 stdin 以字符串 JSON 传入，避免整数精度丢失和 PowerShell 引号问题
- 文稿缓存在 `<out>/.cache/texts.json`，重复运行不会再请求同一作品
- 某条作品没有生成文稿（`28001007 item_id not available`）时照样写笔记并标注，不重试
- 第一次遇到「只能查自己的视频」就停止为后面的作品请求文稿；这个错误不写进缓存，以便官方恢复后重新请求
- 不先跑 `auth status`：显示过期时业务命令会自动续期，只有真正返回 `AUTH_REQUIRED` 才提示扫码（退出码 2）
- 调用间隔默认 1 秒（`--sleep`），默认最多 30 条（`--limit`）：个人低频使用

### 已知限制

- 2026-12-05 已用真实账号（CLI 1.0.12）核对过结构：标题、作者、时间、链接、四项互动全部能取到。结构变了会退回到按常见键名查找；以后升级 CLI 时可以先 `--raw-only` 核对
- 服务端会列出作品 ID 却不给其中一部分的详情，所以「取到的条数」常比请求的少，日志会说明被过滤了几个
- 1.0.12 的收藏接口没有单条收藏时间，收藏笔记的文件名日期用的是作品发布日期
- 没有播放量和完播率，接口本身不提供
- 输出目录里是你的个人数据，`.gitignore` 已排除 `out/` 和 `notes/`，不要提交

---

## dy_mcp — 把「我的数据」接进 Claude Code

`video list` / `video text` / `user favorites` 这三个**只读、只关于你自己**的能力，加上 dy_brain 的收藏笔记库，包成一个 MCP server，让 Claude Code（或 Codex 等）直接当工具调用。不碰写命令。对应 brainstorm 的 D「给 Agent 装上我的抖音记忆」。

### 八个工具

| 工具 | 作用 |
| --- | --- |
| `list_my_videos` | 我的作品 + 点赞/评论/分享/收藏（没有播放、完播，接口不给） |
| `list_favorites` | 我收藏的作品（标题、作者、链接、互动数据） |
| `get_my_transcript` | 我某条作品的口播文稿；只能查自己 |
| `search_my_transcripts` | 在我的文稿 / 标题 / 简介里搜关键词，回答「我哪期讲过 X」 |
| `refresh_my_library` | 重新拉取作品 + 文稿到本地缓存 |
| `search_saved_videos` | 在 dy_brain 的收藏缓存里搜（标题、话题、作者、AI 摘要、章节要点、智能文稿），回答「我收藏的那个讲 X 的视频」 |
| `get_saved_video` | 一条收藏的完整笔记：摘要、带时间戳的章节和要点、智能文稿；id 或抖音链接都行 |
| `list_saved_videos` | 按收藏时间倒序列出收藏，可按话题、作者、文本档位筛选 |

`search_my_transcripts` 第一次会把文稿同步进缓存（`out/mcp/library.json`，已被 `.gitignore` 排除），之后只读缓存，很快。文稿按作品 ID 永久缓存，和 dy_digest 一样同一条不重复请求。

后三个只读 dy_brain 的本地缓存（`out/brain/`），不联网、不调 CLI、不开浏览器；数据截至上次 `python tools/dy_brain.py sync`，每次结果里都带 `cache.last_sync`。缓存是空的时候会提示先同步。

### 接进 Claude Code

仓库根目录已带 [`.mcp.json`](../.mcp.json)（项目级配置）。在本仓库里打开 Claude Code，它会提示批准名为 `douyin-mine` 的 server，批准后即可使用。手动注册也行：

```powershell
claude mcp add douyin-mine -- python tools/dy_mcp.py
```

要求：`python` 在 PATH 上、`douyin-open-cli` 已安装并扫码登录（登录态约一天有效，过期时工具会提示重新 `auth login`）。CLI 不在默认位置时，给 `.mcp.json` 的 `args` 加 `"--cli", "C:\\完整路径\\douyin-open-cli.exe"`。

接进去以后，在 Claude Code 里可以直接问：

> 我讲 RAG 那期，最后推荐了哪三个库？

Claude Code 会调 `search_my_transcripts` 从你自己的文稿里找答案——不抓网页、不碰 scope，因为用的是你自己的数据，官方恢复与否都不影响。

> 我收藏的那个讲找实习的视频，具体是哪几步？

Claude Code 会先 `search_saved_videos` 找到那条，再 `get_saved_video` 读摘要和章节。

### 环境变量 / 参数

- `DY_MCP_STATE`（或 `--state-dir`）：缓存目录，默认 `out/mcp`
- `DY_MCP_SLEEP`（或 `--sleep`）：两次 CLI 调用的最小间隔，默认 0.5 秒
- `--cli`：CLI 命令，默认自动查找 `douyin-open-cli`
- `DY_BRAIN_DIR`（或 `--brain-dir`）：dy_brain 的缓存目录，默认 `out/brain`

传输用 MCP 的 stdio（按行分隔的 JSON-RPC 2.0）；stdout 只走协议消息，日志都在 stderr。只用 Python 标准库，复用 dy_digest 的 CLI 封装、翻页和文稿缓存。

## dy_retention — 流失点定位器（实验性）

创作者中心能画出留存曲线，但不告诉你观众是**听到哪一句**走的。这个工具把曲线和字幕对齐，再和抖音给的「同类作者」曲线逐段比较，找出比同类多走人的那几句。

> **局限**：留存曲线按**播放次数**统计，不是按人。同一个人重播、看第二遍时提前划走、拖进度条看细节再离开，都会被算成「在这里流失」。播放只有几百次的作品，这些行为足以左右曲线，排出来的「流失点」不一定是内容的问题。报告里的人数单位应读作「次播放」。

```powershell
# 先看看有哪些作品（id、时长、播放）
python tools/dy_retention.py works

# 代码直出的片子（vibe-knowledge-film 工程）：逐帧读出真实时间的字幕和章节，自动用 renders/final.mp4 截图
python tools/dy_retention.py run 7694589095540664539 --film "C:\path\to\berkson"

# 普通视频：给字幕文件和成片
python tools/dy_retention.py run <作品 id 或链接> --srt subs.srt --video final.mp4

# 什么都不给也能跑：按曲线自己的时间点排名
python tools/dy_retention.py run latest

# 改了参数想重出报告，不想再连浏览器
python tools/dy_retention.py run 7694589095540664539 --film "C:\path\to\berkson" --offline
```

输出在 `out/retention/<作品 id>/`（已被 `.gitignore` 排除）：

- `report.html`：单文件报告，可以直接发人。曲线（我的 vs 同类作者）、编号流失点、字幕轨、章节线、每个流失点的画面、逐句明细表，深色模式自适应
- `summary.md`：同样的结论，纯文本
- `work.json` / `retention.json`：原始数据，`--offline` 重出报告用
- `timeline.json`：从片子里读出的字幕时间轴（`film.js` 没改就复用，不重复读）
- `frames/`：截图

### 怎么算的

1. **切段**：按字幕把视频切开，短于 1.5 秒的停顿并进上一句（在停顿处走的人，是在对上一句做反应），长停顿单独成段（比如片头）
2. **每段算流失率**：当时还在看的人里，这一段走了多少比例
3. **和同类作者比**：同类曲线在同一位置的流失率 × 当时还在看的人数 = 「按同类水平应该走的人」，实际走的减去它就是**多走的人**，按这个排名
4. **前 2 秒单独算**：那是信息流里的划走，看的是封面和第一帧，报告里并排放 0 秒、1 秒、2 秒的画面
5. **样本门槛**：当时还在看的人少于 `--min-viewers`（默认 20）就不排名。播放几百次的作品，后半段往往只剩个位数观众，起伏都是噪声
6. **可信度**：按二项分布算差距有几个标准差，≥2 标「明显」，1～2 标「有可能」

没有同类曲线时，按流失的绝对人数排名，报告里会注明。

### 数据从哪来

两个创作者中心接口，都是普通 GET，不需要签名：作品列表 `janus/douyin/creator/pc/work_list`（时长、播放）和留存 `janus/douyin/creator/data/realtime/analysis/data_center?analysis_type=1`（我的曲线、同类作者曲线、抖音自己标的低谷）。曲线的点距随时长变：30 秒的视频每 1 秒一个点，3 分半的每 2 秒一个点，工具按实际点距处理。

工具通过 `huashu-chrome call` 在你的 Chrome 里开一个后台标签页、发这两个请求、再关掉，全程只读。要求：

- 装好 huashu-chrome 和它的 Chrome 扩展（`npx -y huashu-chrome install`），Chrome 里登录过 creator.douyin.com
- 工具会在 npm 缓存里找 `huashu-chrome/src/cli.js` 用 node 直接运行（Windows 上经过 npx.cmd 会弄坏 JSON 参数的引号）。找不到时设 `HUASHU_CHROME_CLI` 指向它

### 字幕从哪来

| 参数 | 说明 |
| --- | --- |
| `--film <工程>` | vibe-knowledge-film 工程。用 Playwright 打开片子，包一层 `VKit.subs` / `VKit.chapterMark`，按**真实时间**每 0.2 秒 seek 一次，记下画面上是哪句字幕、哪个章节。片子用了变速也没关系。3 分半的片子约 15 秒。需要 `pip install playwright`；引擎位置默认 `~/.claude/skills/vibe-knowledge-film/engine`，可用 `VK_ENGINE` 改 |
| `--srt <文件>` | SRT 或 WebVTT |
| `--cues <文件>` | JSON：`[{"a": 秒, "b": 秒, "text": "…"}]`，或 `cues` 子命令的输出（带章节） |

`python tools/dy_retention.py cues --film <工程> -o cues.json` 只导出时间轴。字幕时间轴、本地成片和发布作品的时长差超过 0.6 秒时，报告会提醒「可能不是同一版剪辑」。

## 测试

```powershell
python -m unittest discover -s tests -v
```

[`tests/fake_douyin_cli.py`](../tests/fake_douyin_cli.py) 模拟 CLI，有两套配置：

- `rollback`（默认）：12-05 之后的公开版
- `restored`：假想的「能力恢复版」，用来验证探针能发现恢复的命令、`28001056`、参数变化和全新命令

假 CLI 一旦收到写命令就会返回错误码 9，测试借此保证工具从不调用写命令。

dy_retention 的测试用假的 huashu-chrome（按真实 CLI 的输出格式应答），覆盖翻页找作品、未登录、HTTP 错误重试、标签页一定关掉、离线重出报告，以及标题里带 `</script>` 时报告不被注入。

dy_chrome 的测试覆盖页面签名没加载好时的退避重试、撞验证码立即停、只允许相对路径、eval 结果被截断时报错。dy_brain 的测试用假页面应答列表、详情、智能文稿和评论，覆盖两种章节格式、搜索排序和中文模糊匹配、请求预算用完后下次接着同步、列表没翻完时从上次停下的地方继续、失效视频、收藏和喜欢合并来源、封面下载失败不影响同步。
