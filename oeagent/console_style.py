"""Small responsive terminal layout. Colour is optional; labels always carry meaning."""
import os,shutil,sys

def tint(s,code):
    return f'\033[{code}m{s}\033[0m' if sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM')!='dumb' else s

def rule():return '─'*min(66,max(16,shutil.get_terminal_size((72,24)).columns-4))
def panel(title, rows):return '\n'.join([tint(title,'1;36'),tint(rule(),'2'),*('  '+r for r in rows)])
def home():return '\n'+panel('Cronus Agent  /  资源控制台',[
    '工作负载识别   ·   自适应策略   ·   工作组控制', '',
    '/workloads      哪些进程正在使用 CPU？',
    '/run mixed      启动任务，观察权重随负载变化',
    '/status         查看系统状态', '', '直接提问，或输入 / 查看全部命令。'])+'\n'

def message(s):return '\n'+s+'\n'
