"""Vérification complète du système, lancée d'un clic depuis le tableau de bord (administrateur).

1. `controler` contrôle tout ce qui se vérifie sans téléphone : serveur, surveillance, capteurs, équipe, relais des
   ACK, sauvegardes, journal d'audit, rapport PDF, tickets. Un message de test part aussi vers chaque personne.
2. Le test d'alarme vérifie ensuite la chaîne avec les vrais téléphones : alerte [TEST] qui monte N1 → N2 → N3,
   appui sur « J'ai vu », ACK reçu, retour à la normale. Son résultat est écrit dans le journal d'audit.
"""
from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timedelta
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import VERSION, parametres
from .audit import verifier_chaine
from .config import Reglages
from .modeles import EtatRefrigerateur, Excursion, Mesure, Notification, Refrigerateur, Ticket, Utilisateur
from .notifications import LIMITE_NTFY_GRATUIT, NIVEAUX_APPEL, canaux_utilisateur, creer_notifications
from .qr import lien_ntfy, qr_svg
from .rapports_pdf import construire_pdf
from .sauvegarde import derniere_sauvegarde
from .securite import empreinte_jeton
from .simulateur import frigo_test, injecter
from .temps import duree_lisible, en_local, heure_locale, iso, maintenant, temperature_texte

OK, ATTENTION, ERREUR = "ok", "attention", "erreur"
JETON_DE_TEST = "jeton-test-frigo01"
SCENARIO_ALARME = [5.0] + [9.5] * 7  # normal, puis 7 relevés hors plage : N1, N2 (relevé 4), N3 (relevé 7)


def _c(nom: str, etat: str, detail: str) -> dict:
    return {"nom": nom, "etat": etat, "detail": detail}


def _depuis(duree: timedelta) -> str:
    secondes = int(duree.total_seconds())
    return f"{secondes} s" if secondes < 120 else duree_lisible(duree)


def equipe(db: Session, quand: datetime) -> list[Utilisateur]:
    """Les personnes qui reçoivent des alertes : un niveau N1/N2/N3, ou le rôle qualité."""
    membres = [u for u in db.scalars(select(Utilisateur)) if u.est_valide(quand) and (u.niveau or u.a_role("qualite"))]
    return sorted(membres, key=lambda u: (u.niveau or 9, u.id))


def frigos_reels(db: Session) -> list[Refrigerateur]:
    return db.scalars(select(Refrigerateur).where(Refrigerateur.actif.is_(True), Refrigerateur.virtuel.is_(False))
                      .order_by(Refrigerateur.nom)).all()


def _capteurs(db: Session, frigo: Refrigerateur, params: dict, quand: datetime) -> list[dict]:
    controles = []
    sondes = [s for s in frigo.sondes if s.actif]
    if not sondes:
        return [_c(f"Capteur de {frigo.nom}", ERREUR, "aucune sonde active")]
    for s in sondes:
        nom = f"Capteur {s.device_id}"
        if s.derniere_reception is None:
            controles.append(_c(nom, ERREUR, "aucune mesure reçue : capteur allumé, Wi-Fi, adresse du serveur ?"))
        elif quand - s.derniere_reception > timedelta(minutes=params["delai_muet_min"]):
            controles.append(_c(nom, ERREUR, f"aucun relevé depuis {duree_lisible(quand - s.derniere_reception)}"))
        else:
            signal = f", signal {s.dernier_rssi} dBm" if s.dernier_rssi is not None else ""
            controles.append(_c(nom, OK, f"dernier relevé il y a {_depuis(quand - s.derniere_reception)}{signal}"))
        dates = db.scalars(select(Mesure.ts_mesure).where(Mesure.sonde_id == s.id, Mesure.source == "capteur")
                           .order_by(Mesure.ts_mesure.desc()).limit(8)).all()
        if len(dates) >= 4:
            pas = median((a - b).total_seconds() for a, b in zip(dates, dates[1:]))
            if pas < 5 * 60:
                controles.append(_c(f"Rythme des relevés ({s.device_id})", ATTENTION,
                                    f"un relevé toutes les {int(pas)} s environ : le capteur est en MODE_TEST. Mettez "
                                    f"MODE_TEST 0 (un relevé toutes les {params['intervalle_releve_min']} min) avant "
                                    f"la mise en service."))
            else:
                controles.append(_c(f"Rythme des relevés ({s.device_id})", OK,
                                    f"un relevé toutes les {round(pas / 60)} min environ"))
        if s.jeton_hash == empreinte_jeton(JETON_DE_TEST):
            controles.append(_c(f"Jeton du capteur {s.device_id}", ATTENTION,
                                "jeton de test « jeton-test-frigo01 » : à remplacer avant la mise en service"))
        if not s.certificat:
            controles.append(_c(f"Étalonnage {s.device_id}", ATTENTION,
                                "aucun certificat d'étalonnage renseigné (exigé pour l'accréditation)"))
        elif s.echeance_etalonnage and s.echeance_etalonnage < quand:
            controles.append(_c(f"Étalonnage {s.device_id}", ERREUR, "échéance d'étalonnage dépassée"))
        else:
            controles.append(_c(f"Étalonnage {s.device_id}", OK, f"certificat {s.certificat}"))
    return controles


def _envois_recents(db: Session, reglages: Reglages, quand: datetime) -> dict:
    """Bilan des envois des dernières 24 h : refus de ntfy.sh (limite gratuite), échecs, messages remplacés."""
    lignes = db.execute(select(Notification.statut, Notification.erreur, Notification.canal)
                        .where(Notification.cree_le >= quand - timedelta(hours=24),
                               Notification.canal != "aucun")).all()
    nom = "Envois des dernières 24 h"
    if not lignes:
        return _c(nom, OK, "aucun message envoyé")
    statuts = Counter(ligne.statut for ligne in lignes)
    refus = sum(1 for ligne in lignes if ligne.erreur and " 429 " in f" {ligne.erreur} ")
    ntfy_jour = sum(1 for ligne in lignes if ligne.canal == "ntfy" and ligne.statut == "envoye")
    bilan = (f"{statuts['envoye']} envoyé(s), {statuts['remplace']} remplacé(s) par un message plus récent, "
             f"{statuts['annule']} annulé(s) après un ACK, {statuts['echec']} en échec")
    quota = ("" if "ntfy.sh" not in reglages.ntfy_serveur
             else f" · ntfy.sh gratuit : {ntfy_jour} sur {LIMITE_NTFY_GRATUIT} messages par jour")
    if statuts["echec"]:
        derniere = next((ligne.erreur for ligne in reversed(lignes) if ligne.statut == "echec"), "")
        return _c(nom, ERREUR, f"{bilan}{quota}. Dernier échec : {derniere}"[:400])
    if refus:
        return _c(nom, ATTENTION,
                  f"ntfy.sh a refusé {refus} envoi(s) (code 429 : limite gratuite de {LIMITE_NTFY_GRATUIT} messages "
                  f"par jour, et pas de rafales). Le message suivant les a remplacés ou ils ont été renvoyés. Normal "
                  f"pendant des essais en MODE_TEST (un relevé toutes les 30 s) ; en service (un relevé toutes les "
                  f"20 min), on reste loin de la limite. {bilan}{quota}.")
    if ntfy_jour > LIMITE_NTFY_GRATUIT * 0.8:
        return _c(nom, ATTENTION, f"{bilan}{quota} : proche de la limite gratuite, limitez les essais aujourd'hui.")
    return _c(nom, OK, f"{bilan}{quota}")


def controler(db: Session, reglages: Reglages, etat_app, quand: datetime) -> tuple[list[dict], list[dict]]:
    """Contrôles sans téléphone. Retourne (avant les envois de test, après), pour les afficher dans l'ordre."""
    params = parametres.tous(db)
    avant: list[dict] = []
    decalage = en_local(quand, reglages.fuseau).strftime("%z")
    avant.append(_c("Serveur", OK, f"version {VERSION} · heure du laboratoire "
                                   f"{heure_locale(quand, reglages.fuseau, '%d/%m/%Y %H:%M')} "
                                   f"(UTC{decalage[:3]}:{decalage[3:]})"))
    derniere = getattr(etat_app, "derniere_supervision", None)
    if not reglages.taches_de_fond:
        avant.append(_c("Surveillance automatique", ATTENTION,
                        "désactivée (TACHES_DE_FOND=non) : ni envois, ni capteur muet, ni alertes 8 h / 10 h"))
    elif derniere is not None and quand - derniere <= timedelta(minutes=3):
        avant.append(_c("Surveillance automatique", OK, f"dernier passage il y a {_depuis(quand - derniere)}"))
    else:
        avant.append(_c("Surveillance automatique", ERREUR, "elle ne tourne pas : redémarrez le serveur"))

    for frigo in frigos_reels(db):
        avant.extend(_capteurs(db, frigo, params, quand))
        plage = f"{temperature_texte(frigo.t_min)} à {temperature_texte(frigo.t_max)}"
        if (frigo.t_min, frigo.t_max) == (2.0, 8.0):
            avant.append(_c(f"Plage de {frigo.nom}", OK, plage))
        else:
            avant.append(_c(f"Plage de {frigo.nom}", ATTENTION,
                            f"plage d'essai {plage} : remettez 2 à 8 °C quand la sonde sera dans le frigo"))
        en_cours = db.scalars(select(Excursion).where(Excursion.refrigerateur_id == frigo.id,
                                                      Excursion.fin.is_(None), Excursion.test.is_(False))).all()
        sans_ack = [e for e in en_cours if e.premier_ack_le is None]
        if sans_ack:
            avant.append(_c(f"État de {frigo.nom}", ERREUR, "alerte en cours, personne n'a fait l'ACK"))
        elif en_cours:
            avant.append(_c(f"État de {frigo.nom}", ATTENTION, "excursion en cours (ACK fait)"))
        else:
            avant.append(_c(f"État de {frigo.nom}", OK, "aucune alerte en cours"))

    membres = equipe(db, quand)
    for niveau, role in ((1, "technicien"), (2, "superviseur"), (3, "directeur")):
        du_niveau = [u.nom for u in membres if u.niveau == niveau]
        if du_niveau:
            avant.append(_c(f"Niveau N{niveau}", OK, ", ".join(du_niveau)))
        else:
            avant.append(_c(f"Niveau N{niveau}", ERREUR,
                            f"personne en N{niveau} ({role}) : ses alertes iraient à l'administrateur"))
    if not any(u.a_role("qualite") for u in membres):
        avant.append(_c("Rôle qualité", ATTENTION, "personne n'a le rôle « qualite » (alerte critique de 10 h)"))
    sans_canal = [u.nom for u in membres if not canaux_utilisateur(u, reglages)]
    if sans_canal:
        avant.append(_c("Moyens d'alerte", ERREUR, f"aucun moyen de prévenir : {', '.join(sans_canal)}"))

    apres: list[dict] = []
    relais = getattr(etat_app, "relais_ntfy", None) or {}
    nom_relais = "Bouton « J'ai vu » depuis partout"
    if not reglages.ntfy_relais_ack:
        apres.append(_c(nom_relais, ATTENTION, "relais désactivé : le bouton ne marche que si le téléphone joint le PC"))
    elif relais.get("connecte"):
        apres.append(_c(nom_relais, OK, "le serveur reçoit les appuis sur « J'ai vu », même en 4G"))
    else:
        apres.append(_c(nom_relais, ERREUR, f"pas connecté à ntfy ({relais.get('erreur') or 'connexion en cours'}) : "
                                            f"le PC a-t-il Internet ?"))
    apres.append(_envois_recents(db, reglages, quand))
    if reglages.telegram_jeton:
        nom_bot = getattr(etat_app, "telegram_nom", "")
        relies = [u.nom for u in membres if u.telegram_chat_id]
        usage = ("alertes et informations" if reglages.telegram_alertes_personnelles
                 else "informations et messages, sans alarme")
        if not nom_bot:
            apres.append(_c("Telegram", ERREUR, "le serveur n'arrive pas à joindre le bot : jeton faux "
                                                "(TELEGRAM_JETON dans .env) ou pas d'Internet"))
        elif not relies:
            apres.append(_c("Telegram", ATTENTION, f"bot @{nom_bot} prêt, mais personne n'est relié : bouton "
                                                   f"« Relier » dans le bloc Telegram plus bas"))
        else:
            apres.append(_c("Telegram", OK, f"bot @{nom_bot} ({usage}) : relié pour {', '.join(relies)}"))
    whatsapp = [u.nom for u in membres if u.whatsapp_numero and u.whatsapp_cle]
    if whatsapp:
        apres.append(_c("WhatsApp", OK, f"relié pour {', '.join(whatsapp)} (CallMeBot, gratuit : informations et "
                                        f"alertes, sans réponse possible)"))
    responsables = [u for u in membres if u.niveau in NIVEAUX_APPEL]
    if responsables:
        avec = [f"{u.nom} ({u.appel_compte})" for u in responsables if u.appel_compte]
        sans = [u.nom for u in responsables if not u.appel_compte]
        detail = ("appel vocal sur Telegram (CallMeBot) quand l'alerte monte en N2 ou N3 sans ACK"
                  + (f" : {', '.join(avec)}" if avec else "")
                  + (f" · pas encore pour {', '.join(sans)} (bloc « WhatsApp et appels » plus bas)" if sans else ""))
        apres.append(_c("Appels d'alerte", ATTENTION if sans else OK, detail))
    copie = derniere_sauvegarde(reglages.dossier_sauvegardes)
    if copie is None:
        apres.append(_c("Sauvegarde quotidienne", ERREUR, "aucune copie de la base"))
    elif quand - copie > timedelta(hours=26):
        apres.append(_c("Sauvegarde quotidienne", ERREUR, f"dernière copie il y a {duree_lisible(quand - copie)}"))
    elif reglages.dossier_sauvegardes.is_relative_to(reglages.dossier_donnees):
        apres.append(_c("Sauvegarde quotidienne", ATTENTION,
                        f"dernière copie {heure_locale(copie, reglages.fuseau, '%d/%m %H:%M')}, mais sur ce PC "
                        f"seulement : mettez DOSSIER_SAUVEGARDES sur OneDrive ou Google Drive"))
    else:
        apres.append(_c("Sauvegarde quotidienne", OK,
                        f"dernière copie {heure_locale(copie, reglages.fuseau, '%d/%m %H:%M')} dans "
                        f"{reglages.dossier_sauvegardes}"))
    if reglages.ping_supervision_url:
        apres.append(_c("Alerte si le PC s'éteint", OK, "un service extérieur prévient si le serveur s'arrête"))
    else:
        apres.append(_c("Alerte si le PC s'éteint", ATTENTION,
                        "non configurée : si le PC s'éteint, personne n'est prévenu (healthchecks.io, gratuit)"))
    chaine = verifier_chaine(db)
    if chaine["intacte"]:
        apres.append(_c("Journal d'audit", OK, f"{chaine['entrees']} entrées, aucune modification"))
    else:
        apres.append(_c("Journal d'audit", ERREUR, f"entrée n°{chaine['premiere_entree_alteree']} modifiée"))
    for frigo in frigos_reels(db):
        try:
            pdf = construire_pdf(db, reglages, frigo, quand - timedelta(days=7), quand, "vérification", quand,
                                 "VERIFICATION")
            apres.append(_c(f"Rapport PDF de {frigo.nom}", OK, f"rapport de 7 jours généré ({len(pdf) // 1024} Ko)"))
        except Exception as e:  # noqa: BLE001 — on signale l'erreur au lieu d'arrêter la vérification
            apres.append(_c(f"Rapport PDF de {frigo.nom}", ERREUR, f"{type(e).__name__} : {e}"[:200]))
    ouverts = db.scalars(select(Ticket.numero).where(Ticket.statut != "cloture", Ticket.test.is_(False))
                         .order_by(Ticket.id)).all()
    if ouverts:
        apres.append(_c("Tickets", ATTENTION, f"{len(ouverts)} à compléter puis clôturer : {', '.join(ouverts)}"))
    else:
        apres.append(_c("Tickets", OK, "aucun ticket en attente"))
    return avant, apres


def envoyer_tests(db: Session, reglages: Reglages, membres: list[Utilisateur], quand: datetime) -> list[int]:
    creees = creer_notifications(db, reglages, utilisateurs=membres, type_="test", titre="Vérification du système",
                                 message="Message de test envoyé par la vérification du tableau de bord. "
                                         "Aucune action nécessaire.", quand=quand)
    db.flush()
    return [n.id for n in creees if n.statut == "a_envoyer"]


def attendre_envois(fabrique: sessionmaker, ids: list[int], delai_s: float = 20, pause: float = 0.5) -> list:
    """Attend que la file d'envoi ait traité ces messages (ou la fin du délai)."""
    limite = time.monotonic() + delai_s
    while True:
        with fabrique() as s:
            lignes = s.execute(select(Notification.id, Notification.utilisateur_id, Notification.canal,
                                      Notification.statut, Notification.erreur)
                               .where(Notification.id.in_(ids))).all()
        if all(ligne.statut != "a_envoyer" for ligne in lignes) or time.monotonic() >= limite:
            return lignes
        time.sleep(pause)


def resultats_envois(membres: list[Utilisateur], lignes: list | None) -> list[dict]:
    controles = []
    for u in membres:
        nom = f"Message de test à {u.nom}"
        if lignes is None:
            controles.append(_c(nom, ATTENTION, "non envoyé : surveillance automatique désactivée"))
            continue
        siennes = [ligne for ligne in lignes if ligne.utilisateur_id == u.id]
        if not siennes:
            controles.append(_c(nom, ERREUR, "aucun canal configuré"))
        elif all(ligne.statut == "envoye" for ligne in siennes):
            controles.append(_c(nom, OK, "accepté par " + ", ".join(sorted({ligne.canal for ligne in siennes})) +
                                " : vérifiez qu'il est arrivé sur le téléphone"))
        else:
            partis = sorted({ligne.canal for ligne in siennes if ligne.statut == "envoye"})
            en_attente = [ligne for ligne in siennes if ligne.statut == "a_envoyer" and not ligne.erreur]
            echecs = [ligne for ligne in siennes if ligne not in en_attente and ligne.statut != "envoye"]
            if echecs:
                controles.append(_c(nom, ERREUR, "; ".join(f"{ligne.canal} : {ligne.erreur or ligne.statut}"
                                                           for ligne in echecs)[:300]))
            else:  # WhatsApp : un message toutes les 5 s, le dernier peut partir après la fin de la vérification
                controles.append(_c(nom, ATTENTION, (f"accepté par {', '.join(partis)} ; " if partis else "")
                                    + f"encore en cours d'envoi sur {', '.join(sorted({l.canal for l in en_attente}))}"
                                    + " : vérifiez qu'il arrive sur le téléphone"))
    return controles


def fiche_equipe(membres: list[Utilisateur], reglages: Reglages) -> list[dict]:
    """Pour chaque personne : son sujet ntfy et un QR code qui abonne son téléphone en un scan."""
    fiche = []
    for u in membres:
        lien = lien_ntfy(reglages.ntfy_serveur, u.ntfy_sujet, f"Frigos - {u.nom}") if u.ntfy_sujet else None
        fiche.append({"id": u.id, "nom": u.nom, "niveau": u.niveau, "roles": [r for r in u.roles.split(",") if r],
                      "ntfy_sujet": u.ntfy_sujet, "lien_ntfy": lien, "qr_svg": qr_svg(lien) if lien else None,
                      "telegram": bool(u.telegram_chat_id), "email": bool(u.alertes_email)})
    return fiche


# ---------- Test d'alarme avec les vrais téléphones ----------

def _clore_ticket_de_test(e: Excursion, admin: Utilisateur, quand: datetime, cause: str) -> None:
    t = e.ticket
    if t is None or t.statut == "cloture":
        return
    t.cause = t.cause or cause
    t.impact_reactifs = "aucun"
    t.actions_immediates = t.actions_immediates or "Aucune : test"
    t.action_corrective = t.action_corrective or "Aucune : test"
    t.statut, t.resolu_le, t.cloture_le, t.cloture_par, t.maj_le = "cloture", quand, quand, admin.id, quand


def demarrer_test_alarme(db: Session, reglages: Reglages, admin: Utilisateur) -> Excursion:
    precedent = test_alarme_en_cours(db)
    if precedent is not None:  # test interrompu (page fermée...) : clos sans message, puis on repart de zéro
        _clore_ticket_de_test(precedent, admin, maintenant(), "Test d'alarme interrompu")
    # relevés espacés d'une minute, le dernier à l'heure actuelle (l'escalade dépend du nombre de relevés)
    debut = maintenant().replace(microsecond=0) - timedelta(minutes=len(SCENARIO_ALARME) - 1)
    frigo, _ = injecter(db, reglages, SCENARIO_ALARME, 1, reinitialiser=True, depart=debut)
    etat = db.get(EtatRefrigerateur, frigo.id)
    return db.get(Excursion, etat.excursion_id)


def excursion_de_test(db: Session, excursion_id: int) -> Excursion | None:
    e = db.get(Excursion, excursion_id)
    return e if e is not None and e.test and e.refrigerateur.virtuel else None


def suivi_test_alarme(db: Session, e: Excursion) -> dict:
    envois = db.scalars(select(Notification).where(Notification.excursion_id == e.id)
                        .order_by(Notification.id)).all()
    debut = min((n.cree_le for n in envois), default=None)
    ack = None
    if e.premier_ack_le is not None and e.acquittements:
        premier = e.acquittements[0]
        ack = {"par": premier.utilisateur.nom, "canal": premier.canal, "le": iso(premier.ack_le),
               "delai_s": int((premier.ack_le - debut).total_seconds()) if debut else None}
    return {"excursion_id": e.id, "ticket": e.ticket.numero if e.ticket else None, "en_cours": e.fin is None,
            "niveau_max": e.niveau_max, "ack": ack,
            "envois": [{"utilisateur": n.utilisateur.nom, "niveau": n.niveau, "type": n.type, "canal": n.canal,
                        "statut": n.statut, "erreur": n.erreur} for n in envois]}


def terminer_test_alarme(db: Session, reglages: Reglages, e: Excursion, admin: Utilisateur) -> dict:
    """Retour à la normale [TEST], clôture du ticket de test. Retourne le suivi, avec « reussi »."""
    if e.fin is None:
        etat = db.get(EtatRefrigerateur, e.refrigerateur_id)
        dernier = etat.dernier_ts_traite if etat and etat.dernier_ts_traite else maintenant()
        injecter(db, reglages, [5.0], 1, depart=max(maintenant().replace(microsecond=0), dernier + timedelta(seconds=1)))
    _clore_ticket_de_test(e, admin, maintenant(), "Test d'alarme (vérification du système)")
    db.flush()
    suivi = suivi_test_alarme(db, e)
    suivi["reussi"] = suivi["ack"] is not None
    return suivi


def test_alarme_en_cours(db: Session) -> Excursion | None:
    frigo, _ = frigo_test(db)
    etat = db.get(EtatRefrigerateur, frigo.id)
    return db.get(Excursion, etat.excursion_id) if etat and etat.excursion_id else None
