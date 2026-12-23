import cProfile, pstats, sys
sys.path.insert(0, 'experiments')
import redis_interference
if __name__ == '__main__':
    profiler = cProfile.Profile()
    profiler.runcall(redis_interference.main)
    pstats.Stats(profiler).sort_stats('cumtime').print_stats('current|service_counters|verify|task_enabled|scx.py:.*ops|dumps')
