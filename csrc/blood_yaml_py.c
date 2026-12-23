#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "blood_yaml_core.h"

/* ---------------- Direct-mapped ASCII key cache (4096 entries) ---------------- */

#define KEY_CACHE_SIZE 4096
#define KEY_CACHE_MASK (KEY_CACHE_SIZE - 1)
#define KEY_CACHE_MAX_LEN 64

#ifndef Py_GIL_DISABLED
typedef struct {
    PyObject *obj;
    Py_hash_t hash;
    uint32_t len;
    uint64_t sig;
    char data[KEY_CACHE_MAX_LEN];
} KeyCacheEntry;

/* GIL-protected on standard CPython builds; disabled under free-threaded builds. */
static KeyCacheEntry g_key_cache[KEY_CACHE_SIZE];

static inline uint64_t hash_key_bytes(const uint8_t *p, size_t len) {
    uint64_t h = 14695981039346656037ULL ^ (uint64_t)len;
    if (len >= 8) {
        uint64_t a, b;
        memcpy(&a, p, 8);
        memcpy(&b, p + len - 8, 8);
        h ^= a * 0x9e3779b97f4a7c15ULL;
        h = (h << 27) | (h >> 37);
        h ^= b;
        h *= 0xbf58476d1ce4e5b9ULL;
        return h ^ (h >> 31);
    }
    for (size_t i = 0; i < len; i++) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    return h;
}
#endif

static inline int is_all_ascii(const uint8_t *p, size_t len) {
    size_t i = 0;
    while (i + 8 <= len) {
        uint64_t w;
        memcpy(&w, p + i, 8);
        if (w & 0x8080808080808080ULL) return 0;
        i += 8;
    }
    while (i < len) {
        if (p[i] & 0x80u) return 0;
        i++;
    }
    return 1;
}

static inline PyObject *make_str_fast(const uint8_t *p, size_t len) {
    if (len == 0) return PyUnicode_New(0, 127);
    if (is_all_ascii(p, len)) {
        PyObject *s = PyUnicode_New((Py_ssize_t)len, 127);
        if (!s) return NULL;
        memcpy(PyUnicode_1BYTE_DATA(s), p, len);
        return s;
    }
    return PyUnicode_DecodeUTF8((const char *)p, (Py_ssize_t)len, "strict");
}

#ifndef Py_GIL_DISABLED
static inline PyObject *get_cached_ascii_key(const uint8_t *p, size_t len, Py_hash_t *out_hash) {
    uint64_t sig = hash_key_bytes(p, len);
    KeyCacheEntry *e = &g_key_cache[sig & KEY_CACHE_MASK];
    if (e->obj && e->sig == sig && e->len == (uint32_t)len && memcmp(e->data, p, len) == 0) {
        *out_hash = e->hash;
        return e->obj; /* borrowed */
    }
    if (!is_all_ascii(p, len)) return NULL;
    PyObject *s = PyUnicode_New((Py_ssize_t)len, 127);
    if (!s) return NULL;
    memcpy(PyUnicode_1BYTE_DATA(s), p, len);
    Py_hash_t h = PyObject_Hash(s);
    if (h == -1) {
        Py_DECREF(s);
        return NULL;
    }
    if (e->obj) Py_DECREF(e->obj);
    e->obj = s;
    e->hash = h;
    e->sig = sig;
    e->len = (uint32_t)len;
    memcpy(e->data, p, len);
    *out_hash = h;
    return s; /* borrowed */
}
#endif

/* ---------------- Per-thread state (pthread_key_t + fast _Thread_local cache) ---------------- */

typedef struct {
    uint32_t node_idx;
    uint8_t occupied;
    PyObject *obj; /* borrowed (owned by document tree while building) */
} AnchorSlot;

typedef struct {
    PyObject **stack;
    size_t stack_len;
    size_t stack_cap;

    AnchorSlot *anchors;
    size_t anchor_cap;
    size_t anchor_len;

    int has_error;
    char err_msg[256];
    uint64_t err_line;
    uint64_t err_col;
    uint64_t err_off;

    int entered;
} BloodYamlState;

static pthread_key_t g_tls_key;
static pthread_once_t g_tls_once = PTHREAD_ONCE_INIT;
static int g_tls_key_err = 0;
static _Thread_local BloodYamlState *t_state = NULL;

/* Immutable after module init; cleared on module free. */
static PyObject *g_yaml_decode_error = NULL;

static void state_destroy(void *ptr) {
    BloodYamlState *s = (BloodYamlState *)ptr;
    t_state = NULL;
    if (!s) return;
    free(s->stack);
    free(s->anchors);
    if (s->entered) {
        blood_thread_leave();
    }
    free(s);
}

static void init_tls_key(void) {
    g_tls_key_err = pthread_key_create(&g_tls_key, state_destroy);
}

static BloodYamlState *get_state(void) {
    BloodYamlState *s = t_state;
    if (__builtin_expect(s != NULL, 1)) {
        return s;
    }
    pthread_once(&g_tls_once, init_tls_key);
    if (g_tls_key_err != 0) {
        PyErr_SetString(PyExc_RuntimeError, "Failed to initialize blood_yaml thread-local storage");
        return NULL;
    }
    s = (BloodYamlState *)calloc(1, sizeof(BloodYamlState));
    if (!s) {
        PyErr_NoMemory();
        return NULL;
    }
    if (pthread_setspecific(g_tls_key, s) != 0) {
        free(s);
        PyErr_SetString(PyExc_RuntimeError, "Failed to register blood_yaml thread-local state");
        return NULL;
    }
    int32_t rc = blood_thread_enter();
    if (rc != 0) {
        pthread_setspecific(g_tls_key, NULL);
        free(s);
        PyErr_Format(PyExc_RuntimeError, "blood_thread_enter failed (%d)", (int)rc);
        return NULL;
    }
    s->entered = 1;
    t_state = s;
    return s;
}

static inline int ensure_stack(BloodYamlState *s, size_t need) {
    if (need <= s->stack_cap) return 0;
    size_t ncap = s->stack_cap ? s->stack_cap * 2 : 2048;
    while (ncap < need) ncap *= 2;
    PyObject **ns = (PyObject **)realloc(s->stack, ncap * sizeof(PyObject *));
    if (!ns) { PyErr_NoMemory(); return -1; }
    s->stack = ns;
    s->stack_cap = ncap;
    return 0;
}

static inline void reset_anchors(BloodYamlState *s) {
    if (s->anchor_len > 0 && s->anchors) {
        memset(s->anchors, 0, s->anchor_cap * sizeof(AnchorSlot));
        s->anchor_len = 0;
    }
}

static int grow_anchors(BloodYamlState *s) {
    size_t new_cap = s->anchor_cap ? s->anchor_cap * 2 : 64;
    AnchorSlot *nt = (AnchorSlot *)calloc(new_cap, sizeof(AnchorSlot));
    if (!nt) { PyErr_NoMemory(); return -1; }
    if (s->anchors) {
        size_t mask = new_cap - 1;
        for (size_t i = 0; i < s->anchor_cap; i++) {
            if (!s->anchors[i].occupied) continue;
            size_t slot = ((uint64_t)s->anchors[i].node_idx * 2654435761ULL) & mask;
            while (nt[slot].occupied) slot = (slot + 1) & mask;
            nt[slot] = s->anchors[i];
        }
        free(s->anchors);
    }
    s->anchors = nt;
    s->anchor_cap = new_cap;
    return 0;
}

/* ---------------- Fast YAML 1.2.2 Core Schema resolver ---------------- */

static inline int hex_nibble(uint8_t c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static PyObject *parse_yaml_int_slow(const uint8_t *p, size_t len) {
    char stack_buf[128];
    char *buf = (len + 1 <= sizeof(stack_buf)) ? stack_buf : (char *)malloc(len + 1);
    if (!buf) return PyErr_NoMemory();
    memcpy(buf, p, len);
    buf[len] = '\0';
    int base = 10;
    char *start = buf;
    if (len >= 3 && buf[0] == '0' && buf[1] == 'o') {
        base = 8;
        start = buf + 2;
    } else if (len >= 3 && buf[0] == '0' && buf[1] == 'x') {
        base = 16;
        start = buf + 2;
    }
    char *end = NULL;
    PyObject *res = PyLong_FromString(start, &end, base);
    if (buf != stack_buf) free(buf);
    return res;
}

static inline int is_decimal_float_syntax(const uint8_t *p, size_t len, size_t start) {
    size_t j = start;
    size_t int_d = 0, frac_d = 0;
    while (j < len && (uint8_t)(p[j] - '0') <= 9u) { int_d++; j++; }
    if (j < len && p[j] == '.') {
        j++;
        while (j < len && (uint8_t)(p[j] - '0') <= 9u) { frac_d++; j++; }
    }
    if (int_d == 0 && frac_d == 0) return 0;
    if (j < len && (p[j] == 'e' || p[j] == 'E')) {
        j++;
        if (j < len && (p[j] == '+' || p[j] == '-')) j++;
        size_t exp_d = 0;
        while (j < len && (uint8_t)(p[j] - '0') <= 9u) { exp_d++; j++; }
        if (exp_d == 0) return 0;
    }
    return j == len;
}

static PyObject *parse_yaml_float_checked(const uint8_t *p, size_t len, size_t start, int neg) {
    size_t rem = len - start;
    if (rem == 4 && p[start] == '.' &&
        ((p[start+1] == 'i' && p[start+2] == 'n' && p[start+3] == 'f') ||
         (p[start+1] == 'I' && p[start+2] == 'n' && p[start+3] == 'f') ||
         (p[start+1] == 'I' && p[start+2] == 'N' && p[start+3] == 'F'))) {
        return PyFloat_FromDouble(neg ? -INFINITY : INFINITY);
    }
    if (start == 0 && len == 4 && p[0] == '.' &&
        ((p[1] == 'n' && p[2] == 'a' && p[3] == 'n') ||
         (p[1] == 'N' && p[2] == 'a' && p[3] == 'N') ||
         (p[1] == 'N' && p[2] == 'A' && p[3] == 'N'))) {
        return PyFloat_FromDouble(NAN);
    }
    if (!is_decimal_float_syntax(p, len, start)) return NULL;
    char stack_buf[64];
    char *buf = (len + 1 <= sizeof(stack_buf)) ? stack_buf : (char *)malloc(len + 1);
    if (!buf) return PyErr_NoMemory();
    memcpy(buf, p, len);
    buf[len] = '\0';
    double v = PyOS_string_to_double(buf, NULL, NULL);
    if (buf != stack_buf) free(buf);
    if (v == -1.0 && PyErr_Occurred()) return NULL;
    return PyFloat_FromDouble(v);
}

static PyObject *resolve_plain_scalar(const uint8_t *p, size_t len) {
    if (len == 0) {
        Py_INCREF(Py_None);
        return Py_None;
    }
    uint8_t b0 = p[0];
    if (len == 1) {
        if (b0 == '~') {
            Py_INCREF(Py_None);
            return Py_None;
        }
        if ((uint8_t)(b0 - '0') <= 9u) {
            return PyLong_FromLong((long)(b0 - '0'));
        }
        return make_str_fast(p, 1);
    }
    switch (b0) {
    case 't':
        if (len == 4 && memcmp(p, "true", 4) == 0) { Py_INCREF(Py_True); return Py_True; }
        return make_str_fast(p, len);
    case 'T':
        if (len == 4 && (memcmp(p, "True", 4) == 0 || memcmp(p, "TRUE", 4) == 0)) {
            Py_INCREF(Py_True); return Py_True;
        }
        return make_str_fast(p, len);
    case 'f':
        if (len == 5 && memcmp(p, "false", 5) == 0) { Py_INCREF(Py_False); return Py_False; }
        return make_str_fast(p, len);
    case 'F':
        if (len == 5 && (memcmp(p, "False", 5) == 0 || memcmp(p, "FALSE", 5) == 0)) {
            Py_INCREF(Py_False); return Py_False;
        }
        return make_str_fast(p, len);
    case 'n':
        if (len == 4 && memcmp(p, "null", 4) == 0) { Py_INCREF(Py_None); return Py_None; }
        return make_str_fast(p, len);
    case 'N':
        if (len == 4 && (memcmp(p, "Null", 4) == 0 || memcmp(p, "NULL", 4) == 0)) {
            Py_INCREF(Py_None); return Py_None;
        }
        return make_str_fast(p, len);
    case '.': {
        PyObject *f = parse_yaml_float_checked(p, len, 0, 0);
        if (f) return f;
        if (PyErr_Occurred()) return NULL;
        return make_str_fast(p, len);
    }
    case '+':
    case '-':
    case '0': case '1': case '2': case '3': case '4':
    case '5': case '6': case '7': case '8': case '9': {
        size_t i = 0;
        int neg = 0;
        if (b0 == '-') { neg = 1; i = 1; }
        else if (b0 == '+') { i = 1; }
        if (i == len) return make_str_fast(p, len);

        /* Octal / hex (unsigned only per YAML 1.2.2 Core Schema) */
        if (i == 0 && len >= 3 && b0 == '0' && (p[1] == 'o' || p[1] == 'x')) {
            int is_oct = (p[1] == 'o');
            uint64_t acc = 0;
            int ok = 1, overflow = 0;
            for (size_t j = 2; j < len; j++) {
                int d = hex_nibble(p[j]);
                if (d < 0 || (is_oct ? d > 7 : d > 15)) { ok = 0; break; }
                if (acc > (is_oct ? (UINT64_MAX >> 3) : (UINT64_MAX >> 4))) { overflow = 1; }
                else { acc = (acc << (is_oct ? 3 : 4)) | (uint64_t)d; }
            }
            if (ok) {
                return overflow ? parse_yaml_int_slow(p, len)
                                : PyLong_FromUnsignedLongLong((unsigned long long)acc);
            }
            return make_str_fast(p, len);
        }

        /* Decimal integer fast path */
        uint64_t acc = 0;
        int overflow = 0;
        size_t j = i;
        while (j < len) {
            uint8_t d = (uint8_t)(p[j] - '0');
            if (d > 9u) break;
            if (acc > 1844674407370955161ULL || (acc == 1844674407370955161ULL && d > 5u)) {
                overflow = 1;
            } else {
                acc = acc * 10ULL + d;
            }
            j++;
        }
        if (j == len) {
            if (overflow) return parse_yaml_int_slow(p, len);
            if (neg) {
                if (acc <= 9223372036854775807ULL) return PyLong_FromLongLong(-(long long)acc);
                if (acc == 9223372036854775808ULL) return PyLong_FromLongLong(INT64_MIN);
                return parse_yaml_int_slow(p, len);
            }
            return PyLong_FromUnsignedLongLong((unsigned long long)acc);
        }

        /* Might be a decimal/scientific float or .inf */
        if (p[j] == '.' || p[j] == 'e' || p[j] == 'E') {
            PyObject *f = parse_yaml_float_checked(p, len, i, neg);
            if (f) return f;
            if (PyErr_Occurred()) return NULL;
        }
        return make_str_fast(p, len);
    }
    default:
        return make_str_fast(p, len);
    }
}

static inline int plain_scalar_must_be_str(const uint8_t *p, size_t len) {
    if (len == 0) return 0;
    uint8_t b0 = p[0];
    if (b0 >= 'a' && b0 <= 'z') {
        return !(b0 == 't' && len == 4) && !(b0 == 'f' && len == 5) && !(b0 == 'n' && len == 4);
    }
    if (b0 >= 'A' && b0 <= 'Z') {
        return !(b0 == 'T' && len == 4) && !(b0 == 'F' && len == 5) && !(b0 == 'N' && len == 4);
    }
    if (b0 == '_' || b0 == '/' || b0 == '@' || b0 == ':') return 1;
    return 0;
}

/* ---------------- Callbacks invoked by Blood (PyBridge) ---------------- */

void by_reset(void) {
    BloodYamlState *s = t_state;
    if (!s) return;
    s->has_error = 0;
    s->stack_len = 0;
    reset_anchors(s);
}

void by_anchor_reset(void) {
    BloodYamlState *s = t_state;
    if (!s) return;
    reset_anchors(s);
}

uint64_t by_null(void) {
    Py_INCREF(Py_None);
    return (uint64_t)(uintptr_t)Py_None;
}

uint64_t by_bool(uint8_t v) {
    PyObject *o = v ? Py_True : Py_False;
    Py_INCREF(o);
    return (uint64_t)(uintptr_t)o;
}

uint64_t by_i64(int64_t v) {
    return (uint64_t)(uintptr_t)PyLong_FromLongLong((long long)v);
}

uint64_t by_u64(uint64_t v) {
    return (uint64_t)(uintptr_t)PyLong_FromUnsignedLongLong((unsigned long long)v);
}

uint64_t by_f64(double v) {
    return (uint64_t)(uintptr_t)PyFloat_FromDouble(v);
}

uint64_t by_str(const uint8_t *p, size_t len) {
    return (uint64_t)(uintptr_t)make_str_fast(p, len);
}

uint64_t by_scalar_plain(const uint8_t *p, size_t len) {
    return (uint64_t)(uintptr_t)resolve_plain_scalar(p, len);
}

uint64_t by_scalar_tagged_int(const uint8_t *p, size_t len) {
    PyObject *o = parse_yaml_int_slow(p, len);
    if (!o) {
        PyErr_Clear();
        return (uint64_t)(uintptr_t)make_str_fast(p, len);
    }
    return (uint64_t)(uintptr_t)o;
}

uint64_t by_scalar_tagged_float(const uint8_t *p, size_t len) {
    size_t start = 0;
    int neg = 0;
    if (len > 0 && p[0] == '-') { neg = 1; start = 1; }
    else if (len > 0 && p[0] == '+') { start = 1; }
    PyObject *f = parse_yaml_float_checked(p, len, start, neg);
    if (f) return (uint64_t)(uintptr_t)f;
    if (PyErr_Occurred()) return 0;
    return (uint64_t)(uintptr_t)make_str_fast(p, len);
}

uint64_t by_dict_new(uint64_t pair_count) {
    PyObject *d = (pair_count > 0)
        ? _PyDict_NewPresized((Py_ssize_t)pair_count)
        : PyDict_New();
    return (uint64_t)(uintptr_t)d;
}

int32_t by_dict_set_str_key(uint64_t dict_u, const uint8_t *p, size_t len, uint64_t val_u) {
    PyObject *d = (PyObject *)(uintptr_t)dict_u;
    PyObject *v = (PyObject *)(uintptr_t)val_u;
#ifndef Py_GIL_DISABLED
    if (len > 0 && len <= KEY_CACHE_MAX_LEN) {
        Py_hash_t h = 0;
        PyObject *k = get_cached_ascii_key(p, len, &h);
        if (k) {
#if PY_VERSION_HEX < 0x030D0000
            int rc = _PyDict_SetItem_KnownHash(d, k, v, h);
#else
            (void)h;
            int rc = PyDict_SetItem(d, k, v);
#endif
            if (rc == 0) Py_DECREF(v); /* dict took its own ref */
            return rc;
        }
        if (PyErr_Occurred()) return -1;
    }
#endif
    PyObject *k = make_str_fast(p, len);
    if (!k) return -1;
    int rc = PyDict_SetItem(d, k, v);
    Py_DECREF(k);
    if (rc == 0) Py_DECREF(v);
    return rc;
}

int32_t by_dict_set_plain_key(uint64_t dict_u, const uint8_t *p, size_t len, uint64_t val_u) {
    if (plain_scalar_must_be_str(p, len)) {
        return by_dict_set_str_key(dict_u, p, len, val_u);
    }
    PyObject *k = resolve_plain_scalar(p, len);
    if (!k) return -1;
    PyObject *d = (PyObject *)(uintptr_t)dict_u;
    PyObject *v = (PyObject *)(uintptr_t)val_u;
    int rc = PyDict_SetItem(d, k, v);
    Py_DECREF(k);
    if (rc == 0) Py_DECREF(v);
    return rc;
}

int32_t by_dict_set_obj_key(uint64_t dict_u, uint64_t key_u, uint64_t val_u) {
    PyObject *d = (PyObject *)(uintptr_t)dict_u;
    PyObject *k = (PyObject *)(uintptr_t)key_u;
    PyObject *v = (PyObject *)(uintptr_t)val_u;
    int rc = PyDict_SetItem(d, k, v);
    if (rc == 0) {
        Py_DECREF(k);
        Py_DECREF(v);
    }
    return rc;
}

uint64_t by_stack_mark(void) {
    return (uint64_t)t_state->stack_len;
}

int32_t by_stack_push(uint64_t val_u) {
    BloodYamlState *s = t_state;
    if (ensure_stack(s, s->stack_len + 1) != 0) return -1;
    s->stack[s->stack_len++] = (PyObject *)(uintptr_t)val_u;
    return 0;
}

int32_t by_stack_push_plain(const uint8_t *p, size_t len) {
    BloodYamlState *s = t_state;
    PyObject *o = resolve_plain_scalar(p, len);
    if (!o) return -1;
    if (ensure_stack(s, s->stack_len + 1) != 0) { Py_DECREF(o); return -1; }
    s->stack[s->stack_len++] = o;
    return 0;
}

int32_t by_stack_push_str(const uint8_t *p, size_t len) {
    BloodYamlState *s = t_state;
    PyObject *o = make_str_fast(p, len);
    if (!o) return -1;
    if (ensure_stack(s, s->stack_len + 1) != 0) { Py_DECREF(o); return -1; }
    s->stack[s->stack_len++] = o;
    return 0;
}

uint64_t by_stack_finish_list(uint64_t mark_u) {
    BloodYamlState *s = t_state;
    size_t mark = (size_t)mark_u;
    size_t count = s->stack_len - mark;
    PyObject *list = PyList_New((Py_ssize_t)count);
    if (!list) {
        while (s->stack_len > mark) Py_DECREF(s->stack[--s->stack_len]);
        return 0;
    }
    for (size_t i = 0; i < count; i++) {
        PyList_SET_ITEM(list, (Py_ssize_t)i, s->stack[mark + i]);
    }
    s->stack_len = mark;
    return (uint64_t)(uintptr_t)list;
}

void by_stack_unwind(uint64_t mark_u) {
    BloodYamlState *s = t_state;
    size_t mark = (size_t)mark_u;
    while (s->stack_len > mark) {
        Py_DECREF(s->stack[--s->stack_len]);
    }
}

void by_decref(uint64_t obj_u) {
    Py_XDECREF((PyObject *)(uintptr_t)obj_u);
}

int32_t by_anchor_put(uint32_t node_idx, uint64_t obj_u) {
    BloodYamlState *s = t_state;
    if (!s->anchors || (s->anchor_len + 1) * 2 >= s->anchor_cap) {
        if (grow_anchors(s) != 0) return -1;
    }
    size_t mask = s->anchor_cap - 1;
    size_t slot = ((uint64_t)node_idx * 2654435761ULL) & mask;
    while (s->anchors[slot].occupied && s->anchors[slot].node_idx != node_idx) {
        slot = (slot + 1) & mask;
    }
    if (!s->anchors[slot].occupied) s->anchor_len++;
    s->anchors[slot].node_idx = node_idx;
    s->anchors[slot].occupied = 1;
    s->anchors[slot].obj = (PyObject *)(uintptr_t)obj_u;
    return 0;
}

uint64_t by_anchor_get(uint32_t node_idx) {
    BloodYamlState *s = t_state;
    if (!s->anchors || s->anchor_len == 0) return 0;
    size_t mask = s->anchor_cap - 1;
    size_t slot = ((uint64_t)node_idx * 2654435761ULL) & mask;
    while (s->anchors[slot].occupied) {
        if (s->anchors[slot].node_idx == node_idx) {
            PyObject *o = s->anchors[slot].obj;
            Py_INCREF(o);
            return (uint64_t)(uintptr_t)o;
        }
        slot = (slot + 1) & mask;
    }
    return 0;
}

void by_set_error(const uint8_t *msg, size_t len, uint64_t line, uint64_t col, uint64_t offset) {
    BloodYamlState *s = t_state;
    if (!s) return;
    size_t n = len < sizeof(s->err_msg) - 1 ? len : sizeof(s->err_msg) - 1;
    memcpy(s->err_msg, msg, n);
    s->err_msg[n] = '\0';
    s->err_line = line;
    s->err_col = col;
    s->err_off = offset;
    s->has_error = 1;
}

/* ---------------- Dumps callbacks ---------------- */

uint32_t by_obj_inspect(uint64_t obj_u, uint64_t *info, size_t info_len) {
    (void)info_len;
    PyObject *obj = (PyObject *)(uintptr_t)obj_u;
    if (obj == Py_None) return 0;
    if (obj == Py_False) return 1;
    if (obj == Py_True) return 2;
    if (PyLong_CheckExact(obj)) {
        int overflow = 0;
        long long iv = PyLong_AsLongLongAndOverflow(obj, &overflow);
        if (!overflow) { info[0] = (uint64_t)(int64_t)iv; return 3; }
        unsigned long long uv = PyLong_AsUnsignedLongLong(obj);
        if (!PyErr_Occurred()) { info[0] = (uint64_t)uv; return 4; }
        PyErr_Clear();
        PyObject *s = PyObject_Str(obj);
        if (!s) return 11;
        info[0] = (uint64_t)PyUnicode_GET_LENGTH(s);
        Py_DECREF(s);
        return 5;
    }
    if (PyFloat_CheckExact(obj)) {
        double fv = PyFloat_AS_DOUBLE(obj);
        uint64_t bits;
        memcpy(&bits, &fv, 8);
        info[0] = bits;
        return 6;
    }
    if (PyUnicode_CheckExact(obj)) { info[0] = (uint64_t)PyUnicode_GET_LENGTH(obj); return 7; }
    if (PyList_CheckExact(obj)) { info[0] = (uint64_t)PyList_GET_SIZE(obj); return 8; }
    if (PyDict_CheckExact(obj)) { info[0] = (uint64_t)PyDict_GET_SIZE(obj); return 9; }
    if (PyTuple_CheckExact(obj)) { info[0] = (uint64_t)PyTuple_GET_SIZE(obj); return 10; }
    return 11;
}

int64_t by_obj_str_copy(uint64_t obj_u, uint8_t *dst, size_t dst_cap) {
    PyObject *s = (PyObject *)(uintptr_t)obj_u;
    if (PyUnicode_IS_COMPACT_ASCII(s)) {
        size_t len = (size_t)PyUnicode_GET_LENGTH(s);
        if (len > dst_cap) return -1;
        memcpy(dst, PyUnicode_1BYTE_DATA(s), len);
        return (int64_t)len;
    }
    Py_ssize_t sz = 0;
    const char *utf8 = PyUnicode_AsUTF8AndSize(s, &sz);
    if (!utf8 || (size_t)sz > dst_cap) return -1;
    memcpy(dst, utf8, (size_t)sz);
    return (int64_t)sz;
}

int64_t by_obj_bigint_copy(uint64_t obj_u, uint8_t *dst, size_t dst_cap) {
    PyObject *s = PyObject_Str((PyObject *)(uintptr_t)obj_u);
    if (!s) return -1;
    Py_ssize_t sz = 0;
    const char *cs = PyUnicode_AsUTF8AndSize(s, &sz);
    if (!cs || (size_t)sz > dst_cap) { Py_DECREF(s); return -1; }
    memcpy(dst, cs, (size_t)sz);
    Py_DECREF(s);
    return (int64_t)sz;
}

uint64_t by_obj_list_item(uint64_t obj_u, uint64_t idx) {
    PyObject *o = (PyObject *)(uintptr_t)obj_u;
    if (PyList_CheckExact(o)) return (uint64_t)(uintptr_t)PyList_GET_ITEM(o, (Py_ssize_t)idx);
    return (uint64_t)(uintptr_t)PyTuple_GET_ITEM(o, (Py_ssize_t)idx);
}

int32_t by_obj_dict_next(uint64_t dict_u, int64_t *pos_p, size_t pos_len, uint64_t *kv, size_t kv_len) {
    (void)pos_len; (void)kv_len;
    PyObject *k = NULL, *v = NULL;
    Py_ssize_t p = (Py_ssize_t)(*pos_p);
    int r = PyDict_Next((PyObject *)(uintptr_t)dict_u, &p, &k, &v);
    *pos_p = (int64_t)p;
    if (r) {
        kv[0] = (uint64_t)(uintptr_t)k;
        kv[1] = (uint64_t)(uintptr_t)v;
        return 1;
    }
    return 0;
}

uint64_t by_make_bytes(const uint8_t *p, size_t len) {
    return (uint64_t)(uintptr_t)PyBytes_FromStringAndSize((const char *)p, (Py_ssize_t)len);
}

void by_set_type_error(uint64_t obj_u) {
    PyObject *obj = (PyObject *)(uintptr_t)obj_u;
    PyErr_Format(PyExc_TypeError, "Type is not YAML serializable: %s", Py_TYPE(obj)->tp_name);
}

/* ---------------- Python module functions ---------------- */

static PyObject *loads_impl(PyObject *arg, int multi) {
    BloodYamlState *s = get_state();
    if (!s) return NULL;

    const uint8_t *data = NULL;
    size_t len = 0;
    Py_buffer view;
    int got_buf = 0;

    if (PyBytes_CheckExact(arg)) {
        data = (const uint8_t *)PyBytes_AS_STRING(arg);
        len = (size_t)PyBytes_GET_SIZE(arg);
    } else if (PyUnicode_Check(arg)) {
        Py_ssize_t sz = 0;
        const char *utf8 = PyUnicode_AsUTF8AndSize(arg, &sz);
        if (!utf8) return NULL;
        data = (const uint8_t *)utf8;
        len = (size_t)sz;
    } else if (PyObject_GetBuffer(arg, &view, PyBUF_SIMPLE) == 0) {
        data = (const uint8_t *)view.buf;
        len = (size_t)view.len;
        got_buf = 1;
    } else {
        PyErr_SetString(PyExc_TypeError, "Input must be bytes, bytearray, memoryview, or str");
        return NULL;
    }

    uint64_t res_u = multi ? blood_yaml_loads_all(data, len) : blood_yaml_loads(data, len);
    if (got_buf) PyBuffer_Release(&view);

    if (res_u == 0) {
        if (!PyErr_Occurred()) {
            int32_t trap = blood_last_trap_code();
            if (trap != 0) {
                PyErr_Format(PyExc_RuntimeError, "Blood runtime trap (%d): %s",
                             trap, blood_last_trap_msg());
            } else if (s->has_error) {
                if (s->err_line > 0) {
                    PyErr_Format(g_yaml_decode_error, "%s (line %llu, col %llu, byte %llu)",
                                 s->err_msg,
                                 (unsigned long long)s->err_line,
                                 (unsigned long long)s->err_col,
                                 (unsigned long long)s->err_off);
                } else {
                    PyErr_Format(g_yaml_decode_error, "%s", s->err_msg);
                }
            } else {
                PyErr_SetString(g_yaml_decode_error, "Failed to parse YAML");
            }
        }
        return NULL;
    }
    return (PyObject *)(uintptr_t)res_u;
}

static PyObject *py_loads(PyObject *self, PyObject *arg) {
    (void)self;
    return loads_impl(arg, 0);
}

static PyObject *py_loads_all(PyObject *self, PyObject *arg) {
    (void)self;
    return loads_impl(arg, 1);
}

static PyObject *py_dumps(PyObject *self, PyObject *arg) {
    (void)self;
    BloodYamlState *s = get_state();
    if (!s) return NULL;
    s->has_error = 0;
    uint64_t res_u = blood_yaml_dumps((uint64_t)(uintptr_t)arg);
    if (res_u == 0) {
        if (!PyErr_Occurred()) {
            int32_t trap = blood_last_trap_code();
            if (trap != 0) {
                PyErr_Format(PyExc_RuntimeError, "Blood runtime trap (%d): %s",
                             trap, blood_last_trap_msg());
            } else if (s->has_error) {
                PyErr_Format(PyExc_ValueError, "%s", s->err_msg);
            } else {
                PyErr_SetString(PyExc_ValueError, "Failed to serialize YAML");
            }
        }
        return NULL;
    }
    return (PyObject *)(uintptr_t)res_u;
}

static void blood_yaml_free(void *module) {
    (void)module;
#ifndef Py_GIL_DISABLED
    for (size_t i = 0; i < KEY_CACHE_SIZE; i++) {
        Py_CLEAR(g_key_cache[i].obj);
    }
#endif
    Py_CLEAR(g_yaml_decode_error);
}

static PyMethodDef BloodYamlMethods[] = {
    {"loads", py_loads, METH_O, "Parse a single YAML 1.2.2 document (bytes, bytearray, memoryview, or str)."},
    {"loads_all", py_loads_all, METH_O, "Parse a multi-document YAML 1.2.2 stream into a list of Python objects."},
    {"dumps", py_dumps, METH_O, "Serialize Python objects to YAML 1.2.2 UTF-8 bytes."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef blood_yaml_module = {
    PyModuleDef_HEAD_INIT,
    "blood_yaml._blood_yaml",
    "Fast YAML 1.2.2 Core Schema parser and serializer powered by Blood.",
    -1,
    BloodYamlMethods,
    NULL,
    NULL,
    NULL,
    blood_yaml_free
};

PyMODINIT_FUNC PyInit__blood_yaml(void) {
    PyObject *m = PyModule_Create(&blood_yaml_module);
    if (!m) return NULL;

#ifdef Py_GIL_DISABLED
    if (PyUnstable_Module_SetGIL(m, Py_MOD_GIL_NOT_USED) < 0) {
        Py_DECREF(m);
        return NULL;
    }
#endif

    if (!g_yaml_decode_error) {
        g_yaml_decode_error = PyErr_NewExceptionWithDoc(
            "blood_yaml.YAMLDecodeError",
            "Raised when YAML input cannot be parsed.",
            PyExc_ValueError,
            NULL
        );
        if (!g_yaml_decode_error) {
            Py_DECREF(m);
            return NULL;
        }
    }
    if (PyModule_AddObjectRef(m, "YAMLDecodeError", g_yaml_decode_error) < 0) {
        Py_DECREF(m);
        return NULL;
    }
    return m;
}
