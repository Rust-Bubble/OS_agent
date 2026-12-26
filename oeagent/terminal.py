"""Drive GNU readline callbacks on the foreground thread so background notices do not eat input.
No pip packages. Without a TTY/readline, use ordinary line input and defer notices until a line boundary.
"""
import ctypes
import ctypes.util
import getpass
import queue
import select
import sys
import warnings

PROMPT='你 › '

class Console:
    def __init__(self,notices):
        self.notices=notices; self.rl=None; self.installed=False; self.signal_flag=None
        if not (sys.stdin.isatty() and sys.stdout.isatty()): return
        try:
            # Minimal openEuler images ship readline without an ldconfig cache.
            libname = ctypes.util.find_library('readline') or 'libreadline.so.8'
            rl=ctypes.CDLL(libname); libc=ctypes.CDLL(None)
            libc.free.argtypes=[ctypes.c_void_p];libc.free.restype=None
            callback=ctypes.CFUNCTYPE(None,ctypes.c_void_p)
            rl.rl_callback_handler_install.argtypes=[ctypes.c_char_p,callback]
            for name in ('rl_callback_handler_install','rl_callback_handler_remove','rl_callback_read_char','rl_redisplay','rl_on_new_line','rl_clear_visible_line'):
                getattr(rl,name)
            def finish(ptr):
                try:self.value=ctypes.string_at(ptr).decode('utf-8','replace') if ptr else None
                finally:
                    if ptr:libc.free(ptr)
                    rl.rl_callback_handler_remove();self.installed=False
            self.callback=callback(finish)
            flag=ctypes.c_int.in_dll(rl,'rl_catch_signals');self.signal_flag=(flag,flag.value);flag.value=0
            self.rl=rl
        except (AttributeError,ValueError,OSError): self.rl=None

    def notices_now(self):
        msgs=[]
        while True:
            try:msgs.append(self.notices.get_nowait())
            except queue.Empty:break
        if not msgs:return
        if self.installed:self.rl.rl_clear_visible_line()
        for m in msgs:print('\n'+m+'\n',flush=True)
        if self.installed:self.rl.rl_on_new_line();self.rl.rl_redisplay()

    def read(self):
        self.notices_now()
        if self.rl is None:
            try:return input(PROMPT)
            except EOFError:return None
        self.value=None
        self.rl.rl_callback_handler_install(PROMPT.encode(),self.callback);self.installed=True
        while self.installed:
            read,_,_=select.select([sys.stdin],[],[],.12)
            if read:self.rl.rl_callback_read_char()
            self.notices_now()
        return self.value

    # 凭证输入与普通命令读取分开，避免将敏感文本作为普通交互内容回显。
    def read_secret(self, prompt):
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise OSError('A terminal is required for hidden input')
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            try:
                return getpass.getpass(prompt)
            except getpass.GetPassWarning as exc:
                raise OSError('Hidden input is unavailable') from exc

    def close(self):
        if self.installed:self.rl.rl_callback_handler_remove();self.installed=False
        if self.signal_flag:self.signal_flag[0].value=self.signal_flag[1]
        self.notices_now()
