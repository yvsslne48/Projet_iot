"""Heures : tout est stocké en UTC (sans fuseau) ; l'affichage se fait à l'heure locale du laboratoire."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo


def maintenant() -> datetime:
    """Heure UTC actuelle, sans fuseau (format de stockage)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt: datetime | None) -> str | None:
    """2026-10-30T12:40:00Z, ou None."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def lire_iso(texte: str) -> datetime:
    """Lit une date ISO 8601 avec fuseau (Z ou +01:00) et la ramène en UTC sans fuseau."""
    if not isinstance(texte, str):
        raise ValueError("date ISO 8601 attendue, ex. 2026-10-30T12:40:00Z")
    brut = texte.strip()
    if brut.endswith(("Z", "z")):
        brut = brut[:-1] + "+00:00"
    try:
        date = datetime.fromisoformat(brut)
    except ValueError:
        raise ValueError(f"date illisible : « {texte} » (attendu : 2026-10-30T12:40:00Z)") from None
    if date.tzinfo is None:
        raise ValueError("la date doit indiquer son fuseau (Z pour UTC)")
    return date.astimezone(timezone.utc).replace(tzinfo=None)


@lru_cache(maxsize=8)
def _zone(fuseau: str) -> ZoneInfo:
    return ZoneInfo(fuseau)


def en_local(dt: datetime, fuseau: str) -> datetime:
    return dt.replace(tzinfo=timezone.utc).astimezone(_zone(fuseau))


def heure_locale(dt: datetime | None, fuseau: str, format_: str = "%d/%m/%Y %H:%M") -> str:
    return en_local(dt, fuseau).strftime(format_) if dt else ""


def duree_lisible(duree: timedelta) -> str:
    """40 min, 2 h 05 min, 3 j 4 h."""
    minutes = max(0, int(duree.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min"
    heures, minutes = divmod(minutes, 60)
    if heures < 24:
        return f"{heures} h {minutes:02d} min" if minutes else f"{heures} h"
    jours, heures = divmod(heures, 24)
    return f"{jours} j {heures} h" if heures else f"{jours} j"


def temperature_texte(valeur: float | None) -> str:
    """5,4 °C (virgule décimale)."""
    return "?" if valeur is None else f"{valeur:.1f} °C".replace(".", ",")
