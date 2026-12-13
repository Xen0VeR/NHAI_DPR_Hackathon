"""Neutral model interfaces (spec section 8.1).

The rest of the code talks to models only through these types. Each adapter
translates them to the native format of its model. No module outside
``dprcheck.models`` imports a model package.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal, Protocol, runtime_checkable


@dataclass
class Question:
    name: str
    qtype: Literal["yesno", "choice"]
    instructions: str
    options: dict[str, str] = field(default_factory=dict)  # option name -> short description; empty for yesno

    def option_names(self) -> list[str]:
        return ["yes", "no"] if self.qtype == "yesno" else list(self.options)


@dataclass
class Decision:
    name: str
    answer: str                 # chosen option, or "yes" / "no"
    probs: dict[str, float]     # probability per option
    confidence: float           # probability of the chosen option
    abstain: bool               # model declined or input off distribution
    model: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Decision":
        return cls(
            name=d["name"],
            answer=d["answer"],
            probs={k: float(v) for k, v in (d.get("probs") or {}).items()},
            confidence=float(d["confidence"]),
            abstain=bool(d.get("abstain", False)),
            model=d.get("model", ""),
        )


@runtime_checkable
class DecisionModel(Protocol):
    name: str
    version: str

    def decide(self, state: str | dict, questions: list[Question]) -> list[Decision]: ...


@runtime_checkable
class PageVision(Protocol):
    name: str
    version: str

    def classify(self, image_path: str, labels: list[str]) -> Decision: ...

    def text_boxes(self, image_path: str) -> list[dict]: ...
    # each dict: text, x0, y0, x1, y1 in page pixels, score


@runtime_checkable
class OcrModel(Protocol):
    name: str
    version: str

    def table(self, image_path: str) -> list[list[str]]: ...

    def extract(self, image_path: str, schema: dict) -> dict: ...


class ModelUnavailable(RuntimeError):
    """Raised by an adapter when its package, weights or server are missing.

    The registry catches it and hands out the fallback instead.
    """
