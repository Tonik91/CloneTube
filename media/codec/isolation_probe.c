#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#if !defined(__x86_64__) || defined(__ILP32__)
#error This probe expects native Linux amd64
#endif

#define INPUT "/scratch/current/input"
#define OUTPUT "/scratch/current/output"
#define FOREIGN "/scratch/foreign"
#define SECRET "/fixtures/secret"
#define IPC "/ipc/control.sock"
#define BINARY "/probe"
#define LANDLOCK_ABI3_MASK ((1ULL << 15) - 1)
#define X32_SYSCALL_BIT (1U << 30)

static void require(int condition, const char *what)
{
    if (!condition) {
        fprintf(stderr, "Probe failed: %s (errno=%d)\n", what, errno);
        exit(EXIT_FAILURE);
    }
}

static void make_file(const char *path)
{
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    require(fd >= 0, path);
    require(write(fd, "test", 4) == 4, "write fixture");
    require(close(fd) == 0, "close fixture");
}

static void allow_path(int ruleset, const char *path, unsigned long long access)
{
    struct landlock_path_beneath_attr rule = {
        .allowed_access = access,
        .parent_fd = open(path, O_PATH | O_CLOEXEC | O_NOFOLLOW),
    };
    require(rule.parent_fd >= 0, path);
    require(syscall(SYS_landlock_add_rule, ruleset, LANDLOCK_RULE_PATH_BENEATH,
                    &rule, 0) == 0, "add Landlock rule");
    require(close(rule.parent_fd) == 0, "close rule path fd");
}

static void restrict_paths(void)
{
    int abi = syscall(SYS_landlock_create_ruleset, NULL, 0,
                      LANDLOCK_CREATE_RULESET_VERSION);
    require(abi >= 3, "Landlock ABI >= 3");

    const unsigned long long handled = LANDLOCK_ABI3_MASK;
    int ruleset = syscall(SYS_landlock_create_ruleset, &handled, sizeof(handled), 0);
    require(ruleset >= 0, "create Landlock ruleset");

    const unsigned long long read = LANDLOCK_ACCESS_FS_READ_FILE;
    const unsigned long long output = read | LANDLOCK_ACCESS_FS_READ_DIR |
        LANDLOCK_ACCESS_FS_WRITE_FILE | LANDLOCK_ACCESS_FS_TRUNCATE |
        LANDLOCK_ACCESS_FS_MAKE_REG | LANDLOCK_ACCESS_FS_REMOVE_FILE;
    allow_path(ruleset, BINARY, read | LANDLOCK_ACCESS_FS_EXECUTE);
    allow_path(ruleset, INPUT, read);
    allow_path(ruleset, OUTPUT, output);

    require(syscall(SYS_landlock_restrict_self, ruleset, 0) == 0,
            "apply Landlock ruleset");
    require(close(ruleset) == 0, "close ruleset fd");
    printf("Landlock ABI %d; enforced filesystem rights through ABI 3\n", abi);
    fflush(stdout);
}

static void restrict_syscalls(void)
{
    const unsigned int denied = SECCOMP_RET_ERRNO | EACCES;
    struct sock_filter filters[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, X32_SYSCALL_BIT, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_socket, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, denied),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_socketpair, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, denied),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_connect, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, denied),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_io_uring_setup, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, denied),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    const struct sock_fprog program = {
        .len = sizeof(filters) / sizeof(filters[0]),
        .filter = filters,
    };
    require(prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program) == 0,
            "apply native amd64 seccomp filter");
}

static void deny(long result, const char *operation)
{
    require(result == -1 && errno == EACCES, operation);
}

static int check(void)
{
    int devices[2];
    const struct sockaddr_un ipc = {.sun_family = AF_UNIX, .sun_path = IPC};

    require(fcntl(STDIN_FILENO, F_GETFD) == -1 && errno == EBADF, "stdin closed");
    require(fcntl(STDERR_FILENO + 1, F_GETFD) == -1 && errno == EBADF,
            "no inherited control descriptor");
    int fd = open(INPUT, O_RDONLY);
    require(fd >= 0, "read permitted input");
    char contents[4];
    require(read(fd, contents, sizeof(contents)) == 4 &&
            memcmp(contents, "test", 4) == 0, "read fixture content");
    require(close(fd) == 0, "close permitted input");
    make_file(OUTPUT "/probe-result");

    deny(open(INPUT, O_RDONLY | O_TRUNC), "input truncation denied");
    deny(open(FOREIGN, O_RDONLY), "foreign scratch file denied");
    deny(open(SECRET, O_RDONLY), "test secret denied");
    deny(open("/proc/self/status", O_RDONLY), "proc denied");
    deny(open("/ipc", O_RDONLY | O_DIRECTORY), "control directory denied");
    deny(socket(AF_INET, SOCK_STREAM, 0), "IP socket denied");
    deny(socket(AF_UNIX, SOCK_STREAM, 0), "Unix socket denied");
    deny(socketpair(AF_UNIX, SOCK_STREAM, 0, devices), "socketpair denied");
    deny(connect(-1, (const struct sockaddr *)&ipc, sizeof(ipc)), "IPC connect denied");
    deny(syscall(SYS_io_uring_setup, 1, NULL), "io_uring_setup denied");

    puts("Sandbox child: read input and wrote output; denied foreign, secret, truncation, proc, IPC, IP and io_uring");
    return EXIT_SUCCESS;
}

static void require_number(const char *path, long expected)
{
    FILE *file = fopen(path, "r");
    require(file != NULL, path);
    long value;
    require(fscanf(file, "%ld", &value) == 1 && value == expected, path);
    require(fclose(file) == 0, path);
}

static void check_container(void)
{
    require(getpid() == 1, "own PID namespace");
    require(getuid() == 65532 && geteuid() == 65532, "non-root UID");
    require(prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0) == 1, "no-new-privileges");
    require(prctl(PR_GET_SECCOMP, 0, 0, 0, 0) == SECCOMP_MODE_FILTER,
            "container seccomp mode");

    struct statvfs filesystem;
    require(statvfs("/", &filesystem) == 0 && (filesystem.f_flag & ST_RDONLY),
            "read-only root filesystem");
    FILE *cpu = fopen("/sys/fs/cgroup/cpu.max", "r");
    long quota, period;
    require(cpu && fscanf(cpu, "%ld %ld", &quota, &period) == 2 &&
            period > 0 && quota * 4 == period * 7, "CPU limit = 1.75");
    require(fclose(cpu) == 0, "cpu.max");
    require_number("/sys/fs/cgroup/memory.max", 2147483648L);
    require_number("/sys/fs/cgroup/pids.max", 128);
    puts("Container: UID 65532, own PID namespace, read-only root, no-new-privileges, seccomp, 1.75 CPU, 2 GiB RAM, 128 PIDs");
    fflush(stdout);
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "check") == 0)
        return check();

    check_container();
    require(mkdir("/scratch/current", 0700) == 0, "current attempt directory");
    require(mkdir(OUTPUT, 0700) == 0, "output directory");
    make_file(INPUT);
    make_file(FOREIGN);

    int visible_secret = open(SECRET, O_RDONLY | O_CLOEXEC);
    require(visible_secret >= 0, "test secret visible to supervisor");
    require(close(visible_secret) == 0, "close test secret");
    int ipc_socket = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    const struct sockaddr_un ipc = {.sun_family = AF_UNIX, .sun_path = IPC};
    require(ipc_socket >= 0, "create supervisor socket");
    require(bind(ipc_socket, (const struct sockaddr *)&ipc, sizeof(ipc)) == 0,
            "bind supervisor socket");
    require(listen(ipc_socket, 1) == 0, "listen on supervisor socket");

    pid_t child = fork();
    require(child >= 0, "fork probe child");
    if (child == 0) {
        require(close(STDIN_FILENO) == 0, "close stdin");
        require(syscall(SYS_close_range, 3U, UINT_MAX, 0U) == 0,
                "close inherited descriptors");
        restrict_paths();
        restrict_syscalls();
        char *const arguments[] = {BINARY, "check", NULL};
        char *const environment[] = {NULL};
        execve(BINARY, arguments, environment);
        require(0, "exec sandboxed probe child");
    }

    int status;
    require(waitpid(child, &status, 0) == child, "wait for probe child");
    require(WIFEXITED(status) && WEXITSTATUS(status) == EXIT_SUCCESS,
            "verify sandbox child succeeded");
    require(close(ipc_socket) == 0, "close supervisor socket");
    return EXIT_SUCCESS;
}
