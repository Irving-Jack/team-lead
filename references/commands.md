# 本地项目记录

脚本只使用 Python 3.9+ 标准库。以本技能的 SKILL.md 所在目录定位 scripts/lead.py。下面是安装在 Windows 用户目录时的例子，示例的 `$root` 应为实际项目根目录。不要让用户手动运行这些命令。

```powershell
$lead = Join-Path $HOME '.codex/skills/team-lead/scripts/lead.py'
$root = (Get-Location).Path
python -X utf8 $lead --root $root list
python -X utf8 $lead --root $root --project demo init '整理样本' --accept '逐项可复查' --constraints '只使用本地数据' --audience researcher --scenario '复查实验样本'
python -X utf8 $lead --root $root --project demo --rev 1 add A '核对输入' --accept '总数和来源一致' --review machine
python -X utf8 $lead --root $root --project demo --rev 2 dispatch A
```

上例版本号仅为示例。使用独立的字符串实参，绝不把记录内容拼成 shell 命令。每个根目录的 `.team-lead/state.sqlite3` 同时保存当前状态和事件，首次建档时创建本地忽略规则。只存简短结论、必要标识、相对产物路径和复查方法。数据库是本地明文，不存凭据。不同工作副本独立，迁移项目时应在停止写入后连同本地记录及产物一起迁移。

## 调用规则

- 所有选项 `--root DIR --project KEY [--rev N] [--compact]` 放在子命令前。除 `list` 外要求项目标识。只读命令和 `init` 无需版本，其余每次写入都要使用该项目最近成功返回的 `rev`。一次命令一个事务。非零退出先检查原因。
- `list` 返回本根目录所有项目。无记录返回空列表。`status` 读取当前快照。`history --limit 12` 按时间正序给出最近事件，用 `--before N` 查看版本 N 之前的事件。包括失败过的产出和旧版要求。
- 大项目优先使用 `--compact status`，仅展开下一批、执行中、待审和部分阻塞任务，`counts` 统计全部。指定任务可用 `--focus A --focus B status`。查看所有依赖或终验前读取完整 `status`。
- `next.action` 依次考虑暂停或结束、待审、可派、在途、规划、总验收及阻塞。恢复时先核对在途项，防止重复派单。读者占并行名额，检查 `readers` 和 `next.slots`。已在等待读者时优先收件，空位允许时继续无关任务。
- 旧项目在读取时补充默认视图，后续写入才持久化。旧任务默认 `light`，保留已有验收和失败次数，未结束项目均须按新版终验。旧项目已完成时不补造审核记录。升级后统一使用新版脚本操作同一份记录。

## 写入操作

| 子命令 | 作用 |
| --- | --- |
| `init "目标" --accept "终验依据" [--constraints "约束与偏好"] [--parallel 3] [--retries 2]` | 建立项目，可加下文受众参数。 |
| `audience "变更依据" 受众参数` | 更新指定字段，使面向人的已通过任务及其下游重新待办。先核实在途工作和读者，通知受影响的执行者。 |
| `add A "任务名" --accept "通过条件" [--after B C] [--review light]` | 前置项须已建。用 light、full、machine 指定深度。 |
| `dispatch [A B]` | 将任务标为 running，未指定时按依赖和空位选择。按 `event.ids` 启动，`briefs` 按任务提供审核深度、返工信息和适用的受众及经验。 |
| `assign A "线程或作业标识"` | 用真实标识单独登记执行者。启动失败时确认未执行后 recover。 |
| `submit A "产物路径或实际产出和复查方法"` | running 转为 review，需独立核实。 |
| `pass A "技术证据" 审核参数` 或 `fail A "问题和复测要求" [审核参数]` | 待审转为通过或待返工。默认第三次未通过时阻塞。 |
| `block A "原因和解除条件"` | 暂停单项。先协调在途执行者，不要让旧结果混入下一轮。 |
| `recover A "问题已解决或上次执行已停的证据"` | 仅将 blocked 或 running 重新排队。保留失败次数。 |
| `replan A "理由和新旧方案" [--title "新阶段目标"] [--accept "新标准"] [--after B C] [--review full]` | 使本任务及下游重新待办，已阻塞的仍需 recover。省略 --after 保留依赖，空 --after 清空。先处理受影响的在途任务和读者。 |
| `amend "用户授权及前后差异" [--goal "目标"] [--constraints "完整约束"] [--accept "终验条件"]` | 更新项目目标版本并使旧结论重新待核，已阻塞项仍需处理。 |
| `limits "调整依据" [--parallel N] [--retries N]` | 根据用户指令或授权范围调整上限，达到返工上限后须有新授权才能提高。 |
| `note "阶段、决定、风险、下一步"` | 保存交接摘要。旧摘要在历史中保留。 |
| `pause "暂停原因和恢复条件"` 或 `resume` | 冻结记录或解冻，未完任务原样保留。命令本身不终止外部作业。 |
| `reject-final A "问题和复测要求" [审核参数]` | 终验失败，退回责任任务 A 并使其下游重新待办。只对 A 计一次失败，与 fail 共用预算。 |
| `finish "最终成果与验证证据" 完整审核参数` | 仅当全部任务通过且整合交付物完成独立审核时封存。 |

## 读者与审核参数

建档和 `audience` 可带 `--audience`（默认 auto，也可选 general、beginner、engineer、researcher、decision-maker）、`--background "已有知识"`、`--scenario "使用情境"` 和 `--preferences "表达偏好"`。背景和场景只写可共享的中性描述。判据和复述步骤见[人类视角审核](human-review.md)。

- `machine` 通过时只填技术证据。普通 `light` 必填 `--human "读者如何找到结论或完成操作"`。
- `full` 和终验先确认技术证据。只读 `reader-brief --task A` 返回可检查的 prompt。附用户可见材料另开独立线程，立即写 `reader-start THREAD --task A`。终验两条命令均省略 `--task A`。登记失败时核对并关闭多余线程。登记不会启动 Agent。
- 在 `readers` 中按真实线程标识接续，`task` 为空表示终验。异常中止或材料变更时核实并结束旧线程，写 `reader-stop THREAD "原因"`，再换新读者。当前读者随通过或退回原子结算，不能复用。命令只检查记录和证据结构，结论是否可信、读者是否真正独立由主对话核实。
- 完整审核同时传 `--reader THREAD`、`--checks` 后七个独立字符串、`--retell` 后六个独立字符串。顺序见下例，勿传 `--human`。技术不通过可直接退回，盲读前发现理解障碍可带 `--human "问题"` 退回。已有在途读者应收齐复述并附完整证据，异常中止时走 reader-stop。
- 人类视角审核通过或退回时可加 `--lesson "适用范围、问题和改法"`。项目内去重保存在 `lessons`。先筛选与当前场景和最新偏好一致的经验，再传给执行者。待验证的改法要注明。历史含各轮检查和复述，任务的 `review_feedback` 保留返工依据，`human_review` 保存通过记录，`final_review` 保存终验记录。

以下示意用 PowerShell 数组传入整套独立读者证据。用真实返回的线程标识、最新版本、实测结果和读者原意替换示例。执行定时回调时还需在子命令前传本轮执行权。

```powershell
$checks = @('读者说对差异数','能追溯到原表','无重复说明','首屏标差异','表头含单位','能按编号查证','无需跨表心算')
$retell = @('核对样本','两项有差异','清单列出原值和现值','只含本批','按编号复查','无明显困惑')
python -X utf8 $lead --root $root --project demo --rev $rev finish '已对照原始样本逐行复核' --reader $thread --checks @checks --retell @retell
```

遇到数据库错误，保留原文件并报告，不删除、清空或重建。对同一写入无法判断是否成功时，先查 `status` 和 `history`，确认是否已提交。
