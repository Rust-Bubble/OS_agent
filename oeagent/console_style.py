"""Small responsive terminal layout. Colour is optional; labels always carry meaning."""
import os,shutil,sys
import unicodedata

def tint(s,code):
    return f'\033[{code}m{s}\033[0m' if sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM')!='dumb' else s

def rule():return '─'*min(66,max(16,shutil.get_terminal_size((72,24)).columns-4))
# 面板负责终端排版；状态含义由文字表达，不要求终端支持颜色。
def panel(title, rows):return '\n'.join([tint(title,'1;36'),tint(rule(),'2'),*('  '+r for r in rows)])
ACCENT = '38;5;173'
MUTED = '38;5;245'
HOURGLASS = (
    '████████████',
    ' ▀██▄▄▄▄██▀ ',
    '    ▀██▀    ',
    '   ▄█▀▀█▄   ',
    ' ▄██▄▄▄▄██▄ ',
    '████████████',
)
SHORTCUTS = (
    ('/status', '查看系统状态'),
    ('/workloads', '查看 CPU 占用'),
    ('/run mixed', '启动混合负载'),
)


def home(connected=False):
    width = min(88, shutil.get_terminal_size((80, 24)).columns - 1)
    mode = 'DeepSeek' if connected else '离线模式'
    title = 'Cronus Agent'

    def edge(text):
        return tint(text, ACCENT)

    def shortcut(command, description):
        return tint(command.ljust(14), '1') + description

    if width < 36:
        rows = [tint(title, '1;' + ACCENT), mode]
        for command, description in SHORTCUTS:
            rows.extend([tint(command, '1'), '  ' + description] if width < 28
                        else [shortcut(command, description)])
        rows.append('/  全部命令')
        return '\n' + '\n'.join(rows) + '\n'

    def fit(value, size, style='', center=False):
        cells = sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in value)
        padding = size - cells
        before = padding // 2 if center else 0
        return ' ' * before + (tint(value, style) if style else value) + ' ' * (padding - before)

    wide = width >= 62
    left = 25 if wide else width - 2
    right = width - left - 3 if wide else 0
    top = '─' * (left - len(title) - 4)
    if wide:
        top += '┬' + '─' * right
    rows = [edge('╭── ') + tint(title, '1;' + ACCENT) + edge(' ' + top + '╮')]
    size = (right if wide else left) - 4
    tips = [tint(cmd.ljust(14), '1') + fit(desc, size - 14) for cmd, desc in SHORTCUTS]
    hint = fit('直接提问，或输入 / 查看命令', size, MUTED)
    system = 'openEuler · ' + mode
    blank = ' ' * size
    if wide:
        tips = [blank, fit('快速开始', size, '1;' + ACCENT), tint('─' * size, MUTED),
                *tips, blank, hint, blank]
        logo = [' ' * left, *(fit(line, left, ACCENT, True) for line in HOURGLASS),
                fit(system, left, center=True), ' ' * left]
        for icon, tip in zip(logo, tips):
            rows.append(edge('│') + icon + edge('│') + '  ' + tip + '  ' + edge('│'))
        rows.append(edge('╰' + '─' * left + '┴' + '─' * right + '╯'))
    else:
        for tip in [fit(system, size), blank, *tips, blank, hint]:
            rows.append(edge('│') + '  ' + tip + '  ' + edge('│'))
        rows.append(edge('╰' + '─' * left + '╯'))
    return '\n' + '\n'.join(rows) + '\n'


def message(s):return '\n'+s+'\n'
