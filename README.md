# Cronus Agent · 面向 openEuler 的自适应资源管控 · Proj2

这是一个可以在线或离线决策的用户态 Agent：读取负载指标，选择默认、偏吞吐或偏延迟的策略。Python 仅使用标准库。真实调度通过已有的 scx 前台程序执行，不在模型端执行命令。

## 调度看板

部署 Cronus Agent 后，可在同一台 Linux 服务器上启动看板，通过 SSH 转发从自己的电脑查看该服务器的实时数据。详见[部署者访问步骤](web/README.md#部署者从自己的电脑查看)。在本机运行 `python -X utf8 -B web/serve.py`，打开 <http://127.0.0.1:8765/>，也可以查看包内历史回放。

## 按目标诊断和执行

`goal` 接受已运行的非空 cgroup v2 叶工作组、应用 P99 上限和每秒进度下限。全程使用本地规则。想先跑一次完整示例，可直接按[队友验收指南](队友验收指南.md#目标任务验收)启动自带的临时工作组。已有应用时，在 Linux 的 `os/` 下执行以下命令，把工作组和报告路径换成实际值。

```bash
# 默认只读。没有应用报告也能查看工作组诊断，应用目标结果为 unknown。
python3 -B -m oeagent goal --offline --cgroup /sys/fs/cgroup/oeagent-job \
  --target-ms 2.5 --min-progress 10500 --samples 30

# 先确认专用实验机上的工作线程均已主动选择 SCHED_EXT，且调度器空闲。
sudo python3 -B -m oeagent goal --offline --apply --cgroup /sys/fs/cgroup/oeagent-job \
  --target-ms 2.5 --min-progress 10500 --feedback /run/oeagent/application.json \
  --interval .1 --samples 60
```

第二条去掉 `--apply` 可先只读检查应用报告。`--cpus` 默认由目标线程的 CPU 亲和性并集推导，手动指定时需一致。应用决定进度单位，见[报告字段和原子发布要求](#用应用反馈判断一次切换是否值得保留)。可加 `--experience` 检索同环境基准经验。给定 `--feedback` 后可再加 `--feedback-memory`、`--transfer`、`--backlog`，分别复用本应用失败记录、[跨应用风险](#跨应用复用吞吐试探的延迟风险)和[短窗保护](#http-请求积压保护)。使用不同文件，经验匹配需要本机对应的局部调度器构建产物。只读模式不会写经验。

| JSON 行 | 看什么 |
|---|---|
| `plan` | `selected` 解释工具和规则的用途，`evidence` 给出匹配范围内的可用经验，`capabilities.blockers` 列出已发现的执行障碍。`metrics` 表示配置的来源，实际可用性看采样。 |
| `sample` | `decision_source`、`reason`、`action` 说明本次选择。执行时核对 `kernel_ops`、`enable_seq` 和 `enabled` 线程数。`measured` 属于动作前的完整观测窗。只读时 `desired` 是建议，`active=observed`，不会模拟切换。 |
| `result` | `outcome.status` 是退出清理前最近可判定的状态，`met` 表示同一窗两项目标均达成，`missed` 查看 `latency_ok` 和 `progress_ok`，`unknown` 查看 `reason`。`windows` 汇总全程完整窗，`rollbacks` 记录试探回退原因。`restored=true` 表示执行结束已核对默认状态，只读时为 `null`。 |

`outcome` 保留最近单窗结论。判断稳定性请查看 `assessment`。默认用同一策略下最近 3 个实际读到的有效窗，可用 `--window-count N` 指定 1–1000。每窗均满足延迟与进度才算 `met`，收齐后任一窗失败为 `missed`，不足时为 `unknown`。`max_window_p99_ms` 是这些窗口中最高的 P99。`by_policy` 汇总各策略全程达标数和未达标数。`misses` 分别统计延迟与进度，单窗可能两项都失败。

- 选择 `--reports-dir /run/oeagent` 时，Agent 在启动任务时选用该目录的 `application.json`，如有 `backlog.json` 也会启用积压保护。该参数与显式指定 `--feedback`、`--backlog` 互斥。未配置任何应用报告时，Agent 使用系统负载与可用经验选策略，应用目标为 `unknown`。
- 有报告源时，重复窗只等待。报告异常会清除近期窗口，保留独立的 `system_diagnosis`。中断时若有待验证的试探，投票回到试探前策略，否则投票回到默认。中断期间暂停新试探，重新收到 N 个有效窗后恢复决策。跨启动、切换或断报边界的报告不参加判定。只取每次采样时的最新报告，发布端覆盖的中间窗不参与统计。
- `transitions` 记录阶段变化，`interruptions` 和 `recoveries` 统计中断与恢复次数。`last_decision` 提供末次决策。退出码 0 表示运行完成。异常退出缺少 `result` 时检查标准错误与内核状态。

### 按近期试探结果持续学习

`goal`、绑定工作组的 `chat` 和局部 `run` 可选 `--learning`。每个应用单独使用一个持久 JSON 文件，准备好父目录即可。每次运行复用同一路径，应用的进度单位应保持一致。与 `--feedback-memory` 二选一。可同时使用 `--transfer` 及 `--backlog`，先检查延迟和积压风险，再决定是否试探吞吐策略。

```bash
sudo mkdir -p /var/lib/oeagent
sudo python3 -B -m oeagent goal --offline --cgroup /sys/fs/cgroup/oeagent-job \
  --target-ms 2.5 --min-progress 10500 --feedback /run/oeagent/application.json \
  --learning /var/lib/oeagent/job-history.json --sampling adaptive --samples 30
```

以上是只读诊断。确认 `plan.capabilities.blockers` 为空后，追加 `--apply` 执行。`chat` 用相同的工作组、报告和学习文件，输入 `/goal 2.5 10500`，诊断完成后输入 `/apply`。`run` 使用局部 `scx`、`configs/partial.json`，需显式指定与目标线程亲和性并集一致的 `--cpus`，所有线程须主动加入 SCHED_EXT。开启学习时，`run` 遇到断报会回退，收齐 3 个有效窗后恢复判断。

`sample.learning` 在有学习决策或结果时出现。`matches` 为近期相似试探数，`gains` 为其中有改善的次数，`confidence` 是按时间加权的证据强度。`context` 包含原策略、进度、等待比例、CPU 忙碌比例和 P99 占目标的比例。`remaining` 是可用探索次数，初始 2 次，消耗后每分钟恢复 1 次，最多 2 次。

| `mode` | 如何读日志 |
|---|---|
| `explore`、`reuse` | 证据不足时尝试，或对历史改善进行复验。`started=true` 表示已切换并核对线程。只有实际开始的探索消耗额度。 |
| `skip`、`local_skip`、`budget` | 分别表示近期负面证据充分、本次运行遇到相似失败、探索额度已用完。延迟保护仍可触发。 |
| `record`、`discard` | `gain=true` 表示连续两窗延迟合格，且进度达标或较基线改善至少 3%。`gain=false` 表示连续失败并完成回滚。断报中止时丢弃本次试探。目标达标情况另查 `assessment`。 |

复现实验和适用范围见[持续学习实测](Redis调度实验.md#第三阶段-a-持续学习与负载回归)。

[HTTP 复用实验](Redis调度实验.md#第三阶段-b-http-成功复用与跳过代价)在相同干扰种子下比较原生调度、无记忆、单条失败记忆和持续学习。可在 `os/` 下运行 `python3 -B evidence/ubuntu-7.0-stage3b/verify.py` 离线核对请求和历史决策。`reuse` 表示历史成功触发复验，只有后续 `record` 中的 `gain=true` 才表示这一次也获得了窗口改善。

### 工作组采样与低频唤醒识别

`run` 的内置自动策略、`goal` 和绑定工作组的 `chat` 都可加 `--sampling adaptive`。默认 `standard` 使用原采样方式。`lean` 复用上一窗的结束快照，间隔超过采样周期的四分之一时重新取起点。`adaptive` 在此基础上逐线程检查主动切换和 CPU 时间。它适合计算任务中夹有低占用、反复休眠线程的工作组。下例在已有叶工作组中先做只读诊断。

```bash
python3 -B -m oeagent goal --offline --cgroup /sys/fs/cgroup/oeagent-job \
  --target-ms 2.5 --min-progress 100 --interval .1 --sampling adaptive
```

查看 `sample.extras.light_wakers` 和 `decision_source=thread_wake`。新规则进入原有连续投票和冷却流程。配置应用反馈后，目标判定、断报处理与回滚仍由反馈策略负责。纯计算跳过试探依赖同环境 `--experience`，此参数单独提供。其他机器需先按[经验标定说明](#从实测结果学习调度策略)生成本机记录。

在有局部调度权限的空闲专用机上，从 `os/` 运行。`--case` 四项依次是计算进程数、总秒数、定时周期毫秒、开始定时前的延迟毫秒。实测要求 CPU 0、1 可用、配套二进制已构建、`sched_ext` 空闲、输出目录尚未创建。`--prior` 替换为本机冻结的经验路径。

```bash
sudo python3 -B experiments/paired.py --out /tmp/proj2-paired --prior /path/to/experience.json \
  --seed 22441 --repeat 3 --arms native throughput latency rules memory lean adaptive \
  --case 4 4 0 0 --case 4 4 5 0 --case 4 4 25 0
sudo python3 -B experiments/goal_trial.py --sampling adaptive --out /tmp/proj2-goal-adaptive
```

`native` 直接用 Linux SCHED_OTHER。两组固定策略、原规则和其余自动组均通过真实局部调度入口。`memory`、`lean`、`adaptive` 共用冻结经验。原始工作量、每次唤醒、线程接管回读和 Agent 进程资源计数在输出目录。查看[实测与限制](Redis调度实验.md#第二阶段配对性能与消融)及[归档复核](evidence/ubuntu-7.0-stage2/verify.py)。

### 从对话执行目标任务

在专用 Linux 服务器的 `os/` 目录启动，工作组和报告目录由用户指定。按实际应用替换示例路径。应用须持续发布指标，工作线程须已主动选择 `SCHED_EXT` 才能执行真实调度。

```bash
sudo python3 -B -m oeagent chat --offline --cgroup /sys/fs/cgroup/oeagent-job \
  --reports-dir /run/oeagent --samples 30 --window-count 3
```

1. 输入 `/goal 2.5 10500` 或“帮我把 P99 控制在 2.5 毫秒以内，进度至少 10500”。等待只读诊断结束，查看工作组、目标和工具选择。`/result` 查看进度或最新结论。
2. 确认目标与执行条件后输入 `/apply`。它消费最近一次成功诊断产生的计划，重新核对工作组 inode、线程和调度器状态。`/stop` 提前结束，`/why`、`/history` 查看依据。退出或停止时等待子进程完成恢复。`/policy` 的手动偏好只作用于原有终端功能。
3. 如需在线解析，在运行对话的主机配置 DeepSeek 后去掉 `--offline`。可先用 `python3 -B -m oeagent api-check --goal` 发一次合成目标。模型可提取两个目标数值、解释会话摘要，返回的目标须来自当次提问。只有本地 `/apply` 可以执行已诊断的目标。网络失败时支持上面的固定中文句式和 `/goal`。在线提问会附最近会话与汇总指标，工作组路径和原始报告留在本地。

[六组验收与对话记录](Redis调度实验.md#目标恢复和对话执行验收) · [离线复核](evidence/ubuntu-7.0-goal-v2/verify.py)

`--apply` 固定使用 `configs/partial.json`，要求有加载权限和编译好的局部调度器。Agent 不替应用设置调度类。局部调度对本机其他已选择 `SCHED_EXT` 的线程也可能生效，工作组只限定观测和核对范围。仅在专用实验机使用。线程退出、工作组替换或亲和性变化可能中止执行。[实测记录](Redis调度实验.md#目标任务的五组实机验收)

## 离线使用与可选的 DeepSeek 配置

先用 `python3 -m oeagent chat --offline` 体验本地中文指令。真实调度见下文的局部调度和 Redis 实验，均可离线运行。需要在线问答或模型建议时，按以下步骤配置 DeepSeek。

1. 在 Linux 服务器项目目录执行 `python3 -m oeagent chat`。尚未配置时，启动提示会引导你用 `/status` 查看系统状态、用 `/apikey` 配置 DeepSeek、用 `/` 查看命令。可以直接使用本地功能。`python3 -m oeagent chat --offline` 可完全离线运行。JSON 流入口为 `python3 -m oeagent run`。
2. 输入 `/apikey`，在隐藏输入提示中粘贴 **DeepSeek 官方 API Key**，按回车保存并立即生效。留空或按 Ctrl+C 取消。下次启动会自动读取当前安装目录的 `configs/api-key.txt`。再输入 `/apikey` 可以更换，新服务器或新安装目录需单独配置。已手动配置的文件仍可读取。命令在 Linux 上以仅文件所有者可读写的权限保存密钥。分发项目时排除该文件。
3. 看到 `decision_source=model` 表示收到并采用了有效回复；`model_cache` 表示同类负载复用了近期回复；`rules_fallback` 表示回退，`reason` 中可看到负载改变、网络错误或 HTTP 状态。空 Key 时显示 `rules`。另可用 `python3 -m oeagent api-check` 发一条合成样本独立检查连通性和模型权限，失败返回非零；该命令不采集本机负载、不启动调度器。

## 终端对话：一分钟试一遍

依次输入 `/workloads`、`/run mixed`，等待约 7 秒，再输入 `/why`、`/history`。任务会在独立 cgroup 中真正执行哈希计算、周期性短计算和空闲三个阶段。控制器不知道阶段时间表，只读 Linux 计数器推断类别。界面给出每次权重的原值、目标和内核回读；不会自动调整扫描到的其他进程。`/manage oeagent-名称 10` 还能接管已有的、明确指定的根下直属专用叶工作组 10 秒；前提是 cgroup v2 的 CPU 控制器已委派且可写。`/stop` 或正常退出会恢复原有权重；遭到 SIGKILL 或断电不能保证恢复，外部修改则拒绝覆盖。

识别依据：组的 `cpu.stat` 用量增量（以核为单位）、存活线程主动上下文切换速率、CPU 和 I/O 的 PSI 增量；进程列表按 PID 与启动时间配对，防止把重用 PID 的两个进程合并。进程列表仅做短窗粗分类，不宣称从进程名知道业务用途。管控时连续两窗同类才按强度生成权重，并用冷却和最小变化量抑制抖动。周期唤醒是行为特征，不是业务延迟 SLA。`cpu.weight` 是同级组争用时的相对份额，**不是核数、百分比或性能提升证据**。SP3 的 scx 入口也能使用同一分类器：指定 `--backend scx --cgroup /sys/fs/cgroup/oeagent-job` 后会按目标组而非全机忙碌率选调度器；scx 接管本身仍是系统级操作，只应在专用实验机执行。记录见 `evidence/workload-control.json`。

在支持 GNU readline 的交互终端中，后台通知会保留尚未提交的文字和光标；管道或不支持的终端在下一次输入边界显示消息。输入 `/` 列出命令，`/exit` 或 Ctrl+D 退出并清理观察任务。

| 输入 | 行为 |
|---|---|
| `/models` | 查看当前模型及切换命令。`/models pro` 选择 `deepseek-v4-pro`，`/models flash` 切回 `deepseek-flash`。每次启动默认 Flash。选择仅对当前会话后续的在线问答、目标解析和 `/advise` 生效。离线会话仍使用本地指令。 |
| “CPU 压力和 CPU 利用率有什么区别？” | 本地解释两项指标，追问“什么意思？”可查看单核排队示例。 |
| `/status`、`现在机器忙吗？` | 读取当前 CPU 忙碌率、等待压力、唤醒迟到量；不请求 API。 |
| `/watch 10`、`帮我盯十秒`、`/stop` | 1–300 秒系统观测；仅在建议发生变化时提醒。与下面的工作组写入分开。 |
| `/workloads`、`/run mixed` | 前者只看进程，后者在新建组里运行真实负载，动态生成、写入并回读 CPU 权重；结束后释放。 |
| `/manage oeagent-example 10` | 对指定已有叶工作组持续观察、写入、复查、恢复，不移动其中的进程。 |
| `/policy auto`、`/policy throughput` | 选择自动模式或指定偏好；对工作组的实际写入以回读记录为准。 |
| `/advise`、`让模型判断一下` | 把当前的三个汇总指标发给模型，取回一次真实建议；不执行。无 Key 或网络故障时注明原因并按本地规则回答。 |
| `/why`、`为什么没切？`、`/history` | 基于本次会话记录回答；明确区分真实采样、场景回放、手动设置和模型建议。 |

普通中文先尝试本地理解；无法识别的开放式提问才发送至 DeepSeek，附最近会话摘要及少量近期对话，可能按账号计费。**不要在提问中粘贴私密信息**；不会自动读取或上传其他文件。模型只能返回白名单动作或一段回答；命令行不是系统 Shell。对话的历史仅在内存中，退出不保留；`--offline` 完全不读 Key、不联网。绑定目标工作组的会话可用本地 `/apply` 执行局部调度。

以下是原有 **JSON 批处理 run 模式**的规则：默认请求 DeepSeek 官方对话服务，只发送 CPU 利用率、CPU 压力、定时唤醒迟到量三个数字。**不发送**进程名、主机名、路径、日志或任意插件输出。模型仅能返回三个已配置的策略名，不能返回可执行命令；所有切换仍通过本地防抖和冷却。单进程正常运行至多每 30 秒请求一次，换了负载类型时不沿用旧建议；失败后按类型退避 60 或 300 秒。网络请求是同步的，可能延长两次采样间隔；不是硬实时控制。真实请求可能按账户计费，`--offline`、`demo`、回放、固定策略与内置基准均不使用 Key 或发起请求。

接口依据：https://api-docs.deepseek.com/zh-cn/ 与 https://api-docs.deepseek.com/zh-cn/guides/json_mode 。


**验证环境**  原有 `evidence/wsl-smoke` 记录流程验证。`configs/partial.json` 用于支持 sched_ext 的内核，局部调度实验读取工作进程的实际调度状态。openEuler 容器共享宿主内核，完整 SP3 验收需在独立系统中执行。

## 1. 在你现有的环境上运行（约 10 秒）

在工程目录打开 PowerShell，输入 `wsl -d openEuler`；如果终端没有自动进入工程目录，请进入解压后的 `oe-resource-agent`。下列命令在 Linux 中执行，无需安装 Python 依赖：

```sh
python3 -m oeagent doctor                       # 认清当前 OS / 内核 / BTF / sched_ext
python3 -m oeagent demo                         # 合成样本：默认→吞吐→延迟→默认
python3 -m oeagent run --interval 0.25 --samples 8   # 实采，本命令不切换内核调度器
python3 -m unittest discover -s tests -v
```

`source=live` 表示指标来自内核；`backend=dry-run` 表示策略只执行在内存状态机。二者可以同时成立。`demo` 是确定性合成输入；`run --replay evidence/demo.jsonl --interval 1` 使用虚拟时间重放（原始 t 不参与计时）。没有 `--backend scx` 不会启动调度器。

## 2. 系统如何工作

```text
/proc/stat + CPU PSI + 唤醒迟到量       可选：指定 cgroup 的 eBPF 出站字节
                  └──────────────┬─────────────┘
                              Sample
                                ↓
              Skill.decide → 候选策略 + 判断原因
                                ↓
           连续样本门槛 → 切换冷却 → Actuator.apply
                                ↓
     dry-run：内存记录          scx：启动前台进程并检查内核 state / ops
                                ↓
      JSONL 记录输入、前后策略、原因；下轮重采；结束时释放自有资源
```

| 规则（按优先级） | 默认动作 |
|---|---|
| CPU 压力 ≥ 12%，且唤醒迟到 ≥ 2 ms，或在同样 CPU 压力下指定组的出站速率 ≥ 128 KiB/s | 延迟策略 `latency` |
| CPU 忙碌率 ≥ 70% | 吞吐策略 `throughput` |
| 都不满足 | 回到系统默认调度 |

默认需连续 3 个样本，距上次切换至少 5 秒；阈值在 `configs/agent.json`。这是一组可调的起点，不是经 SP3 标定的最优参数。`wake_ms` 是 Agent 自己的定时唤醒迟到量，不是应用延迟。全机模式的 PSI 是全系统数据，`--cpus` 只缩小忙碌率统计口径；隔离实验可用 `--cgroup` 读取该组 `cpu.stat` 和 `cpu.pressure`，并以 `--cpus` 指定负载可用 CPU 数。当前不会自动推导层级 quota。关注单个服务时不要拿全系统 PSI 代替该服务指标。

### 局部调度与真实负载演示

在 `os` 目录执行。构建依赖 Make、C 编译器、带 BPF 后端的 Clang、libbpf 开发头文件和动态库。内核需要 `CONFIG_SCHED_CLASS_EXT=y`、BTF、`scx_bpf_dsq_insert`、可写的 cgroup v2 和 CPU 控制器。测试前确认 `/sys/kernel/sched_ext/state` 为 `disabled`。局部模式只调度主动使用 `SCHED_EXT` 的线程，同机已选择该调度类的其他线程也可能加入。

```sh
make -C extensions
sudo python3 -m oeagent live-trial
sudo python3 experiments/benchmark.py --backend scx --config configs/partial.json \
  --cpus 0,1 --workers 4 --seconds 6 --repeat 5 --out results-partial
```

`live-trial` 离线运行约 7 秒。子进程在专用工作组依次执行持续计算、周期唤醒和空闲。Agent 读取工作组 CPU 用量、压力和主动上下文切换次数，连续两次判断一致且距上次切换至少一秒后执行切换。观察 `kernel_ops`、`worker_enabled` 和 `enable_seq`。成功时最后一行包含 `passed=true` 和 `restored=true`。中断时释放调度器和临时工作组。

`oe_throughput` 使用 6 ms 时间片，将唤醒任务放到本地队列前端。`oe_latency` 使用 1 ms 时间片并让唤醒任务抢占。两者都使用 `SCX_OPS_SWITCH_PARTIAL`。`--cgroup` 指定观测范围，工作进程需自行加入 `SCHED_EXT`。四组实验自动完成分组和加入，默认组保留普通调度类。`worker_ops` 记录所有工作进程同时启用扩展调度时回读到的策略名。`configs/agent.json` 仍供外部调度器使用。

#### Ubuntu 24.04 实测

`evidence/ubuntu-7.0-partial-5x6/` 保存 40 组实验、一次连续切换演示和构建信息。服务器为火山引擎 KVM，4 vCPU，Linux 7.0.0-44-generic，3 个业务容器暂停。实验绑定 CPU 0 和 1，使用 4 个计算进程，混合场景另加 5 ms 周期的定时进程。每组 6 秒，重复 5 轮，表中各项取中位数。

| 模式 | 纯计算吞吐（块/秒） | 混合吞吐（块/秒） | 混合唤醒延迟 P99（ms） |
|---|---:|---:|---:|
| 系统默认 | 32,731 | 32,785 | 1.508 |
| 固定吞吐 | 32,853 | 32,661 | 6.913 |
| 固定延迟 | 32,752 | 32,623 | 0.491 |
| 自适应 | 32,824 | 32,405 | 0.828 |

自适应在 5 轮混合实验中的 P99 都低于同轮默认组，中位数降低 45.05%，代价是混合吞吐下降 1.16%。固定延迟策略在该场景下的中位数更低。纯计算吞吐增幅 0.28%，落在轮间波动范围内。结果适用于本机和上述负载，SP3 原生系统需单独复测。

### 从实测结果学习调度策略

`run --experience` 通过当前工作组的 CPU 用量、压力、主动切换速率和 I/O 等待识别相似负载。Agent 只读取传入的经验文件。经验由配对实验生成，跨进程、跨会话可用。每次验证都把输入冻结到 `input.json`，全部测量完成后再把最近九轮有效配对写入新目录的 `experience.json`。用户可以保留任意一版作为下一次输入。

在专用 Linux 开发机上构建局部调度器后运行。第一条命令测量 Linux 默认、固定吞吐、固定延迟与原有规则。第二条命令增加使用上一批经验的 `learned` 组。每次指定新的输出目录。

```bash
sudo python3 experiments/benchmark.py --backend scx --config configs/partial.json \
  --cpus 0,1 --workers 4 --seconds 3 --repeat 4 --seed 19001 --learn --out train
sudo python3 experiments/benchmark.py --backend scx --config configs/partial.json \
  --cpus 0,1 --workers 3 --seconds 3 --repeat 3 --seed 19002 \
  --experience train/experience.json --out check
```

若已有专用工作组、线程已自行选择 `SCHED_EXT`，可直接在 Agent 运行入口使用经验。指定工作组应与 `--cpus` 的观测范围一致。工作负载在命令启动前就应处于运行状态。

```bash
sudo python3 -m oeagent run --offline --backend scx --config configs/partial.json \
  --cgroup /sys/fs/cgroup/oeagent-job --cpus 0,1 --interval .1 --samples 60 \
  --experience check/experience.json
```

- `decision_source=experience` 表示命中同一主机名、内核、CPU 编号、配置与调度器二进制下的历史。原有连续投票、冷却和内核回读仍生效。`rules` 表示没有匹配的经验或不足三轮，`rules_uncertain` 表示混合负载结果相互矛盾，暂时按实时规则判断。`summary.json` 中 `next_choices` 的 `null` 表示交给规则决定。
- 当前只覆盖持续占满指定 CPU 且存在明显等待的纯计算和周期唤醒混合负载。每个固定组至少需要十个采样窗，其中至少 70% 属于同一类别，三组识别结果还要一致。决策输入不含测试场景名。机器与负载相似只表明可能复用，业务端目标仍需专门测量。
- 每种策略至少在三分之二的配对轮次达标才优先采用。纯计算要求吞吐比默认提高至少 3%，缺少稳定收益时保留默认。混合负载要求定时唤醒 P99 至少降低 10%，且吞吐至少保留 97%。若无策略达标，只有延迟策略在至少三分之二轮次出现吞吐损失超过 3% 或 P99 恶化至少 10% 才明确选默认，其他情况沿用实时规则。以上是当前实验门槛。

[决策代码](oeagent/experience.py) · [离线复核脚本](evidence/ubuntu-7.0-experience-v1/verify.py) · [阶段结果和局限](开发交接.md#跨运行的调度经验复用)

### 用应用反馈判断一次切换是否值得保留

已有应用可以通过本地 JSON 向 `oeagent run` 报告响应延迟、工作进度和 CPU 排队情况。应用负责写报告，Agent 负责读报告、选择策略、核对内核状态并决定是否回滚。示例使用支持 `sched_ext` 的专用 Linux 主机、已构建的局部调度器和已选择 `SCHED_EXT` 的工作线程。工作组与 CPU 范围应和应用实际使用的一致。

```bash
sudo python3 -m oeagent run --offline --backend scx --config configs/partial.json \
  --cgroup /sys/fs/cgroup/oeagent-job --cpus 0 --interval .1 --samples 120 \
  --feedback /run/oeagent/job.json --target-ms 2.5 --min-progress 13500 \
  --feedback-memory /var/lib/oeagent/job-failure.json
```

先创建可用的父目录。发布端每 200 ms 把一份至多 4096 字节的 JSON 写入同目录临时文件，再用 `os.replace` 原子替换报告。下面仅示意格式，运行时需填入实际 inode、时间和指标。[Redis 发布端示例](experiments/application_feedback.py)

```json
{
  "cgroup_inode": 104285,
  "start_ns": 25765636475922,
  "end_ns": 25765836501195,
  "requests": 700,
  "p99_ms": 5.949287,
  "progress_per_s": 15428.05,
  "wait_fraction": 0.067
}
```

- `cgroup_inode` 取自 `os.stat(工作组路径).st_ino`。`start_ns` 和 `end_ns` 使用同机 `time.monotonic_ns()`，窗口按时间递增且互不重叠。报告有效期为 1 秒与三个采样间隔中的较大者。
- `requests` 是本窗请求数，`p99_ms` 是业务响应延迟的第 99 百分位，两者均须为正。`progress_per_s` 是非负的每秒进度，单位与 `--min-progress` 一致。示例用后台计算块数。`wait_fraction` 是目标线程排队时间占本窗时长的比例，范围为 0 到 1。
- P99 超标且排队占比至少 1% 时提议延迟策略。P99 低于目标的 80% 且进度不足时，允许试探吞吐策略。连续两票才切换，常规冷却 1 秒。重复报告不计票，跨切换的窗口跳过。试探期间，每窗须同时满足延迟目标和进度要求，进度达到下限或较试探前提高至少 3% 即可。连续两窗通过则保留策略，连续两票要求回滚则提前恢复。报告中断也可触发回滚。正常运行中缺少有效报告时，由原规则或 `--experience` 接手。
- `--feedback-memory` 可选。每个应用使用独立的持久文件，与报告、基准经验文件分开。两次有效观测确认失败并完成回滚后，Agent 原子写入最近一条失败经验。仅由报告中断导致的回滚不写入。主机名、内核、CPU、配置、调度器哈希、目标和原策略一致，且进度与记录值相差不超过 15% 时，一小时内跳过同类试探。日志中的 `decision_source=application_memory` 标记命中窗口。当前只保存一次失败，首次试探仍可能导致请求延迟超标。

在 `os/` 目录运行 `python3 -B evidence/ubuntu-7.0-application-v1/verify.py`，即可用归档数据复核 21 组实验。[反馈决策代码](oeagent/feedback.py) · [测试](tests/test_feedback.py) · [实测对照与局限](Redis调度实验.md#应用反馈与跨运行失败记忆)

### 跨应用复用吞吐试探的延迟风险

`--transfer` 在应用反馈准备从 `latency` 切到 `throughput` 时，查询其他负载留下的实测结果。它只决定是否跳过这次试探。首次运行目标应用时也能使用，前提是存在同机、同内核、同 CPU 和调度器版本的测量记录。启用该功能仍需 `--feedback`、延迟目标和进度下限。原有 `--feedback-memory` 保存本应用的近期失败，优先级更高。

在 `os/` 目录可从归档的 Redis 实验生成一份只读输入，再运行 HTTP 服务对照。生成器接受 `ubuntu-7.0-application-v1` 的目录结构，输出路径和每个实验目录都需新建。第一条命令可离线执行，后续实验要求支持 `sched_ext` 的专用 Linux 开发机、局部调度器构建产物、CPU 0 和 2 以及相应权限。

```bash
python3 -B experiments/freeze_trials.py evidence/ubuntu-7.0-application-v1 redis-risk.json
sudo python3 -B experiments/application_feedback.py --service http --arm feedback \
  --seed 20201 --target-ms 2.5 --min-progress 13500 --transfer redis-risk.json --out http-transfer
sudo python3 -B experiments/application_feedback.py --service http --arm feedback \
  --seed 20201 --target-ms 2.5 --min-progress 13500 --out http-feedback
```

实际应用在上节的 `oeagent run` 命令中追加 `--transfer redis-risk.json` 即可。文件由使用者选择和更新，当前版本没有自动过期或在线追加。其他机器可以复核归档，直接用这份输入运行时，环境不匹配会返回空候选集。迁移实验的工作组、程序名、测试种子均不参与相似度计算。

- 每次试探只取切换前的负载特征，以及内核确认切换后两个完整、连续窗口的 P99。切换跨窗、观测中断和不完整样本不能作为两窗证据。
- 匹配特征包括 CPU 用量、CPU 和 I/O 压力、请求速率、每请求主动切换强度、服务排队比例、进度与目标的比值以及当前 P99。各特征均须在允许范围内，再按归一化距离选择最多五个最近的独立种子。每个种子最多一票。
- 如果至少三个种子可比，且其中至少 80% 在试探后两窗都超过**本次**延迟目标，则跳过这次试探。`decision_source=transfer` 表示命中，日志的 `transfer.sources`、`late` 和 `veto` 分别记录来源、风险票数和决定。候选不足时沿用应用反馈原有的投票流程。

本地复核使用 `python3 -B evidence/ubuntu-7.0-cross-app-v1/verify.py`。它会从 Redis 记录重建输入，检查 HTTP 和 Redis 请求时序、策略日志及内核回读。[风险判断](oeagent/transfer.py) · [生成器](experiments/freeze_trials.py) · [HTTP 服务](experiments/http_service.py) · [开发记录](开发交接.md#从-redis-迁移到-http-的试探风险判断)

### HTTP 请求积压保护

在已有的 `oeagent run --feedback` 命令后追加 `--backlog /run/oeagent/job-backlog.json` 可启用保护。应用另用一个文件原子发布短窗数据，路径与完整应用报告、经验及记忆文件分开。示例发布端约每 20 ms 更新一次，Agent 每 100 ms 读取最新一份。以下数值仅示意格式。

```json
{
  "cgroup_inode": 104285,
  "start_ns": 12000000000,
  "end_ns": 12020000000,
  "pending": 12,
  "oldest_ns": 13500000,
  "wait_fraction": 0.65
}
```

- 使用当前工作组 inode 与本机 `time.monotonic_ns()` 时间。`pending` 为已发未回请求数，`oldest_ns` 为其中最早一次实际发送到窗口结束的纳秒数，空队列填 0。`wait_fraction` 为服务线程在该窗的 CPU 排队时间增量除以窗长，最高取 1。内核可能在当前窗口记入前窗开始的等待。
- 每份 JSON 至多 4096 字节。超过 150 ms、工作组不符、重复或重叠的观测不能投票。使用 `partial.json` 时，若当前策略为 `latency`，连续两次采样都发现至少两个请求未返回、最老请求已等候至少 `max(10 ms, 4 × 延迟目标)` 且排队比例至少 25%，Agent 立即切回 `default`，通过 `kernel_ops` 回读。这条路径独立于完整 P99 报告，日志标记为 `decision_source=backlog`。
- 切回后至少等待 1 秒，并取得连续三份最老请求等待不超过目标的有效观测，再交回常规决策。短窗中断期间维持默认调度。后续策略取决于应用反馈与投票。吞吐试探还需连续三个健康应用窗口才能解锁。

在上一节的专用 Linux 测试环境里执行下列命令。`observe` 与 `protect` 都发布短窗并保存 `backlog.jsonl`，仅 `protect` 让 Agent 读取短窗并采取动作。两次实验使用各自的新目录。

```bash
for mode in observe protect; do
  sudo python3 -B experiments/application_feedback.py --service http --arm feedback \
    --seed 20301 --target-ms 2.5 --min-progress 10500 --transfer redis-risk.json \
    --backlog "$mode" --out "http-20301-$mode"
done
```

本地可在 `os/` 下执行 `python3 -B evidence/ubuntu-7.0-recovery-v1/verify.py`。归档中有七次恢复，开启保护的整组 P99 仍有明显波动。[实测对照](Redis调度实验.md#http-请求积压保护与恢复验证) · [回归测试](tests/test_recovery.py)

### Redis 应用实验与服务目标控制

使用 `make -C extensions matrix` 构建四种固定策略和常驻调度器。`experiments/policy_matrix.py` 运行固定对照，`experiments/redis_feedback.py` 在同一 Redis 进程上根据目标与实际排队反馈选策略。传入 `--resident` 后，控制器通过 BPF Map 在 1 ms 插队和 1 ms 抢占之间切换。默认路径逐次重新加载，供配对比较。两个入口均可离线运行。[结果、原始日志及复现命令](Redis调度实验.md)

已归档的配对实验可直接用 Python 复核。脚本从请求时间戳重算各阶段 P99、超标请求和超标窗口，检查决策对应的内核策略、加载器进程、启用序号和 Map 回读，并用逐秒记录核算后台吞吐。

```sh
python3 experiments/check_feedback.py evidence/ubuntu-7.0-redis-pair-*
```

`experiments/redis_interference.py` 在固定 P99 目标下施加周期计算干扰。`--arm adaptive` 通过 `InterferenceSkill` 按排队等待、延迟和后台进度启停 Redis 主线程抢占。`default`、`head`、`all`、`target` 分别测 Linux 默认、固定插队、全组持续抢占和仅 Redis 持续抢占。宿主机需使用与内核一致的 PID 命名空间。[五组对照和实验条件](Redis调度实验.md#固定延迟目标下的干扰进入和退出)

```sh
make -C extensions matrix
sudo python3 experiments/redis_interference.py --arm adaptive --phase-seconds 4 --out adaptive-run
python3 experiments/check_interference.py adaptive-run
python3 experiments/check_interference.py evidence/ubuntu-7.0-step-v1/step-v1-*
```

`--seed 7311` 生成三段随机同核干扰。`--proxy-us 4000` 让独立代理在中间阶段延迟转发响应，传 `0` 可测无额外延迟的同路径对照。两项可以叠加。`--arm legacy` 可对照旧控制逻辑。`--sample-hz 50` 将采样间隔从默认 50 ms 缩短到 20 ms。所有调度实验均可离线运行。[随机负载、代理及采样频率的 30 组结果和复核方法](Redis调度实验.md#随机干扰与外部延迟)

`--arm guarded` 在短窗超标时结合其他线程唤醒和后台进度判断，证据较弱时延长观察。`check_interference.py` 可从新记录核算控制器和加载器用量。[短窗误触发、资源开销与复现](Redis调度实验.md#短窗误触发与控制器开销)

使用 `--arm rollback` 时，Agent 为改善后台进度而暂时关闭 Redis 抢占后，若连续两次采样都要求恢复抢占，可提前结束冷却。可用 `python3 evidence/ubuntu-7.0-latency-v5/summary.py` 复核四种策略的对照结果。[试探恢复时间与后台进度](Redis调度实验.md#后台试探失败时提前恢复抢占)

`--arm feasible` 在暂时撤销 Redis 抢占前，检查开启抢占前实测的后台速度是否达到 `--batch-floor`。`--arm protect` 动态开启抢占，竞争期间跳过后台试探，干扰消退后正常退出。用 `python3 evidence/ubuntu-7.0-feasible-v6/summary.py` 复核两档后台目标的收益与延迟代价。[调整前判断与独立对照](Redis调度实验.md#调整前判断后台试探是否值得执行)

### Redis 根据配对结果选择调度策略

`--arm choice` 是 Redis 干扰实验的可选入口。它比较同机同负载下的 Linux 默认、Redis 定向抢占和固定插队。旧版 `--arm adaptive` 保留，可用于配对复测。普通 `oeagent run`、`goal` 及其他应用的默认策略不变。

在隔离的 Linux 测试机上从 `os/` 运行。先准备 `redis-server` 和 `make -C extensions matrix` 的构建产物，确认 `sched_ext` 空闲。下面的示例需要四个可用逻辑 CPU，会对 CPU 0 加压。每次使用新目录，固定策略按种子轮换顺序。已有配对目录时可直接从标定步骤开始。整个过程只用本地规则。

```bash
set -euo pipefail
base=$(mktemp -d)
echo "$base"
flags=(--rate 3500 --proxy-us 0 --phase-seconds 6 --sample-hz 20 --target-ms 2.5 --batch-floor 9000)
arms=(default target head)
for i in 0 1 2; do
    seed=$((5101+i))
    for j in 0 1 2; do
        arm=${arms[$(((i+j)%3))]}
        sudo python3 -B experiments/redis_interference.py "${flags[@]}" --arm "$arm" \
            --seed "$seed" --out "$base/seed-$seed/$arm"
    done
done
sudo python3 -B experiments/redis_calibrate.py --out "$base/cal.json" "$base"/seed-*
sudo python3 -B experiments/redis_interference.py "${flags[@]}" --arm choice \
    --calibration "$base/cal.json" --seed 5201 --out "$base/choice"
sudo python3 -B experiments/check_interference.py "$base/choice"
```

标定程序重算每轮请求延迟、后台进度、调度器状态与唤醒计数，至少需要三个不同种子的完整配对。候选策略每轮整段 P99 与平均后台进度都须达标，并且至少三分之二的配对中 P99 比 Linux 默认低 10% 或更多。两种策略都满足时，选择整段 P99 中位数更低的策略。没有候选、未传标定文件或工作条件不匹配时，保留 Linux 默认。文件损坏或缺字段可能导致启动前报错。

`choice` 核对内核、系统版本、Redis 构建、调度器二进制、部分输入哈希及负载参数。它无法区分具有相同配置的不同物理主机。请在同一台机器使用可信标定文件，换机器或变更运行条件后重新标定。运行时不会自动改写历史文件。`environment.json` 保存选择依据和初始结果，`actions.jsonl` 保存每窗决策和内核回读。

当插队出现排队且延迟超标时，下一次决策立即使用通过标定的抢占策略，否则回到 Linux。选中抢占后，延迟恢复本身不会触发撤销。每积累一秒有效短窗，若这些窗口的 P99 中位数超过默认参考值的 1.2 倍，或平均后台进度低于下限，则记录一次退化。默认参考值取各轮原生短窗 P99 的第 90 百分位数，再跨轮取中位数。连续两次退化后卸载本次调度器，本轮不再接管。单由代理停留引起的超标会重置这项检查。这些短窗统计只用于保护，性能比较仍以逐请求重算的整轮 P99 为准。

[火山机配对结果与回滚验证](Redis调度实验.md#redis-按配对结果选择策略)

## 3. SP3 实机或独立虚拟机验收

需要：目标 openEuler 24.03-LTS-SP3；运行的内核提供 sched_ext、BTF、PSI；管理员权限；版本匹配的两个前台 scx 调度器。不能只凭发行版名称或内核版本号判断。示例配置映射到 `scx_simple` / `scx_lavd`，这些是候选外部依赖，不包含在包内。如赛方提供其他兼容版本，把 `argv` 改为可信可执行文件的绝对路径，`ops` 改成其注册的内核 ops 名称。不支持守护进程化，不要把 shell 命令写进配置。

```sh
# 只读预检；条件不满足退出 2，不装依赖、不接管系统
sudo python3 experiments/accept_sp3.py
# 使用已编译的局部调度器进行预检
sudo python3 experiments/accept_sp3.py --config configs/partial.json
# 在专用测试虚拟机中执行：先逐个加载/卸载两种策略，再跑四组对照
sudo python3 experiments/accept_sp3.py --execute --out results-sp3 --seconds 12 --repeat 5
```

每次使用新的输出目录。预检会保存系统信息和调度器文件哈希。启动时要求状态是 `disabled`。加载后同时核对前台进程存活、状态 `enabled` 和 ops 名称；终止后核对恢复。加载失败、已有外部调度器或中途丢失接管均退出，不伪装成成功。Agent 只终止自己启动的前台进程，不停止第三方调度器；使用锁避免同一 Agent 并发接管。真实 scx 可能影响整个虚拟机，`--cpus` **不限定 scx 的全局作用域**。不要在生产主机运行。配置和插件应由管理员控制。

### SP3 双内核功能验证

在火山引擎 Ubuntu 宿主机上使用 QEMU 8.2.2、TCG 软件模拟、3 个虚拟 CPU 和 2 GiB 内存，关闭虚拟网卡。将官方 openEuler 24.03-LTS-SP3 容器镜像的文件系统和 SP3 构建工具导出到独立 ext4 根盘，使用简化的 PID 1 启动脚本。各次启动均运行独立内核，用户空间来自相同 SP3 镜像。两种内核均用 GCC 12.3.1、Clang 17.0.6、libbpf 1.2.2 构建出六个 BPF 对象与加载器，产物哈希一致。

| 启动内核 | 实测结果 | 原始证据 |
|---|---|---|
| 官方 SP3 更新包 `6.6.0-145.3.45.176.oe2403sp3.x86_64` | RPM 签名与摘要通过，`CONFIG_SCHED_CLASS_EXT` 关闭。预检返回 2，离线模式读取两次实际负载后正常退出 | [内核检查](evidence/sp3-qemu-kernels/kernel-check.log) · [启动与预检](evidence/sp3-qemu-kernels/stock.log) |
| Ubuntu 打包的 `7.0.0-44-generic` | 两种固定策略分别加载和释放。纯计算与混合负载各跑四组，自适应分别进入 `oe_throughput` 与 `oe_latency`。结束读到 `disabled` | [启动日志](evidence/sp3-qemu-kernels/enabled.log) · [工作线程实测](evidence/sp3-qemu-kernels/accept/comparison/raw.csv) |
| 同一 7.0 内核，单独运行 Redis | 2,400 个 GET 完成离线复核。记录服务线程抢占请求 2,360 次，其他线程 0 次，退出后恢复。2.5 ms 目标在全部 12 个一秒窗中超标 | [Redis 日志](evidence/sp3-qemu-kernels/redis.log) · [逐请求记录](evidence/sp3-qemu-kernels/redis/) |

更新后的 44 个源码、测试与配置文件均按[哈希清单](evidence/sp3-qemu-unit/unit.sha256)核验。两次从同一张根盘以 QEMU `snapshot=on` 启动，分别强制重建六个 BPF 对象和加载器，各自运行 `python3 -m unittest discover -s tests -v`，两次均通过 82 项。实际加载能力看上表的预检与调度记录。[官方 6.6 单元测试](evidence/sp3-qemu-unit/stock.log) · [替换 7.0 单元测试](evidence/sp3-qemu-unit/enabled.log)

减少重复内核查询后，用同样的 7.0 内核和 Redis 参数复测。12 秒内完成 2,400 个 GET，记录到服务线程抢占请求 2,331 次、其他线程 0 次。控制器在干扰开始前已开启抢占，12 个一秒窗口的 P99 均超标，结束时调度器恢复 `disabled`。这次复测验证了加载、计数、回读和释放，策略触发时机与延迟收益需在原生环境评估。[复测日志](evidence/sp3-qemu-updated/redis.log) · [原始记录](evidence/sp3-qemu-updated/redis/)

TCG 数据仅作功能验证。`--functional-only` 仍会执行真实加载与线程检查，同时将 `performance_evidence` 写为 `false`，省略相对性能增幅。预检检测到常见容器标记时退出。独立 SP3 原生性能测试和赛事对替换内核的认可仍待确认。

在独立测试机的 `os` 目录复现。首条命令强制从源码构建，预检成功后再选择执行。最后两条命令可直接离线复核两版 Redis 记录。

```bash
make -B -C extensions matrix
sudo python3 experiments/accept_sp3.py --config configs/partial.json --functional-only
sudo python3 experiments/accept_sp3.py --config configs/partial.json --functional-only --execute --seconds 2 --repeat 1 --cpus 0,1 --out results-sp3-functional
python3 experiments/check_interference.py evidence/sp3-qemu-kernels/redis
python3 experiments/check_interference.py evidence/sp3-qemu-updated/redis
```

[证据目录](evidence/sp3-qemu-kernels/)含两份内核配置、内核与源码哈希、QEMU 参数、启动和试验脚本、离线决策日志。脚本记录当次环境，复建时准备独立根盘 `verify.img`，装入 `init-sp3`、`trial.sh` 和 `/proj2` 源码。官方 6.6 的 ext4 和 virtio_blk 为模块，另需把 `init-6.6` 放在 initramfs 的 `/init`，加入静态 BusyBox 及脚本所列同版本模块。Redis 使用独立 `app.img`，放入 `redis-trial.sh` 作为 `/trial.sh`，沿用开发机的 Redis 7.0.15 及所需动态库。试验时的 `redis_interference.py` 见[查询优化前源码](evidence/ubuntu-7.0-probes/before/experiments/redis_interference.py)。在证据目录执行 `sha256sum -c SHA256SUMS` 可校验归档。

### SP3 与现成内核 RPM 的兼容性

2026 年 12 月 22 日，x86_64 独立虚拟机。目标是用发布方已编译的内核完成调度闭环。以下结论只覆盖列出的具体包。[下载来源与签名指纹](evidence/sp3-rpm-619/sources.txt) · [包哈希](evidence/sp3-rpm-619/packages.sha256)

| 预编译包 | `CONFIG_SCHED_CLASS_EXT` | 验证结果 |
|---|---|---|
| [openEuler 26.09 更新包 6.18.48](evidence/sp3-rpm-619/configs/config-6.18.48-0.0.0.15.oe2609.x86_64) | 关闭 | 校验签名后检查配置，停止测试该包 |
| [ELRepo EL9 kernel-ml-core 7.3.10](evidence/sp3-rpm-619/configs/config-7.3.10-1.el9.elrepo.x86_64) | 关闭 | 同上 |
| [Fedora 44 kernel-core 6.19.10-300.fc44](evidence/sp3-rpm-619/configs/config-6.19.10-300.fc44.x86_64) | 开启 | 配套同版本 `kernel-modules-core`。SP3 直接安装遇到依赖问题，提取后通过独立启动和功能测试 |

**直接安装的限制**。从官方 SP3 6.6 内核启动，安装 SP3 自带的 `systemd`、`kmod`、`grubby` 和 `dracut` 后，`dnf` 仍报告缺少 Fedora 包要求的 `/usr/bin/kernel-install`。本次查询的 SP3 OS 与 everything 软件源文件索引均未找到该路径。[安装事务日志](evidence/sp3-rpm-619/dnf-failure.log)

**已验证的部署路径**。在新的 SP3 虚拟机根盘上，先运行官方 6.6 内核。核对两个 RPM 的 SHA256 和签名，用 `rpm2cpio`、`cpio` 提取对应版本的内核和模块，将内核与配置复制到虚拟机 `/boot`，用 `depmod` 生成模块索引。随后关机，用 OVMF 和单独的 GRUB 引导盘读取根盘中的内核，确认启动前后内核文件哈希一致，核对发行版和内核版本，再加载 `virtio_net` 模块。这条路径需要自行管理启动项与模块，RPM 数据库没有登记 Fedora 内核。[部署日志](evidence/sp3-rpm-619/clean-prep.log) · [UEFI 启动日志](evidence/sp3-rpm-619/clean-efi.log) · [实验脚本](evidence/sp3-rpm-619/vm/)

**复核方法**。在 `os` 目录执行。第一份记录来自 QEMU 直接加载提取的内核，第二份来自 UEFI 和 GRUB 启动。两次都使用 SP3 用户空间、简化的 PID 1、3 vCPU、2 GiB 内存和 TCG。磁盘为 virtio-blk + ext4，两项驱动都编入内核。这个配置可跳过 initramfs。云服务器实际启动、网络连通、原生性能和赛事对外部内核的认可仍待验证。

```bash
(cd evidence/sp3-rpm-619 && sha256sum -c SHA256SUMS)
python3 experiments/check_interference.py evidence/sp3-rpm-619/direct/results/redis
python3 experiments/check_interference.py evidence/sp3-rpm-619/efi/results/redis
```

## 4. 实验读法

```sh
# 纯 WSL 流程验证：真实负载 + 虚拟执行，不会生成性能提升结论
python3 experiments/benchmark.py --backend smoke --seconds 2 --repeat 2 --out my-smoke
# 独立 SP3 上的数据采集（完整预检见上一节）
sudo python3 experiments/benchmark.py --backend scx --seconds 12 --repeat 5 --out my-scx
```

- 两种负载：并行 SHA-256 计算；相同计算叠加 5 ms 周期定时任务。默认在两个可用 CPU 上运行 3 个计算进程；参数、CPU 集合、种子和配置快照写入文件。
- 真机四组：系统默认、固定吞吐、固定延迟、自适应。相同监测开销；固定策略在负载启动前完成加载。每轮按记录的随机种子打乱场景与组序，减少次序偏差。自适应从默认开始，切换成本计入测量。
- `raw.csv` 为每轮原始结果；`summary.json` 给中位数、范围和自适应相对默认的改善百分比（正数为更好）；每组 JSONL 可核查是否真的切换。吞吐看 64 KiB 块/秒；混合场景的 P99 看定时任务相对计划唤醒的迟到毫秒数，不是网络响应时间。
- 纯计算场景没有延迟探针，P99 留空，而不是记 0。只在相同机器、相同配置下比较；若自适应并未切换或比默认更慢，应如实报告。当前 WSL smoke 不是 SP3 性能结论。正式报告应记录虚拟机 vCPU、内存、宿主后台负载和电源模式，并扩大重复次数检查波动。

## 5. eBPF 与 cgroup 扩展

`extensions/egress_meter.c` 是真实的 cgroup 出站钩子；仅在指定非根 cgroup 计数字节，放行所有包，不抓包内容。只需 C 编译器和 Linux UAPI 头文件，无需 libbpf、clang BPF 后端或持久化 BPF 文件系统。通过 BPF link 文件描述符管理挂载，进程退出即释放。`WeightTool` 只改显式指定的非根组的 `cpu.weight`；正常关闭时恢复原值，检测到外部修改则不覆盖。进程被 SIGKILL / 断电时不能保证恢复权重，因此只应指向专用实验组。

```sh
cc -O2 -std=c11 -Wall -Wextra -Werror extensions/egress_meter.c -o egress-meter
sudo python3 tests/egress_smoke.py ./egress-meter    # 临时 cgroup，只有测试子进程发送回环流量
sudo python3 tests/weight_smoke.py                   # 空临时组，写权重→读回→恢复→删除
# 指向已存在、有测试负载的非根 cgroup；读出站速率，不切 scx
sudo python3 -m oeagent run --cgroup /sys/fs/cgroup/your-test-job --egress-helper ./egress-meter --samples 20
# SP3 上允许该组随策略切换修改权重：前一条命令追加 --backend scx --apply-weight
```

这里交付的是**网络观测**和**资源控制**示例，而不是完整防火墙或安全策略库。eBPF 计数器与 cgroup 权重分别做过真实验证；它们与 scx 的联合闭环仍需 SP3 环境。对 BPF attach 的测试需 BPF 权限和可创建子组的 cgroup v2；普通账号缺授权会返回 77，而不是假装通过。

## 6. 如何接入新的 Tool / Skill

在交互终端输入 `/tool`，可以查看内置能力及启用条件、当前 Python 环境发现的扩展，以及当前会话的后台任务和应用目标能力计划。外部扩展只枚举安装元数据。使用下方的启动参数加载所选插件。

输入 `/skills` 浏览项目的 Markdown 指南，输入 `/skills 负载诊断` 或 `/skills 应用目标诊断` 查看步骤。指南由用户阅读和执行，代码里的 Python Skill 负责返回调度建议。

接口见 `oeagent/core.py`，加载器见 `oeagent/discovery.py`。无需修改主循环。扩展是受信的本地 Python 包，不下载或执行远程代码。

- Tool：`name` 唯一、`api_version=1`、`read() -> dict`、`close()`；输出被放入 `Sample.extras[name]`。多个工具可并行注册、每个采样周期依次读取，应避免阻塞。
- Skill：`api_version=1`、`decide(sample) -> (profile, reason)`；profile 只能是 default / throughput / latency。新增判断算法只替换 Skill，不绕过防抖或调度器检查。
- 插件包在自身 `pyproject.toml` 声明 entry point，如 `[project.entry-points."oeagent.tools"]` 下写 `my_sensor = "mypkg:make_sensor"`；Skill 对应 `oeagent.skills`。工厂接收一个配置字典，返回满足接口的对象。在该 Python 环境安装插件后，使用 `--tool-plugin my_sensor` 或 `--skill-plugin my_rule`，并在 `plugin_options` 中按 entry point 名填参数。

## 7. 文件导航与本次证据

| 路径 | 内容 |
|---|---|
| `oeagent/`、`configs/` | 采集、决策、注册、Linux 后端与默认参数 |
| `extensions/` | 真实 eBPF 计数器 C 源码 |
| `experiments/` | SP3 预检和验收、对照实验、负载生成 |
| `tests/` | 自动化测试、可选内核集成测试 |
| `evidence/chat-tests.txt` | 对话终端和原有接口的完整回归；包括真实伪终端中输入一半命令时接收后台通知、继续编辑并执行的测试。 |
| `evidence/tests.txt` | openEuler WSL 上实际运行的单元/契约测试，scx 契约使用假 sysfs 和假进程 |
| `evidence/live.jsonl`、`demo.jsonl` | 真实采样 / 合成决策演示，分开标记 |
| `evidence/egress-openeuler.txt` | 真 eBPF：临时子组回环 UDP 有效载荷 4096 字节，钩子实测 4544 字节 |
| `evidence/weight-openeuler.txt` | 真实内核 cpu.weight：100 → 200 → 100 |
| `evidence/wsl-smoke/` | 两种负载各两轮；只有 dry-run 组，不宣称提高性能 |
| `evidence/scx-unavailable.txt`、`sp3-preflight.txt` | 早期 WSL 缺少 sched_ext 时的拒绝记录。SP3 双内核验证见第 3 节 |

本次未替换 WSL 内核、未安装虚拟机、未更改现有任务的调度器或 cgroup。测试新建的临时子组已随测试释放。
