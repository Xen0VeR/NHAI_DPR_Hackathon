"""GLM-OCR adapter (spec sections 6.3 and 8.3): scanned tables and title blocks.

Model: ``zai-org/GLM-OCR`` (0.9B, MIT licence), run **locally** through
``transformers`` (``GlmOcrForConditionalGeneration``). The ``glmocr`` SDK from
PyPI is deliberately *not* used: its packaged default configuration sends the
page to the hosted Zhipu/Z.ai API (``pipeline.maas.enabled: true``) and its
self-hosted mode only does layout parsing through a separate vLLM server.

What the model really offers (model card, checked against the weights):

* three fixed prompts: ``Text Recognition:``, ``Formula Recognition:`` and
  ``Table Recognition:`` (the table comes back as HTML);
* an information extraction prompt that carries a JSON object with empty
  values; the model answers with the same object filled in.

Measured behaviour of the extraction prompt, which shapes ``extract`` below:
the model matches JSON *keys against the labels printed on the page*. A key
that names a printed label (``"DRG. NO."``) is read correctly; a key that only
describes the field (``"drawing_no"``) is often filled with the wrong cell, and
a key with nothing to match is filled with a neighbouring value. So ``extract``

1. reads the page text (``Text Recognition:``),
2. swaps each schema field for the label printed on the page (through the
   ``labels`` aliases of the field) and gives every *other* printed label its
   own key, so that no value is left without a home,
3. keeps a value only when it also occurs in the page text of step 1.

A field with no matching printed label comes back as ``None``. Nothing is ever
filled in by code.

Two ways to run the model:

* ``inprocess``: torch and transformers are importable in this interpreter;
* ``worker``: a child process of a dedicated venv (``.venvs/glmocr``) that
  runs this same file as a script and speaks JSON lines on stdin/stdout.

Importing this module never imports torch or transformers.
"""
from __future__ import annotations

import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

try:
    from .base import ModelUnavailable
    from .cache import cached_call, file_sha256
except ImportError:  # executed as the worker script inside the model venv
    class ModelUnavailable(RuntimeError):  # type: ignore[no-redef]
        pass

    cached_call = file_sha256 = None  # type: ignore[assignment]

_REPO_ROOT = Path(__file__).resolve().parents[3]

ADAPTER_REV = "a1"          # bump when prompts or post-processing change (part of the cache key)
TEXT_PROMPT = "Text Recognition:"
TABLE_PROMPT = "Table Recognition:"
FORMULA_PROMPT = "Formula Recognition:"
# Wording of the model card for information extraction ("output the information
# in the image in the following JSON format").
EXTRACT_PROMPT = "请按下列JSON格式输出图中信息:\n"

DEFAULTS: dict[str, Any] = {
    "model_id": "zai-org/GLM-OCR",
    "revision": "2e85a62840ccac27daa451df36c736c4636b8628",   # pinned commit of the weights
    "model_path": None,          # local folder with the weights; overrides model_id/revision
    "backend": "auto",           # auto | inprocess | worker
    "python": str(_REPO_ROOT / ".venvs" / "glmocr" / "bin" / "python"),   # worker interpreter
    "device": "auto",            # auto (cuda, else unavailable) | cuda | cuda:N | cpu
    "dtype": "auto",             # auto (bfloat16 on cuda, float32 on cpu) | bfloat16 | float16 | float32
    "allow_download": False,     # False: never touch the network, weights must be in the HF cache
    "max_new_tokens": 8192,      # table / text calls
    "extract_max_new_tokens": 2048,
    "max_pixels": 9_633_792,     # the processor's own limit; larger images are scaled down first
    "repetition_penalty": 1.0,   # 1.0 = plain greedy decoding (table cells repeat legitimately)
    "semantic_pass": False,      # extract: second, unanchored try for fields with no printed label
    "min_text_confidence": 0.85, # extract: below this mean token probability the page text is not
                                 # trusted (a blank page is "read" as invented prose at about 0.75)
    "max_decoy_labels": 40,
    "label_aliases": {           # printed labels per schema field (compared without case/punctuation)
        "drawing_no": ["DRG. NO.", "DRG NO", "DRAWING NO.", "DRAWING NO", "DWG. NO.", "DWG NO",
                       "DRAWING NUMBER", "DRG. NUMBER"],
        "title": ["TITLE", "DRAWING TITLE", "TITLE OF DRAWING"],
        "revision": ["REV", "REV.", "REVISION", "REV. NO.", "REV NO", "REVISION NO."],
    },
    "worker_start_timeout": 300.0,
    "call_timeout": 600.0,
    "worker_log": None,          # file for the worker's stderr (default: a temp file)
}


# ----------------------------------------------------------------------------
# Engine: the only part that touches torch / transformers
# ----------------------------------------------------------------------------
class _Engine:
    """Loads GLM-OCR and runs one greedy generation per call."""

    def __init__(self, cfg: dict):
        try:
            import torch
            import transformers
        except Exception as exc:  # pragma: no cover - depends on the environment
            raise ModelUnavailable(f"GLM-OCR needs torch and transformers>=5.3: {exc}") from exc
        try:
            from transformers import AutoProcessor, GlmOcrForConditionalGeneration
        except Exception as exc:
            raise ModelUnavailable(
                f"transformers {transformers.__version__} has no GlmOcrForConditionalGeneration "
                f"(needs >=5.3): {exc}") from exc

        device = cfg["device"]
        if device == "auto":
            if not torch.cuda.is_available():
                raise ModelUnavailable(
                    "GLM-OCR: no CUDA GPU visible (device=auto). Use the PP-StructureV3 fallback, "
                    "or set device: cpu to force slow CPU inference.")
            device = "cuda"
        elif device.startswith("cuda") and not torch.cuda.is_available():
            raise ModelUnavailable(f"GLM-OCR: device {device} requested but CUDA is not available")
        dtype_name = cfg["dtype"]
        if dtype_name == "auto":
            dtype_name = "bfloat16" if device.startswith("cuda") else "float32"
        dtype = getattr(torch, dtype_name)

        source = cfg["model_path"] or cfg["model_id"]
        kwargs: dict[str, Any] = {"local_files_only": not cfg["allow_download"]}
        if not cfg["model_path"] and cfg["revision"]:
            kwargs["revision"] = cfg["revision"]
        try:
            self.processor = AutoProcessor.from_pretrained(source, **kwargs)
            # use_kernels=False: transformers 5.27 would otherwise fetch compiled
            # "hub kernels" (kernels-community/*) from the network at load time.
            try:
                model = GlmOcrForConditionalGeneration.from_pretrained(
                    source, dtype=dtype, use_kernels=False, **kwargs)
            except TypeError:
                model = GlmOcrForConditionalGeneration.from_pretrained(source, dtype=dtype, **kwargs)
            self.model = model.to(device).eval()
        except ModelUnavailable:
            raise
        except ImportError as exc:      # e.g. the processor needs torchvision
            raise ModelUnavailable("GLM-OCR: a package needed by the processor is missing in this "
                                   f"interpreter: {' '.join(str(exc).split())[:300]}") from exc
        except Exception as exc:
            hint = "" if cfg["allow_download"] else (
                " Weights are looked up offline only; download once with "
                f"`hf download {cfg['model_id']} --revision {cfg['revision']}` or set allow_download: true.")
            raise ModelUnavailable(f"GLM-OCR weights could not be loaded from {source!r}: "
                                   f"{type(exc).__name__}: {exc}.{hint}") from exc
        if device.startswith("cuda"):
            try:  # a tiny op proves that this torch build supports the GPU
                (torch.ones(8, device=device) * 2).sum().item()
            except Exception as exc:
                raise ModelUnavailable(f"GLM-OCR: torch cannot run on {device}: {exc}") from exc
        self.torch = torch
        self.device = device
        self.dtype_name = dtype_name
        self.max_pixels = int(cfg["max_pixels"])
        self.repetition_penalty = float(cfg["repetition_penalty"])
        self._info = {
            "backend": "inprocess", "device": device, "dtype": dtype_name,
            "torch": torch.__version__, "transformers": transformers.__version__,
            "source": str(source), "revision": None if cfg["model_path"] else cfg["revision"],
        }
        self._lock = threading.Lock()

    def info(self) -> dict:
        return dict(self._info)

    def generate(self, image_path: str, prompt: str, max_new_tokens: int) -> dict:
        from PIL import Image

        torch = self.torch
        with Image.open(image_path) as opened:
            image = opened.convert("RGB")
        if image.width * image.height > self.max_pixels:
            scale = (self.max_pixels / (image.width * image.height)) ** 0.5
            image = image.resize((max(28, int(image.width * scale)), max(28, int(image.height * scale))),
                                 Image.BICUBIC)
        messages = [{"role": "user", "content": [{"type": "image", "image": image},
                                                 {"type": "text", "text": prompt}]}]
        with self._lock:
            t0 = time.perf_counter()
            inputs = self.processor.apply_chat_template(
                messages, tokenize=True, add_generation_prompt=True,
                return_dict=True, return_tensors="pt").to(self.model.device)
            inputs.pop("token_type_ids", None)
            n_in = int(inputs["input_ids"].shape[1])
            gen_kwargs: dict[str, Any] = dict(max_new_tokens=int(max_new_tokens), do_sample=False,
                                              output_scores=True, return_dict_in_generate=True)
            if self.repetition_penalty != 1.0:
                gen_kwargs["repetition_penalty"] = self.repetition_penalty
            with torch.inference_mode():
                out = self.model.generate(**inputs, **gen_kwargs)
                seq = out.sequences[0, n_in:]
                scores = self.model.compute_transition_scores(
                    out.sequences, out.scores, normalize_logits=True)[0]
                probs = scores.float().exp().tolist()
            ids = seq.tolist()
            tokenizer = self.processor.tokenizer
            special = set(tokenizer.all_special_ids)
            eos = self.model.generation_config.eos_token_id
            eos_ids = set(eos if isinstance(eos, (list, tuple)) else [eos])
            stopped = bool(ids) and (ids[-1] in eos_ids or ids[-1] in special)
            keep = [(i, p) for i, p in zip(ids, probs) if i not in special]
            pieces = [tokenizer.decode([i]) for i, _ in keep]
            text = tokenizer.decode([i for i, _ in keep], skip_special_tokens=True)
            seconds = time.perf_counter() - t0
        return {
            "text": text,
            "pieces": pieces,                       # per-token text, parallel to token_probs
            "token_probs": [round(float(p), 5) for _, p in keep],
            "truncated": not stopped,               # ran into max_new_tokens before the end token
            "input_tokens": n_in, "output_tokens": len(ids), "seconds": round(seconds, 3),
        }

    def close(self) -> None:
        try:
            del self.model
            if self.device.startswith("cuda"):
                self.torch.cuda.empty_cache()
        except Exception:
            pass


class _WorkerClient:
    """Same interface as ``_Engine``; the model lives in a child process.

    The child runs ``script`` (this file by default) with ``--worker`` and a
    JSON config, answers one JSON line per request line, and writes everything
    else to a log file. ``ppstructure.py`` reuses this class with its own script.
    """

    def __init__(self, cfg: dict, script: str | None = None, worker_cfg: dict | None = None,
                 label: str = "GLM-OCR", env: dict | None = None):
        python = cfg["python"]
        self._label = label
        if not python or not Path(python).exists():
            raise ModelUnavailable(
                f"{label} worker interpreter not found: {python!r}. Create that venv with the model "
                "packages, or point cfg['python'] at an interpreter that has them.")
        log_path = cfg.get("worker_log") or os.path.join(
            tempfile.gettempdir(), f"dprcheck_{re.sub(r'[^a-z0-9]+', '', label.lower())}_worker_{os.getpid()}.log")
        self._log_path = log_path
        child_env = dict(os.environ)
        child_env.update({"HF_HUB_DISABLE_TELEMETRY": "1", "TOKENIZERS_PARALLELISM": "false",
                          "PYTHONUNBUFFERED": "1"})
        if not cfg.get("allow_download"):
            child_env.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        child_env.update(env if env is not None else {"USE_HUB_KERNELS": "NO"})
        if worker_cfg is None:
            worker_cfg = {k: cfg[k] for k in ("model_id", "revision", "model_path", "device", "dtype",
                                              "allow_download", "max_pixels", "repetition_penalty")}
        self._log = open(log_path, "ab")
        try:
            # -I: isolated mode, so nothing next to the script can shadow a library module
            self._proc = subprocess.Popen(
                [python, "-I", str(Path(script or __file__).resolve()), "--worker", json.dumps(worker_cfg)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log, env=child_env,
                text=True, bufsize=1)
        except OSError as exc:
            self._log.close()
            raise ModelUnavailable(f"{label} worker could not be started: {exc}") from exc
        self._lock = threading.Lock()
        self._call_timeout = float(cfg["call_timeout"])
        ready = self._read(float(cfg["worker_start_timeout"]))
        if not ready.get("ok"):
            self.close()
            raise ModelUnavailable(f"{label} worker failed to load: {ready.get('error')}")
        self._info = dict(ready.get("info") or {}, backend="worker", python=python)

    def _read(self, timeout: float) -> dict:
        box: dict[str, Any] = {}

        def reader():
            try:
                box["line"] = self._proc.stdout.readline()
            except Exception as exc:  # pragma: no cover
                box["exc"] = exc

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            self._proc.kill()
            return {"ok": False, "error": f"no answer from the worker within {timeout:.0f} s"}
        line = box.get("line") or ""
        if not line:
            return {"ok": False, "error": f"worker exited (code {self._proc.poll()}): {self._log_tail()}"}
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return {"ok": False, "error": f"unreadable worker answer: {line[:200]!r}"}

    def _log_tail(self, n: int = 600) -> str:
        try:
            self._log.flush()
            data = Path(self._log_path).read_bytes()[-n:]
            return " ".join(data.decode("utf-8", "replace").split())
        except Exception:
            return ""

    def info(self) -> dict:
        return dict(self._info)

    def request(self, message: dict) -> Any:
        """Send one request to the child and return its ``result``."""
        with self._lock:
            if self._proc.poll() is not None:
                raise RuntimeError(f"{self._label} worker is not running: {self._log_tail()}")
            self._proc.stdin.write(json.dumps(message) + "\n")
            self._proc.stdin.flush()
            answer = self._read(self._call_timeout)
        if not answer.get("ok"):
            raise RuntimeError(f"{self._label} worker error: {answer.get('error')}")
        return answer["result"]

    def generate(self, image_path: str, prompt: str, max_new_tokens: int) -> dict:
        return self.request({"op": "generate", "image_path": os.path.abspath(image_path),
                             "prompt": prompt, "max_new_tokens": max_new_tokens})

    def close(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        try:
            self._log.close()
        except Exception:
            pass


def _worker_main(argv: list[str]) -> int:
    """Child process loop: one JSON request per line in, one JSON answer per line out."""
    cfg = dict(DEFAULTS)
    cfg.update(json.loads(argv[0]) if argv else {})
    channel = os.fdopen(os.dup(1), "w", buffering=1)   # protocol channel = the real stdout
    os.dup2(2, 1)                                       # library prints go to stderr (the log)
    sys.stdout = sys.stderr

    def send(obj: dict) -> None:
        channel.write(json.dumps(obj) + "\n")
        channel.flush()

    try:
        engine = _Engine(cfg)
    except Exception as exc:
        send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    send({"ok": True, "info": engine.info()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            result = engine.generate(req["image_path"], req["prompt"], int(req["max_new_tokens"]))
            send({"ok": True, "result": result})
        except Exception as exc:
            send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


# ----------------------------------------------------------------------------
# Pure post-processing (no model, unit-testable)
# ----------------------------------------------------------------------------
class _TableHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[tuple[str, int, int]]]] = []
        self._row: list | None = None
        self._cell: list[str] | None = None
        self._span = (1, 1)

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self._end_row()
            if not self.tables:
                self.tables.append([])
            self._row = []
        elif tag in ("td", "th"):
            self._end_cell()
            if self._row is None:
                if not self.tables:
                    self.tables.append([])
                self._row = []
            a = dict(attrs)

            def span(name):
                try:
                    return max(1, min(int(a.get(name) or 1), 200))
                except ValueError:
                    return 1

            self._span = (span("colspan"), span("rowspan"))
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._end_cell()
        elif tag == "tr":
            self._end_row()
        elif tag == "table":
            self._end_row()

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def _end_cell(self):
        if self._cell is not None and self._row is not None:
            self._row.append((" ".join("".join(self._cell).split()), *self._span))
        self._cell = None

    def _end_row(self):
        self._end_cell()
        if self._row is not None and self.tables:
            if self._row:
                self.tables[-1].append(self._row)
        self._row = None


def _grid(raw_rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
    """Expand colspan / rowspan so that every row has the same number of cells.

    The text of a spanning cell stays in its first position; the other
    positions of the span are empty strings. Neighbouring cells are never merged.
    """
    grid: list[list[str]] = []
    pending: dict[int, int] = {}
    for raw in raw_rows:
        row: list[str] = []
        c = 0
        for text, cs, rs in raw:
            while pending.get(c, 0) > 0:
                row.append("")
                pending[c] -= 1
                c += 1
            for k in range(cs):
                row.append(text if k == 0 else "")
                if rs > 1:
                    pending[c] = rs - 1
                c += 1
        for col in sorted(k for k, v in pending.items() if v > 0 and k >= c):
            while len(row) < col:
                row.append("")
            row.append("")
            pending[col] -= 1
        grid.append(row)
    width = max((len(r) for r in grid), default=0)
    return [r + [""] * (width - len(r)) for r in grid]


def parse_tables(text: str, truncated: bool = False) -> list[list[list[str]]]:
    """All tables in a model answer (HTML, or a Markdown pipe table) as cell grids."""
    tables: list[list[list[str]]] = []
    if "<t" in text.lower():
        parser = _TableHTML()
        parser.feed(text)
        parser.close()
        parser._end_row()
        for raw in parser.tables:
            if truncated and raw:
                raw = raw[:-1]          # the last row may be cut off in the middle
            if raw:
                tables.append(_grid(raw))
    if not tables:
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("|") and line.endswith("|") and len(line) > 2:
                cells = [html.unescape(c.strip()) for c in line[1:-1].split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    continue
                rows.append(cells)
            elif rows:
                tables.append(rows)
                rows = []
        if rows:
            tables.append(rows)
        tables = [[r + [""] * (max(map(len, t)) - len(r)) for r in t] for t in tables]
    # a blank or photo page comes back as one empty cell: that is no table
    return [t for t in tables if any(cell.strip() for row in t for cell in row)]


def _label_key(s: str) -> str:
    """Comparison form of a printed label: upper case letters and digits only."""
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _squash(s: str) -> str:
    """Comparison form of a value: no whitespace, case folded."""
    return re.sub(r"\s+", "", s).casefold()


_LABEL_RE = re.compile(r"^\s*([^:：|]{1,40}?)\s*[:：]\s*(.*)$")


def printed_labels(transcript: str) -> tuple[list[str], list[str]]:
    """Labels found in a page transcript.

    Returns ``(colon_labels, short_lines)``: the texts printed in front of a
    colon (``DRG. NO.:``), in reading order, and every short line or table cell
    (candidates for labels printed without a colon).
    """
    colon: list[str] = []
    short: list[str] = []
    seen: set[str] = set()
    for line in transcript.splitlines():
        for seg in line.split("|"):
            seg = re.sub(r"</?[a-zA-Z][^>]*>", " ", seg).strip().strip("*#").strip()
            if not seg:
                continue
            m = _LABEL_RE.match(seg)
            if m:
                label = m.group(1).strip()
                key = _label_key(label)
                if key and re.search(r"[A-Za-z]", label) and len(label.split()) <= 5 and key not in seen:
                    seen.add(key)
                    colon.append(label)
            elif len(seg) <= 40:
                short.append(seg)
    return colon, short


def as_printed(value: str, transcript: str) -> str:
    """The value in the spelling of the page text (the model sometimes changes the case)."""
    tokens = value.split()
    if not tokens:
        return value
    m = re.search(r"\s*".join(re.escape(t) for t in tokens), transcript, flags=re.IGNORECASE)
    return " ".join(m.group(0).split()) if m else value


def parse_json_object(text: str) -> dict | None:
    """The JSON object of a model answer (code fences removed), or None."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 4) if xs else None


def _value_confidence(gen: dict, key: str, value: str) -> float | None:
    """Lowest token probability inside the JSON value of ``key`` (None if it cannot be located)."""
    pieces, probs = gen.get("pieces") or [], gen.get("token_probs") or []
    joined = "".join(pieces)
    if not pieces or len(pieces) != len(probs):
        return None
    at = joined.find(json.dumps(key, ensure_ascii=False))
    if at < 0:
        return None
    needle = json.dumps(value, ensure_ascii=False)[1:-1]
    start = joined.find(needle, at)
    if start < 0 or not needle:
        return None
    end, pos, low = start + len(needle), 0, None
    for piece, p in zip(pieces, probs):
        nxt = pos + len(piece)
        if nxt > start and pos < end:
            low = p if low is None else min(low, p)
        pos = nxt
    return None if low is None else round(low, 4)


def normalise_schema(schema: dict, aliases: dict[str, list[str]]) -> list[dict]:
    """Schema of the caller -> ordered field list with printed-label aliases.

    A schema value may be a description/type string, or a dict with optional
    ``description`` and ``labels`` (the labels printed on the page for this
    field). ``labels`` of the schema come first, then the configured aliases,
    then the field name itself.
    """
    fields = []
    for name, spec in schema.items():
        labels: list[str] = []
        if isinstance(spec, dict):
            labels += [str(x) for x in (spec.get("labels") or [])]
        labels += [str(x) for x in aliases.get(name, [])]
        labels.append(str(name))
        seen: set[str] = set()
        uniq = []
        for lab in labels:
            k = _label_key(lab)
            if k and k not in seen:
                seen.add(k)
                uniq.append(lab)
        fields.append({"name": str(name), "labels": uniq})
    return fields


# ----------------------------------------------------------------------------
# Adapter
# ----------------------------------------------------------------------------
class GlmOcr:
    """``OcrModel`` implementation on GLM-OCR."""

    name = "glm-ocr"

    def __init__(self, engine, cfg: dict):
        self._engine = engine
        self.cfg = cfg
        info = engine.info()
        rev = (info.get("revision") or Path(str(info.get("source", "local"))).name)[:12]
        self.version = f"{rev}-{info.get('dtype', '?')}-{ADAPTER_REV}"
        #: mean token probability of the last ``table`` / ``extract`` / ``text`` call
        #: (greedy decoding). It is the model's own number and it is NOT calibrated:
        #: wrong cells were seen with a value above 0.99. None before the first call.
        self.last_confidence: float | None = None
        #: details of the last call (per field source and token probability, truncation flag...)
        self.last_details: dict = {}

    # -- public ---------------------------------------------------------------
    def info(self) -> dict:
        return self._engine.info()

    def table(self, image_path: str) -> list[list[str]]:
        """Rows of cell strings of the (largest) table on the image, header row first."""
        out = self._cached("table", image_path, {"prompt": TABLE_PROMPT,
                                                 "max_new_tokens": self.cfg["max_new_tokens"]},
                           lambda: self._table(image_path))
        self.last_confidence = out.get("confidence")
        self.last_details = {k: v for k, v in out.items() if k != "rows"}
        return [list(r) for r in out["rows"]]

    def extract(self, image_path: str, schema: dict) -> dict:
        """Fill ``schema`` (field -> description, or field -> {"labels": [...]}) from the image.

        Every schema key is present in the answer; a value that is not printed
        under a matching label is None.
        """
        fields = normalise_schema(schema, self.cfg["label_aliases"])
        payload = {"prompt": EXTRACT_PROMPT, "fields": fields, "semantic_pass": bool(self.cfg["semantic_pass"]),
                   "min_text_confidence": self.cfg["min_text_confidence"],
                   "max_new_tokens": self.cfg["extract_max_new_tokens"],
                   "max_decoy_labels": self.cfg["max_decoy_labels"]}
        out = self._cached("extract", image_path, payload, lambda: self._extract(image_path, fields))
        self.last_confidence = out.get("confidence")
        self.last_details = {k: v for k, v in out.items() if k != "record"}
        return {f["name"]: out["record"].get(f["name"]) for f in fields}

    def text(self, image_path: str) -> str:
        """Plain transcript of the image (``Text Recognition:``)."""
        out = self._cached("text", image_path, {"prompt": TEXT_PROMPT,
                                                "max_new_tokens": self.cfg["max_new_tokens"]},
                           lambda: self._text(image_path))
        self.last_confidence = out.get("confidence")
        self.last_details = {k: v for k, v in out.items() if k != "text"}
        return out["text"]

    def close(self) -> None:
        self._engine.close()

    # -- internals ------------------------------------------------------------
    def _cached(self, kind: str, image_path: str, payload: dict, compute):
        payload = dict(payload, image=file_sha256(image_path), max_pixels=self.cfg["max_pixels"],
                       repetition_penalty=self.cfg["repetition_penalty"])
        return cached_call(self.name, self.version, kind, payload, compute, question=kind)

    def _text(self, image_path: str) -> dict:
        gen = self._engine.generate(image_path, TEXT_PROMPT, self.cfg["max_new_tokens"])
        return {"text": gen["text"], "confidence": _mean(gen["token_probs"]),
                "min_token_prob": min(gen["token_probs"], default=None),
                "truncated": gen["truncated"], "seconds": gen["seconds"]}

    def _table(self, image_path: str) -> dict:
        gen = self._engine.generate(image_path, TABLE_PROMPT, self.cfg["max_new_tokens"])
        tables = parse_tables(gen["text"], truncated=gen["truncated"])
        rows = max(tables, key=lambda t: sum(len(r) for r in t)) if tables else []
        return {"rows": rows, "confidence": _mean(gen["token_probs"]),
                "min_token_prob": min(gen["token_probs"], default=None),
                "truncated": gen["truncated"], "tables_found": len(tables),
                "input_tokens": gen["input_tokens"], "output_tokens": gen["output_tokens"],
                "seconds": gen["seconds"]}

    def _ask(self, image_path: str, keys: list[str]) -> tuple[dict | None, dict]:
        prompt = EXTRACT_PROMPT + json.dumps({k: "" for k in keys}, ensure_ascii=False, indent=4)
        gen = self._engine.generate(image_path, prompt, self.cfg["extract_max_new_tokens"])
        return parse_json_object(gen["text"]), gen

    def _extract(self, image_path: str, fields: list[dict]) -> dict:
        record: dict[str, Any] = {f["name"]: None for f in fields}
        detail: dict[str, dict] = {f["name"]: {"source": None, "reason": "no printed label matched"} for f in fields}
        seconds = 0.0

        # 1. transcript: the reference every value is checked against
        tgen = self._engine.generate(image_path, TEXT_PROMPT, self.cfg["max_new_tokens"])
        seconds += tgen["seconds"]
        transcript = tgen["text"]
        squashed = _squash(transcript)
        colon_labels, short_lines = printed_labels(transcript)
        by_key: dict[str, str] = {}
        for lab in colon_labels:
            by_key.setdefault(_label_key(lab), lab)
        colon_keys = set(by_key)
        for lab in short_lines:                       # labels printed without a colon
            by_key.setdefault(_label_key(lab.rstrip(".:： ")), lab)

        # 2. anchor every field on a printed label, give every other printed label its own key
        anchor: dict[str, str] = {}
        for f in fields:
            for lab in f["labels"]:
                printed = by_key.get(_label_key(lab))
                if printed:
                    anchor[f["name"]] = printed
                    break
        used = {_label_key(v) for v in anchor.values()}
        decoys = [lab for lab in colon_labels if _label_key(lab) not in used][: int(self.cfg["max_decoy_labels"])]
        ordered = [lab for lab in colon_labels if _label_key(lab) in used]
        ordered += [v for v in dict.fromkeys(anchor.values()) if v not in ordered]
        keys = ordered + decoys
        out: dict[str, Any] = {"record": record, "fields": detail, "confidence": None,
                               "transcript": transcript, "printed_labels": colon_labels,
                               "truncated": tgen["truncated"]}
        text_conf = _mean(tgen["token_probs"])
        out["text_confidence"] = text_conf
        if not transcript.strip() or (text_conf is not None and text_conf < float(self.cfg["min_text_confidence"])):
            why = ("no text read on the image" if not transcript.strip() else
                   f"page text read with low confidence ({text_conf}); blank or unreadable image")
            for d in detail.values():
                d["reason"] = why
            out["seconds"] = round(seconds, 3)
            return out

        label_values: dict[str, str] = {}
        if anchor:
            obj, gen = self._ask(image_path, keys)
            seconds += gen["seconds"]
            out["confidence"] = _mean(gen["token_probs"])
            out["truncated"] = out["truncated"] or gen["truncated"]
            if obj is None:
                for name in anchor:
                    detail[name] = {"source": None, "reason": "model answer was not a JSON object"}
            else:
                for k in keys:
                    v = obj.get(k)
                    if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
                        label_values[k] = str(v).strip()
                for name, printed in anchor.items():
                    value = label_values.get(printed)
                    if not value:
                        detail[name] = {"source": None, "label": printed, "reason": "label printed but its cell was read empty"}
                    elif _squash(value) not in squashed:
                        detail[name] = {"source": None, "label": printed, "rejected": value,
                                        "reason": "value is not in the page text"}
                    else:
                        record[name] = as_printed(value, transcript)
                        detail[name] = {"source": "label", "label": printed,
                                        "min_token_prob": _value_confidence(gen, printed, value)}

        # 3. optional second try for fields that no printed label names (e.g. a chainage
        #    that only occurs inside the title). Lower trust: marked source "semantic".
        open_fields = [f["name"] for f in fields if f["name"] not in anchor]
        if self.cfg["semantic_pass"] and open_fields:
            if not colon_keys:
                for name in open_fields:
                    detail[name]["reason"] = "no printed labels found on the image; unanchored value not trusted"
            else:
                if not label_values and decoys:       # need the owner of every printed value
                    obj0, gen0 = self._ask(image_path, decoys)
                    seconds += gen0["seconds"]
                    for k, v in (obj0 or {}).items():
                        if isinstance(v, str) and v.strip():
                            label_values[k] = v.strip()
                owned = {_squash(v): k for k, v in label_values.items()}
                obj, gen = self._ask(image_path, open_fields)
                seconds += gen["seconds"]
                if out["confidence"] is None:
                    out["confidence"] = _mean(gen["token_probs"])
                for name in open_fields:
                    v = (obj or {}).get(name)
                    value = str(v).strip() if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""
                    if not value:
                        continue
                    if _squash(value) not in squashed:
                        detail[name] = {"source": None, "rejected": value, "reason": "value is not in the page text"}
                    elif _squash(value) in owned:
                        detail[name] = {"source": None, "rejected": value,
                                        "reason": f"value belongs to the printed label {owned[_squash(value)]!r}"}
                    else:
                        record[name] = as_printed(value, transcript)
                        detail[name] = {"source": "semantic", "min_token_prob": _value_confidence(gen, name, value)}
        out["seconds"] = round(seconds, 3)
        return out


def _has_inprocess_stack() -> bool:
    try:
        return (importlib.util.find_spec("torch") is not None
                and importlib.util.find_spec("torchvision") is not None      # needed by the processor
                and importlib.util.find_spec("transformers") is not None
                and importlib.util.find_spec("transformers.models.glm_ocr") is not None)
    except Exception:
        return False


def load(cfg: dict | None = None) -> GlmOcr:
    """Build the adapter. Raises ``ModelUnavailable`` when GLM-OCR cannot run here.

    ``cfg`` keys and defaults: see ``DEFAULTS`` at the top of this module.
    """
    merged = dict(DEFAULTS)
    # "enabled" and "_"-prefixed keys (e.g. "_root") belong to the model registry, not to the adapter
    raw = dict(cfg or {})
    user = {k: v for k, v in raw.items() if k != "enabled" and not str(k).startswith("_")}
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        raise ModelUnavailable(f"GLM-OCR: unknown cfg keys {unknown}; known keys: {sorted(DEFAULTS)}")
    if "python" not in user and raw.get("_root"):
        candidate = Path(str(raw["_root"])) / ".venvs" / "glmocr" / "bin" / "python"
        if candidate.exists() and not Path(merged["python"]).exists():
            merged["python"] = str(candidate)
    if "label_aliases" in user:
        aliases = {k: list(v) for k, v in DEFAULTS["label_aliases"].items()}
        aliases.update({k: list(v) for k, v in (user.pop("label_aliases") or {}).items()})
        merged["label_aliases"] = aliases
    merged.update(user)
    backend = merged["backend"]
    if backend not in ("auto", "inprocess", "worker"):
        raise ModelUnavailable(f"GLM-OCR: backend must be auto, inprocess or worker, not {backend!r}")
    has_worker = bool(merged["python"]) and Path(merged["python"]).exists()
    if backend == "auto":
        if _has_inprocess_stack():
            try:
                return GlmOcr(_Engine(merged), merged)
            except ModelUnavailable:
                if not has_worker:
                    raise
            backend = "worker"          # the dedicated venv may still be able to run it
        elif has_worker:
            backend = "worker"
        else:
            raise ModelUnavailable(
                "GLM-OCR: torch, torchvision and transformers>=5.3 are not all importable here and "
                f"the worker venv {merged['python']!r} does not exist")
    engine = _Engine(merged) if backend == "inprocess" else _WorkerClient(merged)
    return GlmOcr(engine, merged)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker":
        raise SystemExit(_worker_main(sys.argv[2:]))
    raise SystemExit("this module is an adapter; run tools/smoke_glmocr.py for a smoke test")
