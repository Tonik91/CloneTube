#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

static void require(int ok, const char *step)
{
    if (!ok) {
        fprintf(stderr, "sandbox self-test: %s (errno=%d)\n", step, errno);
        exit(EXIT_FAILURE);
    }
}

static void denied(long result, const char *step)
{
    require(result == -1 && errno == EACCES, step);
}

int main(int argc, char **argv)
{
    require(argc == 6, "test fixture arguments");
    require(fcntl(STDIN_FILENO, F_GETFD) == -1 && errno == EBADF, "stdin closed");
    require(fcntl(3, F_GETFD) == -1 && errno == EBADF, "no descriptor beyond stderr");
    int input = open(argv[1], O_RDONLY);
    char contents[4];
    require(input >= 0 && read(input, contents, sizeof(contents)) == 4 &&
            memcmp(contents, "test", 4) == 0, "read current input");
    require(close(input) == 0, "close test input");

    if (strcmp(argv[5], "encode") == 0) {
        int output = open(argv[2], O_WRONLY | O_CREAT | O_EXCL, 0600);
        require(output >= 0 && write(output, "test", 4) == 4, "write in attempt output");
        require(close(output) == 0, "close test output");
    } else {
        denied(open(argv[2], O_WRONLY | O_TRUNC), "probe may not write output");
    }

    denied(open(argv[1], O_RDONLY | O_TRUNC), "input truncation denied");
    denied(open(argv[3], O_RDONLY), "foreign attempt denied");
    denied(open(argv[4], O_RDONLY), "synthetic secret denied");
    denied(open("/proc/self/status", O_RDONLY), "proc denied");
    denied(open("/run/clonetube-codec", O_RDONLY | O_DIRECTORY), "IPC directory denied");
    int devices[2];
    denied(socket(AF_INET, SOCK_STREAM, 0), "IP socket denied");
    denied(socket(AF_UNIX, SOCK_STREAM, 0), "Unix socket denied");
    denied(socketpair(AF_UNIX, SOCK_STREAM, 0, devices), "socketpair denied");
    denied(connect(-1, NULL, 0), "connect denied");
    denied(syscall(SYS_io_uring_setup, 1, NULL), "io_uring denied");
    denied(syscall(SYS_clone, SIGCHLD, NULL, NULL, NULL, NULL), "new processes denied");
    denied(setsid(), "new process group denied");
    denied(setpgid(0, 0), "process group reassignment denied");
    return EXIT_SUCCESS;
}
