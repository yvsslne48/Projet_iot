"""Rapports : PDF pour l'auditeur, CSV des mesures. Chaque génération est inscrite au journal avec son empreinte."""
from __future__ import annotations

import csv
import hashlib
import io
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from .. import statistiques
from ..audit import journaliser
from ..modeles import Refrigerateur, Utilisateur
from ..rapports_pdf import construire_pdf
from ..securite import adresse_client, session_db, utilisateur_courant
from ..temps import heure_locale, iso, lire_iso, maintenant

routeur = APIRouter(prefix="/api/v1/rapports", tags=["Rapports"])


def _contexte(db: Session, refrigerateur_id: int, debut: str | None, fin: str | None):
    frigo = db.get(Refrigerateur, refrigerateur_id)
    if frigo is None or frigo.virtuel:
        raise HTTPException(404, "Réfrigérateur introuvable (les rapports excluent le réfrigérateur de test).")
    try:
        fin_dt = lire_iso(fin) if fin else maintenant().replace(microsecond=0)
        debut_dt = lire_iso(debut) if debut else fin_dt - timedelta(days=30)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if debut_dt >= fin_dt:
        raise HTTPException(400, "Le début doit précéder la fin.")
    return frigo, debut_dt, fin_dt


@routeur.get("/audit.pdf", summary="Rapport d'audit PDF d'un réfrigérateur (30 derniers jours par défaut)",
             response_class=Response)
def rapport_pdf(refrigerateur_id: int, request: Request, debut: str | None = None, fin: str | None = None,
                u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    frigo, debut_dt, fin_dt = _contexte(db, refrigerateur_id, debut, fin)
    reglages = request.app.state.reglages
    quand = maintenant()
    reference = f"R{quand.strftime('%Y%m%d-%H%M%S')}-{frigo.id}"
    contenu = construire_pdf(db, reglages, frigo, debut_dt, fin_dt, u.nom, quand, reference)
    empreinte = hashlib.sha256(contenu).hexdigest()
    journaliser(db, "rapport_genere", reference,
                {"refrigerateur": frigo.nom, "debut": iso(debut_dt), "fin": iso(fin_dt), "sha256": empreinte,
                 "octets": len(contenu)}, utilisateur=u, ip=adresse_client(request), ts=quand)
    db.commit()
    nom = f"rapport_{frigo.nom}_{heure_locale(debut_dt, reglages.fuseau, '%Y%m%d')}-" \
          f"{heure_locale(fin_dt, reglages.fuseau, '%Y%m%d')}.pdf"
    return Response(contenu, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{nom}"', "X-Empreinte-SHA256": empreinte,
                             "X-Reference": reference})


@routeur.get("/mesures.csv", summary="Export CSV des mesures (séparateur ;, s'ouvre dans Excel)",
             response_class=Response)
def export_csv(refrigerateur_id: int, request: Request, debut: str | None = None, fin: str | None = None,
               u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    frigo, debut_dt, fin_dt = _contexte(db, refrigerateur_id, debut, fin)
    fuseau = request.app.state.reglages.fuseau
    tampon = io.StringIO()
    ecrivain = csv.writer(tampon, delimiter=";", lineterminator="\r\n")
    ecrivain.writerow(["heure_utc", "heure_locale", "temperature_c", "humidite_pct", "etat", "source", "differee",
                       "hors_ordre", "seq", "rssi_dbm", "fw", "commentaire"])

    def nombre(v):
        return "" if v is None else f"{v}".replace(".", ",")

    mesures = statistiques.mesures_officielles(db, frigo, debut_dt, fin_dt)
    for m in mesures:
        ecrivain.writerow([iso(m.ts_mesure), heure_locale(m.ts_mesure, fuseau, "%d/%m/%Y %H:%M:%S"),
                           nombre(m.temperature_c), nombre(m.humidite_pct), m.etat, m.source,
                           "oui" if m.differee else "non", "oui" if m.hors_ordre else "non", m.seq,
                           "" if m.rssi_dbm is None else m.rssi_dbm, m.fw or "", m.commentaire])
    contenu = ("﻿" + tampon.getvalue()).encode("utf-8")
    journaliser(db, "export_csv", frigo.nom, {"debut": iso(debut_dt), "fin": iso(fin_dt), "lignes": len(mesures),
                                             "sha256": hashlib.sha256(contenu).hexdigest()},
                utilisateur=u, ip=adresse_client(request))
    db.commit()
    return Response(contenu, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="mesures_{frigo.nom}.csv"'})
