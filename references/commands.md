# 本地项目记录

脚本只使用 Python 3.9+ 标准库。以本技能的 SKILL.md 所在目录定位 scripts/lead.py。下面是安装在 Windows 用户目录时的例子，示例的 `$root` 应为实际项目根目录。不要让用户手动运行这些命令。

```powershell
$lead = Join-Path $HOME '.codex/skills/team-lead/scripts/lead.py'
$root = (Get-Location).Path
python -X utf8 $lead --root $root list
python -X utf8 $lead --root $root --project demo init '整理样本' --accept '逐项可复查' --constraints '只使用本地数据'
python -X utf8 $lead --root $root --project demo --rev 1 add A '核对输入' --accept '总数和来源一致'
python -X utf8 $lead --root $root --project demo --rev 2 dispatch A
```

上例版本号仅为示例。使用独立的字符串实参，绝不把记录内容拼成 shell 命令。每个根目录的 `.team-lead/state.sqlite3` 同时保存当前状态和事件，首次建档时创建本地忽略规则。只存简短结论、必要标识、相对产物路径和复查方法。数据库是本地明文，不存凭据。不同工作副本独立，迁移项目时应在停止写入后连同本地记录及产物一起迁移。

## 调用规则

- 所有选项 `--root DIR --project KEY [--rev N] [--compact]` 放在子命令前。除 `list` 外要求项目标识。只读命令和 `init` 无需版本，其余每次写入都要使用该项目最近成功返回的 `rev`。一次命令一个事务。非零退出先检查原因。
- `list` 返回本根目录所有项目。无记录返回空列表。`status` 读取当前快照。`history --limit 12` 按时间正序给出最近事件，用 `--before N` 查看版本 N 之前的事件。包括失败过的产出和旧版要求。
- 大项目优先使用 `--compact status`，仅展开下一批、执行中、待审和部分阻塞任务，`counts` 统计全部。指定任务可用 `--focus A --focus B status`。查看所有依赖或终验前读取完整 `status`。
- `next.action` 依次考虑暂停或结束、待审、可派、在途、规划、总验收及阻塞。恢复时先核对在途项，防止重复派单。可先处理无关就绪项，再综合审查相互依赖的结果。

## 写入操作

| 子命令 | 作用 |
| --- | --- |
| `init "目标" --accept "终验依据" [--constraints "约束与偏好"] [--parallel 3] [--retries 2]` | 建立项目，阐明最终交付物。 |
| `add A "任务名" --accept "通过条件" [--after B C]` | 所有前置项必须先建好。新增任务指向明确、互不冲突的交付物。 |
| `dispatch [A B]` | 将任务标为 running，未指定时按依赖和空位选择。只给返回的 `event.ids` 启动工作，勿将 `next.dispatchable` 误作本批。 |
| `assign A "负责人及线程或作业标识"` | 记录实际执行者。启动失败时确认未执行后 recover，不能放任空占。 |
| `submit A "产物路径或实际产出和复查方法"` | running 转为 review，需独立核实。 |
| `pass A "证据"` 或 `fail A "问题和复测要求"` | 待审转为通过或待返工。默认第三次未通过时阻塞。 |
| `block A "原因和解除条件"` | 暂停单项。先协调在途执行者，不要让旧结果混入下一轮。 |
| `recover A "问题已解决或上次执行已停的证据"` | 仅将 blocked 或 running 重新排队。保留失败次数。 |
| `replan A "理由和新旧方案" [--title "新阶段目标"] [--accept "新标准"] [--after B C]` | 使本任务及下游重新待办，已阻塞的仍需 recover。省略 --after 保留依赖，空 --after 清空。包含在途任务时会拒绝写入。 |
| `amend "用户授权及前后差异" [--goal "目标"] [--constraints "完整约束"] [--accept "终验条件"]` | 更新项目目标版本并使旧结论重新待核，已阻塞项仍需处理。 |
| `limits "调整依据" [--parallel N] [--retries N]` | 根据用户指令或授权范围调整上限，达到返工上限后须有新授权才能提高。 |
| `note "阶段、决定、风险、下一步"` | 保存交接摘要。旧摘要在历史中保留。 |
| `pause "暂停原因和恢复条件"` 或 `resume` | 冻结记录或解冻，未完任务原样保留。命令本身不终止外部作业。 |
| `finish "最终成果与验证证据"` | 仅当全部通过且主对话验收完毕时封存。 |

遇到数据库错误，保留原文件并报告，不删除、清空或重建。对同一写入无法判断是否成功时，先查 `status` 和 `history`，确认是否已提交。
