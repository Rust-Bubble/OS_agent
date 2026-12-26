// SPDX-License-Identifier: GPL-2.0
// 固定和常驻策略共用同一条 1 毫秒入队路径。
static inline unsigned long long wake_flag(void);
#define OE_NAME "oe_resident"
#define OE_SLICE_MS 1
#define OE_WAKE_FLAG wake_flag()
#include "oe_scx.bpf.c"

// 映射保存对齐的 32 位值：0 表示队首插入，1 表示抢占；只在唤醒时读取。
enum { BPF_MAP_TYPE_ARRAY = 2, BPF_FUNC_map_lookup_elem = 1 };
struct {
    int (*type)[BPF_MAP_TYPE_ARRAY];
    int (*max_entries)[1];
    unsigned int *key;
    unsigned int *value;
} oe_wake SEC(".maps");

static unsigned int *(*const lookup)(void *, const unsigned int *) =
    (void *)BPF_FUNC_map_lookup_elem;

/* 从映射读取唤醒模式，读取失败时使用队首插入。 */
static inline u64 wake_flag(void)
{
    unsigned int key = 0;
    const unsigned int *mode = lookup(&oe_wake, &key);
    return mode && *mode == 1 ? SCX_ENQ_PREEMPT : SCX_ENQ_HEAD;
}
