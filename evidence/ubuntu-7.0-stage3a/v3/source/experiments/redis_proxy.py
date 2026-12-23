"""An independent Unix socket relay for the Redis fixed-size GET experiment."""
from collections import deque
from contextlib import contextmanager
import multiprocessing as mp
import os
import select
import socket
import time

from redis_load import REPLY


def relay(args, upstream, downstream, base, stamps, ready):
    os.sched_setaffinity(0, {args.proxy_cpu})
    phase = args.phase_seconds * 10**9
    total = args.seconds * args.rate
    queued = deque()
    pending = b''
    seen = 0
    sent = 0
    ready.set()
    while sent < total:
        timeout = 2
        if queued:
            timeout = max(0, (queued[0][0] - time.monotonic_ns()) / 1e9)
        readable, _, _ = select.select([downstream, upstream], [], [], timeout)
        if downstream in readable:
            requests = downstream.recv(65536)
            if not requests:
                raise RuntimeError('client closed early')
            upstream.sendall(requests)
        if upstream in readable:
            chunk = upstream.recv(65536)
            arrived = time.monotonic_ns()
            if not chunk:
                raise RuntimeError('Redis closed early')
            pending += chunk
            count = len(pending) // len(REPLY)
            if count:
                delay = args.proxy_us * 1000 if phase <= arrived - base.value < 2 * phase else 0
                size = count * len(REPLY)
                queued.append((arrived + delay, arrived, count, pending[:size]))
                pending = pending[size:]
                seen += count
                if seen > total:
                    raise RuntimeError('excess replies')
        # Keep FIFO order even across the falling edge of the delay.
        while queued and queued[0][0] <= time.monotonic_ns():
            _, arrived, count, payload = queued.popleft()
            released = time.monotonic_ns()
            for index in range(sent, sent + count):
                stamps[2 * index] = arrived
                stamps[2 * index + 1] = released
            downstream.sendall(payload)
            sent += count


@contextmanager
def connection(client, args, base, stamps):
    if stamps is None:
        yield client
        return
    context = mp.get_context('fork')
    ready = context.Event()
    local, remote = socket.socketpair()
    with local, remote:
        local.settimeout(2)
        remote.settimeout(2)
        process = context.Process(target=relay, args=(args, client, remote, base, stamps, ready))
        process.start()
        try:
            remote.close()
            if not ready.wait(3):
                raise TimeoutError('proxy startup failed')
            yield local
            process.join(timeout=3)
            if process.exitcode != 0:
                raise RuntimeError('proxy failed')
        finally:
            if process.is_alive():
                process.terminate()
                process.join()
