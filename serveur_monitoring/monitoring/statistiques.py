"""Statistiques d'une période : utilisées par l'API et par le rapport d'audit."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import parametres
from .modeles import Excursion, Mesure, Refrigerateur


def mesures_officielles(db: Session, frigo: Refrigerateur, debut: datetime, fin: datetime) -> list[Mesure]:
    """Mesures réelles (capteur et saisies manuelles), sans les mesures simulées."""
    return db.scalars(select(Mesure)
                      .where(Mesure.refrigerateur_id == frigo.id, Mesure.ts_mesure >= debut, Mesure.ts_mesure < fin,
                             Mesure.source != "simulee")
                      .order_by(Mesure.ts_mesure, Mesure.id)).all()


def excursions_periode(db: Session, frigo: Refrigerateur, debut: datetime, fin: datetime,
                       type_: str | None = None) -> list[Excursion]:
    requete = select(Excursion).where(Excursion.refrigerateur_id == frigo.id, Excursion.test.is_(False),
                                      Excursion.debut < fin,
                                      (Excursion.fin.is_(None)) | (Excursion.fin >= debut))
    if type_:
        requete = requete.where(Excursion.type == type_)
    return db.scalars(requete.order_by(Excursion.debut)).all()


def calculer(db: Session, frigo: Refrigerateur, debut: datetime, fin: datetime) -> dict:
    intervalle = timedelta(minutes=parametres.lire(db, "intervalle_releve_min"))
    mesures = mesures_officielles(db, frigo, debut, fin)
    temperatures = [m.temperature_c for m in mesures]
    attendues = max(1, int((fin - debut) / intervalle))
    dans_plage = sum(1 for m in mesures if m.etat != "hors_plage")

    trous = []
    reperes = [debut] + [m.ts_mesure for m in mesures] + [fin]
    for avant, apres in zip(reperes, reperes[1:]):
        if apres - avant > 2 * intervalle:
            trous.append({"debut": avant, "fin": apres, "duree_min": int((apres - avant).total_seconds() // 60)})

    excursions = excursions_periode(db, frigo, debut, fin, "temperature")
    return {
        "debut": debut, "fin": fin, "nb_mesures": len(mesures), "attendues": attendues,
        "completude_pct": round(min(100.0, 100.0 * len(mesures) / attendues), 1),
        "t_min": min(temperatures) if temperatures else None,
        "t_max": max(temperatures) if temperatures else None,
        "t_moyenne": round(sum(temperatures) / len(temperatures), 2) if temperatures else None,
        "pct_dans_plage": round(100.0 * dans_plage / len(mesures), 1) if mesures else None,
        "nb_hors_plage": len(mesures) - dans_plage,
        "nb_excursions": len(excursions),
        "nb_critiques": sum(1 for e in excursions if e.critique_le is not None),
        "nb_manuelles": sum(1 for m in mesures if m.source == "manuelle"),
        "nb_differees": sum(1 for m in mesures if m.differee),
        "trous": trous,
        "mesures": mesures,
        "excursions": excursions,
    }
