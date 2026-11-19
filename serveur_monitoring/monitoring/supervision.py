"""Surveillance qui tourne toutes les minutes, même quand aucune mesure n'arrive.

- Capteur muet : aucune mesure depuis delai_muet_min (40 min par défaut) → excursion « muet », ticket, N1.
  Sans ACK, N2 puis N3 sont prévenus au même rythme que pour la température (après 1 h puis 2 h),
  avec un rappel toutes les 20 min.
- Durées : l'alerte de 8 h et l'état critique de 10 h partent même si le capteur ne dit plus rien
  (par prudence, une excursion sans nouvelle mesure est considérée comme toujours en cours).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import parametres
from .config import Reglages
from .modeles import Excursion, Refrigerateur, Sonde
from .moteur import _ouvrir, notifier, verifier_durees
from .temps import duree_lisible


def superviser(db: Session, reglages: Reglages, quand: datetime) -> list[str]:
    params = parametres.tous(db)
    envoyees: list[str] = []

    en_cours = db.scalars(select(Excursion).where(Excursion.type == "temperature", Excursion.fin.is_(None),
                                                  Excursion.test.is_(False))).all()
    for excursion in en_cours:
        envoyees += verifier_durees(db, reglages, excursion, quand, params)

    delai = timedelta(minutes=params["delai_muet_min"])
    pas = timedelta(minutes=params["intervalle_releve_min"])
    sondes = db.scalars(select(Sonde).join(Refrigerateur)
                        .where(Sonde.actif.is_(True), Refrigerateur.actif.is_(True), Refrigerateur.virtuel.is_(False),
                               Sonde.derniere_reception.is_not(None))).all()
    for sonde in sondes:
        silence = quand - sonde.derniere_reception
        if silence <= delai:
            continue
        frigo = sonde.refrigerateur
        ouverte = db.scalar(select(Excursion).where(Excursion.type == "muet", Excursion.sonde_id == sonde.id,
                                                    Excursion.fin.is_(None)))
        if ouverte is None:
            ouverte = _ouvrir(db, type_="muet", frigo=frigo, sonde=sonde, debut=sonde.derniere_reception, test=False)
            ouverte.niveau_max, ouverte.derniere_relance_le = 1, quand
            envoyees += notifier(db, reglages, niveaux=[1], type_="muet", excursion=ouverte, test=False,
                                 titre=f"CAPTEUR MUET : {sonde.device_id}",
                                 message=f"Aucune mesure de {frigo.nom} depuis {duree_lisible(silence)}. "
                                         f"Vérifiez le capteur, son alimentation et le Wi-Fi.")
            continue
        if ouverte.premier_ack_le is not None:
            continue
        depuis_detection = quand - (ouverte.debut + delai)
        nouveaux = [n for n, seuil in ((2, params["seuil_n2"]), (3, params["seuil_n3"]))
                    if depuis_detection >= (seuil - 1) * pas and ouverte.niveau_max < n]
        relance_due = ouverte.derniere_relance_le is None or quand - ouverte.derniere_relance_le >= pas
        if relance_due:
            envoyees += notifier(db, reglages, niveaux=range(1, ouverte.niveau_max + 1), type_="muet",
                                 excursion=ouverte, test=False, titre=f"RAPPEL capteur muet : {sonde.device_id}",
                                 message=f"Toujours aucune mesure de {frigo.nom} depuis {duree_lisible(silence)}. "
                                         f"Personne n'a encore fait l'ACK.")
        for niveau in nouveaux:
            ouverte.niveau_max = niveau
            envoyees += notifier(db, reglages, niveaux=[niveau], type_="muet", excursion=ouverte, test=False,
                                 titre=f"CAPTEUR MUET N{niveau} : {sonde.device_id}",
                                 message=f"Aucune mesure de {frigo.nom} depuis {duree_lisible(silence)} et "
                                         f"personne n'a fait l'ACK : vous êtes prévenu en niveau N{niveau}.")
        if relance_due or nouveaux:
            ouverte.derniere_relance_le = quand
    return envoyees
