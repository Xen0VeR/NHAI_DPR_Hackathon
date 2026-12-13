"""Laya adapter (spec section 8.4).

Laya is the PyPI package ``laya`` (Convai Innovations / Embedding Space,
Apache-2.0). It answers typed questions about a state in one forward pass and
returns a probability for every option. It never generates text.

Verified against laya 0.6.0 (with vegaml 0.20.8). The package holds two
different engines behind one ``laya.Agent`` class, and the spec's notes mix
them:

* **Classic encoder checkpoints** (ModernBERT): ``english`` (512 tokens),
  ``multilingual`` (1,024), ``typed-decisions`` (1,024). Native answer fields:
  ``choice`` / ``noul``, ``probabilities``, ``confidence``,
  ``answer_confidence``, ``action.act_probability``. They have **no** abstain
  flag, no prediction set, no off-distribution flag and no route.
* **Vega engine** (``laya.Agent(vegaml=...)``): a frozen Qwen3.5 reader (0.8B
  or 4B) with a small decision engine on top, 73,728 tokens of context. Only
  this engine returns ``prediction_set``, ``abstain``, ``unbound`` (the
  off-distribution flag), ``route`` and ``route_reason``.

Settings (``cfg``), all optional:

    checkpoint            "typed-decisions" (default) | "english" | "multilingual"
                          | "vega" (0.8B reader) | "vega-4b" (4B reader)
                          | a local checkpoint directory or a Hub repository id
    engine                "classic" | "vega"; only read when ``checkpoint`` is a
                          path or a Hub id (default "classic")
    device                "auto" (default: cuda when torch sees a GPU, else cpu),
                          "cuda", "cpu"
    revision              Hub commit / tag to pin (default: none)
    max_len               classic engine only: token limit override per call
    alpha                 vega only: conformal miscoverage (default 0.1)
    risk                  vega only: abstention risk level (default "0.1")
    abstain_on_unbound    vega only: also set ``Decision.abstain`` when the
                          native ``unbound`` flag is set (default True)
    abstain_on_truncation set ``Decision.abstain`` when the state was cut to
                          fit the context window (default True)

Mapping to :class:`Decision`:

* ``probs``      native ``probabilities`` (choice) or ``noul`` = P(yes) (yes/no),
                 divided by their sum. The package rounds them (4 decimals on
                 the classic engine, 6 on vega), so an option can read exactly
                 0.0. They are otherwise as the model ships them: the classic
                 checkpoints apply the temperature stored in the checkpoint.
* ``answer``     the option with the highest probability.
* ``confidence`` the probability of ``answer``.
* ``abstain``    vega: native ``abstain`` (the engine's own refusal at the
                 configured risk), or native ``unbound`` when
                 ``abstain_on_unbound``. Classic: no native flag exists, so it
                 is False unless the state was truncated (native
                 ``usage.truncated``) and ``abstain_on_truncation`` is on.

The native answers of the latest ``decide`` call are kept in ``last_native``
(``prediction_set``, ``route``, ``unbound``, ... on the vega engine).
"""
from __future__ import annotations

import os
import warnings
from typing import Any

from .base import Decision, ModelUnavailable, Question
from .cache import cached_call

_BUNDLE_REPO = "convaiinnovations/laya"
# name -> subfolder of the bundle repository
_CLASSIC = {"english": None, "multilingual": "multilingual", "typed-decisions": "typed-decisions"}
# name -> the ``vegaml=`` argument of laya.Agent
_VEGA = {"vega": True, "vega-0.8b": True, "vega-4b": "4b"}


class LayaAdapter:
    """DecisionModel over one Laya checkpoint, loaded in this process."""

    name = "laya"

    def __init__(self, agent: Any, engine: str, checkpoint: str, version: str, cfg: dict):
        self._agent = agent
        self.engine = engine                # "classic" | "vega"
        self.checkpoint = checkpoint
        self.version = version
        self._max_len = cfg.get("max_len")
        self._abstain_on_unbound = bool(cfg.get("abstain_on_unbound", True))
        self._abstain_on_truncation = bool(cfg.get("abstain_on_truncation", True))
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
                "max_len": self._max_len,
            }
            native = cached_call(self.name, self.version, "decide", payload,
                                 lambda q=q: self._ask(state, q), question=q.name)
            self.last_native.append(native)
            decisions.append(self._to_decision(q, native))
        return decisions

    # ----------------------------------------------------------------- private
    @staticmethod
    def _native_question(q: Question) -> dict:
        """Neutral question -> Laya's native shape (type, instructions, criteria)."""
        if q.qtype == "yesno":
            return {"type": "noul", "instructions": q.instructions}
        if not q.options:
            raise ValueError(f"choice question {q.name!r} has no options")
        return {"type": "choice", "instructions": q.instructions,
                "criteria": {name: (desc or None) for name, desc in q.options.items()}}

    def _ask(self, state: str | dict, q: Question) -> dict:
        """One native call for one question. Returns the native answer plus usage."""
        kwargs: dict[str, Any] = {}
        if self._max_len and self.engine == "classic":
            kwargs["max_len"] = int(self._max_len)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            out = self._agent.predict(state, {q.name: self._native_question(q)}, **kwargs)
        answer = dict(out["answers"][q.name])
        answer["_usage"] = out.get("usage") or {}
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

        # abstain: the vega engine's own ``abstain`` flag, plus its ``unbound``
        # (off-distribution) flag when configured. The classic checkpoints have
        # neither. A state cut to fit the window (usage.truncated) also counts.
        abstain = bool(native.get("abstain"))
        if self._abstain_on_unbound and native.get("unbound"):
            abstain = True
        if self._abstain_on_truncation and (native.get("_usage") or {}).get("truncated"):
            abstain = True
        return Decision(name=q.name, answer=answer, probs=probs, confidence=probs[answer],
                        abstain=abstain, model=self.name)


def load(cfg: dict | None = None) -> LayaAdapter:
    """Build the adapter, or raise ModelUnavailable with the reason."""
    cfg = dict(cfg or {})
    checkpoint = str(cfg.get("checkpoint", "typed-decisions"))
    key = checkpoint.strip().lower()

    try:
        os.environ.setdefault("USE_TF", "0")
        import laya
    except Exception as exc:  # ImportError, or a broken torch install
        raise ModelUnavailable(f"laya: package not importable ({exc}); pip install laya") from exc

    try:
        import torch
        device = cfg.get("device", "auto")
        if device in (None, "auto"):
            device = "cuda" if torch.cuda.is_available() else "cpu"
    except Exception as exc:
        raise ModelUnavailable(f"laya: torch not usable ({exc})") from exc

    if key in _CLASSIC:
        engine, repo, sub = "classic", _BUNDLE_REPO, _CLASSIC[key]
    elif key in _VEGA:
        engine, repo, sub = "vega", _VEGA[key], None
    else:
        engine = str(cfg.get("engine", "classic")).lower()
        if engine not in ("classic", "vega"):
            raise ModelUnavailable(f"laya: unknown engine {engine!r}; use classic or vega")
        repo, sub = checkpoint, cfg.get("subfolder")

    revision = cfg.get("revision")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if engine == "classic":
                agent = laya.Agent(repo, device=device, subfolder=sub, revision=revision)
            else:
                # fitted=False: do not route to the heads shipped for other workflows
                agent = laya.Agent(vegaml=repo, device=device, revision=revision, fitted=False,
                                   alpha=float(cfg.get("alpha", 0.1)), risk=str(cfg.get("risk", "0.1")))
    except Exception as exc:
        raise ModelUnavailable(
            f"laya: checkpoint {checkpoint!r} could not be loaded on {device} "
            f"({type(exc).__name__}: {exc}). Weights are downloaded from the Hugging Face "
            f"Hub on first use; with HF_HUB_OFFLINE=1 they must already be in the cache."
        ) from exc

    parts = [f"laya-{getattr(laya, '__version__', '?')}", key]
    if engine == "vega":
        try:
            import vegaml
            parts.append(f"vegaml-{getattr(vegaml, '__version__', '?')}")
        except Exception:
            pass
        parts.append(f"alpha={cfg.get('alpha', 0.1)},risk={cfg.get('risk', '0.1')}")
    rev = getattr(agent, "revision", None) or revision
    if rev:
        parts.append(str(rev)[:12])
    return LayaAdapter(agent, engine, key, "/".join(parts), cfg)
