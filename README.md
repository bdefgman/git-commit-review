# git-commit-review

提交前用 AI 按团队规范检查代码，不合规直接阻止 `git commit`。

## 功能

- **提交前拦截**：作为 `pre-commit` hook 运行，有违规就 `exit 1`，提交不产生
- **规范集中管理**：一条命令配置规范仓库，所有业务仓库共用，规则更新只需 `aicr rules sync`
- **提交时不联网**：只读本地规则文件，网络只在手动同步时使用
- **只看暂存区**：审查 `git diff --cached`，不受工作区未暂存改动影响
- **规则可追溯**：每条问题带规则 ID 和规范文件出处
- **代码片段可信**：片段从暂存区内容截取，不是模型复述的内容
- **防模型幻觉**：编造的规则会被丢弃，越界行号标记「位置待人工确认」
- **密钥扫描**：命中 AWS Key、`sk-*`、私钥等直接阻断，且不发送给模型
- **误报可控**：支持行内/文件级忽略指令，低置信度结论自动降级为警告
- **故障不阻塞**：模型超时或断网默认放行并提示（可配置为强制拦截）
- **兼容已有 hook**：自动备份并串联原有的 `pre-commit`，卸载时还原

## 用法

### 1. 安装工具

```bash
cd /path/to/git-commit-review
python3 -m venv .venv && .venv/bin/pip install -e .
export DEEPSEEK_API_KEY=sk-xxxx     # 建议写进 ~/.zshrc
```

想让 `aicr` 全局可用（任选其一）：

```bash
ln -s /path/to/git-commit-review/.venv/bin/aicr /usr/local/bin/aicr
# 或者 alias aicr=/path/to/git-commit-review/.venv/bin/aicr
```

### 2. 配置规范仓库（一次，任意目录执行）

```bash
aicr rules setup ~/IdeaProjects/java-coding-skills
# 或
aicr rules setup https://gitlab.example.com/team/coding-standards.git
```

配置只存一个值：`~/.config/git-commit-review/standards`。之后规则更新执行：

```bash
aicr rules sync
```

- 本地路径：执行 `git pull --ff-only`，不会动你的未提交改动
- https 地址：工具在 `~/.local/share/git-commit-review/standards/` 维护独占克隆，首次自动 clone
- 私有仓库凭据交给系统 git 凭据（credential helper），不要把 token 写进 URL

### 3. 写规范

规范文件放在规范仓库里，工具按约定自动发现：

1. `rules/*.md`（优先，全部加载）
2. 没有则使用 `.ai-review/rules.md`

每个文件用 HTML 注释声明规则 ID：

```markdown
<!-- rule: exception-swallow -->
### 禁止吞掉异常

捕获异常后必须抛出、补偿或记录 error 日志，禁止 catch 后什么也不做。
反例：`catch (Exception e) { log.info("failed"); }`
```

- `<!-- rule: xxx -->` 是规则 ID，用于报告定位和忽略指令
- 没有 ID 的段落只产生警告，不会阻断提交
- 可按扩展名过滤，写在文件开头的 front matter：

```markdown
---
applies_to: [".java", ".kt"]
---
```

### 4. 每个业务仓库安装 hook

```bash
cd /path/to/your-repo
aicr install
```

业务仓库不需要创建任何规范文件。个别仓库需要额外规则时，可以再加 `.ai-review/rules.md`，它是**追加**关系，同名规则以规范仓库为准。

### 5. 正常提交

```bash
git add .
git commit -m "feat: 订单改价"
```

违规时输出：

```
✗ AI Review 未通过：1 处阻断 / 1 处警告
规范: java-coding-skills@a1b2c3d · rules/common.md, rules/java.md @d5f04da9 · 耗时 6.2s

────────────────────────────────────────────
[阻断 1/1]  src/main/java/com/demo/order/OrderProcess.java:21
  规则: exception-swallow  (standards:rules/java.md)

      19 |         } catch (Exception e) {
      20 |             log.info("update order failed");
    > 21 |         }
    ↑ 捕获 Exception 后只打 info 日志，异常被吞掉
      建议: 改为 log.error 并抛出 BizException

共 1 处阻断 / 1 处警告
  修复后重新 git add 并提交；确需跳过时使用 git commit --no-verify
```

未配置规范仓库、或规则文件读不到时，提交会明确提示「本次没有做审查」并放行，不会静默通过。

## 常用命令

| 命令 | 说明 |
|---|---|
| `aicr install` | 安装 pre-commit hook |
| `aicr uninstall` | 卸载 hook 并还原原有 hook |
| `aicr rules` | 查看当前规范仓库、提交、工作区状态、规则文件与规则数 |
| `aicr rules setup <路径或 URL>` | 配置规范仓库（本地路径或 https 地址） |
| `aicr rules setup --clear` | 清除规范仓库配置 |
| `aicr rules sync` | 手动更新本地规则，打印提交变化与规则数变化 |
| `aicr run` | 手动审查当前暂存区 |
| `aicr run --dry-run` | 只打印将要发送的内容，不调用模型、不消耗 token |
| `aicr run --debug` | 把 prompt 和模型原始输出写入 `~/.cache/git-commit-review/debug/` |
| `aicr version` | 查看版本 |

## 忽略与跳过

```java
// ai-review-ignore                     忽略该行（及下一行）的全部问题
// ai-review-ignore: exception-swallow  只忽略指定规则
// ai-review-ignore-file: magic-number  忽略整个文件
```

```bash
GIT_REVIEW_SKIP=1 git commit -m "..."   # 临时跳过一次
git commit --no-verify -m "..."         # 同上
```

## 可选配置

日常只需要配置规范仓库，模型等高级项按需调整。业务仓库的 `.ai-review/config.toml` 可覆盖以下内容（参考 [.ai-review.example.toml](.ai-review.example.toml)）：

```toml
[model]
base_url = "https://api.deepseek.com"   # 换内网网关改这里
api_key_env = "DEEPSEEK_API_KEY"

[policy]
on_api_error = "block"                  # 模型故障时拦截而不是放行

[review]
max_diff_lines = 400                    # 超过后按 on_large_diff 处理
```

规范相关的默认值：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `conventions.sources` | 仓库内 `.ai-review/rules.md` | 额外的仓库级规则文件 |
| `conventions.max_tokens` | 4000 | 规范文本预算，超出部分不加载 |
| `conventions.on_unavailable` | warn | 显式配置的 sources 加载失败时的策略 |
| `review.include` | java/kt/py/ts/tsx/js/vue/go/xml/yml | 参与审查的文件类型 |
| `review.exclude` | target/build/dist/node_modules/generated 等 | 排除目录 |

退出码：`0` 通过 / `1` 有阻断或命中密钥 / `2` 配置或模型故障且策略为拦截。
