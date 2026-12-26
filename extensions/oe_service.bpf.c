// SPDX-License-Identifier: GPL-2.0
// Keep the enqueue path and slice identical to the fixed 1 ms policies.
struct task_struct;
static inline unsigned long long service_wake(struct task_struct *task);
#define OE_NAME "oe_service"
#define OE_SLICE_MS 1
#define OE_WAKE_FLAG service_wake(task)
#include "oe_scx.bpf.c"

// CO-RE resolves the task_struct flavor against the running kernel.
struct task_struct___service {
    int pid;
} __attribute__((preserve_access_index));

struct identity {
    unsigned int tid;
    unsigned int all;
};
struct counters {
    u64 service_wakes;
    u64 other_wakes;
    u64 service_preempts;
    u64 other_preempts;
};

enum { BPF_MAP_TYPE_ARRAY = 2, BPF_FUNC_map_lookup_elem = 1 };
#define SINGLE_ENTRY(name, value_type)          \
    struct {                                    \
        int (*type)[BPF_MAP_TYPE_ARRAY];        \
        int (*max_entries)[1];                  \
        unsigned int *key;                      \
        value_type *value;                      \
    } name SEC(".maps")

SINGLE_ENTRY(oe_wake, unsigned int);
SINGLE_ENTRY(oe_identity, struct identity);
SINGLE_ENTRY(oe_counts, struct counters);
static void *(*const lookup)(void *, const unsigned int *) = (void *)BPF_FUNC_map_lookup_elem;

/* 按 TID 区分服务与干扰线程；除非显式启用全体模式，只允许服务线程在唤醒时抢占。 */
static inline u64 service_wake(struct task_struct *task)
{
    unsigned int key = 0;
    const struct identity *id = lookup(&oe_identity, &key);
    const unsigned int *mode = lookup(&oe_wake, &key);
    struct counters *stats = lookup(&oe_counts, &key);
    if (!id || !mode || !stats)
        return SCX_ENQ_HEAD;

    unsigned int tid = ((struct task_struct___service *)task)->pid;
    int service = tid == id->tid;
    int preempt = *mode == 1 && (service || id->all);
    if (service) {
        __sync_fetch_and_add(&stats->service_wakes, 1);
        if (preempt)
            __sync_fetch_and_add(&stats->service_preempts, 1);
    } else {
        __sync_fetch_and_add(&stats->other_wakes, 1);
        if (preempt)
            __sync_fetch_and_add(&stats->other_preempts, 1);
    }
    return preempt ? SCX_ENQ_PREEMPT : SCX_ENQ_HEAD;
}
