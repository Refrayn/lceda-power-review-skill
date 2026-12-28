from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Any


class EvidenceError(ValueError):
    """Raised when a device evidence card is incomplete or untraceable."""


@dataclass(frozen=True)
class EvidenceValue:
    name: str
    value: float
    unit: str
    page: int
    section: str
    document_number: str
    document_revision: str
    document_url: str


@dataclass(frozen=True)
class EvidenceCard:
    id: str
    manufacturer: str
    part_number: str
    document_title: str
    document_number: str
    document_revision: str
    document_date: str
    document_url: str
    parameters: dict[str, EvidenceValue]

    def get(self, name: str) -> EvidenceValue:
        if name not in self.parameters:
            raise EvidenceError(f"证据卡 {self.id} 缺少参数 {name}")
        return self.parameters[name]

    def has(self, name: str) -> bool:
        return name in self.parameters


def _normalize_id(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def parse_evidence_card(payload: dict[str, Any]) -> EvidenceCard:
    for key in ("id", "manufacturer", "part_number", "document", "parameters"):
        if key not in payload:
            raise EvidenceError(f"证据卡缺少字段：{key}")
    document = payload["document"]
    if not isinstance(document, dict):
        raise EvidenceError("document 必须是对象")
    for key in ("title", "number", "revision", "date", "url"):
        if not document.get(key):
            raise EvidenceError(f"证据卡文档缺少 {key}")
    parameters: dict[str, EvidenceValue] = {}
    for name, raw in payload["parameters"].items():
        if not isinstance(raw, dict):
            raise EvidenceError(f"参数 {name} 必须是对象")
        value = raw.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise EvidenceError(f"参数 {name} 的 value 必须是数值")
        page = raw.get("page")
        if isinstance(page, bool) or not isinstance(page, int) or page <= 0:
            raise EvidenceError(f"参数 {name} 缺少正整数页码")
        for key in ("unit", "section"):
            if not raw.get(key):
                raise EvidenceError(f"参数 {name} 缺少 {key}")
        parameters[name] = EvidenceValue(
            name=name,
            value=float(value),
            unit=str(raw["unit"]),
            page=page,
            section=str(raw["section"]),
            document_number=str(document["number"]),
            document_revision=str(document["revision"]),
            document_url=str(document["url"]),
        )
    return EvidenceCard(
        id=str(payload["id"]),
        manufacturer=str(payload["manufacturer"]),
        part_number=str(payload["part_number"]),
        document_title=str(document["title"]),
        document_number=str(document["number"]),
        document_revision=str(document["revision"]),
        document_date=str(document["date"]),
        document_url=str(document["url"]),
        parameters=parameters,
    )


class EvidenceRegistry:
    def __init__(self, cards: list[EvidenceCard] | None = None) -> None:
        self.cards: dict[str, EvidenceCard] = {}
        self.by_part: dict[str, EvidenceCard] = {}
        for card in cards or []:
            self.register(card)

    def register(self, card: EvidenceCard) -> None:
        self.cards[card.id] = card
        self.by_part[_normalize_id(card.part_number)] = card

    def resolve(self, component: dict[str, Any]) -> EvidenceCard | None:
        card_id = component.get("evidence_card_id")
        if card_id in self.cards:
            return self.cards[card_id]
        model = (
            component.get("manufacturer_part")
            or component.get("value")
            or component.get("part_number")
            or ""
        )
        normalized = _normalize_id(str(model))
        for part, card in self.by_part.items():
            if normalized.startswith(part) or part in normalized:
                return card
        return None

    @classmethod
    def builtin(cls) -> "EvidenceRegistry":
        registry = cls()
        root = files("lceda_power_review").joinpath("cards")
        for resource in root.iterdir():
            if resource.name.endswith(".json"):
                registry.register(
                    parse_evidence_card(
                        json.loads(resource.read_text(encoding="utf-8"))
                    )
                )
        return registry


DEFAULT_REGISTRY = EvidenceRegistry.builtin()

