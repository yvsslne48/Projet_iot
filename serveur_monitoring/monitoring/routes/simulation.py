"""Simulation sur le réfrigérateur virtuel FRIGO-TEST : tester toute la chaîne d'alerte sans attendre.

Chaque relevé simulé avance une horloge virtuelle de 20 min : 31 relevés suffisent pour voir l'alerte de 8 h
et l'état critique de 10 h. Les mesures, excursions, tickets et notifications sont marqués « test » et exclus
des statistiques et des rapports officiels.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from ..audit import journaliser
from ..modeles import Utilisateur
from ..simulateur import injecter
from ..securite import adresse_client, exiger_admin, session_db

routeur = APIRouter(prefix="/api/v1/simulation", tags=["Simulation"])


class Scenario(BaseModel):
    temperatures: list[float] | None = Field(None, max_length=200, description="Ex. : [5, 9.5, 9.5, 9.5, 5]")
    temperature: float | None = Field(None, ge=-50, le=100, description="Ou une seule valeur répétée...")
    nombre: int = Field(1, ge=1, le=200, description="...ce nombre de fois")
    intervalle_min: int = Field(20, ge=1, le=240, description="Avance de l'horloge virtuelle par relevé")
    reinitialiser: bool = Field(False, description="Clore l'excursion de test en cours et repartir de zéro")

    @model_validator(mode="after")
    def une_source(self):
        if not self.temperatures and self.temperature is None:
            raise ValueError("Donnez « temperatures » (liste) ou « temperature » et « nombre ».")
        return self


@routeur.post("", summary="Injecter des relevés simulés (administrateur)")
def simuler(scenario: Scenario, request: Request, admin: Utilisateur = Depends(exiger_admin),
            db: Session = Depends(session_db)):
    valeurs = scenario.temperatures or [scenario.temperature] * scenario.nombre
    frigo, releves = injecter(db, request.app.state.reglages, valeurs, scenario.intervalle_min, scenario.reinitialiser)
    journaliser(db, "simulation", frigo.nom, {"temperatures": valeurs, "intervalle_min": scenario.intervalle_min,
                                              "reinitialiser": scenario.reinitialiser},
                utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return {"refrigerateur": frigo.nom, "releves": releves,
            "info": "Les notifications [TEST] partent dans les secondes qui viennent."}
