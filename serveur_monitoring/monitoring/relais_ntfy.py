"""ACK « J'ai vu » relayé par ntfy.

Le bouton « J'ai vu » d'une notification ntfy dépose le jeton d'ACK signé sur un sujet ntfy privé (nom aléatoire,
voir config.sujet_ack_ntfy). Le serveur écoute ce sujet par une connexion sortante et enregistre l'ACK.
Le téléphone n'a donc jamais besoin de joindre le serveur : l'ACK marche depuis la maison, en 4G, même quand le
serveur est sur un PC du laboratoire. Un jeton modifié ou expiré est ignoré ; appuyer deux fois ne change rien.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session, sessionmaker

from .config import Reglages
from .modeles import Excursion, Utilisateur
from .moteur import acquitter
from .notifications import creer_notifications
from .securite import lire_jeton_ack, peut_acquitter
from .temps import heure_locale, maintenant

journal = logging.getLogger("monitoring.relais_ntfy")
RATTRAPAGE = "12h"  # au démarrage : ACK faits pendant que le serveur était arrêté (ntfy.sh les garde 12 h)


def traiter_ack_relaye(db: Session, reglages: Reglages, cle: bytes, texte: str, quand: datetime) -> str:
    """Enregistre l'ACK porté par un message du sujet de relais. Retourne ce qui s'est passé, pour le journal."""
    lu = lire_jeton_ack(cle, texte.strip(), maintenant())
    if lu is None:
        return "ignoré : jeton invalide ou expiré"
    excursion, u = db.get(Excursion, lu[0]), db.get(Utilisateur, lu[1])
    if excursion is None or u is None or not u.est_valide(maintenant()) or not peut_acquitter(u):
        return "ignoré : lien plus valable"
    if any(a.utilisateur_id == u.id for a in excursion.acquittements):
        return f"déjà fait : excursion {excursion.id}, {u.nom}"
    acquitter(db, reglages, excursion, u, "ntfy", quand=quand)
    frigo = excursion.refrigerateur
    ou_ecrire = ("répondez au message du bot Telegram" if u.telegram_chat_id and reglages.telegram_jeton
                 else "tableau de bord, ou touchez ce message depuis le Wi-Fi du laboratoire")
    creer_notifications(db, reglages, utilisateurs=[u], type_="ack_confirme", excursion=excursion,
                        test=excursion.test, seulement={"ntfy"}, titre=f"ACK enregistré : {frigo.nom}",
                        message=f"Votre ACK de {heure_locale(quand, reglages.fuseau, '%H:%M')} est enregistré : "
                                f"les rappels et l'escalade s'arrêtent. Écrivez ensuite ce que vous avez constaté "
                                f"ou fait ({ou_ecrire}).")
    return f"ACK enregistré : excursion {excursion.id}, {u.nom}"


def heure_du_message(evenement: dict) -> datetime:
    try:
        return min(maintenant(), datetime.fromtimestamp(int(evenement["time"]), timezone.utc).replace(tzinfo=None))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return maintenant()


async def boucle_relais_ntfy(fabrique: sessionmaker, reglages: Reglages, cle: bytes, arret: asyncio.Event,
                             etat: dict | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Écoute le sujet de relais (flux JSON de ntfy) et se reconnecte tout seul en cas de coupure."""
    etat = etat if etat is not None else {}
    url = f"{reglages.ntfy_serveur}/{reglages.ntfy_sujet_ack}/json"
    entetes = {"Authorization": f"Bearer {reglages.ntfy_jeton}"} if reglages.ntfy_jeton else {}
    depuis, attente = RATTRAPAGE, 2
    async with httpx.AsyncClient(timeout=httpx.Timeout(15, read=120), transport=transport) as client:
        while not arret.is_set():
            try:
                async with client.stream("GET", url, params={"since": depuis}, headers=entetes) as reponse:
                    if reponse.status_code >= 300:
                        raise RuntimeError(f"ntfy a répondu {reponse.status_code}")
                    etat.update(connecte=True, depuis=maintenant(), erreur=None)
                    attente = 2
                    async for ligne in reponse.aiter_lines():
                        if not ligne.strip():
                            continue
                        evenement = json.loads(ligne)
                        if evenement.get("event") != "message":
                            continue  # open, keepalive
                        depuis = evenement.get("id") or depuis

                        def appliquer(texte=str(evenement.get("message", "")), quand=heure_du_message(evenement)):
                            with fabrique() as db, db.begin():
                                return traiter_ack_relaye(db, reglages, cle, texte, quand)

                        journal.info("ACK relayé par ntfy : %s", await asyncio.to_thread(appliquer))
                etat.update(connecte=False)
                await asyncio.wait_for(arret.wait(), timeout=1)  # flux fermé par ntfy : on se reconnecte
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — réseau coupé, ntfy indisponible... on réessaie plus tard
                etat.update(connecte=False, erreur=f"{type(e).__name__}: {e}"[:200])
                journal.warning("Relais des ACK ntfy injoignable (%s) : nouvel essai dans %s s", e, attente)
                try:
                    await asyncio.wait_for(arret.wait(), timeout=attente)
                except asyncio.TimeoutError:
                    pass
                attente = min(attente * 2, 120)
