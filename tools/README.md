# tools

两个基于官方 `douyin-open-cli` 的小工具，都只用 Python 3.9+ 标准库。

| 工具 | 用途 | 对应 brainstorm |
| --- | --- | --- |
| [dy_probe.py](dy_probe.py) | 能力探针：每天检查哪些能力可用，变化时提醒 | G |
| [dy_digest.py](dy_digest.py) | 作品 / 收藏 → Markdown 知识库和复盘表 | A、F |

前提：已安装 `douyin-open-cli` 并扫码登录（见仓库根目录 README）。CLI 不在 PATH 时，两个工具都可以用 `--cli <路径>` 指定。

---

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

## 测试

```powershell
python -m unittest discover -s tests -v
```

[`tests/fake_douyin_cli.py`](../tests/fake_douyin_cli.py) 模拟 CLI，有两套配置：

- `rollback`（默认）：12-05 之后的公开版
- `restored`：假想的「能力恢复版」，用来验证探针能发现恢复的命令、`28001056`、参数变化和全新命令

假 CLI 一旦收到写命令就会返回错误码 9，测试借此保证工具从不调用写命令。
