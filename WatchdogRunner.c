/*
 * Dedicated LaunchAgent wrapper for watchdog.sh.
 *
 * launchd starts this binary (not /bin/zsh) so Full Disk Access can be
 * granted only to WatchdogRunner.app. The process stays alive and forks
 * zsh to run watchdog.sh, so macOS can treat this app as the responsible
 * process the way Terminal is responsible for a manual sqlite3 read.
 *
 * Do not exec() into zsh in this process; that would replace the image
 * and drop the wrapper's TCC identity. Do not rebuild/re-sign casually
 * after FDA is granted; an ad-hoc signature change can drop the grant.
 */
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#define SCRIPT "/Users/exampleowner/agent-queue/watchdog.sh"
#define ZSH "/bin/zsh"

int main(int argc, char *argv[]) {
    char *args[16];
    int n = 0;
    int saw_passthrough = 0;

    args[n++] = "zsh";
    args[n++] = SCRIPT;

    for (int i = 1; i < argc && n < 14; i++) {
        if (strncmp(argv[i], "-psn_", 5) == 0)
            continue;
        args[n++] = argv[i];
        saw_passthrough = 1;
    }
    if (!saw_passthrough)
        args[n++] = "--once";
    args[n] = NULL;

    pid_t pid = fork();
    if (pid < 0) {
        fprintf(stderr, "WatchdogRunner: fork failed: %s\n", strerror(errno));
        return 1;
    }
    if (pid == 0) {
        execv(ZSH, args);
        fprintf(stderr, "WatchdogRunner: exec zsh failed: %s\n", strerror(errno));
        _exit(127);
    }

    int status = 0;
    if (waitpid(pid, &status, 0) < 0) {
        fprintf(stderr, "WatchdogRunner: waitpid failed: %s\n", strerror(errno));
        return 1;
    }
    if (WIFEXITED(status))
        return WEXITSTATUS(status);
    if (WIFSIGNALED(status))
        return 128 + WTERMSIG(status);
    return 1;
}
