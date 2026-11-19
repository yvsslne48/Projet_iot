"""Telegram : conversation privée avec le bot (informations et messages), alertes uniquement sur ntfy."""
from datetime import timedelta

from sqlalchemy import select

from monitoring.modeles import Acquittement, Excursion, Notification, Utilisateur
from monitoring.notifications import AEnvoyer, charge_telegram
from monitoring.relais_ntfy import traiter_ack_relaye
from monitoring.securite import creer_jeton_ack
from monitoring.telegram_bot import traiter_mise_a_jour
from monitoring.temps import maintenant

TYPES_ALERTE = {"vigilance", "alerte", "rappel", "alerte_8h", "critique", "muet"}


def configurer(plateforme, equipe, relies=("n1", "n2"), **options):
    plateforme.app.state.reglages = plateforme.app.state.reglages.avec(telegram_jeton="123:ABC", **options)
    plateforme.app.state.telegram_nom = "FrigosLaboBot"
    with plateforme.db() as db, db.begin():
        for i, cle in enumerate(relies):
            db.get(Utilisateur, equipe[cle]).telegram_chat_id = str(701 + i)
    return plateforme.app.state.reglages


def maj(plateforme, corps):
    with plateforme.db() as db, db.begin():
        return traiter_mise_a_jour(db, plateforme.app.state.reglages, corps)


def prive(texte, chat_id=701, reponse_a=None, **autres):
    message = {"message_id": 50, "chat": {"id": chat_id, "type": "private"}, **autres}
    if texte is not None:
        message["text"] = texte
    if reponse_a is not None:  # réponse à un message du bot (glisser pour répondre, ou demande « force_reply »)
        message["reply_to_message"] = {"message_id": 40, "from": {"id": 42, "is_bot": True}, "text": reponse_a}
    return {"update_id": 1, "message": message}


def envois(plateforme, canal):
    with plateforme.db() as db:
        return [(n.type, n.utilisateur_id, n.titre) for n in db.scalars(
            select(Notification).where(Notification.canal == canal).order_by(Notification.id))]


def test_alertes_sur_ntfy_informations_aussi_sur_telegram(plateforme, equipe):
    configurer(plateforme, equipe)
    t0 = maintenant() - timedelta(hours=3)
    plateforme.serie([5.0, 9.0, 9.2, 9.4, 9.6], t0)  # N1 puis N2 prévenus
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    h2 = plateforme.connecter("superviseur@labo.local")
    plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": "Je m'en occupe"}, headers=h2)
    plateforme.mesure(5.0, t0 + timedelta(minutes=100), 6)  # retour à la normale

    ntfy = envois(plateforme, "ntfy")
    assert {t for t, *_ in ntfy} >= {"alerte", "rappel", "ack_info", "retour_normal"}
    telegram = envois(plateforme, "telegram")
    assert not {t for t, *_ in telegram} & TYPES_ALERTE  # aucune alarme dans Telegram
    assert telegram == [
        ("ack_info", equipe["n1"], "FRIGO-01 : alerte prise en compte"),
        ("retour_normal", equipe["n1"], "Retour à la normale FRIGO-01 : 5,0 °C"),
        ("retour_normal", equipe["n2"], "Retour à la normale FRIGO-01 : 5,0 °C")]


def test_le_bot_demande_le_message_apres_j_ai_vu_sur_ntfy(plateforme, equipe):
    reglages = configurer(plateforme, equipe)
    plateforme.serie([5.0] + [9.0] * 4, maintenant() - timedelta(hours=2))
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    jeton = creer_jeton_ack(plateforme.app.state.cle, eid, equipe["n1"], maintenant() + timedelta(days=7))
    with plateforme.db() as db, db.begin():  # « J'ai vu » sur ntfy (relais)
        assert traiter_ack_relaye(db, reglages, plateforme.app.state.cle, jeton, maintenant()).startswith("ACK")
    with plateforme.db() as db:
        demande = db.scalar(select(Notification).where(Notification.type == "demande_message"))
        confirme = db.scalar(select(Notification).where(Notification.type == "ack_confirme"))
        assert demande.canal == "telegram" and demande.utilisateur_id == equipe["n1"] and not demande.ackable
        assert demande.titre.startswith("FRIGO-01 · ticket T") and demande.titre.endswith(" : votre message")
        assert "Répondez à ce message" in demande.message
        assert confirme.canal == "ntfy" and "répondez au message du bot Telegram" in confirme.message
        assert db.scalar(select(Notification).where(Notification.type == "demande_message",
                                                    Notification.canal != "telegram")) is None
    corps = charge_telegram(AEnvoyer(id=1, canal="telegram", type="demande_message", titre=demande.titre,
                                     message=demande.message, priorite=3, ackable=False, excursion_id=eid,
                                     utilisateur_id=equipe["n1"], ntfy_sujet="", telegram_chat_id="701", email="",
                                     tentatives=0))
    assert corps["reply_markup"]["force_reply"] is True

    texte_demande = f"{demande.titre}\n{demande.message}"  # ce que Telegram renvoie dans reply_to_message
    reponse = maj(plateforme, prive("Porte mal fermée, refermée à 21 h 40", reponse_a=texte_demande))
    assert reponse[0][1]["text"].startswith("Message enregistré pour FRIGO-01 (ticket T")
    with plateforme.db() as db:
        ack = db.scalar(select(Acquittement).where(Acquittement.utilisateur_id == equipe["n1"]))
        assert ack.canal == "ntfy" and ack.message == "Porte mal fermée, refermée à 21 h 40"
        partage = db.scalars(select(Notification).where(Notification.titre == "FRIGO-01 : message de Technicien")).all()
    # le message part chez le superviseur, sur ntfy (sans sonnerie) et dans Telegram
    assert sorted((n.utilisateur_id, n.canal) for n in partage) == [(equipe["n2"], "ntfy"), (equipe["n2"], "telegram")]
    deuxieme = maj(plateforme, prive("Encore un détail", reponse_a=texte_demande))[0][1]["text"]
    assert deuxieme.startswith("Votre message pour FRIGO-01 (ticket T") and "déjà enregistré" in deuxieme


def test_pas_de_demande_si_message_deja_ecrit_ou_pas_de_telegram(plateforme, equipe):
    configurer(plateforme, equipe, relies=("n2",))
    plateforme.serie([5.0] + [9.0] * 4, maintenant() - timedelta(hours=2))
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    h2 = plateforme.connecter("superviseur@labo.local")
    plateforme.client.post(f"/api/v1/excursions/{eid}/ack", json={"message": "Vu, j'arrive"}, headers=h2)
    jeton = creer_jeton_ack(plateforme.app.state.cle, eid, equipe["n1"], maintenant() + timedelta(days=7))
    plateforme.client.post(f"/api/v1/ack/{jeton}", headers={"User-Agent": "ntfy/1.25.2 (okhttp)"})  # N1 sans Telegram
    assert [t for t, *_ in envois(plateforme, "telegram") if t == "demande_message"] == []


def test_etat_et_j_ai_vu_depuis_le_bot(plateforme, equipe):
    configurer(plateforme, equipe)
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=1))
    texte, corps = maj(plateforme, prive("/etat"))[0][1]["text"], maj(plateforme, prive("/etat@FrigosLaboBot"))[0][1]
    assert texte.startswith("FRIGO-01 : 9,0 °C — HORS PLAGE (plage 2,0 °C à 8,0 °C ; relevé de ")
    assert ", il y a 40 min, humidité 50 %)" in texte and "FRIGO-TEST" not in texte
    assert "\n⚠ Hors plage depuis 1 h, ticket T" in texte and texte.endswith("personne n'a fait l'ACK.")
    bouton = corps["reply_markup"]["inline_keyboard"][0][0]
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    assert bouton == {"text": "J'ai vu — FRIGO-01", "callback_data": f"ack:{eid}"}

    reponses = maj(plateforme, {"update_id": 3, "callback_query": {"id": "cb1", "from": {"id": 701},
                                                                   "data": bouton["callback_data"],
                                                                   "message": {"chat": {"id": 701}}}})
    assert reponses[0] == ("answerCallbackQuery", {"callback_query_id": "cb1", "text": "ACK enregistré, merci."})
    assert reponses[1][1]["reply_markup"]["force_reply"] is True  # le bot demande le message tout de suite
    assert [t for t, *_ in envois(plateforme, "telegram") if t == "demande_message"] == []  # pas en double
    texte = maj(plateforme, prive("/etat"))[0][1]
    assert "pris en charge par Technicien à " in texte["text"] and "reply_markup" not in texte
    # compte non relié : aucune température
    inconnu = maj(plateforme, prive("/etat", chat_id=999))[0][1]["text"]
    assert "n'est relié à aucun utilisateur" in inconnu and "°C" not in inconnu


def test_liaison_aide_et_groupes_ignores(plateforme, equipe):
    configurer(plateforme, equipe, relies=())
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.post(f"/api/v1/admin/utilisateurs/{equipe['n1']}/telegram", headers=h).json()
    assert r["lien"] == f"https://t.me/FrigosLaboBot?start={r['code']}" and r["qr_svg"].startswith("<svg")
    groupe = {"update_id": 5, "message": {"chat": {"id": -100123, "type": "supergroup", "title": "Labo"},
                                          "text": f"/start {r['code']}"}}
    assert maj(plateforme, groupe) == []  # le bot ne répond pas dans les groupes
    assert "Bonjour. Pour relier votre compte" in maj(plateforme, prive("/start"))[0][1]["text"]
    lie = maj(plateforme, prive(f"/start {r['code']}"))[0][1]["text"]
    assert lie.startswith("Compte relié : Technicien.\nLes alertes sonnent sur l'application ntfy.")
    with plateforme.db() as db:
        assert db.get(Utilisateur, equipe["n1"]).telegram_chat_id == "701"
    assert "Commande inconnue" in maj(plateforme, prive("/stop"))[0][1]["text"]
    assert "/etat" in maj(plateforme, prive("/aide"))[0][1]["text"]
    etat = plateforme.client.get("/api/v1/admin/telegram", headers=h).json()
    assert etat["configure"] and etat["bot"] == "FrigosLaboBot" and not etat["alertes_personnelles"]
    assert [(p["nom"], p["relie"]) for p in etat["personnes"]] == [
        ("Technicien", True), ("Superviseur", False), ("Directeur", False)]
    assert plateforme.client.get("/api/v1/admin/telegram",
                                 headers=plateforme.connecter("technicien@labo.local")).status_code == 403
    plateforme.app.state.reglages = plateforme.app.state.reglages.avec(telegram_alertes_personnelles=True)
    assert maj(plateforme, prive("/aide"))[0][1]["text"].startswith("Vous recevez ici les alertes")


def test_verification_telegram(plateforme, equipe):
    h = plateforme.connecter("admin@labo.local")

    def controle():
        r = plateforme.client.post("/api/v1/admin/verification", headers=h).json()
        return {c["nom"]: c for c in r["controles"]}.get("Telegram")

    assert controle() is None  # pas configuré : pas de ligne
    configurer(plateforme, equipe, relies=())
    plateforme.app.state.telegram_nom = ""
    assert controle()["etat"] == "erreur"  # bot injoignable
    plateforme.app.state.telegram_nom = "FrigosLaboBot"
    assert controle()["etat"] == "attention"  # personne n'est relié
    configurer(plateforme, equipe, relies=("n1",))
    c = controle()
    assert c["etat"] == "ok" and "relié pour Technicien" in c["detail"] and "sans alarme" in c["detail"]
    with plateforme.db() as db:  # le message de test de « Tout vérifier » passe aussi par Telegram
        assert db.scalar(select(Notification).where(Notification.type == "test", Notification.canal == "telegram",
                                                    Notification.utilisateur_id == equipe["n1"])) is not None


def test_discussion_de_l_equipe(plateforme, equipe):
    """Ce qu'on écrit au bot part chez les autres personnes reliées ; jamais dans un ticket."""
    configurer(plateforme, equipe, relies=("n1", "n2", "n3"))
    with plateforme.db() as db, db.begin():
        db.get(Utilisateur, equipe["n3"]).actif = False  # compte désactivé : ne reçoit plus rien
    plateforme.serie([5.0] + [9.0] * 4, maintenant() - timedelta(hours=2))
    with plateforme.db() as db:
        eid = db.scalar(select(Excursion.id))
    jeton = creer_jeton_ack(plateforme.app.state.cle, eid, equipe["n1"], maintenant() + timedelta(days=7))
    with plateforme.db() as db, db.begin():  # « J'ai vu » sur ntfy : un ACK attend son message
        traiter_ack_relaye(db, plateforme.app.state.reglages, plateforme.app.state.cle, jeton, maintenant())

    actions = maj(plateforme, prive("Salam, Oussama tu as vu le message ?"))
    assert actions == [
        ("sendMessage", {"chat_id": "702", "text": "💬 Technicien : Salam, Oussama tu as vu le message ?"}),
        ("setMessageReaction", {"chat_id": "701", "message_id": 50, "reaction": [{"type": "emoji", "emoji": "👍"}]})]
    with plateforme.db() as db:  # la discussion ne va pas dans le ticket
        assert db.scalar(select(Acquittement).where(Acquittement.utilisateur_id == equipe["n1"])).message is None

    reponse = maj(plateforme, prive("Oui je l'ai vu", chat_id=702, reponse_a="💬 Technicien : Salam, Oussama tu as vu ?"))
    assert reponse[0] == ("sendMessage", {"chat_id": "701", "text": "💬 Superviseur (à Technicien) : Oui je l'ai vu"})

    vocal = maj(plateforme, prive(None, voice={"file_id": "abc", "duration": 4}, caption="écoute"))
    assert vocal[0] == ("copyMessage", {"chat_id": "702", "from_chat_id": "701", "message_id": 50,
                                        "caption": "💬 Technicien : écoute"})
    autocollant = maj(plateforme, prive(None, sticker={"file_id": "xyz"}))
    assert [a[0] for a in autocollant] == ["sendMessage", "copyMessage", "setMessageReaction"]
    assert autocollant[0][1]["text"] == "💬 Technicien :"


def test_discussion_seul_et_message_ack_par_ticket(plateforme, equipe):
    configurer(plateforme, equipe, relies=("n1",))
    seul = maj(plateforme, prive("Il y a quelqu'un ?"))[0][1]["text"]
    assert seul.startswith("Personne d'autre n'est relié au bot")
    # deux alertes (deux frigos) avec un ACK chacune : la réponse va au ticket nommé dans la demande
    plateforme.serie([5.0, 9.0], maintenant() - timedelta(hours=2))
    with plateforme.db() as db:
        e1 = db.scalar(select(Excursion))
        numero1 = e1.ticket.numero
    plateforme.mesure(5.0, maintenant() - timedelta(minutes=70), 3)
    plateforme.mesure(9.4, maintenant() - timedelta(minutes=50), 4)
    with plateforme.db() as db:
        e2 = db.scalar(select(Excursion).order_by(Excursion.id.desc()))
        numero2, ids = e2.ticket.numero, (e1.id, e2.id)
    for eid in ids:
        jeton = creer_jeton_ack(plateforme.app.state.cle, eid, equipe["n1"], maintenant() + timedelta(days=7))
        with plateforme.db() as db, db.begin():
            traiter_ack_relaye(db, plateforme.app.state.reglages, plateforme.app.state.cle, jeton, maintenant())
    r = maj(plateforme, prive("C'était la porte", reponse_a=f"FRIGO-01 · ticket {numero1} : votre message\n"
                                                            "ACK enregistré à 20:10. Répondez à ce message ..."))
    assert r[0][1]["text"] == f"Message enregistré pour FRIGO-01 (ticket {numero1}). Merci."
    with plateforme.db() as db:
        messages = {a.excursion_id: a.message for a in db.scalars(select(Acquittement))}
    assert messages == {ids[0]: "C'était la porte", ids[1]: None}
    assert numero2 != numero1


def test_start_avec_un_ancien_code_quand_deja_relie(plateforme, equipe):
    configurer(plateforme, equipe, relies=("n1",))
    texte = maj(plateforme, prive("/start 123456"))[0][1]["text"]
    assert texte.startswith("Ce Telegram est déjà relié au compte Technicien : tout est en ordre")
    assert "Code inconnu" in maj(plateforme, prive("/start 123456", chat_id=999))[0][1]["text"]
