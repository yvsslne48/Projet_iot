"""Mise en forme des objets pour l'API (JSON, heures en UTC au format ISO 8601)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .modeles import (EtatRefrigerateur, Excursion, Mesure, Refrigerateur, Sonde, Ticket, TicketCommentaire,
                      Utilisateur)
from .temps import iso, maintenant


def mesure_vers_dict(m: Mesure) -> dict:
    return {"id": m.id, "sonde_id": m.sonde_id, "refrigerateur_id": m.refrigerateur_id, "seq": m.seq,
            "ts": iso(m.ts_mesure), "ts_reception": iso(m.ts_reception), "temperature_c": m.temperature_c,
            "humidity_pct": m.humidite_pct, "rssi_dbm": m.rssi_dbm, "fw": m.fw, "source": m.source,
            "etat": m.etat, "differee": m.differee, "hors_ordre": m.hors_ordre, "commentaire": m.commentaire}


def _noms(db: Session, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    return {u.id: u.nom for u in db.scalars(select(Utilisateur).where(Utilisateur.id.in_(ids)))}


def excursion_vers_dict(db: Session, e: Excursion, quand: datetime | None = None) -> dict:
    quand = quand or maintenant()
    fin_calcul = e.fin or (e.derniere_mesure_ts if e.test else quand) or quand
    noms = _noms(db, {a.utilisateur_id for a in e.acquittements} | ({e.premier_ack_par} if e.premier_ack_par else set()))
    return {
        "id": e.id, "type": e.type, "refrigerateur_id": e.refrigerateur_id, "refrigerateur": e.refrigerateur.nom,
        "sonde": e.sonde.device_id if e.sonde else None, "en_cours": e.fin is None,
        "debut": iso(e.debut), "fin": iso(e.fin), "duree_min": max(0, int((fin_calcul - e.debut).total_seconds() // 60)),
        "t_min_obs": e.t_min_obs, "t_max_obs": e.t_max_obs, "extreme": e.extreme(), "compteur_max": e.compteur_max,
        "niveau_max": e.niveau_max, "premier_ack_le": iso(e.premier_ack_le),
        "premier_ack_par": noms.get(e.premier_ack_par) if e.premier_ack_par else None,
        "alerte_8h_le": iso(e.alerte_8h_le), "critique_le": iso(e.critique_le), "test": e.test,
        "ticket": e.ticket.numero if e.ticket else None, "ticket_id": e.ticket.id if e.ticket else None,
        "acquittements": [{"utilisateur_id": a.utilisateur_id, "utilisateur": noms.get(a.utilisateur_id),
                           "canal": a.canal, "ack_le": iso(a.ack_le), "message": a.message,
                           "message_le": iso(a.message_le)} for a in e.acquittements],
    }


def historique_alertes(db: Session, limite: int = 30, refrigerateur_id: int | None = None) -> list[dict]:
    """Alertes réelles (hors essais), en cours d'abord, puis les plus récentes : archives des incidents."""
    requete = select(Excursion).where(Excursion.test.is_(False))
    if refrigerateur_id is not None:
        requete = requete.where(Excursion.refrigerateur_id == refrigerateur_id)
    excursions = db.scalars(requete.order_by(Excursion.fin.is_(None).desc(), Excursion.debut.desc(),
                                             Excursion.id.desc()).limit(limite)).all()
    noms = _noms(db, {e.premier_ack_par for e in excursions if e.premier_ack_par})
    return [{"id": e.id, "type": e.type, "refrigerateur_id": e.refrigerateur_id, "refrigerateur": e.refrigerateur.nom,
             "debut": iso(e.debut),
             "fin": iso(e.fin), "compteur": e.compteur_max, "t_max": e.t_max_obs,
             "premier_ack_le": iso(e.premier_ack_le),
             "premier_ack_par": noms.get(e.premier_ack_par) if e.premier_ack_par else None,
             "critique": e.critique_le is not None, "ticket_id": e.ticket.id if e.ticket else None,
             "ticket": e.ticket.numero if e.ticket else None,
             "ticket_statut": e.ticket.statut if e.ticket else None} for e in excursions]


def ticket_vers_dict(db: Session, t: Ticket) -> dict:
    commentaires = db.scalars(select(TicketCommentaire).where(TicketCommentaire.ticket_id == t.id)
                              .order_by(TicketCommentaire.cree_le, TicketCommentaire.id)).all()
    noms = _noms(db, {t.cloture_par} if t.cloture_par else set())
    return {
        "id": t.id, "numero": t.numero, "type": t.type, "statut": t.statut, "priorite": t.priorite,
        "titre": t.titre, "description": t.description, "refrigerateur_id": t.refrigerateur_id,
        "refrigerateur": t.refrigerateur.nom if t.refrigerateur else None, "excursion_id": t.excursion_id,
        "cause": t.cause, "actions_immediates": t.actions_immediates, "impact_reactifs": t.impact_reactifs,
        "lots": t.lots, "action_corrective": t.action_corrective, "responsable": t.responsable,
        "echeance": iso(t.echeance), "cree_le": iso(t.cree_le), "maj_le": iso(t.maj_le),
        "resolu_le": iso(t.resolu_le), "cloture_le": iso(t.cloture_le),
        "cloture_par": noms.get(t.cloture_par) if t.cloture_par else None, "test": t.test,
        "commentaires": [{"auteur": c.auteur, "texte": c.texte, "cree_le": iso(c.cree_le)} for c in commentaires],
    }


def sonde_vers_dict(s: Sonde, quand: datetime | None = None) -> dict:
    quand = quand or maintenant()
    silence = int((quand - s.derniere_reception).total_seconds() // 60) if s.derniere_reception else None
    return {"id": s.id, "device_id": s.device_id, "refrigerateur_id": s.refrigerateur_id, "modele": s.modele,
            "certificat": s.certificat, "date_etalonnage": iso(s.date_etalonnage),
            "echeance_etalonnage": iso(s.echeance_etalonnage), "actif": s.actif,
            "derniere_reception": iso(s.derniere_reception), "silence_min": silence,
            "dernier_rssi": s.dernier_rssi, "dernier_fw": s.dernier_fw, "dernier_seq": s.dernier_seq,
            "nb_rejetees": s.nb_rejetees, "a_un_jeton": bool(s.jeton_hash)}


def refrigerateur_vers_dict(db: Session, f: Refrigerateur, quand: datetime | None = None) -> dict:
    quand = quand or maintenant()
    etat = db.get(EtatRefrigerateur, f.id)
    en_cours = db.scalars(select(Excursion).where(Excursion.refrigerateur_id == f.id, Excursion.fin.is_(None))
                          .order_by(Excursion.id)).all()
    derniere = db.scalar(select(Mesure).where(Mesure.refrigerateur_id == f.id)
                         .order_by(Mesure.ts_mesure.desc(), Mesure.id.desc()).limit(1))
    return {
        "id": f.id, "nom": f.nom, "emplacement": f.emplacement, "site": f.site.nom if f.site else None,
        "t_min": f.t_min, "t_max": f.t_max, "vigilance_bas": f.vigilance_bas, "vigilance_haut": f.vigilance_haut,
        "virtuel": f.virtuel, "actif": f.actif,
        "etat": etat.etat if etat else "inconnu", "compteur": etat.compteur if etat else 0,
        "derniere_temperature": etat.derniere_temperature if etat else None,
        "derniere_humidite": etat.derniere_humidite if etat else None,
        "derniere_mesure": mesure_vers_dict(derniere) if derniere else None,
        "sondes": [sonde_vers_dict(s, quand) for s in f.sondes],
        "excursions_en_cours": [excursion_vers_dict(db, e, quand) for e in en_cours],
    }


def utilisateur_vers_dict(u: Utilisateur) -> dict:
    return {"id": u.id, "nom": u.nom, "email": u.email, "telephone": u.telephone,
            "roles": [r for r in u.roles.split(",") if r], "niveau": u.niveau, "ntfy_sujet": u.ntfy_sujet,
            "telegram_relie": bool(u.telegram_chat_id), "alertes_email": u.alertes_email, "actif": u.actif,
            "whatsapp_numero": u.whatsapp_numero, "whatsapp_relie": bool(u.whatsapp_numero and u.whatsapp_cle),
            "appel_compte": u.appel_compte,
            "expire_le": iso(u.expire_le), "cree_le": iso(u.cree_le)}
