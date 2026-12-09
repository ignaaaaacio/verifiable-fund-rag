"""Debug G3 one layer at a time.

Usage (from the repo root):
    backend/.venv/bin/python eval/debug_g3.py > reports/debug_g3.txt

What it does
  0. Sanity: scores two textbook NLI pairs with an independent reference
     scorer (raw onnxruntime + tokenizers, written here, not app code).
  1. Runs every text and mixed dev question with G3 OFF, so the claims survive.
  2. For each claim that cites a passage, scores claim vs. the cited passage
     text from the answer itself with:
       ref  = reference scorer, whole claim, best window
       sent = reference scorer, each claim sentence separately (min over sentences)
       app  = app.nli.entailment, if that function exists
  3. Prints a summary that tells which layer is broken.

Read the summary like this
  - Sanity pairs fail             -> label order / softmax / input bug (model layer)
  - ref high, app low             -> bug in app/nli.py
  - ref high, app high, but G3 on
    still drops these claims      -> bug in how ask.py calls G3 (wrong premise/ids)
  - ref low, sent high            -> claims are multi-sentence; score per sentence
  - ref low, sent low             -> the model is too weak for these claims
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_FILE = "onnx/model_quantized.onnx"
MODEL_REPO = ""
WINDOW_TOKENS = 350


def _load_backend_env() -> None:
    path = ROOT / "backend" / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


# G3 off so the generated claims survive and we can score them ourselves.
os.environ["G3_ENABLED"] = "false"
_load_backend_env()
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402
from huggingface_hub import hf_hub_download  # noqa: E402
from tokenizers import Tokenizer  # noqa: E402

from app.ask import answer_question  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import get_engine  # noqa: E402
from app.nli import _onnx_repo  # noqa: E402

_settings = get_settings()
MODEL_REPO = _onnx_repo(_settings.nli_model)
WINDOW_TOKENS = _settings.nli_window_tokens


class Reference:
    """Independent NLI scorer. Shares nothing with app/nli.py."""

    def __init__(self) -> None:
        cache = ROOT / ".cache" / "nli_debug"
        model = hf_hub_download(MODEL_REPO, MODEL_FILE, cache_dir=cache)
        tok = hf_hub_download(MODEL_REPO, "tokenizer.json", cache_dir=cache)
        cfg = hf_hub_download(MODEL_REPO, "config.json", cache_dir=cache)
        self.labels = {int(k): v.lower() for k, v in json.loads(Path(cfg).read_text())["id2label"].items()}
        self.tokenizer = Tokenizer.from_file(tok)
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=512)
        self.session = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
        self.inputs = [i.name for i in self.session.get_inputs()]
        print(f"reference labels: {self.labels}")
        print(f"onnx inputs: {self.inputs}\n")

    def probs(self, premise: str, hypothesis: str) -> dict[str, float]:
        enc = self.tokenizer.encode(premise, hypothesis)
        feed = {}
        if "input_ids" in self.inputs:
            feed["input_ids"] = np.array([enc.ids], dtype=np.int64)
        if "attention_mask" in self.inputs:
            feed["attention_mask"] = np.array([enc.attention_mask], dtype=np.int64)
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.array([enc.type_ids], dtype=np.int64)
        logits = self.session.run(None, feed)[0][0]
        exp = np.exp(logits - logits.max())
        p = exp / exp.sum()
        return {self.labels[i]: float(p[i]) for i in range(len(p))}

    def tokens(self, text: str) -> int:
        return len(self.tokenizer.encode(text).ids)

    def windows(self, text: str) -> list[str]:
        sentences = re.split(r"(?<=[.;:])\s+", " ".join(text.split()))
        out, current = [], ""
        for sentence in sentences:
            candidate = f"{current} {sentence}".strip()
            if current and self.tokens(candidate) > WINDOW_TOKENS:
                out.append(current)
                current = sentence
            else:
                current = candidate
        if current:
            out.append(current)
        return out or [text]

    def best(self, premise: str, hypothesis: str) -> tuple[float, dict, str]:
        best = (-1.0, {}, "")
        for window in self.windows(premise):
            p = self.probs(window, hypothesis)
            if p.get("entailment", 0.0) > best[0]:
                best = (p.get("entailment", 0.0), p, window)
        return best


def _app_scorer():
    try:
        from app import nli
    except Exception as exc:  # noqa: BLE001
        print(f"app.nli import failed: {exc!r}\n")
        return None
    fn = getattr(nli, "entailment", None)
    if not callable(fn):
        print(f"app.nli has no entailment(); functions: {[n for n in dir(nli) if not n.startswith('_')]}\n")
        return None
    return fn


def _sentences(text: str) -> list[str]:
    text = re.sub(r"^(yes|no)[.,]\s*", "", text.strip(), flags=re.I)
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text) if len(p.strip()) > 3]
    return parts or [text]


def main() -> int:
    ref = Reference()
    app_entail = _app_scorer()

    print("=" * 78)
    print("0. SANITY PAIRS (reference scorer)")
    pairs = [
        ("A man is playing a guitar on stage.", "A man is playing an instrument.", "entailment"),
        ("A man is playing a guitar on stage.", "Nobody is playing music.", "contradiction"),
        ("Class A shares are subject to a maximum sales charge of 5.75%.",
         "The fund charges a 5.75% maximum sales load.", "entailment"),
    ]
    for premise, hyp, expect in pairs:
        p = ref.probs(premise, hyp)
        top = max(p, key=p.get)
        app_s = f"  app={app_entail(premise, hyp):.3f}" if app_entail else ""
        print(f"  expect {expect:13s} top={top:13s} {json.dumps({k: round(v, 3) for k, v in p.items()})}{app_s}")

    rows = [r for r in csv.DictReader(open(ROOT / "eval" / "fundqa_dev.csv", encoding="utf-8"))
            if r["category"] in {"text", "mixed"}]
    stats = {"claims": 0, "ref": 0, "sent": 0, "app": 0}
    engine = get_engine()
    with engine.connect() as conn:
        for row in rows:
            result = answer_question(row["question"], conn)
            conn.rollback()
            print("\n" + "=" * 78)
            print(f"Q: {row['question']}")
            print(f"status={result.get('status')} route={result.get('route')} "
                  f"g3={json.dumps((result.get('gates') or {}).get('g3'))}")
            for i, claim in enumerate(result.get("claims") or []):
                cited = [c for c in claim.get("citations") or [] if c.get("type") == "passage"]
                if not cited:
                    continue
                hyp = claim.get("text") or ""
                stats["claims"] += 1
                print(f"\n  claim {i}: {hyp[:220]}")
                ref_best, sent_scores, app_best = 0.0, [], 0.0
                for cite in cited:
                    premise = cite.get("text") or ""
                    score, probs, window = ref.best(premise, hyp)
                    ref_best = max(ref_best, score)
                    print(f"    passage {cite.get('passage_id')} section={cite.get('section')} "
                          f"chars={len(premise)} tokens={ref.tokens(premise)} windows={len(ref.windows(premise))}")
                    print(f"      ref best probs={json.dumps({k: round(v, 3) for k, v in probs.items()})}")
                    print(f"      best window: {window[:160]!r}")
                    if app_entail:
                        try:
                            a = float(app_entail(premise, hyp))
                            app_best = max(app_best, a)
                            print(f"      app entailment(full passage) = {a:.3f}")
                        except Exception as exc:  # noqa: BLE001
                            print(f"      app entailment raised {exc!r}")
                for sentence in _sentences(hyp):
                    s = max(ref.best(c.get("text") or "", sentence)[0] for c in cited)
                    sent_scores.append(s)
                sent_min = min(sent_scores) if sent_scores else 0.0
                print(f"    -> ref={ref_best:.3f}  sent(min of {len(sent_scores)})={sent_min:.3f}  app={app_best:.3f}")
                stats["ref"] += ref_best >= 0.5
                stats["sent"] += sent_min >= 0.5
                stats["app"] += app_best >= 0.5

    n = stats["claims"] or 1
    print("\n" + "=" * 78)
    print("SUMMARY (claims that cite passages, G3 would keep at >= 0.5)")
    print(f"  claims scored: {stats['claims']}")
    print(f"  ref  (whole claim, best window): {stats['ref']}/{stats['claims']} ({stats['ref'] / n:.0%})")
    print(f"  sent (each sentence, min):      {stats['sent']}/{stats['claims']} ({stats['sent'] / n:.0%})")
    print(f"  app  (app.nli.entailment):      {stats['app']}/{stats['claims']} ({stats['app'] / n:.0%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
