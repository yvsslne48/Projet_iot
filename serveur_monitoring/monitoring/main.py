"""Application FastAPI : création, premier démarrage, tâches de fond."""
from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse
from sqlalchemy import select

from . import VERSION
from .audit import journaliser
from .config import Reglages, charger_reglages, cle_secrete, sujet_ack_ntfy
from .db import creer_fabrique_sessions, creer_moteur, initialiser_base
from .modeles import Refrigerateur, Site, Sonde, Utilisateur
from .notifications import expediteurs_reels, relais_actif, traiter_file
from .relais_ntfy import boucle_relais_ntfy
from .sauvegarde import fichier_base, sauvegarde_due, sauvegarder
from .routes import (acquittements, admin, auth, capteurs, journal, lecture, rapports, simulation, telegram,
                     tickets, verification, whatsapp)
from .securite import LimiteurConnexions, empreinte_jeton, hacher_mot_de_passe
from .supervision import superviser
from .telegram_bot import boucle_telegram
from .temps import maintenant

log = logging.getLogger("monitoring")
STATIQUE = Path(__file__).resolve().parent / "statique"


def amorcer(fabrique, reglages: Reglages) -> list[str]:
    """Premier démarrage : site pilote, FRIGO-01 et sa sonde, FRIGO-TEST virtuel, compte administrateur."""
    messages = []
    with fabrique() as db, db.begin():
        if db.scalar(select(Site.id).limit(1)) is None:
            site = Site(nom="Laboratoire pilote", ville="")
            frigo = Refrigerateur(site=site, nom="FRIGO-01", emplacement="Réactifs")
            db.add(Sonde(refrigerateur=frigo, device_id="LAB1-FRIGO01-T1", modele="DHT11 (kit de test)",
                         jeton_hash=empreinte_jeton(reglages.capteur_jeton_initial)))
            test = Refrigerateur(site=site, nom="FRIGO-TEST", emplacement="Virtuel (simulation)", virtuel=True)
            db.add(Sonde(refrigerateur=test, device_id="LAB1-FRIGO-TEST-T1", modele="virtuelle", jeton_hash=None))
            db.add_all([site, frigo, test])
            db.flush()
            journaliser(db, "installation", "base", {"version": VERSION, "refrigerateurs": ["FRIGO-01", "FRIGO-TEST"]})
        if db.scalar(select(Utilisateur.id).where(Utilisateur.roles.like("%admin%")).limit(1)) is None:
            mot_de_passe = reglages.admin_mot_de_passe or secrets.token_urlsafe(9)
            admin = Utilisateur(nom="Administrateur", email=reglages.admin_email, roles="admin",
                                mot_de_passe_hash=hacher_mot_de_passe(mot_de_passe), cree_le=maintenant())
            db.add(admin)
            db.flush()
            journaliser(db, "utilisateur_cree", f"utilisateur {admin.id}", {"email": admin.email, "roles": "admin"})
            if not reglages.admin_mot_de_passe:
                fichier = reglages.dossier_donnees / "mot_de_passe_admin.txt"
                fichier.write_text(f"{reglages.admin_email}\n{mot_de_passe}\n", encoding="utf-8")
                messages.append(f"Compte administrateur créé : {reglages.admin_email} / {mot_de_passe} "
                                f"(aussi écrit dans {fichier} : supprimez ce fichier après la première connexion)")
        sonde_pilote = db.scalar(select(Sonde).where(Sonde.device_id == "LAB1-FRIGO01-T1"))
        if sonde_pilote and sonde_pilote.jeton_hash == empreinte_jeton("jeton-test-frigo01"):
            messages.append("Le capteur LAB1-FRIGO01-T1 utilise encore le jeton de test « jeton-test-frigo01 » : "
                            "remplacez-le avant la mise en service (POST /api/v1/admin/sondes/{id}/nouveau-jeton).")
    return messages


async def _boucle(nom: str, periode_s: float, action, arret: asyncio.Event) -> None:
    while not arret.is_set():
        try:
            await action()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — une erreur ne doit jamais arrêter la surveillance
            log.exception("Erreur dans la tâche %s", nom)
        try:
            await asyncio.wait_for(arret.wait(), timeout=periode_s)
        except asyncio.TimeoutError:
            pass


def creer_app(reglages: Reglages | None = None) -> FastAPI:
    reglages = reglages or charger_reglages()
    reglages.dossier_donnees.mkdir(parents=True, exist_ok=True)
    if reglages.ntfy_relais_ack and not reglages.ntfy_sujet_ack:
        reglages = reglages.avec(ntfy_sujet_ack=sujet_ack_ntfy(reglages.dossier_donnees))
    moteur = creer_moteur(reglages.base_de_donnees)
    initialiser_base(moteur)
    fabrique = creer_fabrique_sessions(moteur)

    @asynccontextmanager
    async def cycle_de_vie(app: FastAPI):
        for message in amorcer(fabrique, reglages):
            log.warning(message)
        arret = asyncio.Event()
        taches = []
        client = httpx.AsyncClient()
        if reglages.taches_de_fond:
            expediteurs = expediteurs_reels(reglages, app.state.cle, client)

            async def envoyer():
                await traiter_file(fabrique, expediteurs)

            async def surveiller():
                def travail():
                    with fabrique() as db, db.begin():
                        superviser(db, reglages, maintenant())
                await asyncio.to_thread(travail)
                app.state.derniere_supervision = maintenant()
                if reglages.ping_supervision_url:
                    # « Je suis vivant » envoyé à un service extérieur (ex. healthchecks.io) : s'il ne reçoit plus
                    # rien, c'est lui qui prévient (PC éteint, coupure de courant, serveur arrêté).
                    try:
                        await client.get(reglages.ping_supervision_url, timeout=10)
                    except httpx.HTTPError as e:
                        log.warning("Ping de supervision externe impossible (%s)", type(e).__name__)

            async def sauvegarde_quotidienne():
                def travail():
                    quand = maintenant()
                    if not sauvegarde_due(reglages.dossier_sauvegardes, quand):
                        return
                    fichier, empreinte = sauvegarder(fichier_base(reglages.base_de_donnees),
                                                     reglages.dossier_sauvegardes, quand,
                                                     reglages.sauvegardes_a_garder)
                    with fabrique() as db, db.begin():
                        journaliser(db, "sauvegarde", fichier.name,
                                    {"dossier": str(fichier.parent), "octets": fichier.stat().st_size,
                                     "sha256": empreinte}, ts=quand)
                    log.info("Sauvegarde de la base : %s", fichier)
                await asyncio.to_thread(travail)

            taches.append(asyncio.create_task(_boucle("envoi", 2, envoyer, arret)))
            taches.append(asyncio.create_task(_boucle("sauvegarde", 3600, sauvegarde_quotidienne, arret)))
            taches.append(asyncio.create_task(_boucle("supervision", 60, surveiller, arret)))
            if relais_actif(reglages):
                taches.append(asyncio.create_task(
                    boucle_relais_ntfy(fabrique, reglages, app.state.cle, arret, app.state.relais_ntfy)))
            if reglages.telegram_jeton:
                taches.append(asyncio.create_task(boucle_telegram(fabrique, reglages, arret, app.state)))
        log.info("Serveur prêt. Tableau de bord : %s/  ·  API : %s/docs", reglages.url_publique, reglages.url_publique)
        yield
        arret.set()
        for tache in taches:
            tache.cancel()
        await asyncio.gather(*taches, return_exceptions=True)
        await client.aclose()
        moteur.dispose()

    app = FastAPI(title="Monitoring des réfrigérateurs à réactifs", version=VERSION, lifespan=cycle_de_vie,
                  description="Mesures, alertes N1/N2/N3, ACK, tickets, journal d'audit et rapports. "
                              "Connectez-vous avec POST /api/v1/auth/connexion, puis collez le jeton dans "
                              "« Authorize ».",
                  swagger_ui_parameters={"persistAuthorization": True})
    app.state.reglages = reglages
    app.state.fabrique_sessions = fabrique
    app.state.cle = cle_secrete(reglages.dossier_donnees)
    app.state.telegram_nom = ""
    app.state.derniere_supervision = None
    app.state.limiteur_connexions = LimiteurConnexions()
    app.state.relais_ntfy = {"connecte": False, "depuis": None, "erreur": None}
    for module in (capteurs, auth, lecture, acquittements, tickets, admin, simulation, verification, telegram,
                   whatsapp, journal, rapports):
        app.include_router(module.routeur)

    @app.get("/", include_in_schema=False)
    def tableau_de_bord():
        return FileResponse(STATIQUE / "tableau.html", media_type="text/html; charset=utf-8",
                            headers={"Cache-Control": "no-store"})

    return app
