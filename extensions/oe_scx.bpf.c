// SPDX-License-Identifier: GPL-2.0
// CO-RE matches these fields against the running kernel's struct_ops BTF.
#define SEC(section_name) __attribute__((section(section_name), used))
typedef unsigned long long u64;
struct task_struct {};  // Opaque to BPF, with a concrete BTF struct type.
struct sched_ext_ops {
    void (*enqueue)(struct task_struct *, u64);
    u64 flags;
    unsigned int timeout_ms;
    char name[128];
};

#define SCX_OPS_SWITCH_PARTIAL (1ULL << 3)
#define SCX_DSQ_LOCAL ((1ULL << 63) | 2)
#define SCX_ENQ_WAKEUP 1ULL
#define SCX_ENQ_HEAD (1ULL << 16)
#define SCX_ENQ_PREEMPT (1ULL << 32)
extern void scx_bpf_dsq_insert(struct task_struct *p, u64 dsq_id, u64 slice,
                               u64 enq_flags) __attribute__((section(".ksyms")));

/* 仅唤醒入队时追加策略标志；普通入队保留内核标志。时间片配置为毫秒，内核接口接收纳秒。 */
SEC("struct_ops/oe_enqueue")
void oe_enqueue(u64 *ctx)
{
    struct task_struct *task = (struct task_struct *)ctx[0];
    u64 flags = ctx[1];
    if (flags & SCX_ENQ_WAKEUP)
        flags |= OE_WAKE_FLAG;
    scx_bpf_dsq_insert(task, SCX_DSQ_LOCAL, OE_SLICE_MS * 1000000ULL, flags);
}

SEC(".struct_ops.link") struct sched_ext_ops oe_ops = {
    .enqueue = (void *)oe_enqueue,
    .flags = SCX_OPS_SWITCH_PARTIAL,
    .timeout_ms = 2000,
    .name = OE_NAME,
};
char oe_license[] SEC("license") = "GPL";
