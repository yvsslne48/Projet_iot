"""Tickets d'incident (fiches de non-conformité) : ouvert → acquitté → en traitement → résolu → clôturé."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import journaliser
from ..modeles import Refrigerateur, Ticket, TicketCommentaire, Utilisateur
from ..securite import adresse_client, exiger_operateur, peut_cloturer, session_db, utilisateur_courant
from ..temps import lire_iso, maintenant
from ..vues import ticket_vers_dict

routeur = APIRouter(prefix="/api/v1/tickets", tags=["Tickets"])

STATUTS = ("ouvert", "acquitte", "en_traitement", "resolu", "cloture")
IMPACTS = ("a_evaluer", "aucun", "quarantaine", "destruction")
CHAMPS_MODIFIABLES = ("titre", "description", "cause", "actions_immediates", "impact_reactifs", "lots",
                      "action_corrective", "responsable", "echeance", "priorite")


def _ticket(db: Session, ticket_id: int) -> Ticket:
    t = db.get(Ticket, ticket_id)
    if t is None:
        raise HTTPException(404, "Ticket introuvable.")
    return t


@routeur.get("", summary="Liste des tickets")
def liste(statut: str | None = Query(None, description="ouvert, acquitte, en_traitement, resolu, cloture, ou actifs"),
          refrigerateur_id: int | None = None, tests: bool = False, limite: int = Query(200, ge=1, le=2000),
          u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    requete = select(Ticket)
    if statut == "actifs":
        requete = requete.where(Ticket.statut != "cloture")
    elif statut:
        requete = requete.where(Ticket.statut == statut)
    if refrigerateur_id is not None:
        requete = requete.where(Ticket.refrigerateur_id == refrigerateur_id)
    if not tests:
        requete = requete.where(Ticket.test.is_(False))
    return [ticket_vers_dict(db, t) for t in db.scalars(requete.order_by(Ticket.cree_le.desc()).limit(limite))]


@routeur.get("/{ticket_id}", summary="Détail d'un ticket")
def detail(ticket_id: int, u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    return ticket_vers_dict(db, _ticket(db, ticket_id))


class NouveauTicket(BaseModel):
    titre: str = Field(min_length=3, max_length=200)
    description: str = Field("", max_length=4000)
    refrigerateur_id: int | None = None
    priorite: Literal["normale", "haute", "critique"] = "normale"


@routeur.post("", status_code=201, summary="Ticket manuel (panne signalée, maintenance...)")
def creer(corps: NouveauTicket, request: Request, u: Utilisateur = Depends(exiger_operateur),
          db: Session = Depends(session_db)):
    if corps.refrigerateur_id is not None and db.get(Refrigerateur, corps.refrigerateur_id) is None:
        raise HTTPException(404, "Réfrigérateur introuvable.")
    quand = maintenant()
    t = Ticket(type="manuel", titre=corps.titre.strip(), description=corps.description.strip(),
               refrigerateur_id=corps.refrigerateur_id, priorite=corps.priorite, cree_le=quand, maj_le=quand)
    db.add(t)
    db.flush()
    t.numero = f"T{quand.year}-{t.id:04d}"
    journaliser(db, "ticket_cree", t.numero, {"titre": t.titre}, utilisateur=u, ip=adresse_client(request))
    db.commit()
    return ticket_vers_dict(db, t)


class ModifTicket(BaseModel):
    titre: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=4000)
    cause: str | None = Field(None, max_length=4000)
    actions_immediates: str | None = Field(None, max_length=4000)
    impact_reactifs: Literal["a_evaluer", "aucun", "quarantaine", "destruction"] | None = None
    lots: str | None = Field(None, max_length=2000)
    action_corrective: str | None = Field(None, max_length=4000)
    responsable: str | None = Field(None, max_length=128)
    echeance: str | None = Field(None, description="Date ISO 8601")
    priorite: Literal["normale", "haute", "critique"] | None = None


@routeur.patch("/{ticket_id}", summary="Renseigner un ticket (cause, impact sur les réactifs, action corrective...)")
def modifier(ticket_id: int, corps: ModifTicket, request: Request, u: Utilisateur = Depends(exiger_operateur),
             db: Session = Depends(session_db)):
    t = _ticket(db, ticket_id)
    if t.statut == "cloture":
        raise HTTPException(409, "Ticket clôturé : il n'est plus modifiable. Ajoutez un commentaire.")
    changements = {}
    for champ, valeur in corps.model_dump(exclude_unset=True).items():
        if valeur is None:
            continue
        if champ == "echeance":
            try:
                valeur = lire_iso(valeur)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        elif isinstance(valeur, str):
            valeur = valeur.strip()
        ancienne = getattr(t, champ)
        if ancienne != valeur:
            changements[champ] = {"avant": ancienne, "apres": valeur}
            setattr(t, champ, valeur)
    if changements:
        t.maj_le = maintenant()
        journaliser(db, "ticket_modifie", t.numero, changements, utilisateur=u, ip=adresse_client(request))
    db.commit()
    return ticket_vers_dict(db, t)


class ChangementStatut(BaseModel):
    statut: Literal["acquitte", "en_traitement", "resolu", "cloture"]


def _manques(t: Ticket, pour: str) -> list[str]:
    manques = []
    if not t.cause.strip():
        manques.append("cause")
    if t.impact_reactifs == "a_evaluer":
        manques.append("décision sur les réactifs (aucun impact, quarantaine ou destruction)")
    if pour == "cloture" and not t.action_corrective.strip():
        manques.append("action corrective")
    return manques


@routeur.post("/{ticket_id}/statut", summary="Faire avancer le ticket")
def changer_statut(ticket_id: int, corps: ChangementStatut, request: Request,
                   u: Utilisateur = Depends(exiger_operateur), db: Session = Depends(session_db)):
    t = _ticket(db, ticket_id)
    avant, apres = t.statut, corps.statut
    permis = {"ouvert": {"acquitte", "en_traitement"}, "acquitte": {"en_traitement"},
              "en_traitement": {"resolu"}, "resolu": {"en_traitement", "cloture"}, "cloture": set()}
    if apres not in permis[avant]:
        raise HTTPException(409, f"Passage de « {avant} » à « {apres} » impossible.")
    if apres in ("resolu", "cloture"):
        if t.excursion is not None and t.excursion.fin is None:
            raise HTTPException(409, "L'excursion est toujours en cours : attendez le retour à la normale.")
        manques = _manques(t, apres)
        if manques:
            raise HTTPException(409, "À renseigner d'abord : " + ", ".join(manques) + ".")
    if apres == "cloture" and not peut_cloturer(u):
        raise HTTPException(403, "La clôture est réservée à N2, N3 et à la qualité.")
    quand = maintenant()
    t.statut, t.maj_le = apres, quand
    if apres == "resolu":
        t.resolu_le = quand
    if apres == "cloture":
        t.cloture_le, t.cloture_par = quand, u.id
    journaliser(db, "ticket_statut", t.numero, {"avant": avant, "apres": apres}, utilisateur=u,
                ip=adresse_client(request))
    db.commit()
    return ticket_vers_dict(db, t)


class NouveauCommentaire(BaseModel):
    texte: str = Field(min_length=1, max_length=4000)


@routeur.post("/{ticket_id}/commentaires", status_code=201, summary="Ajouter un commentaire daté")
def commenter(ticket_id: int, corps: NouveauCommentaire, request: Request,
              u: Utilisateur = Depends(exiger_operateur), db: Session = Depends(session_db)):
    t = _ticket(db, ticket_id)
    quand = maintenant()
    db.add(TicketCommentaire(ticket_id=t.id, utilisateur_id=u.id, auteur=u.nom, texte=corps.texte.strip(),
                             cree_le=quand))
    t.maj_le = quand
    journaliser(db, "ticket_commentaire", t.numero, {"texte": corps.texte.strip()}, utilisateur=u,
                ip=adresse_client(request))
    db.commit()
    return ticket_vers_dict(db, t)
