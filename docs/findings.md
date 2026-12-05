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

**与媒体报道的差距**：首发报道（基于 v1.0.1）提到的 `search`、`video upload/publish`、`comment`、`history`、`avatar`、`high-code-avatar` 等在 v1.0.12 公开包的 Skill 里都没有。
SKILL.md 自己说这是「实验性客户端，能否访问由服务端渠道、应用权限和用户授权决定」。安装器支持 `-Channel` 参数，取值为 `aihsx / kaka / zhendi / kpznx / syhcb` 这 5 个白名单渠道。
推测：完整命令按渠道或灰度下发，公开渠道目前只开放「读」。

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

## 5. 认证与存储

- 扫码 OAuth，默认申请全部 scope；有效票据覆盖所需 scope 时 `--begin` 直接返回 success，不重复请码
- Access Token 过期时，业务命令会先用 refresh token 自动续期一次；续期失败才返回 `AUTH_REQUIRED`。第三方教程说授权 1 天有效，指的可能是 access token 本身
- 凭据存储：**Windows 注册表 + DPAPI**，macOS Keychain，Linux 用户文件
- 沙箱可用 `DOUYIN_OPEN_CLI_AUTH_DIR=<绝对路径>` 改成文件存储，但里面是**未加密的 token 和私钥**
- 同一台机器上多个 Agent（Claude Code / Codex / 终端）共用同一份本地登录态

## 6. 遥测与设备信息（隐私相关）

- 登录和续期时会调用 PC 设备 SDK 注册 DID / IID，并上报机型、系统版本、语言、安装渠道等通参；采集失败返回 `AUTH_DEVICE_UNAVAILABLE`
- PC 设备 SDK **不支持 Linux arm64**（已有 token 时业务接口仍可用）
- `METRICS_LOG_LEVEL=none` 只关掉日志输出，**不关闭指标上报**
- 普通命令每 24 小时联网检查一次版本；`DOUYIN_OPEN_CLI_NO_UPDATE_CHECK` 已不再生效

## 7. 值得注意的信号

- 接口路径里带 `doubao`（`/dy_open_api/v1/doubao/video/...`），说明这批接口和豆包里的抖音能力是同一套
- Skill 写得很「Agent 原生」：明确要求在同一条消息里内嵌二维码图片，禁止并发轮询，写请求超时不自动重试，响应内容按数据处理而不是指令。可以当作写 Agent Skill 的参考范本
- 官方把 Skill 放在 `~/.agents/skills/` 这个跨 Agent 的通用目录，而不是某一家 Agent 的私有目录
