// Runs PixelPet as a child of PixelPet.app, so macOS applies the app's
// Bluetooth permission instead of looking for one on the Python interpreter.
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <errno.h>

extern char **environ;
static volatile sig_atomic_t child = 0;

static void forward(int signal_number) {
    if (child > 0) kill(child, signal_number);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: PixelPet program [arguments]\n");
        return 2;
    }
    // Hold stop signals until the child exists, so none can be lost.
    sigset_t stop, previous;
    sigemptyset(&stop);
    sigaddset(&stop, SIGTERM);
    sigaddset(&stop, SIGINT);
    sigprocmask(SIG_BLOCK, &stop, &previous);
    struct sigaction action = {.sa_handler = forward};
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);

    posix_spawnattr_t attributes;
    posix_spawnattr_init(&attributes);
    posix_spawnattr_setsigmask(&attributes, &previous);
    posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSIGMASK);
    pid_t pid;
    int error = posix_spawn(&pid, argv[1], NULL, &attributes, argv + 1, environ);
    if (error) {
        fprintf(stderr, "could not start %s: %s\n", argv[1], strerror(error));
        return 1;
    }
    child = pid;
    sigprocmask(SIG_SETMASK, &previous, NULL);

    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return 1;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
