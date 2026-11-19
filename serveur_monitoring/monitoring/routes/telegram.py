"""Telegram (administrateur) : état du bot et des comptes reliés, pour le tableau de bord."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..modeles import Utilisateur
from ..securite import exiger_admin, session_db
from ..temps import maintenant
from ..verification import equipe

routeur = APIRouter(prefix="/api/v1/admin/telegram", tags=["Telegram"])


@routeur.get("", summary="Bot Telegram : configuré ? quelles personnes sont reliées ?")
def etat_telegram(request: Request, admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    reglages = request.app.state.reglages
    return {"configure": bool(reglages.telegram_jeton), "bot": request.app.state.telegram_nom,
            "alertes_personnelles": reglages.telegram_alertes_personnelles,
            "personnes": [{"id": u.id, "nom": u.nom, "niveau": u.niveau, "relie": bool(u.telegram_chat_id)}
                          for u in equipe(db, maintenant())]}
