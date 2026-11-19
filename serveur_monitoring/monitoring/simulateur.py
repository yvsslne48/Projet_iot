"""Relevés simulés sur le réfrigérateur virtuel FRIGO-TEST (horloge virtuelle, tout marqué « test »)."""
from __future__ import annotations

from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .modeles import EtatRefrigerateur, Excursion, Refrigerateur, Sonde
from .moteur import ingerer
from .temps import iso, maintenant


def frigo_test(db: Session) -> tuple[Refrigerateur, Sonde]:
    frigo = db.scalar(select(Refrigerateur).where(Refrigerateur.virtuel.is_(True)).order_by(Refrigerateur.id).limit(1))
    if frigo is None or not frigo.sondes:
        raise HTTPException(500, "Réfrigérateur virtuel absent : redémarrez le serveur pour le recréer.")
    return frigo, frigo.sondes[0]


def injecter(db: Session, reglages, valeurs: list[float], intervalle_min: int = 20,
             reinitialiser: bool = False, depart=None) -> tuple[Refrigerateur, list[dict]]:
    """Fait passer des relevés simulés sur FRIGO-TEST, avec une horloge virtuelle. L'appelant valide la transaction."""
    frigo, sonde = frigo_test(db)
    quand = maintenant()
    etat = db.get(EtatRefrigerateur, frigo.id)
    if reinitialiser and etat is not None:
        for excursion in db.scalars(select(Excursion).where(Excursion.refrigerateur_id == frigo.id,
                                                            Excursion.fin.is_(None))):
            excursion.fin = excursion.derniere_mesure_ts or quand
        etat.etat, etat.compteur, etat.excursion_id = "inconnu", 0, None
        etat.dernier_normal_ts = etat.dernier_ts_traite = None
    pas = timedelta(minutes=intervalle_min)
    horloge = depart or ((etat.dernier_ts_traite + pas) if etat and etat.dernier_ts_traite else quand)
    seq = sonde.dernier_seq or 0
    releves = []
    for temperature in valeurs:
        seq += 1
        resultat = ingerer(db, reglages, frigo=frigo, sonde=sonde, seq=seq, ts=horloge, temperature=temperature,
                           humidite=50.0, ts_reception=quand, source="simulee", test=True)
        releves.append({"seq": seq, "ts_virtuel": iso(horloge), "temperature_c": temperature, "etat": resultat.etat,
                        "compteur": resultat.compteur, "niveau": f"N{resultat.niveau}" if resultat.niveau else "",
                        "notifications": resultat.notifications})
        horloge += pas
    sonde.dernier_seq = seq
    return frigo, releves
