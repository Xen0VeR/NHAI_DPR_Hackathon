"""Kev adapter (spec section 8.5).

Kev is a family of open decision models by Jared Palmer (Apache-2.0): a Qwen3.5
base with a LoRA adapter and a small pointer head. Source:
https://github.com/jaredpalmer/kev (not on PyPI: the PyPI package named ``kev``
is an unrelated ORM and must not be installed). Weights on Hugging Face:
``jaredpalmer/kev-0.8b``, ``kev-4b``, ``kev-9b``, ``kev-27b``.

Kev pins ``torch>=2.6,<2.9``, which conflicts with the torch in the main
environment, so it lives in its own environment (``.venvs/kev``) and this
adapter talks to its local server over HTTP on 127.0.0.1. Nothing from the Kev
package is imported here; the module imports cleanly without it.

Verified against the repository at commit 799b730 (kev 0.1.0, Kev 1.0 weights):

* Server: ``python -m kev.serve --run <weights> --host 127.0.0.1 --port N``.
* ``POST /v1/systemone`` with ``{"model", "state", "questions"}``; a question is
  ``{"type": "noul" | "choice" | "score", "instructions", "criteria"}``.
* Response ``{"model", "answers", "usage", "latency_ms"}``. A ``noul`` answer is
  ``{"type", "noul"}`` with ``noul`` = P(yes). A ``choice`` answer is
  ``{"type", "choice", "confidence", "probabilities"}``.
* There is no health endpoint; ``GET /v1/models`` is used instead. It reports
  the run, base, device, dtype and temperature of the loaded checkpoint.

Settings (``cfg``), all optional:

    weights            "jaredpalmer/kev-4b@v1.0" (default), "jaredpalmer/kev-0.8b@v1.0",
                       any Hub id (``@tag`` pins a revision) or a local run directory
    port               8719; the server is always bound to 127.0.0.1
    base_url           use a server that already runs at this address instead of
                       the default ``http://127.0.0.1:<port>`` (loopback only,
                       unless ``allow_remote`` is true)
    autostart          True: start the server when none answers
    python             interpreter of the Kev environment (default
                       ``<repo>/.venvs/kev/bin/python``, or $DPRCHECK_KEV_PYTHON)
    device             "auto" (default) | "cuda" | "cpu"
    dtype              None (server default: bf16 on a GPU, fp32 on CPU) | "bf16" | "fp32"
    temperature        None: the temperature fitted and shipped with the
                       checkpoint (2.41 for kev-4b). 1.0 gives the raw head logits.
    offline            "auto" (default): start with HF_HUB_OFFLINE=1, and only if
                       that fails (weights not in the cache yet) start once more
                       with the network allowed. True: never use the network.
                       False: always allow it.
    startup_timeout_s  900 (the first start downloads the weights)
    request_timeout_s  120
    shutdown_at_exit   True: stop a server this adapter started when Python exits
    log_file           server log (default: <model cache>/kev_server/server_<port>.log)
    env                extra environment variables for the server (KEV_* knobs)
    model              "kev-latest" (the model name sent in each request)
    api_key            None; when set it is given to the server as KEV_API_KEY
                       and sent as a bearer token

Mapping to :class:`Decision`:

* ``probs``      native ``probabilities`` (choice) or ``noul`` = P(yes) (yes/no),
                 divided by their sum. The server rounds to 4 decimals, so an
                 option can read exactly 0.0. They come from a softmax over the
                 pointer head's option logits divided by the checkpoint's
                 temperature; nothing is derived from generated text.
* ``answer``     the option with the highest probability.
* ``confidence`` the probability of ``answer``. Kev's own ``confidence`` field
                 is a different number, (p_max - 1/K) / (1 - 1/K), and is not used.
* ``abstain``    always False. Kev has no abstain flag and no off-distribution
                 flag (no native field to map). A state the server refuses
                 (over 65,536 tokens) raises ValueError instead.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import cache
from .base import Decision, ModelUnavailable, Question
from .cache import cached_call

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[3]
_DEFAULT_WEIGHTS = "jaredpalmer/kev-4b@v1.0"
_DEFAULT_PORT = 8719
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Requests to 127.0.0.1 must never go through an HTTP proxy from the environment.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class KevAdapter:
    """DecisionModel over a local Kev server."""

    name = "kev"

    def __init__(self, cfg: dict):
        self.cfg = dict(cfg)
        self.weights = str(cfg.get("weights", _DEFAULT_WEIGHTS))
        self.port = int(cfg.get("port", _DEFAULT_PORT))
        self.base_url = str(cfg.get("base_url") or f"http://127.0.0.1:{self.port}").rstrip("/")
        self.model_name = str(cfg.get("model", "kev-latest"))
        self.request_timeout = float(cfg.get("request_timeout_s", 120))
        self.api_key = cfg.get("api_key")
        self.version = "unknown"
        self.server_info: dict = {}
        self.owns_server = False
        self._proc: subprocess.Popen | None = None
        self._log_path: Path | None = None
        self.last_native: list[dict] = []

    # ------------------------------------------------------------------ public
    def decide(self, state: str | dict, questions: list[Question]) -> list[Decision]:
        decisions: list[Decision] = []
        self.last_native = []
        for q in questions:
            payload = {
                "state": state,
                "question": {"name": q.name, "qtype": q.qtype, "instructions": q.instructions,
                             "options": dict(q.options)},
            }
            native = cached_call(self.name, self.version, "decide", payload,
                                 lambda q=q: self._ask(state, q), question=q.name)
            self.last_native.append(native)
            decisions.append(self._to_decision(q, native))
        return decisions

    def close(self) -> None:
        """Stop the server if this adapter started it."""
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        except OSError:
            pass

    # --------------------------------------------------------------- questions
    @staticmethod
    def _native_question(q: Question) -> dict:
        """Neutral question -> Kev's native shape (type, instructions, criteria)."""
        if q.qtype == "yesno":
            return {"type": "noul", "instructions": q.instructions}
        if not q.options:
            raise ValueError(f"choice question {q.name!r} has no options")
        return {"type": "choice", "instructions": q.instructions,
                "criteria": {name: (desc or None) for name, desc in q.options.items()}}

    def _ask(self, state: str | dict, q: Question) -> dict:
        """One POST /v1/systemone for one question. Returns the native answer plus usage."""
        body = {"model": self.model_name, "state": state,
                "questions": {q.name: self._native_question(q)}}
        try:
            out = self._http("POST", "/v1/systemone", body, self.request_timeout)
        except ModelUnavailable:
            # the server went away: restart it once when it is ours to start
            if not self.cfg.get("autostart", True):
                raise
            self._ensure_server()
            out = self._http("POST", "/v1/systemone", body, self.request_timeout)
        answer = dict(out["answers"][q.name])
        answer["_usage"] = out.get("usage") or {}
        answer["_latency_ms"] = out.get("latency_ms")
        return answer

    def _to_decision(self, q: Question, native: dict) -> Decision:
        if q.qtype == "yesno":
            p_yes = float(native["noul"])
            probs = {"yes": p_yes, "no": round(1.0 - p_yes, 6)}
        else:
            raw = native.get("probabilities") or {}
            probs = {name: float(raw.get(name, 0.0)) for name in q.options}
        total = sum(probs.values())
        if total > 0:
            probs = {k: v / total for k, v in probs.items()}
        answer = max(probs, key=probs.get)
        # abstain: Kev returns no abstain flag and no off-distribution flag,
        # so there is no native field to map. Always False.
        return Decision(name=q.name, answer=answer, probs=probs, confidence=probs[answer],
                        abstain=False, model=self.name)

    # -------------------------------------------------------------------- http
    def _http(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        if data is not None:
            req.add_header("content-type", "application/json")
        if self.api_key:
            req.add_header("authorization", f"Bearer {self.api_key}")
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            if exc.code in (400, 404, 413, 422):
                raise ValueError(f"kev: server refused the request ({exc.code}): {detail}") from exc
            raise RuntimeError(f"kev: server error {exc.code}: {detail}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise ModelUnavailable(f"kev: no server at {self.base_url} ({exc})") from exc

    def _probe(self) -> dict | None:
        """The first model card of GET /v1/models, or None when no Kev server answers."""
        try:
            out = self._http("GET", "/v1/models", None, 5.0)
        except (ModelUnavailable, RuntimeError, ValueError):
            return None
        models = out.get("models") if isinstance(out, dict) else None
        if not models or not isinstance(models[0], dict) or "run" not in models[0]:
            return None
        return models[0]

    # ------------------------------------------------------------------ server
    def _ensure_server(self) -> None:
        info = self._probe()
        if info is None:
            if not self.cfg.get("autostart", True):
                raise ModelUnavailable(
                    f"kev: no server at {self.base_url} and autostart is off. Start one with: "
                    f"{self._python()} -m kev.serve --run {self.weights} --host 127.0.0.1 --port {self.port}")
            if self.cfg.get("base_url"):
                host = urllib.parse.urlparse(self.base_url).hostname
                port = urllib.parse.urlparse(self.base_url).port
                if host not in _LOOPBACK or (port and port != self.port):
                    raise ModelUnavailable(f"kev: no server at {self.base_url}; autostart only "
                                           f"starts one on 127.0.0.1:{self.port}")
            info = self._start()
        elif "weights" in self.cfg and info.get("run") != self.weights:
            raise ModelUnavailable(
                f"kev: the server at {self.base_url} serves {info.get('run')!r}, "
                f"but the settings ask for {self.weights!r}. Stop it or change the port.")
        self.server_info = info
        temp = info.get("temperature")
        self.version = "/".join([
            "kev-0.1.0", str(info.get("run")),
            f"T={temp:.4f}" if isinstance(temp, (int, float)) else "T=?",
            str(info.get("dtype")), str(info.get("backend")),
        ])

    def _python(self) -> str:
        return str(self.cfg.get("python") or os.environ.get("DPRCHECK_KEV_PYTHON")
                   or _REPO / ".venvs" / "kev" / "bin" / "python")

    def _start(self) -> dict:
        python = self._python()
        if not Path(python).exists():
            raise ModelUnavailable(
                f"kev: interpreter {python} not found. Kev needs its own environment: "
                f"python -m venv .venvs/kev, then install torch==2.8.0, transformers==5.17.0, "
                f"peft, accelerate, fastapi, uvicorn and the kev package from "
                f"https://github.com/jaredpalmer/kev (not from PyPI).")
        offline = self.cfg.get("offline", "auto")
        env_offline = os.environ.get("HF_HUB_OFFLINE", "").strip().lower() in ("1", "true", "yes", "on")
        if offline is True or env_offline:
            attempts = [True]
        elif offline is False:
            attempts = [False]
        else:
            attempts = [True, False]       # cached weights first, the network only if needed
        reason = ""
        for i, off in enumerate(attempts):
            try:
                return self._start_once(python, off)
            except ModelUnavailable as exc:
                reason = str(exc)
                if i + 1 < len(attempts):
                    log.info("kev: offline start failed, retrying with the network allowed")
        raise ModelUnavailable(reason)

    def _start_once(self, python: str, offline: bool) -> dict:
        cfg = self.cfg
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        if offline:
            env["HF_HUB_OFFLINE"] = "1"
            env["TRANSFORMERS_OFFLINE"] = "1"
        else:
            env.pop("HF_HUB_OFFLINE", None)
            env.pop("TRANSFORMERS_OFFLINE", None)
        if cfg.get("temperature") is not None:
            env["KEV_TEMPERATURE"] = str(float(cfg["temperature"]))
        if cfg.get("dtype"):
            env["KEV_DTYPE"] = str(cfg["dtype"])
        if self.api_key:
            env["KEV_API_KEY"] = str(self.api_key)
        for k, v in (cfg.get("env") or {}).items():
            env[str(k)] = str(v)

        # The server runs in its own empty folder under the model cache: Python puts the
        # working folder on its import path, and the server resolves "runs/..." against it.
        workdir = Path(cache._CACHE_DIR).resolve() / "kev_server"
        workdir.mkdir(parents=True, exist_ok=True)
        self._log_path = Path(cfg["log_file"]) if cfg.get("log_file") else workdir / f"server_{self.port}.log"
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [python, "-m", "kev.serve", "--run", self.weights, "--host", "127.0.0.1",
               "--port", str(self.port), "--device", str(cfg.get("device", "auto"))]
        with open(self._log_path, "ab") as fh:
            fh.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} offline={offline}: {' '.join(cmd)}\n".encode())
            fh.flush()
            try:
                proc = subprocess.Popen(cmd, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, cwd=str(workdir),
                                        start_new_session=True)
            except OSError as exc:
                raise ModelUnavailable(f"kev: could not start the server ({exc})") from exc
        self._proc, self.owns_server = proc, True
        if cfg.get("shutdown_at_exit", True):
            atexit.register(self.close)

        deadline = time.monotonic() + float(cfg.get("startup_timeout_s", 900))
        while time.monotonic() < deadline:
            info = self._probe()
            if info is not None:
                if proc.poll() is not None:      # another process holds the port: reuse its server
                    self._proc, self.owns_server = None, False
                return info
            if proc.poll() is not None:
                self._proc, self.owns_server = None, False
                raise ModelUnavailable(
                    f"kev: the server exited with code {proc.returncode} while loading "
                    f"{self.weights} (offline={offline}). Log {self._log_path}: {self._log_tail()}")
            time.sleep(0.5)
        self.close()
        self.owns_server = False
        raise ModelUnavailable(f"kev: the server did not answer within "
                               f"{cfg.get('startup_timeout_s', 900)} s. Log {self._log_path}: {self._log_tail()}")

    def _log_tail(self, lines: int = 6) -> str:
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except (OSError, AttributeError):
            return ""
        tail = [ln.strip() for ln in text.replace("\r", "\n").splitlines() if ln.strip()][-lines:]
        return " | ".join(ln[:300] for ln in tail)


def load(cfg: dict | None = None) -> KevAdapter:
    """Connect to the Kev server (starting it when needed), or raise ModelUnavailable."""
    cfg = dict(cfg or {})
    adapter = KevAdapter(cfg)
    host = urllib.parse.urlparse(adapter.base_url).hostname
    if host not in _LOOPBACK and not cfg.get("allow_remote", False):
        raise ModelUnavailable(
            f"kev: base_url {adapter.base_url} is not on this machine. The tool is local only; "
            f"set allow_remote: true to override.")
    adapter._ensure_server()
    return adapter
