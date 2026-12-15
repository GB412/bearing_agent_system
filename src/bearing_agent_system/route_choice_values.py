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
    "氮化硅陶瓷球": ("Si3N4-JTEKT", "ALIAS"), "si3n4陶瓷": ("Si3N4-JTEKT", "ALIAS"),
    "c45": ("C45-OVAKO", "ALIAS"), "45钢": ("C45-OVAKO", "NOMINAL_PROXY"),
}
MATERIAL_CATEGORIES = {
    "陶瓷": ("ceramic",), "陶瓷球": ("ceramic",), "ceramic": ("ceramic",),
    "轴承钢": ("conventional bearing steel", "high-temperature bearing steel"),
    "普通轴承钢": ("conventional bearing steel",), "常规轴承钢": ("conventional bearing steel",),
    "高碳铬轴承钢": ("conventional bearing steel",),
    "高温轴承钢": ("high-temperature bearing steel",), "高温钢": ("high-temperature bearing steel",),
}
_LUBRICATION = {"oil": ("oil", "oil lubrication", "oil lubricated", "用油润滑", "油润滑方式", "油润滑", "油"),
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


def cited_choice(field: str, value: str, quote: str) -> str | None:
    """Match known catalog spellings without replacing the user's material grade or category."""
    key, source = label_key(value), label_key(quote)
    if field == "lubrication_mode":
        mode = lubrication_mode(value)
        if mode in _LUBRICATION:
            forms = tuple(form for form in _LUBRICATION[mode] if len(form) > 1 and form != mode)
            return mode if source in _LUBRICATION[mode] or any(_label_search(form, source) for form in forms) else None
    elif field == "lubricant":
        grade = re.fullmatch(r"(vg|sae|turbine)(\d+(?:w(?:-\d+)?)?)", oil_key(value))
        if grade:
            family, number = grade.groups()
            numeral = r"\s*-\s*".join(number.split("-"))
            if not re.search(rf"(?<![a-z0-9]){family}\s*{numeral}(?![a-z0-9.]|\s*-\s*\d)", source):
                return None
            prefix = {"vg": "VG", "sae": "SAE ", "turbine": "Turbine "}[family]
            return prefix + number.upper()
        key = label_key(value).removeprefix("lubricant:").strip()
    elif field == "materials" or field.endswith("_material"):
        record = material_record(value, allow_alias=True)
        if record:
            name, kind = record
            forms = [alias for alias, (canonical, relation) in MATERIAL_ALIASES.items()
                     if canonical == name and (kind != "NOMINAL_PROXY" or relation == kind)]
            # A proxy name comes from the user's quote, never from a canonicalized proposal.
            if kind != "NOMINAL_PROXY":
                forms.append(name.casefold())
            matches = [item for form in forms if (item := _label_search(form, source))]
            if matches:
                matched = r"\s+".join(map(re.escape, max(matches, key=len).split()))
                original = re.search(matched, unicodedata.normalize("NFKC", quote), re.I)
                return original.group() if original else max(matches, key=len)
        family = MATERIAL_CATEGORIES.get(key)
        if family:
            # Preserve a more specific description when the category appears inside it, e.g.
            # 陶瓷 in 氮化硅陶瓷 or 轴承钢 in 高温轴承钢.
            spans = {form for form in (*MATERIAL_CATEGORIES, *MATERIAL_ALIASES) if _label_search(form, source)}
            matches = [form for form in spans if MATERIAL_CATEGORIES.get(form) == family]
            if matches:
                match = max(matches, key=len)
                narrower = [form for form in spans if form != match and match in form and source.count(match) == 1]
                return max(narrower, key=len) if narrower else match
    if _label_search(key, source):
        return value.strip()
    return None


def _label_search(label: str, source: str) -> str | None:
    if not label:
        return None
    if not label.isascii():
        return label if label in source else None
    match = re.search(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])", source)
    return match.group() if match else None
