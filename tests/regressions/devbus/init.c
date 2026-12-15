// Minimal PID 1 for the optional, offline QEMU test. The actual driver and
// workload run in an unprivileged AetherLang process with no host mounts.
#include <grp.h>
#include <stdio.h>
#include <sys/reboot.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    int status = -1;
    pid_t child = fork();
    if (!child) {
        if (setgroups(0, NULL) || setgid(65534) || setuid(65534)) _exit(120);
        execl("/probe","/probe",(char *)0);
        _exit(121);
    }
    if (child > 0 && waitpid(child,&status,0) != child) status=-1;
    printf("ABUS Linux exit=%d\n",status);
    fflush(stdout);
    reboot(RB_POWER_OFF);
    for (;;) pause();
}
