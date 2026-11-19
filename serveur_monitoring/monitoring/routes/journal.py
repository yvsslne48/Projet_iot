"""Journal d'audit : consultation et vérification de la chaîne. Santé du serveur pour la supervision."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import VERSION
from ..audit import entree_vers_dict, verifier_chaine
from ..modeles import JournalAudit, Utilisateur
from ..sauvegarde import derniere_sauvegarde
from ..securite import exiger_lecture_audit, session_db
from ..temps import iso, lire_iso, maintenant

routeur = APIRouter(prefix="/api/v1", tags=["Audit"])


@routeur.get("/journal", summary="Journal d'audit (plus récent d'abord)")
def journal(debut: str | None = None, fin: str | None = None, action: str | None = None,
            limite: int = Query(200, ge=1, le=5000), u: Utilisateur = Depends(exiger_lecture_audit),
            db: Session = Depends(session_db)):
    requete = select(JournalAudit)
    try:
        if debut:
            requete = requete.where(JournalAudit.ts >= lire_iso(debut))
        if fin:
            requete = requete.where(JournalAudit.ts < lire_iso(fin))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if action:
        requete = requete.where(JournalAudit.action == action)
    return [entree_vers_dict(e) for e in db.scalars(requete.order_by(JournalAudit.id.desc()).limit(limite))]


@routeur.get("/journal/verification", summary="Vérifier que personne n'a modifié le journal")
def verification(u: Utilisateur = Depends(exiger_lecture_audit), db: Session = Depends(session_db)):
    return verifier_chaine(db)


@routeur.get("/sante", tags=["Système"], summary="Le serveur répond-il ? (pour une supervision externe)")
def sante(request: Request, db: Session = Depends(session_db)):
    db.execute(text("SELECT 1"))
    taches = getattr(request.app.state, "derniere_supervision", None)
    relais = getattr(request.app.state, "relais_ntfy", {}) or {}
    reglages = request.app.state.reglages
    return {"statut": "ok", "version": VERSION, "heure": iso(maintenant()), "derniere_supervision": iso(taches),
            "derniere_sauvegarde": iso(derniere_sauvegarde(reglages.dossier_sauvegardes)),
            "relais_ack_ntfy": ({"connecte": bool(relais.get("connecte")), "depuis": iso(relais.get("depuis")),
                                 "erreur": relais.get("erreur")}
                                if reglages.ntfy_relais_ack else "désactivé (NTFY_RELAIS_ACK=non)")}
