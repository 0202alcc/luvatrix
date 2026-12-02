/*
 * Luvatrix tiny native macOS .app launcher.
 *
 * Reads ../Resources/luvatrix-app.json relative to the launcher binary,
 * validates app_id and absolute executable paths without invoking any shell,
 * and replaces the process via execv():
 *   <runtime_executable> [runtime_args...] run-app --installed <app_id> [extra_args...] [cli_args...]
 *
 * Zero external library dependencies; compiles well under 100 KB with clang -Os.
 */

#if defined(__APPLE__)
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE 1
#endif
#else
#ifndef _XOPEN_SOURCE
#define _XOPEN_SOURCE 700
#endif
#endif

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#if defined(__APPLE__)
#include <mach-o/dyld.h>
#endif

#ifndef PATH_MAX
#define PATH_MAX 4096
#endif

#define MAX_CONFIG_BYTES 65536U
#define MAX_ARRAY_ARGS 64U
#define MAX_APP_ID_LEN 128U
#define MAX_JSON_DEPTH 16

typedef struct {
    char *items[MAX_ARRAY_ARGS];
    size_t count;
} StringList;

typedef struct {
    char *app_id;
    char *runtime_executable;
    char *install_root;
    StringList runtime_args;
    StringList extra_args;
} LauncherConfig;

static void free_string_list(StringList *list) {
    for (size_t i = 0; i < list->count; ++i) {
        free(list->items[i]);
        list->items[i] = NULL;
    }
    list->count = 0;
}

static void free_config(LauncherConfig *cfg) {
    free(cfg->app_id);
    free(cfg->runtime_executable);
    free(cfg->install_root);
    free_string_list(&cfg->runtime_args);
    free_string_list(&cfg->extra_args);
    memset(cfg, 0, sizeof(*cfg));
}

static bool is_ascii_alnum(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
}

static bool validate_app_id(const char *app_id) {
    if (app_id == NULL) {
        return false;
    }
    size_t len = strlen(app_id);
    if (len == 0 || len > MAX_APP_ID_LEN) {
        return false;
    }
    if (!is_ascii_alnum((unsigned char)app_id[0]) ||
        !is_ascii_alnum((unsigned char)app_id[len - 1])) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = (unsigned char)app_id[i];
        bool ok = is_ascii_alnum(c) || c == '.' || c == '_' || c == '-';
        if (!ok) {
            return false;
        }
        if (c == '.' && i + 1 < len && app_id[i + 1] == '.') {
            return false;
        }
    }
    return true;
}

static bool validate_abs_path(const char *path) {
    if (path == NULL || path[0] != '/') {
        return false;
    }
    size_t len = strlen(path);
    if (len == 0 || len >= PATH_MAX) {
        return false;
    }
    const char *seg_start = path + 1;
    for (size_t i = 0; i <= len; ++i) {
        unsigned char c = (unsigned char)path[i];
        if (i < len && (c < 0x20 || c == 0x7f)) {
            return false;
        }
        if (i == len || path[i] == '/') {
            size_t seg_len = (size_t)(&path[i] - seg_start);
            if (seg_len == 2 && seg_start[0] == '.' && seg_start[1] == '.') {
                return false;
            }
            seg_start = &path[i] + 1;
        }
    }
    return true;
}

static bool resolve_self_executable(const char *argv0, char out_path[PATH_MAX]) {
    char raw_path[PATH_MAX];
#if defined(__APPLE__)
    uint32_t size = (uint32_t)sizeof(raw_path);
    if (_NSGetExecutablePath(raw_path, &size) != 0) {
        return false;
    }
#elif defined(__linux__)
    ssize_t n = readlink("/proc/self/exe", raw_path, sizeof(raw_path) - 1);
    if (n <= 0 || (size_t)n >= sizeof(raw_path)) {
        return false;
    }
    raw_path[n] = '\0';
#else
    if (argv0 == NULL || strlen(argv0) >= sizeof(raw_path)) {
        return false;
    }
    strcpy(raw_path, argv0);
#endif
    (void)argv0;
    if (realpath(raw_path, out_path) == NULL) {
        return false;
    }
    return true;
}

static bool build_config_path(const char *exe_path, char out_config[PATH_MAX]) {
    char buf[PATH_MAX];
    size_t len = strlen(exe_path);
    if (len == 0 || len >= sizeof(buf)) {
        return false;
    }
    memcpy(buf, exe_path, len + 1);

    /* Strip executable name -> Contents/MacOS */
    char *slash = strrchr(buf, '/');
    if (slash == NULL || slash == buf) {
        return false;
    }
    *slash = '\0';

    /* Strip MacOS -> Contents */
    slash = strrchr(buf, '/');
    if (slash == NULL || slash == buf) {
        return false;
    }
    *slash = '\0';

    int written = snprintf(out_config, PATH_MAX, "%s/Resources/luvatrix-app.json", buf);
    return written > 0 && (size_t)written < PATH_MAX;
}

static char *read_regular_file_bounded(const char *path, size_t *out_len) {
    struct stat lst;
    if (lstat(path, &lst) != 0 || !S_ISREG(lst.st_mode)) {
        return NULL;
    }

    int flags = O_RDONLY;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    int fd = open(path, flags);
    if (fd < 0) {
        return NULL;
    }

    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 ||
        (uint64_t)st.st_size > MAX_CONFIG_BYTES) {
        close(fd);
        return NULL;
    }

    size_t expected = (size_t)st.st_size;
    char *buf = (char *)malloc(expected + 1);
    if (buf == NULL) {
        close(fd);
        return NULL;
    }

    size_t total = 0;
    while (total < expected) {
        ssize_t got = read(fd, buf + total, expected - total);
        if (got < 0) {
            if (errno == EINTR) {
                continue;
            }
            free(buf);
            close(fd);
            return NULL;
        }
        if (got == 0) {
            break;
        }
        total += (size_t)got;
    }
    close(fd);

    /* Reject embedded NUL bytes inside JSON text. */
    if (memchr(buf, '\0', total) != NULL) {
        free(buf);
        return NULL;
    }
    buf[total] = '\0';
    *out_len = total;
    return buf;
}

/* Minimal strict JSON parser for luvatrix-app.json */

typedef struct {
    const char *src;
    size_t len;
    size_t pos;
} JsonParser;

static void skip_ws(JsonParser *p) {
    while (p->pos < p->len) {
        char c = p->src[p->pos];
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
            p->pos++;
        } else {
            break;
        }
    }
}

static int hex_val(char c) {
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return 10 + (c - 'a');
    }
    if (c >= 'A' && c <= 'F') {
        return 10 + (c - 'A');
    }
    return -1;
}

static char *parse_json_string(JsonParser *p) {
    skip_ws(p);
    if (p->pos >= p->len || p->src[p->pos] != '"') {
        return NULL;
    }
    p->pos++;

    size_t cap = 64;
    size_t out_len = 0;
    char *out = (char *)malloc(cap);
    if (out == NULL) {
        return NULL;
    }

    while (p->pos < p->len) {
        unsigned char c = (unsigned char)p->src[p->pos++];
        if (c == '"') {
            out[out_len] = '\0';
            return out;
        }
        if (c < 0x20) {
            free(out);
            return NULL;
        }

        char emit_buf[4];
        size_t emit_len = 0;

        if (c == '\\') {
            if (p->pos >= p->len) {
                free(out);
                return NULL;
            }
            char esc = p->src[p->pos++];
            switch (esc) {
                case '"': emit_buf[0] = '"'; emit_len = 1; break;
                case '\\': emit_buf[0] = '\\'; emit_len = 1; break;
                case '/': emit_buf[0] = '/'; emit_len = 1; break;
                case 'b': emit_buf[0] = '\b'; emit_len = 1; break;
                case 'f': emit_buf[0] = '\f'; emit_len = 1; break;
                case 'n': emit_buf[0] = '\n'; emit_len = 1; break;
                case 'r': emit_buf[0] = '\r'; emit_len = 1; break;
                case 't': emit_buf[0] = '\t'; emit_len = 1; break;
                case 'u': {
                    if (p->pos + 4 > p->len) {
                        free(out);
                        return NULL;
                    }
                    int d0 = hex_val(p->src[p->pos]);
                    int d1 = hex_val(p->src[p->pos + 1]);
                    int d2 = hex_val(p->src[p->pos + 2]);
                    int d3 = hex_val(p->src[p->pos + 3]);
                    if (d0 < 0 || d1 < 0 || d2 < 0 || d3 < 0) {
                        free(out);
                        return NULL;
                    }
                    p->pos += 4;
                    unsigned int cp = (unsigned int)((d0 << 12) | (d1 << 8) | (d2 << 4) | d3);
                    if (cp == 0) {
                        /* Reject NUL escape. */
                        free(out);
                        return NULL;
                    }
                    if (cp <= 0x7F) {
                        emit_buf[0] = (char)cp;
                        emit_len = 1;
                    } else if (cp <= 0x7FF) {
                        emit_buf[0] = (char)(0xC0 | ((cp >> 6) & 0x1F));
                        emit_buf[1] = (char)(0x80 | (cp & 0x3F));
                        emit_len = 2;
                    } else {
                        emit_buf[0] = (char)(0xE0 | ((cp >> 12) & 0x0F));
                        emit_buf[1] = (char)(0x80 | ((cp >> 6) & 0x3F));
                        emit_buf[2] = (char)(0x80 | (cp & 0x3F));
                        emit_len = 3;
                    }
                    break;
                }
                default:
                    free(out);
                    return NULL;
            }
        } else {
            emit_buf[0] = (char)c;
            emit_len = 1;
        }

        if (out_len + emit_len + 1 > cap) {
            size_t new_cap = cap * 2;
            while (new_cap < out_len + emit_len + 1) {
                new_cap *= 2;
            }
            if (new_cap > MAX_CONFIG_BYTES + 1) {
                free(out);
                return NULL;
            }
            char *grown = (char *)realloc(out, new_cap);
            if (grown == NULL) {
                free(out);
                return NULL;
            }
            out = grown;
            cap = new_cap;
        }
        memcpy(out + out_len, emit_buf, emit_len);
        out_len += emit_len;
    }

    free(out);
    return NULL;
}

static bool skip_json_value(JsonParser *p, int depth);

static bool parse_json_string_array(JsonParser *p, StringList *out_list) {
    skip_ws(p);
    if (p->pos >= p->len || p->src[p->pos] != '[') {
        return false;
    }
    p->pos++;
    free_string_list(out_list);

    skip_ws(p);
    if (p->pos < p->len && p->src[p->pos] == ']') {
        p->pos++;
        return true;
    }

    while (p->pos < p->len) {
        if (out_list->count >= MAX_ARRAY_ARGS) {
            return false;
        }
        char *item = parse_json_string(p);
        if (item == NULL) {
            return false;
        }
        out_list->items[out_list->count++] = item;
        skip_ws(p);
        if (p->pos >= p->len) {
            return false;
        }
        if (p->src[p->pos] == ',') {
            p->pos++;
            continue;
        }
        if (p->src[p->pos] == ']') {
            p->pos++;
            return true;
        }
        return false;
    }
    return false;
}

static bool skip_json_value(JsonParser *p, int depth) {
    if (depth > MAX_JSON_DEPTH) {
        return false;
    }
    skip_ws(p);
    if (p->pos >= p->len) {
        return false;
    }
    char c = p->src[p->pos];
    if (c == '"') {
        char *tmp = parse_json_string(p);
        if (tmp == NULL) {
            return false;
        }
        free(tmp);
        return true;
    }
    if (c == '{') {
        p->pos++;
        skip_ws(p);
        if (p->pos < p->len && p->src[p->pos] == '}') {
            p->pos++;
            return true;
        }
        while (p->pos < p->len) {
            char *k = parse_json_string(p);
            if (k == NULL) {
                return false;
            }
            free(k);
            skip_ws(p);
            if (p->pos >= p->len || p->src[p->pos] != ':') {
                return false;
            }
            p->pos++;
            if (!skip_json_value(p, depth + 1)) {
                return false;
            }
            skip_ws(p);
            if (p->pos >= p->len) {
                return false;
            }
            if (p->src[p->pos] == ',') {
                p->pos++;
                continue;
            }
            if (p->src[p->pos] == '}') {
                p->pos++;
                return true;
            }
            return false;
        }
        return false;
    }
    if (c == '[') {
        p->pos++;
        skip_ws(p);
        if (p->pos < p->len && p->src[p->pos] == ']') {
            p->pos++;
            return true;
        }
        while (p->pos < p->len) {
            if (!skip_json_value(p, depth + 1)) {
                return false;
            }
            skip_ws(p);
            if (p->pos >= p->len) {
                return false;
            }
            if (p->src[p->pos] == ',') {
                p->pos++;
                continue;
            }
            if (p->src[p->pos] == ']') {
                p->pos++;
                return true;
            }
            return false;
        }
        return false;
    }
    if (p->pos + 4 <= p->len && memcmp(p->src + p->pos, "true", 4) == 0) {
        p->pos += 4;
        return true;
    }
    if (p->pos + 5 <= p->len && memcmp(p->src + p->pos, "false", 5) == 0) {
        p->pos += 5;
        return true;
    }
    if (p->pos + 4 <= p->len && memcmp(p->src + p->pos, "null", 4) == 0) {
        p->pos += 4;
        return true;
    }
    if (c == '-' || (c >= '0' && c <= '9')) {
        if (p->src[p->pos] == '-') {
            p->pos++;
        }
        if (p->pos >= p->len || !isdigit((unsigned char)p->src[p->pos])) {
            return false;
        }
        while (p->pos < p->len && isdigit((unsigned char)p->src[p->pos])) {
            p->pos++;
        }
        if (p->pos < p->len && p->src[p->pos] == '.') {
            p->pos++;
            if (p->pos >= p->len || !isdigit((unsigned char)p->src[p->pos])) {
                return false;
            }
            while (p->pos < p->len && isdigit((unsigned char)p->src[p->pos])) {
                p->pos++;
            }
        }
        if (p->pos < p->len && (p->src[p->pos] == 'e' || p->src[p->pos] == 'E')) {
            p->pos++;
            if (p->pos < p->len && (p->src[p->pos] == '+' || p->src[p->pos] == '-')) {
                p->pos++;
            }
            if (p->pos >= p->len || !isdigit((unsigned char)p->src[p->pos])) {
                return false;
            }
            while (p->pos < p->len && isdigit((unsigned char)p->src[p->pos])) {
                p->pos++;
            }
        }
        return true;
    }
    return false;
}

static bool parse_launcher_config(const char *json_text, size_t json_len, LauncherConfig *cfg) {
    JsonParser p = {json_text, json_len, 0};
    skip_ws(&p);
    if (p.pos >= p.len || p.src[p.pos] != '{') {
        return false;
    }
    p.pos++;

    skip_ws(&p);
    if (p.pos < p.len && p.src[p.pos] == '}') {
        p.pos++;
        skip_ws(&p);
        return p.pos == p.len;
    }

    while (p.pos < p.len) {
        char *key = parse_json_string(&p);
        if (key == NULL) {
            return false;
        }
        skip_ws(&p);
        if (p.pos >= p.len || p.src[p.pos] != ':') {
            free(key);
            return false;
        }
        p.pos++;
        skip_ws(&p);

        bool ok = false;
        if (strcmp(key, "app_id") == 0) {
            free(cfg->app_id);
            cfg->app_id = parse_json_string(&p);
            ok = (cfg->app_id != NULL);
        } else if (strcmp(key, "runtime_executable") == 0) {
            free(cfg->runtime_executable);
            cfg->runtime_executable = parse_json_string(&p);
            ok = (cfg->runtime_executable != NULL);
        } else if (strcmp(key, "install_root") == 0) {
            if (p.pos + 4 <= p.len && memcmp(p.src + p.pos, "null", 4) == 0) {
                p.pos += 4;
                free(cfg->install_root);
                cfg->install_root = NULL;
                ok = true;
            } else {
                free(cfg->install_root);
                cfg->install_root = parse_json_string(&p);
                ok = (cfg->install_root != NULL);
            }
        } else if (strcmp(key, "runtime_args") == 0) {
            ok = parse_json_string_array(&p, &cfg->runtime_args);
        } else if (strcmp(key, "extra_args") == 0) {
            ok = parse_json_string_array(&p, &cfg->extra_args);
        } else {
            ok = skip_json_value(&p, 0);
        }

        free(key);
        if (!ok) {
            return false;
        }

        skip_ws(&p);
        if (p.pos >= p.len) {
            return false;
        }
        if (p.src[p.pos] == ',') {
            p.pos++;
            continue;
        }
        if (p.src[p.pos] == '}') {
            p.pos++;
            skip_ws(&p);
            return p.pos == p.len;
        }
        return false;
    }
    return false;
}

int main(int argc, char **argv) {
    char exe_path[PATH_MAX];
    char config_path[PATH_MAX];
    if (!resolve_self_executable(argc > 0 ? argv[0] : NULL, exe_path)) {
        fprintf(stderr, "luvatrix-launcher: failed to resolve launcher executable path\n");
        return 1;
    }
    if (!build_config_path(exe_path, config_path)) {
        fprintf(stderr, "luvatrix-launcher: invalid bundle path layout\n");
        return 1;
    }

    size_t json_len = 0;
    char *json_text = read_regular_file_bounded(config_path, &json_len);
    if (json_text == NULL) {
        fprintf(stderr, "luvatrix-launcher: failed to read launcher config\n");
        return 1;
    }

    LauncherConfig cfg;
    memset(&cfg, 0, sizeof(cfg));
    bool parsed = parse_launcher_config(json_text, json_len, &cfg);
    free(json_text);
    if (!parsed) {
        fprintf(stderr, "luvatrix-launcher: invalid launcher config JSON\n");
        free_config(&cfg);
        return 1;
    }

    if (!validate_app_id(cfg.app_id)) {
        fprintf(stderr, "luvatrix-launcher: invalid app_id in launcher config\n");
        free_config(&cfg);
        return 1;
    }
    if (!validate_abs_path(cfg.runtime_executable)) {
        fprintf(stderr, "luvatrix-launcher: invalid runtime_executable path\n");
        free_config(&cfg);
        return 1;
    }
    if (cfg.install_root != NULL && cfg.install_root[0] != '\0') {
        if (!validate_abs_path(cfg.install_root)) {
            fprintf(stderr, "luvatrix-launcher: invalid install_root path\n");
            free_config(&cfg);
            return 1;
        }
        (void)setenv("LUVATRIX_INSTALL_ROOT", cfg.install_root, 0);
    }

    struct stat exe_st;
    if (stat(cfg.runtime_executable, &exe_st) != 0 || !S_ISREG(exe_st.st_mode) ||
        access(cfg.runtime_executable, X_OK) != 0) {
        fprintf(stderr, "luvatrix-launcher: runtime executable not found or not executable\n");
        free_config(&cfg);
        return 127;
    }

    size_t fwd_count = 0;
    for (int i = 1; i < argc; ++i) {
        if (strncmp(argv[i], "-psn_", 5) == 0) {
            continue;
        }
        fwd_count++;
    }

    /* [runtime_executable, runtime_args..., "run-app", "--installed", app_id, extra_args..., fwd..., NULL] */
    size_t total_args = 1 + cfg.runtime_args.count + 3 + cfg.extra_args.count + fwd_count;
    char **exec_argv = (char **)calloc(total_args + 1, sizeof(char *));
    if (exec_argv == NULL) {
        fprintf(stderr, "luvatrix-launcher: out of memory\n");
        free_config(&cfg);
        return 1;
    }

    size_t idx = 0;
    exec_argv[idx++] = cfg.runtime_executable;
    for (size_t i = 0; i < cfg.runtime_args.count; ++i) {
        exec_argv[idx++] = cfg.runtime_args.items[i];
    }
    exec_argv[idx++] = (char *)"run-app";
    exec_argv[idx++] = (char *)"--installed";
    exec_argv[idx++] = cfg.app_id;
    for (size_t i = 0; i < cfg.extra_args.count; ++i) {
        exec_argv[idx++] = cfg.extra_args.items[i];
    }
    for (int i = 1; i < argc; ++i) {
        if (strncmp(argv[i], "-psn_", 5) == 0) {
            continue;
        }
        exec_argv[idx++] = argv[i];
    }
    exec_argv[idx] = NULL;

    execv(cfg.runtime_executable, exec_argv);
    fprintf(stderr, "luvatrix-launcher: execv failed: %s\n", strerror(errno));
    free(exec_argv);
    free_config(&cfg);
    return 126;
}
