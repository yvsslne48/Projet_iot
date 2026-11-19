"""WhatsApp et appels d'alerte (CallMeBot, gratuit) : ce qu'il faut au tableau de bord pour relier chaque personne."""
from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..modeles import Utilisateur
from ..notifications import NIVEAUX_APPEL
from ..qr import qr_svg
from ..securite import exiger_admin, session_db
from ..temps import maintenant
from ..verification import equipe

routeur = APIRouter(prefix="/api/v1/admin/whatsapp", tags=["WhatsApp et appels"])

MESSAGE_ACTIVATION = "I allow callmebot to send me messages"
BOT_APPELS = "CallMeBot_txtbot"


@routeur.get("", summary="WhatsApp et appels d'alerte : qui est relié, et comment relier les autres")
def etat_whatsapp(request: Request, admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    numero = request.app.state.reglages.callmebot_whatsapp
    # Le lien ouvre WhatsApp sur la conversation avec CallMeBot, le message d'activation déjà écrit.
    lien = f"https://wa.me/{re.sub(r'[^0-9]', '', numero)}?text={quote(MESSAGE_ACTIVATION)}"
    lien_appels = f"https://t.me/{BOT_APPELS}"
    return {"numero_callmebot": numero, "message_activation": MESSAGE_ACTIVATION,
            "lien_activation": lien, "qr_activation": qr_svg(lien),
            "bot_appels": f"@{BOT_APPELS}", "lien_appels": lien_appels, "qr_appels": qr_svg(lien_appels),
            "niveaux_appel": list(NIVEAUX_APPEL),
            "personnes": [{"id": u.id, "nom": u.nom, "niveau": u.niveau, "whatsapp_numero": u.whatsapp_numero,
                           "whatsapp_relie": bool(u.whatsapp_numero and u.whatsapp_cle),
                           "appel_compte": u.appel_compte} for u in equipe(db, maintenant())]}
