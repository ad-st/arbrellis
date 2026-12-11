#!/usr/bin/env python3
"""Local label generation and semantic ranking for knowledge capture."""

from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from pathlib import Path
from dataclasses import dataclass
from typing import Callable

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoModelForSeq2SeqLM, AutoTokenizer

from semantic_map import CACHE, Encoder


T5_MODEL = "google/t5gemma-b-b-prefixlm-it"
QWEN_MODEL = "Qwen/Qwen3-0.6B"
BGE_MODEL = "BAAI/bge-large-en-v1.5"
T5_REVISION = "f0debd90994f48ce76b61fff03330b353c00eafc"
QWEN_REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"
CAPTION_VERSION = 1
ProgressCallback = Callable[[str, str], None]
ModelSetupProgressCallback = Callable[[str, str, dict[str, object] | None], None]

# Pinned-model download sizes. They are deliberately marked as estimates in the
# UI because Hub metadata and small tokenizer/config files can change without
# changing the actual weights used by Arbrellis.
MODEL_DOWNLOAD_BYTES = {
    "qwen": 1_250_000_000,
    "bge": 1_200_000_000,
    "t5gemma": 2_000_000_000,
}


def _cache_bytes(roots: tuple[Path, ...]) -> int:
    """Return unique bytes currently present below model cache roots."""
    total = 0
    seen: set[tuple[int, int]] = set()
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            identity = (stat.st_dev, stat.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            total += stat.st_size
    return total


class ModelSetupMonitor:
    """Sample model-cache growth while a blocking loader downloads/prepares it."""

    def __init__(
        self,
        stage: str,
        roots: tuple[Path, ...],
        expected_bytes: int,
        progress: ModelSetupProgressCallback,
    ) -> None:
        self.stage = stage
        self.roots = roots
        self.expected_bytes = expected_bytes
        self.progress = progress
        self.started = time.monotonic()
        self._last_time = self.started
        self._last_bytes = _cache_bytes(roots)
        self._speed = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._sample,
            name=f"model-transfer-{stage}",
            daemon=True,
        )

    def _details(self, current: int, phase: str) -> dict[str, object]:
        total = max(self.expected_bytes, current)
        return {
            "downloaded_bytes": current,
            "total_bytes": total,
            "bytes_per_second": round(self._speed),
            "elapsed_seconds": round(time.monotonic() - self.started),
            "phase": phase,
            "total_is_estimate": True,
        }

    def start(self) -> None:
        phase = "loading" if self._last_bytes >= self.expected_bytes * 0.96 else "connecting"
        self.progress(self.stage, "running", self._details(self._last_bytes, phase))
        self._thread.start()

    def _sample(self) -> None:
        while not self._stop.wait(0.5):
            now = time.monotonic()
            current = _cache_bytes(self.roots)
            elapsed = max(now - self._last_time, 0.001)
            instant = max(0, current - self._last_bytes) / elapsed
            self._speed = instant if self._speed == 0 else (self._speed * 0.65 + instant * 0.35)
            age = now - self.started
            if current >= self.expected_bytes * 0.96:
                phase = "loading"
            elif instant > 1024 or self._speed > 1024:
                phase = "downloading"
            elif age < 3:
                phase = "connecting"
            else:
                phase = "waiting"
            self.progress(self.stage, "running", self._details(current, phase))
            self._last_time = now
            self._last_bytes = current

    def finish(self, success: bool) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        current = _cache_bytes(self.roots)
        state = "complete" if success else "failed"
        details = self._details(current, "ready" if success else "failed")
        if success:
            details["downloaded_bytes"] = details["total_bytes"]
            details["bytes_per_second"] = 0
        self.progress(self.stage, state, details)


def label_prompt(text: str) -> str:
    return (
        f'"{text}"\n'
        "Use 3 words to answer following question: what is the closest concept "
        "matching this sentence? Output only the answer."
    )


def caption_prompt(text: str) -> str:
    return (
        f"<FACT>\n{text}\n</FACT>\n\n"
        "Summarize the FACT in one short sentence.\n"
        "Write the statement directly, without introductory phrases.\n"
        "Output only the sentence."
    )


def normalize_label(value: str) -> str:
    """Turn occasional conversational output into a stable graph label."""
    first_line = next((line.strip() for line in value.splitlines() if line.strip()), "")
    first_line = unicodedata.normalize("NFC", first_line)
    first_line = re.sub(
        r"^(?:the\s+)?(?:answer|concept|label)\s+is\s*:?\s*",
        "",
        first_line,
        flags=re.IGNORECASE,
    )
    words: list[str] = []
    word: list[str] = []
    for index, character in enumerate(first_line):
        category = unicodedata.category(character)
        next_is_letter_or_number = (
            index + 1 < len(first_line)
            and unicodedata.category(first_line[index + 1])[0] in {"L", "N"}
        )
        if category[0] in {"L", "N"}:
            word.append(character)
        elif category[0] == "M" and word:
            # Keep vowel signs and other combining marks with their script.
            word.append(character)
        elif (
            character in {"\u200c", "\u200d"}
            and word
            and unicodedata.category(word[-1])[0] in {"L", "M"}
            and index + 1 < len(first_line)
            and unicodedata.category(first_line[index + 1])[0] in {"L", "M"}
        ):
            # Word-internal joiners affect Persian and Indic script shaping.
            word.append(character)
        elif character in {"+", "#"} and word:
            # Technical names such as C++, C# and C++20 are distinct concepts.
            word.append(character)
        elif (
            category == "Pd" or character in {"'", "’", ".", "/"}
        ) and word and next_is_letter_or_number:
            word.append(character)
        elif (
            character == "."
            and not word
            and next_is_letter_or_number
            and (index == 0 or first_line[index - 1] != ".")
        ):
            word.append(character)
        else:
            if word:
                words.append("".join(word))
                word = []
    if word:
        words.append("".join(word))
    # Lowercasing can introduce combining characters; keep the result canonical.
    # Compatibility forms remain distinct: do not use NFKC or casefold here.
    return unicodedata.normalize("NFC", " ".join(words).lower()) or "untitled"


@dataclass
class KnowledgeAnalysis:
    label: str
    vector: np.ndarray
    candidates: list[dict[str, object]]
    agreement: bool
    timings_ms: dict[str, int]


class LocalKnowledgeModels:
    """Lazily load local models and serialize their inference."""

    def __init__(self, t5_enabled: bool | None = None) -> None:
        self._lock = threading.RLock()
        if t5_enabled is None:
            t5_enabled = os.environ.get("ARBRELLIS_ENABLE_T5GEMMA", "").lower() in {
                "1", "true", "yes", "on"
            }
        self.t5_enabled = t5_enabled
        self.t5_error: str | None = None
        self._t5_tokenizer = None
        self._t5_model = None
        self._qwen_tokenizer = None
        self._qwen_model = None
        self._encoder: Encoder | None = None

    @staticmethod
    def _snapshot_path(model_name: str, revision: str) -> Path:
        directory = f"models--{model_name.replace('/', '--')}"
        return CACHE / "huggingface" / directory / "snapshots" / revision

    @classmethod
    def _huggingface_model_cached(cls, model_name: str, revision: str) -> bool:
        snapshot = cls._snapshot_path(model_name, revision)
        if not (snapshot / "config.json").is_file():
            return False
        return any(path.is_file() for path in snapshot.glob("*.safetensors")) or any(
            path.is_file() for path in snapshot.glob("*.bin")
        )

    @staticmethod
    def _bge_cached() -> bool:
        if not CACHE.exists():
            return False
        return any(
            path.is_file() and "bge-large-en-v1.5" in str(path).lower()
            for path in CACHE.rglob("model.onnx")
        )

    def cache_status(self) -> dict[str, object]:
        """Report installed weights without causing network access."""
        qwen = self._qwen_model is not None or self._huggingface_model_cached(
            QWEN_MODEL, QWEN_REVISION
        )
        bge = self._encoder is not None or self._bge_cached()
        t5 = self._t5_model is not None or self._huggingface_model_cached(
            T5_MODEL, T5_REVISION
        )
        standard_ready = qwen and bge
        return {
            "profile": "enhanced" if self.t5_enabled else "standard",
            "standard_ready": standard_ready,
            "ready": standard_ready and (not self.t5_enabled or t5),
            "enhanced_ready": standard_ready and t5,
            "models": {
                "qwen": {"cached": qwen, "name": QWEN_MODEL},
                "bge": {"cached": bge, "name": BGE_MODEL},
                "t5gemma": {"cached": t5, "name": T5_MODEL},
            },
        }

    @staticmethod
    def _setup_cache_roots(stage: str) -> tuple[Path, ...]:
        if stage == "qwen":
            return (CACHE / "huggingface" / "models--Qwen--Qwen3-0.6B",)
        if stage == "bge":
            return (CACHE / "models--qdrant--bge-large-en-v1.5-onnx",)
        if stage == "t5gemma":
            return (CACHE / "huggingface" / "models--google--t5gemma-b-b-prefixlm-it",)
        raise ValueError(f"Unknown model setup stage: {stage}")

    def _prepare_stage(
        self,
        stage: str,
        loader: Callable[[], None],
        progress: ModelSetupProgressCallback | None,
    ) -> None:
        monitor = None
        if progress:
            monitor = ModelSetupMonitor(
                stage,
                self._setup_cache_roots(stage),
                MODEL_DOWNLOAD_BYTES[stage],
                progress,
            )
            monitor.start()
        try:
            loader()
        except Exception:
            if monitor:
                monitor.finish(False)
            raise
        if monitor:
            monitor.finish(True)

    def prepare(
        self,
        include_t5: bool,
        progress: ModelSetupProgressCallback | None = None,
    ) -> None:
        """Download/load the selected model profile before the first integration."""
        with self._lock:
            self.t5_enabled = include_t5
            self.t5_error = None
            self._prepare_stage("qwen", self._load_qwen, progress)
            self._prepare_stage("bge", self._load_encoder, progress)
            if include_t5:
                def load_t5() -> None:
                    if not self._load_t5():
                        raise RuntimeError(self.t5_error or "T5Gemma could not be loaded.")

                self._prepare_stage("t5gemma", load_t5, progress)
            elif progress:
                progress("t5gemma", "disabled", None)

    @staticmethod
    def check_t5_access() -> dict[str, object]:
        """Verify local Hugging Face credentials without exposing the token."""
        try:
            from huggingface_hub import HfApi, get_token

            token = get_token()
            if not token:
                return {
                    "available": False,
                    "authenticated": False,
                    "message": "No Hugging Face login was found. Run `hf auth login` first.",
                }
            HfApi(token=token).model_info(T5_MODEL, revision=T5_REVISION)
            return {
                "available": True,
                "authenticated": True,
                "message": "T5Gemma access is ready.",
            }
        except Exception as error:
            return {
                "available": False,
                "authenticated": True,
                "message": (
                    "T5Gemma is still gated for this account. Accept its license on "
                    "Hugging Face, then check again."
                ),
                "detail": type(error).__name__,
            }

    def _load_encoder(self) -> None:
        if self._encoder is None:
            self._encoder = Encoder(BGE_MODEL)

    def _load_qwen(self) -> None:
        if self._qwen_model is not None:
            return
        cache = CACHE / "huggingface"
        torch.set_num_threads(4)
        print("Loading Qwen for local concept generation...", flush=True)
        self._qwen_tokenizer = AutoTokenizer.from_pretrained(
            QWEN_MODEL, revision=QWEN_REVISION, cache_dir=cache
        )
        self._qwen_model = AutoModelForCausalLM.from_pretrained(
            QWEN_MODEL, revision=QWEN_REVISION, cache_dir=cache, dtype=torch.float32
        ).eval()

    def _load_t5(self) -> bool:
        if not self.t5_enabled or self.t5_error:
            return False
        if self._t5_model is not None:
            return True
        try:
            cache = CACHE / "huggingface"
            print("Loading optional T5Gemma model...", flush=True)
            self._t5_tokenizer = AutoTokenizer.from_pretrained(
                T5_MODEL, revision=T5_REVISION, cache_dir=cache
            )
            self._t5_model = AutoModelForSeq2SeqLM.from_pretrained(
                T5_MODEL, revision=T5_REVISION, cache_dir=cache, dtype=torch.float32
            ).eval()
            return True
        except Exception as error:
            self.t5_error = str(error)
            print(f"T5Gemma unavailable; continuing with Qwen: {error}", flush=True)
            return False

    def embed(self, texts: list[str]) -> np.ndarray:
        with self._lock:
            self._load_encoder()
            assert self._encoder is not None
            return self._encoder.encode(texts)

    def _t5_label(self, prompt: str) -> str:
        assert self._t5_tokenizer is not None and self._t5_model is not None
        inputs = self._t5_tokenizer.apply_chat_template(
            [{"role": "user", "content": prompt}],
            add_generation_prompt=True,
            tokenize=True,
            return_dict=True,
            return_tensors="pt",
        )
        with torch.inference_mode():
            output = self._t5_model.generate(
                **inputs, max_new_tokens=12, do_sample=False
            )
        return self._t5_tokenizer.decode(output[0], skip_special_tokens=True).strip()

    def caption_fact(self, text: str) -> str:
        """Create the secondary caption shown only inside expanded concepts."""
        with self._lock:
            if not self._load_t5():
                self._load_qwen()
                return self._qwen_generate(caption_prompt(text), max_new_tokens=32)
            inputs = self._t5_tokenizer.apply_chat_template(
                [{"role": "user", "content": caption_prompt(text)}],
                add_generation_prompt=True,
                tokenize=True,
                return_dict=True,
                return_tensors="pt",
            )
            with torch.inference_mode():
                output = self._t5_model.generate(
                    **inputs, max_new_tokens=32, do_sample=False
                )
            return self._t5_tokenizer.decode(
                output[0], skip_special_tokens=True
            ).strip()

    def _qwen_generate(self, prompt: str, max_new_tokens: int = 12) -> str:
        assert self._qwen_tokenizer is not None and self._qwen_model is not None
        formatted = self._qwen_tokenizer.apply_chat_template(
            [{"role": "user", "content": prompt}],
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        inputs = self._qwen_tokenizer(formatted, return_tensors="pt")
        with torch.inference_mode():
            output = self._qwen_model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                pad_token_id=self._qwen_tokenizer.eos_token_id,
            )
        prompt_length = inputs["input_ids"].shape[1]
        return self._qwen_tokenizer.decode(
            output[0, prompt_length:], skip_special_tokens=True
        ).strip()

    def analyze(
        self, text: str, progress: ProgressCallback | None = None
    ) -> KnowledgeAnalysis:
        with self._lock:
            prompt = label_prompt(text)

            t5_raw = None
            t5_ms = 0
            if self.t5_enabled:
                if progress:
                    progress("t5gemma", "running")
                started = time.perf_counter()
                if self._load_t5():
                    t5_raw = self._t5_label(prompt)
                    t5_ms = round((time.perf_counter() - started) * 1000)
                if progress:
                    progress("t5gemma", "complete" if t5_raw else "disabled")
            elif progress:
                progress("t5gemma", "disabled")

            if progress:
                progress("qwen", "running")
            started = time.perf_counter()
            self._load_qwen()
            qwen_raw = self._qwen_generate(prompt)
            qwen_ms = round((time.perf_counter() - started) * 1000)
            if progress:
                progress("qwen", "complete")

            qwen_label = normalize_label(qwen_raw)
            generated = [("qwen", qwen_raw, qwen_label)]
            if t5_raw is not None:
                generated.insert(0, ("t5gemma", t5_raw, normalize_label(t5_raw)))
            unique_labels = list(dict.fromkeys(item[2] for item in generated))
            if progress:
                progress("bge", "running")
            started = time.perf_counter()
            vectors = self.embed([text, *unique_labels])
            bge_ms = round((time.perf_counter() - started) * 1000)
            if progress:
                progress("bge", "complete")
            scores = {
                label: float(vectors[0] @ vectors[index + 1])
                for index, label in enumerate(unique_labels)
            }
            agreement = len(unique_labels) == 1
            selected = unique_labels[0] if agreement else max(unique_labels, key=scores.get)
            candidates = [
                {
                    "model": model,
                    "raw": raw,
                    "label": label,
                    "similarity": round(scores[label], 4),
                    "selected": selected == label,
                }
                for model, raw, label in generated
            ]
            timings = {"qwen": qwen_ms, "bge_large": bge_ms}
            if t5_raw is not None:
                timings["t5gemma"] = t5_ms
            return KnowledgeAnalysis(
                label=selected,
                vector=vectors[0].astype(np.float32),
                candidates=candidates,
                agreement=agreement,
                timings_ms=timings,
            )

    def embed_with_label(
        self,
        text: str,
        label: str,
        progress: ProgressCallback | None = None,
    ) -> KnowledgeAnalysis:
        """Refresh semantic evidence while preserving an already assigned label."""
        if progress:
            progress("bge", "running")
        started = time.perf_counter()
        vector = self.embed([text])[0].astype(np.float32)
        bge_ms = round((time.perf_counter() - started) * 1000)
        if progress:
            progress("bge", "complete")
        return KnowledgeAnalysis(
            label=label,
            vector=vector,
            candidates=[],
            agreement=True,
            timings_ms={"bge_large": bge_ms},
        )
