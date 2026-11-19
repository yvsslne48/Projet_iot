"""Paramètres réglables par l'administrateur. Chaque changement exige un motif et va au journal d'audit."""
from __future__ import annotations

import json

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .audit import journaliser
from .modeles import Parametre, Utilisateur
from .temps import maintenant

DEFAUTS: dict[str, object] = {
    "intervalle_releve_min": 20,
    "seuil_n2": 4,
    "seuil_n3": 7,
    "delai_muet_min": 40,
    "alerte_8h_active": True,
    "duree_alerte_8h_h": 8,
    "duree_critique_h": 10,
    "delai_differee_min": 5,
}

DESCRIPTIONS = {
    "intervalle_releve_min": "Temps attendu entre deux relevés (calcul de la complétude, rappels du capteur muet)",
    "seuil_n2": "Relevé hors plage à partir duquel N2 est prévenu, sans ACK",
    "seuil_n3": "Relevé hors plage à partir duquel N3 est prévenu, sans ACK",
    "delai_muet_min": "Minutes sans mesure avant l'alerte « capteur muet »",
    "alerte_8h_active": "Prévenir N1, N2 et N3 après 8 h hors plage, même après un ACK",
    "duree_alerte_8h_h": "Durée hors plage de l'alerte « 8 h »",
    "duree_critique_h": "Durée hors plage après laquelle les réactifs sont perdus",
    "delai_differee_min": "Au-delà de ce retard, une mesure est notée « reçue en différé »",
}


def lire(db: Session, cle: str):
    ligne = db.get(Parametre, cle)
    return json.loads(ligne.valeur) if ligne else DEFAUTS[cle]


def tous(db: Session) -> dict[str, object]:
    return {cle: lire(db, cle) for cle in DEFAUTS}


def _valider(nouveaux: dict[str, object]) -> None:
    for cle, valeur in nouveaux.items():
        attendu = DEFAUTS[cle]
        if isinstance(attendu, bool):
            if not isinstance(valeur, bool):
                raise HTTPException(400, f"{cle} : vrai ou faux attendu.")
        elif not isinstance(valeur, int) or isinstance(valeur, bool) or valeur < 1:
            raise HTTPException(400, f"{cle} : nombre entier positif attendu.")
    if not 2 <= nouveaux["seuil_n2"] < nouveaux["seuil_n3"]:
        raise HTTPException(400, "Il faut 2 ≤ seuil_n2 < seuil_n3.")
    if nouveaux["duree_alerte_8h_h"] >= nouveaux["duree_critique_h"]:
        raise HTTPException(400, "duree_alerte_8h_h doit être inférieure à duree_critique_h.")


def modifier(db: Session, changements: dict[str, object], utilisateur: Utilisateur, motif: str,
             ip: str | None = None) -> dict[str, object]:
    inconnues = set(changements) - set(DEFAUTS)
    if inconnues:
        raise HTTPException(400, f"Paramètre(s) inconnu(s) : {', '.join(sorted(inconnues))}.")
    if not motif.strip():
        raise HTTPException(400, "Un motif est obligatoire pour modifier un paramètre.")
    actuels = tous(db)
    nouveaux = {**actuels, **changements}
    _valider(nouveaux)
    quand = maintenant()
    for cle, valeur in changements.items():
        if actuels[cle] == valeur:
            continue
        ligne = db.get(Parametre, cle) or Parametre(cle=cle)
        ligne.valeur = json.dumps(valeur)
        ligne.modifie_par, ligne.modifie_le, ligne.motif = utilisateur.id, quand, motif.strip()
        db.add(ligne)
        journaliser(db, "parametre_modifie", cle, {"avant": actuels[cle], "apres": valeur, "motif": motif.strip()},
                    utilisateur=utilisateur, ip=ip)
    return nouveaux
