"""WhatsApp gratuit (CallMeBot) et appels d'alerte sur Telegram (CallMeBot) pour N2 et N3."""
import asyncio
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlalchemy import create_engine, select

from monitoring.db import ajouter_colonnes
from monitoring.modeles import Excursion, JournalAudit, Notification, Utilisateur
from monitoring.notifications import (AEnvoyer, EnvoiImpossible, _verifier_callmebot, expediteurs_reels,
                                      texte_appel, texte_whatsapp, traiter_file)
from monitoring.temps import maintenant


def relier(plateforme, equipe):
    with plateforme.db() as db, db.begin():
        n1, n2, n3 = (db.get(Utilisateur, equipe[c]) for c in ("n1", "n2", "n3"))
        n1.whatsapp_numero, n1.whatsapp_cle, n1.appel_compte = "+212600000001", "111111", "@technicien"  # N1 : jamais appelé
        n2.whatsapp_numero, n2.whatsapp_cle, n2.appel_compte = "+212600000002", "222222", "@superviseur"
        n3.appel_compte = "+212600000003"


def lignes(plateforme, canal):
    with plateforme.db() as db:
        return [(n.type, n.utilisateur_id, n.statut) for n in db.scalars(
            select(Notification).where(Notification.canal == canal).order_by(Notification.id))]


def test_whatsapp_recoit_tout_l_appel_seulement_n2_n3_sans_ack(plateforme, equipe):
    relier(plateforme, equipe)
    t0 = maintenant() - timedelta(hours=10)
    plateforme.serie([5.0, 9.0, 9.2, 9.4, 9.6], t0)  # N1 au 1er relevé, N2 au 4e
    whatsapp = lignes(plateforme, "whatsapp")
    assert ("alerte", equipe["n1"], "a_envoyer") in whatsapp and ("rappel", equipe["n1"], "a_envoyer") in whatsapp
    assert ("alerte", equipe["n2"], "a_envoyer") in whatsapp  # les alertes aussi, comme ntfy
    assert lignes(plateforme, "appel") == [("alerte", equipe["n2"], "a_envoyer")]  # pas N1, pas les rappels
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    h = plateforme.connecter("technicien@labo.local")
    plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": "J'y vais"}, headers=h)
    assert lignes(plateforme, "appel") == [("alerte", equipe["n2"], "annule")]  # ACK avant l'appel : pas d'appel
    # l'alerte des 8 h d'une excursion déjà prise en charge part sur WhatsApp, mais n'appelle personne
    plateforme.serie([9.5] * 22, t0 + timedelta(minutes=100), seq0=10)
    assert ("alerte_8h", equipe["n2"], "a_envoyer") in lignes(plateforme, "whatsapp")
    assert lignes(plateforme, "appel") == [("alerte", equipe["n2"], "annule")]


def test_capteur_muet_appelle_en_n2(plateforme, equipe):
    from monitoring.modeles import Sonde
    from monitoring.supervision import superviser

    relier(plateforme, equipe)
    plateforme.mesure(5.0, maintenant(), 1)
    with plateforme.db() as db:
        recu = db.scalar(select(Sonde).where(Sonde.device_id == "LAB1-FRIGO01-T1")).derniere_reception
    for minutes in (41, 101):
        with plateforme.db() as db, db.begin():
            superviser(db, plateforme.app.state.reglages, recu + timedelta(minutes=minutes))
    assert lignes(plateforme, "appel") == [("muet", equipe["n2"], "a_envoyer")]


def a_envoyer(**champs):
    base = dict(id=1, canal="whatsapp", type="alerte", titre="ALERTE FRIGO-01 : 9,4 °C", priorite=5, ackable=True,
                message="Hors plage depuis 1 h 20 min (relevé 4). Personne n'a fait l'ACK : prévenu en N2.",
                excursion_id=7, utilisateur_id=2, ntfy_sujet="", telegram_chat_id="", email="", tentatives=0,
                whatsapp_numero="+212600000002", whatsapp_cle="222222", appel_compte="@superviseur")
    base.update(champs)
    return AEnvoyer(**base)


def test_contenu_whatsapp_et_texte_lu_pendant_l_appel(plateforme):
    reglages, cle = plateforme.app.state.reglages, plateforme.app.state.cle
    texte = texte_whatsapp(a_envoyer(), reglages, cle, maintenant())
    assert texte.startswith("*ALERTE FRIGO-01 : 9,4 °C*\nHors plage depuis 1 h 20 min")
    assert "\n\nJ'ai vu + mon message (Wi-Fi du labo) : http" in texte and "/ack/" in texte
    assert "/ack/" not in texte_whatsapp(a_envoyer(type="retour_normal", ackable=False), reglages, cle, maintenant())
    parle = texte_appel(a_envoyer(titre="[TEST] ALERTE FRIGO-01 : 9,4 °C"))
    assert parle.startswith("Essai. ALERTE frigo 1 : 9,4 degrés. Hors plage depuis 1 heure 20 minutes (relevé 4)")
    assert "A C K" in parle and "prévenu en niveau 2." in parle and parle.endswith("Ouvrez N T F Y et appuyez sur J'ai vu.")
    parle = texte_appel(a_envoyer(titre="ALERTE N3 FRIGO-TEST : 9,6 °C", message="Hors plage depuis 2 h 05 min, "
                                  "1 j 3 h au total. Niveau N1, puis N2 : vous êtes prévenu en niveau N3."))
    assert parle.startswith("ALERTE niveau 3 frigo TEST : 9,6 degrés. Hors plage depuis 2 heures 5 minutes, "
                            "1 jour 3 heures au total. niveau 1, puis niveau 2 : vous êtes prévenu en niveau 3.")
    assert len(texte_appel(a_envoyer(message="x" * 600))) <= 256


def test_reponses_de_callmebot():
    def reponse(code, texte):
        return httpx.Response(code, text=texte, request=httpx.Request("GET", "https://api.callmebot.com/x"))

    _verifier_callmebot(reponse(200, "Message queued. You will receive it in a few seconds."), "WhatsApp")
    for refus in ("<html><b>ERROR</b>: APIKey is invalid</html>", "APIKey is wrong", "ERROR - phone is not valid",
                  "User @superviseur is not authorized. Please authorize CallMeBot first."):
        try:
            _verifier_callmebot(reponse(200, refus), "WhatsApp")
            raise AssertionError(refus)
        except EnvoiImpossible:
            pass
    for code, definitif in ((403, True), (429, False), (503, False)):
        try:
            _verifier_callmebot(reponse(code, "busy"), "WhatsApp")
            raise AssertionError(code)
        except EnvoiImpossible:
            assert definitif
        except RuntimeError:
            assert not definitif


def test_envois_espaces_et_parametres(plateforme, equipe):
    relier(plateforme, equipe)
    reglages = plateforme.app.state.reglages
    plateforme.serie([5.0, 9.0, 9.2, 9.4, 9.6], maintenant() - timedelta(hours=3))
    recus = []

    def faux_callmebot(requete: httpx.Request):
        recus.append((requete.url.path, {k: v[0] for k, v in parse_qs(urlsplit(str(requete.url)).query).items()}))
        if requete.url.path == "/start.php":
            return httpx.Response(200, text="Calling @superviseur ... the call is in the queue")
        return httpx.Response(200, text="Message queued. You will receive it in a few seconds.")

    async def un_tour(expediteurs):
        return await traiter_file(plateforme.app.state.fabrique_sessions, expediteurs, maintenant())

    async def deroulement():
        async with httpx.AsyncClient(transport=httpx.MockTransport(faux_callmebot)) as client:
            expediteurs = expediteurs_reels(reglages, plateforme.app.state.cle, client)
            expediteurs["ntfy"] = expediteurs["telegram"] = expediteurs["email"] = lambda n: asyncio.sleep(0)
            await un_tour(expediteurs)
            return expediteurs

    asyncio.run(deroulement())
    whatsapp = [p for chemin, p in recus if chemin == "/whatsapp.php"]
    appels = [p for chemin, p in recus if chemin == "/start.php"]
    assert len(whatsapp) == 1 and len(appels) == 1  # un seul envoi par service et par tour : pas de rafale
    assert set(whatsapp[0]) == {"phone", "text", "apikey"} and whatsapp[0]["apikey"] in ("111111", "222222")
    assert appels[0]["user"] == "@superviseur" and appels[0]["lang"] == "fr-FR-Standard-A"
    assert appels[0]["rpt"] == "2" and appels[0]["cc"] == "missed" and "frigo 1 : 9,6 degrés" in appels[0]["text"]
    with plateforme.db() as db:  # les autres attendent leur tour, sans compter d'essai
        restants = db.scalars(select(Notification).where(Notification.canal == "whatsapp",
                                                         Notification.statut == "a_envoyer")).all()
        assert restants and all(n.tentatives == 0 and n.erreur is None for n in restants)


def test_refus_definitif_de_whatsapp(plateforme, equipe):
    relier(plateforme, equipe)
    h = plateforme.connecter("admin@labo.local")
    assert plateforme.client.post(f"/api/v1/admin/utilisateurs/{equipe['n1']}/test-notification",
                                  params={"canal": "whatsapp"}, headers=h).status_code == 200
    assert lignes(plateforme, "whatsapp") == [("test", equipe["n1"], "a_envoyer")]
    assert lignes(plateforme, "ntfy") == []  # essai WhatsApp seulement

    async def deroulement():
        transport = httpx.MockTransport(lambda r: httpx.Response(200, text="<b>ERROR</b>: APIKey is invalid"))
        async with httpx.AsyncClient(transport=transport) as client:
            await traiter_file(plateforme.app.state.fabrique_sessions,
                               expediteurs_reels(plateforme.app.state.reglages, plateforme.app.state.cle, client),
                               maintenant())

    asyncio.run(deroulement())
    with plateforme.db() as db:
        n = db.scalar(select(Notification).where(Notification.canal == "whatsapp"))
        assert n.statut == "echec" and n.tentatives == 1 and "APIKey is invalid" in n.erreur


def test_administration_whatsapp_et_appel(plateforme, equipe):
    h = plateforme.connecter("admin@labo.local")
    url = f"/api/v1/admin/utilisateurs/{equipe['n2']}"
    assert plateforme.client.patch(url, json={"whatsapp_numero": "0612345678"}, headers=h).status_code == 422
    assert plateforme.client.patch(url, json={"appel_compte": "superviseur"}, headers=h).status_code == 422
    r = plateforme.client.patch(url, json={"whatsapp_numero": "+212612345678", "whatsapp_cle": "987654",
                                           "appel_compte": "@superviseur_labo"}, headers=h)
    assert r.status_code == 200
    u = r.json()
    assert u["whatsapp_relie"] and u["whatsapp_numero"] == "+212612345678" and u["appel_compte"] == "@superviseur_labo"
    assert "whatsapp_cle" not in u and "987654" not in r.text  # la clé n'est jamais renvoyée
    assert "987654" not in plateforme.client.get("/api/v1/admin/utilisateurs", headers=h).text
    with plateforme.db() as db:
        details = db.scalars(select(JournalAudit.details).where(JournalAudit.action == "utilisateur_modifie")).all()
    assert "987654" not in str(details) and "modifiée" in str(details)
    bloc = plateforme.client.get("/api/v1/admin/whatsapp", headers=h).json()
    assert bloc["lien_activation"] == "https://wa.me/34621062163?text=I%20allow%20callmebot%20to%20send%20me%20messages"
    assert bloc["qr_activation"].startswith("<svg") and bloc["lien_appels"] == "https://t.me/CallMeBot_txtbot"
    assert bloc["niveaux_appel"] == [2, 3] and "987654" not in str(bloc)
    personnes = {p["id"]: p for p in bloc["personnes"]}
    assert personnes[equipe["n2"]]["whatsapp_relie"] and not personnes[equipe["n1"]]["whatsapp_relie"]
    assert personnes[equipe["n2"]]["appel_compte"] == "@superviseur_labo"
    assert plateforme.client.get("/api/v1/admin/whatsapp",
                                 headers=plateforme.connecter("technicien@labo.local")).status_code == 403
    essai = plateforme.client.post(f"{url}/test-appel", headers=h).json()
    assert lignes(plateforme, "appel") == [("test_appel", equipe["n2"], "a_envoyer")]
    assert lignes(plateforme, "whatsapp") == []  # l'essai d'appel n'envoie rien d'autre
    # le tableau de bord suit l'envoi de l'essai par son numéro
    suivi = plateforme.client.get("/api/v1/admin/notifications", params={"ids": ",".join(map(str, essai["notifications"]))},
                                  headers=h).json()
    assert [(n["canal"], n["type"], n["statut"]) for n in suivi] == [("appel", "test_appel", "a_envoyer")]
    assert plateforme.client.get("/api/v1/admin/notifications", params={"ids": "1;DROP"}, headers=h).status_code == 422
    r = plateforme.client.post(f"/api/v1/admin/utilisateurs/{equipe['n1']}/test-appel", headers=h)
    assert r.status_code == 400 and "compte Telegram à appeler" in r.json()["detail"]
    retire = plateforme.client.patch(url, json={"whatsapp_numero": "", "whatsapp_cle": "", "appel_compte": ""},
                                     headers=h).json()
    assert not retire["whatsapp_relie"] and retire["appel_compte"] == ""


def test_verification_whatsapp_et_appels(plateforme, equipe):
    h = plateforme.connecter("admin@labo.local")

    def controles():
        r = plateforme.client.post("/api/v1/admin/verification", headers=h).json()
        return {c["nom"]: c for c in r["controles"]}

    c = controles()
    assert "WhatsApp" not in c and c["Appels d'alerte"]["etat"] == "attention"
    relier(plateforme, equipe)
    c = controles()
    assert c["WhatsApp"]["etat"] == "ok" and "Technicien, Superviseur" in c["WhatsApp"]["detail"]
    assert c["Appels d'alerte"]["etat"] == "ok" and "Superviseur (@superviseur)" in c["Appels d'alerte"]["detail"]


def test_colonnes_ajoutees_a_une_base_existante(tmp_path):
    moteur = create_engine(f"sqlite:///{tmp_path / 'ancienne.db'}")
    with moteur.begin() as cx:
        cx.exec_driver_sql("CREATE TABLE utilisateurs (id INTEGER PRIMARY KEY, nom VARCHAR(128), email VARCHAR(128))")
        cx.exec_driver_sql("INSERT INTO utilisateurs (nom, email) VALUES ('Amina', 'n1@labo.ma')")
        assert ajouter_colonnes(cx) == ["utilisateurs.whatsapp_numero", "utilisateurs.whatsapp_cle",
                                        "utilisateurs.appel_compte"]
        assert ajouter_colonnes(cx) == []  # deuxième démarrage : rien à faire
        ligne = cx.exec_driver_sql("SELECT nom, whatsapp_numero, whatsapp_cle, appel_compte FROM utilisateurs").one()
    assert tuple(ligne) == ("Amina", "", "", "")
