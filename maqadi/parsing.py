"""Item format, Arabic text clean-up, and a simple reader used when the AI is unavailable."""

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SECTIONS = {
    "produce": "🥬 خضار وفواكه",
    "dairy": "🥛 ألبان وبيض",
    "bakery": "🍞 مخبوزات",
    "meat": "🍗 لحوم ودواجن وأسماك",
    "pantry": "🥫 مواد غذائية",
    "drinks": "🧃 مشروبات",
    "frozen": "🧊 مجمدات",
    "household": "🧽 تنظيف ومنزل",
    "baby": "🍼 أطفال",
    "pharmacy": "💊 صيدلية وعناية",
    "other": "🛒 أخرى",
}
Section = Literal[
    "produce",
    "dairy",
    "bakery",
    "meat",
    "pantry",
    "drinks",
    "frozen",
    "household",
    "baby",
    "pharmacy",
    "other",
]
MAX_ITEMS = 50


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=80)
    quantity: Decimal | None = None
    unit: str | None = Field(default=None, max_length=20)
    note: str | None = Field(default=None, max_length=120)
    section: Section = "other"
    urgent: bool = False
    uncertain: bool = False

    @field_validator("name", "unit", "note", mode="before")
    @classmethod
    def tidy(cls, value):
        if isinstance(value, str):
            value = " ".join(
                "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in value).split()
            )
            return value or None
        return value

    @field_validator("quantity")
    @classmethod
    def sensible(cls, value):
        if value is None:
            return None
        if not value.is_finite() or not 0 < value <= 10000:
            return None
        return round(value, 3)


def normalise(name: str) -> str:
    """Makes «الحليب», «حليب» and «حَليب» count as the same item."""
    text = unicodedata.normalize("NFKC", name).lower()
    text = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)
    text = re.sub("[أإآٱ]", "ا", text).replace("ى", "ي").replace("ة", "ه")
    words = [w[2:] if w.startswith("ال") and len(w) > 4 else w for w in text.split()]
    return " ".join(words)


_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
_UNITS = {
    "كيلو": "كجم",
    "كجم": "كجم",
    "كغ": "كجم",
    "جرام": "جم",
    "غرام": "جم",
    "لتر": "لتر",
    "علبة": "علبة",
    "علب": "علبة",
    "حبة": "حبة",
    "حبات": "حبة",
    "كرتون": "كرتون",
    "كيس": "كيس",
    "ربطة": "ربطة",
    "kg": "كجم",
}


def read_simply(text: str) -> list[Item]:
    """Splits typed text on lines and commas, with a number and unit if they are clear."""
    items = []
    for part in re.split(r"[\n,،؛;]+", text.translate(_DIGITS)):
        words = part.strip(" .-•*").split()
        quantity = unit = None
        for i in (0, len(words) - 1):
            if len(words) < 2:
                break
            match = re.fullmatch(r"[x×]?(\d+(?:\.\d+)?)[x×]?", words[i])
            if match:
                try:
                    quantity = Decimal(match[1])
                except InvalidOperation:
                    break
                words.pop(i)
                break
        for i in (0, len(words) - 1):
            if len(words) > 1 and words[i] in _UNITS:
                unit = _UNITS[words.pop(i)]
                quantity = quantity or Decimal(1)
                break
        name = " ".join(words)[:80]
        if name and not name.isdigit():
            items.append(Item(name=name, quantity=quantity, unit=unit))
    return items[:MAX_ITEMS]
