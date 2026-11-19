"""Journal d'audit chaîné : chaque entrée contient l'empreinte SHA-256 de la précédente.

Modifier ou supprimer une ligne casse la chaîne, et la vérification le montre aussitôt.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .modeles import JournalAudit, Utilisateur
from .temps import iso, maintenant

HASH_INITIAL = "0" * 64


def _contenu(e: JournalAudit) -> str:
    return "|".join([e.hash_precedent, iso(e.ts) or "", str(e.utilisateur_id or ""), e.acteur, e.action,
                     e.objet or "", e.details or "", e.ip or ""])


def calculer_hash(e: JournalAudit) -> str:
    return hashlib.sha256(_contenu(e).encode("utf-8")).hexdigest()


def journaliser(db: Session, action: str, objet: str | None = None, details: dict | None = None, *,
                utilisateur: Utilisateur | None = None, acteur: str | None = None, ip: str | None = None,
                ts: datetime | None = None) -> JournalAudit:
    precedente = db.scalar(select(JournalAudit).order_by(JournalAudit.id.desc()).limit(1))
    entree = JournalAudit(
        ts=(ts or maintenant()).replace(microsecond=0),
        utilisateur_id=utilisateur.id if utilisateur else None,
        acteur=acteur or (utilisateur.nom if utilisateur else "système"),
        action=action,
        objet=objet,
        details=json.dumps(details, ensure_ascii=False, sort_keys=True, default=str) if details else None,
        ip=ip,
        hash_precedent=precedente.hash if precedente else HASH_INITIAL,
    )
    entree.hash = calculer_hash(entree)
    db.add(entree)
    db.flush()
    return entree


def verifier_chaine(db: Session) -> dict:
    """Recalcule toute la chaîne. Retourne le nombre d'entrées et la première entrée incohérente."""
    precedent = HASH_INITIAL
    nombre = 0
    for entree in db.scalars(select(JournalAudit).order_by(JournalAudit.id)):
        nombre += 1
        if entree.hash_precedent != precedent or calculer_hash(entree) != entree.hash:
            return {"intacte": False, "entrees": nombre, "premiere_entree_alteree": entree.id}
        precedent = entree.hash
    return {"intacte": True, "entrees": nombre, "premiere_entree_alteree": None, "dernier_hash": precedent}


def entree_vers_dict(e: JournalAudit) -> dict:
    return {"id": e.id, "ts": iso(e.ts), "acteur": e.acteur, "utilisateur_id": e.utilisateur_id,
            "action": e.action, "objet": e.objet, "details": json.loads(e.details) if e.details else None,
            "ip": e.ip, "hash": e.hash}
