"""Réception des mesures envoyées par les capteurs (même format que le serveur de test)."""
from __future__ import annotations

import json
import math
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit import journaliser
from ..modeles import Mesure, MesureRejetee
from ..moteur import fermer_silence, ingerer
from ..securite import adresse_client, session_db, sonde_authentifiee
from ..temps import iso, lire_iso, maintenant

routeur = APIRouter(tags=["Capteurs"])


class MesureCapteur(BaseModel):
    """Contrat JSON du cahier des charges (section 5)."""
    device_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    seq: StrictInt = Field(ge=0)
    ts: str
    temperature_c: float = Field(ge=-50, le=100)
    humidity_pct: float | None = Field(default=None, ge=0, le=100)
    battery_v: float | None = None
    rssi_dbm: StrictInt | None = None
    fw: str | None = Field(default=None, max_length=32)

    @field_validator("temperature_c", "humidity_pct")
    @classmethod
    def fini(cls, valeur):
        if valeur is not None and not math.isfinite(valeur):
            raise ValueError("nombre fini attendu")
        return valeur


def _raison(erreur: ValidationError) -> str:
    return " ; ".join(f"{'.'.join(str(x) for x in e['loc'])} : {e['msg']}" for e in erreur.errors())


@routeur.post("/api/v1/mesures", summary="Recevoir une mesure d'un capteur",
              responses={201: {"description": "Mesure enregistrée"}, 200: {"description": "Déjà reçue (doublon)"},
                         202: {"description": "Mesure invalide : gardée à part, le capteur peut passer à la suivante"},
                         401: {"description": "Jeton du capteur absent ou inconnu"},
                         403: {"description": "device_id différent de celui du jeton"}})
def recevoir_mesure(request: Request, donnees: Any = Body(...), authorization: str | None = Header(None),
                    db: Session = Depends(session_db)):
    reglages = request.app.state.reglages
    sonde = sonde_authentifiee(db, authorization)
    if not isinstance(donnees, dict):
        raise HTTPException(400, "Le corps doit être un objet JSON.")
    if donnees.get("device_id") != sonde.device_id:
        raise HTTPException(403, f"device_id « {donnees.get('device_id')} » ne correspond pas au jeton "
                                 f"(attendu : {sonde.device_id}).")
    quand = maintenant()
    try:
        mesure = MesureCapteur.model_validate(donnees)
        ts = lire_iso(mesure.ts)
        if ts > quand + timedelta(minutes=10):
            raise ValueError(f"ts {mesure.ts} est dans le futur : l'horloge du capteur est-elle réglée ?")
    except (ValidationError, ValueError) as erreur:
        # Réponse 2xx volontaire : le capteur retire cette mesure de sa file au lieu de la renvoyer sans fin.
        raison = _raison(erreur) if isinstance(erreur, ValidationError) else str(erreur)
        db.add(MesureRejetee(sonde_id=sonde.id, ts_reception=quand, raison=raison[:500],
                             contenu=json.dumps(donnees, ensure_ascii=False)[:4000]))
        sonde.nb_rejetees += 1
        journaliser(db, "mesure_rejetee", f"sonde {sonde.device_id}", {"raison": raison[:500]},
                    acteur=f"capteur {sonde.device_id}", ip=adresse_client(request), ts=quand)
        db.commit()
        return JSONResponse({"statut": "rejetee", "raison": raison}, status_code=202)

    doublon = db.scalar(select(Mesure.id).where(Mesure.sonde_id == sonde.id, Mesure.seq == mesure.seq,
                                                Mesure.ts_mesure.between(ts - timedelta(seconds=5),
                                                                         ts + timedelta(seconds=5))))
    if doublon is not None:
        return JSONResponse({"statut": "doublon", "seq": mesure.seq}, status_code=200)

    sonde.derniere_reception, sonde.dernier_rssi, sonde.dernier_fw = quand, mesure.rssi_dbm, mesure.fw
    sonde.dernier_seq = mesure.seq
    fermer_silence(db, reglages, sonde, quand)
    resultat = ingerer(db, reglages, frigo=sonde.refrigerateur, sonde=sonde, seq=mesure.seq, ts=ts,
                       temperature=mesure.temperature_c, humidite=mesure.humidity_pct, ts_reception=quand,
                       rssi=mesure.rssi_dbm, fw=mesure.fw)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return JSONResponse({"statut": "doublon", "seq": mesure.seq}, status_code=200)
    return JSONResponse({"statut": "enregistree", "seq": mesure.seq, "ts": iso(ts), "etat": resultat.etat,
                         "compteur": resultat.compteur, "niveau": f"N{resultat.niveau}" if resultat.niveau else "",
                         "hors_ordre": resultat.hors_ordre}, status_code=201)
