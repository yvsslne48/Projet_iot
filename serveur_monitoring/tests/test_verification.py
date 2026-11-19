"""Vérification complète en un clic et test d'alarme avec les téléphones."""
import threading
import time
from datetime import timedelta

from sqlalchemy import select

from monitoring.modeles import Excursion, JournalAudit, Mesure, Notification, Ticket
from monitoring.notifications import EnvoiImpossible
from monitoring.relais_ntfy import traiter_ack_relaye
from monitoring.securite import creer_jeton_ack
from monitoring.temps import maintenant


def par_nom(reponse):
    return {c["nom"]: c for c in reponse["controles"]}


def test_verification_complete(plateforme, equipe):
    plateforme.serie([5.0, 5.2, 5.1, 5.3], maintenant() - timedelta(minutes=3), pas=timedelta(seconds=30))
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.post("/api/v1/admin/verification", headers=h)
    assert r.status_code == 200, r.text
    corps = r.json()
    c = par_nom(corps)
    assert c["Serveur"]["etat"] == "ok" and "UTC+00:00" in c["Serveur"]["detail"]
    assert c["Surveillance automatique"]["etat"] == "attention"  # tâches de fond coupées pendant les tests
    assert c["Capteur LAB1-FRIGO01-T1"]["etat"] == "ok" and "-65 dBm" in c["Capteur LAB1-FRIGO01-T1"]["detail"]
    assert c["Rythme des relevés (LAB1-FRIGO01-T1)"]["etat"] == "attention"  # 30 s : MODE_TEST
    assert c["Jeton du capteur LAB1-FRIGO01-T1"]["etat"] == "attention"
    assert c["Étalonnage LAB1-FRIGO01-T1"]["etat"] == "attention"
    assert c["Plage de FRIGO-01"]["etat"] == "ok" and c["État de FRIGO-01"]["etat"] == "ok"
    assert [c[f"Niveau N{n}"]["detail"] for n in (1, 2, 3)] == ["Technicien", "Superviseur", "Directeur"]
    assert c["Message de test à Technicien"]["etat"] == "attention"  # pas de boucle d'envoi pendant les tests
    assert c["Journal d'audit"]["etat"] == "ok"
    assert c["Rapport PDF de FRIGO-01"]["etat"] == "ok"
    assert c["Sauvegarde quotidienne"]["etat"] == "erreur"  # aucune copie : les tâches de fond ne tournent pas
    assert corps["resume"]["ok"] >= 8
    assert [m["nom"] for m in corps["equipe"]] == ["Technicien", "Superviseur", "Directeur"]
    n1 = corps["equipe"][0]
    assert n1["lien_ntfy"] == "ntfy://ntfy.sh/sujet-n1?display=Frigos%20-%20Technicien"
    assert n1["qr_svg"].startswith("<svg") and len(n1["qr_svg"]) < 20000
    with plateforme.db() as db:
        assert db.scalar(select(JournalAudit).where(JournalAudit.action == "verification")) is not None
    h1 = plateforme.connecter("technicien@labo.local")
    assert plateforme.client.post("/api/v1/admin/verification", headers=h1).status_code == 403


def test_verification_attend_la_file_d_envoi(plateforme, equipe):
    reglages = plateforme.app.state.reglages
    plateforme.app.state.reglages = reglages.avec(taches_de_fond=True)

    async def expediteur(n):
        if n.utilisateur_id == equipe["n3"]:
            raise EnvoiImpossible("ntfy a répondu 400 : sujet invalide")
        plateforme.envoyes.append((n.canal, n.titre, n.utilisateur_id))

    def boucle_d_envoi():
        time.sleep(0.6)
        plateforme.envoyer({"ntfy": expediteur})

    fil = threading.Thread(target=boucle_d_envoi)
    fil.start()
    debut = time.monotonic()
    r = plateforme.client.post("/api/v1/admin/verification", headers=plateforme.connecter("admin@labo.local"))
    fil.join()
    assert time.monotonic() - debut < 10
    c = par_nom(r.json())
    assert c["Message de test à Technicien"]["etat"] == "ok" and "accepté par ntfy" in c["Message de test à Technicien"]["detail"]
    assert c["Message de test à Directeur"]["etat"] == "erreur" and "sujet invalide" in c["Message de test à Directeur"]["detail"]
    assert ("ntfy", "Vérification du système", equipe["n1"]) in plateforme.envoyes


def test_test_alarme_complet(plateforme, equipe):
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.post("/api/v1/admin/verification/test-alarme", headers=h)
    assert r.status_code == 200, r.text
    suivi = r.json()
    eid = suivi["excursion_id"]
    assert suivi["niveau_max"] == 3 and suivi["en_cours"] is True and suivi["ack"] is None
    alertes = {(e["utilisateur"], e["type"]) for e in suivi["envois"]}
    assert {("Technicien", "alerte"), ("Superviseur", "alerte"), ("Directeur", "alerte")} <= alertes
    assert all(t.startswith("[TEST]") for *_, t in plateforme.notifications())
    assert plateforme.client.get("/api/v1/tableau", headers=h).json()["alarme"] is False

    # le superviseur appuie sur « J'ai vu » : l'ACK arrive par le relais ntfy
    reglages, cle = plateforme.app.state.reglages, plateforme.app.state.cle
    with plateforme.db() as db, db.begin():
        jeton = creer_jeton_ack(cle, eid, equipe["n2"], maintenant() + timedelta(days=7))
        assert traiter_ack_relaye(db, reglages, cle, jeton, maintenant()).startswith("ACK enregistré")
    suivi = plateforme.client.get(f"/api/v1/admin/verification/test-alarme/{eid}", headers=h).json()
    assert suivi["ack"]["par"] == "Superviseur" and suivi["ack"]["canal"] == "ntfy" and suivi["ack"]["delai_s"] >= 0

    fin = plateforme.client.post(f"/api/v1/admin/verification/test-alarme/{eid}/terminer", headers=h).json()
    assert fin["reussi"] is True and fin["en_cours"] is False
    with plateforme.db() as db:  # relevés simulés datés jusqu'à maintenant, jamais dans le futur
        dates = db.scalars(select(Mesure.ts_mesure).where(Mesure.source == "simulee")).all()
        assert len(dates) == 9 and max(dates) <= maintenant() + timedelta(seconds=5)
        assert max(dates) - min(dates) < timedelta(minutes=10)
    assert any(e["type"] == "retour_normal" for e in fin["envois"])
    with plateforme.db() as db:
        ticket = db.scalar(select(Ticket).where(Ticket.excursion_id == eid))
        assert ticket.statut == "cloture" and ticket.test is True and ticket.impact_reactifs == "aucun"
        entree = db.scalar(select(JournalAudit).where(JournalAudit.action == "test_alarme"))
        assert '"reussi": true' in entree.details and '"ack_par": "Superviseur"' in entree.details

    # un deuxième test repart de zéro ; un test sans ACK est noté « non réussi »
    eid2 = plateforme.client.post("/api/v1/admin/verification/test-alarme", headers=h).json()["excursion_id"]
    assert eid2 != eid
    fin2 = plateforme.client.post(f"/api/v1/admin/verification/test-alarme/{eid2}/terminer", headers=h).json()
    assert fin2["reussi"] is False


def test_test_alarme_refuse_une_vraie_excursion(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    with plateforme.db() as db:
        vraie = db.scalar(select(Excursion.id).where(Excursion.test.is_(False)))
    h = plateforme.connecter("admin@labo.local")
    assert plateforme.client.get(f"/api/v1/admin/verification/test-alarme/{vraie}", headers=h).status_code == 404
    assert plateforme.client.post(f"/api/v1/admin/verification/test-alarme/{vraie}/terminer",
                                  headers=h).status_code == 404


def test_test_alarme_interrompu_puis_relance(plateforme, equipe):
    h = plateforme.connecter("admin@labo.local")
    premier = plateforme.client.post("/api/v1/admin/verification/test-alarme", headers=h).json()["excursion_id"]
    avant = len(plateforme.notifications())
    second = plateforme.client.post("/api/v1/admin/verification/test-alarme", headers=h).json()["excursion_id"]
    assert second != premier
    with plateforme.db() as db:
        ancien = db.get(Excursion, premier)
        assert ancien.fin is not None and ancien.ticket.statut == "cloture"
        assert "interrompu" in ancien.ticket.cause
    nouveaux = plateforme.notifications()[avant:]
    assert not any(n[0] == "retour_normal" for n in nouveaux)  # pas de « retour à la normale » pour l'ancien test


def test_refus_429_de_ntfy_garde_sa_cause_et_apparait_dans_la_verification(plateforme, equipe):
    """Cas vu en essai : deux rappels absents du téléphone. La cause doit rester visible."""
    t0 = maintenant() - timedelta(minutes=10)
    pas = timedelta(seconds=30)
    plateforme.serie([5.0, 32.3], t0, pas=pas)
    plateforme.envoyer()  # l'alerte part

    async def ntfy_refuse(n):
        raise RuntimeError("ntfy a répondu 429 : limit reached: too many requests")

    plateforme.mesure(48.7, t0 + 2 * pas, 3)  # rappel : refusé par ntfy, reste en attente d'un nouvel essai
    plateforme.envoyer({"ntfy": ntfy_refuse})
    plateforme.mesure(55.0, t0 + 3 * pas, 4)  # le rappel suivant remplace celui qui n'est pas parti
    with plateforme.db() as db:
        remplace = db.scalar(select(Notification).where(Notification.statut == "remplace"))
        assert remplace.erreur.startswith("RuntimeError: ntfy a répondu 429")
        assert remplace.erreur.endswith("puis remplacée par un message plus récent (rappel)")
    plateforme.envoyer()
    c = par_nom(plateforme.client.post("/api/v1/admin/verification",
                                       headers=plateforme.connecter("admin@labo.local")).json())
    envois = c["Envois des dernières 24 h"]
    assert envois["etat"] == "attention" and "refusé 1 envoi(s)" in envois["detail"]
    assert "sur 250 messages par jour" in envois["detail"]


def test_echec_definitif_signale_dans_la_verification(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(minutes=30))

    async def refus(n):
        raise EnvoiImpossible("ntfy a répondu 400 : sujet invalide")

    plateforme.envoyer({"ntfy": refus})
    c = par_nom(plateforme.client.post("/api/v1/admin/verification",
                                       headers=plateforme.connecter("admin@labo.local")).json())
    assert c["Envois des dernières 24 h"]["etat"] == "erreur"
    assert "sujet invalide" in c["Envois des dernières 24 h"]["detail"]
