"""Shared catalog spellings. These functions do not infer user intent or authority."""

import re
import unicodedata

from .robas_dgb_input import _SOURCED_MATERIALS

MATERIAL_ALIASES = {
    "100cr6": ("100Cr6-IBC", "ALIAS"), "100cr6钢": ("100Cr6-IBC", "ALIAS"),
    "gcr15": ("100Cr6-IBC", "NOMINAL_PROXY"),
    "m50": ("M50-VIMVAR-NOMINAL", "ALIAS"), "m50钢": ("M50-VIMVAR-NOMINAL", "ALIAS"),
    "vim-var m50": ("M50-VIMVAR-NOMINAL", "ALIAS"),
    "si3n4": ("Si3N4-JTEKT", "ALIAS"), "氮化硅": ("Si3N4-JTEKT", "ALIAS"),
    "氮化硅陶瓷": ("Si3N4-JTEKT", "ALIAS"), "轴承级氮化硅": ("Si3N4-JTEKT", "ALIAS"),
    "氮化硅球": ("Si3N4-JTEKT", "ALIAS"), "氮化硅陶瓷球": ("Si3N4-JTEKT", "ALIAS"), "si3n4陶瓷": ("Si3N4-JTEKT", "ALIAS"),
    "c45": ("C45-OVAKO", "ALIAS"), "45钢": ("C45-OVAKO", "NOMINAL_PROXY"),
}
MATERIAL_CATEGORIES = {
    "陶瓷": ("ceramic",), "陶瓷球": ("ceramic",), "ceramic": ("ceramic",),
    "轴承钢": ("conventional bearing steel", "high-temperature bearing steel"),
    "普通轴承钢": ("conventional bearing steel",), "常规轴承钢": ("conventional bearing steel",),
    "高碳铬轴承钢": ("conventional bearing steel",),
    "高温轴承钢": ("high-temperature bearing steel",), "高温钢": ("high-temperature bearing steel",),
}
MATERIAL_PARTS = {
    "ball_material": "rec 8.1", "outer_ring_material": "rec 8.2.1", "inner_ring_material": "rec 8.2.2",
    "shaft_material": "rec 8.3", "housing_material": "rec 8.4", "cage_material": "rec 8.5",
}
MATERIAL_FAMILIES = {"100Cr6-IBC": "conventional bearing steel", "M50-VIMVAR-NOMINAL": "high-temperature bearing steel",
                     "Si3N4-JTEKT": "ceramic", "C45-OVAKO": "structural steel"}
_LUBRICATION = {"oil": ("oil", "oil lubrication", "oil lubricated", "用油润滑", "油润滑方式", "油润滑", "油",
                         "油浴润滑", "喷油润滑", "oil bath lubrication", "oil jet lubrication"),
                "grease": ("grease", "grease lubrication", "脂润滑方式", "脂润滑", "润滑脂", "用脂", "脂")}


def label_key(label: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split())


def lubrication_mode(label: str) -> str:
    key = label_key(label)
    return next((mode for mode, forms in _LUBRICATION.items() if key in forms), key)


def oil_key(label: str) -> str:
    return label_key(label).removeprefix("lubricant:").replace(" ", "").removeprefix("iso")


def material_record(label: str, *, allow_alias: bool) -> tuple[str, str] | None:
    key = label_key(label).removeprefix("material:").strip()
    for name in _SOURCED_MATERIALS:
        if key == name.casefold():
            return name, "EXACT"
    return MATERIAL_ALIASES.get(key) if allow_alias else None


def material_label(label: str) -> str:
    """Keep a catalog grade when its description names the same material family."""
    label = label.strip()
    key = label_key(label)
    if key in MATERIAL_CATEGORIES or material_record(key, allow_alias=True):
        return label
    for category, families in MATERIAL_CATEGORIES.items():
        if key.endswith(category):
            grade = label[:-len(category)].strip()
            record = material_record(grade, allow_alias=True)
            if record and MATERIAL_FAMILIES[record[0]] in families:
                return grade
    return label


def material_ids(label: str) -> set[str]:
    label = material_label(label)
    families = MATERIAL_CATEGORIES.get(label_key(label))
    if families:
        return {name for name, family in MATERIAL_FAMILIES.items() if family in families}
    record = material_record(label, allow_alias=True)
    return {record[0]} if record else set()


def applicable_materials(part: str) -> set[str]:
    return {name for name, entry in _SOURCED_MATERIALS.items() if MATERIAL_PARTS[part] in entry[0]}


def material_catalog_hint() -> str:
    """Give the extractor only the names and component scopes used by the compiler."""
    rows = [f"{name} ({family}): " + ", ".join(
        part for part in MATERIAL_PARTS if name in applicable_materials(part)
    ) for name, family in MATERIAL_FAMILIES.items()]
    return "\n".join(rows) + "\n可用类别：" + "、".join(MATERIAL_CATEGORIES)


def material_tokens(quote: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", unicodedata.normalize("NFKC", quote))


def explicit_material_codes(quote: str) -> dict[str, str]:
    """Recognize catalog codes for contradiction checks, without requiring one in a quote."""
    return {code: record[0] for code in material_tokens(quote) if (record := material_record(code, allow_alias=True))}
