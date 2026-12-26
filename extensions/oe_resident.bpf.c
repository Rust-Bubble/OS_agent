// SPDX-License-Identifier: GPL-2.0
// The fixed 1 ms variants and the resident policy share the enqueue path.
static inline unsigned long long wake_flag(void);
#define OE_NAME "oe_resident"
#define OE_SLICE_MS 1
#define OE_WAKE_FLAG wake_flag()
#include "oe_scx.bpf.c"

// Single aligned u32: 0 = HEAD, 1 = PREEMPT. Read only on wakeup.
enum { BPF_MAP_TYPE_ARRAY = 2, BPF_FUNC_map_lookup_elem = 1 };
struct {
    int (*type)[BPF_MAP_TYPE_ARRAY];
    int (*max_entries)[1];
    unsigned int *key;
    unsigned int *value;
} oe_wake SEC(".maps");

static unsigned int *(*const lookup)(void *, const unsigned int *) =
    (void *)BPF_FUNC_map_lookup_elem;

/* 运行中通过映射切换唤醒模式，无须重新挂载；读取失败时仍可排到队首，但不请求抢占。 */
static inline u64 wake_flag(void)
{
    unsigned int key = 0;
    const unsigned int *mode = lookup(&oe_wake, &key);
    return mode && *mode == 1 ? SCX_ENQ_PREEMPT : SCX_ENQ_HEAD;
}
