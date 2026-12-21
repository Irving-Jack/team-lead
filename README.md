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

默认最多同时运行 3 个子 Agent，每个任务最多返工 2 次。

## 定时推进

在支持本机定时任务的 Codex 应用中，对具体项目发送以下指令。首次开启时，主 Agent 会注册当前对话的唤醒计划，默认间隔为 30 分钟。

```text
$team-lead 为「数据核对」开启后台推进，每 30 分钟检查进度，继续审核和派单，直到终验通过。
$team-lead 把「数据核对」的检查间隔改为 60 分钟。
$team-lead 关闭「数据核对」的定时唤醒，保留进度。
```

每次唤醒先检查在途任务，避免重复派单。项目完成、用户暂停或只剩待用户决定的问题时，主管会停用对应计划。执行依赖本机调度服务和项目目录可用，设备关机期间无法运行。普通前台任务不会自动注册计划。

## 数据和测试

每个工作区在首次建档时创建 `.team-lead/state.sqlite3`，以本地明文保存目标、任务、决策和验收证据。不要记录密钥。迁移项目时，先停止写入，再将任务记录与产物一起迁移。

在此仓库根目录运行回归测试。

```powershell
python -X utf8 tests/test_workflow.py -v
```

详见[主控规则](SKILL.md)、[任务记录命令](references/commands.md)和[后台唤醒](references/heartbeat.md)。
