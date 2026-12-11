#define _DARWIN_C_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <mach-o/dyld.h>
#include <limits.h>
#include <pthread/qos.h>
#include <pthread/spawn.h>
#include <signal.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

#define SPEC_LIMIT (1024U * 1024U)

static volatile sig_atomic_t active_child = -1;
static volatile sig_atomic_t supervisor_signal = 0;

static void forward_signal(int signo) {
    supervisor_signal = signo;
    pid_t child = (pid_t)active_child;
    if (child > 0) {
        (void)kill(child, signo);
    }
}

static char *join_path(const char *left, const char *right) {
    size_t left_len = strlen(left);
    size_t right_len = strlen(right);
    bool slash = left_len > 0 && left[left_len - 1] == '/';
    char *result = malloc(left_len + right_len + (slash ? 1U : 2U));
    if (result == NULL) return NULL;
    (void)snprintf(result, left_len + right_len + (slash ? 1U : 2U),
                   "%s%s%s", left, slash ? "" : "/", right);
    return result;
}

static char *executable_path(void) {
    uint32_t size = 0;
    (void)_NSGetExecutablePath(NULL, &size);
    if (size == 0) return NULL;
    char *buffer = malloc((size_t)size + 1U);
    if (buffer == NULL) return NULL;
    if (_NSGetExecutablePath(buffer, &size) != 0) {
        free(buffer);
        return NULL;
    }
    char *resolved = realpath(buffer, NULL);
    free(buffer);
    return resolved;
}

static char *find_launcher(void) {
    const char *root = getenv("MAC_STEAM_LAUNCHER_ROOT");
    if (root != NULL && root[0] != '\0') {
        char *base = join_path(root, "launcher");
        char *path = base == NULL ? NULL : join_path(base, "launch.py");
        free(base);
        return path;
    }

    char *exe = executable_path();
    if (exe == NULL) return NULL;
    char *directory_copy = strdup(exe);
    free(exe);
    if (directory_copy == NULL) return NULL;
    char *exe_dir = dirname(directory_copy);
    char *resources = join_path(exe_dir, "../Resources/launcher/launch.py");
    char *fallback = join_path(exe_dir, "../launcher/launch.py");
    free(directory_copy);

    if (resources != NULL && access(resources, R_OK) == 0) {
        free(fallback);
        return resources;
    }
    free(resources);
    return fallback;
}

static const char *find_python(void) {
    const char *configured = getenv("MAC_STEAM_LAUNCHER_PYTHON");
    if (configured != NULL && configured[0] != '\0' &&
        access(configured, X_OK) == 0) {
        return configured;
    }

    const char *path = getenv("PATH");
    if (path != NULL) {
        char *copy = strdup(path);
        if (copy != NULL) {
            char *state = NULL;
            for (char *directory = strtok_r(copy, ":", &state);
                 directory != NULL; directory = strtok_r(NULL, ":", &state)) {
                const char *base = directory[0] == '\0' ? "." : directory;
                char *candidate = join_path(base, "python3");
                if (candidate != NULL && access(candidate, X_OK) == 0) {
                    free(copy);
                    return candidate;
                }
                free(candidate);
            }
            free(copy);
        }
    }

    static const char *fallbacks[] = {
        "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"
    };
    for (size_t i = 0; i < sizeof(fallbacks) / sizeof(fallbacks[0]); i++) {
        if (access(fallbacks[i], X_OK) == 0) return fallbacks[i];
    }
    return NULL;
}

static bool is_finder_argument(const char *arg) {
    return strncmp(arg, "-psn_", 5) == 0;
}

static char **filtered_arguments(int argc, char **argv, int *count) {
    char **result = calloc((size_t)argc + 1U, sizeof(char *));
    if (result == NULL) return NULL;
    int used = 0;
    for (int i = 1; i < argc; i++) {
        if (!is_finder_argument(argv[i])) result[used++] = argv[i];
    }
    result[used] = NULL;
    *count = used;
    return result;
}

static bool is_passthrough(int argc, char **args) {
    static const char *options[] = {
        "--dry-run", "--print-env", "--emit-spec-json", "--emit-spec-nul",
        "--list-profiles", "--help", "-h"
    };
    for (int i = 0; i < argc; i++) {
        if (strcmp(args[i], "--") == 0) break;
        for (size_t j = 0; j < sizeof(options) / sizeof(options[0]); j++) {
            if (strcmp(args[i], options[j]) == 0) return true;
        }
    }
    return false;
}

static int wait_for(pid_t pid, int *status) {
    pid_t result;
    do {
        result = waitpid(pid, status, 0);
    } while (result < 0 && errno == EINTR);
    return result < 0 ? -1 : 0;
}

static int child_exit_code(int status) {
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}

static int run_capture(const char *python, const char *script, char **args,
                       int arg_count, char **data, size_t *data_size,
                       int *exit_code) {
    int pipefd[2];
    if (pipe(pipefd) != 0) {
        perror("MacSteamLauncher: pipe");
        return -1;
    }
    posix_spawn_file_actions_t actions;
    int err = posix_spawn_file_actions_init(&actions);
    if (err != 0) {
        (void)close(pipefd[0]);
        (void)close(pipefd[1]);
        errno = err;
        perror("MacSteamLauncher: spawn setup");
        return -1;
    }
    err = posix_spawn_file_actions_adddup2(&actions, pipefd[1], STDOUT_FILENO);
    if (err == 0) err = posix_spawn_file_actions_addclose(&actions, pipefd[0]);
    if (err == 0) err = posix_spawn_file_actions_addclose(&actions, pipefd[1]);
    if (err != 0) {
        (void)posix_spawn_file_actions_destroy(&actions);
        (void)close(pipefd[0]);
        (void)close(pipefd[1]);
        errno = err;
        perror("MacSteamLauncher: spawn setup");
        return -1;
    }

    char **child_argv = calloc((size_t)arg_count + 4U, sizeof(char *));
    if (child_argv == NULL) {
        (void)posix_spawn_file_actions_destroy(&actions);
        (void)close(pipefd[0]);
        (void)close(pipefd[1]);
        perror("MacSteamLauncher: allocation");
        return -1;
    }
    child_argv[0] = (char *)python;
    child_argv[1] = (char *)script;
    child_argv[2] = "--emit-spec-nul";
    for (int i = 0; i < arg_count; i++) child_argv[i + 3] = args[i];

    pid_t pid;
    err = posix_spawn(&pid, python, &actions, NULL, child_argv, environ);
    free(child_argv);
    (void)posix_spawn_file_actions_destroy(&actions);
    (void)close(pipefd[1]);
    if (err != 0) {
        (void)close(pipefd[0]);
        errno = err;
        perror("MacSteamLauncher: launch.py");
        return -1;
    }

    char *buffer = malloc((size_t)SPEC_LIMIT + 1U);
    if (buffer == NULL) {
        (void)kill(pid, SIGTERM);
        (void)close(pipefd[0]);
        (void)wait_for(pid, &(int){0});
        perror("MacSteamLauncher: allocation");
        return -1;
    }
    size_t used = 0;
    bool too_large = false;
    for (;;) {
        char extra;
        void *target = used < SPEC_LIMIT ? (void *)(buffer + used) : (void *)&extra;
        size_t capacity = used < SPEC_LIMIT ? (size_t)SPEC_LIMIT - used : 1U;
        ssize_t got = read(pipefd[0], target, capacity);
        if (got == 0) break;
        if (got < 0) {
            if (errno == EINTR) continue;
            perror("MacSteamLauncher: read launch spec");
            free(buffer);
            (void)close(pipefd[0]);
            (void)wait_for(pid, &(int){0});
            return -1;
        }
        if (used >= SPEC_LIMIT || (size_t)got > SPEC_LIMIT - used) {
            too_large = true;
            (void)kill(pid, SIGTERM);
            break;
        }
        used += (size_t)got;
    }
    (void)close(pipefd[0]);
    int status = 0;
    if (wait_for(pid, &status) != 0) {
        perror("MacSteamLauncher: waitpid launch.py");
        free(buffer);
        return -1;
    }
    if (too_large) {
        fprintf(stderr, "MacSteamLauncher: launch spec exceeds 1 MiB\n");
        free(buffer);
        return -1;
    }
    *exit_code = child_exit_code(status);
    *data = buffer;
    *data_size = used;
    return 0;
}

typedef struct {
    char *executable;
    char *wineserver;
    char *lock_file;
    char *log_file;
    char **args;
    size_t arg_count;
    char **env;
    size_t env_count;
} LaunchSpec;

static bool add_value(char ***items, size_t *count, char *value) {
    char **expanded = realloc(*items, (*count + 2U) * sizeof(char *));
    if (expanded == NULL) return false;
    *items = expanded;
    expanded[*count] = value;
    (*count)++;
    expanded[*count] = NULL;
    return true;
}

static bool set_once(char **field, char *value, bool allow_empty) {
    if (*field != NULL || (!allow_empty && value[0] == '\0')) return false;
    *field = value;
    return true;
}

static bool parse_spec(char *data, size_t size, LaunchSpec *spec) {
    memset(spec, 0, sizeof(*spec));
    size_t offset = 0;
    bool ended = false;
    while (offset < size) {
        size_t tag_len = strnlen(data + offset, size - offset);
        if (tag_len == size - offset) return false;
        char *tag = data + offset;
        offset += tag_len + 1U;
        if (strcmp(tag, "END") == 0) {
            ended = true;
            break;
        }
        if (offset >= size) return false;
        size_t value_len = strnlen(data + offset, size - offset);
        if (value_len == size - offset) return false;
        char *value = data + offset;
        offset += value_len + 1U;
        bool ok = true;
        if (strcmp(tag, "EXEC") == 0) ok = set_once(&spec->executable, value, false);
        else if (strcmp(tag, "WINESERVER") == 0) ok = set_once(&spec->wineserver, value, true);
        else if (strcmp(tag, "LOCK") == 0) ok = set_once(&spec->lock_file, value, false);
        else if (strcmp(tag, "LOG") == 0) ok = set_once(&spec->log_file, value, false);
        else if (strcmp(tag, "ARG") == 0) ok = add_value(&spec->args, &spec->arg_count, value);
        else if (strcmp(tag, "ENV") == 0) {
            if (strchr(value, '=') == NULL || value[0] == '=') ok = false;
            else ok = add_value(&spec->env, &spec->env_count, value);
        } else ok = false;
        if (!ok) return false;
    }
    if (!ended || spec->executable == NULL || spec->lock_file == NULL ||
        spec->log_file == NULL || spec->arg_count == 0) return false;
    return true;
}

static void free_spec(LaunchSpec *spec) {
    free(spec->args);
    free(spec->env);
}

static int mkdir_parents(const char *path) {
    char *copy = strdup(path);
    if (copy == NULL) return -1;
    char *slash = strrchr(copy, '/');
    if (slash == NULL) {
        free(copy);
        return 0;
    }
    if (slash == copy) {
        free(copy);
        return 0;
    }
    *slash = '\0';
    for (char *p = copy + 1; *p != '\0'; p++) {
        if (*p == '/') {
            *p = '\0';
            if (mkdir(copy, 0755) != 0 && errno != EEXIST) {
                free(copy);
                return -1;
            }
            *p = '/';
        }
    }
    if (mkdir(copy, 0755) != 0 && errno != EEXIST) {
        free(copy);
        return -1;
    }
    free(copy);
    return 0;
}

static int spawn_and_wait(const char *path, char **args, char **env, pid_t *pid_out) {
    pid_t pid;
    int err = posix_spawn(&pid, path, NULL, NULL, args, env);
    if (err != 0) {
        errno = err;
        perror("MacSteamLauncher: posix_spawn");
        return -1;
    }
    *pid_out = pid;
    active_child = (sig_atomic_t)pid;
    if (supervisor_signal != 0) (void)kill(pid, (int)supervisor_signal);
    int status;
    if (wait_for(pid, &status) != 0) {
        perror("MacSteamLauncher: waitpid");
        active_child = -1;
        return -1;
    }
    active_child = -1;
    return child_exit_code(status);
}

int main(int argc, char **argv) {
    (void)pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);

    int arg_count = 0;
    char **args = filtered_arguments(argc, argv, &arg_count);
    if (args == NULL) {
        perror("MacSteamLauncher: allocation");
        return 1;
    }
    char *script = find_launcher();
    if (script == NULL || access(script, R_OK) != 0) {
        fprintf(stderr, "MacSteamLauncher: cannot find launcher/launch.py\n");
        free(args);
        free(script);
        return 1;
    }
    const char *python = find_python();
    if (python == NULL) {
        fprintf(stderr, "MacSteamLauncher: cannot find an executable python3\n");
        free(args);
        free(script);
        return 1;
    }

    if (is_passthrough(arg_count, args)) {
        char **child_argv = calloc((size_t)arg_count + 3U, sizeof(char *));
        if (child_argv == NULL) {
            perror("MacSteamLauncher: allocation");
            free(args);
            free(script);
            return 1;
        }
        child_argv[0] = (char *)python;
        child_argv[1] = script;
        for (int i = 0; i < arg_count; i++) child_argv[i + 2] = args[i];
        execv(python, child_argv);
        perror("MacSteamLauncher: exec python3");
        free(child_argv);
        free(args);
        free(script);
        return 127;
    }

    char *spec_data = NULL;
    size_t spec_size = 0;
    int spec_exit = 0;
    if (run_capture(python, script, args, arg_count, &spec_data, &spec_size, &spec_exit) != 0) {
        free(args);
        free(script);
        return 1;
    }
    free(args);
    free(script);
    if (spec_exit != 0) {
        free(spec_data);
        return spec_exit;
    }
    LaunchSpec spec;
    if (!parse_spec(spec_data, spec_size, &spec)) {
        fprintf(stderr, "MacSteamLauncher: invalid launch spec from launch.py\n");
        free(spec_data);
        free_spec(&spec);
        return 1;
    }
    if (mkdir_parents(spec.lock_file) != 0 || mkdir_parents(spec.log_file) != 0) {
        perror("MacSteamLauncher: create parent directories");
        free_spec(&spec);
        free(spec_data);
        return 1;
    }
    int lock_fd = open(spec.lock_file, O_CREAT | O_RDWR | O_CLOEXEC, 0644);
    if (lock_fd < 0) {
        perror("MacSteamLauncher: open lock file");
        free_spec(&spec);
        free(spec_data);
        return 1;
    }
    if (flock(lock_fd, LOCK_EX | LOCK_NB) != 0) {
        if (errno == EWOULDBLOCK || errno == EAGAIN) {
            fprintf(stderr, "MacSteamLauncher: another MacSteamLauncher session is already active\n");
        } else {
            perror("MacSteamLauncher: flock");
        }
        (void)close(lock_fd);
        free_spec(&spec);
        free(spec_data);
        return 1;
    }

    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = forward_signal;
    sigemptyset(&action.sa_mask);
    (void)sigaction(SIGINT, &action, NULL);
    (void)sigaction(SIGTERM, &action, NULL);

    pid_t child = -1;
    const char *skip = getenv("MAC_STEAM_LAUNCHER_SKIP_WINESERVER_WAIT");
    bool manage_wineserver = spec.wineserver != NULL && spec.wineserver[0] != '\0' &&
                             (skip == NULL || strcmp(skip, "1") != 0);
    if (manage_wineserver) {
        char *kill_args[] = {"wineserver", "-k", NULL};
        (void)spawn_and_wait(spec.wineserver, kill_args, spec.env, &child);
    }

    int result = supervisor_signal != 0 ? 128 + (int)supervisor_signal :
                 spawn_and_wait(spec.executable, spec.args, spec.env, &child);
    if (manage_wineserver && result >= 0) {
        int wait_result = 0;
        if (supervisor_signal == 0) {
            char *wait_args[] = {"wineserver", "-w", NULL};
            wait_result = spawn_and_wait(spec.wineserver, wait_args, spec.env, &child);
        }
        if (result == 0 && wait_result != 0) result = wait_result < 0 ? 1 : wait_result;

        char *kill_args[] = {"wineserver", "-k", NULL};
        (void)spawn_and_wait(spec.wineserver, kill_args, spec.env, &child);
    }

    (void)flock(lock_fd, LOCK_UN);
    (void)close(lock_fd);
    free_spec(&spec);
    free(spec_data);
    return result < 0 ? 1 : result;
}
