# `blood-yaml` Benchmark Report

**Summary:** The hardened, portable `-O3 -fPIC` CPython wheel (`blood_yaml-0.1.0-cp312-cp312-macosx_15_0_arm64.whl`, 365 KiB) wrapping Blood's `yaml` package (`yaml.Doc` flat 16-byte preorder tape + SIMD `u8x32` scanning) parses realistic YAML **27.6x-34.4x faster** than `PyYAML (CSafeLoader)` and `msgspec.yaml`, **254x-314x faster** than `PyYAML (SafeLoader)`, and **400x-478x faster** than `ruamel.yaml (safe)`, sustaining **236.9-270.4 MiB/s** end-to-end into Python objects. With Python's cyclic GC enabled on a 1.32 MiB OpenAPI spec, `blood_yaml` completed in **5.404 ms** vs **351.961 ms** for `PyYAML (CSafeLoader)` (**65.1x**). Serialization (`dumps`) is **40.4x-43.2x faster** than `PyYAML (CSafeDumper)` and **45.9x-47.8x faster** than `msgspec.yaml.encode`.

---

## Environment

- **CPU / OS:** Apple M4 Pro, macOS arm64
- **Blood:** `0.0.19 (#54f5e63e, store vintage #c0ae8ad1)` with `yaml 0.1.0 (2d107f137191)`
- **C toolchain:** Apple clang 21.0.0 (`-O3 -fPIC`, no `-march=native`)
- **Python:** CPython 3.12.13 (fresh venv, installed wheel) and CPython 3.14.4 (fresh venv, installed wheel)
- **Competitors:** `PyYAML 6.0.5` (`__with_libyaml__ == True`), `msgspec 0.23.0` (`msgspec.yaml`), `ruamel.yaml 0.19.1` (`typ="safe"`)
- **Units:** Binary **MiB/s** (`bytes / 1,048,576 / seconds`) used consistently across all tables.

Note on `msgspec.yaml`: `msgspec/yaml.py` delegates to PyYAML (`_import_pyyaml`), which is why its parse and dump times track `PyYAML (CSafeLoader)` / `CSafeDumper` closely.

---

## Benchmark Corpora (`bench/data/`)

Generated deterministically by `bench/generate_data.py`:

| File | Size | Nodes (tape) | Profile |
| --- | ---: | ---: | --- |
| `small_gha.yaml` | 6,710 B (6.6 KiB) | 556 | GitHub Actions workflow, matrix, multiline `run: \|`, anchor/alias |
| `medium_k8s.yaml` | 94,810 B (92.6 KiB) | 6,582 | Kubernetes `List` of 36 Deployments with anchors/aliases |
| `medium_scalars.yaml` | 118,230 B (115.5 KiB) | 7,926 | 240 records: ints, neg, hex, `0o` oct, floats, sci, bools, nulls, `~`, UTF-8, `>` / `\|` |
| `large_openapi.yaml` | 1,388,464 B (1.32 MiB) | 100,821 | OpenAPI 3.0.3 spec, 460 paths, deeply nested schemas, enums, anchors/aliases |
| `large_k8s.yaml` | 1,260,885 B (1.20 MiB) | 87,390 | Kubernetes `List` of 480 Deployments with anchors/aliases |

---

## Phase 1: Native Blood `yaml` Ceiling

Measured with `bench_native/main.blood` using `std.time.Timer`, reusing `ParseScratch` and `Doc` (best of N runs; 200 / 40 / 40 / 10 / 10 iters for parse, capped at 5 for emit):

### `--release --lto=thin` (used for the C-extension)

| Corpus | `parse_view` | `parse_view + walk` | `parse_owned` | `emit_with_src` |
| --- | ---: | ---: | ---: | ---: |
| `small_gha.yaml` | 0.0135 ms (**474 MiB/s**) | 0.0162 ms (396 MiB/s) | 0.0136 ms (470 MiB/s) | 0.0183 ms (350 MiB/s) |
| `medium_k8s.yaml` | 0.1616 ms (**560 MiB/s**) | 0.1951 ms (463 MiB/s) | 0.1643 ms (550 MiB/s) | 0.2126 ms (425 MiB/s) |
| `medium_scalars.yaml` | 0.2797 ms (**403 MiB/s**) | 0.3194 ms (353 MiB/s) | 0.3275 ms (344 MiB/s) | 0.4319 ms (261 MiB/s) |
| `large_openapi.yaml` | 2.5798 ms (**513 MiB/s**) | 3.0479 ms (434 MiB/s) | 2.5695 ms (515 MiB/s) | 3.1942 ms (415 MiB/s) |
| `large_k8s.yaml` | 2.1383 ms (**562 MiB/s**) | 2.5273 ms (476 MiB/s) | 2.1806 ms (551 MiB/s) | 2.8494 ms (422 MiB/s) |

### `--release` (without ThinLTO) comparison

| Corpus | `parse_view` (`--release`) | `parse_view` (`--lto=thin`) | Gain |
| --- | ---: | ---: | ---: |
| `small_gha.yaml` | 0.0143 ms (446 MiB/s) | 0.0135 ms (474 MiB/s) | +6.2% |
| `medium_k8s.yaml` | 0.1641 ms (551 MiB/s) | 0.1616 ms (560 MiB/s) | +1.5% |
| `medium_scalars.yaml` | 0.2828 ms (399 MiB/s) | 0.2797 ms (403 MiB/s) | +1.1% |
| `large_openapi.yaml` | 2.6333 ms (503 MiB/s) | 2.5798 ms (513 MiB/s) | +2.1% |
| `large_k8s.yaml` | 2.5155 ms (478 MiB/s) | 2.1383 ms (562 MiB/s) | **+17.6%** |

---

## Phase 2: Post-Hardening Wheel Architecture

- **Artifact:** `blood_yaml/_blood_yaml.cpython-312-darwin.so` (365 KiB, single self-contained `.so`, no `libyaml` or external runtime deps).
- **Build:** `blood build blood_yaml --release --lto=thin --emit staticlib --emit-header include/blood_yaml_core.h -o build/libblood_yaml_core.a` linked with `csrc/blood_yaml_py.c` compiled with `-O3 -fPIC` (no `-march=native`).
- **Thread safety:** Per-thread stack, anchor table, and error buffers live in a `pthread_key_t`-backed struct with a fast `_Thread_local` pointer and a destructor that frees buffers and calls `blood_thread_leave()` on thread exit. `blood_thread_enter()` runs lazily once per OS thread on every C entry point (`loads`, `loads_all`, `dumps`). Shared ASCII key cache is GIL-protected on standard builds (cleared in `m_free`) and disabled under `Py_GIL_DISABLED`.
- **CPython 3.10-3.14 compatibility:** Uses `PyList_SET_ITEM` / `PyList_GET_ITEM`, `PyModule_AddObjectRef`, and `PyDict_SetItem` on Python 3.13+ (keeping `_PyDict_SetItem_KnownHash` only on Python < 3.13).
- **Correctness (`tests/test_blood_yaml.py`, ALL PASS on Python 3.12 and 3.14 installed wheels):**
  - API surface (`__version__ == "0.1.0"`, `__all__`, `YAMLDecodeError(ValueError)`, direct zero-wrapper C re-exports).
  - Exact deep equality with both `PyYAML (CSafeLoader)` and `ruamel.yaml (safe)` on `medium_k8s.yaml`, `large_k8s.yaml`, and `large_openapi.yaml` (`bytes` and `str`).
  - Exact deep equality with `ruamel.yaml (safe)` on `small_gha.yaml` and `medium_scalars.yaml`, plus YAML 1.1 vs 1.2.2 divergence checks (`on:` and `0o001`).
  - 47 scalar/syntax edge cases, anchors/aliases with `is` identity, `bytearray`/`memoryview`, `loads_all` multi-document streams (including empty documents and per-document anchor isolation), `load(fp)` / `dump(obj, fp)`, malformed input `YAMLDecodeError` checks, `dumps` round-trips through `blood_yaml` and `PyYAML`.
  - 200x repeated parse stress test, 8-thread `ThreadPoolExecutor` stress test (240 concurrent `loads`/`loads_all`/`dumps`/error tasks), and 32 short-lived thread teardown test.

---

## Phase 3: Installed-Wheel Head-to-Head Benchmark (`bench/run_bench.py`)

### Parse (`bytes -> Python objects`, warmup + GC paused per trial)

| Corpus | Library | Median (ms/op) | Best (ms/op) | Median MiB/s | Best MiB/s | Ratio vs `blood_yaml` |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `small_gha.yaml` (6.6 KiB) | **`blood_yaml`** | **0.026** | **0.025** | **246.54** | **253.19** | 1.0x |
| | `msgspec.yaml` | 0.886 | 0.875 | 7.22 | 7.32 | 34.1x slower |
| | `PyYAML (CSafeLoader)` | 0.886 | 0.878 | 7.22 | 7.28 | 34.1x slower |
| | `PyYAML (SafeLoader)` | 8.138 | 8.079 | 0.79 | 0.79 | 313.5x slower |
| | `ruamel.yaml (safe)` | 12.400 | 12.106 | 0.52 | 0.53 | 477.7x slower |
| `medium_k8s.yaml` (92.6 KiB) | **`blood_yaml`** | **0.334** | **0.331** | **270.43** | **272.82** | 1.0x |
| | `PyYAML (CSafeLoader)` | 11.070 | 10.914 | 8.17 | 8.28 | 33.1x slower |
| | `msgspec.yaml` | 11.151 | 10.889 | 8.11 | 8.30 | 33.4x slower |
| | `PyYAML (SafeLoader)` | 98.781 | 98.327 | 0.92 | 0.92 | 295.4x slower |
| | `ruamel.yaml (safe)` | 146.276 | 145.309 | 0.62 | 0.62 | 437.5x slower |
| `medium_scalars.yaml` (115.5 KiB) | **`blood_yaml`** | **0.469** | **0.462** | **240.48** | **243.79** | 1.0x |
| | `msgspec.yaml` | 12.848 | 12.796 | 8.78 | 8.81 | 27.4x slower |
| | `PyYAML (CSafeLoader)` | 12.918 | 12.671 | 8.73 | 8.90 | 27.6x slower |
| | `PyYAML (SafeLoader)` | 119.199 | 115.393 | 0.95 | 0.98 | 254.2x slower |
| | `ruamel.yaml (safe)` | 187.679 | 178.642 | 0.60 | 0.63 | 400.3x slower |
| `large_openapi.yaml` (1.32 MiB) | **`blood_yaml`** | **5.590** | **5.475** | **236.88** | **241.85** | 1.0x |
| | `PyYAML (CSafeLoader)` | 171.877 | 169.922 | 7.70 | 7.79 | 30.7x slower |
| | `msgspec.yaml` | 174.039 | 172.037 | 7.61 | 7.70 | 31.1x slower |
| | `PyYAML (SafeLoader)` | 1,539.768 | 1,537.001 | 0.86 | 0.86 | 275.4x slower |
| | `ruamel.yaml (safe)` | 2,252.452 | 2,227.674 | 0.59 | 0.59 | 402.9x slower |
| `large_k8s.yaml` (1.20 MiB) | **`blood_yaml`** | **4.491** | **4.411** | **267.77** | **272.61** | 1.0x |
| | `msgspec.yaml` | 153.281 | 152.349 | 7.84 | 7.89 | 34.1x slower |
| | `PyYAML (CSafeLoader)` | 154.323 | 153.649 | 7.79 | 7.83 | 34.4x slower |
| | `PyYAML (SafeLoader)` | 1,346.951 | 1,308.019 | 0.89 | 0.92 | 299.9x slower |
| | `ruamel.yaml (safe)` | 1,943.071 | 1,935.402 | 0.62 | 0.62 | 432.7x slower |

### Dump (`Python objects -> UTF-8 YAML bytes`)

| Corpus | Library | Median (ms/op) | Best (ms/op) | Median MiB/s | Output Size |
| --- | --- | ---: | ---: | ---: | ---: |
| `small_gha.yaml` | **`blood_yaml.dumps`** | **0.021** | **0.020** | **305.88** | 7,536 B |
| | `PyYAML (CSafeDumper)` | 0.844 | 0.832 | 7.58 | 6,734 B |
| | `msgspec.yaml.encode` | 0.960 | 0.954 | 6.66 | 7,434 B |
| | `PyYAML (SafeDumper)` | 4.034 | 3.901 | 1.59 | 6,734 B |
| `medium_k8s.yaml` | **`blood_yaml.dumps`** | **0.232** | **0.219** | **390.15** | 101,622 B |
| | `PyYAML (CSafeDumper)` | 10.010 | 9.942 | 9.03 | 83,552 B |
| | `msgspec.yaml.encode` | 11.076 | 10.924 | 8.16 | 89,514 B |
| | `PyYAML (SafeDumper)` | 46.333 | 45.013 | 1.95 | 83,552 B |

### Sanity Checks (Worst-Case & Default GC)

| Scenario | `blood_yaml` | `PyYAML (CSafeLoader)` | `msgspec.yaml` | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `large_openapi.yaml` (**GC ON**, median of 7 / 5) | **5.404 ms** (245.0 MiB/s) | 351.961 ms (3.8 MiB/s) | - | **65.1x** |
| 20,000 unique keys (588,889 B, **0% key cache hit**) | **2.308 ms** (243.3 MiB/s) | 58.927 ms (9.5 MiB/s) | 59.038 ms (9.5 MiB/s) | **25.5x / 25.6x** |

---

## Known Limitations & Next Steps

1. **Optional YAML 1.1 compatibility:** Pure YAML 1.2.2 Core Schema matches `ruamel.yaml` cleanly, while `PyYAML` defaults to YAML 1.1 (`yes`/`no`/`on`/`off` booleans, `<<: *defaults` merge keys, timestamps).
2. **`ParseScratch` / `Doc` reuse:** Reusing per-thread `ParseScratch` and `Doc` buffers across `loads` calls could trim small-file latency further.
3. **Cyclic anchors:** Forward/cyclic aliases (`a: &x [*x]`) raise `YAMLDecodeError` instead of constructing self-referential Python containers.
4. **`dumps` polish:** No multiline `|` formatting or alias deduplication yet, and C0 control chars beyond `\n`, `\r`, `\t`, `"`, and `\` are not escaped yet. Output is slightly larger than PyYAML on K8s due to conservative quoting.

---

## Reproduction

```sh
python bench/generate_data.py
python bench/run_bench.py
```
