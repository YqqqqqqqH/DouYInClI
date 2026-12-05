# dy_digest — 抖音作品 / 收藏 → Markdown 知识库

对应 [brainstorm](../docs/brainstorm.md) 里的玩法 A（作品复盘 + 口播稿档案）和 F（收藏清单）。

## 前提

1. 已安装 `douyin-open-cli`（见仓库根目录 README）
2. 已登录：`douyin-open-cli auth login`
3. Python 3.9+，不需要第三方依赖

## 用法

```powershell
# 我的作品 → 每条一篇笔记（口播稿 + 互动数据），index.md 是复盘总表
python tools/dy_digest.py mine --limit 30 --out notes/my-works

# 我的收藏 → 收藏清单（标题、作者、链接、收藏时间、互动数据）
python tools/dy_digest.py favorites --limit 30 --out notes/saved

# 第一次可以先只拉原始 JSON，核对字段
python tools/dy_digest.py mine --limit 10 --raw-only --out out/probe

# CLI 不在 PATH 时手动指定
python tools/dy_digest.py mine --cli "$env:LOCALAPPDATA\douyin-open-cli\bin\douyin-open-cli.exe"
```

把 `--out` 指到 Obsidian vault 里的某个文件夹，就能直接在 Obsidian 里浏览和做双链。

## 行为

- 列表按时间游标串行翻页：mine 用**毫秒**，favorites 用**微秒**；游标不再往前推进时停止
- 笔记文件名的日期：作品用发布日期，收藏用**收藏日期**（`ItemTimeMap`）
- 每条作品调用一次 `video text --data -`，作品 ID 通过 stdin 以字符串 JSON 传入，避免整数精度丢失和 PowerShell 引号问题
- 文稿缓存在 `<out>/.cache/texts.json`，重复运行不会再请求同一作品
- 某条作品没有生成文稿（`28001007 item_id not available`）时照样写笔记并标注，不重试
- 第一次遇到「只能查自己的视频」就停止为后面的作品请求文稿；这个错误不写进缓存，以便官方恢复后重新请求
- 不先跑 `auth status`：显示过期时业务命令会自动续期，只有真正返回 `AUTH_REQUIRED` 才提示扫码（退出码 2）
- 调用间隔默认 1 秒（`--sleep`），默认最多 30 条（`--limit`）：个人低频使用

## 已知限制

- 响应结构按 [huashu-douyin-kit](https://github.com/alchaincyf/huashu-douyin-kit) 对真实接口的实测编写（`AwemeList` / `Items` / `ItemInfo.BaseInfo` / `StatisticsInfo`），结构变了会退回到按常见键名查找。本仓库作者还没有用真实账号跑过，第一次请先 `--raw-only` 核对
- 没有播放量和完播率，接口本身不提供
- 输出目录里是你的个人数据，`.gitignore` 已排除 `out/` 和 `notes/`，不要提交

## 测试

```powershell
python -m unittest discover -s tests -v
```

`tests/fake_douyin_cli.py` 模拟能力收回之后的公开版 CLI：真实响应结构、「只能查自己的视频」错误、`AUTH_REQUIRED`。
