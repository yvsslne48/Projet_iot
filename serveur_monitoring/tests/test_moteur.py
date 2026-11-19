"""Règles d'alerte du cahier des charges (section 7 + décisions du client)."""
from datetime import timedelta

from sqlalchemy import select

from monitoring.modeles import Excursion, JournalAudit, Mesure, Notification, Sonde, Ticket
from monitoring.supervision import superviser
from monitoring.temps import maintenant


def types(plateforme, uid=None):
    return [(t, n) for t, n, u, *_ in plateforme.notifications() if uid is None or u == uid]


def test_mesure_normale(plateforme, equipe):
    r = plateforme.mesure(5.0, maintenant() - timedelta(minutes=1), 1)
    assert r.status_code == 201
    assert r.json()["etat"] == "normal" and r.json()["compteur"] == 0
    assert plateforme.notifications() == []


def test_bornes_incluses_et_vigilance(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=3)
    etats = [r["etat"] for r in plateforme.serie([2.0, 8.0, 7.5, 2.5, 1.99, 8.01], t0)]
    assert etats == ["vigilance", "vigilance", "normal", "normal", "hors_plage", "hors_plage"]


def test_escalade_n1_n2_n3_et_rappels(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=4)
    reponses = plateforme.serie([5.0] + [9.0] * 7, t0)
    assert [r["compteur"] for r in reponses] == [0, 1, 2, 3, 4, 5, 6, 7]
    assert [r["niveau"] for r in reponses] == ["", "N1", "N1", "N1", "N2", "N2", "N2", "N3"]
    n1, n2, n3 = equipe["n1"], equipe["n2"], equipe["n3"]
    assert types(plateforme, n1) == [("alerte", 1)] + [("rappel", 1)] * 6
    assert types(plateforme, n2) == [("alerte", 2), ("rappel", 2), ("rappel", 2), ("rappel", 2)]
    assert types(plateforme, n3) == [("alerte", 3)]
    with plateforme.db() as db:
        excursion = db.scalar(select(Excursion))
        assert excursion.debut == t0.replace(microsecond=0) or abs((excursion.debut - t0).total_seconds()) < 1
        ticket = db.scalar(select(Ticket))
        assert ticket.statut == "ouvert" and ticket.priorite == "haute" and ticket.numero.startswith("T")


def test_ack_arrete_rappels_et_escalade(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=4)
    plateforme.serie([5.0, 9.0, 9.0], t0)
    with plateforme.db() as db:
        excursion_id = db.scalar(select(Excursion.id))
    h = plateforme.connecter("technicien@labo.local")
    r = plateforme.client.post(f"/api/v1/excursions/{excursion_id}/ack", json={"message": "Porte refermée"}, headers=h)
    assert r.status_code == 200, r.text
    avant = len(plateforme.notifications())
    reponses = plateforme.serie([9.0] * 6, t0 + timedelta(minutes=60), seq0=10)
    assert [r["compteur"] for r in reponses] == [3, 4, 5, 6, 7, 8]
    assert [r["niveau"] for r in reponses] == ["N1"] * 6  # N2 et N3 jamais prévenus
    assert len(plateforme.notifications()) == avant
    with plateforme.db() as db:
        assert db.scalar(select(Ticket)).statut == "acquitte"


def test_ack_annule_les_envois_en_attente(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=2)
    plateforme.serie([5.0, 9.0, 9.0], t0)
    with plateforme.db() as db:
        excursion_id = db.scalar(select(Excursion.id))
    h = plateforme.connecter("technicien@labo.local")
    plateforme.client.post(f"/api/v1/excursions/{excursion_id}/ack", json={"message": "vu"}, headers=h)
    statuts = {(t, s) for t, _, _, s, *_ in plateforme.notifications()}
    assert ("rappel", "annule") in statuts and ("alerte", "annule") in statuts


def test_retour_normal_remet_le_compteur_a_zero(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=3)
    reponses = plateforme.serie([5.0, 9.0, 9.0, 9.0, 9.0, 5.0, 9.0], t0)
    assert [r["compteur"] for r in reponses] == [0, 1, 2, 3, 4, 0, 1]
    assert ("retour_normal", 1) in types(plateforme, equipe["n1"])
    assert ("retour_normal", 2) in types(plateforme, equipe["n2"])
    assert ("retour_normal", 3) not in types(plateforme, equipe["n3"])
    with plateforme.db() as db:
        excursions = db.scalars(select(Excursion).order_by(Excursion.id)).all()
        assert len(excursions) == 2 and excursions[0].fin is not None and excursions[1].fin is None
        assert excursions[0].t_max_obs == 9.0 and excursions[0].compteur_max == 4
        assert len(db.scalars(select(Ticket)).all()) == 2


def test_vigilance_une_fois_par_entree(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=3)
    plateforme.serie([5.0, 7.8, 7.9, 5.0, 7.8, 9.0, 7.8], t0)
    vigilances = [t for t in types(plateforme, equipe["n1"]) if t[0] == "vigilance"]
    assert len(vigilances) == 2  # pas de vigilance au retour depuis « hors plage »


def test_8h_et_10h_meme_apres_ack(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=11)
    plateforme.serie([5.0, 9.0, 9.0], t0)
    with plateforme.db() as db:
        excursion_id = db.scalar(select(Excursion.id))
    h = plateforme.connecter("technicien@labo.local")
    plateforme.client.post(f"/api/v1/excursions/{excursion_id}/ack", json={"message": "vu"}, headers=h)
    # relevés 3 à 30 : 20 min chacun depuis le dernier relevé normal (t0)
    reponses = plateforme.serie([9.0] * 28, t0 + timedelta(minutes=60), seq0=10)
    n3 = types(plateforme, equipe["n3"])
    assert ("alerte_8h", 3) in n3 and ("critique", 3) in n3
    with plateforme.db() as db:
        e = db.get(Excursion, excursion_id)
        assert e.alerte_8h_le - e.debut == timedelta(hours=8)
        assert e.critique_le - e.debut == timedelta(hours=10)
        assert db.scalar(select(Ticket)).priorite == "critique"
    assert reponses[-1]["compteur"] == 30


def test_niveau_sans_personne_renvoye_a_l_admin(plateforme):
    plateforme.creer_utilisateur("Seul", 1)
    plateforme.serie([5.0] + [9.0] * 4, maintenant() - timedelta(hours=2))
    with plateforme.db() as db:
        admin_id = db.scalar(select(JournalAudit.id).where(JournalAudit.action == "niveau_sans_destinataire"))
        assert admin_id is not None
    alertes_admin = [n for n in plateforme.notifications() if n[0] == "alerte" and n[1] is None]
    assert alertes_admin and alertes_admin[0][4] == "aucun" and alertes_admin[0][3] == "abandonne"


def test_mesure_hors_ordre_gardee_sans_rejouer_les_alertes(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=1)
    assert plateforme.mesure(5.0, t0 + timedelta(minutes=20), 2).status_code == 201
    r = plateforme.mesure(9.5, t0, 1)
    assert r.status_code == 201 and r.json()["hors_ordre"] is True and r.json()["compteur"] == 0
    assert plateforme.notifications() == []


def test_doublon_avec_tolerance(plateforme, equipe):
    t0 = maintenant() - timedelta(hours=3)
    assert plateforme.mesure(5.0, t0, 7).status_code == 201
    assert plateforme.mesure(5.0, t0 + timedelta(seconds=1), 7).json()["statut"] == "doublon"
    assert plateforme.mesure(5.0, t0 + timedelta(hours=2), 7).status_code == 201  # numérotation repartie de zéro


def test_mesures_invalides_gardees_a_part(plateforme):
    futur = maintenant() + timedelta(hours=2)
    r = plateforme.mesure(5.0, futur, 1)
    assert r.status_code == 202 and r.json()["statut"] == "rejetee" and "futur" in r.json()["raison"]
    r = plateforme.mesure("abc", maintenant(), 2)
    assert r.status_code == 202 and "temperature_c" in r.json()["raison"]
    corps = {"device_id": "LAB1-FRIGO01-T1", "seq": 3, "ts": "hier", "temperature_c": 5}
    r = plateforme.client.post("/api/v1/mesures", json=corps, headers={"Authorization": "Bearer jeton-test-frigo01"})
    assert r.status_code == 202
    with plateforme.db() as db:
        assert db.scalar(select(Sonde).where(Sonde.device_id == "LAB1-FRIGO01-T1")).nb_rejetees == 3
        assert db.scalar(select(Mesure.id)) is None


def test_authentification_du_capteur(plateforme):
    t = maintenant()
    assert plateforme.mesure(5.0, t, 1, jeton="mauvais").status_code == 401
    r = plateforme.client.post("/api/v1/mesures", json={"device_id": "LAB1-FRIGO01-T1"})
    assert r.status_code == 401
    corps = {"device_id": "AUTRE", "seq": 1, "ts": "2026-10-30T12:00:00Z", "temperature_c": 5}
    r = plateforme.client.post("/api/v1/mesures", json=corps, headers={"Authorization": "Bearer jeton-test-frigo01"})
    assert r.status_code == 403


def test_mesure_differee(plateforme):
    r = plateforme.mesure(5.0, maintenant() - timedelta(minutes=12), 1)
    with plateforme.db() as db:
        assert db.scalar(select(Mesure)).differee is True
    assert r.status_code == 201


def test_capteur_muet_puis_retour(plateforme, equipe):
    plateforme.mesure(5.0, maintenant(), 1)
    with plateforme.db() as db:
        recu = db.scalar(select(Sonde).where(Sonde.device_id == "LAB1-FRIGO01-T1")).derniere_reception
    reglages = plateforme.app.state.reglages

    def a(minutes):
        with plateforme.db() as db, db.begin():
            return superviser(db, reglages, recu + timedelta(minutes=minutes))

    assert a(39) == []
    assert a(41) == ["muet N1"]
    assert a(50) == []  # rappel seulement toutes les 20 min
    assert a(61) == ["muet N1"]
    assert a(101) == ["muet N1", "muet N2"]  # N2 une heure après la détection (relevé 4)
    assert a(161) == ["muet N1", "muet N2", "muet N3"]
    r = plateforme.mesure(5.0, maintenant(), 2)
    assert r.status_code == 201
    with plateforme.db() as db:
        muet = db.scalar(select(Excursion).where(Excursion.type == "muet"))
        assert muet.fin is not None
        assert db.scalar(select(Ticket).where(Ticket.type == "capteur_muet")) is not None
    assert ("retour_capteur", 3) in types(plateforme, equipe["n3"])


def test_supervision_declenche_10h_sans_nouvelle_mesure(plateforme, equipe):
    t0 = maintenant() - timedelta(minutes=40)
    plateforme.serie([5.0, 9.0], t0)
    with plateforme.db() as db:
        excursion = db.scalar(select(Excursion))
        debut = excursion.debut
    reglages = plateforme.app.state.reglages
    with plateforme.db() as db, db.begin():
        envoyees = superviser(db, reglages, debut + timedelta(hours=10, minutes=1))
    assert "critique N3" in envoyees and "critique qualité" in envoyees


def test_extreme_juste_meme_si_la_plage_change_pendant_l_excursion(plateforme, equipe):
    """Cas réel : sonde sur le bureau (23 °C), puis plage « bureau » 15–28 °C pour les essais."""
    t0 = maintenant() - timedelta(hours=4)
    plateforme.serie([23.4, 23.8, 23.6], t0)
    h = plateforme.connecter("admin@labo.local")
    r = plateforme.client.patch("/api/v1/admin/refrigerateurs/1", headers=h, json={
        "t_min": 15, "vigilance_bas": 16, "vigilance_haut": 27, "t_max": 28, "motif": "Essais sur le bureau"})
    assert r.status_code == 200
    r = plateforme.mesure(24.1, t0 + timedelta(minutes=60), 10).json()
    assert r["etat"] == "normal" and r["hors_ordre"] is False
    retour = [n for n in plateforme.notifications() if n[0] == "retour_normal"]
    with plateforme.db() as db:
        message = db.scalar(select(Notification.message).where(Notification.type == "retour_normal"))
    assert retour and "extrême 23,8 °C" in message
    # excursion froide : la valeur la plus froide
    plateforme.client.patch("/api/v1/admin/refrigerateurs/1", headers=h, json={
        "t_min": 2, "vigilance_bas": 2.5, "vigilance_haut": 7.5, "t_max": 8, "motif": "Retour à 2-8 °C"})
    plateforme.serie([5.0, 1.2, 0.4, 1.0, 5.0], t0 + timedelta(minutes=80), seq0=20)
    with plateforme.db() as db:
        messages = db.scalars(select(Notification.message).where(Notification.type == "retour_normal")
                              .order_by(Notification.id)).all()
    assert "extrême 0,4 °C" in messages[-1]
