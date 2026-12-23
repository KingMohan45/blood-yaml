#!/usr/bin/env python3
"""Head-to-head YAML parse & dump benchmark: blood_yaml vs msgspec.yaml vs PyYAML vs ruamel.yaml."""
from __future__ import annotations

import gc
import json
import pathlib
import statistics
import sys
import time

import msgspec
import ruamel.yaml
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "bench" / "data"
import blood_yaml

ruamel_safe = ruamel.yaml.YAML(typ="safe")

CORPORA = [
    ("small_gha.yaml", 200, 15),
    ("medium_k8s.yaml", 25, 11),
    ("medium_scalars.yaml", 25, 11),
    ("large_openapi.yaml", 5, 7),
    ("large_k8s.yaml", 5, 7),
]

LOADERS = [
    ("blood_yaml", blood_yaml.loads),
    ("msgspec.yaml", msgspec.yaml.decode),
    ("PyYAML (CSafeLoader)", lambda b: yaml.load(b, Loader=yaml.CSafeLoader)),
    ("PyYAML (SafeLoader)", lambda b: yaml.load(b, Loader=yaml.SafeLoader)),
    ("ruamel.yaml (safe)", ruamel_safe.load),
]


def bench_one(fn, data: bytes, inner: int, trials: int) -> tuple[float, float]:
    """Return (median_ms_per_op, best_ms_per_op)."""
    # Warmup
    obj = fn(data)
    del obj
    gc.collect()

    times_ms: list[float] = []
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(trials):
            t0 = time.perf_counter_ns()
            for _ in range(inner):
                out = fn(data)
                del out
            dt_ns = time.perf_counter_ns() - t0
            times_ms.append((dt_ns / inner) / 1_000_000.0)
    finally:
        if was_enabled:
            gc.enable()
    return statistics.median(times_ms), min(times_ms)


def mib_per_s(nbytes: int, ms: float) -> float:
    return (nbytes / 1_048_576.0) / (ms / 1_000.0)


def main() -> None:
    results = {"parse": {}, "dump": {}}
    print("=== PARSE BENCHMARK (bytes -> Python objects, GC paused per trial) ===")
    for fname, inner, trials in CORPORA:
        data = (DATA_DIR / fname).read_bytes()
        nbytes = len(data)
        print(f"\n--- {fname} ({nbytes:,} B / {nbytes/1024:.1f} KiB, inner={inner}, trials={trials}) ---")
        row: dict[str, dict[str, float]] = {}
        for label, fn in LOADERS:
            # Cap pure-Python loaders on large files so benchmark finishes crisply
            eff_inner = inner
            eff_trials = trials
            if nbytes > 500_000 and label in ("PyYAML (SafeLoader)", "ruamel.yaml (safe)"):
                eff_inner = 1
                eff_trials = 3
            elif nbytes > 50_000 and label in ("PyYAML (SafeLoader)", "ruamel.yaml (safe)"):
                eff_inner = 2
                eff_trials = 5
            med_ms, best_ms = bench_one(fn, data, eff_inner, eff_trials)
            row[label] = {
                "median_ms": med_ms,
                "best_ms": best_ms,
                "median_mibs": mib_per_s(nbytes, med_ms),
                "best_mibs": mib_per_s(nbytes, best_ms),
            }
            print(
                f"  {label:22s} | med={med_ms:8.3f} ms ({mib_per_s(nbytes, med_ms):7.2f} MiB/s)"
                f" | best={best_ms:8.3f} ms ({mib_per_s(nbytes, best_ms):7.2f} MiB/s)"
            )
        bl_med = row["blood_yaml"]["median_ms"]
        print(
            f"  >> blood_yaml vs CSafeLoader: {row['PyYAML (CSafeLoader)']['median_ms']/bl_med:.2f}x"
            f" | vs msgspec: {row['msgspec.yaml']['median_ms']/bl_med:.2f}x"
            f" | vs SafeLoader: {row['PyYAML (SafeLoader)']['median_ms']/bl_med:.2f}x"
            f" | vs ruamel: {row['ruamel.yaml (safe)']['median_ms']/bl_med:.2f}x"
        )
        results["parse"][fname] = {"bytes": nbytes, "results": row}

    print("\n=== DUMP BENCHMARK (Python objects -> UTF-8 YAML bytes) ===")
    dumpers = [
        ("blood_yaml.dumps", blood_yaml.dumps),
        ("msgspec.yaml.encode", msgspec.yaml.encode),
        ("PyYAML (CSafeDumper)", lambda o: yaml.dump(o, Dumper=yaml.CSafeDumper, sort_keys=False).encode("utf-8")),
        ("PyYAML (SafeDumper)", lambda o: yaml.dump(o, Dumper=yaml.SafeDumper, sort_keys=False).encode("utf-8")),
    ]
    for fname, inner, trials in [("small_gha.yaml", 100, 11), ("medium_k8s.yaml", 10, 7)]:
        raw = (DATA_DIR / fname).read_bytes()
        obj = blood_yaml.loads(raw)
        nbytes = len(raw)
        print(f"\n--- dump {fname} (src {nbytes:,} B) ---")
        drow: dict[str, dict[str, float]] = {}
        for label, fn in dumpers:
            eff_inner = 2 if (nbytes > 50_000 and label == "PyYAML (SafeDumper)") else inner
            eff_trials = 3 if (nbytes > 50_000 and label == "PyYAML (SafeDumper)") else trials
            med_ms, best_ms = bench_one(fn, obj, eff_inner, eff_trials)
            out_len = len(fn(obj))
            drow[label] = {
                "median_ms": med_ms,
                "best_ms": best_ms,
                "out_bytes": out_len,
                "median_mibs": mib_per_s(nbytes, med_ms),
                "best_mibs": mib_per_s(nbytes, best_ms),
            }
            print(
                f"  {label:22s} | med={med_ms:8.3f} ms ({mib_per_s(nbytes, med_ms):7.2f} MiB/s)"
                f" | best={best_ms:8.3f} ms ({mib_per_s(nbytes, best_ms):7.2f} MiB/s) | out={out_len:,}B"
            )
        results["dump"][fname] = {"bytes": nbytes, "results": drow}

    out_path = ROOT / "bench" / "results.json"
    out_path.write_text(json.dumps(results, indent=2))
    print(f"\nSaved JSON results to {out_path}")


if __name__ == "__main__":
    main()
