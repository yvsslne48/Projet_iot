"""Vérification du système et test d'alarme, depuis le tableau de bord (administrateur)."""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..audit import journaliser
from ..modeles import Utilisateur
from ..securite import adresse_client, exiger_admin, session_db
from ..temps import iso, maintenant
from ..verification import (attendre_envois, controler, demarrer_test_alarme, envoyer_tests, equipe,
                            excursion_de_test, fiche_equipe, resultats_envois, suivi_test_alarme,
                            terminer_test_alarme)

routeur = APIRouter(prefix="/api/v1/admin/verification", tags=["Vérification"])


@routeur.post("", summary="Tout vérifier et envoyer un message de test à chaque personne de l'équipe")
def tout_verifier(request: Request, admin: Utilisateur = Depends(exiger_admin), db: Session = Depends(session_db)):
    etat_app, reglages = request.app.state, request.app.state.reglages
    quand = maintenant()
    avant, apres = controler(db, reglages, etat_app, quand)
    membres = equipe(db, quand)
    fiche = fiche_equipe(membres, reglages)
    ids = envoyer_tests(db, reglages, membres, quand)
    db.commit()
    lignes = attendre_envois(etat_app.fabrique_sessions, ids) if reglages.taches_de_fond and ids else None
    controles = avant + resultats_envois(membres, lignes) + apres
    resume = Counter(c["etat"] for c in controles)
    journaliser(db, "verification", None, {"ok": resume["ok"], "attention": resume["attention"],
                                           "erreur": resume["erreur"],
                                           "erreurs": [c["nom"] for c in controles if c["etat"] == "erreur"]},
                utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return {"heure": iso(quand), "resume": {"ok": resume["ok"], "attention": resume["attention"],
                                            "erreur": resume["erreur"]},
            "controles": controles, "equipe": fiche}


@routeur.post("/test-alarme", summary="Lancer un test d'alarme [TEST] vers les vrais téléphones (N1 → N2 → N3)")
def lancer_test_alarme(request: Request, admin: Utilisateur = Depends(exiger_admin),
                       db: Session = Depends(session_db)):
    e = demarrer_test_alarme(db, request.app.state.reglages, admin)
    journaliser(db, "test_alarme_lance", f"excursion {e.id}", {"ticket": e.ticket.numero if e.ticket else None},
                utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return suivi_test_alarme(db, e)


def _test(db: Session, excursion_id: int):
    e = excursion_de_test(db, excursion_id)
    if e is None:
        raise HTTPException(404, "Test d'alarme introuvable.")
    return e


@routeur.get("/test-alarme/{excursion_id}", summary="Suivre le test d'alarme (envois, ACK reçu ?)")
def suivre_test_alarme(excursion_id: int, admin: Utilisateur = Depends(exiger_admin),
                       db: Session = Depends(session_db)):
    return suivi_test_alarme(db, _test(db, excursion_id))


@routeur.post("/test-alarme/{excursion_id}/terminer", summary="Terminer le test d'alarme (résultat au journal)")
def finir_test_alarme(excursion_id: int, request: Request, admin: Utilisateur = Depends(exiger_admin),
                      db: Session = Depends(session_db)):
    e = _test(db, excursion_id)
    resultat = terminer_test_alarme(db, request.app.state.reglages, e, admin)
    envois = Counter(n["statut"] for n in resultat["envois"])
    journaliser(db, "test_alarme", f"excursion {e.id}",
                {"reussi": resultat["reussi"], "ticket": resultat["ticket"],
                 "ack_par": resultat["ack"]["par"] if resultat["ack"] else None,
                 "canal": resultat["ack"]["canal"] if resultat["ack"] else None,
                 "delai_s": resultat["ack"]["delai_s"] if resultat["ack"] else None, "envois": dict(envois)},
                utilisateur=admin, ip=adresse_client(request))
    db.commit()
    return resultat
