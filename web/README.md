# Cronus Agent 调度看板

## 打开看板

Windows 或 Linux 使用 Python 3.9 及以上版本和现代 Chrome、Edge 或 Firefox。服务和导入程序只依赖 Python 标准库。浏览器使用原生 ES 模块、Canvas 和本机中文字体。图标随包提供，授权见 [Lucide 许可](LICENSE-lucide.txt)。

解压独立包后，在能看到 `web/` 的目录打开终端。完整项目则在 `oeagent/`、`evidence/`、`web/` 的共同上级目录执行。Windows 用 `python`，Linux 可换成 `python3`。

```powershell
python -X utf8 -B web/serve.py
```

浏览器访问 <http://127.0.0.1:8765/>。默认离线运行，直接读取随包提供的 `web/data/archive.json`。按 Ctrl+C 停止。端口已占用时可加 `--port 8766` 并用对应地址访问。

## 读取当前服务器

### 部署者从自己的电脑查看

1. 在部署了 Cronus Agent 的 Linux 服务器上，进入项目的 os/ 目录，运行 `python3 -B web/serve.py --local`。Agent 终端和看板可分别启动。
2. 在自己的电脑上运行 `ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 用户名@服务器公网IP`。将用户名和地址替换为自己的 SSH 登录信息，并保持连接开启。
3. 在自己电脑的浏览器打开 <http://127.0.0.1:8765/>。如果本机 8765 已占用，可在服务器启动命令中追加 `--port 8766`，并将转发命令中的两个端口和浏览器地址都改为 8766。

看板只监听服务器的回环地址，公网 IP 的 8765 端口无法直接访问，无需在云安全组开放该端口。访问者需要有该服务器的 SSH 权限。同一服务器上的本地用户也可访问回环端口。

### 从自己的电脑启动看板并采集远端数据

每次启动选一种数据源。网页只监听本机，SSH 目标由启动服务的人指定。运行中的服务切换目标时，按 Ctrl+C 停止后换参数启动，刷新页面。

```bash
# 在 Linux 目标机本机运行
python3 -B web/serve.py --local

# 在能用 SSH 登录服务器的电脑运行，把 my-server 换成已验证的 SSH 别名
python -X utf8 -B web/serve.py --ssh my-server
```

SSH 模式使用既有的主机校验和免交互登录，目标机需有 `python3`。已配置本项目连接助手的 Windows 电脑也可使用以下命令。连接助手和登录配置由使用者在本机保管。

```powershell
$helper = Join-Path $env:LOCALAPPDATA 'Proj2\oeproj2_session.py'
python -X utf8 -B web/serve.py --helper $helper
```

## 实时监控

配置主机后默认打开「系统总览」。服务器名称来自系统 DMI，缺失时使用主机名。点击顶部主机信息查看真实主机名、操作系统、内核、CPU 型号、分核占用、内存、PSI 和 sched_ext 回读。页面可见且处于实时模式时，每秒请求一次，SSH 模式复用连接。CPU 依据约 250 毫秒间隔的两次 `/proc/stat` 计数计算，内存占用按 MemTotal 减 MemAvailable 计算。资源趋势可选最近 1、5 或 15 分钟，曲线从首次成功采集开始，较长的中断会留出空档。服务在内存中缓存最近 901 次采样，短时间内的并发请求共享探测结果。点击分钟按钮可查看所选时长的完整曲线。点击「2 秒细看」可按每格 2 秒放大，拖动滑块浏览历史，点击「查看全段」恢复完整曲线。

「系统总览」展示最近决策与反馈。「调度决策」按策略切换、回滚、经验筛选，并可打开原始记录。「性能分析」展示当前资源、分核占用和最新应用报告。「经验库」显示当前采样范围内的经验事件。上方主机策略以系统回读为准，dry-run 的策略以模拟建议展示。服务器断开时，页面提示连接状态，可随时切换至历史回放。

### 通用性能分析

打开实时监控的「性能分析」，或在看板地址末尾加上 `#performance`。默认从当前 Agent 的应用报告和调度采样读取指标。Agent 唤醒延迟仅反映采样线程的唤醒情况，不能替代应用 P99。

要查看实验数据，在启动看板时用 `--performance-dir` 指定**被监控主机上**的绝对目录。看板只读该目录中的约定文件，不启动实验。示例在 Windows 端执行，按实际情况替换 SSH 目标和目录。

```powershell
python -X utf8 -B web/serve.py --port 8767 --ssh my-server --performance-dir /root/experiment
```

指定目录后，应用面板优先展示该目录的数据。分核占用、资源趋势和压力始终来自当前主机。目录可以是一个实验输出目录，也可以包含同批次的 `default/` 和 `adaptive/`。后一种情况下，面板显示最近创建的实验。两组都生成汇总且参数（除 arm 和 out）、已记录的内核和源码哈希匹配时，显示单次对比。相对变化按（自适应值 − 默认值）/ 默认值计算，基线为零时不显示百分比。每批请用新目录，避免跨批次对比。

- `environment.json` 的 `args` 记录策略 `arm`、可选 P99 目标 `target_ms`、采样频率 `sample_hz` 和其他实验参数。
- `actions.jsonl` 每行包含 `sample` 和可选的 `decision`。窗口时间可用相对秒数 `t` 或从零开始的 `interval` 配合采样频率。策略切换使用 `decision.action="switch"` 与 `decision.active`，回退使用 `decision.rollback`。每行写完换行并刷新。超过 15 秒无数据且未收到汇总时标记采样停止。
- `windows.jsonl` 可提供每秒统计，每行用从零开始的 `second` 标记。收到 `complete.json` 后指标卡使用全程汇总，曲线优先使用秒级窗口。曲线最多展示最近 240 个窗口，P99 达标窗口占比只统计图中有效窗口。
- 支持的可选字段包括 `p50_ms`、`p95_ms`、`p99_ms`、`progress_per_s`、`blocks_per_s`、`qps`、`wait_ms`、`wait_fraction`、`wake_ms`、`misses`、`error_pct` 和 `agent_cpu_pct`。有实测请求数 `requests` 和时长 `elapsed_s` 时计算请求吞吐量。缺失指标隐藏，零值保留。

### 接入正在运行的 Agent

更新后重启看板服务并刷新页面。SSH 模式在服务启动时载入探针。被监控主机需要同步更新 oeagent 和演示脚本，并重新启动测试任务。

`run`、`goal`、`live-trial` 和 `experiments/demo_showcase.py` 使用公共模块 `oeagent.live_status.LiveStatus`。在可写的 Linux 运行目录中，每个任务原子更新自己的 `/run/oeagent/<PID>.json`，最多保留最近 160 条采样（512 KiB）。探针需要读取权限。探针比对进程启动时间，忽略退出或 PID 已复用的进程。多个任务同时运行时只显示任务数。超过 30 秒无更新时提示采样延迟。短于刷新间隔的任务可能在两次采集之间结束。

新脚本可用 `with LiveStatus('apply') as status:` 包裹调度循环，并在每次决策后调用 `status.publish(record)`。只读任务使用 `observe`。记录沿用 Agent JSONL 的 sample 事件结构。退出时自动清理。无法写入时不影响调度，旧式 `run` 和 `goal` 仍支持通过进程命令和标准输出重定向到普通 .jsonl 文件接入。仅运行 chat 时显示交互终端状态。离线回放不参与上报。

在具有完整项目的 Linux 主机上，可用以下命令观测 36 秒。命令在项目根目录运行，创建独立日志，使用本地规则和 dry-run。看板打开后选择「实时监控」。

```bash
logfile=$(mktemp /tmp/oe-dashboard.XXXXXXXX.jsonl)
python3 -B -m oeagent run --offline --backend dry-run --interval 0.5 --samples 72 > "$logfile"
```

## 历史回放与演示素材

离线打开时默认进入「历史回放」。场景、轮次和播放位置由页面共享。点击「数据来源」查阅批次、运行名、原始路径和完整性信息。下面的性能数据来自四核 Ubuntu 24.04 LTS、Linux 7.0.0-44-generic，第二阶段性能任务绑定 CPU 0、1。

| 截图 | 查看路径与原始数据 | 核对内容 |
| --- | --- | --- |
| [系统总览](screenshots/overview.png) | 实时监控 → 系统总览，来自 `/api/host` | 当前主机、CPU 与内存趋势、运行状态和内核策略 |
| [决策与回读](screenshots/decision.png) | 历史回放 → 系统总览 → 周期任务中途加入 · 20 ms，第 1 轮。`confirm/results/0-0-adaptive.jsonl` | 首次切换 1.217643 s，oe_latency，618 → 619。同名 JSON 的 trace 中 7/7 线程接管。200 点，P99 0.076879 ms，吞吐 33,134.2 块/s |
| [配对收益](screenshots/comparison.png) | 性能分析 → 周期任务中途加入 · 20 ms → 全部 5 轮。`confirm/results/` 中场景 0 的 adaptive 与同轮 native | 配对 P99 降幅中位数 96.56%，吞吐变化 +0.36%。可切换基准和 8 ms 场景 |
| [断报与恢复](screenshots/recovery.png) | 调度决策 → 应用反馈中断与恢复 → 仅回滚。`confirm/recheck/resume/agent.jsonl` 与 `reports.jsonl` | 第 5 行回滚。跳到末尾查看默认调度、观测恢复和进度目标，最终 0/3 窗同时达标 |
| [经验库](screenshots/library.png) | 经验库 → HTTP 吞吐目标 → 第 3 轮 → 查看过程。`progress-31103-learn/agent.jsonl` | 匹配前两轮，采样 #12 复用，#18 验证试探有效。可跳到来源轮次和后续匹配轮次 |

经验库仅使用第三阶段 B 的十组持续学习运行与第二阶段策略经验快照。一次试探在指定窗口内有效，整段应用是否达到目标另按整轮结果复核。跨轮跳过按 `skip` 所在轮次计数，当轮失败保护 `local_skip` 在详情中显示。只有匹配数覆盖该轮全部先前记录且作用域及写入时间能追溯时才建立跨轮链接。

## 导入、独立复核与打包

完整项目在根目录执行以下命令。独立 ZIP 已包含构建结果。

```powershell
python -X utf8 -B evidence/ubuntu-7.0-stage2/verify.py
python -X utf8 -B evidence/ubuntu-7.0-stage3b/verify.py
python -X utf8 -B web/build.py
python -X utf8 -B web/build.py --zip Proj2-web.zip
```

第二阶段复核覆盖 148 组、47,460 个定时点和 57 个目标采样。第三阶段 B 独立复核覆盖 35 组、735,000 次 HTTP 请求。构建默认读取 `evidence/ubuntu-7.0-stage2/` 和 `evidence/ubuntu-7.0-stage3b/v2/results/`。可用 `--source` 指定其他第二阶段数据根目录，并用 `--learning` 指定对应的学习结果目录。`--output` 指定输出目录。页面导入检查标出缺失文件、损坏记录及可用行号，排除缺失或分母为零的配对。纯计算场景的定时器 P99 标记为不适用。
