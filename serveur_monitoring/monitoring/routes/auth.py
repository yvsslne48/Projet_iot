"""Connexion des utilisateurs (jeton de session à mettre dans l'en-tête Authorization: Bearer)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..audit import journaliser
from ..modeles import SessionUtilisateur, Utilisateur
from ..securite import (DUREE_SESSION, LimiteurConnexions, adresse_client, empreinte_jeton, nouveau_jeton,
                        session_db, utilisateur_courant, verifier_mot_de_passe)
from ..temps import iso, maintenant
from ..vues import utilisateur_vers_dict

routeur = APIRouter(prefix="/api/v1/auth", tags=["Connexion"])


class Identifiants(BaseModel):
    email: str
    mot_de_passe: str


def _limiteur(request: Request) -> LimiteurConnexions:
    """Un limiteur par application (pas de variable globale partagée entre instances)."""
    etat = request.app.state
    if getattr(etat, "limiteur_connexions", None) is None:
        etat.limiteur_connexions = LimiteurConnexions()
    return etat.limiteur_connexions


@routeur.post("/connexion", summary="Se connecter (retourne un jeton de session valable 12 h)")
def connexion(corps: Identifiants, request: Request, db: Session = Depends(session_db)):
    email = corps.email.strip().lower()
    ip = adresse_client(request)
    limiteur = _limiteur(request)
    if limiteur.bloque(email):
        raise HTTPException(429, "Trop d'essais : réessayez dans 5 minutes.")
    quand = maintenant()
    u = db.scalar(select(Utilisateur).where(Utilisateur.email == email))
    if u is None or not u.est_valide(quand) or not verifier_mot_de_passe(corps.mot_de_passe, u.mot_de_passe_hash):
        limiteur.echec(email)
        journaliser(db, "connexion_refusee", email, acteur=email, ip=ip, ts=quand)
        db.commit()
        raise HTTPException(401, "E-mail ou mot de passe incorrect.")
    limiteur.succes(email)
    db.execute(delete(SessionUtilisateur).where(SessionUtilisateur.expire_le < quand))
    jeton = nouveau_jeton()
    expire = quand + DUREE_SESSION
    db.add(SessionUtilisateur(utilisateur_id=u.id, jeton_hash=empreinte_jeton(jeton), cree_le=quand, expire_le=expire))
    journaliser(db, "connexion", f"utilisateur {u.id}", utilisateur=u, ip=ip, ts=quand)
    db.commit()
    return {"jeton": jeton, "expire_le": iso(expire), "utilisateur": utilisateur_vers_dict(u)}


@routeur.post("/deconnexion", summary="Se déconnecter")
def deconnexion(request: Request, u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    entete = request.headers.get("authorization", "")
    db.execute(delete(SessionUtilisateur).where(SessionUtilisateur.jeton_hash == empreinte_jeton(entete[7:].strip())))
    journaliser(db, "deconnexion", f"utilisateur {u.id}", utilisateur=u, ip=adresse_client(request))
    db.commit()
    return {"statut": "deconnecte"}


@routeur.get("/moi", summary="Utilisateur connecté")
def moi(u: Utilisateur = Depends(utilisateur_courant)):
    return utilisateur_vers_dict(u)
