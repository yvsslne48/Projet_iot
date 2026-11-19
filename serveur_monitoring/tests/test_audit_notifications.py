"""Journal d'audit, protections de la base, file d'envoi, contenu ntfy, Telegram."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError

from monitoring.modeles import Excursion, JournalAudit, Notification, Utilisateur
from monitoring.notifications import (AEnvoyer, EnvoiImpossible, MAX_TENTATIVES, annuler_en_attente, charge_ntfy,
                                      charge_telegram, traiter_file)
from monitoring.securite import empreinte_jeton, lire_jeton_ack
from monitoring.telegram_bot import traiter_mise_a_jour
from monitoring.temps import maintenant


def test_journal_chaine_intact_puis_altere(plateforme, equipe):
    plateforme.serie([5.0, 9.0, 5.0], maintenant() - timedelta(hours=1))
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.get("/api/v1/journal/verification", headers=h)
    assert r.status_code == 200 and r.json()["intacte"] is True and r.json()["entrees"] >= 4
    with plateforme.db() as db, db.begin():
        db.execute(text("DROP TRIGGER journal_sans_modification"))
        db.execute(text("UPDATE journal_audit SET acteur = 'pirate' WHERE id = 2"))
    r = plateforme.client.get("/api/v1/journal/verification", headers=h)
    assert r.json()["intacte"] is False and r.json()["premiere_entree_alteree"] == 2


def test_mesures_et_journal_non_modifiables(plateforme):
    plateforme.mesure(5.0, maintenant(), 1)
    for ordre in ("UPDATE mesures SET temperature_c = 4", "DELETE FROM mesures",
                  "UPDATE journal_audit SET acteur = 'x'", "DELETE FROM journal_audit"):
        with plateforme.db() as db, db.begin():
            with pytest.raises(DatabaseError):
                db.execute(text(ordre))


def test_lecture_du_journal_reservee(plateforme, equipe):
    h1 = plateforme.connecter("technicien@labo.local")
    assert plateforme.client.get("/api/v1/journal", headers=h1).status_code == 403
    h3 = plateforme.connecter("directeur@labo.local")
    entrees = plateforme.client.get("/api/v1/journal", headers=h3).json()
    assert entrees and entrees[0]["action"] == "connexion"


def test_file_envoi_succes_echec_et_nouveaux_essais(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    plateforme.en_panne = {"ntfy"}
    assert plateforme.envoyer() == 0
    with plateforme.db() as db:
        n = db.scalar(select(Notification).where(Notification.type == "alerte"))
        assert n.statut == "a_envoyer" and n.tentatives == 1 and n.prochain_essai > maintenant()
    for _ in range(MAX_TENTATIVES - 1):
        plateforme.envoyer()
    with plateforme.db() as db:
        assert db.get(Notification, n.id).statut == "echec"
    plateforme.en_panne = set()
    plateforme.serie([9.0], maintenant() - timedelta(minutes=10), seq0=50)
    assert plateforme.envoyer() == 1
    assert plateforme.envoyes[-1][0] == "ntfy" and "RAPPEL" in plateforme.envoyes[-1][1]


def test_rafale_rappels_remplaces_et_ordre_conserve(plateforme, equipe):
    """Capteur qui rattrape après une coupure Wi-Fi : 5 relevés reçus d'un coup."""
    plateforme.serie([5.0, 7.8, 9.1, 9.3, 9.6], maintenant() - timedelta(hours=2))
    n1 = [(t, s) for t, _, u, s, *_ in plateforme.notifications() if u == equipe["n1"]]
    assert n1 == [("vigilance", "remplace"), ("alerte", "a_envoyer"), ("rappel", "remplace"), ("rappel", "a_envoyer")]
    plateforme.envoyer()
    assert [titre for _, titre, u in plateforme.envoyes if u == equipe["n1"]] == [
        "ALERTE FRIGO-01 : 9,1 °C", "RAPPEL FRIGO-01 : 9,6 °C"]


def test_rafale_le_dernier_message_est_l_etat_actuel(plateforme, equipe):
    # hors plage, retour à la normale, puis de nouveau hors plage : le téléphone doit finir sur l'alerte
    plateforme.serie([5.0, 9.0, 9.2, 5.0, 9.4], maintenant() - timedelta(hours=2))
    plateforme.envoyer()
    assert [titre for _, titre, u in plateforme.envoyes if u == equipe["n1"]] == [
        "ALERTE FRIGO-01 : 9,0 °C", "Retour à la normale FRIGO-01 : 5,0 °C", "ALERTE FRIGO-01 : 9,4 °C"]


def test_un_message_en_attente_de_nouvel_essai_garde_sa_place(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    plateforme.en_panne = {"ntfy"}
    plateforme.envoyer()  # l'alerte échoue : nouvel essai dans 30 s
    plateforme.en_panne = set()
    plateforme.mesure(5.0, maintenant() - timedelta(minutes=5), 3)  # retour à la normale, prêt tout de suite

    async def faux(n):
        plateforme.envoyes.append((n.canal, n.titre, n.utilisateur_id))

    def tour(dans_secondes):
        return asyncio.run(traiter_file(plateforme.app.state.fabrique_sessions, {"ntfy": faux},
                                        maintenant() + timedelta(seconds=dans_secondes)))

    assert tour(5) == 0  # le retour à la normale ne double pas l'alerte qui attend son nouvel essai
    assert tour(31) == 1 and tour(32) == 1
    assert [titre for _, titre, u in plateforme.envoyes if u == equipe["n1"]] == [
        "ALERTE FRIGO-01 : 9,0 °C", "Retour à la normale FRIGO-01 : 5,0 °C"]


def test_refus_definitif_sans_bloquer_la_suite(plateforme, equipe):
    plateforme.serie([5.0, 9.0, 9.3], maintenant() - timedelta(hours=1))
    tentes = []

    async def refuse_l_alerte(n):
        tentes.append(n.titre)
        if n.type == "alerte":
            raise EnvoiImpossible("ntfy a répondu 400 : invalid request")

    assert plateforme.envoyer({"ntfy": refuse_l_alerte}) == 0
    assert plateforme.envoyer({"ntfy": refuse_l_alerte}) == 1
    assert tentes == ["ALERTE FRIGO-01 : 9,0 °C", "RAPPEL FRIGO-01 : 9,3 °C"]
    with plateforme.db() as db:
        alerte = db.scalar(select(Notification).where(Notification.type == "alerte"))
        assert alerte.statut == "echec" and alerte.tentatives == 1 and alerte.erreur.startswith("refus définitif")
        assert db.scalar(select(JournalAudit).where(JournalAudit.action == "notification_echec")) is not None


def test_message_parti_pendant_un_ack_reste_trace_comme_envoye(plateforme, equipe):
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    with plateforme.db() as db:
        excursion_id = db.scalar(select(Excursion.id))

    async def ack_pendant_l_envoi(n):
        with plateforme.db() as db, db.begin():
            annuler_en_attente(db, excursion_id, ["alerte", "rappel"])

    assert plateforme.envoyer({"ntfy": ack_pendant_l_envoi}) == 1
    with plateforme.db() as db:
        alerte = db.scalar(select(Notification).where(Notification.type == "alerte"))
        assert alerte.statut == "envoye" and alerte.envoye_le is not None and alerte.erreur is None


def test_codes_http_400_definitif_429_nouvel_essai(plateforme, equipe):
    import httpx
    from monitoring.notifications import expediteurs_reels

    def faux_serveur(requete: httpx.Request):
        if "api.telegram.org" in str(requete.url):
            return httpx.Response(429, json={"ok": False, "description": "Too Many Requests: retry after 5"})
        return httpx.Response(400, json={"code": 40001, "error": "invalid request"})

    reglages = plateforme.app.state.reglages.avec(telegram_jeton="123:ABC", telegram_alertes_personnelles=True)
    plateforme.app.state.reglages = reglages
    with plateforme.db() as db, db.begin():
        db.get(Utilisateur, equipe["n1"]).telegram_chat_id = "777"
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))

    async def envoyer():
        async with httpx.AsyncClient(transport=httpx.MockTransport(faux_serveur)) as client:
            return await traiter_file(plateforme.app.state.fabrique_sessions,
                                      expediteurs_reels(reglages, plateforme.app.state.cle, client),
                                      maintenant() + timedelta(seconds=5))

    assert asyncio.run(envoyer()) == 0
    with plateforme.db() as db:
        par_canal = {n.canal: n for n in db.scalars(select(Notification))}
        assert par_canal["ntfy"].statut == "echec" and par_canal["ntfy"].tentatives == 1
        assert par_canal["telegram"].statut == "a_envoyer" and par_canal["telegram"].tentatives == 1


def test_contenu_ntfy_avec_boutons_signes(plateforme, equipe):
    reglages, cle = plateforme.app.state.reglages, plateforme.app.state.cle
    n = AEnvoyer(id=1, canal="ntfy", type="alerte", titre="ALERTE FRIGO-01 : 9,4 °C", message="Hors plage",
                 priorite=5, ackable=True, excursion_id=12, utilisateur_id=3, ntfy_sujet="labo-n1-x7",
                 telegram_chat_id="", email="", tentatives=0)
    corps = charge_ntfy(n, reglages, cle, maintenant())
    assert corps["topic"] == "labo-n1-x7" and corps["priority"] == 5
    bouton_http, bouton_page = corps["actions"]
    # par défaut : « J'ai vu » passe par le sujet de relais (marche hors du Wi-Fi du labo)
    assert reglages.ntfy_sujet_ack.startswith("ack-") and len(reglages.ntfy_sujet_ack) >= 20
    assert bouton_http["action"] == "http" and bouton_http["method"] == "POST" and bouton_http["clear"] is True
    assert bouton_http["url"] == f"https://ntfy.sh/{reglages.ntfy_sujet_ack}"
    assert lire_jeton_ack(cle, bouton_http["body"], maintenant()) == (12, 3)
    assert bouton_page["url"].startswith("http://192.168.1.12:8080/ack/")
    # mode direct (serveur joignable depuis Internet) : le bouton appelle le serveur
    direct = charge_ntfy(n, reglages.avec(ntfy_relais_ack=False), cle, maintenant())["actions"][0]
    assert direct["url"].startswith("http://192.168.1.12:8080/api/v1/ack/") and "body" not in direct
    jeton = direct["url"].rsplit("/", 1)[1]
    assert lire_jeton_ack(cle, jeton, maintenant()) == (12, 3)
    sans_ack = charge_ntfy(AEnvoyer(**{**n.__dict__, "ackable": False, "type": "retour_normal"}), reglages, cle,
                           maintenant())
    assert "actions" not in sans_ack
    tg = charge_telegram(AEnvoyer(**{**n.__dict__, "telegram_chat_id": "42"}))
    assert tg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "ack:12"


def test_telegram_relier_ack_et_message(plateforme, equipe):
    reglages = plateforme.app.state.reglages.avec(telegram_jeton="123:ABC", telegram_alertes_personnelles=True)
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    with plateforme.db() as db, db.begin():
        u = db.get(Utilisateur, equipe["n1"])
        u.telegram_code_hash, u.telegram_code_expire = empreinte_jeton("123456"), maintenant() + timedelta(minutes=30)
        excursion_id = db.scalar(select(Excursion.id))

    def maj(corps):
        with plateforme.db() as db, db.begin():
            return traiter_mise_a_jour(db, reglages, corps)

    reponses = maj({"update_id": 1, "message": {"chat": {"id": 777}, "text": "/start 999999"}})
    assert "expiré" in reponses[0][1]["text"]
    reponses = maj({"update_id": 2, "message": {"chat": {"id": 777}, "text": "/start 123456"}})
    assert reponses[0][1]["text"].startswith("Compte relié : Technicien")
    reponses = maj({"update_id": 3, "callback_query": {"id": "cb1", "from": {"id": 777}, "data": f"ack:{excursion_id}",
                                                       "message": {"chat": {"id": 777}}}})
    assert reponses[0] == ("answerCallbackQuery", {"callback_query_id": "cb1", "text": "ACK enregistré, merci."})
    assert reponses[1][1]["reply_markup"]["force_reply"] is True
    demande = {"from": {"is_bot": True}, "text": reponses[1][1]["text"]}  # la personne répond à la demande du bot
    reponses = maj({"update_id": 4, "message": {"chat": {"id": 777}, "text": "Porte refermée à 14 h 10",
                                                "reply_to_message": demande}})
    assert "Message enregistré" in reponses[0][1]["text"]
    with plateforme.db() as db:
        e = db.get(Excursion, excursion_id)
        assert e.premier_ack_le is not None and e.acquittements[0].message == "Porte refermée à 14 h 10"
        assert e.acquittements[0].canal == "telegram"
    inconnu = maj({"update_id": 5, "message": {"chat": {"id": 1}, "text": "bonjour"}})
    assert "n'est relié à aucun utilisateur" in inconnu[0][1]["text"]


def test_vrais_expediteurs_ntfy_et_telegram(plateforme, equipe):
    """Expéditeurs réels contre de faux serveurs HTTP (aucun accès réseau)."""
    import httpx
    from monitoring.notifications import expediteurs_reels

    recus = []

    def faux_serveur(requete: httpx.Request):
        recus.append((str(requete.url), requete.read()))
        if "api.telegram.org" in str(requete.url):
            return httpx.Response(200, json={"ok": True, "result": {}})
        return httpx.Response(200, json={"id": "abc"})

    reglages = plateforme.app.state.reglages.avec(telegram_jeton="123:ABC", telegram_alertes_personnelles=True)
    with plateforme.db() as db, db.begin():
        db.get(Utilisateur, equipe["n1"]).telegram_chat_id = "777"
    plateforme.app.state.reglages = reglages
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))

    async def envoyer():
        async with httpx.AsyncClient(transport=httpx.MockTransport(faux_serveur)) as client:
            return await traiter_file(plateforme.app.state.fabrique_sessions,
                                      expediteurs_reels(reglages, plateforme.app.state.cle, client),
                                      maintenant() + timedelta(seconds=5))

    assert asyncio.run(envoyer()) == 2
    urls = sorted(u for u, _ in recus)
    assert urls == ["https://api.telegram.org/bot123:ABC/sendMessage", "https://ntfy.sh"]
    assert b'"topic":"sujet-n1"' in dict(recus)["https://ntfy.sh"]


def test_ack_relaye_par_ntfy(plateforme, equipe):
    from monitoring.relais_ntfy import traiter_ack_relaye
    from monitoring.securite import creer_jeton_ack

    t0 = maintenant() - timedelta(hours=3)
    plateforme.serie([5.0, 9.0, 9.0], t0)
    reglages, cle = plateforme.app.state.reglages, plateforme.app.state.cle
    with plateforme.db() as db:
        excursion_id = db.scalar(select(Excursion.id))
    jeton = creer_jeton_ack(cle, excursion_id, equipe["n1"], maintenant() + timedelta(days=7))
    appui = maintenant() - timedelta(minutes=3)

    def relayer(texte):
        with plateforme.db() as db, db.begin():
            return traiter_ack_relaye(db, reglages, cle, texte, appui)

    assert relayer(jeton[:-3] + "xyz").startswith("ignoré")
    assert relayer("bonjour").startswith("ignoré")
    assert relayer(f" {jeton}\n").startswith("ACK enregistré")
    assert relayer(jeton).startswith("déjà fait")
    with plateforme.db() as db:
        e = db.get(Excursion, excursion_id)
        assert e.premier_ack_par == equipe["n1"] and e.premier_ack_le == appui
        assert e.acquittements[0].canal == "ntfy"
    confirmations = [n for n in plateforme.notifications() if n[0] == "ack_confirme"]
    assert [(n[2], n[4]) for n in confirmations] == [(equipe["n1"], "ntfy")]
    # l'ACK arrête les rappels et l'escalade
    reponses = plateforme.serie([9.0] * 5, t0 + timedelta(minutes=60), seq0=10)
    assert [r["niveau"] for r in reponses] == ["N1"] * 5
    plateforme.creer_utilisateur("Auditrice", roles="auditeur")
    with plateforme.db() as db:
        auditrice = db.scalar(select(Utilisateur.id).where(Utilisateur.nom == "Auditrice"))
    assert relayer(creer_jeton_ack(cle, excursion_id, auditrice, maintenant() + timedelta(days=1))).startswith("ignoré")


def test_boucle_du_relais_ecoute_et_se_reconnecte(plateforme, equipe):
    import httpx
    import json as js
    from monitoring.relais_ntfy import boucle_relais_ntfy
    from monitoring.securite import creer_jeton_ack

    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    reglages, cle = plateforme.app.state.reglages, plateforme.app.state.cle
    with plateforme.db() as db:
        excursion_id = db.scalar(select(Excursion.id))
    jeton = creer_jeton_ack(cle, excursion_id, equipe["n2"], maintenant() + timedelta(days=7))
    requetes, etat = [], {}

    async def scenario():
        arret = asyncio.Event()

        def ntfy(requete: httpx.Request):
            requetes.append(dict(requete.url.params))
            if len(requetes) == 1:
                lignes = [{"id": "o1", "event": "open"}, {"id": "k1", "event": "keepalive"},
                          {"id": "m1", "time": int(time_module.time()) - 60, "event": "message", "message": jeton},
                          {"id": "m2", "time": int(time_module.time()), "event": "message", "message": "pirate"}]
                return httpx.Response(200, content="\n".join(js.dumps(l) for l in lignes).encode() + b"\n")
            arret.set()
            return httpx.Response(200, content=b"")

        await asyncio.wait_for(boucle_relais_ntfy(plateforme.app.state.fabrique_sessions, reglages, cle, arret,
                                                  etat, transport=httpx.MockTransport(ntfy)), timeout=10)

    import time as time_module
    asyncio.run(scenario())
    assert requetes[0]["since"] == "12h" and requetes[1]["since"] == "m2"  # reprise après le dernier message
    with plateforme.db() as db:
        e = db.get(Excursion, excursion_id)
        assert e.premier_ack_par == equipe["n2"] and e.acquittements[0].canal == "ntfy"
        assert (maintenant() - e.premier_ack_le) > timedelta(seconds=50)  # heure de l'appui, pas du traitement
    assert etat["connecte"] is False and etat["erreur"] is None
