CLANG ?= clang
LDLIBS ?= -lbpf

.PHONY: all matrix
all: oe-scx oe_throughput.bpf.o oe_latency.bpf.o
matrix: all oe_short_head.bpf.o oe_long_preempt.bpf.o oe_resident.bpf.o oe_service.bpf.o

oe-scx: oe_scx.c
	$(CC) $(CPPFLAGS) $(CFLAGS) -O2 -Wall -Wextra $< -o $@ $(LDFLAGS) $(LDLIBS)

# matrix 交叉组合时间片长度和唤醒标志。
oe_latency.bpf.o oe_short_head.bpf.o: SLICE_MS = 1
oe_throughput.bpf.o oe_long_preempt.bpf.o: SLICE_MS = 6
oe_latency.bpf.o oe_long_preempt.bpf.o: WAKE_FLAG = SCX_ENQ_PREEMPT
oe_throughput.bpf.o oe_short_head.bpf.o: WAKE_FLAG = SCX_ENQ_HEAD

oe_resident.bpf.o oe_service.bpf.o: oe_%.bpf.o: oe_%.bpf.c oe_scx.bpf.c Makefile
	$(CLANG) -target bpf -O2 -g -Wall -c $< -o $@

oe_%.bpf.o: oe_scx.bpf.c Makefile
	$(CLANG) -target bpf -O2 -g -Wall -DOE_NAME='"oe_$*"' \
		-DOE_SLICE_MS=$(SLICE_MS) -DOE_WAKE_FLAG=$(WAKE_FLAG) -c $< -o $@
