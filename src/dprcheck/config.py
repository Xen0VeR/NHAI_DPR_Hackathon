"""Configuration loader. All domain values live in the YAML files of ``config/``."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

FILES = ("settings", "vocabulary", "rules", "code_limits", "questions", "templates")


def find_root(start: str | Path | None = None) -> Path:
    """Repository root: $DPRCHECK_ROOT, else the nearest parent holding config/settings.yaml."""
    env = os.environ.get("DPRCHECK_ROOT")
    if env:
        return Path(env).resolve()
    here = Path(start or Path.cwd()).resolve()
    for p in (here, *here.parents):
        if (p / "config" / "settings.yaml").exists():
            return p
    pkg = Path(__file__).resolve()
    for p in pkg.parents:
        if (p / "config" / "settings.yaml").exists():
            return p
    raise FileNotFoundError("config/settings.yaml not found. Run from the repository or set DPRCHECK_ROOT.")


def norm_key(text: str) -> str:
    """Lower case, drop bracketed units and punctuation, squeeze spaces."""
    t = str(text).lower()
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


@dataclass
class Config:
    root: Path
    settings: dict = field(default_factory=dict)
    vocabulary: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)
    code_limits: list = field(default_factory=list)
    questions: dict = field(default_factory=dict)
    templates: dict = field(default_factory=dict)

    # ---- paths -------------------------------------------------------------
    def path(self, name: str) -> Path:
        p = Path(self.settings["paths"][name])
        return p if p.is_absolute() else self.root / p

    @property
    def db_path(self) -> Path:
        return self.path("db")

    # ---- vocabulary helpers ------------------------------------------------
    def structure_alias_map(self) -> dict[str, str]:
        """normalised alias -> canonical structure type."""
        out: dict[str, str] = {}
        for canon, spec in (self.vocabulary.get("structure_types") or {}).items():
            out[norm_key(canon.replace("_", " "))] = canon
            out[norm_key(spec.get("label", canon))] = canon
            for a in spec.get("aliases", []) or []:
                out[norm_key(a)] = canon
        return out

    def structure_label(self, canon: str | None) -> str:
        if not canon:
            return self.templates.get("missing_value", "(not stated)")
        spec = (self.vocabulary.get("structure_types") or {}).get(canon)
        return spec.get("label", canon) if spec else str(canon)

    def header_alias_map(self, kind: str) -> dict[str, str]:
        """normalised header -> field, for one record kind, including the alias cache."""
        out: dict[str, str] = {}
        for fld, aliases in ((self.vocabulary.get("header_aliases") or {}).get(kind) or {}).items():
            for a in aliases or []:
                out.setdefault(norm_key(a), fld)
        for a, fld in (self.alias_cache().get(kind) or {}).items():
            out.setdefault(norm_key(a), fld)
        return out

    def schema_fields(self, kind: str) -> list[str]:
        return [f for f in ((self.vocabulary.get("header_aliases") or {}).get(kind) or {}) if f != "none"]

    # ---- alias cache (mappings accepted from Laya) -------------------------
    @property
    def alias_cache_path(self) -> Path:
        return self.path("cache") / "alias_cache.yaml"

    def alias_cache(self) -> dict:
        p = self.alias_cache_path
        if p.exists():
            return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return {}

    def add_alias(self, kind: str, header: str, fld: str) -> None:
        data = self.alias_cache()
        data.setdefault(kind, {})[norm_key(header)] = fld
        self.alias_cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.alias_cache_path.write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")

    # ---- rules helpers -----------------------------------------------------
    def tol(self, name: str, default: Any = None) -> Any:
        return (self.rules.get("tolerances") or {}).get(name, default)

    def severity(self, rule_id: str) -> str:
        return (self.rules.get("severity") or {}).get(rule_id, "Advisory")

    def rule_name(self, rule_id: str) -> str:
        return (self.rules.get("rule_names") or {}).get(rule_id, rule_id)

    def attribute_label(self, attribute: str) -> str:
        return (self.templates.get("attribute_labels") or {}).get(attribute, attribute)

    def temperature(self, question: str) -> float:
        cal = self.settings.get("calibration") or {}
        return float((cal.get("temperatures") or {}).get(question, 1.0))

    @property
    def calibrated(self) -> bool:
        return bool((self.settings.get("calibration") or {}).get("calibrated", False))

    def save_settings(self) -> None:
        """Write settings back (used by `dprcheck calibrate` to store temperatures)."""
        p = self.root / "config" / "settings.yaml"
        text = p.read_text(encoding="utf-8")
        cal = self.settings.get("calibration") or {}
        block = yaml.safe_dump({"calibration": cal}, sort_keys=False)
        head = text.split("\ncalibration:")[0].rstrip("\n")
        # keep the comment lines that sit directly above the calibration block
        p.write_text(head + "\n" + block, encoding="utf-8")


def load_config(root: str | Path | None = None) -> Config:
    r = Path(root).resolve() if root else find_root()
    cfg = Config(root=r)
    for name in FILES:
        p = r / "config" / f"{name}.yaml"
        data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None
        if name == "code_limits":
            cfg.code_limits = data or []
        else:
            setattr(cfg, name, data or {})
    return cfg
