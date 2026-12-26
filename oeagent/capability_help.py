"""Read-only terminal help for resource capabilities and project guides."""
from pathlib import Path

from . import console_style as ui, dialogue, discovery

GUIDES = Path(__file__).resolve().parents[1] / 'skills'
GUIDE_FILES = {
    '负载诊断': ('load-diagnosis.md', '查看系统与进程指标，观察持续负载'),
    '应用目标诊断': ('application-goal.md', '诊断应用延迟和进度目标，查看执行与恢复记录'),
}

BUILTINS = (
    '系统与进程观测 · /status、/workloads、/watch 10',
    'cgroup v2 CPU 权重 · /run mixed 或 /manage oeagent-组名 秒数；需要专用工作组和写权限',
    '出站流量计量（内置） · oeagent run --cgroup <工作组> --egress-helper <辅助程序>，需要 eBPF 挂载权限',
    '应用反馈 · chat 启动时用 --cgroup <工作组> --feedback <报告文件>，再用 /goal 诊断',
    '请求积压保护 · 配好应用反馈，并在启动时指定 --backlog <积压报告文件>',
    'sched_ext 局部调度 · /goal 检查目标、内核和构建产物，确认后用 /apply 执行',
)


def tools(task):
    lines = ['内置能力与使用条件', *BUILTINS, '', '当前会话任务', *task, '', '当前 Python 环境中的扩展']
    extensions = []
    for kind, flag in (('tools', '--tool-plugin'), ('skills', '--skill-plugin')):
        for name, count in discovery.installed(kind):
            name = dialogue.clean(name).replace('\n', ' ')
            status = '同名入口冲突，请先处理冲突' if count > 1 else f'已发现 · 用 run {flag} {name} 加载'
            extensions.append(f'{kind} · {name} · {status}')
    lines.extend(extensions or ['未发现已安装的外部扩展。'])
    return ui.panel('Tool / Skill 能力', lines)


# 返回供终端展示的操作指引；查询帮助本身不会启动负载或改变调度状态。
def guide(name):
    if not name:
        return ui.panel('Markdown 技能指南', [
            *(f'/skills {title} · {description}' for title, (_, description) in GUIDE_FILES.items()),
            '指南只供阅读，操作步骤由你在终端执行。',
        ])
    if name not in GUIDE_FILES:
        return '未找到该技能指南。输入 /skills 查看可用名称。'
    filename, _ = GUIDE_FILES[name]
    try:
        return dialogue.clean((GUIDES / filename).read_text(encoding='utf-8'))
    except (OSError, UnicodeError):
        return f'暂时无法读取技能指南，请检查 skills/{filename}。'
