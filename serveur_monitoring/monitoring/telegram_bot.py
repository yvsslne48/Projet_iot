"""Bot Telegram (optionnel) : discussion de l'équipe et informations, en conversation privée avec le bot.

Les alertes sonnent sur ntfy. Dans Telegram, chaque personne reliée :
- discute avec l'équipe : ce qu'elle écrit au bot (texte, photo, message vocal...) part chez toutes les autres
  personnes reliées, avec son nom ; 👍 confirme l'envoi ;
- reçoit les informations (qui a pris l'alerte en charge et son message, retour à la normale) ;
- après « J'ai vu » sur ntfy, répond à la demande du bot : cette réponse-là va dans le ticket (les messages de
  discussion, eux, ne vont jamais dans un ticket) ;
- /etat : température de chaque réfrigérateur et alertes en cours (bouton « J'ai vu » si personne ne l'a fait) ;
- /aide : mode d'emploi.
Avec TELEGRAM_ALERTES_PERSONNELLES=oui, les alertes arrivent aussi dans Telegram.

Le bot interroge Telegram en continu (getUpdates) : pas besoin d'adresse publique ni de HTTPS,
il marche aussi quand le serveur tourne sur un PC du laboratoire.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .audit import journaliser
from .config import Reglages
from .modeles import Acquittement, EtatRefrigerateur, Excursion, Mesure, Refrigerateur, Ticket, Utilisateur
from .moteur import acquitter
from .securite import empreinte_jeton, peut_acquitter
from .temps import duree_lisible, heure_locale, maintenant, temperature_texte

journal = logging.getLogger("monitoring.telegram")
Action = tuple[str, dict]
ETATS_TEXTE = {"normal": "normal", "vigilance": "vigilance", "hors_plage": "HORS PLAGE", "inconnu": "pas de mesure"}
COMMANDES = [{"command": "etat", "description": "Températures et alertes en cours"},
             {"command": "aide", "description": "Comment utiliser ce bot"}]
DEMANDE = "répondez à ce message"  # présent dans chaque demande de message d'ACK envoyée par le bot
NUMERO_TICKET = re.compile(r"\bticket (T\d{4}-\d{4,})\b")
AVEC_LEGENDE = ("photo", "video", "voice", "audio", "document", "animation")
SANS_LEGENDE = ("sticker", "video_note", "location", "venue", "contact", "poll", "dice")


def _repondre(chat_id, texte: str, forcer_reponse: bool = False, boutons: list | None = None) -> Action:
    corps = {"chat_id": chat_id, "text": texte}
    if forcer_reponse:
        corps["reply_markup"] = {"force_reply": True, "input_field_placeholder": "Ce que vous avez constaté ou fait"}
    elif boutons:
        corps["reply_markup"] = {"inline_keyboard": boutons}
    return "sendMessage", corps


def _commande(texte: str) -> tuple[str, str]:
    """« /etat@NomDuBot » → (« etat », « ») ; « /start 123456 » → (« start », « 123456 »)."""
    if not texte.startswith("/"):
        return "", ""
    tete, _, reste = texte.partition(" ")
    return tete[1:].split("@", 1)[0].lower(), reste.strip()


def aide(reglages: Reglages) -> str:
    if reglages.telegram_alertes_personnelles:
        debut = "Vous recevez ici les alertes (bouton « J'ai vu ») et les informations de l'équipe."
    else:
        debut = ("Les alertes sonnent sur l'application ntfy. Ici, vous recevez les informations : qui a pris "
                 "l'alerte en charge, le retour à la normale.")
    return (f"{debut}\nÉcrivez-moi pour discuter avec l'équipe : votre message (texte, photo, message vocal...) part "
            f"chez toutes les personnes reliées, avec votre nom ; 👍 = envoyé.\n"
            f"Après « J'ai vu », je vous demande ce que vous avez constaté ou fait : répondez à cette demande-là, "
            f"même hors du laboratoire ; votre réponse va dans le ticket.\n"
            f"/etat : température de chaque réfrigérateur et alertes en cours.")


def etat_frigos(db: Session, reglages: Reglages, quand: datetime, avec_ack: bool = True) -> tuple[str, list]:
    """Texte de /etat, et boutons « J'ai vu » des alertes que personne n'a encore prises en charge."""
    lignes, boutons = [], []
    for f in db.scalars(select(Refrigerateur).where(Refrigerateur.actif.is_(True), Refrigerateur.virtuel.is_(False))
                        .order_by(Refrigerateur.nom)):
        etat = db.get(EtatRefrigerateur, f.id)
        derniere = db.scalar(select(Mesure).where(Mesure.refrigerateur_id == f.id)
                             .order_by(Mesure.ts_mesure.desc(), Mesure.id.desc()).limit(1))
        if etat is None or etat.derniere_temperature is None or derniere is None:
            lignes.append(f"{f.nom} : aucune mesure reçue")
        else:
            age = quand - derniere.ts_mesure
            il_y_a = "à l'instant" if age < timedelta(minutes=1) else f"il y a {duree_lisible(age)}"
            humidite = f", humidité {round(etat.derniere_humidite)} %" if etat.derniere_humidite is not None else ""
            lignes.append(f"{f.nom} : {temperature_texte(etat.derniere_temperature)} — "
                          f"{ETATS_TEXTE.get(etat.etat, etat.etat)} (plage {temperature_texte(f.t_min)} à "
                          f"{temperature_texte(f.t_max)} ; relevé de "
                          f"{heure_locale(derniere.ts_mesure, reglages.fuseau, '%H:%M')}, {il_y_a}{humidite})")
        for e in db.scalars(select(Excursion).where(Excursion.refrigerateur_id == f.id, Excursion.fin.is_(None),
                                                    Excursion.test.is_(False)).order_by(Excursion.id)):
            quoi = "Capteur muet" if e.type == "muet" else "Hors plage"
            ticket = f", ticket {e.ticket.numero}" if e.ticket else ""
            if e.premier_ack_le is None:
                lignes.append(f"⚠ {quoi} depuis {duree_lisible(quand - e.debut)}{ticket} : personne n'a fait l'ACK.")
                if avec_ack:
                    boutons.append([{"text": f"J'ai vu — {f.nom}", "callback_data": f"ack:{e.id}"}])
            else:
                par = db.get(Utilisateur, e.premier_ack_par)
                lignes.append(f"{quoi} depuis {duree_lisible(quand - e.debut)}{ticket} : pris en charge par "
                              f"{par.nom if par else '?'} à {heure_locale(e.premier_ack_le, reglages.fuseau, '%H:%M')}.")
    return "\n".join(lignes) or "Aucun réfrigérateur.", boutons


def _relier(db: Session, reglages: Reglages, chat_id: str, code: str, quand: datetime) -> list[Action]:
    u = db.scalar(select(Utilisateur).where(Utilisateur.telegram_code_hash == empreinte_jeton(code)))
    if u is None or u.telegram_code_expire is None or u.telegram_code_expire < quand or not u.est_valide(quand):
        deja = db.scalar(select(Utilisateur).where(Utilisateur.telegram_chat_id == chat_id))
        if deja is not None and deja.est_valide(quand):  # ancien QR code scanné une 2e fois : rien de cassé
            return [_repondre(chat_id, f"Ce Telegram est déjà relié au compte {deja.nom} : tout est en ordre "
                                       f"(ce code-là n'est plus valable, c'est normal).\n{aide(reglages)}")]
        return [_repondre(chat_id, "Code inconnu ou expiré. Demandez-en un nouveau à l'administrateur.")]
    ancien = db.scalar(select(Utilisateur).where(Utilisateur.telegram_chat_id == chat_id, Utilisateur.id != u.id))
    if ancien:
        ancien.telegram_chat_id = ""
    u.telegram_chat_id, u.telegram_code_hash, u.telegram_code_expire = chat_id, "", None
    journaliser(db, "telegram_relie", f"utilisateur {u.id}", {"chat_id": chat_id}, utilisateur=u)
    return [_repondre(chat_id, f"Compte relié : {u.nom}.\n{aide(reglages)}")]


def traiter_mise_a_jour(db: Session, reglages: Reglages, maj: dict) -> list[Action]:
    """Applique une mise à jour Telegram et retourne les réponses à envoyer."""
    quand = maintenant()
    if "callback_query" in maj:  # bouton « J'ai vu » (sous /etat, ou sous une alerte en mode alertes personnelles)
        rappel = maj["callback_query"]
        chat_id = str(rappel.get("message", {}).get("chat", {}).get("id", rappel["from"]["id"]))
        reponses: list[Action] = []
        u = db.scalar(select(Utilisateur).where(Utilisateur.telegram_chat_id == chat_id))
        donnee = rappel.get("data", "")
        texte = "Action inconnue."
        if u is None or not u.est_valide(quand):
            texte = "Ce compte Telegram n'est relié à aucun utilisateur actif."
        elif not peut_acquitter(u):
            texte = "Votre compte ne permet pas de faire l'ACK."
        elif donnee.startswith("ack:") and donnee[4:].isdigit():
            excursion = db.get(Excursion, int(donnee[4:]))
            if excursion is None:
                texte = "Alerte introuvable."
            else:
                deja = db.scalar(select(Acquittement).where(Acquittement.excursion_id == excursion.id,
                                                            Acquittement.utilisateur_id == u.id))
                ack = acquitter(db, reglages, excursion, u, "telegram")
                texte = "ACK déjà enregistré." if deja else "ACK enregistré, merci."
                if not ack.message:
                    ticket = f" · ticket {excursion.ticket.numero}" if excursion.ticket else ""
                    reponses.append(_repondre(chat_id, f"{excursion.refrigerateur.nom}{ticket} : {DEMANDE} avec ce "
                                                       "que vous avez constaté ou fait.", True))
        return [("answerCallbackQuery", {"callback_query_id": rappel["id"], "text": texte})] + reponses

    message = maj.get("message") or {}
    if message.get("chat", {}).get("type", "private") != "private":
        return []  # le bot ne sert qu'en conversation privée : il ne répond pas dans les groupes
    texte = (message.get("text") or "").strip()
    chat_id = message.get("chat", {}).get("id")
    media = any(cle in message for cle in AVEC_LEGENDE + SANS_LEGENDE)
    if chat_id is None or not (texte or media):
        return []
    chat_id = str(chat_id)
    nom, argument = _commande(texte)
    if nom == "start" and argument:
        return _relier(db, reglages, chat_id, argument, quand)

    u = db.scalar(select(Utilisateur).where(Utilisateur.telegram_chat_id == chat_id))
    if u is None or not u.est_valide(quand):
        if nom == "start":
            return [_repondre(chat_id, "Bonjour. Pour relier votre compte, scannez le code que l'administrateur "
                                       "affiche dans le tableau de bord, ou envoyez /start suivi du code.")]
        return [_repondre(chat_id, "Ce compte Telegram n'est relié à aucun utilisateur. Demandez un code à "
                                   "l'administrateur, puis envoyez /start suivi du code.")]
    if nom == "etat":
        texte_etat, boutons = etat_frigos(db, reglages, quand, avec_ack=peut_acquitter(u))
        return [_repondre(chat_id, texte_etat, boutons=boutons)]
    if nom in ("start", "aide", "help"):
        return [_repondre(chat_id, aide(reglages))]
    if nom:
        return [_repondre(chat_id, "Commande inconnue.\n" + aide(reglages))]

    cite = message.get("reply_to_message") or {}
    texte_cite = (cite.get("text") or cite.get("caption") or "") if cite.get("from", {}).get("is_bot") else ""
    if DEMANDE in texte_cite.lower() and texte:
        return _message_ack(db, reglages, u, chat_id, texte, texte_cite, quand)
    return _discussion(db, u, message, chat_id, texte, texte_cite, quand)


def _message_ack(db: Session, reglages: Reglages, u: Utilisateur, chat_id: str, texte: str, texte_cite: str,
                 quand: datetime) -> list[Action]:
    """Réponse à la demande du bot après « J'ai vu » : c'est le message d'ACK, il va dans le ticket."""
    requete = select(Acquittement).where(Acquittement.utilisateur_id == u.id)
    numero = NUMERO_TICKET.search(texte_cite)
    if numero:  # la demande porte le numéro du ticket : le message va à la bonne alerte
        requete = requete.join(Ticket, Ticket.excursion_id == Acquittement.excursion_id).where(
            Ticket.numero == numero.group(1))
    else:
        requete = requete.where(Acquittement.ack_le >= quand - timedelta(hours=24))
    ack = db.scalar(requete.order_by(Acquittement.ack_le.desc()).limit(1))
    if ack is None:
        return [_repondre(chat_id, "Je ne retrouve pas votre ACK pour cette demande : écrivez votre message dans "
                                   "le tableau de bord (carte Incident ou ticket).")]
    ticket = ack.excursion.ticket
    nom = f"{ack.excursion.refrigerateur.nom}{' (ticket ' + ticket.numero + ')' if ticket else ''}"
    if ack.message:
        return [_repondre(chat_id, f"Votre message pour {nom} est déjà enregistré : « {ack.message[:200]} ». Pour "
                                   f"le compléter, utilisez le ticket dans le tableau de bord.")]
    acquitter(db, reglages, ack.excursion, u, "telegram", message=texte)
    return [_repondre(chat_id, f"Message enregistré pour {nom}. Merci.")]


def _discussion(db: Session, u: Utilisateur, message: dict, chat_id: str, texte: str, texte_cite: str,
                quand: datetime) -> list[Action]:
    """Discussion de l'équipe : le message part chez toutes les autres personnes reliées, avec le nom."""
    autres = [v for v in db.scalars(select(Utilisateur).where(Utilisateur.telegram_chat_id.is_not(None),
                                                              Utilisateur.telegram_chat_id != "",
                                                              Utilisateur.id != u.id).order_by(Utilisateur.id))
              if v.est_valide(quand)]
    if not autres:
        return [_repondre(chat_id, "Personne d'autre n'est relié au bot pour l'instant : votre message n'a été "
                                   "transmis à personne.")]
    repond_a = re.match(r"💬 (.+?)(?: \(à .+?\))? :", texte_cite)
    signature = f"💬 {u.nom}{' (à ' + repond_a.group(1) + ')' if repond_a else ''}"
    actions: list[Action] = []
    for v in autres:
        if texte:
            actions.append(("sendMessage", {"chat_id": v.telegram_chat_id, "text": f"{signature} : {texte[:3900]}"}))
        elif any(cle in message for cle in AVEC_LEGENDE):  # photo, vocal... : le nom dans la légende
            legende = (message.get("caption") or "").strip()
            actions.append(("copyMessage", {"chat_id": v.telegram_chat_id, "from_chat_id": chat_id,
                                            "message_id": message["message_id"],
                                            "caption": f"{signature}{' : ' + legende[:900] if legende else ''}"}))
        else:  # autocollant, vidéo ronde, position... : le nom d'abord, puis le message tel quel
            actions.append(("sendMessage", {"chat_id": v.telegram_chat_id, "text": f"{signature} :"}))
            actions.append(("copyMessage", {"chat_id": v.telegram_chat_id, "from_chat_id": chat_id,
                                            "message_id": message["message_id"]}))
    if "message_id" in message:  # 👍 sous le message : il est bien parti
        actions.append(("setMessageReaction", {"chat_id": chat_id, "message_id": message["message_id"],
                                               "reaction": [{"type": "emoji", "emoji": "👍"}]}))
    return actions


async def _preparer(client: httpx.AsyncClient, base: str, etat_app) -> None:
    """Nom du bot (lien de liaison t.me/NomDuBot) et menu « / » des conversations privées (/etat, /aide)."""
    moi = (await client.get(f"{base}/getMe", timeout=10)).json()
    if not moi.get("ok"):
        raise RuntimeError(f"getMe refusé : {str(moi)[:200]}")
    if etat_app is not None:
        etat_app.telegram_nom = moi.get("result", {}).get("username", "")
    await client.post(f"{base}/setMyCommands", timeout=10,
                      json={"commands": COMMANDES, "scope": {"type": "all_private_chats"}})
    # menu des groupes laissé par la version 1.2 (groupe de l'équipe) : retiré
    await client.post(f"{base}/deleteMyCommands", timeout=10, json={"scope": {"type": "all_group_chats"}})


async def boucle_telegram(fabrique: sessionmaker, reglages: Reglages, arret: asyncio.Event, etat_app=None) -> None:
    base = f"{reglages.telegram_api}/bot{reglages.telegram_jeton}"
    decalage = 0
    attente = 5
    pret = False  # getMe refait tant qu'il n'a pas réussi (PC démarré avant la box, par exemple)
    async with httpx.AsyncClient(timeout=40) as client:
        while not arret.is_set():
            try:
                if not pret:
                    await _preparer(client, base, etat_app)
                    pret = True
                reponse = await client.get(f"{base}/getUpdates",
                                           params={"timeout": 25, "offset": decalage,
                                                   "allowed_updates": '["message","callback_query"]'})
                donnees = reponse.json()
                if not donnees.get("ok"):
                    raise RuntimeError(str(donnees)[:200])
                attente = 5
                for maj in donnees.get("result", []):
                    decalage = max(decalage, maj["update_id"] + 1)

                    def appliquer(m=maj) -> list[Action]:
                        with fabrique() as db, db.begin():
                            return traiter_mise_a_jour(db, reglages, m)

                    for methode, corps in await asyncio.to_thread(appliquer):
                        await client.post(f"{base}/{methode}", json=corps)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — réseau coupé, jeton invalide... on réessaie plus tard
                journal.warning("Telegram injoignable (%s) : nouvel essai dans %s s",
                                str(e).replace(reglages.telegram_jeton, "***"), attente)
                try:
                    await asyncio.wait_for(arret.wait(), timeout=attente)
                except asyncio.TimeoutError:
                    pass
                attente = min(attente * 2, 300)
