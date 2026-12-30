#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#ifndef OG_PROGRAM
#error OG_PROGRAM must name the packaged executable
#endif

#ifndef OG_STATIC_PREFIX
#define OG_STATIC_PREFIX ""
#endif

typedef const char *(*roothide_jbroot_function)(const char *);
typedef const char *(*libroot_prefix_function)(void);

static int join_path(char output[PATH_MAX], const char *prefix, const char *suffix) {
    int length = snprintf(output, PATH_MAX, "%s%s", prefix, suffix);
    return length > 0 && length < PATH_MAX;
}

static const char *store_prefix(char resolved[PATH_MAX], const char *candidate) {
    if (!candidate || candidate[0] != '/') return NULL;
    size_t length = strlen(candidate);
    while (length > 1 && candidate[length - 1] == '/') length--;
    if (length <= 1 || length >= PATH_MAX) return NULL;
    memcpy(resolved, candidate, length);
    resolved[length] = '\0';
    return resolved;
}

static int current_executable_dir(char output[PATH_MAX]) {
    char stack_path[PATH_MAX];
    char *raw = stack_path;
    uint32_t size = (uint32_t)sizeof(stack_path);
    if (_NSGetExecutablePath(raw, &size) != 0) {
        if (size == 0) return 0;
        raw = malloc(size);
        if (!raw) return 0;
        if (_NSGetExecutablePath(raw, &size) != 0) {
            free(raw);
            return 0;
        }
    }
    char real_exe[PATH_MAX];
    char *resolved = realpath(raw, real_exe);
    if (raw != stack_path) free(raw);
    if (!resolved) return 0;
    char *slash = strrchr(real_exe, '/');
    if (!slash || slash == real_exe) return 0;
    *slash = '\0';
    size_t dir_len = strlen(real_exe);
    if (dir_len >= PATH_MAX) return 0;
    memcpy(output, real_exe, dir_len + 1);
    return 1;
}

static const char *bootstrap_prefix(void) {
    static char resolved[PATH_MAX];
    const char *configured = OG_STATIC_PREFIX;
    if (configured[0] != '\0') return configured;

    char exe_dir[PATH_MAX];
    if (current_executable_dir(exe_dir)) {
        /* 1. Derive <jbroot> directly from <jbroot>/usr/bin/<program>. */
        static const char usr_bin[] = "/usr/bin";
        size_t dir_len = strlen(exe_dir);
        size_t suffix_len = sizeof(usr_bin) - 1;
        if (dir_len > suffix_len && strcmp(exe_dir + dir_len - suffix_len, usr_bin) == 0) {
            char prefix[PATH_MAX];
            size_t prefix_len = dir_len - suffix_len;
            if (prefix_len > 1 && prefix_len < sizeof(prefix)) {
                memcpy(prefix, exe_dir, prefix_len);
                prefix[prefix_len] = '\0';
                const char *stored = store_prefix(resolved, prefix);
                if (stored) return stored;
            }
        }

        /* 2. Fall back to the RootHide per-directory .jbroot symlink. */
        char jbroot_link[PATH_MAX];
        char jbroot_real[PATH_MAX];
        if (join_path(jbroot_link, exe_dir, "/.jbroot") && realpath(jbroot_link, jbroot_real)) {
            const char *stored = store_prefix(resolved, jbroot_real);
            if (stored) return stored;
        }
    }

    /* 3. Fall back to libroothide.dylib if present beside the bootstrap. */
    static const char *roothide_libs[] = {
        "@executable_path/../lib/libroothide.dylib",
        "@executable_path/.jbroot/usr/lib/libroothide.dylib",
    };
    for (size_t index = 0; index < sizeof(roothide_libs) / sizeof(roothide_libs[0]); index++) {
        void *handle = dlopen(roothide_libs[index], RTLD_NOW | RTLD_LOCAL);
        if (!handle) continue;
        roothide_jbroot_function get_jbroot =
            (roothide_jbroot_function)dlsym(handle, "jbroot");
        if (!get_jbroot) continue;
        const char *stored = store_prefix(resolved, get_jbroot("/"));
        if (stored) return stored;
    }

    /* 4. Last fallback: libroot.dylib when present. */
    void *handle = dlopen("@executable_path/../lib/libroot.dylib", RTLD_NOW | RTLD_LOCAL);
    if (!handle) return NULL;
    libroot_prefix_function get_prefix =
        (libroot_prefix_function)dlsym(handle, "libroot_get_jbroot_prefix");
    if (!get_prefix) return NULL;
    return store_prefix(resolved, get_prefix());
}

static void prepend_bootstrap_path(const char *prefix) {
    const char *current = getenv("PATH");
    char *path = NULL;
    if (asprintf(&path, "%s/usr/local/bin:%s/usr/bin:%s/bin:%s/usr/sbin:%s/sbin%s%s",
                 prefix, prefix, prefix, prefix, prefix,
                 current && current[0] ? ":" : "", current && current[0] ? current : "") >= 0 &&
        path) {
        (void)setenv("PATH", path, 1);
        free(path);
    }
}

static void translate_shell(const char *prefix) {
    const char *shell = getenv("SHELL");
    char candidate[PATH_MAX];
    if (shell && shell[0] != '\0') {
        if (strncmp(shell, "/bin/", 5) == 0 || strncmp(shell, "/usr/bin/", 9) == 0) {
            if (join_path(candidate, prefix, shell) && access(candidate, X_OK) == 0) {
                (void)setenv("SHELL", candidate, 1);
                return;
            }
        }
        if (access(shell, X_OK) == 0) return;
    }

    static const char *bootstrap_shells[] = {
        "/bin/zsh",
        "/usr/bin/zsh",
        "/bin/bash",
        "/usr/bin/bash",
        "/bin/sh",
        "/usr/bin/sh",
    };
    for (size_t index = 0; index < sizeof(bootstrap_shells) / sizeof(bootstrap_shells[0]); index++) {
        if (join_path(candidate, prefix, bootstrap_shells[index]) && access(candidate, X_OK) == 0) {
            (void)setenv("SHELL", candidate, 1);
            return;
        }
    }
}

static void set_default_paths(const char *prefix) {
    char candidate[PATH_MAX];
    if (!getenv("SSL_CERT_FILE")) {
        static const char *certificates[] = {
            "/etc/ssl/cert.pem",
            "/etc/ssl/certs/ca-certificates.crt",
        };
        for (size_t index = 0; index < sizeof(certificates) / sizeof(certificates[0]); index++) {
            if (join_path(candidate, prefix, certificates[index]) && access(candidate, R_OK) == 0) {
                (void)setenv("SSL_CERT_FILE", candidate, 1);
                break;
            }
        }
    }
    if (!getenv("BROWSER") && join_path(candidate, prefix, "/usr/bin/uiopen") &&
        access(candidate, X_OK) == 0) {
        (void)setenv("BROWSER", candidate, 1);
    }
}

int main(int argc, char **argv) {
    const char *prefix = bootstrap_prefix();
    if (!prefix) {
        fprintf(stderr, "%s: cannot resolve the jailbreak bootstrap prefix\n", OG_PROGRAM);
        return 127;
    }
    prepend_bootstrap_path(prefix);
    translate_shell(prefix);
    set_default_paths(prefix);

    char executable[PATH_MAX];
    if (!join_path(executable, prefix, "/usr/libexec/" OG_PROGRAM "/" OG_PROGRAM)) {
        fprintf(stderr, "%s: bootstrap path is too long\n", OG_PROGRAM);
        return 127;
    }
    /* iOS cannot safely share the upstream background daemon. Keep the
       option before user arguments, including any end-of-options marker. */
    int has_no_daemon = 0;
    for (int index = 1; index < argc; index++) {
        if (strcmp(argv[index], "--") == 0) break;
        if (strcmp(argv[index], "--no-daemon") == 0) has_no_daemon = 1;
    }
    char **arguments = calloc((size_t)argc + 2, sizeof(*arguments));
    if (!arguments) {
        fprintf(stderr, "%s: cannot allocate launch arguments\n", OG_PROGRAM);
        return 126;
    }
    arguments[0] = executable;
    int next = 1;
    if (!has_no_daemon) arguments[next++] = "--no-daemon";
    for (int index = 1; index < argc; index++) arguments[next++] = argv[index];
    execv(executable, arguments);
    int error = errno;
    free(arguments);
    fprintf(stderr, "%s: cannot execute %s: %s\n", OG_PROGRAM, executable, strerror(error));
    return error == ENOENT ? 127 : 126;
}
