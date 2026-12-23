// Extra restrictions inherited by the solver and its children. The provider
// must still block egress. Loopback TCP is required for the file-backed relay.
#include <errno.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <string.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

static void fail(const char *what) {
    perror(what);
    exit(125);
}

// On kernels with network Landlock, also limit TCP connects to the relay port.
static int restrict_tcp(void) {
    // OpenCode's private server uses an ephemeral loopback port. Accept it
    // only when lo is the sole active or addressed network interface.
    if (getenv("SWERPG_PRIVATE_SERVER")) {
        struct ifaddrs *interfaces;
        if (getifaddrs(&interfaces)) fail("getifaddrs");
        int loopback = 0;
        for (struct ifaddrs *i = interfaces; i; i = i->ifa_next) {
            if ((i->ifa_flags & IFF_LOOPBACK) && !strcmp(i->ifa_name, "lo")) {
                if (i->ifa_flags & IFF_UP) loopback = 1;
                continue;
            }
            // Some kernels also create dormant tunnel devices in a new netns.
            // Reject anything up, running, or assigned an IPv4/IPv6 address.
            int family = i->ifa_addr ? i->ifa_addr->sa_family : AF_UNSPEC;
            if ((i->ifa_flags & (IFF_UP | IFF_RUNNING)) || family == AF_INET || family == AF_INET6) {
                fprintf(stderr, "unexpected network interface %s flags=%#x family=%d\n",
                        i->ifa_name, i->ifa_flags, family);
                exit(125);
            }
        }
        freeifaddrs(interfaces);
        if (!loopback) fail("missing loopback");
        return 0;
    }
    if (syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION) < 4)
        return 0;
    struct landlock_ruleset_attr rules = {.handled_access_net = LANDLOCK_ACCESS_NET_CONNECT_TCP};
    struct landlock_net_port_attr relay = {.allowed_access = LANDLOCK_ACCESS_NET_CONNECT_TCP,
                                          .port = 18431};
    int fd = syscall(SYS_landlock_create_ruleset, &rules, sizeof(rules), 0);
    if (fd < 0 || syscall(SYS_landlock_add_rule, fd, LANDLOCK_RULE_NET_PORT, &relay, 0)
               || syscall(SYS_landlock_restrict_self, fd, 0))
        fail("Landlock");
    close(fd);
    return 1;
}

// Deny UDP (including DNS) and raw IP even when the cloud firewall proxies
// requests to a provider resolver. Preserve local Unix sockets and netlink.
#define LOAD(field) BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, field))
#define EQ(value, yes, no) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, value, yes, no)
#define RETURN(value) BPF_STMT(BPF_RET | BPF_K, value)
static void restrict_sockets(void) {
    struct sock_filter rules[] = {
        LOAD(arch), EQ(AUDIT_ARCH_X86_64, 1, 0), RETURN(SECCOMP_RET_KILL_PROCESS),
        LOAD(nr),
        EQ(SYS_io_uring_setup, 0, 1), RETURN(SECCOMP_RET_ERRNO | ENOSYS),
        EQ(SYS_socket, 1, 0), RETURN(SECCOMP_RET_ALLOW),
        LOAD(args[0]),
        EQ(AF_UNIX, 0, 1), RETURN(SECCOMP_RET_ALLOW),
        EQ(AF_NETLINK, 0, 1), RETURN(SECCOMP_RET_ALLOW),
        EQ(AF_INET, 2, 0), EQ(AF_INET6, 1, 0), RETURN(SECCOMP_RET_ERRNO | EACCES),
        LOAD(args[1]), BPF_STMT(BPF_ALU | BPF_AND | BPF_K, 0xf),
        EQ(SOCK_STREAM, 0, 1), RETURN(SECCOMP_RET_ALLOW), RETURN(SECCOMP_RET_ERRNO | EACCES)
    };
    struct sock_fprog program = {.len = sizeof(rules)/sizeof(rules[0]), .filter = rules};
    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program))
        fail("seccomp");
}

int main(int argc, char **argv) {
    if (argc < 2 || prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))
        fail("no_new_privs");
    int tcp = restrict_tcp();
    restrict_sockets();
    if (setenv("SWERPG_TCP_GUARD", tcp ? "provider+landlock" : "provider", 1))
        fail("setenv");
    execvp(argv[1], argv + 1);
    fail("exec");
}
