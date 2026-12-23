#!/usr/bin/env python3
"""Strict correctness, API, and thread-safety test suite for blood_yaml."""
from __future__ import annotations

import concurrent.futures
import io
import math
import pathlib
import threading

import ruamel.yaml
import yaml

import blood_yaml
from blood_yaml import _blood_yaml

DATA_DIR = pathlib.Path(__file__).resolve().parent.parent / "bench" / "data"
ruamel_safe = ruamel.yaml.YAML(typ="safe")


def assert_deep_equal(a, b, path="$") -> None:
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        return
    assert type(a) is type(b), (
        f"Type mismatch at {path}: {type(a).__name__} ({a!r}) != {type(b).__name__} ({b!r})"
    )
    if isinstance(a, dict):
        assert len(a) == len(b), f"Dict len mismatch at {path}: {len(a)} != {len(b)}"
        for k, v in a.items():
            assert k in b, f"Missing key {k!r} at {path}"
            assert_deep_equal(v, b[k], f"{path}[{k!r}]")
    elif isinstance(a, list):
        assert len(a) == len(b), f"List len mismatch at {path}: {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            assert_deep_equal(x, y, f"{path}[{i}]")
    else:
        assert a == b, f"Value mismatch at {path}: {a!r} != {b!r}"


def test_api_surface() -> None:
    assert blood_yaml.__version__ == "0.1.0"
    expected_all = {
        "YAMLDecodeError",
        "__version__",
        "dump",
        "dumps",
        "load",
        "loads",
        "loads_all",
    }
    assert set(blood_yaml.__all__) == expected_all
    assert issubclass(blood_yaml.YAMLDecodeError, ValueError)
    # Zero Python wrapper overhead on hot-path C functions.
    assert blood_yaml.loads is _blood_yaml.loads
    assert blood_yaml.loads_all is _blood_yaml.loads_all
    assert blood_yaml.dumps is _blood_yaml.dumps
    assert blood_yaml.YAMLDecodeError is _blood_yaml.YAMLDecodeError
    print("  PASS API surface, __version__, __all__, and zero-wrapper re-exports")


def test_corpora() -> None:
    for name in ("medium_k8s.yaml", "large_k8s.yaml", "large_openapi.yaml"):
        raw = (DATA_DIR / name).read_bytes()
        got = blood_yaml.loads(raw)
        exp_pyyaml = yaml.load(raw, Loader=yaml.CSafeLoader)
        exp_ruamel = ruamel_safe.load(raw)
        assert_deep_equal(got, exp_pyyaml, name)
        assert_deep_equal(got, exp_ruamel, name)
        assert_deep_equal(blood_yaml.loads(raw.decode("utf-8")), exp_pyyaml, f"{name}(str)")
        print(f"  PASS corpus {name}: exact match with PyYAML CSafeLoader AND ruamel.yaml")

    for name in ("small_gha.yaml", "medium_scalars.yaml"):
        raw = (DATA_DIR / name).read_bytes()
        got = blood_yaml.loads(raw)
        exp_ruamel = ruamel_safe.load(raw)
        assert_deep_equal(got, exp_ruamel, name)
        print(f"  PASS corpus {name}: exact match with ruamel.yaml (YAML 1.2)")

    gha_py = yaml.load((DATA_DIR / "small_gha.yaml").read_bytes(), Loader=yaml.CSafeLoader)
    gha_bl = blood_yaml.loads((DATA_DIR / "small_gha.yaml").read_bytes())
    assert True in gha_py and "on" in gha_bl and "on" not in gha_py
    sc_py = yaml.load((DATA_DIR / "medium_scalars.yaml").read_bytes(), Loader=yaml.CSafeLoader)
    sc_bl = blood_yaml.loads((DATA_DIR / "medium_scalars.yaml").read_bytes())
    assert sc_py["records"][1]["oct_val"] == "0o001" and sc_bl["records"][1]["oct_val"] == 1
    print("  PASS YAML 1.1 vs 1.2.2 Core Schema checks (`on:` and `0o...`)")


def test_edge_cases() -> None:
    cases = [
        ("", None),
        ("   \n# just a comment\n", None),
        ("null", None),
        ("Null", None),
        ("NULL", None),
        ("~", None),
        ("a:", {"a": None}),
        ("true", True),
        ("True", True),
        ("TRUE", True),
        ("false", False),
        ("False", False),
        ("FALSE", False),
        ("0", 0),
        ("42", 42),
        ("-42", -42),
        ("+42", 42),
        ("0x1a", 26),
        ("0xFF", 255),
        ("0o755", 0o755),
        (str(2**63 - 1), 2**63 - 1),
        (str(-(2**63)), -(2**63)),
        (str(2**64 - 1), 2**64 - 1),
        (str(2**200 + 7), 2**200 + 7),
        (str(-(2**200 + 7)), -(2**200 + 7)),
        ("0.0", 0.0),
        ("-3.14", -3.14),
        ("1e10", 1e10),
        ("2.5E-4", 2.5e-4),
        (".5", 0.5),
        ("1.", 1.0),
        (".inf", float("inf")),
        ("+.INF", float("inf")),
        ("-.Inf", float("-inf")),
        (".nan", float("nan")),
        ("'123'", "123"),
        ('"true"', "true"),
        ("'null'", "null"),
        ("'~'", "~"),
        ("literal: |\n  line1\n  line2\n", {"literal": "line1\nline2\n"}),
        ("strip: |-\n  line1\n  line2\n", {"strip": "line1\nline2"}),
        ("folded: >\n  hello\n  world\n", {"folded": "hello world\n"}),
        (r'esc: "a\nb\tc\"d\\e\u2713"', {"esc": "a\nb\tc\"d\\e\u2713"}),
        ("café: 日本語 🚀", {"café": "日本語 🚀"}),
        ("dup: 1\ndup: 2\n", {"dup": 2}),
        ("1: one\ntrue: yes\nnull: none\n", {1: "one", True: "yes", None: "none"}),
        ("s: !!str 123\ni: !!int '42'\nf: !!float '3.5'\nn: !!null 'x'\nb: !!bool 'true'",
         {"s": "123", "i": 42, "f": 3.5, "n": None, "b": True}),
    ]
    for src, expected in cases:
        got = blood_yaml.loads(src)
        assert_deep_equal(got, expected, repr(src))
        assert_deep_equal(blood_yaml.loads(src.encode("utf-8")), expected, f"bytes:{src!r}")

    anc = blood_yaml.loads("base: &b\n  x: 1\n  y: [2, 3]\ncopy: *b\n")
    assert_deep_equal(anc, {"base": {"x": 1, "y": [2, 3]}, "copy": {"x": 1, "y": [2, 3]}})
    assert anc["base"] is anc["copy"]

    raw = b"a: 1\nb: [2, 3]\n"
    assert blood_yaml.loads(bytearray(raw)) == {"a": 1, "b": [2, 3]}
    assert blood_yaml.loads(memoryview(raw)) == {"a": 1, "b": [2, 3]}

    print(f"  PASS {len(cases)} edge cases + anchors/aliases + buffer inputs")


def test_loads_all() -> None:
    assert blood_yaml.loads_all("") == []
    assert blood_yaml.loads_all("   \n# comment only\n") == []
    assert blood_yaml.loads_all("a: 1\n") == [{"a": 1}]

    stream = """---
apiVersion: v1
kind: ConfigMap
metadata:
  name: app-config
data:
  enabled: true
---
apiVersion: apps/v1
kind: Deployment
metadata: &meta
  name: web
spec:
  replicas: 3
  template:
    metadata: *meta
---
- 1
- two
- null
"""
    docs = blood_yaml.loads_all(stream)
    exp = list(yaml.load_all(stream, Loader=yaml.CSafeLoader))
    assert_deep_equal(docs, exp, "loads_all(k8s)")
    assert docs[1]["metadata"] is docs[1]["spec"]["template"]["metadata"]

    # bytes, bytearray, memoryview inputs
    raw = stream.encode("utf-8")
    assert_deep_equal(blood_yaml.loads_all(raw), exp, "loads_all(bytes)")
    assert_deep_equal(blood_yaml.loads_all(bytearray(raw)), exp, "loads_all(bytearray)")
    assert_deep_equal(blood_yaml.loads_all(memoryview(raw)), exp, "loads_all(memoryview)")

    # Empty document between separators
    empty_docs = blood_yaml.loads_all("---\n---\na: 1\n---\n")
    assert_deep_equal(empty_docs, [None, {"a": 1}, None], "loads_all(empty_docs)")

    # Error handling in multi-doc streams
    try:
        blood_yaml.loads_all("---\na: 1\n---\nb: [1, 2\n")
    except blood_yaml.YAMLDecodeError as exc:
        assert isinstance(exc, ValueError)
    else:
        raise AssertionError("Expected YAMLDecodeError for malformed multi-doc YAML")

    # Anchor reuse with the same name in different documents stays isolated per document.
    same_anchor = blood_yaml.loads_all("---\n&a x: 1\n---\n&a y: 2\n")
    assert_deep_equal(same_anchor, [{"x": 1}, {"y": 2}], "loads_all(per_doc_anchor)")

    print("  PASS loads_all multi-document stream tests")


def test_load_and_dump_io() -> None:
    payload = {"name": "blood-yaml", "items": [1, 2, {"ok": True}], "nothing": None}
    buf = io.BytesIO()
    ret = blood_yaml.dump(payload, buf)
    assert ret is None
    buf.seek(0)
    assert_deep_equal(blood_yaml.load(buf), payload, "load/dump BytesIO")

    text_fp = io.StringIO(buf.getvalue().decode("utf-8"))
    assert_deep_equal(blood_yaml.load(text_fp), payload, "load StringIO")
    print("  PASS load(fp) / dump(obj, fp) tests")


def test_errors() -> None:
    bad_inputs = [
        b"[1, 2",
        b"a: [1, 2\n  3",
        b"\tbad: indent",
        b'bad_esc: "\\q"',
        b"x: *missing",
        b"---\na: 1\n---\nb: 2\n",
        b"\xff\xfe\xfd",
    ]
    for b in bad_inputs:
        try:
            blood_yaml.loads(b)
        except blood_yaml.YAMLDecodeError as exc:
            assert isinstance(exc, ValueError)
            assert str(exc)
        else:
            raise AssertionError(f"Expected YAMLDecodeError for {b!r}")

    try:
        blood_yaml.loads(12345)  # type: ignore[arg-type]
    except TypeError:
        pass
    else:
        raise AssertionError("Expected TypeError for int input")

    try:
        blood_yaml.loads_all(12345)  # type: ignore[arg-type]
    except TypeError:
        pass
    else:
        raise AssertionError("Expected TypeError for int input to loads_all")

    print(f"  PASS {len(bad_inputs)} malformed inputs raise YAMLDecodeError(ValueError) + TypeError checks")


def test_dumps() -> None:
    samples = [
        {"a": 1, "b": True, "c": False, "d": None, "e": 3.5, "f": "hello"},
        {"nested": {"items": [1, "two", {"k": "v: 1"}, [], {}]}},
        {"unicode": "café 日本語", "empty": "", "quoted_str": "true", "num_str": "123"},
        {"neg": -999, "big": 2**100 + 3, "special": [float("inf"), float("-inf"), float("nan")]},
        [1, 2, 3],
    ]
    for obj in samples:
        dumped = blood_yaml.dumps(obj)
        assert isinstance(dumped, bytes)
        roundtripped = blood_yaml.loads(dumped)
        assert_deep_equal(roundtripped, obj, f"dumps({obj!r})")
        py_rt = yaml.load(dumped, Loader=yaml.CSafeLoader)
        assert_deep_equal(py_rt, obj, f"pyyaml_loads(dumps({obj!r}))")

    try:
        blood_yaml.dumps(object())
    except TypeError:
        pass
    else:
        raise AssertionError("Expected TypeError for unserializable object")

    print(f"  PASS {len(samples)} dumps round-trip checks (blood_yaml + PyYAML)")


def test_stress_no_crash() -> None:
    raw = (DATA_DIR / "medium_k8s.yaml").read_bytes()
    for _ in range(200):
        out = blood_yaml.loads(raw)
        assert len(out["items"]) == 36
    print("  PASS 200x repeated parse stress test")


def test_multithread_stress() -> None:
    raw = (DATA_DIR / "medium_k8s.yaml").read_bytes()
    expected = yaml.load(raw, Loader=yaml.CSafeLoader)
    multi = b"---\nidx: 1\nitems: [a, b]\n---\nidx: 2\nflag: true\n"
    expected_multi = [{"idx": 1, "items": ["a", "b"]}, {"idx": 2, "flag": True}]
    expected_dumped = blood_yaml.dumps(expected_multi[0])
    bad = b"a: [1, 2"

    def worker(i: int) -> int:
        out = blood_yaml.loads(raw)
        assert_deep_equal(out, expected, f"thread-loads-{i}")
        docs = blood_yaml.loads_all(multi)
        assert_deep_equal(docs, expected_multi, f"thread-loads_all-{i}")
        dumped = blood_yaml.dumps(docs[0])
        assert dumped == expected_dumped, f"thread-dumps-{i}"
        try:
            blood_yaml.loads(bad)
        except blood_yaml.YAMLDecodeError:
            pass
        else:
            raise AssertionError("Expected YAMLDecodeError inside worker thread")
        return i

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(240)))
    assert len(results) == 240

    # Also exercise thread creation and exit (pthread_key_t destructor + blood_thread_leave).
    errors: list[BaseException] = []

    def short_lived(i: int) -> None:
        try:
            out = blood_yaml.loads(f"n: {i}\narr: [1, 2, 3]\n")
            assert out == {"n": i, "arr": [1, 2, 3]}
            assert blood_yaml.dumps(out) == f"n: {i}\narr:\n  - 1\n  - 2\n  - 3\n".encode("utf-8")
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=short_lived, args=(i,)) for i in range(32)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"Short-lived thread errors: {errors!r}"
    print("  PASS 8-thread stress test (240 tasks) + 32 short-lived thread teardown test")


if __name__ == "__main__":
    test_api_surface()
    test_corpora()
    test_edge_cases()
    test_loads_all()
    test_load_and_dump_io()
    test_errors()
    test_dumps()
    test_stress_no_crash()
    test_multithread_stress()
    print("ALL CORRECTNESS TESTS PASSED")
