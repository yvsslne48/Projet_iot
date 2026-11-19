"""ACK (application, lien signé, page web) et cycle de vie des tickets."""
from datetime import timedelta

from sqlalchemy import select

from monitoring.modeles import Acquittement, Excursion, Notification, Ticket
from monitoring.securite import creer_jeton_ack
from monitoring.temps import maintenant


def excursion_en_cours(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    with plateforme.db() as db:
        return db.scalar(select(Excursion.id))


def jeton(plateforme, excursion_id, uid, jours=7):
    return creer_jeton_ack(plateforme.app.state.cle, excursion_id, uid, maintenant() + timedelta(days=jours))


def test_ack_par_lien_ntfy_puis_message_par_la_page(plateforme, equipe):
    eid = excursion_en_cours(plateforme, equipe)
    j = jeton(plateforme, eid, equipe["n1"])
    r = plateforme.client.post(f"/api/v1/ack/{j}", headers={"User-Agent": "ntfy/1.25.2 (okhttp)"})
    assert r.status_code == 200 and r.json()["message"] is None
    page = plateforme.client.get(f"/ack/{j}")
    assert page.status_code == 200 and "FRIGO-01" in page.text and "Il manque votre message" in page.text
    r = plateforme.client.post(f"/api/v1/ack/{j}", json={"message": "Porte mal fermée, refermée"})
    assert r.status_code == 200 and r.json()["message"] == "Porte mal fermée, refermée"
    r = plateforme.client.post(f"/api/v1/ack/{j}", json={"message": "autre chose"})
    assert r.json()["message"] == "Porte mal fermée, refermée"  # le message n'est écrit qu'une fois
    with plateforme.db() as db:
        ack = db.scalar(select(Acquittement))
        assert ack.canal == "ntfy" and ack.message_le is not None
    assert "Votre message" in plateforme.client.get(f"/ack/{j}").text


def test_lien_falsifie_ou_expire(plateforme, equipe):
    eid = excursion_en_cours(plateforme, equipe)
    bon = jeton(plateforme, eid, equipe["n1"])
    falsifie = bon[:-2] + ("AA" if not bon.endswith("AA") else "BB")
    assert plateforme.client.post(f"/api/v1/ack/{falsifie}").status_code == 403
    expire = jeton(plateforme, eid, equipe["n1"], jours=-1)
    assert plateforme.client.post(f"/api/v1/ack/{expire}").status_code == 403
    assert plateforme.client.get(f"/ack/{expire}").status_code == 403
    assert plateforme.client.post("/api/v1/ack/nimportequoi").status_code == 403


def test_ack_application_message_obligatoire_et_droits(plateforme, equipe):
    eid = excursion_en_cours(plateforme, equipe)
    h = plateforme.connecter("technicien@labo.local")
    assert plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": " "}, headers=h).status_code == 400
    plateforme.creer_utilisateur("Auditeur", roles="auditeur")
    ha = plateforme.connecter("auditeur@labo.local")
    assert plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": "x"}, headers=ha).status_code == 403
    r = plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": "Vu"}, headers=h)
    assert r.status_code == 200 and r.json()["excursion"]["premier_ack_par"] == "Technicien"


def test_cycle_de_vie_du_ticket(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    with plateforme.db() as db:
        tid = db.scalar(select(Ticket.id))
    h1 = plateforme.connecter("technicien@labo.local")
    h2 = plateforme.connecter("superviseur@labo.local")
    url = f"/api/v1/tickets/{tid}"
    assert plateforme.client.post(f"{url}/statut", json={"statut": "en_traitement"}, headers=h1).status_code == 200
    r = plateforme.client.post(f"{url}/statut", json={"statut": "resolu"}, headers=h1)
    assert r.status_code == 409 and "toujours en cours" in r.json()["detail"]
    plateforme.mesure(5.0, maintenant() - timedelta(minutes=20), 3)  # retour à la normale
    r = plateforme.client.post(f"{url}/statut", json={"statut": "resolu"}, headers=h1)
    assert r.status_code == 409 and "cause" in r.json()["detail"]
    r = plateforme.client.patch(url, json={"cause": "Porte mal fermée", "impact_reactifs": "aucun",
                                           "actions_immediates": "Porte refermée"}, headers=h1)
    assert r.status_code == 200
    assert plateforme.client.post(f"{url}/statut", json={"statut": "resolu"}, headers=h1).status_code == 200
    r = plateforme.client.post(f"{url}/statut", json={"statut": "cloture"}, headers=h2)
    assert r.status_code == 409 and "action corrective" in r.json()["detail"]
    plateforme.client.patch(url, json={"action_corrective": "Alarme de porte ajoutée"}, headers=h1)
    assert plateforme.client.post(f"{url}/statut", json={"statut": "cloture"}, headers=h1).status_code == 403
    r = plateforme.client.post(f"{url}/statut", json={"statut": "cloture"}, headers=h2)
    assert r.status_code == 200 and r.json()["cloture_par"] == "Superviseur"
    assert plateforme.client.patch(url, json={"cause": "autre"}, headers=h2).status_code == 409
    r = plateforme.client.post(f"{url}/commentaires", json={"texte": "Vérifié le lendemain"}, headers=h1)
    assert r.status_code == 201 and r.json()["commentaires"][0]["auteur"] == "Technicien"


def test_ticket_manuel(plateforme, equipe):
    h1 = plateforme.connecter("technicien@labo.local")
    r = plateforme.client.post("/api/v1/tickets", json={"titre": "Joint de porte usé", "refrigerateur_id": 1}, headers=h1)
    assert r.status_code == 201 and r.json()["type"] == "manuel" and r.json()["numero"].startswith("T")
    assert any(t["titre"] == "Joint de porte usé" for t in plateforme.client.get("/api/v1/tickets", headers=h1).json())


def test_le_message_d_ack_arrive_chez_les_autres(plateforme, equipe):
    """Le message de celui qui répond est partagé avec l'équipe déjà prévenue (sans sonnerie)."""
    plateforme.serie([5.0] + [9.0] * 4, maintenant() - timedelta(hours=2))  # N1 puis N2 prévenus
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    # ACK par « J'ai vu » (sans message) puis message écrit sur la page
    j = jeton(plateforme, eid, equipe["n1"])
    plateforme.client.post(f"/api/v1/ack/{j}", headers={"User-Agent": "ntfy/1.25.2 (okhttp)"})
    plateforme.client.post(f"/api/v1/ack/{j}", json={"message": "Porte mal fermée, refermée"})
    with plateforme.db() as db:
        infos = db.execute(select(Notification.utilisateur_id, Notification.titre, Notification.message,
                                  Notification.priorite)
                           .where(Notification.type == "ack_info").order_by(Notification.id)).all()
    assert [(i.utilisateur_id, i.titre) for i in infos] == [
        (equipe["n2"], "FRIGO-01 : alerte prise en compte"), (equipe["n2"], "FRIGO-01 : message de Technicien")]
    assert infos[1].message == "« Porte mal fermée, refermée »" and infos[1].priorite == 2


def test_ack_avec_message_partage_en_une_seule_info(plateforme, equipe):
    plateforme.serie([5.0] + [9.0] * 4, maintenant() - timedelta(hours=2))
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    h = plateforme.connecter("superviseur@labo.local")
    plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": "Je m'en occupe"}, headers=h)
    with plateforme.db() as db:
        infos = db.execute(select(Notification.utilisateur_id, Notification.message)
                           .where(Notification.type == "ack_info")).all()
    assert len(infos) == 1 and infos[0].utilisateur_id == equipe["n1"]
    assert infos[0].message.endswith("Son message : « Je m'en occupe »")
