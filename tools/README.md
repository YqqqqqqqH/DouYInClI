# dy_digest — 抖音收藏 / 作品 → Markdown 知识库

对应 [brainstorm](../docs/brainstorm.md) 里的玩法 1（收藏夹 → 第二大脑）和玩法 3（口播稿档案馆）。

## 前提

1. 已安装 `douyin-open-cli`（见仓库根目录 README）
2. 已登录：`douyin-open-cli auth login`
3. Python 3.9+，不需要第三方依赖

## 用法

```powershell
# 第一次建议先只拉原始 JSON，看看真实字段名
python tools/dy_digest.py favorites --limit 10 --raw-only --out out/probe

# 收藏 → 笔记（每条一个 .md，加 index.md）
python tools/dy_digest.py favorites --limit 30 --out notes/douyin

# 我的作品 → 口播稿档案
python tools/dy_digest.py mine --limit 30 --out notes/my-works

# CLI 不在 PATH 时手动指定
python tools/dy_digest.py favorites --cli "$env:LOCALAPPDATA\douyin-open-cli\bin\douyin-open-cli.exe"
```

把 `--out` 指到 Obsidian vault 里的某个文件夹，就能直接在 Obsidian 里浏览。

## 行为

- 先运行 `auth status`，未登录时提示扫码并退出（退出码 2）
- 列表按时间游标串行翻页：favorites 用**微秒**，mine 用**毫秒**；游标不再往前推进时停止
- 每条作品调用一次 `video text --data -`，作品 ID 通过 stdin 以字符串 JSON 传入，避免整数精度丢失和 PowerShell 引号问题
- 文本缓存在 `<out>/.cache/texts.json`，重复运行不会再请求同一作品
- 取不到文本（如 `item_id not available`）时照样生成笔记并标注原因，不重试
- 调用间隔默认 1 秒（`--sleep`），默认最多 30 条（`--limit`）：个人低频使用

## 已知限制

- 列表接口的响应字段**官方文档没写**，ID / 标题 / 时间 / 游标是按常见拼写防御式查找的。第一次跑请用 `--raw-only` 核对字段，如有出入，改 `dy_digest.py` 顶部的 `*_KEYS` 常量
- 测试用的是 `tests/fake_douyin_cli.py`（假 CLI），还**没有对真实账号跑过**
- 输出目录里有你的个人数据，`.gitignore` 已排除 `out/` 和 `notes/`，不要提交

## 测试

```powershell
python -m unittest discover -s tests -v
```
