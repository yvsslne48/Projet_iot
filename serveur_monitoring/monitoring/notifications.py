"""Notifications : qui prévenir, sur quels canaux, et envoi par la file d'attente.

Le moteur d'alerte n'envoie rien lui-même : il ajoute des lignes « à envoyer » dans la table notifications,
dans la même transaction que la mesure. Une boucle de fond les envoie ensuite (ntfy, Telegram, e-mail)
et réessaie en cas d'échec. Ainsi, une panne de réseau ne fait perdre aucune alerte.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import smtplib
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Awaitable, Callable, Iterable

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .config import Reglages
from .modeles import Excursion, Notification, Utilisateur
from .securite import DUREE_LIEN_ACK, creer_jeton_ack
from .temps import maintenant

journal = logging.getLogger("monitoring.notifications")

TYPES_ACKABLES = {"alerte", "rappel", "alerte_8h", "critique", "muet"}
PRIORITES = {"alerte": 5, "rappel": 5, "alerte_8h": 5, "critique": 5, "muet": 4, "vigilance": 4,
             "retour_normal": 3, "retour_capteur": 3, "test": 3, "test_appel": 3, "ack_info": 2, "ack_confirme": 2}
ETIQUETTES_NTFY = {"alerte": "rotating_light", "rappel": "rotating_light", "alerte_8h": "warning",
                   "critique": "skull", "muet": "electric_plug", "vigilance": "thermometer",
                   "retour_normal": "white_check_mark", "retour_capteur": "white_check_mark",
                   "test": "bell", "ack_info": "eyes", "ack_confirme": "white_check_mark"}
ATTENTES_S = [30, 120, 300, 900, 1800]  # délais entre les essais d'envoi
MAX_TENTATIVES = len(ATTENTES_S) + 1
# Messages qui se répètent : s'ils ne sont pas encore partis, un message plus récent sur le même frigo les remplace.
# Les jalons (alerte, 8 h, critique, capteur muet, retour à la normale) partent toujours.
TYPES_REMPLACABLES = ("vigilance", "rappel")
# Telegram (conversation avec le bot) reçoit les informations, jamais les alarmes : celles-ci sonnent sur ntfy.
# Avec TELEGRAM_ALERTES_PERSONNELLES=oui, il reçoit tout.
TYPES_TELEGRAM = ("ack_info", "retour_normal", "retour_capteur", "test", "demande_message")
LIMITE_NTFY_GRATUIT = 250  # messages par jour sur ntfy.sh sans compte (et pas de rafales) : au-delà, réponse 429
# Appel vocal Telegram (CallMeBot) : seulement pour N2 et N3, quand l'alerte monte sans que personne ait fait l'ACK.
TYPES_APPEL = ("alerte", "muet", "alerte_8h", "critique")
NIVEAUX_APPEL = (2, 3)
ECART_CALLMEBOT_S = 5  # CallMeBot refuse les rafales (429/503) : un envoi toutes les 5 s par service


def _raison(nouvelle: str):
    """Nouvelle raison d'un message non envoyé, en gardant la cause d'un échec précédent (ex. réponse 429)."""
    return func.coalesce(Notification.erreur + " · puis ", "") + nouvelle


class EnvoiImpossible(Exception):
    """Refus définitif du service (destinataire inconnu, message refusé...) : inutile de réessayer."""


class Reporte(Exception):
    """Pas tout de suite (espacement des envois) : le message repart au tour suivant, sans compter d'essai."""


def _refus_definitif(code: int) -> bool:
    return 400 <= code < 500 and code not in (408, 429)


# ---------- Qui prévenir ----------

def canaux_utilisateur(u: Utilisateur, reglages: Reglages, type_: str = "alerte", sans_ack: bool = True) -> list[str]:
    """Canaux de cette personne pour ce type de message (par défaut : une alerte)."""
    canaux = []
    if u.ntfy_sujet:
        canaux.append("ntfy")
    if (u.telegram_chat_id and reglages.telegram_jeton
            and (type_ in TYPES_TELEGRAM or reglages.telegram_alertes_personnelles)):
        canaux.append("telegram")
    if u.whatsapp_numero and u.whatsapp_cle and type_ not in ("demande_message", "test_appel"):
        canaux.append("whatsapp")
    if u.alertes_email and u.email and reglages.smtp_hote:
        canaux.append("email")
    if u.appel_compte and (type_ == "test_appel"
                           or (type_ in TYPES_APPEL and u.niveau in NIVEAUX_APPEL and sans_ack)):
        canaux.append("appel")
    return canaux


def destinataires(db: Session, niveaux: Iterable[int], quand: datetime, qualite: bool = False,
                  exclure: set[int] | None = None) -> tuple[list[Utilisateur], list[int]]:
    """Utilisateurs à prévenir pour ces niveaux. Un niveau sans personne renvoie vers l'administrateur."""
    exclure = exclure or set()
    actifs = [u for u in db.scalars(select(Utilisateur).order_by(Utilisateur.id)) if u.est_valide(quand)]
    choisis: dict[int, Utilisateur] = {}
    manquants = []
    for niveau in sorted(set(niveaux)):
        du_niveau = [u for u in actifs if u.niveau == niveau]
        if not du_niveau:
            manquants.append(niveau)
        for u in du_niveau:
            choisis.setdefault(u.id, u)
    if qualite:
        for u in actifs:
            if u.a_role("qualite"):
                choisis.setdefault(u.id, u)
    if manquants:
        for u in actifs:
            if u.a_role("admin"):
                choisis.setdefault(u.id, u)
    return [u for uid, u in choisis.items() if uid not in exclure], manquants


def creer_notifications(db: Session, reglages: Reglages, *, utilisateurs: Iterable[Utilisateur], type_: str,
                        titre: str, message: str, excursion: Excursion | None = None, test: bool = False,
                        quand: datetime | None = None, refrigerateur_id: int | None = None,
                        seulement: set[str] | None = None) -> list[Notification]:
    """Ajoute les messages à la file. `seulement` : limiter à certains canaux (ex. {"ntfy"})."""
    quand = quand or maintenant()
    if test:
        titre = f"[TEST] {titre}"
    if refrigerateur_id is None and excursion is not None:
        refrigerateur_id = excursion.refrigerateur_id
    utilisateurs = list(utilisateurs)
    if refrigerateur_id is not None and utilisateurs:
        # Relevés arrivés en rafale (capteur qui rattrape après une coupure, simulation) : le téléphone reçoit
        # l'état le plus récent au lieu d'une série de rappels périmés.
        db.execute(update(Notification)
                   .where(Notification.utilisateur_id.in_([u.id for u in utilisateurs]),
                          Notification.refrigerateur_id == refrigerateur_id, Notification.statut == "a_envoyer",
                          Notification.type.in_(TYPES_REMPLACABLES))
                   .values(statut="remplace", erreur=_raison(f"remplacée par un message plus récent ({type_})")))
    creees = []
    for u in utilisateurs:
        commun = dict(excursion_id=excursion.id if excursion else None, refrigerateur_id=refrigerateur_id,
                      utilisateur_id=u.id, type=type_,
                      niveau=u.niveau, titre=titre[:200], message=message, priorite=PRIORITES.get(type_, 3),
                      ackable=excursion is not None and type_ in TYPES_ACKABLES, test=test, cree_le=quand,
                      prochain_essai=quand)
        sans_ack = excursion is None or excursion.premier_ack_le is None
        canaux = [c for c in canaux_utilisateur(u, reglages, type_, sans_ack) if seulement is None or c in seulement]
        if not canaux:
            creees.append(Notification(canal="aucun", statut="abandonne",
                                       erreur="aucun canal configuré pour cet utilisateur", **commun))
        for canal in canaux:
            creees.append(Notification(canal=canal, **commun))
    db.add_all(creees)
    return creees


def annuler_en_attente(db: Session, excursion_id: int, types: Iterable[str]) -> int:
    resultat = db.execute(update(Notification)
                          .where(Notification.excursion_id == excursion_id, Notification.statut == "a_envoyer",
                                 Notification.type.in_(list(types)))
                          .values(statut="annule", erreur=_raison("annulée : alerte déjà acquittée")))
    return resultat.rowcount or 0


# ---------- Contenu des messages par canal ----------

@dataclass(frozen=True)
class AEnvoyer:
    """Une notification lue en base, avec ce qu'il faut pour l'envoyer hors transaction."""
    id: int
    canal: str
    type: str
    titre: str
    message: str
    priorite: int
    ackable: bool
    excursion_id: int | None
    utilisateur_id: int
    ntfy_sujet: str
    telegram_chat_id: str
    email: str
    tentatives: int
    whatsapp_numero: str = ""
    whatsapp_cle: str = ""
    appel_compte: str = ""


def jeton_ack(n: AEnvoyer, cle: bytes, quand: datetime) -> str:
    """Jeton signé (excursion, destinataire), valable 7 jours."""
    return creer_jeton_ack(cle, n.excursion_id, n.utilisateur_id, quand + DUREE_LIEN_ACK)


def liens_ack(n: AEnvoyer, reglages: Reglages, cle: bytes, quand: datetime) -> tuple[str, str] | None:
    """(lien de l'API pour « J'ai vu », page pour écrire le message), signés pour ce destinataire."""
    if not (n.ackable and n.excursion_id):
        return None
    jeton = jeton_ack(n, cle, quand)
    return f"{reglages.url_publique}/api/v1/ack/{jeton}", f"{reglages.url_publique}/ack/{jeton}"


def relais_actif(reglages: Reglages) -> bool:
    return reglages.ntfy_relais_ack and bool(reglages.ntfy_sujet_ack)


def charge_ntfy(n: AEnvoyer, reglages: Reglages, cle: bytes, quand: datetime) -> dict:
    corps: dict = {"topic": n.ntfy_sujet, "title": n.titre, "message": n.message, "priority": n.priorite,
                   "tags": [ETIQUETTES_NTFY.get(n.type, "bell")]}
    liens = liens_ack(n, reglages, cle, quand)
    if liens:
        url_api, url_page = liens
        if relais_actif(reglages):
            # Le bouton dépose le jeton sur le sujet de relais : marche même si le téléphone ne peut pas
            # joindre le serveur (serveur au labo, téléphone en 4G). Le serveur écoute ce sujet.
            bouton = {"action": "http", "label": "J'ai vu", "url": f"{reglages.ntfy_serveur}/{reglages.ntfy_sujet_ack}",
                      "method": "POST", "body": url_api.rsplit("/", 1)[1], "clear": True}
        else:
            bouton = {"action": "http", "label": "J'ai vu", "url": url_api, "method": "POST", "clear": True}
        corps["actions"] = [bouton, {"action": "view", "label": "Écrire mon message", "url": url_page}]
        corps["click"] = url_page
    elif n.type == "ack_confirme" and n.excursion_id:
        corps["click"] = f"{reglages.url_publique}/ack/{jeton_ack(n, cle, quand)}"
    return corps


def charge_telegram(n: AEnvoyer) -> dict:
    corps: dict = {"chat_id": n.telegram_chat_id, "parse_mode": "HTML",
                   "text": f"<b>{html.escape(n.titre, quote=False)}</b>\n{html.escape(n.message, quote=False)}"}
    if n.ackable and n.excursion_id:
        corps["reply_markup"] = {"inline_keyboard": [[{"text": "J'ai vu", "callback_data": f"ack:{n.excursion_id}"}]]}
    elif n.type == "demande_message":
        # le clavier s'ouvre en mode « réponse » : la personne n'a plus qu'à écrire
        corps["reply_markup"] = {"force_reply": True, "input_field_placeholder": "Ce que vous avez constaté ou fait"}
    return corps


def texte_whatsapp(n: AEnvoyer, reglages: Reglages, cle: bytes, quand: datetime) -> str:
    texte = f"*{n.titre}*\n{n.message}"
    liens = liens_ack(n, reglages, cle, quand)
    if liens:  # page du serveur : s'ouvre depuis le Wi-Fi du labo (le bouton « J'ai vu » de ntfy marche partout)
        texte += f"\n\nJ'ai vu + mon message (Wi-Fi du labo) : {liens[1]}"
    return texte[:1500]


def _quantite(nombre: str, unite: str) -> str:
    valeur = int(nombre)  # « 05 min » se lit « 5 minutes »
    return f"{valeur} {unite}{'s' if valeur > 1 else ''}"


def texte_appel(n: AEnvoyer) -> str:
    """Texte lu à voix haute pendant l'appel (256 caractères au plus chez CallMeBot)."""
    texte = f"{n.titre}. {n.message}"
    for avant, apres in (("[TEST]", "Essai."), ("°C", " degrés"), (" · ", ". "), ("ACK", "A C K"),
                         ("ntfy", "N T F Y"), ("«", ""), ("»", "")):
        texte = texte.replace(avant, apres)
    texte = re.sub(r"FRIGO-0*(?=\d)|FRIGO-", "frigo ", texte)  # FRIGO-01 → « frigo 1 »
    texte = re.sub(r"(?i:niveau\s+)?\bN([1-3])\b", r"niveau \1", texte)  # « N2 » et « niveau N2 » → « niveau 2 »
    for abrege, unite in (("j", "jour"), ("h", "heure"), ("min", "minute")):
        texte = re.sub(rf"\b(\d+) {abrege}\b", lambda m, u=unite: _quantite(m[1], u), texte)
    fin = " Ouvrez N T F Y et appuyez sur J'ai vu."
    return (" ".join(texte.split())[:256 - len(fin)] + fin) if n.type != "test_appel" else " ".join(texte.split())[:256]


def _verifier_callmebot(reponse: httpx.Response, service: str) -> None:
    """CallMeBot répond souvent 200 même en cas de refus : le texte de la réponse dit ce qu'il en est."""
    texte = " ".join(re.sub(r"<[^>]+>", " ", reponse.text or "").split())[:300]
    if reponse.status_code >= 300:
        erreur = EnvoiImpossible if _refus_definitif(reponse.status_code) else RuntimeError
        raise erreur(f"CallMeBot ({service}) a répondu {reponse.status_code} : {texte}")
    bas = texte.lower()
    if (re.match(r"^\s*error\s*[:\-]", bas) or re.search(r"apikey\s+(is\s+)?(invalid|incorrect|wrong)", bas)
            or bas.startswith("not allowed") or "not authorized" in bas or "not authorised" in bas
            or "invalid user" in bas or "phone is not valid" in bas):
        raise EnvoiImpossible(f"CallMeBot ({service}) refuse : {texte}")


def courriel(n: AEnvoyer, reglages: Reglages, cle: bytes, quand: datetime) -> EmailMessage:
    mail = EmailMessage()
    mail["Subject"] = n.titre
    mail["From"] = reglages.smtp_expediteur
    mail["To"] = n.email
    texte = n.message
    liens = liens_ack(n, reglages, cle, quand)
    if liens:
        texte += f"\n\nPour faire l'ACK et écrire votre message :\n{liens[1]}\n\nLien personnel, valable 7 jours."
    mail.set_content(texte)
    return mail


# ---------- Envoi ----------

Expediteur = Callable[[AEnvoyer], Awaitable[None]]


def expediteurs_reels(reglages: Reglages, cle: bytes, client: httpx.AsyncClient) -> dict[str, Expediteur]:
    async def ntfy(n: AEnvoyer) -> None:
        entetes = {"Authorization": f"Bearer {reglages.ntfy_jeton}"} if reglages.ntfy_jeton else {}
        reponse = await client.post(reglages.ntfy_serveur, json=charge_ntfy(n, reglages, cle, maintenant()),
                                    headers=entetes, timeout=15)
        if reponse.status_code >= 300:
            erreur = EnvoiImpossible if _refus_definitif(reponse.status_code) else RuntimeError
            raise erreur(f"ntfy a répondu {reponse.status_code} : {reponse.text[:200]}")

    async def telegram(n: AEnvoyer) -> None:
        url = f"{reglages.telegram_api}/bot{reglages.telegram_jeton}/sendMessage"
        reponse = await client.post(url, json=charge_telegram(n), timeout=15)
        donnees = reponse.json() if reponse.headers.get("content-type", "").startswith("application/json") else {}
        if reponse.status_code >= 300 or not donnees.get("ok"):
            erreur = EnvoiImpossible if _refus_definitif(reponse.status_code) else RuntimeError
            raise erreur(f"Telegram a répondu {reponse.status_code} : {str(donnees)[:200]}")

    prochain = {"whatsapp": 0.0, "appel": 0.0}

    def espacer(service: str) -> None:
        if time.monotonic() < prochain[service]:
            raise Reporte(service)
        prochain[service] = time.monotonic() + ECART_CALLMEBOT_S

    async def whatsapp(n: AEnvoyer) -> None:
        espacer("whatsapp")
        reponse = await client.get(f"{reglages.callmebot_api}/whatsapp.php", timeout=30, params={
            "phone": n.whatsapp_numero, "text": texte_whatsapp(n, reglages, cle, maintenant()), "apikey": n.whatsapp_cle})
        _verifier_callmebot(reponse, "WhatsApp")

    async def appel(n: AEnvoyer) -> None:
        espacer("appel")
        reponse = await client.get(f"{reglages.callmebot_api}/start.php", timeout=60, params={
            "user": n.appel_compte, "text": texte_appel(n), "lang": reglages.appel_langue, "rpt": 2, "cc": "missed"})
        _verifier_callmebot(reponse, "appel Telegram")

    async def email(n: AEnvoyer) -> None:
        mail = courriel(n, reglages, cle, maintenant())

        def envoyer() -> None:
            with smtplib.SMTP(reglages.smtp_hote, reglages.smtp_port, timeout=20) as smtp:
                if reglages.smtp_starttls:
                    smtp.starttls(context=ssl.create_default_context())
                if reglages.smtp_utilisateur:
                    smtp.login(reglages.smtp_utilisateur, reglages.smtp_mot_de_passe)
                try:
                    smtp.send_message(mail)
                except smtplib.SMTPRecipientsRefused as e:
                    raise EnvoiImpossible(f"adresse refusée par le serveur de messagerie : {e}") from e

        await asyncio.to_thread(envoyer)

    return {"ntfy": ntfy, "telegram": telegram, "whatsapp": whatsapp, "appel": appel, "email": email}


def lire_file(fabrique: sessionmaker, quand: datetime, limite: int = 20) -> list[AEnvoyer]:
    """Prochains messages à envoyer : dans l'ordre de création, un seul à la fois par destinataire et canal.

    Ainsi un téléphone reçoit toujours les messages dans l'ordre des événements : un « retour à la normale »
    ne peut pas arriver avant l'alerte qui le précède, même si l'alerte attend un nouvel essai.
    """
    with fabrique() as db, db.begin():
        en_attente = db.scalars(select(Notification).where(Notification.statut == "a_envoyer")
                                .order_by(Notification.id).limit(5000)).all()
        vus: set[tuple[int, str]] = set()
        lignes = []
        for n in en_attente:
            destination = (n.utilisateur_id, n.canal)
            if destination in vus:
                continue  # un message plus ancien pour ce destinataire passe d'abord
            vus.add(destination)
            if n.prochain_essai <= quand:
                lignes.append(n)
                if len(lignes) >= limite:
                    break
        return [AEnvoyer(id=n.id, canal=n.canal, type=n.type, titre=n.titre, message=n.message,
                         priorite=n.priorite, ackable=n.ackable, excursion_id=n.excursion_id,
                         utilisateur_id=n.utilisateur_id, ntfy_sujet=n.utilisateur.ntfy_sujet,
                         telegram_chat_id=n.utilisateur.telegram_chat_id, email=n.utilisateur.email,
                         tentatives=n.tentatives, whatsapp_numero=n.utilisateur.whatsapp_numero,
                         whatsapp_cle=n.utilisateur.whatsapp_cle, appel_compte=n.utilisateur.appel_compte)
                for n in lignes]


def enregistrer_resultat(fabrique: sessionmaker, notification_id: int, erreur: str | None, quand: datetime,
                         definitif: bool = False) -> None:
    from .audit import journaliser

    with fabrique() as db, db.begin():
        n = db.get(Notification, notification_id)
        if n is None:
            return
        if erreur is None:
            # Parti : on l'écrit même si un ACK l'a annulé pendant l'envoi (la trace doit dire ce qui s'est passé).
            n.tentatives += 1
            n.statut, n.envoye_le, n.erreur = "envoye", quand, None
            return
        if n.statut != "a_envoyer":
            return  # annulé (ACK) ou remplacé entre-temps : pas de nouvel essai
        n.tentatives += 1
        n.erreur = erreur[:500]
        if definitif or n.tentatives >= MAX_TENTATIVES:
            n.statut = "echec"
            journaliser(db, "notification_echec", f"notification {n.id}",
                        {"canal": n.canal, "utilisateur_id": n.utilisateur_id, "erreur": n.erreur}, ts=quand)
        else:
            n.prochain_essai = quand + timedelta(seconds=ATTENTES_S[n.tentatives - 1])


async def traiter_file(fabrique: sessionmaker, expediteurs: dict[str, Expediteur],
                       quand: datetime | None = None) -> int:
    """Envoie les notifications dues. Retourne le nombre de messages envoyés avec succès."""
    lot = await asyncio.to_thread(lire_file, fabrique, quand or maintenant())
    reussis = 0
    for n in lot:
        erreur, definitif = None, False
        expediteur = expediteurs.get(n.canal)
        try:
            if expediteur is None:
                raise EnvoiImpossible(f"canal {n.canal} non configuré sur le serveur")
            await expediteur(n)
            reussis += 1
        except Reporte:
            continue  # espacement des envois : il repart au prochain tour (2 s), sans compter d'essai
        except EnvoiImpossible as e:
            erreur, definitif = f"refus définitif : {e}", True
            journal.error("Envoi %s n°%s à l'utilisateur %s refusé : %s", n.canal, n.id, n.utilisateur_id, e)
        except Exception as e:  # noqa: BLE001 — toute autre erreur d'envoi est retentée plus tard
            erreur = f"{type(e).__name__}: {e}"
            journal.warning("Envoi %s n°%s à l'utilisateur %s échoué : %s", n.canal, n.id, n.utilisateur_id, erreur)
        await asyncio.to_thread(enregistrer_resultat, fabrique, n.id, erreur, maintenant(), definitif)
    return reussis
