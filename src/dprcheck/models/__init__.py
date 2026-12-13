"""Model registry.

Hands out one adapter per role, or None when the model is absent. The pipeline
then uses the fallback of that stage. No other package imports a model module.
"""
from __future__ import annotations

import importlib
import os
from dataclasses import dataclass, field
from typing import Any

from dprcheck.models import cache
from dprcheck.models.base import Decision, ModelUnavailable, Question

__all__ = ["ModelSet", "get_models", "Decision", "Question", "question_from_config"]

# role -> adapter modules tried in order
ROLES = {
    "vision": ["mirage"],
    "ocr": ["glmocr", "ppstructure"],
    "mapper": ["laya"],
    "judge": ["laya"],
    "matcher": ["kev"],
}
FALLBACKS = {
    "vision": "heuristics only",
    "ocr": "page marked unread",
    "mapper": "keywords for the table class, alias table with fuzzy match for the columns",
    "judge": "normalisers in code only",
    "matcher": "RapidFuzz token score with a fixed threshold",
}


@dataclass
class ModelSet:
    vision: Any = None      # PageVision
    ocr: Any = None         # OcrModel
    mapper: Any = None      # DecisionModel: table class and column mapping
    judge: Any = None       # DecisionModel: mismatch judge
    matcher: Any = None     # DecisionModel: same-structure question
    notes: dict = field(default_factory=dict)   # role -> why a model is absent
    roles: tuple = tuple(ROLES)                 # the roles this set was asked to load

    def info(self) -> dict:
        out = {}
        for role in self.roles:
            m = getattr(self, role)
            if m is not None:
                out[role] = {"model": getattr(m, "name", type(m).__name__),
                             "version": getattr(m, "version", "unknown")}
            else:
                out[role] = {"model": None, "fallback": FALLBACKS[role],
                             "reason": self.notes.get(role, "not loaded")}
        return out


_LOADED: dict[tuple, ModelSet] = {}
_ADAPTERS: dict[tuple, Any] = {}     # one instance per adapter, shared between roles


def role_order(cfg) -> dict[str, list[str]]:
    """Adapters tried for each role. settings.yaml `model_roles` overrides the defaults."""
    custom = cfg.settings.get("model_roles") or {}
    out = {}
    for role, default in ROLES.items():
        names = custom.get(role, default)
        out[role] = [names] if isinstance(names, str) else list(names or [])
    return out


def get_models(cfg, roles: tuple[str, ...] = ("vision", "ocr", "mapper", "judge", "matcher"),
               enabled: bool = True) -> ModelSet:
    """Load the adapters named in settings. ``enabled=False`` gives the pure fallback set."""
    ms = ModelSet(roles=tuple(roles))
    if not enabled:
        ms.notes = {r: "models switched off for this command" for r in ROLES}
        return ms
    key = (str(cfg.root), roles)
    if key in _LOADED:
        return _LOADED[key]
    settings = cfg.settings.get("models") or {}
    order = role_order(cfg)
    skip = {n.strip() for n in os.environ.get("DPRCHECK_DISABLE_MODELS", "").split(",") if n.strip()}
    for role in roles:
        reasons = []
        for name in order[role]:
            mcfg = dict(settings.get(name) or {})
            if name in skip:
                reasons.append(f"{name}: switched off by DPRCHECK_DISABLE_MODELS")
                continue
            if str(mcfg.pop("enabled", "auto")).lower() in ("off", "false", "no", "0"):
                reasons.append(f"{name}: switched off in settings")
                continue
            try:
                akey = (str(cfg.root), name)
                if akey in _ADAPTERS:
                    adapter = _ADAPTERS[akey]
                else:
                    mod = importlib.import_module(f"dprcheck.models.{name}")
                    adapter = mod.load(mcfg)
                    _ADAPTERS[akey] = adapter
            except ModuleNotFoundError as e:
                reasons.append(f"{name}: adapter or package missing ({e.name})")
                continue
            except ModelUnavailable as e:
                reasons.append(f"{name}: {e}")
                continue
            except Exception as e:  # an adapter must never break the pipeline
                reasons.append(f"{name}: failed to load ({type(e).__name__}: {e})")
                continue
            setattr(ms, role, adapter)
            break
        if getattr(ms, role) is None:
            ms.notes[role] = "; ".join(reasons) or "no adapter"
        elif reasons:
            ms.notes[role] = "; ".join(reasons)
    _LOADED[key] = ms
    return ms


def question_from_config(cfg, name: str, options: dict[str, str] | None = None) -> Question:
    spec = cfg.questions[name]
    return Question(name=name, qtype=spec["qtype"], instructions=" ".join(str(spec["instructions"]).split()),
                    options=dict(options if options is not None else (spec.get("options") or {})))


def setup_cache(cfg, store=None) -> None:
    cache.configure(cfg.path("cache"), sink=store.log_model_call if store is not None else None)
