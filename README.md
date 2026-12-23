# blood-yaml

A fast YAML 1.2.2 (Core Schema) parser and serializer for Python, powered by [Blood](https://github.com/anomalyco/blood) (`v0.0.19`).

It wraps Blood's pure-Blood, zero-`unsafe` `yaml` package (flat 16-byte preorder tape + SIMD `u8x32` scanning) in a small CPython C extension (~365 KiB, no `libyaml` dependency).

On an Apple M4 Pro (Python 3.12, portable `-O3 -fPIC` wheel), `blood-yaml` parses realistic YAML **27.6x-34.4x faster** than `PyYAML (CSafeLoader)` and `msgspec.yaml`, **254x-314x faster** than `PyYAML (SafeLoader)`, and **400x-478x faster** than `ruamel.yaml (safe)`.

## Benchmarks

Installed wheel (`blood_yaml-0.1.0-cp312-cp312-macosx_15_0_arm64.whl`), GC paused per trial, binary MiB/s (`bytes / 1,048,576 / seconds`):

### Parse (`bytes -> Python objects`)

| Corpus | Size | `blood_yaml` | `PyYAML (CSafeLoader)` | `msgspec.yaml` | `ruamel.yaml (safe)` | Speedup vs `CSafeLoader` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `small_gha.yaml` | 6.6 KiB | **0.026 ms** (246.5 MiB/s) | 0.886 ms (7.2 MiB/s) | 0.886 ms (7.2 MiB/s) | 12.400 ms (0.52 MiB/s) | **34.1x** |
| `medium_k8s.yaml` | 92.6 KiB | **0.334 ms** (270.4 MiB/s) | 11.070 ms (8.2 MiB/s) | 11.151 ms (8.1 MiB/s) | 146.276 ms (0.62 MiB/s) | **33.1x** |
| `medium_scalars.yaml` | 115.5 KiB | **0.469 ms** (240.5 MiB/s) | 12.918 ms (8.7 MiB/s) | 12.848 ms (8.8 MiB/s) | 187.679 ms (0.60 MiB/s) | **27.6x** |
| `large_openapi.yaml` | 1.32 MiB | **5.590 ms** (236.9 MiB/s) | 171.877 ms (7.7 MiB/s) | 174.039 ms (7.6 MiB/s) | 2,252.452 ms (0.59 MiB/s) | **30.7x** |
| `large_k8s.yaml` | 1.20 MiB | **4.491 ms** (267.8 MiB/s) | 154.323 ms (7.8 MiB/s) | 153.281 ms (7.8 MiB/s) | 1,943.071 ms (0.62 MiB/s) | **34.4x** |

### Dump (`Python objects -> UTF-8 YAML bytes`)

| Corpus | `blood_yaml.dumps` | `PyYAML (CSafeDumper)` | `msgspec.yaml.encode` | Speedup vs `CSafeDumper` |
| --- | ---: | ---: | ---: | ---: |
| `small_gha.yaml` | **0.021 ms** (305.9 MiB/s) | 0.844 ms (7.6 MiB/s) | 0.960 ms (6.7 MiB/s) | **40.4x** |
| `medium_k8s.yaml` | **0.232 ms** (390.1 MiB/s) | 10.010 ms (9.0 MiB/s) | 11.076 ms (8.2 MiB/s) | **43.2x** |

See [BENCHMARK.md](BENCHMARK.md) for full methodology, `SafeLoader`/`SafeDumper` numbers, native Blood ceiling, and sanity checks (GC on, 20k unique keys).

## Install

```sh
pip install blood-yaml
```

### Build from source

Requires Python 3.10+, Clang 16+, and [Blood `v0.0.19`](https://github.com/anomalyco/blood/releases/tag/v0.0.19) on `PATH` (or in `~/.blood/bin`, or pointed to by `BLOOD_BIN`):

```sh
python -m pip install build
python -m build --wheel --no-isolation
python -m pip install dist/*.whl
```

On Linux, pass `BLOOD_CPU=generic` to build portable wheels without host-specific Armv8.2 dot-product requirements.

## Quickstart

```python
import io
import blood_yaml

doc = blood_yaml.loads(b"name: web\nreplicas: 3\nenabled: true\n")
# {'name': 'web', 'replicas': 3, 'enabled': True}

# Multi-document YAML streams (e.g. Kubernetes manifests)
docs = blood_yaml.loads_all("---\nkind: ConfigMap\n---\nkind: Deployment\n")
# [{'kind': 'ConfigMap'}, {'kind': 'Deployment'}]

# Serialize to UTF-8 bytes
raw = blood_yaml.dumps(doc)
# b'name: web\nreplicas: 3\nenabled: true\n'

# File-like helpers
buf = io.BytesIO()
blood_yaml.dump(doc, buf)
buf.seek(0)
assert blood_yaml.load(buf) == doc

# Parse errors raise YAMLDecodeError (a ValueError subclass)
try:
    blood_yaml.loads(b"bad: [1, 2")
except blood_yaml.YAMLDecodeError as exc:
    print(exc)
```

## API Reference

- `loads(data: bytes | bytearray | memoryview | str) -> Any` - parse a single YAML 1.2.2 document. Re-exported directly from the C extension.
- `load(fp) -> Any` - read from a file-like object via `fp.read()` and pass to `loads`.
- `loads_all(data: bytes | bytearray | memoryview | str) -> list[Any]` - parse a multi-document YAML stream separated by `---` into a list of Python objects. Anchors are scoped per document. Re-exported directly from the C extension.
- `dumps(obj: Any) -> bytes` - serialize `None`, `bool`, `int` (including bigints), `float`, `str`, `list`, `tuple`, and `dict` to UTF-8 YAML 1.2.2 bytes. Re-exported directly from the C extension.
- `dump(obj: Any, fp) -> None` - serialize `obj` with `dumps` and write the bytes to `fp`.
- `YAMLDecodeError(ValueError)` - raised by `loads` and `loads_all` on malformed YAML, with line, column, and byte offset when available.
- `__version__` - package version string (`"0.1.0"`).

Type stubs (`__init__.pyi`) and `py.typed` (PEP 561) are included.

## Thread Safety

Per-thread parser stack, anchor table, and error buffers live in thread-local storage backed by a `pthread_key_t` destructor that frees buffers and calls `blood_thread_leave()` on thread exit. `blood_thread_enter()` runs lazily once per OS thread on every C entry point (`loads`, `loads_all`, `dumps`).

On standard GIL builds, the 4,096-entry direct-mapped ASCII key cache is protected by the GIL and cleared on module teardown. Under free-threaded builds (`Py_GIL_DISABLED`), the shared key cache is disabled and the module declares `Py_MOD_GIL_NOT_USED`.

## Limitations and Pre-Alpha Notice

- **Blood `v0.0.19` is pre-alpha:** Blood has no backwards-compatibility guarantee before 1.0. The Blood YAML code in this repository contains zero `unsafe`, and none of Blood's unaudited crypto or TLS packages are used or linked.
- **YAML 1.2.2 Core Schema:** This library intentionally follows YAML 1.2.2 rather than YAML 1.1. Plain `on`, `off`, `yes`, `no` are strings (not booleans), and `0o755` is an octal integer (`493`). There is no YAML 1.1 merge key (`<<:`) or timestamp (`datetime.date`) resolver.
- **Cyclic aliases:** Non-cyclic anchors and aliases preserve shared object identity (`is`), and alias expansion is bounded (`100_000`). Forward or cyclic aliases raise `YAMLDecodeError`.
- **`dumps` scope:** `dumps` emits clean single-pass block YAML with conservative string quoting and does not yet perform alias deduplication or emit literal `|` blocks for multiline strings. Control characters beyond `\n`, `\r`, `\t`, `"`, and `\` are not escaped yet.
- **Supported platforms:** macOS 15+ arm64, Linux x86-64 (glibc 2.27+), and Linux arm64 (glibc 2.27+).

## Reproducing Benchmarks

```sh
python bench/generate_data.py
python bench/run_bench.py
```

The benchmark script compares the installed `blood_yaml` package against `PyYAML` (`CSafeLoader`/`SafeLoader` and `CSafeDumper`/`SafeDumper`), `msgspec.yaml`, and `ruamel.yaml` (`typ="safe"`), saving raw timings to `bench/results.json`.

## License

MIT License. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for `anomalyco/blood` (`v0.0.19`) and `pkg/yaml` attribution.
