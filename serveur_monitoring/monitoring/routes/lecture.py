"""Consultation : tableau de bord, réfrigérateurs, mesures, statistiques, excursions, saisie manuelle."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import parametres, statistiques
from ..audit import journaliser
from ..modeles import Excursion, Mesure, Refrigerateur, Ticket, Utilisateur
from ..moteur import ingerer
from ..securite import adresse_client, exiger_operateur, peut_acquitter, peut_cloturer, session_db, utilisateur_courant
from ..temps import en_local, iso, lire_iso, maintenant
from ..vues import (excursion_vers_dict, historique_alertes, mesure_vers_dict, refrigerateur_vers_dict,
                    utilisateur_vers_dict)

routeur = APIRouter(prefix="/api/v1", tags=["Consultation"])


def _frigo(db: Session, frigo_id: int) -> Refrigerateur:
    frigo = db.get(Refrigerateur, frigo_id)
    if frigo is None:
        raise HTTPException(404, "Réfrigérateur introuvable.")
    return frigo


def _periode(debut: str | None, fin: str | None, defaut: timedelta) -> tuple[datetime, datetime]:
    try:
        fin_dt = lire_iso(fin) if fin else maintenant()
        debut_dt = lire_iso(debut) if debut else fin_dt - defaut
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if debut_dt >= fin_dt:
        raise HTTPException(400, "Le début doit précéder la fin.")
    return debut_dt, fin_dt


@routeur.get("/tableau", summary="Tout ce qu'affiche le tableau de bord, en une requête")
def tableau(request: Request, u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    quand = maintenant()
    fuseau = request.app.state.reglages.fuseau
    frigos = db.scalars(select(Refrigerateur).where(Refrigerateur.actif.is_(True))
                        .order_by(Refrigerateur.virtuel, Refrigerateur.nom)).all()
    vues = [refrigerateur_vers_dict(db, f, quand) for f in frigos]
    actives = [e for v in vues for e in v["excursions_en_cours"]]
    mesures = db.scalars(select(Mesure).order_by(Mesure.ts_reception.desc(), Mesure.id.desc()).limit(25)).all()
    tickets = db.scalars(select(Ticket).where(Ticket.statut != "cloture")
                         .order_by(Ticket.cree_le.desc()).limit(30)).all()
    noms = {f.id: f.nom for f in frigos}
    params = parametres.tous(db)
    return {
        "maintenant": iso(quand),
        # heure du serveur à la milliseconde : âges et durées en direct justes à la seconde près
        "horloge_ms": int(quand.replace(tzinfo=timezone.utc).timestamp() * 1000),
        # Rythme attendu du capteur : le tableau de bord signale une dernière valeur en retard ou trop ancienne.
        "rythme": {"intervalle_releve_min": params["intervalle_releve_min"],
                   "delai_muet_min": params["delai_muet_min"]},
        # Heure du laboratoire selon le serveur (le Maroc est à UTC+0 depuis le 20/09/2026) : le tableau de bord
        # l'utilise plutôt que le réglage de l'appareil, pour afficher les mêmes heures que les rapports.
        "fuseau": fuseau,
        "decalage_min": int(en_local(quand, fuseau).utcoffset().total_seconds() // 60),
        "utilisateur": {**utilisateur_vers_dict(u), "peut_acquitter": peut_acquitter(u),
                        "peut_cloturer": peut_cloturer(u)},
        # L'alarme sonne tant qu'une excursion réelle en cours n'a reçu aucun ACK.
        "alarme": any(e["en_cours"] and not e["premier_ack_le"] and not e["test"] for e in actives),
        "refrigerateurs": vues,
        "alertes": historique_alertes(db),
        "mesures": [{**mesure_vers_dict(m), "refrigerateur": noms.get(m.refrigerateur_id, "?")} for m in mesures],
        "tickets": [{"id": t.id, "numero": t.numero, "statut": t.statut, "priorite": t.priorite, "titre": t.titre,
                     "refrigerateur": t.refrigerateur.nom if t.refrigerateur else None, "test": t.test,
                     "cree_le": iso(t.cree_le)} for t in tickets],
    }


@routeur.get("/refrigerateurs", summary="Réfrigérateurs et leur état actuel")
def refrigerateurs(u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    quand = maintenant()
    return [refrigerateur_vers_dict(db, f, quand)
            for f in db.scalars(select(Refrigerateur).order_by(Refrigerateur.virtuel, Refrigerateur.nom))]


@routeur.get("/refrigerateurs/{frigo_id}/mesures", summary="Historique des mesures (24 h par défaut)")
def historique(frigo_id: int, debut: str | None = None, fin: str | None = None,
               simulees: bool = Query(False, description="Inclure les mesures simulées"),
               limite: int = Query(5000, ge=1, le=50000),
               u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    frigo = _frigo(db, frigo_id)
    debut_dt, fin_dt = _periode(debut, fin, timedelta(hours=24))
    requete = select(Mesure).where(Mesure.refrigerateur_id == frigo.id, Mesure.ts_mesure >= debut_dt,
                                   Mesure.ts_mesure < fin_dt)
    if not simulees and not frigo.virtuel:
        requete = requete.where(Mesure.source != "simulee")
    mesures = db.scalars(requete.order_by(Mesure.ts_mesure, Mesure.id).limit(limite)).all()
    return {"refrigerateur": frigo.nom, "debut": iso(debut_dt), "fin": iso(fin_dt),
            "mesures": [mesure_vers_dict(m) for m in mesures]}


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _reduire(points: list[tuple[int, float]], debut_ms: int, duree_ms: int, tranches: int) -> list[tuple[int, float]]:
    """Garde le minimum et le maximum de chaque tranche de temps : la courbe reste légère et les pics visibles."""
    if len(points) <= 2 * tranches:
        return points
    groupes: dict[int, list] = {}
    for p in points:
        groupes.setdefault((p[0] - debut_ms) * tranches // duree_ms, []).append(p)
    reduits = []
    for groupe in groupes.values():
        reduits += sorted({min(groupe, key=lambda p: p[1]), max(groupe, key=lambda p: p[1])})
    return reduits


@routeur.get("/refrigerateurs/{frigo_id}/courbes", summary="Courbes de température et d'humidité (tableau de bord)")
def courbes(frigo_id: int, heures: int = Query(24, ge=1, le=24 * 31),
            u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    frigo = _frigo(db, frigo_id)
    fin = maintenant()
    debut = fin - timedelta(hours=heures)
    requete = select(Mesure.ts_mesure, Mesure.temperature_c, Mesure.humidite_pct).where(
        Mesure.refrigerateur_id == frigo.id, Mesure.ts_mesure >= debut, Mesure.ts_mesure <= fin)
    if not frigo.virtuel:
        requete = requete.where(Mesure.source != "simulee")
    lignes = db.execute(requete.order_by(Mesure.ts_mesure, Mesure.id)).all()
    debut_ms, fin_ms = _ms(debut), _ms(fin)
    tranches = 600
    intervalle_ms = parametres.tous(db)["intervalle_releve_min"] * 60000
    # au-delà de cet écart entre deux relevés, la courbe s'interrompt : un trou de données reste visible
    trou_ms = 2 * intervalle_ms + 5 * 60000
    resultat = {"refrigerateur": frigo.nom, "debut_ms": debut_ms, "fin_ms": fin_ms, "t_min": frigo.t_min,
                "t_max": frigo.t_max, "nb_mesures": len(lignes)}
    for cle, i in (("temperature", 1), ("humidite", 2)):
        points = [(_ms(ligne[0]), ligne[i]) for ligne in lignes if ligne[i] is not None]
        valeurs = [v for _, v in points]
        reduits = _reduire(points, debut_ms, max(fin_ms - debut_ms, 1), tranches)
        resultat[cle] = {
            "points": [list(p) for p in reduits],
            "min": min(valeurs) if valeurs else None, "max": max(valeurs) if valeurs else None,
            "moyenne": round(sum(valeurs) / len(valeurs), 2) if valeurs else None,
            "trou_ms": max(trou_ms, 2 * (fin_ms - debut_ms) // tranches) if len(reduits) < len(points) else trou_ms,
        }
    return resultat


@routeur.get("/refrigerateurs/{frigo_id}/statistiques", summary="Min, max, moyenne, % dans la plage, complétude")
def stats(frigo_id: int, debut: str | None = None, fin: str | None = None,
          u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    frigo = _frigo(db, frigo_id)
    debut_dt, fin_dt = _periode(debut, fin, timedelta(hours=24))
    s = statistiques.calculer(db, frigo, debut_dt, fin_dt)
    return {**{k: v for k, v in s.items() if k not in ("mesures", "excursions", "trous", "debut", "fin")},
            "refrigerateur": frigo.nom, "debut": iso(debut_dt), "fin": iso(fin_dt),
            "trous": [{"debut": iso(t["debut"]), "fin": iso(t["fin"]), "duree_min": t["duree_min"]} for t in s["trous"]]}


@routeur.get("/incidents", summary="Archives des incidents : alertes réelles, en cours d'abord puis les plus récentes")
def incidents(refrigerateur_id: int | None = None, limite: int = Query(500, ge=1, le=5000),
              u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    total = db.scalar(select(func.count(Excursion.id)).where(
        Excursion.test.is_(False),
        *([Excursion.refrigerateur_id == refrigerateur_id] if refrigerateur_id is not None else [])))
    return {"total": total, "incidents": historique_alertes(db, limite, refrigerateur_id)}


@routeur.get("/excursions", summary="Excursions (en cours, terminées) et capteurs muets")
def excursions(en_cours: bool | None = None, refrigerateur_id: int | None = None, tests: bool = False,
               limite: int = Query(100, ge=1, le=1000),
               u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    requete = select(Excursion)
    if en_cours is not None:
        requete = requete.where(Excursion.fin.is_(None) if en_cours else Excursion.fin.is_not(None))
    if refrigerateur_id is not None:
        requete = requete.where(Excursion.refrigerateur_id == refrigerateur_id)
    if not tests:
        requete = requete.where(Excursion.test.is_(False))
    quand = maintenant()
    return [excursion_vers_dict(db, e, quand)
            for e in db.scalars(requete.order_by(Excursion.debut.desc()).limit(limite))]


@routeur.get("/excursions/{excursion_id}", summary="Détail d'une excursion, avec ses ACK et ses notifications")
def excursion(excursion_id: int, u: Utilisateur = Depends(utilisateur_courant), db: Session = Depends(session_db)):
    e = db.get(Excursion, excursion_id)
    if e is None:
        raise HTTPException(404, "Excursion introuvable.")
    from ..modeles import Notification
    notifications = db.scalars(select(Notification).where(Notification.excursion_id == e.id)
                               .order_by(Notification.id)).all()
    return {**excursion_vers_dict(db, e),
            "notifications": [{"id": n.id, "type": n.type, "canal": n.canal, "utilisateur_id": n.utilisateur_id,
                               "niveau": n.niveau, "titre": n.titre, "statut": n.statut,
                               "tentatives": n.tentatives, "cree_le": iso(n.cree_le), "envoye_le": iso(n.envoye_le),
                               "erreur": n.erreur} for n in notifications]}


class MesureManuelle(BaseModel):
    temperature_c: float = Field(ge=-50, le=100)
    ts: str | None = Field(None, description="Heure de la lecture (ISO 8601) ; maintenant si absente")
    commentaire: str = Field("", max_length=500, description="Ex. : thermomètre de secours, capteur en panne")


@routeur.post("/refrigerateurs/{frigo_id}/mesures-manuelles",
              summary="Mode dégradé : saisir un relevé lu sur un thermomètre de secours")
def mesure_manuelle(frigo_id: int, corps: MesureManuelle, request: Request,
                    u: Utilisateur = Depends(exiger_operateur), db: Session = Depends(session_db)):
    frigo = _frigo(db, frigo_id)
    if frigo.virtuel:
        raise HTTPException(400, "Utilisez la simulation pour le réfrigérateur de test.")
    quand = maintenant()
    try:
        ts = lire_iso(corps.ts) if corps.ts else quand
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if ts > quand + timedelta(minutes=5):
        raise HTTPException(400, "L'heure de la lecture est dans le futur.")
    resultat = ingerer(db, request.app.state.reglages, frigo=frigo, sonde=None, seq=0, ts=ts,
                       temperature=corps.temperature_c, humidite=None, ts_reception=quand, source="manuelle",
                       commentaire=corps.commentaire.strip(), saisie_par=u)
    journaliser(db, "mesure_manuelle", f"refrigerateur {frigo.nom}",
                {"temperature_c": corps.temperature_c, "ts": iso(ts), "commentaire": corps.commentaire.strip()},
                utilisateur=u, ip=adresse_client(request))
    db.commit()
    return {"statut": "enregistree", "etat": resultat.etat, "compteur": resultat.compteur,
            "hors_ordre": resultat.hors_ordre}
