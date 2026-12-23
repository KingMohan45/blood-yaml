#!/usr/bin/env python3
"""Generate realistic YAML 1.2.2 / 1.1-compatible benchmark corpora in bench/data/."""
from __future__ import annotations

import pathlib

OUT_DIR = pathlib.Path(__file__).parent / "data"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def write_yaml(name: str, text: str) -> None:
    p = OUT_DIR / name
    data = text.encode("utf-8")
    p.write_bytes(data)
    print(f"wrote {name:24s} {len(data):>10,d} bytes ({len(data)/1024:.1f} KiB)")


def make_small_gha() -> str:
    """~5 KB realistic GitHub Actions workflow with multiline scripts, matrix, anchors/aliases."""
    lines = [
        "name: CI Release Pipeline",
        "on:",
        "  push:",
        "    branches:",
        "      - main",
        "      - release",
        "    paths-ignore:",
        "      - docs/**",
        "      - '**/*.md'",
        "  pull_request:",
        "    branches: [main]",
        "  schedule:",
        "    - cron: '0 6 * * 1'",
        "  workflow_dispatch:",
        "    inputs:",
        "      deploy_env:",
        "        description: Target environment for deployment",
        "        required: true",
        "        default: staging",
        "      dry_run:",
        "        description: Skip mutating calls",
        "        required: false",
        "        default: false",
        "permissions:",
        "  contents: read",
        "  packages: write",
        "  id-token: write",
        "concurrency:",
        "  group: ci-${{ github.workflow }}-${{ github.ref }}",
        "  cancel-in-progress: true",
        "env:",
        "  CARGO_TERM_COLOR: always",
        "  RUST_BACKTRACE: 1",
        "  NODE_VERSION: 22",
        "  PYTHON_VERSION: '3.12'",
        "  CACHE_VERSION: 4",
        "  ENABLE_TELEMETRY: false",
        "  RETRY_COUNT: 3",
        "  TIMEOUT_RATIO: 1.5",
        "  OPTIONAL_PROXY: null",
        "x-defaults: &job_defaults",
        "  timeout-minutes: 30",
        "  continue-on-error: false",
        "  defaults:",
        "    run:",
        "      shell: bash",
        "jobs:",
    ]
    jobs = [
        ("lint", "ubuntu-latest", ["ruff check .", "mypy src", "clang-format --dry-run csrc"]),
        ("build-linux", "ubuntu-latest", ["cargo build --release", "pytest -q tests/unit"]),
        ("build-macos", "macos-14", ["blood build --release --lto=thin", "pytest -q tests/integration"]),
        ("security-scan", "ubuntu-latest", ["bandit -r src", "pip-audit --strict"]),
        ("bench-smoke", "ubuntu-latest", ["python bench/run_bench.py --quick", "python scripts/check_regression.py --threshold 0.05"]),
        ("package-wheel", "ubuntu-latest", ["python -m build --wheel", "twine check dist/*"]),
        ("publish-staging", "ubuntu-latest", ["echo deploying staging", "curl -fsSL https://example.internal/health"]),
    ]
    for idx, (jname, runner, cmds) in enumerate(jobs):
        lines.append(f"  {jname}:")
        lines.append(f"    runs-on: {runner}")
        lines.append(f"    timeout-minutes: {15 + idx * 5}")
        lines.append(f"    defaults: *job_defaults")
        lines.append("    strategy:")
        lines.append("      fail-fast: false")
        lines.append("      matrix:")
        lines.append("        python: ['3.11', '3.12', '3.13']")
        lines.append("        arch: [arm64, amd64]")
        lines.append("    env:")
        lines.append(f"      JOB_INDEX: {idx}")
        lines.append(f"      COVERAGE_MIN: {75.5 + idx * 1.25:.2f}")
        lines.append(f"      ALLOW_WARN: {'true' if idx % 2 == 0 else 'false'}")
        lines.append("      EXTRA_FLAGS: null")
        lines.append("    steps:")
        lines.append("      - name: Checkout repository")
        lines.append("        uses: actions/checkout@v4")
        lines.append("        with:")
        lines.append("          fetch-depth: 1")
        lines.append("          submodules: false")
        lines.append("      - name: Run stage commands")
        lines.append("        run: |")
        lines.append("          set -euo pipefail")
        for c in cmds:
            lines.append(f"          {c}")
        lines.append("      - name: Upload artifacts")
        lines.append("        uses: actions/upload-artifact@v4")
        lines.append("        if: always()")
        lines.append("        with:")
        lines.append(f"          name: {jname}-artifacts")
        lines.append(f"          path: dist/{jname}/**")
        lines.append(f"          retention-days: {7 + idx}")
    return "\n".join(lines) + "\n"


def make_k8s_list(num_services: int) -> str:
    """Kubernetes v1.List manifest with nested Deployment, Service, ConfigMap, HPA."""
    lines = [
        "apiVersion: v1",
        "kind: List",
        "metadata:",
        "  resourceVersion: '4829104'",
        "  selfLink: /api/v1/namespaces/prod/lists/platform",
        "x-common-limits: &std_limits",
        "  cpu: 500m",
        "  memory: 512Mi",
        "  ephemeral-storage: 2Gi",
        "x-common-requests: &std_requests",
        "  cpu: 100m",
        "  memory: 128Mi",
        "  ephemeral-storage: 512Mi",
        "items:",
    ]
    tiers = ["edge", "api", "worker", "analytics", "ml-serving"]
    regions = ["us-east-1", "us-west-2", "eu-central-1", "ap-south-1"]
    for i in range(num_services):
        name = f"svc-{tiers[i % len(tiers)]}-{i:03d}"
        ns = f"prod-{tiers[i % len(tiers)]}"
        port = 8000 + (i % 100)
        replicas = 2 + (i % 6)
        region = regions[i % len(regions)]
        lines.extend([
            "  - apiVersion: apps/v1",
            "    kind: Deployment",
            "    metadata:",
            f"      name: {name}",
            f"      namespace: {ns}",
            f"      generation: {1 + (i % 12)}",
            "      labels:",
            f"        app.kubernetes.io/name: {name}",
            f"        app.kubernetes.io/component: {tiers[i % len(tiers)]}",
            f"        app.kubernetes.io/version: '2.{i % 10}.{i % 7}'",
            f"        region: {region}",
            "        managed-by: argocd",
            "      annotations:",
            f"        prometheus.io/scrape: {'true' if i % 3 != 0 else 'false'}",
            f"        prometheus.io/port: '{port}'",
            "        prometheus.io/path: /metrics",
            f"        deploy.internal/weight: {0.25 + (i % 5) * 0.15:.2f}",
            "        deploy.internal/canary-note: null",
            "    spec:",
            f"      replicas: {replicas}",
            "      revisionHistoryLimit: 5",
            "      paused: false",
            "      selector:",
            "        matchLabels:",
            f"          app: {name}",
            "      strategy:",
            "        type: RollingUpdate",
            "        rollingUpdate:",
            "          maxSurge: 25%",
            "          maxUnavailable: 0",
            "      template:",
            "        metadata:",
            "          labels:",
            f"            app: {name}",
            f"            tier: {tiers[i % len(tiers)]}",
            "        spec:",
            f"          serviceAccountName: {name}-sa",
            "          terminationGracePeriodSeconds: 30",
            "          restartPolicy: Always",
            "          containers:",
            f"            - name: {name}",
            f"              image: ghcr.io/acme/{name}:v2.{i % 10}.{i % 7}",
            "              imagePullPolicy: IfNotPresent",
            "              ports:",
            f"                - containerPort: {port}",
            "                  name: http",
            "                  protocol: TCP",
            f"                - containerPort: {port + 1000}",
            "                  name: grpc",
            "                  protocol: TCP",
            "              env:",
            "                - name: LOG_LEVEL",
            f"                  value: {'info' if i % 2 == 0 else 'debug'}",
            "                - name: MAX_CONCURRENCY",
            f"                  value: '{64 + (i % 8) * 32}'",
            "                - name: SAMPLE_RATE",
            f"                  value: '{0.05 + (i % 4) * 0.05:.2f}'",
            "                - name: FEATURE_FLAGS",
            "                  value: 'fast_path,simd_scan,zero_copy'",
            "              resources:",
            "                limits: *std_limits",
            "                requests: *std_requests",
            "              livenessProbe:",
            "                httpGet:",
            "                  path: /healthz",
            f"                  port: {port}",
            "                initialDelaySeconds: 10",
            "                periodSeconds: 15",
            "                timeoutSeconds: 3",
            "                failureThreshold: 3",
            "              readinessProbe:",
            "                httpGet:",
            "                  path: /readyz",
            f"                  port: {port}",
            "                initialDelaySeconds: 5",
            "                periodSeconds: 10",
            "                successThreshold: 1",
            "              volumeMounts:",
            "                - name: config-vol",
            "                  mountPath: /etc/service",
            "                  readOnly: true",
            "          volumes:",
            "            - name: config-vol",
            "              configMap:",
            f"                name: {name}-config",
            "                optional: false",
        ])
    return "\n".join(lines) + "\n"


def make_openapi(num_paths: int) -> str:
    """OpenAPI 3.0.3 spec with nested schemas, responses, parameters, enums, examples."""
    lines = [
        "openapi: 3.0.3",
        "info:",
        "  title: Acme Commerce Platform API",
        "  version: 3.4.0",
        "  description: |",
        "    Production REST API for inventory, orders, billing, fulfillment,",
        "    and real-time webhook event delivery across global regions.",
        "  contact:",
        "    name: Platform Engineering",
        "    email: platform@acme.example",
        "    url: https://developers.acme.example",
        "  license:",
        "    name: Apache-2.0",
        "    url: https://www.apache.org/licenses/LICENSE-2.0.html",
        "servers:",
        "  - url: https://api.acme.example/v3",
        "    description: Production US",
        "  - url: https://eu.api.acme.example/v3",
        "    description: Production EU",
        "  - url: https://staging.api.acme.example/v3",
        "    description: Staging sandbox",
        "x-error-response: &err_resp",
        "  description: Standard RFC 7807 error payload",
        "  content:",
        "    application/json:",
        "      schema:",
        "        type: object",
        "        required: [code, message]",
        "        properties:",
        "          code:",
        "            type: string",
        "          message:",
        "            type: string",
        "          retryable:",
        "            type: boolean",
        "          trace_id:",
        "            type: string",
        "            nullable: true",
        "paths:",
    ]
    resources = ["orders", "products", "customers", "invoices", "shipments", "webhooks", "catalogs", "discounts"]
    for i in range(num_paths):
        res = resources[i % len(resources)]
        path = f"/{res}/v{1 + (i % 3)}/batch-{i:03d}"
        op_id = f"{res}_batch_{i:03d}"
        lines.extend([
            f"  {path}:",
            "    get:",
            f"      operationId: list_{op_id}",
            f"      summary: List {res} records for partition {i}",
            f"      tags: [{res}, batch]",
            f"      deprecated: {'true' if i % 17 == 0 else 'false'}",
            "      parameters:",
            "        - name: limit",
            "          in: query",
            "          required: false",
            "          schema:",
            "            type: integer",
            "            minimum: 1",
            "            maximum: 500",
            f"            default: {25 + (i % 4) * 25}",
            "        - name: cursor",
            "          in: query",
            "          required: false",
            "          schema:",
            "            type: string",
            "            nullable: true",
            "        - name: include_archived",
            "          in: query",
            "          required: false",
            "          schema:",
            "            type: boolean",
            "            default: false",
            "      responses:",
            "        '200':",
            f"          description: Paginated {res} result set",
            "          content:",
            "            application/json:",
            "              schema:",
            "                type: object",
            "                properties:",
            "                  items:",
            "                    type: array",
            "                    items:",
            "                      type: object",
            "                      properties:",
            "                        id:",
            "                          type: string",
            "                          format: uuid",
            "                        status:",
            "                          type: string",
            "                          enum: [pending, active, paused, completed, failed]",
            "                        amount:",
            "                          type: number",
            f"                          example: {19.95 + (i % 50) * 1.25:.2f}",
            "                        quantity:",
            "                          type: integer",
            f"                          example: {1 + (i % 120)}",
            "                        verified:",
            "                          type: boolean",
            f"                          example: {'true' if i % 2 == 0 else 'false'}",
            "                        notes:",
            "                          type: string",
            "                          nullable: true",
            "                  next_cursor:",
            "                    type: string",
            "                    nullable: true",
            "                  total_count:",
            "                    type: integer",
            f"                    example: {100 + i * 7}",
            "        '400': *err_resp",
            "        '404': *err_resp",
            "        '429': *err_resp",
            "        '500': *err_resp",
            "    post:",
            f"      operationId: create_{op_id}",
            f"      summary: Create a {res} item in partition {i}",
            f"      tags: [{res}, write]",
            "      requestBody:",
            "        required: true",
            "        content:",
            "          application/json:",
            "            schema:",
            "              type: object",
            "              required: [name, sku, unit_price]",
            "              properties:",
            "                name:",
            "                  type: string",
            "                  minLength: 2",
            "                  maxLength: 120",
            "                sku:",
            "                  type: string",
            "                unit_price:",
            "                  type: number",
            "                  minimum: 0.01",
            f"                  example: {42.50 + (i % 30):.2f}",
            "                weight_kg:",
            "                  type: number",
            f"                  example: {0.35 + (i % 20) * 0.15:.2f}",
            "                tags:",
            "                  type: array",
            "                  items:",
            "                    type: string",
            "      responses:",
            "        '201':",
            f"          description: Created {res} record",
            "        '400': *err_resp",
            "        '409': *err_resp",
        ])
    return "\n".join(lines) + "\n"


def make_config_scalars(num_entries: int) -> str:
    """Varied scalar types: ints, hex/oct, floats, bools, nulls, quoted/multiline strings, unicode."""
    lines = ["version: 2", "records:"]
    for i in range(num_entries):
        lines.extend([
            f"  - id: {i}",
            f"    neg_int: {-10000 - i}",
            f"    hex_val: 0x{i:04x}",
            f"    oct_val: 0o{i % 64:03o}",
            f"    ratio: {3.14159265 + i * 0.001:.6f}",
            f"    sci: {1.5e-4 * (i + 1):.6e}",
            f"    enabled: {'true' if i % 2 == 0 else 'false'}",
            f"    disabled: {'FALSE' if i % 3 == 0 else 'TRUE'}",
            f"    empty: null",
            f"    tilde: ~",
            f"    quoted_num: '{1000 + i}'",
            f"    quoted_bool: 'true'",
            f"    label: \"item-{i}: alpha/beta (ok)\"",
            f"    utf8: \"café résumé 日本語 #{i}\"",
            "    summary: >",
            f"      Record {i} combines multiple scalar representations",
            "      including folded text, quoted numbers, and unicode.",
            "    script: |",
            f"      echo \"running job {i}\"",
            "      exit 0",
        ])
    return "\n".join(lines) + "\n"


def main() -> None:
    write_yaml("small_gha.yaml", make_small_gha())
    write_yaml("medium_k8s.yaml", make_k8s_list(36))
    write_yaml("medium_scalars.yaml", make_config_scalars(240))
    write_yaml("large_openapi.yaml", make_openapi(460))
    write_yaml("large_k8s.yaml", make_k8s_list(480))


if __name__ == "__main__":
    main()
