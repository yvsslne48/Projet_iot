"""Sauvegarde quotidienne de la base, pendant que le serveur tourne.

La copie passe par l'API de sauvegarde de SQLite : elle est cohérente même si des mesures arrivent pendant la copie.
L'empreinte SHA-256 de chaque copie est écrite dans le journal d'audit : un auditeur peut vérifier qu'une copie
n'a pas été modifiée. Mettez DOSSIER_SAUVEGARDES sur un dossier synchronisé (OneDrive, Google Drive...) pour avoir
aussi une copie hors du PC.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.engine import make_url

PREFIXE = "monitoring-"


def fichier_base(url: str) -> Path:
    return Path(make_url(url).database or "")


def sauvegardes(dossier: Path) -> list[Path]:
    """Copies existantes, de la plus ancienne à la plus récente (le nom contient la date)."""
    return sorted(dossier.glob(f"{PREFIXE}*.db")) if dossier.exists() else []


def sauvegarder(source: Path, dossier: Path, quand: datetime, a_garder: int = 30) -> tuple[Path, str]:
    """Copie la base dans `dossier`, garde les `a_garder` plus récentes. Retourne (fichier, empreinte SHA-256)."""
    dossier.mkdir(parents=True, exist_ok=True)
    cible = dossier / f"{PREFIXE}{quand:%Y%m%d-%H%M%S}.db"
    provisoire = cible.with_suffix(".tmp")
    origine = sqlite3.connect(str(source))
    try:
        copie = sqlite3.connect(str(provisoire))
        try:
            origine.backup(copie)
        finally:
            copie.close()
    finally:
        origine.close()
    provisoire.replace(cible)
    empreinte = hashlib.sha256(cible.read_bytes()).hexdigest()
    for ancienne in sauvegardes(dossier)[:-a_garder] if a_garder > 0 else []:
        ancienne.unlink(missing_ok=True)
    return cible, empreinte


def derniere_sauvegarde(dossier: Path) -> datetime | None:
    copies = sauvegardes(dossier)
    if not copies:
        return None
    try:
        return datetime.strptime(copies[-1].stem[len(PREFIXE):], "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def sauvegarde_due(dossier: Path, quand: datetime, periode: timedelta = timedelta(hours=24)) -> bool:
    derniere = derniere_sauvegarde(dossier)
    return derniere is None or quand - derniere >= periode
