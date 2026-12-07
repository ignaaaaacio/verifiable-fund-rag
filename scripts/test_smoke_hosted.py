"""Hosted smoke test, against stand-in responses. No network."""

import json
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import smoke_hosted  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = (
    "What is the expense ratio of AGTHX?",
    "What does EUPAC invest in?",
    "Compare the Class A and Class C shares of Growth Fund of America.",
    "Which is better, VFIAX or FXAIX?",
)


class _Body:
    def __init__(self, payload, status=200):
        self._raw = json.dumps(payload).encode()
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _install(monkeypatch, answers):
    calls = []

    def fake_open(request, timeout, context=None):
        calls.append((request.full_url, request.method, timeout))
        if request.full_url.endswith("/v1/health"):
            return _Body(
                {"status": "ok", "database": True, "llm_configured": True, "model": "gpt-6-luna"}
            )
        question = json.loads(request.data.decode())["question"]
        status, payload = answers[question]
        if status != 200:
            import urllib.error

            raise urllib.error.HTTPError(request.full_url, status, "err", hdrs=None, fp=None)
        return _Body(payload)

    monkeypatch.setattr(smoke_hosted.urllib.request, "urlopen", fake_open)
    return calls


def test_ssl_context_uses_a_certificate_file_that_exists():
    context = smoke_hosted._ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.get_ca_certs()


def test_examples_match_the_ask_screen():
    assert smoke_hosted.EXAMPLES == EXAMPLES


def test_smoke_prints_status_citations_and_time(capsys, monkeypatch):
    calls = _install(
        monkeypatch,
        {
            question: (200, {"status": "declined" if "better" in question else "answered", "claims": [{"citations": [{}, {}]}]})
            for question in EXAMPLES
        },
    )
    assert smoke_hosted.main(["--api", "https://fundrag.example/"]) == 0
    assert [url for url, method, _timeout in calls] == [
        "https://fundrag.example/v1/health",
        "https://fundrag.example/v1/ask",
        "https://fundrag.example/v1/ask",
        "https://fundrag.example/v1/ask",
        "https://fundrag.example/v1/ask",
    ]
    assert calls[0][1] == "GET"
    assert calls[1][1] == "POST"
    out = capsys.readouterr().out
    assert "health status=ok" in out
    assert "answered" in out and "citations=2" in out
    assert "declined" in out
    assert "Which is better, VFIAX or FXAIX?" in out


def test_a_failed_ask_exits_nonzero(capsys, monkeypatch):
    answers = {
        question: (200, {"status": "answered", "claims": []}) for question in EXAMPLES
    }
    answers[EXAMPLES[2]] = (500, None)
    _install(monkeypatch, answers)
    assert smoke_hosted.main(["--api", "https://fundrag.example"]) == 1
    assert "FAILED HTTP 500" in capsys.readouterr().out


def test_degraded_health_exits_before_the_questions(capsys, monkeypatch):
    def fake_open(request, timeout, context=None):
        return _Body({"status": "degraded", "database": False, "llm_configured": False, "model": ""})

    monkeypatch.setattr(smoke_hosted.urllib.request, "urlopen", fake_open)
    assert smoke_hosted.main(["--api", "https://fundrag.example"]) == 1
    out = capsys.readouterr().out
    assert "FAILED health" in out
    assert "AGTHX" not in out


def test_blueprint_keeps_secrets_in_the_dashboard():
    text = (ROOT / "render.yaml").read_text()
    assert "rootDir: backend" in text
    assert "plan: standard" in text
    assert "warm_up()" in text
    assert "healthCheckPath: /v1/health" in text
    assert "FASTEMBED_CACHE_PATH" in text
    assert ".cache/fastembed" in text
    for key in ("DATABASE_URL", "OPENAI_API_KEY", "CORS_ORIGINS", "LLM_MODEL", "G4_MIN_SCORE", "ENVIRONMENT"):
        assert f"key: {key}" in text
    assert text.count("sync: false") == 6
    assert "sk-" not in text

    vercel = json.loads((ROOT / "frontend" / "vercel.json").read_text())
    assert vercel["framework"] == "vite"
    assert vercel["buildCommand"] == "npm run build"
    assert vercel["outputDirectory"] == "dist"
