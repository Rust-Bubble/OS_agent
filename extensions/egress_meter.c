/* Linux cgroup v2 egress meter. No packet parsing, dropping or modification.
 * Build: cc -O2 -Wall -Wextra -std=c11 -o egress-meter egress_meter.c
 * One BPF link FD owns the attachment: all kernel objects released on exit.
 * ABI: print READY, then for each input line print cumulative byte count.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/bpf.h>
#include <linux/magic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/statfs.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>
#define I(c,d,s,o,i) ((struct bpf_insn){.code=(c),.dst_reg=(d),.src_reg=(s),.off=(o),.imm=(i)})
static int call(enum bpf_cmd cmd, union bpf_attr *a){return (int)syscall(__NR_bpf,cmd,a,sizeof(*a));}
static void fail(const char *s){perror(s); exit(1);}
static uint64_t ptr(const void *p){return (uintptr_t)p;}
/* 仅接受非根 cgroup v2。计数器报告累计字节数，速率由用户态按两次读取的时间差计算。 */
int main(int argc,char **argv){
    if(argc!=2){fprintf(stderr,"usage: egress-meter /sys/fs/cgroup/test-group\n");return 2;}
    char *real=realpath(argv[1],NULL);
    if(!real || strncmp(real,"/sys/fs/cgroup/",15)!=0){fprintf(stderr,"non-root cgroup required\n");return 2;}
    int cg=open(real,O_DIRECTORY|O_RDONLY|O_CLOEXEC|O_NOFOLLOW);free(real);if(cg<0)fail("open cgroup");
    struct statfs fs;if(fstatfs(cg,&fs)<0 || (unsigned long)fs.f_type!=CGROUP2_SUPER_MAGIC){fprintf(stderr,"cgroup v2 mount required\n");return 2;}
    union bpf_attr a={0};a.map_type=BPF_MAP_TYPE_ARRAY;a.key_size=4;a.value_size=8;a.max_entries=1;
    int map=call(BPF_MAP_CREATE,&a);if(map<0)fail("create BPF counter map");
    struct bpf_insn ins[]={
      I(BPF_LDX|BPF_MEM|BPF_W,6,1,offsetof(struct __sk_buff,len),0),
      I(BPF_ST|BPF_MEM|BPF_W,10,0,-4,0),
      I(BPF_ALU64|BPF_MOV|BPF_X,2,10,0,0), I(BPF_ALU64|BPF_ADD|BPF_K,2,0,0,-4),
      I(BPF_LD|BPF_DW|BPF_IMM,1,BPF_PSEUDO_MAP_FD,0,map), I(0,0,0,0,0),
      I(BPF_JMP|BPF_CALL,0,0,0,BPF_FUNC_map_lookup_elem),
      I(BPF_JMP|BPF_JEQ|BPF_K,0,0,1,0), I(BPF_STX|BPF_XADD|BPF_DW,0,6,0,0),
      I(BPF_ALU64|BPF_MOV|BPF_K,0,0,0,1), I(BPF_JMP|BPF_EXIT,0,0,0,0)};
    char log[16384]={0}; memset(&a,0,sizeof(a));a.prog_type=BPF_PROG_TYPE_CGROUP_SKB;a.expected_attach_type=BPF_CGROUP_INET_EGRESS;
    a.insns=ptr(ins);a.insn_cnt=sizeof(ins)/sizeof(ins[0]);a.license=ptr("GPL");a.log_buf=ptr(log);a.log_size=sizeof(log);a.log_level=1;
    int prog=call(BPF_PROG_LOAD,&a);if(prog<0){perror("load cgroup_skb/egress");fprintf(stderr,"%s\n",log);return 1;}
    memset(&a,0,sizeof(a));a.link_create.prog_fd=prog;a.link_create.target_fd=cg;a.link_create.attach_type=BPF_CGROUP_INET_EGRESS;
    int link=call(BPF_LINK_CREATE,&a);if(link<0)fail("attach cgroup egress link");
    setvbuf(stdout,NULL,_IOLBF,0);puts("READY");char buf[32];
    while(fgets(buf,sizeof(buf),stdin)){
      unsigned int k=0;uint64_t v=0;memset(&a,0,sizeof(a));a.map_fd=map;a.key=ptr(&k);a.value=ptr(&v);
      if(call(BPF_MAP_LOOKUP_ELEM,&a)<0)fail("read counter");
      printf("%llu\n",(unsigned long long)v);
    }
    close(link);close(prog);close(map);close(cg);return 0;
}
