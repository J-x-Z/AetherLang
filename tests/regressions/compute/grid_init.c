// PID 1 in the offline Linux image. Limit each worker before dropping privileges.
// No driver, simulated quantum result or numerical reference lives in this file.
#include <grp.h>
#include <stdio.h>
#include <sys/reboot.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

static int check(const char *path, const char *arg, const char *width) {
    int status;
    pid_t child = fork();
    if (!child) {
        const struct rlimit ram = {256u << 20, 256u << 20};
        if (setrlimit(RLIMIT_AS, &ram) || setgroups(0, NULL) ||
            setgid(65534) || setuid(65534)) _exit(120);
        execl(path, path, arg, width, (char *)0);
        _exit(121);
    }
    if (child < 0 || waitpid(child, &status, 0) != child) return 122;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 123;
}

int main(void) {
    int result = check("/scale", "limits", NULL);
    if (!result) result = check("/scale", "cpu", "16");
    if (!result) result = check("/scale", "cpu", "22");
    if (!result) result = check("/joint22", NULL, NULL);
    if (!result) result = check("/scale_compact", NULL, NULL);
    printf("scale Linux exit=%d\n", result);
    fflush(stdout);
    reboot(RB_POWER_OFF);
    for (;;) pause();
}
