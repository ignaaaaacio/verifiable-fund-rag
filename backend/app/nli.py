"""ONNX entailment for gate G3. The model loads on the first call."""

from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path

from app.config import get_settings
from app.embed import cache_dir

# Ready ONNX export of cross-encoder/nli-deberta-v3-xsmall. Checked on Hugging Face
# before use: config.json id2label, tokenizer.json, and onnx/model_quantized.onnx.
ONNX_REPO = "Xenova/nli-deberta-v3-xsmall"
_FILES = ("config.json", "tokenizer.json", "onnx/model_quantized.onnx")
_WINDOW_TOKENS = 350
_YES_NO = re.compile(r"^(?:yes|no)\.\s*", re.IGNORECASE)
_LEAD_IN = re.compile(
    r"^(?:the prospectus|the filing|the fund|it)\s+(?:says|states)(?:\s+that)?\s*",
    re.IGNORECASE,
)

_scorer = None
_count_tokenizer = None
_lock = threading.Lock()


class _Scorer:
    def __init__(self, session, tokenizer, entailment_index: int, limit: int):
        self.session = session
        self.tokenizer = tokenizer
        self.entailment_index = entailment_index
        self.limit = limit

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        """Score each pair as given. Windowing is done before this call."""
        if not pairs:
            return []
        import numpy as np

        encoded = [self.tokenizer.encode(premise, hypothesis) for premise, hypothesis in pairs]
        width = max(len(item.ids) for item in encoded)
        ids = np.zeros((len(encoded), width), dtype=np.int64)
        mask = np.zeros((len(encoded), width), dtype=np.int64)
        for row, item in enumerate(encoded):
            length = min(len(item.ids), self.limit)
            ids[row, :length] = item.ids[:length]
            mask[row, :length] = item.attention_mask[:length]
        logits = self.session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        return [_entailment_probability(row, self.entailment_index) for row in logits]


def warm_up() -> None:
    """Download and load the NLI model once."""
    _get()


def model_cached() -> bool:
    folder = _folder()
    return all((folder / name).is_file() for name in _FILES)


def entailment(premise: str, hypothesis: str, fund_name: str | None = None) -> float:
    """Best score of the cleaned hypothesis against the passage's premise windows."""
    hyp = clean_hypothesis(hypothesis)
    windows = [prefix_premise(window, fund_name) for window in premise_windows(premise)]
    scores = entailment_batch([(window, hyp) for window in windows])
    return max(scores) if scores else 0.0


def entailment_batch(pairs: list[tuple[str, str]]) -> list[float]:
    """Score every pair in one onnxruntime call. Pairs are already windowed."""
    return _get().score(pairs)


def sentences(text: str) -> list[str]:
    """Split on sentence boundaries. A figure such as 5.75% stays in its sentence."""
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return []
    parts = re.split(r"(?<=[.!?])\s+", collapsed)
    return [part.strip() for part in parts if part.strip()]


def clean_hypothesis(text: str) -> str:
    """Drop a leading Yes/No and a leading 'says/states' phrase. Keep every number."""
    cleaned = " ".join((text or "").split())
    cleaned = _YES_NO.sub("", cleaned, count=1)
    cleaned = _LEAD_IN.sub("", cleaned, count=1)
    return cleaned.strip()


def prefix_premise(window: str, fund_name: str | None) -> str:
    """Name the fund the passage was filed for, then the window."""
    name = " ".join((fund_name or "").split())
    if not name:
        return window
    return f"The Fund is {name}. {window}"


def premise_windows(text: str) -> list[str]:
    """Sliding windows of 1–3 sentences, plus the whole passage when it is short."""
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return [""]
    parts = sentences(collapsed)
    windows: list[str] = []
    seen: set[str] = set()
    for size in (1, 2, 3):
        for start in range(0, max(0, len(parts) - size + 1)):
            window = " ".join(parts[start : start + size])
            if window not in seen:
                seen.add(window)
                windows.append(window)
    if token_count(collapsed) <= _WINDOW_TOKENS and collapsed not in seen:
        windows.append(collapsed)
    return windows or [collapsed]


def token_count(text: str) -> int:
    tokenizer = _counting_tokenizer()
    if tokenizer is None:
        return len(re.findall(r"\S+", text or ""))
    return len(tokenizer.encode(text or "").ids)


def _get() -> _Scorer:
    global _scorer
    if _scorer is None:
        with _lock:
            if _scorer is None:
                _scorer = _load()
    return _scorer


def _load() -> _Scorer:
    import onnxruntime as ort
    from tokenizers import Tokenizer

    folder = _folder()
    _ensure_files(folder)
    config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        str(folder / "onnx" / "model_quantized.onnx"),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    limit = int(config.get("max_position_embeddings") or 512)
    return _Scorer(session, tokenizer, _entailment_index(config), limit)


def _folder() -> Path:
    path = cache_dir().parent / "nli"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ensure_files(folder: Path) -> None:
    if all((folder / name).is_file() for name in _FILES):
        return
    from huggingface_hub import hf_hub_download

    repo = _onnx_repo(get_settings().nli_model)
    for name in _FILES:
        hf_hub_download(repo, name, local_dir=str(folder))


def _onnx_repo(name: str) -> str:
    if name in {"cross-encoder/nli-deberta-v3-xsmall", ONNX_REPO}:
        return ONNX_REPO
    return name


def _entailment_index(config: dict) -> int:
    labels = {int(key): str(value).lower() for key, value in config["id2label"].items()}
    for index, name in labels.items():
        if name == "entailment":
            return index
    raise RuntimeError("NLI config.json has no entailment label")


def _entailment_probability(logits, index: int) -> float:
    values = [float(item) for item in logits]
    peak = max(values)
    scaled = [math.exp(value - peak) for value in values]
    total = sum(scaled)
    if total == 0:
        return 0.0
    return scaled[index] / total


def _counting_tokenizer():
    """The sentencepiece tokenizer when its file is already on disk. Does not load ONNX."""
    global _count_tokenizer
    if _scorer is not None:
        return _scorer.tokenizer
    path = _folder() / "tokenizer.json"
    if not path.is_file():
        return None
    if _count_tokenizer is None:
        from tokenizers import Tokenizer

        _count_tokenizer = Tokenizer.from_file(str(path))
    return _count_tokenizer
