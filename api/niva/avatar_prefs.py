"""Validated living-avatar preferences. Outfit art is resolved on the client."""

from __future__ import annotations

ALLOWED_OUTFITS = (
    "default",
    "summer",
    "southwest_monsoon",
    "northeast_monsoon",
    "mild_kerala",
    "hill_cold",
    "genz_casual",
    "genz_smart",
    "christmas",
    "onam",
    "vishu",
    "eid",
    "diwali",
    "holi",
    "navratri",
    "pongal",
    "thrissur_pooram",
    "new_year",
)

ALLOWED_FESTIVALS = (
    "christmas",
    "onam",
    "vishu",
    "eid",
    "diwali",
    "holi",
    "navratri",
    "pongal",
    "thrissur_pooram",
    "new_year",
)

ALLOWED_MOTION = ("full", "reduced")
ALLOWED_OUTFIT_MODE = ("automatic", "manual")
ALLOWED_REGION = ("coastal", "midland", "hill")

DEFAULT_AVATAR_PREFS = {
    "enabled": True,
    "motion": "full",
    "outfitMode": "automatic",
    "manualOutfit": "default",
    "festivalOptIn": [],
    "seasonRegion": "midland",
    "timezone": "",
    "soundReactions": True,
}


def _as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def normalize_avatar_prefs(raw) -> dict:
    data = raw if isinstance(raw, dict) else {}
    prefs = dict(DEFAULT_AVATAR_PREFS)
    prefs["enabled"] = _as_bool(data.get("enabled", prefs["enabled"]), True)
    motion = str(data.get("motion") or prefs["motion"]).strip().lower()
    prefs["motion"] = motion if motion in ALLOWED_MOTION else "full"
    mode = str(data.get("outfitMode") or data.get("outfit_mode") or prefs["outfitMode"]).strip().lower()
    prefs["outfitMode"] = mode if mode in ALLOWED_OUTFIT_MODE else "automatic"
    outfit = str(data.get("manualOutfit") or data.get("manual_outfit") or prefs["manualOutfit"]).strip().lower()
    prefs["manualOutfit"] = outfit if outfit in ALLOWED_OUTFITS else "default"
    festivals = data.get("festivalOptIn", data.get("festival_opt_in", prefs["festivalOptIn"]))
    if not isinstance(festivals, list):
        festivals = []
    cleaned = []
    for item in festivals:
        key = str(item or "").strip().lower()
        if key in ALLOWED_FESTIVALS and key not in cleaned:
            cleaned.append(key)
    prefs["festivalOptIn"] = cleaned
    region = str(data.get("seasonRegion") or data.get("season_region") or prefs["seasonRegion"]).strip().lower()
    prefs["seasonRegion"] = region if region in ALLOWED_REGION else "midland"
    tz = str(data.get("timezone") or "").strip()
    prefs["timezone"] = tz[:100]
    prefs["soundReactions"] = _as_bool(
        data.get("soundReactions", data.get("sound_reactions", prefs["soundReactions"])),
        True,
    )
    return prefs


def merge_avatar_prefs(current, patch) -> dict:
    base = normalize_avatar_prefs(current)
    incoming = patch if isinstance(patch, dict) else {}
    merged = dict(base)
    for key in DEFAULT_AVATAR_PREFS:
        snake = "".join(["_" + c.lower() if c.isupper() else c for c in key]).lstrip("_")
        if key in incoming:
            merged[key] = incoming[key]
        elif snake in incoming:
            merged[key] = incoming[snake]
    return normalize_avatar_prefs(merged)
