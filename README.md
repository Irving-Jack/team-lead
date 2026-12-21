# team-lead

一个用于 Codex 的多 Agent 项目统筹技能。主 Agent 负责拆解任务、协调子 Agent、独立审核结果，并根据证据安排返工或调整计划。项目进度保存在本地，可以跨会话继续。

## 安装

需要 Git、Python 3.9 或更高版本，以及支持子 Agent 的 Codex。本地记录工具仅使用 Python 标准库。

在新设备的 PowerShell 中执行以下命令。已有同名技能时，请先核对原目录。

```powershell
git clone https://github.com/Irving-Jack/team-lead.git "$HOME/.codex/skills/team-lead"
```

## 使用

在目标项目中调用技能，提供目标、约束和验收条件。

```text
$team-lead 新建项目「数据核对」。统计本地样本并逐项复核，保留原文件。
验收时提供各分类数量、总数和差异清单。审核失败时自动返工。
```

后续在同一个项目目录中按需使用以下指令。

```text
$team-lead 查看「数据核对」的进度和最近审核记录。
$team-lead 暂停「数据核对」并保存交接信息。
$team-lead 继续「数据核对」，直到完成验收或遇到需要我决定的问题。
```

默认最多同时运行 3 个子 Agent，每个任务最多返工 2 次。自动迭代在会话运行期间执行。需要后台唤醒时另行配置调度。

## 数据和测试

每个工作区在首次建档时创建 `.team-lead/state.sqlite3`，以本地明文保存目标、任务、决策和验收证据。不要记录密钥。迁移项目时，先停止写入，再将任务记录与产物一起迁移。

在此仓库根目录运行回归测试。

```powershell
python -X utf8 tests/test_workflow.py -v
```

详见[主控规则](SKILL.md)和[任务记录命令](references/commands.md)。
