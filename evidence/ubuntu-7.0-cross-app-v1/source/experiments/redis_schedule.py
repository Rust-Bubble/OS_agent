"""Deterministic CPU burst plans shared by the workload and offline verifier."""
import random


def plan(phase_seconds, period_us, blocks, seed=None, proxy_us=None):
    phase_us = phase_seconds * 10**6
    if seed is None:
        if proxy_us is not None:
            return []
        return [dict(offset_us=phase_us, period_us=period_us, blocks=blocks,
                     bursts=phase_us // period_us)]
    rng = random.Random(seed)
    episodes = []
    for slot in range(3):
        start = slot * phase_us + rng.randint(phase_us // 5, phase_us // 3)
        duration = rng.randint(phase_us // 4, phase_us // 2)
        period = rng.choice((3500, 4500, 5000, 5500, 6500))
        strength = rng.choice((4000, 4500, 5000))
        episodes.append(dict(offset_us=start, period_us=period,
                             blocks=round(period * strength / 1e6), bursts=duration // period))
    return episodes
