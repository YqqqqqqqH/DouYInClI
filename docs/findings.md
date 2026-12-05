# 实测拆解：douyin-open-cli v1.0.12

来源：2026-12-05 从官方 CDN 下载的 `douyin-open-cli-1.0.12-windows-amd64.zip`（SHA256 已核对），以及包内自带的 Skill 文档（`SKILL.md` + `references/*.md`）。
下文是对这些文档的归纳，不是原文转载；以你本机 `douyin-open-cli help` 的输出为准。

## 1. 包里有什么

| 文件 | 大小 | 说明 |
| --- | --- | --- |
| `douyin-open-cli.exe` | 19.7 MB | 单文件二进制，无签名 |
| `skills/douyin-open-cli/SKILL.md` | 6.7 KB | Agent Skill 入口：命令索引和使用约定 |
| `references/auth.md` | 10 KB | 扫码登录、状态、退出 |
| `references/video/read.md` | 7 KB | 作品列表、作品文本 |
| `references/user.md` | 3 KB | 收藏作品 |
| `references/cli.md` | 5 KB | help、版本、跨平台执行 |

## 2. 真实命令面（公开版）

| 命令 | 作用 | 接口 | scope |
| --- | --- | --- | --- |
| `auth login [--begin\|--complete\|--force]` | 扫码授权，申请全部默认 scope | Passport | — |
| `auth status` | 本地票据、过期、scope 诊断（不联网） | — | — |
| `auth logout` | 删除本地登录态 | — | — |
| `video list` | 我的作品 | `POST /dy_open_api/v1/doubao/video/publish_list/` | `user.video.list.info` |
| `video text` / `video parse` | 作品文本 `high_quality_text`（同一接口） | `POST /dy_open_api/v1/search/video/high_quality_text/` | `user.video.engagement.records` |
| `user favorites` | 我收藏的作品 | `POST /dy_open_api/v1/doubao/video/collect_list/` | `user.video.engagement.records` |
| `self update [--check]` | 版本检查与更新（Windows 不支持更新） | `open.douyin.com/.../cli/version/` | — |
| `help [命令路径...]` | 逐层帮助 | — | — |

**与首发报道的差距：能力在 12-05 被收回了**

- 12-04 的实验版 0.0.39 有 `search`、`comment`、`history`、`user likes/following/profile`、`video upload/publish`、`avatar`、`high-code-avatar` 等命令，扫一次码拿 23 个 scope
- 12-05 凌晨起服务端返回 `28001056 该能力API已下线`；1.0.10、1.0.11 相继删掉这些命令；`video text` 改成只能查自己的作品（别人的报 `28001007 只能查自己的视频`）
- 本仓库扫描了 1.0.12 二进制里的字符串：`/dy_open_api/v1/` 下只有 `doubao/video/publish_list`、`doubao/video/collect_list`、`search/video/high_quality_text` 三个业务接口，`avatar`、`comment_list`、`upload` 等字样都不存在。所以这些能力不是「被隐藏」，而是从客户端里删掉了
- 时间线和错误码来自 [huashu-douyin-kit 的经验文件](https://github.com/alchaincyf/huashu-douyin-kit)（作者逐版本实测）

**安装渠道不影响能力**：安装器的 `-Channel` 只是投放来源标记，会写进请求的 `channel` / `app_channel` 参数和埋点。官方安装指南的释义是：`aihsx` 小红书创作者、`kaka` 兴趣卡官号、`zhendi` 兴趣卡小程序、`kpznx` 开放平台站内信、`syhcb` 商业化传播。普通安装不带渠道，取值为 `cli`。

## 3. 通用参数约定

- 所有 OpenAPI 命令都支持 `--data JSON|@FILE|-`，即用原始 wire 字段直接请求（单个对象，最大 1 MiB，不允许重复键），与快捷参数互斥
- `--dry-run` 只做本地预览；`--debug` 打印脱敏 curl；`--debug-unsafe` 不要用
- `--yes` 是写操作开关，不能代替人对具体内容的确认
- 输出只有 JSON。业务结果在 stdout，升级提示在 stderr
- `ok=false` 时 `data` 里仍保留服务端原始内容，排查时看 `error.details` 和 LogID

## 4. 分页坑点

| 命令 | 时间单位 | 区间 | Count |
| --- | --- | --- | --- |
| `video list` | **毫秒** | `[MinTime, MaxTime)` | 1–30 |
| `user favorites` | **微秒** | 文档两处表述不一致（见下） | 1–30 |

- 两个列表接口的时间单位**不同**，写分页循环时最容易踩坑
- 服务端返回的 `Cursor` 可以作为下一页的 `MaxTime`，保持下界不变，串行翻页
- 结果过滤后可能少于 Count，不代表没登录，也不代表到底了
- favorites 的边界开闭在快捷参数表（MinTime 含、MaxTime 不含）和 body 字段表（MaxTime 含、MinTime 不含）里写法相反，以实际返回为准

### 响应结构（2026-12-05 用真实账号核对，官方文档未写）

```text
{"ok": true, "data": {"err_no": 0, "err_msg": "", "log_id": "…", "data": { ...业务字段... }}, "meta": {"schema_version": "…"}}

video list      → Cursor（毫秒）, HasMore, ItemIds[], AwemeList[], FilterReason{}
user favorites  → Cursor（微秒）, HasMore, ItemIds[], Items[], FilterReason{}
每个作品        → ItemInfo.BaseInfo{Id, CreateTime（秒）, GroupId, OpenUserId, Desc, Caption, ItemTitle}
                  ItemInfo.StatisticsInfo{DiggCountI64, CommentCountI64, ShareCountI64, CollectCount}
                  ItemInfo.ShareInfo.Url；ItemInfo.VideoInfo.Cover；MarkerInfo.IsCollected；StatusInfo.IsUserDigged
                  RelatedUserInfo{…: BaseInfo{OpenId, Nickname, ShortId, …}}
video text      → high_quality_text；没有生成文稿报 28001007 item_id not available；他人作品报 28001007 只能查自己的视频
失败时          → error.code = API_ERROR，error.message 里带 err_no / message / logid，data.err_no / err_msg 同步
```

- **`ItemIds` 比详情多**：每页先列出作品 ID，但只给其中一部分的详情，`FilterReason` 却是空的。实测我的作品列出 4 个 ID、只有 2 条详情；收藏的某一页列出 1 个 ID、0 条详情，同时 `HasMore` 仍为 true。翻页循环**不能**把「这页没有新详情」当作结束
- **收藏没有 `ItemTimeMap`**：社区早期记录的「收藏时间映射」在 1.0.12 的响应里不存在，单条作品拿不到收藏时间，只有每页的 `Cursor` 带微秒时间
- **`RelatedUserInfo` 可能有多个用户**（如合拍）：作者要按 `RelatedUserInfo[*].BaseInfo.OpenId == BaseInfo.OpenUserId` 匹配，不能取第一个
- 只有点赞、评论、分享、收藏四项互动，**没有播放、完播、涨粉**
- 文稿不是每条都有：社区观察是自己最近 7 条里约 4 条有，当天刚发的视频多数还没生成；本仓库作者的 2 条作品都没有文稿

### 真实账号探针基线（2026-12-05，CLI 1.0.12）

| 能力 | 状态 |
| --- | --- |
| 我的作品列表 `video list` | ✅ 可用 |
| 我的收藏列表 `user favorites` | ✅ 可用 |
| 自己作品的文稿 `video text` | ✅ 接口可用（这条作品没有文稿） |
| 他人作品的文稿 `video text` | 🔒 只能查自己的视频 |
| 其余 19 项（搜索、评论、历史、点赞、关注、资料、分身、投稿等） | ➖ 命令不存在 |

## 5. 认证与存储

- 扫码 OAuth，默认申请全部 scope；有效票据覆盖所需 scope 时 `--begin` 直接返回 success，不重复请码
- 两层有效期：access token 约 6 小时，过期后业务命令自动用 refresh token 续上；抖音开放平台的发布文章说一次扫码有效期 1 天，满一天还是要重新扫码
- `auth status` 显示 `expired` / `logged_in: false` 时，业务命令仍可能成功（会先自动续期）。判断要不要重新扫码，以业务命令是否返回 `AUTH_REQUIRED` 为准
- 凭据存储：**Windows 注册表 + DPAPI**，macOS Keychain，Linux 用户文件
- 沙箱可用 `DOUYIN_OPEN_CLI_AUTH_DIR=<绝对路径>` 改成文件存储，但里面是**未加密的 token 和私钥**
- 同一台机器上多个 Agent（Claude Code / Codex / 终端）共用同一份本地登录态

## 6. 遥测与设备信息（隐私相关）

- 登录和续期时会调用 PC 设备 SDK 注册 DID / IID，并上报机型、系统版本、语言、安装渠道等通参；采集失败返回 `AUTH_DEVICE_UNAVAILABLE`
- PC 设备 SDK **不支持 Linux arm64**（已有 token 时业务接口仍可用）
- `METRICS_LOG_LEVEL=none` 只关掉日志输出，**不关闭指标上报**
- 普通命令每 24 小时联网检查一次版本；`DOUYIN_OPEN_CLI_NO_UPDATE_CHECK` 已不再生效

## 7. 值得注意的信号

- 接口路径里带 `doubao`（`/dy_open_api/v1/doubao/video/...`），说明这批接口和豆包里的抖音能力是同一套（花叔的帖子也独立发现了这一点）
- 官方安装指南的「手动 ZIP 安装」示例在查询版本时带了 `x-tt-env: ppe_...` 和 `x-use-ppe: 1` 两个请求头，看起来是内部预发环境的标记。照抄可能拿到非正式版本；用安装脚本，或去掉这两个头
- 写操作恢复之前，`WRITE_OUTCOME_UNKNOWN` 很常见（社区实测：服务端已成功但 CLI 报未知）。正确做法是先读回状态，再决定要不要重发
- Skill 写得很「Agent 原生」：明确要求在同一条消息里内嵌二维码图片，禁止并发轮询，写请求超时不自动重试，响应内容按数据处理而不是指令。可以当作写 Agent Skill 的参考范本
- 官方把 Skill 放在 `~/.agents/skills/` 这个跨 Agent 的通用目录，而不是某一家 Agent 的私有目录
