"""Call a hosted FundRAG API: health, then the four example questions.

Usage:
    python3 scripts/smoke_hosted.py --api https://<render-url>

Prints status, citation count, and elapsed time. Exits non-zero if health is not
ok or any ask call fails. A declined recommendation is a successful call.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import time
import urllib.error
import urllib.request

# Same four questions as the Ask screen.
EXAMPLES = (
    "What is the expense ratio of AGTHX?",
    "What does EUPAC invest in?",
    "Compare the Class A and Class C shares of Growth Fund of America.",
    "Which is better, VFIAX or FXAIX?",
)

HEALTH_TIMEOUT = 30
ASK_TIMEOUT = 90


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", required=True, help="hosted API origin, without a path")
    args = parser.parse_args(argv)
    base = args.api.rstrip("/")
    failed = 0

    started = time.perf_counter()
    code, body, reason = _open(f"{base}/v1/health", None, HEALTH_TIMEOUT)
    elapsed = (time.perf_counter() - started) * 1000
    if _health_ok(code, body):
        print(
            f"health status={body['status']} database={str(body['database']).lower()} "
            f"llm_configured={str(body['llm_configured']).lower()} model={body.get('model', '')} "
            f"{elapsed:.0f}ms"
        )
    else:
        failed += 1
        print(f"FAILED health HTTP {code}{_detail(code, reason)} {elapsed:.0f}ms")
        return 1

    for question in EXAMPLES:
        started = time.perf_counter()
        code, body, reason = _open(f"{base}/v1/ask", {"question": question}, ASK_TIMEOUT)
        elapsed = (time.perf_counter() - started) * 1000
        if code == 200 and body is not None and "status" in body:
            count = _citations(body)
            print(f"{body['status']:22} citations={count:<3} {elapsed:.0f}ms  {question}")
        else:
            failed += 1
            print(f"FAILED HTTP {code:<14}{_detail(code, reason)} {elapsed:.0f}ms  {question}")
    return 1 if failed else 0


def _health_ok(code: int, body: dict | None) -> bool:
    if code != 200 or body is None:
        return False
    return body.get("status") == "ok" and bool(body.get("database")) and bool(body.get("llm_configured"))


def _citations(body: dict) -> int:
    total = 0
    for claim in body.get("claims") or []:
        total += len(claim.get("citations") or [])
    return total


def _detail(code: int, reason: str) -> str:
    if code == 0 and reason:
        return f" ({reason})"
    return ""


def _ssl_context() -> ssl.SSLContext:
    """A context whose CA file exists.

    python.org builds on macOS leave the default OpenSSL cert path empty, so
    urlopen fails before the request is sent. The system bundle is used instead.
    """
    paths = ssl.get_default_verify_paths()
    candidates = (
        paths.cafile,
        paths.openssl_cafile,
        "/etc/ssl/cert.pem",
        "/private/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
    )
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return ssl.create_default_context(cafile=candidate)
    return ssl.create_default_context()


def _open(url: str, payload: dict | None, timeout: float) -> tuple[int, dict | None, str]:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="GET" if data is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            raw = response.read()
            code = response.status
    except urllib.error.HTTPError as exc:
        return exc.code, None, ""
    except urllib.error.URLError as exc:
        return 0, None, str(exc.reason)
    try:
        parsed = json.loads(raw.decode())
    except json.JSONDecodeError:
        return code, None, ""
    if not isinstance(parsed, dict):
        return code, None, ""
    return code, parsed, ""


if __name__ == "__main__":
    raise SystemExit(main())
