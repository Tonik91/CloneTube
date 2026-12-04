#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/sched.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#if !defined(__x86_64__) || defined(__ILP32__)
#error This sandbox requires native Linux amd64
#endif

#define UID_CODEC 65532
#define OPT "/opt/codec/"
#define SCRATCH "/scratch/"
#define LANDLOCK_ABI3_MASK ((1ULL << 15) - 1)
/* Debian bookworm headers predate the kernel ABI 3 truncate flag. */
#ifndef LANDLOCK_ACCESS_FS_TRUNCATE
#define LANDLOCK_ACCESS_FS_TRUNCATE (1ULL << 14)
#endif
#define X32_SYSCALL_BIT (1U << 30)
#define DENY SECCOMP_RET_ERRNO | EACCES
#define DENY_SYSCALL(n) \
    BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_##n, 0, 1), \
    BPF_STMT(BPF_RET | BPF_K, DENY)

static void require(int ok, const char *step)
{
    if (!ok) {
        fprintf(stderr, "sandbox: %s (errno=%d)\n", step, errno);
        exit(125);
    }
}

static int owned_fd(int fd, int directory)
{
    struct stat st;
    require(fd >= 0 && fstat(fd, &st) == 0, "open scratch path");
    require(st.st_uid == UID_CODEC && st.st_gid == UID_CODEC && (st.st_mode & 077) == 0,
            "scratch ownership and mode");
    require(directory ? S_ISDIR(st.st_mode) : (S_ISREG(st.st_mode) && st.st_nlink == 1),
            "scratch file type");
    return fd;
}

static int canonical_token(const char *value)
{
    for (size_t i = 0; i < 36; ++i) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (value[i] != '-')
                return 0;
        } else if (value[i] == '\0' || strchr("0123456789abcdef", value[i]) == NULL) {
            return 0;
        }
    }
    return 1;
}

/* Open every component without following symlinks, starting at the fixed mount. */
static int scratch_path(const char *path, int directory)
{
    const size_t prefix = sizeof(SCRATCH) - 1;
    require(strncmp(path, SCRATCH, prefix) == 0, "scratch path prefix");
    path += prefix;
    require(canonical_token(path) && path[36] == '/', "canonical attempt path");

    char component[NAME_MAX + 1];
    memcpy(component, path, 36);
    component[36] = '\0';
    int root = owned_fd(open("/scratch", O_PATH | O_NOFOLLOW | O_CLOEXEC | O_DIRECTORY), 1);
    int fd = owned_fd(openat(root, component, O_PATH | O_NOFOLLOW | O_CLOEXEC | O_DIRECTORY), 1);
    close(root);

    path += 37;
    for (;;) {
        size_t length = strcspn(path, "/");
        require(length != 0 && length <= NAME_MAX, "path component length");
        memcpy(component, path, length);
        component[length] = '\0';
        require(strcmp(component, ".") != 0 && strcmp(component, "..") != 0,
                "relative scratch components");
        int more = path[length] == '/';
        int found = owned_fd(openat(fd, component, O_PATH | O_NOFOLLOW | O_CLOEXEC),
                             more || directory);
        close(fd);
        if (!more)
            return found;
        fd = found;
        path += length + 1;
    }
}

static void allow(int ruleset, int fd, unsigned long long access)
{
    struct landlock_path_beneath_attr rule = {.allowed_access = access, .parent_fd = fd};
    require(syscall(SYS_landlock_add_rule, ruleset, LANDLOCK_RULE_PATH_BENEATH, &rule, 0) == 0,
            "add Landlock rule");
    close(fd);
}

static void restrict_paths(const char *binary, int input, int output)
{
    int abi = syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    require(abi >= 3, "require Landlock ABI >= 3");
    const unsigned long long handled = LANDLOCK_ABI3_MASK;
    int ruleset = syscall(SYS_landlock_create_ruleset, &handled, sizeof(handled), 0);
    require(ruleset >= 0, "create Landlock ruleset");

    const unsigned long long read = LANDLOCK_ACCESS_FS_READ_FILE;
    int executable = open(binary, O_PATH | O_CLOEXEC | O_NOFOLLOW);
    require(executable >= 0, "open fixed executable");
    allow(ruleset, executable, read | LANDLOCK_ACCESS_FS_EXECUTE);
    if (input >= 0)
        allow(ruleset, input, read);
    if (output >= 0) {
        unsigned long long writable = read | LANDLOCK_ACCESS_FS_READ_DIR |
            LANDLOCK_ACCESS_FS_WRITE_FILE | LANDLOCK_ACCESS_FS_TRUNCATE |
            LANDLOCK_ACCESS_FS_MAKE_REG | LANDLOCK_ACCESS_FS_REMOVE_FILE;
        allow(ruleset, output, writable);
    }
    require(syscall(SYS_landlock_restrict_self, ruleset, 0) == 0, "apply Landlock ruleset");
    close(ruleset);
}

static void restrict_syscalls(void)
{
    struct sock_filter filters[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, X32_SYSCALL_BIT, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        DENY_SYSCALL(socket),
        DENY_SYSCALL(socketpair),
        DENY_SYSCALL(connect),
        DENY_SYSCALL(io_uring_setup),
        DENY_SYSCALL(io_uring_enter),
        DENY_SYSCALL(io_uring_register),
        DENY_SYSCALL(ptrace),
        DENY_SYSCALL(process_vm_readv),
        DENY_SYSCALL(process_vm_writev),
        DENY_SYSCALL(pidfd_getfd),
        DENY_SYSCALL(setsid),
        DENY_SYSCALL(setpgid),
        DENY_SYSCALL(unshare),
        DENY_SYSCALL(setns),
        DENY_SYSCALL(fork),
        DENY_SYSCALL(vfork),
        /* glibc falls back to clone for pthread_create on ENOSYS. */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_clone3, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | ENOSYS),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_clone, 0, 3),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0])),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, CLONE_THREAD, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, DENY),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    const struct sock_fprog program = {
        .len = sizeof(filters) / sizeof(filters[0]),
        .filter = filters,
    };
    require(prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program) == 0, "apply seccomp");
}

int main(int argc, char **argv)
{
    require(getuid() == UID_CODEC && geteuid() == UID_CODEC &&
            getgid() == UID_CODEC && getegid() == UID_CODEC, "unprivileged codec identity");
    require(argc >= 6 && strcmp(argv[4], "--") == 0, "launcher arguments");
    const char *binary = NULL;
    if (strcmp(argv[1], "ffmpeg") == 0)
        binary = OPT "ffmpeg";
    else if (strcmp(argv[1], "ffprobe") == 0)
        binary = OPT "ffprobe";
    else if (strcmp(argv[1], "selftest") == 0)
        binary = OPT "sandbox-selftest";
    require(binary != NULL, "fixed executable");

    close(STDIN_FILENO);
    require(syscall(SYS_close_range, 3U, UINT_MAX, 0U) == 0, "close inherited descriptors");
    require(prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == 0, "set no-new-privileges");
    require(prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0, "set non-dumpable");
    require(chdir("/") == 0, "fixed working directory");
    umask(077);

    int input = strcmp(argv[2], "-") == 0 ? -1 : scratch_path(argv[2], 0);
    int output = -1;
    if (strcmp(argv[3], "-") != 0) {
        require(strcmp(argv[1], "ffprobe") != 0, "no writable filesystem for ffprobe");
        require(input >= 0 && strncmp(argv[2], argv[3], sizeof(SCRATCH) + 35) == 0,
                "same attempt for input and output");
        require(strcmp(argv[3] + sizeof(SCRATCH) + 35, "/output") == 0,
                "fixed output directory");
        output = scratch_path(argv[3], 1);
    }
    restrict_paths(binary, input, output);
    restrict_syscalls();
    argv[4] = (char *)binary;
    char *const environment[] = {"LANG=C", "LC_ALL=C", "AV_LOG_FORCE_NOCOLOR=1", NULL};
    execve(binary, &argv[4], environment);
    require(0, "exec fixed binary");
    return 125;
}
