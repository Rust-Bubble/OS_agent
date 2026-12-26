<div align="center">

<img src="web/logo.png" alt="Cronus Agent 沙漏标志" width="96" />

# Cronus Agent

### 面向 openEuler 的自适应资源管控系统

根据应用尾延迟与后台任务进度，动态选择 Linux CPU 调度策略

![Platform](https://img.shields.io/badge/openEuler-24.03%20LTS%20SP3-2450A4)
![Linux 7.0.0-44-generic](https://img.shields.io/badge/Linux-7.0.0--44--generic-167D73)
![Runtime](https://img.shields.io/badge/Python-标准库-3776AB)

[快速体验](#快速体验) ·
[项目官网](https://cronus-agent.top/site/) ·
[项目文档](https://github.com/Rust-Bubble/OpenEuler_agent/blob/main/Cronus%20Agent%20%E8%AE%BE%E8%AE%A1%E6%8A%A5%E5%91%8A.md) ·
[AI 工具使用说明](https://github.com/Rust-Bubble/OpenEuler_agent/blob/main/Cronus%20Agent%20%E8%AE%BE%E8%AE%A1%E6%8A%A5%E5%91%8A.md#sec-I) ·
[演示视频](https://cronus-agent.top/site/demo.html)

![Cronus Agent 自适应 CPU 调度示意图](assets/cronus-agent.png)

</div>

## 项目简介

Cronus Agent 是面向操作系统设计赛 Proj2 的用户态调度 Agent。当 Redis 和后台计算任务争用同一颗 CPU 时，
它要回答两个问题：服务请求能否及时响应？后台任务还能完成多少工作？

用户可以为一个 cgroup v2 工作组设定 **P99 延迟上限**和**每秒进度下限**。
Agent 结合线程唤醒、CPU 负载和应用反馈，在默认、吞吐优先、延迟优先三种策略间选择，
再用后续观测判断是否保留这次切换。整个过程可离线运行。

## 项目亮点

- **识别低频唤醒**。即使工作组整体以计算为主，Agent 也能从单个线程的周期性唤醒中识别延迟需求。
- **局部调度**。通过 `sched_ext` 与 eBPF 调整主动加入 `SCHED_EXT` 的线程，其他线程继续使用原有调度策略。
- **用应用反馈验证决策**。连续投票和冷却时间限制频繁切换。开启学习后，Agent 会记录试探结果，在相似负载下减少重复失败。
- **Redis 配对选策**。在 Redis 干扰实验中，可用同一台机器、相同负载下的实测结果，在 Linux 默认、定向抢占和固定插队之间选择策略。
- **回看每次切换**。终端支持查询状态和设置目标，Web 看板可对照分核负载、决策记录与实验结果。DeepSeek 仅用于可选交互。

## 代表性结果

在 Ubuntu 24.04、Linux `7.0.0-44-generic`、4 vCPU 云主机上，以 Linux 默认调度为基线。

| 负载 | 对照策略 | P99 延迟中位数（默认 → 实验） | 后台吞吐变化 |
|---|---|---:|---:|
| [5 ms 周期定时器](Redis调度实验.md#第二阶段配对性能与消融) | 自适应调度 | 0.729 → 0.082 ms | −1.66% |
| [25 ms 周期定时器](Redis调度实验.md#第二阶段配对性能与消融) | 自适应调度 | 2.385 → 0.102 ms | +0.63% |
| [Redis · 每秒 2,000 次 GET](Redis调度实验.md#固定策略对照) | 固定 1 ms 抢占 | 3.019 → 0.218 ms | −0.44% |

定时器测量唤醒迟发，吞吐变化取三轮配对结果的中位数。Redis 测量请求延迟，采用五轮固定策略对照，单独验证抢占机制。

**openEuler 兼容性**。在相同的 openEuler 24.03 LTS SP3 用户空间下，
受测官方 6.6 内核未启用 `sched_ext`，可离线采样。换用支持该接口的 7.0 内核后，已验证策略加载、自动切换与卸载。

## 快速体验

在项目根目录运行以下命令。查看历史回放只需 Python 3 标准库，Windows 和 Linux 均可使用。

```bash
python -X utf8 -B web/serve.py
```

打开本地看板，选择历史实验，查看负载变化与策略切换的时间点。

在 Linux 上还可以直接观察本机负载。以下命令无需 API Key，也不会切换内核调度器。

```bash
python3 -m oeagent doctor                               # 检查内核与调度能力
python3 -m oeagent run --offline --interval 0.25 --samples 8  # 采集 8 次并输出决策
python3 -m oeagent chat --offline                       # 进入终端，输入 /status
```

要在专用测试机上启用真实调度，请先检查内核、编译扩展并准备工作组。

## 演示视频

完整功能演示视频托管于百度网盘：[Cronus agent视频展示.mp4](https://pan.baidu.com/s/1uGTBMa6wuwhNO1wrUfD5Fg?pwd=4u7y)，提取码 `4u7y`。

## 仓库导航

| 目录 | 内容 |
|---|---|
| [oeagent/](oeagent/) | 负载采样、策略决策、反馈学习与交互终端 |
| [extensions/](extensions/) · [configs/](configs/) | eBPF 调度器、用户态加载器与策略配置 |
| [web/](web/) | 实时监控与历史回放 |
| [experiments/](experiments/) · [evidence/](evidence/) | 实验脚本、原始数据与验证日志 |
| [tests/](tests/) | 自动化测试 |
