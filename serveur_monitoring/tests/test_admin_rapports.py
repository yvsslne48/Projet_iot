"""Administration, paramètres, simulation, saisie manuelle, rapports, tableau de bord."""
import hashlib
from datetime import timedelta, timezone

from sqlalchemy import select

from monitoring.modeles import JournalAudit
from monitoring.temps import iso, maintenant


def test_creer_utilisateur_et_tester_ses_notifications(plateforme):
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.post("/api/v1/admin/utilisateurs", headers=h, json={
        "nom": "Amina", "email": "amina@labo.ma", "mot_de_passe": "motdepasse123", "niveau": 1,
        "ntfy_sujet": "labo-amina-7f3k9q"})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    assert plateforme.client.post("/api/v1/admin/utilisateurs", headers=h, json={
        "nom": "Bis", "email": "AMINA@labo.ma", "mot_de_passe": "motdepasse123"}).status_code == 409
    r = plateforme.client.post(f"/api/v1/admin/utilisateurs/{uid}/test-notification", headers=h)
    assert r.status_code == 200 and r.json()["canaux"] == ["ntfy"]
    assert plateforme.envoyer() == 1 and plateforme.envoyes[0][1] == "Test de notification"
    ha = plateforme.connecter("amina@labo.ma")
    assert plateforme.client.get("/api/v1/admin/utilisateurs", headers=ha).status_code == 403
    r = plateforme.client.patch("/api/v1/auth/moi", headers=ha, json={"ntfy_sujet": "nouveau-sujet"})
    assert r.json()["ntfy_sujet"] == "nouveau-sujet"
    assert plateforme.client.patch("/api/v1/auth/moi", headers=ha, json={"ntfy_sujet": "pas valide !"}).status_code == 422


def test_parametres_motif_obligatoire_et_coherence(plateforme):
    h = plateforme.connecter("admin@labo.local")
    url = "/api/v1/admin/parametres"
    assert plateforme.client.patch(url, headers=h, json={"valeurs": {"seuil_n2": 3}, "motif": ""}).status_code == 422
    r = plateforme.client.patch(url, headers=h, json={"valeurs": {"seuil_n2": 8}, "motif": "essai"})
    assert r.status_code == 400
    r = plateforme.client.patch(url, headers=h, json={"valeurs": {"delai_muet_min": 30}, "motif": "capteur fiable"})
    assert r.status_code == 200 and r.json()["valeurs"]["delai_muet_min"] == 30
    with plateforme.db() as db:
        entree = db.scalar(select(JournalAudit).where(JournalAudit.action == "parametre_modifie"))
        assert '"motif": "capteur fiable"' in entree.details


def test_sonde_nouveau_jeton(plateforme):
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.post("/api/v1/admin/sondes/1/nouveau-jeton", headers=h)
    assert r.status_code == 200
    nouveau = r.json()["jeton"]
    assert plateforme.mesure(5.0, maintenant(), 1).status_code == 401
    assert plateforme.mesure(5.0, maintenant(), 1, jeton=nouveau).status_code == 201


def test_simulation_jusqu_au_critique(plateforme, equipe):
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.post("/api/v1/simulation", headers=h, json={"temperatures": [5.0] + [9.5] * 30})
    assert r.status_code == 200, r.text
    releves = r.json()["releves"]
    assert [x["compteur"] for x in releves[:5]] == [0, 1, 2, 3, 4]
    assert "alerte N2" in releves[4]["notifications"]
    assert "alerte_8h N3" in releves[24]["notifications"]
    assert "critique qualité" in releves[30]["notifications"]
    titres = [n[5] for n in plateforme.notifications()]
    assert all(t.startswith("[TEST]") for t in titres)
    tableau = plateforme.client.get("/api/v1/tableau", headers=h).json()
    assert tableau["alarme"] is False  # la simulation ne fait pas sonner l'alarme réelle
    r = plateforme.client.post("/api/v1/simulation", headers=h, json={"temperature": 5, "reinitialiser": True})
    assert r.json()["releves"][0]["etat"] == "normal"
    h1 = plateforme.connecter("technicien@labo.local")
    assert plateforme.client.post("/api/v1/simulation", headers=h1, json={"temperature": 9}).status_code == 403


def test_mesure_manuelle(plateforme, equipe):
    h1 = plateforme.connecter("technicien@labo.local")
    r = plateforme.client.post("/api/v1/refrigerateurs/1/mesures-manuelles", headers=h1,
                               json={"temperature_c": 4.5, "commentaire": "Thermomètre de secours"})
    assert r.status_code == 200 and r.json()["etat"] == "normal"
    mesures = plateforme.client.get("/api/v1/refrigerateurs/1/mesures", headers=h1).json()["mesures"]
    assert mesures[-1]["source"] == "manuelle" and mesures[-1]["commentaire"] == "Thermomètre de secours"


def test_tableau_et_alarme(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    h1 = plateforme.connecter("technicien@labo.local")
    tableau = plateforme.client.get("/api/v1/tableau", headers=h1).json()
    assert tableau["alarme"] is True and tableau["utilisateur"]["peut_acquitter"] is True
    frigo = tableau["refrigerateurs"][0]
    assert frigo["nom"] == "FRIGO-01" and frigo["etat"] == "hors_plage" and frigo["compteur"] == 1
    assert frigo["derniere_mesure"]["ts"] and tableau["maintenant"]  # âge de la dernière valeur sur la carte
    assert tableau["rythme"] == {"intervalle_releve_min": 20, "delai_muet_min": 40}
    assert abs(tableau["horloge_ms"] / 1000 - maintenant().replace(tzinfo=timezone.utc).timestamp()) < 5


def test_courbes_temperature_et_humidite(plateforme, equipe):
    t0 = maintenant().replace(microsecond=0) - timedelta(hours=5)
    plateforme.serie([5.0, 5.4, 9.2, 5.1], t0)
    plateforme.mesure(4.8, t0 + timedelta(hours=4), 10, humidity_pct=61.0)
    h = plateforme.connecter("technicien@labo.local")
    c = plateforme.client.get("/api/v1/refrigerateurs/1/courbes", params={"heures": 6}, headers=h).json()
    assert c["refrigerateur"] == "FRIGO-01" and c["t_min"] == 2.0 and c["t_max"] == 8.0 and c["nb_mesures"] == 5
    assert c["fin_ms"] - c["debut_ms"] == 6 * 3600 * 1000
    debut_ms = int(t0.replace(tzinfo=timezone.utc).timestamp() * 1000)
    assert c["temperature"]["points"][0] == [debut_ms, 5.0] and [v for _, v in c["temperature"]["points"]] == [
        5.0, 5.4, 9.2, 5.1, 4.8]
    assert c["temperature"]["min"] == 4.8 and c["temperature"]["max"] == 9.2 and c["temperature"]["moyenne"] == 5.9
    assert [v for _, v in c["humidite"]["points"]] == [50.0, 50.0, 50.0, 50.0, 61.0]
    assert c["temperature"]["trou_ms"] == 45 * 60000  # 2 × 20 min + 5 min : au-delà, la courbe s'interrompt
    c2 = plateforme.client.get("/api/v1/refrigerateurs/1/courbes", params={"heures": 2}, headers=h).json()
    assert c2["nb_mesures"] == 1 and c2["temperature"]["points"][0][1] == 4.8


def test_courbes_reduites_gardent_les_pics(plateforme, equipe):
    from monitoring.routes.lecture import _reduire
    points = [(i * 1000, 5.0 + (0.1 if i % 2 else 0)) for i in range(5000)]
    points[3210] = (3210 * 1000, 12.5)  # un pic isolé
    reduits = _reduire(points, 0, 5000 * 1000, 600)
    assert len(reduits) <= 1200 and (3210 * 1000, 12.5) in reduits
    assert reduits == sorted(reduits) and min(v for _, v in reduits) == 5.0


def test_historique_des_alertes(plateforme, equipe):
    t0 = maintenant().replace(microsecond=0) - timedelta(hours=3)
    for i, (temperature, minutes) in enumerate([(5.0, 0), (9.0, 20), (9.4, 40), (5.1, 61.5), (5.2, 150), (9.6, 170)]):
        assert plateforme.mesure(temperature, t0 + timedelta(minutes=minutes), i + 1).status_code == 201
    h = plateforme.connecter("superviseur@labo.local")
    plateforme.client.post("/api/v1/simulation", headers=plateforme.connecter("admin@labo.local"),
                           json={"temperatures": [5.0, 9.5, 9.5]})  # essai : pas dans l'historique
    alertes = plateforme.client.get("/api/v1/tableau", headers=h).json()["alertes"]
    assert len(alertes) == 2
    en_cours, terminee = alertes  # l'alerte en cours d'abord
    assert terminee["debut"] == iso(t0) and terminee["fin"] == iso(t0 + timedelta(minutes=61.5))
    assert terminee["compteur"] == 2 and terminee["t_max"] == 9.4 and terminee["type"] == "temperature"
    assert terminee["ticket"].startswith("T") and terminee["ticket_statut"] == "ouvert" and not terminee["critique"]
    assert en_cours["fin"] is None and en_cours["debut"] == iso(t0 + timedelta(minutes=150))
    assert en_cours["compteur"] == 1 and en_cours["t_max"] == 9.6 and en_cours["premier_ack_par"] is None
    archives = plateforme.client.get("/api/v1/incidents", headers=h).json()
    assert archives["total"] == 2 and [i["id"] for i in archives["incidents"]] == [en_cours["id"], terminee["id"]]
    assert plateforme.client.get("/api/v1/incidents", params={"refrigerateur_id": 99}, headers=h).json() == {
        "total": 0, "incidents": []}
    plateforme.client.post(f"/api/v1/excursions/{en_cours['id']}/ack", json={"message": "J'y vais"}, headers=h)
    en_cours = plateforme.client.get("/api/v1/tableau", headers=h).json()["alertes"][0]
    assert en_cours["premier_ack_par"] == "Superviseur" and en_cours["ticket_statut"] == "acquitte"
    assert plateforme.client.get("/").status_code == 200
    assert "Monitoring des réfrigérateurs" in plateforme.client.get("/").text


def test_statistiques_et_rapports(plateforme, equipe):
    debut = maintenant().replace(microsecond=0) - timedelta(hours=6)
    plateforme.serie([5.0, 5.2, 9.1, 9.4, 5.1] + [4.8] * 5, debut + timedelta(minutes=10))
    h = plateforme.connecter("directeur@labo.local")
    params = {"refrigerateur_id": 1, "debut": iso(debut), "fin": iso(debut + timedelta(hours=6))}
    stats = plateforme.client.get("/api/v1/refrigerateurs/1/statistiques", headers=h, params=params).json()
    assert stats["nb_mesures"] == 10 and stats["nb_hors_plage"] == 2 and stats["nb_excursions"] == 1
    assert stats["t_max"] == 9.4 and stats["attendues"] == 18 and stats["trous"]
    r = plateforme.client.get("/api/v1/rapports/audit.pdf", headers=h, params=params)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert r.headers["x-empreinte-sha256"] == hashlib.sha256(r.content).hexdigest()
    with plateforme.db() as db:
        entree = db.scalar(select(JournalAudit).where(JournalAudit.action == "rapport_genere"))
        assert r.headers["x-empreinte-sha256"] in entree.details
    r = plateforme.client.get("/api/v1/rapports/mesures.csv", headers=h, params=params)
    lignes = r.content.decode("utf-8-sig").splitlines()
    assert lignes[0].startswith("heure_utc;heure_locale;temperature_c") and len(lignes) == 11
    assert ";9,4;" in r.text
    assert plateforme.client.get("/api/v1/rapports/audit.pdf", headers=h,
                                 params={"refrigerateur_id": 2}).status_code == 404  # FRIGO-TEST exclu


def test_connexion_limitee_apres_5_echecs(plateforme):
    for _ in range(5):
        r = plateforme.client.post("/api/v1/auth/connexion", json={"email": "admin@labo.local", "mot_de_passe": "faux"})
        assert r.status_code == 401
    r = plateforme.client.post("/api/v1/auth/connexion", json={"email": "admin@labo.local", "mot_de_passe": "motdepasse123"})
    assert r.status_code == 429


def test_sauvegarde_coherente_et_rotation(plateforme, equipe, tmp_path):
    import hashlib
    import sqlite3
    from contextlib import closing

    from monitoring.sauvegarde import (derniere_sauvegarde, fichier_base, sauvegarde_due, sauvegarder,
                                       sauvegardes)

    plateforme.serie([5.0, 9.0, 5.0], maintenant() - timedelta(hours=1))
    reglages = plateforme.app.state.reglages
    dossier = tmp_path / "copies"
    t0 = maintenant().replace(microsecond=0)
    assert sauvegarde_due(dossier, t0)
    fichier, empreinte = sauvegarder(fichier_base(reglages.base_de_donnees), dossier, t0, a_garder=3)
    assert empreinte == hashlib.sha256(fichier.read_bytes()).hexdigest()
    # closing() : le « with » de sqlite3 ne ferme pas la connexion, et Windows refuserait d'effacer la copie.
    with closing(sqlite3.connect(fichier)) as copie:
        assert copie.execute("SELECT COUNT(*) FROM mesures").fetchone()[0] == 3
        assert copie.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        declencheurs = {r[0] for r in copie.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        assert "journal_sans_modification" in declencheurs  # la copie reste protégée en écriture
    assert derniere_sauvegarde(dossier) == t0 and not sauvegarde_due(dossier, t0 + timedelta(hours=23))
    assert sauvegarde_due(dossier, t0 + timedelta(hours=24))
    for jours in range(1, 5):
        sauvegarder(fichier_base(reglages.base_de_donnees), dossier, t0 + timedelta(days=jours), a_garder=3)
    copies = sauvegardes(dossier)
    assert len(copies) == 3 and copies[-1].name == f"monitoring-{t0 + timedelta(days=4):%Y%m%d-%H%M%S}.db"
    assert not list(dossier.glob("*.tmp"))
    sante = plateforme.client.get("/api/v1/sante").json()
    assert "derniere_sauvegarde" in sante and sante["relais_ack_ntfy"]["connecte"] is False


def test_fichier_env_utf8_ou_ansi(tmp_path, monkeypatch):
    import os

    from monitoring.config import charger_reglages

    for cle in ("URL_PUBLIQUE", "FUSEAU", "NTFY_RELAIS_ACK"):
        monkeypatch.delenv(cle, raising=False)
    monkeypatch.setenv("DOSSIER_DONNEES", str(tmp_path))
    for encodage in ("utf-8-sig", "cp1252"):
        fichier = tmp_path / f"{encodage}.env"
        fichier.write_text("# Réglages : adresse du serveur\nURL_PUBLIQUE=http://192.168.1.12:8080/\n"
                           "NTFY_RELAIS_ACK=non\n", encoding=encodage)
        reglages = charger_reglages(fichier_env=fichier)
        assert reglages.url_publique == "http://192.168.1.12:8080" and reglages.ntfy_relais_ack is False
        for cle in ("URL_PUBLIQUE", "NTFY_RELAIS_ACK"):  # le chargement du .env les a écrites dans l'environnement
            os.environ.pop(cle, None)
