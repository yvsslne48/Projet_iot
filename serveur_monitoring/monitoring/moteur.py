"""Moteur d'alerte (cahier des charges, section 7, avec les décisions du client).

- Hors plage : T < t_min ou T > t_max (les bornes 2,0 et 8,0 °C sont normales).
- Vigilance : entre la borne et le seuil de pré-alerte (2,5 / 7,5 °C) ; N1 prévenu une fois par entrée.
- Compteur : +1 à chaque relevé hors plage, remis à 0 au premier relevé normal.
- Escalade : N1 au 1er relevé hors plage, N2 au 4e, N3 au 7e, avec un rappel à chaque relevé tant
  que personne n'a fait d'ACK. Le premier ACK arrête les rappels et l'escalade.
- Durée : depuis le dernier relevé normal. Alerte à 8 h (réglable) et état critique à 10 h, envoyés
  à tous les niveaux même après un ACK.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import parametres
from .audit import journaliser
from .config import Reglages
from .modeles import (Acquittement, EtatRefrigerateur, Excursion, Mesure, Refrigerateur, Sonde, Ticket,
                      Utilisateur)
from .notifications import annuler_en_attente, creer_notifications, destinataires
from .temps import duree_lisible, heure_locale, maintenant, temperature_texte


@dataclass
class Resultat:
    etat: str
    compteur: int
    niveau: int
    hors_ordre: bool = False
    excursion_id: int | None = None
    notifications: list[str] = field(default_factory=list)


def classer(temperature: float, frigo: Refrigerateur) -> str:
    if temperature < frigo.t_min or temperature > frigo.t_max:
        return "hors_plage"
    if temperature < frigo.vigilance_bas or temperature > frigo.vigilance_haut:
        return "vigilance"
    return "normal"


def etat_de(db: Session, frigo: Refrigerateur) -> EtatRefrigerateur:
    etat = db.get(EtatRefrigerateur, frigo.id)
    if etat is None:
        etat = EtatRefrigerateur(refrigerateur_id=frigo.id, etat="inconnu", compteur=0)
        db.add(etat)
        db.flush()
    return etat


def notifier(db: Session, reglages: Reglages, *, niveaux, type_: str, titre: str, message: str,
             excursion: Excursion | None, test: bool, qualite: bool = False,
             exclure: set[int] | None = None, frigo: Refrigerateur | None = None) -> list[str]:
    """Crée les notifications et retourne un résumé lisible, par exemple ["alerte N2"]."""
    quand = maintenant()
    utilisateurs, manquants = destinataires(db, niveaux, quand, qualite=qualite, exclure=exclure)
    creer_notifications(db, reglages, utilisateurs=utilisateurs, type_=type_, titre=titre, message=message,
                        excursion=excursion, test=test, quand=quand,
                        refrigerateur_id=frigo.id if frigo else None)
    if manquants and not test:
        journaliser(db, "niveau_sans_destinataire", f"excursion {excursion.id}" if excursion else None,
                    {"niveaux": manquants, "type": type_, "renvoye_a": "administrateur"})
    resume = [f"{type_} N{n}" for n in sorted(set(niveaux))]
    if qualite:
        resume.append(f"{type_} qualité")
    return resume


def _ouvrir(db: Session, *, type_: str, frigo: Refrigerateur, sonde: Sonde | None, debut: datetime,
            test: bool) -> Excursion:
    excursion = Excursion(type=type_, refrigerateur_id=frigo.id, sonde_id=sonde.id if sonde else None,
                          debut=debut, test=test)
    db.add(excursion)
    db.flush()
    quand = maintenant()
    titre = (f"Excursion de température — {frigo.nom}" if type_ == "temperature"
             else f"Capteur muet — {sonde.device_id if sonde else frigo.nom}")
    ticket = Ticket(type="excursion" if type_ == "temperature" else "capteur_muet", refrigerateur_id=frigo.id,
                    excursion_id=excursion.id, titre=titre, test=test, cree_le=quand, maj_le=quand)
    db.add(ticket)
    db.flush()
    ticket.numero = f"T{quand.year}-{ticket.id:04d}"
    journaliser(db, "excursion_ouverte", f"excursion {excursion.id}",
                {"type": type_, "refrigerateur": frigo.nom, "debut": debut, "ticket": ticket.numero, "test": test})
    return excursion


def _ticket(db: Session, excursion: Excursion) -> Ticket | None:
    return db.scalar(select(Ticket).where(Ticket.excursion_id == excursion.id))


def verifier_durees(db: Session, reglages: Reglages, excursion: Excursion, reference: datetime,
                    params: dict | None = None) -> list[str]:
    """Alerte de 8 h et état critique de 10 h, calculés sur les horodatages (pas sur le compteur)."""
    if excursion.type != "temperature" or excursion.fin is not None:
        return []
    params = params or parametres.tous(db)
    frigo = excursion.refrigerateur
    duree = reference - excursion.debut
    ticket = _ticket(db, excursion)
    numero = ticket.numero if ticket else "?"
    if excursion.critique_le is None and duree >= timedelta(hours=params["duree_critique_h"]):
        excursion.critique_le = reference
        excursion.alerte_8h_le = excursion.alerte_8h_le or reference
        excursion.niveau_max = 3
        if ticket:
            ticket.priorite, ticket.maj_le = "critique", maintenant()
        journaliser(db, "excursion_critique", f"excursion {excursion.id}",
                    {"refrigerateur": frigo.nom, "duree_h": round(duree.total_seconds() / 3600, 2)})
        return notifier(db, reglages, niveaux=[1, 2, 3], qualite=True, type_="critique", excursion=excursion,
                        test=excursion.test, titre=f"CRITIQUE {frigo.nom} : {duree_lisible(duree)} hors plage",
                        message=f"Les réactifs sont considérés comme perdus ({params['duree_critique_h']} h hors "
                                f"plage). Décision sur les réactifs à prendre dans le ticket {numero}.")
    if (params["alerte_8h_active"] and excursion.alerte_8h_le is None and excursion.critique_le is None
            and duree >= timedelta(hours=params["duree_alerte_8h_h"])):
        excursion.alerte_8h_le = reference
        excursion.niveau_max = 3
        reste = params["duree_critique_h"] - params["duree_alerte_8h_h"]
        journaliser(db, "alerte_8h", f"excursion {excursion.id}", {"refrigerateur": frigo.nom})
        return notifier(db, reglages, niveaux=[1, 2, 3], type_="alerte_8h", excursion=excursion,
                        test=excursion.test, titre=f"{frigo.nom} : {duree_lisible(duree)} hors plage",
                        message=f"Il reste environ {reste} h avant la perte des réactifs. "
                                f"Transférez-les dans un réfrigérateur de secours.")
    return []


def _cloturer_temperature(db: Session, reglages: Reglages, excursion: Excursion, fin: datetime,
                          temperature: float) -> list[str]:
    excursion.fin = fin
    frigo = excursion.refrigerateur
    duree = fin - excursion.debut
    ticket = _ticket(db, excursion)
    journaliser(db, "excursion_terminee", f"excursion {excursion.id}",
                {"refrigerateur": frigo.nom, "fin": fin, "duree_min": int(duree.total_seconds() // 60),
                 "t_max": excursion.t_max_obs, "t_min": excursion.t_min_obs})
    if excursion.niveau_max == 0:
        return []
    extreme = excursion.extreme()
    return notifier(db, reglages, niveaux=range(1, excursion.niveau_max + 1), qualite=excursion.critique_le is not None,
                    type_="retour_normal", excursion=excursion, test=excursion.test,
                    titre=f"Retour à la normale {frigo.nom} : {temperature_texte(temperature)}",
                    message=f"Hors plage pendant {duree_lisible(duree)} (extrême {temperature_texte(extreme)}). "
                            f"Ticket {ticket.numero if ticket else '?'} à compléter.")


def ingerer(db: Session, reglages: Reglages, *, frigo: Refrigerateur, sonde: Sonde | None, seq: int,
            ts: datetime, temperature: float, humidite: float | None, ts_reception: datetime,
            source: str = "capteur", rssi: int | None = None, fw: str | None = None, test: bool = False,
            commentaire: str = "", saisie_par: Utilisateur | None = None) -> Resultat:
    """Enregistre une mesure et applique les règles d'alerte. L'appelant valide la transaction."""
    params = parametres.tous(db)
    etat = etat_de(db, frigo)
    hors_ordre = etat.dernier_ts_traite is not None and ts <= etat.dernier_ts_traite
    classe = classer(temperature, frigo)
    db.add(Mesure(sonde_id=sonde.id if sonde else None, refrigerateur_id=frigo.id, seq=seq, ts_mesure=ts,
                  ts_reception=ts_reception, temperature_c=temperature, humidite_pct=humidite, rssi_dbm=rssi,
                  fw=fw, source=source, etat=classe, hors_ordre=hors_ordre, commentaire=commentaire,
                  differee=ts_reception - ts > timedelta(minutes=params["delai_differee_min"]),
                  saisie_par=saisie_par.id if saisie_par else None))
    db.flush()
    excursion = db.get(Excursion, etat.excursion_id) if etat.excursion_id else None
    if hors_ordre:
        # Mesure plus ancienne que la dernière traitée : gardée telle quelle, sans rejouer les alertes.
        return Resultat(etat=classe, compteur=etat.compteur, niveau=excursion.niveau_max if excursion else 0,
                        hors_ordre=True, excursion_id=excursion.id if excursion else None)

    envoyees: list[str] = []
    a_quelle_heure = heure_locale(ts, reglages.fuseau, "%H:%M")
    if classe != "hors_plage":
        if excursion is not None:
            envoyees += _cloturer_temperature(db, reglages, excursion, ts, temperature)
            etat.excursion_id = None
            excursion = None
        if classe == "vigilance" and etat.etat in ("normal", "inconnu"):
            envoyees += notifier(db, reglages, niveaux=[1], type_="vigilance", excursion=None, test=test, frigo=frigo,
                                 titre=f"VIGILANCE {frigo.nom} : {temperature_texte(temperature)}",
                                 message=f"Proche de la limite à {a_quelle_heure} (pré-alerte sous "
                                         f"{temperature_texte(frigo.vigilance_bas)} ou au-dessus de "
                                         f"{temperature_texte(frigo.vigilance_haut)}). Pas encore hors plage.")
        etat.compteur = 0
        etat.dernier_normal_ts = ts
        etat.etat = classe
    else:
        etat.compteur += 1
        if excursion is None:
            excursion = _ouvrir(db, type_="temperature", frigo=frigo, sonde=sonde,
                                debut=etat.dernier_normal_ts or ts, test=test)
            etat.excursion_id = excursion.id
            excursion.niveau_max = 1
            envoyees += notifier(db, reglages, niveaux=[1], type_="alerte", excursion=excursion, test=test,
                                 titre=f"ALERTE {frigo.nom} : {temperature_texte(temperature)}",
                                 message=f"Hors plage ({temperature_texte(frigo.t_min)} à "
                                         f"{temperature_texte(frigo.t_max)}) à {a_quelle_heure}. Relevé 1. "
                                         f"Niveau N1. Faites l'ACK pour arrêter les rappels.")
        elif excursion.premier_ack_le is None:
            duree = duree_lisible(ts - excursion.debut)
            envoyees += notifier(db, reglages, niveaux=range(1, excursion.niveau_max + 1), type_="rappel",
                                 excursion=excursion, test=test,
                                 titre=f"RAPPEL {frigo.nom} : {temperature_texte(temperature)}",
                                 message=f"Toujours hors plage depuis {duree} (relevé {etat.compteur}, "
                                         f"{a_quelle_heure}). Personne n'a encore fait l'ACK.")
            for niveau, seuil in ((2, params["seuil_n2"]), (3, params["seuil_n3"])):
                if etat.compteur >= seuil and excursion.niveau_max < niveau:
                    excursion.niveau_max = niveau
                    envoyees += notifier(db, reglages, niveaux=[niveau], type_="alerte", excursion=excursion,
                                         test=test,
                                         titre=f"ALERTE N{niveau} {frigo.nom} : {temperature_texte(temperature)}",
                                         message=f"Hors plage depuis {duree} (relevé {etat.compteur}) et "
                                                 f"personne n'a fait l'ACK : vous êtes prévenu en niveau "
                                                 f"N{niveau}.")
            if excursion.niveau_max >= 3:
                ticket = _ticket(db, excursion)
                if ticket and ticket.priorite == "normale":
                    ticket.priorite = "haute"
        excursion.compteur_max = max(excursion.compteur_max, etat.compteur)
        excursion.t_min_obs = temperature if excursion.t_min_obs is None else min(excursion.t_min_obs, temperature)
        excursion.t_max_obs = temperature if excursion.t_max_obs is None else max(excursion.t_max_obs, temperature)
        excursion.derniere_mesure_ts = ts
        envoyees += verifier_durees(db, reglages, excursion, ts, params)
        etat.etat = "hors_plage"

    etat.dernier_ts_traite = ts
    etat.derniere_temperature, etat.derniere_humidite = temperature, humidite
    return Resultat(etat=classe, compteur=etat.compteur, niveau=excursion.niveau_max if excursion else 0,
                    excursion_id=excursion.id if excursion else None, notifications=envoyees)


def acquitter(db: Session, reglages: Reglages, excursion: Excursion, utilisateur: Utilisateur, canal: str,
              message: str | None = None, ip: str | None = None, quand: datetime | None = None) -> Acquittement:
    """ACK d'une personne. Le premier ACK de l'excursion arrête les rappels et l'escalade.

    Le message ne peut être écrit qu'une fois : les précisions suivantes vont dans les commentaires du ticket.
    `quand` : heure de l'appui sur le bouton quand l'ACK arrive par un relais (par défaut : maintenant).
    """
    quand = min(quand, maintenant()) if quand else maintenant()
    texte = (message or "").strip()[:2000]
    frigo = excursion.refrigerateur
    partage = False  # le message est-il déjà parti chez les autres avec l'information d'ACK ?
    ack = db.scalar(select(Acquittement).where(Acquittement.excursion_id == excursion.id,
                                               Acquittement.utilisateur_id == utilisateur.id))
    if ack is None:
        ack = Acquittement(excursion_id=excursion.id, utilisateur_id=utilisateur.id, canal=canal, ack_le=quand)
        db.add(ack)
        premier = excursion.premier_ack_le is None
        journaliser(db, "ack", f"excursion {excursion.id}", {"canal": canal, "premier": premier},
                    utilisateur=utilisateur, ip=ip, ts=quand)
        if premier:
            excursion.premier_ack_le, excursion.premier_ack_par = quand, utilisateur.id
            annuler_en_attente(db, excursion.id, ["alerte", "rappel", "muet"])
            ticket = _ticket(db, excursion)
            if ticket and ticket.statut == "ouvert":
                ticket.statut, ticket.maj_le = "acquitte", quand
            if excursion.niveau_max:
                info = f"{utilisateur.nom} a fait l'ACK à {heure_locale(quand, reglages.fuseau, '%H:%M')}."
                if texte:
                    info += f" Son message : « {texte[:300]} »"
                    partage = True
                notifier(db, reglages, niveaux=range(1, excursion.niveau_max + 1), type_="ack_info",
                         excursion=excursion, test=excursion.test, exclure={utilisateur.id},
                         titre=f"{frigo.nom} : alerte prise en compte", message=info)
        if not texte and canal != "telegram" and utilisateur.telegram_chat_id and reglages.telegram_jeton:
            # « J'ai vu » sur ntfy : le bot Telegram demande le message, qu'on peut écrire de n'importe où
            creer_notifications(db, reglages, utilisateurs=[utilisateur], type_="demande_message",
                                excursion=excursion, test=excursion.test, seulement={"telegram"}, quand=quand,
                                titre=f"{frigo.nom}{' · ticket ' + ticket.numero if ticket else ''} : votre message",
                                message=f"ACK enregistré à {heure_locale(quand, reglages.fuseau, '%H:%M')}. Répondez "
                                        f"à ce message avec ce que vous avez constaté ou fait : il ira dans le ticket "
                                        f"et chez les autres personnes prévenues.")
    if texte and not ack.message:
        ack.message, ack.message_le = texte, quand
        journaliser(db, "ack_message", f"excursion {excursion.id}", {"message": ack.message},
                    utilisateur=utilisateur, ip=ip, ts=quand)
        if not partage and excursion.niveau_max:
            # Le message écrit après coup (page, tableau de bord, Telegram) arrive aussi chez les autres prévenus.
            notifier(db, reglages, niveaux=range(1, excursion.niveau_max + 1), type_="ack_info",
                     excursion=excursion, test=excursion.test, exclure={utilisateur.id},
                     titre=f"{frigo.nom} : message de {utilisateur.nom}", message=f"« {texte[:300]} »")
    db.flush()
    return ack


def fermer_silence(db: Session, reglages: Reglages, sonde: Sonde, quand: datetime) -> list[str]:
    """Le capteur envoie à nouveau : on clôt son excursion « capteur muet »."""
    ouverte = db.scalar(select(Excursion).where(Excursion.type == "muet", Excursion.sonde_id == sonde.id,
                                                Excursion.fin.is_(None)))
    if ouverte is None:
        return []
    ouverte.fin = quand
    duree = quand - ouverte.debut
    journaliser(db, "capteur_de_retour", f"excursion {ouverte.id}",
                {"sonde": sonde.device_id, "silence_min": int(duree.total_seconds() // 60)})
    return notifier(db, reglages, niveaux=range(1, max(ouverte.niveau_max, 1) + 1), type_="retour_capteur",
                    excursion=ouverte, test=ouverte.test, titre=f"Capteur de retour : {sonde.device_id}",
                    message=f"Mesures reçues à nouveau après {duree_lisible(duree)} de silence "
                            f"({sonde.refrigerateur.nom}).")
