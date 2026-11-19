"""Administration : utilisateurs, réfrigérateurs, sondes, paramètres. Tout changement va au journal d'audit."""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import parametres
from ..audit import journaliser
from ..modeles import Notification, Refrigerateur, Site, Sonde, Utilisateur
from ..notifications import canaux_utilisateur, creer_notifications
from ..qr import qr_svg
from ..securite import (adresse_client, empreinte_jeton, exiger_admin, hacher_mot_de_passe, nouveau_jeton,
                        session_db, utilisateur_courant, verifier_mot_de_passe)
from ..temps import iso, lire_iso, maintenant
from ..vues import refrigerateur_vers_dict, sonde_vers_dict, utilisateur_vers_dict

routeur = APIRouter(prefix="/api/v1", tags=["Administration"])

SUJET_NTFY = r"^[-_A-Za-z0-9]{0,64}$"
Role = Literal["admin", "qualite", "auditeur"]


def _date(texte: str | None):
    if texte is None or texte == "":
        return None
    try:
        return lire_iso(texte)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


# ---------- Utilisateurs ----------

WHATSAPP_NUMERO = r"^(\+[1-9]\d{7,14})?$"
CLE_CALLMEBOT = r"^([A-Za-z0-9]{3,32})?$"
COMPTE_APPEL = r"^(@[A-Za-z0-9_]{4,32}|\+[1-9]\d{7,14})?$"


class NouvelUtilisateur(BaseModel):
    nom: str = Field(min_length=2, max_length=128)
    email: str = Field(min_length=3, max_length=128)
    mot_de_passe: str = Field(min_length=8, max_length=128)
    niveau: Literal[1, 2, 3] | None = Field(None, description="Niveau d'alerte : 1 technicien, 2 superviseur, 3 directeur")
    roles: list[Role] = []
    telephone: str = Field("", max_length=32)
    ntfy_sujet: str = Field("", pattern=SUJET_NTFY, description="Sujet ntfy secret auquel le téléphone est abonné")
    alertes_email: bool = False
    expire_le: str | None = Field(None, description="Date d'expiration du compte (auditeur), ISO 8601")
    whatsapp_numero: str = Field("", pattern=WHATSAPP_NUMERO, description="Numéro WhatsApp avec l'indicatif : +2126...")
    whatsapp_cle: str = Field("", pattern=CLE_CALLMEBOT, description="Clé (APIKEY) envoyée par CallMeBot sur WhatsApp")
    appel_compte: str = Field("", pattern=COMPTE_APPEL,
                              description="Appel d'alerte (N2, N3) : @nom Telegram ou numéro avec l'indicatif")


class ModifUtilisateur(BaseModel):
    nom: str | None = Field(None, min_length=2, max_length=128)
    mot_de_passe: str | None = Field(None, min_length=8, max_length=128)
    niveau: Literal[0, 1, 2, 3] | None = Field(None, description="0 pour retirer le niveau")
    roles: list[Role] | None = None
    telephone: str | None = Field(None, max_length=32)
    ntfy_sujet: str | None = Field(None, pattern=SUJET_NTFY)
    alertes_email: bool | None = None
    actif: bool | None = None
    expire_le: str | None = None
    delier_telegram: bool = False
    whatsapp_numero: str | None = Field(None, pattern=WHATSAPP_NUMERO)
    whatsapp_cle: str | None = Field(None, pattern=CLE_CALLMEBOT)
    appel_compte: str | None = Field(None, pattern=COMPTE_APPEL)


@routeur.get("/admin/utilisateurs", summary="Liste des utilisateurs")
def utilisateurs(admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    return [utilisateur_vers_dict(u) for u in db.scalars(select(Utilisateur).order_by(Utilisateur.id))]


@routeur.post("/admin/utilisateurs", status_code=201, summary="Créer un utilisateur")
def creer_utilisateur(corps: NouvelUtilisateur, request: Request, admin: Utilisateur = Depends(exiger_admin),
                      db: Session = Depends(session_db)):
    u = Utilisateur(nom=corps.nom.strip(), email=corps.email.strip().lower(),
                    mot_de_passe_hash=hacher_mot_de_passe(corps.mot_de_passe), niveau=corps.niveau,
                    roles=",".join(sorted(set(corps.roles))), telephone=corps.telephone.strip(),
                    ntfy_sujet=corps.ntfy_sujet, alertes_email=corps.alertes_email, expire_le=_date(corps.expire_le),
                    whatsapp_numero=corps.whatsapp_numero, whatsapp_cle=corps.whatsapp_cle,
                    appel_compte=corps.appel_compte, cree_le=maintenant())
    db.add(u)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "Cet e-mail est déjà utilisé.") from None
    journaliser(db, "utilisateur_cree", f"utilisateur {u.id}",
                {"nom": u.nom, "email": u.email, "niveau": u.niveau, "roles": u.roles}, utilisateur=admin,
                ip=adresse_client(request))
    db.commit()
    return utilisateur_vers_dict(u)


@routeur.patch("/admin/utilisateurs/{utilisateur_id}", summary="Modifier un utilisateur")
def modifier_utilisateur(utilisateur_id: int, corps: ModifUtilisateur, request: Request,
                         admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    u = db.get(Utilisateur, utilisateur_id)
    if u is None:
        raise HTTPException(404, "Utilisateur introuvable.")
    changements = {}
    donnees = corps.model_dump(exclude_unset=True)
    for champ, valeur in donnees.items():
        if champ in ("delier_telegram",) or valeur is None and champ != "expire_le":
            continue
        if champ == "mot_de_passe":
            u.mot_de_passe_hash = hacher_mot_de_passe(valeur)
            changements["mot_de_passe"] = "modifié"
            continue
        if champ == "whatsapp_cle":  # secret : jamais écrit en clair dans le journal
            if u.whatsapp_cle != valeur:
                u.whatsapp_cle = valeur
                changements["whatsapp_cle"] = "modifiée" if valeur else "retirée"
            continue
        if champ == "roles":
            valeur = ",".join(sorted(set(valeur)))
        elif champ == "niveau":
            valeur = valeur or None
        elif champ == "expire_le":
            valeur = _date(valeur)
        elif isinstance(valeur, str):
            valeur = valeur.strip()
        if getattr(u, champ) != valeur:
            changements[champ] = {"avant": getattr(u, champ), "apres": valeur}
            setattr(u, champ, valeur)
    if corps.delier_telegram and u.telegram_chat_id:
        u.telegram_chat_id = ""
        changements["telegram"] = "délié"
    if u.id == admin.id and not (u.actif and u.a_role("admin")):
        raise HTTPException(400, "Vous ne pouvez pas retirer vos propres droits d'administrateur.")
    if changements:
        journaliser(db, "utilisateur_modifie", f"utilisateur {u.id}", changements, utilisateur=admin,
                    ip=adresse_client(request))
    db.commit()
    return utilisateur_vers_dict(u)


def _envoyer_test(db: Session, request: Request, u: Utilisateur, par: Utilisateur, canal: str | None = None) -> dict:
    reglages = request.app.state.reglages
    canaux = [c for c in canaux_utilisateur(u, reglages, "test") if canal is None or c == canal]
    if not canaux:
        raise HTTPException(400, "Aucun canal configuré : renseignez le sujet ntfy de cette personne, reliez "
                                 "Telegram ou WhatsApp, ou activez l'e-mail (avec SMTP configuré sur le serveur).")
    creees = creer_notifications(db, reglages, utilisateurs=[u], type_="test", titre="Test de notification",
                                 message=f"Si vous lisez ceci, les alertes du monitoring vous arrivent bien, {u.nom}.",
                                 seulement=set(canaux))
    journaliser(db, "notification_test", f"utilisateur {u.id}", {"canaux": canaux}, utilisateur=par,
                ip=adresse_client(request))
    db.flush()
    ids = [n.id for n in creees]
    db.commit()
    return {"statut": "en_file", "canaux": canaux, "notifications": ids, "info": "Envoi dans les secondes qui viennent."}


@routeur.post("/admin/utilisateurs/{utilisateur_id}/test-notification", summary="Envoyer une notification de test")
def tester_utilisateur(utilisateur_id: int, request: Request,
                       canal: Literal["ntfy", "telegram", "whatsapp", "email"] | None = None,
                       admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    u = db.get(Utilisateur, utilisateur_id)
    if u is None:
        raise HTTPException(404, "Utilisateur introuvable.")
    return _envoyer_test(db, request, u, admin, canal)


@routeur.post("/admin/utilisateurs/{utilisateur_id}/test-appel", summary="Appel d'essai sur Telegram (CallMeBot)")
def tester_appel(utilisateur_id: int, request: Request, admin: Utilisateur = Depends(exiger_admin),
                 db: Session = Depends(session_db)):
    u = db.get(Utilisateur, utilisateur_id)
    if u is None:
        raise HTTPException(404, "Utilisateur introuvable.")
    if not u.appel_compte:
        raise HTTPException(400, "Renseignez d'abord le compte Telegram à appeler (@nom ou +212...).")
    creees = creer_notifications(db, request.app.state.reglages, utilisateurs=[u], type_="test_appel",
                                 titre="Essai d'appel du monitoring des réfrigérateurs",
                                 message=f"Bonjour {u.nom}. En cas d'alerte sans réponse, vous serez appelé ainsi.",
                                 seulement={"appel"})
    journaliser(db, "appel_test", f"utilisateur {u.id}", {"compte": u.appel_compte}, utilisateur=admin,
                ip=adresse_client(request))
    db.flush()
    ids = [n.id for n in creees]
    db.commit()
    return {"statut": "en_file", "notifications": ids,
            "info": "Le téléphone doit sonner dans Telegram d'ici une minute."}


@routeur.post("/admin/utilisateurs/{utilisateur_id}/telegram", summary="Code pour relier un compte Telegram")
def code_telegram(utilisateur_id: int, request: Request, admin: Utilisateur = Depends(exiger_admin),
                  db: Session = Depends(session_db)):
    if not request.app.state.reglages.telegram_jeton:
        raise HTTPException(400, "Telegram n'est pas configuré : ajoutez TELEGRAM_JETON dans .env et redémarrez.")
    u = db.get(Utilisateur, utilisateur_id)
    if u is None:
        raise HTTPException(404, "Utilisateur introuvable.")
    code = f"{secrets.randbelow(10**6):06d}"
    u.telegram_code_hash, u.telegram_code_expire = empreinte_jeton(code), maintenant() + timedelta(minutes=30)
    journaliser(db, "telegram_code", f"utilisateur {u.id}", utilisateur=admin, ip=adresse_client(request))
    db.commit()
    nom_bot = getattr(request.app.state, "telegram_nom", "")
    # Le lien ouvre le bot dans Telegram ; « Démarrer » envoie /start CODE tout seul.
    lien = f"https://t.me/{nom_bot}?start={code}" if nom_bot else None
    return {"code": code, "valable_min": 30, "bot": nom_bot, "lien": lien, "qr_svg": qr_svg(lien) if lien else None,
            "instruction": f"Ouvrir le bot dans Telegram et envoyer : /start {code}"}


# ---------- Son propre compte ----------

class ModifMoi(BaseModel):
    ntfy_sujet: str | None = Field(None, pattern=SUJET_NTFY)
    alertes_email: bool | None = None
    telephone: str | None = Field(None, max_length=32)
    mot_de_passe_actuel: str | None = None
    nouveau_mot_de_passe: str | None = Field(None, min_length=8, max_length=128)


@routeur.patch("/auth/moi", tags=["Connexion"], summary="Régler son propre compte (sujet ntfy, mot de passe...)")
def modifier_moi(corps: ModifMoi, request: Request, u: Utilisateur = Depends(utilisateur_courant),
                 db: Session = Depends(session_db)):
    changements = {}
    for champ in ("ntfy_sujet", "alertes_email", "telephone"):
        valeur = getattr(corps, champ)
        if valeur is not None and getattr(u, champ) != valeur:
            changements[champ] = {"avant": getattr(u, champ), "apres": valeur}
            setattr(u, champ, valeur)
    if corps.nouveau_mot_de_passe:
        if not corps.mot_de_passe_actuel or not verifier_mot_de_passe(corps.mot_de_passe_actuel, u.mot_de_passe_hash):
            raise HTTPException(400, "Mot de passe actuel incorrect.")
        u.mot_de_passe_hash = hacher_mot_de_passe(corps.nouveau_mot_de_passe)
        changements["mot_de_passe"] = "modifié"
    if changements:
        journaliser(db, "compte_modifie", f"utilisateur {u.id}", changements, utilisateur=u, ip=adresse_client(request))
    db.commit()
    return utilisateur_vers_dict(u)


@routeur.post("/auth/moi/test-notification", tags=["Connexion"], summary="M'envoyer une notification de test")
def tester_moi(request: Request, u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    return _envoyer_test(db, request, u, u)


# ---------- Réfrigérateurs ----------

class Seuils(BaseModel):
    t_min: float = Field(2.0, ge=-90, le=60)
    t_max: float = Field(8.0, ge=-90, le=60)
    vigilance_bas: float = Field(2.5, ge=-90, le=60)
    vigilance_haut: float = Field(7.5, ge=-90, le=60)


class NouveauFrigo(Seuils):
    nom: str = Field(min_length=2, max_length=64)
    emplacement: str = Field("", max_length=128)
    site_id: int | None = None


class ModifFrigo(BaseModel):
    nom: str | None = Field(None, min_length=2, max_length=64)
    emplacement: str | None = Field(None, max_length=128)
    t_min: float | None = None
    t_max: float | None = None
    vigilance_bas: float | None = None
    vigilance_haut: float | None = None
    actif: bool | None = None
    motif: str = Field(min_length=3, max_length=500, description="Obligatoire : la raison du changement")


def _verifier_seuils(f) -> None:
    if not f.t_min <= f.vigilance_bas <= f.vigilance_haut <= f.t_max:
        raise HTTPException(400, "Il faut t_min ≤ vigilance_bas ≤ vigilance_haut ≤ t_max.")


@routeur.post("/admin/refrigerateurs", status_code=201, summary="Ajouter un réfrigérateur")
def creer_frigo(corps: NouveauFrigo, request: Request, admin: Utilisateur = Depends(exiger_admin),
                db: Session = Depends(session_db)):
    _verifier_seuils(corps)
    site_id = corps.site_id or db.scalar(select(Site.id).order_by(Site.id).limit(1))
    f = Refrigerateur(site_id=site_id, nom=corps.nom.strip(), emplacement=corps.emplacement.strip(), t_min=corps.t_min,
                      t_max=corps.t_max, vigilance_bas=corps.vigilance_bas, vigilance_haut=corps.vigilance_haut)
    db.add(f)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "Ce nom de réfrigérateur existe déjà.") from None
    journaliser(db, "refrigerateur_cree", f.nom, corps.model_dump(), utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return refrigerateur_vers_dict(db, f)


@routeur.patch("/admin/refrigerateurs/{frigo_id}", summary="Modifier un réfrigérateur (seuils, nom...)")
def modifier_frigo(frigo_id: int, corps: ModifFrigo, request: Request, admin: Utilisateur = Depends(exiger_admin),
                   db: Session = Depends(session_db)):
    f = db.get(Refrigerateur, frigo_id)
    if f is None:
        raise HTTPException(404, "Réfrigérateur introuvable.")
    changements = {}
    for champ, valeur in corps.model_dump(exclude_unset=True, exclude={"motif"}).items():
        if valeur is not None and getattr(f, champ) != valeur:
            changements[champ] = {"avant": getattr(f, champ), "apres": valeur}
            setattr(f, champ, valeur)
    _verifier_seuils(f)
    if changements:
        journaliser(db, "refrigerateur_modifie", f.nom, {**changements, "motif": corps.motif}, utilisateur=admin,
                    ip=adresse_client(request))
    db.commit()
    return refrigerateur_vers_dict(db, f)


# ---------- Sondes ----------

class NouvelleSonde(BaseModel):
    device_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    refrigerateur_id: int
    modele: str = Field("", max_length=64)
    certificat: str = Field("", max_length=128, description="N° du certificat d'étalonnage")
    date_etalonnage: str | None = None
    echeance_etalonnage: str | None = None


class ModifSonde(BaseModel):
    refrigerateur_id: int | None = None
    modele: str | None = Field(None, max_length=64)
    certificat: str | None = Field(None, max_length=128)
    date_etalonnage: str | None = None
    echeance_etalonnage: str | None = None
    actif: bool | None = None


@routeur.get("/admin/sondes", summary="Liste des sondes")
def sondes(admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    return [sonde_vers_dict(s) for s in db.scalars(select(Sonde).order_by(Sonde.id))]


@routeur.post("/admin/sondes", status_code=201, summary="Déclarer une sonde (retourne son jeton, une seule fois)")
def creer_sonde(corps: NouvelleSonde, request: Request, admin: Utilisateur = Depends(exiger_admin),
                db: Session = Depends(session_db)):
    frigo = db.get(Refrigerateur, corps.refrigerateur_id)
    if frigo is None or frigo.virtuel:
        raise HTTPException(400, "Réfrigérateur introuvable (ou virtuel).")
    if any(s.actif for s in frigo.sondes):
        raise HTTPException(409, "Ce réfrigérateur a déjà une sonde active : une seule sonde par réfrigérateur "
                                 "dans cette version. Désactivez l'ancienne d'abord.")
    jeton = nouveau_jeton()
    s = Sonde(device_id=corps.device_id, refrigerateur_id=frigo.id, jeton_hash=empreinte_jeton(jeton),
              modele=corps.modele, certificat=corps.certificat, date_etalonnage=_date(corps.date_etalonnage),
              echeance_etalonnage=_date(corps.echeance_etalonnage))
    db.add(s)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "Ce device_id existe déjà.") from None
    journaliser(db, "sonde_creee", s.device_id, {"refrigerateur": frigo.nom}, utilisateur=admin,
                ip=adresse_client(request))
    db.commit()
    return {**sonde_vers_dict(s), "jeton": jeton,
            "info": "Copiez ce jeton dans JETON_CAPTEUR (config.h) : il ne sera plus affiché."}


@routeur.patch("/admin/sondes/{sonde_id}", summary="Modifier une sonde (étalonnage, activation...)")
def modifier_sonde(sonde_id: int, corps: ModifSonde, request: Request, admin: Utilisateur = Depends(exiger_admin),
                   db: Session = Depends(session_db)):
    s = db.get(Sonde, sonde_id)
    if s is None:
        raise HTTPException(404, "Sonde introuvable.")
    changements = {}
    for champ, valeur in corps.model_dump(exclude_unset=True).items():
        if valeur is None:
            continue
        if champ in ("date_etalonnage", "echeance_etalonnage"):
            valeur = _date(valeur)
        if champ == "refrigerateur_id":
            frigo = db.get(Refrigerateur, valeur)
            if frigo is None or frigo.virtuel:
                raise HTTPException(400, "Réfrigérateur introuvable (ou virtuel).")
        if getattr(s, champ) != valeur:
            changements[champ] = {"avant": getattr(s, champ), "apres": valeur}
            setattr(s, champ, valeur)
    if changements:
        journaliser(db, "sonde_modifiee", s.device_id, changements, utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return sonde_vers_dict(s)


@routeur.post("/admin/sondes/{sonde_id}/nouveau-jeton", summary="Remplacer le jeton d'une sonde")
def nouveau_jeton_sonde(sonde_id: int, request: Request, admin: Utilisateur = Depends(exiger_admin),
                        db: Session = Depends(session_db)):
    s = db.get(Sonde, sonde_id)
    if s is None or s.refrigerateur.virtuel:
        raise HTTPException(404, "Sonde introuvable.")
    jeton = nouveau_jeton()
    s.jeton_hash = empreinte_jeton(jeton)
    journaliser(db, "sonde_nouveau_jeton", s.device_id, utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return {"device_id": s.device_id, "jeton": jeton,
            "info": "L'ancien jeton ne marche plus : mettez celui-ci dans JETON_CAPTEUR (config.h) et téléversez."}


# ---------- Paramètres ----------

class ModifParametres(BaseModel):
    valeurs: dict[str, int | bool]
    motif: str = Field(min_length=3, max_length=500)


@routeur.get("/parametres", tags=["Consultation"], summary="Paramètres du moteur d'alerte")
def lire_parametres(u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    return {"valeurs": parametres.tous(db), "descriptions": parametres.DESCRIPTIONS}


@routeur.patch("/admin/parametres", summary="Modifier des paramètres (motif obligatoire)")
def modifier_parametres(corps: ModifParametres, request: Request, admin: Utilisateur = Depends(exiger_admin),
                        db: Session = Depends(session_db)):
    valeurs = parametres.modifier(db, corps.valeurs, admin, corps.motif, adresse_client(request))
    db.commit()
    return {"valeurs": valeurs}


# ---------- File d'envoi ----------

@routeur.get("/admin/notifications", summary="Dernières notifications et leur statut d'envoi")
def notifications(statut: str | None = None, limite: int = Query(100, ge=1, le=1000),
                  ids: str | None = Query(None, pattern=r"^\d+(,\d+){0,49}$",
                                          description="Suivre des envois précis : numéros séparés par des virgules"),
                  admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    requete = select(Notification)
    if statut:
        requete = requete.where(Notification.statut == statut)
    if ids:
        requete = requete.where(Notification.id.in_([int(i) for i in ids.split(",")]))
    return [{"id": n.id, "type": n.type, "canal": n.canal, "utilisateur": n.utilisateur.nom, "titre": n.titre,
             "statut": n.statut, "tentatives": n.tentatives, "cree_le": iso(n.cree_le), "envoye_le": iso(n.envoye_le),
             "erreur": n.erreur, "test": n.test}
            for n in db.scalars(requete.order_by(Notification.id.desc()).limit(limite))]
