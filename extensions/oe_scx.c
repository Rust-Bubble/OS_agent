// SPDX-License-Identifier: GPL-2.0
// Foreground owner of the struct_ops link. Closing the link releases the policy.
#include <bpf/libbpf.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>

// The controller owns both pipes. Each response is the kernel map readback.
/* H/P 请求更新模式，? 只查询。响应取自内核映射，而不是原样回显请求字节。 */
static int wake_mode(struct bpf_map *map, char command)
{
    unsigned int key = 0, value = 0;
    if (command == 'H' || command == 'P') {
        value = command == 'P';
        if (bpf_map__update_elem(map, &key, sizeof(key), &value, sizeof(value), 0))
            return -1;
    } else if (command != '?') {
        return -1;
    }
    if (bpf_map__lookup_elem(map, &key, sizeof(key), &value, sizeof(value), 0) || value > 1)
        return -1;
    return value ? 'P' : 'H';
}

static int bind_service(struct bpf_object *obj, const char *tid, const char *scope)
{
    char *end;
    long number = strtol(tid, &end, 10);
    if (*end || number <= 0 || number > INT_MAX)
        return -1;
    struct bpf_map *map = bpf_object__find_map_by_name(obj, "oe_identity");
    unsigned int key = 0;
    uint32_t requested[2] = {number, !strcmp(scope, "all")}, actual[2];
    if (!map || bpf_map__update_elem(map, &key, sizeof(key), requested, sizeof(requested), 0) ||
        bpf_map__lookup_elem(map, &key, sizeof(key), actual, sizeof(actual), 0))
        return -1;
    return memcmp(requested, actual, sizeof(actual));
}

/* 控制流以单字节命令分帧。S 的二进制响应与用户态 service_counters 的四个计数顺序一致。 */
static int serve(struct bpf_map *map, struct bpf_map *counts, const sigset_t *signals)
{
    if (sigprocmask(SIG_UNBLOCK, signals, NULL))
        return 1;
    char command;
    ssize_t n;
    while ((n = read(STDIN_FILENO, &command, 1)) == 1) {
        if (command == 'S' && counts) {
            unsigned int key = 0;
            uint64_t values[4];
            if (bpf_map__lookup_elem(counts, &key, sizeof(key), values, sizeof(values), 0) ||
                write(STDOUT_FILENO, values, sizeof(values)) != sizeof(values))
                return 1;
            continue;
        }
        int actual = wake_mode(map, command);
        if (actual < 0)
            return 1;
        char response = actual;
        if (write(STDOUT_FILENO, &response, 1) != 1)
            return 1;
    }
    return n < 0;
}

int main(int argc, char **argv)
{
    int service = argc == 5 && !strcmp(argv[1], "service") &&
                  (!strcmp(argv[4], "all") || !strcmp(argv[4], "target"));
    int resident = (service || (argc == 3 && !strcmp(argv[1], "resident"))) &&
                   (!strcmp(argv[2], "short_head") || !strcmp(argv[2], "latency"));
    int fixed = argc == 2 && (!strcmp(argv[1], "latency") || !strcmp(argv[1], "throughput") ||
                              !strcmp(argv[1], "short_head") || !strcmp(argv[1], "long_preempt"));
    if (!resident && !fixed) {
        fprintf(stderr, "usage: oe-scx latency|throughput|short_head|long_preempt\n"
                        "       oe-scx resident short_head|latency\n"
                        "       oe-scx service short_head|latency TID all|target\n");
        return 2;
    }
    char path[PATH_MAX];
    ssize_t len = readlink("/proc/self/exe", path, sizeof(path));
    if (len < 1 || len >= (ssize_t)sizeof(path))
        return 1;
    path[len] = '\0';
    char *file = strrchr(path, '/') + 1;
    int available = sizeof(path) - (file - path);
    if (snprintf(file, available, "oe_%s.bpf.o", argv[1]) >= available)
        return 1;

    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGINT);
    sigaddset(&signals, SIGTERM);
    if (sigprocmask(SIG_BLOCK, &signals, NULL))
        return 1;
    struct bpf_object *obj = bpf_object__open_file(path, NULL);
    if (!obj) {
        perror(path);
        return 1;
    }
    int rc = 1;
    if (bpf_object__load(obj))
        goto out;
    struct bpf_map *counts = NULL;
    if (service) {
        counts = bpf_object__find_map_by_name(obj, "oe_counts");
        if (!counts || bind_service(obj, argv[3], argv[4]))
            goto out;
    }
    struct bpf_map *mode = NULL;
    if (resident) {
        mode = bpf_object__find_map_by_name(obj, "oe_wake");
        char initial = !strcmp(argv[2], "latency") ? 'P' : 'H';
        if (!mode || wake_mode(mode, initial) != initial)
            goto out;
    }
    struct bpf_map *ops = bpf_object__find_map_by_name(obj, "oe_ops");
    if (!ops)
        goto out;
    struct bpf_link *link = bpf_map__attach_struct_ops(ops);
    if (!link) {
        perror("attach sched_ext");
        goto out;
    }
    int sig;
    rc = resident ? serve(mode, counts, &signals) : sigwait(&signals, &sig);
    if (bpf_link__destroy(link))
        rc = 1;
out:
    bpf_object__close(obj);
    return rc;
}
