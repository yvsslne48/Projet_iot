"""ACK : depuis l'application (connecté) ou depuis un lien signé reçu par ntfy ou e-mail."""
from __future__ import annotations

import html

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..modeles import Acquittement, Excursion, Utilisateur
from ..moteur import acquitter
from ..securite import adresse_client, exiger_operateur, lire_jeton_ack, peut_acquitter, session_db
from ..temps import duree_lisible, heure_locale, maintenant, temperature_texte
from ..vues import excursion_vers_dict

routeur = APIRouter(tags=["ACK"])


class CorpsAck(BaseModel):
    message: str = Field("", max_length=2000, description="Ce que vous avez constaté ou fait")


def _reponse(db: Session, excursion: Excursion, ack: Acquittement) -> dict:
    return {"statut": "acquitte", "ack_le": ack.ack_le.strftime("%Y-%m-%dT%H:%M:%SZ"), "message": ack.message,
            "excursion": excursion_vers_dict(db, excursion)}


@routeur.post("/api/v1/excursions/{excursion_id}/ack", summary="ACK depuis l'application (message obligatoire)")
def ack_application(excursion_id: int, corps: CorpsAck, request: Request,
                    u: Utilisateur = Depends(exiger_operateur), db: Session = Depends(session_db)):
    excursion = db.get(Excursion, excursion_id)
    if excursion is None:
        raise HTTPException(404, "Excursion introuvable.")
    if not corps.message.strip():
        raise HTTPException(400, "Le message est obligatoire : écrivez ce que vous avez constaté ou fait.")
    ack = acquitter(db, request.app.state.reglages, excursion, u, "application", corps.message,
                    adresse_client(request))
    db.commit()
    return _reponse(db, excursion, ack)


def _depuis_jeton(db: Session, request: Request, jeton: str) -> tuple[Excursion, Utilisateur]:
    lu = lire_jeton_ack(request.app.state.cle, jeton, maintenant())
    if lu is None:
        raise HTTPException(403, "Lien invalide ou expiré (les liens d'ACK sont valables 7 jours).")
    excursion, u = db.get(Excursion, lu[0]), db.get(Utilisateur, lu[1])
    if excursion is None or u is None or not u.est_valide(maintenant()) or not peut_acquitter(u):
        raise HTTPException(403, "Ce lien n'est plus valable.")
    return excursion, u


@routeur.post("/api/v1/ack/{jeton}", summary="ACK depuis un lien signé (bouton « J'ai vu » de ntfy, page web)")
def ack_par_lien(jeton: str, request: Request, corps: CorpsAck | None = Body(None),
                 db: Session = Depends(session_db)):
    excursion, u = _depuis_jeton(db, request, jeton)
    agent = request.headers.get("user-agent", "").lower()
    canal = "page web" if corps is not None else ("ntfy" if "ntfy" in agent or "okhttp" in agent else "lien")
    ack = acquitter(db, request.app.state.reglages, excursion, u, canal, corps.message if corps else None,
                    adresse_client(request))
    db.commit()
    return _reponse(db, excursion, ack)


PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ACK — {frigo}</title>
<style>
:root{{--fond:#f6f7f9;--carte:#fff;--texte:#1d2330;--doux:#5c6475;--bord:#d9dde5;--rouge:#c62828;--vert:#1b7f3b;--accent:#1f5fbf}}
@media (prefers-color-scheme: dark){{:root{{--fond:#12151b;--carte:#1b1f27;--texte:#e8eaf0;--doux:#a3aab8;--bord:#2c323d;--rouge:#ef5350;--vert:#4caf6a;--accent:#6ea2ff}}}}
body{{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--fond);color:var(--texte)}}
main{{max-width:520px;margin:0 auto;padding:20px 16px}}
.carte{{background:var(--carte);border:1px solid var(--bord);border-radius:12px;padding:18px}}
h1{{font-size:20px;margin:0 0 4px}} .doux{{color:var(--doux);font-size:14px}}
.etat{{font-weight:700;color:{couleur}}} dl{{display:grid;grid-template-columns:auto 1fr;gap:6px 14px;margin:16px 0}}
dt{{color:var(--doux)}} dd{{margin:0}} textarea{{width:100%;box-sizing:border-box;min-height:110px;font:inherit;
padding:10px;border-radius:8px;border:1px solid var(--bord);background:var(--fond);color:var(--texte)}}
button{{margin-top:12px;width:100%;padding:12px;font:inherit;font-weight:700;border:0;border-radius:8px;
background:var(--accent);color:#fff;cursor:pointer}} button:disabled{{opacity:.6}}
.ok{{color:var(--vert);font-weight:700}} .erreur{{color:var(--rouge)}}
</style></head><body><main><div class="carte">
<h1>{frigo}</h1><div class="doux">{type_texte} · {statut}</div>
<dl><dt>Depuis</dt><dd>{debut}</dd><dt>Durée</dt><dd>{duree}</dd><dt>Extrême</dt><dd>{extreme}</dd>
<dt>Premier ACK</dt><dd>{premier}</dd><dt>Ticket</dt><dd>{ticket}</dd></dl>
<p class="doux">Connecté par lien personnel : <b>{nom}</b></p>
{zone}
</div></main>
<script>
const formulaire = document.getElementById("formulaire");
if (formulaire) formulaire.addEventListener("submit", async (evt) => {{
  evt.preventDefault();
  const bouton = formulaire.querySelector("button"), retour = document.getElementById("retour");
  const message = document.getElementById("message").value.trim();
  if (!message) {{ retour.className = "erreur"; retour.textContent = "Écrivez ce que vous avez constaté ou fait."; return; }}
  bouton.disabled = true;
  try {{
    const r = await fetch(location.pathname.replace("/ack/", "/api/v1/ack/"), {{method: "POST",
      headers: {{"Content-Type": "application/json"}}, body: JSON.stringify({{message}})}});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || ("Erreur " + r.status));
    formulaire.outerHTML = '<p class="ok">ACK et message enregistrés. Merci.</p>';
  }} catch (e) {{ retour.className = "erreur"; retour.textContent = e.message; bouton.disabled = false; }}
}});
</script></body></html>"""


@routeur.get("/ack/{jeton}", response_class=HTMLResponse, include_in_schema=False)
def page_ack(jeton: str, request: Request, db: Session = Depends(session_db)):
    try:
        excursion, u = _depuis_jeton(db, request, jeton)
    except HTTPException as e:
        return HTMLResponse(f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
                            f"<p style='font-family:system-ui;padding:20px'>{html.escape(e.detail)}</p>", e.status_code)
    fuseau = request.app.state.reglages.fuseau
    quand = maintenant()
    frigo = excursion.refrigerateur
    fin = excursion.fin or (excursion.derniere_mesure_ts if excursion.test else quand)
    if excursion.type == "temperature":
        extreme_txt = temperature_texte(excursion.extreme())
    else:
        extreme_txt = "—"
    noms = {a.utilisateur_id: a.utilisateur.nom for a in excursion.acquittements}
    premier = (f"{noms.get(excursion.premier_ack_par, '?')} à {heure_locale(excursion.premier_ack_le, fuseau)}"
               if excursion.premier_ack_le else "personne pour l'instant")
    mien = next((a for a in excursion.acquittements if a.utilisateur_id == u.id), None)
    if mien and mien.message:
        zone = (f"<p class='ok'>Votre ACK : {heure_locale(mien.ack_le, fuseau)}</p>"
                f"<p><b>Votre message :</b> {html.escape(mien.message)}</p>"
                "<p class='doux'>Pour ajouter une précision, utilisez les commentaires du ticket.</p>")
    else:
        deja = f"<p class='ok'>Votre ACK : {heure_locale(mien.ack_le, fuseau)}. Il manque votre message.</p>" if mien else ""
        zone = (f"{deja}<form id='formulaire'><label for='message'><b>Votre message</b> (obligatoire)</label>"
                "<textarea id='message' maxlength='2000' placeholder='Ex. : porte mal fermée, refermée à 14 h 10'>"
                f"</textarea><button type='submit'>{'Enregistrer le message' if mien else 'Faire l’ACK'}</button>"
                "<p id='retour'></p></form>")
    contenu = PAGE.format(
        frigo=html.escape(frigo.nom), couleur="var(--rouge)" if excursion.fin is None else "var(--vert)",
        type_texte="Excursion de température" if excursion.type == "temperature" else "Capteur muet",
        statut="<span class='etat'>en cours</span>" if excursion.fin is None else "<span class='etat'>terminée</span>",
        debut=heure_locale(excursion.debut, fuseau), duree=duree_lisible(fin - excursion.debut),
        extreme=extreme_txt, premier=html.escape(premier),
        ticket=html.escape(excursion.ticket.numero if excursion.ticket else "—"), nom=html.escape(u.nom), zone=zone)
    return HTMLResponse(contenu)
