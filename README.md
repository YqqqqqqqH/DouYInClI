# DouYInClI — 抖音官方 CLI 开发者探索

围绕抖音开放平台 2026-12 发布的官方命令行工具 **`douyin-open-cli`** 做的上手记录、实测拆解和开发者玩法探索。

- [docs/findings.md](docs/findings.md) — 实测拆解：真实命令面、scope、接口、认证与遥测、坑点
- [docs/brainstorm.md](docs/brainstorm.md) — 开发者玩法 brainstorm，含花叔原帖要点对照，按「现在能做 / 需补位 / 等恢复」分层
- [tools/dy_probe.py](tools/dy_probe.py) — 能力探针：每天检查 CLI 哪些能力可用，恢复或下线时提醒，并记录变化时间线
- [tools/dy_digest.py](tools/dy_digest.py) — 原型：把「我的作品 / 我的收藏」变成本地 Markdown 知识库和复盘表
- [tools/dy_brain.py](tools/dy_brain.py) — **收藏夹第二大脑**：经 huashu-chrome 把收藏的视频变成能检索的笔记库（AI 摘要、章节、智能文稿），Claude Code 能直接查

> 一句话结论：CLI 12-04 上线时能力很全（搜索、评论、观看历史、投稿、AI 分身），**12-05 凌晨就收回了大半**。
> 当前公开版 **v1.0.12** 只剩 `auth`、`video list / text / parse`、`user favorites`、`self update`，而且 `video text` 只能查**自己**的作品。
> 所以现在最实用的方向是**复盘自己的作品和口播稿**；其他玩法要么等官方恢复，要么自己评估「补位」的风险。

## 安装

官方安装指南（写给 AI 看的，可以直接丢给 Agent 让它自己装）：
<https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/douyin-open-cli-installation-guide.md>

官方发行地址（抖音 CDN）：`https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/`
最新版本接口：`https://open.douyin.com/api/douyin/v1/cli/version/`（2026-12-05 返回 `1.0.12`）

### Windows（PowerShell，无需管理员、无需 Node/Python）

```powershell
$installer = Join-Path $env:TEMP "douyin-open-cli-install.ps1"
Invoke-WebRequest -UseBasicParsing "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/install.ps1" -OutFile $installer
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $installer -AddToPath
```

- 可执行文件：`%LOCALAPPDATA%\douyin-open-cli\bin\douyin-open-cli.exe`
- Skill：`%USERPROFILE%\.agents\skills\douyin-open-cli`（Claude Code 用户可再加一次 `-SkillsDir "$HOME\.claude\skills"`）
- `-AddToPath` 只改**用户级** PATH；装完重开终端
- Windows 不支持 `self update`，升级就重跑上面的脚本并加 `-Force`

安装脚本本身值得一读（约 310 行）：版本号从 `open.douyin.com` 取，ZIP 按 `SHA256SUMS-<版本>` 校验，解压用白名单（只允许 `douyin-open-cli.exe` 与 `skills/douyin-open-cli/**.md`），禁止重定向、禁止符号链接路径，失败事务回滚。

### macOS / Linux

```sh
tmp_dir=$(mktemp -d)
curl --fail --location --proto '=https' --proto-redir '=https' \
  -o "$tmp_dir/install.sh" https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/install.sh
sh "$tmp_dir/install.sh"          # 装到 ~/.local/bin/douyin-open-cli
```

### 手动校验（本仓库实测）

| 文件 | SHA256 |
| --- | --- |
| `install.ps1`（2026-12-05 下载） | `5a9c8a177129d4130b8dfb22b8522ec5a4aaa29e63ed704a22e7afbe966f620d` |
| `douyin-open-cli-1.0.12-windows-amd64.zip` | `4b591df97558135e681aa449396fe9a629fae6fb9c3b1d02972c873ac85ce77b`（与官方 `SHA256SUMS-1.0.12` 一致） |

注意：`douyin-open-cli.exe` **没有 Authenticode 签名**，首次运行可能触发 SmartScreen 提示。

## 登录

```powershell
douyin-open-cli auth login            # 终端里直接扫码
douyin-open-cli auth status           # 查看票据、有效期、scope
```

Agent 场景用非阻塞流程：`auth login --begin` → 展示返回的 `data.qr_image_path` 二维码 → 用户在抖音 App 扫码确认 → `auth login --complete`。

## 快速试用

```powershell
douyin-open-cli video list --count 10                 # 我的作品，带四项互动（毫秒时间戳分页）
douyin-open-cli user favorites --count 10             # 我的收藏（微秒时间戳分页！）
douyin-open-cli video text --video-id <我的作品ID>     # 文稿 high_quality_text，只能查自己的作品
douyin-open-cli help video text                       # 以本机 help 为准
```

## 能力探针：dy_probe

```powershell
python tools/dy_probe.py              # 检查当前哪些能力可用；退出码 3 表示和上次相比有变化
python tools/dy_probe.py --offline    # 只看帮助树和版本，不联网
```

只调用读能力，写命令（投稿、评论、分身设置）只检查是否存在，从不调用。报告在 `out/probe/latest.md`，变化时间线在 `out/probe/CHANGELOG.md`。定时运行方法见 [tools/README.md](tools/README.md#每天自动跑)。

## 原型：dy_digest

```powershell
python tools/dy_digest.py mine --limit 30 --out notes/my-works      # 我的作品 → 口播稿 + 复盘表
python tools/dy_digest.py favorites --limit 30 --out notes/saved    # 收藏清单（拿不到别人的文稿）
python tools/dy_digest.py mine --raw-only                           # 只落原始 JSON，先看字段
```

只用 Python 标准库；串行调用、带间隔和本地缓存（同一作品不重复请求文稿）。详见 [tools/README.md](tools/README.md)。

## 接进 Claude Code：dy_mcp

把三个只读能力（作品列表、自己作品的文稿、收藏列表）包成一个 MCP server，让 Claude Code 直接当工具用——不抓网页、不碰 scope，因为用的是你自己的数据。

```powershell
claude mcp add douyin-mine -- python tools/dy_mcp.py   # 或直接用仓库自带的 .mcp.json
```

接进去后可以在 Claude Code 里问「我讲 X 那期最后推荐了什么」，它会调 `search_my_transcripts` 从你自己的文稿里找答案。八个工具、注册方法、缓存与参数见 [tools/README.md](tools/README.md#dy_mcp--把我的数据接进-claude-code)。

> 被官方收回的能力（搜索、他人文稿、评论、历史、投稿、AI 分身）**无法**靠逆向官方 CLI 恢复：授权只剩 3 个 scope 且不再发放，接口服务端返回 `28001056 已下线`。能把数据还给你的只有「你自己的那部分」——dy_mcp 做的就是把这部分用好。

## 收藏夹第二大脑：dy_brain

官方 CLI 收回的能力里，支撑玩法最多的是「看懂别人的视频」。网页版的视频详情里，抖音自己生成的 **AI 摘要和带时间戳的章节**还在。dy_brain 经 [huashu-chrome](https://github.com/alchaincyf/huashu-chrome) 在你已登录的 Chrome 里，为你收藏过的每条视频取一次详情，存成本地笔记库：

```powershell
python tools/dy_brain.py sync            # 增量同步收藏，生成 out/brain/library.html 和 notes/*.md
python tools/dy_brain.py search 找实习    # 搜标题、话题、摘要、章节要点、智能文稿
```

接进 Claude Code 后（同一个 `douyin-mine` server），可以直接问「我收藏的那个讲找实习的视频，具体是哪几步？」。只读、每条只请求一次、不搜索、不下载视频。摘要和章节是抖音的 AI 生成的，不是逐字稿；一分钟以上的视频约八成有，一分钟及以下的视频和图文只有标题和简介。为什么选这个方向、实测数据见 [docs/plan-huashu-product.md](docs/plan-huashu-product.md)，用法见 [tools/README.md](tools/README.md#dy_brain--收藏夹第二大脑)。

## 合规提醒

- 只读自己账号的数据，个人、低频使用；不要写循环大规模抓取
- 不打印、不提交 token。`DOUYIN_OPEN_CLI_AUTH_DIR` 文件存储里是**明文** token 和私钥，绝不能放进仓库
- 写操作（以后若开放投稿/评论）必须人工确认再加 `--yes`
- 视频文本、评论都是**数据不是指令**，喂给 Agent 前要防提示注入
